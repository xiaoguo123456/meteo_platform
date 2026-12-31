import type { CSSProperties, PointerEvent, ReactNode } from 'react';
import './ui-primitives.css';

export type ChartFrameProps = {
  height?: number;
  ariaLabel: string;
  viewBox?: string;
  preserveAspectRatio?: string;
  leftAxis?: ReactNode;
  leftAxisWidth?: number;
  leftAxisPositioned?: boolean;
  rightAxis?: ReactNode;
  rightAxisWidth?: number;
  rightAxisPositioned?: boolean;
  axisGap?: number;
  xLabels?: ReactNode[];
  xAxis?: ReactNode;
  bordered?: boolean;
  topBar?: ReactNode;
  overlay?: ReactNode;
  className?: string;
  plotClassName?: string;
  svgClassName?: string;
  onPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
  onPointerDown?: (event: PointerEvent<HTMLDivElement>) => void;
  onPointerLeave?: () => void;
  children: ReactNode;
};

/**
 * 通用单/双轴 SVG 图表外壳：
 * - 通过 CSS Grid 显式行高 + overflow: hidden + 绝对定位 SVG 彻底杜绝 1:1 viewBox 撑爆容器；
 * - X 轴左右留白与 Y 轴宽度共享同一组 CSS 变量，切换双轴/单轴时自动对齐；
 * - 可选 topBar 固定最小高度，悬停读数出现时图表不抖动。
 */
export default function ChartFrame({
  height = 176,
  ariaLabel,
  viewBox = '0 0 100 100',
  preserveAspectRatio = 'none',
  leftAxis,
  leftAxisWidth = 34,
  leftAxisPositioned = false,
  rightAxis,
  rightAxisWidth = 38,
  rightAxisPositioned = false,
  axisGap = 6,
  xLabels,
  xAxis,
  bordered = false,
  topBar,
  overlay,
  className,
  plotClassName,
  svgClassName,
  onPointerMove,
  onPointerDown,
  onPointerLeave,
  children,
}: ChartFrameProps) {
  const hasLeft = leftAxis != null && leftAxis !== false;
  const hasRight = rightAxis != null && rightAxis !== false;
  const gridAxisClass =
    hasLeft && hasRight
      ? 'dual-axis'
      : hasLeft
        ? 'left-axis'
        : hasRight
          ? 'right-axis'
          : 'no-axis';

  const frameStyle = {
    '--qc-chart-h': `${height}px`,
    '--qc-axis-gap': `${axisGap}px`,
    '--qc-left-axis-w': `${leftAxisWidth}px`,
    '--qc-right-axis-w': `${rightAxisWidth}px`,
    '--qc-x-pad-l': `${hasLeft ? leftAxisWidth + axisGap : 0}px`,
    '--qc-x-pad-r': `${hasRight ? rightAxisWidth + axisGap : 0}px`,
  } as CSSProperties;

  return (
    <div className={`qc-chart-frame${className ? ` ${className}` : ''}`} style={frameStyle}>
      {topBar != null && <div className="qc-chart-topbar">{topBar}</div>}
      <div className={`qc-chart-grid ${gridAxisClass}`}>
        {hasLeft && (
          <div className={`qc-chart-axis-y left${leftAxisPositioned ? ' positioned' : ''}`}>
            {leftAxis}
          </div>
        )}
        <div
          className={`qc-chart-plot${bordered ? ' bordered' : ''}${plotClassName ? ` ${plotClassName}` : ''}`}
          onPointerMove={onPointerMove}
          onPointerDown={onPointerDown}
          onPointerLeave={onPointerLeave}
        >
          <svg
            className={svgClassName}
            viewBox={viewBox}
            preserveAspectRatio={preserveAspectRatio}
            aria-label={ariaLabel}
          >
            {children}
          </svg>
          {overlay}
        </div>
        {hasRight && (
          <div className={`qc-chart-axis-y right${rightAxisPositioned ? ' positioned' : ''}`}>
            {rightAxis}
          </div>
        )}
      </div>
      {xAxis != null ? (
        xAxis
      ) : xLabels && xLabels.length > 0 ? (
        <div className="qc-chart-x-axis">
          {xLabels.map((label, idx) => (
            <span key={idx}>{label}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
