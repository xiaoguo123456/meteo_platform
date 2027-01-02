import { useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import CustomSelect from './CustomSelect';
import ForecastAnalysisCard from './ForecastAnalysisCard';
import { RiskRadarCard } from './PriceNexusSection';
import { fetchJson } from './net';
import ChartFrame from './components/ChartFrame';

import { hasPriceHistory, planForMode, rankPlans, validateForecast, type CycleMode, type ForecastFocus, type ProvinceForecastItem, type SpotForecastResponse,
  type StorageCyclePlan, type StorageWindow } from './priceForecastData';

type ModelOpt = ForecastFocus['model'];

const MODEL_OPTS: readonly [ModelOpt, string][] = [
  ['ensemble', '多模式融合'],
  ['ifs', 'IFS'],
  ['aifs', 'AIFS'],
  ['gfs', 'GFS'],
  ['grapes', 'GRAPES'],
];

const DIV_LABELS: Record<'high' | 'medium' | 'low', string> = {
  high: '高分歧',
  medium: '中度分歧',
  low: '低分歧',
};

function planTag(plan: StorageCyclePlan | null, detail = false) {
  if (!plan) return <span className="pf-tag pf-tag-low">观望</span>;
  const value = plan.conservative_yuan;
  const status = value > 0 ? '压力后为正' : value < 0 ? '压力后为负' : '压力后持平';
  return <span className={'pf-tag pf-tag-' + (value > 0 ? 'medium' : 'low')}>
    最多 {plan.max_cycles} 次循环{detail && ' · ' + status}
  </span>;
}

function tomorrowCst() {
  return new Date(Date.now() + 32 * 3600000).toISOString().slice(0, 10);
}

const fmtWins = (wins: StorageWindow[]) =>
  wins.length ? wins.map((w) => `${w.start}–${w.end}`).join(' / ') : '无动作';

const fmtYuan = (v: number) => (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(2)} 万` : `${v.toFixed(0)} 元`);

const ANALOG_COLORS = ['#722ed1', '#0ea5e9', '#d97706'] as const;

function FanPriceChart({
  item,
  cyclePlan,
  showAnalogs,
  onToggleAnalogs,
  activeAnalogDate,
  onSelectAnalogDate,
  onInspectDate,
}: {
  item: ProvinceForecastItem;
  cyclePlan: StorageCyclePlan | null;
  showAnalogs: boolean;
  onToggleAnalogs: () => void;
  activeAnalogDate: string | null;
  onSelectAnalogDate: (d: string | null) => void;
  onInspectDate?: (areaCode: string, date: string) => void;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const hours = item.hourly;
  const analogs = item.analog_days ?? [];
  const visibleAnalogs = showAnalogs ? analogs : [];
  const allVals = [
    ...hours.flatMap((h) => [h.p10, h.p50, h.p90]),
    ...visibleAnalogs.flatMap((a) => a.da_hourly),
  ];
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
  const analogPaths = useMemo(
    () =>
      visibleAnalogs.map((a, idx) => ({
        date: a.date,
        color: ANALOG_COLORS[idx % ANALOG_COLORS.length],
        path: a.da_hourly.map((v, h) => `${h === 0 ? 'M' : 'L'}${x(h).toFixed(2)},${y(v).toFixed(2)}`).join(' '),
      })),
    [visibleAnalogs, lo, span],
  );

  const yTicks = useMemo(() => {
    const step = span > 700 ? 200 : span > 350 ? 100 : 50;
    const arr: number[] = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) arr.push(v);
    return arr;
  }, [lo, hi, span]);

  const actionByHour = useMemo(
    () => new Map((cyclePlan?.hourly_action ?? []).map((a) => [a.hour, a])),
    [cyclePlan],
  );

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const h = Math.min(23, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * 24)));
    setHover(h);
  };

  const active = hover != null ? hours[hover] : null;
  const activeAct = hover != null ? actionByHour.get(hover) : null;
  const highlightedAnalog = activeAnalogDate ? visibleAnalogs.find((a) => a.date === activeAnalogDate) : visibleAnalogs[0];

  return (
    <div className="pf-chart-box">
      <div className="pf-chart-legend">
        <span><i className="pf-lg-band" />P10–P90 区间</span>
        <span><i className="pf-lg-p50" />P50 预测</span>
        <span><i className="pf-lg-chg" />充电</span>
        <span><i className="pf-lg-dis" />放电</span>
        {analogs.length > 0 && (
          <button
            type="button"
            className={`pf-analog-toggle${showAnalogs ? ' active' : ''}`}
            aria-pressed={showAnalogs}
            onClick={onToggleAnalogs}
          >
            历史相似日 ({analogs.length})
          </button>
        )}
        {active && (
          <div className="pf-hover-readout">
            <strong>{active.time}</strong>
            <span>P50 <b>{active.p50.toFixed(1)}</b></span>
            <span>[{active.p10.toFixed(0)}, {active.p90.toFixed(0)}]</span>
            <span>深谷 {active.valley_prob_pct.toFixed(0)}%</span>
            <span>冲高 {active.peak_prob_pct.toFixed(0)}%</span>
            {highlightedAnalog && hover != null && highlightedAnalog.da_hourly[hover] != null && (
              <span>相似日({highlightedAnalog.date.slice(5)}) <b>{highlightedAnalog.da_hourly[hover].toFixed(0)}</b></span>
            )}
            {activeAct && activeAct.action !== 'idle' && (
              <em className={`pf-act-pill ${activeAct.action}`}>
                {activeAct.action === 'mixed' ? `充 ${activeAct.charge_mwh.toFixed(1)} / 放 ${activeAct.discharge_mwh.toFixed(1)} MWh` : activeAct.action === 'charge' ? `充 ${activeAct.charge_mwh.toFixed(1)} MWh` : `放 ${activeAct.discharge_mwh.toFixed(1)} MWh`}
              </em>
            )}
          </div>
        )}
      </div>

      <ChartFrame
        height={240}
        bordered
        ariaLabel={`${item.name} 日前电价预测 P10/P50/P90 区间`}
        leftAxis={
          <>
            {yTicks.map((v) => (
              <span key={v} style={{ top: `${y(v)}%` }}>
                {v}
              </span>
            ))}
          </>
        }
        leftAxisWidth={42}
        leftAxisPositioned
        axisGap={0}
        xLabels={[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => `${String(h).padStart(2, '0')}:00`)}
        onPointerMove={onMove}
        onPointerDown={onMove}
        onPointerLeave={() => setHover(null)}
        overlay={hover != null ? <span className="price-guide" style={{ left: `${x(hover)}%` }} /> : null}
      >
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
              fill={act.action === 'mixed' ? 'rgba(99, 102, 241, 0.14)' : act.action === 'charge' ? 'rgba(20, 201, 201, 0.14)' : 'rgba(245, 63, 63, 0.12)'}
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
        {/* P10–P90 预测区间与曲线 */}
        <path d={bandPath} fill="rgba(22, 93, 255, 0.14)" />
        {/* 历史相似日实盘日前曲线 */}
        {analogPaths.map((ap) => {
          const isSelected = activeAnalogDate === ap.date;
          const dimmed = activeAnalogDate != null && !isSelected;
          return (
            <path
              key={`an-${ap.date}`}
              d={ap.path}
              fill="none"
              stroke={ap.color}
              strokeWidth={isSelected ? 2.0 : 1.25}
              strokeOpacity={dimmed ? 0.2 : isSelected ? 0.95 : 0.6}
              strokeDasharray={isSelected ? undefined : '3 2.5'}
              vectorEffect="non-scaling-stroke"
            />
          );
        })}
        <path d={p90Path} fill="none" stroke="rgba(22, 93, 255, 0.35)" strokeWidth={1.1} strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
        <path d={p10Path} fill="none" stroke="rgba(22, 93, 255, 0.35)" strokeWidth={1.1} strokeDasharray="2 2" vectorEffect="non-scaling-stroke" />
        <path d={p50Path} fill="none" stroke="#165dff" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
      </ChartFrame>

      {showAnalogs && analogs.length > 0 && (
        <div className="pf-analog-strip" onMouseLeave={() => onSelectAnalogDate(null)}>
          {analogs.map((a, idx) => {
            const color = ANALOG_COLORS[idx % ANALOG_COLORS.length];
            const selected = activeAnalogDate === a.date;
            return (
              <div
                key={a.date}
                className={`pf-analog-card${selected ? ' active' : ''}`}
                onMouseEnter={() => onSelectAnalogDate(a.date)}
                onClick={() => onSelectAnalogDate(selected ? null : a.date)}
              >
                <div className="pf-analog-head">
                  <span className="pf-analog-date">
                    <i style={{ background: color }} />
                    <b>{a.date}</b>
                    <small>{a.weekday}</small>
                  </span>
                  <span className="pf-analog-sim">{a.similarity_pct.toFixed(0)}%</span>
                </div>
                <div className="pf-analog-nums">
                  <span>日前 {a.da_min.toFixed(0)}–{a.da_max.toFixed(0)} 元</span>
                  {a.dart_avg != null && (
                    <em className={a.dart_avg >= 0 ? 'dart-pos' : 'dart-neg'}>
                      DART {a.dart_avg > 0 ? '+' : ''}{a.dart_avg.toFixed(0)}
                    </em>
                  )}
                </div>
                <div className="pf-analog-foot">
                  <span className="pf-analog-tags">{a.tags.join(' · ')}</span>
                  {onInspectDate && (
                    <button
                      type="button"
                      className="pf-analog-jump"
                      onClick={(e) => {
                        e.stopPropagation();
                        onInspectDate(item.area_code, a.date);
                      }}
                    >
                      查看当日
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function PriceForecastPanel({
  focus,
  defaultAreaCode = '320000000000',
  powerMw = 10,
  capacityMwh = 20,
  roundTripEff = 0.85,
  degradationCost = 50,
  onOpenBriefing,
  onInspectDate,
}: {
  focus?: ForecastFocus;
  defaultAreaCode?: string;
  powerMw?: number;
  capacityMwh?: number;
  roundTripEff?: number;
  degradationCost?: number;
  onOpenBriefing?: () => void;
  onInspectDate?: (areaCode: string, date: string) => void;
}) {
  const [model, setModel] = useState<ModelOpt>(focus?.model || 'ensemble');
  const [cycleMode, setCycleMode] = useState<CycleMode>(focus?.stress ? 'stress' : 'auto');
  const [selectedArea, setSelectedArea] = useState<string>(focus?.area || defaultAreaCode);
  const [showAnalogs, setShowAnalogs] = useState(true);
  const [activeAnalogDate, setActiveAnalogDate] = useState<string | null>(null);
  const [lowerTab, setLowerTab] = useState<'rank' | 'radar'>('rank');
  const [rankFilter, setRankFilter] = useState<'all' | 'positive' | 'divergence'>('all');
  const [rankQuery, setRankQuery] = useState('');
  const heroCardRef = useRef<HTMLElement>(null);
  const [tomorrow, setTomorrow] = useState(tomorrowCst);
  const [fixedDay, setFixedDay] = useState(focus?.date);
  const day = fixedDay && fixedDay > tomorrow ? fixedDay : tomorrow;
  const [revision, setRevision] = useState(0);
  const requestKey = [day, model, powerMw, capacityMwh, roundTripEff, degradationCost, revision].join('/');
  const [result, setResult] = useState<{ key: string; data?: SpotForecastResponse; error?: string }>();
  const data = result?.key === requestKey ? result.data : null;
  const error = result?.key === requestKey ? result.error : null;
  useEffect(() => {
    const timer = window.setInterval(() => setTomorrow(tomorrowCst()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    const qs = new URLSearchParams({
      model, date: day,
      power_mw: String(powerMw),
      capacity_mwh: String(capacityMwh),
      round_trip_eff: String(roundTripEff),
      degradation_cost: String(degradationCost),
    });
    if (revision) qs.set('_refresh', String(revision));
    fetchJson<SpotForecastResponse>(`/api/price/forecast?${qs.toString()}`, {
      signal: abort.signal,
      timeout: 25000,
    })
      .then((res) => {
        if (abort.signal.aborted) return;
        if (res.target_date !== day || res.model !== model) throw new Error('电价预测与所选交易日或模式不符');
        const issue = validateForecast(res);
        if (issue) throw new Error(issue);
        setResult({ key: requestKey, data: res });
      })
      .catch((e) => {
        if (!abort.signal.aborted) setResult({ key: requestKey, error: (e as Error).message });
      });
    return () => abort.abort();
  }, [requestKey, day, model, powerMw, capacityMwh, roundTripEff, degradationCost, revision]);

  const priced = useMemo(() => rankPlans(data?.provinces ?? [], cycleMode), [data, cycleMode]);
  const pricedCodeSet = useMemo(() => new Set(priced.map((r) => r.item.area_code)), [priced]);
  const areaOptions = useMemo(
    () => priced.map(({ item }) => ({ value: item.area_code, label: `${item.name} · ${item.region}` })),
    [priced],
  );
  const missing = data?.provinces.filter(p => !hasPriceHistory(p)).map(p => p.name) ?? [];
  const activeItem = priced.find(r => r.item.area_code === selectedArea)?.item ?? data?.provinces.find(hasPriceHistory);
  const activeCyclePlan = activeItem ? planForMode(activeItem, cycleMode) : null;

  const stressed = cycleMode === 'stress';
  const income = (plan: StorageCyclePlan) => stressed ? plan.conservative_yuan : plan.net_revenue_yuan;

  const filteredPriced = useMemo(() => {
    const q = rankQuery.trim();
    return priced.filter(({ item, plan }) => {
      if (q && !item.name.includes(q) && !item.region.includes(q)) return false;
      if (rankFilter === 'positive') return Boolean(plan && income(plan) > 0);
      if (rankFilter === 'divergence') return item.divergence.level === 'high';
      return true;
    });
  }, [priced, rankQuery, rankFilter, stressed]);

  const selectForecastArea = (areaCode: string, scroll = false) => {
    setSelectedArea(areaCode);
    setActiveAnalogDate(null);
    if (scroll) {
      window.setTimeout(() => heroCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 20);
    }
  };

  return (
    <div className="pf-root">
      <section className="price-card pf-hero-card" ref={heroCardRef}>
        <div className="pf-head">
          <h2>{day} 日前电价与储能测算</h2>
          {day !== tomorrow && <button className="pf-briefing-btn" onClick={() => setFixedDay(undefined)}>返回明日</button>}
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
                交易晨报
              </button>
            )}
          </div>
        </div>

        {error && <div className="price-error">{error} <button type="button" onClick={() => setRevision(Date.now())}>重试</button></div>}
        {!error && !data && <div className="price-empty">正在计算日前电价…</div>}
        {missing.length > 0 && <div className="price-error">{missing.join('、')}缺少历史电价，暂不提供估价与策略</div>}
        {data?.ensemble_meta && (
          <div className="pf-ens-bar">
            {model === 'ensemble' && (
              <>
                <span
                  className="pf-ens-badge"
                  title={data.ensemble_meta.weight_source === 'd1_rolling_14d' ? '按近 14 日日前复盘动态加权' : '多模式融合权重'}
                >
                  {data.ensemble_meta.model_count} 模式融合
                </span>
                <div className="pf-ens-weights">
                  {Object.entries(data.ensemble_meta.weights).map(([m, w]) => (
                    <span key={m}>
                      <b>{m.toUpperCase()}</b> {(w * 100).toFixed(0)}%
                    </span>
                  ))}
                </div>
              </>
            )}
            <span className="pf-ens-note">
              深谷 {data.national_highlights.high_valley_count} 区 · 高价 {data.national_highlights.high_peak_count} 区 · 高分歧 {data.national_highlights.high_divergence_count} 区
            </span>
          </div>
        )}

        {activeItem && <>
        <div className="pf-detail-head">
          <div className="pf-detail-title">
            {areaOptions.length > 1 ? (
              <CustomSelect
                size="sm"
                searchable
                searchPlaceholder="切换交易区…"
                ariaLabel="选择交易区"
                value={activeItem.area_code}
                onChange={(code) => selectForecastArea(code)}
                options={areaOptions}
              />
            ) : (
              <h3>
                {activeItem.name}
                <small>{activeItem.region}</small>
              </h3>
            )}
            {planTag(activeCyclePlan, true)}
            <span
              className={`pf-tag pf-div-${activeItem.divergence.level}`}
              title={activeItem.divergence.max_nl_spread_gw > 0 ? `多模式净负荷极差 ${activeItem.divergence.max_nl_spread_gw.toFixed(1)} GW` : undefined}
            >
              {activeItem.divergence.models_used.length < 2 ? '单模式' : DIV_LABELS[activeItem.divergence.level]}
            </span>
          </div>
          <div className="pf-cycle-switch" role="group" aria-label="储能循环模式">
            {(
              [
                ['auto', '策略选择'],
                ['stress', '压力筛选'],
                ['one_cycle', '1 次循环'],
                ['two_cycle', '2 次循环'],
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
            <dt>P50 预测均价</dt>
            <dd>
              <span>
                {activeItem.summary.p50_avg.toFixed(1)}
                <em className="pf-kpi-unit">元/MWh</em>
              </span>
              <small>近 7 日均价 {activeItem.summary.hist_7d_avg.toFixed(0)} 元</small>
            </dd>
          </div>
          <div>
            <dt>预测峰谷价差</dt>
            <dd className="spread">
              <span>
                {activeItem.summary.p50_spread.toFixed(1)}
                <em className="pf-kpi-unit">元/MWh</em>
              </span>
              <small title={`谷 ${activeItem.summary.p50_min.toFixed(0)} (${String(activeItem.summary.p50_min_hour).padStart(2, '0')}时) → 峰 ${activeItem.summary.p50_max.toFixed(0)} (${String(activeItem.summary.p50_max_hour).padStart(2, '0')}时)`}>
                谷 {activeItem.summary.p50_min.toFixed(0)}({String(activeItem.summary.p50_min_hour).padStart(2, '0')}h) → 峰 {activeItem.summary.p50_max.toFixed(0)}({String(activeItem.summary.p50_max_hour).padStart(2, '0')}h)
              </small>
            </dd>
          </div>
          <div>
            <dt title="深谷 (<150 元/MWh) 与高价 (≥500 元/MWh) 的最大小时出现概率">深谷 / 高价概率</dt>
            <dd>
              <span>
                {activeItem.summary.max_valley_prob_pct.toFixed(0)}% / {activeItem.summary.max_peak_prob_pct.toFixed(0)}%
              </span>
              <small>
                {activeItem.summary.max_neg_prob_pct >= 5 ? `负价概率 ${activeItem.summary.max_neg_prob_pct.toFixed(0)}%` : `P10–P90 均宽 ${activeItem.summary.avg_band_width.toFixed(0)} 元`}
              </small>
            </dd>
          </div>
          <div>
            <dt>充放时段</dt>
            <dd className="pf-win-dd">
              {activeCyclePlan ? <><b>充 {fmtWins(activeCyclePlan.charge_windows)}</b>
              <small>放 {fmtWins(activeCyclePlan.discharge_windows)}</small></> : <span>观望</span>}
            </dd>
          </div>
          <div>
            <dt title={`按 ${powerMw}MW / ${capacityMwh}MWh 储能参数测算`}>{stressed ? '压力净收益' : '测算净收益'}</dt>
            {activeCyclePlan ? <dd className={income(activeCyclePlan) >= 0 ? 'spread' : 'negative'}>
              <span>{fmtYuan(income(activeCyclePlan))}</span>
              <small>
                {(income(activeCyclePlan) / capacityMwh).toFixed(0)} 元/MWh · {stressed ? 'P50 ' : '压力 '}
                {fmtYuan(stressed ? activeCyclePlan.net_revenue_yuan : activeCyclePlan.conservative_yuan)}
              </small>
            </dd> : <dd><span>—</span></dd>}
          </div>
        </dl>

        <FanPriceChart
          item={activeItem}
          cyclePlan={activeCyclePlan}
          showAnalogs={showAnalogs}
          onToggleAnalogs={() => {
            setShowAnalogs((v) => !v);
            setActiveAnalogDate(null);
          }}
          activeAnalogDate={activeAnalogDate}
          onSelectAnalogDate={setActiveAnalogDate}
          onInspectDate={onInspectDate}
        />

        {(activeItem.curtail_gwh > 0 || activeItem.re_util_pct < 100 || activeItem.bottleneck_note) && (
          <div className="pf-meta-foot">
            <span>
              预计弃电 {activeItem.curtail_gwh.toFixed(1)} GWh · 利用率 {activeItem.re_util_pct.toFixed(1)}%
            </span>
            {activeItem.bottleneck_note && <span className="pf-meta-note">{activeItem.bottleneck_note}</span>}
          </div>
        )}
        </>}
      </section>
      {activeItem && (
        <ForecastAnalysisCard
          areaCode={activeItem.area_code}
          areaName={activeItem.name}
          targetDate={day}
          model={model}
          onInspectDate={onInspectDate}
        />
      )}
      {activeItem && <section className="price-card">
        <div className="price-section-head pf-lower-head">
          <div className="pf-lower-left">
            <h2>明日全国全景</h2>
            <div className="nexus-model-tabs" role="tablist" aria-label="明日全国视图">
              <button
                type="button"
                role="tab"
                aria-selected={lowerTab === 'rank'}
                className={lowerTab === 'rank' ? 'active' : ''}
                onClick={() => setLowerTab('rank')}
              >
                套利排行 ({priced.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={lowerTab === 'radar'}
                className={lowerTab === 'radar' ? 'active' : ''}
                onClick={() => setLowerTab('radar')}
              >
                风险雷达
              </button>
            </div>
          </div>

          {lowerTab === 'rank' && (
            <div className="pf-lower-actions">
              <div className="pf-rank-filters" role="group" aria-label="排行筛选">
                {(
                  [
                    ['all', '全部'],
                    ['positive', '正收益'],
                    ['divergence', '高分歧'],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    className={rankFilter === k ? 'active' : ''}
                    onClick={() => setRankFilter(k)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <input
                type="search"
                className="compare-search-input"
                placeholder="筛选交易区…"
                value={rankQuery}
                onChange={(e) => setRankQuery(e.target.value)}
                aria-label="筛选交易区"
              />
            </div>
          )}
        </div>

        {lowerTab === 'rank' ? (
          <div className="price-table-wrap is-scroll-table">
            <table className="price-table pf-rank-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>交易区</th>
                  <th>P50 谷→峰 (元/MWh)</th>
                  <th>深谷 / 高价概率</th>
                  <th>储能策略</th>
                  <th>充电时段</th>
                  <th>放电时段</th>
                  <th>{stressed ? '压力净收益' : '测算净收益'}</th>
                  <th>模式分歧</th>
                </tr>
              </thead>
              <tbody>
                {filteredPriced.map(({ item: p, plan: best }, idx) => {
                  const active = p.area_code === activeItem.area_code;
                  return (
                    <tr
                      key={p.area_code}
                      className={`has-curve${active ? ' active' : ''}`}
                      onClick={() => selectForecastArea(p.area_code, true)}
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
                        {planTag(best)}
                      </td>
                      <td className="mono">{best ? fmtWins(best.charge_windows) : '—'}</td>
                      <td className="mono">{best ? fmtWins(best.discharge_windows) : '—'}</td>
                      <td>
                        {best ? <><b className={income(best) / capacityMwh >= 80 ? 'pf-hi-val' : ''}>{(income(best) / capacityMwh).toFixed(0)} 元/MWh</b>
                        <small style={{ display: 'block', color: '#86909c', fontSize: 11 }}>{fmtYuan(income(best))}/日</small></> : '—'}
                      </td>
                      <td>
                        <span className={`pf-tag pf-div-${p.divergence.level}`}>
                          {p.divergence.models_used.length < 2 ? '—' : DIV_LABELS[p.divergence.level]}
                        </span>
                      </td>
                    </tr>
                  );
                })}
                {filteredPriced.length === 0 && (
                  <tr>
                    <td colSpan={9} className="compare-empty-cell">
                      无匹配交易区
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        ) : (
          <RiskRadarCard
            embedded
            curveCodes={pricedCodeSet}
            activeAreaCode={activeItem.area_code}
            onSelectArea={(code) => selectForecastArea(code, true)}
          />
        )}
      </section>}
    </div>
  );
}
