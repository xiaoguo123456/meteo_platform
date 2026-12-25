"""百度地图地理编码（含 BD-09 → WGS-84 精准纠偏与 SQLite 缓存）及本地省界点包含反查。"""
from __future__ import annotations

import json
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from . import store

_PI = math.pi
_X_PI = _PI * 3000.0 / 180.0
_AXIS = 6378245.0
_EE = 0.00669342162296594323

_SHAPES_PATH = Path(__file__).resolve().parents[1] / "data" / "province_shapes.json"


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y / 3.0 * _PI)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * _PI) + 320.0 * math.sin(y * _PI / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x / 3.0 * _PI)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * _PI) + 300.0 * math.sin(x / 30.0 * _PI)) * 2.0 / 3.0
    return ret


def is_in_china_bbox(lon: float, lat: float) -> bool:
    return 73.0 <= lon <= 135.5 and 18.0 <= lat <= 54.0


def gcj02_to_wgs84(gcj_lon: float, gcj_lat: float) -> tuple[float, float]:
    if not is_in_china_bbox(gcj_lon, gcj_lat):
        return gcj_lon, gcj_lat
    dlat = _transform_lat(gcj_lon - 105.0, gcj_lat - 35.0)
    dlon = _transform_lon(gcj_lon - 105.0, gcj_lat - 35.0)
    radlat = gcj_lat / 180.0 * _PI
    magic = math.sin(radlat)
    magic = 1 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_AXIS * (1 - _EE)) / (magic * sqrtmagic) * _PI)
    dlon = (dlon * 180.0) / (_AXIS / sqrtmagic * math.cos(radlat) * _PI)
    return round(gcj_lon - dlon, 6), round(gcj_lat - dlat, 6)


