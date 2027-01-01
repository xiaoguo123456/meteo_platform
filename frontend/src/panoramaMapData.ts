import type { GeoProjection } from 'd3-geo';
import { interpolateRamp, type Position } from './chinaMapGeo';
import type { DispatchNode } from './GridDispatchPanel';
import type { ProvinceForecastItem } from './priceForecastData';
import { project, type MapFrame } from './EnergyPanoramaCanvas';
import {
  fmt, hasPriceHistory, priceAt, storagePlan,
  type FlowRow, type MapView, type PriceMode, type ProvinceRow, type SelectedEntity,
} from './energyPanoramaUtils';
import { formatNetExchangeGw } from './netExchangeFormat';

/** 投影画幅和 SVG 可视区域与地形晕渲使用同一坐标系。 */
export const MAP_FRAME = { width: 1120, height: 620, padX: 16, padY: 28, x: 0, y: 0, k: 1 };
export const MAP_BOX = { x: 73, y: 5, width: 974, height: 610 };

export const ramps = {
  exchange: ['#3165e7', '#5d94f4', '#84b1f9', '#b2d2fa', '#d4e5f8', '#e7f0f7', '#d2eeea', '#abe1dc', '#77d1c9', '#35bcae', '#099e94'],
  // 覆盖 ≤70%（深红橙）至 85%（暖沙橙）、90%（浅灰青）、95%（浅青）及 100%（清绿青），避免 90% 以下全部夹死同色。
  renewable: ['#d95f36', '#ec8648', '#f9ba78', '#f4dec0', '#d6ece7', '#95d6ca', '#5fc4b2'],
  price: ['#68c9bb', '#a0e0d4', '#ffeed1', '#fbb687', '#eb745e'],
  basin: ['#ea984a', '#ffd699', '#e1eee9', '#7ecfd3', '#3f95d1'],
};
export const noData = '#e1e8f0';

export function transferColor(n: number) {
  const t = Math.sign(n) * Math.min(1, Math.abs(n) / 30) ** .8;
  return interpolateRamp(.5 + t * .5, ramps.exchange).hex;
}

// 图例的横轴以 GW 等距排列，取色与省域使用相同的非线性映射。
export const exchangeScale = Array.from({ length: 61 }, (_, i) => transferColor(i - 30));

export function renewableColor(util: number) {
  const t = Math.max(0, Math.min(1, (Math.round(util * 10) - 700) / 300));
  return interpolateRamp(t, ramps.renewable).hex;
}

// 图例横轴按 70%–100% 等距排列，与省域填充逐百分点严格一致。
export const renewableScale = Array.from({ length: 31 }, (_, i) => renewableColor(70 + i));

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
  if (view === 'renewable') return row.util == null ? noData : renewableColor(row.util);
  if (view === 'price') {
    // 蒙东、蒙西和河北南网单独标点，避免在行政区面上暗示全省统一结算。
    if (row.markets.length !== 1 || row.code === '130000' || row.code === '150000') return noData;
    const v = marketValue(row.markets[0], mode, time);
    return v == null ? noData : interpolateRamp(v / (mode === 'hour' ? 700 : 12000), ramps.price).hex;
  }
  return '#dce9f7';
}

export function flowName(f: FlowRow) {
  const abbrev = (n: DispatchNode) => n.name.replace(/珠三角负荷区|呼包负荷区|苏北风光区|苏南负荷区|东西两翼海风区|哈密\/南疆基地|乌昌\/北疆中心|西部基地|兰白\/陇东中心|河西走廊基地/g, '');
  const same = f.origin.province === f.destination.province;
  const name = (n: DispatchNode) => same ? n.name.replace(/负荷区|基地|中心|风光区|海风区/g, '')
    .replace(/^江苏(?=苏北|苏南)|^广东(?=东西两翼|珠三角)/, '') : abbrev(n);
  return name(f.origin) + (f.flow === 0 ? ' — ' : ' → ') + name(f.destination);
}

export function shortFlowName(f: FlowRow, from: string, to: string) {
  if (f.origin.province !== f.destination.province) return from + ' → ' + to;
  const label = flowName(f);
  return label.length > 9 ? from + '省内' : label;
}

