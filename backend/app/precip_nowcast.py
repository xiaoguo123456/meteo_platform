"""东亚（含中国）分钟级短临降水引擎：NOAA RRQPE GLB-5 + 纯 SciPy 光流外推 + NWP 56 小时无缝融合。

核心设计：
1. 数据源：NOAA Enterprise Rain Rate (RRQPE) GLB-5 匿名 AWS S3（noaa-enterprise-rainrate-pds），
   每 10 分钟一帧，原生 0.02° 2×2 降采样至 0.04°（~4 km），裁剪东亚统一范围（65°E–150°E, 0°N–60°N，
   南向北存储，与 ecmwf_ifs01_ea / open_api.tiles 保持一致坐标系）；
2. 纯 NumPy + SciPy 零 OpenCV 依赖：金字塔 Lucas-Kanade 稀疏特征追踪 + IDW 平滑引导流场 +
   分条流式半拉格朗日平流，Worker 单轮内存峰值受控于 <150 MiB，CPU 耗时 ~10 秒；
3. 56 小时无缝时间轴：
   - 过去 2h（10 分钟，12 帧，0.04°）：NOAA RRQPE 实况观测；
   - 未来 0–2h（5 分钟，24 帧，0.04°）：光流外推（90–120m 轻度融合 NWP）；
   - 未来 2.5–6h（30 分钟，8 帧，0.1°）：余弦权重从外推平滑过渡至 NWP；
   - 未来 7–54h（1 小时，48 帧，0.1°）：本地 ECMWF IFS 9km（回退 GRAPES/IFS25）双向光流补帧；
4. 空间分块时序索引（cube.bin）：Web 进程查询任意经纬度未来 120 分钟逐分钟降水仅需 seek 解压单个
   ~15 KB 空间块，延迟 <2 ms 且不增加 Web 进程内存压力，且 Web 进程绝不导入 h5py。
"""
from __future__ import annotations

import asyncio
import gc
import json
import logging
import math
import os
import re
import shutil
import struct
import threading
import xml.etree.ElementTree as ET
import zlib
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.ndimage import gaussian_filter, map_coordinates, maximum_filter
from scipy.spatial import cKDTree

from .config import get_settings
from .forecast_cache import write_json
from .runtime import trim_process_memory

log = logging.getLogger("app.precip_nowcast")

# ── S3 数据源与轮询参数 ───────────────────────────────────────────────────────────

RRQPE_S3_BASE = os.getenv(
    "NOWCAST_RRQPE_S3_BASE",
    "https://noaa-enterprise-rainrate-pds.s3.amazonaws.com",
).rstrip("/")
RRQPE_PREFIX = "BLEND/RainRate-Blend-INST"
_S3_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
_GLB5_SCAN_RE = re.compile(r"RRQPE-INST-GLB-5_v\d+r\d+_blend_s(\d{12})\d*_e(\d{12})\d*_c(\d{12})")

POLL_SECONDS = max(60, int(os.getenv("NOWCAST_POLL_SECONDS", "300")))
OLD_RUN_GRACE_SECONDS = max(300, int(os.getenv("NOWCAST_OLD_RUN_GRACE_SECONDS", "1200")))
OBS_KEEP_FRAMES = 14        # 保留近 14 帧观测（>2 小时，含历史展示 + 光流输入）
OBS_TIMELINE_FRAMES = 12    # 时间轴展示过去 2 小时（12 × 10 分钟）
NOWCAST_STEP_MINUTES = 5
NOWCAST_STEPS = 24          # 0–2 小时每 5 分钟（24 帧）
BLEND_END_HOURS = 6
NWP_HORIZON_HOURS = 54      # 过去 2h + 未来 54h = 56 小时无缝演变

# ── 东亚双分辨率网格定义（均按南向北存储，严格覆盖 65°E–150°E, 0°N–60°N） ─────────

EAST_ASIA_WEST = 65.0
EAST_ASIA_SOUTH = 0.0
EAST_ASIA_EAST = 150.0
EAST_ASIA_NORTH = 60.0

# NOAA GLB-5 原生 0.02° 网格：lat = 70.0 - row * 0.02, lon = -180.0 + col * 0.02
# 截取 [499:3503, 12249:16503] -> 3004 × 4254 -> 2×2 块均值 -> 1502 × 2127 (0.04° ~4 km)
# 上下翻转南向北后：lat0 = -0.03 .. 60.01，lon0 = 64.99 .. 150.03，严密包裹东亚边界。
_RAW_R0, _RAW_R1 = 499, 3503
_RAW_C0, _RAW_C1 = 12249, 16503
HR_HEIGHT = (_RAW_R1 - _RAW_R0) // 2   # 1502
HR_WIDTH = (_RAW_C1 - _RAW_C0) // 2    # 2127
HR_STEP = 0.04
HR_LAT0 = -0.03
HR_LON0 = 64.99
VALUE_SCALE = 0.1                      # uint16 存储单位：0.1 mm/h（精度 0.1，上限 6553.5 mm/h）

GRID_META_HR: dict[str, Any] = {
    "width": HR_WIDTH,
    "height": HR_HEIGHT,
    "lon0": HR_LON0,
    "lat0": HR_LAT0,
    "dx": HR_STEP,
    "dy": HR_STEP,
    "value_scale": VALUE_SCALE,
}

# 中分辨率 0.1° 网格（与 ecmwf_ifs01_ea.GRID_META 完全一致，用于 2.5–54h 融合与演变）
MR_HEIGHT = 601
MR_WIDTH = 851
MR_STEP = 0.1
MR_LAT0 = 0.0
MR_LON0 = 65.0

GRID_META_MR: dict[str, Any] = {
    "width": MR_WIDTH,
    "height": MR_HEIGHT,
    "lon0": MR_LON0,
    "lat0": MR_LAT0,
    "dx": MR_STEP,
    "dy": MR_STEP,
    "value_scale": VALUE_SCALE,
}

_FRAME_MAGIC = b"QCN1"
_FRAME_HDR_STRUCT = struct.Struct("<4sHHff")
_CUBE_MAGIC = b"QCC1"
_CUBE_PREAMBLE = struct.Struct("<4sI")
_CUBE_ENTRY = struct.Struct("<QI")
_BLOCK_H = 50
_BLOCK_W = 50

SYNC_STATE: dict[str, Any] = {
    "active_run": None,
    "obs_time": None,
    "nwp_source": None,
    "frame_count": 0,
    "last_error": None,
    "updated_at": None,
}

# Web 侧轻量元数据缓存（仅保存 cube 文件头与偏移索引，每份 ~20 KB，严格有界）
_CUBE_META_LOCK = threading.Lock()
_CUBE_META_CACHE: OrderedDict[tuple[str, int], tuple[dict[str, Any], bytes, int]] = OrderedDict()
_CUBE_META_MAX = 4


# ── 目录与状态读写 ────────────────────────────────────────────────────────────────

def root_dir() -> Path:
    custom = os.getenv("NOWCAST_DATA_DIR")
    if custom:
        return Path(custom)
    return get_settings().data_dir / "nowcast"


def _status_path() -> Path:
    return root_dir() / "status.json"


def _obs_dir() -> Path:
    return root_dir() / "obs"


def _runs_dir() -> Path:
    return root_dir() / "runs"


