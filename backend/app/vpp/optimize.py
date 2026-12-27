"""给定 96 点价格，用线性规划求储能充放电计划。电量单位 MWh（电网侧），价格元/MWh。"""
from functools import lru_cache

import numpy as np
from scipy.optimize import linprog

from . import rolling

HOURS = 0.25
# 日内双市场滚动重优化：偏离日前锁定计划的最小价差摩擦门槛（元/MWh），每 30 分钟（2 时段）滚动更新一次。
DEVIATION_HURDLE = 10.0
ROLLING_STEP = 2


@lru_cache(maxsize=8)
def _skeleton(n, eta_in, eta_out):
    lower = np.tril(np.ones((n, n)))
    stored = np.hstack([lower*eta_in, -lower/eta_out])
    a_ub = np.vstack([
        stored,
        -stored,
        np.concatenate([np.zeros(n), np.full(n, 1/eta_out)])[None, :],  # 每天循环次数
        np.hstack([np.eye(n), np.eye(n)]),                              # 同一时段不能又充又放超过功率
    ])
    return stored, a_ub


def terminal_valuation(next_or_current_price, params):
    """估算日末留存 1 MWh 内部储能量到次日早高峰放电的保守边际价值（元/MWh 内部电量）。"""
    p = np.asarray(next_or_current_price, dtype=float)
    morning = p[:44] if len(p) >= 44 else p
    eta_out = params['discharge_efficiency']
    subsidy = params.get('discharge_subsidy', 0.0)
    trans = params.get('transmission_fee', 0.0)
    aux = params.get('aux_price', 0.0)
    gross = float(np.quantile(morning, 0.75)) + subsidy + trans - params['degradation_cost'] - aux
    return max(0.0, gross * eta_out * 0.95)


def _solve_exclusive(cost, a_ub, b_ub, a_eq, b_eq, upper, n):
    """常规情形保留快速线性规划，负电价诱发同充同放时增加逐时段方向变量。"""
    result = linprog(cost, A_ub=a_ub, b_ub=b_ub, A_eq=a_eq, b_eq=b_eq,
                     bounds=np.column_stack((np.zeros_like(upper), upper)), method='highs')
    if not result.success or not np.any(np.minimum(result.x[:n], result.x[n:2*n]) > 1e-7):
        return result
    # 充电 <= 充电上限 × z，放电 <= 放电上限 × (1 - z)。
    # 仅把方向设为二元变量。原功率、可用时段、循环上限与首末电量约束全部保留。
    width = len(cost)
    bounds = np.r_[upper, np.ones(n)]
    exclusive = np.zeros((2*n, width + n))
    t = np.arange(n)
    exclusive[t, t] = 1
    exclusive[t, width + t] = -upper[:n]
    exclusive[n+t, n+t] = 1
    exclusive[n+t, width + t] = upper[n:2*n]
    return linprog(
        np.r_[cost, np.zeros(n)],
        A_ub=np.vstack((np.pad(a_ub, ((0, 0), (0, n))), exclusive)),
        b_ub=np.r_[b_ub, np.zeros(n), upper[n:2*n]],
        A_eq=None if a_eq is None else np.pad(a_eq, ((0, 0), (0, n))),
        b_eq=b_eq, bounds=np.column_stack((np.zeros_like(bounds), bounds)),
        integrality=np.r_[np.zeros(width, dtype=int), np.ones(n, dtype=int)], method='highs',
    )


