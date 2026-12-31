import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import { gwFromKw, gwFromMw, powerLabel } from './outlookPower';
import type { MouseEvent as ReactMouseEvent } from 'react';
import { fetchJson } from './net';
import DistributedPvPanel, { type DistributedPvPayload } from './DistributedPvPanel';
import { gridDispatchClientCache } from './gridDispatchCache';
import type { GridDispatchPayload } from './GridDispatchPanel';
import NewStationsFeed, { type NewStationsFeedResponse } from './NewStationsFeed';
import PowerOutlookMap, { type OutlookCatalogPoint, type ProvinceForecast } from './PowerOutlookMap';
import StationDatasetModal, { type DatasetScopeId } from './StationDatasetModal';
import {
  buildRegionWindSolarMap,
  RegionalTrendPanel,
  SelectedRegionRailCard,
  type RegionSummaryItem,
} from './RegionalTrendPanel';
import './power-outlook.css';
import './power-outlook-map.css';

const GridDispatchPanel = lazy(() => import('./GridDispatchPanel'));

type PowerPoint = {
  time: string;
  p10_kw: number;
  p50_kw: number;
  p90_kw: number;
  ramp_kw: number;
  confidence: number;
};

type OutlookStation = {
  station: {
    id: string;
    short_name: string;
    name: string;
    province: string;
    city: string;
    type: 'wind' | 'solar';
    latitude: number;
    longitude: number;
    capacity_kw: number;
  };
  current_kw: number;
  peak_kw: number;
  ramp_kw: number;
  ramp_time: string;
  confidence: number;
  series: PowerPoint[];
};

type RegionForecast = {
  region: string;
  station_count: number;
  capacity_kw: number;
  series: PowerPoint[];
};

type SpatialResolution = {
  grid_step_deg: number;
  centralized_mode: string;
  centralized_stations: number;
  centralized_grid_cells: number;
  distributed_mode: string;
  distributed_counties: number;
  distributed_grid_cells: number;
  total_unique_grid_cells: number;
  fetch_elapsed_ms: number;
};

type OutlookAlert = {
  station_id: string;
  station_name: string;
  region?: string;
  type: 'wind' | 'solar';
  time: string;
  ramp_mw: number;
  direction: string;
  confidence: number;
  severity: 'high' | 'medium';
  message: string;
};

type Outlook = {
  generated_at: string;
  hours: number;
  station_count: number;
  spatial_resolution?: SpatialResolution;
  errors: string[];
  totals: {
    capacity_kw: number;
    current_kw: number;
    next_ramp_kw: number;
    peak_kw: number;
    confidence: number;
    series: PowerPoint[];
  };
  distributed_pv?: DistributedPvPayload;
  alerts: OutlookAlert[];
  regions: RegionForecast[];
  provinces?: ProvinceForecast[];
  stations: OutlookStation[];
};

type OutlookScope = 'all' | 'centralized' | 'distributed';
type OutlookTab = 'overview' | 'dispatch' | 'hydro' | 'distributed';
type TrendTab = 'regional' | 'national';

const models: [string, string][] = [
  ['gfs', 'GFS'],
  ['grapes', 'GRAPES'],
  ['ifs', 'IFS'],
  ['aifs', 'AIFS'],
];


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
    ? new Intl.DateTimeFormat('zh-CN', {
        hour: '2-digit',
        hour12: false,
        timeZone: 'Asia/Shanghai',
      }).format(new Date(value))
    : '—';

function pathFor(values: number[], min: number, max: number) {
  const range = Math.max(max - min, 1);
  return values
    .map(
      (value, index) =>
        `${index ? 'L' : 'M'} ${((index / Math.max(values.length - 1, 1)) * 100).toFixed(2)} ${(
          90 -
          ((value - min) / range) * 72
        ).toFixed(2)}`,
    )
    .join(' ');
}

function bandPath(low: number[], high: number[], min: number, max: number) {
  const last = Math.max(low.length - 1, 1);
  const range = Math.max(max - min, 1);
  const lower = low.map(
    (value, index) =>
      `${index ? 'L' : 'M'} ${((index / last) * 100).toFixed(2)} ${(90 - ((value - min) / range) * 72).toFixed(2)}`,
  );
  const upper = high
    .map(
      (value, index) =>
        `L ${((index / last) * 100).toFixed(2)} ${(90 - ((value - min) / range) * 72).toFixed(2)}`,
    )
    .reverse();
  return `${lower.join(' ')} ${upper.join(' ')} Z`;
}

function combineSeries(a: PowerPoint[], b: PowerPoint[]): PowerPoint[] {
  if (!b.length) return a;
  if (!a.length) return b;
  const bMap = new Map(b.map((pt) => [pt.time, pt]));
  const merged = a.map((pt) => {
    const d = bMap.get(pt.time);
    if (!d) return pt;
    return {
      time: pt.time,
      p10_kw: Math.round((pt.p10_kw + d.p10_kw) * 10) / 10,
      p50_kw: Math.round((pt.p50_kw + d.p50_kw) * 10) / 10,
      p90_kw: Math.round((pt.p90_kw + d.p90_kw) * 10) / 10,
      ramp_kw: 0,
      confidence: Math.round((pt.confidence + d.confidence) / 2),
    };
  });
  for (let i = 0; i < merged.length; i++) {
    merged[i].ramp_kw = i === 0 ? 0 : Math.round((merged[i].p50_kw - merged[i - 1].p50_kw) * 10) / 10;
  }
  return merged;
}

