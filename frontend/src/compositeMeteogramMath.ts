export interface CompositeSeries {
  id: string;
  label: string;
  unit: string;
  color: string;
  values: (number | null)[];
  kind: 'line' | 'bar';
  minZero?: boolean;
  digits?: number;
  defaultHidden?: boolean;
}

export interface SeriesBounds {
  min: number;
  max: number;
  ticks: number[];
}

const WEEKDAYS_ZH = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const TZ_SUFFIX_RE = /(Z|[+-]\d{2}:?\d{2})$/i;
const LOCAL_ISO_RE = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?$/;

/**
 * 解析 UTC ISO 或北京时间本地字符串为 epoch 毫秒，避免跨时区浏览器解析偏差。
 */
export function parseTimeMs(raw: string, assumeTzOffset = '+08:00'): number | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (TZ_SUFFIX_RE.test(trimmed)) {
    const ms = Date.parse(trimmed);
    return Number.isFinite(ms) ? ms : null;
  }
  const match = LOCAL_ISO_RE.exec(trimmed);
  if (match) {
    const normalized = `${match[1]}T${match[2]}:${match[3] || '00'}${assumeTzOffset}`;
    const ms = Date.parse(normalized);
    return Number.isFinite(ms) ? ms : null;
  }
  const fallback = Date.parse(trimmed);
  return Number.isFinite(fallback) ? fallback : null;
}

function toBeijingParts(ms: number): {
  month: string;
  day: string;
  hour: number;
  minute: number;
  weekday: string;
} {
  // 东八区无夏令时，直接偏移 +8h 后按 UTC 字段读取，跨运行环境（含 Node/CI）零差异
  const shifted = new Date(ms + 8 * 3600_000);
  const pad2 = (n: number) => String(n).padStart(2, '0');
  return {
    month: pad2(shifted.getUTCMonth() + 1),
    day: pad2(shifted.getUTCDate()),
    hour: shifted.getUTCHours(),
    minute: shifted.getUTCMinutes(),
    weekday: WEEKDAYS_ZH[shifted.getUTCDay()] || '',
  };
}

export function formatAxisTime(raw: string, compact = false, assumeTzOffset = '+08:00'): string {
  const ms = parseTimeMs(raw, assumeTzOffset);
  if (ms === null) return raw ? raw.replace('T', ' ').slice(5, 16) : '';
  const p = toBeijingParts(ms);
  const hh = String(p.hour).padStart(2, '0');
  const mm = String(p.minute).padStart(2, '0');
  return compact ? `${p.month}-${p.day} ${hh}:${mm}` : `${p.month}-${p.day} ${p.weekday} ${hh}:${mm}`;
}

export function formatTooltipTime(raw: string, assumeTzOffset = '+08:00'): string {
  return formatAxisTime(raw, false, assumeTzOffset);
}

/**
 * 找出时间轴中落在当前时刻的索引（仅当当前时刻处于序列跨度内时返回，历史存档不误标）。
 */
export function findCurrentHourIndex(
  times: string[],
  nowMs = Date.now(),
  assumeTzOffset = '+08:00',
): number | null {
  if (times.length < 2) return null;
  const parsed = times.map((t) => parseTimeMs(t, assumeTzOffset));
  const first = parsed[0];
  const last = parsed[parsed.length - 1];
  if (first === null || last === null) return null;
  // 仅当当前时间落入序列覆盖窗口（含末尾 1 小时内）才标出当前线
  if (nowMs < first || nowMs > last + 3600_000) return null;

  let bestIdx = 0;
  let bestDiff = Infinity;
  for (let i = 0; i < parsed.length; i++) {
    const t = parsed[i];
    if (t === null) continue;
    const diff = Math.abs(nowMs - t);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx;
}

/**
 * 检测北京时 00:00 跨日分隔线索引，同时兼容 UTC ISO（16:00Z）与本地时间字符串。
 */
export function detectDayBoundaries(times: string[], assumeTzOffset = '+08:00'): number[] {
  const out: number[] = [];
  for (let i = 1; i < times.length; i++) {
    const ms = parseTimeMs(times[i], assumeTzOffset);
    if (ms === null) continue;
    const p = toBeijingParts(ms);
    if (p.hour === 0 && p.minute === 0) {
      out.push(i);
    }
  }
  return out;
}

/**
 * 计算单序列自适应刻度范围；降水柱状图恒从 0 起且在全 0 时保留干净留白。
 */
export function computeSeriesBounds(
  values: (number | null)[],
  options: { minZero?: boolean; isBar?: boolean } = {},
): SeriesBounds {
  const { minZero = false, isBar = false } = options;
  let mn = Infinity;
  let mx = -Infinity;
  for (const v of values) {
    if (v !== null && Number.isFinite(v)) {
      if (v < mn) mn = v;
      if (v > mx) mx = v;
    }
  }
  if (!Number.isFinite(mn) || !Number.isFinite(mx)) {
    const fallbackMax = isBar ? 2 : 10;
    const step = fallbackMax / 4;
    return { min: 0, max: fallbackMax, ticks: [0, step, step * 2, step * 3, fallbackMax] };
  }

  const floorZero = (isBar || minZero) && mn >= 0;
  if (isBar && mn > 0) mn = 0;

  if (mx === mn) {
    if (isBar) {
      mx = mx <= 0 ? 2 : mx * 1.5;
      mn = 0;
    } else {
      const pad = Math.abs(mx) >= 500 ? 2 : 1;
      mx = mn + pad;
      mn = floorZero ? 0 : mn - pad;
    }
  } else {
    const span = mx - mn;
    mx += span * (isBar ? 0.18 : 0.12);
    if (isBar) {
      mn = 0;
    } else if (floorZero) {
      mn = Math.max(0, mn - span * 0.08);
    } else {
      mn -= span * 0.12;
    }
  }

  const step = (mx - mn) / 4;
  return {
    min: mn,
    max: mx,
    ticks: [mn, mn + step, mn + step * 2, mn + step * 3, mx],
  };
}

export function formatAxisTick(value: number): string {
  if (Math.abs(value) >= 100) return String(Math.round(value));
  if (Math.abs(value) >= 10) return value.toFixed(0);
  if (Math.abs(value) < 0.05) return '0';
  return value.toFixed(1);
}

export function formatMetricValue(val: number | null | undefined, digits = 1): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return val.toFixed(digits);
}