def _nwp_cache_dir() -> Path:
    return root_dir() / "nwp_cache"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _parse_iso_utc(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(str(iso_str).strip().replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _fmt_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _fmt_key(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M")


def read_status() -> dict[str, Any]:
    disk = _read_json(_status_path())
    if not disk:
        return {
            "model": "nowcast",
            "source": "noaa-rrqpe-glb5",
            "run_time": None,
            "obs_time": None,
            "key": None,
            "times": [],
            "field_times": {"precip_nowcast": []},
            "phases": {},
            "nwp_source": None,
            "frame_count": 0,
            "state": "syncing",
            "error": SYNC_STATE.get("last_error"),
            "grid": dict(GRID_META_HR),
        }
    return disk


def read_run_status(run_key: str | None = None) -> dict[str, Any]:
    """读取当前发布批次或宽限期内保留的上一批次状态。"""
    active = read_status()
    if not run_key or run_key in ("latest", "live", active.get("key"), active.get("run_time")):
        return active
    clean = str(run_key).strip()
    if len(clean) == 13 and "T" in clean and clean.replace("T", "").isdigit():
        folder_key = clean
    else:
        dt = _parse_iso_utc(clean)
        if dt is None:
            raise ValueError("短临降水批次格式无效")
        folder_key = _fmt_key(dt)
    if folder_key == active.get("key"):
        return active
    retained = _read_json(_runs_dir() / folder_key / "published.json")
    if retained and retained.get("key") == folder_key:
        return retained
    raise ValueError("短临降水批次已更新，请刷新时间轴")


# ── 紧凑二进制帧（.u16.z）与空间分块时序索引（cube.bin） ────────────────────────────

def write_u16_frame(path: Path, arr_u16: np.ndarray, scale: float = VALUE_SCALE) -> int:
    """将 2D uint16 数组压缩写入紧凑 .u16.z 文件（原子替换），返回压缩字节数。"""
    arr = np.ascontiguousarray(arr_u16, dtype=np.uint16)
    h, w = arr.shape
    header = _FRAME_HDR_STRUCT.pack(_FRAME_MAGIC, h, w, float(scale), 0.0)
    payload = zlib.compress(header + arr.tobytes(), level=4)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)
    return len(payload)


def read_u16_frame(path: Path) -> tuple[np.ndarray, float]:
    """读取 .u16.z 紧凑帧，返回 (uint16 2D 数组, value_scale)。"""
    raw = zlib.decompress(path.read_bytes())
    magic, h, w, scale, _ = _FRAME_HDR_STRUCT.unpack_from(raw, 0)
    if magic != _FRAME_MAGIC:
        raise ValueError(f"无效的短临帧文件头: {path.name}")
    arr = np.frombuffer(raw, dtype=np.uint16, offset=_FRAME_HDR_STRUCT.size).reshape((h, w)).copy()
    return arr, float(scale)


def load_frame_for_tiles(run_key: str | None, valid_time: str) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """按需加载指定短临批次与时刻的 uint16 数组及网格元数据，供 open_api/tiles.py 切图使用。"""
    status = read_run_status(run_key)
    frames = status.get("frames") or {}
    meta = frames.get(valid_time)
    if not meta:
        raise ValueError(f"时刻 {valid_time} 不在当前短临批次中")
    rel = str(meta.get("path") or "")
    if not rel:
        raise FileNotFoundError(f"短临帧路径缺失: {valid_time}")
    target = (root_dir() / rel).resolve()
    base = root_dir().resolve()
    if base not in target.parents:
        raise ValueError("非法短临帧路径")
    if not target.exists():
        raise FileNotFoundError(f"短临帧文件不存在: {rel}")

    arr_u16, scale = read_u16_frame(target)
    grid_kind = meta.get("grid", "hr")
    grid_meta = dict(GRID_META_HR if grid_kind == "hr" else GRID_META_MR)
    grid_meta["value_scale"] = scale
    return {"precip_nowcast": arr_u16}, grid_meta


def build_spatial_cube(
    out_path: Path,
    frame_paths: list[Path],
    times_iso: list[str],
    grid_meta: dict[str, Any],
    *,
    block_h: int = _BLOCK_H,
    block_w: int = _BLOCK_W,
    band_blocks: int = 8,
) -> int:
    """将多帧 .u16.z 按空间块打包为单个 cube.bin，支持 Web 端 O(1) 低内存点查。

    按水平块带分批处理（默认每次 8×50=400 行），Worker 临时内存控制在 <55 MiB。
    """
    if not frame_paths or len(frame_paths) != len(times_iso):
        raise ValueError("构建空间块索引需要非空且等长的帧与时刻列表")
    h = int(grid_meta["height"])
    w = int(grid_meta["width"])
    n_t = len(frame_paths)
    n_br = math.ceil(h / block_h)
    n_bc = math.ceil(w / block_w)
    n_blocks = n_br * n_bc

    header_obj = {
        "grid": {
            "width": w,
            "height": h,
            "lon0": float(grid_meta["lon0"]),
            "lat0": float(grid_meta["lat0"]),
            "dx": float(grid_meta["dx"]),
            "dy": float(grid_meta["dy"]),
            "value_scale": float(grid_meta.get("value_scale", VALUE_SCALE)),
        },
        "times": list(times_iso),
        "block_h": block_h,
        "block_w": block_w,
        "n_br": n_br,
        "n_bc": n_bc,
        "n_t": n_t,
    }
    header_bytes = json.dumps(header_obj, separators=(",", ":")).encode("utf-8")
    index_offset = _CUBE_PREAMBLE.size + len(header_bytes)
    data_offset = index_offset + n_blocks * _CUBE_ENTRY.size

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")

    index_table = bytearray(n_blocks * _CUBE_ENTRY.size)
    with open(tmp, "wb") as fp:
        fp.write(_CUBE_PREAMBLE.pack(_CUBE_MAGIC, len(header_bytes)))
        fp.write(header_bytes)
        fp.write(index_table)  # 占位，写完数据区后回填偏移表

        cur_offset = data_offset
        for br0 in range(0, n_br, band_blocks):
            br1 = min(n_br, br0 + band_blocks)
            row0 = br0 * block_h
            row1 = min(h, br1 * block_h)
            band_rows = row1 - row0
            band = np.empty((n_t, band_rows, w), dtype=np.uint16)
            for ti, fpath in enumerate(frame_paths):
                arr_u16, _ = read_u16_frame(fpath)
                band[ti] = arr_u16[row0:row1, :]
                del arr_u16
            for br in range(br0, br1):
                local_r0 = (br - br0) * block_h
                local_r1 = min(band_rows, local_r0 + block_h)
                for bc in range(n_bc):
                    col0 = bc * block_w
                    col1 = min(w, col0 + block_w)
                    blk = np.ascontiguousarray(band[:, local_r0:local_r1, col0:col1], dtype=np.uint16)
                    comp = zlib.compress(blk.tobytes(), level=4)
                    fp.write(comp)
                    blk_idx = br * n_bc + bc
                    _CUBE_ENTRY.pack_into(index_table, blk_idx * _CUBE_ENTRY.size, cur_offset, len(comp))
                    cur_offset += len(comp)
            del band

        fp.seek(index_offset)
        fp.write(index_table)

    tmp.replace(out_path)
    return cur_offset


def _load_cube_meta(cube_path: Path) -> tuple[dict[str, Any], bytes, int]:
    st = cube_path.stat()
    cache_key = (str(cube_path), st.st_mtime_ns)
    with _CUBE_META_LOCK:
        hit = _CUBE_META_CACHE.get(cache_key)
        if hit is not None:
            _CUBE_META_CACHE.move_to_end(cache_key)
            return hit

    with open(cube_path, "rb") as fp:
        pre = fp.read(_CUBE_PREAMBLE.size)
        magic, hdr_len = _CUBE_PREAMBLE.unpack(pre)
        if magic != _CUBE_MAGIC:
            raise ValueError(f"无效的短临空间块文件: {cube_path.name}")
        meta = json.loads(fp.read(hdr_len).decode("utf-8"))
        n_blocks = int(meta["n_br"]) * int(meta["n_bc"])
        index_bytes = fp.read(n_blocks * _CUBE_ENTRY.size)

    entry = (meta, index_bytes, st.st_mtime_ns)
    with _CUBE_META_LOCK:
        _CUBE_META_CACHE[cache_key] = entry
        _CUBE_META_CACHE.move_to_end(cache_key)
        while len(_CUBE_META_CACHE) > _CUBE_META_MAX:
            _CUBE_META_CACHE.popitem(last=False)
    return entry


def sample_spatial_cube_point(cube_path: Path, lon: float, lat: float) -> tuple[list[str], np.ndarray]:
    """从 cube.bin 毫秒级双线性采样单点完整时序（mm/h float32），单次仅读 1~4 个 ~10 KB 块。"""
    meta, index_bytes, _ = _load_cube_meta(cube_path)
    grid = meta["grid"]
    h, w = int(grid["height"]), int(grid["width"])
    bh, bw = int(meta["block_h"]), int(meta["block_w"])
    n_bc = int(meta["n_bc"])
    n_t = int(meta["n_t"])
    scale = float(grid.get("value_scale", VALUE_SCALE))

    fx = (float(lon) - float(grid["lon0"])) / float(grid["dx"])
    fy = (float(lat) - float(grid["lat0"])) / float(grid["dy"])
    fx = max(0.0, min(float(w - 1), fx))
    fy = max(0.0, min(float(h - 1), fy))

    ix0 = min(max(0, int(math.floor(fx))), max(0, w - 2))
    iy0 = min(max(0, int(math.floor(fy))), max(0, h - 2))
    ix1 = min(ix0 + 1, w - 1)
    iy1 = min(iy0 + 1, h - 1)
    wx = float(fx - ix0)
    wy = float(fy - iy0)

    corners = [(iy0, ix0), (iy0, ix1), (iy1, ix0), (iy1, ix1)]
    needed_blocks: dict[tuple[int, int], np.ndarray] = {}
    with open(cube_path, "rb") as fp:
        for r, c in corners:
            br, bc = r // bh, c // bw
            key = (br, bc)
            if key in needed_blocks:
                continue
            blk_idx = br * n_bc + bc
            offset, length = _CUBE_ENTRY.unpack_from(index_bytes, blk_idx * _CUBE_ENTRY.size)
            fp.seek(offset)
            raw = zlib.decompress(fp.read(length))
            r_span = min(bh, h - br * bh)
            c_span = min(bw, w - bc * bw)
            needed_blocks[key] = np.frombuffer(raw, dtype=np.uint16).reshape((n_t, r_span, c_span))

    def _get(r: int, c: int) -> np.ndarray:
        br, bc = r // bh, c // bw
        return needed_blocks[(br, bc)][:, r - br * bh, c - bc * bw].astype(np.float32) * scale

    v00 = _get(iy0, ix0)
    v01 = _get(iy0, ix1)
    v10 = _get(iy1, ix0)
    v11 = _get(iy1, ix1)
    series = (
        v00 * (1.0 - wy) * (1.0 - wx)
        + v01 * (1.0 - wy) * wx
        + v10 * wy * (1.0 - wx)
        + v11 * wy * wx
    )
    return list(meta["times"]), np.maximum(series.astype(np.float32), 0.0)


# ── 纯 NumPy + SciPy 光流追踪与半拉格朗日平流（零 OpenCV 依赖） ─────────────────────

def _to_log_field(arr_f32: np.ndarray) -> np.ndarray:
    return gaussian_filter(
        np.where(arr_f32 > 0.05, np.log1p(arr_f32 * 10.0), 0.0),
        sigma=1.0,
    ).astype(np.float32)


def _detect_shi_tomasi(
    img: np.ndarray,
    *,
    max_pts: int = 800,
    min_dist: int = 10,
    thresh_rel: float = 0.02,
) -> np.ndarray:
    """纯 SciPy Shi-Tomasi 角点特征检测（返回 N×2 的 [x, y] float32 数组）。"""
    iy, ix = np.gradient(img)
    ixx = gaussian_filter(ix * ix, sigma=2.5)
    iyy = gaussian_filter(iy * iy, sigma=2.5)
    ixy = gaussian_filter(ix * iy, sigma=2.5)
    lam_min = 0.5 * ((ixx + iyy) - np.sqrt(np.maximum(0.0, (ixx - iyy) ** 2 + 4.0 * ixy * ixy)))
    lam_min[img < 0.2] = 0.0
    peak = float(lam_min.max())
    if peak <= 0.0:
        return np.empty((0, 2), dtype=np.float32)
    mask = (lam_min == maximum_filter(lam_min, size=min_dist)) & (lam_min > peak * thresh_rel)
    ys, xs = np.where(mask)
    if len(ys) == 0:
        return np.empty((0, 2), dtype=np.float32)
    scores = lam_min[ys, xs]
    if len(scores) > max_pts:
        top = np.argpartition(scores, -max_pts)[-max_pts:]
        ys, xs = ys[top], xs[top]
    return np.column_stack([xs.astype(np.float32), ys.astype(np.float32)])


def _pyr_lucas_kanade(
    im0: np.ndarray,
    im1: np.ndarray,
    pts: np.ndarray,
    *,
    levels: int = 4,
    win: int = 6,
    iters: int = 6,
) -> tuple[np.ndarray, np.ndarray]:
    """纯 NumPy + SciPy 4 层金字塔 Lucas-Kanade 稀疏光流追踪。"""
    n = len(pts)
    if n == 0:
        return pts.copy(), np.zeros(0, dtype=bool)

    p0 = [im0]
    p1 = [im1]
    for _ in range(1, levels):
        p0.append(gaussian_filter(p0[-1], sigma=1.0)[::2, ::2])
        p1.append(gaussian_filter(p1[-1], sigma=1.0)[::2, ::2])

    disp = np.zeros((n, 2), dtype=np.float32)
    offs = np.arange(-win, win + 1, dtype=np.float32)
    oy, ox = np.meshgrid(offs, offs, indexing="ij")
    oy_f, ox_f = oy.ravel(), ox.ravel()

    for lvl in range(levels - 1, -1, -1):
        scale = float(1 << lvl)
        a, b = p0[lvl], p1[lvl]
        ay, ax = np.gradient(a)
        px = pts[:, 0] / scale
        py = pts[:, 1] / scale
        if lvl < levels - 1:
            disp *= 2.0

        gx = px[:, None] + ox_f[None, :]
        gy = py[:, None] + oy_f[None, :]
        a_patch = map_coordinates(a, [gy, gx], order=1, mode="nearest")
        ix = map_coordinates(ax, [gy, gx], order=1, mode="nearest")
        iy = map_coordinates(ay, [gy, gx], order=1, mode="nearest")

        gxx = (ix * ix).sum(axis=1)
        gyy = (iy * iy).sum(axis=1)
        gxy = (ix * iy).sum(axis=1)
        det = gxx * gyy - gxy * gxy
        good = det > 1e-4
        inv_det = np.where(good, 1.0 / np.where(good, det, 1.0), 0.0)

        for _ in range(iters):
            b_patch = map_coordinates(b, [gy + disp[:, 1:2], gx + disp[:, 0:1]], order=1, mode="nearest")
            it = a_patch - b_patch
            bx_r = (ix * it).sum(axis=1)
            by_r = (iy * it).sum(axis=1)
            du = np.clip(inv_det * (gyy * bx_r - gxy * by_r), -4.0, 4.0)
            dv = np.clip(inv_det * (-gxy * bx_r + gxx * by_r), -4.0, 4.0)
            disp[:, 0] += np.where(good, du, 0.0)
            disp[:, 1] += np.where(good, dv, 0.0)

    dst = pts + disp
    h0, w0 = im0.shape
    ok = (
        np.isfinite(dst[:, 0])
        & np.isfinite(dst[:, 1])
        & (dst[:, 0] >= win)
        & (dst[:, 0] < w0 - win)
        & (dst[:, 1] >= win)
        & (dst[:, 1] < h0 - win)
    )
    return dst, ok


def estimate_motion_field(
    obs_frames_u16: list[np.ndarray],
    *,
    obs_step_minutes: float = 10.0,
    target_step_minutes: float = 5.0,
    coarse_shape: tuple[int, int] = (68, 96),
) -> tuple[np.ndarray, np.ndarray, int]:
    """基于最近 2~4 帧 0.04° 观测估计平滑粗网格引导流场 (vy_c, vx_c)，单位：0.04° 像素 / target_step_minutes。"""
    ch, cw = coarse_shape
    if len(obs_frames_u16) < 2:
        return np.zeros((ch, cw), dtype=np.float32), np.zeros((ch, cw), dtype=np.float32), 0

    # 2× 降采样到 0.08° 提速并抑噪
    imgs = [_to_log_field(fr[::2, ::2].astype(np.float32) * VALUE_SCALE) for fr in obs_frames_u16[-4:]]
    pts_all: list[np.ndarray] = []
    vel_all: list[np.ndarray] = []

    for i in range(len(imgs) - 1):
        p0 = _detect_shi_tomasi(imgs[i], max_pts=800, min_dist=10)
        if len(p0) < 10:
            continue
        p1, ok1 = _pyr_lucas_kanade(imgs[i], imgs[i + 1], p0, levels=4, win=6, iters=6)
        p0b, ok2 = _pyr_lucas_kanade(imgs[i + 1], imgs[i], p1, levels=4, win=6, iters=6)
        fb_err = np.linalg.norm(p0 - p0b, axis=1)
        v = p1 - p0
        spd = np.linalg.norm(v, axis=1)
        # 剔除异常高速噪点（15 px @ 0.08° / 10min ≈ 720 km/h）
        ok = ok1 & ok2 & (fb_err < 1.2) & (spd < 15.0)
        if ok.any():
            pts_all.append(p0[ok])
            vel_all.append(v[ok])

    if not pts_all:
        return np.zeros((ch, cw), dtype=np.float32), np.zeros((ch, cw), dtype=np.float32), 0

    pts = np.vstack(pts_all)
    vels = np.vstack(vel_all)
    if len(pts) < 6:
        return np.zeros((ch, cw), dtype=np.float32), np.zeros((ch, cw), dtype=np.float32), len(pts)

    hd, wd = imgs[0].shape
    gx, gy = np.meshgrid(np.linspace(0.0, wd - 1.0, cw), np.linspace(0.0, hd - 1.0, ch))
    qpts = np.column_stack([gx.ravel(), gy.ravel()])
    k = min(20, len(pts))
    dists, idxs = cKDTree(pts).query(qpts, k=k)
    if k == 1:
        dists = dists[:, None]
        idxs = idxs[:, None]
    weights = 1.0 / (dists ** 2 + 16.0)
    weights /= weights.sum(axis=1, keepdims=True)

    # 速度从 0.08° px / obs_step 换算到 0.04° px / target_step
    unit_scale = 2.0 * (float(target_step_minutes) / max(1e-6, float(obs_step_minutes)))
    vx_c = gaussian_filter((vels[idxs, 0] * weights).sum(axis=1).reshape((ch, cw)) * unit_scale, sigma=2.0)
    vy_c = gaussian_filter((vels[idxs, 1] * weights).sum(axis=1).reshape((ch, cw)) * unit_scale, sigma=2.0)
    return vy_c.astype(np.float32), vx_c.astype(np.float32), int(len(pts))


def _estimate_pair_flow_small(
    a_f32: np.ndarray,
    b_f32: np.ndarray,
    *,
    coarse_shape: tuple[int, int] = (32, 44),
) -> tuple[np.ndarray, np.ndarray]:
    """在 0.1° NWP 相邻两帧间估计轻量粗网格双向引导位移 (vy, vx)，单位：0.1° 像素 / 步。"""
    ch, cw = coarse_shape
    im_a = _to_log_field(a_f32[::2, ::2])
    im_b = _to_log_field(b_f32[::2, ::2])
    p0 = _detect_shi_tomasi(im_a, max_pts=350, min_dist=8, thresh_rel=0.02)
    if len(p0) < 8:
        return np.zeros((ch, cw), dtype=np.float32), np.zeros((ch, cw), dtype=np.float32)
    p1, ok1 = _pyr_lucas_kanade(im_a, im_b, p0, levels=3, win=5, iters=5)
    p0b, ok2 = _pyr_lucas_kanade(im_b, im_a, p1, levels=3, win=5, iters=5)
    v = p1 - p0
    ok = ok1 & ok2 & (np.linalg.norm(p0 - p0b, axis=1) < 1.5) & (np.linalg.norm(v, axis=1) < 20.0)
    if int(ok.sum()) < 6:
        return np.zeros((ch, cw), dtype=np.float32), np.zeros((ch, cw), dtype=np.float32)
    pts, vels = p0[ok], v[ok]
    hd, wd = im_a.shape
    gx, gy = np.meshgrid(np.linspace(0.0, wd - 1.0, cw), np.linspace(0.0, hd - 1.0, ch))
    qpts = np.column_stack([gx.ravel(), gy.ravel()])
    k = min(15, len(pts))
    dists, idxs = cKDTree(pts).query(qpts, k=k)
    if k == 1:
        dists = dists[:, None]
        idxs = idxs[:, None]
    w = 1.0 / (dists ** 2 + 12.0)
    w /= w.sum(axis=1, keepdims=True)
    # 0.2° -> 0.1° 像素位移 ×2
    vx_c = gaussian_filter((vels[idxs, 0] * w).sum(axis=1).reshape((ch, cw)) * 2.0, sigma=1.6)
    vy_c = gaussian_filter((vels[idxs, 1] * w).sum(axis=1).reshape((ch, cw)) * 2.0, sigma=1.6)
    return vy_c.astype(np.float32), vx_c.astype(np.float32)


def advect_field_bidirectional_morph(
    field_a: np.ndarray,
    field_b: np.ndarray,
    vy_ab: np.ndarray,
    vx_ab: np.ndarray,
    vy_ba: np.ndarray,
    vx_ba: np.ndarray,
    alpha: float,
) -> np.ndarray:
    """在两个相邻 0.1° NWP 降水场之间做双向光流平流插帧（消除普通线性淡入淡出鬼影）。"""
    h, w = field_a.shape
    ch, cw = vy_ab.shape
    yy, xx = np.meshgrid(np.arange(h, dtype=np.float32), np.arange(w, dtype=np.float32), indexing="ij")
    cy = yy * ((ch - 1.0) / max(1.0, h - 1.0))
    cx = xx * ((cw - 1.0) / max(1.0, w - 1.0))

    dy_a = map_coordinates(vy_ab, [cy, cx], order=1, mode="nearest") * float(alpha)
    dx_a = map_coordinates(vx_ab, [cy, cx], order=1, mode="nearest") * float(alpha)
    warped_a = map_coordinates(field_a, [yy - dy_a, xx - dx_a], order=1, mode="constant", cval=0.0)

    beta = 1.0 - float(alpha)
    dy_b = map_coordinates(vy_ba, [cy, cx], order=1, mode="nearest") * beta
    dx_b = map_coordinates(vx_ba, [cy, cx], order=1, mode="nearest") * beta
    warped_b = map_coordinates(field_b, [yy - dy_b, xx - dx_b], order=1, mode="constant", cval=0.0)

    return np.maximum((1.0 - alpha) * warped_a + alpha * warped_b, 0.0).astype(np.float32)


def _resample_grid_to_mr(
    arr: np.ndarray,
    src_grid: dict[str, Any],
) -> np.ndarray:
    """将任意规则经纬度场双线性重采样至东亚 0.1° 标准网格 (601 × 851)。"""
    lats = MR_LAT0 + np.arange(MR_HEIGHT, dtype=np.float32) * MR_STEP
    lons = MR_LON0 + np.arange(MR_WIDTH, dtype=np.float32) * MR_STEP
    fy = (lats - float(src_grid["lat0"])) / float(src_grid["dy"])
    fx = (lons - float(src_grid["lon0"])) / float(src_grid["dx"])
    gy, gx = np.meshgrid(fy, fx, indexing="ij")
    out = map_coordinates(arr.astype(np.float32, copy=False), [gy, gx], order=1, mode="constant", cval=0.0)
    return np.maximum(np.nan_to_num(out, nan=0.0), 0.0).astype(np.float32)


def _resample_mr_to_hr_strip(
    mr_f32: np.ndarray,
    r_start: int,
    r_end: int,
) -> np.ndarray:
    """将 0.1° 场按行带双线性采样至 0.04° 网格切片，避免整幅上采样内存峰值。"""
    lats = HR_LAT0 + np.arange(r_start, r_end, dtype=np.float32) * HR_STEP
    lons = HR_LON0 + np.arange(HR_WIDTH, dtype=np.float32) * HR_STEP
    fy = np.clip((lats - MR_LAT0) / MR_STEP, 0.0, MR_HEIGHT - 1.0)
    fx = np.clip((lons - MR_LON0) / MR_STEP, 0.0, MR_WIDTH - 1.0)
    gy, gx = np.meshgrid(fy, fx, indexing="ij")
    return map_coordinates(mr_f32, [gy, gx], order=1, mode="nearest").astype(np.float32)


# ── NWP 3h -> 1h 光流补帧缓存（仅每 6 小时随模式更新重算一次） ─────────────────────

def _load_local_nwp_precip_series() -> tuple[str, str, list[tuple[datetime, np.ndarray]]] | None:
    """从本地已有数值预报缓存读取东亚 0.1° 降水率 (mm/h) 序列：优先 ifs01，回退 grapes / ifs。"""
    from . import ecmwf_ifs01_ea, forecast_cache
    from .spatial_provider import MODEL_GRIDS

    # 1. 优先 ECMWF IFS 0.1° 东亚（本地原生 601×851，每 3h 累计 mm -> 除以 3 得 mm/h）
    try:
        st = ecmwf_ifs01_ea.read_status()
        times = (st.get("field_times") or {}).get("precipitation") or []
        key = st.get("key")
        if key and len(times) >= 4:
            series: list[tuple[datetime, np.ndarray]] = []
            now_cut = datetime.now(timezone.utc) - timedelta(hours=6)
            horizon_cut = datetime.now(timezone.utc) + timedelta(hours=NWP_HORIZON_HOURS + 6)
            for t_iso in times:
                dt = _parse_iso_utc(t_iso)
                if dt is None or dt < now_cut or dt > horizon_cut:
                    continue
                try:
                    arrays, _ = ecmwf_ifs01_ea.load_field_arrays(str(key), t_iso, "precipitation")
                    rate = np.maximum(np.nan_to_num(arrays["precipitation"], nan=0.0) / 3.0, 0.0).astype(np.float32)
                    series.append((dt, rate))
                except Exception:
                    continue
            if len(series) >= 3:
                return "ifs01", str(key), series
    except Exception as exc:
        log.debug("读取 ifs01 降水失败，尝试回退 grapes/ifs: %s", exc)

    # 2. 回退 Open-Meteo 本地缓存的 grapes (0.125°) / ifs (0.25°)
    for fc_model in ("grapes", "ifs"):
        try:
            st = forecast_cache.read_status(fc_model)
            times = (st.get("field_times") or {}).get("precipitation") or []
            expected = st.get("expected_times") or st.get("times") or []
            key = st.get("key")
            if not key or len(times) < 4:
                continue
            grid_meta = MODEL_GRIDS[fc_model]
            series = []
            now_cut = datetime.now(timezone.utc) - timedelta(hours=6)
            horizon_cut = datetime.now(timezone.utc) + timedelta(hours=NWP_HORIZON_HOURS + 6)
            prev_dt: datetime | None = None
            for t_iso in times:
                dt = _parse_iso_utc(t_iso)
                if dt is None or t_iso not in expected:
                    continue
                step_h = 3.0
                if prev_dt is not None:
                    diff_h = (dt - prev_dt).total_seconds() / 3600.0
                    if 0.5 <= diff_h <= 12.0:
                        step_h = diff_h
                prev_dt = dt
                if dt < now_cut or dt > horizon_cut:
                    continue
                try:
                    idx = expected.index(t_iso)
                    native = forecast_cache.read_cached_native(fc_model, "precipitation", st, t_iso, idx)
                    raw_arr = native["arrays"].get("precipitation")
                    if raw_arr is None:
                        continue
                    mr = _resample_grid_to_mr(raw_arr / step_h, grid_meta)
                    series.append((dt, mr))
                except Exception:
                    continue
            if len(series) >= 3:
                return fc_model, str(key), series
        except Exception as exc:
            log.debug("读取 %s 降水失败: %s", fc_model, exc)
    return None


def _ensure_nwp_morphed_cache() -> tuple[str, str, dict[str, Path]] | None:
    """确保本地存在以 30 分钟/1 小时步长光流补帧后的 NWP 0.1° 缓存（按起报批次复用）。"""
    loaded = _load_local_nwp_precip_series()
    if not loaded:
        return None
    nwp_model, nwp_key, raw_series = loaded
    cache_dir = _nwp_cache_dir() / f"{nwp_model}_{nwp_key}"
    manifest_path = cache_dir / "manifest.json"

    existing = _read_json(manifest_path)
    if existing and existing.get("nwp_key") == nwp_key and existing.get("frames"):
        mapping = {iso: cache_dir / name for iso, name in existing["frames"].items()}
        if all(p.exists() for p in mapping.values()):
            return nwp_model, nwp_key, mapping

    # 构建当前 NWP 批次的平滑补帧（近 9 小时按 30 分钟步长，后续按 1 小时步长）
    cache_dir.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    fine_cutoff = now_utc + timedelta(hours=9)
    frames_map: dict[str, str] = {}
    out_paths: dict[str, Path] = {}

    for i in range(len(raw_series)):
        t_a, arr_a = raw_series[i]
        iso_a = _fmt_iso_utc(t_a)
        fname_a = f"{_fmt_key(t_a)}.u16.z"
        p_a = cache_dir / fname_a
        if not p_a.exists():
            u16_a = np.clip(np.rint(arr_a / VALUE_SCALE), 0, 65535).astype(np.uint16)
            write_u16_frame(p_a, u16_a)
        frames_map[iso_a] = fname_a
        out_paths[iso_a] = p_a

        if i + 1 >= len(raw_series):
            break
        t_b, arr_b = raw_series[i + 1]
        span_min = int(round((t_b - t_a).total_seconds() / 60.0))
        if span_min <= 60 or span_min > 360:
            continue

        step_min = 30 if t_a <= fine_cutoff else 60
        sub_offsets = list(range(step_min, span_min, step_min))
        if not sub_offsets:
            continue

        vy_ab, vx_ab = _estimate_pair_flow_small(arr_a, arr_b)
        vy_ba, vx_ba = _estimate_pair_flow_small(arr_b, arr_a)
        for off in sub_offsets:
            alpha = off / float(span_min)
            t_mid = t_a + timedelta(minutes=off)
            iso_mid = _fmt_iso_utc(t_mid)
            fname_mid = f"{_fmt_key(t_mid)}.u16.z"
            p_mid = cache_dir / fname_mid
            morphed = advect_field_bidirectional_morph(arr_a, arr_b, vy_ab, vx_ab, vy_ba, vx_ba, alpha)
            u16_mid = np.clip(np.rint(morphed / VALUE_SCALE), 0, 65535).astype(np.uint16)
            write_u16_frame(p_mid, u16_mid)
            frames_map[iso_mid] = fname_mid
            out_paths[iso_mid] = p_mid

    write_json(
        manifest_path,
        {
            "nwp_model": nwp_model,
            "nwp_key": nwp_key,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "frames": frames_map,
        },
    )

    # 清理更早的 NWP 补帧目录，只留最近 2 份
    try:
        siblings = sorted(
            [p for p in _nwp_cache_dir().iterdir() if p.is_dir() and p != cache_dir],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old_dir in siblings[1:]:
            shutil.rmtree(old_dir, ignore_errors=True)
    except OSError:
        pass

    return nwp_model, nwp_key, out_paths


def _lookup_nwp_frame_nearest(
    nwp_frames: dict[str, Path] | None,
    target_dt: datetime,
    *,
    max_gap_minutes: int = 90,
) -> np.ndarray | None:
    """按时间就近读取缓存的 0.1° NWP 降水率场 (mm/h float32)。"""
    if not nwp_frames:
        return None
    best_path: Path | None = None
    best_diff = float("inf")
    for iso, path in nwp_frames.items():
        dt = _parse_iso_utc(iso)
        if dt is None:
            continue
        diff = abs((dt - target_dt).total_seconds()) / 60.0
        if diff < best_diff:
            best_diff = diff
            best_path = path
    if best_path is None or best_diff > max_gap_minutes or not best_path.exists():
        return None
    u16, scale = read_u16_frame(best_path)
    return (u16.astype(np.float32) * scale)


# ── NOAA S3 扫描与 HDF5 流式解码（h5py 仅在此处延迟导入） ─────────────────────────

def _decode_rrqpe_ea_u16(nc_bytes: bytes) -> np.ndarray:
    """从 NOAA RRQPE GLB-5 NetCDF4 字节流裁剪东亚 0.04° 南向北 uint16 (0.1 mm/h)。"""
    import io
    import h5py  # 延迟导入：保证 Web 进程不加载 libhdf5

    out_ns = np.zeros((HR_HEIGHT, HR_WIDTH), dtype=np.uint16)
    with h5py.File(io.BytesIO(nc_bytes), "r") as f:
        ds = f["RRQPE"]
        fill = int(ds.attrs["_FillValue"][0])
        raw_h = _RAW_R1 - _RAW_R0  # 3004
        strip = 500  # 偶数，每次仅解码 ~4 MB 原始切片
        for offset in range(0, raw_h, strip):
            end = min(raw_h, offset + strip)
            n_rows = end - offset
            raw = ds[_RAW_R0 + offset : _RAW_R0 + end, _RAW_C0:_RAW_C1]
            pos = np.where((raw != fill) & (raw > 0), raw, 0).astype(np.int32)
            avg = (pos.reshape(n_rows // 2, 2, HR_WIDTH, 2).sum(axis=(1, 3)) + 2) >> 2
            out_ns[offset // 2 : end // 2, :] = np.clip(avg, 0, 65535).astype(np.uint16)
    # 翻转为南向北（0°N -> 60°N），对齐 ecmwf_ifs01_ea 与 open_api/tiles.py
    return np.ascontiguousarray(out_ns[::-1, :])


async def _list_recent_glb5_keys(client: httpx.AsyncClient, hours_back: int = 3) -> list[tuple[datetime, str]]:
    """列举最近几小时内 NOAA S3 上已发布的完整 5 星融合 GLB-5 文件。"""
    now_utc = datetime.now(timezone.utc)
    seen_hours: list[str] = []
    for h_back in range(hours_back, -1, -1):
        dt = now_utc - timedelta(hours=h_back)
        prefix = f"{RRQPE_PREFIX}/{dt.strftime('%Y/%m/%d/%H')}/"
        if prefix not in seen_hours:
            seen_hours.append(prefix)

    found: dict[datetime, str] = {}
    for prefix in seen_hours:
        url = f"{RRQPE_S3_BASE}/?list-type=2&prefix={prefix}&max-keys=1000"
        try:
            resp = await client.get(url, timeout=20.0)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
        except Exception as exc:
            log.debug("列举 NOAA S3 %s 失败: %s", prefix, exc)
            continue
        for item in root.findall("s3:Contents", _S3_NS):
            key_el = item.find("s3:Key", _S3_NS)
            if key_el is None or not key_el.text:
                continue
            key = key_el.text
            if "RRQPE-INST-GLB-5_" not in key or not key.endswith(".nc"):
                continue
            m = _GLB5_SCAN_RE.search(key)
            if not m:
                continue
            scan_dt = datetime.strptime(m.group(1), "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            found[scan_dt] = key
    return sorted(found.items(), key=lambda pair: pair[0])


# ── 卫星红外短临 NWP 邻域联合质控（抑制冬季高空冷卷云 / 幡状云空报假雨） ─────────────

NOWCAST_QC_VERSION = 2
NWP_QC_WINDOW_HOURS = 3
NWP_QC_SPATIAL_KERNEL = 13       # 0.1° 网格 13×13 -> ±0.6° (~±60 km) 空间相位容差
NWP_QC_DRY_MAX_MM_H = 0.05       # 邻域 3h 累计 < 0.15 mm 视为 NWP 明确无雨干区
NWP_QC_WET_MIN_MM_H = 0.25       # 邻域 >= 0.25 mm/h 视为 NWP 有降水支撑，完整保留卫星实况
NWP_QC_IR_SUPPRESS_MM_H = 3.0    # NWP 明确干区下，<= 3.0 mm/h 弱红外信号按冷云/幡状云空报置零
NWP_QC_IR_CONVECTIVE_MM_H = 5.0  # >= 5.0 mm/h 强对流核心即使 NWP 漏报仍 100% 保留


def _build_nwp_dry_weight_mr(
    nwp_frames: dict[str, Path] | None,
    ref_dt: datetime,
) -> np.ndarray | None:
    """在 0.1° MR 网格上构建 NWP 干区权重图 [0, 1]（1 表示 ±60km / ±3h 邻域内 NWP 明确无雨）。"""
    if not nwp_frames:
        return None
    nwp_max: np.ndarray | None = None
    win_sec = float(NWP_QC_WINDOW_HOURS * 3600)
    for iso, path in nwp_frames.items():
        dt = _parse_iso_utc(iso)
        if dt is None or abs((dt - ref_dt).total_seconds()) > win_sec:
            continue
        if not path.exists():
            continue
        try:
            u16, scale = read_u16_frame(path)
        except OSError:
            continue
        rate = u16.astype(np.float32) * float(scale)
        if nwp_max is None:
            nwp_max = rate
        else:
            np.maximum(nwp_max, rate, out=nwp_max)
    if nwp_max is None:
        return None
    # 空间膨胀 ±0.6° 容忍 NWP 锋面/雨带位置偏移，防止误杀真实降水
    nwp_env = maximum_filter(nwp_max, size=NWP_QC_SPATIAL_KERNEL)
    span = max(1e-4, NWP_QC_WET_MIN_MM_H - NWP_QC_DRY_MAX_MM_H)
    dry_weight = np.clip((NWP_QC_WET_MIN_MM_H - nwp_env) / span, 0.0, 1.0).astype(np.float32)
    return dry_weight


def _apply_nwp_ir_qc_u16(
    raw_u16: np.ndarray,
    dry_weight_mr: np.ndarray | None,
) -> np.ndarray:
    """按行带对 0.04° 卫星红外降水帧执行 NWP 干区消空报质控，同时完整保留强对流核心。"""
    if dry_weight_mr is None:
        return raw_u16
    out = np.empty_like(raw_u16)
    ramp_span = max(1e-4, NWP_QC_IR_CONVECTIVE_MM_H - NWP_QC_IR_SUPPRESS_MM_H)
    for r_start in range(0, HR_HEIGHT, 300):
        r_end = min(HR_HEIGHT, r_start + 300)
        strip_mm = raw_u16[r_start:r_end, :].astype(np.float32) * VALUE_SCALE
        dry_strip = _resample_mr_to_hr_strip(dry_weight_mr, r_start, r_end)
        # 干区下 <= 3.0 mm/h 置零，3.0..5.0 mm/h 平滑过渡，>= 5.0 mm/h 强对流完整保留
        conv_keep = np.clip((strip_mm - NWP_QC_IR_SUPPRESS_MM_H) / ramp_span, 0.0, 1.0)
        gain = (1.0 - dry_strip) + dry_strip * conv_keep
        cleaned = strip_mm * gain
        out[r_start:r_end, :] = np.clip(np.rint(cleaned / VALUE_SCALE), 0, 65535).astype(np.uint16)
    return out


# ── 核心流水线：生成 56 小时无缝短临批次 ──────────────────────────────────────────

def _build_nowcast_run_sync(
    obs_entries: list[tuple[datetime, Path]],
    nwp_bundle: tuple[str, str, dict[str, Path]] | None,
) -> dict[str, Any]:
    """在后台线程中执行纯 CPU 光流外推、NWP 融合、空间分块构建与原子发布。"""
    latest_dt, latest_obs_path = obs_entries[-1]
    run_key = _fmt_key(latest_dt)
    run_dir = _runs_dir() / run_key
    run_dir.mkdir(parents=True, exist_ok=True)

    nwp_source = nwp_bundle[0] if nwp_bundle else None
    nwp_run_key = nwp_bundle[1] if nwp_bundle else None
    nwp_frames = nwp_bundle[2] if nwp_bundle else None

    # 1. 加载最近 4 帧实况，并在有本地 NWP 时执行冷云/幡状云红外消空报质控
    recent_obs = obs_entries[-4:]
    obs_u16_list = [read_u16_frame(p)[0] for _, p in recent_obs]
    dry_weight_mr = _build_nwp_dry_weight_mr(nwp_frames, latest_dt)
    if dry_weight_mr is not None:
        obs_u16_list = [_apply_nwp_ir_qc_u16(frame, dry_weight_mr) for frame in obs_u16_list]
        del dry_weight_mr

    step_min = 10.0
    if len(recent_obs) >= 2:
        dt_gap = (recent_obs[-1][0] - recent_obs[-2][0]).total_seconds() / 60.0
        if 5.0 <= dt_gap <= 30.0:
            step_min = dt_gap

    vy_c, vx_c, n_features = estimate_motion_field(
        obs_u16_list,
        obs_step_minutes=step_min,
        target_step_minutes=float(NOWCAST_STEP_MINUTES),
    )
    latest_qc_u16 = obs_u16_list[-1]
    latest_f32 = latest_qc_u16.astype(np.float32)  # 仍为 0.1 mm/h 单位
    fc_000_path = run_dir / "fc_000m.u16.z"
    write_u16_frame(fc_000_path, latest_qc_u16)
    del obs_u16_list, latest_qc_u16
    gc.collect()

    frames_meta: dict[str, dict[str, Any]] = {}
    times_ordered: list[str] = []
    phases_map: dict[str, str] = {}

    # 2. 注册过去 2 小时实况帧（最多 12 帧），最新时刻指向已质控的 fc_000m
    latest_iso = _fmt_iso_utc(latest_dt)
    for dt_obs, obs_path in obs_entries[-OBS_TIMELINE_FRAMES:]:
        iso = _fmt_iso_utc(dt_obs)
        target_p = fc_000_path if iso == latest_iso else obs_path
        rel = os.path.relpath(target_p, root_dir())
        frames_meta[iso] = {"path": rel, "phase": "obs", "grid": "hr"}
        times_ordered.append(iso)
        phases_map[iso] = "obs"

    # 3. 未来 0–2 小时每 5 分钟分条流式半拉格朗日平流（24 帧，0.04° ~4 km）
    ch, cw = vy_c.shape
    scale_y = (ch - 1.0) / (HR_HEIGHT - 1.0)
    scale_x = (cw - 1.0) / (HR_WIDTH - 1.0)
    hc, wc = HR_HEIGHT // 2, HR_WIDTH // 2
    yyc, xxc = np.meshgrid(
        np.arange(hc, dtype=np.float32) * 2.0,
        np.arange(wc, dtype=np.float32) * 2.0,
        indexing="ij",
    )
    dyc = np.zeros((hc, wc), dtype=np.float32)
    dxc = np.zeros((hc, wc), dtype=np.float32)

    hr_cube_paths: list[Path] = [fc_000_path]
    hr_cube_times: list[str] = [latest_iso]
    xs_row = np.arange(HR_WIDTH, dtype=np.float32)
    xs_c = np.clip(xs_row * 0.5, 0.0, wc - 1.0)

    fc_2h_u16: np.ndarray | None = None
    for step in range(1, NOWCAST_STEPS + 1):
        lead_min = step * NOWCAST_STEP_MINUTES
        valid_dt = latest_dt + timedelta(minutes=lead_min)
        valid_iso = _fmt_iso_utc(valid_dt)

        # 中点法半拉格朗日回溯（粗网格 0.08°）
        py1 = np.clip((yyc - dyc) * scale_y, 0.0, ch - 1.0)
        px1 = np.clip((xxc - dxc) * scale_x, 0.0, cw - 1.0)
        vy1 = map_coordinates(vy_c, [py1, px1], order=1, mode="nearest")
        vx1 = map_coordinates(vx_c, [py1, px1], order=1, mode="nearest")
        pym = np.clip((yyc - (dyc + 0.5 * vy1)) * scale_y, 0.0, ch - 1.0)
        pxm = np.clip((xxc - (dxc + 0.5 * vx1)) * scale_x, 0.0, cw - 1.0)
        dyc += map_coordinates(vy_c, [pym, pxm], order=1, mode="nearest")
        dxc += map_coordinates(vx_c, [pym, pxm], order=1, mode="nearest")

        # 90–120 分钟轻度向 NWP 收敛（0 -> 0.15），兼顾 4km 锐度与长时效平滑衔接
        w_nwp = 0.0
        nwp_mr_u10: np.ndarray | None = None
        if lead_min > 90 and nwp_frames:
            nwp_rate = _lookup_nwp_frame_nearest(nwp_frames, valid_dt)
            if nwp_rate is not None:
                w_nwp = 0.15 * ((lead_min - 90.0) / 30.0)
                nwp_mr_u10 = nwp_rate / VALUE_SCALE

        out_u16 = np.empty((HR_HEIGHT, HR_WIDTH), dtype=np.uint16)
        for r_start in range(0, HR_HEIGHT, 300):
            r_end = min(HR_HEIGHT, r_start + 300)
            ys_row = np.arange(r_start, r_end, dtype=np.float32)
            ys_c = np.clip(ys_row * 0.5, 0.0, hc - 1.0)
            gyc, gxc = np.meshgrid(ys_c, xs_c, indexing="ij")
            d_y = map_coordinates(dyc, [gyc, gxc], order=1, mode="nearest")
            d_x = map_coordinates(dxc, [gyc, gxc], order=1, mode="nearest")
            adv = map_coordinates(
                latest_f32,
                [ys_row[:, None] - d_y, xs_row[None, :] - d_x],
                order=1,
                mode="constant",
                cval=0.0,
            )
            if w_nwp > 0.0 and nwp_mr_u10 is not None:
                nwp_strip = _resample_mr_to_hr_strip(nwp_mr_u10, r_start, r_end)
                adv = (1.0 - w_nwp) * adv + w_nwp * nwp_strip
            out_u16[r_start:r_end, :] = np.clip(np.rint(adv), 0, 65535).astype(np.uint16)

        fpath = run_dir / f"fc_{lead_min:03d}m.u16.z"
        write_u16_frame(fpath, out_u16)
        rel = os.path.relpath(fpath, root_dir())
        frames_meta[valid_iso] = {"path": rel, "phase": "nowcast", "grid": "hr"}
        times_ordered.append(valid_iso)
        phases_map[valid_iso] = "nowcast"
        hr_cube_paths.append(fpath)
        hr_cube_times.append(valid_iso)

        if step == NOWCAST_STEPS:
            fc_2h_u16 = out_u16
        else:
            del out_u16

    del latest_f32, yyc, xxc, dyc, dxc
    gc.collect()

    # 4. 构建 0–2 小时 5 分钟高频空间块索引（hr_cube.bin）
    hr_cube_path = run_dir / "hr_cube.bin"
    build_spatial_cube(hr_cube_path, hr_cube_paths, hr_cube_times, GRID_META_HR, band_blocks=6)

    # 5. 未来 2.5–6 小时余弦融合（30 分钟步长，0.1°）+ 7–54 小时 NWP 演变（1 小时步长，0.1°）
    mr_cube_paths: list[Path] = []
    mr_cube_times: list[str] = []

    if nwp_frames:
        # 将 +2h 4km 场降采样到 0.1°，并按 30 分钟步长继续外推至 +6h 与 NWP 余弦融合
        base_mr = _resample_grid_to_mr(
            (fc_2h_u16.astype(np.float32) * VALUE_SCALE) if fc_2h_u16 is not None else np.zeros((HR_HEIGHT, HR_WIDTH), dtype=np.float32),
            GRID_META_HR,
        )
        # 粗速度场从 0.04° px/5m 换算为 0.1° px/30m：× (0.04 / 0.1) × (30 / 5) = × 2.4
        vy_mr_c = vy_c * 2.4
        vx_mr_c = vx_c * 2.4
        yy_mr, xx_mr = np.meshgrid(
            np.arange(MR_HEIGHT, dtype=np.float32),
            np.arange(MR_WIDTH, dtype=np.float32),
            indexing="ij",
        )
        dy_mr = np.zeros((MR_HEIGHT, MR_WIDTH), dtype=np.float32)
        dx_mr = np.zeros((MR_HEIGHT, MR_WIDTH), dtype=np.float32)
        sy_mr = (ch - 1.0) / (MR_HEIGHT - 1.0)
        sx_mr = (cw - 1.0) / (MR_WIDTH - 1.0)

        for b_idx, lead_min in enumerate(range(150, BLEND_END_HOURS * 60 + 1, 30), start=1):
            valid_dt = latest_dt + timedelta(minutes=lead_min)
            valid_iso = _fmt_iso_utc(valid_dt)

            py1 = np.clip((yy_mr - dy_mr) * sy_mr, 0.0, ch - 1.0)
            px1 = np.clip((xx_mr - dx_mr) * sx_mr, 0.0, cw - 1.0)
            vy1 = map_coordinates(vy_mr_c, [py1, px1], order=1, mode="nearest")
            vx1 = map_coordinates(vx_mr_c, [py1, px1], order=1, mode="nearest")
            pym = np.clip((yy_mr - (dy_mr + 0.5 * vy1)) * sy_mr, 0.0, ch - 1.0)
            pxm = np.clip((xx_mr - (dx_mr + 0.5 * vx1)) * sx_mr, 0.0, cw - 1.0)
            dy_mr += map_coordinates(vy_mr_c, [pym, pxm], order=1, mode="nearest")
            dx_mr += map_coordinates(vx_mr_c, [pym, pxm], order=1, mode="nearest")
            adv_mr = map_coordinates(base_mr, [yy_mr - dy_mr, xx_mr - dx_mr], order=1, mode="constant", cval=0.0)

            u = (lead_min - 120.0) / float((BLEND_END_HOURS - 2) * 60)
            w_nwp = 0.15 + 0.85 * 0.5 * (1.0 - math.cos(math.pi * min(1.0, max(0.0, u))))
            nwp_rate = _lookup_nwp_frame_nearest(nwp_frames, valid_dt)
            if nwp_rate is not None:
                blended = (1.0 - w_nwp) * adv_mr + w_nwp * nwp_rate
            else:
                blended = adv_mr

            fpath = run_dir / f"blend_{lead_min:03d}m.u16.z"
            u16_b = np.clip(np.rint(blended / VALUE_SCALE), 0, 65535).astype(np.uint16)
            write_u16_frame(fpath, u16_b)
            rel = os.path.relpath(fpath, root_dir())
            frames_meta[valid_iso] = {"path": rel, "phase": "blend", "grid": "mr"}
            times_ordered.append(valid_iso)
            phases_map[valid_iso] = "blend"
            mr_cube_paths.append(fpath)
            mr_cube_times.append(valid_iso)

        # 未来 7–54 小时逐小时引用已缓存的光流补帧 NWP 0.1° 文件（零重复拷贝磁盘）
        # 对齐到整点小时，便于前后端与小时预报统一
        t_start_h = (latest_dt + timedelta(hours=BLEND_END_HOURS + 1)).replace(minute=0, second=0, microsecond=0)
        t_end_h = latest_dt + timedelta(hours=NWP_HORIZON_HOURS)
        cur_h = t_start_h
        while cur_h <= t_end_h:
            iso_h = _fmt_iso_utc(cur_h)
            nwp_path = nwp_frames.get(iso_h)
            if nwp_path is not None and nwp_path.exists() and iso_h not in frames_meta:
                rel = os.path.relpath(nwp_path, root_dir())
                frames_meta[iso_h] = {"path": rel, "phase": "nwp", "grid": "mr"}
                times_ordered.append(iso_h)
                phases_map[iso_h] = "nwp"
                mr_cube_paths.append(nwp_path)
                mr_cube_times.append(iso_h)
            cur_h += timedelta(hours=1)

    nwp_cube_rel: str | None = None
    if mr_cube_paths:
        nwp_cube_path = run_dir / "nwp_cube.bin"
        build_spatial_cube(nwp_cube_path, mr_cube_paths, mr_cube_times, GRID_META_MR, band_blocks=13)
        nwp_cube_rel = os.path.relpath(nwp_cube_path, root_dir())

    del fc_2h_u16
    gc.collect()

    now_iso = datetime.now(timezone.utc).isoformat()
    payload: dict[str, Any] = {
        "model": "nowcast",
        "source": "noaa-rrqpe-glb5",
        "run_time": latest_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "obs_time": _fmt_iso_utc(latest_dt),
        "key": run_key,
        "times": times_ordered,
        "field_times": {"precip_nowcast": times_ordered},
        "phases": phases_map,
        "frames": frames_meta,
        "hr_cube": os.path.relpath(hr_cube_path, root_dir()),
        "nwp_cube": nwp_cube_rel,
        "nwp_source": nwp_source,
        "nwp_run_key": nwp_run_key,
        "qc_version": NOWCAST_QC_VERSION,
        "tracked_features": n_features,
        "frame_count": len(times_ordered),
        "horizon_hours": int(round((_parse_iso_utc(times_ordered[-1]) - latest_dt).total_seconds() / 3600.0))
        if times_ordered and _parse_iso_utc(times_ordered[-1])
        else 2,
        "state": "ready",
        "error": None,
        "grid": dict(GRID_META_HR),
        "published_at": now_iso,
        "checked_at": now_iso,
    }

    # 原子发布，并保留上一批次宽限期副本
    prev = read_status()
    if prev.get("key") and prev.get("key") != run_key:
        prev_dir = _runs_dir() / str(prev["key"])
        if prev_dir.exists():
            write_json(prev_dir / "published.json", prev)
    write_json(run_dir / "published.json", payload)
    write_json(_status_path(), payload)

    _cleanup_old_artifacts(run_key, obs_entries)
    trim_process_memory()
    return payload


def _cleanup_old_artifacts(active_key: str, obs_entries: list[tuple[datetime, Path]]) -> None:
    """回收超出宽限期的历史短临批次与过期观测帧，保持总磁盘占用 <35 MB。"""
    now_ts = datetime.now(timezone.utc).timestamp()
    keep_obs = {p.name for _, p in obs_entries[-OBS_KEEP_FRAMES:]}
    try:
        for p in _obs_dir().glob("*.u16.z"):
            if p.name not in keep_obs:
                p.unlink(missing_ok=True)
    except OSError:
        pass

    try:
        run_dirs = sorted(
            [p for p in _runs_dir().iterdir() if p.is_dir() and p.name != active_key],
            key=lambda p: p.name,
            reverse=True,
        )
        for idx, rdir in enumerate(run_dirs):
            # 最多保留紧邻上一批次且在宽限期内
            if idx == 0 and (now_ts - rdir.stat().st_mtime) < OLD_RUN_GRACE_SECONDS:
                continue
            shutil.rmtree(rdir, ignore_errors=True)
    except OSError:
        pass


async def sync_nowcast_once() -> bool:
    """拉取最新 NOAA RRQPE GLB-5 帧并刷新 56 小时短临降水批次。"""
    root_dir().mkdir(parents=True, exist_ok=True)
    _obs_dir().mkdir(parents=True, exist_ok=True)
    _runs_dir().mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        remote_list = await _list_recent_glb5_keys(client, hours_back=3)
        if not remote_list:
            raise RuntimeError("NOAA RRQPE S3 暂未检索到 GLB-5 数据")

        target_list = remote_list[-OBS_KEEP_FRAMES:]
        latest_remote_dt = target_list[-1][0]
        latest_key = _fmt_key(latest_remote_dt)

        active = read_status()
        # 仅当有新实况帧、或当前批次尚无 NWP 融合而本地 NWP 已就绪时才重建
        downloaded_new = False
        for scan_dt, s3_key in target_list:
            local_p = _obs_dir() / f"{_fmt_key(scan_dt)}.u16.z"
            if local_p.exists():
                continue
            url = f"{RRQPE_S3_BASE}/{s3_key}"
            resp = await client.get(url, timeout=30.0)
            resp.raise_for_status()
            arr_u16 = await asyncio.to_thread(_decode_rrqpe_ea_u16, resp.content)
            await asyncio.to_thread(write_u16_frame, local_p, arr_u16)
            del arr_u16
            downloaded_new = True

    # 汇总本地可用观测帧
    obs_entries: list[tuple[datetime, Path]] = []
    for p in sorted(_obs_dir().glob("*.u16.z")):
        try:
            dt = datetime.strptime(p.stem.replace(".u16", ""), "%Y%m%dT%H%M").replace(tzinfo=timezone.utc)
            obs_entries.append((dt, p))
        except ValueError:
            continue
    if not obs_entries:
        raise RuntimeError("本地无可用 RRQPE 观测帧")

    nwp_bundle = await asyncio.to_thread(_ensure_nwp_morphed_cache)
    nwp_ready_key = nwp_bundle[1] if nwp_bundle else None
    already_fresh = (
        not downloaded_new
        and active.get("key") == latest_key
        and active.get("state") == "ready"
        and active.get("nwp_run_key") == nwp_ready_key
        and active.get("qc_version") == NOWCAST_QC_VERSION
    )
    if already_fresh:
        return True

    payload = await asyncio.to_thread(_build_nowcast_run_sync, obs_entries, nwp_bundle)
    SYNC_STATE["active_run"] = payload["key"]
    SYNC_STATE["obs_time"] = payload["obs_time"]
    SYNC_STATE["nwp_source"] = payload.get("nwp_source")
    SYNC_STATE["frame_count"] = payload["frame_count"]
    SYNC_STATE["last_error"] = None
    SYNC_STATE["updated_at"] = payload["checked_at"]
    log.info(
        "短临降水批次已发布: key=%s obs=%s frames=%d (features=%d, nwp=%s/%s)",
        payload["key"],
        payload["obs_time"],
        payload["frame_count"],
        payload.get("tracked_features", 0),
        payload.get("nwp_source"),
        payload.get("nwp_run_key"),
    )
    return True


async def precip_nowcast_sync_loop() -> None:
    """Worker 后台守护协程：每 5 分钟检查并同步最新 NOAA RRQPE 短临降水。"""
    await asyncio.sleep(3)
    while True:
        try:
            await sync_nowcast_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            SYNC_STATE["last_error"] = str(exc)
            log.warning("短临降水后台同步异常: %s", exc)
        await asyncio.sleep(POLL_SECONDS)


# ── 单点分钟级降水查询与中文智能摘要（Web 端毫秒级 O(1) 读取） ────────────────────

def classify_rain_rate(mm_h: float) -> tuple[str, str]:
    """按气象短时雨强标准分级（返回 中文等级, 英文编码）。"""
    v = float(mm_h)
    if v < 0.1:
        return "无雨", "none"
    if v < 0.5:
        return "微雨", "drizzle"
    if v < 2.5:
        return "小雨", "light"
    if v < 8.0:
        return "中雨", "moderate"
    if v < 16.0:
        return "大雨", "heavy"
    return "暴雨", "storm"


MAX_LIVE_ANCHOR_LAG_MINUTES = 180.0


def _build_chinese_summary(
    minutely_vals: list[float],
    hourly_48h: list[dict[str, Any]],
    *,
    anchor_dt: datetime | None = None,
) -> tuple[str, int | None, int | None, float, int | None]:
    """生成贴近商业短临体验的简洁中文降水预报摘要。"""
    rain_thr = 0.1
    n = len(minutely_vals)
    peak_val = max(minutely_vals) if minutely_vals else 0.0
    peak_min = minutely_vals.index(peak_val) if peak_val >= rain_thr else None

    raining_now = n > 0 and minutely_vals[0] >= rain_thr
    start_min: int | None = None
    stop_min: int | None = None

    if raining_now:
        start_min = 0
        # 连续 5 分钟无雨判定为降雨停止，避免单分钟抖动
        dry_run = 0
        for m in range(1, n):
            if minutely_vals[m] < rain_thr:
                dry_run += 1
                if dry_run >= 5:
                    stop_min = m - 4
                    break
            else:
                dry_run = 0
        cur_lvl, _ = classify_rain_rate(minutely_vals[0])
        peak_lvl, _ = classify_rain_rate(peak_val)
        if stop_min is not None:
            summary = f"当前有{cur_lvl}，预计约 {stop_min} 分钟后渐止"
        elif peak_lvl != cur_lvl and peak_val >= minutely_vals[0] * 1.5 and peak_min and peak_min >= 10:
            summary = f"当前有{cur_lvl}，约 {peak_min} 分钟后转{peak_lvl}（峰值 {peak_val:.1f} mm/h）"
        else:
            summary = f"当前有{cur_lvl}，未来 2 小时将持续降水"
        return summary, start_min, stop_min, round(peak_val, 2), peak_min

    # 当前无雨：检测未来 2 小时是否转雨（连续 3 分钟 >= 0.1 mm/h）
    wet_run = 0
    for m in range(1, n):
        if minutely_vals[m] >= rain_thr:
            wet_run += 1
            if wet_run >= 3:
                start_min = m - 2
                break
        else:
            wet_run = 0

    if start_min is not None:
        peak_lvl, _ = classify_rain_rate(peak_val)
        # 查找转雨后是否停止
        dry_run = 0
        for m in range(start_min + 3, n):
            if minutely_vals[m] < rain_thr:
                dry_run += 1
                if dry_run >= 5:
                    stop_min = m - 4
                    break
            else:
                dry_run = 0
        if stop_min is not None:
            dur = max(5, stop_min - start_min)
            summary = f"预计约 {start_min} 分钟后开始{peak_lvl}，持续约 {dur} 分钟"
        else:
            summary = f"预计约 {start_min} 分钟后开始{peak_lvl}（峰值 {peak_val:.1f} mm/h）"
        return summary, start_min, stop_min, round(peak_val, 2), peak_min

    # 未来 2 小时无明显降水：顺带查看 2–48h 融合小时趋势给出一句前瞻
    for idx, item in enumerate(hourly_48h):
        val = float(item.get("rain_rate_mm_h") or 0.0)
        if val < 0.2:
            continue
        t_raw = item.get("time")
        item_dt = _parse_iso_utc(t_raw) if isinstance(t_raw, str) else None
        if item_dt is not None and anchor_dt is not None:
            delta_h = (item_dt - anchor_dt).total_seconds() / 3600.0
            # 该整点小时 [item_dt, item_dt+1h) 完全落在已检测的 2h 分钟级窗口内则跳过
            if delta_h <= 1.0:
                continue
            hrs = max(2, int(round(delta_h)))
        else:
            hrs = idx + 3
        lvl, _ = classify_rain_rate(val)
        return f"未来 2 小时无明显降水，约 {hrs} 小时后可能有{lvl}", None, None, round(peak_val, 2), None

    return "未来 2 小时无明显降水", None, None, round(peak_val, 2), None


def query_point_nowcast(
    longitude: float,
    latitude: float,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """查询东亚（65°E–150°E, 0°N–60°N）任意经纬度的未来 120 分钟逐分钟降水与 48 小时连续整点趋势。"""
    lon = float(longitude)
    lat = float(latitude)
    if not (EAST_ASIA_WEST <= lon <= EAST_ASIA_EAST and EAST_ASIA_SOUTH <= lat <= EAST_ASIA_NORTH):
        raise ValueError(
            f"坐标 ({lon:.3f}°, {lat:.3f}°) 超出短临降水覆盖范围（东亚 {EAST_ASIA_WEST:g}°E–{EAST_ASIA_EAST:g}°E, "
            f"{EAST_ASIA_SOUTH:g}°N–{EAST_ASIA_NORTH:g}°N）"
        )

    status = read_status()
    hr_cube_rel = status.get("hr_cube")
    if status.get("state") != "ready" or not hr_cube_rel:
        raise RuntimeError("短临降水数据正在后台首次同步中，请稍候重试")

    hr_cube_path = root_dir() / str(hr_cube_rel)
    if not hr_cube_path.exists():
        raise RuntimeError("短临降水空间索引正在刷新，请稍候重试")

    times_5m, vals_5m = sample_spatial_cube_point(hr_cube_path, lon, lat)
    obs_dt = _parse_iso_utc(times_5m[0]) if times_5m else _parse_iso_utc(status.get("obs_time"))
    if obs_dt is None:
        obs_dt = datetime.now(timezone.utc).replace(second=0, microsecond=0)

    phases = status.get("phases") or {}
    timeline_map: dict[datetime, float] = {}
    for t_iso, v in zip(times_5m, vals_5m):
        dt = _parse_iso_utc(t_iso)
        if dt is not None:
            timeline_map[dt] = max(0.0, float(v))
    if not timeline_map:
        timeline_map[obs_dt] = 0.0
    hr_end_dt = max(timeline_map.keys())

    # 合并融合阶段（2.5–6h）与 NWP 阶段（7–54h）构造统一连续时序
    mr_times: list[str] = []
    nwp_exact_map: dict[datetime, float] = {}
    nwp_cube_rel = status.get("nwp_cube")
    if nwp_cube_rel:
        nwp_cube_path = root_dir() / str(nwp_cube_rel)
        if nwp_cube_path.exists():
            try:
                mr_times, mr_vals = sample_spatial_cube_point(nwp_cube_path, lon, lat)
                for t_iso, v in zip(mr_times, mr_vals):
                    dt = _parse_iso_utc(t_iso)
                    if dt is None:
                        continue
                    fv = max(0.0, float(v))
                    if phases.get(t_iso, "nwp") == "nwp":
                        nwp_exact_map[dt] = fv
                    if dt > hr_end_dt:
                        timeline_map[dt] = fv
            except Exception as exc:
                log.debug("读取短临 48h 趋势块失败: %s", exc)

    sorted_dts = sorted(timeline_map.keys())
    all_t_min = np.array([(dt - obs_dt).total_seconds() / 60.0 for dt in sorted_dts], dtype=np.float64)
    all_vals = np.array([timeline_map[dt] for dt in sorted_dts], dtype=np.float64)
    min_t_min = float(all_t_min[0])
    max_t_min = float(all_t_min[-1])
    max_dt_available = sorted_dts[-1]

    pchip = PchipInterpolator(all_t_min, all_vals, extrapolate=False) if len(all_t_min) >= 3 else None

    def _eval_series(query_mins: np.ndarray) -> np.ndarray:
        clipped = np.clip(query_mins, min_t_min, max_t_min)
        if pchip is not None:
            raw = np.nan_to_num(pchip(clipped), nan=float(all_vals[-1]))
        else:
            raw = np.interp(clipped, all_t_min, all_vals)
        return np.maximum(0.0, raw)

    # 实况扫描通常滞后真实时间 15–45 分钟：实时查询自动锚定到当前真实分钟，避免"现在"滞后半小时
    ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
    lag_min = (ref_now - obs_dt).total_seconds() / 60.0
    if 0.0 <= lag_min <= MAX_LIVE_ANCHOR_LAG_MINUTES and (
        (mr_times and lag_min + 120.0 <= max_t_min) or (not mr_times and lag_min <= 60.0)
    ):
        anchor_dt = ref_now
    else:
        anchor_dt = obs_dt
    anchor_offset_min = (anchor_dt - obs_dt).total_seconds() / 60.0

    # 未来 120 分钟逐分钟（0..119 min）与 5 分钟抽样（25 帧），均从 anchor_dt 起算
    def _clean_rate(v: float) -> float:
        fv = float(v)
        return 0.0 if fv < 0.05 else round(fv, 2)

    q_1m = anchor_offset_min + np.arange(120, dtype=np.float64)
    vals_1m = [_clean_rate(v) for v in _eval_series(q_1m)]

    q_5m = anchor_offset_min + np.arange(NOWCAST_STEPS + 1, dtype=np.float64) * float(NOWCAST_STEP_MINUTES)
    vals_5m_anchored = _eval_series(q_5m)
    step_5m_out = [
        {
            "minute": i * NOWCAST_STEP_MINUTES,
            "time": _fmt_iso_utc(anchor_dt + timedelta(minutes=i * NOWCAST_STEP_MINUTES)),
            "rain_rate_mm_h": _clean_rate(vals_5m_anchored[i]),
            "level": classify_rain_rate(_clean_rate(vals_5m_anchored[i]))[0],
        }
        for i in range(len(vals_5m_anchored))
    ]

    minutely_out = [
        {
            "minute": m,
            "time": _fmt_iso_utc(anchor_dt + timedelta(minutes=m)),
            "rain_rate_mm_h": vals_1m[m],
        }
        for m in range(len(vals_1m))
    ]

    # 构建从当前整点起连续 48 小时的逐整点融合趋势（无跳小时、不回捞当前时刻之前的旧实况）
    start_hour_dt = anchor_dt.replace(minute=0, second=0, microsecond=0)
    hr_phase_end_dt = obs_dt + timedelta(hours=2)
    blend_end_dt = obs_dt + timedelta(hours=BLEND_END_HOURS)
    hourly_48h: list[dict[str, Any]] = []
    for h_idx in range(48):
        h_dt = start_hour_dt + timedelta(hours=h_idx)
        if h_dt > max_dt_available:
            break
        h_iso = _fmt_iso_utc(h_dt)
        if h_dt in nwp_exact_map:
            rv = _clean_rate(nwp_exact_map[h_dt])
            phase = "nwp"
        else:
            win_start = max(anchor_offset_min, min_t_min, (h_dt - obs_dt).total_seconds() / 60.0)
            win_end = min(max_t_min, (h_dt + timedelta(hours=1) - obs_dt).total_seconds() / 60.0)
            if win_end <= win_start:
                sample_mins = np.array([win_start], dtype=np.float64)
            else:
                sample_mins = np.arange(win_start, win_end, 5.0, dtype=np.float64)
                if sample_mins.size == 0:
                    sample_mins = np.array([win_start], dtype=np.float64)
            rv = _clean_rate(float(np.mean(_eval_series(sample_mins))))
            if h_dt <= hr_phase_end_dt:
                phase = "nowcast"
            elif h_dt <= blend_end_dt:
                phase = "blend"
            else:
                phase = "nwp"
        hourly_48h.append(
            {
                "time": h_iso,
                "rain_rate_mm_h": rv,
                "level": classify_rain_rate(rv)[0],
                "phase": phase,
            }
        )

    summary, start_min, stop_min, peak_val, peak_min = _build_chinese_summary(
        vals_1m,
        hourly_48h,
        anchor_dt=anchor_dt,
    )
    raw_cur_rate = vals_1m[0] if vals_1m else 0.0
    # 低于 0.1 mm/h 气象降水阈值统一归零，避免前端 toFixed(1) 将 0.06 四舍五入显示为"0.1 mm/h · 无雨"
    cur_rate = 0.0 if raw_cur_rate < 0.1 else raw_cur_rate
    cur_level, cur_code = classify_rain_rate(cur_rate)

    return {
        "source": "NOAA RRQPE GLB-5 + 晴川光流外推"
        + (f" + {str(status.get('nwp_source')).upper()}" if status.get("nwp_source") else ""),
        "run_key": status.get("key"),
        "obs_time": status.get("obs_time"),
        "anchor_time": _fmt_iso_utc(anchor_dt),
        "updated_at": status.get("published_at") or status.get("checked_at"),
        "resolution_km": 4,
        "latitude": round(lat, 4),
        "longitude": round(lon, 4),
        "summary": summary,
        "current": {
            "rain_rate_mm_h": cur_rate,
            "level": cur_level,
            "level_code": cur_code,
            "is_raining": cur_rate >= 0.1,
        },
        "stats_2h": {
            "peak_mm_h": peak_val,
            "peak_in_minutes": peak_min,
            "rain_start_in_minutes": start_min,
            "rain_stop_in_minutes": stop_min,
            "accumulated_mm": round(sum(vals_1m) / 60.0, 2),
        },
        "minutely": minutely_out,
        "step_5m": step_5m_out,
        "hourly_48h": hourly_48h,
    }
