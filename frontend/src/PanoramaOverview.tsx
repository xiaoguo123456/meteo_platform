import { type ReactNode } from 'react';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { Icon, StateMessage } from './PanoramaUI';
import {
  ASSET_COLORS, ASSET_TYPES, entityKey, entityName, FLOW_FILTERS, FLOW_TYPES, fmt, hasPriceHistory, shortTime, signed,
  type AssetFilter, type AssetPoint, type FlowFilter, type FlowRow, type MapView, type PanoramaWeatherPayload,
  type PriceMode, type ProvinceRow, type SelectedEntity, type WeatherLayer, WEATHER_TYPES,
} from './energyPanoramaUtils';
import { loadColor } from './gridFlow';
import { flowName, shortFlowName, marketValue, valueLabel } from './panoramaMapData';
import { weatherAt } from './EnergyPanoramaCanvas';
import { byNet, byPower, filteredFlows, hasImpacts, impactText, relatedFlow, nationalPeak, numberText, peakIndex, priceRanking, provinceLinks, renewableRanking } from './panoramaInsights';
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
    <div className="ep-list-val"><b style={{ color: loadColor(f.loading) }}>{f.inactive ? f.limitLabel : f.loading == null ? '—' : fmt(f.loading) + '%'}</b><span>{fmt(Math.abs(f.flow), 2)} GW</span></div>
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
  grid: GridDispatchPayload; index: number; rows: ProvinceRow[]; flows: FlowRow[];
  view: MapView; presenting: boolean; expired: boolean; high: (number | null)[];
  displayedFlows: FlowRow[]; province?: ProvinceRow; filter: FlowFilter; onRoutes: () => void; onMore: () => void; onDetail: () => void;
  onSelect: Action; onHover: (e: SelectedEntity | null) => void;
  onTime: (i: number) => void; onView: (view: MapView) => void;
};

function Title({ children, unit }: { children: ReactNode; unit?: string }) {
  return <div className="ep-line-title"><span>{children}</span>{unit && <small>{unit}</small>}</div>;
}

function Foot({ label, value, unit }: { label: string; value: number | null; unit: string }) {
  return <section className="ep-brief-foot">
    <Title>{label}</Title><strong>{numberText(value)}<small>{unit}</small></strong>
  </section>;
}

type Bar = { entity: SelectedEntity; name: string; value: number };

