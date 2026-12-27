import { useMemo, useState, type ReactNode } from 'react';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { Icon, StateMessage } from './PanoramaUI';
import {
  ASSET_COLORS, ASSET_TYPES, entityKey, entityName, FLOW_TYPES, fmt, hasPriceHistory, shortTime, signed,
  type AssetFilter, type AssetPoint, type FlowFilter, type FlowRow, type MapView, type PanoramaWeatherPayload,
  type PriceMode, type ProvinceRow, type SelectedEntity, type WeatherLayer, WEATHER_TYPES,
} from './energyPanoramaUtils';
import { flowName, marketValue, valueLabel } from './panoramaMapData';
import { weatherAt } from './EnergyPanoramaCanvas';
import { PROVINCE_LABELS } from './chinaMapGeo';

type Action = (e: SelectedEntity) => void;

export function Item({ entity, onSelect, onHover, children, title }: {
  entity: SelectedEntity; onSelect: Action; onHover: (e: SelectedEntity | null) => void; children: ReactNode; title?: string;
}) {
  return <button className="ep-item" title={title ?? entityName(entity)}
    onPointerEnter={e => { if (e.pointerType !== 'touch') onHover(entity); }} onPointerLeave={() => onHover(null)}
    onFocus={() => onHover(entity)} onBlur={() => onHover(null)}
    onClick={() => { onHover(null); onSelect(entity); }}>{children}</button>;
}

export function FlowList({ flows, onSelect, onHover }: {
  flows: FlowRow[]; onSelect: Action; onHover: (e: SelectedEntity | null) => void;
}) {
  if (!flows.length) return <StateMessage>该时刻无匹配通道</StateMessage>;
  return <div className="ep-list">{flows.map(f => <Item entity={f.entity} key={f.c.corridor_id} onSelect={onSelect} onHover={onHover}>
    <div className="ep-list-name"><b>{flowName(f)}</b><span>{f.c.name}</span></div>
    <div className="ep-list-val"><b className={f.high ? 'ep-warn' : ''}>{f.loading == null ? '—' : fmt(f.loading) + '%'}</b><span>{fmt(Math.abs(f.flow), 2)} GW</span></div>
  </Item>)}</div>;
}

export function AssetList({ points, onSelect, onHover }: {
  points: AssetPoint[]; onSelect: Action; onHover: (e: SelectedEntity | null) => void;
}) {
  return <div className="ep-list">
    {points.map((p, i) => <Item entity={p.entity} key={entityKey(p.entity) + '-' + i} onSelect={onSelect} onHover={onHover}>
      <div className="ep-list-name"><b>{entityName(p.entity)}</b><span>{p.province}</span></div>
      <strong>{fmt(p.mw, 1)} <small>MW</small></strong>
    </Item>)}
  </div>;
}

type Props = {
  grid: GridDispatchPayload;
  index: number;
  view: MapView;
  filter: FlowFilter;
  asset: AssetFilter;
  mode: PriceMode;
  field: WeatherLayer;
  weather: PanoramaWeatherPayload | null;
  points: AssetPoint[];
  rows: ProvinceRow[];
  flows: FlowRow[];
  onSelect: Action;
  onHover: (e: SelectedEntity | null) => void;
  onView: (view: MapView) => void;
  onTime: (i: number) => void;
  onPrice?: (area: string) => void;
  currentIndex: number;
};

