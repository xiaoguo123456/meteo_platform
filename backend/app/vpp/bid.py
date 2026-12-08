"""阶梯量价曲线报价：符合江苏现货报量报价单调分段规则，申报两段式（基荷稳健段 + 尖峰博弈段）充放电价格阈值，由市场按实际日前价出清。

移除了理想化的“不设阈值（由市场全知跨时段寻优）”假设，改为真实的价格门槛筛选：
- 基荷段（70% 容量）：申报较稳健的分位数阈值，锁定确定性峰谷价差；
- 尖峰段（30% 容量）：申报更严格的低谷/尖峰阈值，专门捕捉预测之外的极端高价或零电价，发挥集合预报情景的不确定性价值。"""
import json

import numpy as np

from . import optimize, store
from .prices import complete

MAX_SCENARIOS = 24
RESIDUAL_DAYS = 20
MIN_RESIDUALS = 5
Q_CHARGE = (0.15, 0.25, 0.35, 0.45)
Q_DISCHARGE = (0.55, 0.65, 0.75, 0.85)
Q_PEAK_CHARGE = (0.06, 0.14, 0.22)
Q_PEAK_DISCHARGE = (0.78, 0.86, 0.94)
BASE_SHARE = 0.7
PEAK_SHARE = 0.3
PRICE_LIMITS = (0.0, 1500.0)   # 江苏现货申报价格 0–1500 元/MWh
IDLE = (-1e6, 1e6)             # 阈值设到没有时段能成交，即不参与


def residuals(days, target, model):
    """目标日之前、预测与实际日前价都有的日子里，每天 96 点的预测误差（实际 − 预测），新的在前。"""
    with store.db() as c:
        rows = c.execute('SELECT target_date,day_ahead FROM forecasts WHERE model=? AND target_date<? ORDER BY target_date DESC',
                         (model, target)).fetchall()
    out = []
    for row in rows:
        actual = (days.get(row['target_date']) or {}).get('day_ahead')
        if complete(actual):
            out.append(np.array(actual, dtype=float) - np.array(json.loads(row['day_ahead']), dtype=float))
        if len(out) >= RESIDUAL_DAYS:
            break
    return out


def scenarios(base, errors, deviations, seed):
    """返回 (情景列表, 来源)。来源：ensemble 集合预报+历史误差；history 仅历史误差；point 只有点预测。"""
    base = np.array(base, dtype=float)
    rng = np.random.default_rng(seed)
    if deviations is not None and len(deviations):
        chosen = rng.permutation(len(deviations))[:MAX_SCENARIOS]
        noise = [errors[rng.integers(len(errors))] if errors else 0.0 for _ in chosen]
        built, source = [base + deviations[i] + e for i, e in zip(chosen, noise)], 'ensemble'
    elif len(errors) >= MIN_RESIDUALS:
        built, source = [base + e for e in errors[:MAX_SCENARIOS]], 'history'
    else:
        built, source = [base], 'point'
    return [np.clip(s, *PRICE_LIMITS) for s in built], source


def _scale_params(params, share):
    return {**params, 'power_mw': params['power_mw']*share, 'capacity_mwh': params['capacity_mwh']*share}


def _choose_thresholds(scene, params, q_charge, q_discharge):
    """在给定分位数网格中剪枝搜索情景平均利润最高的 (pc, pd)；全部不如静默时选择 IDLE。"""
    pool = np.concatenate(scene)
    eta = params['charge_efficiency']*params['discharge_efficiency']
    zeros = [0.0]*len(scene[0])
    idle_profit = optimize.value(scene[0], zeros, zeros, params)['profit']
    s_mins = [float(np.min(s)) for s in scene]
    s_maxs = [float(np.max(s)) for s in scene]

    candidates = []
    seen = set()
    for qc in q_charge:
        pc = round(float(np.quantile(pool, qc)), 2)
        for qd in q_discharge:
            pd = round(float(np.quantile(pool, qd)), 2)
            # 剪枝：放电门槛连充电门槛除以往返效率都覆盖不了时（且无高额补贴），无需浪费 LP 求解。
            if (pc, pd) in seen or pd + params.get('discharge_subsidy', 0.0) <= pc / max(eta, 0.25) - 1e-6:
                continue
            seen.add((pc, pd))
            candidates.append((pc, pd))
    candidates.append(IDLE)

    best = (idle_profit, IDLE[0], IDLE[1])
    for pc, pd in candidates:
        if pc < 0:
            mean = idle_profit
        else:
            total = 0.0
            for s, s_lo, s_hi in zip(scene, s_mins, s_maxs):
                if s_lo > pc or s_hi < pd:
                    total += idle_profit
                else:
                    c, d = optimize.clear(s, params, pc, pd)
                    total += optimize.value(s, c, d, params)['profit']
            mean = total / len(scene)
        if mean > best[0] + 1e-9:
            best = (mean, pc, pd)
    return best