def solve(price, params, can_charge=None, can_discharge=None, degradation=None, adjust=True,
          initial_soc=None, terminal_value=None):
    """最大化 售电收入 - 购电支出 - 损耗成本（及输配电费差额、辅助服务机会成本）。返回 (充电, 放电)。

    can_charge / can_discharge：逐时段是否允许充、放（报价曲线被市场接受的时段）；degradation 覆盖损耗成本；
    adjust：是否计入电厂自己的充电附加费、输配电价（充缴放退）、放电补贴与辅助服务机会成本（市场出清时不可见）；
    initial_soc：当日日初荷电状态（默认退回 soc_min）；
    terminal_value：日末内部电量的终端折现价值（None 时要求日末回到 soc_min，给定数值时允许跨日留存电量）。"""
    p = np.asarray(price, dtype=float)
    n = len(p)
    limit = params['power_mw']*HOURS
    cap = params['capacity_mwh']
    s_min, s_max = params['soc_min'], params['soc_max']
    usable = cap*(s_max - s_min)
    init_soc = s_min if initial_soc is None else float(np.clip(initial_soc, s_min, s_max))
    init_e = cap*(init_soc - s_min)
    eta_in, eta_out = params['charge_efficiency'], params['discharge_efficiency']

    fee = params.get('charge_fee', 0.0) if adjust else 0.0
    subsidy = params.get('discharge_subsidy', 0.0) if adjust else 0.0
    # 114 号文：独立储能充电按单一制缴纳电度输配电价，放电电量相应退减输配电费（仅效率损耗差额不退）。
    trans = params.get('transmission_fee', 0.0) if adjust else 0.0
    # 爬坡 / 调频辅助服务机会成本：占用充放电功率会减少可申报辅助服务的闲置容量裕度。
    aux = params.get('aux_price', 0.0) if adjust else 0.0
    deg = params['degradation_cost'] if degradation is None else degradation
    tv = 0.0 if terminal_value is None else float(terminal_value)

    cost = np.concatenate([
        p + fee + trans + aux - tv*eta_in,
        deg - subsidy - trans + aux - p + tv/eta_out,
    ])
    stored, a_ub = _skeleton(n, eta_in, eta_out)
    b_ub = np.concatenate([
        np.full(n, max(0.0, usable - init_e)),
        np.full(n, max(0.0, init_e)),
        [params['max_cycles']*usable],
        np.full(n, limit),
    ])
    upper = np.concatenate([
        np.full(n, limit) if can_charge is None else np.where(can_charge, limit, 0.0),
        np.full(n, limit) if can_discharge is None else np.where(can_discharge, limit, 0.0),
    ])
    a_eq = stored[-1:] if terminal_value is None else None
    b_eq = [-init_e] if terminal_value is None else None
    result = _solve_exclusive(cost, a_ub, b_ub, a_eq, b_eq, upper, n)
    if not result.success:
        raise ValueError(f'充放电优化求解失败：{result.message}')
    values = np.where(result.x < 1e-7, 0, result.x)
    return values[:n].round(6).tolist(), values[n:2*n].round(6).tolist()


def clear(price, params, charge_below=None, discharge_above=None):
    """日前市场按报价曲线出清：价格 ≤ charge_below 的时段愿意充，≥ discharge_above 的时段愿意放；
    市场在这些时段里按实际价格挑最划算的，但并不知道你的损耗成本、充电附加费、输配差额和放电补贴，所以出清时都不计。"""
    p = np.asarray(price, dtype=float)
    c_mask = None if charge_below is None else p <= charge_below
    d_mask = None if discharge_above is None else p >= discharge_above
    if (c_mask is not None and not c_mask.any()) or (d_mask is not None and not d_mask.any()):
        zeros = [0.0]*len(p)
        return zeros, list(zeros)
    return solve(p, params, c_mask, d_mask, degradation=0.0, adjust=False)


def classic_schedule(params):
    """传统固定峰谷时段基线（不依赖任何电价预测）：每日机械在江苏午间光伏低谷（11:00–13:30）充电、晚高峰（17:00–19:30）放电。"""
    tou = [350.0]*96
    for i in range(44, 54):
        tou[i] = 100.0
    for i in range(68, 78):
        tou[i] = 600.0
    # 基线对照只按固定峰谷时段排 1 次标准充放电循环，不因当日微利或外部补贴而停止。
    base = {**params, 'max_cycles': min(1.0, params['max_cycles']), 'degradation_cost': 0.0}
    return solve(tou, base, adjust=False)


