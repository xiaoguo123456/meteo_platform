"""全国省级电力现货 DART（实时 − 日前）价差统计、分时胜率与气象情景偏向引擎。

严格只统计日前（DA）与实时（RT）均完整的历史交易日，排除日内未出清完的局部曲线，
避免盘中预出清数据污染价差均值、胜率与热力矩阵。
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..vpp import forecast as vpp_forecast
from . import arbitrage, store as price_store
from .fetcher import areas as price_areas
from .nexus import GRID_PROFILES

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_DART_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_DART_CACHE_MAX = 64
_MATRIX_MAX_DAYS = 30


def _r1(v: float) -> float:
    return round(float(v), 1)


def _r2(v: float) -> float:
    return round(float(v), 2)


def _weekday_label(iso_date: str) -> str:
    try:
        return _WEEKDAY_CN[date.fromisoformat(iso_date).weekday()]
    except ValueError:
        return ""


def _area_name_map() -> dict[str, str]:
    names = {code: str(p["name"]) for code, p in GRID_PROFILES.items()}
    try:
        for item in price_areas():
            code = str(item.get("code") or "")
            name = str(item.get("name") or "")
            if code and name and code not in names:
                names[code] = name
    except Exception:
        pass
    return names


def _build_regime_stats(
    label: str,
    day_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not day_rows:
        return None
    mat = np.asarray([r["hourly_dart"] for r in day_rows], dtype=float)  # (N, 24)
    flat = mat.ravel()
    midday = mat[:, 11:15].ravel()
    evening = mat[:, 17:21].ravel()
    return {
        "label": label,
        "days": len(day_rows),
        "mean_dart": _r1(float(np.mean(flat))),
        "abs_mean_dart": _r1(float(np.mean(np.abs(flat)))),
        "rt_higher_pct": _r1(float(np.mean(flat > 0.0) * 100.0)),
        "midday_dart": _r1(float(np.mean(midday))),
        "evening_dart": _r1(float(np.mean(evening))),
    }


def province_dart_analysis(
    area_code: str,
    *,
    days: int = 30,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """计算指定电网区近 N 天完整日前+实时配对日的 DART（RT − DA）价差结构与热力矩阵。"""
    from ..grid import verification

    code = (area_code or "").strip()
    if not code:
        raise ValueError("缺少电网区域代码")

    days_req = int(days)
    if days_req not in (0, 7, 14, 30, 60, 90):
        days_req = max(0, min(365, days_req))

    curves_ver = arbitrage.storage_curves_version()
    verif_stamp = verification.db_stamp(data_dir)
    cache_key = (code, days_req, curves_ver, verif_stamp)
    cached = _DART_CACHE.get(cache_key)
    if cached is not None:
        return cached

    all_curves = arbitrage.load_all_96_curves()
    names = _area_name_map()

    available_areas: list[dict[str, Any]] = []
    for ac, by_date in all_curves.items():
        paired_cnt = sum(
            1
            for entry in by_date.values()
            if entry.get("da_complete") and entry.get("rt_complete")
        )
        if paired_cnt > 0:
            available_areas.append(
                {
                    "area_code": ac,
                    "name": names.get(ac, ac),
                    "paired_days": paired_cnt,
                }
            )
    available_areas.sort(key=lambda x: (-x["paired_days"], x["area_code"]))

    area_name = names.get(code, code)
    area_days_map = all_curves.get(code) or {}
    paired_dates = sorted(
        d
        for d, entry in area_days_map.items()
        if entry.get("da_complete") and entry.get("rt_complete")
    )
    total_paired = len(paired_dates)
    if days_req > 0 and len(paired_dates) > days_req:
        selected_dates = paired_dates[-days_req:]
    else:
        selected_dates = paired_dates

    if not selected_dates:
        empty_result: dict[str, Any] = {
            "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
            "area_code": code,
            "name": area_name,
            "days_requested": days_req,
            "total_paired_days": total_paired,
            "paired_days": 0,
            "first_date": None,
            "last_date": None,
            "has_data": False,
            "summary": None,
            "hourly": [],
            "matrix": [],
            "regimes": [],
            "available_areas": available_areas,
        }
        if len(_DART_CACHE) >= _DART_CACHE_MAX:
            _DART_CACHE.clear()
        _DART_CACHE[cache_key] = empty_result
        return empty_result

    day_records: list[dict[str, Any]] = []
    da_mat_list: list[np.ndarray] = []
    rt_mat_list: list[np.ndarray] = []
    dart_mat_list: list[np.ndarray] = []

    for d_str in selected_dates:
        entry = area_days_map[d_str]
        da_96 = np.asarray(entry["day_ahead"], dtype=float)
        rt_96 = np.asarray(entry["real_time"], dtype=float)
        if len(da_96) != 96 or len(rt_96) != 96:
            continue
        if not (np.isfinite(da_96).all() and np.isfinite(rt_96).all()):
            continue
        da_24 = np.mean(da_96.reshape(24, 4), axis=1)
        rt_24 = np.mean(rt_96.reshape(24, 4), axis=1)
        dart_24 = rt_24 - da_24

        da_mat_list.append(da_24)
        rt_mat_list.append(rt_24)
        dart_mat_list.append(dart_24)

        day_records.append(
            {
                "date": d_str,
                "weekday": _weekday_label(d_str),
                "is_rest_day": bool(vpp_forecast.rest_day(d_str)),
                "mean_da": _r1(float(np.mean(da_24))),
                "mean_rt": _r1(float(np.mean(rt_24))),
                "mean_dart": _r1(float(np.mean(dart_24))),
                "max_pos_dart": _r1(float(np.max(dart_24))),
                "max_neg_dart": _r1(float(np.min(dart_24))),
                "hourly_dart": [_r1(v) for v in dart_24],
            }
        )

    if not day_records:
        raise ValueError(f"{area_name} 暂无完整的日前与实时配对电价曲线")

    da_mat = np.vstack(da_mat_list)
    rt_mat = np.vstack(rt_mat_list)
    dart_mat = np.vstack(dart_mat_list)
    n_days = int(dart_mat.shape[0])

    hourly_out: list[dict[str, Any]] = []
    for h in range(24):
        col = dart_mat[:, h]
        hourly_out.append(
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "mean_da": _r1(float(np.mean(da_mat[:, h]))),
                "mean_rt": _r1(float(np.mean(rt_mat[:, h]))),
                "mean_dart": _r1(float(np.mean(col))),
                "median_dart": _r1(float(np.median(col))),
                "p10_dart": _r1(float(np.percentile(col, 10))),
                "p90_dart": _r1(float(np.percentile(col, 90))),
                "rt_higher_pct": _r1(float(np.mean(col > 0.0) * 100.0)),
                "samples": n_days,
            }
        )

    flat_dart = dart_mat.ravel()
    max_pos_h = max(hourly_out, key=lambda r: r["mean_dart"])
    max_neg_h = min(hourly_out, key=lambda r: r["mean_dart"])

    summary = {
        "mean_dart": _r1(float(np.mean(flat_dart))),
        "median_dart": _r1(float(np.median(flat_dart))),
        "abs_mean_dart": _r1(float(np.mean(np.abs(flat_dart)))),
        "rt_higher_pct": _r1(float(np.mean(flat_dart > 0.0) * 100.0)),
        "p10_dart": _r1(float(np.percentile(flat_dart, 10))),
        "p90_dart": _r1(float(np.percentile(flat_dart, 90))),
        "max_pos_hour": {
            "hour": max_pos_h["hour"],
            "time": max_pos_h["time"],
            "mean_dart": max_pos_h["mean_dart"],
            "rt_higher_pct": max_pos_h["rt_higher_pct"],
        },
        "max_neg_hour": {
            "hour": max_neg_h["hour"],
            "time": max_neg_h["time"],
            "mean_dart": max_neg_h["mean_dart"],
            "rt_higher_pct": max_neg_h["rt_higher_pct"],
        },
    }

    # 情景分组统计：作息日 +（若具备足够 D+1 物理快照则补充）高/低新能源出力日
    regimes: list[dict[str, Any]] = []
    work_days = [r for r in day_records if not r["is_rest_day"]]
    rest_days = [r for r in day_records if r["is_rest_day"]]
    if len(work_days) >= 2 and len(rest_days) >= 1:
        st_w = _build_regime_stats("工作日", work_days)
        st_r = _build_regime_stats("周末/节假日", rest_days)
        if st_w:
            regimes.append(st_w)
        if st_r:
            regimes.append(st_r)

    try:
        ref_after = (date.fromisoformat(day_records[-1]["date"]) + timedelta(days=1)).isoformat()
        span_days = max(60, (date.fromisoformat(day_records[-1]["date"]) - date.fromisoformat(day_records[0]["date"])).days + 5)
        snaps = verification.load_historical_snapshots(
            before_date=ref_after,
            lookback_days=min(180, span_days),
            area_codes=[code],
            model=None,
            engine_version=None,
            data_dir=data_dir,
        ).get(code, {})
        matched_re: list[tuple[float, dict[str, Any]]] = []
        for rec in day_records:
            rows = snaps.get(rec["date"])
            if not rows:
                continue
            re_sum = sum(float(r.get("re_avail_gw") or 0.0) for r in rows)
            ld_sum = sum(float(r.get("load_gw") or 0.0) for r in rows)
            if ld_sum > 0.1 and math.isfinite(re_sum):
                matched_re.append((re_sum / ld_sum, rec))
        if len(matched_re) >= 6:
            matched_re.sort(key=lambda x: x[0])
            mid = len(matched_re) // 2
            low_re_rows = [r for _, r in matched_re[:mid]]
            high_re_rows = [r for _, r in matched_re[mid:]]
            st_hi = _build_regime_stats("高风光出力日", high_re_rows)
            st_lo = _build_regime_stats("低风光出力日", low_re_rows)
            if st_hi:
                regimes.append(st_hi)
            if st_lo:
                regimes.append(st_lo)
    except Exception as exc:
        log.debug("DART snapshot regime join skipped for %s: %s", code, exc)

    # 热力矩阵最多返回最近 30 天，按日期倒序便于交易员先看最近一周变化
    matrix = list(reversed(day_records[-_MATRIX_MAX_DAYS:]))

    result = {
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "area_code": code,
        "name": area_name,
        "days_requested": days_req,
        "total_paired_days": total_paired,
        "paired_days": n_days,
        "first_date": day_records[0]["date"],
        "last_date": day_records[-1]["date"],
        "has_data": True,
        "summary": summary,
        "hourly": hourly_out,
        "matrix": matrix,
        "regimes": regimes,
        "available_areas": available_areas,
    }
    if len(_DART_CACHE) >= _DART_CACHE_MAX:
        _DART_CACHE.clear()
    _DART_CACHE[cache_key] = result
    return result
