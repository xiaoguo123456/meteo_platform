"""全国 29 省独立储能现货套利测算与收益排行引擎。

复用现有 `price.sqlite` 留存的 29 省分时电价与 `vpp.optimize` 的 HiGHS 线性规划求解器：
1. 将 24 点（小时）、96 点（15 分钟）和 5 分钟混合分辨率曲线统一重采样为标准 96 点；
2. 利用储能套利 LP 对装机功率的线性齐次性，按单位 1 MW / {duration} MWh 求解并缓存，
   任意装机规模线性缩放，实现 29 省榜单毫秒级交互响应。
"""

from __future__ import annotations

import hashlib
import logging
import math
import struct
import threading
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import numpy as np

from . import store as price_store
from .fetcher import areas as price_areas
from ..vpp import optimize

log = logging.getLogger(__name__)

SLOTS = 96
SLOT_MINUTES = 15
HOURS = 0.25
CST = timezone(timedelta(hours=8))

_curves_lock = threading.Lock()
_curves_cache: dict[str, Any] = {'stamp': None, 'data': None}
_curves_meta: dict[str, Any] = {
    'identity': None,
    'last_rev': 0,
    'digests': {},
    'da_version': 0,
    'rt_complete_version': 0,
}
_rank_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
_detail_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
_RESPONSE_CACHE_MAX = 64


def _curve_digest(curve: list[float | None]) -> bytes:
    """将完整 96 点价格序列压缩为 8 字节内容指纹，用于隔离无关写入的精确缓存失效。"""
    packed = struct.pack(f'<{SLOTS}d', *(float(v) for v in curve))
    return hashlib.blake2b(packed, digest_size=8).digest()


