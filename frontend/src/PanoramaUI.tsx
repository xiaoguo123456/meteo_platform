import { useId, type ReactNode } from 'react';
import CustomSelect from './CustomSelect';
import type { DispatchSeriesPoint } from './GridDispatchPanel';
import { numberText } from './panoramaInsights';
import { formatCstClock } from './energyPanoramaUtils';

const icons = {
  before: 'M5 5v14M18 6l-9 6 9 6z',
  after: 'M19 5v14M6 6l9 6-9 6z',
  tune: 'M3 7H7M12 7H21M3 17H12M17 17H21M7 7a2.5 2.5 0 1 1 5 0a2.5 2.5 0 1 1-5 0M12 17a2.5 2.5 0 1 1 5 0a2.5 2.5 0 1 1-5 0',
  show: 'M3 4H21V16H3ZM12 16v4M8 21l4-3 4 3M10 8l4 2-4 2Z',
  search: 'M17.2 10.4a6.9 6.9 0 1 1-13.8 0 6.9 6.9 0 0 1 13.8 0ZM15.3 15.4 21 21',
  focus: 'M3 8V4h5M16 4h5v4M21 16v4h-5M8 20H3v-4M5 12h4l2-4 3 8 2-4h3',
  exit: 'M8 3v5H3M21 8h-5V3M16 21v-5h5M3 16h5v5',
  home: 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM12 1v5M23 12h-5M12 23v-5M1 12h5M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  down: 'M5 9l7 7 7-7',
  next: 'M9 5l7 7-7 7',
  prev: 'M15 5l-7 7 7 7',
  upRight: 'M6 18 18 6M6 6h12v12',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  play: 'M6 3L21 12 6 21Z',
  pause: 'M5 3H10V21H5ZM14 3H19V21H14Z',
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  close: 'M6 6l12 12M18 6 6 18',
  sync: 'M20 11a8 8 0 0 0-14-4L4 9m0-6v6h6m-6 4a8 8 0 0 0 14 4l2-2m0 6v-6h-6',
  models: 'M12 3 2 8l10 5 10-5-10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  verify: 'M4 3v17h17M8 15l4-5 3 2 6-8m-5 0h5v5',
  exchange: 'M3 8h17l-5-5m6 13H4l5 5',
  corridor: 'm5 21 5-17h4l5 17M6 17l10-6M18 17 8 11M4 11h16M6 7h12m-15 4v2m18-2v2M6 7v1m12-1v1',
  renewable: 'M5 18C2 8 12 5 21 4c-1 9-4 17-14 15m-4 2 11-10',
  price: 'M4 5h16v14H4ZM9 8l3 4 3-4m-6 4h6m-6 3h6m-3-3v5',
  assets: 'M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 0 1 14 0Zm-4 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  weather: 'M6 19a4 4 0 0 1-.5-8A6.5 6.5 0 0 1 18 9a5 5 0 1 1 0 10Z',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-9-5v5l4 2',
  moon: 'M21 14a9 9 0 1 1-11-11 9 9 0 0 0 11 11Z',
  alert: 'M2 20 12 3l10 17ZM12 10v4m0 3v.1',
  peak: 'M2 18h4l4-13 4 13 3-7 3 7h2',
  line: 'M2 15c7 0 13-7 20-7m-6-2 6 2-4 5',
  list: 'M4 6h2m4 0h10M4 12h2m4 0h10M4 18h2m4 0h10',
};

