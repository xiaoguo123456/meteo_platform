import { useState } from 'react';

export interface NowcastMinuteItem {
  minute: number;
  time: string;
  rain_rate_mm_h: number;
}

export interface NowcastStep5mItem {
  minute: number;
  time: string;
  rain_rate_mm_h: number;
  level: string;
}

export interface NowcastHourlyItem {
  time: string;
  rain_rate_mm_h: number;
  level: string;
  phase?: string;
}

export interface NowcastPointPayload {
  source: string;
  run_key: string | null;
  obs_time: string | null;
  anchor_time?: string | null;
  updated_at: string | null;
  resolution_km: number;
  latitude: number;
  longitude: number;
  summary: string;
  location?: {
    name?: string | null;
    display_name?: string | null;
    adcode?: string | null;
    latitude: number;
    longitude: number;
  };
  current: {
    rain_rate_mm_h: number;
    level: string;
    level_code: string;
    is_raining: boolean;
  };
  stats_2h: {
    peak_mm_h: number;
    peak_in_minutes: number | null;
    rain_start_in_minutes: number | null;
    rain_stop_in_minutes: number | null;
    accumulated_mm: number;
  };
  minutely: NowcastMinuteItem[];
  step_5m: NowcastStep5mItem[];
  hourly_48h: NowcastHourlyItem[];
}

const fmtHmCn = (iso: string) =>
  new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(new Date(iso));

function barColor(rate: number): string {
  if (rate < 0.1) return '#e5e6eb';
  if (rate < 0.5) return '#60a5fa';
  if (rate < 2.5) return '#34d399';
  if (rate < 8.0) return '#facc15';
  if (rate < 16.0) return '#fb923c';
  return '#ef4444';
}

function rainLevel(rate: number): string {
  if (rate < 0.1) return '无雨';
  if (rate < 0.5) return '微雨';
  if (rate < 2.5) return '小雨';
  if (rate < 8.0) return '中雨';
  if (rate < 16.0) return '大雨';
  return '暴雨';
}

export default function NowcastBarChart({
  data,
  compact = false,
}: {
  data: NowcastPointPayload;
  compact?: boolean;
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  // 每 2 分钟聚合取一根柱（60 根柱），视觉利落且可精确悬停
  const raw = data.minutely?.length ? data.minutely : [];
  const bars = raw.length >= 120
    ? Array.from({ length: 60 }, (_, i) => {
        const a = raw[i * 2];
        const b = raw[i * 2 + 1];
        const v = Math.max(a.rain_rate_mm_h, b.rain_rate_mm_h);
        return { minute: a.minute, time: a.time, value: v };
      })
    : raw.map((item) => ({ minute: item.minute, time: item.time, value: item.rain_rate_mm_h }));

  const maxVal = Math.max(2.0, ...bars.map((b) => b.value));
  const yCeiling = maxVal <= 2.5 ? 3 : maxVal <= 8 ? 10 : maxVal <= 16 ? 20 : Math.ceil(maxVal / 10) * 10;

  const svgW = compact ? 320 : 480;
  const svgH = compact ? 112 : 148;
  const padL = 34;
  const padR = 10;
  const padT = 12;
  const padB = 22;
  const plotW = svgW - padL - padR;
  const plotH = svgH - padT - padB;
  const barStep = bars.length ? plotW / bars.length : plotW;
  const barW = Math.max(2, barStep - 1.2);

  const selected = hoverIdx !== null && bars[hoverIdx] ? bars[hoverIdx] : null;
  const xTicks = [0, 30, 60, 90, 120];

  return (
    <div className={`nowcast-chart ${compact ? 'compact' : ''}`}>
      <div className="nowcast-summary">{data.summary}</div>
      <div className="nowcast-metrics">
        <span>
          当前 <b>{(data.current.is_raining ? data.current.rain_rate_mm_h : 0).toFixed(1)}</b> mm/h
        </span>
        <span>
          峰值 <b>{(data.stats_2h.peak_mm_h >= 0.1 ? data.stats_2h.peak_mm_h : 0).toFixed(1)}</b> mm/h
        </span>
        <span>
          2h 累计 <b>{data.stats_2h.accumulated_mm.toFixed(1)}</b> mm
        </span>
      </div>
      <svg
        viewBox={`0 0 ${svgW} ${svgH}`}
        role="img"
        aria-label="未来 2 小时分钟级降水柱状图"
        onPointerMove={(e) => {
          if (!bars.length) return;
          const rect = e.currentTarget.getBoundingClientRect();
          const x = ((e.clientX - rect.left) / rect.width) * svgW - padL;
          const idx = Math.max(0, Math.min(bars.length - 1, Math.floor(x / barStep)));
          setHoverIdx(idx);
        }}
        onPointerLeave={() => setHoverIdx(null)}
      >
        {[0, yCeiling / 2, yCeiling].map((tick, i) => {
          const y = padT + plotH - (tick / yCeiling) * plotH;
          return (
            <g key={i}>
              <line x1={padL} y1={y} x2={svgW - padR} y2={y} stroke="#e5e6eb" strokeWidth="1" />
              <text x={padL - 5} y={y + 3.5} textAnchor="end" fontSize="10" fill="#86909c">
                {tick % 1 === 0 ? tick : tick.toFixed(1)}
              </text>
            </g>
          );
        })}
        {bars.map((b, i) => {
          const h = b.value >= 0.05 ? Math.max(2, (b.value / yCeiling) * plotH) : 1.5;
          const x = padL + i * barStep;
          const y = padT + plotH - h;
          const isHover = hoverIdx === i;
          return (
            <rect
              key={b.minute}
              x={x}
              y={y}
              width={barW}
              height={h}
              rx="1"
              fill={barColor(b.value)}
              opacity={hoverIdx === null || isHover ? 1 : 0.45}
            />
          );
        })}
        {xTicks.map((m) => {
          const x = padL + (m / 120) * plotW;
          const anchor = m === 0 ? 'start' : m === 120 ? 'end' : 'middle';
          return (
            <text key={m} x={x} y={svgH - 5} textAnchor={anchor} fontSize="10" fill="#86909c">
              {m === 0 ? '现在' : `+${m}m`}
            </text>
          );
        })}
      </svg>
      <div className="nowcast-readout">
        {selected
          ? `${fmtHmCn(selected.time)}（+${selected.minute}m）· ${selected.value.toFixed(2)} mm/h · ${rainLevel(selected.value)}`
          : data.obs_time
            ? `实况基准 ${fmtHmCn(data.obs_time)} 北京时间`
            : ''}
      </div>
    </div>
  );
}
