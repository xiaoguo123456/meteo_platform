"""电力全景图的场站台账和气象切片。

提供两类高压缩、低延迟接口：
1. `get_panorama_assets()`：一次性输出全国集中式风光场站、县域分布式光伏中心、
   主力大型梯级水电站（91 座）与在运核电基地（16 座）的紧凑元组坐标与装机台账，按台账内容缓存；
2. `get_panorama_weather(model, field, valid_time)`：从本地 S3 预缓存 `.npz` 帧直接切片中国区
   （70°E–140°E, 14°N–56°N, 1.0° 网格 = 71×43）实时 `u/v` 风矢量与标量要素（温度/云量/降水），
   单帧约 15–25 KB，毫秒级响应，无缓存时平滑降级返回 `available: false` 而绝不 500。
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any

import numpy as np

from .. import forecast_cache
from .catalog import invalidate_catalog_cache, load_grid_catalog
from ..spatial_provider import MODEL_GRIDS, MODEL_SPATIAL_NAMES, SpatialDataError, model_fields
from ..wind_grid import field_spec
from .hydro_nuclear import MAJOR_HYDRO_STATIONS, NUCLEAR_BASES

log = logging.getLogger(__name__)

# 中国及周边海区 1.0° 轻量气象网格范围（71 × 43 = 3,053 格点）
PANORAMA_LON0 = 70.0
PANORAMA_LON1 = 140.0
PANORAMA_LAT0 = 14.0
PANORAMA_LAT1 = 56.0
PANORAMA_STEP = 1.0
PANORAMA_LONS = np.arange(PANORAMA_LON0, PANORAMA_LON1 + 1e-6, PANORAMA_STEP, dtype=np.float64)
PANORAMA_LATS = np.arange(PANORAMA_LAT0, PANORAMA_LAT1 + 1e-6, PANORAMA_STEP, dtype=np.float64)

_ASSETS_CACHE: dict[str, Any] = {"stamp": None, "data": None}
_WEATHER_MEM_CACHE: dict[tuple[str, str, str, str], dict[str, Any]] = {}
_WEATHER_CACHE_MAX = 48

_SUPPORTED_WEATHER_FIELDS = ("wind", "temperature", "cloud", "precipitation")
_MODEL_FALLBACK_ORDER = ("ifs", "aifs", "gfs", "grapes")


def invalidate_panorama_cache() -> None:
    """场站目录或分布式台账更新时清空全景图资产缓存。"""
    _ASSETS_CACHE.update({"stamp": None, "data": None})
    invalidate_catalog_cache()


def _clean_float(val: Any, digits: int = 2) -> float | None:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _parse_iso_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def get_panorama_assets() -> dict[str, Any]:
    """返回全国新能源/水核全景资产紧凑元组台账。

    元组列定义（前端按索引解包，大幅缩减 JSON 体积）：
    - stations:       [id, name, type_code(0=风,1=光), lon, lat, cap_mw, province]
    - counties:       [adcode, county, province, lon, lat, dpv_mw, warn_code(-1=未披露,0=绿,1=黄,2=红)]
    - hydro_stations: [station_id, name, basin_id, node_id, province, lon, lat, installed_gw, regulation, head_m]
    - nuclear_bases:  [base_id, name, node_id, province, lon, lat, installed_gw, units, reactor_tech]
    """
    raw_stations, raw_counties, stamp, skipped = load_grid_catalog()
    if _ASSETS_CACHE["stamp"] == stamp and _ASSETS_CACHE["data"] is not None:
        return _ASSETS_CACHE["data"]

    stations: list[list[Any]] = []
    wind_count = 0
    solar_count = 0
    wind_mw = 0.0
    solar_mw = 0.0
    for st in raw_stations:
        lon = _clean_float(st.get("longitude"), 4)
        lat = _clean_float(st.get("latitude"), 4)
        if lon is None or lat is None:
            continue
        if not (70.0 <= lon <= 138.0 and 15.0 <= lat <= 55.5):
            continue
        st_type = str(st.get("type") or "solar").lower()
        type_code = 0 if st_type == "wind" else 1
        cap_kw = float(st.get("capacity_kw") or 0.0)
        cap_mw = round(max(0.0, cap_kw) / 1000.0, 2)
        if type_code == 0:
            wind_count += 1
            wind_mw += cap_mw
        else:
            solar_count += 1
            solar_mw += cap_mw
        name = str(st.get("name") or st.get("short_name") or st.get("id") or "")
        prov = str(st.get("province") or "")
        stations.append([str(st.get("id") or ""), name, type_code, lon, lat, cap_mw, prov])

    counties: list[list[Any]] = []
    dpv_mw_total = 0.0
    county_sources: dict[str, list[str]] = {}
    unknown_counties = 0
    red_counties = 0
    yellow_counties = 0
    for ct in raw_counties:
        lon = _clean_float(ct.get("longitude"), 4)
        lat = _clean_float(ct.get("latitude"), 4)
        if lon is None or lat is None:
            continue
        if not (70.0 <= lon <= 138.0 and 15.0 <= lat <= 55.5):
            continue
        mw = round(max(0.0, float(ct.get("distributed_mw") or 0.0)), 2)
        dpv_mw_total += mw
        warn = str(ct.get("grid_warning") or "").lower()
        if warn == "red":
            warn_code = 2
            red_counties += 1
        elif warn == "yellow":
            warn_code = 1
            yellow_counties += 1
        elif warn == "green":
            warn_code = 0
        else:
            warn_code = -1
            unknown_counties += 1
        county_sources[str(ct.get("adcode") or "")] = [str(ct.get("data_source") or ""), str(ct.get("period") or "")]
        counties.append([
            str(ct.get("adcode") or ""),
            str(ct.get("county") or ""),
            str(ct.get("province") or ""),
            lon,
            lat,
            mw,
            warn_code,
        ])

    hydro_stations: list[list[Any]] = []
    hydro_gw_total = 0.0
    for hs in MAJOR_HYDRO_STATIONS:
        hydro_gw_total += hs.installed_gw
        hydro_stations.append([
            hs.station_id,
            hs.name,
            hs.basin_id,
            hs.node_id,
            hs.province,
            round(hs.lon, 4),
            round(hs.lat, 4),
            round(hs.installed_gw, 2),
            hs.regulation,
            round(hs.operating_head_m, 1),
        ])

    nuclear_bases: list[list[Any]] = []
    nuclear_gw_total = 0.0
    nuclear_units = 0
    for nb in NUCLEAR_BASES:
        nuclear_gw_total += nb.installed_gw
        nuclear_units += nb.units
        nuclear_bases.append([
            nb.base_id,
            nb.name,
            nb.node_id,
            nb.province,
            round(nb.lon, 4),
            round(nb.lat, 4),
            round(nb.installed_gw, 2),
            nb.units,
            nb.reactor_tech,
        ])

    payload = {
        "schema": {
            "stations": ["id", "name", "type_code", "lon", "lat", "cap_mw", "province"],
            "counties": ["adcode", "county", "province", "lon", "lat", "dpv_mw", "warn_code"],
            "hydro_stations": [
                "station_id", "name", "basin_id", "node_id", "province",
                "lon", "lat", "installed_gw", "regulation", "head_m",
            ],
            "nuclear_bases": [
                "base_id", "name", "node_id", "province",
                "lon", "lat", "installed_gw", "units", "reactor_tech",
            ],
        },
        "catalog_version": stamp,
        "catalog_quality": skipped,
        "counts": {
            "stations": len(stations),
            "wind_stations": wind_count,
            "solar_stations": solar_count,
            "wind_gw": round(wind_mw / 1000.0, 1),
            "solar_gw": round(solar_mw / 1000.0, 1),
            "counties": len(counties),
            "dpv_gw": round(dpv_mw_total / 1000.0, 1),
            "unknown_counties": unknown_counties,
            "red_counties": red_counties,
            "yellow_counties": yellow_counties,
            "hydro_stations": len(hydro_stations),
            "hydro_gw": round(hydro_gw_total, 1),
            "nuclear_bases": len(nuclear_bases),
            "nuclear_units": nuclear_units,
            "nuclear_gw": round(nuclear_gw_total, 1),
        },
        "stations": stations,
        "counties": counties,
        "county_sources": county_sources,
        "hydro_stations": hydro_stations,
        "nuclear_bases": nuclear_bases,
    }
    _ASSETS_CACHE.update({"stamp": stamp, "data": payload})
    return payload


def slice_china_grid(array: np.ndarray, grid_meta: dict[str, Any], digits: int = 1) -> list[float | None]:
    """将全球原生 2D 气象数组 (height, width) 切片为中国区 1.0° 网格（行自南向北 14°N→56°N，列自西向东 70°E→140°E）。"""
    height, width = array.shape
    row_idx = np.clip(
        np.round((PANORAMA_LATS - float(grid_meta["lat0"])) / float(grid_meta["dy"])).astype(np.int64),
        0,
        height - 1,
    )
    col_idx = np.round((PANORAMA_LONS - float(grid_meta["lon0"])) / float(grid_meta["dx"])).astype(np.int64) % width
    sub = np.asarray(array[np.ix_(row_idx, col_idx)], dtype=np.float64)
    flat = sub.ravel()
    out: list[float | None] = []
    for val in flat:
        if math.isfinite(val):
            out.append(round(float(val), digits))
        else:
            out.append(None)
    return out


def _field_times(status: dict[str, Any], field: str) -> list[str]:
    # 空列表是已知缺测，不能退回到其他要素的时间轴。
    by_field = status.get("field_times")
    if isinstance(by_field, dict) and by_field:
        return list(by_field.get(field) or [])
    return list(status.get("times") or [])


def _pick_cached_model(requested_model: str, field: str, valid_time: str) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """根据请求模型与目标要素，选取本地 S3 已缓存且支持该要素的最佳模型。"""
    candidates: list[str] = []
    if requested_model in MODEL_SPATIAL_NAMES:
        candidates.append(requested_model)
    for m in _MODEL_FALLBACK_ORDER:
        if m not in candidates:
            candidates.append(m)

    target = _parse_iso_ts(valid_time)
    if target is None:
        return None, None, "预报时刻无效"
    fallback_reason: str | None = None
    for m in candidates:
        if field not in model_fields(m):
            if m == requested_model:
                fallback_reason = f"{m.upper()} 暂无该气象图层"
            continue
        try:
            status = forecast_cache.read_status(m)
        except SpatialDataError:
            continue
        times = _field_times(status, field)
        if times and status.get("key"):
            # 三小时切片最多偏差半个步长，禁止将过期缓存吸附到遥远的时刻。
            snapped = _parse_iso_ts(_snap_valid_time(times, valid_time))
            if snapped is None or abs(snapped - target) > 90 * 60:
                fallback_reason = "所选时刻无匹配的气象预报"
                continue
            if m != requested_model and requested_model != "ensemble":
                reason = fallback_reason or f"{requested_model.upper()} 本地缓存未就绪"
                return m, status, f"{reason}，暂展示 {m.upper()}"
            return m, status, None
    return None, None, "所选时刻暂无可用气象预报"


def _snap_valid_time(times: list[str], target_iso: str | None) -> str:
    if not target_iso:
        return times[0]
    if target_iso in times:
        return target_iso
    target_ts = _parse_iso_ts(target_iso)
    if target_ts is None:
        return times[0]
    best = times[0]
    best_diff = float("inf")
    for t in times:
        ts = _parse_iso_ts(t)
        if ts is None:
            continue
        diff = abs(ts - target_ts)
        if diff < best_diff:
            best_diff = diff
            best = t
    return best


def get_panorama_weather(
    model: str = "ifs",
    field: str = "wind",
    valid_time: str | None = None,
) -> dict[str, Any]:
    """读取中国区 1.0° 实时气象风场与标量场切片；无缓存时返回 available=False，不抛 500。"""
    req_model = (model or "ifs").lower()
    req_field = (field or "wind").lower()
    if req_field not in _SUPPORTED_WEATHER_FIELDS:
        req_field = "wind"

    valid_time = valid_time or datetime.now(timezone.utc).isoformat()
    resolved_model, status, fallback_reason = _pick_cached_model(req_model, req_field, valid_time)
    if not resolved_model or not status:
        return {
            "available": False,
            "requested_model": req_model,
            "model": None,
            "field": req_field,
            "reason": fallback_reason or "空间气象场缓存未就绪",
        }

    available_times = _field_times(status, req_field)
    if not available_times:
        return {
            "available": False,
            "requested_model": req_model,
            "model": resolved_model,
            "field": req_field,
            "reason": "该要素暂无缓存时刻",
        }

    snapped_valid = _snap_valid_time(available_times, valid_time)
    run_time = str(status.get("run_time") or "")
    cache_key = (resolved_model, req_field, run_time, snapped_valid)
    cached = _WEATHER_MEM_CACHE.get(cache_key)
    if cached is not None:
        return {
            **cached,
            "requested_model": req_model,
            "fallback_reason": fallback_reason,
        }

    expected_times = status.get("expected_times") or status.get("times") or []
    try:
        index = expected_times.index(snapped_valid)
        native = forecast_cache.read_cached_native(resolved_model, req_field, status, snapped_valid, index)
    except Exception as exc:
        log.warning("panorama weather read failed (%s/%s/%s): %s", resolved_model, req_field, snapped_valid, exc)
        return {
            "available": False,
            "requested_model": req_model,
            "model": resolved_model,
            "field": req_field,
            "reason": "气象切片读取失败",
        }

    arrays = native.get("arrays") or {}
    u_arr = arrays.get("u")
    v_arr = arrays.get("v")
    grid_meta = MODEL_GRIDS.get(resolved_model)
    def read_layer(layer: np.ndarray | None, digits: int = 1) -> list[float | None] | None:
        if grid_meta is None or layer is None or layer.shape != (grid_meta["height"], grid_meta["width"]):
            return None
        return slice_china_grid(layer, grid_meta, digits=digits)

    u_slice, v_slice = read_layer(u_arr), read_layer(v_arr)
    if req_field == "wind" and not any(
        u is not None and v is not None for u, v in zip(u_slice or [], v_slice or [])
    ):
        return {
            "available": False, "requested_model": req_model, "model": resolved_model,
            "field": req_field, "reason": "气象场缺少有效风分量",
        }
    scalar_slice: list[float | None] | None = None
    units, level = field_spec(resolved_model, req_field)
    if req_field != "wind" and req_field in arrays:
        digits = 2 if req_field == "precipitation" else 1
        scalar_slice = read_layer(arrays[req_field], digits)
    if req_field != "wind" and (not scalar_slice or all(v is None for v in scalar_slice)):
        return {
            "available": False, "requested_model": req_model, "model": resolved_model,
            "field": req_field, "reason": "该时刻缺少所选气象要素",
        }

    result = {
        "available": True,
        "requested_model": req_model,
        "model": resolved_model,
        "fallback_reason": fallback_reason,
        "field": req_field,
        "units": units,
        "level": level,
        "run_time": run_time,
        "valid_time": snapped_valid,
        "available_times": available_times[:32],
        "lon0": PANORAMA_LON0,
        "lat0": PANORAMA_LAT0,
        "dx": PANORAMA_STEP,
        "dy": PANORAMA_STEP,
        "width": len(PANORAMA_LONS),
        "height": len(PANORAMA_LATS),
        "u": u_slice,
        "v": v_slice,
        "scalar": scalar_slice,
    }
    if len(_WEATHER_MEM_CACHE) >= _WEATHER_CACHE_MAX:
        _WEATHER_MEM_CACHE.clear()
    _WEATHER_MEM_CACHE[cache_key] = result
    return result
