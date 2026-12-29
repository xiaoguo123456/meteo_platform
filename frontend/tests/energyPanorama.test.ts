import assert from 'node:assert/strict';
import { geoEquirectangular } from 'd3-geo';
import { createChinaConicProjection, PROVINCE_LABELS } from '../src/chinaMapGeo';
import type { DispatchCorridor, GridDispatchPayload } from '../src/GridDispatchPanel';
import { corridorAt, loadColor, LOAD_COLORS } from '../src/gridFlow';
import { matchesDispatch, panoramaUrl, validateGrid, validatePriceBatch } from '../src/usePanoramaData';
import { briefIndex, briefTitle, briefSteps } from '../src/panoramaBrief';
import { filteredFlows, loadByProvince, mapRoutes, nationalPeak, numberText, peakIndex, priceSpread, provinceLinks, timelineRange } from '../src/panoramaInsights';
import { overviewLabels } from '../src/panoramaLabels';
import { hasPriceHistory, planForMode, rankPlans, storagePlan, validateForecast, type ProvinceForecastItem, type SpotForecastResponse } from '../src/priceForecastData';
import {
  FLOW_FILTERS, alignHourly, assetPoints, fmt, formatCstClock, priceAt, provinceRows, queryPanoramaSearch, rankedFlows, validateAssets,
  type PanoramaAssetsPayload, type PanoramaWeatherPayload,
} from '../src/energyPanoramaUtils';
import { assetRadius, clusterAssets, weatherAt } from '../src/EnergyPanoramaCanvas';
import { exchangeScale, flowCurve, layoutLabels, marketValue, noData, provinceFill, renewableColor, renewableScale, routeMarks, screenRoute, transferColor, valueLabel } from '../src/panoramaMapData';

const midnight = '2026-12-26T16:00:00Z';
const cst = '2026-12-27T00:00:00+08:00';
assert.equal(formatCstClock(midnight).dayKey, '2026-12-27');
assert.equal(formatCstClock(cst).hourOfDay, 0);
assert.equal(fmt(-0.001), '0.0');
assert.equal(fmt(null), '—');
assert.equal(valueLabel(16, 'stress'), '<0.01', '小额正值不能显示为零');
assert.equal(valueLabel(100, 'stress'), '0.01');
assert.equal(valueLabel(-0.25, 'hour'), '-0.25');
const aligned = alignHourly([{ time: '2026-12-20T00:00+08:00', power: 99 }, { time: midnight, power: 0 }],
  [cst, '2026-12-27T01:00:00+08:00']);
assert.equal(aligned[0]?.power, 0);
assert.equal(aligned[1], undefined, '缺少有效时刻时不取历史数据');

const channel = {
  corridor_id: 'a', from_node: 'u', from_name: '甲', to_node: 'v', to_name: '乙',
  hourly_gw: [-2.72, 5.85, 0], eff_cap_gw: 6.5, eff_rev_cap_gw: 2.72,
} as DispatchCorridor;
const back = corridorAt(channel, 0);
assert.equal(back.sender, 'v');
assert.equal(back.to, '甲');
assert.equal(back.loading, 100);
assert.equal(corridorAt(channel, 1).high, true, '达到九成按高载处理');
assert.equal(corridorAt(channel, 2).loading, 0);
assert.equal(corridorAt({ ...channel, eff_rev_cap_gw: undefined }, 0).loading, null, '旧版反向容量缺失时保留未知');

const limited = {
  ...channel, loss_pct: 5,
  operations: [
    { index: 0, published_at: cst, forward_gw: 4, reverse_gw: 3, plan_gw: -2 },
    { index: 1, published_at: cst, forward_gw: 6, reverse_gw: null, plan_gw: null, forward_samples: 9 },
    { index: 2, published_at: cst, forward_gw: 0, reverse_gw: 0, plan_gw: null },
  ],
};
assert.equal(corridorAt(limited, 0).cap, 3);
assert.equal(corridorAt(limited, 0).received, 2.72 * .95);
assert.equal(corridorAt(limited, 1).limitLabel, '历史估算');
assert.ok(Math.abs(corridorAt(limited, 1).remaining! - .15) < 1e-8);
assert.equal(corridorAt(limited, 2).loading, null);
assert.equal(corridorAt(limited, 2).inactive, true);
assert.equal(corridorAt({ ...channel, pending: true, eff_cap_gw: 0 }, 2).limitLabel, '限额待核');

