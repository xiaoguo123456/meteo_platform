import { useEffect, useId, useMemo, useState } from 'react';
import {
  buildChinaMapGeometry,
  getCachedProvinceShapes,
  loadProvinceShapes,
  type ChinaShapeCollection,
} from './chinaMapGeo';
import { formatSignedNumber } from './netExchangeFormat';

export type HydroBasinDemItem = {
  basin_id: string;
  name: string;
  region_label: string;
  gauge_lat: number;
  gauge_lon: number;
  centroid_lat?: number;
  centroid_lon?: number;
  major_station_count: number;
  major_installed_gw: number;
  reg_storage_100m3?: number;
  discharge_m3s: number;
  glofas_m3s?: number;
  clim_m3s: number;
  anomaly_pct: number;
  wetness_pct: number;
  wetness_30d_pct: number;
  status: string;
  ice_regime?: 'none' | 'frozen' | 'ice_jam' | string;
  ice_regime_label?: string;
  ice_small_ror_pct?: number;
  ice_peak_cap_pct?: number;
  temp_mean_c?: number | null;
  excl_area_km2?: number;
  total_up_area_km2?: number;
  elev_mean_m?: number;
  elev_bands?: number[];
  snow_zone_share_pct?: number;
  routing_lag_hours?: number;
  upstream_basin_ids?: string[];
  downstream_basin_id?: string | null;
  rain_72h_mm?: number;
  snowmelt_72h_mm?: number;
  soil_wetness_pct?: number;
  swe_mm?: number;
  storm_peak_m3s?: number;
  storm_peak_time?: string | null;
  storm_delta_pct?: number;
  hourly_q_m3s?: number[];
  outline?: [number, number][];
};

export type NuclearMapBaseItem = {
  base_id: string;
  name: string;
  node_id: string;
  province: string;
  lat?: number;
  lon?: number;
  installed_gw: number;
  units: number;
  reactor_tech: string;
  avail_pct: number;
};

export type HydroNuclearMapMode = 'hydro' | 'nuclear';
type LayerMode = 'anomaly' | 'forcing' | 'alert';
export type BasinAlertKind = 'storm' | 'ice_jam' | 'frozen' | 'dry' | 'none';

const NUCLEAR_FALLBACK_COORDS: Record<string, [number, number]> = {
  nuc_dayawan: [114.54, 22.6],
  nuc_taipingling: [115.05, 22.71],
  nuc_yangjiang: [112.26, 21.71],
  nuc_taishan: [112.98, 21.92],
  nuc_ningde: [120.28, 27.04],
  nuc_fuqing: [119.45, 25.44],
  nuc_zhangzhou: [117.49, 23.83],
  nuc_qinshan: [120.96, 30.44],
  nuc_sanmen: [121.64, 29.1],
  nuc_sanao: [120.51, 27.2],
  nuc_tianwan: [119.46, 34.69],
  nuc_hongyanhe: [121.48, 39.8],
  nuc_haiyang: [121.38, 36.71],
  nuc_shidaowan: [122.52, 36.97],
  nuc_fangchenggang: [108.56, 21.67],
  nuc_changjiang: [108.9, 19.46],
};

const NUCLEAR_MONTHLY_AVAIL = [94, 90, 85, 84, 86, 92, 96, 96, 91, 85, 87, 94] as const;

export function shortProvinceName(province: string): string {
  return province.replace(/省|市|壮族自治区|自治区/g, '');
}

export function isStormAlertBasin(b: HydroBasinDemItem): boolean {
  return (b.rain_72h_mm ?? 0) >= 25 || (b.storm_delta_pct ?? 0) >= 20;
}

export function classifyBasinAlert(b: HydroBasinDemItem): BasinAlertKind {
  if (isStormAlertBasin(b)) return 'storm';
  if (b.ice_regime === 'ice_jam') return 'ice_jam';
  if (b.ice_regime && b.ice_regime !== 'none') return 'frozen';
  if (b.status === '特枯' || b.status === '偏枯') return 'dry';
  return 'none';
}

export function alertLabelForBasin(b: HydroBasinDemItem): string {
  const kind = classifyBasinAlert(b);
  if (kind === 'storm') return '强降水';
  if (kind === 'ice_jam') return b.ice_regime_label || '凌汛期';
  if (kind === 'frozen') return b.ice_regime_label || '冰封期';
  if (kind === 'dry') return b.status;
  return '';
}

function colorForAnomaly(anom: number): string {
  if (anom <= -35) return '#dc2626';
  if (anom <= -15) return '#f97316';
  if (anom <= -5) return '#fbbf24';
  if (anom < 12) return '#38bdf8';
  if (anom < 35) return '#10b981';
  return '#047857';
}

function colorForForcing(mm72: number): string {
  if (mm72 <= 0.5) return '#e2e8f0';
  if (mm72 < 5) return '#bae6fd';
  if (mm72 < 15) return '#38bdf8';
  if (mm72 < 35) return '#0284c7';
  if (mm72 < 65) return '#4f46e5';
  return '#7c3aed';
}

function colorForAlert(kind: BasinAlertKind): string {
  if (kind === 'storm') return '#dc2626';
  if (kind === 'ice_jam') return '#4f46e5';
  if (kind === 'frozen') return '#0284c7';
  if (kind === 'dry') return '#f59e0b';
  return '#e2e8f0';
}

