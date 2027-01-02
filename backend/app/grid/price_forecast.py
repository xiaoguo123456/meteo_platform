"""多模式融合、日前电价预测与储能情景测算。

只使用交易日之前的历史完整日。配对样本不足时采用分时基准和供需修正，
足够时使用逐交易区的岭回归。区间使用滚动残差和气象模式分歧度估计。
"""

from __future__ import annotations

import copy
import math
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..price import arbitrage as price_arb
from ..price import store as price_store
from ..vpp import forecast as vpp_forecast
from ..vpp import optimize as vpp_optimize
from .dispatch import compute_price_stress_index
from . import bottlenecks
from .metrics import boundary_exchange, complete_physical_day, corridor_metrics, dispatch_alerts, province_exchange, risk_from_util, summarize_rows
from . import verification

CST = timezone(timedelta(hours=8))

_BASE_MODELS: tuple[str, ...] = ("ifs", "gfs", "aifs", "grapes")
_WEEKDAY_CN: tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_HIST_HOURLY_CACHE: dict[str, Any] = {"stamp": None, "data": None}
_HIST_RT_CACHE: dict[str, Any] = {"stamp": None, "data": None}
_FORECAST_CACHE: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
_FORECAST_CACHE_MAX = 8
_FORECAST_CACHE_TTL = 1800.0


def _r1(v: float) -> float:
    return round(float(v), 1)


def _r2(v: float) -> float:
    return round(float(v), 2)


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _divergence_level(div_pct: float, max_nl_spread_gw: float) -> str:
    """结合四模式极差相对均值负荷占比与绝对 GW 分歧，避免大省正常 7%–10% 波动被误标为高分歧。"""
    if div_pct >= 45.0 or (div_pct >= 32.0 and max_nl_spread_gw >= 14.0):
        return "high"
    if div_pct >= 20.0 or (div_pct >= 15.0 and max_nl_spread_gw >= 10.0):
        return "medium"
    return "low"


# ── 1. 四模式动态最优融合（Ensemble Dispatch） ─────────────────────────────────────