export default function PanoramaOverview({ grid, index, rows, flows, view, presenting, expired, high, province, filter, displayedFlows, onRoutes,
  onSelect, onHover, onMore, onDetail, onTime, onView }: Props) {
  const series = grid.national.series, point = series[index];
  const hours = series.length - index;
  const period = hours < 24 ? '剩余时段' : '未来 24 小时';
  const util = point.re_avail_gw > 0 ? point.util_pct : null;

  function headline(label: string, text: string, value: number | null, unit: string, context: ReactNode,
    color = 'var(--ep-sky)', more = '全部省区', display?: string) {
    const title = <><Icon name="focus" size={18}/>{label}</>;
    return <section>
      <div className="ep-eyeline">
        {province ? <button className="ep-drill" title="查看省区详情" onClick={onDetail}>{title}</button> : <span>{title}</span>}
        <button className="ep-all" onClick={onMore}>{more}<Icon name="next" size={15}/></button>
      </div>
      <h2>{text}</h2>
      <div className="ep-leading">
        <strong className="ep-amount" style={{ color }}>{display ?? numberText(value, unit === '条' ? 0 : 1)}<em>{unit}</em></strong>
        {context && <span className="ep-ratio">{context}</span>}
      </div>
    </section>;
  }

  function bars(title: string, items: Bar[], color: string, empty = '暂无数据', price = false) {
    const list = items.slice(0, 4);
    const floor = Math.min(0, ...list.map(b => b.value));
    const span = Math.max(0, ...list.map(b => b.value)) - floor || 1;
    return <section className="ep-breakdown">
      <Title unit={price ? '元/MWh' : 'GW'}>{title}</Title>
      {list.map(({ entity, value, name }) => <button key={entityKey(entity) + name} title={entityName(entity)}
        className={'ep-bar' + (entity.kind === 'corridor' || name.length > 3 ? ' is-long' : '')}
        onPointerEnter={e => { if (e.pointerType !== 'touch') onHover(entity); }}
        onPointerLeave={() => onHover(null)} onFocus={() => onHover(entity)} onBlur={() => onHover(null)}
        onClick={() => { onHover(null); onSelect(entity); }}>
        <span>{name}</span><span className="ep-bar-track"><i style={{ background: value < 0 ? '#e8974e' : color,
          marginLeft: (Math.min(0, value) - floor) / span * 100 + '%', width: Math.abs(value) / span * 100 + '%' }}/></span>
        <b>{numberText(value, price ? 1 : 2)}</b>
      </button>)}
      {!list.length && <p>{empty}</p>}
    </section>;
  }

  function outlook(title: string, at: number, label: string, value: number | null | undefined, unit: string, jump: () => void) {
    if (at < 0 || value == null) return null;
    return <section className="ep-outlook">
      <Title>{title}</Title><span className="ep-time-stamp">{shortTime(grid.times[at])}</span>
      <button className="ep-next-row" onClick={jump}>
        <b>{label}</b><strong>{numberText(value, unit === '条' ? 0 : 1)}<small>{unit}</small></strong><Icon name="next" size={15}/>
      </button>
    </section>;
  }

  function peak(renewable = false) {
    if (expired) return null;
    const { field, index: at, label, value } = nationalPeak(series, index, renewable);
    return outlook(period, at, label, value, 'GW', () => {
      onView(field === 're_curtail_gw' || field === 're_actual_gw' ? 'renewable' : 'exchange');
      onTime(at);
    });
  }

  if (view === 'exchange') {
    const sorted = byNet(rows);
    if (!sorted.length) return <StateMessage>暂无电力流向数据</StateMessage>;
    const related = province ? flows.filter(f => relatedFlow(f, province.entity)) : flows;
    const busy = byPower(related.filter(f => f.high));
    const unknown = related.some(f => !f.inactive && f.loading == null);
    const intra = busy.filter(f => f.origin.province === f.destination.province).length;
    const count = unknown ? '限额不全' : busy.length + ' 条';
    const highOnly = filter === 'high';
    const evaluated = highOnly && hasImpacts(flows);
    const names = new Map(rows.map(row => [row.name, row.short]));
    const lines = (list: FlowRow[], title: string) => evaluated ? <section className="ep-flow-rank ep-impact">
      <div className="ep-eyeline"><span>限额提高 10%</span>
        <button className="ep-all" onClick={onRoutes}>通道清单<Icon name="next" size={15}/></button>
      </div>
      <div className="ep-flow-row"><span>输送方向</span><span>影响</span><span>改善量 GWh</span></div>
      {list.map((f, i) => <button key={f.c.corridor_id} className="ep-flow-row" title={f.c.name}
        onPointerEnter={e => { if (e.pointerType !== 'touch') onHover(f.entity); }}
        onPointerLeave={() => onHover(null)} onFocus={() => onHover(f.entity)} onBlur={() => onHover(null)}
        onClick={() => { onHover(null); onSelect(f.entity); }}>
        <span><i style={{ color: f.impact?.color }}>{i + 1}</i>{shortFlowName(f,
          names.get(f.origin.province) ?? f.from, names.get(f.destination.province) ?? f.to)}</span>
        <span style={{ color: f.impact?.color }}>{f.impact?.label}</span>
        <b>{impactText(f)}</b>
      </button>)}
      {!list.length && <p>当前未识别出输电瓶颈</p>}
    </section> : <section className="ep-flow-rank">
      <div className="ep-eyeline"><span>{title}</span>
        <button className="ep-all" onClick={onRoutes}>通道清单<Icon name="next" size={15}/></button>
      </div>
      <div className="ep-flow-row"><span>方向</span><span>功率 GW</span><span>负载率</span></div>
      {list.map(f => <button key={f.c.corridor_id} className="ep-flow-row" title={f.c.name}
        onPointerEnter={e => { if (e.pointerType !== 'touch') onHover(f.entity); }}
        onPointerLeave={() => onHover(null)} onFocus={() => onHover(f.entity)} onBlur={() => onHover(null)}
        onClick={() => { onHover(null); onSelect(f.entity); }}>
        <span>{f.origin.province === f.destination.province ? names.get(f.origin.province) + '省内' :
          names.get(f.origin.province) + ' → ' + names.get(f.destination.province)}</span>
        <b>{numberText(Math.abs(f.flow), 2)}</b>
        <b style={{ color: loadColor(f.loading) }}>{f.loading == null ? '—' : numberText(f.loading, f.loading === 100 ? 0 : 1) + '%'}</b>
      </button>)}
      {!list.length && <p>{unknown ? '部分通道限额缺失' : highOnly ? '当前无高载通道' : '当前无输送功率'}</p>}
    </section>;
    if (province) {
      const incoming = provinceLinks(province, rows, flows, true);
      const outgoing = provinceLinks(province, rows, flows, false);
      const total = (list: typeof incoming) => list.reduce((sum, item) => sum + item.value, 0);
      const direction = province.net < 0 ? '净受入' : province.net > 0 ? '净送出' : '送受平衡';
      const ranking = (title: string, list: typeof incoming) => <div>
        <b>{title}</b><strong>{numberText(total(list), 2)} GW</strong>
        {list.map(({ row, value }) => <button key={row.code} onClick={() => onSelect(row.entity)}>
          <span>{row.short}</span>{numberText(value, 2)}
        </button>)}
      </div>;
      return <>
        {headline('省区详情', province.short + direction, Math.abs(province.net), 'GW',
          evaluated ? <>瓶颈 <b>{filteredFlows(related, filter).length} 条</b></> : <>高载 <b>{count}</b></>, province.net > 0 ? 'var(--ep-teal)' : 'var(--ep-sky)')}
        <section className="ep-exchanges">{ranking('受入来源', incoming)}{ranking('送出方向', outgoing)}</section>
        {lines(displayedFlows, highOnly ? '高载通道' : '关联通道')}
      </>;
    }
    const at = peakIndex(high, index, index + 24);
    if (evaluated) {
      const first = displayedFlows[0];
      const energy = first?.impact?.energy;
      const verb = first?.impact?.kind === 'supply' ? '减少缺供' : '减少弃电';
      return <>
        {energy != null ? headline('本批 ' + series.length + ' 小时模拟', verb + '最多', energy / 1000, 'GWh',
          flowName(first), first.impact?.color, '全部省区', impactText(first)) :
          headline(FLOW_FILTERS.high, '当前约束通道', high[index], '条',
            first?.impact?.kind === 'marginal' ? '整窗影响待复算' : '高载 ' + count, 'var(--ep-ink)')}
        {lines(displayedFlows, '')}
        {!expired && !high.slice(index, index + 24).includes(null) &&
          outlook(period, at, '全国瓶颈最多', high[at], '条', () => onTime(at))}
      </>;
    }
    if (highOnly) return <>
      {headline('暂无瓶颈评估', '全国高载通道', high[index], '条', unknown ? '部分限额缺失' :
        '省间 ' + (busy.length - intra) + ' 条　省内 ' + intra + ' 条', 'var(--ep-ink)')}
      {lines(displayedFlows, busy.length > 4 ? '高载通道 · 功率前四' : '高载通道')}
      {!expired && !high.slice(index, index + 24).includes(null) &&
        outlook(period, at, '全国高载通道最多', high[at], '条', () => onTime(at))}
    </>;
    const leaders = [sorted[0], sorted[sorted.length - 1]].filter((r, i) => i ? r.net < 0 : r.net > 0);
    return <>
      <section>
        <div className="ep-eyeline">
          <span><Icon name="focus" size={18}/>{FLOW_FILTERS.main}</span>
          <button className="ep-all" onClick={onMore}>全部省区<Icon name="next" size={15}/></button>
        </div>
        <div className="ep-flow-leaders">{leaders.map(row => <button key={row.code} onClick={() => onSelect(row.entity)}>
          <span>{row.short}{row.net > 0 ? '净送出' : '净受入'}最多</span>
          <strong className={row.net > 0 ? 'ep-mint' : 'ep-blue'}>{numberText(Math.abs(row.net))}<em> GW</em></strong>
        </button>)}</div>
        {!leaders.length && <p>省间送受平衡</p>}
      </section>
      {lines(displayedFlows, '重点流向')}
      <section className="ep-stress">
        <Title>高载通道</Title><strong>{count}</strong>
        {!unknown && <div>省间 {busy.length - intra} 条　省内 {intra} 条</div>}
      </section>
    </>;
  }

  if (view === 'renewable') {
    const cut = point.re_curtail_gw > 0;
    const items = renewableRanking(rows, cut).map(row => ({ name: row.short, value: cut ? row.curtail : row.output, entity: row.entity }));
    return <>
      {headline('风光消纳', cut ? '全国弃电功率' : '全国风光出力', cut ? point.re_curtail_gw : point.re_actual_gw, 'GW',
        <>消纳率 <b>{numberText(util)}%</b></>, cut ? 'var(--ep-amber)' : 'var(--ep-teal)')}
      {bars(cut ? '弃电功率最高省区' : '风光出力最高省区', items, cut ? '#e8974e' : '#12b39f')}
      {presenting ? <Foot label={cut ? '全国风光出力' : '全国负荷'} value={cut ? point.re_actual_gw : point.load_gw} unit="GW"/> : peak(true)}
    </>;
  }


  const prices = priceRanking(rows, point.time);
  const lowest = prices[prices.length - 1];
  const items = prices.map(({ entity, market, value }) => ({ name: market.name, value, entity }));
  return <>
    {headline('日前电价', '交易区最大价差', prices.length > 1 ? prices[0].value - lowest.value : null,
      '元/MWh', prices.length + ' 个交易区', 'var(--ep-ink)', '全部报价')}
    {bars('电价 P50 排名', items, '#568ef1', '该时段无可比报价', true)}
    {lowest && outlook('最低电价', index, lowest.market.name, lowest.value, '元/MWh', () => onSelect(lowest.entity))}
  </>;
}

