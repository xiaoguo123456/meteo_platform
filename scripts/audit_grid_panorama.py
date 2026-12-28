"""离线回放全景图调度快照，核查网络、储能、功率和通道负载，不访问外部服务。

在仓库根目录执行 PYTHONPATH=backend python scripts/audit_grid_panorama.py 快照文件...
传入四份单模型快照并指定 --sensitivity，可在共同的 48 小时窗口比较约束变化。
旧快照以分布式光伏利用量近似可用量，常规机组采用气候基线。
回放检验约束，无法替代逐时实测精度验证。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from app.grid.dispatch import DispatchParams, compute_conventional_bounds_mw, solve_dispatch_window
from app.grid.transmission import Constraint, at, baseline, instant, normal_capacity
from app.grid.metrics import HIGH_LOADING_PCT, corridor_metrics
from app.grid.topology import GRID_CORRIDORS, GRID_NODES
from app.grid.verification import _PRIOR_MODEL_WEIGHTS


def audit_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    old_overlap = 0
    missed = 0
    for node in payload["nodes"]:
        h = node["hourly"]
        old_overlap += int(np.count_nonzero(
            (np.asarray(h["storage_chg_gw"]) > .01) & (np.asarray(h["storage_dis_gw"]) > .01)
        ))
    for c in payload["corridors"]:
        flows = np.array(c["hourly_gw"])
        metrics = corridor_metrics(c, flows, payload["times"])
        forward = np.full(len(flows), c["eff_cap_gw"], dtype=float)
        for op in c.get("operations", []):
            if op.get("forward_gw") is not None:
                forward[op["index"]] = op["forward_gw"]
        forward_only = np.divide(np.abs(flows) * 100, forward, out=np.full_like(forward, np.nan), where=forward > 0)
        missed += int(np.count_nonzero(
            (forward_only < HIGH_LOADING_PCT) & (np.asarray(metrics["hourly_loading_pct"], dtype=float) >= HIGH_LOADING_PCT)
        ))
    return {
        "模型": payload["model"],
        "起点": payload["times"][0],
        "快照中充放均超过10MW的节点小时": old_overlap,
        "仅按正向限额漏计的高载通道小时": missed,
    }


def stress_case(payload: dict[str, Any], scale: float, *, window: slice = slice(None),
                changes: frozenset[str] = frozenset(), extra: float = 0.0) -> dict[str, Any]:
    times = payload["times"][window]
    hourly = {n["node_id"]: n["hourly"] for n in payload["nodes"]}
    params = DispatchParams()
    # 增加可用能力时不赠送额外初始电量，并固定直流的绝对最低送电量和爬坡上限。
    initial = {n.node_id: .35 * (n.bess_gwh + n.pumped_hydro_gwh) * 1000 * params.storage_avail for n in GRID_NODES}
    if "storage" in changes:
        params.storage_avail *= 1 + extra
    corridors = [
        replace(c, cap_mw=c.cap_mw * (1 + extra), rev_cap_mw=c.rev_cap_mw * (1 + extra),
                min_flow_ratio=c.min_flow_ratio / (1 + extra), ramp_ratio_per_h=c.ramp_ratio_per_h / (1 + extra))
        if c.kind in changes or c.corridor_id in changes else c for c in GRID_CORRIDORS
    ]

    def get(field: str, factor: float = 1.0) -> dict[str, np.ndarray]:
        return {n.node_id: np.asarray(hourly[n.node_id][field])[window] * (1000.0 * factor) for n in GRID_NODES}

    limits = {}
    positions = {original: i for i, original in enumerate(range(len(payload["times"]))[window])}
    for edge in payload["corridors"]:
        for row in edge.get("operations", []):
            if row["index"] not in positions:
                continue
            fwd, rev, plan = [row[k] * 1000 if row.get(k) is not None else None
                              for k in ("forward_gw", "reverse_gw", "plan_gw")]
            limits.setdefault(edge["corridor_id"], {})[positions[row["index"]]] = Constraint(
                fwd, rev, plan, instant(row["published_at"]), "快照")
    load = get("load_gw")
    solar = get("solar_avail_gw", scale)
    exact_dpv = all("dpv_avail_gw" in h for h in hourly.values())
    dpv = get("dpv_avail_gw" if exact_dpv else "dpv_actual_gw", scale)
    dpv = {k: np.minimum(dpv[k], solar[k]) for k in solar}
    central = {k: np.maximum(0.0, solar[k] - dpv[k]) for k in solar}
    must, capacity = compute_conventional_bounds_mw(times, load, params=params)
    sol = solve_dispatch_window(
        timestamps=times, loads_mw=load, wind_avail_mw=get("wind_avail_gw", scale),
        solar_cent_avail_mw=central, solar_dpv_avail_mw=dpv,
        must_run_mw=must, conv_max_mw=capacity,
        dpv_red_share={n["node_id"]: n.get("dpv_red_share_pct", 0) / 100 for n in payload["nodes"]},
        params=params, corridors=corridors, initial_soc_mwh=initial, constraints=limits,
    )
    error = 0.0
    overlap = 0
    net = np.zeros(len(times))
    losses = np.zeros_like(net)
    unserved = 0.0
    curtailed = 0.0
    eta = params.storage_rte ** .5
    for node in GRID_NODES:
        n = sol["nodes"][node.node_id]
        cap_mwh = (node.bess_gwh + node.pumped_hydro_gwh) * 1000 * params.storage_avail
        if cap_mwh > 1:
            soc = initial[node.node_id] + np.cumsum(eta * n["storage_chg_mw"] - n["storage_dis_mw"] / eta)
            if min(soc) < .08 * cap_mwh - 1e-4 or max(soc) > .95 * cap_mwh + 1e-4:
                raise ValueError(f"{node.name} 储能电量越限")
            if abs(soc[-1] - sol["end_soc_mwh"][node.node_id]) > 1e-4:
                raise ValueError(f"{node.name} 储能末值与逐时积分不一致")
        overlap += int(np.count_nonzero((n["storage_chg_mw"] > 1e-5) & (n["storage_dis_mw"] > 1e-5)))
        residual = (
            n["wind_actual_mw"] + n["solar_cent_actual_mw"] + n["solar_dpv_actual_mw"]
            + n["conv_mw"] + n["unserved_mw"] + n["storage_dis_mw"] - n["storage_chg_mw"]
            - n["net_export_mw"] - n["load_mw"]
        )
        error = max(error, float(np.max(np.abs(residual))))
        net += n["net_export_mw"]
        unserved += float(np.sum(n["unserved_mw"]))
        curtailed += sum(float(np.sum(n[k])) for k in ("wind_curtail_mw", "solar_cent_curtail_mw", "solar_dpv_curtail_mw"))
    for c in corridors:
        f = sol["corridors"][c.corridor_id]
        losses += np.abs(f) * c.loss_rate
        base = baseline(c, params)
        series = limits.get(c.corridor_id, {})
        fwd, rev = np.array([at(base, series.get(i)) for i in range(len(f))]).T
        if (f > fwd + 1e-4).any() or (-f > rev + 1e-4).any():
            raise ValueError(f"{c.name} 越限")
        if c.kind == "uhvdc":
            normal = normal_capacity(c, params)[0]
            floor = np.minimum(fwd, normal) * c.min_flow_ratio
            ramp = (normal or c.cap_mw) * min(1.0, c.ramp_ratio_per_h * params.uhvdc_ramp_scale)
            for i, record in series.items():
                if record.plan is not None:
                    floor[i] = min(floor[i], max(0, record.plan))
            for i in range(1, len(f)):
                floor[i] = min(floor[i], floor[i-1] + ramp)
            if (f < floor - 1e-4).any():
                raise ValueError(f"{c.name} 未满足最低送电要求")
            if (np.diff(f) > ramp + 1e-4).any() or (-np.diff(f) > np.maximum(ramp, -np.diff(fwd)) + 1e-4).any():
                raise ValueError(f"{c.name} 爬坡越限")
    loss_error = float(np.max(np.abs(net - losses)))
    if error > 1e-4 or loss_error > 1e-4 or overlap:
        raise ValueError(f"物理校验未通过，节点残差 {error} MW，线损残差 {loss_error} MW，充放冲突 {overlap}")
    result = {
        "模型": payload["model"], "风光倍率": scale, "方向重求次数": sol["direction_resolves"],
        "同充同放节点小时": overlap, "节点最大残差MW": error, "线损最大残差MW": loss_error,
        "弃电GWh": round(curtailed / 1000, 3), "线损GWh": round(float(np.sum(losses)) / 1000, 3),
        "缺供GWh": round(unserved / 1000, 3),
        "储能损耗GWh": sol["diagnostics"]["storage_loss_gwh"],
        "储备缺额GWh": sol["diagnostics"]["reserve_shortfall_gwh"],
        "紧急深调GWh": sol["diagnostics"]["must_run_reduction_gwh"],
        "分布式可用量": "原值" if exact_dpv else "利用量近似",
    }
    if window != slice(None):
        result["常规电量GWh"] = sum(float(n["conv_mw"].sum()) for n in sol["nodes"].values()) / 1000
        result["储能电量变化GWh"] = sum(v - initial[k] for k, v in sol["end_soc_mwh"].items()) / 1000
    return result


def sensitivity(payloads: list[dict[str, Any]], *, estimates: bool = False) -> dict[str, Any]:
    """同窗、同权重、同初始电量，只改变一组约束，最后另做联合情景。"""
    by_model = {p["model"]: p for p in payloads}
    if len(by_model) != len(payloads) or by_model.keys() != _PRIOR_MODEL_WEIGHTS.keys():
        raise ValueError("敏感性比较需要四份不同实际来源的单模型快照")
    if len({(p.get("catalog_version"), p.get("engine_version"), p.get("limit_version")) for p in payloads}) > 1:
        raise ValueError("请使用相同台账和引擎版本的快照")
    if any(c.get("operations") for p in payloads for c in p["corridors"]):
        raise ValueError("敏感性重算仅适用无分时运行资料的基线快照")
    times = {m: [datetime.fromisoformat(t) for t in p["times"]] for m, p in by_model.items()}
    start = max(t[0] for t in times.values())
    target = [start + timedelta(hours=i) for i in range(48)]
    windows = {}
    for model, ts in times.items():
        if start not in ts or ts[ts.index(start):ts.index(start) + 48] != target:
            raise ValueError(f"{model} 缺少共同的连续 48 个小时")
        windows[model] = slice(ts.index(start), ts.index(start) + 48)

    def run(changes=frozenset(), extra=0.0):
        return {m: stress_case(p, 1.0, window=windows[m], changes=changes, extra=extra) for m, p in by_model.items()}

    def avg(reports, key):
        return sum(weight * reports[m][key] for m, weight in _PRIOR_MODEL_WEIGHTS.items())

    base = run()
    if estimates:
        kinds = {c.corridor_id: {c.corridor_id} for c in GRID_CORRIDORS if c.basis.endswith("估算")}
        kinds["所有估值"] = set.union(*kinds.values())
    else:
        kinds = {"省内断面": {"intra_section"}, "省间联络": {"ac_tie"}, "直流送电": {"uhvdc"}, "储能": {"storage"}}
        kinds["四项同时"] = set.union(*kinds.values())
    rows = []
    for pct in ((-15, 15) if estimates else (5, 10, 15)):
        for name, kinds_changed in kinds.items():
            res = run(frozenset(kinds_changed), pct / 100)
            diffs = {m: round(base[m]["弃电GWh"] - res[m]["弃电GWh"], 3) for m in base}
            delta = {}
            for key in ("弃电GWh", "常规电量GWh", "缺供GWh", "线损GWh", "储能损耗GWh", "储能电量变化GWh"):
                delta[key] = avg(base, key) - avg(res, key)
            # 弃电减少量应能分解为常规出力、缺供、损耗、末端库存的变化。各分项已取三位小数。
            residual = (delta["弃电GWh"] - delta["常规电量GWh"] - delta["缺供GWh"]
                        + delta["线损GWh"] + delta["储能损耗GWh"] + delta["储能电量变化GWh"])
            if abs(residual) > .005:
                raise ValueError(f"{name} 电量变化未闭合")
            rows.append({
                "情景": name, "相对增加%": pct, "弃电减少GWh": round(delta["弃电GWh"], 3),
                "常规电量减少GWh": round(delta["常规电量GWh"], 3),
                "损耗增加GWh": round(-delta["线损GWh"] - delta["储能损耗GWh"], 3),
                "期末电量增加GWh": round(-delta["储能电量变化GWh"], 3),
                "缺供减少GWh": round(delta["缺供GWh"], 3),
                "分模式弃电减少GWh": diffs,
            })
    return {
        "起点": start.isoformat(), "终点": target[-1].isoformat(), "模式权重": _PRIOR_MODEL_WEIGHTS,
        "基准弃电GWh": round(avg(base, "弃电GWh"), 3), "基准缺供GWh": round(avg(base, "缺供GWh"), 3),
        "情景对照": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path, help="调度接口的本地 JSON 快照")
    parser.add_argument("--scales", type=float, nargs="+", default=[1, 1.4, 2], help="风光出力倍率")
    parser.add_argument("--sensitivity", action="store_true", help="共同 48 小时内分组提高可用能力 5%、10%、15%")
    parser.add_argument("--estimate-risk", action="store_true", help="共同 48 小时内逐条扰动估算通道能力 ±15%")
    args = parser.parse_args()
    if args.sensitivity or args.estimate_risk:
        inputs = [json.loads(p.read_text(encoding="utf-8")) for p in args.paths]
        print(json.dumps(sensitivity(inputs, estimates=args.estimate_risk), ensure_ascii=False))
        raise SystemExit(0)
    for path in args.paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        print(json.dumps(audit_snapshot(data), ensure_ascii=False))
        for scenario in args.scales:
            print(json.dumps(stress_case(data, scenario), ensure_ascii=False))