export default function PanoramaOverview({ grid, index, view, filter, asset, mode, field, weather, points, rows,
  flows, onSelect, onHover, onView, onTime, onPrice, currentIndex }: Props) {
  const actions = { onSelect, onHover };
  const [expanded, setExpanded] = useState(false);
  const time = grid.times[index];
  const current = grid.national.series[index];
  const high = flows.filter(f => f.high).length;
  const unknown = flows.filter(f => f.loading == null).length;
  const eligible = flows.filter(f => filter === 'all' || (filter === 'high' ? f.high : f.c.kind === filter));
  const outlook = useMemo(() => {
    const start = Math.max(index, currentIndex);
    const list = grid.national.series.slice(start, start + 24);
    const field: 'unserved_gw' | 're_curtail_gw' | 'load_gw' = list.some(r => (r.unserved_gw ?? 0) > 0) ? 'unserved_gw' :
      list.some(r => r.re_curtail_gw > 0) ? 're_curtail_gw' : 'load_gw';
    const peak = list.reduce((a, b) => (a[field] ?? 0) >= (b[field] ?? 0) ? a : b);
    return { peak, field, size: list.length, i: start + list.indexOf(peak) };
  }, [grid, index, currentIndex]);
  const markets = rows.flatMap(r => r.markets.map(p => ({
    p, entity: { ...r.entity, area: p.area_code }, v: marketValue(p, mode, time),
  }))).filter(m => m.v != null).sort((a, b) => b.v! - a.v!);
  const assetTotal = useMemo(() => points.reduce((n, p) => n + p.mw, 0), [points]);
  const name = (text: string, mark?: ReactNode) => <div className="ep-row"><h3>{text}</h3><span>{mark}</span></div>;
  const noTime = currentIndex < 0;
  const isCurtail = outlook.field === 're_curtail_gw';
  const peakName = isCurtail ? '弃电峰值' : outlook.field === 'load_gw' ? '负荷峰值' : '缺供峰值';
  const national = <section className="ep-national">
    {name('全国概况', current.load_gw > 0 && '风光占负荷 ' + fmt(current.re_actual_gw / current.load_gw * 100) + '%')}
    <div className="ep-metrics">
      <button onClick={() => onView('exchange')}><span>全国负荷</span><strong>{fmt(current.load_gw)} <small>GW</small></strong></button>
      <button onClick={() => onView('renewable')}><span>风光出力</span><strong>{fmt(current.re_actual_gw)} <small>GW</small></strong></button>
      <button onClick={() => onView('renewable')}><span>风光消纳率</span><strong className={current.util_pct < 90 ? 'ep-warn' : 'ep-mint'}>{current.re_avail_gw > 0 ? fmt(current.util_pct) : '—'}<small> %</small></strong></button>
      <button onClick={() => onView('renewable')}><span>弃风弃光</span><strong className={current.re_curtail_gw > 0 ? 'ep-warn' : ''}>{fmt(current.re_curtail_gw)} <small>GW</small></strong></button>
    </div>
    <button className="ep-high-link" onClick={() => onView('corridor')}>
      <Icon name="corridor" size={16}/>高载通道 <span>≥ 90%</span>
      <b className={high ? 'ep-warn' : ''}>{unknown ? '—' : high}</b><span>/ {flows.length} 条</span><Icon name="next" size={14}/>
    </button>
    {(current.unserved_gw ?? 0) > 0 && <strong className="ep-warn">预计缺供 {fmt(current.unserved_gw, 2)} GW</strong>}
  </section>;

  const peak = noTime ? null : <button className={'ep-insight' + (outlook.field === 'load_gw' ? ' is-load' : '')}
    onClick={() => { onView(isCurtail ? 'renewable' : 'exchange'); onTime(outlook.i); }}>
    <span><Icon name="peak" size={18}/>未来 {outlook.size} 小时 · {peakName}<Icon name="arrow" size={17}/></span>
    <div><strong>{fmt(outlook.peak[outlook.field], 1)} <small>GW</small></strong><b>{shortTime(outlook.peak.time)}</b></div>
  </button>;

  if (view === 'exchange') {
    const ranked = [...rows].sort((a, b) => b.net - a.net);
    const send = ranked.filter(r => r.net > 0);
    const take = ranked.filter(r => r.net < 0).reverse();
    const max = Math.max(1, send[0]?.net ?? 0, -(take[0]?.net ?? 0));
    const ranking = (data: ProvinceRow[], title: string) => <div className="ep-ranking">
      <h4><i/>{title}</h4>
      {data.map(r => <Item key={r.code} entity={r.entity} {...actions}>
        <span>{r.short}</span><b>{fmt(Math.abs(r.net))}</b>
        <span className="ep-meter"><i style={{ width: Math.abs(r.net) / max * 100 + '%' }}/></span>
      </Item>)}
    </div>;
    return <>{national}{peak}
      <section className={'ep-ranks' + (expanded ? ' is-expanded' : '')}>
        <div className="ep-row"><h3>省间净送受 <small>GW</small></h3>
          <button aria-expanded={expanded} className="ep-expand" onClick={() => setExpanded(!expanded)}>
            {expanded ? '收起' : '全部'}<Icon name="down" size={14}/>
          </button>
        </div>
        <div>{ranking(send, '净送出')}{ranking(take, '净受入')}</div>
      </section>
    </>;
  }
  if (view === 'corridor') return <>
    <section className="ep-over-top">
      {name('通道负载', shortTime(time))}
      <div className="ep-pair">
        <div><span>高载 ≥ 90%</span><strong className="ep-warn">{high} <small>条</small></strong></div>
        <div><span>有潮流</span><strong>{flows.filter(f => Math.abs(f.flow) > 0).length} <small>/ {flows.length} 条</small></strong></div>
      </div>
      {unknown > 0 && <div className="ep-warn">{unknown} 条通道缺少方向限额</div>}
    </section>
    <section>{name(FLOW_TYPES[filter] + '通道', eligible.length + ' 条')}<FlowList flows={eligible} {...actions}/></section>
  </>;
  if (view === 'renewable') {
    const ranked = [...rows].filter(r => r.available > 0).sort((a, b) => b.curtail - a.curtail || b.output - a.output);
    const curtail = ranked.filter(r => r.curtail > 0);
    const leading = curtail.slice(0, 2);
    const sum = leading.reduce((s, r) => s + r.curtail, 0);
    const total = curtail.reduce((s, r) => s + r.curtail, 0);
    const showShare = index === outlook.i && isCurtail && leading.length > 0 && total >= .1;
    return <>{national}{showShare ? <div className="ep-insight ep-leading">
      <span><Icon name="peak" size={18}/>弃电集中在{leading.map(r => r.short).join('、')}</span>
      <div><strong>{fmt(sum)} <small>GW</small></strong><b>占全国 {fmt(sum / total * 100)}%</b></div>
    </div> : peak}<section>
      {name(curtail.length ? '弃电功率 · 消纳率' : '风光出力 · 消纳率', 'GW')}
      <div className="ep-list">{(curtail.length ? curtail : ranked).map(r =>
        <Item key={r.code} entity={r.entity} {...actions}>
          <b>{r.short}</b><span className="ep-grow">{fmt(curtail.length ? r.curtail : r.output, 2)}</span>
          <strong className={r.util != null && r.util < 90 ? 'ep-warn' : 'ep-mint'}>{fmt(r.util)}%</strong>
        </Item>)}</div>
    </section></>;
  }
  if (view === 'price') {
    const unit = mode === 'hour' ? '元/MWh' : '万元';
    const noHistory = rows.flatMap(r => r.markets).filter((p): boolean => !hasPriceHistory(p));
    const plan = markets[0]?.p.storage_plan;
    const cold = markets.filter(r => r.p.calibration_mode !== 'online_ridge_supply_stack').length;
    const floor = Math.min(0, markets[markets.length - 1]?.v ?? 0);
    const range = Math.max(0, markets[0]?.v ?? 0) - floor || 1;
    const allCold = cold > 0 && cold === markets.length;
    return <>
      <section className="ep-over-top">
        {name(mode === 'hour' ? '现货预测 · P50' : mode === 'stress' ? '压力情景 · 正净收益' : '储能日净收益', unit)}
        {markets.length > 0 && <div className="ep-pair">{[markets[0], markets[markets.length - 1]].map((r, i) =>
          <div key={i}><span>{i ? '最低' : '最高'} · {r.p.name}</span><strong>{valueLabel(r.v, mode)}</strong></div>)}</div>}
        {mode !== 'hour' && plan && <p>{plan.power_mw} MW / {plan.capacity_mwh} MWh · 往返效率 {fmt(plan.round_trip_eff * 100, 0)}%</p>}
        {noHistory.length > 0 && <p className="ep-warn">{noHistory.map(p => p.name).join('、')}缺历史电价</p>}
        {onPrice && markets.length > 0 && <button className="ep-link" onClick={() => onPrice(markets[0].p.area_code)}>查看电价详情<Icon name="upRight" size={15}/></button>}
      </section>
      <section>{name('交易区排行', markets.length + ' 个' + (allCold ? ' · 全部冷启动' : ''))}
        {!markets.length && <StateMessage>该时段无可比数据</StateMessage>}
        <div className={'ep-list' + (allCold ? ' ep-markets' : '')}>{markets.map(r => <Item key={r.p.area_code} entity={r.entity} {...actions}>
          <b>{r.p.name}</b>
          {allCold ? <span className="ep-meter" aria-hidden="true"><i style={{
            marginLeft: (Math.min(0, r.v!) - floor) / range * 100 + '%', width: Math.abs(r.v!) / range * 100 + '%',
            background: r.v! < 0 ? 'var(--ep-amber)' : 'var(--ep-blue)',
          }}/></span> : <span className="ep-muted ep-grow">{r.p.calibration_mode === 'online_ridge_supply_stack' ? r.p.train_paired_days + ' 天配对' : '冷启动'}</span>}
          <strong>{valueLabel(r.v, mode)}</strong>
        </Item>)}</div>
      </section>
    </>;
  }
  if (view === 'assets') return <>
    <section className="ep-over-top">{name(ASSET_TYPES[asset] + '装机', asset === 'county' ? '县域分布式光伏' : '场站台账')}
      <div className="ep-pair">
        <div><span>总容量</span><strong style={{ color: ASSET_COLORS[asset] }}>{fmt(assetTotal / 1000)} <small>GW</small></strong></div>
        <div><span>{asset === 'county' ? '区县' : '项目'}</span><strong>{points.length.toLocaleString('zh-CN')} <small>个</small></strong></div>
      </div>
    </section>
    <section>{name('装机容量排行', '前 ' + Math.min(points.length, 30))}<AssetList points={points.slice(0, 30)} {...actions}/></section>
  </>;
  const hydro = grid.hydro_nuclear;
  if (field === 'basin') return <>
    <section className="ep-over-top">
      {name('主要流域', hydro?.target_date)}
      {hydro && <div className="ep-pair">
        <div><span>来水偏差</span><strong>{signed(hydro.national_hydro_anomaly_pct)} <small>%</small></strong></div>
        <div><span>重点水电装机</span><strong>{fmt(hydro.major_hydro_installed_gw)} <small>GW</small></strong></div>
      </div>}
      {hydro?.runoff_is_baseline && <div className="ep-warn">径流使用气候基线</div>}
    </section>
    <section>{name('来水偏差', '相对常年')}
      <div className="ep-list">{hydro?.basins.map(basin => <Item key={basin.basin_id} entity={{ kind: 'basin', basin }} {...actions}>
        <b>{basin.name}</b><span className="ep-grow ep-muted">{basin.status}</span><strong>{signed(basin.anomaly_pct)}%</strong>
      </Item>)}</div>
    </section>
  </>;
  const values = rows.map(r => ({ r, v: weather && weatherAt(weather, ...PROVINCE_LABELS[r.code].coord) }))
    .filter(p => p.v != null).sort((a, b) => b.v! - a.v!);
  return <section>
    {name(WEATHER_TYPES[field] + ' · 省区标注点', weather?.units)}
    {weather && <p>{weather.model?.toUpperCase()} · {weather.level} · {shortTime(weather.valid_time)}</p>}
    <div className="ep-list">{values.map(({ r, v }) => <Item key={r.code} entity={r.entity} {...actions}>
      <b>{r.short}</b><strong>{fmt(v)}</strong>
    </Item>)}</div>
  </section>;
}
