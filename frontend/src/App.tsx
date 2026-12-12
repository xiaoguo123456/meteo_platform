import StationForecast from './StationForecast';
import {SatelliteObservationPanel, warmSatellite} from './SatellitePanel';
import type {EarthTexture} from './basemap';
import { lazy, Suspense, useCallback, useEffect, useMemo, useState, useRef } from 'react';
import PointForecast, { type ProvinceOutline } from './PointForecast';
import PricePage from './PricePage';
import VppPage from './VppPage';
import OpenApiPage, { type OpenApiTab } from './OpenApiPage';
import AuthModal from './AuthModal';
import WeatherGlobe from './WeatherGlobe';
import type { ProvinceShapes } from './WeatherGlobe';
import { ESRI_CREDIT } from './basemap';
import { cancelPendingFrames, ForecastRunExpiredError, loadFrame, slowLink } from './frameLoader';
import type { Viewport } from './viewTiles';
import { buildShare, nearestTime, parseShare } from './share';
import { fetchJson, isNetworkSlow } from './net';
import { fieldColor, fields, type Grid } from './windMath';
// 新能源页带地图库（约 1 MB），单独打包，进入该页时才下载。
const PowerOutlook=lazy(()=>import('./PowerOutlook'));

type Batch={model:string;run_time:string|null;times:string[];field_times?:Record<string,string[]>;total:number;state:string;error:string|null;pending_run_time?:string|null;pending_cached?:number;pending_total?:number;pending_state?:string;pending_error?:string|null};
const formatTime=(iso:string|null|undefined)=>iso?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso)).replace(/\//g,'-'):'—';
function WeatherApp({observationMode}:{observationMode:boolean}) {
 const playbackWait=useRef(0);
 const batchRef=useRef<Batch|null>(null),refreshBatch=useRef<()=>Promise<void>>(async()=>{});
 const failedFrame=useRef(false),refreshedRun=useRef<string|null>(null);
 const [frameRevision,setFrameRevision]=useState(0);
 const [satellite,setSatellite]=useState<EarthTexture|null>(null);
 // 分享链接只在打开页面时读取一次；之后页面状态实时写回地址栏。
 const shared=useRef(parseShare(location.hash,Object.keys(fields))).current;
 const pendingTime=useRef(shared.time),[shareNote,setShareNote]=useState('');
 const [point,setPoint]=useState<[number,number]|null>(shared.point??null),[highlight,setHighlight]=useState<ProvinceOutline|null>(null),[province,setProvince]=useState<string|null>(shared.province??null),[compare,setCompare]=useState(!!shared.compare);
 // 按省填色：格点色块换成省平均填色，并列出全国排行。
 const [byProvince,setByProvince]=useState(!!shared.byProvince),[shapes,setShapes]=useState<ProvinceShapes|null>(null),[rankOrder,setRankOrder]=useState<'high'|'low'>('high');
 const [provinceValues,setProvinceValues]=useState<{field:string;valid:string;values:Record<string,number[]>}|null>(null),[provinceError,setProvinceError]=useState('');
 // 控制面板可收起，截图时不遮挡地球；只是本机偏好，记在浏览器里。
 // 点击时直接写入，不依赖渲染后的副作用，紧接着刷新或跳转也不会丢。
 const [panelHidden,setPanelHiddenState]=useState(()=>{try{return localStorage.getItem('home-panel-hidden')==='1';}catch{return false;}});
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
  void poll();const timer=setInterval(()=>void poll(),10000);
  return()=>{active=false;request?.abort();clearInterval(timer);};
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
 const handlePoint=(p:[number,number])=>{
  if(observationMode)return;
  if(!byProvince){setPoint(p);return;}
  fetchJson<{code:string}|null>(`/api/provinces/locate?longitude=${p[0]}&latitude=${p[1]}`).then(value=>{setPoint(p);setProvince(value?.code??null);}).catch(()=>setPoint(p));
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
  <WeatherGlobe onPoint={handlePoint} satellite={observationMode?satellite:null} onViewChange={setViewport} grid={observationMode?null:grid} animated={!observationMode&&grid?.meta.field==='wind'} highlight={!observationMode&&point?highlight:null} colorize={observationMode||!byProvince} provinceFill={observationMode?null:provinceFill} initialView={shared.center||shared.zoom?{zoom:shared.zoom??1,rotation:shared.center?[-shared.center[0],-shared.center[1],0]:[-115,-12,0]}:undefined}/>
  {!observationMode&&point&&displayedRun&&availableFields.length>0&&<PointForecast point={point} model={model} run={displayedRun} available={availableFields} province={province} onProvince={setProvince} compare={compare} onCompare={setCompare} onClose={()=>{setPoint(null);setProvince(null);setCompare(false);}} onHighlight={setHighlight}/>}

  {!observationMode&&status&&<div role="status" className={`load-status ${error||syncError?'error':''}`}>{status}</div>}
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
    {provinceError?<p className="rank-note">{provinceError}</p>:!ranking.length?<p className="rank-note">正在读取省平均…</p>:<ol>{ranking.map((item,i)=><li key={item.code}><button onClick={()=>{setPoint(item.label);setProvince(item.code);}}><b>{i+1}</b><span>{item.name}</span><em>{item.value.toFixed(field==='precipitation'?2:1)} {spec.unit}</em></button></li>)}</ol>}
    {/* GFS 温湿为 1000hPa，青藏高原等地该层在地面以下，数值为外推，排行最易误读。 */}
    {model==='gfs'&&['temperature','humidity'].includes(field)&&<p className="rank-note warn">GFS 为 1000hPa 层，高原省份为外推值，排行仅供参考</p>}</div>}
   {/* 分享链接改为手动复制地址栏（页面状态仍实时写入地址栏）；复制按钮与导出动图在国内网络较慢时暂不提供。 */}
   {shareNote&&<p className="share-note" role="status">{shareNote}</p>}

 </aside>}<div className="data-credit">{observationMode?'JMA · Himawari-9':`Open-Meteo S3 · ${grid?.meta.dx ?? (model==='grapes'?0.125:0.25)}°`} / <a href="https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9" target="_blank" rel="noreferrer">{ESRI_CREDIT}</a> · <a href="https://docs.gmt-china.org/latest/dataset/CN-border/" target="_blank" rel="noreferrer">省界：GMT / 全国地理信息资源目录服务系统</a></div>
 </main></div>;
}

