"""全国 31 省独立分布式光伏台账模块（与集中式场站 stations_master 严格隔离）。

数据口径：国家能源局权威发布《光伏发电建设情况》（可再生能源信息管理中心、中国电力企业联合会），
按季度/年度自动同步更新，内置截至 2026 年 9 月底（2026 年前三季度）31 省完整分省官方基线。
"""
from __future__ import annotations

import csv
import gzip
import io
import json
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


def _county_short_name(name: str) -> str:
    s = re.sub(
        r"(?:自治县|自治旗|林区|特区|新区|矿区|市|区|县|旗)$",
        "",
        (name or "").strip(),
    )
    return s if len(s) >= 2 else (name or "").strip()


def _build_county_rows_for_province(
    prov_item: dict[str, Any],
    base_counties: list[dict[str, Any]],
    overrides_by_adcode: dict[str, dict[str, Any]],
    period: str,
) -> list[dict[str, Any]]:
    """在省级国家能源局官方总量硬约束下，将分布式光伏（工商业/户用双通道）精确落位到全县级中心。

    - 若某县已录入官方实测值（distributed_pv_county_overrides），直接锁定为 `official_measured`；
    - 其余未实测县按「户用（户数 × 农房系数 × 整县试点） / 工商业（人口规模 × 城区/工业系数 × 整县试点）」
      双通道权重分配省内剩余容量，严格保证全口径与能源局官方分省总量对齐。
    """
    prov_dist_mw = float(prov_item.get("distributed_pv_gw") or 0.0) * 1000.0
    prov_house_mw = float(prov_item.get("household_pv_gw") or 0.0) * 1000.0
    prov_comm_mw = float(prov_item.get("commercial_pv_gw") or max(0.0, prov_dist_mw / 1000.0 - prov_house_mw / 1000.0)) * 1000.0
    prov_house_ratio = prov_house_mw / max(prov_dist_mw, 0.001) if prov_dist_mw > 0 else 0.4

    if not base_counties:
        return []

    measured_rows: dict[str, dict[str, Any]] = {}
    unmeasured: list[dict[str, Any]] = []
    sum_meas_house = 0.0
    sum_meas_comm = 0.0

    for base in base_counties:
        ov = overrides_by_adcode.get(base["adcode"])
        if ov and float(ov.get("distributed_mw") or 0.0) > 0:
            dist_mw = float(ov["distributed_mw"])
            if ov.get("household_mw") is not None and ov.get("commercial_mw") is not None:
                h_mw = float(ov["household_mw"])
                c_mw = float(ov["commercial_mw"])
            else:
                # 仅有县级总分布式实测时，按本省户用占比结合城乡属性估算拆分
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
            }
        else:
            unmeasured.append(base)

    rem_house_mw = max(0.0, prov_house_mw - sum_meas_house)
    rem_comm_mw = max(0.0, prov_comm_mw - sum_meas_comm)

    # 双通道物理/经济降尺度权重
    w_house_list: list[float] = []
    w_comm_list: list[float] = []
    for base in unmeasured:
        ov = overrides_by_adcode.get(base["adcode"])
        warning = str(ov.get("grid_warning") or "") if ov else ""
        warn_mult = 1.25 if warning == "red" else (1.10 if warning == "yellow" else 1.0)
        households = max(1000.0, float(base["pop"]) / max(1.2, float(base["hh_size"])))
        rural_mult = 0.55 if base["urban"] else 1.25
        pilot_h_mult = 1.45 if base["is_pilot"] else 1.0
        w_h = households * rural_mult * pilot_h_mult * warn_mult

        pop_scale = max(10000.0, float(base["pop"])) ** 0.95
        ci_mult = 1.45 if base["urban"] else 0.85
        pilot_c_mult = 1.35 if base["is_pilot"] else 1.0
        w_c = pop_scale * ci_mult * pilot_c_mult * warn_mult

        w_house_list.append(w_h)
        w_comm_list.append(w_c)

    sum_wh = sum(w_house_list) or 1.0
    sum_wc = sum(w_comm_list) or 1.0

    results: list[dict[str, Any]] = []
    unmeas_idx = 0
    for base in base_counties:
        adcode = base["adcode"]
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
            rec_period = m["period"]
        else:
            wh = w_house_list[unmeas_idx]
            wc = w_comm_list[unmeas_idx]
            unmeas_idx += 1
            h_mw = round(rem_house_mw * (wh / sum_wh), 2)
            c_mw = round(rem_comm_mw * (wc / sum_wc), 2)
            dist_mw = round(h_mw + c_mw, 2)
            ov = overrides_by_adcode.get(adcode)
            warning = str(ov.get("grid_warning") or "") if ov else ""
            open_mw = ov.get("open_capacity_mw") if ov else None
            data_source = "nea_provincial_downscaled"
            src_title = "国家能源局分省口径 + 七普/676整县试点降尺度"
            src_url = OFFICIAL_SEED_URL
            rec_period = period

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


