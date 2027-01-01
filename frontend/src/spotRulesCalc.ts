/**
 * 136 号文（新能源机制电价差价结算）与 114 号文（独立储能容量电价及充缴放退）核心收益测算引擎。
 * 纯函数设计，无浏览器副作用，便于主站 React 页面与单元测试共用。
 */

export type SpotRuleSpot = {
  stage: string;
  stage_code: 'formal' | 'continuous' | string;
  pricing_mode: string;
  da_cutoff: string;
  granularity: string;
  bid_floor: number;
  bid_ceiling: number;
  clear_floor: number;
  clear_ceiling: number;
  allows_negative: boolean;
};

export type SpotRuleMech136 = {
  coal_benchmark: number;
  stock_price: number;
  stock_ratio_note: string;
  inc_solar_ref: number | null;
  inc_wind_ref: number | null;
  inc_max_ratio_pct: number;
  inc_term_years: number;
  term_note: string;
  diff_basis: string;
  status_note: string;
};

export type SpotRuleStorage114 = {
  policy_mode: 'fixed_capacity' | 'discharge_energy' | 'market_capacity' | 'national_114_default' | string;
  policy_status?: 'enacted' | 'draft' | 'national_default' | string;
  policy_label: string;
  capacity_base_yuan_kw_yr: number;
  peak_hours: number;
  effective_factor: number;
  discharge_comp_yuan_mwh: number;
  charge_sys_fee_yuan_mwh: number;
  td_fee_yuan_mwh: number;
  td_refund_on_discharge: boolean;
  note: string;
};

export type SpotRuleTwoRules = {
  region_grid: string;
  short_term_target_pct: number;
  ultra_short_target_pct: number;
  key_note: string;
};

export type SpotRuleLive = {
  latest_date: string | null;
  valid_days_30d: number;
  da_avg_30d: number | null;
  rt_avg_30d: number | null;
  avg_spread_30d: number | null;
  neg_hours_30d: number | null;
  live_solar_mech: number | null;
  live_wind_mech: number | null;
  storage_annual_wan_per_mw: number | null;
};

export type SpotRuleCalcDefaults = {
  solar: {
    capacity_mw: number;
    util_hours: number;
    mech_ratio_pct: number;
    mech_price: number;
    stock_price: number;
    market_avg_price: number;
    capture_ratio_pct: number;
    mid_long_ratio_pct: number;
    mid_long_price: number;
    assessment_yuan_mwh: number;
  };
  wind: {
    capacity_mw: number;
    util_hours: number;
    mech_ratio_pct: number;
    mech_price: number;
    stock_price: number;
    market_avg_price: number;
    capture_ratio_pct: number;
    mid_long_ratio_pct: number;
    mid_long_price: number;
    assessment_yuan_mwh: number;
  };
  storage: {
    power_mw: number;
    duration_hours: number;
    rte_pct: number;
    daily_cycles: number;
    operating_days: number;
    spread_yuan_mwh: number;
    capture_efficiency_pct: number;
    capacity_base_yuan_kw_yr: number;
    peak_hours: number;
    effective_factor: number;
    discharge_comp_yuan_mwh: number;
    charge_sys_fee_yuan_mwh: number;
    td_fee_yuan_mwh: number;
    capex_yuan_wh: number;
    cap_2h_yuan_kw_yr: number;
    cap_4h_yuan_kw_yr: number;
  };
};

export type NationalPolicyOfficialLink = {
  label: string;
  url: string;
  kind: 'official' | 'qa' | 'pdf' | 'draft' | string;
};

export type NationalPolicyKeyPoint = {
  tag: string;
  title: string;
  detail: string;
  clause_ref: string;
  calc_link?: string | null;
};

export type NationalPolicyOriginalSection = {
  heading: string;
  paragraphs: string[];
};

export type NationalPolicyDoc = {
  id: string;
  short_title: string;
  badge: string;
  title: string;
  doc_no: string;
  issuer: string;
  issued_date: string;
  published_date?: string;
  status: string;
  status_code: 'enacted' | 'revising' | string;
  calc_tab?: '136' | '114' | null;
  summary: string;
  official_links: NationalPolicyOfficialLink[];
  key_points: NationalPolicyKeyPoint[];
  original_text_mode: 'full' | 'excerpt' | string;
  original_note?: string;
  original_sections: NationalPolicyOriginalSection[];
};

