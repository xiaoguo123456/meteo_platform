import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import { createChinaConicProjection, interpolateRamp, type ChinaShapeCollection, type Position } from './chinaMapGeo';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { Icon } from './PanoramaUI';
import {
  ASSET_COLORS, ASSET_TYPES, entityKey, entityName, fmt, signed, shortTime, WEATHER_TYPES,
  type AssetFilter, type AssetPoint, type FlowFilter, type FlowRow, type MapView, type PanoramaWeatherPayload,
  type PriceMode, type ProvinceRow, type SelectedEntity, type WeatherLayer,
} from './energyPanoramaUtils';
import {
  assetRadius, clusterAssets, drawWeather, project, weatherAt, weatherScales, type MapFrame,
} from './EnergyPanoramaCanvas';
import {
  MAP_BOX, MAP_FRAME, exchangeScale, flowCurve, flowName, layoutLabels, marketValue,
  provinceFill, ramps, renewableScale, routeMarks, screenRoute, valueLabel,
} from './panoramaMapData';
import { buildAtlas, AtlasBase, AtlasLabels, Islands, PowerLines, Terrain } from './PanoramaAtlas';
import { BUSY_LOADING_PCT, HIGH_LOADING_PCT, IMPACTS, LOAD_COLORS } from './gridFlow';
import { hasImpacts, impactText, loadByProvince } from './panoramaInsights';
import { overviewLabels, type MapObstacle } from './panoramaLabels';
import { formatNetExchangeGw } from './netExchangeFormat';

export type MapLayers = { routes: boolean; terrain: boolean; labels: boolean; nodes: boolean; night: boolean };
export const defaultLayers: MapLayers = { routes: true, terrain: true, labels: false, nodes: false, night: false };

type MapProps = {
  shapes: ChinaShapeCollection;
  grid: GridDispatchPayload;
  index: number;
  view: MapView;
  rows: ProvinceRow[];
  flows: FlowRow[];
  displayedFlows: FlowRow[];
  filter: FlowFilter;
  asset: AssetFilter;
  points: AssetPoint[];
  mode: PriceMode;
  field: WeatherLayer;
  weather: PanoramaWeatherPayload | null;
  selected: SelectedEntity | null;
  hover: SelectedEntity | null;
  onSelect: (entity: SelectedEntity | null) => void;
  onGroup: (points: AssetPoint[]) => void;
  layers: MapLayers;
  presenting: boolean;
  controls: (overview: boolean) => ReactNode;
};
type Tip = { x: number; y: number; title: string; value: string; detail?: string };

