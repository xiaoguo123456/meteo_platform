import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, model_validator

from . import ensemble, forecast, optimize, prices, rolling, service, store
from .auth import current_user


def private(response: Response):
    response.headers['Cache-Control'] = 'no-store'


# 整个模块需要登录；响应含个人数据，不允许被缓存。
router = APIRouter(prefix='/api/vpp', dependencies=[Depends(current_user), Depends(private)])
MAX_PLANTS = 5
STRATEGY = r'^(fixed|bid|rolling)$'
_background = set()
_overview_cache: dict[tuple, dict] = {}


class ModelChoice(BaseModel):
    model: Literal['naive', 'ridge', 'boost', 'blend']


class PlantParams(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    power_mw: float = Field(gt=0, le=1000)
    capacity_mwh: float = Field(gt=0, le=4000)
    charge_efficiency: float = Field(ge=0.5, le=1)
    discharge_efficiency: float = Field(ge=0.5, le=1)
    soc_min: float = Field(ge=0, lt=1)
    soc_max: float = Field(gt=0, le=1)
    max_cycles: float = Field(gt=0, le=4)
    degradation_cost: float = Field(ge=0, le=2000)
    capex_per_kwh: float = Field(ge=0, le=10000)
    om_rate: float = Field(ge=0, le=0.2)
    # 收入与费用，默认都是 0，数值由用户核实或选江苏参考预设填入。
    # 容量电价、其他固定收入：元/kW·年；放电补贴、充电附加费（线损+系统运行费）、输配电价（充缴放退）：元/MWh；闲置爬坡/调频补偿：元/MW·h。
    capacity_price: float = Field(0, ge=0, le=1000)
    ancillary_income: float = Field(0, ge=0, le=1000)
    discharge_subsidy: float = Field(0, ge=0, le=2000)
    charge_fee: float = Field(0, ge=0, le=1000)
    transmission_fee: float = Field(0, ge=0, le=1000)
    aux_price: float = Field(0, ge=0, le=500)

    @model_validator(mode='after')
    def check(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('请填写名称')
        if self.soc_max - self.soc_min < 0.05:
            raise ValueError('电量上限至少要比下限高 5%')
        return self


def recompute():
    task = asyncio.create_task(service.recompute())
    _background.add(task)
    task.add_done_callback(_background.discard)


def found(plant_id, user):
    store.initialize()
    plant = store.plant(plant_id, user['id'])
    if not plant:
        raise HTTPException(404, '虚拟电厂不存在')
    return plant


def _in_range(day_str, start, end):
    return (not start or day_str >= start) and (not end or day_str <= end)


@router.get('/overview')
def overview(start: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
             end: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
             user=Depends(current_user)):
    store.initialize()
    from ..price import store as price_store
    today_str = service.beijing_now().date().isoformat()
    cache_key = (user['id'], start, end, store.db_stamp(), price_store.db_stamp(), today_str, service.STATUS.get('last_run_at'), service.STATUS.get('error'))
    if cache_key in _overview_cache:
        return _overview_cache[cache_key]
    days = prices.load()
    raw_ledgers = [(plant, {name: service.ledger(plant['id'], days, today=today_str, strategy=name) for name in service.STRATEGIES}) for plant in store.plants(user['id'])]
    all_settled = sorted({i['date'] for _, by in raw_ledgers for items in by.values() for i in items if i['status'] == 'settled'})
    ledgers = [(plant, {name: [i for i in items if _in_range(i['date'], start, end)] for name, items in by.items()})
               for plant, by in raw_ledgers]
    # 横向对比只统计所有“电厂×策略”在选定区间内都已结算的日期，避免天数不同造成的偏差。
    # 刚创建、还在回放的不参与取交集，否则整张表会暂时清空。
    dates = [{i['date'] for i in items if i['status'] == 'settled'} for _, by in ledgers for items in by.values()]
    dates = [d for d in dates if d]
    shared = set.intersection(*dates) if dates else set()
    plants = [{**plant, 'strategies': {name: {'compare': service.summarize([i for i in items if i['date'] in shared], plant['params']),
                                              'summary': service.summarize(items, plant['params']),
                                              'live': service.summarize([i for i in items if i['kind'] == 'live'], plant['params'])}
                                       for name, items in by.items()}}
              for plant, by in ledgers]
    result = {'plants': plants, 'models': [{'id': k, 'name': v} for k, v in forecast.MODELS.items()],
              'active_model': store.active_model(user['id']), 'accuracy': service.accuracy(today=today_str), 'rolling_accuracy': service.rolling_accuracy(today=today_str),
              'data': service.coverage(days, today=today_str), 'date_range': {'first': all_settled[0] if all_settled else None, 'last': all_settled[-1] if all_settled else None},
              'ensemble': ensemble.status(), 'status': service.STATUS, 'email': user['email']}
    if len(_overview_cache) > 32:
        _overview_cache.clear()
    _overview_cache[cache_key] = result
    return result


@router.get('/forecast')
def forecasts(date: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$')):
    store.initialize()
    return service.forecast_day(date)


@router.get('/rolling')
def rolling_forecast(date: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$')):
    store.initialize()
    return service.rolling_day(date)


@router.put('/model')
async def choose_model(payload: ModelChoice, user=Depends(current_user)):
    store.initialize()
    store.set_active_model(user['id'], payload.model)
    for p in store.plants(user['id']):
        await asyncio.to_thread(service.make_plans, None, p['id'], ('rolling', 'fixed'))
    recompute()
    return {'model': payload.model}


@router.get('/plants/{plant_id}')
def detail(plant_id: int, strategy: str = Query('fixed', pattern=STRATEGY),
           start: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
           end: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
           user=Depends(current_user)):
    found(plant_id, user)
    items = [i for i in service.ledger(plant_id, strategy=strategy) if _in_range(i['date'], start, end)]
    return {'items': items}


@router.get('/plants/{plant_id}/day')
def day(plant_id: int, date: str = Query(pattern=r'^\d{4}-\d{2}-\d{2}$'), strategy: str = Query('fixed', pattern=STRATEGY),
        user=Depends(current_user)):
    found(plant_id, user)
    with store.db() as c:
        plan = c.execute('SELECT * FROM plans WHERE plant_id=? AND target_date=? AND strategy=?', (plant_id, date, strategy)).fetchone()
        if not plan:
            raise HTTPException(404, '这一天没有计划')
        params = json.loads(plan['params'])
        predicted = c.execute('SELECT * FROM forecasts WHERE target_date=? AND model=?', (date, plan['model'])).fetchone()
    actual = prices.load().get(date)
    charge, discharge = json.loads(plan['charge']), json.loads(plan['discharge'])
    da_charge, da_discharge = list(charge), list(discharge)
    raw_meta = json.loads(plan['meta']) if plan['meta'] else {}
    bid_meta = raw_meta if strategy == 'bid' and raw_meta else None
    init_soc = raw_meta.get('init_soc', params['soc_min']) if isinstance(raw_meta, dict) else params['soc_min']
    cleared = False
    now_dt = service.beijing_now()
    today_iso = now_dt.date().isoformat()
    params_key = json.dumps(params, sort_keys=True)
    # 阶梯报价：日前价公布、这一天结束后，显示按实际日前价出清的充放电，而不是预期出清。
    if strategy == 'bid' and bid_meta and date < today_iso and actual and prices.complete(actual['day_ahead']):
        charge, discharge = (list(x) for x in service.cleared_schedule(tuple(actual['day_ahead']), params_key, json.dumps(bid_meta, sort_keys=True)))
        cleared = True
    elif strategy == 'rolling' and actual and prices.complete(actual['day_ahead']):
        saved_spread = raw_meta.get('dart_spread') if isinstance(raw_meta, dict) else None
        prior = tuple(saved_spread) if saved_spread else tuple(rolling.slot_spread_prior(prices.load(), date, lag=2))
        if date < today_iso and prices.complete(actual['real_time']):
            charge, discharge = (list(x) for x in service.rolling_schedule(
                tuple(actual['day_ahead']), tuple(actual['real_time']), tuple(da_charge), tuple(da_discharge), params_key, init_soc, prior
            ))
            cleared = True
        elif date == today_iso:
            k_known = service.known_slots(actual['real_time'], now_dt)
            charge, discharge = optimize.reoptimize_intraday(
                actual['day_ahead'], actual['real_time'], da_charge, da_discharge, params,
                initial_soc=init_soc, cutoff_limit=k_known, spread_prior=prior
            )
    return {'date': date, 'strategy': strategy, 'bid': bid_meta, 'cleared': cleared, 'kind': plan['kind'], 'created_at': plan['created_at'],
            'model': plan['model'], 'market': plan['market'], 'params': params, 'init_soc': init_soc,
            'da_charge': da_charge, 'da_discharge': da_discharge,
            'train_days': predicted['train_days'],
            'predicted': {k: json.loads(predicted[k]) for k in forecast.TARGETS},
            'actual': {k: actual[k] if actual else [None]*prices.SLOTS for k in forecast.TARGETS},
            'charge': charge, 'discharge': discharge, 'soc': optimize.soc_curve(charge, discharge, params, initial_soc=init_soc)}


@router.post('/plants')
async def create(payload: PlantParams, user=Depends(current_user)):
    store.initialize()
    if len(store.plants(user['id'])) >= MAX_PLANTS:
        raise HTTPException(409, f'每人最多创建 {MAX_PLANTS} 个虚拟电厂')
    plant_id = store.create_plant(user['id'], payload.model_dump(), service.beijing_now().isoformat(timespec='seconds'))
    # 同步秒级算出 rolling + fixed 计划，创建完立刻出结果无需刷新；耗时较长的 bid 放后台补算。
    await asyncio.to_thread(service.make_plans, None, plant_id, ('rolling', 'fixed'))
    recompute()
    return {'id': plant_id}


@router.put('/plants/{plant_id}')
async def update(plant_id: int, payload: PlantParams, user=Depends(current_user)):
    found(plant_id, user)
    store.update_plant(user['id'], plant_id, payload.model_dump(), service.beijing_now().isoformat(timespec='seconds'))
    await asyncio.to_thread(service.make_plans, None, plant_id, ('rolling', 'fixed'))
    recompute()
    return {'id': plant_id}


@router.delete('/plants/{plant_id}')
def delete(plant_id: int, user=Depends(current_user)):
    found(plant_id, user)
    store.delete_plant(user['id'], plant_id)
    return {'ok': True}
