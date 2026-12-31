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
  hourly_action: { hour: number; action: 'charge' | 'discharge' | 'mixed' | 'idle'; charge_mwh: number; discharge_mwh: number }[];
};

export type AnalogDayItem = {
  date: string;
  weekday: string;
  is_rest_day: boolean;
  similarity_pct: number;
  tags: string[];
  da_hourly: number[];
  rt_hourly: number[] | null;
  da_avg: number;
  da_min: number;
  da_max: number;
  da_spread: number;
  dart_avg: number | null;
};

export type ProvinceForecastItem = {
  area_code: string;
  name: string;
  region: string;
  target_date: string;
  calibration_mode: string;
  price_available?: boolean;
  train_price_days: number;
  train_paired_days: number;
  p_floor: number | null;
  p_cap: number | null;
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
  } | null;
  hourly: ForecastHourRow[];
  storage_plan: {
    power_mw: number;
    capacity_mwh: number;
    round_trip_eff: number;
    degradation_cost: number;
    recommended_mode: 'one_cycle' | 'two_cycle' | 'hold';
    stress_mode?: 'one_cycle' | 'two_cycle' | 'hold';
    recommendation: string;
    confidence: 'high' | 'medium' | 'low';
    one_cycle: StorageCyclePlan | null;
    two_cycle: StorageCyclePlan | null;
  };
  analog_days?: AnalogDayItem[];
  analog_pool_days?: number;
};

export type ForecastFocus = {
  model: 'ensemble' | 'ifs' | 'aifs' | 'gfs' | 'grapes';
  date: string;
  area: string;
  stress: boolean;
};

export type SpotForecastResponse = {
  dispatch_generated_at?: string;
  dispatch_engine_version?: string;
  dispatch_limit_version?: string;
  dispatch_catalog_version?: string;
  generated_at: string;
  target_date: string;
  model: string;
  ensemble_meta?: {
    available_models: string[];
    model_count: number;
    weights: Record<string, number>;
    hourly_weights?: Record<string, number>[];
    weight_source: string;
    evaluated_days: number;
    source_times?: Record<string, string>;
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

type PricedProvince = ProvinceForecastItem & {
  summary: NonNullable<ProvinceForecastItem['summary']>;
};

/** 旧版接口在零样本时会返回占位曲线，不能用曲线是否非空判断可用性。 */
export function hasPriceHistory(p?: ProvinceForecastItem | null): p is PricedProvince {
  return !!p && p.price_available !== false && p.train_price_days > 0
    && p.calibration_mode !== 'no_price_history' && p.summary != null;
}

/** 无历史区保留空报价。已发布的报价必须是同一交易日的完整有序曲线。 */
export function validateForecast(data: SpotForecastResponse) {
  if (!Array.isArray(data.provinces) || !data.provinces.length || data.provinces.length !== data.province_count) return '交易区数据不完整';
  const areas = new Set<string>();
  for (const p of data.provinces) {
    if (!p?.area_code || areas.has(p.area_code)) return '交易区缺失或重复';
    if (p.target_date !== data.target_date) return '交易日期不一致';
    areas.add(p.area_code);
    if (p.price_available === false || p.train_price_days === 0 || p.calibration_mode === 'no_price_history') continue;
    if (!hasPriceHistory(p) || !p.storage_plan || !Array.isArray(p.hourly) || p.hourly.length !== 24 ||
        p.hourly.some((h, i) => h?.hour !== i || ![h.p10, h.p50, h.p90].every(Number.isFinite) ||
          h.p10 > h.p50 || h.p50 > h.p90)) return '日前价格曲线缺失或错位';
  }
  return '';
}

export function storagePlan(p?: ProvinceForecastItem | null, stress = false) {
  if (!hasPriceHistory(p)) return null;
  const plan = p.storage_plan;
  const mode = stress ? plan.stress_mode ?? plan.recommended_mode : plan.recommended_mode;
  if (mode === 'hold') return null;
  const candidate = plan[mode];
  if (!candidate || (stress && !(candidate.conservative_yuan > 0))) return null;
  return candidate;
}

export type CycleMode = 'auto' | 'stress' | 'one_cycle' | 'two_cycle';

/** 手动对比循环上限时，排行、图表与当前交易区使用同一方案。 */
export function planForMode(item: ProvinceForecastItem, mode: CycleMode) {
  if (!hasPriceHistory(item)) return null;
  if (mode === 'one_cycle' || mode === 'two_cycle') return item.storage_plan[mode];
  return storagePlan(item, mode === 'stress');
}

export function rankPlans(items: ProvinceForecastItem[], mode: CycleMode) {
  const rows = items.filter(hasPriceHistory).map(item => ({ item, plan: planForMode(item, mode) }));
  const field = mode === 'stress' ? 'conservative_yuan' : 'net_revenue_yuan';
  return rows.sort((a, b) => a.plan && b.plan ? b.plan[field] - a.plan[field] : a.plan ? -1 : b.plan ? 1 : 0);
}
