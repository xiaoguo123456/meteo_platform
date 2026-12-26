/**
 * 电力全景图（WebGL 2.5D 中国能源-气象指挥图）空间数据转换、气象采样、天文晨昏线与搜索索引工具。
 */

import type { DispatchCorridor, DispatchNode, GridDispatchPayload } from './GridDispatchPanel';
import type { HydroBasinDemItem } from './WatershedDemMap';
import type { ProvinceForecastItem } from './PriceForecastPanel';
import {
  PROVINCE_LABELS,
  SCS_TEN_DASHES,
  type ChinaShapeCollection,
} from './chinaMapGeo';

export type PanoramaModelId = 'ensemble' | 'ifs' | 'gfs' | 'aifs' | 'grapes';
export type PanoramaWeatherField = 'wind' | 'temperature' | 'cloud' | 'precipitation';
export type ProvinceMetricMode = 'price' | 'arbitrage' | 'util';
export type PanoramaPresetId = 'command' | 'assets' | 'congestion' | 'spot_hydro';

export type PanoramaStationTuple = [
  id: string,
  name: string,
  typeCode: 0 | 1, // 0=wind, 1=solar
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
  warnCode: 0 | 1 | 2, // 0=green, 1=yellow, 2=red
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
  counts: {
    stations: number;
    wind_stations: number;
    solar_stations: number;
    wind_gw: number;
    solar_gw: number;
    counties: number;
    dpv_gw: number;
    red_counties: number;
    yellow_counties: number;
    hydro_stations: number;
    hydro_gw: number;
    nuclear_bases: number;
    nuclear_units: number;
    nuclear_gw: number;
  };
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
  u?: (number | null)[];
  v?: (number | null)[];
  scalar?: (number | null)[] | null;
};

export type LayerVisibility = {
  weather: boolean;
  terminator: boolean;
  corridors: boolean;
  stations: boolean;
  dpv: boolean;
  nodes: boolean;
  provinces: boolean;
  hydroNuclear: boolean;
};

export type SelectedEntity =
  | { kind: 'node'; node: DispatchNode }
  | { kind: 'corridor'; corridor: DispatchCorridor }
  | { kind: 'province'; code: string; name: string; forecast: ProvinceForecastItem | null; nodes: DispatchNode[] }
  | { kind: 'basin'; basin: HydroBasinDemItem }
  | { kind: 'station'; station: PanoramaStationTuple }
  | { kind: 'county'; county: PanoramaCountyTuple }
  | { kind: 'hydro'; hydro: PanoramaHydroTuple }
  | { kind: 'nuclear'; nuclear: PanoramaNuclearTuple };

export type SearchCandidate = {
  key: string;
  kind: SelectedEntity['kind'];
  title: string;
  subtitle: string;
  lon: number;
  lat: number;
  zoom: number;
  badge: string;
  entity: SelectedEntity;
};

export const PRESET_CONFIGS: Record<
  PanoramaPresetId,
  {
    label: string;
    short: string;
    desc: string;
    layers: LayerVisibility;
    provinceMetric: ProvinceMetricMode;
    weatherField: PanoramaWeatherField;
    pitch: number;
  }
