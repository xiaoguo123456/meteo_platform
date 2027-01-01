import { useState, type ReactNode } from 'react';
import type { GridDispatchPayload } from './GridDispatchPanel';
import type { ProvinceForecastItem } from './priceForecastData';
import {
  alignHourly, entityName, FLOW_TYPES, fmt, formatCstClock, hasPriceHistory, nodeSummary, priceAt,
  shortTime, signed, storagePlan, type FlowRow, type MapView, type PanoramaAssetsPayload, type PanoramaModelId,
  type ProvinceRow, type SelectedEntity,
} from './energyPanoramaUtils';
import { corridorAt, loadColor } from './gridFlow';
import { timelineRange } from './panoramaInsights';
import { usePanoramaData } from './usePanoramaData';
import { Icon, MiniCurve, Options, StateMessage } from './PanoramaUI';
import { FlowList, Item } from './PanoramaOverview';
import { exchangeDirection, exchangeDirectionLabel, formatNetExchangeGw } from './netExchangeFormat';

type Props = {
  grid: GridDispatchPayload;
  rows: ProvinceRow[];
  flows: FlowRow[];
  assets: PanoramaAssetsPayload | null;
  model: PanoramaModelId;
  view: MapView;
  stress: boolean;
  priceFailure?: ReactNode;
  entity: SelectedEntity;
  index: number;
  onClose: () => void;
  onTime: (i: number) => void;
  onSelect: (e: SelectedEntity) => void;
  onHover: (e: SelectedEntity | null) => void;
  onOpenPrice?: (area: string) => void;
  onOpenVpp?: () => void;
  onOpenStation?: (id: string) => void;
  onOpenOutlook?: () => void;
  replay?: { siteId: string };
};

type SiteData = {
  station: { id: string };
  model_name: string;
  hourly: { time: string; power_kw: number | null; wind_speed: number | null; radiation: number | null; temperature: number | null }[];
};

const labels = {
  node: '调度节点', province: '省区', corridor: '输电通道', station: '风光场站', county: '县域分布式光伏',
  basin: '流域水情', hydro: '水电站', nuclear: '核电基地',
};
const regs: Record<string, string> = { multi_year: '多年调节', annual: '年调节', seasonal: '季调节', daily_ror: '日调节 / 径流式' };

