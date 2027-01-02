import { useEffect, useMemo, useState } from 'react';
import type { PointerEvent } from 'react';
import ChartFrame from './components/ChartFrame';
import { fetchJson } from './net';
import type { ForecastFocus } from './priceForecastData';

export type BiddingSpaceHour = {
  hour: number;
  time: string;
  load_gw: number;
  wind_actual_gw: number | null;
  solar_actual_gw: number | null;
  re_actual_gw: number;
  re_curtail_gw: number;
  net_export_gw: number;
  hydro_floor_gw: number;
  nuclear_floor_gw: number;
  hydro_nuclear_gw: number;
  net_load_gw: number;
  bidding_space_gw: number;
  price_p50: number | null;
};

export type BiddingSpaceSection = {
  has_wind_solar_split: boolean;
  summary: {
    avg_gw: number;
    min_gw: number;
    min_hour: number;
    max_gw: number;
    max_hour: number;
    midday_min_gw: number;
    midday_min_hour: number;
    evening_max_gw: number;
    evening_max_hour: number;
    evening_ramp_gw: number;
    avg_load_gw: number;
    avg_wind_gw: number | null;
    avg_solar_gw: number | null;
    avg_re_gw: number;
    avg_net_export_gw: number;
    avg_hydro_nuclear_gw: number;
    hist_7d_avg_gw: number | null;
    delta_vs_7d_gw: number | null;
    dominant_driver: string;
  };
  hourly: BiddingSpaceHour[];
};

export type DriftMetricKey = 'price_p50' | 'bidding_space_gw' | 're_gw' | 'load_gw';

export type DriftRevisionItem = {
  revision_slot: string;
  label: string;
  issued_at: string;
  lead_hours: number;
  is_latest: boolean;
  avg_price_p50: number | null;
  avg_bidding_space_gw: number;
  avg_re_gw: number;
  avg_load_gw: number;
  price_p50: (number | null)[];
  bidding_space_gw: number[];
  net_load_gw: number[];
  re_gw: number[];
  load_gw: number[];
};

export type DriftMetricDelta = {
  hourly: (number | null)[];
  mean_delta: number | null;
  max_up_hour: number | null;
  max_up_delta: number | null;
  max_down_hour: number | null;
  max_down_delta: number | null;
  significant_hours: number[];
  threshold: number | null;
};

export type DriftComparison = {
  base_slot: string;
  base_label: string;
  latest_slot: string;
  latest_label: string;
  metrics: Record<DriftMetricKey, DriftMetricDelta>;
};

export type DriftSection = {
  revision_count: number;
  revisions: DriftRevisionItem[];
  delta_vs_prev: DriftComparison | null;
  delta_vs_first: DriftComparison | null;
};

export type ScatterFit = {
  n_points: number;
  n_days: number;
  slope: number;
  intercept: number;
  r2: number;
  pearson_r: number | null;
  line: [[number, number], [number, number]];
  curve: { x: number; p25: number; p50: number; p75: number; n: number }[];
};

export type ScatterPoint = {
  d: string;
  h: number;
  x: number;
  da: number | null;
  rt: number | null;
  p: 'valley' | 'peak' | 'other';
};

export type ScatterTargetPoint = {
  h: number;
  x: number;
  p50: number;
  p10: number;
  p90: number;
  p: 'valley' | 'peak' | 'other';
};

export type ScatterSection = {
  lookback_days: number;
  metric: 'bidding_space_gw' | 'net_load_gw';
  metric_label: string;
  unit_x: string;
  unit_y: string;
  day_ahead_fit: ScatterFit | null;
  real_time_fit: ScatterFit | null;
  points: ScatterPoint[];
  target_points: ScatterTargetPoint[];
};

export type ForecastAnalysisResponse = {
  area_code: string;
  name: string;
  region: string;
  target_date: string;
  model: string;
  dispatch_generated_at: string;
  generated_at: string;
  bidding_space: BiddingSpaceSection;
  drift: DriftSection;
  scatter: ScatterSection;
};

type AnalysisTab = 'bidding' | 'drift' | 'scatter';

const DRIFT_METRICS: readonly { key: DriftMetricKey; label: string; unit: string; digits: number }[] = [
  { key: 'price_p50', label: '电价 P50', unit: '元/MWh', digits: 1 },
  { key: 'bidding_space_gw', label: '竞价空间', unit: 'GW', digits: 2 },
  { key: 're_gw', label: '风光出力', unit: 'GW', digits: 2 },
  { key: 'load_gw', label: '负荷', unit: 'GW', digits: 2 },
];

const HOUR_AXIS_LABELS = [0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => `${String(h).padStart(2, '0')}:00`);

function fmtSigned(v: number, digits = 1): string {
  const fixed = Math.abs(v) < 1e-9 ? (0).toFixed(digits) : v.toFixed(digits);
  return v > 0 ? `+${fixed}` : fixed;
}

function niceStep(span: number, targetTicks = 4): number {
  const raw = Math.max(span, 1e-3) / targetTicks;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / pow;
  if (norm <= 1.2) return pow;
  if (norm <= 2.5) return 2 * pow;
  if (norm <= 6) return 5 * pow;
  return 10 * pow;
}

function buildTicks(lo: number, hi: number, targetTicks = 4): number[] {
  const step = niceStep(hi - lo, targetTicks);
  const start = Math.ceil(lo / step) * step;
  const out: number[] = [];
  for (let v = start; v <= hi + step * 1e-6; v += step) {
    out.push(Math.abs(v) < 1e-9 ? 0 : Number(v.toFixed(4)));
  }
  return out;
}

function fmtAxisNum(v: number): string {
  return Math.abs(v) >= 100 || Number.isInteger(v) ? String(Math.round(v)) : v.toFixed(1);
}

function axisTop(pct: number): string {
  return `clamp(7px, ${pct.toFixed(2)}%, calc(100% - 7px))`;
}

