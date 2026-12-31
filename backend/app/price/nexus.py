"""「气象 × 新能源出力 × 现货电价」三轨联动、跨省对比与明日高/负电价风险雷达。

设计要点：
1. 将 29 个电网区按统一 38 节点拓扑切分全量在运场站与 2,846 县分布式光伏，按装机容量和球面空间离散度
   自适应划分为 0.25° 模式原生格点多簇（陆上风电 / 海上风电 / 集中光伏 / 分布式光伏 / 多城负荷加权），
   并按国家能源局分省口径下限补齐，与 38 节点联合调度引擎保持同源一致；
2. 逐簇独立调用高精度物理出力引擎（100m 轮毂风速 + 空气密度 + 微地形订正 + 海陆区分；
   Erbs 散射分解 + Hay-Davies 倾角 POA 转置 + Faiman 电池温升 + 逆变器削峰）后按容量汇总，
   同时对风速、GHI、总云量与多城负荷气温做容量/负荷加权平均；
3. 90 天内交易日与未来 72h 预报走本机 Open-Meteo `/forecast`（自动分片并发），超 90 天历史自动回退 ERA5 `/archive`；
4. 计算逐时风光出力、多城加权负荷气温与日前电价的 Pearson 相关性与规则归因结论，并在气象源异常时优雅降级。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np

from .. import site_forecast
from ..config import get_settings
from ..grid.calibration import (
    _NODE_WIND_MICROSCALE,
    _OFFICIAL_WIND_2025_NATIONAL_GW,
    _OFFICIAL_WIND_2025_TOP10_GW,
    _OFFICIAL_WIND_2026Q3_NATIONAL_GW,
    PhysicsCalibration,
    _is_offshore_wind,
    _weighted_kmeans_2d,
)
from ..grid.catalog import load_grid_catalog
from ..grid.physics import clear_sky_ghi_vec, solar_cf_poa_vec, wind_cf_100m_vec
from ..grid.sampling import distance_km, snap
from ..grid.topology import (
    GRID_NODE_BY_ID,
    GRID_NODES,
    assign_county_to_node,
    assign_location_to_node,
    assign_station_to_node,
    load_centers_for_area,
)
from . import arbitrage, store as price_store
from .fetcher import AREAS

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

# 29 个电力现货电网区 → 标准省份 + 主负荷中心城市（多城负荷权重统一由 grid.topology.load_centers_for_area 提供）
GRID_PROFILES: dict[str, dict[str, Any]] = {
    '130000000001': {'name': '河北南网', 'province': '河北省', 'load_city': '石家庄', 'load_lat': 38.0428, 'load_lon': 114.5149},
    '140000000000': {'name': '山西', 'province': '山西省', 'load_city': '太原', 'load_lat': 37.8706, 'load_lon': 112.5489},
    '150000000000': {'name': '蒙西', 'province': '内蒙古自治区', 'load_city': '呼和浩特', 'load_lat': 40.8414, 'load_lon': 111.7519},
    '150000000001': {'name': '蒙东', 'province': '内蒙古自治区', 'load_city': '通辽', 'load_lat': 43.6525, 'load_lon': 122.2435},
    '210000000000': {'name': '辽宁', 'province': '辽宁省', 'load_city': '沈阳', 'load_lat': 41.8057, 'load_lon': 123.4315},
    '220000000000': {'name': '吉林', 'province': '吉林省', 'load_city': '长春', 'load_lat': 43.8171, 'load_lon': 125.3235},
    '230000000000': {'name': '黑龙江', 'province': '黑龙江省', 'load_city': '哈尔滨', 'load_lat': 45.8038, 'load_lon': 126.5349},
    '310000000000': {'name': '上海', 'province': '上海市', 'load_city': '上海', 'load_lat': 31.2304, 'load_lon': 121.4737},
    '320000000000': {'name': '江苏', 'province': '江苏省', 'load_city': '南京', 'load_lat': 32.0603, 'load_lon': 118.7969},
    '330000000000': {'name': '浙江', 'province': '浙江省', 'load_city': '杭州', 'load_lat': 30.2741, 'load_lon': 120.1551},
    '340000000000': {'name': '安徽', 'province': '安徽省', 'load_city': '合肥', 'load_lat': 31.8206, 'load_lon': 117.2272},
    '350000000000': {'name': '福建', 'province': '福建省', 'load_city': '福州', 'load_lat': 26.0745, 'load_lon': 119.2965},
    '360000000000': {'name': '江西', 'province': '江西省', 'load_city': '南昌', 'load_lat': 28.6829, 'load_lon': 115.8582},
    '370000000000': {'name': '山东', 'province': '山东省', 'load_city': '济南', 'load_lat': 36.6512, 'load_lon': 117.1201},
    '410000000000': {'name': '河南', 'province': '河南省', 'load_city': '郑州', 'load_lat': 34.7466, 'load_lon': 113.6253},
    '420000000000': {'name': '湖北', 'province': '湖北省', 'load_city': '武汉', 'load_lat': 30.5928, 'load_lon': 114.3055},
    '430000000000': {'name': '湖南', 'province': '湖南省', 'load_city': '长沙', 'load_lat': 28.2282, 'load_lon': 112.9388},
    '440000000000': {'name': '广东', 'province': '广东省', 'load_city': '广州', 'load_lat': 23.1291, 'load_lon': 113.2644},
    '450000000000': {'name': '广西', 'province': '广西壮族自治区', 'load_city': '南宁', 'load_lat': 22.8170, 'load_lon': 108.3665},
    '460000000000': {'name': '海南', 'province': '海南省', 'load_city': '海口', 'load_lat': 20.0440, 'load_lon': 110.1983},
    '500000000000': {'name': '重庆', 'province': '重庆市', 'load_city': '重庆', 'load_lat': 29.5630, 'load_lon': 106.5516},
    '510000000000': {'name': '四川', 'province': '四川省', 'load_city': '成都', 'load_lat': 30.5728, 'load_lon': 104.0668},
    '520000000000': {'name': '贵州', 'province': '贵州省', 'load_city': '贵阳', 'load_lat': 26.6470, 'load_lon': 106.6302},
    '530000000000': {'name': '云南', 'province': '云南省', 'load_city': '昆明', 'load_lat': 24.8801, 'load_lon': 102.8329},
    '610000000000': {'name': '陕西', 'province': '陕西省', 'load_city': '西安', 'load_lat': 34.3416, 'load_lon': 108.9398},
    '620000000000': {'name': '甘肃', 'province': '甘肃省', 'load_city': '兰州', 'load_lat': 36.0611, 'load_lon': 103.8343},
    '630000000000': {'name': '青海', 'province': '青海省', 'load_city': '西宁', 'load_lat': 36.6171, 'load_lon': 101.7782},
    '640000000000': {'name': '宁夏', 'province': '宁夏回族自治区', 'load_city': '银川', 'load_lat': 38.4872, 'load_lon': 106.2309},
    '650000000000': {'name': '新疆', 'province': '新疆维吾尔自治区', 'load_city': '乌鲁木齐', 'load_lat': 43.8256, 'load_lon': 87.6168},
}

_PHYS_CAL = PhysicsCalibration()
_BATCH_CHUNK_SIZE = 64
_BATCH_MAX_CONCURRENCY = 6
_NEXUS_WEATHER_VARS = 'temperature_2m,wind_speed_10m,wind_speed_100m,shortwave_radiation,cloud_cover,surface_pressure'

_buckets_cache: dict[str, Any] = {'stamp': None, 'data': None}
_nexus_weather_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_radar_cache: dict[str, Any] = {'ts': 0.0, 'stamp': None, 'data': None}
_radar_inflight: dict[Any, asyncio.Task[dict[str, Any]]] = {}
_NEXUS_CACHE_TTL = 900.0
_RADAR_CACHE_TTL = 1800.0


def invalidate_nexus_cache() -> None:
    """场站或分布式台账更新时清空现货联动聚类、逐省气象与风险雷达缓存。"""
    _buckets_cache.update({'stamp': None, 'data': None})
    _nexus_weather_cache.clear()
    _radar_cache.update({'ts': 0.0, 'stamp': None, 'data': None})


def _belongs_to_grid(station: dict[str, Any], area_code: str, profile: dict[str, Any]) -> bool:
    """与 38 节点拓扑保持完全一致的中英文地名 + 经纬度电网区切分（精准区分冀北/河北南网、蒙东/蒙西）。"""
    prov = site_forecast._normalize_province(station.get('province'))
    if prov != profile['province']:
        return False
    nid = assign_location_to_node(
        province=prov,
        city=str(station.get('city') or ''),
        district=str(station.get('district') or ''),
        lat=station.get('latitude'),
        lon=station.get('longitude'),
    )
    node = GRID_NODE_BY_ID.get(nid) if nid else None
    return bool(node and node.price_area_code == area_code)


def _adaptive_clusters(
    points: list[tuple[float, float, float]],
    max_k: int,
    *,
    min_wmean_km: float = 42.0,
    min_max_km: float = 85.0,
) -> list[tuple[str, float, float, float]]:
    """按容量与球面离散度自适应划分为 0.25° 格点多簇，同时严格守恒总装机容量。"""
    if not points:
        return []

    def _dedup(raw_clusters: list[tuple[float, float, float]]) -> list[tuple[str, float, float, float]]:
        by_key: dict[str, tuple[str, float, float, float]] = {}
        for la, lo, mw in raw_clusters:
            if mw <= 0:
                continue
            key, _ = snap(la, lo, step=0.25)
            prev = by_key.get(key)
            if prev is not None:
                tot = prev[3] + mw
                by_key[key] = (
                    key,
                    round((prev[1] * prev[3] + la * mw) / tot, 4),
                    round((prev[2] * prev[3] + lo * mw) / tot, 4),
                    tot,
                )
            else:
                by_key[key] = (key, round(la, 4), round(lo, 4), mw)
        return sorted(by_key.values(), key=lambda x: -x[3])

    data = np.asarray(points, dtype=float)
    weights = data[:, 2]
    best = _dedup(_weighted_kmeans_2d(points, 1))
    k_lim = min(max(1, max_k), len(points))
    for k in range(2, k_lim + 1):
        centers = np.array([snap(la, lo, step=0.25)[1] for _, la, lo, _ in best])
        dists = distance_km(data, centers).min(axis=1)
        wmean = float(np.average(dists, weights=weights))
        if wmean < min_wmean_km and float(dists.max()) < min_max_km:
            break
        cand = _dedup(_weighted_kmeans_2d(points, k, iters=16))
        if len(cand) <= len(best):
            continue
        best = cand
    return best


def _official_province_scale_factors(
    stations: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, float]]:
    """与 grid.calibration.align_clusters_to_official_capacity 完全一致的分省风电/集中光伏下限补齐系数。"""
    from ..stations.distributed_pv import _OFFICIAL_2026Q3_WAN_KW

    provs = sorted({n.province for n in GRID_NODES})
    cat_wind_gw: dict[str, float] = {p: 0.0 for p in provs}
    cat_sc_gw: dict[str, float] = {p: 0.0 for p in provs}
    for st in stations:
        nid = assign_station_to_node(st)
        if not nid or nid not in GRID_NODE_BY_ID:
            continue
        prov = GRID_NODE_BY_ID[nid].province
        gw = float(st.get('capacity_kw') or 0.0) / 1e6
        if gw <= 0:
            continue
        if st.get('type') == 'solar':
            cat_sc_gw[prov] = cat_sc_gw.get(prov, 0.0) + gw
        else:
            cat_wind_gw[prov] = cat_wind_gw.get(prov, 0.0) + gw

    official_sc_gw = {row[0]: float(row[2]) / 100.0 for row in _OFFICIAL_2026Q3_WAN_KW}
    growth_26q3 = _OFFICIAL_WIND_2026Q3_NATIONAL_GW / _OFFICIAL_WIND_2025_NATIONAL_GW
    rem_2025_gw = max(0.0, _OFFICIAL_WIND_2025_NATIONAL_GW - sum(_OFFICIAL_WIND_2025_TOP10_GW.values()))
    rem_cat_gw = sum(gw for prov, gw in cat_wind_gw.items() if prov not in _OFFICIAL_WIND_2025_TOP10_GW)
    rem_ratio = (rem_2025_gw / rem_cat_gw) if rem_cat_gw > 1e-6 else 1.0

    wind_factors: dict[str, float] = {}
    solar_factors: dict[str, float] = {}
    for prov in provs:
        cw = cat_wind_gw.get(prov, 0.0)
        tw = (
            _OFFICIAL_WIND_2025_TOP10_GW[prov] * growth_26q3
            if prov in _OFFICIAL_WIND_2025_TOP10_GW
            else cw * rem_ratio * growth_26q3
        )
        wind_factors[prov] = (tw / cw) if (cw > 1e-6 and tw > cw * 1.0001) else 1.0

        cs = cat_sc_gw.get(prov, 0.0)
        ts = official_sc_gw.get(prov, 0.0)
        solar_factors[prov] = (ts / cs) if (cs > 1e-6 and ts > cs * 1.0001) else 1.0
    return wind_factors, solar_factors


def grid_buckets() -> dict[str, dict[str, Any]]:
    """按 29 电网区聚合全量场站与县域分布式光伏，构建 0.25° 多簇装机加权与多城负荷加权代表点。"""
    stations, dpv_counties, stamp, _ = load_grid_catalog()
    if _buckets_cache['stamp'] == stamp and _buckets_cache['data'] is not None:
        return _buckets_cache['data']

    wind_factors, solar_factors = _official_province_scale_factors(stations)
    node_to_area = {n.node_id: n.price_area_code for n in GRID_NODES if n.price_area_code}

    # 按现货区拆分陆上风电（保留 node_id 用于微地形订正）、海上风电、集中光伏、分布式光伏
    w_on_by_area_node: dict[str, dict[str, list[tuple[float, float, float]]]] = {c: {} for c in GRID_PROFILES}
    w_off_by_area: dict[str, list[tuple[float, float, float]]] = {c: [] for c in GRID_PROFILES}
    sc_by_area: dict[str, list[tuple[float, float, float]]] = {c: [] for c in GRID_PROFILES}
    dpv_by_area: dict[str, list[tuple[float, float, float]]] = {c: [] for c in GRID_PROFILES}
    w_cnt_by_area: dict[str, int] = {c: 0 for c in GRID_PROFILES}
    s_cnt_by_area: dict[str, int] = {c: 0 for c in GRID_PROFILES}

    for st in stations:
        nid = assign_station_to_node(st)
        code = node_to_area.get(nid or '')
        if not code or code not in GRID_PROFILES:
            continue
        mw = float(st.get('capacity_kw') or 0.0) / 1000.0
        if mw <= 0:
            continue
        lat = float(st['latitude'])
        lon = float(st['longitude'])
        prov = GRID_NODE_BY_ID[nid].province
        if st.get('type') == 'solar':
            s_cnt_by_area[code] += 1
            sc_by_area[code].append((lat, lon, mw * solar_factors.get(prov, 1.0)))
        else:
            w_cnt_by_area[code] += 1
            adj_mw = mw * wind_factors.get(prov, 1.0)
            if _is_offshore_wind(st):
                w_off_by_area[code].append((lat, lon, adj_mw))
            else:
                w_on_by_area_node[code].setdefault(nid, []).append((lat, lon, adj_mw))

    for ct in dpv_counties:
        nid = assign_county_to_node(ct)
        code = node_to_area.get(nid or '')
        if not code or code not in GRID_PROFILES:
            continue
        mw = float(ct.get('distributed_mw') or 0.0)
        if mw <= 0:
            continue
        dpv_by_area[code].append((float(ct['latitude']), float(ct['longitude']), mw))

    buckets: dict[str, dict[str, Any]] = {}
    for code, profile in GRID_PROFILES.items():
        unique_points: dict[str, tuple[float, float]] = {}

        def _reg(key: str, la: float, lo: float) -> str:
            k, coord = snap(la, lo, step=0.25)
            unique_points[k] = coord
            return k

        # 1) 陆上风电多簇（按省内子节点分别聚类以保留精确微地形系数）
        onshore_clusters: list[tuple[str, float, float, float, str]] = []
        sub_nodes = w_on_by_area_node[code]
        per_node_k = 6 if len(sub_nodes) <= 1 else 4
        for nid, pts in sorted(sub_nodes.items()):
            for key, la, lo, mw in _adaptive_clusters(pts, max_k=per_node_k):
                k = _reg(key, la, lo)
                onshore_clusters.append((k, la, lo, mw, nid))

        # 2) 海上风电多簇（独立海风曲线与粗糙度）
        offshore_clusters: list[tuple[str, float, float, float]] = []
        for key, la, lo, mw in _adaptive_clusters(w_off_by_area[code], max_k=3):
            k = _reg(key, la, lo)
            offshore_clusters.append((k, la, lo, mw))

        # 3) 集中式光伏多簇
        solar_cent_clusters: list[tuple[str, float, float, float]] = []
        for key, la, lo, mw in _adaptive_clusters(sc_by_area[code], max_k=6):
            k = _reg(key, la, lo)
            solar_cent_clusters.append((k, la, lo, mw))

        # 4) 县域分布式光伏多簇
        solar_dpv_clusters: list[tuple[str, float, float, float]] = []
        for key, la, lo, mw in _adaptive_clusters(dpv_by_area[code], max_k=6):
            k = _reg(key, la, lo)
            solar_dpv_clusters.append((k, la, lo, mw))

        # 5) 多城负荷加权代表点
        raw_load = load_centers_for_area(code) or (
            (profile['load_city'], float(profile['load_lat']), float(profile['load_lon']), 1.0),
        )
        load_by_key: dict[str, tuple[str, float, float, float]] = {}
        load_city_names: list[str] = []
        for city, la, lo, wt in raw_load:
            if city not in load_city_names:
                load_city_names.append(city)
            k = _reg('', la, lo)
            prev = load_by_key.get(k)
            if prev is not None:
                tot_w = prev[3] + wt
                load_by_key[k] = (k, (prev[1] * prev[3] + la * wt) / tot_w, (prev[2] * prev[3] + lo * wt) / tot_w, tot_w)
            else:
                load_by_key[k] = (k, la, lo, wt)
        load_clusters = sorted(load_by_key.values(), key=lambda x: -x[3])
        load_city_label = (
            f"{profile['load_city']}等{len(load_city_names)}城"
            if len(load_city_names) > 1
            else profile['load_city']
        )

        w_on_mw = sum(c[3] for c in onshore_clusters)
        w_off_mw = sum(c[3] for c in offshore_clusters)
        w_cap_mw = w_on_mw + w_off_mw
        sc_cap_mw = sum(c[3] for c in solar_cent_clusters)
        dpv_cap_mw = sum(c[3] for c in solar_dpv_clusters)
        s_cap_mw = sc_cap_mw + dpv_cap_mw

        w_lat = (
            (sum(c[1] * c[3] for c in onshore_clusters) + sum(c[1] * c[3] for c in offshore_clusters)) / w_cap_mw
            if w_cap_mw > 0 else float(profile['load_lat'])
        )
        w_lon = (
            (sum(c[2] * c[3] for c in onshore_clusters) + sum(c[2] * c[3] for c in offshore_clusters)) / w_cap_mw
            if w_cap_mw > 0 else float(profile['load_lon'])
        )
        s_lat = (
            (sum(c[1] * c[3] for c in solar_cent_clusters) + sum(c[1] * c[3] for c in solar_dpv_clusters)) / s_cap_mw
            if s_cap_mw > 0 else float(profile['load_lat'])
        )
        s_lon = (
            (sum(c[2] * c[3] for c in solar_cent_clusters) + sum(c[2] * c[3] for c in solar_dpv_clusters)) / s_cap_mw
            if s_cap_mw > 0 else float(profile['load_lon'])
        )

        buckets[code] = {
            'area_code': code,
            'province_code': code[:6],
            'name': profile['name'],
            'province': profile['province'],
            'load_city': load_city_label,
            'load_cities': load_city_names,
            'load_lat': profile['load_lat'],
            'load_lon': profile['load_lon'],
            'station_count': w_cnt_by_area[code] + s_cnt_by_area[code],
            'wind_count': w_cnt_by_area[code],
            'solar_count': s_cnt_by_area[code],
            'wind_capacity_mw': round(w_cap_mw, 1),
            'wind_offshore_capacity_mw': round(w_off_mw, 1),
            'solar_capacity_mw': round(s_cap_mw, 1),
            'solar_cent_capacity_mw': round(sc_cap_mw, 1),
            'solar_dpv_capacity_mw': round(dpv_cap_mw, 1),
            'total_capacity_mw': round(w_cap_mw + s_cap_mw, 1),
            'wind_lat': round(w_lat, 4),
            'wind_lon': round(w_lon, 4),
            'solar_lat': round(s_lat, 4),
            'solar_lon': round(s_lon, 4),
            'wind_onshore_clusters': onshore_clusters,
            'wind_offshore_clusters': offshore_clusters,
            'solar_cent_clusters': solar_cent_clusters,
            'solar_dpv_clusters': solar_dpv_clusters,
            'load_clusters': load_clusters,
            'unique_points': unique_points,
            'weather_point_count': len(unique_points),
        }

    _buckets_cache.update({'stamp': stamp, 'data': buckets})
    return buckets


def _clean_series_24(arr: Any, n: int) -> np.ndarray:
    out = np.full(n, np.nan, dtype=float)
    if not isinstance(arr, list):
        return out
    lim = min(n, len(arr))
    for i in range(lim):
        v = arr[i]
        if v is not None:
            try:
                fv = float(v)
                if math.isfinite(fv):
                    out[i] = fv
            except (TypeError, ValueError):
                pass
    return out


def _evaluate_bucket_day(
    bucket: dict[str, Any],
    point_payloads: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """逐簇调用高精度物理模型计算省域风光出力，并计算装机/负荷加权逐时气象驱动序列。"""
    times: list[str] = []
    for key in bucket['unique_points']:
        pl = point_payloads.get(key)
        t_list = (pl.get('hourly') or {}).get('time') if isinstance(pl, dict) else None
        if t_list:
            times = [str(t) for t in t_list[:24]]
            break
    n_t = min(24, len(times))
    if n_t == 0:
        return []

    parsed: dict[str, dict[str, Any]] = {}
    for key in bucket['unique_points']:
        pl = point_payloads.get(key)
        if not isinstance(pl, dict):
            continue
        hr = pl.get('hourly') or {}
        w100 = _clean_series_24(hr.get('wind_speed_100m'), n_t)
        w10 = _clean_series_24(hr.get('wind_speed_10m'), n_t)
        ghi = _clean_series_24(hr.get('shortwave_radiation'), n_t)
        cloud = _clean_series_24(hr.get('cloud_cover'), n_t)
        t2m = _clean_series_24(hr.get('temperature_2m'), n_t)
        sp = _clean_series_24(hr.get('surface_pressure'), n_t)
        parsed[key] = {
            'elevation': float(pl.get('elevation') or 0.0),
            'w100': w100,
            'has_w100': bool(np.isfinite(w100).any()),
            'w10': w10,
            'has_w10': bool(np.isfinite(w10).any()),
            'ghi': ghi,
            'cloud': cloud,
            't2m': t2m,
            'sp': sp if np.isfinite(sp).any() else None,
        }

    pc = _PHYS_CAL
    wind_mw = np.zeros(n_t, dtype=float)
    solar_mw = np.zeros(n_t, dtype=float)

    w100_num = np.zeros(n_t, dtype=float)
    w100_den = np.zeros(n_t, dtype=float)
    ghi_num = np.zeros(n_t, dtype=float)
    ghi_den = np.zeros(n_t, dtype=float)
    cs_ghi_num = np.zeros(n_t, dtype=float)
    cs_ghi_den = np.zeros(n_t, dtype=float)
    cloud_num = np.zeros(n_t, dtype=float)
    cloud_den = np.zeros(n_t, dtype=float)
    temp_num = np.zeros(n_t, dtype=float)
    temp_den = np.zeros(n_t, dtype=float)

    onshore_shear = 10.0 ** 0.143
    offshore_shear = 10.0 ** 0.11

    def _accum(num: np.ndarray, den: np.ndarray, vals: np.ndarray, weight: float) -> None:
        if weight <= 0:
            return
        ok = np.isfinite(vals)
        if np.any(ok):
            num[ok] += vals[ok] * weight
            den[ok] += weight

    # 1) 陆上风电多簇：逐簇应用微地形系数 + 空气密度 + 场群效率
    for key, _la, _lo, mw, nid in bucket['wind_onshore_clusters']:
        wd = parsed.get(key)
        if wd is None or mw <= 0:
            continue
        if wd['has_w100'] or wd['has_w10']:
            cf = wind_cf_100m_vec(
                wd['w100'] if wd['has_w100'] else None,
                wd['w10'] if wd['has_w10'] else None,
                temperature_c=wd['t2m'],
                surface_pressure_hpa=wd['sp'],
                elevation_m=wd['elevation'],
                is_offshore=False,
                fleet_efficiency=pc.wind_fleet_eff_onshore,
                wind_speed_scale=_NODE_WIND_MICROSCALE.get(nid, 1.0),
            )
            wind_mw += mw * cf
            v_disp = np.where(np.isfinite(wd['w100']), wd['w100'], wd['w10'] * onshore_shear)
            _accum(w100_num, w100_den, v_disp, mw)

    # 2) 海上风电多簇：独立海风功率曲线与海陆高程补偿
    for key, _la, _lo, mw in bucket['wind_offshore_clusters']:
        wd = parsed.get(key)
        if wd is None or mw <= 0:
            continue
        if wd['has_w100'] or wd['has_w10']:
            off_scale = 1.24 if wd['elevation'] > 15.0 else 1.00
            cf = wind_cf_100m_vec(
                wd['w100'] if wd['has_w100'] else None,
                wd['w10'] if wd['has_w10'] else None,
                temperature_c=wd['t2m'],
                surface_pressure_hpa=wd['sp'],
                elevation_m=0.0,
                is_offshore=True,
                fleet_efficiency=pc.wind_fleet_eff_offshore,
                wind_speed_scale=off_scale,
            )
            wind_mw += mw * cf
            v_disp = np.where(np.isfinite(wd['w100']), wd['w100'], wd['w10'] * offshore_shear)
            _accum(w100_num, w100_den, v_disp, mw)

    # 3) 集中式光伏多簇：Erbs + Hay-Davies POA 倾角辐射 + Faiman 电池温升 + 逆变器削峰
    for key, la, lo, mw in bucket['solar_cent_clusters']:
        wd = parsed.get(key)
        if wd is None or mw <= 0:
            continue
        cf = solar_cf_poa_vec(
            wd['ghi'],
            times,
            la,
            lo,
            temperature_c=wd['t2m'],
            wind_10m_ms=wd['w10'] if wd['has_w10'] else None,
            is_distributed=False,
            dc_ac_ratio=pc.solar_dc_ac_cent,
            system_pr=pc.solar_pr_cent,
        )
        solar_mw += mw * cf
        _accum(ghi_num, ghi_den, wd['ghi'], mw)
        _accum(cs_ghi_num, cs_ghi_den, clear_sky_ghi_vec(times, la, lo, elevation_m=wd['elevation']), mw)
        _accum(cloud_num, cloud_den, wd['cloud'], mw)

    # 4) 县域分布式光伏多簇：屋顶平缓倾角 + 屋顶散热参数 + 分布式 PR
    for key, la, lo, mw in bucket['solar_dpv_clusters']:
        wd = parsed.get(key)
        if wd is None or mw <= 0:
            continue
        cf = solar_cf_poa_vec(
            wd['ghi'],
            times,
            la,
            lo,
            temperature_c=wd['t2m'],
            wind_10m_ms=wd['w10'] if wd['has_w10'] else None,
            is_distributed=True,
            dc_ac_ratio=pc.solar_dc_ac_dpv,
            system_pr=pc.solar_pr_dpv,
        )
        solar_mw += mw * cf
        _accum(ghi_num, ghi_den, wd['ghi'], mw)
        _accum(cs_ghi_num, cs_ghi_den, clear_sky_ghi_vec(times, la, lo, elevation_m=wd['elevation']), mw)
        _accum(cloud_num, cloud_den, wd['cloud'], mw)

    # 5) 多城负荷加权 2m 气温（无光伏/无风电时也用作辐射/云量兜底）
    for key, la, lo, wt in bucket['load_clusters']:
        wd = parsed.get(key)
        if wd is None or wt <= 0:
            continue
        _accum(temp_num, temp_den, wd['t2m'], wt)
        if not bucket['solar_cent_clusters'] and not bucket['solar_dpv_clusters']:
            _accum(ghi_num, ghi_den, wd['ghi'], wt)
            _accum(cs_ghi_num, cs_ghi_den, clear_sky_ghi_vec(times, la, lo, elevation_m=wd['elevation']), wt)
            _accum(cloud_num, cloud_den, wd['cloud'], wt)
        if not bucket['wind_onshore_clusters'] and not bucket['wind_offshore_clusters']:
            v_disp = np.where(np.isfinite(wd['w100']), wd['w100'], wd['w10'] * onshore_shear)
            _accum(w100_num, w100_den, v_disp, wt)

    total_cap = max(float(bucket['total_capacity_mw']), 0.1)
    hourly: list[dict[str, Any]] = []
    for h in range(n_t):
        w_v = round(float(wind_mw[h]), 1)
        s_v = round(float(solar_mw[h]), 1)
        tot_v = round(w_v + s_v, 1)
        cf_pct = round(tot_v / total_cap * 100.0, 1)
        hourly.append({
            'hour': h,
            'time': f'{h:02d}:00',
            'wind_mw': w_v,
            'solar_mw': s_v,
            'total_mw': tot_v,
            'renewable_cf': cf_pct,
            'wind_speed_100m': round(float(w100_num[h] / w100_den[h]), 1) if w100_den[h] > 0 else None,
            'ghi': round(float(ghi_num[h] / ghi_den[h]), 1) if ghi_den[h] > 0 else None,
            'clear_sky_ghi': round(float(cs_ghi_num[h] / cs_ghi_den[h]), 1) if cs_ghi_den[h] > 0 else None,
            'cloud_cover': round(float(cloud_num[h] / cloud_den[h]), 1) if cloud_den[h] > 0 else None,
            'temperature': round(float(temp_num[h] / temp_den[h]), 1) if temp_den[h] > 0 else None,
        })
    return hourly


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 6 or len(xs) != len(ys):
        return None
    x = np.asarray(xs, dtype=float)
    y = np.asarray(ys, dtype=float)
    sx, sy = float(np.std(x)), float(np.std(y))
    if sx < 1e-6 or sy < 1e-6:
        return None
    r = float(np.corrcoef(x, y)[0, 1])
    return round(r, 3) if math.isfinite(r) else None


async def _fetch_open_meteo_chunk(
    client: Any,
    url: str,
    coords: list[tuple[float, float]],
    base_params: dict[str, Any],
    used_source: str,
    sem: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    params = {
        **base_params,
        'latitude': ','.join(f'{la:.4f}' for la, _ in coords),
        'longitude': ','.join(f'{lo:.4f}' for _, lo in coords),
    }
    async with sem:
        resp = await client.get(url, params=params, timeout=25)
    if resp.status_code >= 400:
        raise RuntimeError(f'{used_source.upper()} 返回 HTTP {resp.status_code}')
    raw = resp.json()
    payloads = raw if isinstance(raw, list) else [raw]
    if len(payloads) != len(coords):
        raise RuntimeError(f'{used_source.upper()} 返回点数不匹配 ({len(payloads)}/{len(coords)})')
    first_h = payloads[0].get('hourly') or {}
    if not (first_h.get('time') or []):
        raise RuntimeError(f'{used_source.upper()} 返回空时间序列')
    has_val = any(
        v is not None
        for pl in payloads[: min(4, len(payloads))]
        for k, arr in (pl.get('hourly') or {}).items()
        if k != 'time' and isinstance(arr, list)
        for v in arr
    )
    if not has_val:
        raise RuntimeError(f'{used_source.upper()} 该日期无有效气象值')
    return payloads


async def _fetch_open_meteo_batch(
    coords: list[tuple[float, float]],
    hourly_vars: str,
    *,
    start_date: str,
    end_date: str,
    model_id: str = 'ifs',
) -> tuple[list[dict[str, Any]], str]:
    """批量分片并发请求本机 Open-Meteo（优先 /forecast，超历史窗口或报错时自动回退 /archive ERA5）。"""
    if not coords:
        return [], model_id
    settings = get_settings()
    forecast_url = settings.open_meteo_base_url
    archive_url = forecast_url.replace('/forecast', '/archive')
    model_name = site_forecast.MODEL_PARAMS.get(model_id, site_forecast.MODEL_PARAMS['ifs'])['models']

    today_cst = datetime.now(CST).date()
    try:
        start_d = date.fromisoformat(start_date)
    except ValueError:
        start_d = today_cst
    delta = (today_cst - start_d).days
    use_archive = delta > 88

    common = {
        'start_date': start_date,
        'end_date': end_date,
        'hourly': hourly_vars,
        'wind_speed_unit': 'ms',
        'timezone': 'Asia/Shanghai',
    }

    client = site_forecast._http_client()
    attempts: list[tuple[str, dict[str, Any], str]] = []
    if not use_archive:
        attempts.append((forecast_url, {**common, 'models': model_name}, model_id))
        if model_id != 'gfs':
            attempts.append((forecast_url, {**common, 'models': site_forecast.MODEL_PARAMS['gfs']['models']}, 'gfs'))
    if delta >= 5:
        attempts.append((archive_url, {**common, 'models': 'era5_seamless'}, 'era5'))

    chunks = [coords[i : i + _BATCH_CHUNK_SIZE] for i in range(0, len(coords), _BATCH_CHUNK_SIZE)]
    last_err = '气象接口暂不可用'
    for url, base_params, used_source in attempts:
        sem = asyncio.Semaphore(_BATCH_MAX_CONCURRENCY)
        try:
            if len(chunks) == 1:
                payloads = await _fetch_open_meteo_chunk(client, url, chunks[0], base_params, used_source, sem)
                return payloads, used_source
            parts = await asyncio.gather(
                *(_fetch_open_meteo_chunk(client, url, ch, base_params, used_source, sem) for ch in chunks),
            )
            merged: list[dict[str, Any]] = []
            for part in parts:
                merged.extend(part)
            return merged, used_source
        except Exception as exc:
            last_err = str(exc) or type(exc).__name__
            continue
    raise RuntimeError(last_err)


def _build_insights(
    name: str,
    hourly: list[dict[str, Any]],
    da_96: list[float | None],
    rt_96: list[float | None],
    bucket: dict[str, Any],
    corr: float | None,
) -> list[str]:
    insights: list[str] = []
    valid_da = [v for v in da_96 if v is not None]
    if not valid_da or not hourly:
        return insights

    da_mean = sum(valid_da) / len(valid_da)
    da_max = max(valid_da)
    da_min = min(valid_da)
    neg_hours = sum(1 for v in valid_da if v < 0) * 0.25

    def _fmt_power(mw: float) -> str:
        return f"{mw / 1000:.1f} GW" if mw >= 1000 else f"{mw:.0f} MW"

    # 1. 午间 11:00–14:00 新能源大发与电价压低
    midday = [h for h in hourly if 11 <= h['hour'] <= 14]
    midday_da = [v for v in da_96[44:60] if v is not None]
    if midday and midday_da:
        peak_mid = max(midday, key=lambda h: h['total_mw'])
        mid_price = sum(midday_da) / len(midday_da)
        diff = da_mean - mid_price
        if diff >= 25:
            insights.append(
                f"午间风光出力 {_fmt_power(peak_mid['total_mw'])}（占装机 {peak_mid['renewable_cf']:.0f}%，GHI {peak_mid['ghi'] or 0:.0f} W/m²），"
                f"日前均价 {mid_price:.1f} 元/MWh，较全天均价低 {diff:.1f} 元。"
            )
        else:
            insights.append(
                f"午间新能源最高出力 {_fmt_power(peak_mid['total_mw'])}（占装机 {peak_mid['renewable_cf']:.0f}%），"
                f"日前均价 {mid_price:.1f} 元/MWh。"
            )

    # 2. 晚高峰 17:00–21:00 净出力爬坡与峰价
    eve = [h for h in hourly if 17 <= h['hour'] <= 21]
    eve_da = [v for v in da_96[68:84] if v is not None]
    if midday and eve and eve_da:
        mid_max_mw = max(h['total_mw'] for h in midday)
        eve_min_mw = min(h['total_mw'] for h in eve)
        drop_mw = mid_max_mw - eve_min_mw
        eve_peak = max(eve_da)
        eve_temp = next((h['temperature'] for h in eve if h['temperature'] is not None), None)
        temp_note = f"，{bucket['load_city']} {eve_temp:.1f}°C" if eve_temp is not None else ''
        if drop_mw > 0:
            insights.append(
                f"晚峰 17:00–21:00 出力回落 {_fmt_power(drop_mw)}{temp_note}，日前电价冲高至 {eve_peak:.1f} 元/MWh。"
            )

    # 3. 负电价提醒（相关系数已由顶栏独立展示，仅在归因不足 2 条时作补充）
    if neg_hours > 0:
        insights.append(f"全天出现 {neg_hours:g} 小时负电价（最低 {da_min:.1f} 元/MWh），峰谷差 {da_max - da_min:.1f} 元/MWh。")
    elif len(insights) < 2 and corr is not None and corr <= -0.45:
        insights.append(f"{name}新能源出力与日前电价呈负相关（r = {corr:.2f}），风光大发主导峰谷价差。")
    elif len(insights) < 2 and corr is not None and corr >= 0.35:
        insights.append(f"新能源出力与电价呈正相关（r = {corr:+.2f}），负荷与外送因素占主导。")

    # 4. 实时-日前偏差
    valid_rt = [v for v in rt_96 if v is not None]
    if len(valid_rt) >= 48:
        rt_mean = sum(valid_rt) / len(valid_rt)
        bias = rt_mean - da_mean
        if abs(bias) >= 20:
            direction = '高于' if bias > 0 else '低于'
            insights.append(f"实时均价 {rt_mean:.1f} 元/MWh，{direction}日前均价 {abs(bias):.1f} 元/MWh。")

    return insights[:4]


async def province_nexus(area_code: str, trade_date: str = '', model: str = 'ifs') -> dict[str, Any]:
    """返回指定电网区某交易日的「现货电价 × 省域风光出力 × 气象要素」三轨联动数据。"""
    buckets = grid_buckets()
    if area_code not in buckets:
        raise ValueError(f'暂不支持该电网区代码：{area_code}')
    bucket = buckets[area_code]

    # 仅按主键查询目标单省单日 96 行（无需全表加载全国 29 省历史曲线）
    price_store.initialize()
    with price_store.db() as c:
        if not trade_date:
            latest = c.execute(
                'SELECT MAX(trade_date) FROM clear_price_curve WHERE area_code=?',
                (area_code,),
            ).fetchone()[0]
            trade_date = latest or price_store.today()
        raw_rows = c.execute(
            'SELECT slot_end, day_ahead, real_time, fetched_at FROM clear_price_curve '
            'WHERE area_code=? AND trade_date=? ORDER BY slot_end',
            (area_code, trade_date),
        ).fetchall()

    if raw_rows:
        da_96, rt_96, _ = arbitrage._resample_day_to_96(raw_rows)
    else:
        da_96, rt_96 = [None] * 96, [None] * 96

    starts = [0] + [int(r['slot_end']) for r in raw_rows[:-1]]
    price_slots = [
        {
            'start': b,
            'end': int(r['slot_end']),
            'label': f"{int(r['slot_end']) // 60:02d}:{int(r['slot_end']) % 60:02d}",
            'day_ahead': r['day_ahead'],
            'real_time': r['real_time'],
        }
        for r, b in zip(raw_rows, starts)
    ]

    # 拉取或命中省域 0.25° 多簇装机加权与多城负荷加权逐时气象
    cache_key = (area_code, trade_date, model)
    now_mono = time.monotonic()
    weather_block = None
    weather_error = ''
    cached = _nexus_weather_cache.get(cache_key)
    if cached and now_mono - cached[0] < _NEXUS_CACHE_TTL:
        weather_block = cached[1]
    else:
        ordered_keys = sorted(bucket['unique_points'].keys())
        coords = [bucket['unique_points'][k] for k in ordered_keys]
        try:
            payloads, used_source = await _fetch_open_meteo_batch(
                coords,
                _NEXUS_WEATHER_VARS,
                start_date=trade_date,
                end_date=trade_date,
                model_id=model,
            )
            point_payloads = dict(zip(ordered_keys, payloads))
            hourly = _evaluate_bucket_day(bucket, point_payloads)
            weather_block = {'source': used_source, 'hourly': hourly}
            if len(_nexus_weather_cache) > 128:
                _nexus_weather_cache.clear()
            _nexus_weather_cache[cache_key] = (now_mono, weather_block)
        except Exception as exc:
            weather_error = str(exc)

    hourly_rows = weather_block['hourly'] if weather_block else []
    # 将 96 点日前价按小时均值对齐 24 小时用于相关性计算
    xs_power: list[float] = []
    ys_price: list[float] = []
    for h_row in hourly_rows:
        h = h_row['hour']
        hour_da = [v for v in da_96[h * 4: h * 4 + 4] if v is not None]
        if hour_da:
            xs_power.append(h_row['total_mw'])
            ys_price.append(sum(hour_da) / len(hour_da))
    corr = _pearson(xs_power, ys_price)

    insights = _build_insights(bucket['name'], hourly_rows, da_96, rt_96, bucket, corr)
    dispatch_signal = None
    try:
        from ..grid.forecast import cached_grid_dispatch

        disp_payload = cached_grid_dispatch(72, model) or cached_grid_dispatch(72, 'ifs')
        if disp_payload:
            raw_sig = (disp_payload.get('spot_signals') or {}).get(area_code)
            if raw_sig:
                by_date = raw_sig.get('by_date') or {}
                t_date = raw_sig.get('target_date') or ''
                dispatch_signal = {
                    'model': disp_payload.get('model'),
                    'generated_at': disp_payload.get('generated_at'),
                    'region': raw_sig.get('region'),
                    'node_ids': raw_sig.get('node_ids') or [],
                    'target_date': t_date,
                    'curtail_gwh': raw_sig.get('curtail_gwh'),
                    'curtail_hours': raw_sig.get('curtail_hours'),
                    'peak_curtail_gw': raw_sig.get('peak_curtail_gw'),
                    're_util_pct': raw_sig.get('re_util_pct'),
                    'peak_stress_hour': raw_sig.get('peak_stress_hour'),
                    'net_load_min_gw': raw_sig.get('net_load_min_gw'),
                    'net_load_max_gw': raw_sig.get('net_load_max_gw'),
                    'evening_net_load_ramp_gw': raw_sig.get('evening_net_load_ramp_gw'),
                    'net_export_gwh': raw_sig.get('net_export_gwh'),
                    'curtail_risk': raw_sig.get('curtail_risk'),
                    'bottleneck_note': raw_sig.get('bottleneck_note') or '',
                    'day_hourly': by_date.get(trade_date),
                    'forecast_hourly': by_date.get(t_date),
                }
    except Exception:
        dispatch_signal = None

    ai_attribution = None
    try:
        from ..grid import ai_intel

        ai_attribution = ai_intel.get_price_attribution(area_code, trade_date)
    except Exception:
        ai_attribution = None

    return {
        'area_code': area_code,
        'name': bucket['name'],
        'date': trade_date,
        'model': weather_block['source'] if weather_block else model,
        'weather_status': 'ok' if weather_block else 'unavailable',
        'weather_error': weather_error,
        'grid': {
            'province': bucket['province'],
            'load_city': bucket['load_city'],
            'load_cities': bucket['load_cities'],
            'station_count': bucket['station_count'],
            'wind_capacity_mw': bucket['wind_capacity_mw'],
            'wind_offshore_capacity_mw': bucket['wind_offshore_capacity_mw'],
            'solar_capacity_mw': bucket['solar_capacity_mw'],
            'solar_cent_capacity_mw': bucket['solar_cent_capacity_mw'],
            'solar_dpv_capacity_mw': bucket['solar_dpv_capacity_mw'],
            'total_capacity_mw': bucket['total_capacity_mw'],
            'weather_point_count': bucket['weather_point_count'],
        },
        'price_slots': price_slots,
        'hourly': hourly_rows,
        'correlation_power_price': corr,
        'insights': insights,
        'dispatch_signal': dispatch_signal,
        'ai_attribution': ai_attribution,
    }


def compare_provinces(area_codes: list[str], trade_date: str = '') -> dict[str, Any]:
    """跨省 2–6 省现货分时曲线同图对比（按单日索引直查目标省，无需全表扫描）。"""
    codes = area_codes[:6]
    price_store.initialize()
    grouped: dict[str, list[Any]] = {}
    with price_store.db() as c:
        if not trade_date:
            latest = c.execute('SELECT MAX(trade_date) FROM clear_price_curve').fetchone()[0]
            trade_date = latest or price_store.today()
        if codes:
            placeholders = ','.join('?' for _ in codes)
            rows = c.execute(
                f'SELECT area_code, slot_end, day_ahead, real_time, fetched_at '
                f'FROM clear_price_curve WHERE trade_date=? AND area_code IN ({placeholders}) '
                f'ORDER BY area_code, slot_end',
                (trade_date, *codes),
            ).fetchall()
            for r in rows:
                grouped.setdefault(str(r['area_code']), []).append(r)

    area_names = {a['code']: a['name'] for a in AREAS}
    series = []
    for code in codes:
        day_rows = grouped.get(code)
        if not day_rows:
            continue
        da, rt, _ = arbitrage._resample_day_to_96(day_rows)
        if not (all(v is not None for v in da) or all(v is not None for v in rt)):
            continue
        valid_da = [v for v in da if v is not None]
        valid_rt = [v for v in rt if v is not None]
        da_avg = round(sum(valid_da) / len(valid_da), 1) if valid_da else None
        rt_avg = round(sum(valid_rt) / len(valid_rt), 1) if valid_rt else None
        da_max = round(max(valid_da), 1) if valid_da else None
        da_min = round(min(valid_da), 1) if valid_da else None
        spread = round(da_max - da_min, 1) if (da_max is not None and da_min is not None) else None
        neg_hours = round(sum(1 for v in valid_da if v < 0) * 0.25, 2)
        series.append({
            'area_code': code,
            'name': area_names.get(code, code),
            'day_ahead': da,
            'real_time': rt,
            'stats': {
                'da_avg': da_avg,
                'rt_avg': rt_avg,
                'da_max': da_max,
                'da_min': da_min,
                'spread': spread,
                'neg_hours': neg_hours,
            },
        })

    # 计算跨省最大同刻价差（元/MWh）
    max_inter_spread = None
    max_inter_slot = None
    if len(series) >= 2:
        for i in range(96):
            vals = [s['day_ahead'][i] for s in series if s['day_ahead'][i] is not None]
            if len(vals) >= 2:
                diff = max(vals) - min(vals)
                if max_inter_spread is None or diff > max_inter_spread:
                    max_inter_spread = round(diff, 1)
                    m = (i + 1) * 15
                    max_inter_slot = f'{m // 60:02d}:{m % 60:02d}'

    return {
        'date': trade_date,
        'series': series,
        'max_inter_province_spread': max_inter_spread,
        'max_inter_province_time': max_inter_slot,
    }


def _hist_price_profile(all_curves: dict[str, dict[str, dict[str, Any]]], lookback: int = 14) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    for code, by_date in all_curves.items():
        dates = sorted(d for d, v in by_date.items() if v['da_complete'])[-lookback:]
        if not dates:
            continue
        neg_days = 0
        min_prices = []
        max_prices = []
        spreads = []
        for d in dates:
            da = [float(v) for v in by_date[d]['day_ahead']]
            mn, mx = min(da), max(da)
            if mn < 0:
                neg_days += 1
            min_prices.append(mn)
            max_prices.append(mx)
            spreads.append(mx - mn)
        profiles[code] = {
            'days': len(dates),
            'neg_days': neg_days,
            'min_price': round(min(min_prices), 1),
            'avg_min_price': round(sum(min_prices) / len(min_prices), 1),
            'avg_max_price': round(sum(max_prices) / len(max_prices), 1),
            'avg_spread': round(sum(spreads) / len(spreads), 1),
        }
    return profiles


async def risk_radar() -> dict[str, Any]:
    """明日（T+1 北京时间）全国 29 省午间深谷/负电价与晚高峰冲高风险雷达。"""
    tomorrow = (datetime.now(CST).date() + timedelta(days=1)).isoformat()
    da_ver = arbitrage.da_curves_version()
    disp_payload = None
    try:
        from ..grid.forecast import cached_grid_dispatch

        disp_payload = cached_grid_dispatch(72, 'ifs')
    except Exception:
        disp_payload = None
    disp_gen_at = disp_payload.get('generated_at') if disp_payload else None
    stamp = (tomorrow, da_ver, disp_gen_at)
    now_mono = time.monotonic()
    if _radar_cache['data'] is not None and _radar_cache['stamp'] == stamp and (now_mono - _radar_cache['ts'] < _RADAR_CACHE_TTL):
        return _radar_cache['data']

    inflight = _radar_inflight.get(stamp)
    if inflight is not None and not inflight.done():
        return await inflight

    task = asyncio.create_task(_compute_risk_radar(tomorrow, stamp, disp_payload))
    _radar_inflight[stamp] = task

    def _cleanup(_t: asyncio.Task[dict[str, Any]]) -> None:
        if _radar_inflight.get(stamp) is _t:
            _radar_inflight.pop(stamp, None)

    task.add_done_callback(_cleanup)
    return await task


async def _compute_risk_radar(
    tomorrow: str,
    stamp: tuple[Any, ...],
    disp_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    now_mono = time.monotonic()
    all_curves = arbitrage.load_all_96_curves()
    buckets = grid_buckets()
    ordered_codes = list(GRID_PROFILES.keys())
    hist = _hist_price_profile(all_curves, lookback=14)

    # 将 29 电网区所有 0.25° 多簇代表点统一去重后分片并发拉取，避免跨省/跨技术重复请求
    all_unique: dict[str, tuple[float, float]] = {}
    for code in ordered_codes:
        all_unique.update(buckets[code]['unique_points'])
    ordered_keys = sorted(all_unique.keys())
    coords = [all_unique[k] for k in ordered_keys]

    raw_payloads, used_source = await _fetch_open_meteo_batch(
        coords,
        _NEXUS_WEATHER_VARS,
        start_date=tomorrow,
        end_date=tomorrow,
        model_id='ifs',
    )
    point_payloads = dict(zip(ordered_keys, raw_payloads))

    dispatch_signals: dict[str, dict[str, Any]] = (disp_payload.get('spot_signals') or {}) if disp_payload else {}
    dispatch_model = disp_payload.get('model') if disp_payload else None

    items: list[dict[str, Any]] = []
    for code in ordered_codes:
        b = buckets[code]
        h_profile = hist.get(code)
        d_sig = dispatch_signals.get(code)
        hourly_rows = _evaluate_bucket_day(b, point_payloads)

        mid_cfs: list[float] = []
        eve_cfs: list[float] = []
        eve_wind_cfs: list[float] = []
        mid_ghis: list[float] = []
        temps: list[float] = []

        wind_cap = max(float(b['wind_capacity_mw']), 0.1)
        for row in hourly_rows:
            h = int(row['hour'])
            tot_cf = float(row['renewable_cf'])
            w_cf = (float(row['wind_mw']) / wind_cap * 100.0) if b['wind_capacity_mw'] > 0 else 0.0
            ghi = row.get('ghi')
            l_temp = row.get('temperature')
            if l_temp is not None:
                temps.append(float(l_temp))
            if 11 <= h <= 14:
                mid_cfs.append(tot_cf)
                if ghi is not None:
                    mid_ghis.append(float(ghi))
            if 17 <= h <= 21:
                eve_cfs.append(tot_cf)
                eve_wind_cfs.append(w_cf)

        mid_cf = round(max(mid_cfs), 1) if mid_cfs else 0.0
        eve_cf = round(min(eve_cfs), 1) if eve_cfs else 0.0
        eve_wind_cf = round(sum(eve_wind_cfs) / len(eve_wind_cfs), 1) if eve_wind_cfs else 0.0
        cf_drop = round(max(0.0, mid_cf - eve_cf), 1)
        mid_ghi = round(max(mid_ghis), 0) if mid_ghis else 0.0
        t_max = round(max(temps), 1) if temps else None
        t_min = round(min(temps), 1) if temps else None

        # 1. 午间深谷 / 负电价风险评分（0–100），若 38 节点 LP 联合调度已预热则融入动态弃电压力
        valley_score = min(55.0, mid_cf * 0.95) + min(15.0, mid_ghi / 60.0)
        if h_profile:
            if h_profile['neg_days'] > 0:
                valley_score += min(30.0, 12.0 + h_profile['neg_days'] * 4.0)
            elif h_profile['avg_min_price'] < 80:
                valley_score += 18.0
            elif h_profile['avg_min_price'] < 150:
                valley_score += 8.0
        if d_sig and d_sig.get('re_util_pct') is not None:
            curt_gap = max(0.0, 100.0 - float(d_sig['re_util_pct']))
            if curt_gap >= 10.0:
                valley_score += min(22.0, curt_gap * 0.9)
            elif curt_gap >= 3.0:
                valley_score += min(10.0, curt_gap * 0.8)
            pen_pk = float(d_sig.get('re_penetration_peak_pct') or 0.0)
            if pen_pk >= 45.0:
                valley_score += min(12.0, (pen_pk - 40.0) * 0.25)
        valley_score = round(min(100.0, valley_score), 1)
        valley_level = 'high' if valley_score >= 68 else ('medium' if valley_score >= 45 else 'low')

        # 2. 晚峰冲高 / 爬坡风险评分（0–100）
        peak_score = min(45.0, cf_drop * 1.1) + (15.0 if eve_wind_cf < 15.0 else 0.0)
        temp_extreme = False
        if t_max is not None and t_max >= 33.0:
            peak_score += min(25.0, (t_max - 31.0) * 5.0)
            temp_extreme = True
        elif t_min is not None and t_min <= 0.0:
            peak_score += min(22.0, abs(t_min) * 2.2 + 8.0)
            temp_extreme = True
        if h_profile and h_profile['avg_spread'] >= 220:
            peak_score += 15.0
        peak_score = round(min(100.0, peak_score), 1)
        peak_level = 'high' if peak_score >= 65 else ('medium' if peak_score >= 42 else 'low')

        reasons: list[str] = []
        if d_sig and (d_sig.get('curtail_gwh') or 0) >= 0.5:
            b_note = f"（{d_sig['bottleneck_note']}）" if d_sig.get('bottleneck_note') else ''
            reasons.append(
                f"38节点联调预计弃电 {d_sig['curtail_gwh']:.1f} GWh（利用率 {d_sig['re_util_pct']:.1f}%，{d_sig['curtail_hours']}h 触底）{b_note}"
            )
        if valley_level in ('high', 'medium'):
            hist_note = f"，近14天出现{h_profile['neg_days']}天负价" if (h_profile and h_profile['neg_days'] > 0) else (
                f"，近期谷价均值{h_profile['avg_min_price']:.0f}元" if h_profile else ''
            )
            reasons.append(f"午间风光出力预计占装机 {mid_cf:.0f}%（GHI {mid_ghi:.0f} W/m²）{hist_note}")
        if peak_level in ('high', 'medium'):
            t_note = f"，{b['load_city']}极端气温 {t_max:.0f}°C/{t_min:.0f}°C" if (temp_extreme and t_max is not None and t_min is not None) else ''
            reasons.append(f"晚高峰风光占比回落 {cf_drop:.0f} 个百分点（晚间风电仅 {eve_wind_cf:.0f}%）{t_note}")
        if not reasons:
            reasons.append(f"明日风光出力与气温较平稳（午间出力占比 {mid_cf:.0f}%，{b['load_city']} {t_min if t_min is not None else '—'}°/{t_max if t_max is not None else '—'}°C）")

        items.append({
            'area_code': code,
            'province_code': code[:6],
            'name': b['name'],
            'load_city': b['load_city'],
            'valley_risk': valley_level,
            'valley_score': valley_score,
            'peak_risk': peak_level,
            'peak_score': peak_score,
            'midday_cf': mid_cf,
            'evening_drop_cf': cf_drop,
            'midday_ghi': mid_ghi,
            'temp_min': t_min,
            'temp_max': t_max,
            'hist_neg_days': h_profile['neg_days'] if h_profile else 0,
            'hist_avg_spread': h_profile['avg_spread'] if h_profile else None,
            'dispatch_region': d_sig.get('region') if d_sig else None,
            'dispatch_curtail_gwh': d_sig.get('curtail_gwh') if d_sig else None,
            'dispatch_curtail_hours': d_sig.get('curtail_hours') if d_sig else None,
            'dispatch_util_pct': d_sig.get('re_util_pct') if d_sig else None,
            'dispatch_net_load_min_gw': d_sig.get('net_load_min_gw') if d_sig else None,
            'dispatch_net_load_ramp_gw': d_sig.get('evening_net_load_ramp_gw') if d_sig else None,
            'dispatch_net_export_gwh': d_sig.get('net_export_gwh') if d_sig else None,
            'dispatch_curtail_risk': d_sig.get('curtail_risk') if d_sig else None,
            'dispatch_bottleneck_note': d_sig.get('bottleneck_note') if d_sig else '',
            'reason': '；'.join(reasons),
        })

    items.sort(key=lambda x: (-max(x['valley_score'], x['peak_score']), x['area_code']))
    payload = {
        'target_date': tomorrow,
        'model': used_source,
        'dispatch_model': dispatch_model,
        'generated_at': datetime.now(CST).isoformat(timespec='seconds'),
        'high_valley_count': sum(1 for i in items if i['valley_risk'] == 'high'),
        'high_peak_count': sum(1 for i in items if i['peak_risk'] == 'high'),
        'high_curtail_count': sum(1 for i in items if i.get('dispatch_curtail_risk') == 'high'),
        'items': items,
    }
    _radar_cache.update({'ts': now_mono, 'stamp': stamp, 'data': payload})
    return payload
