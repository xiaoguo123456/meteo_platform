"""按节点与电源类型聚类，使用 ERA5 逐时气象回算出力和调度，与统计口径对账。"""

from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .dispatch import (
    DispatchParams,
    aggregate_region_summary,
    compute_conventional_bounds_mw,
    run_rolling_dispatch,
    synthesize_node_loads_mw,
)
from .hydro_nuclear import compute_node_hydro_nuclear_bounds_mw
from .physics import solar_cf_poa_vec, wind_cf_100m_vec
from .sampling import refine_grid, snap
from .topology import (
    GRID_CORRIDORS,
    GRID_NODE_BY_ID,
    GRID_NODES,
    OFFICIAL_BENCHMARKS,
    assign_county_to_node,
    assign_station_to_node,
    load_centers_for_node,
)


@dataclass(frozen=True)
class PhysicsCalibration:
    """物理出力校准参数（所有参数均有明确物理含义，禁止对区域硬写固定弃电率）。"""
    wind_fleet_eff_onshore: float = 0.78
    wind_fleet_eff_offshore: float = 0.84
    solar_dc_ac_cent: float = 1.15
    solar_dc_ac_dpv: float = 1.08
    solar_pr_cent: float = 0.69
    solar_pr_dpv: float = 0.64


# ERA5 0.5° 粗格点到风电场微地形轮毂风速的物理订正系数（反映山脊地形加速效应 vs 开阔草原场群尾流/粗糙度）：
# - 深山/山脊风电（四川凉山、山西太行/吕梁、湖南南岭、重庆、西藏）：ERA5 50km 格点将山谷与山脊平均，严重低估山脊轮毂风速；
# - 丘陵/高原风电（青海、广西、湖北、江西、河南、云南、贵州、广东沿海陆上过渡格点）：温和地形订正；
# - 开阔平原/草原大基地（蒙西、蒙东、辽宁、吉林、冀北、甘肃河西、江苏苏北）：轻微扣除 ERA5 无下垫面尾流屏蔽的正偏。
_NODE_WIND_MICROSCALE: dict[str, float] = {
    "sc": 2.15,
    "cq": 2.15,
    "xz": 2.10,
    "sx": 1.65,
    "hn_c": 1.55,
    "gd_wing": 1.24,  # 粤东西海风/海岸格点 0.5° 向陆地偏移补偿
    "qh": 1.24,
    "hb_c": 1.16,
    "jx": 1.16,
    "gx": 1.16,
    "ha": 1.10,
    "zj": 1.12,
    "ah": 1.06,
    "yn": 1.12,
    "gz": 1.08,
    "sn": 1.02,
    "mx_core": 0.88,
    "ln": 0.88,
    "md": 0.90,
    "jl": 0.91,
    "hb_north": 0.92,
    "gs_hexi": 0.93,
    "sd": 0.94,
    "js_north": 0.94,
}


_COAST = ("辽宁", "河北", "天津", "山东", "江苏", "上海", "浙江", "福建", "广东", "广西", "海南", "台湾", "香港", "澳门")


def _is_offshore_wind(station: dict[str, Any]) -> bool:
    """优先使用明确的海陆信息。“场址”和“青海风电”等地名不能作为海上证据。"""
    if station.get("type") not in (None, "wind"):
        return False
    if isinstance(station.get("is_offshore"), bool):
        return station["is_offshore"]
    province = str(station.get("province") or "").strip()
    if province and not province.startswith(_COAST):
        return False
    nm = str(station.get("name") or station.get("short_name") or "").lower()
    return any(part in nm for part in ("海上", "近海风", "远海风", "潮间带", "海风项目", "海风示范", "offshore"))


