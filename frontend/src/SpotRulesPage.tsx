import { useEffect, useMemo, useRef, useState } from 'react';
import './spot-rules.css';
import CardHeader from './components/CardHeader';
import CustomSelect, { type CustomSelectOption } from './CustomSelect';
import { fetchJson } from './net';
import {
  calcRenewable136,
  calcStorage114,
  type ProvinceRuleItem,
  type Renewable136Input,
  type RulesListResponse,
  type Storage114Input,
} from './spotRulesCalc';

type CalcTab = '136' | '114';
type RenewablePreset = 'stock' | 'inc_solar' | 'inc_wind';

let rulesCache: RulesListResponse | null = null;

const DEFAULT_AREA = '370000000000';

function parseHashArea(): string {
  const qs = location.hash.split('?')[1] || '';
  const params = new URLSearchParams(qs);
  return (params.get('area') || '').trim();
}

function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  return v.toFixed(digits);
}

function fmtSignedWan(v: number): string {
  const sign = v > 0 ? '+' : '';
  return `${sign}${v.toFixed(1)} 万元`;
}

function buildRenewableInput(prov: ProvinceRuleItem, preset: RenewablePreset): Renewable136Input {
  const src = preset === 'inc_wind' ? prov.calc_defaults.wind : prov.calc_defaults.solar;
  if (preset === 'stock') {
    return {
      capacityMw: src.capacity_mw,
      utilHours: src.util_hours,
      mechRatioPct: 90,
      mechPrice: src.stock_price,
      midLongRatioPct: src.mid_long_ratio_pct,
      midLongPrice: src.mid_long_price,
      marketAvgPrice: src.market_avg_price,
      captureRatioPct: src.capture_ratio_pct,
      assessmentYuanMwh: src.assessment_yuan_mwh,
    };
  }
  return {
    capacityMw: src.capacity_mw,
    utilHours: src.util_hours,
    mechRatioPct: src.mech_ratio_pct,
    mechPrice: src.mech_price,
    midLongRatioPct: src.mid_long_ratio_pct,
    midLongPrice: src.mid_long_price,
    marketAvgPrice: src.market_avg_price,
    captureRatioPct: src.capture_ratio_pct,
    assessmentYuanMwh: src.assessment_yuan_mwh,
  };
}

function buildStorageInput(prov: ProvinceRuleItem, durationOverride?: number): Storage114Input {
  const s = prov.calc_defaults.storage;
  const marketAvg = prov.calc_defaults.solar.market_avg_price;
  const valleyChargePrice = Math.max(20, Math.round(marketAvg - 0.45 * s.spread_yuan_mwh));
  return {
    powerMw: s.power_mw,
    durationHours: durationOverride ?? s.duration_hours,
    rtePct: s.rte_pct,
    dailyCycles: s.daily_cycles,
    operatingDays: s.operating_days,
    spreadYuanMwh: s.spread_yuan_mwh,
    captureEfficiencyPct: s.capture_efficiency_pct,
    valleyChargePrice,
    policyMode: prov.storage_114.policy_mode,
    capacityBaseYuanKwYr: s.capacity_base_yuan_kw_yr,
    peakHours: s.peak_hours,
    effectiveFactor: s.effective_factor,
    dischargeCompYuanMwh: s.discharge_comp_yuan_mwh,
    chargeSysFeeYuanMwh: s.charge_sys_fee_yuan_mwh,
    tdFeeYuanMwh: s.td_fee_yuan_mwh,
    capexYuanWh: s.capex_yuan_wh,
  };
}

