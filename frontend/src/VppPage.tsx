import {useEffect,useState} from 'react';
import type {FormEvent,PointerEvent} from 'react';
import './price.css';
import './vpp.css';
import {fetchJson,RequestError} from './net';

type ModelId='naive'|'ridge'|'boost'|'blend';
type Params={name:string;power_mw:number;capacity_mwh:number;charge_efficiency:number;discharge_efficiency:number;soc_min:number;soc_max:number;max_cycles:number;degradation_cost:number;capex_per_kwh:number;om_rate:number;capacity_price:number;ancillary_income:number;discharge_subsidy:number;charge_fee:number;transmission_fee:number;aux_price:number};
type AnnualBreakdown={spot:number;aux:number;subsidy:number;capacity:number;ancillary_fixed:number;fee:number;trans:number;om:number};
type PolicyPreview={capacity_price_mid:number;capacity_year_low:number;capacity_year_high:number;capacity_year_mid:number;capacity_4h_low:number;capacity_4h_high:number;aux_year_ref:number};
type ZoneScenario={id:string;name:string;factor:number;note:string;spot_year:number;annual_cash:number;payback_years:number|null};
type Econ={target_years:number;daily_market:number;ancillary_day:number;market_year:number;om_year:number;capacity_year:number;duration_hours:number;coal_benchmark:number;policy_capacity_low:number;policy_capacity_high:number;annual_breakdown:AnnualBreakdown;policy_preview:PolicyPreview;zones:ZoneScenario[];breakeven_capacity:number;capacity_for_target:number;capex_for_target:number};
type Summary={days:number;live_days:number;revenue:number;aux_income:number;subsidy:number;fee_cost:number;trans_cost:number;degradation:number;om:number;net:number;optimal:number;capture:number|null;spot_profit:number;classic_profit:number|null;classic_loss_days:number;algo_gain:number|null;loss_days:number;capex:number;annual_cash:number|null;payback_years:number|null;other:number;fixed_income:number;econ:Econ|null};
type Strategy='fixed'|'bid'|'rolling';
type BidTier={share:number;pc:number|null;pd:number|null;idle:boolean};
type Bid={pc:number|null;pd:number|null;tiers?:BidTier[];expected:number;scenarios:number;source:'ensemble'|'history'|'point';idle:boolean};
type Plant={id:number;params:Params;strategies:Record<Strategy,{summary:Summary;compare:Summary;live:Summary}>};
type Accuracy={days:number;mae:Record<ModelId,number|null>};
type Overview={active_model:ModelId;plants:Plant[];models:{id:ModelId;name:string}[];accuracy:{day_ahead:Accuracy;real_time:Accuracy};rolling_accuracy:RollingAccuracy;ensemble:{days:number;first:string|null;last:string|null};data:{first:string|null;last:string|null;days:number;missing:string[];incomplete:string[]};status:{last_run_at:string|null;error:string};email:string};
type RollingAccuracy={days:number;buckets:string[];models:Record<ModelId,Record<string,{mae:number;day_before_mae:number}|null>>};
type RollingDay={date:string;dates:string[];is_today:boolean;cutoffs:number[];models:Partial<Record<ModelId,Record<string,{kind:'live'|'replay';created_at:string;train_days:number;price:(number|null)[]}>>>;day_ahead:(number|null)[];actual:(number|null)[]};
type Item={strategy:Strategy;bid:Bid|null;market:'day_ahead'|'real_time';model:ModelId;date:string;kind:'live'|'replay';status:'planned'|'settled'|'missing';preliminary:boolean;charge_mwh:number;discharge_mwh:number;expected:number;profit:number|null;optimal:number|null;da_revenue?:number|null;rt_revenue?:number|null};
type Curves={day_ahead:(number|null)[];real_time:(number|null)[]};
type ForecastDay={date:string;dates:string[];models:Partial<Record<ModelId,Curves&{kind:'live'|'replay';created_at:string;train_days:number}>>;actual:Curves};
type DayDetail={strategy:Strategy;bid:Bid|null;cleared:boolean;market:'day_ahead'|'real_time';model:ModelId;date:string;kind:'live'|'replay';created_at:string;params:Params;init_soc?:number;da_charge?:number[];da_discharge?:number[];train_days:number;predicted:Curves;actual:Curves;charge:number[];discharge:number[];soc:number[]};