export function Icon({ name, size = 17 }: { name: keyof typeof icons; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill={name === 'play' || name === 'pause' ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>;
}

export function StateMessage({ children, retry }: { children: ReactNode; retry?: () => void }) {
  return <div className="ep-state" role="status">{children}{retry && <button className="ep-btn" onClick={retry}><Icon name="sync" size={15}/>重试</button>}</div>;
}

export function Options<T extends string>({ choices, value, onChange, label }: {
  choices: Record<T, string>; value: T; onChange: (v: T) => void; label: string;
}) {
  return <div className="ep-options" role="group" aria-label={label}>
    {(Object.keys(choices) as T[]).map(k => <button key={k} aria-pressed={value === k} onClick={() => onChange(k)}>{choices[k]}</button>)}
  </div>;
}

export type Trend = 'load' | 'windSolar' | 'util' | 'high' | 'curtail' | 'spread';
const defaults: Record<Trend, string> = {
  load: '全国负荷', windSolar: '风光出力', util: '风光消纳率', high: '高载通道', curtail: '弃风弃光', spread: '最大价差',
};
const colors: Record<Trend, string> = {
  load: '#2f6bff', windSolar: '#00a995', util: '#168a95', high: '#ec8a36', curtail: '#cc6809', spread: '#416cf2',
};
const units: Record<Trend, string> = { load: 'GW', windSolar: 'GW', util: '%', high: '条', curtail: 'GW', spread: '元/MWh' };

export function NationalMetrics({ impactMode, point, count, total, onTrend }: {
  impactMode?: boolean; point: DispatchSeriesPoint; count: number | null; total: number; onTrend: (value: Trend) => void;
}) {
  const trends = impactMode ? { ...defaults, high: '输电瓶颈' } : defaults;
  const values: [Trend, number | null][] = [
    ['load', point.load_gw], ['windSolar', point.re_actual_gw], ['util', point.re_avail_gw ? point.util_pct : null], ['high', count],
  ];
  return <section className="ep-summary" aria-label="全国概况">
    {values.map(([key, value]) => <button className="ep-stat" key={key} onClick={() => onTrend(key)} title={'查看' + trends[key] + '趋势'}>
      <span>{trends[key]}</span>
      <strong>{numberText(value, key === 'high' ? 0 : 1)}{key === 'high' && <i>/ {total}</i>}<em>{units[key]}</em></strong>
    </button>)}
  </section>;
}

// 单调插值只平滑已有相邻小时，不跨越缺测时段，也不引入虚假的峰值。
function curveSegments(values: (number | null)[]) {
  const nums = values.filter((v): v is number => v != null);
  const lo = Math.min(...nums), hi = Math.max(...nums);
  const min = lo > 94 && hi <= 100 ? 94 : lo;
  const span = hi - min || 1, step = 1200 / Math.max(1, values.length - 1);
  const ys = values.map(v => v == null ? null : 54 - (v - min) / span * 51);
  const tangent = ys.map((v, i) => {
    if (v == null) return 0;
    const a = v - (ys[i - 1] ?? v), b = (ys[i + 1] ?? v) - v;
    if (ys[i - 1] == null) return b;
    if (ys[i + 1] == null) return a;
    return a * b <= 0 ? 0 : 2 * a * b / (a + b);
  });
  const parts: { line: string; area: string }[] = [];
  let line = '', from = 0;
  ys.forEach((y, i) => {
    if (y == null) return;
    const x = step * i, prev = ys[i - 1];
    if (prev == null) {
      from = x;
      line = 'M' + x + ' ' + y;
    } else {
      line += 'C' + [x - step * 2 / 3, prev + tangent[i - 1] / 3, x - step / 3, y - tangent[i] / 3, x, y].join(' ');
    }
    if (ys[i + 1] == null) parts.push({ line, area: line + 'V57H' + from + 'Z' });
  });
  return { parts, ys, step };
}

export function Timeline({ impactMode, series, high, spreads, index, range, playing, trend, onTime, onPlay, onTrend }: {
  impactMode?: boolean; series: DispatchSeriesPoint[]; high: (number | null)[]; spreads?: (number | null)[]; index: number; range: [number, number];
  playing: boolean; trend: Trend; onTime: (i: number) => void; onPlay: () => void; onTrend: (value: Trend) => void;
}) {
  const id = useId();
  const trends = impactMode ? { ...defaults, high: '输电瓶颈' } : defaults;
  const [start, end] = range, at = index - start;
  const window = series.slice(start, end + 1);
  const values = window.map((p, i) => {
    if (trend === 'load') return p.load_gw;
    if (trend === 'spread') return spreads?.[i] ?? null;
    if (trend === 'high') return high[i + start];
    if (trend === 'util') return p.re_avail_gw > 0 ? p.util_pct : null;
    if (trend === 'curtail') return p.re_curtail_gw;
    return p.re_actual_gw;
  });
  const { parts, ys, step } = curveSegments(values);
  const current = values[at], color = colors[trend];
  const clock = formatCstClock(series[index].time);
  const ticks = window.map((p, i) => ({ ...formatCstClock(p.time), i }))
    .filter(t => t.hourOfDay % 6 === 0 || (spreads && t.i === window.length - 1));
  const cursor = step * at;
  return <section className="ep-timeline" aria-label="推演时间轴">
    <div className="ep-player">
      <button aria-label="上一小时" disabled={index <= start} onClick={() => onTime(index - 1)}><Icon name="before" size={19}/></button>
      <button className="ep-play" aria-label={playing ? '暂停' : '播放'} onClick={onPlay} disabled={start === end}>
        <Icon name={playing ? 'pause' : 'play'} size={18}/>
      </button>
      <button aria-label="下一小时" disabled={index >= end} onClick={() => onTime(index + 1)}><Icon name="after" size={19}/></button>
    </div>
    <div className={'ep-trend' + (trend === 'spread' ? ' is-price' : '')}>
      <CustomSelect
        size="sm"
        variant="ghost"
        className="ep-trend-select"
        ariaLabel="全国趋势"
        searchable={false}
        menuMinWidth={144}
        value={trend}
        onChange={v => onTrend(v as Trend)}
        options={(Object.keys(trends) as Trend[])
          .filter(key => key !== 'spread' || spreads)
          .map(key => ({ value: key, label: trends[key], dotColor: colors[key] }))}
      />
      <strong>{numberText(current, trend === 'high' ? 0 : 1)}<small>{units[trend]}</small></strong>
    </div>
    <div className={'ep-plot' + (spreads ? ' is-day' : '')}>
      <svg viewBox="0 0 1200 57" preserveAspectRatio="none" aria-hidden="true">
        <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop stopColor={color} stopOpacity=".21"/><stop offset="1" stopColor={color} stopOpacity=".008"/>
        </linearGradient></defs>
        {ticks.map(t => t.hourOfDay === 0 && <path key={t.i} d={'M' + t.i * step + ' -2v60'} stroke="#e3eaf4" strokeDasharray="3 3"/>)}
        {parts.map(({ line, area }) => <g key={line}>
          <path fill={'url(#' + id + ')'} d={area}/>
          <path d={line} fill="none" stroke={color} strokeLinecap="round" strokeWidth="2" vectorEffect="non-scaling-stroke"/>
        </g>)}
        <path d={'M' + cursor + ' -2V57'} stroke={color} strokeOpacity=".45" strokeWidth="1.2"/>
      </svg>
      <div className="ep-ticks">{ticks.map(t => <span key={t.i} className={t.hourOfDay === 0 ? 'ep-day' : t.hourOfDay % 12 ? 'ep-minor-tick' : ''}
        style={{ left: t.i * step / 12 + '%' }}>{t.hourOfDay === 0 ? t.dateLabel : t.timeLabel}</span>)}</div>
      {ys[at] != null && <i className="ep-dot" style={{ left: cursor / 12 + '%', top: 'calc((100% - 21px) * ' + ys[at]! / 57 + ')',
        background: color, boxShadow: '0 0 0 4px ' + color + '21' }}/>}
      <input type="range" min={start} max={end} step={1} value={index} aria-label="选择推演时刻"
        aria-valuetext={clock.dateLabel + ' ' + clock.timeLabel} onChange={e => onTime(Number(e.target.value))}/>
    </div>
  </section>;
}

/** 分段绘制，任何缺时都断开。每张图只放一种量纲。 */
export function MiniCurve({ values, index, color = 'var(--ep-teal)', onTime }: {
  values: (number | undefined | null)[]; index: number; color?: string; onTime?: (i: number) => void;
}) {
  const nums = values.filter((v): v is number => v != null && Number.isFinite(v));
  if (!nums.length) return null;
  const low = Math.min(...nums, 0);
  const high = Math.max(...nums, 0);
  const x = (i: number) => i / Math.max(values.length - 1, 1) * 300;
  const y = (n: number) => 62 - (n - low) / (high - low || 1) * 58;
  const d = values.map((v, i) => v == null || !Number.isFinite(v) ? '' :
    (Number.isFinite(values[i - 1]) ? 'L' : 'M') + x(i) + ' ' + y(v)).join(' ');
  const current = values[index];
  return <div className="ep-mini">
    <svg viewBox="0 0 300 66" preserveAspectRatio="none">
      <path d={'M0 ' + y(0) + 'H300'} stroke="currentColor" opacity=".25"/>
      <path d={d} stroke={color} strokeWidth="1.9" vectorEffect="non-scaling-stroke" fill="none" strokeLinejoin="round"/>
      {index >= 0 && <path d={'M' + x(index) + ' 2V64'} stroke="currentColor" opacity=".5" strokeDasharray="3 3"/>}
      {current != null && Number.isFinite(current) && <circle cx={x(index)} cy={y(current)} r="3.5" fill={color}/>}
    </svg>
    {onTime && <input type="range" aria-label="在曲线上定位时刻" min={0} max={values.length - 1} value={index} onChange={e => onTime(Number(e.target.value))}/>}
  </div>;
}
