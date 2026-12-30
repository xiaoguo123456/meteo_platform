"""全国 31 省独立分布式光伏台账模块（与集中式场站 stations_master 严格隔离）。

数据口径：国家能源局权威发布《光伏发电建设情况》（可再生能源信息管理中心、中国电力企业联合会），
按季度/年度自动同步更新，内置截至 2026 年 9 月底（2026 年前三季度）31 省完整分省官方基线。
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import site_forecast
from . import store

OFFICIAL_SEED_PERIOD = "2026-09"
OFFICIAL_SEED_TITLE = "国家能源局：2026年前三季度光伏发电建设情况"
OFFICIAL_SEED_URL = "https://www.nea.gov.cn/20261116/f5a85af49499420598ce8e0adfdbba9f/c.html"
COUNTIES_CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "china_counties.json.gz"
PROJECTS_SEED_PATH = Path(__file__).resolve().parents[1] / "data" / "distributed_pv_seed.json.gz"
ROOFTOP_PRIOR_PATH = Path(__file__).resolve().parents[1] / "data" / "china_rooftop_prior.json"

# 单位：万千瓦（1 万千瓦 = 0.01 GW = 10 MW）；来源：国家能源局 2026-11-16 官方统计表
# 字段：(省名, 累计总光伏, 累计集中式, 累计分布式, 累计户用, 当年新增分布式, 当年新增户用)
_OFFICIAL_2026Q3_WAN_KW: tuple[tuple[str, float, float, float, float, float, float], ...] = (
    ("北京市", 251.4, 8.7, 242.7, 98.3, 40.3, 25.3),
    ("天津市", 1093.1, 491.0, 602.1, 83.7, 48.2, 6.9),
    ("河北省", 9006.2, 5055.7, 3950.5, 2536.8, 320.1, 205.0),
    ("山西省", 5279.0, 3632.2, 1646.9, 855.3, 132.8, 78.4),
    ("内蒙古自治区", 6286.5, 5747.6, 538.9, 215.4, 61.5, 24.3),
    ("辽宁省", 1649.1, 609.0, 1040.0, 737.3, 94.3, 50.9),
    ("吉林省", 795.3, 448.2, 347.0, 218.3, 60.8, 48.9),
    ("黑龙江省", 947.7, 537.8, 409.9, 174.9, 30.1, 20.3),
    ("上海市", 721.9, 67.0, 654.9, 69.8, 91.8, 20.0),
    ("江苏省", 10247.7, 3151.1, 7096.6, 2506.1, 695.3, 278.2),
    ("浙江省", 7061.4, 1239.9, 5821.5, 751.2, 537.4, 106.0),
    ("安徽省", 6108.1, 1725.7, 4382.4, 1973.6, 416.6, 174.3),
    ("福建省", 2028.8, 176.3, 1852.5, 729.8, 255.3, 113.4),
    ("江西省", 2987.3, 1277.4, 1709.9, 858.7, 237.8, 74.3),
    ("山东省", 9770.1, 3545.1, 6225.0, 2970.4, 156.2, 30.8),
    ("河南省", 6618.8, 677.5, 5941.3, 3666.4, 1053.0, 909.5),
    ("湖北省", 4847.8, 2234.9, 2612.9, 1361.2, 356.6, 203.4),
    ("湖南省", 3019.0, 755.3, 2263.8, 1310.5, 233.4, 109.9),
    ("广东省", 7060.2, 1704.6, 5355.6, 1140.4, 646.5, 290.3),
    ("广西壮族自治区", 3407.3, 1480.8, 1926.6, 117.0, 19.3, 19.3),
    ("海南省", 1007.9, 625.9, 382.0, 56.4, 20.2, 18.0),
    ("重庆市", 738.1, 181.8, 556.2, 112.8, 122.0, 52.5),
    ("四川省", 2778.8, 1784.1, 994.7, 318.5, 336.4, 143.4),
    ("贵州省", 3196.7, 2740.2, 456.5, 311.4, 172.9, 131.1),
    ("云南省", 6394.1, 5762.4, 631.7, 444.1, 110.3, 79.9),
    ("西藏自治区", 630.7, 623.5, 7.2, 0.0, 1.2, 0.0),
    ("陕西省", 4399.6, 2859.5, 1540.1, 757.7, 164.3, 118.5),
    ("甘肃省", 4022.3, 3716.8, 305.5, 90.1, 21.3, 7.7),
    ("青海省", 4288.9, 4238.1, 50.7, 9.8, 2.3, 2.3),
    ("宁夏回族自治区", 4447.7, 4174.8, 273.0, 41.6, 8.5, 3.0),
    ("新疆维吾尔自治区", 9963.4, 9917.6, 45.8, 8.4, 5.7, 0.5),
)

# 各省分布式光伏负荷重心坐标（供独立分布式出力预测回退使用，当某省暂无集中式光伏站重心时兜底）
_PROVINCE_FALLBACK_COORDS: dict[str, tuple[float, float]] = {
    "北京市": (39.90, 116.41),
    "天津市": (39.13, 117.20),
    "河北省": (38.04, 114.51),
    "山西省": (37.87, 112.55),
    "内蒙古自治区": (40.84, 111.75),
    "辽宁省": (41.80, 123.43),
    "吉林省": (43.82, 125.32),
    "黑龙江省": (45.80, 126.53),
    "上海市": (31.23, 121.47),
    "江苏省": (32.06, 118.80),
    "浙江省": (30.27, 120.15),
    "安徽省": (31.82, 117.23),
    "福建省": (26.07, 119.30),
    "江西省": (28.68, 115.86),
    "山东省": (36.65, 117.12),
    "河南省": (34.75, 113.62),
    "湖北省": (30.59, 114.31),
    "湖南省": (28.23, 112.94),
    "广东省": (23.13, 113.26),
    "广西壮族自治区": (22.82, 108.37),
    "海南省": (20.04, 110.20),
    "重庆市": (29.56, 106.55),
    "四川省": (30.57, 104.07),
    "贵州省": (26.65, 106.63),
    "云南省": (25.04, 102.71),
    "西藏自治区": (29.65, 91.17),
    "陕西省": (34.34, 108.94),
    "甘肃省": (36.06, 103.83),
    "青海省": (36.62, 101.78),
    "宁夏回族自治区": (38.49, 106.23),
    "新疆维吾尔自治区": (43.83, 87.62),
}


def seed_records() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for prov, tot, cent, dist, house, new_dist, new_house in _OFFICIAL_2026Q3_WAN_KW:
        dist_gw = round(dist / 100.0, 3)
        house_gw = round(house / 100.0, 3)
        comm_gw = round(max(0.0, dist - house) / 100.0, 3)
        new_dist_gw = round(new_dist / 100.0, 3)
        new_house_gw = round(new_house / 100.0, 3)
        new_comm_gw = round(max(0.0, new_dist - new_house) / 100.0, 3)
        rows.append(
            {
                "period": OFFICIAL_SEED_PERIOD,
                "province": prov,
                "total_pv_gw": round(tot / 100.0, 3),
                "centralized_pv_gw": round(cent / 100.0, 3),
                "distributed_pv_gw": dist_gw,
                "household_pv_gw": house_gw,
                "commercial_pv_gw": comm_gw,
                "ytd_new_distributed_gw": new_dist_gw,
                "ytd_new_household_gw": new_house_gw,
                "ytd_new_commercial_gw": new_comm_gw,
                "source_title": OFFICIAL_SEED_TITLE,
                "source_url": OFFICIAL_SEED_URL,
            }
        )
    return rows


def ensure_seeded() -> dict[str, Any]:
    """确保独立分布式光伏台账至少包含国家能源局 2026-09 官方 31 省基线，绝不写入集中式 stations_master。"""
    current = store.latest_distributed_pv_provinces()
    if current and len(current.get("provinces") or []) >= 28 and str(current.get("period") or "") >= OFFICIAL_SEED_PERIOD:
        return current
    store.upsert_distributed_pv_provinces(
        OFFICIAL_SEED_PERIOD,
        seed_records(),
        source_title=OFFICIAL_SEED_TITLE,
        source_url=OFFICIAL_SEED_URL,
    )
    return store.latest_distributed_pv_provinces() or {
        "period": OFFICIAL_SEED_PERIOD,
        "source_title": OFFICIAL_SEED_TITLE,
        "source_url": OFFICIAL_SEED_URL,
        "updated_at": store.now_iso(),
        "provinces": seed_records(),
    }


@lru_cache(maxsize=1)
def load_county_catalog() -> tuple[dict[str, Any], ...]:
    """加载全国 2,846 个县级行政区 WGS-84 中心坐标、七普人口/户均人数及能源局 676 整县试点标记。"""
    if not COUNTIES_CATALOG_PATH.exists():
        return ()
    with gzip.open(COUNTIES_CATALOG_PATH, "rt", encoding="utf-8") as fh:
        rows = json.load(fh)
    cleaned: list[dict[str, Any]] = []
    for r in rows:
        prov = site_forecast._normalize_province(r.get("province"))
        if not prov:
            continue
        county_name = str(r["county"])
        is_urban = bool(r.get("urban")) or county_name in {"东莞市", "中山市", "嘉峪关市"}
        cleaned.append(
            {
                "adcode": str(r["adcode"]),
                "province": prov,
                "city": str(r.get("city") or prov),
                "county": county_name,
                "region": site_forecast._region_for_province(prov),
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "pop": int(r.get("pop") or 200000),
                "hh_size": float(r.get("hh_size") or 2.65),
                "is_pilot": bool(r.get("is_pilot")),
                "urban": is_urban,
            }
        )
    return tuple(cleaned)


@lru_cache(maxsize=1)
def load_rooftop_priors() -> dict[str, dict[str, float]]:
    """加载 Nature Communications (2023) 全国 351 城卫星建筑屋顶面积（km²）与年总太阳辐射（kWh/m²）先验表。"""
    if not ROOFTOP_PRIOR_PATH.exists():
        return {}
    try:
        raw = json.loads(ROOFTOP_PRIOR_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                str(k): {
                    "rooftop_area_km2": float(v.get("rooftop_area_km2") or 0.0),
                    "annual_rad_kwh_m2": float(v.get("annual_rad_kwh_m2") or 1350.0),
                }
                for k, v in raw.items()
                if isinstance(v, dict)
            }
    except Exception:
        pass
    return {}


@lru_cache(maxsize=1)
def load_projects_seed() -> tuple[dict[str, Any], ...]:
    """加载历史核验的 6,181 座精确坐标工商业/屋顶分布式光伏项目种子（严格独立于集中式主库）。"""
    if not PROJECTS_SEED_PATH.exists():
        return ()
    try:
        with gzip.open(PROJECTS_SEED_PATH, "rt", encoding="utf-8") as fh:
            rows = json.load(fh)
        return tuple(rows) if isinstance(rows, list) else ()
    except Exception:
        return ()


_MISGEOCODED_GEM_PROJECT_IDS: tuple[str, ...] = (
    "dpv_gem:L100001031255",  # 太原杏花岭 -> 错标青海玛沁
    "dpv_gem:L100001030552",  # 四川广元宝珠寺 -> 错标湖南渌口
    "dpv_gem:L100001031337",  # 天津蓟州 -> 错标湖南南县
    "dpv_gem:L100001030449",  # 安徽康恒生物 -> 错标新疆霍城
    "dpv_gem:L100001030616",  # 浙江双兔新材料 -> 错标四川广安
    "dpv_gem:L100001031386",  # 钱塘区杭州交联物流 -> 错标四川广安
    "dpv_gem:L100001030561",  # 钱塘区杭州味全 -> 错标四川广安
    "dpv_gem:L100001030723",  # 钱塘区杭州网捷 -> 错标四川广安
    "dpv_gem:L100001030465",  # 广州发展南沙珠江啤酒 -> 错标海南三亚
    "dpv_gem:L100001030637",  # 广州发展广州电缆厂 -> 错标海南三亚
    "dpv_gem:L100001031385",  # 杭州微光电子 -> 错标广东揭阳
    "dpv_gem:L100001030887",  # 深圳奔达康电缆 -> 错标云南文山
    "dpv_gem:L100001030885",  # 深圳光明区联想 -> 错标黑龙江伊春
    "dpv_gem:L100001011793",  # 海南金盘电气武汉分公司 -> 错标海南白沙
    "dpv_gem:L100001014157",  # 上海电气安徽矿机 -> 错标上海黄浦(总部坐标)
    "dpv_gem:L100001014158",  # 上海电气安徽矿机 -> 错标上海黄浦(总部坐标)
)


def _apply_dpv_data_hygiene_once() -> None:
    """一次性幂等清理已确认跨省漂移的 16 条 GEM 种子坐标、修正青海大通县跨界归属，并清理攀枝花盐边县 2841 MW 源表异常值。"""
    if store.get_setting("dpv_data_hygiene_v1", "") == "1":
        return
    store.purge_distributed_pv_projects(_MISGEOCODED_GEM_PROJECT_IDS)
    store.rebind_distributed_pv_project_county(
        "dpv_gem:L100001011335",
        adcode="630121",
        province="青海省",
        city="西宁市",
        county="大通回族土族自治县",
    )
    store.clear_county_override_open_capacity("510422", min_open_mw=2000.0)
    store.set_setting("dpv_data_hygiene_v1", "1")


def ensure_projects_seeded() -> int:
    """幂等确保独立有名有坐标分布式光伏项目库已完成历史种子加载与坐标质检（零 LLM 消耗，仅首次执行）。"""
    inserted = 0
    if store.get_setting("dpv_projects_seeded_v1", "") != "1":
        seed = load_projects_seed()
        inserted = store.bulk_seed_distributed_pv_projects(list(seed)) if seed else 0
        store.set_setting("dpv_projects_seeded_v1", "1")
    _apply_dpv_data_hygiene_once()
    return inserted


_DPV_PARK_RE = re.compile(r"工业园|产业园|物流园|经济开发区|高新区|科技园|示范园|园区|保税区|港口|机场|高铁|医院|学校")
_DPV_HOUSE_RE = re.compile(r"户用|整县|整村|农房|村级|扶贫|乡村振兴")
_DPV_ROOF_RE = re.compile(r"屋顶|屋面|厂房|车棚|车间|仓库|BIPV|rooftop", re.I)


def classify_distributed_category(name: str, title: str = "") -> str:
    txt = f"{name or ''} {title or ''}"
    if _DPV_HOUSE_RE.search(txt):
        return "household_cluster"
    if _DPV_PARK_RE.search(txt):
        return "industrial_park"
    if _DPV_ROOF_RE.search(txt):
        return "rooftop"
    return "commercial"


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def resolve_county_for_point(
    province: str = "",
    city: str = "",
    district: str = "",
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any] | None:
    """将有名分布式光伏项目精确落位到 6 位县级行政区划码：优先区县名匹配，其次按精确经纬度匹配同省最近县中心。"""
    if district:
        hit = resolve_county_adcode(province, city, district)
        if hit:
            return hit
    if lat is None or lon is None:
        return None
    lat_f, lon_f = float(lat), float(lon)
    if not (15.0 <= lat_f <= 56.0 and 70.0 <= lon_f <= 138.0):
        return None
    catalog = load_county_catalog()
    if not catalog:
        return None
    norm_p = site_forecast._normalize_province(province) if province else ""
    pool = [c for c in catalog if c["province"] == norm_p] if norm_p else list(catalog)
    if pool:
        best = min(pool, key=lambda c: _haversine_km(lat_f, lon_f, c["lat"], c["lon"]))
        if _haversine_km(lat_f, lon_f, best["lat"], best["lon"]) <= 120.0:
            return best
    best_all = min(catalog, key=lambda c: _haversine_km(lat_f, lon_f, c["lat"], c["lon"]))
    if _haversine_km(lat_f, lon_f, best_all["lat"], best_all["lon"]) <= 80.0:
        return best_all
    return None


def archive_named_distributed_project(raw: dict[str, Any]) -> dict[str, Any] | None:
    """将识别到的有名有坐标工商业/屋顶分布式光伏项目自动归档到独立 distributed_pv_projects 表，绝不混入集中式主库。"""
    name = str(raw.get("name") or "").strip()[:140]
    cap_kw = raw.get("capacity_kw")
    if cap_kw is None and raw.get("capacity_mw") is not None:
        cap_kw = float(raw["capacity_mw"]) * 1000.0
    if not name or cap_kw is None:
        return None
    cap_f = float(cap_kw)
    if cap_f < 500.0 or cap_f > 50000.0:
        return None
    lat = raw.get("latitude")
    lon = raw.get("longitude")
    if lat is None or lon is None:
        return None
    lat_f, lon_f = float(lat), float(lon)
    if not (18.0 <= lat_f <= 54.0 and 73.0 <= lon_f <= 136.0):
        return None

    target = resolve_county_for_point(
        province=str(raw.get("province") or ""),
        city=str(raw.get("city") or ""),
        district=str(raw.get("district") or ""),
        lat=lat_f,
        lon=lon_f,
    )
    if not target:
        return None

    src = str(raw.get("source") or "news_grid").strip()
    src_id = str(raw.get("source_id") or "").strip()
    sig = hashlib.sha256(f"{target['adcode']}|{name}|{round(cap_f, 0)}".encode("utf-8")).hexdigest()[:12]
    pid = f"dpv_{src}:{src_id}" if src_id else f"dpv_{src}:{sig}"
    rec = {
        "id": pid,
        "name": name,
        "capacity_kw": round(cap_f, 1),
        "latitude": round(lat_f, 5),
        "longitude": round(lon_f, 5),
        "adcode": target["adcode"],
        "province": target["province"],
        "city": target["city"],
        "county": target["county"],
        "category": classify_distributed_category(name, str(raw.get("source_title") or "")),
        "coord_precision": str(raw.get("coord_precision") or "baidu_poi"),
        "owner_name": str(raw.get("owner_name") or "").strip()[:100],
        "source": src,
        "source_id": src_id,
        "source_url": str(raw.get("source_url") or "").strip()[:500],
        "source_title": str(raw.get("source_title") or "").strip()[:200],
        "raw_excerpt": str(raw.get("raw_excerpt") or raw.get("evidence") or "").strip()[:500],
    }
    if store.upsert_distributed_pv_project(rec):
        return rec
    return None


def rescue_excluded_distributed_candidates(limit: int = 500) -> int:
    """零 LLM 自动回捞：把历史上被集中式门禁拦截的有名有坐标分布式光伏候选项目恢复至独立 distributed_pv_projects 表。"""
    ensure_projects_seeded()
    rows = store.list_excluded_distributed_candidates(limit=limit)
    rescued = 0
    for cand in rows:
        archived = archive_named_distributed_project(cand)
        if archived:
            rescued += 1
    return rescued


_ETHNIC_AUTO_SUFFIX_RE = re.compile(
    r"(?:(?:各族|联合|汉族|壮族|满族|回族|苗族|维吾尔族|土家族|彝族|蒙古族|藏族|布依族|侗族|瑶族|朝鲜族|白族|哈尼族|哈萨克族|黎族|傣族|畲族|傈僳族|仡佬族|东乡族|高山族|拉祜族|水族|佤族|纳西族|羌族|土族|仫佬族|锡伯族|柯尔克孜族|达斡尔族|景颇族|毛南族|撒拉族|布朗族|塔吉克族|阿昌族|普米族|鄂温克族|怒族|京族|基诺族|德昂族|保安族|俄罗斯族|裕固族|乌孜别克族|门巴族|鄂伦春族|独龙族|塔塔尔族|赫哲族|珞巴族)+自治[县旗]|自治县|自治旗|林区|特区|新区|矿区|市|区|县|旗)$"
)
_CITY_SUFFIX_RE = re.compile(
    r"(?:(?:蒙古族|藏族|回族|维吾尔族|哈萨克族|彝族|苗族|侗族|布依族|土家族|壮族|瑶族|白族|傣族|景颇族|哈尼族|傈僳族|朝鲜族|羌族|柯尔克孜族)+自治州|自治州|地区|盟|市)$"
)
_COUNTY_NOISE_PREFIX_RE = re.compile(r"^(?:国网|南方电网|广东电网|广西电网|海南电网|云南电网|贵州电网)")
_COUNTY_NOISE_SUFFIX_RE = re.compile(
    r"(?:供电公司|供电局|供电分公司|供电服务中心|电力公司|发改委|发改局|能源局|本级|直属|城区供电中心|县本级|市本级|区本级)$"
)

# 电网承载力公示中高频出现的国家级新区/经开区/托管区到标准 6 位行政区划码的精确映射（均已对照 china_counties.json.gz 核验）
_COUNTY_ADCODE_ALIASES: dict[tuple[str, str], str] = {
    ("山东省", "西海岸新区"): "370211",
    ("山东省", "青岛西海岸新区"): "370211",
    ("山东省", "黄岛"): "370211",
    ("山东省", "莱芜"): "370116",
    ("江苏省", "苏州工业园区"): "320506",
    ("江苏省", "工业园区"): "320506",
    ("江苏省", "苏州高新区"): "320505",
    ("江苏省", "高新区"): "320505",
    ("江苏省", "江北新区"): "320111",
    ("江苏省", "南京江北新区"): "320111",
    ("江苏省", "新吴"): "320214",
    ("江苏省", "无锡高新区"): "320214",
    ("江苏省", "江阴"): "320281",
    ("江苏省", "昆山"): "320583",
    ("浙江省", "钱塘新区"): "330114",
    ("浙江省", "杭州钱塘新区"): "330114",
    ("浙江省", "义乌"): "330782",
    ("浙江省", "北仑"): "330206",
    ("浙江省", "鹿城"): "330302",
    ("广东省", "顺德"): "440606",
    ("广东省", "南海"): "440605",
    ("广东省", "东莞"): "441900",
    ("广东省", "中山"): "442000",
    ("湖北省", "东湖新技术开发区"): "420111",
    ("湖北省", "东湖高新区"): "420111",
    ("湖北省", "武汉东湖高新区"): "420111",
    ("陕西省", "西咸新区"): "610402",
    ("重庆市", "两江新区"): "500112",
    ("四川省", "天府新区"): "510116",
    ("四川省", "四川天府新区"): "510116",
    ("河北省", "雄安新区"): "130629",
    ("福建省", "平潭综合实验区"): "350128",
    ("福建省", "平潭"): "350128",
    ("辽宁省", "金普新区"): "210213",
    ("海南省", "洋浦经济开发区"): "460400",
    ("海南省", "洋浦"): "460400",
    ("天津市", "滨海"): "120116",
    ("天津市", "滨海新区"): "120116",
    ("甘肃省", "嘉峪关"): "620200",
}


def _county_short_name(name: str) -> str:
    s = _ETHNIC_AUTO_SUFFIX_RE.sub("", (name or "").strip())
    return s if len(s) >= 2 else (name or "").strip()


def _city_short_name(name: str) -> str:
    s = _CITY_SUFFIX_RE.sub("", (name or "").strip())
    return s if len(s) >= 2 else (name or "").strip()


@lru_cache(maxsize=1)
def _county_lookup_index() -> dict[str, Any]:
    catalog = load_county_catalog()
    by_adcode: dict[str, dict[str, Any]] = {}
    by_p_city_c: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_p_c: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_p_city_s: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    by_p_s: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_city_c: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_exact_c: dict[str, list[dict[str, Any]]] = {}
    by_short_c: dict[str, list[dict[str, Any]]] = {}
    by_province: dict[str, list[dict[str, Any]]] = {}
    by_p_city: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in catalog:
        by_adcode[item["adcode"]] = item
        p = item["province"]
        cs = _city_short_name(item["city"])
        cn = item["county"]
        sh = _county_short_name(cn)
        by_p_city_c[(p, cs, cn)] = item
        by_p_c.setdefault((p, cn), []).append(item)
        by_p_city_s.setdefault((p, cs, sh), []).append(item)
        by_p_s.setdefault((p, sh), []).append(item)
        by_city_c.setdefault((cs, cn), []).append(item)
        by_city_c.setdefault((cs, sh), []).append(item)
        by_exact_c.setdefault(cn, []).append(item)
        by_short_c.setdefault(sh, []).append(item)
        by_province.setdefault(p, []).append(item)
        if cs:
            by_p_city.setdefault((p, cs), []).append(item)
    return {
        "by_adcode": by_adcode,
        "by_p_city_c": by_p_city_c,
        "by_p_c": by_p_c,
        "by_p_city_s": by_p_city_s,
        "by_p_s": by_p_s,
        "by_city_c": by_city_c,
        "by_exact_c": by_exact_c,
        "by_short_c": by_short_c,
        "by_province": by_province,
        "by_p_city": by_p_city,
    }


@lru_cache(maxsize=64)
def province_city_short_names(province: str) -> tuple[str, ...]:
    """返回指定省份下全部地级市/盟/州简称（按长度降序），供跨源场址词去重时剥离地市行政前缀。"""
    norm_p = site_forecast._normalize_province(province) if province else ""
    if not norm_p:
        return ()
    idx = _county_lookup_index()
    names = {
        _city_short_name(it.get("city") or "")
        for it in (idx["by_province"].get(norm_p) or ())
        if it.get("city")
    }
    cleaned = [n for n in names if len(n) >= 2]
    cleaned.sort(key=len, reverse=True)
    return tuple(cleaned)


_PROVINCE_EXTRA_ADMIN_ABBR: dict[str, tuple[str, ...]] = {
    "新疆维吾尔自治区": ("巴州", "克州", "昌吉", "博州", "伊犁", "塔城", "阿勒泰", "哈密", "吐鲁番", "阿克苏", "喀什", "和田", "克拉玛依", "乌鲁木齐"),
    "内蒙古自治区": ("兴安", "锡盟", "乌盟", "伊盟", "巴盟", "阿盟", "蒙东", "蒙西", "呼伦贝尔", "通辽", "赤峰", "锡林郭勒", "乌兰察布", "鄂尔多斯", "巴彦淖尔", "阿拉善", "乌拉特中旗", "乌拉特后旗", "阿拉善右旗", "阿拉善左旗"),
    "宁夏回族自治区": ("宁东",),
    "青海省": ("海西", "海南", "海北", "海东", "黄南", "果洛", "玉树"),
    "四川省": ("甘孜", "凉山", "阿坝"),
    "云南省": ("文山", "红河", "大理", "楚雄", "迪庆", "怒江", "德宏", "西双版纳"),
    "贵州省": ("黔南", "黔东南", "黔西南"),
    "湖南省": ("湘西",),
    "吉林省": ("延边",),
}


@lru_cache(maxsize=64)
def province_admin_short_names(province: str) -> tuple[str, ...]:
    """返回指定省份全部地级市、区县及常用地州简称（按长度降序），用于 GEM 英文区县与中文补录对称剥离行政名。"""
    norm_p = site_forecast._normalize_province(province) if province else ""
    if not norm_p:
        return ()
    idx = _county_lookup_index()
    names: set[str] = set(_PROVINCE_EXTRA_ADMIN_ABBR.get(norm_p, ()))
    for it in idx["by_province"].get(norm_p) or ():
        city_s = _city_short_name(it.get("city") or "")
        if len(city_s) >= 2:
            names.add(city_s)
        full_c = (it.get("county") or "").strip()
        if len(full_c) >= 2:
            names.add(full_c)
        short_c = re.sub(
            r"(?:自治县|自治旗|联合旗|前旗|中旗|后旗|左旗|右旗|新区|矿区|林区|特区|区|县|市|旗)$",
            "",
            full_c,
        )
        if len(short_c) >= 2:
            names.add(short_c)
    cleaned = [n for n in names if len(n) >= 2]
    cleaned.sort(key=len, reverse=True)
    return tuple(cleaned)



def resolve_county_adcode(
    province: str = "",
    city: str = "",
    county_name: str = "",
    *,
    adcode: str = "",
) -> dict[str, Any] | None:
    """将 AI 或官方公告提取的「省/市/区县（含民族自治县简写、电网供电公司名、国家级新区）」精确对齐到标准 6 位行政区划码。"""
    idx = _county_lookup_index()
    if adcode and adcode.strip() in idx["by_adcode"]:
        return idx["by_adcode"][adcode.strip()]

    raw_c = (county_name or "").strip()
    if not raw_c:
        return None
    # 剔除括注、供电公司前后缀、省市前缀
    clean_c = re.sub(r"[（(][^）)]{1,24}[）)]", "", raw_c).strip()
    clean_c = _COUNTY_NOISE_PREFIX_RE.sub("", clean_c).strip()
    clean_c = _COUNTY_NOISE_SUFFIX_RE.sub("", clean_c).strip()
    clean_c = re.sub(r"[\s·•]+", "", clean_c)
    if not clean_c or clean_c in {"合计", "总计", "小计", "全省", "全市", "全区", "本级", "市本级", "其他", "其它"}:
        return None

    norm_p = site_forecast._normalize_province(province) if province else ""
    city_s = _city_short_name(city) if city else ""

    # 若县名自带省前缀或地市前缀（如 "青海省西宁市城东区" / "平凉市崆峒区"），顺带剥离以提升命中率
    if norm_p:
        p_short = re.sub(r"(?:省|市|自治区|壮族|回族|维吾尔)$", "", norm_p)
        for pref in (norm_p, p_short):
            if pref and clean_c.startswith(pref) and len(clean_c) > len(pref) + 1:
                clean_c = clean_c[len(pref):]
                break
    if city_s and clean_c.startswith(city_s) and len(clean_c) > len(city_s) + 1:
        rest = clean_c[len(city_s):]
        if rest.startswith(("市", "州", "盟")):
            rest = rest[1:]
        if len(rest) >= 2:
            clean_c = rest
    elif not city_s:
        m_cc = re.match(r"^([\u4e00-\u9fa5]{2,6}?)(?:市|地区|盟|自治州)([\u4e00-\u9fa5]{2,12}(?:区|县|市|旗))$", clean_c)
        if m_cc:
            city_s = _city_short_name(m_cc.group(1))
            clean_c = m_cc.group(2)

    short_c = _county_short_name(clean_c)

    # 1) 国家级新区/高新区精确别名表
    if norm_p:
        for alias_key in (clean_c, short_c):
            hit_code = _COUNTY_ADCODE_ALIASES.get((norm_p, alias_key))
            if hit_code and hit_code in idx["by_adcode"]:
                return idx["by_adcode"][hit_code]

    # 2) 省 + 市 + 县全称 / 简称
    if norm_p and city_s:
        hit = idx["by_p_city_c"].get((norm_p, city_s, clean_c))
        if hit:
            return hit
        cands = idx["by_p_city_s"].get((norm_p, city_s, short_c)) or []
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            # 区分同市同名「市 vs 县」（如 临夏市 vs 临夏县、和田市 vs 和田县）
            for item in cands:
                if item["county"] == clean_c or (clean_c[-1:] and item["county"].endswith(clean_c[-1:])):
                    return item

    # 3) 省 + 县全称 / 简称（仅在无歧义或可按后缀区分时命中）
    if norm_p:
        cands_exact = idx["by_p_c"].get((norm_p, clean_c)) or []
        if len(cands_exact) == 1:
            return cands_exact[0]
        cands_short = idx["by_p_s"].get((norm_p, short_c)) or []
        if len(cands_short) == 1:
            return cands_short[0]
        if len(cands_short) > 1:
            if city_s:
                narrowed = [it for it in cands_short if _city_short_name(it["city"]) == city_s]
                if len(narrowed) == 1:
                    return narrowed[0]
            # 仅当目标带明确行政后缀（市/县/区/旗）且唯一匹配时消歧
            if clean_c[-1:] in {"市", "县", "区", "旗"}:
                narrowed = [it for it in cands_short if it["county"].endswith(clean_c[-1:])]
                if len(narrowed) == 1:
                    return narrowed[0]

    # 4) 缺省省份但提供了地市名（如标题仅写“邢台市/台州市”）
    if not norm_p and city_s:
        for k in ((city_s, clean_c), (city_s, short_c)):
            cands = idx["by_city_c"].get(k) or []
            if len(cands) == 1:
                return cands[0]

    # 5) 全局唯一县名兜底（仅无省份且全国 2,846 县中绝对唯一时启用，严防同名区误挂）
    if not norm_p:
        cands = idx["by_exact_c"].get(clean_c) or []
        if len(cands) == 1:
            return cands[0]
        if len(short_c) >= 2:
            cands2 = idx["by_short_c"].get(short_c) or []
            if len(cands2) == 1:
                return cands2[0]

    return None


_GENERIC_SHORT_COUNTY_STOPWORDS = frozenset(
    {
        "中心", "城关", "城区", "郊区", "矿区", "新区", "高新", "开发", "示范",
        "新华", "前进", "光明", "和平", "胜利", "团结", "红旗", "朝阳", "建设",
        "长安", "中山", "西山", "东山", "南山", "北山", "金山", "青山", "白云",
        "振兴", "兴隆", "新安", "平安", "永安", "兴安", "长兴", "宁安", "清河",
        "东风", "南风", "新风", "大风", "海风", "清风", "长风", "春风", "金风",
        "龙源", "华能", "华电", "大唐", "三峡", "国能", "中核", "中煤", "京能",
        "能源", "电力", "风光", "绿能", "新能", "光电", "风电",
    }
)


def find_county_in_text(
    text: str,
    *,
    province: str = "",
    city: str = "",
    allow_city_seat: bool = False,
) -> dict[str, Any] | None:
    """从完整场站名/位置描述中扫描匹配国标 2,846 县中心（优先全称最长匹配，次选省内无歧义简称；海上风电或明确地市可按地市驻地县保底）。"""
    hay = re.sub(r"[\s·•\-—]+", "", (text or "").strip())
    if len(hay) < 2 and not (allow_city_seat and city):
        return None
    idx = _county_lookup_index()
    norm_p = site_forecast._normalize_province(province) if province else ""
    city_s = _city_short_name(city) if city else ""

    pool: list[dict[str, Any]] = []
    if norm_p and city_s:
        pool = list(idx["by_p_city"].get((norm_p, city_s)) or [])
    if not pool and norm_p:
        pool = list(idx["by_province"].get(norm_p) or [])

    if pool and hay:
        # 1) 全称最长匹配（如 达尔罕茂明安联合旗 / 乌拉特中旗 / 射阳县 / 木垒县）
        exact_hits = [it for it in pool if len(it["county"]) >= 2 and it["county"] in hay]
        if exact_hits:
            exact_hits.sort(key=lambda x: len(x["county"]), reverse=True)
            return exact_hits[0]
        # 2) 省/市内简称最长匹配（跳过易撞通用词的 2 字简称，除非在省内唯一且不在停用词表）
        short_hits: list[tuple[int, dict[str, Any]]] = []
        for it in pool:
            sh = _county_short_name(it["county"])
            if len(sh) < 2 or sh in _GENERIC_SHORT_COUNTY_STOPWORDS:
                continue
            if sh in hay:
                short_hits.append((len(sh), it))
        if short_hits:
            short_hits.sort(key=lambda x: x[0], reverse=True)
            top_len = short_hits[0][0]
            top_cands = [it for ln, it in short_hits if ln == top_len]
            if len(top_cands) == 1:
                return top_cands[0]

    # 3) 若未指明省，从全国地市/唯一县全称（>=3字带行政后缀）里精确扫描
    if not norm_p and hay:
        for m in re.finditer(r"([\u4e00-\u9fa5]{2,8}(?:自治县|自治旗|联合旗|县|旗|市|区))", hay):
            tok = m.group(1)
            cands = idx["by_exact_c"].get(tok) or []
            if len(cands) == 1:
                return cands[0]

    # 4) 海上风电或仅精确到地市的远郊风电：按省+地市驻地县保底落位（兼容阳江/盐城/湛江/张掖/大连等）
    if allow_city_seat:
        if norm_p and city_s:
            c_rows = idx["by_p_city"].get((norm_p, city_s)) or []
            if c_rows:
                return c_rows[0]
        if norm_p and hay:
            for (p_k, cs_k), c_rows in idx["by_p_city"].items():
                if p_k == norm_p and len(cs_k) >= 2 and cs_k in hay and c_rows:
                    return c_rows[0]
        elif not norm_p and city_s:
            matched_rows = [rows for (_p, cs_k), rows in idx["by_p_city"].items() if cs_k == city_s and rows]
            if len(matched_rows) == 1:
                return matched_rows[0][0]
    return None


def _build_county_rows_for_province(
    prov_item: dict[str, Any],
    base_counties: list[dict[str, Any]],
    overrides_by_adcode: dict[str, dict[str, Any]],
    period: str,
    proj_stats_by_adcode: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """在省级国家能源局官方总量硬约束下，将分布式光伏（工商业/户用双通道）精确落位到全县级中心。

    - A 类覆盖（official_measured）：已获取县级官方实测已并网容量，直接锁定装机容量；
      当全省 100% 区县均为较早季度实测且总量与最新能源局省级口径偏差 >3% 时，保留各县真实占比等比同步至最新省级总量；
    - B 类覆盖（grid_warning_calibrated）：已自动采集到县级承载力红/黄/绿预警及可开放容量，
      结合连续饱和度系数（红区零余量 1.48×、红区 1.34×、黄区偏紧 1.18×、黄区 1.06×、绿区 0.86×/0.78×）校准权重；
    - 物理与观测双先验：融合 Nature Communications 全国 351 城卫星屋顶面积与年辐照度先验、
      已归档有名工商业屋顶项目实证密度与物理下限约束（县装机 ≥ 县内已观测有名项目之和），
      严格保证全省总和与国家能源局官方口径一致且绝不重算。
    """
    prov_dist_mw = float(prov_item.get("distributed_pv_gw") or 0.0) * 1000.0
    prov_house_mw = float(prov_item.get("household_pv_gw") or 0.0) * 1000.0
    prov_comm_mw = float(prov_item.get("commercial_pv_gw") or max(0.0, prov_dist_mw / 1000.0 - prov_house_mw / 1000.0)) * 1000.0
    prov_house_ratio = prov_house_mw / max(prov_dist_mw, 0.001) if prov_dist_mw > 0 else 0.4
    proj_map = proj_stats_by_adcode or {}

    if not base_counties:
        return []

    # 1) 卫星屋顶面积与年太阳辐射空间先验（按地市人口密度折算人均屋顶指数）
    rooftop_priors = load_rooftop_priors()
    city_pop_sum: dict[str, float] = {}
    for base in base_counties:
        c_name = base["city"]
        city_pop_sum[c_name] = city_pop_sum.get(c_name, 0.0) + max(10000.0, float(base["pop"]))

    raw_rpc: dict[str, float] = {}
    raw_rad: dict[str, float] = {}
    county_rooftop_km2: dict[str, float] = {}
    for base in base_counties:
        adcode = base["adcode"]
        prov = base["province"]
        prior = rooftop_priors.get(f"{prov}|{base['county']}") or rooftop_priors.get(f"{prov}|{base['city']}")
        if prior and prior.get("rooftop_area_km2", 0.0) > 0:
            is_county_direct = f"{prov}|{base['county']}" in rooftop_priors
            denom_pop = float(base["pop"]) if is_county_direct else city_pop_sum.get(base["city"], float(base["pop"]))
            raw_rpc[adcode] = prior["rooftop_area_km2"] / max(denom_pop / 10000.0, 1.0)
            county_rooftop_km2[adcode] = round(
                prior["rooftop_area_km2"] * (1.0 if is_county_direct else (float(base["pop"]) / max(denom_pop, 1.0))),
                2,
            )
            if prior.get("annual_rad_kwh_m2", 0.0) > 0:
                raw_rad[adcode] = prior["annual_rad_kwh_m2"]

    med_rpc = sorted(raw_rpc.values())[len(raw_rpc) // 2] if raw_rpc else 0.0
    avg_rad = (sum(raw_rad.values()) / len(raw_rad)) if raw_rad else 0.0

    measured_rows: dict[str, dict[str, Any]] = {}
    unmeasured: list[dict[str, Any]] = []
    sum_meas_house = 0.0
    sum_meas_comm = 0.0

    for base in base_counties:
        ov = overrides_by_adcode.get(base["adcode"])
        if ov and ov.get("distributed_mw") is not None and float(ov["distributed_mw"]) > 0:
            dist_mw = float(ov["distributed_mw"])
            if ov.get("household_mw") is not None and ov.get("commercial_mw") is not None:
                h_mw = float(ov["household_mw"])
                c_mw = float(ov["commercial_mw"])
            else:
                adj_h_ratio = max(0.05, min(0.95, prov_house_ratio * (0.65 if base["urban"] else 1.15)))
                h_mw = round(dist_mw * adj_h_ratio, 2)
                c_mw = round(max(0.0, dist_mw - h_mw), 2)
            sum_meas_house += h_mw
            sum_meas_comm += c_mw
            measured_rows[base["adcode"]] = {
                "distributed_mw": round(dist_mw, 2),
                "household_mw": round(h_mw, 2),
                "commercial_mw": round(c_mw, 2),
                "grid_warning": str(ov.get("grid_warning") or ""),
                "open_capacity_mw": ov.get("open_capacity_mw"),
                "data_source": "official_measured",
                "source_title": str(ov.get("source_title") or "县级电网/能源局实测台账"),
                "source_url": str(ov.get("source_url") or ""),
                "period": str(ov.get("period") or period),
                "vintage_scaled": False,
            }
        else:
            unmeasured.append(base)

    # 2) 全县实测但实测期数早于能源局最新期数，或地方电网仅报配电网侧口径明显低于能源局全口径（如海南 2786 MW vs 3820 MW）时，
    # 保留各县官方实测相对份额，等比对齐至国家能源局权威省总，确保全国 31 省严密守恒
    if not unmeasured and measured_rows and prov_dist_mw > 0:
        sum_meas_total = sum(m["distributed_mw"] for m in measured_rows.values())
        prov_key = store._period_sort_key(period)
        max_meas_key = max((store._period_sort_key(m["period"]) for m in measured_rows.values()), default=(0, 0))
        older_vintage_gap = (
            max_meas_key > (0, 0)
            and max_meas_key < prov_key
            and abs(sum_meas_total - prov_dist_mw) / prov_dist_mw > 0.03
        )
        grid_scope_shortfall = sum_meas_total < prov_dist_mw * 0.95
        if sum_meas_total > 0 and (older_vintage_gap or grid_scope_shortfall):
            scale = prov_dist_mw / sum_meas_total
            for m in measured_rows.values():
                scaled_dist = round(m["distributed_mw"] * scale, 2)
                scaled_house = round(m["household_mw"] * scale, 2)
                scaled_comm = round(max(0.0, scaled_dist - scaled_house), 2)
                m["distributed_mw"] = scaled_dist
                m["household_mw"] = scaled_house
                m["commercial_mw"] = scaled_comm
                m["vintage_scaled"] = True

    rem_house_mw = max(0.0, prov_house_mw - sum_meas_house)
    rem_comm_mw = max(0.0, prov_comm_mw - sum_meas_comm)

    # 3) 双通道物理/观测融合降尺度权重 + 连续电网承载力饱和度校准 + 有名项目物理下限
    w_house_list: list[float] = []
    w_comm_list: list[float] = []
    comm_floors: list[float] = []
    for base in unmeasured:
        adcode = base["adcode"]
        ov = overrides_by_adcode.get(adcode)
        warning = str(ov.get("grid_warning") or "") if ov else ""
        open_mw = ov.get("open_capacity_mw") if ov else None
        if warning == "red":
            warn_mult = 1.48 if (open_mw is not None and float(open_mw) <= 1.0) else 1.34
        elif warning == "yellow":
            warn_mult = 1.18 if (open_mw is not None and float(open_mw) < 20.0) else 1.06
        elif warning == "green":
            warn_mult = 0.78 if (open_mw is not None and float(open_mw) > 500.0) else 0.86
        else:
            warn_mult = 1.0

        roof_factor = 1.0
        if med_rpc > 0 and adcode in raw_rpc:
            roof_factor = max(0.65, min(1.85, (raw_rpc[adcode] / med_rpc) ** 0.55))
        rad_factor = 1.0
        if avg_rad > 0 and adcode in raw_rad:
            rad_factor = max(0.88, min(1.15, (raw_rad[adcode] / avg_rad) ** 0.35))

        p_stat = proj_map.get(adcode) or {}
        named_mw = float(p_stat.get("total_mw") or 0.0)
        ci_emp_boost = 1.0 + min(1.35, named_mw / 40.0) if named_mw > 0 else 1.0

        households = max(1000.0, float(base["pop"]) / max(1.2, float(base["hh_size"])))
        rural_mult = 0.55 if base["urban"] else 1.25
        pilot_h_mult = 1.45 if base["is_pilot"] else 1.0
        w_h = households * rural_mult * pilot_h_mult * warn_mult * (roof_factor ** 0.35) * rad_factor

        pop_scale = max(10000.0, float(base["pop"])) ** 0.95
        ci_mult = 1.45 if base["urban"] else 0.85
        pilot_c_mult = 1.35 if base["is_pilot"] else 1.0
        w_c = pop_scale * ci_mult * pilot_c_mult * warn_mult * roof_factor * rad_factor * ci_emp_boost

        w_house_list.append(w_h)
        w_comm_list.append(w_c)
        comm_floors.append(max(0.0, named_mw))

    sum_wh = sum(w_house_list) or 1.0
    sum_wc = sum(w_comm_list) or 1.0
    sum_floors = sum(comm_floors)
    if sum_floors > rem_comm_mw and sum_floors > 0:
        floor_scale = rem_comm_mw / sum_floors
        comm_floors = [f * floor_scale for f in comm_floors]
        sum_floors = rem_comm_mw
    extra_comm_mw = max(0.0, rem_comm_mw - sum_floors)

    results: list[dict[str, Any]] = []
    unmeas_idx = 0
    for base in base_counties:
        adcode = base["adcode"]
        p_stat = proj_map.get(adcode) or {}
        named_cnt = int(p_stat.get("count") or 0)
        named_mw = round(float(p_stat.get("total_mw") or 0.0), 2)
        exact_cnt = int(p_stat.get("exact_count") or 0)
        exact_mw = round(float(p_stat.get("exact_mw") or 0.0), 2)

        if adcode in measured_rows:
            m = measured_rows[adcode]
            dist_mw = m["distributed_mw"]
            h_mw = m["household_mw"]
            c_mw = m["commercial_mw"]
            warning = m["grid_warning"]
            open_mw = m["open_capacity_mw"]
            data_source = m["data_source"]
            src_title = m["source_title"]
            src_url = m["source_url"]
            rec_period = f"{m['period']}→{period}" if m.get("vintage_scaled") else m["period"]
        else:
            wh = w_house_list[unmeas_idx]
            wc = w_comm_list[unmeas_idx]
            c_floor = comm_floors[unmeas_idx]
            unmeas_idx += 1
            h_mw = round(rem_house_mw * (wh / sum_wh), 2)
            c_mw = round(c_floor + extra_comm_mw * (wc / sum_wc), 2)
            dist_mw = round(h_mw + c_mw, 2)
            ov = overrides_by_adcode.get(adcode)
            warning = str(ov.get("grid_warning") or "") if ov else ""
            open_mw = ov.get("open_capacity_mw") if ov else None
            has_carrying_signal = bool(ov and (warning or open_mw is not None))
            if has_carrying_signal:
                data_source = "grid_warning_calibrated"
                src_title = str(ov.get("source_title") or "电网县级承载力与可开放容量公示")
                src_url = str(ov.get("source_url") or OFFICIAL_SEED_URL)
                rec_period = str(ov.get("period") or period)
            else:
                data_source = "nea_provincial_downscaled"
                src_title = "国家能源局分省口径 + 卫星屋顶面积/实证密度/整县试点降尺度"
                src_url = OFFICIAL_SEED_URL
                rec_period = period

        residual_mw = round(max(0.0, dist_mw - exact_mw), 2)
        results.append(
            {
                "adcode": adcode,
                "province": base["province"],
                "city": base["city"],
                "county": base["county"],
                "region": base["region"],
                "latitude": base["lat"],
                "longitude": base["lon"],
                "distributed_mw": dist_mw,
                "distributed_kw": round(dist_mw * 1000.0, 1),
                "household_mw": h_mw,
                "commercial_mw": c_mw,
                "household_share_pct": round(h_mw / max(dist_mw, 0.01) * 100.0, 1) if dist_mw > 0 else 0.0,
                "is_pilot": base["is_pilot"],
                "urban": base["urban"],
                "population": base["pop"],
                "rooftop_area_km2": county_rooftop_km2.get(adcode),
                "named_project_count": named_cnt,
                "named_project_mw": named_mw,
                "exact_coord_project_count": exact_cnt,
                "exact_coord_mw": exact_mw,
                "residual_mw": residual_mw,
                "grid_warning": warning,
                "open_capacity_mw": open_mw,
                "data_source": data_source,
                "source_title": src_title,
                "source_url": src_url,
                "period": rec_period,
            }
        )
    results.sort(key=lambda x: x["distributed_mw"], reverse=True)
    return results


import threading as _threading
import types as _types

_COUNTY_LEDGER_LOCK = _threading.Lock()
_COUNTY_LEDGER_CACHE: dict[str, Any] = {"stamp": None, "rows": None}


def _ledger_deps_unpatched() -> bool:
    return (
        isinstance(store.latest_distributed_pv_provinces, _types.FunctionType)
        and isinstance(store.list_distributed_pv_county_overrides, _types.FunctionType)
        and isinstance(store.distributed_pv_project_stats, _types.FunctionType)
    )


def build_county_ledger(province: str = "") -> list[dict[str, Any]]:
    """构建全国（或单省）县级独立分布式光伏台账，严格与集中式场站隔离（按分布式表版本缓存）。"""
    norm_prov = site_forecast._normalize_province(province) if province else ""
    unpatched = _ledger_deps_unpatched()
    if unpatched:
        stamp = store.distributed_pv_stamp()
        cached_rows = _COUNTY_LEDGER_CACHE["rows"]
        if _COUNTY_LEDGER_CACHE["stamp"] == stamp and cached_rows is not None:
            if not norm_prov:
                return list(cached_rows)
            return [r for r in cached_rows if r["province"] == norm_prov]

    with _COUNTY_LEDGER_LOCK:
        if unpatched:
            stamp = store.distributed_pv_stamp()
            cached_rows = _COUNTY_LEDGER_CACHE["rows"]
            if _COUNTY_LEDGER_CACHE["stamp"] == stamp and cached_rows is not None:
                if not norm_prov:
                    return list(cached_rows)
                return [r for r in cached_rows if r["province"] == norm_prov]

        raw = ensure_seeded()
        ensure_projects_seeded()
        period = str(raw.get("period") or OFFICIAL_SEED_PERIOD)
        prov_map = {
            site_forecast._normalize_province(p.get("province")): p
            for p in (raw.get("provinces") or [])
            if site_forecast._normalize_province(p.get("province"))
        }

        catalog = load_county_catalog()
        by_prov: dict[str, list[dict[str, Any]]] = {}
        for c in catalog:
            if not unpatched and norm_prov and c["province"] != norm_prov:
                continue
            by_prov.setdefault(c["province"], []).append(c)

        overrides = store.list_distributed_pv_county_overrides(None if unpatched else (norm_prov or None))
        ov_by_adcode = {str(o["adcode"]): o for o in overrides}
        proj_stats = store.distributed_pv_project_stats()
        proj_by_adcode = proj_stats.get("by_adcode") or {}

        all_rows: list[dict[str, Any]] = []
        for prov_name, counties in by_prov.items():
            p_item = prov_map.get(prov_name)
            if not p_item:
                continue
            all_rows.extend(_build_county_rows_for_province(p_item, counties, ov_by_adcode, period, proj_by_adcode))
        all_rows.sort(key=lambda x: x["distributed_mw"], reverse=True)

        if unpatched:
            final_stamp = store.distributed_pv_stamp()
            _COUNTY_LEDGER_CACHE["stamp"] = final_stamp
            _COUNTY_LEDGER_CACHE["rows"] = tuple(all_rows)
            if norm_prov:
                return [r for r in all_rows if r["province"] == norm_prov]
        return all_rows


def all_counties_for_forecast() -> list[dict[str, Any]]:
    """供 site_forecast 按 2,846 个县级中心坐标拉取气象并逐县计算分布式光伏出力使用。"""
    return build_county_ledger()


def all_named_projects_for_forecast() -> list[dict[str, Any]]:
    """供 site_forecast 按有名有坐标工商业/屋顶分布式光伏项目真实经纬度计算精确出力，并在县中心自动扣减残差防重算。"""
    ensure_projects_seeded()
    return store.list_distributed_pv_projects(limit=0, exact_only=True)


def get_projects(
    *,
    province: str = "",
    adcode: str = "",
    city: str = "",
    search: str = "",
    limit: int = 80,
) -> dict[str, Any]:
    """查询独立分布式光伏有名有坐标项目明细（按区县/省份/关键词筛选）。"""
    ensure_projects_seeded()
    norm_prov = site_forecast._normalize_province(province) if province else ""
    rows = store.list_distributed_pv_projects(
        province=norm_prov,
        adcode=adcode,
        city=city,
        search=search,
        limit=max(1, min(limit, 300)),
    )
    items = [
        {
            "id": r["id"],
            "name": r["name"],
            "capacity_mw": round(float(r["capacity_kw"] or 0.0) / 1000.0, 2),
            "capacity_kw": float(r["capacity_kw"] or 0.0),
            "latitude": float(r["latitude"]),
            "longitude": float(r["longitude"]),
            "adcode": r["adcode"],
            "province": r["province"],
            "city": r["city"],
            "county": r["county"],
            "category": r["category"],
            "coord_precision": r["coord_precision"],
            "owner_name": r["owner_name"],
            "source": r["source"],
            "source_url": r["source_url"],
            "source_title": r["source_title"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    total_mw = round(sum(it["capacity_mw"] for it in items), 2)
    return {
        "isolated_from_centralized": True,
        "province": norm_prov or "全国",
        "adcode": adcode.strip(),
        "count": len(items),
        "total_mw": total_mw,
        "items": items,
    }


def get_counties(
    *,
    province: str = "",
    city: str = "",
    search: str = "",
    limit: int = 0,
    county_forecast_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """查询省→市→县三级独立分布式光伏台账，可附带最新逐县 24h 实时预测出力。"""
    raw = ensure_seeded()
    norm_prov = site_forecast._normalize_province(province) if province else ""
    rows = build_county_ledger(norm_prov)

    if city.strip():
        c_key = city.strip()
        rows = [r for r in rows if c_key in r["city"]]
    if search.strip():
        q = search.strip().lower()
        rows = [
            r
            for r in rows
            if q in r["county"].lower() or q in r["city"].lower() or q in r["province"].lower() or q == r["adcode"]
        ]

    # 附带最新逐县出力预测（若已计算缓存）
    if county_forecast_map:
        enriched = []
        for r in rows:
            fc = county_forecast_map.get(r["adcode"])
            if fc:
                enriched.append(
                    {
                        **r,
                        "current_mw": round(float(fc.get("current_kw") or 0.0) / 1000.0, 2),
                        "peak_mw": round(float(fc.get("peak_kw") or 0.0) / 1000.0, 2),
                        "grid_lat": fc.get("grid_lat"),
                        "grid_lon": fc.get("grid_lon"),
                    }
                )
            else:
                enriched.append({**r, "current_mw": None, "peak_mw": None})
        rows = enriched

    # 聚合地市小计
    city_agg: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["province"], r["city"])
        agg = city_agg.setdefault(
            key,
            {
                "province": r["province"],
                "city": r["city"],
                "county_count": 0,
                "pilot_count": 0,
                "measured_count": 0,
                "calibrated_count": 0,
                "named_project_count": 0,
                "named_project_mw": 0.0,
                "distributed_mw": 0.0,
                "household_mw": 0.0,
                "commercial_mw": 0.0,
                "current_mw": 0.0,
                "peak_mw": 0.0,
                "has_forecast": False,
            },
        )
        agg["county_count"] += 1
        if r["is_pilot"]:
            agg["pilot_count"] += 1
        if r["data_source"] == "official_measured":
            agg["measured_count"] += 1
        elif r["data_source"] == "grid_warning_calibrated":
            agg["calibrated_count"] += 1
        agg["named_project_count"] += int(r.get("named_project_count") or 0)
        agg["named_project_mw"] += float(r.get("named_project_mw") or 0.0)
        agg["distributed_mw"] += r["distributed_mw"]
        agg["household_mw"] += r["household_mw"]
        agg["commercial_mw"] += r["commercial_mw"]
        if r.get("current_mw") is not None:
            agg["current_mw"] += float(r["current_mw"])
            agg["peak_mw"] += float(r.get("peak_mw") or 0.0)
            agg["has_forecast"] = True

    cities = sorted(
        (
            {
                "province": v["province"],
                "city": v["city"],
                "county_count": v["county_count"],
                "pilot_count": v["pilot_count"],
                "measured_count": v["measured_count"],
                "calibrated_count": v["calibrated_count"],
                "named_project_count": v["named_project_count"],
                "named_project_mw": round(v["named_project_mw"], 2),
                "distributed_mw": round(v["distributed_mw"], 2),
                "household_mw": round(v["household_mw"], 2),
                "commercial_mw": round(v["commercial_mw"], 2),
                "current_mw": round(v["current_mw"], 2) if v["has_forecast"] else None,
                "peak_mw": round(v["peak_mw"], 2) if v["has_forecast"] else None,
            }
            for v in city_agg.values()
        ),
        key=lambda x: x["distributed_mw"],
        reverse=True,
    )

    total_counties = len(rows)
    measured_count = sum(1 for r in rows if r["data_source"] == "official_measured")
    calibrated_count = sum(1 for r in rows if r["data_source"] == "grid_warning_calibrated")
    warning_count = sum(1 for r in rows if r.get("grid_warning") or r.get("open_capacity_mw") is not None)
    pilot_count = sum(1 for r in rows if r["is_pilot"])
    named_projects_total = sum(int(r.get("named_project_count") or 0) for r in rows)
    named_projects_mw = sum(float(r.get("named_project_mw") or 0.0) for r in rows)
    total_mw = sum(r["distributed_mw"] for r in rows)
    sliced = rows[:limit] if limit and limit > 0 else rows

    return {
        "period": raw.get("period") or OFFICIAL_SEED_PERIOD,
        "province": norm_prov or "全国",
        "isolated_from_centralized": True,
        "summary": {
            "county_count": total_counties,
            "city_count": len(cities),
            "measured_county_count": measured_count,
            "calibrated_county_count": calibrated_count,
            "warning_county_count": warning_count,
            "downscaled_county_count": total_counties - measured_count - calibrated_count,
            "pilot_county_count": pilot_count,
            "named_project_count": named_projects_total,
            "named_project_mw": round(named_projects_mw, 2),
            "distributed_mw": round(total_mw, 2),
            "distributed_gw": round(total_mw / 1000.0, 3),
        },
        "cities": cities,
        "counties": sliced,
    }


def import_county_overrides_csv(
    csv_text: str,
    *,
    period: str = "",
    source_title: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    """解析县级分布式光伏实测/承载力 CSV（按 6 位行政区划码或 省+市+县名 智能对齐）并写入独立覆盖表。"""
    cleaned_text = (csv_text or "").lstrip("\ufeff").strip()
    if not cleaned_text:
        return {"ok": False, "written": 0, "unmatched": [], "message": "CSV 内容为空"}

    reader = csv.DictReader(io.StringIO(cleaned_text))
    if not reader.fieldnames:
        return {"ok": False, "written": 0, "unmatched": [], "message": "未识别到合法表头"}

    def _pick_col(row: dict[str, Any], aliases: tuple[str, ...]) -> str:
        for k, v in row.items():
            if not k:
                continue
            kn = k.strip().lower()
            for a in aliases:
                if a in kn:
                    return str(v or "").strip()
        return ""

    def _parse_float(raw_val: str) -> float | None:
        if not raw_val:
            return None
        m = re.search(r"-?\d+(?:\.\d+)?", raw_val.replace(",", ""))
        return float(m.group(0)) if m else None

    def _norm_warning(raw_val: str) -> str:
        s = raw_val.strip().lower()
        if s in {"red", "红", "红区", "受限", "红色"}:
            return "red"
        if s in {"yellow", "黄", "黄区", "一般", "黄色"}:
            return "yellow"
        if s in {"green", "绿", "绿区", "良好", "绿色"}:
            return "green"
        return ""

    to_write: list[dict[str, Any]] = []
    unmatched: list[str] = []

    for idx, row in enumerate(reader, start=2):
        adcode = _pick_col(row, ("adcode", "行政区划", "区划码", "编码"))
        prov_raw = _pick_col(row, ("province", "省份", "省"))
        city_raw = _pick_col(row, ("city", "地市", "城市", "市"))
        county_raw = _pick_col(row, ("county", "district", "区县", "县区", "县", "区"))
        dist_raw = _pick_col(row, ("distributed_mw", "已并网", "已接入", "分布式", "装机"))
        house_raw = _pick_col(row, ("household_mw", "户用"))
        comm_raw = _pick_col(row, ("commercial_mw", "工商业"))
        warn_raw = _pick_col(row, ("grid_warning", "预警", "红黄绿", "承载力等级"))
        open_raw = _pick_col(row, ("open_capacity_mw", "可开放", "剩余容量"))

        target = resolve_county_adcode(prov_raw, city_raw, county_raw, adcode=adcode)
        dist_mw = _parse_float(dist_raw)
        warn_norm = _norm_warning(warn_raw)
        o_mw = _parse_float(open_raw)
        if not target:
            unmatched.append(f"第{idx}行：{prov_raw}{county_raw or adcode}（未匹配到标准区县）")
            continue
        if (dist_mw is None or dist_mw < 0) and not warn_norm and o_mw is None:
            unmatched.append(f"第{idx}行：{target['province']}{target['county']}（缺少有效容量或预警信息）")
            continue

        # 自动换算万千瓦 -> MW（若表头含 万千瓦 / 万kw）
        unit_scale = 10.0 if any("万千瓦" in (k or "") or "万kw" in (k or "").lower() for k in row.keys()) else 1.0
        h_mw = _parse_float(house_raw)
        c_mw = _parse_float(comm_raw)
        to_write.append(
            {
                "adcode": target["adcode"],
                "province": target["province"],
                "city": target["city"],
                "county": target["county"],
                "distributed_mw": round(dist_mw * unit_scale, 3) if dist_mw is not None and dist_mw > 0 else None,
                "household_mw": round(h_mw * unit_scale, 3) if h_mw is not None else None,
                "commercial_mw": round(c_mw * unit_scale, 3) if c_mw is not None else None,
                "grid_warning": warn_norm,
                "open_capacity_mw": round(o_mw * unit_scale, 3) if o_mw is not None else None,
            }
        )

    written = store.upsert_distributed_pv_county_overrides(
        to_write,
        period=period or OFFICIAL_SEED_PERIOD,
        source_title=source_title or "县级分布式光伏实测/承载力台账",
        source_url=source_url,
    )
    if written > 0:
        site_forecast.reload_station_catalog()
    return {
        "ok": written > 0,
        "written": written,
        "unmatched_count": len(unmatched),
        "unmatched": unmatched[:20],
        "message": f"成功写入 {written} 个县级台账" + (f"（另有 {len(unmatched)} 行未匹配）" if unmatched else ""),
    }


def get_overview() -> dict[str, Any]:
    """返回全国及 31 省独立分布式光伏台账总览（含 2,846 县级聚合统计及有名有坐标项目统计，与集中式场站库完全隔离）。"""
    raw = ensure_seeded()
    ensure_projects_seeded()
    provinces_raw = raw.get("provinces") or []
    provinces: list[dict[str, Any]] = []
    region_agg: dict[str, dict[str, Any]] = {}

    catalog = load_county_catalog()
    prov_county_counts: dict[str, int] = {}
    prov_pilot_counts: dict[str, int] = {}
    for c in catalog:
        prov_county_counts[c["province"]] = prov_county_counts.get(c["province"], 0) + 1
        if c["is_pilot"]:
            prov_pilot_counts[c["province"]] = prov_pilot_counts.get(c["province"], 0) + 1

    overrides = store.list_distributed_pv_county_overrides()
    prov_measured_counts: dict[str, int] = {}
    prov_calibrated_counts: dict[str, int] = {}
    prov_warning_counts: dict[str, int] = {}
    for ov in overrides:
        p = ov["province"]
        has_meas = ov.get("distributed_mw") is not None and float(ov["distributed_mw"]) > 0
        has_warn = bool(ov.get("grid_warning")) or ov.get("open_capacity_mw") is not None
        if has_meas:
            prov_measured_counts[p] = prov_measured_counts.get(p, 0) + 1
        elif has_warn:
            prov_calibrated_counts[p] = prov_calibrated_counts.get(p, 0) + 1
        if has_warn:
            prov_warning_counts[p] = prov_warning_counts.get(p, 0) + 1

    proj_stats = store.distributed_pv_project_stats()
    proj_by_prov = proj_stats.get("by_province") or {}
    rooftop_prior_cities = len(load_rooftop_priors())

    tot_pv = tot_cent = tot_dist = tot_house = tot_comm = tot_new_dist = tot_new_house = tot_new_comm = 0.0
    for item in provinces_raw:
        prov = site_forecast._normalize_province(item.get("province"))
        if not prov:
            continue
        reg = site_forecast._region_for_province(prov)
        t_pv = float(item.get("total_pv_gw") or 0.0)
        c_pv = float(item.get("centralized_pv_gw") or 0.0)
        d_pv = float(item.get("distributed_pv_gw") or 0.0)
        h_pv = float(item.get("household_pv_gw") or 0.0)
        cm_pv = float(item.get("commercial_pv_gw") or max(0.0, d_pv - h_pv))
        nd = float(item.get("ytd_new_distributed_gw") or 0.0)
        nh = float(item.get("ytd_new_household_gw") or 0.0)
        nc = float(item.get("ytd_new_commercial_gw") or max(0.0, nd - nh))

        tot_pv += t_pv
        tot_cent += c_pv
        tot_dist += d_pv
        tot_house += h_pv
        tot_comm += cm_pv
        tot_new_dist += nd
        tot_new_house += nh
        tot_new_comm += nc

        lat, lon = _PROVINCE_FALLBACK_COORDS.get(prov, (35.0, 105.0))
        dist_share_pct = round(d_pv / max(t_pv, 0.001) * 100.0, 1) if t_pv > 0 else 0.0
        house_share_pct = round(h_pv / max(d_pv, 0.001) * 100.0, 1) if d_pv > 0 else 0.0
        p_proj = proj_by_prov.get(prov) or {}
        provinces.append(
            {
                "province": prov,
                "region": reg,
                "latitude": lat,
                "longitude": lon,
                "county_count": prov_county_counts.get(prov, 0),
                "pilot_county_count": prov_pilot_counts.get(prov, 0),
                "measured_county_count": prov_measured_counts.get(prov, 0),
                "calibrated_county_count": prov_calibrated_counts.get(prov, 0),
                "warning_county_count": prov_warning_counts.get(prov, 0),
                "named_project_count": int(p_proj.get("count") or 0),
                "named_project_mw": float(p_proj.get("total_mw") or 0.0),
                "total_pv_gw": round(t_pv, 3),
                "centralized_pv_gw": round(c_pv, 3),
                "distributed_pv_gw": round(d_pv, 3),
                "distributed_kw": round(d_pv * 1e6, 1),
                "household_pv_gw": round(h_pv, 3),
                "commercial_pv_gw": round(cm_pv, 3),
                "distributed_share_pct": dist_share_pct,
                "household_share_pct": house_share_pct,
                "ytd_new_distributed_gw": round(nd, 3),
                "ytd_new_household_gw": round(nh, 3),
                "ytd_new_commercial_gw": round(nc, 3),
            }
        )
        rb = region_agg.setdefault(
            reg,
            {
                "region": reg,
                "province_count": 0,
                "distributed_pv_gw": 0.0,
                "household_pv_gw": 0.0,
                "commercial_pv_gw": 0.0,
                "ytd_new_distributed_gw": 0.0,
            },
        )
        rb["province_count"] += 1
        rb["distributed_pv_gw"] += d_pv
        rb["household_pv_gw"] += h_pv
        rb["commercial_pv_gw"] += cm_pv
        rb["ytd_new_distributed_gw"] += nd

    provinces.sort(key=lambda r: r["distributed_pv_gw"], reverse=True)
    regions = sorted(
        (
            {
                "region": r["region"],
                "province_count": r["province_count"],
                "distributed_pv_gw": round(r["distributed_pv_gw"], 2),
                "household_pv_gw": round(r["household_pv_gw"], 2),
                "commercial_pv_gw": round(r["commercial_pv_gw"], 2),
                "ytd_new_distributed_gw": round(r["ytd_new_distributed_gw"], 2),
            }
            for r in region_agg.values()
        ),
        key=lambda x: x["distributed_pv_gw"],
        reverse=True,
    )
    return {
        "period": raw.get("period") or OFFICIAL_SEED_PERIOD,
        "source_title": raw.get("source_title") or OFFICIAL_SEED_TITLE,
        "source_url": raw.get("source_url") or OFFICIAL_SEED_URL,
        "updated_at": raw.get("updated_at") or "",
        "isolated_from_centralized": True,
        "summary": {
            "province_count": len(provinces),
            "county_count": len(catalog),
            "pilot_county_count": sum(prov_pilot_counts.values()),
            "measured_county_count": sum(prov_measured_counts.values()),
            "calibrated_county_count": sum(prov_calibrated_counts.values()),
            "warning_county_count": sum(prov_warning_counts.values()),
            "named_project_count": int(proj_stats.get("total_projects") or 0),
            "named_project_mw": float(proj_stats.get("total_mw") or 0.0),
            "exact_coord_project_count": int(proj_stats.get("exact_coord_projects") or 0),
            "named_covered_counties": int(proj_stats.get("covered_counties") or 0),
            "rooftop_prior_cities": rooftop_prior_cities,
            "total_pv_gw": round(tot_pv, 2),
            "centralized_pv_gw": round(tot_cent, 2),
            "total_distributed_gw": round(tot_dist, 2),
            "distributed_capacity_kw": round(tot_dist * 1e6, 1),
            "household_gw": round(tot_house, 2),
            "commercial_gw": round(tot_comm, 2),
            "distributed_share_of_pv_pct": round(tot_dist / max(tot_pv, 0.001) * 100.0, 1) if tot_pv > 0 else 0.0,
            "household_share_pct": round(tot_house / max(tot_dist, 0.001) * 100.0, 1) if tot_dist > 0 else 0.0,
            "commercial_share_pct": round(tot_comm / max(tot_dist, 0.001) * 100.0, 1) if tot_dist > 0 else 0.0,
            "ytd_new_distributed_gw": round(tot_new_dist, 2),
            "ytd_new_household_gw": round(tot_new_house, 2),
            "ytd_new_commercial_gw": round(tot_new_comm, 2),
        },
        "regions": regions,
        "provinces": provinces,
    }


def province_distributed_kw_map() -> dict[str, dict[str, Any]]:
    """供 site_forecast.power_outlook 生成独立分布式光伏 24h 聚合出力曲线使用，不混入集中式场站。"""
    ov = get_overview()
    return {item["province"]: item for item in ov["provinces"]}

