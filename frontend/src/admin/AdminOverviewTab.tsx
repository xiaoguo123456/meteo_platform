import { useEffect, useMemo, useRef, useState } from 'react';
import type { MetricKey, OverviewData } from './types';

const METRICS: { key: MetricKey; label: string; color: string }[] = [
  { key: 'pv', label: '浏览量 PV', color: '#165DFF' },
  { key: 'uv', label: '独立访客 UV', color: '#00B42A' },
  { key: 'signups', label: '新增注册', color: '#FF7D00' },
  { key: 'api_calls', label: 'API 调用', color: '#722ED1' },
];

function fmtDelta(today: number, yesterday: number) {
  const diff = today - yesterday;
  if (diff === 0) return <span>较昨日持平</span>;
  const cls = diff > 0 ? 'admin-delta-up' : 'admin-delta-down';
  const sign = diff > 0 ? '+' : '';
  return (
    <span>
      较昨日{' '}
      <span className={cls}>
        {sign}
        {diff}
      </span>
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
  const H = 236;
  const padL = 44;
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
  const gradId = `adm-trend-grad-${metric}`;

  return (
    <div ref={wrapRef} className="admin-chart-wrap" onMouseLeave={() => setHoverIdx(null)}>
      <svg className="admin-chart-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="核心运营趋势图">
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={meta.color} stopOpacity="0.18" />
            <stop offset="100%" stopColor={meta.color} stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {yTicks.map((t, i) => (
          <g key={i}>
            <line
              x1={padL}
              y1={t.y}
              x2={W - padR}
              y2={t.y}
              stroke="#eef1f6"
              strokeWidth="1"
              strokeDasharray={i === 0 ? undefined : '3 3'}
            />
            <text x={padL - 8} y={t.y + 4} textAnchor="end" fontSize="11" fill="#8490a3">
              {t.val}
            </text>
          </g>
        ))}

        {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
        {linePath && (
          <path
            d={linePath}
            fill="none"
            stroke={meta.color}
            strokeWidth="2.2"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        )}

        {hovered && (
          <line
            x1={hovered.x}
            y1={padT}
            x2={hovered.x}
            y2={padT + innerH}
            stroke={meta.color}
            strokeOpacity="0.45"
            strokeWidth="1.2"
            strokeDasharray="3 3"
          />
        )}

        {pts.map((p, i) => (
          <g key={p.item.day}>
            {(i % stepLabel === 0 || i === pts.length - 1) && (
              <text x={p.x} y={H - 8} textAnchor="middle" fontSize="11" fill="#8490a3">
                {p.item.day.slice(5)}
              </text>
            )}
            <circle
              cx={p.x}
              cy={p.y}
              r={hoverIdx === i ? 4.8 : 2.8}
              fill="#ffffff"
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

export default function AdminOverviewTab({ overview }: { overview: OverviewData }) {
  const [metric, setMetric] = useState<MetricKey>('pv');

  return (
    <>
      <div className="admin-kpi-grid">
        <div className="admin-kpi">
          <span className="admin-kpi-label">今日浏览量 PV</span>
          <span className="admin-kpi-val">{overview.kpis.today_pv.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">{fmtDelta(overview.kpis.today_pv, overview.kpis.yesterday_pv)}</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">今日独立访客 UV</span>
          <span className="admin-kpi-val">{overview.kpis.today_uv.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">{fmtDelta(overview.kpis.today_uv, overview.kpis.yesterday_uv)}</span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">累计注册用户</span>
          <span className="admin-kpi-val">{overview.kpis.total_users.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">
            今日 +{overview.kpis.today_signups} · 近 7 日 +{overview.kpis.week_signups}
          </span>
        </div>
        <div className="admin-kpi">
          <span className="admin-kpi-label">今日 API 调用</span>
          <span className="admin-kpi-val">{overview.kpis.today_api_calls.toLocaleString('zh-CN')}</span>
          <span className="admin-kpi-sub">
            {fmtDelta(overview.kpis.today_api_calls, overview.kpis.yesterday_api_calls)}
          </span>
        </div>
      </div>

      <div className="admin-pulse-strip">
        <div className="admin-pulse-item">
          <span>活跃登录用户（Session 去重）</span>
          <strong>{overview.kpis.active_sessions.toLocaleString('zh-CN')}</strong>
        </div>
        <span className="admin-pulse-sep" aria-hidden="true" />
        <div className="admin-pulse-item">
          <span>虚拟电厂总数</span>
          <strong>{overview.kpis.total_plants.toLocaleString('zh-CN')}</strong>
        </div>
        <span className="admin-pulse-sep" aria-hidden="true" />
        <div className="admin-pulse-item">
          <span>近 {overview.days} 天累计 PV / UV</span>
          <strong>
            {overview.kpis.period_pv.toLocaleString('zh-CN')} / {overview.kpis.period_uv.toLocaleString('zh-CN')}
          </strong>
        </div>
      </div>

      <div className="admin-card">
        <div className="admin-card-head">
          <div>
            <h2 className="admin-card-title">近 {overview.days} 天核心趋势</h2>
            <p className="admin-card-desc">切换指标查看全站流量、获客增长与开放 API 调用走势</p>
          </div>
          <div className="admin-metric-pills">
            {METRICS.map((m) => (
              <button
                key={m.key}
                type="button"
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
            <div className="admin-section-divider">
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
            <div className="admin-section-divider">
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
            <div className="admin-section-divider">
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
  );
}
