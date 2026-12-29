import { useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { fetchJson } from './net';
import GridVerificationCard from './GridVerificationCard';
import WatershedDemMap, { type HydroBasinDemItem } from './WatershedDemMap';
import TradingBriefingModal from './TradingBriefingModal';
import { corridorAt, HIGH_LOADING_PCT } from './gridFlow';
import { gridDispatchClientCache } from './gridDispatchCache';
import './grid-dispatch.css';

export type DispatchSeriesPoint = {
  time: string;
  load_gw: number;
  net_load_gw: number;
  wind_avail_gw: number;
  wind_actual_gw: number;
  wind_curtail_gw: number;
  solar_avail_gw: number;
  solar_actual_gw: number;
  solar_curtail_gw: number;
  dpv_actual_gw: number;
  re_avail_gw: number;
  re_actual_gw: number;
  re_curtail_gw: number;
  conv_gw: number;
  storage_chg_gw: number;
  storage_dis_gw: number;
  util_pct: number;
  net_export_gw?: number;
  unserved_gw?: number;
  re_spread_gw?: number;
};

export type DispatchSummary = {
  wind_cap_gw: number;
  solar_cap_gw: number;
  total_re_cap_gw: number;
  load_gwh: number;
  peak_load_gw: number;
  wind_avail_gwh: number;
  wind_actual_gwh: number;
  wind_curtail_gwh: number;
  wind_util_pct: number;
  solar_avail_gwh: number;
  solar_actual_gwh: number;
  solar_curtail_gwh: number;
  solar_util_pct: number;
  re_avail_gwh: number;
  re_actual_gwh: number;
  re_curtail_gwh: number;
  re_util_pct: number;
  re_share_pct: number;
  curtail_hours: number;
  peak_curtail_gw: number;
  peak_curtail_time: string;
  peak_curtail_index: number;
  storage_charge_gwh: number;
  storage_discharge_gwh: number;
  net_export_gwh: number;
  min_net_load_gw: number;
  max_net_load_gw: number;
  max_net_load_ramp_gw: number;
  risk_level: 'high' | 'medium' | 'low';
};

export type DispatchRegion = DispatchSummary & {
  region: string;
  operator: string;
  role: string;
  node_ids: string[];
  node_count: number;
  provinces: string[];
  series: DispatchSeriesPoint[];
};

export type DispatchNode = DispatchSummary & {
  node_id: string;
  name: string;
  region: string;
  province: string;
  load_lat: number;
  load_lon: number;
  dpv_red_share_pct: number;
  hourly: {
    load_gw: number[];
    net_load_gw: number[];
    wind_avail_gw: number[];
    wind_actual_gw: number[];
    solar_avail_gw: number[];
    solar_actual_gw: number[];
    dpv_actual_gw: number[];
    re_avail_gw: number[];
    re_actual_gw: number[];
    re_curtail_gw: number[];
    conv_gw: number[];
    net_export_gw: number[];
    storage_chg_gw: number[];
    storage_dis_gw: number[];
    util_pct: number[];
  };
};

export type DispatchCorridor = {
  corridor_id: string;
  name: string;
  kind: 'uhvdc' | 'ac_tie' | 'intra_section';
  from_node: string;
  from_name: string;
  from_region: string;
  to_node: string;
  to_name: string;
  to_region: string;
  cap_gw: number;
  eff_cap_gw: number;
  eff_rev_cap_gw?: number;
  rev_cap_gw?: number;
  normal_cap_gw?: number;
  impact?: {
    hourly_shadow: number[];
    hourly_support?: number[];
    curtail_saved_mwh?: number;
    unserved_saved_mwh?: number;
    objective_gain?: number;
  };
  hourly_loading_pct?: (number | null)[];
  basis?: string;
  basis_note?: string;
  annual?: { year: number; published: string; url: string; mw: number; twh: number };
  history?: { year: number; kind: string; end: string; systems: string; url: string };
  pending?: boolean;
  source_ids?: string[];
  loss_pct?: number;
  operations?: {
    index: number;
    published_at: string;
    forward_gw: number | null;
    reverse_gw: number | null;
    forward_samples?: number;
    reverse_samples?: number;
    plan_gw: number | null;
  }[];
  net_gwh: number;
  peak_gw: number;
  avg_loading_pct: number | null;
  peak_loading_pct: number | null;
  peak_time: string | null;
  peak_index: number;
  congested_hours: number;
  hourly_gw: number[];
};

export type DispatchIntraBottleneck = {
  province: string;
  label: string;
  send_node_id: string;
  send_name: string;
  send_util_pct: number;
  send_curtail_gwh: number;
  recv_node_id: string;
  recv_name: string;
  recv_util_pct: number;
  recv_curtail_gwh: number;
  corridor_id: string;
  corridor_name: string;
  corridor_net_gwh: number;
  corridor_peak_loading_pct: number | null;
  corridor_congested_hours: number;
};

export type DispatchAlert = {
  id: string;
  kind: 'curtailment' | 'congestion';
  severity: 'high' | 'medium';
  region: string;
  node_id: string;
  node_name: string;
  corridor_id: string | null;
  time: string;
  time_index: number;
  curtail_gw?: number;
  curtail_gwh?: number;
  util_pct?: number;
  loading_pct?: number;
  congested_hours?: number;
  title: string;
  detail: string;
};

export type SpotDispatchHour = {
  hour: number;
  time: string;
  load_gw: number;
  net_load_gw: number;
  re_avail_gw: number;
  re_actual_gw: number;
  re_curtail_gw: number;
  net_export_gw: number;
  storage_net_gw: number;
  util_pct: number;
  price_stress?: number;
};

export type SpotDispatchSignal = {
  area_code: string;
  name: string;
  region: string;
  node_ids: string[];
  target_date: string;
  curtail_gwh: number;
  curtail_hours: number;
  peak_curtail_gw: number;
  re_util_pct: number;
  peak_stress_hour?: number | null;
  net_load_min_gw: number;
  net_load_max_gw: number;
  evening_net_load_ramp_gw: number;
  net_export_gwh: number;
  curtail_risk: 'high' | 'medium' | 'low';
  bottleneck_note: string;
  by_date: Record<string, SpotDispatchHour[]>;
};

export type HydroBasinSummary = HydroBasinDemItem;

export type NuclearBaseSummary = {
  base_id: string;
  name: string;
  node_id: string;
  province: string;
  installed_gw: number;
  units: number;
  reactor_tech: string;
  avail_pct: number;
};

export type HydroNuclearStatus = {
  hydrology_source: string;
  flow_times?: string[];
  runoff_source?: string;
  runoff_is_baseline?: boolean;
  watershed_dem_source?: string;
  watershed_meteo_source?: string | null;
  watershed_zone_count?: number;
  watershed_l6_count?: number;
  storm_alert_basin_count?: number;
  target_date: string;
  basin_count: number;
  major_hydro_station_count: number;
  major_hydro_installed_gw: number;
  national_hydro_gw: number;
  national_hydro_anomaly_pct: number;
  nuclear_base_count: number;
  nuclear_unit_count: number;
  national_nuclear_gw: number;
  nuclear_seasonal_avail_pct: number;
  basins: HydroBasinSummary[];
  nuclear_bases: NuclearBaseSummary[];
};

export type GridWeatherQuality = {
  nearest_points?: number;
  total_points?: number;
  wind_extrapolated_hours?: number;
  pressure_estimated_hours?: number;
};

type DispatchDiagnostics = {
  reserve_shortfall_gwh?: number;
  must_run_reduction_gwh?: number;
  uc_slack_gwh?: number;
  ramp_slack_gwh?: number;
  snsp_slack_gwh?: number;
};

export type GridDispatchPayload = {
  limit_version?: string;
  province_net_gw?: Record<string, number[]>;
  corridor_sources?: Record<string, { title: string; url: string; date: string }>;
  capacity_alignment?: {
    period: string;
    catalog_wind_gw: number;
    aligned_wind_gw: number;
    catalog_solar_cent_gw: number;
    aligned_solar_cent_gw: number;
    solar_dpv_gw: number;
    provinces_scaled_wind: number;
    provinces_scaled_solar: number;
  } | null;
  ensemble_meta?: {
    available_models: string[];
    model_count: number;
    weights: Record<string, number>;
    weight_source: string;
    evaluated_days: number;
    hourly_model_count?: number[];
    hourly_weights?: Record<string, number>[];
    source_times?: Record<string, string>;
    hydrology_model?: string;
  };
  weather_quality?: GridWeatherQuality & { by_model?: Record<string, GridWeatherQuality> };
  dispatch_diagnostics?: DispatchDiagnostics & { by_model?: Record<string, DispatchDiagnostics> };
  catalog_version?: string;
  generated_at: string;
  engine_version?: string;
  load_model?: string;
  hours: number;
  model: string;
  model_requested: string;
  station_count: number;
  county_count: number;
  grid_point_count: number;
  region_count: number;
  node_count: number;
  corridor_count: number;
  fetch_ms: number;
  solve_ms: number;
  times: string[];
  national: {
    summary: DispatchSummary;
    series: DispatchSeriesPoint[];
  };
  regions: DispatchRegion[];
  nodes: DispatchNode[];
  corridors: DispatchCorridor[];
  intra_bottlenecks: DispatchIntraBottleneck[];
  alerts: DispatchAlert[];
  spot_signals: Record<string, SpotDispatchSignal>;
  hydro_nuclear?: HydroNuclearStatus;
};

type ModelId = 'ensemble' | 'ifs' | 'gfs' | 'aifs' | 'grapes';
type CorridorFilter = 'all' | 'congested' | 'uhvdc' | 'ac_tie' | 'intra_section';

const MODELS: readonly [ModelId, string][] = [
  ['ensemble', '多模式融合'],
  ['ifs', 'ECMWF IFS'],
  ['gfs', 'NOAA GFS'],
  ['aifs', 'ECMWF AIFS'],
  ['grapes', 'CMA GRAPES'],
];

const HORIZONS: readonly number[] = [24, 48, 72];

const KIND_LABELS: Record<DispatchCorridor['kind'], string> = {
  uhvdc: '直流送电',
  ac_tie: '省间联络',
  intra_section: '省内断面',
};

const RISK_LABEL: Record<'high' | 'medium' | 'low', string> = {
  high: '高弃电风险',
  medium: '局部预警',
  low: '消纳顺畅',
};

const BASIN_TO_NODE: Record<string, string> = {
  jinsha_lower: 'sc',
  jinsha_upper: 'yn',
  yalong: 'sc',
  dadu: 'sc',
  min_jialing: 'sc',
  yangtze_tg: 'hb_c',
  qing_han: 'hb_c',
  lancang: 'yn',
  nujiang: 'yn',
  wujiang: 'gz',
  hongshui: 'gx',
  yellow_upper: 'qh',
  yuan_xiang: 'hn_c',
  minjiang_fj: 'fj',
  ganjiang_jx: 'jx',
  pearl_gd: 'gd_wing',
  yarlung_xz: 'xz',
  songhua_yalu: 'jl',
};

// 跨组件轻量客户端缓存，切 Tab 零闪烁
export { gridDispatchClientCache };

const fmtTime = (iso: string | undefined) =>
  iso
    ? new Intl.DateTimeFormat('zh-CN', {
        month: 'numeric',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
        timeZone: 'Asia/Shanghai',
      }).format(new Date(iso))
    : '—';

const fmtShortDayHour = (iso: string | undefined) => {
  if (!iso) return '—';
  const d = new Date(iso);
  const md = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', timeZone: 'Asia/Shanghai' }).format(d);
  const hr = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }).format(d);
  return `${md} ${hr}:00`;
};

