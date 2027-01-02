/**
 * Cloudflare Pages 预发环境边缘中间件（仅在 Cloudflare Pages 运行，不影响生产 Nginx）。
 *
 * 能力：
 * 1. 防搜索引擎收录：覆盖 /robots.txt 为 Disallow: /，拦截 /sitemap.xml，并为所有响应附加 X-Robots-Tag: noindex。
 * 2. 零生产埋点污染：本地直接吞掉 /api/analytics/pv，避免预览访问混入正式站 PV/UV 统计。
 * 3. 可选密码门禁：配置环境变量 PREVIEW_PASSWORD（可选 PREVIEW_USER，默认 preview）后启用 Basic Auth。
 * 4. 透明反代真实数据：将 /api/* 与服务端直出 SSR 专栏（/spot-price、/spot-rules、/vpp-storage、/trading-briefing）
 *    代理到线上后端（环境变量 PREVIEW_UPSTREAM_ORIGIN，默认 https://meteo.weishenai.cn），保持同源 Cookie 与流式分块传输。
 */

const DEFAULT_UPSTREAM_ORIGIN = "https://meteo.weishenai.cn";
const NOINDEX_HEADER = "noindex, nofollow, noarchive";
const PROXY_PREFIXES = [
  "/api",
  "/spot-price",
  "/spot-rules",
  "/vpp-storage",
  "/trading-briefing",
];

const HOP_BY_HOP_AND_EDGE_HEADERS = [
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "cf-connecting-ip",
  "cf-ipcountry",
  "cf-ray",
  "cf-visitor",
  "cf-worker",
  "x-forwarded-host",
  "x-forwarded-proto",
  "x-forwarded-for",
  "x-real-ip",
];