def reoptimize_intraday(day_ahead, real_time, c_da, d_da, params, rolling_models=None, model='ridge',
                        initial_soc=None, terminal_value=None, cutoff_limit=None, spread_prior=None):
    """日前 + 实时双市场日内滚动重优化：日前合约仓位 (c_da, d_da) 已锁定，日内每 30 分钟基于已公布日前价、
    样本外分时段 RT-DA 偏差先验与满足 15 分钟发布延迟的已知实时价动态调整物理执行曲线 (c_rt, d_rt)。严格不读取未来实时价。"""
    da = np.asarray(day_ahead, dtype=float)
    n = len(da)
    limit = params['power_mw']*HOURS
    cap = params['capacity_mwh']
    s_min, s_max = params['soc_min'], params['soc_max']
    usable = cap*(s_max - s_min)
    init_soc = s_min if initial_soc is None else float(np.clip(initial_soc, s_min, s_max))
    stored_e = cap*(init_soc - s_min)
    eta_in, eta_out = params['charge_efficiency'], params['discharge_efficiency']
    fee = params.get('charge_fee', 0.0)
    subsidy = params.get('discharge_subsidy', 0.0)
    trans = params.get('transmission_fee', 0.0)
    aux = params.get('aux_price', 0.0)
    deg = params['degradation_cost']
    tv = 0.0 if terminal_value is None else float(terminal_value)

    used_dis = 0.0
    c_exec = np.zeros(n)
    d_exec = np.zeros(n)
    lower_full = np.tril(np.ones((n, n)))
    stop_at = n if cutoff_limit is None else min(n, max(0, cutoff_limit))
    versions = (rolling_models or {}).get(model) or (rolling_models or {}).get('ridge') or {}

    for k in range(0, n, ROLLING_STEP):
        if k >= stop_at and k > 0:
            # 当天尚未到达的时段保留最近一次滚动重优化给出的完整预期曲线。
            break
        # 严格遵守 15 分钟延迟：在时段 k 开始前，只有 <= k-2 的时段已完成并发布实时价。
        k_known = min(stop_at, max(0, k - 2))
        known_rt = [real_time[j] if real_time is not None and j < k_known else None for j in range(n)]
        # 查找 <= k_known 的最近一版滚动模型预测曲线（若有）。
        avail_keys = [int(ck) for ck in versions if int(ck) <= k_known]
        chosen_curve = versions[str(max(avail_keys))] if avail_keys else None
        if isinstance(chosen_curve, dict):
            chosen_curve = chosen_curve.get('price')
        p_exp = rolling.expected_realtime(da, known_rt, k, chosen_curve, spread_prior=spread_prior)

        rem = n - k
        net_da = np.asarray(d_da[k:], dtype=float) - np.asarray(c_da[k:], dtype=float)
        cost = np.concatenate([
            p_exp + fee + trans + aux - tv*eta_in,
            deg - subsidy - trans + aux - p_exp + tv/eta_out,
            np.full(rem, DEVIATION_HURDLE),
            np.full(rem, DEVIATION_HURDLE),
        ])
        low = lower_full[:rem, :rem]
        st = np.hstack([low*eta_in, -low/eta_out, np.zeros((rem, 2*rem))])
        rem_cycles = max(0.0, params['max_cycles']*usable - used_dis)
        a_ub = np.vstack([
            st,
            -st,
            np.concatenate([np.zeros(rem), np.full(rem, 1/eta_out), np.zeros(2*rem)])[None, :],
            np.hstack([np.eye(rem), np.eye(rem), np.zeros((rem, 2*rem))]),
        ])
        b_ub = np.concatenate([
            np.full(rem, max(0.0, usable - stored_e)),
            np.full(rem, max(0.0, stored_e)),
            [rem_cycles],
            np.full(rem, limit),
        ])
        eq_dev = np.hstack([-np.eye(rem), np.eye(rem), -np.eye(rem), np.eye(rem)])
        a_eq = eq_dev if terminal_value is not None else np.vstack([st[-1:], eq_dev])
        b_eq = net_da if terminal_value is not None else np.concatenate([[-stored_e], net_da])
        upper = np.r_[np.full(2*rem, limit), np.full(2*rem, 2*limit)]
        res = _solve_exclusive(cost, a_ub, b_ub, a_eq, b_eq, upper, rem)
        take = rem if (k + ROLLING_STEP >= stop_at and cutoff_limit is not None) else min(ROLLING_STEP, rem)
        if res.success:
            cs = np.where(res.x[:take] < 1e-7, 0, res.x[:take])
            ds = np.where(res.x[rem:rem+take] < 1e-7, 0, res.x[rem:rem+take])
        else:
            cs = np.asarray(c_da[k:k+take], dtype=float)
            ds = np.asarray(d_da[k:k+take], dtype=float)
        c_exec[k:k+take] = cs
        d_exec[k:k+take] = ds
        stored_e += float(np.sum(cs*eta_in - ds/eta_out))
        used_dis += float(np.sum(ds/eta_out))

    return c_exec.round(6).tolist(), d_exec.round(6).tolist()


