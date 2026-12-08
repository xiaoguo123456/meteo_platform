"""实时价当天滚动预测：已知当天前 k 个时段的实时价，预测剩余时段。

随时间推进，已发布的日前价、当天已出的实时价（相对日前价的偏差）、气象预报和前几天的实时价一起进入模型。
目标是“实时价 − 日前价”，预测值 = 日前价 + 预测偏差。基线 naive 直接用日前价当实时价。
"""
import numpy as np

from . import forecast
from .prices import SLOTS, complete

# 训练和回放使用的已知时段数：0 点、2 点、…、22 点。
CUTOFF_GRID = tuple(range(0, SLOTS, 8))
# 时段结束后，实时价约 15 分钟才能拿到。
DELAY = 15
MIN_TRAIN_DAYS = 7
# 预测步长（时段数）分档：1 小时内、1–4 小时、4 小时以上。
BUCKETS = ((1, 4, '1小时内'), (5, 16, '1-4小时'), (17, SLOTS, '4小时以上'))


def prior_days(prices, day, count=7):
    """当天可见的最近 count 个完整实时价日（只看 day 之前），新的在前。"""
    days = sorted((d for d, v in prices.items() if d < day and complete(v['real_time'])), reverse=True)[:count]
    return [np.array(prices[d]['real_time'], dtype=float) for d in days]


def context(prices, weather, day):
    """当天开盘前就已知的信息；日前价、气象或历史实时价缺失时返回 None。"""
    sky, value = weather.get(day), prices.get(day)
    if sky is None or value is None or not complete(value['day_ahead']):
        return None
    past = prior_days(prices, day)
    if not past:
        return None
    return {'da': np.array(value['day_ahead'], dtype=float), 'sky': sky, 'past': past, 'rest': forecast.rest_day(day)}


def rows(ctx, known, k):
    """已知前 k 个时段的实时价 known[:k]，返回第 k..95 个时段的特征（含随步长指数衰减的近期偏差）。"""
    da, j = ctx['da'], np.arange(k, SLOTS)
    n = len(j)
    step = j - k + 1
    deviation = np.array(known[:k], dtype=float) - da[:k]
    last, recent, average = (deviation[-1], deviation[-4:].mean(), deviation.mean()) if k else (0.0, 0.0, 0.0)
    decay_fast = np.exp(-(step - 1) / 3.0)
    decay_mid = np.exp(-(step - 1) / 8.0)
    angle = j/SLOTS*2*np.pi
    flat = lambda value: np.full(n, float(value))
    cols = [np.sin(angle), np.cos(angle), np.sin(2*angle), np.cos(2*angle), j, flat(ctx['rest']),
            da[j], da[j] - da.mean(), flat(da.mean()), flat(da.min()), flat(da.max()),
            ctx['past'][0][j] - da[j], np.mean(ctx['past'], axis=0)[j] - da[j],
            flat(k), step, flat(last), flat(recent), flat(average),
            last * decay_fast, recent * decay_mid]
    for name in ('temperature', 'radiation', 'cloud', 'wind'):
        cols.append(np.array(ctx['sky'][name])[j])
    cols.append(np.array(ctx['sky']['wind'])[j]**2)
    return np.column_stack(cols)


def slot_spread_prior(prices, target_day, window=14, shrink=0.5, lag=1):
    """严格样本外分时段历史 (RT - DA) 偏差先验：只读取 <= target_day - lag 的最近 window 个完整日，
    做相邻 3 时段平滑并向 0 收缩，捕捉江苏午间光伏时段实时价系统性高于日前价的规律。"""
    last = forecast.shift(target_day, -lag)
    past = sorted(d for d, v in prices.items() if d <= last and complete(v['day_ahead']) and complete(v['real_time']))[-window:]
    if len(past) < 3:
        return [0.0]*SLOTS
    diffs = np.mean([np.array(prices[d]['real_time'], dtype=float) - np.array(prices[d]['day_ahead'], dtype=float) for d in past], axis=0)
    smoothed = np.convolve(np.pad(diffs, 1, mode='edge'), np.array([0.25, 0.5, 0.25]), mode='valid')
    return [round(float(v), 2) for v in smoothed * shrink]