def choose(scene, params):
    """单段最优阈值选择（保持向后兼容与单段基准测试）：返回 (平均利润, pc, pd)。"""
    return _choose_thresholds(scene, params, Q_CHARGE, Q_DISCHARGE)


def clear_bid(price, params, meta):
    """按报价元数据对给定价格曲线出清：支持两段式阶梯报价（tiers）与旧版单段报价（pc/pd）。"""
    tiers = (meta or {}).get('tiers')
    if tiers:
        n = len(price)
        c_tot, d_tot = [0.0]*n, [0.0]*n
        for tier in tiers:
            if tier.get('pc') is not None and tier['pc'] < 0:
                continue
            sub = _scale_params(params, tier['share'])
            c, d = optimize.clear(price, sub, tier.get('pc'), tier.get('pd'))
            c_tot = [round(a + b, 6) for a, b in zip(c_tot, c)]
            d_tot = [round(a + b, 6) for a, b in zip(d_tot, d)]
        return c_tot, d_tot
    return optimize.clear(price, params, (meta or {}).get('pc'), (meta or {}).get('pd'))


def plan(base, errors, deviations, seed, params):
    """返回 (预期出清的充电, 放电, meta)。生成 70% 基荷段 + 30% 尖峰段两段式阶梯报价，并与单段整仓对比择优。"""
    scene, source = scenarios(base, errors, deviations, seed)
    # 方案 A：整仓统一阈值
    mean_single, pc1, pd1 = _choose_thresholds(scene, params, Q_CHARGE, Q_DISCHARGE)
    # 方案 B：70% 基荷稳健段 + 30% 尖峰博弈段（符合江苏分段量价曲线申报规则）
    # clear/value 对 (power_mw, capacity_mwh) 严格线性齐次，基荷段直接复用方案 A 避免重复求解 LP。
    mean_b, pcb, pdb = mean_single * BASE_SHARE, pc1, pd1
    p_peak = _scale_params(params, PEAK_SHARE)
    mean_k, pck, pdk = _choose_thresholds(scene, p_peak, Q_PEAK_CHARGE, Q_PEAK_DISCHARGE)
    mean_two = mean_b + mean_k

    # 仅在拥有足够价格情景（非单点预测）且两段阶梯期望收益显著优于整仓单段时才拆分尖峰仓位，避免在平缓行情下因挂高价踏空。
    if len(scene) >= MIN_RESIDUALS and mean_two > max(mean_single * 1.05, mean_single + 3.0) and not (pcb < 0 and pck < 0):
        tiers = [
            {'share': BASE_SHARE, 'pc': pcb, 'pd': pdb, 'idle': pcb < 0},
            {'share': PEAK_SHARE, 'pc': pck, 'pd': pdk, 'idle': pck < 0},
        ]
        active_tiers = [t for t in tiers if not t['idle']]
        primary = active_tiers[0]
        expected = mean_two
        idle = False
    else:
        idle = pc1 is not None and pc1 < 0
        tiers = [{'share': 1.0, 'pc': pc1, 'pd': pd1, 'idle': idle}]
        primary = tiers[0]
        expected = mean_single

    meta = {
        'pc': primary['pc'],
        'pd': primary['pd'],
        'tiers': tiers,
        'expected': expected,
        'scenarios': len(scene),
        'source': source,
        'idle': idle,
    }
    charge, discharge = clear_bid(base, params, meta)
    return charge, discharge, meta
