import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { GridDispatchPayload } from './GridDispatchPanel';
import { validateForecast, type ForecastFocus, type SpotForecastResponse } from './priceForecastData';
import { getCachedProvinceShapes, loadProvinceShapes } from './chinaMapGeo';
import EnergyPanoramaDrawer from './EnergyPanoramaDrawer';
import EnergyPanoramaMap from './EnergyPanoramaMap';
import PanoramaOverview, { AssetList } from './PanoramaOverview';
import PanoramaQuality from './PanoramaQuality';
import { Icon, Options, StateMessage, Timeline, type Trend } from './PanoramaUI';
import { corridorAt } from './gridFlow';
import { briefIndex, briefSteps, briefTitle } from './panoramaBrief';
import { matchesDispatch, usePanoramaData, validateGrid } from './usePanoramaData';
import {
  ASSET_TYPES, FLOW_TYPES, MAP_VIEWS, WEATHER_TYPES, assetPoints, entityKey, entityName, formatCstClock, validateAssets,
  provinceRows, queryPanoramaSearch, rankedFlows, shortTime, type AssetFilter, type AssetPoint, type FlowFilter,
  type MapView, type PanoramaAssetsPayload, type PanoramaModelId, type PanoramaWeatherPayload,
  type PriceMode, type SearchCandidate, type SelectedEntity, type WeatherLayer,
} from './energyPanoramaUtils';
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

function PanoramaSearch({ grid, points, onStart, onPick, error, retry }: {
  grid: GridDispatchPayload | null; points: AssetPoint[]; onStart: () => void; onPick: (r: SearchCandidate) => void;
  error: string; retry: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const matches = useMemo(() => grid ? queryPanoramaSearch(query, grid, points) : [], [query, grid, points]);
  const choose = (r: SearchCandidate) => { onPick(r); setQuery(''); setOpen(false); input.current?.blur(); };
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', close);
    return () => document.removeEventListener('pointerdown', close);
  }, [open]);
  useEffect(() => {
    if (open) document.getElementById('ep-result-' + cursor)?.scrollIntoView({ block: 'nearest' });
  }, [cursor, open]);
  return <div className={'ep-search' + (open ? ' is-open' : '')} ref={box} onBlur={e => {
    if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
  }}>
    <button className="ep-search-icon" aria-label="查找位置" onClick={() => { setOpen(true); onStart(); requestAnimationFrame(() => input.current?.focus()); }}><Icon name="search"/></button>
    <input ref={input} value={query} role="combobox" aria-label="搜索省区、通道、节点、流域或场站" aria-expanded={open && !!query.trim()}
      aria-controls="ep-results" aria-autocomplete="list" aria-activedescendant={open && matches[cursor] ? 'ep-result-' + cursor : undefined}
      autoComplete="off" placeholder="搜索省区、通道、场站" onFocus={() => { setOpen(true); onStart(); }}
      onChange={e => { setQuery(e.target.value); setOpen(true); setCursor(0); }} onKeyDown={e => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); input.current?.blur(); }
        if (e.key === 'Enter' && matches[cursor]) choose(matches[cursor]);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          setCursor(i => matches.length ? (i + matches.length + (e.key === 'ArrowDown' ? 1 : -1)) % matches.length : 0);
        }
      }}/>
    {open && <button className="ep-clear" aria-label="关闭搜索" onClick={() => { setQuery(''); setOpen(false); input.current?.blur(); }}><Icon name="close" size={16}/></button>}
    {open && query.trim() && <div id="ep-results" className="ep-results" role="listbox">
      {matches.map((r, i) => <button key={entityKey(r.entity)} role="option" id={'ep-result-' + i} aria-selected={i === cursor}
        onMouseDown={e => e.preventDefault()} onClick={() => choose(r)}>
        <span>{r.badge}</span><div><b>{entityName(r.entity)}</b><span>{r.subtitle}</span></div>
      </button>)}
      {error ? <StateMessage retry={retry}>场站台账加载失败</StateMessage> : !matches.length &&
        <StateMessage>{points.length ? '没有找到匹配项' : '正在搜索场站…'}</StateMessage>}
    </div>}
  </div>;
}

