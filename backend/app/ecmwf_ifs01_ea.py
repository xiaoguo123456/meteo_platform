"""ECMWF IFS 0.1° (~9 km) 东亚高分辨率预报后台同步引擎。

数据源：ECMWF AWS Open Data S3（CC-BY-4.0 允许商业使用，2026-10 起官方免费发布 0.1° 规则网格）。
通过 `-sfc.index` 合并连续 HTTP Byte-Range 仅拉取核心地面要素，使用 eccodes 内存解码并裁剪至东亚区域
（65°E–150°E, 0°N–60°N，601 × 851 格点），统一换算为标准气象物理单位后以紧凑 NPZ（float16 +
气压 int16 0.1 hPa 偏移）落盘，单批次 49 帧总占用仅 ~150 MB。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from .config import get_settings
from .ensemble_china import (
    ECMWF_S3_BASE,
    S3_BATCH_PACE_SECONDS,
    S3_STEP_PACE_SECONDS,
    _merge_byte_ranges,
    _s3_get_with_retry,
)
from .forecast_cache import (
    OLD_RUN_GRACE_SECONDS,
    _parse_iso_utc,
    _read_npz_arrays,
    _write_compact_npz,
    write_json,
)

log = logging.getLogger("app.ecmwf_ifs01_ea")

# 东亚（含中国陆地、南海诸岛、日韩及西太台风源区）0.1° 规则经纬度网格（601 × 851 = 511,451 格点）
# 数组纬度按南向北（0.0°N -> 60.0°N）存储，与 spatial_provider.MODEL_GRIDS 保持统一坐标系。
LAT_MIN, LAT_MAX = 0.0, 60.0
LON_MIN, LON_MAX = 65.0, 150.0
GRID_STEP = 0.1
N_LAT = int(round((LAT_MAX - LAT_MIN) / GRID_STEP)) + 1  # 601
N_LON = int(round((LON_MAX - LON_MIN) / GRID_STEP)) + 1  # 851

GRID_META: dict[str, Any] = {
    "width": N_LON,
    "height": N_LAT,
    "lon0": LON_MIN,
    "lat0": LAT_MIN,
    "dx": GRID_STEP,
    "dy": GRID_STEP,
}

# 00z / 06z / 12z / 18z 四个起报均提供 0–144h 逐 3 小时（49 帧，未来 6 天）
STEPS: list[int] = list(range(0, 147, 3))
TARGET_PARAMS: set[str] = {"10u", "10v", "100u", "100v", "2t", "2d", "msl", "tp", "tcc", "ssrd"}
FIELDS: tuple[str, ...] = (
    "wind",
    "wind_100m",
    "temperature",
    "humidity",
    "pressure",
    "precipitation",
    "cloud",
    "radiation",
)

POLL_SECONDS = max(60, int(os.getenv("IFS01_EA_POLL_SECONDS", "900")))
PROMOTE_MIN_STEPS_FIRST_BOOT = 9   # 首次冷启动完成 0..24h (9 帧) 即可先行对外服务，后台继续补齐至 49 帧
PROMOTE_MIN_STEPS_WITH_EXISTING = 25  # 已有完整旧批次时，新批次至少补齐至 72h (25 帧) 才切换主指针

SYNC_STATE: dict[str, Any] = {
    "active_run": None,
    "ready_steps": 0,
    "total_steps": len(STEPS),
    "syncing_run": None,
    "last_error": None,
    "updated_at": None,
}


def root_dir() -> Path:
    custom = os.getenv("IFS01_EA_DATA_DIR")
    if custom:
        return Path(custom)
    return get_settings().data_dir / "ifs01_ea"


def _status_path() -> Path:
    return root_dir() / "status.json"


def _pending_path() -> Path:
    return root_dir() / "status.pending.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}


def read_status() -> dict[str, Any]:
    disk = _read_json(_status_path())
    if not disk:
        return {
            "model": "ifs01",
            "run_time": None,
            "key": None,
            "times": [],
            "expected_times": [],
            "field_times": {},
            "total": len(STEPS),
            "state": "syncing",
            "error": SYNC_STATE.get("last_error"),
            "grid": dict(GRID_META),
        }
    return disk


def read_run_status(run_key: str | None = None) -> dict[str, Any]:
    """读取当前发布批次或宽限期内保留的上一批次状态。"""
    active = read_status()
    if not run_key or run_key in ("latest", active.get("key"), active.get("run_time")):
        return active
    # 兼容 YYYYMMDDTHHMM 与 ISO 时间格式
    clean = str(run_key).strip()
    if len(clean) == 13 and "T" in clean and clean.replace("T", "").isdigit():
        folder_key = clean
    else:
        dt = _parse_iso_utc(clean)
        if dt is None:
            raise ValueError("起报批次格式无效")
        folder_key = dt.strftime("%Y%m%dT%H%M")
    if folder_key == active.get("key"):
        return active
    retained = _read_json(root_dir() / folder_key / "published.json")
    if retained and retained.get("key") == folder_key:
        return retained
    raise ValueError("起报批次已更新，请刷新时间轴")


def _index_url(day_str: str, hh_str: str, step: int) -> str:
    return f"{ECMWF_S3_BASE}/{day_str}/{hh_str}/ifs/0p1/oper/{day_str}{hh_str[:2]}0000-{step}h-oper-fc-sfc.index"


def _grib_url(day_str: str, hh_str: str, step: int) -> str:
    return f"{ECMWF_S3_BASE}/{day_str}/{hh_str}/ifs/0p1/oper/{day_str}{hh_str[:2]}0000-{step}h-oper-fc-sfc.grib2"


async def discover_latest_run(client: httpx.AsyncClient) -> tuple[str, str] | None:
    """探测 ECMWF AWS S3 上最新可用的 0.1° 确定性起报（00/06/12/18z，优先已出到 24h 步长的批次）。"""
    now_utc = datetime.now(timezone.utc)
    for delta in (0, 1, 2):
        day_str = (now_utc - timedelta(days=delta)).strftime("%Y%m%d")
        for hh_str in ("18z", "12z", "06z", "00z"):
            try:
                resp = await client.head(_index_url(day_str, hh_str, 24), timeout=12.0)
                if resp.status_code == 200:
                    return day_str, hh_str
            except httpx.HTTPError:
                continue
    return None


def _compute_rh_from_t_td(temp_c: np.ndarray, dew_c: np.ndarray) -> np.ndarray:
    """按 Magnus-Tetens 公式由 2m 气温与 2m 露点 (°C) 计算 2m 相对湿度 (%)。"""
    t = np.asarray(temp_c, dtype=np.float32)
    td = np.asarray(dew_c, dtype=np.float32)
    with np.errstate(over="ignore", under="ignore", invalid="ignore", divide="ignore"):
        rh = 100.0 * np.exp((17.625 * td) / (243.04 + td) - (17.625 * t) / (243.04 + t))
    rh = np.clip(rh, 0.0, 100.0).astype(np.float32, copy=False)
    invalid = ~(np.isfinite(t) & np.isfinite(td))
    if invalid.any():
        rh[invalid] = np.nan
    return rh


def decode_and_crop_east_asia(raw_msg: bytes) -> np.ndarray:
    """用 eccodes 从内存 bytes 解码全球 0.1° GRIB2 消息并裁剪为东亚 (601, 851) 数组（纬度南向北 0°N->60°N）。"""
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

    # 先统一为北向南（90 -> -90），裁剪后再翻转为南向北（0 -> 60）以与 MODEL_GRIDS 一致
    if lat_first < 0:
        vals = vals[::-1, :]
        lat_first = -lat_first

    r0 = int(round((lat_first - LAT_MAX) / GRID_STEP))
    r1 = r0 + N_LAT
    c0 = int(round(((LON_MIN - lon_first) % 360.0) / GRID_STEP))
    c1 = c0 + N_LON

    if c1 <= ni:
        cropped_ns = vals[r0:r1, c0:c1]
    else:
        cropped_ns = np.concatenate([vals[r0:r1, c0:ni], vals[r0:r1, 0 : (c1 - ni)]], axis=1)

    if cropped_ns.shape != (N_LAT, N_LON):
        raise ValueError(f"ECMWF 0.1° 裁剪网格形状异常: {cropped_ns.shape} != {(N_LAT, N_LON)}")
    # 翻转为南向北（index 0 = 0.0°N, index 600 = 60.0°N）
    return np.ascontiguousarray(cropped_ns[::-1, :], dtype=np.float32)


def _step_file(run_dir: Path, step: int) -> Path:
    return run_dir / f"step_{step:03d}.npz"


def _cum_file(run_dir: Path, step: int) -> Path:
    """临时保存累计降水 (m) 与累计辐射 (J/m²) 以便重启续传时计算 3h 差分。"""
    return run_dir / f".cum_{step:03d}.npz"


def _list_ready_steps(run_dir: Path) -> list[int]:
    if not run_dir.exists():
        return []
    found: list[int] = []
    for s in STEPS:
        if _step_file(run_dir, s).exists():
            found.append(s)
    return found


def _build_status_payload(
    *,
    run_dt: datetime,
    key: str,
    ready_steps: list[int],
    state: str,
    error: str | None = None,
    published_at: str | None = None,
) -> dict[str, Any]:
    expected_times = [(run_dt + timedelta(hours=s)).strftime("%Y-%m-%dT%H:%MZ") for s in STEPS]
    ready_set = set(ready_steps)
    available_times = [
        (run_dt + timedelta(hours=s)).strftime("%Y-%m-%dT%H:%MZ")
        for s in STEPS
        if s in ready_set
    ]
    nonzero_times = [
        (run_dt + timedelta(hours=s)).strftime("%Y-%m-%dT%H:%MZ")
        for s in STEPS
        if s in ready_set and s > 0
    ]
    field_times: dict[str, list[str]] = {
        "wind": available_times,
        "wind_100m": available_times,
        "temperature": available_times,
        "humidity": available_times,
        "pressure": available_times,
        "cloud": available_times,
        "precipitation": nonzero_times,
        "radiation": nonzero_times,
    }
    payload: dict[str, Any] = {
        "model": "ifs01",
        "source": "ecmwf-opendata-0p1",
        "run_time": run_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "key": key,
        "times": available_times,
        "expected_times": expected_times,
        "ready_steps": ready_steps,
        "field_times": field_times,
        "total": len(STEPS),
        "state": state,
        "error": error,
        "grid": dict(GRID_META),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if published_at:
        payload["published_at"] = published_at
    return payload


def _load_prev_cumulative(run_dir: Path, prev_step: int) -> tuple[np.ndarray | None, np.ndarray | None]:
    p = _cum_file(run_dir, prev_step)
    if not p.exists():
        return None, None
    try:
        with np.load(p, allow_pickle=False) as z:
            tp = np.asarray(z["tp"], dtype=np.float32) if "tp" in z.files else None
            ssrd = np.asarray(z["ssrd"], dtype=np.float32) if "ssrd" in z.files else None
            return tp, ssrd
    except Exception:
        return None, None


def _save_cumulative(run_dir: Path, step: int, tp_m: np.ndarray | None, ssrd_j: np.ndarray | None) -> None:
    payload: dict[str, np.ndarray] = {}
    if tp_m is not None:
        payload["tp"] = np.asarray(tp_m, dtype=np.float32)
    if ssrd_j is not None:
        payload["ssrd"] = np.asarray(ssrd_j, dtype=np.float32)
    if not payload:
        return
    tmp = run_dir / f".cum_{step:03d}.tmp.npz"
    np.savez(tmp, **payload)
    tmp.replace(_cum_file(run_dir, step))


async def _sync_one_step(
    client: httpx.AsyncClient,
    day_str: str,
    hh_str: str,
    step: int,
    run_dir: Path,
    prev_cum: dict[str, np.ndarray | None],
) -> bool:
    """拉取单个预报步长的东亚 0.1° 核心地面要素并落盘为紧凑 NPZ。"""
    out_file = _step_file(run_dir, step)
    if out_file.exists():
        if step in STEPS and (prev_cum.get("tp") is None or prev_cum.get("ssrd") is None):
            tp_loaded, ssrd_loaded = await asyncio.to_thread(_load_prev_cumulative, run_dir, step)
            if tp_loaded is not None:
                prev_cum["tp"] = tp_loaded
            if ssrd_loaded is not None:
                prev_cum["ssrd"] = ssrd_loaded
            prev_cum["step"] = step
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
        want.append(rec)

    if not want:
        return False

    grib_url = _grib_url(day_str, hh_str, step)
    batches = _merge_byte_ranges(want, max_gap=524_288, max_chunk=12 * 1024 * 1024)
    decoded: dict[str, np.ndarray] = {}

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

            def _decode_batch(
                raw_buf: bytes = buf,
                start_off: int = b_start,
                items_slice: list[dict[str, Any]] = b_items,
            ) -> None:
                for item in items_slice:
                    rel_off = int(item["_offset"]) - start_off
                    length = int(item["_length"])
                    raw_msg = raw_buf[rel_off : rel_off + length]
                    decoded[str(item["param"])] = decode_and_crop_east_asia(raw_msg)

            await asyncio.to_thread(_decode_batch)

        if "10u" not in decoded or "10v" not in decoded or "2t" not in decoded:
            return False

        arrays: dict[str, np.ndarray] = {
            "u": decoded["10u"],
            "v": decoded["10v"],
            "temperature": (decoded["2t"] - 273.15).astype(np.float32, copy=False),
        }
        if "100u" in decoded and "100v" in decoded:
            arrays["u100"] = decoded["100u"]
            arrays["v100"] = decoded["100v"]
        if "2d" in decoded:
            dew_c = (decoded["2d"] - 273.15).astype(np.float32, copy=False)
            arrays["humidity"] = _compute_rh_from_t_td(arrays["temperature"], dew_c)
        if "msl" in decoded:
            arrays["pressure"] = (decoded["msl"] / 100.0).astype(np.float32, copy=False)
        if "tcc" in decoded:
            arrays["cloud"] = np.clip(decoded["tcc"] * 100.0, 0.0, 100.0).astype(np.float32, copy=False)

        # 累计量差分：tp (m -> 3h mm)，ssrd (J/m² -> 3h 平均 W/m²)
        tp_now = decoded.get("tp")
        ssrd_now = decoded.get("ssrd")
        prev_step = prev_cum.get("step")
        dt_hours = (step - int(prev_step)) if isinstance(prev_step, int) and step > int(prev_step) else 3
        if step > 0 and tp_now is not None:
            tp_prev = prev_cum.get("tp")
            if tp_prev is None and step == 3:
                tp_prev = np.zeros_like(tp_now)
            if tp_prev is not None:
                arrays["precipitation"] = np.maximum(0.0, (tp_now - tp_prev) * 1000.0).astype(np.float32, copy=False)
        if step > 0 and ssrd_now is not None:
            ssrd_prev = prev_cum.get("ssrd")
            if ssrd_prev is None and step == 3:
                ssrd_prev = np.zeros_like(ssrd_now)
            if ssrd_prev is not None and dt_hours > 0:
                arrays["radiation"] = np.maximum(0.0, (ssrd_now - ssrd_prev) / (dt_hours * 3600.0)).astype(
                    np.float32, copy=False
                )

        def _persist() -> None:
            tmp = out_file.with_suffix(".tmp.npz")
            _write_compact_npz(tmp, arrays)
            tmp.replace(out_file)
            # 仅保留最近 1 步的累计辅助文件，避免占盘
            _save_cumulative(run_dir, step, tp_now, ssrd_now)
            if isinstance(prev_step, int) and prev_step < step:
                _cum_file(run_dir, prev_step).unlink(missing_ok=True)

        await asyncio.to_thread(_persist)
        if tp_now is not None:
            prev_cum["tp"] = tp_now
        if ssrd_now is not None:
            prev_cum["ssrd"] = ssrd_now
        prev_cum["step"] = step
        return True
    finally:
        decoded.clear()
        from .runtime import trim_process_memory

        trim_process_memory()


def _cleanup_old_runs(current_folder: Path, current_status: dict[str, Any]) -> None:
    """按 30 分钟宽限期回收旧起报目录，稳态仅留 1 批（~150 MB）。"""
    root = root_dir()
    if not root.exists():
        return
    folders = sorted(
        p for p in root.iterdir()
        if p.is_dir() and len(p.name) == 13 and "T" in p.name
    )
    published = [p for p in folders if (p / "published.json").exists()]
    pub_dt = _parse_iso_utc(current_status.get("published_at"))
    grace_expired = False
    if pub_dt is not None:
        grace_expired = (datetime.now(timezone.utc) - pub_dt).total_seconds() >= OLD_RUN_GRACE_SECONDS
    if grace_expired:
        keep = {current_folder}
    else:
        keep = set(published[-2:]) | {current_folder}
    for old in (p for p in folders if p not in keep):
        shutil.rmtree(old, ignore_errors=True)
    # 批次完整后清理临时累计辅助文件
    if current_status.get("state") == "ready":
        for cum in current_folder.glob(".cum_*.npz"):
            cum.unlink(missing_ok=True)


def _existing_published_at(active: dict[str, Any], run_dir: Path, key: str) -> str | None:
    if active.get("key") == key and active.get("published_at"):
        return str(active["published_at"])
    saved = _read_json(run_dir / "published.json")
    if saved.get("published_at"):
        return str(saved["published_at"])
    return None


async def sync_latest_ifs01_once() -> bool:
    """增量同步最新一次 ECMWF 0.1° 东亚确定性预报，返回本轮是否全部 49 帧就绪。"""
    try:
        import eccodes  # noqa: F401
    except ImportError:
        SYNC_STATE["last_error"] = "未安装 eccodes 库，ECMWF 0.1° 东亚同步暂停"
        return True

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=4, max_keepalive_connections=2)) as client:
        found = await discover_latest_run(client)
        if not found:
            SYNC_STATE["last_error"] = "暂未探测到 ECMWF 0.1° 实时起报"
            return False
        day_str, hh_str = found
        run_dt = datetime.strptime(f"{day_str}{hh_str[:2]}", "%Y%m%d%H").replace(tzinfo=timezone.utc)
        key = run_dt.strftime("%Y%m%dT%H%M")
        run_dir = root_dir() / key
        run_dir.mkdir(parents=True, exist_ok=True)

        active = read_status()
        has_existing_other = bool(
            active.get("key")
            and active.get("key") != key
            and active.get("times")
            and (root_dir() / str(active["key"])).exists()
        )
        SYNC_STATE["syncing_run"] = key
        SYNC_STATE["last_error"] = None

        ready_steps = _list_ready_steps(run_dir)
        prev_cum: dict[str, Any] = {"tp": None, "ssrd": None, "step": None}
        fetched_any = False

        for step in STEPS:
            if _step_file(run_dir, step).exists():
                tp_l, ssrd_l = await asyncio.to_thread(_load_prev_cumulative, run_dir, step)
                if tp_l is not None:
                    prev_cum["tp"] = tp_l
                if ssrd_l is not None:
                    prev_cum["ssrd"] = ssrd_l
                prev_cum["step"] = step
                continue
            if fetched_any and S3_STEP_PACE_SECONDS > 0:
                await asyncio.sleep(S3_STEP_PACE_SECONDS)
            fetched_any = True
            try:
                ok = await _sync_one_step(client, day_str, hh_str, step, run_dir, prev_cum)
                if ok:
                    ready_steps = _list_ready_steps(run_dir)
                    min_promote = PROMOTE_MIN_STEPS_WITH_EXISTING if has_existing_other else PROMOTE_MIN_STEPS_FIRST_BOOT
                    if len(ready_steps) >= min_promote:
                        is_complete = len(ready_steps) >= len(STEPS)
                        pub_at = _existing_published_at(active, run_dir, key) or datetime.now(timezone.utc).isoformat()
                        payload = _build_status_payload(
                            run_dt=run_dt,
                            key=key,
                            ready_steps=ready_steps,
                            state="ready" if is_complete else "partial",
                            error=SYNC_STATE.get("last_error"),
                            published_at=pub_at,
                        )
                        if has_existing_other and active.get("key"):
                            write_json(root_dir() / str(active["key"]) / "published.json", active)
                        write_json(run_dir / "published.json", payload)
                        write_json(_status_path(), payload)
                        SYNC_STATE["active_run"] = key
                        SYNC_STATE["ready_steps"] = len(ready_steps)
                        SYNC_STATE["updated_at"] = payload["checked_at"]
            except Exception as exc:
                log.warning("ECMWF 0.1° 东亚 %s step=%sh 同步失败: %s", key, step, exc)
                SYNC_STATE["last_error"] = f"step {step}h: {exc}"
                continue

        SYNC_STATE["syncing_run"] = None
        ready_steps = _list_ready_steps(run_dir)
        complete = len(ready_steps) >= len(STEPS)
        min_promote = PROMOTE_MIN_STEPS_WITH_EXISTING if has_existing_other else PROMOTE_MIN_STEPS_FIRST_BOOT
        if len(ready_steps) >= min_promote:
            pub_at = _existing_published_at(active, run_dir, key) or datetime.now(timezone.utc).isoformat()
            payload = _build_status_payload(
                run_dt=run_dt,
                key=key,
                ready_steps=ready_steps,
                state="ready" if complete else "partial",
                error=SYNC_STATE.get("last_error"),
                published_at=pub_at,
            )
            if has_existing_other and active.get("key"):
                write_json(root_dir() / str(active["key"]) / "published.json", active)
            write_json(run_dir / "published.json", payload)
            write_json(_status_path(), payload)
            _pending_path().unlink(missing_ok=True)
            SYNC_STATE["active_run"] = key
            SYNC_STATE["ready_steps"] = len(ready_steps)
            SYNC_STATE["updated_at"] = payload["checked_at"]
            if complete:
                _cleanup_old_runs(run_dir, payload)
        else:
            pending_payload = _build_status_payload(
                run_dt=run_dt,
                key=key,
                ready_steps=ready_steps,
                state="syncing",
                error=SYNC_STATE.get("last_error"),
            )
            write_json(_pending_path(), pending_payload)
        return complete


async def ifs01_ea_sync_loop() -> None:
    """后台守护协程：持续从 ECMWF AWS S3 同步东亚 0.1° 高分辨率气象场。"""
    await asyncio.sleep(5)
    while True:
        complete = True
        try:
            complete = await sync_latest_ifs01_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("ECMWF 0.1° 东亚后台同步异常: %s", exc)
            SYNC_STATE["last_error"] = str(exc)
            SYNC_STATE["syncing_run"] = None
            complete = False
        sleep_s = POLL_SECONDS if complete else min(300, POLL_SECONDS)
        await asyncio.sleep(sleep_s)


def load_field_arrays(run_key: str, valid_time: str, field: str) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """按需从东亚 0.1° NPZ 仅读取目标要素数组（返回 float32），供瓦片切图引擎使用。"""
    status = read_run_status(run_key)
    expected = status.get("expected_times") or []
    ready = set(status.get("ready_steps") or [])
    if valid_time not in expected:
        raise ValueError("该预报时刻不属于当前起报批次")
    idx = expected.index(valid_time)
    step = STEPS[idx]
    if ready and step not in ready:
        raise ValueError("该预报时刻尚未缓存完成")
    path = _step_file(root_dir() / str(status["key"]), step)
    if not path.exists():
        raise FileNotFoundError(f"ECMWF 0.1° 东亚帧不存在: {path.name}")

    if field == "wind":
        names = ("u", "v")
    elif field == "wind_100m":
        names = ("u100", "v100")
    else:
        names = (field,)
    arrays = _read_npz_arrays(path, names)
    if not all(n in arrays for n in names):
        raise ValueError(f"该预报时刻缺少要素 {field}")
    return arrays, status