def _weighted_kmeans_2d(
    points: list[tuple[float, float, float]],
    k: int,
    iters: int = 12,
) -> list[tuple[float, float, float]]:
    """球面等距装机加权二维聚类：输入 [(lat, lon, weight_mw), ...]，输出 [(clat, clon, sum_mw), ...]。"""
    if not points:
        return []
    k_eff = min(max(1, k), len(points))
    if k_eff == 1:
        tot = sum(w for _, _, w in points)
        if tot <= 0:
            return []
        return [(sum(la * w for la, _, w in points) / tot, sum(lo * w for _, lo, w in points) / tot, tot)]

    tot_w = sum(w for _, _, w in points) or 1.0
    mean_lat = sum(la * w for la, _, w in points) / tot_w
    cos_lat_sq = max(0.15, math.cos(math.radians(mean_lat)) ** 2)

    def _dist_sq(la1: float, lo1: float, la2: float, lo2: float) -> float:
        dla = la1 - la2
        dlo = lo1 - lo2
        return dla * dla + dlo * dlo * cos_lat_sq

    # 按权重降序选初始中心（保证空间分散）
    ordered = sorted(points, key=lambda x: -x[2])
    centers: list[tuple[float, float]] = [(ordered[0][0], ordered[0][1])]
    while len(centers) < k_eff:
        best_pt = max(
            ordered[: min(len(ordered), 200)],
            key=lambda pt: pt[2] * min(_dist_sq(pt[0], pt[1], c[0], c[1]) for c in centers),
        )
        centers.append((best_pt[0], best_pt[1]))

    assign = [0] * len(points)
    for _ in range(iters):
        for idx, (la, lo, _) in enumerate(points):
            assign[idx] = min(
                range(k_eff),
                key=lambda ci: _dist_sq(la, lo, centers[ci][0], centers[ci][1]),
            )
        new_centers: list[tuple[float, float]] = []
        for ci in range(k_eff):
            sw = sla = slo = 0.0
            for idx, (la, lo, w) in enumerate(points):
                if assign[idx] == ci:
                    sw += w
                    sla += la * w
                    slo += lo * w
            if sw > 0:
                new_centers.append((sla / sw, slo / sw))
            else:
                new_centers.append(centers[ci])
        centers = new_centers

    clusters: list[tuple[float, float, float]] = []
    for ci in range(k_eff):
        sw = sla = slo = 0.0
        for idx, (la, lo, w) in enumerate(points):
            if assign[idx] == ci:
                sw += w
                sla += la * w
                slo += lo * w
        if sw > 0:
            clusters.append((round(sla / sw, 3), round(slo / sw, 3), sw))
    return clusters


# 国家能源局 2025 年底全国风电累计装机 640.01 GW（前十省公开明细 431.68 GW，占 67.4%）及 2026 年 9 月底全国 700.0 GW 口径
# （与 distributed_pv._OFFICIAL_2026Q3_WAN_KW 集中式 711.91 GW + 分布式 598.64 GW 合计 2,010.55 GW，对齐能源局 2026-10 发布会“风光突破 20 亿千瓦”）。
_OFFICIAL_WIND_2025_TOP10_GW: dict[str, float] = {
    "内蒙古自治区": 108.78,
    "新疆维吾尔自治区": 77.24,
    "河北省": 48.40,
    "甘肃省": 40.94,
    "山东省": 30.13,
    "山西省": 28.33,
    "河南省": 26.18,
    "江苏省": 25.03,
    "广西壮族自治区": 24.62,
    "辽宁省": 22.03,
}
_OFFICIAL_WIND_2025_NATIONAL_GW = 640.01
_OFFICIAL_WIND_2026Q3_NATIONAL_GW = 700.0