function PowerChart({
  series,
  selected,
  tone = 'brand',
  overlaySeries,
  onSelectIndex,
}: {
  series: PowerPoint[];
  selected: number;
  tone?: 'brand' | 'amber';
  overlaySeries?: PowerPoint[];
  onSelectIndex?: (index: number) => void;
}) {
  const values = [
    ...series.flatMap((item) => [item.p10_kw, item.p90_kw]),
    ...(overlaySeries ?? []).map((item) => item.p50_kw),
  ];
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 1);
  const low = pathFor(
    series.map((item) => item.p10_kw),
    min,
    max,
  );
  const high = pathFor(
    series.map((item) => item.p90_kw),
    min,
    max,
  );
  const band = bandPath(
    series.map((item) => item.p10_kw),
    series.map((item) => item.p90_kw),
    min,
    max,
  );
  const center = pathFor(
    series.map((item) => item.p50_kw),
    min,
    max,
  );
  const overlay =
    overlaySeries && overlaySeries.length === series.length
      ? pathFor(
          overlaySeries.map((item) => item.p50_kw),
          min,
          max,
        )
      : '';
  const clampedIdx = Math.min(selected, Math.max(0, series.length - 1));
  const selectedPoint = series[clampedIdx];
  const x = series.length <= 1 ? 0 : (clampedIdx / (series.length - 1)) * 100;
  const y = selectedPoint ? 90 - ((selectedPoint.p50_kw - min) / Math.max(max - min, 1)) * 72 : 90;
  const mainColor = tone === 'amber' ? '#ff7d00' : '#165dff';
  const bandFill = tone === 'amber' ? '#ff7d001f' : '#165dff1f';
  const boundStroke = tone === 'amber' ? '#ffcf8b' : '#94bfff';

  const handleChartClick = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (!onSelectIndex || series.length <= 1) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    onSelectIndex(Math.round(ratio * (series.length - 1)));
  };

  return (
    <div
      className={`outlook-chart-shell ${onSelectIndex ? 'is-interactive' : ''}`}
      onClick={handleChartClick}
      title={onSelectIndex ? '点击曲线切换预报时刻' : undefined}
    >
      <svg
        className="outlook-chart"
        viewBox="0 0 100 100"
        preserveAspectRatio="none"
        aria-label="全国新能源功率预测曲线"
      >
        <path d="M0 90H100" stroke="#e5e6eb" vectorEffect="non-scaling-stroke" />
        <path d="M0 66H100M0 42H100M0 18H100" stroke="#f2f3f5" strokeDasharray="2 3" vectorEffect="non-scaling-stroke" />
        <path d={band} fill={bandFill} />
        <path d={low} fill="none" stroke={boundStroke} strokeWidth="1" vectorEffect="non-scaling-stroke" />
        <path d={high} fill="none" stroke={boundStroke} strokeWidth="1" vectorEffect="non-scaling-stroke" />
        {overlay && (
          <path
            d={overlay}
            fill="none"
            stroke="#ff7d00"
            strokeWidth="1.5"
            strokeDasharray="3 2"
            vectorEffect="non-scaling-stroke"
            strokeLinecap="round"
          />
        )}
        <path
          d={center}
          fill="none"
          stroke={mainColor}
          strokeWidth="2.2"
          vectorEffect="non-scaling-stroke"
          strokeLinecap="round"
        />
      </svg>
      <span className="outlook-chart-guide" style={{ left: `${x}%`, borderLeftColor: mainColor }} />
      <span
        className="outlook-chart-dot"
        style={{ left: `${x}%`, top: `${Math.max(8, Math.min(90, y))}%`, background: mainColor }}
      />
      <div className="outlook-chart-labels">
        <span>{shortHour(series[0]?.time)}</span>
        <span>{shortHour(series[Math.floor(series.length / 2)]?.time)}</span>
        <span>{shortHour(series[series.length - 1]?.time)}</span>
      </div>
    </div>
  );
}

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

const regionOrder = ['西北', '华北', '东北', '华东', '华中', '华南', '西南', '其他'];

type CompactStationRow = [string, string, number, number, 0 | 1, number, number, number];
type CatalogPointResponse =
  | { station_count: number; stations: OutlookCatalogPoint[] }
  | {
      format: 'compact';
      station_count: number;
      provinces: string[];
      cities: string[];
      rows: CompactStationRow[];
    };

function unpackCatalogPoints(body: CatalogPointResponse | null | undefined): OutlookCatalogPoint[] {
  if (!body) return [];
  if ('rows' in body && Array.isArray(body.rows)) {
    const provinces = body.provinces || [];
    const cities = body.cities || [];
    return body.rows.map((row) => ({
      id: row[0],
      short_name: row[1],
      province: provinces[row[2]] ?? '',
      city: cities[row[3]] ?? '',
      type: row[4] === 0 ? 'wind' : 'solar',
      latitude: row[5],
      longitude: row[6],
      capacity_kw: row[7],
    }));
  }
  return 'stations' in body && Array.isArray(body.stations) ? body.stations : [];
}

type TimedCache<T> = { data: T; storedAt: number };
let outlookClientCache: TimedCache<Outlook> | null = null;
let catalogPointsClientCache: TimedCache<OutlookCatalogPoint[]> | null = null;
let newFeedClientCache: TimedCache<NewStationsFeedResponse> | null = null;

const OUTLOOK_FRESH_MS = 60_000;
const CATALOG_FRESH_MS = 300_000;
const FEED_FRESH_MS = 120_000;
const OUTLOOK_STALE_MAX_MS = 600_000;

function readTimedCache<T>(entry: TimedCache<T> | null, freshMs: number): { data: T; fresh: boolean } | null {
  if (!entry) return null;
  const age = Date.now() - entry.storedAt;
  if (age >= OUTLOOK_STALE_MAX_MS) return null;
  return { data: entry.data, fresh: age < freshMs };
}

const forwardRamp = (series: PowerPoint[], index: number) => {
  if (!series.length) return 0;
  const i = Math.min(index, series.length - 1);
  return series[i + 1]?.ramp_kw ?? series[i]?.ramp_kw ?? 0;
};