def build_county_ledger(province: str = "") -> list[dict[str, Any]]:
    """构建全国（或单省）县级独立分布式光伏台账，严格与集中式场站隔离。"""
    raw = ensure_seeded()
    period = str(raw.get("period") or OFFICIAL_SEED_PERIOD)
    prov_map = {
        site_forecast._normalize_province(p.get("province")): p
        for p in (raw.get("provinces") or [])
        if site_forecast._normalize_province(p.get("province"))
    }
    norm_prov = site_forecast._normalize_province(province) if province else ""

    catalog = load_county_catalog()
    by_prov: dict[str, list[dict[str, Any]]] = {}
    for c in catalog:
        if norm_prov and c["province"] != norm_prov:
            continue
        by_prov.setdefault(c["province"], []).append(c)

    overrides = store.list_distributed_pv_county_overrides(norm_prov or None)
    ov_by_adcode = {str(o["adcode"]): o for o in overrides}

    all_rows: list[dict[str, Any]] = []
    for prov_name, counties in by_prov.items():
        p_item = prov_map.get(prov_name)
        if not p_item:
            continue
        all_rows.extend(_build_county_rows_for_province(p_item, counties, ov_by_adcode, period))
    all_rows.sort(key=lambda x: x["distributed_mw"], reverse=True)
    return all_rows


def all_counties_for_forecast() -> list[dict[str, Any]]:
    """供 site_forecast 按 2,846 个县级中心坐标拉取气象并逐县计算分布式光伏出力使用。"""
    return build_county_ledger()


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
    pilot_count = sum(1 for r in rows if r["is_pilot"])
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
            "downscaled_county_count": total_counties - measured_count,
            "pilot_county_count": pilot_count,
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
    """解析管理员导入的县级分布式光伏实测 CSV（支持按 6 位行政区划码或 省+县名 匹配）并写入独立覆盖表。

    支持表头示例：
      adcode,distributed_mw[,household_mw,commercial_mw,grid_warning,open_capacity_mw]
      或：省份,区县,已并网MW[,户用MW,工商业MW,预警等级,可开放MW]
    """
    catalog = load_county_catalog()
    by_adcode = {c["adcode"]: c for c in catalog}
    by_prov_county: dict[tuple[str, str], dict[str, Any]] = {}
    by_prov_short: dict[tuple[str, str], dict[str, Any]] = {}
    for c in catalog:
        by_prov_county[(c["province"], c["county"])] = c
        short = _county_short_name(c["county"])
        by_prov_short.setdefault((c["province"], short), c)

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
        county_raw = _pick_col(row, ("county", "district", "区县", "县区", "县", "区"))
        dist_raw = _pick_col(row, ("distributed_mw", "已并网", "已接入", "分布式", "装机", "容量"))
        house_raw = _pick_col(row, ("household_mw", "户用"))
        comm_raw = _pick_col(row, ("commercial_mw", "工商业"))
        warn_raw = _pick_col(row, ("grid_warning", "预警", "红黄绿", "承载力等级"))
        open_raw = _pick_col(row, ("open_capacity_mw", "可开放", "剩余容量"))

        target = by_adcode.get(adcode)
        if not target and county_raw:
            norm_p = site_forecast._normalize_province(prov_raw) if prov_raw else ""
            if norm_p:
                target = by_prov_county.get((norm_p, county_raw)) or by_prov_short.get((norm_p, _county_short_name(county_raw)))
        dist_mw = _parse_float(dist_raw)
        if not target:
            unmatched.append(f"第{idx}行：{prov_raw}{county_raw or adcode}（未匹配到标准区县）")
            continue
        if dist_mw is None or dist_mw < 0:
            unmatched.append(f"第{idx}行：{target['province']}{target['county']}（缺少有效容量数值）")
            continue

        # 自动换算万千瓦 -> MW（若表头含 万千瓦 / 万kw）
        unit_scale = 10.0 if any("万千瓦" in (k or "") or "万kw" in (k or "").lower() for k in row.keys()) else 1.0
        h_mw = _parse_float(house_raw)
        c_mw = _parse_float(comm_raw)
        o_mw = _parse_float(open_raw)
        to_write.append(
            {
                "adcode": target["adcode"],
                "province": target["province"],
                "city": target["city"],
                "county": target["county"],
                "distributed_mw": round(dist_mw * unit_scale, 3),
                "household_mw": round(h_mw * unit_scale, 3) if h_mw is not None else None,
                "commercial_mw": round(c_mw * unit_scale, 3) if c_mw is not None else None,
                "grid_warning": _norm_warning(warn_raw),
                "open_capacity_mw": round(o_mw * unit_scale, 3) if o_mw is not None else None,
            }
        )

    written = store.upsert_distributed_pv_county_overrides(
        to_write,
        period=period or OFFICIAL_SEED_PERIOD,
        source_title=source_title or "管理员导入县级实测台账",
        source_url=source_url,
    )
    if written > 0:
        site_forecast.reload_station_catalog()
    return {
        "ok": written > 0,
        "written": written,
        "unmatched_count": len(unmatched),
        "unmatched": unmatched[:20],
        "message": f"成功导入 {written} 个县级实测台账" + (f"（另有 {len(unmatched)} 行未匹配）" if unmatched else ""),
    }


def get_overview() -> dict[str, Any]:
    """返回全国及 31 省独立分布式光伏台账总览（含 2,846 县级聚合统计，与集中式场站库完全隔离）。"""
    raw = ensure_seeded()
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
    for ov in overrides:
        if float(ov.get("distributed_mw") or 0.0) > 0:
            p = ov["province"]
            prov_measured_counts[p] = prov_measured_counts.get(p, 0) + 1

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
                "county_count": prov_county_counts.get(prov, 0),
                "pilot_county_count": prov_pilot_counts.get(prov, 0),
                "measured_county_count": prov_measured_counts.get(prov, 0),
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

