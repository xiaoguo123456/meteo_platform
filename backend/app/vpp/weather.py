"""Open-Meteo 气象预报：基于江苏省 1,837 座真实新能源场站（38.17 GW）装机加权聚类，并折算非线性物理风光总出力。

数据源分流：
- 过去日期（历史回补/回放）：使用云端 Open-Meteo Previous Runs API（*_previous_day1，提前一天发布的预报快照，防未来泄露）；
- 明天及未来实盘日（> today）：优先走自部署 Open-Meteo（ecmwf_ifs025，无云端非商业与限流约束），异常时自动回退云端。"""
import gzip
import json
import logging
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import httpx
import numpy as np

from ..config import get_settings
from . import store

URL = 'https://previous-runs-api.open-meteo.com/v1/forecast'
LEAD = '_previous_day1'
SELF_HOSTED_MODEL = 'ecmwf_ifs025'
CATALOG_PATH = Path(__file__).resolve().parents[1]/'site_catalog.json.gz'
log = logging.getLogger(__name__)

# 负荷中心看气温；保留 6 城列表供集合预报与降级回退使用。
CITIES = [
    ('南京', 32.06, 118.80), ('苏州', 31.30, 120.62), ('徐州', 34.26, 117.18),
    ('盐城', 33.35, 120.16), ('南通', 31.98, 120.89), ('连云港', 34.60, 119.22),
]
LOAD, COAST = (0, 1, 2), (3, 4, 5)
FEATURES = [('temperature', 'temperature_2m', LOAD), ('radiation', 'shortwave_radiation', range(6)),
            ('cloud', 'cloud_cover', range(6)), ('wind', 'wind_speed_100m', COAST)]
# 江苏有效地理边界（用于过滤场站目录中的跨省误标异常坐标）。
JS_BOUNDS = (30.5, 35.3, 116.0, 122.8)
JS_WIND_GW_DEFAULT = 22.535
JS_SOLAR_GW_DEFAULT = 15.636


def wind_cf(v_kmh):
    """风机非线性容量因子曲线（Open-Meteo 默认风速单位 km/h → ÷3.6 转 m/s；切入 3、额定 12、切出 25 m/s）。"""
    v = np.asarray(v_kmh, dtype=float)/3.6
    ramp = np.clip((v - 3.0)/9.0, 0.0, 1.0)**2.5
    return np.where((v < 3.0) | (v >= 25.0), 0.0, np.where(v >= 12.0, 1.0, ramp))


def solar_cf(rad, cloud, temp):
    """光伏非线性容量因子曲线（含云量衰减与高温效率折减）。"""
    r = np.asarray(rad, dtype=float)
    c = np.asarray(cloud, dtype=float)
    t = np.asarray(temp, dtype=float)
    temp_factor = 1.0 - 0.004*np.maximum(0.0, t - 25.0)
    return np.clip(r/850.0, 0.0, 1.0)*(1.0 - 0.15*np.clip(c/100.0, 0.0, 1.0))*temp_factor


def _weighted_kmeans(coords, weights, k):
    """确定性装机加权 K-Means 聚类，将上千座江苏场站压缩为 k 个高保真气象代表集群。"""
    pts = np.asarray(coords, dtype=float)
    w = np.asarray(weights, dtype=float)
    order = np.argsort(-w)
    centers = [pts[order[0]]]
    for idx in order[1:]:
        if len(centers) >= k:
            break
        p = pts[idx]
        if min(np.linalg.norm(p - c) for c in centers) >= 0.35:
            centers.append(p)
    while len(centers) < min(k, len(pts)):
        centers.append(pts[order[len(centers)]])
    centers = np.array(centers, dtype=float)
    for _ in range(30):
        labels = np.argmin(np.linalg.norm(pts[:, None, :] - centers[None, :, :], axis=2), axis=1)
        next_centers = centers.copy()
        for j in range(len(centers)):
            mask = labels == j
            if mask.any():
                next_centers[j] = np.average(pts[mask], axis=0, weights=w[mask])
        if np.allclose(next_centers, centers, atol=1e-5):
            break
        centers = next_centers
    labels = np.argmin(np.linalg.norm(pts[:, None, :] - centers[None, :, :], axis=2), axis=1)
    clusters = []
    for j in range(len(centers)):
        mask = labels == j
        if mask.any():
            clusters.append({'lat': round(float(centers[j][0]), 4), 'lon': round(float(centers[j][1]), 4),
                             'capacity_mw': round(float(w[mask].sum()), 2), 'count': int(mask.sum())})
    clusters.sort(key=lambda item: -item['capacity_mw'])
    return clusters


