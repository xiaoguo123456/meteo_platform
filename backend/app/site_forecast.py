"""站点目录和预测适配层。"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import numpy as np
from pydantic import BaseModel, Field

from .config import get_settings
from .grid.calibration import PhysicsCalibration, _NODE_WIND_MICROSCALE, _is_offshore_wind
from .grid.physics import solar_cf_poa, solar_cf_poa_vec, wind_cf_100m, wind_cf_100m_vec
from .grid.topology import assign_station_to_node

_PHYSICS_ENGINE_VERSION = "100m_rho_poa_v3"
_PHYS_CAL = PhysicsCalibration()


STATIONS: list[dict[str, Any]] = [
    {"id": "zhangbei-wind", "name": "张北风电示范站", "short_name": "张北风电", "province": "河北省", "city": "张家口", "type": "wind", "latitude": 41.16, "longitude": 114.70, "capacity_kw": 180000},
    {"id": "jiuquan-wind", "name": "酒泉新能源基地", "short_name": "酒泉风电", "province": "甘肃省", "city": "酒泉", "type": "wind", "latitude": 39.74, "longitude": 98.52, "capacity_kw": 240000},
    {"id": "xilingol-wind", "name": "锡林郭勒风电场", "short_name": "锡盟风电", "province": "内蒙古自治区", "city": "锡林浩特", "type": "wind", "latitude": 44.00, "longitude": 116.06, "capacity_kw": 210000},
    {"id": "ningxia-solar", "name": "宁夏沙漠光伏基地", "short_name": "宁夏光伏", "province": "宁夏回族自治区", "city": "中卫", "type": "solar", "latitude": 37.50, "longitude": 105.19, "capacity_kw": 300000},
    {"id": "qingtongxia-solar", "name": "青铜峡光伏站", "short_name": "青铜峡光伏", "province": "宁夏回族自治区", "city": "吴忠", "type": "solar", "latitude": 37.98, "longitude": 105.98, "capacity_kw": 120000},
    {"id": "tongzhou-solar", "name": "通州分布式光伏站", "short_name": "通州光伏", "province": "江苏省", "city": "南通", "type": "solar", "latitude": 31.98, "longitude": 121.09, "capacity_kw": 85000},
]

MODEL_PARAMS = {
    "gfs": {"name": "GFS", "models": "gfs_global"},
    "ifs": {"name": "IFS", "models": "ecmwf_ifs025"},
    "aifs": {"name": "AIFS", "models": "ecmwf_aifs025_single"},
    "grapes": {"name": "GRAPES", "models": "cma_grapes_global"},
}
CATALOG_PATH = Path(__file__).with_name("site_catalog.json.gz")
_FORECAST_CACHE_TTL = 300.0
_FORECAST_CACHE_MAX = 256
_FORECAST_CACHE: OrderedDict[tuple[str, str, bool], tuple[float, dict[str, Any]]] = OrderedDict()
_SATELLITE_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_POWER_OUTLOOK_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_COUNTY_FORECAST_CACHE: dict[int, tuple[float, dict[str, dict[str, Any]]]] = {}
_OUTLOOK_DISK_MTIME: dict[int, int | None] = {}
_WEATHER_GRID_STEP_DEG = 0.25
_WEATHER_CHUNK_SIZE = 100
_WEATHER_MAX_CONCURRENCY = 12
_HTTP_CLIENT_STATE: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None


def _http_client() -> httpx.AsyncClient:
    """复用 Open-Meteo 连接池，减少跨境/内网反复建连开销；按事件循环隔离避免测试跨 loop 报错。"""
    global _HTTP_CLIENT_STATE
    loop = asyncio.get_running_loop()
    if _HTTP_CLIENT_STATE is not None:
        cached_loop, client = _HTTP_CLIENT_STATE
        if cached_loop is loop and not client.is_closed:
            return client
    client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=24, max_keepalive_connections=16, keepalive_expiry=45),
    )
    _HTTP_CLIENT_STATE = (loop, client)
    return client


async def close_site_http_client() -> None:
    """服务退出时安全关闭复用的 Open-Meteo 连接池。"""
    global _HTTP_CLIENT_STATE
    state = _HTTP_CLIENT_STATE
    _HTTP_CLIENT_STATE = None
    if state is not None:
        _, client = state
        if not client.is_closed:
            await client.aclose()

REGION_ORDER = ("西北", "华北", "东北", "华东", "华中", "华南", "西南", "其他")

_PROVINCE_RULES: tuple[tuple[str, str], ...] = (
    ("北京市", "北京市"), ("北京", "北京市"),
    ("天津市", "天津市"), ("天津", "天津市"),
    ("上海市", "上海市"), ("上海", "上海市"),
    ("重庆市", "重庆市"), ("重庆", "重庆市"),
    ("河北省", "河北省"), ("河北", "河北省"),
    ("山西省", "山西省"), ("山西", "山西省"),
    ("辽宁省", "辽宁省"), ("辽宁", "辽宁省"),
    ("吉林省", "吉林省"), ("吉林", "吉林省"),
    ("黑龙江省", "黑龙江省"), ("黑龙江", "黑龙江省"),
    ("江苏省", "江苏省"), ("江苏", "江苏省"),
    ("浙江省", "浙江省"), ("浙江", "浙江省"),
    ("安徽省", "安徽省"), ("安徽", "安徽省"),
    ("福建省", "福建省"), ("福建", "福建省"),
    ("江西省", "江西省"), ("江西", "江西省"),
    ("山东省", "山东省"), ("山东", "山东省"),
    ("河南省", "河南省"), ("河南", "河南省"),
    ("湖北省", "湖北省"), ("湖北", "湖北省"),
    ("湖南省", "湖南省"), ("湖南", "湖南省"),
    ("广东省", "广东省"), ("广东", "广东省"),
    ("海南省", "海南省"), ("海南", "海南省"),
    ("四川省", "四川省"), ("四川", "四川省"),
    ("贵州省", "贵州省"), ("贵州", "贵州省"),
    ("云南省", "云南省"), ("云南", "云南省"),
    ("陕西省", "陕西省"), ("陕西", "陕西省"),
    ("甘肃省", "甘肃省"), ("甘肃", "甘肃省"),
    ("青海省", "青海省"), ("青海", "青海省"),
    ("台湾省", "台湾省"), ("台湾", "台湾省"),
    ("内蒙古自治区", "内蒙古自治区"), ("内蒙古", "内蒙古自治区"), ("内蒙", "内蒙古自治区"),
    ("广西壮族自治区", "广西壮族自治区"), ("广西", "广西壮族自治区"),
    ("西藏自治区", "西藏自治区"), ("西藏", "西藏自治区"),
    ("宁夏回族自治区", "宁夏回族自治区"), ("宁夏", "宁夏回族自治区"),
    ("新疆维吾尔自治区", "新疆维吾尔自治区"), ("新疆", "新疆维吾尔自治区"),
    ("香港特别行政区", "香港特别行政区"), ("香港", "香港特别行政区"),
    ("澳门特别行政区", "澳门特别行政区"), ("澳门", "澳门特别行政区"),
)


def _normalize_province(province: str | None) -> str:
    """将非标省份写法（如「河北」「河北沧州孟村县」「陕西」）归一化为标准省级全称。"""
    text = (province or "").strip()
    if not text:
        return ""
    for prefix, canonical in _PROVINCE_RULES:
        if text == prefix or text.startswith(prefix):
            return canonical
    return text


def _region_for_province(province: str | None) -> str:
    value = _normalize_province(province)
    if any(item in value for item in ("新疆", "西藏", "青海", "甘肃", "宁夏", "陕西", "内蒙古")):
        return "西北"
    if any(item in value for item in ("北京", "天津", "河北", "山西", "山东")):
        return "华北"
    if any(item in value for item in ("辽宁", "吉林", "黑龙江")):
        return "东北"
    if any(item in value for item in ("上海", "江苏", "浙江", "安徽", "福建", "江西")):
        return "华东"
    if any(item in value for item in ("河南", "湖北", "湖南")):
        return "华中"
    if any(item in value for item in ("广东", "广西", "海南", "香港", "澳门", "台湾")):
        return "华南"
    if any(item in value for item in ("四川", "重庆", "贵州", "云南")):
        return "西南"
    return "其他"


class SiteCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    type: str = Field(pattern="^(wind|solar)$")
    capacity_kw: float = Field(gt=0, le=10_000_000)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    province: str = Field(default="", max_length=32)
    city: str = Field(default="", max_length=32)


@lru_cache(maxsize=1)
def _catalog_rows() -> tuple[dict[str, Any], ...]:
    if not CATALOG_PATH.exists():
        return ()
    with gzip.open(CATALOG_PATH, "rt", encoding="utf-8") as handle:
        raw = json.load(handle)
    rows = []
    for item in raw:
        name = item.get("name_local") or item.get("name") or "未命名站点"
        original = str(item.get("name") or "").lower()
        # 译名可能丢失海上标识，保留原始台账中明确标注的海陆信息。
        offshore = "offshore" in original
        rows.append({
            "id": item["id"], "name": name, "short_name": name[:18],
            "province": _normalize_province(item.get("province")), "city": item.get("city") or "",
            "district": item.get("district") or "", "type": item["type"],
            "latitude": item["latitude"], "longitude": item["longitude"],
            "capacity_kw": item["capacity_kw"], "source": item.get("source"),
            "owner_name": item.get("owner_name"), "is_catalog": True,
            **({"is_offshore": offshore} if item["type"] == "wind" and (offshore or "onshore" in original) else {}),
        })
    return tuple(rows)


@lru_cache(maxsize=1)
def _custom_rows() -> tuple[dict[str, Any], ...]:
    path = get_settings().data_dir / "site_stations.json"
    if not path.exists():
        return ()
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        from .stations import geocode as stations_geocode

        cleaned = []
        for item in items:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            prov = _normalize_province(row.get("province"))
            if not prov:
                try:
                    lat, lon = float(row.get("latitude")), float(row.get("longitude"))
                    prov = _normalize_province(stations_geocode.province_for_point(lon, lat))
                except (TypeError, ValueError):
                    prov = ""
            row["province"] = prov
            cleaned.append(row)
        return tuple(cleaned)
    except (OSError, ValueError, TypeError):
        return ()


@lru_cache(maxsize=1)
def _synced_rows() -> tuple[dict[str, Any], ...]:
    try:
        from .stations import store as stations_store
        rows = stations_store.list_operating_master_stations()
    except Exception:
        return ()
    cleaned = []
    for item in rows:
        row = dict(item)
        row["province"] = _normalize_province(row.get("province"))
        cleaned.append(row)
    return tuple(cleaned)


def reload_station_catalog() -> None:
    """增量场站入库或审核通过后热刷新全站目录与新能源态势缓存。"""
    _synced_rows.cache_clear()
    _custom_rows.cache_clear()
    _clear_station_directory_index()
    list_station_points.cache_clear()
    list_station_points_compact.cache_clear()
    _POWER_OUTLOOK_CACHE.clear()
    _OUTLOOK_DISK_MTIME.clear()
    try:
        from .grid.forecast import invalidate_grid_dispatch_cache

        invalidate_grid_dispatch_cache()
    except Exception:
        pass
    try:
        from .stations import dataset_export

        dataset_export.invalidate_cache()
    except Exception:
        pass


def _all_stations() -> list[dict[str, Any]]:
    by_id = {row["id"]: dict(row) for row in _catalog_rows()}
    for row in STATIONS:
        by_id[row["id"]] = dict(row, is_featured=True)
    for row in _synced_rows():
        # 若与基座/精选站点同 ID，保留原有标签并用高置信增量记录覆盖
        base = by_id.get(row["id"])
        by_id[row["id"]] = {**base, **row} if base else dict(row)
    for row in _custom_rows():
        by_id[row["id"]] = dict(row, is_custom=True)
    return list(by_id.values())


_DEFAULT_ALL_STATIONS = _all_stations


def grid_stations() -> list[dict[str, Any]]:
    """全国台账只采用有来源的在运项目。自建站与无来源的精选站仍可用于单站预测。"""
    return [
        row for row in _all_stations()
        if not row.get("is_custom") and not (row.get("is_featured") and not row.get("source"))
    ]


_STATION_DIR_CACHE: dict[str, Any] = {
    "synced": None,
    "custom": None,
    "index": None,
}


def _clear_station_directory_index() -> None:
    _STATION_DIR_CACHE.update({"synced": None, "custom": None, "index": None})


def _station_directory_index() -> dict[str, Any]:
    synced = _synced_rows()
    custom = _custom_rows()
    if (
        _STATION_DIR_CACHE["index"] is not None
        and _STATION_DIR_CACHE["synced"] is synced
        and _STATION_DIR_CACHE["custom"] is custom
    ):
        return _STATION_DIR_CACHE["index"]

    all_rows = _all_stations()
    counts = {
        "all": len(all_rows),
        "solar": sum(row["type"] == "solar" for row in all_rows),
        "wind": sum(row["type"] == "wind" for row in all_rows),
    }
    regions = sorted({row.get("province") for row in all_rows if row.get("province")})
    by_capacity = tuple(sorted(all_rows, key=lambda row: (-float(row.get("capacity_kw") or 0), row.get("name", ""))))
    by_name = tuple(sorted(all_rows, key=lambda row: (row.get("name", ""), row["id"])))
    haystack = {
        row["id"]: " ".join(str(row.get(key, "")) for key in ("name", "short_name", "province", "city", "district")).lower()
        for row in all_rows
    }
    index = {
        "counts": counts,
        "regions": regions,
        "by_capacity": by_capacity,
        "by_name": by_name,
        "haystack": haystack,
    }
    _STATION_DIR_CACHE.update({"synced": synced, "custom": custom, "index": index})
    return index


def list_stations(keyword: str = "", type_: str | None = None, province: str = "", sort: str = "capacity", limit: int = 60, offset: int = 0) -> dict[str, Any]:
    page_size = max(1, min(limit, 100))
    query = keyword.strip().lower()
    norm_province = _normalize_province(province)
    if _all_stations is _DEFAULT_ALL_STATIONS:
        _maybe_refresh_synced_catalog()
        idx = _station_directory_index()
        ordered = idx["by_name"] if sort == "name" else idx["by_capacity"]
        if not type_ and not norm_province and not query:
            page = list(ordered[offset:offset + page_size])
            total = len(ordered)
        else:
            haystack = idx["haystack"]
            filtered = [
                row for row in ordered
                if (not type_ or row["type"] == type_)
                and (not norm_province or row.get("province") == norm_province)
                and (not query or query in haystack.get(row["id"], ""))
            ]
            total = len(filtered)
            page = filtered[offset:offset + page_size]
        return {
            "stations": page,
            "total": total,
            "has_more": offset + len(page) < total,
            "counts": idx["counts"],
            "regions": idx["regions"],
        }

    all_rows = _all_stations()
    counts = {"all": len(all_rows), "solar": sum(row["type"] == "solar" for row in all_rows), "wind": sum(row["type"] == "wind" for row in all_rows)}
    filtered = [row for row in all_rows if (not type_ or row["type"] == type_) and (not norm_province or row.get("province") == norm_province) and (not query or query in " ".join(str(row.get(key, "")) for key in ("name", "short_name", "province", "city", "district")).lower())]
    if sort == "name":
        filtered.sort(key=lambda row: (row.get("name", ""), row["id"]))
    else:
        filtered.sort(key=lambda row: (-float(row.get("capacity_kw") or 0), row.get("name", "")))
    page = filtered[offset:offset + page_size]
    return {"stations": page, "total": len(filtered), "has_more": offset + len(page) < len(filtered), "counts": counts, "regions": sorted({row.get("province") for row in all_rows if row.get("province")})}


@lru_cache(maxsize=1)
def list_station_points() -> dict[str, Any]:
    """返回全量站点的轻量空间索引，供态势地图做密度聚合。"""
    rows = _all_stations()
    points = []
    for row in rows:
        try:
            latitude, longitude = float(row["latitude"]), float(row["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        points.append({
            "id": row["id"],
            "short_name": row.get("short_name") or row.get("name") or "未命名站点",
            "province": row.get("province") or "",
            "city": row.get("city") or "",
            "type": row.get("type") if row.get("type") in {"wind", "solar"} else "wind",
            "latitude": latitude,
            "longitude": longitude,
            "capacity_kw": float(row.get("capacity_kw") or 0),
        })
    return {"station_count": len(points), "stations": points}


@lru_cache(maxsize=1)
def list_station_points_compact() -> dict[str, Any]:
    """返回全量站点的紧凑元组+字典编码索引，显著缩减传输与前端 JSON 解析开销。"""
    base = list_station_points()
    provinces: list[str] = []
    prov_idx: dict[str, int] = {}
    cities: list[str] = []
    city_idx: dict[str, int] = {}
    rows: list[list[Any]] = []
    for st in base["stations"]:
        prov = st["province"]
        pi = prov_idx.get(prov)
        if pi is None:
            pi = len(provinces)
            prov_idx[prov] = pi
            provinces.append(prov)
        city = st["city"]
        ci = city_idx.get(city)
        if ci is None:
            ci = len(cities)
            city_idx[city] = ci
            cities.append(city)
        cap_kw = round(float(st["capacity_kw"] or 0.0), 1)
        if cap_kw.is_integer():
            cap_kw = int(cap_kw)
        rows.append([
            st["id"],
            st["short_name"],
            pi,
            ci,
            0 if st["type"] == "wind" else 1,
            round(float(st["latitude"]), 4),
            round(float(st["longitude"]), 4),
            cap_kw,
        ])
    return {
        "format": "compact",
        "station_count": len(rows),
        "schema": ["id", "short_name", "province_idx", "city_idx", "type_code", "latitude", "longitude", "capacity_kw"],
        "provinces": provinces,
        "cities": cities,
        "rows": rows,
    }


_CUSTOM_WRITE_LOCK = threading.Lock()
_MAX_CUSTOM_STATIONS = 500
_LAST_STATIONS_DB_STAMP: tuple[Any, ...] | None = None


def _stations_db_stamp() -> tuple[Any, ...]:
    """返回集中式+分布式台账内容版本戳，屏蔽 sync_logs / llm_usage_daily / geocode_cache 等无关写库。"""
    try:
        from .stations import store as stations_store

        return stations_store.catalog_stamp()
    except OSError:
        return ()


def _maybe_refresh_synced_catalog() -> bool:
    """仅当 stations_master/分布式台账实际变更时轻量刷新站点目录缓存，绝不因日志写入或 404 请求清空缓存。"""
    global _LAST_STATIONS_DB_STAMP
    stamp = _stations_db_stamp()
    if stamp == _LAST_STATIONS_DB_STAMP:
        return False
    _LAST_STATIONS_DB_STAMP = stamp
    _synced_rows.cache_clear()
    _clear_station_directory_index()
    list_station_points.cache_clear()
    list_station_points_compact.cache_clear()
    return True


def _station(station_id: str) -> dict[str, Any]:
    for item in _all_stations():
        if item["id"] == station_id:
            return item
    # 仅在 stations.sqlite 磁盘实际发生变化时轻量重载一次站点目录，杜绝不存在的 station_id 击穿全站缓存
    if _maybe_refresh_synced_catalog():
        for item in _all_stations():
            if item["id"] == station_id:
                return item
    raise ValueError("站点不存在")


def create_station(payload: SiteCreate) -> dict[str, Any]:
    import tempfile

    row = payload.model_dump()
    prov = _normalize_province(row.get("province"))
    if not prov:
        from .stations import geocode as stations_geocode

        prov = _normalize_province(stations_geocode.province_for_point(float(payload.longitude), float(payload.latitude)))
    row["province"] = prov
    row.update({"id": f"custom-{uuid4().hex[:12]}", "short_name": payload.name[:18], "is_custom": True})
    path = get_settings().data_dir / "site_stations.json"
    with _CUSTOM_WRITE_LOCK:
        _custom_rows.cache_clear()
        rows = [dict(item) for item in _custom_rows()]
        if len(rows) >= _MAX_CUSTOM_STATIONS:
            raise ValueError(f"自定义场站数量已达上限（{_MAX_CUSTOM_STATIONS} 个）")
        rows.append(row)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".site_stations.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(rows, ensure_ascii=False, indent=2))
            tmp_path.replace(path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        _custom_rows.cache_clear()
        _clear_station_directory_index()
        list_station_points.cache_clear()
        list_station_points_compact.cache_clear()
        _POWER_OUTLOOK_CACHE.clear()
        _OUTLOOK_DISK_MTIME.clear()
    return row


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    text = value.replace(" ", "T")
    if text.endswith("Z") or "+" in text[10:] or "-" in text[10:]:
        return text
    return text + "+08:00"


def _satellite_latest(raw: dict[str, Any]) -> dict[str, Any]:
    block = raw.get("hourly") or {}
    times, ghi = block.get("time") or [], block.get("shortwave_radiation") or []
    direct, diffuse = block.get("direct_radiation") or [], block.get("diffuse_radiation") or []
    series, latest = [], None
    for i, value_time in enumerate(times):
        value = ghi[i] if i < len(ghi) else None
        item = {"time": value_time.replace(" ", "T") + "Z", "ghi_w_m2": value, "direct_w_m2": direct[i] if i < len(direct) else None, "diffuse_w_m2": diffuse[i] if i < len(diffuse) else None}
        if value is not None:
            series.append(item)
            latest = item
    if latest is None:
        return {"status": "unavailable", "source": "JAXA / P-Tree 葵花卫星", "series": series}
    return {"status": "ok", "source": "JAXA / P-Tree 葵花卫星", "observed_at": latest["time"], "ghi_w_m2": latest["ghi_w_m2"], "direct_w_m2": latest["direct_w_m2"], "diffuse_w_m2": latest["diffuse_w_m2"], "series": series}


async def forecast(station_id: str, model: str = "gfs", include_satellite: bool = False) -> dict[str, Any]:
    station, params, settings = _station(station_id), MODEL_PARAMS.get(model), get_settings()
    if not params:
        raise ValueError("不支持的预报模型")
    cache_key = (station_id, model, include_satellite)
    cached = _FORECAST_CACHE.get(cache_key)
    now_mono = time.monotonic()
    if cached and now_mono - cached[0] < _FORECAST_CACHE_TTL:
        _FORECAST_CACHE.move_to_end(cache_key)
        return cached[1]
    query = {
        "latitude": station["latitude"],
        "longitude": station["longitude"],
        "models": params["models"],
        "past_days": 7,
        "forecast_days": 7,
        "wind_speed_unit": "ms",
        "timezone": "Asia/Shanghai",
        "current": "temperature_2m,relative_humidity_2m,wind_speed_100m,wind_speed_10m,wind_direction_10m,cloud_cover,precipitation,shortwave_radiation,surface_pressure",
        "hourly": "temperature_2m,relative_humidity_2m,wind_speed_100m,wind_speed_10m,wind_direction_10m,cloud_cover,precipitation,shortwave_radiation,surface_pressure",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,sunrise,sunset",
    }
    satellite_base = None
    satellite_query = None
    if include_satellite and station["type"] == "solar":
        satellite_base = settings.open_meteo_satellite_base_url or settings.open_meteo_base_url.replace("/forecast", "/archive")
        now = datetime.now(timezone.utc)
        satellite_query = {"latitude": station["latitude"], "longitude": station["longitude"], "hourly": "shortwave_radiation,direct_radiation,diffuse_radiation", "temporal_resolution": "native", "models": settings.open_meteo_satellite_model, "timezone": "UTC", "start_date": (now - timedelta(days=1)).date().isoformat(), "end_date": now.date().isoformat()}
    client = _http_client()
    response = await client.get(settings.open_meteo_base_url, params=query, timeout=18)
    satellite_response = await client.get(satellite_base, params=satellite_query, timeout=18) if satellite_base else None
    if response.status_code >= 400:
        raise RuntimeError(f"自部署 Open-Meteo 返回 {response.status_code}")
    raw = response.json()
    elevation_m = float(raw.get("elevation") or 0.0)
    hourly_raw = raw.get("hourly") or {}
    arrays = {
        key: hourly_raw.get(key) or []
        for key in ("wind_speed_100m", "wind_speed_10m", "wind_direction_10m", "cloud_cover", "shortwave_radiation", "temperature_2m", "relative_humidity_2m", "precipitation", "surface_pressure")
    }
    raw_times = list(hourly_raw.get("time") or [])
    n_h = len(raw_times)
    iso_times = [_iso(t) for t in raw_times]
    cap_kw = float(station.get("capacity_kw") or 0.0)
    lat_f = float(station.get("latitude") or 35.0)
    lon_f = float(station.get("longitude") or 105.0)
    is_offshore = _is_offshore_wind(station)
    node_id = assign_station_to_node(station)
    w_micro = 1.0 if is_offshore else _NODE_WIND_MICROSCALE.get(node_id, 1.0)
    w_eff = _PHYS_CAL.wind_fleet_eff_offshore if is_offshore else _PHYS_CAL.wind_fleet_eff_onshore

    def _to_arr(vals: list[Any], default_v: float) -> tuple[np.ndarray, list[bool]]:
        present = [i < len(vals) and vals[i] is not None for i in range(n_h)]
        arr = np.array([float(vals[i]) if present[i] else default_v for i in range(n_h)], dtype=float)
        return arr, present

    t2m_arr, _ = _to_arr(arrays["temperature_2m"], 15.0)
    w10_arr, w10_ok = _to_arr(arrays["wind_speed_10m"], 0.0)
    w100_arr, w100_ok = _to_arr(arrays["wind_speed_100m"], 0.0)
    sp_arr, sp_ok = _to_arr(arrays["surface_pressure"], 1013.25)
    ghi_arr, ghi_ok = _to_arr(arrays["shortwave_radiation"], 0.0)

    if n_h > 0:
        if station["type"] == "solar":
            cf_arr = solar_cf_poa_vec(
                ghi_arr,
                [t or "" for t in iso_times],
                lat_f,
                lon_f,
                temperature_c=t2m_arr,
                wind_10m_ms=w10_arr,
                is_distributed=False,
                dc_ac_ratio=_PHYS_CAL.solar_dc_ac_cent,
                system_pr=_PHYS_CAL.solar_pr_cent,
            )
            hourly_powers = [round(cap_kw * float(cf_arr[i]), 1) if ghi_ok[i] else None for i in range(n_h)]
        else:
            has_w100 = any(w100_ok)
            cf_arr = wind_cf_100m_vec(
                w100_arr if has_w100 else None,
                w10_arr,
                temperature_c=t2m_arr,
                surface_pressure_hpa=sp_arr if any(sp_ok) else None,
                elevation_m=elevation_m,
                is_offshore=is_offshore,
                fleet_efficiency=w_eff,
                wind_speed_scale=w_micro,
            )
            hourly_powers = [
                round(cap_kw * float(cf_arr[i]), 1) if (w100_ok[i] if has_w100 else w10_ok[i]) else None
                for i in range(n_h)
            ]
    else:
        hourly_powers = []

    hourly = []
    for i in range(n_h):
        wind = arrays["wind_speed_10m"][i] if i < len(arrays["wind_speed_10m"]) else None
        radiation = arrays["shortwave_radiation"][i] if i < len(arrays["shortwave_radiation"]) else None
        cloud = arrays["cloud_cover"][i] if i < len(arrays["cloud_cover"]) else None
        hourly.append({
            "time": iso_times[i],
            "temperature": arrays["temperature_2m"][i] if i < len(arrays["temperature_2m"]) else None,
            "humidity": arrays["relative_humidity_2m"][i] if i < len(arrays["relative_humidity_2m"]) else None,
            "wind_speed": wind,
            "wind_speed_100m": arrays["wind_speed_100m"][i] if i < len(arrays["wind_speed_100m"]) else None,
            "wind_direction": arrays["wind_direction_10m"][i] if i < len(arrays["wind_direction_10m"]) else None,
            "cloud_cover": cloud,
            "precipitation": arrays["precipitation"][i] if i < len(arrays["precipitation"]) else None,
            "radiation": radiation,
            "power_kw": hourly_powers[i],
        })
    daily_raw, days = raw.get("daily") or {}, []
    for i, day in enumerate(daily_raw.get("time") or []):
        chunk, powers = hourly[i * 24:i * 24 + 24], []
        powers = [row["power_kw"] for row in chunk if row["power_kw"] is not None]
        def daily(key: str):
            values = daily_raw.get(key) or []
            return values[i] if i < len(values) else None
        days.append({"date": day, "temperature_max": daily("temperature_2m_max"), "temperature_min": daily("temperature_2m_min"), "precipitation": daily("precipitation_sum"), "wind_speed_max": daily("wind_speed_10m_max"), "sunrise": _iso(daily("sunrise")), "sunset": _iso(daily("sunset")), "power_peak_kw": round(max(powers), 1) if powers else None, "energy_kwh": round(sum(powers), 1) if powers else None})
    current, satellite_raw = raw.get("current") or {}, satellite_response.json() if satellite_response and satellite_response.is_success else None
    cur_iso = _iso(current.get("time"))
    if station["type"] == "solar":
        cur_cf = solar_cf_poa(
            current.get("shortwave_radiation"),
            cur_iso or datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="minutes"),
            lat_f,
            lon_f,
            temperature_c=current.get("temperature_2m"),
            wind_10m_ms=current.get("wind_speed_10m"),
            is_distributed=False,
            dc_ac_ratio=_PHYS_CAL.solar_dc_ac_cent,
            system_pr=_PHYS_CAL.solar_pr_cent,
        )
    else:
        cur_cf = wind_cf_100m(
            current.get("wind_speed_100m"),
            current.get("wind_speed_10m"),
            temperature_c=current.get("temperature_2m"),
            surface_pressure_hpa=current.get("surface_pressure"),
            elevation_m=elevation_m,
            is_offshore=is_offshore,
            fleet_efficiency=w_eff,
            wind_speed_scale=w_micro,
        )
    cur_power_kw = None if cur_cf is None else round(cap_kw * cur_cf, 1)
    today_str = (current.get("time") or "")[:10] or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    today_index = next((idx for idx, d in enumerate(days) if d["date"] == today_str), max(0, len(days) - 7))
    result = {"station": station, "model": model, "model_name": params["name"], "source": "Open-Meteo 自部署服务", "physics_engine": _PHYSICS_ENGINE_VERSION, "timezone": raw.get("timezone", "Asia/Shanghai"), "updated_at": datetime.now(timezone.utc).isoformat(), "today_index": today_index, "current": {"time": cur_iso, "temperature": current.get("temperature_2m"), "humidity": current.get("relative_humidity_2m"), "wind_speed": current.get("wind_speed_10m"), "wind_speed_100m": current.get("wind_speed_100m"), "wind_direction": current.get("wind_direction_10m"), "cloud_cover": current.get("cloud_cover"), "precipitation": current.get("precipitation"), "radiation": current.get("shortwave_radiation"), "power_kw": cur_power_kw}, "satellite": _satellite_latest(satellite_raw) if satellite_raw else {"status": "unavailable", "source": "JAXA / P-Tree 葵花卫星", "series": []}, "hourly": hourly, "days": days}
    _FORECAST_CACHE[cache_key] = (time.monotonic(), result)
    _FORECAST_CACHE.move_to_end(cache_key)
    while len(_FORECAST_CACHE) > _FORECAST_CACHE_MAX:
        _FORECAST_CACHE.popitem(last=False)
    return result


async def satellite_radiation(station_id: str) -> dict[str, Any]:
    station = _station(station_id)
    if station["type"] != "solar":
        return {"status": "not_applicable", "source": "JAXA / P-Tree 葵花卫星", "series": []}
    cached = _SATELLITE_CACHE.get(station_id)
    if cached and time.monotonic() - cached[0] < 300:
        _SATELLITE_CACHE.move_to_end(station_id)
        return cached[1]
    settings = get_settings()
    base = settings.open_meteo_satellite_base_url or settings.open_meteo_base_url.replace("/forecast", "/archive")
    now = datetime.now(timezone.utc)
    query = {"latitude": station["latitude"], "longitude": station["longitude"], "hourly": "shortwave_radiation,direct_radiation,diffuse_radiation", "temporal_resolution": "native", "models": settings.open_meteo_satellite_model, "timezone": "UTC", "start_date": (now - timedelta(days=1)).date().isoformat(), "end_date": now.date().isoformat()}
    response = await _http_client().get(base, params=query, timeout=18)
    if response.status_code >= 400:
        raise RuntimeError(f"自部署 Open-Meteo 卫星接口返回 {response.status_code}")
    result = _satellite_latest(response.json())
    _SATELLITE_CACHE[station_id] = (time.monotonic(), result)
    _SATELLITE_CACHE.move_to_end(station_id)
    while len(_SATELLITE_CACHE) > _FORECAST_CACHE_MAX:
        _SATELLITE_CACHE.popitem(last=False)
    return result


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _ensemble(values: list[float], capacity_kw: float) -> tuple[float, float, float, int]:
    """把四个模型的功率结果压成区间、中心值和一致性分数。"""
    if not values:
        raise ValueError("无法计算空的功率集合")
    ordered = sorted(values)
    low, high, center = ordered[0], ordered[-1], _median(ordered)
    spread = (high - low) / max(capacity_kw, 1.0)
    confidence = int(round(max(38.0, min(99.0, 98.0 - spread * 180.0))))
    return round(low, 1), round(center, 1), round(high, 1), confidence


def _snap_grid_cell(lat: float, lon: float, step: float = _WEATHER_GRID_STEP_DEG) -> tuple[str, float, float]:
    """将任意经纬度贴合至模式原生 0.25° 格心，使同格点内场站/区县共享一次气象读取、零精度损失。"""
    inv = 1.0 / step
    glat = round(round(lat * inv) / inv, 4)
    glon = round(round(lon * inv) / inv, 4)
    return f"{glat:.4f},{glon:.4f}", glat, glon


async def _fetch_weather_chunk(
    chunk: list[dict[str, Any]],
    model: str,
    hours: int,
    now_prefix: str,
    semaphore: asyncio.Semaphore,
) -> dict[str, dict[str, list[Any]]]:
    settings = get_settings()
    params = {
        "latitude": ",".join(f"{item['latitude']:.4f}" for item in chunk),
        "longitude": ",".join(f"{item['longitude']:.4f}" for item in chunk),
        "models": MODEL_PARAMS[model]["models"],
        "forecast_days": max(2, math.ceil((hours + 25) / 24)),
        "wind_speed_unit": "ms",
        "timezone": "Asia/Shanghai",
        "hourly": "wind_speed_100m,wind_speed_10m,shortwave_radiation,temperature_2m,surface_pressure,cloud_cover",
    }
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            async with semaphore:
                response = await _http_client().get(settings.open_meteo_base_url, params=params, timeout=45)
            if response.status_code >= 400:
                raise RuntimeError(f"{model.upper()} 全量区域天气返回 {response.status_code}")
            raw = response.json()
            payloads = raw if isinstance(raw, list) else [raw]
            if len(payloads) != len(chunk):
                raise RuntimeError(f"{model.upper()} 全量区域天气返回数量异常")
            part: dict[str, dict[str, Any]] = {}
            for bucket, payload in zip(chunk, payloads):
                hourly = payload.get("hourly") or {}
                raw_times = list(hourly.get("time") or [])
                start_idx = next((idx for idx, t in enumerate(raw_times) if str(t).replace(" ", "T")[:16] >= now_prefix), 0)
                if len(raw_times) - start_idx < hours:
                    start_idx = max(0, len(raw_times) - hours)
                end_idx = start_idx + hours
                key = str(bucket.get("key") or bucket["province"])
                part[key] = {
                    "elevation": float(payload.get("elevation") or 0.0),
                    "time": [_iso(str(t)) for t in raw_times[start_idx:end_idx]],
                    **{
                        field: list(hourly.get(field) or [])[start_idx:end_idx]
                        for field in (
                            "wind_speed_100m",
                            "wind_speed_10m",
                            "shortwave_radiation",
                            "temperature_2m",
                            "surface_pressure",
                            "cloud_cover",
                        )
                    },
                }
            return part
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                await asyncio.sleep(0.25)
    raise last_err or RuntimeError(f"{model.upper()} 格点天气拉取失败")


async def _batch_model_weather(
    buckets: list[dict[str, Any]],
    model: str,
    hours: int,
    *,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[str, dict[str, list[Any]]]:
    """分片并发批量请求 Open-Meteo 气象格点数据（兼容省级桶与场站/县级 0.25° 细网格），从当前北京时间整点向后切片。"""
    if not buckets:
        return {}
    now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
    now_prefix = now_cst.strftime("%Y-%m-%dT%H:00")
    sem = semaphore or asyncio.Semaphore(_WEATHER_MAX_CONCURRENCY)

    if len(buckets) <= _WEATHER_CHUNK_SIZE:
        return await _fetch_weather_chunk(buckets, model, hours, now_prefix, sem)

    chunks = [buckets[i : i + _WEATHER_CHUNK_SIZE] for i in range(0, len(buckets), _WEATHER_CHUNK_SIZE)]
    parts = await asyncio.gather(
        *(_fetch_weather_chunk(ch, model, hours, now_prefix, sem) for ch in chunks),
        return_exceptions=True,
    )
    merged: dict[str, dict[str, list[Any]]] = {}
    failed = 0
    first_err: Exception | None = None
    for part in parts:
        if isinstance(part, Exception):
            failed += 1
            if first_err is None:
                first_err = part
        else:
            merged.update(part)
    if not merged or len(merged) < len(buckets) * 0.7:
        raise first_err or RuntimeError(f"{model.upper()} 细网格天气分片失败 ({failed}/{len(chunks)})")
    return merged


_POWER_OUTLOOK_INFLIGHT: dict[tuple[int, str], asyncio.Task[dict[str, Any]]] = {}
_POWER_OUTLOOK_SOFT_TTL = 900.0
_POWER_OUTLOOK_HARD_TTL = 3600.0
_POWER_OUTLOOK_DISK_MAX_AGE = 21600.0  # 磁盘冷启动快照最长复用 6 小时，加载后立刻静默刷新


def _outlook_disk_path(hours: int) -> Path:
    return get_settings().data_dir / f"power_outlook_grid_{hours}h.json"


def _save_outlook_disk_cache(
    hours: int,
    result: dict[str, Any],
    county_forecasts: dict[str, dict[str, Any]],
) -> None:
    try:
        path = _outlook_disk_path(hours)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "saved_at": time.time(),
                    "physics_engine": _PHYSICS_ENGINE_VERSION,
                    "catalog_count": len(_all_stations()),
                    "result": result,
                    "county_forecasts": county_forecasts,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


def _load_outlook_disk_cache(hours: int) -> tuple[dict[str, Any], dict[str, dict[str, Any]]] | None:
    path = _outlook_disk_path(hours)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("physics_engine") != _PHYSICS_ENGINE_VERSION:
            return None
        saved_at = float(raw.get("saved_at") or 0.0)
        if time.time() - saved_at > _POWER_OUTLOOK_DISK_MAX_AGE:
            return None
        cached_cnt = int(raw.get("catalog_count") or 0)
        cur_cnt = len(_all_stations())
        if cached_cnt <= 0 or abs(cached_cnt - cur_cnt) > 200:
            return None
        res = raw.get("result")
        cfc = raw.get("county_forecasts") or {}
        if isinstance(res, dict) and isinstance(res.get("totals"), dict):
            return res, cfc
    except (OSError, ValueError, TypeError):
        return None
    return None


def _outlook_disk_mtime(hours: int) -> int | None:
    try:
        return _outlook_disk_path(hours).stat().st_mtime_ns
    except OSError:
        return None


def _should_run_outlook_bg_refresh() -> bool:
    """web 角色由独立 worker 容器定时刷新落盘，避免在 Web 容器内重复抓取 4,500+ 格点。"""
    from .runtime import normalized_role

    return normalized_role(get_settings().role) != "web"


def cached_county_forecasts(hours: int = 24) -> dict[str, dict[str, Any]]:
    """返回最近一次逐县计算缓存的 2,846 县分布式实时出力与 24h 峰值，供县级下钻 API 直接关联。"""
    disk_mtime = _outlook_disk_mtime(hours)
    if disk_mtime is not None and disk_mtime != _OUTLOOK_DISK_MTIME.get(hours):
        disk = _load_outlook_disk_cache(hours)
        _OUTLOOK_DISK_MTIME[hours] = disk_mtime
        if disk:
            res, cfc = disk
            disk_age = max(0.0, time.time() - disk_mtime / 1e9)
            cache_ts = (
                time.monotonic() - disk_age
                if not _should_run_outlook_bg_refresh()
                else (time.monotonic() - _POWER_OUTLOOK_SOFT_TTL - 1.0)
            )
            _POWER_OUTLOOK_CACHE[(hours, "full-catalog")] = (cache_ts, res)
            if cfc:
                _COUNTY_FORECAST_CACHE[hours] = (time.monotonic(), cfc)
                return cfc
    entry = _COUNTY_FORECAST_CACHE.get(hours)
    if entry and entry[1]:
        return entry[1]
    disk = _load_outlook_disk_cache(hours)
    _OUTLOOK_DISK_MTIME[hours] = disk_mtime
    if disk and disk[1]:
        _COUNTY_FORECAST_CACHE[hours] = (time.monotonic(), disk[1])
        return disk[1]
    return {}


async def _compute_power_outlook(hours: int) -> dict[str, Any]:
    """执行全国高精度四模型功率集合预测：
    - 集中式场站（≥5MW 全量目录）：严格按每座场站自身经纬度落入 0.25° 模式原生格点逐站算出力再汇总；
    - 独立分布式光伏（2,846 县）：按各县级行政中心 WGS-84 坐标落入 0.25° 格点逐县算出力再汇总；
    两者共享统一去重格点池，严格分口径隔离，绝不混入集中式场站台账。
    """
    cache_key = (hours, "full-catalog")
    rows = _all_stations()
    from .stations import distributed_pv as dpv_mod

    dpv_overview = dpv_mod.get_overview()
    dpv_counties = dpv_mod.all_counties_for_forecast()
    dpv_named_projects = dpv_mod.all_named_projects_for_forecast()

    # 1. 统一构建 0.25° 原生气象格点池：
    #    - 集中式场站按自身坐标映射至 (province, cell_key)
    #    - 有名有坐标的工商业/屋顶分布式光伏按自身精确经纬度映射至 cell_key
    #    - 2,846 县剩余散户与未有名分布式按县中心坐标映射至 cell_key（严格扣减县内有名项目装机，绝不重算）
    unified_cells: dict[str, dict[str, Any]] = {}
    centralized_cell_keys: set[str] = set()
    county_cell_keys: set[str] = set()

    province_meta: dict[str, dict[str, Any]] = {}
    # (cell_key, province, node_id) -> [wind_onshore_kw, wind_offshore_kw, solar_kw]
    cent_by_cell_prov_node: dict[tuple[str, str, str], list[float]] = {}
    for row in rows:
        prov = row.get("province") or "未标注"
        reg = _region_for_province(prov)
        cap = float(row.get("capacity_kw") or 0.0)
        pm = province_meta.setdefault(
            prov,
            {
                "province": prov,
                "region": reg,
                "station_count": 0,
                "capacity_kw": 0.0,
                "wind_capacity_kw": 0.0,
                "solar_capacity_kw": 0.0,
            },
        )
        pm["station_count"] += 1
        pm["capacity_kw"] += cap
        stype = row.get("type", "wind")
        if stype == "solar":
            pm["solar_capacity_kw"] += cap
        else:
            pm["wind_capacity_kw"] += cap

        if cap <= 0:
            continue
        try:
            lat = float(row["latitude"])
            lon = float(row["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (15.0 <= lat <= 56.0 and 70.0 <= lon <= 138.0):
            continue
        cell_key, glat, glon = _snap_grid_cell(lat, lon)
        centralized_cell_keys.add(cell_key)
        if cell_key not in unified_cells:
            unified_cells[cell_key] = {"key": cell_key, "province": prov, "latitude": glat, "longitude": glon}
        nid = assign_station_to_node(row)
        triple = cent_by_cell_prov_node.setdefault((cell_key, prov, nid), [0.0, 0.0, 0.0])
        if stype == "solar":
            triple[2] += cap
        elif _is_offshore_wind(row):
            triple[1] += cap
        else:
            triple[0] += cap

    cell_to_cent_entries: dict[str, list[tuple[str, str, str, float, float, float]]] = {}
    for (cell_key, prov, nid), (w_on_kw, w_off_kw, s_kw) in cent_by_cell_prov_node.items():
        cell_to_cent_entries.setdefault(cell_key, []).append(
            (prov, _region_for_province(prov), nid, w_on_kw, w_off_kw, s_kw)
        )

    # 独立分布式光伏挂载（由 physics.solar_cf_poa_vec(is_distributed=True) 内生体现屋顶倾角 8–22° 与 PR=0.64 物理折减，无需人工 0.92 系数）：
    # 先按县整理有名有坐标项目，按精确坐标挂载至对应格点；县中心仅挂载扣减后的残差装机，严格守恒绝不重复计算
    named_by_adcode: dict[str, list[dict[str, Any]]] = {}
    for proj in dpv_named_projects:
        ac = str(proj.get("adcode") or "").strip()
        if ac:
            named_by_adcode.setdefault(ac, []).append(proj)

    # (cell_key, adcode) 聚合减少内层循环开销：cell_key -> list[(adcode, prov, reg, cap_kw, glat, glon)]
    cell_adcode_eff: dict[tuple[str, str], list[Any]] = {}
    county_grid_coord: dict[str, tuple[float, float]] = {}

    def _add_dpv_mount(adcode: str, prov: str, reg: str, lat: float, lon: float, cap_kw: float, is_center: bool = False) -> None:
        if cap_kw <= 0.0 or not (15.0 <= lat <= 56.0 and 70.0 <= lon <= 138.0):
            return
        cell_key, glat, glon = _snap_grid_cell(lat, lon)
        county_cell_keys.add(cell_key)
        if cell_key not in unified_cells:
            unified_cells[cell_key] = {
                "key": cell_key,
                "province": prov,
                "latitude": glat,
                "longitude": glon,
            }
        if is_center or adcode not in county_grid_coord:
            county_grid_coord[adcode] = (glat, glon)
        k = (cell_key, adcode)
        slot = cell_adcode_eff.get(k)
        if slot is None:
            cell_adcode_eff[k] = [adcode, prov, reg, cap_kw, glat, glon]
        else:
            slot[3] += cap_kw

    for county in dpv_counties:
        adcode = county["adcode"]
        prov = county["province"]
        reg = county["region"]
        total_kw = float(county["distributed_kw"])
        if total_kw <= 0.0:
            continue
        projs = named_by_adcode.get(adcode) or []
        sum_proj_kw = sum(float(p.get("capacity_kw") or 0.0) for p in projs)
        # 若县内有名项目总和超出该县总装机（极少数历史口径差），按比例压平到 total_kw，确保绝不超算
        proj_scale = min(1.0, total_kw / sum_proj_kw) if sum_proj_kw > 0.0 else 0.0
        mounted_exact_kw = 0.0
        for p in projs:
            p_kw = float(p.get("capacity_kw") or 0.0) * proj_scale
            if p_kw <= 0.0:
                continue
            try:
                plat, plon = float(p["latitude"]), float(p["longitude"])
            except (KeyError, TypeError, ValueError):
                continue
            _add_dpv_mount(adcode, prov, reg, plat, plon, p_kw, is_center=False)
            mounted_exact_kw += p_kw

        residual_kw = max(0.0, total_kw - mounted_exact_kw)
        if residual_kw > 0.0:
            _add_dpv_mount(
                adcode,
                prov,
                reg,
                float(county["latitude"]),
                float(county["longitude"]),
                residual_kw,
                is_center=True,
            )

    cell_to_counties: dict[str, list[tuple[str, str, str, float, float, float]]] = {}
    for (cell_key, _adcode), slot in cell_adcode_eff.items():
        cell_to_counties.setdefault(cell_key, []).append(
            (slot[0], slot[1], slot[2], float(slot[3]), float(slot[4]), float(slot[5]))
        )

    # 2. 一次性并发拉取四模型合并格点池天气（共享并发上限避免打满本机 Open-Meteo）
    t_fetch_start = time.perf_counter()
    grid_buckets = list(unified_cells.values())
    model_ids = tuple(MODEL_PARAMS)
    shared_sem = asyncio.Semaphore(_WEATHER_MAX_CONCURRENCY)
    reads = await asyncio.gather(
        *(_batch_model_weather(grid_buckets, model, hours, semaphore=shared_sem) for model in model_ids),
        return_exceptions=True,
    )
    fetch_elapsed_ms = int(round((time.perf_counter() - t_fetch_start) * 1000))

    weather_by_model: dict[str, dict[str, dict[str, Any]]] = {}
    errors: list[str] = []
    for model, result in zip(model_ids, reads):
        if isinstance(result, Exception):
            errors.append(f"{MODEL_PARAMS[model]['name']}：{result}")
        else:
            weather_by_model[model] = result

    # 3. 逐格点、逐站坐标、逐县中心按统一物理引擎（100m风电+空气密度+POA光伏）计算四模型逐小时功率并向上聚合
    all_times_set: set[str] = set()
    region_model_series: dict[str, dict[str, dict[str, float]]] = {
        region: {model: {} for model in weather_by_model} for region in REGION_ORDER
    }
    province_model_series: dict[str, dict[str, dict[str, list[float]]]] = {
        prov: {model: {} for model in weather_by_model} for prov in province_meta
    }
    dist_region_model_series: dict[str, dict[str, dict[str, float]]] = {
        region: {model: {} for model in weather_by_model} for region in REGION_ORDER
    }
    dist_province_model_series: dict[str, dict[str, dict[str, float]]] = {
        item["province"]: {model: {} for model in weather_by_model} for item in (dpv_overview.get("provinces") or [])
    }
    # 逐县四模型当前出力与 24h 峰值追踪（按模型累加跨格点精确场站与县中心残差，再对四模型取中位数）
    county_model_curr: dict[str, dict[str, float]] = {}
    county_model_peak: dict[str, dict[str, float]] = {}

    def _clean_arr(vals: Any, n_len: int, default_v: float) -> tuple[np.ndarray, bool]:
        if not isinstance(vals, list) or not vals:
            return np.full(n_len, default_v, dtype=float), False
        has_any = False
        out_v = np.full(n_len, default_v, dtype=float)
        lim = min(len(vals), n_len)
        for idx_i in range(lim):
            v = vals[idx_i]
            if v is not None:
                try:
                    fv = float(v)
                    if math.isfinite(fv):
                        out_v[idx_i] = fv
                        has_any = True
                except (TypeError, ValueError):
                    pass
        return out_v, has_any

    for model, cell_weather_map in weather_by_model.items():
        reg_m = {r: region_model_series[r][model] for r in REGION_ORDER}
        prov_m = {p: province_model_series[p][model] for p in province_meta}
        dreg_m = {r: dist_region_model_series[r][model] for r in REGION_ORDER}
        dprov_m = {p: dist_province_model_series[p][model] for p in dist_province_model_series}

        for cell_key, weather in cell_weather_map.items():
            times = (weather.get("time") or [])[:hours]
            if not times:
                continue
            if len(all_times_set) < hours:
                all_times_set.update(times)
            n_t = len(times)
            cell_info = unified_cells.get(cell_key)
            glat = float(cell_info["latitude"]) if cell_info else 35.0
            glon = float(cell_info["longitude"]) if cell_info else 105.0
            elev_m = float(weather.get("elevation") or 0.0)

            w100_arr, has_w100 = _clean_arr(weather.get("wind_speed_100m"), n_t, 0.0)
            w10_arr, _ = _clean_arr(weather.get("wind_speed_10m"), n_t, 0.0)
            ghi_arr, _ = _clean_arr(weather.get("shortwave_radiation"), n_t, 0.0)
            t2m_arr, _ = _clean_arr(weather.get("temperature_2m"), n_t, 15.0)
            sp_arr, has_sp = _clean_arr(weather.get("surface_pressure"), n_t, 1013.25)

            cent_entries = cell_to_cent_entries.get(cell_key)
            if cent_entries:
                need_solar = any(s_kw > 0.0 for _, _, _, _, _, s_kw in cent_entries)
                need_offshore = any(w_off_kw > 0.0 for _, _, _, _, w_off_kw, _ in cent_entries)
                s_cfs = (
                    solar_cf_poa_vec(
                        ghi_arr,
                        times,
                        glat,
                        glon,
                        temperature_c=t2m_arr,
                        wind_10m_ms=w10_arr,
                        is_distributed=False,
                        dc_ac_ratio=_PHYS_CAL.solar_dc_ac_cent,
                        system_pr=_PHYS_CAL.solar_pr_cent,
                    ).tolist()
                    if need_solar
                    else None
                )
                w_off_cfs = (
                    wind_cf_100m_vec(
                        w100_arr if has_w100 else None,
                        w10_arr,
                        temperature_c=t2m_arr,
                        surface_pressure_hpa=sp_arr if has_sp else None,
                        elevation_m=elev_m,
                        is_offshore=True,
                        fleet_efficiency=_PHYS_CAL.wind_fleet_eff_offshore,
                        wind_speed_scale=1.0,
                    ).tolist()
                    if need_offshore
                    else None
                )
                w_on_cache: dict[float, list[float]] = {}
                for prov, reg, nid, w_on_kw, w_off_kw, s_kw in cent_entries:
                    w_on_cfs = None
                    if w_on_kw > 0.0:
                        m_scale = _NODE_WIND_MICROSCALE.get(nid, 1.0)
                        w_on_cfs = w_on_cache.get(m_scale)
                        if w_on_cfs is None:
                            w_on_cfs = wind_cf_100m_vec(
                                w100_arr if has_w100 else None,
                                w10_arr,
                                temperature_c=t2m_arr,
                                surface_pressure_hpa=sp_arr if has_sp else None,
                                elevation_m=elev_m,
                                is_offshore=False,
                                fleet_efficiency=_PHYS_CAL.wind_fleet_eff_onshore,
                                wind_speed_scale=m_scale,
                            ).tolist()
                            w_on_cache[m_scale] = w_on_cfs
                    rm_dict = reg_m[reg]
                    pm_dict = prov_m[prov]
                    for idx in range(n_t):
                        ts = times[idx]
                        wp = (
                            (w_on_kw * w_on_cfs[idx] if w_on_cfs is not None else 0.0)
                            + (w_off_kw * w_off_cfs[idx] if (w_off_kw > 0.0 and w_off_cfs is not None) else 0.0)
                        )
                        sp = s_kw * s_cfs[idx] if (s_kw > 0.0 and s_cfs is not None) else 0.0
                        rm_dict[ts] = rm_dict.get(ts, 0.0) + wp + sp
                        pair = pm_dict.get(ts)
                        if pair is None:
                            pm_dict[ts] = [wp, sp]
                        else:
                            pair[0] += wp
                            pair[1] += sp

            counties_here = cell_to_counties.get(cell_key)
            if counties_here:
                dpv_cfs = solar_cf_poa_vec(
                    ghi_arr,
                    times,
                    glat,
                    glon,
                    temperature_c=t2m_arr,
                    wind_10m_ms=w10_arr,
                    is_distributed=True,
                    dc_ac_ratio=_PHYS_CAL.solar_dc_ac_dpv,
                    system_pr=_PHYS_CAL.solar_pr_dpv,
                ).tolist()
                max_dpv_cf = max(dpv_cfs) if dpv_cfs else 0.0
                first_dpv_cf = dpv_cfs[0] if dpv_cfs else 0.0
                for adcode, prov, reg, cap_kw_c, c_glat, c_glon in counties_here:
                    dr_dict = dreg_m[reg]
                    dp_dict = dprov_m.get(prov)
                    for idx in range(n_t):
                        ts = times[idx]
                        dp_kw = cap_kw_c * dpv_cfs[idx]
                        dr_dict[ts] = dr_dict.get(ts, 0.0) + dp_kw
                        if dp_dict is not None:
                            dp_dict[ts] = dp_dict.get(ts, 0.0) + dp_kw
                    cm_c = county_model_curr.setdefault(adcode, {})
                    cm_c[model] = cm_c.get(model, 0.0) + cap_kw_c * first_dpv_cf
                    cm_p = county_model_peak.setdefault(adcode, {})
                    cm_p[model] = cm_p.get(model, 0.0) + cap_kw_c * max_dpv_cf
                    if adcode not in county_grid_coord:
                        county_grid_coord[adcode] = (c_glat, c_glon)

    all_times = sorted(all_times_set)[:hours]

    # 生成逐县预测汇总并写入内存缓存
    county_forecasts: dict[str, dict[str, Any]] = {}
    for adcode, curr_by_model in county_model_curr.items():
        curr_vals = list(curr_by_model.values())
        peak_vals = list((county_model_peak.get(adcode) or curr_by_model).values())
        glat, glon = county_grid_coord.get(adcode, (0.0, 0.0))
        county_forecasts[adcode] = {
            "current_kw": round(_median(curr_vals), 1) if curr_vals else 0.0,
            "peak_kw": round(_median(peak_vals), 1) if peak_vals else 0.0,
            "grid_lat": glat,
            "grid_lon": glon,
        }
    _COUNTY_FORECAST_CACHE[hours] = (time.monotonic(), county_forecasts)

    region_buckets: dict[str, list[dict[str, Any]]] = {region: [] for region in REGION_ORDER}
    for pm in province_meta.values():
        region_buckets[pm["region"]].append(pm)

    region_payloads: list[dict[str, Any]] = []
    for region in REGION_ORDER:
        region_buckets_list = [item for item in region_buckets[region] if item["capacity_kw"] > 0]
        if not region_buckets_list:
            continue
        capacity = sum(item["capacity_kw"] for item in region_buckets_list)
        station_count = sum(item["station_count"] for item in region_buckets_list)
        series: list[dict[str, Any]] = []
        for timestamp in all_times:
            values = [
                region_model_series[region][model][timestamp]
                for model in weather_by_model
                if timestamp in region_model_series[region][model]
            ]
            if not values:
                continue
            low, center, high, confidence = _ensemble(values, capacity)
            ramp = 0.0 if not series else round(center - series[-1]["p50_kw"], 1)
            series.append(
                {"time": timestamp, "p10_kw": low, "p50_kw": center, "p90_kw": high, "ramp_kw": ramp, "confidence": confidence}
            )
        if series:
            region_payloads.append(
                {"region": region, "station_count": station_count, "capacity_kw": round(capacity, 1), "series": series}
            )

    province_payloads: list[dict[str, Any]] = []
    for pm in sorted(province_meta.values(), key=lambda item: item["capacity_kw"], reverse=True):
        province_name = pm["province"]
        if not province_name or province_name == "未标注" or pm["capacity_kw"] <= 0:
            continue
        capacity = pm["capacity_kw"]
        p_series: list[dict[str, Any]] = []
        for timestamp in all_times:
            pairs = [
                province_model_series[province_name][model][timestamp]
                for model in weather_by_model
                if timestamp in province_model_series[province_name][model]
            ]
            if not pairs:
                continue
            total_vals = [w + s for w, s in pairs]
            _, center, _, confidence = _ensemble(total_vals, capacity)
            wind_center = round(_median([w for w, _ in pairs]), 1)
            solar_center = round(_median([s for _, s in pairs]), 1)
            ramp = 0.0 if not p_series else round(center - p_series[-1]["p50_kw"], 1)
            p_series.append(
                {
                    "time": timestamp,
                    "p50_kw": center,
                    "wind_kw": wind_center,
                    "solar_kw": solar_center,
                    "ramp_kw": ramp,
                    "confidence": confidence,
                }
            )
        if p_series:
            province_payloads.append(
                {
                    "province": province_name,
                    "region": pm["region"],
                    "station_count": pm["station_count"],
                    "capacity_kw": round(capacity, 1),
                    "wind_capacity_kw": round(pm["wind_capacity_kw"], 1),
                    "solar_capacity_kw": round(pm["solar_capacity_kw"], 1),
                    "series": p_series,
                }
            )

    # 构建完全独立的分布式光伏区域/省/全国 24h 集合预测（基于 2,846 县中心逐县汇总）
    dist_region_payloads: list[dict[str, Any]] = []
    for region in REGION_ORDER:
        reg_dpvs = [item for item in dpv_overview.get("provinces") or [] if item["region"] == region]
        if not reg_dpvs:
            continue
        reg_cap_kw = sum(float(item["distributed_kw"]) for item in reg_dpvs)
        reg_series: list[dict[str, Any]] = []
        for timestamp in all_times:
            vals = [
                dist_region_model_series[region][model][timestamp]
                for model in weather_by_model
                if timestamp in dist_region_model_series[region][model]
            ]
            if not vals:
                continue
            low, center, high, confidence = _ensemble(vals, max(reg_cap_kw, 1.0))
            ramp = 0.0 if not reg_series else round(center - reg_series[-1]["p50_kw"], 1)
            reg_series.append(
                {"time": timestamp, "p10_kw": low, "p50_kw": center, "p90_kw": high, "ramp_kw": ramp, "confidence": confidence}
            )
        if reg_series:
            dist_region_payloads.append(
                {
                    "region": region,
                    "province_count": len(reg_dpvs),
                    "capacity_kw": round(reg_cap_kw, 1),
                    "distributed_pv_gw": round(reg_cap_kw / 1e6, 2),
                    "household_gw": round(sum(float(i["household_pv_gw"]) for i in reg_dpvs), 2),
                    "commercial_gw": round(sum(float(i["commercial_pv_gw"]) for i in reg_dpvs), 2),
                    "series": reg_series,
                }
            )

    dist_province_payloads: list[dict[str, Any]] = []
    for dpv_item in dpv_overview.get("provinces") or []:
        prov_name = dpv_item["province"]
        d_cap_kw = float(dpv_item["distributed_kw"])
        dp_series: list[dict[str, Any]] = []
        for timestamp in all_times:
            vals = [
                dist_province_model_series[prov_name][model][timestamp]
                for model in weather_by_model
                if timestamp in dist_province_model_series.get(prov_name, {}).get(model, {})
            ]
            if not vals:
                continue
            _, center, _, confidence = _ensemble(vals, max(d_cap_kw, 1.0))
            dp_series.append({"time": timestamp, "p50_kw": center, "confidence": confidence})
        dist_province_payloads.append(
            {
                "province": prov_name,
                "region": dpv_item["region"],
                "county_count": dpv_item.get("county_count", 0),
                "pilot_county_count": dpv_item.get("pilot_county_count", 0),
                "measured_county_count": dpv_item.get("measured_county_count", 0),
                "calibrated_county_count": dpv_item.get("calibrated_county_count", 0),
                "warning_county_count": dpv_item.get("warning_county_count", 0),
                "named_project_count": dpv_item.get("named_project_count", 0),
                "named_project_mw": dpv_item.get("named_project_mw", 0.0),
                "distributed_pv_gw": dpv_item["distributed_pv_gw"],
                "household_pv_gw": dpv_item["household_pv_gw"],
                "commercial_pv_gw": dpv_item["commercial_pv_gw"],
                "centralized_pv_gw": dpv_item["centralized_pv_gw"],
                "total_pv_gw": dpv_item["total_pv_gw"],
                "distributed_share_pct": dpv_item["distributed_share_pct"],
                "household_share_pct": dpv_item["household_share_pct"],
                "ytd_new_distributed_gw": dpv_item["ytd_new_distributed_gw"],
                "capacity_kw": round(d_cap_kw, 1),
                "current_kw": round(dp_series[0]["p50_kw"], 1) if dp_series else 0.0,
                "peak_kw": round(max((pt["p50_kw"] for pt in dp_series), default=0.0), 1),
                "series": dp_series,
            }
        )

    dist_totals_series: list[dict[str, Any]] = []
    for timestamp in all_times:
        pts_d = [next((it for it in reg["series"] if it["time"] == timestamp), None) for reg in dist_region_payloads]
        pts_d = [it for it in pts_d if it]
        if not pts_d:
            continue
        dist_totals_series.append(
            {
                "time": timestamp,
                "p10_kw": round(sum(it["p10_kw"] for it in pts_d), 1),
                "p50_kw": round(sum(it["p50_kw"] for it in pts_d), 1),
                "p90_kw": round(sum(it["p90_kw"] for it in pts_d), 1),
                "confidence": round(sum(it["confidence"] for it in pts_d) / len(pts_d)),
            }
        )
    for idx, item in enumerate(dist_totals_series):
        item["ramp_kw"] = 0.0 if idx == 0 else round(item["p50_kw"] - dist_totals_series[idx - 1]["p50_kw"], 1)

    dpv_summary = dpv_overview["summary"]
    distributed_pv_payload = {
        "period": dpv_overview["period"],
        "source_title": dpv_overview["source_title"],
        "source_url": dpv_overview["source_url"],
        "isolated_from_centralized": True,
        "spatial_mode": "exact_project_plus_county_residual_0.25deg",
        "province_count": dpv_summary["province_count"],
        "county_count": dpv_summary.get("county_count", len(dpv_counties)),
        "pilot_county_count": dpv_summary.get("pilot_county_count", 0),
        "measured_county_count": dpv_summary.get("measured_county_count", 0),
        "calibrated_county_count": dpv_summary.get("calibrated_county_count", 0),
        "warning_county_count": dpv_summary.get("warning_county_count", 0),
        "named_project_count": dpv_summary.get("named_project_count", 0),
        "named_project_mw": dpv_summary.get("named_project_mw", 0.0),
        "exact_coord_project_count": dpv_summary.get("exact_coord_project_count", 0),
        "named_covered_counties": dpv_summary.get("named_covered_counties", 0),
        "rooftop_prior_cities": dpv_summary.get("rooftop_prior_cities", 0),
        "county_grid_cells": len(county_cell_keys),
        "capacity_kw": dpv_summary["distributed_capacity_kw"],
        "total_distributed_gw": dpv_summary["total_distributed_gw"],
        "household_gw": dpv_summary["household_gw"],
        "commercial_gw": dpv_summary["commercial_gw"],
        "household_share_pct": dpv_summary["household_share_pct"],
        "commercial_share_pct": dpv_summary["commercial_share_pct"],
        "distributed_share_of_pv_pct": dpv_summary["distributed_share_of_pv_pct"],
        "ytd_new_distributed_gw": dpv_summary["ytd_new_distributed_gw"],
        "ytd_new_household_gw": dpv_summary["ytd_new_household_gw"],
        "ytd_new_commercial_gw": dpv_summary["ytd_new_commercial_gw"],
        "current_kw": round(dist_totals_series[0]["p50_kw"], 1) if dist_totals_series else 0.0,
        "next_ramp_kw": round(dist_totals_series[1]["ramp_kw"], 1) if len(dist_totals_series) > 1 else 0.0,
        "peak_kw": round(max((it["p50_kw"] for it in dist_totals_series), default=0.0), 1),
        "confidence": dist_totals_series[0]["confidence"] if dist_totals_series else 0,
        "series": dist_totals_series,
        "regions": dist_region_payloads,
        "provinces": dist_province_payloads,
    }

    totals: list[dict[str, Any]] = []
    for timestamp in all_times:
        points = [next((item for item in region["series"] if item["time"] == timestamp), None) for region in region_payloads]
        points = [item for item in points if item]
        if not points:
            continue
        totals.append(
            {
                "time": timestamp,
                "p10_kw": round(sum(item["p10_kw"] for item in points), 1),
                "p50_kw": round(sum(item["p50_kw"] for item in points), 1),
                "p90_kw": round(sum(item["p90_kw"] for item in points), 1),
                "confidence": round(sum(item["confidence"] for item in points) / len(points)),
            }
        )
    for index, item in enumerate(totals):
        item["ramp_kw"] = 0.0 if index == 0 else round(item["p50_kw"] - totals[index - 1]["p50_kw"], 1)

    alerts = []
    for region in region_payloads:
        window = region["series"][: min(7, len(region["series"]))]
        ramp_item = max(window[1:] or window, key=lambda item: abs(item["ramp_kw"]))
        threshold = max(1000.0, region["capacity_kw"] * 0.08)
        if abs(ramp_item["ramp_kw"]) < threshold:
            continue
        direction = "上升" if ramp_item["ramp_kw"] > 0 else "下降"
        alerts.append(
            {
                "station_id": f"region:{region['region']}",
                "station_name": f"{region['region']}区域",
                "region": region["region"],
                "type": "wind",
                "time": ramp_item["time"],
                "direction": direction,
                "ramp_kw": ramp_item["ramp_kw"],
                "ramp_mw": round(ramp_item["ramp_kw"] / 1000, 1),
                "confidence": ramp_item["confidence"],
                "severity": "high" if abs(ramp_item["ramp_kw"]) >= region["capacity_kw"] * 0.2 else "medium",
                "message": f"{region['region']}区域未来窗口预计{direction} {abs(ramp_item['ramp_kw']) / 1000:.1f} MW",
            }
        )
    alerts.sort(key=lambda item: abs(item["ramp_kw"]), reverse=True)

    capacity_kw = sum(float(item.get("capacity_kw") or 0.0) for item in rows)
    total_current = totals[0]["p50_kw"] if totals else 0.0
    next_ramp = totals[1]["ramp_kw"] if len(totals) > 1 else 0.0
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hours": hours,
        "models": [{"id": key, "name": value["name"]} for key, value in MODEL_PARAMS.items()],
        "station_count": len(rows),
        "spatial_resolution": {
            "physics_engine": _PHYSICS_ENGINE_VERSION,
            "grid_step_deg": _WEATHER_GRID_STEP_DEG,
            "centralized_mode": "station_coordinate_native_grid",
            "centralized_stations": len(rows),
            "centralized_grid_cells": len(centralized_cell_keys),
            "distributed_mode": "county_center_native_grid",
            "distributed_counties": len(dpv_counties),
            "distributed_grid_cells": len(county_cell_keys),
            "total_unique_grid_cells": len(unified_cells),
            "fetch_elapsed_ms": fetch_elapsed_ms,
        },
        "errors": errors[:12],
        "totals": {
            "capacity_kw": round(capacity_kw, 1),
            "current_kw": round(total_current, 1),
            "next_ramp_kw": round(next_ramp, 1),
            "peak_kw": round(max((item["p50_kw"] for item in totals), default=0.0), 1),
            "confidence": totals[0]["confidence"] if totals else 0,
            "series": totals,
        },
        "distributed_pv": distributed_pv_payload,
        "alerts": alerts[:8],
        "regions": region_payloads,
        "provinces": province_payloads,
        "stations": [],
    }
    _POWER_OUTLOOK_CACHE[cache_key] = (time.monotonic(), result)
    if weather_by_model:
        _save_outlook_disk_cache(hours, result, county_forecasts)
        _OUTLOOK_DISK_MTIME[hours] = _outlook_disk_mtime(hours)
    return result


def _start_outlook_refresh(hours: int, cache_key: tuple[int, str]) -> asyncio.Task[dict[str, Any]]:
    task = _POWER_OUTLOOK_INFLIGHT.get(cache_key)
    if task is not None and not task.done():
        return task
    task = asyncio.create_task(_compute_power_outlook(hours))
    _POWER_OUTLOOK_INFLIGHT[cache_key] = task

    def _done(_t: asyncio.Task[dict[str, Any]]) -> None:
        if _POWER_OUTLOOK_INFLIGHT.get(cache_key) is _t:
            _POWER_OUTLOOK_INFLIGHT.pop(cache_key, None)

    task.add_done_callback(_done)
    return task


async def power_outlook(hours: int = 24, limit: int = 12) -> dict[str, Any]:
    """用全量场站坐标与 2,846 县中心参与 0.25° 细网格四模型预测，支持内存/磁盘 SWR 瞬间返回 + Singleflight 合并。"""
    del limit  # 保留旧参数，兼容已有前端和外部调用方。
    hours = max(6, min(hours, 48))
    cache_key = (hours, "full-catalog")
    allow_bg_refresh = _should_run_outlook_bg_refresh()

    # 若 worker 已向磁盘写入更新的态势快照，优先热重载磁盘，确保 web 端免计算且实时同步
    disk_mtime = _outlook_disk_mtime(hours)
    if disk_mtime is not None and disk_mtime != _OUTLOOK_DISK_MTIME.get(hours):
        disk_fresh = _load_outlook_disk_cache(hours)
        _OUTLOOK_DISK_MTIME[hours] = disk_mtime
        if disk_fresh:
            res, cfc = disk_fresh
            disk_age = max(0.0, time.time() - disk_mtime / 1e9)
            cache_ts = (
                time.monotonic() - disk_age
                if not allow_bg_refresh
                else (time.monotonic() - _POWER_OUTLOOK_SOFT_TTL - 1.0)
            )
            _POWER_OUTLOOK_CACHE[cache_key] = (cache_ts, res)
            if cfc:
                _COUNTY_FORECAST_CACHE[hours] = (time.monotonic(), cfc)
            if allow_bg_refresh:
                bg = _start_outlook_refresh(hours, cache_key)
                bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            return res

    cached = _POWER_OUTLOOK_CACHE.get(cache_key)
    if cached:
        age = time.monotonic() - cached[0]
        if age < _POWER_OUTLOOK_SOFT_TTL:
            return cached[1]
        max_serve_age = _POWER_OUTLOOK_HARD_TTL if allow_bg_refresh else _POWER_OUTLOOK_DISK_MAX_AGE
        if age < max_serve_age:
            if allow_bg_refresh:
                # 软过期：立刻返回上一帧，后台静默刷新避免用户长等待触发 499
                bg = _start_outlook_refresh(hours, cache_key)
                bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            return cached[1]

    # 内存未预热时，优先读取 6 小时内磁盘快照瞬间响应；非 web 角色静默刷新，web 角色交由 worker 维护
    disk = _load_outlook_disk_cache(hours)
    _OUTLOOK_DISK_MTIME[hours] = disk_mtime
    if disk:
        res, cfc = disk
        disk_age = max(0.0, time.time() - disk_mtime / 1e9) if disk_mtime is not None else 0.0
        cache_ts = (
            time.monotonic() - disk_age
            if not allow_bg_refresh
            else (time.monotonic() - _POWER_OUTLOOK_SOFT_TTL - 1.0)
        )
        _POWER_OUTLOOK_CACHE[cache_key] = (cache_ts, res)
        if cfc:
            _COUNTY_FORECAST_CACHE[hours] = (time.monotonic(), cfc)
        if allow_bg_refresh:
            bg = _start_outlook_refresh(hours, cache_key)
            bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return res

    task = _start_outlook_refresh(hours, cache_key)
    return await asyncio.shield(task)


async def power_outlook_loop() -> None:
    """服务启动后立刻预热 24h 细网格全国功率态势，并每 15 分钟静默刷新，确保用户访问始终毫秒级命中缓存。"""
    from .runtime import trim_process_memory

    await asyncio.sleep(2.0)
    while True:
        try:
            await _compute_power_outlook(24)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        trim_process_memory()
        await asyncio.sleep(_POWER_OUTLOOK_SOFT_TTL)