export default function SpotRulesPage({
  onOpenPrice,
  onOpenVpp,
}: {
  onOpenPrice?: (areaCode: string) => void;
  onOpenVpp?: () => void;
}) {
  const [data, setData] = useState<RulesListResponse | null>(() => rulesCache);
  const [loading, setLoading] = useState(() => !rulesCache);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  const [selectedCode, setSelectedCode] = useState(() => parseHashArea() || DEFAULT_AREA);
  const [calcTab, setCalcTab] = useState<CalcTab>('136');
  const [renPreset, setRenPreset] = useState<RenewablePreset>('inc_solar');
  const [renInput, setRenInput] = useState<Renewable136Input | null>(null);
  const [stoInput, setStoInput] = useState<Storage114Input | null>(null);

  const [regionFilter, setRegionFilter] = useState('');
  const [stageFilter, setStageFilter] = useState<'' | 'formal' | 'continuous'>('');
  const [negOnly, setNegOnly] = useState(false);
  const [query, setQuery] = useState('');
  const [copied, setCopied] = useState(false);
  const calcRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const abort = new AbortController();
    if (!rulesCache) setLoading(true);
    setError('');
    fetchJson<RulesListResponse>('/api/price/rules', { signal: abort.signal, timeout: 15000, retries: 1 })
      .then((res) => {
        if (abort.signal.aborted) return;
        rulesCache = res;
        setData(res);
      })
      .catch((e) => {
        if (!abort.signal.aborted) setError(e instanceof Error ? e.message : '规则数据读取失败');
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [retry]);

  useEffect(() => {
    const onHash = () => {
      if (!location.hash.startsWith('#rules')) return;
      const area = parseHashArea();
      if (area) setSelectedCode(area);
    };
    addEventListener('hashchange', onHash);
    return () => removeEventListener('hashchange', onHash);
  }, []);

  const items = data?.items ?? [];
  const selected = useMemo(() => {
    if (!items.length) return null;
    return (
      items.find((p) => p.area_code === selectedCode || p.slug === selectedCode) ??
      items.find((p) => p.area_code === DEFAULT_AREA) ??
      items[0]
    );
  }, [items, selectedCode]);

  useEffect(() => {
    if (!selected) return;
    setRenInput(buildRenewableInput(selected, renPreset));
    setStoInput(buildStorageInput(selected));
  }, [selected, renPreset]);

  const provinceOptions = useMemo<CustomSelectOption[]>(
    () =>
      items.map((p) => ({
        value: p.area_code,
        label: `${p.name}（${p.region}）`,
        dotColor: p.spot.allows_negative ? '#f53f3f' : p.spot.stage_code === 'formal' ? '#00b42a' : '#165dff',
      })),
    [items],
  );

  const filteredItems = useMemo(() => {
    const kw = query.trim().toLowerCase();
    return items.filter((p) => {
      if (regionFilter && p.region !== regionFilter) return false;
      if (stageFilter && p.spot.stage_code !== stageFilter) return false;
      if (negOnly && !p.spot.allows_negative) return false;
      if (kw) {
        const refs = (p.policy_refs ?? []).join(' ');
        const hay = `${p.name} ${p.slug} ${p.region} ${p.grid_operator} ${p.storage_114.policy_label} ${p.mech_136.status_note} ${refs}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [items, regionFilter, stageFilter, negOnly, query]);

  const renResult = useMemo(() => (renInput ? calcRenewable136(renInput) : null), [renInput]);
  const stoResult = useMemo(() => (stoInput ? calcStorage114(stoInput) : null), [stoInput]);

  const selectProvince = (code: string, scrollToCalc = false) => {
    setSelectedCode(code);
    try {
      history.replaceState(null, '', `#rules?area=${encodeURIComponent(code)}`);
    } catch {
      /* ignore */
    }
    if (scrollToCalc) {
      calcRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  const copyShareUrl = () => {
    if (!selected) return;
    const url = `${location.origin}/spot-rules/${selected.slug}/`;
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(url).then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1800);
      });
    }
  };

  const updateRen = (key: keyof Renewable136Input, raw: string) => {
    const val = Number(raw);
    setRenInput((prev) => (prev ? { ...prev, [key]: Number.isFinite(val) ? val : 0 } : prev));
  };

  const updateSto = (key: keyof Storage114Input, raw: string) => {
    const val = Number(raw);
    setStoInput((prev) => (prev ? { ...prev, [key]: Number.isFinite(val) ? val : 0 } : prev));
  };

  return (
    <main className="rules-page">
      <header className="rules-heading">
        <div>
          <div className="rules-eyebrow">电力交易 · 规则与测算</div>
          <h1>29 省现货交易规则与 136 / 114 号文测算</h1>
        </div>
        <div className="rules-heading-side">
          {data && <span className="rules-meta-pill">口径 {data.updated_at}</span>}
          {selected && (
            <button type="button" className="rules-copy-btn" onClick={copyShareUrl}>
              {copied ? '已复制分省链接' : `复制${selected.name}规则分享链接`}
            </button>
          )}
        </div>
      </header>

      {error && (
        <div className="rules-error" role="alert">
          <span>{error}</span>
          <button type="button" className="rules-row-btn" onClick={() => setRetry((n) => n + 1)}>
            重试
          </button>
        </div>
      )}

      {loading && !data ? (
        <div className="rules-empty">正在读取 29 省现货规则与实盘基准…</div>
      ) : (
        data &&
        selected && (
          <>
            <section className="rules-kpi-grid" aria-label="全国规则概览">
              <div className="rules-kpi-card">
                <span className="rules-kpi-label">覆盖交易区</span>
                <strong className="rules-kpi-value">
                  {data.summary.total}
                  <small>省区</small>
                </strong>
              </div>
              <div className="rules-kpi-card">
                <span className="rules-kpi-label">现货正式运行</span>
                <strong className="rules-kpi-value">
                  {data.summary.formal_count}
                  <small>省 · {data.summary.continuous_count} 省连续结算</small>
                </strong>
              </div>
              <div className="rules-kpi-card">
                <span className="rules-kpi-label">允许负电价出清</span>
                <strong className="rules-kpi-value">
                  {data.summary.negative_count}
                  <small>省区</small>
                </strong>
              </div>
              <div className="rules-kpi-card">
                <span className="rules-kpi-label">明确独立储能容量细则</span>
                <strong className="rules-kpi-value">
                  {data.summary.explicit_storage_cap_count}
                  <small>
                    {data.summary.enacted_storage_cap_count != null && data.summary.draft_storage_cap_count != null
                      ? `省区（${data.summary.enacted_storage_cap_count} 已印发 · ${data.summary.draft_storage_cap_count} 征求）`
                      : '省区'}
                  </small>
                </strong>
              </div>
            </section>

            <section className="rules-card" ref={calcRef} aria-label="136与114号文收益测算器">
              <CardHeader
                kicker="POLICY CALCULATOR"
                title={`${selected.name} · ${calcTab === '136' ? '136 号文新能源收益测算' : '114 号文独立储能收益测算'}`}
                actions={
                  <div className="rules-mode-switch" role="tablist" aria-label="测算模式">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={calcTab === '136'}
                      className={calcTab === '136' ? 'active' : ''}
                      onClick={() => setCalcTab('136')}
                    >
                      136 号文 · 新能源
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={calcTab === '114'}
                      className={calcTab === '114' ? 'active' : ''}
                      onClick={() => setCalcTab('114')}
                    >
                      114 号文 · 独立储能
                    </button>
                  </div>
                }
              />

              <div className="rules-calc-layout">
                <div className="rules-calc-controls">
                  <div className="rules-calc-bar">
                    <div className="rules-prov-select">
                      <CustomSelect
                        size="sm"
                        searchable
                        searchPlaceholder="搜索省份…"
                        ariaLabel="选择测算省份"
                        value={selected.area_code}
                        onChange={(v) => selectProvince(v)}
                        options={provinceOptions}
                      />
                    </div>
                    {calcTab === '136' ? (
                      <div className="rules-preset-group">
                        {(
                          [
                            ['inc_solar', '增量光伏'],
                            ['inc_wind', '增量风电'],
                            ['stock', '存量项目'],
                          ] as const
                        ).map(([id, label]) => (
                          <button
                            key={id}
                            type="button"
                            className={`rules-preset-btn${renPreset === id ? ' active' : ''}`}
                            onClick={() => {
                              setRenPreset(id);
                              setRenInput(buildRenewableInput(selected, id));
                            }}
                          >
                            {label}
                          </button>
                        ))}
                      </div>
                    ) : (
                      <div className="rules-preset-group">
                        {[2, 4, 6].map((h) => (
                          <button
                            key={h}
                            type="button"
                            className={`rules-preset-btn${stoInput?.durationHours === h ? ' active' : ''}`}
                            onClick={() => setStoInput(buildStorageInput(selected, h))}
                          >
                            {h} 小时
                          </button>
                        ))}
                      </div>
                    )}
                    <button
                      type="button"
                      className="rules-reset-btn"
                      onClick={() => {
                        if (calcTab === '136') setRenInput(buildRenewableInput(selected, renPreset));
                        else setStoInput(buildStorageInput(selected));
                      }}
                    >
                      重置默认
                    </button>
                  </div>

                  {calcTab === '136' && renInput && (
                    <div className="rules-input-grid">
                      <div className="rules-field">
                        <label htmlFor="r-cap">
                          装机容量 <span>MW</span>
                        </label>
                        <input
                          id="r-cap"
                          type="number"
                          min="0.1"
                          step="10"
                          value={renInput.capacityMw}
                          onChange={(e) => updateRen('capacityMw', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-hours">
                          年利用小时 <span>h</span>
                        </label>
                        <input
                          id="r-hours"
                          type="number"
                          min="100"
                          step="50"
                          value={renInput.utilHours}
                          onChange={(e) => updateRen('utilHours', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-mech-ratio">
                          机制电量比例 <span>%</span>
                        </label>
                        <input
                          id="r-mech-ratio"
                          type="number"
                          min="0"
                          max="100"
                          step="5"
                          value={renInput.mechRatioPct}
                          onChange={(e) => updateRen('mechRatioPct', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-mech-price">
                          机制电价 <span>元/MWh</span>
                        </label>
                        <input
                          id="r-mech-price"
                          type="number"
                          min="0"
                          step="5"
                          value={renInput.mechPrice}
                          onChange={(e) => updateRen('mechPrice', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-mkt-avg">
                          同类市场均价 <span>元/MWh</span>
                        </label>
                        <input
                          id="r-mkt-avg"
                          type="number"
                          min="0"
                          step="5"
                          value={renInput.marketAvgPrice}
                          onChange={(e) => updateRen('marketAvgPrice', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-capture">
                          现货电价捕价率 <span>%</span>
                        </label>
                        <input
                          id="r-capture"
                          type="number"
                          min="40"
                          max="130"
                          step="1"
                          value={renInput.captureRatioPct}
                          onChange={(e) => updateRen('captureRatioPct', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-ml-ratio">
                          中长期签约比例 <span>%</span>
                        </label>
                        <input
                          id="r-ml-ratio"
                          type="number"
                          min="0"
                          max="100"
                          step="5"
                          value={renInput.midLongRatioPct}
                          onChange={(e) => updateRen('midLongRatioPct', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-ml-price">
                          中长期均价 <span>元/MWh</span>
                        </label>
                        <input
                          id="r-ml-price"
                          type="number"
                          min="0"
                          step="5"
                          value={renInput.midLongPrice}
                          onChange={(e) => updateRen('midLongPrice', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="r-assess">
                          两个细则考核 <span>元/MWh</span>
                        </label>
                        <input
                          id="r-assess"
                          type="number"
                          min="0"
                          step="1"
                          value={renInput.assessmentYuanMwh}
                          onChange={(e) => updateRen('assessmentYuanMwh', e.target.value)}
                        />
                      </div>
                    </div>
                  )}

                  {calcTab === '114' && stoInput && (
                    <div className="rules-input-grid">
                      <div className="rules-field">
                        <label htmlFor="s-power">
                          额定功率 <span>MW</span>
                        </label>
                        <input
                          id="s-power"
                          type="number"
                          min="1"
                          step="10"
                          value={stoInput.powerMw}
                          onChange={(e) => updateSto('powerMw', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-dur">
                          放电时长 <span>小时</span>
                        </label>
                        <input
                          id="s-dur"
                          type="number"
                          min="1"
                          max="12"
                          step="0.5"
                          value={stoInput.durationHours}
                          onChange={(e) => updateSto('durationHours', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-spread">
                          现货峰谷价差 <span>元/MWh</span>
                        </label>
                        <input
                          id="s-spread"
                          type="number"
                          min="0"
                          step="10"
                          value={stoInput.spreadYuanMwh}
                          onChange={(e) => updateSto('spreadYuanMwh', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-cycles">
                          日均循环次数 <span>次/日</span>
                        </label>
                        <input
                          id="s-cycles"
                          type="number"
                          min="0.5"
                          max="3"
                          step="0.1"
                          value={stoInput.dailyCycles}
                          onChange={(e) => updateSto('dailyCycles', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-cap-base">
                          容量电价基准 <span>元/kW·年</span>
                        </label>
                        <input
                          id="s-cap-base"
                          type="number"
                          min="0"
                          step="5"
                          value={stoInput.capacityBaseYuanKwYr}
                          onChange={(e) => updateSto('capacityBaseYuanKwYr', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-peak">
                          净负荷高峰时长 <span>小时</span>
                        </label>
                        <input
                          id="s-peak"
                          type="number"
                          min="1"
                          max="12"
                          step="1"
                          value={stoInput.peakHours}
                          onChange={(e) => updateSto('peakHours', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-sys-fee">
                          线损及系统运行费 <span>元/MWh</span>
                        </label>
                        <input
                          id="s-sys-fee"
                          type="number"
                          min="0"
                          step="5"
                          value={stoInput.chargeSysFeeYuanMwh}
                          onChange={(e) => updateSto('chargeSysFeeYuanMwh', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-td-fee">
                          输配电价（充缴放退） <span>元/MWh</span>
                        </label>
                        <input
                          id="s-td-fee"
                          type="number"
                          min="0"
                          step="5"
                          value={stoInput.tdFeeYuanMwh}
                          onChange={(e) => updateSto('tdFeeYuanMwh', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-rte">
                          往返效率 RTE <span>%</span>
                        </label>
                        <input
                          id="s-rte"
                          type="number"
                          min="60"
                          max="96"
                          step="1"
                          value={stoInput.rtePct}
                          onChange={(e) => updateSto('rtePct', e.target.value)}
                        />
                      </div>
                      <div className="rules-field">
                        <label htmlFor="s-capex">
                          单位造价 <span>元/Wh</span>
                        </label>
                        <input
                          id="s-capex"
                          type="number"
                          min="0.3"
                          max="3"
                          step="0.05"
                          value={stoInput.capexYuanWh}
                          onChange={(e) => updateSto('capexYuanWh', e.target.value)}
                        />
                      </div>
                    </div>
                  )}
                </div>

                <div className="rules-calc-output">
                  {calcTab === '136' && renResult && (
                    <div className="rules-result-hero">
                      <div className="rules-result-top">
                        <div className="rules-result-metric">
                          <span>年综合净收入</span>
                          <strong className="primary">{renResult.totalRevenueWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-result-metric">
                          <span>综合结算均价</span>
                          <strong>{renResult.effectivePrice.toFixed(1)} 元/MWh</strong>
                        </div>
                        <div className="rules-result-metric">
                          <span>较纯现货捕价</span>
                          <strong className={renResult.deltaVsPureSpot >= 0 ? 'positive' : 'negative'}>
                            {renResult.deltaVsPureSpot >= 0 ? '+' : ''}
                            {renResult.deltaVsPureSpot.toFixed(1)} 元
                          </strong>
                        </div>
                      </div>
                      <div className="rules-breakdown-list">
                        <div className="rules-breakdown-row">
                          <span>年上网电量</span>
                          <strong>{renResult.annualWanKwh.toFixed(0)} 万 kWh</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>市场化电能量收入（中长期 + 现货）</span>
                          <strong>{renResult.marketEnergyWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>136 号文机制差价结算（多退少补）</span>
                          <strong className={renResult.mechDiffWan >= 0 ? 'positive' : 'negative'}>
                            {fmtSignedWan(renResult.mechDiffWan)}
                          </strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>两个细则预测考核扣减</span>
                          <strong className="negative">−{renResult.assessmentWan.toFixed(1)} 万元</strong>
                        </div>
                      </div>
                    </div>
                  )}

                  {calcTab === '114' && stoResult && (
                    <div className="rules-result-hero">
                      <div className="rules-result-top">
                        <div className="rules-result-metric">
                          <span>年净现金流</span>
                          <strong className={stoResult.annualNetWan >= 0 ? 'primary' : 'negative'}>
                            {stoResult.annualNetWan.toFixed(1)} 万元
                          </strong>
                        </div>
                        <div className="rules-result-metric">
                          <span>单 MW 年净利</span>
                          <strong>{stoResult.annualNetWanPerMw.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-result-metric">
                          <span>静态回本年限</span>
                          <strong>{stoResult.paybackYears ? `${stoResult.paybackYears.toFixed(1)} 年` : '—'}</strong>
                        </div>
                      </div>
                      <div className="rules-breakdown-list">
                        <div className="rules-breakdown-row">
                          <span>现货峰谷套利毛利（扣效率损电量）</span>
                          <strong>{stoResult.arbitrageNetWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>
                            {selected.storage_114.policy_mode === 'discharge_energy' && stoInput && stoInput.dischargeCompYuanMwh > 0
                              ? `放电量补偿（${stoInput.dischargeCompYuanMwh} 元/MWh）`
                              : `114 容量电价（折算 ${stoResult.durationRatioPct.toFixed(0)}% · ${stoResult.effectiveCapRateYuanKwYr.toFixed(1)} 元/kW·年）`}
                          </span>
                          <strong className="positive">+{stoResult.capacityIncomeWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>充电线损及系统运行费</span>
                          <strong className="negative">−{stoResult.sysFeeCostWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>充缴放退净输配损耗费</span>
                          <strong className="negative">−{stoResult.netTdCostWan.toFixed(1)} 万元</strong>
                        </div>
                        <div className="rules-breakdown-row">
                          <span>容量/补偿底薪占比</span>
                          <strong>{stoResult.capacitySharePct.toFixed(1)}%</strong>
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="rules-prov-card">
                    <div className="rules-prov-card-head">
                      <div className="rules-prov-card-title">
                        <h3>{selected.name}规则要点</h3>
                        <span
                          className={`rules-tag ${selected.spot.stage_code === 'formal' ? 'rules-tag-formal' : 'rules-tag-continuous'}`}
                        >
                          {selected.spot.stage}
                        </span>
                        {selected.spot.allows_negative && <span className="rules-tag rules-tag-neg">允许负电价</span>}
                      </div>
                      <div className="rules-prov-actions">
                        {onOpenPrice && (
                          <button type="button" className="rules-jump-btn" onClick={() => onOpenPrice(selected.area_code)}>
                            本省 96 点行情 →
                          </button>
                        )}
                        {onOpenVpp && (
                          <button type="button" className="rules-jump-btn" onClick={onOpenVpp}>
                            虚拟电厂 →
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="rules-spec-grid">
                      <div className="rules-spec-item">
                        <span>日前申报截止</span>
                        <strong className="mono">{selected.spot.da_cutoff}</strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>时段颗粒度</span>
                        <strong>{selected.spot.granularity}</strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>出清上下限</span>
                        <strong className="mono">
                          {fmtNum(selected.spot.clear_floor, 0)} ~ {fmtNum(selected.spot.clear_ceiling, 0)} 元/MWh
                        </strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>燃煤基准 / 存量价</span>
                        <strong className="mono">
                          {fmtNum(selected.mech_136.coal_benchmark)} / {fmtNum(selected.mech_136.stock_price)}
                        </strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>近 30 日日前均价</span>
                        <strong className="mono">
                          {selected.live.da_avg_30d != null ? `${fmtNum(selected.live.da_avg_30d)} 元/MWh` : '—'}
                        </strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>近 30 日峰谷价差</span>
                        <strong className="mono">
                          {selected.live.avg_spread_30d != null ? `${fmtNum(selected.live.avg_spread_30d)} 元/MWh` : '—'}
                        </strong>
                      </div>
                    </div>

                    <div className="rules-policy-lines">
                      <div>
                        <b>136 号文：</b>
                        {selected.mech_136.stock_ratio_note}；{selected.mech_136.term_note}（{selected.mech_136.status_note}）。
                      </div>
                      <div>
                        <b>114 号文：</b>
                        {selected.storage_114.note}
                      </div>
                      <div>
                        <b>两个细则：</b>
                        {selected.two_rules.key_note}
                      </div>
                      {selected.policy_refs && selected.policy_refs.length > 0 && (
                        <div>
                          <b>政策依据：</b>
                          {selected.policy_refs.join(' · ')}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </section>

            <section className="rules-card" aria-label="全国29省电力现货规则速查表">
              <CardHeader
                kicker="NATIONAL RULES MATRIX"
                title="全国 29 省现货交易规则速查总表"
                meta={`已匹配 ${filteredItems.length} / ${items.length} 省区`}
              />

              <div className="rules-filter-bar">
                <div className="rules-region-pills" role="group" aria-label="大区筛选">
                  <button
                    type="button"
                    className={`rules-pill${regionFilter === '' ? ' active' : ''}`}
                    onClick={() => setRegionFilter('')}
                  >
                    全部大区
                  </button>
                  {data.regions.map((r) => (
                    <button
                      key={r}
                      type="button"
                      className={`rules-pill${regionFilter === r ? ' active' : ''}`}
                      onClick={() => setRegionFilter(r)}
                    >
                      {r}
                    </button>
                  ))}
                </div>
                <div className="rules-filter-right">
                  <button
                    type="button"
                    className={`rules-pill${stageFilter === 'formal' ? ' active' : ''}`}
                    onClick={() => setStageFilter((v) => (v === 'formal' ? '' : 'formal'))}
                  >
                    仅正式运行
                  </button>
                  <button
                    type="button"
                    className={`rules-toggle-btn${negOnly ? ' active' : ''}`}
                    onClick={() => setNegOnly((v) => !v)}
                  >
                    仅允许负电价
                  </button>
                  <input
                    type="search"
                    className="rules-search-input"
                    placeholder="筛选省份、政策关键词…"
                    aria-label="搜索省份规则"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                </div>
              </div>

              <div className="rules-table-wrap">
                <table className="rules-table">
                  <thead>
                    <tr>
                      <th>省区</th>
                      <th>现货阶段</th>
                      <th>申报截止 / 颗粒度</th>
                      <th className="num">出清限价（元/MWh）</th>
                      <th className="num">136 存量基准</th>
                      <th className="num">136 增量参考（光/风）</th>
                      <th>114 独立储能容量政策</th>
                      <th className="num">30 日均价 / 价差</th>
                      <th className="num">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredItems.map((p) => {
                      const isSel = p.area_code === selected.area_code;
                      const incSolar = p.live.live_solar_mech ?? p.mech_136.inc_solar_ref;
                      const incWind = p.live.live_wind_mech ?? p.mech_136.inc_wind_ref;
                      return (
                        <tr
                          key={p.area_code}
                          className={isSel ? 'selected' : ''}
                          onClick={() => selectProvince(p.area_code, true)}
                        >
                          <td>
                            <div className="rules-prov-cell">
                              <strong>{p.name}</strong>
                              <span>{p.region}</span>
                            </div>
                          </td>
                          <td>
                            <span
                              className={`rules-tag ${p.spot.stage_code === 'formal' ? 'rules-tag-formal' : 'rules-tag-continuous'}`}
                            >
                              {p.spot.stage}
                            </span>
                          </td>
                          <td>
                            <strong>{p.spot.da_cutoff}</strong>
                            <span className="rules-sub-val">{p.spot.granularity}</span>
                          </td>
                          <td className="num">
                            <span className={p.spot.allows_negative ? 'rules-limit-neg' : ''}>
                              {fmtNum(p.spot.clear_floor, 0)} ~ {fmtNum(p.spot.clear_ceiling, 0)}
                            </span>
                          </td>
                          <td className="num">{fmtNum(p.mech_136.stock_price)}</td>
                          <td className="num">
                            {incSolar == null && incWind == null ? (
                              <span className="rules-tag rules-tag-neutral">暂不竞价</span>
                            ) : (
                              <>
                                {fmtNum(incSolar)} / {fmtNum(incWind)}
                              </>
                            )}
                          </td>
                          <td>
                            <strong>
                              {p.storage_114.policy_mode === 'discharge_energy'
                                ? `${fmtNum(p.storage_114.discharge_comp_yuan_mwh, 0)} 元/MWh 放电补偿`
                                : `${fmtNum(p.storage_114.capacity_base_yuan_kw_yr, 0)} 元/kW·年（${fmtNum(p.storage_114.peak_hours, 0)}h${p.storage_114.policy_status === 'national_default' ? '·参考' : ''}）`}
                            </strong>
                            <span className="rules-sub-val">{p.storage_114.policy_label}</span>
                          </td>
                          <td className="num">
                            {p.live.da_avg_30d != null ? (
                              <>
                                {fmtNum(p.live.da_avg_30d)}
                                <span className="rules-sub-val">差 {fmtNum(p.live.avg_spread_30d)}</span>
                              </>
                            ) : (
                              '—'
                            )}
                          </td>
                          <td className="num" onClick={(e) => e.stopPropagation()}>
                            <div className="rules-row-actions">
                              <button
                                type="button"
                                className="rules-row-btn"
                                onClick={() => selectProvince(p.area_code, true)}
                              >
                                测算
                              </button>
                              {onOpenPrice && (
                                <button
                                  type="button"
                                  className="rules-row-btn"
                                  onClick={() => onOpenPrice(p.area_code)}
                                >
                                  行情
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {!filteredItems.length && (
                      <tr>
                        <td colSpan={9} className="rules-empty">
                          未找到符合筛选条件的省份规则
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )
      )}

      <p className="rules-source">规则与参数按各省公开政策文件整理，具体申报与结算以各电力交易中心正式公告为准。</p>
    </main>
  );
}