def _non_market_terms(charge, discharge, params):
    c_sum, d_sum = sum(charge), sum(discharge)
    degradation = params['degradation_cost']*d_sum
    subsidy = params.get('discharge_subsidy', 0.0)*d_sum
    fee_cost = params.get('charge_fee', 0.0)*c_sum
    # 输配电价：充电按用电缴纳，放电等电量退减，净支出为 (充电 - 放电) × 输配电价（即效率损耗差额不退部分）。
    trans_net = params.get('transmission_fee', 0.0)*(d_sum - c_sum)
    trans_cost = max(0.0, -trans_net)
    # 爬坡 / 调频辅助服务：按未占用的可用充放电功率裕度计收容量补偿。
    aux_price = params.get('aux_price', 0.0)
    limit = params['power_mw']*HOURS
    aux_income = aux_price*sum(max(0.0, limit - c - d) for c, d in zip(charge, discharge)) if aux_price else 0.0
    other = subsidy - fee_cost + trans_net + aux_income
    return {'degradation': degradation, 'other': other, 'subsidy': subsidy,
            'fee_cost': fee_cost, 'trans_cost': trans_cost, 'aux_income': aux_income}


def value(price, charge, discharge, params):
    """按给定价格结算一份单市场计划。有电量的时段缺价格时返回 None。"""
    revenue = 0.0
    for p, c, d in zip(price, charge, discharge):
        if c or d:
            if p is None:
                return None
            revenue += p*(d - c)
    terms = _non_market_terms(charge, discharge, params)
    return {'revenue': revenue, **terms, 'profit': revenue - terms['degradation'] + terms['other']}


def value_dual(da_price, rt_price, c_da, d_da, c_rt, d_rt, params):
    """江苏日前 + 实时双市场偏差结算：日前计划按日前价结算，实际物理执行与日前计划的差额按实时价结算。"""
    da_rev, rt_rev = 0.0, 0.0
    for p_da, p_rt, ca, da_mwh, cr, dr in zip(da_price, rt_price, c_da, d_da, c_rt, d_rt):
        net_da = da_mwh - ca
        net_rt = dr - cr
        if net_da:
            if p_da is None:
                return None
            da_rev += p_da*net_da
        diff = net_rt - net_da
        if abs(diff) > 1e-9:
            if p_rt is None:
                return None
            rt_rev += p_rt*diff
    revenue = da_rev + rt_rev
    terms = _non_market_terms(c_rt, d_rt, params)
    return {'revenue': revenue, 'da_revenue': da_rev, 'rt_revenue': rt_rev,
            **terms, 'profit': revenue - terms['degradation'] + terms['other']}


def soc_curve(charge, discharge, params, initial_soc=None):
    """每个时段结束时的荷电状态（占额定容量比例）。"""
    s_min, s_max = params['soc_min'], params['soc_max']
    init_soc = s_min if initial_soc is None else float(np.clip(initial_soc, s_min, s_max))
    energy = init_soc*params['capacity_mwh']
    result = []
    for c, d in zip(charge, discharge):
        energy += c*params['charge_efficiency'] - d/params['discharge_efficiency']
        result.append(round(energy/params['capacity_mwh'], 4))
    return result


def ending_soc(charge, discharge, params, initial_soc=None):
    """一天结束时的荷电状态。"""
    curve = soc_curve(charge, discharge, params, initial_soc=initial_soc)
    return curve[-1] if curve else (params['soc_min'] if initial_soc is None else initial_soc)
