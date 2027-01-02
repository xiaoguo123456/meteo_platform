import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import AdminDownloadsTab, { type DownloadStatsData } from './AdminDownloadsTab';
import AdminFeedbackTab, { type FeedbackListResponse } from './AdminFeedbackTab';
import AdminKnowledgeTab from './AdminKnowledgeTab';
import AdminStationsTab from './AdminStationsTab';
import AdminApiTab from './admin/AdminApiTab';
import {
  IconAlert,
  IconApi,
  IconDownloads,
  IconFeedback,
  IconHome,
  IconKnowledge,
  IconMenu,
  IconOverview,
  IconRefresh,
  IconShield,
  IconSidebarToggle,
  IconStations,
  IconSystem,
  IconUsers,
} from './admin/AdminIcons';
import AdminOverviewTab from './admin/AdminOverviewTab';
import AdminSystemTab from './admin/AdminSystemTab';
import AdminUsersTab from './admin/AdminUsersTab';
import {
  SPOT_PRICE_STATE_TEXT,
  fmtClockNow,
  fmtDateTimeWithYear,
  fmtShortClock,
  type AdminTab,
  type ApiStatsData,
  type OverviewData,
  type SpotPriceStatus,
  type SystemData,
  type UsersListResponse,
} from './admin/types';
import { fetchJson } from './net';
import './admin.css';

type NavItemDef = {
  id: AdminTab;
  label: string;
  subtitle: string;
  icon: ReactNode;
  hasDaysRange?: boolean;
};

type NavGroupDef = {
  title: string;
  items: NavItemDef[];
};

const NAV_GROUPS: NavGroupDef[] = [
  {
    title: '运营洞察',
    items: [
      {
        id: 'overview',
        label: '流量与增长',
        subtitle: '全站访问走势、渠道转化与 SEO 落地归因',
        icon: <IconOverview size={16} />,
        hasDaysRange: true,
      },
      {
        id: 'users',
        label: '用户管理',
        subtitle: '注册账号、API 配额策略与 Token 生命周期管理',
        icon: <IconUsers size={16} />,
      },
      {
        id: 'api',
        label: 'API 与 AI 调用',
        subtitle: '开放接口吞吐、缓存命中率、P95 延迟与请求日志',
        icon: <IconApi size={16} />,
        hasDaysRange: true,
      },
    ],
  },
  {
    title: '数据与反馈',
    items: [
      {
        id: 'stations',
        label: '场站多源同步',
        subtitle: '集中式风光台账、分布式县域承载力与多源采集调度',
        icon: <IconStations size={16} />,
      },
      {
        id: 'knowledge',
        label: '行业知识库',
        subtitle: '行业文章周度采集、相关性过滤与内部知识沉淀',
        icon: <IconKnowledge size={16} />,
      },
      {
        id: 'downloads',
        label: '数据集下载',
        subtitle: '全量场站数据包下载去重人数、格式偏好与导出流水',
        icon: <IconDownloads size={16} />,
        hasDaysRange: true,
      },
      {
        id: 'feedback',
        label: '用户反馈',
        subtitle: '站内晴小川提交的报错、数据纠错与需求分诊',
        icon: <IconFeedback size={16} />,
      },
    ],
  },
  {
    title: '运维保障',
    items: [
      {
        id: 'system',
        label: '数据与系统健康',
        subtitle: '主机资源水位、数值预报缓存与每日 08:00 晨报推送',
        icon: <IconSystem size={16} />,
      },
    ],
  },
];

const ALL_NAV_ITEMS: NavItemDef[] = NAV_GROUPS.flatMap((g) => g.items);

function readInitialTab(): AdminTab {
  try {
    const saved = sessionStorage.getItem('qc_admin_tab') as AdminTab | null;
    if (saved && ALL_NAV_ITEMS.some((i) => i.id === saved)) return saved;
  } catch {
    /* ignore */
  }
  return 'overview';
}

