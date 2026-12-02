"""定时流程：补气象 → 各模型预测电价 → 按采用的预测为各电厂锁定计划；以及记账汇总。"""
import asyncio
import json
import logging
import threading
import zlib
from datetime import datetime, timedelta
from functools import lru_cache

from ..price import store as price_store
import random

from ..price import fetcher as price_fetcher
from . import bid, ensemble, forecast, optimize, prices, rolling, store, weather

# 江苏日前申报 D-1 日 10:30 截止：北京时间 9:00–10:30 之间生成的次日计划才算实盘锁定。
LIVE_WINDOW = ((9, 0), (10, 30))
STRATEGIES = ('fixed', 'bid')
POLL_SECONDS = 300
# 当天实时价每 15–25 分钟只拉一次江苏（一个请求），6:00–23:20 之间；23:25 起交给电价模块的晚间完整轮次。
QUICK_GAP = (15, 25)
QUICK_HOURS = ((6, 0), (23, 20))
_next_quick = [None]
LOCK = threading.Lock()
STATUS = {'last_run_at': None, 'error': ''}
log = logging.getLogger(__name__)


def in_live_window(current):
    return LIVE_WINDOW[0] <= (current.hour, current.minute) < LIVE_WINDOW[1]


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
    if in_live_window(current) and today in days and prices.complete(days[today]['day_ahead']):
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
    """为每个电厂、每种策略生成还没有的计划。先做完所有 fixed，再做较慢的 bid，页面能更早看到结果。"""
    current = current or beijing_now()
    created = 0
    models = {}
    days, sky = prices.load(), weather.load()
    memo = {}

    def scenario_inputs(target, model, base):
        """同一目标日、同一模型的情景输入只算一次：历史误差和集合预报带来的价格偏差。"""
        if (target, model) not in memo:
            errors = bid.residuals(days, target, model)
            members = ensemble.load(target)
            deviations = None
            if members and target in sky:
                deviations = forecast.member_deviations(days, sky, ensemble.perturbed(sky[target], members), target, model)
            memo[(target, model)] = (errors, deviations)
        return memo[(target, model)]

    for strategy in STRATEGIES:
        for plant in store.plants():
            params = plant['params']
            model = models.setdefault(plant['user_id'], store.active_model(plant['user_id']))
            with store.db() as c:
                rows = c.execute('''SELECT f.* FROM forecasts f LEFT JOIN plans p
                  ON p.plant_id=? AND p.target_date=f.target_date AND p.strategy=?
                  WHERE f.model=? AND p.plant_id IS NULL''', (plant['id'], strategy, model)).fetchall()
            for row in rows:
                kind = row['kind']
                # 实盘预测只有在目标日开始前、且电厂当时就存在时生成的计划才算实盘；事后补的一律记回放。
                if kind == 'live' and (current.date().isoformat() >= row['target_date'] or not in_live_window(current)):
                    kind = 'replay'
                # 申报时只能用日前价预测：真实的日前价要到出清之后才公布。
                price, meta = json.loads(row['day_ahead']), ''
                if strategy == 'fixed':
                    charge, discharge = optimize.solve(price, params)
                else:
                    errors, deviations = scenario_inputs(row['target_date'], model, price)
                    charge, discharge, info = bid.plan(price, errors, deviations, zlib.crc32(f"{row['target_date']}{model}".encode()), params)
                    meta = json.dumps(info)
                with store.db() as c:
                    # 计算期间电厂可能被删除、改参数，或换了模型，写入前核对。
                    saved = c.execute('SELECT params FROM plants WHERE id=?', (plant['id'],)).fetchone()
                    chosen = c.execute('SELECT model FROM users WHERE id=?', (plant['user_id'],)).fetchone()
                    if not saved or json.loads(saved[0]) != params or not chosen or chosen[0] != model:
                        break
                    c.execute('''INSERT OR IGNORE INTO plans(plant_id,target_date,strategy,kind,created_at,model,params,charge,discharge,price,market,meta)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                              (plant['id'], row['target_date'], strategy, kind, current.isoformat(timespec='seconds'), model,
                               json.dumps(params, ensure_ascii=False), json.dumps(charge), json.dumps(discharge), row['day_ahead'], 'day_ahead', meta))
                created += 1
    return created


def known_slots(values, current):
    """当天已经出来的实时价时段数：时段已结束超过延迟、且从 0 点起连续有价格。"""
    limit = min(prices.SLOTS, (current.hour*60 + current.minute - rolling.DELAY)//15)
    k = 0
    while k < limit and values[k] is not None:
        k += 1
    return k


def make_rolling(current=None):
    """今天按当前已知时段数生成一版滚动预测；过去的日子按固定时间网格回放一次。已有的版本不改。"""
    current = current or beijing_now()
    today = current.date().isoformat()
    days, sky = prices.load(), weather.load()
    with store.db() as c:
        have = {(r[0], r[1], r[2]) for r in c.execute('SELECT target_date,model,cutoff FROM rolling')}
    dated = {d for d, _, _ in have}
    created = 0

    def save(day, kind, value, cutoffs):
        nonlocal created
        with store.db() as c:
            for model, versions in value['models'].items():
                for k in cutoffs:
                    cur = c.execute('INSERT OR IGNORE INTO rolling VALUES(?,?,?,?,?,?,?)',
                                    (day, model, k, kind, current.isoformat(timespec='seconds'), value['train_days'], json.dumps(versions[k])))
                    created += cur.rowcount

    today_prices = days.get(today)
    if today_prices and prices.complete(today_prices['day_ahead']):
        k = known_slots(today_prices['real_time'], current)
        if any((today, m, k) not in have for m in forecast.MODELS):
            value = rolling.predict(days, sky, today, [k])
            if value:
                save(today, 'live', value, [k])
    for day in sorted(days):
        if day >= today or day in dated or not (prices.complete(days[day]['real_time']) and prices.complete(days[day]['day_ahead'])):
            continue
        value = rolling.predict(days, sky, day, rolling.CUTOFF_GRID)
        if value:
            save(day, 'replay', value, rolling.CUTOFF_GRID)
    return created


def compute():
    with LOCK:
        store.initialize()
        return {'forecasts': make_forecasts(), 'plans': make_plans(), 'rolling': make_rolling()}


async def refresh_today(current):
    """白天定时拉一次江苏当天分时价，让滚动预测跟上最新实时价。"""
    if not QUICK_HOURS[0] <= (current.hour, current.minute) < QUICK_HOURS[1]:
        return
    if _next_quick[0] and current < _next_quick[0]:
        return
    _next_quick[0] = current + timedelta(minutes=random.uniform(*QUICK_GAP))
    await price_fetcher.fetch_area(prices.AREA)


async def run_once():
    store.initialize()
    errors = []
    current = beijing_now()
    try:
        await refresh_today(current)
    except Exception:
        log.exception('当天电价拉取异常')
    if in_live_window(current):
        try:
            await ensemble.refresh(forecast.shift(current.date().isoformat(), 1), current.isoformat(timespec='seconds'))
        except Exception as error:
            log.warning('IFS 集合预报拉取失败：%r', error)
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


@lru_cache(maxsize=4096)
def cleared_schedule(price, params_text, pc, pd):
    """阈值报价按实际日前价出清的充放电。"""
    charge, discharge = optimize.clear(price, json.loads(params_text), pc, pd)
    return tuple(charge), tuple(discharge)


def settle(row, days, today):
    """一天的账。当天及以后只有预计值；过去的日子严格按计划执行：新计划按实际日前价结算（实时价不影响），
    早期按实时价制定的计划仍按实时价结算。阈值报价没有固定计划：按报价曲线和实际日前价出清，再结算。"""
    params = json.loads(row['params'])
    charge, discharge, planned = (json.loads(row[k]) for k in ('charge', 'discharge', 'price'))
    strategy = row['strategy']
    meta = json.loads(row['meta']) if row['meta'] else {}
    expected = meta.get('expected', 0.0) if strategy == 'bid' else optimize.value(planned, charge, discharge, params)['profit']
    item = {'date': row['target_date'], 'strategy': strategy, 'kind': row['kind'], 'created_at': row['created_at'], 'model': row['model'],
            'charge_mwh': sum(charge), 'discharge_mwh': sum(discharge), 'expected': expected,
            'revenue': None, 'degradation': None, 'other': None, 'profit': None, 'optimal': None, 'preliminary': False,
            'market': row['market'], 'bid': meta or None}
    basis = row['market']
    day = days.get(row['target_date'])
    if row['target_date'] >= today:
        item['status'] = 'planned'
        return item
    if strategy == 'bid':
        if not (day and prices.complete(day['day_ahead'])):
            item['status'] = 'missing'
            return item
        charge, discharge = cleared_schedule(tuple(day['day_ahead']), json.dumps(params, sort_keys=True), meta['pc'], meta['pd'])
        item.update(charge_mwh=sum(charge), discharge_mwh=sum(discharge))
    actual = optimize.value(day[basis], charge, discharge, params) if day else None
    if actual is None:
        item['status'] = 'missing'
        return item
    # 日前价公布后不再变化；实时价在当天 23 点前拉到的可能含预出清值。
    item.update(status='settled', preliminary=basis == 'real_time' and prices.preliminary(row['target_date'], day['fetched_at']), **actual)
    if prices.complete(day[basis]):
        item['optimal'] = best_profit(tuple(day[basis]), json.dumps(params, sort_keys=True))
    return item


def ledger(plant_id, days=None, today=None, strategy='fixed'):
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    with store.db() as c:
        rows = c.execute('SELECT * FROM plans WHERE plant_id=? AND strategy=? ORDER BY target_date', (plant_id, strategy)).fetchall()
    return [settle(r, days, today) for r in rows]


TARGET_YEARS = 10


def economics(daily_market, params, years=TARGET_YEARS):
    """盈亏平衡：daily_market 是日均市场收益（现货收益 + 放电补贴 − 充电附加费，不含容量电价和其他固定收入）。

    容量电价、其他收入的单位是元/kW·年。返回年收益、运维费，以及
    年净现金流转正所需的容量电价、target 年回本所需的容量电价，和 target 年回本的投资单价上限。"""
    kw = params['power_mw']*1000
    kwh = params['capacity_mwh']*1000
    capex = params['capex_per_kwh']*kwh
    om_rate = params['om_rate']
    ancillary_day = params.get('ancillary_income', 0.0)*kw/365
    market_year = (daily_market + ancillary_day)*365
    om_year = capex*om_rate
    capacity_year = params.get('capacity_price', 0.0)*kw
    return {'target_years': years, 'daily_market': daily_market, 'ancillary_day': ancillary_day, 'market_year': market_year,
            'om_year': om_year, 'capacity_year': capacity_year,
            'breakeven_capacity': max(0.0, (om_year - market_year)/kw),
            'capacity_for_target': max(0.0, (capex/years + om_year - market_year)/kw),
            'capex_for_target': max(0.0, years*(market_year + capacity_year)/(1 + years*om_rate)/kwh)}


def summarize(items, params):
    """已结算日期的合计。运维费按天分摊；容量电价和其他收入（元/kW·年）按天计入。
    回本年限用 现金收益 − 运维（损耗是非现金成本，不重复扣投资）。"""
    done = [i for i in items if i['status'] == 'settled']
    capex = params['capex_per_kwh']*params['capacity_mwh']*1000
    om_day = capex*params['om_rate']/365
    fixed_day = (params.get('capacity_price', 0.0) + params.get('ancillary_income', 0.0))*params['power_mw']*1000/365
    n = len(done)
    revenue = sum(i['revenue'] for i in done)
    other = sum(i['other'] or 0.0 for i in done)
    degradation = sum(i['degradation'] for i in done)
    comparable = [i for i in done if i['optimal'] is not None]
    optimal = sum(i['optimal'] for i in comparable)
    result = {'days': n, 'live_days': sum(i['kind'] == 'live' for i in done), 'revenue': revenue, 'other': other,
              'fixed_income': fixed_day*n, 'degradation': degradation,
              'om': om_day*n, 'net': revenue + other + fixed_day*n - degradation - om_day*n, 'optimal': optimal,
              'capture': sum(i['profit'] for i in comparable)/optimal if optimal > 0 else None,
              'loss_days': sum(i['profit'] < 0 for i in done), 'capex': capex, 'annual_cash': None, 'payback_years': None, 'econ': None}
    if n:
        result['annual_cash'] = ((revenue + other)/n + fixed_day - om_day)*365
        if result['annual_cash'] > 0:
            result['payback_years'] = capex/result['annual_cash']
        result['econ'] = economics((revenue + other)/n, params)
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


def rolling_day(date=''):
    """某一天的各版滚动预测，以及已知的日前价和实际实时价。今天的实际价只给到当前时刻。"""
    current = beijing_now()
    today = current.date().isoformat()
    with store.db() as c:
        dates = [r[0] for r in c.execute('SELECT DISTINCT target_date FROM rolling ORDER BY target_date')]
        date = date or (today if today in dates else (dates[-1] if dates else ''))
        found = c.execute('SELECT * FROM rolling WHERE target_date=? ORDER BY cutoff', (date,)).fetchall()
    day = prices.load().get(date)
    actual = list(day['real_time']) if day else [None]*prices.SLOTS
    if date == today:
        limit = min(prices.SLOTS, (current.hour*60 + current.minute - rolling.DELAY)//15)
        actual = [v if i < limit else None for i, v in enumerate(actual)]
    models = {}
    for r in found:
        models.setdefault(r['model'], {})[str(r['cutoff'])] = {'kind': r['kind'], 'created_at': r['created_at'], 'train_days': r['train_days'],
                                                               'price': json.loads(r['price'])}
    return {'date': date, 'dates': dates, 'is_today': date == today, 'cutoffs': sorted({r['cutoff'] for r in found}), 'models': models,
            'day_ahead': list(day['day_ahead']) if day else [None]*prices.SLOTS, 'actual': actual}


def rolling_accuracy(days=None, today=None):
    """各模型滚动预测在不同步长上的平均绝对误差，并与同一批时段上“提前一天预测”对比。只含已结束的日子。"""
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    with store.db() as c:
        rows = c.execute('SELECT target_date,model,cutoff,price FROM rolling WHERE target_date<?', (today,)).fetchall()
        day_before = {(r[0], r[1]): json.loads(r[2]) for r in c.execute('SELECT target_date,model,real_time FROM forecasts')}
    sums, dates = {}, set()
    for r in rows:
        actual, early = (days.get(r['target_date']) or {}).get('real_time'), day_before.get((r['target_date'], r['model']))
        if not prices.complete(actual) or early is None:
            continue
        dates.add(r['target_date'])
        k, price = r['cutoff'], json.loads(r['price'])
        for j in range(k, prices.SLOTS):
            step = j - k + 1
            label = next(name for low, high, name in rolling.BUCKETS if low <= step <= high)
            item = sums.setdefault((r['model'], label), [0, 0.0, 0.0])
            item[0] += 1
            item[1] += abs(price[j] - actual[j])
            item[2] += abs(early[j] - actual[j])
    result = {m: {name: ({'mae': sums[(m, name)][1]/sums[(m, name)][0], 'day_before_mae': sums[(m, name)][2]/sums[(m, name)][0]}
                         if (m, name) in sums else None) for _, _, name in rolling.BUCKETS} for m in forecast.MODELS}
    return {'days': len(dates), 'buckets': [name for _, _, name in rolling.BUCKETS], 'models': result}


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