const COLORS={predicted:'#27787b',actual:'#c6904c',charge:'#6f9fc4',discharge:'#c0705a'};
const STRATEGIES:Strategy[]=['fixed','bid','rolling'];
const STRATEGY_NAMES:Record<Strategy,string>={fixed:'固定计划',bid:'阶梯报价',rolling:'双市场滚动'};
const SOURCE_TEXT={ensemble:'IFS 集合预报 + 历史误差',history:'历史预测误差',point:'仅点预测，历史不足'};
const bidText=(b:Bid)=>{
  if(b.idle)return '预计价差不够，选择不参与';
  const active=(b.tiers??[]).filter(t=>!t.idle&&t.pc!=null&&t.pd!=null);
  if(active.length>=2)return active.map((t,i)=>`${i===0?'基荷段':'尖峰段'}(${Math.round(t.share*100)}%) ≤${Math.round(t.pc!)} 充 / ≥${Math.round(t.pd!)} 放`).join('；')+'（元/MWh）';
  return b.pc==null||b.pd==null?'不设阈值，按市场出清':`价格 ≤ ${Math.round(b.pc)} 愿意充，≥ ${Math.round(b.pd)} 愿意放（元/MWh）`;
};
const DEFAULTS:Params={name:'',power_mw:1,capacity_mwh:2,charge_efficiency:.92,discharge_efficiency:.92,soc_min:.05,soc_max:.95,max_cycles:1,degradation_cost:50,capex_per_kwh:1000,om_rate:.02,capacity_price:0,ancillary_income:0,discharge_subsidy:0,charge_fee:0,transmission_fee:0,aux_price:0};
// scale：页面按百分数或元/kWh 填写，接口按小数或元/MWh 保存。
const FIELDS:{key:Exclude<keyof Params,'name'>;label:string;unit:string;scale?:number;min:number;max:number;group:string}[]=[
  {key:'power_mw',label:'充放电功率',unit:'MW',min:.01,max:1000,group:'储能'},
  {key:'capacity_mwh',label:'额定容量',unit:'MWh',min:.01,max:4000,group:'储能'},
  {key:'charge_efficiency',label:'充电效率',unit:'%',scale:100,min:50,max:100,group:'储能'},
  {key:'discharge_efficiency',label:'放电效率',unit:'%',scale:100,min:50,max:100,group:'储能'},
  {key:'soc_min',label:'电量下限',unit:'%',scale:100,min:0,max:95,group:'运行限制'},
  {key:'soc_max',label:'电量上限',unit:'%',scale:100,min:5,max:100,group:'运行限制'},
  {key:'max_cycles',label:'每天最多循环',unit:'次',min:.1,max:4,group:'运行限制'},
  {key:'capacity_price',label:'容量电价',unit:'元/kW·年',min:0,max:1000,group:'收入与费用'},
  {key:'ancillary_income',label:'调频等固定收入',unit:'元/kW·年',min:0,max:1000,group:'收入与费用'},
  {key:'aux_price',label:'闲置爬坡/调频补偿',unit:'元/MW·h',min:0,max:500,group:'收入与费用'},
  {key:'discharge_subsidy',label:'放电补贴',unit:'元/kWh 放电',scale:.001,min:0,max:2,group:'收入与费用'},
  {key:'charge_fee',label:'线损及系统运行费',unit:'元/kWh 充电',scale:.001,min:0,max:1,group:'收入与费用'},
  {key:'transmission_fee',label:'输配电价（充缴放退）',unit:'元/kWh',scale:.001,min:0,max:1,group:'收入与费用'},
  {key:'degradation_cost',label:'电池损耗成本',unit:'元/MWh 放电',min:0,max:2000,group:'成本'},
  {key:'capex_per_kwh',label:'投资单价',unit:'元/kWh',min:0,max:10000,group:'成本'},
  {key:'om_rate',label:'年运维费',unit:'% 投资额',scale:100,min:0,max:20,group:'成本'},
];