def _resample_day_to_96(rows: list[Any]) -> tuple[list[float | None], list[float | None], str]:
    """将单省单日任意分辨率（5min/15min/60min）的时段行按时长加权对齐到标准 96 点（0..1440 min）。"""
    da_num = [0.0] * SLOTS
    da_den = [0.0] * SLOTS
    rt_num = [0.0] * SLOTS
    rt_den = [0.0] * SLOTS
    fetched_at = ''
    prev_end = 0
    # 同日支持纯整点、半小时或 5/15 分钟混合。缺一行不能把下一口价延长到缺失时段。
    ends = [int(r['slot_end']) for r in rows]
    allowed = {60} if all(t % 60 == 0 for t in ends) else {30} if all(t % 30 == 0 for t in ends) else {5, 15}

    for r in rows:
        end = int(r['slot_end'])
        if end <= prev_end:
            continue
        start = prev_end
        prev_end = end
        if end > 1440 or end - start not in allowed or end % (end - start):
            continue
        da = r['day_ahead']
        rt = r['real_time']
        ft = r['fetched_at'] or ''
        if ft > fetched_at:
            fetched_at = ft

        first_idx = max(0, start // SLOT_MINUTES)
        last_idx = min(SLOTS - 1, (end - 1) // SLOT_MINUTES)
        for idx in range(first_idx, last_idx + 1):
            s0 = idx * SLOT_MINUTES
            s1 = s0 + SLOT_MINUTES
            overlap = min(end, s1) - max(start, s0)
            if overlap <= 0:
                continue
            if da is not None and math.isfinite(float(da)):
                da_num[idx] += float(da) * overlap
                da_den[idx] += overlap
            if rt is not None and math.isfinite(float(rt)):
                rt_num[idx] += float(rt) * overlap
                rt_den[idx] += overlap

    da_curve = [round(da_num[i] / da_den[i], 2) if da_den[i] == SLOT_MINUTES else None for i in range(SLOTS)]
    rt_curve = [round(rt_num[i] / rt_den[i], 2) if rt_den[i] == SLOT_MINUTES else None for i in range(SLOTS)]
    return da_curve, rt_curve, fetched_at


def _build_day_entry(day_rows: list[Any]) -> tuple[dict[str, Any] | None, tuple[bytes | None, bytes | None]]:
    da_curve, rt_curve, fetched_at = _resample_day_to_96(day_rows)
    da_complete = all(v is not None for v in da_curve)
    rt_complete = all(v is not None for v in rt_curve)
    if not da_complete and not rt_complete:
        return None, (None, None)
    da_sig = _curve_digest(da_curve) if da_complete else None
    rt_sig = _curve_digest(rt_curve) if rt_complete else None
    return (
        {
            'day_ahead': da_curve,
            'real_time': rt_curve,
            'da_complete': da_complete,
            'rt_complete': rt_complete,
            'fetched_at': fetched_at,
        },
        (da_sig, rt_sig),
    )


def _sync_curves() -> tuple[dict[str, dict[str, dict[str, Any]]], dict[tuple[str, str], tuple[bytes | None, bytes | None]]]:
    """线程安全地增量同步 96 点电价曲线：日内江苏单省实时更新仅重读该 1 天 96 行，不触动其余 28 省与历史日。"""
    price_store.initialize()
    stamp = price_store.db_stamp()
    ident = price_store.db_identity()
    if (
        _curves_cache['stamp'] == stamp
        and _curves_cache['data'] is not None
        and _curves_meta['identity'] == ident
    ):
        return _curves_cache['data'], _curves_meta['digests']

    with _curves_lock:
        stamp = price_store.db_stamp()
        ident = price_store.db_identity()
        if (
            _curves_cache['stamp'] == stamp
            and _curves_cache['data'] is not None
            and _curves_meta['identity'] == ident
        ):
            return _curves_cache['data'], _curves_meta['digests']

        cold_load = (
            _curves_cache['data'] is None
            or _curves_cache['stamp'] is None
            or _curves_meta['identity'] != ident
        )

        with price_store.db() as c:
            rev_row = c.execute('SELECT rev FROM curve_rev_seq WHERE id = 1').fetchone()
            cur_rev = int(rev_row[0]) if rev_row else 0
            if not cold_load and cur_rev < int(_curves_meta['last_rev']):
                cold_load = True

            if not cold_load:
                if cur_rev == int(_curves_meta['last_rev']):
                    _curves_cache['stamp'] = stamp
                    return _curves_cache['data'], _curves_meta['digests']

                dirty_pairs = [
                    (str(r[0]), str(r[1]))
                    for r in c.execute(
                        'SELECT area_code, trade_date FROM curve_day_meta WHERE rev > ?',
                        (int(_curves_meta['last_rev']),),
                    ).fetchall()
                ]
                if not dirty_pairs:
                    _curves_meta['last_rev'] = cur_rev
                    _curves_cache['stamp'] = stamp
                    return _curves_cache['data'], _curves_meta['digests']

                new_data: dict[str, dict[str, dict[str, Any]]] = dict(_curves_cache['data'])
                copied_areas: set[str] = set()
                new_digests: dict[tuple[str, str], tuple[bytes | None, bytes | None]] = dict(_curves_meta['digests'])
                da_changed = False
                rt_complete_changed = False

                for area_code, trade_date in dirty_pairs:
                    day_rows = c.execute(
                        'SELECT slot_end, day_ahead, real_time, fetched_at '
                        'FROM clear_price_curve WHERE area_code=? AND trade_date=? ORDER BY slot_end',
                        (area_code, trade_date),
                    ).fetchall()
                    old_da_sig, old_rt_sig = new_digests.get((area_code, trade_date), (None, None))
                    entry, (new_da_sig, new_rt_sig) = _build_day_entry(day_rows) if day_rows else (None, (None, None))
                    if entry is None:
                        if area_code in new_data and trade_date in new_data[area_code]:
                            if area_code not in copied_areas:
                                new_data[area_code] = dict(new_data[area_code])
                                copied_areas.add(area_code)
                            new_data[area_code].pop(trade_date, None)
                            if not new_data[area_code]:
                                new_data.pop(area_code, None)
                        new_digests.pop((area_code, trade_date), None)
                    else:
                        if area_code not in copied_areas:
                            new_data[area_code] = dict(new_data.get(area_code, {}))
                            copied_areas.add(area_code)
                        new_data[area_code][trade_date] = entry
                        new_digests[(area_code, trade_date)] = (new_da_sig, new_rt_sig)

                    if new_da_sig != old_da_sig:
                        da_changed = True
                    if new_rt_sig != old_rt_sig:
                        rt_complete_changed = True

                if da_changed:
                    _curves_meta['da_version'] = int(_curves_meta['da_version']) + 1
                if rt_complete_changed:
                    _curves_meta['rt_complete_version'] = int(_curves_meta['rt_complete_version']) + 1
                if da_changed or rt_complete_changed:
                    _rank_cache.clear()
                    _detail_cache.clear()
                _curves_meta['last_rev'] = cur_rev
                _curves_meta['digests'] = new_digests
                _curves_cache['data'] = new_data
                _curves_cache['stamp'] = stamp
                return new_data, new_digests

            rows = c.execute(
                'SELECT area_code, trade_date, slot_end, day_ahead, real_time, fetched_at '
                'FROM clear_price_curve ORDER BY area_code, trade_date, slot_end'
            ).fetchall()

        grouped: dict[tuple[str, str], list[Any]] = {}
        for r in rows:
            grouped.setdefault((r['area_code'], r['trade_date']), []).append(r)

        result: dict[str, dict[str, dict[str, Any]]] = {}
        digests: dict[tuple[str, str], tuple[bytes | None, bytes | None]] = {}
        for (area_code, trade_date), day_rows in grouped.items():
            entry, sig = _build_day_entry(day_rows)
            if entry is None:
                continue
            result.setdefault(area_code, {})[trade_date] = entry
            digests[(area_code, trade_date)] = sig

        _curves_meta['identity'] = ident
        _curves_meta['last_rev'] = cur_rev
        _curves_meta['digests'] = digests
        _curves_meta['da_version'] = int(_curves_meta['da_version']) + 1
        _curves_meta['rt_complete_version'] = int(_curves_meta['rt_complete_version']) + 1
        _rank_cache.clear()
        _detail_cache.clear()
        _curves_cache['stamp'] = stamp
        _curves_cache['data'] = result
        return result, digests


def load_all_96_curves() -> dict[str, dict[str, dict[str, Any]]]:
    """返回 {area_code: {trade_date: {day_ahead, real_time, da_complete, rt_complete, fetched_at}}}。"""
    data, _ = _sync_curves()
    return data


def da_curves_version() -> tuple[tuple[str, int, int], int]:
    """返回完整日前曲线的内容版本号（忽略日内江苏实时价局部更新与无关表写入）。"""
    _sync_curves()
    return (_curves_meta['identity'], int(_curves_meta['da_version']))


def storage_curves_version() -> tuple[tuple[str, int, int], int, int]:
    """返回储能套利引擎依赖的完整日前+完整实时曲线版本号（忽略日内不完整实时曲线更新）。"""
    _sync_curves()
    return (
        _curves_meta['identity'],
        int(_curves_meta['da_version']),
        int(_curves_meta['rt_complete_version']),
    )


def day_curve_digest(area_code: str, trade_date: str) -> tuple[bytes | None, bytes | None]:
    _, digests = _sync_curves()
    return digests.get((area_code, trade_date), (None, None))


def _unit_params(duration: float, round_trip_eff: float, max_cycles: float, degradation_cost: float) -> dict[str, float]:
    eta = math.sqrt(max(0.25, min(1.0, round_trip_eff)))
    return {
        'power_mw': 1.0,
        'capacity_mwh': duration,
        'charge_efficiency': eta,
        'discharge_efficiency': eta,
        'soc_min': 0.05,
        'soc_max': 0.95,
        'max_cycles': max_cycles,
        'degradation_cost': degradation_cost,
        'charge_fee': 0.0,
        'transmission_fee': 0.0,
        'aux_price': 0.0,
        'discharge_subsidy': 0.0,
    }


@lru_cache(maxsize=64)
def _classic_tou_unit(duration: float, round_trip_eff: float, max_cycles: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """固定“午充晚放”基线：按储能时长自适应午间低谷充电窗口与晚高峰放电窗口，避免长时储能被 2.5h 截断。"""
    params = _unit_params(duration, round_trip_eff, min(1.0, max_cycles), degradation_cost=0.0)
    eta = params['charge_efficiency']
    usable = duration * (params['soc_max'] - params['soc_min'])
    charge_slots = max(8, min(28, math.ceil((usable / eta) / HOURS) + 2))
    dis_slots = max(8, min(28, math.ceil((usable * eta) / HOURS) + 2))

    # 充电以 12:30（slot 50）为中心，放电以 19:00（slot 76）为中心
    c_start = max(36, 50 - charge_slots // 2)
    c_end = min(64, c_start + charge_slots)
    d_start = max(64, 76 - dis_slots // 2)
    d_end = min(92, d_start + dis_slots)

    tou = [350.0] * SLOTS
    for i in range(c_start, c_end):
        tou[i] = 100.0
    for i in range(d_start, d_end):
        tou[i] = 600.0
    c, d = optimize.solve(tou, params, adjust=False)
    return tuple(c), tuple(d)


def _eval_schedule(price: list[float], charge: list[float] | tuple[float, ...],
                   discharge: list[float] | tuple[float, ...], params: dict[str, float]) -> dict[str, float]:
    p = np.asarray(price, dtype=float)
    c = np.asarray(charge, dtype=float)
    d = np.asarray(discharge, dtype=float)
    gross = float(np.dot(p, d - c))
    deg = float(np.sum(d) * params['degradation_cost'])
    net = gross - deg
    total_charge = float(np.sum(c))
    total_discharge = float(np.sum(d))
    neg_charge = float(np.sum(c[p <= 0.0]))
    usable = params['capacity_mwh'] * (params['soc_max'] - params['soc_min'])
    cycles = (total_discharge / params['discharge_efficiency']) / max(usable, 1e-6)
    return {
        'gross': gross,
        'degradation': deg,
        'net': net,
        'charge_mwh': total_charge,
        'discharge_mwh': total_discharge,
        'neg_charge_mwh': neg_charge,
        'cycles': cycles,
    }


@lru_cache(maxsize=32768)
def _solve_day_unit(
    curve_sig: tuple[bytes | None, bytes | None],
    area_code: str,
    trade_date: str,
    duration: float,
    round_trip_eff: float,
    max_cycles: float,
    degradation_cost: float,
) -> dict[str, Any] | None:
    """求解单省单日在 1 MW / duration MWh 下的日前最优、固定午充晚放与实时先知上限（按单日曲线指纹缓存）。"""
    all_curves = load_all_96_curves()
    day = all_curves.get(area_code, {}).get(trade_date)
    if not day or not day['da_complete']:
        return None

    da = [float(v) for v in day['day_ahead']]
    rt = [float(v) for v in day['real_time']] if day['rt_complete'] else None
    params = _unit_params(duration, round_trip_eff, max_cycles, degradation_cost)

    c_da, d_da = optimize.solve(da, params, adjust=True)
    da_metrics = _eval_schedule(da, c_da, d_da, params)

    c_tou, d_tou = _classic_tou_unit(duration, round_trip_eff, max_cycles)
    tou_metrics = _eval_schedule(da, c_tou, d_tou, params)

    rt_metrics = None
    c_rt_t: tuple[float, ...] | None = None
    d_rt_t: tuple[float, ...] | None = None
    if rt is not None:
        c_rt, d_rt = optimize.solve(rt, params, adjust=True)
        rt_metrics = _eval_schedule(rt, c_rt, d_rt, params)
        c_rt_t = tuple(c_rt)
        d_rt_t = tuple(d_rt)

    da_arr = np.asarray(da, dtype=float)
    da_avg = float(np.mean(da_arr))
    da_min = float(np.min(da_arr))
    da_max = float(np.max(da_arr))
    spread = da_max - da_min
    neg_hours = float(np.sum(da_arr < 0.0) * HOURS)
    rt_avg = float(np.mean(np.asarray(rt, dtype=float))) if rt is not None else None

    return {
        'date': trade_date,
        'da_avg': da_avg,
        'rt_avg': rt_avg,
        'da_min': da_min,
        'da_max': da_max,
        'spread': spread,
        'neg_hours': neg_hours,
        'da_opt': da_metrics,
        'tou': tou_metrics,
        'rt_oracle': rt_metrics,
        'has_rt': rt is not None,
        'da_charge': tuple(c_da),
        'da_discharge': tuple(d_da),
        'rt_charge': c_rt_t,
        'rt_discharge': d_rt_t,
    }


def _filter_dates(dates: list[str], days: int, latest_global: str | None) -> list[str]:
    ordered = sorted(dates)
    if not ordered or days <= 0 or not latest_global:
        return ordered
    cutoff = (datetime.strptime(latest_global, '%Y-%m-%d') - timedelta(days=days - 1)).strftime('%Y-%m-%d')
    return [d for d in ordered if d >= cutoff]


def _aggregate_province(
    area_code: str,
    name: str,
    day_results: list[dict[str, Any]],
    power_mw: float,
    capacity_mwh: float,
    capex_per_kwh: float,
    om_rate: float,
    market: str,
) -> dict[str, Any]:
    capex = capacity_mwh * 1000.0 * capex_per_kwh
    om_year = capex * om_rate
    n = len(day_results)
    if n == 0:
        return {
            'area_code': area_code,
            'province_code': area_code[:6],
            'name': name,
            'status': 'no_curve',
            'valid_days': 0,
            'rt_days': 0,
            'first_date': None,
            'last_date': None,
            'avg_da_price': None,
            'avg_spread': None,
            'max_spread': None,
            'negative_hours': 0.0,
            'negative_charge_share': 0.0,
            'total_profit': None,
            'daily_profit': None,
            'annual_profit_per_mw': None,
            'annual_net_cash': None,
            'tou_total_profit': None,
            'vs_tou_gain': None,
            'rt_oracle_total_profit': None,
            'rt_extra_potential': None,
            'avg_daily_cycles': None,
            'total_discharge_mwh': 0.0,
            'capex': round(capex, 1),
            'om_year': round(om_year, 1),
            'payback_years': None,
        }

    # 按所选市场口径汇总主收益（real_time 口径仅在有实时曲线的日子按实时先知算，缺实时价日回落日前）
    def main_m(r: dict[str, Any]) -> dict[str, float]:
        if market == 'real_time' and r['rt_oracle'] is not None:
            return r['rt_oracle']
        return r['da_opt']

    total_net = sum(main_m(r)['net'] for r in day_results) * power_mw
    total_gross = sum(main_m(r)['gross'] for r in day_results) * power_mw
    total_tou = sum(r['tou']['net'] for r in day_results) * power_mw
    total_charge = sum(main_m(r)['charge_mwh'] for r in day_results) * power_mw
    total_neg_charge = sum(main_m(r)['neg_charge_mwh'] for r in day_results) * power_mw
    total_discharge = sum(main_m(r)['discharge_mwh'] for r in day_results) * power_mw
    avg_cycles = sum(main_m(r)['cycles'] for r in day_results) / n

    rt_rows = [r for r in day_results if r['rt_oracle'] is not None]
    rt_days = len(rt_rows)
    rt_oracle_total = (
        sum((r['rt_oracle']['net'] if r['rt_oracle'] is not None else r['da_opt']['net']) for r in day_results) * power_mw
        if rt_days > 0 else None
    )
    da_opt_total = sum(r['da_opt']['net'] for r in day_results) * power_mw
    rt_extra = round(rt_oracle_total - da_opt_total, 1) if rt_oracle_total is not None else None

    daily_profit = total_net / n
    annual_profit_per_mw = (daily_profit * 365.0) / max(power_mw, 1e-6)
    # 静态现金流不重复扣除电池损耗（与 VPP 盈亏测算一致：损耗视为投资折旧，年化毛现金流扣年运维）
    annual_net_cash = (total_gross / n) * 365.0 - om_year
    payback = (capex / annual_net_cash) if annual_net_cash > 0 and capex > 0 else None

    return {
        'area_code': area_code,
        'province_code': area_code[:6],
        'name': name,
        'status': 'ok',
        'valid_days': n,
        'rt_days': rt_days,
        'first_date': day_results[0]['date'],
        'last_date': day_results[-1]['date'],
        'avg_da_price': round(sum(r['da_avg'] for r in day_results) / n, 1),
        'avg_spread': round(sum(r['spread'] for r in day_results) / n, 1),
        'max_spread': round(max(r['spread'] for r in day_results), 1),
        'negative_hours': round(sum(r['neg_hours'] for r in day_results), 2),
        'negative_charge_share': round((total_neg_charge / total_charge) if total_charge > 1e-6 else 0.0, 4),
        'total_profit': round(total_net, 1),
        'daily_profit': round(daily_profit, 1),
        'annual_profit_per_mw': round(annual_profit_per_mw, 1),
        'annual_net_cash': round(annual_net_cash, 1),
        'tou_total_profit': round(total_tou, 1),
        'vs_tou_gain': round(total_net - total_tou, 1),
        'rt_oracle_total_profit': round(rt_oracle_total, 1) if rt_oracle_total is not None else None,
        'rt_extra_potential': rt_extra,
        'avg_daily_cycles': round(avg_cycles, 2),
        'total_discharge_mwh': round(total_discharge, 2),
        'capex': round(capex, 1),
        'om_year': round(om_year, 1),
        'payback_years': round(payback, 2) if payback is not None else None,
    }


def storage_rank(
    *,
    days: int = 30,
    power_mw: float = 10.0,
    capacity_mwh: float = 20.0,
    round_trip_eff: float = 0.85,
    max_cycles: float = 1.0,
    degradation_cost: float = 50.0,
    capex_per_kwh: float = 800.0,
    om_rate: float = 0.02,
    market: str = 'day_ahead',
    include_top_detail: bool = False,
) -> dict[str, Any]:
    """计算全国 29 省独立储能现货套利排行。"""
    all_curves, digests = _sync_curves()
    ver = storage_curves_version()
    duration = round(capacity_mwh / max(power_mw, 0.01), 4)
    eff_key = round(round_trip_eff, 4)
    cyc_key = round(max_cycles, 3)
    deg_key = round(degradation_cost, 2)

    cache_key = (
        ver, days, round(power_mw, 4), round(capacity_mwh, 4),
        eff_key, cyc_key, deg_key, round(capex_per_kwh, 2), round(om_rate, 4),
        market, bool(include_top_detail),
    )
    cached = _rank_cache.get(cache_key)
    if cached is not None:
        return cached

    all_dates = sorted({d for by_date in all_curves.values() for d, v in by_date.items() if v['da_complete']})
    latest_global = all_dates[-1] if all_dates else None
    window_dates = _filter_dates(all_dates, days, latest_global)

    known_areas = price_areas()
    area_map = {a['code']: a['name'] for a in known_areas}
    for code in all_curves:
        area_map.setdefault(code, code)

    items: list[dict[str, Any]] = []
    for code, name in area_map.items():
        by_date = all_curves.get(code, {})
        prov_dates = _filter_dates(
            [d for d, v in by_date.items() if v['da_complete']],
            days,
            latest_global,
        )
        day_results = []
        for d in prov_dates:
            sig = digests.get((code, d), (None, None))
            solved = _solve_day_unit(sig, code, d, duration, eff_key, cyc_key, deg_key)
            if solved is not None:
                day_results.append(solved)
        items.append(
            _aggregate_province(code, name, day_results, power_mw, capacity_mwh, capex_per_kwh, om_rate, market)
        )

    items.sort(key=lambda x: (x['status'] != 'ok', -(x['annual_profit_per_mw'] or -1e18), x['area_code']))
    rank_idx = 0
    for item in items:
        if item['status'] == 'ok':
            rank_idx += 1
            item['rank'] = rank_idx
        else:
            item['rank'] = None

    active = [i for i in items if i['status'] == 'ok']
    best = active[0] if active else None
    avg_annual = round(sum(i['annual_profit_per_mw'] for i in active) / len(active), 1) if active else None
    avg_spread = round(sum(i['avg_spread'] for i in active) / len(active), 1) if active else None

    result: dict[str, Any] = {
        'generated_at': datetime.now(CST).isoformat(timespec='seconds'),
        'params': {
            'days': days,
            'power_mw': power_mw,
            'capacity_mwh': capacity_mwh,
            'duration_hours': round(duration, 2),
            'round_trip_eff': eff_key,
            'max_cycles': cyc_key,
            'degradation_cost': deg_key,
            'capex_per_kwh': capex_per_kwh,
            'om_rate': om_rate,
            'market': market,
        },
        'window': {
            'first_date': window_dates[0] if window_dates else None,
            'last_date': window_dates[-1] if window_dates else None,
            'total_days': len(window_dates),
        },
        'summary': {
            'total_areas': len(items),
            'active_areas': len(active),
            'top_area': best['name'] if best else None,
            'top_area_code': best['area_code'] if best else None,
            'top_annual_profit_per_mw': best['annual_profit_per_mw'] if best else None,
            'top_payback_years': best['payback_years'] if best else None,
            'avg_annual_profit_per_mw': avg_annual,
            'avg_spread': avg_spread,
        },
        'items': items,
    }
    if include_top_detail and best is not None:
        result['top_detail'] = storage_detail(
            area_code=best['area_code'],
            date='',
            days=days,
            power_mw=power_mw,
            capacity_mwh=capacity_mwh,
            round_trip_eff=round_trip_eff,
            max_cycles=max_cycles,
            degradation_cost=degradation_cost,
            capex_per_kwh=capex_per_kwh,
            om_rate=om_rate,
            market=market,
        )
    if len(_rank_cache) >= _RESPONSE_CACHE_MAX:
        _rank_cache.clear()
    _rank_cache[cache_key] = result
    return result


def storage_detail(
    *,
    area_code: str,
    date: str = '',
    days: int = 30,
    power_mw: float = 10.0,
    capacity_mwh: float = 20.0,
    round_trip_eff: float = 0.85,
    max_cycles: float = 1.0,
    degradation_cost: float = 50.0,
    capex_per_kwh: float = 800.0,
    om_rate: float = 0.02,
    market: str = 'day_ahead',
) -> dict[str, Any]:
    """返回单省近 N 天逐日套利明细 + 指定交易日（默认最高收益日或最新日）96 点充放电/SOC 曲线。"""
    all_curves, digests = _sync_curves()
    ver = storage_curves_version()
    duration = round(capacity_mwh / max(power_mw, 0.01), 4)
    eff_key = round(round_trip_eff, 4)
    cyc_key = round(max_cycles, 3)
    deg_key = round(degradation_cost, 2)

    cache_key = (
        ver, area_code, date, days, round(power_mw, 4), round(capacity_mwh, 4),
        eff_key, cyc_key, deg_key, round(capex_per_kwh, 2), round(om_rate, 4), market,
    )
    cached = _detail_cache.get(cache_key)
    if cached is not None:
        return cached

    all_dates = sorted({d for by_date in all_curves.values() for d, v in by_date.items() if v['da_complete']})
    latest_global = all_dates[-1] if all_dates else None

    area_map = {a['code']: a['name'] for a in price_areas()}
    name = area_map.get(area_code, area_code)
    by_date = all_curves.get(area_code, {})
    prov_dates = _filter_dates(
        [d for d, v in by_date.items() if v['da_complete']],
        days,
        latest_global,
    )

    day_results = []
    solved_by_date: dict[str, dict[str, Any]] = {}
    for d in prov_dates:
        sig = digests.get((area_code, d), (None, None))
        solved = _solve_day_unit(sig, area_code, d, duration, eff_key, cyc_key, deg_key)
        if solved is not None:
            day_results.append(solved)
            solved_by_date[d] = solved

    summary = _aggregate_province(area_code, name, day_results, power_mw, capacity_mwh, capex_per_kwh, om_rate, market)

    daily = []
    for r in day_results:
        m = r['rt_oracle'] if (market == 'real_time' and r['rt_oracle'] is not None) else r['da_opt']
        daily.append({
            'date': r['date'],
            'da_avg': round(r['da_avg'], 1),
            'rt_avg': round(r['rt_avg'], 1) if r['rt_avg'] is not None else None,
            'spread': round(r['spread'], 1),
            'neg_hours': round(r['neg_hours'], 2),
            'profit': round(m['net'] * power_mw, 1),
            'tou_profit': round(r['tou']['net'] * power_mw, 1),
            'rt_oracle_profit': round(r['rt_oracle']['net'] * power_mw, 1) if r['rt_oracle'] is not None else None,
            'cycles': round(m['cycles'], 2),
            'discharge_mwh': round(m['discharge_mwh'] * power_mw, 2),
        })

    # 选择展示 96 点充放电曲线的日期：优先用户指定日，否则选窗口内最新一日
    selected_date = date if (date and date in by_date and by_date[date]['da_complete']) else (prov_dates[-1] if prov_dates else '')
    day_detail = None
    if selected_date:
        day_raw = by_date[selected_date]
        da = [float(v) for v in day_raw['day_ahead']]
        rt = [float(v) for v in day_raw['real_time']] if day_raw['rt_complete'] else None
        use_rt = market == 'real_time' and rt is not None
        target_price = rt if use_rt else da
        unit_p = _unit_params(duration, eff_key, cyc_key, deg_key)
        cached_solved = solved_by_date.get(selected_date)
        if cached_solved is None:
            sig = digests.get((area_code, selected_date), (None, None))
            cached_solved = _solve_day_unit(sig, area_code, selected_date, duration, eff_key, cyc_key, deg_key)
        if cached_solved is not None and use_rt and cached_solved.get('rt_charge') is not None:
            c_u = cached_solved['rt_charge']
            d_u = cached_solved['rt_discharge']
        elif cached_solved is not None and not use_rt:
            c_u = cached_solved['da_charge']
            d_u = cached_solved['da_discharge']
        else:
            c_u, d_u = optimize.solve(target_price, unit_p, adjust=True)
        charge = [round(v * power_mw, 4) for v in c_u]
        discharge = [round(v * power_mw, 4) for v in d_u]
        full_p = {**unit_p, 'power_mw': power_mw, 'capacity_mwh': capacity_mwh}
        soc = optimize.soc_curve(charge, discharge, full_p)
        ev = _eval_schedule(target_price, charge, discharge, full_p)
        day_detail = {
            'date': selected_date,
            'market_used': 'real_time' if use_rt else 'day_ahead',
            'day_ahead': da,
            'real_time': rt if rt is not None else day_raw['real_time'],
            'charge': charge,
            'discharge': discharge,
            'soc': soc,
            'profit': round(ev['net'], 1),
            'gross': round(ev['gross'], 1),
            'degradation': round(ev['degradation'], 1),
            'discharge_mwh': round(ev['discharge_mwh'], 2),
            'cycles': round(ev['cycles'], 2),
            'spread': round(max(da) - min(da), 1),
        }

    result = {
        'area_code': area_code,
        'name': name,
        'summary': summary,
        'daily': daily,
        'day_detail': day_detail,
    }
    if len(_detail_cache) >= _RESPONSE_CACHE_MAX:
        _detail_cache.clear()
    _detail_cache[cache_key] = result
    return result


def warm_readonly_caches() -> None:
    """Web 进程启动后轻量只读预热 96 点电价曲线与默认 30 天全国储能套利榜，避免冷启动首请求卡顿。"""
    try:
        storage_rank(days=30, include_top_detail=True)
    except Exception:
        log.debug('储能套利只读预热跳过', exc_info=True)
