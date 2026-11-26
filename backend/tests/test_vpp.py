import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.price import store as price_store
from app.vpp import api, auth, forecast, optimize, prices, service, store, weather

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
        store.initialize()
        price_store.initialize()
        service.best_profit.cache_clear()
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
        self.assertEqual(store.active_model(self.uid), 'boost')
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

    def test_missing_real_time_is_not_settled(self):
        self.add_day('2026-11-08')
        self.add_day('2026-11-09')
        self.add_day('2026-11-10', real_time=[None]*96)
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

    def test_plant_validation(self):
        with self.assertRaises(ValueError):
            api.PlantParams(**{**PARAMS, 'soc_min': 0.9, 'soc_max': 0.92})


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
                            ('put', '/api/vpp/model'), ('get', '/api/auth/me')]:
            self.assertEqual(getattr(self.client, method)(url).status_code, 401, url)

    def test_register_login_logout(self):
        client = self.sign_up(' Me@Example.COM ')
        self.assertEqual(client.get('/api/auth/me').json(), {'email': 'me@example.com'})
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
        self.assertEqual(alice.get('/api/vpp/overview').json()['active_model'], 'boost')
        self.assertEqual(alice.get('/api/vpp/overview').headers['cache-control'], 'no-store')

    def test_plant_limit_per_user(self):
        user = self.sign_up('a@c.com')
        other = self.sign_up('b@c.com')
        with patch.object(api, 'recompute', lambda: None):
            codes = [user.post('/api/vpp/plants', json=PARAMS).status_code for _ in range(api.MAX_PLANTS+1)]
            self.assertEqual(codes, [200]*api.MAX_PLANTS+[409])
            self.assertEqual(other.post('/api/vpp/plants', json=PARAMS).status_code, 200)

    def test_background_plans_use_each_owners_model(self):
        store.initialize()
        with store.db() as c:
            c.executemany("INSERT INTO users(email,password_hash,model,created_at) VALUES(?,?,?,'now')", [('p@c.com', 'x', 'naive'), ('q@c.com', 'x', 'ridge')])
        a, b = (r[0] for r in sqlite_ids())
        store.create_plant(a, PARAMS, 'now'); store.create_plant(b, PARAMS, 'now')
        self.assertEqual({p['user_id'] for p in store.plants()}, {a, b})
        self.assertEqual([p['user_id'] for p in store.plants(a)], [a])


def sqlite_ids():
    with store.db() as c:
        return c.execute('SELECT id FROM users ORDER BY id').fetchall()


if __name__ == '__main__':
    unittest.main()