> = {
  command: {
    label: '全网调度大屏',
    short: '全网调度',
    desc: '风场流线 + 72 条跨区特高压潮流 + 38 节点 + 现货电价面',
    layers: {
      weather: true,
      terminator: true,
      corridors: true,
      stations: true,
      dpv: false,
      nodes: true,
      provinces: true,
      hydroNuclear: true,
    },
    provinceMetric: 'price',
    weatherField: 'wind',
    pitch: 24,
  },
  assets: {
    label: '2,018 GW 资产星图',
    short: '资产星图',
    desc: '13,361 座集中式风光星云 + 2,846 县分布式光伏 + 91 水电 & 16 核电',
    layers: {
      weather: false,
      terminator: false,
      corridors: true,
      stations: true,
      dpv: true,
      nodes: false,
      provinces: false,
      hydroNuclear: true,
    },
    provinceMetric: 'util',
    weatherField: 'wind',
    pitch: 0,
  },
  congestion: {
    label: '弃电与通道拥堵',
    short: '弃电拥堵',
    desc: '聚焦高负载特高压/省内断面脉冲、高弃电节点与风场输送',
    layers: {
      weather: true,
      terminator: false,
      corridors: true,
      stations: false,
      dpv: true,
      nodes: true,
      provinces: true,
      hydroNuclear: false,
    },
    provinceMetric: 'util',
    weatherField: 'wind',
    pitch: 32,
  },
  spot_hydro: {
    label: '明日现货与水情',
    short: '现货水情',
    desc: '29 省现货电价与储能套利 2.5D 地形 + 18 大 90m-DEM 流域水情',
    layers: {
      weather: true,
      terminator: true,
      corridors: true,
      stations: false,
      dpv: false,
      nodes: true,
      provinces: true,
      hydroNuclear: true,
    },
    provinceMetric: 'arbitrage',
    weatherField: 'precipitation',
    pitch: 40,
  },
};

// 6 位省级行政代码 -> 29 省现货 area_code 列表（支持河北/内蒙古等拆分区域）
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

const PROV_CODE_TO_FULL_NAME: Record<string, string> = {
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

export function formatCstClock(iso: string | null | undefined): {
  dateLabel: string;
  timeLabel: string;
  hourOfDay: number;
  isDaylight: boolean;
} {
  if (!iso) {
    return { dateLabel: '--/--', timeLabel: '--:--', hourOfDay: 12, isDaylight: true };
  }
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return { dateLabel: '--/--', timeLabel: '--:--', hourOfDay: 12, isDaylight: true };
  }
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(dt);
  const get = (t: string) => parts.find((p) => p.type === t)?.value || '00';
  const hourNum = Number(get('hour')) % 24;
  return {
    dateLabel: `${get('month')}-${get('day')}`,
    timeLabel: `${String(hourNum).padStart(2, '0')}:${get('minute')}`,
    hourOfDay: hourNum,
    isDaylight: hourNum >= 6 && hourNum < 19,
  };
}

function lerpHex(a: string, b: string, t: number): string {
  const c = Math.max(0, Math.min(1, t));
  const na = parseInt(a.slice(1), 16);
  const nb = parseInt(b.slice(1), 16);
  const r = Math.round(((na >> 16) & 255) + (((nb >> 16) & 255) - ((na >> 16) & 255)) * c);
  const g = Math.round(((na >> 8) & 255) + (((nb >> 8) & 255) - ((na >> 8) & 255)) * c);
  const bl = Math.round((na & 255) + ((nb & 255) - (na & 255)) * c);
  return `#${[r, g, bl].map((v) => v.toString(16).padStart(2, '0')).join('')}`;
}

export function priceToDarkColor(price: number | null): string {
  if (price == null || !Number.isFinite(price)) return '#0d1a2e';
  if (price <= 0) return '#06b6d4'; // 负电价 极冰青
  if (price < 150) return lerpHex('#0891b2', '#1d4ed8', price / 150); // 深谷 冰蓝->深海蓝
  if (price < 300) return lerpHex('#1e3a5f', '#2563eb', (price - 150) / 150);
  if (price < 420) return lerpHex('#2563eb', '#d97706', (price - 300) / 120);
  if (price < 580) return lerpHex('#d97706', '#ea580c', (price - 420) / 160);
  return lerpHex('#ea580c', '#dc2626', Math.min(1, (price - 580) / 250));
}

export function arbitrageToDarkColor(wan: number | null): string {
  if (wan == null || !Number.isFinite(wan)) return '#0d1a2e';
  if (wan <= 0.5) return '#0f2036';
  if (wan < 3.0) return lerpHex('#103956', '#059669', (wan - 0.5) / 2.5);
  if (wan < 6.0) return lerpHex('#059669', '#f59e0b', (wan - 3.0) / 3.0);
  return lerpHex('#f59e0b', '#f43f5e', Math.min(1, (wan - 6.0) / 6.0));
}

