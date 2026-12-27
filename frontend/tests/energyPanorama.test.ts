import assert from 'node:assert/strict';
import { geoEquirectangular } from 'd3-geo';
import { createChinaConicProjection, PROVINCE_LABELS } from '../src/chinaMapGeo';
import type { DispatchCorridor, GridDispatchPayload } from '../src/GridDispatchPanel';
import { corridorAt } from '../src/gridFlow';
import { matchesDispatch, panoramaUrl, validateGrid } from '../src/usePanoramaData';
import { briefIndex, briefTitle } from '../src/panoramaBrief';
import { hasPriceHistory, planForMode, rankPlans, storagePlan, validateForecast, type ProvinceForecastItem, type SpotForecastResponse } from '../src/priceForecastData';
import {
  alignHourly, assetPoints, fmt, formatCstClock, priceAt, provinceRows, queryPanoramaSearch, rankedFlows, validateAssets,
  type PanoramaAssetsPayload, type PanoramaWeatherPayload,
} from '../src/energyPanoramaUtils';
import { assetRadius, clusterAssets, weatherAt } from '../src/EnergyPanoramaCanvas';
import { exchangeScale, flowCurve, layoutLabels, marketValue, noData, provinceFill, routeMarks, transferColor, valueLabel } from '../src/panoramaMapData';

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
assert.equal(panoramaUrl('/api/a', 0, 0), '/api/a');
assert.equal(panoramaUrl('/api/a', 15, 0), '/api/a?_refresh=15');
assert.equal(panoramaUrl('/api/a?model=ifs', 15, 23), '/api/a?model=ifs&_refresh=23');
const [row] = provinceRows(grid, 0, [market, { ...market, area_code: '150000000001', name: '蒙东' }]);
assert.equal(row.net, 0, '省内送受相抵');
assert.equal(row.markets.length, 2);
assert.equal(provinceFill(row, 'price', cst, 'hour'), noData, '蒙东、蒙西不合成全省单一电价');
for (const n of [-30, -7, 0, 7, 30]) {
  assert.equal(exchangeScale[n + 30], provinceFill({ ...row, net: n }, 'exchange', cst, 'hour'), '图例与省域的送受色阶相同');
}
assert.notEqual(transferColor(0), noData, '零净交换与缺数据应区分');
assert.notEqual(transferColor(7), transferColor(-7), '等量送出与受入应区分');
assert.equal(transferColor(41), transferColor(30));

const route = flowCurve(rankedFlows(grid, 0)[0], { width: 320, height: 250, x: 0, y: 0, k: 1 },
  geoEquirectangular().center([111, 40]).translate([100, 120]).scale(6000));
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
  assert.equal(labels.length, width < 600 ? 2 : 6, '紧凑图幅保留两个方向的首位，桌面保留各前三名');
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
assert.equal(briefIndex('exchange', series, 0, 23), 0);
assert.equal(briefIndex('renewable', series, 0, 2), 13, '只定位接下来 24 个小时内的峰值');
assert.equal(briefIndex('renewable', series.map(p => ({ ...p, re_curtail_gw: 0 })), 0, 2), 9);
assert.equal(briefIndex('corridor', series, 0, 13), 13);
assert.equal(briefIndex('price', series, 0, 13, '2026-12-28'), 37);
assert.doesNotMatch(briefTitle('price', series[37], [row], [], 'hour'), /相差/, '缺少同一交易日的电价时不能报跨区价差');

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
console.log('电力全景图方向、时刻、区域、策略、聚合与格点测试通过');
