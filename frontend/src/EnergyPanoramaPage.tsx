import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import CustomSelect from './CustomSelect';
import type { GridDispatchPayload } from './GridDispatchPanel';
import type { ForecastFocus } from './priceForecastData';
import { getCachedProvinceShapes, loadProvinceShapes } from './chinaMapGeo';
import EnergyPanoramaDrawer from './EnergyPanoramaDrawer';
import EnergyPanoramaMap, { defaultLayers, type MapLayers } from './EnergyPanoramaMap';
import PanoramaOverview, { AssetList, LayerOverview } from './PanoramaOverview';
import PanoramaQuality from './PanoramaQuality';
import { Icon, NationalMetrics, Options, StateMessage, Timeline, type Trend } from './PanoramaUI';
import { corridorAt } from './gridFlow';
import { briefIndex, briefSteps, briefTitle } from './panoramaBrief';
import { usePanoramaData, usePanoramaPrice, validateGrid } from './usePanoramaData';
import {
  ASSET_TYPES, FLOW_FILTERS, FLOW_TYPES, MAP_VIEWS, WEATHER_TYPES, assetPoints, entityKey, formatCstClock, validateAssets,
  provinceRows, rankedFlows, shortTime, type AssetFilter, type AssetPoint, type FlowFilter,
  type MapView, type PanoramaAssetsPayload, type PanoramaModelId, type PanoramaWeatherPayload,
  type PriceMode, type ProvinceRow, type SearchCandidate, type SelectedEntity, type WeatherLayer,
} from './energyPanoramaUtils';
import { Layers, PanoramaDirectory, Popup } from './PanoramaControls';
import { filteredFlows, hasImpacts, mapRoutes, relatedFlow, numberText, priceSpread, timelineRange } from './panoramaInsights';
import './energy-panorama.css';

const models = { ensemble: '多模型融合', ifs: 'IFS', gfs: 'GFS', aifs: 'AIFS', grapes: 'GRAPES' };
const HOUR = 3600000;
type Actions = {
  onOpenStation?: (id: string) => void;
  onOpenPrice?: (focus: ForecastFocus) => void;
  onOpenVpp?: () => void;
  onOpenOutlook?: () => void;
  replay?: { asOf: string; siteId: string; note: string };
};

const themes = briefSteps;
type Panel = 'search' | 'settings' | 'quality' | 'directory' | 'routes';

