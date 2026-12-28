import type { DispatchCorridor } from './GridDispatchPanel';

export const HIGH_LOADING_PCT = 90;
export const BUSY_LOADING_PCT = 70;
export const LOAD_COLORS = { normal: '#008362', busy: '#d8840b', high: '#dc4946', unknown: '#738296' };

export function loadColor(loading: number | null) {
  return loading == null ? LOAD_COLORS.unknown : loading >= HIGH_LOADING_PCT ? LOAD_COLORS.high :
    loading >= BUSY_LOADING_PCT ? LOAD_COLORS.busy : LOAD_COLORS.normal;
}

/** 按实际送端匹配有效限额。旧快照缺少反向容量时，不拿正向容量代替。 */
export function corridorAt(c: DispatchCorridor, index: number) {
  const flow = c.hourly_gw[index];
  const reverse = flow < 0;
  const op = c.operations?.find(r => r.index === index);
  const limit = reverse ? op?.reverse_gw : op?.forward_gw;
  const samples = reverse ? op?.reverse_samples : op?.forward_samples;
  const cap = limit ?? (reverse ? c.eff_rev_cap_gw : c.eff_cap_gw);
  const inactive = cap === 0 && flow === 0;
  const limitLabel = inactive ? (c.pending && limit == null ? '投运待核' : '方向停送') :
    limit == null ? '模型限额' : samples ? '历史估算' : '分时限额';
  const reported = c.hourly_loading_pct?.[index];
  // 与后端统一到百分数小数点后两位，避免 5.85 / 6.5 得到 89.99999999999999%。
  const loading = !Number.isFinite(flow) || inactive ? null
    : reported != null && Number.isFinite(reported) ? reported
    : cap && cap > 0 ? Math.round(Math.abs(flow) / cap * 10000) / 100 : null;
  return {
    flow, cap, loading, op, samples, limitLabel, inactive,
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
