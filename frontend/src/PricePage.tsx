import {Suspense,lazy,useEffect,useMemo,useRef,useState} from 'react';
import type {KeyboardEvent} from 'react';
import './price.css';
import {fetchJson} from './net';
import {CompareAndMapView,NEXUS_MODELS,RiskRadarCard,UnifiedNexusBoard,type NexusModelId} from './PriceNexusSection';
import type {ForecastFocus} from './priceForecastData';
import PriceDartPanel from './PriceDartPanel';
import PriceForecastPanel from './PriceForecastPanel';
import TradingBriefingModal from './TradingBriefingModal';

const GridVerificationCard=lazy(()=>import('./GridVerificationCard'));

type Slot={start:number;end:number;label:string;day_ahead:number|null;real_time:number|null};
type Province={area_code:string;name:string;basis:'end'|'start';points:number;resolution:number[];fetched_at:string;slots:Slot[]};
type Average={area_code:string;area_name:string;day_ahead:number|null;real_time:number|null;solar_mechanism_price:number|null;wind_mechanism_price:number|null};
type Day={date:string;is_today:boolean;provinces:Province[];averages:Average[]};
type Status={state:'valid'|'expired'|'missing'|'error'|'unchecked';message:string;checked_at:string|null;token_updated_at:string|null;issued_at:string|null;estimated_expire_at:string|null;last_data_at:string|null;next_run_at:string|null};
type DateItem={date:string;has_curve:boolean;has_average:boolean};

