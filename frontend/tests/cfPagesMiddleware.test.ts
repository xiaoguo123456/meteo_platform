import assert from 'node:assert/strict';
import { onRequest } from '../functions/_middleware.js';

function makeBasic(user: string, password: string): string {
  return `Basic ${Buffer.from(`${user}:${password}`, 'utf8').toString('base64')}`;
}

async function runTests(): Promise<void> {
  const originalFetch = globalThis.fetch;

  try {
    // 1. /robots.txt 始终禁抓，即便开启 Basic Auth 也不返回 401
    {
      const resp = await onRequest({
        request: new Request('https://preview.pages.dev/robots.txt'),
        env: { PREVIEW_PASSWORD: 'secret' },
        next: async () => new Response('prod robots'),
      });
      assert.equal(resp.status, 200);
      assert.equal(await resp.text(), 'User-agent: *\nDisallow: /\n');
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
    }

    // 2. /sitemap.xml 在预发环境返回 404
    {
      const resp = await onRequest({
        request: new Request('https://preview.pages.dev/sitemap.xml'),
        env: {},
        next: async () => new Response('<urlset />'),
      });
      assert.equal(resp.status, 404);
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
    }

    // 3. /api/analytics/pv 直接吞掉返回 204，绝不请求上游
    {
      let fetchCalled = false;
      globalThis.fetch = (async () => {
        fetchCalled = true;
        return new Response('should not happen');
      }) as typeof fetch;

      const resp = await onRequest({
        request: new Request('https://preview.pages.dev/api/analytics/pv', {
          method: 'POST',
          body: JSON.stringify({ path: '/' }),
        }),
        env: {},
        next: async () => new Response('next'),
      });
      assert.equal(resp.status, 204);
      assert.equal(fetchCalled, false);
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
    }

    // 4. 静态 HTML 资源透传 next()，附加 noindex 与 no-cache
    {
      const resp = await onRequest({
        request: new Request('https://preview.pages.dev/'),
        env: {},
        next: async () =>
          new Response('<html>ok</html>', {
            status: 200,
            headers: { 'Content-Type': 'text/html; charset=utf-8' },
          }),
      });
      assert.equal(resp.status, 200);
      assert.equal(await resp.text(), '<html>ok</html>');
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
      assert.equal(resp.headers.get('cache-control'), 'no-cache, must-revalidate');
    }

    // 5. /api/* 代理到上游，重写 Origin/Referer、剔除 CF/Host 头、保留 Bearer、重写 Location 重定向
    {
      let capturedUrl = '';
      let capturedInit: RequestInit | undefined;
      globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = String(input);
        capturedInit = init;
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'Set-Cookie': 'qc_session=abc; Path=/api; HttpOnly; SameSite=Lax; Secure',
          },
        });
      }) as typeof fetch;

      const resp = await onRequest({
        request: new Request('https://meteo-preview.pages.dev/api/v1/meteo/grid/test?stride=2', {
          method: 'GET',
          headers: {
            Origin: 'https://meteo-preview.pages.dev',
            Referer: 'https://meteo-preview.pages.dev/#openapi',
            Authorization: 'Bearer qc_test_key',
            'CF-Connecting-IP': '1.2.3.4',
            Cookie: 'qc_session=xyz',
          },
        }),
        env: {},
        next: async () => new Response('should not hit next'),
      });

      assert.equal(capturedUrl, 'https://meteo.weishenai.cn/api/v1/meteo/grid/test?stride=2');
      assert.equal(capturedInit?.method, 'GET');
      assert.equal(capturedInit?.body, undefined);
      assert.equal(capturedInit?.redirect, 'manual');
      const fwd = new Headers(capturedInit?.headers);
      assert.equal(fwd.get('origin'), 'https://meteo.weishenai.cn');
      assert.equal(fwd.get('referer'), 'https://meteo.weishenai.cn/#openapi');
      assert.equal(fwd.get('authorization'), 'Bearer qc_test_key');
      assert.equal(fwd.get('cookie'), 'qc_session=xyz');
      assert.equal(fwd.get('cf-connecting-ip'), null);

      assert.equal(resp.status, 200);
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
      assert.equal(resp.headers.get('x-preview-proxy'), 'cloudflare-pages');
      assert.match(resp.headers.get('set-cookie') ?? '', /qc_session=abc/);
    }

    // 6. SSR 路由代理与 301 Location 重写回预览域名
    {
      let capturedUrl = '';
      globalThis.fetch = (async (input: RequestInfo | URL) => {
        capturedUrl = String(input);
        return new Response(null, {
          status: 301,
          headers: { Location: 'https://meteo.weishenai.cn/spot-price/shanxi/' },
        });
      }) as typeof fetch;

      const resp = await onRequest({
        request: new Request('https://branch-a.meteo-preview.pages.dev/spot-price/shanxi'),
        env: {},
        next: async () => new Response('should not hit next'),
      });
      assert.equal(capturedUrl, 'https://meteo.weishenai.cn/spot-price/shanxi');
      assert.equal(resp.status, 301);
      assert.equal(resp.headers.get('location'), 'https://branch-a.meteo-preview.pages.dev/spot-price/shanxi/');
    }

    // 7. Basic Auth 门禁开启时：未认证返回 401；认证通过后放行且剔除 Basic Authorization 不透传上游
    {
      const denied = await onRequest({
        request: new Request('https://preview.pages.dev/'),
        env: { PREVIEW_USER: 'admin', PREVIEW_PASSWORD: 'p@ssword-中文' },
        next: async () => new Response('secret page'),
      });
      assert.equal(denied.status, 401);
      assert.match(denied.headers.get('www-authenticate') ?? '', /Basic realm=/);

      let forwardedAuth: string | null = 'unset';
      globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
        forwardedAuth = new Headers(init?.headers).get('authorization');
        return new Response('{"status":"ok"}', { status: 200 });
      }) as typeof fetch;

      const allowed = await onRequest({
        request: new Request('https://preview.pages.dev/api/health', {
          headers: { Authorization: makeBasic('admin', 'p@ssword-中文') },
        }),
        env: {
          PREVIEW_USER: 'admin',
          PREVIEW_PASSWORD: 'p@ssword-中文',
          PREVIEW_UPSTREAM_ORIGIN: 'https://custom-upstream.example.com/',
        },
        next: async () => new Response('next'),
      });
      assert.equal(allowed.status, 200);
      assert.equal(forwardedAuth, null);
    }

    // 8. 上游异常时返回 502 JSON 兜底
    {
      globalThis.fetch = (async () => {
        throw new Error('network down');
      }) as typeof fetch;

      const resp = await onRequest({
        request: new Request('https://preview.pages.dev/api/health'),
        env: {},
        next: async () => new Response('next'),
      });
      assert.equal(resp.status, 502);
      const body = (await resp.json()) as { detail: string };
      assert.ok(body.detail.length > 0);
      assert.equal(resp.headers.get('x-robots-tag'), 'noindex, nofollow, noarchive');
    }

    console.log('cfPagesMiddleware.test.ts 通过');
  } finally {
    globalThis.fetch = originalFetch;
  }
}

await runTests();
