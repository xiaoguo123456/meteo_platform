import {useEffect,useState} from 'react';
import type {EarthTexture} from './basemap';
import {fetchBlob,fetchJson} from './net';
const cache=new Map<string,Promise<EarthTexture>>();
const iso=(s:string)=>`${s.slice(0,4)}-${s.slice(4,6)}-${s.slice(6,8)}T${s.slice(8,10)}:${s.slice(10,12)}:00Z`;
const label=(s:string)=>new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(iso(s)));
type Product='truecolor'|'infrared';
const names={truecolor:'真彩色',infrared:'红外云图'};
type Catalog={times:string[];error?:string;stale?:boolean};
const catalogs=new Map<Product,{expires:number;value:Promise<Catalog>}>();
function getCatalog(product:Product){
 const cached=catalogs.get(product);if(cached&&cached.expires>Date.now())return cached.value;
 const value=fetchJson<Catalog>(`/api/satellite/himawari/latest?product=${product}`,{timeout:15000,retries:2});
 catalogs.set(product,{expires:Date.now()+30000,value});value.catch(()=>catalogs.delete(product));return value;
}
function load(time:string,product:Product){
 const key=product+time;
 const old=cache.get(key);if(old)return old;
 const p=(async()=>{const {blob}=await fetchBlob(`/api/satellite/himawari/images/${product}/${time}.display.webp`,{timeout:25000,retries:2});const image=await createImageBitmap(blob);const canvas=document.createElement('canvas');canvas.width=image.width;canvas.height=image.height;const ctx=canvas.getContext('2d')!;ctx.drawImage(image,0,0);image.close();return {width:canvas.width,height:canvas.height,pixels:ctx.getImageData(0,0,canvas.width,canvas.height).data};})();
 cache.set(key,p);p.catch(()=>cache.delete(key));while(cache.size>8)cache.delete(cache.keys().next().value!);return p;
}
const isBeijingNight=()=>{const hour=Number(new Intl.DateTimeFormat('en-US',{hour:'2-digit',hour12:false,timeZone:'Asia/Shanghai'}).format(new Date()));return hour<6||hour>=18;};
// 首页空闲时优先准备当前昼夜对应的默认通道，进入卫星页可直接复用解码结果。
export async function warmSatellite(){
 const primary:Product=isBeijingNight()?'infrared':'truecolor';
 const secondary:Product=primary==='infrared'?'truecolor':'infrared';
 try{const v=await getCatalog(primary);const time=v.times[v.times.length-1];if(time)await load(time,primary);const other=await getCatalog(secondary);const t=other.times[other.times.length-1];if(t)await load(t,secondary);}catch{/* 页面仍会显示实际加载错误。 */}
}
export function SatelliteObservationPanel({onTexture}:{onTexture:(texture:EarthTexture|null)=>void}){
 const nightDefault=isBeijingNight();
 const [product,setProduct]=useState<Product>(()=>nightDefault?'infrared':'truecolor');
 const [shownProduct,setShownProduct]=useState<Product>(()=>nightDefault?'infrared':'truecolor');
 const [times,setTimes]=useState<string[]>([]),[selected,setSelected]=useState(''),[shown,setShown]=useState(''),[playing,setPlaying]=useState(false),[loading,setLoading]=useState(false),[error,setError]=useState(''),[sourceError,setSourceError]=useState(''),[retryKey,setRetryKey]=useState(0);
 useEffect(()=>{let active=true;const poll=async()=>{if(document.hidden)return;try{const v=await getCatalog(product);if(active){setTimes(v.times);setSelected(old=>v.times.includes(old)?old:v.times[v.times.length-1]||'');setSourceError(v.error|| (v.stale?'卫星观测已过期':''));}}catch(e){if(active)setSourceError(e instanceof Error?e.message:'卫星清单读取失败');}};void poll();const timer=setInterval(poll,60000);const onVis=()=>{if(!document.hidden)void poll();};document.addEventListener('visibilitychange',onVis);return()=>{active=false;clearInterval(timer);document.removeEventListener('visibilitychange',onVis);};},[product,retryKey]);
 useEffect(()=>()=>onTexture(null),[]);
 useEffect(()=>{if(!selected||!times.includes(selected))return;let active=true;setLoading(true);setError('');load(selected,product).then(t=>{if(active){onTexture(t);setShown(selected);setShownProduct(product);}}).catch(e=>{if(active){setError(e instanceof Error?e.message:'卫星云图读取失败');setPlaying(false);}}).finally(()=>{if(active)setLoading(false);});return()=>{active=false;};},[selected,product,times.join(','),retryKey]);
 const index=times.indexOf(selected);
 useEffect(()=>{if(loading||index<0)return;let active=true;void(async()=>{
 const next=index===times.length-1?times.slice(0,3):times.slice(index+1,index+4);
 for(const time of next){if(!active)return;await load(time,product);}
 if(!active)return;
 const other:Product=product==='truecolor'?'infrared':'truecolor';
 const v=await getCatalog(other);if(!active)return;if(v.times.includes(selected))await load(selected,other);
 })().catch(()=>{});return()=>{active=false;};},[index,loading,product,times.join(',')]);
 useEffect(()=>{if(!playing||loading)return;if(index>=times.length-1){setPlaying(false);return;}const timer=setTimeout(()=>setSelected(times[index+1]),1000);return()=>clearTimeout(timer);},[playing,loading,index,times.join(',')]);
 return <section className="satellite-module satellite-observation-module"><div className="satellite-section-heading"><div><span className="satellite-kicker">SATELLITE OBSERVATION</span><strong>葵花九号</strong></div><span>实况观测</span></div>
  <div className="control-line"><span className="control-label">通道</span>{(Object.keys(names) as Product[]).map(p=><button key={p} aria-pressed={product===p} className={product===p?'choice active':'choice'} onClick={()=>{if(p===product)return;setPlaying(false);setTimes([]);setSourceError('');setProduct(p);}}>{names[p]}</button>)}</div>
  {nightDefault&&product==='truecolor'&&<p className="satellite-night-tip">当前为北京时间夜间，可见光区域较暗，建议切回红外云图</p>}
  {(error||sourceError)&&<p role="alert"><span>{error||sourceError}</span><button type="button" onClick={()=>{catalogs.delete(product);if(selected)cache.delete(product+selected);setError('');setSourceError('');setRetryKey(v=>v+1);}}>重试</button></p>}
  {!times.length&&<p role="status">正在提前缓存卫星观测…</p>}
  <div className="timeline"><button aria-label={playing?'暂停卫星播放':'播放卫星观测'} disabled={times.length<2} onClick={()=>{if(!playing&&index===times.length-1)setSelected(times[0]);setPlaying(!playing);}}>{playing?'Ⅱ':'▶'}</button><input aria-label="卫星观测时间" type="range" min={0} max={Math.max(0,times.length-1)} value={Math.max(0,index)} disabled={!times.length} onChange={e=>{setPlaying(false);setSelected(times[Number(e.target.value)]);}}/></div>
  <div className="timeline-labels"><span>{times[0]?label(times[0]):'—'}</span><span>{times.length?label(times[times.length-1]):'—'}</span></div>
  <div className="forecast-readout"><strong>{shown?label(shown):'—'}</strong><span>北京时间</span></div>
  <div className="run-readout">JMA · {names[shownProduct]}{nightDefault&&shownProduct==='infrared'?'（夜间自动切换）':''} · 观测</div>
 </section>;
}
