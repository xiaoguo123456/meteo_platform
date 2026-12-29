import { useEffect, useRef, useState } from 'react';
import { geoOrthographic, geoPath, geoGraticule10 } from 'd3-geo';
import type { Grid } from './windMath';
import { loadEarthTexture, type EarthTexture } from './basemap';
import { fetchJson } from './net';
import type { Viewport } from './viewTiles';
export type ProvinceShapes={type:'FeatureCollection';features:{type:'Feature';properties:{code:string;name:string;label:[number,number]};geometry:unknown}[]};
export type ProvinceFill={shapes:ProvinceShapes;colors:Record<string,string>};

export type FocusTarget={lon:number;lat:number;zoom?:number;seq:number};

export default function WeatherGlobe({grid,animated,onViewChange,onPoint,satellite,highlight=null,initialView,colorize=true,provinceFill=null,focusTarget=null}:{grid:Grid|null;satellite:EarthTexture|null;animated:boolean;onViewChange:(view:Viewport)=>void;onPoint:(point:[number,number])=>void;highlight?:unknown;initialView?:{zoom:number;rotation:[number,number,number]};colorize?:boolean;provinceFill?:ProvinceFill|null;focusTarget?:FocusTarget|null}){
 const pointCallback=useRef(onPoint);pointCallback.current=onPoint;
 const highlightRef=useRef(highlight);highlightRef.current=highlight;
 const colorizeRef=useRef(colorize);const fillRef=useRef(provinceFill);fillRef.current=provinceFill;const redrawBase=useRef<()=>void>(()=>{});const updateColorize=useRef<(value:boolean)=>void>(()=>{});
 const redraw=useRef<()=>void>(()=>{});
 const focusGlobe=useRef<(target:FocusTarget)=>void>(()=>{});
 const [renderError,setRenderError]=useState('');
 const viewCallback=useRef(onViewChange);viewCallback.current=onViewChange;
 const updateSatellite=useRef<(value:EarthTexture|null)=>void>(()=>{});
 const updateGrid=useRef<(value:Grid|null)=>void>(()=>{});
 const host=useRef<HTMLDivElement>(null),base=useRef<HTMLCanvasElement>(null),lines=useRef<HTMLCanvasElement>(null),map=useRef<HTMLCanvasElement>(null);
 const view=useRef<{zoom:number;rotation:[number,number,number]}>(initialView??{zoom:1,rotation:[-115,-12,0]});
 const enabled=useRef(animated);enabled.current=animated;
 useEffect(()=>{
  if(!host.current||!base.current||!lines.current||!map.current)return;
  setRenderError('');
  const container=host.current,bg=base.current,wind=lines.current,fg=map.current;
  const worker=new Worker(new URL('./wind.worker.ts',import.meta.url),{type:'module'});
  let width=0,height=0,radius=0,zoom=view.current.zoom,rotation:[number,number,number]=[...view.current.rotation],version=0,generation=0,busy=false,pending:any=null,vectors:Float32Array|null=null,frame=0,last=0,disposed=false;
  let dpr=Math.min(window.devicePixelRatio||1,2);
  const raster=document.createElement('canvas');
  let coast:any=null,provinces:any=null,displayed:any=null;
  let rebuildTimer:ReturnType<typeof setTimeout>;
  const ctx=wind.getContext('2d')!,bctx=bg.getContext('2d')!,mctx=fg.getContext('2d')!;
  worker.onerror=()=>setRenderError('风场渲染失败，请刷新页面重试');
  const samples:{model:string;field:string;time:string;totalMs:number;waitMs:number;buildMs:number}[]=[];
  let measuredFrames=0,measuredCost=0,measureStart=performance.now();
  let particles:{x:number;y:number;age:number}[]=[];
  const drawMap=()=>{if(!displayed)return;const drawRotation=displayed.rotation;const drawRadius=displayed.width===width&&displayed.height===height?displayed.radius:radius;const {field}=displayed;const projected=geoOrthographic().rotate(drawRotation).translate([width/2,height/2]).scale(drawRadius).clipAngle(90);mctx.clearRect(0,0,width,height);const path=geoPath(projected,mctx);mctx.beginPath();path(geoGraticule10());mctx.strokeStyle=field&&field!=='wind'?'rgba(47,77,89,.13)':'rgba(174,191,238,.18)';mctx.lineWidth=.55;mctx.stroke();if(coast){mctx.beginPath();path(coast);mctx.strokeStyle=field&&field!=='wind'?'rgba(47,77,89,.5)':'rgba(187,205,255,.8)';mctx.lineWidth=.65;mctx.stroke();}if(provinces){mctx.beginPath();path(provinces);mctx.strokeStyle=field&&field!=='wind'?'rgba(35,61,67,.65)':'rgba(221,233,245,.8)';mctx.lineWidth=.7;mctx.stroke();}
   // 省平均选中的省份：浅色描边打底再叠强调色，只描边不填充，避免面环绕方向影响球面填色。
   if(highlightRef.current){mctx.beginPath();path(highlightRef.current as any);mctx.lineJoin='round';mctx.strokeStyle='rgba(255,255,255,.85)';mctx.lineWidth=4.5;mctx.stroke();mctx.strokeStyle='#165dff';mctx.lineWidth=2.2;mctx.stroke();}
   mctx.beginPath();mctx.arc(width/2,height/2,drawRadius,0,2*Math.PI);mctx.strokeStyle='#c9cdd4';mctx.stroke();};
  // 底图栅格与按省填色同画在底层，风粒子与边界线仍在上层可见。
  const drawBase=()=>{if(!displayed||!raster.width)return;bctx.clearRect(0,0,width,height);const drawRadius=displayed.width===width&&displayed.height===height?displayed.radius:radius;bctx.save();bctx.beginPath();bctx.arc(width/2,height/2,drawRadius,0,Math.PI*2);bctx.clip();bctx.imageSmoothingEnabled=true;bctx.filter=displayed.coarse?'blur(2px)':'none';
   if(displayed.width===width&&displayed.height===height){
    bctx.drawImage(raster,0,0,width,height);
   }else{
    // 视口尺寸变化等待 worker 重绘期间按等比居中缩放旧栅格，杜绝横向/纵向拉伸变形。
    const scale=drawRadius/Math.max(1,displayed.radius);
    const dw=raster.width*scale,dh=raster.height*scale;
    bctx.drawImage(raster,(width-dw)/2,(height-dh)/2,dw,dh);
   }
   bctx.filter='none';
   const fill=fillRef.current;
   if(fill){const path=geoPath(geoOrthographic().rotate(displayed.rotation).translate([width/2,height/2]).scale(drawRadius).clipAngle(90),bctx);for(const feature of fill.shapes.features){const color=fill.colors[feature.properties.code];if(!color)continue;bctx.beginPath();path(feature as any);bctx.fillStyle=color;bctx.fill();}}
   bctx.restore();};
  const submit=()=>{if(busy||!pending||disposed)return;busy=true;worker.postMessage(pending);pending=null;};
  let reported='';
  const report=()=>{const value={width,height,radius,rotation:[...rotation] as [number,number,number]},key=JSON.stringify(value);if(key!==reported){reported=key;viewCallback.current(value);}};
  const request=(coarse=false)=>{version++;vectors=null;radius=Math.min(width*.46,height*.46)*zoom;container.dataset.radius=String(radius);if(!coarse)report();pending={id:version,generation,width,height,radius,rotation:[...rotation],coarse};submit();};
  const rebuild=()=>{clearTimeout(rebuildTimer);request(true);rebuildTimer=setTimeout(()=>request(false),100);};
  const respawn=(p:{x:number;y:number;age:number})=>{for(let n=0;n<100;n++){p.x=Math.random()*width;p.y=Math.random()*height;if(vectors&&Number.isFinite(vectors[(Math.floor(p.y)*width+Math.floor(p.x))*3])){p.age=0;return;}}p.age=101;};
  worker.onmessage=({data})=>{
   busy=false;
   if(data.generation===generation&&data.width===width&&data.height===height){
    container.dataset.fieldBuildMs=String(Math.round(data.elapsed));container.dataset.basemap=data.hasBasemap?'esri':'loading';
    vectors=data.id===version?data.vectors:null;
    raster.width=data.width;raster.height=data.height;raster.getContext('2d')!.putImageData(new ImageData(data.pixels,data.width,data.height),0,0);
    // 新画面和边界在同一帧提交；计算过程中不清空上一帧。
    displayed=data;drawBase();drawMap();ctx.clearRect(0,0,width,height);
    // 导出动图据此判断某一帧已完整画到屏幕上，再继续录制。
    if(!data.coarse&&data.id===version&&data.meta?.complete)container.dataset.rendered=`${data.meta.model}|${data.field}|${data.meta.valid_time}`;
    if(!data.coarse&&data.id===version&&data.meta?.complete&&data.meta.requestedAt){
     const entry={model:data.meta.model,field:data.field,time:data.meta.valid_time,totalMs:Math.round(performance.now()-data.meta.requestedAt+(data.meta.waitMs||0)),waitMs:Math.round(data.meta.waitMs||0),buildMs:Math.round(data.elapsed)};
     if(samples[samples.length-1]?.time!==entry.time||samples[samples.length-1]?.field!==entry.field||samples[samples.length-1]?.model!==entry.model){samples.push(entry);if(samples.length>120)samples.shift();}
     container.dataset.renderSamples=JSON.stringify(samples);
    }
    if(vectors)particles=Array.from({length:Math.round(Math.min(width,2*data.radius)*7)},()=>{const p={x:0,y:0,age:0};respawn(p);p.age=Math.floor(Math.random()*100);return p;});
   }
   submit();
  };
  updateSatellite.current=value=>{generation++;worker.postMessage({satellite:value});request();};
  updateGrid.current=value=>{generation++;worker.postMessage({grid:value});request();};
  updateColorize.current=value=>{generation++;worker.postMessage({colorize:value});request();};
  focusGlobe.current=target=>{
   rotation=[-target.lon,Math.max(-85,Math.min(85,-target.lat)),0];
   if(target.zoom!=null)zoom=Math.max(.65,Math.min(3,target.zoom));
   clearTimeout(rebuildTimer);
   request(false);
  };
  redrawBase.current=drawBase;worker.postMessage({colorize:colorizeRef.current});
  const resize=()=>{
   const nextWidth=Math.max(1,Math.round(container.clientWidth)),nextHeight=Math.max(1,Math.round(container.clientHeight));
   const nextDpr=Math.min(window.devicePixelRatio||1,2);
   if(nextWidth===width&&nextHeight===height&&nextDpr===dpr)return;
   width=nextWidth;height=nextHeight;dpr=nextDpr;
   radius=Math.min(width*.46,height*.46)*zoom;
   [bg,wind,fg].forEach(c=>{c.width=Math.round(width*dpr);c.height=Math.round(height*dpr);c.getContext('2d')!.setTransform(dpr,0,0,dpr,0,0);});
   ctx.clearRect(0,0,width,height);
   drawBase();drawMap();rebuild();
  };
  loadEarthTexture().then(texture=>{if(disposed)return;worker.postMessage({texture});request();}).catch(()=>{if(!disposed)setRenderError('Esri 底图加载失败，请检查网络后刷新');});
  const observer=new ResizeObserver(resize);observer.observe(container);window.addEventListener('resize',resize);resize();
  // 只加载海岸线，不将未经核验的国界冒充正式中国边界。
  const boundaryAbort=new AbortController();
  fetchJson('/coastline.geojson',{signal:boundaryAbort.signal,timeout:20000,retries:2}).then(c=>{if(!disposed){coast=c;drawMap();}}).catch(()=>{});
  fetchJson('/api/boundaries/provinces',{signal:boundaryAbort.signal,timeout:20000,retries:2}).then(c=>{if(!disposed){provinces=c;drawMap();}}).catch(()=>{if(!disposed&&!boundaryAbort.signal.aborted)setRenderError('中国省界加载失败');});
  let drag:{x:number;y:number;r:[number,number,number]}|null=null;
  let syncAnimation:()=>void=()=>{};
  const reducedMotion=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches??false;
  const down=(e:PointerEvent)=>{container.setPointerCapture(e.pointerId);drag={x:e.clientX,y:e.clientY,r:[...rotation]};syncAnimation();};
  const move=(e:PointerEvent)=>{if(!drag)return;rotation=[drag.r[0]+(e.clientX-drag.x)*.3,Math.max(-85,Math.min(85,drag.r[1]-(e.clientY-drag.y)*.3)),0];rebuild();};
  const up=(e:PointerEvent)=>{if(drag&&e.type==='pointerup'&&Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<5&&displayed){const rect=container.getBoundingClientRect(),px=e.clientX-rect.left,py=e.clientY-rect.top;const activeRadius=displayed.width===width&&displayed.height===height?displayed.radius:radius;if(Math.hypot(px-width/2,py-height/2)<=activeRadius){const projected=geoOrthographic().rotate(displayed.rotation).translate([width/2,height/2]).scale(activeRadius).clipAngle(90);const p=projected.invert!([px,py]);if(p)pointCallback.current(p);}}drag=null;clearTimeout(rebuildTimer);request();syncAnimation();};const wheel=(e:WheelEvent)=>{e.preventDefault();zoom=Math.max(.65,Math.min(3,zoom*Math.exp(-e.deltaY*.001)));rebuild();};
  const keydown=(e:KeyboardEvent)=>{if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','+','=','-'].includes(e.key)){e.preventDefault();if(e.key==='ArrowLeft')rotation[0]-=8;if(e.key==='ArrowRight')rotation[0]+=8;if(e.key==='ArrowUp')rotation[1]=Math.min(85,rotation[1]+8);if(e.key==='ArrowDown')rotation[1]=Math.max(-85,rotation[1]-8);if(e.key==='+'||e.key==='=')zoom=Math.min(3,zoom*1.15);if(e.key==='-')zoom=Math.max(.65,zoom/1.15);rebuild();}};
  container.addEventListener('keydown',keydown);
  container.addEventListener('pointerdown',down);container.addEventListener('pointermove',move);container.addEventListener('pointerup',up);container.addEventListener('pointercancel',up);container.addEventListener('wheel',wheel,{passive:false});
  const tick=(now:number)=>{
   frame=0;
   if(disposed||!enabled.current||!vectors||drag||document.hidden||reducedMotion){if(!enabled.current)ctx.clearRect(0,0,width,height);return;}
   frame=requestAnimationFrame(tick);
   if(now-last<33)return;last=now;
   const started=performance.now();
   ctx.globalCompositeOperation='destination-in';ctx.fillStyle='rgba(0,0,0,.96)';ctx.fillRect(0,0,width,height);ctx.globalCompositeOperation='source-over';
   const buckets:Array<number[]>=Array.from({length:8},()=>[]);
   for(const p of particles){if(p.age++>100)respawn(p);const i=(Math.floor(p.y)*width+Math.floor(p.x))*3;const u=vectors[i],v=vectors[i+1],s=vectors[i+2];if(!Number.isFinite(s)){p.age=101;continue;}const x=p.x+u,y=p.y+v,j=(Math.floor(y)*width+Math.floor(x))*3;if(x<0||x>=width||y<0||y>=height||!Number.isFinite(vectors[j])){p.age=101;continue;}buckets[Math.min(7,Math.floor(s/5))].push(p.x,p.y,x,y);p.x=x;p.y=y;}
   buckets.forEach((b,i)=>{ctx.beginPath();ctx.strokeStyle=`rgba(${160+i*10},${195+i*7},${195+i*7},.65)`;ctx.lineWidth=.8;for(let j=0;j<b.length;j+=4){ctx.moveTo(b[j],b[j+1]);ctx.lineTo(b[j+2],b[j+3]);}ctx.stroke();});
   measuredFrames++;measuredCost+=performance.now()-started;if(now-measureStart>=2000){container.dataset.fps=(measuredFrames*1000/(now-measureStart)).toFixed(1);container.dataset.frameCostMs=(measuredCost/measuredFrames).toFixed(2);measuredFrames=0;measuredCost=0;measureStart=now;}
  };
  syncAnimation=()=>{
   const shouldRun=!disposed&&enabled.current&&!!vectors&&!drag&&!document.hidden&&!reducedMotion;
   if(!enabled.current)ctx.clearRect(0,0,width,height);
   if(shouldRun&&!frame){last=0;frame=requestAnimationFrame(tick);}
   else if(!shouldRun&&frame){cancelAnimationFrame(frame);frame=0;}
  };
  const onVis=()=>syncAnimation();
  document.addEventListener('visibilitychange',onVis);
  const prevOnMsg=worker.onmessage;
  worker.onmessage=(ev)=>{prevOnMsg?.call(worker,ev);syncAnimation();};
  redraw.current=()=>{drawMap();syncAnimation();};
  return()=>{boundaryAbort.abort();view.current={zoom,rotation};disposed=true;redraw.current=()=>{};redrawBase.current=()=>{};updateColorize.current=()=>{};focusGlobe.current=()=>{};clearTimeout(rebuildTimer);if(frame)cancelAnimationFrame(frame);frame=0;worker.terminate();observer.disconnect();document.removeEventListener('visibilitychange',onVis);window.removeEventListener('resize',resize);container.removeEventListener('keydown',keydown);container.removeEventListener('pointerdown',down);container.removeEventListener('pointermove',move);container.removeEventListener('pointerup',up);container.removeEventListener('pointercancel',up);container.removeEventListener('wheel',wheel);};
 },[]);
 useEffect(()=>{updateGrid.current(grid);},[grid]);
 useEffect(()=>{updateSatellite.current(satellite);},[satellite]);
 useEffect(()=>{enabled.current=animated;redraw.current();},[animated]);
 useEffect(()=>{highlightRef.current=highlight;redraw.current();},[highlight]);
 useEffect(()=>{fillRef.current=provinceFill;redrawBase.current();},[provinceFill]);
 useEffect(()=>{colorizeRef.current=colorize;updateColorize.current(colorize);},[colorize]);
 useEffect(()=>{if(focusTarget)focusGlobe.current(focusTarget);},[focusTarget?.seq]);
 return <div className="weather-globe" ref={host} tabIndex={0} aria-label="地球视图，方向键旋转，加减键缩放"><canvas ref={base}/><canvas ref={lines}/><canvas ref={map}/>{renderError&&<div role="alert" className="load-status error">{renderError}</div>}</div>;
}
