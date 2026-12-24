import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from 'react';
import './china-map-base.css';
import {
  buildChinaMapGeometry,
  CHINA_PALETTES,
  colorForValue,
  getCachedProvinceShapes,
  loadProvinceShapes,
  NO_DATA_FILL,
  type ChinaPaletteKey,
  type ChinaShapeCollection,
} from './chinaMapGeo';
import { fetchJson } from './net';

export type OutlookCatalogPoint = {
  id: string;
  short_name: string;
  province: string;
  city: string;
  type: 'wind' | 'solar';
  latitude: number;
  longitude: number;
  capacity_kw: number;
};

export type ProvincePowerPoint = {
  time: string;
  p50_kw: number;
  wind_kw: number;
  solar_kw: number;
  ramp_kw: number;
  confidence: number;
};

export type ProvinceForecast = {
  province: string;
  region: string;
  station_count: number;
  capacity_kw: number;
  wind_capacity_kw: number;
  solar_capacity_kw: number;
  series: ProvincePowerPoint[];
};

type StationPopup = {
  id: string;
  vx: number;
  vy: number;
  name: string;
  province: string;
  city: string;
  type: 'wind' | 'solar';
  capacity_mw: number;
};

type StationForecast = {
  current?: { time?: string; power_kw?: number | null; wind_speed?: number | null; radiation?: number | null };
  hourly?: Array<{ time: string; power_kw?: number | null }>;
};

type ProjectedStation = OutlookCatalogPoint & {
  vx: number;
  vy: number;
  capMw: number;
};

type ViewTransform = { zoom: number; panX: number; panY: number };

const LOGICAL_W = 760;
const LOGICAL_H = 500;
const SCS_INSET = { x: 642, y: 348, w: 106, h: 138 };

const mw = (value: number | undefined | null, d = 1) => (value == null ? '—' : (value / 1000).toFixed(d));
const gwOrMw = (kw: number | undefined | null) => {
  if (kw == null) return '—';
  const m = kw / 1000;
  if (Math.abs(m) >= 1000) return `${(m / 1000).toFixed(2)} GW`;
  return `${m.toFixed(1)} MW`;
};
const signedGwOrMw = (kw: number | undefined | null) => {
  if (kw == null) return '—';
  const prefix = kw >= 0 ? '+' : '-';
  return `${prefix}${gwOrMw(Math.abs(kw))}`;
};
const timeLabel = (value: string | undefined) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', {
        month: 'numeric',
        day: 'numeric',
        hour: '2-digit',
        hour12: false,
        timeZone: 'Asia/Shanghai',
      }).format(new Date(value))
    : '—';
const shortHour = (value: string | undefined) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }).format(
        new Date(value),
      )
    : '—';
const shortDate = (value: string | undefined) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', timeZone: 'Asia/Shanghai' }).format(
        new Date(value),
      )
    : '—';

const regionForProvince = (province: string) =>
  province.includes('新疆') ||
  province.includes('西藏') ||
  province.includes('青海') ||
  province.includes('甘肃') ||
  province.includes('宁夏') ||
  province.includes('陕西') ||
  province.includes('内蒙古')
    ? '西北'
    : province.includes('北京') ||
        province.includes('天津') ||
        province.includes('河北') ||
        province.includes('山西') ||
        province.includes('山东')
      ? '华北'
      : province.includes('辽宁') || province.includes('吉林') || province.includes('黑龙江')
        ? '东北'
        : province.includes('江苏') ||
            province.includes('浙江') ||
            province.includes('上海') ||
            province.includes('安徽') ||
            province.includes('福建') ||
            province.includes('江西')
          ? '华东'
          : province.includes('河南') || province.includes('湖北') || province.includes('湖南')
            ? '华中'
            : province.includes('广东') ||
                province.includes('广西') ||
                province.includes('海南') ||
                province.includes('香港') ||
                province.includes('澳门') ||
                province.includes('台湾')
              ? '华南'
              : province.includes('四川') ||
                  province.includes('重庆') ||
                  province.includes('贵州') ||
                  province.includes('云南')
                ? '西南'
                : '其他';

function findNowIndex(hourly: Array<{ time: string }>, currentTime?: string): number {
  if (!hourly.length) return 0;
  if (currentTime) {
    const exact = hourly.findIndex((item) => item.time >= currentTime);
    if (exact >= 0) return exact;
  }
  const nowMs = Date.now();
  const idx = hourly.findIndex((item) => Date.parse(item.time) >= nowMs - 3600_000);
  return idx >= 0 ? idx : 0;
}