const money=(v:number|null|undefined)=>v==null?'—':Math.abs(v)>=10000?`${(v/10000).toFixed(2)} 万`:v.toFixed(0);
const percent=(v:number|null|undefined)=>v==null?'—':`${(v*100).toFixed(0)}%`;
const payback=(s:Summary)=>!s.days?'—':s.payback_years==null?'无法回本':s.payback_years>50?'超过 50 年':`${s.payback_years.toFixed(1)} 年`;
const shortDate=(s:string)=>`${Number(s.slice(5,7))}月${Number(s.slice(8,10))}日`;
const slotTime=(i:number)=>{const m=i*15;return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`;};
const statusText=(i:Item)=>i.status==='planned'?'待结算':i.status==='missing'?`缺${i.market==='day_ahead'?'日前':'实时'}价`:i.preliminary?'已结算（价格待确认）':'已结算';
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
  const [values,setValues]=useState<Record<string,string>>(()=>Object.fromEntries(FIELDS.map(f=>[f.key,String(+((initial[f.key]??0)*(f.scale??1)).toFixed(4))])));
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[confirming,setConfirming]=useState(false);
  const run=async(action:()=>Promise<number|null>)=>{setBusy(true);setError('');
    try{const id=await action();onDone(id);}catch(e){setError((e as Error).message);setBusy(false);}};
  const applyJiangsuPreset=()=>{
    const pw=Math.max(.01,Number(values.power_mw)||1),cap=Math.max(.01,Number(values.capacity_mwh)||2);
    const dur=cap/pw,capPrice=Math.round(165*Math.min(1,dur/5)*10)/10;
    setValues({...values,capacity_price:String(capPrice),charge_fee:'0.0851',transmission_fee:'0.1351',aux_price:'15',discharge_subsidy:'0'});
  };
  const clearPolicyPreset=()=>setValues({...values,capacity_price:'0',ancillary_income:'0',aux_price:'0',discharge_subsidy:'0',charge_fee:'0',transmission_fee:'0'});
  const submit=(event:FormEvent)=>{event.preventDefault();
    const body:any={name};for(const f of FIELDS)body[f.key]=Number(values[f.key])/(f.scale??1);
    run(async()=>(await send(plant?'PUT':'POST',plant?`/api/vpp/plants/${plant.id}`:'/api/vpp/plants',body)).id);};
  return <form className="price-card vpp-form" onSubmit={submit}>
    <div className="price-section-head"><h2>{plant?'修改虚拟电厂':'新建虚拟电厂'}</h2><span>{plant?'保存后回放结果按新参数重算，已锁定的实盘计划不变':'创建后会用已有数据自动回放'}</span></div>
    <div className="vpp-fields">
      <label className="wide">名称<input required maxLength={30} value={name} onChange={e=>setName(e.target.value)} placeholder="例如：苏州 1MW 储能"/></label>
    </div>
    {['储能','运行限制','收入与费用','成本'].map(group=><fieldset key={group}><legend>{group}{group==='收入与费用'&&<span className="vpp-preset-bar"><button type="button" className="vpp-link" onClick={applyJiangsuPreset}>填入江苏 2026 政策参考值</button> · <button type="button" className="vpp-link" onClick={clearPolicyPreset}>清零（纯现货）</button></span>}</legend><div className="vpp-fields">
      {FIELDS.filter(f=>f.group===group).map(f=><label key={f.key}><span>{f.label}<small>{f.unit}</small></span><input required type="number" step="any" min={f.min} max={f.max} value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}/></label>)}
    </div></fieldset>)}
    <p className="price-note">江苏 2026 参考值依据：发改价格〔2026〕114 号文容量电价（2026 年江苏煤电 165 元/kW·年 × 满功率放电时长÷5h 折算）、第四监管周期 220kV 单一制电度输配电价 0.1351 元/kWh（充电缴纳、放电等电量退减，仅损耗差额不退）、上网线损 0.0117 + 系统运行费 0.0734 = 0.0851 元/kWh，以及《江苏电力爬坡辅助服务市场实施细则（2026版）》闲置时段爬坡/调频容量保守参考 15 元/MW·h。</p>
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
  const [hover,setHover]=useState<number|null>(null),[kind,setKind]=useState<'real_time'|'day_ahead'>(day.strategy==='rolling'?'real_time':day.market);
  const predicted=day.strategy==='rolling'&&kind==='real_time'?day.actual.day_ahead:day.predicted[kind],actual=day.actual[kind];
  const activeTiers=(day.bid?.tiers??[]).filter(t=>!t.idle&&t.pc!=null&&t.pd!=null);
  const marks:[string,number][]=day.bid&&!day.bid.idle&&kind==='day_ahead'?(activeTiers.length>=2?activeTiers.flatMap((t,i)=>[[`${i===0?'基荷':'尖峰'}充电阈值`,t.pc!],[`${i===0?'基荷':'尖峰'}放电阈值`,t.pd!]] as [string,number][]):day.bid.pc!=null&&day.bid.pd!=null?[['充电阈值',day.bid.pc],['放电阈值',day.bid.pd]]:[]):[];
  const values=[...predicted,...actual,...marks.map(m=>m[1])].filter((v):v is number=>v!=null);
  const pad=Math.max((Math.max(...values)-Math.min(...values))*.08,5),lo=Math.floor((Math.min(...values)-pad)/50)*50,hi=Math.ceil((Math.max(...values)+pad)/50)*50;
  const x=(i:number)=>(i+.5)/96*100,y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const path=(list:(number|null)[])=>{let d='',open=false;list.forEach((v,i)=>{if(v==null){open=false;return;}d+=`${open?'L':'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;open=true;});return d.trim();};
  const peak=day.params.power_mw*.25;
  const initSoc=day.init_soc??day.params.soc_min;
  const pick=(e:PointerEvent<HTMLDivElement>)=>{const r=e.currentTarget.getBoundingClientRect();setHover(Math.min(95,Math.max(0,Math.floor((e.clientX-r.left)/r.width*96))));};
  const guide=hover!=null&&<span className="price-guide" style={{left:`${x(hover)}%`}}/>;
  const events={onPointerMove:pick,onPointerDown:pick,onPointerLeave:()=>setHover(null)};
  return <>
    <div className="price-legend">
      <div className="vpp-switch">{([['day_ahead','日前价'],['real_time','实时价']] as const).map(([id,label])=><button key={id} className={kind===id?'active':''} aria-pressed={kind===id} onClick={()=>setKind(id)}>{label}</button>)}</div>
      <span><i className="vpp-dashed"/>{day.strategy==='rolling'&&kind==='real_time'?'实际日前价':'预测'}</span><span><i style={{background:COLORS.actual}}/>实际</span><span><i style={{background:COLORS.charge}}/>充电</span><span><i style={{background:COLORS.discharge}}/>放电</span>
      <em>{day.strategy==='bid'&&kind==='day_ahead'?`${bidText(day.bid!)} · 虚线为阈值`:day.strategy==='rolling'?'日前合约按日前价结算，日内滚动调整偏差按实时价结算 · 元/MWh':kind===day.market?(day.market==='day_ahead'?'计划按这条日前价预测制定（支持跨日蓄电），按实际日前价结算 · 元/MWh':'该计划按实时价预测制定并结算 · 元/MWh'):(day.market==='day_ahead'?'实时价不参与固定计划结算，仅供对照 · 元/MWh':'日前价仅供对照 · 元/MWh')}</em>
    </div>
    <div className="vpp-chart">
      <div className="price-chart-y">{[hi,(hi+lo)/2,lo].map(t=><span key={t} style={{top:`${y(t)}%`}}>{t}</span>)}</div>
      <div className="price-chart-plot vpp-prices" {...events}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="预测与实际电价">
          {[hi,(hi+lo)/2,lo].map(t=><path key={t} d={`M0 ${y(t)}H100`} className="price-grid" vectorEffect="non-scaling-stroke"/>)}
          {marks.map(([name,v])=><path key={name} d={`M0 ${y(v)}H100`} className="vpp-threshold" vectorEffect="non-scaling-stroke"><title>{name} {Math.round(v)}</title></path>)}
          <path d={path(actual)} stroke={COLORS.actual} className="price-line" vectorEffect="non-scaling-stroke"/>
          <path d={path(predicted)} stroke={COLORS.predicted} className="price-line vpp-predicted" vectorEffect="non-scaling-stroke"/>
        </svg>
        {guide}
        {hover!=null&&<div className="price-tip" style={{left:`${x(hover)}%`,transform:`translateX(${hover>70?'-100%':hover<25?'0':'-50%'})`}}>
          <strong>{slotTime(hover)}–{slotTime(hover+1)}</strong>
          <span>{day.strategy==='rolling'&&kind==='real_time'?'日前':'预测'} {predicted[hover]?.toFixed(1)??'—'} · 实际 {actual[hover]?.toFixed(1)??'—'}</span>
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
          <path d={`M0,${(100-initSoc*100).toFixed(2)} `+day.soc.map((s,i)=>`L${(i+1)/96*100},${(100-s*100).toFixed(2)}`).join(' ')} stroke={COLORS.predicted} className="price-line" vectorEffect="non-scaling-stroke"/>
        </svg>{guide}
      </div>
      <div className="price-chart-x">{[0,3,6,9,12,15,18,21,24].map(h=><span key={h} className={h%6?'minor':''} style={{left:`${h/24*100}%`}}>{String(h).padStart(2,'0')}:00</span>)}</div>
    </div>
    {!day.charge.some(v=>v>0)&&!day.discharge.some(v=>v>0)&&<p className="price-note">这一天价差覆盖不了效率、损耗或辅助服务机会成本，电能量保持静默{day.params.aux_price>0?'（全部可用功率留给爬坡/调频辅助服务）':''}。</p>}
  </>;
}

const CAPEX_GRID=[400,600,800,1000,1200],CAP_GRID=[0,100,200,300,400];
const yuan=(v:number)=>v.toLocaleString('zh-CN',{maximumFractionDigits:0});

// 盈亏测算与政策收益拆解：用已结算日子的日均收益外推全年，展示政策贡献、苏北/苏南分区情景及回本门槛。
function Economics({plant,summary,strategy}:{plant:Plant;summary:Summary;strategy:Strategy}){
  const e=summary.econ,p=plant.params;
  if(!e||!summary.days)return null;
  const kw=p.power_mw*1000,kwh=p.capacity_mwh*1000;
  const payback=(capex:number,cap:number)=>{const annual=e.market_year+cap*kw-capex*kwh*p.om_rate;return annual>0?capex*kwh/annual:Infinity;};
  const cell=(v:number|null)=>v==null||v>50?'—':`${v.toFixed(1)} 年`;
  const tier=(v:number)=>v<=e.target_years?'good':v<=2*e.target_years?'ok':'';
  const nowAnnual=summary.annual_cash;
  const bd=e.annual_breakdown,pp=e.policy_preview;
  const signed=(v:number)=>v>0?`+${money(v)}`:money(v);
  return <section className="price-card">
    <div className="price-section-head"><h2>盈亏测算与江苏政策收益拆解 · {STRATEGY_NAMES[strategy]}</h2><span>基于已结算 {summary.days} 天外推全年，单位元/年</span></div>
    <dl className="price-stats vpp-stats">
      <div><dt title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额">日均市场收益</dt><dd>{yuan(e.daily_market)}<small>元/天</small></dd></div>
      <div><dt>年固定收入</dt><dd>{money(e.capacity_year+e.ancillary_day*365)}<small>容量电价等</small></dd></div>
      <div><dt>年运维费</dt><dd>{money(e.om_year)}</dd></div>
      <div><dt title="不扣电池损耗（损耗相当于投资的折旧，不重复计入）">年净现金流</dt><dd className={(nowAnnual??0)<0?'negative':''}>{money(nowAnnual)}</dd></div>
      <div><dt>回本年限</dt><dd>{payback(p.capex_per_kwh,p.capacity_price)>50?'无法回本':`${payback(p.capex_per_kwh,p.capacity_price).toFixed(1)} 年`}</dd></div>
    </dl>

    <div className="vpp-split-grid">
      <div className="price-table-wrap vpp-subtable"><table className="price-table">
        <caption>年化收益与政策构成拆解（元/年）</caption>
        <thead><tr><th>收支项目</th><th>当前配置外推</th><th>江苏 2026 政策参考说明</th></tr></thead>
        <tbody>
          <tr><td>现货电能量套利</td><td className={bd.spot<0?'negative':'best'}>{signed(bd.spot)}</td><td className="vpp-desc">当前策略实测外推{summary.algo_gain!=null?`（较传统午充晚放同期 +${money(summary.algo_gain)} 元）`:''}</td></tr>
          <tr><td>闲置切调频/爬坡辅助服务</td><td className={bd.aux>0?'best':''}>{bd.aux>0?signed(bd.aux):'0（未启用）'}</td><td className="vpp-desc">平盘日/闲置功率切 AGC 与 2026 爬坡市场，保守参考约 <b>{money(pp.aux_year_ref)}</b>/年（秋冬可达现货 3–5 倍）</td></tr>
          <tr><td>114 号文容量电价底薪</td><td className={bd.capacity>0?'best':''}>{bd.capacity>0?signed(bd.capacity):'0（未启用）'}</td><td className="vpp-desc">当前 {e.duration_hours}h 折算约 <b>{money(pp.capacity_year_low)}–{money(pp.capacity_year_high)}</b>/年（4h 约 {money(pp.capacity_4h_low)}–{money(pp.capacity_4h_high)}/年）</td></tr>
          {(bd.subsidy>0||bd.ancillary_fixed>0)&&<tr><td>补贴与其他固定收入</td><td className="best">{signed(bd.subsidy+bd.ancillary_fixed)}</td><td className="vpp-desc">放电补贴 + 固定调频年收入</td></tr>}
          <tr><td>线损、系统运行费与输配差额</td><td className={bd.fee+bd.trans>0?'negative':''}>{bd.fee+bd.trans>0?`-${money(bd.fee+bd.trans)}`:'0（未计入）'}</td><td className="vpp-desc">114 号文：充电缴线损+系统运行费，输配电价充缴放退（仅损耗差额不退）</td></tr>
          <tr><td>年运维费（{(p.om_rate*100).toFixed(1)}%）</td><td className="negative">-{money(bd.om)}</td><td className="vpp-desc">按投资额 {money(summary.capex)} 元折算</td></tr>
        </tbody>
      </table></div>

      <div className="price-table-wrap vpp-subtable"><table className="price-table">
        <caption>江苏分区电价情景对照（苏北 vs 全省 vs 苏南）</caption>
        <thead><tr><th>选址区域情景</th><th>峰谷差系数</th><th>年现货收益</th><th>年净现金流</th><th>回本年限</th></tr></thead>
        <tbody>{e.zones.map(z=><tr key={z.id} className={z.id==='province'?'selected':''}>
          <td title={z.note}>{z.name}</td>
          <td>{z.factor.toFixed(2)}×</td>
          <td>{money(z.spot_year)}</td>
          <td className={z.annual_cash<0?'negative':'best'}>{money(z.annual_cash)}</td>
          <td>{cell(z.payback_years)}</td>
        </tr>)}</tbody>
      </table><p className="price-note">注：第三方电价数据源目前只提供全省均价（1.00×）；苏北新能源富集区午间更易出现超低价/零电价，苏南负荷中心晚峰稳、午谷略浅，表中按典型分区峰谷差系数做情景推演。</p></div>
    </div>

    <ul className="vpp-breakeven">
      <li>年净现金流转正，容量电价至少 <b>{yuan(e.breakeven_capacity)}</b> 元/kW·年{e.breakeven_capacity===0&&'（当前市场与辅助服务收入已覆盖运维）'}。</li>
      <li>{e.target_years} 年回本，容量电价至少 <b>{yuan(e.capacity_for_target)}</b> 元/kW·年；或在当前容量电价 {p.capacity_price} 下，投资单价不超过 <b>{yuan(e.capex_for_target)}</b> 元/kWh。</li>
      <li>按发改价格〔2026〕114 号文与 2026 年江苏煤电标准（<b>{e.coal_benchmark}</b> 元/kW·年），当前 <b>{e.duration_hours}h</b> 储能折算参考容量电价约 <b>{e.policy_capacity_low}–{e.policy_capacity_high}</b> 元/kW·年（对应最长净负荷高峰 4–6h）。</li>
    </ul>
    <div className="price-table-wrap vpp-grid"><table className="price-table">
      <caption>回本年限：投资单价（元/kWh）× 容量电价（元/kW·年）</caption>
      <thead><tr><th>投资单价＼容量电价</th>{CAP_GRID.map(c=><th key={c}>{c}</th>)}</tr></thead>
      <tbody>{CAPEX_GRID.map(x=><tr key={x}><th>{x}</th>{CAP_GRID.map(c=>{const v=payback(x,c);return <td key={c} className={tier(v)}>{cell(v)}</td>;})}</tr>)}</tbody>
    </table></div>
    <p className="price-note">绿色表示 {e.target_years} 年内回本，浅色表示 {2*e.target_years} 年内。表里已含你填的放电补贴、线损系统运行费、输配电价差额与爬坡/调频补偿，容量电价按列变化。样本集中在价差偏小的秋冬季，按 365 天外推可能偏低，迎峰度夏与春光季价差通常会更宽。</p>
  </section>;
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

const MODEL_COLORS:Record<ModelId,string>={naive:'#9aa9ad',ridge:'#6f9fc4',boost:'#27787b',blend:'#12464a'};
// 当天滚动预测里，基线是“直接用日前价当实时价”。
const ROLLING_NAMES:Record<ModelId,string>={naive:'日前价（基线）',ridge:'线性回归',boost:'梯度提升树',blend:'融合集成'};
const clockText=(iso:string)=>iso.slice(11,16);

// 当天实时价滚动预测：随新价格出来不断更新，预测当天尚未发生的时段。
function RollingPanel({data,tick}:{data:Overview;tick:number}){
  const [value,setValue]=useState<RollingDay|null>(null),[date,setDate]=useState(''),[cutoff,setCutoff]=useState(''),[hover,setHover]=useState<number|null>(null);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<RollingDay>('/api/vpp/rolling'+(date?`?date=${date}`:''),{signal:abort.signal}).then(setValue).catch(()=>{});
    return()=>abort.abort();},[date,tick]);
  useEffect(()=>setCutoff(''),[value?.date]);
  const accuracy=data.rolling_accuracy;
  const models=data.models.filter(m=>value?.models[m.id]);
  const chosen=value&&value.cutoffs.length?(value.cutoffs.map(String).includes(cutoff)?cutoff:String(value.cutoffs[value.cutoffs.length-1])):'';
  const k=Number(chosen||0);
  const lines=models.map(m=>({id:m.id,price:value!.models[m.id]![chosen]?.price??[]}));
  const meta=value?.models[data.active_model]?.[chosen]??models.map(m=>value!.models[m.id]![chosen]).find(Boolean);
  const all=[...(value?.day_ahead??[]),...(value?.actual??[]),...lines.flatMap(l=>l.price)].filter((v):v is number=>v!=null);
  const pad=all.length?Math.max((Math.max(...all)-Math.min(...all))*.08,5):0;
  const lo=all.length?Math.floor((Math.min(...all)-pad)/50)*50:0,hi=all.length?Math.ceil((Math.max(...all)+pad)/50)*50:1;
  const x=(i:number)=>(i+.5)/96*100,y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const path=(list:(number|null)[],from=0)=>{let d='',open=false;list.forEach((v,i)=>{if(v==null||i<from){open=false;return;}d+=`${open?'L':'M'}${x(i).toFixed(2)},${y(v).toFixed(2)} `;open=true;});return d.trim();};
  const pick=(e:PointerEvent<HTMLDivElement>)=>{const r=e.currentTarget.getBoundingClientRect();setHover(Math.min(95,Math.max(0,Math.floor((e.clientX-r.left)/r.width*96))));};
  const index=value?value.dates.indexOf(value.date):-1;
  const known=slotTime(k);

  return <section className="price-card">
    <div className="price-section-head"><h2>实时价 · 当天滚动预测{value?.date&&` · ${shortDate(value.date)}`}</h2>
      {value&&value.dates.length>0&&<div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(value.dates[index-1])}>前一天</button>
        <select aria-label="选择滚动预测日期" value={value.date} onChange={e=>setDate(e.target.value)}>{[...value.dates].reverse().map(d=><option key={d} value={d}>{d}</option>)}</select>
        <button disabled={index>=value.dates.length-1} onClick={()=>setDate(value.dates[index+1])}>后一天</button></div>}</div>
    <p className="vpp-lead">{value?.is_today?'每隔 15–25 分钟拉一次江苏最新分时价，已出的实时价进入模型后，重新预测当天剩余时段。':'选中日期的历史回放：每隔 2 小时模拟一次更新，只使用当时已知的信息。'}</p>
    {!value||!value.cutoffs.length?<div className="price-chart-empty">{value?'这一天还没有滚动预测。需要当天日前价、气象和至少 8 个历史日，满足后几分钟内生成。':'读取中…'}</div>:<>
      <div className="price-legend">
        <label className="vpp-version">预测版本<select value={chosen} onChange={e=>setCutoff(e.target.value)}>{[...value.cutoffs].reverse().map(c=><option key={c} value={c}>已知到 {slotTime(c)}</option>)}</select></label>
        {lines.map(l=><span key={l.id}><i style={{background:MODEL_COLORS[l.id]}}/>{ROLLING_NAMES[l.id]}</span>)}<span><i style={{background:COLORS.actual}}/>实际实时价</span>
        <em>{meta&&<><Kind kind={meta.kind}/> {value.is_today&&chosen===String(value.cutoffs[value.cutoffs.length-1])?`更新于 ${clockText(meta.created_at)}`:`生成于 ${meta.created_at.slice(5,16).replace('T',' ')}`} · </>}元/MWh</em>
      </div>
      <div className="price-chart">
        <div className="price-chart-y">{[hi,(hi+lo)/2,lo].map(t=><span key={t} style={{top:`${y(t)}%`}}>{t}</span>)}</div>
        <div className="price-chart-plot" onPointerMove={pick} onPointerDown={pick} onPointerLeave={()=>setHover(null)}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="当天实时价滚动预测">
            {[hi,(hi+lo)/2,lo].map(t=><path key={t} d={`M0 ${y(t)}H100`} className="price-grid" vectorEffect="non-scaling-stroke"/>)}
            <path d={path(value.day_ahead)} stroke="#9aa9ad" className="price-line vpp-predicted" vectorEffect="non-scaling-stroke"/>
            {lines.map(l=><path key={l.id} d={path(l.price,k)} stroke={MODEL_COLORS[l.id]} className={`price-line${l.id===data.active_model?' vpp-chosen':''}`} vectorEffect="non-scaling-stroke"/>)}
            <path d={path(value.actual)} stroke={COLORS.actual} className="price-line" vectorEffect="non-scaling-stroke"/>
          </svg>
          {k>0&&k<96&&<span className="vpp-now" style={{left:`${k/96*100}%`}}><b>{known}</b></span>}
          {hover!=null&&<><span className="price-guide" style={{left:`${x(hover)}%`}}/>
            <div className="price-tip" style={{left:`${x(hover)}%`,transform:`translateX(${hover>70?'-100%':hover<25?'0':'-50%'})`}}>
              <strong>{slotTime(hover)}–{slotTime(hover+1)}</strong>
              <span><i style={{background:'#9aa9ad'}}/>日前价 {value.day_ahead[hover]?.toFixed(1)??'—'}</span>
              {lines.map(l=><span key={l.id}><i style={{background:MODEL_COLORS[l.id]}}/>{ROLLING_NAMES[l.id]} {hover>=k?l.price[hover]?.toFixed(1)??'—':'—'}</span>)}
              <span><i style={{background:COLORS.actual}}/>实际 {value.actual[hover]?.toFixed(1)??'—'}</span>
            </div></>}
        </div>
        <div className="price-chart-x">{[0,3,6,9,12,15,18,21,24].map(h=><span key={h} className={h%6?'minor':''} style={{left:`${h/24*100}%`}}>{String(h).padStart(2,'0')}:00</span>)}</div>
      </div>
    </>}
    <div className="price-table-wrap vpp-models"><table className="price-table vpp-table">
      <thead><tr><th>模型</th>{accuracy.buckets.map(b=><th key={b}>预测未来 {b}</th>)}</tr></thead>
      <tbody>{data.models.map(m=><tr key={m.id}><td>{ROLLING_NAMES[m.id]}</td>{accuracy.buckets.map(b=>{const v=accuracy.models[m.id]?.[b];
        const best=v!=null&&v.mae===Math.min(...data.models.map(n=>accuracy.models[n.id]?.[b]?.mae).filter((n):n is number=>n!=null));
        return <td key={b} className={best?'best':''}>{v==null?'—':<>{v.mae.toFixed(1)}{best&&'（最小）'}<small className="vpp-sub">提前一天 {v.day_before_mae.toFixed(1)}</small></>}</td>;})}</tr>)}</tbody>
    </table></div>
    <p className="price-note">误差为平均绝对误差，元/MWh，统计 {accuracy.days} 个已结束的日子；小字是同一批时段上“提前一天预测”的误差。当天最新的实时价可能含预出清值，之后会被修正。“双市场滚动”策略会结合已公布日前价与日内实时偏差滚动调整剩余时段计划。</p>
  </section>;
}

