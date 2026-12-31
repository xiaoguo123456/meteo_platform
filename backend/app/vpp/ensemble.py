"""ECMWF IFS 集合预报（Open-Meteo，51 个成员）：用来给日前价预测生成气象情景。

历史上的集合预报取不到，只能从现在起每天（实盘窗口内）存下目标日的一份。成员只用来表示气象的不确定性：
以确定性预报为中心，加上“成员 − 成员平均”的扰动，保持与训练时同一口径的气象特征。"""
import json
from datetime import date as Date, timedelta

import httpx
import numpy as np

from . import store, weather

URL = 'https://ensemble-api.open-meteo.com/v1/ensemble'
MODEL = 'ecmwf_ifs025'
MEMBERS = 51


def member_key(variable, member):
    return variable if member == 0 else f'{variable}_member{member:02d}'


def parse(payload, day, points=None):
    """逐小时、多地点、多成员结果转成 [成员][要素][96 点]；支持 19 簇装机加权点与历史 6 城结构，缺数据时返回 None。"""
    places = payload if isinstance(payload, list) else [payload]
    if points is None:
        candidate = weather.station_points()
        if len(places) == len(candidate):
            points = candidate
    members = []
    for member in range(MEMBERS):
        derived = [{'hourly': {'time': place['hourly']['time'],
                               **{variable + weather.LEAD: place['hourly'][member_key(variable, member)] for _, variable, _ in weather.FEATURES}}}
                   for place in places]
        found = weather.parse(derived, points=points).get(day)
        if found is None:
            return None
        members.append(found)
    return members


def load(day):
    with store.db() as c:
        row = c.execute('SELECT data FROM ensemble WHERE date=?', (day,)).fetchone()
    return json.loads(row[0]) if row else None


def status():
    with store.db() as c:
        rows = [r[0] for r in c.execute('SELECT date FROM ensemble ORDER BY date')]
    return {'days': len(rows), 'first': rows[0] if rows else None, 'last': rows[-1] if rows else None}


async def refresh(day, now, transport=None):
    """取目标日的 19 簇装机加权集合预报；已有的不覆盖，保证“实盘当时看到的”不被事后改写。返回新增数量。"""
    store.initialize()
    if load(day) is not None:
        return 0
    pts = weather.station_points()
    params = {'latitude': ','.join(str(p['lat']) for p in pts), 'longitude': ','.join(str(p['lon']) for p in pts),
              'hourly': ','.join(variable for _, variable, _ in weather.FEATURES), 'models': MODEL, 'timezone': 'Asia/Shanghai',
              'start_date': day, 'end_date': (Date.fromisoformat(day) + timedelta(days=1)).isoformat()}
    async with httpx.AsyncClient(timeout=60, transport=transport) as http:
        response = await http.get(URL, params=params)
    response.raise_for_status()
    members = parse(response.json(), day, points=pts)
    if members is None:
        return 0
    with store.db() as c:
        c.execute('INSERT OR IGNORE INTO ensemble VALUES(?,?,?)', (day, json.dumps(members), now))
    return 1


def perturbed(sky, members):
    """确定性气象 + (成员 − 成员平均)，每个成员一份。只扰动基础气象要素，物理出力由预测特征层按扰动气象重新折算。"""
    keys = [name for name, _, _ in weather.FEATURES if name in sky]
    center = {name: np.mean([m[name] for m in members], axis=0) for name in keys}
    result = []
    for member in members:
        item = {}
        for name in keys:
            values = np.array(sky[name]) + np.array(member[name]) - center[name]
            if name == 'cloud':
                values = np.clip(values, 0, 100)
            elif name in ('radiation', 'wind'):
                values = np.maximum(values, 0)
            item[name] = [round(float(v), 2) for v in values]
        result.append(item)
    return result
