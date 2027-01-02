"""自主商用 ECMWF Open Data 51 成员集合预报引擎（中国区 0.25° 裁剪 + 增量落盘）。

数据源：AWS Open Data 公开 ECMWF IFS 集合预报（CC-BY-4.0 允许商业使用，零 Open-Meteo 依赖）。
通过 .index 文件精确按字节区间（HTTP Range）拉取核心地面要素，使用 eccodes 内存解码并裁剪至中国及周边区域
（15°N–55°N, 70°E–138°E），以 float16 压缩存储于本地数据目录，单批次总占用 < 250 MB。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from .config import get_settings

log = logging.getLogger("ensemble_china")

ECMWF_S3_BASE = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
SHANGHAI_TZ = timezone(timedelta(hours=8))

# 中国及周边区域 0.25° 裁剪边界（161 × 273 = 43,953 格点）
LAT_MIN, LAT_MAX = 15.0, 55.0
LON_MIN, LON_MAX = 70.0, 138.0
GRID_STEP = 0.25
N_LAT = int(round((LAT_MAX - LAT_MIN) / GRID_STEP)) + 1  # 161 (55.0 -> 15.0)
N_LON = int(round((LON_MAX - LON_MIN) / GRID_STEP)) + 1  # 273 (70.0 -> 138.0)
N_MEMBERS = 51  # 0=cf 控制预报, 1..50=pf 扰动成员

# 覆盖未来 7 天：0–72h 逐 3h（25 步） + 78–168h 逐 6h（16 步）= 41 步
STEPS: list[int] = list(range(0, 75, 3)) + list(range(78, 174, 6))
TARGET_PARAMS = {"2t", "100u", "100v", "ssrd", "tp"}
SUPPORTED_VARIABLES: dict[str, dict[str, str]] = {
    "temperature_2m": {"label": "2m 气温", "unit": "°C"},
    "wind_speed_100m": {"label": "100m 风速", "unit": "m/s"},
    "shortwave_radiation": {"label": "总短波辐射 (GHI)", "unit": "W/m²"},
    "precipitation": {"label": "降水量", "unit": "mm"},
}

VAR_ORDER = ("temperature_2m", "wind_speed_100m", "ssrd_mj", "tp_mm")
VAR_INDEX = {name: idx for idx, name in enumerate(VAR_ORDER)}
_API_VAR_TO_CUBE_IDX: dict[str, int] = {
    "temperature_2m": VAR_INDEX["temperature_2m"],
    "wind_speed_100m": VAR_INDEX["wind_speed_100m"],
    "shortwave_radiation": VAR_INDEX["ssrd_mj"],
    "precipitation": VAR_INDEX["tp_mm"],
}


def _fadvise_safe(fd: int, advice_name: str) -> None:
    """安全下发 Linux posix_fadvise 提示，避免大网格随机点读污染容器页缓存。"""
    fadvise = getattr(os, "posix_fadvise", None)
    advice = getattr(os, advice_name, None)
    if fadvise is None or advice is None:
        return
    try:
        fadvise(fd, 0, 0, advice)
    except OSError:
        pass


def _pack_point_cube(
    t2m: np.ndarray,
    wind100: np.ndarray,
    ssrd_mj: np.ndarray,
    tp_mm: np.ndarray,
) -> np.ndarray:
    """打包为点局部连续布局 (N_LAT, N_LON, 4, N_MEMBERS) float16，单点查询仅需 2 次 ~816 B 连续读。"""
    cube = np.empty((N_LAT, N_LON, len(VAR_ORDER), N_MEMBERS), dtype=np.float16)
    for idx, arr in enumerate((t2m, wind100, ssrd_mj, tp_mm)):
        cube[:, :, idx, :] = np.transpose(arr, (1, 2, 0))
    return cube


def _save_npy_atomic(out_file: Path, cube: np.ndarray) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_file.with_suffix(".tmp.npy")
    with tmp_path.open("wb") as fp:
        np.save(fp, cube)
        fp.flush()
        _fadvise_safe(fp.fileno(), "POSIX_FADV_DONTNEED")
    tmp_path.replace(out_file)


def _read_npy_header(fp: Any) -> tuple[tuple[int, ...], bool, np.dtype[Any], int]:
    version = np.lib.format.read_magic(fp)
    if version == (1, 0):
        shape, fortran_order, dtype = np.lib.format.read_array_header_1_0(fp)
    elif version == (2, 0):
        shape, fortran_order, dtype = np.lib.format.read_array_header_2_0(fp)
    elif hasattr(np.lib.format, "read_array_header_3_0") and version == (3, 0):
        shape, fortran_order, dtype = np.lib.format.read_array_header_3_0(fp)
    else:
        shape, fortran_order, dtype = np.lib.format._read_array_header(fp, version)
    return shape, fortran_order, dtype, fp.tell()


def _pread_exact(fd: int, fp: Any, offset: int, size: int) -> bytes:
    pread = getattr(os, "pread", None)
    if pread is not None:
        chunk = pread(fd, size, offset)
        if len(chunk) == size:
            return chunk
        buf = bytearray(chunk)
        pos = offset + len(chunk)
        while len(buf) < size:
            part = pread(fd, size - len(buf), pos)
            if not part:
                raise EOFError(f"unexpected EOF reading {size} bytes at offset {offset}")
            buf.extend(part)
            pos += len(part)
        return bytes(buf)
    fp.seek(offset)
    data = fp.read(size)
    if len(data) != size:
        raise EOFError(f"unexpected EOF reading {size} bytes at offset {offset}")
    return data


POLL_SECONDS = int(os.getenv("ENSEMBLE_POLL_SECONDS", "1800"))
# 完整切换新起报后仅保留 1 批（新批次未同步完整时由 keep_run_ids 临时同时保留旧起报兜底）
MAX_KEEP_RUNS = 1
# 已有可用旧批次时，新批次至少达到这些门槛才切换 active_run，避免 S3 偶发 503 导致早期时次缺失引发查询 503
PROMOTE_MIN_STEPS_WITH_EXISTING = 16
PROMOTE_MIN_EARLY_STEPS_24H = 4
PROMOTE_MIN_STEPS_FIRST_BOOT = 4

SYNC_STATE: dict[str, Any] = {
    "active_run": None,
    "ready_steps": 0,
    "total_steps": len(STEPS),
    "syncing_run": None,
    "last_error": None,
    "updated_at": None,
}


def _root_dir() -> Path:
    custom = os.getenv("ENSEMBLE_DATA_DIR")
    if custom:
        return Path(custom)
    return get_settings().data_dir / "ensemble"


def _status_path() -> Path:
    return _root_dir() / "status.json"


def _load_status() -> dict[str, Any]:
    p = _status_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def _save_status(payload: dict[str, Any]) -> None:
    root = _root_dir()
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "status.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_status_path())


def _format_sync_error(err: Exception, *, step: int | None = None) -> str:
    """将上游 S3 / 网络异常压缩为适合管理后台展示的简明中文提示。"""
    prefix = f"step {step}h: " if step is not None else ""
    if isinstance(err, httpx.HTTPStatusError):
        code = err.response.status_code
        if code == 503:
            return f"{prefix}上游 ECMWF S3 瞬时限流 (HTTP 503)，5 分钟后自动续传"
        if code == 429:
            return f"{prefix}上游 ECMWF S3 频率受限 (HTTP 429)，5 分钟后自动续传"
        return f"{prefix}上游 ECMWF S3 返回 HTTP {code}"
    if isinstance(err, httpx.TimeoutException):
        return f"{prefix}上游 ECMWF S3 请求超时，5 分钟后自动续传"
    if isinstance(err, httpx.HTTPError):
        return f"{prefix}上游 ECMWF S3 网络波动 ({type(err).__name__})，5 分钟后自动续传"
    first_line = (str(err).strip().splitlines() or [type(err).__name__])[0]
    return f"{prefix}{first_line[:160]}"


def _sanitize_error_text(raw: Any) -> str | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if "503 Service Unavailable" in text and "ecmwf-forecasts.s3" in text:
        prefix = f"{text.split(':', 1)[0]}: " if text.startswith("step ") and ":" in text else ""
        return f"{prefix}上游 ECMWF S3 瞬时限流 (HTTP 503)，5 分钟后自动续传"
    first_line = text.splitlines()[0].strip()
    return first_line[:180]


def ensemble_status() -> dict[str, Any]:
    disk = _load_status()
    raw_err = disk.get("last_error") if "last_error" in disk else SYNC_STATE.get("last_error")
    return {
        "source": "ECMWF Open Data (IFS 0.25° Ensemble · CC-BY-4.0)",
        "domain": {"lat_min": LAT_MIN, "lat_max": LAT_MAX, "lon_min": LON_MIN, "lon_max": LON_MAX, "resolution_deg": GRID_STEP},
        "members": N_MEMBERS,
        "variables": SUPPORTED_VARIABLES,
        "active_run": disk.get("active_run") or SYNC_STATE.get("active_run"),
        "ready_steps": disk.get("ready_steps", SYNC_STATE.get("ready_steps", 0)),
        "total_steps": len(STEPS),
        "syncing_run": disk.get("syncing_run") if "syncing_run" in disk else SYNC_STATE.get("syncing_run"),
        "last_error": _sanitize_error_text(raw_err),
        "updated_at": disk.get("updated_at") or SYNC_STATE.get("updated_at"),
    }


def _parse_run_time(run_id: str) -> datetime:
    # run_id 格式：20261212_00z
    day_part, hh_part = run_id.split("_")
    return datetime.strptime(f"{day_part}{hh_part[:2]}", "%Y%m%d%H").replace(tzinfo=timezone.utc)


def _index_url(day_str: str, hh_str: str, step: int) -> str:
    return f"{ECMWF_S3_BASE}/{day_str}/{hh_str}/ifs/0p25/enfo/{day_str}{hh_str[:2]}0000-{step}h-enfo-ef.index"


def _grib_url(day_str: str, hh_str: str, step: int) -> str:
    return f"{ECMWF_S3_BASE}/{day_str}/{hh_str}/ifs/0p25/enfo/{day_str}{hh_str[:2]}0000-{step}h-enfo-ef.grib2"


async def discover_latest_run(client: httpx.AsyncClient) -> tuple[str, str] | None:
    """探测 ECMWF AWS S3 上最新可用的 00z / 12z 完整集合预报起报（优先已出到 168h 或 24h 的批次）。"""
    now_utc = datetime.now(timezone.utc)
    for delta in (0, 1, 2):
        day_str = (now_utc - timedelta(days=delta)).strftime("%Y%m%d")
        for hh_str in ("12z", "00z"):
            try:
                r = await client.head(_index_url(day_str, hh_str, 24), timeout=12.0)
                if r.status_code == 200:
                    return day_str, hh_str
            except httpx.HTTPError:
                continue
    return None


S3_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
S3_MAX_ATTEMPTS = 6
S3_BATCH_PACE_SECONDS = 0.25
S3_STEP_PACE_SECONDS = 0.35


def _parse_retry_after(resp: httpx.Response) -> float | None:
    raw = (resp.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, min(30.0, float(raw)))
    except ValueError:
        return None


async def _s3_get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
    max_attempts: int = S3_MAX_ATTEMPTS,
) -> httpx.Response:
    """对 AWS S3 瞬时 503 SlowDown / 429 / 网络抖动执行带抖动的指数退避重试。"""
    last_exc: Exception | None = None
    last_resp: httpx.Response | None = None
    for attempt in range(max_attempts):
        try:
            resp = await client.get(url, headers=headers, timeout=timeout)
            last_resp = resp
            if resp.status_code not in S3_RETRYABLE_STATUS:
                return resp
            if attempt + 1 < max_attempts:
                retry_after = _parse_retry_after(resp)
                base_delay = retry_after if retry_after is not None else min(30.0, 1.5 * (2**attempt))
                delay = min(30.0, base_delay + random.uniform(0.3, 1.2))
                await asyncio.sleep(delay)
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt + 1 < max_attempts:
                delay = min(30.0, 1.5 * (2**attempt) + random.uniform(0.3, 1.2))
                await asyncio.sleep(delay)
    if last_resp is not None:
        return last_resp
    assert last_exc is not None
    raise last_exc


def _merge_byte_ranges(entries: list[dict[str, Any]], max_gap: int = 524_288, max_chunk: int = 8 * 1024 * 1024) -> list[tuple[int, int, list[dict[str, Any]]]]:
    """将按 offset 排序的 GRIB2 消息合并成少量连续 HTTP Range 请求，大幅减少网络往返并控制单次内存峰值。"""
    sorted_entries = sorted(entries, key=lambda x: int(x["_offset"]))
    batches: list[tuple[int, int, list[dict[str, Any]]]] = []
    for item in sorted_entries:
        off = int(item["_offset"])
        length = int(item["_length"])
        end = off + length - 1
        if not batches:
            batches.append((off, end, [item]))
            continue
        b_start, b_end, b_items = batches[-1]
        if off <= b_end + max_gap and (end - b_start + 1) <= max_chunk:
            batches[-1] = (b_start, max(b_end, end), b_items + [item])
        else:
            batches.append((off, end, [item]))
    return batches


def _decode_and_crop_grib_message(raw_msg: bytes) -> np.ndarray:
    """用 eccodes 从内存 bytes 解码单条全球 0.25° GRIB2 消息，并裁剪为中国区 (161, 273) 数组（纬度 55N->15N, 经度 70E->138E）。"""
    import eccodes

    gid = eccodes.codes_new_from_message(raw_msg)
    try:
        ni = int(eccodes.codes_get(gid, "Ni"))
        nj = int(eccodes.codes_get(gid, "Nj"))
        lat_first = float(eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees"))
        lon_first = float(eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees"))
        vals = eccodes.codes_get_values(gid).reshape((nj, ni))
    finally:
        eccodes.codes_release(gid)

    # 统一纬度从北到南（90 -> -90）
    if lat_first < 0:
        vals = vals[::-1, :]
        lat_first = -lat_first

    # 经度归一化：支持 0..359.75 或 -180..179.75
    r0 = int(round((lat_first - LAT_MAX) / GRID_STEP))
    r1 = r0 + N_LAT
    if lon_first < 0:
        c0 = int(round((LON_MIN - lon_first) / GRID_STEP))
    else:
        c0 = int(round(((LON_MIN - lon_first) % 360.0) / GRID_STEP))
    c1 = c0 + N_LON

    if c1 <= ni:
        cropped = vals[r0:r1, c0:c1]
    else:
        part1 = vals[r0:r1, c0:ni]
        part2 = vals[r0:r1, 0 : (c1 - ni)]
        cropped = np.concatenate([part1, part2], axis=1)
    return cropped.astype(np.float32, copy=False)


async def _sync_one_step(client: httpx.AsyncClient, day_str: str, hh_str: str, step: int, out_file: Path) -> bool:
    """拉取单个预报时次的 51 成员核心变量并保存为点局部 float16 .npy（支持极低页缓存随机点读）。"""
    if out_file.exists():
        return True
    # 兼容迁移：如果旧版 .npz 存在，直接转为 .npy 后删除 .npz
    legacy_npz = out_file.with_suffix(".npz")
    if legacy_npz.exists():
        def _convert_legacy() -> None:
            with np.load(legacy_npz) as z:
                cube = _pack_point_cube(*(z[k] for k in VAR_ORDER))
            _save_npy_atomic(out_file, cube)
            legacy_npz.unlink(missing_ok=True)
        await asyncio.to_thread(_convert_legacy)
        return True

    idx_resp = await _s3_get_with_retry(client, _index_url(day_str, hh_str, step), timeout=20.0)
    if idx_resp.status_code != 200:
        return False

    want: list[dict[str, Any]] = []
    for line in idx_resp.text.splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("levtype") != "sfc":
            continue
        if rec.get("param") not in TARGET_PARAMS:
            continue
        if rec.get("type") not in ("cf", "pf"):
            continue
        want.append(rec)

    if not want:
        return False

    # 分配 (51, 161, 273) 数组
    t2m = np.full((N_MEMBERS, N_LAT, N_LON), np.nan, dtype=np.float32)
    u100 = np.full((N_MEMBERS, N_LAT, N_LON), np.nan, dtype=np.float32)
    v100 = np.full((N_MEMBERS, N_LAT, N_LON), np.nan, dtype=np.float32)
    ssrd = np.full((N_MEMBERS, N_LAT, N_LON), np.nan, dtype=np.float32)
    tp = np.full((N_MEMBERS, N_LAT, N_LON), np.nan, dtype=np.float32)

    grib_url = _grib_url(day_str, hh_str, step)
    batches = _merge_byte_ranges(want)

    try:
        for batch_idx, (b_start, b_end, b_items) in enumerate(batches):
            if batch_idx > 0 and S3_BATCH_PACE_SECONDS > 0:
                await asyncio.sleep(S3_BATCH_PACE_SECONDS)
            resp = await _s3_get_with_retry(
                client,
                grib_url,
                headers={"Range": f"bytes={b_start}-{b_end}"},
                timeout=60.0,
            )
            resp.raise_for_status()
            buf = resp.content

            def _decode_batch(raw_buf: bytes = buf, start_off: int = b_start, items_slice: list[dict[str, Any]] = b_items) -> None:
                for item in items_slice:
                    rel_off = int(item["_offset"]) - start_off
                    length = int(item["_length"])
                    msg = raw_buf[rel_off : rel_off + length]
                    m_idx = 0 if item.get("type") == "cf" else int(item.get("number", 0))
                    if not (0 <= m_idx < N_MEMBERS):
                        continue
                    arr = _decode_and_crop_grib_message(msg)
                    p = item.get("param")
                    if p == "2t":
                        t2m[m_idx] = arr - 273.15
                    elif p == "100u":
                        u100[m_idx] = arr
                    elif p == "100v":
                        v100[m_idx] = arr
                    elif p == "ssrd":
                        ssrd[m_idx] = arr
                    elif p == "tp":
                        tp[m_idx] = arr

            await asyncio.to_thread(_decode_batch)
            del buf, resp

        wind100 = np.hypot(u100, v100)
        # ssrd 单位为 J/m²（累计值可达数亿，超出 float16 上限 65504），存为 MJ/m²（除以 1e6）即可安全用 float16 精确表示
        ssrd_mj = ssrd / 1_000_000.0
        # tp 单位为 m，存为 mm（乘以 1000）用 float16 精度高
        tp_mm = tp * 1000.0

        def _write_npy() -> None:
            cube = _pack_point_cube(t2m, wind100, ssrd_mj, tp_mm)
            _save_npy_atomic(out_file, cube)

        await asyncio.to_thread(_write_npy)
        return True
    finally:
        del t2m, u100, v100, ssrd, tp
        from .runtime import trim_process_memory
        trim_process_memory()


def _cleanup_old_runs(keep_run_ids: set[str]) -> None:
    root = _root_dir()
    if not root.exists():
        return
    dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda p: p.name, reverse=True)
    kept = 0
    for d in dirs:
        if d.name in keep_run_ids or kept < MAX_KEEP_RUNS:
            kept += 1
            continue
        shutil.rmtree(d, ignore_errors=True)


def _list_step_files(run_dir: Path) -> dict[int, Path]:
    found: dict[int, Path] = {}
    if not run_dir.exists():
        return found
    for pattern in ("step_*.npz", "step_*.npy"):
        for p in run_dir.glob(pattern):
            parts = p.stem.split("_")
            if len(parts) == 2 and parts[0] == "step" and parts[1].isdigit():
                # .npy 优先覆盖旧 .npz
                found[int(parts[1])] = p
    return found


def _has_usable_run(run_id: str | None) -> bool:
    if not run_id:
        return False
    steps = _list_step_files(_root_dir() / run_id)
    early = sum(1 for s in steps if s <= 24)
    return len(steps) >= PROMOTE_MIN_STEPS_FIRST_BOOT and early >= 2


def _should_promote_run(ready_steps: list[int], *, has_existing_other: bool) -> bool:
    if not ready_steps:
        return False
    early_24h = sum(1 for s in ready_steps if s <= 24)
    if has_existing_other:
        return len(ready_steps) >= PROMOTE_MIN_STEPS_WITH_EXISTING and early_24h >= PROMOTE_MIN_EARLY_STEPS_24H
    return len(ready_steps) >= PROMOTE_MIN_STEPS_FIRST_BOOT and early_24h >= 1


async def sync_latest_ensemble_once() -> bool:
    """检查并增量同步最新一次 ECMWF 51 成员集合预报起报（中国区裁剪版），返回本轮是否已同步完整。"""
    try:
        import eccodes  # noqa: F401
    except ImportError:
        SYNC_STATE["last_error"] = "未安装 eccodes 库，集合预报同步暂停"
        return True

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=4, max_keepalive_connections=2)) as client:
        found = await discover_latest_run(client)
        if not found:
            SYNC_STATE["last_error"] = "暂未探测到最新 ECMWF 集合预报起报"
            return False
        day_str, hh_str = found
        run_id = f"{day_str}_{hh_str}"
        run_dir = _root_dir() / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        prev_active = _load_status().get("active_run") or SYNC_STATE.get("active_run")
        has_existing_other = bool(prev_active and prev_active != run_id and _has_usable_run(prev_active))

        SYNC_STATE["syncing_run"] = run_id
        SYNC_STATE["last_error"] = None

        ready_steps = sorted(_list_step_files(run_dir).keys())
        promoted = not has_existing_other and _should_promote_run(ready_steps, has_existing_other=False)
        fetched_any = False
        for step in STEPS:
            out_file = run_dir / f"step_{step:03d}.npy"
            if out_file.exists():
                continue
            if fetched_any and S3_STEP_PACE_SECONDS > 0:
                await asyncio.sleep(S3_STEP_PACE_SECONDS)
            fetched_any = True
            try:
                ok = await _sync_one_step(client, day_str, hh_str, step, out_file)
                if ok:
                    ready_steps.append(step)
                    ready_steps = sorted(set(ready_steps))
                    now_iso = datetime.now(timezone.utc).isoformat()
                    if _should_promote_run(ready_steps, has_existing_other=has_existing_other):
                        promoted = True
                        SYNC_STATE["active_run"] = run_id
                        SYNC_STATE["ready_steps"] = len(ready_steps)
                        SYNC_STATE["updated_at"] = now_iso
                        _save_status(
                            {
                                "active_run": run_id,
                                "ready_steps": len(ready_steps),
                                "steps": ready_steps,
                                "syncing_run": run_id,
                                "last_error": SYNC_STATE.get("last_error"),
                                "updated_at": now_iso,
                            }
                        )
            except Exception as err:
                short_err = _format_sync_error(err, step=step)
                log.warning("ECMWF 集合预报 %s step=%sh 同步失败: %s", run_id, step, err)
                SYNC_STATE["last_error"] = short_err
                continue

        SYNC_STATE["syncing_run"] = None
        complete = len(ready_steps) >= len(STEPS)
        if complete:
            SYNC_STATE["last_error"] = None
        if ready_steps and (promoted or _should_promote_run(ready_steps, has_existing_other=has_existing_other) or not has_existing_other):
            now_iso = datetime.now(timezone.utc).isoformat()
            SYNC_STATE["active_run"] = run_id
            SYNC_STATE["ready_steps"] = len(ready_steps)
            SYNC_STATE["updated_at"] = now_iso
            _save_status(
                {
                    "active_run": run_id,
                    "ready_steps": len(ready_steps),
                    "steps": ready_steps,
                    "syncing_run": None,
                    "last_error": SYNC_STATE.get("last_error"),
                    "updated_at": now_iso,
                }
            )
            keep_ids = {run_id}
            if prev_active and prev_active != run_id and not complete:
                keep_ids.add(prev_active)
            _cleanup_old_runs(keep_ids)
        elif has_existing_other and prev_active:
            # 本轮新起报拉取不完整时保留当前正在对外服务的旧起报，避免清空可用数据触发 503
            _cleanup_old_runs({prev_active, run_id})
        return complete


async def ensemble_sync_loop() -> None:
    """后台守护协程：定时从 ECMWF Open Data S3 增量拉取 51 成员中国区集合预报。"""
    # 启动后稍作延迟，让首页主预报缓存先完成预热
    await asyncio.sleep(5)
    while True:
        complete = True
        try:
            complete = await sync_latest_ensemble_once()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log.warning("集合预报后台同步异常: %s", err)
            SYNC_STATE["last_error"] = _format_sync_error(err)
            SYNC_STATE["syncing_run"] = None
            complete = False
        # 若本轮因 AWS S3 偶发 503 尚未补齐全部时次，5 分钟后增量续传，避免干等半小时
        sleep_s = POLL_SECONDS if complete else min(300, POLL_SECONDS)
        await asyncio.sleep(sleep_s)


def _grid_bilinear_coords(lat: float, lon: float) -> tuple[int, int, float, float]:
    fy = (LAT_MAX - lat) / GRID_STEP
    fx = (lon - LON_MIN) / GRID_STEP
    y0 = max(0, min(N_LAT - 2, int(math.floor(fy))))
    x0 = max(0, min(N_LON - 2, int(math.floor(fx))))
    wy = max(0.0, min(1.0, fy - y0))
    wx = max(0.0, min(1.0, fx - x0))
    return y0, x0, wy, wx


def _bilinear_combine(
    v00: np.ndarray,
    v01: np.ndarray,
    v10: np.ndarray,
    v11: np.ndarray,
    wy: float,
    wx: float,
) -> np.ndarray:
    return (
        v00 * (1 - wy) * (1 - wx)
        + v01 * (1 - wy) * wx
        + v10 * wy * (1 - wx)
        + v11 * wy * wx
    )


def _bilinear_sample(grid: np.ndarray, lat: float, lon: float) -> np.ndarray:
    """对 (51, 161, 273) 网格在 (lat, lon) 处做双线性插值，返回 (51,) 成员向量。"""
    y0, x0, wy, wx = _grid_bilinear_coords(lat, lon)
    v00 = grid[:, y0, x0].astype(np.float32)
    v01 = grid[:, y0, x0 + 1].astype(np.float32)
    v10 = grid[:, y0 + 1, x0].astype(np.float32)
    v11 = grid[:, y0 + 1, x0 + 1].astype(np.float32)
    return _bilinear_combine(v00, v01, v10, v11, wy, wx)


def _sample_npy_file(
    fpath: Path,
    latitude: float,
    longitude: float,
    req_vars: list[str],
) -> dict[str, np.ndarray]:
    """用 pread + posix_fadvise 精确读取目标 4 格点，兼容新版点局部布局与旧版变量优先布局，避免触发 128 KB 顺序预读撑爆页缓存。"""
    if not req_vars:
        return {}
    y0, x0, wy, wx = _grid_bilinear_coords(latitude, longitude)
    sampled: dict[str, np.ndarray] = {}
    with fpath.open("rb") as fp:
        fd = fp.fileno()
        _fadvise_safe(fd, "POSIX_FADV_RANDOM")
        try:
            shape, fortran_order, dtype, data_offset = _read_npy_header(fp)
            itemsize = dtype.itemsize
            n_vars = len(VAR_ORDER)

            if not fortran_order and shape == (N_LAT, N_LON, n_vars, N_MEMBERS):
                # v2 点局部布局：同格点 4 变量 × 51 成员连续存放（408 B），相邻两列仅需 2 次 816 B pread
                point_bytes = n_vars * N_MEMBERS * itemsize
                pair_bytes = 2 * point_bytes
                row_bytes = N_LON * point_bytes
                off0 = data_offset + (y0 * N_LON + x0) * point_bytes
                off1 = off0 + row_bytes
                row0 = np.frombuffer(_pread_exact(fd, fp, off0, pair_bytes), dtype=dtype).reshape(2, n_vars, N_MEMBERS)
                row1 = np.frombuffer(_pread_exact(fd, fp, off1, pair_bytes), dtype=dtype).reshape(2, n_vars, N_MEMBERS)
                for var in req_vars:
                    v_idx = _API_VAR_TO_CUBE_IDX[var]
                    sampled[var] = _bilinear_combine(
                        row0[0, v_idx, :].astype(np.float32),
                        row0[1, v_idx, :].astype(np.float32),
                        row1[0, v_idx, :].astype(np.float32),
                        row1[1, v_idx, :].astype(np.float32),
                        wy,
                        wx,
                    )
                return sampled

            if not fortran_order and shape == (n_vars, N_MEMBERS, N_LAT, N_LON):
                # v1 旧布局兼容：按 (v, m) 单次 pread 跨两行 550 B（禁止 mmap 与 128 KB 顺序预读），读完即释放页缓存
                span_elems = N_LON + 2
                span_bytes = span_elems * itemsize
                var_stride = N_MEMBERS * N_LAT * N_LON
                member_stride = N_LAT * N_LON
                cell_base = y0 * N_LON + x0
                for var in req_vars:
                    v_idx = _API_VAR_TO_CUBE_IDX[var]
                    v_base = v_idx * var_stride + cell_base
                    v00 = np.empty(N_MEMBERS, dtype=np.float32)
                    v01 = np.empty(N_MEMBERS, dtype=np.float32)
                    v10 = np.empty(N_MEMBERS, dtype=np.float32)
                    v11 = np.empty(N_MEMBERS, dtype=np.float32)
                    for m in range(N_MEMBERS):
                        off = data_offset + (v_base + m * member_stride) * itemsize
                        vals = np.frombuffer(_pread_exact(fd, fp, off, span_bytes), dtype=dtype)
                        v00[m] = vals[0]
                        v01[m] = vals[1]
                        v10[m] = vals[N_LON]
                        v11[m] = vals[N_LON + 1]
                    sampled[var] = _bilinear_combine(v00, v01, v10, v11, wy, wx)
                return sampled

            # 兜底：非预期布局或 Fortran 顺序时回退标准 mmap 读取
            cube = np.load(fpath, mmap_mode="r")
            for var in req_vars:
                sampled[var] = _bilinear_sample(cube[_API_VAR_TO_CUBE_IDX[var]], latitude, longitude)
            return sampled
        finally:
            _fadvise_safe(fd, "POSIX_FADV_DONTNEED")


def query_point_ensemble(
    *,
    latitude: float,
    longitude: float,
    variables: list[str] | None = None,
    forecast_days: int = 7,
) -> dict[str, Any]:
    """从本地中国区 ECMWF 51 成员集合缓存毫秒级查询单点集合预报。"""
    if not (LAT_MIN <= latitude <= LAT_MAX and LON_MIN <= longitude <= LON_MAX):
        raise ValueError(f"当前自主商用集合预报覆盖中国及周边区域（纬度 {LAT_MIN}°–{LAT_MAX}°，经度 {LON_MIN}°–{LON_MAX}°）")

    disk = _load_status()
    active_run = disk.get("active_run")
    max_hours = max(1, min(7, forecast_days)) * 24

    # 优先读 active_run；若当前起报因上游 S3 503 缺少所请求的早期时次，自动回退到磁盘上最新的完整起报目录
    candidate_runs: list[str] = []
    if active_run:
        candidate_runs.append(str(active_run))
    root = _root_dir()
    if root.exists():
        for d in sorted([p for p in root.iterdir() if p.is_dir()], key=lambda p: p.name, reverse=True):
            if d.name not in candidate_runs and "_" in d.name:
                candidate_runs.append(d.name)

    run_id = ""
    step_files: dict[int, Path] = {}
    steps: list[int] = []
    for cand in candidate_runs:
        cand_files = _list_step_files(root / cand)
        cand_steps = sorted(s for s in cand_files.keys() if s <= max_hours)
        if cand_steps:
            run_id = cand
            step_files = cand_files
            steps = cand_steps
            break

    if not run_id or not steps:
        st = ensemble_status()
        syncing = st.get("syncing_run")
        ready = st.get("ready_steps", 0)
        raise LookupError(
            f"ECMWF 51 成员集合预报正在后台同步（{syncing or '准备中'}，已就绪 {ready}/{len(STEPS)} 时次），请稍后刷新重试"
        )

    req_vars = [v for v in (variables or list(SUPPORTED_VARIABLES.keys())) if v in SUPPORTED_VARIABLES]
    if not req_vars:
        req_vars = ["temperature_2m", "wind_speed_100m", "shortwave_radiation"]

    run_dt = _parse_run_time(run_id)
    times_iso: list[str] = []

    raw_t2m: list[np.ndarray] = []
    raw_w100: list[np.ndarray] = []
    raw_ssrd: list[np.ndarray] = []
    raw_tp: list[np.ndarray] = []

    for step in steps:
        valid_dt = (run_dt + timedelta(hours=step)).astimezone(SHANGHAI_TZ)
        times_iso.append(valid_dt.strftime("%Y-%m-%dT%H:%M"))
        fpath = step_files[step]
        if fpath.suffix == ".npy":
            sampled = _sample_npy_file(fpath, latitude, longitude, req_vars)
            if "temperature_2m" in sampled:
                raw_t2m.append(sampled["temperature_2m"])
            if "wind_speed_100m" in sampled:
                raw_w100.append(sampled["wind_speed_100m"])
            if "shortwave_radiation" in sampled:
                raw_ssrd.append(sampled["shortwave_radiation"])
            if "precipitation" in sampled:
                raw_tp.append(sampled["precipitation"])
        else:
            with np.load(fpath) as z:
                if "temperature_2m" in req_vars:
                    raw_t2m.append(_bilinear_sample(z["temperature_2m"], latitude, longitude))
                if "wind_speed_100m" in req_vars:
                    raw_w100.append(_bilinear_sample(z["wind_speed_100m"], latitude, longitude))
                if "shortwave_radiation" in req_vars:
                    raw_ssrd.append(_bilinear_sample(z["ssrd_mj"], latitude, longitude))
                if "precipitation" in req_vars:
                    raw_tp.append(_bilinear_sample(z["tp_mm"], latitude, longitude))

    # 构造 (T, 51) 矩阵并完成累计量差分
    matrices: dict[str, np.ndarray] = {}
    if "temperature_2m" in req_vars and raw_t2m:
        matrices["temperature_2m"] = np.stack(raw_t2m, axis=0)
    if "wind_speed_100m" in req_vars and raw_w100:
        matrices["wind_speed_100m"] = np.stack(raw_w100, axis=0)
    if "shortwave_radiation" in req_vars and raw_ssrd:
        cum = np.stack(raw_ssrd, axis=0)  # MJ/m²
        rad = np.zeros_like(cum)
        for i in range(1, len(steps)):
            dt_sec = max(1.0, (steps[i] - steps[i - 1]) * 3600.0)
            rad[i] = np.maximum(0.0, (cum[i] - cum[i - 1]) * 1_000_000.0 / dt_sec)
        matrices["shortwave_radiation"] = rad
    if "precipitation" in req_vars and raw_tp:
        cum_tp = np.stack(raw_tp, axis=0)  # mm
        pr = np.zeros_like(cum_tp)
        for i in range(1, len(steps)):
            pr[i] = np.maximum(0.0, cum_tp[i] - cum_tp[i - 1])
        matrices["precipitation"] = pr

    hourly: dict[str, Any] = {"time": times_iso}
    hourly_units: dict[str, str] = {"time": "iso8601"}
    summary: dict[str, dict[str, list[float | None]]] = {}

    def _clean_list(arr_1d: np.ndarray, decimals: int = 2) -> list[float | None]:
        return [None if (np.isnan(x) or np.isinf(x)) else round(float(x), decimals) for x in arr_1d]

    for var, mat in matrices.items():
        unit = SUPPORTED_VARIABLES[var]["unit"]
        # 51 个成员：member 0 使用 var，member 1..50 使用 {var}_member01..member50
        for m in range(N_MEMBERS):
            key = var if m == 0 else f"{var}_member{m:02d}"
            hourly[key] = _clean_list(mat[:, m], 2)
            hourly_units[key] = unit

        # 预计算分位数统计（前端和 AI 直接消费，无需自己再算 51 路分位）
        with np.errstate(all="ignore"):
            summary[var] = {
                "mean": _clean_list(np.nanmean(mat, axis=1), 2),
                "p10": _clean_list(np.nanpercentile(mat, 10, axis=1), 2),
                "p50": _clean_list(np.nanpercentile(mat, 50, axis=1), 2),
                "p90": _clean_list(np.nanpercentile(mat, 90, axis=1), 2),
                "min": _clean_list(np.nanmin(mat, axis=1), 2),
                "max": _clean_list(np.nanmax(mat, axis=1), 2),
            }

    return {
        "latitude": round(latitude, 4),
        "longitude": round(longitude, 4),
        "timezone": "Asia/Shanghai",
        "model": "ecmwf_ifs025_ensemble",
        "run_time": run_dt.isoformat(),
        "members": N_MEMBERS,
        "ready_steps": len(steps),
        "total_steps": len(STEPS),
        "source": "ECMWF Open Data (IFS 0.25° Ensemble · CC-BY-4.0)",
        "hourly_units": hourly_units,
        "hourly": hourly,
        "summary": summary,
    }
