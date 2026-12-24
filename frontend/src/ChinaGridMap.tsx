import { useEffect, useId, useMemo, useState } from 'react';
import { geoConicConformal, geoGraticule, geoPath } from 'd3-geo';
import { fetchJson } from './net';

type Position = [number, number];
type PolygonCoords = Position[][];
type MultiPolygonCoords = Position[][][];

type GeoFeature = {
  type: 'Feature';
  properties: { code: string; name: string };
  geometry:
    | { type: 'Polygon'; coordinates: PolygonCoords }
    | { type: 'MultiPolygon'; coordinates: MultiPolygonCoords };
};
type ShapeCollection = { type: 'FeatureCollection'; features: GeoFeature[] };

export type GridMapDatum = {
  value: number | null;
  displayValue: string;
  label: string;
  sub?: string;
  areaCode?: string;
};

let shapesCache: ShapeCollection | null = null;
let shapesPromise: Promise<ShapeCollection> | null = null;

function loadProvinceShapes(): Promise<ShapeCollection> {
  if (shapesCache) return Promise.resolve(shapesCache);
  if (!shapesPromise) {
    shapesPromise = fetchJson<ShapeCollection>('/api/provinces/shapes', { timeout: 20000, retries: 2 })
      .then((data) => {
        shapesCache = data;
        return data;
      })
      .catch((err) => {
        shapesPromise = null;
        throw err;
      });
  }
  return shapesPromise;
}

/**
 * 南海十段线坐标（提取自仓库内置标准边界 provinces.geojson）。
 */
const SCS_TEN_DASHES: Position[][] = [
  [[122.507, 23.468], [122.789, 24.572]],
  [[121.174, 20.827], [121.912, 21.698]],
  [[119.473, 18.016], [119.575, 18.225], [119.636, 18.341], [119.725, 18.493], [119.775, 18.59], [119.949, 18.893], [119.972, 18.943], [120.019, 19.024]],
  [[109.302, 16.2], [109.328, 16.158], [109.447, 16.005], [109.522, 15.918], [109.581, 15.836], [109.669, 15.689], [109.726, 15.572], [109.777, 15.447], [109.832, 15.265], [109.855, 15.159]],
  [[119.059, 15.009], [119.054, 15.176], [119.059, 15.395], [119.053, 15.455], [119.06, 15.556], [119.053, 15.78], [119.062, 15.876], [119.061, 16.029]],
  [[110.323, 12.241], [110.323, 12.01], [110.3, 11.822], [110.273, 11.692], [110.246, 11.597], [110.214, 11.516], [110.201, 11.495], [110.171, 11.43], [110.065, 11.252]],
  [[118.539, 10.907], [118.629, 11.062], [118.794, 11.414], [118.922, 11.769], [118.978, 11.98]],
  [[115.544, 7.158], [115.628, 7.264], [115.923, 7.608], [115.951, 7.648], [116.055, 7.761], [116.144, 7.877], [116.242, 7.982]],
  [[108.234, 7.074], [108.212, 6.952], [108.207, 6.801], [108.2, 6.738], [108.205, 6.543], [108.234, 6.284], [108.269, 6.106], [108.302, 6.011]],
  [[111.795, 3.408], [112.298, 3.526], [112.492, 3.585], [112.632, 3.639], [112.849, 3.745]],
];

/**
 * 经校验全部严格落在本省多边形内部且互不遮挡的省名视觉锚点。
 */
