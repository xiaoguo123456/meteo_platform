/**
 * 全站统一的省间/节点净送受与有符号差值格式化工具。
 * 后端统一口径：> 0 表示净送出，< 0 表示净受入，≈ 0 表示送受平衡。
 * 前端展示有方向语义的净送受时一律采用「方向词 + 非负数值」，不混用 +/- 号，且消除 -0.0。
 */

export type ExchangeDirection = 'export' | 'import' | 'balanced';

/** 按展示精度归零，避免 -0.0 / +0.0 */
export function normalizeZero(v: number, digits = 1): number {
  const threshold = 0.5 * 10 ** -digits;
  return Math.abs(v) < threshold ? 0 : v;
}

export function exchangeDirection(v: number | null | undefined, digits = 2): ExchangeDirection {
  if (v == null || !Number.isFinite(v)) return 'balanced';
  const clean = normalizeZero(v, digits);
  return clean > 0 ? 'export' : clean < 0 ? 'import' : 'balanced';
}

export function exchangeDirectionLabel(
  v: number | null | undefined,
  opts?: { digits?: number; compact?: boolean; zeroLabel?: string },
): string {
  const dir = exchangeDirection(v, opts?.digits ?? 2);
  if (dir === 'export') return opts?.compact ? '送' : '净送出';
  if (dir === 'import') return opts?.compact ? '受' : '净受入';
  return opts?.zeroLabel ?? (opts?.compact ? '平衡' : '送受平衡');
}

/** 格式化功率型净送受：如「净受入 26.40 GW」「净送出 12.30 GW」「送受平衡」 */
export function formatNetExchangeGw(
  v: number | null | undefined,
  digits = 2,
  opts?: { compact?: boolean; showUnit?: boolean; zeroLabel?: string; tight?: boolean },
): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const clean = normalizeZero(v, digits);
  if (clean === 0) return opts?.zeroLabel ?? (opts?.compact ? '平衡' : '送受平衡');
  const prefix = clean > 0 ? (opts?.compact ? '送' : '净送出') : opts?.compact ? '受' : '净受入';
  const sep = opts?.tight ? '' : ' ';
  const unit = opts?.showUnit === false ? '' : ' GW';
  return `${prefix}${sep}${Math.abs(clean).toFixed(digits)}${unit}`;
}

/** 格式化电量型净送受：如「净受入 651.0 GWh」「净受入 1.85 TWh」「受 651G」「送受平衡」 */
export function formatNetExchangeGwh(
  v: number | null | undefined,
  opts?: { digits?: number; compact?: boolean; autoTwh?: boolean; shortUnit?: boolean; zeroLabel?: string },
): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const digits = opts?.digits ?? 1;
  const clean = normalizeZero(v, digits);
  if (clean === 0) return opts?.zeroLabel ?? (opts?.compact ? '平衡' : '送受平衡');
  const prefix = clean > 0 ? (opts?.compact ? '送' : '净送出') : opts?.compact ? '受' : '净受入';
  const abs = Math.abs(clean);
  if (opts?.autoTwh && abs >= 1000) {
    const unit = opts?.shortUnit ? 'T' : ' TWh';
    return `${prefix} ${(abs / 1000).toFixed(2)}${unit}`;
  }
  const unit = opts?.shortUnit ? 'G' : ' GWh';
  return `${prefix} ${abs.toFixed(digits)}${unit}`;
}

/** 格式化纯带符号数值（无方向词的偏差/价差/相关性），自动消除 +0 / -0 */
export function formatSignedNumber(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const clean = normalizeZero(v, digits);
  return `${clean > 0 ? '+' : ''}${clean.toFixed(digits)}`;
}
