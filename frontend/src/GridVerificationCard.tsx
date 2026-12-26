import { useEffect, useState } from 'react';
import { fetchJson } from './net';

type VerSummary = {
  window_days: number;
  focus_model: string;
  evaluated_dates: number;
  prospective_dates: number;
  evaluated_samples: number;
  province_count: number;
  r_net_load_median: number | null;
  valley_auc_median: number | null;
  peak_auc_median: number | null;
  arb_capture_median: number | null;
  peak_hour_mae: number | null;
  beats_re_pct: number | null;
  price_mae_median?: number | null;
  p10_p90_cov_median?: number | null;
  pred_arb_capture_median?: number | null;
  drift_count: number;
};

type ModelRankRow = {
  model: string;
  dates: number;
  samples: number;
  prospective_samples: number;
  r_net_load_median: number | null;
  valley_auc_median: number | null;
  peak_auc_median: number | null;
  arb_capture_median: number | null;
  peak_hour_mae: number | null;
  beats_re_pct: number | null;
  price_mae_median?: number | null;
  p10_p90_cov_median?: number | null;
  pred_arb_capture_median?: number | null;
};

type DailyTrendRow = {
  date: string;
  provinces: number;
  prospective: boolean;
  lead_hours: number;
  r_net_load_median: number | null;
  valley_auc_median: number | null;
  peak_auc_median: number | null;
  arb_capture_median: number | null;
  beats_re_pct: number | null;
  price_mae_median?: number | null;
  p10_p90_cov_median?: number | null;
};

type ProvScoreRow = {
  area_code: string;
  name: string;
  region: string;
  days: number;
  r_net_load: number | null;
  r_re: number | null;
  valley_auc: number | null;
  peak_auc: number | null;
  arb_capture_pct: number | null;
  peak_hour_mae: number | null;
  oracle_spread: number | null;
  beats_re_pct: number | null;
  price_mae?: number | null;
  p10_p90_cov_pct?: number | null;
  pred_arb_capture_pct?: number | null;
  status: 'healthy' | 'watch' | 'drift';
};

type DriftAlert = {
  area_code: string;
  name: string;
  region: string;
  r_net_load: number | null;
  arb_capture_pct: number | null;
  reason: string;
};

type UpcomingSnap = {
  target_date: string;
  model: string;
  area_count: number;
  lead_hours: number;
  issued_at: string;
};

export type GridVerificationPayload = {
  generated_at: string;
  summary: VerSummary;
  ensemble_weights?: {
    weights: Record<string, number>;
    source: string;
    evaluated_days: number;
  };
  model_leaderboard: ModelRankRow[];
  daily_trend: DailyTrendRow[];
  provinces: ProvScoreRow[];
  drift_alerts: DriftAlert[];
  archived_upcoming: UpcomingSnap[];
};

const MODEL_NAMES: Record<string, string> = {
  ensemble: '四模式最优融合',
  ifs: 'ECMWF IFS',
  gfs: 'NOAA GFS',
  aifs: 'ECMWF AIFS',
  grapes: 'CMA GRAPES',
};

const STATUS_LABEL: Record<ProvScoreRow['status'], string> = {
  healthy: '稳健',
  watch: '观察',
  drift: '漂移预警',
};

const verClientCache = new Map<string, GridVerificationPayload>();

const fmtNum = (v: number | null | undefined, digits = 3, signed = false) => {
  if (v == null || Number.isNaN(v)) return '—';
  const s = v.toFixed(digits);
  return signed && v > 0 ? `+${s}` : s;
};

