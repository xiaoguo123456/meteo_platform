"""全景图与调度共用的全国场站、县域台账口径。"""

from __future__ import annotations

import hashlib
import math
from typing import Any

from .. import site_forecast
from .topology import assign_county_to_node, assign_station_to_node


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
    return stations, counties, stamp.hexdigest(), skipped
