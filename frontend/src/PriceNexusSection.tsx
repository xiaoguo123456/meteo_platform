import { useEffect, useMemo, useState } from 'react';
import type { PointerEvent } from 'react';
import ChinaGridMap, { type GridMapDatum } from './ChinaGridMap';
import { gridDispatchClientCache } from './gridDispatchCache';
import type { GridDispatchPayload, SpotDispatchHour } from './GridDispatchPanel';
import { fetchJson } from './net';
import { formatNetExchangeGwh, formatSignedNumber, normalizeZero } from './netExchangeFormat';

export type PriceSlot = { start: number; end: number; label: string; day_ahead: number | null; real_time: number | null };
export type PriceProvince = {
  area_code: string;
  name: string;
  basis: 'end' | 'start';
  points: number;
  resolution: number[];
  fetched_at: string;
  slots: PriceSlot[];
};

export type PriceAverage = {
  area_code: string;
  area_name: string;
  day_ahead: number | null;
  real_time: number | null;
  solar_mechanism_price: number | null;
  wind_mechanism_price: number | null;
};

export type NexusModelId = 'ifs' | 'aifs' | 'gfs' | 'grapes';

type NexusHour = {
  hour: number;
  time: string;
  wind_mw: number;
  solar_mw: number;
  total_mw: number;
  renewable_cf: number;
  wind_speed_100m: number | null;
  ghi: number | null;
  clear_sky_ghi?: number | null;
  cloud_cover: number | null;
  temperature: number | null;
};

type NexusDispatchSignal = {
  model?: string;
  generated_at?: string;
  region: string;
  node_ids: string[];
  target_date: string;
  curtail_gwh: number;
  curtail_hours: number;
  peak_curtail_gw: number;
  re_util_pct: number;
  peak_stress_hour?: number | null;
  net_load_min_gw: number;
  net_load_max_gw: number;
  evening_net_load_ramp_gw: number;
  net_export_gwh: number;
  curtail_risk: 'high' | 'medium' | 'low';
  bottleneck_note: string;
  day_hourly?: SpotDispatchHour[] | null;
  forecast_hourly?: SpotDispatchHour[] | null;
};

type PriceAiAttribution = {
  area_code: string;
  trade_date: string;
  area_name: string;
  trigger_tags: string[];
  severity_score: number;
  primary_driver: string;
  primary_driver_label: string;
  confidence: 'high' | 'medium' | 'low';
  summary: string;
  factors: string[];
  sources: { title: string; url: string }[];
};

type NexusResponse = {
  area_code: string;
  name: string;
  date: string;
  model: string;
  weather_status: 'ok' | 'unavailable';
  weather_error: string;
  grid: {
    province: string;
    load_city: string;
    load_cities?: string[];
    station_count: number;
    wind_capacity_mw: number;
    wind_offshore_capacity_mw?: number;
    solar_capacity_mw: number;
    solar_cent_capacity_mw?: number;
    solar_dpv_capacity_mw?: number;
    total_capacity_mw: number;
    weather_point_count?: number;
  };
  price_slots: PriceSlot[];
  hourly: NexusHour[];
  correlation_power_price: number | null;
  insights: string[];
  dispatch_signal?: NexusDispatchSignal | null;
  ai_attribution?: PriceAiAttribution | null;
};

type RadarItem = {
  area_code: string;
  province_code: string;
  name: string;
  load_city: string;
  valley_risk: 'high' | 'medium' | 'low';
  valley_score: number;
  peak_risk: 'high' | 'medium' | 'low';
  peak_score: number;
  midday_cf: number;
  evening_drop_cf: number;
  midday_ghi: number;
  temp_min: number | null;
  temp_max: number | null;
  hist_neg_days: number;
  hist_avg_spread: number | null;
  dispatch_region?: string | null;
  dispatch_curtail_gwh?: number | null;
  dispatch_curtail_hours?: number | null;
  dispatch_util_pct?: number | null;
  dispatch_net_load_min_gw?: number | null;
  dispatch_net_load_ramp_gw?: number | null;
  dispatch_net_export_gwh?: number | null;
  dispatch_curtail_risk?: 'high' | 'medium' | 'low' | null;
  dispatch_bottleneck_note?: string;
  reason: string;
};

type RadarResponse = {
  target_date: string;
  model: string;
  dispatch_model?: string | null;
  generated_at: string;
  high_valley_count: number;
  high_peak_count: number;
  high_curtail_count?: number;
  items: RadarItem[];
};

type CompareSeries = {
  area_code: string;
  name: string;
  day_ahead: (number | null)[];
  real_time: (number | null)[];
  stats: {
    da_avg: number | null;
    rt_avg: number | null;
    da_max: number | null;
    da_min: number | null;
    spread: number | null;
    neg_hours: number;
  };
};

type CompareResponse = {
  date: string;
  series: CompareSeries[];
  max_inter_province_spread: number | null;
  max_inter_province_time: string | null;
};

const COMPARE_COLORS = ['#165dff', '#ff7d00', '#00b42a', '#722ed1', '#f53f3f', '#14c9c9'];
const PRICE_COLORS = { day_ahead: '#165dff', real_time: '#ff7d00' };
export const NEXUS_MODELS: readonly [NexusModelId, string, string][] = [
  ['ifs', 'IFS', 'ECMWF IFS'],
  ['aifs', 'AIFS', 'ECMWF AIFS'],
  ['gfs', 'GFS', 'NOAA GFS'],
  ['grapes', 'GRAPES', 'CMA GRAPES'],
] as const;

const HOUR_TICKS = [0, 3, 6, 9, 12, 15, 18, 21, 24];
const INNER_HOUR_GUIDES = [3, 6, 9, 12, 15, 18, 21];

const nexusCache = new Map<string, NexusResponse>();
let radarCache: RadarResponse | null = null;

function fmtPrice(v: number | null | undefined) {
  return v == null ? '—' : v.toFixed(1);
}

function fmtPowerShort(mw: number) {
  if (mw >= 1000) return `${(mw / 1000).toFixed(mw >= 10000 ? 1 : 2)} GW`;
  return `${Math.round(mw)} MW`;
}

function parseInsightRow(raw: string): { label: string; tone: 'valley' | 'peak' | 'neg' | 'rt' | 'info'; text: string } {
  const normalized = raw.replace(/\b(\d{4,}(?:\.\d+)?)\s*MW\b/g, (_, num) => `${(Number(num) / 1000).toFixed(1)} GW`);
  if (/^午间/.test(normalized)) {
    return { label: '午间压价', tone: 'valley', text: normalized.replace(/^午间(?:光伏\/风电合力|新能源最高|风光)?/, '风光') };
  }
  if (/^晚(?:高)?峰/.test(normalized)) {
    return { label: '晚峰冲高', tone: 'peak', text: normalized.replace(/^晚(?:高)?峰\s*(?:17:00–21:00\s*)?(?:光伏退出使新能源净)?/, '') };
  }
  if (/负电价/.test(normalized)) {
    return { label: '负电价', tone: 'neg', text: normalized.replace(/^(?:当日|全天)出现\s*/, '') };
  }
  if (/^实时均价/.test(normalized)) {
    return { label: '实时偏差', tone: 'rt', text: normalized };
  }
  return { label: '联动', tone: 'info', text: normalized };
}

const INSIGHT_NUM_RE = /([+-]?\d+(?:\.\d+)?\s*(?:GW|MW|元\/MWh|元|W\/m²|°C|%|小时))/g;

function renderHighlightedInsight(text: string) {
  const parts = text.split(INSIGHT_NUM_RE);
  return parts.map((part, idx) =>
    idx % 2 === 1 ? (
      <strong key={idx} className="nexus-insight-num">
        {part}
      </strong>
    ) : (
      part
    ),
  );
}

function fmtPowerAxis(mw: number, useGw: boolean) {
  if (mw <= 0) return '0';
  if (useGw) {
    const gw = mw / 1000;
    return `${gw >= 10 ? gw.toFixed(1) : gw.toFixed(2).replace(/\.?0+$/, '')}G`;
  }
  return `${Math.round(mw)}`;
}

function niceCeil(rawMax: number, minSpan = 10): number {
  const v = Math.max(rawMax, minSpan);
  const mag = 10 ** Math.floor(Math.log10(v));
  const norm = v / mag;
  const step = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((s) => s >= norm) ?? 10;
  return step * mag;
}

