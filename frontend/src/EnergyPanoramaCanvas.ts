/**
 * 电力全景图 60fps 同步动画叠加层（Canvas2D 紧锁 MapLibre WebGL 投影，支持 2.5D 倾角透视）：
 * 1. 实时气象标量热力层（温度 / 云量 / 降水，基于 1.0° 中国区缓存格点）；
 * 2. 天文晨昏线动态昼夜影区（随底部 72h 播放轴平滑西移）；
 * 3. ~850 粒实时风场流线粒子（真实 u/v 双线性插值推进 + 离屏渐隐尾迹）；
 * 4. 72 条特高压直流 / 省间交流 / 省内断面动态潮流光束与高负载脉冲 + 38 节点呼吸波纹；
 * 5. 通道屏幕空间贝塞尔曲线命中检测（支持直接悬停与点击 72 条通道下钻）。
 */

import type maplibregl from 'maplibre-gl';
import type { DispatchCorridor, DispatchNode } from './GridDispatchPanel';
import { PROVINCE_LABELS } from './chinaMapGeo';
import {
  computeSubsolarPoint,
  sampleWeatherGrid,
  solarElevationDeg,
  weatherScalarRgba,
  type LayerVisibility,
  type PanoramaWeatherField,
  type PanoramaWeatherPayload,
} from './energyPanoramaUtils';

export type OverlayState = {
  nodes: DispatchNode[];
  corridors: DispatchCorridor[];
  hourIdx: number;
  currentTimeIso: string | null;
  weather: PanoramaWeatherPayload | null;
  weatherField: PanoramaWeatherField;
  layers: LayerVisibility;
  hoveredCorridorId: string | null;
  selectedCorridorId: string | null;
  selectedNodeId: string | null;
};

type WindParticle = {
  lon: number;
  lat: number;
  age: number;
  maxAge: number;
};

type ProjectedArc = {
  corridor: DispatchCorridor;
  x0: number;
  y0: number;
  cx: number;
  cy: number;
  x1: number;
  y1: number;
  gw: number;
  loadingPct: number;
  forward: boolean;
};

const WIND_PARTICLE_COUNT = 820;

function quadPoint(
  x0: number,
  y0: number,
  cx: number,
  cy: number,
  x1: number,
  y1: number,
  t: number,
): [number, number] {
  const mt = 1 - t;
  return [mt * mt * x0 + 2 * mt * t * cx + t * t * x1, mt * mt * y0 + 2 * mt * t * cy + t * t * y1];
}

function pointToQuadDistSq(
  px: number,
  py: number,
  x0: number,
  y0: number,
  cx: number,
  cy: number,
  x1: number,
  y1: number,
): number {
  let minSq = Infinity;
  const steps = 14;
  for (let i = 0; i <= steps; i++) {
    const [qx, qy] = quadPoint(x0, y0, cx, cy, x1, y1, i / steps);
    const dx = px - qx;
    const dy = py - qy;
    const d2 = dx * dx + dy * dy;
    if (d2 < minSq) minSq = d2;
  }
  return minSq;
}

export class EnergyPanoramaCanvasOverlay {
  private map: maplibregl.Map;
  private canvas: HTMLCanvasElement;
  private ctx: CanvasRenderingContext2D;
  private trailCanvas: HTMLCanvasElement;
  private trailCtx: CanvasRenderingContext2D;
  private scalarCanvas: HTMLCanvasElement;
  private scalarCtx: CanvasRenderingContext2D;
  private state: OverlayState;
  private particles: WindParticle[] = [];
  private projectedArcs: ProjectedArc[] = [];
  private rafId: number | null = null;
  private destroyed = false;
  private dpr = 1;
  private width = 0;
  private height = 0;
  private scalarDirty = true;
  private lastCameraSig = '';