const fmtPct = (v: number | null | undefined, digits = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v.toFixed(digits)}%`;

export default function GridVerificationCard({
  onSelectProvince,
}: {
  onSelectProvince?: (provinceName: string) => void;
}) {
  const [days, setDays] = useState<number>(30);
  const [model, setModel] = useState<string>('all');
  const [expanded, setExpanded] = useState<boolean>(false);
  const [tick, setTick] = useState<number>(0);
  const cacheKey = `${days}:${model}`;
  const [data, setData] = useState<GridVerificationPayload | null>(() => verClientCache.get(cacheKey) ?? null);
  const [loading, setLoading] = useState<boolean>(() => !verClientCache.has(cacheKey));

  useEffect(() => {
    const cached = verClientCache.get(cacheKey);
    if (cached && tick === 0) {
      setData(cached);
      setLoading(false);
      return;
    }
    const abort = new AbortController();
    setLoading(true);
    fetchJson<GridVerificationPayload>(`/api/grid/verification?days=${days}&model=${model}`, {
      signal: abort.signal,
      timeout: 20000,
    })
      .then((res) => {
        verClientCache.set(cacheKey, res);
        setData(res);
      })
      .catch(() => {
        /* 静默保留上次缓存 */
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [days, model, cacheKey, tick]);

  if (!data && loading) {
    return (
      <section className="outlook-card gd-ver-card">
        <div className="gd-section-head">
          <div>
            <span className="outlook-card-kicker">D+1 PROSPECTIVE REPLAY · 实盘自动复盘与四模式打榜</span>
            <h3>正在读取 D+1 实盘精度复盘账本…</h3>
          </div>
        </div>
      </section>
    );
  }
  if (!data) return null;

  const { summary, model_leaderboard, daily_trend, provinces, drift_alerts, archived_upcoming } = data;
  const visibleProvs = expanded ? provinces : provinces.slice(0, 10);

  // 按目标日期汇总已锁定的待结算未来快照
  const upcomingByDate = new Map<string, { date: string; models: string[]; lead: number }>();
  for (const u of archived_upcoming) {
    const prev = upcomingByDate.get(u.target_date);
    if (prev) {
      if (!prev.models.includes(u.model)) prev.models.push(u.model);
      prev.lead = Math.max(prev.lead, u.lead_hours);
    } else {
      upcomingByDate.set(u.target_date, { date: u.target_date, models: [u.model], lead: u.lead_hours });
    }
  }
  const upcomingList = Array.from(upcomingByDate.values());

  return (
    <section className="outlook-card gd-ver-card" style={{ opacity: loading ? 0.72 : 1, transition: 'opacity .15s ease' }}>
      <div className="gd-section-head">
        <div>
          <span className="outlook-card-kicker">
            D+1 PROSPECTIVE REPLAY &amp; 4-MODEL LEADERBOARD · 事前锁仓防泄露 · 实盘日前现货自动结算
          </span>
          <h3>D+1 实时预报自动复盘 &amp; 四大气象模式实盘打榜</h3>
        </div>
        <div className="gd-control-actions">
          <div className="gd-seg-group" role="group" aria-label="复盘窗口">
            {[7, 30, 90].map((d) => (
              <button key={d} type="button" className={days === d ? 'active' : ''} onClick={() => setDays(d)}>
                {d}天
              </button>
            ))}
          </div>
          <div className="gd-seg-group" role="group" aria-label="复盘模型筛选">
            {(['all', 'ensemble', 'ifs', 'gfs', 'aifs', 'grapes'] as const).map((m) => (
              <button key={m} type="button" className={model === m ? 'active' : ''} onClick={() => setModel(m)}>
                {m === 'all' ? '主推' : m === 'ensemble' ? '融合' : m.toUpperCase()}
              </button>
            ))}
          </div>
          <button type="button" className="gd-refresh-btn" onClick={() => setTick((t) => t + 1)}>
            刷新复盘
          </button>
        </div>
      </div>

      {/* 5 项实盘复盘核心指标 */}
      <div className="gd-ver-kpi-row">
        <div className="gd-ver-kpi">
          <span>已结算实盘样本</span>
          <strong>
            {summary.evaluated_dates} 天 · {summary.evaluated_samples} <small>省日</small>
          </strong>
          <em>其中真 D+1 事前前瞻 {summary.prospective_dates} 天</em>
        </div>
        <div className="gd-ver-kpi">
          <span>净负荷相关性 r 中位数</span>
          <strong>{fmtNum(summary.r_net_load_median, 3, true)}</strong>
          <em>净负荷胜出纯风光 {fmtPct(summary.beats_re_pct)}</em>
        </div>
        <div className="gd-ver-kpi">
          <span>深谷 / 晚峰 ROC-AUC</span>
          <strong>
            {fmtNum(summary.valley_auc_median, 3)} / {fmtNum(summary.peak_auc_median, 3)}
          </strong>
          <em>低价预警 (&lt;150元) / 晚峰高价识别</em>
        </div>
        <div className="gd-ver-kpi accent">
          <span>储能套利实盘捕获率</span>
          <strong>{fmtPct(summary.arb_capture_median)}</strong>
          <em>
            {summary.price_mae_median != null
              ? `定量电价 MAE ${summary.price_mae_median.toFixed(1)} 元 · 覆盖 ${fmtPct(summary.p10_p90_cov_median, 0)}`
              : '按预测净负荷 2h 充放 / 完美先知最大价差'}
          </em>
        </div>
        <div className="gd-ver-kpi">
          <span>晚峰相位误差 / 漂移监控</span>
          <strong>{summary.peak_hour_mae != null ? `±${summary.peak_hour_mae.toFixed(2)} h` : '—'}</strong>
          <em className={summary.drift_count > 0 ? 'c-danger' : ''}>
            {summary.drift_count > 0 ? `${summary.drift_count} 省触发漂移预警` : '全网模型稳健无漂移'}
          </em>
        </div>
      </div>

      {/* 多模式实时实盘打榜（含四模式动态最优融合） */}
      <div className="gd-ver-models">
        {model_leaderboard.map((row, idx) => {
          const hasData = row.samples > 0;
          const isLeader = idx === 0 && hasData;
          return (
            <button
              key={row.model}
              type="button"
              className={`gd-ver-model-card ${isLeader ? 'leader' : ''} ${model === row.model ? 'active' : ''}`}
              onClick={() => setModel((prev) => (prev === row.model ? 'all' : row.model))}
            >
              <div className="gd-ver-model-top">
                <span className="gd-ver-rank">{hasData ? `#${idx + 1}` : '待结算'}</span>
                <strong>{MODEL_NAMES[row.model] ?? row.model.toUpperCase()}</strong>
                <small>{row.samples} 省日</small>
              </div>
              <div className="gd-ver-model-stats">
                <span>
                  套利捕获 <b>{fmtPct(row.arb_capture_median)}</b>
                </span>
                <span>
                  r <b>{fmtNum(row.r_net_load_median, 3, true)}</b>
                </span>
                <span>
                  {row.price_mae_median != null ? (
                    <>电价 MAE <b>{row.price_mae_median.toFixed(1)}元</b></>
                  ) : (
                    <>深谷 AUC <b>{fmtNum(row.valley_auc_median, 3)}</b></>
                  )}
                </span>
                <span>
                  晚峰误差 <b>{row.peak_hour_mae != null ? `±${row.peak_hour_mae.toFixed(1)}h` : '—'}</b>
                </span>
              </div>
            </button>
          );
        })}
      </div>

      {/* 因果动态四模式融合权重展示 */}
      {data.ensemble_weights && (
        <div className="gd-ver-upcoming" style={{ marginTop: 8 }}>
          <span className="gd-ver-upcoming-label">
            当前四模式融合权重（{data.ensemble_weights.source === 'd1_rolling_14d' ? `近14日实盘自适应` : '物理先验融合'}）：
          </span>
          {Object.entries(data.ensemble_weights.weights).map(([m, w]) => (
            <span key={m} className="gd-ver-up-pill">
              <b>{m.toUpperCase()}</b> {(w * 100).toFixed(0)}%
            </span>
          ))}
        </div>
      )}

      {/* 已锁定的未来 D+1 归档快照状态条 */}
      {upcomingList.length > 0 && (
        <div className="gd-ver-upcoming">
          <span className="gd-ver-upcoming-label">已锁仓待次日实盘结算：</span>
          {upcomingList.map((u) => (
            <span key={u.date} className="gd-ver-up-pill">
              <b>{u.date}</b> · {u.models.map((m) => (m === 'ensemble' ? '融合' : m.toUpperCase())).join('/')}
              {u.lead > 0 ? ` (提前 ${u.lead}h 前瞻)` : ' (同日快照)'}
            </span>
          ))}
        </div>
      )}

      {/* 漂移预警提示 */}
      {drift_alerts.length > 0 && (
        <div className="gd-ver-drift-banner" role="alert">
          <strong>漂移监控提示：</strong>
          {drift_alerts.slice(0, 3).map((a) => a.reason).join('；')}
        </div>
      )}

      {/* 逐日复盘精简轨迹 */}
      {daily_trend.length > 0 && (
        <div className="gd-ver-trend">
          <span className="gd-ver-sub-title">最近实盘逐日复盘轨迹（{daily_trend.length} 日）：</span>
          <div className="gd-ver-trend-pills">
            {daily_trend.slice(-10).map((d) => (
              <span key={d.date} className={`gd-ver-day-chip ${d.prospective ? 'prospective' : ''}`}>
                <b>{d.date.slice(5)}</b>
                <small>{d.prospective ? 'D+1' : '同日'}</small>
                <em>r {fmtNum(d.r_net_load_median, 2, true)}</em>
                <em>套利 {fmtPct(d.arb_capture_median, 0)}</em>
              </span>
            ))}
          </div>
        </div>
      )}

      {/* 29 省滚动稳定性评分卡 */}
      {provinces.length > 0 ? (
        <div className="gd-ver-table-block">
          <div className="gd-ver-table-head">
            <span className="gd-ver-sub-title">29 省实盘复盘评分卡（按储能套利捕获率排序，共 {provinces.length} 省）</span>
            {provinces.length > 10 && (
              <button type="button" className="gd-link-btn" onClick={() => setExpanded((v) => !v)}>
                {expanded ? '收起' : `展开全部 ${provinces.length} 省`}
              </button>
            )}
          </div>
          <div className="gd-table-wrap gd-ver-table-wrap">
            <table className="gd-table">
              <thead>
                <tr>
                  <th>现货省份</th>
                  <th>样本</th>
                  <th>净负荷 r (vs 纯风光)</th>
                  <th>深谷 / 晚峰 AUC</th>
                  <th>电价 MAE / 覆盖率</th>
                  <th>储能套利捕获率</th>
                  <th>晚峰相位误差</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {visibleProvs.map((p) => {
                  const capVal = p.arb_capture_pct ?? 0;
                  const barTone = capVal >= 70 ? 'risk-low' : capVal >= 50 ? 'risk-medium' : 'risk-high';
                  return (
                    <tr key={p.area_code} onClick={() => onSelectProvince?.(p.name)}>
                      <td>
                        <strong>{p.name}</strong>
                        <small>{p.region}</small>
                      </td>
                      <td className="mono">{p.days}d</td>
                      <td className="mono">
                        <b>{fmtNum(p.r_net_load, 3, true)}</b>
                        <small> ({fmtNum(p.r_re, 2, true)})</small>
                      </td>
                      <td className="mono">
                        {fmtNum(p.valley_auc, 3)} / {fmtNum(p.peak_auc, 3)}
                      </td>
                      <td className="mono">
                        {p.price_mae != null ? (
                          <>
                            <b>{p.price_mae.toFixed(1)}元</b>
                            <small> ({fmtPct(p.p10_p90_cov_pct, 0)})</small>
                          </>
                        ) : (
                          '—'
                        )}
                      </td>
                      <td>
                        <div className="gd-bar-cell">
                          <span className="gd-bar-track">
                            <i className={barTone} style={{ width: `${Math.max(4, Math.min(100, capVal))}%` }} />
                          </span>
                          <b className="mono">{fmtPct(p.arb_capture_pct)}</b>
                        </div>
                      </td>
                      <td className="mono">{p.peak_hour_mae != null ? `±${p.peak_hour_mae.toFixed(1)} h` : '—'}</td>
                      <td>
                        <span className={`gd-ver-status st-${p.status}`}>{STATUS_LABEL[p.status]}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <div className="gd-ver-empty">
          后台已自动开启四模式（IFS / GFS / AIFS / GRAPES）与最优融合（Ensemble）D+1 事前快照锁仓，待对应交易日日前现货电价出清入库后将自动逐日结算打榜。
        </div>
      )}
    </section>
  );
}