def blend_dispatch_payloads(
    payloads_by_model: dict[str, dict[str, Any]],
    weight_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按有效时刻融合 1–4 套单模式调度场景，附带逐小时来源、权重与分歧度。"""
    # 多个请求可能回退到同一模式。按真实来源去重，优先保留原生请求。
    actual: dict[str, dict[str, Any]] = {}
    for requested, payload in payloads_by_model.items():
        if not isinstance(payload, dict) or not payload.get("times"):
            continue
        source = str(payload.get("model") or requested).lower()
        if source in _BASE_MODELS and (requested == source or source not in actual):
            actual[source] = payload
    payloads_by_model = actual
    avail = [m for m in _BASE_MODELS if m in actual]
    if not avail:
        raise ValueError("无可用于融合的单模式调度预报载荷")

    raw_weights = dict((weight_info or {}).get("weights") or verification._PRIOR_MODEL_WEIGHTS)
    w_avail = {m: max(0.05, float(raw_weights.get(m, 0.25))) for m in avail}
    w_sum = sum(w_avail.values()) or 1.0
    weights = {m: w_avail[m] / w_sum for m in avail}

    # 以最新有效时段为时间轴。各小时对实际有值的模型重新归一化。
    anchor_model = max(avail, key=lambda m: (actual[m]["times"][0], m == "ifs", weights[m]))
    anchor = payloads_by_model[anchor_model]
    # 热更新期间不跨引擎或台账版本混合，也不把未标明版本的数据并入新批次。
    avail = [
        m for m in avail
        if all(actual[m].get(key) == anchor.get(key) for key in ("catalog_version", "engine_version", "limit_version"))
    ]
    weights = {m: w_avail[m] / sum(w_avail[k] for k in avail) for m in avail}
    times: list[str] = list(anchor.get("times") or [])
    T = len(times)
    if T == 0:
        raise ValueError("基准调度载荷时间轴为空")

    # 逐模式建立时间戳对齐索引（跨模式若起始时刻差 1h 仍能精准对齐同一北京时间小时）
    time_maps: dict[str, dict[str, int]] = {}
    for m in avail:
        m_times = payloads_by_model[m].get("times") or []
        time_maps[m] = {ts: idx for idx, ts in enumerate(m_times)}

    timeline = {ts[:13] for ts in times}
    source_times = {m: actual[m].get("generated_at") for m in avail if actual[m].get("generated_at")}
    hourly_weights = []
    for ts in times:
        active = [m for m in avail if ts in time_maps[m]]
        total = sum(weights[m] for m in active)
        hourly_weights.append({m: round(weights[m] / total, 6) for m in active})

    def _blend_series_field(series_by_m: dict[str, list[dict[str, Any]]], key: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """返回 (weighted_mean[T], spread_max_min[T], weighted_std[T])。"""
        mean_arr = np.zeros(T, dtype=float)
        spread_arr = np.zeros(T, dtype=float)
        std_arr = np.zeros(T, dtype=float)
        for t, ts in enumerate(times):
            vals: list[float] = []
            ws: list[float] = []
            for m in avail:
                idx = time_maps[m].get(ts)
                s_list = series_by_m.get(m)
                if idx is None or not s_list or idx >= len(s_list):
                    continue
                v = s_list[idx].get(key)
                if v is None:
                    continue
                vals.append(float(v))
                ws.append(weights[m])
            if not vals:
                continue
            w_arr = np.array(ws, dtype=float)
            w_arr /= np.sum(w_arr)
            v_arr = np.array(vals, dtype=float)
            mu = float(np.dot(w_arr, v_arr))
            mean_arr[t] = mu
            if len(vals) >= 2:
                spread_arr[t] = float(np.max(v_arr) - np.min(v_arr))
                std_arr[t] = float(np.sqrt(np.dot(w_arr, (v_arr - mu) ** 2)))
        return mean_arr, spread_arr, std_arr

    def _blend_series_rows(series_by_m: dict[str, list[dict[str, Any]]], include_net_export: bool, include_spread: bool = False) -> list[dict[str, Any]]:
        fields = [
            "load_gw",
            "net_load_gw",
            "wind_avail_gw",
            "wind_actual_gw",
            "wind_curtail_gw",
            "solar_avail_gw",
            "solar_actual_gw",
            "solar_curtail_gw",
            "dpv_actual_gw",
            "re_avail_gw",
            "re_actual_gw",
            "re_curtail_gw",
            "conv_gw",
            "unserved_gw",
            "storage_chg_gw",
            "storage_dis_gw",
        ]
        if include_net_export:
            fields.append("net_export_gw")
        blended: dict[str, np.ndarray] = {}
        spreads: dict[str, np.ndarray] = {}
        for f in fields:
            mu, sp, _ = _blend_series_field(series_by_m, f)
            blended[f] = mu
            if include_spread and f in ("re_avail_gw", "net_load_gw"):
                spreads[f] = sp
        # 功率守恒微调：确保 actual + curtail == avail，net_load == load - actual，负值表示风光出力超过本地负荷
        blended["re_avail_gw"] = blended["wind_avail_gw"] + blended["solar_avail_gw"]
        blended["re_actual_gw"] = np.minimum(blended["re_avail_gw"], blended["wind_actual_gw"] + blended["solar_actual_gw"])
        blended["re_curtail_gw"] = np.maximum(0.0, blended["re_avail_gw"] - blended["re_actual_gw"])
        blended["net_load_gw"] = blended["load_gw"] - blended["re_actual_gw"]

        rows_out: list[dict[str, Any]] = []
        for t in range(T):
            ra = blended["re_avail_gw"][t]
            ract = blended["re_actual_gw"][t]
            util = 100.0 if ra <= 0.05 else min(100.0, max(0.0, ract / ra * 100.0))
            row: dict[str, Any] = {
                "time": times[t],
                "load_gw": _r2(blended["load_gw"][t]),
                "net_load_gw": _r2(blended["net_load_gw"][t]),
                "wind_avail_gw": _r2(blended["wind_avail_gw"][t]),
                "wind_actual_gw": _r2(blended["wind_actual_gw"][t]),
                "wind_curtail_gw": _r2(blended["wind_curtail_gw"][t]),
                "solar_avail_gw": _r2(blended["solar_avail_gw"][t]),
                "solar_actual_gw": _r2(blended["solar_actual_gw"][t]),
                "solar_curtail_gw": _r2(blended["solar_curtail_gw"][t]),
                "dpv_actual_gw": _r2(blended["dpv_actual_gw"][t]),
                "re_avail_gw": _r2(ra),
                "re_actual_gw": _r2(ract),
                "re_curtail_gw": _r2(blended["re_curtail_gw"][t]),
                "conv_gw": _r2(blended["conv_gw"][t]),
                "unserved_gw": round(float(blended["unserved_gw"][t]), 4),
                "storage_chg_gw": _r2(blended["storage_chg_gw"][t]),
                "storage_dis_gw": _r2(blended["storage_dis_gw"][t]),
                "util_pct": _r1(util),
            }
            if include_net_export:
                row["net_export_gw"] = _r2(blended["net_export_gw"][t])
            if include_spread:
                row["re_spread_gw"] = _r2(spreads["re_avail_gw"][t])
                row["net_load_spread_gw"] = _r2(spreads["net_load_gw"][t])
            rows_out.append(row)
        return rows_out

    # 1. 全国
    nat_series_by_m = {m: (payloads_by_model[m].get("national") or {}).get("series") or [] for m in avail}
    nat_series = _blend_series_rows(nat_series_by_m, include_net_export=False, include_spread=True)
    nat_summary = summarize_rows((anchor.get("national") or {}).get("summary") or {}, nat_series)
    nat_summary["max_re_spread_gw"] = _r2(max((r.get("re_spread_gw", 0.0) for r in nat_series), default=0.0))
    nat_summary["max_net_load_spread_gw"] = _r2(max((r.get("net_load_spread_gw", 0.0) for r in nat_series), default=0.0))

    # 2. 8 大区域
    regions_out: list[dict[str, Any]] = []
    reg_maps = {
        m: {r["region"]: r for r in (payloads_by_model[m].get("regions") or [])}
        for m in avail
    }
    for base_reg in anchor.get("regions") or []:
        r_name = base_reg["region"]
        r_series_by_m = {m: (reg_maps[m].get(r_name) or {}).get("series") or [] for m in avail}
        r_series = _blend_series_rows(r_series_by_m, include_net_export=True, include_spread=True)
        r_summary = summarize_rows(base_reg, r_series)
        regions_out.append(
            {
                "region": r_name,
                "operator": base_reg.get("operator", ""),
                "role": base_reg.get("role", ""),
                "node_ids": list(base_reg.get("node_ids") or []),
                "node_count": int(base_reg.get("node_count") or 0),
                "provinces": list(base_reg.get("provinces") or []),
                **r_summary,
                "series": r_series,
            }
        )

    # 3. 38 节点
    node_maps = {
        m: {n["node_id"]: n for n in (payloads_by_model[m].get("nodes") or [])}
        for m in avail
    }
    nodes_out: list[dict[str, Any]] = []
    node_summary_map: dict[str, dict[str, Any]] = {}
    hourly_keys = (
        "load_gw",
        "net_load_gw",
        "wind_avail_gw",
        "wind_actual_gw",
        "solar_avail_gw",
        "solar_actual_gw",
        "dpv_actual_gw",
        "re_avail_gw",
        "re_actual_gw",
        "re_curtail_gw",
        "conv_gw",
        "unserved_gw",
        "net_export_gw",
        "storage_chg_gw",
        "storage_dis_gw",
    )
    has_dpv_avail = all(n.get("hourly", {}).get("dpv_avail_gw") for m in avail for n in actual[m]["nodes"])
    if has_dpv_avail:
        hourly_keys = (*hourly_keys, "dpv_avail_gw")
    for base_node in anchor.get("nodes") or []:
        nid = base_node["node_id"]
        blended_h: dict[str, np.ndarray] = {k: np.zeros(T, dtype=float) for k in hourly_keys}
        for t, ts in enumerate(times):
            for k in hourly_keys:
                num = 0.0
                den = 0.0
                for m in avail:
                    idx = time_maps[m].get(ts)
                    nd = node_maps[m].get(nid)
                    arr = (nd.get("hourly") or {}).get(k) if nd else None
                    if idx is None or not arr or idx >= len(arr):
                        continue
                    num += weights[m] * float(arr[idx])
                    den += weights[m]
                blended_h[k][t] = num / den if den > 0 else 0.0
        blended_h["re_avail_gw"] = blended_h["wind_avail_gw"] + blended_h["solar_avail_gw"]
        blended_h["re_actual_gw"] = np.minimum(blended_h["re_avail_gw"], blended_h["wind_actual_gw"] + blended_h["solar_actual_gw"])
        blended_h["re_curtail_gw"] = np.maximum(0.0, blended_h["re_avail_gw"] - blended_h["re_actual_gw"])
        blended_h["net_load_gw"] = blended_h["load_gw"] - blended_h["re_actual_gw"]

        n_series = [
            {
                "time": times[t],
                "load_gw": _r2(blended_h["load_gw"][t]),
                "net_load_gw": _r2(blended_h["net_load_gw"][t]),
                "wind_avail_gw": _r2(blended_h["wind_avail_gw"][t]),
                "wind_actual_gw": _r2(blended_h["wind_actual_gw"][t]),
                "wind_curtail_gw": _r2(max(0.0, blended_h["wind_avail_gw"][t] - blended_h["wind_actual_gw"][t])),
                "solar_avail_gw": _r2(blended_h["solar_avail_gw"][t]),
                "solar_actual_gw": _r2(blended_h["solar_actual_gw"][t]),
                "solar_curtail_gw": _r2(max(0.0, blended_h["solar_avail_gw"][t] - blended_h["solar_actual_gw"][t])),
                "dpv_actual_gw": _r2(blended_h["dpv_actual_gw"][t]),
                **({"dpv_avail_gw": round(float(blended_h["dpv_avail_gw"][t]), 4)} if has_dpv_avail else {}),
                "re_avail_gw": _r2(blended_h["re_avail_gw"][t]),
                "re_actual_gw": _r2(blended_h["re_actual_gw"][t]),
                "re_curtail_gw": _r2(blended_h["re_curtail_gw"][t]),
                "conv_gw": _r2(blended_h["conv_gw"][t]),
                "unserved_gw": round(float(blended_h["unserved_gw"][t]), 4),
                "net_export_gw": _r2(blended_h["net_export_gw"][t]),
                "storage_chg_gw": _r2(blended_h["storage_chg_gw"][t]),
                "storage_dis_gw": _r2(blended_h["storage_dis_gw"][t]),
                "util_pct": _r1(
                    100.0
                    if blended_h["re_avail_gw"][t] <= 0.05
                    else min(100.0, max(0.0, blended_h["re_actual_gw"][t] / blended_h["re_avail_gw"][t] * 100.0))
                ),
            }
            for t in range(T)
        ]
        n_summary = summarize_rows(base_node, n_series)
        n_entry = {
            "node_id": nid,
            "name": base_node["name"],
            "region": base_node["region"],
            "province": base_node["province"],
            "load_lat": base_node["load_lat"],
            "load_lon": base_node["load_lon"],
            "dpv_red_share_pct": base_node.get("dpv_red_share_pct", 0.0),
            **n_summary,
            "hourly": {
                **{k: [r[k] for r in n_series] for k in hourly_keys},
                "util_pct": [r["util_pct"] for r in n_series],
            },
        }
        nodes_out.append(n_entry)
        node_summary_map[nid] = n_entry

    # 4. 输电通道融合
    corr_maps = {
        m: {c["corridor_id"]: c for c in (payloads_by_model[m].get("corridors") or [])}
        for m in avail
    }
    corridors_out: list[dict[str, Any]] = []
    corridor_map: dict[str, dict[str, Any]] = {}
    for base_c in anchor.get("corridors") or []:
        cid = base_c["corridor_id"]
        fl_arr = np.zeros(T, dtype=float)
        for t, ts in enumerate(times):
            num = den = 0.0
            for m in avail:
                idx = time_maps[m].get(ts)
                c_obj = corr_maps[m].get(cid)
                arr = c_obj.get("hourly_gw") if c_obj else None
                if idx is None or not arr or idx >= len(arr):
                    continue
                num += weights[m] * float(arr[idx])
                den += weights[m]
            fl_arr[t] = num / den if den > 0 else 0.0
        c_entry = corridor_metrics(base_c, fl_arr, times)
        c_entry.pop("impact", None)
        impact = bottlenecks.blend({m: corr_maps[m].get(cid) for m in avail}, weights, times, time_maps, fl_arr)
        if impact is not None:
            c_entry["impact"] = impact
        corridors_out.append(c_entry)
        corridor_map[cid] = c_entry
    corridors_out.sort(key=lambda c: (-(c["peak_loading_pct"] or 0), -abs(c["net_gwh"])))

    # 各模式方向可能相反，需在合成后的净潮流上重新计算到端损耗。
    province_net = province_exchange(nodes_out, corridors_out, T)
    if province_net:
        for node in nodes_out:
            net = boundary_exchange([node["node_id"]], corridors_out, T)
            node["hourly"]["net_export_gw"] = net.round(4).tolist()
        for region in regions_out:
            net = boundary_exchange(region["node_ids"], corridors_out, T)
            for row, value in zip(region["series"], net):
                row["net_export_gw"] = _r2(value)

    # 5. 29 省 spot_signals 融合 + 逐时四模式分歧度计算
    today_str = times[0][:10]
    tomorrow_str = (date.fromisoformat(today_str) + timedelta(days=1)).isoformat()
    spot_signals_out: dict[str, dict[str, Any]] = {}
    anchor_signals = anchor.get("spot_signals") or {}

    index_by_hour = {t[:13]: i for i, t in enumerate(times)}
    for area_code, base_sig in anchor_signals.items():
        area_net = boundary_exchange(base_sig["node_ids"], corridors_out, T) if province_net and base_sig.get("node_ids") else None
        all_dates: set[str] = set()
        for m in avail:
            msig = (payloads_by_model[m].get("spot_signals") or {}).get(area_code)
            if msig and isinstance(msig.get("by_date"), dict):
                all_dates.update(msig["by_date"].keys())

        by_date_out: dict[str, list[dict[str, Any]]] = {}
        for d_str in sorted(all_dates):
            # 收集该日期各小时所有可用模式的行
            hr_bucket: dict[int, list[tuple[str, float, dict[str, Any]]]] = {}
            for m in avail:
                msig = (payloads_by_model[m].get("spot_signals") or {}).get(area_code)
                d_rows = (msig.get("by_date") or {}).get(d_str) if msig else None
                if not d_rows:
                    continue
                for r in d_rows:
                    h = int(r.get("hour", 0))
                    if f"{d_str}T{h:02d}" in timeline:
                        hr_bucket.setdefault(h, []).append((m, weights[m], r))
            if not hr_bucket:
                continue
            hrs_sorted = sorted(hr_bucket.keys())
            ld_v = np.zeros(len(hrs_sorted), dtype=float)
            nl_v = np.zeros(len(hrs_sorted), dtype=float)
            ra_v = np.zeros(len(hrs_sorted), dtype=float)
            ract_v = np.zeros(len(hrs_sorted), dtype=float)
            wact_v = np.zeros(len(hrs_sorted), dtype=float)
            sact_v = np.zeros(len(hrs_sorted), dtype=float)
            hyd_v = np.zeros(len(hrs_sorted), dtype=float)
            nuc_v = np.zeros(len(hrs_sorted), dtype=float)
            cu_v = np.zeros(len(hrs_sorted), dtype=float)
            ne_v = np.zeros(len(hrs_sorted), dtype=float)
            st_v = np.zeros(len(hrs_sorted), dtype=float)
            nl_sp_v = np.zeros(len(hrs_sorted), dtype=float)
            re_sp_v = np.zeros(len(hrs_sorted), dtype=float)
            ps_std_v = np.zeros(len(hrs_sorted), dtype=float)
            ps_blend_v = np.zeros(len(hrs_sorted), dtype=float)
            has_ps = True
            has_ws_split = True

            for idx_h, h in enumerate(hrs_sorted):
                items = hr_bucket[h]
                ws = np.array([it[1] for it in items], dtype=float)
                ws /= np.sum(ws)

                def _wavg(k: str) -> tuple[float, float, float]:
                    arr = np.array([float(it[2].get(k) or 0.0) for it in items], dtype=float)
                    mu = float(np.dot(ws, arr))
                    sp = float(np.max(arr) - np.min(arr)) if len(arr) >= 2 else 0.0
                    sd = float(np.sqrt(np.dot(ws, (arr - mu) ** 2))) if len(arr) >= 2 else 0.0
                    return mu, sp, sd

                ld_v[idx_h], _, _ = _wavg("load_gw")
                nl_v[idx_h], nl_sp_v[idx_h], _ = _wavg("net_load_gw")
                ra_v[idx_h], re_sp_v[idx_h], _ = _wavg("re_avail_gw")
                ract_v[idx_h], _, _ = _wavg("re_actual_gw")
                if all(it[2].get("wind_actual_gw") is not None and it[2].get("solar_actual_gw") is not None for it in items):
                    wact_v[idx_h], _, _ = _wavg("wind_actual_gw")
                    sact_v[idx_h], _, _ = _wavg("solar_actual_gw")
                else:
                    has_ws_split = False
                hyd_v[idx_h], _, _ = _wavg("hydro_floor_gw")
                nuc_v[idx_h], _, _ = _wavg("nuclear_floor_gw")
                cu_v[idx_h], _, _ = _wavg("re_curtail_gw")
                if area_net is not None:
                    ne_v[idx_h] = area_net[index_by_hour[f"{d_str}T{h:02d}"]]
                else:
                    ne_v[idx_h], _, _ = _wavg("net_export_gw")
                st_v[idx_h], _, _ = _wavg("storage_net_gw")
                if all(it[2].get("price_stress") is not None for it in items):
                    ps_blend_v[idx_h], _, ps_std_v[idx_h] = _wavg("price_stress")
                else:
                    has_ps = False

            if not has_ps:
                ps_blend_v = compute_price_stress_index(ld_v, nl_v, cu_v)

            day_rows: list[dict[str, Any]] = []
            for idx_h, h in enumerate(hrs_sorted):
                util = 100.0 if ra_v[idx_h] <= 0.05 else min(100.0, max(0.0, ract_v[idx_h] / ra_v[idx_h] * 100.0))
                ld_r = _r2(ld_v[idx_h])
                ne_r = _r2(ne_v[idx_h])
                ract_r = _r2(ract_v[idx_h])
                hyd_r = _r2(hyd_v[idx_h])
                nuc_r = _r2(nuc_v[idx_h])
                row_d: dict[str, Any] = {
                    "hour": h,
                    "time": f"{h:02d}:00",
                    "load_gw": ld_r,
                    "net_load_gw": _r2(nl_v[idx_h]),
                    "re_avail_gw": _r2(ra_v[idx_h]),
                    "re_actual_gw": ract_r,
                    "re_curtail_gw": _r2(cu_v[idx_h]),
                    "net_export_gw": ne_r,
                    "hydro_floor_gw": hyd_r,
                    "nuclear_floor_gw": nuc_r,
                    "storage_net_gw": _r2(st_v[idx_h]),
                    "util_pct": _r1(util),
                    "price_stress": round(float(ps_blend_v[idx_h]), 4),
                    "net_load_spread_gw": _r2(nl_sp_v[idx_h]),
                    "re_spread_gw": _r2(re_sp_v[idx_h]),
                    "price_stress_spread": round(float(ps_std_v[idx_h]), 4),
                }
                if has_ws_split:
                    w_r = _r2(wact_v[idx_h])
                    s_r = _r2(sact_v[idx_h])
                    row_d["wind_actual_gw"] = w_r
                    row_d["solar_actual_gw"] = s_r
                    row_d["bidding_space_gw"] = _r2(ld_r + ne_r - w_r - s_r - hyd_r - nuc_r)
                else:
                    row_d["bidding_space_gw"] = _r2(ld_r + ne_r - ract_r - hyd_r - nuc_r)
                day_rows.append(row_d)
            by_date_out[d_str] = day_rows

        if not by_date_out:
            continue
        target_date = tomorrow_str if tomorrow_str in by_date_out else (today_str if today_str in by_date_out else sorted(by_date_out)[0])
        target_rows = by_date_out[target_date]
        t_curt_gwh = sum(r["re_curtail_gw"] for r in target_rows)
        t_avail_gwh = sum(r["re_avail_gw"] for r in target_rows)
        t_act_gwh = sum(r["re_actual_gw"] for r in target_rows)
        t_util = 100.0 if t_avail_gwh <= 0.05 else min(100.0, t_act_gwh / t_avail_gwh * 100.0)
        t_curt_h = sum(1 for r in target_rows if r["re_curtail_gw"] >= 0.06)
        t_nls = [r["net_load_gw"] for r in target_rows]
        t_nl_min = min(t_nls) if t_nls else 0.0
        t_nl_max = max(t_nls) if t_nls else 0.0
        mid_nl = min((r["net_load_gw"] for r in target_rows if 10 <= r["hour"] <= 15), default=t_nl_min)
        eve_nl = max((r["net_load_gw"] for r in target_rows if 16 <= r["hour"] <= 22), default=t_nl_max)
        t_nl_ramp = max(0.0, eve_nl - mid_nl)
        eve_rows = [r for r in target_rows if 15 <= r["hour"] <= 23 and r.get("price_stress") is not None]
        pk_stress_hr = int(max(eve_rows, key=lambda r: float(r["price_stress"]))["hour"]) if eve_rows else None
        t_net_exp = sum(r["net_export_gw"] for r in target_rows)
        pk_curt = max((r["re_curtail_gw"] for r in target_rows), default=0.0)
        re_pen_peak = max(((r["re_avail_gw"] / max(r["load_gw"], 0.1)) * 100.0 for r in target_rows), default=0.0)
        valley_stress_max = max(
            ((r["re_curtail_gw"] / max(r["load_gw"], 0.1)) * 3.0 - (r["net_load_gw"] / max(r["load_gw"], 0.1)) for r in target_rows),
            default=-1.0,
        )
        mean_ld = sum(r["load_gw"] for r in target_rows) / max(len(target_rows), 1)
        pk_div_row = max(target_rows, key=lambda r: r.get("net_load_spread_gw", 0.0))
        max_nl_sp = float(pk_div_row.get("net_load_spread_gw", 0.0))
        max_re_sp = max((float(r.get("re_spread_gw", 0.0)) for r in target_rows), default=0.0)
        div_pct = round(max_nl_sp / max(mean_ld, 0.5) * 100.0, 1)
        div_lvl = _divergence_level(div_pct, max_nl_sp) if len(avail) >= 2 else "low"

        nids = list(base_sig.get("node_ids") or [])
        cap_sum = sum(float((node_summary_map.get(nid) or {}).get("total_re_cap_gw") or 0.0) for nid in nids)
        spot_signals_out[area_code] = {
            "area_code": area_code,
            "name": base_sig["name"],
            "region": base_sig["region"],
            "node_ids": nids,
            "target_date": target_date,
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
            "curtail_risk": risk_from_util(t_util, pk_curt, cap_sum),
            "bottleneck_note": base_sig.get("bottleneck_note", ""),
            "divergence": {
                "models_used": avail,
                "max_nl_spread_gw": _r2(max_nl_sp),
                "max_re_spread_gw": _r2(max_re_sp),
                "divergence_index_pct": div_pct,
                "level": div_lvl,
                "peak_hour": int(pk_div_row["hour"]),
            },
            "by_date": by_date_out,
        }

    # 6. 省内瓶颈汇总更新
    intra_out: list[dict[str, Any]] = []
    for p in anchor.get("intra_bottlenecks") or []:
        sn = node_summary_map.get(p["send_node_id"])
        rn = node_summary_map.get(p["recv_node_id"])
        ci = corridor_map.get(p["corridor_id"])
        if sn and rn and ci:
            intra_out.append(
                {
                    **p,
                    "send_util_pct": sn["re_util_pct"],
                    "send_curtail_gwh": sn["re_curtail_gwh"],
                    "recv_util_pct": rn["re_util_pct"],
                    "recv_curtail_gwh": rn["re_curtail_gwh"],
                    "corridor_net_gwh": ci["net_gwh"],
                    "corridor_peak_loading_pct": ci["peak_loading_pct"],
                    "corridor_congested_hours": ci["congested_hours"],
                }
            )

    # 按融合结果重建预警，避免沿用单一模型的风险和峰值时刻。
    alerts_out = dispatch_alerts(nodes_out, corridors_out, T)
    if len(avail) >= 2:
        high_div = sorted(
            [s for s in spot_signals_out.values() if s["divergence"]["level"] == "high"],
            key=lambda s: -s["divergence"]["divergence_index_pct"],
        )
        for s in high_div[:3]:
            d = s["divergence"]
            at = f"{s['target_date']}T{d['peak_hour']:02d}:00"
            index = next((i for i, ts in enumerate(times) if ts[:16] == at), None)
            if index is None:
                continue
            alerts_out.append(
                {
                    "id": f"divergence:{s['area_code']}",
                    "kind": "divergence",
                    "severity": "medium",
                    "region": s["region"],
                    "node_id": s["node_ids"][0] if s["node_ids"] else "",
                    "node_name": s["name"],
                    "corridor_id": None,
                    "time": times[index],
                    "time_index": index,
                    "title": f"{s['name']} 模型分歧度高（净负荷分歧 {d['max_nl_spread_gw']:.1f} GW）",
                    "detail": f"{'/'.join(m.upper() for m in avail)} 在 {d['peak_hour']:02d}:00 分歧达均值负荷 {d['divergence_index_pct']:.1f}%，建议关注日前/实时价差套利风险",
                }
            )

    return {
        "generated_at": max(source_times.values(), default=times[0]),
        "blended_at": datetime.now(CST).isoformat(timespec="seconds"),
        "dispatch_diagnostics": {
            "by_model": {m: actual[m]["dispatch_diagnostics"] for m in avail if actual[m].get("dispatch_diagnostics")},
        },
        "weather_quality": {
            "by_model": {m: actual[m].get("weather_quality", {}) for m in avail}
        },
        "engine_version": anchor.get("engine_version", "phase_f_v5"),
        "limit_version": anchor.get("limit_version", ""),
        "corridor_sources": anchor.get("corridor_sources", {}),
        "capacity_alignment": anchor.get("capacity_alignment"),
        "load_model": anchor.get("load_model", "apparent_temp_sunset_lon_sector_v4"),
        "hours": T,
        "model": "ensemble",
        "model_requested": "ensemble",
        "ensemble_meta": {
            "available_models": avail,
            "model_count": len(avail),
            "hourly_model_count": [len(w) for w in hourly_weights],
            "hourly_weights": hourly_weights,
            "source_times": source_times,
            "hydrology_model": anchor_model,
            "weights": {m: round(weights[m], 4) for m in avail},
            "weight_source": (weight_info or {}).get("source", "prior"),
            "evaluated_days": int((weight_info or {}).get("evaluated_days") or 0),
        },
        "catalog_version": anchor.get("catalog_version"),
        "catalog_quality": anchor.get("catalog_quality", {}),
        "station_count": anchor.get("station_count", 0),
        "county_count": anchor.get("county_count", 0),
        "grid_point_count": anchor.get("grid_point_count", 0),
        "base_grid_point_count": anchor.get("base_grid_point_count", anchor.get("grid_point_count", 0)),
        "region_count": len(regions_out),
        "node_count": len(nodes_out),
        "corridor_count": len(corridors_out),
        "fetch_ms": 0,
        "solve_ms": 0,
        "times": times,
        "national": {"summary": nat_summary, "series": nat_series},
        "regions": regions_out,
        "nodes": nodes_out,
        "province_net_gw": province_net,
        "corridors": corridors_out,
        "intra_bottlenecks": intra_out,
        "alerts": alerts_out[:14],
        "spot_signals": spot_signals_out,
        "hydro_nuclear": copy.deepcopy(anchor.get("hydro_nuclear") or {}),
    }


# ── 2. 严格因果 29 省日前现货电价定量预测核心（元/MWh · P10/P50/P90） ─────────────────


def _extract_phys_24(rows: list[dict[str, Any]]) -> dict[str, np.ndarray]:
    """按小时排序。负荷、净负荷、风光可用量、弃电量任一缺测均不参与。"""
    if not complete_physical_day(rows):
        raise ValueError("需要完整的 24 小时供需曲线")
    ordered = sorted(rows, key=lambda row: row["hour"])

    def column(key: str) -> np.ndarray:
        return np.array([row[key] for row in ordered], dtype=float)

    def spread(key: str) -> np.ndarray:
        return np.maximum(0.0, np.array([row.get(key) or 0.0 for row in ordered], dtype=float))

    ld = np.maximum(0.1, column("load_gw"))
    nl = column("net_load_gw")
    re = column("re_avail_gw")
    cu = column("re_curtail_gw")
    ps = (column("price_stress") if all(r.get("price_stress") is not None for r in ordered)
          else compute_price_stress_index(ld, nl, cu))
    ps_sp = spread("price_stress_spread")
    nl_sp = spread("net_load_spread_gw")
    return {
        "load": ld,
        "nl": nl,
        "re": re,
        "curt": cu,
        "ps": ps,
        "ps_spread": ps_sp,
        "nl_spread": nl_sp,
    }


def _causal_diurnal_anchor(
    target_date: str,
    sorted_dates: list[str],
    da_by_date: dict[str, np.ndarray],
) -> tuple[np.ndarray, float, float, float, float]:
    """严格仅用 d < target_date 的历史出清电价构造分时基准曲线与省域价位分布。

    返回: (anchor_24, mu_7d, sigma_7d, p_floor, p_cap)
    """
    past = [d for d in sorted_dates if d < target_date]
    if not past:
        raise ValueError("交易日前没有完整历史价格，无法构造分时基准")
    t_d = date.fromisoformat(target_date)

    recent_all = past[-45:]
    all_mat = np.vstack([da_by_date[d] for d in recent_all])
    obs_min = float(np.min(all_mat))
    obs_max = float(np.max(all_mat))
    global_std = max(5.0, float(np.std(all_mat)))

    # 基于近期价格的经验截断范围，与交易区执行的市场限价分开。
    if obs_min < 0.0:
        p_floor = max(-120.0, obs_min - 25.0)
    elif obs_min <= 5.0:
        p_floor = 0.0
    else:
        p_floor = max(0.0, obs_min - 0.15 * global_std)
    p_cap = min(1500.0, max(obs_max * 1.08, obs_max + 25.0))

    # 指数衰减时间常数为 8 天。
    w_all = np.array(
        [math.exp(-max(1, (t_d - date.fromisoformat(d)).days) / 8.0) for d in recent_all],
        dtype=float,
    )
    w_all /= np.sum(w_all)
    ewma_all = np.sum(all_mat * w_all[:, None], axis=0)
    last_curve = da_by_date[past[-1]]

    # 同作息类型日（工作日 vs 周末/法定节假日）
    t_rest = vpp_forecast.rest_day(target_date)
    same_dates = [d for d in recent_all if vpp_forecast.rest_day(d) == t_rest]
    if len(same_dates) >= 2:
        same_mat = np.vstack([da_by_date[d] for d in same_dates])
        w_same = np.array(
            [math.exp(-max(1, (t_d - date.fromisoformat(d)).days) / 10.0) for d in same_dates],
            dtype=float,
        )
        w_same /= np.sum(w_same)
        same_curve = np.sum(same_mat * w_same[:, None], axis=0)
        # 日际水平锚定到近 3 日，日内形态融合最近一日与同作息类型日
        anchor = 0.42 * last_curve + 0.38 * same_curve + 0.20 * ewma_all
    else:
        anchor = 0.55 * last_curve + 0.45 * ewma_all

    recent_7 = past[-7:]
    mat_7 = np.vstack([da_by_date[d] for d in recent_7])
    mu_7d = float(np.mean(mat_7))
    sigma_7d = max(4.0, float(np.mean(np.std(mat_7, axis=1))))
    return anchor, mu_7d, sigma_7d, p_floor, p_cap


def _causal_phys_anchor(
    target_date: str,
    sorted_phys_dates: list[str],
    phys_by_date: dict[str, dict[str, np.ndarray]],
) -> dict[str, np.ndarray] | None:
    """严格仅用 d < target_date 的历史物理特征构造指数加权分时参考基线。"""
    past = [d for d in sorted_phys_dates if d < target_date][-21:]
    if not past:
        return None
    try:
        t_d = date.fromisoformat(target_date)
    except ValueError:
        t_d = date.fromisoformat(past[-1]) + timedelta(days=1)
    ws = np.array(
        [math.exp(-max(1, (t_d - date.fromisoformat(d)).days) / 7.0) for d in past],
        dtype=float,
    )
    ws /= np.sum(ws)
    ps_m = np.vstack([phys_by_date[d]["ps"] for d in past])
    nl_r = np.vstack([phys_by_date[d]["nl"] / phys_by_date[d]["load"] for d in past])
    cu_r = np.vstack([phys_by_date[d]["curt"] / phys_by_date[d]["load"] for d in past])
    ps_hinge = np.maximum(0.0, ps_m - 0.65) ** 2
    return {
        "ps": np.sum(ps_m * ws[:, None], axis=0),
        "nl_ratio": np.sum(nl_r * ws[:, None], axis=0),
        "curt_ratio": np.sum(cu_r * ws[:, None], axis=0),
        "ps_hinge": np.sum(ps_hinge * ws[:, None], axis=0),
    }


def _build_phys_feature_matrix(
    target_date: str,
    phys_d: dict[str, np.ndarray],
    phys_anchor: dict[str, np.ndarray],
) -> np.ndarray:
    """构造 24 × 9 严格因果物理供需栈特征矩阵。"""
    ps = phys_d["ps"]
    ld = phys_d["load"]
    nl_r = phys_d["nl"] / ld
    cu_r = phys_d["curt"] / ld
    ps_hinge = np.maximum(0.0, ps - 0.65) ** 2
    ps_z = (ps - float(np.mean(ps))) / max(float(np.std(ps)), 0.08)

    d_ps = ps - phys_anchor["ps"]
    d_cu = cu_r - phys_anchor["curt_ratio"]
    d_nl = nl_r - phys_anchor["nl_ratio"]
    d_hinge = ps_hinge - phys_anchor["ps_hinge"]
    d_ps_mean = np.full(24, float(np.mean(d_ps)), dtype=float)

    is_rest = float(vpp_forecast.rest_day(target_date))
    try:
        prev_d = (date.fromisoformat(target_date) - timedelta(days=1)).isoformat()
        prev_rest = float(vpp_forecast.rest_day(prev_d))
    except ValueError:
        prev_rest = is_rest

    return np.column_stack(
        [
            d_ps,
            d_cu,
            d_nl,
            d_hinge,
            ps_z,
            cu_r,
            d_ps_mean,
            np.full(24, is_rest - prev_rest, dtype=float),
            np.full(24, is_rest, dtype=float),
        ]
    )


def _fit_predict_weighted_ridge(
    x_train: np.ndarray,
    y_train: np.ndarray,
    row_weights: np.ndarray,
    x_new: np.ndarray,
    alpha: float,
) -> np.ndarray:
    """带指数时序权重的标准化岭回归（纯 NumPy，<0.2 ms）。"""
    w = np.maximum(1e-6, row_weights)
    w_norm = w / np.sum(w)
    mu_x = np.sum(x_train * w_norm[:, None], axis=0)
    var_x = np.sum(((x_train - mu_x) ** 2) * w_norm[:, None], axis=0)
    sd_x = np.sqrt(var_x)
    sd_x[sd_x < 1e-6] = 1.0
    mu_y = float(np.sum(y_train * w_norm))

    z = (x_train - mu_x) / sd_x
    z_new = (x_new - mu_x) / sd_x
    sw = np.sqrt(w)
    zw = z * sw[:, None]
    yw = (y_train - mu_y) * sw

    k = z.shape[1]
    reg = alpha * (float(np.sum(w)) / max(1.0, len(w)))
    with np.errstate(all="ignore"):
        coef = np.linalg.solve(zw.T @ zw + reg * np.eye(k), zw.T @ yw)
        pred = z_new @ coef + mu_y
    if not np.isfinite(pred).all():
        return np.zeros(len(x_new), dtype=float)
    return pred


def _price_interval(
    p50: np.ndarray, residuals: list[np.ndarray], sigma_7d: float,
    p_floor: float, p_cap: float, weather_spread: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """用滚动残差分位数估计区间。邻域池化、缩放及截断后需要用留出日核验覆盖率。"""
    n_res = len(residuals)
    if n_res >= 3:
        errors = np.vstack(residuals)
        # h-1、h、h+1 共用分时残差，按样本量向全日分位数收缩。
        neighbors = (np.arange(24)[:, None] + np.arange(-1, 2)) % 24
        global_q = np.percentile(errors, [10, 90])[:, None]
        hourly_q = np.percentile(errors[:, neighbors], [10, 90], axis=(0, 2))
        blend = min(0.75, n_res / 18.0)
        q10, q90 = (blend * hourly_q + (1 - blend) * global_q) * math.sqrt(1 + 1.5 / n_res)
    else:
        half = max(18.0, 0.45 * sigma_7d)
        q10, q90 = np.full(24, -half), np.full(24, half)
    min_half = 3.0 if sigma_7d < 6.0 else max(8.0, 0.14 * sigma_7d)
    lo = np.maximum(min_half, np.hypot(np.maximum(0.0, -q10), 0.60 * weather_spread))
    hi = np.maximum(min_half, np.hypot(np.maximum(0.0, q90), 0.60 * weather_spread))
    return np.maximum(p50 - lo, p_floor), np.minimum(p50 + hi, p_cap)


def forecast_province_day_causal(
    *,
    area_code: str,
    area_name: str,
    target_date: str,
    target_hours: list[dict[str, Any]],
    hist_da_by_date: dict[str, np.ndarray],
    hist_phys_by_date: dict[str, list[dict[str, Any]]] | None = None,
    prev_day_hours: list[dict[str, Any]] | None = None,
    region: str = "",
) -> dict[str, Any]:
    """单省单日严格因果日前电价定量预测（P10/P50/P90 元/MWh + 深谷/尖峰概率）。

    线上与回放共用特征生成方法。历史版本可用性由传入数据的时间截点决定。
    """
    sorted_da_dates = sorted(
        d for d, arr in hist_da_by_date.items() if d < target_date and len(arr) == 24 and np.isfinite(arr).all()
    )
    if not sorted_da_dates:
        # 无有效历史时保留交易区及供需信息，避免把固定先验曲线发布为电价预测。
        return {
            "area_code": area_code, "name": area_name, "region": region, "target_date": target_date,
            "calibration_mode": "no_price_history", "price_available": False,
            "train_price_days": 0, "train_paired_days": 0, "p_floor": None, "p_cap": None,
            "summary": None, "hourly": [],
        }
    anchor_24, mu_7d, sigma_7d, p_floor, p_cap = _causal_diurnal_anchor(target_date, sorted_da_dates, hist_da_by_date)
    phys_t = _extract_phys_24(target_hours)
    ps_t = phys_t["ps"]
    cu_r_t = phys_t["curt"] / phys_t["load"]
    ps_z_t = (ps_t - float(np.mean(ps_t))) / max(float(np.std(ps_t)), 0.08)

    # 整理历史配对物理特征（严格 d < target_date）
    phys_map: dict[str, dict[str, np.ndarray]] = {}
    if hist_phys_by_date:
        for d, rows in hist_phys_by_date.items():
            if d < target_date and complete_physical_day(rows):
                phys_map[d] = _extract_phys_24(rows)
    sorted_phys_dates = sorted(phys_map.keys())
    paired_dates = [d for d in sorted_da_dates if d in phys_map][-45:]

    # 构建在线训练集与严格因果样本外残差矩阵 E (用于 滚动残差分位数 P10/P90)
    calibration_mode = "cold_start_physics"
    delta_hat = np.zeros(24, dtype=float)
    oof_residuals: list[np.ndarray] = []

    if len(paired_dates) >= 10:
        # 热态：每省独立在线物理供需栈岭回归（严格因果构造每个历史训练日的基线与物理差）
        train_x_list: list[np.ndarray] = []
        train_y_list: list[np.ndarray] = []
        train_days_meta: list[str] = []
        for d in paired_dates:
            p_anc = _causal_phys_anchor(d, sorted_phys_dates, phys_map)
            if p_anc is None:
                continue
            past_da_for_d = [x for x in sorted_da_dates if x < d]
            if not past_da_for_d:
                continue
            anc_d, _, _, _, _ = _causal_diurnal_anchor(d, sorted_da_dates, hist_da_by_date)
            x_d = _build_phys_feature_matrix(d, phys_map[d], p_anc)
            y_d = hist_da_by_date[d] - anc_d
            train_x_list.append(x_d)
            train_y_list.append(y_d)
            train_days_meta.append(d)

        target_p_anc = _causal_phys_anchor(target_date, sorted_phys_dates, phys_map)
        if len(train_x_list) >= 8 and target_p_anc is not None:
            calibration_mode = "online_ridge_supply_stack"
            n_tr = len(train_x_list)
            t_d = date.fromisoformat(target_date)
            day_w = np.array(
                [math.exp(-max(1, (t_d - date.fromisoformat(d)).days) / 18.0) for d in train_days_meta],
                dtype=float,
            )
            row_w = np.repeat(day_w, 24)
            x_all = np.vstack(train_x_list)
            y_all = np.concatenate(train_y_list)
            x_target = _build_phys_feature_matrix(target_date, phys_t, target_p_anc)
            alpha = max(24.0, 340.0 / math.sqrt(max(1.0, float(n_tr))))
            raw_delta = _fit_predict_weighted_ridge(x_all, y_all, row_w, x_target, alpha=alpha)
            # 保守外推护栏：防止小样本极端气象特征造成失真外推
            max_shift = max(35.0, 2.1 * sigma_7d)
            delta_hat = np.clip(raw_delta, -max_shift, max_shift)

            # 最近 18 天逐日向前验证，收集样本外残差
            eval_start = max(5, n_tr - 18)
            for idx_e in range(eval_start, n_tr):
                # 仅用 idx_e 之前的历史训练预测 idx_e（严格时序因果 OOF）
                sub_x = np.vstack(train_x_list[:idx_e])
                sub_y = np.concatenate(train_y_list[:idx_e])
                sub_dw = np.array(
                    [
                        math.exp(-max(1, (date.fromisoformat(train_days_meta[idx_e]) - date.fromisoformat(d)).days) / 18.0)
                        for d in train_days_meta[:idx_e]
                    ],
                    dtype=float,
                )
                sub_rw = np.repeat(sub_dw, 24)
                sub_alpha = max(24.0, 340.0 / math.sqrt(max(1.0, float(idx_e))))
                pred_d = _fit_predict_weighted_ridge(sub_x, sub_y, sub_rw, train_x_list[idx_e], alpha=sub_alpha)
                # 历史误差只能使用当时可得的波动护栏。
                _, _, past_sigma, _, _ = _causal_diurnal_anchor(train_days_meta[idx_e], sorted_da_dates, hist_da_by_date)
                limit = max(35.0, 2.1 * past_sigma)
                pred_d = np.clip(pred_d, -limit, limit)
                oof_residuals.append(train_y_list[idx_e] - pred_d)

    if calibration_mode == "cold_start_physics":
        # 冷启动：将 38 节点明日物理供需曲线形变（及日际气象变化）叠加到 price.sqlite 分时基底
        p_phys_shape = mu_7d + 0.78 * sigma_7d * ps_z_t - 0.85 * sigma_7d * cu_r_t
        shape_delta = 0.28 * (p_phys_shape - anchor_24)
        day_shift = np.zeros(24, dtype=float)
        if complete_physical_day(prev_day_hours):
            prev_p = _extract_phys_24(prev_day_hours)
            ps_scale = max(float(np.std(prev_p["ps"])), 0.18)
            day_shift = 0.30 * sigma_7d * np.clip((ps_t - prev_p["ps"]) / ps_scale, -2.0, 2.0)
            cu_shift = (cu_r_t - prev_p["curt"] / prev_p["load"])
            day_shift -= 0.75 * sigma_7d * np.clip(cu_shift, -0.4, 0.4)
        max_shift = max(30.0, 1.8 * sigma_7d)
        delta_hat = np.clip(shape_delta + day_shift, -max_shift, max_shift)

        # 用历史电价自身相对因果分时基底的样本外偏差标定经验预测区间
        for d in sorted_da_dates[-21:]:
            past_d = [x for x in sorted_da_dates if x < d]
            if len(past_d) < 2:
                continue
            anc_d, _, _, _, _ = _causal_diurnal_anchor(d, sorted_da_dates, hist_da_by_date)
            oof_residuals.append(hist_da_by_date[d] - anc_d)

    p50_raw = np.clip(anchor_24 + delta_hat, p_floor, p_cap)

    ps_scale_t = max(float(np.std(ps_t)), 0.18)
    nwp_yuan_spread = np.minimum(1.35 * sigma_7d, 1.28 * sigma_7d * (phys_t["ps_spread"] / ps_scale_t))
    p10, p90 = _price_interval(p50_raw, oof_residuals, sigma_7d, p_floor, p_cap, nwp_yuan_spread)
    p50 = p50_raw

    # ── 逐时深谷(<150元)、负电价(<=0元)与高价尖峰(>=500元)概率 ──
    hourly_out: list[dict[str, Any]] = []
    for h in range(24):
        v10, v50, v90 = float(p10[h]), float(p50[h]), float(p90[h])
        sig_lo = max(2.0, (v50 - v10) / 1.2816)
        sig_hi = max(2.0, (v90 - v50) / 1.2816)

        def _prob_below(th: float) -> float:
            sd = sig_lo if th <= v50 else sig_hi
            return round(max(0.0, min(100.0, _norm_cdf((th - v50) / sd) * 100.0)), 1)

        def _prob_above(th: float) -> float:
            sd = sig_hi if th >= v50 else sig_lo
            return round(max(0.0, min(100.0, (1.0 - _norm_cdf((th - v50) / sd)) * 100.0)), 1)

        val_p = _prob_below(150.0)
        neg_p = _prob_below(0.0) if (p_floor <= 10.0 or v10 <= 15.0) else 0.0
        pk_p = _prob_above(500.0)
        hourly_out.append(
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "p10": round(v10, 1),
                "p50": round(v50, 1),
                "p90": round(v90, 1),
                "band_width": round(v90 - v10, 1),
                "valley_prob_pct": val_p,
                "neg_prob_pct": neg_p,
                "peak_prob_pct": pk_p,
                "net_load_gw": _r2(phys_t["nl"][h]),
                "re_avail_gw": _r2(phys_t["re"][h]),
                "re_curtail_gw": _r2(phys_t["curt"][h]),
                "price_stress": round(float(ps_t[h]), 4),
                "net_load_spread_gw": _r2(phys_t["nl_spread"][h]),
            }
        )

    p50_list = [r["p50"] for r in hourly_out]
    min_row = min(hourly_out, key=lambda r: r["p50"])
    max_row = max(hourly_out, key=lambda r: r["p50"])
    max_val_row = max(hourly_out, key=lambda r: r["valley_prob_pct"])
    max_pk_row = max(hourly_out, key=lambda r: r["peak_prob_pct"])

    return {
        "area_code": area_code,
        "name": area_name,
        "region": region,
        "target_date": target_date,
        "calibration_mode": calibration_mode,
        "price_available": True,
        "train_price_days": len(sorted_da_dates),
        "train_paired_days": len(paired_dates),
        "p_floor": round(p_floor, 1),
        "p_cap": round(p_cap, 1),
        "summary": {
            "p50_avg": round(float(np.mean(p50_list)), 1),
            "p50_min": min_row["p50"],
            "p50_min_hour": min_row["hour"],
            "p50_max": max_row["p50"],
            "p50_max_hour": max_row["hour"],
            "p50_spread": round(max_row["p50"] - min_row["p50"], 1),
            "avg_band_width": round(float(np.mean([r["band_width"] for r in hourly_out])), 1),
            "max_valley_prob_pct": max_val_row["valley_prob_pct"],
            "max_valley_hour": max_val_row["hour"],
            "max_neg_prob_pct": max((r["neg_prob_pct"] for r in hourly_out), default=0.0),
            "max_peak_prob_pct": max_pk_row["peak_prob_pct"],
            "max_peak_hour": max_pk_row["hour"],
            "hist_7d_avg": round(mu_7d, 1),
            "hist_7d_std": round(sigma_7d, 1),
        },
        "hourly": hourly_out,
    }


# ── 3. 明日储能实战充放电计划表（1-Cycle & 2-Cycle HiGHS LP） ──────────────────────


def _slots_to_windows(power_96: list[float], threshold: float = 1e-6) -> list[dict[str, Any]]:
    """将 96 点（15 分钟）充/放电能量序列合并为紧凑时间窗（如 11:00–13:00）。"""
    windows: list[dict[str, Any]] = []
    start: int | None = None
    acc = 0.0
    for idx, val in enumerate(power_96):
        if val > threshold:
            if start is None:
                start = idx
                acc = val
            else:
                acc += val
        elif start is not None:
            windows.append(
                {
                    "start": f"{(start * 15) // 60:02d}:{(start * 15) % 60:02d}",
                    "end": f"{(idx * 15) // 60:02d}:{(idx * 15) % 60:02d}",
                    "hours": round((idx - start) * 0.25, 2),
                    "energy_mwh": round(acc, 6),
                }
            )
            start = None
            acc = 0.0
    if start is not None:
        windows.append(
            {
                "start": f"{(start * 15) // 60:02d}:{(start * 15) % 60:02d}",
                "end": "24:00",
                "hours": round((96 - start) * 0.25, 2),
                "energy_mwh": round(acc, 6),
            }
        )
    return windows


def pack_hourly_schedule(c_96: list[float], d_96: list[float], threshold: float = 1e-6) -> tuple[list[float], list[float]]:
    """对小时均价平铺 96 点的 LP 解执行小时内无缝紧致重排。

    数学性质：同一小时内 4 个 15 分钟时段电价完全相同；在纯充或纯放小时内重排 4 个时段，
    小时能量、总收益与每小时端点 SoC 严格不变，且小时内 SoC 单调有界，彻底消除诸如
    18:00-19:30 / 19:45-20:00 的 LP 简并碎片空洞。
    """
    if len(c_96) != 96 or len(d_96) != 96:
        return list(c_96), list(d_96)
    c_out = [float(v) for v in c_96]
    d_out = [float(v) for v in d_96]

    def _pack_one(arr: list[float], other: list[float]) -> None:
        for h in range(24):
            lo, hi = h * 4, h * 4 + 4
            blk = arr[lo:hi]
            oth = other[lo:hi]
            if sum(oth) > 1e-6 or sum(blk) <= 1e-6:
                continue
            vals = sorted(blk, reverse=True)
            prev_active = h > 0 and arr[lo - 1] > threshold
            next_active = h < 23 and sum(arr[hi : hi + 4]) > threshold
            if prev_active:
                arr[lo:hi] = vals
            elif next_active:
                arr[lo:hi] = list(reversed(vals))
            else:
                arr[lo:hi] = vals

    _pack_one(c_out, d_out)
    _pack_one(d_out, c_out)
    return c_out, d_out


def select_storage_mode(one: dict[str, Any], two: dict[str, Any], *, stress: bool = False) -> str:
    """沿用原收益门槛。压力筛选时只保留不利情景净值仍为正的候选。"""
    if (two["net_per_mwh"] >= 100.0 and two["net_revenue_yuan"] > one["net_revenue_yuan"] * 1.15
            and (not stress or two["conservative_yuan"] > 0)):
        return "two_cycle"
    if one["net_per_mwh"] >= 45.0 and (not stress or one["conservative_yuan"] > 0):
        return "one_cycle"
    return "hold"


def build_tomorrow_storage_plan(
    hourly_forecast: list[dict[str, Any]],
    *,
    power_mw: float = 10.0,
    capacity_mwh: float = 20.0,
    round_trip_eff: float = 0.85,
    degradation_cost: float = 50.0,
) -> dict[str, Any]:
    """按日前电价比较等效循环上限为一次和两次的策略，并在相同动作下复算压力情景。"""
    if (not all(math.isfinite(x) for x in (power_mw, capacity_mwh, round_trip_eff, degradation_cost))
            or min(power_mw, capacity_mwh) <= 0 or not 0 < round_trip_eff <= 1 or degradation_cost < 0):
        raise ValueError("储能功率、容量、效率或折旧参数无效")
    if len(hourly_forecast) != 24 or any(r.get("hour", i) != i for i, r in enumerate(hourly_forecast)):
        raise ValueError("储能测算需要按 0 至 23 时排列的完整电价曲线")
    p10_24 = [float(r["p10"]) for r in hourly_forecast]
    p50_24 = [float(r["p50"]) for r in hourly_forecast]
    p90_24 = [float(r["p90"]) for r in hourly_forecast]
    if any(not (-math.inf < lo <= mid <= hi < math.inf) for lo, mid, hi in zip(p10_24, p50_24, p90_24)):
        raise ValueError("电价分位数缺测或顺序不正确")

    p10_96 = [v for v in p10_24 for _ in range(4)]
    p50_96 = [v for v in p50_24 for _ in range(4)]
    p90_96 = [v for v in p90_24 for _ in range(4)]
    eta = math.sqrt(round_trip_eff)

    def _solve_mode(max_cycles: float) -> dict[str, Any]:
        params = {
            "power_mw": float(power_mw),
            "capacity_mwh": float(capacity_mwh),
            "charge_efficiency": eta,
            "discharge_efficiency": eta,
            "soc_min": 0.05,
            "soc_max": 0.95,
            "max_cycles": float(max_cycles),
            "degradation_cost": float(degradation_cost),
            "charge_fee": 0.0,
            "transmission_fee": 0.0,
            "aux_price": 0.0,
            "discharge_subsidy": 0.0,
        }
        c_96, d_96 = vpp_optimize.solve(p50_96, params, adjust=False)
        c_96, d_96 = pack_hourly_schedule(c_96, d_96)
        c_arr = np.asarray(c_96, dtype=float)
        d_arr = np.asarray(d_96, dtype=float)
        p50_arr = np.asarray(p50_96, dtype=float)
        p10_arr = np.asarray(p10_96, dtype=float)
        p90_arr = np.asarray(p90_96, dtype=float)

        tot_c = float(np.sum(c_arr))
        tot_d = float(np.sum(d_arr))
        deg = tot_d * float(degradation_cost)
        net_p50 = float(np.dot(p50_arr, d_arr - c_arr)) - deg
        # 保守情景：放电价向 P10 收缩 35%、充电价向 P90 上浮 35%；乐观情景反之
        p_down_d = p50_arr - 0.35 * (p50_arr - p10_arr)
        p_down_c = p50_arr + 0.35 * (p90_arr - p50_arr)
        net_conservative = float(np.dot(p_down_d, d_arr) - np.dot(p_down_c, c_arr)) - deg
        p_up_d = p50_arr + 0.35 * (p90_arr - p50_arr)
        p_up_c = p50_arr - 0.35 * (p50_arr - p10_arr)
        net_upside = float(np.dot(p_up_d, d_arr) - np.dot(p_up_c, c_arr)) - deg

        avg_chg = float(np.dot(p50_arr, c_arr) / tot_c) if tot_c > 1e-4 else None
        avg_dis = float(np.dot(p50_arr, d_arr) / tot_d) if tot_d > 1e-4 else None
        gross_spread = round(avg_dis - avg_chg, 1) if (avg_chg is not None and avg_dis is not None) else 0.0

        # 按小时汇总动作（便于前端表格与曲线叠加）
        hourly_action: list[dict[str, Any]] = []
        for h in range(24):
            hc = float(np.sum(c_arr[h * 4 : (h + 1) * 4]))
            hd = float(np.sum(d_arr[h * 4 : (h + 1) * 4]))
            # 不同刻钟可能先放后充，不能把整小时标为单一动作。
            act = "mixed" if min(hc, hd) > 1e-6 else "charge" if hc > 1e-6 else "discharge" if hd > 1e-6 else "idle"
            hourly_action.append(
                {
                    "hour": h,
                    "action": act,
                    "charge_mwh": round(hc, 6),
                    "discharge_mwh": round(hd, 6),
                }
            )

        return {
            "max_cycles": max_cycles,
            "charge_windows": _slots_to_windows(c_96),
            "discharge_windows": _slots_to_windows(d_96),
            "charge_mwh": round(tot_c, 6),
            "discharge_mwh": round(tot_d, 6),
            "avg_charge_price": round(avg_chg, 1) if avg_chg is not None else None,
            "avg_discharge_price": round(avg_dis, 1) if avg_dis is not None else None,
            "gross_spread": gross_spread,
            "net_revenue_yuan": round(net_p50, 1),
            "net_revenue_wan": round(net_p50 / 10000.0, 3),
            "net_per_mwh": round(net_p50 / capacity_mwh, 1),
            "conservative_yuan": round(net_conservative, 1),
            "upside_yuan": round(net_upside, 1),
            "hourly_action": hourly_action,
        }

    plan_1 = _solve_mode(1.0)
    plan_2 = _solve_mode(2.0)

    rec_mode = select_storage_mode(plan_1, plan_2)
    stress_mode = select_storage_mode(plan_1, plan_2, stress=True)
    rec_label = {"one_cycle": "最多一次等效循环", "two_cycle": "最多两次等效循环", "hold": "观望"}[rec_mode]
    best_plan = plan_2 if rec_mode == "two_cycle" else plan_1
    confidence = (
        "high"
        if best_plan["conservative_yuan"] > 0 and best_plan["net_per_mwh"] >= 90.0
        else ("medium" if best_plan["conservative_yuan"] > 0 else "low")
    )

    return {
        "power_mw": power_mw,
        "capacity_mwh": capacity_mwh,
        "round_trip_eff": round_trip_eff,
        "degradation_cost": degradation_cost,
        "recommended_mode": rec_mode,
        "stress_mode": stress_mode,
        "recommendation": rec_label,
        "confidence": confidence if rec_mode != "hold" else "low",
        "one_cycle": plan_1,
        "two_cycle": plan_2,
    }


# ── 4. 历史电价读取 & 全景 29 省定量电价预报服务 ──────────────────────────────────


def load_historical_hourly_da() -> dict[str, dict[str, np.ndarray]]:
    """毫秒级缓存读取 `price.sqlite` 中 29 省完整 24h 日前实盘出清电价（按日前曲线内容版本自动失效）。"""
    price_store.initialize()
    stamp = price_arb.da_curves_version()
    if _HIST_HOURLY_CACHE["stamp"] == stamp and _HIST_HOURLY_CACHE["data"] is not None:
        return _HIST_HOURLY_CACHE["data"]

    curves_96 = price_arb.load_all_96_curves()
    out: dict[str, dict[str, np.ndarray]] = {}
    for code, by_date in curves_96.items():
        code_map: dict[str, np.ndarray] = {}
        for d_str, entry in by_date.items():
            if not entry.get("da_complete"):
                continue
            arr96 = np.asarray(entry["day_ahead"], dtype=float)
            if len(arr96) == 96 and np.isfinite(arr96).all():
                code_map[d_str] = np.mean(arr96.reshape(24, 4), axis=1)
        if code_map:
            out[code] = code_map

    _HIST_HOURLY_CACHE["stamp"] = stamp
    _HIST_HOURLY_CACHE["data"] = out
    return out


def load_historical_hourly_rt() -> dict[str, dict[str, np.ndarray]]:
    """缓存读取 `price.sqlite` 中完整 24h 实时实盘出清电价（仅在完整实时日变更时失效）。"""
    price_store.initialize()
    stamp = price_arb.storage_curves_version()
    if _HIST_RT_CACHE["stamp"] == stamp and _HIST_RT_CACHE["data"] is not None:
        return _HIST_RT_CACHE["data"]

    curves_96 = price_arb.load_all_96_curves()
    out: dict[str, dict[str, np.ndarray]] = {}
    for code, by_date in curves_96.items():
        code_map: dict[str, np.ndarray] = {}
        for d_str, entry in by_date.items():
            if not entry.get("rt_complete"):
                continue
            arr96 = np.asarray(entry["real_time"], dtype=float)
            if len(arr96) == 96 and np.isfinite(arr96).all():
                code_map[d_str] = np.mean(arr96.reshape(24, 4), axis=1)
        if code_map:
            out[code] = code_map

    _HIST_RT_CACHE["stamp"] = stamp
    _HIST_RT_CACHE["data"] = out
    return out


def _profile_similarity(a: np.ndarray, b: np.ndarray, level_scale: float) -> float:
    """结合 24h 形态相关度与绝对量级接近度，输出 [0, 1] 区间相似度。"""
    l1_dist = float(np.mean(np.abs(a - b)))
    l1_sim = math.exp(-l1_dist / max(level_scale, 1e-3))
    sa = float(np.std(a))
    sb = float(np.std(b))
    if sa > 1e-5 and sb > 1e-5:
        corr = float(np.corrcoef(a, b)[0, 1])
        if math.isfinite(corr):
            shape_sim = 0.5 * (max(-1.0, min(1.0, corr)) + 1.0)
            return 0.55 * l1_sim + 0.45 * shape_sim
    return l1_sim


def find_analog_days(
    *,
    target_date: str,
    target_hours: list[dict[str, Any]],
    hist_da_by_date: dict[str, np.ndarray],
    hist_phys_by_date: dict[str, list[dict[str, Any]]],
    hist_rt_by_date: dict[str, np.ndarray] | None = None,
    top_k: int = 3,
    min_similarity: float = 0.55,
) -> tuple[list[dict[str, Any]], int]:
    """严格因果检索历史相似日（Analog Days）：仅使用 d < target_date 且同时具备完整物理快照与实盘日前价的历史日。

    返回 (top_analogs, pool_days)。
    """
    if not complete_physical_day(target_hours) or not hist_da_by_date or not hist_phys_by_date:
        return [], 0

    try:
        t_dt = date.fromisoformat(target_date)
    except ValueError:
        return [], 0
    t_doy = t_dt.timetuple().tm_yday
    t_rest = bool(vpp_forecast.rest_day(target_date))

    t_phys = _extract_phys_24(target_hours)
    t_load_mean = max(0.1, float(np.mean(t_phys["load"])))
    t_nl_ratio = t_phys["nl"] / t_load_mean
    t_re_pen = t_phys["re"] / np.maximum(t_phys["load"], 0.1)
    t_ps = t_phys["ps"]

    rt_map = hist_rt_by_date or {}
    scored: list[tuple[float, dict[str, Any]]] = []
    pool_days = 0

    for d_str in sorted(hist_da_by_date.keys()):
        if d_str >= target_date:
            continue
        snap_rows = hist_phys_by_date.get(d_str)
        if not snap_rows or not complete_physical_day(snap_rows):
            continue
        da_arr = hist_da_by_date[d_str]
        if len(da_arr) != 24 or not np.isfinite(da_arr).all():
            continue
        try:
            d_dt = date.fromisoformat(d_str)
            c_phys = _extract_phys_24(snap_rows)
        except ValueError:
            continue

        pool_days += 1
        c_load_mean = max(0.1, float(np.mean(c_phys["load"])))
        c_nl_ratio = c_phys["nl"] / c_load_mean
        c_re_pen = c_phys["re"] / np.maximum(c_phys["load"], 0.1)
        c_ps = c_phys["ps"]

        sim_nl = _profile_similarity(t_nl_ratio, c_nl_ratio, 0.25)
        sim_re = _profile_similarity(t_re_pen, c_re_pen, 0.22)
        sim_ps = _profile_similarity(t_ps, c_ps, 0.55)

        c_rest = bool(vpp_forecast.rest_day(d_str))
        rest_score = 1.0 if c_rest == t_rest else 0.35
        doy_diff = abs(d_dt.timetuple().tm_yday - t_doy)
        circ_diff = min(doy_diff, 365 - doy_diff)
        season_score = 0.5 * (1.0 + math.cos(2.0 * math.pi * circ_diff / 365.25))
        sim_cal = 0.65 * rest_score + 0.35 * season_score

        total = 0.35 * sim_nl + 0.30 * sim_re + 0.20 * sim_ps + 0.15 * sim_cal
        if total < min_similarity:
            continue

        tags: list[str] = ["同作息" if c_rest == t_rest else "跨作息"]
        if sim_re >= sim_nl and sim_re >= 0.80:
            tags.append("风光出力相近")
        elif sim_nl >= 0.80:
            tags.append("净负荷形态相近")
        elif sim_ps >= 0.78:
            tags.append("供需压力相近")

        rt_arr = rt_map.get(d_str)
        has_rt = rt_arr is not None and len(rt_arr) == 24 and bool(np.isfinite(rt_arr).all())
        da_avg = float(np.mean(da_arr))
        da_min = float(np.min(da_arr))
        da_max = float(np.max(da_arr))
        dart_avg = _r1(float(np.mean(rt_arr - da_arr))) if has_rt else None

        scored.append(
            (
                total,
                {
                    "date": d_str,
                    "weekday": _WEEKDAY_CN[d_dt.weekday()],
                    "is_rest_day": c_rest,
                    "similarity_pct": round(min(99.5, max(0.0, total * 100.0)), 1),
                    "tags": tags[:2],
                    "da_hourly": [_r1(v) for v in da_arr],
                    "rt_hourly": [_r1(v) for v in rt_arr] if has_rt else None,
                    "da_avg": _r1(da_avg),
                    "da_min": _r1(da_min),
                    "da_max": _r1(da_max),
                    "da_spread": _r1(da_max - da_min),
                    "dart_avg": dart_avg,
                },
            )
        )

    scored.sort(key=lambda item: (-item[0], item[1]["date"]), reverse=False)
    return [item[1] for item in scored[: max(1, int(top_k))]], pool_days


def attach_price_forecasts_to_dispatch(
    dispatch_payload: dict[str, Any],
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """只为归档副本附加电价，避免并发读缓存时看到部分交易区的中间状态。"""
    spot_signals = copy.deepcopy(dispatch_payload.get("spot_signals") or {})
    dispatch_payload = {**dispatch_payload, "spot_signals": spot_signals}
    if not isinstance(spot_signals, dict) or not spot_signals:
        return dispatch_payload

    hist_da = load_historical_hourly_da()
    all_dates = sorted(
        {
            d_str
            for sig in spot_signals.values()
            for d_str, rows in (sig.get("by_date") or {}).items()
            if complete_physical_day(rows)
        }
    )
    if not all_dates:
        return dispatch_payload

    max_date = all_dates[-1]
    hist_snaps = verification.load_historical_snapshots(
        model=dispatch_payload.get("model"),
        engine_version=dispatch_payload.get("engine_version"),
        before_date=max_date,
        lookback_days=60,
        data_dir=data_dir,
    )

    for area_code, sig in spot_signals.items():
        by_date = sig.get("by_date") or {}
        area_da = hist_da.get(area_code) or {}
        area_snaps = hist_snaps.get(area_code) or {}
        for d_str, rows in by_date.items():
            if not complete_physical_day(rows):
                continue
            prev_rows = by_date.get((date.fromisoformat(d_str) - timedelta(days=1)).isoformat())
            fc = forecast_province_day_causal(
                area_code=area_code,
                area_name=str(sig.get("name") or area_code),
                region=str(sig.get("region") or ""),
                target_date=d_str,
                target_hours=rows,
                hist_da_by_date=area_da,
                hist_phys_by_date=area_snaps,
                prev_day_hours=prev_rows,
            )
            if not fc["train_price_days"]:
                continue
            fc_by_h = {int(r["hour"]): r for r in fc["hourly"]}
            for r in rows:
                h = int(r.get("hour", 0))
                if h in fc_by_h:
                    r["price_p10"] = fc_by_h[h]["p10"]
                    r["price_p50"] = fc_by_h[h]["p50"]
                    r["price_p90"] = fc_by_h[h]["p90"]
    return dispatch_payload


def _tomorrow_cst() -> str:
    """交易日以请求时的北京时间为准。跨零点的缓存可能从前一天开始。"""
    return (datetime.now(CST).date() + timedelta(days=1)).isoformat()


async def get_spot_price_forecast(
    *,
    area_code: str | None = None,
    model: str = "ensemble",
    target_date: str | None = None,
    power_mw: float = 10.0,
    capacity_mwh: float = 20.0,
    round_trip_eff: float = 0.85,
    degradation_cost: float = 50.0,
    data_dir: Path | None = None,
    include_dispatch: bool = False,
) -> dict[str, Any]:
    """获取全国 29 省（或指定单省）明日及未来 72h 定量日前电价预测（P10/P50/P90 元/MWh）、四模式分歧与储能实战计划。"""
    from .forecast import grid_dispatch_forecast

    model_norm = model.lower().strip()
    if model_norm not in ("ensemble", *_BASE_MODELS):
        model_norm = "ensemble"

    dispatch_payload = await grid_dispatch_forecast(hours=72, model=model_norm)

    def response_for_batch(forecast: dict[str, Any]) -> dict[str, Any]:
        # 只在全景图需要同步时附带本次计算的调度快照，不把大对象写入电价缓存。
        return {"dispatch": dispatch_payload, "forecast": forecast} if include_dispatch else forecast

    da_stamp = price_arb.da_curves_version()
    verif_stamp = verification.db_stamp(data_dir)
    gen_at = str(dispatch_payload.get("generated_at") or "")
    meta = dispatch_payload.get("ensemble_meta") or {}
    ref_date = target_date or _tomorrow_cst()
    cache_key = (
        model_norm,
        dispatch_payload.get("model"),
        dispatch_payload.get("engine_version"),
        dispatch_payload.get("limit_version"),
        tuple(dispatch_payload.get("times") or ()),
        area_code or "__all__",
        ref_date,
        tuple(sorted(meta.get("source_times", {}).items())),
        tuple(sorted(meta.get("weights", {}).items())),
        tuple(tuple(sorted(row.items())) for row in meta.get("hourly_weights", [])),
        dispatch_payload.get("catalog_version"),
        power_mw, capacity_mwh, round_trip_eff, degradation_cost,
        da_stamp,
        verif_stamp,
        gen_at,
    )
    cached = _FORECAST_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < _FORECAST_CACHE_TTL:
        _FORECAST_CACHE.move_to_end(cache_key)
        return response_for_batch(cached[1])

    spot_signals = dispatch_payload.get("spot_signals") or {}
    hist_da = load_historical_hourly_da()
    hist_rt = load_historical_hourly_rt()

    # 筛选目标省份
    codes = [area_code] if (area_code and area_code in spot_signals) else list(spot_signals.keys())
    if area_code and area_code not in spot_signals:
        raise ValueError(f"不支持的现货区域代码：{area_code}")

    hist_snaps = verification.load_historical_snapshots(
        model=dispatch_payload.get("model"),
        engine_version=dispatch_payload.get("engine_version"),
        before_date=ref_date,
        lookback_days=60,
        area_codes=codes if area_code else None,
        data_dir=data_dir,
    )
    analog_snaps_broad = verification.load_historical_snapshots(
        model=None,
        engine_version=None,
        before_date=ref_date,
        lookback_days=120,
        area_codes=codes if area_code else None,
        data_dir=data_dir,
    )

    provinces_out: list[dict[str, Any]] = []
    for code in codes:
        sig = spot_signals[code]
        by_date = sig.get("by_date") or {}
        avail_dates = sorted(
            d for d, rows in by_date.items()
            if complete_physical_day(rows)
        )
        if ref_date not in avail_dates:
            continue
        chosen_date = ref_date
        prev_rows = by_date.get((date.fromisoformat(chosen_date) - timedelta(days=1)).isoformat())
        area_da = hist_da.get(code) or {}
        area_rt = hist_rt.get(code) or {}
        area_snaps = hist_snaps.get(code) or {}
        analog_pool_snaps = {**(analog_snaps_broad.get(code) or {}), **area_snaps}

        fc = forecast_province_day_causal(
            area_code=code,
            area_name=str(sig.get("name") or code),
            region=str(sig.get("region") or ""),
            target_date=chosen_date,
            target_hours=by_date[chosen_date],
            hist_da_by_date=area_da,
            hist_phys_by_date=area_snaps,
            prev_day_hours=prev_rows,
        )
        if fc["price_available"]:
            storage_plan = build_tomorrow_storage_plan(
                fc["hourly"],
                power_mw=power_mw,
                capacity_mwh=capacity_mwh,
                round_trip_eff=round_trip_eff,
                degradation_cost=degradation_cost,
            )
            if not fc["train_paired_days"] and storage_plan["confidence"] == "high":
                storage_plan["confidence"] = "medium"
            analog_days, analog_pool_days = find_analog_days(
                target_date=chosen_date,
                target_hours=by_date[chosen_date],
                hist_da_by_date=area_da,
                hist_phys_by_date=analog_pool_snaps,
                hist_rt_by_date=area_rt,
                top_k=3,
            )
        else:
            storage_plan = {
                "power_mw": power_mw, "capacity_mwh": capacity_mwh, "round_trip_eff": round_trip_eff,
                "degradation_cost": degradation_cost, "recommended_mode": "hold", "stress_mode": "hold", "confidence": "low",
                "recommendation": "缺少历史电价", "one_cycle": None, "two_cycle": None,
            }
            analog_days, analog_pool_days = [], 0

        # 多日（48–72h）曲线仅在查单省时完整展开以控制全国总览体积
        multi_day: list[dict[str, Any]] = []
        if area_code and fc["price_available"]:
            for d_str in avail_dates:
                if d_str == chosen_date:
                    multi_day.append({"date": d_str, "summary": fc["summary"], "hourly": fc["hourly"]})
                else:
                    p_r = by_date.get((date.fromisoformat(d_str) - timedelta(days=1)).isoformat())
                    fc_d = forecast_province_day_causal(
                        area_code=code,
                        area_name=str(sig.get("name") or code),
                        region=str(sig.get("region") or ""),
                        target_date=d_str,
                        target_hours=by_date[d_str],
                        hist_da_by_date=area_da,
                        hist_phys_by_date=area_snaps,
                        prev_day_hours=p_r,
                    )
                    if fc_d["price_available"]:
                        multi_day.append({"date": d_str, "summary": fc_d["summary"], "hourly": fc_d["hourly"]})

        day_rows = by_date[chosen_date]
        available = sum(r["re_avail_gw"] for r in day_rows)
        actual = sum(r["re_actual_gw"] for r in day_rows)
        use_pct = min(100.0, actual / available * 100.0) if available > 0.05 else 100.0
        peak_curt = max(r["re_curtail_gw"] for r in day_rows)
        cap = sum(n["total_re_cap_gw"] for n in dispatch_payload.get("nodes", []) if n["node_id"] in sig.get("node_ids", ()))
        peak_div = max(day_rows, key=lambda r: r.get("net_load_spread_gw", 0.0))
        nl_spread = peak_div.get("net_load_spread_gw", 0.0)
        div_pct = round(100 * nl_spread / max(0.5, np.mean([r["load_gw"] for r in day_rows])), 1)
        provinces_out.append(
            {
                **fc,
                "curtail_gwh": _r1(sum(r["re_curtail_gw"] for r in day_rows)),
                "re_util_pct": _r1(use_pct),
                "curtail_risk": risk_from_util(use_pct, peak_curt, cap),
                "bottleneck_note": sig.get("bottleneck_note", "") if sig.get("target_date") == chosen_date else "",
                "divergence": {
                    "models_used": (sig.get("divergence") or {}).get("models_used") or [dispatch_payload.get("model", model_norm)],
                    "max_nl_spread_gw": nl_spread,
                    "max_re_spread_gw": max(r.get("re_spread_gw", 0.0) for r in day_rows),
                    "divergence_index_pct": float(div_pct),
                    "level": _divergence_level(div_pct, nl_spread),
                    "peak_hour": peak_div["hour"],
                },
                "storage_plan": storage_plan,
                "analog_days": analog_days,
                "analog_pool_days": analog_pool_days,
                **({"multi_day": multi_day} if multi_day else {}),
            }
        )

    if not provinces_out:
        raise ValueError(f"{ref_date} 暂无完整的 24 小时调度预报")

    def recommended_value(item: dict[str, Any]) -> float:
        storage = item["storage_plan"]
        mode = storage["recommended_mode"]
        return float(storage[mode]["net_per_mwh"]) if mode != "hold" else 0.0

    provinces_out.sort(key=lambda p: (
        not p["price_available"], -recommended_value(p), -(p["summary"] or {}).get("p50_spread", 0.0)
    ))
    priced = [p for p in provinces_out if p["train_price_days"] > 0]
    top = next((p for p in priced if p["storage_plan"]["recommended_mode"] != "hold"), None)
    high_valley = [p for p in priced if p["summary"]["max_valley_prob_pct"] >= 50.0]
    high_peak = [p for p in priced if p["summary"]["max_peak_prob_pct"] >= 50.0]
    high_div = [p for p in provinces_out if (p.get("divergence") or {}).get("level") == "high"]

    result: dict[str, Any] = {
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "target_date": ref_date,
        "dispatch_generated_at": gen_at,
        "dispatch_engine_version": dispatch_payload.get("engine_version"),
        "dispatch_limit_version": dispatch_payload.get("limit_version", ""),
        "dispatch_catalog_version": dispatch_payload.get("catalog_version"),
        "model": dispatch_payload.get("model", model_norm),
        "ensemble_meta": dispatch_payload.get("ensemble_meta"),
        "unit": "元/MWh",
        "province_count": len(provinces_out),
        "priced_count": len(priced),
        "storage_config": {
            "power_mw": power_mw,
            "capacity_mwh": capacity_mwh,
            "round_trip_eff": round_trip_eff,
            "degradation_cost": degradation_cost,
        },
        "national_highlights": {
            "high_valley_count": len(high_valley),
            "high_peak_count": len(high_peak),
            "high_divergence_count": len(high_div),
            "top_arbitrage_province": top["name"] if top else None,
            "top_arbitrage_yuan_mwh": recommended_value(top) if top else None,
        },
        "provinces": provinces_out,
    }
    if area_code and provinces_out:
        result["selected"] = provinces_out[0]

    final_key = (
        *cache_key[:-2],
        verification.db_stamp(data_dir),
        gen_at,
    )
    _FORECAST_CACHE[final_key] = (time.monotonic(), result)
    _FORECAST_CACHE.move_to_end(final_key)
    while len(_FORECAST_CACHE) > _FORECAST_CACHE_MAX:
        _FORECAST_CACHE.popitem(last=False)
    return response_for_batch(result)