def _dart_features(prices, weather, target_day, day_ahead_hat=None):
    """D-1 10:30 申报时点用于直接预测次日 (RT - DA) 跨市场价差的特征（严格仅依赖 <= D-2 实时价与气象预报）。"""
    sky = weather.get(target_day)
    if sky is None:
        return None
    prev_day = forecast.shift(target_day, -1)
    sky_prev = weather.get(prev_day) or sky
    angle = np.arange(SLOTS)/SLOTS*2*np.pi
    flat = lambda v: np.full(SLOTS, float(v), dtype=float)
    prior = np.array(slot_spread_prior(prices, target_day, shrink=1.0, lag=2), dtype=float)
    cloud = np.array(sky['cloud'], dtype=float)
    # 多云不确定度（50% 云量时最高）：半阴半晴最容易导致光伏出力偏离日前预期，诱发实时反弹。
    cloud_uncert = cloud*(100.0 - cloud)/2500.0
    rad = np.array(sky['radiation'], dtype=float)
    wind = np.array(sky['wind'], dtype=float)
    temp = np.array(sky['temperature'], dtype=float)
    if day_ahead_hat is not None:
        da_shape = np.asarray(day_ahead_hat, dtype=float)
        da_shape = da_shape - da_shape.mean()
    else:
        recent_da = forecast.history(prices, target_day, 'day_ahead', 1)
        da_shape = (recent_da[0] - recent_da[0].mean()) if recent_da else np.zeros(SLOTS, dtype=float)
    return np.column_stack([
        np.sin(angle), np.cos(angle), np.sin(2*angle), np.cos(2*angle),
        flat(forecast.rest_day(target_day)),
        prior,
        cloud, cloud_uncert, rad, rad*cloud_uncert,
        wind, wind - np.array(sky_prev['wind'], dtype=float),
        cloud - np.array(sky_prev['cloud'], dtype=float),
        rad - np.array(sky_prev['radiation'], dtype=float),
        temp, da_shape,
    ])


def predict_dart_spread(prices, weather, target_day, day_ahead_hat=None):
    """D-1 动态岭回归直接预测次日 96 点 (RT - DA) 跨市场价差（严格只用 <= D-2 完整日训练，单日耗时 ~10ms）。"""
    last = forecast.shift(target_day, -2)
    xs, ys = [], []
    for d in sorted(prices):
        if d > last or not (complete(prices[d]['day_ahead']) and complete(prices[d]['real_time'])):
            continue
        x = _dart_features(prices, weather, d, prices[d]['day_ahead'])
        if x is not None:
            xs.append(x)
            ys.append(np.array(prices[d]['real_time'], dtype=float) - np.array(prices[d]['day_ahead'], dtype=float))
    x_new = _dart_features(prices, weather, target_day, day_ahead_hat)
    if x_new is None or len(xs) < MIN_TRAIN_DAYS:
        return slot_spread_prior(prices, target_day, shrink=0.5, lag=2)
    x_all, y_all = np.vstack(xs), np.concatenate(ys)
    # 锚定在 0.5 × 历史 14 天分时段先验（第 5 列）上学习天气驱动的残差，小样本下稳健防过拟合。
    anchor_all, anchor_new = x_all[:, 5]*0.5, x_new[:, 5]*0.5
    mean, scale = x_all.mean(axis=0), x_all.std(axis=0)
    scale[scale == 0] = 1
    z, zn = (x_all - mean)/scale, (x_new - mean)/scale
    y_res = y_all - anchor_all
    alpha = max(200.0, 4000.0/max(1.0, len(xs)))
    with np.errstate(all='ignore'):
        weights = np.linalg.solve(z.T@z + alpha*np.eye(z.shape[1]), z.T@(y_res - y_res.mean()))
        pred = anchor_new + zn@weights + y_res.mean()
    if not np.isfinite(pred).all():
        return slot_spread_prior(prices, target_day, shrink=0.5, lag=2)
    return [round(float(v), 2) for v in np.clip(pred, -100.0, 150.0)]


