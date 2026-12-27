import type { GeoProjection } from 'd3-geo';
import { interpolateRamp, type Position } from './chinaMapGeo';
import type { DispatchNode } from './GridDispatchPanel';
import type { ProvinceForecastItem } from './priceForecastData';
import { project, type MapFrame } from './EnergyPanoramaCanvas';
import {
  fmt, hasPriceHistory, priceAt, signed, storagePlan,
  type FlowRow, type MapView, type PriceMode, type ProvinceRow, type SelectedEntity,
} from './energyPanoramaUtils';

export const ramps = {
  exchange: ['#2763e2', '#245bbf', '#214d94', '#254879', '#293f58', '#135568', '#10766f', '#0d9380', '#11ad8d'],
  renewable: ['#136960', '#207e78', '#ba8e48', '#d46d3c', '#be4645'],
  price: ['#167a77', '#185f83', '#2755a2', '#6d58a2', '#ce8250'],
  basin: ['#c27f45', '#525467', '#326682', '#1b8ca2', '#26b398'],
};
export const noData = '#1a2b3e';

export function transferColor(n: number) {
  const t = Math.sign(n) * Math.min(1, Math.sqrt(Math.abs(n) / 30));
  return interpolateRamp(.5 + t * .5, ramps.exchange).hex;
}

export function marketValue(p: ProvinceForecastItem, mode: PriceMode, time: string) {
  if (!hasPriceHistory(p)) return null;
  const h = priceAt(p, time);
  if (!h) return null;
  if (mode === 'hour') return h.p50;
  const plan = storagePlan(p, mode === 'stress');
  return plan ? mode === 'stress' ? plan.conservative_yuan : plan.net_revenue_yuan : null;
}
export function valueLabel(v: number | null, mode: PriceMode) {
  if (v == null || !Number.isFinite(v)) return '—';
  if (mode === 'hour') return Math.abs(v) < 1 && v !== 0 ? fmt(v, 2) : fmt(v, 0);
  if (v > 0 && v < 100) return '<0.01';
  if (v < 0 && v > -100) return fmt(v / 10000, 4);
  return fmt(v / 10000, 2);
}

/** 同一色阶覆盖整个时间窗，不按每帧的极差重新拉伸。 */
export function provinceFill(row: ProvinceRow | undefined, view: MapView, time: string, mode: PriceMode) {
  if (!row) return noData;
  if (view === 'exchange') return transferColor(row.net);
  if (view === 'renewable') return row.util == null ? noData : interpolateRamp((100 - row.util) / 40, ramps.renewable).hex;
  if (view === 'price') {
    // 蒙东、蒙西和河北南网单独标点，避免在行政区面上暗示全省统一结算。
    if (row.markets.length !== 1 || row.code === '130000' || row.code === '150000') return noData;
    const v = marketValue(row.markets[0], mode, time);
    return v == null ? noData : interpolateRamp(v / (mode === 'hour' ? 700 : 12000), ramps.price).hex;
  }
  return '#193248';
}

export function flowName(f: FlowRow) {
  const abbrev = (n: DispatchNode) => n.name.replace(/珠三角负荷区|呼包负荷区|苏北风光区|苏南负荷区|东西两翼海风区|哈密\/南疆基地|乌昌\/北疆中心|西部基地|兰白\/陇东中心|河西走廊基地/g, '');
  const same = f.origin.province === f.destination.province;
  const name = (n: DispatchNode) => same ? n.name.replace(/负荷区|基地|中心|风光区|海风区/g, '') : abbrev(n);
  return name(f.origin) + (f.flow === 0 ? ' — ' : ' → ') + name(f.destination);
}

export function flowCurve(f: FlowRow, frame: MapFrame, proj: GeoProjection) {
  const [x1, y1] = project(frame, proj, [f.origin.load_lon, f.origin.load_lat]);
  const [x2, y2] = project(frame, proj, [f.destination.load_lon, f.destination.load_lat]);
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy);
  const bend = Math.max(0, Math.min(len * .23, 115 * frame.k) / Math.max(1, len));
  const cx = (x1 + x2) / 2 + bend * dy;
  const cy = (y1 + y2) / 2 - bend * dx;
  const t = len > 176 ? .44 : .58;
  const a = 1 - t;
  const x = x1 * a * a + 2 * cx * a * t + x2 * t * t;
  const y = y1 * a * a + 2 * cy * a * t + y2 * t * t;
  const angle = Math.atan2((cy - y1) * a + (y2 - cy) * t, (cx - x1) * a + (x2 - cx) * t) * 180 / Math.PI;
  return { d: 'M' + x1 + ',' + y1 + 'Q' + cx + ',' + cy + ' ' + x2 + ',' + y2, x1, y1, x2, y2, x, y, angle, len };
}

type Anchor = { x: number; y: number; short: string; code: string; compact: boolean };
type Label = {
  x: number; y: number; text: string; sub: string; big: boolean; entity?: SelectedEntity;
  leader?: Position; priority: number; code: string;
};