const fmtGw = (v: number | undefined, d = 2) => (v == null || Number.isNaN(v) ? '—' : v.toFixed(d));
const fmtSignedGw = (v: number | undefined, d = 2) =>
  v == null || Number.isNaN(v) ? '—' : `${v > 0.005 ? '+' : ''}${v.toFixed(d)}`;
const fmtGwh = (v: number | undefined) =>
  v == null || Number.isNaN(v) ? '—' : Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(2)} TWh` : `${v.toFixed(1)} GWh`;

function niceStepMax(val: number): number {
  const safe = Math.max(val, 1);
  const mag = 10 ** Math.floor(Math.log10(safe));
  const norm = safe / mag;
  const pick = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((s) => s >= norm) ?? 10;
  return pick * mag;
}

function lineSvgPath(xs: number[], ys: number[]): string {
  if (!xs.length) return '';
  return xs.map((x, i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(2)},${ys[i].toFixed(2)}`).join(' ');
}

function bandSvgPath(xs: number[], lowYs: number[], highYs: number[]): string {
  if (!xs.length) return '';
  const fwd = xs.map((x, i) => `${i === 0 ? 'M' : 'L'}${x.toFixed(2)},${highYs[i].toFixed(2)}`).join(' ');
  const bwd = [...xs]
    .map((x, i) => `L${x.toFixed(2)},${lowYs[i].toFixed(2)}`)
    .reverse()
    .join(' ');
  return `${fwd} ${bwd} Z`;
}

function nodeToSeries(node: DispatchNode, times: string[]): DispatchSeriesPoint[] {
  const h = node.hourly;
  return times.map((t, i) => ({
    time: t,
    load_gw: h.load_gw[i] ?? 0,
    net_load_gw: h.net_load_gw[i] ?? 0,
    wind_avail_gw: h.wind_avail_gw[i] ?? 0,
    wind_actual_gw: h.wind_actual_gw[i] ?? 0,
    wind_curtail_gw: Math.max(0, (h.wind_avail_gw[i] ?? 0) - (h.wind_actual_gw[i] ?? 0)),
    solar_avail_gw: h.solar_avail_gw[i] ?? 0,
    solar_actual_gw: h.solar_actual_gw[i] ?? 0,
    solar_curtail_gw: Math.max(0, (h.solar_avail_gw[i] ?? 0) - (h.solar_actual_gw[i] ?? 0)),
    dpv_actual_gw: h.dpv_actual_gw[i] ?? 0,
    re_avail_gw: h.re_avail_gw[i] ?? 0,
    re_actual_gw: h.re_actual_gw[i] ?? 0,
    re_curtail_gw: h.re_curtail_gw[i] ?? 0,
    conv_gw: h.conv_gw[i] ?? 0,
    storage_chg_gw: h.storage_chg_gw[i] ?? 0,
    storage_dis_gw: h.storage_dis_gw[i] ?? 0,
    util_pct: h.util_pct[i] ?? 100,
    net_export_gw: h.net_export_gw[i] ?? 0,
  }));
}

