import type { ReactNode } from 'react';
import './ui-primitives.css';

export type CardHeaderProps = {
  kicker?: string;
  title: ReactNode;
  as?: 'h2' | 'h3';
  badge?: ReactNode;
  actions?: ReactNode;
  meta?: ReactNode;
  className?: string;
  marginBottom?: number;
};

/**
 * 通用卡片头部原语：自带统一的标题排版、响应式换行与默认 16px 底部留白，
 * 避免新卡片因遗漏间距而与下方 KPI/图表区域贴边碰撞。
 */
export default function CardHeader({
  kicker,
  title,
  as = 'h2',
  badge,
  actions,
  meta,
  className,
  marginBottom,
}: CardHeaderProps) {
  const Heading = as;
  return (
    <div
      className={`qc-card-head${className ? ` ${className}` : ''}`}
      style={marginBottom != null ? { marginBottom } : undefined}
    >
      <div className="qc-card-head-left">
        {kicker && <span className="qc-card-kicker">{kicker}</span>}
        <div className="qc-card-title-row">
          <Heading className="qc-card-title">{title}</Heading>
          {badge}
        </div>
      </div>
      {actions != null ? (
        <div className="qc-card-actions">{actions}</div>
      ) : meta != null ? (
        <span className="qc-card-meta">{meta}</span>
      ) : null}
    </div>
  );
}