def align_clusters_to_official_capacity(cluster_bundle: dict[str, Any]) -> dict[str, Any]:
    """将场站目录聚类按国家能源局 2026Q3 分省装机口径做下限补齐（只补台账漏录缺口，不缩减已收录场站，严格保持省内子节点与空间聚类权重不变）。"""
    from ..stations.distributed_pv import OFFICIAL_SEED_PERIOD, _OFFICIAL_2026Q3_WAN_KW

    nodes_by_prov: dict[str, list[str]] = {}
    for node in GRID_NODES:
        nodes_by_prov.setdefault(node.province, []).append(node.node_id)

    wind_cap = dict(cluster_bundle["wind_cap_gw"])
    sc_cap = dict(cluster_bundle["solar_cent_cap_gw"])
    dpv_cap = dict(cluster_bundle["solar_dpv_cap_gw"])

    cat_wind_total = sum(wind_cap.values())
    cat_sc_total = sum(sc_cap.values())

    # 1) 集中式光伏：直接使用国家能源局 2026-09 31 省集中式官方分省表（万千瓦 -> GW）
    official_sc_gw = {row[0]: float(row[2]) / 100.0 for row in _OFFICIAL_2026Q3_WAN_KW}

    # 2) 风电：前十省采用能源局 2025 年底公开分省值，其余 21 省按目录结构闭合至 640.01 GW，再整体按 700.0/640.01 推进至 2026-09
    growth_26q3 = _OFFICIAL_WIND_2026Q3_NATIONAL_GW / _OFFICIAL_WIND_2025_NATIONAL_GW
    cat_wind_by_prov = {prov: sum(wind_cap.get(nid, 0.0) for nid in nids) for prov, nids in nodes_by_prov.items()}
    rem_2025_gw = max(0.0, _OFFICIAL_WIND_2025_NATIONAL_GW - sum(_OFFICIAL_WIND_2025_TOP10_GW.values()))
    rem_cat_gw = sum(gw for prov, gw in cat_wind_by_prov.items() if prov not in _OFFICIAL_WIND_2025_TOP10_GW)
    rem_ratio = (rem_2025_gw / rem_cat_gw) if rem_cat_gw > 1e-6 else 1.0

    official_wind_gw: dict[str, float] = {}
    for prov, cat_gw in cat_wind_by_prov.items():
        if prov in _OFFICIAL_WIND_2025_TOP10_GW:
            official_wind_gw[prov] = _OFFICIAL_WIND_2025_TOP10_GW[prov] * growth_26q3
        else:
            official_wind_gw[prov] = cat_gw * rem_ratio * growth_26q3

    new_node_clusters: dict[str, dict[str, Any]] = {}
    for nid, cl in cluster_bundle["node_clusters"].items():
        new_node_clusters[nid] = {
            "load_key": cl["load_key"],
            "load_clusters": list(cl.get("load_clusters") or ()),
            "wind_onshore": list(cl["wind_onshore"]),
            "wind_offshore": list(cl["wind_offshore"]),
            "solar_cent": list(cl["solar_cent"]),
            "solar_dpv": list(cl["solar_dpv"]),
        }

    scaled_w_provs = 0
    scaled_s_provs = 0
    for prov, nids in nodes_by_prov.items():
        cat_w = sum(wind_cap.get(nid, 0.0) for nid in nids)
        tgt_w = official_wind_gw.get(prov, 0.0)
        if cat_w > 1e-6 and tgt_w > cat_w * 1.0001:
            fw = tgt_w / cat_w
            scaled_w_provs += 1
            for nid in nids:
                wind_cap[nid] *= fw
                cl = new_node_clusters[nid]
                cl["wind_onshore"] = [(k, la, lo, mw * fw) for k, la, lo, mw in cl["wind_onshore"]]
                cl["wind_offshore"] = [(k, la, lo, mw * fw) for k, la, lo, mw in cl["wind_offshore"]]

        cat_s = sum(sc_cap.get(nid, 0.0) for nid in nids)
        tgt_s = official_sc_gw.get(prov, 0.0)
        if cat_s > 1e-6 and tgt_s > cat_s * 1.0001:
            fs = tgt_s / cat_s
            scaled_s_provs += 1
            for nid in nids:
                sc_cap[nid] *= fs
                cl = new_node_clusters[nid]
                cl["solar_cent"] = [(k, la, lo, mw * fs) for k, la, lo, mw in cl["solar_cent"]]

    out = dict(cluster_bundle)
    out["node_clusters"] = new_node_clusters
    out["wind_cap_gw"] = wind_cap
    out["solar_cent_cap_gw"] = sc_cap
    out["solar_dpv_cap_gw"] = dpv_cap
    out["capacity_alignment"] = {
        "period": OFFICIAL_SEED_PERIOD,
        "catalog_wind_gw": round(cat_wind_total, 2),
        "aligned_wind_gw": round(sum(wind_cap.values()), 2),
        "catalog_solar_cent_gw": round(cat_sc_total, 2),
        "aligned_solar_cent_gw": round(sum(sc_cap.values()), 2),
        "solar_dpv_gw": round(sum(dpv_cap.values()), 2),
        "provinces_scaled_wind": scaled_w_provs,
        "provinces_scaled_solar": scaled_s_provs,
    }
    return out


