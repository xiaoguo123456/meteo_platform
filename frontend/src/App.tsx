import {SatelliteObservationPanel, warmSatellite} from './SatellitePanel';
import type {EarthTexture} from './basemap';
import { lazy, Suspense, useCallback, useEffect, useMemo, useState, useRef } from 'react';
import PointForecast, { type ProvinceOutline } from './PointForecast';
import type { ForecastFocus } from './priceForecastData';
import type { OpenApiTab } from './OpenApiPage';
import AuthModal from './AuthModal';
import ErrorBoundary from './ErrorBoundary';
import FeedbackWidget from './FeedbackWidget';
import WeatherGlobe, { type FocusTarget, type ProvinceShapes } from './WeatherGlobe';
import { ESRI_CREDIT } from './basemap';
import { cancelPendingFrames, ForecastRunExpiredError, loadFrame, slowLink } from './frameLoader';
import type { Viewport } from './viewTiles';
import { buildShare, nearestTime, parseShare } from './share';
import { fetchJson, isNetworkSlow } from './net';
import { recordPageAttribution } from './attribution';
import { fieldColor, fields, type Grid } from './windMath';
// 非首页模块全部按需分包加载，大幅缩小首屏 JS 体积（硅谷跨境线路收益明显）。
const PowerOutlook=lazy(()=>import('./PowerOutlook'));
const StationForecast=lazy(()=>import('./StationForecast'));
const EnergyPanoramaPage=lazy(()=>import('./EnergyPanoramaPage'));
const PricePage=lazy(()=>import('./PricePage'));
const VppPage=lazy(()=>import('./VppPage'));
const OpenApiPage=lazy(()=>import('./OpenApiPage'));
const AdminPage=lazy(()=>import('./AdminPage'));

