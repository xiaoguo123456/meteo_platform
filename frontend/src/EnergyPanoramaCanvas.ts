import type { GeoProjection } from 'd3-geo';
import type { Position } from './chinaMapGeo';
import {
  computeSubsolarPoint, sampleWeatherGrid, solarElevationDeg,
  type AssetPoint, type PanoramaWeatherField, type PanoramaWeatherPayload,
} from './energyPanoramaUtils';

export type MapFrame = { width: number; height: number; k: number; x: number; y: number };
export function project(frame: MapFrame, projection: GeoProjection, coord: Position): Position {
  const point = projection(coord);
  return point ? [point[0] * frame.k + frame.x, point[1] * frame.k + frame.y] : [NaN, NaN];
}

export type AssetCluster = { x: number; y: number; items: AssetPoint[]; mw: number };

/** 在小图幅缩小容量圆，放大后恢复尺寸。散点和文字避让共用同一个半径。 */
export function assetRadius(mw: number, frame: MapFrame) {
  const scale = Math.min(1, Math.max(.55, frame.width * frame.k / 820));
  return 2.5 + Math.min(9, Math.sqrt(mw / 320)) * scale;
}

/** 按屏幕位置聚合，放大后逐步拆分。保留同坐标的全部项目，供列表逐一选择。 */
export function clusterAssets(points: AssetPoint[], projection: GeoProjection, frame: MapFrame): AssetCluster[] {
  const cells = new Map<string, AssetCluster>();
  const step = frame.width < 560 ? 23 : 27;
  for (const p of points) {
    const [x, y] = project(frame, projection, [p.lon, p.lat]);
    if (x < -10 || y < -10 || x > frame.width + 10 || y > frame.height + 10) continue;
    const key = Math.floor(x / step) + ',' + Math.floor(y / step);
    const cell = cells.get(key) ?? { x: 0, y: 0, items: [], mw: 0 };
    cell.items.push(p);
    cell.x += x;
    cell.y += y;
    cell.mw += p.mw;
    cells.set(key, cell);
  }
  return Array.from(cells.values(), cell => ({ ...cell, x: cell.x / cell.items.length, y: cell.y / cell.items.length }));
}

export const weatherScales: Record<PanoramaWeatherField, { min: number; max: number; colors: string[] }> = {
  wind: { min: 0, max: 15, colors: ['#edf5ff', '#a3dafe', '#46bec8', '#3dba95', '#f7b451'] },
  temperature: { min: -30, max: 40, colors: ['#9380d4', '#739ff4', '#a0dcff', '#d1f2e8', '#ffea97', '#ffa863', '#ed6859'] },
  cloud: { min: 0, max: 100, colors: ['#64a3ed', '#90c2ee', '#bad8f2', '#d6e4f3', '#f7f9fc'] },
  precipitation: { min: 0, max: 15, colors: ['#eaf2fc', '#a3e8d7', '#41bea5', '#4496f2', '#9063d8'] },
};

function palette(colors: string[]) {
  const rgb = colors.map(c => [1, 3, 5].map(i => parseInt(c.substring(i, i + 2), 16)));
  return Array.from({ length: 256 }, (_, i) => {
    const t = i / 255 * (rgb.length - 1);
    const a = Math.min(Math.floor(t), rgb.length - 2);
    return rgb[a].map((v, j) => Math.round(v + (rgb[a + 1][j] - v) * (t - a)));
  });
}

export function weatherAt(weather: PanoramaWeatherPayload, lon: number, lat: number) {
  const sample = sampleWeatherGrid(weather, lon, lat);
  if (!sample) return null;
  return sample.u != null ? Math.hypot(sample.u, sample.v) : sample.scalar;
}

/** 沿地图投影反查格点。始终按当前视口绘制一帧，静止时不占用动画循环。 */
export function drawWeather(
  canvas: HTMLCanvasElement, grid: PanoramaWeatherPayload, frame: MapFrame,
  projection: GeoProjection, outline: Path2D, night: boolean,
) {
  const ctx = canvas.getContext('2d');
  if (!ctx || !projection.invert) return;
  const { width, height, k, x, y } = frame;
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  ctx.scale(ratio, ratio);
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(k, k);
  ctx.clip(outline);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  const { min, max, colors } = weatherScales[grid.field];
  const lut = palette(colors);
  const light = computeSubsolarPoint(grid.valid_time);
  const buffer = document.createElement('canvas');
  const w = buffer.width = Math.ceil(width / 3);
  const h = buffer.height = Math.ceil(height / 3);
  const pixels = buffer.getContext('2d')!;
  const data = pixels.createImageData(w, h);
  const at = (px: number, py: number) => projection.invert!([(px - x) / k, (py - y) / k]);
  for (let j = 0; j < h; j++) {
    for (let i = 0; i < w; i++) {
      const p = at((i + .5) * width / w, (j + .5) * height / h);
      if (!p) continue;
      const value = weatherAt(grid, p[0], p[1]);
      if (value == null) continue;
      const color = lut[Math.max(0, Math.min(255, Math.round((value - min) * 255 / (max - min))))];
      const shade = night ? .54 + .46 * Math.max(0, Math.min(1, (solarElevationDeg(p[0], p[1], light.subsolarLon, light.subsolarLat) + 6) / 9)) : 1;
      const n = (j * w + i) * 4;
      for (let c = 0; c < 3; c++) data.data[n + c] = color[c] * shade;
      data.data[n + 3] = 255;
    }
  }
  pixels.putImageData(data, 0, 0);
  ctx.drawImage(buffer, 0, 0, width, height);
  if (grid.field === 'wind') {
    // 同一幅图上可能同时有白天与夜间。按已绘制的底色分两批描线，不再采样气象场。
    const onLight = new Path2D(), onDark = new Path2D();
    ctx.lineWidth = 1.15;
    ctx.lineCap = 'round';
    for (let j = 14; j < height; j += 24) {
      for (let i = 14; i < width; i += 24) {
        const p = at(i, j);
        const s = p && sampleWeatherGrid(grid, p[0], p[1]);
        if (!p || !s || s.u == null) continue;
        const v = Math.hypot(s.u, s.v);
        if (v < .6) continue;
        // 将局地东西、南北风分量转换为投影上的切线方向。
        const [dx, dy] = project(frame, projection, [p[0] + .01 * s.u / Math.cos(p[1] * Math.PI / 180), p[1] + .01 * s.v]);
        const angle = Math.atan2(dy - j, dx - i);
        const a = Math.cos(angle), b = Math.sin(angle);
        const len = Math.min(8, 2.2 + v * .5);
        const tipX = i + a * len, tipY = j + b * len;
        const n = 4 * (Math.floor(j * h / height) * w + Math.floor(i * w / width));
        const lightness = .2126 * data.data[n] + .7152 * data.data[n + 1] + .0722 * data.data[n + 2];
        const path = lightness < 145 ? onDark : onLight;
        path.moveTo(i - a * len, j - b * len);
        path.lineTo(tipX, tipY);
        path.lineTo(tipX - 3 * a + 2 * b, tipY - 3 * b - 2 * a);
        path.moveTo(tipX, tipY);
        path.lineTo(tipX - 3 * a - 2 * b, tipY - 3 * b + 2 * a);
      }
    }
    ctx.strokeStyle = 'rgba(18,70,116,.66)';
    ctx.stroke(onLight);
    ctx.strokeStyle = 'rgba(255,255,255,.9)';
    ctx.stroke(onDark);
  }
  ctx.restore();
}