const STATE_TEXT:Record<Status['state'],string>={valid:'数据源正常',expired:'token 已失效',missing:'未配置 token',error:'上游请求异常',unchecked:'待检查'};
const price=(v:number|null|undefined)=>v==null?'—':v.toFixed(1);
const clock=(iso:string|null|undefined)=>iso?new Intl.DateTimeFormat('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false,timeZone:'Asia/Shanghai'}).format(new Date(iso)):'—';
const clockWithYear=(iso:string|null|undefined)=>iso?new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,timeZone:'Asia/Shanghai'}).format(new Date(iso)).replace(/\//g,'-'):'—';
const dayName=(s:string)=>new Intl.DateTimeFormat('zh-CN',{month:'numeric',day:'numeric',weekday:'short',timeZone:'Asia/Shanghai'}).format(new Date(`${s}T00:00:00+08:00`));
// 按时段时长加权：重庆等省份 5 分钟和 15 分钟的点混在一起，简单平均会偏向 5 分钟时段。
const mean=(slots:Slot[],key:'day_ahead'|'real_time')=>{let sum=0,weight=0;for(const s of slots){const v=s[key];if(v==null)continue;sum+=v*(s.end-s.start);weight+=s.end-s.start;}return weight?sum/weight:null;};
const DEFAULT_AREA='320000000000';

function Stats({province}:{province:Province}){
  const known=province.slots.filter(s=>s.day_ahead!=null);
  const max=known.reduce<Slot|null>((a,s)=>!a||s.day_ahead!>a.day_ahead!?s:a,null);
  const min=known.reduce<Slot|null>((a,s)=>!a||s.day_ahead!<a.day_ahead!?s:a,null);
  const spread=max&&min?max.day_ahead!-min.day_ahead!:null;
  const negative=known.filter(s=>s.day_ahead!<0).reduce((a,s)=>a+s.end-s.start,0)/60;
  const rtCount=province.slots.filter(s=>s.real_time!=null).length;
  return <dl className="price-stats">
    <div><dt>日前均价</dt><dd>{price(mean(province.slots,'day_ahead'))}</dd></div>
    <div><dt>实时均价</dt><dd>{price(mean(province.slots,'real_time'))}{rtCount>0&&rtCount<province.points&&<small>{rtCount}/{province.points} 点</small>}</dd></div>
    <div><dt>日前最高</dt><dd>{price(max?.day_ahead)}<small>{max?.label}</small></dd></div>
    <div><dt>日前最低</dt><dd className={min&&min.day_ahead!<0?'negative':''}>{price(min?.day_ahead)}<small>{min?.label}</small></dd></div>
    <div><dt>日前峰谷价差</dt><dd className="spread">{price(spread)}<small>元/MWh</small></dd></div>
    <div><dt>日前负价时长</dt><dd>{negative%1?negative.toFixed(2):negative}<small>小时</small></dd></div>
  </dl>;
}

const beijingToday=()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai'}).format(new Date());
const dateTags=(d:DateItem,today:string)=>[d.date===today?'今天':d.date>today?'次日':'',!d.has_curve&&d.has_average?'仅均价':''].filter(Boolean);
const Chevron=({dir}:{dir:'left'|'right'|'down'})=><svg viewBox="0 0 16 16" aria-hidden="true"><path d={dir==='down'?'M4 6l4 4 4-4':dir==='left'?'M10 4L6 8l4 4':'M6 4l4 4-4 4'}/></svg>;
const CalendarIcon=()=><svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2.2" y="3.2" width="11.6" height="10.6" rx="1.8"/><path d="M5.2 1.8v2.6M10.8 1.8v2.6M2.2 6.5h11.6"/></svg>;

const WEEKDAYS=['一','二','三','四','五','六','日'];
const ymOf=(iso:string)=>{const [y,m]=iso.split('-').map(Number);return {y:y||2026,m:m||1};};
const pad2=(n:number)=>String(n).padStart(2,'0');

function DatePicker({options,value,onChange}:{options:DateItem[];value:string;onChange:(date:string)=>void}){
  const [open,setOpen]=useState(false);
  const [view,setView]=useState(()=>ymOf(value||beijingToday()));
  const root=useRef<HTMLDivElement>(null),trigger=useRef<HTMLButtonElement>(null);
  const today=beijingToday(),index=options.findIndex(o=>o.date===value),current=options[index];
  const optionMap=useMemo(()=>new Map(options.map(o=>[o.date,o])),[options]);

  useEffect(()=>{if(value)setView(ymOf(value));},[value]);
  useEffect(()=>{if(!open)return;
    const close=(event:globalThis.PointerEvent)=>{if(!root.current?.contains(event.target as Node))setOpen(false);};
    addEventListener('pointerdown',close);return()=>removeEventListener('pointerdown',close);},[open]);

  const shiftMonth=(delta:number)=>setView(({y,m})=>{
    const d=new Date(y,m-1+delta,1);
    return {y:d.getFullYear(),m:d.getMonth()+1};
  });

  const cells=useMemo(()=>{
    const first=new Date(view.y,view.m-1,1);
    const startOffset=(first.getDay()+6)%7; // 周一为一周第一天
    const daysInMonth=new Date(view.y,view.m,0).getDate();
    const list:{iso:string;day:number;inMonth:boolean}[]=[];
    for(let i=startOffset-1;i>=0;i--){
      const d=new Date(view.y,view.m-1,-i);
      list.push({iso:`${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())}`,day:d.getDate(),inMonth:false});
    }
    for(let day=1;day<=daysInMonth;day++){
      list.push({iso:`${view.y}-${pad2(view.m)}-${pad2(day)}`,day,inMonth:true});
    }
    while(list.length%7!==0){
      const nextIdx=list.length-startOffset-daysInMonth+1;
      const d=new Date(view.y,view.m,nextIdx);
      list.push({iso:`${d.getFullYear()}-${pad2(d.getMonth()+1)}-${pad2(d.getDate())}`,day:d.getDate(),inMonth:false});
    }
    return list;
  },[view.y,view.m]);

  const pickDate=(iso:string)=>{onChange(iso);setOpen(false);trigger.current?.focus();};
  const keys=(event:KeyboardEvent)=>{
    if(event.key==='Escape'&&open){setOpen(false);trigger.current?.focus();}
  };

  return <div className="price-date" ref={root} onKeyDown={keys}>
    <button className="price-date-step" disabled={index<0||index>=options.length-1} onClick={()=>onChange(options[index+1].date)} aria-label="前一天"><Chevron dir="left"/></button>
    <button ref={trigger} className="price-date-current" aria-haspopup="dialog" aria-expanded={open} aria-label="选择日期" onClick={()=>setOpen(o=>!o)}>
      <CalendarIcon/>
      <strong>{dayName(value)}</strong>
      {current&&dateTags(current,today).map(t=><span key={t} className="price-date-tag">{t}</span>)}
      <Chevron dir="down"/>
    </button>
    <button className="price-date-step" disabled={index<=0} onClick={()=>onChange(options[index-1].date)} aria-label="后一天"><Chevron dir="right"/></button>
    {open&&<div className="price-calendar" role="dialog" aria-label="选择交易日期">
      <div className="price-cal-head">
        <button type="button" onClick={()=>shiftMonth(-1)} aria-label="上个月"><Chevron dir="left"/></button>
        <strong>{view.y}年 {view.m}月</strong>
        <button type="button" onClick={()=>shiftMonth(1)} aria-label="下个月"><Chevron dir="right"/></button>
      </div>
      <div className="price-cal-weekdays">{WEEKDAYS.map(w=><span key={w}>{w}</span>)}</div>
      <div className="price-cal-grid">
        {cells.map(c=>{
          const item=optionMap.get(c.iso);
          const selected=c.iso===value;
          const isToday=c.iso===today;
          return <button
            key={c.iso}
            type="button"
            disabled={!item}
            className={`price-cal-cell${c.inMonth?'':' out'}${selected?' selected':''}${isToday?' today':''}${item?.has_curve?' has-curve':item?.has_average?' has-avg':''}`}
            onClick={()=>item&&pickDate(c.iso)}
            title={item?(item.has_curve?`${c.iso}（含分时曲线）`:`${c.iso}（仅日均价）`):`${c.iso}（暂无数据）`}
          >
            <span>{c.day}</span>
            {item&&<i aria-hidden="true"/>}
          </button>;
        })}
      </div>
      <div className="price-cal-foot">
        <span className="price-cal-legend"><i className="curve"/>分时曲线</span>
        <span className="price-cal-legend"><i className="avg"/>仅均价</span>
        {options[0]&&options[0].date!==value&&<button type="button" className="price-cal-latest" onClick={()=>pickDate(options[0].date)}>最新一天</button>}
      </div>
    </div>}
  </div>;
}

function ProvinceSelect({provinces,value,onChange}:{provinces:Province[];value:string;onChange:(code:string)=>void}){
  const [open,setOpen]=useState(false),[query,setQuery]=useState('');
  const root=useRef<HTMLDivElement>(null),inputRef=useRef<HTMLInputElement>(null);
  const current=provinces.find(p=>p.area_code===value)??provinces[0];
  const filtered=useMemo(()=>query.trim()?provinces.filter(p=>p.name.includes(query.trim())):provinces,[provinces,query]);
  useEffect(()=>{if(!open)return;setQuery('');
    const timer=setTimeout(()=>inputRef.current?.focus(),20);
    const close=(event:globalThis.PointerEvent)=>{if(!root.current?.contains(event.target as Node))setOpen(false);};
    addEventListener('pointerdown',close);return()=>{clearTimeout(timer);removeEventListener('pointerdown',close);};},[open]);
  const currentAvg=current?price(mean(current.slots,'day_ahead')??mean(current.slots,'real_time')):'—';
  return <div className="price-select" ref={root} onKeyDown={e=>{if(e.key==='Escape')setOpen(false);}}>
    <button type="button" className="price-select-trigger" aria-haspopup="listbox" aria-expanded={open} onClick={()=>setOpen(o=>!o)}>
      <span className="price-select-label">省份</span>
      <strong>{current?.name??'选择省份'}</strong>
      <small>{currentAvg} 元/MWh</small>
      <Chevron dir="down"/>
    </button>
    {open&&<div className="price-select-menu" role="listbox" aria-label="选择省份">
      <div className="price-select-search"><input ref={inputRef} type="search" placeholder="搜索省份…" value={query} onChange={e=>setQuery(e.target.value)}/></div>
      <div className="price-select-list">
        {filtered.length?filtered.map(p=>{
          const avg=price(mean(p.slots,'day_ahead')??mean(p.slots,'real_time'));
          const active=p.area_code===value;
          return <button key={p.area_code} type="button" role="option" aria-selected={active} className={`price-select-item${active?' selected':''}`} onClick={()=>{onChange(p.area_code);setOpen(false);}}>
            <strong>{p.name}</strong>
            <span>{avg}</span>
          </button>;
        }):<div className="price-select-empty">无匹配省份</div>}
      </div>
    </div>}
  </div>;
}

let priceStatusCache:Status|null=null;
let priceDatesCache:DateItem[]=[];
const priceDayCache=new Map<string,Day>();

type PriceViewTab = 'single' | 'forecast' | 'dart' | 'compare' | 'verification';

function parsePriceHashParams(): { area: string; tab: PriceViewTab | null; briefing: boolean } {
  const qs = location.hash.split('?')[1] || '';
  const params = new URLSearchParams(qs);
  const rawTab = params.get('tab');
  const tab =
    rawTab === 'forecast' || rawTab === 'dart' || rawTab === 'compare' || rawTab === 'single' || rawTab === 'verification'
      ? rawTab
      : null;
  return {
    area: (params.get('area') || '').trim(),
    tab,
    briefing: params.get('briefing') === '1' || params.get('briefing') === 'true',
  };
}

export default function PricePage({forecastFocus}:{forecastFocus?:ForecastFocus}){
  const initialHash=useRef(parsePriceHashParams()).current;
  const [status,setStatus]=useState<Status|null>(()=>priceStatusCache),[dates,setDates]=useState<DateItem[]>(()=>priceDatesCache),[date,setDate]=useState('');
  const [day,setDay]=useState<Day|null>(()=>priceDayCache.get('')??null);
  const [area,setArea]=useState(()=>{
    if(initialHash.area)return initialHash.area;
    const cached=priceDayCache.get('');
    if(!cached)return '';
    return cached.provinces.some(p=>p.area_code===DEFAULT_AREA)?DEFAULT_AREA:cached.provinces[0]?.area_code??'';
  });
  const [error,setError]=useState(''),[loading,setLoading]=useState(()=>!priceDayCache.has('')),[tick,setTick]=useState(0);
  const [viewTab,setViewTab]=useState<PriceViewTab>(forecastFocus?'forecast':(initialHash.tab??'single'));
  const [briefingOpen,setBriefingOpen]=useState(initialHash.briefing);
  const [showNexus,setShowNexus]=useState(true);
  const [nexusModel,setNexusModel]=useState<NexusModelId>('ifs');
  const chartCardRef=useRef<HTMLElement>(null);
  useEffect(()=>{
    const onHash=()=>{
      if(!location.hash.startsWith('#price'))return;
      const next=parsePriceHashParams();
      if(next.area)setArea(next.area);
      if(next.tab)setViewTab(next.tab);
      if(next.briefing)setBriefingOpen(true);
    };
    addEventListener('hashchange',onHash);
    return()=>removeEventListener('hashchange',onHash);
  },[]);
  useEffect(()=>{
    let lastRefresh=Date.now();
    const REFRESH_MS=30*60000;
    const maybeRefresh=()=>{
      if(document.hidden)return;
      if(Date.now()-lastRefresh>=REFRESH_MS){lastRefresh=Date.now();setTick(t=>t+1);}
    };
    const timer=setInterval(maybeRefresh,REFRESH_MS);
    const onVis=()=>{if(!document.hidden&&Date.now()-lastRefresh>=REFRESH_MS){lastRefresh=Date.now();setTick(t=>t+1);}};
    document.addEventListener('visibilitychange',onVis);
    return()=>{clearInterval(timer);document.removeEventListener('visibilitychange',onVis);};
  },[]);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<Status>('/api/price/status',{signal:abort.signal}).then(v=>{priceStatusCache=v;setStatus(v);}).catch(()=>{});
    fetchJson<{items:DateItem[]}>('/api/price/dates',{signal:abort.signal}).then(v=>{priceDatesCache=v.items;setDates(v.items);}).catch(()=>{});
    return()=>abort.abort();},[tick]);
  useEffect(()=>{const abort=new AbortController();const cached=priceDayCache.get(date);if(cached){setDay(cached);setLoading(false);}else setLoading(true);setError('');
    fetchJson<Day>('/api/price/day'+(date?`?date=${date}`:''),{signal:abort.signal}).then(v=>{priceDayCache.set(date,v);priceDayCache.set(v.date,v);setDay(v);setArea(a=>[a,DEFAULT_AREA].find(c=>v.provinces.some(p=>p.area_code===c))??v.provinces[0]?.area_code??'');})
      .catch(e=>{if(!abort.signal.aborted)setError(e.message);}).finally(()=>{if(!abort.signal.aborted)setLoading(false);});
    return()=>abort.abort();},[date,tick]);
  const province=day?.provinces.find(p=>p.area_code===area);
  const curveCodes=useMemo(()=>new Set(day?.provinces.map(p=>p.area_code)),[day]);
  const top=Math.max(...(day?.averages??[]).map(a=>Math.abs(a.day_ahead??0)),1);
  const options=dates.some(d=>d.date===day?.date)||!day?dates:[{date:day.date,has_curve:false,has_average:false},...dates];
  const latestCompletedDate=useMemo(()=>day?options.find(o=>o.date<day.date&&o.has_curve)?.date??null:null,[options,day]);
  const lacksRealtime=Boolean(day?.is_today&&(!province||!province.slots.some(s=>s.real_time!=null))&&!day.averages.some(a=>a.real_time!=null));
  const selectProvinceFromTable=(code:string)=>{setViewTab('single');setArea(code);window.setTimeout(()=>chartCardRef.current?.scrollIntoView({behavior:'smooth',block:'nearest'}),30);};
  const inspectAreaDate=(targetArea:string,targetDate:string)=>{setArea(targetArea);setDate(targetDate);setViewTab('single');window.setTimeout(()=>chartCardRef.current?.scrollIntoView({behavior:'smooth',block:'nearest'}),40);};

  return <main className="price-page">
    <header className="price-heading">
      <div>
        <div className="price-eyebrow">电力现货 · 气象 × 出力 × 电价</div>
        <h1>现货出清电价与联动看板</h1>
      </div>
      <div className="price-heading-side">
        {status&&<div className={`price-token price-token-${status.state}`} title={status.message||undefined}>
          <span className="price-token-dot"/>
          <div><strong>{STATE_TEXT[status.state]}</strong>
            <small>{status.state==='valid'?<>预计 {clockWithYear(status.estimated_expire_at)} 失效 · 最近数据 {clock(status.last_data_at)}</>:
              status.state==='expired'?<>{clockWithYear(status.checked_at)} 检测到失效，需要更新 token</>:
              status.state==='missing'?<>需要写入 token 后才能拉取</>:<>{status.message||'等待首次拉取'}</>}</small></div>
        </div>}
        {viewTab!=='forecast'&&viewTab!=='dart'&&viewTab!=='verification'&&day&&<DatePicker options={options} value={day.date} onChange={setDate}/>}
      </div>
    </header>

    <div className="price-mode-tabs-row">
      <div className="price-mode-tabs" role="tablist" aria-label="现货电价分析视图">
        <button type="button" role="tab" aria-selected={viewTab==='single'} className={viewTab==='single'?'active':''} onClick={()=>setViewTab('single')}>单省三轨联动</button>
        <button type="button" role="tab" aria-selected={viewTab==='forecast'} className={viewTab==='forecast'?'active':''} onClick={()=>setViewTab('forecast')}>日前预测与储能</button>
        <button type="button" role="tab" aria-selected={viewTab==='dart'} className={viewTab==='dart'?'active':''} onClick={()=>setViewTab('dart')}>DART 价差分析</button>
        <button type="button" role="tab" aria-selected={viewTab==='compare'} className={viewTab==='compare'?'active':''} onClick={()=>setViewTab('compare')}>跨省对比 &amp; 地图</button>
        <button type="button" role="tab" aria-selected={viewTab==='verification'} className={viewTab==='verification'?'active':''} onClick={()=>setViewTab('verification')}>日前复盘</button>
      </div>
      <button type="button" className="pf-briefing-btn" onClick={()=>setBriefingOpen(true)}>
        08:00 交易晨报
      </button>
    </div>

    {viewTab==='forecast'?(
      <PriceForecastPanel defaultAreaCode={area||DEFAULT_AREA} focus={forecastFocus} onInspectDate={inspectAreaDate}/>
    ):viewTab==='dart'?(
      <PriceDartPanel defaultAreaCode={area||DEFAULT_AREA} onInspectDay={inspectAreaDate}/>
    ):viewTab==='verification'?(
      <Suspense fallback={<div className="price-empty">正在加载日前复盘…</div>}>
        <GridVerificationCard
          onSelectProvince={(provName,areaCode)=>{
            if(areaCode&&curveCodes.has(areaCode)){selectProvinceFromTable(areaCode);return;}
            const match=day?.provinces.find(p=>p.name===provName||p.name.startsWith(provName));
            if(match)selectProvinceFromTable(match.area_code);
          }}
        />
      </Suspense>
    ):<>
      {error&&<div className="price-error"><span>{error}</span><button type="button" onClick={()=>setTick(t=>t+1)}>重试</button></div>}
      {!day&&loading?<div className="price-empty">读取中…</div>:day&&<>
        {viewTab==='compare'?(
          day.provinces.length
            ?<CompareAndMapView provinces={day.provinces} date={day.date} onSelectProvinceForDetail={selectProvinceFromTable}/>
            :<div className="price-empty">{dayName(day.date)}暂无分时曲线可供跨省对比，请切换有分时曲线的交易日。</div>
        ):<>
          {day.provinces.length?<section className="price-card" ref={chartCardRef}>
            <div className="price-card-toolbar">
              <div className="price-card-title">
                <h2>{province?.name??'分时出清曲线'}</h2>
                <span>元/MWh</span>
                {province&&<em className="price-toolbar-meta">{province.points} 点 · {province.resolution.join('/')} 分钟间隔 · 拉取于 {clock(province.fetched_at)}</em>}
              </div>
              <div className="price-toolbar-actions">
                {showNexus&&<div className="nexus-model-tabs" role="group" aria-label="数值天气预报模式">
                  {NEXUS_MODELS.map(([id,shortLabel,fullLabel])=><button key={id} type="button" title={fullLabel} className={nexusModel===id?'active':''} onClick={()=>setNexusModel(id)}>{shortLabel}</button>)}
                </div>}
                <button type="button" className={`price-nexus-toggle ${showNexus?'active':''}`} aria-pressed={showNexus} onClick={()=>setShowNexus(v=>!v)}>
                  {showNexus?'三轨联动：开':'三轨联动：关'}
                </button>
                <ProvinceSelect provinces={day.provinces} value={area} onChange={setArea}/>
              </div>
            </div>
            {province&&<>
              <Stats province={province}/>
              <UnifiedNexusBoard province={province} date={day.date} showNexus={showNexus} model={nexusModel}/>
              {day.is_today&&<div className="price-note">
                <span>{lacksRealtime?'当天实时价尚未出清，目前仅展示日前出清曲线。':'当天实时价可能含预出清值，以晚间最后一次拉取为准。'}</span>
                {latestCompletedDate&&<button type="button" className="price-note-action" onClick={()=>setDate(latestCompletedDate)}>查看最新完整日（{latestCompletedDate}，含实时价）</button>}
              </div>}
            </>}
          </section>:<div className="price-empty">{day.is_today
            ?<>{dayName(day.date)}还没有分时曲线。{status?.state!=='valid'?'token 失效或未配置，暂时无法拉取。':'等待下一次拉取。'}</>
            :<>{dayName(day.date)}没有分时曲线：明细接口只能查当天，这一天没有在当天拉到。{day.averages.length>0&&'下面是各省日均价。'}</>}</div>}

          <RiskRadarCard curveCodes={curveCodes} onSelectArea={selectProvinceFromTable}/>

          {day.averages.length>0&&<section className="price-card">
            <div className="price-section-head"><h2>各省日均价</h2><span>{dayName(day.date)} · 按日前均价排序（元/MWh）{curveCodes.size>0?' · 点击有曲线省份切换上方分时图':''}</span></div>
            <div className="price-table-wrap"><table className="price-table">
              <thead><tr><th>地区</th><th className="bar-col">日前均价</th><th>实时均价</th><th>光伏机制价</th><th>风电机制价</th></tr></thead>
              <tbody>{day.averages.map(a=>{
                const clickable=curveCodes.has(a.area_code);
                const active=clickable&&a.area_code===area;
                return <tr
                  key={a.area_code}
                  className={`${clickable?'has-curve':''}${active?' active':''}`}
                  tabIndex={clickable?0:undefined}
                  aria-selected={clickable?active:undefined}
                  title={clickable?'点击切换上方分时出清曲线':undefined}
                  onClick={clickable?()=>selectProvinceFromTable(a.area_code):undefined}
                  onKeyDown={clickable?e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();selectProvinceFromTable(a.area_code);}}:undefined}
                >
                  <td>{a.area_name}</td>
                  <td className="bar-col"><div><span className="price-bar"><i className={(a.day_ahead??0)<0?'negative':''} style={{width:`${Math.abs(a.day_ahead??0)/top*100}%`}}/></span><b>{price(a.day_ahead)}</b></div></td>
                  <td>{price(a.real_time)}</td><td>{price(a.solar_mechanism_price)}</td><td>{price(a.wind_mechanism_price)}</td>
                </tr>;
              })}</tbody>
            </table></div>
          </section>}
        </>}
      </>}
    </>}
    <TradingBriefingModal open={briefingOpen} onClose={()=>setBriefingOpen(false)}/>
    <p className="price-source">数据来自第三方小程序的非公开接口，未经官方核验，仅供参考。</p>
  </main>;
}
