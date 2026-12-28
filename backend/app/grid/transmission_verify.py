"""用授权的逐小时实绩核验省间净送受和通道负载。运行方式见 docs/grid-panorama.md。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from . import verification
from .metrics import HIGH_LOADING_PCT
from .topology import GRID_CORRIDORS, GRID_NODES
from .transmission import hour, number


def _read_actuals(path: Path):
    allowed = {"province": {n.province for n in GRID_NODES},
               "corridor": {e.corridor_id for e in GRID_CORRIDORS}}
    dates = defaultdict(dict)
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(f)
        if rows.fieldnames != ["kind", "key", "hour", "flow_mw", "limit_mw", "source"]:
            raise ValueError("实绩表列名或顺序错误")
        for row in rows:
            if None in row or None in row.values():
                raise ValueError(f"实绩表第 {rows.line_num} 行列数错误")
            kind, key = row["kind"], row["key"]
            ts = hour(row["hour"])
            flow, limit = number(row["flow_mw"]), number(row["limit_mw"])
            if (key not in allowed.get(kind, ()) or not row["source"].strip() or flow is None
                    or (limit is not None and (kind != "corridor" or limit < 0 or (limit == 0 and flow != 0)))):
                raise ValueError(f"实绩表第 {rows.line_num} 行对象、来源、潮流或限额错误")
            day = dates[ts.date().isoformat()]
            k = kind, key, ts.hour
            if k in day:
                raise ValueError(f"实绩表第 {rows.line_num} 行重复")
            day[k] = flow, limit
    return dates


def _score(samples, deadband):
    deviation = [pred - obs for pred, obs, _, _ in samples]
    hits = [pred * obs > 0 and abs(pred) > deadband for pred, obs, _, _ in samples if abs(obs) > deadband]
    events = [(load >= HIGH_LOADING_PCT, abs(obs) * 100 >= HIGH_LOADING_PCT * limit)
              for _, obs, load, limit in samples if load is not None and limit]
    tp = sum(pred and actual for pred, actual in events)
    predicted = sum(pred for pred, _ in events)
    actual = sum(obs for _, obs in events)
    return {
        "匹配小时数": len(samples),
        "平均绝对误差MW": round(sum(map(abs, deviation)) / len(samples), 2),
        "平均偏差MW": round(sum(deviation) / len(samples), 2),
        "方向样本数": len(hits),
        "方向命中率": round(sum(hits) / len(hits), 4) if hits else None,
        "高载可评小时数": len(events), "高载命中数": tp, "高载漏报数": actual - tp, "高载误报数": predicted - tp,
        "高载准确率": round(tp / predicted, 4) if predicted else None,
        "高载召回率": round(tp / actual, 4) if actual else None,
    }


def evaluate(data_dir: Path, path: Path, deadband: float = 10.0) -> dict:
    if not math.isfinite(deadband) or deadband < 0:
        raise ValueError("方向死区应为非负有限值")
    dates = _read_actuals(path)
    count = sum(map(len, dates.values()))
    groups = defaultdict(list)
    report = {"实绩小时数": count, "方向死区MW": deadband, "分组": []}
    if not dates or not verification._db_path(data_dir).is_file():
        return report
    verification.initialize(data_dir)
    with verification._db(data_dir) as db:
        for date, day in dates.items():
            for row in db.execute("SELECT * FROM d1_transmission WHERE target_date=?", (date,)):
                data = json.loads(row["hours_json"])
                for (kind, key, i), (flow, limit) in day.items():
                    if key not in data[kind]:
                        continue
                    pred, loading = data[kind][key][i]
                    for name in (key, "全部"):
                        groups[row["engine_version"], row["model"], kind, name].append(
                            (pred * 1000, flow, loading, limit))
    for (version, model, kind, key), samples in sorted(groups.items()):
        report["分组"].append({"引擎": version, "模式": model, "类型": kind, "对象": key,
                              **_score(samples, deadband)})
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actuals", type=Path, help="实绩表 CSV")
    parser.add_argument("--data-dir", type=Path, required=True, help="含 grid_verification.sqlite 的目录")
    parser.add_argument("--deadband", type=float, default=10, help="方向死区，单位 MW")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.data_dir, args.actuals, args.deadband), ensure_ascii=False, indent=2))
