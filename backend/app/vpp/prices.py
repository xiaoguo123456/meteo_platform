"""读取电价库里的江苏 96 点曲线。"""
from datetime import datetime
import threading

from ..price import store as price_store

AREA = '320000000000'
SLOTS = 96
_lock = threading.Lock()
_stamp_cache = {'db_stamp': None, 'content': None}
_cache = {'stamp': None, 'days': None}


def content_stamp():
    """仅追踪江苏（AREA）分时出清曲线的内容版本戳；其他 28 省电价或均价表更新不会触发江苏 VPP 缓存失效。"""
    price_store.initialize()
    db_st = price_store.db_stamp()
    with _lock:
        if _stamp_cache['db_stamp'] == db_st and _stamp_cache['content'] is not None:
            return _stamp_cache['content']
    with price_store.db() as c:
        row = c.execute(
            """SELECT COUNT(*), COUNT(day_ahead), COUNT(real_time),
                      COALESCE(MAX(trade_date), ''), COALESCE(MAX(fetched_at), ''),
                      COALESCE(SUM(slot_end * COALESCE(day_ahead, -999999.0)), 0.0),
                      COALESCE(SUM(slot_end * COALESCE(real_time, -999999.0)), 0.0)
               FROM clear_price_curve WHERE area_code=?""",
            (AREA,),
        ).fetchone()
    stamp = (
        str(price_store.ROOT.resolve()),
        int(row[0]), int(row[1]), int(row[2]),
        str(row[3]), str(row[4]),
        round(float(row[5]), 3), round(float(row[6]), 3),
    )
    with _lock:
        if price_store.db_stamp() == db_st:
            _stamp_cache['db_stamp'] = db_st
            _stamp_cache['content'] = stamp
    return stamp


def load():
    """返回 {日期: {day_ahead: 96 点, real_time: 96 点, fetched_at}}，缺的点为 None。"""
    price_store.initialize()
    stamp = content_stamp()
    with _lock:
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
    with _lock:
        _cache['stamp'] = stamp
        _cache['days'] = days
    return days


def complete(values):
    return values is not None and all(v is not None for v in values)


def preliminary(date, fetched_at):
    """当天 23 点前拉到的实时价可能含预出清值。"""
    cutoff = datetime.fromisoformat(f'{date}T23:00:00+08:00')
    return datetime.fromisoformat(fetched_at) < cutoff