export default function EnergyPanoramaPage(actions: Actions) {
  const [model, setModel] = useState<PanoramaModelId>('ensemble');
  const [view, setView] = useState<MapView>('exchange');
  const [asset, setAsset] = useState<AssetFilter>('wind');
  const [filter, setFilter] = useState<FlowFilter>('main');
  const [mode, setMode] = useState<PriceMode>('hour');
  const [field, setField] = useState<WeatherLayer>('wind');
  const [trend, setTrend] = useState<Trend>('windSolar');
  const [moment, setMoment] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [selection, setSelected] = useState<SelectedEntity | null>(null);
  const [group, setGroup] = useState<AssetPoint[] | null>(null);
  const [hover, setHover] = useState<SelectedEntity | null>(null);
  const [focus, setFocus] = useState(false);
  const [layers, setLayers] = useState(defaultLayers);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [revision, setRevision] = useState(0);
  const priceReturn = useRef<string | null>(null);
  const restore = useRef<null | (() => void)>(null);
  const anchor = useRef('');
  const presentButton = useRef<HTMLButtonElement>(null);
  const exitButton = useRef<HTMLButtonElement>(null);
  const previousStep = useRef<HTMLButtonElement>(null);
  const nextStep = useRef<HTMLButtonElement>(null);
  const [needAssets, setNeedAssets] = useState(false);
  const { replay } = actions;
  const [now, setNow] = useState(() => replay ? Date.parse(replay.asOf) : Date.now());
  const [shapes, setShapes] = useState(getCachedProvinceShapes);
  const [shapeError, setShapeError] = useState(false);
  const rail = useRef<HTMLElement>(null);
  const stage = useRef<HTMLElement>(null);
  const request = usePanoramaData<GridDispatchPayload>('/api/grid/dispatch?hours=72&model=' + model, revision);
  const validation = useMemo(() => request.data ? validateGrid(request.data) : '', [request.data]);
  const grid = validation ? null : request.data;
  // 演示中可能自动换批，退出时按标识恢复详情，避免沿用旧时序。
  const selected = useMemo(() => {
    if (!grid || !selection) return selection;
    if (selection.kind === 'node') {
      const node = grid.nodes.find(n => n.node_id === selection.node.node_id);
      return node ? { ...selection, node } : null;
    }
    if (selection.kind === 'corridor') {
      const corridor = grid.corridors.find(c => c.corridor_id === selection.corridor.corridor_id);
      return corridor ? { ...selection, corridor } : null;
    }
    if (selection.kind === 'basin') {
      const basin = grid.hydro_nuclear?.basins.find(b => b.basin_id === selection.basin.basin_id);
      return basin ? { ...selection, basin } : null;
    }
    return selection;
  }, [grid, selection]);
  const assets = usePanoramaData<PanoramaAssetsPayload>(needAssets ? '/api/grid/panorama-assets' : null, revision, 0, validateAssets);
  const mismatchedAssets = grid?.catalog_version && assets.data?.catalog_version && grid.catalog_version !== assets.data.catalog_version;
  const points = useMemo(() => assets.data ? assetPoints(assets.data) : [], [assets.data]);
  const filteredPoints = useMemo(() => points.filter(p => p.type === asset), [points, asset]);
  const times = grid?.times ?? [];
  const currentIndex = Math.max(0, Math.min(times.length - 1, Math.floor((now - Date.parse(times[0])) / HOUR) || 0));
  const index = moment && times.includes(moment) ? times.indexOf(moment) : currentIndex;
  const time = times[index];
  const clock = formatCstClock(time);
  const today = formatCstClock(new Date(now).toISOString()).dayKey;
  // 日前电价只看完整的未来交易日。日期改变时重新请求，不拿一天的数据重复填充。
  const days = useMemo(() => {
    const counts = new Map<string, number>();
    for (const iso of grid?.times || []) {
      const key = formatCstClock(iso).dayKey;
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    return [...counts].filter(([key, count]) => count === 24 && key > today).map(([key]) => key);
  }, [grid, today]);
  const canPrice = days.includes(clock.dayKey);
  const needPrice = view === 'price' || selected?.kind === 'corridor' || (selected?.kind === 'province' && (view !== 'exchange' || expanded));
  const price = usePanoramaPrice(grid, request.replace, model, needPrice && canPrice ? clock.dayKey : null, revision, !!replay);
  const rows = useMemo(() => grid ? provinceRows(grid, index, price.data?.provinces ?? []) : [],
    [grid, index, price.data]);
  const flows = useMemo(() => grid ? rankedFlows(grid, index) : [], [grid, index]);
  const impactMode = view === 'exchange' && filter === 'high' && hasImpacts(flows);
  const high = useMemo(() => grid?.times.map((_, i) => {
    const at = grid.corridors.map(c => corridorAt(c, i));
    return at.some(f => !f.inactive && f.loading == null) ? null : at.filter(f => impactMode ? f.impact : f.high).length;
  }) || [], [grid, impactMode]);
  const needWeather = view === 'weather' && field !== 'basin' && !!time;
  const weather = usePanoramaData<PanoramaWeatherPayload>(needWeather ?
    '/api/grid/panorama-weather?' + new URLSearchParams({ model, field, valid_time: time }) : null, revision, 120);
  const frame = weather.data;
  const validWeather = frame?.available && frame.field === field && frame.valid_time &&
    Math.abs(Date.parse(frame.valid_time) - Date.parse(time)) <= HOUR * 1.5 ? frame : null;

  useEffect(() => {
    const timer = replay ? undefined : window.setInterval(() => setNow(Date.now()), 30000);
    const visibility = () => { if (document.hidden) setPlaying(false); else if (!replay) setNow(Date.now()); };
    document.addEventListener('visibilitychange', visibility);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', visibility); };
  }, [replay]);
  useEffect(() => {
    let live = true;
    setShapeError(false);
    loadProvinceShapes().then(s => { if (live) setShapes(s); }).catch(() => { if (live) setShapeError(true); });
    return () => { live = false; };
  }, [revision]);
  const [start, end] = timelineRange(times, view === 'price' && canPrice ? clock.dayKey : undefined);
  const spreads = useMemo(() => {
    if (view !== 'price') return undefined;
    if (!grid || !price.data) return [];
    const markets = provinceRows(grid, start, price.data.provinces);
    return grid.times.slice(start, end + 1).map(t => priceSpread(markets, t));
  }, [view, start, end, grid, price.data]);
  useEffect(() => {
    if (!playing || !grid) return;
    if (index >= end || (view === 'price' && (!canPrice || price.error))) { setPlaying(false); return; }
    if ((needWeather && !frame && !weather.error) || (view === 'price' && !price.data)) return;
    const timer = window.setTimeout(() => setMoment(grid.times[index + 1]), 1150 / speed);
    return () => clearTimeout(timer);
  }, [playing, index, grid, speed, view, needWeather, frame, weather.error, end, canPrice, price.data, price.error]);

  const detail = selected != null || !!group;
  const parentProvince = useRef<ProvinceRow['entity'] | null>(null);
  const clear = useCallback(() => {
    parentProvince.current = null;
    setSelected(null); setHover(null); setGroup(null); setExpanded(false);
  }, []);
  const closeDetail = useCallback(() => {
    const parent = parentProvince.current;
    clear();
    if (parent) setSelected(parent);
  }, [clear]);
  const step = briefSteps.indexOf(view);
  const presenting = focus && !!grid && step >= 0;
  const province = selected?.kind === 'province' ? rows.find(r => r.code === selected.code) : undefined;
  const displayedFlows = useMemo(() => mapRoutes(view, flows, filter, selected, province),
    [view, flows, filter, selected, province]);
  const compactDetail = !!province && view === 'exchange' && !expanded;
  const extra = view === 'assets' || view === 'weather' || (view === 'price' && mode !== 'hour') ||
    (view === 'exchange' && filter !== 'main' && filter !== 'high');
  const useSummary = compactDetail || (!extra && !detail);
  function goTime(i: number) {
    if (!times[i]) return;
    setPlaying(false);
    setMoment(times[i]);
  }
  function togglePlay() {
    if (index >= end) setMoment(times[start]);
    setPlaying(v => !v);
  }
  function jumpDay(day = days[0], hour = clock.hourOfDay) {
    const i = times.findIndex(t => {
      const c = formatCstClock(t);
      return c.dayKey === day && c.hourOfDay === hour;
    });
    if (i >= 0) goTime(i);
  }
  function goView(next: MapView) {
    clear(); setPlaying(false); setView(next);
    setTrend(next === 'renewable' ? 'curtail' : next === 'price' ? 'spread' : 'windSolar');
    if (next === 'price' && view !== 'price') {
      priceReturn.current = canPrice ? null : time;
      if (!canPrice) jumpDay(days[0], 13);
    } else if (view === 'price' && next !== 'price') {
      if (priceReturn.current) setMoment(priceReturn.current);
      priceReturn.current = null;
    }
    if (next === 'assets' || next === 'weather') setNeedAssets(true);
    if (next === 'exchange') setFilter('main');
  }
  function choose(e: SelectedEntity | null) {
    clear(); setPlaying(false);
    if (!e || (e.kind === 'province' && selected?.kind === 'province' && e.code === selected.code && e.area === selected.area)) return;
    if (view === 'exchange' && province && e.kind === 'corridor' &&
      province.nodes.some(n => n.node_id === e.corridor.from_node || n.node_id === e.corridor.to_node)) {
      parentProvince.current = province.entity;
    }
    setSelected(e);
    if (view === 'price' && e.kind !== 'province') priceReturn.current = null;
    if (e.kind === 'corridor' || e.kind === 'node') {
      setView('exchange');
      setTrend('high');
      setLayers(v => ({ ...v, routes: true, nodes: v.nodes || e.kind === 'node' }));
      if (view !== 'exchange') setFilter('main');
    }
    if (e.kind === 'basin') { setView('weather'); setField('basin'); setNeedAssets(true); }
    if (e.kind === 'hydro' || e.kind === 'nuclear') { setView('assets'); setAsset(e.kind); setNeedAssets(true); }
  }
  function changeFlow(value: FlowFilter) {
    if (!province) clear();
    else { setExpanded(false); setHover(null); }
    setFilter(value); setPlaying(false);
    setLayers(prev => ({ ...prev, routes: true }));
    setTrend(value === 'high' ? 'high' : 'windSolar');
  }
  function updateLayers(next: MapLayers) {
    if ((!next.routes && selected?.kind === 'corridor') || (!next.nodes && selected?.kind === 'node')) clear();
    setLayers(next);
  }
  function pick(r: SearchCandidate) {
    setPanel(null);
    if (r.asset) { goView('assets'); setAsset(r.asset); }
    if (panel === 'search' && r.entity.kind === 'province') goView('exchange');
    if (r.entity.kind === 'province') {
      clear(); setSelected(r.entity);
    } else choose(r.entity);
  }
  function openPanel(next: Panel) {
    setPlaying(false);
    if (next === 'search') setNeedAssets(true);
    setPanel(next);
  }
  const openPrice = actions.onOpenPrice && ((area: string) => {
    actions.onOpenPrice?.({ area, date: clock.dayKey, model, stress: view === 'price' && mode === 'stress' });
  });
  function reload() {
    // 刷新后通道、场站及其时序可能已换批次，不能恢复刷新前的详情。
    if (focus) exitReport();
    clear(); setPanel(null); setPlaying(false); setRevision(v => Math.max(v + 1, Date.now()));
  }
  function enterReport() {
    if (!grid) return;
    const savedTime = priceReturn.current, scroll = window.scrollY;
    const savedParent = parentProvince.current;
    restore.current = () => {
      setView(view); setMoment(moment); setTrend(trend); setFilter(filter); setMode(mode);
      setLayers(layers); setSelected(selected); setGroup(group); setExpanded(expanded);
      parentProvince.current = savedParent;
      priceReturn.current = savedTime;
      requestAnimationFrame(() => { presentButton.current?.focus({ preventScroll: true }); window.scrollTo(0, scroll); });
    };
    anchor.current = time;
    clear(); setMode('hour'); setPlaying(false);
    if (view !== 'exchange') setFilter('main');
    setLayers(defaultLayers); setFocus(true); setMoment(time);
    if (step < 0) setView('exchange');
    requestAnimationFrame(() => { window.scrollTo(0, 0); exitButton.current?.focus({ preventScroll: true }); });
  }
  const exitReport = useCallback(() => {
    setFocus(false); setPlaying(false); setHover(null); setPanel(null);
    restore.current?.();
    restore.current = null;
  }, []);
  function turnPage(delta: number) {
    if (!grid) return;
    const next = briefSteps[(step + delta + briefSteps.length) % briefSteps.length];
    const initial = times.indexOf(anchor.current);
    const base = initial >= 0 ? initial : currentIndex;
    const at = briefIndex(next, grid.national.series, base, days[0]);
    clear(); setPlaying(false); setView(next); setMode('hour');
    goTime(at);
    window.scrollTo(0, 0);
  }
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (panel || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (e.key === 'Escape') {
        if (detail) closeDetail();
        else if (focus) exitReport();
        else setPlaying(false);
      }
      if (e.target instanceof HTMLElement && e.target.closest('input,select,textarea,[contenteditable],[role="slider"]')) return;
      if (presenting) {
        const target = e.key === 'ArrowLeft' || e.key === 'PageUp' ? previousStep.current
          : e.key === 'ArrowRight' || e.key === 'PageDown' ? nextStep.current : null;
        if (target) { e.preventDefault(); if (!e.repeat) target.click(); }
        return;
      }
      if (grid && e.key === ' ' && !(e.target instanceof HTMLElement && e.target.closest('button'))) {
        e.preventDefault();
        if (index >= end) setMoment(times[start]);
        setPlaying(v => !v);
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [panel, focus, detail, closeDetail, grid, index, presenting, exitReport, start, end, times]);
  useEffect(() => { if (rail.current) rail.current.scrollTop = 0; }, [view, selected, group, asset, filter, field, mode, expanded, presenting]);
  useEffect(() => {
    if (!stage.current || !window.matchMedia('(max-width: 1049px)').matches) return;
    if (stage.current.getBoundingClientRect().top < 0) window.scrollTo(0, 0);
  }, [view, detail, selected?.kind]);
  const meta = grid?.ensemble_meta;
  const actualCount = meta?.hourly_model_count?.[index] ?? meta?.model_count;
  const expired = !!time && now >= Date.parse(times[times.length - 1]) + HOUR;
  const old = grid && (now - Date.parse(grid.generated_at) > HOUR * 2 ||
    Object.values(meta?.source_times || {}).some(t => now - Date.parse(t) > HOUR * 2));
  const status = expired ? '预报已过期' : old ? '调度来源已超过 2 小时未更新' :
    mismatchedAssets ? '电源台账与调度批次不一致' :
    grid && grid.model !== model ? '已回退至 ' + grid.model.toUpperCase() :
    (grid?.national.series[index]?.unserved_gw ?? 0) > 0 ? '预计缺供 ' + numberText(grid?.national.series[index].unserved_gw, 2) + ' GW' :
    actualCount != null && actualCount < 4 ? '该时刻仅 ' + actualCount + ' 个模型可用' : '';
  const mapControls = view === 'assets' ? <Options label="电源种类" choices={ASSET_TYPES} value={asset} onChange={a => { clear(); setAsset(a); }}/> :
    view === 'weather' ? <Options label="气象水情" choices={WEATHER_TYPES} value={field} onChange={f => { clear(); setField(f); }}/> :
    view === 'price' ? <Options label="电价指标" choices={{ hour: '时点电价', storage: '储能日收益', stress: '压力筛选' }} value={mode} onChange={v => { clear(); setMode(v); }}/> : null;

  const priceLoading = price.syncing ? '正在同步电价与调度…' : '正在加载日前电价…';
  const priceFailure = price.error && <StateMessage retry={price.retry}>{price.error}</StateMessage>;
  function layerMessage() {
    if (shapeError) return <StateMessage retry={reload}>省界加载失败</StateMessage>;
    if (!shapes) return <StateMessage>正在加载地图…</StateMessage>;
    if (view === 'price') {
      if (!canPrice) return <StateMessage>{days.length ? <>该时刻无日前电价<button className="ep-btn" onClick={() => jumpDay()}>跳至 {days[0].slice(5).replace('-', '/')}</button></> : '预报窗内没有完整的未来交易日'}</StateMessage>;
      if (!price.data) return priceFailure || <StateMessage>{priceLoading}</StateMessage>;
    }
    if (view === 'assets' && !assets.data) return assets.error ? <StateMessage retry={assets.retry}>场站台账加载失败</StateMessage> : <StateMessage>正在加载场站…</StateMessage>;
    if (needWeather && !validWeather) return weather.error || frame ? <StateMessage retry={weather.retry}>{frame?.reason || '该时刻无匹配的气象数据'}</StateMessage> : <StateMessage>正在加载气象场…</StateMessage>;
    if (view === 'weather' && field === 'basin' && !grid?.hydro_nuclear?.basins.length) return <StateMessage>暂无流域数据</StateMessage>;
    if (validWeather?.fallback_reason) return <div className="ep-weather-status">{validWeather.fallback_reason}</div>;
    return null;
  }
  const key = entityKey(selected) + (selected?.kind === 'province' ? selected.area || '' : '');
  const caption = view === 'exchange' && selected?.kind === 'corridor' ? selected.corridor.name
    : view === 'exchange' && province ? province.short + (province.net < 0 ? '净受入 ' : province.net > 0 ? '净送出 ' : '送受平衡') +
      (province.net ? numberText(Math.abs(province.net), 2) + ' GW' : '')
    : view === 'price' && !price.data
    ? '日前电价预测'
    : grid && presenting ? briefTitle(view, grid.national.series[index], rows, flows, mode, filter) : '';
  const closePanel = () => setPanel(null);
  const [month, day] = clock.dateLabel.split('/');
  return <main className={'ep-shell' + (presenting ? ' is-focus' : '')}>
    {presenting ? <header className="ep-talk">
      <div aria-live="polite" aria-atomic="true">
        <div className="ep-talk-identity"><span>电力全景图</span><i/>{MAP_VIEWS[view]}<small>{shortTime(time)} {replay ? '快照推演' : '推演'}</small></div>
        <h1>{caption}</h1>
      </div>
      <div className="ep-talk-buttons">
        <button ref={previousStep} aria-keyshortcuts="ArrowLeft PageUp" aria-label="上一页" title="上一页 · ←" onClick={() => turnPage(-1)}><Icon name="prev"/></button>
        <b>{step + 1} / {briefSteps.length}</b>
        <button ref={nextStep} aria-keyshortcuts="ArrowRight PageDown" aria-label="下一页" title="下一页 · →" onClick={() => turnPage(1)}><Icon name="next"/></button>
        <button ref={exitButton} className="ep-exit" aria-label="退出演示" title="退出演示 · Esc" onClick={exitReport}><Icon name="exit"/>退出演示</button>
      </div>
    </header> : <>
      <header className="ep-toolbar">
        <div className="ep-heading">
          <h1>电力全景图</h1><span>{replay ? '快照推演' : '调度推演'}</span>
          <div className="ep-when" title={'北京时间 ' + shortTime(time)}>
            {day ? Number(month) + '月' + Number(day) + '日' : '—'} <b>{clock.timeLabel}</b>
          </div>
        </div>
        <div className="ep-tools">
          <button aria-label="查找位置" title="搜索省区、通道、场站" disabled={!grid} onClick={() => openPanel('search')}><Icon name="search"/></button>
          <button aria-label="设置" title="设置与数据来源" onClick={() => openPanel('settings')}><Icon name="tune"/></button>
          <button className="ep-show" ref={presentButton} aria-label="演示模式" title="演示模式" disabled={!grid} onClick={enterReport}>
            <Icon name="show" size={19}/><span>演示</span>
          </button>
        </div>
      </header>
      {grid && <NationalMetrics impactMode={impactMode} point={grid.national.series[index]} count={high[index]} total={flows.filter(f => !f.inactive).length} onTrend={setTrend}/>}
    </>}
    {status && <div className="ep-status" role="status"><Icon name="alert" size={15}/>{status}{!replay && <button onClick={reload}>刷新</button>}</div>}
    {!grid ? <div className="ep-loading">
      {request.error || validation ? <StateMessage retry={reload}>{validation || '调度推演加载失败'}{request.error && <span>{request.error}</span>}</StateMessage>
        : <StateMessage><span className="ep-spinner"/>正在加载{models[model]}推演…</StateMessage>}
    </div> : <>
      <div className="ep-board">
        <section className="ep-stage" ref={stage} aria-label="电力地图">
          {!presenting && <nav className="ep-tabs" aria-label="地图主题">
            {themes.map(v => <button key={v} aria-pressed={view === v} onClick={() => goView(v)}>{MAP_VIEWS[v]}</button>)}
          </nav>}
          {view === 'exchange' && <div className="ep-flow-switch">
            <Options label="通道筛选" choices={FLOW_FILTERS} value={filter === 'main' || filter === 'high' ? filter : 'all'}
              onChange={changeFlow}/>
          </div>}
          {shapes && <EnergyPanoramaMap key={view + (presenting ? '-report' : '')} shapes={shapes} grid={grid} index={index} view={view} rows={rows} flows={flows}
            asset={asset} points={filteredPoints} displayedFlows={displayedFlows} field={field} filter={filter} mode={mode} weather={validWeather}
            selected={selected} hover={hover} onSelect={choose} onGroup={g => { clear(); setGroup(g); setPlaying(false); }}
            layers={layers} presenting={presenting} controls={overview => <Layers view={view} layers={layers} onChange={updateLayers}
              overview={overview} option={view === 'weather' ? field : view === 'assets' ? asset : view === 'price' ? mode : filter}
              onView={goView} time={time} days={days} onDay={jumpDay} stop={() => setPlaying(false)}>{mapControls}</Layers>}/>}
          {layerMessage()}
        </section>
        <aside className={useSummary ? 'ep-summary-rail' : 'ep-rail'} ref={rail} aria-label={detail ? '所选详情' : '调度概况'}>
          {selected && !compactDetail ? <EnergyPanoramaDrawer {...actions} onOpenPrice={openPrice} key={key} grid={grid} rows={rows} assets={assets.data} flows={flows} index={index}
            priceFailure={view !== 'price' && priceFailure} model={model} view={view} stress={view === 'price' && mode === 'stress'} entity={selected}
            onClose={closeDetail} onSelect={choose} onHover={setHover} onTime={goTime}/> :
            group ? <section>
              <div className="ep-row"><h3>{ASSET_TYPES[asset]} · {group.length} 项</h3><button className="ep-icon" onClick={clear} aria-label="关闭详情"><Icon name="close"/></button></div>
              <AssetList points={group} onSelect={choose} onHover={setHover}/>
            </section> :
            view === 'assets' && !assets.data ? <StateMessage>{assets.error ? '暂无场站数据' : '正在加载场站…'}</StateMessage> :
            view === 'price' && !price.data ? <StateMessage>
              {canPrice && !price.error ? <span className="ep-spinner" aria-hidden="true"/> : '该时段暂无可比报价'}
            </StateMessage> :
            extra ? <LayerOverview grid={grid} index={index} view={view} filter={filter} asset={asset} mode={mode}
              categories={filter !== 'main' && filter !== 'high' && <Options<keyof typeof FLOW_TYPES>
                label="通道类别" choices={FLOW_TYPES} value={filter} onChange={changeFlow}/>}
              field={field} weather={validWeather} points={filteredPoints} rows={rows} flows={flows}
              onPrice={openPrice} onSelect={choose} onHover={setHover}/> :
            <PanoramaOverview grid={grid} index={index} rows={rows} flows={flows} view={view} presenting={presenting}
              displayedFlows={displayedFlows} filter={filter} onRoutes={() => openPanel('routes')} high={high} province={province} expired={expired} onView={goView} onTime={goTime} onSelect={choose} onHover={setHover}
              onDetail={() => setExpanded(true)} onMore={() => openPanel('directory')}/>}
        </aside>
      </div>
      {!presenting && <Timeline impactMode={impactMode} series={grid.national.series} high={high} spreads={spreads} range={[start, end]}
        index={index} playing={playing} trend={trend} onTime={goTime} onPlay={togglePlay} onTrend={setTrend}/>}
    </>}
    {panel === 'settings' && <Popup title="显示与数据" onClose={closePanel}>
      <div className="ep-settings">
        <div className="ep-setting-row">
          <span>气象模型</span>
          <CustomSelect
            size="sm"
            align="right"
            ariaLabel="气象模型"
            searchable={false}
            menuMinWidth={168}
            value={model}
            onChange={v => { reload(); setModel(v as PanoramaModelId); }}
            options={Object.entries(models).map(([m, title]) => ({ value: m, label: title }))}
          />
        </div>
        <div className="ep-setting-row">
          <span>播放速度</span>
          <CustomSelect
            size="sm"
            align="right"
            ariaLabel="播放速度"
            searchable={false}
            menuMinWidth={96}
            value={String(speed)}
            onChange={v => setSpeed(Number(v))}
            options={[1, 2, 4].map(s => ({ value: String(s), label: `${s}×` }))}
          />
        </div>
        {grid && <>
          <div>调度生成<strong>{shortTime(grid.generated_at)}</strong></div>
          <div>推演时段<strong>{shortTime(times[0])} 至 {shortTime(times[times.length - 1])}</strong></div>
          <button onClick={() => openPanel('quality')}>数据与精度<Icon name="next"/></button>
          {!replay && <button onClick={reload}>刷新数据<Icon name="sync"/></button>}
        </>}
      </div>
    </Popup>}
    {grid && (panel === 'search' || panel === 'directory' || panel === 'routes') && <PanoramaDirectory impactMode={impactMode} search={panel === 'search'}
      view={panel === 'routes' ? 'routes' : view} time={time} grid={grid} points={points} rows={rows}
      flows={panel === 'routes' ? filteredFlows(province ? flows.filter(f => relatedFlow(f, province.entity)) : flows, filter) : flows} onPick={pick} onClose={closePanel}
      error={assets.error} retry={assets.retry}/>}
    {panel === 'quality' && grid && <PanoramaQuality replayNote={replay?.note} pricing={view === 'price'} grid={grid} index={index} onClose={closePanel}/>}
  </main>;
}