function Legend({ impactMode, view, weather, field, mode, asset, layers, count }: Pick<MapProps,
  'view' | 'weather' | 'field' | 'mode' | 'asset' | 'layers'> & {
  impactMode: boolean; count: number;
}) {
  function colorScale(title: string, unit: string, palette: string[], left: string, center: string, right: string) {
    return <>
      <b>{title}{unit && <small>{unit}</small>}</b>
      <span className="ep-gradient" style={{ background: 'linear-gradient(90deg,' + palette.join(',') + ')' }}/>
      <div className="ep-legend-ticks"><span>{left}</span><span>{center}</span><span>{right}</span></div>
    </>;
  }
  function content() {
    if (view === 'exchange') return colorScale('省间净送受', 'GW', exchangeScale, '受入 30+', '0', '送出 30+');
    if (view === 'renewable') return colorScale('风光消纳率', '', renewableScale, '≤ 70%', '85%', '100%');
    if (view === 'price') return mode === 'hour' ?
      colorScale('日前电价 P50', '元/MWh', ramps.price, '≤ 0', '350', '700+') :
      colorScale(mode === 'stress' ? '压力情景 · 正净收益' : '储能日净收益', '万元', ramps.price, '0', '0.6', '1.2+');
    if (view === 'assets') return <>
      <b>{ASSET_TYPES[asset]}装机容量</b>
      <div className="ep-bubble-key" style={{ color: ASSET_COLORS[asset] }}><i/><i/><i/><span>小 → 大</span></div>
    </>;
    if (field === 'basin') return colorScale('来水相对常年', '', ramps.basin, '−40%', '0', '+40%');
    if (!weather) return null;
    const { min, max, colors } = weatherScales[field];
    return <>
      {colorScale(weather.model?.toUpperCase() + ' · ' + WEATHER_TYPES[field], weather.units || '', colors,
        String(min), String((min + max) / 2), max + (field === 'cloud' ? '' : '+'))}
      <span>{shortTime(weather.valid_time)}{layers.night && ' · 昼夜'}</span>
    </>;
  }
  return <div className="ep-legend">
    {content()}
    {count > 0 && (impactMode ? <div className="ep-load-key">
      {[IMPACTS.supply, IMPACTS.renewable, IMPACTS.cost].map(item =>
        <span key={item.label}><i style={{ background: item.color }}/>{item.label}</span>)}
    </div> : <div className="ep-load-key">
      <span><i style={{ background: LOAD_COLORS.normal }}/>正常</span>
      <span><i style={{ background: LOAD_COLORS.busy }}/>紧张<small>≥{BUSY_LOADING_PCT}%</small></span>
      <span><i style={{ background: LOAD_COLORS.high }}/>高载<small>≥{HIGH_LOADING_PCT}%</small></span>
    </div>)}
  </div>;
}

