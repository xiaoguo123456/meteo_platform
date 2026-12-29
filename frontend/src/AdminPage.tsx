import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AdminDownloadsTab, { type DownloadStatsData } from './AdminDownloadsTab';
import AdminFeedbackTab, { type FeedbackListResponse } from './AdminFeedbackTab';
import AdminStationsTab from './AdminStationsTab';
import AdminBriefingWebhooksCard from './AdminBriefingWebhooksCard';
import { fetchJson, mutateJson } from './net';
import './admin.css';

type AdminTab = 'overview' | 'users' | 'api' | 'stations' | 'downloads' | 'feedback' | 'system';
type MetricKey = 'pv' | 'uv' | 'signups' | 'api_calls';

type OverviewData = {
  days: number;
  today: string;
  kpis: {
    today_pv: number;
    yesterday_pv: number;
    today_uv: number;
    yesterday_uv: number;
    total_users: number;
    today_signups: number;
    week_signups: number;
    today_api_calls: number;
    yesterday_api_calls: number;
    active_sessions: number;
    total_plants: number;
    period_pv: number;
    period_uv: number;
  };
  series: {
    day: string;
    pv: number;
    uv: number;
    signups: number;
    api_calls: number;
    api_errors: number;
  }[];
  channels: { key: string; label: string; pv: number; share: number }[];
  devices: { key: string; label: string; pv: number; share: number }[];
  pages: { key: string; label: string; pv: number; share: number }[];
  referrers: { host: string; pv: number }[];
  seo_conversion?: {
    page: string;
    label: string;
    pv: number;
    landing_uv: number;
    entered_app_uv: number;
    enter_rate: number;
    signups: number;
    signups_total: number;
  }[];
  signup_channels?: { key: string; label: string; count: number; share: number }[];
  signup_sources?: { source: string; count: number }[];
  funnel: { label: string; value: number }[];
};

type UserRow = {
  id: number;
  email: string;
  is_admin: boolean;
  created_at: string;
  last_active_at: string;
  signup_channel?: string;
  signup_channel_label?: string;
  signup_source?: string;
  signup_landing_page?: string;
  signup_landing_label?: string;
  plants_count: number;
  active_sessions: number;
  token_id: number | null;
  token_status: 'active' | 'revoked' | 'none';
  token_last_used_at: string | null;
  rpm_limit?: number;
  daily_limit?: number;
  effective_rpm_limit?: number;
  effective_daily_limit?: number;
  api_calls_total: number;
  api_calls_today: number;
};

type ApiStatsData = {
  days: number;
  summary: {
    total_calls: number;
    total_errors: number;
    error_rate: number;
    cache_hit_rate: number;
    avg_latency_ms: number;
    p95_latency_ms: number;
  };
  daily: { day: string; calls: number; errors: number; cache_hits: number }[];
  endpoints: { endpoint: string; count: number }[];
  clients: { client: string; count: number }[];
  top_users: { id: number; email: string; calls: number; errors: number }[];
  recent_logs: {
    id: number;
    email: string;
    endpoint: string;
    params_summary: string;
    status_code: number;
    latency_ms: number;
    cache_hit: boolean;
    client_type: string;
    created_at: string;
  }[];
};

type SystemData = {
  version: { commit?: string; short?: string; branch?: string; dirty?: boolean };
  disk: { total_gb: number; used_gb: number; free_gb: number; used_pct: number };
  memory: { total_mb: number; used_mb: number; used_pct: number } | null;
  databases: { vpp_sqlite_mb: number; price_sqlite_mb: number };
  open_api_cache_entries: number;
  ensemble: {
    active_run?: string | null;
    ready_steps?: number;
    total_steps?: number;
    syncing_run?: string | null;
    last_error?: string | null;
    updated_at?: string | null;
  };
  nwp_models: {
    model: string;
    run_time?: string | null;
    state?: string;
    cached?: number;
    total?: number;
    error?: string | null;
  }[];
  spot_price: {
    latest_date: string | null;
    provinces: number;
    last_fetched_at: string | null;
  };
  admin_emails: string[];
};

const METRICS: { key: MetricKey; label: string; color: string }[] = [
  { key: 'pv', label: '浏览量 PV', color: '#165DFF' },
  { key: 'uv', label: '独立访客 UV', color: '#00B42A' },
  { key: 'signups', label: '新增注册', color: '#FF7D00' },
  { key: 'api_calls', label: 'API 调用', color: '#722ED1' },
];

function fmtDateTime(iso?: string | null): string {
  if (!iso) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(new Date(iso))
      .replace(/\//g, '-');
  } catch {
    return iso.slice(0, 16);
  }
}

function fmtDelta(today: number, yesterday: number) {
  const diff = today - yesterday;
  if (diff === 0) return <span>较昨日持平</span>;
  const cls = diff > 0 ? 'admin-delta-up' : 'admin-delta-down';
  const sign = diff > 0 ? '+' : '';
  return (
    <span>
      较昨日 <span className={cls}>{sign}{diff}</span>
    </span>
  );
}

