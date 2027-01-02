import {useEffect,useRef,useState} from 'react';
import {fields} from './windMath';
import ModelCompare from './ModelCompare';
import CustomSelect from './CustomSelect';
import NowcastBarChart, { type NowcastPointPayload } from './NowcastBarChart';
import CompositeMeteogram, { type CompositeSeries } from './CompositeMeteogram';
import { fetchJson } from './net';
type Point={time:string;value:number|null;min?:number|null;max?:number|null;direction?:number|null};
type Forecast={level:string;run_time:string;points:Point[];grid_longitude?:number;grid_latitude?:number;name?:string;cells?:number;nearest?:boolean;resolution?:number};
type Province={code:string;name:string};
export type ProvinceOutline={type:'Feature';properties:Province;geometry:unknown};
const CORE_COMPOSITE_FIELDS=['temperature','wind','precipitation','pressure'] as const;
const COMPOSITE_FIELD_COLORS:Record<string,string>={temperature:'#F53F3F',wind:'#0FC6C2',precipitation:'#165DFF',pressure:'#4E5969'};
const time=(s:string)=>new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',hour12:false}).format(new Date(s));
// 直辖市称"全市"，自治区、特别行政区称"全区"，其余称"全省"。
const scopeLabel=(name:string)=>name.endsWith('市')?'全市平均':name.endsWith('区')?'全区平均':'全省平均';
const inEastAsia=(p:[number,number])=>p[0]>=65&&p[0]<=150&&p[1]>=0&&p[1]<=60;
// 统一限时与重试，网络卡住时不会一直停在"正在读取"。
const read=(url:string,signal?:AbortSignal)=>fetchJson(url,{signal});
// 省份目录和轮廓不随批次变化，整个页面共用一份。
let provinceList:Promise<Province[]>|null=null;const outlines=new Map<string,Promise<ProvinceOutline>>();
const listProvinces=()=>{provinceList??=read('/api/provinces').catch(e=>{provinceList=null;throw e;});return provinceList;};
const outline=(code:string)=>{let p=outlines.get(code);if(!p){p=read(`/api/provinces/${code}/outline`);outlines.set(code,p);p.catch(()=>outlines.delete(code));}return p;};
export default function PointForecast({point,pointLabel,initialField,model,run,available,province:selectedProvince,onProvince,compare,onCompare,onClose,onHighlight}:{point:[number,number];pointLabel?:string|null;initialField?:string;model:string;run:string;available:string[];province:string|null;onProvince:(code:string|null)=>void;compare:boolean;onCompare:(value:boolean)=>void;onClose:()=>void;onHighlight:(outline:ProvinceOutline|null)=>void}){
 const [field,setField]=useState(()=>initialField&&available.includes(initialField)?initialField:(available.includes('temperature')?'temperature':available[0])),[loaded,setLoaded]=useState<{url:string;data:Forecast}|null>(null),[failure,setFailure]=useState<{url:string;message:string}|null>(null),[hover,setHover]=useState<number|null>(null);
 const [located,setLocated]=useState<Province|null>(null),[provinces,setProvinces]=useState<Province[]>([]),[retry,setRetry]=useState(0);
 const [nowcastMode,setNowcastMode]=useState(false),[nowcastData,setNowcastData]=useState<{key:string;data:NowcastPointPayload}|null>(null),[nowcastError,setNowcastError]=useState<{key:string;message:string}|null>(null),[nowcastRetry,setNowcastRetry]=useState(0);
 const [compositeMode,setCompositeMode]=useState(false),[compositeData,setCompositeData]=useState<{key:string;times:string[];series:CompositeSeries[]}|null>(null),[compositeError,setCompositeError]=useState<{key:string;message:string}|null>(null),[compositeRetry,setCompositeRetry]=useState(0);
 // 省份选择由上层持有，便于写入分享链接；首次定位不覆盖链接里恢复的省份。
 const provinceRef=useRef(selectedProvince);provinceRef.current=selectedProvince;const restored=useRef(!!selectedProvince);
 const supportsNowcast=!selectedProvince&&inEastAsia(point);
 const compositeFields=CORE_COMPOSITE_FIELDS.filter(f=>available.includes(f));
 const compositeFieldsKey=compositeFields.join(',');
 const supportsComposite=!selectedProvince&&compositeFields.length>=2;
 useEffect(()=>{if(!supportsNowcast&&nowcastMode)setNowcastMode(false);},[supportsNowcast,nowcastMode]);
 useEffect(()=>{if(!supportsComposite&&compositeMode)setCompositeMode(false);},[supportsComposite,compositeMode]);
 useEffect(()=>{if(!available.includes(field))setField(available[0]);},[available.join(','),field]);
 useEffect(()=>{void listProvinces().then(setProvinces).catch(()=>{});},[]);
 // 新点击位置所在省份：省平均模式下跟随切到该省，点到境外或海上则回到单点。
 useEffect(()=>{const abort=new AbortController();setLocated(null);
  read(`/api/provinces/locate?longitude=${point[0]}&latitude=${point[1]}`,abort.signal).then((value:Province|null)=>{setLocated(value);if(restored.current){restored.current=false;return;}if(provinceRef.current)onProvince(value?value.code:null);}).catch(()=>{if(!abort.signal.aborted&&provinceRef.current&&!restored.current)onProvince(null);});
  return()=>abort.abort();
 },[point]);
 const province=selectedProvince||'';
 useEffect(()=>{if(!province){onHighlight(null);return;}let active=true;outline(province).then(value=>{if(active)onHighlight(value);}).catch(()=>{if(active)onHighlight(null);});return()=>{active=false;};},[province]);
 useEffect(()=>()=>onHighlight(null),[]);
 const nowcastKey=`${point[0].toFixed(4)},${point[1].toFixed(4)}`;
 useEffect(()=>{
  if(!nowcastMode||!supportsNowcast)return;
  const abort=new AbortController();
  const qs=new URLSearchParams({longitude:String(point[0]),latitude:String(point[1])});
  fetchJson<NowcastPointPayload>(`/api/nowcast/point?${qs}`,{signal:abort.signal,timeout:12000,retries:1})
   .then(body=>{if(!abort.signal.aborted){setNowcastError(null);setNowcastData({key:nowcastKey,data:body});}})
   .catch(e=>{if(!abort.signal.aborted)setNowcastError({key:nowcastKey,message:e instanceof Error?e.message:'短临降水暂不可用'});});
  return()=>abort.abort();
 },[nowcastMode,supportsNowcast,nowcastKey,nowcastRetry]);
 const compositeKey=`${model}|${run}|${point[0].toFixed(4)},${point[1].toFixed(4)}|${compositeFieldsKey}`;
 useEffect(()=>{
  if(!compositeMode||!supportsComposite)return;
  const abort=new AbortController();
  const targets=compositeFieldsKey.split(',').filter(Boolean);
  void Promise.allSettled(targets.map(f=>read(`/api/point/${model}?${new URLSearchParams({longitude:String(point[0]),latitude:String(point[1]),field:f,run_time:run})}`,abort.signal).then((body:Forecast)=>({field:f,body}))))
   .then(results=>{
    if(abort.signal.aborted)return;
    const ok=results.filter((r):r is PromiseFulfilledResult<{field:string;body:Forecast}>=>r.status==='fulfilled'&&Array.isArray(r.value.body?.points)&&r.value.body.points.length>0).map(r=>r.value);
    if(!ok.length){setCompositeError({key:compositeKey,message:'综合预报暂不可用'});return;}
    const timeSet=new Set<string>();
    ok.forEach(item=>item.body.points.forEach(p=>timeSet.add(p.time)));
    const alignedTimes=[...timeSet].sort((a,b)=>Date.parse(a)-Date.parse(b));
    const series:CompositeSeries[]=ok.map(({field:f,body})=>{
     const byTime=new Map<string,number|null>(body.points.map(p=>[p.time,p.value]));
     const meta=fields[f];
     return {
      id:f,
      label:f==='wind'?'风速':(meta?.label||f),
      unit:meta?.unit||'',
      color:COMPOSITE_FIELD_COLORS[f]||'#165DFF',
      values:alignedTimes.map(t=>byTime.get(t)??null),
      kind:f==='precipitation'?'bar':'line',
      minZero:f==='wind'||f==='precipitation',
      digits:f==='precipitation'?2:1,
     };
    });
    setCompositeError(null);
    setCompositeData({key:compositeKey,times:alignedTimes,series});
   });
  return()=>abort.abort();
 },[compositeMode,supportsComposite,compositeKey,compositeRetry,model,run,point,compositeFieldsKey]);
 const url=province?`/api/province-forecast/${model}?${new URLSearchParams({code:province,field,run_time:run})}`:`/api/point/${model}?${new URLSearchParams({longitude:String(point[0]),latitude:String(point[1]),field,run_time:run})}`;
 // 结果绑定请求地址：切换单点/省平均的同一帧里不能拿旧结构渲染新视图。
 const data=loaded?.url===url?loaded.data:null,error=failure?.url===url?failure.message:'';
 useEffect(()=>{if(nowcastMode||compositeMode)return;const abort=new AbortController();setHover(null);let timer:ReturnType<typeof setTimeout>|undefined;
  read(url,abort.signal).then(body=>{setFailure(null);setLoaded({url,data:province?{...body,points:body.points.map((p:{time:string;mean:number|null;min:number|null;max:number|null;direction?:number|null})=>({time:p.time,value:p.mean,min:p.min,max:p.max,direction:p.direction}))}:body});}).catch(e=>{if(abort.signal.aborted)return;setFailure({url,message:e.message});
   // 升级后旧批次在后台补算省平均，稍后自动重试。
   if(e.message.includes('正在后台计算'))timer=setTimeout(()=>setRetry(v=>v+1),30000);});
  return()=>{abort.abort();clearTimeout(timer);};
 },[url,retry,nowcastMode,compositeMode]);
 const spec=fields[field];if(!spec)return null;
 const provinceName=data?.name||provinces.find(p=>p.code===province)?.name||'';
 const points=data?.points??[];
 const hasPoints=points.length>0;
 const finite=points.flatMap(p=>[p.value,p.min,p.max]).filter((v):v is number=>v!=null),lo=finite.length?Math.min(...finite):0,hi=finite.length?Math.max(...finite):1;
 const start=hasPoints?Date.parse(points[0].time):0,end=hasPoints?Date.parse(points[points.length-1].time):1;
 const x=(t:string)=>45+450*(Date.parse(t)-start)/Math.max(1,end-start),y=(v:number)=>140-110*(v-lo)/Math.max(1,hi-lo);
 let pen=false;const path=points.map(p=>{if(p.value===null){pen=false;return '';}const d=`${pen?'L':'M'}${x(p.time)},${y(p.value)}`;pen=true;return d;}).join(' ');
 // 最高—最低范围按连续有值的时段分段闭合，缺测处断开。
 const band:string[]=[];let segment:Point[]=[];const flush=()=>{if(segment.length>1)band.push(`M${segment.map(p=>`${x(p.time)},${y(p.max!)}`).join('L')}L${[...segment].reverse().map(p=>`${x(p.time)},${y(p.min!)}`).join('L')}Z`);segment=[];};
 if(province)points.forEach(p=>{if(p.min!=null&&p.max!=null)segment.push(p);else flush();});flush();
 const selected=hover!==null?points[hover]:null;
 const value=(v:number|null|undefined)=>v==null?'缺测':`${v.toFixed(field==='precipitation'?2:1)} ${spec.unit}`;
 const activeNowcast=nowcastData?.key===nowcastKey?nowcastData.data:null;
 const activeNowcastErr=nowcastError?.key===nowcastKey?nowcastError.message:'';
 const activeComposite=compositeData?.key===compositeKey?compositeData:null;
 const activeCompositeErr=compositeError?.key===compositeKey?compositeError.message:'';
 return <aside className="point-panel" role="dialog" aria-label={province?'省平均预报':'单点预报'}>
  <div className="point-heading"><strong>{province?`${provinceName} · ${scopeLabel(provinceName)}`:(pointLabel?`${pointLabel}（${point[0].toFixed(2)}°E, ${point[1].toFixed(2)}°N）`:`${point[0].toFixed(3)}°E / ${point[1].toFixed(3)}°N`)}</strong><button aria-label="关闭预报面板" onClick={onClose}>×</button></div>
  {(located||province)&&<div className="point-scope"><div className="choice-row"><button className={`choice ${!province?'active':''}`} aria-pressed={!province} onClick={()=>onProvince(null)}>单点</button><button className={`choice ${province?'active':''}`} aria-pressed={!!province} onClick={()=>{if(located){setNowcastMode(false);setCompositeMode(false);onProvince(located.code);}}}>{province?'省平均':`${located?.name}平均`}</button></div>
   {province&&provinces.length>0&&<CustomSelect size="sm" searchable searchPlaceholder="搜索省份…" ariaLabel="选择省份" value={province} onChange={onProvince} options={provinces.map(p=>({value:p.code,label:p.name}))} align="right"/>}</div>}
  <div className="point-fields"><div className="choice-row">{available.map(id=><button key={id} className={`choice ${!nowcastMode&&!compositeMode&&id===field?'active':''}`} onClick={()=>{setNowcastMode(false);setCompositeMode(false);setField(id);}}>{fields[id].label}</button>)}</div><div className="point-actions">{supportsComposite&&<button className={`choice compare-toggle ${compositeMode?'active':''}`} aria-pressed={compositeMode} onClick={()=>{const next=!compositeMode;setCompositeMode(next);if(next){setNowcastMode(false);if(compare)onCompare(false);}}}>综合</button>}{supportsNowcast&&<button className={`choice compare-toggle ${nowcastMode?'active':''}`} aria-pressed={nowcastMode} onClick={()=>{const next=!nowcastMode;setNowcastMode(next);if(next){setCompositeMode(false);if(compare)onCompare(false);}}}>2h短临</button>}<button className={`choice compare-toggle ${!nowcastMode&&!compositeMode&&compare?'active':''}`} aria-pressed={!nowcastMode&&!compositeMode&&compare} onClick={()=>{setNowcastMode(false);setCompositeMode(false);onCompare(!compare);}}>四模型对比</button></div></div>
  {nowcastMode?(activeNowcastErr?<p className="point-error" role="alert">{activeNowcastErr}<button className="choice" onClick={()=>setNowcastRetry(v=>v+1)}>重试</button></p>:!activeNowcast?<p role="status">正在读取分钟级短临降水…</p>:<NowcastBarChart data={activeNowcast}/>):compositeMode?<>
   <div className="run-readout">{`${model.toUpperCase()} · 起报 ${time(run)} · 北京时间`}</div>
   {activeCompositeErr?<p className="point-error" role="alert">{activeCompositeErr}<button className="choice" onClick={()=>setCompositeRetry(v=>v+1)}>重试</button></p>:!activeComposite?<p role="status">正在读取多要素综合预报…</p>:<CompositeMeteogram compact times={activeComposite.times} series={activeComposite.series} showNowLine/>}
  </>:<>
  <div className="run-readout">{compare?'GFS · GRAPES · IFS · AIFS 各取最新起报 · 北京时间':`${model.toUpperCase()} · 起报 ${time(run)} · 北京时间`}</div>
  {compare?<ModelCompare point={point} province={province} field={field}/>:error?<p className="point-error" role={error.includes('正在后台计算')?'status':'alert'}>{error}<button className="choice" onClick={()=>setRetry(v=>v+1)}>重试</button></p>:!data?<p role="status">{province?'正在读取省平均预报…':'正在读取单点预报…'}</p>:!hasPoints?<p className="point-error" role="status">当前时刻暂无有效预报点位数据</p>:<>
   <div className="run-readout">{province?`${data.level} · ${data.nearest?'面积小于网格，取最近格点':`面积加权平均 · ${data.cells} 个格点（${data.resolution}°）`}`:`${data.level}${data.grid_longitude!=null&&data.grid_latitude!=null?` · 最近网格 ${data.grid_longitude.toFixed(3)}°, ${data.grid_latitude.toFixed(3)}°`:''}`}</div>
   <svg viewBox="0 0 520 180" role="img" aria-label={`${spec.label}${province?'省平均':''}预报折线图`} onPointerMove={e=>{if(!points.length)return;const rect=e.currentTarget.getBoundingClientRect(),t=start+((e.clientX-rect.left)/rect.width*520-45)/450*(end-start);let nearest=0;points.forEach((p,i)=>{if(Math.abs(Date.parse(p.time)-t)<Math.abs(Date.parse(points[nearest].time)-t))nearest=i;});setHover(nearest);}}>
    {[lo,(lo+hi)/2,hi].map((v,i)=><g key={i}><path d={`M45 ${y(v)}H495`} stroke="#e5e6eb"/><text x="1" y={y(v)+4} fontSize="11" fill="#86909c">{v.toFixed(1)}</text></g>)}
    {band.map((d,i)=><path key={i} d={d} fill="#165dff" fillOpacity=".14" stroke="none"/>)}
    <path d={path} stroke="#165dff" strokeWidth="2" fill="none"/>
    <text x="45" y="166" fontSize="11" fill="#86909c">{time(points[0].time)}</text><text x="495" y="166" textAnchor="end" fontSize="11" fill="#86909c">{time(points[points.length-1].time)}</text>
    {selected&&<path d={`M${x(selected.time)} 30V140`} stroke="#94bfff" strokeDasharray="3 3"/>}
    {selected&&selected.value!==null&&<circle cx={x(selected.time)} cy={y(selected.value)} r="4" fill="#165dff"/>}
   </svg>
   {province&&<div className="point-legend"><span><i className="line"/>省平均</span><span><i className="band"/>省内最低—最高</span></div>}
   <div className="run-readout">{selected?`${time(selected.time)} · ${province?`平均 ${value(selected.value)}（最低 ${value(selected.min)}，最高 ${value(selected.max)}）`:value(selected.value)}${selected.direction!=null?' · 风向 '+selected.direction.toFixed(0)+'°':''}`:`${lo.toFixed(1)}—${hi.toFixed(1)} ${spec.unit}`}</div>
  </>}
  </>}
 </aside>;
}