const market = {
  area_code: '150000000000', name: '蒙西', target_date: '2026-12-27',
  train_price_days: 31, calibration_mode: 'cold_start_physics', summary: {},
  hourly: [{ hour: 0, p50: -25 }],
  storage_plan: {
    recommended_mode: 'two_cycle', stress_mode: 'one_cycle',
    one_cycle: { net_revenue_yuan: 1700, conservative_yuan: 600 },
    two_cycle: { net_revenue_yuan: 2600, conservative_yuan: -300 },
  },
} as ProvinceForecastItem;
assert.equal(priceAt(market, midnight)?.p50, -25);
assert.equal(priceAt(market, '2026-12-28T00:00+08:00'), undefined, '跨日同小时不能冒用上一日电价');
assert.equal(hasPriceHistory({ ...market, train_price_days: 0 }), false);
assert.equal(marketValue({ ...market, price_available: false }, 'hour', cst), null);
assert.equal(marketValue(market, 'storage', cst), 2600);
assert.equal(marketValue(market, 'stress', cst), 600);
assert.equal(storagePlan({ ...market, storage_plan: { ...market.storage_plan, recommended_mode: 'hold' } }), null);
assert.equal(storagePlan({ ...market, storage_plan: { ...market.storage_plan, stress_mode: undefined } }, true), null);
const one = { ...market, area_code: '2', storage_plan: { ...market.storage_plan,
  one_cycle: { ...market.storage_plan.one_cycle!, net_revenue_yuan: 2400, conservative_yuan: 900 },
  two_cycle: { ...market.storage_plan.two_cycle!, net_revenue_yuan: 2450 },
} };
assert.equal(planForMode(market, 'one_cycle')?.net_revenue_yuan, 1700);
assert.equal(planForMode(market, 'two_cycle')?.net_revenue_yuan, 2600);
assert.equal(rankPlans([market, one], 'stress')[0].plan?.conservative_yuan, 900);
assert.equal(rankPlans([market, one], 'one_cycle')[0].item, one);
assert.equal(rankPlans([one, market], 'two_cycle')[0].item, market);
assert.equal(rankPlans([market, { ...one, price_available: false }], 'auto').length, 1);
const complete = { ...market, hourly: Array.from({ length: 24 }, (_, hour) => ({
  ...market.hourly[0], hour, p10: -50, p90: 100,
})) };
const testMarkets = (...provinces: ProvinceForecastItem[]) => validateForecast({
  target_date: market.target_date, province_count: provinces.length, provinces,
} as SpotForecastResponse);
assert.equal(testMarkets(complete, { ...one, hourly: [], train_price_days: 0, summary: null }), '');
assert.match(testMarkets(market), /缺失/);
assert.match(testMarkets(complete, complete), /重复/);
assert.match(testMarkets({ ...complete, target_date: '2026-12-28' }), /日期/);
assert.match(testMarkets({ ...complete, hourly: complete.hourly.map(h => ({ ...h, p90: -80 })) }), /错位/);
assert.match(testMarkets({ ...complete, hourly: complete.hourly.map(h => ({ ...h, hour: 0 })) }), /错位/);

const hourly = { load_gw: [80], net_export_gw: [2], wind_actual_gw: [8], solar_actual_gw: [0],
  re_curtail_gw: [0], re_actual_gw: [8], re_avail_gw: [8] };
