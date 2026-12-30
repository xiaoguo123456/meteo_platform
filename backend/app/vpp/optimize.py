"""给定 96 点价格，用稀疏线性规划（HiGHS）求储能充放电计划。电量单位 MWh（电网侧），价格元/MWh。"""
from functools import lru_cache

import highspy
import numpy as np

from . import rolling

HOURS = 0.25
# 日内双市场滚动重优化：偏离日前锁定计划的最小价差摩擦门槛（元/MWh），每 30 分钟（2 时段）滚动更新一次。
DEVIATION_HURDLE = 10.0
ROLLING_STEP = 2
_INF = highspy.kHighsInf
_VAR_CONT = highspy.HighsVarType.kContinuous
_VAR_INT = highspy.HighsVarType.kInteger


@lru_cache(maxsize=16)
def _solve_csc(n, eta_in, eta_out):
    """单日求解的稀疏状态转移矩阵（CSC）：列为 c[0..n-1], d[0..n-1], e[0..n-1]；
    行为状态转移 0..n-1、功率上限 n..2n-1、循环上限 2n。非零元仅 7n-1（较稠密下三角减少 ~28×）。"""
    inv_out = 1.0 / eta_out
    t = np.arange(n, dtype=np.int32)

    idx_c = np.empty(2 * n, dtype=np.int32)
    val_c = np.empty(2 * n, dtype=np.float64)
    idx_c[0::2] = t
    idx_c[1::2] = n + t
    val_c[0::2] = -eta_in
    val_c[1::2] = 1.0

    idx_d = np.empty(3 * n, dtype=np.int32)
    val_d = np.empty(3 * n, dtype=np.float64)
    idx_d[0::3] = t
    idx_d[1::3] = n + t
    idx_d[2::3] = 2 * n
    val_d[0::3] = inv_out
    val_d[1::3] = 1.0
    val_d[2::3] = inv_out

    idx_e = np.empty(2 * n - 1, dtype=np.int32)
    val_e = np.empty(2 * n - 1, dtype=np.float64)
    if n > 1:
        tm = np.arange(n - 1, dtype=np.int32)
        idx_e[0:2 * (n - 1):2] = tm
        idx_e[1:2 * (n - 1):2] = tm + 1
        val_e[0:2 * (n - 1):2] = 1.0
        val_e[1:2 * (n - 1):2] = -1.0
    idx_e[-1] = n - 1
    val_e[-1] = 1.0

    starts = np.empty(3 * n + 1, dtype=np.int32)
    starts[:n] = np.arange(0, 2 * n, 2, dtype=np.int32)
    starts[n:2 * n] = 2 * n + np.arange(0, 3 * n, 3, dtype=np.int32)
    starts[2 * n:3 * n] = 5 * n + np.arange(0, 2 * n, 2, dtype=np.int32)
    starts[3 * n] = 7 * n - 1
    return starts, np.concatenate([idx_c, idx_d, idx_e]), np.concatenate([val_c, val_d, val_e])


