"""定时流程：补气象 → 各模型预测电价 → 按采用的预测为各电厂锁定计划；以及记账汇总。"""
import asyncio
import json
import logging
import threading
from datetime import datetime
from functools import lru_cache

from ..price import store as price_store
from . import forecast, optimize, prices, store, weather

# 北京时间 9 点起生成次日计划，17 点后日前价即将公布，不再算作实盘锁定。
LIVE_HOURS = range(9, 17)
POLL_SECONDS = 600
LOCK = threading.Lock()
STATUS = {'last_run_at': None, 'error': ''}
log = logging.getLogger(__name__)


def beijing_now():
    return datetime.now(price_store.CST)


def targets(days, current):
    """需要预测的目标日：[(日期, kind)]。过去和当天只能回放；次日仅在当天实盘时段生成。"""
    today = current.date().isoformat()
    if not days:
        return []
    result, day = [], forecast.shift(min(days), 1)
    while day <= today:
        result.append((day, 'replay'))
        day = forecast.shift(day, 1)
    # 实盘必须已经拿到当天（目标日前一天）的日前价。
    if current.hour in LIVE_HOURS and today in days and prices.complete(days[today]['day_ahead']):
        result.append((forecast.shift(today, 1), 'live'))
    return result


def make_forecasts(current=None):
    current = current or beijing_now()
    days, sky = prices.load(), weather.load()
    with store.db() as c:
        done = {(r[0], r[1]) for r in c.execute('SELECT target_date,model FROM forecasts')}
    created = 0
    for target, kind in targets(days, current):
        for model in forecast.MODELS:
            if (target, model) in done:
                continue
            value = forecast.predict(days, sky, target, model)
            if value is None:
                continue
            with store.db() as c:
                c.execute('INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,?,?)',
                          (target, model, kind, current.isoformat(timespec='seconds'), json.dumps(value['day_ahead']),
                           json.dumps(value['real_time']), value['train_days']))
            created += 1
    return created


def make_plans(current=None):
    current = current or beijing_now()
    created = 0
    models = {}
    for plant in store.plants():
        params = plant['params']
        model = models.setdefault(plant['user_id'], store.active_model(plant['user_id']))
        with store.db() as c:
            rows = c.execute('''SELECT f.* FROM forecasts f LEFT JOIN plans p ON p.plant_id=? AND p.target_date=f.target_date
              WHERE f.model=? AND p.plant_id IS NULL''', (plant['id'], model)).fetchall()
        for row in rows:
            kind = row['kind']
            # 实盘预测只有在目标日开始前、且电厂当时就存在时生成的计划才算实盘；事后补的一律记回放。
            if kind == 'live' and (current.date().isoformat() >= row['target_date'] or current.hour not in LIVE_HOURS):
                kind = 'replay'
            price = json.loads(row['real_time'])
            charge, discharge = optimize.solve(price, params)
            with store.db() as c:
                # 计算期间电厂可能被删除、改参数，或换了模型，写入前核对。
                saved = c.execute('SELECT params FROM plants WHERE id=?', (plant['id'],)).fetchone()
                chosen = c.execute('SELECT model FROM users WHERE id=?', (plant['user_id'],)).fetchone()
                if not saved or json.loads(saved[0]) != params or not chosen or chosen[0] != model:
                    break
                c.execute('INSERT OR IGNORE INTO plans VALUES(?,?,?,?,?,?,?,?,?)',
                          (plant['id'], row['target_date'], kind, current.isoformat(timespec='seconds'), model,
                           json.dumps(params, ensure_ascii=False), json.dumps(charge), json.dumps(discharge), row['real_time']))
            created += 1
    return created


def compute():
    with LOCK:
        store.initialize()
        return {'forecasts': make_forecasts(), 'plans': make_plans()}


async def run_once():
    store.initialize()
    errors = []
    current = beijing_now()
    try:
        wanted = [d for d, _ in targets(prices.load(), current)] + list(prices.load())
        await weather.refresh(wanted, current.isoformat(timespec='seconds'))
    except Exception as error:
        log.warning('气象预报拉取失败：%r', error)
        errors.append('气象预报拉取失败，机器学习模型暂缺新结果')
    try:
        await asyncio.to_thread(compute)
    except Exception:
        log.exception('虚拟电厂计算异常')
        errors.append('预测或优化计算异常，详见服务日志')
    STATUS.update(last_run_at=beijing_now().isoformat(timespec='seconds'), error='；'.join(errors))


async def recompute():
    """用户改了参数后立即重算；气象预报由定时任务负责。"""
    try:
        await asyncio.to_thread(compute)
    except Exception:
        log.exception('虚拟电厂重算异常')


async def vpp_loop():
    await asyncio.sleep(40)
    while True:
        try:
            await run_once()
        except Exception:
            log.exception('虚拟电厂任务异常')
        await asyncio.sleep(POLL_SECONDS)


@lru_cache(maxsize=4096)
def best_profit(price, params_text):
    params = json.loads(params_text)
    charge, discharge = optimize.solve(price, params)
    return optimize.value(price, charge, discharge, params)['profit']


