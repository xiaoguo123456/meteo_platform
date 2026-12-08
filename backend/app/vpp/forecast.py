"""次日 96 点电价预测。决策时点是目标日前一天上午：日前价可用到前一天，实时价只能用到前两天。"""
from datetime import date, timedelta

import numpy as np

from . import weather as vpp_weather
from .prices import SLOTS, complete

MODELS = {'naive': '照抄最近一天', 'ridge': '线性回归', 'boost': '梯度提升树', 'blend': '融合集成'}
TARGETS = ('day_ahead', 'real_time')
# 目标价格相对目标日最近能用到哪一天。
LAG = {'day_ahead': 1, 'real_time': 2}
MIN_TRAIN_DAYS = 7
RIDGE_ALPHA = 10.0

# 法定节假日与调休上班日（2026–2027 年）。
HOLIDAYS = {
    '2026-01-01', '2026-01-02', '2026-01-03', *(f'2026-02-{d}' for d in range(15, 24)),
    '2026-04-04', '2026-04-05', '2026-04-06', *(f'2026-05-0{d}' for d in range(1, 6)),
    '2026-06-19', '2026-06-20', '2026-06-21', '2026-09-25', '2026-09-26', '2026-09-27',
    *(f'2026-10-0{d}' for d in range(1, 8)),
    '2027-01-01', '2027-01-02', '2027-01-03', *(f'2027-02-{d:02d}' for d in range(5, 13)),
    '2027-04-03', '2027-04-04', '2027-04-05', *(f'2027-05-0{d}' for d in range(1, 6)),
    '2027-06-09', '2027-06-10', '2027-06-11', '2027-09-15', '2027-09-16', '2027-09-17',
    *(f'2027-10-0{d}' for d in range(1, 8)),
}
WORKDAYS = {
    '2026-01-04', '2026-02-14', '2026-02-28', '2026-05-09', '2026-09-20', '2026-10-10',
    '2027-01-31', '2027-02-13', '2027-04-25', '2027-05-08', '2027-09-26', '2027-10-09',
}


def shift(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def rest_day(day):
    if day in WORKDAYS:
        return False
    return day in HOLIDAYS or date.fromisoformat(day).weekday() >= 5


def history(prices, target, kind, count):
    """决策时点能看到的、最近 count 个完整日的曲线，新的在前。"""
    last = shift(target, -LAG[kind])
    days = sorted((d for d, v in prices.items() if d <= last and complete(v[kind])), reverse=True)[:count]
    return [np.array(prices[d][kind], dtype=float) for d in days]


def same_type_mean(prices, target, kind, fallback):
    """决策时点可见的最近 3 个同作息类型日（同为工作日或同为休息日）均价曲线；不足时回退到最近一天。"""
    last = shift(target, -LAG[kind])
    is_rest = rest_day(target)
    days = sorted((d for d, v in prices.items() if d <= last and complete(v[kind]) and rest_day(d) == is_rest), reverse=True)[:3]
    return np.mean([np.array(prices[d][kind], dtype=float) for d in days], axis=0) if days else fallback


def _power_gw(sky):
    """取全省装机加权风电/光伏估算出力（GW）；旧数据或集合扰动缺省时按同一物理曲线估算。"""
    if 'wind_gw' in sky and 'solar_gw' in sky:
        return np.array(sky['wind_gw'], dtype=float), np.array(sky['solar_gw'], dtype=float)
    w = vpp_weather.wind_cf(sky['wind'])*vpp_weather.JS_WIND_GW_DEFAULT
    s = vpp_weather.solar_cf(sky['radiation'], sky['cloud'], sky['temperature'])*vpp_weather.JS_SOLAR_GW_DEFAULT
    return w, s


def features(prices, weather, target):
    """目标日 96 行特征（38 维）；包含 1,837 站装机加权气象、非线性物理风光总出力（GW）及日际差分。"""
    sky = weather.get(target)
    recent = {kind: history(prices, target, kind, 7) for kind in TARGETS}
    if sky is None or not all(recent.values()):
        return None
    prev_day = shift(target, -1)
    sky_prev = weather.get(prev_day) or sky
    angle = np.arange(SLOTS)/SLOTS*2*np.pi
    flat = lambda value: np.full(SLOTS, float(value), dtype=float)
    is_rest = float(rest_day(target))
    prev_rest = float(rest_day(prev_day))
    columns = [np.sin(angle), np.cos(angle), np.sin(2*angle), np.cos(2*angle), np.arange(SLOTS), flat(is_rest)]
    for kind in TARGETS:
        stack = np.array(recent[kind])
        columns += [stack[0], stack.mean(axis=0), flat(stack[0].mean()), flat(stack[0].min()), flat(stack[0].max())]
    wind = np.array(sky['wind'], dtype=float)
    for name in ('temperature', 'radiation', 'cloud', 'wind'):
        values = np.array(sky[name], dtype=float)
        columns += [values, flat(values.mean())]
    columns.append(wind**2)
    # 增量特征：同作息类型日与最近一日的曲线差、工作日↔休息日切换标记、日际气象变化（Δ气象）。
    columns += [
        same_type_mean(prices, target, 'day_ahead', recent['day_ahead'][0]) - recent['day_ahead'][0],
        same_type_mean(prices, target, 'real_time', recent['real_time'][0]) - recent['real_time'][0],
        flat(is_rest - prev_rest),
    ]
    for name in ('temperature', 'radiation', 'cloud', 'wind'):
        columns.append(np.array(sky[name], dtype=float) - np.array(sky_prev[name], dtype=float))
    # 江苏 1,837 站装机加权非线性物理风电/光伏/总新能源出力（GW）及日际变化量。
    w_gw, s_gw = _power_gw(sky)
    pw_gw, ps_gw = _power_gw(sky_prev)
    re_gw, pre_gw = w_gw + s_gw, pw_gw + ps_gw
    columns += [w_gw, s_gw, re_gw, w_gw - pw_gw, s_gw - ps_gw, re_gw - pre_gw]
    return np.column_stack(columns)


def ridge(x, y, x_new):
    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale == 0] = 1
    z, z_new, center = (x-mean)/scale, (x_new-mean)/scale, y.mean()
    # 样本天数少时自适应提高正则化，防止差分与共线特征在小样本下外推过拟合。
    train_days = max(1.0, len(x) / SLOTS)
    alpha = max(RIDGE_ALPHA, 1400.0 / train_days)
    # macOS 的 Accelerate 在矩阵乘法时会误报浮点告警，这里关掉告警、改为直接检查结果。
    with np.errstate(all='ignore'):
        weights = np.linalg.solve(z.T@z + alpha*np.eye(z.shape[1]), z.T@(y-center))
        result = z_new@weights + center
    if not np.isfinite(result).all():
        raise ValueError('线性回归结果无效')
    return result


