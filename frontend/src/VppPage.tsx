import {useEffect,useState} from 'react';
import type {FormEvent,PointerEvent} from 'react';
import './price.css';
import './vpp.css';
import {fetchJson,RequestError} from './net';

type ModelId='naive'|'ridge'|'boost';
type Params={name:string;power_mw:number;capacity_mwh:number;charge_efficiency:number;discharge_efficiency:number;soc_min:number;soc_max:number;max_cycles:number;degradation_cost:number;capex_per_kwh:number;om_rate:number};
type Summary={days:number;live_days:number;revenue:number;degradation:number;om:number;net:number;optimal:number;capture:number|null;loss_days:number;capex:number;annual_cash:number|null;payback_years:number|null};
type Plant={id:number;params:Params;summary:Summary;compare:Summary;live:Summary};
type Accuracy={days:number;mae:Record<ModelId,number|null>};
type Overview={active_model:ModelId;plants:Plant[];models:{id:ModelId;name:string}[];accuracy:{day_ahead:Accuracy;real_time:Accuracy};data:{first:string|null;last:string|null;days:number;missing:string[];incomplete:string[]};status:{last_run_at:string|null;error:string};email:string};
type Item={model:ModelId;date:string;kind:'live'|'replay';status:'planned'|'settled'|'missing';preliminary:boolean;charge_mwh:number;discharge_mwh:number;expected:number;profit:number|null;optimal:number|null};
type Curves={day_ahead:(number|null)[];real_time:(number|null)[]};
type ForecastDay={date:string;dates:string[];models:Partial<Record<ModelId,Curves&{kind:'live'|'replay';created_at:string;train_days:number}>>;actual:Curves};
type DayDetail={model:ModelId;date:string;kind:'live'|'replay';created_at:string;params:Params;train_days:number;predicted:Curves;actual:Curves;charge:number[];discharge:number[];soc:number[]};

const COLORS={predicted:'#27787b',actual:'#c6904c',charge:'#6f9fc4',discharge:'#c0705a'};
const DEFAULTS:Params={name:'',power_mw:1,capacity_mwh:2,charge_efficiency:.92,discharge_efficiency:.92,soc_min:.05,soc_max:.95,max_cycles:1,degradation_cost:50,capex_per_kwh:1000,om_rate:.02};
// scale：页面按百分数填写，接口按小数保存。
const FIELDS:{key:Exclude<keyof Params,'name'>;label:string;unit:string;scale?:number;min:number;max:number;group:string}[]=[
  {key:'power_mw',label:'充放电功率',unit:'MW',min:.01,max:1000,group:'储能'},
  {key:'capacity_mwh',label:'额定容量',unit:'MWh',min:.01,max:4000,group:'储能'},
  {key:'charge_efficiency',label:'充电效率',unit:'%',scale:100,min:50,max:100,group:'储能'},
  {key:'discharge_efficiency',label:'放电效率',unit:'%',scale:100,min:50,max:100,group:'储能'},
  {key:'soc_min',label:'电量下限',unit:'%',scale:100,min:0,max:95,group:'运行限制'},
  {key:'soc_max',label:'电量上限',unit:'%',scale:100,min:5,max:100,group:'运行限制'},
  {key:'max_cycles',label:'每天最多循环',unit:'次',min:.1,max:4,group:'运行限制'},
  {key:'degradation_cost',label:'电池损耗成本',unit:'元/MWh 放电',min:0,max:2000,group:'成本'},
  {key:'capex_per_kwh',label:'投资单价',unit:'元/kWh',min:0,max:10000,group:'成本'},
  {key:'om_rate',label:'年运维费',unit:'% 投资额',scale:100,min:0,max:20,group:'成本'},
];

