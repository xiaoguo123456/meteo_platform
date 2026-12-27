import type { DispatchSeriesPoint } from './GridDispatchPanel';
import { fmt, formatCstClock, hasPriceHistory, type FlowRow, type MapView, type PriceMode, type ProvinceRow } from './energyPanoramaUtils';
import { marketValue } from './panoramaMapData';

export const briefSteps: MapView[] = ['exchange', 'renewable', 'corridor', 'price'];

/** 仅在主动翻页时定位时刻。保留风光峰值对应的通道状态，便于对照。 */
export function briefIndex(view: MapView, series: DispatchSeriesPoint[], now: number, at: number, tradeDay?: string) {
  if (view === 'exchange') return now;
  if (view === 'renewable') {
    const rows = series.slice(now, now + 24);
    const field = rows.some(r => r.re_curtail_gw > 0) ? 're_curtail_gw' : 're_actual_gw';
    return now + rows.reduce((top, row, i) => row[field] > rows[top][field] ? i : top, 0);
  }
  if (view === 'price' && tradeDay) {
    const hour = formatCstClock(series[at].time).hourOfDay;
    const i = series.findIndex(r => {
      const t = formatCstClock(r.time);
      return t.dayKey === tradeDay && t.hourOfDay === hour;
    });
    if (i >= 0) return i;
  }
  return at;
}

/** 讲解内容随时刻重算。仅比较同时、同口径的指标，不将同现的高载与弃电写成因果。 */
export function briefTitle(view: MapView, point: DispatchSeriesPoint, rows: ProvinceRow[], flows: FlowRow[], mode: PriceMode) {
  if (view === 'exchange') {
    if ((point.unserved_gw ?? 0) > 0) return '预计缺供 ' + fmt(point.unserved_gw, 2) + ' GW';
    const order = [...rows].sort((a, b) => b.net - a.net);
    const send = order[0], take = order[order.length - 1];
    if (send?.net > 0 && take?.net < 0)
      return send.short + '净送出 ' + fmt(send.net) + ' GW，' + take.short + '净受入 ' + fmt(-take.net) + ' GW';
    return '全国负荷 ' + fmt(point.load_gw) + ' GW';
  }
  if (view === 'renewable') {
    const top = rows.filter(r => r.curtail > 0).sort((a, b) => b.curtail - a.curtail)[0];
    if (!top || point.re_curtail_gw < 0.05) return '风光出力 ' + fmt(point.re_actual_gw) + ' GW';
    return '全国弃电 ' + fmt(point.re_curtail_gw) + ' GW，' + top.short + '最多 ' + fmt(top.curtail) + ' GW';
  }
  if (view === 'corridor') {
    if (flows.some(f => f.loading == null)) return '部分通道缺少方向限额';
    const high = flows.filter(f => f.high);
    const intra = high.filter(f => f.origin.province === f.destination.province).length;
    return high.length ? high.length + ' 条通道高载，省间 ' + (high.length - intra) + ' 条，省内 ' + intra + ' 条' : '各通道负载率均低于 90%';
  }
  if (view === 'price') {
    const markets = rows.flatMap(r => r.markets).filter(hasPriceHistory);
    if (!markets.length) return '日前电价与储能测算';
    const values = markets.map(m => marketValue(m, mode, point.time)).filter((v): v is number => v != null);
    if (mode !== 'hour') return (mode === 'stress' ? '压力筛选后' : '按收益门槛') + '，' + values.length + ' 个交易区有充放计划';
    if (values.length < 2) return '日前电价预测';
    return values.length + ' 个交易区，P50 最高与最低相差 ' + fmt(Math.max(...values) - Math.min(...values), 0) + ' 元/MWh';
  }
  return '';
}