export default function GridDispatchPanel({
  initialData,
}: {
  initialData?: GridDispatchPayload | null;
}) {
  const [hours, setHours] = useState<number>(72);
  const [model, setModel] = useState<ModelId>('ifs');
  const cacheKey = `${hours}:${model}`;

  const [data, setData] = useState<GridDispatchPayload | null>(
    () => initialData ?? gridDispatchClientCache.get(cacheKey) ?? null,
  );
  const [loading, setLoading] = useState<boolean>(() => !(initialData ?? gridDispatchClientCache.get(cacheKey)));
  const [error, setError] = useState<string>('');
  const [refreshTick, setRefreshTick] = useState<number>(0);

  // 区域 / 节点选择：selectedRegion='' 表示全国；selectedNodeId!=null 表示精确下钻某节点
  const [selectedRegion, setSelectedRegion] = useState<string>('');
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [lockedHour, setLockedHour] = useState<number>(0);
  const [hoverHour, setHoverHour] = useState<number | null>(null);
  const [corridorFilter, setCorridorFilter] = useState<CorridorFilter>('all');
  const [nodeSearch, setNodeSearch] = useState<string>('');
  const [alertsExpanded, setAlertsExpanded] = useState<boolean>(false);
  const [basinsExpanded, setBasinsExpanded] = useState<boolean>(false);
  const [selectedBasinId, setSelectedBasinId] = useState<string>('jinsha_lower');
  const [briefingOpen, setBriefingOpen] = useState<boolean>(false);
  const chartCardRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const cached = gridDispatchClientCache.get(cacheKey);
    if (cached && refreshTick === 0 && Date.now() - Date.parse(cached.generated_at) < 15 * 60_000) {
      setData(cached);
      setLoading(false);
      setError('');
      return;
    }
    if (initialData && Date.now() - Date.parse(initialData.generated_at) < 15 * 60_000 && initialData.hours === hours && initialData.model === model && refreshTick === 0) {
      gridDispatchClientCache.set(cacheKey, initialData);
      setData(initialData);
      setLoading(false);
      setError('');
      return;
    }
    const abort = new AbortController();
    setData(null);
    setLoading(true);
    setError('');
    fetchJson<GridDispatchPayload>(`/api/grid/dispatch?hours=${hours}&model=${model}`, {
      signal: abort.signal,
      timeout: 60000,
    })
      .then((res) => {
        if (abort.signal.aborted) return;
        gridDispatchClientCache.set(cacheKey, res);
        setData(res);
        setLockedHour((prev) => Math.min(prev, Math.max(0, res.times.length - 1)));
      })
      .catch((err) => {
        if (!abort.signal.aborted) {
          setError(err instanceof Error ? err.message : '全国动态消纳调度加载失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [hours, model, cacheKey, refreshTick, initialData]);

  // 解析当前聚焦对象（节点 > 区域 > 全国）
  const activeTarget = useMemo(() => {
    if (!data) return null;
    if (selectedNodeId) {
      const node = data.nodes.find((n) => n.node_id === selectedNodeId);
      if (node) {
        return {
          kind: 'node' as const,
          title: node.name,
          subtitle: `${node.region}电网 · ${node.province} · 红区分布式占比 ${node.dpv_red_share_pct.toFixed(0)}%`,
          summary: node as DispatchSummary,
          series: nodeToSeries(node, data.times),
          region: node.region,
          nodeId: node.node_id,
        };
      }
    }
    if (selectedRegion) {
      const reg = data.regions.find((r) => r.region === selectedRegion);
      if (reg) {
        return {
          kind: 'region' as const,
          title: `${reg.region}同步电网`,
          subtitle: `${reg.operator} · ${reg.role} · 含 ${reg.node_count} 个调度节点`,
          summary: reg as DispatchSummary,
          series: reg.series,
          region: reg.region,
          nodeId: null,
        };
      }
    }
    return {
      kind: 'national' as const,
      title: '全国 8 大同步电网联合出清',
      subtitle: `${data.station_count.toLocaleString('zh-CN')} 座集中式场站 + ${data.county_count.toLocaleString('zh-CN')} 县分布式 · ${data.node_count} 节点 / ${data.corridor_count} 输电通道`,
      summary: data.national.summary,
      series: data.national.series,
      region: '',
      nodeId: null,
    };
  }, [data, selectedRegion, selectedNodeId]);

  const series = activeTarget?.series ?? [];
  const totalHours = series.length;
  const activeHourIdx = Math.min(
    hoverHour != null ? hoverHour : lockedHour,
    Math.max(0, totalHours - 1),
  );
  const currentPt = series[activeHourIdx];

  // 计算主图与副图 SVG 几何
  const chartGeom = useMemo(() => {
    if (!series.length) return null;
    const n = series.length;
    const xs = series.map((_, i) => (n <= 1 ? 0 : (i / (n - 1)) * 100));

    // 主图堆叠层：常规 -> +实际风电 -> +实际光伏 -> +储能放电 -> +动态弃电（位于实际风光上方以便直观看弃电缺口）
    const convTop = series.map((p) => p.conv_gw);
    const windTop = series.map((p, i) => convTop[i] + p.wind_actual_gw);
    const solarTop = series.map((p, i) => windTop[i] + p.solar_actual_gw);
    const disTop = series.map((p, i) => solarTop[i] + p.storage_dis_gw);
    const curtTop = series.map((p, i) => disTop[i] + p.re_curtail_gw);

    const rawMax = Math.max(
      ...series.map((p) => Math.max(p.load_gw, p.net_load_gw)),
      ...curtTop,
      1,
    );
    const rawMin = Math.min(0, ...series.map((p) => p.net_load_gw));
    const yMax = niceStepMax(rawMax * 1.06);
    const yMin = rawMin < -0.5 ? -niceStepMax(Math.abs(rawMin) * 1.15) : 0;
    const span = Math.max(yMax - yMin, 1);

    const toY = (v: number) => 94 - ((v - yMin) / span) * 84;
    const baseY = toY(0);

    const dayMarkers: { x: number; label: string }[] = [];
    for (let i = 0; i < n; i++) {
      const t = series[i].time;
      if (i > 0 && t.slice(11, 13) === '00') {
        dayMarkers.push({
          x: xs[i],
          label: new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', timeZone: 'Asia/Shanghai' }).format(
            new Date(t),
          ),
        });
      }
    }

    // 副图：储能净充放（正=放电、负=充电）与消纳利用率 (0-100%)
    const stoNet = series.map((p) => p.storage_dis_gw - p.storage_chg_gw);
    const stoAbsMax = niceStepMax(Math.max(...stoNet.map((v) => Math.abs(v)), 0.5));

    return {
      xs,
      yMax,
      yMin,
      baseY,
      toY,
      convArea: bandSvgPath(xs, xs.map(() => baseY), convTop.map(toY)),
      windArea: bandSvgPath(xs, convTop.map(toY), windTop.map(toY)),
      solarArea: bandSvgPath(xs, windTop.map(toY), solarTop.map(toY)),
      disArea: bandSvgPath(xs, solarTop.map(toY), disTop.map(toY)),
      curtArea: bandSvgPath(xs, disTop.map(toY), curtTop.map(toY)),
      loadLine: lineSvgPath(xs, series.map((p) => toY(p.load_gw))),
      netLoadLine: lineSvgPath(xs, series.map((p) => toY(p.net_load_gw))),
      utilLine: lineSvgPath(xs, series.map((p) => 90 - (Math.max(0, Math.min(100, p.util_pct)) / 100) * 78)),
      utilArea: bandSvgPath(
        xs,
        xs.map(() => 90),
        series.map((p) => 90 - (Math.max(0, Math.min(100, p.util_pct)) / 100) * 78),
      ),
      stoNet,
      stoAbsMax,
      dayMarkers,
    };
  }, [series]);

  // 节点筛选列表
  const filteredNodes = useMemo(() => {
    if (!data) return [];
    const q = nodeSearch.trim().toLowerCase();
    return data.nodes
      .filter((n) => {
        if (selectedRegion && n.region !== selectedRegion) return false;
        if (q && !`${n.name}${n.province}${n.region}${n.node_id}`.toLowerCase().includes(q)) return false;
        return true;
      })
      .sort((a, b) => b.re_curtail_gwh - a.re_curtail_gwh || a.re_util_pct - b.re_util_pct);
  }, [data, selectedRegion, nodeSearch]);

  // 走廊筛选列表（动态显示当前时刻潮流与负载率）
  const filteredCorridors = useMemo(() => {
    if (!data) return [];
    const scopeNodeIds = selectedNodeId
      ? new Set([selectedNodeId])
      : selectedRegion
      ? new Set(data.regions.find((r) => r.region === selectedRegion)?.node_ids ?? [])
      : null;

    return data.corridors
      .map((c) => {
        const at = corridorAt(c, activeHourIdx);
        return { ...c, at, nowGw: at.flow, nowLoadPct: at.loading ?? -1 };
      })
      .filter((c) => {
        if (scopeNodeIds && !scopeNodeIds.has(c.from_node) && !scopeNodeIds.has(c.to_node)) {
          return false;
        }
        if (corridorFilter === 'congested') return (c.peak_loading_pct ?? -1) >= HIGH_LOADING_PCT || c.at.high;
        if (corridorFilter !== 'all') return c.kind === corridorFilter;
        return true;
      })
      .sort((a, b) => b.nowLoadPct - a.nowLoadPct || (b.peak_loading_pct ?? -1) - (a.peak_loading_pct ?? -1));
  }, [data, selectedNodeId, selectedRegion, corridorFilter, activeHourIdx]);

  const handlePlotPointer = (e: ReactPointerEvent<HTMLDivElement>, lock = false) => {
    if (totalHours <= 1) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const idx = Math.round(ratio * (totalHours - 1));
    if (lock) {
      setLockedHour(idx);
      setHoverHour(null);
    } else {
      setHoverHour(idx);
    }
  };

  const handleJumpToAlert = (alert: DispatchAlert) => {
    setSelectedRegion(alert.region);
    setSelectedNodeId(alert.node_id);
    setLockedHour(alert.time_index);
    setHoverHour(null);
    window.setTimeout(() => chartCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 30);
  };

  const handleJumpToPeakCurtail = () => {
    if (!activeTarget) return;
    setLockedHour(activeTarget.summary.peak_curtail_index);
    setHoverHour(null);
  };

  const selectRegionPill = (reg: string) => {
    setSelectedRegion(reg);
    setSelectedNodeId(null);
  };

  const selectNodeDrill = (nodeId: string, region: string) => {
    setSelectedRegion(region);
    setSelectedNodeId(nodeId);
    window.setTimeout(() => chartCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 30);
  };

  if (loading && !data) {
    return (
      <div className="gd-loading-card">
        <div className="gd-loading-spinner" aria-hidden="true" />
        <div>
          <strong>正在加载 {hours} 小时调度推演…</strong>
          <p>聚合集中式风光与县域分布式光伏，通过 HiGHS 稀疏线性规划推演动态弃风弃光与跨区潮流</p>
        </div>
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="gd-error-card">
        <span>{error}</span>
        <button type="button" onClick={() => setRefreshTick((t) => t + 1)}>
          重新求解
        </button>
      </div>
    );
  }

  if (!data || !activeTarget) return null;

  const sum = activeTarget.summary;
  const visibleAlerts = alertsExpanded ? data.alerts : data.alerts.slice(0, 6);
  const guideX = totalHours <= 1 ? 0 : (activeHourIdx / (totalHours - 1)) * 100;

  return (
    <div className="gd-root" style={{ opacity: loading ? 0.72 : 1, transition: 'opacity .16s ease' }}>
      {/* 顶部控制条 + 8 大真实同步电网区切换 */}
      <section className="outlook-card gd-control-card">
        <div className="gd-control-top">
          <div>
            <span className="outlook-card-kicker">{data.model.toUpperCase()} · {fmtTime(data.generated_at)} 生成</span>
            <h2 className="gd-title">{activeTarget.title}</h2>
            <p className="gd-subtitle">{activeTarget.subtitle}</p>
          </div>
          <div className="gd-control-actions">
            <div className="gd-seg-group" role="group" aria-label="预报时长">
              {HORIZONS.map((h) => (
                <button
                  key={h}
                  type="button"
                  className={hours === h ? 'active' : ''}
                  onClick={() => setHours(h)}
                >
                  {h}h
                </button>
              ))}
            </div>
            <div className="gd-seg-group" role="group" aria-label="数值天气模式">
              {MODELS.map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  title={label}
                  className={model === id ? 'active' : ''}
                  onClick={() => setModel(id)}
                >
                  {id === 'ensemble' ? '融合' : id.toUpperCase()}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="gd-refresh-btn"
              onClick={() => setBriefingOpen(true)}
              title="查看今日 08:00 盘前交易晨报"
            >
              08:00 晨报
            </button>
            <button
              type="button"
              className="gd-refresh-btn"
              onClick={() => setRefreshTick((t) => t + 1)}
              title={`生成于 ${fmtTime(data.generated_at)} · 拉取 ${data.fetch_ms}ms · LP 求解 ${data.solve_ms}ms`}
            >
              刷新
            </button>
          </div>
        </div>

        {/* 8 大真实同步电网区切换条 */}
        <div className="gd-region-pills" role="tablist" aria-label="8 大真实同步电网区域">
          <button
            type="button"
            role="tab"
            aria-selected={!selectedRegion && !selectedNodeId}
            className={`gd-region-pill ${!selectedRegion && !selectedNodeId ? 'active' : ''}`}
            onClick={() => selectRegionPill('')}
          >
            <span className={`gd-dot risk-${data.national.summary.risk_level}`} />
            <strong>全国总览</strong>
            <em>{data.national.summary.re_util_pct.toFixed(1)}%</em>
          </button>
          {data.regions.map((r) => {
            const isActive = selectedRegion === r.region && !selectedNodeId;
            return (
              <button
                key={r.region}
                type="button"
                role="tab"
                aria-selected={isActive}
                className={`gd-region-pill ${isActive ? 'active' : ''}`}
                title={`${r.operator} · ${r.role} · 72h 弃电 ${r.re_curtail_gwh.toFixed(1)} GWh`}
                onClick={() => selectRegionPill(r.region)}
              >
                <span className={`gd-dot risk-${r.risk_level}`} />
                <strong>{r.region}</strong>
                <em>{r.re_util_pct.toFixed(1)}%</em>
              </button>
            );
          })}
          {selectedNodeId && activeTarget.kind === 'node' && (
            <span className="gd-node-crumb">
              节点下钻：<b>{activeTarget.title}</b>
              <button
                type="button"
                onClick={() => setSelectedNodeId(null)}
                aria-label="退出节点下钻"
              >
                ×
              </button>
            </span>
          )}
        </div>
      </section>

      {/* 6 项核心动态调度 KPI（同步选定时刻 + 窗口总账） */}
      <section className="gd-kpi-grid" aria-label="动态消纳核心指标">
        <div className="gd-kpi">
          <span className="gd-kpi-label">选定时段预测负荷</span>
          <strong className="gd-kpi-val">
            {fmtGw(currentPt?.load_gw)} <small>GW</small>
          </strong>
          <em className="gd-kpi-sub">
            窗口峰荷 {fmtGw(sum.peak_load_gw, 1)} GW · 累计 {fmtGwh(sum.load_gwh)}
          </em>
        </div>

        <div className="gd-kpi accent">
          <span className="gd-kpi-label">风光实际消纳</span>
          <strong className="gd-kpi-val">
            {fmtGw(currentPt?.re_actual_gw)} <small>GW</small>
          </strong>
          <em className="gd-kpi-sub">
            窗口利用率 <b>{sum.re_util_pct.toFixed(1)}%</b>（风 {sum.wind_util_pct.toFixed(1)}% / 光 {sum.solar_util_pct.toFixed(1)}%）
          </em>
        </div>

        <div className={`gd-kpi risk-card-${sum.risk_level}`}>
          <div className="gd-kpi-head-row">
            <span className="gd-kpi-label">动态弃风弃光</span>
            <span className={`gd-risk-tag risk-${sum.risk_level}`}>{RISK_LABEL[sum.risk_level]}</span>
          </div>
          <strong className="gd-kpi-val">
            {fmtGw(currentPt?.re_curtail_gw)} <small>GW</small>
          </strong>
          <em className="gd-kpi-sub">
            累计 {fmtGwh(sum.re_curtail_gwh)} · 峰值 {fmtGw(sum.peak_curtail_gw)} GW
            {sum.peak_curtail_gw >= 0.05 && (
              <button type="button" className="gd-inline-jump" onClick={handleJumpToPeakCurtail}>
                定位峰值 ▸
              </button>
            )}
          </em>
        </div>

        <div className="gd-kpi">
          <span className="gd-kpi-label">系统净负荷（煤水核需承接）</span>
          <strong className="gd-kpi-val">
            {fmtGw(currentPt?.net_load_gw)} <small>GW</small>
          </strong>
          <em className="gd-kpi-sub">
            谷值 {fmtGw(sum.min_net_load_gw, 1)} GW · 最大小时爬坡 +{fmtGw(sum.max_net_load_ramp_gw, 1)} GW
          </em>
        </div>

        <div className="gd-kpi">
          <span className="gd-kpi-label">跨区 / 断面净外送</span>
          <strong className={`gd-kpi-val ${(currentPt?.net_export_gw ?? 0) >= 0 ? 'pos' : 'neg'}`}>
            {activeTarget.kind === 'national' ? '全国平衡' : fmtSignedGw(currentPt?.net_export_gw)}{' '}
            {activeTarget.kind !== 'national' && <small>GW</small>}
          </strong>
          <em className="gd-kpi-sub">
            {activeTarget.kind === 'national'
              ? `${data.corridor_count} 条跨区/省间/省内走廊联调 · 新能源占比 ${sum.re_share_pct.toFixed(1)}%`
              : `${sum.net_export_gwh >= 0 ? '净送出' : '净受入'} ${fmtGwh(Math.abs(sum.net_export_gwh))}`}
          </em>
        </div>

        <div className="gd-kpi">
          <span className="gd-kpi-label">储能充放推演（抽蓄+电化学）</span>
          <strong className="gd-kpi-val">
            {currentPt
              ? currentPt.storage_chg_gw > currentPt.storage_dis_gw + 0.05
                ? `充 ${fmtGw(currentPt.storage_chg_gw)}`
                : currentPt.storage_dis_gw > 0.05
                ? `放 ${fmtGw(currentPt.storage_dis_gw)}`
                : '0.00'
              : '—'}{' '}
            <small>GW</small>
          </strong>
          <em className="gd-kpi-sub">
            窗口充 {fmtGwh(sum.storage_charge_gwh)} / 放 {fmtGwh(sum.storage_discharge_gwh)}
          </em>
        </div>
      </section>

      {/* 主双轨联动调度图：供需堆叠 + 动态弃电带 + 净负荷曲线 / 利用率 & 储能充放 */}
      <section className="outlook-card gd-chart-card" ref={chartCardRef}>
        <div className="gd-chart-head">
          <div>
            <span className="outlook-card-kicker">HOURLY POWER BALANCE · {data.hours}H 逐小时电源结构与动态弃电推演</span>
            <h3>
              {activeTarget.title} · 供需平衡与弃电缺口
            </h3>
          </div>
          <div className="gd-legend" aria-label="图例">
            <span><i style={{ background: '#cbd5e1' }} />常规电源</span>
            <span><i style={{ background: '#0ea5e9' }} />实际风电</span>
            <span><i style={{ background: '#f59e0b' }} />实际光伏</span>
            <span><i style={{ background: '#10b981' }} />储能放电</span>
            <span><i className="swatch-curt" />动态弃风弃光</span>
            <span><i className="swatch-line" style={{ background: '#1d2129' }} />预测总负荷</span>
            <span><i className="swatch-dash" />净负荷</span>
          </div>
        </div>

        {/* 悬停/锁定实时读数条 */}
        {currentPt && (
          <div className="gd-readout-bar">
            <span className="gd-readout-time">
              {hoverHour != null ? '预览' : '已锁定'} · <strong>{fmtShortDayHour(currentPt.time)}</strong>
            </span>
            <span>总负荷 <b>{fmtGw(currentPt.load_gw)} GW</b></span>
            <span>风电 <b className="c-wind">{fmtGw(currentPt.wind_actual_gw)}</b><small>/{fmtGw(currentPt.wind_avail_gw)}</small></span>
            <span>光伏 <b className="c-solar">{fmtGw(currentPt.solar_actual_gw)}</b><small>/{fmtGw(currentPt.solar_avail_gw)}</small></span>
            <span>弃电 <b className={currentPt.re_curtail_gw >= 0.1 ? 'c-danger' : ''}>{fmtGw(currentPt.re_curtail_gw)} GW</b></span>
            <span>利用率 <b>{currentPt.util_pct.toFixed(1)}%</b></span>
            <span>净负荷 <b className="c-net">{fmtGw(currentPt.net_load_gw)} GW</b></span>
            {activeTarget.kind !== 'national' && (
              <span>净外送 <b>{fmtSignedGw(currentPt.net_export_gw)} GW</b></span>
            )}
          </div>
        )}

        {/* 轨 1：主供需堆叠 + 动态弃电带 + 负荷/净负荷曲线 */}
        {chartGeom && (
          <div className="gd-dual-chart">
            <div className="gd-pane-row">
              <div className="gd-y-axis">
                <span>{Math.round(chartGeom.yMax)} GW</span>
                <span>{Math.round((chartGeom.yMax + chartGeom.yMin) / 2)}</span>
                <span>{Math.round(chartGeom.yMin)}</span>
              </div>
              <div
                className="gd-plot-box gd-plot-main"
                onPointerMove={(e) => handlePlotPointer(e, false)}
                onPointerLeave={() => setHoverHour(null)}
                onClick={(e) => handlePlotPointer(e as unknown as ReactPointerEvent<HTMLDivElement>, true)}
                title="移动查看逐小时功率平衡，点击锁定该时刻"
              >
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="逐小时电源出力堆叠与动态弃电图">
                  <defs>
                    <pattern id="gdCurtHatch" width="2.4" height="2.4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
                      <rect width="2.4" height="2.4" fill="rgba(245, 63, 63, 0.24)" />
                      <line x1="0" y1="0" x2="0" y2="2.4" stroke="rgba(245, 63, 63, 0.68)" strokeWidth="0.8" />
                    </pattern>
                  </defs>
                  <path d="M0 10H100M0 52H100M0 94H100" stroke="#edf0f5" strokeWidth="1" vectorEffect="non-scaling-stroke" />
                  {chartGeom.yMin < 0 && (
                    <path d={`M0 ${chartGeom.baseY}H100`} stroke="#cbd5e1" strokeWidth="1" strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
                  )}
                  {chartGeom.dayMarkers.map((dm) => (
                    <path
                      key={dm.label}
                      d={`M${dm.x.toFixed(2)} 0V100`}
                      stroke="#cbd5e1"
                      strokeDasharray="3 3"
                      strokeWidth="1"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
                  <path d={chartGeom.convArea} fill="rgba(148, 163, 184, 0.26)" />
                  <path d={chartGeom.windArea} fill="rgba(14, 165, 233, 0.48)" />
                  <path d={chartGeom.solarArea} fill="rgba(245, 158, 11, 0.56)" />
                  <path d={chartGeom.disArea} fill="rgba(16, 185, 129, 0.45)" />
                  <path d={chartGeom.curtArea} fill="url(#gdCurtHatch)" />
                  <path d={chartGeom.netLoadLine} fill="none" stroke="#6366f1" strokeWidth="1.6" strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />
                  <path d={chartGeom.loadLine} fill="none" stroke="#1d2129" strokeWidth="2.1" vectorEffect="non-scaling-stroke" strokeLinecap="round" />
                </svg>

                {chartGeom.dayMarkers.map((dm) => (
                  <span key={dm.label} className="gd-day-flag" style={{ left: `${dm.x}%` }}>
                    {dm.label}
                  </span>
                ))}
                <span className="gd-guide" style={{ left: `${guideX}%` }} />
                {currentPt && (
                  <span
                    className="gd-dot-marker"
                    style={{ left: `${guideX}%`, top: `${Math.max(4, Math.min(96, chartGeom.toY(currentPt.load_gw)))}%` }}
                  />
                )}
              </div>
            </div>

            {/* 轨 2：风光消纳率 (%) 与储能净充放 (GW) */}
            <div className="gd-subpane-head">
              <span>轨 2 · 风光消纳率 (%) & 储能净充放（向下=充电吸纳弃电 / 向上=放电顶峰）</span>
              <span>储能幅值 ±{chartGeom.stoAbsMax} GW</span>
            </div>
            <div className="gd-pane-row">
              <div className="gd-y-axis sub">
                <span>100%</span>
                <span>50%</span>
                <span>0%</span>
              </div>
              <div
                className="gd-plot-box gd-plot-sub"
                onPointerMove={(e) => handlePlotPointer(e, false)}
                onPointerLeave={() => setHoverHour(null)}
                onClick={(e) => handlePlotPointer(e as unknown as ReactPointerEvent<HTMLDivElement>, true)}
              >
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="风光消纳率与储能充放">
                  <path d="M0 12H100M0 51H100M0 90H100" stroke="#edf0f5" strokeWidth="1" vectorEffect="non-scaling-stroke" />
                  {chartGeom.dayMarkers.map((dm) => (
                    <path
                      key={dm.label}
                      d={`M${dm.x.toFixed(2)} 0V100`}
                      stroke="#cbd5e1"
                      strokeDasharray="3 3"
                      strokeWidth="1"
                      vectorEffect="non-scaling-stroke"
                    />
                  ))}
                  {/* 储能充放条形（以 51% 为零轴） */}
                  {chartGeom.stoNet.map((net, i) => {
                    if (Math.abs(net) < 0.03) return null;
                    const hPct = (Math.abs(net) / chartGeom.stoAbsMax) * 36;
                    const barW = Math.max(0.65, 72 / Math.max(totalHours, 1));
                    const xPos = chartGeom.xs[i] - barW / 2;
                    return (
                      <rect
                        key={i}
                        x={xPos}
                        y={net >= 0 ? 51 - hPct : 51}
                        width={barW}
                        height={hPct}
                        fill={net >= 0 ? 'rgba(16, 185, 129, 0.55)' : 'rgba(6, 182, 212, 0.52)'}
                      />
                    );
                  })}
                  <path d={chartGeom.utilArea} fill="rgba(22, 93, 255, 0.08)" />
                  <path d={chartGeom.utilLine} fill="none" stroke="#165dff" strokeWidth="1.7" vectorEffect="non-scaling-stroke" />
                </svg>
                <span className="gd-guide" style={{ left: `${guideX}%` }} />
              </div>
            </div>

            {/* 底部时间滑块 */}
            <div className="gd-timeline">
              <button type="button" className={lockedHour === 0 ? 'active' : ''} onClick={() => setLockedHour(0)}>
                现在
              </button>
              {sum.peak_curtail_gw >= 0.05 && (
                <button
                  type="button"
                  className={`is-danger ${lockedHour === sum.peak_curtail_index ? 'active' : ''}`}
                  onClick={handleJumpToPeakCurtail}
                >
                  弃电峰值 ({fmtShortDayHour(sum.peak_curtail_time)})
                </button>
              )}
              <input
                type="range"
                aria-label="72小时动态调度时间轴"
                min={0}
                max={Math.max(0, totalHours - 1)}
                value={activeHourIdx}
                onChange={(e) => {
                  setLockedHour(Number(e.target.value));
                  setHoverHour(null);
                }}
              />
              <span className="gd-time-range">
                {fmtShortDayHour(series[0]?.time)} — {fmtShortDayHour(series[totalHours - 1]?.time)}
              </span>
            </div>
          </div>
        )}
      </section>

      {/* 动态弃电与通道拥堵实时预警带 */}
      {data.alerts.length > 0 && (
        <section className="outlook-card gd-alerts-card">
          <div className="gd-section-head">
            <div>
              <span className="outlook-card-kicker">CURTAILMENT & CONGESTION WATCH · 点击直达对应节点与峰值时刻</span>
              <h3>未来 {data.hours}h 弃电与通道高载预警（{data.alerts.length} 条）</h3>
            </div>
            {data.alerts.length > 6 && (
              <button type="button" className="gd-link-btn" onClick={() => setAlertsExpanded((v) => !v)}>
                {alertsExpanded ? '收起' : `展开全部 ${data.alerts.length} 条`}
              </button>
            )}
          </div>
          <div className="gd-alert-grid">
            {visibleAlerts.map((a) => (
              <button
                key={a.id}
                type="button"
                className={`gd-alert-item sev-${a.severity}`}
                onClick={() => handleJumpToAlert(a)}
              >
                <div className="gd-alert-top">
                  <span className={`gd-alert-badge kind-${a.kind}`}>
                    {a.kind === 'curtailment' ? '弃电预警' : '通道高载'}
                  </span>
                  <span className="gd-alert-region">{a.region}</span>
                  <time>{fmtShortDayHour(a.time)}</time>
                </div>
                <strong>{a.title}</strong>
                <p>{a.detail}</p>
              </button>
            ))}
          </div>
        </section>
      )}

      {/* 6 大省内“送端弃电 vs 受端满发”瓶颈断面对比 */}
      {data.intra_bottlenecks.length > 0 && (
        <section className="outlook-card gd-intra-card">
          <div className="gd-section-head">
            <div>
              <span className="outlook-card-kicker">INTRA-PROVINCIAL BOTTLENECKS · 省内送受阻塞透视</span>
              <h3>6 大重点省份“送端基地 → 受端负荷”省内断面分化</h3>
            </div>
            <span className="outlook-time">点击任意送/受子节点下钻该区域 72h 调度曲线</span>
          </div>
          <div className="gd-intra-grid">
            {data.intra_bottlenecks.map((pair) => (
              <div key={pair.corridor_id} className="gd-intra-item">
                <div className="gd-intra-head">
                  <strong>{pair.label}</strong>
                  <span className={(pair.corridor_peak_loading_pct ?? 0) >= 90 ? 'hot' : ''}>
                    断面峰载 {pair.corridor_peak_loading_pct == null ? "—" : pair.corridor_peak_loading_pct.toFixed(0) + "%"} · 净送 {fmtGwh(pair.corridor_net_gwh)}
                  </span>
                </div>
                <div className="gd-intra-pair">
                  <button
                    type="button"
                    className={`gd-intra-node send ${selectedNodeId === pair.send_node_id ? 'active' : ''}`}
                    onClick={() => {
                      const nd = data.nodes.find((n) => n.node_id === pair.send_node_id);
                      if (nd) selectNodeDrill(nd.node_id, nd.region);
                    }}
                  >
                    <small>送端基地</small>
                    <strong>{pair.send_name.replace(pair.label, '')}</strong>
                    <em className={pair.send_util_pct < 92 ? 'warn' : ''}>
                      利用率 {pair.send_util_pct.toFixed(1)}% · 弃 {pair.send_curtail_gwh.toFixed(1)} GWh
                    </em>
                  </button>
                  <span className="gd-intra-arrow" aria-hidden="true">→</span>
                  <button
                    type="button"
                    className={`gd-intra-node recv ${selectedNodeId === pair.recv_node_id ? 'active' : ''}`}
                    onClick={() => {
                      const nd = data.nodes.find((n) => n.node_id === pair.recv_node_id);
                      if (nd) selectNodeDrill(nd.node_id, nd.region);
                    }}
                  >
                    <small>受端负荷</small>
                    <strong>{pair.recv_name.replace(pair.label, '')}</strong>
                    <em className="ok">利用率 {pair.recv_util_pct.toFixed(1)}%</em>
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 流域来水与核电基荷估计 */}
      {data.hydro_nuclear && data.hydro_nuclear.basins.length > 0 && (() => {
        const hn = data.hydro_nuclear;
        const visibleBasins = basinsExpanded ? hn.basins : hn.basins.slice(0, 9);
        const natTone = hn.national_hydro_anomaly_pct >= 12 ? 'wet' : hn.national_hydro_anomaly_pct <= -12 ? 'dry' : 'normal';
        const isDemFused = hn.hydrology_source?.includes('xinanjiang');
        const drillBasinNode = (basinId: string) => {
          const targetNid = BASIN_TO_NODE[basinId];
          if (!targetNid) return;
          const nd = data.nodes.find((n) => n.node_id === targetNid);
          if (nd) selectNodeDrill(nd.node_id, nd.region);
        };
        const nucByProv = new Map<string, { label: string; gw: number; units: number; nodeId: string }>();
        for (const nb of hn.nuclear_bases) {
          const shortProv = nb.province.replace(/省|市|壮族自治区|自治区/g, '');
          const prev = nucByProv.get(shortProv);
          if (prev) {
            prev.gw += nb.installed_gw;
            prev.units += nb.units;
          } else {
            nucByProv.set(shortProv, { label: shortProv, gw: nb.installed_gw, units: nb.units, nodeId: nb.node_id });
          }
        }
        const nucGroups = Array.from(nucByProv.values()).sort((a, b) => b.gw - a.gw);
        return (
          <section className="outlook-card gd-hn-card">
            <div className="gd-section-head">
              <div>
                <span className="outlook-card-kicker">
                  {hn.runoff_is_baseline ? '径流采用气候基线' : isDemFused ? '流域产汇流推演' : '径流模型估计'} · {hn.target_date}
                </span>
                <h3>
                  {hn.basin_count} 个流域来水与 {hn.nuclear_base_count} 座核电基地
                </h3>
              </div>
              <div className="gd-hn-pills">
                <span className={`gd-hn-pill ${natTone}`}>
                  全国来水较十年同期
                  <b>
                    {hn.national_hydro_anomaly_pct >= 0 ? '+' : ''}
                    {hn.national_hydro_anomaly_pct.toFixed(1)}%
                  </b>
                </span>
                {(hn.storm_alert_basin_count ?? 0) > 0 && (
                  <span className="gd-hn-pill wet">
                    72h 强降水/洪峰预警 <b>{hn.storm_alert_basin_count} 流域</b>
                  </span>
                )}
                <span className="gd-hn-pill">
                  核电基荷 <b>{hn.national_nuclear_gw.toFixed(1)} GW</b>（{hn.nuclear_unit_count} 机组 · 可用率 {hn.nuclear_seasonal_avail_pct.toFixed(0)}%）
                </span>
                {hn.basins.length > 9 && (
                  <button type="button" className="gd-link-btn" onClick={() => setBasinsExpanded((v) => !v)}>
                    {basinsExpanded ? '收起' : `展开全部 ${hn.basins.length} 流域`}
                  </button>
                )}
              </div>
            </div>

            <WatershedDemMap
              basins={hn.basins}
              selectedBasinId={selectedBasinId}
              onSelectBasin={(bid) => setSelectedBasinId(bid)}
              onDrillBasin={drillBasinNode}
              hydroSource={hn.hydrology_source}
              l6Count={hn.watershed_l6_count ?? 258}
              zoneCount={hn.watershed_zone_count ?? 35}
            />

            <div className="gd-basin-grid">
              {visibleBasins.map((b) => {
                const tone = b.status === '偏丰' ? 'wet' : b.status === '偏枯' || b.status === '特枯' ? 'dry' : 'normal';
                const isSelected = selectedBasinId === b.basin_id;
                const rain72 = (b.rain_72h_mm ?? 0) + (b.snowmelt_72h_mm ?? 0);
                return (
                  <button
                    key={b.basin_id}
                    type="button"
                    className={`gd-basin-item${isSelected ? ' selected' : ''}`}
                    title={`点击选中并在地图查看 ${b.name} 详情（双击下钻 ${b.region_label} 电网节点）`}
                    onClick={() => setSelectedBasinId(b.basin_id)}
                    onDoubleClick={() => drillBasinNode(b.basin_id)}
                  >
                    <div className="gd-basin-top">
                      <div className="gd-basin-title">
                        <strong>{b.name}</strong>
                        <small>{b.region_label}</small>
                      </div>
                      <span className={`gd-hydro-tag ${tone}`}>
                        {b.status} {b.anomaly_pct >= 0 ? '+' : ''}{b.anomaly_pct.toFixed(0)}%
                      </span>
                    </div>
                    <div className="gd-basin-metrics">
                      <span>
                        融合径流 <b>{b.discharge_m3s >= 1000 ? `${(b.discharge_m3s / 1000).toFixed(2)}k` : b.discharge_m3s.toFixed(0)}</b> m³/s
                        <small> (常年 {b.clim_m3s >= 1000 ? `${(b.clim_m3s / 1000).toFixed(2)}k` : b.clim_m3s.toFixed(0)})</small>
                      </span>
                      <span>
                        梯级 <b>{b.major_installed_gw.toFixed(1)}</b> GW
                      </span>
                    </div>
                    <div className="gd-basin-bar-row">
                      <span>来水 {b.wetness_pct.toFixed(0)}%</span>
                      <span className="gd-basin-bar-track">
                        <i className={tone} style={{ width: `${Math.max(4, Math.min(100, b.wetness_pct))}%` }} />
                      </span>
                      <span>{rain72 >= 0.5 ? `72h雨雪 ${rain72.toFixed(0)}mm` : `均海拔 ${Math.round(b.elev_mean_m ?? 0)}m`}</span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="gd-nuc-strip" aria-label="沿海在运核电基地分布">
              <span className="gd-nuc-label">沿海核电基荷分布（点击下钻）：</span>
              {nucGroups.map((g) => (
                <button
                  key={g.label}
                  type="button"
                  className="gd-nuc-chip"
                  onClick={() => {
                    const nd = data.nodes.find((n) => n.node_id === g.nodeId);
                    if (nd) selectNodeDrill(nd.node_id, nd.region);
                  }}
                >
                  <span>{g.label}</span>
                  <b>{g.gw.toFixed(1)} GW</b>
                  <span>({g.units}台)</span>
                </button>
              ))}
            </div>
          </section>
        );
      })()}

      {/* 下半区双栏：左 38 节点消纳表 + 右 72 条输电通道推演潮流与拥堵榜 */}
      <section className="gd-lower-grid">
        <article className="outlook-card gd-table-card">
          <div className="gd-section-head">
            <div>
              <span className="outlook-card-kicker">38 DISPATCH NODES · 点击任意节点切换主图</span>
              <h3>
                {selectedRegion ? `${selectedRegion}电网节点明细` : '全国 38 调度节点消纳排行'}（{filteredNodes.length}）
              </h3>
            </div>
            <input
              type="search"
              className="gd-search-input"
              placeholder="筛选节点或省份…"
              value={nodeSearch}
              onChange={(e) => setNodeSearch(e.target.value)}
            />
          </div>
          <div className="gd-table-wrap">
            <table className="gd-table">
              <thead>
                <tr>
                  <th>调度节点</th>
                  <th>风光装机</th>
                  <th>消纳利用率</th>
                  <th>{data.hours}h 弃电</th>
                  <th>净外送</th>
                </tr>
              </thead>
              <tbody>
                {filteredNodes.map((n) => {
                  const active = selectedNodeId === n.node_id;
                  return (
                    <tr
                      key={n.node_id}
                      className={active ? 'active' : ''}
                      onClick={() => selectNodeDrill(n.node_id, n.region)}
                    >
                      <td>
                        <strong>{n.name}</strong>
                        <small>{n.region}</small>
                      </td>
                      <td className="mono">{n.total_re_cap_gw.toFixed(1)} GW</td>
                      <td>
                        <div className="gd-bar-cell">
                          <span className="gd-bar-track">
                            <i
                              className={`risk-${n.risk_level}`}
                              style={{ width: `${Math.max(4, Math.min(100, n.re_util_pct))}%` }}
                            />
                          </span>
                          <b className="mono">{n.re_util_pct.toFixed(1)}%</b>
                        </div>
                      </td>
                      <td className={`mono ${n.re_curtail_gwh >= 20 ? 'c-danger' : ''}`}>
                        {n.re_curtail_gwh.toFixed(1)} GWh
                      </td>
                      <td className={`mono ${n.net_export_gwh >= 0 ? 'pos' : 'neg'}`}>
                        {n.net_export_gwh >= 0 ? '+' : ''}
                        {n.net_export_gwh.toFixed(1)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </article>

        <article className="outlook-card gd-table-card">
          <div className="gd-section-head">
            <div>
              <span className="outlook-card-kicker">
                {data.corridor_count} CORRIDORS LIVE FLOW · 时刻 {fmtShortDayHour(currentPt?.time)}
              </span>
              <h3>输电通道潮流（{filteredCorridors.length}）</h3>
            </div>
          </div>
          <div className="gd-corridor-filters" role="tablist" aria-label="通道类型筛选">
            {(
              [
                ['all', '全部通道'],
                ['congested', '高负载 (≥90%)'],
                ['uhvdc', '直流送电'],
                ['ac_tie', '省间联络'],
                ['intra_section', '省内断面'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={corridorFilter === k}
                className={corridorFilter === k ? 'active' : ''}
                onClick={() => setCorridorFilter(k)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="gd-table-wrap">
            <table className="gd-table">
              <thead>
                <tr>
                  <th>输电走廊</th>
                  <th>推演潮流</th>
                  <th>有效负载率</th>
                  <th>{data.hours}h 净送 / 高载</th>
                </tr>
              </thead>
              <tbody>
                {filteredCorridors.slice(0, 35).map((c) => {
                  const loadTier = c.at.high ? 'hot' : c.nowLoadPct >= 70 ? 'warm' : 'cool';
                  const dirLabel = `${c.at.from} ${c.nowGw ? '→' : '—'} ${c.at.to}`;
                  return (
                    <tr
                      key={c.corridor_id}
                      onClick={() => selectNodeDrill(c.at.sender, c.at.region)}
                      title={`基准 ${c.cap_gw} GW / 方向限额 ${c.at.cap ?? "未知"} GW · 点击查看送端节点`}
                    >
                      <td>
                        <div className="gd-corr-name">
                          <span className={`gd-kind-tag kind-${c.kind}`}>{KIND_LABELS[c.kind]}</span>
                          <strong>{c.name}</strong>
                        </div>
                        <small>{dirLabel}</small>
                      </td>
                      <td className="mono">
                        <b>{Math.abs(c.nowGw).toFixed(2)}</b>
                        <small>/{c.at.cap?.toFixed(2) ?? "—"} GW</small>
                      </td>
                      <td>
                        <div className="gd-bar-cell">
                          <span className="gd-bar-track">
                            <i className={`load-${loadTier}`} style={{ width: `${Math.max(0, Math.min(100, c.nowLoadPct))}%` }} />
                          </span>
                          <b className={`mono load-text-${loadTier}`}>{c.at.loading == null ? "—" : `${c.nowLoadPct.toFixed(1)}%`}</b>
                        </div>
                      </td>
                      <td className="mono">
                        <span>{c.net_gwh >= 0 ? '+' : ''}{c.net_gwh.toFixed(0)} GWh</span>
                        {c.congested_hours > 0 && <small className="c-danger"> · 高载{c.congested_hours}h</small>}
                      </td>
                    </tr>
                  );
                })}
                {filteredCorridors.length === 0 && (
                  <tr>
                    <td colSpan={4} className="gd-empty-cell">当前筛选条件下无匹配输电走廊</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </article>
      </section>

      <GridVerificationCard
        onSelectProvince={(provName) => {
          const match = data.nodes.find(
            (n) => n.name === provName || n.name.startsWith(provName) || n.province.startsWith(provName),
          );
          if (match) selectNodeDrill(match.node_id, match.region);
        }}
      />

      <TradingBriefingModal open={briefingOpen} onClose={() => setBriefingOpen(false)} />
    </div>
  );
}
