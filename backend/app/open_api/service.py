"""Open-Meteo 安全代理、参数白名单归一化、内存 TTL 缓存与多模型对比服务。"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
import gzip
import hashlib
import json
import logging
import math
from pathlib import Path
import time
from typing import Any
from weakref import WeakKeyDictionary
import zlib

import httpx

from ..config import get_settings
from .catalog import ALLOWED_DAILY, ALLOWED_HOURLY, MODEL_ALIAS_MAP, MODELS, PRESETS, QUICK_LOCATIONS, VARIABLE_META, normalize_models

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 1800.0
MAX_CACHE_ENTRIES = 512
MAX_CACHE_BYTES = 24 * 1024 * 1024
MAX_RAM_CACHE_CELLS = 40_000
MAX_POINTS_PER_REQUEST = 10
MAX_ELEVATION_POINTS = 100
MAX_FORECAST_DAYS = 16
MAX_PAST_DAYS = 92
MAX_ARCHIVE_DAYS = 366
ARCHIVE_CHUNK_THRESHOLD_DAYS = 120
ARCHIVE_CHUNK_DAYS = 92
ARCHIVE_DISK_CACHE_TTL_SECONDS = 86400.0 * 7
ARCHIVE_RECENT_DISK_CACHE_TTL_SECONDS = 3600.0
ARCHIVE_DISK_CACHE_MAX_FILES = 2000
ARCHIVE_MAX_CONCURRENT_UPSTREAM = 6

UPSTREAM_CONNECT_TIMEOUT = 8.0
UPSTREAM_DEFAULT_TIMEOUT = 25.0
UPSTREAM_ARCHIVE_TIMEOUT = 60.0
UPSTREAM_TIMEOUTS: dict[str, float] = {
    "forecast": UPSTREAM_DEFAULT_TIMEOUT,
    "archive": UPSTREAM_ARCHIVE_TIMEOUT,
    "elevation": 15.0,
}

# 按数据特性分级 TTL：(soft_ttl_s, hard_ttl_s)
# 超过 soft_ttl 且未超 hard_ttl 时：瞬间返回旧缓存 + 后台无感刷新（Stale-While-Revalidate）
CACHE_POLICY: dict[str, tuple[float, float]] = {
    "forecast": (1800.0, 7200.0),      # 数值预报：30 分钟软过期，2 小时硬过期
    "archive": (86400.0, 86400.0 * 7), # ERA5 历史定稿数据：24 小时软过期，7 天硬过期
    "elevation": (86400.0 * 30, 86400.0 * 30),
    "ensemble": (1800.0, 3600.0),
}

ENSEMBLE_MODELS: set[str] = {
    "ecmwf_ifs025",
    "ecmwf_aifs025",
    "gfs_seamless",
    "gfs025",
    "gfs05",
    "icon_seamless",
    "icon_global",
    "gem_global",
}

ARCHIVE_MODELS: set[str] = {
    "best_match",
    "era5",
    "era5_seamless",
    "era5_land",
    "ecmwf_ifs",
    "cerra",
    "jma_jaxa_himawari",
}

# _CACHE[key] = (written_ts, soft_ttl, hard_ttl, data)
_CACHE: dict[str, tuple[float, float, float, Any]] = {}
_INFLIGHT: dict[str, asyncio.Task[Any]] = {}
_HTTP_CLIENT: httpx.AsyncClient | None = None
_ARCHIVE_SEMS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _archive_upstream_sem() -> asyncio.Semaphore:
    """按当前事件循环懒初始化全局 ERA5 上游并发信号量，避免多路 ETL 占满 2 核容器。"""
    loop = asyncio.get_running_loop()
    sem = _ARCHIVE_SEMS.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(ARCHIVE_MAX_CONCURRENT_UPSTREAM)
        _ARCHIVE_SEMS[loop] = sem
    return sem


def _http_client() -> httpx.AsyncClient:
    """全局共享 HTTP Keep-Alive 长连接池，省去跨机重复 TCP 握手。"""
    global _HTTP_CLIENT
    if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
        _HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(UPSTREAM_DEFAULT_TIMEOUT, connect=UPSTREAM_CONNECT_TIMEOUT),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=60.0),
        )
    return _HTTP_CLIENT


async def close_http_client() -> None:
    global _HTTP_CLIENT
    if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
        await _HTTP_CLIENT.aclose()
    _HTTP_CLIENT = None


class OpenApiError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _parse_float_list(
    raw: str | float | int,
    name: str,
    lo: float,
    hi: float,
    *,
    max_points: int = MAX_POINTS_PER_REQUEST,
) -> list[float]:
    if isinstance(raw, (int, float)):
        vals = [float(raw)]
    else:
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
        if not parts:
            raise OpenApiError(400, f"参数 {name} 不能为空")
        if len(parts) > max_points:
            raise OpenApiError(400, f"单次请求最多支持 {max_points} 个坐标点")
        vals = []
        for p in parts:
            try:
                v = float(p)
            except ValueError as err:
                raise OpenApiError(400, f"参数 {name} 包含非法数值：{p}") from err
            vals.append(v)
    for v in vals:
        if math.isnan(v) or math.isinf(v) or v < lo or v > hi:
            raise OpenApiError(400, f"参数 {name} 超出范围 [{lo}, {hi}]：{v}")
    return vals


def _parse_var_list(raw: str | list[str] | None, allowed: set[str], field_name: str) -> list[str]:
    if not raw:
        return []
    parts = raw.split(",") if isinstance(raw, str) else list(raw)
    cleaned: list[str] = []
    invalid: list[str] = []
    for p in parts:
        k = p.strip()
        if not k:
            continue
        if k not in allowed:
            invalid.append(k)
        elif k not in cleaned:
            cleaned.append(k)
    if invalid:
        raise OpenApiError(400, f"参数 {field_name} 包含不支持的要素：{', '.join(invalid[:6])}")
    return cleaned


def _cache_encode(data: Any) -> Any:
    try:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return zlib.compress(raw, level=1)
    except (TypeError, ValueError):
        return data


def _cache_decode(stored: Any) -> Any:
    if isinstance(stored, (bytes, bytearray)):
        return json.loads(zlib.decompress(stored).decode("utf-8"))
    return stored


def _cache_entry_bytes(stored: Any) -> int:
    return len(stored) if isinstance(stored, (bytes, bytearray)) else 4096


def _cache_get(key: str) -> Any | None:
    item = _CACHE.get(key)
    if not item:
        return None
    ts, _soft, hard, stored = item
    if time.monotonic() - ts > hard:
        _CACHE.pop(key, None)
        return None
    return _cache_decode(stored)


def _cache_get_swr(key: str) -> tuple[Any | None, bool]:
    """返回 (data, is_stale)。未命中或超硬过期返回 (None, False)。"""
    item = _CACHE.get(key)
    if not item:
        return None, False
    ts, soft, hard, stored = item
    age = time.monotonic() - ts
    if age > hard:
        _CACHE.pop(key, None)
        return None, False
    return _cache_decode(stored), age > soft


def _estimate_payload_cells(data: Any) -> int:
    """O(字段数) 估算响应数组体量，防止超大响应滞留进程内存触发 OOM。"""
    if isinstance(data, list):
        return sum(_estimate_payload_cells(item) for item in data[:16])
    if not isinstance(data, dict):
        return 1
    total = 0
    for sec_name in ("hourly", "daily"):
        sec = data.get(sec_name)
        if isinstance(sec, dict):
            for vals in sec.values():
                if isinstance(vals, list):
                    total += len(vals)
    return total


def _is_ram_cacheable(policy_name: str, data: Any) -> bool:
    # ERA5 历史再分析单次响应可达数百 KB JSON（Python 对象数 MB），统一只走磁盘 gzip 缓存，严禁驻留内存
    if policy_name == "archive":
        return False
    return _estimate_payload_cells(data) <= MAX_RAM_CACHE_CELLS


def _cache_set(key: str, data: Any, policy_name: str = "forecast") -> None:
    if not _is_ram_cacheable(policy_name, data):
        return
    stored = _cache_encode(data)
    entry_bytes = _cache_entry_bytes(stored)
    if entry_bytes > MAX_CACHE_BYTES:
        return
    now = time.monotonic()
    soft, hard = CACHE_POLICY.get(policy_name, (CACHE_TTL_SECONDS, CACHE_TTL_SECONDS * 2))
    total_bytes = sum(_cache_entry_bytes(v[3]) for v in _CACHE.values())
    if len(_CACHE) >= MAX_CACHE_ENTRIES or total_bytes + entry_bytes > MAX_CACHE_BYTES:
        expired = [k for k, (ts, _, h, _) in _CACHE.items() if now - ts > h]
        for k in expired:
            removed = _CACHE.pop(k, None)
            if removed is not None:
                total_bytes = max(0, total_bytes - _cache_entry_bytes(removed[3]))
        if len(_CACHE) >= MAX_CACHE_ENTRIES or total_bytes + entry_bytes > MAX_CACHE_BYTES:
            oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][0])
            target_entries = max(1, MAX_CACHE_ENTRIES - max(1, MAX_CACHE_ENTRIES // 4))
            for k, val in oldest:
                if len(_CACHE) < target_entries and total_bytes + entry_bytes <= MAX_CACHE_BYTES:
                    break
                _CACHE.pop(k, None)
                total_bytes = max(0, total_bytes - _cache_entry_bytes(val[3]))
    _CACHE[key] = (now, soft, hard, stored)


def _archive_disk_cache_dir() -> Path:
    return get_settings().data_dir / "cache" / "open_api_archive"


def _archive_disk_path(cache_key: str) -> Path:
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:32]
    return _archive_disk_cache_dir() / f"{digest}.json.gz"


def _disk_cache_get(cache_key: str, max_age_s: float = ARCHIVE_DISK_CACHE_TTL_SECONDS) -> Any | None:
    try:
        path = _archive_disk_path(cache_key)
        if not path.exists():
            return None
        age = time.time() - path.stat().st_mtime
        if age > max_age_s:
            path.unlink(missing_ok=True)
            return None
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, EOFError):
        return None


def _is_persistable_archive(data: Any, *, allow_short: bool = False) -> bool:
    if not isinstance(data, dict):
        return False
    hourly_times = (data.get("hourly") or {}).get("time") or []
    daily_times = (data.get("daily") or {}).get("time") or []
    if allow_short:
        return len(hourly_times) >= 1 or len(daily_times) >= 1
    return len(hourly_times) >= 24 or len(daily_times) >= 2


def _disk_cache_set(cache_key: str, data: Any, *, allow_short: bool = False) -> None:
    if not _is_persistable_archive(data, allow_short=allow_short):
        return
    try:
        root = _archive_disk_cache_dir()
        root.mkdir(parents=True, exist_ok=True)
        target = _archive_disk_path(cache_key)
        tmp = target.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=4) as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(target)
        # 轻量清理：超出文件上限时删掉最老的 10%
        files = list(root.glob("*.json.gz"))
        if len(files) > ARCHIVE_DISK_CACHE_MAX_FILES:
            files.sort(key=lambda p: p.stat().st_mtime)
            for old in files[: max(1, ARCHIVE_DISK_CACHE_MAX_FILES // 10)]:
                old.unlink(missing_ok=True)
    except OSError:
        pass


def _split_date_chunks(start_d: date, end_d: date, chunk_days: int = ARCHIVE_CHUNK_DAYS) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    cur = start_d
    while cur <= end_d:
        nxt = min(end_d, cur + timedelta(days=chunk_days - 1))
        chunks.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return chunks


def _merge_archive_payloads(parts: list[dict[str, Any]]) -> dict[str, Any]:
    if len(parts) == 1:
        return parts[0]
    merged: dict[str, Any] = {k: v for k, v in parts[0].items() if k not in ("hourly", "daily")}
    for section in ("hourly", "daily"):
        if not any(isinstance(p.get(section), dict) for p in parts):
            continue
        sec_out: dict[str, list[Any]] = {}
        keys: list[str] = []
        for p in parts:
            sec = p.get(section)
            if isinstance(sec, dict):
                for k in sec.keys():
                    if k not in keys:
                        keys.append(k)
        for k in keys:
            arr: list[Any] = []
            for p in parts:
                sec = p.get(section) or {}
                vals = sec.get(k)
                if isinstance(vals, list):
                    arr.extend(vals)
            sec_out[k] = arr
        merged[section] = sec_out
    return merged


def _upstream_origin() -> str:
    base = get_settings().open_meteo_base_url.rstrip("/")
    for suffix in ("/v1/forecast", "/v1/archive", "/v1/ensemble", "/v1/elevation"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def _parse_date_range(start_date: str, end_date: str, *, max_days: int | None = None) -> tuple[date, date, int]:
    try:
        start_d = date.fromisoformat(start_date)
    except ValueError as err:
        raise OpenApiError(400, f"start_date 非法日期：{start_date}") from err
    try:
        end_d = date.fromisoformat(end_date)
    except ValueError as err:
        raise OpenApiError(400, f"end_date 非法日期：{end_date}") from err
    if end_d < start_d:
        raise OpenApiError(400, f"end_date ({end_date}) 不能早于 start_date ({start_date})")
    span_days = (end_d - start_d).days + 1
    if max_days is not None and span_days > max_days:
        raise OpenApiError(400, f"单次历史数据查询跨度不能超过 {max_days} 天（当前 {span_days} 天），请按年份分段请求")
    return start_d, end_d, span_days


async def _fetch_upstream_and_store(url: str, params: dict[str, Any], cache_key: str, cache_prefix: str) -> Any:
    read_timeout = UPSTREAM_TIMEOUTS.get(cache_prefix, UPSTREAM_DEFAULT_TIMEOUT)
    req_timeout = httpx.Timeout(read_timeout, connect=UPSTREAM_CONNECT_TIMEOUT)
    t0 = time.monotonic()
    resp: httpx.Response | None = None
    for attempt in range(2):
        try:
            resp = await _http_client().get(url, params=params, timeout=req_timeout)
            break
        except httpx.RemoteProtocolError as err:
            if attempt == 0:
                logger.info(
                    "open_api upstream keep-alive reset, retrying once prefix=%s url=%s err=%s",
                    cache_prefix,
                    url,
                    err,
                )
                continue
            logger.warning("open_api upstream protocol error prefix=%s url=%s err=%s", cache_prefix, url, err)
            raise OpenApiError(502, f"无法连接气象数据引擎：{err}") from err
        except httpx.TimeoutException as err:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            logger.warning(
                "open_api upstream timeout prefix=%s url=%s timeout=%.1fs elapsed_ms=%d lat=%s lon=%s start=%s end=%s models=%s",
                cache_prefix,
                url,
                read_timeout,
                elapsed_ms,
                params.get("latitude"),
                params.get("longitude"),
                params.get("start_date"),
                params.get("end_date"),
                params.get("models"),
            )
            msg = (
                "气象数据引擎响应超时，请稍后重试（历史数据建议缩小日期跨度）"
                if cache_prefix == "archive"
                else "气象数据引擎响应超时，请稍后重试"
            )
            raise OpenApiError(504, msg) from err
        except httpx.HTTPError as err:
            logger.warning("open_api upstream http error prefix=%s url=%s err=%s", cache_prefix, url, err)
            raise OpenApiError(502, f"无法连接气象数据引擎：{err}") from err

    assert resp is not None
    if resp.status_code >= 400:
        detail = ""
        try:
            err_body = resp.json()
            detail = err_body.get("reason") or err_body.get("detail") or str(err_body)
        except ValueError:
            detail = resp.text[:200]
        if resp.status_code >= 500:
            logger.warning("open_api upstream status=%d prefix=%s url=%s detail=%s", resp.status_code, cache_prefix, url, detail)
        raise OpenApiError(400 if resp.status_code == 400 else 502, f"数据引擎返回错误：{detail or resp.status_code}")

    data = resp.json()
    _cache_set(cache_key, data, cache_prefix)
    return data


def _singleflight_task(cache_key: str, url: str, params: dict[str, Any], cache_prefix: str) -> asyncio.Task[Any]:
    task = _INFLIGHT.get(cache_key)
    if task is not None and not task.done():
        return task
    task = asyncio.create_task(_fetch_upstream_and_store(url, params, cache_key, cache_prefix))
    _INFLIGHT[cache_key] = task

    def _cleanup(_t: asyncio.Task[Any]) -> None:
        if _INFLIGHT.get(cache_key) is _t:
            _INFLIGHT.pop(cache_key, None)

    task.add_done_callback(_cleanup)
    return task


async def _proxy_get(url: str, params: dict[str, Any], cache_prefix: str, summary: str) -> tuple[Any, bool, str]:
    cache_key = cache_prefix + "|" + "|".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    cached, is_stale = _cache_get_swr(cache_key)
    if cached is not None:
        if is_stale:
            # 软过期：先瞬间返回旧数据，同时后台静默刷新，用户零感知
            bg = _singleflight_task(cache_key, url, params, cache_prefix)
            bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return cached, True, summary

    # Singleflight：并发冷请求共享同一上游查询，防止缓存击穿
    task = _singleflight_task(cache_key, url, params, cache_prefix)
    data = await asyncio.shield(task)
    return data, False, summary


async def open_api_warmup_loop() -> None:
    """后台定时预热在线调试页的 8 个热门快捷城市/示范站，保证访客打开即命中热缓存。"""
    default_models = [m["id"] for m in MODELS]
    default_hourly = ["temperature_2m", "wind_speed_100m", "shortwave_radiation", "precipitation"]
    await asyncio.sleep(20)
    while True:
        for loc in QUICK_LOCATIONS:
            try:
                await fetch_open_meteo_forecast(
                    latitude=loc["latitude"],
                    longitude=loc["longitude"],
                    models=default_models,
                    hourly=default_hourly,
                    forecast_days=14,
                    timezone_name="Asia/Shanghai",
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(1.5)
        try:
            from ..site_forecast import power_outlook

            await power_outlook(hours=24)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(1500)


async def fetch_open_meteo_forecast(
    *,
    latitude: str | float,
    longitude: str | float,
    hourly: str | list[str] | None = None,
    daily: str | list[str] | None = None,
    current: str | list[str] | None = None,
    models: str | list[str] | None = None,
    preset: str | None = None,
    forecast_days: int = 3,
    past_days: int = 0,
    start_date: str | None = None,
    end_date: str | None = None,
    timezone_name: str = "Asia/Shanghai",
    wind_speed_unit: str = "ms",
    temperature_unit: str = "celsius",
    precipitation_unit: str = "mm",
) -> tuple[Any, bool, str]:
    """代理请求气象预报数据（支持未来最长 16 天 + past_days 历史回溯或 start_date/end_date）。"""
    lats = _parse_float_list(latitude, "latitude", -90.0, 90.0)
    lons = _parse_float_list(longitude, "longitude", -180.0, 180.0)
    if len(lats) != len(lons):
        raise OpenApiError(400, "latitude 与 longitude 坐标数量必须一致")

    if forecast_days < 1 or forecast_days > MAX_FORECAST_DAYS:
        raise OpenApiError(400, f"forecast_days 须在 1 到 {MAX_FORECAST_DAYS} 之间")
    if past_days < 0 or past_days > MAX_PAST_DAYS:
        raise OpenApiError(400, f"past_days 须在 0 到 {MAX_PAST_DAYS} 之间")
    if wind_speed_unit not in ("ms", "kmh", "mph", "kn"):
        raise OpenApiError(400, "wind_speed_unit 仅支持 ms / kmh / mph / kn")
    if temperature_unit not in ("celsius", "fahrenheit"):
        raise OpenApiError(400, "temperature_unit 仅支持 celsius / fahrenheit")
    if precipitation_unit not in ("mm", "inch"):
        raise OpenApiError(400, "precipitation_unit 仅支持 mm / inch")

    preset_key = preset.strip().lower() if preset else ""
    if preset_key == "default":
        preset_key = "basic"
    preset_cfg = PRESETS.get(preset_key) if preset_key else None
    if preset_key and not preset_cfg:
        raise OpenApiError(400, f"不支持的 preset：{preset}，可选 {', '.join(PRESETS.keys())}")

    hourly_list = _parse_var_list(hourly, ALLOWED_HOURLY, "hourly")
    daily_list = _parse_var_list(daily, ALLOWED_DAILY, "daily")
    current_list = _parse_var_list(current, ALLOWED_HOURLY, "current")

    if preset_cfg and not hourly_list and not daily_list and not current_list:
        hourly_list = list(preset_cfg["hourly"])
    if not hourly_list and not daily_list and not current_list:
        hourly_list = list(PRESETS["basic"]["hourly"])

    model_list = normalize_models(models or (preset_cfg["default_models"] if preset_cfg else None))
    norm_lats = [round(v, 3) for v in lats]
    norm_lons = [round(v, 3) for v in lons]

    upstream_params: dict[str, Any] = {
        "latitude": ",".join(f"{v:.3f}" for v in norm_lats),
        "longitude": ",".join(f"{v:.3f}" for v in norm_lons),
        "models": ",".join(model_list),
        "timezone": timezone_name or "Asia/Shanghai",
        "wind_speed_unit": wind_speed_unit,
        "temperature_unit": temperature_unit,
        "precipitation_unit": precipitation_unit,
    }
    if start_date and end_date:
        _parse_date_range(start_date, end_date)
        upstream_params["start_date"] = start_date
        upstream_params["end_date"] = end_date
    else:
        upstream_params["forecast_days"] = forecast_days
        if past_days > 0:
            upstream_params["past_days"] = past_days
    if hourly_list:
        upstream_params["hourly"] = ",".join(hourly_list)
    if daily_list:
        upstream_params["daily"] = ",".join(daily_list)
    if current_list:
        upstream_params["current"] = ",".join(current_list)

    summary = f"({norm_lats[0]},{norm_lons[0]}){f' +{len(norm_lats)-1}' if len(norm_lats)>1 else ''} · {','.join(model_list)}"
    return await _proxy_get(get_settings().open_meteo_base_url, upstream_params, "forecast", summary)


async def fetch_archive(
    *,
    latitude: str | float,
    longitude: str | float,
    start_date: str,
    end_date: str,
    hourly: str | list[str] | None = None,
    daily: str | list[str] | None = None,
    models: str | None = None,
    temporal_resolution: str | None = None,
    timezone_name: str = "Asia/Shanghai",
    wind_speed_unit: str = "ms",
) -> tuple[Any, bool, str]:
    """查询历史再分析气象数据或葵花卫星辐射实况（/v1/archive，支持跨季度并行分片 + 磁盘缓存）。"""
    lats = _parse_float_list(latitude, "latitude", -90.0, 90.0)
    lons = _parse_float_list(longitude, "longitude", -180.0, 180.0)
    if len(lats) != len(lons):
        raise OpenApiError(400, "latitude 与 longitude 坐标数量必须一致")
    start_d, end_d, span_days = _parse_date_range(start_date, end_date, max_days=MAX_ARCHIVE_DAYS)
    hourly_list = _parse_var_list(hourly, ALLOWED_HOURLY, "hourly")
    daily_list = _parse_var_list(daily, ALLOWED_DAILY, "daily")
    if not hourly_list and not daily_list:
        hourly_list = ["temperature_2m", "wind_speed_100m", "shortwave_radiation", "precipitation"]

    norm_lats = [round(v, 3) for v in lats]
    norm_lons = [round(v, 3) for v in lons]
    params: dict[str, Any] = {
        "latitude": ",".join(f"{v:.3f}" for v in norm_lats),
        "longitude": ",".join(f"{v:.3f}" for v in norm_lons),
        "start_date": start_date,
        "end_date": end_date,
        "timezone": timezone_name or "Asia/Shanghai",
        "wind_speed_unit": wind_speed_unit,
    }
    if hourly_list:
        params["hourly"] = ",".join(hourly_list)
    if daily_list:
        params["daily"] = ",".join(daily_list)
    clean_models: list[str] = []
    if models:
        clean_models = [m.strip() for m in models.split(",") if m.strip()]
        invalid = [m for m in clean_models if m not in ARCHIVE_MODELS]
        if invalid:
            raise OpenApiError(400, f"不支持的历史模型：{', '.join(invalid)}")
        if clean_models:
            params["models"] = ",".join(clean_models)
    if temporal_resolution:
        if temporal_resolution not in ("hourly", "native", "hourly_3", "hourly_6"):
            raise OpenApiError(400, "temporal_resolution 仅支持 hourly / native / hourly_3 / hourly_6")
        params["temporal_resolution"] = temporal_resolution

    url = get_settings().open_meteo_satellite_base_url or f"{_upstream_origin()}/v1/archive"
    model_suffix = f" · {','.join(clean_models)}" if clean_models else ""
    summary = f"archive ({norm_lats[0]},{norm_lons[0]}) · {start_date}~{end_date}{model_suffix}"
    full_cache_key = "archive|" + "|".join(f"{k}={params[k]}" for k in sorted(params.keys()))

    # 1. 仅走磁盘 gzip 缓存（定稿历史数据缓存 7 天，近期 6 天内数据缓存 1 小时），严禁写入进程内存 _CACHE 防止 OOM
    settled_cutoff = date.today() - timedelta(days=6)
    is_settled = end_d <= settled_cutoff
    disk_ttl = ARCHIVE_DISK_CACHE_TTL_SECONDS if is_settled else ARCHIVE_RECENT_DISK_CACHE_TTL_SECONDS
    disk_cached = await asyncio.to_thread(_disk_cache_get, full_cache_key, disk_ttl)
    if disk_cached is not None:
        return disk_cached, True, summary

    # 2. 单点长跨度（> 120 天）自动按 92 天并行分片拉取并拼接，显著降低 60s 超时概率
    global_sem = _archive_upstream_sem()
    if span_days > ARCHIVE_CHUNK_THRESHOLD_DAYS and len(norm_lats) == 1:
        chunks = _split_date_chunks(start_d, end_d, ARCHIVE_CHUNK_DAYS)
        req_sem = asyncio.Semaphore(3)

        async def _fetch_chunk(c_start: str, c_end: str) -> tuple[Any, bool]:
            c_params = {**params, "start_date": c_start, "end_date": c_end}
            c_key = "archive|" + "|".join(f"{k}={c_params[k]}" for k in sorted(c_params.keys()))
            c_end_d = date.fromisoformat(c_end)
            c_settled = c_end_d <= settled_cutoff
            c_ttl = ARCHIVE_DISK_CACHE_TTL_SECONDS if c_settled else ARCHIVE_RECENT_DISK_CACHE_TTL_SECONDS
            c_disk = await asyncio.to_thread(_disk_cache_get, c_key, c_ttl)
            if c_disk is not None:
                return c_disk, True
            async with req_sem:
                async with global_sem:
                    c_data, c_hit, _ = await _proxy_get(url, c_params, "archive", summary)
            if not c_hit:
                await asyncio.to_thread(_disk_cache_set, c_key, c_data, allow_short=not c_settled)
            return c_data, c_hit

        try:
            chunk_results = await asyncio.gather(*(_fetch_chunk(cs, ce) for cs, ce in chunks))
        except OpenApiError as err:
            if err.status_code == 504:
                logger.warning(
                    "open_api archive chunked timeout lat=%s lon=%s start=%s end=%s models=%s",
                    params.get("latitude"),
                    params.get("longitude"),
                    start_date,
                    end_date,
                    params.get("models"),
                )
            raise

        parts = [item[0] for item in chunk_results]
        all_hit = all(item[1] for item in chunk_results)
        if all(isinstance(p, dict) for p in parts):
            merged = _merge_archive_payloads(parts)
            await asyncio.to_thread(_disk_cache_set, full_cache_key, merged, allow_short=not is_settled)
            return merged, all_hit, summary
        return parts[0], all_hit, summary

    async with global_sem:
        data, hit, out_summary = await _proxy_get(url, params, "archive", summary)
    if not hit:
        await asyncio.to_thread(_disk_cache_set, full_cache_key, data, allow_short=not is_settled)
    return data, hit, out_summary


async def fetch_ensemble(
    *,
    latitude: str | float,
    longitude: str | float,
    hourly: str | list[str] | None = None,
    models: str = "ecmwf_ifs025_ensemble",
    forecast_days: int = 7,
    timezone_name: str = "Asia/Shanghai",
    wind_speed_unit: str = "ms",
) -> tuple[Any, bool, str]:
    """查询全自主商用 ECMWF Open Data 51 成员中国区集合预报（本地缓存直出，零 Open-Meteo 依赖）。"""
    from ..ensemble_china import SUPPORTED_VARIABLES, ensemble_status, query_point_ensemble

    del models, timezone_name, wind_speed_unit
    lats = _parse_float_list(latitude, "latitude", -90.0, 90.0)
    lons = _parse_float_list(longitude, "longitude", -180.0, 180.0)
    if len(lats) != len(lons):
        raise OpenApiError(400, "latitude 与 longitude 坐标数量必须一致")
    if forecast_days < 1 or forecast_days > 7:
        forecast_days = max(1, min(7, forecast_days))

    if hourly:
        raw_vars = hourly.split(",") if isinstance(hourly, str) else list(hourly)
        req_vars = [v.strip() for v in raw_vars if v.strip() in SUPPORTED_VARIABLES]
    else:
        req_vars = ["temperature_2m", "wind_speed_100m", "shortwave_radiation", "precipitation"]

    norm_lats = [round(v, 3) for v in lats]
    norm_lons = [round(v, 3) for v in lons]
    st = ensemble_status()
    cache_key = (
        f"ensemble|{st.get('active_run')}|{st.get('ready_steps')}|"
        f"{','.join(f'{v:.3f}' for v in norm_lats)}|{','.join(f'{v:.3f}' for v in norm_lons)}|"
        f"{','.join(sorted(req_vars))}|{forecast_days}"
    )
    summary = f"ensemble-ecmwf51 ({norm_lats[0]},{norm_lons[0]})"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached, True, summary

    try:
        if len(norm_lats) == 1:
            data = await asyncio.to_thread(
                query_point_ensemble,
                latitude=norm_lats[0],
                longitude=norm_lons[0],
                variables=req_vars,
                forecast_days=forecast_days,
            )
        else:
            data = await asyncio.gather(
                *(
                    asyncio.to_thread(
                        query_point_ensemble,
                        latitude=la,
                        longitude=lo,
                        variables=req_vars,
                        forecast_days=forecast_days,
                    )
                    for la, lo in zip(norm_lats, norm_lons)
                )
            )
    except ValueError as err:
        raise OpenApiError(400, str(err)) from None
    except LookupError as err:
        raise OpenApiError(503, str(err)) from None

    _cache_set(cache_key, data, "ensemble")
    return data, False, summary


async def fetch_elevation(*, latitude: str | float, longitude: str | float) -> tuple[Any, bool, str]:
    """查询指定坐标的海拔高程（米，90m DEM），单次最多支持 100 个批量轨迹点。"""
    lats = _parse_float_list(latitude, "latitude", -90.0, 90.0, max_points=MAX_ELEVATION_POINTS)
    lons = _parse_float_list(longitude, "longitude", -180.0, 180.0, max_points=MAX_ELEVATION_POINTS)
    if len(lats) != len(lons):
        raise OpenApiError(400, "latitude 与 longitude 坐标数量必须一致")
    params = {
        "latitude": ",".join(f"{round(v, 4):.4f}" for v in lats),
        "longitude": ",".join(f"{round(v, 4):.4f}" for v in lons),
    }
    url = f"{_upstream_origin()}/v1/elevation"
    pt_suffix = f" +{len(lats)-1}" if len(lats) > 1 else ""
    return await _proxy_get(url, params, "elevation", f"elevation ({round(lats[0],3)},{round(lons[0],3)}){pt_suffix}")


async def compare_models(
    *,
    latitude: float,
    longitude: float,
    variable: str = "temperature_2m",
    models: str | list[str] | None = None,
    forecast_days: int = 3,
    timezone_name: str = "Asia/Shanghai",
) -> tuple[dict[str, Any], bool, str]:
    """横向对比多套数值预报模型在指定坐标上的同一气象要素。"""
    if variable not in ALLOWED_HOURLY:
        raise OpenApiError(400, f"不支持的对比要素：{variable}")
    model_list = normalize_models(models or ["ecmwf_ifs025", "ecmwf_aifs025_single", "gfs_global", "cma_grapes_global"])

    raw, cache_hit, summary = await fetch_open_meteo_forecast(
        latitude=latitude,
        longitude=longitude,
        hourly=[variable],
        models=model_list,
        forecast_days=forecast_days,
        timezone_name=timezone_name,
    )

    hourly = raw.get("hourly") or {}
    times: list[str] = hourly.get("time") or []
    units = raw.get("hourly_units") or {}
    unit = units.get(variable) or units.get(f"{variable}_{model_list[0]}") or VARIABLE_META.get(variable, {}).get("unit", "")

    series: dict[str, list[float | None]] = {}
    for m in model_list:
        vals = hourly.get(f"{variable}_{m}")
        if vals is None and len(model_list) == 1:
            vals = hourly.get(variable)
        if vals is not None:
            series[m] = vals

    mean_series: list[float | None] = []
    spread_series: list[float | None] = []
    max_spread = 0.0
    max_spread_time = None
    for idx, ts in enumerate(times):
        pts = [vals[idx] for vals in series.values() if idx < len(vals) and vals[idx] is not None]
        if not pts:
            mean_series.append(None)
            spread_series.append(None)
            continue
        avg = sum(pts) / len(pts)
        spread = max(pts) - min(pts)
        mean_series.append(round(avg, 2))
        spread_series.append(round(spread, 2))
        if spread > max_spread:
            max_spread = spread
            max_spread_time = ts

    model_stats: dict[str, dict[str, Any]] = {}
    for m, vals in series.items():
        clean = [v for v in vals if v is not None]
        if clean:
            model_stats[m] = {
                "min": round(min(clean), 2),
                "max": round(max(clean), 2),
                "mean": round(sum(clean) / len(clean), 2),
                "valid_hours": len(clean),
            }

    result = {
        "latitude": raw.get("latitude", latitude),
        "longitude": raw.get("longitude", longitude),
        "elevation": raw.get("elevation"),
        "timezone": raw.get("timezone", timezone_name),
        "variable": variable,
        "variable_label": VARIABLE_META.get(variable, {}).get("label", variable),
        "unit": unit,
        "models": list(series.keys()),
        "times": times,
        "series": series,
        "ensemble_mean": mean_series,
        "model_spread": spread_series,
        "summary": {
            "max_spread": round(max_spread, 2),
            "max_spread_time": max_spread_time,
            "model_stats": model_stats,
        },
    }
    return result, cache_hit, f"compare ({round(latitude,3)},{round(longitude,3)}) · {variable} · {','.join(model_list)}"


def build_llm_forecast_digest(raw: dict[str, Any], *, max_points: int = 48) -> dict[str, Any]:
    """把 Open-Meteo 原始响应压缩成对 LLM 友好的高信息密度摘要，大幅节省上下文 Token。"""
    hourly = raw.get("hourly") or {}
    units = raw.get("hourly_units") or {}
    times: list[str] = hourly.get("time") or []
    var_keys = [k for k in hourly.keys() if k != "time"]

    # 按天统计各要素极值与均值
    daily_summary: dict[str, dict[str, Any]] = {}
    overall: dict[str, dict[str, Any]] = {}
    for k in var_keys:
        vals = hourly.get(k) or []
        valid_pairs = [(times[i], vals[i]) for i in range(min(len(times), len(vals))) if vals[i] is not None]
        if not valid_pairs:
            continue
        nums = [v for _, v in valid_pairs]
        max_t, max_v = max(valid_pairs, key=lambda x: x[1])
        min_t, min_v = min(valid_pairs, key=lambda x: x[1])
        overall[k] = {
            "unit": units.get(k, ""),
            "min": round(min_v, 2),
            "min_time": min_t,
            "max": round(max_v, 2),
            "max_time": max_t,
            "mean": round(sum(nums) / len(nums), 2),
        }
        by_day: dict[str, list[float]] = {}
        for t, v in valid_pairs:
            d = t[:10]
            by_day.setdefault(d, []).append(v)
        for d, dvals in by_day.items():
            daily_summary.setdefault(d, {})[k] = {
                "min": round(min(dvals), 2),
                "max": round(max(dvals), 2),
                "mean": round(sum(dvals) / len(dvals), 2),
            }

    # 如果点数过多，按步长抽样返回，避免撑爆 LLM 上下文
    step = max(1, math.ceil(len(times) / max_points)) if times else 1
    sampled_times = times[::step]
    sampled_hourly = {k: (hourly.get(k) or [])[::step] for k in var_keys}

    return {
        "location": {
            "latitude": raw.get("latitude"),
            "longitude": raw.get("longitude"),
            "elevation_m": raw.get("elevation"),
            "timezone": raw.get("timezone"),
        },
        "total_hours": len(times),
        "sample_step_hours": step,
        "overall_stats": overall,
        "daily_stats": daily_summary,
        "hourly_units": units,
        "hourly_sample": {"time": sampled_times, **sampled_hourly},
    }