export default function EnergyPanoramaPage(actions: Actions) {
  const [model, setModel] = useState<PanoramaModelId>('ensemble');
  const [view, setView] = useState<MapView>('exchange');
  const [asset, setAsset] = useState<AssetFilter>('wind');
  const [filter, setFilter] = useState<FlowFilter>('high');
  const [mode, setMode] = useState<PriceMode>('hour');
  const [field, setField] = useState<WeatherLayer>('wind');
  const [trend, setTrend] = useState<Trend>('windSolar');
  const [moment, setMoment] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [selected, setSelected] = useState<SelectedEntity | null>(null);
  const [group, setGroup] = useState<AssetPoint[] | null>(null);
  const [hover, setHover] = useState<SelectedEntity | null>(null);
  const [focus, setFocus] = useState(false);
  const [quality, setQuality] = useState(false);
  const [revision, setRevision] = useState(0);
  const briefReturn = useRef<string | null>(null);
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
  const needPrice = view === 'price' || selected?.kind === 'province';
  const price = usePanoramaData<SpotForecastResponse>(needPrice && canPrice ?
    '/api/price/forecast?model=' + model + '&date=' + clock.dayKey : null, revision, 100, validateForecast);
  const wrongBatch = !!(price.data && grid && !matchesDispatch(grid, price.data));
  const priceMatches = !wrongBatch && price.data?.target_date === clock.dayKey;
  const rows = useMemo(() => grid ? provinceRows(grid, index, priceMatches ? price.data!.provinces : []) : [],
    [grid, index, price.data, priceMatches]);
  const flows = useMemo(() => grid ? rankedFlows(grid, index) : [], [grid, index]);
  const high = useMemo(() => grid?.times.map((_, i) => {
    const at = grid.corridors.map(c => corridorAt(c, i));
    return at.some(f => f.loading == null) ? null : at.filter(f => f.high).length;
  }) || [], [grid]);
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
  useEffect(() => {
    if (!playing || !grid) return;
    if (index >= grid.times.length - 1) { setPlaying(false); return; }
    if ((needWeather && !frame && !weather.error) || (view === 'price' && canPrice && !price.data && !price.error)) return;
    const timer = window.setTimeout(() => setMoment(grid.times[index + 1]), 1100 / speed);
    return () => clearTimeout(timer);
  }, [playing, index, grid, speed, view, needWeather, frame, weather.error, canPrice, price.data, price.error]);

  const detail = selected != null || !!group;
  const clear = useCallback(() => { setSelected(null); setHover(null); setGroup(null); }, []);
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (quality || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (e.key === 'Escape') {
        if (detail) clear();
        else if (focus) setFocus(false);
        else setPlaying(false);
      }
      if (e.target instanceof HTMLElement && e.target.closest('input,select,textarea,[contenteditable],[role="slider"]')) return;
      if (focus && !detail) {
        const target = e.key === 'ArrowLeft' || e.key === 'PageUp' ? previousStep.current
          : e.key === 'ArrowRight' || e.key === 'PageDown' ? nextStep.current : null;
        if (target) {
          e.preventDefault();
          if (!e.repeat) target.click();
          return;
        }
      }
      if (e.target instanceof HTMLElement && e.target.closest('button')) return;
      if (grid && e.key === ' ') {
        e.preventDefault();
        if (index === grid.times.length - 1) setMoment(grid.times[0]);
        setPlaying(v => !v);
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [quality, focus, detail, clear, grid, index]);
  useEffect(() => { if (rail.current) rail.current.scrollTop = 0; }, [view, selected, group, asset, filter, field, mode]);
  useEffect(() => {
    if (!stage.current || !window.matchMedia('(max-width: 950px)').matches) return;
    if (stage.current.getBoundingClientRect().top < 0) window.scrollTo({ top: 0, behavior: 'instant' });
  }, [view, detail]);
  function goTime(i: number) {
    if (!times[i]) return;
    setPlaying(false);
    setMoment(times[i]);
  }
  function jumpDay() {
    const i = times.findIndex(t => { const c = formatCstClock(t); return c.dayKey === days[0] && c.hourOfDay === clock.hourOfDay; });
    if (i >= 0) goTime(i);
  }
  function goView(next: MapView) {
    clear(); setPlaying(false); setView(next);
    setTrend(next === 'corridor' ? 'high' : next === 'renewable' ? 'curtail' : next === 'price' ? 'load' : 'windSolar');
    if (next === 'price' && !canPrice) jumpDay();
    if (next === 'assets' || next === 'weather') setNeedAssets(true);
    if (next === 'corridor') setFilter('high');
  }
  function choose(e: SelectedEntity | null) {
    clear(); setSelected(e); setPlaying(false);
    if (e?.kind === 'corridor' || e?.kind === 'node') {
      setView('corridor');
      setTrend('high');
      if (e.kind === 'corridor' && !corridorAt(e.corridor, index).high) setFilter(e.corridor.kind);
    }
    if (e?.kind === 'basin') { setView('weather'); setField('basin'); setNeedAssets(true); }
    if (e?.kind === 'hydro' || e?.kind === 'nuclear') { setView('assets'); setAsset(e.kind); setNeedAssets(true); }
  }
  function pick(r: SearchCandidate) {
    if (r.asset) { goView('assets'); setAsset(r.asset); }
    if (r.entity.kind === 'province') goView('exchange');
    choose(r.entity);
  }
  const openPrice = actions.onOpenPrice && ((area: string) => {
    actions.onOpenPrice?.({ area, date: clock.dayKey, model, stress: view === 'price' && mode === 'stress' });
  });
  function reload() { clear(); briefReturn.current = null; setQuality(false); setPlaying(false); setRevision(Date.now()); }
  const step = briefSteps.indexOf(view);
  function turnPage(delta: number) {
    if (!grid) return;
    const next = briefSteps[(step + delta + briefSteps.length) % briefSteps.length];
    const back = view === 'price' && next === 'corridor' ? times.indexOf(briefReturn.current || '') : -1;
    briefReturn.current = next === 'price' && view === 'corridor' ? time : null;
    goView(next);
    if (next === 'price') setMode('hour');
    goTime(back >= 0 ? back : briefIndex(next, grid.national.series, currentIndex, index, days[0]));
  }
  const presenting = focus && grid && step >= 0;
  const meta = grid?.ensemble_meta;
  const actualCount = meta?.hourly_model_count?.[index] ?? meta?.model_count;
  const expired = !!time && now >= Date.parse(times[times.length - 1]) + HOUR;
  const old = grid && (now - Date.parse(grid.generated_at) > HOUR * 2 ||
    Object.values(meta?.source_times || {}).some(t => now - Date.parse(t) > HOUR * 2));
  const status = expired ? '预报已过期' : old ? '调度来源已超过 2 小时未更新' :
    mismatchedAssets ? '电源台账与调度批次不一致' :
    grid && grid.model !== model ? '已回退至 ' + grid.model.toUpperCase() :
    actualCount != null && actualCount < 4 ? '该时刻仅 ' + actualCount + ' 个模型可用' : '';
  const mapControls = view === 'assets' ? <Options label="电源种类" choices={ASSET_TYPES} value={asset} onChange={a => { clear(); setAsset(a); }}/> :
    view === 'corridor' ? <Options label="通道类别" choices={FLOW_TYPES} value={filter} onChange={v => { clear(); setFilter(v); }}/> :
    view === 'weather' ? <Options label="气象水情" choices={WEATHER_TYPES} value={field} onChange={f => { clear(); setField(f); }}/> :
    view === 'price' ? <Options label="电价指标" choices={{ hour: '时点电价', storage: '储能日收益', stress: '压力筛选' }} value={mode} onChange={setMode}/> : null;

  function layerMessage() {
    if (shapeError) return <StateMessage retry={reload}>省界加载失败</StateMessage>;
    if (!shapes) return <StateMessage>正在加载地图…</StateMessage>;
    if (view === 'price') {
      if (!canPrice) return <StateMessage>{days.length ? <>该时刻无日前电价<button className="ep-btn" onClick={jumpDay}>跳至 {days[0].slice(5).replace('-', '/')}</button></> : '预报窗内没有完整的未来交易日'}</StateMessage>;
      if (wrongBatch) return <StateMessage retry={reload}>电价与调度批次不一致</StateMessage>;
      if (price.error || (price.data && !priceMatches)) return <StateMessage retry={price.retry}>该交易日的电价预测不可用</StateMessage>;
      if (!price.data) return <StateMessage>正在加载日前电价…</StateMessage>;
    }
    if (view === 'assets' && !assets.data) return assets.error ? <StateMessage retry={assets.retry}>场站台账加载失败</StateMessage> : <StateMessage>正在加载场站…</StateMessage>;
    if (needWeather && !validWeather) return weather.error || frame ? <StateMessage retry={weather.retry}>{frame?.reason || '该时刻无匹配的气象数据'}</StateMessage> : <StateMessage>正在加载气象场…</StateMessage>;
    if (view === 'weather' && field === 'basin' && !grid?.hydro_nuclear?.basins.length) return <StateMessage>暂无流域数据</StateMessage>;
    if (validWeather?.fallback_reason) return <div className="ep-weather-status">{validWeather.fallback_reason}</div>;
    return null;
  }
  const key = entityKey(selected) + (selected?.kind === 'province' ? selected.area || '' : '');
  return <main className={'ep-shell' + (focus ? ' is-focus' : '')}>
    <header className="ep-toolbar">
      <div className="ep-heading"><h1>电力全景图</h1><span>{replay ? '快照推演' : '调度推演'}</span></div>
      <div className="ep-when">{clock.dateLabel} <b>{clock.timeLabel}</b></div>
      {presenting && <div className="ep-brief">
        <button ref={previousStep} aria-keyshortcuts="ArrowLeft PageUp" aria-label="上一项" title="上一项 · ←" onClick={() => turnPage(-1)}><Icon name="prev"/></button>
        <div aria-live="polite" aria-atomic="true"><span>{step + 1} / {briefSteps.length}</span>
          <b>{briefTitle(view, grid.national.series[index], rows, flows, mode)}</b>
        </div>
        <button ref={nextStep} aria-keyshortcuts="ArrowRight PageDown" aria-label="下一项" title={'下一项 · ' + MAP_VIEWS[briefSteps[(step + 1) % briefSteps.length]] + ' →'} onClick={() => turnPage(1)}><Icon name="next"/></button>
      </div>}
      <div className="ep-tools">
        {!presenting && <PanoramaSearch grid={grid} points={points} onPick={pick} onStart={() => { setNeedAssets(true); setPlaying(false); }} error={assets.error} retry={assets.retry}/>}
        <label className="ep-model ep-btn"><Icon name="models"/><span>{models[model]}</span><Icon name="down" size={14}/>
          <select aria-label="气象模型" value={model} onChange={e => { reload(); setModel(e.target.value as PanoramaModelId); }}>
            {Object.entries(models).map(([m, title]) => <option key={m} value={m}>{title}</option>)}
          </select>
        </label>
        <button className="ep-btn" title="数据与精度" aria-label="数据与精度" disabled={!grid} onClick={() => { setPlaying(false); setQuality(true); }}>
          <Icon name="verify"/><span>数据与精度</span>
        </button>
        <button className={'ep-btn' + (focus ? '' : ' ep-primary')} aria-label={focus ? '退出演示' : '演示模式'} title={focus ? '退出演示' : '演示模式'} onClick={() => { briefReturn.current = null; setPlaying(false); setFocus(!focus); }}>
          <Icon name={focus ? 'exit' : 'focus'} size={18}/><span>{focus ? '退出演示' : '演示'}</span>
        </button>
      </div>
    </header>
    {status && <div className="ep-status" role="status"><Icon name="alert" size={15}/>{status}{!replay && <button onClick={reload}>刷新</button>}</div>}
    {!grid ? <div className="ep-loading">
      {request.error || validation ? <StateMessage retry={reload}>{validation || '调度推演加载失败'}{request.error && <span>{request.error}</span>}</StateMessage>
        : <StateMessage><span className="ep-spinner"/>正在加载{models[model]}推演…</StateMessage>}
    </div> :
      <div className="ep-board">
        <section className="ep-stage" ref={stage}>
          <nav className="ep-tabs" aria-label="地图主题">
            {(Object.keys(MAP_VIEWS) as MapView[]).map(v => <button key={v} aria-pressed={view === v} onClick={() => goView(v)}>
              <Icon name={v} size={17}/>{MAP_VIEWS[v]}</button>)}
          </nav>
          <div className="ep-map-wrap">
            {shapes && <EnergyPanoramaMap key={view} shapes={shapes} grid={grid} index={index} view={view} rows={rows} flows={flows}
              asset={asset} points={filteredPoints} field={field} filter={filter} mode={mode} weather={validWeather}
              selected={selected} hover={hover} onSelect={choose} onGroup={g => { clear(); setGroup(g); setPlaying(false); }} controls={mapControls}/>}
            {layerMessage()}
          </div>
        </section>
        <aside className={'ep-rail' + (detail ? ' is-detail' : '')} ref={rail} aria-label={detail ? '所选详情' : '调度概况'}>
          {selected ? <EnergyPanoramaDrawer {...actions} onOpenPrice={openPrice} key={key} grid={grid} rows={rows} assets={assets.data} flows={flows} index={index}
            model={model} view={view} stress={view === 'price' && mode === 'stress'} entity={selected} onClose={clear} onSelect={choose} onHover={setHover} onTime={goTime}/> :
            group ? <section>
              <div className="ep-row"><h3>{ASSET_TYPES[asset]} · {group.length} 项</h3><button className="ep-icon" onClick={clear} aria-label="关闭详情"><Icon name="close"/></button></div>
              <AssetList points={group} onSelect={choose} onHover={setHover}/>
            </section> :
            view === 'assets' && !assets.data ? <StateMessage>{assets.error ? '暂无场站数据' : '正在加载场站…'}</StateMessage> :
            view === 'price' && !priceMatches ? <StateMessage>{canPrice && !price.error && !price.data ? '正在加载电价…' : '该时段暂无可比报价'}</StateMessage> :
            <PanoramaOverview key={view} grid={grid} index={index} currentIndex={expired ? -1 : currentIndex} view={view} filter={filter} asset={asset} mode={mode}
              field={field} weather={validWeather} points={filteredPoints} rows={rows} flows={flows} onView={goView}
              onTime={goTime} onPrice={openPrice} onSelect={choose} onHover={setHover}/>}
        </aside>
        <Timeline series={grid.national.series} high={high} index={index} playing={playing} speed={speed} trend={trend} onTime={goTime}
          onPlay={() => { if (index === times.length - 1) setMoment(times[0]); setPlaying(!playing); }}
          onSpeed={() => setSpeed(speed === 4 ? 1 : speed * 2)} onTrend={setTrend}/>
      </div>}
    {quality && grid && <PanoramaQuality replayNote={replay?.note} pricing={view === 'price'} grid={grid} index={index} onClose={() => setQuality(false)}/>}
  </main>;
}