const PROVINCE_LABELS: Record<string, { short: string; coord: Position; compact?: boolean }> = {
  '110000': { short: '北京', coord: [116.2, 40.32], compact: true },
  '120000': { short: '天津', coord: [117.62, 39.08], compact: true },
  '130000': { short: '河北', coord: [115.05, 38.15] },
  '140000': { short: '山西', coord: [112.3, 37.6] },
  '150000': { short: '内蒙古', coord: [111.8, 42.6] },
  '210000': { short: '辽宁', coord: [122.7, 41.3] },
  '220000': { short: '吉林', coord: [126.2, 43.7] },
  '230000': { short: '黑龙江', coord: [127.8, 47.6] },
  '310000': { short: '上海', coord: [121.62, 31.15], compact: true },
  '320000': { short: '江苏', coord: [119.45, 33.1] },
  '330000': { short: '浙江', coord: [120.1, 29.15] },
  '340000': { short: '安徽', coord: [117.2, 31.85] },
  '350000': { short: '福建', coord: [117.95, 26.05] },
  '360000': { short: '江西', coord: [115.7, 27.6] },
  '370000': { short: '山东', coord: [118.2, 36.35] },
  '410000': { short: '河南', coord: [113.6, 33.9] },
  '420000': { short: '湖北', coord: [112.25, 31.0] },
  '430000': { short: '湖南', coord: [111.7, 27.6] },
  '440000': { short: '广东', coord: [113.4, 23.35] },
  '450000': { short: '广西', coord: [108.8, 23.8] },
  '460000': { short: '海南', coord: [109.75, 19.2], compact: true },
  '500000': { short: '重庆', coord: [107.85, 30.05] },
  '510000': { short: '四川', coord: [102.6, 30.65] },
  '520000': { short: '贵州', coord: [106.85, 26.8] },
  '530000': { short: '云南', coord: [101.4, 24.9] },
  '540000': { short: '西藏', coord: [88.5, 31.5] },
  '610000': { short: '陕西', coord: [108.85, 35.2] },
  '620000': { short: '甘肃', coord: [103.8, 36.3] },
  '630000': { short: '青海', coord: [96.0, 35.7] },
  '640000': { short: '宁夏', coord: [106.15, 37.3], compact: true },
  '650000': { short: '新疆', coord: [85.2, 41.2] },
  '710000': { short: '台湾', coord: [120.95, 23.75], compact: true },
};

const PALETTES = {
  blue: ['#dbeafe', '#93c5fd', '#4d8dff', '#165dff', '#0e42d2', '#092b8c'],
  amber: ['#fef3c7', '#fcd34d', '#fb923c', '#f97316', '#dc2626', '#991b1b'],
  emerald: ['#dcfce7', '#86efac', '#34d399', '#10b981', '#059669', '#065f46'],
} as const;

const NO_DATA_FILL = '#e8edf4';
const ZERO_AMBER_FILL = '#f3f6fb';

function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgbToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
  return `#${[clamp(r), clamp(g), clamp(b)].map((c) => c.toString(16).padStart(2, '0')).join('')}`;
}

function interpolateRamp(t: number, stops: readonly string[]): { hex: string; dark: boolean } {
  const clamped = Math.max(0, Math.min(1, t));
  const scaled = clamped * (stops.length - 1);
  const idx = Math.min(stops.length - 2, Math.floor(scaled));
  const frac = scaled - idx;
  const [r1, g1, b1] = hexToRgb(stops[idx]);
  const [r2, g2, b2] = hexToRgb(stops[idx + 1]);
  const r = r1 + (r2 - r1) * frac;
  const g = g1 + (g2 - g1) * frac;
  const b = b1 + (b2 - b1) * frac;
  // 相对亮度判断文字反白阈值
  const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  return { hex: rgbToHex(r, g, b), dark: lum < 0.56 };
}

function colorForValue(
  value: number | null,
  min: number,
  max: number,
  palette: keyof typeof PALETTES,
): { hex: string; dark: boolean; hasData: boolean } {
  if (value == null || !Number.isFinite(value)) {
    return { hex: NO_DATA_FILL, dark: false, hasData: false };
  }
  if (palette === 'amber' && value <= 0 && max > 0) {
    return { hex: ZERO_AMBER_FILL, dark: false, hasData: true };
  }
  const stops = PALETTES[palette];
  const t = max > min ? (value - min) / (max - min) : 0.55;
  const { hex, dark } = interpolateRamp(t, stops);
  return { hex, dark, hasData: true };
}

/**
 * 主图仅保留 17.8°N 以北陆域与海南本岛，南海远海诸岛统一在右下角「南海诸岛」插图框中规范展示。
 */
function stripFarSouthReefs(feature: GeoFeature): GeoFeature {
  if (feature.properties.code !== '460000' || feature.geometry.type !== 'MultiPolygon') {
    return feature;
  }
  const mainPolys = feature.geometry.coordinates.filter((poly) =>
    poly[0]?.some((pt) => pt[1] >= 17.8),
  );
  if (!mainPolys.length) return feature;
  return {
    ...feature,
    geometry: { type: 'MultiPolygon', coordinates: mainPolys },
  };
}

const MAINLAND_FIT_ANCHORS = {
  type: 'MultiPoint' as const,
  coordinates: [
    [73.5, 39.5],
    [135.1, 48.5],
    [122.0, 53.6],
    [109.5, 18.15],
    [122.1, 25.3],
    [79.5, 32.0],
  ],
};

const SCS_INSET_ANCHORS = {
  type: 'MultiPoint' as const,
  coordinates: [
    [107.2, 23.2],
    [122.9, 24.4],
    [108.0, 3.3],
    [120.4, 3.3],
  ],
};

