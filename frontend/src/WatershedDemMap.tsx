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

type LayerMode = 'anomaly' | 'forcing' | 'elevation';

const ELEV_BAND_META = [
  { label: '<1.5km 河谷低山', color: '#34d399' },
  { label: '1.5–3km 峡谷中山', color: '#fbbf24' },
  { label: '3–4.5km 高原雪带', color: '#60a5fa' },
  { label: '>4.5km 极高寒冰川', color: '#6366f1' },
] as const;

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

function colorForElevation(elevM: number): string {
  if (elevM < 600) return '#6ee7b7';
  if (elevM < 1300) return '#a7f3d0';
  if (elevM < 2400) return '#fde68a';
  if (elevM < 3500) return '#93c5fd';
  if (elevM < 4400) return '#60a5fa';
  return '#6366f1';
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
  basins,
  selectedBasinId,
  onSelectBasin,
  onDrillBasin,
}: {
  basins: HydroBasinDemItem[];
  selectedBasinId: string;
  onSelectBasin: (basinId: string) => void;
  onDrillBasin: (basinId: string) => void;
  hydroSource?: string;
  l6Count?: number;
  zoneCount?: number;
}) {
  const uid = useId().replace(/:/g, '');
  const [shapes, setShapes] = useState<ChinaShapeCollection | null>(() => getCachedProvinceShapes());
  const [layer, setLayer] = useState<LayerMode>('anomaly');
  const [hoverId, setHoverId] = useState<string | null>(null);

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

  const activeBasin = useMemo(() => {
    const targetId = hoverId || selectedBasinId;
    return basinById.get(targetId) || basins[0] || null;
  }, [hoverId, selectedBasinId, basinById, basins]);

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
    return { polys, dagEdges };
  }, [geo, basins]);

  const hydroSpark = useMemo(() => {
    if (!activeBasin) return null;
    const arr = activeBasin.hourly_q_m3s && activeBasin.hourly_q_m3s.length >= 2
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
      minVal: Math.min(...arr),
      maxVal: Math.max(...arr),
    };
  }, [activeBasin]);

  const fillForBasin = (b: HydroBasinDemItem): string => {
    if (layer === 'forcing') return colorForForcing((b.rain_72h_mm ?? 0) + (b.snowmelt_72h_mm ?? 0));
    if (layer === 'elevation') return colorForElevation(b.elev_mean_m ?? 1000);
    return colorForAnomaly(b.anomaly_pct);
  };

  const activeTone =
    activeBasin?.status === '偏丰'
      ? 'wet'
      : activeBasin?.status === '偏枯' || activeBasin?.status === '特枯'
      ? 'dry'
      : 'normal';

  const activeForcing = (activeBasin?.rain_72h_mm ?? 0) + (activeBasin?.snowmelt_72h_mm ?? 0);
  const activeBands = activeBasin?.elev_bands && activeBasin.elev_bands.length === 4
    ? activeBasin.elev_bands
    : [1, 0, 0, 0];

  return (
    <div className="gd-dem-wrap">
      <div className="gd-dem-toolbar">
        <div className="gd-dem-meta">
          <span className="gd-dem-badge">流域水情交互地图</span>
        </div>
        <div className="gd-dem-tabs" role="tablist" aria-label="流域地图着色图层">
          {(
            [
              ['anomaly', '水情距平 %'],
              ['forcing', '72h 雨雪强迫'],
              ['elevation', '高程分布'],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              role="tab"
              aria-selected={layer === k}
              className={layer === k ? 'active' : ''}
              onClick={() => setLayer(k)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="gd-dem-body">
        {/* 左：真实 90m-DEM 18 大水电流域多边形地图 */}
        <div className="gd-dem-canvas" onMouseLeave={() => setHoverId(null)}>
          {geo && projected ? (
            <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="全国 18 大水电流域水情地图">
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

              {/* 全国省级底图（浅灰轮廓） */}
              <g className="gd-dem-base">
                {geo.mainPaths.map((p) => (
                  <path
                    key={p.code}
                    d={p.d}
                    fill="#f4f6fa"
                    stroke="#dce3ee"
                    strokeWidth={0.75}
                    strokeLinejoin="round"
                  />
                ))}
              </g>

              {/* 18 大流域真实 HydroBASINS Level-6 外轮廓多边形 */}
              <g className="gd-dem-basins">
                {projected.polys.map(({ basin, d }) => {
                  if (!d) return null;
                  const isSel = basin.basin_id === selectedBasinId;
                  const isHov = basin.basin_id === hoverId;
                  const fill = fillForBasin(basin);
                  return (
                    <path
                      key={basin.basin_id}
                      d={d}
                      fill={fill}
                      fillOpacity={isHov || isSel ? 0.88 : 0.68}
                      stroke={isSel ? '#0f172a' : isHov ? '#165dff' : '#ffffff'}
                      strokeWidth={isSel ? 2.0 : isHov ? 1.6 : 1.0}
                      strokeLinejoin="round"
                      className="gd-dem-poly"
                      onMouseEnter={() => setHoverId(basin.basin_id)}
                      onClick={() => onSelectBasin(basin.basin_id)}
                    />
                  );
                })}
              </g>

              {/* 上下游河网 DAG 演进箭头（金沙江/雅砻江/大渡河/乌江 → 三峡，红水河 → 珠江） */}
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
                      strokeOpacity={0.55}
                      strokeWidth={1.3}
                      strokeDasharray="3 2.5"
                      markerEnd={`url(#dagArrow_${uid})`}
                    />
                  );
                })}
              </g>

              {/* 重点大流域紧凑地名注记 */}
              <g className="gd-dem-labels" pointerEvents="none">
                {projected.polys.map(({ basin, cx, cy }) => {
                  const isSel = basin.basin_id === (hoverId || selectedBasinId);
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
                        r={isSel ? 3.4 : 2.1}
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
            <div className="gd-dem-loading">正在加载流域底图…</div>
          )}

          {/* 图例条 */}
          <div className="gd-dem-legend">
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
                <span><i style={{ background: '#e2e8f0' }} />无雨雪</span>
                <span><i style={{ background: '#bae6fd' }} />小雨 &lt;5mm</span>
                <span><i style={{ background: '#38bdf8' }} />中雨 5-15</span>
                <span><i style={{ background: '#0284c7' }} />大雨 15-35</span>
                <span><i style={{ background: '#4f46e5' }} />暴雨 ≥35mm</span>
              </>
            )}
            {layer === 'elevation' && (
              <>
                <span><i style={{ background: '#6ee7b7' }} />&lt;600m</span>
                <span><i style={{ background: '#fde68a' }} />1.3–2.4km</span>
                <span><i style={{ background: '#93c5fd' }} />2.4–3.5km</span>
                <span><i style={{ background: '#6366f1' }} />&gt;4.4km 雪源</span>
              </>
            )}
            <span className="gd-dem-legend-dag">- -▸ 河网演进方向</span>
          </div>
        </div>

        {/* 右：选中流域 90m-DEM 高程带 + 72h 暴雨/融雪洪水波诊断卡 */}
        {activeBasin && (
          <aside className="gd-dem-inspector">
            <div className="gd-dem-ins-head">
              <div>
                <div className="gd-dem-ins-title-row">
                  <h4>{activeBasin.name}</h4>
                  <span className={`gd-hydro-tag ${activeTone}`}>
                    {activeBasin.status} {formatSignedNumber(activeBasin.anomaly_pct, 1)}%
                  </span>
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
                  {activeBasin.total_up_area_km2 && activeBasin.excl_area_km2 && activeBasin.total_up_area_km2 > activeBasin.excl_area_km2 * 1.05
                    ? `（含上游总计 ${fmtAreaWan(activeBasin.total_up_area_km2)}）`
                    : ''}
                </p>
              </div>
              <button
                type="button"
                className="gd-dem-drill-btn"
                onClick={() => onDrillBasin(activeBasin.basin_id)}
              >
                下钻电网 ▸
              </button>
            </div>

            {/* 4 项实时物理指标 */}
            <div className="gd-dem-kpis">
              <div className="gd-dem-kpi">
                <span>断面流量</span>
                <strong>{fmtFlow(activeBasin.discharge_m3s)} <small>m³/s</small></strong>
                <em>常年 {fmtFlow(activeBasin.clim_m3s)} m³/s</em>
              </div>
              <div className="gd-dem-kpi">
                <span>未来 72h 流域雨雪</span>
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

            {/* 四高程带面积分布 */}
            <div className="gd-dem-hypso">
              <div className="gd-dem-hypso-head">
                <span>高程带分布</span>
                <span>
                  均海拔 <b>{Math.round(activeBasin.elev_mean_m ?? 0)} m</b> · 汇流滞时 <b>{(activeBasin.routing_lag_hours ?? 18).toFixed(0)}h</b>
                </span>
              </div>
              <div className="gd-dem-hypso-bar">
                {activeBands.map((share, idx) =>
                  share > 0.005 ? (
                    <span
                      key={idx}
                      style={{
                        width: `${(share * 100).toFixed(1)}%`,
                        background: ELEV_BAND_META[idx].color,
                      }}
                      title={`${ELEV_BAND_META[idx].label}: ${(share * 100).toFixed(1)}%`}
                    />
                  ) : null,
                )}
              </div>
              <div className="gd-dem-hypso-legend">
                {activeBands.map((share, idx) =>
                  share > 0.01 ? (
                    <span key={idx}>
                      <i style={{ background: ELEV_BAND_META[idx].color }} />
                      {ELEV_BAND_META[idx].label.split(' ')[0]} <b>{(share * 100).toFixed(0)}%</b>
                    </span>
                  ) : null,
                )}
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

            {/* 河网上下游拓扑联接提示 */}
            {((activeBasin.upstream_basin_ids && activeBasin.upstream_basin_ids.length > 0) || activeBasin.downstream_basin_id) && (
              <div className="gd-dem-dag-chips">
                {activeBasin.upstream_basin_ids && activeBasin.upstream_basin_ids.length > 0 && (
                  <span>
                    承接上游：
                    {activeBasin.upstream_basin_ids.map((uidItem) => {
                      const up = basinById.get(uidItem);
                      return (
                        <button
                          key={uidItem}
                          type="button"
                          onClick={() => onSelectBasin(uidItem)}
                        >
                          {up?.name || uidItem}
                        </button>
                      );
                    })}
                  </span>
                )}
                {activeBasin.downstream_basin_id && (
                  <span>
                    汇入下游：
                    <button
                      type="button"
                      onClick={() => onSelectBasin(activeBasin.downstream_basin_id!)}
                    >
                      {basinById.get(activeBasin.downstream_basin_id)?.name || activeBasin.downstream_basin_id}
                    </button>
                  </span>
                )}
              </div>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}
