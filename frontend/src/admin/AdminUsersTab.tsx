import { useMemo, useState } from 'react';
import CustomSelect from '../CustomSelect';
import { mutateJson } from '../net';
import { IconCheck, IconCopy, IconSearch } from './AdminIcons';
import { AdminConfirmModal, AdminQuotaModal, AdminResetPasswordModal } from './AdminModal';
import AdminPagination from './AdminPagination';
import { fmtDateTime, type UserRow, type UsersListResponse } from './types';

export type TokenFilter = '' | 'active' | 'revoked' | 'none';

export default function AdminUsersTab({
  users,
  loading = false,
  query,
  onQueryChange,
  tokenFilter,
  onTokenFilterChange,
  sort,
  onSortChange,
  page,
  pageSize,
  onPageChange,
  onPageSizeChange,
  onReload,
  onError,
}: {
  users: UsersListResponse | null;
  loading?: boolean;
  query: string;
  onQueryChange: (q: string) => void;
  tokenFilter: TokenFilter;
  onTokenFilterChange: (t: TokenFilter) => void;
  sort: 'recent' | 'api' | 'active';
  onSortChange: (s: 'recent' | 'api' | 'active') => void;
  page: number;
  pageSize: number;
  onPageChange: (p: number) => void;
  onPageSizeChange: (size: number) => void;
  onReload: () => Promise<void>;
  onError: (msg: string) => void;
}) {
  const [busyUserId, setBusyUserId] = useState<number | null>(null);
  const [quotaTarget, setQuotaTarget] = useState<UserRow | null>(null);
  const [resetTarget, setResetTarget] = useState<UserRow | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<UserRow | null>(null);
  const [resetResult, setResetResult] = useState<{ email: string; password: string } | null>(null);
  const [copiedPwd, setCopiedPwd] = useState(false);

  const items = users?.items ?? [];
  const totalMatched = users?.total ?? items.length;
  const currentPage = users?.page ?? page;
  const totalPages = users?.total_pages ?? 1;

  const stats = useMemo(() => {
    if (users?.summary) {
      return {
        totalUsers: users.summary.total_users,
        activeTokens: users.summary.active_tokens,
        customQuota: users.summary.custom_quota,
        totalPlants: users.summary.total_plants,
      };
    }
    let activeTokens = 0;
    let customQuota = 0;
    let totalPlants = 0;
    for (const u of items) {
      if (u.token_status === 'active') activeTokens += 1;
      if ((u.rpm_limit ?? 0) !== 0 || (u.daily_limit ?? 0) !== 0) customQuota += 1;
      totalPlants += u.plants_count;
    }
    return { totalUsers: totalMatched, activeTokens, customQuota, totalPlants };
  }, [users?.summary, items, totalMatched]);

  const toggleTokenStatus = async (u: UserRow) => {
    const next = u.token_status === 'active' ? 'revoked' : 'active';
    setBusyUserId(u.id);
    onError('');
    try {
      await mutateJson(`/api/admin/users/${u.id}/token-status`, {
        method: 'POST',
        body: { status: next },
        timeout: 15000,
      });
      await onReload();
    } catch (e) {
      onError(e instanceof Error ? e.message : '切换 Token 状态失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const handleSaveQuota = async (rpm: number, daily: number) => {
    if (!quotaTarget) return;
    const target = quotaTarget;
    setBusyUserId(target.id);
    onError('');
    try {
      await mutateJson(`/api/admin/users/${target.id}/quota`, {
        method: 'POST',
        body: { rpm_limit: rpm, daily_limit: daily },
        timeout: 15000,
      });
      setQuotaTarget(null);
      await onReload();
    } catch (e) {
      onError(e instanceof Error ? e.message : '调整配额失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const handleResetPassword = async (customPassword?: string) => {
    if (!resetTarget) return;
    const target = resetTarget;
    setBusyUserId(target.id);
    onError('');
    setCopiedPwd(false);
    try {
      const res = await mutateJson<{ ok: boolean; email: string; temporary_password: string }>(
        `/api/admin/users/${target.id}/reset-password`,
        {
          method: 'POST',
          body: customPassword ? { password: customPassword } : {},
          timeout: 15000,
        },
      );
      setResetTarget(null);
      if (res?.temporary_password) {
        setResetResult({ email: res.email || target.email, password: res.temporary_password });
      }
      await onReload();
    } catch (e) {
      onError(e instanceof Error ? e.message : '重置密码失败');
    } finally {
      setBusyUserId(null);
    }
  };

  const handleDeleteUser = async () => {
    if (!deleteTarget) return;
    const target = deleteTarget;
    setBusyUserId(target.id);
    onError('');
    try {
      await mutateJson(`/api/admin/users/${target.id}`, { method: 'DELETE', timeout: 15000 });
      setDeleteTarget(null);
      await onReload();
    } catch (e) {
      onError(e instanceof Error ? e.message : '删除用户失败');
    } finally {
      setBusyUserId(null);
    }
  };

  return (
    <>
      <div className="admin-kpi-grid">
        <div className="admin-kpi">
          <span className="admin-kpi-label">注册用户总数</span>
          <span className="admin-kpi-val">{stats.totalUsers.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">
            当前筛选命中 {totalMatched.toLocaleString('zh-CN')} 位 · 本页 {items.length} 位
          </span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">有效 API Token</span>
          <span className="admin-kpi-val">{stats.activeTokens.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">已生成并处于正常状态</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">自定义配额账号</span>
          <span className="admin-kpi-val">{stats.customQuota.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">含扩容或白名单免限流</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">用户虚拟电厂合计</span>
          <span className="admin-kpi-val">{stats.totalPlants.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">跨账号配置资产总数</span>
        </div>
      </div>

      <div className="admin-card">
        {resetResult && (
          <div className="admin-reset-banner">
            <div>
              已重置 <strong>{resetResult.email}</strong> 的密码（原会话已失效），临时密码：{' '}
              <code className="admin-reset-code">{resetResult.password}</code>
            </div>
            <div className="admin-row-actions">
              <button
                type="button"
                className="admin-btn admin-btn-xs admin-btn-primary"
                onClick={() => {
                  void navigator.clipboard?.writeText(resetResult.password);
                  setCopiedPwd(true);
                }}
              >
                {copiedPwd ? <IconCheck size={13} /> : <IconCopy size={13} />}
                {copiedPwd ? '已复制' : '复制密码'}
              </button>
              <button type="button" className="admin-btn admin-btn-xs" onClick={() => setResetResult(null)}>
                关闭
              </button>
            </div>
          </div>
        )}

        <div className="admin-toolbar">
          <div className="admin-toolbar-left">
            <div className="admin-search-box">
              <span className="admin-search-ico">
                <IconSearch size={14} />
              </span>
              <input
                type="search"
                className="admin-input"
                placeholder="搜索邮箱、来源渠道或落地页…"
                value={query}
                onChange={(e) => onQueryChange(e.target.value)}
              />
            </div>

            <CustomSelect
              ariaLabel="筛选 Token 状态"
              highlightActive
              menuMinWidth={176}
              value={tokenFilter}
              onChange={(v) => onTokenFilterChange(v as TokenFilter)}
              options={[
                { value: '', label: '全部 Token 状态' },
                { value: 'active', label: 'Token 正常', dotColor: '#00b42a' },
                { value: 'revoked', label: 'Token 已禁用', dotColor: '#f53f3f' },
                { value: 'none', label: '未生成 Token', dotColor: '#8490a3' },
              ]}
            />

            <div className="admin-range" role="group" aria-label="用户排序">
              {(
                [
                  ['recent', '最新注册'],
                  ['api', 'API 用量'],
                  ['active', '最近活跃'],
                ] as ['recent' | 'api' | 'active', string][]
              ).map(([k, label]) => (
                <button key={k} type="button" className={sort === k ? 'active' : ''} onClick={() => onSortChange(k)}>
                  {label}
                </button>
              ))}
            </div>
          </div>

          <span className="admin-bar-val">
            命中 {totalMatched.toLocaleString('zh-CN')} / 共 {stats.totalUsers.toLocaleString('zh-CN')} 位
          </span>
        </div>

        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>用户</th>
                <th>注册来源</th>
                <th>注册 / 最近活跃</th>
                <th>API 调用与配额</th>
                <th>虚拟电厂</th>
                <th>Token 状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {items.length ? (
                items.map((u) => {
                  const ch = u.signup_channel || '';
                  const chBadge =
                    ch === 'wechat'
                      ? 'admin-badge-green'
                      : ch === 'search' || ch === 'referral'
                        ? 'admin-badge-blue'
                        : 'admin-badge-gray';
                  const landingShort = (u.signup_landing_label || '').replace(/^SEO 落地页 · /, 'SEO: ');
                  const isBusy = busyUserId === u.id;
                  return (
                    <tr key={u.id}>
                      <td>
                        <div className="admin-user-cell">
                          <span className={`admin-user-avatar ${u.is_admin ? 'is-admin' : ''}`}>
                            {u.email.slice(0, 1).toUpperCase()}
                          </span>
                          <div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                              <strong>{u.email}</strong>
                              {u.is_admin && <span className="admin-badge admin-badge-blue">管理员</span>}
                            </div>
                            <span className="admin-sub-val admin-mono">#{u.id}</span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div className="admin-attr-cell">
                          <span className={`admin-badge ${chBadge}`}>{u.signup_channel_label || '未记录'}</span>
                          {u.signup_source && <span className="admin-attr-detail">{u.signup_source}</span>}
                          {landingShort && <span className="admin-attr-landing">{landingShort}</span>}
                        </div>
                      </td>
                      <td>
                        <div>{fmtDateTime(u.created_at)}</div>
                        <div className="admin-sub-val">活跃 {fmtDateTime(u.last_active_at)}</div>
                      </td>
                      <td>
                        <div>
                          <strong>{u.api_calls_total.toLocaleString('zh-CN')}</strong>
                          <span className="admin-sub-val"> / 今日 {u.api_calls_today}</span>
                        </div>
                        <div className="admin-sub-val">
                          {u.effective_rpm_limit === 0 && u.effective_daily_limit === 0
                            ? '配额：白名单不限流'
                            : `配额：${u.effective_rpm_limit || '不限'}/分 · ${
                                u.effective_daily_limit ? u.effective_daily_limit.toLocaleString('zh-CN') : '不限'
                              }/日`}
                        </div>
                      </td>
                      <td>{u.plants_count}</td>
                      <td>
                        {u.token_status === 'active' ? (
                          <span className="admin-badge admin-badge-dot admin-badge-green">正常</span>
                        ) : u.token_status === 'revoked' ? (
                          <span className="admin-badge admin-badge-dot admin-badge-red">已禁用</span>
                        ) : (
                          <span className="admin-badge admin-badge-gray">未生成</span>
                        )}
                      </td>
                      <td>
                        <div className="admin-row-actions">
                          {u.token_status !== 'none' && (
                            <button
                              type="button"
                              className="admin-btn admin-btn-xs"
                              disabled={isBusy}
                              onClick={() => void toggleTokenStatus(u)}
                            >
                              {u.token_status === 'active' ? '禁用 Token' : '恢复 Token'}
                            </button>
                          )}
                          {!u.is_admin && (
                            <button
                              type="button"
                              className="admin-btn admin-btn-xs"
                              disabled={isBusy}
                              onClick={() => setQuotaTarget(u)}
                            >
                              调配额
                            </button>
                          )}
                          {!u.is_admin && (
                            <button
                              type="button"
                              className="admin-btn admin-btn-xs"
                              disabled={isBusy}
                              onClick={() => setResetTarget(u)}
                            >
                              重置密码
                            </button>
                          )}
                          {!u.is_admin && (
                            <button
                              type="button"
                              className="admin-btn admin-btn-xs admin-btn-danger"
                              disabled={isBusy}
                              onClick={() => setDeleteTarget(u)}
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
                  <td colSpan={7} className="admin-empty">
                    {loading ? '正在加载用户列表…' : '暂无匹配用户'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <AdminPagination
          page={currentPage}
          totalPages={totalPages}
          total={totalMatched}
          pageSize={pageSize}
          onPageChange={onPageChange}
          onPageSizeChange={onPageSizeChange}
          unitLabel="位用户"
          disabled={loading}
        />
      </div>

      <AdminQuotaModal
        open={Boolean(quotaTarget)}
        email={quotaTarget?.email || ''}
        initialRpm={quotaTarget?.rpm_limit ?? 0}
        initialDaily={quotaTarget?.daily_limit ?? 0}
        busy={quotaTarget ? busyUserId === quotaTarget.id : false}
        onSubmit={(rpm, daily) => void handleSaveQuota(rpm, daily)}
        onClose={() => setQuotaTarget(null)}
      />

      <AdminResetPasswordModal
        open={Boolean(resetTarget)}
        email={resetTarget?.email || ''}
        busy={resetTarget ? busyUserId === resetTarget.id : false}
        onSubmit={(pwd) => void handleResetPassword(pwd)}
        onClose={() => setResetTarget(null)}
      />

      <AdminConfirmModal
        open={Boolean(deleteTarget)}
        title="确认删除用户"
        description={
          <>
            即将永久删除用户 <strong>{deleteTarget?.email}</strong>。该用户的登录会话、API Token 与虚拟电厂配置数据将一并清除且不可恢复。
          </>
        }
        confirmLabel="永久删除"
        busy={deleteTarget ? busyUserId === deleteTarget.id : false}
        onConfirm={() => void handleDeleteUser()}
        onClose={() => setDeleteTarget(null)}
      />
    </>
  );
}