def boost(x, y, x_new):
    from sklearn.ensemble import HistGradientBoostingRegressor
    # 平方损失保留条件期望的峰谷波幅，避免中位数回归削平尖峰深谷而导致储能优化器频繁踏空。
    model = HistGradientBoostingRegressor(loss='squared_error', learning_rate=0.045, max_iter=160, max_leaf_nodes=15,
                                          min_samples_leaf=60, l2_regularization=3.0, early_stopping=False, random_state=0)
    return model.fit(x, y).predict(x_new)


def training_set(prices, weather, target, kind):
    """决策时点能看到的训练日：每天 96 行特征和对应的实际价格。"""
    last = shift(target, -LAG[kind])
    xs, ys = [], []
    for day in sorted(prices):
        if day > last or not complete(prices[day][kind]):
            continue
        x = features(prices, weather, day)
        if x is not None:
            xs.append(x)
            ys.append(np.array(prices[day][kind], dtype=float))
    return xs, ys


def member_deviations(prices, weather, variants, target, model):
    """目标日换成若干份扰动气象（variants）后，日前价预测相对确定性气象的偏差，形状 (份数, 96)。
    照抄模型不用气象，返回 None；数据不足时也返回 None。"""
    if model == 'naive':
        return None
    x_det = features(prices, weather, target)
    xs, ys = training_set(prices, weather, target, 'day_ahead')
    if x_det is None or len(xs) < MIN_TRAIN_DAYS:
        return None
    rows = [x_det]
    for sky in variants:
        x = features(prices, {**weather, target: sky}, target)
        if x is None:
            return None
        rows.append(x)
    x_all, y_all = np.vstack(xs), np.concatenate(ys)
    x_rows = np.vstack(rows)
    if model == 'blend':
        d_r = ridge(x_all, y_all - x_all[:, 6], x_rows).reshape(len(rows), SLOTS)
        d_b = boost(x_all, y_all - x_all[:, 6], x_rows).reshape(len(rows), SLOTS)
        delta = 0.5*d_r + 0.5*d_b
    else:
        fit = {'ridge': ridge, 'boost': boost}[model]
        delta = fit(x_all, y_all - x_all[:, 6], x_rows).reshape(len(rows), SLOTS)
    return delta[1:] - delta[0]


def predict(prices, weather, target, model):
    """返回 {day_ahead, real_time, train_days}；数据不够时返回 None。只使用决策时点已有的数据。"""
    if model == 'naive':
        result = {}
        for kind in TARGETS:
            last = history(prices, target, kind, 1)
            if not last:
                return None
            result[kind] = [round(float(v), 2) for v in last[0]]
        return {**result, 'train_days': 0}
    if model == 'blend':
        r = predict(prices, weather, target, 'ridge')
        b = predict(prices, weather, target, 'boost')
        if r is None or b is None:
            return None
        return {
            **{k: [round(0.5*x + 0.5*y, 2) for x, y in zip(r[k], b[k])] for k in TARGETS},
            'train_days': min(r['train_days'], b['train_days']),
        }
    x_new = features(prices, weather, target)
    if x_new is None:
        return None
    xs, ys = training_set(prices, weather, target, 'day_ahead')
    if len(xs) < MIN_TRAIN_DAYS:
        return None
    fit = {'ridge': ridge, 'boost': boost}[model]
    # 1. 日前价：学习相对最近一日（D-1，第 6 列）的偏差。
    x_all, y_all = np.vstack(xs), np.concatenate(ys)
    delta_da = fit(x_all, y_all - x_all[:, 6], x_new)
    da_pred = [round(float(v), 2) for v in x_new[:, 6] + delta_da]
    # 2. 次日实时价：不再重复耗时训练绝对实时价树模型，改为由轻量动态岭回归直接预测 (RT - DA) 跨市场价差并叠加到日前预测上（提速 2 倍且直接服务于双市场策略）。
    from . import rolling
    dart_spread = rolling.predict_dart_spread(prices, weather, target, da_pred)
    rt_pred = [round(float(a + b), 2) for a, b in zip(da_pred, dart_spread)]
    return {'day_ahead': da_pred, 'real_time': rt_pred, 'train_days': len(xs)}
