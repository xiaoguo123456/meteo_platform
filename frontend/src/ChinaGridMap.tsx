import { useEffect, useId, useMemo, useState } from 'react';
import './china-map-base.css';
import {
  buildChinaMapGeometry,
  CHINA_PALETTES,
  colorForValue,
  getCachedProvinceShapes,
  loadProvinceShapes,
  NO_DATA_FILL,
  ZERO_AMBER_FILL,
  type ChinaPaletteKey,
  type ChinaShapeCollection,
} from './chinaMapGeo';

export type GridMapDatum = {
  value: number | null;
  displayValue: string;
  label: string;
  sub?: string;
  areaCode?: string;
};

export default function ChinaGridMap({
  title,
  unit,
  values,
  selectedProvinceCode,
  palette = 'blue',
  onSelect,
}: {
  title: string;
  unit: string;
  values: Record<string, GridMapDatum>;
  selectedProvinceCode?: string;
  palette?: ChinaPaletteKey;
  onSelect?: (areaCode: string, provinceCode: string) => void;
}) {
  const uid = useId().replace(/:/g, '');
  const [shapes, setShapes] = useState<ChinaShapeCollection | null>(() => getCachedProvinceShapes());
  const [error, setError] = useState('');
  const [hoverCode, setHoverCode] = useState<string | null>(null);

  useEffect(() => {
    if (shapes) return;
    let alive = true;
    loadProvinceShapes()
      .then((data) => {
        if (alive) setShapes(data);
      })
      .catch((e) => {
        if (alive) setError(e instanceof Error ? e.message : '省界底图加载失败');
      });
    return () => {
      alive = false;
    };
  }, [shapes]);

  const width = 760;
  const height = 520;
  const inset = useMemo(() => ({ x: 634, y: 364, w: 112, h: 142 }), []);

  const geo = useMemo(() => {
    if (!shapes) return null;
    return buildChinaMapGeometry(shapes, width, height, inset);
  }, [shapes, inset]);

  const { min, max, median, ranked } = useMemo(() => {
    const rankedList = Object.entries(values)
      .filter(([, item]) => item.value != null && Number.isFinite(item.value))
      .map(([code, datum]) => ({ code, datum, value: datum.value as number }))
      .sort((a, b) => b.value - a.value);

    const nums = rankedList.map((r) => r.value);
    const lo = nums.length ? Math.min(...nums) : 0;
    const hi = nums.length ? Math.max(...nums) : 1;
    const sortedAsc = [...nums].sort((a, b) => a - b);
    const med = sortedAsc.length
      ? sortedAsc.length % 2 === 1
        ? sortedAsc[(sortedAsc.length - 1) / 2]
        : (sortedAsc[sortedAsc.length / 2 - 1] + sortedAsc[sortedAsc.length / 2]) / 2
      : null;

    return { min: lo, max: hi, median: med, ranked: rankedList };
  }, [values]);

  if (error) return <div className="price-chart-empty">{error}</div>;
  if (!geo) return <div className="price-chart-empty">正在加载全国省级轮廓底图…</div>;

  const { mainPaths, graticulePath, labels, scsPaths, scsDashPath } = geo;
  const stops = CHINA_PALETTES[palette];
  const gradientCss = `linear-gradient(90deg, ${stops.join(', ')})`;

  const activeCode = hoverCode ?? selectedProvinceCode ?? null;
  const activeFeature = activeCode ? mainPaths.find((p) => p.code === activeCode) : null;
  const activeDatum = activeCode ? values[activeCode] : null;
  const activeRankIdx = activeCode ? ranked.findIndex((r) => r.code === activeCode) : -1;
  const selectedPath = selectedProvinceCode ? mainPaths.find((p) => p.code === selectedProvinceCode) : null;
  const hoveredPath = hoverCode && hoverCode !== selectedProvinceCode ? mainPaths.find((p) => p.code === hoverCode) : null;

  const maxAbsVal = Math.max(...ranked.map((r) => Math.abs(r.value)), 1e-6);

  return (
    <div className="china-grid-map">
      <div className="china-grid-map-head">
        <div className="china-grid-map-title-group">
          <strong>{title}</strong>
          <span className="china-grid-map-count">已覆盖 {ranked.length} 省</span>
        </div>
        <div className="china-grid-map-legend" aria-label="连续色阶图例">
          <span>{min.toFixed(1)}</span>
          <span className="china-grid-map-ramp" style={{ background: gradientCss }} />
          <span>
            {max.toFixed(1)} {unit}
          </span>
          {palette === 'amber' && max > 0 && (
            <span className="china-grid-map-nodata">
              <i style={{ background: ZERO_AMBER_FILL }} />0 {unit}
            </span>
          )}
          <span className="china-grid-map-nodata">
            <i style={{ background: NO_DATA_FILL }} />
            暂无数据
          </span>
        </div>
      </div>

      <div className="china-grid-map-body">
        <div className="china-grid-map-canvas" onMouseLeave={() => setHoverCode(null)}>
          <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={title}>
            <defs>
              <filter id={`mapDrop_${uid}`} x="-4%" y="-4%" width="108%" height="110%">
                <feDropShadow dx="0" dy="3" stdDeviation="4" floodColor="#0f172a" floodOpacity="0.08" />
              </filter>
              <clipPath id={`scsClip_${uid}`}>
                <rect x={inset.x + 1} y={inset.y + 1} width={inset.w - 2} height={inset.h - 2} rx={5} />
              </clipPath>
            </defs>

            {graticulePath && <path d={graticulePath} className="china-map-graticule" />}

            <g filter={`url(#mapDrop_${uid})`}>
              {mainPaths.map((item) => {
                const datum = values[item.code];
                const { hex, hasData } = colorForValue(datum?.value ?? null, min, max, palette);
                const clickable = Boolean(onSelect && datum?.areaCode);
                return (
                  <path
                    key={item.code}
                    d={item.d}
                    fill={hex}
                    stroke={hasData ? '#ffffff' : '#cbd5e1'}
                    strokeWidth={hasData ? 0.9 : 0.75}
                    strokeLinejoin="round"
                    style={{ cursor: clickable ? 'pointer' : 'default', transition: 'fill .15s ease' }}
                    onMouseEnter={() => setHoverCode(item.code)}
                    onClick={() => {
                      if (clickable && datum?.areaCode && onSelect) onSelect(datum.areaCode, item.code);
                    }}
                  />
                );
              })}
            </g>

            {selectedPath && (
              <path
                d={selectedPath.d}
                fill="none"
                stroke="#165dff"
                strokeWidth={2.2}
                strokeLinejoin="round"
                pointerEvents="none"
              />
            )}
            {hoveredPath && (
              <path
                d={hoveredPath.d}
                fill="none"
                stroke="#0f172a"
                strokeWidth={1.8}
                strokeLinejoin="round"
                pointerEvents="none"
              />
            )}

            <g className="china-map-labels" pointerEvents="none">
              {labels.map((lbl) => {
                const datum = values[lbl.code];
                const { dark, hasData } = colorForValue(datum?.value ?? null, min, max, palette);
                const isActive = lbl.code === activeCode;
                return (
                  <text
                    key={lbl.code}
                    x={lbl.x}
                    y={lbl.y}
                    textAnchor="middle"
                    dominantBaseline="central"
                    className={`china-map-label${lbl.compact ? ' compact' : ''}${!hasData ? ' nodata' : dark ? ' on-dark' : ' on-light'}${isActive ? ' active' : ''}`}
                  >
                    {lbl.short}
                  </text>
                );
              })}
            </g>

            <g className="china-map-inset">
              <rect
                x={inset.x}
                y={inset.y}
                width={inset.w}
                height={inset.h}
                rx={6}
                className="china-map-inset-box"
              />
              <g clipPath={`url(#scsClip_${uid})`}>
                {scsPaths.map((item) => {
                  const datum = values[item.code];
                  const { hex, hasData } = colorForValue(datum?.value ?? null, min, max, palette);
                  return (
                    <path
                      key={item.code}
                      d={item.d}
                      fill={hex}
                      stroke={hasData ? '#ffffff' : '#94a3b8'}
                      strokeWidth={0.6}
                    />
                  );
                })}
                {scsDashPath && (
                  <path
                    d={scsDashPath}
                    fill="none"
                    stroke="#64748b"
                    strokeWidth={1.15}
                    strokeLinecap="round"
                  />
                )}
              </g>
              <text x={inset.x + 7} y={inset.y + inset.h - 6} className="china-map-inset-label">
                南海诸岛
              </text>
            </g>
          </svg>
        </div>

        <aside className="china-grid-map-side" aria-label="省域指标详情与排行">
          <div className={`china-map-focus-card ${activeFeature ? 'is-active' : ''}`}>
            {activeFeature ? (
              <>
                <div className="china-map-focus-head">
                  <strong>{activeDatum?.label || activeFeature.name}</strong>
                  {activeRankIdx >= 0 ? (
                    <span className="china-map-rank-pill">
                      全国 #{activeRankIdx + 1} / {ranked.length}
                    </span>
                  ) : (
                    <span className="china-map-rank-pill muted">未披露分时</span>
                  )}
                </div>
                <div className="china-map-focus-val">
                  {activeDatum ? activeDatum.displayValue : '当日暂无分时数据'}
                </div>
                <div className="china-map-focus-sub">
                  {activeDatum?.sub || '移动光标查看其他省份或点击下方列表快速定位'}
                </div>
              </>
            ) : (
              <>
                <div className="china-map-focus-head">
                  <strong>全国分布概览</strong>
                  <span className="china-map-rank-pill">共 {ranked.length} 省</span>
                </div>
                <div className="china-map-focus-val">
                  {median != null ? `中位数 ${median.toFixed(1)} ${unit}` : '暂无统计'}
                </div>
                <div className="china-map-focus-sub">
                  {ranked.length >= 2
                    ? `最高 ${ranked[0].datum.label}（${ranked[0].value.toFixed(1)}）· 最低 ${ranked[ranked.length - 1].datum.label}（${ranked[ranked.length - 1].value.toFixed(1)}）`
                    : '悬停或点击省份查看详情'}
                </div>
              </>
            )}
          </div>

          <div className="china-map-rank-head">
            <span>省域排行（高 → 低）</span>
            <span>{unit}</span>
          </div>
          <div className="china-map-rank-list" onMouseLeave={() => setHoverCode(null)}>
            {ranked.map((item, idx) => {
              const { hex } = colorForValue(item.value, min, max, palette);
              const isSelected = item.code === selectedProvinceCode;
              const isHovered = item.code === hoverCode;
              const clickable = Boolean(onSelect && item.datum.areaCode);
              const barPct = Math.max(6, (Math.abs(item.value) / maxAbsVal) * 100);
              return (
                <button
                  key={item.code}
                  type="button"
                  className={`china-map-rank-row${isSelected ? ' selected' : ''}${isHovered ? ' hovered' : ''}`}
                  style={{ cursor: clickable ? 'pointer' : 'default' }}
                  onMouseEnter={() => setHoverCode(item.code)}
                  onClick={() => {
                    if (clickable && item.datum.areaCode && onSelect) {
                      onSelect(item.datum.areaCode, item.code);
                    }
                  }}
                >
                  <span className={`china-map-rank-num ${idx < 3 ? 'top' : ''}`}>{idx + 1}</span>
                  <span className="china-map-rank-name">{item.datum.label}</span>
                  <span className="china-map-rank-bar">
                    <i style={{ width: `${barPct}%`, background: hex }} />
                  </span>
                  <span className="china-map-rank-val">{item.value.toFixed(1)}</span>
                </button>
              );
            })}
          </div>
        </aside>
      </div>
    </div>
  );
}
