"""只读核查全国台账及代表气象点，不访问外部服务。

在仓库根目录运行 PYTHONPATH=backend python scripts/audit_grid_sampling.py [--weather 目录]
气象目录可使用全景气象接口返回的 wind-*.json 和 cloud-*.json。
参照值为同一张气象场逐站插值的装机加权平均，只检验空间简化误差。
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from app.grid.calibration import _is_offshore_wind, build_node_clusters
from app.grid.catalog import load_grid_catalog
from app.grid.sampling import distance_km
from app.grid.topology import assign_county_to_node, assign_station_to_node


def check_catalog(stations, counties):
    counts = Counter((s["latitude"], s["longitude"]) for s in stations)
    wind = re.compile("风电|风力|风光|wind", re.I)
    solar = re.compile("光伏|太阳能|渔光互补|农光互补|风光|solar", re.I)
    conflicts = []
    for row in stations:
        name = row["name"]
        kind = row["type"]
        own, other = (wind, solar) if kind == "wind" else (solar, wind)
        if other.search(name) and not own.search(name):
            conflicts.append([row["id"], name, kind, row["capacity_kw"] / 1000])
    return {
        "集中式项目": len(stations),
        "不同坐标": len(counts),
        "共享坐标": sum(n > 1 for n in counts.values()),
        "涉及同址项目": sum(n for n in counts.values() if n > 1),
        "区县": len(counties),
        "区县来源": Counter(c.get("data_source") or "未知" for c in counties),
        "区县预警": Counter(c.get("grid_warning") or "未知" for c in counties),
        "名称与类型待核": conflicts,
    }


def grouped(stations, counties):
    groups = defaultdict(list)
    for s in stations:
        kind = "solar_cent" if s["type"] == "solar" else "wind_offshore" if _is_offshore_wind(s) else "wind_onshore"
        groups[assign_station_to_node(s), kind].append((s["latitude"], s["longitude"], s["capacity_kw"] / 1000))
    for c in counties:
        if c["distributed_mw"] > 0:
            groups[assign_county_to_node(c), "solar_dpv"].append((c["latitude"], c["longitude"], c["distributed_mw"]))
    return {k: np.array(rows, dtype=float) for k, rows in groups.items()}


def read_weather(folder: Path):
    result = {}
    for field, keys in (("wind", ("u", "v")), ("cloud", ("scalar",))):
        frames = []
        seen = set()
        for path in sorted(folder.glob(field + "-*.json")):
            grid = json.loads(path.read_text(encoding="utf-8"))
            if grid.get("field") != field or not grid.get("available"):
                raise ValueError(f"气象场无效 {path}")
            identity = (grid["model"], grid["run_time"], grid["valid_time"])
            if identity in seen:
                raise ValueError(f"气象场重复 {identity}")
            seen.add(identity)
            values = np.array([grid[k] for k in keys], dtype=float).reshape(len(keys), grid["height"], grid["width"])
            frames.append((grid, values))
        if not frames:
            raise ValueError(f"缺少气象场 {field}")
        result[field] = frames
    return result


def interpolate(frame, points):
    meta, values = frame
    x = (points[:, 1] - meta["lon0"]) / meta["dx"]
    y = (points[:, 0] - meta["lat0"]) / meta["dy"]
    if np.any((x < 0) | (y < 0) | (x > meta["width"] - 1) | (y > meta["height"] - 1)):
        raise ValueError("台账坐标超出气象场")
    i = np.minimum(x.astype(int), meta["width"] - 2)
    j = np.minimum(y.astype(int), meta["height"] - 2)
    tx, ty = x - i, y - j
    left = values[:, j, i] * (1 - ty) + values[:, j + 1, i] * ty
    right = values[:, j, i + 1] * (1 - ty) + values[:, j + 1, i + 1] * ty
    out = left * (1 - tx) + right * tx
    if not np.isfinite(out).all():
        raise ValueError("采样格点缺测，请改用完整气象场做对照")
    return np.hypot(*out) if len(out) == 2 else out[0]


def measure(groups, bundle, weather):
    distances = defaultdict(list)
    deviations = defaultdict(list)
    grid = bundle["unique_points"]
    for (nid, kind), data in groups.items():
        clusters = bundle["node_clusters"][nid][kind]
        centers = np.array([(*grid[k], mw) for k, _, _, mw in clusters])
        mw = data[:, 2].sum()
        if not np.isclose(mw, centers[:, 2].sum(), atol=1e-6, rtol=1e-10):
            raise ValueError(f"聚类改变装机 {nid} {kind}")
        dist = distance_km(data, centers).min(axis=1)
        label = "分布式" if kind == "solar_dpv" else "集中式"
        distances[label].append(np.column_stack((dist, data[:, 2])))
        if weather:
            wind = kind.startswith("wind")
            for frame in weather["wind" if wind else "cloud"]:
                ref = np.average(interpolate(frame, data), weights=data[:, 2])
                est = np.average(interpolate(frame, centers), weights=centers[:, 2])
                deviations["十米风速米每秒" if wind else "总云量百分点"].append((abs(ref - est), mw))
    result = {"格点": len(grid)}
    for label, series in distances.items():
        dist, cap = np.vstack(series).T
        result[label] = {
            "装机加权平均距离公里": round(float(np.average(dist, weights=cap)), 2),
            "距代表点超过200公里装机占比%": round(float(100 * cap[dist > 200].sum() / cap.sum()), 2),
        }
    for label, pairs in deviations.items():
        delta, weights = np.array(pairs).T
        result[label] = {"组时刻": len(pairs), "装机加权平均绝对偏差": round(float(np.average(delta, weights=weights)), 4)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weather", type=Path, help="可选的逐时气象场目录")
    parser.add_argument("--extra", nargs="+", default=[0, 16, 32, 48], type=int, help="新增代表点预算")
    args = parser.parse_args()
    stations, counties, _, excluded = load_grid_catalog()
    catalog = check_catalog(stations, counties)
    catalog["无效记录"] = excluded
    groups = grouped(stations, counties)
    weather = read_weather(args.weather) if args.weather else {}
    print(json.dumps(catalog, ensure_ascii=False))
    for budget in args.extra:
        bundle = build_node_clusters(stations, counties, extra_points=budget)
        print(json.dumps({"额外预算": budget, **measure(groups, bundle, weather)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
