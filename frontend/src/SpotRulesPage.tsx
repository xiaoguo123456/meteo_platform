import { useEffect, useMemo, useState } from 'react';
import './spot-rules.css';
import CardHeader from './components/CardHeader';
import { fetchJson } from './net';
import SpotPolicyDocsView from './SpotPolicyDocsView';
import {
  calcRenewable136,
  calcStorage114,
  type ProvinceRuleItem,
  type Renewable136Input,
  type RulesListResponse,
  type Storage114Input,
} from './spotRulesCalc';

type RulesView = 'calc' | 'docs';
type CalcTab = '136' | '114';
type RenewablePreset = 'stock' | 'inc_solar' | 'inc_wind';

let rulesCache: RulesListResponse | null = null;

const DEFAULT_AREA = '370000000000';
const DEFAULT_DOC = 'ndrc-136';

function parseHashParams(): { area: string; view: RulesView; doc: string } {
  const qs = location.hash.split('?')[1] || '';
  const params = new URLSearchParams(qs);
  const view: RulesView = params.get('view') === 'docs' ? 'docs' : 'calc';
  const area = (params.get('area') || '').trim();
  const doc = (params.get('doc') || '').trim();
  return { area, view, doc };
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

  const [activeView, setActiveView] = useState<RulesView>(() => parseHashParams().view);
  const [activeDocKey, setActiveDocKey] = useState<string>(() => parseHashParams().doc || DEFAULT_DOC);
  const [selectedCode, setSelectedCode] = useState(() => parseHashParams().area || DEFAULT_AREA);
  const [calcTab, setCalcTab] = useState<CalcTab>('136');
  const [renPreset, setRenPreset] = useState<RenewablePreset>('inc_solar');
  const [renInput, setRenInput] = useState<Renewable136Input | null>(null);
  const [stoInput, setStoInput] = useState<Storage114Input | null>(null);

  const [regionFilter, setRegionFilter] = useState('');
  const [stageFilter, setStageFilter] = useState<'' | 'formal' | 'continuous'>('');
  const [negOnly, setNegOnly] = useState(false);
  const [capOnly, setCapOnly] = useState(false);
  const [query, setQuery] = useState('');
  const [copied, setCopied] = useState(false);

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
      const { area, view, doc } = parseHashParams();
      setActiveView(view);
      if (area) setSelectedCode(area);
      if (doc) setActiveDocKey(doc);
    };
    addEventListener('hashchange', onHash);
    return () => removeEventListener('hashchange', onHash);
  }, []);

  const items = data?.items ?? [];
  const nationalDocs = data?.national_docs ?? [];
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

  const filteredItems = useMemo(() => {
    const kw = query.trim().toLowerCase();
    return items.filter((p) => {
      if (regionFilter && p.region !== regionFilter) return false;
      if (stageFilter && p.spot.stage_code !== stageFilter) return false;
      if (negOnly && !p.spot.allows_negative) return false;
      if (capOnly && p.storage_114.policy_mode === 'national_114_default') return false;
      if (kw) {
        const refs = (p.policy_refs ?? []).join(' ');
        const hay = `${p.name} ${p.slug} ${p.region} ${p.grid_operator} ${p.storage_114.policy_label} ${p.mech_136.status_note} ${refs}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [items, regionFilter, stageFilter, negOnly, capOnly, query]);

  const hasActiveFilter = Boolean(regionFilter || stageFilter || negOnly || capOnly || query.trim());

  const clearFilters = () => {
    setRegionFilter('');
    setStageFilter('');
    setNegOnly(false);
    setCapOnly(false);
    setQuery('');
  };

  useEffect(() => {
    if (!filteredItems.length || !selected) return;
    if (!filteredItems.some((p) => p.area_code === selected.area_code)) {
      setSelectedCode(filteredItems[0].area_code);
    }
  }, [filteredItems, selected]);

  const renResult = useMemo(() => (renInput ? calcRenewable136(renInput) : null), [renInput]);
  const stoResult = useMemo(() => (stoInput ? calcStorage114(stoInput) : null), [stoInput]);

  const syncHash = (nextHash: string) => {
    try {
      if (location.hash !== nextHash) history.replaceState(null, '', nextHash);
    } catch {
      /* ignore */
    }
  };

  const selectProvince = (code: string) => {
    setSelectedCode(code);
    syncHash(`#rules?area=${encodeURIComponent(code)}`);
  };

  const switchView = (nextView: RulesView, docKey?: string) => {
    setActiveView(nextView);
    if (nextView === 'docs') {
      const targetDoc = docKey || activeDocKey || DEFAULT_DOC;
      setActiveDocKey(targetDoc);
      syncHash(`#rules?view=docs&doc=${encodeURIComponent(targetDoc)}`);
      window.scrollTo({ top: 0, behavior: 'smooth' });
    } else {
      syncHash(`#rules?area=${encodeURIComponent(selected?.area_code || selectedCode)}`);
    }
  };

  const openProvinceDocs = (prov: ProvinceRuleItem) => {
    setSelectedCode(prov.area_code);
    switchView('docs', `prov-${prov.slug}`);
  };

  const openCalcFromDocs = (opts?: { areaCode?: string; calcTab?: CalcTab }) => {
    if (opts?.calcTab) setCalcTab(opts.calcTab);
    const nextCode = opts?.areaCode || selected?.area_code || selectedCode;
    if (opts?.areaCode) setSelectedCode(opts.areaCode);
    setActiveView('calc');
    syncHash(`#rules?area=${encodeURIComponent(nextCode)}`);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const copyShareUrl = () => {
    if (!selected) return;
    const url =
      activeView === 'docs'
        ? `${location.origin}/#rules?view=docs&doc=${encodeURIComponent(activeDocKey)}`
        : `${location.origin}/spot-rules/${selected.slug}/`;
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
              {copied
                ? '已复制链接'
                : activeView === 'docs'
                  ? '复制当前政策链接'
                  : `复制${selected.name}规则分享链接`}
            </button>
          )}
        </div>
      </header>

      <nav className="rules-view-tabs" role="tablist" aria-label="规则与测算功能视图">
        <button
          type="button"
          role="tab"
          aria-selected={activeView === 'calc'}
          className={`rules-view-tab${activeView === 'calc' ? ' active' : ''}`}
          onClick={() => switchView('calc')}
        >
          <span>规则速查与测算</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeView === 'docs'}
          className={`rules-view-tab${activeView === 'docs' ? ' active' : ''}`}
          onClick={() => switchView('docs')}
        >
          <span>政策解读与原文库</span>
          <span className="rules-view-tab-badge">
            {nationalDocs.length || 4} 纲领 · {items.length || 29} 省
          </span>
        </button>
      </nav>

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
        selected &&
        (activeView === 'docs' ? (
          <SpotPolicyDocsView
            nationalDocs={nationalDocs}
            provinces={items}
            regions={data.regions}
            updatedAt={data.updated_at}
            activeDocKey={activeDocKey}
            onSelectDoc={(key) => switchView('docs', key)}
            onOpenCalc={openCalcFromDocs}
            onOpenPrice={onOpenPrice}
          />
        ) : (
          <>
            <section className="rules-kpi-grid" aria-label="全国规则概览">
              <button
                type="button"
                className={`rules-kpi-card rules-kpi-btn${!hasActiveFilter ? ' active' : ''}`}
                onClick={clearFilters}
              >
                <span className="rules-kpi-label">覆盖交易区</span>
                <strong className="rules-kpi-value">
                  {data.summary.total}
                  <small>省区</small>
                </strong>
              </button>
              <button
                type="button"
                className={`rules-kpi-card rules-kpi-btn${stageFilter === 'formal' ? ' active' : ''}`}
                onClick={() => setStageFilter((v) => (v === 'formal' ? '' : 'formal'))}
              >
                <span className="rules-kpi-label">现货正式运行</span>
                <strong className="rules-kpi-value">
                  {data.summary.formal_count}
                  <small>省 · {data.summary.continuous_count} 省连续结算</small>
                </strong>
              </button>
              <button
                type="button"
                className={`rules-kpi-card rules-kpi-btn${negOnly ? ' active-neg' : ''}`}
                onClick={() => setNegOnly((v) => !v)}
              >
                <span className="rules-kpi-label">允许负电价出清</span>
                <strong className="rules-kpi-value">
                  {data.summary.negative_count}
                  <small>省区</small>
                </strong>
              </button>
              <button
                type="button"
                className={`rules-kpi-card rules-kpi-btn${capOnly ? ' active' : ''}`}
                onClick={() => setCapOnly((v) => !v)}
              >
                <span className="rules-kpi-label">明确独立储能容量细则</span>
                <strong className="rules-kpi-value">
                  {data.summary.explicit_storage_cap_count}
                  <small>
                    {data.summary.enacted_storage_cap_count != null && data.summary.draft_storage_cap_count != null
                      ? `省区（${data.summary.enacted_storage_cap_count} 已印发 · ${data.summary.draft_storage_cap_count} 征求）`
                      : '省区'}
                  </small>
                </strong>
              </button>
            </section>

            <section className="rules-selector-card" aria-label="29省交易区筛选与切换">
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
                  <button
                    type="button"
                    className={`rules-pill${capOnly ? ' active' : ''}`}
                    onClick={() => setCapOnly((v) => !v)}
                  >
                    仅 114 已明确
                  </button>
                  <input
                    type="search"
                    className="rules-search-input"
                    placeholder="搜索省份、文号…"
                    aria-label="搜索省份"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                  <span className="rules-filter-count">
                    {filteredItems.length}/{items.length}
                  </span>
                </div>
              </div>

              {filteredItems.length > 0 ? (
                <div className="rules-prov-chips" role="listbox" aria-label="选择省份">
                  {filteredItems.map((p) => {
                    const isSel = p.area_code === selected.area_code;
                    const dotCls = p.spot.allows_negative
                      ? 'rules-prov-dot-neg'
                      : p.spot.stage_code === 'formal'
                        ? 'rules-prov-dot-formal'
                        : 'rules-prov-dot-cont';
                    return (
                      <button
                        key={p.area_code}
                        type="button"
                        role="option"
                        aria-selected={isSel}
                        className={`rules-prov-chip${isSel ? ' active' : ''}`}
                        title={`${p.name}（${p.region} · ${p.spot.stage}${p.spot.allows_negative ? ' · 允许负电价' : ''}）`}
                        onClick={() => selectProvince(p.area_code)}
                      >
                        <span className={`rules-prov-dot ${dotCls}`} aria-hidden="true" />
                        <span>{p.name}</span>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="rules-selector-empty">
                  <span>未匹配到符合条件的省份</span>
                  <button type="button" className="rules-row-btn" onClick={clearFilters}>
                    清空筛选
                  </button>
                </div>
              )}
            </section>

            <section className="rules-card" aria-label="136与114号文收益测算器">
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
                        <h3>{selected.name}规则参数</h3>
                        <span
                          className={`rules-tag ${selected.spot.stage_code === 'formal' ? 'rules-tag-formal' : 'rules-tag-continuous'}`}
                        >
                          {selected.spot.stage}
                        </span>
                        {selected.spot.allows_negative && <span className="rules-tag rules-tag-neg">允许负电价</span>}
                      </div>
                      <div className="rules-prov-actions">
                        <button
                          type="button"
                          className="rules-jump-btn rules-jump-btn-primary"
                          onClick={() => openProvinceDocs(selected)}
                        >
                          政策解读与原文 →
                        </button>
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
                        <span>136 增量参考（光/风）</span>
                        <strong className="mono">
                          {(selected.live.live_solar_mech ?? selected.mech_136.inc_solar_ref) == null &&
                          (selected.live.live_wind_mech ?? selected.mech_136.inc_wind_ref) == null
                            ? '暂不竞价'
                            : `${fmtNum(selected.live.live_solar_mech ?? selected.mech_136.inc_solar_ref)} / ${fmtNum(selected.live.live_wind_mech ?? selected.mech_136.inc_wind_ref)}`}
                        </strong>
                      </div>
                      <div className="rules-spec-item">
                        <span>114 储能容量基准</span>
                        <strong className="mono">
                          {selected.storage_114.policy_mode === 'discharge_energy'
                            ? `${fmtNum(selected.storage_114.discharge_comp_yuan_mwh, 0)} 元/MWh`
                            : `${fmtNum(selected.storage_114.capacity_base_yuan_kw_yr, 0)} 元/kW·年（${fmtNum(selected.storage_114.peak_hours, 0)}h）`}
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
                  </div>
                </div>
              </div>
            </section>
          </>
        ))
      )}

      <p className="rules-source">规则与参数按各省公开政策文件整理，具体申报与结算以各电力交易中心正式公告为准。</p>
    </main>
  );
}