export function utilToDarkColor(utilPct: number | null): string {
  if (utilPct == null || !Number.isFinite(utilPct)) return '#0d1a2e';
  if (utilPct >= 99.0) return '#0c3547';
  if (utilPct >= 95.0) return lerpHex('#0e7490', '#0c3547', (utilPct - 95) / 4);
  if (utilPct >= 88.0) return lerpHex('#d97706', '#0e7490', (utilPct - 88) / 7);
  return lerpHex('#dc2626', '#d97706', Math.max(0, (utilPct - 70) / 18));
}

export function basinAnomalyColor(anom: number): string {
  if (anom <= -35) return '#dc2626';
  if (anom <= -15) return '#f97316';
  if (anom <= -5) return '#eab308';
  if (anom < 12) return '#38bdf8';
  if (anom < 35) return '#10b981';
  return '#22d3ee';
}

export function buildEnrichedProvincesGeoJson(
  shapes: ChinaShapeCollection | null,
  dispatch: GridDispatchPayload | null,
  priceByArea: Map<string, ProvinceForecastItem>,
  metric: ProvinceMetricMode,
  hourIdx: number,
  hourOfDay: number,
) {
  if (!shapes) {
    return { type: 'FeatureCollection' as const, features: [] };
  }
  const nodesByProv = new Map<string, DispatchNode[]>();
  for (const n of dispatch?.nodes || []) {
    const list = nodesByProv.get(n.province) || [];
    list.push(n);
    nodesByProv.set(n.province, list);
  }

  const features = shapes.features.map((f) => {
    const code = f.properties.code;
    const fullName = PROV_CODE_TO_FULL_NAME[code] || f.properties.name;
    const areaCodes = PROV_CODE_TO_SPOT_AREAS[code] || [];
    const matchedForecasts = areaCodes
      .map((ac) => priceByArea.get(ac))
      .filter((x): x is ProvinceForecastItem => Boolean(x));
    const primaryForecast = matchedForecasts[0] || null;
    const provNodes = nodesByProv.get(fullName) || [];

    // 当前小时电价 P50（按 24h 时段对应），以及储能日净收益 & 当前小时利用率
    let priceVal: number | null = null;
    if (primaryForecast) {
      const hr = primaryForecast.hourly.find((h) => h.hour === hourOfDay) || primaryForecast.hourly[hourOfDay % 24];
      priceVal = hr ? hr.p50 : primaryForecast.summary.p50_avg;
    }

    let arbWan: number | null = null;
    if (primaryForecast) {
      const plan =
        primaryForecast.storage_plan.recommended_mode === 'two_cycle'
          ? primaryForecast.storage_plan.two_cycle
          : primaryForecast.storage_plan.one_cycle;
      arbWan = plan.net_revenue_wan;
    }

    let utilVal: number | null = null;
    let curtGw = 0;
    if (provNodes.length > 0) {
      let avail = 0;
      let actual = 0;
      for (const n of provNodes) {
        const av = n.hourly?.re_avail_gw?.[hourIdx] ?? 0;
        const ac = n.hourly?.re_actual_gw?.[hourIdx] ?? 0;
        avail += av;
        actual += ac;
        curtGw += n.hourly?.re_curtail_gw?.[hourIdx] ?? 0;
      }
      utilVal = avail > 0.05 ? (actual / avail) * 100 : provNodes[0].re_util_pct;
    }

    let fillColor = '#0d1a2e';
    let extrudeM = 0;
    let metricText = '—';
    if (metric === 'price') {
      fillColor = priceToDarkColor(priceVal);
      extrudeM = priceVal != null ? Math.max(0, Math.min(240000, (priceVal + 40) * 320)) : 12000;
      metricText = priceVal != null ? `${priceVal.toFixed(0)} 元/MWh` : '暂未开市';
    } else if (metric === 'arbitrage') {
      fillColor = arbitrageToDarkColor(arbWan);
      extrudeM = arbWan != null ? Math.max(8000, Math.min(260000, arbWan * 28000)) : 8000;
      metricText = arbWan != null ? `${arbWan.toFixed(2)} 万元/日` : '—';
    } else {
      fillColor = utilToDarkColor(utilVal);
      const curtStress = utilVal != null ? Math.max(0, 100 - utilVal) : 0;
      extrudeM = Math.max(10000, Math.min(260000, curtStress * 12000 + curtGw * 18000));
      metricText = utilVal != null ? `${utilVal.toFixed(1)}%` : '—';
    }

    return {
      type: 'Feature' as const,
      properties: {
        code,
        name: PROVINCE_LABELS[code]?.short || f.properties.name,
        full_name: fullName,
        fill_color: fillColor,
        extrude_m: Math.round(extrudeM),
        metric_text: metricText,
        price_p50: priceVal,
        arb_wan: arbWan,
        util_pct: utilVal,
      },
      geometry: f.geometry,
    };
  });

  return { type: 'FeatureCollection' as const, features };
}

