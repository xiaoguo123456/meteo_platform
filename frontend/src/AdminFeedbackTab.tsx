import { useCallback, useEffect, useState } from 'react';
import CustomSelect, { type CustomSelectOption } from './CustomSelect';
import { IconSearch } from './admin/AdminIcons';
import { AdminConfirmModal } from './admin/AdminModal';
import { fmtDateTime } from './admin/types';
import { fetchJson, mutateJson } from './net';

export type FeedbackStatus = 'open' | 'planned' | 'resolved' | 'archived';
export type FeedbackCategory = 'bug' | 'data' | 'feature' | 'quota';

export type FeedbackItem = {
  id: number;
  category: FeedbackCategory;
  category_label: string;
  message: string;
  contact: string;
  page: string;
  page_label: string;
  page_url: string;
  viewport: string;
  user_id: number | null;
  user_email: string;
  ip: string;
  user_agent: string;
  has_screenshot: boolean;
  screenshot_url: string | null;
  status: FeedbackStatus;
  status_label: string;
  admin_note: string;
  created_at: string;
  updated_at: string;
};

export type FeedbackListResponse = {
  summary: {
    total: number;
    open: number;
    planned: number;
    resolved: number;
    archived: number;
    today: number;
  };
  total: number;
  items: FeedbackItem[];
};

const STATUS_FILTERS: { id: 'all' | FeedbackStatus; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'open', label: '待处理' },
  { id: 'planned', label: '计划中' },
  { id: 'resolved', label: '已解决' },
  { id: 'archived', label: '已归档' },
];

const CATEGORY_OPTIONS: CustomSelectOption[] = [
  { value: 'all', label: '全部类型' },
  { value: 'bug', label: '问题报错', dotColor: '#f53f3f' },
  { value: 'data', label: '数据纠错', dotColor: '#ff7d00' },
  { value: 'feature', label: '功能建议', dotColor: '#165dff' },
  { value: 'quota', label: '提额与合作', dotColor: '#722ed1' },
];

const ITEM_STATUS_OPTIONS: CustomSelectOption[] = [
  { value: 'open', label: '待处理', dotColor: '#ff7d00' },
  { value: 'planned', label: '计划中', dotColor: '#165dff' },
  { value: 'resolved', label: '已解决', dotColor: '#00b42a' },
  { value: 'archived', label: '已归档', dotColor: '#8490a3' },
];

const CATEGORY_BADGE: Record<FeedbackCategory, string> = {
  bug: 'admin-badge-red',
  data: 'admin-badge-amber',
  feature: 'admin-badge-blue',
  quota: 'admin-badge-purple',
};

const STATUS_BADGE: Record<FeedbackStatus, string> = {
  open: 'admin-badge-amber',
  planned: 'admin-badge-blue',
  resolved: 'admin-badge-green',
  archived: 'admin-badge-gray',
};

