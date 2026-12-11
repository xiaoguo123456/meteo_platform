"""读取电价库里的江苏 96 点曲线。"""
from datetime import datetime

from ..price import store as price_store

AREA = '320000000000'
SLOTS = 96
_cache = {'stamp': None, 'days': None}


def load():
    """返回 {日期: {day_ahead: 96 点, real_time: 96 点, fetched_at}}，缺的点为 None。"""
    price_store.initialize()
    stamp = price_store.db_stamp()
    if _cache['stamp'] == stamp and _cache['days'] is not None:
        return _cache['days']
    with price_store.db() as c:
        rows = c.execute('SELECT trade_date,slot_end,day_ahead,real_time,fetched_at FROM clear_price_curve WHERE area_code=?',
                         (AREA,)).fetchall()
    days = {}
    for r in rows:
        index = r['slot_end']//15 - 1
        if r['slot_end'] % 15 or not 0 <= index < SLOTS:
            continue
        day = days.setdefault(r['trade_date'], {'day_ahead': [None]*SLOTS, 'real_time': [None]*SLOTS, 'fetched_at': r['fetched_at']})
        day['day_ahead'][index] = r['day_ahead']
        day['real_time'][index] = r['real_time']
    _cache['stamp'] = stamp
    _cache['days'] = days
    return days


def complete(values):
    return values is not None and all(v is not None for v in values)


def preliminary(date, fetched_at):
    """当天 23 点前拉到的实时价可能含预出清值。"""
    cutoff = datetime.fromisoformat(f'{date}T23:00:00+08:00')
    return datetime.fromisoformat(fetched_at) < cutoff