export function buildProvinceLabelsGeoJson() {
  return {
    type: 'FeatureCollection' as const,
    features: Object.entries(PROVINCE_LABELS).map(([code, meta]) => ({
      type: 'Feature' as const,
      properties: { code, label: meta.short, compact: meta.compact ? 1 : 0 },
      geometry: { type: 'Point' as const, coordinates: meta.coord },
    })),
  };
}

export function buildScsTenDashGeoJson() {
  return {
    type: 'FeatureCollection' as const,
    features: SCS_TEN_DASHES.map((line, i) => ({
      type: 'Feature' as const,
      properties: { idx: i },
      geometry: { type: 'LineString' as const, coordinates: line },
    })),
  };
}

export function buildGraticuleGeoJson() {
  const features: Array<{
    type: 'Feature';
    properties: Record<string, never>;
    geometry: { type: 'LineString'; coordinates: [number, number][] };
  }> = [];
  for (let lon = 70; lon <= 140; lon += 10) {
    const coords: [number, number][] = [];
    for (let lat = 10; lat <= 58; lat += 4) coords.push([lon, lat]);
    features.push({ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: coords } });
  }
  for (let lat = 15; lat <= 55; lat += 10) {
    const coords: [number, number][] = [];
    for (let lon = 68; lon <= 142; lon += 4) coords.push([lon, lat]);
    features.push({ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: coords } });
  }
  return { type: 'FeatureCollection' as const, features };
}

export function buildStationsGeoJson(assets: PanoramaAssetsPayload | null) {
  if (!assets) return { type: 'FeatureCollection' as const, features: [] };
  return {
    type: 'FeatureCollection' as const,
    features: assets.stations.map((s, idx) => ({
      type: 'Feature' as const,
      properties: {
        idx,
        id: s[0],
        name: s[1],
        type_code: s[2],
        cap_mw: s[5],
        weight: Math.min(1, Math.sqrt(Math.max(5, s[5])) / 22),
        province: s[6],
      },
      geometry: { type: 'Point' as const, coordinates: [s[3], s[4]] },
    })),
  };
}

export function buildCountiesGeoJson(assets: PanoramaAssetsPayload | null) {
  if (!assets) return { type: 'FeatureCollection' as const, features: [] };
  return {
    type: 'FeatureCollection' as const,
    features: assets.counties.map((c, idx) => ({
      type: 'Feature' as const,
      properties: {
        idx,
        adcode: c[0],
        county: c[1],
        province: c[2],
        dpv_mw: c[5],
        warn_code: c[6],
        weight: Math.min(1, Math.sqrt(Math.max(10, c[5])) / 28),
      },
      geometry: { type: 'Point' as const, coordinates: [c[3], c[4]] },
    })),
  };
}

export function buildHydroNuclearGeoJson(assets: PanoramaAssetsPayload | null) {
  const hydro = {
    type: 'FeatureCollection' as const,
    features: (assets?.hydro_stations || []).map((h, idx) => ({
      type: 'Feature' as const,
      properties: {
        idx,
        id: h[0],
        name: h[1],
        basin_id: h[2],
        installed_gw: h[7],
        regulation: h[8],
      },
      geometry: { type: 'Point' as const, coordinates: [h[5], h[6]] },
    })),
  };
  const nuclear = {
    type: 'FeatureCollection' as const,
    features: (assets?.nuclear_bases || []).map((n, idx) => ({
      type: 'Feature' as const,
      properties: {
        idx,
        id: n[0],
        name: n[1],
        installed_gw: n[6],
        units: n[7],
        tech: n[8],
      },
      geometry: { type: 'Point' as const, coordinates: [n[4], n[5]] },
    })),
  };
  return { hydro, nuclear };
}

