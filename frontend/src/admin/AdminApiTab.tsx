import { useEffect, useMemo, useRef, useState } from 'react';
import { fetchJson } from '../net';
import { IconSearch } from './AdminIcons';
import AdminPagination from './AdminPagination';
import {
  fmtCompactNum,
  fmtDateTime,
  type ApiLogRow,
  type ApiLogsResponse,
  type ApiStatsData,
  type PaginationMeta,
} from './types';

type TrendKey = 'data_calls' | 'tile_calls' | 'errors';
type RankTab = 'data' | 'tiles';
type ClientFilter = '' | 'rest' | 'tile' | 'cli' | 'mcp';

const TREND_SERIES: { key: TrendKey; label: string; unit: string; color: string }[] = [
  { key: 'data_calls', label: '数据与 AI', unit: '次', color: '#2563eb' },
  { key: 'tile_calls', label: '气象瓦片', unit: '张', color: '#0d9488' },
  { key: 'errors', label: '异常请求', unit: '次', color: '#dc2626' },
];

const CHANNEL_META: Record<string, { label: string; short: string; color: string; badge: string }> = {
  rest: { label: 'REST 数据', short: 'REST', color: '#2563eb', badge: 'admin-badge-blue' },
  tile: { label: '气象瓦片', short: 'TILE', color: '#0d9488', badge: 'admin-badge-teal' },
  cli: { label: 'CLI 工具', short: 'CLI', color: '#16a34a', badge: 'admin-badge-green' },
  mcp: { label: 'MCP AI', short: 'MCP', color: '#7c3aed', badge: 'admin-badge-purple' },
};

const ENDPOINT_LABELS: Record<string, string> = {
  '/api/v1/meteo/weather': '城市天气',
  '/api/v1/meteo/forecast': '多模型数值预报',
  '/api/v1/meteo/warnings': '实时灾害预警',
  '/api/v1/meteo/archive': '历史再分析',
  '/api/v1/meteo/ensemble': '51 成员集合预报',
  '/api/v1/meteo/compare': '多模型分歧对比',
  '/api/v1/meteo/elevation': '90m 海拔高程',
  '/api/v1/meteo/spot-price': '省级现货电价',
  '/api/v1/meteo/power-forecast': '新能源功率预测',
  '/api/v1/energy/spot-forecast': '日前电价预测',
  '/api/v1/energy/trading-briefing': '盘前交易晨报',
  '/api/v1/grid/dispatch': '电网调度消纳',
  '/api/v1/grid/watersheds': '流域水文与核电',
  '/api/v1/meteo/tiles/catalog': '瓦片目录',
  '/api/v1/meteo/tiles/meta': '瓦片时间轴元数据',
  '/api/v1/meteo/tiles/legend': '瓦片色带图例',
  '/api/v1/meteo/tiles': '东亚气象瓦片',
  '/api/v1/meteo/grid/catalog': '原始格点目录',
  '/api/v1/meteo/grid/meta': '原始格点元数据',
  '/api/v1/meteo/grid': '东亚原始气象格点',
};

const TILE_MODEL_LABELS: Record<string, string> = {
  ifs01: 'ECMWF 9km',
  grapes: 'GRAPES 13km',
  ifs025: 'ECMWF 25km',
  aifs: 'ECMWF AIFS',
  himawari9: '葵花-9 卫星',
  auto: '自动优选',
};

const TILE_LAYER_LABELS: Record<string, string> = {
  temperature: '2m 气温',
  wind: '10m 风速',
  wind_100m: '100m 风速',
  precipitation: '时段降水',
  humidity: '相对湿度',
  pressure: '海平面气压',
  cloud: '总云量',
  radiation: '短波辐射',
  sat_truecolor: '真彩色云图',
  sat_infrared: '红外亮温',
  tiles: '东亚瓦片',
};

function labelEndpoint(ep: string): string {
  if (ENDPOINT_LABELS[ep]) return ENDPOINT_LABELS[ep];
  if (ep.startsWith('/mcp/')) return `MCP · ${ep.slice(5)}`;
  return ep;
}

function labelTileTarget(model: string, layer: string): string {
  const m = TILE_MODEL_LABELS[model] || model;
  const l = TILE_LAYER_LABELS[layer] || layer;
  return `${m} · ${l}`;
}

