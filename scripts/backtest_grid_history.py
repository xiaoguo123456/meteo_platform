"""从同一份逐时节点输入重放全年，输出新旧模型逐通道误差与全国缺供、弃电。见 docs/grid-panorama.md。"""
from __future__ import annotations

import argparse
import csv
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np

from app.grid import corridor_history as history
from app.grid import dispatch, topology

STARTS = {"dc_hayu": "2025-06-13", "dc_longlu": "2025-05-08", "dc_ningxiang": "2025-08-20",
          "dc_jinshang": "2025-12-22"}
STORAGE = {2024: (73.76, 168, 58.69), 2025: (136, 351, 65.94)}


def read_inputs(path: Path, year: int):
    expected = np.arange(f"{year}-01-01", f"{year+1}-01-01", dtype="datetime64[h]")
    data = {}
    with np.load(path, allow_pickle=False) as archive:
        times = archive["timestamps"].tolist()
        if times != [str(t) + ":00" for t in expected]:
            raise ValueError("回测时间轴不完整，要求北京时间全年逐小时")
        for key in set(archive.files) - {"timestamps"}:
            field, node = key.split("__")
            value = archive[key]
            shape = () if field == "dpv_red_share" else expected.shape
            if value.shape != shape or not np.isfinite(value).all():
                raise ValueError(f"{key} 节点输入无效")
            data.setdefault(field, {})[node] = float(value) if not shape else value
    return times, data


def grid_nodes(year):
    power, energy, hydro = STORAGE[year]
    nodes = topology.GRID_NODES
    ratios = {k: v / sum(getattr(n, k) for n in nodes)
              for k, v in [("bess_gw", power), ("bess_gwh", energy), ("pumped_hydro_gw", hydro)]}
    ratios["pumped_hydro_gwh"] = ratios["pumped_hydro_gw"]
    return [replace(n, **{k: getattr(n, k) * r for k, r in ratios.items()}) for n in nodes]


def replay(times, data, mode):
    year = int(times[0][:4])
    nodes = grid_nodes(year)
    result = {}
    soc = flow = None
    start = 0
    while start < len(times):
        today = date.fromisoformat(times[start][:10])
        end = min(start + 72, len(times))
        # 投产当天切窗。未投运工程不传递虚构基荷，分阶段投产按双极投运日起算。
        for day in STARTS.values():
            if times[start][:10] < day <= times[end - 1][:10]:
                end = times.index(day + "T00:00")
        edges = []
        for e in topology.GRID_CORRIDORS:
            cid = e.corridor_id
            if e.pending or STARTS.get(cid, "") > today.isoformat():
                continue
            # 两版共用同一张历史网架。去掉当时未公开的功率记录。
            if (cid == "dc_lingshao" and (mode == "v8" or today <= date(2025, 8, 8))
                    or cid == "dc_longlu" or cid == "ac_fj_gd" and today <= date(2024, 5, 11)):
                e = replace(e, observed_forward_mw=0)
            edges.append(e)
        cutoff = date(year + 1, 1, 1) if mode == "prior" else today
        refs = {} if mode == "v8" else history.select(year, before=cutoff)
        args = {k: v if k == "dpv_red_share" else {n: x[start:end] for n, x in v.items()}
                for k, v in data.items()}
        sol = dispatch.solve_dispatch_window(**args, timestamps=times[start:end], history=refs, nodes=nodes,
                                             corridors=edges, initial_soc_mwh=soc, initial_dc_flow_mw=flow)
        soc, flow = sol["end_soc_mwh"], sol["end_dc_flow_mw"]
        for k, arr in sol["corridors"].items():
            result.setdefault(k, np.zeros(len(times)))[start:end] = arr
        for key in ("unserved_mw", "wind_curtail_mw", "solar_cent_curtail_mw", "solar_dpv_curtail_mw"):
            result.setdefault(key, np.zeros(len(times)))[start:end] = sum(n[key] for n in sol["nodes"].values())
        start = end
    return result


def targets(year):
    report, = [r for r in history.BOOK["reports"] if r["year"] == year and
               ("表6" in r["table"] if year == 2024 else "哈渝" in r["values"])]
    names = {**history.SYSTEMS, "dc_hayu": ["哈渝"]}
    return {cid: sum(report["values"][n] for n in group)
            for cid, group in names.items() if set(group) <= report["values"].keys()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--year", type=int, choices=STORAGE, required=True)
    parser.add_argument("--mode", choices=["v8", "prior", "rolling"], required=True)
    opts = parser.parse_args()
    times, data = read_inputs(opts.inputs, opts.year)
    result = replay(times, data, opts.mode)
    # 评分前不读取目标年度的输送量作为模型参数。
    ref = targets(opts.year)
    opts.output.mkdir(exist_ok=True, parents=True)
    dest = opts.output / f"{opts.year}-{opts.mode}"
    np.savez_compressed(dest.with_suffix(".npz"), **result)
    error = 0.
    with dest.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["通道", "官方实绩（亿千瓦时）", "回放电量（亿千瓦时）", "绝对误差（亿千瓦时）"])
        for cid, actual in ref.items():
            estimate = np.abs(result[cid]).sum() / 100000
            error += abs(estimate - actual)
            writer.writerow([cid, actual, round(estimate, 4), round(abs(estimate - actual), 4)])
    curtailed = sum(arr.sum() for k, arr in result.items() if "curtail" in k)
    print(f"{dest.name} 共 {len(ref)} 条，加权绝对误差 {error/sum(ref.values()):.3%}，"
          f"弃电 {curtailed/1e6:.3f} TWh，缺供 {result['unserved_mw'].sum()/1e6:.3f} TWh")


if __name__ == "__main__":
    main()
