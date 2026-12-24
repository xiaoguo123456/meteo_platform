"""站点目录和预测适配层。"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field

from .config import get_settings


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
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=30),
    )
    _HTTP_CLIENT_STATE = (loop, client)
    return client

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
        rows.append({
            "id": item["id"], "name": name, "short_name": name[:18],
            "province": _normalize_province(item.get("province")), "city": item.get("city") or "",
            "district": item.get("district") or "", "type": item["type"],
            "latitude": item["latitude"], "longitude": item["longitude"],
            "capacity_kw": item["capacity_kw"], "source": item.get("source"),
            "owner_name": item.get("owner_name"), "is_catalog": True,
        })
    return tuple(rows)


@lru_cache(maxsize=1)
def _custom_rows() -> tuple[dict[str, Any], ...]:
    path = get_settings().data_dir / "site_stations.json"
    if not path.exists():
        return ()
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        cleaned = []
        for item in items:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            row["province"] = _normalize_province(row.get("province"))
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
    list_station_points.cache_clear()
    _POWER_OUTLOOK_CACHE.clear()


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


def list_stations(keyword: str = "", type_: str | None = None, province: str = "", sort: str = "capacity", limit: int = 60, offset: int = 0) -> dict[str, Any]:
    all_rows = _all_stations()
    counts = {"all": len(all_rows), "solar": sum(row["type"] == "solar" for row in all_rows), "wind": sum(row["type"] == "wind" for row in all_rows)}
    query = keyword.strip().lower()
    norm_province = _normalize_province(province)
    filtered = [row for row in all_rows if (not type_ or row["type"] == type_) and (not norm_province or row.get("province") == norm_province) and (not query or query in " ".join(str(row.get(key, "")) for key in ("name", "short_name", "province", "city", "district")).lower())]
    if sort == "name":
        filtered.sort(key=lambda row: (row.get("name", ""), row["id"]))
    else:
        filtered.sort(key=lambda row: (-float(row.get("capacity_kw") or 0), row.get("name", "")))
    page = filtered[offset:offset + max(1, min(limit, 100))]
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


def _station(station_id: str) -> dict[str, Any]:
    for item in _all_stations():
        if item["id"] == station_id:
            return item
    # 后台同步任务实时写入新场站后，若内存缓存尚未刷新，自动热重载一次再检索，杜绝播报点击 404
    reload_station_catalog()
    for item in _all_stations():
        if item["id"] == station_id:
            return item
    raise ValueError("站点不存在")


def create_station(payload: SiteCreate) -> dict[str, Any]:
    row = payload.model_dump()
    row["province"] = _normalize_province(row.get("province"))
    row.update({"id": f"custom-{uuid4().hex[:12]}", "short_name": payload.name[:18], "is_custom": True})
    rows = [dict(item) for item in _custom_rows()]
    rows.append(row)
    path = get_settings().data_dir / "site_stations.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    _custom_rows.cache_clear()
    list_station_points.cache_clear()
    _POWER_OUTLOOK_CACHE.clear()
    return row


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _power(station: dict[str, Any], wind: float | None, radiation: float | None, cloud: float | None) -> float | None:
    if station["type"] == "solar":
        if radiation is None:
            return None
        cloud_factor = 1.0 - 0.25 * _clamp((cloud or 0) / 100.0)
        return round(station["capacity_kw"] * _clamp(radiation / 850.0) * cloud_factor, 1)
    if wind is None:
        return None
    ratio = _clamp((wind - 3.0) / 9.0) if wind < 12 else 1.0
    if wind < 3 or wind >= 25:
        ratio = 0.0
    return round(station["capacity_kw"] * ratio, 1)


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
    query = {"latitude": station["latitude"], "longitude": station["longitude"], "models": params["models"], "past_days": 7, "forecast_days": 7, "wind_speed_unit": "ms", "timezone": "Asia/Shanghai", "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,wind_direction_10m,cloud_cover,precipitation,shortwave_radiation", "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m,wind_direction_10m,cloud_cover,precipitation,shortwave_radiation", "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,sunrise,sunset"}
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
    hourly_raw = raw.get("hourly") or {}
    arrays = {key: hourly_raw.get(key) or [] for key in ("wind_speed_10m", "wind_direction_10m", "cloud_cover", "shortwave_radiation", "temperature_2m", "relative_humidity_2m", "precipitation")}
    hourly = []
    for i, value_time in enumerate(hourly_raw.get("time") or []):
        wind = arrays["wind_speed_10m"][i] if i < len(arrays["wind_speed_10m"]) else None
        radiation = arrays["shortwave_radiation"][i] if i < len(arrays["shortwave_radiation"]) else None
        cloud = arrays["cloud_cover"][i] if i < len(arrays["cloud_cover"]) else None
        hourly.append({"time": _iso(value_time), "temperature": arrays["temperature_2m"][i] if i < len(arrays["temperature_2m"]) else None, "humidity": arrays["relative_humidity_2m"][i] if i < len(arrays["relative_humidity_2m"]) else None, "wind_speed": wind, "wind_direction": arrays["wind_direction_10m"][i] if i < len(arrays["wind_direction_10m"]) else None, "cloud_cover": cloud, "precipitation": arrays["precipitation"][i] if i < len(arrays["precipitation"]) else None, "radiation": radiation, "power_kw": _power(station, wind, radiation, cloud)})
    daily_raw, days = raw.get("daily") or {}, []
    for i, day in enumerate(daily_raw.get("time") or []):
        chunk, powers = hourly[i * 24:i * 24 + 24], []
        powers = [row["power_kw"] for row in chunk if row["power_kw"] is not None]
        def daily(key: str):
            values = daily_raw.get(key) or []
            return values[i] if i < len(values) else None
        days.append({"date": day, "temperature_max": daily("temperature_2m_max"), "temperature_min": daily("temperature_2m_min"), "precipitation": daily("precipitation_sum"), "wind_speed_max": daily("wind_speed_10m_max"), "sunrise": _iso(daily("sunrise")), "sunset": _iso(daily("sunset")), "power_peak_kw": round(max(powers), 1) if powers else None, "energy_kwh": round(sum(powers), 1) if powers else None})
    current, satellite_raw = raw.get("current") or {}, satellite_response.json() if satellite_response and satellite_response.is_success else None
    today_str = (current.get("time") or "")[:10] or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    today_index = next((idx for idx, d in enumerate(days) if d["date"] == today_str), max(0, len(days) - 7))
    result = {"station": station, "model": model, "model_name": params["name"], "source": "Open-Meteo 自部署服务", "timezone": raw.get("timezone", "Asia/Shanghai"), "updated_at": datetime.now(timezone.utc).isoformat(), "today_index": today_index, "current": {"time": _iso(current.get("time")), "temperature": current.get("temperature_2m"), "humidity": current.get("relative_humidity_2m"), "wind_speed": current.get("wind_speed_10m"), "wind_direction": current.get("wind_direction_10m"), "cloud_cover": current.get("cloud_cover"), "precipitation": current.get("precipitation"), "radiation": current.get("shortwave_radiation"), "power_kw": _power(station, current.get("wind_speed_10m"), current.get("shortwave_radiation"), current.get("cloud_cover"))}, "satellite": _satellite_latest(satellite_raw) if satellite_raw else {"status": "unavailable", "source": "JAXA / P-Tree 葵花卫星", "series": []}, "hourly": hourly, "days": days}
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


def _province_buckets(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把全量站点按省份汇总，使用容量加权中心请求天气。"""
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        province = row.get("province") or "未标注"
        bucket = buckets.setdefault(province, {"province": province, "station_count": 0, "capacity_kw": 0.0, "wind_capacity_kw": 0.0, "solar_capacity_kw": 0.0, "latitude_weight": 0.0, "longitude_weight": 0.0})
        capacity = float(row.get("capacity_kw") or 0.0)
        bucket["station_count"] += 1
        bucket["capacity_kw"] += capacity
        bucket[f"{row.get('type', 'wind')}_capacity_kw"] += capacity
        bucket["latitude_weight"] += float(row.get("latitude") or 0.0) * capacity
        bucket["longitude_weight"] += float(row.get("longitude") or 0.0) * capacity
    for bucket in buckets.values():
        divisor = max(bucket["capacity_kw"], 1.0)
        bucket["latitude"] = bucket.pop("latitude_weight") / divisor
        bucket["longitude"] = bucket.pop("longitude_weight") / divisor
        bucket["region"] = _region_for_province(bucket["province"])
    return buckets