function TrendChart({
  series,
  metric,
}: {
  series: OverviewData['series'];
  metric: MetricKey;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(960);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const meta = METRICS.find((m) => m.key === metric) ?? METRICS[0];
  const values = useMemo(() => series.map((s) => s[metric]), [series, metric]);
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
  const H = 230;
  const padL = 42;
  const padR = 18;
  const padT = 18;
  const padB = 30;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;

  const pts = series.map((s, i) => {
    const x = series.length <= 1 ? padL + innerW / 2 : padL + (i / (series.length - 1)) * innerW;
    const y = padT + innerH - (s[metric] / maxVal) * innerH;
    return { x, y, item: s };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const areaPath = pts.length
    ? `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + innerH).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + innerH).toFixed(1)} Z`
    : '';

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((r) => ({
    val: Math.round(maxVal * r),
    y: padT + innerH - r * innerH,
  }));

  const stepLabel = Math.max(1, Math.ceil(series.length / Math.max(4, Math.floor(innerW / 72))));
  const hovered = hoverIdx !== null ? pts[hoverIdx] : null;
  const tipOnLeft = hovered ? hovered.x > W * 0.55 : false;

  return (
    <div ref={wrapRef} className="admin-chart-wrap" onMouseLeave={() => setHoverIdx(null)}>
      <svg className="admin-chart-svg" viewBox={`0 0 ${W} ${H}`}>
        {yTicks.map((t, i) => (
          <g key={i}>
            <line x1={padL} y1={t.y} x2={W - padR} y2={t.y} stroke="#F2F3F5" strokeWidth="1" />
            <text x={padL - 8} y={t.y + 4} textAnchor="end" fontSize="11" fill="#86909C">
              {t.val}
            </text>
          </g>
        ))}

        {areaPath && <path d={areaPath} fill={meta.color} fillOpacity="0.09" />}
        {linePath && <path d={linePath} fill="none" stroke={meta.color} strokeWidth="2.2" strokeLinejoin="round" />}

        {pts.map((p, i) => (
          <g key={p.item.day}>
            {(i % stepLabel === 0 || i === pts.length - 1) && (
              <text x={p.x} y={H - 8} textAnchor="middle" fontSize="11" fill="#86909C">
                {p.item.day.slice(5)}
              </text>
            )}
            <circle
              cx={p.x}
              cy={p.y}
              r={hoverIdx === i ? 5 : 3.2}
              fill={hoverIdx === i ? '#FFFFFF' : meta.color}
              stroke={meta.color}
              strokeWidth="2"
            />
            <rect
              x={p.x - innerW / Math.max(series.length, 1) / 2}
              y={padT}
              width={innerW / Math.max(series.length, 1)}
              height={innerH}
              fill="transparent"
              onMouseEnter={() => setHoverIdx(i)}
            />
          </g>
        ))}

        {hovered && (
          <line
            x1={hovered.x}
            y1={padT}
            x2={hovered.x}
            y2={padT + innerH}
            stroke={meta.color}
            strokeWidth="1"
            strokeDasharray="3 3"
          />
        )}
      </svg>

      {hovered && (
        <div
          className="admin-chart-tip"
          style={tipOnLeft ? { left: padL + 8, right: 'auto' } : { right: padR + 4, left: 'auto' }}
        >
          <span>{hovered.item.day}</span>
          <span>PV {hovered.item.pv}</span>
          <span>UV {hovered.item.uv}</span>
          <span>注册 {hovered.item.signups}</span>
          <span>API {hovered.item.api_calls}</span>
        </div>
      )}
    </div>
  );
}

export default function AdminPage({
  email,
  isAdmin,
  onRequireLogin,
  onBackHome,
}: {
  email: string | null | undefined;
  isAdmin: boolean;
  onRequireLogin: () => void;
  onBackHome: () => void;
}) {
  const [tab, setTab] = useState<AdminTab>('overview');
  const [days, setDays] = useState<number>(14);
  const [metric, setMetric] = useState<MetricKey>('pv');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [users, setUsers] = useState<{ total: number; items: UserRow[] } | null>(null);
  const [userQuery, setUserQuery] = useState('');
  const [userSort, setUserSort] = useState<'recent' | 'api' | 'active'>('recent');
  const [apiStats, setApiStats] = useState<ApiStatsData | null>(null);
  const [downloadStats, setDownloadStats] = useState<DownloadStatsData | null>(null);
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [system, setSystem] = useState<SystemData | null>(null);
  const [busyUserId, setBusyUserId] = useState<number | null>(null);
  const [resetResult, setResetResult] = useState<{ email: string; password: string } | null>(null);
  const [copiedPwd, setCopiedPwd] = useState(false);
  const [stationRefreshNonce, setStationRefreshNonce] = useState(0);
  const [feedbackRefreshNonce, setFeedbackRefreshNonce] = useState(0);
  const [openFeedbackCount, setOpenFeedbackCount] = useState(0);

  // 进入后台时顺手拉一次待处理反馈计数，方便页签角标即时提醒
  useEffect(() => {
    if (!isAdmin) return;
    fetchJson<FeedbackListResponse>('/api/admin/feedback?status=open&limit=1', { cache: 'no-store' })
      .then((res) => setOpenFeedbackCount(res.summary?.open ?? 0))
      .catch(() => {});
  }, [isAdmin]);

  const loadData = useCallback(async () => {
    if (!isAdmin) return;
    if (tab === 'stations') {
      setStationRefreshNonce((n) => n + 1);
      return;
    }
    if (tab === 'feedback') {
      setFeedbackRefreshNonce((n) => n + 1);
      return;
    }
    setLoading(true);
    setError('');
    try {
      if (tab === 'overview') {
        const res = await fetchJson<OverviewData>(`/api/admin/overview?days=${days}`, { cache: 'no-store' });
        setOverview(res);
      } else if (tab === 'users') {
        const qs = new URLSearchParams({ q: userQuery, sort: userSort, limit: '200' });
        const res = await fetchJson<{ total: number; items: UserRow[] }>(`/api/admin/users?${qs}`, { cache: 'no-store' });
        setUsers(res);
      } else if (tab === 'api') {
        const res = await fetchJson<ApiStatsData>(
          `/api/admin/api-stats?days=${days}&errors_only=${errorsOnly ? 'true' : 'false'}`,
          { cache: 'no-store' },
        );
        setApiStats(res);
      } else if (tab === 'downloads') {
        const res = await fetchJson<DownloadStatsData>(
          `/api/admin/stations/dataset-downloads?days=${days}&limit=80`,
          { cache: 'no-store' },
        );
        setDownloadStats(res);
      } else if (tab === 'system') {
        const res = await fetchJson<SystemData>('/api/admin/system', { cache: 'no-store' });
        setSystem(res);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载后台数据失败');
    } finally {
      setLoading(false);
    }
  }, [isAdmin, tab, days, userQuery, userSort, errorsOnly]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const toggleTokenStatus = async (u: UserRow) => {
    const next = u.token_status === 'active' ? 'revoked' : 'active';
    setBusyUserId(u.id);
    try {
      await mutateJson(`/api/admin/users/${u.id}/token-status`, {
        method: 'POST',
        body: { status: next },
        timeout: 15000,
      });
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const updateQuota = async (u: UserRow) => {
    const curRpm = u.rpm_limit ?? 0;
    const curDaily = u.daily_limit ?? 0;
    const input = window.prompt(
      `调整 ${u.email} 的 API 配额，请输入「每分钟上限,每日上限」（英文逗号分隔）：\n` +
        `• 填 0 表示恢复默认（120/分, 200000/日）\n` +
        `• 填 -1 表示不限流（白名单扩容）\n` +
        `• 例如扩容至 300 次/分、500000 次/日：300,500000`,
      `${curRpm},${curDaily}`,
    );
    if (input === null) return;
    const parts = input.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
    if (parts.length !== 2) {
      setError('请输入两个整数，例如 300,500000 或 -1,-1');
      return;
    }
    const rpm = Number(parts[0]);
    const daily = Number(parts[1]);
    if (!Number.isInteger(rpm) || !Number.isInteger(daily) || rpm < -1 || daily < -1) {
      setError('配额必须为 >= -1 的整数');
      return;
    }
    setBusyUserId(u.id);
    setError('');
    try {
      await mutateJson(`/api/admin/users/${u.id}/quota`, {
        method: 'POST',
        body: { rpm_limit: rpm, daily_limit: daily },
        timeout: 15000,
      });
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : '调整配额失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const resetPassword = async (u: UserRow) => {
    const input = window.prompt(
      `重置用户 ${u.email} 的登录密码：\n留空将自动生成 12 位随机临时密码；也可直接输入 ≥8 位自定义新密码（重置后原登录会话将自动失效）。`,
      '',
    );
    if (input === null) return;
    const custom = input.trim();
    if (custom && custom.length < 8) {
      setError('自定义新密码至少需要 8 位');
      return;
    }
    setBusyUserId(u.id);
    setError('');
    setCopiedPwd(false);
    try {
      const res = await mutateJson<{ ok: boolean; email: string; temporary_password: string }>(
        `/api/admin/users/${u.id}/reset-password`,
        {
          method: 'POST',
          body: custom ? { password: custom } : {},
          timeout: 15000,
        },
      );
      if (res?.temporary_password) {
        setResetResult({ email: res.email || u.email, password: res.temporary_password });
      }
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : '重置密码失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const deleteUser = async (u: UserRow) => {
    if (!window.confirm(`确认删除用户 ${u.email} 吗？该用户的会话、Token 与虚拟电厂数据会一并清理。`)) {
      return;
    }
    setBusyUserId(u.id);
    try {
      await mutateJson(`/api/admin/users/${u.id}`, { method: 'DELETE', timeout: 15000 });
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败');
    } finally {
      setBusyUserId(null);
    }
  };

  if (email === undefined) {
    return (
      <div className="admin-page">
        <div className="admin-gate">
          <p>正在验证管理员权限…</p>
        </div>
      </div>
    );
  }

  if (!email) {
    return (
      <div className="admin-page">
        <div className="admin-gate">
          <h2>管理员登录</h2>
          <p>请使用管理员邮箱登录后查看运营后台数据。</p>
          <button className="admin-btn admin-btn-primary" onClick={onRequireLogin}>
            立即登录
          </button>
        </div>
      </div>
    );
  }

  if (!isAdmin) {
    return (
      <div className="admin-page">
        <div className="admin-gate">
          <h2>无访问权限</h2>
          <p>当前账号（{email}）不是管理员，无法访问运营后台。</p>
          <button className="admin-btn" onClick={onBackHome}>
            返回首页
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-page">
      <div className="admin-shell">
        <div className="admin-head">
          <div className="admin-head-left">
            <h1 className="admin-title">运营管理后台</h1>
            <div className="admin-tabs" role="tablist">
              {(
                [
                  ['overview', '流量与增长'],
                  ['users', '用户管理'],
                  ['api', 'API 与 AI 调用'],
                  ['stations', '场站多源同步'],
                  ['downloads', '数据集下载'],
                  ['feedback', '用户反馈'],
                  ['system', '数据与系统健康'],
                ] as [AdminTab, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  role="tab"
                  aria-selected={tab === id}
                  className={`admin-tab ${tab === id ? 'active' : ''}`}
                  onClick={() => setTab(id)}
                >
                  {label}
                  {id === 'feedback' && openFeedbackCount > 0 && (
                    <span className="admin-tab-badge">{openFeedbackCount}</span>
                  )}
                </button>
              ))}
            </div>
          </div>

          <div className="admin-head-right">
            {(tab === 'overview' || tab === 'api' || tab === 'downloads') && (
              <div className="admin-range">
                {[7, 14, 30].map((d) => (
                  <button key={d} className={days === d ? 'active' : ''} onClick={() => setDays(d)}>
                    近 {d} 天
                  </button>
                ))}
              </div>
            )}
            <button className="admin-btn" onClick={() => void loadData()} disabled={loading}>
              {loading ? '刷新中…' : '刷新'}
            </button>
          </div>
        </div>

        {error && <div className="admin-error">{error}</div>}

        {tab === 'overview' && overview && (
          <>
            <div className="admin-kpi-grid">
              <div className="admin-kpi">
                <span className="admin-kpi-label">今日浏览量 PV</span>
                <span className="admin-kpi-val">{overview.kpis.today_pv}</span>
                <span className="admin-kpi-sub">{fmtDelta(overview.kpis.today_pv, overview.kpis.yesterday_pv)}</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">今日独立访客 UV</span>
                <span className="admin-kpi-val">{overview.kpis.today_uv}</span>
                <span className="admin-kpi-sub">{fmtDelta(overview.kpis.today_uv, overview.kpis.yesterday_uv)}</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">累计注册用户</span>
                <span className="admin-kpi-val">{overview.kpis.total_users}</span>
                <span className="admin-kpi-sub">
                  今日 +{overview.kpis.today_signups} · 近 7 日 +{overview.kpis.week_signups}
                </span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">今日 API 调用</span>
                <span className="admin-kpi-val">{overview.kpis.today_api_calls}</span>
                <span className="admin-kpi-sub">
                  {fmtDelta(overview.kpis.today_api_calls, overview.kpis.yesterday_api_calls)}
                </span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">活跃登录用户</span>
                <span className="admin-kpi-val">{overview.kpis.active_sessions}</span>
                <span className="admin-kpi-sub">有效 Session 去重</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">虚拟电厂总数</span>
                <span className="admin-kpi-val">{overview.kpis.total_plants}</span>
                <span className="admin-kpi-sub">周期 PV {overview.kpis.period_pv}</span>
              </div>
            </div>

            <div className="admin-card">
              <div className="admin-card-head">
                <h2 className="admin-card-title">近 {overview.days} 天核心趋势</h2>
                <div className="admin-metric-pills">
                  {METRICS.map((m) => (
                    <button
                      key={m.key}
                      className={`admin-metric-pill ${metric === m.key ? 'active' : ''}`}
                      onClick={() => setMetric(m.key)}
                    >
                      <span className="admin-dot" style={{ background: m.color }} />
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>
              <TrendChart series={overview.series} metric={metric} />
            </div>

            <div className="admin-grid-3">
              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">访问来源与设备</h2>
                </div>
                {overview.channels.length ? (
                  <div className="admin-bar-list">
                    {overview.channels.map((c) => (
                      <div key={c.key} className="admin-bar-row">
                        <div className="admin-bar-meta">
                          <span>{c.label}</span>
                          <span className="admin-bar-val">
                            {c.pv} ({c.share}%)
                          </span>
                        </div>
                        <div className="admin-bar-track">
                          <div
                            className="admin-bar-fill"
                            style={{
                              width: `${Math.max(c.share, 2)}%`,
                              background: c.key === 'wechat' ? '#00B42A' : '#165DFF',
                            }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="admin-empty">暂无埋点数据，页面访问后将自动统计</div>
                )}

                {overview.devices.length > 0 && (
                  <div style={{ marginTop: 18, paddingTop: 14, borderTop: '1px solid #f2f3f5' }}>
                    <div className="admin-bar-list">
                      {overview.devices.map((d) => (
                        <div key={d.key} className="admin-bar-row">
                          <div className="admin-bar-meta">
                            <span>{d.label}</span>
                            <span className="admin-bar-val">
                              {d.pv} ({d.share}%)
                            </span>
                          </div>
                          <div className="admin-bar-track">
                            <div
                              className="admin-bar-fill"
                              style={{ width: `${Math.max(d.share, 2)}%`, background: '#722ED1' }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">各模块访问热度</h2>
                </div>
                {overview.pages.length ? (
                  <div className="admin-bar-list">
                    {overview.pages.map((p) => (
                      <div key={p.key} className="admin-bar-row">
                        <div className="admin-bar-meta">
                          <span>{p.label}</span>
                          <span className="admin-bar-val">
                            {p.pv} ({p.share}%)
                          </span>
                        </div>
                        <div className="admin-bar-track">
                          <div className="admin-bar-fill" style={{ width: `${Math.max(p.share, 2)}%` }} />
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="admin-empty">暂无模块访问记录</div>
                )}
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">转化漏斗与外部来源</h2>
                </div>
                <div className="admin-bar-list">
                  {overview.funnel.map((f, i) => {
                    const base = Math.max(1, ...overview.funnel.map((x) => x.value));
                    const pct = Math.round((f.value / base) * 100);
                    return (
                      <div key={i} className="admin-bar-row">
                        <div className="admin-bar-meta">
                          <span>{f.label}</span>
                          <span className="admin-bar-val">{f.value}</span>
                        </div>
                        <div className="admin-bar-track">
                          <div
                            className="admin-bar-fill"
                            style={{ width: `${Math.max(pct, f.value ? 4 : 0)}%`, background: '#FF7D00' }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>

                {overview.referrers.length > 0 && (
                  <div style={{ marginTop: 18, paddingTop: 14, borderTop: '1px solid #f2f3f5' }}>
                    <div className="admin-kpi-label" style={{ marginBottom: 8 }}>
                      外部来源域名 / UTM Top 10
                    </div>
                    <div className="admin-bar-list">
                      {overview.referrers.map((r) => (
                        <div key={r.host} className="admin-bar-meta">
                          <span>{r.host}</span>
                          <span className="admin-bar-val">{r.pv} PV</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div className="admin-grid-2">
              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">SEO 落地页进站与转化</h2>
                  <span className="admin-bar-val">近 {overview.days} 天（注册含累计）</span>
                </div>
                {overview.seo_conversion?.length ? (
                  <div className="admin-table-wrap">
                    <table className="admin-table">
                      <thead>
                        <tr>
                          <th>落地页</th>
                          <th>PV</th>
                          <th>落地 UV</th>
                          <th>进主站 UV</th>
                          <th>注册（周期 / 累计）</th>
                        </tr>
                      </thead>
                      <tbody>
                        {overview.seo_conversion.map((row) => (
                          <tr key={row.page}>
                            <td>{row.label}</td>
                            <td>{row.pv}</td>
                            <td>{row.landing_uv}</td>
                            <td>
                              {row.entered_app_uv}
                              <span className="admin-sub-val"> ({row.enter_rate}%)</span>
                            </td>
                            <td>
                              {row.signups} / {row.signups_total}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="admin-empty">暂无 SEO 落地页访问记录</div>
                )}
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">新用户注册来源</h2>
                  <span className="admin-bar-val">近 {overview.days} 天首次触达归因</span>
                </div>
                {overview.signup_channels?.length ? (
                  <div className="admin-bar-list">
                    {overview.signup_channels.map((c) => (
                      <div key={c.key} className="admin-bar-row">
                        <div className="admin-bar-meta">
                          <span>{c.label}</span>
                          <span className="admin-bar-val">
                            {c.count} 人 ({c.share}%)
                          </span>
                        </div>
                        <div className="admin-bar-track">
                          <div
                            className="admin-bar-fill"
                            style={{
                              width: `${Math.max(c.share, 3)}%`,
                              background:
                                c.key === 'wechat'
                                  ? '#00B42A'
                                  : c.key === 'search'
                                    ? '#165DFF'
                                    : c.key === 'referral'
                                      ? '#722ED1'
                                      : '#86909C',
                            }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="admin-empty">近 {overview.days} 天暂无新增注册</div>
                )}

                {overview.signup_sources && overview.signup_sources.length > 0 && (
                  <div style={{ marginTop: 18, paddingTop: 14, borderTop: '1px solid #f2f3f5' }}>
                    <div className="admin-kpi-label" style={{ marginBottom: 8 }}>
                      注册来源明细 Top 8
                    </div>
                    <div className="admin-bar-list">
                      {overview.signup_sources.map((s) => (
                        <div key={s.source} className="admin-bar-meta">
                          <span>{s.source}</span>
                          <span className="admin-bar-val">{s.count} 人</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          </>
        )}

        {tab === 'users' && (
          <div className="admin-card">
            {resetResult && (
              <div
                style={{
                  marginBottom: 14,
                  padding: '12px 14px',
                  borderRadius: 8,
                  border: '1px solid #b7eb8f',
                  background: '#f6ffed',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 12,
                  flexWrap: 'wrap',
                  fontSize: 13,
                }}
              >
                <div>
                  已重置 <strong>{resetResult.email}</strong> 的密码（原会话已清空），临时密码：{' '}
                  <code
                    style={{
                      padding: '2px 8px',
                      borderRadius: 4,
                      background: '#fff',
                      border: '1px solid #d9f7be',
                      fontWeight: 600,
                    }}
                  >
                    {resetResult.password}
                  </code>
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button
                    className="admin-btn admin-btn-xs admin-btn-primary"
                    onClick={() => {
                      void navigator.clipboard?.writeText(resetResult.password);
                      setCopiedPwd(true);
                    }}
                  >
                    {copiedPwd ? '已复制' : '复制密码'}
                  </button>
                  <button className="admin-btn admin-btn-xs" onClick={() => setResetResult(null)}>
                    关闭
                  </button>
                </div>
              </div>
            )}
            <div className="admin-toolbar">
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <input
                  className="admin-input"
                  placeholder="搜索邮箱、来源渠道或落地页…"
                  value={userQuery}
                  onChange={(e) => setUserQuery(e.target.value)}
                />
                <div className="admin-range">
                  {(
                    [
                      ['recent', '最新注册'],
                      ['api', 'API 用量'],
                      ['active', '最近活跃'],
                    ] as ['recent' | 'api' | 'active', string][]
                  ).map(([k, label]) => (
                    <button key={k} className={userSort === k ? 'active' : ''} onClick={() => setUserSort(k)}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <span className="admin-bar-val">共 {users?.total ?? 0} 位注册用户</span>
            </div>

            <div className="admin-table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>邮箱</th>
                    <th>注册来源</th>
                    <th>注册时间</th>
                    <th>最近活跃</th>
                    <th>API 调用（总 / 今日）</th>
                    <th>虚拟电厂</th>
                    <th>Token 状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users?.items.length ? (
                    users.items.map((u) => {
                      const ch = u.signup_channel || '';
                      const chBadge =
                        ch === 'wechat'
                          ? 'admin-badge-green'
                          : ch === 'search' || ch === 'referral'
                            ? 'admin-badge-blue'
                            : 'admin-badge-gray';
                      const landingShort = (u.signup_landing_label || '').replace(/^SEO 落地页 · /, 'SEO: ');
                      return (
                      <tr key={u.id}>
                        <td>#{u.id}</td>
                        <td>
                          {u.email}{' '}
                          {u.is_admin && <span className="admin-badge admin-badge-blue">管理员</span>}
                        </td>
                        <td>
                          <div className="admin-attr-cell">
                            <span className={`admin-badge ${chBadge}`}>
                              {u.signup_channel_label || '未记录'}
                            </span>
                            {u.signup_source && <span className="admin-attr-detail">{u.signup_source}</span>}
                            {landingShort && <span className="admin-attr-landing">{landingShort}</span>}
                          </div>
                        </td>
                        <td>{fmtDateTime(u.created_at)}</td>
                        <td>{fmtDateTime(u.last_active_at)}</td>
                        <td>
                          <div>
                            {u.api_calls_total} / {u.api_calls_today}
                          </div>
                          <div style={{ fontSize: 11, color: '#86909C', marginTop: 2 }}>
                            {u.effective_rpm_limit === 0 && u.effective_daily_limit === 0
                              ? '配额：不限流'
                              : `配额：${u.effective_rpm_limit || '不限'}/分 · ${u.effective_daily_limit ? u.effective_daily_limit.toLocaleString('zh-CN') : '不限'}/日`}
                          </div>
                        </td>
                        <td>{u.plants_count}</td>
                        <td>
                          {u.token_status === 'active' ? (
                            <span className="admin-badge admin-badge-green">正常</span>
                          ) : u.token_status === 'revoked' ? (
                            <span className="admin-badge admin-badge-red">已禁用</span>
                          ) : (
                            <span className="admin-badge admin-badge-gray">未生成</span>
                          )}
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                            {u.token_status !== 'none' && (
                              <button
                                className="admin-btn admin-btn-xs"
                                disabled={busyUserId === u.id}
                                onClick={() => void toggleTokenStatus(u)}
                              >
                                {u.token_status === 'active' ? '禁用 Token' : '恢复 Token'}
                              </button>
                            )}
                            {!u.is_admin && (
                              <button
                                className="admin-btn admin-btn-xs"
                                disabled={busyUserId === u.id}
                                onClick={() => void updateQuota(u)}
                              >
                                调配额
                              </button>
                            )}
                            {!u.is_admin && (
                              <button
                                className="admin-btn admin-btn-xs"
                                disabled={busyUserId === u.id}
                                onClick={() => void resetPassword(u)}
                              >
                                重置密码
                              </button>
                            )}
                            {!u.is_admin && (
                              <button
                                className="admin-btn admin-btn-xs admin-btn-danger"
                                disabled={busyUserId === u.id}
                                onClick={() => void deleteUser(u)}
                              >
                                删除
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                      );
                    })
                  ) : (
                    <tr>
                      <td colSpan={9} className="admin-empty">
                        暂无匹配用户
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === 'api' && apiStats && (
          <>
            <div className="admin-kpi-grid admin-kpi-grid-4">
              <div className="admin-kpi">
                <span className="admin-kpi-label">近 {apiStats.days} 天总调用</span>
                <span className="admin-kpi-val">{apiStats.summary.total_calls}</span>
                <span className="admin-kpi-sub">异常请求 {apiStats.summary.total_errors} 次</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">缓存命中率</span>
                <span className="admin-kpi-val">{apiStats.summary.cache_hit_rate}%</span>
                <span className="admin-kpi-sub">命中内存/磁盘缓存占比</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">平均 / P95 延迟</span>
                <span className="admin-kpi-val">
                  {apiStats.summary.avg_latency_ms} / {apiStats.summary.p95_latency_ms} ms
                </span>
                <span className="admin-kpi-sub">服务端处理耗时</span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">接口错误率</span>
                <span className="admin-kpi-val">{apiStats.summary.error_rate}%</span>
                <span className="admin-kpi-sub">4xx / 5xx 占比</span>
              </div>
            </div>

            <div className="admin-grid-3">
              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">按接口分布</h2>
                </div>
                {apiStats.endpoints.length ? (
                  <div className="admin-bar-list">
                    {apiStats.endpoints.map((ep) => {
                      const max = Math.max(1, apiStats.endpoints[0].count);
                      return (
                        <div key={ep.endpoint} className="admin-bar-row">
                          <div className="admin-bar-meta">
                            <span>{ep.endpoint}</span>
                            <span className="admin-bar-val">{ep.count}</span>
                          </div>
                          <div className="admin-bar-track">
                            <div className="admin-bar-fill" style={{ width: `${(ep.count / max) * 100}%` }} />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="admin-empty">暂无调用记录</div>
                )}
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">调用方式（REST vs CLI）</h2>
                </div>
                {apiStats.clients.length ? (
                  <div className="admin-bar-list">
                    {apiStats.clients.map((cl) => {
                      const max = Math.max(1, apiStats.clients[0].count);
                      return (
                        <div key={cl.client} className="admin-bar-row">
                          <div className="admin-bar-meta">
                            <span>{cl.client.toUpperCase()}</span>
                            <span className="admin-bar-val">{cl.count}</span>
                          </div>
                          <div className="admin-bar-track">
                            <div
                              className="admin-bar-fill"
                              style={{ width: `${(cl.count / max) * 100}%`, background: '#00B42A' }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="admin-empty">暂无调用记录</div>
                )}
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">活跃调用用户 Top 10</h2>
                </div>
                {apiStats.top_users.length ? (
                  <div className="admin-bar-list">
                    {apiStats.top_users.map((u) => (
                      <div key={u.id} className="admin-bar-meta">
                        <span>{u.email}</span>
                        <span className="admin-bar-val">
                          {u.calls} 次{u.errors ? ` (${u.errors} 错)` : ''}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="admin-empty">暂无用户调用</div>
                )}
              </div>
            </div>

            <div className="admin-card">
              <div className="admin-card-head">
                <h2 className="admin-card-title">最近 API 请求日志（最多 40 条）</h2>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13, cursor: 'pointer' }}>
                  <input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} />
                  仅看异常（4xx/5xx）
                </label>
              </div>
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
                    {apiStats.recent_logs.length ? (
                      apiStats.recent_logs.map((l) => (
                        <tr key={l.id}>
                          <td>{fmtDateTime(l.created_at)}</td>
                          <td>{l.email}</td>
                          <td>
                            <span className="admin-badge admin-badge-blue">{l.client_type}</span>
                          </td>
                          <td>{l.endpoint}</td>
                          <td>
                            <span
                              className={`admin-badge ${
                                l.status_code < 400 ? 'admin-badge-green' : 'admin-badge-red'
                              }`}
                            >
                              {l.status_code}
                            </span>
                          </td>
                          <td>{l.latency_ms} ms</td>
                          <td>{l.cache_hit ? 'HIT' : 'MISS'}</td>
                          <td style={{ maxWidth: 280, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            {l.params_summary || '—'}
                          </td>
                        </tr>
                      ))
                    ) : (
                      <tr>
                        <td colSpan={8} className="admin-empty">
                          暂无日志记录
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}

        {tab === 'system' && system && (
          <>
            <div className="admin-kpi-grid admin-kpi-grid-4">
              <div className="admin-kpi">
                <span className="admin-kpi-label">磁盘使用率</span>
                <span className="admin-kpi-val">{system.disk.used_pct}%</span>
                <span className="admin-kpi-sub">
                  剩余 {system.disk.free_gb} GB / 共 {system.disk.total_gb} GB
                </span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">内存占用</span>
                <span className="admin-kpi-val">
                  {system.memory ? `${system.memory.used_pct}%` : '—'}
                </span>
                <span className="admin-kpi-sub">
                  {system.memory
                    ? `${system.memory.used_mb} / ${system.memory.total_mb} MB`
                    : '仅 Linux 容器可读'}
                </span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">SQLite 数据库体积</span>
                <span className="admin-kpi-val">
                  {(system.databases.vpp_sqlite_mb + system.databases.price_sqlite_mb).toFixed(1)} MB
                </span>
                <span className="admin-kpi-sub">
                  主库 {system.databases.vpp_sqlite_mb} MB · 电价 {system.databases.price_sqlite_mb} MB
                </span>
              </div>
              <div className="admin-kpi">
                <span className="admin-kpi-label">线上运行版本</span>
                <span className="admin-kpi-val">{system.version.short || 'dev'}</span>
                <span className="admin-kpi-sub">
                  API 缓存 {system.open_api_cache_entries} 条
                </span>
              </div>
            </div>

            <div className="admin-grid-2">
              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">51 成员集合预报 & 现货电价状态</h2>
                </div>
                <div className="admin-bar-list">
                  <div className="admin-bar-meta">
                    <span>集合预报最新起报</span>
                    <span className="admin-bar-val">{system.ensemble.active_run || '未就绪'}</span>
                  </div>
                  <div className="admin-bar-meta">
                    <span>集合预报时次进度</span>
                    <span className="admin-bar-val">
                      {system.ensemble.ready_steps ?? 0} / {system.ensemble.total_steps ?? 41}
                      {system.ensemble.syncing_run ? `（同步 ${system.ensemble.syncing_run} 中）` : ''}
                    </span>
                  </div>
                  <div className="admin-bar-meta">
                    <span>集合预报最近报错</span>
                    <span className="admin-bar-val">{system.ensemble.last_error || '无'}</span>
                  </div>
                  <div
                    className="admin-bar-meta"
                    style={{ marginTop: 8, paddingTop: 10, borderTop: '1px solid #f2f3f5' }}
                  >
                    <span>现货电价最新交易日</span>
                    <span className="admin-bar-val">{system.spot_price.latest_date || '—'}</span>
                  </div>
                  <div className="admin-bar-meta">
                    <span>现货电价覆盖省份</span>
                    <span className="admin-bar-val">{system.spot_price.provinces} 省/网</span>
                  </div>
                  <div className="admin-bar-meta">
                    <span>现货电价最近拉取</span>
                    <span className="admin-bar-val">{fmtDateTime(system.spot_price.last_fetched_at)}</span>
                  </div>
                </div>
              </div>

              <div className="admin-card">
                <div className="admin-card-head">
                  <h2 className="admin-card-title">首页全球数值预报缓存状态</h2>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>模型</th>
                        <th>状态</th>
                        <th>起报批次</th>
                        <th>已缓存时次</th>
                      </tr>
                    </thead>
                    <tbody>
                      {system.nwp_models.map((m) => (
                        <tr key={m.model}>
                          <td>{m.model.toUpperCase()}</td>
                          <td>
                            <span
                              className={`admin-badge ${
                                m.state === 'ready' ? 'admin-badge-green' : 'admin-badge-gray'
                              }`}
                            >
                              {m.state || '—'}
                            </span>
                          </td>
                          <td>{fmtDateTime(m.run_time)}</td>
                          <td>
                            {m.cached ?? 0} / {m.total ?? 0}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <AdminBriefingWebhooksCard />
          </>
        )}

        {tab === 'stations' && <AdminStationsTab refreshNonce={stationRefreshNonce} />}
        {tab === 'downloads' && downloadStats && <AdminDownloadsTab data={downloadStats} />}
        {tab === 'feedback' && (
          <AdminFeedbackTab
            refreshNonce={feedbackRefreshNonce}
            onOpenCountChange={setOpenFeedbackCount}
          />
        )}
      </div>
    </div>
  );
}
