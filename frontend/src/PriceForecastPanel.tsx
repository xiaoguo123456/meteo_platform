import { useEffect, useMemo, useState } from 'react';
import type { PointerEvent } from 'react';
import { fetchJson } from './net';

export type ForecastHourRow = {
  hour: number;
  time: string;
  p10: number;
  p50: number;
  p90: number;
  band_width: number;
  valley_prob_pct: number;
  neg_prob_pct: number;
  peak_prob_pct: number;
  net_load_gw: number;
  re_avail_gw: number;
  re_curtail_gw: number;
  price_stress: number;
  net_load_spread_gw: number;
};

export type StorageWindow = {
  start: string;
  end: string;
  hours: number;
  energy_mwh: number;
};

export type StorageCyclePlan = {
  max_cycles: number;
  charge_windows: StorageWindow[];
  discharge_windows: StorageWindow[];
  charge_mwh: number;
  discharge_mwh: number;
  avg_charge_price: number | null;
  avg_discharge_price: number | null;
  gross_spread: number;
  net_revenue_yuan: number;
  net_revenue_wan: number;
  net_per_mwh: number;
  conservative_yuan: number;
  upside_yuan: number;
  hourly_action: { hour: number; action: 'charge' | 'discharge' | 'idle'; charge_mwh: number; discharge_mwh: number }[];
};

export type ProvinceForecastItem = {
  area_code: string;
  name: string;
  region: string;
  target_date: string;
  calibration_mode: string;
  train_price_days: number;
  train_paired_days: number;
  p_floor: number;
  p_cap: number;
  curtail_gwh: number;
  re_util_pct: number;
  curtail_risk: 'high' | 'medium' | 'low';
  bottleneck_note: string;
  divergence: {
    models_used: string[];
    max_nl_spread_gw: number;
    max_re_spread_gw: number;
    divergence_index_pct: number;
    level: 'high' | 'medium' | 'low';
    peak_hour: number;
  };
  summary: {
    p50_avg: number;
    p50_min: number;
    p50_min_hour: number;
    p50_max: number;
    p50_max_hour: number;
    p50_spread: number;
    avg_band_width: number;
    max_valley_prob_pct: number;
    max_valley_hour: number;
    max_neg_prob_pct: number;
    max_peak_prob_pct: number;
    max_peak_hour: number;
    hist_7d_avg: number;
    hist_7d_std: number;
  };
  hourly: ForecastHourRow[];
  storage_plan: {
    power_mw: number;
    capacity_mwh: number;
    round_trip_eff: number;
    degradation_cost: number;
    recommended_mode: 'one_cycle' | 'two_cycle' | 'hold';
    recommendation: string;
    confidence: 'high' | 'medium' | 'low';
    one_cycle: StorageCyclePlan;
    two_cycle: StorageCyclePlan;
  };
};

export type SpotForecastResponse = {
  generated_at: string;
  target_date: string;
  model: string;
  ensemble_meta?: {
    available_models: string[];
    model_count: number;
    weights: Record<string, number>;
    weight_source: string;
    evaluated_days: number;
  } | null;
  unit: string;
  province_count: number;
  storage_config: {
    power_mw: number;
    capacity_mwh: number;
    round_trip_eff: number;
    degradation_cost: number;
  };
  national_highlights: {
    high_valley_count: number;
    high_peak_count: number;
    high_divergence_count: number;
    top_arbitrage_province: string | null;
    top_arbitrage_yuan_mwh: number | null;
  };
  provinces: ProvinceForecastItem[];
};

type ModelOpt = 'ensemble' | 'ifs' | 'aifs' | 'gfs' | 'grapes';

const MODEL_OPTS: readonly [ModelOpt, string][] = [
  ['ensemble', '四模式融合'],
  ['ifs', 'IFS'],
  ['aifs', 'AIFS'],
  ['gfs', 'GFS'],
  ['grapes', 'GRAPES'],
];

const DIV_LABELS: Record<'high' | 'medium' | 'low', string> = {
  high: '高分歧 · 警惕 DART',
  medium: '中度分歧',
  low: '四模式一致',
};

const CONF_LABELS: Record<'high' | 'medium' | 'low', string> = {
  high: '高确定性',
  medium: '稳健可执行',
  low: '保守观望',
};

const forecastCache = new Map<string, SpotForecastResponse>();

const fmtWins = (wins: StorageWindow[]) =>
  wins.length ? wins.map((w) => `${w.start}–${w.end}`).join(' / ') : '无动作';