def build_node_clusters(
    stations: Sequence[dict[str, Any]],
    dpv_counties: Sequence[dict[str, Any]],
    *,
    extra_points: int = 0,
    batch_size: int | None = None,
    align_official_capacity: bool = False,
) -> dict[str, Any]:
    """按调度节点聚类，同时汇总各节点装机与分布式红区占比。"""
    w_on_pts: dict[str, list[tuple[float, float, float]]] = {n.node_id: [] for n in GRID_NODES}
    w_off_pts: dict[str, list[tuple[float, float, float]]] = {n.node_id: [] for n in GRID_NODES}
    sc_pts: dict[str, list[tuple[float, float, float]]] = {n.node_id: [] for n in GRID_NODES}
    dpv_pts: dict[str, list[tuple[float, float, float]]] = {n.node_id: [] for n in GRID_NODES}
    dpv_red_mw: dict[str, float] = {n.node_id: 0.0 for n in GRID_NODES}
    dpv_tot_mw: dict[str, float] = {n.node_id: 0.0 for n in GRID_NODES}

    for st in stations:
        nid = assign_station_to_node(st)
        if not nid:
            continue
        mw = float(st.get("capacity_kw") or 0.0) / 1000.0
        if mw <= 0:
            continue
        try:
            la, lo = float(st["latitude"]), float(st["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (15.0 <= la <= 56.0 and 70.0 <= lo <= 138.0):
            continue
        if st.get("type") == "solar":
            sc_pts[nid].append((la, lo, mw))
        else:
            if _is_offshore_wind(st):
                w_off_pts[nid].append((la, lo, mw))
            else:
                w_on_pts[nid].append((la, lo, mw))

    for ct in dpv_counties:
        nid = assign_county_to_node(ct)
        if not nid:
            continue
        mw = float(ct.get("distributed_mw") or (float(ct.get("distributed_kw") or 0.0) / 1000.0))
        if mw <= 0:
            continue
        la = ct.get("latitude") if ct.get("latitude") is not None else ct.get("lat")
        lo = ct.get("longitude") if ct.get("longitude") is not None else ct.get("lon")
        try:
            fla, flo = float(la), float(lo)
        except (TypeError, ValueError):
            continue
        dpv_pts[nid].append((fla, flo, mw))
        dpv_tot_mw[nid] += mw
        if str(ct.get("grid_warning") or "").lower() == "red":
            dpv_red_mw[nid] += mw

    node_clusters: dict[str, dict[str, Any]] = {}
    unique_grid_points: dict[str, tuple[float, float]] = {}

    def _snap(la: float, lo: float) -> str:
        key, coord = snap(la, lo)
        unique_grid_points[key] = coord
        return key

    wind_cap_gw: dict[str, float] = {}
    solar_cent_cap_gw: dict[str, float] = {}
    solar_dpv_cap_gw: dict[str, float] = {}
    dpv_red_share: dict[str, float] = {}

    for node in GRID_NODES:
        nid = node.node_id
        won_tot = sum(x[2] for x in w_on_pts[nid])
        woff_tot = sum(x[2] for x in w_off_pts[nid])
        sc_tot = sum(x[2] for x in sc_pts[nid])
        dpv_tot = sum(x[2] for x in dpv_pts[nid])

        k_won = 3 if won_tot >= 35000 else (2 if won_tot >= 8000 else 1)
        k_woff = 2 if woff_tot >= 6000 else 1
        k_sc = 3 if sc_tot >= 40000 else (2 if sc_tot >= 10000 else 1)
        k_dpv = 3 if dpv_tot >= 40000 else (2 if dpv_tot >= 10000 else 1)

        won_cl = [(_snap(la, lo), la, lo, mw) for la, lo, mw in _weighted_kmeans_2d(w_on_pts[nid], k_won)]
        woff_cl = [(_snap(la, lo), la, lo, mw) for la, lo, mw in _weighted_kmeans_2d(w_off_pts[nid], k_woff)]
        sc_cl = [(_snap(la, lo), la, lo, mw) for la, lo, mw in _weighted_kmeans_2d(sc_pts[nid], k_sc)]
        dpv_cl = [(_snap(la, lo), la, lo, mw) for la, lo, mw in _weighted_kmeans_2d(dpv_pts[nid], k_dpv)]
        load_key = _snap(node.load_lat, node.load_lon)
        load_by_key: dict[str, tuple[str, float, float, float]] = {}
        for _, la, lo, wt in load_centers_for_node(nid):
            lk = _snap(la, lo)
            if lk in load_by_key:
                prev = load_by_key[lk]
                tot_w = prev[3] + wt
                load_by_key[lk] = (lk, (prev[1] * prev[3] + la * wt) / tot_w, (prev[2] * prev[3] + lo * wt) / tot_w, tot_w)
            else:
                load_by_key[lk] = (lk, la, lo, wt)
        load_cl = list(load_by_key.values()) or [(load_key, node.load_lat, node.load_lon, 1.0)]

        node_clusters[nid] = {
            "load_key": load_key,
            "load_clusters": load_cl,
            "wind_onshore": won_cl,
            "wind_offshore": woff_cl,
            "solar_cent": sc_cl,
            "solar_dpv": dpv_cl,
        }
        wind_cap_gw[nid] = (won_tot + woff_tot) / 1000.0
        solar_cent_cap_gw[nid] = sc_tot / 1000.0
        solar_dpv_cap_gw[nid] = dpv_tot / 1000.0
        dpv_red_share[nid] = (dpv_red_mw[nid] / dpv_tot_mw[nid]) if dpv_tot_mw[nid] > 0 else 0.0

    original_size = len(unique_grid_points)
    if batch_size:
        extra_points = min(extra_points, (-original_size) % batch_size)
    if extra_points > 0:
        groups = {
            (nid, kind): points
            for kind, data in (("wind_onshore", w_on_pts), ("wind_offshore", w_off_pts),
                               ("solar_cent", sc_pts), ("solar_dpv", dpv_pts))
            for nid, points in data.items()
        }
        refine_grid(groups, node_clusters, unique_grid_points, extra_points)

    bundle = {
        "node_clusters": node_clusters,
        "unique_points": unique_grid_points,
        "base_point_count": original_size,
        "wind_cap_gw": wind_cap_gw,
        "solar_cent_cap_gw": solar_cent_cap_gw,
        "solar_dpv_cap_gw": solar_dpv_cap_gw,
        "dpv_red_share": dpv_red_share,
    }
    if align_official_capacity:
        bundle = align_clusters_to_official_capacity(bundle)
    return bundle


def fetch_or_load_era5_archive(
    unique_points: dict[str, tuple[float, float]],
    *,
    start_date: str,
    end_date: str,
    cache_path: Path,
    archive_url: str = "https://archive-api.open-meteo.com/v1/archive",
    batch_size: int = 8,
    sleep_s: float = 5.0,
) -> dict[str, Any]:
    """分批从 Open-Meteo ERA5 `/archive` 拉取指定窗口的逐时气象并缓存至 json，自动处理 429 限流并逐批落盘断点续传。"""
    keys = sorted(unique_points.keys())
    existing: dict[str, dict[str, Any]] = {}
    timestamps: list[str] = []

    if cache_path.exists():
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if raw.get("start_date") == start_date and raw.get("end_date") == end_date:
            timestamps = list(raw.get("timestamps") or [])
            existing = dict(raw.get("points") or {})

    missing = [k for k in keys if k not in existing]
    if missing:
        for i in range(0, len(missing), batch_size):
            chunk = missing[i : i + batch_size]
            lats = ",".join(f"{unique_points[k][0]:.2f}" for k in chunk)
            lons = ",".join(f"{unique_points[k][1]:.2f}" for k in chunk)
            params = urllib.parse.urlencode({
                "latitude": lats,
                "longitude": lons,
                "start_date": start_date,
                "end_date": end_date,
                "hourly": "temperature_2m,wind_speed_10m,wind_speed_100m,shortwave_radiation,surface_pressure",
                "wind_speed_unit": "ms",
                "timezone": "Asia/Shanghai",
            })
            url = f"{archive_url}?{params}"
            payload = None
            for attempt in range(5):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "meteo-platform-calibration/1.0"})
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                    break
                except Exception as exc:
                    if attempt == 4:
                        raise RuntimeError(f"ERA5 批次 {i}/{len(missing)} 抓取失败: {exc}") from exc
                    wait = 62.0 if "429" in str(exc) else (3.0 * (attempt + 1))
                    time.sleep(wait)

            items = payload if isinstance(payload, list) else [payload]
            if len(items) != len(chunk):
                raise ValueError("ERA5 返回格点数不匹配")
            for k, item in zip(chunk, items):
                hr = item.get("hourly") or {}
                if not timestamps and hr.get("time"):
                    timestamps = list(hr["time"])
                if not timestamps or hr.get("time") != timestamps:
                    raise ValueError(f"ERA5 格点 {k} 的时间轴不一致")

                def field(name: str, digits: int, *, optional: bool = False) -> list[float | None]:
                    vals = hr.get(name) or ([None] * len(timestamps) if optional else [])
                    if len(vals) != len(timestamps):
                        raise ValueError(f"ERA5 格点 {k} 的 {name} 时长不符")
                    out = [round(float(x), digits) if x is not None and math.isfinite(float(x)) else None for x in vals]
                    if not optional and None in out:
                        raise ValueError(f"ERA5 格点 {k} 的 {name} 有缺测")
                    return out

                existing[k] = {
                    "elevation": float(item.get("elevation") or 0.0),
                    "t2m": field("temperature_2m", 1),
                    "w10": field("wind_speed_10m", 2),
                    "w100": field("wind_speed_100m", 2, optional=True),
                    "ghi": field("shortwave_radiation", 1),
                    "sp": field("surface_pressure", 1, optional=True),
                }
            # 逐批原子落盘，确保限流/中断绝不丢失已拉取点位
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {"start_date": start_date, "end_date": end_date, "timestamps": timestamps, "points": existing},
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            tmp.replace(cache_path)
            if i + batch_size < len(missing):
                time.sleep(sleep_s)

    return {"start_date": start_date, "end_date": end_date, "timestamps": timestamps, "points": existing}


