/** 东亚 Web Mercator (EPSG:3857) 交互式瓦片视口数学工具（零外部地图库依赖）。 */

export const EAST_ASIA_BOUNDS = {
  west: 65.0,
  south: 0.0,
  east: 150.0,
  north: 60.0,
} as const;

export const DEFAULT_CENTER = {
  lon: 108.5,
  lat: 33.5,
  zoom: 4,
} as const;

export const TILE_SIZE = 256;

export interface VisibleTile {
  z: number;
  x: number;
  y: number;
  /** 瓦片左上角在视口内的像素偏移 */
  left: number;
  top: number;
  /** 该瓦片是否与东亚覆盖范围相交 */
  inEastAsia: boolean;
}

export function clampLat(lat: number): number {
  return Math.max(-85.05112878, Math.min(85.05112878, lat));
}

export function clampLon(lon: number): number {
  return Math.max(-180, Math.min(180, lon));
}

/** 经纬度 -> 指定缩放层级下的全局像素坐标 */
export function lonLatToWorldPx(lon: number, lat: number, zoom: number): [number, number] {
  const scale = TILE_SIZE * Math.pow(2, zoom);
  const x = ((lon + 180) / 360) * scale;
  const sinLat = Math.sin((clampLat(lat) * Math.PI) / 180);
  const y = (0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI)) * scale;
  return [x, y];
}

/** 全局像素坐标 -> 经纬度 */
export function worldPxToLonLat(px: number, py: number, zoom: number): [number, number] {
  const scale = TILE_SIZE * Math.pow(2, zoom);
  const lon = (px / scale) * 360 - 180;
  const n = Math.PI - (2 * Math.PI * py) / scale;
  const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
  return [clampLon(lon), clampLat(lat)];
}

/** XYZ 瓦片的地理经纬度边界 */
export function tileBoundsLonLat(z: number, x: number, y: number): {
  west: number;
  south: number;
  east: number;
  north: number;
} {
  const n = Math.pow(2, z);
  const west = (x / n) * 360 - 180;
  const east = ((x + 1) / n) * 360 - 180;
  const north = (180 / Math.PI) * Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n)));
  const south = (180 / Math.PI) * Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n)));
  return { west, south, east, north };
}

export function tileIntersectsEastAsia(z: number, x: number, y: number): boolean {
  const b = tileBoundsLonLat(z, x, y);
  return !(
    b.east <= EAST_ASIA_BOUNDS.west ||
    b.west >= EAST_ASIA_BOUNDS.east ||
    b.north <= EAST_ASIA_BOUNDS.south ||
    b.south >= EAST_ASIA_BOUNDS.north
  );
}

/** 计算当前视口覆盖的全部整数 XYZ 瓦片及屏幕定位 */
export function computeVisibleTiles(
  centerLon: number,
  centerLat: number,
  zoom: number,
  viewportWidth: number,
  viewportHeight: number,
): VisibleTile[] {
  const z = Math.max(0, Math.min(8, Math.round(zoom)));
  const n = 1 << z;
  const [cx, cy] = lonLatToWorldPx(centerLon, centerLat, z);
  const originX = cx - viewportWidth / 2;
  const originY = cy - viewportHeight / 2;

  const x0 = Math.max(0, Math.floor(originX / TILE_SIZE));
  const x1 = Math.min(n - 1, Math.floor((originX + viewportWidth) / TILE_SIZE));
  const y0 = Math.max(0, Math.floor(originY / TILE_SIZE));
  const y1 = Math.min(n - 1, Math.floor((originY + viewportHeight) / TILE_SIZE));

  const tiles: VisibleTile[] = [];
  for (let y = y0; y <= y1; y += 1) {
    for (let x = x0; x <= x1; x += 1) {
      tiles.push({
        z,
        x,
        y,
        left: Math.round(x * TILE_SIZE - originX),
        top: Math.round(y * TILE_SIZE - originY),
        inEastAsia: tileIntersectsEastAsia(z, x, y),
      });
    }
  }
  return tiles;
}

/** 经纬度 -> 视口内屏幕像素坐标 */
export function lonLatToViewportPx(
  lon: number,
  lat: number,
  centerLon: number,
  centerLat: number,
  zoom: number,
  viewportWidth: number,
  viewportHeight: number,
): [number, number] {
  const z = Math.max(0, Math.min(8, Math.round(zoom)));
  const [cx, cy] = lonLatToWorldPx(centerLon, centerLat, z);
  const [px, py] = lonLatToWorldPx(lon, lat, z);
  return [px - (cx - viewportWidth / 2), py - (cy - viewportHeight / 2)];
}

/** 将 UTC ISO 或 YYYYMMDDHHMMSS 时间格式化为东八区简短显示 */
export function formatTileTimeCn(isoOrCompact: string): string {
  if (!isoOrCompact) return '—';
  let dt: Date;
  if (/^\d{14}$/.test(isoOrCompact)) {
    const s = `${isoOrCompact.slice(0, 4)}-${isoOrCompact.slice(4, 6)}-${isoOrCompact.slice(6, 8)}T${isoOrCompact.slice(8, 10)}:${isoOrCompact.slice(10, 12)}:${isoOrCompact.slice(12, 14)}Z`;
    dt = new Date(s);
  } else {
    dt = new Date(isoOrCompact);
  }
  if (Number.isNaN(dt.getTime())) return isoOrCompact;
  const cn = new Date(dt.getTime() + 8 * 3600 * 1000);
  const mm = String(cn.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(cn.getUTCDate()).padStart(2, '0');
  const hh = String(cn.getUTCHours()).padStart(2, '0');
  const mi = String(cn.getUTCMinutes()).padStart(2, '0');
  return `${mm}-${dd} ${hh}:${mi}`;
}
