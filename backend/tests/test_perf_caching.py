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


if __name__ == "__main__":
    unittest.main()
