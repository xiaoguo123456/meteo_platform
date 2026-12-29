import type { DispatchCorridor, DispatchNode, GridDispatchPayload } from './GridDispatchPanel';
import type { HydroBasinDemItem } from './WatershedDemMap';
import { hasPriceHistory, type ProvinceForecastItem } from './priceForecastData';
export { hasPriceHistory, storagePlan } from './priceForecastData';
import { PROVINCE_LABELS } from './chinaMapGeo';
import { corridorAt } from './gridFlow';

export type PanoramaModelId = 'ensemble' | 'ifs' | 'gfs' | 'aifs' | 'grapes';
export type PanoramaWeatherField = 'wind' | 'temperature' | 'cloud' | 'precipitation';
export const MAP_VIEWS = {
  exchange: '电力流向', renewable: '风光消纳',
  price: '现货电价', assets: '电源分布', weather: '气象水情',
} as const;
export const ASSET_TYPES = {
  wind: '风电', solar: '光伏', county: '分布式', hydro: '水电', nuclear: '核电',
} as const;
export const WEATHER_TYPES = {
  wind: '风速', temperature: '气温', cloud: '云量', precipitation: '降水', basin: '流域来水',
} as const;
export type MapView = keyof typeof MAP_VIEWS;
export type AssetFilter = keyof typeof ASSET_TYPES;
export type WeatherLayer = keyof typeof WEATHER_TYPES;
export type PriceMode = 'hour' | 'storage' | 'stress';
export const ASSET_COLORS = {
  wind: '#008575', solar: '#bd6707', county: '#7351bf', hydro: '#1761de', nuclear: '#ce4a38',
};
export const FLOW_FILTERS = { main: '全国概览', high: '输电瓶颈', all: '全部通道' } as const;
export type FlowFilter = keyof typeof FLOW_FILTERS | 'uhvdc' | 'ac_tie' | 'intra_section';
export const FLOW_TYPES = {
  uhvdc: '直流送电', ac_tie: '省间联络', intra_section: '省内断面', all: '全部',
};


export type PanoramaStationTuple = [
  id: string,
  name: string,
  typeCode: 0 | 1, // 风电、光伏
  lon: number,
  lat: number,
  capMw: number,
  province: string,
];

export type PanoramaCountyTuple = [
  adcode: string,
  county: string,
  province: string,
  lon: number,
  lat: number,
  dpvMw: number,
  warnCode: -1 | 0 | 1 | 2, // 未知、绿、黄、红
];

export type PanoramaHydroTuple = [
  stationId: string,
  name: string,
  basinId: string,
  nodeId: string,
  province: string,
  lon: number,
  lat: number,
  installedGw: number,
  regulation: string,
  headM: number,
];

export type PanoramaNuclearTuple = [
  baseId: string,
  name: string,
  nodeId: string,
  province: string,
  lon: number,
  lat: number,
  installedGw: number,
  units: number,
  reactorTech: string,
];

export type PanoramaAssetsPayload = {
  catalog_version?: string;
  counts: {
    stations: number;
    wind_stations: number;
    solar_stations: number;
    wind_gw: number;
    solar_gw: number;
    counties: number;
    dpv_gw: number;
    red_counties: number;
    unknown_counties?: number;
    yellow_counties: number;
    hydro_stations: number;
    hydro_gw: number;
    nuclear_bases: number;
    nuclear_units: number;
    nuclear_gw: number;
  };
  county_sources?: Record<string, [string, string]>;
  stations: PanoramaStationTuple[];
  counties: PanoramaCountyTuple[];
  hydro_stations: PanoramaHydroTuple[];
  nuclear_bases: PanoramaNuclearTuple[];
};

export type PanoramaWeatherPayload = {
  available: boolean;
  requested_model: string;
  model: string | null;
  fallback_reason?: string | null;
  reason?: string;
  field: PanoramaWeatherField;
  units?: string;
  level?: string;
  run_time?: string;
  valid_time?: string;
  available_times?: string[];
  lon0?: number;
  lat0?: number;
  dx?: number;
  dy?: number;
  width?: number;
  height?: number;
  u?: (number | null)[] | null;
  v?: (number | null)[] | null;
  scalar?: (number | null)[] | null;
};

