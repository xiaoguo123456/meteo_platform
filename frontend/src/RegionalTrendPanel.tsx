import { useMemo, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import type { OutlookCatalogPoint, ProvinceForecast } from './PowerOutlookMap';

export type RegionalPowerPoint = {
  time: string;
  p10_kw: number;
  p50_kw: number;
  p90_kw: number;
  ramp_kw: number;
  confidence: number;
};

export type RegionSummaryItem = {
  region: string;
  stationCount: number;
  capacity: number;
  p10: number;
  p50: number;
  p90: number;
  ramp: number;
  confidence: number;
  series: RegionalPowerPoint[];
  windKw: number | null;
  solarKw: number | null;
};

export type TrendChartMode = 'power' | 'cf' | 'stack';
export type TrendSideView = 'ranking' | 'table';

const REGION_PALETTE: Record<string, string> = {
  西北: '#165dff',
  华北: '#009a29',
  华东: '#ff7d00',
  西南: '#722ed1',
  华中: '#0ea5e9',
  华南: '#e11d48',
  东北: '#64748b',
  其他: '#94a3b8',
};

const FALLBACK_COLORS = ['#165dff', '#009a29', '#ff7d00', '#722ed1', '#0ea5e9', '#e11d48', '#64748b', '#94a3b8'];

export function colorForRegion(region: string, index = 0): string {
  return REGION_PALETTE[region] ?? FALLBACK_COLORS[index % FALLBACK_COLORS.length];
}

const mwStr = (kw: number | undefined, d = 1) => (kw == null ? '—' : (kw / 1000).toFixed(d));
const gwStr = (kw: number | undefined, d = 2) => (kw == null ? '—' : (kw / 1_000_000).toFixed(d));

const compactPower = (kw: number | undefined) => {
  if (kw == null) return '—';
  const m = kw / 1000;
  if (Math.abs(m) >= 1000) return `${(m / 1000).toFixed(1)} GW`;
  return `${m.toFixed(0)} MW`;
};

const signedCompactPower = (kw: number | undefined) => {
  if (kw == null) return '—';
  const prefix = kw >= 0 ? '+' : '-';
  return `${prefix}${compactPower(Math.abs(kw))}`;
};

const signedMwStr = (kw: number | undefined) =>
  kw == null ? '—' : `${kw >= 0 ? '+' : ''}${mwStr(kw)} MW`;

const utilizationOf = (p50Kw: number, capacityKw: number) =>
  capacityKw > 0 ? Math.max(0, Math.min(100, (p50Kw / capacityKw) * 100)) : 0;

const shortHour = (value: string | undefined) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', {
        hour: '2-digit',
        hour12: false,
        timeZone: 'Asia/Shanghai',
      }).format(new Date(value))
    : '—';

const timeLabel = (value: string | undefined) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', {
        month: 'numeric',
        day: 'numeric',
        hour: '2-digit',
        hour12: false,
        timeZone: 'Asia/Shanghai',
      }).format(new Date(value))
    : '—';

const regionForProvinceName = (province: string) =>
  province.includes('新疆') ||
  province.includes('西藏') ||
  province.includes('青海') ||
  province.includes('甘肃') ||
  province.includes('宁夏') ||
  province.includes('陕西') ||
  province.includes('内蒙古')
    ? '西北'
    : province.includes('北京') ||
        province.includes('天津') ||
        province.includes('河北') ||
        province.includes('山西') ||
        province.includes('山东')
      ? '华北'
      : province.includes('辽宁') || province.includes('吉林') || province.includes('黑龙江')
        ? '东北'
        : province.includes('江苏') ||
            province.includes('浙江') ||
            province.includes('上海') ||
            province.includes('安徽') ||
            province.includes('福建') ||
            province.includes('江西')
          ? '华东'
          : province.includes('河南') || province.includes('湖北') || province.includes('湖南')
            ? '华中'
            : province.includes('广东') ||
                province.includes('广西') ||
                province.includes('海南') ||
                province.includes('香港') ||
                province.includes('澳门') ||
                province.includes('台湾')
              ? '华南'
              : province.includes('四川') ||
                  province.includes('重庆') ||
                  province.includes('贵州') ||
                  province.includes('云南')
                ? '西南'
                : '其他';

