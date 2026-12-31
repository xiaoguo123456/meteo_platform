"""东亚气象瓦片 API、ECMWF 0.1° 东亚同步、葵花-9 切片与高速鉴权回归测试。"""
from __future__ import annotations

import asyncio
import io
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from app import ecmwf_ifs01_ea, forecast_cache, satellite_service
from app.main import app
from app.open_api import store as open_api_store
from app.open_api import tiles as tile_engine
from app.vpp import store as vpp_store


def _make_ifs01_run(root: Path, run_key: str = "20261231T0000", run_iso: str = "2026-12-31T00:00:00Z") -> Path:
    run_dir = root / run_key
    run_dir.mkdir(parents=True, exist_ok=True)
    h, w = ecmwf_ifs01_ea.N_LAT, ecmwf_ifs01_ea.N_LON
    # 构造带梯度的东亚物理场（纬度 0..60 降温、风速渐变、中国东部有明显降水与辐射）
    lat_grad = np.linspace(30.0, -10.0, h, dtype=np.float32)[:, None]
    lon_grad = np.linspace(-2.0, 2.0, w, dtype=np.float32)[None, :]
    temp = (lat_grad + lon_grad).astype(np.float32)
    u = np.full((h, w), 8.5, dtype=np.float32)
    v = np.full((h, w), -4.0, dtype=np.float32)
    u100 = np.full((h, w), 14.0, dtype=np.float32)
    v100 = np.full((h, w), -6.5, dtype=np.float32)
    rh = np.full((h, w), 68.0, dtype=np.float32)
    msl = np.full((h, w), 1015.4, dtype=np.float32)
    cloud = np.full((h, w), 55.0, dtype=np.float32)
    precip_wet = np.full((h, w), 12.5, dtype=np.float32)
    precip_dry = np.zeros((h, w), dtype=np.float32)
    rad = np.full((h, w), 620.0, dtype=np.float32)

    forecast_cache._write_compact_npz(
        run_dir / "step_000.npz",
        {"u": u, "v": v, "u100": u100, "v100": v100, "temperature": temp, "humidity": rh, "pressure": msl, "cloud": cloud},
    )
    forecast_cache._write_compact_npz(
        run_dir / "step_003.npz",
        {
            "u": u,
            "v": v,
            "u100": u100,
            "v100": v100,
            "temperature": temp,
            "humidity": rh,
            "pressure": msl,
            "cloud": cloud,
            "precipitation": precip_wet,
            "radiation": rad,
        },
    )
    forecast_cache._write_compact_npz(
        run_dir / "step_006.npz",
        {
            "u": u,
            "v": v,
            "u100": u100,
            "v100": v100,
            "temperature": temp,
            "humidity": rh,
            "pressure": msl,
            "cloud": cloud,
            "precipitation": precip_dry,
            "radiation": precip_dry,
        },
    )

    run_dt = datetime.fromisoformat(run_iso.replace("Z", "+00:00"))
    payload = ecmwf_ifs01_ea._build_status_payload(
        run_dt=run_dt,
        key=run_key,
        ready_steps=[0, 3, 6],
        state="ready",
        published_at=datetime.now(timezone.utc).isoformat(),
    )
    forecast_cache.write_json(run_dir / "published.json", payload)
    forecast_cache.write_json(root / "status.json", payload)
    return run_dir


