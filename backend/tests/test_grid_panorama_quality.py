"""电力全景图的方向、时间、样本与策略口径回归测试。"""

import asyncio
import json
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from app import site_forecast
from app.grid import calibration, catalog, dispatch, forecast, metrics, panorama, physics, price_forecast, verification
from app.price import arbitrage
from app.price import store as price_store
from app.stations import distributed_pv
from test_phase_gh_forecast_commercial import CST, _make_sample_dispatch

AREA = "320000000000"
DAY = "2026-12-27"
ORIGIN = datetime(2026, 12, 26, 0, tzinfo=CST)


def _hours(n: int, offset: int = 0) -> list[str]:
    return [(ORIGIN + timedelta(hours=h + offset)).isoformat() for h in range(n)]


class DispatchQualityTests(unittest.TestCase):
    def test_offshore_requires_positive_evidence(self):
        for province, name in (
            ("新疆维吾尔自治区", "Dabancheng District风电场址（2期合计）"),
            ("青海省", "国投青海风电有限公司都兰贝壳梁49.5MW风力发电项目"),
            ("河北省", "河北围场潮水海风电场"),
            ("江苏省", "东海风力发电连云港马陵山风电场"),
        ):
            self.assertFalse(calibration._is_offshore_wind(dict(province=province, name=name)))
        for name in ("江苏响水近海风电场", "射阳海上南区H1风电场", "临高600MW海风项目", "Offshore wind"):
            self.assertTrue(calibration._is_offshore_wind(dict(name=name)))
        self.assertTrue(calibration._is_offshore_wind(dict(name="奉贤海湾风电场扩容", is_offshore=True)))
        self.assertFalse(calibration._is_offshore_wind(dict(name="海上光伏", type="solar")))

    def test_reverse_capacity_peak_and_congestion(self):
        base = {"corridor_id": "test", "eff_cap_gw": 6.5, "eff_rev_cap_gw": 2.72}
        result = metrics.corridor_metrics(base, np.array([5.2, -2.72, -2.448, 0.0]), _hours(4))
        self.assertEqual(result["hourly_loading_pct"], [80.0, 100.0, 90.0, 0.0])
        self.assertEqual(result["peak_index"], 1)
        self.assertEqual(result["congested_hours"], 2)
        with self.assertRaisesRegex(ValueError, "方向"):
            metrics.corridor_metrics({**base, "eff_rev_cap_gw": 0}, np.array([-1.0]), _hours(1))

    def test_legacy_rounding_does_not_mask_real_overload(self):
        base = {"corridor_id": "test", "eff_cap_gw": 2.716}
        result = metrics.corridor_metrics(base, np.array([2.72, 2.73]), _hours(2))
        self.assertEqual(result["hourly_loading_pct"][0], 100.0)
        self.assertGreater(result["hourly_loading_pct"][1], 100.0)
        exact = metrics.corridor_metrics({**base, "eff_rev_cap_gw": 0}, np.array([2.72]), _hours(1))
        self.assertGreater(exact["hourly_loading_pct"][0], 100.0)

    def test_surplus_cannot_be_burned_by_simultaneous_storage(self):
        n = replace(dispatch.GRID_NODES[0], pumped_hydro_gw=0, pumped_hydro_gwh=0, bess_gw=1, bess_gwh=2)
        count = 8
        zero = {n.node_id: np.zeros(count)}
        out = dispatch.solve_dispatch_window(
            timestamps=_hours(count), loads_mw=zero, wind_avail_mw={n.node_id: np.full(count, 10000.0)},
            solar_cent_avail_mw=zero, solar_dpv_avail_mw=zero, must_run_mw=zero, conv_max_mw=zero,
            nodes=(n,), corridors=(),
        )
        node = out["nodes"][n.node_id]
        charge, discharge = node["storage_chg_mw"], node["storage_dis_mw"]
        self.assertEqual(out["direction_resolves"], 0)
        self.assertLessEqual(np.max(np.minimum(charge, discharge)), 1e-6)
        np.testing.assert_allclose(node["wind_actual_mw"] + discharge, charge, atol=1e-6)
        self.assertTrue(np.all(node["unserved_mw"] <= 1e-6))
        np.testing.assert_allclose(node["wind_curtail_mw"] + node["wind_actual_mw"], 10000.0)

    def test_three_way_cycle_cannot_create_renewable_consumption_from_losses(self):
        from app.grid.topology import GridCorridor
        nodes = [
            replace(n, pumped_hydro_gw=0, pumped_hydro_gwh=0, bess_gw=0, bess_gwh=0)
            for n in dispatch.GRID_NODES[:3]
        ]
        corridors = [
            GridCorridor(str(i), "环线", n.node_id, nodes[(i + 1) % 3].node_id, "ac_tie", 1500, 0, 0.05)
            for i, n in enumerate(nodes)
        ]
        zero = {n.node_id: np.zeros(3) for n in nodes}
        avail = {n.node_id: np.full(3, 500.0) for n in nodes}
        out = dispatch.solve_dispatch_window(
            timestamps=_hours(3), loads_mw=zero, wind_avail_mw=avail, solar_cent_avail_mw=zero,
            solar_dpv_avail_mw=zero, must_run_mw=zero, conv_max_mw=zero, nodes=nodes, corridors=corridors,
        )
        self.assertEqual(out["diagnostics"]["line_loss_gwh"], 0)
        for n in out["nodes"].values():
            np.testing.assert_allclose(n["wind_actual_mw"], 0.0, atol=1e-6)

    def test_terminal_reserve_prevents_free_energy_but_can_cover_shortage(self):
        n = replace(dispatch.GRID_NODES[0], pumped_hydro_gw=0, pumped_hydro_gwh=0, bess_gw=1, bess_gwh=2)
        zero = {n.node_id: np.zeros(2)}
        load = {n.node_id: np.full(2, 100.0)}
        def solve(capacity):
            return dispatch.solve_dispatch_window(
                timestamps=_hours(2), loads_mw=load, wind_avail_mw=zero, solar_cent_avail_mw=zero,
                solar_dpv_avail_mw=zero, must_run_mw=zero, conv_max_mw=capacity, nodes=[n], corridors=(),
            )
        regular, shortage = solve(load), solve(zero)
        self.assertEqual(regular["diagnostics"]["start_soc_gwh"], regular["diagnostics"]["end_soc_gwh"])
        self.assertGreater(shortage["diagnostics"]["reserve_shortfall_gwh"], 0)
        self.assertAlmostEqual(sum(shortage["nodes"][n.node_id]["unserved_mw"]), 0)

    def test_blend_preserves_negative_load_deduplicates_and_recomputes_alerts(self):
        native = _make_sample_dispatch("ifs")
        duplicate = _make_sample_dispatch("ifs", load_shift=30.0)
        native["alerts"] = [{"title": "单模式独有的旧预警"}]
        native["nodes"][0]["hourly"]["load_gw"][0] = 1.0
        out = price_forecast.blend_dispatch_payloads({"gfs": duplicate, "ifs": native})
        self.assertEqual(out["ensemble_meta"]["weights"], {"ifs": 1.0})
        self.assertLess(out["nodes"][0]["hourly"]["net_load_gw"][0], 0.0)
        self.assertNotIn(native["alerts"][0], out["alerts"])
        self.assertEqual(out["national"]["series"][2]["load_gw"], native["national"]["series"][2]["load_gw"])

    def test_shifted_source_uses_only_overlapping_hours_and_matching_catalogs(self):
        first = _make_sample_dispatch("ifs")
        later = _make_sample_dispatch("gfs", re_shift=20.0)
        later["times"] = _hours(48, 1)
        actual = price_forecast.blend_dispatch_payloads({"ifs": first, "gfs": later})
        self.assertEqual(actual["times"], later["times"])
        self.assertEqual(actual["ensemble_meta"]["hourly_model_count"], [2] * 47 + [1])
        weights = actual["ensemble_meta"]["hourly_weights"]
        self.assertEqual(weights[-1], {"gfs": 1.0})
        self.assertAlmostEqual(sum(weights[0].values()), 1.0, places=5)
        self.assertEqual(set(weights[0]), {"ifs", "gfs"})
        self.assertEqual(actual["national"]["series"][-1]["load_gw"], later["national"]["series"][-1]["load_gw"])
        first["catalog_version"], later["catalog_version"] = "旧", "新"
        current = price_forecast.blend_dispatch_payloads({"ifs": first, "gfs": later})
        self.assertEqual(current["ensemble_meta"]["available_models"], ["gfs"])
        first["catalog_version"] = "新"
        later["engine_version"] = "新版"
        current = price_forecast.blend_dispatch_payloads({"ifs": first, "gfs": later})
        self.assertEqual(current["ensemble_meta"]["available_models"], ["gfs"])

    def test_v6_blend_retains_available_distributed_solar(self):
        data = _make_sample_dispatch("ifs")
        data["nodes"][0]["hourly"]["dpv_avail_gw"] = [12.3456] * 48
        result = price_forecast.blend_dispatch_payloads({"ifs": data})
        self.assertEqual(result["nodes"][0]["hourly"]["dpv_avail_gw"], [12.3456] * 48)

    def test_catalog_ignores_custom_sites_and_changes_at_same_count(self):
        row = dict(id="1", type="wind", capacity_kw=1000, province="江苏省", city="苏州市", latitude=31.3, longitude=120.6)
        county = dict(adcode="1", province="江苏省", city="苏州市", latitude=31.3, longitude=120.6,
                      distributed_mw=5, grid_warning=None, period="2026-09", data_source="省级分摊")
        with (
            patch.object(site_forecast, "_all_stations", return_value=[
                row, {**row, "is_custom": True}, {**row, "is_featured": True}, {**row, "latitude": float("nan")},
            ]),
            patch.object(distributed_pv, "all_counties_for_forecast", return_value=[county]),
            patch.dict(panorama._ASSETS_CACHE, stamp=None, data=None),
        ):
            stations, counties, _, skipped = catalog.load_grid_catalog()
            self.assertEqual((stations, counties), ([row], [county]))
            self.assertEqual(skipped["excluded_stations"], 1)
            old = panorama.get_panorama_assets()
            self.assertEqual(old["counties"][0][-1], -1)
            self.assertEqual(old["counts"]["unknown_counties"], 1)
            row["capacity_kw"] = 2000
            revised = panorama.get_panorama_assets()
            self.assertNotEqual(old["catalog_version"], revised["catalog_version"])
            self.assertEqual(revised["stations"][0][5], 2.0)
            county["grid_warning"] = "green"
            self.assertEqual(panorama.get_panorama_assets()["counties"][0][-1], 0)


