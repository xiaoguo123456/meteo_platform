"""东亚原始气象格点 API（EPSG:4326：PNG / Binary / GeoTIFF / JSON）、裁剪与限流鉴权测试。"""
from __future__ import annotations

import gzip
import io
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from app import ecmwf_ifs01_ea, forecast_cache, precip_nowcast
from app.main import app
from app.open_api import grid as grid_engine
from app.open_api import store as open_api_store
from app.open_api import tiles as tile_engine
from app.vpp import store as vpp_store
from test_weather_tiles import _make_ifs01_run


def _parse_geotiff_bytes(raw: bytes) -> tuple[dict[int, tuple[int, int, bytes]], np.ndarray]:
    """轻量 TIFF 6.0 / GeoTIFF 解析器：校验 Tag 升序、GeoKeys 与 DEFLATE 浮点数据还原。"""
    assert raw[:2] == b"II", "必须为 Little-Endian TIFF"
    magic, ifd_offset = struct.unpack_from("<HI", raw, 2)
    assert magic == 42
    count = struct.unpack_from("<H", raw, ifd_offset)[0]
    tags: dict[int, tuple[int, int, bytes]] = {}
    type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 12: 8}
    prev_tag = -1
    for i in range(count):
        pos = ifd_offset + 2 + i * 12
        tag, dtype, cnt, val_or_off = struct.unpack_from("<HHII", raw, pos)
        assert tag > prev_tag, f"TIFF IFD Tag 必须严格升序: {tag} <= {prev_tag}"
        prev_tag = tag
        total_bytes = cnt * type_sizes[dtype]
        if total_bytes <= 4:
            payload = raw[pos + 8 : pos + 8 + total_bytes]
        else:
            payload = raw[val_or_off : val_or_off + total_bytes]
        tags[tag] = (dtype, cnt, payload)

    w = struct.unpack("<I", tags[256][2])[0]
    h = struct.unpack("<I", tags[257][2])[0]
    comp = struct.unpack("<H", tags[259][2])[0]
    assert comp == 8, f"期望 Adobe DEFLATE (8)，实际 {comp}"
    samples = struct.unpack("<H", tags[277][2])[0]
    strip_cnt = tags[273][1]
    offsets = struct.unpack(f"<{strip_cnt}I", tags[273][2])
    byte_counts = struct.unpack(f"<{strip_cnt}I", tags[279][2])
    raw_pixels = b"".join(zlib.decompress(raw[off : off + bc]) for off, bc in zip(offsets, byte_counts))
    arr = np.frombuffer(raw_pixels, dtype="<f4")
    arr = arr.reshape((h, w)) if samples == 1 else arr.reshape((h, w, samples))
    return tags, arr


class WeatherGridApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vpp_dir = self.root / "vpp"
        self.ifs01_dir = self.root / "ifs01"
        self.fc_dir = self.root / "forecasts"
        _make_ifs01_run(self.ifs01_dir)

        self.patches = [
            patch.object(vpp_store, "ROOT", self.vpp_dir),
            patch.object(forecast_cache, "ROOT", self.fc_dir),
            patch.object(ecmwf_ifs01_ea, "root_dir", return_value=self.ifs01_dir),
        ]
        for p in self.patches:
            p.start()

        open_api_store._initialized.clear()
        open_api_store.reset_rate_limit_state()
        with tile_engine._FIELD_CACHE_LOCK:
            tile_engine._FIELD_CACHE.clear()
            tile_engine._FIELD_CACHE_BYTES = 0

        vpp_store.initialize()
        open_api_store.initialize()
        with vpp_store.db() as c:
            cur = c.execute(
                "INSERT INTO users(email, password_hash, model, created_at) VALUES (?, ?, ?, ?)",
                ("grid_dev@example.com", "hash", vpp_store.DEFAULT_MODEL, "2026-12-31T00:00:00+00:00"),
            )
            self.user_id = int(cur.lastrowid)
        self.token = open_api_store.create_key(self.user_id, "grid-test")["token"]
        self.client = TestClient(app)

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        open_api_store.reset_rate_limit_state()
        with tile_engine._FIELD_CACHE_LOCK:
            tile_engine._FIELD_CACHE.clear()
            tile_engine._FIELD_CACHE_BYTES = 0
        self.tmp.cleanup()

    def test_grid_catalog_meta_and_reject_satellite(self) -> None:
        cat = self.client.get("/api/v1/meteo/grid/catalog", params={"apikey": self.token})
        self.assertEqual(cat.status_code, 200)
        body = cat.json()
        self.assertEqual(body["crs"], "EPSG:4326")
        model_ids = [m["id"] for m in body["models"]]
        self.assertIn("ifs01", model_ids)
        self.assertIn("nowcast", model_ids)
        self.assertNotIn("himawari9", model_ids)

        meta = self.client.get(
            "/api/v1/meteo/grid/meta",
            params={"model": "ifs01", "layer": "temperature", "apikey": self.token},
        )
        self.assertEqual(meta.status_code, 200)
        m = meta.json()
        self.assertEqual(m["crs"], "EPSG:4326")
        self.assertEqual(m["order"], "north-to-south")
        self.assertEqual(m["variables"], ["temperature"])
        self.assertEqual(m["native_grid"]["width"], 851)
        self.assertEqual(m["native_grid"]["height"], 601)
        self.assertIn("/api/v1/meteo/grid/ifs01/temperature/20261231T0000/{ts}.{format}", m["grid_url_template"])

        # /tiles/meta 同步暴露 grid_url_template
        tmeta = self.client.get(
            "/api/v1/meteo/tiles/meta",
            params={"model": "ifs01", "layer": "temperature", "apikey": self.token},
        )
        self.assertEqual(tmeta.status_code, 200)
        self.assertIn("/api/v1/meteo/grid/ifs01/temperature/", tmeta.json()["grid_url_template"])

        # 卫星影像不支持原始格点导出
        sat = self.client.get(
            "/api/v1/meteo/grid/meta",
            params={"model": "himawari9", "layer": "sat_truecolor", "apikey": self.token},
        )
        self.assertEqual(sat.status_code, 400)

    def test_grid_png_scalar_and_wind_roundtrip_north_to_south(self) -> None:
        # 标量温度（_make_ifs01_run 构造：0°N 为 ~30°C，60°N 为 ~-10°C；翻转北向南后 row 0 应更冷、最后一行更暖）
        r = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.png",
            params={"apikey": self.token},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/png")
        self.assertEqual(r.headers["x-grid-crs"], "EPSG:4326")
        self.assertEqual(r.headers["x-grid-order"], "north-to-south")
        self.assertEqual(r.headers["x-grid-width"], "851")
        self.assertEqual(r.headers["x-grid-height"], "601")
        self.assertEqual(r.headers["x-grid-bbox"], "65.0,0.0,150.0,60.0")
        self.assertEqual(r.headers["x-data-encoding"], "rg16-linear")
        self.assertIn("X-Grid-BBox", r.headers["access-control-expose-headers"])

        img = Image.open(io.BytesIO(r.content))
        self.assertEqual(img.size, (851, 601))
        rgba = np.array(img)
        dmin = float(r.headers["x-data-min"])
        dmax = float(r.headers["x-data-max"])
        q = rgba[:, :, 0].astype(np.float64) * 256.0 + rgba[:, :, 1].astype(np.float64)
        decoded = dmin + (q / 65535.0) * (dmax - dmin)
        # row 0 = 60°N (冷 ~-10°C), row -1 = 0°N (暖 ~30°C)
        self.assertAlmostEqual(float(decoded[0, 425]), -10.0, delta=0.15)
        self.assertAlmostEqual(float(decoded[-1, 425]), 30.0, delta=0.15)

        # 风矢量 wind_100m (u=14.0, v=-6.5)
        rw = self.client.get(
            "/api/v1/meteo/grid/ifs01/wind_100m/20261231T0000/20261231T0000Z.png",
            params={"bbox": "100,25,110,35", "apikey": self.token},
        )
        self.assertEqual(rw.status_code, 200)
        self.assertEqual(rw.headers["x-data-encoding"], "uv8-linear")
        self.assertEqual(rw.headers["x-grid-variables"], "u,v")
        wrgba = np.array(Image.open(io.BytesIO(rw.content)))
        wmin = float(rw.headers["x-data-min"])
        wmax = float(rw.headers["x-data-max"])
        u_dec = wmin + (wrgba[0, 0, 0] / 255.0) * (wmax - wmin)
        v_dec = wmin + (wrgba[0, 0, 1] / 255.0) * (wmax - wmin)
        self.assertAlmostEqual(u_dec, 14.0, delta=0.6)
        self.assertAlmostEqual(v_dec, -6.5, delta=0.6)

    def test_grid_binary_float32_float16_and_gzip(self) -> None:
        # float32 + gzip 标量裁剪
        r = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.bin",
            params={"bbox": "97,26,109,34", "dtype": "float32", "apikey": self.token},
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["x-grid-dtype"], "float32")
        w, h = int(r.headers["x-grid-width"]), int(r.headers["x-grid-height"])
        self.assertEqual((w, h), (121, 81))
        arr = np.frombuffer(r.content, dtype="<f4").reshape(h, w)
        # 北端 (34°N) 应比南端 (26°N) 更冷
        self.assertLess(float(arr[0, 60]), float(arr[-1, 60]))

        # float16 风场 (2, H, W)
        rw = self.client.get(
            "/api/v1/meteo/grid/ifs01/wind/20261231T0000/20261231T0000Z.bin",
            params={"bbox": "110,30,115,35", "dtype": "float16", "apikey": self.token},
        )
        self.assertEqual(rw.status_code, 200)
        ww, wh = int(rw.headers["x-grid-width"]), int(rw.headers["x-grid-height"])
        warr = np.frombuffer(rw.content, dtype="<f2").reshape(2, wh, ww)
        self.assertAlmostEqual(float(warr[0, 0, 0]), 8.5, delta=0.05)
        self.assertAlmostEqual(float(warr[1, 0, 0]), -4.0, delta=0.05)

    def test_grid_geotiff_scalar_and_wind_and_nan(self) -> None:
        # 1. 单波段标量 GeoTIFF（含 PIL 可读性与 GeoKeys 完整校验）
        r = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.tif",
            params={"bbox": "97,26,109,34", "apikey": self.token},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/tiff")
        tags, arr = _parse_geotiff_bytes(r.content)
        self.assertEqual(arr.shape, (81, 121))
        # 验证 GeoTIFF 地理变换与 EPSG:4326 GeoKeys
        scale = struct.unpack("<3d", tags[33550][2])
        self.assertAlmostEqual(scale[0], 0.1, places=6)
        self.assertAlmostEqual(scale[1], 0.1, places=6)
        tie = struct.unpack("<6d", tags[33922][2])
        self.assertAlmostEqual(tie[3], 97.0 - 0.05, places=6)
        self.assertAlmostEqual(tie[4], 34.0 + 0.05, places=6)
        geokeys = struct.unpack("<16H", tags[34735][2])
        self.assertEqual(geokeys[:4], (1, 1, 0, 3))
        self.assertIn(4326, geokeys)
        self.assertEqual(tags[42113][2], b"nan\x00")
        self.assertLess(float(arr[0, 60]), float(arr[-1, 60]))

        # Pillow 也能正常打开单波段 float32 DEFLATE TIFF
        pil_img = Image.open(io.BytesIO(r.content))
        self.assertEqual(pil_img.size, (121, 81))

        # 2. 双波段风场 GeoTIFF（HTTP wind_100m + 底层 NaN 保留）
        rwt = self.client.get(
            "/api/v1/meteo/grid/ifs01/wind_100m/20261231T0000/20261231T0000Z.tif",
            params={"bbox": "100,28,104,32", "apikey": self.token},
        )
        self.assertEqual(rwt.status_code, 200)
        self.assertEqual(rwt.headers["x-grid-variables"], "u,v")
        wt_tags, wt_arr = _parse_geotiff_bytes(rwt.content)
        self.assertIn(338, wt_tags)
        self.assertEqual(wt_arr.shape[2], 2)
        self.assertAlmostEqual(float(wt_arr[0, 0, 0]), 14.0, places=4)
        self.assertAlmostEqual(float(wt_arr[0, 0, 1]), -6.5, places=4)

        u = np.array([[10.5, np.nan], [-3.25, 4.0]], dtype=np.float32)
        v = np.array([[-2.0, 1.5], [0.0, np.nan]], dtype=np.float32)
        tif_bytes = grid_engine.encode_geotiff_float32(
            [u, v],
            west=100.0,
            north=35.0,
            dx=0.1,
            dy=0.1,
            description="wind test",
        )
        wtags, warr = _parse_geotiff_bytes(tif_bytes)
        self.assertIn(338, wtags)  # ExtraSamples
        self.assertEqual(warr.shape, (2, 2, 2))
        self.assertAlmostEqual(float(warr[0, 0, 0]), 10.5, places=5)
        self.assertTrue(np.isnan(warr[0, 1, 0]))
        self.assertAlmostEqual(float(warr[1, 0, 0]), -3.25, places=5)
        self.assertTrue(np.isnan(warr[1, 1, 1]))

    def test_grid_json_bounds_and_validation(self) -> None:
        # 整幅东亚 851x601 超过 20,000 点 JSON 上限，应明确返回 400
        too_big = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.json",
            params={"apikey": self.token},
        )
        self.assertEqual(too_big.status_code, 400)
        self.assertIn("20,000", too_big.json()["detail"])

        # 裁剪四川 + stride=1 (121x81=9801 <= 20,000) 正常返回 JSON
        ok = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.json",
            params={"bbox": "97,26,109,34", "apikey": self.token},
        )
        self.assertEqual(ok.status_code, 200)
        data = ok.json()
        self.assertEqual(data["grid"]["width"], 121)
        self.assertEqual(data["grid"]["height"], 81)
        self.assertEqual(len(data["values"]), 121 * 81)
        self.assertIsNotNone(data["stats"]["min"])

        # 矢量风场 JSON (wind_100m) 返回 u/v 数组与风速统计
        wjson = self.client.get(
            "/api/v1/meteo/grid/ifs01/wind_100m/20261231T0000/20261231T0000Z.json",
            params={"bbox": "100,28,101,29", "apikey": self.token},
        )
        self.assertEqual(wjson.status_code, 200)
        wdata = wjson.json()
        self.assertEqual(wdata["variables"], ["u", "v"])
        self.assertAlmostEqual(wdata["u"][0], 14.0, places=2)
        self.assertAlmostEqual(wdata["v"][0], -6.5, places=2)

        # 东亚范围外 bbox 返回 400
        oob = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.json",
            params={"bbox": "-10,40,10,50", "apikey": self.token},
        )
        self.assertEqual(oob.status_code, 400)

    def test_nowcast_auto_stride_for_full_east_asia_and_full_res_for_bbox(self) -> None:
        h, w = 1502, 2127
        # 模拟真实 precip_nowcast.load_frame_for_tiles 的 uint16 + value_scale=0.1 (65 -> 6.5 mm/h)
        fake_arr = np.zeros((h, w), dtype=np.uint16)
        fake_arr[600:750, 850:1050] = 65
        fake_meta = {"width": w, "height": h, "lon0": 65.0, "lat0": 0.0, "dx": 0.04, "dy": 0.04, "value_scale": 0.1}
        fake_status = {
            "state": "ready",
            "key": "20261231T1000",
            "run_time": "2026-12-31T10:00:00Z",
            "obs_time": "2026-12-31T10:00Z",
            "times": ["2026-12-31T10:00Z"],
            "phases": {"2026-12-31T10:00Z": "obs"},
        }
        with (
            patch.object(precip_nowcast, "read_status", return_value=fake_status),
            patch.object(precip_nowcast, "load_frame_for_tiles", return_value=({"precip_nowcast": fake_arr}, fake_meta)),
        ):
            # 未传 bbox 时自动 stride=2，控制在 900,000 点内
            full_r = self.client.get(
                "/api/v1/meteo/grid/nowcast/precip_nowcast/20261231T1000/20261231T1000Z.png",
                params={"apikey": self.token},
            )
            self.assertEqual(full_r.status_code, 200)
            self.assertEqual(full_r.headers["x-grid-stride"], "2")

            # 传小区域 bbox 自动保持原 0.04° (stride=1)，并正确应用 value_scale=0.1 还原为 6.5 mm/h
            crop_r = self.client.get(
                "/api/v1/meteo/grid/nowcast/precip_nowcast/20261231T1000/20261231T1000Z.bin",
                params={"bbox": "100,24,106,30", "apikey": self.token},
            )
            self.assertEqual(crop_r.status_code, 200)
            self.assertEqual(crop_r.headers["x-grid-stride"], "1")
            self.assertEqual(crop_r.headers["x-grid-step"], "0.04,0.04")
            cw, ch = int(crop_r.headers["x-grid-width"]), int(crop_r.headers["x-grid-height"])
            carr = np.frombuffer(crop_r.content, dtype="<f4").reshape(ch, cw)
            self.assertAlmostEqual(float(carr.max()), 6.5, delta=0.01)

    def test_tiles_only_key_referer_whitelist_and_internal_grid_auth(self) -> None:
        tile_key = open_api_store.create_key(
            self.user_id,
            "Cesium 前端专用",
            scope="tiles_only",
            allowed_referers="https://globe.example.com",
        )["token"]

        # 域名不匹配返回 403
        denied = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.png",
            params={"bbox": "100,28,104,32", "apikey": tile_key},
            headers={"Origin": "https://evil.example.org"},
        )
        self.assertEqual(denied.status_code, 403)

        # 域名命中放行
        allowed = self.client.get(
            "/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.png",
            params={"bbox": "100,28,104,32", "apikey": tile_key},
            headers={"Origin": "https://globe.example.com"},
        )
        self.assertEqual(allowed.status_code, 200)

        # Nginx auth_request 子请求：识别 bbox 限流桶并在超限时返回 403 + X-Tile-Auth-Error: ratelimit
        with patch.object(open_api_store, "DEFAULT_GRID_BBOX_RPM_LIMIT", 2):
            open_api_store.reset_rate_limit_state()
            uri = f"/api/v1/meteo/grid/ifs01/temperature/20261231T0000/20261231T0000Z.png?bbox=100,28,104,32&apikey={tile_key}"
            hdrs = {
                "X-Nginx-Auth-Request": "1",
                "X-Original-URI": uri,
                "Origin": "https://globe.example.com",
            }
            self.assertEqual(self.client.get("/api/_internal/grid-auth", headers=hdrs).status_code, 204)
            self.assertEqual(self.client.get("/api/_internal/grid-auth", headers=hdrs).status_code, 204)
            blocked = self.client.get("/api/_internal/grid-auth", headers=hdrs)
            self.assertEqual(blocked.status_code, 403)
            self.assertEqual(blocked.headers.get("x-tile-auth-error"), "ratelimit")


if __name__ == "__main__":
    unittest.main()
