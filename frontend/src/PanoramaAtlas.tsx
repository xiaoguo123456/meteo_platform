import { memo, useId } from 'react';
import { geoGraticule, geoPath } from 'd3-geo';
import { buildChinaMapGeometry, type ChinaShapeCollection } from './chinaMapGeo';
import type { FlowRow, ProvinceRow } from './energyPanoramaUtils';
import type { MappedRoute, overviewLabels } from './panoramaLabels';
import { MAP_FRAME } from './panoramaMapData';

// 地形由 ETOPO1 高程数据沿同一圆锥投影生成。仅载入当前页面的静态晕渲图，不存储业务快照。
const relief = new URL('./panorama-relief.png', import.meta.url).href;

export function buildAtlas(shapes: ChinaShapeCollection) {
  const { width, height, padX, padY } = MAP_FRAME;
  const map = buildChinaMapGeometry(shapes, width, height, { x: 0, y: 0, w: 72, h: 96 }, padX, padY, 1);
  const grat = geoGraticule().extent([[20, -18], [190, 79]]).step([10, 10]);
  const graticule = geoPath(map.mainProj).digits(1)(grat()) || '';
  // 小图独立使用原来的短坐标，十段线保留原精度。
  const scsPaths = map.scsPaths.map(p => ({ ...p, d: p.d.replace(/(\.\d)\d+/g, '$1') }));
  return { ...map, scsPaths, graticule, land: map.mainPaths.map(p => p.d).join('') };
}

type Atlas = ReturnType<typeof buildAtlas>;

/** 全国、投屏、局部放大共用矢量轮廓。阴影不随高倍缩放放大，避免使用超大滤镜缓冲。 */
export const AtlasBase = memo(function AtlasBase({ atlas, id, zoomed }: { atlas: Atlas; id: string; zoomed: boolean }) {
  const land = '#' + id + 'land';
  return <g pointerEvents="none">
    <defs>
      <linearGradient id={id + 'trim'} x1="0" y1="0" x2=".2" y2="1">
        <stop stopColor="#dce9f4"/><stop offset="1" stopColor="#aec6df"/>
      </linearGradient>
      <linearGradient id={id + 'sheen'} x1=".1" y1=".1" x2=".95" y2=".72">
        <stop stopColor="white" stopOpacity=".2"/><stop offset=".58" stopColor="white" stopOpacity="0"/>
        <stop offset="1" stopColor="#286cc0" stopOpacity=".055"/>
      </linearGradient>
      <path id={id + 'land'} d={atlas.land}/>
      <clipPath id={id + 'clip'}><use href={land}/></clipPath>
      <filter id={id + 'shadow'} x="-.3" y="-.3" width="1.6" height="1.7" colorInterpolationFilters="sRGB">
        <feDropShadow dx="1" dy="12" stdDeviation="13" floodColor="#6d8fb5" floodOpacity=".2"/>
        <feDropShadow dx="0" dy="3" stdDeviation="3" floodColor="#7198be" floodOpacity=".2"/>
      </filter>
    </defs>
    <path className="ep-gridlines" fill="none" d={atlas.graticule}/>
    {!zoomed && <g strokeLinejoin="round">
      <use href={land} fill={'url(#' + id + 'trim)'} transform="translate(0 4)" stroke="#a8bfda" strokeWidth=".7" filter={'url(#' + id + 'shadow)'}/>
      <use href={land} fill={'url(#' + id + 'trim)'} transform="translate(0 2)" stroke="#cee0ee" strokeWidth="1.5"/>
      <use href={land} fill="#e1ecf7" stroke="#fdfefe" strokeWidth="3"/>
    </g>}
  </g>;
});

export function Terrain({ id, visible, zoom }: { id: string; visible: boolean; zoom: number }) {
  return <g pointerEvents="none">
    <g clipPath={'url(#' + id + 'clip)'}>
      {visible && <image className="ep-relief" x="160" y="15" width="800" height="590" href={relief}/>}
      <rect x="120" y="0" width="880" height="620" fill={'url(#' + id + 'sheen)'}/>
    </g>
    <use className="ep-borders" href={'#' + id + 'land'} fill="none" stroke="white" strokeLinejoin="round" strokeOpacity=".95" strokeWidth={1.12 / zoom}/>
  </g>;
}

export const Islands = memo(function Islands({ atlas }: { atlas: Atlas }) {
  const id = useId();
  return <div className="ep-isles">
    <svg viewBox="0 0 72 96" aria-label="南海诸岛" role="img">
      <defs><clipPath id={id}><rect width="72" height="81"/></clipPath></defs>
      <g clipPath={'url(#' + id + ')'}>
        {atlas.scsPaths.map(p => <path key={p.code} d={p.d} fill="#cfdef0" stroke="#92abc7" strokeWidth=".6"/>)}
        <path d={atlas.scsDashPath} stroke="#7294b9" strokeWidth="1.3" fill="none"/>
      </g>
      <text x="36" y="90" textAnchor="middle" fontSize="10.5" fill="#4d6a86">南海诸岛</text>
    </svg>
  </div>;
});

