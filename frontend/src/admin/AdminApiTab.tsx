import { useMemo, useState } from 'react';
import { IconSearch } from './AdminIcons';
import { fmtDateTime, type ApiStatsData } from './types';

export default function AdminApiTab({
  apiStats,
  errorsOnly,
  onErrorsOnlyChange,
}: {
  apiStats: ApiStatsData;
  errorsOnly: boolean;
  onErrorsOnlyChange: (v: boolean) => void;
}) {
  const [logQuery, setLogQuery] = useState('');

  const filteredLogs = useMemo(() => {
    const q = logQuery.trim().toLowerCase();
    if (!q) return apiStats.recent_logs;
    return apiStats.recent_logs.filter((l) => {
      const hay = `${l.email} ${l.endpoint} ${l.client_type} ${l.status_code} ${l.params_summary}`.toLowerCase();
      return hay.includes(q);
    });
  }, [apiStats.recent_logs, logQuery]);

  const errHigh = apiStats.summary.error_rate >= 5;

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
          <span className="admin-kpi-sub">服务端处理耗时</span>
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
          <div>
            <h2 className="admin-card-title">最近 API 请求日志（最多 40 条）</h2>
            <p className="admin-card-desc">支持按用户邮箱、接口路径、状态码或参数实时检索</p>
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
                onChange={(e) => onErrorsOnlyChange(e.target.checked)}
              />
              <span>仅看异常（4xx/5xx）</span>
            </label>
          </div>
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
              {filteredLogs.length ? (
                filteredLogs.map((l) => (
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
                    {apiStats.recent_logs.length ? '无匹配的请求日志' : '暂无日志记录'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}
