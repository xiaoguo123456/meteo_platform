import { useCallback, useEffect, useState } from 'react';

interface KeyItem {
  id: number;
  name: string;
  masked_key: string;
  status: 'active' | 'disabled';
  rpm_limit: number;
  daily_limit: number;
  expires_at: string | null;
  last_used_at: string | null;
  created_at: string;
  total_requests: number;
}

interface DashboardData {
  summary: {
    today_requests: number;
    today_errors: number;
    today_cache_hits: number;
    month_requests: number;
    daily_limit: number;
    rpm_limit: number;
    active_keys: number;
    max_keys: number;
  };
  keys: KeyItem[];
  trend: { day: string; requests: number; errors: number }[];
  logs: {
    id: number;
    key_name: string;
    endpoint: string;
    params_summary: string;
    status_code: number;
    latency_ms: number;
    cache_hit: boolean;
    client_type: string;
    created_at: string;
  }[];
}

interface Props {
  email: string | null | undefined;
  onRequireLogin: () => void;
  onRequireRegister: () => void;
  onAuthExpired: () => void;
}

function fmtIso(iso: string | null | undefined): string {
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

export default function OpenApiKeys({ email, onRequireLogin, onRequireRegister, onAuthExpired }: Props) {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // 新建弹窗状态
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [expiresDays, setExpiresDays] = useState<string>('');
  const [creating, setCreating] = useState(false);
  const [createdToken, setCreatedToken] = useState<string | null>(null);
  const [copiedToken, setCopiedToken] = useState(false);

  const loadDashboard = useCallback(async () => {
    if (!email) return;
    setLoading(true);
    setError('');
    try {
      const resp = await fetch('/api/open-api/keys', { cache: 'no-store' });
      if (resp.status === 401) {
        onAuthExpired();
        return;
      }
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setError(body.detail || '读取密钥列表失败');
        return;
      }
      setData(body);
    } catch (e) {
      setError(e instanceof Error ? e.message : '网络异常');
    } finally {
      setLoading(false);
    }
  }, [email, onAuthExpired]);

  useEffect(() => {
    if (email) void loadDashboard();
    else setData(null);
  }, [email, loadDashboard]);

  if (email === undefined) {
    return <div className="oa-card" style={{ textAlign: 'center', color: '#86909C', padding: 48 }}>正在验证登录状态…</div>;
  }

  if (!email) {
    return (
      <div className="oa-gate-card">
        <span className="oa-tag oa-tag-blue" style={{ marginBottom: 12 }}>晴川观象 · 气象开放平台</span>
        <h2 style={{ margin: '0 0 8px', fontSize: 22, color: '#1D2129' }}>登录获取专属 API Token</h2>
        <p style={{ margin: 0, fontSize: 14, color: '#4E5969' }}>
          直连平台自部署 Open-Meteo 数值预报引擎，零改造兼容原生协议，支持 Python、CLI 与 AI MCP 一键接入。
        </p>
        <div className="oa-gate-grid">
          <div className="oa-gate-feat">
            <h4>2,000 次 / 日免费额度</h4>
            <p>支持创建最多 5 个独立 Token 按项目隔离，实时统计近 14 天用量与调用日志。</p>
          </div>
          <div className="oa-gate-feat">
            <h4>4 大全球数值预报模型</h4>
            <p>内置 ECMWF IFS、AIFS、NOAA GFS 与 0.125° CMA GRAPES，毫秒级缓存加速。</p>
          </div>
          <div className="oa-gate-feat">
            <h4>AI 原生接入（MCP + CLI）</h4>
            <p>同一把 Token 即可在 Cursor、Claude、Dify 与本地脚本中随时拉取风光气象数据。</p>
          </div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'center', gap: 12 }}>
          <button className="oa-btn oa-btn-primary" style={{ height: 38, padding: '0 24px' }} onClick={onRequireLogin}>
            登录账号
          </button>
          <button className="oa-btn" style={{ height: 38, padding: '0 24px' }} onClick={onRequireRegister}>
            免费注册
          </button>
        </div>
      </div>
    );
  }

  const handleCreate = async () => {
    if (!newName.trim()) return;
    setCreating(true);
    setError('');
    try {
      const resp = await fetch('/api/open-api/keys', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: newName.trim(),
          expires_days: expiresDays ? Number(expiresDays) : null,
        }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setError(body.detail || '创建密钥失败');
        return;
      }
      setCreatedToken(body.token);
      setNewName('');
      setExpiresDays('');
      void loadDashboard();
    } finally {
      setCreating(false);
    }
  };

  const toggleStatus = async (item: KeyItem) => {
    const next = item.status === 'active' ? 'disabled' : 'active';
    await fetch(`/api/open-api/keys/${item.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: next }),
    });
    void loadDashboard();
  };

  const revokeKey = async (item: KeyItem) => {
    if (!window.confirm(`确定永久吊销密钥「${item.name}」？吊销后使用该密钥的脚本和 AI 将立即失效。`)) return;
    await fetch(`/api/open-api/keys/${item.id}`, { method: 'DELETE' });
    void loadDashboard();
  };

  const summary = data?.summary;
  const usagePct = summary ? Math.min(100, Math.round((summary.today_requests / Math.max(1, summary.daily_limit)) * 100)) : 0;
  const maxTrend = Math.max(1, ...(data?.trend.map((t) => t.requests) || [1]));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {error && <div className="oa-alert-err">{error}</div>}

      {/* 顶部 4 张 KPI 卡片 */}
      <div className="oa-kpi-grid">
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">今日已用 / 每日配额</span>
          <span className="oa-kpi-val oa-num">
            {summary?.today_requests ?? 0}
            <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}> / {summary?.daily_limit ?? 2000}</small>
          </span>
          <div className="oa-progress">
            <div className="oa-progress-fill" style={{ width: `${usagePct}%` }} />
          </div>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">本月累计调用</span>
          <span className="oa-kpi-val oa-num">{summary?.month_requests ?? 0}</span>
          <span className="oa-kpi-sub oa-num">今日缓存命中 {summary?.today_cache_hits ?? 0} 次</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">速率限制 (RPM)</span>
          <span className="oa-kpi-val oa-num">{summary?.rpm_limit ?? 60} <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}>次/分钟</small></span>
          <span className="oa-kpi-sub">REST API 与 MCP 共享配额</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">活跃 API Key</span>
          <span className="oa-kpi-val oa-num">
            {summary?.active_keys ?? 0}
            <small style={{ fontSize: 13, fontWeight: 500, color: '#86909C' }}> / {summary?.max_keys ?? 5}</small>
          </span>
          <span className="oa-kpi-sub">支持按应用独立吊销</span>
        </div>
      </div>

      {/* API Key 管理表 */}
      <div className="oa-card">
        <div className="oa-card-head">
          <div>
            <h3 className="oa-card-title">API 密钥管理</h3>
            <p className="oa-card-sub">后端仅存储密钥的 SHA-256 哈希，明文仅在创建时展示一次，请妥善保存。</p>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button className="oa-btn" onClick={() => void loadDashboard()} disabled={loading}>
              刷新
            </button>
            <button
              className="oa-btn oa-btn-primary"
              onClick={() => {
                setCreatedToken(null);
                setCreateOpen(true);
              }}
            >
              + 创建 API Key
            </button>
          </div>
        </div>

        <div className="oa-table-wrap">
          <table className="oa-table">
            <thead>
              <tr>
                <th>名称</th>
                <th>密钥（脱敏）</th>
                <th>状态</th>
                <th>累计调用</th>
                <th>最近使用</th>
                <th>创建时间</th>
                <th style={{ textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {(!data || data.keys.length === 0) && (
                <tr>
                  <td colSpan={7} style={{ textAlign: 'center', color: '#86909C', padding: 32 }}>
                    还没有 API Key，点击右上角「+ 创建 API Key」立即生成一个
                  </td>
                </tr>
              )}
              {data?.keys.map((k) => (
                <tr key={k.id}>
                  <td style={{ fontWeight: 600 }}>{k.name}</td>
                  <td style={{ fontFamily: 'ui-monospace, monospace', fontSize: 12.5 }}>{k.masked_key}</td>
                  <td>
                    <span className={`oa-tag ${k.status === 'active' ? 'oa-tag-green' : 'oa-tag-orange'}`}>
                      {k.status === 'active' ? '启用中' : '已禁用'}
                    </span>
                  </td>
                  <td className="oa-num">{k.total_requests}</td>
                  <td className="oa-num" style={{ color: '#4E5969' }}>{fmtIso(k.last_used_at)}</td>
                  <td className="oa-num" style={{ color: '#86909C' }}>{fmtIso(k.created_at)}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <button className="oa-btn oa-btn-sm" style={{ marginRight: 6 }} onClick={() => void toggleStatus(k)}>
                      {k.status === 'active' ? '禁用' : '启用'}
                    </button>
                    <button className="oa-btn oa-btn-sm oa-btn-danger" onClick={() => void revokeKey(k)}>
                      吊销
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* 近 14 天调用趋势 */}
      {data && (
        <div className="oa-card">
          <div className="oa-card-head" style={{ marginBottom: 8 }}>
            <h3 className="oa-card-title">近 14 天调用趋势</h3>
            <span className="oa-card-sub" style={{ margin: 0 }}>按北京时间每日汇总</span>
          </div>
          <div className="oa-trend-bars">
            {data.trend.map((t) => {
              const hPct = Math.round((t.requests / maxTrend) * 100);
              return (
                <div key={t.day} className="oa-trend-col" title={`${t.day}: ${t.requests} 次请求（错误 ${t.errors}）`}>
                  <span className="oa-num" style={{ fontSize: 11, color: '#4E5969' }}>{t.requests || ''}</span>
                  <div className="oa-trend-bar" style={{ height: `${Math.max(4, hPct)}%`, opacity: t.requests ? 1 : 0.18 }} />
                  <span className="oa-trend-day oa-num">{t.day.slice(5)}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 最近调用日志 */}
      {data && (
        <div className="oa-card">
          <div className="oa-card-head">
            <div>
              <h3 className="oa-card-title">最近调用记录</h3>
              <p className="oa-card-sub">保留最近 50 条 REST API 与 MCP 工具调用记录，便于排查脚本或 AI 请求。</p>
            </div>
          </div>
          <div className="oa-table-wrap">
            <table className="oa-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>来源</th>
                  <th>密钥</th>
                  <th>接口与参数</th>
                  <th>状态</th>
                  <th>耗时 / 缓存</th>
                </tr>
              </thead>
              <tbody>
                {data.logs.length === 0 && (
                  <tr>
                    <td colSpan={6} style={{ textAlign: 'center', color: '#86909C', padding: 28 }}>
                      暂无调用记录，使用您的 Token 发起第一次请求后会实时显示在这里
                    </td>
                  </tr>
                )}
                {data.logs.map((log) => (
                  <tr key={log.id}>
                    <td className="oa-num" style={{ whiteSpace: 'nowrap', color: '#4E5969' }}>{fmtIso(log.created_at)}</td>
                    <td>
                      <span className={`oa-tag ${log.client_type === 'mcp' ? 'oa-tag-purple' : 'oa-tag-blue'}`}>
                        {log.client_type.toUpperCase()}
                      </span>
                    </td>
                    <td>{log.key_name}</td>
                    <td>
                      <div style={{ fontFamily: 'ui-monospace, monospace', fontSize: 12 }}>{log.endpoint}</div>
                      <div style={{ fontSize: 11.5, color: '#86909C' }}>{log.params_summary}</div>
                    </td>
                    <td>
                      <span className={`oa-tag ${log.status_code < 300 ? 'oa-tag-green' : 'oa-tag-red'} oa-num`}>
                        {log.status_code}
                      </span>
                    </td>
                    <td className="oa-num" style={{ whiteSpace: 'nowrap' }}>
                      {log.latency_ms} ms {log.cache_hit && <span className="oa-tag oa-tag-blue" style={{ marginLeft: 4 }}>HIT</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 创建 Key 弹窗 */}
      {createOpen && (
        <div className="oa-modal-mask" onClick={() => setCreateOpen(false)}>
          <div className="oa-modal" onClick={(e) => e.stopPropagation()}>
            <h3 style={{ margin: '0 0 12px', fontSize: 17, color: '#1D2129' }}>
              {createdToken ? 'API Key 创建成功' : '创建新的 API Key'}
            </h3>
            {createdToken ? (
              <>
                <div className="oa-alert-warn">
                  请立即复制并保存下方密钥。出于安全策略，关闭此窗口后将无法再次查看完整明文。
                </div>
                <div className="oa-token-reveal">{createdToken}</div>
                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
                  <button
                    className="oa-btn oa-btn-primary"
                    onClick={async () => {
                      await navigator.clipboard.writeText(createdToken);
                      setCopiedToken(true);
                      setTimeout(() => setCopiedToken(false), 1800);
                    }}
                  >
                    {copiedToken ? '已复制到剪贴板' : '复制密钥'}
                  </button>
                  <button className="oa-btn" onClick={() => setCreateOpen(false)}>
                    我已保存，关闭
                  </button>
                </div>
              </>
            ) : (
              <>
                <div style={{ marginBottom: 14 }}>
                  <label className="oa-label">密钥名称（用于区分用途，如 Cursor MCP / 光伏回测脚本）</label>
                  <input
                    className="oa-input"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="例如：我的 Cursor MCP"
                    maxLength={60}
                    autoFocus
                  />
                </div>
                <div style={{ marginBottom: 18 }}>
                  <label className="oa-label">有效期</label>
                  <select className="oa-select" value={expiresDays} onChange={(e) => setExpiresDays(e.target.value)}>
                    <option value="">永不过期</option>
                    <option value="30">30 天</option>
                    <option value="90">90 天</option>
                    <option value="365">365 天</option>
                  </select>
                </div>
                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                  <button className="oa-btn" onClick={() => setCreateOpen(false)}>取消</button>
                  <button className="oa-btn oa-btn-primary" disabled={creating || !newName.trim()} onClick={() => void handleCreate()}>
                    {creating ? '生成中…' : '立即生成'}
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
