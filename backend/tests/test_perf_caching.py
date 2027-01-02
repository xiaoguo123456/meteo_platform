"""新能源态势与电力全景图性能优化与缓存一致性回归测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import http_cache, site_forecast
from app.grid import catalog, forecast, panorama, price_forecast, verification
from app.main import app
from app.stations import store as stations_store


CST = timezone(timedelta(hours=8))


def _sample_dispatch(model: str, generated_at: str) -> dict:
    base = datetime(2026, 12, 26, 0, 0, tzinfo=CST)
    times = [(base + timedelta(hours=h)).isoformat(timespec="seconds") for h in range(48)]
    return {
        "model": model,
        "model_requested": model,
        "generated_at": generated_at,
        "engine_version": forecast._ENGINE_VERSION,
        "limit_version": "v1",
        "catalog_version": "cat-v1",
        "times": times,
        "national": {
            "summary": {
                "load_gwh": 100.0,
                "re_avail_gwh": 40.0,
                "re_actual_gwh": 38.0,
                "re_curtail_gwh": 2.0,
                "re_util_pct": 95.0,
                "peak_curtail_gw": 1.0,
            },
            "series": [
                {
                    "time": t,
                    "load_gw": 50.0,
                    "net_load_gw": 30.0,
                    "wind_avail_gw": 10.0,
                    "wind_actual_gw": 9.5,
                    "wind_curtail_gw": 0.5,
                    "solar_avail_gw": 10.0,
                    "solar_actual_gw": 10.0,
                    "solar_curtail_gw": 0.0,
                    "dpv_actual_gw": 3.0,
                    "re_avail_gw": 20.0,
                    "re_actual_gw": 19.5,
                    "re_curtail_gw": 0.5,
                    "conv_gw": 30.5,
                    "storage_chg_gw": 0.0,
                    "storage_dis_gw": 0.0,
                    "util_pct": 97.5,
                }
                for t in times
            ],
        },
        "regions": [],
        "nodes": [],
        "corridors": [],
        "alerts": [],
        "spot_signals": {},
    }


class NewStationsFeedPerfTests(unittest.TestCase):
    def test_new_feed_batches_candidate_backfill_and_invalidates_on_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "stations"
            with patch.object(stations_store, "ROOT", root):
                stations_store._initialized_paths.clear()
                stations_store._NEW_FEED_CACHE.clear()
                stations_store.initialize()

                ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with stations_store.db() as c:
                    c.execute(
                        """
                        INSERT INTO stations_master
                            (id, name, short_name, type, capacity_kw, latitude, longitude,
                             province, city, status, source, source_title, raw_excerpt,
                             created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'operating', 'news_grid', '', '', ?, ?)
                        """,
                        ("st-1", "测试风电场一期", "测试风电", "wind", 100000.0, 41.2, 111.5,
                         "内蒙古自治区", "呼和浩特市", ts, ts),
                    )
                    c.execute(
                        """
                        INSERT INTO station_candidates
                            (name, type, source, source_title, raw_excerpt, review_status, created_at)
                        VALUES (?, 'wind', 'news_grid', ?, ?, 'approved', ?)
                        """,
                        ("测试风电场一期", "旧标题", "旧摘录", ts),
                    )
                    c.execute(
                        """
                        INSERT INTO station_candidates
                            (name, type, source, source_title, raw_excerpt, review_status, created_at)
                        VALUES (?, 'wind', 'news_grid', ?, ?, 'auto_merged', ?)
                        """,
                        ("测试风电场一期", "最新公告标题", "最新摘录内容", ts),
                    )

                first = stations_store.list_new_stations_feed(days=30, limit=60)
                self.assertEqual(first["summary"]["total_synced_count"], 1)
                self.assertEqual(len(first["items"]), 1)
                self.assertEqual(first["items"][0]["source_title"], "最新公告标题")
                self.assertEqual(first["items"][0]["raw_excerpt"], "最新摘录内容")

                # 第二次命中缓存返回同一对象
                second = stations_store.list_new_stations_feed(days=30, limit=60)
                self.assertIs(second, first)

                # 写入新场站后自动失效缓存并反映新记录
                with stations_store.db() as c:
                    c.execute(
                        """
                        INSERT INTO stations_master
                            (id, name, short_name, type, capacity_kw, latitude, longitude,
                             province, city, status, source, source_title, raw_excerpt,
                             created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'operating', 'news_grid', '直接标题', '直接摘录', ?, ?)
                        """,
                        ("st-2", "测试光伏二期", "测试光伏", "solar", 50000.0, 36.1, 101.8,
                         "青海省", "西宁市", ts, ts),
                    )
                third = stations_store.list_new_stations_feed(days=30, limit=60)
                self.assertIsNot(third, first)
                self.assertEqual(third["summary"]["total_synced_count"], 2)
                self.assertEqual(len(third["items"]), 2)


class CatalogAndEnsembleCacheTests(unittest.TestCase):
    def test_load_grid_catalog_fast_path_reuses_cached_tuple(self) -> None:
        catalog.invalidate_catalog_cache()
        first = catalog.load_grid_catalog()
        second = catalog.load_grid_catalog()
        self.assertIs(second, first)
        catalog.invalidate_catalog_cache()
        third = catalog.load_grid_catalog()
        self.assertIsNot(third, first)
        self.assertEqual(third[2], first[2])

    def test_ensemble_dispatch_caches_blend_until_member_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_settings = Mock(data_dir=root, role="web", grid_extra_weather_points=0)
            ifs = _sample_dispatch("ifs", "2026-12-26T08:00:00+08:00")
            gfs = _sample_dispatch("gfs", "2026-12-26T08:00:00+08:00")
            base_map = {"ifs": ifs, "gfs": gfs}

            with (
                patch.object(forecast, "get_settings", return_value=fake_settings),
                patch.object(verification, "get_settings", return_value=fake_settings),
                patch.object(forecast, "cached_grid_dispatch", side_effect=lambda h, m: base_map.get(m)),
                patch.object(forecast, "_start_refresh") as start_refresh,
                patch.object(
                    price_forecast,
                    "blend_dispatch_payloads",
                    wraps=price_forecast.blend_dispatch_payloads,
                ) as blend_spy,
            ):
                forecast._ENSEMBLE_CACHE.clear()
                first = asyncio.run(forecast.grid_dispatch_ensemble(hours=72, trigger_missing=True))
                second = asyncio.run(forecast.grid_dispatch_ensemble(hours=72, trigger_missing=True))
                self.assertIs(second, first)
                self.assertEqual(blend_spy.call_count, 1)
                # METEO_ROLE=web 绝不在 Web 进程内启动后台抓取刷新
                start_refresh.assert_not_called()

                # 成员时间戳更新后应立刻重融合
                base_map["ifs"] = _sample_dispatch("ifs", "2026-12-26T08:15:00+08:00")
                third = asyncio.run(forecast.grid_dispatch_ensemble(hours=72, trigger_missing=True))
                self.assertIsNot(third, first)
                self.assertEqual(blend_spy.call_count, 2)

    def test_web_role_reloads_newer_worker_disk_cache_without_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_settings = Mock(data_dir=root, role="web", grid_extra_weather_points=0)
            disk_file = root / "dispatch_72h_ifs.json"
            now_ts = time.time()
            old_iso = datetime.fromtimestamp(now_ts - 1800, CST).isoformat(timespec="seconds")
            new_iso = datetime.fromtimestamp(now_ts - 60, CST).isoformat(timespec="seconds")
            old_payload = _sample_dispatch("ifs", old_iso)
            new_payload = _sample_dispatch("ifs", new_iso)

            def write_cache(payload: dict) -> None:
                disk_file.write_text(
                    json.dumps({
                        "engine_version": forecast._ENGINE_VERSION,
                        "extra_points": 0,
                        "saved_at": time.time(),
                        "payload": payload,
                    }),
                    encoding="utf-8",
                )

            with (
                patch.object(forecast, "get_settings", return_value=fake_settings),
                patch.object(forecast, "_disk_cache_path", return_value=disk_file),
                patch.object(forecast, "_current_limits", return_value=True),
                patch.dict(forecast._CLUSTER_CACHE, stamp="cat-v1"),
                patch.object(forecast, "_start_refresh") as start_refresh,
            ):
                forecast._DISPATCH_CACHE.clear()
                forecast._DISPATCH_DISK_MTIME.clear()
                forecast._ENSEMBLE_CACHE.clear()

                write_cache(old_payload)
                res1 = asyncio.run(forecast.grid_dispatch_forecast(hours=72, model="ifs"))
                self.assertEqual(res1["generated_at"], old_iso)
                start_refresh.assert_not_called()

                # 模拟独立 worker 容器写入更新的磁盘缓存（确保 mtime_ns 变化）
                time.sleep(0.02)
                write_cache(new_payload)
                res2 = asyncio.run(forecast.grid_dispatch_forecast(hours=72, model="ifs"))
                self.assertEqual(res2["generated_at"], new_iso)
                start_refresh.assert_not_called()


class PrecompressedHttpCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        http_cache.clear_http_response_cache()

    def test_compact_stations_and_etag_304(self) -> None:
        client = TestClient(app)
        r_full = client.get("/api/power-outlook/stations", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_full.status_code, 200)
        self.assertEqual(r_full.headers.get("content-encoding"), "gzip")
        self.assertIn("etag", r_full.headers)
        full_body = r_full.json()

        r_compact = client.get("/api/power-outlook/stations?format=compact", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_compact.status_code, 200)
        self.assertEqual(r_compact.headers.get("content-encoding"), "gzip")
        compact_body = r_compact.json()
        self.assertEqual(compact_body["format"], "compact")
        self.assertEqual(compact_body["station_count"], full_body["station_count"])
        self.assertEqual(len(compact_body["rows"]), len(full_body["stations"]))

        # 校验紧凑格式可无损解包回一致的站点基础字段
        provs = compact_body["provinces"]
        cities = compact_body["cities"]
        first_row = compact_body["rows"][0]
        first_full = full_body["stations"][0]
        self.assertEqual(first_row[0], first_full["id"])
        self.assertEqual(first_row[1], first_full["short_name"])
        self.assertEqual(provs[first_row[2]], first_full["province"])
        self.assertEqual(cities[first_row[3]], first_full["city"])
        self.assertEqual("wind" if first_row[4] == 0 else "solar", first_full["type"])

        # 原始字节体积应明显小于 full 格式
        raw_full = len(json.dumps(full_body, ensure_ascii=False, separators=(",", ":")).encode())
        raw_compact = len(json.dumps(compact_body, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertLess(raw_compact, raw_full * 0.55)

        # If-None-Match 命中 ETag 返回 304 Not Modified
        etag = r_compact.headers["etag"]
        r_304 = client.get(
            "/api/power-outlook/stations?format=compact",
            headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
        )
        self.assertEqual(r_304.status_code, 304)
        self.assertEqual(r_304.content, b"")

    def test_panorama_assets_and_shapes_precompressed(self) -> None:
        client = TestClient(app)
        for path in ("/api/grid/panorama-assets", "/api/provinces/shapes"):
            r1 = client.get(path, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.headers.get("content-encoding"), "gzip")
            self.assertIn("etag", r1.headers)
            data = r1.json()
            self.assertIsInstance(data, dict)

            r2 = client.get(path, headers={"Accept-Encoding": "gzip", "If-None-Match": r1.headers["etag"]})
            self.assertEqual(r2.status_code, 304)


class PriceVerificationAndCatalogPerfTests(unittest.TestCase):
    def test_price_intraday_rt_does_not_bust_arbitrage_radar_or_hist_day(self) -> None:
        from types import SimpleNamespace
        from fastapi import FastAPI
        from app.price import api as price_api, arbitrage, nexus, store as price_store
        from app.vpp import optimize

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "price"
            with patch.object(price_store, "ROOT", root):
                price_store._initialized.clear()
                arbitrage._curves_cache.update({"stamp": None, "data": None})
                arbitrage._solve_day_unit.cache_clear()
                price_api._day_cache.clear()
                price_api._hist_day_cache.clear()
                price_api._status_cache.update({"key": None, "value": None})
                nexus._radar_cache.update({"ts": 0.0, "stamp": None, "data": None})
                http_cache.clear_http_response_cache()
                price_store.initialize()

                # 验证 MAX(trade_date) 与 MAX(fetched_at) 均走索引寻址而非全表扫描
                with price_store.db() as c:
                    plan = [
                        str(r[3])
                        for r in c.execute(
                            "EXPLAIN QUERY PLAN SELECT "
                            "(SELECT MAX(trade_date) FROM clear_price_curve), "
                            "(SELECT MAX(fetched_at) FROM clear_price_curve)"
                        ).fetchall()
                    ]
                joined_plan = " | ".join(plan)
                self.assertIn("clear_price_curve_date", joined_plan)
                self.assertIn("clear_price_curve_fetched_at", joined_plan)

                hist_day = "2026-12-20"
                today_day = price_store.today()
                for code, base_p in (("320000000000", 260.0), ("370000000000", 220.0)):
                    slots_hist = [
                        {
                            "slot_end": (i + 1) * 15,
                            "raw_time": f"{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}",
                            "day_ahead": -20.0 if 40 <= i < 56 else (520.0 if 68 <= i < 84 else base_p),
                            "real_time": -30.0 if 40 <= i < 56 else (540.0 if 68 <= i < 84 else base_p),
                        }
                        for i in range(96)
                    ]
                    price_store.save_curve(code, hist_day, slots_hist, "2026-12-20T23:30:00+00:00")
                # 今日江苏已有完整日前价 + 部分实时价（模拟日内）
                slots_today_1 = [
                    {
                        "slot_end": (i + 1) * 15,
                        "raw_time": f"{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}",
                        "day_ahead": 110.0 if 40 <= i < 56 else (490.0 if 68 <= i < 84 else 280.0),
                        "real_time": 250.0 if i < 20 else None,
                    }
                    for i in range(96)
                ]
                price_store.save_curve("320000000000", today_day, slots_today_1, "2026-12-30T01:00:00+00:00")

                test_app = FastAPI()
                test_app.include_router(price_api.router)
                client = TestClient(test_app)

                # 首次请求 storage-rank（带 include_top_detail=1）建立缓存和 ETag
                r1 = client.get(
                    "/api/price/storage-rank?days=30&include_top_detail=1",
                    headers={"Accept-Encoding": "gzip"},
                )
                self.assertEqual(r1.status_code, 200)
                body1 = r1.json()
                self.assertIn("top_detail", body1)
                self.assertEqual(body1["top_detail"]["area_code"], body1["summary"]["top_area_code"])
                etag1 = r1.headers["etag"]

                # 首次历史日查询 & 风险雷达查询
                d1 = client.get(f"/api/price/day?date={hist_day}")
                self.assertEqual(d1.status_code, 200)

                da_ver_before = arbitrage.da_curves_version()
                st_ver_before = arbitrage.storage_curves_version()

                # 模拟 15 分钟后 VPP 刷新江苏今日实时价（日前价不变、实时价仍未收官）
                time.sleep(0.01)
                slots_today_2 = [
                    {**s, "real_time": 240.0 if idx < 36 else None}
                    for idx, s in enumerate(slots_today_1)
                ]
                price_store.save_curve("320000000000", today_day, slots_today_2, "2026-12-30T01:15:00+00:00")

                # 日前版本与储能版本纹丝不动，且不再重新求解任何 LP
                with patch.object(optimize, "solve", wraps=optimize.solve) as solve_spy:
                    self.assertEqual(arbitrage.da_curves_version(), da_ver_before)
                    self.assertEqual(arbitrage.storage_curves_version(), st_ver_before)
                    r2 = client.get(
                        "/api/price/storage-rank?days=30&include_top_detail=1",
                        headers={"Accept-Encoding": "gzip", "If-None-Match": etag1},
                    )
                    self.assertEqual(r2.status_code, 304)
                    r_det = client.get(
                        f"/api/price/storage-detail?area_code={body1['summary']['top_area_code']}&days=30"
                    )
                    self.assertEqual(r_det.status_code, 200)
                    self.assertEqual(solve_spy.call_count, 0)

                # 历史交易日命中单日缓存，无需重拼装
                cached_hist_obj = price_api._hist_day_cache[hist_day][1]
                d2 = client.get(f"/api/price/day?date={hist_day}")
                self.assertEqual(d2.status_code, 200)
                self.assertIs(price_api._hist_day_cache[hist_day][1], cached_hist_obj)

                # 仅当日前电价实际变化时，才增量更新对应那 1 天并重解那 1 天 LP
                time.sleep(0.01)
                slots_sd_new = [
                    {
                        "slot_end": (i + 1) * 15,
                        "raw_time": f"{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}",
                        "day_ahead": -50.0 if 40 <= i < 56 else (560.0 if 68 <= i < 84 else 210.0),
                        "real_time": None,
                    }
                    for i in range(96)
                ]
                price_store.save_curve("370000000000", today_day, slots_sd_new, "2026-12-30T01:20:00+00:00")
                with patch.object(optimize, "solve", wraps=optimize.solve) as solve_spy:
                    self.assertNotEqual(arbitrage.da_curves_version(), da_ver_before)
                    r3 = client.get("/api/price/storage-rank?days=30")
                    self.assertEqual(r3.status_code, 200)
                    # 只求解山东今日 1 天（1 次 DA LP），江苏与历史日全部命中 _solve_day_unit 缓存
                    self.assertEqual(solve_spy.call_count, 1)

                # province_nexus 与 compare_provinces 绝不触发全表 load_all_96_curves
                with patch.object(arbitrage, "load_all_96_curves", side_effect=AssertionError("should not load all")):
                    cmp = nexus.compare_provinces(["320000000000", "370000000000"], trade_date=hist_day)
                    self.assertEqual(len(cmp["series"]), 2)
                    async def fake_get(url, params=None, **kwargs):
                        n_pts = len(str(params["latitude"]).split(","))
                        single = {"hourly": {"time": [f"{hist_day}T{h:02d}:00" for h in range(24)], "temperature_2m": [10.0] * 24, "wind_speed_10m": [4.0] * 24, "wind_speed_100m": [6.0] * 24, "shortwave_radiation": [300.0] * 24, "cloud_cover": [20.0] * 24}}
                        return SimpleNamespace(status_code=200, json=lambda: [single for _ in range(n_pts)])
                    with patch.object(site_forecast, "_http_client", return_value=SimpleNamespace(get=fake_get)):
                        nx = asyncio.run(nexus.province_nexus("370000000000", trade_date=hist_day, model="ifs"))
                        self.assertEqual(len(nx["price_slots"]), 96)

    def test_verification_read_does_not_write_or_invalidate_ensemble_cache(self) -> None:
        from types import SimpleNamespace
        from app.price import arbitrage, store as price_store

        now_cst = datetime.now(CST)
        today_str = now_cst.date().isoformat()
        issued = (now_cst - timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
        rows_24 = [
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "load_gw": 55.0 + (10.0 if 18 <= h <= 21 else 0.0),
                "net_load_gw": float(20 + (h - 12) ** 2 * 0.25),
                "re_avail_gw": 15.0,
                "re_actual_gw": 14.0,
                "re_curtail_gw": 1.0,
            }
            for h in range(24)
        ]
        payload_ifs = {
            "generated_at": now_cst.isoformat(timespec="seconds"),
            "engine_version": forecast._ENGINE_VERSION,
            "model": "ifs",
            "spot_signals": {"320000000000": {"name": "江苏", "region": "华东", "by_date": {today_str: rows_24}}},
        }

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            price_dir = td / "price"
            fake_settings = SimpleNamespace(data_dir=td, role="all", grid_extra_weather_points=0)
            ifs_disp = _sample_dispatch("ifs", "2026-12-26T08:00:00+08:00")
            gfs_disp = _sample_dispatch("gfs", "2026-12-26T08:00:00+08:00")
            base_map = {"ifs": ifs_disp, "gfs": gfs_disp}

            with (
                patch.object(price_store, "ROOT", price_dir),
                patch.object(verification, "get_settings", return_value=fake_settings),
                patch.object(forecast, "get_settings", return_value=fake_settings),
                patch.object(forecast, "cached_grid_dispatch", side_effect=lambda h, m: base_map.get(m)),
                patch.object(forecast, "_start_refresh"),
            ):
                price_store._initialized.clear()
                arbitrage._curves_cache.update({"stamp": None, "data": None})
                price_store.initialize()
                slots = [
                    {"slot_end": (h + 1) * 60, "raw_time": f"{h + 1:02d}:00", "day_ahead": 150.0 + h * 15.0, "real_time": None}
                    for h in range(24)
                ]
                price_store.save_curve("320000000000", today_str, slots, now_cst.isoformat(timespec="seconds"))
                verification.archive_dispatch_payload(payload_ifs, data_dir=td, archived_at=issued)

                # 首次复盘写入 1 条评分
                dash1 = verification.get_verification_dashboard(days=30, model="all", data_dir=td)
                self.assertEqual(dash1["summary"]["evaluated_samples"], 1)
                epoch_after_first = verification._WEIGHTS_WRITE_EPOCH
                stamp_after_first = verification.db_stamp(td)

                # 预热全景图多模型融合缓存
                forecast._ENSEMBLE_CACHE.clear()
                with patch.object(price_forecast, "blend_dispatch_payloads", wraps=price_forecast.blend_dispatch_payloads) as blend_spy:
                    ens1 = asyncio.run(forecast.grid_dispatch_ensemble(hours=72, trigger_missing=True))
                    self.assertEqual(blend_spy.call_count, 1)

                    # 多次调用复盘接口与 evaluate_pending_dates：必须 0 写库且不击穿 _ENSEMBLE_CACHE
                    self.assertEqual(verification.evaluate_pending_dates(max_days=30, data_dir=td), 0)
                    dash2 = verification.get_verification_dashboard(days=30, model="all", data_dir=td)
                    self.assertIs(dash2, dash1)
                    self.assertEqual(verification._WEIGHTS_WRITE_EPOCH, epoch_after_first)
                    self.assertEqual(verification.db_stamp(td), stamp_after_first)

                    ens2 = asyncio.run(forecast.grid_dispatch_ensemble(hours=72, trigger_missing=True))
                    self.assertIs(ens2, ens1)
                    self.assertEqual(blend_spy.call_count, 1)

                # 当底层日前电价真的被修正时，eval_sig 变化并精准增量重算该条评分
                slots_updated = [{**s, "day_ahead": s["day_ahead"] + 30.0} for s in slots]
                price_store.save_curve("320000000000", today_str, slots_updated, now_cst.isoformat(timespec="seconds"))
                self.assertEqual(verification.evaluate_pending_dates(max_days=30, data_dir=td), 1)

    def test_stations_non_catalog_writes_do_not_bust_county_ledger_or_catalog(self) -> None:
        from app.stations import distributed_pv

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "stations"
            with patch.object(stations_store, "ROOT", root):
                stations_store._initialized_paths.clear()
                stations_store._DPV_STAMP_CACHE.update({"db_stamp": None, "value": None})
                stations_store._CATALOG_STAMP_CACHE.update({"db_stamp": None, "value": None})
                distributed_pv._COUNTY_LEDGER_CACHE.update({"stamp": None, "rows": None})
                stations_store.initialize()

                # 首次构建全国县域台账并缓存
                rows1 = distributed_pv.build_county_ledger()
                self.assertGreater(len(rows1), 2000)
                dpv_stamp1 = stations_store.distributed_pv_stamp()
                cat_stamp1 = stations_store.catalog_stamp()

                # 写入无关表（sync_logs / llm_usage_daily / geocode_cache）
                with stations_store.db() as c:
                    c.execute(
                        "INSERT INTO sync_logs (run_id, level, message, created_at) VALUES (1, 'INFO', 'heartbeat', '2026-12-30T00:00:00Z')"
                    )
                    c.execute(
                        "INSERT OR REPLACE INTO geocode_cache (query_key, latitude, longitude, province, city, district, precision, updated_at) "
                        "VALUES ('test-k', 32.0, 118.8, '江苏省', '南京市', '玄武区', 'exact', '2026-12-30T00:00:00Z')"
                    )

                self.assertEqual(stations_store.distributed_pv_stamp(), dpv_stamp1)
                self.assertEqual(stations_store.catalog_stamp(), cat_stamp1)

                # 第二次查单省直接命中缓存，绝不重跑 _build_county_rows_for_province
                with patch.object(
                    distributed_pv,
                    "_build_county_rows_for_province",
                    side_effect=AssertionError("should hit county ledger cache"),
                ):
                    js_rows = distributed_pv.build_county_ledger("江苏省")
                    self.assertGreater(len(js_rows), 50)

                # 真正修改分布式台账表后，distributed_pv_stamp 立刻变化并刷新缓存
                with stations_store.db() as c:
                    c.execute(
                        """INSERT OR REPLACE INTO distributed_pv_county_overrides
                           (adcode, province, city, county, distributed_mw, grid_warning, updated_at)
                           VALUES ('320102', '江苏省', '南京市', '玄武区', 123.4, 'yellow', '2026-12-30T01:00:00Z')"""
                    )
                self.assertNotEqual(stations_store.distributed_pv_stamp(), dpv_stamp1)
                js_rows2 = distributed_pv.build_county_ledger("江苏省")
                xw = next(r for r in js_rows2 if r["adcode"] == "320102")
                self.assertAlmostEqual(xw["distributed_mw"], 123.4, places=1)


class MemoryMetricsAndCacheBoundsTests(unittest.TestCase):
    def test_cgroup_v2_and_v1_subtract_reclaimable_inactive_file(self) -> None:
        from app import admin_api

        mb = 1024 * 1024
        with tempfile.TemporaryDirectory() as tmp:
            root_v2 = Path(tmp) / "cg2"
            root_v2.mkdir()
            (root_v2 / "memory.max").write_text(str(1100 * mb), encoding="utf-8")
            (root_v2 / "memory.current").write_text(str(1097 * mb), encoding="utf-8")
            (root_v2 / "memory.stat").write_text(
                f"anon {380 * mb}\nfile {680 * mb}\ninactive_file {620 * mb}\nslab {20 * mb}\n",
                encoding="utf-8",
            )
            info_v2 = admin_api._read_cgroup_mem_info(root_v2)
            self.assertIsNotNone(info_v2)
            self.assertEqual(info_v2["total_mb"], 1100)
            self.assertEqual(info_v2["used_mb"], 477)
            self.assertAlmostEqual(info_v2["used_pct"], 43.4, places=1)
            self.assertEqual(info_v2["rss_mb"], 380)
            self.assertEqual(info_v2["cache_mb"], 620)
            self.assertEqual(info_v2["file_cache_mb"], 680)
            self.assertEqual(info_v2["raw_used_mb"], 1097)

            root_v1 = Path(tmp) / "cg1"
            (root_v1 / "memory").mkdir(parents=True)
            (root_v1 / "memory" / "memory.limit_in_bytes").write_text(str(1100 * mb), encoding="utf-8")
            (root_v1 / "memory" / "memory.usage_in_bytes").write_text(str(1050 * mb), encoding="utf-8")
            (root_v1 / "memory" / "memory.stat").write_text(
                f"total_rss {400 * mb}\ntotal_cache {600 * mb}\ntotal_inactive_file {550 * mb}\n",
                encoding="utf-8",
            )
            info_v1 = admin_api._read_cgroup_mem_info(root_v1)
            self.assertIsNotNone(info_v1)
            self.assertEqual(info_v1["used_mb"], 500)
            self.assertEqual(info_v1["rss_mb"], 400)
            self.assertEqual(info_v1["cache_mb"], 550)
            self.assertEqual(info_v1["raw_used_mb"], 1050)

    def test_http_cache_stores_single_gzip_copy_and_enforces_byte_budget(self) -> None:
        from starlette.requests import Request

        def make_req(accept_gzip: bool) -> Request:
            headers = [(b"accept-encoding", b"gzip")] if accept_gzip else []
            return Request({"type": "http", "method": "GET", "path": "/test", "headers": headers})

        http_cache.clear_http_response_cache()
        payload = {"items": [{"idx": i, "text": f"row-{i:04d}-payload"} for i in range(400)]}
        r_gz = http_cache.precompressed_json_response(make_req(True), ("k1",), payload)
        self.assertEqual(r_gz.headers.get("content-encoding"), "gzip")
        # 缓存项只存单份压缩字节串（元组仅含 1 个 bytes 对象）
        stored = http_cache._ENCODED_CACHE[("k1",)]
        self.assertIs(stored[1], True)
        self.assertLess(len(stored[0]), 4000)

        # 非 gzip 客户端按需解压返回一致 JSON
        r_raw = http_cache.precompressed_json_response(make_req(False), ("k1",), payload)
        self.assertNotIn("content-encoding", r_raw.headers)
        self.assertEqual(json.loads(r_raw.body), payload)

        # 超过字节预算自动淘汰最旧条目
        with patch.object(http_cache, "_MAX_TOTAL_BYTES", len(stored[0]) + 50):
            payload2 = {"items": [{"idx": i, "text": f"other-{i:04d}-payload"} for i in range(400)]}
            http_cache.precompressed_json_response(make_req(True), ("k2",), payload2)
            self.assertNotIn(("k1",), http_cache._ENCODED_CACHE)
            self.assertIn(("k2",), http_cache._ENCODED_CACHE)
        http_cache.clear_http_response_cache()

    def test_open_api_cache_compresses_entries_and_tile_cache_limit_is_48mb(self) -> None:
        from app import tile_cache
        from app.open_api import service as open_api_service

        self.assertEqual(tile_cache._BLOCK_CACHE_LIMIT, 48 * 1024 * 1024)

        open_api_service._CACHE.clear()
        sample = {
            "latitude": 32.06,
            "longitude": 118.80,
            "hourly": {
                "time": [f"2026-12-30T{h % 24:02d}:00" for h in range(336)],
                "temperature_2m": [round(10.0 + (h % 24) * 0.4, 2) for h in range(336)],
                "wind_speed_100m": [round(4.0 + (h % 12) * 0.5, 2) for h in range(336)],
                "shortwave_radiation": [round(max(0.0, 600.0 - abs((h % 24) - 12) * 80.0), 1) for h in range(336)],
            },
        }
        open_api_service._cache_set("k_a", sample, "forecast")
        stored_blob = open_api_service._CACHE["k_a"][3]
        self.assertIsInstance(stored_blob, bytes)
        self.assertLess(len(stored_blob), 4000)
        self.assertEqual(open_api_service._cache_get("k_a"), sample)

        # 验证 MAX_CACHE_BYTES 超限时自动淘汰旧缓存
        with patch.object(open_api_service, "MAX_CACHE_BYTES", len(stored_blob) + 100):
            open_api_service._cache_set("k_b", sample, "forecast")
            self.assertNotIn("k_a", open_api_service._CACHE)
            self.assertIn("k_b", open_api_service._CACHE)
        open_api_service._CACHE.clear()


if __name__ == "__main__":
    unittest.main()
