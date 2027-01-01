import asyncio
import json
import os
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException, Response

from app.price import api, fetcher, store


def upstream(token='good', detail=None):
    """模拟上游：token 不对时按真实接口返回 code 401。"""
    detail = detail or [{'time96': '00:15', 'avgDayAheadPrice': '423.5', 'avgRealTimePrice': 430.3},
                        {'time96': '24:00', 'avgDayAheadPrice': '-60', 'avgRealTimePrice': None}]
    seen = []
    def handle(request):
        if request.headers.get('Authorization') != token:
            return httpx.Response(200, json={'code': 401, 'msg': 'Token已过期，请重新登录'})
        body = json.loads(request.content)
        seen.append(body.get('areaCode') or (body['type'], body['infoDate']))
        if request.url.path.endswith('/detail'):
            return httpx.Response(200, json={'code': 200, 'message': 'OK', 'data': detail})
        price = None if body['type'] == 'real_time' and body['infoDate'] > '2026-10-26' else 448.2189583333333
        return httpx.Response(200, json={'code': 200, 'message': 'OK', 'data': [
            {'areaCode': '370000000000', 'areaName': '山东', 'averagePrice': price, 'electricityPrice': 224.99999403953552,
             'windElectricityPrice': 319.0, 'marketReferencePrice': 389.19}]})
    make = lambda: httpx.AsyncClient(base_url=fetcher.BASE, transport=httpx.MockTransport(handle))
    make.seen = seen
    return make


class PriceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(store, 'ROOT', Path(self.temp.name)), patch.object(fetcher, 'REQUEST_GAP', (0, 0)),
                        patch.object(store, 'today', lambda: '2026-10-27'), patch.dict(os.environ, {'PRICE_TOKEN': '', 'PRICE_ADMIN_KEY': ''})]
        for p in self.patches:
            p.start()
        api._last_attempt = None
        api._day_cache.clear()
        api._dates_cache['stamp'] = None
        api._dates_cache['value'] = None
        store.initialize()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def test_period_basis_is_detected_from_times(self):
        start = [{'time96': f'{h:02d}:00', 'avgDayAheadPrice': '1', 'avgRealTimePrice': None} for h in range(24)]
        self.assertEqual([s['slot_end'] for s in fetcher.parse_curve(start)][:2], [60, 120])
        self.assertEqual(fetcher.parse_curve(start)[-1]['slot_end'], 1440)
        end = [{'time96': f'{h:02d}:00', 'avgDayAheadPrice': '1'} for h in range(1, 25)]
        self.assertEqual([s['slot_end'] for s in fetcher.parse_curve(end)][:2], [60, 120])
        quarter = [{'time96': f'{m//60:02d}:{m%60:02d}', 'avgDayAheadPrice': '-60'} for m in range(15, 1441, 15)]
        self.assertEqual(fetcher.parse_curve(quarter)[0]['slot_end'], 15)
        self.assertEqual(fetcher.parse_curve(quarter)[-1]['day_ahead'], -60)

    def test_mixed_resolution_curve(self):
        # 重庆：有实时价的时段 5 分钟一个点，之后 15 分钟一个点。
        minutes = list(range(5, 901, 5)) + list(range(915, 1441, 15))
        rows = [{'time96': f'{m//60:02d}:{m%60:02d}', 'avgDayAheadPrice': '100'} for m in minutes]
        slots = fetcher.parse_curve(list(reversed(rows)))
        self.assertEqual(len(slots), 216)
        store.save_curve('500000000000', '2026-10-27', slots, store.now())
        province = api.day(Response(), '2026-10-27')['provinces'][0]
        self.assertEqual(province['resolution'], [5, 15])
        self.assertEqual(province['slots'][0]['start'], 0)
        self.assertEqual((province['slots'][180]['start'], province['slots'][180]['end']), (900, 915))

    def test_fetch_stores_curves_and_averages(self):
        store.write_token('good')
        with patch.object(fetcher, 'client', upstream()):
            result = asyncio.run(fetcher.fetch_once())
        self.assertTrue(result['ok'], result['message'])
        day = api.day(Response(), '2026-10-27')
        self.assertTrue(result['full'])
        self.assertEqual(len(day['provinces']), len(fetcher.AREAS))
        self.assertEqual(day['provinces'][0]['slots'][-1], {'start': 15, 'end': 1440, 'label': '24:00', 'day_ahead': -60.0, 'real_time': None})
        self.assertEqual(day['averages'][0]['day_ahead'], 448.22)
        self.assertEqual(day['averages'][0]['solar_mechanism_price'], 225.0)
        self.assertIsNone(day['averages'][0]['real_time'])
        self.assertEqual(api.day(Response(), '2026-10-26')['averages'][0]['real_time'], 448.22)
        self.assertEqual(api.status()['state'], 'valid')
        self.assertIn('2026-10-28', [d['date'] for d in api.dates(Response())['items']])

    def test_regular_run_skips_settled_provinces(self):
        store.write_token('good')
        curve = [{'time96': '00:15', 'avgDayAheadPrice': '1', 'avgRealTimePrice': None}]
        with patch.object(fetcher, 'client', upstream(detail=curve)):
            asyncio.run(fetcher.fetch_once())
        # 只有江苏有实时价，其余省份当天日前价已入库，非完整轮次不再请求。
        store.save_curve('320000000000', '2026-10-27', [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': 1, 'real_time': 2}], store.now())
        mock = upstream(detail=curve)
        with patch.object(fetcher, 'client', mock):
            result = asyncio.run(fetcher.fetch_once())
        self.assertFalse(result['full'])
        self.assertEqual([x for x in mock.seen if isinstance(x, str)], ['320000000000'])
        self.assertEqual(len([x for x in mock.seen if isinstance(x, tuple)]), 3)

    def test_later_pull_replaces_whole_day(self):
        store.save_curve('320000000000', '2026-10-27', [{'slot_end': m, 'raw_time': '', 'day_ahead': 1, 'real_time': 2} for m in (15, 30)], store.now())
        store.save_curve('320000000000', '2026-10-27', [{'slot_end': 15, 'raw_time': '', 'day_ahead': 3, 'real_time': None}], store.now())
        self.assertEqual(api.day(Response(), '2026-10-27')['provinces'][0]['slots'], [{'start': 0, 'end': 15, 'label': '00:15', 'day_ahead': 3, 'real_time': None}])

    def test_expired_token_is_reported(self):
        store.write_token('old')
        with patch.object(fetcher, 'client', upstream()):
            result = asyncio.run(fetcher.fetch_once())
        self.assertFalse(result['ok'])
        status = api.status()
        self.assertEqual(status['state'], 'expired')
        self.assertNotIn('old', json.dumps(status))

    def test_missing_token(self):
        self.assertEqual(api.status()['state'], 'missing')

    def test_update_token_validates_before_saving(self):
        async def run(token):
            return await api.update_token(api.TokenUpdate(token=token), x_admin_key='test-secret')
        with patch.dict(os.environ, {'PRICE_ADMIN_KEY': 'test-secret'}), patch.object(fetcher, 'client', upstream('Bearer-less-good-token')):
            api._last_attempt = None
            self.assertFalse(asyncio.run(run('wrong-token-value'))['ok'])
            self.assertIsNone(store.read_token())
            api._last_attempt = None
            self.assertTrue(asyncio.run(run('Bearer Bearer-less-good-token'))['ok'])
        self.assertEqual(store.read_token()['token'], 'Bearer-less-good-token')
        self.assertEqual(oct(os.stat(store.token_path()).st_mode & 0o777), '0o600')

    def test_update_token_requires_admin_key_fail_closed(self):
        # 未配置密钥且无管理员登录态时默认拒绝（Fail-Closed）
        with self.assertRaises(HTTPException) as unauth:
            asyncio.run(api.update_token(api.TokenUpdate(token='x'*20), x_admin_key=''))
        self.assertEqual(unauth.exception.status_code, 403)
        with patch.dict(os.environ, {'PRICE_ADMIN_KEY': 'secret'}):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(api.update_token(api.TokenUpdate(token='x'*20), x_admin_key='nope'))
        self.assertEqual(caught.exception.status_code, 403)
        (store.ROOT/'admin_key').write_text('from-file\n')
        with self.assertRaises(HTTPException):
            asyncio.run(api.update_token(api.TokenUpdate(token='x'*20), x_admin_key='nope'))

    def test_next_run_is_random_but_keeps_late_pull(self):
        rng = random.Random(7)
        at = lambda h, m: datetime(2026, 10, 27, h, m, tzinfo=store.CST)
        gaps = {(fetcher.next_run(at(9, 5), rng) - at(9, 5)).total_seconds()//60 for _ in range(20)}
        self.assertTrue(len(gaps) > 5 and min(gaps) >= 40 and max(gaps) <= 80)
        for _ in range(50):
            late = fetcher.next_run(at(23, 0), rng)
            self.assertTrue(at(23, 25) <= late <= at(23, 55), late)
            night = fetcher.next_run(at(2, 0), rng) - at(2, 0)
            self.assertTrue(90*60 <= night.total_seconds() <= 150*60)
            self.assertTrue(fetcher.in_late_window(late))
            after = fetcher.next_run(at(23, 50), rng)
            self.assertTrue(datetime(2026, 10, 28, 0, 20, tzinfo=store.CST) <= after, after)

    def test_realtime_and_late_publishing_provinces_are_retried_during_day(self):
        store.write_token('good')
        # 历史数据：四川/山西近期有实时价，山东近期有有效曲线，蒙西长期无曲线
        store.save_curve(
            '510000000000',
            '2026-10-26',
            [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': None, 'real_time': 315.5}],
            store.now(),
        )
        store.save_curve(
            '140000000000',
            '2026-10-26',
            [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': 280.0, 'real_time': 295.0}],
            store.now(),
        )
        store.save_curve(
            '370000000000',
            '2026-10-26',
            [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': 260.0, 'real_time': None}],
            store.now(),
        )

        # 凌晨首次全量拉取：四川返回全 null 占位点，山东与蒙西返回 []，其余返回纯日前价
        def midnight_client():
            seen = []

            def handle(request):
                body = json.loads(request.content)
                seen.append(body.get('areaCode') or (body['type'], body['infoDate']))
                if request.url.path.endswith('/detail'):
                    code = body['areaCode']
                    if code == '510000000000':
                        data = [{'time96': '00:15', 'avgDayAheadPrice': None, 'avgRealTimePrice': None}]
                    elif code in ('370000000000', '150000000000'):
                        data = []
                    else:
                        data = [{'time96': '00:15', 'avgDayAheadPrice': '250.0', 'avgRealTimePrice': None}]
                    return httpx.Response(200, json={'code': 200, 'message': 'OK', 'data': data})
                return httpx.Response(200, json={'code': 200, 'message': 'OK', 'data': []})

            make = lambda: httpx.AsyncClient(base_url=fetcher.BASE, transport=httpx.MockTransport(handle))
            make.seen = seen
            return make

        with patch.object(fetcher, 'client', midnight_client()):
            first = asyncio.run(fetcher.fetch_once())
        self.assertTrue(first['full'])
        # 四川全 null 占位行不写入 clear_price_curve
        day_codes = {p['area_code'] for p in api.day(Response(), '2026-10-27')['provinces']}
        self.assertNotIn('510000000000', day_codes)

        # 白天普通轮次：四川（全空/有历史实时价）、山西（有历史实时价）、山东（凌晨空但近14天有曲线）必须继续拉取；蒙西跳过
        daytime_mock = upstream(detail=[{'time96': '00:15', 'avgDayAheadPrice': '260.0', 'avgRealTimePrice': None}])
        with patch.object(fetcher, 'client', daytime_mock):
            second = asyncio.run(fetcher.fetch_once())
        self.assertFalse(second['full'])
        requested_codes = {x for x in daytime_mock.seen if isinstance(x, str)}
        self.assertEqual(requested_codes, {'510000000000', '140000000000', '370000000000'})
        self.assertNotIn('150000000000', requested_codes)

        # 山东拉到有效日前价后（且近14天无实时价），下一普通轮次不再重复请求；四川与山西继续刷新
        third_mock = upstream(detail=[{'time96': '00:15', 'avgDayAheadPrice': None, 'avgRealTimePrice': 330.0}])
        with patch.object(fetcher, 'client', third_mock):
            third = asyncio.run(fetcher.fetch_once())
        self.assertFalse(third['full'])
        third_codes = {x for x in third_mock.seen if isinstance(x, str)}
        self.assertEqual(third_codes, {'510000000000', '140000000000'})

    def test_legacy_all_null_curve_is_not_settled_and_hidden_from_api(self):
        # 模拟历史遗留的全 null 占位行
        store.save_curve(
            '510000000000',
            '2026-10-26',
            [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': None, 'real_time': 320.0}],
            store.now(),
        )
        store.save_curve(
            '510000000000',
            '2026-10-27',
            [{'slot_end': 15, 'raw_time': '00:15', 'day_ahead': None, 'real_time': None}],
            store.now(),
        )
        self.assertNotIn('510000000000', fetcher.settled_today('2026-10-27'))
        self.assertEqual(api.day(Response(), '2026-10-27')['provinces'], [])

        from app.open_api.energy import query_spot_price

        payload, _ = query_spot_price(province='四川')
        self.assertEqual(payload['date'], '2026-10-26')
        self.assertEqual(payload['provinces'][0]['summary']['real_time_avg'], 320.0)

    def test_late_window_full_run_bypasses_recent_cooldown(self):
        at = lambda h, m: datetime(2026, 10, 27, h, m, tzinfo=store.CST)
        # 23:24 刚跑过普通轮次，23:35 进入晚间窗口时绝不能被 30 分钟冷却拦截
        store.set_state('last_run_at', at(23, 24).isoformat(timespec='seconds'))
        self.assertEqual(fetcher.should_run_now(at(23, 35)), (True, True))
        # 白天窗口仍受 30 分钟冷却保护
        store.set_state('last_run_at', at(10, 10).isoformat(timespec='seconds'))
        self.assertEqual(fetcher.should_run_now(at(10, 25)), (False, None))
        self.assertEqual(fetcher.should_run_now(at(10, 41)), (True, None))
        # 当天已完成晚间完整拉取后，窗口内重启不再重复执行
        store.set_state('late_full_date', '2026-10-27')
        self.assertEqual(fetcher.should_run_now(at(23, 45)), (False, False))


if __name__ == '__main__':
    unittest.main()