export default function AdminFeedbackTab({
  refreshNonce,
  onOpenCountChange,
}: {
  refreshNonce: number;
  onOpenCountChange?: (openCount: number) => void;
}) {
  const [statusFilter, setStatusFilter] = useState<'all' | FeedbackStatus>('all');
  const [catFilter, setCatFilter] = useState<'all' | FeedbackCategory>('all');
  const [query, setQuery] = useState('');
  const [data, setData] = useState<FeedbackListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [busyId, setBusyId] = useState<number | null>(null);
  const [noteDrafts, setNoteDrafts] = useState<Record<number, string>>({});
  const [lightboxUrl, setLightboxUrl] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<FeedbackItem | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const qs = new URLSearchParams({
        status: statusFilter,
        category: catFilter,
        q: query.trim(),
        limit: '150',
      });
      const res = await fetchJson<FeedbackListResponse>(`/api/admin/feedback?${qs}`, { cache: 'no-store' });
      setData(res);
      onOpenCountChange?.(res.summary.open);
      setNoteDrafts((prev) => {
        const next: Record<number, string> = {};
        for (const it of res.items) {
          next[it.id] = prev[it.id] !== undefined ? prev[it.id] : it.admin_note;
        }
        return next;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载用户反馈失败');
    } finally {
      setLoading(false);
    }
  }, [statusFilter, catFilter, query, onOpenCountChange]);

  useEffect(() => {
    void load();
  }, [load, refreshNonce]);

  const updateItem = async (id: number, patch: { status?: FeedbackStatus; admin_note?: string }) => {
    setBusyId(id);
    setError('');
    try {
      await mutateJson(`/api/admin/feedback/${id}`, {
        method: 'PATCH',
        body: patch,
        timeout: 15000,
      });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '更新反馈失败');
    } finally {
      setBusyId(null);
    }
  };

  const confirmDeleteItem = async () => {
    if (!deleteTarget) return;
    const item = deleteTarget;
    setBusyId(item.id);
    setError('');
    try {
      await mutateJson(`/api/admin/feedback/${item.id}`, { method: 'DELETE', timeout: 15000 });
      setDeleteTarget(null);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败');
    } finally {
      setBusyId(null);
    }
  };

  const summary = data?.summary ?? { total: 0, open: 0, planned: 0, resolved: 0, archived: 0, today: 0 };

  return (
    <>
      {error && <div className="admin-error">{error}</div>}

      <div className="admin-kpi-grid admin-kpi-grid-4">
        <div className="admin-kpi">
          <span className="admin-kpi-label">待处理反馈</span>
          <span className="admin-kpi-val" style={{ color: summary.open > 0 ? '#c75b00' : undefined }}>
            {summary.open}
          </span>
          <span className="admin-kpi-sub">计划中 {summary.planned} 条</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">今日新增</span>
          <span className="admin-kpi-val">{summary.today}</span>
          <span className="admin-kpi-sub">含匿名与登录用户</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">已解决</span>
          <span className="admin-kpi-val" style={{ color: '#008a24' }}>
            {summary.resolved}
          </span>
          <span className="admin-kpi-sub">已归档 {summary.archived} 条</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">累计收到</span>
          <span className="admin-kpi-val">{summary.total}</span>
          <span className="admin-kpi-sub">支持文字与截图附件</span>
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-fb-toolbar">
          <div className="admin-range" role="group" aria-label="按反馈状态筛选">
            {STATUS_FILTERS.map((sf) => (
              <button
                key={sf.id}
                type="button"
                className={statusFilter === sf.id ? 'active' : ''}
                onClick={() => setStatusFilter(sf.id)}
              >
                {sf.label}
                {sf.id === 'open' && summary.open > 0 ? ` (${summary.open})` : ''}
              </button>
            ))}
          </div>

          <div className="admin-fb-filters">
            <CustomSelect
              className="admin-fb-cat-select"
              ariaLabel="按反馈类型筛选"
              highlightActive={catFilter !== 'all'}
              searchable={false}
              menuMinWidth={154}
              value={catFilter}
              onChange={(v) => setCatFilter(v as 'all' | FeedbackCategory)}
              options={CATEGORY_OPTIONS}
            />
            <div className="admin-search-box">
              <span className="admin-search-ico">
                <IconSearch size={14} />
              </span>
              <input
                type="search"
                className="admin-input"
                placeholder="搜索反馈内容、邮箱、页面或备注…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          </div>
        </div>

        {loading && !data ? (
          <div className="admin-empty">正在加载用户反馈…</div>
        ) : data && data.items.length > 0 ? (
          <div className="admin-fb-list">
            {data.items.map((item) => {
              const draft = noteDrafts[item.id] ?? item.admin_note;
              const noteDirty = draft.trim() !== item.admin_note.trim();
              const isBusy = busyId === item.id;
              return (
                <article key={item.id} className={`admin-fb-item${item.status === 'open' ? ' is-open' : ''}`}>
                  <div className="admin-fb-top">
                    <div className="admin-fb-badges">
                      <span className="admin-fb-id">#{item.id}</span>
                      <span className={`admin-badge ${CATEGORY_BADGE[item.category]}`}>{item.category_label}</span>
                      <span className={`admin-badge admin-badge-dot ${STATUS_BADGE[item.status]}`}>
                        {item.status_label}
                      </span>
                      <span className="admin-fb-page" title={item.page_url || item.page}>
                        {item.page_label}
                      </span>
                    </div>
                    <div className="admin-fb-time">{fmtDateTime(item.created_at)}</div>
                  </div>

                  <div className="admin-fb-body">
                    <p className="admin-fb-message">{item.message}</p>
                    {item.has_screenshot && item.screenshot_url && (
                      <button
                        type="button"
                        className="admin-fb-shot-btn"
                        title="点击查看大图"
                        onClick={() => setLightboxUrl(item.screenshot_url)}
                      >
                        <img src={item.screenshot_url} alt={`反馈 #${item.id} 截图`} loading="lazy" />
                        <span>查看截图</span>
                      </button>
                    )}
                  </div>

                  <div className="admin-fb-meta">
                    <span>提交人：{item.user_email || '匿名游客'}</span>
                    {item.contact && <span>联系方式：{item.contact}</span>}
                    {item.viewport && <span>视口：{item.viewport}</span>}
                    {item.ip && <span className="admin-mono">IP：{item.ip}</span>}
                    {item.page_url && (
                      <span className="admin-fb-url" title={item.page_url}>
                        路径：{item.page_url}
                      </span>
                    )}
                  </div>

                  <div className="admin-fb-actions">
                    <CustomSelect
                      className="admin-fb-status-select"
                      size="sm"
                      ariaLabel={`修改反馈 #${item.id} 状态`}
                      searchable={false}
                      menuMinWidth={132}
                      value={item.status}
                      disabled={isBusy}
                      onChange={(v) => void updateItem(item.id, { status: v as FeedbackStatus })}
                      options={ITEM_STATUS_OPTIONS}
                    />

                    <input
                      type="text"
                      className="admin-input admin-fb-note-input"
                      placeholder="填写处理备注（仅管理员可见）…"
                      maxLength={500}
                      value={draft}
                      disabled={isBusy}
                      onChange={(e) => setNoteDrafts((prev) => ({ ...prev, [item.id]: e.target.value }))}
                    />

                    <button
                      type="button"
                      className="admin-btn admin-btn-primary"
                      disabled={isBusy || !noteDirty}
                      onClick={() => void updateItem(item.id, { admin_note: draft })}
                    >
                      保存备注
                    </button>

                    <button
                      type="button"
                      className="admin-btn admin-btn-danger"
                      disabled={isBusy}
                      onClick={() => setDeleteTarget(item)}
                    >
                      删除
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        ) : (
          <div className="admin-empty">当前筛选条件下暂无用户反馈</div>
        )}
      </div>

      <AdminConfirmModal
        open={Boolean(deleteTarget)}
        title="确认删除用户反馈"
        description={
          <>
            确认删除反馈 <strong>#{deleteTarget?.id}</strong> 吗？该条反馈及附带的截图文件都会一并清理且无法恢复。
          </>
        }
        confirmLabel="确认删除"
        busy={deleteTarget ? busyId === deleteTarget.id : false}
        onConfirm={() => void confirmDeleteItem()}
        onClose={() => setDeleteTarget(null)}
      />

      {lightboxUrl && (
        <div className="fb-lightbox" role="dialog" aria-label="反馈截图大图" onClick={() => setLightboxUrl(null)}>
          <div className="fb-lightbox-inner" onClick={(e) => e.stopPropagation()}>
            <img src={lightboxUrl} alt="用户反馈截图大图" />
            <button type="button" className="fb-lightbox-close" onClick={() => setLightboxUrl(null)}>
              关闭预览
            </button>
          </div>
        </div>
      )}
    </>
  );
}
