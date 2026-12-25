import { useEffect, useMemo, useRef, useState } from 'react';
import type { MouseEvent as ReactMouseEvent } from 'react';
import { fetchJson } from './net';
import DistributedPvPanel, { type DistributedPvPayload } from './DistributedPvPanel';
import NewStationsFeed, { type NewStationsFeedResponse } from './NewStationsFeed';
import PowerOutlookMap, { type OutlookCatalogPoint, type ProvinceForecast } from './PowerOutlookMap';
import './power-outlook.css';
import './power-outlook-map.css';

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
type OutlookTab = 'overview' | 'distributed' | 'broadcast';
type RankViewMode = 'bars' | 'table';

const models: [string, string][] = [
  ['gfs', 'GFS'],
  ['grapes', 'GRAPES'],
  ['ifs', 'IFS'],
  ['aifs', 'AIFS'],
];

const mw = (value: number | undefined, d = 1) => (value == null ? '—' : (value / 1000).toFixed(d));
const gw = (value: number | undefined, d = 2) => (value == null ? '—' : (value / 1000000).toFixed(d));
const signedMw = (value: number | undefined) => (value == null ? '—' : `${value >= 0 ? '+' : ''}${mw(value)} MW`);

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

type RegionSummary = {
  region: string;
  members: OutlookStation[];
  stationCount: number;
  capacity: number;
  p10: number;
  p50: number;
  p90: number;
  ramp: number;
  confidence: number;
};

type CatalogPointResponse = { station_count: number; stations: OutlookCatalogPoint[] };

const forwardRamp = (series: PowerPoint[], index: number) => {
  if (!series.length) return 0;
  const i = Math.min(index, series.length - 1);
  return series[i + 1]?.ramp_kw ?? series[i]?.ramp_kw ?? 0;
};

const summarizeRegions = (
  stations: OutlookStation[],
  timeIndex: number,
  forecastRegions?: RegionForecast[],
): RegionSummary[] =>
  forecastRegions?.length
    ? forecastRegions.map((item) => {
        const point = item.series[Math.min(timeIndex, Math.max(item.series.length - 1, 0))];
        return {
          region: item.region,
          members: [],
          stationCount: item.station_count,
          capacity: item.capacity_kw,
          p10: point?.p10_kw ?? 0,
          p50: point?.p50_kw ?? 0,
          p90: point?.p90_kw ?? 0,
          ramp: forwardRamp(item.series, timeIndex),
          confidence: point?.confidence ?? 0,
        };
      })
    : regionOrder
        .map((region) => {
          const members = stations.filter((item) => regionForProvince(item.station.province) === region);
          const points = members
            .map((item) => item.series[Math.min(timeIndex, item.series.length - 1)])
            .filter((item): item is PowerPoint => Boolean(item));
          const capacity = members.reduce((sum, item) => sum + item.station.capacity_kw, 0);
          return {
            region,
            members,
            stationCount: members.length,
            capacity,
            p10: points.reduce((sum, item) => sum + item.p10_kw, 0),
            p50: points.reduce((sum, item) => sum + item.p50_kw, 0),
            p90: points.reduce((sum, item) => sum + item.p90_kw, 0),
            ramp: members.reduce((sum, item) => sum + forwardRamp(item.series, timeIndex), 0),
            confidence: points.length
              ? Math.round(points.reduce((sum, item) => sum + item.confidence, 0) / points.length)
              : 0,
          };
        })
        .filter((item) => item.members.length > 0);

const catalogRegionCount = (points: OutlookCatalogPoint[], region: string) =>
  points.filter((item) => regionForProvince(item.province) === region).length;

