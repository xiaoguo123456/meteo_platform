import AdminBriefingWebhooksCard from '../AdminBriefingWebhooksCard';
import {
  SPOT_PRICE_STATE_TEXT,
  fmtDateTime,
  fmtDateTimeWithYear,
  type SpotPriceStatus,
  type SystemData,
} from './types';

function meterTone(pct: number): string {
  if (pct >= 85) return 'is-danger';
  if (pct >= 70) return 'is-warn';
  return 'is-ok';
}

function priceStatusBadgeClass(state: SpotPriceStatus['state']): string {
  if (state === 'valid') return 'admin-badge-green';
  if (state === 'expired' || state === 'missing') return 'admin-badge-red';
  if (state === 'error') return 'admin-badge-amber';
  return 'admin-badge-gray';
}

export default function AdminSystemTab({
  system,
  priceStatus,
}: {
  system: SystemData;
  priceStatus?: SpotPriceStatus | null;
}) {
  const readySteps = system.ensemble.ready_steps ?? 0;
  const totalSteps = Math.max(1, system.ensemble.total_steps ?? 41);
  const ensemblePct = Math.min(100, Math.round((readySteps / totalSteps) * 100));

  return (
    <>
      <div className="admin-kpi-grid">
        <div className="admin-kpi">
          <span className="admin-kpi-label">磁盘使用率</span>
          <span className="admin-kpi-val">{system.disk.used_pct}%</span>
          <div className="admin-meter-track">
            <div
              className={`admin-meter-fill ${meterTone(system.disk.used_pct)}`}
              style={{ width: `${Math.min(100, system.disk.used_pct)}%` }}
            />
          </div>
          <span className="admin-kpi-sub">
            剩余 {system.disk.free_gb} GB / 共 {system.disk.total_gb} GB
          </span>
        </div>

        <div
          className="admin-kpi"
          title={
            system.memory && system.memory.cache_mb != null
              ? `工作集 ${system.memory.used_mb} MB / 限额 ${system.memory.total_mb} MB` +
                (system.memory.rss_mb != null ? ` · 匿名内存(RSS) ${system.memory.rss_mb} MB` : '') +
                ` · 可回收页缓存 ${system.memory.cache_mb} MB` +
                (system.memory.raw_used_mb != null ? ` · 含缓存总计 ${system.memory.raw_used_mb} MB` : '')
              : undefined
          }
        >
          <span className="admin-kpi-label">内存占用</span>
          <span className="admin-kpi-val">{system.memory ? `${system.memory.used_pct}%` : '—'}</span>
          {system.memory && (
            <div className="admin-meter-track">
              <div
                className={`admin-meter-fill ${meterTone(system.memory.used_pct)}`}
                style={{ width: `${Math.min(100, system.memory.used_pct)}%` }}
              />
            </div>
          )}
          <span className="admin-kpi-sub">
            {system.memory
              ? `${system.memory.used_mb} / ${system.memory.total_mb} MB` +
                (system.memory.cache_mb != null && system.memory.cache_mb > 0
                  ? ` · 页缓存 ${system.memory.cache_mb} MB`
                  : '')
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
          <span className="admin-kpi-val admin-mono" style={{ fontSize: 23 }}>
            {system.version.short || 'dev'}
          </span>
          <span className="admin-kpi-sub">
            {system.version.branch ? `${system.version.branch} · ` : ''}API 缓存 {system.open_api_cache_entries} 条
          </span>
        </div>
      </div>

      <div className="admin-grid-2">
        <div className="admin-card">
          <div className="admin-card-head">
            <h2 className="admin-card-title">51 成员集合预报 & 现货电价状态</h2>
            <span
              className={`admin-badge admin-badge-dot ${
                system.ensemble.last_error
                  ? 'admin-badge-amber'
                  : ensemblePct >= 100
                    ? 'admin-badge-green'
                    : 'admin-badge-blue'
              }`}
            >
              {system.ensemble.syncing_run ? '同步中' : ensemblePct >= 100 ? '就绪' : `${ensemblePct}%`}
            </span>
          </div>

          <div className="admin-kv-list">
            <div className="admin-kv-row">
              <span className="admin-kv-key">集合预报最新起报</span>
              <span className="admin-kv-val admin-mono">{system.ensemble.active_run || '未就绪'}</span>
            </div>
            <div className="admin-bar-row">
              <div className="admin-bar-meta">
                <span className="admin-kv-key">集合预报时次进度</span>
                <span className="admin-bar-val">
                  {readySteps} / {totalSteps}
                  {system.ensemble.syncing_run ? `（同步 ${system.ensemble.syncing_run} 中）` : ''}
                </span>
              </div>
              <div className="admin-bar-track">
                <div
                  className="admin-bar-fill"
                  style={{ width: `${ensemblePct}%`, background: ensemblePct >= 100 ? '#00B42A' : '#165DFF' }}
                />
              </div>
            </div>
            <div className="admin-kv-row">
              <span className="admin-kv-key">集合预报最近报错</span>
              <span className="admin-kv-val" style={{ color: system.ensemble.last_error ? '#cb2634' : undefined }}>
                {system.ensemble.last_error || '无'}
              </span>
            </div>
          </div>

          <div className="admin-section-divider">
            <div className="admin-kv-list">
              {priceStatus && (
                <div className="admin-kv-row">
                  <span className="admin-kv-key">现货电价数据源</span>
                  <span
                    className={`admin-badge admin-badge-dot ${priceStatusBadgeClass(priceStatus.state)}`}
                    title={priceStatus.message || undefined}
                  >
                    {SPOT_PRICE_STATE_TEXT[priceStatus.state]}
                  </span>
                </div>
              )}
              <div className="admin-kv-row">
                <span className="admin-kv-key">现货电价最新交易日</span>
                <span className="admin-kv-val admin-mono">{system.spot_price.latest_date || '—'}</span>
              </div>
              <div className="admin-kv-row">
                <span className="admin-kv-key">现货电价覆盖省份</span>
                <span className="admin-kv-val">{system.spot_price.provinces} 省/网</span>
              </div>
              <div className="admin-kv-row">
                <span className="admin-kv-key">现货电价最近拉取</span>
                <span className="admin-kv-val">
                  {fmtDateTime(priceStatus?.last_data_at || system.spot_price.last_fetched_at)}
                </span>
              </div>
              {priceStatus?.estimated_expire_at && (
                <div className="admin-kv-row">
                  <span className="admin-kv-key">电价 Token 预计到期</span>
                  <span className="admin-kv-val admin-mono">
                    {fmtDateTimeWithYear(priceStatus.estimated_expire_at)}
                  </span>
                </div>
              )}
              {priceStatus && priceStatus.state !== 'valid' && (
                <div className="admin-kv-row">
                  <span className="admin-kv-key">数据源异常说明</span>
                  <span className="admin-kv-val" style={{ color: '#cb2634' }}>
                    {priceStatus.state === 'expired'
                      ? `${fmtDateTimeWithYear(priceStatus.checked_at)} 检测到失效，需更新 token`
                      : priceStatus.state === 'missing'
                        ? '未写入 token'
                        : priceStatus.message || '等待首次拉取'}
                  </span>
                </div>
              )}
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
                    <td>
                      <strong className="admin-mono">{m.model.toUpperCase()}</strong>
                    </td>
                    <td>
                      <span
                        className={`admin-badge admin-badge-dot ${
                          m.state === 'ready'
                            ? 'admin-badge-green'
                            : m.error
                              ? 'admin-badge-red'
                              : 'admin-badge-gray'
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
  );
}
