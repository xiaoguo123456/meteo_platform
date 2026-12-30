"""定时流程：补气象 → 各模型预测电价 → 按采用的预测为各电厂锁定计划；以及记账汇总。"""
from array import array
import asyncio
import hashlib
import json
import logging
import random
import sqlite3
import threading
import zlib
from datetime import datetime, timedelta
from functools import lru_cache

import numpy as np

from ..price import fetcher as price_fetcher
from ..price import store as price_store
from . import bid, ensemble, forecast, optimize, prices, rolling, store, weather

# 江苏日前申报 D-1 日 10:30 截止：北京时间 9:00–10:30 之间生成的次日计划才算实盘锁定。
LIVE_WINDOW = ((9, 0), (10, 30))
STRATEGIES = ('fixed', 'bid', 'rolling')
POLL_SECONDS = 300
# 2026 年江苏公用煤电容量电价标准（元/kW·年），按发改价格〔2026〕114 号文结合全年最长净负荷高峰持续时长（典型 4–6 小时）折算独立储能参考容量电价。
JS_COAL_CAPACITY_PRICE = 165.0
JS_PEAK_HOURS = (4.0, 6.0)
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
            if model == 'blend':
                # 复用同一目标日已生成的 ridge 与 boost，零额外训练开销合成 50/50 融合预测。
                with store.db() as c:
                    pair = {r['model']: r for r in c.execute(
                        "SELECT * FROM forecasts WHERE target_date=? AND model IN ('ridge','boost')", (target,))}
                if len(pair) < 2:
                    continue
                r_da, b_da = json.loads(pair['ridge']['day_ahead']), json.loads(pair['boost']['day_ahead'])
                r_rt, b_rt = json.loads(pair['ridge']['real_time']), json.loads(pair['boost']['real_time'])
                value = {
                    'day_ahead': [round(0.5*x + 0.5*y, 2) for x, y in zip(r_da, b_da)],
                    'real_time': [round(0.5*x + 0.5*y, 2) for x, y in zip(r_rt, b_rt)],
                    'train_days': min(pair['ridge']['train_days'], pair['boost']['train_days']),
                }
            else:
                value = forecast.predict(days, sky, target, model)
                if value is None:
                    continue
            with store.db() as c:
                c.execute('INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,?,?)',
                          (target, model, kind, current.isoformat(timespec='seconds'), json.dumps(value['day_ahead']),
                           json.dumps(value['real_time']), value['train_days']))
            done.add((target, model))
            created += 1
    if created:
        store.invalidate_version_cache()
    return created