function RegionalPowerRanking({
  regions,
  catalogPoints,
  selectedRegion,
  onSelect,
}: {
  regions: RegionSummary[];
  catalogPoints: OutlookCatalogPoint[];
  selectedRegion: string;
  onSelect: (region: string) => void;
}) {
  const total = regions.reduce((sum, item) => sum + item.p50, 0);
  const maxOutput = Math.max(...regions.map((item) => item.p50), 1);
  return (
    <div className="outlook-ranking-content" aria-label="区域功率排名">
      <div className="outlook-map-ranking-head">
        <span>区域排名</span>
        <span>当前出力 · 未来1h变化</span>
      </div>
      {regions.map((group, index) => {
        const active = group.region === selectedRegion;
        const share = total ? Math.round((group.p50 / total) * 100) : 0;
        const catalogCount = group.stationCount || catalogRegionCount(catalogPoints, group.region);
        return (
          <button
            key={group.region}
            type="button"
            className={`outlook-map-rank ${active ? 'active' : ''}`}
            onClick={() => onSelect(group.region)}
          >
            <span className="outlook-map-rank-index">{String(index + 1).padStart(2, '0')}</span>
            <span className="outlook-map-rank-name">
              <strong>{group.region}</strong>
              <small>
                集中式 {catalogCount.toLocaleString('zh-CN')} 座 · {share}% 全国
              </small>
            </span>
            <span className="outlook-map-rank-bar">
              <i style={{ width: `${Math.max(4, (group.p50 / Math.max(maxOutput, 1)) * 100)}%` }} />
            </span>
            <span className="outlook-map-rank-value">
              {mw(group.p50)} <small>MW</small>
            </span>
            <span className={`outlook-map-rank-ramp ${group.ramp < 0 ? 'down' : ''}`}>
              {signedMw(group.ramp)}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function RegionalCompactTable({
  regions,
  catalogPoints,
  selectedRegion,
  onSelect,
}: {
  regions: RegionSummary[];
  catalogPoints: OutlookCatalogPoint[];
  selectedRegion: string;
  onSelect: (region: string) => void;
}) {
  return (
    <div className="outlook-rank-table-wrap" aria-label="区域预测明细表">
      <table className="outlook-rank-compact-table">
        <thead>
          <tr>
            <th>区域</th>
            <th>当前出力</th>
            <th>装机</th>
            <th>1h变化</th>
            <th>一致</th>
          </tr>
        </thead>
        <tbody>
          {regions.map((group) => {
            const active = group.region === selectedRegion;
            const count = group.stationCount || catalogRegionCount(catalogPoints, group.region);
            return (
              <tr
                key={group.region}
                className={active ? 'active' : ''}
                tabIndex={0}
                onClick={() => onSelect(group.region)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelect(group.region);
                  }
                }}
              >
                <td>
                  <strong>{group.region}</strong>
                  <small>{count.toLocaleString('zh-CN')} 站</small>
                </td>
                <td>
                  <b className="outlook-table-number">{mw(group.p50)}</b>
                  <small>MW</small>
                </td>
                <td>
                  <span className="outlook-table-muted">{gw(group.capacity, 1)} GW</span>
                </td>
                <td>
                  <b className={`outlook-table-number ${group.ramp < 0 ? 'down' : 'up'}`}>
                    {signedMw(group.ramp)}
                  </b>
                </td>
                <td>
                  <span className="outlook-table-confidence">{group.confidence}%</span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function PowerOutlook({ onOpenStation }: { onOpenStation?: (stationId: string) => void } = {}) {
  const [data, setData] = useState<Outlook | null>(null);
  const [catalogPoints, setCatalogPoints] = useState<OutlookCatalogPoint[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [retryKey, setRetryKey] = useState(0);
  const [timeIndex, setTimeIndex] = useState(0);
  const [selectedRegion, setSelectedRegion] = useState('');
  const [scope, setScope] = useState<OutlookScope>('all');
  const [activeTab, setActiveTab] = useState<OutlookTab>('overview');
  const [rankView, setRankView] = useState<RankViewMode>('bars');
  const [alertsExpanded, setAlertsExpanded] = useState(false);
  const [alertFlash, setAlertFlash] = useState(false);
  const [feedData, setFeedData] = useState<NewStationsFeedResponse | null>(null);
  const [feedLoading, setFeedLoading] = useState(true);
  const alertCardRef = useRef<HTMLElement | null>(null);
  const flashTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    setError('');
    fetchJson<Outlook>('/api/power-outlook?hours=24&limit=12', {
      signal: abort.signal,
      timeout: 60000,
      retries: 2,
    })
      .then((body) => {
        if (!body) throw new Error('新能源态势接口返回为空');
        const initialRegions = summarizeRegions(body.stations, 0, body.regions);
        setData(body);
        setTimeIndex(0);
        setSelectedRegion((current) =>
          initialRegions.some((item) => item.region === current) ? current : initialRegions[0]?.region || '',
        );
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '新能源态势读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [retryKey]);

  useEffect(() => {
    const abort = new AbortController();
    fetchJson<CatalogPointResponse>('/api/power-outlook/stations', {
      signal: abort.signal,
      timeout: 25000,
      retries: 2,
    })
      .then((body) => {
        if (!abort.signal.aborted) setCatalogPoints(body?.stations || []);
      })
      .catch(() => {
        if (!abort.signal.aborted) setCatalogPoints([]);
      });
    return () => abort.abort();
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    setFeedLoading(true);
    fetchJson<NewStationsFeedResponse>('/api/stations/new-feed?days=30&limit=60', {
      signal: abort.signal,
      timeout: 15000,
      retries: 1,
    })
      .then((body) => {
        if (!abort.signal.aborted) setFeedData(body ?? null);
      })
      .catch(() => {
        if (!abort.signal.aborted) setFeedData(null);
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
  const sr = data?.spatial_resolution;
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
    () => summarizeRegions(data?.stations ?? [], timeIndex, data?.regions),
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

  const spatialSubtitle = sr
    ? `集中式 ${sr.centralized_stations.toLocaleString('zh-CN')} 站按场站坐标（${sr.centralized_grid_cells.toLocaleString('zh-CN')} 格点）+ 独立分布式 ${sr.distributed_counties.toLocaleString('zh-CN')} 县按县中心（${sr.distributed_grid_cells.toLocaleString('zh-CN')} 格点）四模型集合`
    : '集中式大场站按坐标 + 独立 2,846 县分布式光伏四模型集合、区域贡献与爬坡预警';

  const centralizedCount = sr?.centralized_stations ?? (catalogPoints.length || data?.station_count || 0);
  const feedSummary = feedData?.summary;
  const broadcastBadge = feedSummary
    ? feedSummary.today_count > 0
      ? `今日 +${feedSummary.today_count}`
      : feedSummary.week_count > 0
        ? `近7日 +${feedSummary.week_count}`
        : feedSummary.total_synced_count > 0
          ? `累计 +${feedSummary.total_synced_count}`
          : ''
    : '';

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

  const visibleAlerts = alertsExpanded ? data?.alerts ?? [] : (data?.alerts ?? []).slice(0, 4);
  const selectedRegionStationCount =
    selectedRegionSummary?.stationCount ||
    (selectedRegionSummary ? catalogRegionCount(catalogPoints, selectedRegionSummary.region) : 0);

  return (
    <main className="outlook-page">
      <section className="outlook-heading">
        <div>
          <div className="outlook-eyebrow">新能源调度 · POWER RADAR</div>
          <h1>新能源态势</h1>
          <p>{spatialSubtitle}</p>
        </div>
        <div className="outlook-heading-right">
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
          <div className="outlook-source">
            更新时间　<span>{data ? timeLabel(data.generated_at) : '—'}</span>
          </div>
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
                {gw(activeCapacityKw)} <small>GW</small>
              </strong>
              {dpv && (
                <em className="outlook-kpi-sub">
                  {scope === 'all'
                    ? `集中 ${gw(totals?.capacity_kw, 1)} + 分布 ${dpv.total_distributed_gw.toFixed(1)} GW`
                    : scope === 'distributed'
                      ? `工商业 ${dpv.commercial_gw.toFixed(1)} / 户用 ${dpv.household_gw.toFixed(1)} GW`
                      : `独立分布式另计 ${dpv.total_distributed_gw.toFixed(1)} GW`}
                </em>
              )}
            </div>
            <div>
              <span>当前预测出力</span>
              <strong>
                {mw(selectedPoint?.p50_kw ?? totals?.current_kw)} <small>MW</small>
              </strong>
              {scope === 'all' && selectedDistPoint && (
                <em className="outlook-kpi-sub">含独立分布式 {mw(selectedDistPoint.p50_kw)} MW</em>
              )}
            </div>
            <div className={Math.abs(selectedRamp) > 0 ? 'accent' : ''}>
              <span>{isLastHour ? '当小时变化' : '下一小时爬坡'}</span>
              <strong>{signedMw(selectedRamp)}</strong>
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
                {centralizedCount > 0 && (
                  <span className="outlook-module-badge">
                    {centralizedCount.toLocaleString('zh-CN')} 站
                  </span>
                )}
              </button>

              {dpv && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'distributed'}
                  className={`outlook-module-tab is-dpv ${activeTab === 'distributed' ? 'active' : ''}`}
                  onClick={() => setActiveTab('distributed')}
                >
                  <span className="outlook-module-tab-label">分布式光伏台账</span>
                  <span className="outlook-module-badge">
                    {dpv.total_distributed_gw.toFixed(1)} GW · {(dpv.county_count ?? 2846).toLocaleString('zh-CN')} 县
                  </span>
                </button>
              )}

              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'broadcast'}
                className={`outlook-module-tab is-feed ${activeTab === 'broadcast' ? 'active' : ''}`}
                onClick={() => setActiveTab('broadcast')}
              >
                <i className="outlook-module-live-dot" aria-hidden="true" />
                <span className="outlook-module-tab-label">新增场站播报</span>
                {broadcastBadge && <span className="outlook-module-badge">{broadcastBadge}</span>}
              </button>
            </div>

            {activeTab !== 'broadcast' && activeSeries.length > 1 && (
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

          {activeTab === 'overview' && (
            <>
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
                  variant="compact"
                  initialData={feedData}
                  initialLoading={feedLoading}
                  onOpenStation={onOpenStation}
                  onViewAll={() => setActiveTab('broadcast')}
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
                  <article className="outlook-card outlook-ranking-card">
                    <div className="outlook-card-head outlook-ranking-head">
                      <div>
                        <span className="outlook-card-kicker">REGIONAL RANKING · 集中式</span>
                        <h2>区域功率排名</h2>
                      </div>
                      <div className="outlook-ranking-head-right">
                        <span className="outlook-time">
                          {mw(centSeries[Math.min(timeIndex, Math.max(0, centSeries.length - 1))]?.p50_kw)} MW
                        </span>
                        <div className="outlook-mini-switch" role="tablist" aria-label="区域展示形式">
                          <button
                            type="button"
                            role="tab"
                            aria-selected={rankView === 'bars'}
                            className={rankView === 'bars' ? 'active' : ''}
                            onClick={() => setRankView('bars')}
                          >
                            排名条
                          </button>
                          <button
                            type="button"
                            role="tab"
                            aria-selected={rankView === 'table'}
                            className={rankView === 'table' ? 'active' : ''}
                            onClick={() => setRankView('table')}
                          >
                            明细表
                          </button>
                        </div>
                      </div>
                    </div>

                    {rankView === 'bars' ? (
                      <RegionalPowerRanking
                        regions={regionSummaries}
                        catalogPoints={catalogPoints}
                        selectedRegion={selectedRegionSummary?.region || ''}
                        onSelect={setSelectedRegion}
                      />
                    ) : (
                      <RegionalCompactTable
                        regions={regionSummaries}
                        catalogPoints={catalogPoints}
                        selectedRegion={selectedRegionSummary?.region || ''}
                        onSelect={setSelectedRegion}
                      />
                    )}

                    {selectedRegionSummary && (
                      <div className="outlook-region-focus" aria-label="当前选中区域指标">
                        <div className="outlook-region-focus-top">
                          <span className="outlook-region-focus-tag">{selectedRegionSummary.region}区域</span>
                          <span className="outlook-region-focus-stations">
                            集中式 {selectedRegionStationCount.toLocaleString('zh-CN')} 座 · 一致性{' '}
                            <b>{selectedRegionSummary.confidence}%</b>
                          </span>
                        </div>
                        <div className="outlook-region-focus-metrics">
                          <span>
                            纳入容量 <strong>{gw(selectedRegionSummary.capacity)} GW</strong>
                          </span>
                          <span>
                            当前出力 <strong>{mw(selectedRegionSummary.p50)} MW</strong>
                          </span>
                          <span className={selectedRegionSummary.ramp < 0 ? 'down' : 'up'}>
                            1h变化 <strong>{signedMw(selectedRegionSummary.ramp)}</strong>
                          </span>
                        </div>
                      </div>
                    )}
                  </article>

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
                                    {alertRegion ? `${alertRegion} · ` : ''}
                                    {alert.station_name}
                                  </strong>
                                  <small>
                                    {timeLabel(alert.time)} · 置信度 {alert.confidence}%
                                  </small>
                                </span>
                                <b>
                                  {alert.ramp_mw > 0 ? '+' : ''}
                                  {alert.ramp_mw.toFixed(1)} MW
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

                <article className="outlook-card outlook-chart-card">
                  <div className="outlook-card-head">
                    <div>
                      <span className="outlook-card-kicker">NATIONAL ENSEMBLE</span>
                      <h2>{scopeTitle}</h2>
                    </div>
                    <span className="outlook-time">未来 {data.hours} 小时 · 点击曲线可切换时刻</span>
                  </div>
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
                        {mw(selectedPoint?.p50_kw)} <small>MW</small>
                      </strong>
                    </div>
                    <div>
                      <span>P10—P90 区间</span>
                      <strong>
                        {mw(selectedPoint?.p10_kw)}—{mw(selectedPoint?.p90_kw)} <small>MW</small>
                      </strong>
                    </div>
                    <div>
                      <span>{isLastHour ? '当小时变化' : '未来 1 小时变化'}</span>
                      <strong>{signedMw(selectedRamp)}</strong>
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
                    <span className="outlook-model-note">最大小时爬坡 {mw(maxRamp)} MW</span>
                  </div>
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
                        {mw(selectedDistPoint?.p50_kw)} <small>MW</small>
                      </strong>
                    </div>
                    <div>
                      <span>P10—P90 区间</span>
                      <strong>
                        {mw(selectedDistPoint?.p10_kw)}—{mw(selectedDistPoint?.p90_kw)} <small>MW</small>
                      </strong>
                    </div>
                    <div>
                      <span>{isLastHour ? '当小时变化' : '未来 1 小时变化'}</span>
                      <strong>{signedMw(selectedDistRamp)}</strong>
                    </div>
                  </div>
                  <div className="outlook-models">
                    {models.map(([id, label]) => (
                      <span key={id}>
                        <i className={id} />
                        {label}
                      </span>
                    ))}
                    <span className="outlook-model-note">分布式最大小时爬坡 {mw(maxDistRamp)} MW</span>
                  </div>
                </article>
              )}

              <DistributedPvPanel
                distributed={dpv}
                timeIndex={timeIndex}
                timeLabelText={timeLabel(selectedDistPoint?.time ?? selectedPoint?.time)}
              />
            </div>
          )}

          {activeTab === 'broadcast' && (
            <div className="outlook-tab-panel" role="tabpanel" aria-label="每日新增场站播报模块">
              <NewStationsFeed
                variant="full"
                initialData={feedData}
                initialLoading={feedLoading}
                onOpenStation={onOpenStation}
              />
            </div>
          )}

          {data.errors.length > 0 && (
            <div className="outlook-footnote">部分模型暂不可用，当前结果已按可用模型汇总。</div>
          )}
        </>
      )}
    </main>
  );
}