const grid = {
  generated_at: midnight, times: [cst],
  national: { series: [{ time: midnight, load_gw: 100, re_avail_gw: 16, re_actual_gw: 16, re_curtail_gw: 0, util_pct: 100 }] },
  nodes: ['u', 'v'].map((id, i) => ({ node_id: id, load_lat: 40, load_lon: 111 + i, region: '华北', name: '节点' + id,
    province: '内蒙古自治区', hourly: { ...hourly, net_export_gw: [i ? -2 : 2] } })),
  corridors: [{ ...channel, hourly_gw: [2] }],
} as GridDispatchPayload;
assert.equal(validateGrid(grid), '');
assert.match(validateGrid({ ...grid, times: ['2026-12-27T01:00+08:00'] }), /错位/);
assert.match(validateGrid({ ...grid, nodes: [grid.nodes[0]] }), /端点/);
assert.match(validateGrid({ ...grid, nodes: [grid.nodes[0], grid.nodes[0]] }), /重复/);
const dispatch = { ...grid, model_requested: 'ensemble', model: 'ifs', catalog_version: 'A' };
const response = { dispatch_generated_at: midnight, model: 'ifs', dispatch_catalog_version: 'A' } as SpotForecastResponse;
assert.equal(matchesDispatch(dispatch, response), true, '两者回退到同一实际模式可以对照');
assert.equal(matchesDispatch(dispatch, { ...response, model: 'ensemble' }), false);
assert.equal(matchesDispatch({ ...dispatch, limit_version: 'B' }, { ...response, dispatch_limit_version: 'A' }), false);
assert.equal(matchesDispatch({ ...dispatch, limit_version: 'B' }, { ...response, dispatch_limit_version: 'B' }), true);
assert.equal(matchesDispatch(dispatch, { ...response, dispatch_catalog_version: 'B' }), false);
assert.equal(matchesDispatch(dispatch, { ...response, dispatch_engine_version: '新版' }), false);
assert.equal(matchesDispatch(dispatch, { ...response, dispatch_generated_at: undefined }), false);
const meta = { available_models: ['ifs', 'gfs'], model_count: 2, weights: { ifs: .6, gfs: .4 },
  weight_source: 'prior', evaluated_days: 0, source_times: { ifs: midnight, gfs: cst }, hourly_weights: [{ ifs: 1 }] };
const fused = { ...dispatch, model: 'ensemble', ensemble_meta: meta };
const prices = { ...response, model: 'ensemble', ensemble_meta: meta };
assert.equal(matchesDispatch(fused, prices), true);
assert.equal(matchesDispatch(fused, { ...prices, ensemble_meta: { ...meta, source_times: { ...meta.source_times, aifs: midnight } } }), false);
assert.equal(matchesDispatch(fused, { ...prices, ensemble_meta: { ...meta, weights: { ifs: .5, gfs: .5 } } }), false);
assert.equal(matchesDispatch(fused, { ...prices, ensemble_meta: { ...meta, hourly_weights: [{ gfs: 1 }] } }), false);
const dayHours = Array.from({ length: 24 }, (_, h) => new Date(Date.parse(midnight) + h * 3600000).toISOString());
const dayGrid = {
  ...dispatch, times: dayHours,
  national: { ...grid.national, series: dayHours.map(time => ({ ...grid.national.series[0], time })) },
  nodes: grid.nodes.map(n => ({ ...n, hourly: Object.fromEntries(
    Object.entries(n.hourly).map(([key, values]) => [key, dayHours.map(() => values[0])]),
  ) })),
  corridors: grid.corridors.map(c => ({ ...c, hourly_gw: dayHours.map(() => 2) })),
} as GridDispatchPayload;
const pair = { dispatch: dayGrid, forecast: { ...response, target_date: market.target_date, province_count: 1, provinces: [complete] } };
assert.equal(validatePriceBatch(pair, 'ensemble', market.target_date, grid), '', '同步时允许两者一起回退');
assert.match(validatePriceBatch(pair, 'gfs', market.target_date, grid), /不一致/);
assert.match(validatePriceBatch(pair, 'ensemble', '2026-12-28', grid), /交易日/);
assert.match(validatePriceBatch({ ...pair, dispatch }, 'ensemble', market.target_date, grid), /交易日/);
assert.match(validatePriceBatch(pair, 'ensemble', market.target_date, { ...grid, generated_at: dayHours[1] }), /早于/);
assert.match(validatePriceBatch({ ...pair, forecast: { ...pair.forecast, dispatch_generated_at: dayHours[1] } },
  'ensemble', market.target_date, grid), /不一致/);