export type ProvincialPolicyDoc = {
  ref: string;
  title: string;
  issuer?: string;
  category: string;
  status: string;
  status_code: 'enacted' | 'draft' | 'notice' | string;
  url?: string | null;
  source_label?: string | null;
  extra_links?: { label: string; url: string }[];
  excerpt?: string;
};

export type ProvinceRuleItem = {
  area_code: string;
  name: string;
  slug: string;
  region: string;
  grid_operator: string;
  spot: SpotRuleSpot;
  mech_136: SpotRuleMech136;
  storage_114: SpotRuleStorage114;
  two_rules: SpotRuleTwoRules;
  policy_refs?: string[];
  policy_docs?: ProvincialPolicyDoc[];
  live: SpotRuleLive;
  calc_defaults: SpotRuleCalcDefaults;
};

export type RulesListResponse = {
  updated_at: string;
  regions: string[];
  summary: {
    total: number;
    formal_count: number;
    continuous_count: number;
    negative_count: number;
    explicit_storage_cap_count: number;
    enacted_storage_cap_count?: number;
    draft_storage_cap_count?: number;
  };
  items: ProvinceRuleItem[];
  national_docs?: NationalPolicyDoc[];
};

export type Renewable136Input = {
  capacityMw: number;
  utilHours: number;
  mechRatioPct: number;
  mechPrice: number;
  midLongRatioPct: number;
  midLongPrice: number;
  marketAvgPrice: number;
  captureRatioPct: number;
  assessmentYuanMwh: number;
};

export type Renewable136Result = {
  annualMwh: number;
  annualWanKwh: number;
  spotCapturedPrice: number;
  marketEnergyWan: number;
  mechDiffWan: number;
  assessmentWan: number;
  totalRevenueWan: number;
  effectivePrice: number;
  deltaVsPureSpot: number;
};

export type Storage114Input = {
  powerMw: number;
  durationHours: number;
  rtePct: number;
  dailyCycles: number;
  operatingDays: number;
  spreadYuanMwh: number;
  captureEfficiencyPct: number;
  valleyChargePrice: number;
  policyMode: string;
  capacityBaseYuanKwYr: number;
  peakHours: number;
  effectiveFactor: number;
  dischargeCompYuanMwh: number;
  chargeSysFeeYuanMwh: number;
  tdFeeYuanMwh: number;
  capexYuanWh: number;
};

export type Storage114Result = {
  capacityMwh: number;
  annualDischargeMwh: number;
  annualChargeMwh: number;
  durationRatioPct: number;
  effectiveCapRateYuanKwYr: number;
  arbitrageNetWan: number;
  capacityIncomeWan: number;
  capacityEquivalent114Wan: number;
  sysFeeCostWan: number;
  netTdCostWan: number;
  annualNetWan: number;
  annualNetWanPerMw: number;
  capexWan: number;
  paybackYears: number | null;
  capacitySharePct: number;
};

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

function pos(v: number): number {
  return Number.isFinite(v) ? Math.max(0, v) : 0;
}

export function calcRenewable136(input: Renewable136Input): Renewable136Result {
  const capacityMw = pos(input.capacityMw);
  const utilHours = pos(input.utilHours);
  const mechShare = clamp(input.mechRatioPct / 100, 0, 1);
  const mlShare = clamp(input.midLongRatioPct / 100, 0, 1);
  const captureShare = clamp(input.captureRatioPct / 100, 0.2, 1.5);
  const marketAvgPrice = Number.isFinite(input.marketAvgPrice) ? input.marketAvgPrice : 0;
  const mechPrice = Number.isFinite(input.mechPrice) ? input.mechPrice : 0;
  const midLongPrice = Number.isFinite(input.midLongPrice) ? input.midLongPrice : 0;
  const assessment = pos(input.assessmentYuanMwh);

  const annualMwh = capacityMw * utilHours;
  const spotCapturedPrice = marketAvgPrice * captureShare;
  const marketEnergyYuan = annualMwh * (mlShare * midLongPrice + (1 - mlShare) * spotCapturedPrice);
  const mechDiffYuan = annualMwh * mechShare * (mechPrice - marketAvgPrice);
  const assessmentYuan = annualMwh * assessment;
  const totalRevenueYuan = marketEnergyYuan + mechDiffYuan - assessmentYuan;
  const effectivePrice = annualMwh > 0 ? totalRevenueYuan / annualMwh : 0;

  return {
    annualMwh,
    annualWanKwh: annualMwh / 10,
    spotCapturedPrice,
    marketEnergyWan: marketEnergyYuan / 10000,
    mechDiffWan: mechDiffYuan / 10000,
    assessmentWan: assessmentYuan / 10000,
    totalRevenueWan: totalRevenueYuan / 10000,
    effectivePrice,
    deltaVsPureSpot: effectivePrice - spotCapturedPrice,
  };
}