export function buildBasinsGeoJson(basins: HydroBasinDemItem[]) {
  const features = basins
    .filter((b) => Array.isArray(b.outline) && b.outline.length >= 3)
    .map((b) => {
      const ring = [...b.outline!];
      const first = ring[0];
      const last = ring[ring.length - 1];
      if (first[0] !== last[0] || first[1] !== last[1]) {
        ring.push(first);
      }
      return {
        type: 'Feature' as const,
        properties: {
          basin_id: b.basin_id,
          name: b.name,
          anomaly_pct: b.anomaly_pct,
          status: b.status,
          fill_color: basinAnomalyColor(b.anomaly_pct),
          installed_gw: b.major_installed_gw,
        },
        geometry: {
          type: 'Polygon' as const,
          coordinates: [ring],
        },
      };
    });
  return { type: 'FeatureCollection' as const, features };
}

export function buildNodesGeoJson(nodes: DispatchNode[], hourIdx: number) {
  return {
    type: 'FeatureCollection' as const,
    features: nodes.map((n) => {
      const loadGw = n.hourly?.load_gw?.[hourIdx] ?? n.peak_load_gw;
      const curtGw = n.hourly?.re_curtail_gw?.[hourIdx] ?? 0;
      const reGw = n.hourly?.re_actual_gw?.[hourIdx] ?? 0;
      const util = n.hourly?.util_pct?.[hourIdx] ?? n.re_util_pct;
      const color =
        curtGw >= 1.5 || util < 88
          ? '#f43f5e'
          : curtGw >= 0.35 || util < 95
            ? '#f59e0b'
            : '#22d3ee';
      const radius = Math.max(5.5, Math.min(13.5, 4.5 + Math.sqrt(Math.max(1, loadGw + n.total_re_cap_gw * 0.35)) * 0.72));
      return {
        type: 'Feature' as const,
        properties: {
          node_id: n.node_id,
          name: n.name,
          region: n.region,
          load_gw: Number(loadGw.toFixed(1)),
          re_gw: Number(reGw.toFixed(1)),
          curt_gw: Number(curtGw.toFixed(2)),
          util_pct: Number(util.toFixed(1)),
          color,
          radius,
        },
        geometry: {
          type: 'Point' as const,
          coordinates: [n.load_lon, n.load_lat],
        },
      };
    }),
  };
}

/**
 * 双线性插值采样中国区 1.0° 气象网格。
 */
