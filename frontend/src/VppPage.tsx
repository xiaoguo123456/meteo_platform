import {useEffect,useRef,useState} from 'react';
import type {FormEvent,PointerEvent,ReactNode} from 'react';
import './price.css';
import './vpp.css';
import {fetchJson,mutateJson,RequestError} from './net';
import StorageRankPanel from './StorageRankPanel';
import CustomSelect from './CustomSelect';
import LiveVppGridPlanCard from './LiveVppGridPlanCard';

type ModelId='naive'|'ridge'|'boost'|'blend';
type Params={name:string;power_mw:number;capacity_mwh:number;charge_efficiency:number;discharge_efficiency:number;soc_min:number;soc_max:number;max_cycles:number;degradation_cost:number;capex_per_kwh:number;om_rate:number;capacity_price:number;ancillary_income:number;discharge_subsidy:number;charge_fee:number;transmission_fee:number;aux_price:number};
type AnnualBreakdown={spot:number;aux:number;subsidy:number;capacity:number;ancillary_fixed:number;fee:number;trans:number;om:number};
type PolicyPreview={capacity_price_mid:number;capacity_year_low:number;capacity_year_high:number;capacity_year_mid:number;capacity_4h_low:number;capacity_4h_high:number;aux_year_ref:number};
type ZoneScenario={id:string;name:string;factor:number;note:string;spot_year:number;annual_cash:number;payback_years:number|null};
type Econ={target_years:number;daily_market:number;ancillary_day:number;market_year:number;om_year:number;capacity_year:number;duration_hours:number;coal_benchmark:number;policy_capacity_low:number;policy_capacity_high:number;annual_breakdown:AnnualBreakdown;policy_preview:PolicyPreview;zones:ZoneScenario[];breakeven_capacity:number;capacity_for_target:number;capex_for_target:number};
type Summary={days:number;live_days:number;revenue:number;aux_income:number;subsidy:number;fee_cost:number;trans_cost:number;degradation:number;om:number;net:number;optimal:number;capture:number|null;spot_profit:number;classic_profit:number|null;classic_loss_days:number;algo_gain:number|null;naive_profit:number|null;naive_loss_days:number;vs_naive_gain:number|null;loss_days:number;capex:number;annual_cash:number|null;payback_years:number|null;other:number;fixed_income:number;econ:Econ|null};
type Strategy='fixed'|'bid'|'rolling';
type BidTier={share:number;pc:number|null;pd:number|null;idle:boolean};
type Bid={pc:number|null;pd:number|null;tiers?:BidTier[];expected:number;scenarios:number;source:'ensemble'|'history'|'point';idle:boolean};
type Plant={id:number;params:Params;strategies:Record<Strategy,{summary:Summary;compare:Summary;live:Summary;items?:Item[]}>};
type Accuracy={days:number;mae:Record<ModelId,number|null>};
type Overview={active_model:ModelId;plants:Plant[];models:{id:ModelId;name:string}[];accuracy:{day_ahead:Accuracy;real_time:Accuracy};rolling_accuracy:RollingAccuracy;ensemble:{days:number;first:string|null;last:string|null};data:{first:string|null;last:string|null;days:number;missing:string[];incomplete:string[]};date_range?:{first:string|null;last:string|null};status:{last_run_at:string|null;error:string};email:string};
type RollingAccuracy={days:number;buckets:string[];models:Record<ModelId,Record<string,{mae:number;day_before_mae:number}|null>>};
type RollingDay={date:string;dates:string[];is_today:boolean;cutoffs:number[];models:Partial<Record<ModelId,Record<string,{kind:'live'|'replay';created_at:string;train_days:number;price:(number|null)[]}>>>;day_ahead:(number|null)[];actual:(number|null)[]};
type Item={strategy:Strategy;bid:Bid|null;market:'day_ahead'|'real_time';model:ModelId;date:string;kind:'live'|'replay';status:'planned'|'settled'|'missing';preliminary:boolean;charge_mwh:number;discharge_mwh:number;expected:number;profit:number|null;optimal:number|null;classic_profit?:number|null;naive_profit?:number|null;da_revenue?:number|null;rt_revenue?:number|null};
type Curves={day_ahead:(number|null)[];real_time:(number|null)[]};
type ForecastDay={date:string;dates:string[];models:Partial<Record<ModelId,Curves&{kind:'live'|'replay';created_at:string;train_days:number}>>;actual:Curves};
type DayDetail={strategy:Strategy;bid:Bid|null;cleared:boolean;market:'day_ahead'|'real_time';model:ModelId;date:string;kind:'live'|'replay';created_at:string;params:Params;init_soc?:number;da_charge?:number[];da_discharge?:number[];train_days:number;predicted:Curves;actual:Curves;charge:number[];discharge:number[];soc:number[]};

