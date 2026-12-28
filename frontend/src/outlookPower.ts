/** 态势页统一按 GW 展示，原始单位保留给曲线、地图分级和预警判断。 */
type Power = number | null | undefined;

function formatGw(value: number, digits: number) {
  if (!Number.isFinite(value)) return '—';
  // 小场站和低出力时段保留至少两位有效数字，避免非零值显示为 0.00。
  const size = Math.abs(value);
  if (size > 0 && size < 1) {
    const precision = Math.max(3, 1 - Math.floor(Math.log10(size)));
    return value.toFixed(Math.min(precision, 100)).replace(/0+$/, '').replace(/\.$/, '');
  }
  return value.toFixed(digits);
}

export const gwFromKw = (kw: Power, digits = 2) => kw == null ? '—' : formatGw(kw / 1_000_000, digits);
export const gwFromMw = (mw: Power) => mw == null ? '—' : formatGw(mw / 1_000, 2);

export function powerLabel(kw: Power, signed = false) {
  const text = gwFromKw(kw);
  if (text === '—') return text;
  return `${signed && kw != null && kw >= 0 ? '+' : ''}${text} GW`;
}