assert.equal(panoramaUrl('/api/a', 0, 0), '/api/a');
assert.equal(panoramaUrl('/api/a', 15, 0), '/api/a?_refresh=15');
assert.equal(panoramaUrl('/api/a?model=ifs', 15, 23), '/api/a?model=ifs&_refresh=23');
const [row] = provinceRows(grid, 0, [market, { ...market, area_code: '150000000001', name: '蒙东' }]);
assert.equal(row.net, 0, '省内送受相抵');
assert.equal(row.markets.length, 2);
assert.equal(provinceRows({ ...grid, province_net_gw: { 内蒙古自治区: [-1.25] } }, 0, [])[0].net, -1.25);
assert.equal(provinceFill(row, 'price', cst, 'hour'), noData, '蒙东、蒙西不合成全省单一电价');
for (const n of [-30, -7, 0, 7, 30]) {
  assert.equal(exchangeScale[n + 30], provinceFill({ ...row, net: n }, 'exchange', cst, 'hour'), '图例与省域的送受色阶相同');
}
assert.notEqual(transferColor(0), noData, '零净交换与缺数据应区分');
assert.notEqual(transferColor(7), transferColor(-7), '等量送出与受入应区分');
assert.equal(transferColor(41), transferColor(30));
for (const u of [70, 75, 85, 92, 100]) {
  assert.equal(renewableScale[u - 70], provinceFill({ ...row, util: u }, 'renewable', cst, 'hour'), '图例与省域的消纳率色阶相同');
}
assert.equal(new Set([70, 80, 85, 92, 100].map(renewableColor)).size, 5, '70% 至 100% 关键消纳分档色阶必须清晰区分');
assert.equal(renewableColor(62), renewableColor(70), '低于 70% 归入最深档');
assert.equal(provinceFill({ ...row, util: null }, 'renewable', cst, 'hour'), noData);
const splitGrid = {
  ...grid,
  nodes: [
    { ...grid.nodes[0], name: '送端基地', hourly: { ...hourly, re_avail_gw: [10], re_actual_gw: [7.6], re_curtail_gw: [2.4] } },
    { ...grid.nodes[1], name: '负荷中心', hourly: { ...hourly, re_avail_gw: [10], re_actual_gw: [9.8], re_curtail_gw: [0.2] } },
  ],
} as GridDispatchPayload;
const [splitRow] = provinceRows(splitGrid, 0, []);
assert.equal(splitRow.worstNode?.node.name, '送端基地', '拆分省区应识别消纳率最低的子节点');
assert.ok(Math.abs((splitRow.worstNode?.util ?? 0) - 76) < 1e-6);
assert.ok(Math.abs((splitRow.util ?? 0) - 87) < 1e-6);
const [singleRow] = provinceRows({ ...splitGrid, nodes: [splitGrid.nodes[0]] }, 0, []);
assert.equal(singleRow.worstNode, null, '单节点省区不重复标注子节点');

const route = flowCurve(rankedFlows(grid, 0)[0], { width: 320, height: 250, x: 0, y: 0, k: 1 },
  geoEquirectangular().center([111, 40]).translate([100, 120]).scale(6000));