export type SelectedEntity =
  | { kind: 'node'; node: DispatchNode }
  | { kind: 'corridor'; corridor: DispatchCorridor }
  | { kind: 'province'; code: string; name: string; area?: string }
  | { kind: 'basin'; basin: HydroBasinDemItem }
  | { kind: 'station'; station: PanoramaStationTuple }
  | { kind: 'county'; county: PanoramaCountyTuple }
  | { kind: 'hydro'; hydro: PanoramaHydroTuple }
  | { kind: 'nuclear'; nuclear: PanoramaNuclearTuple };

export const PROV_CODE_TO_SPOT_AREAS: Record<string, string[]> = {
  '130000': ['130000000001'],
  '140000': ['140000000000'],
  '150000': ['150000000000', '150000000001'],
  '210000': ['210000000000'],
  '220000': ['220000000000'],
  '230000': ['230000000000'],
  '310000': ['310000000000'],
  '320000': ['320000000000'],
  '330000': ['330000000000'],
  '340000': ['340000000000'],
  '350000': ['350000000000'],
  '360000': ['360000000000'],
  '370000': ['370000000000'],
  '410000': ['410000000000'],
  '420000': ['420000000000'],
  '430000': ['430000000000'],
  '440000': ['440000000000'],
  '450000': ['450000000000'],
  '460000': ['460000000000'],
  '500000': ['500000000000'],
  '510000': ['510000000000'],
  '520000': ['520000000000'],
  '530000': ['530000000000'],
  '610000': ['610000000000'],
  '620000': ['620000000000'],
  '630000': ['630000000000'],
  '640000': ['640000000000'],
  '650000': ['650000000000'],
};

export const PROV_CODE_TO_FULL_NAME: Record<string, string> = {
  '110000': '北京市',
  '120000': '天津市',
  '130000': '河北省',
  '140000': '山西省',
  '150000': '内蒙古自治区',
  '210000': '辽宁省',
  '220000': '吉林省',
  '230000': '黑龙江省',
  '310000': '上海市',
  '320000': '江苏省',
  '330000': '浙江省',
  '340000': '安徽省',
  '350000': '福建省',
  '360000': '江西省',
  '370000': '山东省',
  '410000': '河南省',
  '420000': '湖北省',
  '430000': '湖南省',
  '440000': '广东省',
  '450000': '广西壮族自治区',
  '460000': '海南省',
  '500000': '重庆市',
  '510000': '四川省',
  '520000': '贵州省',
  '530000': '云南省',
  '540000': '西藏自治区',
  '610000': '陕西省',
  '620000': '甘肃省',
  '630000': '青海省',
  '640000': '宁夏回族自治区',
  '650000': '新疆维吾尔自治区',
};

export function sampleWeatherGrid(
  grid: PanoramaWeatherPayload | null,
  lon: number,
  lat: number,
) {
  if (!grid?.available || !grid.width || !grid.height || grid.width < 2 || grid.height < 2) return null;
  const lon0 = grid.lon0 ?? 70;
  const lat0 = grid.lat0 ?? 14;
  const dx = grid.dx ?? 1;
  const dy = grid.dy ?? 1;
  const fx = (lon - lon0) / dx;
  const fy = (lat - lat0) / dy;
  if (!Number.isFinite(fx) || !Number.isFinite(fy) || fx < 0 || fy < 0 || fx > grid.width - 1 || fy > grid.height - 1) return null;
  const x0 = Math.min(grid.width - 2, Math.floor(fx));
  const y0 = Math.min(grid.height - 2, Math.floor(fy));
  const tx = fx - x0;
  const ty = fy - y0;
  const w = grid.width;
  const i00 = y0 * w + x0;
  const i10 = i00 + 1;
  const i01 = i00 + w;
  const i11 = i01 + 1;

  const interp = (arr: (number | null)[] | null | undefined): number | null => {
    if (!arr) return null;
    // 恰落在格点或边界时，零权重邻点缺失不影响读值。
    const mix = (a: number | null, b: number | null, t: number) => {
      if (t === 0) return a;
      if (t === 1) return b;
      return a == null || b == null ? null : a + (b - a) * t;
    };
    const value = mix(mix(arr[i00], arr[i10], tx), mix(arr[i01], arr[i11], tx), ty);
    return Number.isFinite(value) ? value : null;
  };

  if (grid.field !== 'wind') {
    const scalar = interp(grid.scalar);
    return scalar == null ? null : { u: null, v: null, scalar };
  }
  const u = interp(grid.u), v = interp(grid.v);
  return u == null || v == null ? null : { u, v, scalar: null };
}