const summarizeRegions = (
  stations: OutlookStation[],
  timeIndex: number,
  forecastRegions?: RegionForecast[],
  provinces?: ProvinceForecast[],
): RegionSummaryItem[] => {
  const windSolarMap = buildRegionWindSolarMap(provinces, timeIndex);
  const items: RegionSummaryItem[] = forecastRegions?.length
    ? forecastRegions.map((item) => {
        const point = item.series[Math.min(timeIndex, Math.max(item.series.length - 1, 0))];
        const mix = windSolarMap.get(item.region);
        return {
          region: item.region,
          stationCount: item.station_count,
          capacity: item.capacity_kw,
          p10: point?.p10_kw ?? 0,
          p50: point?.p50_kw ?? 0,
          p90: point?.p90_kw ?? 0,
          ramp: forwardRamp(item.series, timeIndex),
          confidence: point?.confidence ?? 0,
          series: item.series,
          windKw: mix ? mix.windKw : null,
          solarKw: mix ? mix.solarKw : null,
        };
      })
    : regionOrder
        .map((region) => {
          const members = stations.filter((item) => regionForProvince(item.station.province) === region);
          if (!members.length) return null;
          const seriesLen = members[0]?.series.length ?? 0;
          const series: PowerPoint[] = Array.from({ length: seriesLen }, (_, idx) => {
            const pts = members
              .map((m) => m.series[Math.min(idx, m.series.length - 1)])
              .filter((p): p is PowerPoint => Boolean(p));
            return {
              time: pts[0]?.time ?? '',
              p10_kw: pts.reduce((s, p) => s + p.p10_kw, 0),
              p50_kw: pts.reduce((s, p) => s + p.p50_kw, 0),
              p90_kw: pts.reduce((s, p) => s + p.p90_kw, 0),
              ramp_kw: pts.reduce((s, p) => s + p.ramp_kw, 0),
              confidence: pts.length ? Math.round(pts.reduce((s, p) => s + p.confidence, 0) / pts.length) : 0,
            };
          });
          const point = series[Math.min(timeIndex, Math.max(series.length - 1, 0))];
          const capacity = members.reduce((sum, item) => sum + item.station.capacity_kw, 0);
          const mix = windSolarMap.get(region);
          return {
            region,
            stationCount: members.length,
            capacity,
            p10: point?.p10_kw ?? 0,
            p50: point?.p50_kw ?? 0,
            p90: point?.p90_kw ?? 0,
            ramp: forwardRamp(series, timeIndex),
            confidence: point?.confidence ?? 0,
            series,
            windKw: mix ? mix.windKw : null,
            solarKw: mix ? mix.solarKw : null,
          };
        })
        .filter((item): item is RegionSummaryItem => Boolean(item));

  return items.sort((a, b) => b.p50 - a.p50);
};

