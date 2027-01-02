"""东亚分钟级短临降水引擎、空间块点查、瓦片渲染、REST 与 MCP 接口回归测试。"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from app import precip_nowcast
from app.main import app
from app.open_api import api as open_api_routes
from app.open_api import tiles as tile_engine


def _make_gaussian_blob_hr(
    center_y: float,
    center_x: float,
    peak_mm_h: float = 12.0,
    sigma: float = 22.0,
) -> np.ndarray:
    """构造东亚 0.04° 网格上的合成高斯降水团（uint16, 0.1 mm/h）。"""
    h, w = precip_nowcast.HR_HEIGHT, precip_nowcast.HR_WIDTH
    arr = np.zeros((h, w), dtype=np.uint16)
    r0 = max(0, int(center_y - sigma * 4))
    r1 = min(h, int(center_y + sigma * 4) + 1)
    c0 = max(0, int(center_x - sigma * 4))
    c1 = min(w, int(center_x + sigma * 4) + 1)
    yy, xx = np.ogrid[r0:r1, c0:c1]
    dist2 = (yy - center_y) ** 2 + (xx - center_x) ** 2
    # 添加适度内部纹理，确保 Shi-Tomasi 可稳定检出角点特征
    texture = 1.0 + 0.25 * np.sin((yy - center_y) * 0.35) * np.cos((xx - center_x) * 0.35)
    vals = peak_mm_h * np.exp(-0.5 * dist2 / (sigma ** 2)) * texture
    arr[r0:r1, c0:c1] = np.clip(np.rint(np.maximum(vals, 0.0) / precip_nowcast.VALUE_SCALE), 0, 65535).astype(np.uint16)
    return arr


def _make_synthetic_nowcast_run(
    root: Path,
    *,
    base_dt: datetime | None = None,
    with_nwp: bool = True,
) -> dict:
    """构造包含实况、光流外推与（可选）NWP 融合的完整短临批次。"""
    if base_dt is None:
        base_dt = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
    obs_dir = root / "obs"
    obs_dir.mkdir(parents=True, exist_ok=True)

    # 3 帧相隔 10 分钟的平移雨团：向东 (+8 px/10m) 向北 (+4 px/10m)
    # 中心在 (lat ~ 31.2°N, lon ~ 121.5°E -> row ~ 781, col ~ 1413)
    obs_entries: list[tuple[datetime, Path]] = []
    for k in range(3):
        dt = base_dt - timedelta(minutes=(2 - k) * 10)
        arr = _make_gaussian_blob_hr(781.0 + k * 4.0, 1413.0 + k * 8.0, peak_mm_h=14.0, sigma=24.0)
        # 在另一侧 (lat ~ 23.1°N, lon ~ 113.3°E -> row ~ 578, col ~ 1208) 放一个将要移入目标点的雨团
        arr2 = _make_gaussian_blob_hr(570.0 + k * 4.0, 1184.0 + k * 8.0, peak_mm_h=6.5, sigma=18.0)
        merged = np.maximum(arr, arr2)
        p = obs_dir / f"{precip_nowcast._fmt_key(dt)}.u16.z"
        precip_nowcast.write_u16_frame(p, merged)
        obs_entries.append((dt, p))

    nwp_bundle = None
    if with_nwp:
        nwp_dir = root / "nwp_cache" / "ifs01_20261231T0000"
        nwp_dir.mkdir(parents=True, exist_ok=True)
        nwp_frames: dict[str, Path] = {}
        mr = np.zeros((precip_nowcast.MR_HEIGHT, precip_nowcast.MR_WIDTH), dtype=np.uint16)
        # 在上海周边与华南放置轻度 NWP 降水（单位 0.1 mm/h -> 25 = 2.5 mm/h）
        mr[280:340, 540:600] = 25
        # 在北京附近 (40°N, 116°E -> r=400, c=510) 仅在 +8h 后出现降雨，验证 2h 干但后续有雨的摘要
        mr_late = mr.copy()
        mr_late[390:415, 500:525] = 35
        nwp_base = base_dt.replace(minute=0, second=0, microsecond=0)
        for h_off in range(1, 56):
            for m_off in ((0, 30) if h_off <= 8 else (0,)):
                t = nwp_base + timedelta(hours=h_off, minutes=m_off)
                iso = precip_nowcast._fmt_iso_utc(t)
                p = nwp_dir / f"{precip_nowcast._fmt_key(t)}.u16.z"
                precip_nowcast.write_u16_frame(p, mr_late if h_off >= 8 else mr)
                nwp_frames[iso] = p
        nwp_bundle = ("ifs01", "20261231T0000", nwp_frames)

    return precip_nowcast._build_nowcast_run_sync(obs_entries, nwp_bundle)


def _clear_tile_caches() -> None:
    with tile_engine._FIELD_CACHE_LOCK:
        tile_engine._FIELD_CACHE.clear()
        tile_engine._FIELD_CACHE_BYTES = 0


class PrecipNowcastCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name) / "nowcast"
        self.p_root = patch.object(precip_nowcast, "root_dir", return_value=self.root)
        self.p_root.start()
        with precip_nowcast._CUBE_META_LOCK:
            precip_nowcast._CUBE_META_CACHE.clear()
        _clear_tile_caches()

    def tearDown(self) -> None:
        self.p_root.stop()
        with precip_nowcast._CUBE_META_LOCK:
            precip_nowcast._CUBE_META_CACHE.clear()
        _clear_tile_caches()
        self.tmpdir.cleanup()

    def test_u16_frame_roundtrip(self) -> None:
        path = self.root / "frames" / "sample.u16.z"
        arr = np.array([[0, 5, 123], [456, 0, 65535]], dtype=np.uint16)
        size = precip_nowcast.write_u16_frame(path, arr, scale=0.1)
        self.assertGreater(size, 0)
        loaded, scale = precip_nowcast.read_u16_frame(path)
        self.assertAlmostEqual(scale, 0.1, places=5)
        np.testing.assert_array_equal(loaded, arr)

    def test_spatial_cube_bilinear_and_block_boundary(self) -> None:
        grid = {
            "width": 120,
            "height": 110,
            "lon0": 100.0,
            "lat0": 20.0,
            "dx": 0.1,
            "dy": 0.1,
            "value_scale": 0.1,
        }
        frame_paths: list[Path] = []
        times = ["2026-12-31T10:00Z", "2026-12-31T10:05Z", "2026-12-31T10:10Z"]
        yy, xx = np.meshgrid(np.arange(110, dtype=np.float32), np.arange(120, dtype=np.float32), indexing="ij")
        for ti in range(len(times)):
            # 线性物理场：value(mm/h) = 0.1 * (y + x + 10 * t)
            u16 = np.rint(yy + xx + 10.0 * ti).astype(np.uint16)
            fp = self.root / f"f_{ti}.u16.z"
            precip_nowcast.write_u16_frame(fp, u16, scale=0.1)
            frame_paths.append(fp)

        cube_path = self.root / "test_cube.bin"
        precip_nowcast.build_spatial_cube(cube_path, frame_paths, times, grid, block_h=50, block_w=50, band_blocks=2)

        # 精确测试跨越 block_h=50 / block_w=50 边界的插值点 (y=49.5, x=49.5 -> lat=24.95, lon=104.95)
        out_times, vals = precip_nowcast.sample_spatial_cube_point(cube_path, lon=104.95, lat=24.95)
        self.assertEqual(out_times, times)
        expected = np.array([9.9, 10.9, 11.9], dtype=np.float32)
        np.testing.assert_allclose(vals, expected, atol=1e-2)

    def test_motion_field_tracks_translating_rain_blob_and_handles_dry_sky(self) -> None:
        # 1. 全晴空场景必须安全返回零速度且 0 特征点
        dry = np.zeros((precip_nowcast.HR_HEIGHT, precip_nowcast.HR_WIDTH), dtype=np.uint16)
        vy0, vx0, n0 = precip_nowcast.estimate_motion_field([dry, dry])
        self.assertEqual(n0, 0)
        self.assertEqual(float(np.abs(vy0).max()), 0.0)
        self.assertEqual(float(np.abs(vx0).max()), 0.0)

        # 2. 向东 (+8 px/10m -> +4 px/5m) 向北 (+4 px/10m -> +2 px/5m) 平移雨团
        f0 = _make_gaussian_blob_hr(750.0, 1200.0, peak_mm_h=15.0, sigma=28.0)
        f1 = _make_gaussian_blob_hr(754.0, 1208.0, peak_mm_h=15.0, sigma=28.0)
        f2 = _make_gaussian_blob_hr(758.0, 1216.0, peak_mm_h=15.0, sigma=28.0)
        vy, vx, n_feat = precip_nowcast.estimate_motion_field([f0, f1, f2], obs_step_minutes=10.0, target_step_minutes=5.0)
        self.assertGreater(n_feat, 10)
        # 在雨团中心对应的粗网格附近，vx 应接近 +4.0 px/5m，vy 应接近 +2.0 px/5m
        cy = int(round(754.0 / precip_nowcast.HR_HEIGHT * (vy.shape[0] - 1)))
        cx = int(round(1208.0 / precip_nowcast.HR_WIDTH * (vy.shape[1] - 1)))
        self.assertGreater(float(vx[cy, cx]), 2.0)
        self.assertLess(float(vx[cy, cx]), 6.0)
        self.assertGreater(float(vy[cy, cx]), 0.8)
        self.assertLess(float(vy[cy, cx]), 3.5)

    def test_bidirectional_morph_moves_rain_smoothly(self) -> None:
        h, w = 80, 100
        yy, xx = np.ogrid[:h, :w]
        a = (10.0 * np.exp(-((yy - 40) ** 2 + (xx - 30) ** 2) / 50.0)).astype(np.float32)
        b = (10.0 * np.exp(-((yy - 40) ** 2 + (xx - 50) ** 2) / 50.0)).astype(np.float32)
        vy_ab = np.zeros((10, 10), dtype=np.float32)
        vx_ab = np.full((10, 10), 20.0, dtype=np.float32)
        vy_ba = np.zeros((10, 10), dtype=np.float32)
        vx_ba = np.full((10, 10), -20.0, dtype=np.float32)
        mid = precip_nowcast.advect_field_bidirectional_morph(a, b, vy_ab, vx_ab, vy_ba, vx_ba, 0.5)
        # 中间帧峰值应精确位于 x=40（而非普通线性插值的双峰鬼影）
        peak_y, peak_x = np.unravel_index(int(np.argmax(mid)), mid.shape)
        self.assertEqual(peak_y, 40)
        self.assertAlmostEqual(peak_x, 40, delta=1)
        self.assertGreater(float(mid[40, 40]), 8.5)

    def test_decode_rrqpe_ea_u16_flips_south_to_north_and_masks_fill(self) -> None:
        import h5py

        buf = io.BytesIO()
        with h5py.File(buf, "w") as f:
            # 按真实维度 (6501, 18000) 建立 chunked + gzip 稀疏数据集（全 0 压缩体积 <50 KB）
            ds = f.create_dataset(
                "RRQPE",
                shape=(6501, 18000),
                dtype="int16",
                chunks=(250, 500),
                compression="gzip",
                fillvalue=-9990,
            )
            ds.attrs["_FillValue"] = np.array([-9990], dtype="int16")
            # 北侧角点 raw[499:501, 12249:12251] (约 60°N, 65°E) 置 100 (10.0 mm/h)
            ds[499:501, 12249:12251] = 100
            # 南侧角点 raw[3501:3503, 16501:16503] (约 0°N, 150°E) 置 40 (4.0 mm/h)
            ds[3501:3503, 16501:16503] = 40

        u16 = precip_nowcast._decode_rrqpe_ea_u16(buf.getvalue())
        self.assertEqual(u16.shape, (precip_nowcast.HR_HEIGHT, precip_nowcast.HR_WIDTH))
        # 南向北翻转后：[0, -1] 为 0°N 150°E -> 40；[-1, 0] 为 60°N 65°E -> 100；其余 _FillValue 应被置 0
        self.assertEqual(int(u16[0, -1]), 40)
        self.assertEqual(int(u16[-1, 0]), 100)
        self.assertEqual(int(u16[500, 500]), 0)

    def test_chinese_summary_variants(self) -> None:
        # 1. 当前下雨且 25 分钟后停
        vals_stop = [2.0] * 25 + [0.0] * 95
        s1, st1, sp1, pk1, _ = precip_nowcast._build_chinese_summary(vals_stop, [])
        self.assertIn("渐止", s1)
        self.assertEqual(st1, 0)
        self.assertEqual(sp1, 25)
        self.assertAlmostEqual(pk1, 2.0, places=2)

        # 2. 当前无雨，30 分钟后下雨并持续 20 分钟
        vals_later = [0.0] * 30 + [3.2] * 20 + [0.0] * 70
        s2, st2, sp2, pk2, _ = precip_nowcast._build_chinese_summary(vals_later, [])
        self.assertIn("30 分钟后开始", s2)
        self.assertEqual(st2, 30)
        self.assertEqual(sp2, 50)
        self.assertAlmostEqual(pk2, 3.2, places=2)

        # 3. 2 小时无雨，但 5 小时后 NWP 有中雨（兼容无 time 字段的旧结构）
        vals_dry = [0.0] * 120
        hourly = [{"rain_rate_mm_h": 0.0}, {"rain_rate_mm_h": 0.0}, {"rain_rate_mm_h": 4.2}]
        s3, st3, sp3, _, _ = precip_nowcast._build_chinese_summary(vals_dry, hourly)
        self.assertIn("约 5 小时后可能有中雨", s3)
        self.assertIsNone(st3)
        self.assertIsNone(sp3)

        # 4. 含完整 0–48h 时间戳时按真实时间差计算，且跳过前 2h 避免与分钟级矛盾
        anchor = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)
        hourly_ts = [
            {"time": "2027-01-01T14:00Z", "rain_rate_mm_h": 0.3},
            {"time": "2027-01-01T15:00Z", "rain_rate_mm_h": 0.3},
            {"time": "2027-01-01T16:00Z", "rain_rate_mm_h": 0.0},
            {"time": "2027-01-01T17:00Z", "rain_rate_mm_h": 0.0},
            {"time": "2027-01-01T18:00Z", "rain_rate_mm_h": 4.2},
        ]
        s4, _, _, _, _ = precip_nowcast._build_chinese_summary(vals_dry, hourly_ts, anchor_dt=anchor)
        self.assertIn("约 4 小时后可能有中雨", s4)

    def test_odd_minute_obs_anchors_to_now_and_continuous_48_integer_hours(self) -> None:
        # 复现真实场景：北京时间 22:00 (14:00Z) 查询，最新卫星实况滞后 40 分钟为 21:20 (13:20Z)
        obs_dt = datetime(2027, 1, 1, 13, 20, tzinfo=timezone.utc)
        _make_synthetic_nowcast_run(self.root, base_dt=obs_dt, with_nwp=True)

        now_2200 = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)
        res = precip_nowcast.query_point_nowcast(longitude=122.1, latitude=31.5, now_utc=now_2200)

        # 1. 分钟级与 5 分钟序列必须锚定到当前真实分钟 14:00Z（22:00 BJT），而非滞后的 13:20Z
        self.assertEqual(res["obs_time"], "2027-01-01T13:20Z")
        self.assertEqual(res["anchor_time"], "2027-01-01T14:00Z")
        self.assertEqual(len(res["minutely"]), 120)
        self.assertEqual(res["minutely"][0]["time"], "2027-01-01T14:00Z")
        self.assertEqual(res["minutely"][-1]["time"], "2027-01-01T15:59Z")
        self.assertEqual(len(res["step_5m"]), 25)
        self.assertEqual(res["step_5m"][0]["time"], "2027-01-01T14:00Z")
        self.assertEqual(res["step_5m"][-1]["time"], "2027-01-01T16:00Z")

        # 2. hourly_48h 必须从当前整点 14:00Z 起连续 48 个整点小时，零跳小时、零 :20/:40 混排断层
        h48 = res["hourly_48h"]
        self.assertEqual(len(h48), 48)
        self.assertEqual(h48[0]["time"], "2027-01-01T14:00Z")
        self.assertEqual(h48[0]["phase"], "nowcast")
        prev_dt = None
        for item in h48:
            dt = precip_nowcast._parse_iso_utc(item["time"])
            self.assertIsNotNone(dt)
            assert dt is not None
            self.assertEqual(dt.minute, 0, f"出现非整点时间戳: {item['time']}")
            if prev_dt is not None:
                self.assertEqual((dt - prev_dt).total_seconds(), 3600.0)
            prev_dt = dt
        # 包含完整三阶段衔接：nowcast -> blend -> nwp
        self.assertEqual({item["phase"] for item in h48}, {"nowcast", "blend", "nwp"})

        # 3. 小时中段查询（22:25 BJT = 14:25Z）：minutely 从 14:25Z 起，hourly_48h 仍从当小时整点 14:00Z 起
        now_2225 = datetime(2027, 1, 1, 14, 25, tzinfo=timezone.utc)
        res_mid = precip_nowcast.query_point_nowcast(longitude=116.4, latitude=39.9, now_utc=now_2225)
        self.assertEqual(res_mid["minutely"][0]["time"], "2027-01-01T14:25Z")
        self.assertEqual(len(res_mid["hourly_48h"]), 48)
        self.assertEqual(res_mid["hourly_48h"][0]["time"], "2027-01-01T14:00Z")
        # 北京在 nwp_base + 8h = 21:00Z 起出现 3.5 mm/h 降水，距 14:25Z 约 7 小时
        self.assertIn("约 7 小时后可能有中雨", res_mid["summary"])

    def test_nwp_ir_qc_suppresses_dry_zone_false_rain_and_preserves_convective_and_nwp_rain(self) -> None:
        ref_dt = datetime(2027, 1, 2, 14, 30, tzinfo=timezone.utc)
        nwp_dir = self.root / "nwp_qc_test"
        nwp_dir.mkdir(parents=True, exist_ok=True)

        # 构造 MR 网格：仅在 (31°N, 121°E -> r=310, c=560) 附近有 0.5 mm/h NWP 降水；重庆 (29.6°N, 106.5°E) 与华南均 0.0
        mr = np.zeros((precip_nowcast.MR_HEIGHT, precip_nowcast.MR_WIDTH), dtype=np.uint16)
        mr[308:313, 558:563] = 5  # 0.5 mm/h
        p_nwp = nwp_dir / "20270102T1500.u16.z"
        precip_nowcast.write_u16_frame(p_nwp, mr)
        dry_w = precip_nowcast._build_nwp_dry_weight_mr({"2027-01-02T15:00Z": p_nwp}, ref_dt)
        self.assertIsNotNone(dry_w)

        raw = np.zeros((precip_nowcast.HR_HEIGHT, precip_nowcast.HR_WIDTH), dtype=np.uint16)
        # 1. 重庆干区冬季冷卷云假雨 2.1 mm/h (raw=21) -> 必须被置零
        r_cq = int(round((29.56 - precip_nowcast.HR_LAT0) / precip_nowcast.HR_STEP))
        c_cq = int(round((106.55 - precip_nowcast.HR_LON0) / precip_nowcast.HR_STEP))
        raw[r_cq, c_cq] = 21
        # 2. 干区真实局地强对流核心 8.5 mm/h (raw=85) -> 必须 100% 保留
        r_conv = int(round((24.0 - precip_nowcast.HR_LAT0) / precip_nowcast.HR_STEP))
        c_conv = int(round((112.0 - precip_nowcast.HR_LON0) / precip_nowcast.HR_STEP))
        raw[r_conv, c_conv] = 85
        # 3. 上海 NWP 降水支撑区内的层状小雨 1.5 mm/h (raw=15) -> 必须 100% 保留
        r_sh = int(round((31.0 - precip_nowcast.HR_LAT0) / precip_nowcast.HR_STEP))
        c_sh = int(round((121.0 - precip_nowcast.HR_LON0) / precip_nowcast.HR_STEP))
        raw[r_sh, c_sh] = 15

        cleaned = precip_nowcast._apply_nwp_ir_qc_u16(raw, dry_w)
        self.assertEqual(int(cleaned[r_cq, c_cq]), 0)
        self.assertEqual(int(cleaned[r_conv, c_conv]), 85)
        self.assertEqual(int(cleaned[r_sh, c_sh]), 15)

    def test_hourly_48h_first_bar_never_leaks_past_rain_or_0_1_dry_label(self) -> None:
        # 模拟 22:30 (14:30Z) 时某点有雨，但在 22:55 (14:55Z) 查询时该雨已移走、当前无雨
        obs_dt = datetime(2027, 1, 2, 14, 30, tzinfo=timezone.utc)
        run_dir = self.root / "runs" / "20270102T1430"
        run_dir.mkdir(parents=True, exist_ok=True)

        # 构造简单 hr_cube：14:30Z=2.0mm/h, 14:35Z..14:50Z 渐弱到 0.0, 14:55Z..16:30Z 全 0.0
        times_hr = [precip_nowcast._fmt_iso_utc(obs_dt + timedelta(minutes=5 * i)) for i in range(25)]
        paths_hr: list[Path] = []
        vals_seq = [20, 15, 10, 5, 1] + [0] * 20  # 0.1 mm/h 单位 -> 14:50Z=0.1, 14:55Z=0.0
        for i, v_u16 in enumerate(vals_seq):
            arr = np.full((precip_nowcast.HR_HEIGHT, precip_nowcast.HR_WIDTH), v_u16, dtype=np.uint16)
            fp = run_dir / f"t_{i:02d}.u16.z"
            precip_nowcast.write_u16_frame(fp, arr)
            paths_hr.append(fp)
        hr_cube = run_dir / "hr_cube.bin"
        precip_nowcast.build_spatial_cube(hr_cube, paths_hr, times_hr, precip_nowcast.GRID_META_HR, band_blocks=6)
        precip_nowcast.write_json(
            precip_nowcast._status_path(),
            {
                "state": "ready",
                "key": "20270102T1430",
                "obs_time": times_hr[0],
                "hr_cube": "runs/20270102T1430/hr_cube.bin",
                "nwp_cube": None,
                "phases": {},
            },
        )

        # 在 22:55 (14:55Z) 查询：过去 22:30-22:50 的雨不能污染 22:00 首柱，且当前无雨不能四舍五入成 0.1
        res = precip_nowcast.query_point_nowcast(
            longitude=106.5505,
            latitude=29.5638,
            now_utc=datetime(2027, 1, 2, 14, 55, tzinfo=timezone.utc),
        )
        self.assertFalse(res["current"]["is_raining"])
        self.assertEqual(res["current"]["rain_rate_mm_h"], 0.0)
        self.assertEqual(res["hourly_48h"][0]["time"], "2027-01-02T14:00Z")
        self.assertEqual(res["hourly_48h"][0]["rain_rate_mm_h"], 0.0)


class PrecipNowcastEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmpdir.name) / "nowcast"
        cls.p_root = patch.object(precip_nowcast, "root_dir", return_value=cls.root)
        cls.p_root.start()
        with precip_nowcast._CUBE_META_LOCK:
            precip_nowcast._CUBE_META_CACHE.clear()
        _clear_tile_caches()
        cls.payload = _make_synthetic_nowcast_run(cls.root, with_nwp=True)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.p_root.stop()
        with precip_nowcast._CUBE_META_LOCK:
            precip_nowcast._CUBE_META_CACHE.clear()
        _clear_tile_caches()
        cls.tmpdir.cleanup()

    def test_build_run_timeline_and_cubes_ready(self) -> None:
        st = precip_nowcast.read_status()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["key"], "20261231T1000")
        self.assertEqual(st["obs_time"], "2026-12-31T10:00Z")
        self.assertEqual(st["nwp_source"], "ifs01")
        # 3 obs + 24 nowcast (5m) + 8 blend (30m) + 48 nwp (1h) = 83 帧
        self.assertEqual(st["frame_count"], 83)
        self.assertGreaterEqual(st["horizon_hours"], 54)
        self.assertTrue((self.root / st["hr_cube"]).exists())
        self.assertTrue((self.root / st["nwp_cube"]).exists())

        # 确认阶段标签覆盖全部 4 个阶段
        phases = set(st["phases"].values())
        self.assertEqual(phases, {"obs", "nowcast", "blend", "nwp"})

    def test_query_point_nowcast_rain_and_bounds(self) -> None:
        # 命中上海附近雨团中心 (~31.5°N, ~122.1°E)
        res = precip_nowcast.query_point_nowcast(longitude=122.1, latitude=31.5)
        self.assertEqual(res["resolution_km"], 4)
        self.assertEqual(len(res["minutely"]), 120)
        self.assertEqual(len(res["step_5m"]), 25)
        self.assertGreaterEqual(len(res["hourly_48h"]), 40)
        self.assertTrue(res["current"]["is_raining"])
        self.assertGreater(res["stats_2h"]["peak_mm_h"], 5.0)
        self.assertGreater(res["stats_2h"]["accumulated_mm"], 0.5)

        # 北京附近当前无雨但 +8h NWP 有雨 -> 给出前瞻提示
        bj = precip_nowcast.query_point_nowcast(longitude=116.4, latitude=39.9)
        self.assertFalse(bj["current"]["is_raining"])
        self.assertIn("无明显降水", bj["summary"])
        self.assertIn("小时后", bj["summary"])

        # 超出东亚边界必须抛 ValueError
        with self.assertRaises(ValueError):
            precip_nowcast.query_point_nowcast(longitude=10.0, latitude=48.0)

    def test_tile_engine_catalog_meta_and_render(self) -> None:
        catalog = tile_engine.build_tiles_catalog("https://meteo.weishenai.cn")
        model_ids = [m["id"] for m in catalog["models"]]
        layer_ids = [l["layer"] for l in catalog["layers"]]
        self.assertIn("nowcast", model_ids)
        self.assertIn("precip_nowcast", layer_ids)

        meta = tile_engine.build_tiles_meta("https://meteo.weishenai.cn", model="nowcast", layer="precip_nowcast")
        self.assertEqual(meta["model"], "nowcast")
        self.assertEqual(meta["layer"], "precip_nowcast")
        self.assertEqual(meta["default_ts"], "20261231T1000Z")
        self.assertTrue(any(t.get("phase") == "nowcast" for t in meta["times"]))
        self.assertTrue(any(t.get("phase") == "blend" for t in meta["times"]))
        self.assertTrue(any(t.get("phase") == "nwp" for t in meta["times"]))

        # 覆盖上海雨团的 z=4, x=13, y=6 瓦片：visual WebP 非空
        res_vis = tile_engine.render_tile(
            model="nowcast",
            layer="precip_nowcast",
            run="latest",
            ts="latest",
            z=4,
            x=13,
            y=6,
            ext="webp",
            mode="visual",
        )
        self.assertIsNotNone(res_vis)
        assert res_vis is not None
        self.assertEqual(res_vis.content_type, "image/webp")
        im_vis = Image.open(io.BytesIO(res_vis.body))
        self.assertEqual(im_vis.size, (256, 256))

        # 同瓦片 data 模式（16-bit PNG），解码像素值应 > 0
        res_data = tile_engine.render_tile(
            model="nowcast",
            layer="precip_nowcast",
            run="20261231T1000",
            ts="20261231T1000Z",
            z=4,
            x=13,
            y=6,
            ext="png",
            mode="data",
        )
        self.assertIsNotNone(res_data)
        assert res_data is not None
        self.assertEqual(res_data.headers["X-Data-Encoding"], "rg16-linear")
        im_data = np.asarray(Image.open(io.BytesIO(res_data.body)))
        self.assertGreater(int(im_data[:, :, 3].max()), 0)

        # 远离东亚的瓦片 (z=4, x=2, y=5) 返回 None (204)
        res_empty = tile_engine.render_tile(
            model="nowcast",
            layer="precip_nowcast",
            run="latest",
            ts="latest",
            z=4,
            x=2,
            y=5,
            ext="webp",
            mode="visual",
        )
        self.assertIsNone(res_empty)

    def test_rest_playground_homepage_and_mcp_endpoints(self) -> None:
        key_info = {"id": 9, "user_id": 2, "name": "nowcast-test"}
        recorded: list[dict] = []

        # 1. 首页免登录点查 /api/nowcast/point
        r_home = self.client.get("/api/nowcast/point", params={"latitude": 31.5, "longitude": 122.1})
        self.assertEqual(r_home.status_code, 200)
        self.assertEqual(len(r_home.json()["minutely"]), 120)

        # 越界坐标返回 400
        r_oob = self.client.get("/api/nowcast/point", params={"latitude": 51.5, "longitude": -0.1})
        self.assertEqual(r_oob.status_code, 400)

        # 2. Playground 免登录 /api/open-api/playground/nowcast
        r_pg = self.client.get("/api/open-api/playground/nowcast", params={"city": "上海"})
        self.assertEqual(r_pg.status_code, 200)
        pg_body = r_pg.json()
        self.assertIn("上海", pg_body["location"]["display_name"])
        self.assertEqual(len(pg_body["minutely"]), 120)

        # 3. 正式开放 API /api/v1/meteo/nowcast
        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", side_effect=lambda **kw: recorded.append(kw)
        ):
            r_v1 = self.client.get(
                "/api/v1/meteo/nowcast",
                params={"city": "北京"},
                headers={"Authorization": "Bearer qc_live_test"},
            )
        self.assertEqual(r_v1.status_code, 200)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["endpoint"], "/api/v1/meteo/nowcast")
        self.assertEqual(recorded[0]["status_code"], 200)

        # 4. MCP tools/list 包含 get_precipitation_nowcast，tools/call 可正常执行
        r_list = self.client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(r_list.status_code, 200)
        tool_names = [t["name"] for t in r_list.json()["result"]["tools"]]
        self.assertIn("get_precipitation_nowcast", tool_names)

        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", return_value=None
        ):
            r_call = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_precipitation_nowcast", "arguments": {"city": "上海"}},
                },
            )
        self.assertEqual(r_call.status_code, 200)
        mcp_res = r_call.json()["result"]
        self.assertFalse(mcp_res.get("isError"))
        parsed = json.loads(mcp_res["content"][0]["text"])
        self.assertIn("summary", parsed)
        self.assertIn("step_5m", parsed)

    def test_web_module_does_not_eagerly_import_h5py(self) -> None:
        # 校验模块顶层加载不会强依赖 h5py（保障 Web 容器内存不膨胀）
        src = Path(precip_nowcast.__file__).read_text(encoding="utf-8")
        top_part = src.split("def _decode_rrqpe_ea_u16", 1)[0]
        self.assertNotIn("import h5py", top_part)


if __name__ == "__main__":
    unittest.main()