@lru_cache(maxsize=16)
def _reopt_csc(n, eta_in, eta_out):
    """日内双市场滚动重优化的稀疏全天矩阵（CSC）：列为 c, d, u, v, e（共 5n 列）；
    行为状态转移 0..n-1、功率上限 n..2n-1、偏差等式 2n..3n-1、循环上限 3n。"""
    inv_out = 1.0 / eta_out
    t = np.arange(n, dtype=np.int32)

    idx_c = np.empty(3 * n, dtype=np.int32)
    val_c = np.empty(3 * n, dtype=np.float64)
    idx_c[0::3] = t
    idx_c[1::3] = n + t
    idx_c[2::3] = 2 * n + t
    val_c[0::3] = -eta_in
    val_c[1::3] = 1.0
    val_c[2::3] = -1.0

    idx_d = np.empty(4 * n, dtype=np.int32)
    val_d = np.empty(4 * n, dtype=np.float64)
    idx_d[0::4] = t
    idx_d[1::4] = n + t
    idx_d[2::4] = 2 * n + t
    idx_d[3::4] = 3 * n
    val_d[0::4] = inv_out
    val_d[1::4] = 1.0
    val_d[2::4] = 1.0
    val_d[3::4] = inv_out

    idx_u = 2 * n + t
    val_u = np.full(n, -1.0, dtype=np.float64)
    idx_v = 2 * n + t
    val_v = np.full(n, 1.0, dtype=np.float64)

    idx_e = np.empty(2 * n - 1, dtype=np.int32)
    val_e = np.empty(2 * n - 1, dtype=np.float64)
    if n > 1:
        tm = np.arange(n - 1, dtype=np.int32)
        idx_e[0:2 * (n - 1):2] = tm
        idx_e[1:2 * (n - 1):2] = tm + 1
        val_e[0:2 * (n - 1):2] = 1.0
        val_e[1:2 * (n - 1):2] = -1.0
    idx_e[-1] = n - 1
    val_e[-1] = 1.0

    starts = np.empty(5 * n + 1, dtype=np.int32)
    starts[:n] = np.arange(0, 3 * n, 3, dtype=np.int32)
    starts[n:2 * n] = 3 * n + np.arange(0, 4 * n, 4, dtype=np.int32)
    starts[2 * n:3 * n] = 7 * n + np.arange(n, dtype=np.int32)
    starts[3 * n:4 * n] = 8 * n + np.arange(n, dtype=np.int32)
    starts[4 * n:5 * n] = 9 * n + np.arange(0, 2 * n, 2, dtype=np.int32)
    starts[5 * n] = 11 * n - 1
    return starts, np.concatenate([idx_c, idx_d, idx_u, idx_v, idx_e]), np.concatenate([val_c, val_d, val_u, val_v, val_e])


def _solve_single_mip(c_cost, d_cost, c_up, d_up, e_up, init_e, limit, max_cycle_e, eta_in, eta_out):
    """负电价或高补贴诱发同充同放时的稀疏互斥 MIP（逐时段二元方向变量 z）。"""
    n = len(c_cost)
    inv_out = 1.0 / eta_out
    t = np.arange(n, dtype=np.int32)

    idx_c = np.empty(3 * n, dtype=np.int32)
    val_c = np.empty(3 * n, dtype=np.float64)
    idx_c[0::3] = t
    idx_c[1::3] = n + t
    idx_c[2::3] = 2 * n + 1 + t
    val_c[0::3] = -eta_in
    val_c[1::3] = 1.0
    val_c[2::3] = 1.0

    idx_d = np.empty(4 * n, dtype=np.int32)
    val_d = np.empty(4 * n, dtype=np.float64)
    idx_d[0::4] = t
    idx_d[1::4] = n + t
    idx_d[2::4] = 2 * n
    idx_d[3::4] = 3 * n + 1 + t
    val_d[0::4] = inv_out
    val_d[1::4] = 1.0
    val_d[2::4] = inv_out
    val_d[3::4] = 1.0

    idx_e = np.empty(2 * n - 1, dtype=np.int32)
    val_e = np.empty(2 * n - 1, dtype=np.float64)
    if n > 1:
        tm = np.arange(n - 1, dtype=np.int32)
        idx_e[0:2 * (n - 1):2] = tm
        idx_e[1:2 * (n - 1):2] = tm + 1
        val_e[0:2 * (n - 1):2] = 1.0
        val_e[1:2 * (n - 1):2] = -1.0
    idx_e[-1] = n - 1
    val_e[-1] = 1.0

    idx_z = np.empty(2 * n, dtype=np.int32)
    val_z = np.empty(2 * n, dtype=np.float64)
    idx_z[0::2] = 2 * n + 1 + t
    idx_z[1::2] = 3 * n + 1 + t
    val_z[0::2] = -c_up
    val_z[1::2] = d_up

    starts = np.empty(4 * n + 1, dtype=np.int32)
    starts[:n] = np.arange(0, 3 * n, 3, dtype=np.int32)
    starts[n:2 * n] = 3 * n + np.arange(0, 4 * n, 4, dtype=np.int32)
    starts[2 * n:3 * n] = 7 * n + np.arange(0, 2 * n, 2, dtype=np.int32)
    starts[3 * n:4 * n] = (9 * n - 1) + np.arange(0, 2 * n, 2, dtype=np.int32)
    starts[4 * n] = 11 * n - 1

    num_row = 4 * n + 1
    row_lower = np.empty(num_row, dtype=np.float64)
    row_upper = np.empty(num_row, dtype=np.float64)
    row_lower[:n] = 0.0
    row_upper[:n] = 0.0
    row_lower[0] = init_e
    row_upper[0] = init_e
    row_lower[n:2 * n] = -_INF
    row_upper[n:2 * n] = limit
    row_lower[2 * n] = -_INF
    row_upper[2 * n] = max_cycle_e
    row_lower[2 * n + 1:3 * n + 1] = -_INF
    row_upper[2 * n + 1:3 * n + 1] = 0.0
    row_lower[3 * n + 1:] = -_INF
    row_upper[3 * n + 1:] = d_up

    lp = highspy.HighsLp()
    lp.num_col_ = 4 * n
    lp.num_row_ = num_row
    lp.col_cost_ = np.concatenate([c_cost, d_cost, np.zeros(2 * n)])
    lp.col_lower_ = np.zeros(4 * n)
    lp.col_upper_ = np.concatenate([c_up, d_up, e_up, np.ones(n)])
    lp.row_lower_ = row_lower
    lp.row_upper_ = row_upper
    lp.integrality_ = [_VAR_CONT] * (3 * n) + [_VAR_INT] * n
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = starts
    lp.a_matrix_.index_ = np.concatenate([idx_c, idx_d, idx_e, idx_z])
    lp.a_matrix_.value_ = np.concatenate([val_c, val_d, val_e, val_z])

    h = highspy.Highs()
    h.setOptionValue('output_flag', False)
    h.passModel(lp)
    h.run()
    return h


