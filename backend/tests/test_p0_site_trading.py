"""P0-1 单元测试：单站四模型融合、本省现货电价联动收益测算与 96 点（15 分钟）CSV 导出。"""

from __future__ import annotations

import asyncio
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main as main_mod
from app import site_forecast, site_trading
from app.price import store as price_store


def _mock_station_forecast(station: dict, model: str, target_date: str, factor: float) -> dict:
    cap_kw = float(station["capacity_kw"])
    is_solar = station["type"] == "solar"
    hourly = []
    for h in range(24):
        if is_solar:
            cf = max(0.0, 0.8 * factor * (1.0 - abs(h - 12.5) / 5.5)) if 7 <= h <= 17 else 0.0
        else:
            cf = min(1.0, 0.45 * factor + (0.2 if h >= 17 else 0.0))
        hourly.append(
            {
                "time": f"{target_date}T{h:02d}:00+08:00",
                "power_kw": round(cap_kw * cf, 1),
            }
        )
    return {
        "station": station,
        "model": model,
        "model_name": model.upper(),
        "today_index": 0,
        "days": [{"date": target_date}],
        "hourly": hourly,
    }


def _make_96_da_rows(da_24: list[float]) -> list[dict]:
    rows = []
    for h in range(24):
        for q in range(4):
            end = h * 60 + (q + 1) * 15
            rows.append(
                {
                    "slot_end": end,
                    "raw_time": f"{end // 60:02d}:{end % 60:02d}",
                    "day_ahead": float(da_24[h]),
                    "real_time": float(da_24[h] + 10.0),
                }
            )
    return rows


class SiteTradingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.price_dir = Path(self._tmp.name) / "price"
        self.price_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_resolve_station_area_distinguishes_grid_boundaries(self) -> None:
        js = site_trading.resolve_station_area(
            {"province": "江苏省", "city": "南通", "latitude": 31.98, "longitude": 121.09}
        )
        self.assertIsNotNone(js)
        self.assertEqual(js["area_code"], "320000000000")

        # 冀北（张家口）不属于河北南网，不可误配
        jibei = site_trading.resolve_station_area(
            {"province": "河北省", "city": "张家口", "latitude": 41.16, "longitude": 114.70}
        )
        self.assertIsNone(jibei)

        # 河北南网（石家庄）正确映射
        hebei_south = site_trading.resolve_station_area(
            {"province": "河北省", "city": "石家庄", "latitude": 38.04, "longitude": 114.51}
        )
        self.assertIsNotNone(hebei_south)
        self.assertEqual(hebei_south["area_code"], "130000000001")

        # 蒙东 vs 蒙西正确拆分（兼容中英文城名）
        mengdong = site_trading.resolve_station_area(
            {"province": "内蒙古自治区", "city": "通辽", "latitude": 43.65, "longitude": 122.24}
        )
        mengdong_en = site_trading.resolve_station_area(
            {"province": "内蒙古自治区", "city": "Tongliao", "latitude": 43.65, "longitude": 122.24}
        )
        jibei_en = site_trading.resolve_station_area(
            {"province": "河北省", "city": "Zhangjiakou", "latitude": 40.85, "longitude": 114.60}
        )
        mengxi = site_trading.resolve_station_area(
            {"province": "内蒙古自治区", "city": "呼和浩特", "latitude": 40.84, "longitude": 111.75}
        )
        self.assertEqual(mengdong["area_code"], "150000000001")
        self.assertEqual(mengdong_en["area_code"], "150000000001")
        self.assertIsNone(jibei_en)
        self.assertEqual(mengxi["area_code"], "150000000000")

    def test_interpolate_24_to_96_solar_zero_clamp_and_bounds(self) -> None:
        vals_24 = [0.0] * 7 + [12.0, 28.0, 48.0, 68.0, 82.0, 85.0, 80.0, 64.0, 42.0, 18.0, 4.0] + [0.0] * 6
        res = site_trading.interpolate_24_to_96(vals_24, cap_mw=85.0, clamp_zero_hours=True)
        self.assertEqual(len(res), 96)
        # 夜间时段全部严格为 0
        self.assertTrue(all(v == 0.0 for v in res[:28]))
        self.assertTrue(all(v == 0.0 for v in res[72:]))
        # 全部在 [0, cap_mw] 范围内无过冲
        self.assertTrue(all(0.0 <= v <= 85.0 for v in res if v is not None))

    def test_station_trading_view_revenue_negative_loss_and_csv_export(self) -> None:
        station = site_forecast._station("tongzhou-solar")  # 江苏 85MW 光伏
        target_date = "2026-12-20"
        # 午间 11-13 时为 -40 元负电价，晚间 420 元
        da_24 = [260.0] * 11 + [-40.0, -40.0, -40.0] + [240.0] * 4 + [420.0] * 4 + [280.0, 260.0]
        factors = {"ifs": 1.0, "aifs": 0.9, "gfs": 1.1, "grapes": 0.85}

        async def _fake_forecast(sid: str, model: str = "gfs", include_satellite: bool = False):
            if model == "grapes":
                raise RuntimeError("mock grapes timeout")
            return _mock_station_forecast(station, model, target_date, factors[model])

        with patch.object(price_store, "ROOT", self.price_dir):
            price_store.initialize()
            price_store.save_curve("320000000000", target_date, _make_96_da_rows(da_24), "2026-12-20T23:50:00+00:00")
            with patch.object(site_forecast, "forecast", side_effect=_fake_forecast):
                view = asyncio.run(site_trading.station_trading_view("tongzhou-solar", target_date=target_date))
                self.assertEqual(view["models_available"], ["ifs", "aifs", "gfs"])
                self.assertEqual(view["market"]["status"], "ok")
                self.assertEqual(view["market"]["source"], "actual")
                self.assertEqual(view["market"]["area_name"], "江苏")
                rev = view["revenue"]
                self.assertIsNotNone(rev)
                self.assertEqual(rev["negative_hours"], 3)
                self.assertEqual(rev["negative_windows"], ["11:00–14:00"])
                self.assertGreater(rev["avoidable_loss_yuan"], 0)
                self.assertGreater(rev["energy_mwh"], 100.0)
                # 光伏出力集中在午间低/负价时段，捕价率必显著低于 100%
                self.assertIsNotNone(rev["capture_rate_pct"])
                self.assertLess(rev["capture_rate_pct"], 80.0)

                # HTTP 路由与 CSV 导出验证
                client = TestClient(main_mod.app)
                r_json = client.get(f"/api/site-forecast/trading?station_id=tongzhou-solar&date={target_date}")
                self.assertEqual(r_json.status_code, 200)
                body = r_json.json()
                self.assertNotIn("_internal_price_96", body)
                self.assertEqual(len(body["hourly"]), 24)

                r_csv = client.get(f"/api/site-forecast/export-96?station_id=tongzhou-solar&date={target_date}")
                self.assertEqual(r_csv.status_code, 200)
                self.assertIn("text/csv", r_csv.headers["content-type"])
                text = r_csv.content.decode("utf-8-sig")
                rows = list(csv.reader(io.StringIO(text)))
                self.assertEqual(len(rows), 97)  # 1 header + 96 slots
                self.assertEqual(rows[1][1], "00:00")
                self.assertEqual(rows[1][2], "00:15")
                self.assertEqual(rows[96][1], "23:45")
                self.assertEqual(rows[96][2], "24:00")
                # 11:00–11:15 (第 45 行，index=45) 应带负电价提示
                self.assertEqual(rows[45][12], "负电价关注限电")

    def test_unmapped_station_returns_clean_unmapped_state(self) -> None:
        station = site_forecast._station("zhangbei-wind")  # 河北张家口（冀北，不在 29 区）
        target_date = "2026-12-20"

        async def _fake_forecast(sid: str, model: str = "gfs", include_satellite: bool = False):
            return _mock_station_forecast(station, model, target_date, 1.0)

        with patch.object(site_forecast, "forecast", side_effect=_fake_forecast):
            view = asyncio.run(site_trading.station_trading_view("zhangbei-wind", target_date=target_date))
            self.assertEqual(view["market"]["status"], "unmapped")
            self.assertIsNone(view["revenue"])
            self.assertEqual(len(view["models_available"]), 4)

    def test_future_date_uses_forecast_price_bounds(self) -> None:
        station = site_forecast._station("tongzhou-solar")
        future_date = "2099-01-02"

        async def _fake_forecast(sid: str, model: str = "gfs", include_satellite: bool = False):
            return _mock_station_forecast(station, model, future_date, 1.0)

        fake_spot = {
            "provinces": [
                {
                    "area_code": "320000000000",
                    "price_available": True,
                    "hourly": [
                        {
                            "hour": h,
                            "p10": 180.0 if h != 12 else -20.0,
                            "p50": 260.0 if h != 12 else 20.0,
                            "p90": 340.0 if h != 12 else 90.0,
                            "neg_prob_pct": 42.0 if h == 12 else 0.0,
                        }
                        for h in range(24)
                    ],
                }
            ]
        }

        async def _fake_spot_fc(**kwargs):
            return fake_spot

        from app.grid import price_forecast

        with patch.object(price_store, "ROOT", self.price_dir):
            price_store.initialize()
            with (
                patch.object(site_forecast, "forecast", side_effect=_fake_forecast),
                patch.object(price_forecast, "get_spot_price_forecast", side_effect=_fake_spot_fc),
            ):
                view = asyncio.run(site_trading.station_trading_view("tongzhou-solar", target_date=future_date))
                self.assertEqual(view["market"]["status"], "ok")
                self.assertEqual(view["market"]["source"], "forecast")
                self.assertEqual(view["market"]["source_label"], "日前预测")
                rev = view["revenue"]
                self.assertIsNotNone(rev["revenue_p10_wan"])
                self.assertIsNotNone(rev["revenue_p90_wan"])
                self.assertLessEqual(rev["revenue_p10_wan"], rev["revenue_wan"])
                self.assertLessEqual(rev["revenue_wan"], rev["revenue_p90_wan"])
                self.assertEqual(rev["negative_risk_hours"], 1)


if __name__ == "__main__":
    unittest.main()
