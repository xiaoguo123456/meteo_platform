import { useMemo, useState } from 'react';

export interface ChartSeries {
  id: string;
  label: string;
  color: string;
  values: (number | null)[];
}

interface Props {
  title: string;
  unit: string;
  times: string[];
  series: ChartSeries[];
  barMode?: boolean;
  minZero?: boolean;
  nowIndex?: number | null;
}

const COLORS = ['#165DFF', '#00B42A', '#FF7D00', '#722ED1', '#F53F3F', '#0FC6C2'];

export function seriesColor(idx: number): string {
  return COLORS[idx % COLORS.length];
}

function fmtShortTime(iso: string): string {
  // 2026-12-12T08:00 -> 12-12 08:00
  if (!iso) return '';
  return iso.replace('T', ' ').slice(5, 16);
}

export default function OpenApiChart({ title, unit, times, series, barMode = false, minZero = false, nowIndex = null }: Props) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [hiddenIds, setHiddenIds] = useState<string[]>([]);

  const visibleSeries = useMemo(
    () => series.filter((s) => !hiddenIds.includes(s.id)),
    [series, hiddenIds],
  );

  const toggleSeries = (id: string) => {
    setHiddenIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : prev.length < series.length - 1 ? [...prev, id] : prev,
    );
  };

  const width = 820;
  const height = 220;
  const padL = 50;
  const padR = 16;
  const padT = 14;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const { minVal, maxVal, ticks } = useMemo(() => {
    let mn = Infinity;
    let mx = -Infinity;
    for (const s of visibleSeries) {
      for (const v of s.values) {
        if (v !== null && Number.isFinite(v)) {
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        }
      }
    }
    if (!Number.isFinite(mn) || !Number.isFinite(mx)) {
      return { minVal: 0, maxVal: 10, ticks: [0, 2.5, 5, 7.5, 10] };
    }
    const floorZero = (barMode || minZero) && mn >= 0;
    if (barMode && mn > 0) mn = 0;
    if (mx === mn) {
      mx = mn + 1;
      mn = floorZero ? 0 : Math.max(0, mn - 1);
    } else {
      const margin = (mx - mn) * 0.1;
      mx += margin;
      if (floorZero) {
        mn = Math.max(0, mn - margin);
      } else if (!barMode || mn < 0) {
        mn -= margin;
      }
    }
    const step = (mx - mn) / 4;
    return {
      minVal: mn,
      maxVal: mx,
      ticks: [mn, mn + step, mn + step * 2, mn + step * 3, mx],
    };
  }, [visibleSeries, barMode, minZero]);

  const count = times.length;
  const xOf = (i: number) => (count <= 1 ? padL : padL + (i / (count - 1)) * plotW);
  const yOf = (v: number) => padT + plotH - ((v - minVal) / (maxVal - minVal || 1)) * plotH;

  const xTickIndices = useMemo(() => {
    if (count <= 1) return [0];
    const target = Math.min(6, count);
    const out: number[] = [];
    for (let i = 0; i < target; i++) {
      out.push(Math.round((i * (count - 1)) / (target - 1)));
    }
    return Array.from(new Set(out));
  }, [count]);

  const dayBoundaryIndices = useMemo(() => {
    const out: number[] = [];
    for (let i = 1; i < count; i++) {
      const t = times[i] || '';
      if (t.endsWith('T00:00') || t.endsWith(' 00:00')) out.push(i);
    }
    return out;
  }, [times, count]);

  const hasNowLine = nowIndex !== null && nowIndex > 0 && nowIndex < count;

  const handleMouseMove = (e: React.MouseEvent<SVGSVGElement>) => {
    if (count === 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = ((e.clientX - rect.left) / rect.width) * width;
    const norm = Math.max(0, Math.min(1, (relX - padL) / plotW));
    setHoverIdx(Math.round(norm * (count - 1)));
  };

  const tooltipLeftPct = hoverIdx !== null && count > 1 ? (hoverIdx / (count - 1)) * 100 : 0;

  return (
    <div className="oa-chart-box">
      <div className="oa-chart-head">
        <div className="oa-chart-title">
          <span>{title}</span>
          {unit && <span className="oa-chart-unit">单位：{unit}</span>}
        </div>
        <div className="oa-legend">
          {series.map((s) => {
            const hidden = hiddenIds.includes(s.id);
            return (
              <button
                key={s.id}
                type="button"
                className="oa-legend-item"
                onClick={() => toggleSeries(s.id)}
                title={hidden ? '点击显示该模型' : '点击隐藏该模型'}
                style={{
                  border: 'none',
                  background: 'transparent',
                  padding: 0,
                  cursor: 'pointer',
                  color: hidden ? '#C9CDD4' : '#4E5969',
                  textDecoration: hidden ? 'line-through' : 'none',
                  fontSize: 12,
                }}
              >
                <span className="oa-legend-dot" style={{ background: hidden ? '#C9CDD4' : s.color }} />
                <span>{s.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="oa-svg-wrap">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          style={{ width: '100%', height: 'auto', display: 'block' }}
          onMouseMove={handleMouseMove}
          onMouseLeave={() => setHoverIdx(null)}
        >
          {/* 水平网格线与 Y 轴刻度 */}
          {ticks.map((tk, idx) => {
            const y = yOf(tk);
            return (
              <g key={idx}>
                <line x1={padL} y1={y} x2={width - padR} y2={y} stroke="#F2F3F5" strokeWidth={1} />
                <text x={padL - 8} y={y + 4} textAnchor="end" fontSize="11" fill="#86909C">
                  {Math.abs(tk) >= 100 ? Math.round(tk) : tk.toFixed(1)}
                </text>
              </g>
            );
          })}

          {/* 过去时段淡底与当前时刻竖线 */}
          {hasNowLine && nowIndex !== null && (
            <g>
              <rect
                x={padL}
                y={padT}
                width={Math.max(0, xOf(nowIndex) - padL)}
                height={plotH}
                fill="#F7F8FA"
                opacity={0.72}
              />
              <line
                x1={xOf(nowIndex)}
                y1={padT}
                x2={xOf(nowIndex)}
                y2={height - padB}
                stroke="#165DFF"
                strokeWidth={1.25}
                strokeDasharray="3 3"
                opacity={0.85}
              />
              <text
                x={Math.min(width - padR - 14, Math.max(padL + 14, xOf(nowIndex)))}
                y={padT + 10}
                textAnchor="middle"
                fontSize="10"
                fontWeight="600"
                fill="#165DFF"
              >
                当前
              </text>
            </g>
          )}

          {/* 按日 00:00 垂直淡虚线分隔 */}
          {dayBoundaryIndices.map((idx) => (
            <line
              key={`day-${idx}`}
              x1={xOf(idx)}
              y1={padT}
              x2={xOf(idx)}
              y2={height - padB}
              stroke="#E5E6EB"
              strokeWidth={1}
              strokeDasharray="2 3"
            />
          ))}

          {/* X 轴时间刻度 */}
          {xTickIndices.map((idx) => (
            <text
              key={idx}
              x={xOf(idx)}
              y={height - 6}
              textAnchor={idx === 0 ? 'start' : idx === count - 1 ? 'end' : 'middle'}
              fontSize="11"
              fill="#86909C"
            >
              {fmtShortTime(times[idx] || '')}
            </text>
          ))}

          {/* 数据系列 */}
          {visibleSeries.map((s) => {
            if (barMode && visibleSeries.length === 1) {
              const barW = Math.max(2, (plotW / Math.max(1, count)) * 0.68);
              const baseY = yOf(0);
              return (
                <g key={s.id}>
                  {s.values.map((v, i) => {
                    if (v === null || !Number.isFinite(v) || v <= 0) return null;
                    const y = yOf(v);
                    return (
                      <rect
                        key={i}
                        x={xOf(i) - barW / 2}
                        y={y}
                        width={barW}
                        height={Math.max(1, baseY - y)}
                        fill={s.color}
                        opacity={0.8}
                        rx={1.5}
                      />
                    );
                  })}
                </g>
              );
            }
            let d = '';
            let started = false;
            s.values.forEach((v, i) => {
              if (v === null || !Number.isFinite(v)) {
                started = false;
                return;
              }
              const x = xOf(i).toFixed(1);
              const y = yOf(v).toFixed(1);
              d += started ? ` L ${x} ${y}` : ` M ${x} ${y}`;
              started = true;
            });
            return (
              <path
                key={s.id}
                d={d}
                fill="none"
                stroke={s.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            );
          })}

          {/* 悬浮十字准星 */}
          {hoverIdx !== null && hoverIdx < count && (
            <g>
              <line
                x1={xOf(hoverIdx)}
                y1={padT}
                x2={xOf(hoverIdx)}
                y2={height - padB}
                stroke="#C9CDD4"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
              {visibleSeries.map((s) => {
                const v = s.values[hoverIdx];
                if (v === null || v === undefined || !Number.isFinite(v)) return null;
                return (
                  <circle
                    key={s.id}
                    cx={xOf(hoverIdx)}
                    cy={yOf(v)}
                    r={4}
                    fill={s.color}
                    stroke="#FFFFFF"
                    strokeWidth={1.8}
                  />
                );
              })}
            </g>
          )}
        </svg>

        {hoverIdx !== null && hoverIdx < count && (
          <div
            className="oa-tooltip"
            style={
              tooltipLeftPct > 65
                ? { right: `${Math.max(2, 100 - tooltipLeftPct + 2)}%` }
                : { left: `${Math.min(72, tooltipLeftPct + 2)}%` }
            }
          >
            <div className="oa-tooltip-time oa-num">{fmtShortTime(times[hoverIdx] || '')}</div>
            {visibleSeries.map((s) => {
              const v = s.values[hoverIdx];
              return (
                <div key={s.id} className="oa-tooltip-row">
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <span className="oa-legend-dot" style={{ background: s.color }} />
                    {s.label}
                  </span>
                  <strong className="oa-num">
                    {v !== null && v !== undefined && Number.isFinite(v) ? `${v.toFixed(1)} ${unit}` : '—'}
                  </strong>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