class TimeAndWeatherTests(unittest.TestCase):
    def test_spatial_refinement_preserves_capacity_and_batch_budget(self):
        stations = [
            dict(type="wind", latitude=36.0, longitude=lon, capacity_kw=kw, province="青海省")
            for lon, kw in ((95.1, 11506), (95.3, 12345), (101.1, 56565), (101.1, 2333))
        ]
        basic = calibration.build_node_clusters(stations, [])
        base_count = len(basic["unique_points"])
        fixed = calibration.build_node_clusters(stations, [], extra_points=48, batch_size=base_count)
        self.assertEqual(basic, fixed, "已满批次不再加点")
        finer = calibration.build_node_clusters(stations, [], extra_points=1)
        self.assertLessEqual(len(finer["unique_points"]), base_count + 1)
        self.assertEqual(finer["wind_cap_gw"], basic["wind_cap_gw"])
        self.assertEqual(finer["base_point_count"], base_count)
        cells = finer["node_clusters"]["qh"]["wind_onshore"]
        self.assertEqual(len(cells), 2)
        self.assertAlmostEqual(sum(cell[3] for cell in cells), sum(r["capacity_kw"] for r in stations) / 1000)
        for node in finer["node_clusters"].values():
            self.assertIn(node["load_key"], finer["unique_points"])
            for key, *_ in node["load_clusters"]:
                self.assertIn(key, finer["unique_points"])
            for key, *_ in node["wind_onshore"]:
                self.assertIn(key, finer["unique_points"])

    def test_multi_city_load_weighting_in_available_series(self):
        bundle = calibration.build_node_clusters([], [])
        sd_load = bundle["node_clusters"]["sd"]["load_clusters"]
        self.assertGreaterEqual(len(sd_load), 3)
        times = ["2026-07-15T12:00", "2026-07-15T13:00"]
        pts = {}
        for k, (la, lo) in bundle["unique_points"].items():
            # 内陆更热、沿海更凉：济南与青岛形成明显温差
            t_val = round(38.0 - max(0.0, lo - 117.0) * 2.0, 3)
            pts[k] = {
                "elevation": 30.0,
                "t2m": [t_val, t_val],
                "w10": [3.0, 3.0],
                "w100": [5.0, 5.0],
                "ghi": [600.0, 600.0],
                "sp": [1010.0, 1010.0],
                "rh": [65.0, 65.0],
            }
        avail = calibration.compute_node_available_series(bundle, {"timestamps": times, "points": pts})
        exp_sd_t = sum(pts[k]["t2m"][0] * w for k, _, _, w in sd_load) / sum(w for _, _, _, w in sd_load)
        self.assertAlmostEqual(float(avail["node_temps_c"]["sd"][0]), exp_sd_t, places=4)
        self.assertNotAlmostEqual(float(avail["node_temps_c"]["sd"][0]), pts[bundle["node_clusters"]["sd"]["load_key"]]["t2m"][0], places=1)

    def test_fetch_uses_exact_instant_and_keeps_partial_hub_wind(self):
        fields = dict(time=["2026-12-25T16:00Z", "2026-12-26T01:00"], temperature_2m=[10, 11],
                      wind_speed_10m=[5.0, 6.0], wind_speed_100m=[7.0, None], shortwave_radiation=[0, 0])
        data = [{"hourly": fields}, {"hourly": {**fields, "time": _hours(2, -1)}},
                {"hourly": {**fields, "wind_speed_10m": [None, 2]}}]
        client = Mock(get=AsyncMock(return_value=Mock(status_code=200, json=lambda: data)))
        with patch.object(site_forecast, "_http_client", return_value=client):
            ts, pts = asyncio.run(forecast._fetch_chunk_forecast(
                [("有效", 30, 120), ("缺尾部", 31, 120), ("缺风速", 32, 120)], "ifs", 2,
                "2026-12-26T00", asyncio.Semaphore(1),
            ))
        self.assertEqual(ts, _hours(2))
        self.assertEqual(list(pts), ["有效"])
        self.assertEqual(pts["有效"]["w100"], [7.0, None])

    def test_weather_scalar_can_stand_alone_and_stale_frames_are_rejected(self):
        status = {"key": "测试", "run_time": _hours(1)[0], "times": _hours(1), "expected_times": _hours(1),
                  "field_times": {"wind": [], "temperature": _hours(1)}}
        with (
            patch.dict(panorama._WEATHER_MEM_CACHE, clear=True),
            patch.object(panorama.forecast_cache, "read_status", return_value=status),
            patch.object(panorama.forecast_cache, "read_cached_native", return_value={
                "arrays": {"temperature": np.ones((721, 1440))},
            }),
        ):
            self.assertFalse(panorama.get_panorama_weather("ifs", "wind", _hours(1)[0])["available"])
            self.assertFalse(panorama.get_panorama_weather("ifs", "temperature", _hours(1, 2)[0])["available"])
            temp = panorama.get_panorama_weather("ifs", "temperature", _hours(1, 1)[0])
            self.assertTrue(temp["available"])
            self.assertEqual(temp["scalar"][0], 1)
            self.assertIsNone(temp["u"])

    def test_missing_wind_and_pressure_fall_back_at_each_hour(self):
        v10 = np.array([5.0, 6.0])
        result = physics.wind_cf_100m_vec(np.array([7.0, np.nan]), v10, elevation_m=2200,
                                         surface_pressure_hpa=np.array([780.0, np.nan]))
        derived = physics.wind_cf_100m_vec(None, v10, elevation_m=2200)
        self.assertGreater(result[1], 0)
        self.assertAlmostEqual(result[1], derived[1])
        self.assertNotAlmostEqual(result[0], derived[0])

    def test_quarter_requires_complete_chronological_window(self):
        start, end = "2026-12-26", "2026-12-27"
        hours = _hours(26, -1)
        self.assertEqual(calibration._complete_window_mask(hours, start, end).sum(), 24)
        self.assertIsNone(calibration._complete_window_mask(hours[2:], start, end))
        hours[3] = hours[2]
        self.assertIsNone(calibration._complete_window_mask(hours, start, end))

    def test_recently_copied_cache_is_not_a_new_forecast(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(forecast._CLUSTER_CACHE, stamp="新"):
            path = Path(temp) / "cache.json"
            now = time.time()
            refs = forecast._history_for([], datetime.now(CST))
            payload = {"national": {}, "catalog_version": "新",
                       "limit_version": forecast.CORRIDOR_VERSION + "//" + forecast.corridor_history.version(refs)}
            def load(age):
                payload["generated_at"] = datetime.fromtimestamp(now - age, CST).isoformat()
                path.write_text(json.dumps({
                    "engine_version": forecast._ENGINE_VERSION, "saved_at": now,
                    "extra_points": forecast.get_settings().grid_extra_weather_points, "payload": payload,
                }))
                return forecast._load_disk_cache(72, "ifs")
            with patch.object(forecast, "_disk_cache_path", return_value=path):
                self.assertIsNotNone(load(30))
                self.assertIsNone(load(7 * 3600))
                self.assertIsNone(load(-7200))
                payload["catalog_version"] = "旧"
                self.assertIsNone(load(30))
                with patch.dict(forecast._CLUSTER_CACHE, stamp=None), patch.object(
                    forecast, "_get_live_clusters", side_effect=lambda: forecast._CLUSTER_CACHE.update(stamp="新"),
                ) as reload:
                    self.assertIsNone(load(30))
                    reload.assert_called_once()


class PriceAndVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(verification, "get_settings", return_value=Mock(data_dir=self.root)))
        self.enterContext(patch.object(price_store, "ROOT", self.root / "price"))
        self.enterContext(patch.dict(price_forecast._FORECAST_CACHE, clear=True))
        self.disp = _make_sample_dispatch("ifs")
        self.enterContext(patch.object(forecast, "grid_dispatch_forecast", new=AsyncMock(return_value=self.disp)))
        self.enterContext(patch.object(price_forecast, "_tomorrow_cst", return_value=DAY))

    def predict(self, **kwargs):
        return asyncio.run(price_forecast.get_spot_price_forecast(
            area_code=AREA, model="ifs", data_dir=self.root, **kwargs,
        ))

    def test_panorama_sync_uses_one_snapshot_and_keeps_price_cache_separate(self):
        with patch.object(price_forecast, "load_historical_hourly_da", return_value={}) as history:
            pair = self.predict(include_dispatch=True)
            self.assertEqual(forecast.grid_dispatch_forecast.await_count, 1)
            self.assertIs(pair["dispatch"], self.disp)
            self.assertEqual(pair["forecast"]["dispatch_generated_at"], self.disp["generated_at"])
            normal = self.predict()
            self.assertIs(normal, pair["forecast"])
            self.assertNotIn("dispatch", normal)
            self.assertIs(self.predict(include_dispatch=True)["forecast"], normal)
            history.assert_called_once()
            # 模型预热完成后，电价缓存不可与新一批调度拼接。
            updated = dict(self.disp, generated_at="2026-12-26T08:01:00+08:00")
            forecast.grid_dispatch_forecast.return_value = updated
            next_pair = self.predict(include_dispatch=True)
            self.assertIs(next_pair["dispatch"], updated)
            self.assertEqual(next_pair["forecast"]["dispatch_generated_at"], updated["generated_at"])
            self.assertEqual(history.call_count, 2)

    def test_same_timestamp_does_not_hide_new_ensemble_member(self):
        members = {m: _make_sample_dispatch(m) for m in ("ifs", "gfs", "aifs")}
        with patch.object(price_forecast, "load_historical_hourly_da", return_value={}):
            forecast.grid_dispatch_forecast.return_value = price_forecast.blend_dispatch_payloads(members)
            first = asyncio.run(price_forecast.get_spot_price_forecast(model="ensemble", data_dir=self.root))
            members["grapes"] = _make_sample_dispatch("grapes")
            forecast.grid_dispatch_forecast.return_value = price_forecast.blend_dispatch_payloads(members)
            pair = asyncio.run(price_forecast.get_spot_price_forecast(
                model="ensemble", data_dir=self.root, include_dispatch=True,
            ))
        self.assertEqual(first["dispatch_generated_at"], pair["dispatch"]["generated_at"])
        self.assertEqual(first["ensemble_meta"]["model_count"], 3)
        self.assertEqual(pair["forecast"]["ensemble_meta"]["model_count"], 4)
        self.assertEqual(pair["forecast"]["ensemble_meta"], pair["dispatch"]["ensemble_meta"])

    def test_forecast_api_only_returns_dispatch_on_demand(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.price.api import router

        app = FastAPI()
        app.include_router(router)
        url = f"/api/price/forecast?model=ifs&date={DAY}&area_code={AREA}"
        with TestClient(app) as client, patch.object(price_forecast, "load_historical_hourly_da", return_value={}):
            normal = client.get(url)
            sync = client.get(url + "&include_dispatch=true")
        self.assertEqual(normal.status_code, 200)
        self.assertEqual(sync.status_code, 200)
        self.assertEqual(normal.headers["cache-control"], "public, max-age=120")
        self.assertEqual(sync.headers["cache-control"], "no-store")
        self.assertEqual(sync.json()["forecast"], normal.json())
        self.assertEqual(sync.json()["dispatch"]["generated_at"], normal.json()["dispatch_generated_at"])

    def test_no_market_history_publishes_neither_prices_nor_revenue(self):
        with (
            patch.object(price_forecast, "load_historical_hourly_da", return_value={
                AREA: {DAY: np.full(24, 300.0), "2026-12-25": np.full(24, np.nan)},
            }),
            patch.object(price_forecast, "build_tomorrow_storage_plan") as plan,
        ):
            result = self.predict()
        item = result["selected"]
        self.assertFalse(item["price_available"])
        self.assertIsNone(item["summary"])
        self.assertEqual(item["hourly"], [])
        self.assertNotIn("multi_day", item)
        self.assertEqual(item["storage_plan"]["recommended_mode"], "hold")
        self.assertIsNone(item["storage_plan"]["one_cycle"])
        self.assertIsNone(result["national_highlights"]["top_arbitrage_province"])
        plan.assert_not_called()

    def test_explicit_date_and_complete_hours_required(self):
        with self.assertRaisesRegex(ValueError, "2026-12-28"):
            self.predict(target_date="2026-12-28")
        by_date = self.disp["spot_signals"][AREA]["by_date"]
        by_date[DAY][-1]["hour"] = 0
        with self.assertRaisesRegex(ValueError, "完整"):
            self.predict()

    def test_cache_separates_actual_fallbacks_and_engine_versions(self):
        with patch.object(price_forecast, "load_historical_hourly_da", return_value={}):
            self.assertEqual(self.predict()["model"], "ifs")
            self.disp["model"] = "gfs"
            self.assertEqual(self.predict()["model"], "gfs")
            self.disp["engine_version"] = "新版本"
            self.assertEqual(self.predict()["dispatch_engine_version"], "新版本")

    def test_archive_does_not_mutate_cached_market_rows(self):
        with patch.object(price_forecast, "load_historical_hourly_da", return_value={
            AREA: {"2026-12-25": np.linspace(100, 350, 24)},
        }):
            out = price_forecast.attach_price_forecasts_to_dispatch(self.disp, data_dir=self.root)
        self.assertIn("price_p50", out["spot_signals"][AREA]["by_date"][DAY][0])
        self.assertNotIn("price_p50", self.disp["spot_signals"][AREA]["by_date"][DAY][0])

    def test_morning_cutoff_is_inclusive_to_the_second(self):
        def archive(at):
            return verification.archive_dispatch_payload(self.disp, data_dir=self.root, archived_at=at)

        self.assertEqual(archive(ORIGIN + timedelta(hours=7)), 2)
        self.assertEqual(archive(ORIGIN + timedelta(hours=8)), 2)
        self.assertEqual(archive(ORIGIN + timedelta(hours=8, seconds=1)), 0)
        self.assertEqual(archive(ORIGIN + timedelta(hours=23)), 0)
        self.assertEqual(archive(ORIGIN + timedelta(hours=24)), 0)
        with verification._db(self.root) as c:
            row = c.execute("SELECT issued_at, lead_hours FROM d1_snapshots WHERE area_code=?", (AREA,)).fetchone()
            self.assertEqual(row["issued_at"], _hours(1, 8)[0])
            self.assertEqual(row["lead_hours"], 16)
            c.execute("UPDATE d1_snapshots SET issued_at='2026-12-26T08:10:00+08:00' WHERE area_code=?", (AREA,))
        hist = verification.load_historical_snapshots(before_date="2026-12-28", data_dir=self.root)
        self.assertNotIn(AREA, hist)
        self.assertEqual(len(hist), 1)

    def test_missing_or_repeated_hour_is_not_a_daily_snapshot(self):
        rows = self.disp["spot_signals"][AREA]["by_date"][DAY]
        rows[-1] = rows[0]
        written = verification.archive_dispatch_payload(self.disp, data_dir=self.root, archived_at=ORIGIN)
        self.assertEqual(written, 1)
        hist = verification.load_historical_snapshots(before_date="2026-12-28", data_dir=self.root)
        self.assertNotIn(AREA, hist)

    def test_history_and_engine_are_isolated(self):
        self.disp["spot_signals"][AREA]["by_date"][DAY][0]["price_stress_spread"] = 0.1234
        for model in ("ifs", "ensemble"):
            self.disp["model"] = model
            verification.archive_dispatch_payload(self.disp, data_dir=self.root, archived_at=ORIGIN)
        def snapshots(model, version):
            return verification.load_historical_snapshots(
                before_date="2026-12-28", data_dir=self.root, model=model, engine_version=version,
            )
        self.assertFalse(snapshots("ifs", "不同版本"))
        self.assertFalse(snapshots("gfs", self.disp["engine_version"]))
        rows = snapshots("ifs", self.disp["engine_version"])[AREA][DAY]
        self.assertAlmostEqual(rows[0]["price_stress_spread"], 0.1234)
        self.assertTrue(metrics.complete_physical_day(rows))
        self.assertFalse(metrics.complete_physical_day(rows[:-1]))
        for bad in (None, float("nan"), float("inf"), "0"):
            rows[10]["net_load_gw"] = bad
            self.assertFalse(metrics.complete_physical_day(rows))
            with self.assertRaisesRegex(ValueError, "完整"):
                price_forecast._extract_phys_24(rows)

    def test_missing_quarter_does_not_extend_the_following_price(self):
        price_store.initialize()
        for delete in (False, True):
            rows = [
                dict(slot_end=t, raw_time="", day_ahead=float(t) if t != 30 else None, real_time=0.0)
                for t in range(15, 1441, 15) if not (delete and t == 30)
            ]
            price_store.save_curve(AREA, DAY, rows, price_store.now())
            hourly = verification._load_hourly_da_prices(DAY)[AREA]
            self.assertNotIn(0, hourly)
            self.assertEqual(hourly[1], 97.5)
            self.assertNotIn(AREA, price_forecast.load_historical_hourly_da())
        slots = [
            dict(slot_end=t, day_ahead=p, real_time=0, fetched_at="") for t, p in ((5, 50), (10, None), (15, 90))
        ]
        da, rt, _ = arbitrage._resample_day_to_96(slots)
        self.assertIsNone(da[0])
        self.assertEqual(rt[0], 0.0)

    def test_common_samples_do_not_reward_missing_price_or_penalize_absent_model(self):
        verification.initialize(self.root)
        with verification._db(self.root) as c:
            for delta in range(1, 9):
                day = ORIGIN - timedelta(days=delta)
                for m, corr, valid in (("ifs", 0.0, 24), ("gfs", 0.0, 24), ("aifs", 1.0, 18)):
                    c.execute(
                        "INSERT INTO d1_snapshots VALUES (?, ?, ?, '江苏', '华东', ?, '测试版', 16, '[]')",
                        (day.date().isoformat(), m, AREA, (day - timedelta(hours=16)).isoformat()),
                    )
                    c.execute(
                        """INSERT INTO d1_daily_scores
                        (target_date, model, area_code, area_name, region, lead_hours, valid_hours,
                         r_net_load, arb_capture_pct, price_mae, scored_at)
                        VALUES (?, ?, ?, '江苏', '华东', 16, ?, ?, 0, ?, ?)""",
                        (day.date().isoformat(), m, AREA, valid, corr, 130.0 if m == "ifs" else None, day.isoformat()),
                    )
        info = verification.compute_ensemble_weights(before_date="2026-12-26", data_dir=self.root)
        new = verification.compute_ensemble_weights(
            before_date="2026-12-26", engine_version="新版本", data_dir=self.root,
        )
        self.assertEqual(new["evaluated_days"], 0)
        self.assertEqual(new["weights"], verification._PRIOR_MODEL_WEIGHTS)
        self.assertEqual(info["model_scores"]["ifs"]["skill_score"], 0.0)
        self.assertEqual(info["model_scores"]["gfs"]["skill_score"], 0.0)
        self.assertEqual(info["weights"]["aifs"], verification._PRIOR_MODEL_WEIGHTS["aifs"])
        self.assertEqual(info["weights"]["grapes"], verification._PRIOR_MODEL_WEIGHTS["grapes"])
        self.assertAlmostEqual(sum(info["weights"].values()), 1.0)

    def test_small_storage_and_within_hour_transitions(self):
        charges = [0.025, 0] + [0] * 94
        discharges = [0, 0.02] + [0] * 94
        with patch.object(price_forecast.vpp_optimize, "solve", return_value=(charges, discharges)):
            plan = price_forecast.build_tomorrow_storage_plan(
                [{"p10": 0, "p50": 1, "p90": 2}] * 24, power_mw=0.1, capacity_mwh=0.2,
            )
        self.assertEqual(plan["recommended_mode"], "hold")
        self.assertEqual(plan["one_cycle"]["charge_windows"][0]["end"], "00:15")
        self.assertEqual(plan["one_cycle"]["discharge_windows"][0]["start"], "00:15")
        self.assertEqual(plan["one_cycle"]["hourly_action"][0]["action"], "mixed")

    def test_capacity_scaling_and_invalid_price_quantiles(self):
        rows = [{"hour": h, "p10": p - 50, "p50": p, "p90": p + 50}
                for h, p in enumerate([80] * 12 + [450] * 12)]
        normalized = []
        for size in (1.0, 0.001):
            plan = price_forecast.build_tomorrow_storage_plan(rows, power_mw=size * 10, capacity_mwh=size * 20)
            normalized.append(plan["one_cycle"]["net_per_mwh"])
        self.assertAlmostEqual(*normalized, places=1)
        with self.assertRaisesRegex(ValueError, "完整电价"):
            price_forecast.build_tomorrow_storage_plan(rows[::-1])
        rows[2]["p10"] = 90
        with self.assertRaisesRegex(ValueError, "分位数"):
            price_forecast.build_tomorrow_storage_plan(rows)

    def test_pressure_filter_can_choose_single_cycle_or_hold(self):
        one = {"net_per_mwh": 90, "net_revenue_yuan": 1800, "conservative_yuan": 300}
        two = {"net_per_mwh": 110, "net_revenue_yuan": 2200, "conservative_yuan": -500}
        self.assertEqual(price_forecast.select_storage_mode(one, two), "two_cycle")
        self.assertEqual(price_forecast.select_storage_mode(one, two, stress=True), "one_cycle")
        one["conservative_yuan"] = 0
        self.assertEqual(price_forecast.select_storage_mode(one, two, stress=True), "hold")
        self.assertEqual(price_forecast.select_storage_mode(one, two), "two_cycle")
