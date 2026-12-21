/**
 * 前端访问与注册首次来源归因工具：
 * - sessionStorage("qc_attr_v1")：保持当前标签页会话内的来源归因，供 PV 埋点使用。
 * - localStorage("qc_first_touch_v1")：持久化 30 天首次触达来源，供用户跨标签页或次日注册时回传给 /api/auth/register。
 */

export interface AttributionData {
  source: string;
  referrer: string;
  landing_page: string;
}

interface StoredFirstTouch extends AttributionData {
  ts: number;
}

const SESSION_KEY = 'qc_attr_v1';
const FIRST_TOUCH_KEY = 'qc_first_touch_v1';
const FIRST_TOUCH_TTL_MS = 30 * 86400 * 1000;
const SELF_HOSTS = new Set(['meteo.weishenai.cn', 'localhost', '127.0.0.1', '49.51.229.109']);

function isIpLiteral(host: string): boolean {
  return /^\d{1,3}(\.\d{1,3}){3}$/.test(host) || host.includes(':');
}

export function isExternalRef(ref: string): boolean {
  if (!ref) return false;
  try {
    const host = new URL(ref).hostname.toLowerCase().replace(/^\[|\]$/g, '');
    if (!host) return false;
    const curHost = location.hostname.toLowerCase().replace(/^\[|\]$/g, '');
    if (host === curHost || SELF_HOSTS.has(host)) return false;
    if (!host.includes('.') || host.endsWith('.local') || host.endsWith('.internal') || host.endsWith('.lan') || host.endsWith('.localhost')) {
      return false;
    }
    if (isIpLiteral(host)) return false;
    return true;
  } catch {
    return false;
  }
}

function readJson<T>(storage: Storage, key: string): T | null {
  try {
    const raw = storage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function writeJson(storage: Storage, key: string, value: unknown): void {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch {
    /* 隐私模式或配额不足时静默忽略 */
  }
}

function cleanSource(val: string | undefined | null): string {
  return (val || '').trim().slice(0, 64);
}

function cleanRef(val: string | undefined | null): string {
  const s = (val || '').trim().slice(0, 512);
  return isExternalRef(s) ? s : '';
}

function cleanPage(val: string | undefined | null): string {
  return (val || '').trim().toLowerCase().slice(0, 64);
}

export function recordPageAttribution(page: string): AttributionData {
  const currentPage = cleanPage(page);
  const qs = new URLSearchParams(location.search);
  const hashQuery = location.hash.includes('?') ? new URLSearchParams(location.hash.split('?')[1]) : null;
  const rawSource = cleanSource(
    qs.get('utm_source') || qs.get('from') || hashQuery?.get('utm_source') || hashQuery?.get('from') || '',
  );
  const extRef = cleanRef(document.referrer || '');

  // 1. 会话内归因（同标签页跳转保留首次来源与首次落地页）
  const prevSession = readJson<Partial<AttributionData>>(sessionStorage, SESSION_KEY);
  const prevSessionSource = cleanSource(prevSession?.source);
  const prevSessionRef = cleanRef(prevSession?.referrer);
  const prevSessionLanding = cleanPage(prevSession?.landing_page);

  let sessionAttr: AttributionData;
  if (rawSource || extRef) {
    sessionAttr = {
      source: rawSource,
      referrer: extRef,
      landing_page: prevSessionLanding || currentPage,
    };
    writeJson(sessionStorage, SESSION_KEY, sessionAttr);
  } else if (prevSession) {
    sessionAttr = {
      source: prevSessionSource,
      referrer: prevSessionRef,
      landing_page: prevSessionLanding || currentPage,
    };
    if (!prevSessionLanding && currentPage) {
      writeJson(sessionStorage, SESSION_KEY, sessionAttr);
    }
  } else {
    sessionAttr = {
      source: '',
      referrer: '',
      landing_page: currentPage,
    };
    writeJson(sessionStorage, SESSION_KEY, sessionAttr);
  }

  // 2. 跨标签页 / 30 天首次触达归因（供注册时落库）
  const now = Date.now();
  const prevFirst = readJson<Partial<StoredFirstTouch>>(localStorage, FIRST_TOUCH_KEY);
  const validFirst = prevFirst && typeof prevFirst.ts === 'number' && now - prevFirst.ts <= FIRST_TOUCH_TTL_MS;

  if (!validFirst) {
    writeJson(localStorage, FIRST_TOUCH_KEY, {
      ...sessionAttr,
      ts: now,
    } satisfies StoredFirstTouch);
  } else {
    const firstSource = cleanSource(prevFirst.source);
    const firstRef = cleanRef(prevFirst.referrer);
    const firstLanding = cleanPage(prevFirst.landing_page);
    // 如果之前只是无来源的直接访问，而本次携带了明确的外链或推广参数，则升级归因；已有外部来源则保持首次触达不变。
    if (!firstSource && !firstRef && (sessionAttr.source || sessionAttr.referrer)) {
      writeJson(localStorage, FIRST_TOUCH_KEY, {
        source: sessionAttr.source,
        referrer: sessionAttr.referrer,
        landing_page: sessionAttr.landing_page || firstLanding || currentPage,
        ts: now,
      } satisfies StoredFirstTouch);
    } else if (!firstLanding && sessionAttr.landing_page) {
      writeJson(localStorage, FIRST_TOUCH_KEY, {
        source: firstSource,
        referrer: firstRef,
        landing_page: sessionAttr.landing_page,
        ts: prevFirst.ts as number,
      } satisfies StoredFirstTouch);
    }
  }

  return sessionAttr;
}

export function getSignupAttribution(): AttributionData {
  const now = Date.now();
  const first = readJson<Partial<StoredFirstTouch>>(localStorage, FIRST_TOUCH_KEY);
  if (first && typeof first.ts === 'number' && now - first.ts <= FIRST_TOUCH_TTL_MS) {
    const source = cleanSource(first.source);
    const referrer = cleanRef(first.referrer);
    const landing_page = cleanPage(first.landing_page);
    if (source || referrer || landing_page) {
      return { source, referrer, landing_page };
    }
  }
  const session = readJson<Partial<AttributionData>>(sessionStorage, SESSION_KEY);
  return {
    source: cleanSource(session?.source),
    referrer: cleanRef(session?.referrer),
    landing_page: cleanPage(session?.landing_page),
  };
}
