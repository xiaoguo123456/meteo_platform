"""单省竞价空间拆解、历次 6 小时起报漂移追踪与历史量价散点拟合测试。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.grid import forecast as grid_forecast
from app.grid import forecast_analysis, price_forecast, verification
from app.main import app
from app.price import arbitrage, store as price_store

CST = timezone(timedelta(hours=8))
AREA = "370000000000"


def _make_day_rows(
    *,
    load_base: float = 55.0,
    wind_base: float = 8.0,
    solar_peak: float = 16.0,
    net_export: float = -4.0,
    hydro_floor: float = 0.5,
    nuclear_floor: float = 2.0,
    price_shift: float = 0.0,
    include_bidding_fields: bool = True,
) -> list[dict]:
    rows = []
    for h in range(24):
        load = round(load_base + (12.0 if 17 <= h <= 21 else (-6.0 if 1 <= h <= 5 else 2.0)), 2)
        wind = round(wind_base + (h % 4) * 0.4, 2)
        solar = round(max(0.0, solar_peak * (1.0 - abs(h - 12.5) / 5.5)) if 7 <= h <= 18 else 0.0, 2)
        re_act = round(wind + solar, 2)
        nl = round(load - re_act, 2)
        bid = round(load + net_export - wind - solar - hydro_floor - nuclear_floor, 2)
        p50 = round(120.0 + bid * 7.5 + price_shift, 2)
        item = {
            "hour": h,
            "time": f"{h:02d}:00",
            "load_gw": load,
            "net_load_gw": nl,
            "re_avail_gw": re_act,
            "re_actual_gw": re_act,
            "re_curtail_gw": 0.0,
            "net_export_gw": net_export,
            "storage_net_gw": 0.0,
            "util_pct": 100.0,
            "price_stress": round((nl - 30.0) / 30.0, 4),
            "price_p10": round(p50 - 35.0, 2),
            "price_p50": p50,
            "price_p90": round(p50 + 35.0, 2),
        }
        if include_bidding_fields:
            item.update(
                {
                    "wind_actual_gw": wind,
                    "solar_actual_gw": solar,
                    "hydro_floor_gw": hydro_floor,
                    "nuclear_floor_gw": nuclear_floor,
                    "bidding_space_gw": bid,
                }
            )
        rows.append(item)
    return rows


def _make_dispatch(
    target_date: str,
    rows: list[dict],
    *,
    model: str = "ensemble",
    generated_at: str = "2027-01-01T18:30:00+08:00",
) -> dict:
    times = [f"{target_date}T{h:02d}:00:00+08:00" for h in range(24)]
    return {
        "generated_at": generated_at,
        "engine_version": grid_forecast._ENGINE_VERSION,
        "limit_version": "test-lim",
        "catalog_version": "test-cat",
        "model": model,
        "times": times,
        "national": {"summary": {}, "series": []},
        "regions": [],
        "nodes": [
            {
                "node_id": "sd",
                "name": "山东",
                "province": "山东省",
                "region": "华北",
                "load_lat": 36.65,
                "load_lon": 117.0,
                "wind_cap_gw": 25.0,
                "solar_cap_gw": 35.0,
                "total_re_cap_gw": 60.0,
                "hourly": {},
            }
        ],
        "corridors": [],
        "spot_signals": {
            AREA: {
                "area_code": AREA,
                "name": "山东",
                "region": "华北",
                "node_ids": ["sd"],
                "target_date": target_date,
                "bottleneck_note": "",
                "by_date": {target_date: rows},
            }
        },
    }


def _save_price_day(trade_date: str, rows: list[dict], *, rt_offset: float = 12.0) -> None:
    slots = []
    for h in range(24):
        base_da = float(rows[h]["price_p50"])
        for q in range(4):
            slot_end = (h * 4 + q + 1) * 15
            slots.append(
                {
                    "slot_end": slot_end,
                    "raw_time": f"{slot_end // 60:02d}:{slot_end % 60:02d}",
                    "day_ahead": round(base_da + (q - 1.5) * 2.0, 2),
                    "real_time": round(base_da + rt_offset + (q - 1.5) * 3.0, 2),
                }
            )
    price_store.save_curve(AREA, trade_date, slots, f"{trade_date}T00:00:00+08:00")


class ForecastRevisionsArchiveTests(unittest.TestCase):
    def test_revisions_store_6h_slots_without_breaking_d1_morning_lock_and_prune_old(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = "2027-01-10"
            old_target = "2026-10-01"

            # 1) 写入一条 60 天前的历史批次，验证后续归档自动清理
            old_disp = _make_dispatch(old_target, _make_day_rows(), model="ifs")
            verification.archive_dispatch_payload(
                old_disp, data_dir=root, archived_at=datetime(2026, 9, 30, 6, 0, tzinfo=CST)
            )

            # 2) 同槽位内（06:15 与 07:30）合并为 1 条 06 槽位；跨槽位（D-2 18h, D-1 06h, D-1 12h, D-1 18h）保留 4 条
            slots_plan = [
                (datetime(2027, 1, 8, 18, 10, tzinfo=CST), 0.0),
                (datetime(2027, 1, 9, 6, 15, tzinfo=CST), 15.0),
                (datetime(2027, 1, 9, 7, 30, tzinfo=CST), 20.0),  # 同 06 槽位更新
                (datetime(2027, 1, 9, 12, 20, tzinfo=CST), 45.0),  # 午后 >08:00：应写入 revisions 但不覆盖 d1_snapshots
                (datetime(2027, 1, 9, 18, 5, tzinfo=CST), 60.0),
            ]
            for dt_at, shift in slots_plan:
                disp = _make_dispatch(target, _make_day_rows(price_shift=shift), model="ifs")
                verification.archive_dispatch_payload(disp, data_dir=root, archived_at=dt_at)

            stamp_before = verification.db_stamp(root)
            revs = verification.load_forecast_revisions(area_code=AREA, target_date=target, model="ifs", data_dir=root)
            # 只读查询不得修改数据库版本戳
            self.assertEqual(verification.db_stamp(root), stamp_before)

            self.assertEqual(
                [r["revision_slot"] for r in revs],
                ["2027-01-08T18", "2027-01-09T06", "2027-01-09T12", "2027-01-09T18"],
            )
            # 同 06 槽位保留较新的 07:30 版本（price_shift=20）
            self.assertEqual(revs[1]["issued_at"], "2027-01-09T07:30:00+08:00")
            self.assertEqual(revs[-1]["issued_at"], "2027-01-09T18:05:00+08:00")

            # 验证 d1_snapshots 仍严格锁定在 D-1 07:30（未被 12:20/18:05 覆盖），且过期旧批次已自动清理
            with verification._db(root) as c:
                snap = c.execute(
                    "SELECT issued_at FROM d1_snapshots WHERE target_date=? AND model='ifs' AND area_code=?",
                    (target, AREA),
                ).fetchone()
                self.assertEqual(snap["issued_at"], "2027-01-09T07:30:00+08:00")
                old_cnt = c.execute(
                    "SELECT COUNT(*) FROM forecast_revisions WHERE target_date=?",
                    (old_target,),
                ).fetchone()[0]
                self.assertEqual(old_cnt, 0)

    def test_load_forecast_revisions_falls_back_to_d1_snapshots_on_cold_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = "2027-01-12"
            disp = _make_dispatch(target, _make_day_rows(), model="ensemble")
            verification.archive_dispatch_payload(
                disp, data_dir=root, archived_at=datetime(2027, 1, 11, 7, 0, tzinfo=CST)
            )
            with verification._db(root) as c:
                c.execute("DELETE FROM forecast_revisions")

            revs = verification.load_forecast_revisions(area_code=AREA, target_date=target, model="ensemble", data_dir=root)
            self.assertEqual(len(revs), 1)
            self.assertEqual(revs[0]["revision_slot"], "2027-01-11T06")


class ForecastAnalysisEngineAndApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.addCleanup(forecast_analysis._ANALYSIS_CACHE.clear)
        self.addCleanup(price_forecast._FORECAST_CACHE.clear)
        self.addCleanup(arbitrage._solve_day_unit.cache_clear)

    def _seed_history(self, *, target_date: str, days: int, include_bidding_fields: bool) -> None:
        t_date = datetime.fromisoformat(f"{target_date}T00:00:00+08:00").date()
        for offset in range(days, 0, -1):
            d_str = (t_date - timedelta(days=offset)).isoformat()
            rows = _make_day_rows(
                load_base=50.0 + (offset % 6) * 2.5,
                wind_base=6.0 + (offset % 5) * 1.6,
                solar_peak=14.0 + (offset % 4) * 1.5,
                net_export=-3.0 - (offset % 3) * 0.8,
                price_shift=(offset % 3 - 1) * 8.0,
                include_bidding_fields=include_bidding_fields,
            )
            _save_price_day(d_str, rows)
            arch_at = datetime.fromisoformat(f"{d_str}T00:00:00+08:00") - timedelta(hours=18)
            verification.archive_dispatch_payload(
                _make_dispatch(d_str, rows, model="ensemble"),
                data_dir=self.root,
                archived_at=arch_at,
            )

    def test_full_analysis_bidding_space_drift_and_scatter_with_api(self) -> None:
        target = "2027-01-20"
        with (
            mock.patch.object(price_store, "ROOT", self.root / "price"),
            mock.patch.object(verification, "get_settings", return_value=mock.Mock(data_dir=self.root, role="all")),
        ):
            price_store.initialize()
            arbitrage._curves_cache.update({"stamp": None, "data": None})
            arbitrage._curves_meta.update({"identity": None, "last_rev": 0, "digests": {}})
            price_forecast._HIST_HOURLY_CACHE.update({"stamp": None, "data": None})
            price_forecast._HIST_RT_CACHE.update({"stamp": None, "data": None})

            self._seed_history(target_date=target, days=14, include_bidding_fields=True)

            # 构造目标日 3 批历史起报，且最新一报在晚峰风电转弱、竞价空间和电价明显上调
            rev1_rows = _make_day_rows(load_base=54.0, wind_base=11.0, solar_peak=16.0, price_shift=0.0)
            rev2_rows = _make_day_rows(load_base=55.0, wind_base=9.0, solar_peak=15.0, price_shift=12.0)
            rev3_rows = _make_day_rows(load_base=57.0, wind_base=4.0, solar_peak=14.0, price_shift=48.0)

            verification.archive_dispatch_payload(
                _make_dispatch(target, rev1_rows, model="ensemble"),
                data_dir=self.root,
                archived_at=datetime(2027, 1, 18, 18, 0, tzinfo=CST),
            )
            verification.archive_dispatch_payload(
                _make_dispatch(target, rev2_rows, model="ensemble"),
                data_dir=self.root,
                archived_at=datetime(2027, 1, 19, 6, 0, tzinfo=CST),
            )
            live_disp = _make_dispatch(target, rev3_rows, model="ensemble", generated_at="2027-01-19T13:15:00+08:00")
            verification.archive_dispatch_payload(
                live_disp,
                data_dir=self.root,
                archived_at=datetime(2027, 1, 19, 13, 15, tzinfo=CST),
            )

            with mock.patch.object(grid_forecast, "grid_dispatch_forecast", new=mock.AsyncMock(return_value=live_disp)):
                res = asyncio.run(
                    forecast_analysis.get_province_forecast_analysis(
                        area_code=AREA,
                        model="ensemble",
                        target_date=target,
                        lookback_days=45,
                        data_dir=self.root,
                    )
                )

                # 1. 竞价空间逐小时守恒校验
                bs = res["bidding_space"]
                self.assertTrue(bs["has_wind_solar_split"])
                self.assertEqual(len(bs["hourly"]), 24)
                for r in bs["hourly"]:
                    expected = round(
                        r["load_gw"] + r["net_export_gw"] - r["wind_actual_gw"] - r["solar_actual_gw"] - r["hydro_nuclear_gw"],
                        2,
                    )
                    self.assertAlmostEqual(r["bidding_space_gw"], expected, places=2)
                self.assertIsNotNone(bs["summary"]["hist_7d_avg_gw"])
                self.assertTrue(bool(bs["summary"]["dominant_driver"]))

                # 2. 历次起报漂移校验（3 批起报 + 显著变动时段识别）
                dr = res["drift"]
                self.assertEqual(dr["revision_count"], 3)
                self.assertEqual(
                    [r["revision_slot"] for r in dr["revisions"]],
                    ["2027-01-18T18", "2027-01-19T06", "2027-01-19T12"],
                )
                self.assertIsNotNone(dr["delta_vs_prev"])
                self.assertIsNotNone(dr["delta_vs_first"])
                bid_delta = dr["delta_vs_prev"]["metrics"]["bidding_space_gw"]
                self.assertGreater(bid_delta["mean_delta"], 5.0)
                self.assertGreater(len(bid_delta["significant_hours"]), 0)

                # 3. 历史散点与供给曲线拟合校验
                sc = res["scatter"]
                self.assertEqual(sc["metric"], "bidding_space_gw")
                self.assertEqual(sc["metric_label"], "竞价空间")
                self.assertEqual(len(sc["points"]), 14 * 24)
                self.assertEqual(len(sc["target_points"]), 24)
                da_fit = sc["day_ahead_fit"]
                rt_fit = sc["real_time_fit"]
                self.assertIsNotNone(da_fit)
                self.assertIsNotNone(rt_fit)
                self.assertGreater(da_fit["slope"], 5.0)
                self.assertGreater(da_fit["r2"], 0.90)
                self.assertGreaterEqual(len(da_fit["curve"]), 5)

                # 4. API 路由端到端校验（含 gzip 预压缩）
                with mock.patch("app.grid.forecast_analysis.get_province_forecast_analysis", wraps=forecast_analysis.get_province_forecast_analysis):
                    client = TestClient(app)
                    resp = client.get(
                        f"/api/price/forecast-analysis?area_code={AREA}&date={target}&model=ensemble&lookback_days=45",
                        headers={"Accept-Encoding": "gzip"},
                    )
                    self.assertEqual(resp.status_code, 200)
                    body = resp.json()
                    self.assertEqual(body["area_code"], AREA)
                    self.assertEqual(body["bidding_space"]["has_wind_solar_split"], True)
                    self.assertEqual(body["drift"]["revision_count"], 3)
                    self.assertEqual(body["scatter"]["metric"], "bidding_space_gw")

    def test_scatter_falls_back_cleanly_to_net_load_when_legacy_snapshots_lack_bidding_space(self) -> None:
        target = "2027-01-20"
        with (
            mock.patch.object(price_store, "ROOT", self.root / "price"),
            mock.patch.object(verification, "get_settings", return_value=mock.Mock(data_dir=self.root, role="all")),
        ):
            price_store.initialize()
            arbitrage._curves_cache.update({"stamp": None, "data": None})
            arbitrage._curves_meta.update({"identity": None, "last_rev": 0, "digests": {}})
            price_forecast._HIST_HOURLY_CACHE.update({"stamp": None, "data": None})
            price_forecast._HIST_RT_CACHE.update({"stamp": None, "data": None})

            # 老快照不含 bidding_space_gw 字段
            self._seed_history(target_date=target, days=12, include_bidding_fields=False)
            live_disp = _make_dispatch(target, _make_day_rows(include_bidding_fields=True), model="ensemble")
            with mock.patch.object(grid_forecast, "grid_dispatch_forecast", new=mock.AsyncMock(return_value=live_disp)):
                res = asyncio.run(
                    forecast_analysis.get_province_forecast_analysis(
                        area_code=AREA,
                        model="ensemble",
                        target_date=target,
                        lookback_days=45,
                        data_dir=self.root,
                    )
                )
            sc = res["scatter"]
            self.assertEqual(sc["metric"], "net_load_gw")
            self.assertEqual(sc["metric_label"], "净负荷")
            self.assertIsNotNone(sc["day_ahead_fit"])
            self.assertEqual(len(sc["target_points"]), 24)

    def test_blend_dispatch_payloads_preserves_bidding_space_breakdown(self) -> None:
        target = "2027-01-21"
        r_ifs = _make_day_rows(load_base=60.0, wind_base=10.0, solar_peak=16.0, net_export=-2.0)
        r_gfs = _make_day_rows(load_base=62.0, wind_base=6.0, solar_peak=14.0, net_export=-4.0)
        p_ifs = _make_dispatch(target, r_ifs, model="ifs")
        p_gfs = _make_dispatch(target, r_gfs, model="gfs")
        blended = price_forecast.blend_dispatch_payloads({"ifs": p_ifs, "gfs": p_gfs})
        rows = blended["spot_signals"][AREA]["by_date"][target]
        self.assertEqual(len(rows), 24)
        for row in rows:
            self.assertIn("wind_actual_gw", row)
            self.assertIn("solar_actual_gw", row)
            self.assertIn("hydro_floor_gw", row)
            self.assertIn("nuclear_floor_gw", row)
            self.assertIn("bidding_space_gw", row)
            expected = round(
                row["load_gw"] + row["net_export_gw"] - row["wind_actual_gw"] - row["solar_actual_gw"] - row["hydro_floor_gw"] - row["nuclear_floor_gw"],
                2,
            )
            self.assertAlmostEqual(row["bidding_space_gw"], expected, places=2)


if __name__ == "__main__":
    unittest.main()
