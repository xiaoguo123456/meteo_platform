import type { DispatchCorridor } from './GridDispatchPanel';

export const HIGH_LOADING_PCT = 90;

/** 按实际送端匹配有效限额。旧快照缺少反向容量时，不拿正向容量代替。 */
export function corridorAt(c: DispatchCorridor, index: number) {
  const flow = c.hourly_gw[index];
  const reverse = flow < 0;
  const cap = reverse ? c.eff_rev_cap_gw : c.eff_cap_gw;
  const reported = c.hourly_loading_pct?.[index];
  // 与后端统一到百分数小数点后两位，避免 5.85 / 6.5 得到 89.99999999999999%。
  const loading = !Number.isFinite(flow) ? null
    : reported != null && Number.isFinite(reported) ? reported
    : cap && cap > 0 ? Math.round(Math.abs(flow) / cap * 10000) / 100 : null;
  return {
    flow, cap, loading,
    high: loading != null && loading >= HIGH_LOADING_PCT,
    sender: reverse ? c.to_node : c.from_node,
    receiver: reverse ? c.from_node : c.to_node,
    from: reverse ? c.to_name : c.from_name,
    to: reverse ? c.from_name : c.to_name,
    region: reverse ? c.to_region : c.from_region,
  };
}
