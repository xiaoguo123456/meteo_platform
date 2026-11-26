"""给定 96 点价格，用线性规划求储能充放电计划。电量单位 MWh（电网侧），价格元/MWh。"""
import numpy as np
from scipy.optimize import linprog

HOURS = 0.25


def solve(price, params):
    """最大化 售电收入 - 购电支出 - 损耗成本。日初日末都停在电量下限；返回 (充电, 放电)。"""
    p = np.asarray(price, dtype=float)
    n = len(p)
    limit = params['power_mw']*HOURS
    usable = params['capacity_mwh']*(params['soc_max'] - params['soc_min'])
    eta_in, eta_out = params['charge_efficiency'], params['discharge_efficiency']
    cost = np.concatenate([p, params['degradation_cost'] - p])
    # 储能内部电量 = 累计充电×充电效率 - 累计放电÷放电效率
    lower = np.tril(np.ones((n, n)))
    stored = np.hstack([lower*eta_in, -lower/eta_out])
    rows = [stored, -stored,
            np.concatenate([np.zeros(n), np.full(n, 1/eta_out)])[None, :],  # 每天循环次数
            np.hstack([np.eye(n), np.eye(n)])]                             # 同一时段不能又充又放超过功率
    bounds = [np.full(n, usable), np.zeros(n), [params['max_cycles']*usable], np.full(n, limit)]
    result = linprog(cost, A_ub=np.vstack(rows), b_ub=np.concatenate(bounds), A_eq=stored[-1:], b_eq=[0],
                     bounds=[(0, limit)]*(2*n), method='highs')
    if not result.success:
        raise ValueError(f'充放电优化求解失败：{result.message}')
    values = np.where(result.x < 1e-7, 0, result.x)
    return values[:n].round(6).tolist(), values[n:].round(6).tolist()


def value(price, charge, discharge, params):
    """按给定价格结算一份计划。有电量的时段缺价格时返回 None。"""
    revenue = 0.0
    for p, c, d in zip(price, charge, discharge):
        if c or d:
            if p is None:
                return None
            revenue += p*(d - c)
    degradation = params['degradation_cost']*sum(discharge)
    return {'revenue': revenue, 'degradation': degradation, 'profit': revenue - degradation}


def soc_curve(charge, discharge, params):
    """每个时段结束时的荷电状态（占额定容量比例）。"""
    energy = params['soc_min']*params['capacity_mwh']
    result = []
    for c, d in zip(charge, discharge):
        energy += c*params['charge_efficiency'] - d/params['discharge_efficiency']
        result.append(round(energy/params['capacity_mwh'], 4))
    return result
