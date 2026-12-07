"""Open-Meteo 气象预报。训练和预测都取“提前一天发布的预报”（previous_day1），在江苏日前申报（D-1 10:30）前已发布且无未来信息泄露。"""
import json
from datetime import date, timedelta

import httpx
import numpy as np

from . import store

URL = 'https://previous-runs-api.open-meteo.com/v1/forecast'
LEAD = '_previous_day1'
# 负荷中心看气温，沿海看风，全省看辐照和云量。
CITIES = [
    ('南京', 32.06, 118.80), ('苏州', 31.30, 120.62), ('徐州', 34.26, 117.18),
    ('盐城', 33.35, 120.16), ('南通', 31.98, 120.89), ('连云港', 34.60, 119.22),
]
LOAD, COAST = (0, 1, 2), (3, 4, 5)
FEATURES = [('temperature', 'temperature_2m', LOAD), ('radiation', 'shortwave_radiation', range(6)),
            ('cloud', 'cloud_cover', range(6)), ('wind', 'wind_speed_100m', COAST)]


def parse(payload):
    """逐小时、多地点结果转成 {日期: {要素: 96 点}}；缺值的日期整天丢弃。"""
    places = payload if isinstance(payload, list) else [payload]
    times = places[0]['hourly']['time']
    series = {}
    for name, variable, picks in FEATURES:
        values = np.array([[np.nan if v is None else v for v in places[i]['hourly'][variable+LEAD]] for i in picks], dtype=float)
        series[name] = values.mean(axis=0)
    result = {}
    # 时段结束 00:15..24:00 对应的小时坐标；24:00 用次日 0 点，没有时沿用 23 点。
    hours = np.arange(1, 97)/4
    for day in sorted({t[:10] for t in times}):
        start = times.index(f'{day}T00:00')
        item = {}
        for name, values in series.items():
            window = values[start:start+25]
            if len(window) < 24 or np.isnan(window[:24]).any():
                break
            if len(window) < 25 or np.isnan(window[24]):
                window = np.append(window[:24], window[23])
            item[name] = [round(float(v), 2) for v in np.interp(hours, np.arange(25), window)]
        else:
            result[day] = item
    return result


def load():
    with store.db() as c:
        return {r['date']: json.loads(r['data']) for r in c.execute('SELECT date,data FROM weather')}


async def refresh(dates, now, transport=None):
    """补齐缺少的目标日。已保存的日期不再覆盖，保证回放可复现。"""
    missing = sorted(set(dates) - set(load()))
    if not missing:
        return 0
    params = {
        'latitude': ','.join(str(c[1]) for c in CITIES), 'longitude': ','.join(str(c[2]) for c in CITIES),
        'hourly': ','.join(v+LEAD for _, v, _ in FEATURES), 'timezone': 'Asia/Shanghai',
        'start_date': missing[0], 'end_date': (date.fromisoformat(missing[-1])+timedelta(days=1)).isoformat(),
    }
    async with httpx.AsyncClient(timeout=60, transport=transport) as http:
        response = await http.get(URL, params=params)
    response.raise_for_status()
    found = {d: v for d, v in parse(response.json()).items() if d in missing}
    with store.db() as c:
        c.executemany('INSERT OR IGNORE INTO weather VALUES(?,?,?)', [(d, json.dumps(v), now) for d, v in found.items()])
    return len(found)