export function nicePriceTicks(lo: number, hi: number, count = 4) {
  if (hi - lo < 1e-6) hi = lo + 100;
  const raw = (hi - lo) / count;
  const unit = 10 ** Math.floor(Math.log10(Math.max(raw, 1e-6)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * unit).find((s) => s >= raw) ?? unit * 10;
  const ticks: number[] = [];
  for (let v = Math.floor(lo / step) * step; ; v += step) {
    ticks.push(Math.round(v * 100) / 100);
    if (v >= hi - step * 0.001) break;
  }
  return ticks;
}

type Point2D = { x: number; y: number };

type MonotoneSpline = {
  pts: Point2D[];
  tangents: number[];
  path: string;
  areaTo: (baseY: number) => string;
  evalAt: (targetX: number) => number | null;
};

/**
 * Fritsch-Carlson 保单调三次样条：曲线平滑连续且在零值平台处绝不产生负向过冲。
 */
function buildMonotoneSpline(pts: Point2D[]): MonotoneSpline {
  const m = pts.length;
  if (m === 0) {
    return { pts: [], tangents: [], path: '', areaTo: () => '', evalAt: () => null };
  }
  if (m === 1) {
    const p = pts[0];
    return {
      pts,
      tangents: [0],
      path: `M${p.x.toFixed(2)},${p.y.toFixed(2)}`,
      areaTo: (baseY) => `M${p.x.toFixed(2)},${baseY.toFixed(2)} L${p.x.toFixed(2)},${p.y.toFixed(2)} Z`,
      evalAt: () => p.y,
    };
  }

  const dx: number[] = [];
  const delta: number[] = [];
  for (let k = 0; k < m - 1; k++) {
    const h = Math.max(1e-6, pts[k + 1].x - pts[k].x);
    dx.push(h);
    delta.push((pts[k + 1].y - pts[k].y) / h);
  }

  const tangents = new Array<number>(m).fill(0);
  tangents[0] = delta[0];
  tangents[m - 1] = delta[m - 2];
  for (let k = 1; k < m - 1; k++) {
    if (delta[k - 1] * delta[k] <= 0) {
      tangents[k] = 0;
    } else {
      tangents[k] = (delta[k - 1] + delta[k]) / 2;
    }
  }

  for (let k = 0; k < m - 1; k++) {
    if (Math.abs(delta[k]) < 1e-9) {
      tangents[k] = 0;
      tangents[k + 1] = 0;
    } else {
      const alpha = tangents[k] / delta[k];
      const beta = tangents[k + 1] / delta[k];
      const hyp = Math.hypot(alpha, beta);
      if (hyp > 3) {
        const tau = 3 / hyp;
        tangents[k] = tau * alpha * delta[k];
        tangents[k + 1] = tau * beta * delta[k];
      }
    }
  }

  let forward = `M${pts[0].x.toFixed(2)},${pts[0].y.toFixed(2)}`;
  for (let k = 0; k < m - 1; k++) {
    const h = dx[k] / 3;
    const c1x = pts[k].x + h;
    const c1y = pts[k].y + tangents[k] * h;
    const c2x = pts[k + 1].x - h;
    const c2y = pts[k + 1].y - tangents[k + 1] * h;
    forward += ` C${c1x.toFixed(2)},${c1y.toFixed(2)} ${c2x.toFixed(2)},${c2y.toFixed(2)} ${pts[k + 1].x.toFixed(2)},${pts[k + 1].y.toFixed(2)}`;
  }

  const areaTo = (baseY: number) =>
    `${forward} L${pts[m - 1].x.toFixed(2)},${baseY.toFixed(2)} L${pts[0].x.toFixed(2)},${baseY.toFixed(2)} Z`;

  const evalAt = (targetX: number) => {
    if (targetX <= pts[0].x) return pts[0].y;
    if (targetX >= pts[m - 1].x) return pts[m - 1].y;
    let k = 0;
    while (k < m - 2 && pts[k + 1].x < targetX) k++;
    const h = dx[k];
    const u = (targetX - pts[k].x) / h;
    const u2 = u * u;
    const u3 = u2 * u;
    const h00 = 2 * u3 - 3 * u2 + 1;
    const h10 = u3 - 2 * u2 + u;
    const h01 = -2 * u3 + 3 * u2;
    const h11 = u3 - u2;
    return h00 * pts[k].y + h10 * h * tangents[k] + h01 * pts[k + 1].y + h11 * h * tangents[k + 1];
  };

  return { pts, tangents, path: forward, areaTo, evalAt };
}

function bandBetweenSplines(upper: MonotoneSpline, lower: MonotoneSpline): string {
  const m = upper.pts.length;
  if (m < 2 || lower.pts.length !== m) return '';
  let d = upper.path;
  d += ` L${lower.pts[m - 1].x.toFixed(2)},${lower.pts[m - 1].y.toFixed(2)}`;
  for (let k = m - 2; k >= 0; k--) {
    const h = Math.max(1e-6, lower.pts[k + 1].x - lower.pts[k].x) / 3;
    const c1x = lower.pts[k + 1].x - h;
    const c1y = lower.pts[k + 1].y - lower.tangents[k + 1] * h;
    const c2x = lower.pts[k].x + h;
    const c2y = lower.pts[k].y + lower.tangents[k] * h;
    d += ` C${c1x.toFixed(2)},${c1y.toFixed(2)} ${c2x.toFixed(2)},${c2y.toFixed(2)} ${lower.pts[k].x.toFixed(2)},${lower.pts[k].y.toFixed(2)}`;
  }
  return `${d} Z`;
}

/**
 * 将 24 个整点小时序列铺满 0% (00:00) 至 100% (24:00)，消除左右两侧空白断崖。
 */
function hourlyKnots(hourly: NexusHour[], mapY: (h: NexusHour) => number | null): Point2D[] {
  const valid = hourly
    .map((h) => ({ hour: h.hour, y: mapY(h) }))
    .filter((item): item is { hour: number; y: number } => item.y != null && Number.isFinite(item.y));
  if (!valid.length) return [];
  const knots: Point2D[] = [];
  if (valid[0].hour === 0) {
    knots.push({ x: 0, y: valid[0].y });
  }
  for (const item of valid) {
    knots.push({ x: ((item.hour + 0.5) / 24) * 100, y: item.y });
  }
  const last = valid[valid.length - 1];
  if (last.hour === 23) {
    knots.push({ x: 100, y: last.y });
  }
  return knots;
}

/**
 * 统一三轨同轴工作台：
 * - 顶部固定高度状态读数栏（绝不动态插入/卸载，彻底杜绝布局回流闪烁）；
 * - 轨 1（现货电价）+ 轨 2（省域风光出力堆叠）+ 轨 3（物理双轴气象驱动）严格共享同一列宽与唯一底部 00:00–24:00 时间轴。
 */
export function UnifiedNexusBoard({
  province,
  date,
  showNexus,
  model,
  mechRefPrice,
}: {
  province: PriceProvince;
  date: string;
  showNexus: boolean;
  model: NexusModelId;
  mechRefPrice?: number | null;
}) {
  const [hoverMinute, setHoverMinute] = useState<number | null>(null);
  const [hoverTrack, setHoverTrack] = useState<'price' | 'power' | 'meteo'>('price');
  const [meteoTab, setMeteoTab] = useState<'resource' | 'temp'>('resource');

  const key = `${province.area_code}|${date}|${model}`;
  const [data, setData] = useState<NexusResponse | null>(() => nexusCache.get(key) ?? null);
  const [loading, setLoading] = useState(() => showNexus && !nexusCache.has(key));
  const [error, setError] = useState('');
  const [fallbackDispatch, setFallbackDispatch] = useState<GridDispatchPayload | null>(
    () => gridDispatchClientCache.get('72:ifs') ?? null,
  );

  useEffect(() => {
    setHoverMinute(null);
    setHoverTrack('price');
  }, [province.area_code, date, showNexus]);

  useEffect(() => {
    if (!showNexus) return;
    const cached = gridDispatchClientCache.get('72:ifs');
    if (cached) {
      setFallbackDispatch(cached);
      return;
    }
    const abort = new AbortController();
    fetchJson<GridDispatchPayload>('/api/grid/dispatch?hours=72&model=ifs', {
      signal: abort.signal,
      timeout: 35000,
      retries: 0,
    })
      .then((res) => {
        if (!abort.signal.aborted && res) {
          gridDispatchClientCache.set('72:ifs', res);
          setFallbackDispatch(res);
        }
      })
      .catch(() => {});
    return () => abort.abort();
  }, [showNexus]);

  useEffect(() => {
    if (!showNexus) return;
    const cached = nexusCache.get(key);
    if (cached) {
      setData(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    const abort = new AbortController();
    fetchJson<NexusResponse>(
      `/api/price/nexus?area_code=${encodeURIComponent(province.area_code)}&date=${encodeURIComponent(date)}&model=${model}`,
      { signal: abort.signal, timeout: 25000, retries: 1 },
    )
      .then((res) => {
        nexusCache.set(key, res);
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '气象与出力联动数据暂不可用');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [showNexus, key, province.area_code, date, model]);

  const dispatchSignal = useMemo<NexusDispatchSignal | null>(() => {
    if (data?.dispatch_signal) return data.dispatch_signal;
    const raw = fallbackDispatch?.spot_signals?.[province.area_code];
    if (!raw) return null;
    const byDate = raw.by_date || {};
    return {
      model: fallbackDispatch?.model,
      generated_at: fallbackDispatch?.generated_at,
      region: raw.region,
      node_ids: raw.node_ids,
      target_date: raw.target_date,
      curtail_gwh: raw.curtail_gwh,
      curtail_hours: raw.curtail_hours,
      peak_curtail_gw: raw.peak_curtail_gw,
      re_util_pct: raw.re_util_pct,
      peak_stress_hour: raw.peak_stress_hour ?? null,
      net_load_min_gw: raw.net_load_min_gw,
      net_load_max_gw: raw.net_load_max_gw,
      evening_net_load_ramp_gw: raw.evening_net_load_ramp_gw,
      net_export_gwh: raw.net_export_gwh,
      curtail_risk: raw.curtail_risk,
      bottleneck_note: raw.bottleneck_note,
      day_hourly: byDate[date] ?? null,
      forecast_hourly: byDate[raw.target_date] ?? null,
    };
  }, [data?.dispatch_signal, fallbackDispatch, province.area_code, date]);

  const dayDispatchHourly = dispatchSignal?.day_hourly ?? null;
  const curtailBands = useMemo(() => {
    if (!dayDispatchHourly || !dayDispatchHourly.length) return [];
    return dayDispatchHourly.filter((h) => h.re_curtail_gw >= 0.08);
  }, [dayDispatchHourly]);
  const hoveredDispatchHour = useMemo(() => {
    if (hoverMinute == null || !dayDispatchHourly?.length) return null;
    const hr = Math.min(23, Math.max(0, Math.floor(hoverMinute / 60)));
    return dayDispatchHourly.find((h) => h.hour === hr) ?? null;
  }, [hoverMinute, dayDispatchHourly]);

  const slots = province.slots;
  const priceValues = useMemo(
    () => slots.flatMap((s) => [s.day_ahead, s.real_time]).filter((v): v is number => v != null),
    [slots],
  );
  const priceTicks = useMemo(
    () => (priceValues.length ? nicePriceTicks(Math.min(0, ...priceValues), Math.max(...priceValues), 4) : [0, 100, 200, 300, 400]),
    [priceValues],
  );
  const pLo = priceTicks[0];
  const pHi = priceTicks[priceTicks.length - 1];
  const pRange = Math.max(pHi - pLo, 1e-6);
  const xMin = (minute: number) => (minute / 1440) * 100;
  const yPrice = (v: number) => 94 - ((v - pLo) / pRange) * 86;
  const zeroPriceY = yPrice(0);

  const activeSlot = useMemo(() => {
    if (hoverMinute == null || !slots.length) return null;
    let best = slots[0];
    for (const s of slots) {
      if (Math.abs(s.end - hoverMinute) < Math.abs(best.end - hoverMinute)) best = s;
    }
    return best;
  }, [hoverMinute, slots]);

  // 所有轨道准星统一锁定在同一 X 百分比，保证三轨垂直线 0 偏差
  const guideX = activeSlot ? xMin(activeSlot.end) : hoverMinute != null ? xMin(hoverMinute) : null;

  const pricePath = (field: 'day_ahead' | 'real_time') => {
    let d = '';
    let open = false;
    for (const s of slots) {
      const v = s[field];
      if (v == null) {
        open = false;
        continue;
      }
      const y = yPrice(v).toFixed(2);
      if (!open && s.start === 0) {
        d += `M0.00,${y} L${xMin(s.end).toFixed(2)},${y} `;
      } else {
        d += `${open ? 'L' : 'M'}${xMin(s.end).toFixed(2)},${y} `;
      }
      open = true;
    }
    return d.trim();
  };

  const daAreaPath = useMemo(() => {
    const pts = slots.filter((s): s is PriceSlot & { day_ahead: number } => s.day_ahead != null);
    if (pts.length < 2) return '';
    const base = Math.min(96, Math.max(6, zeroPriceY));
    const startX = pts[0].start === 0 ? 0 : xMin(pts[0].end);
    const prefix = pts[0].start === 0 ? `M0.00,${yPrice(pts[0].day_ahead).toFixed(2)} ` : '';
    const line = pts
      .map((s, i) => `${i === 0 && !prefix ? 'M' : 'L'}${xMin(s.end).toFixed(2)},${yPrice(s.day_ahead).toFixed(2)}`)
      .join(' ');
    return `${prefix}${line} L${xMin(pts[pts.length - 1].end).toFixed(2)},${base.toFixed(2)} L${startX.toFixed(2)},${base.toFixed(2)} Z`;
  }, [slots, zeroPriceY, pLo, pRange]);

  const pickMinute = (track: 'price' | 'power' | 'meteo', e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const m = Math.max(0, Math.min(1440, ((e.clientX - rect.left) / rect.width) * 1440));
    setHoverTrack(track);
    setHoverMinute(m);
  };
  const plotPointerEvents = (track: 'price' | 'power' | 'meteo') => ({
    onPointerMove: (e: PointerEvent<HTMLDivElement>) => pickMinute(track, e),
    onPointerDown: (e: PointerEvent<HTMLDivElement>) => pickMinute(track, e),
  });

  // 轨 2：省域风光出力计算
  const hourly = data?.hourly ?? [];
  const hoveredHour = useMemo(() => {
    if (hoverMinute == null || !hourly.length) return null;
    const targetMin = activeSlot ? (activeSlot.start + activeSlot.end) / 2 : hoverMinute;
    const idx = Math.min(23, Math.max(0, Math.floor(targetMin / 60)));
    return hourly[idx] ?? null;
  }, [hoverMinute, activeSlot, hourly]);

  const peakPowerMw = useMemo(() => (hourly.length ? Math.max(...hourly.map((h) => h.total_mw)) : 0), [hourly]);
  const powerCeil = useMemo(() => niceCeil(Math.max(50, peakPowerMw * 1.08), 100), [peakPowerMw]);
  const useGwAxis = powerCeil >= 1000;
  const totalCapMw = Math.max(data?.grid?.total_capacity_mw ?? 0, powerCeil, 1);
  const yPower = (mw: number) => 96 - (Math.max(0, mw) / powerCeil) * 86;

  const windSpline = useMemo(() => buildMonotoneSpline(hourlyKnots(hourly, (h) => yPower(h.wind_mw))), [hourly, powerCeil]);
  const totalSpline = useMemo(() => buildMonotoneSpline(hourlyKnots(hourly, (h) => yPower(h.total_mw))), [hourly, powerCeil]);
  const solarBandPath = useMemo(() => bandBetweenSplines(totalSpline, windSpline), [totalSpline, windSpline]);

  // 轨 3：物理双轴计算
  const ghiMaxVal = useMemo(() => {
    const vals = hourly
      .flatMap((h) => [h.ghi, h.clear_sky_ghi])
      .filter((v): v is number => v != null);
    return vals.length ? Math.max(...vals) : 0;
  }, [hourly]);
  const ghiCeil = useMemo(() => niceCeil(Math.max(120, ghiMaxVal * 1.1), 200), [ghiMaxVal]);
  const yGhi = (v: number) => 96 - (Math.max(0, v) / ghiCeil) * 86;

  const windSpeedMaxVal = useMemo(() => {
    const vals = hourly.map((h) => h.wind_speed_100m).filter((v): v is number => v != null);
    return vals.length ? Math.max(...vals) : 0;
  }, [hourly]);
  const windSpeedCeil = useMemo(() => niceCeil(Math.max(5, windSpeedMaxVal * 1.12), 6), [windSpeedMaxVal]);
  const yWindSpeed = (v: number) => 96 - (Math.max(0, v) / windSpeedCeil) * 86;

  const tempBounds = useMemo(() => {
    const vals = hourly.map((h) => h.temperature).filter((v): v is number => v != null);
    if (!vals.length) return { min: 0, max: 20, rawMin: null as number | null, rawMax: null as number | null };
    const rMin = Math.min(...vals);
    const rMax = Math.max(...vals);
    let lo = Math.floor((rMin - 1.5) / 2) * 2;
    let hi = Math.ceil((rMax + 1.5) / 2) * 2;
    if (hi - lo < 6) {
      lo -= 2;
      hi += 2;
    }
    return { min: lo, max: hi, rawMin: rMin, rawMax: rMax };
  }, [hourly]);
  const yTemp = (v: number) => 94 - ((v - tempBounds.min) / Math.max(1, tempBounds.max - tempBounds.min)) * 84;
  const yCloud = (v: number) => 96 - (Math.max(0, Math.min(100, v)) / 100) * 86;

  const ghiSpline = useMemo(() => buildMonotoneSpline(hourlyKnots(hourly, (h) => (h.ghi != null ? yGhi(h.ghi) : null))), [hourly, ghiCeil]);
  const clearSkyGhiSpline = useMemo(
    () => buildMonotoneSpline(hourlyKnots(hourly, (h) => (h.clear_sky_ghi != null ? yGhi(h.clear_sky_ghi) : null))),
    [hourly, ghiCeil],
  );
  const hasClearSky = clearSkyGhiSpline.pts.length >= 2;
  const windSpeedSpline = useMemo(
    () => buildMonotoneSpline(hourlyKnots(hourly, (h) => (h.wind_speed_100m != null ? yWindSpeed(h.wind_speed_100m) : null))),
    [hourly, windSpeedCeil],
  );
  const tempSpline = useMemo(
    () => buildMonotoneSpline(hourlyKnots(hourly, (h) => (h.temperature != null ? yTemp(h.temperature) : null))),
    [hourly, tempBounds],
  );
  const cloudSpline = useMemo(
    () => buildMonotoneSpline(hourlyKnots(hourly, (h) => (h.cloud_cover != null ? yCloud(h.cloud_cover) : null))),
    [hourly],
  );

  if (!priceValues.length) {
    return <div className="price-chart-empty">这一天没有价格数据</div>;
  }

  const hasNegPrice = pLo < 0;
  const loadCity = data?.grid?.load_city || '负荷中心';
  const hasTooltip = guideX != null && (activeSlot != null || (showNexus && hoveredHour != null));
  const activeTooltipTrack: 'price' | 'power' | 'meteo' = showNexus && hourly.length > 0 ? hoverTrack : 'price';

  const renderUnifiedTip = (alignBottom = false) => {
    if (!hasTooltip || guideX == null) return null;
    const placeLeft = guideX > 55;
    const slotStartLabel = activeSlot
      ? `${String(Math.floor(activeSlot.start / 60)).padStart(2, '0')}:${String(activeSlot.start % 60).padStart(2, '0')}`
      : '';
    const timeLabel = activeSlot
      ? slotStartLabel === activeSlot.label
        ? activeSlot.label
        : `${slotStartLabel}–${activeSlot.label}`
      : hoveredHour?.time ?? '';
    return (
      <div
        className={`nexus-tip ${alignBottom ? 'align-bottom' : ''}`}
        style={{
          left: placeLeft ? `calc(${guideX}% - 12px)` : `calc(${guideX}% + 12px)`,
          transform: placeLeft ? 'translateX(-100%)' : 'none',
        }}
      >
        <div className="nexus-tip-time">{timeLabel}</div>
        {activeSlot && (
          <div className="nexus-tip-group">
            <div className="nexus-tip-row">
              <span className="nexus-tip-key">
                <i style={{ background: PRICE_COLORS.day_ahead }} />
                日前
              </span>
              <b className="nexus-tip-val">
                {fmtPrice(activeSlot.day_ahead)}
                <small>元/MWh</small>
              </b>
            </div>
            <div className="nexus-tip-row">
              <span className="nexus-tip-key">
                <i style={{ background: PRICE_COLORS.real_time }} />
                实时
              </span>
              <b className="nexus-tip-val">
                {fmtPrice(activeSlot.real_time)}
                <small>元/MWh</small>
              </b>
            </div>
          </div>
        )}
        {showNexus && hoveredHour && (
          <>
            <div className="nexus-tip-group">
              <div className="nexus-tip-row">
                <span className="nexus-tip-key">
                  <i style={{ background: '#0f766e' }} />
                  风光合计
                </span>
                <b className="nexus-tip-val">
                  {fmtPowerShort(hoveredHour.total_mw)}
                  <small>· {hoveredHour.renewable_cf.toFixed(1)}%</small>
                </b>
              </div>
              <div className="nexus-tip-sub">
                风 {fmtPowerShort(hoveredHour.wind_mw)} · 光 {fmtPowerShort(hoveredHour.solar_mw)}
              </div>
            </div>
            <div className="nexus-tip-group">
              <div className="nexus-tip-row">
                <span className="nexus-tip-key">
                  <i style={{ background: '#d97706' }} />
                  GHI
                </span>
                <b className="nexus-tip-val">
                  {hoveredHour.ghi != null ? Math.round(hoveredHour.ghi) : '—'}
                  {hoveredHour.ghi != null &&
                    (hoveredHour.clear_sky_ghi != null && hoveredHour.clear_sky_ghi >= 10 ? (
                      <small>
                        /{Math.round(hoveredHour.clear_sky_ghi)} W/m² · {Math.min(100, Math.round((hoveredHour.ghi / hoveredHour.clear_sky_ghi) * 100))}%
                      </small>
                    ) : (
                      <small>W/m²</small>
                    ))}
                </b>
              </div>
              <div className="nexus-tip-row">
                <span className="nexus-tip-key">
                  <i style={{ background: '#0284c7' }} />
                  100m风
                </span>
                <b className="nexus-tip-val">
                  {hoveredHour.wind_speed_100m != null ? hoveredHour.wind_speed_100m.toFixed(1) : '—'}
                  {hoveredHour.wind_speed_100m != null && <small>m/s</small>}
                </b>
              </div>
              <div className="nexus-tip-row">
                <span className="nexus-tip-key">
                  <i style={{ background: '#e11d48' }} />
                  {loadCity}
                </span>
                <b className="nexus-tip-val">
                  {hoveredHour.temperature != null ? `${hoveredHour.temperature.toFixed(1)}°C` : '—'}
                  {meteoTab === 'temp' && hoveredHour.cloud_cover != null && (
                    <small>云 {Math.round(hoveredHour.cloud_cover)}%</small>
                  )}
                </b>
              </div>
            </div>
          </>
        )}
        {showNexus && hoveredDispatchHour && (
          <div className="nexus-tip-group">
            <div className="nexus-tip-row">
              <span className="nexus-tip-key">
                <i style={{ background: '#64748b' }} />
                净负荷
              </span>
              <b className="nexus-tip-val">
                {hoveredDispatchHour.net_load_gw.toFixed(1)}
                <small>GW</small>
              </b>
            </div>
            {hoveredDispatchHour.re_curtail_gw >= 0.05 && (
              <div className="nexus-tip-row">
                <span className="nexus-tip-key">
                  <i style={{ background: '#cb2634' }} />
                  弃电
                </span>
                <b className="nexus-tip-val is-danger">
                  {hoveredDispatchHour.re_curtail_gw.toFixed(2)}
                  <small>GW</small>
                </b>
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className={`nexus-board ${showNexus ? 'is-three-track' : 'is-single-track'}`} onPointerLeave={() => setHoverMinute(null)}>
      {/* 轨 1：现货出清电价 */}
      <div className={`nexus-pane ${hasTooltip && activeTooltipTrack === 'price' ? 'is-hover-host' : ''}`}>
        <div className="nexus-pane-head">
          <div className="nexus-pane-title">
            {showNexus && <span className="nexus-pane-index">轨 1</span>}
            <strong>现货出清电价</strong>
            <span className="nexus-legend-item">
              <i style={{ background: PRICE_COLORS.day_ahead }} />
              日前出清
            </span>
            <span className="nexus-legend-item">
              <i style={{ background: PRICE_COLORS.real_time }} />
              实时出清
            </span>
            {hasNegPrice && (
              <span className="nexus-legend-item">
                <i className="swatch-neg" />
                负电价区间
              </span>
            )}
            {mechRefPrice != null && mechRefPrice >= pLo && mechRefPrice <= pHi && (
              <span className="nexus-legend-item">
                <i className="swatch-mech" />
                136 存量基准 {mechRefPrice.toFixed(1)}
              </span>
            )}
            {curtailBands.length > 0 && (
              <span className="nexus-legend-item">
                <i className="swatch-curt" />
                联调弃电窗
              </span>
            )}
          </div>
        </div>

        <div className="nexus-pane-row">
          <div className="nexus-axis-y left">
            {priceTicks.map((t) => (
              <span key={t} style={{ top: `${yPrice(t)}%` }}>
                {t}
              </span>
            ))}
          </div>

          <div className="nexus-plot-box nexus-plot-price" {...plotPointerEvents('price')}>
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label={`${province.name}出清电价曲线`}>
              <defs>
                <linearGradient id="qcPriceDaGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#165dff" stopOpacity="0.14" />
                  <stop offset="100%" stopColor="#165dff" stopOpacity="0.01" />
                </linearGradient>
              </defs>
              {curtailBands.map((cb) => (
                <rect
                  key={cb.hour}
                  x={(cb.hour / 24) * 100}
                  y={0}
                  width={100 / 24}
                  height={100}
                  fill="rgba(245, 63, 63, 0.085)"
                />
              ))}
              {hasNegPrice && <rect x={0} y={zeroPriceY} width={100} height={Math.max(0, 100 - zeroPriceY)} fill="rgba(245, 63, 63, 0.055)" />}
              {INNER_HOUR_GUIDES.map((h) => (
                <path key={h} d={`M${(h / 24) * 100} 0V100`} className="nexus-vgrid" vectorEffect="non-scaling-stroke" />
              ))}
              {priceTicks.map((t) => (
                <path key={t} d={`M0 ${yPrice(t)}H100`} className={t === 0 ? 'price-zero' : 'price-grid'} vectorEffect="non-scaling-stroke" />
              ))}
              {mechRefPrice != null && mechRefPrice >= pLo && mechRefPrice <= pHi && (
                <path
                  d={`M0 ${yPrice(mechRefPrice)}H100`}
                  stroke="#d97706"
                  strokeWidth="1.2"
                  strokeDasharray="3 3"
                  opacity="0.85"
                  vectorEffect="non-scaling-stroke"
                />
              )}
              {daAreaPath && <path d={daAreaPath} fill="url(#qcPriceDaGrad)" />}
              <path d={pricePath('day_ahead')} stroke={PRICE_COLORS.day_ahead} className="price-line" vectorEffect="non-scaling-stroke" />
              <path d={pricePath('real_time')} stroke={PRICE_COLORS.real_time} className="price-line" vectorEffect="non-scaling-stroke" />
            </svg>

            {guideX != null && <span className="price-guide" style={{ left: `${guideX}%` }} />}
            {activeSlot && activeSlot.day_ahead != null && guideX != null && (
              <span
                className="nexus-dot"
                style={{ left: `${guideX}%`, top: `${yPrice(activeSlot.day_ahead)}%`, background: PRICE_COLORS.day_ahead }}
              />
            )}
            {activeSlot && activeSlot.real_time != null && guideX != null && (
              <span
                className="nexus-dot"
                style={{ left: `${guideX}%`, top: `${yPrice(activeSlot.real_time)}%`, background: PRICE_COLORS.real_time }}
              />
            )}
            {activeTooltipTrack === 'price' && renderUnifiedTip(false)}
          </div>

          <div className="nexus-axis-y right" aria-hidden="true">
            {showNexus && (
              <>
                <span style={{ top: `${yPrice(pHi)}%` }}>峰</span>
                {pLo <= 0 && pHi >= 0 && <span style={{ top: `${zeroPriceY}%` }}>0</span>}
                <span style={{ top: `${yPrice(pLo)}%` }}>谷</span>
              </>
            )}
          </div>
        </div>
      </div>

      {/* 轨 2 & 轨 3：省域风光出力 + 物理双轴气象驱动 */}
      {showNexus && (
        <>
          {loading && !data ? (
            <div className="nexus-loading-panes">正在加载省域新能源出力与逐时气象驱动曲线…</div>
          ) : error || !hourly.length ? (
            <div className="nexus-loading-panes">{error || data?.weather_error || '该交易日暂未匹配到气象与出力序列'}</div>
          ) : (
            <div className="nexus-subpanes" style={{ opacity: loading ? 0.65 : 1, transition: 'opacity .15s ease' }}>
              {/* 轨 2：省域风光预测出力 */}
              <div className={`nexus-pane ${hasTooltip && activeTooltipTrack === 'power' ? 'is-hover-host' : ''}`}>
                <div className="nexus-pane-head">
                  <div className="nexus-pane-title">
                    <span className="nexus-pane-index">轨 2</span>
                    <strong>省域风光预测出力</strong>
                    <span className="nexus-legend-item">
                      <i className="swatch-area" style={{ background: 'rgba(14, 165, 233, 0.45)', borderColor: '#0284c7' }} />
                      风电出力
                    </span>
                    <span className="nexus-legend-item">
                      <i className="swatch-area" style={{ background: 'rgba(245, 158, 11, 0.45)', borderColor: '#d97706' }} />
                      光伏叠加
                    </span>
                    <span className="nexus-legend-item">
                      <i style={{ background: '#0f766e' }} />
                      合计包络
                    </span>
                  </div>
                  <span className="nexus-pane-meta">
                    {data?.grid && (
                      <>
                        {data.grid.station_count.toLocaleString('zh-CN')} 站 · 风 {(data.grid.wind_capacity_mw / 1000).toFixed(1)} + 光{' '}
                        {(data.grid.solar_capacity_mw / 1000).toFixed(1)} GW ·{' '}
                      </>
                    )}
                    峰值 {fmtPowerShort(peakPowerMw)}（{((peakPowerMw / totalCapMw) * 100).toFixed(1)}%）
                  </span>
                </div>

                <div className="nexus-pane-row">
                  <div className="nexus-axis-y left">
                    <span style={{ top: '10%' }}>{fmtPowerAxis(powerCeil, useGwAxis)}</span>
                    <span style={{ top: '53%' }}>{fmtPowerAxis(powerCeil / 2, useGwAxis)}</span>
                    <span style={{ top: '96%' }}>0</span>
                  </div>

                  <div className="nexus-plot-box nexus-plot-power" {...plotPointerEvents('power')}>
                    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="省域风电与光伏预测出力堆叠曲线">
                      <defs>
                        <linearGradient id="qcWindAreaGrad" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor="#0ea5e9" stopOpacity="0.34" />
                          <stop offset="100%" stopColor="#0ea5e9" stopOpacity="0.08" />
                        </linearGradient>
                        <linearGradient id="qcSolarAreaGrad" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor="#f59e0b" stopOpacity="0.38" />
                          <stop offset="100%" stopColor="#f59e0b" stopOpacity="0.12" />
                        </linearGradient>
                      </defs>
                      {INNER_HOUR_GUIDES.map((h) => (
                        <path key={h} d={`M${(h / 24) * 100} 0V100`} className="nexus-vgrid" vectorEffect="non-scaling-stroke" />
                      ))}
                      <path d="M0 10H100M0 53H100" className="price-grid" vectorEffect="non-scaling-stroke" />
                      <path d="M0 96H100" className="price-zero" vectorEffect="non-scaling-stroke" />
                      <path d={windSpline.areaTo(96)} fill="url(#qcWindAreaGrad)" />
                      <path d={solarBandPath} fill="url(#qcSolarAreaGrad)" />
                      <path d={windSpline.path} stroke="rgba(2, 132, 199, 0.55)" strokeWidth={1.1} fill="none" vectorEffect="non-scaling-stroke" />
                      <path d={totalSpline.path} stroke="#0f766e" strokeWidth={1.85} fill="none" vectorEffect="non-scaling-stroke" />
                    </svg>

                    {guideX != null && <span className="price-guide" style={{ left: `${guideX}%` }} />}
                    {guideX != null && (() => {
                      const yTot = totalSpline.evalAt(guideX);
                      const yW = windSpline.evalAt(guideX);
                      return (
                        <>
                          {yW != null && <span className="nexus-dot sm" style={{ left: `${guideX}%`, top: `${yW}%`, background: '#0284c7' }} />}
                          {yTot != null && <span className="nexus-dot" style={{ left: `${guideX}%`, top: `${yTot}%`, background: '#0f766e' }} />}
                        </>
                      );
                    })()}
                    {activeTooltipTrack === 'power' && renderUnifiedTip(false)}
                  </div>

                  <div className="nexus-axis-y right">
                    <span style={{ top: '10%' }}>{((powerCeil / totalCapMw) * 100).toFixed(0)}%</span>
                    <span style={{ top: '53%' }}>{(((powerCeil / 2) / totalCapMw) * 100).toFixed(0)}%</span>
                    <span style={{ top: '96%' }}>0%</span>
                  </div>
                </div>
              </div>

              {/* 轨 3：物理双轴关键气象驱动 */}
              <div className={`nexus-pane ${hasTooltip && activeTooltipTrack === 'meteo' ? 'is-hover-host' : ''}`}>
                <div className="nexus-pane-head">
                  <div className="nexus-pane-title">
                    <span className="nexus-pane-index">轨 3</span>
                    <strong>关键气象驱动</strong>
                    <div className="nexus-subtabs" role="tablist" aria-label="气象要素维度">
                      <button
                        type="button"
                        role="tab"
                        aria-selected={meteoTab === 'resource'}
                        className={meteoTab === 'resource' ? 'active' : ''}
                        onClick={() => setMeteoTab('resource')}
                      >
                        风光资源
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={meteoTab === 'temp'}
                        className={meteoTab === 'temp' ? 'active' : ''}
                        onClick={() => setMeteoTab('temp')}
                      >
                        气温云量
                      </button>
                    </div>
                    {meteoTab === 'resource' ? (
                      <>
                        <span className="nexus-legend-item">
                          <i className="swatch-area" style={{ background: 'rgba(245, 158, 11, 0.35)', borderColor: '#d97706' }} />
                          GHI (W/m²)
                        </span>
                        {hasClearSky && (
                          <span className="nexus-legend-item">
                            <i className="swatch-dashed" />
                            晴空
                          </span>
                        )}
                        <span className="nexus-legend-item">
                          <i style={{ background: '#0284c7' }} />
                          100m 风速 (m/s)
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="nexus-legend-item">
                          <i style={{ background: '#e11d48' }} />
                          {loadCity} 气温 (°C)
                        </span>
                        <span className="nexus-legend-item">
                          <i className="swatch-area" style={{ background: 'rgba(100, 116, 139, 0.25)', borderColor: '#64748b' }} />
                          总云量 (%)
                        </span>
                      </>
                    )}
                  </div>
                  {tempBounds.rawMin != null && tempBounds.rawMax != null && (
                    <span className="nexus-pane-meta">
                      {loadCity} {Math.round(tempBounds.rawMin)}°–{Math.round(tempBounds.rawMax)}°C
                    </span>
                  )}
                </div>

                <div className="nexus-pane-row">
                  {meteoTab === 'resource' ? (
                    <>
                      <div className="nexus-axis-y left accent-amber">
                        <span style={{ top: '10%' }}>{Math.round(ghiCeil)}</span>
                        <span style={{ top: '53%' }}>{Math.round(ghiCeil / 2)}</span>
                        <span style={{ top: '96%' }}>0</span>
                      </div>

                      <div className="nexus-plot-box nexus-plot-meteo" {...plotPointerEvents('meteo')}>
                        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="短波辐射、晴空理论辐射与100米风速双轴曲线">
                          <defs>
                            <linearGradient id="qcGhiGrad" x1="0" y1="0" x2="0" y2="1">
                              <stop offset="0%" stopColor="#f59e0b" stopOpacity="0.28" />
                              <stop offset="100%" stopColor="#f59e0b" stopOpacity="0.02" />
                            </linearGradient>
                          </defs>
                          {INNER_HOUR_GUIDES.map((h) => (
                            <path key={h} d={`M${(h / 24) * 100} 0V100`} className="nexus-vgrid" vectorEffect="non-scaling-stroke" />
                          ))}
                          <path d="M0 10H100M0 53H100" className="price-grid" vectorEffect="non-scaling-stroke" />
                          <path d="M0 96H100" className="price-zero" vectorEffect="non-scaling-stroke" />
                          <path d={ghiSpline.areaTo(96)} fill="url(#qcGhiGrad)" />
                          {hasClearSky && (
                            <path
                              d={clearSkyGhiSpline.path}
                              stroke="rgba(217, 119, 6, 0.65)"
                              strokeWidth={1.35}
                              strokeDasharray="4 3"
                              fill="none"
                              vectorEffect="non-scaling-stroke"
                            />
                          )}
                          <path d={ghiSpline.path} stroke="#d97706" strokeWidth={1.7} fill="none" vectorEffect="non-scaling-stroke" />
                          <path d={windSpeedSpline.path} stroke="#0284c7" strokeWidth={1.85} fill="none" vectorEffect="non-scaling-stroke" />
                        </svg>

                        {guideX != null && <span className="price-guide" style={{ left: `${guideX}%` }} />}
                        {guideX != null && (() => {
                          const yCs = hasClearSky ? clearSkyGhiSpline.evalAt(guideX) : null;
                          const yG = ghiSpline.evalAt(guideX);
                          const yW = windSpeedSpline.evalAt(guideX);
                          return (
                            <>
                              {yCs != null && (hoveredHour?.clear_sky_ghi ?? 0) > 5 && (
                                <span
                                  className="nexus-dot sm"
                                  style={{ left: `${guideX}%`, top: `${yCs}%`, background: '#fff', borderColor: '#d97706' }}
                                />
                              )}
                              {yG != null && <span className="nexus-dot sm" style={{ left: `${guideX}%`, top: `${yG}%`, background: '#d97706' }} />}
                              {yW != null && <span className="nexus-dot" style={{ left: `${guideX}%`, top: `${yW}%`, background: '#0284c7' }} />}
                            </>
                          );
                        })()}
                        {activeTooltipTrack === 'meteo' && renderUnifiedTip(true)}
                      </div>

                      <div className="nexus-axis-y right accent-sky">
                        <span style={{ top: '10%' }}>{windSpeedCeil}m/s</span>
                        <span style={{ top: '53%' }}>{(windSpeedCeil / 2).toFixed(windSpeedCeil % 2 ? 1 : 0)}</span>
                        <span style={{ top: '96%' }}>0</span>
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="nexus-axis-y left accent-rose">
                        <span style={{ top: '10%' }}>{tempBounds.max}°</span>
                        <span style={{ top: '52%' }}>{((tempBounds.max + tempBounds.min) / 2).toFixed(0)}°</span>
                        <span style={{ top: '94%' }}>{tempBounds.min}°</span>
                      </div>

                      <div className="nexus-plot-box nexus-plot-meteo" {...plotPointerEvents('meteo')}>
                        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="负荷中心气温与云量曲线">
                          <defs>
                            <linearGradient id="qcTempGrad" x1="0" y1="0" x2="0" y2="1">
                              <stop offset="0%" stopColor="#e11d48" stopOpacity="0.18" />
                              <stop offset="100%" stopColor="#e11d48" stopOpacity="0.01" />
                            </linearGradient>
                          </defs>
                          {INNER_HOUR_GUIDES.map((h) => (
                            <path key={h} d={`M${(h / 24) * 100} 0V100`} className="nexus-vgrid" vectorEffect="non-scaling-stroke" />
                          ))}
                          <path d="M0 10H100M0 52H100M0 94H100" className="price-grid" vectorEffect="non-scaling-stroke" />
                          <path d={cloudSpline.areaTo(96)} fill="rgba(148, 163, 184, 0.2)" />
                          <path d={tempSpline.areaTo(94)} fill="url(#qcTempGrad)" />
                          <path d={tempSpline.path} stroke="#e11d48" strokeWidth={1.85} fill="none" vectorEffect="non-scaling-stroke" />
                        </svg>

                        {guideX != null && <span className="price-guide" style={{ left: `${guideX}%` }} />}
                        {guideX != null && (() => {
                          const yT = tempSpline.evalAt(guideX);
                          return yT != null ? <span className="nexus-dot" style={{ left: `${guideX}%`, top: `${yT}%`, background: '#e11d48' }} /> : null;
                        })()}
                        {activeTooltipTrack === 'meteo' && renderUnifiedTip(true)}
                      </div>

                      <div className="nexus-axis-y right">
                        <span style={{ top: '10%' }}>100%</span>
                        <span style={{ top: '53%' }}>50%</span>
                        <span style={{ top: '96%' }}>0%</span>
                      </div>
                    </>
                  )}
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {/* 唯一共享底部时间轴（独立预留 28px 高度，绝不挤压下方归因卡片） */}
      <div className="nexus-xaxis-row">
        <span />
        <div className="nexus-xaxis-track">
          {HOUR_TICKS.map((h) => (
            <span key={h} className={h % 6 ? 'minor' : ''} style={{ left: `${(h / 24) * 100}%` }}>
              {String(h).padStart(2, '0')}:00
            </span>
          ))}
        </div>
        <span />
      </div>

      {/* 38 节点联调 · 省网净负荷与动态弃电风险信号 */}
      {showNexus && dispatchSignal && (() => {
        const dispatchHourly = dispatchSignal.forecast_hourly?.length
          ? dispatchSignal.forecast_hourly
          : dispatchSignal.day_hourly;
        const minNetLoadPt = dispatchHourly?.length
          ? dispatchHourly.reduce((best, h) => (h.net_load_gw < best.net_load_gw ? h : best), dispatchHourly[0])
          : null;
        return (
          <div
            className={`nexus-dispatch-strip risk-${dispatchSignal.curtail_risk}`}
            onPointerEnter={() => setHoverMinute(null)}
          >
            <div className="nexus-dispatch-head">
              <div className="nexus-dispatch-title">
                <span className="nexus-dispatch-tag">38 节点联合调度</span>
                <span>
                  {province.name} · <b>{dispatchSignal.region}</b>电网 · <b>{dispatchSignal.target_date}</b>
                </span>
              </div>
              <span className={`nexus-dispatch-risk risk-${dispatchSignal.curtail_risk}`}>
                {dispatchSignal.curtail_risk === 'high'
                  ? '弃电触底高风险'
                  : dispatchSignal.curtail_risk === 'medium'
                  ? '局部弃电预警'
                  : '消纳顺畅'}
              </span>
            </div>
            <div className="nexus-dispatch-metrics">
              <div className="nexus-dispatch-metric">
                <span>消纳率 / 弃电</span>
                <strong className={dispatchSignal.re_util_pct < 92 ? 'warn' : ''}>
                  {dispatchSignal.re_util_pct.toFixed(1)}% · {dispatchSignal.curtail_gwh.toFixed(1)} GWh
                </strong>
                {(dispatchSignal.curtail_hours > 0 || dispatchSignal.peak_curtail_gw >= 0.05) && (
                  <small>
                    触底 {dispatchSignal.curtail_hours}h · 峰弃 {dispatchSignal.peak_curtail_gw.toFixed(2)} GW
                  </small>
                )}
              </div>
              <div className="nexus-dispatch-metric">
                <span>净负荷谷值</span>
                <strong>{dispatchSignal.net_load_min_gw.toFixed(1)} GW</strong>
                {minNetLoadPt && <small>{String(minNetLoadPt.hour).padStart(2, '0')}:00 谷底</small>}
              </div>
              <div className="nexus-dispatch-metric">
                <span>午谷 → 晚峰爬坡</span>
                <strong>+{dispatchSignal.evening_net_load_ramp_gw.toFixed(1)} GW</strong>
                <small>
                  峰值 {dispatchSignal.net_load_max_gw.toFixed(1)} GW
                  {dispatchSignal.peak_stress_hour != null
                    ? ` · 晚峰 ${String(dispatchSignal.peak_stress_hour).padStart(2, '0')}:00`
                    : ''}
                </small>
              </div>
              <div className="nexus-dispatch-metric">
                <span>省间净送受</span>
                <strong>{formatNetExchangeGwh(dispatchSignal.net_export_gwh)}</strong>
                {normalizeZero(dispatchSignal.net_export_gwh, 1) !== 0 && (
                  <small>
                    日均 {(Math.abs(dispatchSignal.net_export_gwh) / (dispatchSignal.forecast_hourly?.length || 24)).toFixed(1)} GW
                  </small>
                )}
              </div>
            </div>
            {dispatchSignal.bottleneck_note && (
              <p className="nexus-dispatch-note">省内分化：{dispatchSignal.bottleneck_note}</p>
            )}
          </div>
        );
      })()}

      {/* 当日气象 × 电价归因摘要 */}
      {showNexus && data?.insights && data.insights.length > 0 && (() => {
        const cleaned =
          data.correlation_power_price != null && data.insights.length > 1
            ? data.insights.filter((line) => !/(?:负|正)相关（r\s*=/.test(line))
            : data.insights;
        const rows = (cleaned.length ? cleaned : data.insights).map(parseInsightRow);
        return (
          <div className="nexus-insights" onPointerEnter={() => setHoverMinute(null)}>
            <div className="nexus-insights-head">
              <span className="nexus-insights-tag">当日气象 × 电价归因</span>
              {data.correlation_power_price != null && (
                <span className="nexus-insights-sub">
                  出力×电价 <b>r = {formatSignedNumber(data.correlation_power_price, 2)}</b>
                </span>
              )}
            </div>
            <div className="nexus-insights-list">
              {rows.map((row, i) => (
                <div key={i} className="nexus-insight-row">
                  <span className={`nexus-insight-chip tone-${row.tone}`}>{row.label}</span>
                  <span>{renderHighlightedInsight(row.text)}</span>
                </div>
              ))}
            </div>
          </div>
        );
      })()}

      {/* 异常交易日 AI + 全网情报归因（仅异常日出现） */}
      {data?.ai_attribution && (
        <div className="nexus-ai-attr" onPointerEnter={() => setHoverMinute(null)}>
          <div className="nexus-ai-attr-head">
            <span className="nexus-ai-attr-badge">异常交易日归因</span>
            <span className="nexus-ai-attr-driver">{data.ai_attribution.primary_driver_label}</span>
            {data.ai_attribution.trigger_tags.map((tag) => (
              <span key={tag} className="nexus-ai-attr-chip">{tag}</span>
            ))}
            <span className={`nexus-ai-attr-conf conf-${data.ai_attribution.confidence}`}>
              {data.ai_attribution.confidence === 'high' ? '高置信' : data.ai_attribution.confidence === 'medium' ? '中置信' : '待核验'}
            </span>
          </div>
          {data.ai_attribution.summary && <p className="nexus-ai-attr-summary">{data.ai_attribution.summary}</p>}
          {data.ai_attribution.factors.length > 0 && (
            <ul className="nexus-ai-attr-factors">
              {data.ai_attribution.factors.map((f, i) => (
                <li key={i}>{f}</li>
              ))}
            </ul>
          )}
          {data.ai_attribution.sources.length > 0 && (
            <div className="nexus-ai-attr-sources">
              {data.ai_attribution.sources.map((src) => (
                <a key={src.url} href={src.url} target="_blank" rel="noopener noreferrer">
                  {src.title}
                </a>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function RiskRadarCard({
  curveCodes,
  activeAreaCode,
  embedded = false,
  onSelectArea,
}: {
  curveCodes?: Set<string>;
  activeAreaCode?: string;
  embedded?: boolean;
  onSelectArea: (areaCode: string) => void;
}) {
  const [data, setData] = useState<RadarResponse | null>(() => radarCache);
  const [loading, setLoading] = useState(() => !radarCache);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<'focus' | 'valley' | 'peak' | 'curtail' | 'all'>('focus');

  useEffect(() => {
    if (radarCache) return;
    const abort = new AbortController();
    fetchJson<RadarResponse>('/api/price/risk-radar', { signal: abort.signal, timeout: 30000 })
      .then((res) => {
        radarCache = res;
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '明日风险雷达暂不可用');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, []);

  const badgeLabel = (level: 'high' | 'medium' | 'low') => (level === 'high' ? '高' : level === 'medium' ? '中' : '低');
  const highValleyCount = data?.high_valley_count ?? data?.items.filter((i) => i.valley_risk === 'high').length ?? 0;
  const highPeakCount = data?.high_peak_count ?? data?.items.filter((i) => i.peak_risk === 'high').length ?? 0;
  const highCurtailCount = data?.high_curtail_count ?? data?.items.filter((i) => i.dispatch_curtail_risk === 'high').length ?? 0;

  const visibleItems = useMemo(() => {
    if (!data) return [];
    if (filter === 'all') return data.items;
    if (filter === 'valley') return data.items.filter((i) => i.valley_risk === 'high');
    if (filter === 'peak') return data.items.filter((i) => i.peak_risk === 'high');
    if (filter === 'curtail') return data.items.filter((i) => i.dispatch_curtail_risk === 'high');
    const flagged = data.items.filter(
      (i) => i.valley_risk !== 'low' || i.peak_risk !== 'low' || i.dispatch_curtail_risk === 'high',
    );
    return (flagged.length ? flagged : data.items).slice(0, 8);
  }, [data, filter]);

  const filterBar = data && (
    <div className={embedded ? 'radar-embedded-bar' : 'radar-head-actions'}>
      <button
        type="button"
        className={`radar-filter-pill${filter === 'focus' ? ' active' : ''}`}
        onClick={() => setFilter('focus')}
      >
        重点预警
      </button>
      <button
        type="button"
        className={`radar-filter-pill valley${filter === 'valley' ? ' active' : ''}`}
        onClick={() => setFilter(filter === 'valley' ? 'focus' : 'valley')}
      >
        深谷高危 {highValleyCount}
      </button>
      <button
        type="button"
        className={`radar-filter-pill peak${filter === 'peak' ? ' active' : ''}`}
        onClick={() => setFilter(filter === 'peak' ? 'focus' : 'peak')}
      >
        晚峰高危 {highPeakCount}
      </button>
      {highCurtailCount > 0 && (
        <button
          type="button"
          className={`radar-filter-pill curtail${filter === 'curtail' ? ' active' : ''}`}
          onClick={() => setFilter(filter === 'curtail' ? 'focus' : 'curtail')}
        >
          弃电高危 {highCurtailCount}
        </button>
      )}
      <button
        type="button"
        className={`radar-filter-pill${filter === 'all' ? ' active' : ''}`}
        onClick={() => setFilter(filter === 'all' ? 'focus' : 'all')}
      >
        全部 {data.items.length} 省
      </button>
      {embedded && data.target_date && <span className="radar-embedded-date">目标日 {data.target_date}</span>}
    </div>
  );

  const body = loading && !data ? (
    <div className="nexus-empty">正在扫描明日全国风险信号…</div>
  ) : error ? (
    <div className="nexus-empty">{error}</div>
  ) : visibleItems.length === 0 ? (
    <div className="nexus-empty">当前筛选条件下暂无风险省份</div>
  ) : (
    <div className={`radar-grid${embedded ? ' is-embedded' : ''}`}>
      {visibleItems.map((item) => {
        const clickable = curveCodes ? curveCodes.has(item.area_code) : true;
        const selected = activeAreaCode === item.area_code;
        const curtailHours = item.dispatch_curtail_hours ?? 0;
        const negDays = item.hist_neg_days ?? 0;
        const bottleneck = item.dispatch_bottleneck_note?.trim() || '';
        const hasSignals = curtailHours > 0 || negDays > 0 || Boolean(bottleneck);
        return (
          <div
            key={item.area_code}
            className={`radar-item${clickable ? ' clickable' : ''}${selected ? ' is-selected' : ''}`}
            onClick={() => {
              if (clickable) onSelectArea(item.area_code);
            }}
          >
            <div className="radar-item-head">
              <div className="radar-item-title">
                <strong>{item.name}</strong>
                {item.load_city && <span className="radar-item-city">{item.load_city}</span>}
              </div>
              <div className="radar-badges">
                <span className={`radar-badge valley-${item.valley_risk}`}>深谷·{badgeLabel(item.valley_risk)}</span>
                <span className={`radar-badge peak-${item.peak_risk}`}>晚峰·{badgeLabel(item.peak_risk)}</span>
              </div>
            </div>

            <div className="radar-kpi-grid">
              <div className="radar-kpi">
                <span>午间风光</span>
                <strong>{item.midday_cf.toFixed(0)}%</strong>
              </div>
              <div className="radar-kpi">
                <span>晚峰回落</span>
                <strong>-{item.evening_drop_cf.toFixed(0)}%</strong>
              </div>
              <div className="radar-kpi">
                <span>负荷气温</span>
                <strong>
                  {item.temp_min != null && item.temp_max != null
                    ? `${Math.round(item.temp_min)}°/${Math.round(item.temp_max)}°C`
                    : '—'}
                </strong>
              </div>
            </div>

            {item.dispatch_util_pct != null && (
              <div className="radar-kpi-grid is-dispatch">
                <div className="radar-kpi">
                  <span>联调消纳</span>
                  <strong className={item.dispatch_util_pct < 92 ? 'warn' : ''}>{item.dispatch_util_pct.toFixed(1)}%</strong>
                </div>
                <div className="radar-kpi">
                  <span>预计弃电</span>
                  <strong className={(item.dispatch_curtail_gwh ?? 0) >= 5 ? 'warn' : ''}>
                    {item.dispatch_curtail_gwh != null ? `${item.dispatch_curtail_gwh.toFixed(1)} GWh` : '—'}
                  </strong>
                </div>
                <div className="radar-kpi">
                  <span>省间通道</span>
                  <strong
                    title={
                      item.dispatch_net_export_gwh != null
                        ? `省间${formatNetExchangeGwh(item.dispatch_net_export_gwh)}`
                        : undefined
                    }
                  >
                    {item.dispatch_net_export_gwh != null
                      ? formatNetExchangeGwh(item.dispatch_net_export_gwh, {
                          digits: 0,
                          compact: true,
                          shortUnit: true,
                        })
                      : '—'}
                  </strong>
                </div>
              </div>
            )}

            {hasSignals && (
              <div className="radar-signals">
                {curtailHours > 0 && (
                  <span className={`radar-signal-chip ${curtailHours >= 4 ? 'warn' : ''}`}>触底 {curtailHours}h</span>
                )}
                {negDays > 0 && <span className="radar-signal-chip valley">近14天 {negDays}天负价</span>}
                {bottleneck && (
                  <span className="radar-signal-note" title={bottleneck}>
                    {bottleneck}
                  </span>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );

  if (embedded) {
    return (
      <div className="radar-embedded-wrap">
        {filterBar}
        {body}
      </div>
    );
  }

  return (
    <section className="price-card">
      <div className="price-section-head">
        <h2>明日高 / 负电价风险雷达{data?.target_date ? ` · ${data.target_date}` : ''}</h2>
        {filterBar}
      </div>
      {body}
    </section>
  );
}

export function CompareAndMapView({
  provinces,
  averages = [],
  date,
  dateLabel,
  activeAreaCode,
  onSelectProvinceForDetail,
}: {
  provinces: PriceProvince[];
  averages?: PriceAverage[];
  date: string;
  dateLabel?: string;
  activeAreaCode?: string;
  onSelectProvinceForDetail: (areaCode: string) => void;
}) {
  const [topMode, setTopMode] = useState<'map' | 'averages'>(() => (provinces.length > 0 ? 'map' : 'averages'));
  const [avgQuery, setAvgQuery] = useState('');
  const [mapMetric, setMapMetric] = useState<'avg' | 'spread' | 'neg'>('spread');
  const [marketKind, setMarketKind] = useState<'day_ahead' | 'real_time'>('day_ahead');
  const [picked, setPicked] = useState<string[]>(() => {
    const preferred = ['320000000000', '370000000000', '440000000000', '140000000000'];
    const avail = provinces.map((p) => p.area_code);
    const chosen = preferred.filter((c) => avail.includes(c));
    return chosen.length >= 2 ? chosen.slice(0, 3) : avail.slice(0, 3);
  });
  const [compareData, setCompareData] = useState<CompareResponse | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  useEffect(() => {
    if (provinces.length === 0 && averages.length > 0) {
      setTopMode('averages');
    } else if (provinces.length > 0 && averages.length === 0) {
      setTopMode('map');
    }
  }, [provinces.length, averages.length]);

  useEffect(() => {
    const avail = new Set(provinces.map((p) => p.area_code));
    setPicked((prev) => {
      const kept = prev.filter((c) => avail.has(c));
      if (kept.length >= 1) return kept;
      return provinces.slice(0, 3).map((p) => p.area_code);
    });
  }, [provinces]);

  const areasParam = picked.join(',');
  useEffect(() => {
    if (!areasParam || provinces.length === 0) {
      setCompareData(null);
      return;
    }
    const abort = new AbortController();
    fetchJson<CompareResponse>(`/api/price/compare?areas=${encodeURIComponent(areasParam)}&date=${encodeURIComponent(date)}`, {
      signal: abort.signal,
      timeout: 15000,
    })
      .then(setCompareData)
      .catch(() => {});
    return () => abort.abort();
  }, [areasParam, date, provinces.length]);

  const toggleProvince = (code: string) => {
    setPicked((prev) => {
      if (prev.includes(code)) return prev.length > 1 ? prev.filter((c) => c !== code) : prev;
      return prev.length >= 6 ? [...prev.slice(1), code] : [...prev, code];
    });
  };

  const curveCodeSet = useMemo(() => new Set(provinces.map((p) => p.area_code)), [provinces]);
  const topAvgAbs = useMemo(
    () => Math.max(...averages.map((a) => Math.abs(a.day_ahead ?? 0)), 1),
    [averages],
  );
  const filteredAverages = useMemo(() => {
    const q = avgQuery.trim();
    if (!q) return averages;
    return averages.filter((a) => a.area_name.includes(q));
  }, [averages, avgQuery]);

  const mapValues = useMemo(() => {
    const result: Record<string, GridMapDatum> = {};
    for (const p of provinces) {
      const known = p.slots.filter((s) => s.day_ahead != null);
      if (!known.length) continue;
      let sumW = 0;
      let sumV = 0;
      let mn = Infinity;
      let mx = -Infinity;
      let negMin = 0;
      for (const s of known) {
        const w = s.end - s.start;
        const v = s.day_ahead!;
        sumV += v * w;
        sumW += w;
        if (v < mn) mn = v;
        if (v > mx) mx = v;
        if (v < 0) negMin += w;
      }
      const avg = sumW ? sumV / sumW : 0;
      const spread = mx - mn;
      const negHours = negMin / 60;
      const val = mapMetric === 'avg' ? avg : mapMetric === 'spread' ? spread : negHours;
      const provCode = p.area_code.slice(0, 6);
      const displayValue =
        mapMetric === 'avg'
          ? `日前均价 ${avg.toFixed(1)} 元/MWh`
          : mapMetric === 'spread'
            ? `峰谷价差 ${spread.toFixed(1)} 元/MWh`
            : `负价时长 ${negHours.toFixed(2)} 小时`;
      result[provCode] = {
        value: val,
        displayValue,
        label: p.name,
        sub: `最高 ${mx.toFixed(0)} / 最低 ${mn.toFixed(0)} 元/MWh`,
        areaCode: p.area_code,
      };
    }
    return result;
  }, [provinces, mapMetric]);

  const series = compareData?.series ?? [];
  const allVals = series.flatMap((s) => s[marketKind]).filter((v): v is number => v != null);
  const ticks = allVals.length ? nicePriceTicks(Math.min(0, ...allVals), Math.max(...allVals)) : [0, 100, 200, 300, 400];
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const range = Math.max(hi - lo, 1);
  const x = (i: number) => ((i + 0.5) / 96) * 100;
  const y = (v: number) => 94 - ((v - lo) / range) * 86;
  const path = (arr: (number | null)[]) => {
    let d = '';
    let open = false;
    arr.forEach((v, i) => {
      if (v == null) {
        open = false;
        return;
      }
      d += `${open ? 'L' : 'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;
      open = true;
    });
    return d.trim();
  };
  const pickSlot = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setHoverIdx(Math.min(95, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * 96))));
  };
  const slotLabel = (i: number) => {
    const m = (i + 1) * 15;
    return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
  };

  return (
    <>
      <section className="price-card">
        <div className="price-section-head compare-top-head">
          <div className="compare-top-left">
            <h2>{topMode === 'map' ? `全国电力现货地图 · ${dateLabel || date}` : `各省日均价与机制价 · ${dateLabel || date}`}</h2>
            {provinces.length > 0 && averages.length > 0 && (
              <div className="nexus-model-tabs" role="tablist" aria-label="全国视图切换">
                <button
                  type="button"
                  role="tab"
                  aria-selected={topMode === 'map'}
                  className={topMode === 'map' ? 'active' : ''}
                  onClick={() => setTopMode('map')}
                >
                  地图分布
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={topMode === 'averages'}
                  className={topMode === 'averages' ? 'active' : ''}
                  onClick={() => setTopMode('averages')}
                >
                  日均价表 ({averages.length})
                </button>
              </div>
            )}
          </div>

          {topMode === 'map' && provinces.length > 0 ? (
            <div className="nexus-model-tabs" role="group" aria-label="地图填色指标">
              {(
                [
                  ['spread', '日前峰谷价差'],
                  ['avg', '日前日均价'],
                  ['neg', '负电价时长'],
                ] as const
              ).map(([id, label]) => (
                <button key={id} type="button" className={mapMetric === id ? 'active' : ''} onClick={() => setMapMetric(id)}>
                  {label}
                </button>
              ))}
            </div>
          ) : (
            <div className="compare-avg-actions">
              <span className="compare-unit-tag">元/MWh</span>
              <input
                type="search"
                className="compare-search-input"
                placeholder="筛选省份…"
                value={avgQuery}
                onChange={(e) => setAvgQuery(e.target.value)}
                aria-label="筛选省份"
              />
            </div>
          )}
        </div>

        {topMode === 'map' && provinces.length > 0 ? (
          <ChinaGridMap
            title={mapMetric === 'spread' ? '各省日前峰谷价差分布' : mapMetric === 'avg' ? '各省日前日均价分布' : '各省日前负电价时长分布'}
            unit={mapMetric === 'neg' ? '小时' : '元/MWh'}
            palette={mapMetric === 'neg' ? 'amber' : 'blue'}
            values={mapValues}
            selectedProvinceCode={activeAreaCode?.slice(0, 6)}
            onSelect={(areaCode) => onSelectProvinceForDetail(areaCode)}
          />
        ) : (
          <div className="price-table-wrap is-scroll-table">
            <table className="price-table">
              <thead>
                <tr>
                  <th>地区</th>
                  <th className="bar-col">日前均价</th>
                  <th>实时均价</th>
                  <th>光伏机制价</th>
                  <th>风电机制价</th>
                  {provinces.length > 0 && <th>对比</th>}
                </tr>
              </thead>
              <tbody>
                {filteredAverages.map((a) => {
                  const hasCurve = curveCodeSet.has(a.area_code);
                  const active = hasCurve && a.area_code === activeAreaCode;
                  const isPicked = picked.includes(a.area_code);
                  return (
                    <tr
                      key={a.area_code}
                      className={`${hasCurve ? 'has-curve' : ''}${active ? ' active' : ''}`}
                      tabIndex={hasCurve ? 0 : undefined}
                      aria-selected={hasCurve ? active : undefined}
                      onClick={hasCurve ? () => onSelectProvinceForDetail(a.area_code) : undefined}
                      onKeyDown={
                        hasCurve
                          ? (e) => {
                              if (e.key === 'Enter' || e.key === ' ') {
                                e.preventDefault();
                                onSelectProvinceForDetail(a.area_code);
                              }
                            }
                          : undefined
                      }
                    >
                      <td>{a.area_name}</td>
                      <td className="bar-col">
                        <div>
                          <span className="price-bar">
                            <i className={(a.day_ahead ?? 0) < 0 ? 'negative' : ''} style={{ width: `${(Math.abs(a.day_ahead ?? 0) / topAvgAbs) * 100}%` }} />
                          </span>
                          <b>{fmtPrice(a.day_ahead)}</b>
                        </div>
                      </td>
                      <td>{fmtPrice(a.real_time)}</td>
                      <td>{fmtPrice(a.solar_mechanism_price)}</td>
                      <td>{fmtPrice(a.wind_mechanism_price)}</td>
                      {provinces.length > 0 && (
                        <td>
                          {hasCurve ? (
                            <button
                              type="button"
                              className={`compare-pick-btn${isPicked ? ' active' : ''}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleProvince(a.area_code);
                              }}
                            >
                              {isPicked ? '已对比' : '+ 对比'}
                            </button>
                          ) : (
                            '—'
                          )}
                        </td>
                      )}
                    </tr>
                  );
                })}
                {filteredAverages.length === 0 && (
                  <tr>
                    <td colSpan={provinces.length > 0 ? 6 : 5} className="compare-empty-cell">
                      无匹配省份
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {provinces.length > 0 && (
        <section className="price-card">
          <div className="price-section-head compare-top-head">
            <div className="compare-top-left">
              <h2>跨省分时电价对比</h2>
              {compareData?.max_inter_province_spread != null && (
                <span className="compare-spread-badge">
                  最大跨省价差 <b>{compareData.max_inter_province_spread.toFixed(1)}</b> 元/MWh · {compareData.max_inter_province_time}
                </span>
              )}
            </div>
            <div className="nexus-model-tabs">
              <button type="button" className={marketKind === 'day_ahead' ? 'active' : ''} onClick={() => setMarketKind('day_ahead')}>
                日前电价
              </button>
              <button type="button" className={marketKind === 'real_time' ? 'active' : ''} onClick={() => setMarketKind('real_time')}>
                实时电价
              </button>
            </div>
          </div>

          <div className="compare-chips">
            {provinces.map((p) => {
              const idx = picked.indexOf(p.area_code);
              const active = idx >= 0;
              return (
                <button
                  key={p.area_code}
                  type="button"
                  className={`compare-chip ${active ? 'active' : ''}`}
                  style={active ? { borderColor: COMPARE_COLORS[idx % COMPARE_COLORS.length], color: COMPARE_COLORS[idx % COMPARE_COLORS.length] } : undefined}
                  onClick={() => toggleProvince(p.area_code)}
                >
                  {active && <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />}
                  {p.name}
                </button>
              );
            })}
          </div>

          {allVals.length > 0 ? (
            <>
              <div className="price-legend">
                {series.map((s, idx) => (
                  <span key={s.area_code}>
                    <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                    {s.name}
                  </span>
                ))}
                <em>元/MWh</em>
              </div>
              <div className="price-chart">
                <div className="price-chart-y">
                  {ticks.map((t) => (
                    <span key={t} style={{ top: `${y(t)}%` }}>
                      {t}
                    </span>
                  ))}
                </div>
                <div className="price-chart-plot nexus-plot-box" onPointerMove={pickSlot} onPointerDown={pickSlot} onPointerLeave={() => setHoverIdx(null)}>
                  <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="跨省现货电价叠加对比曲线">
                    {INNER_HOUR_GUIDES.map((h) => (
                      <path key={h} d={`M${(h / 24) * 100} 0V100`} className="nexus-vgrid" vectorEffect="non-scaling-stroke" />
                    ))}
                    {ticks.map((t) => (
                      <path key={t} d={`M0 ${y(t)}H100`} className={t === 0 ? 'price-zero' : 'price-grid'} vectorEffect="non-scaling-stroke" />
                    ))}
                    {series.map((s, idx) => (
                      <path
                        key={s.area_code}
                        d={path(s[marketKind])}
                        stroke={COMPARE_COLORS[idx % COMPARE_COLORS.length]}
                        className="price-line"
                        vectorEffect="non-scaling-stroke"
                      />
                    ))}
                  </svg>
                  {hoverIdx != null && (
                    <>
                      <span className="price-guide" style={{ left: `${x(hoverIdx)}%` }} />
                      {series.map((s, idx) => {
                        const v = s[marketKind][hoverIdx];
                        if (v == null) return null;
                        return (
                          <span
                            key={s.area_code}
                            className="nexus-dot sm"
                            style={{ left: `${x(hoverIdx)}%`, top: `${y(v)}%`, background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }}
                          />
                        );
                      })}
                      <div
                        className="price-tip"
                        style={{
                          left: `${x(hoverIdx)}%`,
                          transform: `translateX(${hoverIdx > 72 ? '-100%' : hoverIdx < 24 ? '0' : '-50%'})`,
                        }}
                      >
                        <strong>{slotLabel(hoverIdx)}</strong>
                        {series.map((s, idx) => (
                          <span key={s.area_code}>
                            <i style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                            {s.name} {fmtPrice(s[marketKind][hoverIdx])}
                          </span>
                        ))}
                      </div>
                    </>
                  )}
                </div>
                <div className="price-chart-x">
                  {HOUR_TICKS.map((h) => (
                    <span key={h} className={h % 6 ? 'minor' : ''} style={{ left: `${(h / 24) * 100}%` }}>
                      {String(h).padStart(2, '0')}:00
                    </span>
                  ))}
                </div>
              </div>

              <div className="price-table-wrap" style={{ marginTop: 18 }}>
                <table className="price-table">
                  <thead>
                    <tr>
                      <th>省份</th>
                      <th>日前均价</th>
                      <th>实时均价</th>
                      <th>日前峰谷差</th>
                      <th>日前最高</th>
                      <th>日前最低</th>
                      <th>负价时长</th>
                    </tr>
                  </thead>
                  <tbody>
                    {series.map((s, idx) => (
                      <tr key={s.area_code} className="has-curve" onClick={() => onSelectProvinceForDetail(s.area_code)}>
                        <td>
                          <span className="compare-dot-inline" style={{ background: COMPARE_COLORS[idx % COMPARE_COLORS.length] }} />
                          {s.name}
                        </td>
                        <td>{fmtPrice(s.stats.da_avg)}</td>
                        <td>{fmtPrice(s.stats.rt_avg)}</td>
                        <td>{fmtPrice(s.stats.spread)}</td>
                        <td>{fmtPrice(s.stats.da_max)}</td>
                        <td>{fmtPrice(s.stats.da_min)}</td>
                        <td>{s.stats.neg_hours} 小时</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div className="price-chart-empty">所选省份当日暂无该口径分时曲线</div>
          )}
        </section>
      )}
    </>
  );
}
