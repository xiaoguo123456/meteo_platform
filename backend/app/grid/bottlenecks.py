"""按通道重求整个预测窗，分开报告缺供、弃电和相对目标值变化。"""
from __future__ import annotations

import logging

import numpy as np
from scipy import sparse

log = logging.getLogger(__name__)


class DispatchLP:
    """每个调度任务独占求解器，重复利用单纯形基，不共享跨批次状态。"""

    def __init__(self, cost, lb, ub, a_eq, b_eq, a_ub, b_ub):
        import highspy as hs

        self.solver = h = hs.Highs()
        h.setOptionValue("output_flag", False)
        # 用 parallel=off 保持单线程单纯形，避免同进程 scipy.linprog 已初始化全局调度器时 threads=1 触发 kError
        h.setOptionValue("parallel", "off")
        h.setOptionValue("solver", "simplex")
        model = hs.HighsLp()
        a = sparse.vstack((a_eq, a_ub), format="csc") if a_ub is not None else a_eq
        model.num_row_, model.num_col_ = a.shape
        model.col_cost_, model.col_lower_, model.col_upper_ = cost, lb, ub
        model.row_lower_ = np.r_[b_eq, np.full(a.shape[0] - len(b_eq), -np.inf)]
        model.row_upper_ = np.r_[b_eq, b_ub] if b_ub is not None else b_eq
        model.a_matrix_.format_ = hs.MatrixFormat.kColwise
        model.a_matrix_.start_, model.a_matrix_.index_, model.a_matrix_.value_ = a.indptr, a.indices, a.data
        if h.passModel(model) == hs.HighsStatus.kError:
            raise RuntimeError("无法载入调度模型")
        self.lb = lb
        self.ub = ub.copy()

    def solve(self, upper):
        import highspy as hs

        h = self.solver
        # 每次相对完整基准更新差异，包括撤销上一条通道的试验。
        idx = np.flatnonzero(self.ub != upper).astype(np.int32)
        if idx.size:
            if h.changeColsBounds(len(idx), idx, self.lb[idx], upper[idx]) != hs.HighsStatus.kOk:
                raise RuntimeError("更新调度边界失败")
            self.ub[idx] = upper[idx]
        if h.run() == hs.HighsStatus.kError or h.getModelStatus() != hs.HighsModelStatus.kOptimal:
            raise RuntimeError("调度未取得最优解，" + h.modelStatusToString(h.getModelStatus()))
        return h.getSolution()


def evaluate(lp, *, x, dual, upper, offsets, pairs, corridors, reverse, n_nodes):
    """固定基准互斥选择、爬坡、计划、初末储备规则，单独提高一条走廊非零上限 10%。"""
    re, dpv, uns, fwd, rev = offsets
    steps, stride = x.shape
    size = steps * stride
    ub = upper[:size].reshape(x.shape)
    prices = -np.asarray(dual[:size]).reshape(x.shape)
    base_cost = lp.solver.getObjectiveValue()
    result = {}

    def totals(matrix):
        def total(start):
            return matrix[:, start:start+n_nodes].sum()
        return total(re) + total(dpv), total(uns)

    renew, lack = totals(x)
    for i, edge in enumerate(corridors):
        cols = [fwd + i]
        if i in reverse:
            cols.append(rev + reverse[i])
        # 排除停运、求解互斥锁和无边际价值的触顶。绝不以负载率代替影子价格。
        shadow = np.where((ub[:, cols] > 0) & (x[:, cols] >= ub[:, cols] - 1e-5),
                          np.maximum(prices[:, cols], 0), 0).max(axis=1)
        row = {"hourly_shadow": shadow.round(6).tolist(), "curtail_saved_mwh": 0.,
               "unserved_saved_mwh": 0., "objective_gain": 0.}
        result[edge.corridor_id] = row
        if not (shadow > 1e-6).any():
            continue
        trial = upper.copy()
        bounds = trial[:size].reshape(x.shape)
        bounds[:, cols] *= 1.10
        try:
            # 新出现的同时充放、对送按基准方向约束再求解，保留原解可行性。
            for _ in range(7):
                solution = lp.solve(trial)
                alt = np.asarray(solution.col_value[:size]).reshape(x.shape)
                conflict = False
                for left, right, factor in pairs:
                    t, j = np.nonzero((alt[:, left] > 1e-6) & (alt[:, right] > 1e-6))
                    if len(t):
                        conflict = True
                        a, b = left[j], right[j]
                        keep = (x[t, a] > 0) | ((x[t, b] <= 0) & (alt[t, a] * factor >= alt[t, b]))
                        bounds[t, np.where(keep, b, a)] = 0
                if not conflict:
                    break
            else:
                raise RuntimeError("试算方向冲突未消除")
            gain = base_cost - lp.solver.getObjectiveValue()
            if gain < -1e-3:
                raise RuntimeError("放宽限额后目标值异常")
            if gain > 1e-3:
                actual, short = totals(alt)
                row.update(curtail_saved_mwh=round(float(actual - renew), 3),
                           unserved_saved_mwh=round(float(lack - short), 3),
                           objective_gain=round(gain, 4))
        except RuntimeError:
            log.warning("通道 %s 边际试算失败", edge.corridor_id, exc_info=True)
            result[edge.corridor_id] = {"hourly_shadow": row["hourly_shadow"]}
    return result


def blend(entries, weights, times, time_maps, net):
    """用同向、同小时的边际价值判断当时影响，整窗试算只融合完全对齐的模式。"""
    shadow, support = [], []
    for t, ts in enumerate(times):
        total = strength = share = 0.
        for m, entry in entries.items():
            i = time_maps[m].get(ts)
            if i is None:
                continue
            if not entry or "impact" not in entry:
                return None
            total += weights[m]
            value = entry["impact"]["hourly_shadow"][i]
            if value > 1e-6 and entry["hourly_gw"][i] * net[t] > 0:
                share += weights[m]
                strength += weights[m] * value
        shadow.append(round(strength / total, 6) if total else 0.)
        support.append(round(share / total, 4) if total else 0.)
    out = {"hourly_shadow": shadow, "hourly_support": support}
    if all(list(time_maps[m]) == times and "objective_gain" in entry["impact"] for m, entry in entries.items()):
        for key in ("curtail_saved_mwh", "unserved_saved_mwh", "objective_gain"):
            out[key] = round(sum(weights[m] * entry["impact"][key] for m, entry in entries.items()), 3)
    return out
