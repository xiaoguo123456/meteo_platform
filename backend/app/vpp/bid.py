"""阈值报价：日前申报“价格 ≤ pc 愿意充、≥ pd 愿意放”，由市场按实际日前价出清。

阈值在若干个价格情景里选，使平均收益最高。情景 = 预测日前价 + 气象扰动（IFS 集合预报，仅未来日有）+ 历史预测误差。
在固定计划下，期望收益只取决于平均预测价，情景没有额外价值；报价曲线让决策依赖实际价格，不确定性才有价值。"""
import json

import numpy as np

from . import forecast, optimize, store
from .prices import complete

MAX_SCENARIOS = 24
RESIDUAL_DAYS = 20
MIN_RESIDUALS = 5
Q_CHARGE = (0.15, 0.25, 0.35, 0.45)
Q_DISCHARGE = (0.55, 0.65, 0.75, 0.85)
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


def choose(scene, params):
    """在候选阈值里选平均收益最高的一组；全都亏钱时选择不参与。"""
    pool = np.concatenate(scene)
    candidates = [(float(np.quantile(pool, qc)), float(np.quantile(pool, qd))) for qc in Q_CHARGE for qd in Q_DISCHARGE]
    candidates += [(None, None), IDLE]
    best = None
    for pc, pd in candidates:
        mean = float(np.mean([optimize.value(s, *optimize.clear(s, params, pc, pd), params)['profit'] for s in scene]))
        if best is None or mean > best[0] + 1e-9:
            best = (mean, pc, pd)
    return best


def plan(base, errors, deviations, seed, params):
    """返回 (预期出清的充电, 放电, meta)。预期出清按点预测价算，仅用于展示。"""
    scene, source = scenarios(base, errors, deviations, seed)
    mean, pc, pd = choose(scene, params)
    charge, discharge = optimize.clear(base, params, pc, pd)
    meta = {'pc': pc, 'pd': pd, 'expected': mean, 'scenarios': len(scene), 'source': source,
            'idle': pc is not None and pc < 0}
    return charge, discharge, meta
