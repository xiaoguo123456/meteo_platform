import type { DispatchSeriesPoint } from './GridDispatchPanel';
import { formatCstClock, priceAt, type FlowFilter, type FlowRow, type MapView, type ProvinceRow, type SelectedEntity } from './energyPanoramaUtils';

const formats = [0, 1, 2].map(digits => new Intl.NumberFormat('en-US', {
  maximumFractionDigits: digits, minimumFractionDigits: digits,
}));

/** 保留运算精度到最后一次展示。特别是弃电 11.05 GW 和净受入占负荷比。 */
export function numberText(value: number | null | undefined, digits: 0 | 1 | 2 = 1) {
  return value == null || !Number.isFinite(value) ? '—' : formats[digits].format(Math.abs(value) < .5 * 10 ** -digits ? 0 : value);
}

export function byPower(flows: FlowRow[]) {
  return [...flows].sort((a, b) => Math.abs(b.flow) - Math.abs(a.flow));
}

export function byNet(rows: ProvinceRow[]) {
  return [...rows].sort((a, b) => b.net - a.net);
}

/** 受入按到端、送出按送端归并，旧快照缺少线损时沿用送端值。排除省内通道，不能把净受入作为来源占比的分母。 */
export function provinceLinks(row: ProvinceRow, rows: ProvinceRow[], flows: FlowRow[], incoming = row.net < 0) {
  const totals = new Map<string, number>();
  for (const f of flows) {
    const from = f.origin.province, to = f.destination.province;
    if ((incoming ? to : from) !== row.name || from === to || !f.flow) continue;
    const key = incoming ? from : to;
    totals.set(key, (totals.get(key) || 0) + (incoming ? f.received : Math.abs(f.flow)));
  }
  return rows.filter(r => totals.has(r.name)).map(r => ({ row: r, value: totals.get(r.name)! }))
    .sort((a, b) => b.value - a.value);
}

export function relatedFlow(f: FlowRow, entity: SelectedEntity) {
  if (entity.kind === 'node') return f.sender === entity.node.node_id || f.receiver === entity.node.node_id;
  if (entity.kind === 'province') return f.origin.province === entity.name || f.destination.province === entity.name;
  return false;
}

/** 高载通道两端按省归属，省内断面仅计一次。缺方向限额时不误报为零。 */
export function loadByProvince(rows: ProvinceRow[], flows: FlowRow[]) {
  return new Map(rows.map(row => {
    const linked = flows.filter(f => relatedFlow(f, row.entity));
    return [row.code, linked.some(f => !f.inactive && f.loading == null) ? null : linked.filter(f => f.high).length] as const;
  }));
}

export function filteredFlows(flows: FlowRow[], filter: FlowFilter) {
  return flows.filter(f => filter === 'all' || (filter === 'high' ? f.high : f.c.kind === filter));
}

/** 全国图按输电功率为不同受端各取一条。点省区之后只保留相关通道。 */
export function mapRoutes(view: MapView, flows: FlowRow[], filter: FlowFilter, selected: SelectedEntity | null, province?: ProvinceRow) {
  if (selected?.kind === 'corridor') return flows.filter(f => f.c.corridor_id === selected.corridor.corridor_id);
  if (view !== 'exchange' && view !== 'corridor') return [];
  const ordered = byPower(flows.filter(f => !f.inactive));
  if (view === 'exchange' && province) {
    return ordered.filter(f => f.origin.province !== f.destination.province && f.flow !== 0 &&
      (province.net === 0 ? relatedFlow(f, province.entity) :
        (province.net < 0 ? f.destination : f.origin).province === province.name)).slice(0, 6);
  }
  const pool = view === 'exchange' ? ordered.filter(f => f.c.kind === 'uhvdc' && Math.abs(f.flow) > 1)
    : filteredFlows(ordered, filter);
  if (selected) return pool.filter(f => relatedFlow(f, selected));
  if (view === 'corridor' && filter !== 'high') return pool;
  const seen = new Set<string>();
  return pool.filter(f => {
    if (f.origin.province === f.destination.province || seen.has(f.destination.province)) return false;
    seen.add(f.destination.province);
    return true;
  }).slice(0, view === 'exchange' ? 3 : 4);
}

export function priceRanking(rows: ProvinceRow[], time: string) {
  return rows.flatMap(row => row.markets.flatMap(market => {
    const h = priceAt(market, time);
    return h ? [{ row, market, value: h.p50, entity: { ...row.entity, area: market.area_code } }] : [];
  })).sort((a, b) => b.value - a.value);
}

export function priceSpread(rows: ProvinceRow[], time: string) {
  const ranked = priceRanking(rows, time);
  return ranked.length < 2 ? null : ranked[0].value - ranked[ranked.length - 1].value;
}

export function renewableRanking(rows: ProvinceRow[], cut: boolean) {
  return rows.filter(row => cut ? row.curtail > 0 : row.available > 0)
    .sort((a, b) => cut ? b.curtail - a.curtail : b.output - a.output);
}

export function peakIndex(values: (number | null)[], start = 0, end = values.length) {
  let best = -1;
  for (let i = start; i < Math.min(values.length, end); i++) {
    const v = values[i];
    if (v != null && (best === -1 || v > values[best]!)) best = i;
  }
  return best;
}

export function nationalPeak(series: DispatchSeriesPoint[], start: number, renewable = false) {
  const slice = series.slice(start, start + 24);
  const field = !renewable && slice.some(p => (p.unserved_gw ?? 0) > 0) ? 'unserved_gw'
    : slice.some(p => p.re_curtail_gw > 0) ? 're_curtail_gw' : renewable ? 're_actual_gw' : 'load_gw';
  const labels = { unserved_gw: '全国缺供峰值', re_curtail_gw: '全国弃电峰值', load_gw: '全国负荷峰值', re_actual_gw: '风光出力峰值' };
  const index = start + peakIndex(slice.map(p => p[field] ?? null));
  return { index, field, label: labels[field], value: series[index]?.[field] };
}

/** 日前预测逐日请求，只允许播放当前完整交易日。 */
export function timelineRange(times: string[], day?: string): [number, number] {
  const start = day ? times.findIndex(t => formatCstClock(t).dayKey === day) : -1;
  if (start < 0) return [0, Math.max(0, times.length - 1)];
  let end = start;
  while (end + 1 < times.length && formatCstClock(times[end + 1]).dayKey === day) end++;
  return [start, end];
}