function Facts({ items }: { items: [string, ReactNode][] }) {
  return <dl className="ep-facts">{items.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>;
}

function Market({ markets, stress, selected, time, onOpenPrice, onOpenVpp, onTime, times }: {
  markets: ProvinceForecastItem[]; stress: boolean; selected?: string; time: string; times: string[];
  onOpenPrice?: (area: string) => void; onOpenVpp?: () => void; onTime: (i: number) => void;
}) {
  const [area, setArea] = useState(selected);
  const item = markets.find(m => m.area_code === area) ?? markets[0];
  if (!item) return null;
  const h = priceAt(item, time);
  const plan = storagePlan(item, stress);
  const windows = (ws: { start: string; end: string }[]) => ws.map(w => w.start + '–' + w.end).join('、') || '—';
  return <section>
    <div className="ep-row"><h3>现货电价 · {item.name}</h3><span>{item.target_date}</span></div>
    {markets.length > 1 && <Options label="交易区" choices={Object.fromEntries(markets.map(m => [m.area_code, m.name]))} value={item.area_code} onChange={setArea}/>}
    {!hasPriceHistory(item) ? <p className="ep-warn">缺少历史电价，暂不提供估价与策略</p> : !h ?
      <p>所选时刻没有对应电价</p> :
      <>
        <strong className="ep-large">{fmt(h.p50)} <small>元/MWh · P50</small></strong>
        <MiniCurve values={item.hourly.map(r => r.p50)} index={item.hourly.indexOf(h)} color="var(--brand)" onTime={i => {
          const idx = times.findIndex(t => { const c = formatCstClock(t); return c.dayKey === item.target_date && c.hourOfDay === item.hourly[i].hour; });
          if (idx >= 0) onTime(idx);
        }}/>
        <Facts items={[
          ['P10 至 P90', fmt(h.p10) + ' 至 ' + fmt(h.p90) + ' 元/MWh'],
          ['训练数据', item.calibration_mode === 'online_ridge_supply_stack' ? item.train_paired_days + ' 天配对' : '冷启动 · ' + item.train_price_days + ' 天历史价'],
          ['储能测算', item.storage_plan.power_mw + ' MW / ' + item.storage_plan.capacity_mwh + ' MWh'],
          ['日内策略', plan ? (plan.max_cycles === 2 ? '最多两次等效循环' : '最多一次等效循环') : '观望'],
        ]}/>
        {plan && <Facts items={[
          ['P50 日净收益', fmt(plan.net_revenue_yuan, 0) + ' 元'],
          ['压力情景', <span className={plan.conservative_yuan <= 0 ? 'ep-warn' : ''}>{fmt(plan.conservative_yuan, 0)} 元</span>],
          ['充电时段', windows(plan.charge_windows)], ['放电时段', windows(plan.discharge_windows)],
        ]}/>}
      </>}
    {(onOpenPrice || onOpenVpp) && hasPriceHistory(item) && <div className="ep-row">
      {onOpenPrice && <button className="ep-link" onClick={() => onOpenPrice(item.area_code)}>电价详情<Icon name="upRight" size={15}/></button>}
      {onOpenVpp && <button className="ep-link" onClick={onOpenVpp}>虚拟电厂<Icon name="upRight" size={15}/></button>}
    </div>}
  </section>;
}

export default function EnergyPanoramaDrawer({ grid, rows, flows, assets, model, view, stress, priceFailure, entity, index, onClose, onTime,
  onSelect, onHover, onOpenPrice, onOpenVpp, onOpenStation, onOpenOutlook, replay }: Props) {
  const [metric, setMetric] = useState<'net' | 'load' | 'output' | 'curtail'>(view === 'renewable' ? 'curtail' : 'net');
  const id = entity.kind === 'station' ? entity.station[0] : '';
  const missingSite = replay && (replay.siteId !== id || (model !== 'ensemble' && model !== 'ifs'));
  const site = usePanoramaData<SiteData>(id && !missingSite ? '/api/site-forecast?station_id=' + encodeURIComponent(id) + '&model=' + (model === 'ensemble' ? 'ifs' : model) : null);
  const time = grid.times[index];
  const actions = { onSelect, onHover };
  const trend = (title: string, values: (number | null | undefined)[], unit: string, color?: string) =>
    <section><div className="ep-row"><h3>{title}</h3><span>{fmt(values[index], 2)} {unit}</span></div>
      <MiniCurve values={values} index={index} onTime={onTime} color={color}/>
      <div className="ep-row ep-range"><span>{shortTime(grid.times[0])}</span><span>{shortTime(grid.times[grid.times.length - 1])}</span></div>
    </section>;
  function content() {
    if (entity.kind === 'province' || entity.kind === 'node') {
      const row = entity.kind === 'province' ? rows.find(r => r.code === entity.code) : null;
      const nodes = entity.kind === 'node' ? [entity.node] : row?.nodes || [];
      if (!nodes.length) return <StateMessage>未接入调度数据</StateMessage>;
      const ids = new Set(nodes.map(n => n.node_id));
      const linked = flows.filter(f => ids.has(f.sender) !== ids.has(f.receiver));
      const data = grid.times.map((_, i) => nodeSummary(nodes, i, row ? grid.province_net_gw?.[row.name] : undefined));
      const sent = linked.reduce((v, f) => v + (ids.has(f.sender) ? Math.abs(f.flow) : 0), 0);
      const received = linked.reduce((v, f) => v + (ids.has(f.receiver) ? f.received : 0), 0);
      const now = data[index];
      const [start, end] = timelineRange(grid.times, view === 'price' ? formatCstClock(time).dayKey : undefined);
      const options = { net: '净送受', load: '负荷', output: '风光', curtail: '弃电' };
      const netDir = exchangeDirection(now.net, 2);
      const market = row && <Market stress={stress} markets={row.markets} selected={entity.kind === 'province' ? entity.area : undefined}
        time={time} times={grid.times} onTime={onTime} onOpenPrice={onOpenPrice} onOpenVpp={onOpenVpp}/>;
      return <>
        {view === 'price' && market}
        <section>
          <div className="ep-pair">
            <div>
              <span>{exchangeDirectionLabel(now.net, { digits: 2 })}</span>
              <strong className={netDir === 'import' ? 'ep-blue' : netDir === 'export' ? 'ep-mint' : undefined}>
                {fmt(Math.abs(now.net), 2)} <small>GW</small>
              </strong>
            </div>
            <div><span>风光消纳率</span><strong>{fmt(now.util)} <small>%</small></strong></div>
          </div>
          <Facts items={[
            ['送出 / 受入', fmt(sent, 2) + ' / ' + fmt(received, 2) + ' GW'],
            ['负荷', fmt(now.load, 2) + ' GW'], ['风电 / 光伏', fmt(now.wind, 2) + ' / ' + fmt(now.solar, 2) + ' GW'],
            ['弃风弃光', fmt(now.curtail, 2) + ' GW'],
            ...(row?.worstNode && now.util != null && row.worstNode.util < now.util - 0.5
              ? [['最低子节点消纳', row.worstNode.node.name + ' ' + fmt(row.worstNode.util) + '%'] as [string, ReactNode]]
              : []),
          ]}/>
        </section>
        <section>
          <Options choices={options} value={metric} onChange={setMetric} label="地区趋势"/>
          <div className="ep-row ep-range">
            <span>{end - start + 1} 小时 · {options[metric]}</span>
            <b>{metric === 'net' ? formatNetExchangeGw(now.net, 2) : fmt(now[metric], 2) + ' GW'}</b>
          </div>
          <MiniCurve values={data.slice(start, end + 1).map(r => r[metric])} index={index - start}
            onTime={i => onTime(start + i)} color={metric === 'curtail' ? 'var(--ep-amber)' : undefined}/>
        </section>
        {view !== 'price' && (priceFailure || market)}
        {row && <section><h3>调度节点</h3><div className="ep-list">{nodes.map(node => {
          const avail = node.hourly.re_avail_gw[index];
          const util = avail > 0 ? Math.min(100, node.hourly.re_actual_gw[index] / avail * 100) : null;
          const curt = node.hourly.re_curtail_gw[index];
          return <Item key={node.node_id} entity={{ kind: 'node', node }} {...actions}>
            <span>{node.name}</span>
            <b>{view === 'renewable'
              ? (util == null ? '—' : fmt(util) + '%') + (curt > 0.005 ? ' · 弃 ' + fmt(curt, 2) + ' GW' : '')
              : formatNetExchangeGw(node.hourly.net_export_gw[index], 2)}</b>
          </Item>;
        })}</div></section>}
        <section><div className="ep-row"><h3>{row ? '省间通道' : '关联通道'}</h3>
          <span>{linked.some(f => !f.inactive && f.loading == null) ? '部分限额缺失' : '高载 ' + linked.filter(f => f.high).length + ' 条'}</span>
        </div><FlowList flows={linked} {...actions}/></section>
      </>;
    }
    if (entity.kind === 'corridor') {
      const c = entity.corridor;
      const at = corridorAt(c, index);
      const peak = corridorAt(c, c.peak_index);
      const hours = c.hourly_gw.map((_, i) => corridorAt(c, i));
      const load = hours.map(h => h.loading);
      const endpoints = [at.sender, at.receiver].map(id => rows.find(r => r.nodes.some(n => n.node_id === id)));
      const provinces = endpoints.filter((r, i): r is ProvinceRow => !!r && endpoints.indexOf(r) === i);
      const schedule = at.op?.plan_gw;
      const rated = at.flow < 0 ? c.rev_cap_gw : c.cap_gw;
      const peakRange = at.flow >= 0 && c.normal_cap_gw != null && c.normal_cap_gw < c.eff_cap_gw;
      const trial = c.impact;
      const remaining = hours.map(h => h.inactive ? null : h.remaining);
      const scarce = remaining.reduce<number>((j, v, i) => v != null && (j < 0 || v < remaining[j]!) ? i : j, -1);
      const sources = (c.source_ids ?? []).map(id => grid.corridor_sources?.[id])
        .filter(s => s && /^https?:\/\//.test(s.url));
      return <>
        <section>
          <p>{FLOW_TYPES[c.kind]} · {at.from} {at.flow ? '→' : '—'} {at.to}</p>
          <div className="ep-pair">
            <div><span>潮流功率</span><strong>{fmt(Math.abs(at.flow), 2)} <small>GW</small></strong></div>
            <div><span>限额占用率</span><strong style={{ color: loadColor(at.loading) }}>
              {at.inactive ? at.limitLabel : <>{fmt(at.loading)} <small>%</small></>}
            </strong></div>
          </div>
          <Facts items={[
            [at.inactive ? '方向限额' : at.limitLabel, at.cap != null ? fmt(at.cap, 2) + ' GW' : '缺少方向限额'],
            ['占同向基础容量', rated && !at.inactive ? fmt(Math.abs(at.flow) / rated * 100) + '%' : '—'],
            ['同向余量', at.remaining == null || at.inactive ? '—' : fmt(at.remaining, 2) + ' GW'],
            ['高载时长', hours.some(h => !h.inactive && h.loading == null) ? '—' : hours.filter(h => h.high).length + ' 小时'],
          ]}/>
          {trial && <details open={!!at.impact} className="ep-evidence">
            <summary>限额提高 10% · 本批 {hours.length} 小时模拟</summary>
            <Facts items={[
              ['当前约束', at.impact?.label ?? '未识别'],
              ['全国缺供减少', trial.unserved_saved_mwh == null ? '待复算' : fmt(trial.unserved_saved_mwh, 1) + ' MWh'],
              ['全国弃电减少', trial.curtail_saved_mwh == null ? '待复算' : fmt(trial.curtail_saved_mwh, 1) + ' MWh'],
              ...(trial.hourly_support ? [['同向约束模式权重', fmt(100 * trial.hourly_support[index]) + '%'] as [string, string]] : []),
            ]}/>
            <p>逐条独立复算整个预测时段，负值表示增加。各通道结果不可相加。</p>
          </details>}
          {schedule != null && <Facts items={[
            ['计划方向', !schedule ? '无送电计划' : schedule < 0 ? c.to_name + ' → ' + c.from_name : c.from_name + ' → ' + c.to_name],
            ['计划功率', fmt(Math.abs(schedule), 2) + ' GW'],
            ['计划偏差绝对值', fmt(Math.abs(at.flow - schedule), 2) + ' GW'],
          ]}/>}
          {c.basis && <details className="ep-evidence">
            <summary>容量依据 · {c.basis}</summary>
            <Facts items={[
              ['正向基准', fmt(c.cap_gw, 2) + ' GW'],
              ['模型线损率', fmt(c.loss_pct, 2) + '%'],
              ['限额来源', at.samples ? '近 28 天同小时 · ' + at.samples + ' 个样本' :
                at.op && (at.flow < 0 ? at.op.reverse_gw : at.op.forward_gw) != null ?
                  '分时资料 · ' + shortTime(at.op.published_at) : c.pending ? '限额待核' :
                  at.limitLabel === '计划推算' ? '计划推算' : peakRange ? '含历史正向调节空间' : '基准 × 模型可用率'],
            ]}/>
            <p>{c.basis_note}</p>
            {c.history && (c.history.url ?
              <a href={c.history.url} target="_blank" rel="noopener noreferrer">
                {c.history.end ? '截至 ' + c.history.end : c.history.year + ' 年'} · {c.history.kind} · {c.history.systems}
                <Icon name="upRight" size={13}/>
              </a> : <p>{c.history.kind} · {c.history.systems} · 截至 {c.history.end}</p>)}
            {c.annual && <a href={c.annual.url} target="_blank" rel="noopener noreferrer">
              {c.annual.year} 年可靠性年报 · {fmt(c.annual.twh, 3)} TWh <Icon name="upRight" size={13}/>
            </a>}
            {sources.map(s => s && <a key={s.url} href={s.url} target="_blank" rel="noopener noreferrer">
              {s.title} · {s.date} <Icon name="upRight" size={13}/>
            </a>)}
          </details>}
        </section>
        {peak.loading != null && trend('负载率', load, '%', 'var(--ep-amber)')}
        {peak.loading != null && c.peak_time && <section>
          <button className="ep-link" onClick={() => onTime(c.peak_index)}>负载峰值 · {shortTime(c.peak_time)}<Icon name="arrow" size={16}/></button>
          <Facts items={[[fmt(peak.loading) + '%', fmt(Math.abs(peak.flow), 2) + ' GW']]}/>
        </section>}
        {scarce >= 0 && <section>
          <button className="ep-link" onClick={() => onTime(scarce)}>余量最低 · {shortTime(grid.times[scarce])}<Icon name="arrow" size={16}/></button>
          <MiniCurve values={remaining} index={index} onTime={onTime} color="var(--ep-teal)"/>
        </section>}
        {provinces.map((row, i) => <section key={row.code}>
          <button className="ep-link" onClick={() => onSelect(row.entity)}>
            {provinces.length > 1 && !!at.flow && (i ? '受端 · ' : '送端 · ')}{row.short}<Icon name="next" size={15}/>
          </button>
          <Facts items={[
            ['负荷 / 风光', fmt(row.load, 2) + ' / ' + fmt(row.output, 2) + ' GW'],
            ['弃风弃光', fmt(row.curtail, 2) + ' GW'],
            ...row.markets.flatMap(m => {
              const p = priceAt(m, time);
              return p ? [[m.name + ' P50', fmt(p.p50) + ' 元/MWh'] as [string, ReactNode]] : [];
            }),
          ]}/>
        </section>)}
        {priceFailure}
        <section><h3>关联节点</h3><div className="ep-list">{[at.sender, at.receiver].map((nid, i) => {
          const node = grid.nodes.find(n => n.node_id === nid);
          return node && <Item key={nid} entity={{ kind: 'node', node }} {...actions}>
            <span>{at.flow ? (i ? '受端' : '送端') : '节点'}</span><b>{node.name}</b><Icon name="next" size={15}/>
          </Item>;
        })}</div></section>
      </>;
    }
    if (entity.kind === 'station') {
      const s = entity.station;
      const data = site.data?.station?.id === id ? site.data : null;
      const aligned = alignHourly(data?.hourly || [], grid.times);
      const h = aligned[index];
      const wind = s[2] === 0;
      return <>
        <section><p>{s[6]} · {wind ? '风电' : '光伏'}</p>
          <Facts items={[[ '装机容量', fmt(s[5], 2) + ' MW'], ['坐标', fmt(s[3], 4) + '°E ' + fmt(s[4], 4) + '°N']]}/>
        </section>
        {missingSite ? <p>快照未收录本站该模式的逐时预报</p> : site.error || (site.data && !data) ? <StateMessage retry={site.retry}>场站预报不可用</StateMessage> : !data ? <StateMessage>正在读取场站预报…</StateMessage> :
          <>
            {trend(data.model_name + ' 功率', aligned.map(r => r?.power_kw != null ? r.power_kw / 1000 : null), 'MW')}
            {h ? <section><Facts items={[
              ['气温', fmt(h.temperature) + ' °C'], wind ? ['风速', fmt(h.wind_speed) + ' m/s'] : ['辐射', fmt(h.radiation) + ' W/m²'],
            ]}/></section> : <p className="ep-warn">所选时刻缺测</p>}
          </>}
        {onOpenStation && <section><button className="ep-link" onClick={() => onOpenStation(id)}>查看单站预测<Icon name="upRight"/></button></section>}
      </>;
    }
    if (entity.kind === 'county') {
      const [code, , province, lon, lat, mw, warning] = entity.county;
      const src = assets?.county_sources?.[code];
      return <section><p>{province} · {code}</p>
        <Facts items={[
          ['分布式装机', fmt(mw) + ' MW'], ['承载力预警', ['绿区', '黄区', '红区'][warning as number] ?? '未知'],
          ['统计期', src?.[1] || '—'], ['来源', src?.[0] || '—'], ['县域中心', fmt(lon, 3) + '°E ' + fmt(lat, 3) + '°N'],
        ]}/>
        {onOpenOutlook && <button className="ep-link" onClick={onOpenOutlook}>全国新能源态势<Icon name="upRight"/></button>}
      </section>;
    }
    if (entity.kind === 'basin') {
      const b = entity.basin;
      const times = grid.hydro_nuclear?.flow_times || [];
      const q = (b.hourly_q_m3s ?? []).map((value, i) => ({ value, time: times[i] })).filter(r => r.time);
      const aligned = alignHourly(q, grid.times).map(r => r?.value);
      const stations = assets?.hydro_stations.filter(s => s[2] === b.basin_id);
      return <>
        <section><p>{b.region_label} · {b.status}{b.ice_regime_label ? ` · ${b.ice_regime_label}` : ''} · {grid.hydro_nuclear?.target_date}</p>
          {grid.hydro_nuclear?.runoff_is_baseline && <p className="ep-warn">径流使用气候基线</p>}
          <Facts items={[
            ['来水偏差', signed(b.anomaly_pct) + '%'], ['起始流量', fmt(b.discharge_m3s, 0) + ' m³/s'],
            ['常年流量', fmt(b.clim_m3s, 0) + ' m³/s'], ['重点水电装机', fmt(b.major_installed_gw, 2) + ' GW'],
            ['累计降雨', fmt(b.rain_72h_mm) + ' mm'], ['累计融雪', fmt(b.snowmelt_72h_mm) + ' mm'],
          ]}/>
        </section>
        {aligned.some(Number.isFinite) && trend('流量推演', aligned, 'm³/s', 'var(--brand)')}
        {!!stations?.length && <section><h3>水电站</h3><div className="ep-list">{stations.map(hydro =>
          <Item key={hydro[0]} entity={{ kind: 'hydro', hydro }} {...actions}><span>{hydro[1]}</span><b>{fmt(hydro[7], 2)} GW</b></Item>)}</div></section>}
      </>;
    }
    const station = entity.kind === 'hydro' ? entity.hydro : entity.nuclear;
    const node = grid.nodes.find(n => n.node_id === (entity.kind === 'hydro' ? entity.hydro[3] : station[2]));
    const basin = entity.kind === 'hydro' && grid.hydro_nuclear?.basins.find(b => b.basin_id === entity.hydro[2]);
    const base = grid.hydro_nuclear?.nuclear_bases.find(n => n.base_id === station[0]);
    return <>
      <section>
        {entity.kind === 'hydro' ? <Facts items={[
          ['所在地', entity.hydro[4]], ['装机', fmt(entity.hydro[7], 2) + ' GW'], ['调节能力', regs[entity.hydro[8]] ?? entity.hydro[8]],
          ['设计水头', entity.hydro[9] > 0 ? fmt(entity.hydro[9], 0) + ' m' : '梯级综合'],
        ]}/> : <Facts items={[
          ['所在地', entity.nuclear[3]], ['装机', fmt(entity.nuclear[6], 2) + ' GW'], ['机组', entity.nuclear[7] + ' 台'],
          ['技术路线', entity.nuclear[8]], ['月度可用率假设', fmt(base?.avail_pct) + '%'],
        ]}/>}
      </section>
      <section className="ep-list">
        {node && <Item entity={{ kind: 'node', node }} {...actions}>调度节点<b>{node.name}</b><Icon name="next"/></Item>}
        {basin && <Item entity={{ kind: 'basin', basin }} {...actions}>流域<b>{basin.name}</b><Icon name="next"/></Item>}
      </section>
    </>;
  }
  return <div className="ep-detail">
    <section className="ep-detail-head">
      <div className="ep-row"><span>{labels[entity.kind]} · {shortTime(time)}</span><button aria-label="关闭详情" className="ep-icon" onClick={onClose}><Icon name="close" size={20}/></button></div>
      <h2>{entityName(entity)}</h2>
    </section>
    {content()}
  </div>;
}
