import type { GeoProjection } from 'd3-geo';
import { PROVINCE_LABELS, type Position } from './chinaMapGeo';
import type { FlowRow, MapView, ProvinceRow, SelectedEntity } from './energyPanoramaUtils';
import { byNet, numberText, priceRanking, provinceLinks, renewableRanking } from './panoramaInsights';
import { MAP_BOX, flowCurve, shortFlowName, routeMarks } from './panoramaMapData';

export type MappedRoute = { flow: FlowRow; line: ReturnType<typeof flowCurve> };
type Slot = [x: number, y: number, endX: number, endY: number];
type Pin = {
  entity: SelectedEntity & { kind: 'province' }; name: string; qualifier?: string;
  value: string; unit?: string; color: string; point: Position; slot: Slot;
};

// 与地形纹理共用投影坐标。只指定文字和引线尾部，起点取当前节点或省域锚点。
const slots: Record<string, Slot> = {
  '110000': [941, 240, 891, 233], '120000': [937, 218, 891, 224],
  '130000': [956, 244, 900, 246], '140000': [501, 135, 549, 145],
  '150000': [571, 113, 614, 139], '210000': [948, 206, 900, 206],
  '220000': [960, 157, 916, 157], '230000': [977, 95, 930, 96],
  '310000': [941, 386, 890, 383], '320000': [928, 337, 877, 338],
  '330000': [928, 419, 877, 419], '340000': [944, 334, 893, 346],
  '350000': [924, 469, 881, 464], '360000': [944, 442, 885, 447],
  '370000': [937, 251, 892, 237], '410000': [920, 277, 866, 277],
  '420000': [934, 395, 884, 396], '430000': [934, 458, 878, 455],
  '440000': [852, 557, 801, 550], '450000': [507, 566, 564, 561],
  '460000': [744, 580, 706, 575], '500000': [425, 461, 476, 452],
  '510000': [375, 445, 437, 446], '520000': [365, 452, 410, 453],
  '530000': [381, 513, 434, 518], '540000': [252, 482, 308, 459],
  '610000': [569, 150, 600, 167], '620000': [523, 94, 532, 125],
  '630000': [185, 370, 247, 372], '640000': [578, 159, 601, 177],
  '650000': [158, 221, 217, 217],
};
const compactSlots: Record<string, Slot> = {
  '440000': [816, 562, 734, 542], '150000': [561, 98, 610, 155],
  '540000': [250, 433, 318, 426], '650000': [182, 219, 254, 222], '530000': [377, 503, 460, 513],
};

function slotFor(code: string, small: boolean) {
  const slot = slots[code];
  if (!small || !slot) return slot;
  return compactSlots[code] ?? (slot[0] > 915 ? [918, slot[1], 844, slot[3]] as Slot : slot);
}

function projectPoint(projection: GeoProjection, pos: Position): Position {
  const [x, y] = projection(pos)!;
  return [Math.round(x * 10) / 10, Math.round(y * 10) / 10];
}

function endpoint(row: ProvinceRow, routes: MappedRoute[]): Position | undefined {
  for (const { flow, line } of routes) {
    if (flow.origin.province === row.name) return [line.x1, line.y1];
    if (flow.destination.province === row.name) return [line.x2, line.y2];
  }
}

export type MapObstacle = { left: number; top: number; right: number; bottom: number };

/** 工具栏、图例和南海插图使用屏幕坐标。避让时只平移文字和引线末端，固定数据锚点。 */
function avoidControls(slot: Slot, obstacles: MapObstacle[], small: boolean): Slot | undefined {
  const [x, y, endX, endY] = slot;
  const half = small ? 96 : 50;
  const above = small ? 42 : 27, below = small ? 53 : 34;
  const blocks = (a: number, b: number) => obstacles.filter(rect =>
    a + half > rect.left && a - half < rect.right && b + below > rect.top && b - above < rect.bottom);
  const hits = blocks(x, y);
  if (!hits.length) return slot;
  const shifts: Position[] = [];
  for (const r of hits) {
    // 分别尝试控件四周，取不遮挡的最短平移距离。
    shifts.push([0, r.top - y - below - 1], [r.left - x - half - 1, 0],
      [0, r.bottom - y + above + 1], [r.right - x + half + 1, 0]);
  }
  shifts.sort(([a, b], [c, d]) => Math.hypot(a, b) - Math.hypot(c, d));
  for (const [dx, dy] of shifts) {
    if (Math.abs(dx) > 100 || Math.abs(dy) > 100 ||
      x + dx < MAP_BOX.x + half || x + dx > MAP_BOX.x + MAP_BOX.width - half ||
      y + dy < MAP_BOX.y + above || y + dy > MAP_BOX.y + MAP_BOX.height - below ||
      blocks(x + dx, y + dy).length) continue;
    return [x + dx, y + dy, endX + dx, endY + dy];
  }
}

type LabelInput = {
  rows: ProvinceRow[]; flows: FlowRow[]; routes: MappedRoute[];
  selected: ProvinceRow | undefined; view: MapView; projection: GeoProjection;
  impactMode?: boolean; time: string; small: boolean; more: boolean; obstacles?: MapObstacle[];
};

