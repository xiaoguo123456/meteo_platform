import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.price import store as price_store
from app.price import fetcher
from app.vpp import api, auth, bid, ensemble, forecast, optimize, prices, rolling, service, store, weather

PARAMS = {'name': '测试电厂', 'power_mw': 1.0, 'capacity_mwh': 2.0, 'charge_efficiency': 0.9, 'discharge_efficiency': 0.9,
          'soc_min': 0.0, 'soc_max': 1.0, 'max_cycles': 1.0, 'degradation_cost': 0.0, 'capex_per_kwh': 1000.0, 'om_rate': 0.02}
# 前半天 200 元，后半天 600 元
STEP = [200.0]*48 + [600.0]*48


def at(text):
    return datetime.fromisoformat(text+'+08:00')


class OptimizeTests(unittest.TestCase):
    def test_buys_low_sells_high_within_limits(self):
        charge, discharge = optimize.solve(STEP, PARAMS)
        self.assertAlmostEqual(sum(charge), 2/0.9, 4)
        self.assertAlmostEqual(sum(discharge), 2*0.9, 4)
        self.assertEqual(sum(charge[48:]), 0)
        self.assertEqual(sum(discharge[:48]), 0)
        self.assertLessEqual(max(charge+discharge), 0.25+1e-6)
        soc = optimize.soc_curve(charge, discharge, PARAMS)
        self.assertAlmostEqual(soc[-1], 0, 3)
        self.assertLessEqual(max(soc), 1.001)
        self.assertAlmostEqual(optimize.value(STEP, charge, discharge, PARAMS)['profit'], 600*1.8-200*2/0.9, 2)

    def test_idle_when_spread_cannot_cover_costs(self):
        for price, params in [([400.0]*96, PARAMS), (STEP, {**PARAMS, 'degradation_cost': 500.0})]:
            charge, discharge = optimize.solve(price, params)
            self.assertEqual(sum(charge)+sum(discharge), 0)

    def test_cycle_limit(self):
        price = ([200.0]*24 + [600.0]*24)*2
        once = sum(optimize.solve(price, PARAMS)[1])
        twice = sum(optimize.solve(price, {**PARAMS, 'max_cycles': 2.0})[1])
        self.assertAlmostEqual(once, 1.8, 4)
        self.assertAlmostEqual(twice, 3.6, 4)

    def test_negative_price_does_not_charge_and_discharge_together(self):
        charge, discharge = optimize.solve([-100.0]*96, PARAMS)
        self.assertLessEqual(max(c+d for c, d in zip(charge, discharge)), 0.25+1e-6)
        self.assertTrue(all(min(c, d) == 0 for c, d in zip(charge, discharge)))
        # 仅最后时段有负电价，初始和终止均为空仓，不能用自循环获利。
        c, d = optimize.solve([0.0] * 95 + [-100.0], PARAMS)
        self.assertAlmostEqual(sum(c) + sum(d), 0)
        self.assertEqual((len(c), len(d)), (96, 96))

    def test_missing_price_only_matters_when_energy_moves(self):
        charge, discharge = [0.25]+[0]*95, [0]*96
        self.assertIsNone(optimize.value([None]+[1]*95, charge, discharge, PARAMS))
        self.assertIsNotNone(optimize.value([1]+[None]*95, charge, discharge, PARAMS))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.patches = [patch.object(store, 'ROOT', root/'vpp'), patch.object(price_store, 'ROOT', root/'price')]
        for p in self.patches:
            p.start()
        store._initialized.clear()
        store.initialize()
        price_store.initialize()
        service.best_profit.cache_clear()
        service.cleared_schedule.cache_clear()
        service.rolling_schedule.cache_clear()
        service.classic_spot_profit.cache_clear()
        service.naive_spot_profit.cache_clear()
        auth._failures.clear()
        auth._signups.clear()
        with store.db() as c:
            self.uid = c.execute("INSERT INTO users(email,password_hash,created_at) VALUES('a@x.com','x','now')").lastrowid

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def add_day(self, day, values=STEP, real_time=None, fetched=None):
        real_time = values if real_time is None else real_time
        slots = [{'slot_end': (i+1)*15, 'raw_time': '', 'day_ahead': values[i], 'real_time': real_time[i]} for i in range(96)]
        price_store.save_curve(prices.AREA, day, slots, fetched or f'{day}T15:40:00+00:00')

    def sky(self, days):
        return {d: {k: [float(n % 7)]*96 for k, _, _ in weather.FEATURES} for n, d in enumerate(days)}

    def test_forecast_never_reads_data_after_cutoff(self):
        days = [forecast.shift('2026-11-01', i) for i in range(16)]
        for i, d in enumerate(days):
            self.add_day(d, [300+i*3+(j % 12) for j in range(96)])
        target = days[14]
        before = {m: forecast.predict(prices.load(), self.sky(days), target, m) for m in forecast.MODELS}
        # 改掉决策时点之后才公布的价格，结果必须不变。
        self.add_day(days[13], [300+13*3+(j % 12) for j in range(96)], real_time=[9999]*96)
        self.add_day(target, [9999]*96)
        self.add_day(days[15], [9999]*96)
        after = {m: forecast.predict(prices.load(), self.sky(days), target, m) for m in forecast.MODELS}
        self.assertEqual(before, after)
        self.assertTrue(all(before.values()))
        self.assertIsNone(forecast.predict(prices.load(), self.sky(days), days[5], 'ridge'))

    def test_live_window(self):
        self.add_day('2026-11-08')
        self.add_day('2026-11-09')
        self.add_day('2026-11-10')
        days = prices.load()
        self.assertIn(('2026-11-11', 'live'), service.targets(days, at('2026-11-10T10:00:00')))
        for moment in ('2026-11-10T08:00:00', '2026-11-10T18:00:00'):
            self.assertNotIn(('2026-11-11', 'live'), service.targets(days, at(moment)))
        self.assertNotIn(('2026-11-11', 'live'), service.targets({'2026-11-09': days['2026-11-09']}, at('2026-11-10T10:00:00')))

    def test_live_plan_is_locked_and_settled(self):
        self.add_day('2026-11-08')
        self.add_day('2026-11-09')
        self.add_day('2026-11-10')
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        service.make_forecasts(at('2026-11-10T10:00:00'))
        service.make_plans(at('2026-11-10T10:00:00'))
        items = service.ledger(plant, today='2026-11-10')
        self.assertEqual([(i['date'], i['kind'], i['status']) for i in items],
                         [('2026-11-10', 'replay', 'planned'), ('2026-11-11', 'live', 'planned')])
        # 次日实际价格走势反过来：计划不变，实际亏损。
        self.add_day('2026-11-11', STEP[::-1])
        store.update_plant(self.uid, plant, {**PARAMS, 'power_mw': 2.0}, 'later')
        service.make_forecasts(at('2026-11-12T10:00:00'))
        service.make_plans(at('2026-11-12T10:00:00'))
        items = {i['date']: i for i in service.ledger(plant, today='2026-11-12')}
        locked = items['2026-11-11']
        self.assertEqual(locked['kind'], 'live')
        self.assertAlmostEqual(locked['discharge_mwh'], 1.8, 4)
        self.assertLess(locked['profit'], 0)
        self.assertGreater(locked['optimal'], locked['profit'])
        self.assertFalse(locked['preliminary'])
        self.assertEqual(items['2026-11-10']['kind'], 'replay')
        summary = service.summarize(list(items.values()), PARAMS)
        self.assertEqual((summary['days'], summary['live_days'], summary['loss_days']), (2, 1, 1))
        self.assertAlmostEqual(summary['om'], 2*1000*2000*0.02/365)

    def test_switching_model_rebuilds_replays_but_keeps_live_plans(self):
        for n in range(1, 11):
            self.add_day(f'2026-11-{n:02d}')
        self.assertEqual(store.active_model(self.uid), 'blend')
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        service.make_forecasts(at('2026-11-10T10:00:00'))
        service.make_plans(at('2026-11-10T10:00:00'))
        with patch.object(forecast, 'MIN_TRAIN_DAYS', 1):
            days = prices.load()
            sky = {d: {k: [1.0]*96 for k, _, _ in weather.FEATURES} for d in [*days, '2026-11-11']}
            with patch.object(weather, 'load', lambda: sky):
                service.make_forecasts(at('2026-11-10T10:00:00'))
        store.set_active_model(self.uid, 'ridge')
        self.assertEqual([i['kind'] for i in service.ledger(plant, today='2026-11-10')], ['live'])
        service.make_plans(at('2026-11-10T11:00:00'))
        items = service.ledger(plant, today='2026-11-10')
        self.assertEqual((items[-1]['kind'], items[-1]['model']), ('live', 'naive'))
        self.assertEqual({i['model'] for i in items[:-1]}, {'ridge'})
        shown = service.forecast_day('2026-11-11')
        self.assertEqual(set(shown['models']), set(forecast.MODELS))
        self.assertNotIn('model', store.plant(plant, self.uid)['params'])

    def test_strict_execution_settles_at_day_ahead_not_real_time(self):
        for n in (8, 9):
            self.add_day(f'2026-11-{n:02d}')
        # 10 日：日前价走势正常，实时价走势完全相反
        self.add_day('2026-11-10', STEP, real_time=STEP[::-1])
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        service.make_forecasts(at('2026-11-11T08:00:00'))
        service.make_plans(at('2026-11-11T08:00:00'))
        item = {i['date']: i for i in service.ledger(plant, today='2026-11-11')}['2026-11-10']
        self.assertEqual((item['market'], item['status'], item['preliminary']), ('day_ahead', 'settled', False))
        self.assertGreater(item['profit'], 0)
        self.assertAlmostEqual(item['profit'], item['expected'], 4)   # 预测价=实际日前价，严格执行，实时价不影响
        self.assertAlmostEqual(item['optimal'], item['profit'], 4)
        with store.db() as c:
            self.assertEqual(c.execute("SELECT DISTINCT market FROM plans").fetchall()[0][0], 'day_ahead')

    def test_plan_is_made_from_day_ahead_forecast(self):
        for n in (8, 9):
            self.add_day(f'2026-11-{n:02d}', STEP, real_time=STEP[::-1])
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        service.make_forecasts(at('2026-11-10T10:00:00'))
        service.make_plans(at('2026-11-10T10:00:00'))
        with store.db() as c:
            row = c.execute("SELECT charge,discharge,price FROM plans WHERE target_date='2026-11-10'").fetchone()
        self.assertEqual(json.loads(row['price']), STEP)
        self.assertEqual(sum(json.loads(row['charge'])[48:]), 0)   # 按日前价低价区间充电；实时价预测则相反

    def test_legacy_real_time_plans_keep_their_basis_and_migration(self):
        with store.db() as c:
            c.execute('DROP TABLE plans')
            c.execute("""CREATE TABLE plans(plant_id INTEGER NOT NULL,target_date TEXT NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL,
              model TEXT NOT NULL,params TEXT NOT NULL,charge TEXT NOT NULL,discharge TEXT NOT NULL,price TEXT NOT NULL,
              PRIMARY KEY(plant_id,target_date))""")
            charge, discharge = optimize.solve(STEP, PARAMS)
            for date, kind in (('2026-11-10', 'live'), ('2026-11-09', 'replay')):
                c.execute('INSERT INTO plans VALUES(1,?,?,?,?,?,?,?,?)', (date, kind, 'now', 'naive', json.dumps(PARAMS), json.dumps(charge), json.dumps(discharge), json.dumps(STEP)))
        store._initialized.clear()
        store.initialize()
        with store.db() as c:
            rows = c.execute('SELECT target_date,kind,market FROM plans').fetchall()
        self.assertEqual([tuple(r) for r in rows], [('2026-11-10', 'live', 'real_time')])   # 回放清掉，实盘保留
        with store.db() as c:
            self.assertEqual(c.execute('SELECT strategy FROM plans').fetchone()[0], 'fixed')   # 旧计划归入 fixed 策略
            c.execute("INSERT INTO plans(plant_id,target_date,strategy,kind,created_at,model,params,charge,discharge,price,market,meta) VALUES(1,'2026-11-10','bid','live','n','naive','{}','[]','[]','[]','day_ahead','')")
        self.add_day('2026-11-10', STEP, real_time=STEP[::-1])
        self.assertLess(service.ledger(1, today='2026-11-11')[0]['profit'], 0)   # 旧计划仍按实时价结算

    def test_live_window_ends_at_bid_deadline(self):
        for moment, expected in (('08:59', False), ('09:00', True), ('10:29', True), ('10:30', False), ('16:00', False)):
            self.assertEqual(service.in_live_window(at(f'2026-11-10T{moment}:00')), expected, moment)

    def test_missing_settlement_price_is_not_settled(self):
        self.add_day('2026-11-08')
        self.add_day('2026-11-09')
        self.add_day('2026-11-10', [None]*96, real_time=[None]*96)
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        service.make_forecasts(at('2026-11-11T08:00:00'))
        service.make_plans(at('2026-11-11T08:00:00'))
        item = service.ledger(plant, today='2026-11-11')[0]
        self.assertEqual((item['status'], item['profit']), ('missing', None))
        self.assertEqual(service.coverage(today='2026-11-12')['missing'], ['2026-11-11'])

    def test_weather_parse_and_cache(self):
        times = [f'2026-11-{d:02d}T{h:02d}:00' for d in (10, 11) for h in range(24)]
        place = {'hourly': {'time': times, **{v+weather.LEAD: [1.0]*30+[None]*18 for _, v, _ in weather.FEATURES}}}
        calls = []
        def handle(request):
            calls.append(request.url.params['start_date'])
            return httpx.Response(200, json=[place]*len(weather.CITIES))
        transport = httpx.MockTransport(handle)
        self.assertEqual(asyncio.run(weather.refresh(['2026-11-10', '2026-11-11'], 'now', transport)), 1)
        self.assertEqual(len(weather.load()['2026-11-10']['wind']), 96)
        self.assertEqual(asyncio.run(weather.refresh(['2026-11-10'], 'now', transport)), 0)
        self.assertEqual(len(calls), 1)

    def test_jiangsu_station_clusters_power_and_self_hosted_routing(self):
        pts = weather.station_points()
        self.assertEqual(len(pts), 19)
        wind_pts = [p for p in pts if p['group'] == 'wind']
        solar_pts = [p for p in pts if p['group'] == 'solar']
        self.assertEqual((len(wind_pts), len(solar_pts)), (8, 8))
        self.assertGreater(sum(p['capacity_mw'] for p in wind_pts), 22000)
        self.assertGreater(sum(p['capacity_mw'] for p in solar_pts), 12000)
        self.assertTrue(any(p['lon'] > 121.0 for p in wind_pts))   # 包含江苏海上风电集群
        self.assertTrue(all(116.0 <= p['lon'] <= 122.8 for p in pts))
        # 验证 19 点装机加权解析与非线性风电/光伏物理出力（km/h -> m/s 单位正确）
        times = [f'2026-11-{d:02d}T{h:02d}:00' for d in (10, 11) for h in range(24)]
        place = {'hourly': {
            'time': times,
            'temperature_2m': [20.0]*48,
            'shortwave_radiation': [425.0]*48,
            'cloud_cover': [0.0]*48,
            'wind_speed_100m': [36.0]*48,   # 36 km/h = 10 m/s -> 约 50%-60% 额定风电出力
        }}
        parsed = weather.parse([place]*len(pts), suffix='', points=pts)['2026-11-10']
        self.assertEqual(len(parsed['wind_gw']), 96)
        self.assertTrue(10.0 < parsed['wind_gw'][0] < 16.0)
        self.assertTrue(5.5 < parsed['solar_gw'][0] < 7.5)
        # 验证未来实盘日优先走自部署 Open-Meteo，历史日走云端 Previous Runs API
        self_calls, cloud_calls = [], []
        async def fake_self(points, dates, transport=None):
            self_calls.append(dates)
            return {d: parsed for d in dates}
        async def fake_cloud(points, dates, transport=None):
            cloud_calls.append(dates)
            return {d: parsed for d in dates}
        with patch.object(weather, '_fetch_self_hosted', fake_self), patch.object(weather, '_fetch_previous_runs', fake_cloud):
            added = asyncio.run(weather.refresh(['2026-11-09', '2026-11-10', '2026-11-11'], '2026-11-10T10:00:00+08:00'))
        self.assertEqual(added, 3)
        self.assertEqual(self_calls, [['2026-11-11']])
        self.assertEqual(cloud_calls, [['2026-11-09', '2026-11-10']])

    def wavy(self, count=14, start='2026-11-01'):
        """日前价 + 一天内起伏；实时价 = 日前价 + 偏差（偏差随天变化）。"""
        days = [forecast.shift(start, i) for i in range(count)]
        for n, d in enumerate(days):
            da = [300 + 40*((j//8) % 3) + n for j in range(96)]
            self.add_day(d, da, real_time=[v + 15*((n % 3) - 1) + (j % 5) for j, v in enumerate(da)])
        return days

    def test_rolling_never_reads_unknown_data(self):
        days = self.wavy()
        sky = self.sky(days)
        day, k = days[10], 44
        before = rolling.predict(prices.load(), sky, day, [k])
        self.assertEqual(before['train_days'], 9)
        self.assertEqual(set(before['models']), set(forecast.MODELS))
        mine = before['models']['boost'][k]
        self.assertTrue(all(v is None for v in mine[:k]) and all(v is not None for v in mine[k:]))
        # 改掉当天 k 之后的实时价、当天之后各天的全部价格，结果必须不变
        for later in days[10:]:
            self.add_day(later, prices.load()[later]['day_ahead'], real_time=[1234.0 if (later != day or j >= k) else v
                                                                                for j, v in enumerate(prices.load()[later]['real_time'])])
        for later in days[11:]:
            self.add_day(later, [9999.0]*96, real_time=[9999.0]*96)
        self.assertEqual(before, rolling.predict(prices.load(), sky, day, [k]))
        # 当天已知部分改变，预测随之改变
        known = [v + 80 for v in prices.load()[day]['real_time'][:k]] + prices.load()[day]['real_time'][k:]
        self.add_day(day, prices.load()[day]['day_ahead'], real_time=known)
        self.assertNotEqual(before['models']['ridge'][k], rolling.predict(prices.load(), sky, day, [k])['models']['ridge'][k])

    def test_rolling_uses_day_ahead_and_learns_deviation(self):
        days = self.wavy(20)
        value = rolling.predict(prices.load(), self.sky(days), days[18], [0, 48])
        da = prices.load()[days[18]]['day_ahead']
        self.assertEqual(value['models']['naive'][48][48:], da[48:])
        actual = prices.load()[days[18]]['real_time']
        error = lambda model: sum(abs(p - a) for p, a in zip(value['models'][model][48][48:], actual[48:]))
        self.assertLess(error('ridge'), error('naive'))

    def test_known_slots_follow_clock_and_gaps(self):
        values = [1.0]*40 + [None]*56
        self.assertEqual(service.known_slots(values, at('2026-11-10T00:10:00')), 0)
        self.assertEqual(service.known_slots(values, at('2026-11-10T01:00:00')), 3)
        self.assertEqual(service.known_slots(values, at('2026-11-10T23:00:00')), 40)
        self.assertEqual(service.known_slots([1.0]*96, at('2026-11-10T23:59:00')), 94)
        self.assertEqual(service.known_slots([None]+[1.0]*95, at('2026-11-10T12:00:00')), 0)

    def test_rolling_schedule_and_masking(self):
        days = self.wavy(14, '2026-11-01')
        today = '2026-11-14'
        sky = self.sky(days)
        live_day = prices.load()[today]
        with patch.object(weather, 'load', lambda: sky):
            service.make_forecasts(at(f'{today}T10:20:00'))
            first = service.make_rolling(at(f'{today}T10:20:00'))
            again = service.make_rolling(at(f'{today}T10:20:00'))
            later = service.make_rolling(at(f'{today}T14:05:00'))
        self.assertGreater(first, len(forecast.MODELS)*12)
        self.assertEqual(again, 0)
        self.assertEqual(later, len(forecast.MODELS))
        with store.db() as c:
            live = c.execute("SELECT DISTINCT cutoff FROM rolling WHERE kind='live' AND target_date=?", (today,)).fetchall()
            replay_days = {r[0] for r in c.execute("SELECT DISTINCT target_date FROM rolling WHERE kind='replay' AND model='boost'")}
        self.assertEqual(sorted(r[0] for r in live), [40, 55])
        self.assertNotIn(today, replay_days)
        self.assertEqual(min(replay_days), '2026-11-09')
        with patch.object(service, 'beijing_now', lambda: at(f'{today}T14:05:00')):
            shown = service.rolling_day('')
        self.assertTrue(shown['is_today'])
        self.assertEqual(shown['cutoffs'], [40, 55])
        self.assertEqual([i for i, v in enumerate(shown['actual']) if v is not None], list(range(55)))
        self.assertEqual(shown['day_ahead'], live_day['day_ahead'])
        report = service.rolling_accuracy(today=today)
        self.assertGreater(report['days'], 0)
        self.assertEqual(report['buckets'], ['1小时内', '1-4小时', '4小时以上'])
        self.assertIsNotNone(report['models']['ridge']['1小时内'])

    def test_quick_fetch_updates_today_and_respects_token_and_hours(self):
        calls = []
        def handle(request):
            calls.append(json.loads(request.content)['areaCode'])
            if request.headers['Authorization'] != 'good':
                return httpx.Response(200, json={'code': 401, 'msg': 'Token已过期，请重新登录'})
            data = [{'time96': f'{(m+15)//60:02d}:{(m+15) % 60:02d}', 'avgDayAheadPrice': '400', 'avgRealTimePrice': 410.5} for m in range(0, 1440, 15)]
            return httpx.Response(200, json={'code': 200, 'message': 'OK', 'data': data})
        make = lambda: httpx.AsyncClient(base_url=fetcher.BASE, transport=httpx.MockTransport(handle))
        with patch.object(fetcher, 'client', make), patch.object(price_store, 'today', lambda: '2026-11-20'):
            price_store.write_token('bad')
            self.assertFalse(asyncio.run(fetcher.fetch_area(prices.AREA)))
            self.assertFalse(asyncio.run(fetcher.fetch_area(prices.AREA)))
            self.assertEqual(len(calls), 1)  # 已判定失效，不再重复请求
            price_store.write_token('good')
            price_store.set_state('token', {'state': 'valid'})
            self.assertTrue(asyncio.run(fetcher.fetch_area(prices.AREA)))
            self.assertEqual(prices.load()['2026-11-20']['real_time'][0], 410.5)
            service._next_quick[0] = None
            asyncio.run(service.refresh_today(at('2026-11-20T03:00:00')))   # 夜间不拉
            asyncio.run(service.refresh_today(at('2026-11-20T23:30:00')))   # 晚间交给完整轮次
            self.assertEqual(len(calls), 2)
            asyncio.run(service.refresh_today(at('2026-11-20T10:00:00')))
            asyncio.run(service.refresh_today(at('2026-11-20T10:05:00')))   # 间隔未到
            self.assertEqual(len(calls), 3)

    def test_clearing_follows_bid_prices_but_ignores_degradation(self):
        low, high = optimize.clear(STEP, PARAMS, 300.0, 500.0)
        self.assertGreater(sum(low), 0)
        self.assertEqual(sum(low[48:]) + sum(high[:48]), 0)          # 只在价格 ≤300 的时段充、≥500 的时段放
        low, high = optimize.clear(STEP, PARAMS, 100.0, 500.0)
        self.assertEqual(sum(low), 0)                                 # 没有时段满足充电阈值
        costly = {**PARAMS, 'degradation_cost': 900.0}
        self.assertEqual(sum(optimize.solve(STEP, costly)[1]), 0)     # 自己排计划会因损耗而不动
        low, high = optimize.clear(STEP, costly, None, None)
        self.assertGreater(sum(high), 0)                              # 市场不知道损耗成本，照样出清
        self.assertLess(optimize.value(STEP, low, high, costly)['profit'], 0)

    def test_bid_thresholds_open_on_big_spreads_and_idle_on_flat_prices(self):
        wide = [np.array(STEP) + n for n in range(5)]
        mean, pc, pd = bid.choose(wide, PARAMS)
        self.assertGreater(mean, 100)
        self.assertFalse(pc is not None and pc < 0)
        flat = [np.full(96, 400.0) + n for n in range(5)]
        mean, pc, pd = bid.choose(flat, PARAMS)
        self.assertEqual(mean, 0.0)                                   # 平价日：选了不成交的报价，收益 0，不亏
        for scene in flat:
            self.assertEqual(sum(optimize.clear(scene, PARAMS, pc, pd)[1]), 0)

    def test_scenarios_sources_and_no_future_residuals(self):
        base = np.full(96, 400.0)
        errors = [np.full(96, float(e)) for e in range(-5, 6)]
        scene, source = bid.scenarios(base, errors, None, 1)
        self.assertEqual((source, len(scene)), ('history', 11))
        self.assertEqual(bid.scenarios(base, errors[:3], None, 1)[1], 'point')
        devs = np.array([np.full(96, float(d)) for d in range(40)])
        first, source = bid.scenarios(base, errors, devs, 7)
        again, _ = bid.scenarios(base, errors, devs, 7)
        self.assertEqual((source, len(first)), ('ensemble', bid.MAX_SCENARIOS))
        self.assertTrue(all((a == b).all() for a, b in zip(first, again)))   # 同一种子，结果可复现
        self.assertTrue(all((s >= 0).all() and (s <= 1500).all() for s in first))
        days = self.wavy(12)
        for n, d in enumerate(days):
            with store.db() as c:
                c.execute("INSERT INTO forecasts VALUES(?,?,?,?,?,?,?)", (d, 'naive', 'replay', 'now', json.dumps([1.0]*96), json.dumps([1.0]*96), 0))
        pool = bid.residuals(prices.load(), days[8], 'naive')
        self.assertEqual(len(pool), 8)                                # 只含目标日之前的 8 天

    def test_ensemble_fetch_parse_and_perturbation(self):
        day = '2026-11-12'
        times = [f'{d}T{h:02d}:00' for d in (day, '2026-11-13') for h in range(24)]
        def member(m):
            return {variable + ('' if m == 0 else f'_member{m:02d}'): [float(m + h % 5) for h in range(48)] for _, variable, _ in weather.FEATURES}
        place = {'hourly': {'time': times, **{k: v for m in range(ensemble.MEMBERS) for k, v in member(m).items()}}}
        calls = []
        pts = weather.station_points()
        def handle(request):
            calls.append(dict(request.url.params))
            n_req = len(str(request.url.params['latitude']).split(','))
            return httpx.Response(200, json=[place]*n_req)
        transport = httpx.MockTransport(handle)
        self.assertEqual(asyncio.run(ensemble.refresh(day, 'now', transport)), 1)
        self.assertEqual(asyncio.run(ensemble.refresh(day, 'later', transport)), 0)   # 已有的不覆盖
        self.assertEqual((len(calls), calls[0]['models']), (1, 'ecmwf_ifs025'))
        self.assertEqual(len(calls[0]['latitude'].split(',')), len(pts))   # 19 簇装机加权点
        members = ensemble.load(day)
        self.assertEqual((len(members), len(members[0]['wind'])), (51, 96))
        self.assertNotEqual(members[0]['wind'], members[50]['wind'])
        self.assertEqual(ensemble.status()['days'], 1)
        # 兼容历史 6 城结构解析
        legacy_members = ensemble.parse([place]*len(weather.CITIES), day)
        self.assertEqual(len(legacy_members), 51)
        sky = {k: [10.0]*96 for k in members[0]}
        variants = ensemble.perturbed(sky, members)
        self.assertEqual(len(variants), 51)
        self.assertAlmostEqual(float(np.mean([v['temperature'][0] for v in variants])), 10.0, 1)   # 以确定性预报为中心

    def test_member_deviations_use_training_data_before_target(self):
        days = self.wavy(14)
        sky = {d: {k: [float(n % 7) + j/96 for j in range(96)] for k, _, _ in weather.FEATURES} for n, d in enumerate(days)}
        members = [{k: [v + 3.0*(m % 3 - 1) for v in sky[days[12]][k]] for k in sky[days[12]]} for m in range(6)]
        variants = ensemble.perturbed(sky[days[12]], members)
        self.assertIsNone(forecast.member_deviations(prices.load(), sky, variants, days[12], 'naive'))
        result = forecast.member_deviations(prices.load(), sky, variants, days[12], 'ridge')
        self.assertEqual(result.shape, (6, 96))
        self.assertIsNone(forecast.member_deviations(prices.load(), sky, variants, days[3], 'ridge'))   # 训练日不足

    def test_bid_strategy_end_to_end(self):
        days = self.wavy(14)
        store.set_active_model(self.uid, 'naive')
        plant = store.create_plant(self.uid, PARAMS, 'now')
        with patch.object(weather, 'load', lambda: self.sky(days)):
            service.make_forecasts(at('2026-11-15T10:00:00'))
            service.make_plans(at('2026-11-15T10:00:00'))
        with store.db() as c:
            self.assertEqual({r[0] for r in c.execute('SELECT DISTINCT strategy FROM plans')}, {'fixed', 'bid', 'rolling'})
        fixed = {i['date']: i for i in service.ledger(plant, today='2026-11-15', strategy='fixed')}
        bidded = {i['date']: i for i in service.ledger(plant, today='2026-11-15', strategy='bid')}
        rolled = {i['date']: i for i in service.ledger(plant, today='2026-11-15', strategy='rolling')}
        self.assertEqual(set(fixed), set(bidded))
        self.assertEqual(set(fixed), set(rolled))
        day = days[10]
        item = bidded[day]
        self.assertEqual((item['strategy'], item['status']), ('bid', 'settled'))
        self.assertIn(item['bid']['source'], ('history', 'point'))
        self.assertIsNotNone(item['bid']['pc'])   # 已移除不设阈值 (None, None) 的理想化假设
        # 结算 = 按两段式阶梯报价和实际日前价出清后的充放电，用同一价格结算
        actual = prices.load()[day]['day_ahead']
        charge, discharge = bid.clear_bid(actual, PARAMS, item['bid'])
        self.assertAlmostEqual(item['profit'], optimize.value(actual, charge, discharge, PARAMS)['profit'], 4)
        self.assertGreaterEqual(item['optimal'] + 1e-6, item['profit'])
        # 价格形状每天固定、预测很准：三种策略都应赚到钱
        self.assertGreater(fixed[day]['profit'], 0)
        self.assertGreater(item['profit'], 0)
        self.assertGreater(rolled[day]['profit'], 0)

    def test_overview_and_day_expose_strategies(self):
        days = self.wavy(14)
        user = self.uid
        store.set_active_model(user, 'naive')
        plant = store.create_plant(user, PARAMS, 'now')
        with patch.object(weather, 'load', lambda: self.sky(days)):
            service.make_forecasts(at('2026-11-15T10:00:00'))
            service.make_plans(at('2026-11-15T10:00:00'))
        app = FastAPI()
        app.dependency_overrides[auth.current_user] = lambda: {'id': user, 'email': 'a@x.com'}
        app.include_router(api.router)
        client = TestClient(app)
        with patch.object(service, 'beijing_now', lambda: at('2026-11-15T12:00:00')):
            data = client.get('/api/vpp/overview').json()
            self.assertEqual(set(data['plants'][0]['strategies']), {'fixed', 'bid', 'rolling'})
            econ = data['plants'][0]['strategies']['fixed']['summary']['econ']
            self.assertEqual(set(econ), {
                'target_years', 'daily_market', 'ancillary_day', 'market_year', 'om_year', 'capacity_year',
                'duration_hours', 'coal_benchmark', 'policy_capacity_low', 'policy_capacity_high',
                'annual_breakdown', 'policy_preview', 'zones',
                'breakeven_capacity', 'capacity_for_target', 'capex_for_target',
            })
            self.assertEqual([z['id'] for z in econ['zones']], ['sunbei', 'province', 'sunan'])
            self.assertIsNotNone(data['plants'][0]['strategies']['fixed']['summary']['classic_profit'])
            self.assertIsNotNone(data['plants'][0]['strategies']['fixed']['summary']['algo_gain'])
            fixed_sum = data['plants'][0]['strategies']['fixed']['summary']
            self.assertIsNotNone(fixed_sum['naive_profit'])
            self.assertEqual(fixed_sum['naive_loss_days'], fixed_sum['loss_days'])
            self.assertAlmostEqual(fixed_sum['vs_naive_gain'], 0.0, places=4)
            rolling_sum = data['plants'][0]['strategies']['rolling']['summary']
            self.assertIsNotNone(rolling_sum['naive_profit'])
            self.assertIsNotNone(rolling_sum['vs_naive_gain'])
            self.assertEqual((econ['duration_hours'], econ['coal_benchmark']), (2.0, 165.0))
            self.assertEqual((econ['policy_capacity_low'], econ['policy_capacity_high']), (55.0, 82.5))
            self.assertEqual(data['ensemble']['days'], 0)
            shown = client.get(f'/api/vpp/plants/{plant}/day', params={'date': days[10], 'strategy': 'bid'}).json()
            self.assertTrue(shown['cleared'])
            self.assertIn('pc', shown['bid'])
            shown_roll = client.get(f'/api/vpp/plants/{plant}/day', params={'date': days[10], 'strategy': 'rolling'}).json()
            self.assertTrue(shown_roll['cleared'])
            self.assertEqual(shown_roll['strategy'], 'rolling')
            self.assertEqual(client.get(f'/api/vpp/plants/{plant}/day', params={'date': days[10]}).json()['strategy'], 'fixed')
            self.assertEqual(client.get(f'/api/vpp/plants/{plant}', params={'strategy': 'bid'}).status_code, 200)
            self.assertEqual(client.get(f'/api/vpp/plants/{plant}', params={'strategy': 'rolling'}).status_code, 200)
            self.assertEqual(client.get(f'/api/vpp/plants/{plant}', params={'strategy': 'x'}).status_code, 422)
            # 日期区间筛选：overview 与 plants/{id} 应同步裁剪天数并保留完整 date_range
            self.assertEqual(data['date_range']['first'], days[2])
            self.assertEqual(data['date_range']['last'], days[-1])
            ranged = client.get('/api/vpp/overview', params={'start': days[10], 'end': days[12]}).json()
            self.assertEqual(ranged['plants'][0]['strategies']['fixed']['summary']['days'], 3)
            self.assertEqual(ranged['date_range']['first'], days[2])
            ranged_items = client.get(f'/api/vpp/plants/{plant}', params={'strategy': 'rolling', 'start': days[10], 'end': days[12]}).json()['items']
            self.assertEqual([i['date'] for i in ranged_items], days[10:13])
            # 开启辅助服务与线损参数时，四档对比必须按同一含辅助服务/过网费口径结算
            policy_params = {**PARAMS, 'name': '政策站', 'aux_price': 15.0, 'charge_fee': 85.1, 'transmission_fee': 135.1}
            with patch.object(api, 'recompute', lambda: None):
                pid2 = client.post('/api/vpp/plants', json=policy_params).json()['id']
            ov2 = client.get('/api/vpp/overview').json()
            p2 = next(p for p in ov2['plants'] if p['id'] == pid2)
            # 新建即刻已有 rolling 与 fixed 计划，无需等后台
            self.assertGreater(p2['strategies']['rolling']['summary']['days'], 0)
            self.assertGreater(p2['strategies']['fixed']['summary']['days'], 0)
            p2_fix = p2['strategies']['fixed']['summary']
            self.assertAlmostEqual(p2_fix['vs_naive_gain'], 0.0, places=4)
            self.assertGreaterEqual(p2_fix['optimal'] + 1e-4, p2_fix['spot_profit'])

    def test_multiday_soc_carryover_beats_midnight_reset(self):
        # 第 1 天深夜极低价（100 元），第 2 天早高峰高价（800 元）、下午平价（400 元）
        day1 = [400.0]*80 + [100.0]*16
        day2 = [800.0]*24 + [400.0]*72
        # 单日独立：第 1 天深夜充了也没高价放，第 2 天早高峰没电可放
        c1_iso, d1_iso = optimize.solve(day1, PARAMS)
        c2_iso, d2_iso = optimize.solve(day2, PARAMS)
        iso_profit = optimize.value(day1, c1_iso, d1_iso, PARAMS)['profit'] + optimize.value(day2, c2_iso, d2_iso, PARAMS)['profit']
        # 跨日衔接：第 1 天按第 2 天早高峰终端估值蓄满过夜，第 2 天早高峰高价放出
        tv = optimize.terminal_valuation(day2, PARAMS)
        c1, d1 = optimize.solve(day1, PARAMS, initial_soc=0.0, terminal_value=tv)
        soc_end1 = optimize.ending_soc(c1, d1, PARAMS, initial_soc=0.0)
        self.assertGreater(soc_end1, 0.8)
        c2, d2 = optimize.solve(day2, PARAMS, initial_soc=soc_end1, terminal_value=None)
        carry_profit = optimize.value(day1, c1, d1, PARAMS)['profit'] + optimize.value(day2, c2, d2, PARAMS)['profit']
        self.assertGreater(carry_profit, iso_profit + 800.0)

    def test_dual_market_rolling_arbitrage_and_causality(self):
        # 日前价全天温和（前半 350，后半 480），实时价下午突然出现持续高价尖峰（900 元）
        da = [350.0]*48 + [480.0]*48
        rt = [350.0]*56 + [900.0]*16 + [350.0]*24
        c_da, d_da = optimize.solve(da, PARAMS)
        da_only = optimize.value(da, c_da, d_da, PARAMS)['profit']
        c_rt, d_rt = optimize.reoptimize_intraday(da, rt, c_da, d_da, PARAMS)
        dual = optimize.value_dual(da, rt, c_da, d_da, c_rt, d_rt, PARAMS)
        self.assertGreater(dual['profit'], da_only + 200.0)
        self.assertGreater(dual['rt_revenue'], 200.0)
        # 严格因果性：在 cutoff_limit=50（下午尖峰尚未发生）时，把未来 56..72 的实时价改成 0 或 1500，截至当前的决策完全不变
        rt_alt = [350.0]*56 + [0.0]*16 + [1500.0]*24
        early_a = optimize.reoptimize_intraday(da, rt, c_da, d_da, PARAMS, cutoff_limit=50)
        early_b = optimize.reoptimize_intraday(da, rt_alt, c_da, d_da, PARAMS, cutoff_limit=50)
        self.assertEqual(early_a, early_b)

    def test_jiangsu_policy_transmission_refund_and_ramp_ancillary(self):
        # 1. 输配电价“充缴放退”：充电交 135.1，放电退 135.1，由于充放电效率 0.9×0.9=0.81，净输配支出等于损耗电量的输配费
        with_trans = {**PARAMS, 'transmission_fee': 135.1}
        c, d = optimize.solve(STEP, with_trans)
        settled = optimize.value(STEP, c, d, with_trans)
        self.assertAlmostEqual(settled['other'], 135.1*(sum(d) - sum(c)), 5)
        self.assertLess(settled['other'], 0.0)
        # 2. 平盘日自动切换江苏爬坡/调频辅助服务：平价 400 元日不充不放，24h 闲置 1MW 功率赚取 15×24=360 元辅助服务收益
        with_aux = {**PARAMS, 'aux_price': 15.0}
        c_flat, d_flat = optimize.solve([400.0]*96, with_aux)
        self.assertEqual(sum(c_flat) + sum(d_flat), 0.0)
        flat_val = optimize.value([400.0]*96, c_flat, d_flat, with_aux)
        self.assertAlmostEqual(flat_val['profit'], 15.0 * 1.0 * 24, 5)
        # 3. 2027 年节假日识别
        self.assertTrue(forecast.rest_day('2027-02-06'))   # 2027 春节假期
        self.assertFalse(forecast.rest_day('2027-02-13'))  # 2027 春节调休上班日

    def test_blend_model_spread_prior_and_classic_benchmark(self):
        days = self.wavy(16)
        sky = self.sky(days)
        target = days[14]
        r = forecast.predict(prices.load(), sky, target, 'ridge')
        b = forecast.predict(prices.load(), sky, target, 'boost')
        m = forecast.predict(prices.load(), sky, target, 'blend')
        self.assertAlmostEqual(m['day_ahead'][0], round(0.5*(r['day_ahead'][0] + b['day_ahead'][0]), 2), 2)
        # 样本外分时段 RT-DA 先验与动态岭回归价差预测：修改 D-1 实时价、target 当天和未来日价格不得改变结果
        prior_before = rolling.slot_spread_prior(prices.load(), target, lag=2)
        dart_before = rolling.predict_dart_spread(prices.load(), sky, target, m['day_ahead'])
        self.add_day(days[13], prices.load()[days[13]]['day_ahead'], real_time=[1200.0]*96)
        self.add_day(target, [100.0]*96, real_time=[1200.0]*96)
        self.add_day(days[15], [100.0]*96, real_time=[1200.0]*96)
        self.assertEqual(prior_before, rolling.slot_spread_prior(prices.load(), target, lag=2))
        self.assertEqual(dart_before, rolling.predict_dart_spread(prices.load(), sky, target, m['day_ahead']))
        # 传统午充晚放基线：仅在午间 11:00-13:30 充、晚间 17:00-19:30 放
        c_cls, d_cls = optimize.classic_schedule(PARAMS)
        self.assertGreater(sum(c_cls[44:54]), 1.5)
        self.assertEqual(sum(c_cls[:44]) + sum(c_cls[54:]), 0.0)
        self.assertGreater(sum(d_cls[68:78]), 1.5)
        self.assertEqual(sum(d_cls[:68]) + sum(d_cls[78:]), 0.0)

    def test_subsidy_and_fee_change_dispatch_but_not_market_clearing(self):
        flat = [400.0]*96
        self.assertEqual(sum(optimize.solve(flat, PARAMS)[0]), 0)                       # 平价日、有损耗：不动
        subsidised = {**PARAMS, 'discharge_subsidy': 100.0}
        charge, discharge = optimize.solve(flat, subsidised)
        self.assertGreater(sum(discharge), 0)                                           # 放电补贴让平价日也值得循环
        result = optimize.value(flat, charge, discharge, subsidised)
        self.assertAlmostEqual(result['other'], 100.0*sum(discharge), 6)
        self.assertAlmostEqual(result['profit'], result['revenue'] - result['degradation'] + result['other'], 6)
        pricey = {**PARAMS, 'charge_fee': 1000.0}
        self.assertEqual(sum(optimize.solve(STEP, pricey)[0]), 0)                       # 充电附加费吃掉价差：不充
        self.assertGreater(sum(optimize.clear(STEP, pricey)[0]), 0)                     # 市场出清并不知道你的附加费
        fee_only = optimize.value(STEP, *optimize.clear(STEP, pricey), pricey)
        self.assertLess(fee_only['other'], 0)

    def test_economics_and_breakeven(self):
        params = {**PARAMS, 'capacity_price': 200.0, 'ancillary_income': 50.0}
        items = [{'status': 'settled', 'kind': 'replay', 'revenue': 150.0, 'other': 10.0, 'degradation': 20.0, 'profit': 140.0, 'optimal': 200.0}]*2
        summary = service.summarize(items, params)
        om_day, fixed_day = 2e6*0.02/365, 250*1000/365
        self.assertAlmostEqual(summary['fixed_income'], fixed_day*2, 6)
        self.assertAlmostEqual(summary['net'], 300 + 20 + fixed_day*2 - 40 - om_day*2, 6)
        self.assertAlmostEqual(summary['annual_cash'], (160 + fixed_day - om_day)*365, 4)
        self.assertAlmostEqual(summary['payback_years'], 2e6/summary['annual_cash'], 6)
        econ = summary['econ']
        self.assertAlmostEqual(econ['daily_market'], 160.0)
        self.assertAlmostEqual(econ['market_year'], 160*365 + 50000, 4)
        self.assertEqual(econ['breakeven_capacity'], 0.0)                               # 已经靠现货和其他收入覆盖运维
        self.assertAlmostEqual(econ['capacity_for_target'], (2e6/10 + 40000 - 108400)/1000, 6)
        self.assertAlmostEqual(econ['capex_for_target'], 10*(108400 + 200000)/(1 + 10*0.02)/2000, 6)
        empty = service.summarize([], params)
        self.assertEqual((empty['days'], empty['econ'], empty['payback_years']), (0, None, None))
        # 现货太差时需要容量电价才能覆盖运维：年运维 4 万，现货年收益 1.46 万 → 至少约 25.5 元/kW·年
        weak = service.economics(40.0, PARAMS)
        self.assertAlmostEqual(weak['breakeven_capacity'], (40000 - 40*365)/1000, 6)

    def test_new_income_fields_validate_and_default_to_zero(self):
        plain = api.PlantParams(**PARAMS)
        self.assertEqual((plain.capacity_price, plain.ancillary_income, plain.discharge_subsidy, plain.charge_fee), (0, 0, 0, 0))
        rich = api.PlantParams(**{**PARAMS, 'capacity_price': 280, 'discharge_subsidy': 300, 'charge_fee': 120})
        self.assertEqual(rich.model_dump()['capacity_price'], 280)
        for bad in ({'capacity_price': -1}, {'capacity_price': 5000}, {'discharge_subsidy': 99999}):
            with self.assertRaises(ValueError):
                api.PlantParams(**{**PARAMS, **bad})

    def test_plant_validation(self):
        with self.assertRaises(ValueError):
            api.PlantParams(**{**PARAMS, 'soc_min': 0.9, 'soc_max': 0.92})

    def test_reoptimize_intraday_mip_mutex_under_high_subsidy(self):
        # 高放电补贴使单时段同充同放边际成本为负时，稀疏 MIP 兜底仍须保证充放严格互斥。
        sub_params = {**PARAMS, 'discharge_subsidy': 300.0}
        da = [200.0]*48 + [500.0]*48
        rt = [200.0]*40 + [800.0]*16 + [350.0]*40
        c_da, d_da = optimize.solve(da, sub_params)
        self.assertTrue(all(min(c, d) == 0.0 for c, d in zip(c_da, d_da)))
        c_rt, d_rt = optimize.reoptimize_intraday(da, rt, c_da, d_da, sub_params)
        self.assertTrue(all(min(c, d) == 0.0 for c, d in zip(c_rt, d_rt)))
        self.assertGreater(sum(d_rt), 0.0)

    def test_persistent_settlement_cache_survives_ram_clear_and_invalidates_on_price_change(self):
        days = self.wavy(14)
        user = self.uid
        store.set_active_model(user, 'naive')
        plant = store.create_plant(user, PARAMS, 'now')
        with patch.object(weather, 'load', lambda: self.sky(days)):
            service.make_forecasts(at('2026-11-15T10:00:00'))
            service.make_plans(at('2026-11-15T10:00:00'))
        warmed = service.warm_settlements(current=at('2026-11-15T12:00:00'))
        self.assertGreater(warmed, 0)
        self.assertEqual(service.warm_settlements(current=at('2026-11-15T12:00:00')), 0)

        app = FastAPI()
        app.dependency_overrides[auth.current_user] = lambda: {'id': user, 'email': 'a@x.com'}
        app.include_router(api.router)
        client = TestClient(app)

        # 模拟 web 容器重启：清空全部进程内 LRU 与响应缓存，再请求 overview 与 /day，不得触发任何 LP 求解
        service.best_profit.cache_clear()
        service.cleared_schedule.cache_clear()
        service.rolling_schedule.cache_clear()
        service.classic_spot_profit.cache_clear()
        service.naive_spot_profit.cache_clear()
        api._overview_cache.clear()
        api._detail_cache.clear()

        def forbid(*args, **kwargs):
            raise AssertionError('持久化结算缓存命中时不应重新触发 LP 求解')

        with (
            patch.object(service, 'beijing_now', lambda: at('2026-11-15T12:00:00')),
            patch.object(optimize, 'solve', forbid),
            patch.object(optimize, 'reoptimize_intraday', forbid),
            patch.object(bid, 'clear_bid', forbid),
        ):
            ov = client.get('/api/vpp/overview').json()
            bundled_roll = ov['plants'][0]['strategies']['rolling']['items']
            self.assertEqual(len([i for i in bundled_roll if i['status'] == 'settled']), len(days) - 2)
            self.assertEqual(len(bundled_roll), len(days) - 1)
            det = client.get(f'/api/vpp/plants/{plant}', params={'strategy': 'rolling'}).json()['items']
            self.assertEqual(bundled_roll, det)
            day_roll = client.get(f'/api/vpp/plants/{plant}/day', params={'date': days[10], 'strategy': 'rolling'}).json()
            self.assertTrue(day_roll['cleared'])
            day_bid = client.get(f'/api/vpp/plants/{plant}/day', params={'date': days[10], 'strategy': 'bid'}).json()
            self.assertTrue(day_bid['cleared'])

        # 某历史日实时价修正（预出清 -> 终版），指纹自动变化并重算该日利润
        target_day = days[10]
        before_profit = next(i['profit'] for i in bundled_roll if i['date'] == target_day)
        da_vals = prices.load()[target_day]['day_ahead']
        self.add_day(target_day, da_vals, real_time=[100.0]*48 + [950.0]*48, fetched=f'{target_day}T23:55:00+08:00')
        with patch.object(service, 'beijing_now', lambda: at('2026-11-15T12:00:00')):
            ov_after = client.get('/api/vpp/overview').json()
        after_profit = next(i['profit'] for i in ov_after['plants'][0]['strategies']['rolling']['items'] if i['date'] == target_day)
        self.assertNotAlmostEqual(before_profit, after_profit, places=2)

        # 修改参数清理回放结算缓存，删除电厂清空全部结算缓存
        store.update_plant(user, plant, {**PARAMS, 'power_mw': 2.0}, 'later')
        with store.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM settlements WHERE plant_id=?', (plant,)).fetchone()[0], 0)
        service.make_plans(at('2026-11-15T10:00:00'), plant_id=plant, strategies=('fixed',))
        service.warm_settlements(plant_id=plant, strategies=('fixed',), current=at('2026-11-15T12:00:00'))
        store.delete_plant(user, plant)
        with store.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM settlements WHERE plant_id=?', (plant,)).fetchone()[0], 0)

    def test_vpp_caches_immune_to_unrelated_sessions_analytics_and_other_provinces(self):
        days = self.wavy(14)
        user = self.uid
        store.set_active_model(user, 'naive')
        plant = store.create_plant(user, PARAMS, 'now')
        with patch.object(weather, 'load', lambda: self.sky(days)):
            service.make_forecasts(at('2026-11-15T10:00:00'))
            service.make_plans(at('2026-11-15T10:00:00'))
            service.make_rolling(at('2026-11-15T10:00:00'))

        app = FastAPI()
        app.dependency_overrides[auth.current_user] = lambda: {'id': user, 'email': 'a@x.com'}
        app.include_router(api.router)
        app.include_router(api.demo_router)
        client = TestClient(app)

        api._overview_cache.clear()
        api._demo_plan_cache.clear()
        with patch.object(service, 'beijing_now', lambda: at('2026-11-15T12:00:00')):
            first_ov = client.get('/api/vpp/overview').json()
            first_demo = client.get('/api/vpp/demo/overview').json()
            first_days_obj = prices.load()

            # 写入无关表：sessions（用户登录）、自定义 PV 表（网站访问）、广东电价（外省电价）
            with store.db() as c:
                c.execute("INSERT INTO sessions VALUES('tok_unrelated', ?, 'now', 'later')", (user,))
                c.execute("CREATE TABLE IF NOT EXISTS site_pv_daily(day TEXT, pv INTEGER)")
                c.execute("INSERT INTO site_pv_daily VALUES('2026-11-15', 1)")
            with price_store.db() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO clear_price_curve(area_code,trade_date,slot_end,raw_time,day_ahead,real_time,fetched_at) VALUES(?,?,?,?,?,?,?)",
                    [('440000000000', days[-1], (j+1)*15, '', 350.0, 360.0, '2026-11-15T23:30:00+08:00') for j in range(96)],
                )

            # 江苏价格缓存对象保持同一实例，overview 与 demo/overview 直接命中内存缓存不重算 ledger
            self.assertIs(prices.load(), first_days_obj)
            with patch.object(service, 'ledger', side_effect=AssertionError('无关写入不应击穿 overview 缓存')), \
                 patch.object(service, 'settle', side_effect=AssertionError('无关写入不应击穿 demo 缓存')):
                second_ov = client.get('/api/vpp/overview').json()
                second_demo = client.get('/api/vpp/demo/overview').json()
            self.assertEqual(second_ov['plants'], first_ov['plants'])
            self.assertEqual(second_demo['plants'], first_demo['plants'])

            # 更新江苏电价后缓存应立刻感知并刷新
            self.add_day(days[-1], STEP[::-1], fetched='2026-11-15T23:59:00+08:00')
            self.assertIsNot(prices.load(), first_days_obj)
            third_ov = client.get('/api/vpp/overview').json()
            self.assertNotEqual(third_ov['plants'][0]['strategies']['fixed']['summary']['revenue'],
                                first_ov['plants'][0]['strategies']['fixed']['summary']['revenue'])


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.patches = [patch.object(store, 'ROOT', root/'vpp'), patch.object(price_store, 'ROOT', root/'price')]
        for p in self.patches:
            p.start()
        auth._failures.clear()
        auth._signups.clear()
        app = FastAPI()
        app.include_router(auth.router)
        app.include_router(api.router)
        self.app = app
        self.client = TestClient(app)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def sign_up(self, email, password='password1'):
        client = TestClient(self.app)
        response = client.post('/api/auth/register', json={'email': email, 'password': password})
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def test_module_requires_login(self):
        for method, url in [('get', '/api/vpp/overview'), ('get', '/api/vpp/forecast'), ('post', '/api/vpp/plants'),
                            ('put', '/api/vpp/model'), ('get', '/api/vpp/rolling'), ('get', '/api/auth/me')]:
            self.assertEqual(getattr(self.client, method)(url).status_code, 401, url)

    def test_register_login_logout(self):
        client = self.sign_up(' Me@Example.COM ')
        self.assertEqual(client.get('/api/auth/me').json(), {'email': 'me@example.com', 'is_admin': False})
        cookie = client.cookies.get(auth.COOKIE)
        self.assertEqual(client.post('/api/auth/logout').status_code, 200)
        self.assertEqual(client.get('/api/auth/me').status_code, 401)
        # 退出后旧令牌作废
        client.cookies.set(auth.COOKIE, cookie, path='/api')
        self.assertEqual(client.get('/api/auth/me').status_code, 401)
        other = TestClient(self.app)
        self.assertEqual(other.post('/api/auth/login', json={'email': 'ME@example.com', 'password': 'password1'}).status_code, 200)
        self.assertEqual(other.get('/api/auth/me').status_code, 200)
        with store.db() as c:
            row = c.execute('SELECT password_hash FROM users').fetchone()[0]
            self.assertNotIn('password1', row)
            self.assertNotIn(cookie, ''.join(r[0] for r in c.execute('SELECT token_hash FROM sessions')))

    def test_registration_rules(self):
        bad = lambda body: TestClient(self.app).post('/api/auth/register', json=body).status_code
        for email in ['', 'abc', 'a@b', 'a b@c.com', '@c.com', 'a@c..com']:
            self.assertEqual(bad({'email': email, 'password': 'password1'}), 422, email)
        self.assertEqual(bad({'email': 'a@c.com', 'password': 'short'}), 422)
        self.assertEqual(bad({'email': 'a@c.com', 'password': 'x'*129}), 422)
        self.sign_up('a@c.com')
        self.assertEqual(bad({'email': 'A@C.com', 'password': 'password1'}), 409)

    def test_wrong_password_and_throttle(self):
        self.sign_up('a@c.com')
        client = TestClient(self.app)
        attempt = lambda password: client.post('/api/auth/login', json={'email': 'a@c.com', 'password': password}).status_code
        self.assertEqual([attempt('wrong') for _ in range(auth.MAX_FAILURES)], [401]*auth.MAX_FAILURES)
        self.assertEqual(attempt('password1'), 429)
        self.assertEqual(client.post('/api/auth/login', json={'email': 'nobody@c.com', 'password': 'x'}).status_code, 401)

    def test_signup_throttle_per_ip(self):
        for n in range(auth.SIGNUPS_PER_HOUR):
            self.sign_up(f'u{n}@c.com')
        response = TestClient(self.app).post('/api/auth/register', json={'email': 'more@c.com', 'password': 'password1'})
        self.assertEqual(response.status_code, 429)

    def test_users_are_isolated(self):
        alice, bob = self.sign_up('alice@c.com'), self.sign_up('bob@c.com')
        async def create():
            with patch.object(api, 'recompute', lambda: None):
                return alice.post('/api/vpp/plants', json=PARAMS)
        created = asyncio.run(create())
        self.assertEqual(created.status_code, 200, created.text)
        plant = created.json()['id']
        self.assertEqual(len(alice.get('/api/vpp/overview').json()['plants']), 1)
        self.assertEqual(bob.get('/api/vpp/overview').json()['plants'], [])
        for method, url in [('get', f'/api/vpp/plants/{plant}'), ('put', f'/api/vpp/plants/{plant}'), ('delete', f'/api/vpp/plants/{plant}'),
                            ('get', f'/api/vpp/plants/{plant}/day?date=2026-11-01')]:
            body = {'json': PARAMS} if method == 'put' else {}
            self.assertEqual(getattr(bob, method)(url, **body).status_code, 404, url)
        self.assertEqual(len(alice.get('/api/vpp/overview').json()['plants']), 1)
        # 模型选择也各用各的
        with patch.object(api, 'recompute', lambda: None):
            self.assertEqual(bob.put('/api/vpp/model', json={'model': 'naive'}).status_code, 200)
        self.assertEqual(bob.get('/api/vpp/overview').json()['active_model'], 'naive')
        self.assertEqual(alice.get('/api/vpp/overview').json()['active_model'], 'blend')
        self.assertEqual(alice.get('/api/vpp/overview').headers['cache-control'], 'no-store')

    def test_plant_limit_per_user(self):
        user = self.sign_up('a@c.com')
        other = self.sign_up('b@c.com')
        with patch.object(api, 'recompute', lambda: None):
            codes = [user.post('/api/vpp/plants', json=PARAMS).status_code for _ in range(api.MAX_PLANTS+1)]
            self.assertEqual(codes, [200]*api.MAX_PLANTS+[409])
            self.assertEqual(other.post('/api/vpp/plants', json=PARAMS).status_code, 200)

    def test_background_plans_use_each_owners_model(self):
        store._initialized.clear()
        store.initialize()
        with store.db() as c:
            c.executemany("INSERT INTO users(email,password_hash,model,created_at) VALUES(?,?,?,'now')", [('p@c.com', 'x', 'naive'), ('q@c.com', 'x', 'ridge')])
        a, b = (r[0] for r in sqlite_ids())
        store.create_plant(a, PARAMS, 'now'); store.create_plant(b, PARAMS, 'now')
        self.assertEqual({p['user_id'] for p in store.plants()}, {a, b})
        self.assertEqual([p['user_id'] for p in store.plants(a)], [a])

    def test_admin_emails_fallback_when_env_empty(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ADMIN_EMAILS', None)
            self.assertIn('2312582607@qq.com', auth.admin_emails())
            self.assertTrue(auth.is_admin_email('2312582607@qq.com'))
        for blank in ('', '   ', ' , , '):
            with patch.dict(os.environ, {'ADMIN_EMAILS': blank}):
                self.assertIn('2312582607@qq.com', auth.admin_emails())
                self.assertTrue(auth.is_admin_email('2312582607@qq.com'))
        with patch.dict(os.environ, {'ADMIN_EMAILS': ' Admin@Example.COM , ops@example.com '}):
            self.assertEqual(auth.admin_emails(), {'admin@example.com', 'ops@example.com'})
            self.assertTrue(auth.is_admin_email('admin@example.com'))
            self.assertFalse(auth.is_admin_email('2312582607@qq.com'))


def sqlite_ids():
    with store.db() as c:
        return c.execute('SELECT id FROM users ORDER BY id').fetchall()


if __name__ == '__main__':
    unittest.main()