export function flowCurve(f: FlowRow, frame: MapFrame, proj: GeoProjection) {
  const point = (node: DispatchNode) => project(frame, proj, [node.load_lon, node.load_lat]).map(v => Math.round(v * 10) / 10);
  const [x1, y1] = point(f.origin), [x2, y2] = point(f.destination);
  const dx = x2 - x1, dy = y2 - y1;
  const len = Math.hypot(dx, dy);
  const bend = Math.max(0, Math.min(len * .32, 80 * frame.k) / Math.max(1, len));
  const cx = (x1 + x2) / 2 + bend * dy;
  const cy = (y1 + y2) / 2 - bend * dx;
  const t = .55;
  const a = 1 - t;
  const x = x1 * a * a + 2 * cx * a * t + x2 * t * t;
  const y = y1 * a * a + 2 * cy * a * t + y2 * t * t;
  const angle = Math.atan2((cy - y1) * a + (y2 - cy) * t, (cx - x1) * a + (x2 - cx) * t) * 180 / Math.PI;
  return { d: 'M' + x1 + ',' + y1 + 'Q' + cx + ',' + cy + ' ' + x2 + ',' + y2, x1, y1, x2, y2, cx, cy, x, y, angle, len };
}

type RouteGeometry = Omit<ReturnType<typeof flowCurve>, 'd' | 'angle'>;

/** 直接变换已经绘制的曲线，避免缩放时重新拟合弧度、取整导致标签偏离端点。 */
export function screenRoute(line: RouteGeometry, frame: MapFrame, scale: number, left: number, top: number): RouteGeometry {
  const dx = (v: number) => (v * scale + left) * frame.k + frame.x;
  const dy = (v: number) => (v * scale + top) * frame.k + frame.y;
  return { x1: dx(line.x1), x2: dx(line.x2), y1: dy(line.y1), y2: dy(line.y2),
    x: dx(line.x), y: dy(line.y), cx: dx(line.cx), cy: dy(line.cy), len: line.len * scale * frame.k };
}

export type MapMark = { x: number; y: number; r: number };

/** 在总览中给主要线路让位。密集的通道图优先保留节点和箭头附近的空间。 */
export function routeMarks(line: RouteGeometry, wholeCurve: boolean): MapMark[] {
  const { x1, y1, x2, y2, cx, cy, x, y, len } = line;
  const marks = [{ x: x1, y: y1, r: 5 }, { x: x2, y: y2, r: 5 }, { x, y, r: 6 }];
  if (wholeCurve) {
    const parts = Math.min(80, Math.ceil(len / 7));
    for (let i = 1; i < parts; i++) {
      const t = i / parts, a = 1 - t;
      marks.push({ x: a * a * x1 + 2 * a * t * cx + t * t * x2,
        y: a * a * y1 + 2 * a * t * cy + t * t * y2, r: 2 });
    }
  }
  return marks;
}

type Anchor = { x: number; y: number; short: string; code: string; compact: boolean };
type Label = {
  x: number; y: number; text: string; sub: string; big: boolean; entity?: SelectedEntity;
  priority: number; code: string; net?: number; offset?: Position;
};

// 常规地名只在锚点周围微调。重点数值拥挤时，改用带引线的外置标注。
const nudges: Position[] = [[0, 0], [-5, 0], [5, 0], [0, -5], [0, 5], [-10, 0], [10, 0],
  [0, -10], [0, 10], [-9, -8], [9, -8], [-9, 8], [9, 8], [-13, 0], [13, 0], [0, -13], [0, 13]];
const callouts: Position[] = [36, 56, 78, 100].flatMap((r): Position[] => [
  [0, r], [0, -r], [-r, 0], [r, 0], [-r * .8, -r * .7], [r * .8, -r * .7], [-r * .8, r * .7], [r * .8, r * .7],
]);

/** 线段止于文字外沿，点击区也使用同一份标注尺寸。 */
function leaderPath(dx: number, dy: number, w: number, h: number) {
  const t = Math.min(w / Math.abs(dx), h / Math.abs(dy));
  if (t >= 1) return null;
  return { x: -dx, y: -dy, endX: -dx * t, endY: -dy * t };
}

