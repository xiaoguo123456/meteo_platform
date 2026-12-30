"""全景图与调度共用的全国场站、县域台账口径。"""

from __future__ import annotations

import hashlib
import math
import threading
import types
from typing import Any

from .. import site_forecast
from .topology import assign_county_to_node, assign_station_to_node

_CATALOG_LOCK = threading.Lock()
_CATALOG_EPOCH = 0
_CATALOG_CACHE: dict[str, Any] = {"key": None, "result": None}


def invalidate_catalog_cache() -> None:
    """台账或分布式数据更新时立即失效目录快检缓存。"""
    global _CATALOG_EPOCH
    with _CATALOG_LOCK:
        _CATALOG_EPOCH += 1
        _CATALOG_CACHE["key"] = None
        _CATALOG_CACHE["result"] = None


def _is_native_fn(fn: Any, module_suffix: str, qualname: str) -> bool:
    return (
        isinstance(fn, types.FunctionType)
        and str(getattr(fn, "__module__", "")).endswith(module_suffix)
        and getattr(fn, "__qualname__", None) == qualname
    )


def _is_unpatched(distributed_pv: Any, stations_store: Any) -> bool:
    return (
        _is_native_fn(site_forecast._all_stations, "site_forecast", "_all_stations")
        and _is_native_fn(site_forecast.grid_stations, "site_forecast", "grid_stations")
        and _is_native_fn(distributed_pv.all_counties_for_forecast, "distributed_pv", "all_counties_for_forecast")
        and _is_native_fn(distributed_pv.build_county_ledger, "distributed_pv", "build_county_ledger")
        and _is_native_fn(stations_store.list_operating_master_stations, "stations.store", "list_operating_master_stations")
    )


def _valid_location(row: dict[str, Any], capacity: str) -> bool:
    try:
        lat, lon = float(row["latitude"]), float(row["longitude"])
        mw = float(row[capacity])
    except (KeyError, ValueError, TypeError):
        return False
    return 15 <= lat <= 55.5 and 70 <= lon <= 138 and math.isfinite(mw) and mw >= 0


def load_grid_catalog() -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, dict[str, int]]:
    """同一份有效台账用于地图、装机统计与聚类，容量或预警修改也能触发缓存更新。"""
    from ..stations import distributed_pv
    from ..stations import store as stations_store

    unpatched = _is_unpatched(distributed_pv, stations_store)
    fast_key: tuple[Any, ...] | None = None
    if unpatched:
        fast_key = (stations_store.catalog_stamp(), _CATALOG_EPOCH)
        with _CATALOG_LOCK:
            if _CATALOG_CACHE["key"] == fast_key and _CATALOG_CACHE["result"] is not None:
                return _CATALOG_CACHE["result"]
        # 跨进程 worker 落库变更时，同步刷新进程内站点缓存
        site_forecast._maybe_refresh_synced_catalog()

    raw_stations = site_forecast.grid_stations()
    raw_counties = distributed_pv.all_counties_for_forecast()
    stations = [
        s for s in raw_stations
        if s.get("type") in ("solar", "wind") and _valid_location(s, "capacity_kw")
        and float(s["capacity_kw"]) > 0 and assign_station_to_node(s)
    ]
    counties = [
        c for c in raw_counties if _valid_location(c, "distributed_mw") and assign_county_to_node(c)
    ]
    skipped = {
        "excluded_stations": len(raw_stations) - len(stations),
        "excluded_counties": len(raw_counties) - len(counties),
    }
    stamp = hashlib.blake2b(digest_size=12)
    location = ("province", "city", "district", "latitude", "longitude")
    for rows, fields in (
        (stations, (*location, "id", "name", "short_name", "type", "is_offshore", "capacity_kw")),
        (counties, (*location, "adcode", "county", "distributed_mw", "grid_warning", "period", "data_source")),
    ):
        for row in rows:
            stamp.update(repr(tuple(row.get(k) for k in fields)).encode())
    stamp.update(repr(skipped).encode())
    result = (stations, counties, stamp.hexdigest(), skipped)
    if unpatched and fast_key is not None:
        # 使用计算后的 catalog_stamp 重新确认，避免首次 ensure_seeded() 写库造成旧键残留
        final_key = (stations_store.catalog_stamp(), _CATALOG_EPOCH)
        with _CATALOG_LOCK:
            _CATALOG_CACHE["key"] = final_key
            _CATALOG_CACHE["result"] = result
    return result
