import type { DispatchSeriesPoint } from './GridDispatchPanel';
import { flowName } from './panoramaMapData';
import { fmt, formatCstClock, FLOW_TYPES, type FlowFilter, type FlowRow, type MapView, type PriceMode, type ProvinceRow } from './energyPanoramaUtils';
import { byNet, filteredFlows, hasImpacts, impactText, nationalPeak, numberText, priceRanking, provinceLinks, renewableRanking } from './panoramaInsights';

export const briefSteps: MapView[] = ['exchange', 'renewable', 'price'];

/** 从进入演示时的时刻出发，双向翻页定位到同一帧，保持讲解时刻一致。 */
export function briefIndex(view: MapView, series: DispatchSeriesPoint[], base: number, tradeDay?: string) {
  if (view === 'renewable') return nationalPeak(series, base, true).index;
  if (view === 'price' && tradeDay) {
    const i = series.findIndex(r => {
      const t = formatCstClock(r.time);
      return t.dayKey === tradeDay && t.hourOfDay === 13;
    });
    if (i >= 0) return i;
  }
  return base;
}

/** 讲解内容随时刻重算。仅比较同时、同口径的指标，不将同现的高载与弃电写成因果。 */
export function briefTitle(view: MapView, point: DispatchSeriesPoint, rows: ProvinceRow[], flows: FlowRow[], mode: PriceMode, filter: FlowFilter = 'main') {
  if (view === 'exchange') {
    if (filter !== 'high' && (point.unserved_gw ?? 0) > 0) return '预计缺供 ' + fmt(point.unserved_gw, 2) + ' GW';
    if (filter !== 'main') {
      const scope = filter === 'high' ? flows : filteredFlows(flows, filter);
      if (scope.some(f => !f.inactive && f.loading == null)) return '部分通道缺少方向限额';
      const busy = scope.filter(f => f.high).length;
      if (filter === 'high') {
        if (!hasImpacts(scope)) return '暂无瓶颈评估，当前高载 ' + busy + ' 条';
        const first = filteredFlows(scope, 'high')[0];
        if (!first?.impact) return '当前未识别出输电瓶颈';
        const verb = first.impact.kind === 'supply' ? '可减少缺供' : '可减少弃电';
        return flowName(first) + (first.impact.energy != null ?
          ' 限额提高 10%，本批 ' + first.c.hourly_gw.length + ' 小时' + verb + ' ' + impactText(first) + ' GWh' :
          first.impact.kind === 'cost' ? ' 对当前调度成本影响较大' : ' 存在约束，整窗影响待复算');
      }
      return (filter === 'all' ? '全国' : FLOW_TYPES[filter]) + '共 ' + scope.length + ' 条通道，' + busy + ' 条高载';
    }
    const order = byNet(rows);
    const send = order[0], take = order[order.length - 1];
    if (take?.net < 0) {
      const sources = provinceLinks(take, rows, flows, true);
      const total = sources.reduce((sum, s) => sum + s.value, 0);
      if (total > 0) return take.short + '受入电力的 ' + numberText(sources[0].value / total * 100) + '% 来自' + sources[0].row.short;
      if (send.net > 0) return send.short + '净送出最多，' + take.short + '净受入最多';
    }
    return '全国负荷 ' + numberText(point.load_gw) + ' GW';
  }
  if (view === 'renewable') {
    const top = renewableRanking(rows, true)[0];
    if (!top || point.re_curtail_gw < .05)
      return point.re_avail_gw > 0 ? '全国风光消纳率 ' + numberText(point.util_pct) + '%' : '当前无可用风光出力';
    const share = top.curtail / point.re_curtail_gw * 100;
    return top.short + '弃电最多，' + (share > 100 ? '弃电功率 ' + numberText(top.curtail, 2) + ' GW' : '占全国 ' + numberText(share) + '%');
  }
  if (view === 'price') {
    if (mode !== 'hour') return mode === 'stress' ? '储能压力筛选' : '储能日净收益';
    const prices = priceRanking(rows, point.time);
    if (prices.length < 2) return '日前电价预测';
    const first = prices[0], last = prices[prices.length - 1];
    return first.value === last.value ? '各交易区电价相同' : first.market.name + '电价最高，' + last.market.name + '最低';
  }
  return '';
}