export function sampleWeatherGrid(
  grid: PanoramaWeatherPayload | null,
  lon: number,
  lat: number,
): { u: number; v: number; scalar: number | null } | null {
  if (!grid?.available || !grid.u || !grid.v || !grid.width || !grid.height) return null;
  const lon0 = grid.lon0 ?? 70;
  const lat0 = grid.lat0 ?? 14;
  const dx = grid.dx ?? 1;
  const dy = grid.dy ?? 1;
  const fx = (lon - lon0) / dx;
  const fy = (lat - lat0) / dy;
  if (fx < 0 || fy < 0 || fx >= grid.width - 1 || fy >= grid.height - 1) return null;
  const x0 = Math.floor(fx);
  const y0 = Math.floor(fy);
  const tx = fx - x0;
  const ty = fy - y0;
  const w = grid.width;
  const i00 = y0 * w + x0;
  const i10 = i00 + 1;
  const i01 = i00 + w;
  const i11 = i01 + 1;

  const interp = (arr: (number | null)[] | null | undefined): number | null => {
    if (!arr) return null;
    const v00 = arr[i00];
    const v10 = arr[i10];
    const v01 = arr[i01];
    const v11 = arr[i11];
    if (v00 == null || v10 == null || v01 == null || v11 == null) return null;
    const a = v00 + (v10 - v00) * tx;
    const b = v01 + (v11 - v01) * tx;
    return a + (b - a) * ty;
  };

  const u = interp(grid.u);
  const v = interp(grid.v);
  if (u == null || v == null) return null;
  const scalar = grid.scalar ? interp(grid.scalar) : null;
  return { u, v, scalar };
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

/**
 * 气象标量色带 RGBA（用于暗黑底图上的半透明叠加热层）。
 */
export function weatherScalarRgba(field: PanoramaWeatherField, val: number): [number, number, number, number] {
  if (field === 'temperature') {
    // -20°C 冰蓝 -> 0°C 靛青 -> 15°C 翠绿 -> 30°C 琥珀 -> 40°C 炽红
    const t = Math.max(0, Math.min(1, (val + 20) / 58));
    if (t < 0.34) return [30, 120, 235, 105];
    if (t < 0.58) return [20, 184, 166, 90];
    if (t < 0.78) return [245, 158, 11, 108];
    return [239, 68, 68, 130];
  }
  if (field === 'cloud') {
    const t = Math.max(0, Math.min(1, val / 100));
    if (t < 0.15) return [0, 0, 0, 0];
    return [186, 214, 245, Math.round(t * 115)];
  }
  if (field === 'precipitation') {
    if (val < 0.15) return [0, 0, 0, 0];
    if (val < 1.5) return [56, 189, 248, 95];
    if (val < 5.0) return [37, 99, 235, 135];
    if (val < 15.0) return [139, 92, 246, 165];
    return [244, 63, 94, 190];
  }
  return [0, 0, 0, 0];
}

/**
 * 检索跨全站资产（省份/节点/通道/流域/水电/核电/集中式场站）的快速匹配列表。
 */
export function queryPanoramaSearch(
  rawQuery: string,
  dispatch: GridDispatchPayload | null,
  assets: PanoramaAssetsPayload | null,
  priceByArea: Map<string, ProvinceForecastItem>,
  limit = 14,
): SearchCandidate[] {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return [];
  const results: SearchCandidate[] = [];
  const push = (item: SearchCandidate) => {
    if (results.length < limit) results.push(item);
  };

  // 1. 省份
  for (const [code, meta] of Object.entries(PROVINCE_LABELS)) {
    const fullName = PROV_CODE_TO_FULL_NAME[code] || meta.short;
    if (meta.short.toLowerCase().includes(q) || fullName.toLowerCase().includes(q)) {
      const areaCodes = PROV_CODE_TO_SPOT_AREAS[code] || [];
      const forecast = areaCodes.map((ac) => priceByArea.get(ac)).find(Boolean) || null;
      const nodes = (dispatch?.nodes || []).filter((n) => n.province === fullName);
      push({
        key: `prov-${code}`,
        kind: 'province',
        title: fullName,
        subtitle: forecast
          ? `明日 P50 均价 ${forecast.summary.p50_avg.toFixed(0)} 元/MWh · ${nodes.length} 节点`
          : `${nodes.length} 个调度节点`,
        lon: meta.coord[0],
        lat: meta.coord[1],
        zoom: 5.5,
        badge: '省份',
        entity: { kind: 'province', code, name: fullName, forecast, nodes },
      });
    }
  }

  // 2. 38 核心节点
  for (const n of dispatch?.nodes || []) {
    if (n.name.toLowerCase().includes(q) || n.node_id.toLowerCase().includes(q) || n.region.toLowerCase().includes(q)) {
      push({
        key: `node-${n.node_id}`,
        kind: 'node',
        title: n.name,
        subtitle: `${n.region} · 风光 ${n.total_re_cap_gw.toFixed(1)} GW · 利用率 ${n.re_util_pct.toFixed(1)}%`,
        lon: n.load_lon,
        lat: n.load_lat,
        zoom: 6.2,
        badge: '节点',
        entity: { kind: 'node', node: n },
      });
    }
  }

  // 3. 72 通道
  const nodeMap = new Map((dispatch?.nodes || []).map((n) => [n.node_id, n]));
  for (const c of dispatch?.corridors || []) {
    if (
      c.name.toLowerCase().includes(q) ||
      c.from_name.toLowerCase().includes(q) ||
      c.to_name.toLowerCase().includes(q)
    ) {
      const fn = nodeMap.get(c.from_node);
      const tn = nodeMap.get(c.to_node);
      if (!fn || !tn) continue;
      push({
        key: `cor-${c.corridor_id}`,
        kind: 'corridor',
        title: c.name,
        subtitle: `${c.from_name} → ${c.to_name} · 额定 ${c.cap_gw.toFixed(1)} GW · 峰值负载 ${c.peak_loading_pct.toFixed(0)}%`,
        lon: (fn.load_lon + tn.load_lon) / 2,
        lat: (fn.load_lat + tn.load_lat) / 2,
        zoom: 5.2,
        badge: c.kind === 'uhvdc' ? '特高压' : c.kind === 'intra_section' ? '省断面' : '省间交流',
        entity: { kind: 'corridor', corridor: c },
      });
    }
  }

  // 4. 18 大水电流域
  for (const b of dispatch?.hydro_nuclear?.basins || []) {
    if (b.name.toLowerCase().includes(q) || b.region_label.toLowerCase().includes(q)) {
      push({
        key: `basin-${b.basin_id}`,
        kind: 'basin',
        title: `${b.name}流域`,
        subtitle: `${b.status} · 来水偏离 ${b.anomaly_pct >= 0 ? '+' : ''}${b.anomaly_pct.toFixed(1)}% · ${b.major_installed_gw.toFixed(1)} GW`,
        lon: b.centroid_lon ?? b.gauge_lon,
        lat: b.centroid_lat ?? b.gauge_lat,
        zoom: 6.0,
        badge: '流域',
        entity: { kind: 'basin', basin: b },
      });
    }
  }

  // 5. 16 核电 & 91 大水电
  for (const nb of assets?.nuclear_bases || []) {
    if (nb[1].toLowerCase().includes(q) || nb[3].toLowerCase().includes(q)) {
      push({
        key: `nuc-${nb[0]}`,
        kind: 'nuclear',
        title: nb[1],
        subtitle: `${nb[3]} · ${nb[6].toFixed(2)} GW (${nb[7]} 台) · ${nb[8]}`,
        lon: nb[4],
        lat: nb[5],
        zoom: 7.4,
        badge: '核电',
        entity: { kind: 'nuclear', nuclear: nb },
      });
    }
  }
  for (const hs of assets?.hydro_stations || []) {
    if (hs[1].toLowerCase().includes(q)) {
      push({
        key: `hyd-${hs[0]}`,
        kind: 'hydro',
        title: hs[1],
        subtitle: `${hs[4]} · ${hs[7].toFixed(2)} GW · 水头 ${hs[9]}m`,
        lon: hs[5],
        lat: hs[6],
        zoom: 7.5,
        badge: '水电',
        entity: { kind: 'hydro', hydro: hs },
      });
    }
  }

  // 6. 13,361 集中式风光场站（按装机降序取前若干）
  if (results.length < limit && assets?.stations) {
    const matchedStations: PanoramaStationTuple[] = [];
    for (const s of assets.stations) {
      if (s[1].toLowerCase().includes(q) || s[6].toLowerCase().includes(q)) {
        matchedStations.push(s);
        if (matchedStations.length >= 24) break;
      }
    }
    matchedStations.sort((a, b) => b[5] - a[5]);
    for (const s of matchedStations) {
      push({
        key: `st-${s[0]}`,
        kind: 'station',
        title: s[1],
        subtitle: `${s[6]} · ${s[2] === 0 ? '风电' : '光伏'} · ${s[5].toFixed(0)} MW`,
        lon: s[3],
        lat: s[4],
        zoom: 8.5,
        badge: s[2] === 0 ? '风电' : '光伏',
        entity: { kind: 'station', station: s },
      });
    }
  }

  return results;
}