function StationDetailChart({
  hourly,
  range,
  currentTime,
}: {
  hourly: Array<{ time: string; power_kw?: number | null }>;
  range: 'day' | 'week' | 'fortnight';
  currentTime?: string;
}) {
  const nowIdx = findNowIndex(hourly, currentTime);
  const sliced = range === 'fortnight' ? hourly : hourly.slice(nowIdx, nowIdx + (range === 'week' ? 168 : 24));
  const points = sliced.filter((item): item is { time: string; power_kw: number } => typeof item.power_kw === 'number');
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  if (points.length < 2) return <div className="outlook-site-detail-empty">暂无可用预测曲线</div>;
  const values = points.map((item) => item.power_kw);
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 1);
  const valueRange = Math.max(max - min, 1);
  const coords = values.map((value, index) => [
    (index / (values.length - 1)) * 100,
    88 - ((value - min) / valueRange) * 70,
  ]);
  const line = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  const area = `M0,88 ${coords.map(([x, y]) => `L${x.toFixed(1)},${y.toFixed(1)}`).join(' ')} L100,88 Z`;
  const hover = hoverIndex == null ? null : points[Math.min(hoverIndex, points.length - 1)];
  const hoverX = hoverIndex == null ? 0 : (hoverIndex / (points.length - 1)) * 100;
  const nowX =
    range === 'fortnight' && currentTime
      ? (() => {
          const idx = points.findIndex((p) => p.time >= currentTime);
          return idx > 0 && idx < points.length - 1 ? (idx / (points.length - 1)) * 100 : null;
        })()
      : null;
  const tick = (item: { time: string } | undefined) => (range === 'day' ? shortHour(item?.time) : shortDate(item?.time));

  return (
    <div className="outlook-site-detail-chart">
      <div className="outlook-site-detail-chart-body">
        <div className="outlook-site-detail-axis">
          <span>{mw(max)} MW</span>
          <span>{mw((max + min) / 2)} MW</span>
          <span>{mw(min)} MW</span>
        </div>
        <div className="outlook-site-detail-plot">
          <svg
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            aria-label={
              range === 'fortnight'
                ? '场站近14天功率预测曲线'
                : range === 'week'
                  ? '场站未来7天功率预测曲线'
                  : '场站未来24小时功率预测曲线'
            }
            onMouseMove={(event) => {
              const rect = event.currentTarget.getBoundingClientRect();
              setHoverIndex(
                Math.max(0, Math.min(points.length - 1, Math.round(((event.clientX - rect.left) / rect.width) * (points.length - 1)))),
              );
            }}
            onMouseLeave={() => setHoverIndex(null)}
          >
            <path d="M0 18H100M0 53H100M0 88H100" stroke="#e5e6eb" vectorEffect="non-scaling-stroke" />
            <path d={area} fill="rgba(22, 93, 255, 0.1)" />
            {nowX != null && (
              <line x1={nowX} x2={nowX} y1="8" y2="92" stroke="#86909c" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />
            )}
            <polyline
              points={line}
              fill="none"
              stroke="#165dff"
              strokeWidth="2.2"
              vectorEffect="non-scaling-stroke"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            {hover && (
              <>
                <line x1={hoverX} x2={hoverX} y1="8" y2="92" stroke="#165dff" strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
                <circle
                  cx={hoverX}
                  cy={88 - ((hover.power_kw - min) / valueRange) * 70}
                  r="3"
                  fill="#fff"
                  stroke="#165dff"
                  strokeWidth="2"
                  vectorEffect="non-scaling-stroke"
                />
              </>
            )}
          </svg>
          {hover && (
            <div className="outlook-site-detail-tooltip" style={{ left: `clamp(0px,${hoverX}%,calc(100% - 88px))` }}>
              <strong>{timeLabel(hover.time)}</strong>
              <span>{mw(hover.power_kw)} MW</span>
            </div>
          )}
        </div>
      </div>
      <div className="outlook-site-detail-chart-labels">
        <span>{tick(points[0])}</span>
        <span>{tick(points[Math.floor(points.length / 2)])}</span>
        <span>{tick(points[points.length - 1])}</span>
      </div>
    </div>
  );
}

function clampTransform(t: ViewTransform): ViewTransform {
  const zoom = Math.max(1, Math.min(7, t.zoom));
  if (zoom <= 1.01) return { zoom: 1, panX: 0, panY: 0 };
  const minPanX = LOGICAL_W * (1 - zoom) - 40;
  const maxPanX = 40;
  const minPanY = LOGICAL_H * (1 - zoom) - 30;
  const maxPanY = 30;
  return {
    zoom,
    panX: Math.max(minPanX, Math.min(maxPanX, t.panX)),
    panY: Math.max(minPanY, Math.min(maxPanY, t.panY)),
  };
}