def bd09_to_wgs84(bd_lon: float, bd_lat: float) -> tuple[float, float]:
    """将百度 BD-09 坐标精准反算回标准 WGS-84 坐标。"""
    x = bd_lon - 0.0065
    y = bd_lat - 0.006
    z = math.hypot(x, y) - 0.00002 * math.sin(y * _X_PI)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * _X_PI)
    gcj_lon = z * math.cos(theta)
    gcj_lat = z * math.sin(theta)
    return gcj02_to_wgs84(gcj_lon, gcj_lat)


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _ring_contains(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


@lru_cache(maxsize=1)
def _province_polygons() -> list[tuple[str, tuple[float, float, float, float], list[list[list[float]]]]]:
    if not _SHAPES_PATH.exists():
        return []
    data = json.loads(_SHAPES_PATH.read_text(encoding="utf-8"))
    items = []
    for feat in data.get("features") or []:
        name = str((feat.get("properties") or {}).get("name") or "")
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
        min_x = min_y = 999.0
        max_x = max_y = -999.0
        outer_rings: list[list[list[float]]] = []
        for poly in polys:
            if not poly or not poly[0]:
                continue
            ring = poly[0]
            outer_rings.append(ring)
            for pt in ring:
                if pt[0] < min_x:
                    min_x = pt[0]
                if pt[0] > max_x:
                    max_x = pt[0]
                if pt[1] < min_y:
                    min_y = pt[1]
                if pt[1] > max_y:
                    max_y = pt[1]
        if name and outer_rings:
            items.append((name, (min_x, min_y, max_x, max_y), outer_rings))
    return items


def province_for_point(lon: float, lat: float) -> str:
    """基于仓库内置 province_shapes.json 零延迟反查 WGS-84 坐标所属省级行政区。"""
    for name, (min_x, min_y, max_x, max_y), rings in _province_polygons():
        if not (min_x <= lon <= max_x and min_y <= lat <= max_y):
            continue
        for ring in rings:
            if _ring_contains(lon, lat, ring):
                return name
    return ""


def baidu_ak() -> str:
    return (os.getenv("BAIDU_MAP_AK") or "").strip()


def _precision_from_baidu_level(level: str, comprehension: int) -> str:
    lv = (level or "").strip()
    if any(k in lv for k in ("工业", "电力", "能源", "园区", "村庄", "门址", "道路", "POI", "地产", "商务", "风景", "生活", "交通")):
        return "baidu_poi" if comprehension >= 50 else "baidu_town"
    if any(k in lv for k in ("乡镇", "街道")):
        return "baidu_town"
    if any(k in lv for k in ("区县", "县")):
        return "baidu_county"
    if any(k in lv for k in ("城市", "市")):
        return "baidu_city"
    if any(k in lv for k in ("省", "国")):
        return "baidu_province"
    return "baidu_town" if comprehension >= 70 else "baidu_county"


async def _query_baidu_once(address: str, city_hint: str = "") -> dict[str, Any] | None:
    ak = baidu_ak()
    if not ak or not address.strip():
        return None
    cache_key = f"baidu:{city_hint.strip()}|{address.strip()}"
    cached = store.get_geocode_cache(cache_key)
    if cached:
        if cached["latitude"] is None or cached["longitude"] is None:
            return None
        return cached

    params = {
        "address": address.strip()[:80],
        "output": "json",
        "ak": ak,
        "ret_coordtype": "gcj02ll",
    }
    if city_hint.strip():
        params["city"] = city_hint.strip()[:30]

    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get("https://api.map.baidu.com/geocoding/v3/", params=params)
        resp.raise_for_status()
        body = resp.json()

    if body.get("status") != 0:
        # status != 0 可能是 QPS 并发限流或配额瞬时报错，切勿将失败永久写入负缓存
        return None

    res = body.get("result") or {}
    loc = res.get("location") or {}
    raw_lng = loc.get("lng")
    raw_lat = loc.get("lat")
    if raw_lng is None or raw_lat is None:
        store.put_geocode_cache(cache_key, None, None, precision="none", provider="baidu")
        return None

    wgs_lon, wgs_lat = gcj02_to_wgs84(float(raw_lng), float(raw_lat))
    if not is_in_china_bbox(wgs_lon, wgs_lat):
        store.put_geocode_cache(cache_key, None, None, precision="none", provider="baidu")
        return None

    level = str(res.get("level") or "")
    comp = int(res.get("comprehension") or 0)
    precision = _precision_from_baidu_level(level, comp)
    prov = province_for_point(wgs_lon, wgs_lat)
    store.put_geocode_cache(
        cache_key,
        wgs_lat,
        wgs_lon,
        province=prov,
        city=city_hint.strip(),
        precision=precision,
        provider="baidu",
    )
    return {
        "latitude": wgs_lat,
        "longitude": wgs_lon,
        "province": prov,
        "city": city_hint.strip(),
        "precision": precision,
        "provider": "baidu",
    }


async def _query_baidu_place(query: str, region: str) -> dict[str, Any] | None:
    """调用百度地点检索 Place API v2 查找发电企业/风电场/光伏电站精确 POI（自动转 WGS-84 并写入 SQLite 缓存）。"""
    ak = baidu_ak()
    q = query.strip()[:60]
    reg = (region or "全国").strip()[:30]
    if not ak or not q:
        return None
    cache_key = f"baidu_place:{reg}|{q}"
    cached = store.get_geocode_cache(cache_key)
    if cached:
        if cached["latitude"] is None or cached["longitude"] is None:
            return None
        return cached

    params = {
        "query": q,
        "region": reg,
        "city_limit": "true" if reg != "全国" else "false",
        "output": "json",
        "ak": ak,
        "ret_coordtype": "gcj02ll",
        "page_size": 3,
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get("https://api.map.baidu.com/place/v2/search", params=params)
        resp.raise_for_status()
        body = resp.json()

    if body.get("status") != 0:
        # 瞬时限流/接口异常不写入负缓存
        return None

    results = body.get("results") or []
    picked = None
    for item in results:
        loc = item.get("location") or {}
        if loc.get("lng") is None or loc.get("lat") is None:
            continue
        wgs_lon, wgs_lat = gcj02_to_wgs84(float(loc["lng"]), float(loc["lat"]))
        if not is_in_china_bbox(wgs_lon, wgs_lat):
            continue
        prov = province_for_point(wgs_lon, wgs_lat)
        if not prov:
            continue
        picked = {
            "latitude": wgs_lat,
            "longitude": wgs_lon,
            "province": prov,
            "city": str(item.get("city") or "").strip(),
            "district": str(item.get("area") or "").strip(),
            "precision": "baidu_poi",
            "provider": "baidu_place",
        }
        break

    if not picked:
        store.put_geocode_cache(cache_key, None, None, precision="none", provider="baidu_place")
        return None

    store.put_geocode_cache(
        cache_key,
        picked["latitude"],
        picked["longitude"],
        province=picked["province"],
        city=picked["city"],
        district=picked["district"],
        precision=picked["precision"],
        provider=picked["provider"],
    )
    return picked


_UTILITY_PREFIX_RE = re.compile(
    r"(?:有限责任公司|自治区|自治州|有限公司|国家电投|国家能源|中国电建|中国能建|"
    r"能源开发|新能源|国电投|中广核|中节能|中电建|华电|华能|大唐|国能|三峡|华润|"
    r"中核|电建|能建|龙源|京能|申能|浙能|粤电|鲁能|国投|中煤|晋能|深能|协合|"
    r"金风|远景|明阳|阳光|正泰|天合|特变|能源|电力|发电|集团|中国|国家|省|"
    r"黑龙江|内蒙古|吉林|辽宁|河北|山西|江苏|浙江|安徽|福建|江西|山东|河南|"
    r"湖北|湖南|广东|广西|海南|四川|贵州|云南|西藏|陕西|甘肃|青海|宁夏|新疆)"
)
_NON_ADMIN_ZONE_SUFFIXES = (
    "工业区", "开发区", "示范区", "高新区", "经开区", "保税区", "风景区", "服务区",
    "作业区", "采矿区", "生态区", "功能区", "产业区", "园区", "厂区", "场区", "片区", "风区",
)
_UNIT_PAREN_RE = re.compile(r"[（(][^）)]*(?:#|机组|容量|MW|GW|kW|万千瓦|兆瓦|千瓦|一期|二期|三期)[^）)]*[）)]", re.IGNORECASE)


def _infer_place_from_name(name: str) -> str:
    """从站名/企业名中剥离央国企与省名简称后提取明确的县/市/旗/区地名（如「华电榆树市能源有限公司」→「榆树市」）。"""
    cleaned = _UTILITY_PREFIX_RE.sub(" ", name or "")
    matches = re.findall(r"((?:(?![省市县旗区])[\u4e00-\u9fa5]){2,5}(?:自治县|自治旗|市|县|旗|区))", cleaned)
    for token in reversed(matches):
        if token.endswith(_NON_ADMIN_ZONE_SUFFIXES) or token.endswith("公司"):
            continue
        return token
    return ""


async def geocode_station(
    name: str,
    province: str = "",
    city: str = "",
    district: str = "",
    location_hint: str = "",
    owner_name: str = "",
) -> dict[str, Any]:
    """多级百度定位（Place POI 精准检索 → Geocoding 场址/乡镇/区县），自动转 WGS-84 并校验省界与县市一致性。"""
    if not baidu_ak():
        return {"latitude": None, "longitude": None, "precision": "none", "province": province}

    # 1) 优先用百度 Place API v2 搜具体场站/地点/业主 POI（region 优先用地市/省，再用返回的 area/district 校验县区防误定省会总部）
    inferred_place = "" if (district or city) else _infer_place_from_name(name)
    expected_place = district or city or inferred_place
    poi_region = city or inferred_place or province or district or "全国"
    clean_name = name.replace("有限公司", "").replace("有限责任公司", "").replace("发电项目", "").strip()
    # 仅去掉括号里的机组编号/装机容量备注，保留「（山阴）」「（云龙）」「（达茂旗）」这类关键地名括号
    short_q = _UNIT_PAREN_RE.sub("", clean_name).strip()
    poi_queries: list[str] = []
    for cand_q in (location_hint, short_q, owner_name):
        cq = (cand_q or "").strip()
        if len(cq) >= 3 and cq not in poi_queries:
            poi_queries.append(cq)

    def _matches_expected_place(hit: dict[str, Any]) -> bool:
        if province and hit.get("province") and hit["province"][:2] != province[:2]:
            return False
        hit_dist = str(hit.get("district") or "").strip()
        hit_city = str(hit.get("city") or "").strip()
        # 当接口返回了明确区县（如百度 Place POI 的 area 字段）时，校验与目标区县一致，拦截省会总部漂移
        if expected_place and len(expected_place) >= 2 and hit_dist:
            tok = expected_place[:2]
            if tok not in hit_dist and tok not in hit_city:
                return False
        # Geocoding v3 本身不返回 district 字段、仅回填 city_hint，因此仅校验地级市不冲突，绝不拿县名比对市名误杀
        elif city and len(city) >= 2 and hit_city:
            if city[:2] not in hit_city and hit_city[:2] not in city:
                return False
        elif not city and expected_place and len(expected_place) >= 2 and hit_city and hit.get("provider") == "baidu_place":
            if expected_place[:2] not in hit_city:
                return False
        return True

    for pq in poi_queries[:2]:
        try:
            hit = await _query_baidu_place(pq, poi_region)
        except Exception:
            continue
        if not hit:
            continue
        if not _matches_expected_place(hit):
            continue
        return hit

    # 2) 回退到多级百度地理编码 v3（精确场址 → 乡镇 → 区县）
    queries: list[tuple[str, str]] = []
    prefix = "".join(p for p in (province, city, district) if p and p not in location_hint)
    if location_hint:
        queries.append((f"{prefix}{location_hint}", city or province))
    if short_q:
        addr = short_q if (province and province[:2] in short_q) else f"{prefix}{short_q}"
        queries.append((addr, city or province))
    if district or city:
        queries.append((f"{province}{city}{district}", city or province))
    elif inferred_place:
        queries.append((f"{province}{inferred_place}", province or inferred_place))

    best: dict[str, Any] | None = None
    rank = {"baidu_poi": 4, "baidu_town": 3, "baidu_county": 2, "baidu_city": 1, "baidu_province": 0, "none": -1}
    for addr, hint in queries:
        try:
            hit = await _query_baidu_once(addr, hint)
        except Exception:
            continue
        if not hit:
            continue
        # 若提取出了省份或区县/地名，拒绝串省或落入省会总部的漂移结果
        if not _matches_expected_place(hit):
            continue
        if best is None or rank.get(hit["precision"], 0) > rank.get(best["precision"], 0):
            best = hit
        if rank.get(hit["precision"], 0) >= 3:
            break

    if not best:
        return {"latitude": None, "longitude": None, "precision": "none", "province": province}
    return best


async def refine_station_within_county(
    *,
    name: str,
    province: str,
    city: str,
    district: str,
    county_lat: float,
    county_lon: float,
    max_drift_km: float = 55.0,
) -> dict[str, Any]:
    """针对自带国标 6 位县级区划码的项目（如建档立卡），尝试单次快速百度精定位并硬校验距县中心 ≤55km，防跨县漂移且零丢站。"""
    fallback = {
        "latitude": round(float(county_lat), 6),
        "longitude": round(float(county_lon), 6),
        "province": province,
        "city": city,
        "district": district,
        "precision": "county_adcode",
        "provider": "gb2260_adcode",
    }
    if not baidu_ak():
        return fallback

    clean_name = name.replace("有限公司", "").replace("有限责任公司", "").replace("发电项目", "").strip()
    short_q = _UNIT_PAREN_RE.sub("", clean_name).strip()
    if len(short_q) < 3:
        return fallback

    region = district or city or province or "全国"
    try:
        hit = await _query_baidu_place(short_q, region)
    except Exception:
        hit = None
    if hit and hit.get("latitude") is not None and hit.get("longitude") is not None:
        lat_f, lon_f = float(hit["latitude"]), float(hit["longitude"])
        hit_prov = str(hit.get("province") or "")
        if (
            is_in_china_bbox(lon_f, lat_f)
            and (not province or not hit_prov or hit_prov[:2] == province[:2])
            and haversine_km(lon_f, lat_f, float(county_lon), float(county_lat)) <= max_drift_km
        ):
            return {
                "latitude": lat_f,
                "longitude": lon_f,
                "province": province or hit_prov,
                "city": city or str(hit.get("city") or ""),
                "district": district or str(hit.get("district") or ""),
                "precision": str(hit.get("precision") or "baidu_poi"),
                "provider": "baidu_place",
            }
    return fallback