// 电价预测与电厂无关：对比各模型，并选择充放电计划采用哪一个。
function ForecastPanel({data,tick,onChanged}:{data:Overview;tick:number;onChanged:()=>void}){
  const [value,setValue]=useState<ForecastDay|null>(null),[date,setDate]=useState(''),[kind,setKind]=useState<'real_time'|'day_ahead'>('day_ahead');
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
    <div className="price-section-head"><h2>次日电价预测{value?.date&&` · ${shortDate(value.date)}`}</h2>
      {value&&value.dates.length>0&&<div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(value.dates[index-1])}>前一天</button>
        <select aria-label="选择预测日期" value={value.date} onChange={e=>setDate(e.target.value)}>{[...value.dates].reverse().map(d=><option key={d} value={d}>{d}</option>)}</select>
        <button disabled={index>=value.dates.length-1} onClick={()=>setDate(value.dates[index+1])}>后一天</button></div>}</div>
    {!values.length?<div className="price-chart-empty">还没有预测结果，后台计算完成后显示。</div>:<>
      <div className="price-legend">
        <div className="vpp-switch">{([['day_ahead','日前价（用于排计划）'],['real_time','实时价（提前一天）']] as const).map(([id,label])=><button key={id} className={kind===id?'active':''} aria-pressed={kind===id} onClick={()=>setKind(id)}>{label}</button>)}</div>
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
    <p className="price-note">误差为平均绝对误差，元/MWh，越小越好；日前价比较 {data.accuracy.day_ahead.days} 天，实时价比较 {data.accuracy.real_time.days} 天，样本少时排名容易变化。充放电计划使用日前价预测，所以日前价误差更重要。</p>
  </section>;
}

