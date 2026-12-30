import { useEffect, useState } from 'react';
import { IconSearch } from './admin/AdminIcons';
import AdminPagination from './admin/AdminPagination';
import { fmtBytes, fmtDateTime, type PaginationMeta } from './admin/types';
import { fetchJson } from './net';

export type DownloadLogRow = {
  id: number;
  user_id: number;
  email: string;
  auth_via: string;
  dataset: string;
  dataset_label: string;
  format: string;
  province: string;
  station_type: string;
  row_count: number;
  bytes_sent: number;
  ip: string;
  day: string;
  created_at: string;
};

export type DownloadStatsData = {
  days: number;
  today: string;
  summary: {
    total_downloads: number;
    total_unique_users: number;
    total_bytes: number;
    total_rows: number;
    today_downloads: number;
    yesterday_downloads: number;
    today_unique_users: number;
    period_downloads: number;
    period_unique_users: number;
    period_bytes: number;
    daily_limit: number;
  };
  daily: {
    day: string;
    downloads: number;
    unique_users: number;
    bytes_sent: number;
  }[];
  by_dataset: { key: string; label: string; count: number; share: number }[];
  by_format: { key: string; label: string; count: number; share: number }[];
  by_province: { province: string; count: number; share: number }[];
  by_auth: { key: string; label: string; count: number; share: number }[];
  top_users: {
    user_id: number;
    email: string;
    downloads: number;
    period_downloads: number;
    total_bytes: number;
    formats: string[];
    last_download_at: string;
  }[];
  recent_logs: DownloadLogRow[];
  logs_pagination?: PaginationMeta;
};

type DownloadLogsResp = PaginationMeta & {
  items: DownloadLogRow[];
};

type ChartMetric = 'downloads' | 'unique_users';

function fmtDelta(today: number, yesterday: number): string {
  if (yesterday === 0) return today > 0 ? `较昨日 +${today}` : '昨日无下载';
  const pct = ((today - yesterday) / yesterday) * 100;
  const sign = pct >= 0 ? '+' : '';
  return `较昨日 ${sign}${pct.toFixed(0)}%（昨 ${yesterday}）`;
}