@lru_cache(maxsize=1)
def station_points():
    """返回 19 个装机加权代表点：3 负荷气温中心 + 8 风电装机集群（含海上风电）+ 8 光伏装机集群。"""
    load_pts = [{'group': 'load', 'name': n, 'lat': la, 'lon': lo, 'capacity_mw': 1.0, 'count': 1}
                for n, la, lo in CITIES[:3]]
    if not CATALOG_PATH.exists():
        return tuple(load_pts + [{'group': 'wind', 'lat': la, 'lon': lo, 'capacity_mw': 1.0, 'count': 1} for _, la, lo in CITIES[3:]]
                     + [{'group': 'solar', 'lat': la, 'lon': lo, 'capacity_mw': 1.0, 'count': 1} for _, la, lo in CITIES])
    with gzip.open(CATALOG_PATH, 'rt', encoding='utf-8') as handle:
        raw = json.load(handle)
    lat_lo, lat_hi, lon_lo, lon_hi = JS_BOUNDS
    valid = [x for x in raw if x.get('province') == '江苏省' and lat_lo <= x['latitude'] <= lat_hi
             and lon_lo <= x['longitude'] <= lon_hi and float(x.get('capacity_kw') or 0) > 0]
    winds = [x for x in valid if x.get('type') == 'wind']
    solars = [x for x in valid if x.get('type') == 'solar']
    w_clusters = _weighted_kmeans([(x['latitude'], x['longitude']) for x in winds], [x['capacity_kw']/1000.0 for x in winds], 8)
    s_clusters = _weighted_kmeans([(x['latitude'], x['longitude']) for x in solars], [x['capacity_kw']/1000.0 for x in solars], 8)
    return tuple(load_pts + [{'group': 'wind', **c} for c in w_clusters] + [{'group': 'solar', **c} for c in s_clusters])


def _interp_days(times, series):
    result = {}
    # 时段结束 00:15..24:00 对应的小时坐标；24:00 用次日 0 点，没有时沿用 23 点。
    hours = np.arange(1, 97)/4
    for day in sorted({t[:10] for t in times}):
        target = f'{day}T00:00'
        if target not in times:
            continue
        start = times.index(target)
        item = {}
        for name, values in series.items():
            window = values[start:start+25]
            if len(window) < 24 or np.isnan(window[:24]).any():
                break
            if len(window) < 25 or np.isnan(window[24]):
                window = np.append(window[:24], window[23])
            digits = 3 if name.endswith('_gw') else 2
            item[name] = [round(float(v), digits) for v in np.interp(hours, np.arange(25), window)]
        else:
            result[day] = item
    return result