export function layoutLabels(anchors: Anchor[], rows: Map<string, ProvinceRow>, frame: MapFrame,
  projection: GeoProjection, view: MapView, time: string, mode: PriceMode, active?: SelectedEntity | null,
  marks: MapMark[] = []) {
  const compact = frame.width < 600;
  const scale = frame.k;
  const candidates: Label[] = [];
  // 按标准桌面图幅的投影比例缩放引线，华东沿海标注对齐到同一列。
  const ratio = Math.max(.76, projection.scale() / 835);
  const east = Math.min(frame.width - 38, (anchors.find(a => a.code === '310000')?.x ?? 0) + 88 * ratio);
  const cityOffsets: Record<string, Position> = {
    '110000': [14, -36], '120000': [38, 2], '370000': [70, -17],
  };
  const eastOffsets: Record<string, number> = { '320000': -19, '310000': 0, '330000': 16 };
  const flowOffsets: Record<string, Position> = compact ? {
    '150000': [-14, -32], '440000': [18, 28], '530000': frame.width < 365 ? [10, 35] : [-24, 23],
    '510000': [-46, 13], '320000': [31, -19], '330000': [29, 12],
  } : {
    '150000': [-43 * ratio, -72 * ratio], '440000': [63 * ratio, 48 * ratio],
    '530000': [-100 * ratio, 36 * ratio], '510000': [-118 * ratio, 58 * ratio],
  };
  const ranked = Array.from(rows.values()).sort((a, b) => b.net - a.net);
  const limit = compact ? 1 : 3;
  const leaders = new Set([...ranked.slice(0, limit), ...ranked.slice(-limit)].map(r => r.code));
  const dense = view === 'assets';
  for (const a of anchors) {
    const r = rows.get(a.code);
    const x = a.x * scale + frame.x, y = a.y * scale + frame.y;
    const code = a.code;
    const chosen = active?.kind === 'province' && active.code === code;
    const keyFlow = view === 'exchange' && leaders.has(code) && Math.abs(r?.net ?? 0) >= .05;
    let offset: Position | undefined;
    if (scale === 1 && !compact && view !== 'weather') {
      offset = code in eastOffsets ? [east - x, eastOffsets[code]] : cityOffsets[code];
    }
    if (scale === 1 && (keyFlow || dense) && flowOffsets[code]) offset = flowOffsets[code];
    const wide = ['540000', '650000', '630000', '230000', '510000', '150000', '530000'].includes(code);
    const base = { x, y, code, entity: r?.entity, offset };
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
      if (scale >= 1.6 || (leaders.has(code) && score >= .05) || chosen) {
        sub = formatNetExchangeGw(r.net, 1, { compact: true, showUnit: false, tight: true, zeroLabel: '0.0' });
      }
    } else if (view === 'renewable' && r && r.util != null) {
      score = 100 - r.util;
      if (scale >= 1.6 || wide || score > .2 || chosen) sub = fmt(r.util, 1) + '%';
    }
    const big = !!sub && (keyFlow || chosen) && view === 'exchange';
    candidates.push({ ...base, text: a.short, sub, big, net: view === 'exchange' ? r?.net : undefined,
      priority: priority + (sub ? 40 : 0) + score + (a.compact ? -8 : 0) });
  }
  // 优先保留已选省和关键数值。小屏先收起次要数字，仍冲突才让出地名。
  const result: (Label & { w: number; h: number; leader: ReturnType<typeof leaderPath> })[] = [];
  const rects = marks.map(({ x, y, r }) => ({ x, y, w: r, h: r }));
  const offsets = compact ? nudges.slice(0, 5) : nudges;
  for (const item of candidates.sort((a, b) => b.priority - a.priority)) {
    const { x, y, big, offset } = item;
    if (x < 12 || y < 10 || x > frame.width - 14 || y > frame.height - 8) continue;
    const base = compact ? 11 : 14;
    for (const sub of item.sub ? [item.sub, ''] : ['']) {
      const digit = compact ? (big ? 7.6 : 6.2) : (big ? 11.2 : 8.1);
      const w = Math.max(item.text.length * (big ? base + 1 : base), sub.length * digit) / 2 + 3;
      const h = sub ? (compact ? 16 : big ? 22 : 18) : (compact ? 8 : 10);
      const options = offset ? [offset, ...offsets] : [...offsets];
      if (sub && view === 'exchange' && scale === 1) options.push(...callouts);
      const nudge = options.find(([dx, dy]) => {
        const px = x + dx, py = y + dy;
        if (px < w || py < h || px > frame.width - w || py > frame.height - h) return false;
        if (scale === 1) {
          if (px + w > frame.width - (compact ? 56 : 102) && py + h > frame.height - (compact ? 72 : 120)) return false;
          if (compact && px + w > frame.width - 38 && py + h > frame.height - 190) return false;
          if (view === 'exchange' && px - w < (compact ? 134 : 184) && py + h > frame.height - (compact ? 77 : 110)) return false;
        }
        return !rects.some(b => Math.abs(b.x - px) < w + b.w && Math.abs(b.y - py) < h + b.h);
      });
      if (!nudge) continue;
      const at = { x: x + nudge[0], y: y + nudge[1] };
      rects.push({ ...at, w, h });
      const leader = Math.hypot(...nudge) > 14 ? leaderPath(...nudge, w, h) : null;
      result.push({ ...item, ...at, sub, w, h, leader });
      break;
    }
  }
  return result;
}