type Batch={model:string;run_time:string|null;times:string[];field_times?:Record<string,string[]>;total:number;state:string;error:string|null;pending_run_time?:string|null;pending_cached?:number;pending_total?:number;pending_state?:string;pending_error?:string|null};
type SearchCity={adcode?:string;name:string;display_name?:string;province?:string;latitude:number;longitude:number};
type SearchStation={id:string;name:string;short_name?:string;province?:string;type:'wind'|'solar';latitude:number;longitude:number;capacity_kw:number};
const formatTime=(iso:string|null|undefined)=>iso?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso)).replace(/\//g,'-'):'—';

function HomeQuickSearch({onLocate,onOpenStation}:{onLocate:(lon:number,lat:number,label:string)=>void;onOpenStation:(stationId:string)=>void}){
 const [query,setQuery]=useState(''),[open,setOpen]=useState(false),[busy,setBusy]=useState(false);
 const [cities,setCities]=useState<SearchCity[]>([]),[stations,setStations]=useState<SearchStation[]>([]);
 const root=useRef<HTMLDivElement>(null);
 useEffect(()=>{
  const close=(e:PointerEvent)=>{if(!root.current?.contains(e.target as Node))setOpen(false);};
  addEventListener('pointerdown',close);
  return()=>removeEventListener('pointerdown',close);
 },[]);
 useEffect(()=>{
  const q=query.trim();
  if(!q){setCities([]);setStations([]);setBusy(false);return;}
  const abort=new AbortController();
  const timer=setTimeout(()=>{
   setBusy(true);
   Promise.all([
    fetchJson<{cities?:SearchCity[]}>(`/api/v1/meteo/cities?${new URLSearchParams({q,limit:'5'})}`,{signal:abort.signal,timeout:8000,retries:0}).catch(()=>({cities:[]})),
    fetchJson<{stations?:SearchStation[]}>(`/api/v1/meteo/stations?${new URLSearchParams({q,limit:'3'})}`,{signal:abort.signal,timeout:8000,retries:0}).catch(()=>({stations:[]})),
   ]).then(([cRes,sRes])=>{
    if(abort.signal.aborted)return;
    setCities(cRes.cities||[]);
    setStations(sRes.stations||[]);
   }).finally(()=>{if(!abort.signal.aborted)setBusy(false);});
  },240);
  return()=>{clearTimeout(timer);abort.abort();};
 },[query]);
 const hasResults=cities.length>0||stations.length>0;
 return <div className="home-search" ref={root} onKeyDown={e=>{if(e.key==='Escape')setOpen(false);}}>
  <div className="home-search-box">
   <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="7.2" cy="7.2" r="4.8" stroke="currentColor" strokeWidth="1.5"/><path d="M11 11l3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
   <input
    type="search"
    value={query}
    onFocus={()=>setOpen(true)}
    onChange={e=>{setQuery(e.target.value);setOpen(true);}}
    placeholder="搜全国 3,577 城或风光场站定位…"
    aria-label="搜索城市或新能源场站"
   />
   {query&&<button type="button" className="home-search-clear" aria-label="清空搜索" onClick={()=>{setQuery('');setCities([]);setStations([]);}}>×</button>}
  </div>
  {open&&query.trim().length>0&&<div className="home-search-menu" role="listbox" aria-label="搜索结果">
   {busy&&!hasResults?<div className="home-search-empty">正在检索…</div>:!hasResults?<div className="home-search-empty">未找到匹配的城市或场站</div>:<>
    {cities.length>0&&<div className="home-search-group">
     <div className="home-search-group-title">城市 / 区县</div>
     {cities.map((c,i)=><button key={`${c.adcode||c.name}-${i}`} type="button" className="home-search-item" onClick={()=>{onLocate(c.longitude,c.latitude,c.display_name||c.name);setOpen(false);}}>
      <strong>{c.display_name||c.name}</strong>
      <span>{c.adcode||`${c.latitude.toFixed(2)}°N`}</span>
     </button>)}
    </div>}
    {stations.length>0&&<div className="home-search-group">
     <div className="home-search-group-title">新能源场站</div>
     {stations.map(s=><div key={s.id} className="home-search-station-row">
      <button type="button" className="home-search-item" onClick={()=>{onLocate(s.longitude,s.latitude,s.short_name||s.name);setOpen(false);}}>
       <strong>{s.short_name||s.name}</strong>
       <span>{s.province||''} · {s.type==='wind'?'风电':'光伏'} · {(s.capacity_kw/1000).toFixed(0)}MW</span>
      </button>
      <button type="button" className="home-search-jump" onClick={()=>{setOpen(false);onOpenStation(s.id);}}>功率</button>
     </div>)}
    </div>}
   </>}
  </div>}
 </div>;
}

function WeatherApp({observationMode,onOpenStation}:{observationMode:boolean;onOpenStation:(stationId:string)=>void}) {
 const playbackWait=useRef(0);
 const batchRef=useRef<Batch|null>(null),refreshBatch=useRef<()=>Promise<void>>(async()=>{});
 const failedFrame=useRef(false),refreshedRun=useRef<string|null>(null);
 const [frameRevision,setFrameRevision]=useState(0);
 const [satellite,setSatellite]=useState<EarthTexture|null>(null);
 // 分享链接只在打开页面时读取一次；之后页面状态实时写回地址栏。
 const shared=useRef(parseShare(location.hash,Object.keys(fields))).current;
 const pendingTime=useRef(shared.time),[shareNote,setShareNote]=useState('');
 const [point,setPoint]=useState<[number,number]|null>(shared.point??null),[pointLabel,setPointLabel]=useState<string|null>(null),[focusTarget,setFocusTarget]=useState<FocusTarget|null>(null),[highlight,setHighlight]=useState<ProvinceOutline|null>(null),[province,setProvince]=useState<string|null>(shared.province??null),[compare,setCompare]=useState(!!shared.compare);
 // 按省填色：格点色块换成省平均填色，并列出全国排行。
 const [byProvince,setByProvince]=useState(!!shared.byProvince),[shapes,setShapes]=useState<ProvinceShapes|null>(null),[rankOrder,setRankOrder]=useState<'high'|'low'>('high');
 const [provinceValues,setProvinceValues]=useState<{field:string;valid:string;values:Record<string,number[]>}|null>(null),[provinceError,setProvinceError]=useState('');
 // 控制面板可收起，截图时不遮挡地球；移动端首次访问默认收起以露出地球画面，桌面端默认展开。
 // 点击时直接写入，不依赖渲染后的副作用，紧接着刷新或跳转也不会丢。
 const [panelHidden,setPanelHiddenState]=useState(()=>{
  if(typeof window!=='undefined'&&window.innerWidth<=740)return true;
  try{
   const saved=localStorage.getItem('home-panel-hidden');
   if(saved==='1'||saved==='0')return saved==='1';
  }catch{/* 隐私模式下不记忆 */}
  return false;
 });
 const setPanelHidden=(value:boolean)=>{setPanelHiddenState(value);try{localStorage.setItem('home-panel-hidden',value?'1':'0');}catch{/* 隐私模式下不记忆 */}};
 const provinceValuesRef=useRef(provinceValues);provinceValuesRef.current=provinceValues;
 const [model,setModel]=useState(shared.model??'gfs'),[grid,setGrid]=useState<Grid|null>(null),[field,setField]=useState(shared.field??'wind'),[loading,setLoading]=useState(true),[error,setError]=useState('');
 const [viewport,setViewport]=useState<Viewport|null>(null),[waiting,setWaiting]=useState(false);
 const [batch,setBatch]=useState<Batch|null>(null),[index,setIndex]=useState(0),[playing,setPlaying]=useState(false),[syncError,setSyncError]=useState('');
 // 网络慢导致的失败：已有画面时只给温和提示并自动重试，不弹红色错误；按来源分别记录、分别清除。
 const [slowNotes,setSlowNotes]=useState<Record<string,string>>({});
 const slowNote=useCallback((key:string,message='')=>setSlowNotes(old=>old[key]===message?old:{...old,[key]:message}),[]);
 const gridRef=useRef<Grid|null>(null);gridRef.current=grid;
 // 卫星观测页才需要预热葵花纹理；首页切换天气要素时不再抢占同一条连接。
 useEffect(()=>{if(!observationMode)return;const timer=setTimeout(()=>void warmSatellite(),3000);return()=>clearTimeout(timer);},[observationMode]);
 useEffect(()=>{
  let active=true,polling=false,request:AbortController|null=null;
  batchRef.current=null;failedFrame.current=false;refreshedRun.current=null;
  setBatch(null);setIndex(0);setPlaying(false);setSyncError('');
  const poll=async(force=false)=>{
   if(polling||!active)return;
   polling=true;request=new AbortController();
   try{
    // 平时读 Cloudflare 边缘缓存（几秒内有效）；批次失效时加随机参数绕过缓存。浏览器缓存始终绕过。
    const url=`/api/models/${model}/runs${force?`?refresh=${Date.now()}`:''}`;
    const body=await fetchJson<Batch>(url,{signal:request.signal,timeout:12000,retries:1,cache:'no-store'});
    if(active){
     slowNote('runs');
     if(batchRef.current?.run_time!==body.run_time){setIndex(0);setPlaying(false);setWaiting(false);}
     batchRef.current=body;setBatch(body);
     setSyncError(body.pending_error?(body.times.length?`新预报缓存失败：${body.pending_error}`:body.pending_error):body.error||'');
     // 失败帧在清单刷新后重新读取；清单未变时也能恢复，不依赖用户拖动时间轴。
     if(failedFrame.current){failedFrame.current=false;setFrameRevision(value=>value+1);}
    }
   }catch(e){
    if(!active)return;
    // 已有时间轴时，一次轮询超时只提示并等下次轮询；还没有任何批次时才报错。
    if(isNetworkSlow(e)&&batchRef.current?.times?.length)slowNote('runs','网络较慢，正在重新读取预报清单…');
    else setSyncError(isNetworkSlow(e)?'网络较慢，预报清单读取失败，正在重试…':e instanceof Error?e.message:'起报清单读取失败');
   }
   finally{polling=false;request=null;}
  };
  refreshBatch.current=()=>poll(true);
  void poll();
  const timer=setInterval(()=>{if(!document.hidden)void poll();},30000);
  const onVis=()=>{if(!document.hidden)void poll();};
  document.addEventListener('visibilitychange',onVis);
  return()=>{active=false;request?.abort();clearInterval(timer);document.removeEventListener('visibilitychange',onVis);};
 },[model]);
 const activeBatch=batch?.model===model?batch:null;
 const times=activeBatch?.field_times?.[field] ?? activeBatch?.times ?? [];
 const availableFields=Object.keys(fields).filter(id=>(activeBatch?.field_times?.[id]?.length??0)>0);
 useEffect(()=>{if(availableFields.length&&!availableFields.includes(field)){setField(availableFields[0]);setIndex(0);}},[field,availableFields.join(',')]);
 const run=activeBatch?.run_time, valid=times[index];
 useEffect(()=>{
  if(!pendingTime.current||!times.length||!availableFields.includes(field))return;
  const {index:next,exact}=nearestTime(times,pendingTime.current);pendingTime.current=undefined;setIndex(next);
  if(!exact){setShareNote('分享的时刻已不在当前预报中，已切到最近时刻');setTimeout(()=>setShareNote(''),6000);}
 },[times.join(','),availableFields.join(','),field]);
 useEffect(()=>{if(!byProvince||shapes)return;const abort=new AbortController();fetchJson<ProvinceShapes>('/api/provinces/shapes',{signal:abort.signal,timeout:20000}).then(setShapes).catch(e=>{if(!abort.signal.aborted)setProvinceError(isNetworkSlow(e)?'网络较慢，省份填色数据读取失败':e.message);});return()=>abort.abort();},[byProvince]);
 // 切换时刻时保留上一帧的填色，新数值到达后整体替换，播放不闪烁。
 useEffect(()=>{if(observationMode||!byProvince||!run||!valid)return;const abort=new AbortController();
  fetchJson<{values:Record<string,number[]>}>(`/api/province-map/${model}?${new URLSearchParams({field,run_time:run,valid_time:valid})}`,{signal:abort.signal}).then(body=>{setProvinceValues({field,valid,values:body.values});setProvinceError('');slowNote('province');}).catch(e=>{if(abort.signal.aborted)return;
   // 已有上一帧填色时保留画面，只提示网络慢。
   if(isNetworkSlow(e)&&provinceValuesRef.current)slowNote('province','网络较慢，省平均暂未更新…');else setProvinceError(e.message);});
  return()=>abort.abort();
 },[observationMode,byProvince,model,field,run,valid]);
 // 省平均把极值抹平，风速、降水省平均多在 0–20 之间，按格点 0–50 的色标几乎同色；按省时压缩色标并同步图例。
 const colorScale=byProvince&&(field==='wind'||field==='precipitation')?2.5:1;
 const provinceFill=useMemo(()=>byProvince&&shapes&&provinceValues&&provinceValues.field===field?{shapes,colors:Object.fromEntries(Object.entries(provinceValues.values).map(([code,v])=>[code,`rgba(${fieldColor(field,v[0]*colorScale).join(',')},.9)`]))}:null,[byProvince,shapes,provinceValues,field,colorScale]);
 const ranking=byProvince&&shapes&&provinceValues&&provinceValues.field===field?shapes.features.filter(f=>provinceValues.values[f.properties.code]).map(f=>({...f.properties,value:provinceValues.values[f.properties.code][0]})).sort((a,b)=>rankOrder==='high'?b.value-a.value:a.value-b.value).slice(0,5):[];
 // 各省对比时点地图直接打开所点省份的省平均；点到境外或海上仍看单点。先定位再打开，避免面板先闪一下单点。
 const locateAbortRef=useRef<AbortController|null>(null);
 useEffect(()=>()=>locateAbortRef.current?.abort(),[]);
 const handlePoint=(p:[number,number])=>{
  if(observationMode)return;
  setPointLabel(null);
  locateAbortRef.current?.abort();
  if(!byProvince){setPoint(p);return;}
  const abort=new AbortController();
  locateAbortRef.current=abort;
  fetchJson<{code:string}|null>(`/api/provinces/locate?longitude=${p[0]}&latitude=${p[1]}`,{signal:abort.signal})
   .then(value=>{if(!abort.signal.aborted){setPoint(p);setProvince(value?.code??null);}})
   .catch(()=>{if(!abort.signal.aborted)setPoint(p);});
 };
 const handleLocateSearch=(lon:number,lat:number,label:string)=>{
  setProvince(null);
  setPointLabel(label);
  setPoint([lon,lat]);
  setFocusTarget({lon,lat,zoom:1.35,seq:Date.now()});
 };
 const shareHash=()=>buildShare({model,field,time:valid,center:viewport?[-viewport.rotation[0],-viewport.rotation[1]]:undefined,zoom:viewport?viewport.radius/(Math.min(viewport.width,viewport.height)*.46):undefined,point:point??undefined,province:point?province??undefined:undefined,compare:!!point&&compare,byProvince});
 // 替换而非新增历史记录，拖动时间轴不会塞满浏览器后退列表；等链接里的时刻恢复后才开始写。
 useEffect(()=>{if(observationMode||pendingTime.current)return;const timer=setTimeout(()=>history.replaceState(null,'',shareHash()),400);return()=>clearTimeout(timer);},[observationMode,model,field,valid,viewport,point,province,compare,byProvince]);
 const handleFrameError=useCallback((e:unknown)=>{
  if(e instanceof Error&&e.name==='AbortError')return;
  failedFrame.current=true;setPlaying(false);setWaiting(false);
  if(e instanceof ForecastRunExpiredError){
   setError('预报批次已失效，正在重新加载…');
   // 同一失效批次只立即刷新一次，后续跟随轮询，避免旧清单引发请求循环。
   if(refreshedRun.current!==run){refreshedRun.current=run||null;void refreshBatch.current();}
  }else if(isNetworkSlow(e)&&gridRef.current)slowNote('frame','网络较慢，该时刻画面暂未加载，稍后自动重试…');
  else setError(e instanceof Error?e.message:'预报读取失败');
 },[run,slowNote]);
 useEffect(()=>{
  let active=true;setError('');
  if(observationMode||!viewport)return;
  if(!run||!valid){setGrid(null);setLoading(false);return;}
  setLoading(true);
  // 自动换批时保留旧画面及其真实起报标记，完整新帧就绪后再替换。
  setGrid(previous=>previous&&previous.meta.model===model&&previous.meta.field===field&&(previous.meta.valid_time===valid||!!previous.meta.run_time&&previous.meta.run_time!==run)?previous:null);
  const requestedAt=performance.now(),waitMs=playbackWait.current;playbackWait.current=0;
  // 只有完整帧才进入渲染和预取队列。逐块回调会让粒子、色带和预取任务反复重建，
  // 在全球视野下会把一次请求放大成多轮请求，是切换变慢的主要原因。
  loadFrame(model,field,run,valid,viewport,false).then(data=>{if(active){failedFrame.current=false;refreshedRun.current=null;setError('');slowNote('frame');setGrid({...data,meta:{...data.meta,requestedAt,waitMs}});}}).catch(e=>{if(active)handleFrameError(e);}).finally(()=>{if(active)setLoading(false);});
  return()=>{active=false;};
 },[model,field,run,valid,viewport,activeBatch?.state,observationMode,frameRevision,handleFrameError]);
 // 只在视野或数据上下文变化时取消请求，播放推进不能打断后续帧预取。
 useEffect(()=>{setPlaying(false);setWaiting(false);return()=>cancelPendingFrames();},[viewport,model,field,run,observationMode]);
 useEffect(()=>{
  if(observationMode||!viewport||loading||!run||!grid||!grid.meta.complete||grid.meta.model!==model||grid.meta.field!==field||grid.meta.run_time!==run||grid.meta.valid_time!==valid)return;
  let active=true;
  const timer=setTimeout(()=>{void(async()=>{
   // 网速慢（或用户开了省流量）时只预取紧接着的一两帧，不预取其他要素，免得后台下载挤占当前画面。
   const slow=slowLink();
   const ahead=times.slice(index+1,index+1+(slow?(playing?2:1):6)).map(time=>({field,time}));
   // 静止浏览时提前备好其他要素的首帧；播放时把带宽留给后续时刻。
   const alternatives=playing||slow?[]:availableFields.filter(id=>id!==field).map(id=>({field:id,time:activeBatch?.field_times?.[id]?.[0]})).filter(item=>item.time);
   const queue=[...ahead.slice(0,1),...alternatives,...ahead.slice(1)];
   let cursor=0;
   const consume=async()=>{while(active&&cursor<queue.length){
    const item=queue[cursor++];
    await loadFrame(model,item.field,run,item.time!,viewport,true);
   }};
   await Promise.all([consume(),consume()]);
  })().catch(()=>{/* 预取失败由前台读取时显示，不能填充替代数据。 */});},100);
  return()=>{active=false;clearTimeout(timer);};
 },[viewport,loading,grid,index,run,valid,model,field,times.length,observationMode,playing,availableFields.join(',')]);
 useEffect(()=>{
  if(!playing||loading||!grid||!grid.meta.complete||grid.meta.run_time!==run||grid.meta.valid_time!==valid||!viewport||!run)return;
  if(index>=times.length-1){
   if(activeBatch?.state==='ready')setPlaying(false);
   else setWaiting(true);
   return;
  }
  let active=true;
  const timer=setTimeout(()=>{
   setWaiting(true);const waitStarted=performance.now();
   void loadFrame(model,field,run,times[index+1],viewport,true).then(()=>{
    if(active){playbackWait.current=performance.now()-waitStarted;setWaiting(false);setIndex(index+1);}
   }).catch(e=>{if(active)handleFrameError(e);});
  },1500);
  return()=>{active=false;clearTimeout(timer);};
 },[playing,loading,grid,index,valid,viewport,run,model,field,times.length,activeBatch?.state,handleFrameError]);
 const spec=fields[grid?.meta.field||field];
 const ticks=Array.from({length:5},(_,i)=>(spec.min+(spec.max-spec.min)*i/4)/colorScale);
 const gradient=`linear-gradient(90deg,${spec.colors.map(c=>`rgb(${c.slice(1).join(',')}) ${(c[0]-spec.min)/(spec.max-spec.min)*100}%`).join(',')})`;
 const time=formatTime(grid?.meta.valid_time);
 const displayedRun=grid?.meta.run_time||run;
 const canPlay=!!activeBatch&&times.length>=2&&!error;
 const togglePlay=()=>{if(playing){setPlaying(false);return;}if(index>=times.length-1)setIndex(0);setWaiting(false);setPlaying(true);};
 const slow=Object.values(slowNotes).find(Boolean)||'';
 const status=error||syncError||slow||(loading?'正在加载预报…':!times.length?(batch?.state==='ready'?'当前模型未提供该要素数据':'该要素正在提前缓存…'):'');

 return <div className="app-shell"><main className="weather-workspace">
  {!observationMode&&<HomeQuickSearch onLocate={handleLocateSearch} onOpenStation={onOpenStation}/>}
  {!observationMode&&<div className="home-mobile-quick" role="navigation" aria-label="快捷入口">
   <a href="#api-playground?tab=weather">查城市天气</a>
   <a href="#api-playground?tab=warnings">全国预警</a>
   <a href="#api-playground">API 调试</a>
  </div>}
  <WeatherGlobe onPoint={handlePoint} satellite={observationMode?satellite:null} onViewChange={setViewport} grid={observationMode?null:grid} animated={!observationMode&&grid?.meta.field==='wind'} highlight={!observationMode&&point?highlight:null} colorize={observationMode||!byProvince} provinceFill={observationMode?null:provinceFill} focusTarget={focusTarget} initialView={shared.center||shared.zoom?{zoom:shared.zoom??1,rotation:shared.center?[-shared.center[0],-shared.center[1],0]:[-115,-12,0]}:undefined}/>
  {!observationMode&&point&&displayedRun&&availableFields.length>0&&<PointForecast point={point} pointLabel={pointLabel} initialField={field} model={model} run={displayedRun} available={availableFields} province={province} onProvince={setProvince} compare={compare} onCompare={setCompare} onClose={()=>{setPoint(null);setPointLabel(null);setProvince(null);setCompare(false);}} onHighlight={setHighlight}/>}

  {!observationMode&&status&&<div role="status" className={`load-status home-load-status ${error||syncError?'error':''}`}>{status}</div>}
  {observationMode?<div className="satellite-modules"><SatelliteObservationPanel onTexture={setSatellite}/></div>:panelHidden?<div className="control-pill" role="group" aria-label="预报控制（已收起）">
   <button className="pill-play" aria-label={playing?'暂停预报播放':'播放预报'} disabled={!canPlay} onClick={togglePlay}>{playing?'Ⅱ':'▶'}</button>
   <span className="pill-text"><b>{model.toUpperCase()} · {spec.label}{byProvince?' · 按省':''}</b><small>{time} 北京时间</small></span>
   {grid&&<span className="pill-legend"><i style={{background:gradient}}/><small>{Number(ticks[0].toFixed(1))}–{Number(ticks[4].toFixed(1))} {spec.unit}</small></span>}
   <button className="pill-expand" aria-label="展开控制面板" onClick={()=>setPanelHidden(false)}>展开</button>
  </div>:<aside className="control-panel">
   <button className="panel-collapse" aria-label="收起控制面板" onClick={()=>setPanelHidden(true)}>收起</button>
   <div className="control-line"><span className="control-key">模式</span><div className="choice-row">{['gfs','grapes','ifs','aifs'].map(m=><button key={m} className={`choice ${model===m?'active':''}`} onClick={()=>setModel(m)}>{m.toUpperCase()}</button>)}</div></div>
   <div className="control-line"><span className="control-key">要素</span><div className="choice-row">{Object.entries(fields).filter(([id])=>availableFields.includes(id)).map(([id,item])=><button key={id} className={`choice ${field===id?'active':''}`} onClick={()=>{setField(id);setIndex(0);setPlaying(false);}}>{item.label}</button>)}</div></div>
   {grid&&<div className="control-line"><span className="control-key">层次</span><span className="choice">{grid.meta.level}{grid.meta.field==='precipitation'&&grid.meta.interval_start?`（${formatTime(grid.meta.interval_start)}—${formatTime(grid.meta.valid_time)}）`:''}</span></div>}
   <div className="run-readout">起报 {formatTime(displayedRun)} · 北京时间{batch?.state==='syncing'&&<span>缓存 {batch.pending_cached??batch.times.length}/{batch.pending_total??batch.total}</span>}{batch?.pending_state==='syncing'&&<span>更新缓存 {batch.pending_cached??0}/{batch.pending_total??0}</span>}</div>
   <div className="timeline"><button aria-label={playing?'暂停预报播放':'播放预报'} disabled={!canPlay} onClick={togglePlay}>{playing?'Ⅱ':'▶'}</button><input aria-label="预报时间" type="range" min="0" max={Math.max(0,(times.length||1)-1)} value={index} disabled={!times.length} onChange={e=>{setPlaying(false);setIndex(Number(e.target.value));}}/></div>
   <div className="timeline-labels"><span>{formatTime(times[0])}</span><span>{formatTime(times[times.length-1])}</span></div>
   <div className="panel-divider"/><div className="forecast-readout"><strong>{time}</strong><span>北京时间</span></div>
   {grid&&<div className="wind-legend"><div style={{background:gradient}}/>{ticks.map((n,i)=><span key={n} style={{position:'absolute',left:`${i*25}%`,transform:i===0?undefined:i===4?'translateX(-100%)':'translateX(-50%)'}}>{n}{i===4?` ${spec.unit}`:''}</span>)}</div>}
   {/* 各省对比：按省填色与全国排行是同一件事，一个入口打开、一个 × 关闭，关闭即回到格点画面。 */}
   {!byProvince&&<button className="province-entry" onClick={()=>setByProvince(true)}><b>各省对比</b><span>按省平均填色 · 全国排行</span></button>}
   {byProvince&&<div className="rank-card"><div className="rank-head"><span>各省对比 · 省平均{spec.label}</span><div className="choice-row">{([['high','最高'],['low','最低']] as const).map(([value,label])=><button key={value} className={`choice ${rankOrder===value?'active':''}`} aria-pressed={rankOrder===value} onClick={()=>setRankOrder(value)}>{label}</button>)}<button className="rank-close" aria-label="关闭各省对比" onClick={()=>setByProvince(false)}>×</button></div></div>
    {provinceError?<p className="rank-note">{provinceError}</p>:!ranking.length?<p className="rank-note">正在读取省平均…</p>:<ol>{ranking.map((item,i)=><li key={item.code}><button onClick={()=>{setPointLabel(null);setPoint(item.label);setProvince(item.code);setFocusTarget({lon:item.label[0],lat:item.label[1],seq:Date.now()});}}><b>{i+1}</b><span>{item.name}</span><em>{item.value.toFixed(field==='precipitation'?2:1)} {spec.unit}</em></button></li>)}</ol>}
    {/* GFS 温湿为 1000hPa，青藏高原等地该层在地面以下，数值为外推，排行最易误读。 */}
    {model==='gfs'&&['temperature','humidity'].includes(field)&&<p className="rank-note warn">GFS 为 1000hPa 层，高原省份为外推值，排行仅供参考</p>}</div>}
   {/* 分享链接改为手动复制地址栏（页面状态仍实时写入地址栏）；复制按钮与导出动图在国内网络较慢时暂不提供。 */}
   {shareNote&&<p className="share-note" role="status">{shareNote}</p>}

 </aside>}<div className="data-credit" title="地球全局视图使用轻量可视化切片网格，单点预报与 API 返回 0.125°–0.25° 高分辨率原始网格"><span className="data-credit-portals"><a href="/power-forecast/">功率预测</a> · <a href="/spot-price/">29省现货电价</a> · <a href="/vpp-storage/">储能套利</a> · <a href="/trading-briefing/">交易晨报</a> · <a href="/weather-api/">气象API</a></span><span className="data-credit-sep"> | </span>{observationMode?'JMA · Himawari-9':`Open-Meteo S3 · 球面 ${grid?.meta.dx ?? (model==='grapes'?0.25:0.5)}°（单点/API 为原始高分辨）`} / <a href="https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9" target="_blank" rel="noreferrer">{ESRI_CREDIT}</a> · <a href="https://docs.gmt-china.org/latest/dataset/CN-border/" target="_blank" rel="noreferrer">省界：GMT / 全国地理信息资源目录服务系统</a></div>
 </main></div>;
}

type PageMode='home'|'api-playground'|'api-docs'|'api-ai'|'observation'|'outlook'|'station'|'grid-map'|'price'|'vpp'|'admin';

export default function App(){
 const getMode=():PageMode=>{
  const h=location.hash.split('?')[0];
  if(h==='#admin')return 'admin';
  if(h==='#api-playground'||h==='#api')return 'api-playground';
  if(h==='#api-docs')return 'api-docs';
  if(h==='#api-ai'||h==='#api-keys')return 'api-ai';
  if(h==='#outlook')return 'outlook';
  if(h==='#grid-map')return 'grid-map';
  if(h==='#price')return 'price';
  if(h==='#vpp')return 'vpp';
  if(h==='#station')return 'station';
  if(h==='#observation')return 'observation';
  return 'home';
 };
 const [forecastFocus,setForecastFocus]=useState<ForecastFocus>();
 const [mode,setMode]=useState<PageMode>(getMode),[homeKey,setHomeKey]=useState(0);
 const [lastApi,setLastApi]=useState<'api-playground'|'api-docs'|'api-ai'>(()=>{const m=getMode();return m==='api-docs'||m==='api-ai'?m:'api-playground';});
 const [lastPower,setLastPower]=useState<'outlook'|'station'>(()=>getMode()==='station'?'station':'outlook');
 const [lastTrading,setLastTrading]=useState<'grid-map'|'price'|'vpp'>(()=>{const m=getMode();return m==='price'||m==='vpp'?m:'grid-map';});
 // 全站登录态：undefined 表示检测中，null 表示未登录，string 表示已登录邮箱。
 const [userEmail,setUserEmail]=useState<string|null|undefined>(undefined);
 const [isAdmin,setIsAdmin]=useState(false);
 const [authOpen,setAuthOpen]=useState(false);
 const [authMode,setAuthMode]=useState<'login'|'register'>('login');
 const [openMenu,setOpenMenu]=useState<string|null>(null);
 const [suppressedMenu,setSuppressedMenu]=useState<string|null>(null);
 const [mobileNavOpen,setMobileNavOpen]=useState(false);
 useEffect(()=>{
  if(!openMenu)return;
  const close=(e:MouseEvent)=>{if(!(e.target as HTMLElement)?.closest('.nav-group'))setOpenMenu(null);};
  document.addEventListener('click',close);
  return()=>document.removeEventListener('click',close);
 },[openMenu]);
 useEffect(()=>{
  if(!mobileNavOpen)return;
  const onKey=(e:KeyboardEvent)=>{if(e.key==='Escape')setMobileNavOpen(false);};
  document.addEventListener('keydown',onKey);
  return()=>document.removeEventListener('keydown',onKey);
 },[mobileNavOpen]);
 useEffect(()=>{
  const abort=new AbortController();
  fetchJson<{authenticated?:boolean;email?:string|null;is_admin?:boolean}>('/api/auth/session',{signal:abort.signal,retries:1})
   .then(v=>{
    if(v.authenticated&&v.email){setUserEmail(v.email);setIsAdmin(Boolean(v.is_admin));}
    else{setUserEmail(null);setIsAdmin(false);}
   })
   .catch(()=>{if(!abort.signal.aborted){setUserEmail(null);setIsAdmin(false);}});
  return()=>abort.abort();
 },[]);
 // 动态同步页面标题与 SEO 描述，提升浏览器标签辨识度与搜索引擎收录效果。
 useEffect(()=>{
  const metaMap:Record<PageMode,[string,string]>={
   home:['晴川观象 — 新能源功率预测 · 29 省电力现货电价与交易 · 免费天气与数值预报 API','晴川观象融合新能源风光功率预测（17,842 场站 + 25,145 条数据集）、29 省电力现货日前/实时出清电价查询、每日盘前交易晨报、虚拟电厂与独立储能套利测算，以及免费中国 3,577 城天气与 ECMWF/GFS/GRAPES/ERA5 开放 API。'],
   'api-playground':['气象 API 在线调试 — 城市天气 · 全国预警 · 多模型数值预报 · ERA5 · 晴川观象','免登录在线调试中国 3,577 城天气、全国实时气象预警、ECMWF IFS/AIFS/GFS/GRAPES 数值预报曲线、51 成员集合预报与 ERA5 历史实况。'],
   'api-ai':['AI 接入（qc-meteo CLI · SKILL.md · Remote MCP）— 晴川观象','一句话给 Claude Code、Cursor、OpenClaw、Antigravity、Dify 接入免费中国天气、实时预警与 ECMWF 数值预报。'],
   'api-docs':['开放平台开发文档 — 晴川观象免费气象 API','晴川观象气象开放平台 REST API、CLI 与 Remote MCP 完整接入文档与参数参考。'],
   observation:['葵花-9 号地球同步卫星实况云图 — 晴川观象','实时查看东亚与中国区域葵花-9 卫星真彩色与红外增强云图。'],
   outlook:['全国新能源功率态势与多模型爬坡预警 — 晴川观象','聚合全国风电光伏场站多模型出力预测、区域贡献排名与爬坡预警。'],
   station:['单站多模型风光功率预测 — 晴川观象','支持全国风电光伏场站 ECMWF/GFS/GRAPES 未来 7 天与近 14 天功率预测对比。'],
   'grid-map':['电力全景图 · 全国电力供需与风光消纳推演 — 晴川观象','逐小时查看电力流向、输电瓶颈、风光消纳和现货电价预测，联动场站、气象和流域水情。'],
   price:['中国省级电力现货日前与实时出清电价 — 晴川观象','按日留存并可视化展示多省电力现货日前与实时出清电价曲线。'],
   vpp:['虚拟电厂与独立储能现货套利收益测算 — 晴川观象','基于真实电力现货电价曲线测算独立储能充放电策略、容量电价与回本周期。'],
   admin:['运营后台 — 晴川观象','晴川观象站点访问流量、用户管理与 API 调用监控后台。'],
  };
  const [title,desc]=metaMap[mode];
  document.title=title;
  const el=document.querySelector('meta[name="description"]');
  if(el)el.setAttribute('content',desc);
 },[mode]);
 // 无阻塞轻量访问埋点（仅记录模块 PV/UV 与首次来源归因，不采集后台页面）。
 useEffect(()=>{
  if(mode==='admin')return;
  const attr=recordPageAttribution(mode);
  const body=JSON.stringify({page:mode,referrer:attr.referrer,source:attr.source,screen_width:window.innerWidth});
  try{
   if(navigator.sendBeacon){
    navigator.sendBeacon('/api/analytics/pv',new Blob([body],{type:'text/plain;charset=UTF-8'}));
   }else{
    void fetch('/api/analytics/pv',{method:'POST',body,keepalive:true}).catch(()=>{});
   }
  }catch{/* 忽略埋点异常 */}
 },[mode]);
 const openAuth=useCallback((nextMode:'login'|'register'='login')=>{setAuthMode(nextMode);setAuthOpen(true);},[]);
 const handleAuthExpired=useCallback(()=>{
  setUserEmail(null);
  setIsAdmin(false);
  window.dispatchEvent(new Event('qc:logout'));
 },[]);
 const handleLogout=async()=>{
  await fetch('/api/auth/logout',{method:'POST'}).catch(()=>{});
  setUserEmail(null);
  setIsAdmin(false);
  window.dispatchEvent(new Event('qc:logout'));
 };
 const navigate=(next:PageMode,fromGroup?:string,forecast?:ForecastFocus)=>{
  setForecastFocus(forecast);
  if(next==='api-playground'||next==='api-docs'||next==='api-ai')setLastApi(next);
  if(next==='outlook'||next==='station')setLastPower(next);
  if(next==='grid-map'||next==='price'||next==='vpp')setLastTrading(next);
  setOpenMenu(null);
  setMobileNavOpen(false);
  if(fromGroup)setSuppressedMenu(fromGroup);
  location.hash=next==='home'?'':next;
  setMode(next);
 };
 const jumpToStation=(stationId:string)=>{
  try{sessionStorage.setItem('qc_jump_station_id',stationId);}catch{/* ignore */}
  navigate('station');
 };
 // 页面自身用 replaceState 写分享链接，不触发 hashchange；收到的 #home? 变化来自粘贴或前进后退，重新挂载首页以读取链接。
 useEffect(()=>{const changed=()=>{if(location.hash.startsWith('#home?'))setHomeKey(k=>k+1);const next=getMode();if(next==='api-playground'||next==='api-docs'||next==='api-ai')setLastApi(next);if(next==='outlook'||next==='station')setLastPower(next);if(next==='grid-map'||next==='price'||next==='vpp')setLastTrading(next);setMobileNavOpen(false);setOpenMenu(null);setMode(next);};addEventListener('hashchange',changed);return()=>removeEventListener('hashchange',changed);},[]);
 const isApi=mode==='api-playground'||mode==='api-docs'||mode==='api-ai';
 const isPower=mode==='outlook'||mode==='station';
 const isTrading=mode==='grid-map'||mode==='price'||mode==='vpp';
 const isGlobe=mode==='home'||mode==='observation';
 const isGridMap=mode==='grid-map';
 const apiTab:OpenApiTab=mode==='api-docs'?'docs':mode==='api-ai'?'ai':'playground';
 type NavEntry={id:string;title:string;active:boolean;onClick:()=>void;children?:{id:PageMode;title:string}[];portalLinks?:{href:string;title:string}[]};
 const navItems:NavEntry[]=[
  {id:'home',title:'首页',active:mode==='home',onClick:()=>navigate('home')},
  {id:'api',title:'气象 API',active:isApi,onClick:()=>navigate(lastApi,'api'),children:[
   {id:'api-playground',title:'在线调试'},
   {id:'api-ai',title:'AI 接入'},
   {id:'api-docs',title:'开发文档'},
  ],portalLinks:[
   {href:'/weather-api/',title:'城市天气 API 专题'},
   {href:'/warnings/',title:'全国预警 API 专题'},
   {href:'/nwp-api/',title:'数值预报 / ERA5'},
   {href:'/ai-skill/',title:'AI Skill / MCP'},
  ]},
  {id:'observation',title:'葵花卫星',active:mode==='observation',onClick:()=>navigate('observation')},
  {id:'power',title:'功率预测',active:isPower,onClick:()=>navigate(lastPower,'power'),children:[
   {id:'outlook',title:'新能源态势'},
   {id:'station',title:'站点预测'},
  ],portalLinks:[
   {href:'/power-forecast/',title:'功率预测专题与 API'},
  ]},
  {id:'trading',title:'电力交易',active:isTrading,onClick:()=>navigate(lastTrading,'trading'),children:[
   {id:'grid-map',title:'电力全景图'},
   {id:'price',title:'现货电价'},
   {id:'vpp',title:'虚拟电厂'},
  ],portalLinks:[
   {href:'/spot-price/',title:'29 省现货电价专栏'},
   {href:'/trading-briefing/',title:'每日盘前交易晨报'},
   {href:'/vpp-storage/',title:'独立储能套利排行'},
  ]},
 ];
 const activePageLabel:Record<PageMode,string>={
  home:'全球态势',
  'api-playground':'在线调试',
  'api-ai':'AI 接入',
  'api-docs':'开发文档',
  observation:'葵花卫星',
  outlook:'新能源态势',
  station:'站点预测',
  'grid-map':'电力全景图',
  price:'现货电价',
  vpp:'虚拟电厂',
  admin:'运营后台',
 };
 return <>
  <header className={`topbar ${isGlobe?'topbar-overlay':'topbar-solid'}`}>
   <button className="brand-name" onClick={()=>navigate('home')} aria-label="返回首页">
    <svg className="brand-mark" viewBox="0 0 24 24" aria-hidden="true">
     <rect x="2" y="2" width="20" height="20" rx="6" fill="#165DFF"/>
     <path d="M6.5 14.5c2.2-4.2 5.2-5.8 11-5.8-1.8 4.4-4.8 7-11 5.8Z" fill="#fff"/>
     <circle cx="15.8" cy="15.2" r="2.1" fill="#94BFFF"/>
    </svg>
    <span>晴川观象</span>
   </button>
   {!isGridMap&&<span className="mobile-current-page" aria-hidden="true">{activePageLabel[mode]}</span>}
   <nav aria-label="主导航">
    {navItems.map(item=>{
     if(!item.children){
      return <button key={item.id} className={`nav-item ${item.active?'nav-item-active':''}`} aria-current={item.active?'page':undefined} onClick={item.onClick}>{item.title}</button>;
     }
     const activeSub=item.children.find(c=>c.id===mode);
     const isOpen=openMenu===item.id;
     const isSuppressed=suppressedMenu===item.id;
     return (
      <div key={item.id} className={`nav-group ${isOpen?'open':''} ${isSuppressed?'suppressed':''}`} onMouseLeave={()=>{if(suppressedMenu===item.id)setSuppressedMenu(null);}}>
       <button
        className={`nav-item ${item.active?'nav-item-active':''}`}
        aria-current={item.active?'page':undefined}
        aria-expanded={isOpen}
        onClick={()=>{
         // 触屏点击展开或收起子菜单；桌面端直接进入该模块并收起下拉
         if(window.matchMedia('(max-width: 740px), (hover: none)').matches){
          setOpenMenu(prev=>prev===item.id?null:item.id);
         }else{
          item.onClick();
         }
        }}
       >
        <span>{item.title}</span>
        {activeSub&&<span className="nav-sub-label">· {activeSub.title}</span>}
        <svg className="nav-caret" viewBox="0 0 12 12" fill="none" aria-hidden="true">
         <path d="M3 4.5L6 7.5L9 4.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"/>
        </svg>
       </button>
       <div className="nav-dropdown" role="menu">
        {item.children.map(sub=>(
         <button key={sub.id} role="menuitem" className={`nav-dropdown-item ${mode===sub.id?'active':''}`} onClick={()=>navigate(sub.id,item.id)}>
          <span>{sub.title}</span>
         </button>
        ))}
        {item.portalLinks&&item.portalLinks.length>0&&<>
         <div className="nav-dropdown-sep" role="separator"/>
         {item.portalLinks.map(pl=>(
          <a key={pl.href} role="menuitem" className="nav-dropdown-item nav-dropdown-portal" href={pl.href}>
           <span>{pl.title}</span>
          </a>
         ))}
        </>}
       </div>
      </div>
     );
    })}
   </nav>
   <div className="topbar-auth">
    {userEmail?<div className="topbar-user">
     {isAdmin&&<button className={`topbar-admin-btn ${mode==='admin'?'active':''}`} onClick={()=>navigate('admin')}>后台</button>}
     <span className="topbar-avatar" aria-hidden="true">{userEmail.slice(0,1).toUpperCase()}</span>
     <span className="topbar-email" title={userEmail}>{userEmail}</span>
     <button className="topbar-logout" onClick={handleLogout}>退出</button>
    </div>:userEmail===null&&<button className="topbar-login" onClick={()=>openAuth('login')}>登录</button>}
    <button
     type="button"
     className={`mobile-menu-toggle ${mobileNavOpen?'open':''}`}
     aria-label={mobileNavOpen?'关闭导航菜单':'打开导航菜单'}
     aria-expanded={mobileNavOpen}
     onClick={()=>setMobileNavOpen(v=>!v)}
    >
     {mobileNavOpen?<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M5 5l10 10M15 5L5 15" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg>:<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M3.5 5.5h13M3.5 10h13M3.5 14.5h13" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/></svg>}
    </button>
   </div>
  </header>
  {mobileNavOpen&&<>
   <div className="mobile-nav-backdrop" onClick={()=>setMobileNavOpen(false)} aria-hidden="true"/>
   <nav className="mobile-nav-drawer" aria-label="移动端导航菜单">
    {navItems.map(item=>(
     <div key={item.id} className="mobile-nav-section">
      {item.children?<>
       <div className="mobile-nav-group-title">{item.title}</div>
       <div className="mobile-nav-links">
        {item.children.map(sub=><button key={sub.id} type="button" className={`mobile-nav-link ${mode===sub.id?'active':''}`} onClick={()=>navigate(sub.id)}>{sub.title}</button>)}
       </div>
      </>:<button type="button" className={`mobile-nav-link single ${item.active?'active':''}`} onClick={item.onClick}>{item.title}</button>}
     </div>
    ))}
   </nav>
  </>}
  {isGlobe?<ErrorBoundary scope="page" resetKey={mode}><WeatherApp key={homeKey} observationMode={mode==='observation'} onOpenStation={jumpToStation}/></ErrorBoundary>:isGridMap?<ErrorBoundary scope="page" resetKey={mode}><Suspense fallback={<div className="module-loading" style={{minHeight:'100dvh',justifyContent:'center'}}><span/>正在加载电力全景图…</div>}>
   <EnergyPanoramaPage onOpenStation={jumpToStation} onOpenPrice={focus=>navigate('price',undefined,focus)} onOpenVpp={()=>navigate('vpp')} onOpenOutlook={()=>navigate('outlook')}/>
  </Suspense></ErrorBoundary>:<div className="page-body">
   <ErrorBoundary scope="page" resetKey={mode}>
    <Suspense fallback={<div className="module-loading"><span/>正在加载页面…</div>}>
     {mode==='admin'?<AdminPage email={userEmail} isAdmin={isAdmin} onRequireLogin={()=>openAuth('login')} onBackHome={()=>navigate('home')}/>:isApi?<OpenApiPage tab={apiTab} email={userEmail} onNavigateTab={t=>navigate(`api-${t}` as PageMode)} onRequireLogin={()=>openAuth('login')} onAuthExpired={handleAuthExpired}/>:mode==='vpp'?<VppPage email={userEmail} onRequireLogin={()=>openAuth('login')} onRequireRegister={()=>openAuth('register')} onAuthExpired={handleAuthExpired}/>:mode==='price'?<PricePage forecastFocus={forecastFocus}/>:mode==='outlook'?<PowerOutlook onOpenStation={jumpToStation} email={userEmail} onRequireLogin={()=>openAuth('login')} onAuthExpired={handleAuthExpired}/>:<StationForecast email={userEmail} onRequireLogin={()=>openAuth('login')} onAuthExpired={handleAuthExpired}/>}
    </Suspense>
   </ErrorBoundary>
   {mode!=='admin'&&<footer className="site-seo-footer" aria-label="专题与数据目录">
    <div className="site-seo-footer-inner">
     <span>© 晴川观象 · 气象 × 新能源功率预测 × 电力现货交易</span>
     <nav className="site-seo-footer-links" aria-label="专题专栏链接">
      <a href="/power-forecast/">新能源功率预测</a>
      <a href="/spot-price/">29 省现货电价</a>
      <a href="/vpp-storage/">虚拟电厂与储能</a>
      <a href="/trading-briefing/">盘前交易晨报</a>
      <a href="/weather-api/">城市天气 API</a>
      <a href="/warnings/">气象预警 API</a>
      <a href="/nwp-api/">数值预报 / ERA5</a>
      <a href="/ai-skill/">AI Skill / MCP</a>
      <a href="/spot-price/shanxi/">山西电价</a>
      <a href="/spot-price/shandong/">山东电价</a>
      <a href="/spot-price/jiangsu/">江苏电价</a>
      <a href="/spot-price/guangdong/">广东电价</a>
      <a href="/spot-price/gansu/">甘肃电价</a>
     </nav>
    </div>
   </footer>}
  </div>}
  {mode!=='admin'&&<FeedbackWidget page={mode} email={userEmail} globeOffset={isGlobe} onRequireLogin={()=>openAuth('login')} onRequireRegister={()=>openAuth('register')} onAuthExpired={handleAuthExpired}/>}
  <AuthModal open={authOpen} initialMode={authMode} onClose={()=>setAuthOpen(false)} onSuccess={(em,adm)=>{setUserEmail(em);setIsAdmin(Boolean(adm));}}/>
 </>;
}