def expected_realtime(day_ahead, known_rt, cutoff, model_curve=None, spread_prior=None):
    """在时刻 cutoff（仅前 cutoff 个时段实时价已知）构造剩余时段 cutoff..95 的实时价期望曲线，供日内双市场滚动重优化使用。"""
    da = np.asarray(day_ahead, dtype=float)
    prior = np.zeros(len(da), dtype=float) if spread_prior is None else np.asarray(spread_prior, dtype=float)
    base = da[cutoff:] + prior[cutoff:]
    if model_curve is not None:
        pred = np.array([da[j] + prior[j] if model_curve[j] is None else float(model_curve[j]) for j in range(cutoff, len(da))], dtype=float)
        base = 0.7 * base + 0.3 * pred
    valid = [j for j in range(max(0, cutoff - 3), cutoff) if known_rt[j] is not None]
    if valid:
        diffs = [float(known_rt[j]) - (da[j] + prior[j]) for j in valid]
        recent_dev = diffs[-1] if len(diffs) == 1 else 0.65 * diffs[-1] + 0.35 * float(np.mean(diffs[:-1]))
        base = base + 0.6 * recent_dev * np.exp(-np.arange(len(da) - cutoff) / 3.0)
    return np.clip(base, 0.0, 1500.0)


def training_set(prices, weather, day):
    """只用 day 之前的完整日，每天模拟多个已知时段数。"""
    xs, ys, used = [], [], 0
    for d in sorted(prices):
        if d >= day or not complete(prices[d]['real_time']):
            continue
        ctx = context(prices, weather, d)
        if ctx is None:
            continue
        actual = prices[d]['real_time']
        used += 1
        for k in CUTOFF_GRID:
            xs.append(rows(ctx, actual, k))
            ys.append(np.array(actual[k:], dtype=float) - ctx['da'][k:])
    return (np.vstack(xs), np.concatenate(ys), used) if xs else (None, None, 0)


def fit_ridge(x, y):
    mean, scale, center = x.mean(axis=0), x.std(axis=0), y.mean()
    scale[scale == 0] = 1
    z = (x - mean)/scale
    alpha = max(forecast.RIDGE_ALPHA, 8000.0 / max(1.0, len(x) / SLOTS))
    with np.errstate(all='ignore'):
        weights = np.linalg.solve(z.T@z + alpha*np.eye(z.shape[1]), z.T@(y - center))
    def predict(x_new):
        with np.errstate(all='ignore'):
            result = ((x_new - mean)/scale)@weights + center
        if not np.isfinite(result).all():
            raise ValueError('线性回归结果无效')
        return result
    return predict


def fit_boost(x, y):
    from sklearn.ensemble import HistGradientBoostingRegressor
    model = HistGradientBoostingRegressor(loss='absolute_error', learning_rate=0.05, max_iter=150, max_leaf_nodes=15,
                                          min_samples_leaf=60, l2_regularization=1.0, early_stopping=False, random_state=0)
    return model.fit(x, y).predict


FITS = {'ridge': fit_ridge, 'boost': fit_boost}


def predict(prices, weather, day, cutoffs):
    """返回 {train_days, models: {模型: {cutoff: 96 点，已知部分为 None}}}。

    只读取：当天日前价、当天前 cutoff 个时段的实时价、气象，以及 day 之前的数据。"""
    ctx = context(prices, weather, day)
    if ctx is None:
        return None
    x, y, used = training_set(prices, weather, day)
    known = prices[day]['real_time']
    blocks = {k: rows(ctx, known, k) for k in cutoffs}
    result = {}
    for model in forecast.MODELS:
        if model == 'blend':
            continue
        if model == 'naive':
            deltas = {k: np.zeros(SLOTS - k) for k in cutoffs}
        elif used >= MIN_TRAIN_DAYS:
            predictor = FITS[model](x, y)
            deltas = {k: predictor(block) for k, block in blocks.items()}
        else:
            continue
        result[model] = {k: [None]*k + [round(float(v), 2) for v in ctx['da'][k:] + delta] for k, delta in deltas.items()}
    if 'ridge' in result and 'boost' in result:
        result['blend'] = {
            k: [None]*k + [round(0.5*a + 0.5*b, 2) for a, b in zip(result['ridge'][k][k:], result['boost'][k][k:])]
            for k in cutoffs
        }
    return {'train_days': used, 'models': result}
