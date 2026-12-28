"""单模型和融合预报共用的调度指标、方向限额与预警口径。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from .topology import GRID_CORRIDORS

_CORRIDORS = {c.corridor_id: c for c in GRID_CORRIDORS}
HIGH_LOADING_PCT = 90.0


def complete_physical_day(rows: Any) -> bool:
    """训练、预测和复盘同用完整交易日，关键输入缺测时不能填造一条曲线。"""
    if not isinstance(rows, list) or len(rows) != 24:
        return False
    required = ("load_gw", "net_load_gw", "re_avail_gw", "re_curtail_gw")
    optional = ("re_actual_gw", "price_stress", "price_stress_spread", "net_load_spread_gw",
                "price_p10", "price_p50", "price_p90")
    hours = set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("hour")) is not int:
            return False
        hours.add(row["hour"])
        for key in (*required, *optional):
            value = row.get(key)
            if value is None and key in optional:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return False
        if row["load_gw"] <= 0 or row["re_avail_gw"] < 0 or row["re_curtail_gw"] < 0:
            return False
    return hours == set(range(24))


def _r2(val: float) -> float:
    return round(float(val), 2)


def _r1(val: float) -> float:
    return round(float(val), 1)


def risk_from_util(util_pct: float, peak_curtail_gw: float, cap_gw: float) -> str:
    if util_pct < 86.0 or (cap_gw > 1.0 and peak_curtail_gw >= max(1.5, cap_gw * 0.14)):
        return "high"
    if util_pct < 95.0 or (cap_gw > 1.0 and peak_curtail_gw >= max(0.4, cap_gw * 0.05)):
        return "medium"
    return "low"


def summarize_rows(base_summary: dict[str, Any], series_rows: list[dict[str, Any]]) -> dict[str, Any]:
    w_cap = float(base_summary.get("wind_cap_gw") or 0.0)
    s_cap = float(base_summary.get("solar_cap_gw") or 0.0)
    load_gwh = sum(r["load_gw"] for r in series_rows)
    wa_gwh = sum(r["wind_avail_gw"] for r in series_rows)
    wact_gwh = sum(r["wind_actual_gw"] for r in series_rows)
    wcurt_gwh = sum(r["wind_curtail_gw"] for r in series_rows)
    sa_gwh = sum(r["solar_avail_gw"] for r in series_rows)
    sact_gwh = sum(r["solar_actual_gw"] for r in series_rows)
    scurt_gwh = sum(r["solar_curtail_gw"] for r in series_rows)
    re_avail_gwh = wa_gwh + sa_gwh
    re_act_gwh = wact_gwh + sact_gwh
    re_curt_gwh = max(0.0, re_avail_gwh - re_act_gwh)
    w_util = 100.0 if wa_gwh <= 0.05 else min(100.0, wact_gwh / wa_gwh * 100.0)
    s_util = 100.0 if sa_gwh <= 0.05 else min(100.0, sact_gwh / sa_gwh * 100.0)
    re_util = 100.0 if re_avail_gwh <= 0.05 else min(100.0, re_act_gwh / re_avail_gwh * 100.0)
    peak_curt_row = max(series_rows, key=lambda r: r["re_curtail_gw"])
    net_loads = [r["net_load_gw"] for r in series_rows]
    max_nl_ramp = max((net_loads[t] - net_loads[t - 1] for t in range(1, len(net_loads))), default=0.0)
    return {
        "wind_cap_gw": _r2(w_cap),
        "solar_cap_gw": _r2(s_cap),
        "total_re_cap_gw": _r2(w_cap + s_cap),
        "load_gwh": _r1(load_gwh),
        "peak_load_gw": _r2(max(r["load_gw"] for r in series_rows)),
        "wind_avail_gwh": _r1(wa_gwh),
        "wind_actual_gwh": _r1(wact_gwh),
        "wind_curtail_gwh": _r1(wcurt_gwh),
        "wind_util_pct": _r1(w_util),
        "solar_avail_gwh": _r1(sa_gwh),
        "solar_actual_gwh": _r1(sact_gwh),
        "solar_curtail_gwh": _r1(scurt_gwh),
        "solar_util_pct": _r1(s_util),
        "re_avail_gwh": _r1(re_avail_gwh),
        "re_actual_gwh": _r1(re_act_gwh),
        "re_curtail_gwh": _r1(re_curt_gwh),
        "re_util_pct": _r1(re_util),
        "re_share_pct": _r1(re_act_gwh / max(load_gwh, 0.1) * 100.0),
        "curtail_hours": sum(1 for r in series_rows if r["re_curtail_gw"] >= 0.08),
        "peak_curtail_gw": _r2(peak_curt_row["re_curtail_gw"]),
        "peak_curtail_time": peak_curt_row["time"],
        "peak_curtail_index": series_rows.index(peak_curt_row),
        "unserved_gwh": _r2(sum(r.get("unserved_gw", 0.0) for r in series_rows)),
        "storage_charge_gwh": _r1(sum(r["storage_chg_gw"] for r in series_rows)),
        "storage_discharge_gwh": _r1(sum(r["storage_dis_gw"] for r in series_rows)),
        "net_export_gwh": _r1(sum(r.get("net_export_gw", 0.0) for r in series_rows)),
        "min_net_load_gw": _r2(min(net_loads)),
        "max_net_load_gw": _r2(max(net_loads)),
        "max_net_load_ramp_gw": _r2(max_nl_ramp),
        "risk_level": risk_from_util(re_util, peak_curt_row["re_curtail_gw"], w_cap + s_cap),
    }


def corridor_metrics(
    base: dict[str, Any], flows_gw: np.ndarray, times: list[str],
) -> dict[str, Any]:
    """用送电方向的有效容量算负载率。兼容没有反向限额的旧快照。"""
    flows_gw = np.asarray(flows_gw, dtype=float)
    if len(flows_gw) != len(times) or not times or not np.all(np.isfinite(flows_gw)):
        raise ValueError(f"通道 {base['corridor_id']} 缺少有效逐时潮流")
    fwd = float(base["eff_cap_gw"])
    rev = base.get("eff_rev_cap_gw")
    if rev is None:
        edge = _CORRIDORS.get(base["corridor_id"])
        if not edge and np.any(flows_gw < -1e-6):
            raise ValueError(f"通道 {base['corridor_id']} 缺少反向限额")
        rev = fwd * edge.rev_cap_mw / (edge.previous_mw or edge.cap_mw) if edge else 0.0
    rev = float(rev)
    if fwd < 0 or rev < 0:
        raise ValueError(f"通道 {base['corridor_id']} 的潮流与限额方向不符")
    capacities = np.where(flows_gw < -1e-6, rev, fwd)
    for item in base.get("operations", []):
        i = item["index"]
        key = "reverse_gw" if flows_gw[i] < -1e-6 else "forward_gw"
        if item.get(key) is not None:
            capacities[i] = item[key]
        elif "normal_cap_gw" in base and capacities[i] > 0:
            # 与调度求解的缺省限额保持一致，旧快照仍沿用当时的参数。
            plan = item.get("plan_gw") or 0.
            capacities[i] = max(capacities[i], -plan if key == "reverse_gw" else plan)
    if np.any(capacities < 0) or np.any((capacities == 0) & (np.abs(flows_gw) > 1e-6)):
        raise ValueError(f"通道 {base['corridor_id']} 潮流与逐时方向限额不符")
    # v5 快照的潮流四舍五入到 0.01 GW，只有半个末位以内的舍入超限可以归到限额。
    if base.get("eff_rev_cap_gw") is None:
        over = np.abs(flows_gw) - capacities
        flows_gw = np.where((over > 0) & (over <= 0.00500001), np.sign(flows_gw) * capacities, flows_gw)
    active = capacities > 0
    ratios = np.round(np.divide(np.abs(flows_gw), capacities, out=np.zeros_like(flows_gw), where=active) * 100, 2)
    peak = int(np.argmax(np.where(active, ratios, -1)))
    return {
        **base,
        "eff_cap_gw": round(fwd, 4),
        "eff_rev_cap_gw": round(rev, 4),
        "net_gwh": _r1(np.sum(flows_gw)),
        "peak_gw": _r2(np.max(np.abs(flows_gw))),
        "avg_loading_pct": _r1(np.mean(ratios[active])) if active.any() else None,
        "peak_loading_pct": float(ratios[peak]) if active.any() else None,
        "peak_time": times[peak] if active.any() else None,
        "peak_index": peak,
        "congested_hours": int(np.sum(ratios >= HIGH_LOADING_PCT)),
        "hourly_gw": np.round(flows_gw, 4).tolist(),
        "hourly_loading_pct": [float(v) if enabled else None for v, enabled in zip(ratios, active)],
    }


def dispatch_alerts(
    nodes_out: list[dict[str, Any]], corridors_out: list[dict[str, Any]], hours: int,
) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for n_entry in sorted(nodes_out, key=lambda n: -n["re_curtail_gwh"]):
        if n_entry["peak_curtail_gw"] < 0.35 and n_entry["re_curtail_gwh"] < 1.5:
            continue
        nid = n_entry["node_id"]
        pk_idx = int(n_entry["peak_curtail_index"])
        # 同时高载不一定是弃电的成因，不作因果归因。
        out_corrs = [
            c for c in corridors_out
            if (c["from_node"] == nid and c["hourly_gw"][pk_idx] > 0.1)
            or (c["to_node"] == nid and c["hourly_gw"][pk_idx] < -0.1)
        ]
        bottleneck = max(out_corrs, key=lambda c: c["hourly_loading_pct"][pk_idx], default=None)
        b_note = ""
        if bottleneck and bottleneck["hourly_loading_pct"][pk_idx] >= 80:
            b_load = bottleneck["hourly_loading_pct"][pk_idx]
            b_note = f"，同期送出通道「{bottleneck['name']}」负载率 {b_load:.0f}%"
        else:
            bottleneck = None
        sev = "high" if n_entry["risk_level"] == "high" else "medium"
        alerts.append(
            {
                "id": f"curtail:{nid}",
                "kind": "curtailment",
                "severity": sev,
                "region": n_entry["region"],
                "node_id": nid,
                "node_name": n_entry["name"],
                "corridor_id": bottleneck["corridor_id"] if bottleneck else None,
                "time": n_entry["peak_curtail_time"],
                "time_index": pk_idx,
                "curtail_gw": n_entry["peak_curtail_gw"],
                "curtail_gwh": n_entry["re_curtail_gwh"],
                "util_pct": n_entry["re_util_pct"],
                "title": f"{n_entry['name']} 预计弃电峰值 {n_entry['peak_curtail_gw']:.2f} GW",
                "detail": f"未来 {hours}h 累计弃电 {n_entry['re_curtail_gwh']:.1f} GWh（利用率 {n_entry['re_util_pct']:.1f}%）{b_note}",
            }
        )
    for c_entry in corridors_out:
        if c_entry["congested_hours"] < 4 or c_entry["peak_loading_pct"] < 92.0:
            continue
        flow = c_entry["hourly_gw"][c_entry["peak_index"]]
        sender = "to" if flow < 0 else "from"
        alerts.append(
            {
                "id": f"congestion:{c_entry['corridor_id']}",
                "kind": "congestion",
                "severity": "high" if c_entry["congested_hours"] >= 16 else "medium",
                "region": c_entry[f"{sender}_region"],
                "node_id": c_entry[f"{sender}_node"],
                "node_name": c_entry[f"{sender}_name"],
                "corridor_id": c_entry["corridor_id"],
                "time": c_entry["peak_time"],
                "time_index": c_entry["peak_index"],
                "loading_pct": c_entry["peak_loading_pct"],
                "congested_hours": c_entry["congested_hours"],
                "title": f"{c_entry['name']} 持续高载",
                "detail": f"最高负载时潮流 {abs(flow):.2f} GW（有效负载率 {c_entry['peak_loading_pct']:.0f}%），未来 {hours}h 高载 {c_entry['congested_hours']} 小时",
            }
        )
    alerts.sort(key=lambda a: (0 if a["severity"] == "high" else 1, -(a.get("curtail_gwh") or 0.0), -(a.get("congested_hours") or 0)))
    return alerts[:12]


def boundary_exchange(ids, corridors: list[dict], hours: int) -> np.ndarray:
    """按边界汇总，外送取送端功率，受入取扣损后功率，内部线路不参与。"""
    net = np.zeros(hours)
    members = set(ids)
    for c in corridors:
        start, end = c["from_node"] in members, c["to_node"] in members
        if start == end:
            continue
        power = np.asarray(c["hourly_gw"], dtype=float)
        if end:
            power = -power
        net += power - np.minimum(0, power) * (c["loss_pct"] / 100)
    return net


def province_exchange(nodes: list[dict], corridors: list[dict], hours: int) -> dict[str, list[float]]:
    if not corridors or any("loss_pct" not in c for c in corridors):
        return {}
    groups = {}
    for n in nodes:
        groups.setdefault(n["province"], []).append(n["node_id"])
    return {p: boundary_exchange(ids, corridors, hours).round(5).tolist() for p, ids in groups.items()}