const fmtYuan = (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(2)} 万` : `${v.toFixed(0)} 元`);

function FanPriceChart({
  item,
  cyclePlan,
}: {
  item: ProvinceForecastItem;
  cyclePlan: StorageCyclePlan;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const hours = item.hourly;
  const allVals = hours.flatMap((h) => [h.p10, h.p50, h.p90]);
  const loRaw = Math.min(0, ...allVals);
  const hiRaw = Math.max(520, ...allVals);
  const pad = Math.max((hiRaw - loRaw) * 0.08, 20);
  const lo = Math.floor((loRaw - pad) / 50) * 50;
  const hi = Math.ceil((hiRaw + pad) / 50) * 50;
  const span = Math.max(hi - lo, 1);

  const x = (h: number) => ((h + 0.5) / 24) * 100;
  const y = (v: number) => 100 - ((v - lo) / span) * 100;

  const bandPath = useMemo(() => {
    if (!hours.length) return '';
    const upper = hours.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.p90).toFixed(2)}`).join(' ');
    const lower = [...hours]
      .reverse()
      .map((r) => `L${x(r.hour).toFixed(2)},${y(r.p10).toFixed(2)}`)
      .join(' ');
    return `${upper} ${lower} Z`;
  }, [hours, lo, span]);

  const p50Path = useMemo(
    () => hours.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.p50).toFixed(2)}`).join(' '),
    [hours, lo, span],
  );
  const p90Path = useMemo(
    () => hours.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.p90).toFixed(2)}`).join(' '),
    [hours, lo, span],
  );
  const p10Path = useMemo(
    () => hours.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.p10).toFixed(2)}`).join(' '),
    [hours, lo, span],
  );

  const yTicks = useMemo(() => {
    const step = span > 700 ? 200 : span > 350 ? 100 : 50;
    const arr: number[] = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) arr.push(v);
    return arr;
  }, [lo, hi, span]);

  const actionByHour = useMemo(
    () => new Map(cyclePlan.hourly_action.map((a) => [a.hour, a])),
    [cyclePlan],
  );

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const h = Math.min(23, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * 24)));
    setHover(h);
  };

  const active = hover != null ? hours[hover] : null;
  const activeAct = hover != null ? actionByHour.get(hover) : null;

  return (
    <div className="pf-chart-box">
      <div className="pf-chart-legend">
        <span><i className="pf-lg-band" />P10–P90 保形置信带</span>
        <span><i className="pf-lg-p50" />P50 定量预测 (元/MWh)</span>
        <span><i className="pf-lg-chg" />建议充电时段</span>
        <span><i className="pf-lg-dis" />建议放电时段</span>
        {active && (
          <div className="pf-hover-readout">
            <strong>{active.time}</strong>
            <span>P50 <b>{active.p50.toFixed(1)}</b></span>
            <span>区间 [{active.p10.toFixed(0)}, {active.p90.toFixed(0)}]</span>
            <span>深谷 {active.valley_prob_pct.toFixed(0)}%</span>
            <span>冲高 {active.peak_prob_pct.toFixed(0)}%</span>
            <span>净负荷 {active.net_load_gw.toFixed(1)} GW</span>
            {activeAct && activeAct.action !== 'idle' && (
              <em className={`pf-act-pill ${activeAct.action}`}>
                {activeAct.action === 'charge' ? `充 ${activeAct.charge_mwh.toFixed(1)} MWh` : `放 ${activeAct.discharge_mwh.toFixed(1)} MWh`}
              </em>
            )}
          </div>
        )}
      </div>

      <div className="pf-chart-grid">
        <div className="pf-y-axis">
          {yTicks.map((v) => (
            <span key={v} style={{ top: `${y(v)}%` }}>
              {v}
            </span>
          ))}
        </div>
        <div
          className="pf-svg-wrap"
          onPointerMove={onMove}
          onPointerDown={onMove}
          onPointerLeave={() => setHover(null)}
        >
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label={`${item.name} 明日定量电价预测 P10/P50/P90 置信带图`}>
            {/* 充放电背景时段高亮 */}
            {hours.map((r) => {
              const act = actionByHour.get(r.hour);
              if (!act || act.action === 'idle') return null;
              return (
                <rect
                  key={`bg-${r.hour}`}
                  x={(r.hour / 24) * 100}
                  y={0}
                  width={100 / 24}
                  height={100}
                  fill={act.action === 'charge' ? 'rgba(20, 201, 201, 0.14)' : 'rgba(245, 63, 63, 0.12)'}
                />
              );
            })}
            {/* 网格线 */}
            {yTicks.map((v) => (
              <line
                key={`g-${v}`}
                x1={0}
                x2={100}
                y1={y(v)}
                y2={y(v)}
                stroke={v === 0 ? 'rgba(245,63,63,0.45)' : 'rgba(134,144,156,0.18)'}
                strokeWidth={v === 0 ? 0.45 : 0.3}
                vectorEffect="non-scaling-stroke"
              />
            ))}
            {/* 150 元深谷门槛 & 500 元高价门槛参考线 */}
            {150 >= lo && 150 <= hi && (
              <line x1={0} x2={100} y1={y(150)} y2={y(150)} stroke="#0fc6c2" strokeDasharray="2 2" strokeWidth={0.4} vectorEffect="non-scaling-stroke" />
            )}
            {500 >= lo && 500 <= hi && (
              <line x1={0} x2={100} y1={y(500)} y2={y(500)} stroke="#ff7d00" strokeDasharray="2 2" strokeWidth={0.4} vectorEffect="non-scaling-stroke" />
            )}
            {/* P10–P90 置信带与曲线 */}
            <path d={bandPath} fill="rgba(22, 93, 255, 0.14)" />
            <path d={p90Path} fill="none" stroke="rgba(22, 93, 255, 0.35)" strokeWidth={1.1} strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
            <path d={p10Path} fill="none" stroke="rgba(22, 93, 255, 0.35)" strokeWidth={1.1} strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
            <path d={p50Path} fill="none" stroke="#165dff" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
          </svg>
          {hover != null && <span className="price-guide" style={{ left: `${x(hover)}%` }} />}
        </div>
      </div>

      <div className="pf-x-axis">
        {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
          <span key={h}>{String(h).padStart(2, '0')}:00</span>
        ))}
      </div>
    </div>
  );
}

export default function PriceForecastPanel({
  defaultAreaCode = '320000000000',
  powerMw = 10,
  capacityMwh = 20,
  roundTripEff = 0.85,
  degradationCost = 50,
  onOpenBriefing,
}: {
  defaultAreaCode?: string;
  powerMw?: number;
  capacityMwh?: number;
  roundTripEff?: number;
  degradationCost?: number;
  onOpenBriefing?: () => void;
}) {
  const [model, setModel] = useState<ModelOpt>('ensemble');
  const [cycleMode, setCycleMode] = useState<'auto' | 'one_cycle' | 'two_cycle'>('auto');
  const [selectedArea, setSelectedArea] = useState<string>(defaultAreaCode);
  const cacheKey = `${model}:${powerMw}:${capacityMwh}:${roundTripEff}:${degradationCost}`;
  const [data, setData] = useState<SpotForecastResponse | null>(() => forecastCache.get(cacheKey) ?? null);
  const [loading, setLoading] = useState<boolean>(() => !forecastCache.has(cacheKey));
  const [error, setError] = useState<string>('');

  useEffect(() => {
    const cached = forecastCache.get(cacheKey);
    if (cached) {
      setData(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError('');
    const abort = new AbortController();
    const qs = new URLSearchParams({
      model,
      power_mw: String(powerMw),
      capacity_mwh: String(capacityMwh),
      round_trip_eff: String(roundTripEff),
      degradation_cost: String(degradationCost),
    });
    fetchJson<SpotForecastResponse>(`/api/price/forecast?${qs.toString()}`, {
      signal: abort.signal,
      timeout: 25000,
    })
      .then((res) => {
        forecastCache.set(cacheKey, res);
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError((e as Error).message);
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [cacheKey, model, powerMw, capacityMwh, roundTripEff, degradationCost]);

  const activeItem = useMemo(() => {
    if (!data?.provinces.length) return null;
    return data.provinces.find((p) => p.area_code === selectedArea) ?? data.provinces[0];
  }, [data, selectedArea]);

  const activeCyclePlan = useMemo(() => {
    if (!activeItem) return null;
    if (cycleMode === 'one_cycle') return activeItem.storage_plan.one_cycle;
    if (cycleMode === 'two_cycle') return activeItem.storage_plan.two_cycle;
    return activeItem.storage_plan.recommended_mode === 'two_cycle'
      ? activeItem.storage_plan.two_cycle
      : activeItem.storage_plan.one_cycle;
  }, [activeItem, cycleMode]);

  if (!data && loading) {
    return <div className="price-empty">正在融合四模式气象与 38 节点物理供需栈，计算全国 29 省明日定量电价预测（P10/P50/P90）…</div>;
  }

  return (
    <div className="pf-root" style={{ opacity: loading ? 0.72 : 1, transition: 'opacity .15s ease' }}>
      {error && <div className="price-error"><span>{error}</span></div>}

      {data && activeItem && activeCyclePlan && (
        <>
          {/* 顶部全国明日交易亮点条 */}
          <section className="price-card pf-hero-card">
            <div className="pf-head">
              <div>
                <span className="pf-kicker">PHASE G · 4-MODEL ENSEMBLE &amp; QUANTITATIVE DAY-AHEAD PRICE FORECAST</span>
                <h2>明日（{data.target_date}）29 省定量日前电价预测 &amp; 储能实战计划</h2>
              </div>
              <div className="pf-controls">
                <div className="nexus-model-tabs" role="group" aria-label="预测驱动模型">
                  {MODEL_OPTS.map(([id, label]) => (
                    <button key={id} type="button" className={model === id ? 'active' : ''} onClick={() => setModel(id)}>
                      {label}
                    </button>
                  ))}
                </div>
                {onOpenBriefing && (
                  <button type="button" className="pf-briefing-btn" onClick={onOpenBriefing}>
                    查看 08:00 盘前晨报
                  </button>
                )}
              </div>
            </div>

            {data.ensemble_meta && (
              <div className="pf-ens-bar">
                <span className="pf-ens-badge">
                  四模式动态权重（{data.ensemble_meta.weight_source === 'd1_rolling_14d' ? `近14日D+1实盘` : '物理先验融合'}）
                </span>
                <div className="pf-ens-weights">
                  {Object.entries(data.ensemble_meta.weights).map(([m, w]) => (
                    <span key={m}>
                      <b>{m.toUpperCase()}</b> {(w * 100).toFixed(0)}%
                    </span>
                  ))}
                </div>
                <span className="pf-ens-note">
                  深谷预警 {data.national_highlights.high_valley_count} 省 · 晚峰冲高 {data.national_highlights.high_peak_count} 省 · 高分歧 {data.national_highlights.high_divergence_count} 省
                </span>
              </div>
            )}

            {/* 单省定量电价与储能充放电实战面板 */}
            <div className="pf-detail-head">
              <div className="pf-detail-title">
                <h3>
                  {activeItem.name}
                  <small>{activeItem.region}</small>
                </h3>
                <span className={`pf-tag pf-tag-${activeItem.storage_plan.confidence}`}>
                  {activeItem.storage_plan.recommendation} · {CONF_LABELS[activeItem.storage_plan.confidence]}
                </span>
                <span className={`pf-tag pf-div-${activeItem.divergence.level}`}>
                  {DIV_LABELS[activeItem.divergence.level]}
                  {activeItem.divergence.max_nl_spread_gw > 0 ? ` (±${activeItem.divergence.max_nl_spread_gw.toFixed(1)} GW)` : ''}
                </span>
              </div>
              <div className="pf-cycle-switch" role="group" aria-label="储能循环模式">
                {(
                  [
                    ['auto', '智能推荐'],
                    ['one_cycle', '1充1放'],
                    ['two_cycle', '2充2放'],
                  ] as const
                ).map(([id, label]) => (
                  <button key={id} type="button" className={cycleMode === id ? 'active' : ''} onClick={() => setCycleMode(id)}>
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <dl className="price-stats pf-kpi-grid">
              <div>
                <dt>明日预测 P50 均价</dt>
                <dd>
                  {activeItem.summary.p50_avg.toFixed(1)}
                  <small>近7日均价 {activeItem.summary.hist_7d_avg.toFixed(0)} 元</small>
                </dd>
              </div>
              <div>
                <dt>预测峰谷价差 (P50)</dt>
                <dd className="spread">
                  {activeItem.summary.p50_spread.toFixed(1)}
                  <small>
                    谷 {activeItem.summary.p50_min.toFixed(0)}({String(activeItem.summary.p50_min_hour).padStart(2, '0')}时) → 峰 {activeItem.summary.p50_max.toFixed(0)}({String(activeItem.summary.p50_max_hour).padStart(2, '0')}时)
                  </small>
                </dd>
              </div>
              <div>
                <dt>深谷(&lt;150) / 冲高(≥500)概率</dt>
                <dd>
                  {activeItem.summary.max_valley_prob_pct.toFixed(0)}% / {activeItem.summary.max_peak_prob_pct.toFixed(0)}%
                  <small>
                    {activeItem.summary.max_neg_prob_pct >= 5 ? `负价概率 ${activeItem.summary.max_neg_prob_pct.toFixed(0)}%` : `P10–P90 均宽 ${activeItem.summary.avg_band_width.toFixed(0)} 元`}
                  </small>
                </dd>
              </div>
              <div>
                <dt>明日最优充 / 放时段</dt>
                <dd className="pf-win-dd">
                  <b>充 {fmtWins(activeCyclePlan.charge_windows)}</b>
                  <small>放 {fmtWins(activeCyclePlan.discharge_windows)}</small>
                </dd>
              </div>
              <div>
                <dt>预期净套利（{powerMw}MW/{capacityMwh}MWh）</dt>
                <dd className={activeCyclePlan.net_revenue_yuan >= 0 ? 'spread' : 'negative'}>
                  {fmtYuan(activeCyclePlan.net_revenue_yuan)}
                  <small>
                    {activeCyclePlan.net_per_mwh.toFixed(0)} 元/MWh · 区间 [{fmtYuan(activeCyclePlan.conservative_yuan)}, {fmtYuan(activeCyclePlan.upside_yuan)}]
                  </small>
                </dd>
              </div>
            </dl>

            <FanPriceChart item={activeItem} cyclePlan={activeCyclePlan} />

            <div className="pf-meta-foot">
              <span>
                校准模式：{activeItem.calibration_mode === 'online_ridge_supply_stack'
                  ? `在线物理供需栈岭回归（已配对 ${activeItem.train_paired_days} 天 D+1 样本）`
                  : `历史分时基底（${activeItem.train_price_days} 天实盘）+ 38 节点物理供需形变`}
              </span>
              <span>
                明日 38 节点 LP 弃电：{activeItem.curtail_gwh.toFixed(1)} GWh（利用率 {activeItem.re_util_pct.toFixed(1)}%）
                {activeItem.bottleneck_note ? ` · ${activeItem.bottleneck_note}` : ''}
              </span>
            </div>
          </section>

          {/* 全国 29 省明日套利与电价机会排行表 */}
          <section className="price-card">
            <div className="price-section-head">
              <div>
                <h2>全国 29 省明日电价预测与储能实战计划总览（{data.target_date}）</h2>
                <span>点击任意省份即时切换上方 P10/P50/P90 置信带与充放电窗口 · 按 {powerMw}MW/{capacityMwh}MWh 预期净收益降序</span>
              </div>
            </div>
            <div className="price-table-wrap">
              <table className="price-table pf-rank-table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>现货省份</th>
                    <th>P50 谷→峰 (元)</th>
                    <th>深谷 / 冲高概率</th>
                    <th>推荐策略</th>
                    <th>建议充电时段</th>
                    <th>建议放电时段</th>
                    <th>预期净收益</th>
                    <th>四模式分歧</th>
                  </tr>
                </thead>
                <tbody>
                  {data.provinces.map((p, idx) => {
                    const use2 = p.storage_plan.recommended_mode === 'two_cycle';
                    const best = use2 ? p.storage_plan.two_cycle : p.storage_plan.one_cycle;
                    const active = p.area_code === activeItem.area_code;
                    return (
                      <tr
                        key={p.area_code}
                        className={`has-curve${active ? ' active' : ''}`}
                        onClick={() => setSelectedArea(p.area_code)}
                      >
                        <td>{idx + 1}</td>
                        <td>
                          <strong>{p.name}</strong>
                          <small style={{ display: 'block', color: '#86909c', fontSize: 11 }}>{p.region}</small>
                        </td>
                        <td>
                          <b>{p.summary.p50_min.toFixed(0)}</b> → <b>{p.summary.p50_max.toFixed(0)}</b>
                          <small style={{ display: 'block', color: '#4e5969', fontSize: 11 }}>价差 {p.summary.p50_spread.toFixed(0)}</small>
                        </td>
                        <td>
                          <span className={p.summary.max_valley_prob_pct >= 50 ? 'pf-hi-val' : ''}>
                            {p.summary.max_valley_prob_pct.toFixed(0)}%
                          </span>
                          {' / '}
                          <span className={p.summary.max_peak_prob_pct >= 50 ? 'pf-hi-pk' : ''}>
                            {p.summary.max_peak_prob_pct.toFixed(0)}%
                          </span>
                        </td>
                        <td>
                          <span className={`pf-tag pf-tag-${p.storage_plan.confidence}`}>{p.storage_plan.recommendation}</span>
                        </td>
                        <td className="mono">{fmtWins(best.charge_windows)}</td>
                        <td className="mono">{fmtWins(best.discharge_windows)}</td>
                        <td>
                          <b className={best.net_per_mwh >= 80 ? 'pf-hi-val' : ''}>{best.net_per_mwh.toFixed(0)} 元/MWh</b>
                          <small style={{ display: 'block', color: '#86909c', fontSize: 11 }}>{fmtYuan(best.net_revenue_yuan)}/日</small>
                        </td>
                        <td>
                          <span className={`pf-tag pf-div-${p.divergence.level}`}>
                            {p.divergence.level === 'high' ? '高分歧' : p.divergence.level === 'medium' ? '中' : '一致'}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