def parse(payload, suffix=LEAD, points=None):
    """逐小时、多地点结果转成 {日期: {要素: 96 点}}；支持 19 点装机加权集群与 6 城传统结构，缺值的日期整天丢弃。"""
    places = payload if isinstance(payload, list) else [payload]
    times = places[0]['hourly']['time']
    if points is not None and len(places) == len(points):
        load_idx = [i for i, p in enumerate(points) if p['group'] == 'load']
        wind_idx = [i for i, p in enumerate(points) if p['group'] == 'wind']
        solar_idx = [i for i, p in enumerate(points) if p['group'] == 'solar']
        w_caps = np.array([points[i]['capacity_mw'] for i in wind_idx], dtype=float)
        s_caps = np.array([points[i]['capacity_mw'] for i in solar_idx], dtype=float)

        def matrix(idxs, var):
            return np.array([[np.nan if v is None else v for v in places[i]['hourly'][var + suffix]] for i in idxs], dtype=float)

        temp_h = matrix(load_idx, 'temperature_2m').mean(axis=0)
        w_mat = matrix(wind_idx, 'wind_speed_100m')
        s_rad = matrix(solar_idx, 'shortwave_radiation')
        s_cloud = matrix(solar_idx, 'cloud_cover')
        s_temp = matrix(solar_idx, 'temperature_2m')
        series = {
            'temperature': temp_h,
            'wind': np.average(w_mat, axis=0, weights=w_caps),
            'radiation': np.average(s_rad, axis=0, weights=s_caps),
            'cloud': np.average(s_cloud, axis=0, weights=s_caps),
            'wind_gw': (wind_cf(w_mat)*w_caps[:, None]).sum(axis=0)/1000.0,
            'solar_gw': (solar_cf(s_rad, s_cloud, s_temp)*s_caps[:, None]).sum(axis=0)/1000.0,
        }
        return _interp_days(times, series)

    series = {}
    for name, variable, picks in FEATURES:
        values = np.array([[np.nan if v is None else v for v in places[i]['hourly'][variable + suffix]] for i in picks], dtype=float)
        series[name] = values.mean(axis=0)
    series['wind_gw'] = wind_cf(series['wind'])*JS_WIND_GW_DEFAULT
    series['solar_gw'] = solar_cf(series['radiation'], series['cloud'], series['temperature'])*JS_SOLAR_GW_DEFAULT
    return _interp_days(times, series)


def load():
    with store.db() as c:
        return {r['date']: json.loads(r['data']) for r in c.execute('SELECT date,data FROM weather')}


async def _fetch_self_hosted(pts, dates, transport=None):
    """使用自部署 Open-Meteo 获取次日及未来实盘预报（无云端限流与非商业限制）。"""
    base_url = get_settings().open_meteo_base_url
    if not base_url:
        return {}
    params = {
        'latitude': ','.join(str(p['lat']) for p in pts),
        'longitude': ','.join(str(p['lon']) for p in pts),
        'hourly': ','.join(v for _, v, _ in FEATURES),
        'models': SELF_HOSTED_MODEL,
        'timezone': 'Asia/Shanghai',
        'start_date': dates[0],
        'end_date': (date.fromisoformat(dates[-1]) + timedelta(days=1)).isoformat(),
    }
    async with httpx.AsyncClient(timeout=30, transport=transport) as http:
        response = await http.get(base_url, params=params)
    response.raise_for_status()
    return {d: v for d, v in parse(response.json(), suffix='', points=pts).items() if d in dates}


async def _fetch_previous_runs(pts, dates, transport=None):
    params = {
        'latitude': ','.join(str(p['lat']) for p in pts),
        'longitude': ','.join(str(p['lon']) for p in pts),
        'hourly': ','.join(v + LEAD for _, v, _ in FEATURES),
        'timezone': 'Asia/Shanghai',
        'start_date': dates[0],
        'end_date': (date.fromisoformat(dates[-1]) + timedelta(days=1)).isoformat(),
    }
    async with httpx.AsyncClient(timeout=60, transport=transport) as http:
        response = await http.get(URL, params=params)
    response.raise_for_status()
    return {d: v for d, v in parse(response.json(), suffix=LEAD, points=pts).items() if d in dates}


async def refresh(dates, now, transport=None):
    """补齐缺少的目标日。已保存的日期不再覆盖，保证回放可复现。
    次日及未来实盘日优先走自部署 Open-Meteo，历史日期走 Previous Runs API 防未来泄露。"""
    missing = sorted(set(dates) - set(load()))
    if not missing:
        return 0
    pts = station_points()
    today = now[:10] if len(str(now)) >= 10 and str(now)[4:5] == '-' else ''
    future = [d for d in missing if today and d > today]
    found = {}
    if future and transport is None:
        try:
            found.update(await _fetch_self_hosted(pts, future))
        except Exception as error:
            log.info('自部署 Open-Meteo 不可用，回退云端 Previous Runs API：%r', error)
    remaining = [d for d in missing if d not in found]
    if remaining:
        found.update(await _fetch_previous_runs(pts, remaining, transport=transport))
    with store.db() as c:
        c.executemany('INSERT OR IGNORE INTO weather VALUES(?,?,?)', [(d, json.dumps(v), now) for d, v in found.items()])
    return len(found)