const enlarged = screenRoute(route, { width: 1280, height: 580, x: -524, y: -100, k: 4 }, .75, -10, 26);
assert.equal(enlarged.x1, (route.x1 * .75 - 10) * 4 - 524);
assert.equal(enlarged.y2, (route.y2 * .75 + 26) * 4 - 100);
assert.equal(enlarged.cy, (route.cy * .75 + 26) * 4 - 100, '缩放不重新拟合线路弧度');
const reserved = routeMarks(route, false);
assert.deepEqual(reserved.map(m => [m.x, m.y]), [[route.x1, route.y1], [route.x2, route.y2], [route.x, route.y]], '通道图保留两端和箭头位置');
const middleY = (route.y1 + 2 * route.cy + route.y2) / 4;
assert.ok(routeMarks(route, true).some(m => Math.abs(m.x - (route.x1 + route.x2) / 2) < 4 && Math.abs(m.y - middleY) < 1),
  '省间送受图沿弧线避让，避免地名压在线路中段');

const exchangeRows = new Map(Object.entries({ '150000': 34, '530000': 24, '510000': 17, '440000': -30, '320000': -26, '330000': -19 })
  .map(([code, net]) => [code, { ...row, code, net, entity: { ...row.entity, code } }] as const));
for (const [width, height] of [[1140, 565], [370, 289], [300, 289]]) {
  const frame = { width, height, k: 1, x: 0, y: 0 };
  const proj = createChinaConicProjection(width, height, width < 600 ? 10 : 38, width < 600 ? 16 : 19);
  const anchors = Array.from(exchangeRows.keys(), code => {
    const { short, coord } = PROVINCE_LABELS[code];
    const [x, y] = proj(coord)!;
    return { code, x, y, short, compact: false };
  });
  const marks = anchors.map(({ x, y }) => ({ x, y, r: 5 }));
  const labels = layoutLabels(anchors, exchangeRows, frame, proj, 'exchange', cst, 'hour', null, marks).filter(l => l.sub);
  assert.equal(labels.length, width < 600 ? 2 : 6, '局部图自动避让，紧凑图幅保留两个方向的首位，桌面保留各前三名');
  for (const l of labels) {
    assert.equal(l.entity?.kind === 'province' && l.entity.code, l.code, '外置标注仍指向原省份');
    assert.ok(l.x >= l.w && l.x + l.w <= width && l.y >= l.h && l.y + l.h <= height);
    assert.ok(!marks.some(m => Math.abs(l.x - m.x) < l.w + m.r && Math.abs(l.y - m.y) < l.h + m.r), '避开线路端点');
    assert.ok(!labels.some(b => b !== l && Math.abs(b.x - l.x) < b.w + l.w && Math.abs(b.y - l.y) < b.h + l.h), '重点标注互不覆盖');
    const anchor = anchors.find(a => a.code === l.code)!;
    assert.ok(l.leader && Math.hypot(l.x + l.leader.x - anchor.x, l.y + l.leader.y - anchor.y) < 1e-6, '引线连回省区原始锚点');
  }
  assert.ok(assetRadius(5000, frame) > assetRadius(200, frame));
  if (width < 600) assert.ok(assetRadius(5000, frame) < assetRadius(5000, { ...frame, k: 3 }), '小图幅缩小场站圆，放大后恢复');
}
const series = Array.from({ length: 48 }, (_, i) => ({
  ...grid.national.series[0], time: new Date(Date.parse(cst) + i * 3600000).toISOString(),
  re_actual_gw: i === 9 ? 50 : 0, re_curtail_gw: i === 13 ? 8 : i === 24 ? 10 : 0,
}));
assert.equal(briefIndex('exchange', series, 0), 0);
assert.equal(briefIndex('renewable', series, 0), 13, '只定位接下来 24 个小时内的峰值');
assert.equal(briefIndex('renewable', series.map(p => ({ ...p, re_curtail_gw: 0 })), 0), 9);
assert.deepEqual(Object.values(FLOW_FILTERS), ['全国概览', '输电瓶颈', '全部通道']);
assert.deepEqual(briefSteps, ['exchange', 'renewable', 'price'], '电力流向只讲一页');
assert.equal(briefIndex('price', series, 0, '2026-12-28'), 37);
assert.doesNotMatch(briefTitle('price', series[37], [row], [], 'hour'), /相差/, '缺少同一交易日的电价时不能报跨区价差');

