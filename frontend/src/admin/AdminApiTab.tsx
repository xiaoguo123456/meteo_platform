import { useEffect, useState } from 'react';
import { fetchJson } from '../net';
import { IconSearch } from './AdminIcons';
import AdminPagination from './AdminPagination';
import {
  fmtDateTime,
  type ApiLogRetention,
  type ApiLogRow,
  type ApiLogsResponse,
  type ApiStatsData,
  type PaginationMeta,
} from './types';

export default function AdminApiTab({
  apiStats,
  refreshNonce = 0,
}: {
  apiStats: ApiStatsData;
  refreshNonce?: number;
}) {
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
  const [retention, setRetention] = useState<ApiLogRetention | undefined>(apiStats.retention);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState('');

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
    const isDefaultSnapshot = !debouncedQuery && !errorsOnly && page === 1 && pageSize === 20;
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
      setRetention(apiStats.retention);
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
        if (res.retention) setRetention(res.retention);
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
  }, [apiStats, refreshNonce, debouncedQuery, errorsOnly, page, pageSize]);

  const errHigh = apiStats.summary.error_rate >= 5;
  const retDays = retention?.retention_days ?? 7;

  return (
    <>
      <div className="admin-kpi-grid">
        <div className="admin-kpi">
          <span className="admin-kpi-label">近 {apiStats.days} 天总调用</span>
          <span className="admin-kpi-val">{apiStats.summary.total_calls.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">异常请求 {apiStats.summary.total_errors} 次</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">缓存命中率</span>
          <span className="admin-kpi-val" style={{ color: '#008a24' }}>
            {apiStats.summary.cache_hit_rate}%
          </span>
          <div className="admin-meter-track">
            <div
              className="admin-meter-fill is-ok"
              style={{ width: `${Math.min(100, Math.max(0, apiStats.summary.cache_hit_rate))}%` }}
            />
          </div>
          <span className="admin-kpi-sub">命中内存 / 磁盘缓存占比</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">平均 / P95 延迟</span>
          <span className="admin-kpi-val">
            {apiStats.summary.avg_latency_ms} / {apiStats.summary.p95_latency_ms} ms
          </span>
          <span className="admin-kpi-sub">服务端处理耗时（近期明细抽样）</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">接口错误率</span>
          <span className="admin-kpi-val" style={{ color: errHigh ? '#cb2634' : undefined }}>
            {apiStats.summary.error_rate}%
          </span>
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
                      <span className="admin-mono">{ep.endpoint}</span>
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
            <h2 className="admin-card-title">调用方式（REST vs CLI / MCP）</h2>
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
                    {u.calls.toLocaleString('zh-CN')} 次{u.errors ? ` (${u.errors} 错)` : ''}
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
          <div>
            <h2 className="admin-card-title">最近 API 请求明细日志</h2>
            <p className="admin-card-desc">支持按用户邮箱、接口路径、状态码或参数实时检索</p>
            <div className="admin-retention-note">
              <span>
                自动清理策略：明细仅保留近 <strong>{retDays} 天</strong>
                {retention
                  ? `（单用户滚动上限 ${retention.max_logs_per_user.toLocaleString('zh-CN')} 条 · 全局封顶 ${retention.max_total_logs.toLocaleString('zh-CN')} 条 · 当前库内 ${retention.current_log_count.toLocaleString('zh-CN')} 条）`
                  : ''}
                ；日调用总量与趋势按日汇总永久保留
              </span>
            </div>
          </div>
          <div className="admin-toolbar-left">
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
              <span>仅看异常（4xx/5xx）</span>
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
                logs.map((l) => (
                  <tr key={l.id}>
                    <td>{fmtDateTime(l.created_at)}</td>
                    <td>{l.email}</td>
                    <td>
                      <span className="admin-badge admin-badge-blue">{l.client_type}</span>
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
                ))
              ) : (
                <tr>
                  <td colSpan={8} className="admin-empty">
                    {logsLoading
                      ? '正在加载请求日志…'
                      : debouncedQuery || errorsOnly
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
