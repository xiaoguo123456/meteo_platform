import { useEffect, useMemo, useState } from 'react';
import { geoMercator, geoPath } from 'd3-geo';
import { fetchJson } from './net';

type GeoFeature = {
  type: 'Feature';
  properties: { code: string; name: string };
  geometry: { type: string; coordinates: unknown };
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

const PALETTES = {
  blue: ['#eef4ff', '#bedaff', '#6aa1ff', '#165dff', '#0e42d2'],
  amber: ['#fff7e8', '#ffe4ba', '#ffcf8b', '#ff9a2e', '#d25f00'],
  emerald: ['#e8ffea', '#aff0b5', '#7be188', '#00b42a', '#008026'],
} as const;

function colorFor(value: number | null, min: number, max: number, palette: keyof typeof PALETTES): string {
  if (value == null || !Number.isFinite(value)) return '#f2f3f5';
  const stops = PALETTES[palette];
  const t = max > min ? Math.max(0, Math.min(1, (value - min) / (max - min))) : 0.6;
  const idx = Math.min(stops.length - 1, Math.floor(t * stops.length));
  return stops[idx];
}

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

  const width = 560;
  const height = 420;

  const { paths, min, max } = useMemo(() => {
    if (!shapes) return { paths: [] as { code: string; name: string; d: string }[], min: 0, max: 1 };
    const projection = geoMercator().fitExtent(
      [
        [14, 14],
        [width - 14, height - 14],
      ],
      shapes as unknown as Parameters<ReturnType<typeof geoMercator>['fitExtent']>[1],
    );
    const generator = geoPath(projection);
    const computed = shapes.features.map((f) => ({
      code: f.properties.code,
      name: f.properties.name,
      d: generator(f as unknown as Parameters<typeof generator>[0]) || '',
    }));
    const nums = Object.values(values)
      .map((item) => item.value)
      .filter((v): v is number => v != null && Number.isFinite(v));
    const lo = nums.length ? Math.min(...nums) : 0;
    const hi = nums.length ? Math.max(...nums) : 1;
    return { paths: computed, min: lo, max: hi };
  }, [shapes, values]);

  const hoveredFeature = hoverCode ? paths.find((p) => p.code === hoverCode) : null;
  const hoveredDatum = hoverCode ? values[hoverCode] : null;
  const stops = PALETTES[palette];

  if (error) return <div className="price-chart-empty">{error}</div>;
  if (!shapes) return <div className="price-chart-empty">正在加载全国省级轮廓底图…</div>;

  return (
    <div className="china-grid-map">
      <div className="china-grid-map-head">
        <strong>{title}</strong>
        <div className="china-grid-map-legend" aria-label="图例色阶">
          <span>{min.toFixed(1)}</span>
          <span className="china-grid-map-swatches">
            {stops.map((c) => (
              <i key={c} style={{ background: c }} />
            ))}
          </span>
          <span>
            {max.toFixed(1)} {unit}
          </span>
          <span className="china-grid-map-nodata">
            <i />
            暂无曲线
          </span>
        </div>
      </div>

      <div className="china-grid-map-canvas" onMouseLeave={() => setHoverCode(null)}>
        <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={title}>
          {paths.map((item) => {
            const datum = values[item.code];
            const clickable = Boolean(onSelect && datum?.areaCode);
            const selected = item.code === selectedProvinceCode;
            const hovered = item.code === hoverCode;
            return (
              <path
                key={item.code}
                d={item.d}
                fill={colorFor(datum?.value ?? null, min, max, palette)}
                stroke={selected ? '#165dff' : hovered ? '#1d2129' : '#ffffff'}
                strokeWidth={selected ? 1.8 : hovered ? 1.2 : 0.75}
                style={{ cursor: clickable ? 'pointer' : 'default', transition: 'fill .15s ease' }}
                onMouseEnter={() => setHoverCode(item.code)}
                onClick={() => {
                  if (clickable && datum?.areaCode && onSelect) onSelect(datum.areaCode, item.code);
                }}
              />
            );
          })}
        </svg>

        {hoveredFeature && (
          <div className="china-grid-map-tip">
            <strong>{hoveredDatum?.label || hoveredFeature.name}</strong>
            <span>{hoveredDatum ? hoveredDatum.displayValue : '暂无现货分时曲线'}</span>
            {hoveredDatum?.sub && <small>{hoveredDatum.sub}</small>}
          </div>
        )}
      </div>
    </div>
  );
}
