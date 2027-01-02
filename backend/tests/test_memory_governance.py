"""后端内存治理（P0-1 / P0-2 / P0-3 / P1-1）单元测试。"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np

from app import ensemble_china, runtime, satellite_service, site_forecast, tile_cache
from app.config import Settings
from app.grid import forecast as grid_forecast
from app.grid import price_forecast
from app.open_api import service as open_api_service
from app.open_api import tiles as open_api_tiles
from app.price import arbitrage, store as price_store

CST = timezone(timedelta(hours=8))


class EnsemblePointLayoutTests(unittest.TestCase):
    def _build_sample_arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        rng = np.random.default_rng(20270102)
        shape = (ensemble_china.N_MEMBERS, ensemble_china.N_LAT, ensemble_china.N_LON)
        t2m = rng.uniform(-20.0, 40.0, size=shape).astype(np.float16)
        w100 = rng.uniform(0.0, 28.0, size=shape).astype(np.float16)
        ssrd = rng.uniform(0.0, 25.0, size=shape).astype(np.float16)
        tp = rng.uniform(0.0, 40.0, size=shape).astype(np.float16)
        return t2m, w100, ssrd, tp

    def test_v2_and_legacy_v1_sample_match_bilinear_reference_bit_for_bit(self) -> None:
        t2m, w100, ssrd, tp = self._build_sample_arrays()
        v2_cube = ensemble_china._pack_point_cube(t2m, w100, ssrd, tp)
        self.assertEqual(
            v2_cube.shape,
            (ensemble_china.N_LAT, ensemble_china.N_LON, len(ensemble_china.VAR_ORDER), ensemble_china.N_MEMBERS),
        )
        self.assertEqual(v2_cube.dtype, np.float16)
        self.assertTrue(v2_cube.flags["C_CONTIGUOUS"])

        v1_cube = np.stack([t2m, w100, ssrd, tp], axis=0)
        req_vars = ["temperature_2m", "wind_speed_100m", "shortwave_radiation", "precipitation"]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = Path(tmp) / "step_003_v2.npy"
            v1_path = Path(tmp) / "step_003_v1.npy"
            ensemble_china._save_npy_atomic(v2_path, v2_cube)
            np.save(v1_path, v1_cube)

            test_coords = [
                (39.9042, 116.4074),  # 北京（非格心）
                (31.2304, 121.4737),  # 上海
                (55.0, 70.0),         # 西北角边界
                (15.0, 138.0),        # 东南角边界
                (35.0, 104.0),        # 精确格心
            ]
            with mock.patch.object(ensemble_china.np, "load", side_effect=AssertionError("should not mmap")):
                for lat, lon in test_coords:
                    s_v2 = ensemble_china._sample_npy_file(v2_path, lat, lon, req_vars)
                    s_v1 = ensemble_china._sample_npy_file(v1_path, lat, lon, req_vars)
                    ref_map = {
                        "temperature_2m": ensemble_china._bilinear_sample(t2m, lat, lon),
                        "wind_speed_100m": ensemble_china._bilinear_sample(w100, lat, lon),
                        "shortwave_radiation": ensemble_china._bilinear_sample(ssrd, lat, lon),
                        "precipitation": ensemble_china._bilinear_sample(tp, lat, lon),
                    }
                    for var in req_vars:
                        np.testing.assert_array_equal(s_v2[var], ref_map[var])
                        np.testing.assert_array_equal(s_v1[var], ref_map[var])

    def test_query_point_ensemble_identical_across_v2_and_legacy_v1_and_invokes_fadvise(self) -> None:
        t2m, w100, ssrd, tp = self._build_sample_arrays()
        t2m_s3 = (t2m.astype(np.float32) + 1.5).astype(np.float16)
        w100_s3 = (w100.astype(np.float32) + 0.8).astype(np.float16)
        ssrd_s3 = (ssrd.astype(np.float32) + 2.4).astype(np.float16)
        tp_s3 = (tp.astype(np.float32) + 1.2).astype(np.float16)

        with tempfile.TemporaryDirectory() as tmp_v2, tempfile.TemporaryDirectory() as tmp_v1:
            for root_str, is_v2 in ((tmp_v2, True), (tmp_v1, False)):
                root = Path(root_str)
                run_dir = root / "20270102_00z"
                run_dir.mkdir(parents=True)
                (root / "status.json").write_text(json.dumps({"active_run": "20270102_00z", "ready_steps": 2}), encoding="utf-8")
                if is_v2:
                    ensemble_china._save_npy_atomic(run_dir / "step_000.npy", ensemble_china._pack_point_cube(t2m, w100, ssrd, tp))
                    ensemble_china._save_npy_atomic(run_dir / "step_003.npy", ensemble_china._pack_point_cube(t2m_s3, w100_s3, ssrd_s3, tp_s3))
                else:
                    np.save(run_dir / "step_000.npy", np.stack([t2m, w100, ssrd, tp], axis=0))
                    np.save(run_dir / "step_003.npy", np.stack([t2m_s3, w100_s3, ssrd_s3, tp_s3], axis=0))

            advices: list[str] = []
            orig_fadvise = ensemble_china._fadvise_safe

            def spy_fadvise(fd: int, advice_name: str) -> None:
                advices.append(advice_name)
                orig_fadvise(fd, advice_name)

            with mock.patch.object(ensemble_china, "_fadvise_safe", side_effect=spy_fadvise):
                with mock.patch.object(ensemble_china, "_root_dir", return_value=Path(tmp_v2)):
                    res_v2 = ensemble_china.query_point_ensemble(latitude=32.06, longitude=118.80, forecast_days=1)
                with mock.patch.object(ensemble_china, "_root_dir", return_value=Path(tmp_v1)):
                    res_v1 = ensemble_china.query_point_ensemble(latitude=32.06, longitude=118.80, forecast_days=1)

            self.assertEqual(res_v2, res_v1)
            self.assertIn("POSIX_FADV_RANDOM", advices)
            self.assertIn("POSIX_FADV_DONTNEED", advices)
            self.assertEqual(advices.count("POSIX_FADV_RANDOM"), 4)
            self.assertEqual(advices.count("POSIX_FADV_DONTNEED"), 4)

    def test_legacy_npz_migration_writes_v2_point_layout(self) -> None:
        t2m, w100, ssrd, tp = self._build_sample_arrays()
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "step_006.npy"
            legacy_npz = out_file.with_suffix(".npz")
            np.savez(
                legacy_npz,
                temperature_2m=t2m,
                wind_speed_100m=w100,
                ssrd_mj=ssrd,
                tp_mm=tp,
            )
            ok = asyncio.run(ensemble_china._sync_one_step(mock.MagicMock(), "20270102", "00z", 6, out_file))
            self.assertTrue(ok)
            self.assertTrue(out_file.exists())
            self.assertFalse(legacy_npz.exists())
            migrated = np.load(out_file, mmap_mode="r")
            self.assertEqual(
                migrated.shape,
                (ensemble_china.N_LAT, ensemble_china.N_LON, len(ensemble_china.VAR_ORDER), ensemble_china.N_MEMBERS),
            )


class RuntimeAndOutlookSplitTests(unittest.TestCase):
    def test_web_and_worker_task_registration_and_sequential_warmup(self) -> None:
        web_recorded: list[tuple[str, bool, float, object]] = []
        worker_recorded: list[tuple[str, bool, float]] = []

        class WebSup:
            def start(self, name, factory, *, oneshot=False, initial_delay=0.0):
                web_recorded.append((name, oneshot, initial_delay, factory))

        class WorkerSup:
            def start(self, name, factory, *, oneshot=False, initial_delay=0.0):
                worker_recorded.append((name, oneshot, initial_delay))

        call_order: list[str] = []
        with (
            mock.patch("app.province_stats.shapes", side_effect=lambda: call_order.append("shapes")),
            mock.patch("app.vpp.service.warm_readonly_caches", side_effect=RuntimeError("boom")),
            mock.patch("app.price.arbitrage.warm_readonly_caches", side_effect=lambda: call_order.append("price")),
            mock.patch("app.site_forecast.list_stations", side_effect=lambda: call_order.append("stations")),
            mock.patch("app.stations.distributed_pv.build_county_ledger", side_effect=lambda: call_order.append("county_ledger")),
            mock.patch.object(runtime, "trim_process_memory", side_effect=lambda: call_order.append("trim")),
        ):
            runtime.start_web_tasks(WebSup())
            web_names = [item[0] for item in web_recorded]
            self.assertIn("web_warm", web_names)
            self.assertIn("web_memory_trim", web_names)
            self.assertIn("warnings_sync", web_names)
            self.assertIn("open_api_warmup", web_names)
            self.assertNotIn("power_outlook", web_names)
            for old_name in ("shapes_warm", "vpp_warm", "price_warm", "catalog_warm"):
                self.assertNotIn(old_name, web_names)

            # 验证串行预热顺序执行且每步结束后调用 trim_process_memory（单步失败不中断后续步骤）
            warm_factory = next(f for n, _o, _d, f in web_recorded if n == "web_warm")
            asyncio.run(warm_factory())

        self.assertEqual(
            call_order,
            ["shapes", "trim", "trim", "price", "trim", "stations", "trim", "county_ledger", "trim"],
        )

        with mock.patch("app.config.get_settings", return_value=Settings(grid_limits_url="", grid_history_url="", grid_sources_enabled=False)):
            runtime.start_worker_tasks(WorkerSup())
        worker_map = {n: d for n, _o, d in worker_recorded}
        self.assertIn("power_outlook", worker_map)
        self.assertGreater(worker_map["power_outlook"], 0.0)

    def test_web_role_power_outlook_hot_reloads_disk_snapshot_without_computing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            web_settings = Settings(data_dir=root, role="web")
            fake_stations = [{"id": f"s-{i}", "capacity_kw": 1000.0} for i in range(10)]
            disk_path = root / "power_outlook_grid_24h.json"

            def write_snapshot(tag: str, mtime_offset: float) -> None:
                payload = {
                    "saved_at": time.time(),
                    "physics_engine": site_forecast._PHYSICS_ENGINE_VERSION,
                    "catalog_count": len(fake_stations),
                    "result": {"generated_at": tag, "totals": {"current_kw": 100.0}},
                    "county_forecasts": {"110101": {"current_kw": 12.5, "peak_kw": 25.0, "tag": tag}},
                }
                disk_path.write_text(json.dumps(payload), encoding="utf-8")
                ts = time.time() + mtime_offset
                os.utime(disk_path, (ts, ts))

            write_snapshot("v1", -10.0)

            with (
                mock.patch.object(site_forecast, "get_settings", return_value=web_settings),
                mock.patch.object(site_forecast, "_all_stations", return_value=fake_stations),
                mock.patch.dict(site_forecast._POWER_OUTLOOK_CACHE, clear=True),
                mock.patch.dict(site_forecast._COUNTY_FORECAST_CACHE, clear=True),
                mock.patch.dict(site_forecast._OUTLOOK_DISK_MTIME, clear=True),
                mock.patch.object(site_forecast, "_compute_power_outlook", side_effect=AssertionError("web must not compute")),
            ):
                r1 = asyncio.run(site_forecast.power_outlook(hours=24))
                self.assertEqual(r1["generated_at"], "v1")
                self.assertEqual(site_forecast.cached_county_forecasts(24)["110101"]["tag"], "v1")

                # 模拟 worker 写出更新的快照：web 端通过 mtime 自动热重载且不触发计算
                write_snapshot("v2", 10.0)
                r2 = asyncio.run(site_forecast.power_outlook(hours=24))
                self.assertEqual(r2["generated_at"], "v2")
                self.assertEqual(site_forecast.cached_county_forecasts(24)["110101"]["tag"], "v2")

                # 仅调用 cached_county_forecasts 也能感知 worker 新落盘
                write_snapshot("v3", 30.0)
                self.assertEqual(site_forecast.cached_county_forecasts(24)["110101"]["tag"], "v3")

    def test_open_api_warmup_loop_no_longer_triggers_power_outlook(self) -> None:
        import inspect

        src = inspect.getsource(open_api_service.open_api_warmup_loop)
        self.assertNotIn("power_outlook", src)


class BoundedCachesAndWebClusterTests(unittest.TestCase):
    def test_arbitrage_unit_cache_is_compact_and_detail_computes_96_slot_curve(self) -> None:
        self.assertEqual(arbitrage._solve_day_unit.cache_info().maxsize, 4096)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slots = [
                {
                    "slot_end": (i + 1) * 15,
                    "raw_time": f"{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}",
                    "day_ahead": 80.0 if 40 <= i < 56 else (520.0 if 68 <= i < 84 else 240.0),
                    "real_time": None,
                }
                for i in range(96)
            ]
            with mock.patch.object(price_store, "ROOT", root / "price"):
                price_store.initialize()
                price_store.save_curve("370000000000", "2027-01-01", slots, "2027-01-01T00:00:00+00:00")
                arbitrage._curves_cache.update({"stamp": None, "data": None})
                arbitrage._curves_meta.update({"identity": None, "last_rev": 0, "digests": {}})
                arbitrage._rank_cache.clear()
                arbitrage._detail_cache.clear()
                arbitrage._solve_day_unit.cache_clear()

                sig = arbitrage.day_curve_digest("370000000000", "2027-01-01")
                unit = arbitrage._solve_day_unit(sig, "370000000000", "2027-01-01", 2.0, 0.85, 1.0, 50.0)
                self.assertIsNotNone(unit)
                for forbidden in ("da_charge", "da_discharge", "rt_charge", "rt_discharge"):
                    self.assertNotIn(forbidden, unit)

                detail = arbitrage.storage_detail(area_code="370000000000", days=7)
                dd = detail["day_detail"]
                self.assertIsNotNone(dd)
                self.assertEqual(len(dd["charge"]), 96)
                self.assertEqual(len(dd["discharge"]), 96)
                self.assertEqual(len(dd["soc"]), 96)
                self.assertGreater(dd["profit"], 0.0)

    def test_cache_defaults_and_satellite_byte_budget(self) -> None:
        self.assertIsInstance(price_forecast._FORECAST_CACHE, OrderedDict)
        self.assertEqual(price_forecast._FORECAST_CACHE_MAX, 8)
        self.assertEqual(tile_cache._BLOCK_CACHE_LIMIT, 48 * 1024 * 1024)
        self.assertEqual(open_api_tiles._FIELD_CACHE_LIMIT, 32 * 1024 * 1024)
        self.assertEqual(satellite_service.LOCAL_CACHE_SIZE, 64)
        self.assertEqual(satellite_service.LOCAL_CACHE_MAX_BYTES, 16 * 1024 * 1024)

        with (
            mock.patch.dict(satellite_service._LOCAL_CACHE, clear=True),
            mock.patch.object(satellite_service, "LOCAL_CACHE_SIZE", 10),
            mock.patch.object(satellite_service, "LOCAL_CACHE_MAX_BYTES", 2500),
        ):
            satellite_service._remember_local(("s1", "truecolor"), "20270102000000", b"a" * 1000)
            satellite_service._remember_local(("s2", "truecolor"), "20270102000000", b"b" * 1000)
            satellite_service._remember_local(("s3", "truecolor"), "20270102000000", b"c" * 1000)
            self.assertNotIn(("s1", "truecolor"), satellite_service._LOCAL_CACHE)
            self.assertIn(("s2", "truecolor"), satellite_service._LOCAL_CACHE)
            self.assertIn(("s3", "truecolor"), satellite_service._LOCAL_CACHE)

    def test_web_role_grid_load_disk_cache_validates_stamp_without_building_clusters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_path = root / "grid_dispatch_72h_ifs.json"
            now = time.time()
            web_settings = Settings(data_dir=root, role="web")
            refs = grid_forecast._history_for([], datetime.now(CST))
            limit_ver = grid_forecast.CORRIDOR_VERSION + "//" + grid_forecast.corridor_history.version(refs)

            def write_disk(cat_ver: str) -> None:
                payload = {
                    "national": {"load_gw": 100.0},
                    "generated_at": datetime.fromtimestamp(now - 30, CST).isoformat(),
                    "catalog_version": cat_ver,
                    "limit_version": limit_ver,
                }
                cache_path.write_text(
                    json.dumps(
                        {
                            "engine_version": grid_forecast._ENGINE_VERSION,
                            "saved_at": now,
                            "extra_points": web_settings.grid_extra_weather_points,
                            "payload": payload,
                        }
                    ),
                    encoding="utf-8",
                )

            write_disk("cat-v1")
            with (
                mock.patch.object(grid_forecast, "get_settings", return_value=web_settings),
                mock.patch.object(grid_forecast, "_disk_cache_path", return_value=cache_path),
                mock.patch.dict(grid_forecast._CLUSTER_CACHE, {"stamp": None, "data": None}),
                mock.patch.object(grid_forecast, "_get_live_clusters", side_effect=AssertionError("web must not build clusters")),
                mock.patch.object(grid_forecast, "load_grid_catalog", return_value=([], [], "cat-v1", {})) as load_cat,
            ):
                loaded = grid_forecast._load_disk_cache(72, "ifs")
                self.assertIsNotNone(loaded)
                self.assertEqual(grid_forecast._CLUSTER_CACHE["stamp"], "cat-v1")
                self.assertIsNone(grid_forecast._CLUSTER_CACHE["data"])
                load_cat.assert_called_once()

                # 若 worker 跟随新台账写出 cat-v2，web 轻量刷新 stamp 后无缝接收
                write_disk("cat-v2")
                load_cat.return_value = ([], [], "cat-v2", {})
                loaded2 = grid_forecast._load_disk_cache(72, "ifs")
                self.assertIsNotNone(loaded2)
                self.assertEqual(grid_forecast._CLUSTER_CACHE["stamp"], "cat-v2")
                self.assertIsNone(grid_forecast._CLUSTER_CACHE["data"])


if __name__ == "__main__":
    unittest.main()
