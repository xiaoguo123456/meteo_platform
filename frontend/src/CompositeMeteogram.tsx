import { useEffect, useMemo, useState, type PointerEvent, type ReactNode } from 'react';
import {
  computeSeriesBounds,
  detectDayBoundaries,
  findCurrentHourIndex,
  formatAxisTick,
  formatAxisTime,
  formatMetricValue,
  formatTooltipTime,
  type CompositeSeries,
  type SeriesBounds,
} from './compositeMeteogramMath';

export type { CompositeSeries };

export interface CompositeMeteogramProps {
  title?: string;
  times: string[];
  series: CompositeSeries[];
  compact?: boolean;
  showNowLine?: boolean;
  headerExtra?: ReactNode;
}

export default function CompositeMeteogram({
  title,
  times,
  series,
  compact = false,
  showNowLine = true,
  headerExtra,
}: CompositeMeteogramProps) {
  const seriesKey = useMemo(() => series.map((s) => s.id).join('|'), [series]);
  const [hiddenIds, setHiddenIds] = useState<string[]>(() =>
    series.filter((s) => s.defaultHidden).map((s) => s.id),
  );
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  useEffect(() => {
    setHiddenIds(series.filter((s) => s.defaultHidden).map((s) => s.id));
    setHoverIdx(null);
  }, [seriesKey]);

  const visibleSeries = useMemo(
    () => series.filter((s) => !hiddenIds.includes(s.id)),
    [series, hiddenIds],
  );

  const toggleSeries = (id: string) => {
    setHiddenIds((prev) => {
      if (prev.includes(id)) return prev.filter((x) => x !== id);
      // 始终至少保留一条可见要素
      if (series.length - prev.length <= 1) return prev;
      return [...prev, id];
    });
  };

  const boundsById = useMemo(() => {
    const map = new Map<string, SeriesBounds>();
    for (const s of series) {
      map.set(
        s.id,
        computeSeriesBounds(s.values, { minZero: s.minZero, isBar: s.kind === 'bar' }),
      );
    }
    return map;
  }, [series]);

  const visibleLines = useMemo(() => visibleSeries.filter((s) => s.kind === 'line'), [visibleSeries]);
  const visibleBars = useMemo(() => visibleSeries.filter((s) => s.kind === 'bar'), [visibleSeries]);

  // 左轴展示主折线要素，右轴优先展示降水柱（若隐藏/无降水则展示次折线要素），避免多轴拥挤
  const leftAxisSeries = visibleLines[0] ?? visibleSeries[0] ?? null;
  const rightAxisSeries =
    visibleBars.find((s) => s.id !== leftAxisSeries?.id) ??
    visibleLines.find((s) => s.id !== leftAxisSeries?.id) ??
    null;

  const width = compact ? 500 : 840;
  const height = compact ? 196 : 254;
  const padL = compact ? 42 : 48;
  const padR = rightAxisSeries ? (compact ? 42 : 48) : 16;
  const padT = compact ? 20 : 22;
  const padB = compact ? 24 : 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const count = times.length;
  const xOf = (i: number) => (count <= 1 ? padL : padL + (i / (count - 1)) * plotW);
  const yOf = (sId: string, v: number) => {
    const b = boundsById.get(sId);
    if (!b) return padT + plotH;
    return padT + plotH - ((v - b.min) / (b.max - b.min || 1)) * plotH;
  };

  const xTickIndices = useMemo(() => {
    if (count <= 1) return [0];
    const target = Math.min(compact ? 4 : 6, count);
    const out: number[] = [];
    for (let i = 0; i < target; i++) {
      out.push(Math.round((i * (count - 1)) / (target - 1)));
    }
    return Array.from(new Set(out));
  }, [count, compact]);

  const dayBoundaries = useMemo(() => detectDayBoundaries(times), [times]);
  const nowIndex = useMemo(
    () => (showNowLine ? findCurrentHourIndex(times) : null),
    [times, showNowLine],
  );
  const hasNowLine = nowIndex !== null && nowIndex > 0 && nowIndex < count;

  const handlePointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (count === 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const relX = ((e.clientX - rect.left) / rect.width) * width;
    const norm = Math.max(0, Math.min(1, (relX - padL) / plotW));
    setHoverIdx(Math.round(norm * (count - 1)));
  };

  const leftBounds = leftAxisSeries ? boundsById.get(leftAxisSeries.id) ?? null : null;
  const rightBounds = rightAxisSeries ? boundsById.get(rightAxisSeries.id) ?? null : null;
  const tooltipLeftPct = hoverIdx !== null && count > 1 ? (hoverIdx / (count - 1)) * 100 : 0;

  return (
    <div className={compact ? 'composite-compact' : 'oa-chart-box'}>
      {(title || headerExtra || series.length > 0) && (
        <div className={compact ? 'composite-compact-head' : 'oa-chart-head'}>
          {title && (
            <div className="oa-chart-title">
              <span>{title}</span>
              {headerExtra}
            </div>
          )}
          <div className="oa-legend composite-legend">
            {series.map((s) => {
              const hidden = hiddenIds.includes(s.id);
              return (
                <button
                  key={s.id}
                  type="button"
                  className={`oa-legend-item composite-legend-btn ${hidden ? 'is-hidden' : ''}`}
                  aria-pressed={!hidden}
                  onClick={() => toggleSeries(s.id)}
                >
                  <span
                    className={s.kind === 'bar' ? 'composite-legend-bar' : 'oa-legend-dot'}
                    style={{ background: hidden ? '#C9CDD4' : s.color }}
                  />
                  <span>{s.label}</span>
                  {s.unit && <span className="composite-legend-unit">{s.unit}</span>}
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="oa-svg-wrap">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={title || '多要素综合气象趋势图'}
          style={{ width: '100%', height: 'auto', display: 'block', touchAction: 'none' }}
          onPointerMove={handlePointerMove}
          onPointerLeave={() => setHoverIdx(null)}
        >
          {/* 左/右轴单位标签 */}
          {leftAxisSeries?.unit && (
            <text x={padL - 6} y={11} textAnchor="end" fontSize="10" fill={leftAxisSeries.color} opacity={0.85}>
              {leftAxisSeries.unit}
            </text>
          )}
          {rightAxisSeries?.unit && (
            <text
              x={width - padR + 6}
              y={11}
              textAnchor="start"
              fontSize="10"
              fill={rightAxisSeries.color}
              opacity={0.85}
            >
              {rightAxisSeries.unit}
            </text>
          )}

          {/* 水平参考网格线与左/右 Y 轴刻度 */}
          {[0, 1, 2, 3, 4].map((idx) => {
            const y = padT + plotH - (idx / 4) * plotH;
            const lv = leftBounds ? leftBounds.ticks[idx] : null;
            const rv = rightBounds ? rightBounds.ticks[idx] : null;
            return (
              <g key={idx}>
                <line x1={padL} y1={y} x2={width - padR} y2={y} stroke="#F2F3F5" strokeWidth={1} />
                {lv !== null && (
                  <text
                    x={padL - 6}
                    y={y + 3.5}
                    textAnchor="end"
                    fontSize="10.5"
                    fill={leftAxisSeries?.color || '#86909C'}
                    opacity={0.82}
                  >
                    {formatAxisTick(lv)}
                  </text>
                )}
                {rv !== null && rightAxisSeries && (
                  <text
                    x={width - padR + 6}
                    y={y + 3.5}
                    textAnchor="start"
                    fontSize="10.5"
                    fill={rightAxisSeries.color}
                    opacity={0.82}
                  >
                    {formatAxisTick(rv)}
                  </text>
                )}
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
                opacity={0.76}
              />
              <line
                x1={xOf(nowIndex)}
                y1={padT}
                x2={xOf(nowIndex)}
                y2={height - padB}
                stroke="#165DFF"
                strokeWidth={1.25}
                strokeDasharray="3 3"
                opacity={0.9}
              />
              <text
                x={Math.min(width - padR - 14, Math.max(padL + 14, xOf(nowIndex)))}
                y={padT - 5}
                textAnchor="middle"
                fontSize="10"
                fontWeight="600"
                fill="#165DFF"
              >
                当前
              </text>
            </g>
          )}

          {/* 跨日 00:00 分隔虚线 */}
          {dayBoundaries.map((idx) => (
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

          {/* 柱状要素（降水）绘制在底层 */}
          {visibleBars.map((s) => {
            const barW = Math.max(2, Math.min(12, (plotW / Math.max(1, count)) * 0.66));
            const baseY = padT + plotH;
            return (
              <g key={s.id}>
                {s.values.map((v, i) => {
                  if (v === null || !Number.isFinite(v) || v <= 0) return null;
                  const y = yOf(s.id, v);
                  const h = Math.max(1.5, baseY - y);
                  const active = hoverIdx === i;
                  return (
                    <rect
                      key={i}
                      x={xOf(i) - barW / 2}
                      y={y}
                      width={barW}
                      height={h}
                      rx={1.5}
                      fill={s.color}
                      opacity={active ? 0.72 : 0.32}
                    />
                  );
                })}
              </g>
            );
          })}

          {/* 折线要素绘制在顶层 */}
          {visibleLines.map((s) => {
            let d = '';
            let started = false;
            s.values.forEach((v, i) => {
              if (v === null || !Number.isFinite(v)) {
                started = false;
                return;
              }
              const x = xOf(i).toFixed(1);
              const y = yOf(s.id, v).toFixed(1);
              d += started ? ` L ${x} ${y}` : ` M ${x} ${y}`;
              started = true;
            });
            return (
              <path
                key={s.id}
                d={d}
                fill="none"
                stroke={s.color}
                strokeWidth={compact ? 1.75 : 2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            );
          })}

          {/* X 轴时间刻度 */}
          {xTickIndices.map((idx) => (
            <text
              key={idx}
              x={xOf(idx)}
              y={height - 6}
              textAnchor={idx === 0 ? 'start' : idx === count - 1 ? 'end' : 'middle'}
              fontSize={compact ? '10' : '10.5'}
              fill="#86909C"
            >
              {formatAxisTime(times[idx] || '', compact)}
            </text>
          ))}

          {/* 悬浮十字准星与数据节点 */}
          {hoverIdx !== null && hoverIdx < count && (
            <g>
              <line
                x1={xOf(hoverIdx)}
                y1={padT}
                x2={xOf(hoverIdx)}
                y2={height - padB}
                stroke="#86909C"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
              {visibleLines.map((s) => {
                const v = s.values[hoverIdx];
                if (v === null || v === undefined || !Number.isFinite(v)) return null;
                return (
                  <circle
                    key={s.id}
                    cx={xOf(hoverIdx)}
                    cy={yOf(s.id, v)}
                    r={compact ? 3.5 : 4}
                    fill={s.color}
                    stroke="#FFFFFF"
                    strokeWidth={1.6}
                  />
                );
              })}
            </g>
          )}
        </svg>

        {!compact && hoverIdx !== null && hoverIdx < count && (
          <div
            className="oa-tooltip"
            style={
              tooltipLeftPct > 65
                ? { right: `${Math.max(2, 100 - tooltipLeftPct + 2)}%` }
                : { left: `${Math.min(70, tooltipLeftPct + 2)}%` }
            }
          >
            <div className="oa-tooltip-time oa-num">{formatTooltipTime(times[hoverIdx] || '')}</div>
            {visibleSeries.map((s) => {
              const v = s.values[hoverIdx];
              const digits = s.digits ?? (s.kind === 'bar' ? 2 : 1);
              return (
                <div key={s.id} className="oa-tooltip-row">
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <span
                      className={s.kind === 'bar' ? 'composite-legend-bar' : 'oa-legend-dot'}
                      style={{ background: s.color }}
                    />
                    {s.label}
                  </span>
                  <strong className="oa-num">
                    {formatMetricValue(v, digits)}
                    {v !== null && v !== undefined && Number.isFinite(v) && s.unit ? ` ${s.unit}` : ''}
                  </strong>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {compact && (
        <div className="composite-compact-readout">
          {hoverIdx !== null && hoverIdx < count ? (
            <>
              <span className="composite-readout-time">{formatTooltipTime(times[hoverIdx] || '')}</span>
              <span className="composite-readout-vals">
                {visibleSeries.map((s) => {
                  const v = s.values[hoverIdx];
                  const digits = s.digits ?? (s.kind === 'bar' ? 2 : 1);
                  return (
                    <span key={s.id} className="composite-readout-chip">
                      <i style={{ background: s.color }} />
                      {s.label}{' '}
                      <b>
                        {formatMetricValue(v, digits)}
                        {v !== null && v !== undefined && Number.isFinite(v) ? s.unit : ''}
                      </b>
                    </span>
                  );
                })}
              </span>
            </>
          ) : (
            <span className="composite-readout-idle">
              {times.length > 1
                ? `${formatAxisTime(times[0], true)} — ${formatAxisTime(times[times.length - 1], true)}`
                : ''}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