const SCS_PROVINCE_CODES = new Set(['440000', '450000', '460000', '710000', '810000', '820000']);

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
  palette?: keyof typeof PALETTES;
  onSelect?: (areaCode: string, provinceCode: string) => void;
}) {
  const uid = useId().replace(/:/g, '');
  const [shapes, setShapes] = useState<ShapeCollection | null>(() => shapesCache);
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
  const inset = { x: 634, y: 364, w: 112, h: 142 };

  const {
    mainPaths,
    graticulePath,
    labels,
    scsPaths,
    scsDashPath,
    min,
    max,
    median,
    ranked,
  } = useMemo(() => {
    if (!shapes) {
      return {
        mainPaths: [] as { code: string; name: string; d: string }[],
        graticulePath: '',
        labels: [] as { code: string; short: string; x: number; y: number; compact: boolean }[],
        scsPaths: [] as { code: string; d: string }[],
        scsDashPath: '',
        min: 0,
        max: 1,
        median: null as number | null,
        ranked: [] as { code: string; datum: GridMapDatum; value: number }[],
      };
    }

    // 中国标准双标准纬线正轴等角圆锥投影（25°N / 47°N，中央经线 105°E）
    const mainProj = geoConicConformal()
      .parallels([25, 47])
      .rotate([-105, 0])
      .fitExtent(
        [
          [20, 16],
          [width - 20, height - 16],
        ],
        MAINLAND_FIT_ANCHORS,
      );
    const mainGen = geoPath(mainProj);

    const graticule = geoGraticule().extent([
      [70, 15],
      [140, 56],
    ]).step([10, 10]);
    const gratD = mainGen(graticule()) || '';

    const computedMain = shapes.features.map((f) => {
      const cleaned = stripFarSouthReefs(f);
      return {
        code: f.properties.code,
        name: f.properties.name,
        d: mainGen(cleaned as unknown as Parameters<typeof mainGen>[0]) || '',
      };
    });

    const computedLabels: { code: string; short: string; x: number; y: number; compact: boolean }[] = [];
    for (const [code, meta] of Object.entries(PROVINCE_LABELS)) {
      const pt = mainProj(meta.coord);
      if (pt && Number.isFinite(pt[0]) && Number.isFinite(pt[1])) {
        computedLabels.push({
          code,
          short: meta.short,
          x: pt[0],
          y: pt[1],
          compact: Boolean(meta.compact),
        });
      }
    }

    // 右下角「南海诸岛」规范插图投影
    const scsProj = geoConicConformal()
      .parallels([10, 20])
      .rotate([-114, 0])
      .fitExtent(
        [
          [inset.x + 6, inset.y + 6],
          [inset.x + inset.w - 6, inset.y + inset.h - 14],
        ],
        SCS_INSET_ANCHORS,
      );
    const scsGen = geoPath(scsProj);
    const computedScs = shapes.features
      .filter((f) => SCS_PROVINCE_CODES.has(f.properties.code))
      .map((f) => ({
        code: f.properties.code,
        d: scsGen(f as unknown as Parameters<typeof scsGen>[0]) || '',
      }))
      .filter((item) => item.d.length > 0);

    const dashGeo = {
      type: 'MultiLineString' as const,
      coordinates: SCS_TEN_DASHES,
    };
    const computedDash = scsGen(dashGeo) || '';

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

    return {
      mainPaths: computedMain,
      graticulePath: gratD,
      labels: computedLabels,
      scsPaths: computedScs,
      scsDashPath: computedDash,
      min: lo,
      max: hi,
      median: med,
      ranked: rankedList,
    };
  }, [shapes, values, inset.x, inset.y, inset.w, inset.h]);

  if (error) return <div className="price-chart-empty">{error}</div>;
  if (!shapes) return <div className="price-chart-empty">正在加载全国省级轮廓底图…</div>;

  const stops = PALETTES[palette];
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
        {/* 左侧：标准等角圆锥投影中国地图 + 南海诸岛插图框 */}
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

            {/* 经纬网格底纹 */}
            {graticulePath && <path d={graticulePath} className="china-map-graticule" />}

            {/* 全国陆域外轮廓柔和投影层 */}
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

            {/* 选中态与悬停态顶层高亮描边（独立置顶绘制，避免被相邻省份遮挡半边描边） */}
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

            {/* 省名简洁标注（自动根据底色亮度反白或深色描边衬底） */}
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

            {/* 右下角「南海诸岛」规范插图框 */}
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

        {/* 右侧：固定高度省域详情焦点卡 + 有数据省份排行联动面板 */}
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
