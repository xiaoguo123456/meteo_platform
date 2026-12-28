import type { DispatchCorridor } from './GridDispatchPanel';

export const HIGH_LOADING_PCT = 90;
export const BUSY_LOADING_PCT = 70;
export const LOAD_COLORS = { normal: '#008362', busy: '#d8840b', high: '#dc4946', unknown: '#738296' };

export function loadColor(loading: number | null) {
  return loading == null ? LOAD_COLORS.unknown : loading >= HIGH_LOADING_PCT ? LOAD_COLORS.high :
    loading >= BUSY_LOADING_PCT ? LOAD_COLORS.busy : LOAD_COLORS.normal;
}

export const IMPACTS = {
  supply: { label: '保供', color: '#d14442', priority: 3 },
  renewable: { label: '消纳', color: '#d67510', priority: 2 },
  cost: { label: '调度成本', color: '#526ec0', priority: 1 },
  marginal: { label: '待复算', color: '#70859b', priority: 0 },
};

/** 当前同向边际约束至少获一半模式权重支持。电量是整窗独立重求的全国净变化。 */
function constraintImpact(c: DispatchCorridor, index: number) {
  const trial = c.impact;
  const shadow = trial?.hourly_shadow[index];
  if (!trial || shadow == null) return null;
  const support = trial.hourly_support?.[index] ?? (shadow > 0 ? 1 : 0);
  if (support < .5 || shadow <= 1e-6 || trial.objective_gain === 0) return null;
  const supply = trial.unserved_saved_mwh;
  const clean = trial.curtail_saved_mwh;
  const kind = supply == null || clean == null ? 'marginal' : supply >= 1 ? 'supply' :
    supply >= -0.001 && clean >= 1 ? 'renewable' : 'cost';
  const energy = kind === 'supply' ? supply : kind === 'renewable' ? clean : undefined;
  return { ...IMPACTS[kind], kind, energy, shadow, support };
}

/** 按实际送端匹配有效限额。旧快照缺少反向容量时，不拿正向容量代替。 */
export function corridorAt(c: DispatchCorridor, index: number) {
  const flow = c.hourly_gw[index];
  const reverse = flow < 0;
  const op = c.operations?.find(r => r.index === index);
  const limit = reverse ? op?.reverse_gw : op?.forward_gw;
  const samples = reverse ? op?.reverse_samples : op?.forward_samples;
  const base = reverse ? c.eff_rev_cap_gw : c.eff_cap_gw;
  const plan = (op?.plan_gw ?? 0) * (reverse ? -1 : 1);
  const cap = limit ?? (base && c.normal_cap_gw != null ? Math.max(base, plan) : base);
  const inactive = cap === 0 && flow === 0;
  const limitLabel = inactive ? (c.pending && limit == null ? '投运待核' : '方向停送') :
    limit == null ? (base && plan > base && c.normal_cap_gw != null ? '计划推算' : '模型限额') : samples ? '历史估算' : '分时限额';
  const reported = c.hourly_loading_pct?.[index];
  // 与后端统一到百分数小数点后两位，避免 5.85 / 6.5 得到 89.99999999999999%。
  const loading = !Number.isFinite(flow) || inactive ? null
    : reported != null && Number.isFinite(reported) ? reported
    : cap && cap > 0 ? Math.round(Math.abs(flow) / cap * 10000) / 100 : null;
  return {
    flow, cap, loading, op, samples, limitLabel, inactive,
    impact: loading != null && loading >= HIGH_LOADING_PCT && flow !== 0 ? constraintImpact(c, index) : null,
    remaining: cap == null || !Number.isFinite(flow) ? null : Math.max(0, cap - Math.abs(flow)),
    received: Math.abs(flow) * (1 - (c.loss_pct ?? 0) / 100),
    high: loading != null && loading >= HIGH_LOADING_PCT,
    sender: reverse ? c.to_node : c.from_node,
    receiver: reverse ? c.from_node : c.to_node,
    from: reverse ? c.to_name : c.from_name,
    to: reverse ? c.from_name : c.to_name,
    region: reverse ? c.to_region : c.from_region,
  };
}