function shouldProxyPath(pathname) {
  return PROXY_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

function normalizeOrigin(raw) {
  const value = typeof raw === "string" ? raw.trim() : "";
  if (!value) return DEFAULT_UPSTREAM_ORIGIN;
  return value.replace(/\/+$/, "");
}

function timingSafeEqual(a, b) {
  const enc = new TextEncoder();
  const ba = enc.encode(a);
  const bb = enc.encode(b);
  const maxLen = Math.max(ba.length, bb.length);
  let diff = ba.length ^ bb.length;
  for (let i = 0; i < maxLen; i += 1) {
    diff |= (ba[i] ?? 0) ^ (bb[i] ?? 0);
  }
  return diff === 0;
}

function decodeBasicAuth(authHeader) {
  if (!authHeader || !/^basic\s+/i.test(authHeader)) return null;
  const encoded = authHeader.replace(/^basic\s+/i, "").trim();
  if (!encoded) return null;
  try {
    const binary = atob(encoded);
    const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
    const decoded = new TextDecoder().decode(bytes);
    const sep = decoded.indexOf(":");
    if (sep < 0) return null;
    return {
      user: decoded.slice(0, sep),
      password: decoded.slice(sep + 1),
    };
  } catch {
    return null;
  }
}

function unauthorizedResponse() {
  return new Response("Authentication required", {
    status: 401,
    headers: {
      "WWW-Authenticate": 'Basic realm="Qingchuan Preview", charset="UTF-8"',
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Robots-Tag": NOINDEX_HEADER,
    },
  });
}

export async function onRequest(context) {
  const { request, env = {}, next } = context;
  const url = new URL(request.url);
  const { pathname } = url;

  // 1. 始终向爬虫返回禁抓规则与 404 sitemap（不触发 401，防止抓取重试）
  if (pathname === "/robots.txt") {
    return new Response("User-agent: *\nDisallow: /\n", {
      status: 200,
      headers: {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Robots-Tag": NOINDEX_HEADER,
      },
    });
  }

  if (pathname === "/sitemap.xml") {
    return new Response("Not Found", {
      status: 404,
      headers: {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Robots-Tag": NOINDEX_HEADER,
      },
    });
  }

  // 2. 可选 Basic Auth 访问门禁（配置 PREVIEW_PASSWORD 时生效；也兼容 Cloudflare Access）
  const previewPassword =
    typeof env.PREVIEW_PASSWORD === "string" ? env.PREVIEW_PASSWORD : "";
  const basicGateEnabled = previewPassword.length > 0;
  if (basicGateEnabled) {
    const expectedUser =
      typeof env.PREVIEW_USER === "string" && env.PREVIEW_USER.trim()
        ? env.PREVIEW_USER.trim()
        : "preview";
    const creds = decodeBasicAuth(request.headers.get("authorization"));
    if (
      !creds ||
      !timingSafeEqual(creds.user, expectedUser) ||
      !timingSafeEqual(creds.password, previewPassword)
    ) {
      return unauthorizedResponse();
    }
  }

  // 3. 拦截预览站点的 PV 上报，不污染生产访问统计
  if (pathname === "/api/analytics/pv") {
    return new Response(null, {
      status: 204,
      headers: {
        "Cache-Control": "no-store",
        "X-Robots-Tag": NOINDEX_HEADER,
      },
    });
  }

  // 4. 将 /api/* 与后端 SSR 专栏反向代理至线上后端
  if (shouldProxyPath(pathname)) {
    const upstreamOrigin = normalizeOrigin(env.PREVIEW_UPSTREAM_ORIGIN);
    const upstreamUrl = `${upstreamOrigin}${pathname}${url.search}`;
    const fwdHeaders = new Headers(request.headers);

    for (const h of HOP_BY_HOP_AND_EDGE_HEADERS) {
      fwdHeaders.delete(h);
    }

    // 切勿把预览站自身的 Basic Auth 凭据透传给生产后端；保留 Open API 的 Bearer Token。
    if (basicGateEnabled) {
      const auth = fwdHeaders.get("authorization") || "";
      if (/^basic\s+/i.test(auth)) {
        fwdHeaders.delete("authorization");
      }
    }

    const originHeader = fwdHeaders.get("origin");
    if (originHeader === url.origin) {
      fwdHeaders.set("origin", upstreamOrigin);
    }

    const refererHeader = fwdHeaders.get("referer");
    if (
      refererHeader &&
      (refererHeader === url.origin ||
        refererHeader.startsWith(`${url.origin}/`))
    ) {
      fwdHeaders.set(
        "referer",
        `${upstreamOrigin}${refererHeader.slice(url.origin.length)}`,
      );
    }

    const hasBody = request.method !== "GET" && request.method !== "HEAD";
    let upstreamResp;
    try {
      upstreamResp = await fetch(upstreamUrl, {
        method: request.method,
        headers: fwdHeaders,
        body: hasBody ? request.body : undefined,
        redirect: "manual",
      });
    } catch {
      return new Response(
        JSON.stringify({ detail: "预览代理连接上游接口失败，请稍后重试" }),
        {
          status: 502,
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Robots-Tag": NOINDEX_HEADER,
          },
        },
      );
    }

    const respHeaders = new Headers(upstreamResp.headers);
    const location = respHeaders.get("location");
    if (
      location &&
      (location === upstreamOrigin ||
        location.startsWith(`${upstreamOrigin}/`))
    ) {
      respHeaders.set(
        "location",
        `${url.origin}${location.slice(upstreamOrigin.length)}`,
      );
    }
    respHeaders.set("X-Robots-Tag", NOINDEX_HEADER);
    respHeaders.set("X-Preview-Proxy", "cloudflare-pages");

    return new Response(upstreamResp.body, {
      status: upstreamResp.status,
      statusText: upstreamResp.statusText,
      headers: respHeaders,
    });
  }

  // 5. 其余静态资源与前端页面由 Cloudflare Pages 自身产物提供，并统一附加防收录响应头
  const assetResp = await next();
  const assetHeaders = new Headers(assetResp.headers);
  assetHeaders.set("X-Robots-Tag", NOINDEX_HEADER);
  const contentType = (assetHeaders.get("content-type") || "").toLowerCase();
  if (contentType.includes("text/html")) {
    assetHeaders.set("Cache-Control", "no-cache, must-revalidate");
  }
  return new Response(assetResp.body, {
    status: assetResp.status,
    statusText: assetResp.statusText,
    headers: assetHeaders,
  });
}