def compute_node_available_series(
    cluster_bundle: dict[str, Any],
    weather_bundle: dict[str, Any],
    *,
    phys: PhysicsCalibration | None = None,
    capacity_time_scale_wind: np.ndarray | None = None,
    capacity_time_scale_solar: np.ndarray | None = None,
) -> dict[str, Any]:
    """基于聚类与 ERA5 逐时气象，向量化计算全部 38 节点逐小时理论风电、集中光伏、分布式光伏出力 (MW) 与负荷中心气温。"""
    pc = phys or PhysicsCalibration()
    timestamps = weather_bundle["timestamps"]
    pts = weather_bundle["points"]
    n_t = len(timestamps)
    node_clusters = cluster_bundle["node_clusters"]

    # 预转为 numpy 缓存，避免重复拷贝
    np_pts: dict[str, dict[str, Any]] = {}
    for k, v in pts.items():
        w100_raw = v.get("w100")
        sp_raw = v.get("sp")
        rh_raw = v.get("rh")
        np_pts[k] = {
            "elevation": float(v.get("elevation") or 0.0),
            "t2m": np.asarray(v["t2m"][:n_t], dtype=float),
            "w10": np.asarray(v["w10"][:n_t], dtype=float),
            "w100": None if w100_raw is None else np.asarray(w100_raw[:n_t], dtype=float),
            "ghi": np.asarray(v["ghi"][:n_t], dtype=float),
            "sp": None if sp_raw is None else np.asarray(sp_raw[:n_t], dtype=float),
            "rh": None if rh_raw is None else np.asarray(rh_raw[:n_t], dtype=float),
        }

    w_scale_t = np.ones(n_t, dtype=float) if capacity_time_scale_wind is None else np.asarray(capacity_time_scale_wind, dtype=float)
    s_scale_t = np.ones(n_t, dtype=float) if capacity_time_scale_solar is None else np.asarray(capacity_time_scale_solar, dtype=float)

    wind_avail: dict[str, np.ndarray] = {}
    solar_cent_avail: dict[str, np.ndarray] = {}
    solar_dpv_avail: dict[str, np.ndarray] = {}
    node_temps: dict[str, np.ndarray] = {}
    node_wind10: dict[str, np.ndarray] = {}
    node_rh: dict[str, np.ndarray] = {}

    for node in GRID_NODES:
        nid = node.node_id
        cl = node_clusters[nid]
        l_clusters = cl.get("load_clusters") or ()
        valid_l = [(np_pts[k], float(w)) for k, _la, _lo, w in l_clusters if k in np_pts and w > 0]
        if valid_l:
            w_tot = sum(w for _, w in valid_l)
            node_temps[nid] = sum(pt["t2m"] * (w / w_tot) for pt, w in valid_l)
            node_wind10[nid] = sum(pt["w10"] * (w / w_tot) for pt, w in valid_l)
            rh_pairs = [(pt["rh"], w) for pt, w in valid_l if pt["rh"] is not None]
            if rh_pairs:
                rh_w = sum(w for _, w in rh_pairs)
                node_rh[nid] = sum(arr * (w / rh_w) for arr, w in rh_pairs)
        else:
            l_pt = np_pts[cl["load_key"]]
            node_temps[nid] = l_pt["t2m"]
            node_wind10[nid] = l_pt["w10"]
            if l_pt["rh"] is not None:
                node_rh[nid] = l_pt["rh"]

        w_sum = np.zeros(n_t, dtype=float)
        w_scale_node = _NODE_WIND_MICROSCALE.get(nid, 1.0)
        for key, _la, _lo, mw in cl["wind_onshore"]:
            wd = np_pts[key]
            cf = wind_cf_100m_vec(
                wd["w100"],
                wd["w10"],
                temperature_c=wd["t2m"],
                surface_pressure_hpa=wd["sp"],
                elevation_m=wd["elevation"],
                is_offshore=False,
                fleet_efficiency=pc.wind_fleet_eff_onshore,
                wind_speed_scale=w_scale_node,
            )
            w_sum += mw * cf
        for key, _la, _lo, mw in cl["wind_offshore"]:
            wd = np_pts[key]
            # 若 0.5° 海风代表格点落入陆地高程(>15m)，补偿海陆粗糙度风速衰减
            off_scale = 1.24 if wd["elevation"] > 15.0 else 1.00
            cf = wind_cf_100m_vec(
                wd["w100"],
                wd["w10"],
                temperature_c=wd["t2m"],
                surface_pressure_hpa=wd["sp"],
                elevation_m=0.0,
                is_offshore=True,
                fleet_efficiency=pc.wind_fleet_eff_offshore,
                wind_speed_scale=off_scale,
            )
            w_sum += mw * cf

        sc_sum = np.zeros(n_t, dtype=float)
        for key, la, lo, mw in cl["solar_cent"]:
            wd = np_pts[key]
            cf = solar_cf_poa_vec(
                wd["ghi"],
                timestamps,
                la,
                lo,
                temperature_c=wd["t2m"],
                wind_10m_ms=wd["w10"],
                is_distributed=False,
                dc_ac_ratio=pc.solar_dc_ac_cent,
                system_pr=pc.solar_pr_cent,
            )
            sc_sum += mw * cf

        dpv_sum = np.zeros(n_t, dtype=float)
        for key, la, lo, mw in cl["solar_dpv"]:
            wd = np_pts[key]
            cf = solar_cf_poa_vec(
                wd["ghi"],
                timestamps,
                la,
                lo,
                temperature_c=wd["t2m"],
                wind_10m_ms=wd["w10"],
                is_distributed=True,
                dc_ac_ratio=pc.solar_dc_ac_dpv,
                system_pr=pc.solar_pr_dpv,
            )
            dpv_sum += mw * cf

        wind_avail[nid] = w_sum * w_scale_t
        solar_cent_avail[nid] = sc_sum * s_scale_t
        solar_dpv_avail[nid] = dpv_sum * s_scale_t

    return {
        "timestamps": timestamps,
        "wind_avail_mw": wind_avail,
        "solar_cent_avail_mw": solar_cent_avail,
        "solar_dpv_avail_mw": solar_dpv_avail,
        "node_temps_c": node_temps,
        "node_wind10_ms": node_wind10,
        "node_rh_pct": node_rh or None,
    }


