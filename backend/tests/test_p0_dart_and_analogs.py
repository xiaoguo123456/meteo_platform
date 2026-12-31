"""P0-3 单元测试：DART（实时 − 日前）价差统计引擎与严格因果历史相似日（Analog Days）检索。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from app import main as main_mod
from app.grid import price_forecast, verification
from app.price import arbitrage, dart, store as price_store


def _make_96_rows(da_24: list[float], rt_24: list[float | None]) -> list[dict]:
    rows = []
    for h in range(24):
        for q in range(4):
            end = h * 60 + (q + 1) * 15
            rows.append(
                {
                    "slot_end": end,
                    "raw_time": f"{end // 60:02d}:{end % 60:02d}",
                    "day_ahead": float(da_24[h]),
                    "real_time": None if rt_24[h] is None else float(rt_24[h]),
                }
            )
    return rows


def _make_phys_day(load_base: float, re_peak: float, stress_shift: float = 0.0) -> list[dict]:
    rows = []
    for h in range(24):
        load = load_base * (0.9 + 0.2 * np.sin((h - 6) * np.pi / 12.0))
        re = max(0.0, re_peak * np.sin(max(0.0, (h - 6)) * np.pi / 12.0)) if 6 <= h <= 18 else re_peak * 0.12
        nl = load - re
        ps = (nl / max(load, 1.0) - 0.65) * 2.0 + stress_shift
        rows.append(
            {
                "hour": h,
                "time": f"2026-12-01T{h:02d}:00+08:00",
                "load_gw": round(float(load), 2),
                "net_load_gw": round(float(nl), 2),
                "re_avail_gw": round(float(re), 2),
                "re_actual_gw": round(float(re), 2),
                "re_curtail_gw": 0.0,
                "price_stress": round(float(ps), 4),
            }
        )
    return rows


class DartAndAnalogsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.price_dir = self.tmp_dir / "price"
        self.data_dir = self.tmp_dir / "data"
        self.price_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        dart._DART_CACHE.clear()
        price_forecast._FORECAST_CACHE.clear()
        price_forecast._HIST_HOURLY_CACHE.update({"stamp": None, "data": None})
        price_forecast._HIST_RT_CACHE.update({"stamp": None, "data": None})

    def tearDown(self) -> None:
        dart._DART_CACHE.clear()
        price_forecast._FORECAST_CACHE.clear()
        self._tmp.cleanup()

    def _seed_price_db(self) -> None:
        price_store.initialize()
        # 江苏 320000000000：写入 8 天完整配对日 + 1 天不完整实时日（必须被排除）
        dates = [
            ("2026-11-16", 15.0, -25.0),  # 周一
            ("2026-11-17", 20.0, -30.0),  # 周二
            ("2026-11-18", 10.0, -20.0),  # 周三
            ("2026-11-19", 25.0, -15.0),  # 周四
            ("2026-11-20", 30.0, -10.0),  # 周五
            ("2026-11-21", -5.0, -40.0),  # 周六（休息日）
            ("2026-11-22", -10.0, -35.0),  # 周日（休息日）
            ("2026-11-23", 40.0, -20.0),  # 周一
        ]
        for d_str, eve_bias, mid_bias in dates:
            da = [320.0 if 17 <= h <= 20 else (180.0 if 11 <= h <= 14 else 260.0) for h in range(24)]
            rt = [
                da[h] + (eve_bias if 17 <= h <= 20 else (mid_bias if 11 <= h <= 14 else 5.0))
                for h in range(24)
            ]
            price_store.save_curve("320000000000", d_str, _make_96_rows(da, rt), "2026-11-24T00:05:00+00:00")

        # 当日不完整实时价（仅前 10 小时有 RT）：不能计入 paired_days
        da_inc = [260.0] * 24
        rt_inc = [999.0 if h < 10 else None for h in range(24)]
        price_store.save_curve("320000000000", "2026-11-24", _make_96_rows(da_inc, rt_inc), "2026-11-24T10:15:00+00:00")

        # 山东 370000000000：仅日前价、无实时价
        price_store.save_curve("370000000000", "2026-11-23", _make_96_rows([220.0] * 24, [None] * 24), "2026-11-24T00:05:00+00:00")

    def test_dart_analysis_excludes_incomplete_and_computes_stats(self) -> None:
        with patch.object(price_store, "ROOT", self.price_dir):
            self._seed_price_db()
            res = dart.province_dart_analysis("320000000000", days=30, data_dir=self.data_dir)
            self.assertTrue(res["has_data"])
            self.assertEqual(res["paired_days"], 8)
            self.assertEqual(res["first_date"], "2026-11-16")
            self.assertEqual(res["last_date"], "2026-11-23")
            self.assertEqual(len(res["hourly"]), 24)
            # 11-14 时均为负偏差，rt_higher_pct 必为 0%
            self.assertEqual(res["hourly"][12]["rt_higher_pct"], 0.0)
            self.assertLess(res["hourly"][12]["mean_dart"], -15.0)
            # 17-20 时 8 天里有 6 天正偏差 -> 75%
            self.assertEqual(res["hourly"][18]["rt_higher_pct"], 75.0)
            self.assertGreater(res["hourly"][18]["mean_dart"], 10.0)
            # 矩阵倒序排列（最新日在最上方）
            self.assertEqual(res["matrix"][0]["date"], "2026-11-23")
            self.assertEqual(res["matrix"][-1]["date"], "2026-11-16")
            # 工作日与周末情景分组均生成
            labels = [r["label"] for r in res["regimes"]]
            self.assertIn("工作日", labels)
            self.assertIn("周末/节假日", labels)
            # 可用地区列表仅含具备完整实时价的江苏
            self.assertEqual([a["area_code"] for a in res["available_areas"]], ["320000000000"])

            # 无实时价省份优雅降级
            sd = dart.province_dart_analysis("370000000000", days=30, data_dir=self.data_dir)
            self.assertFalse(sd["has_data"])
            self.assertEqual(sd["paired_days"], 0)
            self.assertIsNone(sd["summary"])

    def test_dart_http_endpoint(self) -> None:
        with patch.object(price_store, "ROOT", self.price_dir):
            self._seed_price_db()
            client = TestClient(main_mod.app)
            resp = client.get("/api/price/dart?area_code=320000000000&days=30")
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["has_data"])
            self.assertEqual(body["paired_days"], 8)

    def test_find_analog_days_strictly_causal_and_ranks_best_match(self) -> None:
        target_date = "2026-12-10"  # 周四（工作日）
        target_phys = _make_phys_day(load_base=80.0, re_peak=28.0, stress_shift=0.0)

        # 构造 4 个候选日：
        # 1) 2026-12-03（周四，物理曲线几乎完全一致）→ 应稳居第 1
        # 2) 2026-12-06（周日，物理相近但跨作息）→ 排名低于同作息日
        # 3) 2026-11-25（周三，高风电低净负荷差异较大）→ 排名靠后
        # 4) 2026-12-11（未来日期 >= target_date）→ 绝对禁止泄露入榜
        hist_phys = {
            "2026-12-03": _make_phys_day(load_base=80.5, re_peak=27.5, stress_shift=0.02),
            "2026-12-06": _make_phys_day(load_base=80.0, re_peak=28.0, stress_shift=0.0),
            "2026-11-25": _make_phys_day(load_base=82.0, re_peak=58.0, stress_shift=-0.8),
            "2026-12-11": _make_phys_day(load_base=80.0, re_peak=28.0, stress_shift=0.0),
        }
        hist_da = {
            "2026-12-03": np.array([300.0 + 40.0 * np.sin(h * np.pi / 12.0) for h in range(24)]),
            "2026-12-06": np.array([260.0] * 24),
            "2026-11-25": np.array([150.0] * 24),
            "2026-12-11": np.array([999.0] * 24),
        }
        hist_rt = {
            "2026-12-03": hist_da["2026-12-03"] + 18.0,
        }

        analogs, pool_days = price_forecast.find_analog_days(
            target_date=target_date,
            target_hours=target_phys,
            hist_da_by_date=hist_da,
            hist_phys_by_date=hist_phys,
            hist_rt_by_date=hist_rt,
            top_k=3,
        )
        self.assertEqual(pool_days, 3)  # 未来日被排除
        self.assertGreaterEqual(len(analogs), 2)
        self.assertNotIn("2026-12-11", [a["date"] for a in analogs])
        self.assertEqual(analogs[0]["date"], "2026-12-03")
        self.assertGreater(analogs[0]["similarity_pct"], 90.0)
        self.assertAlmostEqual(analogs[0]["dart_avg"], 18.0, places=1)
        self.assertEqual(len(analogs[0]["da_hourly"]), 24)
        self.assertEqual(len(analogs[0]["rt_hourly"]), 24)
        # 缺 RT 的历史日不造假
        second = next(a for a in analogs if a["date"] == "2026-12-06")
        self.assertIsNone(second["rt_hourly"])
        self.assertIsNone(second["dart_avg"])

    def test_dart_renewable_regime_and_forecast_analog_integration(self) -> None:
        with patch.object(price_store, "ROOT", self.price_dir):
            self._seed_price_db()
            # 写入 8 天 D+1 物理快照，区分低风光(11-16..19)与高风光(11-20..23)
            verification.initialize(self.data_dir)
            with verification._db(self.data_dir) as conn:
                for idx, d_str in enumerate(
                    ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19",
                     "2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23"]
                ):
                    re_pk = 14.0 if idx < 4 else 42.0
                    rows = _make_phys_day(load_base=78.0, re_peak=re_pk)
                    # issued_at 满足 _MORNING（target_date 前一日 08:00 CST = 前一日 00:00 UTC）
                    prev_day = f"2026-11-{int(d_str[-2:]) - 1:02d}T00:00:00+00:00"
                    import json
                    conn.execute(
                        """INSERT OR REPLACE INTO d1_snapshots
                           (target_date, model, area_code, area_name, region, issued_at, engine_version, lead_hours, hours_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (d_str, "ensemble", "320000000000", "江苏", "华东", prev_day, "grid_v10", 16, json.dumps(rows)),
                    )

            dart_res = dart.province_dart_analysis("320000000000", days=30, data_dir=self.data_dir)
            labels = [r["label"] for r in dart_res["regimes"]]
            self.assertIn("高风光出力日", labels)
            self.assertIn("低风光出力日", labels)

            # 端到端验证 get_spot_price_forecast 返回 analog_days 与 analog_pool_days
            target_date = "2026-11-25"
            fake_dispatch = {
                "generated_at": "2026-11-24T07:50:00+08:00",
                "engine_version": "grid_v10",
                "limit_version": "v1",
                "catalog_version": "cat1",
                "model": "ensemble",
                "times": [f"{target_date}T{h:02d}:00+08:00" for h in range(24)],
                "nodes": [{"node_id": "js", "total_re_cap_gw": 60.0}],
                "spot_signals": {
                    "320000000000": {
                        "name": "江苏",
                        "region": "华东",
                        "node_ids": ["js"],
                        "target_date": target_date,
                        "by_date": {target_date: _make_phys_day(load_base=78.0, re_peak=41.5)},
                    }
                },
            }
            async def _fake_grid_dispatch(hours=72, model="ensemble"):
                return fake_dispatch

            from app.grid import forecast as grid_fc
            with patch.object(grid_fc, "grid_dispatch_forecast", side_effect=_fake_grid_dispatch):
                fc_res = asyncio.run(
                    price_forecast.get_spot_price_forecast(
                        area_code="320000000000",
                        model="ensemble",
                        target_date=target_date,
                        data_dir=self.data_dir,
                    )
                )
            prov = fc_res["provinces"][0]
            self.assertEqual(prov["analog_pool_days"], 8)
            self.assertEqual(len(prov["analog_days"]), 3)
            # 最相似日应落在高风光组（11-20..11-23）
            self.assertIn(prov["analog_days"][0]["date"], {"2026-11-20", "2026-11-23"})


if __name__ == "__main__":
    unittest.main()