function ApiTrendChart({
  daily,
  metric,
}: {
  daily: ApiStatsData['daily'];
  metric: TrendKey;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(960);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const meta = TREND_SERIES.find((m) => m.key === metric) ?? TREND_SERIES[0];

  const rows = useMemo(
    () =>
      daily.map((d) => ({
        day: d.day,
        data_calls: d.data_calls ?? Math.max(0, d.calls - (d.tile_calls ?? 0)),
        tile_calls: d.tile_calls ?? 0,
        errors: d.errors ?? 0,
      })),
    [daily],
  );

  const values = useMemo(() => rows.map((r) => r[metric]), [rows, metric]);
  const maxVal = Math.max(4, ...values);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const update = () => {
      const w = Math.round(el.clientWidth);
      if (w > 100) setWidth(w);
    };
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const W = width;
  const H = 224;
  const padL = 50;
  const padR = 18;
  const padT = 18;
  const padB = 28;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;

  const pts = rows.map((r, i) => {
    const x = rows.length <= 1 ? padL + innerW / 2 : padL + (i / (rows.length - 1)) * innerW;
    const y = padT + innerH - (r[metric] / maxVal) * innerH;
    return { x, y, item: r };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const areaPath = pts.length
    ? `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + innerH).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + innerH).toFixed(1)} Z`
    : '';

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => ({
    val: Math.round(maxVal * ratio),
    y: padT + innerH - ratio * innerH,
  }));

  const stepLabel = Math.max(1, Math.ceil(rows.length / Math.max(4, Math.floor(innerW / 72))));
  const hovered = hoverIdx !== null ? pts[hoverIdx] : null;
  const tipOnLeft = hovered ? hovered.x > W * 0.55 : false;
  const gradId = `adm-api-grad-${metric}`;

  return (
    <div ref={wrapRef} className="admin-chart-wrap admin-chart-wrap-sm" onMouseLeave={() => setHoverIdx(null)}>
      <svg className="admin-chart-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="API 调用趋势图">
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={meta.color} stopOpacity="0.18" />
            <stop offset="100%" stopColor={meta.color} stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {yTicks.map((t, i) => (
          <g key={i}>
            <line
              x1={padL}
              y1={t.y}
              x2={W - padR}
              y2={t.y}
              stroke="#eef1f6"
              strokeWidth="1"
              strokeDasharray={i === 0 ? undefined : '3 3'}
            />
            <text x={padL - 8} y={t.y + 4} textAnchor="end" fontSize="11" fill="#8490a3">
              {t.val >= 1000 ? fmtCompactNum(t.val) : t.val}
            </text>
          </g>
        ))}

        {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
        {linePath && (
          <path
            d={linePath}
            fill="none"
            stroke={meta.color}
            strokeWidth="2.1"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        )}

        {hovered && (
          <line
            x1={hovered.x}
            y1={padT}
            x2={hovered.x}
            y2={padT + innerH}
            stroke={meta.color}
            strokeOpacity="0.45"
            strokeWidth="1.2"
            strokeDasharray="3 3"
          />
        )}

        {pts.map((p, i) => (
          <g key={p.item.day}>
            {(i % stepLabel === 0 || i === pts.length - 1) && (
              <text x={p.x} y={H - 7} textAnchor="middle" fontSize="11" fill="#8490a3">
                {p.item.day.slice(5)}
              </text>
            )}
            <circle
              cx={p.x}
              cy={p.y}
              r={hoverIdx === i ? 4.6 : 2.6}
              fill="#ffffff"
              stroke={meta.color}
              strokeWidth="2"
            />
            <rect
              x={p.x - innerW / Math.max(rows.length, 1) / 2}
              y={padT}
              width={innerW / Math.max(rows.length, 1)}
              height={innerH}
              fill="transparent"
              onMouseEnter={() => setHoverIdx(i)}
            />
          </g>
        ))}
      </svg>

      {hovered && (
        <div
          className="admin-chart-tip"
          style={tipOnLeft ? { left: padL + 8, right: 'auto' } : { right: padR + 4, left: 'auto' }}
        >
          <span>{hovered.item.day}</span>
          <span>数据 {hovered.item.data_calls.toLocaleString('zh-CN')} 次</span>
          <span>瓦片 {hovered.item.tile_calls.toLocaleString('zh-CN')} 张</span>
          <span>异常 {hovered.item.errors.toLocaleString('zh-CN')} 次</span>
        </div>
      )}
    </div>
  );
}

export default function AdminApiTab({
  apiStats,
  refreshNonce = 0,
}: {
  apiStats: ApiStatsData;
  refreshNonce?: number;
}) {
  const [trendKey, setTrendKey] = useState<TrendKey>('data_calls');
  const [rankTab, setRankTab] = useState<RankTab>('data');
  const [clientFilter, setClientFilter] = useState<ClientFilter>('');
  const [logQuery, setLogQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [logs, setLogs] = useState<ApiLogRow[]>(apiStats.recent_logs);
  const [pagination, setPagination] = useState<PaginationMeta>(
    apiStats.logs_pagination ?? {
      total: apiStats.recent_logs.length,
      page: 1,
      page_size: 20,
      total_pages: 1,
    },
  );
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState('');
  const logsSectionRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(logQuery.trim());
      setPage(1);
    }, 260);
    return () => window.clearTimeout(timer);
  }, [logQuery]);

  // 周期切换时回到第 1 页
  useEffect(() => {
    setPage(1);
  }, [apiStats.days]);

  useEffect(() => {
    const isDefaultSnapshot =
      !debouncedQuery && !errorsOnly && !clientFilter && page === 1 && pageSize === 20;
    if (isDefaultSnapshot) {
      setLogs(apiStats.recent_logs);
      setPagination(
        apiStats.logs_pagination ?? {
          total: apiStats.recent_logs.length,
          page: 1,
          page_size: 20,
          total_pages: 1,
        },
      );
      setLogsError('');
      setLogsLoading(false);
      return;
    }

    const abort = new AbortController();
    setLogsLoading(true);
    setLogsError('');
    const qs = new URLSearchParams({
      days: String(apiStats.days),
      errors_only: errorsOnly ? 'true' : 'false',
      page: String(page),
      page_size: String(pageSize),
    });
    if (clientFilter) qs.set('client_type', clientFilter);
    if (debouncedQuery) qs.set('q', debouncedQuery);

    fetchJson<ApiLogsResponse>(`/api/admin/api-logs?${qs}`, {
      cache: 'no-store',
      signal: abort.signal,
    })
      .then((res) => {
        if (abort.signal.aborted) return;
        setLogs(res.items || []);
        setPagination({
          total: res.total,
          page: res.page,
          page_size: res.page_size,
          total_pages: res.total_pages,
        });
        if (res.page !== page) setPage(res.page);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setLogsError(e instanceof Error ? e.message : '加载 API 请求日志失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setLogsLoading(false);
      });

    return () => abort.abort();
  }, [apiStats, refreshNonce, debouncedQuery, errorsOnly, clientFilter, page, pageSize]);

  const dataCalls =
    apiStats.summary.data_calls ??
    Math.max(0, apiStats.summary.total_calls - (apiStats.summary.tile_calls ?? 0));
  const tileCalls = apiStats.summary.tile_calls ?? 0;
  const activeTileKeys = apiStats.summary.active_tile_keys ?? 0;
  const errHigh = apiStats.summary.error_rate >= 5;
  const tileLayers = apiStats.tile_layers ?? [];
  const totalClientsCount = Math.max(
    1,
    apiStats.clients.reduce((sum, c) => sum + c.count, 0),
  );
  const maxUserCalls = Math.max(1, ...apiStats.top_users.map((u) => u.calls));

  const drillDownLogs = (queryText: string, nextClient?: ClientFilter) => {
    setLogQuery(queryText);
    setDebouncedQuery(queryText);
    if (nextClient !== undefined) setClientFilter(nextClient);
    setPage(1);
    logsSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <>
      {/* 1. 双轨核心 KPI（数据与 AI 接口 vs 鉴权气象瓦片） */}
      <div className="admin-kpi-grid">
        <div className="admin-kpi">
          <span className="admin-kpi-label">近 {apiStats.days} 天数据与 AI 调用</span>
          <span className="admin-kpi-val">
            {dataCalls.toLocaleString('zh-CN')}
            <span className="admin-kpi-unit">次</span>
          </span>
          <span className="admin-kpi-sub">异常 {apiStats.summary.total_errors.toLocaleString('zh-CN')} 次</span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">近 {apiStats.days} 天气象瓦片调用</span>
          <span className="admin-kpi-val" style={{ color: '#0f766e' }}>
            {tileCalls.toLocaleString('zh-CN')}
            <span className="admin-kpi-unit">张</span>
          </span>
          <span className="admin-kpi-sub">专用 Key {activeTileKeys} 个</span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">数据缓存命中率</span>
          <span className="admin-kpi-val" style={{ color: '#008a24' }}>
            {apiStats.summary.cache_hit_rate}%
          </span>
          <div className="admin-meter-track">
            <div
              className="admin-meter-fill is-ok"
              style={{ width: `${Math.min(100, Math.max(0, apiStats.summary.cache_hit_rate))}%` }}
            />
          </div>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">错误率 / P95 延迟</span>
          <div className="admin-kpi-pair">
            <span className="admin-kpi-val" style={{ color: errHigh ? '#cb2634' : undefined }}>
              {apiStats.summary.error_rate}%
            </span>
            <span className="admin-kpi-sep">/</span>
            <span className="admin-kpi-val">
              {apiStats.summary.p95_latency_ms}
              <span className="admin-kpi-unit">ms</span>
            </span>
          </div>
          <span className="admin-kpi-sub">平均延迟 {apiStats.summary.avg_latency_ms} ms</span>
        </div>
      </div>

      {/* 2. 近 N 天调用趋势 + 通道占比分段条 */}
      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">近 {apiStats.days} 天调用趋势</h2>
          <div className="admin-metric-pills">
            {TREND_SERIES.map((m) => (
              <button
                key={m.key}
                type="button"
                className={`admin-metric-pill ${trendKey === m.key ? 'active' : ''}`}
                onClick={() => setTrendKey(m.key)}
              >
                <span className="admin-dot" style={{ background: m.color }} />
                {m.label}
              </button>
            ))}
          </div>
        </div>

        <ApiTrendChart daily={apiStats.daily} metric={trendKey} />

        {apiStats.clients.length > 0 && (
          <div className="admin-channel-strip">
            <div className="admin-seg-bar" role="presentation">
              {apiStats.clients.map((cl) => {
                const info = CHANNEL_META[cl.client] ?? {
                  label: cl.client.toUpperCase(),
                  short: cl.client.toUpperCase(),
                  color: '#64748b',
                  badge: 'admin-badge-gray',
                };
                const pct = (cl.count / totalClientsCount) * 100;
                return (
                  <span
                    key={cl.client}
                    className="admin-seg-piece"
                    style={{ width: `${Math.max(pct, cl.count > 0 ? 1.5 : 0)}%`, background: info.color }}
                    title={`${info.label}: ${cl.count.toLocaleString('zh-CN')} (${cl.share ?? pct.toFixed(1)}%)`}
                  />
                );
              })}
            </div>

            <div className="admin-seg-legend">
              {apiStats.clients.map((cl) => {
                const info = CHANNEL_META[cl.client] ?? {
                  label: cl.client.toUpperCase(),
                  short: cl.client.toUpperCase(),
                  color: '#64748b',
                  badge: 'admin-badge-gray',
                };
                const pct = cl.share ?? Number(((cl.count / totalClientsCount) * 100).toFixed(1));
                const isSelected = clientFilter === cl.client;
                return (
                  <button
                    key={cl.client}
                    type="button"
                    className={`admin-seg-legend-item ${isSelected ? 'active' : ''}`}
                    onClick={() => {
                      const next = isSelected ? '' : (cl.client as ClientFilter);
                      setClientFilter(next);
                      setPage(1);
                    }}
                  >
                    <span className="admin-dot" style={{ background: info.color }} />
                    <span>{info.label}</span>
                    <strong>{cl.count.toLocaleString('zh-CN')}</strong>
                    <span className="admin-seg-pct">{pct}%</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* 3. 等高双列排行：接口/瓦片分布 + 活跃调用用户 Top 10 */}
      <div className="admin-grid-2">
        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">接口与瓦片分布</h2>
            <div className="admin-metric-pills">
              <button
                type="button"
                className={`admin-metric-pill ${rankTab === 'data' ? 'active' : ''}`}
                onClick={() => setRankTab('data')}
              >
                数据与 AI ({apiStats.endpoints.length})
              </button>
              <button
                type="button"
                className={`admin-metric-pill ${rankTab === 'tiles' ? 'active' : ''}`}
                onClick={() => setRankTab('tiles')}
              >
                气象瓦片 ({tileLayers.length})
              </button>
            </div>
          </div>

          {rankTab === 'data' ? (
            apiStats.endpoints.length ? (
              <div className="admin-table-wrap">
                <table className="admin-rank-table">
                  <thead>
                    <tr>
                      <th>接口</th>
                      <th className="is-num">调用量</th>
                      <th>占比</th>
                      <th className="is-num">错误率</th>
                      <th className="is-num">P95</th>
                    </tr>
                  </thead>
                  <tbody>
                    {apiStats.endpoints.slice(0, 10).map((ep) => {
                      const pct = ep.share ?? 0;
                      const errRate = ep.error_rate ?? 0;
                      return (
                        <tr
                          key={ep.endpoint}
                          className="admin-rank-row-clickable"
                          onClick={() => drillDownLogs(ep.endpoint, '')}
                        >
                          <td>
                            <div className="admin-ep-cell">
                              <span className="admin-ep-name">{labelEndpoint(ep.endpoint)}</span>
                              <span className="admin-ep-path">{ep.endpoint}</span>
                            </div>
                          </td>
                          <td className="is-num admin-mono">{ep.count.toLocaleString('zh-CN')}</td>
                          <td>
                            <div className="admin-mini-share">
                              <div className="admin-mini-bar">
                                <span style={{ width: `${Math.max(pct, ep.count > 0 ? 3 : 0)}%` }} />
                              </div>
                              <span className="admin-mini-pct">{pct}%</span>
                            </div>
                          </td>
                          <td className={`is-num admin-mono ${errRate >= 5 ? 'is-err' : ''}`}>
                            {errRate > 0 ? `${errRate}%` : '0%'}
                          </td>
                          <td className="is-num admin-mono">{ep.p95_ms ?? ep.avg_ms ?? 0} ms</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="admin-empty">暂无接口调用记录</div>
            )
          ) : tileLayers.length ? (
            <div className="admin-table-wrap">
              <table className="admin-rank-table">
                <thead>
                  <tr>
                    <th>数据源 / 图层</th>
                    <th className="is-num">瓦片张数</th>
                    <th>占比</th>
                  </tr>
                </thead>
                <tbody>
                  {tileLayers.slice(0, 10).map((tl) => (
                    <tr
                      key={tl.key}
                      className="admin-rank-row-clickable"
                      onClick={() => drillDownLogs(tl.key, 'tile')}
                    >
                      <td>
                        <div className="admin-ep-cell">
                          <span className="admin-ep-name">{labelTileTarget(tl.model, tl.layer)}</span>
                          <span className="admin-ep-path">{tl.key}</span>
                        </div>
                      </td>
                      <td className="is-num admin-mono">{tl.count.toLocaleString('zh-CN')} 张</td>
                      <td>
                        <div className="admin-mini-share">
                          <div className="admin-mini-bar is-tile">
                            <span style={{ width: `${Math.max(tl.share, tl.count > 0 ? 3 : 0)}%` }} />
                          </div>
                          <span className="admin-mini-pct">{tl.share}%</span>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="admin-empty">近 {apiStats.days} 天暂无鉴权瓦片调用</div>
          )}
        </div>

        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">活跃调用用户 Top 10</h2>
          </div>
          {apiStats.top_users.length ? (
            <div className="admin-table-wrap">
              <table className="admin-rank-table">
                <thead>
                  <tr>
                    <th style={{ width: 34 }}>#</th>
                    <th>用户</th>
                    <th className="is-num">数据</th>
                    <th className="is-num">瓦片</th>
                    <th className="is-num">异常</th>
                  </tr>
                </thead>
                <tbody>
                  {apiStats.top_users.map((u, idx) => {
                    const uData = u.data_calls ?? Math.max(0, u.calls - (u.tile_calls ?? 0));
                    const uTile = u.tile_calls ?? 0;
                    const pct = Math.max(2, Math.round((u.calls / maxUserCalls) * 100));
                    return (
                      <tr
                        key={u.id}
                        className="admin-rank-row-clickable"
                        onClick={() => drillDownLogs(u.email)}
                      >
                        <td>
                          <span className={`admin-rank-num ${idx < 3 ? 'is-top' : ''}`}>{idx + 1}</span>
                        </td>
                        <td>
                          <div className="admin-ep-cell">
                            <span className="admin-ep-name">{u.email}</span>
                            <div className="admin-mini-bar admin-mini-bar-wide">
                              <span style={{ width: `${pct}%` }} />
                            </div>
                          </div>
                        </td>
                        <td className="is-num admin-mono">{uData.toLocaleString('zh-CN')}</td>
                        <td className="is-num admin-mono is-teal">
                          {uTile > 0 ? uTile.toLocaleString('zh-CN') : '—'}
                        </td>
                        <td className={`is-num admin-mono ${u.errors > 0 ? 'is-err' : ''}`}>
                          {u.errors > 0 ? u.errors.toLocaleString('zh-CN') : '0'}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="admin-empty">暂无用户调用</div>
          )}
        </div>
      </div>

      {/* 4. 最近 API 请求明细日志 */}
      <div ref={logsSectionRef} className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">最近 API 请求明细日志</h2>
          <div className="admin-toolbar-left">
            <div className="admin-filter-pills" role="group" aria-label="调用方式筛选">
              {(
                [
                  ['', '全部'],
                  ['rest', 'REST'],
                  ['tile', '瓦片'],
                  ['cli', 'CLI'],
                  ['mcp', 'MCP'],
                ] as [ClientFilter, string][]
              ).map(([val, label]) => (
                <button
                  key={val || 'all'}
                  type="button"
                  className={`admin-filter-pill ${clientFilter === val ? 'active' : ''}`}
                  onClick={() => {
                    setClientFilter(val);
                    setPage(1);
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="admin-search-box">
              <span className="admin-search-ico">
                <IconSearch size={14} />
              </span>
              <input
                type="search"
                className="admin-input"
                placeholder="筛选邮箱、接口或参数…"
                value={logQuery}
                onChange={(e) => setLogQuery(e.target.value)}
              />
            </div>
            <label className="admin-check-label">
              <input
                type="checkbox"
                checked={errorsOnly}
                onChange={(e) => {
                  setErrorsOnly(e.target.checked);
                  setPage(1);
                }}
              />
              <span>仅看异常</span>
            </label>
          </div>
        </div>

        {logsError && (
          <div className="admin-error" role="alert" style={{ marginBottom: 12 }}>
            {logsError}
          </div>
        )}

        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>用户</th>
                <th>方式</th>
                <th>接口</th>
                <th>状态</th>
                <th>耗时</th>
                <th>缓存</th>
                <th>参数摘要</th>
              </tr>
            </thead>
            <tbody>
              {logs.length ? (
                logs.map((l) => {
                  const ch = CHANNEL_META[l.client_type] ?? {
                    label: l.client_type,
                    short: l.client_type.toUpperCase(),
                    color: '#64748b',
                    badge: 'admin-badge-gray',
                  };
                  return (
                    <tr key={l.id}>
                      <td>{fmtDateTime(l.created_at)}</td>
                      <td>{l.email}</td>
                      <td>
                        <span className={`admin-badge ${ch.badge}`}>{ch.short}</span>
                      </td>
                      <td className="admin-mono">{l.endpoint}</td>
                      <td>
                        <span
                          className={`admin-badge admin-badge-dot ${
                            l.status_code < 400 ? 'admin-badge-green' : 'admin-badge-red'
                          }`}
                        >
                          {l.status_code}
                        </span>
                      </td>
                      <td>{l.latency_ms} ms</td>
                      <td>
                        <span className={`admin-badge ${l.cache_hit ? 'admin-badge-green' : 'admin-badge-gray'}`}>
                          {l.cache_hit ? 'HIT' : 'MISS'}
                        </span>
                      </td>
                      <td
                        className="admin-mono"
                        style={{ maxWidth: 280, overflow: 'hidden', textOverflow: 'ellipsis' }}
                        title={l.params_summary || ''}
                      >
                        {l.params_summary || '—'}
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={8} className="admin-empty">
                    {logsLoading
                      ? '正在加载请求日志…'
                      : debouncedQuery || errorsOnly || clientFilter
                        ? '无匹配的请求日志'
                        : '暂无日志记录'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <AdminPagination
          page={pagination.page}
          totalPages={pagination.total_pages}
          total={pagination.total}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(next) => {
            setPageSize(next);
            setPage(1);
          }}
          unitLabel="条日志"
          disabled={logsLoading}
        />
      </div>
    </>
  );
}