function BiddingSpaceView({ section, areaName }: { section: BiddingSpaceSection; areaName: string }) {
  const [hover, setHover] = useState<number | null>(null);
  const { hourly, summary, has_wind_solar_split } = section;

  const { lo, hi, span, yTicks } = useMemo(() => {
    const vals: number[] = [0];
    for (const r of hourly) {
      const supplySum = r.re_actual_gw + r.hydro_nuclear_gw + Math.max(0, -r.net_export_gw);
      const demandTop = r.load_gw + Math.max(0, r.net_export_gw);
      vals.push(r.load_gw, r.bidding_space_gw, supplySum, demandTop);
    }
    const rawLo = Math.min(...vals);
    const rawHi = Math.max(1, ...vals);
    const pad = Math.max((rawHi - rawLo) * 0.08, 0.5);
    const step = niceStep(rawHi - rawLo + pad * 2, 4);
    const loVal = rawLo < 0 ? Math.floor((rawLo - pad) / step) * step : 0;
    const hiVal = Math.ceil((rawHi + pad) / step) * step;
    return { lo: loVal, hi: hiVal, span: Math.max(hiVal - loVal, 1), yTicks: buildTicks(loVal, hiVal, 4) };
  }, [hourly]);

  const x = (h: number) => ((h + 0.5) / 24) * 100;
  const y = (v: number) => 100 - ((v - lo) / span) * 100;
  const barW = (100 / 24) * 0.68;

  const loadPath = useMemo(
    () => hourly.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.load_gw).toFixed(2)}`).join(' '),
    [hourly, lo, span],
  );
  const bidPath = useMemo(
    () => hourly.map((r, i) => `${i === 0 ? 'M' : 'L'}${x(r.hour).toFixed(2)},${y(r.bidding_space_gw).toFixed(2)}`).join(' '),
    [hourly, lo, span],
  );

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const h = Math.min(23, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * 24)));
    setHover(h);
  };

  const active = hover != null ? hourly[hover] : null;
  const hasExport = hourly.some((r) => r.net_export_gw > 0.05);
  const hasImport = hourly.some((r) => r.net_export_gw < -0.05);
  const hasHydroNuc = hourly.some((r) => r.hydro_nuclear_gw > 0.05);

  return (
    <div className="pfa-body">
      <dl className="price-stats pfa-kpi-grid">
        <div>
          <dt>日均竞价空间</dt>
          <dd>
            <span>
              {summary.avg_gw.toFixed(2)}
              <em className="pf-kpi-unit">GW</em>
            </span>
            <small>
              {summary.delta_vs_7d_gw != null
                ? `较近 7 日 ${fmtSigned(summary.delta_vs_7d_gw, 1)} GW`
                : `总负荷 ${summary.avg_load_gw.toFixed(1)} GW`}
            </small>
          </dd>
        </div>
        <div>
          <dt>午谷 → 晚峰</dt>
          <dd>
            <span>
              {summary.midday_min_gw.toFixed(1)} → {summary.evening_max_gw.toFixed(1)}
              <em className="pf-kpi-unit">GW</em>
            </span>
            <small>
              {String(summary.midday_min_hour).padStart(2, '0')}h → {String(summary.evening_max_hour).padStart(2, '0')}h
            </small>
          </dd>
        </div>
        <div>
          <dt>晚峰爬坡</dt>
          <dd className="spread">
            <span>
              +{summary.evening_ramp_gw.toFixed(1)}
              <em className="pf-kpi-unit">GW</em>
            </span>
            <small>
              {has_wind_solar_split && summary.avg_wind_gw != null && summary.avg_solar_gw != null
                ? `风 ${summary.avg_wind_gw.toFixed(1)} · 光 ${summary.avg_solar_gw.toFixed(1)} GW`
                : `风光均值 ${summary.avg_re_gw.toFixed(1)} GW`}
            </small>
          </dd>
        </div>
        <div>
          <dt>核心驱动</dt>
          <dd>
            <span className="pfa-driver-val">{summary.dominant_driver}</span>
            <small>
              联络线 {summary.avg_net_export_gw >= 0 ? '净送出' : '净受入'} {Math.abs(summary.avg_net_export_gw).toFixed(1)} GW
            </small>
          </dd>
        </div>
      </dl>

      <div className="pf-chart-box">
        <div className="pf-chart-legend">
          <span><i className="pfa-lg-line pfa-c-bid" />竞价空间</span>
          <span><i className="pfa-lg-dash pfa-c-load" />总负荷</span>
          {has_wind_solar_split ? (
            <>
              <span><i className="pfa-lg-box pfa-c-wind" />风电</span>
              <span><i className="pfa-lg-box pfa-c-solar" />光伏</span>
            </>
          ) : (
            <span><i className="pfa-lg-box pfa-c-wind" />风光</span>
          )}
          {hasHydroNuc && <span><i className="pfa-lg-box pfa-c-hn" />水核基荷</span>}
          {hasImport && <span><i className="pfa-lg-box pfa-c-imp" />净受入</span>}
          {hasExport && <span><i className="pfa-lg-box pfa-c-exp" />净外送</span>}
          {active && (
            <div className="pf-hover-readout">
              <strong>{active.time}</strong>
              <span>竞价空间 <b>{active.bidding_space_gw.toFixed(2)}</b> GW</span>
              <span>负荷 {active.load_gw.toFixed(2)}</span>
              {has_wind_solar_split && active.wind_actual_gw != null && active.solar_actual_gw != null ? (
                <>
                  <span>风 {active.wind_actual_gw.toFixed(2)}</span>
                  <span>光 {active.solar_actual_gw.toFixed(2)}</span>
                </>
              ) : (
                <span>风光 {active.re_actual_gw.toFixed(2)}</span>
              )}
              {active.hydro_nuclear_gw > 0.01 && <span>水核 {active.hydro_nuclear_gw.toFixed(2)}</span>}
              <span>联络线 {fmtSigned(active.net_export_gw, 2)}</span>
              {active.price_p50 != null && <span>P50 <b>{active.price_p50.toFixed(0)}</b> 元</span>}
            </div>
          )}
        </div>

        <ChartFrame
          height={230}
          bordered
          ariaLabel={`${areaName} 24 小时竞价空间分项拆解`}
          leftAxis={
            <>
              {yTicks.map((v) => (
                <span key={v} style={{ top: axisTop(y(v)) }}>
                  {fmtAxisNum(v)}
                </span>
              ))}
            </>
          }
          leftAxisWidth={42}
          leftAxisPositioned
          axisGap={0}
          xLabels={HOUR_AXIS_LABELS}
          onPointerMove={onMove}
          onPointerDown={onMove}
          onPointerLeave={() => setHover(null)}
          overlay={hover != null ? <span className="price-guide" style={{ left: `${x(hover)}%` }} /> : null}
        >
          {yTicks.map((v) => (
            <line
              key={`g-${v}`}
              x1={0}
              x2={100}
              y1={y(v)}
              y2={y(v)}
              stroke={v === 0 ? 'rgba(100,116,139,0.45)' : 'rgba(134,144,156,0.18)'}
              strokeWidth={v === 0 ? 0.5 : 0.3}
              vectorEffect="non-scaling-stroke"
            />
          ))}

          {/* 24h 非竞价扣减项堆叠柱（风/光/水核/净受入）及净外送增量帽 */}
          {hourly.map((r) => {
            const x0 = x(r.hour) - barW / 2;
            const segs: { y0: number; y1: number; fill: string; key: string }[] = [];
            let cursor = 0;
            const pushSeg = (val: number, fill: string, key: string) => {
              if (val <= 0.005) return;
              segs.push({ y0: cursor, y1: cursor + val, fill, key });
              cursor += val;
            };
            if (has_wind_solar_split && r.wind_actual_gw != null && r.solar_actual_gw != null) {
              pushSeg(r.wind_actual_gw, 'rgba(14, 165, 233, 0.38)', 'w');
              pushSeg(r.solar_actual_gw, 'rgba(245, 158, 11, 0.42)', 's');
            } else {
              pushSeg(r.re_actual_gw, 'rgba(14, 165, 233, 0.38)', 're');
            }
            pushSeg(r.hydro_nuclear_gw, 'rgba(139, 92, 246, 0.35)', 'hn');
            if (r.net_export_gw < -0.005) {
              pushSeg(-r.net_export_gw, 'rgba(16, 185, 129, 0.36)', 'imp');
            }
            const expPos = r.net_export_gw > 0.005 ? r.net_export_gw : 0;

            return (
              <g key={r.hour}>
                {segs.map((s) => (
                  <rect
                    key={s.key}
                    x={x0}
                    y={y(s.y1)}
                    width={barW}
                    height={Math.max(0, y(s.y0) - y(s.y1))}
                    fill={s.fill}
                  />
                ))}
                {expPos > 0 && (
                  <rect
                    x={x0}
                    y={y(r.load_gw + expPos)}
                    width={barW}
                    height={Math.max(0, y(r.load_gw) - y(r.load_gw + expPos))}
                    fill="rgba(249, 115, 22, 0.30)"
                  />
                )}
              </g>
            );
          })}

          <path d={loadPath} fill="none" stroke="#64748b" strokeWidth={1.5} strokeDasharray="3 2.5" vectorEffect="non-scaling-stroke" />
          <path d={bidPath} fill="none" stroke="#165dff" strokeWidth={2.4} vectorEffect="non-scaling-stroke" />
        </ChartFrame>
      </div>
    </div>
  );
}

function ForecastDriftView({
  section,
  areaName,
  metric,
  compareMode,
}: {
  section: DriftSection;
  areaName: string;
  metric: DriftMetricKey;
  compareMode: 'prev' | 'first';
}) {
  const [hover, setHover] = useState<number | null>(null);
  const [focusSlot, setFocusSlot] = useState<string | null>(null);
  const meta = DRIFT_METRICS.find((m) => m.key === metric) ?? DRIFT_METRICS[0];
  const revs = section.revisions;
  const comparison = compareMode === 'first' && section.delta_vs_first ? section.delta_vs_first : section.delta_vs_prev;
  const deltaInfo = comparison?.metrics[metric] ?? null;
  const sigSet = useMemo(() => new Set(deltaInfo?.significant_hours ?? []), [deltaInfo]);

  const seriesValues = useMemo(
    () =>
      revs.map((rev) => ({
        rev,
        vals: rev[metric] as (number | null)[],
      })),
    [revs, metric],
  );

  const { lo, hi, span, yTicks } = useMemo(() => {
    const nums = seriesValues.flatMap((s) => s.vals.filter((v): v is number => v != null && Number.isFinite(v)));
    if (!nums.length) {
      return { lo: 0, hi: 100, span: 100, yTicks: [0, 50, 100] };
    }
    const rawLo = Math.min(...nums);
    const rawHi = Math.max(...nums);
    const pad = Math.max((rawHi - rawLo) * 0.12, metric === 'price_p50' ? 20 : 0.8);
    const step = niceStep(rawHi - rawLo + pad * 2, 4);
    const loVal = Math.floor((rawLo - pad) / step) * step;
    const hiVal = Math.ceil((rawHi + pad) / step) * step;
    return { lo: loVal, hi: hiVal, span: Math.max(hiVal - loVal, 1), yTicks: buildTicks(loVal, hiVal, 4) };
  }, [seriesValues, metric]);

  const x = (h: number) => ((h + 0.5) / 24) * 100;
  const y = (v: number) => 100 - ((v - lo) / span) * 100;

  const { dMax, dTicks } = useMemo(() => {
    const vals = (deltaInfo?.hourly ?? []).filter((v): v is number => v != null && Number.isFinite(v));
    const maxAbs = Math.max(metric === 'price_p50' ? 20 : 1, ...vals.map((v) => Math.abs(v)));
    const step = niceStep(maxAbs * 2, 2);
    const bound = Math.ceil(maxAbs / step) * step;
    return { dMax: Math.max(bound, 1), dTicks: [-bound, 0, bound] };
  }, [deltaInfo, metric]);

  const dy = (v: number) => 50 - (v / dMax) * 44;

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const h = Math.min(23, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * 24)));
    setHover(h);
  };

  const latestRev = revs[revs.length - 1];
  const baseRev = compareMode === 'first' ? revs[0] : revs.length >= 2 ? revs[revs.length - 2] : null;
  const hoverLatest = hover != null && latestRev ? (latestRev[metric] as (number | null)[])[hover] : null;
  const hoverBase = hover != null && baseRev ? (baseRev[metric] as (number | null)[])[hover] : null;
  const hoverDelta = hover != null && deltaInfo ? deltaInfo.hourly[hover] : null;

  return (
    <div className="pfa-body">
      <dl className="price-stats pfa-kpi-grid">
        <div>
          <dt>已归档起报</dt>
          <dd>
            <span>
              {section.revision_count}
              <em className="pf-kpi-unit">批</em>
            </span>
            <small>
              {comparison ? `${comparison.base_label} → ${comparison.latest_label}` : latestRev?.label ?? '—'}
            </small>
          </dd>
        </div>
        <div>
          <dt>全天均幅变动</dt>
          <dd className={deltaInfo?.mean_delta != null ? (deltaInfo.mean_delta > 0 ? 'negative' : 'spread') : ''}>
            <span>
              {deltaInfo?.mean_delta != null ? fmtSigned(deltaInfo.mean_delta, meta.digits) : '—'}
              {deltaInfo?.mean_delta != null && <em className="pf-kpi-unit">{meta.unit}</em>}
            </span>
            <small>显著变动 {deltaInfo ? `${deltaInfo.significant_hours.length} 个时段` : '待对比'}</small>
          </dd>
        </div>
        <div>
          <dt>最大上调</dt>
          <dd>
            <span>
              {deltaInfo?.max_up_delta != null ? fmtSigned(deltaInfo.max_up_delta, meta.digits) : '—'}
              {deltaInfo?.max_up_delta != null && <em className="pf-kpi-unit">{meta.unit}</em>}
            </span>
            <small>{deltaInfo?.max_up_hour != null ? `${String(deltaInfo.max_up_hour).padStart(2, '0')}:00` : '无上调'}</small>
          </dd>
        </div>
        <div>
          <dt>最大下调</dt>
          <dd>
            <span>
              {deltaInfo?.max_down_delta != null ? fmtSigned(deltaInfo.max_down_delta, meta.digits) : '—'}
              {deltaInfo?.max_down_delta != null && <em className="pf-kpi-unit">{meta.unit}</em>}
            </span>
            <small>{deltaInfo?.max_down_hour != null ? `${String(deltaInfo.max_down_hour).padStart(2, '0')}:00` : '无下调'}</small>
          </dd>
        </div>
      </dl>

      <div className="pf-chart-box">
        <div className="pf-chart-legend">
          <div className="pfa-rev-pills" onMouseLeave={() => setFocusSlot(null)}>
            {revs.map((rv, idx) => {
              const isLatest = idx === revs.length - 1;
              const isPrev = revs.length >= 2 && idx === revs.length - 2;
              const active = focusSlot === rv.revision_slot;
              const dotColor = isLatest ? '#165dff' : isPrev ? '#ff7d00' : '#94a3b8';
              return (
                <button
                  key={rv.revision_slot}
                  type="button"
                  className={`pfa-rev-pill${active ? ' active' : ''}${isLatest ? ' latest' : ''}`}
                  onMouseEnter={() => setFocusSlot(rv.revision_slot)}
                  onClick={() => setFocusSlot(active ? null : rv.revision_slot)}
                >
                  <i style={{ background: dotColor }} />
                  {rv.label}
                  {isLatest ? ' (最新)' : ''}
                </button>
              );
            })}
          </div>
          {hover != null && (
            <div className="pf-hover-readout">
              <strong>{`${String(hover).padStart(2, '0')}:00`}</strong>
              {hoverLatest != null && (
                <span>最新 <b>{hoverLatest.toFixed(meta.digits)}</b> {meta.unit}</span>
              )}
              {hoverBase != null && (
                <span>基准 {hoverBase.toFixed(meta.digits)}</span>
              )}
              {hoverDelta != null && (
                <span className={hoverDelta > 0 ? 'pfa-delta-up' : hoverDelta < 0 ? 'pfa-delta-dn' : ''}>
                  Δ {fmtSigned(hoverDelta, meta.digits)}
                </span>
              )}
            </div>
          )}
        </div>

        <ChartFrame
          height={205}
          bordered
          ariaLabel={`${areaName} ${meta.label} 历次起报漂移曲线`}
          leftAxis={
            <>
              {yTicks.map((v) => (
                <span key={v} style={{ top: axisTop(y(v)) }}>
                  {fmtAxisNum(v)}
                </span>
              ))}
            </>
          }
          leftAxisWidth={42}
          leftAxisPositioned
          axisGap={0}
          xLabels={HOUR_AXIS_LABELS}
          onPointerMove={onMove}
          onPointerDown={onMove}
          onPointerLeave={() => setHover(null)}
          overlay={hover != null ? <span className="price-guide" style={{ left: `${x(hover)}%` }} /> : null}
        >
          {Array.from(sigSet).map((h) => (
            <rect
              key={`sig-${h}`}
              x={(h / 24) * 100}
              y={0}
              width={100 / 24}
              height={100}
              fill="rgba(255, 125, 0, 0.10)"
            />
          ))}
          {yTicks.map((v) => (
            <line
              key={`g-${v}`}
              x1={0}
              x2={100}
              y1={y(v)}
              y2={y(v)}
              stroke="rgba(134,144,156,0.18)"
              strokeWidth={0.3}
              vectorEffect="non-scaling-stroke"
            />
          ))}
          {seriesValues.map(({ rev, vals }, idx) => {
            const isLatest = idx === seriesValues.length - 1;
            const isPrev = seriesValues.length >= 2 && idx === seriesValues.length - 2;
            const focused = focusSlot === rev.revision_slot;
            const dimmed = focusSlot != null && !focused && !isLatest;
            const segments: string[] = [];
            vals.forEach((v, h) => {
              if (v == null || !Number.isFinite(v)) return;
              segments.push(`${segments.length === 0 ? 'M' : 'L'}${x(h).toFixed(2)},${y(v).toFixed(2)}`);
            });
            if (!segments.length) return null;
            const stroke = isLatest ? '#165dff' : isPrev ? '#ff7d00' : '#64748b';
            const opacity = dimmed
              ? 0.16
              : focused || isLatest
                ? 1
                : isPrev
                  ? 0.82
                  : 0.28 + (idx / Math.max(1, seriesValues.length - 1)) * 0.35;
            return (
              <path
                key={rev.revision_slot}
                d={segments.join(' ')}
                fill="none"
                stroke={stroke}
                strokeWidth={isLatest || focused ? 2.3 : isPrev ? 1.6 : 1.15}
                strokeOpacity={opacity}
                strokeDasharray={isLatest || focused ? undefined : isPrev ? '4 2.5' : '2 2'}
                vectorEffect="non-scaling-stroke"
              />
            );
          })}
        </ChartFrame>

        {deltaInfo ? (
          <div className="pfa-delta-wrap">
            <div className="pfa-delta-title">
              <span>较{compareMode === 'first' ? '首报' : '上一报'}变动 ({meta.unit})</span>
              {deltaInfo.significant_hours.length > 0 && (
                <span className="pfa-sig-tag">
                  高亮时段：{deltaInfo.significant_hours.slice(0, 8).map((h) => `${String(h).padStart(2, '0')}h`).join(' / ')}
                  {deltaInfo.significant_hours.length > 8 ? '…' : ''}
                </span>
              )}
            </div>
            <ChartFrame
              height={88}
              bordered
              ariaLabel={`${areaName} ${meta.label} 逐小时起报变动`}
              leftAxis={
                <>
                  {dTicks.map((v) => (
                    <span key={v} style={{ top: axisTop(dy(v)) }}>
                      {v > 0 ? `+${fmtAxisNum(v)}` : fmtAxisNum(v)}
                    </span>
                  ))}
                </>
              }
              leftAxisWidth={42}
              leftAxisPositioned
              axisGap={0}
              xLabels={HOUR_AXIS_LABELS}
              onPointerMove={onMove}
              onPointerDown={onMove}
              onPointerLeave={() => setHover(null)}
              overlay={hover != null ? <span className="price-guide" style={{ left: `${x(hover)}%` }} /> : null}
            >
              <line x1={0} x2={100} y1={50} y2={50} stroke="rgba(100,116,139,0.5)" strokeWidth={0.45} vectorEffect="non-scaling-stroke" />
              {deltaInfo.hourly.map((d, h) => {
                if (d == null || !Number.isFinite(d) || Math.abs(d) < 1e-6) return null;
                const y0 = dy(0);
                const y1 = dy(d);
                const top = Math.min(y0, y1);
                const bh = Math.max(0.8, Math.abs(y1 - y0));
                const isSig = sigSet.has(h);
                const upColor = metric === 're_gw' ? '#00b42a' : '#f53f3f';
                const dnColor = metric === 're_gw' ? '#ff7d00' : '#0fc6c2';
                return (
                  <rect
                    key={h}
                    x={x(h) - (100 / 24) * 0.34}
                    y={top}
                    width={(100 / 24) * 0.68}
                    height={bh}
                    fill={d > 0 ? upColor : dnColor}
                    fillOpacity={isSig ? 0.92 : 0.48}
                  />
                );
              })}
            </ChartFrame>
          </div>
        ) : (
          <div className="pfa-cold-empty">当前仅 1 批起报，待下一 6 小时批次入库后展示漂移变动</div>
        )}
      </div>
    </div>
  );
}

function PriceScatterView({
  section,
  areaCode,
  areaName,
  market,
  onInspectDate,
}: {
  section: ScatterSection;
  areaCode: string;
  areaName: string;
  market: 'day_ahead' | 'real_time';
  onInspectDate?: (areaCode: string, date: string) => void;
}) {
  const [hovered, setHovered] = useState<
    | { kind: 'hist'; pt: ScatterPoint; yVal: number }
    | { kind: 'target'; pt: ScatterTargetPoint }
    | null
  >(null);

  const fit = market === 'real_time' ? section.real_time_fit : section.day_ahead_fit;
  const histPoints = useMemo(() => {
    const out: { pt: ScatterPoint; yVal: number }[] = [];
    for (const pt of section.points) {
      const yVal = market === 'real_time' ? pt.rt : pt.da;
      if (yVal != null && Number.isFinite(yVal)) {
        out.push({ pt, yVal });
      }
    }
    return out;
  }, [section.points, market]);

  const targetPts = section.target_points;

  const { xLo, xHi, xSpan, yLo, yHi, ySpan, xTicks, yTicks } = useMemo(() => {
    const xs = [...histPoints.map((it) => it.pt.x), ...targetPts.map((it) => it.x)];
    const ys = [...histPoints.map((it) => it.yVal), ...targetPts.map((it) => it.p50)];
    if (!xs.length || !ys.length) {
      return { xLo: 0, xHi: 10, xSpan: 10, yLo: 0, yHi: 500, ySpan: 500, xTicks: [0, 5, 10], yTicks: [0, 250, 500] };
    }
    const rawXLo = Math.min(...xs);
    const rawXHi = Math.max(...xs);
    const padX = Math.max((rawXHi - rawXLo) * 0.06, 0.5);
    const stepX = niceStep(rawXHi - rawXLo + padX * 2, 5);
    const x0 = Math.floor((rawXLo - padX) / stepX) * stepX;
    const x1 = Math.ceil((rawXHi + padX) / stepX) * stepX;

    const rawYLo = Math.min(...ys);
    const rawYHi = Math.max(...ys);
    const padY = Math.max((rawYHi - rawYLo) * 0.08, 25);
    const stepY = niceStep(rawYHi - rawYLo + padY * 2, 4);
    const y0 = Math.floor((rawYLo - padY) / stepY) * stepY;
    const y1 = Math.ceil((rawYHi + padY) / stepY) * stepY;

    return {
      xLo: x0,
      xHi: x1,
      xSpan: Math.max(x1 - x0, 1e-3),
      yLo: y0,
      yHi: y1,
      ySpan: Math.max(y1 - y0, 1),
      xTicks: buildTicks(x0, x1, 5),
      yTicks: buildTicks(y0, y1, 4),
    };
  }, [histPoints, targetPts]);

  const px = (xv: number) => ((xv - xLo) / xSpan) * 100;
  const py = (yv: number) => 100 - ((yv - yLo) / ySpan) * 100;

  const { valleyDots, peakDots, otherDots } = useMemo(() => {
    const v: string[] = [];
    const p: string[] = [];
    const o: string[] = [];
    for (const { pt, yVal } of histPoints) {
      const cmd = `M${px(pt.x).toFixed(2)},${py(yVal).toFixed(2)}h0.001`;
      if (pt.p === 'valley') v.push(cmd);
      else if (pt.p === 'peak') p.push(cmd);
      else o.push(cmd);
    }
    return { valleyDots: v.join(''), peakDots: p.join(''), otherDots: o.join('') };
  }, [histPoints, xLo, xSpan, yLo, ySpan]);

  const curveBandPath = useMemo(() => {
    if (!fit || fit.curve.length < 2) return '';
    const upper = fit.curve.map((c, i) => `${i === 0 ? 'M' : 'L'}${px(c.x).toFixed(2)},${py(c.p75).toFixed(2)}`).join(' ');
    const lower = [...fit.curve].reverse().map((c) => `L${px(c.x).toFixed(2)},${py(c.p25).toFixed(2)}`).join(' ');
    return `${upper} ${lower} Z`;
  }, [fit, xLo, xSpan, yLo, ySpan]);

  const curveMedPath = useMemo(() => {
    if (!fit || fit.curve.length < 2) return '';
    return fit.curve.map((c, i) => `${i === 0 ? 'M' : 'L'}${px(c.x).toFixed(2)},${py(c.p50).toFixed(2)}`).join(' ');
  }, [fit, xLo, xSpan, yLo, ySpan]);

  const targetLinePath = useMemo(() => {
    if (targetPts.length < 2) return '';
    return targetPts.map((pt, i) => `${i === 0 ? 'M' : 'L'}${px(pt.x).toFixed(2)},${py(pt.p50).toFixed(2)}`).join(' ');
  }, [targetPts, xLo, xSpan, yLo, ySpan]);

  const targetDotsPath = useMemo(
    () => targetPts.map((pt) => `M${px(pt.x).toFixed(2)},${py(pt.p50).toFixed(2)}h0.001`).join(''),
    [targetPts, xLo, xSpan, yLo, ySpan],
  );

  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = ((e.clientX - rect.left) / rect.width) * 100;
    const my = ((e.clientY - rect.top) / rect.height) * 100;
    let bestDist = 28;
    let best: typeof hovered = null;

    // 优先吸附明日 24h 预测点
    for (const pt of targetPts) {
      const dx = px(pt.x) - mx;
      const dy = py(pt.p50) - my;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestDist) {
        bestDist = d2;
        best = { kind: 'target', pt };
      }
    }
    if (!best) {
      bestDist = 24;
      for (const item of histPoints) {
        const dx = px(item.pt.x) - mx;
        const dy = py(item.yVal) - my;
        const d2 = dx * dx + dy * dy;
        if (d2 < bestDist) {
          bestDist = d2;
          best = { kind: 'hist', pt: item.pt, yVal: item.yVal };
        }
      }
    }
    setHovered(best);
  };

  const targetXRange = useMemo(() => {
    if (!targetPts.length) return null;
    const xs = targetPts.map((t) => t.x);
    const ps = targetPts.map((t) => t.p50);
    return {
      minX: Math.min(...xs),
      maxX: Math.max(...xs),
      minP: Math.min(...ps),
      maxP: Math.max(...ps),
    };
  }, [targetPts]);

  if (!histPoints.length) {
    return (
      <div className="pfa-body">
        <div className="pfa-cold-empty">
          近 {section.lookback_days} 天暂无已配对的{market === 'real_time' ? '实时' : '日前'}量价历史样本
        </div>
      </div>
    );
  }

  return (
    <div className="pfa-body">
      <dl className="price-stats pfa-kpi-grid">
        <div>
          <dt>拟合优度 R²</dt>
          <dd className={fit && fit.r2 >= 0.45 ? 'spread' : ''}>
            <span>{fit ? fit.r2.toFixed(2) : '—'}</span>
            <small>{fit ? `${fit.n_days} 天 · ${fit.n_points} 时段` : `${histPoints.length} 时段`}</small>
          </dd>
        </div>
        <div>
          <dt>边际斜率</dt>
          <dd>
            <span>
              {fit ? fmtSigned(fit.slope, 1) : '—'}
              {fit && <em className="pf-kpi-unit">元/GW</em>}
            </span>
            <small>{fit?.pearson_r != null ? `相关系数 r = ${fit.pearson_r.toFixed(2)}` : '样本偏少'}</small>
          </dd>
        </div>
        <div>
          <dt>横轴口径</dt>
          <dd>
            <span className="pfa-driver-val">{section.metric_label}</span>
            <small>近 {section.lookback_days} 天 · {market === 'real_time' ? '实时出清' : '日前出清'}</small>
          </dd>
        </div>
        <div>
          <dt>明日落点区间</dt>
          <dd>
            <span>
              {targetXRange ? `${targetXRange.minX.toFixed(1)}–${targetXRange.maxX.toFixed(1)}` : '—'}
              {targetXRange && <em className="pf-kpi-unit">GW</em>}
            </span>
            <small>{targetXRange ? `P50 ${targetXRange.minP.toFixed(0)}–${targetXRange.maxP.toFixed(0)} 元` : '—'}</small>
          </dd>
        </div>
      </dl>

      <div className="pf-chart-box">
        <div className="pf-chart-legend">
          <span><i className="pfa-lg-dot pfa-c-valley" />午谷 10–15h</span>
          <span><i className="pfa-lg-dot pfa-c-peak" />晚峰 17–21h</span>
          <span><i className="pfa-lg-dot pfa-c-other" />其余时段</span>
          <span><i className="pfa-lg-line pfa-c-bid" />分位供给曲线</span>
          <span><i className="pfa-lg-dot pfa-c-target" />明日预测落点</span>
          {hovered && (
            <div className="pf-hover-readout">
              {hovered.kind === 'target' ? (
                <>
                  <strong>明日 {String(hovered.pt.h).padStart(2, '0')}:00</strong>
                  <span>{section.metric_label} <b>{hovered.pt.x.toFixed(2)}</b> GW</span>
                  <span>P50 <b>{hovered.pt.p50.toFixed(0)}</b> 元</span>
                </>
              ) : (
                <>
                  <strong>{hovered.pt.d} {String(hovered.pt.h).padStart(2, '0')}:00</strong>
                  <span>{section.metric_label} <b>{hovered.pt.x.toFixed(2)}</b> GW</span>
                  <span>实盘 <b>{hovered.yVal.toFixed(0)}</b> 元</span>
                  {onInspectDate && (
                    <button
                      type="button"
                      className="pf-analog-jump"
                      onClick={() => onInspectDate(areaCode, hovered.pt.d)}
                    >
                      查看当日
                    </button>
                  )}
                </>
              )}
            </div>
          )}
        </div>

        <ChartFrame
          height={250}
          bordered
          ariaLabel={`${areaName} ${section.metric_label} 与电价历史散点拟合`}
          leftAxis={
            <>
              {yTicks.map((v) => (
                <span key={v} style={{ top: axisTop(py(v)) }}>
                  {fmtAxisNum(v)}
                </span>
              ))}
            </>
          }
          leftAxisWidth={42}
          leftAxisPositioned
          axisGap={0}
          xLabels={xTicks.map((v) => `${fmtAxisNum(v)} GW`)}
          onPointerMove={onMove}
          onPointerDown={onMove}
          onPointerLeave={() => setHovered(null)}
        >
          {yTicks.map((v) => (
            <line
              key={`gy-${v}`}
              x1={0}
              x2={100}
              y1={py(v)}
              y2={py(v)}
              stroke={v === 0 ? 'rgba(245,63,63,0.45)' : 'rgba(134,144,156,0.18)'}
              strokeWidth={v === 0 ? 0.5 : 0.3}
              vectorEffect="non-scaling-stroke"
            />
          ))}
          {xTicks.map((v) => (
            <line
              key={`gx-${v}`}
              x1={px(v)}
              x2={px(v)}
              y1={0}
              y2={100}
              stroke="rgba(134,144,156,0.15)"
              strokeWidth={0.3}
              vectorEffect="non-scaling-stroke"
            />
          ))}

          {/* P25-P75 分位带与线性参考线 */}
          {curveBandPath && <path d={curveBandPath} fill="rgba(22, 93, 255, 0.10)" />}
          {fit && (
            <line
              x1={px(fit.line[0][0])}
              y1={py(fit.line[0][1])}
              x2={px(fit.line[1][0])}
              y2={py(fit.line[1][1])}
              stroke="#94a3b8"
              strokeWidth={1.2}
              strokeDasharray="3 2.5"
              vectorEffect="non-scaling-stroke"
            />
          )}

          {/* 历史小时散点（按时段聚合为 3 条 path，圆形不随宽高比拉伸） */}
          {otherDots && (
            <path d={otherDots} fill="none" stroke="#94a3b8" strokeWidth={4.5} strokeLinecap="round" strokeOpacity={0.42} vectorEffect="non-scaling-stroke" />
          )}
          {valleyDots && (
            <path d={valleyDots} fill="none" stroke="#0fc6c2" strokeWidth={5} strokeLinecap="round" strokeOpacity={0.58} vectorEffect="non-scaling-stroke" />
          )}
          {peakDots && (
            <path d={peakDots} fill="none" stroke="#f53f3f" strokeWidth={5} strokeLinecap="round" strokeOpacity={0.55} vectorEffect="non-scaling-stroke" />
          )}

          {/* 中位数分位供给曲线 */}
          {curveMedPath && (
            <path d={curveMedPath} fill="none" stroke="#165dff" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
          )}

          {/* 明日 24h 预测轨迹投影 */}
          {targetLinePath && (
            <path d={targetLinePath} fill="none" stroke="#ff7d00" strokeWidth={1.3} strokeOpacity={0.7} vectorEffect="non-scaling-stroke" />
          )}
          {targetDotsPath && (
            <path d={targetDotsPath} fill="none" stroke="#ff7d00" strokeWidth={6.5} strokeLinecap="round" vectorEffect="non-scaling-stroke" />
          )}

          {/* 悬停高亮圈 */}
          {hovered && (
            <path
              d={`M${px(hovered.pt.x).toFixed(2)},${py(hovered.kind === 'target' ? hovered.pt.p50 : hovered.yVal).toFixed(2)}h0.001`}
              fill="none"
              stroke="#1d2129"
              strokeWidth={10}
              strokeLinecap="round"
              vectorEffect="non-scaling-stroke"
            />
          )}
        </ChartFrame>
      </div>
    </div>
  );
}

export default function ForecastAnalysisCard({
  areaCode,
  areaName,
  targetDate,
  model,
  onInspectDate,
}: {
  areaCode: string;
  areaName: string;
  targetDate: string;
  model: ForecastFocus['model'];
  onInspectDate?: (areaCode: string, date: string) => void;
}) {
  const [tab, setTab] = useState<AnalysisTab>('bidding');
  const [driftMetric, setDriftMetric] = useState<DriftMetricKey>('price_p50');
  const [compareMode, setCompareMode] = useState<'prev' | 'first'>('prev');
  const [scatterMarket, setScatterMarket] = useState<'day_ahead' | 'real_time'>('day_ahead');
  const [lookbackDays, setLookbackDays] = useState<30 | 45 | 60>(45);

  const reqKey = [areaCode, targetDate, model, lookbackDays].join('/');
  const [state, setState] = useState<{ key: string; data?: ForecastAnalysisResponse; error?: string }>();
  const data = state?.key === reqKey ? state.data : null;
  const error = state?.key === reqKey ? state.error : null;

  useEffect(() => {
    const abort = new AbortController();
    const qs = new URLSearchParams({
      area_code: areaCode,
      date: targetDate,
      model,
      lookback_days: String(lookbackDays),
    });
    fetchJson<ForecastAnalysisResponse>(`/api/price/forecast-analysis?${qs.toString()}`, {
      signal: abort.signal,
      timeout: 20000,
    })
      .then((res) => {
        if (abort.signal.aborted) return;
        if (!res?.bidding_space?.hourly?.length || !res?.drift?.revisions || !res?.scatter) {
          throw new Error('供需与漂移分析数据不完整');
        }
        setState({ key: reqKey, data: res });
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setState({ key: reqKey, error: (e as Error).message });
        }
      });
    return () => abort.abort();
  }, [reqKey, areaCode, targetDate, model, lookbackDays]);

  const revCount = data?.drift.revision_count ?? 0;

  return (
    <section className="price-card pfa-card">
      <div className="price-section-head pf-lower-head">
        <div className="pf-lower-left">
          <h2>{areaName} 供需与漂移</h2>
          <div className="nexus-model-tabs" role="tablist" aria-label="单省深度分析视图">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'bidding'}
              className={tab === 'bidding' ? 'active' : ''}
              onClick={() => setTab('bidding')}
            >
              竞价空间拆解
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'drift'}
              className={tab === 'drift' ? 'active' : ''}
              onClick={() => setTab('drift')}
            >
              起报漂移{revCount >= 2 ? ` (${revCount}批)` : ''}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'scatter'}
              className={tab === 'scatter' ? 'active' : ''}
              onClick={() => setTab('scatter')}
            >
              量价散点
            </button>
          </div>
        </div>

        {tab === 'drift' && (
          <div className="pf-lower-actions">
            <div className="pf-rank-filters" role="group" aria-label="漂移指标">
              {DRIFT_METRICS.map((m) => (
                <button
                  key={m.key}
                  type="button"
                  className={driftMetric === m.key ? 'active' : ''}
                  onClick={() => setDriftMetric(m.key)}
                >
                  {m.label}
                </button>
              ))}
            </div>
            {revCount >= 3 && (
              <div className="pf-rank-filters" role="group" aria-label="对比基准">
                <button
                  type="button"
                  className={compareMode === 'prev' ? 'active' : ''}
                  onClick={() => setCompareMode('prev')}
                >
                  较上一报
                </button>
                <button
                  type="button"
                  className={compareMode === 'first' ? 'active' : ''}
                  onClick={() => setCompareMode('first')}
                >
                  较首报
                </button>
              </div>
            )}
          </div>
        )}

        {tab === 'scatter' && (
          <div className="pf-lower-actions">
            <div className="pf-rank-filters" role="group" aria-label="价格口径">
              <button
                type="button"
                className={scatterMarket === 'day_ahead' ? 'active' : ''}
                onClick={() => setScatterMarket('day_ahead')}
              >
                日前
              </button>
              <button
                type="button"
                className={scatterMarket === 'real_time' ? 'active' : ''}
                onClick={() => setScatterMarket('real_time')}
              >
                实时
              </button>
            </div>
            <div className="pf-rank-filters" role="group" aria-label="历史窗口">
              {([30, 45, 60] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  className={lookbackDays === d ? 'active' : ''}
                  onClick={() => setLookbackDays(d)}
                >
                  {d}天
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {error && <div className="price-error" role="alert">{error}</div>}
      {!error && !data && <div className="price-empty">正在加载单省供需与漂移数据…</div>}
      {data && tab === 'bidding' && <BiddingSpaceView section={data.bidding_space} areaName={data.name} />}
      {data && tab === 'drift' && (
        <ForecastDriftView
          section={data.drift}
          areaName={data.name}
          metric={driftMetric}
          compareMode={compareMode}
        />
      )}
      {data && tab === 'scatter' && (
        <PriceScatterView
          section={data.scatter}
          areaCode={data.area_code}
          areaName={data.name}
          market={scatterMarket}
          onInspectDate={onInspectDate}
        />
      )}
    </section>
  );
}
