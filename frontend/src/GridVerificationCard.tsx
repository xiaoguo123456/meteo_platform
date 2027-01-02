import { useState } from 'react';
import { usePanoramaData } from './usePanoramaData';
import './grid-dispatch.css';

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
  healthy: '未触发',
  watch: '观察',
  drift: '漂移预警',
};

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
  onSelectProvince?: (provinceName: string, areaCode?: string) => void;
}) {
  const [days, setDays] = useState<number>(30);
  const [model, setModel] = useState<string>('all');
  const [expanded, setExpanded] = useState<boolean>(false);
  const { data, error, retry } = usePanoramaData<GridVerificationPayload>(
    `/api/grid/verification?days=${days}&model=${model}&engine_version=current`,
  );
  if (!data) return <section className="gd-ver-card">
    {error ? <div className="gd-error-card">复盘加载失败<button onClick={retry}>重试</button></div> : <div className="gd-ver-empty">正在读取日前复盘…</div>}
  </section>;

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
    <section className="gd-ver-card">
      <div className="gd-section-head">
        <h3 title="采用交易日前一天 08:00 前的最后一版预测进行结算复盘">日前电价复盘与模型对比</h3>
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
        </div>
      </div>

      {/* 5 项实盘复盘核心指标 */}
      <div className="gd-ver-kpi-row">
        <div className="gd-ver-kpi">
          <span>完整结算样本</span>
          <strong>
            {summary.evaluated_dates} 天 · {summary.evaluated_samples} <small>区日</small>
          </strong>
          <em>{summary.province_count} 个交易区</em>
        </div>
        <div className="gd-ver-kpi" title="出清压力指数与真实日前出清电价的相关系数，以及胜过单看风光出力比例">
          <span>压力 × 电价相关性</span>
          <strong>{fmtNum(summary.r_net_load_median, 3, true)}</strong>
          <em>胜单风光 {fmtPct(summary.beats_re_pct)}</em>
        </div>
        <div className="gd-ver-kpi" title="低价（< 150 元/MWh）与高价（全日最高两成时段）识别 ROC-AUC">
          <span>低价 / 高价 AUC</span>
          <strong>
            {fmtNum(summary.valley_auc_median, 3)} / {fmtNum(summary.peak_auc_median, 3)}
          </strong>
        </div>
        <div className="gd-ver-kpi accent" title="按压力指数选取最高、最低各两小时的套利价差捕获率">
          <span>峰谷价差捕获率</span>
          <strong>{fmtPct(summary.arb_capture_median)}</strong>
          {summary.price_mae_median != null && (
            <em>
              MAE {summary.price_mae_median.toFixed(1)} 元 · 覆盖 {fmtPct(summary.p10_p90_cov_median, 0)}
            </em>
          )}
        </div>
        <div className="gd-ver-kpi">
          <span>晚峰误差 / 漂移</span>
          <strong>{summary.peak_hour_mae != null ? `${summary.peak_hour_mae.toFixed(2)} h` : '—'}</strong>
          <em className={summary.drift_count > 0 ? 'c-danger' : ''}>
            {summary.drift_count > 0 ? `${summary.drift_count} 区漂移预警` : summary.evaluated_samples ? '运行正常' : '暂无样本'}
          </em>
        </div>
      </div>

      {/* 按所选时间窗展示各模型的可用样本 */}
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
                <small>{row.samples} 交易区日</small>
              </div>
              <div className="gd-ver-model-stats">
                <span>
                  价差捕获 <b>{fmtPct(row.arb_capture_median)}</b>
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
                  晚峰误差 <b>{row.peak_hour_mae != null ? `${row.peak_hour_mae.toFixed(1)}h` : '—'}</b>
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
            融合权重（{data.ensemble_weights.source === 'd1_rolling_14d' ? `近 14 日复盘` : '先验'}）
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
          <span className="gd-ver-upcoming-label">待结算</span>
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
          <span className="gd-ver-sub-title">逐日复盘（{daily_trend.length} 日）</span>
          <div className="gd-ver-trend-pills">
            {daily_trend.slice(-10).map((d) => (
              <span key={d.date} className={`gd-ver-day-chip ${d.prospective ? 'prospective' : ''}`}>
                <b>{d.date.slice(5)}</b>
                <small>{d.prospective ? 'D+1' : '同日'}</small>
                <em>r {fmtNum(d.r_net_load_median, 2, true)}</em>
                <em>价差捕获 {fmtPct(d.arb_capture_median, 0)}</em>
              </span>
            ))}
          </div>
        </div>
      )}

      {/* 29 省滚动稳定性评分卡 */}
      {provinces.length > 0 ? (
        <div className="gd-ver-table-block">
          <div className="gd-ver-table-head">
            <span className="gd-ver-sub-title">分区复盘 · {provinces.length} 个交易区</span>
          </div>
          <div className="gd-table-wrap gd-ver-table-wrap">
            <table className="gd-table">
              <thead>
                <tr>
                  <th>现货省份</th>
                  <th>样本</th>
                  <th>净负荷 r (vs 纯风光)</th>
                  <th>低价 / 高价 AUC</th>
                  <th>电价 MAE / 覆盖率</th>
                  <th>高低时段价差捕获率</th>
                  <th>晚峰时刻误差</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                {visibleProvs.map((p) => {
                  const capVal = p.arb_capture_pct ?? 0;
                  const barTone = capVal >= 70 ? 'risk-low' : capVal >= 50 ? 'risk-medium' : 'risk-high';
                  return (
                    <tr key={p.area_code} onClick={() => onSelectProvince?.(p.name, p.area_code)}>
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
                      <td className="mono">{p.peak_hour_mae != null ? `${p.peak_hour_mae.toFixed(1)} h` : '—'}</td>
                      <td>
                        <span className={`gd-ver-status st-${p.status}`}>{STATUS_LABEL[p.status]}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {provinces.length > 10 && (
            <div className="gd-basin-more">
              <button
                type="button"
                className="gd-basin-more-btn"
                aria-expanded={expanded}
                onClick={() => setExpanded((v) => !v)}
              >
                <span>{expanded ? '收起至前 10 省' : `展开全部 ${provinces.length} 个交易区`}</span>
                <svg viewBox="0 0 16 16" aria-hidden="true">
                  <path d="M4 6l4 4 4-4" />
                </svg>
              </button>
            </div>
          )}
        </div>
      ) : (
        <div className="gd-ver-empty">
          所选模型和日期范围内，尚无完整的日前预测与出清价配对样本。
        </div>
      )}
    </section>
  );
}