// 全国总览使用固定制图位置，局部缩放改用逐点避让。
const atlasProjection = createChinaConicProjection(1120, 620, 16, 28);
const baseLabels = { rows: [...exchangeRows.values()], flows: [], routes: [],
  selected: undefined, view: 'exchange' as const, projection: atlasProjection, time: cst, small: false, more: false };
const mainLabels = overviewLabels(baseLabels);
assert.deepEqual(mainLabels.pins.map(p => p.entity.code), ['150000', '530000', '440000', '320000']);
assert.deepEqual(overviewLabels({ ...baseLabels, small: true }).pins.map(p => p.entity.code), ['150000', '440000']);
assert.ok(overviewLabels({ ...baseLabels, more: true }).places.length > mainLabels.places.length);
const ne = { ...row, code: '230000', name: '黑龙江省', short: '黑龙江', net: 15, entity: { ...row.entity, code: '230000' } };
const [originalNE] = overviewLabels({ ...baseLabels, rows: [ne] }).pins;
const [movedNE] = overviewLabels({ ...baseLabels, rows: [ne],
  obstacles: [{ left: 965, top: 59, right: 1018, bottom: 220 }] }).pins;
assert.deepEqual(movedNE.point, originalNE.point, '缩放工具占位不能改变引线的地理锚点');
assert.ok(movedNE.slot[0] + 50 <= 965, '重点标注避开右上角缩放按钮');
assert.equal(numberText(11.05), '11.1');
assert.equal(numberText(-.001, 2), '0.00');
assert.equal(numberText(null), '—');
assert.equal(peakIndex([null, 0, 0, 100], 0, 3), 1, '相同峰值取最早的有效时刻');
assert.equal(peakIndex([null, null]), -1);
assert.equal(nationalPeak(series.map((p, i) => ({ ...p, unserved_gw: i === 11 ? 1 : 0 })), 0).index, 11);
assert.equal(briefIndex('price', series, 4, '2027-01-01'), 4, '没有对应交易日时保留起点');
assert.equal(briefIndex('exchange', series, 1), 1, '返回流向页恢复进入时刻');
assert.deepEqual(timelineRange(series.map(p => p.time), '2026-12-28'), [24, 47]);
assert.deepEqual(timelineRange(series.map(p => p.time)), [0, 47]);
const quotes = { ...row, markets: [market, { ...market, name: '蒙东', area_code: '150000000001',
  hourly: [{ ...market.hourly[0], p50: 75 }] }, { ...market, train_price_days: 0, hourly: [{ ...market.hourly[0], p50: 999 }] }] };
assert.equal(priceSpread([quotes], midnight), 100, '跨区价差包含负电价，剔除无历史的报价');
assert.equal(priceSpread([quotes], series[24].time), null);
assert.equal(priceSpread([{ ...row, markets: [market] }], midnight), null, '单个报价不能计算最大价差');

const makeRegion = (code: string, name: string, net: number) => ({
  ...row, code, name, net, short: name.slice(0, 2), entity: { ...row.entity, code, name },
});
const gd = makeRegion('440000', '广东省', -8), yn = makeRegion('530000', '云南省', 5.74), gz = makeRegion('520000', '贵州省', 2.26);
const regions = [gd, yn, gz];
function lineBetween(id: string, from: typeof row, to: typeof row, gw: number) {
  const c = { ...channel, kind: 'uhvdc' as const, corridor_id: id, hourly_gw: [gw], eff_cap_gw: gw };
  return rankedFlows({ ...grid, corridors: [c], nodes: [{ ...grid.nodes[0], province: from.name },
    { ...grid.nodes[1], province: to.name }] }, 0)[0];
}
const routes = [lineBetween('云粤甲', yn, gd, 5), lineBetween('云粤乙', yn, gd, .74),
  lineBetween('黔粤', gz, gd, 4.26), lineBetween('粤黔', gd, gz, 2), lineBetween('粤内', gd, gd, 8)];
