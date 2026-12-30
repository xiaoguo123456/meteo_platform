import { useCallback, useEffect, useState } from 'react';
import CustomSelect, { type CustomSelectOption } from './CustomSelect';
import { IconSearch } from './admin/AdminIcons';
import { AdminConfirmModal } from './admin/AdminModal';
import AdminPagination from './admin/AdminPagination';
import { fmtDateTime } from './admin/types';
import { fetchJson, mutateJson } from './net';

export type FeedbackStatus = 'open' | 'planned' | 'resolved' | 'archived';
export type FeedbackCategory = 'bug' | 'data' | 'feature' | 'quota';

export type FeedbackThreadMessage = {
  id: number;
  feedback_id: number;
  sender_role: 'user' | 'admin';
  sender_email?: string;
  body: string;
  has_screenshot: boolean;
  screenshot_url: string | null;
  created_at: string;
};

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
  admin_reply: string;
  replied_at: string;
  reply_read_at: string;
  admin_read_at?: string;
  has_reply: boolean;
  reply_unread: boolean;
  admin_unread?: boolean;
  can_reply: boolean;
  message_count?: number;
  reply_count?: number;
  followup_count?: number;
  last_message_role?: 'user' | 'admin';
  last_message_preview?: string;
  last_message_at?: string;
  messages?: FeedbackThreadMessage[];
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
    replied?: number;
    unread_followups?: number;
  };
  total: number;
  page?: number;
  page_size?: number;
  total_pages?: number;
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
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [data, setData] = useState<FeedbackListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [busyId, setBusyId] = useState<number | null>(null);
  const [noteDrafts, setNoteDrafts] = useState<Record<number, string>>({});
  const [replyOpen, setReplyOpen] = useState<Record<number, boolean>>({});
  const [replyDrafts, setReplyDrafts] = useState<Record<number, string>>({});
  const [resolveOnReply, setResolveOnReply] = useState<Record<number, boolean>>({});
  const [lightboxUrl, setLightboxUrl] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<FeedbackItem | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim());
      setPage(1);
    }, 260);
    return () => window.clearTimeout(timer);
  }, [query]);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const qs = new URLSearchParams({
        status: statusFilter,
        category: catFilter,
        q: debouncedQuery,
        page: String(page),
        page_size: String(pageSize),
      });
      const res = await fetchJson<FeedbackListResponse>(`/api/admin/feedback?${qs}`, { cache: 'no-store' });
      setData(res);
      if (res.page && res.page !== page) setPage(res.page);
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
  }, [statusFilter, catFilter, debouncedQuery, page, pageSize, onOpenCountChange]);

  useEffect(() => {
    void load();
  }, [load, refreshNonce]);

  const updateItem = async (
    id: number,
    patch: { status?: FeedbackStatus; admin_note?: string },
  ): Promise<boolean> => {
    setBusyId(id);
    setError('');
    try {
      await mutateJson(`/api/admin/feedback/${id}`, {
        method: 'PATCH',
        body: patch,
        timeout: 15000,
      });
      await load();
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : '更新反馈失败');
      return false;
    } finally {
      setBusyId(null);
    }
  };

  const openReplyEditor = (item: FeedbackItem) => {
    setReplyDrafts((prev) => ({ ...prev, [item.id]: prev[item.id] ?? '' }));
    setResolveOnReply((prev) => ({
      ...prev,
      [item.id]: item.status === 'open',
    }));
    setReplyOpen((prev) => ({ ...prev, [item.id]: true }));
  };

  const sendReplyMessage = async (item: FeedbackItem) => {
    const text = (replyDrafts[item.id] ?? '').trim();
    if (!text) return;
    setBusyId(item.id);
    setError('');
    try {
      const markResolved = Boolean(resolveOnReply[item.id]) && item.status !== 'resolved';
      await mutateJson(`/api/admin/feedback/${item.id}/messages`, {
        method: 'POST',
        body: {
          body: text,
          ...(markResolved ? { status: 'resolved' } : {}),
        },
        timeout: 15000,
      });
      setReplyDrafts((prev) => ({ ...prev, [item.id]: '' }));
      setReplyOpen((prev) => ({ ...prev, [item.id]: false }));
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '发送站内回复失败');
    } finally {
      setBusyId(null);
    }
  };

  const withdrawMessage = async (feedbackId: number, messageId: number) => {
    setBusyId(feedbackId);
    setError('');
    try {
      await mutateJson(`/api/admin/feedback/${feedbackId}/messages/${messageId}`, {
        method: 'DELETE',
        timeout: 15000,
      });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '撤回回复失败');
    } finally {
      setBusyId(null);
    }
  };

  const markFollowupRead = async (feedbackId: number) => {
    setBusyId(feedbackId);
    setError('');
    try {
      await mutateJson(`/api/admin/feedback/${feedbackId}/read`, {
        method: 'POST',
        timeout: 15000,
      });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : '标记已读失败');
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

  const summary = data?.summary ?? {
    total: 0,
    open: 0,
    planned: 0,
    resolved: 0,
    archived: 0,
    today: 0,
    replied: 0,
    unread_followups: 0,
  };

  return (
    <>
      {error && <div className="admin-error">{error}</div>}

      <div className="admin-kpi-grid admin-kpi-grid-4">
        <div className="admin-kpi">
          <span className="admin-kpi-label">待处理反馈</span>
          <span className="admin-kpi-val" style={{ color: summary.open > 0 ? '#c75b00' : undefined }}>
            {summary.open}
          </span>
          <span className="admin-kpi-sub">
            计划中 {summary.planned} 条
            {(summary.unread_followups ?? 0) > 0 ? ` · 新追问 ${summary.unread_followups} 条` : ''}
          </span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">今日新增</span>
          <span className="admin-kpi-val">{summary.today}</span>
          <span className="admin-kpi-sub">登录用户提交 · 支持连续对话</span>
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
          <span className="admin-kpi-sub">已站内回复 {summary.replied ?? 0} 条</span>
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
                onClick={() => {
                  setStatusFilter(sf.id);
                  setPage(1);
                }}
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
              onChange={(v) => {
                setCatFilter(v as 'all' | FeedbackCategory);
                setPage(1);
              }}
              options={CATEGORY_OPTIONS}
            />
            <div className="admin-search-box">
              <span className="admin-search-ico">
                <IconSearch size={14} />
              </span>
              <input
                type="search"
                className="admin-input"
                placeholder="搜索反馈内容、对话记录、邮箱、页面或备注…"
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
              const isReplying = Boolean(replyOpen[item.id]);
              const replyDraft = replyDrafts[item.id] ?? '';
              const canSendReply = Boolean(replyDraft.trim());
              const thread = item.messages ?? [];
              const lastAdminIdx = thread.reduce((acc, m, i) => (m.sender_role === 'admin' ? i : acc), -1);
              const totalTurns = item.message_count ?? 1 + thread.length;
              return (
                <article
                  key={item.id}
                  className={`admin-fb-item${item.status === 'open' || item.admin_unread ? ' is-open' : ''}`}
                >
                  <div className="admin-fb-top">
                    <div className="admin-fb-badges">
                      <span className="admin-fb-id">#{item.id}</span>
                      <span className={`admin-badge ${CATEGORY_BADGE[item.category]}`}>{item.category_label}</span>
                      <span className={`admin-badge admin-badge-dot ${STATUS_BADGE[item.status]}`}>
                        {item.status_label}
                      </span>
                      {item.admin_unread && (
                        <span className="admin-badge admin-badge-red">用户新追问</span>
                      )}
                      {item.has_reply && (
                        <span className={`admin-badge ${item.reply_unread ? 'admin-badge-blue' : 'admin-badge-green'}`}>
                          {item.reply_unread ? '已回复 · 待查看' : '已回复 · 已读'}
                        </span>
                      )}
                      {totalTurns > 1 && <span className="admin-fb-turns">对话 {totalTurns} 条</span>}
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

                  {thread.length > 0 && (
                    <div className="admin-fb-thread" aria-label={`反馈 #${item.id} 连续对话记录`}>
                      {thread.map((msg, idx) => {
                        const isAdminMsg = msg.sender_role === 'admin';
                        const isLastAdmin = isAdminMsg && idx === lastAdminIdx;
                        const isFreshFollowup =
                          !isAdminMsg &&
                          Boolean(item.admin_unread) &&
                          (!item.admin_read_at || msg.created_at > item.admin_read_at);
                        return (
                          <div
                            key={msg.id}
                            className={`admin-fb-msg ${isAdminMsg ? 'is-admin' : 'is-user'}${isFreshFollowup ? ' is-fresh' : ''}`}
                          >
                            <div className="admin-fb-msg-head">
                              <div className="admin-fb-msg-title">
                                <strong>{isAdminMsg ? '开发者回复' : '用户追问'}</strong>
                                <span>{fmtDateTime(msg.created_at)}</span>
                                {isFreshFollowup && <span className="admin-fb-new-tag">未读追问</span>}
                                {isLastAdmin && (
                                  <span className={`admin-fb-read-tag${item.reply_unread ? ' is-unread' : ''}`}>
                                    {item.reply_unread
                                      ? '用户未读'
                                      : `用户已读${item.reply_read_at ? ` · ${fmtDateTime(item.reply_read_at)}` : ''}`}
                                  </span>
                                )}
                              </div>
                              {isAdminMsg && (
                                <button
                                  type="button"
                                  className="admin-btn admin-btn-xs"
                                  disabled={isBusy}
                                  onClick={() => void withdrawMessage(item.id, msg.id)}
                                >
                                  撤回
                                </button>
                              )}
                            </div>
                            <div className="admin-fb-msg-body">
                              <p className="admin-fb-reply-text">{msg.body}</p>
                              {msg.has_screenshot && msg.screenshot_url && (
                                <button
                                  type="button"
                                  className="admin-fb-shot-btn admin-fb-shot-sm"
                                  title="点击查看大图"
                                  onClick={() => setLightboxUrl(msg.screenshot_url)}
                                >
                                  <img src={msg.screenshot_url} alt={`对话消息 #${msg.id} 截图`} loading="lazy" />
                                  <span>查看截图</span>
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {item.can_reply && isReplying && (
                    <div className="admin-fb-reply-editor">
                      <div className="admin-fb-reply-editor-head">
                        <strong>
                          {item.has_reply ? `继续回复 ${item.user_email}` : `站内回复给 ${item.user_email}`}
                        </strong>
                        <span>发送后将追加到对话记录，用户右下角「我的反馈」会亮起未读红点</span>
                      </div>
                      <textarea
                        className="admin-fb-reply-textarea"
                        rows={4}
                        maxLength={2000}
                        disabled={isBusy}
                        value={replyDraft}
                        placeholder="输入给用户的回复内容（支持换行，Ctrl+Enter / ⌘+Enter 快捷发送）…"
                        onChange={(e) => setReplyDrafts((prev) => ({ ...prev, [item.id]: e.target.value }))}
                        onKeyDown={(e) => {
                          if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !isBusy && canSendReply) {
                            e.preventDefault();
                            void sendReplyMessage(item);
                          }
                        }}
                      />
                      <div className="admin-fb-reply-editor-foot">
                        <div className="admin-fb-reply-editor-left">
                          {item.status !== 'resolved' && (
                            <label className="admin-fb-reply-check">
                              <input
                                type="checkbox"
                                checked={Boolean(resolveOnReply[item.id])}
                                disabled={isBusy}
                                onChange={(e) =>
                                  setResolveOnReply((prev) => ({ ...prev, [item.id]: e.target.checked }))
                                }
                              />
                              <span>同时标记为「已解决」</span>
                            </label>
                          )}
                          <span className="admin-fb-reply-count">{replyDraft.length} / 2000</span>
                        </div>
                        <div className="admin-fb-reply-editor-btns">
                          <button
                            type="button"
                            className="admin-btn"
                            disabled={isBusy}
                            onClick={() => setReplyOpen((prev) => ({ ...prev, [item.id]: false }))}
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            className="admin-btn admin-btn-primary"
                            disabled={isBusy || !canSendReply}
                            onClick={() => void sendReplyMessage(item)}
                          >
                            {isBusy ? '发送中…' : '发送回复'}
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="admin-fb-meta">
                    <span>提交人：{item.user_email || '匿名游客'}</span>
                    {!item.can_reply && <span className="admin-fb-guest-tip">未登录提交 · 仅支持按联系方式回复</span>}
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

                    {item.can_reply && (
                      <button
                        type="button"
                        className={`admin-btn${(!item.has_reply || item.admin_unread) && !isReplying ? ' admin-btn-primary' : ''}`}
                        disabled={isBusy}
                        onClick={() => {
                          if (isReplying) {
                            setReplyOpen((prev) => ({ ...prev, [item.id]: false }));
                          } else {
                            openReplyEditor(item);
                          }
                        }}
                      >
                        {isReplying
                          ? '收起回复'
                          : item.admin_unread
                            ? '回复追问'
                            : item.has_reply
                              ? '继续回复'
                              : '回复用户'}
                      </button>
                    )}

                    {item.admin_unread && (
                      <button
                        type="button"
                        className="admin-btn"
                        disabled={isBusy}
                        onClick={() => void markFollowupRead(item.id)}
                      >
                        标为已读
                      </button>
                    )}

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
                      className="admin-btn"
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

        <AdminPagination
          page={data?.page ?? page}
          totalPages={data?.total_pages ?? 1}
          total={data?.total ?? 0}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(next) => {
            setPageSize(next);
            setPage(1);
          }}
          unitLabel="条反馈"
          disabled={loading}
        />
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
