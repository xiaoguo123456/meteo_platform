"""P1 核心功能单元测试：29 省储能现货套利测算器、三轨联动看板、跨省对比与明日风险雷达。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import site_forecast
from app.price import api as price_api
from app.price import arbitrage, nexus, store as price_store


class FakeResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class StorageArbitrageAndNexusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        price_store._initialized.clear()
        arbitrage._curves_cache.update({'stamp': None, 'data': None})
        arbitrage._solve_day_unit.cache_clear()
        nexus._nexus_weather_cache.clear()
        nexus._radar_cache.update({'ts': 0.0, 'stamp': None, 'data': None})

        self.patch = patch.object(price_store, 'ROOT', root / 'price')
        self.patch.start()
        price_store.initialize()

        # 写入 3 种不同分辨率的模拟省份分时电价（江苏 96 点、广东 24 点、山东含负电价 96 点）
        with price_store.db() as c:
            for d in ('2026-12-20', '2026-12-21', '2026-12-22'):
                # 江苏（96 点，15 分钟）
                js_rows = [
                    (
                        '320000000000', d, (i + 1) * 15, f'{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}',
                        120.0 if 40 <= i < 56 else (480.0 if 68 <= i < 84 else 290.0),
                        100.0 if 40 <= i < 56 else (560.0 if 68 <= i < 84 else 285.0),
                        f'{d}T23:30:00+08:00',
                    )
                    for i in range(96)
                ]
                # 山东（96 点，午间深度负电价）
                sd_rows = [
                    (
                        '370000000000', d, (i + 1) * 15, f'{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}',
                        -60.0 if 42 <= i < 56 else (520.0 if 68 <= i < 84 else 260.0),
                        -80.0 if 42 <= i < 56 else (580.0 if 68 <= i < 84 else 255.0),
                        f'{d}T23:30:00+08:00',
                    )
                    for i in range(96)
                ]
                # 广东（24 点，每小时 1 点，测试自动重采样到 96 点）
                gd_rows = [
                    (
                        '440000000000', d, (h + 1) * 60, f'{h + 1:02d}:00',
                        220.0 if 11 <= h <= 14 else (430.0 if 17 <= h <= 20 else 320.0),
                        210.0 if 11 <= h <= 14 else (450.0 if 17 <= h <= 20 else 315.0),
                        f'{d}T23:30:00+08:00',
                    )
                    for h in range(24)
                ]
                c.executemany(
                    'INSERT OR REPLACE INTO clear_price_curve VALUES (?,?,?,?,?,?,?)',
                    js_rows + sd_rows + gd_rows,
                )

        app = FastAPI()
        app.include_router(price_api.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_resample_24_and_5min_mixed_to_96(self):
        # 5 分钟与 15 分钟混合点（重庆场景）
        mixed = [
            {'slot_end': 5, 'day_ahead': 100.0, 'real_time': 100.0, 'fetched_at': '2026-12-22T23:00:00+08:00'},
            {'slot_end': 10, 'day_ahead': 200.0, 'real_time': 200.0, 'fetched_at': '2026-12-22T23:00:00+08:00'},
            {'slot_end': 15, 'day_ahead': 300.0, 'real_time': 300.0, 'fetched_at': '2026-12-22T23:00:00+08:00'},
            {'slot_end': 30, 'day_ahead': 400.0, 'real_time': 400.0, 'fetched_at': '2026-12-22T23:00:00+08:00'},
        ]
        da, rt, _ = arbitrage._resample_day_to_96(mixed)
        self.assertEqual(da[0], 200.0)
        self.assertEqual(da[1], 400.0)
        self.assertIsNone(da[2])

        curves = arbitrage.load_all_96_curves()
        self.assertTrue(curves['440000000000']['2026-12-22']['da_complete'])
        self.assertEqual(len(curves['440000000000']['2026-12-22']['day_ahead']), 96)

    def test_storage_rank_linear_scaling_and_ordering(self):
        r1 = self.client.get('/api/price/storage-rank?days=30&power_mw=1&capacity_mwh=2&round_trip_eff=0.85')
        self.assertEqual(r1.status_code, 200, r1.text)
        b1 = r1.json()
        self.assertEqual(b1['summary']['active_areas'], 3)
        # 山东负电价 + 高峰价差应排第一
        self.assertEqual(b1['summary']['top_area_code'], '370000000000')
        sd = b1['items'][0]
        self.assertEqual(sd['rank'], 1)
        self.assertGreater(sd['negative_charge_share'], 0.9)
        self.assertGreater(sd['total_profit'], 0)
        self.assertGreaterEqual(sd['vs_tou_gain'], -1e-6)
        self.assertGreater(sd['rt_extra_potential'], 0)

        # 验证装机线性齐次缩放：10MW/20MWh 总收益 == 10 × 1MW/2MWh
        r10 = self.client.get('/api/price/storage-rank?days=30&power_mw=10&capacity_mwh=20&round_trip_eff=0.85')
        self.assertEqual(r10.status_code, 200)
        sd10 = r10.json()['items'][0]
        self.assertAlmostEqual(sd10['total_profit'], sd['total_profit'] * 10, delta=2.0)
        self.assertAlmostEqual(sd10['annual_profit_per_mw'], sd['annual_profit_per_mw'], delta=5.0)

        # 无曲线省份（如蒙西）优雅降级为 no_curve
        mx = next(i for i in b1['items'] if i['area_code'] == '150000000000')
        self.assertEqual(mx['status'], 'no_curve')
        self.assertIsNone(mx['rank'])

    def test_storage_detail_96_schedule(self):
        res = self.client.get('/api/price/storage-detail?area_code=370000000000&date=2026-12-22&power_mw=10&capacity_mwh=20')
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body['area_code'], '370000000000')
        self.assertEqual(len(body['daily']), 3)
        dd = body['day_detail']
        self.assertEqual(dd['date'], '2026-12-22')
        self.assertEqual(len(dd['charge']), 96)
        self.assertEqual(len(dd['soc']), 96)
        self.assertTrue(all(0.049 <= s <= 0.951 for s in dd['soc']))
        self.assertGreater(dd['profit'], 0)

    def test_grid_buckets_split_special_grids(self):
        buckets = nexus.grid_buckets()
        self.assertEqual(len(buckets), 29)
        js = buckets['320000000000']
        self.assertGreater(js['total_capacity_mw'], 100000)
        self.assertGreater(js['solar_dpv_capacity_mw'], 50000)
        self.assertGreater(js['weather_point_count'], 10)
        self.assertGreater(len(js['wind_offshore_clusters']), 0)
        self.assertGreater(len(js['load_clusters']), 1)

        # 蒙东 / 蒙西 / 河北南网必须按中英文地名和拓扑正确切分（排除冀北，不得漏算英文城名蒙东场站）
        self.assertGreater(buckets['150000000001']['wind_capacity_mw'], 15000)   # 蒙东
        self.assertGreater(buckets['150000000000']['wind_capacity_mw'], 50000)   # 蒙西
        self.assertLess(buckets['130000000001']['wind_capacity_mw'], 15000)      # 河北南网不含冀北风电
        self.assertFalse(nexus._belongs_to_grid(
            {'province': '河北省', 'city': 'Zhangjiakou', 'latitude': 40.85, 'longitude': 114.60},
            '130000000001',
            nexus.GRID_PROFILES['130000000001'],
        ))
        self.assertTrue(nexus._belongs_to_grid(
            {'province': '内蒙古自治区', 'city': 'Tongliao', 'latitude': 43.65, 'longitude': 122.24},
            '150000000001',
            nexus.GRID_PROFILES['150000000001'],
        ))

    def test_nexus_multi_cluster_weighting_and_nonlinear_physics(self):
        # 构造不同坐标返回差异化风速/辐射/云量/气温，验证多簇装机加权气象、多城负荷加权气温与无云量重复折减
        bucket = nexus.grid_buckets()['320000000000']
        times = [f'2026-12-22T{h:02d}:00' for h in range(24)]

        def make_payloads(cloud_bias: float) -> dict[str, dict]:
            out = {}
            for key, (lat, lon) in bucket['unique_points'].items():
                # 随经纬度线性变化的确定性场，便于精确核验加权平均
                w100_v = round(4.0 + (lat - 31.0) * 2.0 + (lon - 118.0) * 0.5, 3)
                ghi_v = round(450.0 + (lat - 31.0) * 40.0, 2)
                temp_v = round(5.0 + (34.0 - lat) * 3.0, 3)
                cloud_v = round(min(100.0, max(0.0, cloud_bias + (lon - 118.0) * 5.0)), 2)
                out[key] = {
                    'elevation': 5.0,
                    'hourly': {
                        'time': times,
                        'temperature_2m': [temp_v] * 24,
                        'wind_speed_10m': [w100_v / 1.39] * 24,
                        'wind_speed_100m': [w100_v] * 24,
                        'shortwave_radiation': [ghi_v if h == 12 else 0.0 for h in range(24)],
                        'cloud_cover': [cloud_v] * 24,
                        'surface_pressure': [1015.0] * 24,
                    },
                }
            return out

        h_clear = nexus._evaluate_bucket_day(bucket, make_payloads(0.0))
        h_cloudy = nexus._evaluate_bucket_day(bucket, make_payloads(60.0))
        self.assertEqual(len(h_clear), 24)

        # 1) 100m 风速严格等于陆上+海上各簇按装机容量加权平均
        all_w = [(k, mw) for k, _, _, mw, _ in bucket['wind_onshore_clusters']] + [
            (k, mw) for k, _, _, mw in bucket['wind_offshore_clusters']
        ]
        p_clear = make_payloads(0.0)
        exp_w100 = sum(p_clear[k]['hourly']['wind_speed_100m'][12] * mw for k, mw in all_w) / sum(mw for _, mw in all_w)
        self.assertAlmostEqual(h_clear[12]['wind_speed_100m'], round(exp_w100, 1), places=1)

        # 2) GHI 严格等于集中+分布式各簇按光伏装机容量加权平均
        all_s = [(k, mw) for k, _, _, mw in bucket['solar_cent_clusters']] + [
            (k, mw) for k, _, _, mw in bucket['solar_dpv_clusters']
        ]
        exp_ghi = sum(p_clear[k]['hourly']['shortwave_radiation'][12] * mw for k, mw in all_s) / sum(mw for _, mw in all_s)
        self.assertAlmostEqual(h_clear[12]['ghi'], round(exp_ghi, 1), places=1)

        # 3) 负荷气温严格等于多城负荷权重加权平均（并非南京单城气温）
        l_cls = bucket['load_clusters']
        exp_temp = sum(p_clear[k]['hourly']['temperature_2m'][12] * wt for k, _, _, wt in l_cls) / sum(wt for _, _, _, wt in l_cls)
        self.assertAlmostEqual(h_clear[12]['temperature'], round(exp_temp, 1), places=1)

        # 4) 保持 GHI 不变仅改变总云量时，POA 光伏出力与晴空理论辐射均不受云量扰动
        self.assertAlmostEqual(h_clear[12]['solar_mw'], h_cloudy[12]['solar_mw'], places=1)
        self.assertGreater(h_cloudy[12]['cloud_cover'], h_clear[12]['cloud_cover'] + 40.0)

        # 5) 晴空理论辐射严格等于集中+分布式各光伏簇按装机加权平均，且夜间为 0、午间合理
        from app.grid import physics
        all_s_geo = [(la, lo, mw) for _, la, lo, mw in bucket['solar_cent_clusters']] + [
            (la, lo, mw) for _, la, lo, mw in bucket['solar_dpv_clusters']
        ]
        exp_cs12 = sum(
            float(physics.clear_sky_ghi_vec(times, la, lo, elevation_m=5.0)[12]) * mw
            for la, lo, mw in all_s_geo
        ) / sum(mw for _, _, mw in all_s_geo)
        self.assertEqual(h_clear[0]['clear_sky_ghi'], 0.0)
        self.assertGreater(h_clear[12]['clear_sky_ghi'], 480.0)
        self.assertAlmostEqual(h_clear[12]['clear_sky_ghi'], round(exp_cs12, 1), places=1)
        self.assertEqual(h_clear[12]['clear_sky_ghi'], h_cloudy[12]['clear_sky_ghi'])

    def test_nexus_three_tracks_and_correlation(self):
        # 构造典型晴天午间光伏大发气象（应与山东午间负电价呈明显负相关）
        times = [f'2026-12-22T{h:02d}:00' for h in range(24)]
        ghi = [max(0.0, 750.0 * (1.0 - abs(h - 12.5) / 5.5)) if 7 <= h <= 18 else 0.0 for h in range(24)]
        wind100 = [7.5 if 10 <= h <= 15 else 3.2 for h in range(24)]
        wind10 = [v / 1.39 for v in wind100]
        cloud = [10.0] * 24
        temp = [2.0 + (8.0 if 11 <= h <= 15 else 0.0) for h in range(24)]
        single = {
            'hourly': {
                'time': times,
                'temperature_2m': temp,
                'wind_speed_10m': wind10,
                'wind_speed_100m': wind100,
                'shortwave_radiation': ghi,
                'cloud_cover': cloud,
            }
        }

        async def fake_get(url, params=None, **kwargs):
            n_pts = len(str(params['latitude']).split(','))
            return FakeResponse([single for _ in range(n_pts)])

        with patch.object(site_forecast, '_http_client', return_value=SimpleNamespace(get=fake_get)):
            res = self.client.get('/api/price/nexus?area_code=370000000000&date=2026-12-22&model=ifs')
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body['weather_status'], 'ok')
        self.assertGreater(body['grid']['weather_point_count'], 10)
        self.assertEqual(len(body['hourly']), 24)
        self.assertEqual(body['hourly'][0]['clear_sky_ghi'], 0.0)
        self.assertGreater(body['hourly'][12]['clear_sky_ghi'], 400.0)
        self.assertEqual(len(body['price_slots']), 96)
        self.assertIsNotNone(body['correlation_power_price'])
        self.assertLess(body['correlation_power_price'], -0.5)
        self.assertGreaterEqual(len(body['insights']), 2)

    def test_compare_and_risk_radar(self):
        cmp_res = self.client.get('/api/price/compare?areas=320000000000,370000000000,440000000000&date=2026-12-22')
        self.assertEqual(cmp_res.status_code, 200, cmp_res.text)
        cmp_body = cmp_res.json()
        self.assertEqual(len(cmp_body['series']), 3)
        # 10:30–11:00 广东 320 vs 山东 -60 → 跨省同刻最大价差 380 元/MWh
        self.assertAlmostEqual(cmp_body['max_inter_province_spread'], 380.0, delta=1.0)

        times = [f'2026-12-25T{h:02d}:00' for h in range(24)]
        ghi = [max(0.0, 820.0 * (1.0 - abs(h - 12.5) / 5.5)) if 7 <= h <= 18 else 0.0 for h in range(24)]
        wind100 = [11.0 if 11 <= h <= 14 else 2.0 for h in range(24)]
        single = {
            'hourly': {
                'time': times,
                'temperature_2m': [-5.0 if 17 <= h <= 21 else 3.0 for h in range(24)],
                'wind_speed_10m': [v / 1.39 for v in wind100],
                'wind_speed_100m': wind100,
                'shortwave_radiation': ghi,
                'cloud_cover': [5.0] * 24,
            }
        }

        async def fake_get(url, params=None, **kwargs):
            n_pts = len(str(params['latitude']).split(','))
            return FakeResponse([single for _ in range(n_pts)])

        with patch.object(site_forecast, '_http_client', return_value=SimpleNamespace(get=fake_get)):
            rad_res = self.client.get('/api/price/risk-radar')
        self.assertEqual(rad_res.status_code, 200, rad_res.text)
        rad_body = rad_res.json()
        self.assertEqual(len(rad_body['items']), 29)
        sd_rad = next(i for i in rad_body['items'] if i['area_code'] == '370000000000')
        self.assertEqual(sd_rad['valley_risk'], 'high')
        self.assertEqual(sd_rad['peak_risk'], 'high')


if __name__ == '__main__':
    unittest.main()