async def _batch_model_weather(buckets: list[dict[str, Any]], model: str, hours: int) -> dict[str, dict[str, list[Any]]]:
    """一次请求所有省份的天气，避免对 1.78 万个站点逐站请求；从当前北京时间整点向后切片。"""
    if not buckets:
        return {}
    settings = get_settings()
    params = {
        "latitude": ",".join(f"{item['latitude']:.4f}" for item in buckets),
        "longitude": ",".join(f"{item['longitude']:.4f}" for item in buckets),
        "models": MODEL_PARAMS[model]["models"],
        "forecast_days": max(2, math.ceil((hours + 25) / 24)),
        "wind_speed_unit": "ms",
        "timezone": "Asia/Shanghai",
        "hourly": "wind_speed_10m,cloud_cover,shortwave_radiation",
    }
    response = await _http_client().get(settings.open_meteo_base_url, params=params, timeout=60)
    if response.status_code >= 400:
        raise RuntimeError(f"{model.upper()} 全量区域天气返回 {response.status_code}")
    raw = response.json()
    payloads = raw if isinstance(raw, list) else [raw]
    if len(payloads) != len(buckets):
        raise RuntimeError(f"{model.upper()} 全量区域天气返回数量异常")
    now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
    now_prefix = now_cst.strftime("%Y-%m-%dT%H:00")
    result: dict[str, dict[str, list[Any]]] = {}
    for bucket, payload in zip(buckets, payloads):
        hourly = payload.get("hourly") or {}
        raw_times = list(hourly.get("time") or [])
        start_idx = next((idx for idx, t in enumerate(raw_times) if str(t).replace(" ", "T")[:16] >= now_prefix), 0)
        if len(raw_times) - start_idx < hours:
            start_idx = max(0, len(raw_times) - hours)
        end_idx = start_idx + hours
        result[bucket["province"]] = {
            "time": [_iso(str(t)) for t in raw_times[start_idx:end_idx]],
            **{
                key: list(hourly.get(key) or [])[start_idx:end_idx]
                for key in ("wind_speed_10m", "cloud_cover", "shortwave_radiation")
            },
        }
    return result