type PageMode='home'|'api-playground'|'api-keys'|'api-docs'|'api-ai'|'observation'|'outlook'|'station'|'price'|'vpp';

export default function App(){
 const getMode=():PageMode=>{
  const h=location.hash;
  if(h==='#api-playground'||h==='#api')return 'api-playground';
  if(h==='#api-keys')return 'api-keys';
  if(h==='#api-docs')return 'api-docs';
  if(h==='#api-ai')return 'api-ai';
  if(h==='#outlook')return 'outlook';
  if(h==='#price')return 'price';
  if(h==='#vpp')return 'vpp';
  if(h==='#station')return 'station';
  if(h==='#observation')return 'observation';
  return 'home';
 };
 const [mode,setMode]=useState<PageMode>(getMode),[homeKey,setHomeKey]=useState(0);
 const [lastApi,setLastApi]=useState<'api-playground'|'api-keys'|'api-docs'|'api-ai'>(()=>{const m=getMode();return m.startsWith('api-')?(m as 'api-playground'|'api-keys'|'api-docs'|'api-ai'):'api-playground';});
 const [lastPower,setLastPower]=useState<'outlook'|'station'>(()=>getMode()==='station'?'station':'outlook');
 const [lastTrading,setLastTrading]=useState<'price'|'vpp'>(()=>getMode()==='vpp'?'vpp':'price');
 // 全站登录态：undefined 表示检测中，null 表示未登录，string 表示已登录邮箱。
 const [userEmail,setUserEmail]=useState<string|null|undefined>(undefined);
 const [authOpen,setAuthOpen]=useState(false);
 const [authMode,setAuthMode]=useState<'login'|'register'>('login');
 useEffect(()=>{
  const abort=new AbortController();
  fetchJson<{email:string}>('/api/auth/me',{signal:abort.signal,retries:1})
   .then(v=>setUserEmail(v.email))
   .catch(()=>{if(!abort.signal.aborted)setUserEmail(null);});
  return()=>abort.abort();
 },[]);
 const openAuth=(nextMode:'login'|'register'='login')=>{setAuthMode(nextMode);setAuthOpen(true);};
 const handleLogout=async()=>{
  await fetch('/api/auth/logout',{method:'POST'}).catch(()=>{});
  setUserEmail(null);
 };
 const navigate=(next:PageMode)=>{
  if(next==='api-playground'||next==='api-keys'||next==='api-docs'||next==='api-ai')setLastApi(next);
  if(next==='outlook'||next==='station')setLastPower(next);
  if(next==='price'||next==='vpp')setLastTrading(next);
  location.hash=next==='home'?'':next;
  setMode(next);
 };
 // 页面自身用 replaceState 写分享链接，不触发 hashchange；收到的 #home? 变化来自粘贴或前进后退，重新挂载首页以读取链接。
 useEffect(()=>{const changed=()=>{if(location.hash.startsWith('#home?'))setHomeKey(k=>k+1);const next=getMode();if(next==='api-playground'||next==='api-keys'||next==='api-docs'||next==='api-ai')setLastApi(next);if(next==='outlook'||next==='station')setLastPower(next);if(next==='price'||next==='vpp')setLastTrading(next);setMode(next);};addEventListener('hashchange',changed);return()=>removeEventListener('hashchange',changed);},[]);
 // 窄屏导航横向滚动，当前栏目要滚进可视范围。
 useEffect(()=>{document.querySelector('.topbar .nav-item-active')?.scrollIntoView({block:'nearest',inline:'nearest'});},[mode]);
 const isApi=mode==='api-playground'||mode==='api-keys'||mode==='api-docs'||mode==='api-ai';
 const isPower=mode==='outlook'||mode==='station';
 const isTrading=mode==='price'||mode==='vpp';
 const isGlobe=mode==='home'||mode==='observation';
 const apiTab:OpenApiTab=mode==='api-keys'?'keys':mode==='api-docs'?'docs':mode==='api-ai'?'ai':'playground';
 const navItems:[string,string,boolean,()=>void][]=[
  ['home','首页',mode==='home',()=>navigate('home')],
  ['api','气象 API',isApi,()=>navigate(lastApi)],
  ['observation','葵花卫星',mode==='observation',()=>navigate('observation')],
  ['power','功率预测',isPower,()=>navigate(lastPower)],
  ['trading','电力交易',isTrading,()=>navigate(lastTrading)],
 ];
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
   <nav aria-label="主导航">
    {navItems.map(([id,title,active,onClick])=><button key={id} className={`nav-item ${active?'nav-item-active':''}`} aria-current={active?'page':undefined} onClick={onClick}>{title}</button>)}
   </nav>
   <div className="topbar-auth">
    {userEmail?<div className="topbar-user">
     <span className="topbar-avatar" aria-hidden="true">{userEmail.slice(0,1).toUpperCase()}</span>
     <span className="topbar-email" title={userEmail}>{userEmail}</span>
     <button className="topbar-logout" onClick={handleLogout}>退出</button>
    </div>:userEmail===null&&<button className="topbar-login" onClick={()=>openAuth('login')}>登录</button>}
   </div>
  </header>
  {isApi&&<div className="module-subnav" role="navigation" aria-label="气象 API 子模块">
   <div className="module-subnav-inner">
    <div className="arco-segmented" role="tablist" aria-label="气象 API 视图切换">
     <button role="tab" aria-selected={mode==='api-playground'} className={mode==='api-playground'?'active':''} onClick={()=>navigate('api-playground')}>在线调试</button>
     <button role="tab" aria-selected={mode==='api-keys'} className={mode==='api-keys'?'active':''} onClick={()=>navigate('api-keys')}>API 密钥与用量</button>
     <button role="tab" aria-selected={mode==='api-docs'} className={mode==='api-docs'?'active':''} onClick={()=>navigate('api-docs')}>开发文档</button>
     <button role="tab" aria-selected={mode==='api-ai'} className={mode==='api-ai'?'active':''} onClick={()=>navigate('api-ai')}>AI 接入</button>
    </div>
    <span className="module-subnav-hint">{mode==='api-playground'?'输入经纬度实时拉取自部署 Open-Meteo 曲线并生成调用代码':mode==='api-keys'?'管理个人 API Token、配额统计与近期调用日志':mode==='api-docs'?'100% 兼容 Open-Meteo 协议的参数与接口参考':'通过 Remote MCP 或 qc-meteo CLI + SKILL.md 接入 AI 助手'}</span>
   </div>
  </div>}
  {isPower&&<div className="module-subnav" role="navigation" aria-label="功率预测子模块">
   <div className="module-subnav-inner">
    <div className="arco-segmented" role="tablist" aria-label="功率预测视图切换">
     <button role="tab" aria-selected={mode==='outlook'} className={mode==='outlook'?'active':''} onClick={()=>navigate('outlook')}>新能源态势</button>
     <button role="tab" aria-selected={mode==='station'} className={mode==='station'?'active':''} onClick={()=>navigate('station')}>站点预测</button>
    </div>
    <span className="module-subnav-hint">{mode==='outlook'?'全国风光出力全景监测与爬坡预警':'单站多模型功率与气象要素逐时预测'}</span>
   </div>
  </div>}
  {isTrading&&<div className="module-subnav" role="navigation" aria-label="电力交易子模块">
   <div className="module-subnav-inner">
    <div className="arco-segmented" role="tablist" aria-label="电力交易视图切换">
     <button role="tab" aria-selected={mode==='price'} className={mode==='price'?'active':''} onClick={()=>navigate('price')}>现货电价</button>
     <button role="tab" aria-selected={mode==='vpp'} className={mode==='vpp'?'active':''} onClick={()=>navigate('vpp')}>虚拟电厂</button>
    </div>
    <span className="module-subnav-hint">{mode==='price'?'各省日前 / 实时出清电价分时曲线与日均价':'储能套利策略回测与预测模型收益对比'}</span>
   </div>
  </div>}
  {isApi?<OpenApiPage tab={apiTab} email={userEmail} onNavigateTab={t=>navigate(`api-${t}` as PageMode)} onRequireLogin={()=>openAuth('login')} onRequireRegister={()=>openAuth('register')} onAuthExpired={()=>setUserEmail(null)}/>:mode==='vpp'?<VppPage email={userEmail} onRequireLogin={()=>openAuth('login')} onRequireRegister={()=>openAuth('register')} onAuthExpired={()=>setUserEmail(null)}/>:mode==='price'?<PricePage/>:mode==='outlook'?<Suspense fallback={<div className="module-loading"><span/>正在加载新能源态势…</div>}><PowerOutlook/></Suspense>:mode==='station'?<StationForecast/>:<WeatherApp key={homeKey} observationMode={mode==='observation'}/>}
  <AuthModal open={authOpen} initialMode={authMode} onClose={()=>setAuthOpen(false)} onSuccess={setUserEmail}/>
 </>;
}