const COLORS={predicted:'#165dff',actual:'#ff7d00',charge:'#14c9c9',discharge:'#f53f3f'};
const STRATEGIES:Strategy[]=['rolling','fixed','bid'];
const STRATEGY_NAMES:Record<Strategy,string>={rolling:'双市场滚动',fixed:'固定计划',bid:'阶梯报价'};
const STRATEGY_HINTS:Record<Strategy,string>={
  rolling:'昨天锁单 + 今天随实时价每半小时灵活微调，通常收益最高',
  fixed:'昨天用预测日前价排好全天时段并支持深夜跨日蓄电，今天照着执行',
  bid:'不锁死时段，报价格门槛达标才成交，预测失准时最稳防亏',
};
const SOURCE_TEXT={ensemble:'IFS 集合预报 + 历史误差',history:'历史预测误差',point:'仅点预测，历史不足'};
const bidText=(b:Bid)=>{
  if(b.idle)return '预计价差不够，选择不参与';
  const active=(b.tiers??[]).filter(t=>!t.idle&&t.pc!=null&&t.pd!=null);
  if(active.length>=2)return active.map((t,i)=>`${i===0?'基荷段':'尖峰段'}(${Math.round(t.share*100)}%) ≤${Math.round(t.pc!)} 充 / ≥${Math.round(t.pd!)} 放`).join('；')+'（元/MWh）';
  return b.pc==null||b.pd==null?'不设阈值，按市场出清':`价格 ≤ ${Math.round(b.pc)} 愿意充，≥ ${Math.round(b.pd)} 愿意放（元/MWh）`;
};
const DEFAULTS:Params={name:'',power_mw:1,capacity_mwh:2,charge_efficiency:.92,discharge_efficiency:.92,soc_min:.05,soc_max:.95,max_cycles:1,degradation_cost:50,capex_per_kwh:800,om_rate:.02,capacity_price:0,ancillary_income:0,discharge_subsidy:0,charge_fee:0,transmission_fee:0,aux_price:0};
const TEMPLATES=[
  {label:'2h 典型独立储能（1MW / 2MWh）',name:'苏州 1MW/2MWh 储能',power_mw:1,capacity_mwh:2},
  {label:'2h 中型电网侧储能（10MW / 20MWh）',name:'盐城 10MW/20MWh 储能',power_mw:10,capacity_mwh:20},
  {label:'4h 长时独立储能（10MW / 40MWh）',name:'南通 10MW/40MWh 储能',power_mw:10,capacity_mwh:40},
];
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
const signedMoney=(v:number|null|undefined)=>v==null?'—':`${v>0?'+':''}${money(v)}`;
const percent=(v:number|null|undefined)=>v==null?'—':`${(v*100).toFixed(0)}%`;
const payback=(s:Summary)=>!s.days?'—':s.payback_years==null?'无法回本':s.payback_years>50?'超过 50 年':`${s.payback_years.toFixed(1)} 年`;
const shortDate=(s:string)=>`${Number(s.slice(5,7))}月${Number(s.slice(8,10))}日`;
const shiftIso=(iso:string,delta:number)=>{const d=new Date(`${iso}T00:00:00Z`);d.setUTCDate(d.getUTCDate()+delta);return d.toISOString().slice(0,10);};
const slotTime=(i:number)=>{const m=i*15;return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`;};
const statusText=(i:Item)=>i.status==='planned'?'待结算':i.status==='missing'?`缺${i.market==='day_ahead'?'日前':'实时'}价`:i.preliminary?'已结算（价格待确认）':'已结算';
const Kind=({kind}:{kind:'live'|'replay'})=><span className={`vpp-kind vpp-kind-${kind}`}>{kind==='live'?'实盘':'回放'}</span>;

async function send(method:string,url:string,body?:unknown){
  return mutateJson(url,{method,body,timeout:20000});
}

function PlantForm({plant,onDone,onCancel}:{plant:Plant|null;onDone:(id:number|null)=>void;onCancel:()=>void}){
  const initial=plant?.params??DEFAULTS;
  const formRef=useRef<HTMLFormElement>(null);
  const nameRef=useRef<HTMLInputElement>(null);
  const [name,setName]=useState(initial.name||'苏州 1MW/2MWh 储能');
  const [values,setValues]=useState<Record<string,string>>(()=>
    Object.fromEntries(FIELDS.map(f=>[f.key,String(+((initial[f.key]??0)*(f.scale??1)).toFixed(4))]))
  );
  const hasPolicy=(v:Record<string,string>)=>Number(v.capacity_price)>0||Number(v.aux_price)>0||Number(v.transmission_fee)>0||Number(v.charge_fee)>0;
  const [showAdvanced,setShowAdvanced]=useState(!!plant);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[confirming,setConfirming]=useState(false);

  useEffect(()=>{
    formRef.current?.scrollIntoView({behavior:'smooth',block:'nearest'});
    nameRef.current?.focus({preventScroll:true});
  },[]);

  const pw=Math.max(.01,Number(values.power_mw)||1),cap=Math.max(.01,Number(values.capacity_mwh)||2);
  const duration=+(cap/pw).toFixed(2);
  const estCapex=cap*1000*(Number(values.capex_per_kwh)||0);
  const calcPolicyCap=(power:number,capacity:number)=>Math.round(165*Math.min(1,(capacity/Math.max(.01,power))/5)*10)/10;
  const policyCapPrice=calcPolicyCap(pw,cap);
  const policyOn=hasPolicy(values);

  const applyJiangsuPreset=(power=pw,capacity=cap)=>{
    setValues(v=>({...v,power_mw:String(power),capacity_mwh:String(capacity),capacity_price:String(calcPolicyCap(power,capacity)),ancillary_income:'40',charge_fee:'0.0851',transmission_fee:'0.1351',aux_price:'4',discharge_subsidy:'0'}));
  };
  const clearPolicyPreset=()=>setValues(v=>({...v,capacity_price:'0',ancillary_income:'0',aux_price:'0',discharge_subsidy:'0',charge_fee:'0',transmission_fee:'0'}));
  const updateSize=(key:'power_mw'|'capacity_mwh',val:string)=>{
    setValues(v=>{
      const next={...v,[key]:val};
      if(!plant&&hasPolicy(v)){
        const np=Math.max(.01,Number(next.power_mw)||1),nc=Math.max(.01,Number(next.capacity_mwh)||2);
        next.capacity_price=String(calcPolicyCap(np,nc));
      }
      return next;
    });
  };
  const pickTemplate=(t:typeof TEMPLATES[number])=>{
    setName(t.name);
    if(policyOn)applyJiangsuPreset(t.power_mw,t.capacity_mwh);
    else setValues(v=>({...v,power_mw:String(t.power_mw),capacity_mwh:String(t.capacity_mwh)}));
  };

  const run=async(action:()=>Promise<number|null>)=>{setBusy(true);setError('');
    try{const id=await action();onDone(id);}catch(e){setError((e as Error).message);setBusy(false);}};
  const submit=(event:FormEvent)=>{event.preventDefault();
    const body:any={name};for(const f of FIELDS)body[f.key]=Number(values[f.key])/(f.scale??1);
    run(async()=>(await send(plant?'PUT':'POST',plant?`/api/vpp/plants/${plant.id}`:'/api/vpp/plants',body)).id);};

  return <form ref={formRef} className="price-card vpp-form vpp-form-active" onSubmit={submit}>
    <div className="price-section-head">
      <h2>{plant?`修改电厂参数 · ${plant.params.name}`:'新建储能虚拟电厂'}</h2>
      <span>{plant?'保存后回放按新参数重算，已锁定实盘不变':'选好规模就能直接创建，其余技术与政策参数均已按江苏标准预填'}</span>
    </div>

    {!plant&&<div className="vpp-templates">
      <span className="vpp-tpl-label">常用规模模板：</span>
      {TEMPLATES.map(t=><button type="button" key={t.name} className={values.power_mw===String(t.power_mw)&&values.capacity_mwh===String(t.capacity_mwh)?'active':''} onClick={()=>pickTemplate(t)}>{t.label}</button>)}
    </div>}

    <div className="vpp-fields vpp-basic-fields">
      <label className="wide">电厂名称<input ref={nameRef} required maxLength={30} value={name} onChange={e=>setName(e.target.value)} placeholder="例如：苏州 1MW/2MWh 储能"/></label>
      <label><span>充放电功率<small>MW</small></span><input required type="number" step="any" min={.01} max={1000} value={values.power_mw} onChange={e=>updateSize('power_mw',e.target.value)}/></label>
      <label><span>额定容量<small>MWh</small></span><input required type="number" step="any" min={.01} max={4000} value={values.capacity_mwh} onChange={e=>updateSize('capacity_mwh',e.target.value)}/></label>
    </div>
    <p className="vpp-calc-hint">当前配置可满功率连续放电 <b>{duration} 小时</b>，按 {values.capex_per_kwh} 元/kWh 估算总投资约 <b>{money(estCapex)} 元</b>。</p>

    <label className="vpp-policy-check">
      <input type="checkbox" checked={policyOn} onChange={e=>e.target.checked?applyJiangsuPreset():clearPolicyPreset()}/>
      <span>
        <strong>计入江苏 2026 政策收支</strong>（114 号文容量电价 {policyCapPrice} 元/kW·年、调频/爬坡参考、线损与输配损耗差额）
        <small>默认不勾选，按纯现货低买高卖测算，最直观检验 AI 预测能力；勾选后按 114 号文叠加容量电价、折算中标率后的辅助服务（4 元/MW·h + 40 元/kW·年）与过网费，随时可在「修改参数」中切换。</small>
      </span>
    </label>

    <div className="vpp-adv-toggle">
      <button type="button" className="vpp-link" onClick={()=>setShowAdvanced(v=>!v)}>
        {showAdvanced?'收起高级技术与财务参数 ▲':'展开高级参数（电池效率、SOC 保护区间、损耗与政策细项） ▼'}
      </button>
    </div>

    {showAdvanced&&['储能','运行限制','收入与费用','成本'].map(group=>{
      const list=FIELDS.filter(f=>f.group===group&&!(group==='储能'&&(f.key==='power_mw'||f.key==='capacity_mwh')));
      if(!list.length)return null;
      return <fieldset key={group}><legend>{group}{group==='收入与费用'&&<span className="vpp-preset-bar"><button type="button" className="vpp-link" onClick={()=>applyJiangsuPreset()}>填入江苏 2026 参考值</button> · <button type="button" className="vpp-link" onClick={clearPolicyPreset}>全部清零</button></span>}</legend><div className="vpp-fields">
        {list.map(f=><label key={f.key}><span>{f.label}<small>{f.unit}</small></span><input required type="number" step="any" min={f.min} max={f.max} value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}/></label>)}
      </div></fieldset>;
    })}

    {error&&<p className="vpp-error" role="alert">{error}</p>}
    <div className="vpp-actions">
      <button type="submit" className="vpp-primary" disabled={busy}>{busy?'提交中…':plant?'保存并重算回放':'立即创建并回放收益'}</button>
      <button type="button" onClick={onCancel} disabled={busy}>取消</button>
      {plant&&(confirming?<button type="button" className="vpp-danger" disabled={busy} onClick={()=>run(async()=>{await send('DELETE',`/api/vpp/plants/${plant.id}`);return null;})}>确认删除（账本一起清除）</button>
        :<button type="button" className="vpp-danger" onClick={()=>setConfirming(true)}>删除</button>)}
    </div>
  </form>;
}

// 四级收益阶梯可视化：让普通用户 3 秒看懂“我们的模型比基线多赚多少钱”。
function ProfitAdvantage({summary,strategy,modelName,plant,onSwitchPureSpot,switching}:{summary:Summary;strategy:Strategy;modelName:string;plant:Plant;onSwitchPureSpot:()=>void;switching:boolean}){
  if(!summary.days||summary.classic_profit==null)return null;
  const p=plant.params;
  const hasPolicy=p.aux_price>0||p.charge_fee>0||p.transmission_fee>0||p.discharge_subsidy>0;
  const idleTotal=p.aux_price*p.power_mw*24*summary.days;
  const optAboveIdle=summary.optimal-idleTotal;
  const fmtDeltaText=(prefix:string,v:number|null|undefined)=>v==null?'—':Math.abs(v)<0.5?`与${prefix.replace(/^比/,'')}持平`:`${prefix}${v>0?'多赚':'少赚'} ${money(Math.abs(v))} 元`;
  const rows=[
    {label:'1. 传统固定“午充晚放”',sub:'不预测，死板每天 11:00 充 / 17:00 放',value:summary.classic_profit,kind:'base',note:`亏损 ${summary.classic_loss_days} 天`},
    ...(summary.naive_profit!=null?[{label:'2. 基线预测模型（照抄昨天）',sub:'只用昨天价格 + 线性规划优化',value:summary.naive_profit,kind:'naive',note:`亏损 ${summary.naive_loss_days} 天`}]:[]),
    {label:`3. 当前模型（${modelName} · ${STRATEGY_NAMES[strategy]}）`,sub:'AI 气象电价预测 + 运筹优化策略',value:summary.spot_profit,kind:'ours',
      note:summary.vs_naive_gain!=null?fmtDeltaText('比基线模型',summary.vs_naive_gain):fmtDeltaText('比传统方式',summary.algo_gain)},
    {label:'4. 事后全知理论上限',sub:'上帝视角提前知道精确电价的天花板',value:summary.optimal,kind:'oracle',note:`捕获率 ${percent(summary.capture)}`},
  ];
  const maxVal=Math.max(1,...rows.map(r=>Math.abs(r.value)));
  return <div className="vpp-ladder">
    <div className="vpp-ladder-head">
      <h3>{hasPolicy?`同口径市场净收益对比（同 ${summary.days} 天，含辅助服务与过网费）`:`纯现货套利效果对比（同 ${summary.days} 天，已扣电池损耗）`}</h3>
      <div className="vpp-ladder-badges">
        {summary.vs_naive_gain!=null&&<span className={summary.vs_naive_gain>=0?'good':'bad'}>
          {Math.abs(summary.vs_naive_gain)<0.5?'与基线模型持平':<>比基线模型{summary.vs_naive_gain>0?'多赚':'少赚'} <b>{money(Math.abs(summary.vs_naive_gain))} 元</b></>}
        </span>}
        {summary.algo_gain!=null&&<span className={summary.algo_gain>=0?'good':'bad'}>
          {Math.abs(summary.algo_gain)<0.5?'与传统午充晚放持平':<>比传统午充晚放{summary.algo_gain>0?'多赚':'少赚'} <b>{money(Math.abs(summary.algo_gain))} 元</b></>}
        </span>}
      </div>
    </div>
    <div className="vpp-bars">{rows.map(r=>{
      const pct=Math.max(2,Math.min(100,Math.abs(r.value)/maxVal*100));
      return <div key={r.label} className={`vpp-bar-row vpp-bar-${r.kind}`}>
        <div className="vpp-bar-meta"><strong>{r.label}</strong><span>{r.sub}</span></div>
        <div className="vpp-bar-track"><i style={{width:`${pct}%`}} className={r.value<0?'neg':''}/></div>
        <div className="vpp-bar-val"><b className={r.value<0?'negative':r.kind==='ours'?'best':''}>{money(r.value)} 元</b><small>{r.note}</small></div>
      </div>;
    })}</div>
    {hasPolicy&&<div className="vpp-policy-banner">
      <span>当前电厂开启了过网费（{p.charge_fee.toFixed(1)} 元/MWh）与闲置辅助服务（{money(idleTotal)} 元/{summary.days} 天），秋冬季价差偏小时连“上帝视角”靠现货套利也只比躺平多赚 <b>{money(Math.max(0,optAboveIdle))} 元</b>，所以各预测模型差距被压扁。想直观检验 AI 现货预测能比基线多赚多少钱？</span>
      <button type="button" disabled={switching} onClick={onSwitchPureSpot}>{switching?'切换中…':'一键切为纯现货模式'}</button>
    </div>}
  </div>;
}

function DayChart({day}:{day:DayDetail}){
  const [hover,setHover]=useState<number|null>(null),[kind,setKind]=useState<'real_time'|'day_ahead'>(day.strategy==='rolling'?'real_time':day.market);
  const predicted=day.strategy==='rolling'&&kind==='real_time'?day.actual.day_ahead:day.predicted[kind],actual=day.actual[kind];
  const activeTiers=(day.bid?.tiers??[]).filter(t=>!t.idle&&t.pc!=null&&t.pd!=null);
  const marks:[string,number][]=day.bid&&!day.bid.idle&&kind==='day_ahead'?(activeTiers.length>=2?activeTiers.flatMap((t,i)=>[[`${i===0?'基荷':'尖峰'}充电阈值`,t.pc!],[`${i===0?'基荷':'尖峰'}放电阈值`,t.pd!]] as [string,number][]):day.bid.pc!=null&&day.bid.pd!=null?[['充电阈值',day.bid.pc],['放电阈值',day.bid.pd]]:[]):[];
  const values=[...predicted,...actual,...marks.map(m=>m[1])].filter((v):v is number=>v!=null);
  const hasPrices=values.length>0;
  const minVal=hasPrices?Math.min(...values):0,maxVal=hasPrices?Math.max(...values):400;
  const pad=Math.max((maxVal-minVal)*.08,5),lo=Math.floor((minVal-pad)/50)*50,hi=Math.max(lo+50,Math.ceil((maxVal+pad)/50)*50);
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
          {hasPrices&&<path d={path(actual)} stroke={COLORS.actual} className="price-line" vectorEffect="non-scaling-stroke"/>}
          {hasPrices&&<path d={path(predicted)} stroke={COLORS.predicted} className="price-line vpp-predicted" vectorEffect="non-scaling-stroke"/>}
        </svg>
        {!hasPrices&&<div className="price-chart-empty" style={{position:'absolute',inset:0,display:'flex',alignItems:'center',justifyContent:'center',background:'rgba(255,255,255,0.72)',pointerEvents:'none'}}>当日该市场暂无出清或预测价格曲线</div>}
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

const vppOverviewCache=new Map<string,Overview>();
const vppItemsCache=new Map<string,Item[]>();

export function clearVppClientCaches(){
  vppOverviewCache.clear();
  vppItemsCache.clear();
}
if(typeof window!=='undefined'){
  window.addEventListener('qc:logout',clearVppClientCaches);
}

function Economics({plant,summary,strategy,onOpenEdit}:{plant:Plant;summary:Summary;strategy:Strategy;onOpenEdit:()=>void}){
  const e=summary.econ,p=plant.params;
  if(!e||!summary.days)return null;
  const kw=p.power_mw*1000,kwh=p.capacity_mwh*1000;
  const payback=(capex:number,cap:number)=>{const annual=e.market_year+cap*kw-capex*kwh*p.om_rate;return annual>0?capex*kwh/annual:Infinity;};
  const cell=(v:number|null)=>v==null||v>50?'—':`${v.toFixed(1)} 年`;
  const tier=(v:number)=>v<=e.target_years?'good':v<=2*e.target_years?'ok':'';
  const nowAnnual=summary.annual_cash;
  const bd=e.annual_breakdown,pp=e.policy_preview;
  const signed=(v:number)=>v>0?`+${money(v)}`:money(v);
  const policyUnset=!p.capacity_price&&!p.aux_price&&!p.transmission_fee&&!p.charge_fee;
  const items=[
    {name:'现货电能量套利',sub:summary.vs_naive_gain!=null?`较基线同期 ${signedMoney(summary.vs_naive_gain)} 元`:'当前策略实测外推',val:signed(bd.spot),cls:bd.spot<0?'negative':'best',ref:''},
    {name:'调频 / 爬坡辅助服务',sub:'平盘日及闲置功率切 AGC / 爬坡',val:bd.aux>0?signed(bd.aux):'未启用',cls:bd.aux>0?'best':'muted',ref:`参考 ~${money(pp.aux_year_ref)}/年`},
    {name:'114 号文容量电价',sub:`按 ${e.duration_hours}h 储能时长折算`,val:bd.capacity>0?signed(bd.capacity):'未启用',cls:bd.capacity>0?'best':'muted',ref:`参考 ${money(pp.capacity_year_low)}–${money(pp.capacity_year_high)}/年`},
    ...(bd.subsidy>0||bd.ancillary_fixed>0?[{name:'补贴与其他固定收入',sub:'放电补贴 + 固定调频收入',val:signed(bd.subsidy+bd.ancillary_fixed),cls:'best',ref:''}]:[]),
    {name:'线损与输配差额',sub:'充电缴线损与运行费，输配充缴放退',val:bd.fee+bd.trans>0?`-${money(bd.fee+bd.trans)}`:'未计入',cls:bd.fee+bd.trans>0?'negative':'muted',ref:''},
    {name:`年运维费（${(p.om_rate*100).toFixed(1)}%）`,sub:`按总投资 ${money(summary.capex)} 元折算`,val:`-${money(bd.om)}`,cls:'negative',ref:''},
  ];
  return <section className="price-card">
    <div className="price-section-head">
      <h2>盈亏测算与政策拆解 · {STRATEGY_NAMES[strategy]}</h2>
      <span>基于 {summary.days} 天外推全年{policyUnset&&<> · <button className="vpp-link" onClick={onOpenEdit}>一键套用江苏 2026 政策</button></>}</span>
    </div>
    <dl className="price-stats vpp-stats">
      <div><dt title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额">日均市场收益</dt><dd>{yuan(e.daily_market)}<small>元/天</small></dd></div>
      <div><dt>年固定收入</dt><dd>{money(e.capacity_year+e.ancillary_day*365)}<small>元/年</small></dd></div>
      <div><dt>年运维费</dt><dd>{money(e.om_year)}<small>元/年</small></dd></div>
      <div><dt title="不扣电池损耗（损耗相当于投资的折旧，不重复计入）">年净现金流</dt><dd className={(nowAnnual??0)<0?'negative':''}>{money(nowAnnual)}<small>元/年</small></dd></div>
      <div><dt>静态回本年限</dt><dd>{payback(p.capex_per_kwh,p.capacity_price)>50?'无法回本':`${payback(p.capex_per_kwh,p.capacity_price).toFixed(1)} 年`}</dd></div>
    </dl>

    <div className="vpp-insight-cards">
      <div>
        <span>现金流转正容量电价</span>
        <strong>{yuan(e.breakeven_capacity)} <small>元/kW·年</small></strong>
        <em>{e.breakeven_capacity===0?'当前收益已覆盖运维':'低于此值年现金流为负'}</em>
      </div>
      <div>
        <span>{e.target_years} 年回本所需容量电价</span>
        <strong>{yuan(e.capacity_for_target)} <small>元/kW·年</small></strong>
        <em>或投资单价 ≤ {yuan(e.capex_for_target)} 元/kWh</em>
      </div>
      <div>
        <span>江苏 114 号文参考区间（{e.duration_hours}h）</span>
        <strong>{e.policy_capacity_low}–{e.policy_capacity_high} <small>元/kW·年</small></strong>
        <em>煤电基准 {e.coal_benchmark} 元/kW·年（高峰 4–6h）</em>
      </div>
    </div>

    <div className="vpp-split-grid">
      <div className="vpp-econ-panel">
        <div className="vpp-panel-title"><strong>年化收支构成</strong><span>元/年</span></div>
        <div className="vpp-econ-list">
          {items.map(it=><div key={it.name} className="vpp-econ-row">
            <div className="vpp-econ-label">
              <strong>{it.name}</strong>
              <span>{it.sub}</span>
            </div>
            <div className="vpp-econ-val">
              <b className={it.cls}>{it.val}</b>
              {it.ref&&<small>{it.ref}</small>}
            </div>
          </div>)}
        </div>
      </div>

      <div className="vpp-econ-panel">
        <div className="vpp-panel-title"><strong>江苏分区情景对照</strong><span>按峰谷差系数推演</span></div>
        <div className="vpp-zone-list">
          {e.zones.map(z=><div key={z.id} className={`vpp-zone-card${z.id==='province'?' active':''}`} title={z.note}>
            <div className="vpp-zone-head">
              <strong>{z.name}</strong>
              <span className="vpp-zone-factor">{z.factor.toFixed(2)}×</span>
            </div>
            <div className="vpp-zone-metrics">
              <div><span>年现货</span><b>{money(z.spot_year)}</b></div>
              <div><span>年净现金流</span><b className={z.annual_cash<0?'negative':'best'}>{money(z.annual_cash)}</b></div>
              <div><span>静态回本</span><b>{cell(z.payback_years)}</b></div>
            </div>
          </div>)}
        </div>
      </div>
    </div>

    <div className="price-table-wrap vpp-grid"><table className="price-table">
      <caption>回本年限敏感性：投资单价（元/kWh）× 容量电价（元/kW·年）</caption>
      <thead><tr><th>投资单价＼容量电价</th>{CAP_GRID.map(c=><th key={c}>{c}</th>)}</tr></thead>
      <tbody>{CAPEX_GRID.map(x=><tr key={x}><th>{x}</th>{CAP_GRID.map(c=>{const v=payback(x,c);return <td key={c} className={tier(v)}>{cell(v)}</td>;})}</tr>)}</tbody>
    </table></div>
    <p className="price-note">蓝色为 {e.target_years} 年内回本，浅灰为 {2*e.target_years} 年内回本。当前基于样本天数外推全年，迎峰度夏与春光季价差通常会更宽。</p>
  </section>;
}

function DailyBars({items,selectedDate,onSelectDate,idleDay}:{items:Item[];selectedDate:string;onSelectDate:(d:string)=>void;idleDay:number}){
  const [mode,setMode]=useState<'vs_naive'|'daily'|'vs_classic'>('vs_naive');
  const [hover,setHover]=useState<number|null>(null);
  const done=items.filter(i=>i.status==='settled'&&i.profit!=null);
  if(done.length<1)return null;
  const hasNaive=done.some(i=>i.naive_profit!=null);
  const activeMode=mode==='vs_naive'&&!hasNaive?'daily':mode;
  const rows=done.map(i=>{
    const p=i.profit!,np=i.naive_profit,cp=i.classic_profit;
    const val=activeMode==='vs_naive'?(np!=null?p-np:0):activeMode==='vs_classic'?(cp!=null?p-cp:0):(idleDay>0?p-idleDay:p);
    return {date:i.date,val,profit:p,naive:np??null,classic:cp??null,optimal:i.optimal??null,diffNaive:np!=null?p-np:null,diffClassic:cp!=null?p-cp:null};
  });
  const total=rows.reduce((s,r)=>s+r.val,0);
  const wins=rows.filter(r=>r.val>0.5).length,losses=rows.filter(r=>r.val<-0.5).length,ties=rows.length-wins-losses;
  const rawLo=Math.min(0,...rows.map(r=>r.val)),rawHi=Math.max(0,...rows.map(r=>r.val));
  const span=Math.max(20,rawHi-rawLo);
  const lo=rawLo-span*.1,hi=rawHi+span*.12;
  const y=(v:number)=>100-(v-lo)/(hi-lo)*100;
  const y0=y(0);
  const n=rows.length;
  const pick=(e:PointerEvent<HTMLDivElement>)=>{const r=e.currentTarget.getBoundingClientRect();const idx=Math.floor((e.clientX-r.left)/r.width*n);setHover(Math.min(n-1,Math.max(0,idx)));};
  const pt=hover!=null?rows[hover]:null;
  const xCenter=(i:number)=>(i+.5)/n*100;
  const summaryLabel=activeMode==='vs_naive'?`胜 ${wins} 天 · 平 ${ties} 天 · 负 ${losses} 天 · 合计 ${signedMoney(total)} 元`
    :activeMode==='vs_classic'?`胜 ${wins} 天 · 负 ${losses} 天 · 合计 ${signedMoney(total)} 元`
    :(idleDay>0?`扣每日躺平底薪 ${idleDay.toFixed(0)} 元后的交易增量 · 合计 ${signedMoney(total)} 元`:`盈 ${wins} 天 · 静默 ${ties} 天 · 亏 ${losses} 天 · 合计 ${signedMoney(total)} 元`);

  return <div className="vpp-cum-wrap">
    <div className="price-legend">
      <div className="vpp-switch">
        {hasNaive&&<button type="button" className={activeMode==='vs_naive'?'active':''} onClick={()=>setMode('vs_naive')}>每日比基线多赚</button>}
        <button type="button" className={activeMode==='daily'?'active':''} onClick={()=>setMode('daily')}>{idleDay>0?'每日交易增量':'每日净收益'}</button>
        <button type="button" className={activeMode==='vs_classic'?'active':''} onClick={()=>setMode('vs_classic')}>每日比午充晚放多赚</button>
      </div>
      <span><i style={{background:'#165dff'}}/>多赚/盈利</span>
      <span><i style={{background:'#f53f3f'}}/>少赚/亏损</span>
      <em>{summaryLabel} · 点击柱子看当天曲线</em>
    </div>
    <div className="vpp-cumulative">
      <div className="price-chart-y">{[hi,0,lo].filter((v,i,a)=>i===0||Math.abs(v-a[i-1])>span*.18).map((t,idx)=><span key={idx} style={{top:`${y(t)}%`}}>{money(t)}</span>)}</div>
      <div className="price-chart-plot" onPointerMove={pick} onPointerDown={pick} onPointerLeave={()=>setHover(null)} onClick={()=>{if(pt)onSelectDate(pt.date);}}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="每日收益柱状图">
          <path d={`M0 ${y0}H100`} className="price-zero" vectorEffect="non-scaling-stroke"/>
          {rows.map((r,i)=>{
            const bx=(i+.16)/n*100,bw=.68/n*100;
            const isSel=r.date===selectedDate,isHov=i===hover;
            const top=r.val>=0?y(r.val):y0;
            const h=Math.max(Math.abs(r.val)<0.05?0.6:1.2,Math.abs(y(r.val)-y0));
            const fill=Math.abs(r.val)<0.05?'#c9cdd4':r.val>0?(isHov?'#0e42d2':'#165dff'):(isHov?'#cb2634':'#f53f3f');
            return <g key={r.date}>
              {(isSel||isHov)&&<rect x={i/n*100} y={0} width={100/n} height={100} fill={isSel?'rgba(22,93,255,.08)':'rgba(22,93,255,.04)'}/>}
              <rect x={bx} y={Math.abs(r.val)<0.05?y0-0.3:top} width={bw} height={h} fill={fill}/>
            </g>;
          })}
        </svg>
        {pt&&hover!=null&&<div className="price-tip" style={{left:`${xCenter(hover)}%`,transform:`translateX(${hover>n*.65?'-100%':hover<n*.25?'0':'-50%'})`}}>
          <strong>{pt.date}（点击看当天 96 点计划）</strong>
          <span><i style={{background:'#165dff'}}/>当前模型 {money(pt.profit)} 元</span>
          {pt.naive!=null&&<span><i style={{background:'#86909c'}}/>基线模型 {money(pt.naive)} 元（{signedMoney(pt.diffNaive)}）</span>}
          {pt.classic!=null&&<span><i style={{background:'#ff7d00'}}/>午充晚放 {money(pt.classic)} 元（{signedMoney(pt.diffClassic)}）</span>}
          {pt.optimal!=null&&<span><i style={{background:'#94bfff'}}/>理论上限 {money(pt.optimal)} 元</span>}
        </div>}
      </div>
      <div className="vpp-range"><span>{shortDate(rows[0].date)}</span><span>共 {rows.length} 天</span><span>{shortDate(rows[rows.length-1].date)}</span></div>
    </div>
  </div>;
}

const MODEL_COLORS:Record<ModelId,string>={naive:'#86909c',ridge:'#14c9c9',boost:'#165dff',blend:'#722ed1'};
const ROLLING_NAMES:Record<ModelId,string>={naive:'日前价（基线）',ridge:'线性回归',boost:'梯度提升树',blend:'融合集成'};
const clockText=(iso:string)=>iso.slice(11,16);

function RollingPanel({data,tick,apiBase='/api/vpp'}:{data:Overview;tick:number;apiBase?:string}){
  const [value,setValue]=useState<RollingDay|null>(null),[date,setDate]=useState(''),[cutoff,setCutoff]=useState(''),[hover,setHover]=useState<number|null>(null);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<RollingDay>(`${apiBase}/rolling`+(date?`?date=${date}`:''),{signal:abort.signal}).then(setValue).catch(()=>{});
    return()=>abort.abort();},[date,tick,apiBase]);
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
    <div className="price-section-head"><h2>底层模型 · 当天实时价滚动预测{value?.date&&` · ${shortDate(value.date)}`}</h2>
      {value&&value.dates.length>0&&<div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(value.dates[index-1])}>前一天</button>
        <CustomSelect size="sm" searchable searchPlaceholder="搜索日期…" ariaLabel="选择滚动预测日期" align="right" value={value.date} onChange={setDate} options={[...value.dates].reverse().map(d=>({value:d,label:d}))} />
        <button disabled={index>=value.dates.length-1} onClick={()=>setDate(value.dates[index+1])}>后一天</button></div>}</div>
    <p className="vpp-lead">{value?.is_today?'每隔 15–25 分钟拉一次江苏最新分时价，已出的实时价进入模型后，重新预测当天剩余时段并驱动“双市场滚动”策略调仓。':'选中日期的历史回放：每隔 2 小时模拟一次更新，只使用当时已知的信息。'}</p>
    {!value||!value.cutoffs.length?<div className="price-chart-empty">{value?'这一天还没有滚动预测。需要当天日前价、气象和至少 8 个历史日，满足后几分钟内生成。':'读取中…'}</div>:<>
      <div className="price-legend">
        <div className="vpp-version"><span>预测版本</span><CustomSelect size="sm" searchable={value.cutoffs.length>=10} searchPlaceholder="搜索时段…" ariaLabel="选择预测版本" value={chosen} onChange={setCutoff} options={[...value.cutoffs].reverse().map(c=>({value:String(c),label:`已知到 ${slotTime(c)}`}))} /></div>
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
    <p className="price-note">误差为平均绝对误差，元/MWh，统计 {accuracy.days} 个已结束的日子；小字是同一批时段上“提前一天预测”的误差。当天最新的实时价可能含预出清值，之后会被修正。</p>
  </section>;
}

function ForecastPanel({data,tick,onChanged,apiBase='/api/vpp',onSelectModel}:{data:Overview;tick:number;onChanged:()=>void;apiBase?:string;onSelectModel?:(m:ModelId)=>void}){
  const [value,setValue]=useState<ForecastDay|null>(null),[date,setDate]=useState(''),[kind,setKind]=useState<'real_time'|'day_ahead'>('day_ahead');
  const [hover,setHover]=useState<number|null>(null),[pending,setPending]=useState<ModelId|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  useEffect(()=>{const abort=new AbortController();
    fetchJson<ForecastDay>(`${apiBase}/forecast`+(date?`?date=${date}`:''),{signal:abort.signal}).then(setValue).catch(()=>{});
    return()=>abort.abort();},[date,tick,apiBase]);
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
  const naiveDa=data.accuracy.day_ahead.mae.naive;

  return <section className="price-card">
    <div className="price-section-head"><h2>底层模型 · 次日电价预测与模型切换{value?.date&&` · ${shortDate(value.date)}`}</h2>
      {value&&value.dates.length>0&&<div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(value.dates[index-1])}>前一天</button>
        <CustomSelect size="sm" searchable searchPlaceholder="搜索日期…" ariaLabel="选择预测日期" align="right" value={value.date} onChange={setDate} options={[...value.dates].reverse().map(d=>({value:d,label:d}))} />
        <button disabled={index>=value.dates.length-1} onClick={()=>setDate(value.dates[index+1])}>后一天</button></div>}</div>
    {!values.length?<div className="price-chart-empty">还没有预测结果，后台计算完成后显示。</div>:<>
      <div className="price-legend">
        <div className="vpp-switch">{([['day_ahead','日前价（用于排计划）'],['real_time','实时价（日前 + 价差模型）']] as const).map(([id,label])=><button key={id} className={kind===id?'active':''} aria-pressed={kind===id} onClick={()=>setKind(id)}>{label}</button>)}</div>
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
      <thead><tr><th>模型</th><th>日前价误差</th><th>比照抄昨天准</th><th>实时价误差</th><th>充放电计划</th></tr></thead>
      <tbody>{data.models.map(m=>{
        const daMae=data.accuracy.day_ahead.mae[m.id],rtMae=data.accuracy.real_time.mae[m.id];
        const daBest=daMae!=null&&daMae===Math.min(...Object.values(data.accuracy.day_ahead.mae).filter((n):n is number=>n!=null));
        const rtBest=rtMae!=null&&rtMae===Math.min(...Object.values(data.accuracy.real_time.mae).filter((n):n is number=>n!=null));
        const imp=m.id!=='naive'&&daMae!=null&&naiveDa!=null&&naiveDa>0?((naiveDa-daMae)/naiveDa*100):null;
        return <tr key={m.id} className={m.id===data.active_model?'selected':''}>
          <td>{m.name}</td>
          <td className={daBest?'best':''}>{daMae==null?'—':daMae.toFixed(1)}{daBest&&'（最小）'}</td>
          <td className={imp!=null?(imp>0?'best':imp<0?'negative':''):''}>
            {m.id==='naive'?'基线':imp==null?'—':Math.abs(imp)<0.5?'持平':imp>0?`误差降 ${imp.toFixed(0)}%`:`误差升 ${Math.abs(imp).toFixed(0)}%`}
          </td>
          <td className={rtBest?'best':''}>{rtMae==null?'—':rtMae.toFixed(1)}{rtBest&&'（最小）'}</td>
          <td>{m.id===data.active_model?'采用中':<button onClick={()=>{if(onSelectModel)onSelectModel(m.id);else{setPending(m.id);setError('');}}}>{onSelectModel?'切换试算':'改用'}</button>}</td>
        </tr>;
      })}</tbody>
    </table></div>
    {!onSelectModel&&pending&&<form className="vpp-confirm" onSubmit={apply}>
      <span>你的所有电厂改用{data.models.find(m=>m.id===pending)?.name}的预测：回放结果重算，已锁定的实盘计划不变。</span>
      <div className="vpp-switch"><button type="submit" disabled={busy}>确认</button><button type="button" disabled={busy} onClick={()=>setPending(null)}>取消</button></div>
      {error&&<span className="vpp-error" role="alert">{error}</span>}
    </form>}
    <p className="price-note">误差为平均绝对误差（元/MWh，越小越准）；基于江苏 1,837 座新能源场站装机加权气象与物理风光出力特征训练。日前价比较 {data.accuracy.day_ahead.days} 天，实时价比较 {data.accuracy.real_time.days} 天。</p>
  </section>;
}

function VppApp({email,onLogout,tabBar}:{email:string;onLogout:()=>void;tabBar?:ReactNode}){
  const [startDate,setStartDate]=useState(''),[endDate,setEndDate]=useState('');
  const rangeQs=(startDate||endDate)?`start=${startDate}&end=${endDate}`:'';
  const overviewKey=`${email}|${rangeQs}`;
  const [data,setData]=useState<Overview|null>(()=>vppOverviewCache.get(overviewKey)??null),[error,setError]=useState(''),[tick,setTick]=useState(0);
  const [selected,setSelected]=useState<number|null>(null),[strategy,setStrategy]=useState<Strategy>('rolling'),[items,setItems]=useState<Item[]>([]),[date,setDate]=useState(''),[day,setDay]=useState<DayDetail|null>(null);
  const [editing,setEditing]=useState<'new'|'edit'|null>(null),[switchingSpot,setSwitchingSpot]=useState(false);
  const plant=data?.plants.find(p=>p.id===selected)??data?.plants[0]??null;
  const cur=plant?.strategies[strategy];
  const computing=!!data?.plants.some(p=>STRATEGIES.some(st=>!p.strategies[st].summary.days)&&!startDate&&!endDate);
  const fastPollsRef=useRef(0);
  useEffect(()=>{if(!computing)fastPollsRef.current=0;},[computing]);
  useEffect(()=>{
    let timer:ReturnType<typeof setTimeout>|undefined;
    const schedule=()=>{
      clearTimeout(timer);
      if(document.hidden)return;
      const delay=computing?Math.min(30000,3000*Math.pow(1.6,Math.min(fastPollsRef.current,5))):5*60000;
      timer=setTimeout(()=>{
        if(computing)fastPollsRef.current+=1;
        setTick(t=>t+1);
      },delay);
    };
    schedule();
    const onVis=()=>{if(!document.hidden){setTick(t=>t+1);}else{clearTimeout(timer);}};
    document.addEventListener('visibilitychange',onVis);
    return()=>{clearTimeout(timer);document.removeEventListener('visibilitychange',onVis);};
  },[tick,computing]);
  useEffect(()=>{const cached=vppOverviewCache.get(overviewKey);if(cached)setData(cached);const abort=new AbortController();
    fetchJson<Overview>('/api/vpp/overview'+(rangeQs?`?${rangeQs}`:''),{signal:abort.signal,timeout:30000}).then(v=>{
      vppOverviewCache.set(overviewKey,v);
      for(const p of v.plants){
        for(const st of STRATEGIES){
          const bundled=p.strategies[st]?.items;
          if(bundled)vppItemsCache.set(`${p.id}|${st}|${rangeQs}`,bundled);
        }
      }
      setData(v);setError('');
    }).catch(e=>{if(abort.signal.aborted)return;if(e instanceof RequestError&&e.status===401)onLogout();else setError(e.message);});
    return()=>abort.abort();},[tick,rangeQs,overviewKey]);
  const itemsKey=plant?`${plant.id}|${strategy}|${rangeQs}`:'';
  const bundledItems=cur?.items;
  useEffect(()=>{
    const cached=itemsKey?vppItemsCache.get(itemsKey):undefined;
    setItems(cached??[]);setDate('');setDay(null);
  },[plant?.id,strategy,rangeQs,itemsKey]);
  useEffect(()=>{
    if(bundledItems!==undefined){setItems(bundledItems);return;}
    if(!plant)return;
    const abort=new AbortController();
    fetchJson<{items:Item[]}>(`/api/vpp/plants/${plant.id}?strategy=${strategy}${rangeQs?`&${rangeQs}`:''}`,{signal:abort.signal,timeout:30000}).then(v=>{vppItemsCache.set(itemsKey,v.items);setItems(v.items);}).catch(()=>{});
    return()=>abort.abort();
  },[plant?.id,strategy,tick,rangeQs,itemsKey,bundledItems]);
  const activeItems=bundledItems??items;
  const shown=activeItems.some(i=>i.date===date)?date:activeItems[activeItems.length-1]?.date??'';
  useEffect(()=>{if(!plant||!shown){setDay(null);return;}const abort=new AbortController();
    fetchJson<DayDetail>(`/api/vpp/plants/${plant.id}/day?date=${shown}&strategy=${strategy}`,{signal:abort.signal}).then(setDay).catch(()=>{});
    return()=>abort.abort();},[plant?.id,shown,strategy,tick]);
  const modelName=(id:ModelId)=>data?.models.find(m=>m.id===id)?.name??id;
  const index=activeItems.findIndex(i=>i.date===shown),item=activeItems[index];

  const toggleNew=()=>setEditing(e=>e==='new'?null:'new');
  const activeMae=data?.accuracy.day_ahead.mae[data.active_model],naiveMae=data?.accuracy.day_ahead.mae.naive;
  const maeDrop=activeMae!=null&&naiveMae!=null&&naiveMae>0?((naiveMae-activeMae)/naiveMae*100):null;
  const minDate=data?.date_range?.first??data?.data.first??'';
  const maxDate=data?.date_range?.last??data?.data.last??'';
  const pickRecent=(n:number|null)=>{
    if(n==null||!maxDate){setStartDate('');setEndDate('');return;}
    const s=shiftIso(maxDate,-(n-1));
    setStartDate(minDate&&s<minDate?minDate:s);
    setEndDate(maxDate);
  };
  const switchPureSpot=async()=>{
    if(!plant||switchingSpot)return;
    setSwitchingSpot(true);
    try{
      await send('PUT',`/api/vpp/plants/${plant.id}`,{...plant.params,capacity_price:0,ancillary_income:0,aux_price:0,discharge_subsidy:0,charge_fee:0,transmission_fee:0});
      setTick(t=>t+1);
    }catch(e){setError((e as Error).message);}
    finally{setSwitchingSpot(false);}
  };

  return <main className="price-page vpp-page">
    <header className="price-heading vpp-heading">
      <div className="vpp-title-block">
        <div className="price-eyebrow">江苏 · 独立储能模拟工作台</div>
        <h1>储能虚拟电厂</h1>
        <p>用江苏 1,837 座新能源场站气象预测电价，自动优化充放电并按真实电价记账，对比 AI 模型与基线多赚多少钱。</p>
      </div>
      <div className="vpp-account">
        {data&&<button className="vpp-primary" onClick={toggleNew}>{editing==='new'?'收起新建表单':'+ 新建虚拟电厂'}</button>}
      </div>
    </header>
    {tabBar}

    {!data?(error?<div className="price-error"><span>{error}</span><button type="button" onClick={()=>{setError('');setTick(t=>t+1);}}>重试</button></div>:<div className="price-empty">读取中…</div>):<>
      {data.status.error&&<p className="vpp-error" role="status">{data.status.error}</p>}

      {/* 表单放在页面最顶部，点击“新建虚拟电厂”或“修改参数”立刻在首屏可见，不再藏在预测大图下面。 */}
      {editing&&<PlantForm key={editing==='edit'?`edit-${plant?.id}`:'new'} plant={editing==='edit'?plant:null}
        onCancel={()=>setEditing(null)} onDone={id=>{setEditing(null);setSelected(id);setTick(t=>t+1);}}/>}

      {/* 1. 新手零门槛引导卡（尚无电厂时） 或 核心结论总览卡（已有电厂时） */}
      {!data.plants.length?!editing&&<section className="price-card vpp-onboarding">
        <div className="price-section-head"><h2>3 秒建立你的第一座虚拟电厂</h2><span>已有 {data.data.days} 天真实江苏现货电价，创建后自动回放每日收益</span></div>
        <ol className="vpp-steps">
          <li><b>选个规模</b><span>默认 1MW / 2MWh 典型独立储能，可直接一键创建（可选叠江苏 2026 政策）</span></li>
          <li><b>秒出回放</b><span>创建即刻用历史真实电价和气象完成收益回放，无需手动刷新</span></li>
          <li><b>看清收益</b><span>支持任选起止日期，直接对比比基线模型、比传统午充晚放多赚多少钱</span></li>
        </ol>
        <div className="vpp-actions">
          <button className="vpp-primary" onClick={()=>setEditing('new')}>立即新建虚拟电厂</button>
        </div>
      </section>:<>
        {/* 首屏重点信息卡片：大字直接展示当前收益与相对基线的超额增收 */}
        {plant&&cur&&<section className="price-card vpp-hero">
          <div className="price-section-head">
            <div>
              <h2>{plant.params.name} · {STRATEGY_NAMES[strategy]}</h2>
              <p className="vpp-strategy-hint">{STRATEGY_HINTS[strategy]}</p>
            </div>
            <div className="vpp-switch">
              {STRATEGIES.map(st=><button key={st} className={strategy===st?'active':''} aria-pressed={strategy===st} onClick={()=>setStrategy(st)}>{STRATEGY_NAMES[st]}</button>)}
              <button className="vpp-link" onClick={()=>setEditing('edit')}>修改参数</button>
            </div>
          </div>

          <div className="vpp-range-bar">
            <span className="vpp-range-label">统计区间</span>
            <input type="date" aria-label="开始日期" value={startDate} min={minDate||undefined} max={endDate||maxDate||undefined} onChange={e=>setStartDate(e.target.value)}/>
            <span className="vpp-range-sep">至</span>
            <input type="date" aria-label="结束日期" value={endDate} min={startDate||minDate||undefined} max={maxDate||undefined} onChange={e=>setEndDate(e.target.value)}/>
            <div className="vpp-switch">
              <button type="button" className={!startDate&&!endDate?'active':''} onClick={()=>pickRecent(null)}>全部</button>
              <button type="button" className={!!maxDate&&endDate===maxDate&&startDate===shiftIso(maxDate,-6)?'active':''} onClick={()=>pickRecent(7)}>近 7 天</button>
              <button type="button" className={!!maxDate&&endDate===maxDate&&startDate===(minDate&&shiftIso(maxDate,-29)<minDate?minDate:shiftIso(maxDate,-29))?'active':''} onClick={()=>pickRecent(30)}>近 30 天</button>
            </div>
            {computing&&<span className="vpp-computing-tip">阶梯报价后台补算中，完成后自动更新…</span>}
          </div>

          <dl className="price-stats vpp-stats vpp-hero-stats">
            <div>
              <dt>较基线模型</dt>
              <dd className={(cur.summary.vs_naive_gain??0)<0?'negative':'best'}>{cur.summary.days?signedMoney(cur.summary.vs_naive_gain):(startDate||endDate?'无结算日':'计算中')}<small>{cur.summary.days?`元 / ${cur.summary.days} 天（vs 照抄昨天）`:''}</small></dd>
            </div>
            <div>
              <dt>较传统午充晚放</dt>
              <dd className={(cur.summary.algo_gain??0)<0?'negative':'best'}>{cur.summary.days?signedMoney(cur.summary.algo_gain):(startDate||endDate?'无结算日':'计算中')}<small>{cur.summary.days?`元 / ${cur.summary.days} 天`:''}</small></dd>
            </div>
            <div>
              <dt title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 损耗 − 运维">综合净收益</dt>
              <dd className={cur.summary.net<0?'negative':''}>{money(cur.summary.days?cur.summary.net:null)}<small>元 · 已结算 {cur.summary.days} 天（实盘 {cur.live.days} 天）</small></dd>
            </div>
            <div>
              <dt>估算静态回本</dt>
              <dd>{payback(cur.summary)}<small>总投资 {money(cur.summary.capex)} 元</small></dd>
            </div>
            <div>
              <dt>当前预测模型</dt>
              <dd className="text">{modelName(data.active_model)}<small>{maeDrop!=null&&maeDrop>0?`日前误差比基线降 ${maeDrop.toFixed(0)}%`:`共 ${data.accuracy.day_ahead.days} 天对比`}</small></dd>
            </div>
          </dl>

          <ProfitAdvantage summary={cur.summary} strategy={strategy} modelName={modelName(data.active_model)} plant={plant} onSwitchPureSpot={switchPureSpot} switching={switchingSpot}/>
          <DailyBars items={activeItems} selectedDate={shown} onSelectDate={setDate} idleDay={plant.params.aux_price*plant.params.power_mw*24}/>
          {!activeItems.length&&<div className="price-chart-empty">{startDate||endDate?'所选时间区间内暂无已结算记录，请放宽日期或点击「全部」。':'正在用历史真实电价回放，通常几秒内出结果（页面会自动刷新）。'}</div>}
        </section>}

        {/* 2. 所有电厂与三种策略横向对比 */}
        <section className="price-card">
          <div className="price-section-head"><h2>电厂与三种策略横向对比</h2><span>统一口径统计都已结算的 {Math.max(...data.plants.flatMap(p=>STRATEGIES.map(st=>p.strategies[st].compare.days)))} 天，单位元</span></div>
          <div className="price-table-wrap"><table className="price-table vpp-table">
            <thead><tr><th>名称</th><th>策略</th><th>规模</th><th>现货收益</th><th title="当前策略纯现货利润 − 基线模型（照抄昨天 + LP优化）同期利润">较基线模型</th><th title="当前策略纯现货利润 − 传统固定时段（11:00充/17:00放）同期利润">较传统午充晚放</th><th title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 损耗 − 运维">综合净收益</th><th>达理论上限</th><th>亏损天</th><th>估算回本</th></tr></thead>
            <tbody>{data.plants.flatMap(p=>{
              const bestNet=Math.max(...STRATEGIES.map(s=>p.strategies[s].compare.days?p.strategies[s].compare.net:-Infinity));
              return STRATEGIES.map(st=>{const v=p.strategies[st].compare,on=p.id===plant?.id&&st===strategy,top=v.days>0&&v.net===bestNet&&bestNet>-Infinity;return <tr key={`${p.id}-${st}`} className={on?'selected':''}>
                <td><button onClick={()=>{setSelected(p.id);setStrategy(st);}} aria-pressed={on}>{p.params.name}</button></td>
                <td>{STRATEGY_NAMES[st]}{top&&<span className="vpp-top-tag">最赚</span>}</td>
                <td>{p.params.power_mw}MW / {p.params.capacity_mwh}MWh</td>
                <td>{money(v.days?v.revenue:null)}</td>
                <td className={v.vs_naive_gain==null?'':v.vs_naive_gain>=0?'best':'negative'}>{v.days&&v.vs_naive_gain!=null?signedMoney(v.vs_naive_gain):'—'}</td>
                <td className={v.algo_gain==null?'':v.algo_gain>=0?'best':'negative'}>{v.days&&v.algo_gain!=null?signedMoney(v.algo_gain):'—'}</td>
                <td className={v.net<0?'negative':''}>{money(v.days?v.net:null)}</td>
                <td>{percent(v.capture)}</td><td>{v.days?v.loss_days:'—'}</td><td>{payback(v)}</td></tr>;});
            })}</tbody>
          </table></div>
        </section>

        {/* 3. 盈亏测算、江苏政策收益拆解与苏北/苏南分区情景 */}
        {plant&&cur&&<Economics plant={plant} summary={cur.summary} strategy={strategy} onOpenEdit={()=>setEditing('edit')}/>}

        {/* 4. 逐日充放电曲线与账本 */}
        {plant&&item&&<section className="price-card">
          <div className="price-section-head"><h2>{shortDate(item.date)}的充放电计划 <Kind kind={item.kind}/></h2>
            <div className="vpp-switch"><button disabled={index<=0} onClick={()=>setDate(activeItems[index-1].date)}>前一天</button>
              <CustomSelect size="sm" searchable searchPlaceholder="搜索日期…" ariaLabel="选择日期" align="right" value={shown} onChange={setDate} options={[...activeItems].reverse().map(i=>({value:i.date,label:i.date}))} />
              <button disabled={index>=activeItems.length-1} onClick={()=>setDate(activeItems[index+1].date)}>后一天</button></div></div>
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

        {plant&&activeItems.length>0&&<section className="price-card">
          <div className="price-section-head"><h2>逐日账本</h2><span>利润已扣电池损耗，点击日期可看当天充放电曲线</span></div>
          <div className="price-table-wrap vpp-ledger"><table className="price-table vpp-table">
            <thead><tr><th>日期</th><th>类型</th><th>采用预测</th><th>预计</th><th>实际</th><th>理论上限</th><th>状态</th></tr></thead>
            <tbody>{[...activeItems].reverse().map(i=><tr key={i.date} className={i.date===shown?'selected':''}>
              <td><button onClick={()=>setDate(i.date)}>{i.date}</button></td><td><Kind kind={i.kind}/></td><td>{modelName(i.model)}</td><td>{money(i.expected)}</td>
              <td className={(i.profit??0)<0?'negative':''}>{money(i.profit)}</td><td>{money(i.optimal)}</td><td>{statusText(i)}</td></tr>)}</tbody>
          </table></div>
        </section>}
      </>}

      {/* 4.5 Phase G/H 明日物理电网联动申报预案 */}
      {plant&&<LiveVppGridPlanCard apiUrl={`/api/vpp/live-grid-plan?plant_id=${plant.id}`} plantLabel={plant.params.name}/>}

      {/* 5. 底层预测模型详情：次日预测 + 当天实时滚动预测 */}
      <ForecastPanel data={data} tick={tick} onChanged={()=>setTick(t=>t+1)}/>
      <RollingPanel data={data} tick={tick}/>

      <p className="price-source">电价数据 {data.data.first??'—'} 至 {data.data.last??'—'}，共 {data.data.days} 天{data.data.missing.length?`；缺 ${data.data.missing.map(shortDate).join('、')}`:''}{data.data.incomplete.length?`；不完整 ${data.data.incomplete.map(shortDate).join('、')}`:''}。IFS 集合预报已存 {data.ensemble.days} 天{data.ensemble.last?`（至 ${data.ensemble.last}）`:''}。气象数据基于江苏 1,837 座新能源场站装机加权聚类，来自自部署与 <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>。<br/>
        研究模拟：你的电厂和账本只有自己能看到；按全省均价结算，不考虑自身对市场价格的冲击，回本年限由样本天数外推，不构成投资依据。电价来自第三方非公开接口，未经官方核验。</p>
    </>}
  </main>;
}

type DemoPreset='1mw2h'|'10mw20h'|'10mw40h';
type DemoStrategy='rolling'|'fixed';
type DemoOverview=Overview&{is_demo:boolean;preset:DemoPreset;policy:boolean;items_by_strategy:Record<DemoStrategy,Item[]>};

const DEMO_PRESETS:{id:DemoPreset;label:string}[]=[
  {id:'1mw2h',label:'1MW / 2MWh（2h 独立）'},
  {id:'10mw20h',label:'10MW / 20MWh（2h 电网侧）'},
  {id:'10mw40h',label:'10MW / 40MWh（4h 长时）'},
];
const DEMO_STRATEGIES:DemoStrategy[]=['rolling','fixed'];
const vppDemoCache=new Map<string,DemoOverview>();

function VppDemoApp({onRequireLogin,onRequireRegister,tabBar}:{onRequireLogin:()=>void;onRequireRegister:()=>void;tabBar?:ReactNode}){
  const [preset,setPreset]=useState<DemoPreset>('1mw2h'),[policy,setPolicy]=useState(false),[model,setModel]=useState<ModelId>('blend');
  const [strategy,setStrategy]=useState<DemoStrategy>('rolling'),[startDate,setStartDate]=useState(''),[endDate,setEndDate]=useState('');
  const [date,setDate]=useState(''),[day,setDay]=useState<DayDetail|null>(null);
  const qs=new URLSearchParams({preset,policy:String(policy),model});
  if(startDate)qs.set('start',startDate);
  if(endDate)qs.set('end',endDate);
  const queryKey=qs.toString();
  const [data,setData]=useState<DemoOverview|null>(()=>vppDemoCache.get(queryKey)??null);
  const [loading,setLoading]=useState(()=>!vppDemoCache.has(queryKey)),[error,setError]=useState(''),[retryKey,setRetryKey]=useState(0);

  useEffect(()=>{
    const cached=vppDemoCache.get(queryKey);
    if(cached){setData(cached);setLoading(false);}else setLoading(true);
    setError('');
    const abort=new AbortController();
    fetchJson<DemoOverview>(`/api/vpp/demo/overview?${queryKey}`,{signal:abort.signal,timeout:30000})
      .then(v=>{vppDemoCache.set(queryKey,v);setData(v);setError('');})
      .catch(e=>{if(!abort.signal.aborted)setError(e instanceof Error?e.message:'体验数据读取失败');})
      .finally(()=>{if(!abort.signal.aborted)setLoading(false);});
    return()=>abort.abort();
  },[queryKey,retryKey]);

  const plant=data?.plants[0]??null;
  const cur=plant?.strategies[strategy];
  const items=data?.items_by_strategy?.[strategy]??[];
  const shown=items.some(i=>i.date===date)?date:items[items.length-1]?.date??'';

  useEffect(()=>{
    if(!shown){setDay(null);return;}
    const abort=new AbortController();
    const dayQs=new URLSearchParams({date:shown,strategy,preset,policy:String(policy),model});
    fetchJson<DayDetail>(`/api/vpp/demo/day?${dayQs}`,{signal:abort.signal,timeout:20000})
      .then(setDay)
      .catch(()=>{});
    return()=>abort.abort();
  },[shown,strategy,preset,policy,model]);

  const modelName=(id:ModelId)=>data?.models.find(m=>m.id===id)?.name??id;
  const index=items.findIndex(i=>i.date===shown),item=items[index];
  const activeMae=data?.accuracy.day_ahead.mae[model],naiveMae=data?.accuracy.day_ahead.mae.naive;
  const maeDrop=activeMae!=null&&naiveMae!=null&&naiveMae>0?((naiveMae-activeMae)/naiveMae*100):null;
  const minDate=data?.date_range?.first??data?.data.first??'';
  const maxDate=data?.date_range?.last??data?.data.last??'';
  const pickRecent=(n:number|null)=>{
    if(n==null||!maxDate){setStartDate('');setEndDate('');return;}
    const s=shiftIso(maxDate,-(n-1));
    setStartDate(minDate&&s<minDate?minDate:s);
    setEndDate(maxDate);
  };

  return <main className="price-page vpp-page">
    <header className="price-heading vpp-heading">
      <div className="vpp-title-block">
        <div className="price-eyebrow">江苏 · 独立储能模拟工作台 · 免登录只读体验</div>
        <h1>储能虚拟电厂</h1>
        <p>用江苏 1,837 座新能源场站气象预测电价，自动优化充放电并按真实电价记账，对比 AI 模型与基线多赚多少钱。</p>
      </div>
      <div className="vpp-account">
        <button type="button" className="vpp-primary" onClick={onRequireLogin}>登录保存自定义电厂</button>
        <button type="button" onClick={onRequireRegister}>免费注册</button>
      </div>
    </header>
    {tabBar}

    <section className="price-card vpp-demo-bar" aria-label="访客沙盒参数配置">
      <div className="vpp-demo-bar-head">
        <div className="vpp-demo-title">
          <span className="vpp-demo-badge">只读体验沙盒</span>
          <strong>实时回放江苏真实电力现货电价（最近 45 天样本）</strong>
        </div>
        <span className="vpp-demo-note">切换规模、政策或预测模型即时重算；登录后可保存多座自定义电厂与实盘账本</span>
      </div>
      <div className="vpp-demo-controls">
        <div className="vpp-demo-group">
          <span className="vpp-demo-label">储能规模</span>
          <div className="vpp-switch">
            {DEMO_PRESETS.map(p=><button key={p.id} type="button" className={preset===p.id?'active':''} aria-pressed={preset===p.id} onClick={()=>setPreset(p.id)}>{p.label}</button>)}
          </div>
        </div>
        <div className="vpp-demo-group">
          <span className="vpp-demo-label">收益口径</span>
          <div className="vpp-switch">
            <button type="button" className={!policy?'active':''} aria-pressed={!policy} onClick={()=>setPolicy(false)}>纯现货套利</button>
            <button type="button" className={policy?'active':''} aria-pressed={policy} onClick={()=>setPolicy(true)}>含江苏 2026 政策</button>
          </div>
        </div>
        <div className="vpp-demo-group">
          <span className="vpp-demo-label">电价预测模型</span>
          <div className="vpp-switch">
            {(data?.models??[{id:'blend' as ModelId,name:'融合集成'},{id:'boost' as ModelId,name:'梯度提升树'},{id:'ridge' as ModelId,name:'线性回归'},{id:'naive' as ModelId,name:'照抄昨天'}]).map(m=>
              <button key={m.id} type="button" className={model===m.id?'active':''} aria-pressed={model===m.id} onClick={()=>setModel(m.id)}>{m.name}</button>
            )}
          </div>
        </div>
      </div>
    </section>

    {error&&<div className="price-error"><span>{error}</span><button type="button" onClick={()=>setRetryKey(k=>k+1)}>重试</button></div>}
    {!data&&loading?<div className="price-empty">正在加载江苏现货电价与虚拟电厂体验沙盒…</div>:data&&<div style={{opacity:loading?.68:1,transition:'opacity .15s ease'}}>
      {plant&&cur&&<section className="price-card vpp-hero">
        <div className="price-section-head">
          <div>
            <h2>{plant.params.name} · {STRATEGY_NAMES[strategy]}</h2>
            <p className="vpp-strategy-hint">{STRATEGY_HINTS[strategy]}</p>
          </div>
          <div className="vpp-switch">
            {DEMO_STRATEGIES.map(st=><button key={st} type="button" className={strategy===st?'active':''} aria-pressed={strategy===st} onClick={()=>setStrategy(st)}>{STRATEGY_NAMES[st]}</button>)}
            <button type="button" className="vpp-link" onClick={onRequireLogin}>自定义参数（登录）</button>
          </div>
        </div>

        <div className="vpp-range-bar">
          <span className="vpp-range-label">统计区间</span>
          <input type="date" aria-label="开始日期" value={startDate} min={minDate||undefined} max={endDate||maxDate||undefined} onChange={e=>setStartDate(e.target.value)}/>
          <span className="vpp-range-sep">至</span>
          <input type="date" aria-label="结束日期" value={endDate} min={startDate||minDate||undefined} max={maxDate||undefined} onChange={e=>setEndDate(e.target.value)}/>
          <div className="vpp-switch">
            <button type="button" className={!startDate&&!endDate?'active':''} onClick={()=>pickRecent(null)}>全部</button>
            <button type="button" className={!!maxDate&&endDate===maxDate&&startDate===shiftIso(maxDate,-6)?'active':''} onClick={()=>pickRecent(7)}>近 7 天</button>
            <button type="button" className={!!maxDate&&endDate===maxDate&&startDate===(minDate&&shiftIso(maxDate,-29)<minDate?minDate:shiftIso(maxDate,-29))?'active':''} onClick={()=>pickRecent(30)}>近 30 天</button>
          </div>
          {loading&&<span className="vpp-computing-tip">重算中…</span>}
        </div>

        <dl className="price-stats vpp-stats vpp-hero-stats">
          <div>
            <dt>较基线模型</dt>
            <dd className={(cur.summary.vs_naive_gain??0)<0?'negative':'best'}>{cur.summary.days?signedMoney(cur.summary.vs_naive_gain):(startDate||endDate?'无结算日':'暂无样本')}<small>{cur.summary.days?`元 / ${cur.summary.days} 天（vs 照抄昨天）`:''}</small></dd>
          </div>
          <div>
            <dt>较传统午充晚放</dt>
            <dd className={(cur.summary.algo_gain??0)<0?'negative':'best'}>{cur.summary.days?signedMoney(cur.summary.algo_gain):(startDate||endDate?'无结算日':'暂无样本')}<small>{cur.summary.days?`元 / ${cur.summary.days} 天`:''}</small></dd>
          </div>
          <div>
            <dt title="现货收益 + 补贴及爬坡/调频闲置补偿 − 线损系统运行费 − 损耗输配差额 + 容量电价等固定收入 − 损耗 − 运维">综合净收益</dt>
            <dd className={cur.summary.net<0?'negative':''}>{money(cur.summary.days?cur.summary.net:null)}<small>元 · 回放 {cur.summary.days} 天</small></dd>
          </div>
          <div>
            <dt>估算静态回本</dt>
            <dd>{payback(cur.summary)}<small>总投资 {money(cur.summary.capex)} 元</small></dd>
          </div>
          <div>
            <dt>当前预测模型</dt>
            <dd className="text">{modelName(model)}<small>{maeDrop!=null&&maeDrop>0?`日前误差比基线降 ${maeDrop.toFixed(0)}%`:`共 ${data.accuracy.day_ahead.days} 天对比`}</small></dd>
          </div>
        </dl>

        <ProfitAdvantage summary={cur.summary} strategy={strategy} modelName={modelName(model)} plant={plant} onSwitchPureSpot={()=>setPolicy(false)} switching={loading}/>
        <DailyBars items={items} selectedDate={shown} onSelectDate={setDate} idleDay={plant.params.aux_price*plant.params.power_mw*24}/>
        {!items.length&&<div className="price-chart-empty">{startDate||endDate?'所选时间区间内暂无已结算记录，请放宽日期或点击「全部」。':'当前环境暂无历史电价回放数据。'}</div>}
      </section>}

      {plant&&items.length>0&&<section className="price-card">
        <div className="price-section-head"><h2>双策略横向对比 · {plant.params.name}</h2><span>统一口径对比，登录后可额外启用「阶梯报价」与多电厂对比</span></div>
        <div className="price-table-wrap"><table className="price-table vpp-table">
          <thead><tr><th>策略</th><th>现货收益</th><th>较基线模型</th><th>较传统午充晚放</th><th>综合净收益</th><th>达理论上限</th><th>亏损天</th><th>估算回本</th></tr></thead>
          <tbody>{DEMO_STRATEGIES.map(st=>{
            const v=plant.strategies[st].compare,on=st===strategy;
            const bestNet=Math.max(...DEMO_STRATEGIES.map(s=>plant.strategies[s].compare.days?plant.strategies[s].compare.net:-Infinity));
            const top=v.days>0&&v.net===bestNet&&bestNet>-Infinity;
            return <tr key={st} className={on?'selected':''}>
              <td><button type="button" onClick={()=>setStrategy(st)} aria-pressed={on}>{STRATEGY_NAMES[st]}</button>{top&&<span className="vpp-top-tag">最赚</span>}</td>
              <td>{money(v.days?v.revenue:null)}</td>
              <td className={v.vs_naive_gain==null?'':v.vs_naive_gain>=0?'best':'negative'}>{v.days&&v.vs_naive_gain!=null?signedMoney(v.vs_naive_gain):'—'}</td>
              <td className={v.algo_gain==null?'':v.algo_gain>=0?'best':'negative'}>{v.days&&v.algo_gain!=null?signedMoney(v.algo_gain):'—'}</td>
              <td className={v.net<0?'negative':''}>{money(v.days?v.net:null)}</td>
              <td>{percent(v.capture)}</td><td>{v.days?v.loss_days:'—'}</td><td>{payback(v)}</td>
            </tr>;
          })}</tbody>
        </table></div>
      </section>}

      {plant&&cur&&<Economics plant={plant} summary={cur.summary} strategy={strategy} onOpenEdit={()=>setPolicy(true)}/>}

      {plant&&item&&<section className="price-card">
        <div className="price-section-head"><h2>{shortDate(item.date)}的充放电计划 <Kind kind={item.kind}/></h2>
          <div className="vpp-switch"><button type="button" disabled={index<=0} onClick={()=>setDate(items[index-1].date)}>前一天</button>
            <CustomSelect size="sm" searchable searchPlaceholder="搜索日期…" ariaLabel="选择日期" align="right" value={shown} onChange={setDate} options={[...items].reverse().map(i=>({value:i.date,label:i.date}))} />
            <button type="button" disabled={index>=items.length-1} onClick={()=>setDate(items[index+1].date)}>后一天</button></div></div>
        <dl className="price-stats vpp-stats">
          <div><dt>状态</dt><dd className="text">{statusText(item)}</dd></div>
          <div><dt>预计利润</dt><dd>{money(item.expected)}<small>元</small></dd></div>
          <div><dt>实际利润</dt><dd className={(item.profit??0)<0?'negative':''}>{money(item.profit)}<small>元</small></dd></div>
          <div><dt>理论上限</dt><dd>{money(item.optimal)}<small>元</small></dd></div>
          <div><dt>放电量</dt><dd>{item.discharge_mwh.toFixed(2)}<small>MWh</small></dd></div>
        </dl>
        {day&&day.date===shown?<><DayChart key={`${day.date}-${day.strategy}-${preset}-${model}`} day={day}/>
          <p className="price-note">事后回放：只使用当时应该已知的数据，严格屏蔽未来价格。采用{modelName(day.model)}的预测。{day.train_days>0&&`模型训练样本 ${day.train_days} 天。`}
            {day.strategy==='rolling'&&` 双市场滚动：日前锁定合约收益 ${money(item.da_revenue)} 元，日内实时偏差调整收益 ${money(item.rt_revenue)} 元。`}</p></>:<div className="price-chart-empty">读取中…</div>}
      </section>}

      {plant&&<LiveVppGridPlanCard apiUrl={`/api/vpp/demo/live-grid-plan?preset=${preset}&policy=${policy}`} plantLabel={plant.params.name}/>}

      <ForecastPanel data={data} tick={0} onChanged={()=>{}} apiBase="/api/vpp/demo" onSelectModel={setModel}/>
      <RollingPanel data={data} tick={0} apiBase="/api/vpp/demo"/>

      <section className="price-card vpp-demo-cta">
        <div>
          <h2>登录解锁个人虚拟电厂工作台</h2>
          <p>自定义任意充放电功率、电池效率、损耗与江苏政策参数，启用「阶梯报价」策略并持久化每日实盘锁定账本。</p>
        </div>
        <div className="vpp-actions" style={{marginTop:0}}>
          <button type="button" className="vpp-primary" onClick={onRequireLogin}>立即登录</button>
          <button type="button" onClick={onRequireRegister}>3 秒免费注册</button>
        </div>
      </section>

      <p className="price-source">电价数据 {data.data.first??'—'} 至 {data.data.last??'—'}，共 {data.data.days} 天。IFS 集合预报已存 {data.ensemble.days} 天{data.ensemble.last?`（至 ${data.ensemble.last}）`:''}。气象数据基于江苏 1,837 座新能源场站装机加权聚类，来自自部署与 <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>。<br/>
        只读体验沙盒：基于公开江苏现货电价实时试算，按全省均价结算，不构成投资依据。电价来自第三方非公开接口，未经官方核验。</p>
    </div>}
  </main>;
}

export default function VppPage({email,onRequireLogin,onRequireRegister,onAuthExpired}:{email:string|null|undefined;onRequireLogin:()=>void;onRequireRegister:()=>void;onAuthExpired:()=>void}){
  const [modeTab,setModeTab]=useState<'national'|'jiangsu'>(()=>email?'jiangsu':'national');
  const userPickedRef=useRef(false);
  useEffect(()=>{
    if(userPickedRef.current||email===undefined)return;
    setModeTab(email?'jiangsu':'national');
  },[email]);
  const pickTab=(tab:'national'|'jiangsu')=>{userPickedRef.current=true;setModeTab(tab);};
  const tabBar=<div className="vpp-mode-tabs" role="tablist" aria-label="虚拟电厂与储能测算视图">
    <button type="button" role="tab" aria-selected={modeTab==='national'} className={modeTab==='national'?'active':''} onClick={()=>pickTab('national')}>全国 29 省储能套利测算 & 收益榜</button>
    <button type="button" role="tab" aria-selected={modeTab==='jiangsu'} className={modeTab==='jiangsu'?'active':''} onClick={()=>pickTab('jiangsu')}>江苏 AI 虚拟电厂工作台</button>
  </div>;

  if(modeTab==='national'){
    return <main className="price-page vpp-page">
      <header className="price-heading vpp-heading">
        <div className="vpp-title-block">
          <div className="price-eyebrow">全国 29 省 · 独立储能现货套利测算</div>
          <h1>储能套利收益榜与虚拟电厂</h1>
          <p>复用全国 29 省真实分时现货出清电价，自由设定储能规模与充放效率，一键对比各省纯现货套利收益、循环次数与回本周期。</p>
        </div>
        {email===null&&<div className="vpp-account">
          <button type="button" className="vpp-primary" onClick={onRequireLogin}>登录管理我的电厂</button>
          <button type="button" onClick={onRequireRegister}>免费注册</button>
        </div>}
      </header>
      {tabBar}
      <StorageRankPanel/>
    </main>;
  }

  if(email===undefined)return <main className="price-page vpp-page"><div className="price-empty">读取中…</div></main>;
  if(email===null)return <VppDemoApp tabBar={tabBar} onRequireLogin={onRequireLogin} onRequireRegister={onRequireRegister}/>;
  return <VppApp key={email} tabBar={tabBar} email={email} onLogout={onAuthExpired}/>;
}
