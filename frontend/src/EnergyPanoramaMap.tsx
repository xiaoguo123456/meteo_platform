import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import { geoGraticule, geoPath } from 'd3-geo';
import { buildChinaMapGeometry, interpolateRamp, type ChinaShapeCollection, type Position } from './chinaMapGeo';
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
import { exchangeScale, flowCurve, flowName, layoutLabels, marketValue, noData, provinceFill, ramps, routeMarks, valueLabel } from './panoramaMapData';
import './china-map-base.css';

type MapProps = {
  shapes: ChinaShapeCollection;
  grid: GridDispatchPayload;
  index: number;
  view: MapView;
  rows: ProvinceRow[];
  flows: FlowRow[];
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
  controls?: ReactNode;
};
type Tip = { x: number; y: number; title: string; value: string; detail?: string };
const lineColors = { high: '#df600b', normal: '#008776', unknown: '#79879a' };

function Legend({ view, weather, field, mode, asset, count, night, hasUnknown }: Pick<MapProps, 'view' | 'weather' | 'field' | 'mode' | 'asset'> & {
  count: number; night: boolean; hasUnknown: boolean;
}) {
  const scale = (colors: string[], first: string, mid: string, last: string) => <>
    <span className="ep-gradient" style={{ background: 'linear-gradient(to right,' + colors.join(',') + ')' }}/>
    <div className="ep-legend-ticks"><span>{first}</span><span>{mid}</span><span>{last}</span></div>
  </>;
  const body = () => {
    if (view === 'exchange') return <>
      <b>省间净送受 <span>GW</span></b>
      {scale(exchangeScale, '受入 30+', '0', '送出 30+')}
      {count > 0 && <span className="ep-line-key"><Icon name="line" size={21}/>直流输送前 {count} 条</span>}
    </>;
    if (view === 'corridor') return <>
      <b>通道负载率</b>
      <div className="ep-color-keys"><span><i style={{ background: lineColors.high }}/>≥ 90%</span><span><i style={{ background: lineColors.normal }}/>&lt; 90%</span></div>
      {hasUnknown && <span className="ep-line-key"><i style={{ background: lineColors.unknown }}/>负载未知</span>}
    </>;
    if (view === 'renewable') return <><b>风光消纳率</b>{scale([...ramps.renewable].reverse(), '≤60%', '80%', '100%')}</>;
    if (view === 'price') return <>
      <b>{mode === 'hour' ? '时点电价 P50' : mode === 'stress' ? '压力情景 · 正净收益' : '储能日净收益'} <span>{mode === 'hour' ? '元/MWh' : '万元'}</span></b>
      {mode === 'hour' ? scale(ramps.price, '≤0', '350', '700+') : scale(ramps.price, '0', '0.6', '1.2+')}
      <span className="ep-line-key"><i style={{ background: noData }}/>{mode === 'hour' ? '无统一报价或缺数据' : '无统一报价、观望或缺数据'}</span>
    </>;
    if (view === 'assets') return <>
      <b>{ASSET_TYPES[asset]}装机容量</b>
      <div className="ep-bubble-key" style={{ color: ASSET_COLORS[asset] }}><i/><i/><i/><span>小 → 大</span></div>
    </>;
    if (field === 'basin') return <><b>来水相对常年</b>{scale(ramps.basin, '−40%', '0', '+40%')}</>;
    if (!weather) return null;
    const { min, max, colors } = weatherScales[field];
    return <>
      <b>{weather.model?.toUpperCase()} · {WEATHER_TYPES[field]} <span>{weather.units}</span></b>
      {scale(colors, String(min), String((min + max) / 2), max + (field === 'cloud' ? '' : '+'))}
      <span>{shortTime(weather.valid_time)}{night ? ' · 昼夜' : ''}</span>
    </>;
  };
  return <div className="ep-legend">{body()}</div>;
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
    onPointerDown(e: PointerEvent<SVGSVGElement>) {
      if (e.button !== 0) return;
      moved.current = false;
      start.current = { px: e.clientX, py: e.clientY, x: pos.x, y: pos.y };
    },
    onPointerMove(e: PointerEvent<SVGSVGElement>) {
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
  shapes, grid, index, view, rows, flows, filter, asset, points, mode, weather, field,
  hover, selected, onSelect, onGroup, controls,
}: MapProps) {
  const id = useId();
  const { host, frame, moved, handlers, zoom, center, reset } = useViewport();
  const { width, height, k, x, y } = frame;
  const small = width < 600;
  const inset = useMemo(() => {
    const w = Math.max(46, Math.min(width * .095, height * .15, 98));
    return { x: width - w - (small ? 8 : 21), y: height - w * 1.34 - (small ? 8 : 18), w, h: w * 1.34 };
  }, [width, height, small]);
  const showLayerBar = !!controls;
  const geometry = useMemo(() => buildChinaMapGeometry(shapes, width, height, inset,
    small ? 10 : 38, small ? (showLayerBar ? 36 : 16) : 19), [width, height, shapes, inset, small, showLayerBar]);
  const proj = geometry.mainProj;
  const graticule = useMemo(() => geoPath(proj)(geoGraticule().extent([[20, -18], [190, 79]]).step([10, 10])()) || '', [proj]);
  const canvas = useRef<HTMLCanvasElement>(null);
  const land = useMemo(() => geometry.mainPaths.map(p => p.d).join(' '), [geometry]);
  const outline = useMemo(() => new Path2D(land), [land]);
  const [night, setNight] = useState(false);
  const [showFlows, setShowFlows] = useState(true);
  const [tip, setTip] = useState<Tip | null>(null);
  const [over, setOver] = useState<SelectedEntity | null>(null);
  const selectedFlow = selected?.kind === 'corridor'
    ? flows.find(f => f.c.corridor_id === selected.corridor.corridor_id) : undefined;
  const active = selectedFlow ? selected : hover || over || selected;
  const focusKey = entityKey(active);
  const time = grid.times[index];
  const rowByCode = useMemo(() => new Map(rows.map(row => [row.code, row])), [rows]);
  const visibleFlows = useMemo(() => {
    if (selectedFlow) return [selectedFlow];
    if (view === 'corridor') return flows.filter(f =>
      filter === 'all' || (filter === 'high' ? f.high : f.c.kind === filter) || entityKey(f.entity) === focusKey);
    if (view !== 'exchange' || !showFlows) return [];
    return flows.filter(f => f.c.kind === 'uhvdc' && Math.abs(f.flow) >= .1)
      .sort((a, b) => Math.abs(b.flow) - Math.abs(a.flow)).slice(0, small ? 3 : 5);
  }, [view, filter, flows, showFlows, focusKey, small, selectedFlow]);
  const clusters = useMemo(() => view === 'assets' ? clusterAssets(points, proj, frame)
    .map(c => ({ ...c, r: assetRadius(c.mw, frame) })) : [], [view, points, proj, frame]);
  const routes = useMemo(() => visibleFlows.map(f => ({ f, route: flowCurve(f, frame, proj) })), [visibleFlows, frame, proj]);
  const nodes = useMemo(() => view === 'corridor' && !selectedFlow ? grid.nodes.map(node => {
    const [x, y] = project(frame, proj, [node.load_lon, node.load_lat]);
    return { node, x, y, r: 4 };
  }) : [], [grid.nodes, frame, proj, view, selectedFlow]);
  const marks = useMemo(() => [
    ...clusters, ...nodes, ...routes.flatMap(({ route }) => routeMarks(route, view === 'exchange')),
  ], [clusters, nodes, routes, view]);
  const labels = useMemo(() => layoutLabels(geometry.labels, rowByCode, frame, proj, view, time, mode, active, marks),
    [geometry, rowByCode, frame, proj, view, time, mode, active, marks]);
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
  const detailLine = selectedFlow && routes[0]?.route;
  const routeList = view === 'exchange' && k === 1 && !small && visibleFlows.length > 0 && width >= 850 && height >= 375;
  const hasWeather = view === 'weather' && field !== 'basin' && weather != null;
  useLayoutEffect(() => {
    if (!hasWeather || !weather || !canvas.current) return;
    drawWeather(canvas.current, weather, frame, proj, outline, night);
  }, [hasWeather, weather, frame, proj, outline, night]);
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
  function provinceEvents(row?: ProvinceRow) {
    if (!row) return {};
    const value = row.net === 0 ? '送受平衡' : (row.net > 0 ? '净送出 ' : '净受入 ') + fmt(Math.abs(row.net), 2) + ' GW';
    if (view === 'price') {
      const s = row.markets.map(p => {
        const v = marketValue(p, mode, time);
        return p.name + ' ' + (v == null ? '—' : valueLabel(v, mode) + (mode === 'hour' ? ' 元/MWh' : ' 万元'));
      });
      return events(row.entity, row.name, s.join(' · ') || '无交易区数据');
    }
    if (view === 'renewable') return events(row.entity, row.name,
      '消纳率 ' + fmt(row.util) + '%', '弃风弃光 ' + fmt(row.curtail, 2) + ' GW');
    return events(row.entity, row.name, value, hasWeather ? undefined : '负荷 ' + fmt(row.load) + ' GW · 风光 ' + fmt(row.output) + ' GW');
  }
  const transform = 'translate(' + x + ' ' + y + ') scale(' + k + ')';
  return <div className="ep-map" ref={host}>
    <svg className="ep-geo" width={width} height={height} aria-hidden="true">
      <g transform={transform}>
        <path className="china-map-graticule" d={graticule}/>
        <path className="ep-coast" d={land}/>
        {geometry.mainPaths.map(p => <path key={p.code} d={p.d} data-province={p.code}
          fill={provinceFill(rowByCode.get(p.code), view, time, mode)}/>)}
      </g>
    </svg>
    {hasWeather && <canvas ref={canvas} className="ep-weather" aria-hidden="true"/>}
    <svg className={'ep-geo ep-drawing' + (k > 1 ? ' ep-zoomed' : '')} width={width} height={height}
      aria-label="全国电力分布图" role="group" {...handlers}
      onDoubleClick={e => { const b = e.currentTarget.getBoundingClientRect(); zoom(1.7, e.clientX - b.left, e.clientY - b.top); }}>
      <rect width={width} height={height} fill="transparent" onClick={() => { if (!moved.current) onSelect(null); }}/>
      <g transform={transform} className="ep-provinces">
        {geometry.mainPaths.map(p => <path key={p.code} d={p.d} data-code={p.code}
          className={focusKey === 'p' + p.code ? 'is-highlight' : ''} {...provinceEvents(rowByCode.get(p.code))}/>)}
        {active?.kind === 'province' && <path className="ep-province-active" d={geometry.mainPaths.find(p => p.code === active.code)?.d} pointerEvents="none"/>}
      </g>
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
      <g className="ep-links">
        {routes.map(({ f, route }) => {
          const focus = focusKey === entityKey(f.entity);
          const related = active?.kind === 'node' && (f.sender === active.node.node_id || f.receiver === active.node.node_id)
            || active?.kind === 'province' && (f.origin.province === active.name || f.destination.province === active.name);
          const hot = focus || related;
          const dim = !hot && (active?.kind === 'corridor' || active?.kind === 'node');
          const color = view === 'exchange' && !selectedFlow ? (hot ? 'var(--brand)' : 'var(--ep-route)')
            : f.loading == null ? lineColors.unknown : f.high ? lineColors.high : lineColors.normal;
          const weight = hot ? 3.2 : view === 'exchange' ? Math.min(2.5, 1.35 + Math.abs(f.flow) / 16) : 1.65;
          const faded = !hot && !f.high && view === 'corridor' && filter === 'all' && visibleFlows.length > 12 && k < 1.65;
          return <g key={f.c.corridor_id} data-route={f.c.corridor_id} opacity={dim ? .12 : faded ? .45 : hot ? 1 : view === 'exchange' ? .97 : f.high ? .9 : .72}
            {...events(f.entity, flowName(f), fmt(Math.abs(f.flow), 2) + ' GW · ' + (f.loading == null ? '负载未知' : fmt(f.loading) + '%'), f.c.name)}>
            <path d={route.d} fill="none" stroke="transparent" strokeWidth={12} pointerEvents="stroke"/>
            <g pointerEvents="none" fill={color}>
              <path d={route.d} fill="none" stroke="white" strokeOpacity=".85" strokeWidth={weight + 2.5}/>
              <path d={route.d} fill="none" stroke={color} strokeWidth={weight} strokeDasharray={f.flow ? undefined : '2 5'}/>
              {hot && f.flow !== 0 && <path className="ep-motion" d={route.d} fill="none" stroke="white" strokeWidth={weight * .6} strokeLinecap="round" strokeDasharray="5 54"/>}
              {route.len > 28 && !faded && f.flow !== 0 && <path d="M-5 -4.5L5 0 -5 4.5 -3 0Z" transform={'translate(' + route.x + ',' + route.y + ') rotate(' + route.angle + ') scale(' + (small ? .73 : 1) + ')'} stroke={color} strokeWidth={1}/>}
              {(hot || view === 'exchange') && <>
                <circle cx={route.x1} cy={route.y1} r="3.5" stroke={color} strokeWidth="1.5" fill="white"/>
                <circle cx={route.x2} cy={route.y2} r="3.5" stroke="white" strokeWidth="1.3"/>
              </>}
            </g>
          </g>;
        })}
      </g>
      {nodes.map(({ node, x: px, y: py }) => {
        const e = { kind: 'node' as const, node };
        const highlight = focusKey === entityKey(e);
        return <g key={node.node_id} className="ep-feature" data-node={node.node_id}
          {...events(e, node.name, '负荷 ' + fmt(node.hourly.load_gw[index]) + ' GW', '净送出 ' + signed(node.hourly.net_export_gw[index]) + ' GW')}>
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
        {labels.filter(l => !detailLine || Math.abs(l.x - detailLine.x) > width * .4 ||
          Math.abs(l.y - height / 2) > height * .38).map(l => <g key={l.code} transform={'translate(' + l.x + ',' + l.y + ')'} className={l.big ? 'ep-prominent' : ''}>
          {l.leader && <g stroke="#6783a7" strokeOpacity=".9">
            <line x1={l.leader.x} y1={l.leader.y} x2={l.leader.endX} y2={l.leader.endY} strokeWidth="1"/>
            {view !== 'corridor' && view !== 'assets' && <circle cx={l.leader.x} cy={l.leader.y} r="2.3" fill="#4c6f9a" stroke="white"/>}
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
      <g pointerEvents="none">
        <defs><clipPath id={id + 'clip'}><rect x={inset.x} y={inset.y} width={inset.w} height={inset.h - 14}/></clipPath></defs>
        <rect x={inset.x} y={inset.y} width={inset.w} height={inset.h} rx="4" className="china-map-inset-box"/>
        <g clipPath={'url(#' + id + 'clip)'}>
          {geometry.scsPaths.map(p => <path key={p.code} d={p.d} fill="#c9dff6" stroke="#7596bf" strokeWidth=".5"/>)}
          <path d={geometry.scsDashPath} fill="none" stroke="#587ba6" strokeWidth="1.2"/>
        </g>
        <text x={inset.x + inset.w / 2} y={inset.y + inset.h - 5} fontSize={small ? 9 : 10} fill="var(--text-2)" textAnchor="middle">南海诸岛</text>
      </g>
    </svg>
    {controls}
    <div className="ep-map-tools">
      {view === 'exchange' && <button aria-label="主要直流通道" title="主要直流通道" aria-pressed={showFlows} onClick={() => setShowFlows(!showFlows)}><Icon name="line"/></button>}
      {hasWeather && <button aria-label="昼夜阴影" title="昼夜阴影" aria-pressed={night} onClick={() => setNight(!night)}><Icon name="moon"/></button>}
      <button aria-label="放大地图" title="放大" disabled={k >= 64} onClick={() => zoom(1.6)}><Icon name="plus"/></button>
      <button aria-label="缩小地图" title="缩小" disabled={k === 1} onClick={() => zoom(1 / 1.6)}><Icon name="minus"/></button>
      <button aria-label="回到全国" title="回到全国" onClick={() => { reset(); onSelect(null); }}><Icon name="home"/></button>
    </div>
    <div className={'ep-key' + (routeList ? ' has-flows' : '')}>
      {selectedFlow ? <div className="ep-legend ep-active-flow">
        <b>{flowName(selectedFlow)}</b>
        <span>{fmt(Math.abs(selectedFlow.flow), 2)} GW · {selectedFlow.loading == null ? '负载未知' : '负载率 ' + fmt(selectedFlow.loading) + '%'}</span>
      </div> : <Legend view={view} weather={weather} asset={asset} field={field} mode={mode} count={routeList ? 0 : visibleFlows.length}
        night={night} hasUnknown={view === 'corridor' && visibleFlows.some(f => f.loading == null)}/>}
      {routeList && <div className="ep-route-key">
        <div><Icon name="line" size={19}/>主要直流送电 <small>GW</small></div>
        {visibleFlows.map(f => <button key={f.c.corridor_id}
          onMouseEnter={() => setOver(f.entity)} onMouseLeave={onLeave}
          onFocus={() => setOver(f.entity)} onBlur={onLeave}
          className={focusKey === entityKey(f.entity) ? 'is-active' : ''}
          title={f.c.name} onClick={() => onSelect(f.entity)}>
          <span>{flowName(f)}</span><b>{fmt(Math.abs(f.flow), 1)}</b>
        </button>)}
      </div>}
    </div>
    {tip && <div className="ep-tip" role="tooltip" style={{
      left: tip.x + 15, top: tip.y + 15,
      transform: 'translate(' + (tip.x > width - 242 ? 'calc(-100% - 30px)' : '0') + ',' + (tip.y > height - 140 ? 'calc(-100% - 30px)' : '0') + ')',
    }}><strong>{tip.title}</strong><b>{tip.value}</b>{tip.detail && <span>{tip.detail}</span>}</div>}
  </div>;
}