def make_plans(current=None, plant_id=None, strategies=('rolling', 'fixed', 'bid')):
    """为每个电厂、每种策略生成还没有的计划。先做完较快的 rolling 与 fixed，再做 bid，页面能立刻看到结果。"""
    current = current or beijing_now()
    created = 0
    models = {}
    days, sky = prices.load(), weather.load()
    memo = {}

    def scenario_inputs(target, model):
        """同一目标日、同一模型的情景输入只算一次：历史误差和集合预报带来的价格偏差。"""
        if (target, model) not in memo:
            errors = bid.residuals(days, target, model)
            members = ensemble.load(target)
            deviations = None
            if members and target in sky:
                deviations = forecast.member_deviations(days, sky, ensemble.perturbed(sky[target], members), target, model)
            memo[(target, model)] = (errors, deviations)
        return memo[(target, model)]

    target_plants = [p for p in store.plants() if plant_id is None or p['id'] == plant_id]
    for strategy in strategies:
        for plant in target_plants:
            params = plant['params']
            model = models.setdefault(plant['user_id'], store.active_model(plant['user_id']))
            with store.db() as c:
                all_forecasts = {r['target_date']: r for r in c.execute(
                    'SELECT * FROM forecasts WHERE model=? ORDER BY target_date', (model,))}
                existing_plans = {r['target_date']: r for r in c.execute(
                    'SELECT target_date,charge,discharge,meta FROM plans WHERE plant_id=? AND strategy=? ORDER BY target_date',
                    (plant['id'], strategy))}
            missing_dates = [d for d in sorted(all_forecasts) if d not in existing_plans]
            carry_socs = {}
            for d, ep in existing_plans.items():
                ep_meta = json.loads(ep['meta']) if ep['meta'] else {}
                carry_socs[d] = ep_meta.get('end_soc', params['soc_min'])

            params_text = json.dumps(params, ensure_ascii=False)
            created_iso = current.isoformat(timespec='seconds')
            batch_limit = 60 if strategy in ('fixed', 'rolling') else 10
            pending = []
            aborted = False

            def flush_pending():
                nonlocal created, aborted
                if not pending:
                    return
                with store.db() as c:
                    # 计算期间电厂可能被删除、改参数，或换了模型，写入前核对。
                    saved = c.execute('SELECT params FROM plants WHERE id=?', (plant['id'],)).fetchone()
                    chosen = c.execute('SELECT model FROM users WHERE id=?', (plant['user_id'],)).fetchone()
                    if not saved or json.loads(saved[0]) != params or not chosen or chosen[0] != model:
                        aborted = True
                        pending.clear()
                        return
                    c.executemany('''INSERT OR IGNORE INTO plans(plant_id,target_date,strategy,kind,created_at,model,params,charge,discharge,price,market,meta)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', pending)
                created += len(pending)
                pending.clear()

            for target_date in missing_dates:
                row = all_forecasts[target_date]
                kind = row['kind']
                # 实盘预测只有在目标日开始前、且电厂当时就存在时生成的计划才算实盘；事后补的一律记回放。
                if kind == 'live' and (current.date().isoformat() >= target_date or not in_live_window(current)):
                    kind = 'replay'
                # 申报时只能用日前价预测：真实的日前价要到出清之后才公布。
                price, meta = json.loads(row['day_ahead']), ''
                if strategy in ('fixed', 'rolling'):
                    prev_date = forecast.shift(target_date, -1)
                    next_date = forecast.shift(target_date, 1)
                    init_soc = carry_socs.get(prev_date, params['soc_min'])
                    # fixed 策略在连续多日衔接时赋予次日早高峰保守折现估值，允许深夜低谷跨日蓄电；
                    # rolling 策略使用 D-1 动态岭回归预测的 (RT - DA) 跨市场价差（严格 <= D-2，已存入 forecasts.real_time - day_ahead）排定日前申报仓位。
                    tv = None
                    plan_price = price
                    plan_meta = {'init_soc': init_soc}
                    if strategy == 'fixed' and next_date in all_forecasts:
                        next_price = json.loads(all_forecasts[next_date]['day_ahead'])
                        tv = optimize.terminal_valuation(next_price, params)
                    elif strategy == 'rolling':
                        if model == 'naive':
                            dart_spread = rolling.slot_spread_prior(days, target_date, lag=2)
                        else:
                            rt_pred = json.loads(row['real_time'])
                            dart_spread = [round(r - d, 2) for r, d in zip(rt_pred, price)]
                        plan_price = [max(0.0, p - s) for p, s in zip(price, dart_spread)]
                        plan_meta['dart_spread'] = dart_spread
                    charge, discharge = optimize.solve(plan_price, params, initial_soc=init_soc, terminal_value=tv)
                    end_soc = optimize.ending_soc(charge, discharge, params, initial_soc=init_soc)
                    carry_socs[target_date] = end_soc
                    plan_meta['end_soc'] = end_soc
                    meta = json.dumps(plan_meta)
                else:
                    errors, deviations = scenario_inputs(target_date, model)
                    charge, discharge, info = bid.plan(price, errors, deviations, zlib.crc32(f"{target_date}{model}".encode()), params)
                    meta = json.dumps(info)
                pending.append((
                    plant['id'], target_date, strategy, kind, created_iso, model,
                    params_text, json.dumps(charge), json.dumps(discharge), row['day_ahead'], 'day_ahead', meta,
                ))
                if len(pending) >= batch_limit:
                    flush_pending()
                    if aborted:
                        break
            if not aborted:
                flush_pending()
    if created:
        store.invalidate_version_cache()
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
    if created:
        store.invalidate_version_cache()
    return created


def compute():
    with LOCK:
        store.initialize()
        return {
            'forecasts': make_forecasts(),
            'plans': make_plans(),
            'rolling': make_rolling(),
            'settlements': warm_settlements(),
        }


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
        from ..runtime import trim_process_memory
        trim_process_memory()
        await asyncio.sleep(POLL_SECONDS)


@lru_cache(maxsize=4096)
def best_profit(price, params_text):
    params = json.loads(params_text)
    charge, discharge = optimize.solve(price, params)
    return optimize.value(price, charge, discharge, params)['profit']


@lru_cache(maxsize=4096)
def cleared_schedule(price, params_text, meta_text):
    """阶梯报价按实际日前价出清的充放电（兼容两段式 tiers 与旧单段 pc/pd）。"""
    charge, discharge = bid.clear_bid(price, json.loads(params_text), json.loads(meta_text))
    return tuple(charge), tuple(discharge)


@lru_cache(maxsize=4096)
def rolling_schedule(da_price, rt_price, c_da, d_da, params_text, init_soc, spread_prior=None):
    """日前锁定 + 日内按实时价滚动重优化的实际执行曲线（严格因果屏蔽未来实时价）。"""
    charge, discharge = optimize.reoptimize_intraday(
        da_price, rt_price, c_da, d_da, json.loads(params_text), initial_soc=init_soc, spread_prior=spread_prior
    )
    return tuple(charge), tuple(discharge)


@lru_cache(maxsize=4096)
def classic_spot_profit(price, params_text):
    """传统固定时段“午充晚放（11:00–13:30 充，17:00–19:30 放）”基线在给定实际价格与同一电厂参数下的市场净利润（与策略和理论上限同口径）。"""
    params = json.loads(params_text)
    charge, discharge = optimize.classic_schedule(params)
    res = optimize.value(price, charge, discharge, params)
    return None if res is None else res['profit']


@lru_cache(maxsize=4096)
def naive_spot_profit(predicted_naive, actual_price, params_text):
    """基线预测模型（照抄昨天日前价）按线性规划排固定计划，在实际日前价与同一电厂参数下的市场净利润（与策略和理论上限同口径）。"""
    params = json.loads(params_text)
    charge, discharge = optimize.solve(predicted_naive, params)
    res = optimize.value(actual_price, charge, discharge, params)
    return None if res is None else res['profit']


SETTLE_CACHE_VERSION = 'v1'


def _curve_bytes(values):
    if values is None:
        return b''
    try:
        return array('d', values).tobytes()
    except TypeError:
        return ','.join('' if v is None else repr(float(v)) for v in values).encode('ascii')


def _needs_fallback_prior(row):
    return row['strategy'] == 'rolling' and '"dart_spread"' not in (row['meta'] or '')


def _settlement_fingerprint(row, day, prior_fallback=None, naive_curve=None):
    h = hashlib.blake2b(digest_size=16)
    strategy = row['strategy']
    basis = row['market']
    for text in (
        SETTLE_CACHE_VERSION,
        row['target_date'],
        strategy,
        row['kind'],
        row['created_at'],
        row['model'],
        basis,
        row['params'],
        row['charge'],
        row['discharge'],
        row['price'],
        row['meta'] or '',
        day.get('fetched_at') or '',
    ):
        h.update(text.encode('utf-8'))
        h.update(b'\x1f')
    h.update(_curve_bytes(day.get('day_ahead')) if (strategy in ('bid', 'rolling') or basis == 'day_ahead') else b'')
    h.update(b'\x1f')
    h.update(_curve_bytes(day.get('real_time')) if (strategy == 'rolling' or basis == 'real_time') else b'')
    h.update(b'\x1f')
    h.update(_curve_bytes(prior_fallback) if prior_fallback is not None else b'')
    h.update(b'\x1f')
    h.update(_curve_bytes(naive_curve) if naive_curve is not None else b'')
    return h.hexdigest()


def _settle_full(row, days, today, naive_forecasts=None, prior_fallback=None):
    """结算单日计划并返回 (item, exec_schedule)。exec_schedule 仅在 bid/rolling 已结算时非空，供 /day 复用。"""
    params = json.loads(row['params'])
    charge, discharge, planned = (json.loads(row[k]) for k in ('charge', 'discharge', 'price'))
    strategy = row['strategy']
    meta = json.loads(row['meta']) if row['meta'] else {}
    expected = meta['expected'] if strategy == 'bid' and 'expected' in meta else optimize.value(planned, charge, discharge, params)['profit']
    bid_meta = meta if strategy == 'bid' and meta else None
    init_soc = meta.get('init_soc', params['soc_min']) if isinstance(meta, dict) else params['soc_min']
    item = {'date': row['target_date'], 'strategy': strategy, 'kind': row['kind'], 'created_at': row['created_at'], 'model': row['model'],
            'charge_mwh': sum(charge), 'discharge_mwh': sum(discharge), 'expected': expected,
            'revenue': None, 'da_revenue': None, 'rt_revenue': None, 'degradation': None, 'other': None,
            'subsidy': None, 'fee_cost': None, 'trans_cost': None, 'aux_income': None,
            'profit': None, 'optimal': None, 'classic_profit': None, 'naive_profit': None, 'preliminary': False,
            'market': row['market'], 'bid': bid_meta, 'init_soc': init_soc}
    basis = row['market']
    day = days.get(row['target_date'])
    if row['target_date'] >= today:
        item['status'] = 'planned'
        return item, None
    params_key = json.dumps(params, sort_keys=True)
    exec_sched = None
    if strategy == 'bid':
        if not (day and prices.complete(day['day_ahead'])):
            item['status'] = 'missing'
            return item, None
        charge, discharge = cleared_schedule(tuple(day['day_ahead']), params_key, json.dumps(meta, sort_keys=True))
        item.update(charge_mwh=sum(charge), discharge_mwh=sum(discharge))
        actual = optimize.value(day['day_ahead'], charge, discharge, params)
        exec_sched = {'charge': list(charge), 'discharge': list(discharge)}
    elif strategy == 'rolling':
        if not (day and prices.complete(day['day_ahead']) and prices.complete(day['real_time'])):
            item['status'] = 'missing'
            return item, None
        saved_spread = meta.get('dart_spread') if isinstance(meta, dict) else None
        if saved_spread:
            prior = tuple(saved_spread)
        elif prior_fallback is not None:
            prior = tuple(prior_fallback)
        else:
            prior = tuple(rolling.slot_spread_prior(days, row['target_date'], lag=2))
        c_rt, d_rt = rolling_schedule(tuple(day['day_ahead']), tuple(day['real_time']), tuple(charge), tuple(discharge), params_key, init_soc, prior)
        item.update(charge_mwh=sum(c_rt), discharge_mwh=sum(d_rt))
        actual = optimize.value_dual(day['day_ahead'], day['real_time'], charge, discharge, c_rt, d_rt, params)
        exec_sched = {'charge': list(c_rt), 'discharge': list(d_rt)}
    else:
        actual = optimize.value(day[basis], charge, discharge, params) if day else None
    if actual is None:
        item['status'] = 'missing'
        return item, None
    # 日前价公布后不再变化；涉及实时价结算时，当天 23 点前拉到的可能含预出清值。
    uses_rt = basis == 'real_time' or strategy == 'rolling'
    item.update(status='settled', preliminary=uses_rt and prices.preliminary(row['target_date'], day['fetched_at']), **actual)
    if prices.complete(day[basis]):
        price_tuple = tuple(day[basis])
        item['optimal'] = best_profit(price_tuple, params_key)
        item['classic_profit'] = classic_spot_profit(price_tuple, params_key)
        naive_curve = (naive_forecasts or {}).get(row['target_date'])
        if naive_curve is not None:
            item['naive_profit'] = naive_spot_profit(naive_curve, price_tuple, params_key)
    return item, exec_sched


def settle(row, days, today, naive_forecasts=None):
    """一天的账。当天及以后只有预计值；过去的日子：
    - fixed：按日前计划严格执行，以实际日前价结算（兼容旧版 real_time 计划）；
    - bid：按两段式阶梯报价和实际日前价出清后结算；
    - rolling：日前计划按实际日前价结算，日内滚动调整后的实际执行与日前计划的差额按实际实时价结算。"""
    return _settle_full(row, days, today, naive_forecasts=naive_forecasts)[0]


_naive_cache = {'stamp': None, 'value': None}
_accuracy_cache: dict[tuple, dict] = {}
_rolling_accuracy_cache: dict[tuple, dict] = {}


def _naive_map():
    stamp = store.forecasts_version()
    if _naive_cache['stamp'] == stamp and _naive_cache['value'] is not None:
        return _naive_cache['value']
    with store.db() as c:
        naive_rows = c.execute("SELECT target_date,day_ahead FROM forecasts WHERE model='naive'").fetchall()
    val = {r['target_date']: tuple(json.loads(r['day_ahead'])) for r in naive_rows}
    _naive_cache['stamp'] = stamp
    _naive_cache['value'] = val
    return val


def settled_schedule(plant_id, plan_row, actual_day, days=None):
    """从持久化结算缓存读取历史已结算日的实际执行曲线 (charge, discharge)，未命中或指纹变化返回 None。"""
    if actual_day is None:
        return None
    naive_curve = _naive_map().get(plan_row['target_date'])
    prior_fb = None
    if _needs_fallback_prior(plan_row):
        days = prices.load() if days is None else days
        prior_fb = rolling.slot_spread_prior(days, plan_row['target_date'], lag=2)
    fp = _settlement_fingerprint(plan_row, actual_day, prior_fallback=prior_fb, naive_curve=naive_curve)
    with store.db() as c:
        cached = c.execute(
            'SELECT fingerprint, exec_json FROM settlements WHERE plant_id=? AND target_date=? AND strategy=?',
            (plant_id, plan_row['target_date'], plan_row['strategy']),
        ).fetchone()
    if cached and cached['fingerprint'] == fp and cached['exec_json']:
        payload = json.loads(cached['exec_json'])
        return payload['charge'], payload['discharge']
    return None


def _ledger_internal(plant_id, days=None, today=None, strategy='fixed', naive_map=None):
    days = prices.load() if days is None else days
    today = today or beijing_now().date().isoformat()
    naive_map = _naive_map() if naive_map is None else naive_map
    with store.db() as c:
        rows = c.execute('SELECT * FROM plans WHERE plant_id=? AND strategy=? ORDER BY target_date', (plant_id, strategy)).fetchall()
        cached_rows = c.execute(
            'SELECT target_date, fingerprint, item_json FROM settlements WHERE plant_id=? AND strategy=?',
            (plant_id, strategy),
        ).fetchall()
    cached = {r['target_date']: (r['fingerprint'], r['item_json']) for r in cached_rows}
    items = []
    to_save = []
    now_iso = None
    for r in rows:
        tdate = r['target_date']
        day = days.get(tdate)
        if tdate < today and day is not None:
            naive_curve = naive_map.get(tdate)
            prior_fb = rolling.slot_spread_prior(days, tdate, lag=2) if _needs_fallback_prior(r) else None
            fp = _settlement_fingerprint(r, day, prior_fallback=prior_fb, naive_curve=naive_curve)
            hit = cached.get(tdate)
            if hit is not None and hit[0] == fp:
                items.append(json.loads(hit[1]))
                continue
            item, exec_sched = _settle_full(r, days, today, naive_forecasts=naive_map, prior_fallback=prior_fb)
            items.append(item)
            if item['status'] == 'settled':
                if now_iso is None:
                    now_iso = beijing_now().isoformat(timespec='seconds')
                to_save.append((
                    plant_id,
                    tdate,
                    strategy,
                    fp,
                    int(bool(item['preliminary'])),
                    json.dumps(item, ensure_ascii=False),
                    json.dumps(exec_sched) if exec_sched is not None else '',
                    now_iso,
                ))
        else:
            items.append(settle(r, days, today, naive_forecasts=naive_map))
    if to_save:
        try:
            with store.db() as c:
                c.executemany(
                    '''INSERT OR REPLACE INTO settlements
                       (plant_id,target_date,strategy,fingerprint,preliminary,item_json,exec_json,updated_at)
                       VALUES(?,?,?,?,?,?,?,?)''',
                    to_save,
                )
        except sqlite3.OperationalError as exc:
            log.warning('写入持久化结算缓存跳过：%r', exc)
    return items, len(to_save)


def ledger(plant_id, days=None, today=None, strategy='fixed'):
    items, _ = _ledger_internal(plant_id, days=days, today=today, strategy=strategy)
    return items


def warm_settlements(plant_id=None, strategies=STRATEGIES, current=None):
    """在后台 worker 或新建/修改电厂后批量预计算并落盘所有历史已结算日，消除 web 首屏冷算。"""
    current = current or beijing_now()
    today = current.date().isoformat()
    days = prices.load()
    naive_map = _naive_map()
    target_plants = [p for p in store.plants() if plant_id is None or p['id'] == plant_id]
    saved = 0
    for plant in target_plants:
        for strategy in strategies:
            _, wrote = _ledger_internal(plant['id'], days=days, today=today, strategy=strategy, naive_map=naive_map)
            saved += wrote
    return saved


def warm_readonly_caches():
    """Web 进程启动时的轻量只读内存预热（不写 SQLite），让首次访问即可命中电价与误差统计内存缓存。"""
    vpp_db = store.ROOT / 'vpp.sqlite'
    price_db = price_store.ROOT / 'price.sqlite'
    if not vpp_db.exists() or not price_db.exists():
        return
    try:
        store.initialize()
        price_store.initialize()
        today = beijing_now().date().isoformat()
        prices.load()
        _naive_map()
        accuracy(today=today)
        rolling_accuracy(today=today)
    except Exception as exc:
        log.warning('VPP 只读内存预热跳过：%r', exc)


TARGET_YEARS = 10


# 江苏分区节点电价情景参考系数（当前数据源为全省均价，苏北新能源富集区午间峰谷差更大，苏南负荷中心午谷略浅）。
JS_ZONES = (
    ('sunbei', '苏北（新能源富集区）', 1.30, '风电光伏集中，午间易现超低价/零电价，峰谷差按全省 1.30× 估算'),
    ('province', '全省均价（当前实测）', 1.00, '当前第三方数据源实际结算口径'),
    ('sunan', '苏南（负荷中心区）', 0.95, '受端负荷中心晚峰稳、午谷略浅，峰谷差按全省 0.95× 估算'),
)


def economics(daily_market, params, years=TARGET_YEARS, breakdown=None):
    """盈亏平衡：daily_market 是日均市场收益（现货收益 + 放电补贴 − 充电附加费 − 损耗输配差额 + 爬坡/调频闲置补偿，不含容量电价和其他固定收入）。

    返回年收益构成拆解、114 号文江苏容量电价折算参考值、苏北/全省/苏南分区情景测算，以及
    年净现金流转正与 target 年回本所需门槛。"""
    kw = params['power_mw']*1000
    kwh = params['capacity_mwh']*1000
    capex = params['capex_per_kwh']*kwh
    om_rate = params['om_rate']
    ancillary_day = params.get('ancillary_income', 0.0)*kw/365
    market_year = (daily_market + ancillary_day)*365
    om_year = capex*om_rate
    capacity_year = params.get('capacity_price', 0.0)*kw
    duration_hours = round(params['capacity_mwh']/params['power_mw'], 2)
    policy_low = round(JS_COAL_CAPACITY_PRICE*min(1.0, duration_hours/JS_PEAK_HOURS[1]), 1)
    policy_high = round(JS_COAL_CAPACITY_PRICE*min(1.0, duration_hours/JS_PEAK_HOURS[0]), 1)
    bd = breakdown or {}
    daily_spot = bd.get('daily_spot', daily_market)
    daily_other = daily_market - daily_spot
    annual_breakdown = {
        'spot': daily_spot*365,
        'aux': bd.get('daily_aux', 0.0)*365,
        'subsidy': bd.get('daily_subsidy', 0.0)*365,
        'capacity': capacity_year,
        'ancillary_fixed': ancillary_day*365,
        'fee': bd.get('daily_fee', 0.0)*365,
        'trans': bd.get('daily_trans', 0.0)*365,
        'om': om_year,
    }
    # 江苏 2026 政策参考底薪对照（即使当前表单全 0 也能直观看到 114 号文容量电价与调频/爬坡辅助服务的增量体量）。
    ref_cap_mid = round(JS_COAL_CAPACITY_PRICE*min(1.0, duration_hours/5.0), 1)
    ref_cap_year = ref_cap_mid*kw
    ref_aux_year = (annual_breakdown['aux'] + annual_breakdown['ancillary_fixed']
                    if (params.get('aux_price', 0.0) > 0 or params.get('ancillary_income', 0.0) > 0)
                    else 75.0*kw)
    policy_preview = {
        'capacity_price_mid': ref_cap_mid,
        'capacity_year_low': policy_low*kw,
        'capacity_year_high': policy_high*kw,
        'capacity_year_mid': ref_cap_year,
        'capacity_4h_low': round(JS_COAL_CAPACITY_PRICE*min(1.0, 4.0/JS_PEAK_HOURS[1]), 1)*kw,
        'capacity_4h_high': round(JS_COAL_CAPACITY_PRICE*min(1.0, 4.0/JS_PEAK_HOURS[0]), 1)*kw,
        'aux_year_ref': ref_aux_year,
    }
    zones = []
    for z_id, z_name, factor, note in JS_ZONES:
        z_spot_year = daily_spot*factor*365 if daily_spot > 0 else daily_spot*365
        z_cash = z_spot_year + daily_other*365 + ancillary_day*365 + capacity_year - om_year
        z_payback = (capex/z_cash) if (capex > 0 and z_cash > 0) else None
        zones.append({'id': z_id, 'name': z_name, 'factor': factor, 'note': note,
                      'spot_year': z_spot_year, 'annual_cash': z_cash, 'payback_years': z_payback})
    return {'target_years': years, 'daily_market': daily_market, 'ancillary_day': ancillary_day, 'market_year': market_year,
            'om_year': om_year, 'capacity_year': capacity_year,
            'duration_hours': duration_hours, 'coal_benchmark': JS_COAL_CAPACITY_PRICE,
            'policy_capacity_low': policy_low, 'policy_capacity_high': policy_high,
            'annual_breakdown': annual_breakdown, 'policy_preview': policy_preview, 'zones': zones,
            'breakeven_capacity': max(0.0, (om_year - market_year)/kw),
            'capacity_for_target': max(0.0, (capex/years + om_year - market_year)/kw),
            'capex_for_target': max(0.0, years*(market_year + capacity_year)/(1 + years*om_rate)/kwh)}


def summarize(items, params):
    """已结算日期的合计。运维费按天分摊；容量电价和其他收入（元/kW·年）按天计入。
    同步统计传统“午充晚放”基线利润与算法超额增收、各项政策收入与费用拆解。"""
    done = [i for i in items if i['status'] == 'settled']
    capex = params['capex_per_kwh']*params['capacity_mwh']*1000
    om_day = capex*params['om_rate']/365
    fixed_day = (params.get('capacity_price', 0.0) + params.get('ancillary_income', 0.0))*params['power_mw']*1000/365
    n = len(done)
    revenue = sum(i['revenue'] for i in done)
    other = sum(i['other'] or 0.0 for i in done)
    degradation = sum(i['degradation'] for i in done)
    aux_income = sum(i.get('aux_income') or 0.0 for i in done)
    subsidy = sum(i.get('subsidy') or 0.0 for i in done)
    fee_cost = sum(i.get('fee_cost') or 0.0 for i in done)
    trans_cost = sum(i.get('trans_cost') or 0.0 for i in done)
    comparable = [i for i in done if i['optimal'] is not None]
    optimal = sum(i['optimal'] for i in comparable)
    classic_items = [i for i in done if i.get('classic_profit') is not None]
    classic_profit = sum(i['classic_profit'] for i in classic_items) if classic_items else None
    classic_loss_days = sum(i['classic_profit'] < 0 for i in classic_items) if classic_items else 0
    naive_items = [i for i in done if i.get('naive_profit') is not None]
    naive_profit = sum(i['naive_profit'] for i in naive_items) if naive_items else None
    naive_loss_days = sum(i['naive_profit'] < 0 for i in naive_items) if naive_items else 0
    # 统一使用含辅助服务/附加费/输配差额的同一市场净利润口径（纯现货配置下自动退化为 revenue - degradation），与 optimal 严格可比。
    spot_profit = sum(i['profit'] for i in classic_items) if classic_items else (revenue + other - degradation)
    algo_gain = (spot_profit - classic_profit) if classic_profit is not None else None
    naive_ours = sum(i['profit'] for i in naive_items) if naive_items else spot_profit
    vs_naive_gain = (naive_ours - naive_profit) if naive_profit is not None else None
    result = {'days': n, 'live_days': sum(i['kind'] == 'live' for i in done), 'revenue': revenue, 'other': other,
              'aux_income': aux_income, 'subsidy': subsidy, 'fee_cost': fee_cost, 'trans_cost': trans_cost,
              'fixed_income': fixed_day*n, 'degradation': degradation,
              'om': om_day*n, 'net': revenue + other + fixed_day*n - degradation - om_day*n, 'optimal': optimal,
              'capture': sum(i['profit'] for i in comparable)/optimal if optimal > 0 else None,
              'spot_profit': spot_profit, 'classic_profit': classic_profit, 'classic_loss_days': classic_loss_days, 'algo_gain': algo_gain,
              'naive_profit': naive_profit, 'naive_loss_days': naive_loss_days, 'vs_naive_gain': vs_naive_gain,
              'loss_days': sum(i['profit'] < 0 for i in done), 'capex': capex, 'annual_cash': None, 'payback_years': None, 'econ': None}
    if n:
        result['annual_cash'] = ((revenue + other)/n + fixed_day - om_day)*365
        if result['annual_cash'] > 0:
            result['payback_years'] = capex/result['annual_cash']
        bd = {'daily_spot': revenue/n, 'daily_aux': aux_income/n, 'daily_subsidy': subsidy/n,
              'daily_fee': fee_cost/n, 'daily_trans': trans_cost/n}
        result['econ'] = economics((revenue + other)/n, params, breakdown=bd)
    return result


def accuracy(days=None, today=None):
    """各模型平均绝对误差。只比较所有模型都有预测、且真实价格完整的日期，保证可比。"""
    use_cache = days is None
    today = today or beijing_now().date().isoformat()
    cache_key = None
    if use_cache:
        days = prices.load()
        cache_key = (store.forecasts_version(), prices.content_stamp(), today)
        if cache_key in _accuracy_cache:
            return _accuracy_cache[cache_key]
    with store.db() as c:
        rows = c.execute('SELECT target_date,model,day_ahead,real_time FROM forecasts WHERE target_date<?', (today,)).fetchall()
    table = {}
    for r in rows:
        table.setdefault(r['target_date'], {})[r['model']] = r
    result = {}
    for kind in forecast.TARGETS:
        shared = [d for d, v in table.items() if d < today and len(v) == len(forecast.MODELS)
                  and d in days and prices.complete(days[d][kind])]
        if not shared:
            result[kind] = {'days': 0, 'mae': {model: None for model in forecast.MODELS}}
            continue
        actual_mat = np.array([days[d][kind] for d in shared], dtype=float)
        scores = {}
        for model in forecast.MODELS:
            pred_mat = np.array([json.loads(table[d][model][kind]) for d in shared], dtype=float)
            scores[model] = float(np.abs(pred_mat - actual_mat).mean())
        result[kind] = {'days': len(shared), 'mae': scores}
    if cache_key is not None:
        if len(_accuracy_cache) > 8:
            _accuracy_cache.clear()
        _accuracy_cache[cache_key] = result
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
    use_cache = days is None
    today = today or beijing_now().date().isoformat()
    cache_key = None
    if use_cache:
        days = prices.load()
        cache_key = (store.rolling_version(), store.forecasts_version(), prices.content_stamp(), today)
        if cache_key in _rolling_accuracy_cache:
            return _rolling_accuracy_cache[cache_key]
    actual_arrs = {
        d: np.asarray(v['real_time'], dtype=float)
        for d, v in days.items()
        if d < today and prices.complete(v['real_time'])
    }
    with store.db() as c:
        rows = c.execute('SELECT target_date,model,cutoff,price FROM rolling WHERE target_date<?', (today,)).fetchall()
        fc_rows = c.execute('SELECT target_date,model,real_time FROM forecasts WHERE target_date<?', (today,)).fetchall()
    early_cumsum = {}
    for d, m, rt_text in fc_rows:
        act = actual_arrs.get(d)
        if act is None:
            continue
        cs = np.empty(prices.SLOTS + 1, dtype=float)
        cs[0] = 0.0
        np.cumsum(np.abs(np.asarray(json.loads(rt_text), dtype=float) - act), out=cs[1:])
        early_cumsum[(d, m)] = cs
    sums, dates = {}, set()
    buckets = rolling.BUCKETS
    slots = prices.SLOTS
    for r in rows:
        d = r['target_date']
        act = actual_arrs.get(d)
        if act is None:
            continue
        m = r['model']
        ec = early_cumsum.get((d, m))
        if ec is None:
            continue
        dates.add(d)
        k = r['cutoff']
        rem = slots - k
        if rem <= 0:
            continue
        roll_diff = np.abs(np.asarray(json.loads(r['price'])[k:], dtype=float) - act[k:])
        for low, high, name in buckets:
            s0 = low - 1
            s1 = rem if rem < high else high
            if s0 < s1:
                item = sums.get((m, name))
                if item is None:
                    item = [0, 0.0, 0.0]
                    sums[(m, name)] = item
                item[0] += s1 - s0
                item[1] += float(roll_diff[s0:s1].sum())
                item[2] += float(ec[k + s1] - ec[k + s0])
    result = {m: {name: ({'mae': sums[(m, name)][1]/sums[(m, name)][0], 'day_before_mae': sums[(m, name)][2]/sums[(m, name)][0]}
                         if (m, name) in sums else None) for _, _, name in buckets} for m in forecast.MODELS}
    output = {'days': len(dates), 'buckets': [name for _, _, name in buckets], 'models': result}
    if cache_key is not None:
        if len(_rolling_accuracy_cache) > 8:
            _rolling_accuracy_cache.clear()
        _rolling_accuracy_cache[cache_key] = output
    return output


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