export function buildRegionWindSolarMap(
  provinces: ProvinceForecast[] | undefined,
  timeIndex: number,
): Map<string, { windKw: number; solarKw: number }> {
  const map = new Map<string, { windKw: number; solarKw: number }>();
  if (!provinces?.length) return map;
  for (const prov of provinces) {
    const reg = prov.region || regionForProvinceName(prov.province);
    const pt = prov.series[Math.min(timeIndex, Math.max(prov.series.length - 1, 0))];
    if (!pt) continue;
    const prev = map.get(reg) ?? { windKw: 0, solarKw: 0 };
    prev.windKw += pt.wind_kw ?? 0;
    prev.solarKw += pt.solar_kw ?? 0;
    map.set(reg, prev);
  }
  return map;
}

const catalogRegionCount = (points: OutlookCatalogPoint[], region: string) =>
  points.filter((item) => regionForProvinceName(item.province) === region).length;

/**
 * Right-rail compact card displaying the currently focused region,
 * quick region switcher pills (sorted descending by output),
 * key metrics, wind/solar mix, and an interactive 24h mini trend chart.
 */
export function SelectedRegionRailCard({
  regions,
  catalogPoints,
  selectedRegion,
  timeIndex,
  onSelectRegion,
  onSelectTimeIndex,
  onOpenComparison,
}: {
  regions: RegionSummaryItem[];
  catalogPoints: OutlookCatalogPoint[];
  selectedRegion: string;
  timeIndex: number;
  onSelectRegion: (region: string) => void;
  onSelectTimeIndex: (index: number) => void;
  onOpenComparison: () => void;
}) {
  const sortedByPower = useMemo(
    () => [...regions].sort((a, b) => b.p50 - a.p50),
    [regions],
  );
  const totalPower = useMemo(
    () => sortedByPower.reduce((sum, item) => sum + item.p50, 0),
    [sortedByPower],
  );
  const activeIndex = Math.max(
    0,
    sortedByPower.findIndex((item) => item.region === selectedRegion),
  );
  const active = sortedByPower[activeIndex] ?? sortedByPower[0];

  if (!active) return null;

  const color = colorForRegion(active.region, activeIndex);
  const sharePct = totalPower > 0 ? Math.round((active.p50 / totalPower) * 100) : 0;
  const cfPct = utilizationOf(active.p50, active.capacity);
  const stationCount = active.stationCount || catalogRegionCount(catalogPoints, active.region);
  const series = active.series;
  const clampedIdx = Math.min(timeIndex, Math.max(0, series.length - 1));
  const peakKw = series.length ? Math.max(...series.map((p) => p.p50_kw)) : active.p50;

  const hasMix =
    active.windKw != null &&
    active.solarKw != null &&
    active.windKw + active.solarKw > 0;
  const windShare = hasMix
    ? Math.round(((active.windKw ?? 0) / ((active.windKw ?? 0) + (active.solarKw ?? 0))) * 100)
    : 0;
  const solarShare = hasMix ? 100 - windShare : 0;

  // Mini SVG coordinates matching right-rail width (viewBox 0 0 350 74)
  const W = 350;
  const H = 74;
  const padL = 4;
  const padR = 4;
  const padT = 8;
  const padB = 16;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const values = series.flatMap((pt) => [pt.p10_kw, pt.p90_kw, pt.p50_kw]);
  const maxVal = Math.max(...values, 1);
  const minVal = Math.min(...values, 0);
  const range = Math.max(maxVal - minVal, 1);
  const xAt = (i: number) => padL + (series.length <= 1 ? 0 : (i / (series.length - 1)) * pw);
  const yAt = (v: number) => padT + ph - ((v - minVal) / range) * ph;

  const linePath = series
    .map((pt, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(pt.p50_kw).toFixed(1)}`)
    .join(' ');
  const bandPath =
    series.length > 1
      ? `${series.map((pt, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(pt.p90_kw).toFixed(1)}`).join(' ')} ${[
          ...series,
        ]
          .reverse()
          .map((pt, ri) => `L${xAt(series.length - 1 - ri).toFixed(1)},${yAt(pt.p10_kw).toFixed(1)}`)
          .join(' ')} Z`
      : '';

  const curPt = series[clampedIdx];
  const curX = xAt(clampedIdx);
  const curY = curPt ? yAt(curPt.p50_kw) : padT + ph;

  const handleMiniClick = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (series.length <= 1) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const frac = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    onSelectTimeIndex(Math.round(frac * (series.length - 1)));
  };

  return (
    <article className="outlook-card outlook-region-rail-card" aria-label="当前选中区域速览">
      <div className="outlook-card-head outlook-rail-head">
        <div>
          <span className="outlook-card-kicker">SELECTED REGION · 区域速览</span>
          <h2 className="outlook-rail-title">
            <i className="outlook-region-dot" style={{ background: color }} />
            {active.region}区域
            <span className="outlook-rail-rank-badge">
              #{String(activeIndex + 1).padStart(2, '0')} · 占 {sharePct}%
            </span>
          </h2>
        </div>
        <span className="outlook-time">集中式 {stationCount.toLocaleString('zh-CN')} 座</span>
      </div>

      <div className="outlook-region-pills" role="tablist" aria-label="按当前出力排序快速切换大区">
        {sortedByPower.map((item, idx) => {
          const isCurrent = item.region === active.region;
          const dotColor = colorForRegion(item.region, idx);
          return (
            <button
              key={item.region}
              type="button"
              role="tab"
              aria-selected={isCurrent}
              className={`outlook-region-pill ${isCurrent ? 'active' : ''}`}
              onClick={() => onSelectRegion(item.region)}
              title={`${item.region} · 当前 ${compactPower(item.p50)}`}
            >
              <i style={{ background: dotColor }} />
              <span>{item.region}</span>
            </button>
          );
        })}
      </div>

      <div className="outlook-rail-metrics">
        <div>
          <span>当前出力</span>
          <strong>{compactPower(active.p50)}</strong>
          <em>利用率 {cfPct.toFixed(1)}%</em>
        </div>
        <div>
          <span>纳入容量</span>
          <strong>{gwStr(active.capacity, 1)} GW</strong>
          <em>一致性 {active.confidence}%</em>
        </div>
        <div className={active.ramp < 0 ? 'down' : 'up'}>
          <span>未来 1h</span>
          <strong>{signedCompactPower(active.ramp)}</strong>
          <em>24h 峰 {compactPower(peakKw)}</em>
        </div>
      </div>

      {hasMix && (
        <div className="outlook-rail-mix" aria-label="区域风光实时结构">
          <div className="outlook-rail-mix-bar">
            <span className="wind" style={{ width: `${windShare}%` }} />
            <span className="solar" style={{ width: `${solarShare}%` }} />
          </div>
          <div className="outlook-rail-mix-labels">
            <span>
              <i className="wind" />风电 {windShare}% ({compactPower(active.windKw ?? 0)})
            </span>
            <span>
              <i className="solar" />光伏 {solarShare}% ({compactPower(active.solarKw ?? 0)})
            </span>
          </div>
        </div>
      )}

      {series.length > 1 && (
        <div className="outlook-rail-spark">
          <div className="outlook-rail-spark-head">
            <span>24h 集合走势（P10—P90）</span>
            <span>{timeLabel(curPt?.time)}</span>
          </div>
          <svg
            viewBox={`0 0 ${W} ${H}`}
            className="outlook-rail-spark-svg"
            aria-label={`${active.region}区域未来24小时功率预测曲线`}
            onPointerDown={handleMiniClick}
          >
            <line x1={padL} x2={W - padR} y1={padT + ph} y2={padT + ph} stroke="#e5e6eb" strokeWidth="1" />
            <line
              x1={padL}
              x2={W - padR}
              y1={padT + ph / 2}
              y2={padT + ph / 2}
              stroke="#f2f3f5"
              strokeDasharray="3 3"
              strokeWidth="1"
            />
            {bandPath && <path d={bandPath} fill={color} fillOpacity="0.14" />}
            <path
              d={linePath}
              fill="none"
              stroke={color}
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <line
              x1={curX}
              x2={curX}
              y1={padT}
              y2={padT + ph}
              stroke={color}
              strokeOpacity="0.45"
              strokeDasharray="2 2"
              strokeWidth="1.2"
            />
            <circle cx={curX} cy={curY} r="3.8" fill="#ffffff" stroke={color} strokeWidth="2.2" />
            <text x={padL} y={H - 3} fontSize="10" fill="#86909c">
              {shortHour(series[0]?.time)}
            </text>
            <text x={W / 2} y={H - 3} textAnchor="middle" fontSize="10" fill="#86909c">
              {shortHour(series[Math.floor(series.length / 2)]?.time)}
            </text>
            <text x={W - padR} y={H - 3} textAnchor="end" fontSize="10" fill="#86909c">
              {shortHour(series[series.length - 1]?.time)}
            </text>
          </svg>
        </div>
      )}

      <button type="button" className="outlook-rail-jump" onClick={onOpenComparison}>
        <span>对比各区域 24h 折线走势与完整排名</span>
        <span aria-hidden="true">▾</span>
      </button>
    </article>
  );
}

/**
 * Full-width interactive 24h multi-region power trend chart paired with
 * a live time-synced descending regional ranking (or detail table).
 */
export function RegionalTrendPanel({
  regions,
  catalogPoints,
  selectedRegion,
  timeIndex,
  onSelectRegion,
  onSelectTimeIndex,
}: {
  regions: RegionSummaryItem[];
  catalogPoints: OutlookCatalogPoint[];
  selectedRegion: string;
  timeIndex: number;
  onSelectRegion: (region: string) => void;
  onSelectTimeIndex: (index: number) => void;
}) {
  const [mode, setMode] = useState<TrendChartMode>('power');
  const [sideView, setSideView] = useState<TrendSideView>('ranking');
  const [hoveredRegion, setHoveredRegion] = useState<string | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const draggingRef = useRef(false);

  // Assign stable color per region based on name
  const validRegions = useMemo(
    () => regions.filter((r) => r.series.length > 0),
    [regions],
  );

  // Time axis from longest series
  const timeAxis = useMemo(() => {
    const longest = validRegions.reduce<RegionalPowerPoint[]>(
      (best, r) => (r.series.length > best.length ? r.series : best),
      [],
    );
    return longest.map((pt) => pt.time);
  }, [validRegions]);

  const seriesLen = timeAxis.length;
  const clampedIdx = Math.min(timeIndex, Math.max(0, seriesLen - 1));

  // Real descending sort at the current timeIndex!
  const rankedRegions = useMemo(() => {
    return [...validRegions].sort((a, b) => {
      if (mode === 'cf') {
        return utilizationOf(b.p50, b.capacity) - utilizationOf(a.p50, a.capacity);
      }
      return b.p50 - a.p50;
    });
  }, [validRegions, mode]);

  // Stable stacking order (largest average output at bottom so stack silhouettes don't jump)
  const stackedOrder = useMemo(() => {
    return [...validRegions].sort((a, b) => {
      const avgA = a.series.reduce((s, pt) => s + pt.p50_kw, 0) / Math.max(a.series.length, 1);
      const avgB = b.series.reduce((s, pt) => s + pt.p50_kw, 0) / Math.max(b.series.length, 1);
      return avgB - avgA;
    });
  }, [validRegions]);

  const totalPowerAtT = useMemo(
    () => rankedRegions.reduce((sum, item) => sum + item.p50, 0),
    [rankedRegions],
  );

  const focusedName =
    hoveredRegion && validRegions.some((r) => r.region === hoveredRegion)
      ? hoveredRegion
      : validRegions.some((r) => r.region === selectedRegion)
        ? selectedRegion
        : rankedRegions[0]?.region ?? '';

  const focusedItem =
    rankedRegions.find((r) => r.region === focusedName) ?? rankedRegions[0];
  const focusedRank =
    rankedRegions.findIndex((r) => r.region === focusedItem?.region) + 1;

  // Chart layout constants (crisp 680x276 coordinate space)
  const W = 680;
  const H = 276;
  const PAD = { t: 22, r: 18, b: 30, l: 62 };
  const PW = W - PAD.l - PAD.r;
  const PH = H - PAD.t - PAD.b;

  const xOf = (idx: number) =>
    PAD.l + (seriesLen <= 1 ? 0 : (idx / (seriesLen - 1)) * PW);

  const maxY = useMemo(() => {
    if (!validRegions.length || !seriesLen) return 100;
    if (mode === 'cf') {
      const peakCf = Math.max(
        ...validRegions.flatMap((r) =>
          r.series.map((pt) => utilizationOf(pt.p50_kw, r.capacity)),
        ),
        20,
      );
      return Math.min(100, Math.ceil(peakCf / 20) * 20);
    }
    if (mode === 'stack') {
      const totals = Array.from({ length: seriesLen }, (_, i) =>
        validRegions.reduce((s, r) => s + (r.series[i]?.p50_kw ?? 0) / 1_000_000, 0),
      );
      const peak = Math.max(...totals, 10);
      const step = peak >= 320 ? 160 : peak >= 160 ? 80 : peak >= 40 ? 40 : 20;
      return Math.ceil(peak / step) * step;
    }
    const peakGw = Math.max(
      ...validRegions.flatMap((r) =>
        r.series.map((pt) => Math.max(pt.p50_kw, r.region === focusedName ? pt.p90_kw : pt.p50_kw) / 1_000_000),
      ),
      10,
    );
    const step = peakGw >= 240 ? 80 : peakGw >= 80 ? 40 : peakGw >= 20 ? 20 : 8;
    return Math.ceil(peakGw / step) * step;
  }, [validRegions, seriesLen, mode, focusedName]);

  const yOf = (val: number) =>
    PAD.t + PH - (Math.max(0, Math.min(val, maxY)) / Math.max(maxY, 1)) * PH;

  const updateTimeFromClientX = (clientX: number) => {
    const svg = svgRef.current;
    if (!svg || seriesLen <= 1) return;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0) return;
    const relX = ((clientX - rect.left) / rect.width) * W;
    const frac = Math.max(0, Math.min(1, (relX - PAD.l) / PW));
    const nextIdx = Math.round(frac * (seriesLen - 1));
    if (nextIdx !== clampedIdx) {
      onSelectTimeIndex(nextIdx);
    }
  };

  const handlePointerDown = (e: ReactPointerEvent<SVGSVGElement>) => {
    draggingRef.current = true;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    updateTimeFromClientX(e.clientX);
  };

  const handlePointerMove = (e: ReactPointerEvent<SVGSVGElement>) => {
    if (!draggingRef.current) return;
    updateTimeFromClientX(e.clientX);
  };

  const handlePointerUp = (e: ReactPointerEvent<SVGSVGElement>) => {
    draggingRef.current = false;
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
  };

  // X-axis tick indices (5 evenly distributed ticks)
  const xTickIndices = useMemo(() => {
    if (seriesLen <= 1) return [0];
    const count = Math.min(6, seriesLen);
    const set = new Set<number>();
    for (let k = 0; k < count; k++) {
      set.add(Math.round((k / (count - 1)) * (seriesLen - 1)));
    }
    return Array.from(set).sort((a, b) => a - b);
  }, [seriesLen]);

  // Stacked polygons in stack mode
  const stackedShapes = useMemo(() => {
    if (mode !== 'stack' || !seriesLen) return [];
    const cumPrev = new Array<number>(seriesLen).fill(0);
    return stackedOrder.map((reg, idx) => {
      const cumNext = cumPrev.map((v, i) => v + (reg.series[i]?.p50_kw ?? 0) / 1_000_000);
      const topPts = cumNext
        .map((v, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`)
        .join(' ');
      const botPts = [...cumPrev]
        .reverse()
        .map((v, ri) => {
          const i = seriesLen - 1 - ri;
          return `L${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`;
        })
        .join(' ');
      const path = `${topPts} ${botPts} Z`;
      const topLine = topPts;
      for (let i = 0; i < seriesLen; i++) cumPrev[i] = cumNext[i];
      return {
        region: reg.region,
        color: colorForRegion(reg.region, idx),
        path,
        topLine,
      };
    });
  }, [mode, seriesLen, stackedOrder, maxY]);

  if (!validRegions.length) {
    return <div className="outlook-empty">暂无区域 24 小时功率序列数据</div>;
  }

  const maxRankMetric =
    mode === 'cf'
      ? Math.max(...rankedRegions.map((r) => utilizationOf(r.p50, r.capacity)), 1)
      : Math.max(...rankedRegions.map((r) => r.p50), 1);

  const cursorX = xOf(clampedIdx);
  const currentTimeStr = timeLabel(timeAxis[clampedIdx]);

  return (
    <div className="outlook-regional-trend">
      <div className="outlook-rt-toolbar">
        <div className="outlook-rt-modes" role="tablist" aria-label="区域折线图维度">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'power'}
            className={mode === 'power' ? 'active' : ''}
            onClick={() => setMode('power')}
          >
            出力折线 (GW)
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'cf'}
            className={mode === 'cf' ? 'active' : ''}
            onClick={() => setMode('cf')}
          >
            装机利用率 (%)
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'stack'}
            className={mode === 'stack' ? 'active' : ''}
            onClick={() => setMode('stack')}
          >
            堆叠贡献
          </button>
        </div>

        <div className="outlook-rt-toolbar-right">
          <span className="outlook-rt-summary">
            {currentTimeStr} · 集中式合计 <b>{compactPower(totalPowerAtT)}</b>
          </span>
          <div className="outlook-mini-switch" role="tablist" aria-label="区域排名视图">
            <button
              type="button"
              role="tab"
              aria-selected={sideView === 'ranking'}
              className={sideView === 'ranking' ? 'active' : ''}
              onClick={() => setSideView('ranking')}
            >
              走势 + 排名
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sideView === 'table'}
              className={sideView === 'table' ? 'active' : ''}
              onClick={() => setSideView('table')}
            >
              明细表
            </button>
          </div>
        </div>
      </div>

      {sideView === 'ranking' ? (
        <div className="outlook-rt-grid">
          <div className="outlook-rt-chart-col">
            <div className="outlook-rt-svg-wrap">
              <svg
                ref={svgRef}
                viewBox={`0 0 ${W} ${H}`}
                className="outlook-rt-svg"
                aria-label="各区域24小时新能源功率预测折线图"
                onPointerDown={handlePointerDown}
                onPointerMove={handlePointerMove}
                onPointerUp={handlePointerUp}
                onPointerCancel={handlePointerUp}
              >
                {/* Y-axis gridlines & labels */}
                {[0, 0.25, 0.5, 0.75, 1].map((t) => {
                  const val = maxY * t;
                  const y = yOf(val);
                  const tickText =
                    mode === 'cf'
                      ? `${Math.round(val)}%`
                      : val === 0
                        ? '0'
                        : `${Number.isInteger(val) ? val : val.toFixed(1)} GW`;
                  return (
                    <g key={t}>
                      <line
                        x1={PAD.l}
                        x2={W - PAD.r}
                        y1={y}
                        y2={y}
                        stroke={t === 0 ? '#e5e6eb' : '#f2f3f5'}
                        strokeDasharray={t === 0 ? undefined : '3 3'}
                        strokeWidth="1"
                      />
                      <text
                        x={PAD.l - 8}
                        y={y + 4}
                        textAnchor="end"
                        fontSize="11"
                        fill="#86909c"
                        className="outlook-rt-axis-text"
                      >
                        {tickText}
                      </text>
                    </g>
                  );
                })}

                {/* Curves or Stacked Areas */}
                {mode === 'stack' ? (
                  <g>
                    {stackedShapes.map((shape) => {
                      const isFocus = shape.region === focusedName;
                      return (
                        <g
                          key={shape.region}
                          className="outlook-rt-series"
                          onPointerEnter={() => setHoveredRegion(shape.region)}
                          onPointerLeave={() => setHoveredRegion(null)}
                          onClick={() => onSelectRegion(shape.region)}
                        >
                          <path
                            d={shape.path}
                            fill={shape.color}
                            fillOpacity={isFocus ? 0.5 : 0.16}
                          />
                          <path
                            d={shape.topLine}
                            fill="none"
                            stroke={shape.color}
                            strokeWidth={isFocus ? 2 : 0.9}
                            strokeOpacity={isFocus ? 1 : 0.5}
                          />
                        </g>
                      );
                    })}
                  </g>
                ) : (
                  <g>
                    {/* Inactive curves first, focused curve last so it stays on top */}
                    {[
                      ...rankedRegions.filter((r) => r.region !== focusedName),
                      ...(focusedItem ? [focusedItem] : []),
                    ].map((reg) => {
                      const isFocus = reg.region === focusedName;
                      const color = colorForRegion(reg.region);
                      const vals = reg.series.map((pt) =>
                        mode === 'cf'
                          ? utilizationOf(pt.p50_kw, reg.capacity)
                          : pt.p50_kw / 1_000_000,
                      );
                      const line = vals
                        .map((v, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`)
                        .join(' ');
                      const pBand =
                        isFocus && mode === 'power' && reg.series.length > 1
                          ? `${reg.series
                              .map((pt, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(pt.p90_kw / 1_000_000).toFixed(1)}`)
                              .join(' ')} ${[...reg.series]
                              .reverse()
                              .map((pt, ri) => `L${xOf(reg.series.length - 1 - ri).toFixed(1)},${yOf(pt.p10_kw / 1_000_000).toFixed(1)}`)
                              .join(' ')} Z`
                          : '';
                      const cfArea =
                        isFocus && mode === 'cf' && vals.length > 1
                          ? `${line} L${xOf(vals.length - 1).toFixed(1)},${yOf(0).toFixed(1)} L${xOf(0).toFixed(1)},${yOf(0).toFixed(1)} Z`
                          : '';
                      const curVal = vals[Math.min(clampedIdx, vals.length - 1)] ?? 0;

                      return (
                        <g key={reg.region} className="outlook-rt-series">
                          {pBand && <path d={pBand} fill={color} fillOpacity="0.14" />}
                          {cfArea && <path d={cfArea} fill={color} fillOpacity="0.1" />}
                          {/* Wide transparent hit target for easy hover/click */}
                          <path
                            d={line}
                            fill="none"
                            stroke="transparent"
                            strokeWidth="12"
                            onPointerEnter={() => setHoveredRegion(reg.region)}
                            onPointerLeave={() => setHoveredRegion(null)}
                            onClick={(e) => {
                              e.stopPropagation();
                              onSelectRegion(reg.region);
                            }}
                          />
                          <path
                            d={line}
                            fill="none"
                            stroke={color}
                            strokeWidth={isFocus ? 2.6 : 1.4}
                            strokeOpacity={isFocus ? 1 : 0.36}
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            style={{ pointerEvents: 'none' }}
                          />
                          {isFocus && (
                            <circle
                              cx={xOf(Math.min(clampedIdx, vals.length - 1))}
                              cy={yOf(curVal)}
                              r="4.5"
                              fill="#ffffff"
                              stroke={color}
                              strokeWidth="2.5"
                              style={{ pointerEvents: 'none' }}
                            />
                          )}
                        </g>
                      );
                    })}
                  </g>
                )}

                {/* Vertical active time cursor */}
                <line
                  x1={cursorX}
                  x2={cursorX}
                  y1={PAD.t}
                  y2={PAD.t + PH}
                  stroke="#165dff"
                  strokeOpacity="0.55"
                  strokeDasharray="3 3"
                  strokeWidth="1.3"
                  style={{ pointerEvents: 'none' }}
                />

                {/* Time cursor pill at top of guide */}
                <g
                  transform={`translate(${Math.max(PAD.l + 24, Math.min(W - PAD.r - 24, cursorX))}, 11)`}
                  style={{ pointerEvents: 'none' }}
                >
                  <rect x="-24" y="-9" width="48" height="16" rx="8" fill="#e8f3ff" stroke="#bedaff" strokeWidth="1" />
                  <text x="0" y="2.5" textAnchor="middle" fontSize="10" fontWeight="600" fill="#165dff">
                    {shortHour(timeAxis[clampedIdx])}
                  </text>
                </g>

                {/* X-axis hour labels */}
                {xTickIndices.map((idx) => (
                  <text
                    key={idx}
                    x={xOf(idx)}
                    y={H - 8}
                    textAnchor={idx === 0 ? 'start' : idx === seriesLen - 1 ? 'end' : 'middle'}
                    fontSize="11"
                    fill="#86909c"
                    className="outlook-rt-axis-text"
                  >
                    {shortHour(timeAxis[idx])}
                  </text>
                ))}
              </svg>
            </div>

            {/* Focused region readout bar underneath chart */}
            {focusedItem && (
              <div className="outlook-rt-focus-bar">
                <div className="outlook-rt-focus-id">
                  <i style={{ background: colorForRegion(focusedItem.region) }} />
                  <strong>{focusedItem.region}区域</strong>
                  <span className="outlook-rt-focus-rank">第 {focusedRank} 名</span>
                </div>
                <div className="outlook-rt-focus-stats">
                  <span>
                    P50 <b>{mwStr(focusedItem.p50)} MW</b>
                  </span>
                  <span>
                    P10—P90 <b>{mwStr(focusedItem.p10, 0)}—{mwStr(focusedItem.p90, 0)} MW</b>
                  </span>
                  <span>
                    利用率 <b>{utilizationOf(focusedItem.p50, focusedItem.capacity).toFixed(1)}%</b>
                  </span>
                  <span className={focusedItem.ramp < 0 ? 'down' : 'up'}>
                    1h <b>{signedMwStr(focusedItem.ramp)}</b>
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* Right column: Live time-synced descending ranking */}
          <div className="outlook-rt-rank-col" aria-label="区域功率实时排名">
            <div className="outlook-rt-rank-head">
              <span>{mode === 'cf' ? '实时排名（按利用率降序）' : '实时排名（按出力降序）'}</span>
              <span>{mode === 'cf' ? '利用率 · 1h变化' : '当前出力 · 1h变化'}</span>
            </div>
            <div className="outlook-rt-rank-list">
              {rankedRegions.map((item, idx) => {
                const isSelected = item.region === selectedRegion;
                const isFocused = item.region === focusedName;
                const color = colorForRegion(item.region, idx);
                const share = totalPowerAtT > 0 ? Math.round((item.p50 / totalPowerAtT) * 100) : 0;
                const cf = utilizationOf(item.p50, item.capacity);
                const barWidth =
                  mode === 'cf'
                    ? Math.max(4, (cf / Math.max(maxRankMetric, 1)) * 100)
                    : Math.max(4, (item.p50 / Math.max(maxRankMetric, 1)) * 100);
                const count = item.stationCount || catalogRegionCount(catalogPoints, item.region);

                return (
                  <button
                    key={item.region}
                    type="button"
                    className={`outlook-rt-rank-row ${isSelected ? 'active' : ''} ${isFocused && !isSelected ? 'is-hover' : ''}`}
                    onMouseEnter={() => setHoveredRegion(item.region)}
                    onMouseLeave={() => setHoveredRegion(null)}
                    onClick={() => onSelectRegion(item.region)}
                  >
                    <span className="outlook-rt-rank-idx">{String(idx + 1).padStart(2, '0')}</span>
                    <i className="outlook-rt-rank-dot" style={{ background: color }} />
                    <span className="outlook-rt-rank-name">
                      <strong>{item.region}</strong>
                      <small>
                        {count.toLocaleString('zh-CN')} 站 · {share}%
                      </small>
                    </span>
                    <span className="outlook-rt-rank-bar">
                      <i style={{ width: `${barWidth.toFixed(1)}%`, background: color }} />
                    </span>
                    <span className="outlook-rt-rank-val">
                      {mode === 'cf' ? `${cf.toFixed(1)}%` : compactPower(item.p50)}
                    </span>
                    <span className={`outlook-rt-rank-ramp ${item.ramp < 0 ? 'down' : ''}`}>
                      {signedCompactPower(item.ramp)}
                    </span>
                  </button>
                );
              })}
            </div>
            <div className="outlook-rt-rank-hint">
              拖动左侧折线可实时查看不同时刻排名变化 · 点击大区联动地图
            </div>
          </div>
        </div>
      ) : (
        <div className="outlook-rt-table-wrap" aria-label="各区域预测明细表">
          <table className="outlook-rt-detail-table">
            <thead>
              <tr>
                <th>排名</th>
                <th>区域</th>
                <th>当前出力 (P50)</th>
                <th>装机容量</th>
                <th>利用率</th>
                <th>全国占比</th>
                <th>未来 1h 变化</th>
                <th>P10—P90 区间</th>
                <th>一致</th>
              </tr>
            </thead>
            <tbody>
              {rankedRegions.map((item, idx) => {
                const isSelected = item.region === selectedRegion;
                const color = colorForRegion(item.region, idx);
                const share = totalPowerAtT > 0 ? Math.round((item.p50 / totalPowerAtT) * 100) : 0;
                const cf = utilizationOf(item.p50, item.capacity);
                const count = item.stationCount || catalogRegionCount(catalogPoints, item.region);
                return (
                  <tr
                    key={item.region}
                    className={isSelected ? 'active' : ''}
                    tabIndex={0}
                    onClick={() => onSelectRegion(item.region)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        onSelectRegion(item.region);
                      }
                    }}
                  >
                    <td className="outlook-table-muted">{String(idx + 1).padStart(2, '0')}</td>
                    <td>
                      <div className="outlook-rt-table-region">
                        <i style={{ background: color }} />
                        <div>
                          <strong>{item.region}</strong>
                          <small>{count.toLocaleString('zh-CN')} 站</small>
                        </div>
                      </div>
                    </td>
                    <td>
                      <b className="outlook-table-number">{mwStr(item.p50)}</b>
                      <small>MW</small>
                    </td>
                    <td>
                      <span className="outlook-table-muted">{gwStr(item.capacity, 1)} GW</span>
                    </td>
                    <td>
                      <b className="outlook-table-number">{cf.toFixed(1)}%</b>
                    </td>
                    <td>
                      <span className="outlook-table-muted">{share}%</span>
                    </td>
                    <td>
                      <b className={`outlook-table-number ${item.ramp < 0 ? 'down' : 'up'}`}>
                        {signedMwStr(item.ramp)}
                      </b>
                    </td>
                    <td>
                      <span className="outlook-table-muted">
                        {mwStr(item.p10, 0)}—{mwStr(item.p90, 0)} MW
                      </span>
                    </td>
                    <td>
                      <span className="outlook-table-confidence">{item.confidence}%</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