  constructor(map: maplibregl.Map, canvas: HTMLCanvasElement, initialState: OverlayState) {
    this.map = map;
    this.canvas = canvas;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Canvas2D context unavailable');
    this.ctx = ctx;

    this.trailCanvas = document.createElement('canvas');
    const tCtx = this.trailCanvas.getContext('2d');
    if (!tCtx) throw new Error('Trail Canvas2D context unavailable');
    this.trailCtx = tCtx;

    this.scalarCanvas = document.createElement('canvas');
    const sCtx = this.scalarCanvas.getContext('2d');
    if (!sCtx) throw new Error('Scalar Canvas2D context unavailable');
    this.scalarCtx = sCtx;

    this.state = initialState;
    this.resize();
    this.initParticles();

    this.onCameraMove = this.onCameraMove.bind(this);
    this.onResize = this.onResize.bind(this);
    this.tick = this.tick.bind(this);

    this.map.on('move', this.onCameraMove);
    this.map.on('resize', this.onResize);
    this.rafId = requestAnimationFrame(this.tick);
  }

  public updateState(next: OverlayState) {
    const weatherChanged =
      next.weather !== this.state.weather ||
      next.weatherField !== this.state.weatherField ||
      next.layers.weather !== this.state.layers.weather ||
      next.layers.terminator !== this.state.layers.terminator ||
      next.currentTimeIso !== this.state.currentTimeIso;
    if (weatherChanged) {
      this.scalarDirty = true;
    }
    if (!next.layers.weather && this.state.layers.weather) {
      this.clearTrails();
    }
    this.state = next;
  }