/** 专项图层保留全量排行及分析入口，与全国简报分开。 */
export function LayerOverview({ categories, grid, index, view, filter, asset, mode, field, weather, points, rows,
  flows, onSelect, onHover, onPrice }: Pick<Props, 'grid' | 'index' | 'view' | 'rows' | 'flows' | 'onSelect' | 'onHover'> & {
  categories: ReactNode; filter: FlowFilter; asset: AssetFilter; mode: PriceMode; field: WeatherLayer;
  weather: PanoramaWeatherPayload | null; points: AssetPoint[]; onPrice?: (area: string) => void;
}) {
  const actions = { onSelect, onHover };
  const time = grid.times[index];
  const name = (text: string, mark?: ReactNode) => <div className="ep-row"><h3>{text}</h3><span>{mark}</span></div>;
  if (view === 'exchange' && filter !== 'main' && filter !== 'high') {
    const eligible = filteredFlows(flows, filter);
    return <section>{name(filter === 'all' ? FLOW_FILTERS.all : FLOW_TYPES[filter] + '通道', eligible.length + ' 条')}<div className="ep-kind-switch">{categories}</div><FlowList flows={eligible} {...actions}/></section>;
  }
  if (view === 'price') {
    const markets = rows.flatMap(r => r.markets.map(p => ({
      p, entity: { ...r.entity, area: p.area_code }, v: marketValue(p, mode, time),
    }))).filter(m => m.v != null).sort((a, b) => b.v! - a.v!);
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
            background: r.v! < 0 ? 'var(--ep-amber)' : 'var(--brand)',
          }}/></span> : <span className="ep-muted ep-grow">{r.p.calibration_mode === 'online_ridge_supply_stack' ? r.p.train_paired_days + ' 天配对' : '冷启动'}</span>}
          <strong>{valueLabel(r.v, mode)}</strong>
        </Item>)}</div>
      </section>
    </>;
  }
  if (view === 'assets') {
    const assetTotal = points.reduce((n, p) => n + p.mw, 0);
    return <>
    <section className="ep-over-top">{name(ASSET_TYPES[asset] + '装机', asset === 'county' ? '县域分布式光伏' : '场站台账')}
      <div className="ep-pair">
        <div><span>总容量</span><strong style={{ color: ASSET_COLORS[asset] }}>{fmt(assetTotal / 1000)} <small>GW</small></strong></div>
        <div><span>{asset === 'county' ? '区县' : '项目'}</span><strong>{points.length.toLocaleString('zh-CN')} <small>个</small></strong></div>
      </div>
    </section>
    <section>{name('装机容量排行', '前 ' + Math.min(points.length, 30))}<AssetList points={points.slice(0, 30)} {...actions}/></section>
    </>;
  }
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
