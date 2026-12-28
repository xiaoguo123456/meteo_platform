import { geoConicConformal, geoGraticule, geoPath, type GeoProjection } from 'd3-geo';
import { fetchJson } from './net';

export type Position = [number, number];
export type PolygonCoords = Position[][];
export type MultiPolygonCoords = Position[][][];

export type ChinaGeoFeature = {
  type: 'Feature';
  properties: { code: string; name: string };
  geometry:
    | { type: 'Polygon'; coordinates: PolygonCoords }
    | { type: 'MultiPolygon'; coordinates: MultiPolygonCoords };
};

export type ChinaShapeCollection = {
  type: 'FeatureCollection';
  features: ChinaGeoFeature[];
};

let shapesCache: ChinaShapeCollection | null = null;
let shapesPromise: Promise<ChinaShapeCollection> | null = null;

export function getCachedProvinceShapes(): ChinaShapeCollection | null {
  return shapesCache;
}

export function loadProvinceShapes(): Promise<ChinaShapeCollection> {
  if (shapesCache) return Promise.resolve(shapesCache);
  if (!shapesPromise) {
    shapesPromise = fetchJson<ChinaShapeCollection>('/api/provinces/shapes', { timeout: 20000, retries: 2 })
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
export const SCS_TEN_DASHES: Position[][] = [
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
 * 经多边形包含与防重叠校验的 32 省视觉中心锚点。
 */
export const PROVINCE_LABELS: Record<string, { short: string; coord: Position; compact?: boolean }> = {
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

export const CHINA_PALETTES = {
  blue: ['#dbeafe', '#93c5fd', '#4d8dff', '#165dff', '#0e42d2', '#092b8c'],
  amber: ['#fef3c7', '#fcd34d', '#fb923c', '#f97316', '#dc2626', '#991b1b'],
  emerald: ['#dcfce7', '#86efac', '#34d399', '#10b981', '#059669', '#065f46'],
  cyan: ['#e0f2fe', '#7dd3fc', '#38bdf8', '#0284c7', '#0369a1', '#0c4a6e'],
} as const;

export type ChinaPaletteKey = keyof typeof CHINA_PALETTES;

export const NO_DATA_FILL = '#e8edf4';
export const ZERO_AMBER_FILL = '#f3f6fb';

function hexToRgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function rgbToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
  return `#${[clamp(r), clamp(g), clamp(b)].map((c) => c.toString(16).padStart(2, '0')).join('')}`;
}

export function interpolateRamp(t: number, stops: readonly string[]): { hex: string; dark: boolean } {
  const clamped = Math.max(0, Math.min(1, t));
  const scaled = clamped * (stops.length - 1);
  const idx = Math.min(stops.length - 2, Math.floor(scaled));
  const frac = scaled - idx;
  const [r1, g1, b1] = hexToRgb(stops[idx]);
  const [r2, g2, b2] = hexToRgb(stops[idx + 1]);
  const r = r1 + (r2 - r1) * frac;
  const g = g1 + (g2 - g1) * frac;
  const b = b1 + (b2 - b1) * frac;
  const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  return { hex: rgbToHex(r, g, b), dark: lum < 0.56 };
}

export function colorForValue(
  value: number | null,
  min: number,
  max: number,
  palette: ChinaPaletteKey,
): { hex: string; dark: boolean; hasData: boolean } {
  if (value == null || !Number.isFinite(value)) {
    return { hex: NO_DATA_FILL, dark: false, hasData: false };
  }
  if (palette === 'amber' && value <= 0 && max > 0) {
    return { hex: ZERO_AMBER_FILL, dark: false, hasData: true };
  }
  const stops = CHINA_PALETTES[palette];
  const t = max > min ? (value - min) / (max - min) : 0.55;
  const { hex, dark } = interpolateRamp(t, stops);
  return { hex, dark, hasData: true };
}

/**
 * 主图仅保留 17.8°N 以北陆域与海南本岛，南海远海诸岛统一在右下角「南海诸岛」插图框中规范展示。
 */
export function stripFarSouthReefs(feature: ChinaGeoFeature): ChinaGeoFeature {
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

export const MAINLAND_FIT_ANCHORS = {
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

export const SCS_INSET_ANCHORS = {
  type: 'MultiPoint' as const,
  coordinates: [
    [107.2, 23.2],
    [122.9, 24.4],
    [108.0, 3.3],
    [120.4, 3.3],
  ],
};

export const SCS_PROVINCE_CODES = new Set(['440000', '450000', '460000', '710000', '810000', '820000']);

export type ChinaInsetBox = { x: number; y: number; w: number; h: number };

export function createChinaConicProjection(width: number, height: number, padX = 20, padY = 16): GeoProjection {
  return geoConicConformal()
    .parallels([25, 47])
    .rotate([-105, 0])
    .fitExtent(
      [
        [padX, padY],
        [width - padX, height - padY],
      ],
      MAINLAND_FIT_ANCHORS,
    );
}

export function buildChinaMapGeometry(
  shapes: ChinaShapeCollection,
  width: number,
  height: number,
  inset: ChinaInsetBox,
  padX = 20,
  padY = 16,
  digits = 3,
) {
  const mainProj = createChinaConicProjection(width, height, padX, padY);
  const mainGen = geoPath(mainProj).digits(digits);

  const graticule = geoGraticule()
    .extent([
      [70, 15],
      [140, 56],
    ])
    .step([10, 10]);
  const graticulePath = mainGen(graticule()) || '';

  const mainPaths = shapes.features.map((f) => {
    const cleaned = stripFarSouthReefs(f);
    const geomObj = cleaned as unknown as Parameters<typeof mainGen>[0];
    return {
      code: f.properties.code,
      name: f.properties.name,
      d: mainGen(geomObj) || '',
      bounds: mainGen.bounds(geomObj) as [[number, number], [number, number]],
    };
  });

  const labels: { code: string; short: string; x: number; y: number; compact: boolean }[] = [];
  for (const [code, meta] of Object.entries(PROVINCE_LABELS)) {
    const pt = mainProj(meta.coord);
    if (pt && Number.isFinite(pt[0]) && Number.isFinite(pt[1])) {
      labels.push({
        code,
        short: meta.short,
        x: pt[0],
        y: pt[1],
        compact: Boolean(meta.compact),
      });
    }
  }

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
  const scsPaths = shapes.features
    .filter((f) => SCS_PROVINCE_CODES.has(f.properties.code))
    .map((f) => ({
      code: f.properties.code,
      d: scsGen(f as unknown as Parameters<typeof scsGen>[0]) || '',
    }))
    .filter((item) => item.d.length > 0);

  const scsDashPath =
    scsGen({
      type: 'MultiLineString' as const,
      coordinates: SCS_TEN_DASHES,
    }) || '';

  return { mainProj, mainPaths, graticulePath, labels, scsPaths, scsDashPath };
}