function readInitialCollapsed(): boolean {
  try {
    return localStorage.getItem('qc_admin_sidebar_collapsed') === '1';
  } catch {
    return false;
  }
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
  const [tab, setTabState] = useState<AdminTab>(readInitialTab);
  const [collapsed, setCollapsedState] = useState<boolean>(readInitialCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);

  const [days, setDays] = useState<number>(14);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [updatedAt, setUpdatedAt] = useState('');

  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [users, setUsers] = useState<UsersListResponse | null>(null);
  const [userQuery, setUserQuery] = useState('');
  const [debouncedUserQuery, setDebouncedUserQuery] = useState('');
  const [userTokenFilter, setUserTokenFilter] = useState<'' | 'active' | 'revoked' | 'none'>('');
  const [userSort, setUserSort] = useState<'recent' | 'api' | 'active'>('recent');
  const [userPage, setUserPage] = useState(1);
  const [userPageSize, setUserPageSize] = useState(20);
  const [apiStats, setApiStats] = useState<ApiStatsData | null>(null);
  const [apiRefreshNonce, setApiRefreshNonce] = useState(0);
  const [downloadStats, setDownloadStats] = useState<DownloadStatsData | null>(null);
  const [downloadRefreshNonce, setDownloadRefreshNonce] = useState(0);
  const [system, setSystem] = useState<SystemData | null>(null);
  const [priceStatus, setPriceStatus] = useState<SpotPriceStatus | null>(null);
  const [stationRefreshNonce, setStationRefreshNonce] = useState(0);
  const [knowledgeRefreshNonce, setKnowledgeRefreshNonce] = useState(0);
  const [feedbackRefreshNonce, setFeedbackRefreshNonce] = useState(0);
  const [openFeedbackCount, setOpenFeedbackCount] = useState(0);
  const loadAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedUserQuery(userQuery);
      setUserPage(1);
    }, 280);
    return () => window.clearTimeout(timer);
  }, [userQuery]);

  const setTab = useCallback((next: AdminTab) => {
    setTabState(next);
    setMobileOpen(false);
    setError('');
    try {
      sessionStorage.setItem('qc_admin_tab', next);
    } catch {
      /* ignore */
    }
  }, []);

  const toggleCollapsed = () => {
    setCollapsedState((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('qc_admin_sidebar_collapsed', next ? '1' : '0');
      } catch {
        /* ignore */
      }
      return next;
    });
  };

  // 进入后台时顺手拉一次待处理反馈计数与现货电价数据源状态，方便顶部与侧栏即时提醒
  useEffect(() => {
    if (!isAdmin) return;
    fetchJson<FeedbackListResponse>('/api/admin/feedback?status=open&limit=1', { cache: 'no-store' })
      .then((res) => setOpenFeedbackCount(res.summary?.open ?? 0))
      .catch(() => {});
    fetchJson<SpotPriceStatus>('/api/price/status', { cache: 'no-store' })
      .then((res) => setPriceStatus(res))
      .catch(() => {});
  }, [isAdmin]);

  const loadData = useCallback(async () => {
    if (!isAdmin) return;
    void fetchJson<SpotPriceStatus>('/api/price/status', { cache: 'no-store' })
      .then((res) => setPriceStatus(res))
      .catch(() => {});
    if (tab === 'stations') {
      setStationRefreshNonce((n) => n + 1);
      setUpdatedAt(fmtClockNow());
      return;
    }
    if (tab === 'knowledge') {
      setKnowledgeRefreshNonce((n) => n + 1);
      setUpdatedAt(fmtClockNow());
      return;
    }
    if (tab === 'feedback') {
      setFeedbackRefreshNonce((n) => n + 1);
      setUpdatedAt(fmtClockNow());
      return;
    }
    loadAbortRef.current?.abort();
    const abort = new AbortController();
    loadAbortRef.current = abort;
    setLoading(true);
    setError('');
    try {
      if (tab === 'overview') {
        const res = await fetchJson<OverviewData>(`/api/admin/overview?days=${days}`, {
          cache: 'no-store',
          signal: abort.signal,
        });
        if (!abort.signal.aborted) setOverview(res);
      } else if (tab === 'users') {
        const qs = new URLSearchParams({
          q: debouncedUserQuery,
          sort: userSort,
          page: String(userPage),
          page_size: String(userPageSize),
        });
        if (userTokenFilter) qs.set('token_status', userTokenFilter);
        const res = await fetchJson<UsersListResponse>(`/api/admin/users?${qs}`, {
          cache: 'no-store',
          signal: abort.signal,
        });
        if (!abort.signal.aborted) {
          setUsers(res);
          if (res.page !== userPage) setUserPage(res.page);
        }
      } else if (tab === 'api') {
        const res = await fetchJson<ApiStatsData>(
          `/api/admin/api-stats?days=${days}&page=1&page_size=20`,
          { cache: 'no-store', signal: abort.signal },
        );
        if (!abort.signal.aborted) {
          setApiStats(res);
          setApiRefreshNonce((n) => n + 1);
        }
      } else if (tab === 'downloads') {
        const res = await fetchJson<DownloadStatsData>(
          `/api/admin/stations/dataset-downloads?days=${days}&page=1&page_size=20`,
          { cache: 'no-store', signal: abort.signal },
        );
        if (!abort.signal.aborted) {
          setDownloadStats(res);
          setDownloadRefreshNonce((n) => n + 1);
        }
      } else if (tab === 'system') {
        const res = await fetchJson<SystemData>('/api/admin/system', {
          cache: 'no-store',
          signal: abort.signal,
        });
        if (!abort.signal.aborted) setSystem(res);
      }
      if (!abort.signal.aborted) setUpdatedAt(fmtClockNow());
    } catch (e) {
      if (!abort.signal.aborted) {
        setError(e instanceof Error ? e.message : '加载后台数据失败');
      }
    } finally {
      if (!abort.signal.aborted) setLoading(false);
    }
  }, [isAdmin, tab, days, debouncedUserQuery, userTokenFilter, userSort, userPage, userPageSize]);

  useEffect(() => {
    void loadData();
    return () => {
      loadAbortRef.current?.abort();
    };
  }, [loadData]);

  if (email === undefined) {
    return (
      <div className="admin-page">
        <div className="admin-gate">
          <span className="admin-gate-ico">
            <IconShield size={22} />
          </span>
          <p>正在验证管理员权限…</p>
        </div>
      </div>
    );
  }

  if (!email) {
    return (
      <div className="admin-page">
        <div className="admin-gate">
          <span className="admin-gate-ico">
            <IconShield size={22} />
          </span>
          <h2>管理员登录</h2>
          <p>请使用管理员邮箱登录后查看运营控制台数据。</p>
          <button type="button" className="admin-btn admin-btn-primary" onClick={onRequireLogin}>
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
          <span className="admin-gate-ico">
            <IconAlert size={22} />
          </span>
          <h2>无访问权限</h2>
          <p>当前账号（{email}）不是管理员，无法访问运营控制台。</p>
          <button type="button" className="admin-btn" onClick={onBackHome}>
            返回首页
          </button>
        </div>
      </div>
    );
  }

  const currentNav = ALL_NAV_ITEMS.find((i) => i.id === tab) ?? ALL_NAV_ITEMS[0];

  return (
    <div className="admin-page">
      <div className="admin-layout">
        {mobileOpen && (
          <div className="admin-sidebar-backdrop" onClick={() => setMobileOpen(false)} aria-hidden="true" />
        )}

        <aside
          className={`admin-sidebar${collapsed ? ' is-collapsed' : ''}${mobileOpen ? ' is-mobile-open' : ''}`}
          aria-label="后台导航菜单"
        >
          <div className="admin-sidebar-head">
            {!collapsed && (
              <div className="admin-sidebar-brand">
                <span className="admin-sidebar-mark">
                  <IconShield size={15} />
                </span>
                <div className="admin-sidebar-brand-text">
                  <span className="admin-sidebar-brand-title">运营控制台</span>
                  <span className="admin-sidebar-brand-sub">Qingchuan Admin</span>
                </div>
              </div>
            )}
            <button
              type="button"
              className="admin-icon-btn admin-sidebar-collapse-btn"
              title={collapsed ? '展开侧边栏' : '收起侧边栏'}
              aria-label={collapsed ? '展开侧边栏' : '收起侧边栏'}
              onClick={toggleCollapsed}
            >
              <IconSidebarToggle size={16} />
            </button>
          </div>

          <nav className="admin-sidebar-nav" role="tablist" aria-orientation="vertical">
            {NAV_GROUPS.map((group) => (
              <div key={group.title} className="admin-nav-group">
                <div className="admin-nav-group-title">{group.title}</div>
                {group.items.map((item) => {
                  const active = tab === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      title={collapsed ? item.label : undefined}
                      className={`admin-nav-item${active ? ' active' : ''}`}
                      onClick={() => setTab(item.id)}
                    >
                      <span className="admin-nav-icon">{item.icon}</span>
                      {!collapsed && <span className="admin-nav-label">{item.label}</span>}
                      {item.id === 'feedback' && openFeedbackCount > 0 && (
                        <span className="admin-nav-badge">{openFeedbackCount}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </nav>

          <div className="admin-sidebar-foot">
            <div className="admin-operator" title={email}>
              <span className="admin-operator-avatar">{email.slice(0, 1).toUpperCase()}</span>
              {!collapsed && (
                <div className="admin-operator-info">
                  <span className="admin-operator-email">{email}</span>
                  <span className="admin-operator-role">超级管理员</span>
                </div>
              )}
            </div>
            {!collapsed && (
              <button type="button" className="admin-sidebar-home" onClick={onBackHome}>
                <IconHome size={14} />
                返回主站工作台
              </button>
            )}
          </div>
        </aside>

        <main className="admin-main">
          <header className="admin-topbar">
            <div className="admin-topbar-left">
              <button
                type="button"
                className="admin-icon-btn admin-mobile-menu-btn"
                aria-label="打开导航菜单"
                onClick={() => setMobileOpen((v) => !v)}
              >
                <IconMenu size={18} />
              </button>
              <div className="admin-page-heading">
                <h1 className="admin-title">{currentNav.label}</h1>
              </div>
            </div>

            <div className="admin-topbar-right">
              {priceStatus && (
                <button
                  type="button"
                  className={`admin-price-status ${
                    priceStatus.state === 'valid'
                      ? 'is-valid'
                      : priceStatus.state === 'expired' || priceStatus.state === 'missing'
                        ? 'is-danger'
                        : priceStatus.state === 'error'
                          ? 'is-warn'
                          : ''
                  }`}
                  onClick={() => setTab('system')}
                  title={`${SPOT_PRICE_STATE_TEXT[priceStatus.state]}${
                    priceStatus.estimated_expire_at
                      ? ` · Token 预计 ${fmtDateTimeWithYear(priceStatus.estimated_expire_at)} 到期`
                      : ''
                  }${priceStatus.message ? ` · ${priceStatus.message}` : ''}`}
                >
                  <span className="admin-price-status-dot" aria-hidden="true" />
                  <span>
                    {priceStatus.state === 'valid'
                      ? priceStatus.last_data_at
                        ? `现货电价 ${fmtShortClock(priceStatus.last_data_at)} 更新`
                        : `现货电价 · ${SPOT_PRICE_STATE_TEXT.valid}`
                      : `现货电价 · ${SPOT_PRICE_STATE_TEXT[priceStatus.state]}`}
                  </span>
                </button>
              )}
              {currentNav.hasDaysRange && (
                <div className="admin-range" role="group" aria-label="统计周期">
                  {[7, 14, 30].map((d) => (
                    <button key={d} type="button" className={days === d ? 'active' : ''} onClick={() => setDays(d)}>
                      近 {d} 天
                    </button>
                  ))}
                </div>
              )}
              {updatedAt && <span className="admin-updated-at">更新于 {updatedAt}</span>}
              <button type="button" className="admin-btn" onClick={() => void loadData()} disabled={loading}>
                <IconRefresh size={14} className={loading ? 'admin-spin' : undefined} />
                {loading ? '刷新中' : '刷新'}
              </button>
            </div>

            {loading && <div className="admin-loading-bar" aria-hidden="true" />}
          </header>

          <div className="admin-content">
            {error && (
              <div className="admin-error" role="alert">
                <IconAlert size={16} />
                <span>{error}</span>
              </div>
            )}

            {tab === 'overview' && overview && <AdminOverviewTab overview={overview} />}

            {tab === 'users' && (
              <AdminUsersTab
                users={users}
                loading={loading}
                query={userQuery}
                onQueryChange={setUserQuery}
                tokenFilter={userTokenFilter}
                onTokenFilterChange={(next) => {
                  setUserTokenFilter(next);
                  setUserPage(1);
                }}
                sort={userSort}
                onSortChange={(next) => {
                  setUserSort(next);
                  setUserPage(1);
                }}
                page={userPage}
                pageSize={userPageSize}
                onPageChange={setUserPage}
                onPageSizeChange={(next) => {
                  setUserPageSize(next);
                  setUserPage(1);
                }}
                onReload={loadData}
                onError={setError}
              />
            )}

            {tab === 'api' && apiStats && (
              <AdminApiTab apiStats={apiStats} refreshNonce={apiRefreshNonce} />
            )}

            {tab === 'stations' && <AdminStationsTab refreshNonce={stationRefreshNonce} />}

            {tab === 'knowledge' && <AdminKnowledgeTab refreshNonce={knowledgeRefreshNonce} />}

            {tab === 'downloads' && downloadStats && (
              <AdminDownloadsTab data={downloadStats} refreshNonce={downloadRefreshNonce} />
            )}

            {tab === 'feedback' && (
              <AdminFeedbackTab
                refreshNonce={feedbackRefreshNonce}
                onOpenCountChange={setOpenFeedbackCount}
              />
            )}

            {tab === 'system' && system && <AdminSystemTab system={system} priceStatus={priceStatus} />}
          </div>
        </main>
      </div>
    </div>
  );
}