export default function PowerOutlookMap({
  catalogPoints,
  provinces,
  timeIndex,
  selectedRegion,
  onSelectRegion,
}: {
  catalogPoints: OutlookCatalogPoint[];
  provinces: ProvinceForecast[];
  timeIndex: number;
  selectedRegion: string;
  onSelectRegion: (region: string) => void;
}) {
  const uid = useId().replace(/:/g, '');
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const dragRef = useRef<{
    active: boolean;
    moved: boolean;
    startClientX: number;
    startClientY: number;
    startPanX: number;
    startPanY: number;
  } | null>(null);

  const [shapes, setShapes] = useState<ChinaShapeCollection | null>(() => getCachedProvinceShapes());
  const [mapError, setMapError] = useState('');
  const [stageSize, setStageSize] = useState<{ w: number; h: number }>({ w: 760, h: 500 });

  const [layerMode, setLayerMode] = useState<'power' | 'cf' | 'stations'>('power');
  const [siteType, setSiteType] = useState<'all' | 'wind' | 'solar'>('all');
  const [showStationsOverlay, setShowStationsOverlay] = useState(false);
  const [view, setView] = useState<ViewTransform>({ zoom: 1, panX: 0, panY: 0 });
  const [isDragging, setIsDragging] = useState(false);

  const [hoverProvCode, setHoverProvCode] = useState<string | null>(null);
  const [focusedProvCode, setFocusedProvCode] = useState<string | null>(null);
  const [hoverStation, setHoverStation] = useState<ProjectedStation | null>(null);

  const [sitePopup, setSitePopup] = useState<StationPopup | null>(null);
  const [siteDetail, setSiteDetail] = useState<StationForecast | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [forecastRange, setForecastRange] = useState<'day' | 'week' | 'fortnight'>('week');

  useEffect(() => {
    if (shapes) return;
    let alive = true;
    loadProvinceShapes()
      .then((data) => {
        if (alive) setShapes(data);
      })
      .catch((e) => {
        if (alive) setMapError(e instanceof Error ? e.message : '省界底图加载失败');
      });
    return () => {
      alive = false;
    };
  }, [shapes]);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const sync = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        setStageSize({ w: rect.width, h: rect.height });
      }
    };
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    return () => ro.disconnect();
  }, [shapes]);

  useEffect(() => () => detailAbortRef.current?.abort(), []);

  const geo = useMemo(() => {
    if (!shapes) return null;
    return buildChinaMapGeometry(shapes, LOGICAL_W, LOGICAL_H, SCS_INSET, 18, 14);
  }, [shapes]);

  // 省名 → 行政区划代码映射
  const nameToCode = useMemo(() => {
    const map = new Map<string, string>();
    if (!geo) return map;
    for (const p of geo.mainPaths) map.set(p.name, p.code);
    return map;
  }, [geo]);

  // 全量站点一次性按圆锥投影计算逻辑坐标，并按装机降序排列便于拾取与分层绘制
  const projectedStations = useMemo<ProjectedStation[]>(() => {
    if (!geo || !catalogPoints.length) return [];
    const out: ProjectedStation[] = [];
    for (const item of catalogPoints) {
      if (item.latitude < 17.8) continue;
      const pt = geo.mainProj([item.longitude, item.latitude]);
      if (!pt || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) continue;
      out.push({
        ...item,
        vx: pt[0],
        vy: pt[1],
        capMw: item.capacity_kw / 1000,
      });
    }
    out.sort((a, b) => b.capacity_kw - a.capacity_kw);
    return out;
  }, [geo, catalogPoints]);

  const visibleStations = useMemo(
    () => (siteType === 'all' ? projectedStations : projectedStations.filter((s) => s.type === siteType)),
    [projectedStations, siteType],
  );

  // 按省汇总场站统计（供无实时出力返回时降级以及提示栏展示）
  const catalogStatsByCode = useMemo(() => {
    const map = new Map<
      string,
      { count: number; windCount: number; solarCount: number; capacityKw: number; windKw: number; solarKw: number; topStations: ProjectedStation[] }
    >();
    for (const st of visibleStations) {
      const code = nameToCode.get(st.province);
      if (!code) continue;
      let rec = map.get(code);
      if (!rec) {
        rec = { count: 0, windCount: 0, solarCount: 0, capacityKw: 0, windKw: 0, solarKw: 0, topStations: [] };
        map.set(code, rec);
      }
      rec.count += 1;
      rec.capacityKw += st.capacity_kw;
      if (st.type === 'wind') {
        rec.windCount += 1;
        rec.windKw += st.capacity_kw;
      } else {
        rec.solarCount += 1;
        rec.solarKw += st.capacity_kw;
      }
      if (rec.topStations.length < 5) rec.topStations.push(st);
    }
    return map;
  }, [visibleStations, nameToCode]);

  // 当前时间步的逐省指标快照
  const provinceMetricMap = useMemo(() => {
    const map = new Map<
      string,
      {
        code: string;
        name: string;
        region: string;
        outputKw: number;
        windKw: number;
        solarKw: number;
        capacityKw: number;
        cfPct: number;
        rampKw: number;
        stationCount: number;
        metricValue: number | null;
      }
    >();

    for (const pf of provinces) {
      const code = nameToCode.get(pf.province);
      if (!code) continue;
      const pt = pf.series[Math.min(timeIndex, Math.max(0, pf.series.length - 1))];
      const nextPt = pf.series[Math.min(timeIndex + 1, Math.max(0, pf.series.length - 1))];
      const windOut = pt?.wind_kw ?? 0;
      const solarOut = pt?.solar_kw ?? 0;
      const outKw = siteType === 'wind' ? windOut : siteType === 'solar' ? solarOut : pt?.p50_kw ?? 0;
      const capKw =
        siteType === 'wind' ? pf.wind_capacity_kw : siteType === 'solar' ? pf.solar_capacity_kw : pf.capacity_kw;
      const cfPct = capKw > 1 ? Math.min(100, (outKw / capKw) * 100) : 0;
      const rampKw = nextPt ? nextPt.ramp_kw : pt?.ramp_kw ?? 0;

      const metricValue =
        layerMode === 'cf'
          ? capKw > 1
            ? cfPct
            : null
          : layerMode === 'power'
            ? capKw > 1
              ? outKw / 1000
              : null
            : (catalogStatsByCode.get(code)?.capacityKw ?? capKw) / 1000;

      map.set(code, {
        code,
        name: pf.province,
        region: pf.region,
        outputKw: outKw,
        windKw: windOut,
        solarKw: solarOut,
        capacityKw: capKw,
        cfPct,
        rampKw,
        stationCount: catalogStatsByCode.get(code)?.count ?? pf.station_count,
        metricValue,
      });
    }

    // 兼容旧后端（尚未返回 provinces 时自动用场站装机容量回退）
    if (map.size === 0 && geo) {
      for (const p of geo.mainPaths) {
        const stats = catalogStatsByCode.get(p.code);
        if (!stats) continue;
        map.set(p.code, {
          code: p.code,
          name: p.name,
          region: regionForProvince(p.name),
          outputKw: 0,
          windKw: 0,
          solarKw: 0,
          capacityKw: stats.capacityKw,
          cfPct: 0,
          rampKw: 0,
          stationCount: stats.count,
          metricValue: stats.capacityKw / 1000,
        });
      }
    }

    return map;
  }, [provinces, nameToCode, timeIndex, siteType, layerMode, catalogStatsByCode, geo]);

  const { minVal, maxVal, palette, unitLabel } = useMemo(() => {
    const vals = [...provinceMetricMap.values()]
      .map((item) => item.metricValue)
      .filter((v): v is number => v != null && Number.isFinite(v));
    const pal: ChinaPaletteKey = siteType === 'solar' ? 'amber' : siteType === 'wind' ? 'cyan' : 'blue';
    if (layerMode === 'cf') {
      const hi = Math.max(50, vals.length ? Math.ceil(Math.max(...vals) / 10) * 10 : 80);
      return { minVal: 0, maxVal: Math.min(100, hi), palette: pal, unitLabel: '%' };
    }
    const lo = vals.length ? Math.min(...vals) : 0;
    const hi = vals.length ? Math.max(...vals) : 100;
    return { minVal: lo, maxVal: Math.max(hi, lo + 1), palette: pal, unitLabel: 'MW' };
  }, [provinceMetricMap, siteType, layerMode]);

  // 计算 SVG preserveAspectRatio="xMidYMid meet" 对应的真实像素映射参数
  const fit = useMemo(() => {
    const s = Math.min(stageSize.w / LOGICAL_W, stageSize.h / LOGICAL_H);
    return {
      scale: s,
      offX: (stageSize.w - LOGICAL_W * s) / 2,
      offY: (stageSize.h - LOGICAL_H * s) / 2,
    };
  }, [stageSize]);

  const logicalToScreen = useCallback(
    (vx: number, vy: number, v: ViewTransform = view) => ({
      x: fit.offX + (vx * v.zoom + v.panX) * fit.scale,
      y: fit.offY + (vy * v.zoom + v.panY) * fit.scale,
    }),
    [fit, view],
  );

  const screenToLogical = useCallback(
    (sx: number, sy: number, v: ViewTransform = view) => ({
      vx: ((sx - fit.offX) / fit.scale - v.panX) / v.zoom,
      vy: ((sy - fit.offY) / fit.scale - v.panY) / v.zoom,
    }),
    [fit, view],
  );

  const zoomToBounds = useCallback((bounds: [[number, number], [number, number]], maxZoom = 4.2) => {
    const [[x0, y0], [x1, y1]] = bounds;
    const bw = Math.max(36, x1 - x0);
    const bh = Math.max(36, y1 - y0);
    const targetZoom = Math.max(1.4, Math.min(maxZoom, Math.min((LOGICAL_W * 0.66) / bw, (LOGICAL_H * 0.68) / bh)));
    const cx = (x0 + x1) / 2;
    const cy = (y0 + y1) / 2;
    setView(
      clampTransform({
        zoom: targetZoom,
        panX: LOGICAL_W / 2 - cx * targetZoom,
        panY: LOGICAL_H / 2 - cy * targetZoom,
      }),
    );
  }, []);

  const focusRegionView = useCallback(
    (regionName: string) => {
      if (!geo || !regionName) return;
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (const p of geo.mainPaths) {
        if (regionForProvince(p.name) !== regionName) continue;
        const [[x0, y0], [x1, y1]] = p.bounds;
        minX = Math.min(minX, x0);
        minY = Math.min(minY, y0);
        maxX = Math.max(maxX, x1);
        maxY = Math.max(maxY, y1);
      }
      if (Number.isFinite(minX)) {
        setFocusedProvCode(null);
        zoomToBounds(
          [
            [minX, minY],
            [maxX, maxY],
          ],
          2.6,
        );
      }
    },
    [geo, zoomToBounds],
  );

  const resetView = useCallback(() => {
    setView({ zoom: 1, panX: 0, panY: 0 });
    setFocusedProvCode(null);
  }, []);

  const stepZoom = useCallback((factor: number) => {
    setView((prev) => {
      const nextZoom = Math.max(1, Math.min(7, prev.zoom * factor));
      const ratio = nextZoom / prev.zoom;
      const cx = LOGICAL_W / 2;
      const cy = LOGICAL_H / 2;
      return clampTransform({
        zoom: nextZoom,
        panX: cx - (cx - prev.panX) * ratio,
        panY: cy - (cy - prev.panY) * ratio,
      });
    });
  }, []);

  const loadStationDetail = useCallback((stationId: string) => {
    detailAbortRef.current?.abort();
    const abort = new AbortController();
    detailAbortRef.current = abort;
    setSiteDetail(null);
    setDetailError('');
    setDetailLoading(true);
    fetchJson<StationForecast>(`/api/site-forecast?station_id=${encodeURIComponent(stationId)}&model=gfs`, {
      signal: abort.signal,
      timeout: 20000,
      retries: 2,
    })
      .then((value) => {
        if (!abort.signal.aborted) setSiteDetail(value);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setSiteDetail(null);
          setDetailError(e instanceof Error ? e.message : '预测暂不可用');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setDetailLoading(false);
      });
  }, []);

  const openStationPopup = useCallback(
    (st: ProjectedStation) => {
      setSitePopup({
        id: st.id,
        vx: st.vx,
        vy: st.vy,
        name: st.short_name || '未命名场站',
        province: st.province || '未标注省份',
        city: st.city || '',
        type: st.type,
        capacity_mw: st.capMw,
      });
      setForecastRange('week');
      loadStationDetail(st.id);
    },
    [loadStationDetail],
  );

  // High-DPI Canvas 渲染 17,836 座场站点阵（与 SVG 矢量省界共享精确投影与仿射变换）
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !geo) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cw = Math.max(1, Math.round(stageSize.w * dpr));
    const ch = Math.max(1, Math.round(stageSize.h * dpr));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, stageSize.w, stageSize.h);

    const drawDots = layerMode === 'stations' || showStationsOverlay || view.zoom >= 1.8;
    const hasHighlights = Boolean(hoverStation || sitePopup);
    if ((!drawDots && !hasHighlights) || !visibleStations.length) return;

    const isDensity = layerMode === 'stations';
    const baseAlpha = isDensity ? Math.min(0.86, 0.56 + (view.zoom - 1) * 0.1) : Math.min(0.76, 0.36 + (view.zoom - 1) * 0.12);
    const baseR = isDensity
      ? 1.05 + Math.min(2.2, (view.zoom - 1) * 0.52)
      : 0.9 + Math.min(2.0, (view.zoom - 1) * 0.45);

    // 避让右下角南海诸岛插图框区域，防止缩放后点阵浮到插图框上
    const insetBoxScreen = {
      x: fit.offX + SCS_INSET.x * fit.scale,
      y: fit.offY + SCS_INSET.y * fit.scale,
      w: SCS_INSET.w * fit.scale,
      h: SCS_INSET.h * fit.scale,
    };

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, stageSize.w, stageSize.h);
    ctx.rect(insetBoxScreen.x + insetBoxScreen.w, insetBoxScreen.y, -insetBoxScreen.w, insetBoxScreen.h);
    ctx.clip('evenodd');

    // 先画普通中小型场站（反序让大容量骨干电站压在最上层）
    if (drawDots) {
      for (let i = visibleStations.length - 1; i >= 0; i--) {
        const st = visibleStations[i];
        const sx = fit.offX + (st.vx * view.zoom + view.panX) * fit.scale;
        const sy = fit.offY + (st.vy * view.zoom + view.panY) * fit.scale;
        if (sx < -6 || sx > stageSize.w + 6 || sy < -6 || sy > stageSize.h + 6) continue;

        const capBoost = Math.min(2.6, Math.sqrt(Math.max(st.capMw, 1) / 90));
        const r = baseR + capBoost * (isDensity ? 0.92 : 0.72);
        const isSolar = st.type === 'solar';

        ctx.beginPath();
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        ctx.fillStyle = isSolar
          ? `rgba(245, 158, 11, ${Math.min(0.95, baseAlpha + capBoost * 0.08)})`
          : `rgba(2, 132, 199, ${Math.min(0.95, baseAlpha + capBoost * 0.08)})`;
        ctx.fill();

        // 放大后或大型骨干场站加清脆白描边，凸显可点击交互感
        if (view.zoom >= 2.1 || (isDensity && st.capMw >= 250)) {
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.78)';
          ctx.lineWidth = view.zoom >= 2.5 ? 0.9 : 0.6;
          ctx.stroke();
        }
      }
    }

    // 绘制当前悬停或弹窗锁定场站的焦点光环
    const highlightTargets: Array<{ vx: number; vy: number; type: 'wind' | 'solar'; pinned: boolean }> = [];
    if (hoverStation) {
      highlightTargets.push({ vx: hoverStation.vx, vy: hoverStation.vy, type: hoverStation.type, pinned: false });
    }
    if (sitePopup) {
      highlightTargets.push({ vx: sitePopup.vx, vy: sitePopup.vy, type: sitePopup.type, pinned: true });
    }
    for (const h of highlightTargets) {
      const sx = fit.offX + (h.vx * view.zoom + view.panX) * fit.scale;
      const sy = fit.offY + (h.vy * view.zoom + view.panY) * fit.scale;
      const color = h.type === 'solar' ? '#d97706' : '#0284c7';
      ctx.beginPath();
      ctx.arc(sx, sy, h.pinned ? 11 : 9, 0, Math.PI * 2);
      ctx.fillStyle = h.type === 'solar' ? 'rgba(245, 158, 11, 0.24)' : 'rgba(22, 93, 255, 0.22)';
      ctx.fill();

      ctx.beginPath();
      ctx.arc(sx, sy, h.pinned ? 5.2 : 4.5, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 2;
      ctx.stroke();
    }

    ctx.restore();
  }, [geo, stageSize, fit, view, visibleStations, layerMode, showStationsOverlay, hoverStation, sitePopup]);

  // 像素空间近邻拾取场站（全国视角优先拾取重点大型电站，放大后可点选全部场站）
  const pickNearestStation = useCallback(
    (sx: number, sy: number): ProjectedStation | null => {
      if (!(layerMode === 'stations' || showStationsOverlay || view.zoom >= 1.8) || !visibleStations.length) return null;
      const hitRadiusPx = view.zoom >= 2 ? 10 : 7;
      const hitR2 = hitRadiusPx * hitRadiusPx;
      // 全国视图下只允许拾取前 2000 座较大型场站或鼠标极近处，避免划过省域时误抢省份悬停
      const limit = view.zoom >= 1.8 ? visibleStations.length : Math.min(visibleStations.length, 1600);
      let best: ProjectedStation | null = null;
      let bestScore = Infinity;
      for (let i = 0; i < limit; i++) {
        const st = visibleStations[i];
        const px = fit.offX + (st.vx * view.zoom + view.panX) * fit.scale;
        const py = fit.offY + (st.vy * view.zoom + view.panY) * fit.scale;
        const dx = px - sx;
        const dy = py - sy;
        const d2 = dx * dx + dy * dy;
        if (d2 <= hitR2) {
          // 距离接近时优先装机更大的电站
          const score = d2 - Math.min(6, st.capMw / 120);
          if (score < bestScore) {
            bestScore = score;
            best = st;
          }
        }
      }
      return best;
    },
    [layerMode, showStationsOverlay, visibleStations, view, fit],
  );

  const handleWheel = (e: ReactWheelEvent<HTMLDivElement>) => {
    if (!stageRef.current) return;
    if (!(e.ctrlKey || e.metaKey)) return;
    const rect = stageRef.current.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const factor = e.deltaY < 0 ? 1.24 : 1 / 1.24;
    if (view.zoom <= 1.01 && factor < 1) return;
    setView((prev) => {
      const nextZoom = Math.max(1, Math.min(7, prev.zoom * factor));
      const { vx, vy } = screenToLogical(sx, sy, prev);
      return clampTransform({
        zoom: nextZoom,
        panX: (sx - fit.offX) / fit.scale - vx * nextZoom,
        panY: (sy - fit.offY) / fit.scale - vy * nextZoom,
      });
    });
  };

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const preventCtrlZoom = (ev: WheelEvent) => {
      if (ev.ctrlKey || ev.metaKey) ev.preventDefault();
    };
    el.addEventListener('wheel', preventCtrlZoom, { passive: false });
    return () => el.removeEventListener('wheel', preventCtrlZoom);
  }, [shapes]);

  const handlePointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const target = e.target as HTMLElement;
    if (target.closest('button') || target.closest('.outlook-map-site-popup')) return;
    dragRef.current = {
      active: true,
      moved: false,
      startClientX: e.clientX,
      startClientY: e.clientY,
      startPanX: view.panX,
      startPanY: view.panY,
    };
  };

  const handlePointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const stage = stageRef.current;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;

    const drag = dragRef.current;
    if (drag?.active && view.zoom > 1.01) {
      const dx = e.clientX - drag.startClientX;
      const dy = e.clientY - drag.startClientY;
      if (Math.hypot(dx, dy) > 4) {
        drag.moved = true;
        setIsDragging(true);
        setView((prev) =>
          clampTransform({
            zoom: prev.zoom,
            panX: drag.startPanX + dx / fit.scale,
            panY: drag.startPanY + dy / fit.scale,
          }),
        );
        return;
      }
    }

    const hit = pickNearestStation(sx, sy);
    setHoverStation((prev) => (prev?.id === hit?.id ? prev : hit));
  };

  const handlePointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    dragRef.current = null;
    if (isDragging) setIsDragging(false);
    if (drag?.moved) return;

    const target = e.target as HTMLElement;
    if (target.closest('button') || target.closest('.outlook-map-site-popup')) return;

    const stage = stageRef.current;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const hit = pickNearestStation(e.clientX - rect.left, e.clientY - rect.top);
    if (hit) {
      openStationPopup(hit);
    }
  };

  const handleProvinceClick = (code: string, name: string, bounds: [[number, number], [number, number]]) => {
    if (dragRef.current?.moved) return;
    // 若点击处恰好命中场站，交由 handlePointerUp 打开场站详情
    if (hoverStation) return;
    const reg = regionForProvince(name);
    if (reg && reg !== '其他') onSelectRegion(reg);
    if (focusedProvCode === code && view.zoom > 1.6) {
      resetView();
    } else {
      setFocusedProvCode(code);
      zoomToBounds(bounds, 4.0);
    }
  };

  const activeProvCode = hoverProvCode ?? focusedProvCode;
  const activeProvMetric = activeProvCode ? provinceMetricMap.get(activeProvCode) : null;
  const activeProvShape = activeProvCode && geo ? geo.mainPaths.find((p) => p.code === activeProvCode) : null;
  const focusedProvMetric = focusedProvCode ? provinceMetricMap.get(focusedProvCode) : null;
  const focusedTopStations = focusedProvCode ? catalogStatsByCode.get(focusedProvCode)?.topStations ?? [] : [];

  const stops = CHINA_PALETTES[palette];
  const rampCss = `linear-gradient(90deg, ${stops.join(', ')})`;

  const popupScreenPos = useMemo(() => {
    if (!sitePopup) return null;
    return logicalToScreen(sitePopup.vx, sitePopup.vy);
  }, [sitePopup, logicalToScreen]);

  if (mapError) return <div className="outlook-empty">{mapError}</div>;
  if (!geo) return <div className="outlook-empty">正在加载中国标准省界底图与全量场站索引…</div>;

  const { mainPaths, graticulePath, labels, scsPaths, scsDashPath } = geo;
  const focusedPath = focusedProvCode ? mainPaths.find((p) => p.code === focusedProvCode) : null;
  const hoveredPath = hoverProvCode && hoverProvCode !== focusedProvCode ? mainPaths.find((p) => p.code === hoverProvCode) : null;
  const regionHighlightPaths =
    selectedRegion && !focusedProvCode
      ? mainPaths.filter((p) => regionForProvince(p.name) === selectedRegion)
      : [];

  return (
    <div className="outlook-atlas">
      {/* 顶部控制栏：图层模式 + 能源类型 + 场站点阵开关 */}
      <div className="outlook-atlas-toolbar">
        <div className="outlook-atlas-pills" role="tablist" aria-label="态势地图图层">
          {(
            [
              ['power', '实时出力'],
              ['cf', '装机利用率'],
              ['stations', '场站分布'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={layerMode === id}
              className={layerMode === id ? 'active' : ''}
              onClick={() => setLayerMode(id)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="outlook-atlas-pills" role="group" aria-label="新能源类型筛选">
          {(
            [
              ['all', '全部'],
              ['wind', '风电'],
              ['solar', '光伏'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              className={siteType === id ? 'active' : ''}
              onClick={() => {
                detailAbortRef.current?.abort();
                setSiteType(id);
                setSitePopup(null);
                setSiteDetail(null);
                setDetailError('');
                setHoverStation(null);
              }}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="outlook-atlas-tools-right">
          {layerMode !== 'stations' && (
            <button
              type="button"
              className={`outlook-atlas-chip ${showStationsOverlay ? 'active' : ''}`}
              aria-pressed={showStationsOverlay}
              onClick={() => setShowStationsOverlay((v) => !v)}
            >
              场站点阵
            </button>
          )}
          {selectedRegion && (
            <button
              type="button"
              className="outlook-atlas-chip"
              onClick={() => focusRegionView(selectedRegion)}
              title={`缩放聚焦${selectedRegion}大区`}
            >
              聚焦{selectedRegion}
            </button>
          )}
        </div>
      </div>

      {/* 固定高度常驻态势读数栏（36px 恒定高度，悬停切换 0px 回流抖动） */}
      <div className={`outlook-atlas-readout ${hoverStation || hoverProvCode ? 'is-hovering' : ''}`} role="status">
        {hoverStation ? (
          <>
            <span className={`outlook-atlas-badge ${hoverStation.type}`}>
              {hoverStation.type === 'solar' ? '光伏站' : '风电场'}
            </span>
            <strong className="outlook-atlas-primary">{hoverStation.short_name}</strong>
            <span className="outlook-atlas-seg">
              {hoverStation.province}
              {hoverStation.city ? ` · ${hoverStation.city}` : ''}
            </span>
            <span className="outlook-atlas-seg">
              装机 <b>{hoverStation.capMw.toFixed(1)} MW</b>
            </span>
            <span className="outlook-atlas-hint">点击查看该站 24h / 7天 / 14天 功率预测</span>
          </>
        ) : activeProvMetric ? (
          <>
            <span className="outlook-atlas-badge region">{activeProvMetric.region}</span>
            <strong className="outlook-atlas-primary">{activeProvMetric.name}</strong>
            <span className="outlook-atlas-seg">
              当前出力 <b>{gwOrMw(activeProvMetric.outputKw)}</b>
            </span>
            <span className="outlook-atlas-seg">
              利用率 <b>{activeProvMetric.cfPct.toFixed(1)}%</b>
            </span>
            <span className="outlook-atlas-seg">
              1h变化 <b className={activeProvMetric.rampKw < 0 ? 'down' : 'up'}>{signedGwOrMw(activeProvMetric.rampKw)}</b>
            </span>
            <span className="outlook-atlas-seg">
              <b>{activeProvMetric.stationCount.toLocaleString('zh-CN')}</b> 站 · {gwOrMw(activeProvMetric.capacityKw)}
            </span>
          </>
        ) : activeProvShape ? (
          <>
            <strong className="outlook-atlas-primary">{activeProvShape.name}</strong>
            <span className="outlook-atlas-seg">暂未纳入全量新能源场站目录</span>
          </>
        ) : (
          <>
            <span className="outlook-atlas-badge region">{selectedRegion || '全国'}</span>
            <span className="outlook-atlas-seg">
              全量 <b>{visibleStations.length.toLocaleString('zh-CN')}</b> 座
              {siteType === 'wind' ? '风电' : siteType === 'solar' ? '光伏' : '风光'}场站
            </span>
            <span className="outlook-atlas-hint">点击省份放大下钻 · 滚轮缩放 · 点击圆点查看单站预测</span>
          </>
        )}
      </div>

      {/* 主地图舞台：SVG 标准圆锥投影省界 + High-DPI Canvas 17,836 站点 + 南海诸岛插图框 */}
      <div
        ref={stageRef}
        className={`outlook-atlas-stage${isDragging ? ' dragging' : ''}${hoverStation ? ' pointer' : ''}`}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={() => {
          dragRef.current = null;
          setIsDragging(false);
          setHoverProvCode(null);
          setHoverStation(null);
        }}
      >
        <svg viewBox={`0 0 ${LOGICAL_W} ${LOGICAL_H}`} role="img" aria-label="全国新能源实时出力与场站分布标准地图">
          <defs>
            <filter id={`outDrop_${uid}`} x="-4%" y="-4%" width="108%" height="110%">
              <feDropShadow dx="0" dy="3" stdDeviation="4" floodColor="#0f172a" floodOpacity="0.08" />
            </filter>
            <clipPath id={`outScsClip_${uid}`}>
              <rect x={SCS_INSET.x + 1} y={SCS_INSET.y + 1} width={SCS_INSET.w - 2} height={SCS_INSET.h - 2} rx={5} />
            </clipPath>
          </defs>

          {/* 可缩放平移的全国陆域图层 */}
          <g transform={`translate(${view.panX.toFixed(2)}, ${view.panY.toFixed(2)}) scale(${view.zoom.toFixed(4)})`}>
            {graticulePath && <path d={graticulePath} className="china-map-graticule" strokeWidth={0.7 / view.zoom} />}

            <g filter={view.zoom < 1.3 ? `url(#outDrop_${uid})` : undefined}>
              {mainPaths.map((item) => {
                const metric = provinceMetricMap.get(item.code);
                const inSelectedRegion = !selectedRegion || regionForProvince(item.name) === selectedRegion;
                let fillHex = NO_DATA_FILL;
                let strokeHex = '#cbd5e1';

                if (layerMode === 'stations') {
                  fillHex = inSelectedRegion && selectedRegion ? '#e6f0ff' : '#eef3f9';
                  strokeHex = '#ffffff';
                } else {
                  const res = colorForValue(metric?.metricValue ?? null, minVal, maxVal, palette);
                  fillHex = res.hex;
                  strokeHex = res.hasData ? '#ffffff' : '#cbd5e1';
                }

                return (
                  <path
                    key={item.code}
                    d={item.d}
                    fill={fillHex}
                    fillOpacity={selectedRegion && !inSelectedRegion && !focusedProvCode ? 0.85 : 1}
                    stroke={strokeHex}
                    strokeWidth={(layerMode === 'stations' ? 0.95 : 0.85) / view.zoom}
                    strokeLinejoin="round"
                    style={{ cursor: 'pointer', transition: 'fill .18s ease, fill-opacity .18s ease' }}
                    onMouseEnter={() => setHoverProvCode(item.code)}
                    onClick={() => handleProvinceClick(item.code, item.name, item.bounds)}
                  />
                );
              })}
            </g>

            {/* 当前选中大区外缘轻蓝高亮描边 */}
            {regionHighlightPaths.map((p) => (
              <path
                key={`reg-${p.code}`}
                d={p.d}
                fill="none"
                stroke="#165dff"
                strokeOpacity={0.68}
                strokeWidth={1.55 / view.zoom}
                strokeLinejoin="round"
                pointerEvents="none"
              />
            ))}

            {/* 聚焦省份高亮边框 */}
            {focusedPath && (
              <path
                d={focusedPath.d}
                fill="none"
                stroke="#165dff"
                strokeWidth={2.2 / view.zoom}
                strokeLinejoin="round"
                pointerEvents="none"
              />
            )}

            {/* 悬停省份顶层深色描边 */}
            {hoveredPath && !hoverStation && (
              <path
                d={hoveredPath.d}
                fill="none"
                stroke="#0f172a"
                strokeWidth={1.65 / view.zoom}
                strokeLinejoin="round"
                pointerEvents="none"
              />
            )}

            {/* 省名自适应反白标注（缩放时保持字号舒适不暴涨） */}
            <g className="china-map-labels" pointerEvents="none">
              {labels.map((lbl) => {
                const metric = provinceMetricMap.get(lbl.code);
                const isStations = layerMode === 'stations';
                const { dark, hasData } = isStations
                  ? { dark: false, hasData: true }
                  : colorForValue(metric?.metricValue ?? null, minVal, maxVal, palette);
                const fontScale = Math.pow(view.zoom, 0.72);
                const fontSize = (lbl.compact ? 8.3 : 9.4) / fontScale;
                return (
                  <text
                    key={lbl.code}
                    x={lbl.x}
                    y={lbl.y}
                    textAnchor="middle"
                    dominantBaseline="central"
                    style={{ fontSize: `${fontSize.toFixed(2)}px`, strokeWidth: `${(2 / fontScale).toFixed(2)}px` }}
                    className={`china-map-label${!hasData ? ' nodata' : dark ? ' on-dark' : ' on-light'}${lbl.code === activeProvCode ? ' active' : ''}`}
                  >
                    {lbl.short}
                  </text>
                );
              })}
            </g>
          </g>

          {/* 固定在右下角的「南海诸岛」规范十段线插图框 */}
          <g className="china-map-inset">
            <rect
              x={SCS_INSET.x}
              y={SCS_INSET.y}
              width={SCS_INSET.w}
              height={SCS_INSET.h}
              rx={6}
              className="china-map-inset-box"
            />
            <g clipPath={`url(#outScsClip_${uid})`}>
              {scsPaths.map((item) => {
                const metric = provinceMetricMap.get(item.code);
                const hex =
                  layerMode === 'stations'
                    ? '#eef3f9'
                    : colorForValue(metric?.metricValue ?? null, minVal, maxVal, palette).hex;
                return <path key={item.code} d={item.d} fill={hex} stroke="#ffffff" strokeWidth={0.6} />;
              })}
              {scsDashPath && (
                <path d={scsDashPath} fill="none" stroke="#64748b" strokeWidth={1.15} strokeLinecap="round" />
              )}
            </g>
            <text x={SCS_INSET.x + 7} y={SCS_INSET.y + SCS_INSET.h - 6} className="china-map-inset-label">
              南海诸岛
            </text>
          </g>
        </svg>

        {/* High-DPI 场站点阵 Canvas 覆盖层 */}
        <canvas ref={canvasRef} className="outlook-atlas-canvas" aria-hidden="true" />

        {/* 右上角简洁缩放控制 */}
        <div className="outlook-atlas-zoom" role="group" aria-label="地图缩放控制">
          <button type="button" aria-label="放大地图" onClick={() => stepZoom(1.45)}>
            +
          </button>
          <button type="button" aria-label="缩小地图" onClick={() => stepZoom(1 / 1.45)} disabled={view.zoom <= 1.01}>
            −
          </button>
          <button
            type="button"
            aria-label="重置全国视图"
            className="reset"
            onClick={resetView}
            disabled={view.zoom <= 1.01 && !focusedProvCode}
          >
            全国
          </button>
        </div>

        {/* 左下角连续色阶图例浮标 */}
        <div className="outlook-atlas-legend-pill">
          {layerMode === 'stations' ? (
            <>
              <span className="dot-item">
                <i style={{ background: '#0284c7' }} />
                风电场
              </span>
              <span className="dot-item">
                <i style={{ background: '#f59e0b' }} />
                光伏站
              </span>
              <span className="hint-text">圆点半径代表装机规模</span>
            </>
          ) : (
            <>
              <span>
                {layerMode === 'cf'
                  ? '0%'
                  : minVal >= 1000
                    ? `${(minVal / 1000).toFixed(1)} GW`
                    : `${minVal.toFixed(0)} ${unitLabel}`}
              </span>
              <i className="ramp" style={{ background: rampCss }} />
              <span>
                {layerMode === 'cf'
                  ? `${maxVal.toFixed(0)}%`
                  : maxVal >= 1000
                    ? `${(maxVal / 1000).toFixed(1)} GW`
                    : `${maxVal.toFixed(0)} ${unitLabel}`}
              </span>
            </>
          )}
        </div>

        {/* 单站功率预测浮卡 */}
        {sitePopup && popupScreenPos && (
          <div
            className="outlook-map-site-popup"
            style={{
              left: `clamp(10px, ${popupScreenPos.x + 14}px, calc(100% - 306px))`,
              top: `clamp(10px, ${popupScreenPos.y - 20}px, calc(100% - 360px))`,
            }}
          >
            <button
              type="button"
              aria-label="关闭场站信息"
              onClick={() => {
                detailAbortRef.current?.abort();
                setSitePopup(null);
                setSiteDetail(null);
                setDetailError('');
              }}
            >
              ×
            </button>
            <strong>{sitePopup.name}</strong>
            <small>
              {sitePopup.province}
              {sitePopup.city ? ` · ${sitePopup.city}` : ''}
            </small>
            <div className="outlook-site-meta">
              <span>类型</span>
              <b>{sitePopup.type === 'solar' ? '光伏' : '风电'}</b>
              <span>容量</span>
              <b>{sitePopup.capacity_mw.toLocaleString('zh-CN', { maximumFractionDigits: 1 })} MW</b>
            </div>
            {detailLoading ? (
              <em>正在读取单站功率预测…</em>
            ) : siteDetail ? (
              <>
                <div className="outlook-site-meta">
                  <span>当前出力</span>
                  <b>{siteDetail.current?.power_kw == null ? '—' : `${(siteDetail.current.power_kw / 1000).toFixed(1)} MW`}</b>
                </div>
                <div className="outlook-site-warning">
                  <span>预警</span>
                  <b>
                    {(() => {
                      const hourly = siteDetail.hourly || [];
                      const start = findNowIndex(hourly, siteDetail.current?.time);
                      const rows = hourly
                        .slice(start, start + 7)
                        .map((item) => item.power_kw)
                        .filter((item): item is number => typeof item === 'number');
                      const cap = sitePopup.capacity_mw * 1000;
                      const ramps = rows.slice(1).map((value, index) => value - rows[index]);
                      const peak = ramps.reduce((best, value) => (Math.abs(value) > Math.abs(best) ? value : best), 0);
                      return Math.abs(peak) >= Math.max(1000, cap * 0.08)
                        ? `${peak >= 0 ? '上升' : '下降'} ${Math.abs(peak / 1000).toFixed(1)} MW`
                        : '无显著爬坡';
                    })()}
                  </b>
                </div>
                <div className="outlook-site-forecast-head">
                  <span>功率预测</span>
                  <small>
                    {(() => {
                      const hourly = siteDetail.hourly || [];
                      const start = findNowIndex(hourly, siteDetail.current?.time);
                      const anchor = hourly[start]?.time || siteDetail.current?.time;
                      if (forecastRange === 'fortnight') return '过去7天 + 未来7天';
                      return anchor ? `${shortDate(anchor)} 起 · ${forecastRange === 'week' ? '未来7天' : '未来24小时'}` : '预测时段';
                    })()}
                  </small>
                  <div>
                    <button type="button" className={forecastRange === 'day' ? 'active' : ''} onClick={() => setForecastRange('day')}>
                      24小时
                    </button>
                    <button type="button" className={forecastRange === 'week' ? 'active' : ''} onClick={() => setForecastRange('week')}>
                      未来7天
                    </button>
                    <button
                      type="button"
                      className={forecastRange === 'fortnight' ? 'active' : ''}
                      onClick={() => setForecastRange('fortnight')}
                    >
                      近14天
                    </button>
                  </div>
                </div>
                <StationDetailChart
                  hourly={siteDetail.hourly || []}
                  range={forecastRange}
                  currentTime={siteDetail.current?.time}
                />
              </>
            ) : (
              <div className="outlook-site-retry">
                <em>{detailError || '预测暂不可用'}</em>
                <button type="button" onClick={() => loadStationDetail(sitePopup.id)}>
                  重试
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {/* 固定高度骨干场站快捷直达条（点击省份切换为该省骨干站，默认展示当前大区/全国 Top 场站，0px 跳动） */}
      {(() => {
        const quickLabel = focusedProvMetric
          ? `${focusedProvMetric.name}骨干场站`
          : selectedRegion
            ? `${selectedRegion}重点场站`
            : '全国骨干场站';
        const quickStations = focusedProvMetric
          ? focusedTopStations
          : (selectedRegion
              ? visibleStations.filter((st) => regionForProvince(st.province) === selectedRegion)
              : visibleStations
            ).slice(0, 5);
        return (
          <div className="outlook-atlas-quickbar">
            <span className="quickbar-label">{quickLabel}</span>
            <div className="quickbar-chips">
              {quickStations.length ? (
                quickStations.map((st) => (
                  <button
                    key={st.id}
                    type="button"
                    title={`${st.short_name}（${st.province} · ${st.capMw.toFixed(1)} MW）`}
                    className={sitePopup?.id === st.id ? 'active' : ''}
                    onClick={() => openStationPopup(st)}
                  >
                    <i className={st.type} />
                    <span className="quickbar-name">{st.short_name}</span>
                    <small>{st.capMw.toFixed(0)}MW</small>
                  </button>
                ))
              ) : (
                <span className="quickbar-empty">正在加载全量场站目录…</span>
              )}
            </div>
            {(focusedProvCode || view.zoom > 1.01) && (
              <button type="button" className="quickbar-reset" onClick={resetView}>
                返回全国
              </button>
            )}
          </div>
        );
      })()}
    </div>
  );
}