function VppApp({email,onLogout}:{email:string;onLogout:()=>void}){
  const [data,setData]=useState<Overview|null>(null),[error,setError]=useState(''),[tick,setTick]=useState(0);
  const [selected,setSelected]=useState<number|null>(null),[strategy,setStrategy]=useState<Strategy>('fixed'),[items,setItems]=useState<Item[]>([]),[date,setDate]=useState(''),[day,setDay]=useState<DayDetail|null>(null);
  const [editing,setEditing]=useState<'new'|'edit'|null>(null);
  const plant=data?.plants.find(p=>p.id===selected)??data?.plants[0]??null;
  // 刚创建或改参数后后台在回放，短间隔刷新直到出现结果。
  const cur=plant?.strategies[strategy];
  const computing=!!data?.plants.some(p=>!p.strategies.fixed.summary.days);
  useEffect(()=>{const timer=setTimeout(()=>setTick(t=>t+1),computing?8000:5*60000);return()=>clearTimeout(timer);},[tick,computing]);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<Overview>('/api/vpp/overview',{signal:abort.signal,timeout:30000}).then(v=>{setData(v);setError('');}).catch(e=>{if(abort.signal.aborted)return;if(e instanceof RequestError&&e.status===401)onLogout();else setError(e.message);});
    return()=>abort.abort();},[tick]);
  useEffect(()=>{setItems([]);setDate('');setDay(null);},[plant?.id,strategy]);
  useEffect(()=>{if(!plant)return;const abort=new AbortController();
    fetchJson<{items:Item[]}>(`/api/vpp/plants/${plant.id}?strategy=${strategy}`,{signal:abort.signal,timeout:30000}).then(v=>setItems(v.items)).catch(()=>{});
    return()=>abort.abort();},[plant?.id,strategy,tick]);
  const shown=items.some(i=>i.date===date)?date:items[items.length-1]?.date??'';
  useEffect(()=>{if(!plant||!shown){setDay(null);return;}const abort=new AbortController();
    fetchJson<DayDetail>(`/api/vpp/plants/${plant.id}/day?date=${shown}&strategy=${strategy}`,{signal:abort.signal}).then(setDay).catch(()=>{});
    return()=>abort.abort();},[plant?.id,shown,strategy,tick]);
  const modelName=(id:ModelId)=>data?.models.find(m=>m.id===id)?.name??id;
  const index=items.findIndex(i=>i.date===shown),item=items[index];

  return <main className="price-page vpp-page">
    <header className="price-heading">
      <div>
        <div className="price-eyebrow">江苏 · 研究模拟</div>
        <h1>储能虚拟电厂</h1>
        <p>先用气象预报（提前一天发布 + 日际差分）和历史电价预测次日价格；对比固定计划（含跨日蓄电）、两段式阶梯报价与“日前合约 + 实时滚动偏差”双市场滚动三种策略，并支持江苏 2026 容量电价、输配退减与爬坡/调频辅助服务协同测算。</p>
      </div>
      <div className="vpp-account">
        <span title={email}>{email}</span>
        <button onClick={async()=>{await fetch('/api/auth/logout',{method:'POST'}).catch(()=>{});onLogout();}}>退出</button>
        {data&&<button className="vpp-primary" onClick={()=>setEditing('new')}>新建虚拟电厂</button>}
      </div>
    </header>
    {!data?<div className="price-empty">{error||'读取中…'}</div>:<>
      {data.status.error&&<p className="vpp-error" role="status">{data.status.error}</p>}
      <RollingPanel data={data} tick={tick}/>
      <ForecastPanel data={data} tick={tick} onChanged={()=>setTick(t=>t+1)}/>
      {editing&&<PlantForm key={editing==='edit'?plant?.id:'new'} plant={editing==='edit'?plant:null} onCancel={()=>setEditing(null)}
        onDone={id=>{setEditing(null);setSelected(id);setTick(t=>t+1);}}/>}

      {data.plants.length?<section className="price-card">
        <div className="price-section-head"><h2>电厂与策略对比</h2><span>只统计都已结算的 {Math.max(...data.plants.flatMap(p=>STRATEGIES.map(st=>p.strategies[st].compare.days)))} 天，单位元</span></div>
        <p className="vpp-lead">固定计划：用日前预测价排好时段并支持深夜低谷跨日蓄电。阶梯报价：按基荷段(70%) + 尖峰段(30%)申报分段量价阈值，由市场按实际日前价出清。双市场滚动：日前锁定合约按日前价结算，日内根据已出实时价滚动重优化，偏差电量按实时价结算。净收益 = 现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 电池损耗 − 运维。</p>
        <div className="price-table-wrap"><table className="price-table vpp-table">
          <thead><tr><th>名称</th><th>策略</th><th>规模</th><th>现货收益</th><th title="当前策略纯现货扣损耗利润 − 传统固定时段（11:00-13:30充、17:00-19:30放）同期利润">较传统午充晚放</th><th title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 损耗 − 运维">净收益</th><th>达理论上限</th><th>亏损天数</th><th>估算回本</th></tr></thead>
          <tbody>{data.plants.flatMap(p=>STRATEGIES.map(st=>{const v=p.strategies[st].compare,on=p.id===plant?.id&&st===strategy;return <tr key={`${p.id}-${st}`} className={on?'selected':''}>
            <td><button onClick={()=>{setSelected(p.id);setStrategy(st);}} aria-pressed={on}>{p.params.name}</button></td><td>{STRATEGY_NAMES[st]}</td>
            <td>{p.params.power_mw}MW / {p.params.capacity_mwh}MWh</td>
            <td>{money(v.days?v.revenue:null)}</td>
            <td className={v.algo_gain==null?'':v.algo_gain>=0?'best':'negative'} title={v.classic_profit!=null?`传统固定午充晚放同期净利 ${money(v.classic_profit)} 元（亏损 ${v.classic_loss_days} 天）`:undefined}>{v.days&&v.algo_gain!=null?`${v.algo_gain>=0?'+':''}${money(v.algo_gain)}`:'—'}</td>
            <td className={v.net<0?'negative':''}>{money(v.days?v.net:null)}</td>
            <td>{percent(v.capture)}</td><td>{v.days?v.loss_days:'—'}</td><td>{payback(v)}</td></tr>;}))}</tbody>
        </table></div>
      </section>:<div className="price-empty">你还没有虚拟电厂。点右上角新建一个，会立即用已有数据回放。</div>}

      {plant&&<section className="price-card">
        <div className="price-section-head"><h2>{plant.params.name} · {STRATEGY_NAMES[strategy]}</h2>
          <div className="vpp-switch">{STRATEGIES.map(st=><button key={st} className={strategy===st?'active':''} aria-pressed={strategy===st} onClick={()=>setStrategy(st)}>{STRATEGY_NAMES[st]}</button>)}
            <button className="vpp-link" onClick={()=>setEditing('edit')}>修改参数</button></div></div>
        <dl className="price-stats vpp-stats">
          <div><dt>已结算</dt><dd>{cur!.summary.days}<small>天，实盘 {cur!.live.days} 天</small></dd></div>
          <div><dt title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 损耗 − 运维">净收益</dt><dd className={cur!.summary.net<0?'negative':''}>{money(cur!.summary.days?cur!.summary.net:null)}<small>元</small></dd></div>
          <div><dt>实盘部分</dt><dd className={cur!.live.net<0?'negative':''}>{money(cur!.live.days?cur!.live.net:null)}<small>元</small></dd></div>
          <div><dt>投资额（按假设单价）</dt><dd>{money(cur!.summary.capex)}<small>元</small></dd></div>
          <div><dt>估算回本</dt><dd>{payback(cur!.summary)}</dd></div>
        </dl>
        {cur!.summary.days>0&&cur!.summary.classic_profit!=null&&<div className="vpp-benchmark">
          <div><span>传统午充晚放（基线）</span><strong className={cur!.summary.classic_profit<0?'negative':''}>{money(cur!.summary.classic_profit)} 元</strong><small>11:00–13:30 充 / 17:00–19:30 放 · 亏损 {cur!.summary.classic_loss_days} 天</small></div>
          <div><span>当前算法纯现货净利</span><strong className={cur!.summary.spot_profit<0?'negative':'best'}>{money(cur!.summary.spot_profit)} 元</strong><small>较传统基线超额增收 {cur!.summary.algo_gain!=null?`${cur!.summary.algo_gain>=0?'+':''}${money(cur!.summary.algo_gain)} 元`:'—'}</small></div>
          <div><span>事后全知理论上限</span><strong>{money(cur!.summary.optimal)} 元</strong><small>日前完美套利捕获率 {percent(cur!.summary.capture)}</small></div>
        </div>}
        <Cumulative items={items}/>
        {!items.length&&<div className="price-chart-empty">正在回放历史数据，通常一两分钟内出结果。</div>}
      </section>}

      {plant&&cur&&<Economics plant={plant} summary={cur.summary} strategy={strategy}/>}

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
        {day&&day.date===shown?<><DayChart key={`${day.date}-${day.strategy}`} day={day}/>
          <p className="price-note">{day.kind==='live'?`计划生成于 ${day.created_at.slice(0,16).replace('T',' ')}，之后未改动。`:'事后回放：只使用当时应该已知的数据，严格屏蔽未来价格。'}
            {`采用${modelName(day.model)}的预测。`}{day.train_days>0&&`模型训练样本 ${day.train_days} 天。`}
            {day.strategy==='rolling'&&` 双市场滚动：日前锁定合约收益 ${money(item.da_revenue)} 元，日内实时偏差调整收益 ${money(item.rt_revenue)} 元。`}
            {day.bid&&` 阶梯报价：${bidText(day.bid)}；情景 ${day.bid.scenarios} 个（${SOURCE_TEXT[day.bid.source]}）。${day.cleared?'充放电为按实际日前价出清的结果。':'充放电为按预测价的预期出清，实际出清要等日前价公布。'}`}</p></>:<div className="price-chart-empty">读取中…</div>}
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

      <p className="price-source">电价数据 {data.data.first??'—'} 至 {data.data.last??'—'}，共 {data.data.days} 天{data.data.missing.length?`；缺 ${data.data.missing.map(shortDate).join('、')}`:''}{data.data.incomplete.length?`；不完整 ${data.data.incomplete.map(shortDate).join('、')}`:''}。IFS 集合预报已存 {data.ensemble.days} 天{data.ensemble.last?`（至 ${data.ensemble.last}）`:''}，过去的日子没有，情景只用历史误差。气象数据来自 <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>。<br/>
        研究模拟：你的电厂和账本只有自己能看到。固定计划严格执行、按全省日前均价结算，实时价不影响收益；阈值报价假设市场能按实际日前价为储能挑出最划算的时段，是乐观的上限，真实出清是否如此未核实；未计充电时的输配电费和线损、容量电价、调频收入、实时偏差与考核，也不考虑自身对价格的影响；回本年限由少量天数外推，不构成投资依据。电价来自第三方非公开接口，未经官方核验。</p>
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