def _complete_window_mask(timestamps: Sequence[str], start: str, end: str) -> np.ndarray | None:
    """北京时间半开区间逐小时对齐，缺测、重时和乱序均不可冒充完整季度。"""
    tz = timezone(timedelta(hours=8))
    first = datetime.fromisoformat(start).replace(tzinfo=tz)
    stop = datetime.fromisoformat(end).replace(tzinfo=tz)
    expected = first
    mask = np.zeros(len(timestamps), dtype=bool)
    for i, ts in enumerate(timestamps):
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        dt = dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
        if first <= dt < stop:
            if dt != expected:
                return None
            mask[i] = True
            expected += timedelta(hours=1)
    return mask if expected == stop else None


def run_full_backtest(
    cluster_bundle: dict[str, Any],
    weather_bundle: dict[str, Any],
    *,
    phys: PhysicsCalibration | None = None,
    dispatch_params: DispatchParams | None = None,
    hydrology: dict[str, Any] | None = None,
    load_scale: float = 1.0,
    window_hours: int = 72,
    capacity_time_scale_wind: np.ndarray | None = None,
    capacity_time_scale_solar: np.ndarray | None = None,
) -> dict[str, Any]:
    """执行端到端全国 38 节点 8760h 物理发电 + 18 流域水电/核电 + 精细化负荷 + 跨区联立调度回测并返回完整统计。"""
    t0 = time.perf_counter()
    avail = compute_node_available_series(
        cluster_bundle,
        weather_bundle,
        phys=phys,
        capacity_time_scale_wind=capacity_time_scale_wind,
        capacity_time_scale_solar=capacity_time_scale_solar,
    )
    timestamps = avail["timestamps"]
    p = dispatch_params or DispatchParams()
    loads_mw = synthesize_node_loads_mw(
        timestamps,
        avail["node_temps_c"],
        node_rh_pct=avail.get("node_rh_pct"),
        node_wind10_ms=avail.get("node_wind10_ms"),
        load_scale=load_scale,
    )
    hn_bounds = compute_node_hydro_nuclear_bounds_mw(
        timestamps,
        hydrology,
        node_wind10_ms=avail.get("node_wind10_ms"),
        nuclear_must_run_cf=p.nuclear_must_run_cf,
    )
    must_run_mw, conv_max_mw = compute_conventional_bounds_mw(
        timestamps,
        loads_mw,
        params=p,
        hydro_nuclear_bounds=hn_bounds,
    )

    disp = run_rolling_dispatch(
        timestamps=timestamps,
        loads_mw=loads_mw,
        wind_avail_mw=avail["wind_avail_mw"],
        solar_cent_avail_mw=avail["solar_cent_avail_mw"],
        solar_dpv_avail_mw=avail["solar_dpv_avail_mw"],
        must_run_mw=must_run_mw,
        conv_max_mw=conv_max_mw,
        dpv_red_share=cluster_bundle["dpv_red_share"],
        node_hydro_wetness=hn_bounds["hydro_wetness"],
        hydro_nuclear_bounds=hn_bounds,
        window_hours=window_hours,
        params=p,
    )
    elapsed_s = round(time.perf_counter() - t0, 2)

    full_summary = aggregate_region_summary(
        disp,
        wind_cap_gw=cluster_bundle["wind_cap_gw"],
        solar_cent_cap_gw=cluster_bundle["solar_cent_cap_gw"],
        solar_dpv_cap_gw=cluster_bundle["solar_dpv_cap_gw"],
    )

    # 仅当 2026 年前三季度 6552 个整点完整时提供同窗对账。
    q13_mask = _complete_window_mask(timestamps, "2026-01-01", "2026-10-01")
    q13_summary = None
    if q13_mask is not None:
        q13_summary = aggregate_region_summary(
            disp,
            wind_cap_gw=cluster_bundle["wind_cap_gw"],
            solar_cent_cap_gw=cluster_bundle["solar_cent_cap_gw"],
            solar_dpv_cap_gw=cluster_bundle["solar_dpv_cap_gw"],
            time_mask=q13_mask,
        )

    return {
        "elapsed_s": elapsed_s,
        "hours": len(timestamps),
        "full": full_summary,
        "q1_q3_2026": q13_summary,
        "dispatch": disp,
        "benchmarks": OFFICIAL_BENCHMARKS,
    }
