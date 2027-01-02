"""全国风光消纳与联合调度推演，按有效时刻聚合代表点气象和调度网络。

单模型调度、四模式融合、台账、通道负载与日前归档共用相同口径。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .. import site_forecast
from ..config import get_settings
from .catalog import load_grid_catalog
from . import corridor_history, transmission
from .calibration import (
    PhysicsCalibration,
    build_node_clusters,
    compute_node_available_series,
)
from .metrics import corridor_metrics, dispatch_alerts, province_exchange, risk_from_util, summarize_rows
from .dispatch import (
    DispatchParams,
    compute_conventional_bounds_mw,
    compute_price_stress_index,
    solve_dispatch_window,
    synthesize_node_loads_mw,
)
from .hydro_nuclear import (
    compute_node_hydro_nuclear_bounds_mw,
    fetch_live_basin_hydrology,
    summarize_hydro_nuclear_status,
)
from .topology import (
    GRID_CORRIDORS,
    CORRIDOR_SOURCES,
    CORRIDOR_VERSION,
    GRID_NODE_BY_ID,
    GRID_NODES,
    GRID_REGION_META,
    GRID_REGION_ORDER,
)
from .watershed_model import (
    fetch_live_basin_meteorology,
    run_watershed_fusion_for_window,
)

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

_ENGINE_VERSION = "grid_v10"
_FORECAST_CHUNK_SIZE = 72
_FORECAST_MAX_CONCURRENCY = 6
_DISPATCH_SOFT_TTL = 900.0
_DISPATCH_HARD_TTL = 3600.0
_DISPATCH_DISK_MAX_AGE = 21600.0

_INVALIDATED_AT = 0.0
_CLUSTER_CACHE: dict[str, Any] = {"stamp": None, "data": None}
_DISPATCH_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_DISPATCH_DISK_MTIME: dict[tuple[int, str], int | None] = {}
_ENSEMBLE_CACHE: dict[int, tuple[tuple[Any, ...], dict[str, Any]]] = {}
_DISPATCH_INFLIGHT: dict[tuple[int, str], asyncio.Task[dict[str, Any]]] = {}

# 29 个电力现货市场区域代码 -> 38 节点调度引擎节点列表（精确区分河北南网 / 蒙西 / 蒙东 / 省内送受子节点）
SPOT_AREA_TO_NODES: dict[str, tuple[str, tuple[str, ...]]] = {
    "130000000001": ("河北南网", ("hb_south",)),
    "140000000000": ("山西", ("sx",)),
    "150000000000": ("蒙西", ("mx_west", "mx_core")),
    "150000000001": ("蒙东", ("md",)),
    "210000000000": ("辽宁", ("ln",)),
    "220000000000": ("吉林", ("jl",)),
    "230000000000": ("黑龙江", ("hl",)),
    "310000000000": ("上海", ("sh",)),
    "320000000000": ("江苏", ("js_north", "js_south")),
    "330000000000": ("浙江", ("zj",)),
    "340000000000": ("安徽", ("ah",)),
    "350000000000": ("福建", ("fj",)),
    "360000000000": ("江西", ("jx",)),
    "370000000000": ("山东", ("sd",)),
    "410000000000": ("河南", ("ha",)),
    "420000000000": ("湖北", ("hb_c",)),
    "430000000000": ("湖南", ("hn_c",)),
    "440000000000": ("广东", ("gd_wing", "gd_prd")),
    "450000000000": ("广西", ("gx",)),
    "460000000000": ("海南", ("hi",)),
    "500000000000": ("重庆", ("cq",)),
    "510000000000": ("四川", ("sc",)),
    "520000000000": ("贵州", ("gz",)),
    "530000000000": ("云南", ("yn",)),
    "610000000000": ("陕西", ("sn",)),
    "620000000000": ("甘肃", ("gs_hexi", "gs_east")),
    "630000000000": ("青海", ("qh",)),
    "640000000000": ("宁夏", ("nx",)),
    "650000000000": ("新疆", ("xj_base", "xj_load")),
}

# 6 组省内送受断面成对展示元数据
INTRA_BOTTLENECK_PAIRS: tuple[dict[str, str], ...] = (
    {"province": "新疆维吾尔自治区", "label": "新疆", "send_node": "xj_base", "recv_node": "xj_load", "corridor_id": "sec_xj"},
    {"province": "甘肃省", "label": "甘肃", "send_node": "gs_hexi", "recv_node": "gs_east", "corridor_id": "sec_gs"},
    {"province": "内蒙古自治区", "label": "蒙西", "send_node": "mx_west", "recv_node": "mx_core", "corridor_id": "sec_mx"},
    {"province": "河北省", "label": "河北", "send_node": "hb_north", "recv_node": "hb_south", "corridor_id": "ac_hbn_hbs"},
    {"province": "江苏省", "label": "江苏", "send_node": "js_north", "recv_node": "js_south", "corridor_id": "sec_js"},
    {"province": "广东省", "label": "广东", "send_node": "gd_wing", "recv_node": "gd_prd", "corridor_id": "sec_gd"},
)


def invalidate_grid_dispatch_cache() -> None:
    """场站目录或分布式台账热更新时清空聚点、调度预报与全景图资产缓存。"""
    global _INVALIDATED_AT
    _INVALIDATED_AT = time.time()
    _CLUSTER_CACHE.update({"stamp": None, "data": None})
    _DISPATCH_CACHE.clear()
    _DISPATCH_DISK_MTIME.clear()
    _ENSEMBLE_CACHE.clear()
    try:
        from .panorama import invalidate_panorama_cache

        invalidate_panorama_cache()
    except Exception:
        pass
    try:
        from ..price.nexus import invalidate_nexus_cache

        invalidate_nexus_cache()
    except Exception:
        pass
    try:
        from ..http_cache import clear_http_response_cache

        clear_http_response_cache()
    except Exception:
        pass


def _get_live_clusters() -> tuple[dict[str, Any], int, int]:
    stations, dpv_counties, stamp, skipped = load_grid_catalog()
    if _CLUSTER_CACHE["stamp"] == stamp and _CLUSTER_CACHE["data"] is not None:
        return _CLUSTER_CACHE["data"], len(stations), len(dpv_counties)
    clusters = build_node_clusters(
        stations, dpv_counties,
        extra_points=get_settings().grid_extra_weather_points, batch_size=_FORECAST_CHUNK_SIZE,
        align_official_capacity=True,
    )
    clusters["catalog_version"] = stamp
    clusters["catalog_quality"] = skipped
    _CLUSTER_CACHE.update({"stamp": stamp, "data": clusters})
    return clusters, len(stations), len(dpv_counties)


def _iso_cst(raw: str) -> str:
    s = str(raw).strip().replace(" ", "T")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt.astimezone(CST).isoformat(timespec="seconds")


def _clean_float_list(arr: Any, start: int, end: int) -> list[float | None]:
    if not isinstance(arr, list):
        return []
    out: list[float | None] = []
    for v in arr[start:end]:
        if v is None:
            out.append(None)
        else:
            try:
                fv = float(v)
                out.append(fv if math.isfinite(fv) else None)
            except (TypeError, ValueError):
                out.append(None)
    return out


async def _fetch_chunk_forecast(
    chunk: list[tuple[str, float, float]],
    model: str,
    hours: int,
    now_prefix: str,
    semaphore: asyncio.Semaphore,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    settings = get_settings()
    model_name = site_forecast.MODEL_PARAMS[model]["models"]
    params = {
        "latitude": ",".join(f"{la:.2f}" for _, la, _ in chunk),
        "longitude": ",".join(f"{lo:.2f}" for _, _, lo in chunk),
        "models": model_name,
        "forecast_days": max(4, math.ceil((hours + 30) / 24)),
        "wind_speed_unit": "ms",
        "timezone": "Asia/Shanghai",
        "hourly": "wind_speed_100m,wind_speed_10m,shortwave_radiation,temperature_2m,surface_pressure,relative_humidity_2m",
    }
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            async with semaphore:
                resp = await site_forecast._http_client().get(settings.open_meteo_base_url, params=params, timeout=40)
            if resp.status_code >= 400:
                raise RuntimeError(f"{model.upper()} 返回 HTTP {resp.status_code}")
            raw = resp.json()
            payloads = raw if isinstance(raw, list) else [raw]
            if len(payloads) != len(chunk):
                raise RuntimeError(f"{model.upper()} 返回格点数不匹配 ({len(payloads)}/{len(chunk)})")
            start = datetime.fromisoformat(_iso_cst(now_prefix))
            times_out = [(start + timedelta(hours=i)).isoformat() for i in range(hours)]
            points_out: dict[str, dict[str, Any]] = {}
            for (key, _, _), payload in zip(chunk, payloads):
                hourly = payload.get("hourly") or {}
                # 按绝对时刻取数，不能将上游缺少尾部的前一窗口贴到当前时间轴。
                indices = {_iso_cst(t): i for i, t in enumerate(hourly.get("time") or [])}
                if not all(t in indices for t in times_out):
                    continue

                def series(name: str) -> list[float | None]:
                    raw = hourly.get(name) or []
                    cleaned = _clean_float_list(raw, 0, len(raw))
                    return [cleaned[indices[t]] if indices[t] < len(cleaned) else None for t in times_out]

                t2m, w10 = series("temperature_2m"), series("wind_speed_10m")
                ghi = series("shortwave_radiation")
                if any(v is None for arr in (t2m, w10, ghi) for v in arr):
                    continue
                w100 = series("wind_speed_100m")
                sp = series("surface_pressure")
                raw_rh = series("relative_humidity_2m")
                rh = [60.0 if v is None else v for v in raw_rh] if any(v is not None for v in raw_rh) else None
                points_out[key] = {
                    "elevation": float(payload.get("elevation") or 0.0),
                    "t2m": t2m,
                    "w10": w10,
                    "w100": w100,
                    "ghi": ghi,
                    "sp": sp,
                    "rh": rh,
                }
            if not times_out or not points_out:
                raise RuntimeError(f"{model.upper()} 返回空时间序列")
            return times_out, points_out
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                await asyncio.sleep(0.3)
    raise last_err or RuntimeError(f"{model.upper()} 格点天气拉取失败")


async def _fetch_live_grid_weather(
    unique_points: dict[str, tuple[float, float]],
    model: str,
    hours: int,
) -> tuple[str, dict[str, Any]]:
    now_cst = datetime.now(CST).replace(minute=0, second=0, microsecond=0)
    now_prefix = now_cst.strftime("%Y-%m-%dT%H:00")
    ordered = [(k, la, lo) for k, (la, lo) in sorted(unique_points.items())]
    chunks = [ordered[i : i + _FORECAST_CHUNK_SIZE] for i in range(0, len(ordered), _FORECAST_CHUNK_SIZE)]

    candidates = [model]
    if model != "gfs":
        candidates.append("gfs")
    if model != "ifs":
        candidates.append("ifs")

    last_err: Exception | None = None
    for cand in candidates:
        if cand not in site_forecast.MODEL_PARAMS:
            continue
        sem = asyncio.Semaphore(_FORECAST_MAX_CONCURRENCY)
        try:
            parts = await asyncio.gather(
                *(_fetch_chunk_forecast(ch, cand, hours, now_prefix, sem) for ch in chunks),
                return_exceptions=True,
            )
            merged_pts: dict[str, dict[str, Any]] = {}
            best_times: list[str] = []
            first_err: Exception | None = None
            for part in parts:
                if isinstance(part, Exception):
                    if first_err is None:
                        first_err = part
                else:
                    t_list, pts = part
                    if len(t_list) > len(best_times):
                        best_times = t_list
                    merged_pts.update(pts)
            if not best_times or len(merged_pts) < len(ordered) * 0.7:
                raise first_err or RuntimeError(f"{cand.upper()} 有效格点不足 ({len(merged_pts)}/{len(ordered)})")
            # 补齐极端情况偶发缺漏的个别格点（用最近邻已拉取格点兜底），避免 KeyError
            missing_count = len(ordered) - len(merged_pts)
            if missing_count:
                avail_keys = [(k, unique_points[k][0], unique_points[k][1]) for k in merged_pts]
                for k, la, lo in ordered:
                    if k not in merged_pts:
                        nearest_k = min(avail_keys, key=lambda x: (x[1] - la) ** 2 + ((x[2] - lo) * math.cos(math.radians(la))) ** 2)[0]
                        merged_pts[k] = merged_pts[nearest_k]
            if not any(
                v is not None and v > 0 for pt in merged_pts.values()
                for k in ("w100", "w10", "ghi") for v in (pt.get(k) or [])
            ):
                raise RuntimeError(f"{cand.upper()} 返回全空气象要素")
            quality = {
                "nearest_points": missing_count,
                "total_points": len(ordered),
                "wind_extrapolated_hours": sum(v is None for pt in merged_pts.values() for v in pt["w100"]),
                "pressure_estimated_hours": sum(v is None for pt in merged_pts.values() for v in pt["sp"]),
            }
            return cand, {"timestamps": best_times, "points": merged_pts, "quality": quality}
        except Exception as exc:
            last_err = exc
            log.warning("grid dispatch weather fetch failed for %s: %s", cand, exc)
            continue
    raise last_err or RuntimeError("全国动态调度气象拉取失败")


def _r2(val: float) -> float:
    return round(float(val), 2)


def _r1(val: float) -> float:
    return round(float(val), 1)


def _solve_and_format_dispatch(
    clusters: dict[str, Any],
    weather: dict[str, Any],
    *,
    hours: int,
    model_used: str,
    model_requested: str,
    station_count: int,
    county_count: int,
    fetch_ms: int,
    hydrology: dict[str, Any] | None = None,
    watershed_meteo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t_solve_start = time.perf_counter()
    times: list[str] = list(weather["timestamps"])[:hours]
    T = len(times)
    if T != hours or not times or any(
        datetime.fromisoformat(_iso_cst(b)) - datetime.fromisoformat(_iso_cst(a)) != timedelta(hours=1)
        for a, b in zip(times, times[1:])
    ):
        raise RuntimeError("调度气象时刻缺失或不连续")
    weather_trimmed = {"timestamps": times, "points": weather["points"]}

    calib = PhysicsCalibration()
    params = DispatchParams()

    avail = compute_node_available_series(clusters, weather_trimmed, phys=calib)
    loads_mw = synthesize_node_loads_mw(
        times,
        avail["node_temps_c"],
        node_rh_pct=avail.get("node_rh_pct"),
        node_wind10_ms=avail.get("node_wind10_ms"),
    )
    watershed_fusion = run_watershed_fusion_for_window(times, hydrology, watershed_meteo)
    hn_bounds = compute_node_hydro_nuclear_bounds_mw(
        times,
        hydrology,
        watershed_fusion=watershed_fusion,
        node_wind10_ms=avail.get("node_wind10_ms"),
        nuclear_must_run_cf=params.nuclear_must_run_cf,
    )
    must_run_mw, conv_max_mw = compute_conventional_bounds_mw(
        times,
        loads_mw,
        params=params,
        hydro_nuclear_bounds=hn_bounds,
    )

    issued = datetime.now(CST)
    history = _history_for(times, issued)
    limit_version, records = transmission.read_constraints(get_settings().data_dir, issued)
    limits = transmission.window(records, [_iso_cst(t) for t in times], as_of=issued)
    sol = solve_dispatch_window(
        analyze_limits=True, constraints=limits, history=history,
        timestamps=times,
        loads_mw=loads_mw,
        wind_avail_mw=avail["wind_avail_mw"],
        solar_cent_avail_mw=avail["solar_cent_avail_mw"],
        solar_dpv_avail_mw=avail["solar_dpv_avail_mw"],
        must_run_mw=must_run_mw,
        conv_max_mw=conv_max_mw,
        dpv_red_share=clusters["dpv_red_share"],
        node_hydro_wetness=hn_bounds["hydro_wetness"],
        hydro_nuclear_bounds=hn_bounds,
        params=params,
    )
    solve_ms = int(round((time.perf_counter() - t_solve_start) * 1000))

    n_nodes = len(GRID_NODES)
    n_corrs = len(GRID_CORRIDORS)
    node_idx = {n.node_id: i for i, n in enumerate(GRID_NODES)}

    # 构造全网 [N, T] MW 数组，方便高速聚合全国 / 8大电网区 / 38节点 / 29现货省
    L = np.zeros((n_nodes, T), dtype=float)
    WA = np.zeros((n_nodes, T), dtype=float)
    SA_C = np.zeros((n_nodes, T), dtype=float)
    SA_D = np.zeros((n_nodes, T), dtype=float)
    SA = np.zeros((n_nodes, T), dtype=float)
    W_ACT = np.zeros((n_nodes, T), dtype=float)
    S_ACT = np.zeros((n_nodes, T), dtype=float)
    DPV_ACT = np.zeros((n_nodes, T), dtype=float)
    W_CURT = np.zeros((n_nodes, T), dtype=float)
    S_CURT = np.zeros((n_nodes, T), dtype=float)
    CONV = np.zeros((n_nodes, T), dtype=float)
    CONV_MAX = np.zeros((n_nodes, T), dtype=float)
    SCHG = np.zeros((n_nodes, T), dtype=float)
    SDIS = np.zeros((n_nodes, T), dtype=float)
    UNSERVED = np.zeros((n_nodes, T), dtype=float)
    HYD_FLOOR = np.zeros((n_nodes, T), dtype=float)
    NUC_FLOOR = np.zeros((n_nodes, T), dtype=float)

    sol_nodes = sol["nodes"]
    sol_corrs = sol["corridors"]

    for i, node in enumerate(GRID_NODES):
        nid = node.node_id
        nr = sol_nodes[nid]
        L[i] = nr["load_mw"]
        WA[i] = nr["wind_avail_mw"]
        SA_C[i] = nr["solar_cent_avail_mw"]
        SA_D[i] = nr["solar_dpv_avail_mw"]
        SA[i] = SA_C[i] + SA_D[i]
        W_ACT[i] = nr["wind_actual_mw"]
        DPV_ACT[i] = nr["solar_dpv_actual_mw"]
        S_ACT[i] = nr["solar_cent_actual_mw"] + DPV_ACT[i]
        W_CURT[i] = nr["wind_curtail_mw"]
        S_CURT[i] = nr["solar_cent_curtail_mw"] + nr["solar_dpv_curtail_mw"]
        CONV[i] = nr["conv_mw"]
        CONV_MAX[i] = conv_max_mw[nid]
        SCHG[i] = nr["storage_chg_mw"]
        SDIS[i] = nr["storage_dis_mw"]
        UNSERVED[i] = nr["unserved_mw"]
        HYD_FLOOR[i] = hn_bounds["hydro_floor_mw"][nid]
        NUC_FLOOR[i] = hn_bounds["nuclear_floor_mw"][nid]

    F = np.zeros((n_corrs, T), dtype=float)
    for c_i, cor in enumerate(GRID_CORRIDORS):
        F[c_i] = sol_corrs[cor.corridor_id]

    RE_AVAIL = WA + SA
    RE_ACT = W_ACT + S_ACT
    RE_CURT = W_CURT + S_CURT

    wind_cap_gw = clusters["wind_cap_gw"]
    solar_cap_gw = {
        nid: clusters["solar_cent_cap_gw"][nid] + clusters["solar_dpv_cap_gw"][nid]
        for nid in wind_cap_gw
    }

    def _build_series_rows(idxs: list[int], *, include_net_export: bool = True) -> list[dict[str, Any]]:
        l_s = np.sum(L[idxs], axis=0) / 1000.0
        wa_s = np.sum(WA[idxs], axis=0) / 1000.0
        wact_s = np.sum(W_ACT[idxs], axis=0) / 1000.0
        wcurt_s = np.sum(W_CURT[idxs], axis=0) / 1000.0
        sa_s = np.sum(SA[idxs], axis=0) / 1000.0
        sact_s = np.sum(S_ACT[idxs], axis=0) / 1000.0
        scurt_s = np.sum(S_CURT[idxs], axis=0) / 1000.0
        dpv_s = np.sum(DPV_ACT[idxs], axis=0) / 1000.0
        ra_s = wa_s + sa_s
        ract_s = wact_s + sact_s
        rcurt_s = wcurt_s + scurt_s
        nl_s = l_s - ract_s
        conv_s = np.sum(CONV[idxs], axis=0) / 1000.0
        unserved_s = np.sum(UNSERVED[idxs], axis=0) / 1000.0
        schg_s = np.sum(SCHG[idxs], axis=0) / 1000.0
        sdis_s = np.sum(SDIS[idxs], axis=0) / 1000.0
        # 区域对外净送出仅累加跨出该节点集合的走廊（避免省内/区内双边抵消误差）
        idx_set = set(idxs)
        ext_s = np.zeros(T, dtype=float)
        if include_net_export:
            for c_i, cor in enumerate(GRID_CORRIDORS):
                u = node_idx[cor.from_node]
                v = node_idx[cor.to_node]
                if (u in idx_set) == (v in idx_set):
                    continue
                fl_gw = F[c_i] / 1000.0
                outward = fl_gw if u in idx_set else -fl_gw
                ext_s += outward - np.minimum(outward, 0) * cor.loss_rate

        rows_out: list[dict[str, Any]] = []
        for t in range(T):
            util = 100.0 if ra_s[t] <= 0.05 else min(100.0, max(0.0, ract_s[t] / ra_s[t] * 100.0))
            row = {
                "time": times[t],
                "load_gw": _r2(l_s[t]),
                "net_load_gw": _r2(nl_s[t]),
                "wind_avail_gw": _r2(wa_s[t]),
                "wind_actual_gw": _r2(wact_s[t]),
                "wind_curtail_gw": _r2(wcurt_s[t]),
                "solar_avail_gw": _r2(sa_s[t]),
                "solar_actual_gw": _r2(sact_s[t]),
                "solar_curtail_gw": _r2(scurt_s[t]),
                "dpv_actual_gw": _r2(dpv_s[t]),
                "re_avail_gw": _r2(ra_s[t]),
                "re_actual_gw": _r2(ract_s[t]),
                "re_curtail_gw": _r2(rcurt_s[t]),
                "conv_gw": _r2(conv_s[t]),
                "unserved_gw": round(float(unserved_s[t]), 4),
                "storage_chg_gw": _r2(schg_s[t]),
                "storage_dis_gw": _r2(sdis_s[t]),
                "util_pct": _r1(util),
            }
            if include_net_export:
                row["net_export_gw"] = _r2(ext_s[t])
            rows_out.append(row)
        return rows_out

    def _summarize_group(idxs: list[int], series_rows: list[dict[str, Any]]) -> dict[str, Any]:
        w_cap = sum(wind_cap_gw[GRID_NODES[i].node_id] for i in idxs)
        s_cap = sum(solar_cap_gw[GRID_NODES[i].node_id] for i in idxs)
        return summarize_rows({"wind_cap_gw": w_cap, "solar_cap_gw": s_cap}, series_rows)

    # 1. 全国总览
    all_idxs = list(range(n_nodes))
    nat_series = _build_series_rows(all_idxs, include_net_export=False)
    nat_summary = _summarize_group(all_idxs, nat_series)

    # 2. 8 大真实电网区域
    regions_out: list[dict[str, Any]] = []
    for reg in GRID_REGION_ORDER:
        reg_idxs = [i for i, n in enumerate(GRID_NODES) if n.grid_region == reg]
        reg_series = _build_series_rows(reg_idxs, include_net_export=True)
        reg_summary = _summarize_group(reg_idxs, reg_series)
        reg_provs = list(dict.fromkeys(GRID_NODES[i].province for i in reg_idxs))
        rmeta = GRID_REGION_META.get(reg) or {}
        regions_out.append(
            {
                "region": reg,
                "operator": rmeta.get("operator", ""),
                "role": rmeta.get("role", ""),
                "node_ids": [GRID_NODES[i].node_id for i in reg_idxs],
                "node_count": len(reg_idxs),
                "provinces": reg_provs,
                **reg_summary,
                "series": reg_series,
            }
        )

    # 3. 38 个调度节点（使用紧凑平行数值数组）
    nodes_out: list[dict[str, Any]] = []
    node_summary_map: dict[str, dict[str, Any]] = {}
    for i, node in enumerate(GRID_NODES):
        nid = node.node_id
        n_series = _build_series_rows([i], include_net_export=True)
        n_summary = _summarize_group([i], n_series)
        node_entry = {
            "node_id": nid,
            "name": node.name,
            "region": node.grid_region,
            "province": node.province,
            "load_lat": node.load_lat,
            "load_lon": node.load_lon,
            "dpv_red_share_pct": _r1(clusters["dpv_red_share"].get(nid, 0.0) * 100.0),
            **n_summary,
            "hourly": {
                "load_gw": [r["load_gw"] for r in n_series],
                "net_load_gw": [r["net_load_gw"] for r in n_series],
                "wind_avail_gw": [r["wind_avail_gw"] for r in n_series],
                "wind_actual_gw": [r["wind_actual_gw"] for r in n_series],
                "solar_avail_gw": [r["solar_avail_gw"] for r in n_series],
                "solar_actual_gw": [r["solar_actual_gw"] for r in n_series],
                "dpv_actual_gw": [r["dpv_actual_gw"] for r in n_series],
                "dpv_avail_gw": np.round(SA_D[i] / 1000.0, 4).tolist(),
                "re_avail_gw": [r["re_avail_gw"] for r in n_series],
                "re_actual_gw": [r["re_actual_gw"] for r in n_series],
                "re_curtail_gw": [r["re_curtail_gw"] for r in n_series],
                "conv_gw": [r["conv_gw"] for r in n_series],
                "unserved_gw": [r["unserved_gw"] for r in n_series],
                "net_export_gw": [r["net_export_gw"] for r in n_series],
                "storage_chg_gw": [r["storage_chg_gw"] for r in n_series],
                "storage_dis_gw": [r["storage_dis_gw"] for r in n_series],
                "util_pct": [r["util_pct"] for r in n_series],
            },
        }
        nodes_out.append(node_entry)
        node_summary_map[nid] = node_entry

    # 4. 逐时潮流与方向负载率
    corridors_out: list[dict[str, Any]] = []
    corridor_map: dict[str, dict[str, Any]] = {}
    for c_i, cor in enumerate(GRID_CORRIDORS):
        fl_gw = F[c_i] / 1000.0
        fwd, rev = transmission.baseline(cor, params)
        u_node = GRID_NODE_BY_ID[cor.from_node]
        v_node = GRID_NODE_BY_ID[cor.to_node]
        c_entry = {
            "corridor_id": cor.corridor_id,
            "name": cor.name,
            "kind": "intra_section" if u_node.province == v_node.province else cor.kind,
            "from_node": cor.from_node,
            "from_name": u_node.name,
            "from_region": u_node.grid_region,
            "to_node": cor.to_node,
            "to_name": v_node.name,
            "to_region": v_node.grid_region,
            "cap_gw": _r2(cor.cap_mw / 1000.0),
            "eff_cap_gw": fwd / 1000,
            "eff_rev_cap_gw": rev / 1000,
            "basis": cor.basis,
            "pending": cor.pending,
            "basis_note": cor.note,
            "source_ids": list(cor.sources),
            "loss_pct": round(cor.loss_rate * 100, 3),
        }
        if ref := history.get(cor.corridor_id):
            c_entry["history"] = {"year": ref.year, "kind": ref.kind, "end": ref.end,
                                  "systems": ref.systems, "url": ref.source}
        if cor.corridor_id in sol.get("impacts", {}):
            c_entry["impact"] = sol["impacts"][cor.corridor_id]
        c_entry["rev_cap_gw"] = cor.rev_cap_mw / 1000
        c_entry["normal_cap_gw"] = transmission.normal_capacity(cor, params)[0] / 1000
        if cor.corridor_id in limits:
            c_entry["operations"] = [
                {"index": i, "published_at": r.published.isoformat(),
                 "forward_samples": r.forward_samples, "reverse_samples": r.reverse_samples,
                 "forward_gw": r.forward / 1000 if r.forward is not None else None,
                 "reverse_gw": r.reverse / 1000 if r.reverse is not None else None,
                 "plan_gw": r.plan / 1000 if r.plan is not None else None}
                for i, r in sorted(limits[cor.corridor_id].items())
            ]
        c_entry = corridor_metrics(c_entry, fl_gw, times)
        corridors_out.append(c_entry)
        corridor_map[cor.corridor_id] = c_entry

    corridors_out.sort(key=lambda c: (-(c["peak_loading_pct"] or 0), -abs(c["net_gwh"])))

    # 5. 自动生成动态弃电与断面拥堵预警（Top 12）
    alerts = dispatch_alerts(nodes_out, corridors_out, T)

    # 6. 29 省现货电价联动信号（供 PricePage 三轨联动与明日风险雷达直接消费）
    today_str = times[0][:10]
    tomorrow_str = (datetime.fromisoformat(today_str).date() + timedelta(days=1)).isoformat()
    spot_signals: dict[str, dict[str, Any]] = {}
    for area_code, (area_name, nids) in SPOT_AREA_TO_NODES.items():
        idxs = [node_idx[nid] for nid in nids if nid in node_idx]
        if not idxs:
            continue
        area_series = _build_series_rows(idxs, include_net_export=True)
        area_conv_gw = np.sum(CONV[idxs], axis=0) / 1000.0
        area_cmax_gw = np.sum(CONV_MAX[idxs], axis=0) / 1000.0
        area_hyd_fl_gw = np.sum(HYD_FLOOR[idxs], axis=0) / 1000.0
        area_nuc_fl_gw = np.sum(NUC_FLOOR[idxs], axis=0) / 1000.0
        area_stress = compute_price_stress_index(
            [r["load_gw"] for r in area_series],
            [r["net_load_gw"] for r in area_series],
            [r["re_curtail_gw"] for r in area_series],
            conv_gw=area_conv_gw,
            conv_max_gw=area_cmax_gw,
        )
        by_date: dict[str, list[dict[str, Any]]] = {}
        for ti, row in enumerate(area_series):
            d_str = row["time"][:10]
            hr = int(row["time"][11:13])
            hyd_gw = _r2(area_hyd_fl_gw[ti])
            nuc_gw = _r2(area_nuc_fl_gw[ti])
            bid_gw = _r2(
                row["load_gw"]
                + row["net_export_gw"]
                - row["wind_actual_gw"]
                - row["solar_actual_gw"]
                - hyd_gw
                - nuc_gw
            )
            by_date.setdefault(d_str, []).append(
                {
                    "hour": hr,
                    "time": f"{hr:02d}:00",
                    "load_gw": row["load_gw"],
                    "net_load_gw": row["net_load_gw"],
                    "wind_actual_gw": row["wind_actual_gw"],
                    "solar_actual_gw": row["solar_actual_gw"],
                    "re_avail_gw": row["re_avail_gw"],
                    "re_actual_gw": row["re_actual_gw"],
                    "re_curtail_gw": row["re_curtail_gw"],
                    "net_export_gw": row["net_export_gw"],
                    "hydro_floor_gw": hyd_gw,
                    "nuclear_floor_gw": nuc_gw,
                    "bidding_space_gw": bid_gw,
                    "storage_net_gw": _r2(row["storage_dis_gw"] - row["storage_chg_gw"]),
                    "util_pct": row["util_pct"],
                    "price_stress": round(float(area_stress[ti]), 4),
                }
            )
        target_rows = by_date.get(tomorrow_str) or by_date.get(today_str) or area_series[:24]
        t_curt_gwh = sum(r["re_curtail_gw"] for r in target_rows)
        t_avail_gwh = sum(r["re_avail_gw"] for r in target_rows)
        t_act_gwh = sum(r["re_actual_gw"] for r in target_rows)
        t_util = 100.0 if t_avail_gwh <= 0.05 else min(100.0, t_act_gwh / t_avail_gwh * 100.0)
        t_curt_h = sum(1 for r in target_rows if r["re_curtail_gw"] >= 0.06)
        t_nls = [r["net_load_gw"] for r in target_rows]
        t_nl_min = min(t_nls) if t_nls else 0.0
        t_nl_max = max(t_nls) if t_nls else 0.0
        # 晚峰（15:00-22:00）最大净负荷爬坡（扣除午间低谷至傍晚高点总拉升）与主推晚峰时刻
        mid_nl = min((r["net_load_gw"] for r in target_rows if 10 <= r.get("hour", 0) <= 15), default=t_nl_min)
        eve_nl = max((r["net_load_gw"] for r in target_rows if 16 <= r.get("hour", 0) <= 22), default=t_nl_max)
        t_nl_ramp = max(0.0, eve_nl - mid_nl)
        eve_rows = [r for r in target_rows if 15 <= r.get("hour", 0) <= 23 and r.get("price_stress") is not None]
        pk_stress_hr = (
            int(max(eve_rows, key=lambda r: float(r["price_stress"]))["hour"])
            if eve_rows
            else None
        )
        t_net_exp = sum(r["net_export_gw"] for r in target_rows)
        cap_sum = sum(wind_cap_gw[nid] + solar_cap_gw[nid] for nid in nids)
        pk_curt = max((r["re_curtail_gw"] for r in target_rows), default=0.0)
        # 风光渗透率峰值 (RE_avail / Load) 与 38 节点 LP 拥堵压力指数（27 省实盘深谷 ROC-AUC 中位数 ~0.90）
        pen_vals = [
            (r["re_avail_gw"] / max(r["load_gw"], 0.1)) * 100.0
            for r in target_rows
        ]
        re_pen_peak = max(pen_vals) if pen_vals else 0.0
        stress_vals = [
            (r["re_curtail_gw"] / max(r["load_gw"], 0.1)) * 3.0 - (r["net_load_gw"] / max(r["load_gw"], 0.1))
            for r in target_rows
        ]
        valley_stress_max = max(stress_vals) if stress_vals else -1.0
        c_risk = risk_from_util(t_util, pk_curt, cap_sum)
        # 省内断面提示（如甘肃河西/新疆基地/苏北/粤东西）
        sub_notes = []
        if len(nids) > 1:
            for nid in nids:
                ns = node_summary_map[nid]
                if ns["re_util_pct"] < 97.5:
                    sub_notes.append(f"{ns['name']}利用率 {ns['re_util_pct']:.1f}%")
        spot_signals[area_code] = {
            "area_code": area_code,
            "name": area_name,
            "region": GRID_NODE_BY_ID[nids[0]].grid_region,
            "node_ids": list(nids),
            "target_date": tomorrow_str if tomorrow_str in by_date else (today_str if today_str in by_date else times[0][:10]),
            "curtail_gwh": _r1(t_curt_gwh),
            "curtail_hours": t_curt_h,
            "peak_curtail_gw": _r2(pk_curt),
            "re_util_pct": _r1(t_util),
            "re_penetration_peak_pct": _r1(re_pen_peak),
            "valley_stress_max": round(valley_stress_max, 3),
            "peak_stress_hour": pk_stress_hr,
            "net_load_min_gw": _r2(t_nl_min),
            "net_load_max_gw": _r2(t_nl_max),
            "evening_net_load_ramp_gw": _r2(t_nl_ramp),
            "net_export_gwh": _r1(t_net_exp),
            "curtail_risk": c_risk,
            "bottleneck_note": "；".join(sub_notes),
            "by_date": by_date,
        }

    # 省内瓶颈断面成对汇总
    intra_pairs_out: list[dict[str, Any]] = []
    for p in INTRA_BOTTLENECK_PAIRS:
        s_node = node_summary_map.get(p["send_node"])
        r_node = node_summary_map.get(p["recv_node"])
        c_item = corridor_map.get(p["corridor_id"])
        if s_node and r_node and c_item:
            intra_pairs_out.append(
                {
                    "province": p["province"],
                    "label": p["label"],
                    "send_node_id": s_node["node_id"],
                    "send_name": s_node["name"],
                    "send_util_pct": s_node["re_util_pct"],
                    "send_curtail_gwh": s_node["re_curtail_gwh"],
                    "recv_node_id": r_node["node_id"],
                    "recv_name": r_node["name"],
                    "recv_util_pct": r_node["re_util_pct"],
                    "recv_curtail_gwh": r_node["re_curtail_gwh"],
                    "corridor_id": c_item["corridor_id"],
                    "corridor_name": c_item["name"],
                    "corridor_net_gwh": c_item["net_gwh"],
                    "corridor_peak_loading_pct": c_item["peak_loading_pct"],
                    "corridor_congested_hours": c_item["congested_hours"],
                }
            )

    return {
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "engine_version": _ENGINE_VERSION,
        "limit_version": CORRIDOR_VERSION + "/" + limit_version + "/" + corridor_history.version(history),
        "corridor_sources": CORRIDOR_SOURCES,
        "load_model": "apparent_temp_sunset_lon_sector_v4",
        "hours": T,
        "model": model_used,
        "model_requested": model_requested,
        "catalog_version": clusters.get("catalog_version"),
        "catalog_quality": clusters.get("catalog_quality", {}),
        "capacity_alignment": clusters.get("capacity_alignment"),
        "station_count": station_count,
        "county_count": county_count,
        "grid_point_count": len(clusters["unique_points"]),
        "base_grid_point_count": clusters.get("base_point_count", len(clusters["unique_points"])),
        "weather_quality": weather.get("quality", {}),
        "direction_resolves": sol.get("direction_resolves", 0),
        "dispatch_diagnostics": sol.get("diagnostics", {}),
        "region_count": len(regions_out),
        "node_count": len(nodes_out),
        "corridor_count": len(corridors_out),
        "fetch_ms": fetch_ms,
        "solve_ms": solve_ms,
        "times": times,
        "national": {
            "summary": nat_summary,
            "series": nat_series,
        },
        "regions": regions_out,
        "nodes": nodes_out,
        "province_net_gw": province_exchange(nodes_out, corridors_out, T),
        "corridors": corridors_out,
        "intra_bottlenecks": intra_pairs_out,
        "alerts": alerts,
        "spot_signals": spot_signals,
        "hydro_nuclear": summarize_hydro_nuclear_status(hydrology, today_str, watershed_fusion=watershed_fusion),
    }


def _disk_cache_path(hours: int, model: str) -> Path:
    return get_settings().data_dir / f"grid_dispatch_{hours}h_{model}.json"


def _save_disk_cache(hours: int, model: str, payload: dict[str, Any]) -> None:
    try:
        path = _disk_cache_path(hours, model)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {"saved_at": time.time(), "engine_version": _ENGINE_VERSION,
                 "extra_points": get_settings().grid_extra_weather_points, "payload": payload},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


def _source_age(payload: dict[str, Any]) -> float:
    """按真实生成时刻计算年龄，不因进程重启、读取磁盘或二次融合而刷新。"""
    try:
        issued = datetime.fromisoformat(_iso_cst(payload["generated_at"]))
    except (KeyError, ValueError, TypeError):
        return math.inf
    age = time.time() - issued.timestamp()
    return max(0.0, age) if age >= -60.0 else math.inf


def _history_for(times: list[str], issued: datetime):
    first = datetime.fromisoformat(_iso_cst(times[0])).date() if times else issued.date()
    return corridor_history.live(get_settings().data_dir, min(first, issued.date()))


def _current_limits(payload: dict[str, Any]) -> bool:
    now = datetime.now(CST)
    version, _ = transmission.read_constraints(get_settings().data_dir, now)
    history = _history_for(payload.get("times") or [], now)
    return payload.get("limit_version") == CORRIDOR_VERSION + "/" + version + "/" + corridor_history.version(history)


def _load_disk_cache(hours: int, model: str) -> dict[str, Any] | None:
    path = _disk_cache_path(hours, model)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("engine_version") != _ENGINE_VERSION:
            return None
        if raw.get("extra_points") != get_settings().grid_extra_weather_points:
            return None
        saved = float(raw.get("saved_at") or 0.0)
        if saved < _INVALIDATED_AT or time.time() - saved > _DISPATCH_DISK_MAX_AGE:
            return None
        payload = raw.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("national"), dict):
            return None
        if not _current_limits(payload) or _source_age(payload) >= _DISPATCH_DISK_MAX_AGE:
            return None
        # 重启后尚未建聚类时，也必须检查磁盘快照与本地最新台账是否一致；
        # web 进程仅校验轻量台账版本戳，不构建常驻聚类对象以降低匿名内存占用。
        if not _CLUSTER_CACHE["stamp"]:
            if _should_run_background_refresh():
                _get_live_clusters()
            else:
                _CLUSTER_CACHE["stamp"] = load_grid_catalog()[2]
        elif not _should_run_background_refresh() and payload.get("catalog_version") != _CLUSTER_CACHE["stamp"]:
            _CLUSTER_CACHE["stamp"] = load_grid_catalog()[2]
        if not _CLUSTER_CACHE["stamp"] or payload.get("catalog_version") != _CLUSTER_CACHE["stamp"]:
            return None
        return payload
    except (OSError, ValueError, TypeError):
        return None
    return None


async def _safe_fetch_watershed_meteo(model: str) -> dict[str, Any] | None:
    try:
        return await fetch_live_basin_meteorology(model)
    except Exception as exc:
        log.warning("watershed meteorology skipped: %s", exc)
        return None


async def _compute_grid_dispatch(hours: int, model: str) -> dict[str, Any]:
    epoch = _INVALIDATED_AT
    clusters, st_cnt, ct_cnt = await asyncio.to_thread(_get_live_clusters)
    t0 = time.perf_counter()
    (used_model, weather), hydrology, watershed_meteo = await asyncio.gather(
        _fetch_live_grid_weather(clusters["unique_points"], model, hours),
        fetch_live_basin_hydrology(),
        _safe_fetch_watershed_meteo(model),
    )
    fetch_ms = int(round((time.perf_counter() - t0) * 1000))
    payload = await asyncio.to_thread(
        _solve_and_format_dispatch,
        clusters,
        weather,
        hours=hours,
        model_used=used_model,
        model_requested=model,
        station_count=st_cnt,
        county_count=ct_cnt,
        fetch_ms=fetch_ms,
        hydrology=hydrology,
        watershed_meteo=watershed_meteo,
    )
    if not _current_limits(payload) or epoch != _INVALIDATED_AT or clusters.get("catalog_version") != _CLUSTER_CACHE["stamp"]:
        raise RuntimeError("推演期间台账已更新，请重新加载")
    key = (hours, model)
    _DISPATCH_CACHE[key] = (time.monotonic(), payload)
    await asyncio.to_thread(_save_disk_cache, hours, model, payload)
    _DISPATCH_DISK_MTIME[key] = _disk_cache_mtime(hours, model)
    _ENSEMBLE_CACHE.pop(hours, None)
    try:
        from . import price_forecast, verification

        archive = await asyncio.to_thread(
            price_forecast.attach_price_forecasts_to_dispatch,
            payload,
            data_dir=get_settings().data_dir,
        )
        await asyncio.to_thread(verification.archive_dispatch_payload, archive, data_dir=get_settings().data_dir)
    except Exception as exc:
        log.warning("次日调度归档失败，%s", exc)
    return payload


def _disk_cache_mtime(hours: int, model: str) -> int | None:
    try:
        return _disk_cache_path(hours, model).stat().st_mtime_ns
    except OSError:
        return None


def _should_run_background_refresh() -> bool:
    """web 角色由独立 worker 容器定时刷新落盘，避免在 Web 容器内重复抓取抢占请求 CPU。"""
    from ..runtime import normalized_role

    return normalized_role(get_settings().role) != "web"


def _ensemble_cache_key(
    hours: int,
    payloads: dict[str, dict[str, Any]],
    data_dir: Path,
) -> tuple[Any, ...]:
    from . import verification

    members = tuple(
        (
            m,
            p.get("generated_at"),
            p.get("engine_version"),
            p.get("limit_version"),
            p.get("catalog_version"),
        )
        for m, p in sorted(payloads.items())
    )
    return (
        hours,
        members,
        datetime.now(CST).date().isoformat(),
        verification.db_stamp(data_dir),
        _ENGINE_VERSION,
    )


def _blend_or_cached_ensemble(hours: int, payloads: dict[str, dict[str, Any]]) -> dict[str, Any]:
    from . import price_forecast, verification

    data_dir = get_settings().data_dir
    key = _ensemble_cache_key(hours, payloads, data_dir)
    hit = _ENSEMBLE_CACHE.get(hours)
    if hit is not None and hit[0] == key:
        return hit[1]
    w_info = verification.compute_ensemble_weights(
        lookback_days=14,
        engine_version=_ENGINE_VERSION,
        data_dir=data_dir,
    )
    blended = price_forecast.blend_dispatch_payloads(payloads, w_info)
    final_key = _ensemble_cache_key(hours, payloads, data_dir)
    _ENSEMBLE_CACHE[hours] = (final_key, blended)
    return blended


def _start_refresh(hours: int, model: str) -> asyncio.Task[dict[str, Any]]:
    key = (hours, model)
    existing = _DISPATCH_INFLIGHT.get(key)
    if existing is not None and not existing.done():
        return existing
    task = asyncio.create_task(_compute_grid_dispatch(hours, model))
    _DISPATCH_INFLIGHT[key] = task

    def _done(_t: asyncio.Task[dict[str, Any]]) -> None:
        if _DISPATCH_INFLIGHT.get(key) is _t:
            _DISPATCH_INFLIGHT.pop(key, None)

    task.add_done_callback(_done)
    return task


def cached_grid_dispatch(hours: int = 72, model: str = "ifs") -> dict[str, Any] | None:
    """毫秒级读取内存/磁盘已缓存的 72h 联合调度结果（不触发上游请求），供价格雷达等模块快速关联。"""
    if model == "ensemble":
        base_payloads = {
            m: p
            for m in ("ifs", "gfs", "aifs", "grapes")
            if (p := cached_grid_dispatch(hours, m)) is not None
        }
        if not base_payloads:
            return None
        return _blend_or_cached_ensemble(hours, base_payloads)
    key = (hours, model)
    disk_mtime = _disk_cache_mtime(hours, model)
    tried_disk = False
    if disk_mtime is not None and disk_mtime != _DISPATCH_DISK_MTIME.get(key):
        tried_disk = True
        disk = _load_disk_cache(hours, model)
        _DISPATCH_DISK_MTIME[key] = disk_mtime
        if disk:
            _DISPATCH_CACHE[key] = (time.monotonic() - _source_age(disk), disk)
            _ENSEMBLE_CACHE.pop(hours, None)
            return disk
    entry = _DISPATCH_CACHE.get(key)
    if entry and (time.monotonic() - entry[0]) < _DISPATCH_DISK_MAX_AGE and _source_age(entry[1]) < _DISPATCH_DISK_MAX_AGE:
        if _current_limits(entry[1]) and (not _CLUSTER_CACHE["stamp"] or entry[1].get("catalog_version") == _CLUSTER_CACHE["stamp"]):
            return entry[1]
    if not tried_disk:
        disk = _load_disk_cache(hours, model)
        _DISPATCH_DISK_MTIME[key] = disk_mtime
        if disk:
            _DISPATCH_CACHE[key] = (time.monotonic() - _source_age(disk), disk)
            return disk
    return None


async def grid_dispatch_ensemble(hours: int = 72, *, trigger_missing: bool = True) -> dict[str, Any]:
    """融合已就绪的 IFS / GFS / AIFS / GRAPES 四模式联合调度，按近 14 日因果权重输出集成预报与分歧度。"""
    hours = max(24, min(int(hours), 72))
    base_models = ("ifs", "gfs", "aifs", "grapes")

    def collect_cached() -> dict[str, dict[str, Any]]:
        return {m: p for m in base_models if (p := cached_grid_dispatch(hours, m)) is not None}

    payloads = await asyncio.to_thread(collect_cached)

    if not payloads:
        payloads["ifs"] = await grid_dispatch_forecast(hours=hours, model="ifs")

    if trigger_missing and _should_run_background_refresh():
        for m in base_models:
            # 与后台预热周期一致。命中磁盘的过期模式也要触发更新。
            refresh_after = _DISPATCH_SOFT_TTL if m == "ifs" else _DISPATCH_SOFT_TTL * 8
            if m not in payloads or _source_age(payloads[m]) >= refresh_after:
                try:
                    bg = _start_refresh(hours, m)
                    bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
                except RuntimeError:
                    pass

    return await asyncio.to_thread(_blend_or_cached_ensemble, hours, payloads)


async def grid_dispatch_forecast(hours: int = 72, model: str = "ifs") -> dict[str, Any]:
    """获取未来 24–72 小时全国 8 大电网区 / 38 节点 / 72 通道动态消纳预报（支持四模式动态融合 ensemble）。"""
    hours = max(24, min(int(hours), 72))
    model_norm = str(model or "ifs").lower().strip()
    if model_norm == "ensemble":
        return await grid_dispatch_ensemble(hours=hours)
    model = model_norm if model_norm in site_forecast.MODEL_PARAMS else "ifs"
    key = (hours, model)
    allow_bg_refresh = _should_run_background_refresh()

    # 若 worker 已向磁盘写入更新的调度快照，优先重载磁盘，确保 web 端与 worker 保持同步
    disk_mtime = _disk_cache_mtime(hours, model)
    if disk_mtime is not None and disk_mtime != _DISPATCH_DISK_MTIME.get(key):
        disk_fresh = await asyncio.to_thread(_load_disk_cache, hours, model)
        _DISPATCH_DISK_MTIME[key] = disk_mtime
        if disk_fresh:
            _DISPATCH_CACHE[key] = (time.monotonic() - _source_age(disk_fresh), disk_fresh)
            _ENSEMBLE_CACHE.pop(hours, None)
            if _source_age(disk_fresh) >= _DISPATCH_SOFT_TTL and allow_bg_refresh:
                bg = _start_refresh(hours, model)
                bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            return disk_fresh

    cached = _DISPATCH_CACHE.get(key)
    if cached and _current_limits(cached[1]) and (not _CLUSTER_CACHE["stamp"] or cached[1].get("catalog_version") == _CLUSTER_CACHE["stamp"]):
        age = max(time.monotonic() - cached[0], _source_age(cached[1]))
        if age < _DISPATCH_SOFT_TTL:
            return cached[1]
        max_serve_age = _DISPATCH_HARD_TTL if allow_bg_refresh else _DISPATCH_DISK_MAX_AGE
        if age < max_serve_age:
            if allow_bg_refresh:
                bg = _start_refresh(hours, model)
                bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            return cached[1]

    disk = await asyncio.to_thread(_load_disk_cache, hours, model)
    _DISPATCH_DISK_MTIME[key] = disk_mtime
    if disk:
        _DISPATCH_CACHE[key] = (time.monotonic() - _source_age(disk), disk)
        if _source_age(disk) >= _DISPATCH_SOFT_TTL and allow_bg_refresh:
            bg = _start_refresh(hours, model)
            bg.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return disk

    task = _start_refresh(hours, model)
    return await asyncio.shield(task)


async def grid_dispatch_loop() -> None:
    """服务启动后静默预热默认 72h IFS 全国动态消纳调度，每 15 分钟刷新 IFS，并每 2 小时同步归档四模式 + 融合 D+1 复盘打榜。"""
    from . import price_forecast, verification

    await asyncio.sleep(6.0)
    tick = 0
    while True:
        try:
            await _start_refresh(72, "ifs")
            # 启动首轮及每 2 小时（8 轮）同步静默预热其余 3 套 NWP 模式并结算最新已出清的实盘现货电价
            if tick % 8 == 0:
                for extra_model in ("gfs", "aifs", "grapes"):
                    try:
                        await _start_refresh(72, extra_model)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log.warning("grid_dispatch_loop %s archive skipped: %s", extra_model, exc)
            # 融合最新四模式缓存并归档 ensemble D+1 定量电价快照
            try:
                ens_payload = await grid_dispatch_ensemble(hours=72, trigger_missing=False)
                ens_archive = await asyncio.to_thread(
                    price_forecast.attach_price_forecasts_to_dispatch,
                    ens_payload,
                    data_dir=get_settings().data_dir,
                )
                await asyncio.to_thread(
                    verification.archive_dispatch_payload,
                    ens_archive,
                    data_dir=get_settings().data_dir,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("grid_dispatch_loop ensemble archive skipped: %s", exc)
            await asyncio.to_thread(verification.evaluate_pending_dates)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("grid_dispatch_loop warmup skipped: %s", exc)
        from ..runtime import trim_process_memory

        trim_process_memory()
        tick += 1
        await asyncio.sleep(_DISPATCH_SOFT_TTL)