def _solve_reopt_mip(c_cost, d_cost, net_da, init_e, usable, limit, rem_cycles, eta_in, eta_out, fix_end_zero):
    """日内滚动重优化在罕见同充同放情形下的稀疏互斥 MIP 兜底（仅对剩余 rem 时段求解）。"""
    rem = len(c_cost)
    inv_out = 1.0 / eta_out
    t = np.arange(rem, dtype=np.int32)

    idx_c = np.empty(4 * rem, dtype=np.int32)
    val_c = np.empty(4 * rem, dtype=np.float64)
    idx_c[0::4] = t
    idx_c[1::4] = rem + t
    idx_c[2::4] = 2 * rem + t
    idx_c[3::4] = 3 * rem + 1 + t
    val_c[0::4] = -eta_in
    val_c[1::4] = 1.0
    val_c[2::4] = -1.0
    val_c[3::4] = 1.0

    idx_d = np.empty(5 * rem, dtype=np.int32)
    val_d = np.empty(5 * rem, dtype=np.float64)
    idx_d[0::5] = t
    idx_d[1::5] = rem + t
    idx_d[2::5] = 2 * rem + t
    idx_d[3::5] = 3 * rem
    idx_d[4::5] = 4 * rem + 1 + t
    val_d[0::5] = inv_out
    val_d[1::5] = 1.0
    val_d[2::5] = 1.0
    val_d[3::5] = inv_out
    val_d[4::5] = 1.0

    idx_u = 2 * rem + t
    val_u = np.full(rem, -1.0, dtype=np.float64)
    idx_v = 2 * rem + t
    val_v = np.full(rem, 1.0, dtype=np.float64)

    idx_e = np.empty(2 * rem - 1, dtype=np.int32)
    val_e = np.empty(2 * rem - 1, dtype=np.float64)
    if rem > 1:
        tm = np.arange(rem - 1, dtype=np.int32)
        idx_e[0:2 * (rem - 1):2] = tm
        idx_e[1:2 * (rem - 1):2] = tm + 1
        val_e[0:2 * (rem - 1):2] = 1.0
        val_e[1:2 * (rem - 1):2] = -1.0
    idx_e[-1] = rem - 1
    val_e[-1] = 1.0

    idx_z = np.empty(2 * rem, dtype=np.int32)
    val_z = np.empty(2 * rem, dtype=np.float64)
    idx_z[0::2] = 3 * rem + 1 + t
    idx_z[1::2] = 4 * rem + 1 + t
    val_z[0::2] = -limit
    val_z[1::2] = limit

    starts = np.empty(6 * rem + 1, dtype=np.int32)
    starts[:rem] = np.arange(0, 4 * rem, 4, dtype=np.int32)
    starts[rem:2 * rem] = 4 * rem + np.arange(0, 5 * rem, 5, dtype=np.int32)
    starts[2 * rem:3 * rem] = 9 * rem + np.arange(rem, dtype=np.int32)
    starts[3 * rem:4 * rem] = 10 * rem + np.arange(rem, dtype=np.int32)
    starts[4 * rem:5 * rem] = 11 * rem + np.arange(0, 2 * rem, 2, dtype=np.int32)
    starts[5 * rem:6 * rem] = (13 * rem - 1) + np.arange(0, 2 * rem, 2, dtype=np.int32)
    starts[6 * rem] = 15 * rem - 1

    e_up = np.full(rem, usable, dtype=np.float64)
    if fix_end_zero:
        e_up[-1] = 0.0

    num_row = 5 * rem + 1
    row_lower = np.empty(num_row, dtype=np.float64)
    row_upper = np.empty(num_row, dtype=np.float64)
    row_lower[:rem] = 0.0
    row_upper[:rem] = 0.0
    row_lower[0] = init_e
    row_upper[0] = init_e
    row_lower[rem:2 * rem] = -_INF
    row_upper[rem:2 * rem] = limit
    row_lower[2 * rem:3 * rem] = net_da
    row_upper[2 * rem:3 * rem] = net_da
    row_lower[3 * rem] = -_INF
    row_upper[3 * rem] = rem_cycles
    row_lower[3 * rem + 1:4 * rem + 1] = -_INF
    row_upper[3 * rem + 1:4 * rem + 1] = 0.0
    row_lower[4 * rem + 1:] = -_INF
    row_upper[4 * rem + 1:] = limit

    lp = highspy.HighsLp()
    lp.num_col_ = 6 * rem
    lp.num_row_ = num_row
    lp.col_cost_ = np.concatenate([
        c_cost, d_cost, np.full(2 * rem, DEVIATION_HURDLE), np.zeros(2 * rem),
    ])
    lp.col_lower_ = np.zeros(6 * rem)
    lp.col_upper_ = np.concatenate([
        np.full(2 * rem, limit), np.full(2 * rem, 2.0 * limit), e_up, np.ones(rem),
    ])
    lp.row_lower_ = row_lower
    lp.row_upper_ = row_upper
    lp.integrality_ = [_VAR_CONT] * (5 * rem) + [_VAR_INT] * rem
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = starts
    lp.a_matrix_.index_ = np.concatenate([idx_c, idx_d, idx_u, idx_v, idx_e, idx_z])
    lp.a_matrix_.value_ = np.concatenate([val_c, val_d, val_u, val_v, val_e, val_z])

    h = highspy.Highs()
    h.setOptionValue('output_flag', False)
    h.passModel(lp)
    h.run()
    return h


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