const money=(v:number|null|undefined)=>v==null?'—':Math.abs(v)>=10000?`${(v/10000).toFixed(2)} 万`:v.toFixed(0);
const percent=(v:number|null|undefined)=>v==null?'—':`${(v*100).toFixed(0)}%`;
const payback=(s:Summary)=>!s.days?'—':s.payback_years==null?'无法回本':s.payback_years>50?'超过 50 年':`${s.payback_years.toFixed(1)} 年`;
const shortDate=(s:string)=>`${Number(s.slice(5,7))}月${Number(s.slice(8,10))}日`;
const slotTime=(i:number)=>{const m=i*15;return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`;};
const statusText=(i:Item)=>i.status==='planned'?'待结算':i.status==='missing'?'缺实时价':i.preliminary?'已结算（价格待确认）':'已结算';
const Kind=({kind}:{kind:'live'|'replay'})=><span className={`vpp-kind vpp-kind-${kind}`}>{kind==='live'?'实盘':'回放'}</span>;

async function send(method:string,url:string,body?:unknown){
  const response=await fetch(url,{method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
  const value=await response.json().catch(()=>null);
  if(!response.ok)throw new RequestError(typeof value?.detail==='string'?value.detail:Array.isArray(value?.detail)?'填写的内容不符合要求，请检查':`请求失败（HTTP ${response.status}）`,response.status);
  return value;
}

function PlantForm({plant,onDone,onCancel}:{plant:Plant|null;onDone:(id:number|null)=>void;onCancel:()=>void}){
  const initial=plant?.params??DEFAULTS;
  const [name,setName]=useState(initial.name);
  const [values,setValues]=useState<Record<string,string>>(()=>Object.fromEntries(FIELDS.map(f=>[f.key,String(+(initial[f.key]*(f.scale??1)).toFixed(4))])));
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[confirming,setConfirming]=useState(false);
  const run=async(action:()=>Promise<number|null>)=>{setBusy(true);setError('');
    try{const id=await action();onDone(id);}catch(e){setError((e as Error).message);setBusy(false);}};
  const submit=(event:FormEvent)=>{event.preventDefault();
    const body:any={name};for(const f of FIELDS)body[f.key]=Number(values[f.key])/(f.scale??1);
    run(async()=>(await send(plant?'PUT':'POST',plant?`/api/vpp/plants/${plant.id}`:'/api/vpp/plants',body)).id);};
  return <form className="price-card vpp-form" onSubmit={submit}>
    <div className="price-section-head"><h2>{plant?'修改虚拟电厂':'新建虚拟电厂'}</h2><span>{plant?'保存后回放结果按新参数重算，已锁定的实盘计划不变':'创建后会用已有数据自动回放'}</span></div>
    <div className="vpp-fields">
      <label className="wide">名称<input required maxLength={30} value={name} onChange={e=>setName(e.target.value)} placeholder="例如：苏州 1MW 储能"/></label>
    </div>
    {['储能','运行限制','成本'].map(group=><fieldset key={group}><legend>{group}</legend><div className="vpp-fields">
      {FIELDS.filter(f=>f.group===group).map(f=><label key={f.key}><span>{f.label}<small>{f.unit}</small></span><input required type="number" step="any" min={f.min} max={f.max} value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}/></label>)}
    </div></fieldset>)}
    <p className="price-note">投资单价、运维费和损耗成本的默认值只是假设，请按你掌握的报价修改。</p>
    {error&&<p className="vpp-error" role="alert">{error}</p>}
    <div className="vpp-actions">
      <button type="submit" className="vpp-primary" disabled={busy}>{plant?'保存':'创建'}</button>
      <button type="button" onClick={onCancel} disabled={busy}>取消</button>
      {plant&&(confirming?<button type="button" className="vpp-danger" disabled={busy} onClick={()=>run(async()=>{await send('DELETE',`/api/vpp/plants/${plant.id}`);return null;})}>确认删除（账本一起清除）</button>
        :<button type="button" className="vpp-danger" onClick={()=>setConfirming(true)}>删除</button>)}
    </div>
  </form>;
}

function DayChart({day}:{day:DayDetail}){
  const [hover,setHover]=useState<number|null>(null),[kind,setKind]=useState<'real_time'|'day_ahead'>('real_time');
  const predicted=day.predicted[kind],actual=day.actual[kind];
  const values=[...predicted,...actual].filter((v):v is number=>v!=null);
  const pad=Math.max((Math.max(...values)-Math.min(...values))*.08,5),lo=Math.floor((Math.min(...values)-pad)/50)*50,hi=Math.ceil((Math.max(...values)+pad)/50)*50;
  const x=(i:number)=>(i+.5)/96*100,y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const path=(list:(number|null)[])=>{let d='',open=false;list.forEach((v,i)=>{if(v==null){open=false;return;}d+=`${open?'L':'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;open=true;});return d.trim();};
  const peak=day.params.power_mw*.25;
  const pick=(e:PointerEvent<HTMLDivElement>)=>{const r=e.currentTarget.getBoundingClientRect();setHover(Math.min(95,Math.max(0,Math.floor((e.clientX-r.left)/r.width*96))));};
  const guide=hover!=null&&<span className="price-guide" style={{left:`${x(hover)}%`}}/>;
  const events={onPointerMove:pick,onPointerDown:pick,onPointerLeave:()=>setHover(null)};
  return <>
    <div className="price-legend">
      <div className="vpp-switch">{([['real_time','实时价'],['day_ahead','日前价']] as const).map(([id,label])=><button key={id} className={kind===id?'active':''} aria-pressed={kind===id} onClick={()=>setKind(id)}>{label}</button>)}</div>
      <span><i className="vpp-dashed"/>预测</span><span><i style={{background:COLORS.actual}}/>实际</span><span><i style={{background:COLORS.charge}}/>充电</span><span><i style={{background:COLORS.discharge}}/>放电</span>
      <em>{kind==='day_ahead'?'计划按实时价预测制定，日前价只用于比较准确率':'元/MWh'}</em>
    </div>
    <div className="vpp-chart">
      <div className="price-chart-y">{[hi,(hi+lo)/2,lo].map(t=><span key={t} style={{top:`${y(t)}%`}}>{t}</span>)}</div>
      <div className="price-chart-plot vpp-prices" {...events}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="预测与实际电价">
          {[hi,(hi+lo)/2,lo].map(t=><path key={t} d={`M0 ${y(t)}H100`} className="price-grid" vectorEffect="non-scaling-stroke"/>)}
          <path d={path(actual)} stroke={COLORS.actual} className="price-line" vectorEffect="non-scaling-stroke"/>
          <path d={path(predicted)} stroke={COLORS.predicted} className="price-line vpp-predicted" vectorEffect="non-scaling-stroke"/>
        </svg>
        {guide}
        {hover!=null&&<div className="price-tip" style={{left:`${x(hover)}%`,transform:`translateX(${hover>70?'-100%':hover<25?'0':'-50%'})`}}>
          <strong>{slotTime(hover)}–{slotTime(hover+1)}</strong>
          <span>预测 {predicted[hover]?.toFixed(1)??'—'} · 实际 {actual[hover]?.toFixed(1)??'—'}</span>
          <span>{day.charge[hover]?`充电 ${(day.charge[hover]*4).toFixed(2)} MW`:day.discharge[hover]?`放电 ${(day.discharge[hover]*4).toFixed(2)} MW`:'不动作'} · 电量 {percent(day.soc[hover])}</span>
        </div>}
      </div>
      <div className="vpp-axis-label">功率</div>
      <div className="price-chart-plot vpp-power" {...events}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="充放电功率">
          {day.charge.map((c,i)=>c>0&&<rect key={`c${i}`} x={i/96*100} width={100/96*.85} y={50} height={c/peak*50} fill={COLORS.charge}/>)}
          {day.discharge.map((d,i)=>d>0&&<rect key={`d${i}`} x={i/96*100} width={100/96*.85} y={50-d/peak*50} height={d/peak*50} fill={COLORS.discharge}/>)}
          <path d="M0 50H100" className="price-zero" vectorEffect="non-scaling-stroke"/>
        </svg>{guide}
      </div>
      <div className="vpp-axis-label">电量</div>
      <div className="price-chart-plot vpp-soc" {...events}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="储能电量">
          <path d="M0 100H100" className="price-grid" vectorEffect="non-scaling-stroke"/>
          <path d={`M0,${100-day.params.soc_min*100} `+day.soc.map((s,i)=>`L${(i+1)/96*100},${(100-s*100).toFixed(2)}`).join(' ')} stroke={COLORS.predicted} className="price-line" vectorEffect="non-scaling-stroke"/>
        </svg>{guide}
      </div>
      <div className="price-chart-x">{[0,3,6,9,12,15,18,21,24].map(h=><span key={h} className={h%6?'minor':''} style={{left:`${h/24*100}%`}}>{String(h).padStart(2,'0')}:00</span>)}</div>
    </div>
    {!day.charge.some(v=>v>0)&&<p className="price-note">这一天预测价差覆盖不了效率和损耗成本，计划是不充不放。</p>}
  </>;
}

// 累计账：实际利润与事后最优利润，只含已结算且当天价格完整的日期。
function Cumulative({items}:{items:Item[]}){
  const done=items.filter(i=>i.status==='settled'&&i.optimal!=null);
  if(done.length<2)return null;
  let a=0,b=0;const points=done.map(i=>({date:i.date,actual:a+=i.profit!,best:b+=i.optimal!}));
  const all=points.flatMap(p=>[p.actual,p.best]),lo=Math.min(0,...all),hi=Math.max(1,...all);
  const x=(i:number)=>i/(points.length-1)*100,y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const path=(k:'actual'|'best')=>points.map((p,i)=>`${i?'L':'M'}${x(i).toFixed(2)},${y(p[k]).toFixed(2)}`).join(' ');
  return <>
    <div className="price-legend"><span><i style={{background:COLORS.predicted}}/>实际累计 {money(a)} 元</span><span><i style={{background:'#a9bfc1'}}/>理论上限 {money(b)} 元</span><em>扣电池损耗后，未扣运维</em></div>
    <div className="vpp-cumulative">
      <div className="price-chart-y">{[...new Set([hi,0,lo])].map(t=><span key={t} style={{top:`${y(t)}%`}}>{money(t)}</span>)}</div>
      <div className="price-chart-plot"><svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="累计利润">
        <path d={`M0 ${y(0)}H100`} className="price-zero" vectorEffect="non-scaling-stroke"/>
        <path d={path('best')} stroke="#a9bfc1" className="price-line" vectorEffect="non-scaling-stroke"/>
        <path d={path('actual')} stroke={COLORS.predicted} className="price-line" vectorEffect="non-scaling-stroke"/>
      </svg></div>
      <div className="vpp-range"><span>{shortDate(points[0].date)}</span><span>{shortDate(points[points.length-1].date)}</span></div>
    </div>
  </>;
}

const MODEL_COLORS:Record<ModelId,string>={naive:'#9aa9ad',ridge:'#6f9fc4',boost:'#27787b'};

// 电价预测与电厂无关：对比各模型，并选择充放电计划采用哪一个。
function ForecastPanel({data,tick,onChanged}:{data:Overview;tick:number;onChanged:()=>void}){
  const [value,setValue]=useState<ForecastDay|null>(null),[date,setDate]=useState(''),[kind,setKind]=useState<'real_time'|'day_ahead'>('real_time');
  const [hover,setHover]=useState<number|null>(null),[pending,setPending]=useState<ModelId|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<ForecastDay>('/api/vpp/forecast'+(date?`?date=${date}`:''),{signal:abort.signal}).then(setValue).catch(()=>{});
    return()=>abort.abort();},[date,tick]);
  const apply=async(event:FormEvent)=>{event.preventDefault();if(!pending)return;setBusy(true);setError('');
    try{await send('PUT','/api/vpp/model',{model:pending});setPending(null);onChanged();}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}};
  const shownModels=data.models.filter(m=>value?.models[m.id]);
  const actual=value?.actual[kind]??[];
  const values=[...actual,...shownModels.flatMap(m=>value!.models[m.id]![kind])].filter((v):v is number=>v!=null);
  const pad=values.length?Math.max((Math.max(...values)-Math.min(...values))*.08,5):0;
  const lo=values.length?Math.floor((Math.min(...values)-pad)/50)*50:0,hi=values.length?Math.ceil((Math.max(...values)+pad)/50)*50:1;
  const x=(i:number)=>(i+.5)/96*100,y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const path=(list:(number|null)[])=>{let d='',open=false;list.forEach((v,i)=>{if(v==null){open=false;return;}d+=`${open?'L':'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;open=true;});return d.trim();};
  const pick=(e:PointerEvent<HTMLDivElement>)=>{const r=e.currentTarget.getBoundingClientRect();setHover(Math.min(95,Math.max(0,Math.floor((e.clientX-r.left)/r.width*96))));};
  const index=value?value.dates.indexOf(value.date):-1,chosen=value?.models[data.active_model];

  return <section className="price-card">
    <div className="price-section-head"><h2>电价预测{value?.date&&` · ${shortDate(value.date)}`}</h2>
      {value&&value.dates.length>0&&<div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(value.dates[index-1])}>前一天</button>
        <select aria-label="选择预测日期" value={value.date} onChange={e=>setDate(e.target.value)}>{[...value.dates].reverse().map(d=><option key={d} value={d}>{d}</option>)}</select>
        <button disabled={index>=value.dates.length-1} onClick={()=>setDate(value.dates[index+1])}>后一天</button></div>}</div>
    {!values.length?<div className="price-chart-empty">还没有预测结果，后台计算完成后显示。</div>:<>
      <div className="price-legend">
        <div className="vpp-switch">{([['real_time','实时价'],['day_ahead','日前价']] as const).map(([id,label])=><button key={id} className={kind===id?'active':''} aria-pressed={kind===id} onClick={()=>setKind(id)}>{label}</button>)}</div>
        {shownModels.map(m=><span key={m.id}><i style={{background:MODEL_COLORS[m.id]}}/>{m.name}</span>)}<span><i style={{background:COLORS.actual}}/>实际</span>
        <em>{chosen&&<><Kind kind={chosen.kind}/> </>}元/MWh</em>
      </div>
      <div className="price-chart">
        <div className="price-chart-y">{[hi,(hi+lo)/2,lo].map(t=><span key={t} style={{top:`${y(t)}%`}}>{t}</span>)}</div>
        <div className="price-chart-plot" onPointerMove={pick} onPointerDown={pick} onPointerLeave={()=>setHover(null)}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="各模型预测与实际电价">
            {[hi,(hi+lo)/2,lo].map(t=><path key={t} d={`M0 ${y(t)}H100`} className="price-grid" vectorEffect="non-scaling-stroke"/>)}
            {shownModels.map(m=><path key={m.id} d={path(value!.models[m.id]![kind])} stroke={MODEL_COLORS[m.id]} className={`price-line${m.id===data.active_model?' vpp-chosen':''}`} vectorEffect="non-scaling-stroke"/>)}
            <path d={path(actual)} stroke={COLORS.actual} className="price-line" vectorEffect="non-scaling-stroke"/>
          </svg>
          {hover!=null&&<><span className="price-guide" style={{left:`${x(hover)}%`}}/>
            <div className="price-tip" style={{left:`${x(hover)}%`,transform:`translateX(${hover>70?'-100%':hover<25?'0':'-50%'})`}}>
              <strong>{slotTime(hover)}–{slotTime(hover+1)}</strong>
              {shownModels.map(m=><span key={m.id}><i style={{background:MODEL_COLORS[m.id]}}/>{m.name} {value!.models[m.id]![kind][hover]?.toFixed(1)??'—'}</span>)}
              <span><i style={{background:COLORS.actual}}/>实际 {actual[hover]?.toFixed(1)??'—'}</span>
            </div></>}
        </div>
        <div className="price-chart-x">{[0,3,6,9,12,15,18,21,24].map(h=><span key={h} className={h%6?'minor':''} style={{left:`${h/24*100}%`}}>{String(h).padStart(2,'0')}:00</span>)}</div>
      </div>
    </>}
    <div className="price-table-wrap vpp-models"><table className="price-table vpp-table">
      <thead><tr><th>模型</th><th>日前价误差</th><th>实时价误差</th><th>充放电计划</th></tr></thead>
      <tbody>{data.models.map(m=><tr key={m.id} className={m.id===data.active_model?'selected':''}><td>{m.name}</td>
        {(['day_ahead','real_time'] as const).map(k=>{const a=data.accuracy[k],v=a.mae[m.id];
          const best=v!=null&&v===Math.min(...Object.values(a.mae).filter((n):n is number=>n!=null));
          return <td key={k} className={best?'best':''}>{v==null?'—':v.toFixed(1)}{best&&'（最小）'}</td>;})}
        <td>{m.id===data.active_model?'采用中':<button onClick={()=>{setPending(m.id);setError('');}}>改用</button>}</td></tr>)}</tbody>
    </table></div>
    {pending&&<form className="vpp-confirm" onSubmit={apply}>
      <span>你的所有电厂改用{data.models.find(m=>m.id===pending)?.name}的预测：回放结果重算，已锁定的实盘计划不变。</span>
      <div className="vpp-switch"><button type="submit" disabled={busy}>确认</button><button type="button" disabled={busy} onClick={()=>setPending(null)}>取消</button></div>
      {error&&<span className="vpp-error" role="alert">{error}</span>}
    </form>}
    <p className="price-note">误差为平均绝对误差，元/MWh，越小越好；日前价比较 {data.accuracy.day_ahead.days} 天，实时价比较 {data.accuracy.real_time.days} 天，样本少时排名容易变化。充放电计划使用实时价预测。</p>
  </section>;
}

function VppApp({email,onLogout}:{email:string;onLogout:()=>void}){
  const [data,setData]=useState<Overview|null>(null),[error,setError]=useState(''),[tick,setTick]=useState(0);
  const [selected,setSelected]=useState<number|null>(null),[items,setItems]=useState<Item[]>([]),[date,setDate]=useState(''),[day,setDay]=useState<DayDetail|null>(null);
  const [editing,setEditing]=useState<'new'|'edit'|null>(null);
  const plant=data?.plants.find(p=>p.id===selected)??data?.plants[0]??null;
  // 刚创建或改参数后后台在回放，短间隔刷新直到出现结果。
  const computing=!!data?.plants.some(p=>!p.summary.days);
  useEffect(()=>{const timer=setTimeout(()=>setTick(t=>t+1),computing?8000:5*60000);return()=>clearTimeout(timer);},[tick,computing]);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<Overview>('/api/vpp/overview',{signal:abort.signal,timeout:30000}).then(v=>{setData(v);setError('');}).catch(e=>{if(abort.signal.aborted)return;if(e instanceof RequestError&&e.status===401)onLogout();else setError(e.message);});
    return()=>abort.abort();},[tick]);
  useEffect(()=>{setItems([]);setDate('');setDay(null);},[plant?.id]);
  useEffect(()=>{if(!plant)return;const abort=new AbortController();
    fetchJson<{items:Item[]}>(`/api/vpp/plants/${plant.id}`,{signal:abort.signal,timeout:30000}).then(v=>setItems(v.items)).catch(()=>{});
    return()=>abort.abort();},[plant?.id,tick]);
  const shown=items.some(i=>i.date===date)?date:items[items.length-1]?.date??'';
  useEffect(()=>{if(!plant||!shown){setDay(null);return;}const abort=new AbortController();
    fetchJson<DayDetail>(`/api/vpp/plants/${plant.id}/day?date=${shown}`,{signal:abort.signal}).then(setDay).catch(()=>{});
    return()=>abort.abort();},[plant?.id,shown,tick]);
  const modelName=(id:ModelId)=>data?.models.find(m=>m.id===id)?.name??id;
  const index=items.findIndex(i=>i.date===shown),item=items[index];

  return <main className="price-page vpp-page">
    <header className="price-heading">
      <div>
        <div className="price-eyebrow">江苏 · 研究模拟</div>
        <h1>储能虚拟电厂</h1>
        <p>先用气象预报和历史电价预测次日价格；你的各个电厂按同一份预测安排充放电，再用实际实时价记账。</p>
      </div>
      <div className="vpp-account">
        <span title={email}>{email}</span>
        <button onClick={async()=>{await fetch('/api/auth/logout',{method:'POST'}).catch(()=>{});onLogout();}}>退出</button>
        {data&&<button className="vpp-primary" onClick={()=>setEditing('new')}>新建虚拟电厂</button>}
      </div>
    </header>
    {!data?<div className="price-empty">{error||'读取中…'}</div>:<>
      {data.status.error&&<p className="vpp-error" role="status">{data.status.error}</p>}
      <ForecastPanel data={data} tick={tick} onChanged={()=>setTick(t=>t+1)}/>
      {editing&&<PlantForm key={editing==='edit'?plant?.id:'new'} plant={editing==='edit'?plant:null} onCancel={()=>setEditing(null)}
        onDone={id=>{setEditing(null);setSelected(id);setTick(t=>t+1);}}/>}

      {data.plants.length?<section className="price-card">
        <div className="price-section-head"><h2>电厂对比</h2><span>只统计各电厂都已结算的 {Math.max(...data.plants.map(p=>p.compare.days))} 天，单位元</span></div>
        <div className="price-table-wrap"><table className="price-table vpp-table">
          <thead><tr><th>名称</th><th>规模</th><th>现货收益</th><th>扣损耗和运维</th><th>达到理论上限</th><th>亏损天数</th><th>估算回本</th></tr></thead>
          <tbody>{data.plants.map(p=><tr key={p.id} className={p.id===plant?.id?'selected':''}>
            <td><button onClick={()=>setSelected(p.id)} aria-pressed={p.id===plant?.id}>{p.params.name}</button></td>
            <td>{p.params.power_mw}MW / {p.params.capacity_mwh}MWh</td>
            <td>{money(p.compare.days?p.compare.revenue:null)}</td><td className={p.compare.net<0?'negative':''}>{money(p.compare.days?p.compare.net:null)}</td>
            <td>{percent(p.compare.capture)}</td><td>{p.compare.days?p.compare.loss_days:'—'}</td><td>{payback(p.compare)}</td></tr>)}</tbody>
        </table></div>
      </section>:<div className="price-empty">你还没有虚拟电厂。点右上角新建一个，会立即用已有数据回放。</div>}

      {plant&&<section className="price-card">
        <div className="price-section-head"><h2>{plant.params.name}</h2><button className="vpp-link" onClick={()=>setEditing('edit')}>修改参数</button></div>
        <dl className="price-stats vpp-stats">
          <div><dt>已结算</dt><dd>{plant.summary.days}<small>天，实盘 {plant.live.days} 天</small></dd></div>
          <div><dt>扣损耗和运维</dt><dd className={plant.summary.net<0?'negative':''}>{money(plant.summary.days?plant.summary.net:null)}<small>元</small></dd></div>
          <div><dt>实盘部分</dt><dd className={plant.live.net<0?'negative':''}>{money(plant.live.days?plant.live.net:null)}<small>元</small></dd></div>
          <div><dt>投资额（按假设单价）</dt><dd>{money(plant.summary.capex)}<small>元</small></dd></div>
          <div><dt>估算回本</dt><dd>{payback(plant.summary)}</dd></div>
        </dl>
        <Cumulative items={items}/>
        {!items.length&&<div className="price-chart-empty">正在回放历史数据，通常一两分钟内出结果。</div>}
      </section>}

      {plant&&item&&<section className="price-card">
        <div className="price-section-head"><h2>{shortDate(item.date)}的计划 <Kind kind={item.kind}/></h2>
          <div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(items[index-1].date)}>前一天</button>
            <select aria-label="选择日期" value={shown} onChange={e=>setDate(e.target.value)}>{[...items].reverse().map(i=><option key={i.date} value={i.date}>{i.date}</option>)}</select>
            <button disabled={index>=items.length-1} onClick={()=>setDate(items[index+1].date)}>后一天</button></div></div>
        <dl className="price-stats vpp-stats">
          <div><dt>状态</dt><dd className="text">{statusText(item)}</dd></div>
          <div><dt>预计利润</dt><dd>{money(item.expected)}<small>元</small></dd></div>
          <div><dt>实际利润</dt><dd className={(item.profit??0)<0?'negative':''}>{money(item.profit)}<small>元</small></dd></div>
          <div><dt>理论上限</dt><dd>{money(item.optimal)}<small>元</small></dd></div>
          <div><dt>放电量</dt><dd>{item.discharge_mwh.toFixed(2)}<small>MWh</small></dd></div>
        </dl>
        {day&&day.date===shown?<><DayChart day={day}/>
          <p className="price-note">{day.kind==='live'?`计划生成于 ${day.created_at.slice(0,16).replace('T',' ')}，之后未改动。`:'事后回放：只使用当时应该已知的数据，但不是提前锁定的结果。'}
            {`采用${modelName(day.model)}的预测。`}{day.train_days>0&&`模型训练样本 ${day.train_days} 天。`}</p></>:<div className="price-chart-empty">读取中…</div>}
      </section>}

      {plant&&items.length>0&&<section className="price-card">
        <div className="price-section-head"><h2>逐日账本</h2><span>利润已扣电池损耗，单位元</span></div>
        <div className="price-table-wrap vpp-ledger"><table className="price-table vpp-table">
          <thead><tr><th>日期</th><th>类型</th><th>采用预测</th><th>预计</th><th>实际</th><th>理论上限</th><th>状态</th></tr></thead>
          <tbody>{[...items].reverse().map(i=><tr key={i.date} className={i.date===shown?'selected':''}>
            <td><button onClick={()=>setDate(i.date)}>{i.date}</button></td><td><Kind kind={i.kind}/></td><td>{modelName(i.model)}</td><td>{money(i.expected)}</td>
            <td className={(i.profit??0)<0?'negative':''}>{money(i.profit)}</td><td>{money(i.optimal)}</td><td>{statusText(i)}</td></tr>)}</tbody>
        </table></div>
      </section>}

      <p className="price-source">电价数据 {data.data.first??'—'} 至 {data.data.last??'—'}，共 {data.data.days} 天{data.data.missing.length?`；缺 ${data.data.missing.map(shortDate).join('、')}`:''}{data.data.incomplete.length?`；不完整 ${data.data.incomplete.map(shortDate).join('、')}`:''}。气象数据来自 <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>。<br/>
        研究模拟：你的电厂和账本只有自己能看到。全部电量按全省实时均价结算，未计输配电费、市场准入和偏差考核等；回本年限由少量天数外推，不构成投资依据。电价来自第三方非公开接口，未经官方核验。</p>
    </>}
  </main>;
}

function AuthForm({onDone}:{onDone:(email:string)=>void}){
  const [mode,setMode]=useState<'login'|'register'>('login'),[email,setEmail]=useState(''),[password,setPassword]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const register=mode==='register';
  const submit=async(event:FormEvent)=>{event.preventDefault();setBusy(true);setError('');
    try{onDone((await send('POST',register?'/api/auth/register':'/api/auth/login',{email,password})).email);}
    catch(e){setError((e as Error).message);setBusy(false);}};
  return <main className="price-page vpp-page">
    <header className="price-heading"><div>
      <div className="price-eyebrow">江苏 · 研究模拟</div><h1>储能虚拟电厂</h1>
      <p>登录后创建自己的虚拟电厂，查看电价预测、充放电计划和每日收益。其他栏目无需登录。</p></div></header>
    <form className="price-card vpp-auth" onSubmit={submit}>
      <div className="vpp-switch" role="tablist">{([['login','登录'],['register','注册']] as const).map(([id,label])=><button type="button" role="tab" aria-selected={mode===id} key={id} className={mode===id?'active':''} onClick={()=>{setMode(id);setError('');}}>{label}</button>)}</div>
      <div className="vpp-fields">
        <label className="wide">邮箱<input required type="email" autoComplete="email" maxLength={254} value={email} onChange={e=>setEmail(e.target.value)}/></label>
        <label className="wide">密码{register&&<small>至少 8 位</small>}<input required type="password" autoComplete={register?'new-password':'current-password'} minLength={register?8:undefined} maxLength={128} value={password} onChange={e=>setPassword(e.target.value)}/></label>
      </div>
      {error&&<p className="vpp-error" role="alert">{error}</p>}
      <div className="vpp-actions"><button type="submit" className="vpp-primary" disabled={busy}>{register?'注册并登录':'登录'}</button></div>
      <p className="price-note">{register?'暂不验证邮箱，请记住密码，目前无法找回。':'还没有账号？切换到“注册”。'}</p>
    </form>
  </main>;
}

export default function VppPage(){
  // undefined：正在确认登录状态；null：未登录
  const [email,setEmail]=useState<string|null|undefined>(undefined);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<{email:string}>('/api/auth/me',{signal:abort.signal,retries:1}).then(v=>setEmail(v.email)).catch(e=>{if(!abort.signal.aborted)setEmail(null);});
    return()=>abort.abort();},[]);
  if(email===undefined)return <main className="price-page vpp-page"><div className="price-empty">读取中…</div></main>;
  if(email===null)return <AuthForm onDone={setEmail}/>;
  return <VppApp key={email} email={email} onLogout={()=>setEmail(null)}/>;
}