function nuclearRadius(gw: number): number {
  if (gw >= 5.5) return 7.6;
  if (gw >= 3.0) return 6.0;
  return 4.6;
}

function fmtFlow(v: number | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—';
  return v >= 1000 ? `${(v / 1000).toFixed(2)}k` : v.toFixed(0);
}

function fmtAreaWan(km2: number | undefined): string {
  if (km2 == null || !Number.isFinite(km2) || km2 <= 0) return '—';
  return `${(km2 / 10000).toFixed(1)} 万 km²`;
}

export default function WatershedDemMap({
  mode = 'hydro',
  basins,
  selectedBasinId,
  onSelectBasin,
  nationalHydroAnomalyPct = 0,
  nuclearBases = [],
  selectedNuclearId = '',
  onSelectNuclear,
  nationalNuclearGw = 0,
  nuclearUnitCount = 0,
  nuclearSeasonalAvailPct = 94,
  targetDate = '',
}: {
  mode?: HydroNuclearMapMode;
  basins: HydroBasinDemItem[];
  selectedBasinId: string;
  onSelectBasin: (basinId: string) => void;
  nationalHydroAnomalyPct?: number;
  nuclearBases?: NuclearMapBaseItem[];
  selectedNuclearId?: string;
  onSelectNuclear?: (baseId: string) => void;
  nationalNuclearGw?: number;
  nuclearUnitCount?: number;
  nuclearSeasonalAvailPct?: number;
  targetDate?: string;
}) {
  const uid = useId().replace(/:/g, '');
  const [shapes, setShapes] = useState<ChinaShapeCollection | null>(() => getCachedProvinceShapes());
  const [layer, setLayer] = useState<LayerMode>('anomaly');
  const [hoverBasinId, setHoverBasinId] = useState<string | null>(null);
  const [hoverNuclearId, setHoverNuclearId] = useState<string | null>(null);

  useEffect(() => {
    if (shapes) return;
    let alive = true;
    loadProvinceShapes()
      .then((d) => {
        if (alive) setShapes(d);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [shapes]);

  const width = 680;
  const height = 450;
  const inset = useMemo(() => ({ x: 572, y: 318, w: 96, h: 120 }), []);

  const geo = useMemo(() => {
    if (!shapes) return null;
    return buildChinaMapGeometry(shapes, width, height, inset, 16, 12);
  }, [shapes, inset]);

  const basinById = useMemo(() => {
    const m = new Map<string, HydroBasinDemItem>();
    for (const b of basins) m.set(b.basin_id, b);
    return m;
  }, [basins]);

  const alertSummary = useMemo(() => {
    const storm: HydroBasinDemItem[] = [];
    const ice: HydroBasinDemItem[] = [];
    const dry: HydroBasinDemItem[] = [];
    for (const b of basins) {
      const kind = classifyBasinAlert(b);
      if (kind === 'storm') storm.push(b);
      else if (kind === 'ice_jam' || kind === 'frozen') ice.push(b);
      else if (kind === 'dry') dry.push(b);
    }
    return {
      storm,
      ice,
      dry,
      all: [...storm, ...ice, ...dry],
    };
  }, [basins]);

  const activeBasin = useMemo(() => {
    const targetId = hoverBasinId || selectedBasinId;
    return basinById.get(targetId) || basins[0] || null;
  }, [hoverBasinId, selectedBasinId, basinById, basins]);

  const nuclearById = useMemo(() => {
    const m = new Map<string, NuclearMapBaseItem>();
    for (const nb of nuclearBases) m.set(nb.base_id, nb);
    return m;
  }, [nuclearBases]);

  const activeNuclear = useMemo(() => {
    const targetId = hoverNuclearId || selectedNuclearId;
    return nuclearById.get(targetId) || nuclearBases[0] || null;
  }, [hoverNuclearId, selectedNuclearId, nuclearById, nuclearBases]);

  const nuclearProvStats = useMemo(() => {
    const map = new Map<string, { short: string; gw: number; units: number; bases: NuclearMapBaseItem[] }>();
    for (const nb of nuclearBases) {
      const short = shortProvinceName(nb.province);
      const prev = map.get(short);
      if (prev) {
        prev.gw += nb.installed_gw;
        prev.units += nb.units;
        prev.bases.push(nb);
      } else {
        map.set(short, { short, gw: nb.installed_gw, units: nb.units, bases: [nb] });
      }
    }
    for (const entry of map.values()) {
      entry.bases.sort((a, b) => b.installed_gw - a.installed_gw);
    }
    return map;
  }, [nuclearBases]);

  const projected = useMemo(() => {
    if (!geo) return null;
    const { mainProj } = geo;
    const polys = basins.map((b) => {
      const ring = b.outline || [];
      const pts: [number, number][] = [];
      for (const [lon, lat] of ring) {
        const p = mainProj([lon, lat]);
        if (p && Number.isFinite(p[0]) && Number.isFinite(p[1])) {
          pts.push([p[0], p[1]]);
        }
      }
      const d =
        pts.length >= 3
          ? `M${pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join('L')}Z`
          : '';
      const cPt = mainProj([b.centroid_lon ?? b.gauge_lon, b.centroid_lat ?? b.gauge_lat]) || [0, 0];
      const gPt = mainProj([b.gauge_lon, b.gauge_lat]) || cPt;
      return { basin: b, d, cx: cPt[0], cy: cPt[1], gx: gPt[0], gy: gPt[1] };
    });

    const posMap = new Map(polys.map((p) => [p.basin.basin_id, p]));
    const dagEdges: { id: string; x1: number; y1: number; x2: number; y2: number; lagH: number }[] = [];
    for (const p of polys) {
      const dn = p.basin.downstream_basin_id;
      if (!dn) continue;
      const target = posMap.get(dn);
      if (!target) continue;
      dagEdges.push({
        id: `${p.basin.basin_id}->${dn}`,
        x1: p.cx,
        y1: p.cy,
        x2: target.cx,
        y2: target.cy,
        lagH: target.basin.routing_lag_hours ?? 18,
      });
    }

    const nucPoints = nuclearBases
      .map((nb) => {
        const fallback = NUCLEAR_FALLBACK_COORDS[nb.base_id];
        const lon = nb.lon ?? fallback?.[0];
        const lat = nb.lat ?? fallback?.[1];
        if (lon == null || lat == null) return null;
        const pt = mainProj([lon, lat]);
        if (!pt || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) return null;
        return { base: nb, shortProv: shortProvinceName(nb.province), x: pt[0], y: pt[1], r: nuclearRadius(nb.installed_gw) };
      })
      .filter((item): item is NonNullable<typeof item> => item !== null);

    return { polys, dagEdges, nucPoints };
  }, [geo, basins, nuclearBases]);

  const hydroSpark = useMemo(() => {
    if (!activeBasin) return null;
    const arr =
      activeBasin.hourly_q_m3s && activeBasin.hourly_q_m3s.length >= 2
        ? activeBasin.hourly_q_m3s
        : [activeBasin.discharge_m3s, activeBasin.storm_peak_m3s ?? activeBasin.discharge_m3s];
    const clim = activeBasin.clim_m3s;
    const allVals = [...arr, clim];
    const lo = Math.max(0, Math.min(...allVals) * 0.85);
    const hi = Math.max(Math.max(...allVals) * 1.12, lo + 10);
    const n = arr.length;
    const toX = (i: number) => (n <= 1 ? 50 : (i / (n - 1)) * 100);
    const toY = (v: number) => 92 - ((v - lo) / (hi - lo)) * 80;
    const pts = arr.map((v, i) => `${toX(i).toFixed(1)},${toY(v).toFixed(1)}`);
    const line = `M${pts.join('L')}`;
    const area = `${line}L100,96L0,96Z`;
    const climY = toY(clim);
    let pkIdx = 0;
    for (let i = 1; i < n; i++) {
      if (arr[i] > arr[pkIdx]) pkIdx = i;
    }
    return {
      line,
      area,
      climY,
      pkX: toX(pkIdx),
      pkY: toY(arr[pkIdx]),
      pkVal: arr[pkIdx],
    };
  }, [activeBasin]);

  const fillForBasin = (b: HydroBasinDemItem): string => {
    if (layer === 'forcing') return colorForForcing((b.rain_72h_mm ?? 0) + (b.snowmelt_72h_mm ?? 0));
    if (layer === 'alert') return colorForAlert(classifyBasinAlert(b));
    return colorForAnomaly(b.anomaly_pct);
  };

  const handleSelectLayer = (next: LayerMode) => {
    setLayer(next);
    if (next === 'alert' && alertSummary.all.length > 0) {
      const cur = basinById.get(selectedBasinId);
      if (!cur || classifyBasinAlert(cur) === 'none') {
        onSelectBasin(alertSummary.all[0].basin_id);
      }
    }
  };

  const activeTone =
    activeBasin?.status === '偏丰'
      ? 'wet'
      : activeBasin?.status === '偏枯' || activeBasin?.status === '特枯'
      ? 'dry'
      : 'normal';

  const natTone =
    nationalHydroAnomalyPct >= 12 ? 'wet' : nationalHydroAnomalyPct <= -12 ? 'dry' : 'normal';

  const activeForcing = (activeBasin?.rain_72h_mm ?? 0) + (activeBasin?.snowmelt_72h_mm ?? 0);
  const activeNuclearShortProv = activeNuclear ? shortProvinceName(activeNuclear.province) : '';
  const activeNuclearProvInfo = activeNuclearShortProv ? nuclearProvStats.get(activeNuclearShortProv) : undefined;
  const activeMonthIdx = useMemo(() => {
    const m = targetDate && targetDate.length >= 7 ? Number(targetDate.slice(5, 7)) : new Date().getMonth() + 1;
    return Number.isFinite(m) && m >= 1 && m <= 12 ? m - 1 : 0;
  }, [targetDate]);

  const activeNucPoint = useMemo(() => {
    if (!projected || !activeNuclear) return null;
    return projected.nucPoints.find((pt) => pt.base.base_id === activeNuclear.base_id) || null;
  }, [projected, activeNuclear]);

  return (
    <div className="gd-dem-wrap">
      <div className="gd-dem-toolbar">
        <div className="gd-dem-meta">
          <span className={`gd-dem-badge${mode === 'nuclear' ? ' is-nuc' : ''}`}>
            {mode === 'hydro' ? '水电流域地图' : '沿海核电地图'}
          </span>
          {mode === 'hydro' ? (
            <span className="gd-dem-stat">
              全国来水较常年{' '}
              <b className={`tone-${natTone}`}>{formatSignedNumber(nationalHydroAnomalyPct, 1)}%</b>
            </span>
          ) : (
            <span className="gd-dem-stat">
              总装机 <b>{nationalNuclearGw.toFixed(1)} GW</b> · {nuclearUnitCount} 台机组
            </span>
          )}
        </div>

        {mode === 'hydro' ? (
          <div className="gd-dem-tabs" role="tablist" aria-label="流域地图图层切换">
            {(
              [
                ['anomaly', '来水距平'],
                ['forcing', '72h 降水量'],
                ['alert', '水情预警'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={layer === k}
                className={layer === k ? 'active' : ''}
                onClick={() => handleSelectLayer(k)}
              >
                {label}
                {k === 'alert' && alertSummary.all.length > 0 && (
                  <em className="gd-dem-tab-badge">{alertSummary.all.length}</em>
                )}
              </button>
            ))}
          </div>
        ) : (
          <span
            className="gd-hn-pill has-tip"
            tabIndex={0}
            aria-describedby={`gd-nuc-avail-tip-${uid}`}
          >
            当月可用率 <b>{nuclearSeasonalAvailPct.toFixed(0)}%</b>
            <i className="gd-info-dot" aria-hidden="true">?</i>
            <span id={`gd-nuc-avail-tip-${uid}`} className="gd-hn-tip" role="tooltip">
              <span className="gd-hn-tip-head">
                <strong>当月核电季节可用率 {nuclearSeasonalAvailPct.toFixed(0)}%</strong>
                <em>可用约 {((nationalNuclearGw * nuclearSeasonalAvailPct) / 100).toFixed(1)} GW</em>
              </span>
              <span className="gd-hn-tip-desc">
                {nationalNuclearGw.toFixed(1)} GW 为全国 {nuclearUnitCount} 台机组总装机，可用率反映换料大修对实际在运基荷的影响：
              </span>
              <span className="gd-hn-tip-rows">
                <span><b>7–8 月（迎峰度夏）</b><em>96%</em></span>
                <span><b>12–1 月（迎峰度冬）</b><em>94%</em></span>
                <span><b>3–5 / 10–11 月（大修季）</b><em>84%–87%</em></span>
              </span>
              <span className="gd-hn-tip-foot">沿海遇 ≥ 24 m/s 强风/台风时自动叠加减载。</span>
            </span>
          </span>
        )}
      </div>

      <div className="gd-dem-body">
        {/* 左：全国水电流域 / 沿海核电交互地图 */}
        <div
          className="gd-dem-canvas"
          onMouseLeave={() => {
            setHoverBasinId(null);
            setHoverNuclearId(null);
          }}
        >
          {geo && projected ? (
            <svg
              viewBox={`0 0 ${width} ${height}`}
              role="img"
              aria-label={mode === 'hydro' ? '全国主要水电流域水情地图' : '全国沿海在运核电基地分布地图'}
            >
              <defs>
                <marker
                  id={`dagArrow_${uid}`}
                  viewBox="0 0 8 8"
                  refX="6"
                  refY="4"
                  markerWidth="5"
                  markerHeight="5"
                  orient="auto-start-reverse"
                >
                  <path d="M1 1.5 L6.5 4 L1 6.5 Z" fill="#1e40af" opacity="0.72" />
                </marker>
                <clipPath id={`demScs_${uid}`}>
                  <rect x={inset.x + 1} y={inset.y + 1} width={inset.w - 2} height={inset.h - 2} rx={4} />
                </clipPath>
              </defs>

              {geo.graticulePath && (
                <path d={geo.graticulePath} fill="none" stroke="#edf1f7" strokeWidth={0.7} />
              )}

              {/* 全国省级底图 */}
              <g className="gd-dem-base">
                {geo.mainPaths.map((p) => {
                  const shortName = shortProvinceName(p.name);
                  const hasNuc = mode === 'nuclear' && nuclearProvStats.has(shortName);
                  const isActiveProv = hasNuc && shortName === activeNuclearShortProv;
                  const fill = hasNuc ? (isActiveProv ? '#dbeafe' : '#eef4ff') : '#f4f6fa';
                  const stroke = isActiveProv ? '#3b82f6' : hasNuc ? '#bfd4f8' : '#dce3ee';
                  return (
                    <path
                      key={p.code}
                      d={p.d}
                      fill={fill}
                      stroke={stroke}
                      strokeWidth={isActiveProv ? 1.2 : 0.75}
                      strokeLinejoin="round"
                      className={hasNuc ? 'gd-nuc-prov-path' : undefined}
                      onClick={
                        hasNuc
                          ? () => {
                              const firstBase = nuclearProvStats.get(shortName)?.bases[0];
                              if (firstBase) onSelectNuclear?.(firstBase.base_id);
                            }
                          : undefined
                      }
                    />
                  );
                })}
              </g>

              {mode === 'hydro' ? (
                <>
                  {/* 流域轮廓多边形 */}
                  <g className="gd-dem-basins">
                    {projected.polys.map(({ basin, d }) => {
                      if (!d) return null;
                      const isSel = basin.basin_id === selectedBasinId;
                      const isHov = basin.basin_id === hoverBasinId;
                      const alertKind = classifyBasinAlert(basin);
                      const fill = fillForBasin(basin);
                      const dimmed = layer === 'alert' && alertKind === 'none' && !isSel && !isHov;
                      return (
                        <path
                          key={basin.basin_id}
                          d={d}
                          fill={fill}
                          fillOpacity={dimmed ? 0.45 : isHov || isSel ? 0.9 : 0.72}
                          stroke={isSel ? '#0f172a' : isHov ? '#165dff' : '#ffffff'}
                          strokeWidth={isSel ? 2.0 : isHov ? 1.6 : 1.0}
                          strokeLinejoin="round"
                          className="gd-dem-poly"
                          onMouseEnter={() => setHoverBasinId(basin.basin_id)}
                          onClick={() => onSelectBasin(basin.basin_id)}
                        />
                      );
                    })}
                  </g>

                  {/* 上下游河网流向箭头 */}
                  <g className="gd-dem-dag" pointerEvents="none">
                    {projected.dagEdges.map((e) => {
                      const mx = (e.x1 + e.x2) / 2;
                      const my = (e.y1 + e.y2) / 2 - 8;
                      return (
                        <path
                          key={e.id}
                          d={`M${e.x1.toFixed(1)},${e.y1.toFixed(1)} Q${mx.toFixed(1)},${my.toFixed(1)} ${e.x2.toFixed(1)},${e.y2.toFixed(1)}`}
                          fill="none"
                          stroke="#1e40af"
                          strokeOpacity={0.5}
                          strokeWidth={1.3}
                          strokeDasharray="3 2.5"
                          markerEnd={`url(#dagArrow_${uid})`}
                        />
                      );
                    })}
                  </g>

                  {/* 流域紧凑地名注记 */}
                  <g className="gd-dem-labels" pointerEvents="none">
                    {projected.polys.map(({ basin, cx, cy }) => {
                      const isSel = basin.basin_id === (hoverBasinId || selectedBasinId);
                      const alertKind = classifyBasinAlert(basin);
                      const shortName = basin.name
                        .replace('(三峡)', '')
                        .replace('/浙闽', '')
                        .replace('/东北', '')
                        .replace('/西江', '')
                        .replace('/滇西', '')
                        .replace('中上游', '上游')
                        .replace('长江干流', '三峡干流');
                      return (
                        <g key={basin.basin_id} transform={`translate(${cx.toFixed(1)}, ${cy.toFixed(1)})`}>
                          <circle
                            r={isSel ? 3.4 : layer === 'alert' && alertKind !== 'none' ? 2.8 : 2.1}
                            fill={isSel ? '#0f172a' : '#1e293b'}
                            stroke="#ffffff"
                            strokeWidth={1}
                          />
                          <text
                            y={-5.5}
                            textAnchor="middle"
                            className={isSel ? 'gd-dem-label active' : 'gd-dem-label'}
                          >
                            {shortName}
                          </text>
                        </g>
                      );
                    })}
                  </g>
                </>
              ) : (
                <>
                  {/* 沿海核电省份名称 */}
                  <g className="gd-dem-labels" pointerEvents="none">
                    {geo.labels
                      .filter((lb) => nuclearProvStats.has(lb.short))
                      .map((lb) => {
                        const isActive = lb.short === activeNuclearShortProv;
                        return (
                          <text
                            key={lb.code}
                            x={lb.x + (lb.short === '海南' ? 6 : 0)}
                            y={lb.y + (lb.short === '海南' ? 5 : 0)}
                            textAnchor="middle"
                            className={isActive ? 'gd-nuc-prov-label active' : 'gd-nuc-prov-label'}
                          >
                            {lb.short}
                          </text>
                        );
                      })}
                  </g>

                  {/* 16 座沿海在运核电基地点位 */}
                  <g className="gd-nuc-markers">
                    {projected.nucPoints.map((pt) => {
                      const isSel = pt.base.base_id === selectedNuclearId;
                      const isHov = pt.base.base_id === hoverNuclearId;
                      const isSameProv = pt.shortProv === activeNuclearShortProv;
                      const active = isSel || isHov;
                      return (
                        <g
                          key={pt.base.base_id}
                          transform={`translate(${pt.x.toFixed(1)}, ${pt.y.toFixed(1)})`}
                          className="gd-nuc-marker"
                          onMouseEnter={() => setHoverNuclearId(pt.base.base_id)}
                          onClick={() => onSelectNuclear?.(pt.base.base_id)}
                        >
                          {active && (
                            <circle
                              r={pt.r + 4.5}
                              fill="rgba(22, 93, 255, 0.16)"
                              stroke="#165dff"
                              strokeWidth={1.1}
                            />
                          )}
                          <circle
                            r={active ? pt.r + 1.1 : pt.r}
                            fill={active ? '#165dff' : isSameProv ? '#4f46e5' : '#6366f1'}
                            fillOpacity={active ? 1 : isSameProv ? 0.92 : 0.78}
                            stroke="#ffffff"
                            strokeWidth={active ? 2 : 1.4}
                          />
                        </g>
                      );
                    })}
                  </g>

                  {/* 当前选中 / 悬停核电基地标注 */}
                  {activeNucPoint && (() => {
                    const labelText = `${activeNucPoint.base.name.replace('核电基地', '').replace('核电', '')} ${activeNucPoint.base.installed_gw.toFixed(1)}GW`;
                    const placeLeft = activeNucPoint.x > width - 190;
                    const tx = placeLeft ? activeNucPoint.x - activeNucPoint.r - 8 : activeNucPoint.x + activeNucPoint.r + 8;
                    return (
                      <g pointerEvents="none">
                        <text
                          x={tx}
                          y={activeNucPoint.y + 3.5}
                          textAnchor={placeLeft ? 'end' : 'start'}
                          className="gd-nuc-active-callout"
                        >
                          {labelText}
                        </text>
                      </g>
                    );
                  })()}
                </>
              )}

              {/* 南海诸岛插图框 */}
              <g>
                <rect
                  x={inset.x}
                  y={inset.y}
                  width={inset.w}
                  height={inset.h}
                  rx={4}
                  fill="#fafcff"
                  stroke="#cfd8e6"
                  strokeWidth={0.9}
                />
                <g clipPath={`url(#demScs_${uid})`}>
                  {geo.scsPaths.map((p) => (
                    <path key={p.code} d={p.d} fill="#eef2f8" stroke="#cbd5e1" strokeWidth={0.6} />
                  ))}
                  {geo.scsDashPath && (
                    <path d={geo.scsDashPath} fill="none" stroke="#94a3b8" strokeWidth={0.8} strokeDasharray="3 2" />
                  )}
                </g>
                <text x={inset.x + inset.w / 2} y={inset.y + inset.h - 4} textAnchor="middle" fontSize={8.5} fill="#64748b">
                  南海诸岛
                </text>
              </g>
            </svg>
          ) : (
            <div className="gd-dem-loading">正在加载中国地图…</div>
          )}

          {/* 图例条 */}
          <div className="gd-dem-legend">
            {mode === 'hydro' ? (
              <>
                {layer === 'anomaly' && (
                  <>
                    <span><i style={{ background: '#dc2626' }} />特枯 ≤-35%</span>
                    <span><i style={{ background: '#f97316' }} />偏枯 -15%</span>
                    <span><i style={{ background: '#38bdf8' }} />平水</span>
                    <span><i style={{ background: '#10b981' }} />偏丰 +12%</span>
                    <span><i style={{ background: '#047857' }} />强丰 ≥+35%</span>
                  </>
                )}
                {layer === 'forcing' && (
                  <>
                    <span><i style={{ background: '#e2e8f0' }} />无降水</span>
                    <span><i style={{ background: '#bae6fd' }} />小雨 &lt;5mm</span>
                    <span><i style={{ background: '#38bdf8' }} />中雨 5-15</span>
                    <span><i style={{ background: '#0284c7' }} />大雨 15-35</span>
                    <span><i style={{ background: '#4f46e5' }} />暴雨 ≥35mm</span>
                  </>
                )}
                {layer === 'alert' && (
                  <>
                    <span><i style={{ background: '#dc2626' }} />强降水预警 ({alertSummary.storm.length})</span>
                    <span><i style={{ background: '#0284c7' }} />冰封/防凌 ({alertSummary.ice.length})</span>
                    <span><i style={{ background: '#f59e0b' }} />偏枯/特枯 ({alertSummary.dry.length})</span>
                    <span><i style={{ background: '#e2e8f0' }} />正常</span>
                  </>
                )}
                <span className="gd-dem-legend-dag">- -▸ 河网流向</span>
              </>
            ) : (
              <>
                <span><i className="is-dot sm" style={{ background: '#6366f1' }} />&lt;3 GW</span>
                <span><i className="is-dot md" style={{ background: '#4f46e5' }} />3–5.5 GW</span>
                <span><i className="is-dot lg" style={{ background: '#165dff' }} />≥5.5 GW</span>
                <span><i style={{ background: '#dbeafe', border: '1px solid #93c5fd' }} />核电省份</span>
              </>
            )}
          </div>
        </div>

        {/* 右：选中流域 / 核电基地详情面板 */}
        {mode === 'hydro' && activeBasin && (
          <aside className="gd-dem-inspector">
            {layer === 'alert' && (
              <div className="gd-dem-alert-bar" aria-label="当前流域水情预警清单">
                {alertSummary.all.length > 0 ? (
                  alertSummary.all.map((ab) => {
                    const kind = classifyBasinAlert(ab);
                    const isSel = ab.basin_id === activeBasin.basin_id;
                    return (
                      <button
                        key={ab.basin_id}
                        type="button"
                        className={`gd-dem-alert-chip kind-${kind}${isSel ? ' active' : ''}`}
                        onClick={() => onSelectBasin(ab.basin_id)}
                      >
                        <em>{alertLabelForBasin(ab)}</em>
                        <span>{ab.name}</span>
                      </button>
                    );
                  })
                ) : (
                  <span className="gd-dem-alert-empty">当前无流域水情预警</span>
                )}
              </div>
            )}

            <div className="gd-dem-ins-head">
              <div>
                <div className="gd-dem-ins-title-row">
                  <h4>{activeBasin.name}</h4>
                  <span className={`gd-hydro-tag ${activeTone}`}>
                    {activeBasin.status} {formatSignedNumber(activeBasin.anomaly_pct, 1)}%
                  </span>
                  {isStormAlertBasin(activeBasin) && (
                    <span className="gd-storm-tag">强降水</span>
                  )}
                  {activeBasin.ice_regime && activeBasin.ice_regime !== 'none' && (() => {
                    const isJam = activeBasin.ice_regime === 'ice_jam';
                    const iceLabel = activeBasin.ice_regime_label || (isJam ? '凌汛期' : '冰封期');
                    const peakPct = activeBasin.ice_peak_cap_pct ?? (isJam ? 78 : 88);
                    const rorPct = activeBasin.ice_small_ror_pct ?? (isJam ? 55 : 28);
                    return (
                      <span
                        className={`gd-ice-tag has-tip${isJam ? ' jam' : ''}`}
                        tabIndex={0}
                        aria-describedby={`gd-basin-ice-tip-${uid}`}
                      >
                        {iceLabel}
                        <i className="gd-info-dot" aria-hidden="true">?</i>
                        <span id={`gd-basin-ice-tip-${uid}`} className="gd-hn-tip gd-ice-tip" role="tooltip">
                          <span className="gd-hn-tip-head">
                            <strong>{activeBasin.name} · {iceLabel}</strong>
                            <em>{isJam ? '防凌控泄' : '冰下发电'}</em>
                          </span>
                          <span className="gd-hn-tip-desc">
                            {isJam
                              ? '处于封河/开河防凌窗口，梯级大坝控泄平抑流量波动以防下游冰凌卡塞。'
                              : '河面冬季封冻，断面径流为冰盖下过流；大型调节水库通过深水口照常冰下发电，中小径流水电因结冰降载。'}
                          </span>
                          <span className="gd-hn-tip-rows">
                            <span><b>主力大库（冰下取水）</b><em>正常发电 · 调峰 ×{peakPct}%</em></span>
                            <span><b>中小径流水电</b><em>结冰受限 · 约 ×{rorPct}%</em></span>
                            {activeBasin.temp_mean_c != null && Number.isFinite(activeBasin.temp_mean_c) && (
                              <span><b>流域近期气温</b><em>{activeBasin.temp_mean_c.toFixed(1)} °C</em></span>
                            )}
                          </span>
                          <span className="gd-hn-tip-foot">「{activeBasin.status}」为相对当月常年同期均值的比较。</span>
                        </span>
                      </span>
                    );
                  })()}
                </div>
                <p className="gd-dem-ins-sub">
                  {activeBasin.region_label} · 区间集水 {fmtAreaWan(activeBasin.excl_area_km2)}
                  {activeBasin.total_up_area_km2 &&
                  activeBasin.excl_area_km2 &&
                  activeBasin.total_up_area_km2 > activeBasin.excl_area_km2 * 1.05
                    ? `（含上游总计 ${fmtAreaWan(activeBasin.total_up_area_km2)}）`
                    : ''}
                </p>
              </div>
            </div>

            {/* 4 项实时物理指标 */}
            <div className="gd-dem-kpis">
              <div className="gd-dem-kpi">
                <span>断面流量</span>
                <strong>{fmtFlow(activeBasin.discharge_m3s)} <small>m³/s</small></strong>
                <em>常年 {fmtFlow(activeBasin.clim_m3s)} m³/s</em>
              </div>
              <div className="gd-dem-kpi">
                <span>未来 72h 降水量</span>
                <strong>{activeForcing.toFixed(1)} <small>mm</small></strong>
                <em>
                  降雨 {(activeBasin.rain_72h_mm ?? 0).toFixed(1)} · 融雪 {(activeBasin.snowmelt_72h_mm ?? 0).toFixed(1)}
                </em>
              </div>
              <div className="gd-dem-kpi">
                <span>土壤湿 / 积雪</span>
                <strong>{(activeBasin.soil_wetness_pct ?? activeBasin.wetness_pct).toFixed(0)}<small>%</small></strong>
                <em>积雪 SWE {(activeBasin.swe_mm ?? 0).toFixed(1)} mm</em>
              </div>
              <div className="gd-dem-kpi">
                <span>主力梯级 &amp; 兴利库容</span>
                <strong>{activeBasin.major_installed_gw.toFixed(1)} <small>GW</small></strong>
                <em>
                  {activeBasin.major_station_count} 座梯级 · 库容 {(activeBasin.reg_storage_100m3 ?? 0).toFixed(0)} 亿m³
                </em>
              </div>
            </div>

            {/* 72h 演进洪水波曲线（含常年虚线基准） */}
            {hydroSpark && (
              <div className="gd-dem-spark-box">
                <div className="gd-dem-hypso-head">
                  <span>未来 72h 径流过程线</span>
                  <span>
                    洪峰 <b>{fmtFlow(hydroSpark.pkVal)} m³/s</b>
                    {(activeBasin.storm_delta_pct ?? 0) >= 8 && (
                      <em className="gd-dem-surge"> (+{(activeBasin.storm_delta_pct ?? 0).toFixed(0)}%)</em>
                    )}
                  </span>
                </div>
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="gd-dem-spark-svg" aria-label="72小时流域径流演进曲线">
                  <path d={hydroSpark.area} fill="rgba(14, 165, 233, 0.18)" />
                  <line
                    x1="0"
                    x2="100"
                    y1={hydroSpark.climY}
                    y2={hydroSpark.climY}
                    stroke="#94a3b8"
                    strokeWidth="1"
                    strokeDasharray="3 2"
                    vectorEffect="non-scaling-stroke"
                  />
                  <path
                    d={hydroSpark.line}
                    fill="none"
                    stroke="#0284c7"
                    strokeWidth="2"
                    vectorEffect="non-scaling-stroke"
                    strokeLinecap="round"
                  />
                  <circle cx={hydroSpark.pkX} cy={hydroSpark.pkY} r="2.2" fill="#0369a1" />
                </svg>
                <div className="gd-dem-spark-foot">
                  <span>现在</span>
                  <span>— 十年同期均值 ({fmtFlow(activeBasin.clim_m3s)} m³/s)</span>
                  <span>+72h</span>
                </div>
              </div>
            )}

            {/* 河网上下游拓扑联接 */}
            {((activeBasin.upstream_basin_ids && activeBasin.upstream_basin_ids.length > 0) ||
              activeBasin.downstream_basin_id) && (
              <div className="gd-dem-dag-chips">
                {activeBasin.upstream_basin_ids && activeBasin.upstream_basin_ids.length > 0 && (
                  <span>
                    承接上游：
                    {activeBasin.upstream_basin_ids.map((uidItem) => {
                      const up = basinById.get(uidItem);
                      return (
                        <button key={uidItem} type="button" onClick={() => onSelectBasin(uidItem)}>
                          {up?.name || uidItem}
                        </button>
                      );
                    })}
                  </span>
                )}
                {activeBasin.downstream_basin_id && (
                  <span>
                    汇入下游：
                    <button type="button" onClick={() => onSelectBasin(activeBasin.downstream_basin_id!)}>
                      {basinById.get(activeBasin.downstream_basin_id)?.name || activeBasin.downstream_basin_id}
                    </button>
                  </span>
                )}
              </div>
            )}
          </aside>
        )}

        {mode === 'nuclear' && activeNuclear && (
          <aside className="gd-dem-inspector">
            <div className="gd-dem-ins-head">
              <div>
                <div className="gd-dem-ins-title-row">
                  <h4>{activeNuclear.name}</h4>
                  <span className="gd-nuc-units">{activeNuclearShortProv}</span>
                </div>
                <p className="gd-dem-ins-sub">
                  {activeNuclear.reactor_tech} · {activeNuclear.units} 台在运机组
                </p>
              </div>
            </div>

            <div className="gd-dem-kpis">
              <div className="gd-dem-kpi">
                <span>单基地装机</span>
                <strong>{activeNuclear.installed_gw.toFixed(2)} <small>GW</small></strong>
                <em>{activeNuclear.units} 台机组</em>
              </div>
              <div className="gd-dem-kpi">
                <span>当月可用出力</span>
                <strong>
                  {((activeNuclear.installed_gw * (activeNuclear.avail_pct || nuclearSeasonalAvailPct)) / 100).toFixed(2)}{' '}
                  <small>GW</small>
                </strong>
                <em>季节可用率 {(activeNuclear.avail_pct || nuclearSeasonalAvailPct).toFixed(0)}%</em>
              </div>
              <div className="gd-dem-kpi">
                <span>{activeNuclearShortProv}核电合计</span>
                <strong>{(activeNuclearProvInfo?.gw ?? activeNuclear.installed_gw).toFixed(1)} <small>GW</small></strong>
                <em>
                  {activeNuclearProvInfo?.bases.length ?? 1} 基地 · 占全国{' '}
                  {nationalNuclearGw > 0
                    ? (((activeNuclearProvInfo?.gw ?? activeNuclear.installed_gw) / nationalNuclearGw) * 100).toFixed(0)
                    : 0}
                  %
                </em>
              </div>
              <div className="gd-dem-kpi">
                <span>全国在运核电</span>
                <strong>{nationalNuclearGw.toFixed(1)} <small>GW</small></strong>
                <em>可用约 {((nationalNuclearGw * nuclearSeasonalAvailPct) / 100).toFixed(1)} GW</em>
              </div>
            </div>

            {/* 同省核电基地切换列表 */}
            {activeNuclearProvInfo && activeNuclearProvInfo.bases.length > 0 && (
              <div className="gd-nuc-base-box">
                <div className="gd-dem-hypso-head">
                  <span>{activeNuclearShortProv}在运基地</span>
                  <span>
                    共 <b>{activeNuclearProvInfo.units}</b> 台
                  </span>
                </div>
                <div className="gd-nuc-base-list">
                  {activeNuclearProvInfo.bases.map((b) => {
                    const isSel = b.base_id === activeNuclear.base_id;
                    return (
                      <button
                        key={b.base_id}
                        type="button"
                        className={`gd-nuc-base-row${isSel ? ' active' : ''}`}
                        onClick={() => onSelectNuclear?.(b.base_id)}
                      >
                        <span className="gd-nuc-base-name">
                          <strong>{b.name}</strong>
                          <small>{b.reactor_tech}</small>
                        </span>
                        <span className="gd-nuc-base-val">
                          <b>{b.installed_gw.toFixed(2)} GW</b>
                          <em>{b.units} 台</em>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* 全年核电季节可用率走势 */}
            <div className="gd-dem-spark-box">
              <div className="gd-dem-hypso-head">
                <span>月度季节可用率</span>
                <span>
                  当月 <b>{nuclearSeasonalAvailPct.toFixed(0)}%</b>
                </span>
              </div>
              <div className="gd-nuc-season-bars" aria-label="1至12月核电季节可用率">
                {NUCLEAR_MONTHLY_AVAIL.map((pct, idx) => {
                  const isCur = idx === activeMonthIdx;
                  const hPct = Math.max(24, Math.round(((pct - 78) / 20) * 100));
                  return (
                    <span
                      key={idx}
                      className={`gd-nuc-season-col${isCur ? ' active' : ''}`}
                      title={`${idx + 1}月：${pct}%`}
                    >
                      <i style={{ height: `${hPct}%` }} />
                      <em>{idx + 1}</em>
                    </span>
                  );
                })}
              </div>
            </div>
          </aside>
        )}
      </div>
    </div>
  );
}