function useViewport() {
  const host = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 900, height: 560 });
  const [pos, setPos] = useState({ k: 1, x: 0, y: 0 });
  const reset = useCallback(() => setPos({ k: 1, x: 0, y: 0 }), []);
  useLayoutEffect(() => {
    const el = host.current!;
    const update = () => {
      if (!el.clientWidth || !el.clientHeight) return;
      setSize({ width: el.clientWidth, height: el.clientHeight });
      reset();
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [reset]);
  const clamp = useCallback((k: number, x: number, y: number) => ({
    k, x: Math.min(0, Math.max(size.width * (1 - k), x)), y: Math.min(0, Math.max(size.height * (1 - k), y)),
  }), [size]);
  const zoom = useCallback((factor: number, x = size.width / 2, y = size.height / 2) => {
    setPos(prev => {
      const k = Math.max(1, Math.min(64, prev.k * factor));
      return clamp(k, x - (x - prev.x) * k / prev.k, y - (y - prev.y) * k / prev.k);
    });
  }, [clamp, size]);
  useEffect(() => {
    const el = host.current!;
    function onWheel(e: WheelEvent) {
      if (e.ctrlKey || e.metaKey || (!e.deltaY && !e.deltaX)) return;
      const rect = el.getBoundingClientRect();
      e.preventDefault();
      zoom(Math.exp(-Math.max(-240, Math.min(240, e.deltaY)) * .002), e.clientX - rect.left, e.clientY - rect.top);
    }
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [zoom]);
  const start = useRef<{ px: number; py: number; x: number; y: number } | null>(null);
  const moved = useRef(false);
  const handlers = {
    onPointerDown(e: PointerEvent<HTMLDivElement>) {
      if (e.button !== 0) return;
      moved.current = false;
      start.current = { px: e.clientX, py: e.clientY, x: pos.x, y: pos.y };
    },
    onPointerMove(e: PointerEvent<HTMLDivElement>) {
      if (!start.current || pos.k <= 1) return;
      const dx = e.clientX - start.current.px, dy = e.clientY - start.current.py;
      if (!moved.current && Math.hypot(dx, dy) < 4) return;
      moved.current = true;
      e.currentTarget.setPointerCapture(e.pointerId);
      setPos(clamp(pos.k, start.current.x + dx, start.current.y + dy));
    },
    onPointerUp() { start.current = null; },
    onPointerLeave() { start.current = null; },
    onPointerCancel() { start.current = null; },
  };
  const frame: MapFrame = useMemo(() => ({ ...size, ...pos }), [size, pos]);
  const center = useCallback(([x, y]: Position, k: number) => {
    setPos(clamp(k, size.width / 2 - x * k, size.height / 2 - y * k));
  }, [clamp, size]);
  return { host, frame, moved, handlers, zoom, center, reset };
}

export default function EnergyPanoramaMap({
  shapes, grid, index, view, rows, flows, displayedFlows, filter, asset, points, mode, weather, field,
  hover, selected, onSelect, onGroup, controls, layers, presenting,
}: MapProps) {
  const id = useId();
  const { host, frame, moved, handlers, zoom, center, reset } = useViewport();
  const { width, height, k, x, y } = frame;
  const small = window.matchMedia('(max-width: 750px)').matches;
  const atlas = useMemo(() => buildAtlas(shapes), [shapes]);
  // 将 SVG 的 xMidYMid meet 变换同步给画布格点反查、散点聚合和鼠标坐标。
  const { mainProj } = atlas;
  const box = MAP_BOX;
  const scale = Math.min(width / box.width, height / box.height);
  const left = (width - scale * box.width) / 2 - box.x * scale;
  const top = (height - scale * box.height) / 2 - box.y * scale;
  const proj = useMemo(() => {
    const [dx, dy] = mainProj.translate();
    return createChinaConicProjection(MAP_FRAME.width, MAP_FRAME.height, MAP_FRAME.padX, MAP_FRAME.padY)
      .scale(mainProj.scale() * scale)
      .translate([left + dx * scale, top + dy * scale]);
  }, [mainProj, left, top, scale]);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [tip, setTip] = useState<Tip | null>(null);
  const [over, setOver] = useState<SelectedEntity | null>(null);
  const selectedFlow = selected?.kind === 'corridor' ? flows.find(f => f.c.corridor_id === selected.corridor.corridor_id) : undefined;
  const active = selectedFlow ? selected : hover || over || selected;
  const focusKey = entityKey(active);
  const time = grid.times[index];
  const rowByCode = useMemo(() => new Map(rows.map(row => [row.code, row])), [rows]);
  const province = selected?.kind === 'province' ? rowByCode.get(selected.code) : undefined;
  const impactMode = view === 'exchange' && filter === 'high' && hasImpacts(flows);
  const counts = useMemo(() => view === 'exchange' ? loadByProvince(rows, flows, impactMode) : new Map<string, number | null>(), [view, rows, flows, impactMode]);
  const routes = useMemo(() => {
    if (!layers.routes) return [];
    return displayedFlows.map(flow => ({ flow, line: flowCurve(flow, MAP_FRAME, mainProj) }));
  }, [displayedFlows, layers.routes, mainProj]);
  const focusAreas = new Set(routes.flatMap(({ flow }) => [flow.origin.province, flow.destination.province]));
  const clusters = useMemo(() => view === 'assets' ? clusterAssets(points, proj, frame)
    .map(c => ({ ...c, r: assetRadius(c.mw, frame) })) : [], [view, points, proj, frame]);
  const nodes = useMemo(() => view === 'exchange' && !selectedFlow && layers.nodes ?
    grid.nodes.map(node => {
      const [x, y] = project(frame, proj, [node.load_lon, node.load_lat]);
      return { node, x, y, r: 4 };
    }) : [], [grid.nodes, frame, proj, view, layers.nodes, selectedFlow]);
  const overview = k === 1 && !selectedFlow && view !== 'assets' && view !== 'weather' &&
    (view !== 'price' || mode === 'hour') && !nodes.length;
  const [obstacles, setObstacles] = useState<MapObstacle[]>([]);
  const hasRoutes = routes.length > 0;
  useLayoutEffect(() => {
    const map = host.current;
    if (!overview || !map?.parentElement) return;
    const rect = map.getBoundingClientRect();
    const blocked = map.parentElement.querySelectorAll('.ep-legend, .ep-isles, .ep-zoom, .ep-layer-trigger, .ep-tabs, .ep-flow-switch');
    const dx = rect.left + left, dy = rect.top + top;
    setObstacles(Array.from(blocked, el => {
      const b = el.getBoundingClientRect();
      return { left: (b.left - dx) / scale, right: (b.right - dx) / scale,
        top: (b.top - dy) / scale, bottom: (b.bottom - dy) / scale };
    }));
  }, [host, overview, hasRoutes, left, top, scale, small, presenting, impactMode]);
  const labels = useMemo(() => overview ? overviewLabels({
    rows, flows, routes, impactMode, selected: province, view, projection: mainProj, time, small, more: layers.labels, obstacles,
  }) : null, [overview, rows, flows, routes, impactMode, province, view, mainProj, time, small, layers.labels, obstacles]);
  const screenLines = useMemo(() => overview ? [] : routes.map(({ line }) => screenRoute(line, frame, scale, left, top)),
    [overview, routes, frame, scale, left, top]);
  const detailLabels = useMemo(() => {
    if (overview || selectedFlow) return [];
    const marks = [...clusters, ...nodes, ...screenLines.flatMap(line => routeMarks(line, true))];
    const anchors = atlas.labels.map(l => ({ ...l, x: l.x * scale + left, y: l.y * scale + top }));
    return layoutLabels(anchors, rowByCode, frame, proj, view, time, mode, selected, marks);
  }, [overview, atlas, rowByCode, frame, proj, view, time, mode, selected, selectedFlow, clusters, nodes, screenLines, scale, left, top]);
  const picked = useMemo(() => selected && view === 'assets'
    ? points.find(p => entityKey(p.entity) === entityKey(selected)) : undefined, [selected, view, points]);
  // 省内断面在全国尺度可能只有几个像素。依两端真实投影取景，播放和反向时保持镜头不动。
  const autoCentered = useRef(false);
  useLayoutEffect(() => {
    if (selected?.kind === 'corridor') {
      const c = selected.corridor;
      const ends = grid.nodes.filter(n => n.node_id === c.from_node || n.node_id === c.to_node);
      const [a, b] = ends.map(n => proj([n.load_lon, n.load_lat]));
      if (a && b) {
        const scale = Math.min(28, .48 * width / Math.max(1, Math.abs(a[0] - b[0])),
          .4 * height / Math.max(1, Math.abs(a[1] - b[1])));
        center([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], Math.max(1, scale));
        autoCentered.current = true;
      }
    } else if (picked) {
      const xy = proj([picked.lon, picked.lat]);
      if (xy) { center(xy, 9); autoCentered.current = true; }
    } else if (autoCentered.current) {
      reset();
      autoCentered.current = false;
    }
  }, [selected, picked, grid.nodes, proj, center, width, height, reset]);
  const detailLine = selectedFlow && screenLines[0];
  const hasWeather = view === 'weather' && field !== 'basin' && weather != null;
  useLayoutEffect(() => {
    if (!hasWeather || !weather || !canvas.current) return;
    const outline = new Path2D();
    outline.addPath(new Path2D(atlas.land), new DOMMatrix([scale, 0, 0, scale, left, top]));
    drawWeather(canvas.current, weather, frame, proj, outline, layers.night);
  }, [hasWeather, weather, frame, proj, atlas, layers.night, scale, left, top]);
  const onLeave = () => { setTip(null); setOver(null); };
  useEffect(onLeave, [filter, asset, field, index, mode, frame]);
  const events = (entity: SelectedEntity | null, title: string, value: string, detail?: string, action?: () => void) => ({
    onPointerMove(e: PointerEvent<SVGElement>) {
      if (e.pointerType === 'touch' || e.buttons || !host.current) return;
      const b = host.current.getBoundingClientRect();
      const px = e.clientX - b.left, py = e.clientY - b.top;
      let current = value;
      if (hasWeather && weather && entity?.kind === 'province') {
        const p = proj.invert?.([(px - x) / k, (py - y) / k]);
        const v = p && weatherAt(weather, p[0], p[1]);
        current = v != null ? fmt(v) + ' ' + weather.units : '此处无气象数据';
      }
      setTip({ x: px, y: py, title, value: current, detail });
      setOver(entity);
    },
    onPointerLeave: onLeave,
    onClick() {
      if (moved.current) return;
      onLeave();
      if (action) action();
      else onSelect(entity);
    },
  });
  function provinceEvents(row?: ProvinceRow, entity = row?.entity) {
    if (!row) return {};
    const value = row.net === 0 ? '送受平衡' : (row.net > 0 ? '净送出 ' : '净受入 ') + fmt(Math.abs(row.net), 2) + ' GW';
    if (view === 'price') {
      const s = row.markets.map(p => {
        const v = marketValue(p, mode, time);
        return p.name + ' ' + (v == null ? '—' : valueLabel(v, mode) + (mode === 'hour' ? ' 元/MWh' : ' 万元'));
      });
      return events(entity!, row.name, s.join(' · ') || '无交易区数据');
    }
    if (view === 'exchange') return events(row.entity, row.name, value, counts.get(row.code) == null ?
      '部分通道缺少方向限额' : (impactMode ? '关联瓶颈 ' : '关联高载通道 ') + counts.get(row.code) + ' 条');
    if (view === 'renewable') {
      const sub = row.worstNode && row.util != null && row.worstNode.util < row.util - 0.5
        ? ' · ' + row.worstNode.node.name + ' ' + fmt(row.worstNode.util) + '%'
        : '';
      return events(entity!, row.name,
        '消纳率 ' + fmt(row.util) + '%', '弃风弃光 ' + fmt(row.curtail, 2) + ' GW' + sub);
    }
    return events(entity!, row.name, value, hasWeather ? undefined : '负荷 ' + fmt(row.load) + ' GW · 风光 ' + fmt(row.output) + ' GW');
  }
  const transform = 'translate(' + (x + (k - 1) * left) / scale + ' ' + (y + (k - 1) * top) / scale + ') scale(' + k + ')';
  return <>
    <div ref={host} className={'ep-map' + (k > 1 ? ' ep-zoomed' : '')} {...handlers}
      onDoubleClick={e => { const b = e.currentTarget.getBoundingClientRect(); zoom(1.7, e.clientX - b.left, e.clientY - b.top); }}>
      <svg className="ep-geo" viewBox={[box.x, box.y, box.width, box.height].join(' ')}
        aria-label="全国电力分布图" role="group" preserveAspectRatio="xMidYMid meet"
        onClick={e => { if (!moved.current && e.target === e.currentTarget) { reset(); onSelect(null); } }}>
        <g transform={transform}>
          <AtlasBase id={id} atlas={atlas} zoomed={k > 1}/>
          <g className="ep-provinces">
            {atlas.mainPaths.map(p => {
              const row = rowByCode.get(p.code);
              const dim = view === 'exchange' && (province || selectedFlow) && p.code !== province?.code && !focusAreas.has(p.name);
              return <path key={p.code} id={id + 'ad' + p.code} d={p.d} data-province={p.code} data-code={p.code}
                fill={provinceFill(row, view, time, mode)} opacity={dim ? .46 : 1}
                className={focusKey === 'p' + p.code ? 'is-highlight' : ''} {...provinceEvents(row)}/>;
            })}
          </g>
          <Terrain id={id} visible={layers.terrain && view !== 'weather'} zoom={k}/>
          {province && <use href={'#' + id + 'ad' + province.code} fill="none" stroke="#214ea6" strokeWidth={2.3 / k} pointerEvents="none"/>}
          <PowerLines impactMode={impactMode} routes={routes} zoom={k}
            active={active?.kind === 'corridor' && !selectedFlow && routes.some(r => r.flow.c.corridor_id === active.corridor.corridor_id) ? active.corridor.corridor_id : undefined}
            events={f => events(f.entity, flowName(f), impactMode && f.impact ?
              f.impact.label + (f.impact.energy == null ? '' : ' · ' + grid.times.length + ' 小时改善 ' + impactText(f) + ' GWh') : fmt(Math.abs(f.flow), 2) + ' GW · ' +
              (f.inactive ? f.limitLabel : f.loading == null ? '负载未知' : fmt(f.loading) + '%'), f.c.name)}/>
          {labels && <AtlasLabels labels={labels} small={small} events={e => provinceEvents(rowByCode.get(e.code), e)}/>}
        </g>
      </svg>
      {hasWeather && <canvas ref={canvas} className="ep-weather" aria-hidden="true"/>}
      {!overview && <svg className="ep-features" width={width} height={height} aria-label="地图明细">
        {hasWeather && <use href={'#' + id + 'land'} transform={'translate(' + (left * k + x) + ' ' + (top * k + y) + ') scale(' + k * scale + ')'}
          stroke="white" strokeWidth={1.1 / k / scale} fill="none"/>}
        {view === 'weather' && field === 'basin' && grid.hydro_nuclear?.basins.map(basin => {
          const e = { kind: 'basin' as const, basin };
          const highlight = focusKey === entityKey(e);
          const [px, py] = project(frame, proj, [basin.gauge_lon, basin.gauge_lat]);
          const color = interpolateRamp(.5 + basin.anomaly_pct / 80, ramps.basin).hex;
          const line = (basin.outline || []).map(p => project(frame, proj, p).join(',')).join(' ');
          return <g key={basin.basin_id} data-basin={basin.basin_id} className="ep-feature"
            {...events(e, basin.name, basin.status + ' · 来水 ' + signed(basin.anomaly_pct) + '%', fmt(basin.discharge_m3s, 0) + ' m³/s')}>
            <polygon points={line} fill={color} stroke={highlight ? 'var(--brand)' : '#799bb9'} strokeWidth={highlight ? 2 : .8} fillOpacity=".9"/>
            <circle cx={px} cy={py} r={highlight ? 7 : 4.5} fill={color} stroke="#ffffff" strokeWidth="1.5"/>
          </g>;
        })}
        {nodes.map(({ node, x: px, y: py }) => {
          const e = { kind: 'node' as const, node };
          const highlight = focusKey === entityKey(e);
          return <g key={node.node_id} className="ep-feature" data-node={node.node_id}
            {...events(e, node.name, '负荷 ' + fmt(node.hourly.load_gw[index]) + ' GW', formatNetExchangeGw(node.hourly.net_export_gw[index], 1))}>
            <circle cx={px} cy={py} r={highlight ? 6 : 3.4} stroke="white" strokeWidth="1.2" fill={highlight ? 'var(--brand)' : '#354d6b'}/>
          </g>;
        })}
        {clusters.map(c => {
          const first = c.items[0].entity;
          const one = c.items.length === 1;
          const highlight = active && c.items.some(a => entityKey(a.entity) === focusKey);
          const color = ASSET_COLORS[asset];
          return <circle key={entityKey(first)} className="ep-feature" data-sites={c.items.length} cx={c.x} cy={c.y}
            r={c.r + (highlight ? 3 : 0)}
            fill={color} fillOpacity={highlight ? 1 : .79} stroke="white" strokeWidth={highlight ? 2 : .9}
            {...events(one ? first : null, one ? entityName(first) : ASSET_TYPES[asset] + ' · ' + c.items.length + (asset === 'county' ? ' 个区县' : ' 个项目'),
              fmt(c.mw) + ' MW', one ? c.items[0].province : '查看明细', one ? undefined : () => onGroup(c.items))}/>;
        })}
        <g className={'ep-map-labels ep-labels-' + view} textAnchor="middle" pointerEvents="none">
          {detailLabels.map(l => <g key={l.code} transform={'translate(' + l.x + ',' + l.y + ')'} className={l.big ? 'ep-prominent' : ''}>
            {l.leader && <g stroke="#6783a7" strokeOpacity=".9">
              <line x1={l.leader.x} y1={l.leader.y} x2={l.leader.endX} y2={l.leader.endY} strokeWidth="1"/>
              {view !== 'assets' && <circle cx={l.leader.x} cy={l.leader.y} r="2.3" fill="#4c6f9a" stroke="white"/>}
            </g>}
            <text dy={l.sub ? (small ? -2 : -4) : 4}>{l.text}</text>
            {l.sub && <text className={'ep-number' + (l.net ? (l.net > 0 ? ' is-send' : ' is-receive') : '')} dy={small ? 10 : l.big ? 16 : 13}>{l.sub}</text>}
            {l.entity && (l.leader || l.big || view === 'price') && <rect x={-l.w} y={-l.h} width={2 * l.w} height={2 * l.h} fill="transparent" pointerEvents="all" className="ep-feature" onClick={() => { if (!moved.current) onSelect(l.entity!); }}/>}
          </g>)}
        </g>
        {selectedFlow && detailLine && <g className="ep-route-detail" pointerEvents="none">
          {[selectedFlow.origin, selectedFlow.destination].map((n, i) => {
            const px = i ? detailLine.x2 : detailLine.x1, py = i ? detailLine.y2 : detailLine.y1;
            const upper = (detailLine.y1 <= detailLine.y2) !== Boolean(i);
            const caption = selectedFlow.flow ? (i ? '受端' : '送端') : (i ? '终点' : '起点');
            const labelY = upper ? -36 : 24;
            const name = n.name.replace(/负荷区|风光区|海风区/g, '');
            return <g key={n.node_id} transform={'translate(' + px + ',' + py + ')'} textAnchor="middle">
              <circle r="12" fill={i ? 'var(--brand)' : 'var(--ep-teal)'} fillOpacity=".18"/>
              <circle r="5.5" fill={i ? 'var(--brand)' : 'var(--ep-teal)'} stroke="white" strokeWidth="1.6"/>
              <text className="ep-end-kind" y={labelY} fill={i ? 'var(--brand-active)' : 'var(--ep-teal)'}>{caption}</text>
              <text y={labelY + (small ? 14 : 18)}>{name}</text>
            </g>;
          })}
        </g>}
      </svg>}
      {tip && <div className="ep-tip" role="tooltip" style={{
        left: tip.x + 15, top: tip.y + 15,
        transform: 'translate(' + (tip.x > width - 242 && tip.x > width / 2 ? 'calc(-100% - 30px)' : '0') + ',' + (tip.y > height - 140 ? 'calc(-100% - 30px)' : '0') + ')',
      }}><strong>{tip.title}</strong><b>{tip.value}</b>{tip.detail && <span>{tip.detail}</span>}</div>}
    </div>
    {!presenting && <div className="ep-map-tools">
      {controls(overview)}
      <div className="ep-zoom">
        <button aria-label="放大地图" title="放大" disabled={k >= 64} onClick={() => zoom(1.35)}><Icon name="plus"/></button>
        <button aria-label="缩小地图" title="缩小" disabled={k === 1} onClick={() => zoom(1 / 1.35)}><Icon name="minus"/></button>
        <button aria-label="回到全国" title="回到全国" onClick={() => { reset(); onSelect(null); }}><Icon name="home"/></button>
      </div>
    </div>}
    <Legend impactMode={impactMode} view={view} weather={weather} asset={asset} field={field} mode={mode} layers={layers}
      count={routes.length}/>
    <Islands atlas={atlas}/>
  </>;
}