assert.deepEqual(provinceLinks(gd, regions, routes).map(s => s.value), [5.74, 4.26]);
const lossy = [{ ...routes[0], received: 4.75 }];
assert.equal(provinceLinks(gd, regions, lossy)[0].value, 4.75);
assert.equal(provinceLinks(yn, regions, lossy)[0].value, 5);
assert.equal(loadByProvince(regions, [{ ...routes[0], high: false, inactive: true, loading: null }]).get(gd.code), 0);
assert.equal(briefTitle('exchange', series[0], regions, routes, 'hour'), '广东受入电力的 57.4% 来自云南',
  '合并同省来源，用总受入做分母，排除外送和省内断面');
assert.equal(loadByProvince(regions, routes).get(gd.code), 5, '省内断面只计一次');
assert.equal(loadByProvince(regions, [{ ...routes[0], loading: null }]).get(gd.code), null, '方向限额缺失不能当作零高载');
assert.deepEqual(mapRoutes('exchange', routes, 'main', null).map(f => f.c.corridor_id), ['云粤甲'],
  '全国主图优先保留功率最大的跨省路径，不重复描绘同一端点');
assert.equal(mapRoutes('exchange', routes, 'high', null).length, 4, '旧快照主图同样限制四条');
assert.equal(mapRoutes('exchange', routes, 'main', gd.entity, gd).length, 5, '选省同时保留受入、外送及省内断面');
assert.equal(mapRoutes('exchange', routes, 'all', yn.entity, yn).length, 2);
assert.equal(mapRoutes('exchange', routes, 'main', routes[4].entity)[0], routes[4], '可单独查看全国图未标注的省内断面');
const mixed = routes.map((f, i) => i === 0 ? { ...f, high: false, loading: 50 } : f);
assert.equal(mapRoutes('exchange', mixed, 'high', null).length, 4);
assert.equal(briefTitle('exchange', series[0], regions, mixed, 'hour', 'high'), '暂无瓶颈评估，当前高载 4 条');
assert.equal(briefTitle('exchange', series[0], regions, mixed, 'hour', 'all'), '全国共 5 条通道，4 条高载');
assert.equal(briefTitle('exchange', series[0], regions, [mixed[0]], 'hour', 'high'), '暂无瓶颈评估，当前高载 0 条');
assert.equal(briefTitle('exchange', series[0], regions, [{ ...mixed[0], loading: null }], 'hour', 'high'), '部分通道缺少方向限额');
const assessed = routes.map((route, i) => {
  const c = { ...route.c, impact: {
    hourly_shadow: [i === 0 ? 0 : 1], hourly_support: [i === 1 ? .4 : 1],
    curtail_saved_mwh: [10000, 9000, 8000, 0, 0][i], unserved_saved_mwh: i === 4 ? 10 : 0, objective_gain: 1,
  } };
  return { ...route, ...corridorAt(c, 0), c };
});
assert.deepEqual(filteredFlows(assessed, 'high').map(f => f.c.corridor_id), ['粤内', '黔粤', '粤黔'],
  '保供优先于消纳与调度成本，排除无边际影响或模式支持不足的高载通道');
