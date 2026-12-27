"""电力全景图后端聚合与气象切片接口测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from app import forecast_cache
from app.grid import panorama
from app.main import app
from app.spatial_provider import MODEL_GRIDS


class GridPanoramaTests(unittest.TestCase):
    def setUp(self) -> None:
        panorama.invalidate_panorama_cache()
        panorama._WEATHER_MEM_CACHE.clear()

    def test_panorama_assets_compact_schema_and_bounds(self) -> None:
        payload = panorama.get_panorama_assets()
        counts = payload["counts"]
        self.assertGreater(counts["stations"], 1000)
        self.assertGreater(counts["counties"], 2000)
        self.assertGreaterEqual(counts["hydro_stations"], 80)
        self.assertGreaterEqual(counts["nuclear_bases"], 15)
        self.assertEqual(len(payload["stations"]), counts["stations"])
        self.assertEqual(len(payload["counties"]), counts["counties"])
        self.assertEqual(len(payload["hydro_stations"]), counts["hydro_stations"])
        self.assertEqual(len(payload["nuclear_bases"]), counts["nuclear_bases"])

        # 抽样校验经纬度与中国坐标边界、紧凑元组长度
        for row in payload["stations"][:50]:
            self.assertEqual(len(row), 7)
            self.assertIn(row[2], (0, 1))
            self.assertTrue(70.0 <= row[3] <= 138.0)
            self.assertTrue(15.0 <= row[4] <= 55.5)
        for row in payload["counties"][:50]:
            self.assertEqual(len(row), 7)
            self.assertIn(row[6], (-1, 0, 1, 2))
            self.assertTrue(70.0 <= row[3] <= 138.0)
            self.assertTrue(15.0 <= row[4] <= 55.5)
        # 二次命中内存缓存应直接返回同一对象
        self.assertIs(panorama.get_panorama_assets(), payload)

    def test_slice_china_grid_exact_orientation_for_ifs_and_grapes(self) -> None:
        for model in ("ifs", "grapes"):
            meta = MODEL_GRIDS[model]
            lats = meta["lat0"] + np.arange(meta["height"], dtype=np.float64) * meta["dy"]
            lons = meta["lon0"] + np.arange(meta["width"], dtype=np.float64) * meta["dx"]
            # 编码格点真实 (lat, lon): val = lat * 10 + lon * 0.01
            grid = lats[:, None] * 10.0 + lons[None, :] * 0.01
            # 注入 NaN 测试安全转 None
            grid[0, 0] = np.nan
            r_bj = int(round((40.0 - meta["lat0"]) / meta["dy"]))
            c_bj = int(round((116.0 - meta["lon0"]) / meta["dx"])) % meta["width"]
            grid[r_bj, c_bj] = np.nan

            sliced = panorama.slice_china_grid(grid, meta, digits=2)
            width = len(panorama.PANORAMA_LONS)
            height = len(panorama.PANORAMA_LATS)
            self.assertEqual(len(sliced), width * height)

            # (lat=14, lon=70) -> idx 0
            self.assertAlmostEqual(sliced[0], 14.0 * 10.0 + 70.0 * 0.01, delta=1.5)
            # (lat=56, lon=140) -> last cell
            self.assertAlmostEqual(sliced[-1], 56.0 * 10.0 + 140.0 * 0.01, delta=1.5)
            # 北京 (lat=40 -> row 26, lon=116 -> col 46) 注入 NaN 应返回 None
            bj_idx = (40 - 14) * width + (116 - 70)
            self.assertIsNone(sliced[bj_idx])

    def test_panorama_weather_graceful_fallback_without_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(forecast_cache, "ROOT", Path(tmp)):
                res = panorama.get_panorama_weather(model="ensemble", field="wind", valid_time="2026-12-27T04:00:00Z")
                self.assertFalse(res["available"])
                self.assertEqual(res["requested_model"], "ensemble")
                self.assertIn("reason", res)

    def test_panorama_weather_reads_npz_and_snaps_valid_time(self) -> None:
        meta = MODEL_GRIDS["ifs"]
        h, w = meta["height"], meta["width"]
        u = np.full((h, w), 4.25, dtype=np.float32)
        v = np.full((h, w), -2.75, dtype=np.float32)
        temp = np.full((h, w), 12.6, dtype=np.float32)
        times = ["2026-12-27T00:00:00Z", "2026-12-27T06:00:00Z"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "ifs" / "20261227T0000"
            folder.mkdir(parents=True, exist_ok=True)
            np.savez(folder / "1.npz", u=u, v=v, temperature=temp)
            status = {
                "model": "ifs",
                "run_time": "2026-12-27T00:00:00Z",
                "key": "20261227T0000",
                "times": times,
                "expected_times": times,
                "field_times": {"wind": times, "temperature": times},
                "state": "ready",
            }
            (root / "ifs" / "status.json").write_text(json.dumps(status))
            with mock.patch.object(forecast_cache, "ROOT", root):
                # 请求 CST 13:00 (= 05:00Z) 应就近吸附到 06:00Z (index=1)
                res = panorama.get_panorama_weather(
                    model="ensemble",
                    field="temperature",
                    valid_time="2026-12-27T13:00:00+08:00",
                )
                self.assertTrue(res["available"])
                self.assertEqual(res["model"], "ifs")
                self.assertEqual(res["valid_time"], "2026-12-27T06:00:00Z")
                self.assertEqual(res["width"], 71)
                self.assertEqual(res["height"], 43)
                self.assertEqual(len(res["u"]), 71 * 43)
                self.assertEqual(res["u"][0], 4.2)
                self.assertEqual(res["v"][0], -2.8)
                self.assertEqual(res["scalar"][0], 12.6)

    def test_http_endpoints(self) -> None:
        client = TestClient(app)
        r_assets = client.get("/api/grid/panorama-assets")
        self.assertEqual(r_assets.status_code, 200)
        body = r_assets.json()
        self.assertIn("stations", body)
        self.assertIn("counts", body)

        r_weather = client.get("/api/grid/panorama-weather?model=ensemble&field=wind")
        self.assertEqual(r_weather.status_code, 200)
        wbody = r_weather.json()
        self.assertIn("available", wbody)


if __name__ == "__main__":
    unittest.main()