export function layoutLabels(anchors: Anchor[], rows: Map<string, ProvinceRow>, frame: MapFrame,
  projection: GeoProjection, view: MapView, time: string, mode: PriceMode, active?: SelectedEntity | null) {
  const compact = frame.width < 600;
  const scale = frame.k;
  const candidates: Label[] = [];
  const cityOffsets: Record<string, Position> = {
    '110000': [14, -34], '120000': [38, 2], '310000': [70, 1],
    '320000': [57, -12], '330000': [56, 14], '370000': [61, -17],
  };
  const ranked = Array.from(rows.values()).sort((a, b) => b.net - a.net);
  const limit = compact ? 1 : 3;
  const leaders = new Set([...ranked.slice(0, limit), ...ranked.slice(-limit)].map(r => r.code));
  for (const a of anchors) {
    const r = rows.get(a.code);
    const x = a.x * scale + frame.x, y = a.y * scale + frame.y;
    const code = a.code;
    const chosen = active?.kind === 'province' && active.code === code;
    const offset = scale < 1.65 && !compact && x + (cityOffsets[code]?.[0] || 0) + 28 < frame.width
      && (view === 'exchange' || view === 'renewable' || view === 'price') ? cityOffsets[code] : undefined;
    const wide = ['540000', '650000', '630000', '230000', '510000', '150000', '530000'].includes(code);
    const base = {
      x: x + (offset?.[0] ?? 0), y: y + (offset?.[1] ?? 0), code,
      entity: r?.entity, leader: offset ? [x, y] as Position : undefined,
    };
    const priority = chosen ? 1000 : wide ? 30 : 0;
    if (view === 'price' && r?.markets.length) {
      for (const p of r.markets) {
        const v = marketValue(p, mode, time);
        const loc: Position | undefined = code === '150000' ? (p.name === '蒙东' ? [120, 44] : [108.5, 41.5])
          : code === '130000' ? [115.2, 37.8] : undefined;
        const at = loc && project(frame, projection, loc);
        const sub = v != null ? valueLabel(v, mode) : mode !== 'hour' && priceAt(p, time) ? '观望' : '—';
        candidates.push({ ...base, x: at?.[0] ?? base.x, y: at?.[1] ?? base.y, code: p.area_code,
          text: p.name, sub, big: false, entity: { ...r.entity, area: p.area_code },
          priority: priority + (v == null ? 15 : 40) });
      }
      continue;
    }
    let sub = '';
    let score = 0;
    if (view === 'exchange' && r) {
      score = Math.abs(r.net);
      if (scale >= 1.6 || (leaders.has(code) && score >= .05) || chosen) sub = signed(r.net);
    } else if (view === 'renewable' && r && r.util != null) {
      score = 100 - r.util;
      if (scale >= 1.6 || wide || score > .2 || chosen) sub = fmt(r.util, 1) + '%';
    }
    const big = !compact && !!sub && (leaders.has(code) || chosen) && view === 'exchange';
    candidates.push({ ...base, text: a.short, sub, big,
      priority: priority + (sub ? 40 : 0) + score + (a.compact ? -8 : 0) });
  }
  // 优先保留已选省和关键数值。小屏先收起次要数字，仍冲突才让出地名。
  const result: Label[] = [];
  const rects: { x: number; y: number; w: number; h: number }[] = [];
  // 在紧邻的省份间做小幅避让，最大偏移不超过一个字号，保留原行政区语义。
  const resting: Position[] = [[0, 0]];
  const offsets: Position[] = [...resting, [-5, 0], [5, 0], [0, -5], [0, 5], [-10, 0], [10, 0],
    [0, -10], [0, 10], [-9, -8], [9, -8], [-9, 8], [9, 8], [-13, 0], [13, 0], [0, -13], [0, 13]];
  for (const item of candidates.sort((a, b) => b.priority - a.priority)) {
    const { x, y, big } = item;
    if (x < 12 || y < 10 || x > frame.width - 14 || y > frame.height - 8) continue;
    const base = compact ? 10 : 14;
    for (const sub of item.sub ? [item.sub, ''] : ['']) {
      const w = Math.max(item.text.length * (big ? base + 1 : base), sub.length * (big ? 10.8 : compact ? 6.2 : 8.1)) / 2 + 3;
      const h = sub ? (compact ? 13 : big ? 20 : 17) : (compact ? 7 : 9);
      const options = !compact && !item.leader && (view === 'price' || view === 'exchange' || view === 'renewable') ? offsets : resting;
      const nudge = options.find(([dx, dy]) =>
        x + dx >= w && y + dy >= h && x + dx <= frame.width - w && y + dy <= frame.height - h &&
        !rects.some(b => Math.abs(b.x - x - dx) < w + b.w && Math.abs(b.y - y - dy) < h + b.h));
      if (!nudge) continue;
      const at = { x: x + nudge[0], y: y + nudge[1] };
      rects.push({ ...at, w, h });
      result.push({ ...item, ...at, sub });
      break;
    }
  }
  return result;
}
