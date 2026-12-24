"""全国 31 省独立分布式光伏台账模块（与集中式场站 stations_master 严格隔离）。

数据口径：国家能源局权威发布《光伏发电建设情况》（可再生能源信息管理中心、中国电力企业联合会），
按季度/年度自动同步更新，内置截至 2026 年 9 月底（2026 年前三季度）31 省完整分省官方基线。
"""
from __future__ import annotations

from typing import Any

from .. import site_forecast
from . import store

OFFICIAL_SEED_PERIOD = "2026-09"
OFFICIAL_SEED_TITLE = "国家能源局：2026年前三季度光伏发电建设情况"
OFFICIAL_SEED_URL = "https://www.nea.gov.cn/20261116/f5a85af49499420598ce8e0adfdbba9f/c.html"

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


def get_overview() -> dict[str, Any]:
    """返回全国及 31 省独立分布式光伏台账总览（与集中式场站库完全隔离）。"""
    raw = ensure_seeded()
    provinces_raw = raw.get("provinces") or []
    provinces: list[dict[str, Any]] = []
    region_agg: dict[str, dict[str, Any]] = {}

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
        provinces.append(
            {
                "province": prov,
                "region": reg,
                "latitude": lat,
                "longitude": lon,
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