/**
 * 计算给定时刻（ISO 时间）的太阳赤纬与太阳直射经度（用于精确渲染动态昼夜晨昏线）。
 */
export function computeSubsolarPoint(iso: string | null | undefined): { subsolarLat: number; subsolarLon: number } {
  const dt = iso ? new Date(iso) : new Date();
  const valid = Number.isNaN(dt.getTime()) ? new Date() : dt;
  const startOfYear = Date.UTC(valid.getUTCFullYear(), 0, 1);
  const dayOfYear = (valid.getTime() - startOfYear) / 86400000 + 1;
  const rad = Math.PI / 180;
  // 太阳赤纬角（度）
  const decl = -23.44 * Math.cos(rad * (360 / 365) * (dayOfYear + 10));
  const utcHours = valid.getUTCHours() + valid.getUTCMinutes() / 60;
  // 格林尼治 12:00 太阳直射 0° 经线，每小时西移 15°
  let subLon = (12 - utcHours) * 15;
  while (subLon > 180) subLon -= 360;
  while (subLon < -180) subLon += 360;
  return { subsolarLat: decl, subsolarLon: subLon };
}

/**
 * 太阳高度角（度）：< 0 为夜间，-6° ~ +3° 为晨昏蒙影带。
 */
export function solarElevationDeg(lon: number, lat: number, subsolarLon: number, subsolarLat: number): number {
  const rad = Math.PI / 180;
  const phi = lat * rad;
  const delta = subsolarLat * rad;
  const ha = (lon - subsolarLon) * rad;
  const sinAlt = Math.sin(phi) * Math.sin(delta) + Math.cos(phi) * Math.cos(delta) * Math.cos(ha);
  return Math.asin(Math.max(-1, Math.min(1, sinAlt))) / rad;
}

export const fmt = (n: number | null | undefined, digits = 1) =>
  n == null || !Number.isFinite(n) ? '—' : (Math.abs(n) < 0.5 * 10 ** -digits ? 0 : n).toFixed(digits);
export const signed = (n: number, digits = 1) => (n >= 0.5 * 10 ** -digits ? '+' : '') + fmt(n, digits);

export function formatCstClock(iso?: string | null) {
  const ms = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(ms)) return { dayKey: '', dateLabel: '—', timeLabel: '—', hourOfDay: -1 };
  const t = new Date(ms + 8 * 3600000).toISOString();
  return { dayKey: t.slice(0, 10), dateLabel: t.slice(5, 10).replace('-', '/'), timeLabel: t.slice(11, 16), hourOfDay: Number(t.slice(11, 13)) };
}

export function shortTime(iso?: string | null) {
  const t = formatCstClock(iso);
  return t.dayKey ? t.dateLabel + ' ' + t.timeLabel : '—';
}

/** 所有时序按实际有效时刻对齐。缺测保留空位，避免周前历史值移入预报窗口。 */
export function alignHourly<T extends { time: string }>(rows: T[], times: string[]) {
  const entries = new Map(rows.map(r => [Date.parse(r.time), r]));
  return times.map(t => entries.get(Date.parse(t)));
}

export function priceAt(p: ProvinceForecastItem | undefined, iso: string) {
  const t = formatCstClock(iso);
  if (!hasPriceHistory(p) || p.target_date !== t.dayKey) return undefined;
  return p.hourly.find(h => h.hour === t.hourOfDay && Number.isFinite(h.p50));
}