type FeatureEvents = Pick<React.SVGProps<SVGGElement>, 'onClick' | 'onPointerMove' | 'onPointerLeave'>;

export function PowerLines({ routes, corridor, active, zoom, events }: {
  routes: MappedRoute[]; corridor: boolean; active?: string; zoom: number; events: (f: FlowRow) => FeatureEvents;
}) {
  const prefix = useId();
  const pins = new Map<string, { x: number; y: number; color: string }>();
  const crowded = routes.length > 8 && zoom < 1.6;
  return <g className="ep-links">
    {routes.map(({ flow: f, line }, j) => {
      const { d, x, y, x1, y1, x2, y2, angle, len } = line;
      const hot = active === f.c.corridor_id;
      const [start, mid, end] = !corridor ? ['#028fa5', '#165cd4', '#0c54eb'] : f.loading == null ?
        ['#8896a4', '#738296', '#708195'] : f.high ? ['#f5ae45', '#df7215', '#c65508'] : ['#20b797', '#008776', '#007868'];
      const width = (hot ? 3.6 : crowded ? 1.45 : 1.85 + Math.min(1.45, Math.abs(f.flow) * .07)) / zoom;
      const id = prefix + 'route' + j;
      if (!crowded || hot) {
        pins.set(f.sender, { x: x1, y: y1, color: start });
        pins.set(f.receiver, { x: x2, y: y2, color: end });
      }
      return <g key={f.c.corridor_id} data-route={f.c.corridor_id} {...events(f)}
        opacity={active && !hot ? .35 : crowded && !hot ? .76 : 1}>
        <defs><linearGradient id={id} x1={x1} y1={y1} x2={x2} y2={y2} gradientUnits="userSpaceOnUse">
          <stop stopColor={start}/><stop offset=".63" stopColor={mid}/><stop offset="1" stopColor={end}/>
        </linearGradient></defs>
        <path d={d} fill="none" stroke="transparent" strokeWidth={16 / zoom} pointerEvents="stroke"/>
        <path className="ep-line-halo" d={d} fill="none" stroke="white" opacity=".94" strokeWidth={width + (crowded ? 1 : 3) / zoom}/>
        <path className="ep-arc" d={d} fill="none" stroke={'url(#' + id + ')'} strokeWidth={width} strokeDasharray={f.flow ? undefined : '2 5'}/>
        {len * zoom >= 40 && f.flow !== 0 && <path d="M-6 -5L6.3 0 -6 5 -3.2 0Z"
          transform={'translate(' + x + ' ' + y + ') rotate(' + angle + ') scale(' + (crowded ? .72 : 1) / zoom + ')'}
          fill={mid} stroke={mid} strokeLinejoin="round" strokeWidth="1.4"/>}
      </g>;
    })}
    <g pointerEvents="none">{Array.from(pins, ([id, { x, y, color }]) => <g key={id}>
      <circle cx={x} cy={y} r={9 / zoom} fill={color} opacity=".17"/>
      <circle cx={x} cy={y} r={5.2 / zoom} fill={color} stroke="white" strokeWidth={2 / zoom}/>
      <circle cx={x} cy={y} r={1.4 / zoom} fill="white"/>
    </g>)}</g>
  </g>;
}

export function AtlasLabels({ labels, small, events }: {
  labels: ReturnType<typeof overviewLabels>; small: boolean; events: (entity: ProvinceRow['entity'] & { area?: string }) => FeatureEvents;
}) {
  return <g textAnchor="middle">
    {labels.pins.map(({ point: [x, y], slot: [a, b, ex, ey], color, entity, name, qualifier, value, unit }) =>
      <g key={entity.code} className="ep-pin" data-label={entity.code} {...events(entity)}>
        <path className="ep-lead" d={'M' + x + ' ' + y + 'L' + ex + ' ' + ey}/>
        <circle cx={x} cy={y} fill={color} r="3.4" stroke="white" strokeWidth="1.6"/>
        <g transform={'translate(' + a + ' ' + b + ')'}>
          <text y="-5" className="ep-pin-label">{name}{qualifier && <tspan dx="5">{qualifier}</tspan>}</text>
          <text y={small ? 39 : 23} className="ep-pin-value" fill={color}>{value}
            {unit && <tspan dx="4" fontSize="12" letterSpacing="0">{unit}</tspan>}</text>
        </g>
      </g>)}
    {labels.places.map(p => <text key={p.code} x={p.x} y={p.y + 5} className="ep-place">{p.name}</text>)}
  </g>;
}
