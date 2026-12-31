"""按装机与空间离散程度分配额外的代表气象点，不跨调度节点或电源类型。"""

from __future__ import annotations

import heapq
from typing import Any

import numpy as np

Group = tuple[str, str]
Point = tuple[float, float, float]  # 纬度、经度、兆瓦
Cluster = tuple[str, float, float, float]


def snap(lat: float, lon: float, step: float = 0.25) -> tuple[str, tuple[float, float]]:
    inv = 1.0 / step
    la, lo = round(lat * inv) / inv, round(lon * inv) / inv
    return f"{la:.2f},{lo:.2f}", (la, lo)


def distance_km(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """场站到同组候选格点的球面距离矩阵，输入前两列依次为纬度、经度。"""
    lat, lon = np.radians(a[:, :2]).T
    la, lo = np.radians(b[:, :2]).T
    half = np.sin((lat[:, None] - la) / 2) ** 2
    half += np.cos(lat[:, None]) * np.cos(la) * np.sin((lon[:, None] - lo) / 2) ** 2
    return 12742.0 * np.arcsin(np.sqrt(np.clip(half, 0, 1)))


def _candidate(points: list[Point], clusters: list[Cluster]) -> tuple[float, list[Cluster]] | None:
    """增设一个中心，用实际取天气的 0.25° 模式原生格点评估装机加权距离，拒绝退化或空簇。"""
    if not clusters or len(points) <= len(clusters):
        return None
    data = np.asarray(points, dtype=float)
    weights = data[:, 2]
    centers = np.array([snap(lat, lon)[1] for _, lat, lon, _ in clusters])
    original = distance_km(data, centers).min(axis=1)
    if original.max() < 35:
        return None
    # 以距离平方乘装机最远的一组为新中心，在 0.25° 模式格点上迭代到稳定。
    idx = int((original ** 2 * weights).argmax())
    centers = np.vstack((centers, snap(*data[idx, :2])[1]))
    for _ in range(12):
        distances = distance_km(data, centers)
        assignment = distances.argmin(axis=1)
        mw = np.bincount(assignment, weights=weights, minlength=len(centers))
        if np.any(mw <= 0):
            return None
        centroid = np.column_stack([
            np.bincount(assignment, weights=weights * data[:, j]) / mw for j in (0, 1)
        ])
        snapped = np.round(centroid * 4.0) / 4.0
        if np.array_equal(snapped, centers):
            break
        centers = snapped
    else:
        return None
    refined = distances.min(axis=1)
    gain = float(weights @ (original ** 2 - refined ** 2))
    if gain <= 0 or weights @ refined > weights @ original:
        return None
    return gain, [
        (snap(lat, lon)[0], float(lat), float(lon), float(total))
        for (lat, lon), total in zip(centroid, mw)
    ]


def refine_grid(
    groups: dict[Group, list[Point]],
    nodes: dict[str, dict[str, Any]],
    grid: dict[str, tuple[float, float]],
    budget: int,
) -> None:
    """优先细分对全国加权平方距离改善最大的组，实际新增格点数也不得超过预算。"""
    if budget <= 0:
        return
    offers: list[tuple[float, Group, list[Cluster]]] = []
    # 保留当前中心被其他节点、技术或负荷中心共用的情况。
    refs = {key: 0 for key in grid}
    for node in nodes.values():
        refs[node["load_key"]] = refs.get(node["load_key"], 0) + 1
        for key, *_ in node.get("load_clusters") or ():
            refs[key] = refs.get(key, 0) + 1
    for nid, kind in groups:
        for key, *_ in nodes[nid][kind]:
            refs[key] = refs.get(key, 0) + 1

    def offer(group: Group) -> None:
        nid, kind = group
        result = _candidate(groups[group], nodes[nid][kind])
        if result:
            gain, clusters = result
            heapq.heappush(offers, (-gain, group, clusters))

    for group in groups:
        offer(group)
    limit = len(grid) + budget
    while offers and budget > 0:
        _, group, new = heapq.heappop(offers)
        nid, kind = group
        proposed = refs.copy()
        for key, *_ in nodes[nid][kind]:
            proposed[key] -= 1
        for key, *_ in new:
            proposed[key] = proposed.get(key, 0) + 1
        if sum(n > 0 for n in proposed.values()) > limit:
            continue
        refs = proposed
        nodes[nid][kind] = new
        for key, lat, lon, _ in new:
            grid[key] = snap(lat, lon)[1]
        budget -= 1
        offer(group)
    for key, count in refs.items():
        if not count and key in grid:
            del grid[key]