  public resize() {
    const rect = this.canvas.parentElement?.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect?.width || this.canvas.clientWidth || 1));
    const h = Math.max(1, Math.round(rect?.height || this.canvas.clientHeight || 1));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (w === this.width && h === this.height && dpr === this.dpr) return;
    this.width = w;
    this.height = h;
    this.dpr = dpr;

    for (const c of [this.canvas, this.trailCanvas, this.scalarCanvas]) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
    }
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.trailCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.scalarCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.scalarDirty = true;
    this.clearTrails();
  }

  public pickCorridorAt(clientX: number, clientY: number): DispatchCorridor | null {
    if (!this.state.layers.corridors || !this.projectedArcs.length) return null;
    const rect = this.canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    let best: DispatchCorridor | null = null;
    let bestDistSq = 14 * 14; // 14px 容差
    for (const arc of this.projectedArcs) {
      const d2 = pointToQuadDistSq(x, y, arc.x0, arc.y0, arc.cx, arc.cy, arc.x1, arc.y1);
      if (d2 < bestDistSq) {
        bestDistSq = d2;
        best = arc.corridor;
      }
    }
    return best;
  }

  public destroy() {
    this.destroyed = true;
    if (this.rafId != null) cancelAnimationFrame(this.rafId);
    this.map.off('move', this.onCameraMove);
    this.map.off('resize', this.onResize);
  }

  private onResize() {
    this.resize();
  }

  private onCameraMove() {
    this.clearTrails();
    this.scalarDirty = true;
  }

  private clearTrails() {
    this.trailCtx.save();
    this.trailCtx.setTransform(1, 0, 0, 1, 0, 0);
    this.trailCtx.clearRect(0, 0, this.trailCanvas.width, this.trailCanvas.height);
    this.trailCtx.restore();
  }

  private spawnParticle(p?: WindParticle): WindParticle {
    const lon = 71 + Math.random() * 67;
    const lat = 16 + Math.random() * 39;
    const maxAge = 45 + Math.floor(Math.random() * 65);
    if (p) {
      p.lon = lon;
      p.lat = lat;
      p.age = 0;
      p.maxAge = maxAge;
      return p;
    }
    return { lon, lat, age: Math.floor(Math.random() * maxAge), maxAge };
  }

  private initParticles() {
    this.particles = Array.from({ length: WIND_PARTICLE_COUNT }, () => this.spawnParticle());
  }

  private rebuildStaticBackgroundLayer() {
    const sCtx = this.scalarCtx;
    sCtx.save();
    sCtx.setTransform(1, 0, 0, 1, 0, 0);
    sCtx.clearRect(0, 0, this.scalarCanvas.width, this.scalarCanvas.height);
    sCtx.restore();

    const { layers, weather, weatherField, currentTimeIso } = this.state;

    // 1. 气象标量叠加热力场（温度 / 云量 / 降水）
    if (layers.weather && weather?.available && weatherField !== 'wind' && weather.scalar) {
      const lon0 = weather.lon0 ?? 70;
      const lat0 = weather.lat0 ?? 14;
      const step = 1.5;
      sCtx.save();
      for (let lat = lat0 + 1; lat <= 55; lat += step) {
        for (let lon = lon0 + 1; lon <= 139; lon += step) {
          const sample = sampleWeatherGrid(weather, lon, lat);
          if (!sample || sample.scalar == null) continue;
          const [r, g, b, a] = weatherScalarRgba(weatherField, sample.scalar);
          if (a <= 4) continue;
          const pt = this.map.project([lon, lat]);
          if (pt.x < -80 || pt.y < -80 || pt.x > this.width + 80 || pt.y > this.height + 80) continue;
          const pt2 = this.map.project([lon + step, lat + step]);
          const rad = Math.max(12, Math.min(72, Math.hypot(pt2.x - pt.x, pt2.y - pt.y) * 0.85));
          const grad = sCtx.createRadialGradient(pt.x, pt.y, 0, pt.x, pt.y, rad);
          grad.addColorStop(0, `rgba(${r},${g},${b},${(a / 255).toFixed(3)})`);
          grad.addColorStop(1, `rgba(${r},${g},${b},0)`);
          sCtx.fillStyle = grad;
          sCtx.beginPath();
          sCtx.arc(pt.x, pt.y, rad, 0, Math.PI * 2);
          sCtx.fill();
        }
      }
      sCtx.restore();
    }

    // 2. 动态天文晨昏线（低分辨 ImageData + 双线性平滑放大，丝滑无网格块）
    if (layers.terminator && currentTimeIso) {
      const { subsolarLon, subsolarLat } = computeSubsolarPoint(currentTimeIso);
      const scale = 12;
      const gw = Math.max(2, Math.ceil(this.width / scale));
      const gh = Math.max(2, Math.ceil(this.height / scale));
      const off = document.createElement('canvas');
      off.width = gw;
      off.height = gh;
      const oCtx = off.getContext('2d');
      if (oCtx) {
        const img = oCtx.createImageData(gw, gh);
        const data = img.data;
        for (let r = 0; r < gh; r++) {
          const y = (r + 0.5) * scale;
          for (let c = 0; c < gw; c++) {
            const x = (c + 0.5) * scale;
            let ll: maplibregl.LngLat;
            try {
              ll = this.map.unproject([x, y]);
            } catch {
              continue;
            }
            if (!Number.isFinite(ll.lng) || !Number.isFinite(ll.lat) || Math.abs(ll.lat) > 85) continue;
            const elev = solarElevationDeg(ll.lng, ll.lat, subsolarLon, subsolarLat);
            const idx = (r * gw + c) * 4;
            if (elev < -6) {
              data[idx] = 2;
              data[idx + 1] = 7;
              data[idx + 2] = 22;
              data[idx + 3] = 84;
            } else if (elev < 3) {
              const t = (3 - elev) / 9;
              const twilight = Math.max(0, 1 - Math.abs(elev + 1.5) / 4.2);
              data[idx] = Math.round(2 + twilight * 195);
              data[idx + 1] = Math.round(7 + twilight * 98);
              data[idx + 2] = Math.round(22 + twilight * 24);
              data[idx + 3] = Math.round(t * 78 + twilight * 24);
            }
          }
        }
        oCtx.putImageData(img, 0, 0);
        sCtx.save();
        sCtx.imageSmoothingEnabled = true;
        sCtx.imageSmoothingQuality = 'high';
        sCtx.drawImage(off, 0, 0, this.width, this.height);
        sCtx.restore();
      }
    }

    this.scalarDirty = false;
  }

  private stepWindParticles() {
    const { layers, weather } = this.state;
    if (!layers.weather || !weather?.available || !weather.u || !weather.v) return;

    const tCtx = this.trailCtx;
    // 渐隐尾迹（destination-out 保持透明底，不污染底层 WebGL 地图）
    tCtx.save();
    tCtx.globalCompositeOperation = 'destination-out';
    tCtx.fillStyle = 'rgba(0, 0, 0, 0.085)';
    tCtx.fillRect(0, 0, this.width, this.height);
    tCtx.restore();

    const zoom = this.map.getZoom();
    // 速度缩放与地图缩放联动，保证近景远景观感都优雅自然
    const degStepScale = 0.017 / Math.pow(1.18, Math.max(0, zoom - 4));

    tCtx.save();
    tCtx.lineCap = 'round';
    for (let i = 0; i < this.particles.length; i++) {
      const p = this.particles[i];
      p.age += 1;
      if (p.age > p.maxAge || p.lon < 70.5 || p.lon > 139.5 || p.lat < 14.5 || p.lat > 55.5) {
        this.spawnParticle(p);
        continue;
      }
      const sample = sampleWeatherGrid(weather, p.lon, p.lat);
      if (!sample) {
        this.spawnParticle(p);
        continue;
      }
      const speed = Math.hypot(sample.u, sample.v);
      if (speed < 0.25) {
        this.spawnParticle(p);
        continue;
      }
      const p0 = this.map.project([p.lon, p.lat]);
      const cosLat = Math.max(0.45, Math.cos((p.lat * Math.PI) / 180));
      p.lon += (sample.u * degStepScale) / cosLat;
      p.lat += sample.v * degStepScale;
      const p1 = this.map.project([p.lon, p.lat]);

      if (
        p0.x < -20 ||
        p0.y < -20 ||
        p0.x > this.width + 20 ||
        p0.y > this.height + 20 ||
        Math.hypot(p1.x - p0.x, p1.y - p0.y) > 45
      ) {
        continue;
      }

      const lifeFade = Math.sin((p.age / p.maxAge) * Math.PI);
      const alpha = Math.min(0.88, (0.28 + Math.min(speed, 16) * 0.038) * lifeFade);
      let stroke = `rgba(125, 211, 252, ${alpha.toFixed(3)})`; // 冰青柔风
      if (speed >= 12) {
        stroke = `rgba(251, 191, 36, ${Math.min(0.95, alpha * 1.15).toFixed(3)})`; // 强风琥珀金
      } else if (speed >= 7.5) {
        stroke = `rgba(45, 212, 191, ${alpha.toFixed(3)})`; // 有效风速青绿
      }
      tCtx.strokeStyle = stroke;
      tCtx.lineWidth = speed >= 11 ? 1.7 : 1.25;
      tCtx.beginPath();
      tCtx.moveTo(p0.x, p0.y);
      tCtx.lineTo(p1.x, p1.y);
      tCtx.stroke();
    }
    tCtx.restore();
  }

  private drawCorridorsAndNodePulses(nowMs: number) {
    const ctx = this.ctx;
    const {
      nodes,
      corridors,
      hourIdx,
      layers,
      hoveredCorridorId,
      selectedCorridorId,
      selectedNodeId,
    } = this.state;

    const nodeMap = new Map<string, DispatchNode>();
    for (const n of nodes) nodeMap.set(n.node_id, n);

    const arcs: ProjectedArc[] = [];
    const pairCounts = new Map<string, number>();

    // 1. 72 条特高压直流 / 省间交流 / 省内断面弧线与潮流光束脉冲
    if (layers.corridors && corridors.length > 0) {
      ctx.save();
      for (const c of corridors) {
        const fn = nodeMap.get(c.from_node);
        const tn = nodeMap.get(c.to_node);
        if (!fn || !tn) continue;
        const pFrom = this.map.project([fn.load_lon, fn.load_lat]);
        const pTo = this.map.project([tn.load_lon, tn.load_lat]);
        if (
          Math.max(pFrom.x, pTo.x) < -100 ||
          Math.min(pFrom.x, pTo.x) > this.width + 100 ||
          Math.max(pFrom.y, pTo.y) < -100 ||
          Math.min(pFrom.y, pTo.y) > this.height + 100
        ) {
          continue;
        }

        const rawGw = c.hourly_gw?.[hourIdx] ?? 0;
        const absGw = Math.abs(rawGw);
        const effCap = Math.max(0.2, c.eff_cap_gw || c.cap_gw || 1);
        const loadingPct = Math.min(115, (absGw / effCap) * 100);
        const forward = rawGw >= 0;

        // 同对节点多通道自动分弧，避免重叠遮挡
        const pairKey = [c.from_node, c.to_node].sort().join(':');
        const seen = pairCounts.get(pairKey) || 0;
        pairCounts.set(pairKey, seen + 1);
        const sign = seen % 2 === 0 ? 1 : -1;
        const bendFactor = (c.kind === 'uhvdc' ? 0.19 : c.kind === 'intra_section' ? 0.24 : 0.14) * (1 + Math.floor(seen / 2) * 0.45) * sign;

        const mx = (pFrom.x + pTo.x) * 0.5;
        const my = (pFrom.y + pTo.y) * 0.5;
        const dx = pTo.x - pFrom.x;
        const dy = pTo.y - pFrom.y;
        const cx = mx - dy * bendFactor;
        const cy = my + dx * bendFactor;

        const x0 = forward ? pFrom.x : pTo.x;
        const y0 = forward ? pFrom.y : pTo.y;
        const x1 = forward ? pTo.x : pFrom.x;
        const y1 = forward ? pTo.y : pFrom.y;

        arcs.push({ corridor: c, x0, y0, cx, cy, x1, y1, gw: rawGw, loadingPct, forward });

        const isActive = c.corridor_id === hoveredCorridorId || c.corridor_id === selectedCorridorId;
        const isCongested = loadingPct >= 88;
        const isWarning = loadingPct >= 70 && !isCongested;

        const baseColor = isCongested
          ? '244, 63, 94' // 拥堵绯红
          : isWarning
            ? '245, 158, 11' // 高载琥珀
            : c.kind === 'uhvdc'
              ? '34, 211, 238' // 特高压电光青
              : c.kind === 'intra_section'
                ? '167, 139, 250' // 省内断面星紫
                : '56, 189, 248'; // 省间交流天青

        const baseWidth =
          (c.kind === 'uhvdc' ? 1.9 : c.kind === 'intra_section' ? 1.7 : 1.15) +
          Math.min(2.6, absGw * 0.18) +
          (isActive ? 1.5 : 0);

        // 柔和底轨光晕
        ctx.save();
        if (c.kind === 'intra_section') ctx.setLineDash([5, 4]);
        ctx.strokeStyle = `rgba(${baseColor}, ${isActive ? 0.92 : isCongested ? 0.58 : c.kind === 'uhvdc' ? 0.34 : 0.22})`;
        ctx.lineWidth = baseWidth;
        if (isActive || isCongested) {
          ctx.shadowColor = `rgba(${baseColor}, 0.85)`;
          ctx.shadowBlur = isActive ? 14 : 9;
        }
        ctx.beginPath();
        ctx.moveTo(x0, y0);
        ctx.quadraticCurveTo(cx, cy, x1, y1);
        ctx.stroke();
        ctx.restore();

        // 动态脉冲光弹（仅在有潮流时沿真实送电方向行进）
        if (absGw >= 0.08) {
          const speedHz = 0.14 + Math.min(0.46, loadingPct * 0.0036);
          const seed = (c.corridor_id.charCodeAt(0) * 19 + c.corridor_id.charCodeAt(c.corridor_id.length - 1) * 7) % 100;
          const cometCount = c.kind === 'uhvdc' || isCongested || isActive ? 3 : 2;
          const tailLen = c.kind === 'uhvdc' || isActive ? 0.11 : 0.085;

          for (let k = 0; k < cometCount; k++) {
            const headT = ((nowMs * 0.001 * speedHz + seed * 0.01 + k / cometCount) % 1 + 1) % 1;
            const tailT = Math.max(0, headT - tailLen);
            const [hx, hy] = quadPoint(x0, y0, cx, cy, x1, y1, headT);
            const [tx, ty] = quadPoint(x0, y0, cx, cy, x1, y1, tailT);

            const grad = ctx.createLinearGradient(tx, ty, hx, hy);
            grad.addColorStop(0, `rgba(${baseColor}, 0)`);
            grad.addColorStop(0.65, `rgba(${baseColor}, ${isCongested ? 0.85 : 0.7})`);
            grad.addColorStop(1, `rgba(255, 255, 255, ${isActive ? 1 : 0.92})`);

            ctx.strokeStyle = grad;
            ctx.lineWidth = Math.max(1.8, baseWidth * 1.15);
            ctx.lineCap = 'round';
            ctx.beginPath();
            ctx.moveTo(tx, ty);
            const midT = (tailT + headT) * 0.5;
            const [qmx, qmy] = quadPoint(x0, y0, cx, cy, x1, y1, midT);
            ctx.quadraticCurveTo(qmx, qmy, hx, hy);
            ctx.stroke();

            // 光弹头部高亮星核
            ctx.fillStyle = isCongested ? '#ffe4e6' : '#f0fdff';
            ctx.beginPath();
            ctx.arc(hx, hy, isActive ? 3.2 : isCongested ? 2.5 : 1.9, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }
      ctx.restore();
    }
    this.projectedArcs = arcs;

    // 2. 38 核心调度节点呼吸脉冲环（高弃电/选中节点发射雷达波纹）
    if (layers.nodes && nodes.length > 0) {
      const pulsePhase = (nowMs % 2400) / 2400;
      ctx.save();
      for (const n of nodes) {
        const curtGw = n.hourly?.re_curtail_gw?.[hourIdx] ?? 0;
        const util = n.hourly?.util_pct?.[hourIdx] ?? n.re_util_pct;
        const isSelected = n.node_id === selectedNodeId;
        const isHighCurt = curtGw >= 1.0 || util < 90;
        const isMedCurt = !isHighCurt && (curtGw >= 0.3 || util < 96);
        if (!isSelected && !isHighCurt && !isMedCurt) continue;

        const pt = this.map.project([n.load_lon, n.load_lat]);
        if (pt.x < -40 || pt.y < -40 || pt.x > this.width + 40 || pt.y > this.height + 40) continue;

        const rgb = isSelected ? '56, 189, 248' : isHighCurt ? '244, 63, 94' : '245, 158, 11';
        const maxR = isSelected ? 28 : isHighCurt ? 26 : 19;
        const r1 = 6 + pulsePhase * maxR;
        const a1 = (1 - pulsePhase) * (isSelected ? 0.85 : isHighCurt ? 0.72 : 0.45);
        ctx.strokeStyle = `rgba(${rgb}, ${a1.toFixed(3)})`;
        ctx.lineWidth = isSelected ? 2.2 : 1.6;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, r1, 0, Math.PI * 2);
        ctx.stroke();

        if (isHighCurt || isSelected) {
          const p2 = (pulsePhase + 0.5) % 1;
          const r2 = 6 + p2 * maxR;
          const a2 = (1 - p2) * 0.55;
          ctx.strokeStyle = `rgba(${rgb}, ${a2.toFixed(3)})`;
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, r2, 0, Math.PI * 2);
          ctx.stroke();
        }
      }
      ctx.restore();
    }
  }

  private drawLabels() {
    const ctx = this.ctx;
    const zoom = this.map.getZoom();
    const { layers, nodes, selectedNodeId, selectedCorridorId } = this.state;

    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';

    // 1. 省级中文简称标注（轻盈不抢戏，放大时平滑淡出给场站让位）
    if (zoom >= 3.2 && zoom <= 7.2) {
      const alpha = zoom > 5.8 ? Math.max(0.18, 0.72 * (1 - (zoom - 5.8) / 1.8)) : 0.72;
      ctx.font = '500 11px "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
      for (const meta of Object.values(PROVINCE_LABELS)) {
        if (meta.compact && zoom < 4.4) continue;
        const pt = this.map.project(meta.coord);
        if (pt.x < 30 || pt.y < 70 || pt.x > this.width - 30 || pt.y > this.height - 70) continue;
        ctx.fillStyle = `rgba(3, 8, 20, ${(alpha * 0.85).toFixed(2)})`;
        ctx.fillText(meta.short, pt.x + 1, pt.y + 1);
        ctx.fillStyle = `rgba(203, 224, 248, ${alpha.toFixed(2)})`;
        ctx.fillText(meta.short, pt.x, pt.y);
      }
    }

    // 2. 选中节点或放大视图下的调度节点标签
    if (layers.nodes && nodes.length > 0 && (zoom >= 5.2 || selectedNodeId)) {
      ctx.font = '600 11px "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
      for (const n of nodes) {
        const isSel = n.node_id === selectedNodeId;
        if (!isSel && zoom < 5.4) continue;
        const pt = this.map.project([n.load_lon, n.load_lat]);
        if (pt.x < 30 || pt.y < 70 || pt.x > this.width - 30 || pt.y > this.height - 70) continue;
        const text = n.name;
        const yOff = pt.y - 16;
        const tw = ctx.measureText(text).width + 12;
        ctx.fillStyle = isSel ? 'rgba(14, 116, 144, 0.92)' : 'rgba(6, 14, 30, 0.78)';
        ctx.strokeStyle = isSel ? 'rgba(56, 189, 248, 0.95)' : 'rgba(56, 189, 248, 0.35)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(pt.x - tw / 2, yOff - 9, tw, 18, 4);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = '#f0f9ff';
        ctx.fillText(text, pt.x, yOff + 0.5);
      }
    }

    // 3. 选中通道常驻潮流标签（悬停态统一由跟随鼠标的 DOM 浮窗展示，避免双标签重叠）
    if (layers.corridors && selectedCorridorId) {
      const target = this.projectedArcs.find((a) => a.corridor.corridor_id === selectedCorridorId);
      if (target) {
        const [mx, my] = quadPoint(target.x0, target.y0, target.cx, target.cy, target.x1, target.y1, 0.5);
        const label = `${target.corridor.name} · ${target.gw >= 0 ? '+' : ''}${target.gw.toFixed(1)} GW (${target.loadingPct.toFixed(0)}%)`;
        ctx.font = '600 11px "DM Mono", "PingFang SC", sans-serif';
        const tw = ctx.measureText(label).width + 16;
        const lx = Math.max(tw / 2 + 12, Math.min(this.width - tw / 2 - 12, mx));
        const ly = Math.max(82, Math.min(this.height - 96, my - 14));
        ctx.fillStyle = 'rgba(6, 13, 28, 0.92)';
        ctx.strokeStyle = target.loadingPct >= 88 ? '#f43f5e' : target.loadingPct >= 70 ? '#f59e0b' : '#22d3ee';
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.roundRect(lx - tw / 2, ly - 11, tw, 22, 6);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = '#f8fafc';
        ctx.fillText(label, lx, ly + 0.5);
      }
    }

    ctx.restore();
  }

  private tick(nowMs: number) {
    if (this.destroyed) return;
    this.rafId = requestAnimationFrame(this.tick);

    const center = this.map.getCenter();
    const camSig = `${center.lng.toFixed(4)},${center.lat.toFixed(4)},${this.map.getZoom().toFixed(3)},${this.map.getPitch().toFixed(1)},${this.map.getBearing().toFixed(1)}`;
    if (camSig !== this.lastCameraSig) {
      this.lastCameraSig = camSig;
      this.scalarDirty = true;
    }

    if (this.scalarDirty) {
      this.rebuildStaticBackgroundLayer();
    }

    this.stepWindParticles();

    // 合成最终帧
    this.ctx.clearRect(0, 0, this.width, this.height);
    if (this.state.layers.terminator || (this.state.layers.weather && this.state.weatherField !== 'wind')) {
      this.ctx.drawImage(this.scalarCanvas, 0, 0, this.width, this.height);
    }
    if (this.state.layers.weather && this.state.weather?.available) {
      this.ctx.drawImage(this.trailCanvas, 0, 0, this.width, this.height);
    }
    this.drawCorridorsAndNodePulses(nowMs);
    this.drawLabels();
  }
}