assert.equal(loadByProvince(regions, assessed, true).get(gd.code), 3);
assert.match(briefTitle('exchange', series[0], regions, assessed, 'hour', 'high'), /可减少缺供 0.01 GWh/);
assert.equal(corridorAt({ ...assessed[2].c, hourly_loading_pct: [80] }, 0).impact, null);
assert.equal(corridorAt({ ...channel, normal_cap_gw: 6.5, operations: [
  { index: 0, published_at: cst, forward_gw: null, reverse_gw: null, plan_gw: -3 },
] }, 0).cap, 3, '反向计划修正模型限额');
assert.ok(mapRoutes('exchange', mixed, 'main', null).includes(mixed[4]), '为高载通道留出位置');
assert.equal(mapRoutes('renewable', mixed, 'main', null).length, 0);
assert.equal(mapRoutes('exchange', [{ ...routes[0], inactive: true }], 'all', null).length, 0);
const parallel = [21, 26, 31, 36, 41, 46].map((lat, i) => ({
  ...routes[0], flow: i + 2, c: { ...routes[0].c, corridor_id: '通道' + i },
  origin: { ...routes[0].origin, province: '送' + i, load_lat: lat, load_lon: 100 },
  destination: { ...routes[0].destination, province: '受' + i, load_lat: lat, load_lon: 119 },
}));
const primary = mapRoutes('exchange', parallel, 'main', null);
assert.equal(primary.length, 4, '全国默认最多四条主线');
assert.equal(primary[0], parallel[5], '最大省间功率始终入选');
const overlap = { ...parallel[0], origin: { ...parallel[5].origin, province: '相邻送端' },
  destination: { ...parallel[5].destination, province: '相邻受端' } };
assert.deepEqual(mapRoutes('exchange', [parallel[5], overlap], 'main', null), [parallel[5]], '重叠路径只显示较大的通道');
assert.deepEqual([null, 0, 69.99, 70, 89.99, 90, 100].map(loadColor), [
  LOAD_COLORS.unknown, LOAD_COLORS.normal, LOAD_COLORS.normal, LOAD_COLORS.busy, LOAD_COLORS.busy,
  LOAD_COLORS.high, LOAD_COLORS.high,
]);

const assets = {
  counts: { stations: 2, counties: 0, hydro_stations: 0, nuclear_bases: 0 },
  stations: [['s1', '风场甲', 0, 110, 40, 80, '内蒙古自治区'], ['s2', '风场乙', 0, 110, 40, 20, '内蒙古自治区']],
  counties: [], hydro_stations: [], nuclear_bases: [],
} as unknown as PanoramaAssetsPayload;
assert.equal(validateAssets(assets), '');
assert.match(validateAssets({ ...assets, stations: [] }), /数量/);
assert.match(validateAssets({ ...assets, stations: [assets.stations[0], assets.stations[0]] }), /重复/);
assert.match(validateAssets({ ...assets, stations: [assets.stations[0], ['s3', '风场丙', 0, 110, NaN, 2, '山西省']] }), /位置/);
const points = assetPoints(assets);
const combined = clusterAssets(points, geoEquirectangular().center([110, 40]).translate([50, 50]),
  { x: 0, y: 0, width: 100, height: 100, k: 1 });
assert.equal(combined.length, 1);
assert.equal(combined[0].items.length, 2, '同坐标的不同项目均可下钻');
assert.equal(combined[0].mw, 100);
assert.equal(queryPanoramaSearch('s2', grid, points)[0].asset, 'wind');

const weather: PanoramaWeatherPayload = {
  available: true, requested_model: 'ensemble', model: 'ifs', width: 2, height: 2,
  lon0: 110, lat0: 40, dx: 1, dy: 1, field: 'temperature', scalar: [-10, 0, 0, 10],
};
assert.equal(weatherAt(weather, 110.5, 40.5), 0, '没有风场也可以读取标量');
assert.equal(weatherAt(weather, 111, 41), 10, '最后一列最后一行仍是有效格点');
assert.equal(weatherAt(weather, 111.1, 41), null);
const wind = { ...weather, field: 'wind' as const, u: [3, null, 3, 3], v: [4, 4, 4, 4] };
assert.equal(weatherAt(wind, 110, 40), 5);
assert.equal(weatherAt(wind, 110.5, 40.5), null, '插值需要的分量缺测时不填零');
console.log('电力全景图方向、时刻、区域、策略、聚合、格点、标注和演示测试通过');
