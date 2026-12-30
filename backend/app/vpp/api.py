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
_detail_cache: dict[tuple, dict] = {}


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
    today_str = service.beijing_now().date().isoformat()
    cache_key = (
        user['id'],
        start,
        end,
        store.user_overview_version(user['id']),
        prices.content_stamp(),
        today_str,
    )
    status_sig = (service.STATUS.get('last_run_at'), service.STATUS.get('error'))
    cached = _overview_cache.get(cache_key)
    if cached is not None:
        if cached['status_sig'] != status_sig:
            payload = {**cached['data'], 'status': dict(service.STATUS)}
            cached['status_sig'] = status_sig
            cached['bytes'] = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return Response(content=cached['bytes'], media_type='application/json', headers={'Cache-Control': 'no-store'})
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
                                              'live': service.summarize([i for i in items if i['kind'] == 'live'], plant['params']),
                                              'items': items}
                                       for name, items in by.items()}}
              for plant, by in ledgers]
    result = {'plants': plants, 'models': [{'id': k, 'name': v} for k, v in forecast.MODELS.items()],
              'active_model': store.active_model(user['id']), 'accuracy': service.accuracy(today=today_str), 'rolling_accuracy': service.rolling_accuracy(today=today_str),
              'data': service.coverage(days, today=today_str), 'date_range': {'first': all_settled[0] if all_settled else None, 'last': all_settled[-1] if all_settled else None},
              'ensemble': ensemble.status(), 'status': dict(service.STATUS), 'email': user['email']}
    raw_bytes = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(_overview_cache) > 32:
        _overview_cache.clear()
    _overview_cache[cache_key] = {'data': result, 'status_sig': status_sig, 'bytes': raw_bytes}
    return Response(content=raw_bytes, media_type='application/json', headers={'Cache-Control': 'no-store'})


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
    today_str = service.beijing_now().date().isoformat()
    cache_key = (
        plant_id,
        strategy,
        start,
        end,
        store.plant_ledger_version(plant_id, strategy),
        prices.content_stamp(),
        today_str,
    )
    cached = _detail_cache.get(cache_key)
    if cached is not None:
        return Response(content=cached, media_type='application/json', headers={'Cache-Control': 'no-store'})
    items = [i for i in service.ledger(plant_id, today=today_str, strategy=strategy) if _in_range(i['date'], start, end)]
    raw_bytes = json.dumps({'items': items}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(_detail_cache) > 64:
        _detail_cache.clear()
    _detail_cache[cache_key] = raw_bytes
    return Response(content=raw_bytes, media_type='application/json', headers={'Cache-Control': 'no-store'})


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
    if not predicted:
        raise HTTPException(404, '该日期暂无对应模型预测数据，请稍后刷新')
    days = prices.load()
    actual = days.get(date)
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
        cached_sched = service.settled_schedule(plant_id, plan, actual, days=days)
        if cached_sched is not None:
            charge, discharge = list(cached_sched[0]), list(cached_sched[1])
        else:
            charge, discharge = (list(x) for x in service.cleared_schedule(tuple(actual['day_ahead']), params_key, json.dumps(bid_meta, sort_keys=True)))
        cleared = True
    elif strategy == 'rolling' and actual and prices.complete(actual['day_ahead']):
        if date < today_iso and prices.complete(actual['real_time']):
            cached_sched = service.settled_schedule(plant_id, plan, actual, days=days)
            if cached_sched is not None:
                charge, discharge = list(cached_sched[0]), list(cached_sched[1])
            else:
                saved_spread = raw_meta.get('dart_spread') if isinstance(raw_meta, dict) else None
                prior = tuple(saved_spread) if saved_spread else tuple(rolling.slot_spread_prior(days, date, lag=2))
                charge, discharge = (list(x) for x in service.rolling_schedule(
                    tuple(actual['day_ahead']), tuple(actual['real_time']), tuple(da_charge), tuple(da_discharge), params_key, init_soc, prior
                ))
            cleared = True
        elif date == today_iso:
            saved_spread = raw_meta.get('dart_spread') if isinstance(raw_meta, dict) else None
            prior = tuple(saved_spread) if saved_spread else tuple(rolling.slot_spread_prior(days, date, lag=2))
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


# ── 免登录只读沙盒 Demo（仅读取公开的江苏现货电价与公共模型预测，不触碰任何用户表） ──────
demo_router = APIRouter(prefix='/api/vpp/demo')
_demo_plan_cache: dict[tuple, dict] = {}

_DEMO_BASE_PARAMS = {
    'charge_efficiency': 0.92,
    'discharge_efficiency': 0.92,
    'soc_min': 0.05,
    'soc_max': 0.95,
    'max_cycles': 1.0,
    'degradation_cost': 50.0,
    'capex_per_kwh': 800.0,
    'om_rate': 0.02,
    'capacity_price': 0.0,
    'ancillary_income': 0.0,
    'discharge_subsidy': 0.0,
    'charge_fee': 0.0,
    'transmission_fee': 0.0,
    'aux_price': 0.0,
}

_DEMO_PRESETS: dict[str, dict] = {
    '1mw2h': {'name': '示例 · 苏州 1MW/2MWh 储能', 'power_mw': 1.0, 'capacity_mwh': 2.0},
    '10mw20h': {'name': '示例 · 盐城 10MW/20MWh 储能', 'power_mw': 10.0, 'capacity_mwh': 20.0},
    '10mw40h': {'name': '示例 · 南通 10MW/40MWh 储能', 'power_mw': 10.0, 'capacity_mwh': 40.0},
}
_DEMO_STRATEGIES = ('rolling', 'fixed')


def _demo_params(preset: str, policy: bool) -> dict:
    tpl = _DEMO_PRESETS.get(preset) or _DEMO_PRESETS['1mw2h']
    params = {**_DEMO_BASE_PARAMS, **tpl}
    if policy:
        duration = params['capacity_mwh'] / max(0.01, params['power_mw'])
        params.update({
            'capacity_price': round(165.0 * min(1.0, duration / 5.0), 1),
            'ancillary_income': 40.0,
            'charge_fee': 85.1,
            'transmission_fee': 135.1,
            'aux_price': 4.0,
            'discharge_subsidy': 0.0,
        })
    return params


def _build_demo_state(preset: str, policy: bool, model: str) -> dict:
    store.initialize()
    today_str = service.beijing_now().date().isoformat()
    cache_key = (preset, bool(policy), model, store.forecasts_version(), prices.content_stamp(), today_str)
    if cache_key in _demo_plan_cache:
        return _demo_plan_cache[cache_key]

    params = _demo_params(preset, policy)
    days = prices.load()
    with store.db() as c:
        all_rows = c.execute(
            'SELECT * FROM forecasts WHERE model=? ORDER BY target_date',
            (model,),
        ).fetchall()
    # 限制最多回放最近 45 天，确保访客沙盒毫秒级响应。
    rows = all_rows[-45:]
    row_by_date = {r['target_date']: r for r in rows}
    naive_map = service._naive_map()
    params_text = json.dumps(params, ensure_ascii=False)

    items_by_strategy: dict[str, list[dict]] = {}
    plans_by_strategy: dict[str, dict[str, dict]] = {}

    for strategy in _DEMO_STRATEGIES:
        carry_socs: dict[str, float] = {}
        strat_items: list[dict] = []
        strat_plans: dict[str, dict] = {}
        for r in rows:
            target_date = r['target_date']
            da_pred = json.loads(r['day_ahead'])
            prev_date = forecast.shift(target_date, -1)
            next_date = forecast.shift(target_date, 1)
            init_soc = carry_socs.get(prev_date, params['soc_min'])
            tv = None
            plan_price = da_pred
            plan_meta: dict = {'init_soc': init_soc}
            if strategy == 'fixed' and next_date in row_by_date:
                next_price = json.loads(row_by_date[next_date]['day_ahead'])
                tv = optimize.terminal_valuation(next_price, params)
            elif strategy == 'rolling':
                if model == 'naive':
                    dart_spread = rolling.slot_spread_prior(days, target_date, lag=2)
                else:
                    rt_pred = json.loads(r['real_time'])
                    dart_spread = [round(rv - dv, 2) for rv, dv in zip(rt_pred, da_pred)]
                plan_price = [max(0.0, pv - sv) for pv, sv in zip(da_pred, dart_spread)]
                plan_meta['dart_spread'] = dart_spread
            charge, discharge = optimize.solve(plan_price, params, initial_soc=init_soc, terminal_value=tv)
            end_soc = optimize.ending_soc(charge, discharge, params, initial_soc=init_soc)
            carry_socs[target_date] = end_soc
            plan_meta['end_soc'] = end_soc

            fake_row = {
                'target_date': target_date,
                'strategy': strategy,
                'kind': 'replay',
                'created_at': r['created_at'],
                'model': model,
                'params': params_text,
                'charge': json.dumps(charge),
                'discharge': json.dumps(discharge),
                'price': r['day_ahead'],
                'market': 'day_ahead',
                'meta': json.dumps(plan_meta),
            }
            strat_items.append(service.settle(fake_row, days, today_str, naive_forecasts=naive_map))
            strat_plans[target_date] = {
                'charge': charge,
                'discharge': discharge,
                'meta': plan_meta,
                'row': r,
            }
        items_by_strategy[strategy] = strat_items
        plans_by_strategy[strategy] = strat_plans

    state = {
        'params': params,
        'today': today_str,
        'days': days,
        'items_by_strategy': items_by_strategy,
        'plans_by_strategy': plans_by_strategy,
    }
    if len(_demo_plan_cache) > 24:
        _demo_plan_cache.clear()
    _demo_plan_cache[cache_key] = state
    return state


@demo_router.get('/overview')
def demo_overview(
    response: Response,
    preset: Literal['1mw2h', '10mw20h', '10mw40h'] = Query('1mw2h'),
    policy: bool = Query(False),
    model: Literal['naive', 'ridge', 'boost', 'blend'] = Query('blend'),
    start: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
    end: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$'),
):
    response.headers['Cache-Control'] = 'public, max-age=60'
    state = _build_demo_state(preset, policy, model)
    params = state['params']
    today_str = state['today']
    days = state['days']
    raw_by = state['items_by_strategy']
    all_settled = sorted({i['date'] for items in raw_by.values() for i in items if i['status'] == 'settled'})
    filtered_by = {
        st: [i for i in items if _in_range(i['date'], start, end)]
        for st, items in raw_by.items()
    }
    dates_sets = [{i['date'] for i in items if i['status'] == 'settled'} for items in filtered_by.values()]
    dates_sets = [d for d in dates_sets if d]
    shared = set.intersection(*dates_sets) if dates_sets else set()

    strategies_payload = {}
    for name in service.STRATEGIES:
        items = filtered_by.get(name, [])
        strategies_payload[name] = {
            'compare': service.summarize([i for i in items if i['date'] in shared], params),
            'summary': service.summarize(items, params),
            'live': service.summarize([], params),
        }

    plant_obj = {'id': 0, 'params': params, 'strategies': strategies_payload}
    return {
        'is_demo': True,
        'preset': preset,
        'policy': policy,
        'plants': [plant_obj],
        'items_by_strategy': filtered_by,
        'models': [{'id': k, 'name': v} for k, v in forecast.MODELS.items()],
        'active_model': model,
        'accuracy': service.accuracy(today=today_str),
        'rolling_accuracy': service.rolling_accuracy(today=today_str),
        'data': service.coverage(days, today=today_str),
        'date_range': {'first': all_settled[0] if all_settled else None, 'last': all_settled[-1] if all_settled else None},
        'ensemble': ensemble.status(),
        'status': service.STATUS,
        'email': '',
    }


@demo_router.get('/day')
def demo_day(
    response: Response,
    date: str = Query(pattern=r'^\d{4}-\d{2}-\d{2}$'),
    strategy: Literal['rolling', 'fixed'] = Query('rolling'),
    preset: Literal['1mw2h', '10mw20h', '10mw40h'] = Query('1mw2h'),
    policy: bool = Query(False),
    model: Literal['naive', 'ridge', 'boost', 'blend'] = Query('blend'),
):
    response.headers['Cache-Control'] = 'public, max-age=60'
    state = _build_demo_state(preset, policy, model)
    plan_info = state['plans_by_strategy'].get(strategy, {}).get(date)
    if not plan_info:
        raise HTTPException(404, '这一天没有示例计划')
    params = state['params']
    days = state['days']
    actual = days.get(date)
    charge = list(plan_info['charge'])
    discharge = list(plan_info['discharge'])
    da_charge, da_discharge = list(charge), list(discharge)
    raw_meta = plan_info['meta']
    init_soc = raw_meta.get('init_soc', params['soc_min'])
    cleared = False
    now_dt = service.beijing_now()
    today_iso = now_dt.date().isoformat()
    params_key = json.dumps(params, sort_keys=True)
    if strategy == 'rolling' and actual and prices.complete(actual['day_ahead']):
        saved_spread = raw_meta.get('dart_spread')
        prior = tuple(saved_spread) if saved_spread else tuple(rolling.slot_spread_prior(days, date, lag=2))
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
    predicted = plan_info['row']
    return {
        'date': date,
        'strategy': strategy,
        'bid': None,
        'cleared': cleared,
        'kind': 'replay',
        'created_at': predicted['created_at'],
        'model': model,
        'market': 'day_ahead',
        'params': params,
        'init_soc': init_soc,
        'da_charge': da_charge,
        'da_discharge': da_discharge,
        'train_days': predicted['train_days'],
        'predicted': {k: json.loads(predicted[k]) for k in forecast.TARGETS},
        'actual': {k: actual[k] if actual else [None] * prices.SLOTS for k in forecast.TARGETS},
        'charge': charge,
        'discharge': discharge,
        'soc': optimize.soc_curve(charge, discharge, params, initial_soc=init_soc),
    }


@demo_router.get('/forecast')
def demo_forecasts(response: Response, date: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$')):
    response.headers['Cache-Control'] = 'public, max-age=60'
    store.initialize()
    return service.forecast_day(date)


@demo_router.get('/rolling')
def demo_rolling_forecast(response: Response, date: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$')):
    response.headers['Cache-Control'] = 'public, max-age=60'
    store.initialize()
    return service.rolling_day(date)


async def _build_live_grid_vpp_plan(
    params: dict,
    *,
    area_code: str = '320000000000',
    model: str = 'ensemble',
) -> dict:
    """结合 Phase G 四模式最优融合定量电价（P10/P50/P90）与 38 节点实时物理调度信号，求解明日储能 VPP 实战申报方案。"""
    import numpy as np
    from ..grid.forecast import grid_dispatch_forecast
    from ..grid.price_forecast import _slots_to_windows, get_spot_price_forecast, pack_hourly_schedule

    pf_resp, disp_resp = await asyncio.gather(
        get_spot_price_forecast(area_code=area_code, model=model),
        grid_dispatch_forecast(hours=72, model=model),
    )
    sel = pf_resp.get('selected') or (pf_resp.get('provinces') or [None])[0]
    if not sel:
        raise HTTPException(404, f'暂无区域 {area_code} 的明日电价预测')

    if sel.get('train_price_days') == 0 or sel.get('calibration_mode') == 'no_price_history':
        raise HTTPException(422, '该交易区缺少历史电价，无法生成储能计划')
    hourly = sel['hourly']
    p10_96 = [float(r['p10']) for r in hourly for _ in range(4)]
    p50_96 = [float(r['p50']) for r in hourly for _ in range(4)]
    p90_96 = [float(r['p90']) for r in hourly for _ in range(4)]

    charge, discharge = optimize.solve(p50_96, params)
    charge, discharge = pack_hourly_schedule(charge, discharge)
    soc = optimize.soc_curve(charge, discharge, params)
    val_p50 = optimize.value(p50_96, charge, discharge, params) or {'profit': 0.0, 'gross': 0.0, 'revenue': 0.0, 'cost': 0.0}

    # 风险带：保守（放向 P10 偏移 35% / 充向 P90 偏移 35%）与乐观收益评估
    c_arr = np.asarray(charge, dtype=float)
    d_arr = np.asarray(discharge, dtype=float)
    p50_a = np.asarray(p50_96, dtype=float)
    p10_a = np.asarray(p10_96, dtype=float)
    p90_a = np.asarray(p90_96, dtype=float)
    base_non_energy = float(val_p50['profit']) - float(np.dot(p50_a, d_arr - c_arr))
    p_down_d = p50_a - 0.35 * (p50_a - p10_a)
    p_down_c = p50_a + 0.35 * (p90_a - p50_a)
    p_up_d = p50_a + 0.35 * (p90_a - p50_a)
    p_up_c = p50_a - 0.35 * (p50_a - p10_a)
    conservative_profit = round(float(np.dot(p_down_d, d_arr) - np.dot(p_down_c, c_arr)) + base_non_energy, 1)
    upside_profit = round(float(np.dot(p_up_d, d_arr) - np.dot(p_up_c, c_arr)) + base_non_energy, 1)

    # 提取关联断面拥堵与流域来水提示
    sig = (disp_resp.get('spot_signals') or {}).get(area_code) or {}
    node_ids = set(sig.get('node_ids') or [])
    related_corridors = [
        {
            'corridor_id': c['corridor_id'],
            'name': c['name'],
            'peak_loading_pct': c['peak_loading_pct'],
            'congested_hours': c['congested_hours'],
        }
        for c in (disp_resp.get('corridors') or [])
        if c.get('peak_loading_pct') is not None and (c.get('from_node') in node_ids or c.get('to_node') in node_ids)
    ][:3]

    return {
        'generated_at': pf_resp.get('generated_at'),
        'target_date': sel['target_date'],
        'area_code': sel['area_code'],
        'area_name': sel['name'],
        'region': sel['region'],
        'model': pf_resp.get('model'),
        'ensemble_meta': pf_resp.get('ensemble_meta'),
        'calibration_mode': sel.get('calibration_mode'),
        'params': params,
        'price_summary': sel['summary'],
        'divergence': sel.get('divergence'),
        'grid_signal': {
            'curtail_gwh': sig.get('curtail_gwh', 0.0),
            'curtail_hours': sig.get('curtail_hours', 0),
            're_util_pct': sig.get('re_util_pct', 100.0),
            'evening_net_load_ramp_gw': sig.get('evening_net_load_ramp_gw', 0.0),
            'curtail_risk': sig.get('curtail_risk', 'low'),
            'bottleneck_note': sig.get('bottleneck_note', ''),
            'related_corridors': related_corridors,
        },
        'schedule': {
            'charge_windows': _slots_to_windows(charge),
            'discharge_windows': _slots_to_windows(discharge),
            'charge_mwh': round(float(np.sum(c_arr)), 2),
            'discharge_mwh': round(float(np.sum(d_arr)), 2),
            'expected_profit_yuan': round(float(val_p50['profit']), 1),
            'conservative_profit_yuan': conservative_profit,
            'upside_profit_yuan': upside_profit,
            'p10_96': p10_96,
            'p50_96': p50_96,
            'p90_96': p90_96,
            'charge': charge,
            'discharge': discharge,
            'soc': soc,
        },
        'hourly': hourly,
    }


@router.get('/live-grid-plan')
async def live_grid_plan(
    plant_id: int | None = Query(default=None),
    area_code: str = Query(default='320000000000', min_length=6, max_length=20),
    model: Literal['ensemble', 'ifs', 'aifs', 'gfs', 'grapes'] = Query(default='ensemble'),
    user=Depends(current_user),
):
    """结合 Phase G 物理电网与定量电价预测，为登录用户的储能电厂生成明日实战申报计划。"""
    store.initialize()
    if plant_id is not None:
        plant = found(plant_id, user)
        params = plant['params']
    else:
        user_plants = store.plants(user['id'])
        params = user_plants[0]['params'] if user_plants else _demo_params('1mw2h', False)
    return await _build_live_grid_vpp_plan(params, area_code=area_code, model=model)


@demo_router.get('/live-grid-plan')
async def demo_live_grid_plan(
    response: Response,
    preset: Literal['1mw2h', '10mw20h', '10mw40h'] = Query('1mw2h'),
    policy: bool = Query(False),
    area_code: str = Query(default='320000000000', min_length=6, max_length=20),
    model: Literal['ensemble', 'ifs', 'aifs', 'gfs', 'grapes'] = Query(default='ensemble'),
):
    """免登录沙盒：使用 Phase G 实时物理电网与 P10/P50/P90 定量预测生成明日 VPP 充放电申报计划。"""
    response.headers['Cache-Control'] = 'public, max-age=120'
    params = _demo_params(preset, policy)
    return await _build_live_grid_vpp_plan(params, area_code=area_code, model=model)