export function calcStorage114(input: Storage114Input): Storage114Result {
  const powerMw = pos(input.powerMw);
  const durationHours = clamp(input.durationHours, 0.5, 24);
  const rte = clamp(input.rtePct / 100, 0.5, 0.99);
  const dailyCycles = clamp(input.dailyCycles, 0, 4);
  const operatingDays = clamp(input.operatingDays, 0, 366);
  const spread = pos(input.spreadYuanMwh);
  const captureEff = clamp(input.captureEfficiencyPct / 100, 0.1, 1.0);
  const valleyPrice = pos(input.valleyChargePrice);
  const capBase = pos(input.capacityBaseYuanKwYr);
  const peakHours = Math.max(1, pos(input.peakHours));
  const effFactor = clamp(input.effectiveFactor, 0.1, 2.0);
  const dischargeComp = pos(input.dischargeCompYuanMwh);
  const chargeSysFee = pos(input.chargeSysFeeYuanMwh);
  const tdFee = pos(input.tdFeeYuanMwh);
  const capexYuanWh = pos(input.capexYuanWh);

  const capacityMwh = powerMw * durationHours;
  const annualDischargeMwh = capacityMwh * dailyCycles * operatingDays;
  const annualChargeMwh = annualDischargeMwh / rte;
  const lossMwh = annualChargeMwh - annualDischargeMwh;

  const effectiveSpread = spread * captureEff;
  const arbitrageNetYuan = annualDischargeMwh * effectiveSpread - lossMwh * valleyPrice;

  const durationRatio = Math.min(1, durationHours / peakHours);
  const effectiveCapRateYuanKwYr = capBase * durationRatio * effFactor;
  const capacityEquivalent114Yuan = powerMw * 1000 * effectiveCapRateYuanKwYr;

  const capacityIncomeYuan =
    input.policyMode === 'discharge_energy' && dischargeComp > 0
      ? annualDischargeMwh * dischargeComp
      : capacityEquivalent114Yuan;

  const sysFeeCostYuan = annualChargeMwh * chargeSysFee;
  const netTdCostYuan = lossMwh * tdFee;
  const annualNetYuan = arbitrageNetYuan + capacityIncomeYuan - sysFeeCostYuan - netTdCostYuan;
  const annualNetWan = annualNetYuan / 10000;
  const capexWan = capacityMwh * 100 * capexYuanWh;
  const paybackYears = annualNetWan > 0 && capexWan > 0 ? capexWan / annualNetWan : null;
  const grossPositive = Math.max(0, arbitrageNetYuan) + Math.max(0, capacityIncomeYuan);

  return {
    capacityMwh,
    annualDischargeMwh,
    annualChargeMwh,
    durationRatioPct: durationRatio * 100,
    effectiveCapRateYuanKwYr,
    arbitrageNetWan: arbitrageNetYuan / 10000,
    capacityIncomeWan: capacityIncomeYuan / 10000,
    capacityEquivalent114Wan: capacityEquivalent114Yuan / 10000,
    sysFeeCostWan: sysFeeCostYuan / 10000,
    netTdCostWan: netTdCostYuan / 10000,
    annualNetWan,
    annualNetWanPerMw: powerMw > 0 ? annualNetWan / powerMw : 0,
    capexWan,
    paybackYears,
    capacitySharePct: grossPositive > 0 ? (Math.max(0, capacityIncomeYuan) / grossPositive) * 100 : 0,
  };
}