function DownloadTrendChart({
  daily,
  metric,
}: {
  daily: DownloadStatsData['daily'];
  metric: ChartMetric;
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const w = 960;
  const h = 220;
  const padL = 44;
  const padR = 16;
  const padT = 22;
  const padB = 30;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const color = metric === 'unique_users' ? '#00B42A' : '#165DFF';
  const values = daily.map((d) => d[metric]);
  const maxVal = Math.max(1, ...values);
  const n = daily.length;
  const stepX = n > 1 ? plotW / (n - 1) : 0;

  const pts = daily.map((d, i) => {
    const x = padL + (n > 1 ? i * stepX : plotW / 2);
    const y = padT + plotH - (d[metric] / maxVal) * plotH;
    return { x, y, item: d };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ');
  const areaPath = pts.length
    ? `${linePath} L ${pts[pts.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${pts[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`
    : '';
  const yTicks = Array.from(new Set([0, Math.round(maxVal / 2), maxVal]));
  const labelStride = n <= 8 ? 1 : n <= 16 ? 2 : 5;
  const active = hoverIdx !== null ? pts[hoverIdx] : null;
  const tipOnLeft = active ? active.x > w * 0.55 : false;

  return (
    <div className="admin-chart-wrap" onMouseLeave={() => setHoverIdx(null)}>
      <svg viewBox={`0 0 ${w} ${h}`} className="admin-chart-svg" role="img" aria-label="数据集下载趋势图">
        <defs>
          <linearGradient id={`dl-grad-${metric}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.22" />
            <stop offset="100%" stopColor={color} stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {yTicks.map((tick, idx) => {
          const y = padT + plotH - (tick / maxVal) * plotH;
          return (
            <g key={idx}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="#EEF0F4" strokeDasharray="3 3" />
              <text x={padL - 8} y={y + 4} textAnchor="end" fontSize="11" fill="#86909C">
                {tick}
              </text>
            </g>
          );
        })}

        {areaPath && <path d={areaPath} fill={`url(#dl-grad-${metric})`} />}
        {linePath && (
          <path d={linePath} fill="none" stroke={color} strokeWidth="2.2" strokeLinejoin="round" strokeLinecap="round" />
        )}

        {active && (
          <line
            x1={active.x}
            y1={padT}
            x2={active.x}
            y2={padT + plotH}
            stroke={color}
            strokeOpacity="0.4"
            strokeDasharray="3 3"
          />
        )}

        {pts.map((p, i) => (
          <g key={p.item.day}>
            {(i % labelStride === 0 || i === n - 1) && (
              <text x={p.x} y={h - 8} textAnchor="middle" fontSize="11" fill="#86909C">
                {p.item.day.slice(5)}
              </text>
            )}
            <circle
              cx={p.x}
              cy={p.y}
              r={hoverIdx === i ? 4.8 : 2.8}
              fill="#FFFFFF"
              stroke={color}
              strokeWidth="2"
            />
            <rect
              x={p.x - Math.max(12, stepX / 2)}
              y={padT}
              width={Math.max(24, stepX)}
              height={plotH}
              fill="transparent"
              onMouseEnter={() => setHoverIdx(i)}
            />
          </g>
        ))}
      </svg>

      {active && (
        <div
          className="admin-chart-tip"
          style={tipOnLeft ? { left: padL + 8, right: 'auto' } : { right: padR + 4, left: 'auto' }}
        >
          <span>{active.item.day}</span>
          <span>下载 {active.item.downloads} 次</span>
          <span>去重 {active.item.unique_users} 人</span>
          <span>流量 {fmtBytes(active.item.bytes_sent)}</span>
        </div>
      )}
    </div>
  );
}

export default function AdminDownloadsTab({
  data,
  refreshNonce = 0,
}: {
  data: DownloadStatsData;
  refreshNonce?: number;
}) {
  const [chartMetric, setChartMetric] = useState<ChartMetric>('unique_users');
  const [logQuery, setLogQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [logs, setLogs] = useState<DownloadLogRow[]>(data.recent_logs);
  const [pagination, setPagination] = useState<PaginationMeta>(
    data.logs_pagination ?? {
      total: data.recent_logs.length,
      page: 1,
      page_size: 20,
      total_pages: 1,
    },
  );
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState('');

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(logQuery.trim());
      setPage(1);
    }, 260);
    return () => window.clearTimeout(timer);
  }, [logQuery]);

  useEffect(() => {
    const isDefaultSnapshot = !debouncedQuery && page === 1 && pageSize === 20;
    if (isDefaultSnapshot) {
      setLogs(data.recent_logs);
      setPagination(
        data.logs_pagination ?? {
          total: data.recent_logs.length,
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
      page: String(page),
      page_size: String(pageSize),
    });
    if (debouncedQuery) qs.set('q', debouncedQuery);

    fetchJson<DownloadLogsResp>(`/api/admin/stations/dataset-downloads/logs?${qs}`, {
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
          setLogsError(e instanceof Error ? e.message : '加载下载明细流水失败');
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setLogsLoading(false);
      });

    return () => abort.abort();
  }, [data, refreshNonce, debouncedQuery, page, pageSize]);

  const s = data.summary;

  return (
    <>
      <div className="admin-kpi-grid admin-kpi-grid-4">
        <div className="admin-kpi">
          <span className="admin-kpi-label">累计下载去重人数</span>
          <span className="admin-kpi-val" style={{ color: '#165DFF' }}>
            {s.total_unique_users.toLocaleString('zh-CN')}
          </span>
          <span className="admin-kpi-sub">
            今日 {s.today_unique_users} 人 · 近 {data.days} 天 {s.period_unique_users} 人
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">累计总下载次数</span>
          <span className="admin-kpi-val">{s.total_downloads.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">
            今日 {s.today_downloads} 次 · {fmtDelta(s.today_downloads, s.yesterday_downloads)}
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">近 {data.days} 天下载次数</span>
          <span className="admin-kpi-val">{s.period_downloads.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">
            涉及 {s.period_unique_users} 位用户 · 单人限 {s.daily_limit} 次/日
          </span>
        </div>

        <div className="admin-kpi">
          <span className="admin-kpi-label">累计导出流量与记录</span>
          <span className="admin-kpi-val">{fmtBytes(s.total_bytes)}</span>
          <span className="admin-kpi-sub">
            近 {data.days} 天 {fmtBytes(s.period_bytes)} · 累计 {s.total_rows.toLocaleString('zh-CN')} 行
          </span>
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">近 {data.days} 天数据集下载趋势</h2>
          <div className="admin-metric-pills">
            <button
              type="button"
              className={`admin-metric-pill ${chartMetric === 'unique_users' ? 'active' : ''}`}
              onClick={() => setChartMetric('unique_users')}
            >
              <span className="admin-dot" style={{ background: '#00B42A' }} />
              每日去重人数
            </button>
            <button
              type="button"
              className={`admin-metric-pill ${chartMetric === 'downloads' ? 'active' : ''}`}
              onClick={() => setChartMetric('downloads')}
            >
              <span className="admin-dot" style={{ background: '#165DFF' }} />
              每日下载次数
            </button>
          </div>
        </div>
        <DownloadTrendChart daily={data.daily} metric={chartMetric} />
      </div>

      <div className="admin-grid-3">
        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">下载内容分布（近 {data.days} 天）</h2>
          </div>
          {data.by_dataset.length ? (
            <div className="admin-bar-list">
              {data.by_dataset.map((item) => {
                const max = Math.max(1, data.by_dataset[0].count);
                return (
                  <div key={item.key} className="admin-bar-row">
                    <div className="admin-bar-meta">
                      <span>{item.label}</span>
                      <span className="admin-bar-val">
                        {item.count} 次 ({item.share}%)
                      </span>
                    </div>
                    <div className="admin-bar-track">
                      <div className="admin-bar-fill" style={{ width: `${(item.count / max) * 100}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="admin-empty">近 {data.days} 天暂无下载记录</div>
          )}
        </div>

        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">格式偏好与鉴权方式</h2>
          </div>
          {data.by_format.length ? (
            <div className="admin-bar-list">
              {data.by_format.map((item) => {
                const max = Math.max(1, data.by_format[0].count);
                return (
                  <div key={item.key} className="admin-bar-row">
                    <div className="admin-bar-meta">
                      <span>{item.label}</span>
                      <span className="admin-bar-val">
                        {item.count} 次 ({item.share}%)
                      </span>
                    </div>
                    <div className="admin-bar-track">
                      <div
                        className="admin-bar-fill"
                        style={{ width: `${(item.count / max) * 100}%`, background: '#00B42A' }}
                      />
                    </div>
                  </div>
                );
              })}
              {data.by_auth.length > 0 && (
                <div
                  style={{
                    marginTop: 8,
                    paddingTop: 10,
                    borderTop: '1px solid #F2F3F5',
                    display: 'flex',
                    flexWrap: 'wrap',
                    gap: 8,
                  }}
                >
                  {data.by_auth.map((a) => (
                    <span
                      key={a.key}
                      className={`admin-badge ${a.key === 'token' ? 'admin-badge-blue' : 'admin-badge-green'}`}
                    >
                      {a.label}：{a.count} 次 ({a.share}%)
                    </span>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="admin-empty">近 {data.days} 天暂无下载记录</div>
          )}
        </div>

        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">热门省份 / 范围 Top 10</h2>
          </div>
          {data.by_province.length ? (
            <div className="admin-bar-list">
              {data.by_province.map((item) => {
                const max = Math.max(1, data.by_province[0].count);
                return (
                  <div key={item.province} className="admin-bar-row">
                    <div className="admin-bar-meta">
                      <span>{item.province}</span>
                      <span className="admin-bar-val">
                        {item.count} 次 ({item.share}%)
                      </span>
                    </div>
                    <div className="admin-bar-track">
                      <div
                        className="admin-bar-fill"
                        style={{ width: `${(item.count / max) * 100}%`, background: '#FF7D00' }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="admin-empty">近 {data.days} 天暂无下载记录</div>
          )}
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">已下载用户榜（累计 Top 20 · 共 {s.total_unique_users} 人）</h2>
        </div>
        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>排名</th>
                <th>用户邮箱</th>
                <th>累计下载</th>
                <th>近 {data.days} 天</th>
                <th>偏好格式</th>
                <th>累计流量</th>
                <th>最近下载时间</th>
              </tr>
            </thead>
            <tbody>
              {data.top_users.length ? (
                data.top_users.map((u, idx) => (
                  <tr key={`${u.user_id}-${u.email}`}>
                    <td>#{idx + 1}</td>
                    <td>
                      <strong>{u.email}</strong>
                    </td>
                    <td>{u.downloads} 次</td>
                    <td>{u.period_downloads} 次</td>
                    <td>
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {u.formats.map((f) => (
                          <span key={f} className="admin-badge admin-badge-blue">
                            {f}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td>{fmtBytes(u.total_bytes)}</td>
                    <td>{fmtDateTime(u.last_download_at)}</td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={7} className="admin-empty">
                    暂无用户下载记录，有用户下载全量数据包后将实时在此展示
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-card-head">
          <h2 className="admin-card-title">下载明细流水</h2>
          <div className="admin-search-box">
            <span className="admin-search-ico">
              <IconSearch size={14} />
            </span>
            <input
              type="search"
              className="admin-input"
              placeholder="筛选邮箱、数据集、格式、省份或 IP…"
              value={logQuery}
              onChange={(e) => setLogQuery(e.target.value)}
            />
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
                <th>用户邮箱</th>
                <th>方式</th>
                <th>数据集</th>
                <th>格式</th>
                <th>筛选条件</th>
                <th>记录数</th>
                <th>大小</th>
                <th>IP</th>
              </tr>
            </thead>
            <tbody>
              {logs.length ? (
                logs.map((r) => {
                  const filterLabel =
                    [r.province || '全国全量', r.station_type === 'wind' ? '仅风电' : r.station_type === 'solar' ? '仅光伏' : '']
                      .filter(Boolean)
                      .join(' · ') || '全国全量';
                  return (
                    <tr key={r.id}>
                      <td>{fmtDateTime(r.created_at)}</td>
                      <td>{r.email || `用户#${r.user_id}`}</td>
                      <td>
                        <span className={`admin-badge ${r.auth_via === 'token' ? 'admin-badge-blue' : 'admin-badge-green'}`}>
                          {r.auth_via === 'token' ? 'Token' : '网页'}
                        </span>
                      </td>
                      <td>{r.dataset_label}</td>
                      <td>
                        <span className="admin-badge admin-badge-gray">{r.format}</span>
                      </td>
                      <td>{filterLabel}</td>
                      <td>{r.row_count.toLocaleString('zh-CN')}</td>
                      <td>{fmtBytes(r.bytes_sent)}</td>
                      <td style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>{r.ip || '—'}</td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={9} className="admin-empty">
                    {logsLoading
                      ? '正在加载下载明细流水…'
                      : debouncedQuery
                        ? '没有匹配筛选条件的下载记录'
                        : '暂无下载明细流水'}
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
          unitLabel="条记录"
          disabled={logsLoading}
        />
      </div>
    </>
  );
}