export function overviewLabels({ impactMode, rows, flows, routes, selected, view, projection, time, small, more, obstacles = [] }: LabelInput) {
  const ranked = byNet(rows);
  const pins: Pin[] = [];
  const tagged = new Set<string>();
  const limit = small ? 2 : 4;
  function add(row: ProvinceRow, options: Pick<Pin, 'value' | 'color'> & Partial<Pick<Pin, 'point' | 'name' | 'qualifier' | 'unit' | 'entity'>>) {
    if (tagged.has(row.code)) return;
    const preferred = slotFor(row.code, small);
    const slot = preferred && avoidControls(preferred, obstacles, small);
    if (!slot) return;
    const [x, y] = slot;
    const national = view === 'exchange' && !selected;
    if (pins.some(p => Math.abs(p.slot[0] - x) < (small ? 160 : national ? 112 : 110) &&
      Math.abs(p.slot[1] - y) < (small ? 87 : national ? 66 : 61))) return;
    tagged.add(row.code);
    pins.push({ slot, ...options, name: options.name || row.short, entity: options.entity || row.entity,
      point: options.point || projectPoint(projection, PROVINCE_LABELS[row.code].coord) });
  }
  if (view === 'exchange' && impactMode) {
    for (const { flow, line } of routes) {
      const to = rows.find(r => r.name === flow.destination.province);
      const from = rows.find(r => r.name === flow.origin.province);
      if (!to || !from || !flow.impact) continue;
      const label = { name: shortFlowName(flow, from.short, to.short),
        value: numberText(Math.abs(flow.flow), 2), unit: 'GW', color: flow.impact.color };
      const count = pins.length;
      add(to, { ...label, point: [line.x2, line.y2] });
      if (pins.length === count && to !== from) add(from, { ...label, point: [line.x1, line.y1] });
      if (pins.length >= limit) break;
    }
  } else if (view === 'exchange') {
    const send = ranked.filter(r => r.net > 0), take = ranked.filter(r => r.net < 0);
    const leaders = selected ? [selected] : [...send.slice(0, small ? 1 : 2), ...take.slice(small ? -1 : -2).reverse()];
    for (const row of leaders) add(row, {
      point: endpoint(row, routes), value: numberText(Math.abs(row.net)), unit: 'GW',
      qualifier: row.net > 0 ? '净送出' : row.net < 0 ? '净受入' : '平衡',
      color: selected ? '#143c84' : row.net > 0 ? '#007e71' : '#1255d5',
    });
    if (selected && routes.length) {
      for (const { row, value } of provinceLinks(selected, rows, flows).slice(0, small ? 1 : 4)) {
        const point = endpoint(row, routes);
        if (point) add(row, { point, value: numberText(value, 2), unit: 'GW', color: selected.net < 0 ? '#00796d' : '#155bc4' });
      }
    }
  } else if (view === 'renewable') {
    const cut = ranked.some(r => r.curtail > 0);
    for (const row of renewableRanking(ranked, cut)) {
      add(row, { value: numberText(cut ? row.curtail : row.output, 2), unit: 'GW',
        qualifier: cut ? '弃电' : '出力', color: cut ? '#b74917' : '#00776f' });
      if (pins.length === limit) break;
    }
  } else if (view === 'price') {
    const prices = priceRanking(ranked, time);
    // 同时标最高、最低，然后按数值补足。蒙东、西及河北南网不把局部报价铺满全省。
    if (prices.length > 1) prices.splice(1, 0, prices.pop()!);
    for (const { row, market, entity, value } of prices) {
      const pos: Position | undefined = row.code === '150000' ? market.name === '蒙东' ? [120, 44] : [108.5, 41.5] :
        row.code === '130000' ? [115.2, 37.8] : undefined;
      add(row, { name: market.name, entity, value: numberText(value), color: value >= 350 ? '#b24918' : '#006e70',
        point: pos && projectPoint(projection, pos) });
      if (pins.length === limit) break;
    }
  }
  const quiet = small ? ['65', '54', '23'] : selected ? ['65', '54', '23', '71'] :
    view === 'renewable' ? ['65', '23', '51', '54', '71', '44'] :
    view === 'price' ? ['23', '54', '51', '71', '44', '63'] : ['65', '54', '63', '51', '23', '50', '71'];
  const places: { name: string; x: number; y: number; code: string }[] = [];
  const marks = routes.flatMap(({ line }) => routeMarks(line, more || routes.length > 4));
  for (const [code, meta] of Object.entries(PROVINCE_LABELS)) {
    if (tagged.has(code) || (!more && !quiet.includes(code.slice(0, 2)))) continue;
    const [x, y] = code === '500000' ? [642, 411] : projectPoint(projection, meta.coord);
    if (marks.some(p => Math.abs(p.x - x) < 24 && Math.abs(p.y - y) < 14)) continue;
    if (more && pins.some(p => Math.abs(p.slot[0] - x) < (small ? 118 : 68) &&
      Math.abs(p.slot[1] - y) < (small ? 60 : 38))) continue;
    if (places.some(p => Math.abs(p.x - x) < (small ? 60 : 34) && Math.abs(p.y - y) < (small ? 31 : 18))) continue;
    places.push({ code, name: meta.short, x, y });
  }
  return { pins, places };
}