export function nodeSummary(nodes: DispatchNode[], i: number, provinceNet?: number[]) {
  const sum = (key: keyof DispatchNode['hourly']) => nodes.reduce((n, row) => n + row.hourly[key][i], 0);
  const available = sum('re_avail_gw');
  const output = sum('re_actual_gw');
  return {
    net: Math.round((provinceNet?.[i] ?? sum('net_export_gw')) * 100) / 100,
    load: sum('load_gw'), available, output, curtail: sum('re_curtail_gw'),
    wind: sum('wind_actual_gw'), solar: sum('solar_actual_gw'),
    util: available > 0 ? Math.min(100, output / available * 100) : null,
  };
}

export type NodeUtilSnapshot = {
  node: DispatchNode;
  util: number;
  curtail: number;
  available: number;
};

export function provinceRows(dispatch: GridDispatchPayload, i: number, prices: ProvinceForecastItem[]) {
  return Object.entries(PROV_CODE_TO_FULL_NAME).map(([code, name]) => {
    const nodes = dispatch.nodes.filter(n => n.province === name);
    const areas = PROV_CODE_TO_SPOT_AREAS[code] ?? [];
    const markets = prices.filter(p => areas.includes(p.area_code));
    const entity = { kind: 'province' as const, code, name };
    let worstNode: NodeUtilSnapshot | null = null;
    if (nodes.length > 1) {
      for (const node of nodes) {
        const available = node.hourly.re_avail_gw[i];
        if (!(available > 0)) continue;
        const output = node.hourly.re_actual_gw[i];
        const util = Math.min(100, output / available * 100);
        const curtail = node.hourly.re_curtail_gw[i];
        if (!worstNode || util < worstNode.util - 1e-6 || (Math.abs(util - worstNode.util) <= 1e-6 && curtail > worstNode.curtail)) {
          worstNode = { node, util, curtail, available };
        }
      }
    }
    return { code, name, short: PROVINCE_LABELS[code].short, entity, nodes, markets, worstNode, ...nodeSummary(nodes, i, dispatch.province_net_gw?.[name]) };
  }).filter(r => r.nodes.length);
}

export type ProvinceRow = ReturnType<typeof provinceRows>[number];

export function rankedFlows(dispatch: GridDispatchPayload, i: number) {
  const nodes = new Map(dispatch.nodes.map(n => [n.node_id, n]));
  return dispatch.corridors.map(c => {
    const at = corridorAt(c, i);
    const origin = nodes.get(at.sender)!;
    const destination = nodes.get(at.receiver)!;
    return { ...at, origin, destination, c, entity: { kind: 'corridor' as const, corridor: c } };
  }).filter(f => f.origin && f.destination && Number.isFinite(f.flow))
    .sort((a, b) => (b.loading ?? -1) - (a.loading ?? -1) || Math.abs(b.flow) - Math.abs(a.flow));
}
export type FlowRow = ReturnType<typeof rankedFlows>[number];

export function entityKey(e?: SelectedEntity | null): string {
  switch (e?.kind) {
    case 'province': return 'p' + e.code;
    case 'node': return 'n' + e.node.node_id;
    case 'corridor': return 'c' + e.corridor.corridor_id;
    case 'basin': return 'b' + e.basin.basin_id;
    case 'station': return 's' + e.station[0];
    case 'county': return 'd' + e.county[0];
    case 'hydro': return 'h' + e.hydro[0];
    case 'nuclear': return 'r' + e.nuclear[0];
    default: return '';
  }
}

export function entityName(e: SelectedEntity) {
  switch (e.kind) {
    case 'province': return e.name;
    case 'node': return e.node.name;
    case 'corridor': return e.corridor.name;
    case 'basin': return e.basin.name;
    case 'station': return e.station[1];
    case 'county': return e.county[1];
    case 'hydro': return e.hydro[1];
    case 'nuclear': return e.nuclear[1];
  }
}

export type AssetPoint = {
  lon: number; lat: number; mw: number; province: string; type: AssetFilter; entity: SelectedEntity;
};