def settle(row, days, today):
    """一天的账。当天及以后只有预计值；过去的日子按实时价结算。"""
    params = json.loads(row['params'])
    charge, discharge, planned = (json.loads(row[k]) for k in ('charge', 'discharge', 'price'))
    expected = optimize.value(planned, charge, discharge, params)
    item = {'date': row['target_date'], 'kind': row['kind'], 'created_at': row['created_at'], 'model': row['model'],
            'charge_mwh': sum(charge), 'discharge_mwh': sum(discharge), 'expected': expected['profit'],
            'revenue': None, 'degradation': None, 'profit': None, 'optimal': None, 'preliminary': False}
    day = days.get(row['target_date'])
    if row['target_date'] >= today:
        item['status'] = 'planned'
        return item
    actual = optimize.value(day['real_time'], charge, discharge, params) if day else None
    if actual is None:
        item['status'] = 'missing'
        return item
    item.update(status='settled', preliminary=prices.preliminary(row['target_date'], day['fetched_at']), **actual)
    if prices.complete(day['real_time']):
        item['optimal'] = best_profit(tuple(day['real_time']), json.dumps(params, sort_keys=True))
    return item


def ledger(plant_id, days=None, today=None):
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    with store.db() as c:
        rows = c.execute('SELECT * FROM plans WHERE plant_id=? ORDER BY target_date', (plant_id,)).fetchall()
    return [settle(r, days, today) for r in rows]


def summarize(items, params):
    """已结算日期的合计。运维费按天分摊；回本年限用 收益-运维（损耗是非现金成本，不重复扣投资）。"""
    done = [i for i in items if i['status'] == 'settled']
    capex = params['capex_per_kwh']*params['capacity_mwh']*1000
    om_day = capex*params['om_rate']/365
    n = len(done)
    revenue = sum(i['revenue'] for i in done)
    degradation = sum(i['degradation'] for i in done)
    comparable = [i for i in done if i['optimal'] is not None]
    optimal = sum(i['optimal'] for i in comparable)
    result = {'days': n, 'live_days': sum(i['kind'] == 'live' for i in done), 'revenue': revenue, 'degradation': degradation,
              'om': om_day*n, 'net': revenue - degradation - om_day*n, 'optimal': optimal,
              'capture': sum(i['profit'] for i in comparable)/optimal if optimal > 0 else None,
              'loss_days': sum(i['profit'] < 0 for i in done), 'capex': capex, 'annual_cash': None, 'payback_years': None}
    if n:
        result['annual_cash'] = (revenue/n - om_day)*365
        if result['annual_cash'] > 0:
            result['payback_years'] = capex/result['annual_cash']
    return result


def accuracy(days=None, today=None):
    """各模型平均绝对误差。只比较所有模型都有预测、且真实价格完整的日期，保证可比。"""
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    with store.db() as c:
        rows = c.execute('SELECT target_date,model,day_ahead,real_time FROM forecasts').fetchall()
    table = {}
    for r in rows:
        table.setdefault(r['target_date'], {})[r['model']] = r
    result = {}
    for kind in forecast.TARGETS:
        shared = [d for d, v in table.items() if d < today and len(v) == len(forecast.MODELS)
                  and d in days and prices.complete(days[d][kind])]
        scores = {}
        for model in forecast.MODELS:
            errors = [abs(p - a) for d in shared for p, a in zip(json.loads(table[d][model][kind]), days[d][kind])]
            scores[model] = sum(errors)/len(errors) if errors else None
        result[kind] = {'days': len(shared), 'mae': scores}
    return result


def forecast_day(date=''):
    """某一天各模型的预测和实际价格；不指定日期时取最新的预测日。"""
    with store.db() as c:
        dates = [r[0] for r in c.execute('SELECT DISTINCT target_date FROM forecasts ORDER BY target_date')]
        date = date or (dates[-1] if dates else '')
        rows = c.execute('SELECT * FROM forecasts WHERE target_date=?', (date,)).fetchall()
    actual = prices.load().get(date)
    return {'date': date, 'dates': dates,
            'models': {r['model']: {'kind': r['kind'], 'created_at': r['created_at'], 'train_days': r['train_days'],
                                    **{k: json.loads(r[k]) for k in forecast.TARGETS}} for r in rows},
            'actual': {k: actual[k] if actual else [None]*prices.SLOTS for k in forecast.TARGETS}}


def coverage(days=None, today=None):
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    if not days:
        return {'first': None, 'last': None, 'days': 0, 'missing': [], 'incomplete': []}
    missing, incomplete, day = [], [], min(days)
    while day < today:
        if day not in days:
            missing.append(day)
        elif not (prices.complete(days[day]['day_ahead']) and prices.complete(days[day]['real_time'])):
            incomplete.append(day)
        day = forecast.shift(day, 1)
    return {'first': min(days), 'last': max(days), 'days': len(days), 'missing': missing, 'incomplete': incomplete}
