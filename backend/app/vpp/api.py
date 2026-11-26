import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, model_validator

from . import forecast, optimize, prices, service, store
from .auth import current_user


def private(response: Response):
    response.headers['Cache-Control'] = 'no-store'


# 整个模块需要登录；响应含个人数据，不允许被缓存。
router = APIRouter(prefix='/api/vpp', dependencies=[Depends(current_user), Depends(private)])
MAX_PLANTS = 5
_background = set()


class ModelChoice(BaseModel):
    model: Literal['naive', 'ridge', 'boost']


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


@router.get('/overview')
def overview(user=Depends(current_user)):
    store.initialize()
    days = prices.load()
    ledgers = [(plant, service.ledger(plant['id'], days)) for plant in store.plants(user['id'])]
    # 横向对比只统计所有电厂都已结算的日期，避免天数不同造成的偏差。
    # 刚创建、还在回放的电厂不参与取交集，否则整张表会暂时清空。
    dates = [{i['date'] for i in items if i['status'] == 'settled'} for _, items in ledgers]
    dates = [d for d in dates if d]
    shared = set.intersection(*dates) if dates else set()
    plants = [{**plant, 'compare': service.summarize([i for i in items if i['date'] in shared], plant['params']),
               'summary': service.summarize(items, plant['params']),
               'live': service.summarize([i for i in items if i['kind'] == 'live'], plant['params'])}
              for plant, items in ledgers]
    return {'plants': plants, 'models': [{'id': k, 'name': v} for k, v in forecast.MODELS.items()],
            'active_model': store.active_model(user['id']), 'accuracy': service.accuracy(days), 'data': service.coverage(days), 'status': service.STATUS, 'email': user['email']}


@router.get('/forecast')
def forecasts(date: str = Query('', pattern=r'^$|^\d{4}-\d{2}-\d{2}$')):
    store.initialize()
    return service.forecast_day(date)


@router.put('/model')
async def choose_model(payload: ModelChoice, user=Depends(current_user)):
    store.initialize()
    store.set_active_model(user['id'], payload.model)
    recompute()
    return {'model': payload.model}


@router.get('/plants/{plant_id}')
def detail(plant_id: int, user=Depends(current_user)):
    found(plant_id, user)
    return {'items': service.ledger(plant_id)}


@router.get('/plants/{plant_id}/day')
def day(plant_id: int, date: str = Query(pattern=r'^\d{4}-\d{2}-\d{2}$'), user=Depends(current_user)):
    found(plant_id, user)
    with store.db() as c:
        plan = c.execute('SELECT * FROM plans WHERE plant_id=? AND target_date=?', (plant_id, date)).fetchone()
        if not plan:
            raise HTTPException(404, '这一天没有计划')
        params = json.loads(plan['params'])
        predicted = c.execute('SELECT * FROM forecasts WHERE target_date=? AND model=?', (date, plan['model'])).fetchone()
    actual = prices.load().get(date)
    charge, discharge = json.loads(plan['charge']), json.loads(plan['discharge'])
    return {'date': date, 'kind': plan['kind'], 'created_at': plan['created_at'], 'model': plan['model'], 'params': params,
            'train_days': predicted['train_days'],
            'predicted': {k: json.loads(predicted[k]) for k in forecast.TARGETS},
            'actual': {k: actual[k] if actual else [None]*prices.SLOTS for k in forecast.TARGETS},
            'charge': charge, 'discharge': discharge, 'soc': optimize.soc_curve(charge, discharge, params)}


@router.post('/plants')
async def create(payload: PlantParams, user=Depends(current_user)):
    store.initialize()
    if len(store.plants(user['id'])) >= MAX_PLANTS:
        raise HTTPException(409, f'每人最多创建 {MAX_PLANTS} 个虚拟电厂')
    plant_id = store.create_plant(user['id'], payload.model_dump(), service.beijing_now().isoformat(timespec='seconds'))
    recompute()
    return {'id': plant_id}


@router.put('/plants/{plant_id}')
async def update(plant_id: int, payload: PlantParams, user=Depends(current_user)):
    found(plant_id, user)
    store.update_plant(user['id'], plant_id, payload.model_dump(), service.beijing_now().isoformat(timespec='seconds'))
    recompute()
    return {'id': plant_id}


@router.delete('/plants/{plant_id}')
def delete(plant_id: int, user=Depends(current_user)):
    found(plant_id, user)
    store.delete_plant(user['id'], plant_id)
    return {'ok': True}