export default function PowerOutlook({
  onOpenStation,
  email,
  onRequireLogin,
  onAuthExpired,
}: {
  onOpenStation?: (stationId: string) => void;
  email?: string | null;
  onRequireLogin?: () => void;
  onAuthExpired?: () => void;
} = {}) {
  const initialOutlook = readTimedCache(outlookClientCache, OUTLOOK_FRESH_MS);
  const initialCatalog = readTimedCache(catalogPointsClientCache, CATALOG_FRESH_MS);
  const initialFeed = readTimedCache(newFeedClientCache, FEED_FRESH_MS);

  const [data, setData] = useState<Outlook | null>(() => initialOutlook?.data ?? null);
  const [catalogPoints, setCatalogPoints] = useState<OutlookCatalogPoint[]>(() => initialCatalog?.data ?? []);
  const [loading, setLoading] = useState(() => !initialOutlook);
  const [error, setError] = useState('');
  const [retryKey, setRetryKey] = useState(0);
  const [timeIndex, setTimeIndex] = useState(0);
  const [selectedRegion, setSelectedRegion] = useState(() => {
    if (!initialOutlook) return '';
    const regions = summarizeRegions(
      initialOutlook.data.stations,
      0,
      initialOutlook.data.regions,
      initialOutlook.data.provinces,
    );
    return regions[0]?.region || '';
  });
  const [scope, setScope] = useState<OutlookScope>('all');
  const [activeTab, setActiveTab] = useState<OutlookTab>('overview');
  const [trendTab, setTrendTab] = useState<TrendTab>('regional');
  const [alertsExpanded, setAlertsExpanded] = useState(false);
  const [alertFlash, setAlertFlash] = useState(false);
  const [datasetModalOpen, setDatasetModalOpen] = useState(false);
  const [datasetInitialScope, setDatasetInitialScope] = useState<DatasetScopeId>('all');
  const [broadcastModalOpen, setBroadcastModalOpen] = useState(false);
  const [dispatchDrill, setDispatchDrill] = useState<{ nodeId: string; region: string } | null>(null);
  const [feedData, setFeedData] = useState<NewStationsFeedResponse | null>(() => initialFeed?.data ?? null);
  const [feedLoading, setFeedLoading] = useState(() => !initialFeed);
  const [dispatchData, setDispatchData] = useState<GridDispatchPayload | null>(
    () => gridDispatchClientCache.get('72:ifs') ?? null,
  );
  const alertCardRef = useRef<HTMLElement | null>(null);
  const trendCardRef = useRef<HTMLElement | null>(null);
  const flashTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (!broadcastModalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setBroadcastModalOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [broadcastModalOpen]);

  useEffect(() => {
    const cached = retryKey === 0 ? readTimedCache(outlookClientCache, OUTLOOK_FRESH_MS) : null;
    if (cached) {
      setData(cached.data);
      setLoading(false);
      if (cached.fresh) return;
    } else {
      setLoading(true);
    }
    const abort = new AbortController();
    setError('');
    fetchJson<Outlook>('/api/power-outlook?hours=24&limit=12', {
      signal: abort.signal,
      timeout: 60000,
      retries: 2,
      ...(retryKey > 0 ? { cache: 'no-cache' as const } : {}),
    })
      .then((body) => {
        if (!body) throw new Error('新能源态势接口返回为空');
        outlookClientCache = { data: body, storedAt: Date.now() };
        const initialRegions = summarizeRegions(body.stations, 0, body.regions, body.provinces);
        setData(body);
        setTimeIndex(0);
        setSelectedRegion((current) =>
          initialRegions.some((item) => item.region === current) ? current : initialRegions[0]?.region || '',
        );
      })
      .catch((e) => {
        if (!abort.signal.aborted && !cached) setError(e instanceof Error ? e.message : '新能源态势读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [retryKey]);

  useEffect(() => {
    if (gridDispatchClientCache.has('72:ifs')) {
      setDispatchData(gridDispatchClientCache.get('72:ifs') ?? null);
      return;
    }
    // 默认概览页先让路给主态势接口和地图，主数据就绪后再空闲补拉；切入调度/水核电 Tab 则立即拉取
    const needsDispatch = activeTab === 'dispatch' || activeTab === 'hydro';
    if (!needsDispatch && !data) return;
    const abort = new AbortController();
    const delayMs = needsDispatch ? 0 : 250;
    const timer = window.setTimeout(() => {
      fetchJson<GridDispatchPayload>('/api/grid/dispatch?hours=72&model=ifs', {
        signal: abort.signal,
        timeout: 45000,
        retries: 1,
      })
        .then((body) => {
          if (!abort.signal.aborted && body) {
            gridDispatchClientCache.set('72:ifs', body);
            setDispatchData(body);
          }
        })
        .catch(() => {});
    }, delayMs);
    return () => {
      window.clearTimeout(timer);
      abort.abort();
    };
  }, [retryKey, activeTab, data]);

  useEffect(() => {
    const cached = readTimedCache(catalogPointsClientCache, CATALOG_FRESH_MS);
    if (cached) {
      setCatalogPoints(cached.data);
      if (cached.fresh) return;
    }
    const abort = new AbortController();
    fetchJson<CatalogPointResponse>('/api/power-outlook/stations?format=compact', {
      signal: abort.signal,
      timeout: 25000,
      retries: 2,
    })
      .then((body) => {
        const unpacked = unpackCatalogPoints(body);
        if (unpacked.length) catalogPointsClientCache = { data: unpacked, storedAt: Date.now() };
        if (!abort.signal.aborted) setCatalogPoints(unpacked);
      })
      .catch(() => {
        if (!abort.signal.aborted && !cached) setCatalogPoints([]);
      });
    return () => abort.abort();
  }, []);

  useEffect(() => {
    const cached = readTimedCache(newFeedClientCache, FEED_FRESH_MS);
    if (cached) {
      setFeedData(cached.data);
      setFeedLoading(false);
      if (cached.fresh) return;
    } else {
      setFeedLoading(true);
    }
    const abort = new AbortController();
    fetchJson<NewStationsFeedResponse>('/api/stations/new-feed?days=30&limit=60', {
      signal: abort.signal,
      timeout: 15000,
      retries: 1,
    })
      .then((body) => {
        if (body) newFeedClientCache = { data: body, storedAt: Date.now() };
        if (!abort.signal.aborted) setFeedData(body ?? null);
      })
      .catch(() => {
        if (!abort.signal.aborted && !cached) setFeedData(null);
      })
      .finally(() => {
        if (!abort.signal.aborted) setFeedLoading(false);
      });
    return () => abort.abort();
  }, []);

  useEffect(() => {
    return () => {
      if (flashTimerRef.current != null) window.clearTimeout(flashTimerRef.current);
    };
  }, []);

  const totals = data?.totals;
  const dpv = data?.distributed_pv;
  const centSeries = totals?.series ?? [];
  const distSeries = dpv?.series ?? [];
  const combinedSeries = useMemo(() => combineSeries(centSeries, distSeries), [centSeries, distSeries]);
  const activeSeries =
    scope === 'distributed' && distSeries.length
      ? distSeries
      : scope === 'all' && distSeries.length
        ? combinedSeries
        : centSeries;
  const activeCapacityKw =
    scope === 'distributed'
      ? dpv?.capacity_kw ?? 0
      : scope === 'all'
        ? (totals?.capacity_kw ?? 0) + (dpv?.capacity_kw ?? 0)
        : totals?.capacity_kw ?? 0;

  const clampedTimeIdx = Math.min(timeIndex, Math.max(activeSeries.length - 1, 0));
  const selectedPoint = activeSeries[clampedTimeIdx];
  const selectedDistPoint = distSeries[Math.min(timeIndex, Math.max(distSeries.length - 1, 0))];
  const selectedRamp = forwardRamp(activeSeries, timeIndex);
  const selectedDistRamp = forwardRamp(distSeries, timeIndex);
  const isLastHour = activeSeries.length > 0 && timeIndex >= activeSeries.length - 1;
  const regionSummaries = useMemo(
    () => summarizeRegions(data?.stations ?? [], timeIndex, data?.regions, data?.provinces),
    [data, timeIndex],
  );
  const selectedRegionSummary =
    regionSummaries.find((item) => item.region === selectedRegion) ?? regionSummaries[0];
  const maxRamp = useMemo(
    () => Math.max(...activeSeries.map((item) => Math.abs(item.ramp_kw)), 0),
    [activeSeries],
  );
  const maxDistRamp = useMemo(
    () => Math.max(...distSeries.map((item) => Math.abs(item.ramp_kw)), 0),
    [distSeries],
  );

  const scopeTitle =
    scope === 'distributed'
      ? '全国分布式光伏预测（独立县级台账）'
      : scope === 'all'
        ? '全国全口径新能源预测（集中式 + 分布式）'
        : '全国集中式场站功率预测';

  const handleScopeChange = (next: OutlookScope) => {
    setScope(next);
    if (next === 'distributed' && dpv) {
      setActiveTab('distributed');
    } else if (next === 'centralized' && activeTab === 'distributed') {
      setActiveTab('overview');
    }
  };

  const handleJumpToAlerts = () => {
    if (!data?.alerts.length) return;
    setActiveTab('overview');
    if (data.alerts.length > 4) setAlertsExpanded(true);
    setAlertFlash(true);
    if (flashTimerRef.current != null) window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => setAlertFlash(false), 1600);
    window.requestAnimationFrame(() => {
      alertCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  };

  const handleOpenRegionalComparison = () => {
    setTrendTab('regional');
    window.requestAnimationFrame(() => {
      trendCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  };

  const visibleAlerts = alertsExpanded ? data?.alerts ?? [] : (data?.alerts ?? []).slice(0, 4);

  return (
    <main className="outlook-page">
      <section className="outlook-heading">
        <div className="outlook-heading-main">
          <div className="outlook-heading-kicker">
            <span className="outlook-eyebrow">新能源调度 · POWER RADAR</span>
            <span className="outlook-source">
              更新于 <span>{data ? timeLabel(data.generated_at) : '—'}</span>
            </span>
          </div>
          <h1>新能源态势</h1>
        </div>
        <div className="outlook-heading-actions">
          {activeTab === 'overview' && (
            <>
              <div className="outlook-scope-switch" role="tablist" aria-label="全国新能源统计口径">
                <button
                  type="button"
                  role="tab"
                  aria-selected={scope === 'all'}
                  className={`outlook-scope-btn ${scope === 'all' ? 'active' : ''}`}
                  onClick={() => handleScopeChange('all')}
                >
                  全国全口径
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={scope === 'centralized'}
                  className={`outlook-scope-btn ${scope === 'centralized' ? 'active' : ''}`}
                  onClick={() => handleScopeChange('centralized')}
                >
                  仅集中式场站
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={scope === 'distributed'}
                  className={`outlook-scope-btn ${scope === 'distributed' ? 'dpv-active' : ''}`}
                  onClick={() => handleScopeChange('distributed')}
                >
                  仅分布式光伏
                </button>
              </div>
              <span className="outlook-heading-divider" aria-hidden="true" />
            </>
          )}
          <button
            type="button"
            className="outlook-dataset-btn"
            onClick={() => {
              setDatasetInitialScope(
                scope === 'distributed' ? 'distributed_counties' : scope === 'centralized' ? 'centralized' : 'all',
              );
              setDatasetModalOpen(true);
            }}
          >
            <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M8 2.2v7.6m0 0L5.2 7m2.8 2.8L10.8 7M2.6 11.4v1.4a1 1 0 0 0 1 1h8.8a1 1 0 0 0 1-1v-1.4"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            <span>下载场站数据集</span>
          </button>
        </div>
      </section>

      {loading && !data && (
        <div className="outlook-skeleton-wrap" aria-busy="true" aria-label="正在加载新能源态势">
          <div className="outlook-loading">
            <span />
            正在汇总全国新能源场站与分布式光伏四模型功率预报，首次冷启动约需数秒…
          </div>
          <section className="outlook-kpis">
            {[0, 1, 2, 3, 4].map((i) => (
              <div key={i} className="outlook-skel-card">
                <i className="outlook-skel-line sm" />
                <i className="outlook-skel-line lg" />
              </div>
            ))}
          </section>
          <section className="outlook-main-grid">
            <div className="outlook-card outlook-skel-panel">
              <i className="outlook-skel-line md" />
              <i className="outlook-skel-box" />
            </div>
            <div className="outlook-side-rail">
              <div className="outlook-card outlook-skel-panel">
                <i className="outlook-skel-line md" />
                <i className="outlook-skel-line" />
                <i className="outlook-skel-line" />
                <i className="outlook-skel-line" />
              </div>
              <div className="outlook-card outlook-skel-panel">
                <i className="outlook-skel-line md" />
                <i className="outlook-skel-line" />
                <i className="outlook-skel-line" />
              </div>
            </div>
          </section>
        </div>
      )}

      {error && (
        <div className="outlook-error">
          <span>{error}</span>
          <button type="button" onClick={() => setRetryKey((value) => value + 1)}>
            重试
          </button>
        </div>
      )}

      {!loading && !error && data && (
        <>
          <section className="outlook-workbench-bar" aria-label="新能源态势模块切换与时间轴">
            <div className="outlook-module-tabs" role="tablist" aria-label="新能源态势工作台模块">
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'overview'}
                className={`outlook-module-tab ${activeTab === 'overview' ? 'active' : ''}`}
                onClick={() => setActiveTab('overview')}
              >
                <span className="outlook-module-tab-label">态势总览</span>
              </button>

              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'dispatch'}
                className={`outlook-module-tab ${activeTab === 'dispatch' ? 'active' : ''}`}
                onClick={() => setActiveTab('dispatch')}
              >
                <span className="outlook-module-tab-label">消纳与调度</span>
              </button>

              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'hydro'}
                className={`outlook-module-tab is-hydro ${activeTab === 'hydro' ? 'active' : ''}`}
                onClick={() => setActiveTab('hydro')}
              >
                <span className="outlook-module-tab-label">水电与核电</span>
              </button>

              {dpv && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'distributed'}
                  className={`outlook-module-tab is-dpv ${activeTab === 'distributed' ? 'active' : ''}`}
                  onClick={() => setActiveTab('distributed')}
                >
                  <span className="outlook-module-tab-label">分布式光伏</span>
                </button>
              )}
            </div>

            {activeTab !== 'dispatch' && activeTab !== 'hydro' && activeSeries.length > 1 && (
              <div className="outlook-inline-timeline">
                <span className="outlook-inline-time-current">
                  预报时刻 <strong>{timeLabel(selectedPoint?.time)}</strong>
                </span>
                <button
                  type="button"
                  className={`outlook-inline-now ${timeIndex === 0 ? 'is-now' : ''}`}
                  onClick={() => setTimeIndex(0)}
                  aria-label="回到当前时刻"
                >
                  现在
                </button>
                <input
                  aria-label="全局态势时间轴"
                  type="range"
                  min={0}
                  max={Math.max(0, activeSeries.length - 1)}
                  value={clampedTimeIdx}
                  onChange={(e) => setTimeIndex(Number(e.target.value))}
                />
                <span className="outlook-inline-time-end">
                  {timeLabel(activeSeries[activeSeries.length - 1]?.time)}
                </span>
              </div>
            )}
          </section>

          {activeTab === 'dispatch' && (
            <div className="outlook-tab-panel" role="tabpanel" aria-label="全国8大电网区动态消纳与跨区调度模块">
              <Suspense fallback={<div className="outlook-loading">正在加载全国 8 大电网动态调度看板...</div>}>
                <GridDispatchPanel
                  initialData={dispatchData}
                  view="dispatch"
                  initialDrill={dispatchDrill}
                  onConsumeDrill={() => setDispatchDrill(null)}
                />
              </Suspense>
            </div>
          )}

          {activeTab === 'hydro' && (
            <div className="outlook-tab-panel" role="tabpanel" aria-label="流域水电来水与核电基荷模块">
              <Suspense fallback={<div className="outlook-loading">正在加载流域水电与核电基荷看板...</div>}>
                <GridDispatchPanel
                  initialData={dispatchData}
                  view="hydro"
                  onJumpToDispatchNode={(nodeId, region) => {
                    setDispatchDrill({ nodeId, region });
                    setActiveTab('dispatch');
                  }}
                />
              </Suspense>
            </div>
          )}

          {activeTab === 'overview' && (
            <>
              <section className="outlook-kpis">
                <div>
                  <span>
                    {scope === 'distributed'
                      ? '分布式光伏容量'
                      : scope === 'all'
                        ? '全国纳入总容量'
                        : '集中式场站容量'}
                  </span>
                  <strong>
                    {gwFromKw(activeCapacityKw)} <small>GW</small>
                  </strong>
                  {dpv && (
                    <em className="outlook-kpi-sub">
                      {scope === 'all'
                        ? `集中 ${gwFromKw(totals?.capacity_kw, 1)} + 分布 ${dpv.total_distributed_gw.toFixed(1)} GW`
                        : scope === 'distributed'
                          ? `工商业 ${dpv.commercial_gw.toFixed(1)} / 户用 ${dpv.household_gw.toFixed(1)} GW`
                          : `独立分布式另计 ${dpv.total_distributed_gw.toFixed(1)} GW`}
                    </em>
                  )}
                </div>
                <div>
                  <span>当前预测出力</span>
                  <strong>
                    {gwFromKw(selectedPoint?.p50_kw ?? totals?.current_kw)} <small>GW</small>
                  </strong>
                  {scope === 'all' && selectedDistPoint && (
                    <em className="outlook-kpi-sub">含独立分布式 {gwFromKw(selectedDistPoint.p50_kw)} GW</em>
                  )}
                </div>
                <div className={Math.abs(selectedRamp) > 0 ? 'accent' : ''}>
                  <span>{isLastHour ? '当小时变化' : '下一小时爬坡'}</span>
                  <strong>
                    {selectedRamp >= 0 ? '+' : ''}{gwFromKw(selectedRamp)} <small>GW</small>
                  </strong>
                </div>
                <div>
                  <span>集合一致性</span>
                  <strong>
                    {selectedPoint?.confidence ?? totals?.confidence ?? 0}
                    <small>%</small>
                  </strong>
                </div>
                <div
                  className={`${data.alerts.length ? 'warning is-clickable' : ''}`}
                  role={data.alerts.length ? 'button' : undefined}
                  tabIndex={data.alerts.length ? 0 : undefined}
                  onClick={data.alerts.length ? handleJumpToAlerts : undefined}
                  onKeyDown={
                    data.alerts.length
                      ? (e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            handleJumpToAlerts();
                          }
                        }
                      : undefined
                  }
                >
                  <span>预警事件</span>
                  <strong>
                    {data.alerts.length}
                    <small> 个</small>
                  </strong>
                  {data.alerts.length > 0 && (
                    <em className="outlook-kpi-sub outlook-kpi-jump">
                      {data.alerts.length > 4 ? `点击展开全部 ${data.alerts.length} 条 ▸` : '点击定位爬坡预警 ▸'}
                    </em>
                  )}
                </div>
              </section>

              {dispatchData && (
                <div className="outlook-dispatch-ribbon" role="region" aria-label="全国动态消纳与弃电实时概览">
                  <div className="outlook-dispatch-ribbon-left">
                    <span className="outlook-dispatch-ribbon-tag">72h 联合出清</span>
                    <span>
                      全国 8 大同步电网预计消纳利用率 <b>{dispatchData.national.summary.re_util_pct.toFixed(1)}%</b>
                    </span>
                    <span>
                      动态弃电 <b>{dispatchData.national.summary.re_curtail_gwh.toFixed(1)} GWh</b>
                      （峰值 <b>{dispatchData.national.summary.peak_curtail_gw.toFixed(1)} GW</b>）
                    </span>
                    <span>
                      高风险节点/断面预警 <b>{dispatchData.alerts.filter((a) => a.severity === 'high').length}</b> 条
                    </span>
                  </div>
                  <button
                    type="button"
                    className="outlook-dispatch-ribbon-btn"
                    onClick={() => setActiveTab('dispatch')}
                  >
                    进入消纳与调度看板 ▸
                  </button>
                </div>
              )}

              {scope === 'distributed' && dpv && (
                <div className="outlook-scope-notice" role="status">
                  <span>
                    当前顶部口径为<strong>仅分布式光伏</strong>（地图展示集中式单站空间分布，31 省 /{' '}
                    {(dpv.county_count ?? 2846).toLocaleString('zh-CN')} 县分布式装机与逐县出力已独立收纳至台账模块）
                  </span>
                  <div className="outlook-scope-notice-actions">
                    <button type="button" onClick={() => setScope('all')}>
                      切回全口径
                    </button>
                    <button type="button" className="primary" onClick={() => setActiveTab('distributed')}>
                      打开分布式光伏台账 ▸
                    </button>
                  </div>
                </div>
              )}

              <div className="outlook-compact-feed-wrap">
                <NewStationsFeed
                  capacityUnit="MW"
                  variant="compact"
                  initialData={feedData}
                  initialLoading={feedLoading}
                  onOpenStation={onOpenStation}
                  onViewAll={() => setBroadcastModalOpen(true)}
                />
              </div>

              <section className="outlook-main-grid">
                <article className="outlook-card outlook-map-card">
                  <div className="outlook-card-head">
                    <div>
                      <span className="outlook-card-kicker">REGIONAL CONTRIBUTION · 集中式场站</span>
                      <h2>全国新能源态势分布</h2>
                    </div>
                    <span className="outlook-time">{timeLabel(selectedPoint?.time)}</span>
                  </div>
                  <div className="outlook-regional-panel">
                    <PowerOutlookMap
                      catalogPoints={catalogPoints}
                      provinces={data.provinces ?? []}
                      timeIndex={timeIndex}
                      selectedRegion={selectedRegionSummary?.region || ''}
                      onSelectRegion={setSelectedRegion}
                    />
                  </div>
                </article>

                <aside className="outlook-side-rail">
                  <SelectedRegionRailCard
                    regions={regionSummaries}
                    catalogPoints={catalogPoints}
                    selectedRegion={selectedRegionSummary?.region || ''}
                    timeIndex={timeIndex}
                    onSelectRegion={setSelectedRegion}
                    onSelectTimeIndex={setTimeIndex}
                    onOpenComparison={handleOpenRegionalComparison}
                  />

                  <article
                    ref={alertCardRef}
                    className={`outlook-card outlook-alert-card ${alertFlash ? 'is-flashing' : ''}`}
                  >
                    <div className="outlook-card-head">
                      <div>
                        <span className="outlook-card-kicker">RAMP WATCH</span>
                        <h2>爬坡预警</h2>
                      </div>
                      <span className="outlook-time">
                        未来 6 小时{data.alerts.length > 0 ? ` · ${data.alerts.length} 条` : ''}
                      </span>
                    </div>

                    {data.alerts.length ? (
                      <>
                        <div className={`outlook-alert-list ${alertsExpanded ? 'is-expanded' : ''}`}>
                          {visibleAlerts.map((alert) => {
                            const alertStation = data.stations.find(
                              (item) => item.station.id === alert.station_id,
                            );
                            const alertRegion =
                              alert.region ||
                              (alertStation ? regionForProvince(alertStation.station.province) : '');
                            return (
                              <button
                                key={`${alert.station_id}-${alert.time}`}
                                type="button"
                                className={`outlook-alert ${alert.severity}`}
                                title={alert.message || undefined}
                                onClick={() => {
                                  if (alertRegion) setSelectedRegion(alertRegion);
                                  const index = activeSeries.findIndex((item) => item.time === alert.time);
                                  if (index >= 0) setTimeIndex(index);
                                }}
                              >
                                <i className={alert.type} />
                                <span>
                                  <strong>
                                    {alertRegion && !alert.station_name.startsWith(alertRegion)
                                      ? `${alertRegion} · `
                                      : ''}
                                    {alert.station_name}
                                  </strong>
                                  <small>
                                    {timeLabel(alert.time)} · 置信度 {alert.confidence}%
                                  </small>
                                </span>
                                <b>
                                  {alert.ramp_mw > 0 ? '+' : ''}
                                  {gwFromMw(alert.ramp_mw)} GW
                                </b>
                              </button>
                            );
                          })}
                        </div>
                        {data.alerts.length > 4 && (
                          <button
                            type="button"
                            className="outlook-alert-more-btn"
                            onClick={() => setAlertsExpanded((v) => !v)}
                          >
                            {alertsExpanded
                              ? '收起至前 4 条预警 ▴'
                              : `展开查看全部 ${data.alerts.length} 条爬坡预警 ▾`}
                          </button>
                        )}
                      </>
                    ) : (
                      <div className="outlook-empty">未来 6 小时没有显著爬坡事件</div>
                    )}
                  </article>
                </aside>

                <article ref={trendCardRef} className="outlook-card outlook-chart-card">
                  <div className="outlook-card-head outlook-trend-head">
                    <div>
                      <span className="outlook-card-kicker">
                        {trendTab === 'regional'
                          ? 'REGIONAL TRENDS & RANKING · 集中式场站'
                          : 'NATIONAL ENSEMBLE'}
                      </span>
                      <h2>
                        {trendTab === 'regional'
                          ? '各区域 24 小时功率走势与实时排名'
                          : scopeTitle}
                      </h2>
                    </div>
                    <div className="outlook-trend-head-right">
                      {trendTab === 'national' && (
                        <span className="outlook-time">未来 {data.hours} 小时 · 点击曲线可切换时刻</span>
                      )}
                      <div className="outlook-trend-tabs" role="tablist" aria-label="功率趋势分析视图">
                        <button
                          type="button"
                          role="tab"
                          aria-selected={trendTab === 'regional'}
                          className={trendTab === 'regional' ? 'active' : ''}
                          onClick={() => setTrendTab('regional')}
                        >
                          区域走势与排名
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={trendTab === 'national'}
                          className={trendTab === 'national' ? 'active' : ''}
                          onClick={() => setTrendTab('national')}
                        >
                          全国集合曲线
                        </button>
                      </div>
                    </div>
                  </div>

                  {trendTab === 'regional' ? (
                    <RegionalTrendPanel
                      regions={regionSummaries}
                      catalogPoints={catalogPoints}
                      selectedRegion={selectedRegionSummary?.region || ''}
                      timeIndex={timeIndex}
                      onSelectRegion={setSelectedRegion}
                      onSelectTimeIndex={setTimeIndex}
                    />
                  ) : (
                    <>
                      <PowerChart
                        series={activeSeries}
                        selected={timeIndex}
                        tone={scope === 'distributed' ? 'amber' : 'brand'}
                        overlaySeries={scope === 'all' ? distSeries : undefined}
                        onSelectIndex={setTimeIndex}
                      />
                      <div className="outlook-chart-readout">
                        <div>
                          <span>P50 中心预测</span>
                          <strong>
                            {gwFromKw(selectedPoint?.p50_kw)} <small>GW</small>
                          </strong>
                        </div>
                        <div>
                          <span>P10—P90 区间</span>
                          <strong>
                            {gwFromKw(selectedPoint?.p10_kw)}—{gwFromKw(selectedPoint?.p90_kw)} <small>GW</small>
                          </strong>
                        </div>
                        <div>
                          <span>{isLastHour ? '当小时变化' : '未来 1 小时变化'}</span>
                          <strong>{powerLabel(selectedRamp, true)}</strong>
                        </div>
                      </div>
                      <div className="outlook-models">
                        {models.map(([id, label]) => (
                          <span key={id}>
                            <i className={id} />
                            {label}
                          </span>
                        ))}
                        {scope === 'all' && distSeries.length > 0 && (
                          <span>
                            <i style={{ background: '#ff7d00' }} />
                            虚线：独立分布式光伏
                          </span>
                        )}
                        <span className="outlook-model-note">最大小时爬坡 {gwFromKw(maxRamp)} GW</span>
                      </div>
                    </>
                  )}
                </article>
              </section>
            </>
          )}

          {activeTab === 'distributed' && dpv && (
            <div className="outlook-tab-panel" role="tabpanel" aria-label="分布式光伏台账模块">
              {distSeries.length > 0 && (
                <article className="outlook-card outlook-dpv-chart-card">
                  <div className="outlook-card-head">
                    <div>
                      <span className="outlook-card-kicker dpv-kicker">DISTRIBUTED PV ENSEMBLE · 24H 逐县聚合曲线</span>
                      <h2>全国独立分布式光伏 24 小时功率预测曲线</h2>
                    </div>
                    <span className="outlook-time">
                      {timeLabel(selectedDistPoint?.time)} · 点击曲线联动下方 31 省实时出力
                    </span>
                  </div>
                  <PowerChart
                    series={distSeries}
                    selected={timeIndex}
                    tone="amber"
                    onSelectIndex={setTimeIndex}
                  />
                  <div className="outlook-chart-readout">
                    <div>
                      <span>分布式 P50 中心预测</span>
                      <strong>
                        {gwFromKw(selectedDistPoint?.p50_kw)} <small>GW</small>
                      </strong>
                    </div>
                    <div>
                      <span>P10—P90 区间</span>
                      <strong>
                        {gwFromKw(selectedDistPoint?.p10_kw)}—{gwFromKw(selectedDistPoint?.p90_kw)} <small>GW</small>
                      </strong>
                    </div>
                    <div>
                      <span>{isLastHour ? '当小时变化' : '未来 1 小时变化'}</span>
                      <strong>{powerLabel(selectedDistRamp, true)}</strong>
                    </div>
                  </div>
                  <div className="outlook-models">
                    {models.map(([id, label]) => (
                      <span key={id}>
                        <i className={id} />
                        {label}
                      </span>
                    ))}
                    <span className="outlook-model-note">分布式最大小时爬坡 {gwFromKw(maxDistRamp)} GW</span>
                  </div>
                </article>
              )}

              <DistributedPvPanel
                distributed={dpv}
                timeIndex={timeIndex}
                timeLabelText={timeLabel(selectedDistPoint?.time ?? selectedPoint?.time)}
                onOpenDownload={(preset) => {
                  setDatasetInitialScope(preset);
                  setDatasetModalOpen(true);
                }}
              />
            </div>
          )}

          {data.errors.length > 0 && (
            <div className="outlook-footnote">部分模型暂不可用，当前结果已按可用模型汇总。</div>
          )}
        </>
      )}

      {broadcastModalOpen && (
        <div
          className="outlook-feed-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="每日新增场站播报"
          onClick={(e) => {
            if (e.target === e.currentTarget) setBroadcastModalOpen(false);
          }}
        >
          <div className="outlook-feed-modal">
            <div className="outlook-feed-modal-head">
              <div className="outlook-feed-modal-title">
                <span className="nsf-live-dot" aria-hidden="true" />
                <strong>每日新增场站播报</strong>
              </div>
              <button
                type="button"
                className="outlook-feed-modal-close"
                aria-label="关闭播报弹窗"
                onClick={() => setBroadcastModalOpen(false)}
              >
                ×
              </button>
            </div>
            <div className="outlook-feed-modal-body">
              <NewStationsFeed
                capacityUnit="MW"
                variant="full"
                embedded
                initialData={feedData}
                initialLoading={feedLoading}
                onOpenStation={
                  onOpenStation
                    ? (stationId) => {
                        setBroadcastModalOpen(false);
                        onOpenStation(stationId);
                      }
                    : undefined
                }
              />
            </div>
          </div>
        </div>
      )}

      <StationDatasetModal
        open={datasetModalOpen}
        onClose={() => setDatasetModalOpen(false)}
        email={email}
        onRequireLogin={onRequireLogin}
        onAuthExpired={onAuthExpired}
        initialDataset={datasetInitialScope}
      />
    </main>
  );
}