_POWER_OUTLOOK_INFLIGHT: dict[tuple[int, str], asyncio.Task[dict[str, Any]]] = {}
_POWER_OUTLOOK_SOFT_TTL = 300.0
_POWER_OUTLOOK_HARD_TTL = 1800.0


async def _compute_power_outlook(hours: int) -> dict[str, Any]:
    """真正执行区域级四模型预测聚合，并写回内存缓存。"""
    cache_key = (hours, "full-catalog")
    rows = _all_stations()
    buckets = _province_buckets(rows)
    from .stations import distributed_pv as dpv_mod

    dpv_overview = dpv_mod.get_overview()
    dpv_by_province = {item["province"]: item for item in dpv_overview.get("provinces") or []}
    # 确保 31 省分布式光伏都有对应省气象点（不改变集中式 bucket 的容量/站数）
    for dpv_prov, dpv_item in dpv_by_province.items():
        if dpv_prov not in buckets:
            buckets[dpv_prov] = {
                "province": dpv_prov,
                "station_count": 0,
                "capacity_kw": 0.0,
                "wind_capacity_kw": 0.0,
                "solar_capacity_kw": 0.0,
                "latitude": float(dpv_item.get("latitude") or 35.0),
                "longitude": float(dpv_item.get("longitude") or 105.0),
                "region": _region_for_province(dpv_prov),
            }
    bucket_list = list(buckets.values())
    model_ids = tuple(MODEL_PARAMS)
    reads = await asyncio.gather(*(_batch_model_weather(bucket_list, model, hours) for model in model_ids), return_exceptions=True)
    weather_by_model: dict[str, dict[str, dict[str, list[Any]]]] = {}
    errors: list[str] = []
    for model, result in zip(model_ids, reads):
        if isinstance(result, Exception):
            errors.append(f"{MODEL_PARAMS[model]['name']}：{result}")
        else:
            weather_by_model[model] = result

    region_buckets: dict[str, list[dict[str, Any]]] = {region: [] for region in REGION_ORDER}
    for bucket in bucket_list:
        region_buckets[bucket["region"]].append(bucket)
    region_payloads: list[dict[str, Any]] = []
    province_payloads: list[dict[str, Any]] = []
    all_times: list[str] = []
    region_model_series: dict[str, dict[str, dict[str, float]]] = {region: {model: {} for model in weather_by_model} for region in REGION_ORDER}
    province_model_series: dict[str, dict[str, dict[str, tuple[float, float]]]] = {
        bucket["province"]: {model: {} for model in weather_by_model} for bucket in bucket_list
    }
    # 独立分布式光伏四模型序列（与集中式风光严格分离，采用 0.92 屋顶固定倾角与朝向综合折减系数）
    dist_region_model_series: dict[str, dict[str, dict[str, float]]] = {region: {model: {} for model in weather_by_model} for region in REGION_ORDER}
    dist_province_model_series: dict[str, dict[str, dict[str, float]]] = {
        prov: {model: {} for model in weather_by_model} for prov in dpv_by_province
    }
    for model, province_weather in weather_by_model.items():
        for bucket in bucket_list:
            weather = province_weather.get(bucket["province"])
            if not weather:
                continue
            region = bucket["region"]
            province_name = bucket["province"]
            dpv_item = dpv_by_province.get(province_name)
            dpv_eff_kw = float(dpv_item["distributed_kw"]) * 0.92 if dpv_item else 0.0
            times = weather.get("time") or []
            for index, timestamp in enumerate(times[:hours]):
                wind = weather.get("wind_speed_10m", [])[index] if index < len(weather.get("wind_speed_10m", [])) else None
                cloud = weather.get("cloud_cover", [])[index] if index < len(weather.get("cloud_cover", [])) else None
                radiation = weather.get("shortwave_radiation", [])[index] if index < len(weather.get("shortwave_radiation", [])) else None
                if bucket["capacity_kw"] > 0:
                    wind_power = _power({"type": "wind", "capacity_kw": bucket["wind_capacity_kw"]}, wind, None, None) or 0.0
                    solar_power = _power({"type": "solar", "capacity_kw": bucket["solar_capacity_kw"]}, None, radiation, cloud) or 0.0
                    power = wind_power + solar_power
                    region_model_series[region][model][timestamp] = region_model_series[region][model].get(timestamp, 0.0) + power
                    prev_w, prev_s = province_model_series[province_name][model].get(timestamp, (0.0, 0.0))
                    province_model_series[province_name][model][timestamp] = (prev_w + wind_power, prev_s + solar_power)
                if dpv_eff_kw > 0:
                    dpv_power = _power({"type": "solar", "capacity_kw": dpv_eff_kw}, None, radiation, cloud) or 0.0
                    dist_region_model_series[region][model][timestamp] = dist_region_model_series[region][model].get(timestamp, 0.0) + dpv_power
                    dist_province_model_series[province_name][model][timestamp] = dist_province_model_series[province_name][model].get(timestamp, 0.0) + dpv_power
                if timestamp not in all_times:
                    all_times.append(timestamp)

    all_times = sorted(all_times)[:hours]
    for region in REGION_ORDER:
        region_buckets_list = [item for item in region_buckets[region] if item["capacity_kw"] > 0]
        if not region_buckets_list:
            continue
        capacity = sum(item["capacity_kw"] for item in region_buckets_list)
        station_count = sum(item["station_count"] for item in region_buckets_list)
        series: list[dict[str, Any]] = []
        for timestamp in all_times:
            values = [region_model_series[region][model][timestamp] for model in weather_by_model if timestamp in region_model_series[region][model]]
            if not values:
                continue
            low, center, high, confidence = _ensemble(values, capacity)
            ramp = 0.0 if not series else round(center - series[-1]["p50_kw"], 1)
            series.append({"time": timestamp, "p10_kw": low, "p50_kw": center, "p90_kw": high, "ramp_kw": ramp, "confidence": confidence})
        if series:
            region_payloads.append({"region": region, "station_count": station_count, "capacity_kw": round(capacity, 1), "series": series})

    for bucket in sorted(bucket_list, key=lambda item: item["capacity_kw"], reverse=True):
        province_name = bucket["province"]
        if not province_name or province_name == "未标注" or bucket["capacity_kw"] <= 0:
            continue
        capacity = bucket["capacity_kw"]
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
            p_series.append({
                "time": timestamp,
                "p50_kw": center,
                "wind_kw": wind_center,
                "solar_kw": solar_center,
                "ramp_kw": ramp,
                "confidence": confidence,
            })
        if p_series:
            province_payloads.append({
                "province": province_name,
                "region": bucket["region"],
                "station_count": bucket["station_count"],
                "capacity_kw": round(capacity, 1),
                "wind_capacity_kw": round(bucket["wind_capacity_kw"], 1),
                "solar_capacity_kw": round(bucket["solar_capacity_kw"], 1),
                "series": p_series,
            })

    # 构建完全独立的分布式光伏区域/省/全国 24h 集合预测
    dist_region_payloads: list[dict[str, Any]] = []
    for region in REGION_ORDER:
        reg_dpvs = [item for item in dpv_overview.get("provinces") or [] if item["region"] == region]
        if not reg_dpvs:
            continue
        reg_cap_kw = sum(float(item["distributed_kw"]) for item in reg_dpvs)
        reg_series: list[dict[str, Any]] = []
        for timestamp in all_times:
            vals = [dist_region_model_series[region][model][timestamp] for model in weather_by_model if timestamp in dist_region_model_series[region][model]]
            if not vals:
                continue
            low, center, high, confidence = _ensemble(vals, max(reg_cap_kw, 1.0))
            ramp = 0.0 if not reg_series else round(center - reg_series[-1]["p50_kw"], 1)
            reg_series.append({"time": timestamp, "p10_kw": low, "p50_kw": center, "p90_kw": high, "ramp_kw": ramp, "confidence": confidence})
        if reg_series:
            dist_region_payloads.append({
                "region": region,
                "province_count": len(reg_dpvs),
                "capacity_kw": round(reg_cap_kw, 1),
                "distributed_pv_gw": round(reg_cap_kw / 1e6, 2),
                "household_gw": round(sum(float(i["household_pv_gw"]) for i in reg_dpvs), 2),
                "commercial_gw": round(sum(float(i["commercial_pv_gw"]) for i in reg_dpvs), 2),
                "series": reg_series,
            })

    dist_province_payloads: list[dict[str, Any]] = []
    for dpv_item in dpv_overview.get("provinces") or []:
        prov_name = dpv_item["province"]
        d_cap_kw = float(dpv_item["distributed_kw"])
        dp_series: list[dict[str, Any]] = []
        for timestamp in all_times:
            vals = [dist_province_model_series[prov_name][model][timestamp] for model in weather_by_model if timestamp in dist_province_model_series.get(prov_name, {}).get(model, {})]
            if not vals:
                continue
            _, center, _, confidence = _ensemble(vals, max(d_cap_kw, 1.0))
            dp_series.append({"time": timestamp, "p50_kw": center, "confidence": confidence})
        dist_province_payloads.append({
            "province": prov_name,
            "region": dpv_item["region"],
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
        })

    dist_totals_series: list[dict[str, Any]] = []
    for timestamp in all_times:
        pts_d = [next((it for it in reg["series"] if it["time"] == timestamp), None) for reg in dist_region_payloads]
        pts_d = [it for it in pts_d if it]
        if not pts_d:
            continue
        dist_totals_series.append({
            "time": timestamp,
            "p10_kw": round(sum(it["p10_kw"] for it in pts_d), 1),
            "p50_kw": round(sum(it["p50_kw"] for it in pts_d), 1),
            "p90_kw": round(sum(it["p90_kw"] for it in pts_d), 1),
            "confidence": round(sum(it["confidence"] for it in pts_d) / len(pts_d)),
        })
    for idx, item in enumerate(dist_totals_series):
        item["ramp_kw"] = 0.0 if idx == 0 else round(item["p50_kw"] - dist_totals_series[idx - 1]["p50_kw"], 1)

    dpv_summary = dpv_overview["summary"]
    distributed_pv_payload = {
        "period": dpv_overview["period"],
        "source_title": dpv_overview["source_title"],
        "source_url": dpv_overview["source_url"],
        "isolated_from_centralized": True,
        "province_count": dpv_summary["province_count"],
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
        totals.append({"time": timestamp, "p10_kw": round(sum(item["p10_kw"] for item in points), 1), "p50_kw": round(sum(item["p50_kw"] for item in points), 1), "p90_kw": round(sum(item["p90_kw"] for item in points), 1), "confidence": round(sum(item["confidence"] for item in points) / len(points))})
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
        alerts.append({"station_id": f"region:{region['region']}", "station_name": f"{region['region']}区域", "region": region["region"], "type": "wind", "time": ramp_item["time"], "direction": direction, "ramp_kw": ramp_item["ramp_kw"], "ramp_mw": round(ramp_item["ramp_kw"] / 1000, 1), "confidence": ramp_item["confidence"], "severity": "high" if abs(ramp_item["ramp_kw"]) >= region["capacity_kw"] * 0.2 else "medium", "message": f"{region['region']}区域未来窗口预计{direction} {abs(ramp_item['ramp_kw']) / 1000:.1f} MW"})
    alerts.sort(key=lambda item: abs(item["ramp_kw"]), reverse=True)

    capacity_kw = sum(float(item.get("capacity_kw") or 0.0) for item in rows)
    total_current = totals[0]["p50_kw"] if totals else 0.0
    next_ramp = totals[1]["ramp_kw"] if len(totals) > 1 else 0.0
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hours": hours,
        "models": [{"id": key, "name": value["name"]} for key, value in MODEL_PARAMS.items()],
        "station_count": len(rows),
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
    """用全量站点容量参与区域级四模型预测，支持 SWR 瞬间返回 + Singleflight 并发合并。"""
    del limit  # 保留旧参数，兼容已有前端和外部调用方。
    hours = max(6, min(hours, 48))
    cache_key = (hours, "full-catalog")
    cached = _POWER_OUTLOOK_CACHE.get(cache_key)
    if cached:
        age = time.monotonic() - cached[0]
        if age < _POWER_OUTLOOK_SOFT_TTL:
            return cached[1]
        if age < _POWER_OUTLOOK_HARD_TTL:
            # 软过期：立刻返回上一帧，后台静默刷新避免用户长等待触发 499
            bg = _start_outlook_refresh(hours, cache_key)
            bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            return cached[1]

    task = _start_outlook_refresh(hours, cache_key)
    return await asyncio.shield(task)