class EcmwfIfs01SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ifs01_root = Path(self.tmpdir.name) / "ifs01_ea"
        self.p_root = patch.object(ecmwf_ifs01_ea, "root_dir", return_value=self.ifs01_root)
        self.p_root.start()

    def tearDown(self):
        self.p_root.stop()
        self.tmpdir.cleanup()

    def test_rh_from_temp_and_dewpoint(self):
        t = np.array([20.0, 20.0, np.nan], dtype=np.float32)
        td = np.array([20.0, 10.0, 10.0], dtype=np.float32)
        rh = ecmwf_ifs01_ea._compute_rh_from_t_td(t, td)
        self.assertAlmostEqual(float(rh[0]), 100.0, places=2)
        self.assertTrue(50.0 < float(rh[1]) < 56.0)
        self.assertTrue(np.isnan(rh[2]))

    def test_decode_and_crop_east_asia_handles_ecmwf_180_origin(self):
        # 构造模拟全球 0.1° GRIB2 数组（Ni=3600, Nj=1801, lat_first=90, lon_first=180 -> -180..179.9）
        ni, nj = 3600, 1801
        lats_ns = np.linspace(90.0, -90.0, nj, dtype=np.float32)[:, None]
        lons = (((180.0 + np.arange(ni, dtype=np.float32) * 0.1) + 180.0) % 360.0) - 180.0
        # 编码唯一值 val = lat * 1000 + lon，便于精确检验每个像素的经纬度映射
        grid = (lats_ns * 1000.0 + lons[None, :]).astype(np.float32)

        fake_eccodes = types.ModuleType("eccodes")
        fake_eccodes.codes_new_from_message = lambda raw: 1
        fake_eccodes.codes_release = lambda gid: None
        meta = {
            "Ni": ni,
            "Nj": nj,
            "latitudeOfFirstGridPointInDegrees": 90.0,
            "longitudeOfFirstGridPointInDegrees": 180.0,
        }
        fake_eccodes.codes_get = lambda gid, key: meta[key]
        fake_eccodes.codes_get_values = lambda gid: grid.reshape(-1)

        with patch.dict(sys.modules, {"eccodes": fake_eccodes}):
            cropped = ecmwf_ifs01_ea.decode_and_crop_east_asia(b"mock")

        self.assertEqual(cropped.shape, (ecmwf_ifs01_ea.N_LAT, ecmwf_ifs01_ea.N_LON))
        # 南向北存储：[0, 0] 应为 (0°N, 65°E)，[-1, -1] 应为 (60°N, 150°E)
        self.assertAlmostEqual(float(cropped[0, 0]), 0.0 * 1000.0 + 65.0, places=2)
        self.assertAlmostEqual(float(cropped[-1, -1]), 60.0 * 1000.0 + 150.0, places=2)
        # 北京附近 (40°N, 116°E) -> row=400, col=510
        self.assertAlmostEqual(float(cropped[400, 510]), 40.0 * 1000.0 + 116.0, places=2)

    def test_sync_one_step_unit_conversions_and_cumulative_diff(self):
        run_dir = self.ifs01_root / "20261231T0000"
        run_dir.mkdir(parents=True, exist_ok=True)
        shape = (ecmwf_ifs01_ea.N_LAT, ecmwf_ifs01_ea.N_LON)

        params = ["10u", "10v", "100u", "100v", "2t", "2d", "msl", "tp", "tcc", "ssrd"]
        # 为每个变量构造固定 8 字节伪消息，decode_and_crop_east_asia 按标签返回对应物理值
        raw_stream = b"".join(f"{p:<8}".encode() for p in params)
        index_lines = "\n".join(
            json.dumps({"param": p, "levtype": "sfc", "_offset": i * 8, "_length": 8})
            for i, p in enumerate(params)
        )

        step_values = {
            0: {"10u": 5.0, "10v": -3.0, "100u": 9.0, "100v": -4.0, "2t": 293.15, "2d": 283.15, "msl": 101325.0, "tp": 0.0, "tcc": 0.4, "ssrd": 0.0},
            3: {"10u": 6.0, "10v": -2.0, "100u": 10.0, "100v": -5.0, "2t": 298.15, "2d": 298.15, "msl": 101050.0, "tp": 0.012, "tcc": 0.75, "ssrd": 5_400_000.0},
        }
        current_step = {"s": 0}

        class FakeResp:
            def __init__(self, status_code=200, text="", content=b""):
                self.status_code = status_code
                self.text = text
                self.content = content
                self.headers = {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError("http error")

        async def fake_s3_get(client, url, **kwargs):
            if url.endswith(".index"):
                return FakeResp(200, text=index_lines)
            hdr = kwargs.get("headers") or {}
            rng = hdr["Range"].replace("bytes=", "")
            a, b = (int(x) for x in rng.split("-"))
            return FakeResp(200, content=raw_stream[a : b + 1])

        def fake_decode(raw_msg: bytes) -> np.ndarray:
            key = raw_msg.decode().strip()
            return np.full(shape, step_values[current_step["s"]][key], dtype=np.float32)

        prev_cum: dict = {"tp": None, "ssrd": None, "step": None}
        with patch.object(ecmwf_ifs01_ea, "_s3_get_with_retry", side_effect=fake_s3_get), patch.object(
            ecmwf_ifs01_ea, "decode_and_crop_east_asia", side_effect=fake_decode
        ), patch.object(ecmwf_ifs01_ea, "S3_BATCH_PACE_SECONDS", 0.0):
            current_step["s"] = 0
            ok0 = asyncio.run(ecmwf_ifs01_ea._sync_one_step(None, "20261231", "00z", 0, run_dir, prev_cum))
            current_step["s"] = 3
            ok3 = asyncio.run(ecmwf_ifs01_ea._sync_one_step(None, "20261231", "00z", 3, run_dir, prev_cum))

        self.assertTrue(ok0)
        self.assertTrue(ok3)
        arr3 = forecast_cache._read_npz_arrays(run_dir / "step_003.npz")
        self.assertAlmostEqual(float(arr3["temperature"][10, 10]), 25.0, places=1)
        self.assertAlmostEqual(float(arr3["humidity"][10, 10]), 100.0, places=1)
        self.assertAlmostEqual(float(arr3["pressure"][10, 10]), 1010.5, places=1)
        self.assertAlmostEqual(float(arr3["precipitation"][10, 10]), 12.0, places=1)
        self.assertAlmostEqual(float(arr3["cloud"][10, 10]), 75.0, places=1)
        # 5,400,000 J/m² / (3 * 3600 s) = 500 W/m²
        self.assertAlmostEqual(float(arr3["radiation"][10, 10]), 500.0, places=0)
        # 累计辅助文件仅保留最新 1 步
        self.assertFalse((run_dir / ".cum_000.npz").exists())
        self.assertTrue((run_dir / ".cum_003.npz").exists())

    def test_cleanup_old_runs_reclaims_after_grace(self):
        r1 = _make_ifs01_run(self.ifs01_root, "20261230T1800", "2026-12-30T18:00:00Z")
        r2 = _make_ifs01_run(self.ifs01_root, "20261231T0000", "2026-12-31T00:00:00Z")
        (r2 / ".cum_006.npz").touch()
        st = ecmwf_ifs01_ea.read_status()
        # 宽限期内保留上一批
        ecmwf_ifs01_ea._cleanup_old_runs(r2, st)
        self.assertTrue(r1.exists())
        self.assertFalse((r2 / ".cum_006.npz").exists())
        # 过期后回收上一批
        st["published_at"] = (datetime.now(timezone.utc) - timedelta(seconds=forecast_cache.OLD_RUN_GRACE_SECONDS + 120)).isoformat()
        ecmwf_ifs01_ea._cleanup_old_runs(r2, st)
        self.assertFalse(r1.exists())
        self.assertTrue(r2.exists())


class WeatherTileEngineAndApiTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        base = Path(self.tmpdir.name)
        self.ifs01_root = base / "ifs01_ea"
        self.fc_root = base / "forecasts"
        self.sat_root = base / "satellite" / "himawari"
        self.vpp_root = base / "vpp"

        self.patches = [
            patch.object(ecmwf_ifs01_ea, "root_dir", return_value=self.ifs01_root),
            patch.object(forecast_cache, "ROOT", self.fc_root),
            patch.object(satellite_service, "ROOT", self.sat_root),
            patch.object(vpp_store, "ROOT", self.vpp_root),
        ]
        for p in self.patches:
            p.start()

        # 清空内存缓存与限流桶，保证测试隔离
        with tile_engine._FIELD_CACHE_LOCK:
            tile_engine._FIELD_CACHE.clear()
            tile_engine._FIELD_CACHE_BYTES = 0
        with tile_engine._SAT_IMG_LOCK:
            tile_engine._SAT_IMG_CACHE.clear()
        open_api_store._initialized.clear()
        open_api_store.reset_rate_limit_state()
        vpp_store.initialize()
        open_api_store.initialize()

        # 构造测试用户与 API Key
        with vpp_store.db() as c:
            cur = c.execute(
                "INSERT INTO users(email, password_hash, model, created_at) VALUES (?, ?, ?, ?)",
                ("tile_tester@example.com", "hash", vpp_store.DEFAULT_MODEL, "2026-12-31T00:00:00+00:00"),
            )
            self.user_id = int(cur.lastrowid)
        self.key_record = open_api_store.create_key(self.user_id, "tile-test")
        self.token = self.key_record["token"]

        # 准备 ifs01 东亚测试批次与葵花-9 卫星拼图
        _make_ifs01_run(self.ifs01_root)
        tc_dir = self.sat_root / "truecolor"
        tc_dir.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGBA", (2048, 2048), (120, 175, 220, 255))
        img.save(tc_dir / "20261231030000.webp", format="WEBP", quality=85)
        satellite_service.write_status(product="truecolor")

        self.client = TestClient(app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        open_api_store.reset_rate_limit_state()
        self.tmpdir.cleanup()

    def test_east_asia_bbox_intersection(self):
        # 北京附近 z=5, x=26, y=12 落在东亚内
        self.assertTrue(tile_engine.intersects_east_asia(5, 26, 12))
        # 美国东海岸 z=5, x=9, y=12 在东亚范围外
        self.assertFalse(tile_engine.intersects_east_asia(5, 9, 12))

    def test_pick_default_forecast_ts_prefers_now_and_daytime_radiation(self):
        timeline = [
            {"ts": "20261230T2100Z", "iso": "2026-12-30T21:00Z"},  # 05:00 CST (夜间)
            {"ts": "20261231T0000Z", "iso": "2026-12-31T00:00Z"},  # 08:00 CST
            {"ts": "20261231T0300Z", "iso": "2026-12-31T03:00Z"},  # 11:00 CST (正午前日照)
            {"ts": "20261231T0600Z", "iso": "2026-12-31T06:00Z"},  # 14:00 CST (午后日照)
            {"ts": "20261231T1500Z", "iso": "2026-12-31T15:00Z"},  # 23:00 CST (夜间)
        ]
        # 普通图层：定位至最接近当前时刻的帧（06Z）
        now_afternoon = datetime(2026, 12, 31, 6, 15, tzinfo=timezone.utc)
        self.assertEqual(
            tile_engine._pick_default_forecast_ts(timeline, "temperature", now_utc=now_afternoon),
            "20261231T0600Z",
        )
        # 短波辐射遇东亚夜间（23:00 CST = 15Z）：自动跳到最近正午白昼帧（06Z）
        now_night = datetime(2026, 12, 31, 15, 10, tzinfo=timezone.utc)
        self.assertEqual(
            tile_engine._pick_default_forecast_ts(timeline, "radiation", now_utc=now_night),
            "20261231T0600Z",
        )

    def test_catalog_meta_and_legend_endpoints(self):
        # 1. 对外 /api/v1/meteo/tiles/{catalog,meta,legend} 统一要求 Token
        self.assertEqual(self.client.get("/api/v1/meteo/tiles/catalog").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/meteo/tiles/meta?model=auto&layer=temperature").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/meteo/tiles/legend/temperature").status_code, 401)

        auth_headers = {"Authorization": f"Bearer {self.token}"}
        cat_resp = self.client.get("/api/v1/meteo/tiles/catalog", headers=auth_headers)
        self.assertEqual(cat_resp.status_code, 200)
        cat = cat_resp.json()
        self.assertEqual(cat["region"], "east_asia")
        self.assertEqual(cat["default_model"], "ifs01")
        self.assertEqual(cat["bounds"]["bbox"], [65.0, 0.0, 150.0, 60.0])
        self.assertIn("ifs01", [m["id"] for m in cat["models"]])
        self.assertIn("himawari9", [m["id"] for m in cat["models"]])

        # 主目录 /api/open-api/catalog 也已注册 tiles 能力
        main_cat = self.client.get("/api/open-api/catalog").json()
        self.assertEqual(main_cat["tiles"]["default_model"], "ifs01")

        meta_resp = self.client.get(f"/api/v1/meteo/tiles/meta?model=auto&layer=temperature&apikey={self.token}")
        self.assertEqual(meta_resp.status_code, 200)
        meta = meta_resp.json()
        self.assertEqual(meta["model"], "ifs01")
        self.assertEqual(meta["run_key"], "20261231T0000")
        self.assertEqual(meta["frame_count"], 3)

        leg_resp = self.client.get("/api/v1/meteo/tiles/legend/temperature", headers=auth_headers)
        self.assertEqual(leg_resp.status_code, 200)
        self.assertEqual(leg_resp.json()["data_mode"]["encoding"], "rg16-linear")

        # 2. 官网示例中心专用 playground 元数据接口免 Token 可访问
        pg_cat = self.client.get("/api/open-api/playground/tile-catalog")
        self.assertEqual(pg_cat.status_code, 200)
        self.assertEqual(pg_cat.json()["default_model"], "ifs01")
        pg_meta = self.client.get("/api/open-api/playground/tile-meta?model=auto&layer=temperature")
        self.assertEqual(pg_meta.status_code, 200)
        self.assertEqual(pg_meta.json()["model"], "ifs01")

    def test_authenticated_visual_and_data_tiles_and_oob_204(self):
        base_url = "/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12"

        # 1. 无 Token 返回 401
        r_unauth = self.client.get(f"{base_url}.webp")
        self.assertEqual(r_unauth.status_code, 401)

        # 2. 携带 Bearer Token 渲染 visual WebP 瓦片
        r_vis = self.client.get(f"{base_url}.webp", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r_vis.status_code, 200)
        self.assertEqual(r_vis.headers["content-type"], "image/webp")
        self.assertEqual(r_vis.headers["x-tile-model"], "ifs01")
        self.assertEqual(r_vis.headers["access-control-allow-origin"], "*")
        self.assertIn("immutable", r_vis.headers["cache-control"])
        with Image.open(io.BytesIO(r_vis.content)) as im:
            self.assertEqual(im.size, (256, 256))
            self.assertEqual(im.mode, "RGBA")

        # 3. 标量 mode=data 16-bit PNG 数值瓦片精确反解
        r_data = self.client.get(
            f"/api/v1/meteo/tiles/ifs01/pressure/20261231T0000/20261231T0300Z/5/26/12.png?mode=data&apikey={self.token}"
        )
        self.assertEqual(r_data.status_code, 200)
        self.assertEqual(r_data.headers["content-type"], "image/png")
        self.assertEqual(r_data.headers["x-data-encoding"], "rg16-linear")
        dmin = float(r_data.headers["x-data-min"])
        dmax = float(r_data.headers["x-data-max"])
        with Image.open(io.BytesIO(r_data.content)) as im:
            arr = np.array(im)
        r_val, g_val, _, a_val = arr[128, 128]
        self.assertEqual(int(a_val), 255)
        decoded_msl = dmin + ((int(r_val) * 256 + int(g_val)) / 65535.0) * (dmax - dmin)
        self.assertAlmostEqual(decoded_msl, 1015.4, places=1)

        # 4. 风场 mode=data UV8 PNG 数值瓦片反解（含 100m 风电风场）
        r_wind = self.client.get(
            f"/api/v1/meteo/tiles/ifs01/wind_100m/20261231T0000/20261231T0300Z/5/26/12.png?mode=data&apikey={self.token}"
        )
        self.assertEqual(r_wind.status_code, 200)
        self.assertEqual(r_wind.headers["x-data-encoding"], "uv8-linear")
        with Image.open(io.BytesIO(r_wind.content)) as im:
            warr = np.array(im)
        ru, gv, bs, wa = warr[128, 128]
        self.assertEqual(int(wa), 255)
        u_dec = -60.0 + (int(ru) / 255.0) * 120.0
        v_dec = -60.0 + (int(gv) / 255.0) * 120.0
        self.assertAlmostEqual(u_dec, 14.0, delta=0.6)
        self.assertAlmostEqual(v_dec, -6.5, delta=0.6)

        # 5. 无降水帧返回 204（全透明零开销）
        r_dry = self.client.get(
            f"/api/v1/meteo/tiles/ifs01/precipitation/20261231T0000/20261231T0600Z/5/26/12.webp?apikey={self.token}"
        )
        self.assertEqual(r_dry.status_code, 204)

        # 6. 超出东亚范围返回 204
        r_oob = self.client.get(
            f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/9/12.webp?apikey={self.token}"
        )
        self.assertEqual(r_oob.status_code, 204)

    def test_himawari_satellite_and_playground_tiles(self):
        # 葵花-9 卫星真彩色瓦片（免登录示例接口）
        r_sat = self.client.get(
            "/api/open-api/playground/tiles/himawari9/sat_truecolor/live/20261231030000/4/13/6.webp"
        )
        self.assertEqual(r_sat.status_code, 200)
        self.assertEqual(r_sat.headers["content-type"], "image/webp")
        self.assertEqual(r_sat.headers["x-tile-model"], "himawari9")
        self.assertIn("public", r_sat.headers["cache-control"])
        with Image.open(io.BytesIO(r_sat.content)) as im:
            self.assertEqual(im.size, (256, 256))

        # 卫星图层拒绝 mode=data
        r_bad = self.client.get(
            f"/api/v1/meteo/tiles/himawari9/sat_truecolor/live/20261231030000/4/13/6.png?mode=data&apikey={self.token}"
        )
        self.assertEqual(r_bad.status_code, 400)

    def test_internal_auth_subrequest_and_key_revocation_invalidation(self):
        # 模拟 Nginx auth_request 通过 X-Original-URI 传入 ?apikey=
        r_ok = self.client.get(
            "/api/_internal/tiles-auth",
            headers={
                "X-Nginx-Auth-Request": "1",
                "X-Original-URI": f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12.webp?apikey={self.token}",
            },
        )
        self.assertEqual(r_ok.status_code, 204)
        self.assertIn("x-ratelimit-limit-minute", r_ok.headers)

        # 吊销密钥后内存缓存立即失效，后续请求立刻 401
        self.assertTrue(open_api_store.revoke_key(self.user_id, self.key_record["id"]))
        r_revoked = self.client.get(
            "/api/_internal/tiles-auth",
            headers={
                "X-Nginx-Auth-Request": "1",
                "X-Original-URI": f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12.webp?apikey={self.token}",
            },
        )
        self.assertEqual(r_revoked.status_code, 401)

    def test_auto_model_fallback_to_grapes_when_ifs01_not_ready(self):
        # 清空 ifs01 模拟冷启动，准备本地 grapes 缓存验证平滑回退
        import shutil

        shutil.rmtree(self.ifs01_root, ignore_errors=True)
        g_dir = self.fc_root / "grapes" / "20261231T0000"
        g_dir.mkdir(parents=True, exist_ok=True)
        # 仅写状态与 0.npz（2880x1440 轻量常数）
        arr = np.full((1440, 2880), 15.0, dtype=np.float32)
        forecast_cache._write_compact_npz(g_dir / "0.npz", {"u": arr, "v": arr, "temperature": arr})
        st = {
            "model": "grapes",
            "run_time": "2026-12-31T00:00:00Z",
            "key": "20261231T0000",
            "times": ["2026-12-31T00:00Z"],
            "expected_times": ["2026-12-31T00:00Z"],
            "field_times": {"temperature": ["2026-12-31T00:00Z"], "wind": ["2026-12-31T00:00Z"]},
            "total": 1,
            "state": "ready",
            "error": None,
        }
        forecast_cache.write_json(g_dir / "published.json", st)
        forecast_cache.write_json(self.fc_root / "grapes" / "status.json", st)

        meta = self.client.get(
            f"/api/v1/meteo/tiles/meta?model=auto&layer=temperature&apikey={self.token}"
        ).json()
        self.assertEqual(meta["model"], "grapes")
        r_tile = self.client.get(
            f"/api/v1/meteo/tiles/grapes/temperature/20261231T0000/20261231T0000Z/5/26/12.webp?apikey={self.token}"
        )
        self.assertEqual(r_tile.status_code, 200)
        self.assertEqual(r_tile.headers["x-tile-model"], "grapes")

    def test_tile_rate_limit_nginx_403_mapping_and_batched_usage_flush(self):
        # 默认瓦片配额：3,600 张/分 · 200,000 张/日
        self.assertEqual(open_api_store.DEFAULT_TILE_RPM_LIMIT, 3600)
        self.assertEqual(open_api_store.DEFAULT_TILE_DAILY_LIMIT, 200_000)
        r_def = self.client.get(
            "/api/_internal/tiles-auth",
            headers={"X-Nginx-Auth-Request": "1", "Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(r_def.status_code, 204)
        self.assertEqual(r_def.headers["x-ratelimit-limit-minute"], "3600")
        self.assertEqual(r_def.headers["x-ratelimit-limit-day"], "200000")

        open_api_store.reset_rate_limit_state()

        # 触发瓦片 RPM 上限：对 Nginx auth_request 返回 403 + X-Tile-Auth-Error=ratelimit，直连返回 429
        with patch.object(open_api_store, "DEFAULT_TILE_RPM_LIMIT", 2):
            for _ in range(2):
                r_ok = self.client.get(
                    "/api/_internal/tiles-auth",
                    headers={"X-Nginx-Auth-Request": "1", "Authorization": f"Bearer {self.token}"},
                )
                self.assertEqual(r_ok.status_code, 204)
            r_nginx = self.client.get(
                "/api/_internal/tiles-auth",
                headers={"X-Nginx-Auth-Request": "1", "Authorization": f"Bearer {self.token}"},
            )
            self.assertEqual(r_nginx.status_code, 403)
            self.assertEqual(r_nginx.headers.get("x-tile-auth-error"), "ratelimit")
            r_direct = self.client.get(
                "/api/_internal/tiles-auth",
                headers={"Authorization": f"Bearer {self.token}"},
            )
            self.assertEqual(r_direct.status_code, 429)
            self.assertEqual(r_direct.headers.get("x-tile-auth-error"), "ratelimit")

        # 验证批量记账刷入 SQLite（api_usage_daily + api_request_logs）
        open_api_store.record_tile_usage_batched(
            api_key_id=self.key_record["id"],
            user_id=self.user_id,
            key_name="tile-test",
            summary="tile ifs01/temperature z=5",
            force_flush=True,
        )
        dash = open_api_store.user_dashboard(self.user_id)
        self.assertEqual(dash["summary"]["tile_rpm_limit"], 3600)
        self.assertEqual(dash["summary"]["tile_daily_limit"], 200_000)
        self.assertGreaterEqual(dash["summary"]["today_requests"], 3)
        self.assertTrue(any(log["endpoint"] == "/api/v1/meteo/tiles" for log in dash["logs"]))

    def test_tiles_only_key_scope_isolation_and_primary_token_preservation(self):
        primary = open_api_store.get_or_create_user_token(self.user_id)
        self.assertTrue(primary["token"].startswith("qc_live_"))

        tile_key = open_api_store.create_key(
            self.user_id,
            "官网地图前端",
            scope="tiles_only",
            allowed_referers="https://map.example.com/app, *.partner.cn, localhost:5173",
        )
        self.assertTrue(tile_key["token"].startswith("qc_tile_"))
        self.assertEqual(tile_key["scope"], "tiles_only")
        self.assertEqual(tile_key["allowed_referers"], ["map.example.com", "*.partner.cn", "localhost:5173"])
        self.assertEqual(tile_key["rpm_limit"], 3600)
        self.assertEqual(tile_key["daily_limit"], 200_000)

        # 获取或重置主全能 Token 不应受前端瓦片专用 Key 干扰，也不得吊销瓦片专用 Key
        self.assertEqual(open_api_store.get_or_create_user_token(self.user_id)["token"], primary["token"])
        rotated = open_api_store.reset_user_token(self.user_id)
        self.assertNotEqual(rotated["token"], primary["token"])
        self.assertTrue(rotated["token"].startswith("qc_live_"))

        tk = tile_key["token"]
        ok_headers = {"Referer": "https://map.example.com/dashboard"}
        # 1. 允许访问全部 /api/v1/meteo/tiles/*（catalog / meta / legend / XYZ 瓦片 / internal auth）
        self.assertEqual(
            self.client.get(f"/api/v1/meteo/tiles/catalog?apikey={tk}", headers=ok_headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/meteo/tiles/meta?model=auto&layer=temperature&apikey={tk}", headers=ok_headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/meteo/tiles/legend/temperature?apikey={tk}", headers=ok_headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12.webp?apikey={tk}",
                headers={"Origin": "https://sub.a.partner.cn"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                "/api/_internal/tiles-auth",
                headers={
                    "X-Nginx-Auth-Request": "1",
                    "X-Original-URI": f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12.webp?apikey={tk}",
                    "Origin": "http://localhost:5173",
                },
            ).status_code,
            204,
        )

        # 2. 严格禁止访问非瓦片 REST / MCP / 提权接口（一律 403）
        r_weather = self.client.get(f"/api/v1/meteo/weather?city=北京&apikey={tk}", headers=ok_headers)
        self.assertEqual(r_weather.status_code, 403)
        r_warn = self.client.get(f"/api/v1/meteo/warnings?apikey={tk}", headers=ok_headers)
        self.assertEqual(r_warn.status_code, 403)
        r_mcp = self.client.post(
            "/api/mcp",
            headers={"Authorization": f"Bearer {tk}", **ok_headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_meteo_catalog", "arguments": {}}},
        )
        self.assertEqual(r_mcp.status_code, 403)
        self.assertIsNone(open_api_store.identify_token_actor(tk))

    def test_referer_whitelist_anti_spoofing_and_live_cache_invalidation(self):
        tile_key = open_api_store.create_key(
            self.user_id,
            "白名单校验测试",
            scope="tiles_only",
            allowed_referers=["map.example.com", "*.partner.cn", "localhost:5173"],
        )
        tk = tile_key["token"]
        tile_url = f"/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/20261231T0300Z/5/26/12.webp?apikey={tk}"

        # 1. 无 Origin/Referer、null Origin、非白名单域名、后缀仿冒域名、裸主域、错端口一律 403 + X-Tile-Auth-Error=referer
        blocked_cases = [
            {},
            {"Origin": "null"},
            {"Referer": "https://evil.com/page"},
            {"Referer": "https://evil-partner.cn/page"},
            {"Referer": "https://partner.cn/page"},
            {"Origin": "http://localhost:3000"},
        ]
        for hdrs in blocked_cases:
            r_tile = self.client.get(tile_url, headers=hdrs)
            self.assertEqual(r_tile.status_code, 403, f"expected 403 for headers={hdrs}")
            self.assertEqual(r_tile.headers.get("x-tile-auth-error"), "referer")
            r_sub = self.client.get(
                "/api/_internal/tiles-auth",
                headers={"X-Nginx-Auth-Request": "1", "X-Original-URI": tile_url, **hdrs},
            )
            self.assertEqual(r_sub.status_code, 403, f"expected internal 403 for headers={hdrs}")
            self.assertEqual(r_sub.headers.get("x-tile-auth-error"), "referer")

        # 2. 更新白名单后立即刷新内存缓存（无需等待 30s TTL）
        updated = open_api_store.update_key(
            self.user_id,
            tile_key["id"],
            allowed_referers=["partner.cn", "localhost"],
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["allowed_referers"], ["partner.cn", "localhost"])
        self.assertEqual(self.client.get(tile_url, headers={"Referer": "https://partner.cn/map"}).status_code, 200)
        self.assertEqual(self.client.get(tile_url, headers={"Origin": "http://localhost:3000"}).status_code, 200)
        self.assertEqual(self.client.get(tile_url, headers={"Referer": "https://map.example.com/"}).status_code, 403)

        # 3. 清空白名单后允许无来源直连
        open_api_store.update_key(self.user_id, tile_key["id"], allowed_referers=[])
        self.assertEqual(self.client.get(tile_url).status_code, 200)

        # 4. 非法域名规则拒绝写入
        for bad in ("*", "*.com", "*.127.0.0.1", "user@example.com", "example.com:99999", "foo.*.example.com"):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad!r}"):
                open_api_store.normalize_allowed_referers(bad)

    def test_open_api_keys_http_crud_with_tiles_only_and_referers(self):
        from app.vpp import auth as vpp_auth

        sid = "test-tile-key-session-token"
        now_dt = datetime.now(timezone.utc)
        with vpp_store.db() as c:
            c.execute(
                "INSERT INTO sessions VALUES(?,?,?,?)",
                (vpp_auth.digest(sid), self.user_id, now_dt.isoformat(), (now_dt + timedelta(days=1)).isoformat()),
            )
        self.client.cookies.set(vpp_auth.COOKIE, sid)

        # 非法通配符返回 400
        r_bad = self.client.post(
            "/api/open-api/keys",
            json={"name": "Bad Key", "scope": "tiles_only", "allowed_referers": "*"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # 创建前端瓦片专用 Key
        r_create = self.client.post(
            "/api/open-api/keys",
            json={"name": "生产大屏地图", "scope": "tiles_only", "allowed_referers": "https://dash.example.com/, *.example.com"},
        )
        self.assertEqual(r_create.status_code, 200)
        created = r_create.json()
        self.assertEqual(created["scope"], "tiles_only")
        self.assertEqual(created["allowed_referers"], ["dash.example.com", "*.example.com"])
        self.assertTrue(created["token"].startswith("qc_tile_"))
        key_id = created["id"]

        # 查询列表返回明文 token（仅 tiles_only）与规范化白名单
        r_list = self.client.get("/api/open-api/keys")
        self.assertEqual(r_list.status_code, 200)
        items = [k for k in r_list.json()["keys"] if k["id"] == key_id]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["token"], created["token"])
        self.assertEqual(items[0]["allowed_referers"], ["dash.example.com", "*.example.com"])

        # 编辑白名单与停用
        r_patch = self.client.patch(
            f"/api/open-api/keys/{key_id}",
            json={"allowed_referers": "localhost", "status": "disabled"},
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["allowed_referers"], ["localhost"])
        self.assertEqual(r_patch.json()["status"], "disabled")
        # 停用后立即返回 401
        self.assertEqual(
            self.client.get(
                f"/api/v1/meteo/tiles/meta?apikey={created['token']}",
                headers={"Origin": "http://localhost:5173"},
            ).status_code,
            401,
        )

        # 删除密钥
        r_del = self.client.delete(f"/api/open-api/keys/{key_id}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(self.client.delete(f"/api/open-api/keys/{key_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
