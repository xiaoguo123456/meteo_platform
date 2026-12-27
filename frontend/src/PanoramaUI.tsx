import { useId, type ReactNode } from 'react';
import type { DispatchSeriesPoint } from './GridDispatchPanel';
import { fmt, formatCstClock } from './energyPanoramaUtils';

const icons = {
  search: 'M16 16l5 5 M18.2 10.6a7.6 7.6 0 1 1-15.2 0 7.6 7.6 0 0 1 15.2 0Z',
  focus: 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5',
  exit: 'M4 9h5V4m6 0v5h5M9 20v-5H4m16 0h-5v5',
  home: 'M3 12h4m10 0h4M12 3v4m0 10v4M19 12a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM12 11v2m-1-1h2',
  down: 'm6 9 6 6 6-6',
  next: 'm9 6 6 6-6 6',
  prev: 'm15 6-6 6 6 6',
  upRight: 'M6 18 18 6M6 6h12v12',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  play: 'M7 5v14l12-7Z',
  pause: 'M7 5h3v14H7zM14 5h3v14h-3z',
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  close: 'M6 6l12 12M18 6 6 18',
  sync: 'M20 11a8 8 0 0 0-14-4L4 9m0-6v6h6m-6 4a8 8 0 0 0 14 4l2-2m0 6v-6h-6',
  models: 'm12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5',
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
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill={name === 'play' || name === 'pause' ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>;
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

export type Trend = 'windSolar' | 'load' | 'curtail' | 'high';
const trends: Record<Trend, string> = { windSolar: '风光出力', load: '全国负荷', curtail: '弃风弃光', high: '高载通道' };
const colors: Record<Trend, string> = { windSolar: 'var(--ep-teal)', load: 'var(--brand)', curtail: 'var(--ep-amber)', high: 'var(--ep-amber)' };

export function Timeline({ series, high, index, playing, speed, trend, onTime, onSpeed, onPlay, onTrend }: {
  series: DispatchSeriesPoint[]; high: (number | null)[]; index: number; playing: boolean; speed: number; trend: Trend;
  onTime: (i: number) => void; onSpeed: () => void; onPlay: () => void; onTrend: (value: Trend) => void;
}) {
  const id = useId();
  const last = series.length - 1;
  const x = (i: number) => i * 1000 / Math.max(1, last);
  const getValue = (r: DispatchSeriesPoint, i: number) => {
    if (trend === 'load') return r.load_gw;
    if (trend === 'high') return high[i];
    if (trend === 'curtail') return r.re_curtail_gw;
    return r.re_actual_gw;
  };
  const values = series.map(getValue);
  const max = Math.max(1, ...values.map(v => v ?? 0));
  const y = (v: number) => 48 - v * 44 / max;
  const color = colors[trend];
  const path = values.map((v, i) => v == null ? '' : ((i === 0 || values[i - 1] == null) ? 'M' : 'L') + x(i) + ',' + y(v)).join(' ');
  const current = values[index];
  const clock = formatCstClock(series[index].time);
  const ticks = series.map(r => formatCstClock(r.time));
  const unit = trend === 'high' ? '条' : 'GW';
  return <section className="ep-timeline" aria-label="推演时间轴">
    <div className="ep-playback">
      <div className="ep-time"><strong>{clock.timeLabel}</strong><span>{clock.dateLabel} · 北京时间</span></div>
      <div className="ep-player">
        <button aria-label="上一小时" disabled={index === 0} onClick={() => onTime(index - 1)}><Icon name="prev"/></button>
        <button className="ep-play" aria-label={playing ? '暂停' : '播放'} onClick={onPlay}><Icon name={playing ? 'pause' : 'play'} size={18}/></button>
        <button aria-label="下一小时" disabled={index === last} onClick={() => onTime(index + 1)}><Icon name="next"/></button>
        <button className="ep-speed" aria-label={'切换播放速度，当前 ' + speed + ' 倍'} onClick={onSpeed}>{speed}×</button>
      </div>
    </div>
    <div className="ep-plot-wrap">
      <div className="ep-plot-head">
        <Options choices={trends} value={trend} label="全国趋势" onChange={onTrend}/>
        <b style={{ color }}>{fmt(current, trend === 'high' ? 0 : 1)} <small>{unit}</small></b>
      </div>
      <div className="ep-plot">
        <svg viewBox="0 0 1000 50" preserveAspectRatio="none" aria-hidden="true">
          <defs><linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop stopColor={color} stopOpacity=".19"/><stop offset="1" stopColor={color} stopOpacity=".025"/>
          </linearGradient></defs>
          <path d="M0,48H1000 M0,25H1000" stroke="var(--border-default)" strokeDasharray="3 5"/>
          {ticks.map((t, i) => t.hourOfDay === 0 && <path key={i} d={'M' + x(i) + ',0V50'} stroke="var(--border-strong)" strokeOpacity=".65"/>)}
          {!values.includes(null) && <path fill={'url(#' + id + ')'} d={path + 'V48H0Z'}/>}
          <path d={path} fill="none" stroke={color} strokeWidth="1.9" vectorEffect="non-scaling-stroke" strokeLinejoin="round"/>
        </svg>
        <div className="ep-ticks">
          {ticks.map((t, i) => (t.hourOfDay % 6 === 0 && !(i < 4 && t.hourOfDay !== 0) && !(i > last - 3 && t.hourOfDay !== 0)) &&
            <span className={t.hourOfDay === 0 ? 'ep-day' : t.hourOfDay % 12 === 0 ? 'ep-noon' : ''} key={i} style={{ left: x(i) / 10 + '%', transform: i < 2 ? 'none' : i > last - 2 ? 'translateX(-100%)' : undefined }}>
              {t.hourOfDay === 0 ? t.dateLabel : t.timeLabel}
            </span>)}
        </div>
        <span className="ep-cursor" style={{ left: x(index) / 10 + '%' }}>{current != null && <i style={{ top: y(current) * 2 + '%', background: color }}/> }</span>
        <input type="range" min={0} max={last} step={1} value={index} aria-label="选择推演时刻" aria-valuetext={clock.dateLabel + ' ' + clock.timeLabel}
          onChange={e => onTime(Number(e.target.value))}/>
      </div>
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