def solve(price, params, can_charge=None, can_discharge=None, degradation=None, adjust=True,
          initial_soc=None, terminal_value=None):
    """最大化 售电收入 - 购电支出 - 损耗成本（及输配电费差额、辅助服务机会成本）。返回 (充电, 放电)。

    can_charge / can_discharge：逐时段是否允许充、放（报价曲线被市场接受的时段）；degradation 覆盖损耗成本；
    adjust：是否计入电厂自己的充电附加费、输配电价（充缴放退）、放电补贴与辅助服务机会成本（市场出清时不可见）；
    initial_soc：当日日初荷电状态（默认退回 soc_min）；
    terminal_value：日末内部电量的终端折现价值（None 时要求日末回到 soc_min，给定数值时允许跨日留存电量）。"""
    p = np.asarray(price, dtype=float)
    n = len(p)
    if n == 0:
        return [], []
    limit = params['power_mw']*HOURS
    cap = params['capacity_mwh']
    s_min, s_max = params['soc_min'], params['soc_max']
    usable = max(0.0, cap*(s_max - s_min))
    init_soc = s_min if initial_soc is None else float(np.clip(initial_soc, s_min, s_max))
    init_e = float(np.clip(cap*(init_soc - s_min), 0.0, usable))
    eta_in, eta_out = params['charge_efficiency'], params['discharge_efficiency']
    inv_out = 1.0 / eta_out

    fee = params.get('charge_fee', 0.0) if adjust else 0.0
    subsidy = params.get('discharge_subsidy', 0.0) if adjust else 0.0
    # 114 号文：独立储能充电按单一制缴纳电度输配电价，放电电量相应退减输配电费（仅效率损耗差额不退）。
    trans = params.get('transmission_fee', 0.0) if adjust else 0.0
    # 爬坡 / 调频辅助服务机会成本：占用充放电功率会减少可申报辅助服务的闲置容量裕度。
    aux = params.get('aux_price', 0.0) if adjust else 0.0
    deg = params['degradation_cost'] if degradation is None else degradation
    tv = 0.0 if terminal_value is None else float(terminal_value)

    c_cost = p + fee + trans + aux - tv*eta_in
    d_cost = deg - subsidy - trans + aux - p + tv*inv_out
    c_up = np.full(n, limit, dtype=np.float64) if can_charge is None else np.where(can_charge, limit, 0.0)
    d_up = np.full(n, limit, dtype=np.float64) if can_discharge is None else np.where(can_discharge, limit, 0.0)
    e_up = np.full(n, usable, dtype=np.float64)
    if terminal_value is None:
        e_up[-1] = 0.0
    max_cycle_e = params['max_cycles'] * usable

    num_row = 2 * n + 1
    row_lower = np.empty(num_row, dtype=np.float64)
    row_upper = np.empty(num_row, dtype=np.float64)
    row_lower[:n] = 0.0
    row_upper[:n] = 0.0
    row_lower[0] = init_e
    row_upper[0] = init_e
    row_lower[n:2 * n] = -_INF
    row_upper[n:2 * n] = limit
    row_lower[2 * n] = -_INF
    row_upper[2 * n] = max_cycle_e

    starts, indices, values = _solve_csc(n, eta_in, eta_out)
    lp = highspy.HighsLp()
    lp.num_col_ = 3 * n
    lp.num_row_ = num_row
    lp.col_cost_ = np.concatenate([c_cost, d_cost, np.zeros(n)])
    lp.col_lower_ = np.zeros(3 * n)
    lp.col_upper_ = np.concatenate([c_up, d_up, e_up])
    lp.row_lower_ = row_lower
    lp.row_upper_ = row_upper
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = starts
    lp.a_matrix_.index_ = indices
    lp.a_matrix_.value_ = values

    h = highspy.Highs()
    h.setOptionValue('output_flag', False)
    h.passModel(lp)
    h.run()
    status = h.getModelStatus()
    if status != highspy.HighsModelStatus.kOptimal:
        raise ValueError(f'充放电优化求解失败：{status}')
    sol = np.asarray(h.getSolution().col_value, dtype=float)
    if np.any(np.minimum(sol[:n], sol[n:2 * n]) > 1e-7):
        h_mip = _solve_single_mip(c_cost, d_cost, c_up, d_up, e_up, init_e, limit, max_cycle_e, eta_in, eta_out)
        mip_status = h_mip.getModelStatus()
        if mip_status != highspy.HighsModelStatus.kOptimal:
            raise ValueError(f'充放电优化求解失败：{mip_status}')
        sol = np.asarray(h_mip.getSolution().col_value, dtype=float)
    vals = np.where(sol[:2 * n] < 1e-7, 0.0, sol[:2 * n])
    return vals[:n].round(6).tolist(), vals[n:2 * n].round(6).tolist()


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
    样本外分时段 RT-DA 偏差先验与满足 15 分钟发布延迟的已知实时价动态调整物理执行曲线 (c_rt, d_rt)。严格不读取未来实时价。

    使用稀疏全天 HiGHS LP 复用对偶单纯形热启动（逐步锁定已执行时段并更新剩余时段期望电价），与逐次重建模数学完全等价。"""
    da = np.asarray(day_ahead, dtype=float)
    n = len(da)
    if n == 0:
        return [], []
    limit = params['power_mw']*HOURS
    cap = params['capacity_mwh']
    s_min, s_max = params['soc_min'], params['soc_max']
    usable = max(0.0, cap*(s_max - s_min))
    init_soc = s_min if initial_soc is None else float(np.clip(initial_soc, s_min, s_max))
    stored_e = float(np.clip(cap*(init_soc - s_min), 0.0, usable))
    eta_in, eta_out = params['charge_efficiency'], params['discharge_efficiency']
    inv_out = 1.0 / eta_out
    fee = params.get('charge_fee', 0.0)
    subsidy = params.get('discharge_subsidy', 0.0)
    trans = params.get('transmission_fee', 0.0)
    aux = params.get('aux_price', 0.0)
    deg = params['degradation_cost']
    tv = 0.0 if terminal_value is None else float(terminal_value)

    net_da_full = np.asarray(d_da, dtype=float) - np.asarray(c_da, dtype=float)
    num_col = 5 * n
    num_row = 3 * n + 1
    col_upper = np.concatenate([
        np.full(n, limit),
        np.full(n, limit),
        np.full(n, 2.0 * limit),
        np.full(n, 2.0 * limit),
        np.full(n, usable),
    ])
    if terminal_value is None:
        col_upper[5 * n - 1] = 0.0

    row_lower = np.empty(num_row, dtype=np.float64)
    row_upper = np.empty(num_row, dtype=np.float64)
    row_lower[:n] = 0.0
    row_upper[:n] = 0.0
    row_lower[0] = stored_e
    row_upper[0] = stored_e
    row_lower[n:2 * n] = -_INF
    row_upper[n:2 * n] = limit
    row_lower[2 * n:3 * n] = net_da_full
    row_upper[2 * n:3 * n] = net_da_full
    row_lower[3 * n] = -_INF
    row_upper[3 * n] = params['max_cycles'] * usable

    starts, indices, values = _reopt_csc(n, eta_in, eta_out)
    lp = highspy.HighsLp()
    lp.num_col_ = num_col
    lp.num_row_ = num_row
    lp.col_cost_ = np.zeros(num_col)
    lp.col_lower_ = np.zeros(num_col)
    lp.col_upper_ = col_upper
    lp.row_lower_ = row_lower
    lp.row_upper_ = row_upper
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = starts
    lp.a_matrix_.index_ = indices
    lp.a_matrix_.value_ = values

    h = highspy.Highs()
    h.setOptionValue('output_flag', False)
    h.passModel(lp)
    h.changeColsCost(2 * n, np.arange(2 * n, 4 * n, dtype=np.int32), np.full(2 * n, DEVIATION_HURDLE))

    used_dis = 0.0
    c_exec = np.zeros(n)
    d_exec = np.zeros(n)
    stop_at = n if cutoff_limit is None else min(n, max(0, cutoff_limit))
    versions = (rolling_models or {}).get(model) or (rolling_models or {}).get('ridge') or {}
    parsed_versions = sorted((int(ck), val.get('price') if isinstance(val, dict) else val) for ck, val in versions.items())
    prior_arr = None if spread_prior is None else np.asarray(spread_prior, dtype=float)
    c_const = fee + trans + aux - tv * eta_in
    d_const = deg - subsidy - trans + aux + tv * inv_out
    max_cycle_e = params['max_cycles'] * usable

    for k in range(0, n, ROLLING_STEP):
        if k >= stop_at and k > 0:
            # 当天尚未到达的时段保留最近一次滚动重优化给出的完整预期曲线。
            break
        # 严格遵守 15 分钟延迟：在时段 k 开始前，只有 <= k-2 的时段已完成并发布实时价。
        k_known = min(stop_at, max(0, k - 2))
        known_rt = [real_time[j] if real_time is not None and j < k_known else None for j in range(n)]
        chosen_curve = None
        for ck, curve in parsed_versions:
            if ck <= k_known:
                chosen_curve = curve
            else:
                break
        p_exp = rolling.expected_realtime(da, known_rt, k, chosen_curve, spread_prior=prior_arr)

        rem = n - k
        c_cost = p_exp + c_const
        d_cost = d_const - p_exp
        cols_cd = np.concatenate([np.arange(k, n, dtype=np.int32), np.arange(n + k, 2 * n, dtype=np.int32)])
        h.changeColsCost(2 * rem, cols_cd, np.concatenate([c_cost, d_cost]))

        h.run()
        status = h.getModelStatus()
        take = rem if (k + ROLLING_STEP >= stop_at and cutoff_limit is not None) else min(ROLLING_STEP, rem)
        if status == highspy.HighsModelStatus.kOptimal:
            sol = np.asarray(h.getSolution().col_value, dtype=float)
            if np.any(np.minimum(sol[k:n], sol[n + k:2 * n]) > 1e-7):
                rem_cycles = max(0.0, max_cycle_e - used_dis)
                e_init = float(np.clip(stored_e, 0.0, usable))
                h_mip = _solve_reopt_mip(
                    c_cost, d_cost, net_da_full[k:], e_init, usable, limit, rem_cycles,
                    eta_in, eta_out, terminal_value is None,
                )
                if h_mip.getModelStatus() == highspy.HighsModelStatus.kOptimal:
                    msol = np.asarray(h_mip.getSolution().col_value, dtype=float)
                    cs = np.where(msol[:take] < 1e-7, 0.0, msol[:take])
                    ds = np.where(msol[rem:rem + take] < 1e-7, 0.0, msol[rem:rem + take])
                else:
                    cs = np.asarray(c_da[k:k + take], dtype=float)
                    ds = np.asarray(d_da[k:k + take], dtype=float)
            else:
                cs = np.where(sol[k:k + take] < 1e-7, 0.0, sol[k:k + take])
                ds = np.where(sol[n + k:n + k + take] < 1e-7, 0.0, sol[n + k:n + k + take])
        else:
            cs = np.asarray(c_da[k:k + take], dtype=float)
            ds = np.asarray(d_da[k:k + take], dtype=float)

        c_exec[k:k + take] = cs
        d_exec[k:k + take] = ds
        stored_e += float(np.sum(cs * eta_in - ds * inv_out))
        used_dis += float(np.sum(ds * inv_out))

        if k + take < n:
            for j in range(k, k + take):
                h.changeColBounds(j, float(c_exec[j]), float(c_exec[j]))
                h.changeColBounds(n + j, float(d_exec[j]), float(d_exec[j]))
                h.changeColCost(j, 0.0)
                h.changeColCost(n + j, 0.0)
                h.changeColCost(2 * n + j, 0.0)
                h.changeColCost(3 * n + j, 0.0)
                # 放松历史时段行约束，避免 1e-7 截断误差引发微弱不可行；并在下一时段精确钉死 e[k+take-1]。
                h.changeRowBounds(j, -_INF, _INF)
                h.changeRowBounds(n + j, -_INF, _INF)
                h.changeRowBounds(2 * n + j, -_INF, _INF)
                if j < k + take - 1:
                    h.changeColBounds(4 * n + j, 0.0, 0.0)
            if k > 0:
                h.changeColBounds(4 * n + k - 1, 0.0, 0.0)
            e_clamped = float(np.clip(stored_e, 0.0, usable))
            h.changeColBounds(4 * n + k + take - 1, e_clamped, e_clamped)
            rem_cycles = max(0.0, max_cycle_e - used_dis)
            h.changeRowBounds(3 * n, -_INF, used_dis + rem_cycles)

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