/** 核实各类台账的记录数和标识。相同坐标可以对应多个独立项目。 */
export function validateAssets(data: PanoramaAssetsPayload) {
  for (const key of ['stations', 'counties', 'hydro_stations', 'nuclear_bases'] as const) {
    const rows = data[key];
    if (!Array.isArray(rows) || rows.length !== data.counts?.[key]) return '电源台账数量不符';
    const ids = new Set<string>();
    const i = key === 'hydro_stations' ? 5 : key === 'nuclear_bases' ? 4 : 3;
    for (const row of rows) {
      if (!Array.isArray(row) || !row[0] || typeof row[1] !== 'string' || ids.has(row[0])) return '电源台账标识缺失或重复';
      ids.add(row[0]);
      const [lon, lat, cap] = [row[i], row[i + 1], row[i + 2]];
      if (typeof lon !== 'number' || typeof lat !== 'number' || typeof cap !== 'number' ||
          ![lon, lat, cap].every(Number.isFinite) || Math.abs(lon) > 180 || Math.abs(lat) > 90 || cap < 0) return '电源台账位置或容量无效';
    }
  }
  if (data.stations.some(r => r[2] !== 0 && r[2] !== 1)) return '电源类型无效';
  return '';
}

export function assetPoints(assets: PanoramaAssetsPayload): AssetPoint[] {
  const points: AssetPoint[] = [];
  for (const s of assets.stations) points.push({
    lon: s[3], lat: s[4], mw: s[5], province: s[6], type: s[2] === 0 ? 'wind' : 'solar', entity: { kind: 'station', station: s },
  });
  for (const c of assets.counties) points.push({
    lon: c[3], lat: c[4], mw: c[5], province: c[2], type: 'county', entity: { kind: 'county', county: c },
  });
  for (const h of assets.hydro_stations) points.push({
    lon: h[5], lat: h[6], mw: h[7] * 1000, province: h[4], type: 'hydro', entity: { kind: 'hydro', hydro: h },
  });
  for (const n of assets.nuclear_bases) points.push({
    lon: n[4], lat: n[5], mw: n[6] * 1000, province: n[3], type: 'nuclear', entity: { kind: 'nuclear', nuclear: n },
  });
  return points.sort((a, b) => b.mw - a.mw);
}

export type SearchCandidate = { entity: SelectedEntity; badge: string; subtitle: string; asset?: AssetFilter };

export function queryPanoramaSearch(raw: string, grid: GridDispatchPayload, points: AssetPoint[], limit = 16) {
  const q = raw.trim().toLowerCase();
  if (!q) return [];
  const matches = (...values: string[]) => values.some(v => v?.toLowerCase().includes(q));
  const results: SearchCandidate[] = [];
  for (const [code, name] of Object.entries(PROV_CODE_TO_FULL_NAME)) {
    if (matches(name, PROVINCE_LABELS[code].short)) {
      results.push({ entity: { kind: 'province', code, name }, badge: '省区', subtitle: '电力流向' });
    }
  }
  for (const n of grid.nodes) {
    if (matches(n.name, n.node_id, n.region)) results.push({
      entity: { kind: 'node', node: n }, badge: '节点', subtitle: n.region + ' · ' + n.province,
    });
  }
  for (const c of grid.corridors) {
    if (matches(c.name, c.corridor_id, c.from_name, c.to_name)) results.push({
      entity: { kind: 'corridor', corridor: c }, badge: '通道', subtitle: FLOW_TYPES[c.kind],
    });
  }
  for (const b of grid.hydro_nuclear?.basins ?? []) {
    if (matches(b.name, b.region_label)) results.push({ entity: { kind: 'basin', basin: b }, badge: '流域', subtitle: b.region_label });
  }
  // 场站已按容量排序，优先名称精确命中，再保留相同搜索词下的大型项目。
  for (const a of points) {
    if (!matches(entityName(a.entity), entityKey(a.entity).slice(1))) continue;
    results.push({ entity: a.entity, badge: ASSET_TYPES[a.type], subtitle: a.province + ' · ' + fmt(a.mw) + ' MW', asset: a.type });
  }
  const score = (item: SearchCandidate) => {
    const name = entityName(item.entity).toLowerCase();
    return name === q || entityKey(item.entity).slice(1).toLowerCase() === q ? 0 : name.startsWith(q) ? 1 : 2;
  };
  return results.sort((a, b) => score(a) - score(b)).slice(0, limit);
}
