"""单省电价预测深度分析引擎：竞价空间拆解、历次起报漂移追踪、量价历史散点拟合。

全部指标均由确定性数值计算产出，严格复用现有调度快照、`forecast_revisions` 与 `price.sqlite`，
独立单省按需计算并受小容量有界 LRU 缓存保护，不膨胀全国总览接口体积。
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..price import arbitrage as price_arb
from . import price_forecast, verification
from .metrics import complete_physical_day

CST = timezone(timedelta(hours=8))

_ANALYSIS_CACHE: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
_ANALYSIS_CACHE_MAX = 16
_ANALYSIS_CACHE_TTL = 900.0


def _r1(v: float) -> float:
    return round(float(v), 1)


def _r2(v: float) -> float:
    return round(float(v), 2)


def _period_for_hour(hour: int) -> str:
    if 10 <= hour <= 15:
        return "valley"
    if 17 <= hour <= 21:
        return "peak"
    return "other"


def _row_re_actual(row: dict[str, Any]) -> float:
    if row.get("re_actual_gw") is not None:
        return float(row["re_actual_gw"])
    avail = float(row.get("re_avail_gw") or 0.0)
    curt = float(row.get("re_curtail_gw") or 0.0)
    return max(0.0, avail - curt)


def _row_bidding_space(row: dict[str, Any]) -> float:
    if row.get("bidding_space_gw") is not None:
        return float(row["bidding_space_gw"])
    load = float(row.get("load_gw") or 0.0)
    net_exp = float(row.get("net_export_gw") or 0.0)
    re_act = _row_re_actual(row)
    hyd = float(row.get("hydro_floor_gw") or 0.0)
    nuc = float(row.get("nuclear_floor_gw") or 0.0)
    return load + net_exp - re_act - hyd - nuc


def _format_revision_label(revision_slot: str, issued_at: str) -> str:
    """将 6h 批次键格式化为紧凑中文标签，例如 '01-02 06时'。"""
    src = revision_slot or issued_at
    if len(src) >= 13 and src[4] == "-" and src[7] == "-":
        return f"{src[5:10]} {src[11:13]}时"
    return src[:13]


def _build_bidding_space_section(
    target_rows: list[dict[str, Any]],
    fc_hourly: list[dict[str, Any]],
    hist_snaps: dict[str, list[dict[str, Any]]],
    chosen_date: str,
) -> dict[str, Any]:
    by_h_fc = {int(r["hour"]): r for r in fc_hourly}
    ordered = sorted(target_rows, key=lambda r: int(r.get("hour", 0)))
    has_ws_split = all(
        r.get("wind_actual_gw") is not None and r.get("solar_actual_gw") is not None
        for r in ordered
    )

    hourly: list[dict[str, Any]] = []
    for r in ordered:
        h = int(r.get("hour", 0))
        load = _r2(float(r.get("load_gw") or 0.0))
        net_exp = _r2(float(r.get("net_export_gw") or 0.0))
        re_act = _r2(_row_re_actual(r))
        wind = _r2(float(r["wind_actual_gw"])) if has_ws_split else None
        solar = _r2(float(r["solar_actual_gw"])) if has_ws_split else None
        hyd = _r2(float(r.get("hydro_floor_gw") or 0.0))
        nuc = _r2(float(r.get("nuclear_floor_gw") or 0.0))
        hn = _r2(hyd + nuc)
        bid = _r2(_row_bidding_space(r))
        nl = _r2(float(r.get("net_load_gw") or (load - re_act)))
        curt = _r2(float(r.get("re_curtail_gw") or 0.0))
        fc_row = by_h_fc.get(h)
        hourly.append(
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "load_gw": load,
                "wind_actual_gw": wind,
                "solar_actual_gw": solar,
                "re_actual_gw": re_act,
                "re_curtail_gw": curt,
                "net_export_gw": net_exp,
                "hydro_floor_gw": hyd,
                "nuclear_floor_gw": nuc,
                "hydro_nuclear_gw": hn,
                "net_load_gw": nl,
                "bidding_space_gw": bid,
                "price_p50": _r1(float(fc_row["p50"])) if fc_row and fc_row.get("p50") is not None else None,
            }
        )

    bid_vals = [r["bidding_space_gw"] for r in hourly]
    min_row = min(hourly, key=lambda r: r["bidding_space_gw"])
    max_row = max(hourly, key=lambda r: r["bidding_space_gw"])
    midday_rows = [r for r in hourly if 10 <= r["hour"] <= 15]
    evening_rows = [r for r in hourly if 17 <= r["hour"] <= 22]
    midday_min_row = min(midday_rows, key=lambda r: r["bidding_space_gw"]) if midday_rows else min_row
    evening_max_row = max(evening_rows, key=lambda r: r["bidding_space_gw"]) if evening_rows else max_row

    avg_bid = _r2(float(np.mean(bid_vals))) if bid_vals else 0.0
    avg_load = _r2(float(np.mean([r["load_gw"] for r in hourly]))) if hourly else 0.0
    avg_re = _r2(float(np.mean([r["re_actual_gw"] for r in hourly]))) if hourly else 0.0
    avg_wind = _r2(float(np.mean([r["wind_actual_gw"] for r in hourly]))) if (hourly and has_ws_split) else None
    avg_solar = _r2(float(np.mean([r["solar_actual_gw"] for r in hourly]))) if (hourly and has_ws_split) else None
    avg_exp = _r2(float(np.mean([r["net_export_gw"] for r in hourly]))) if hourly else 0.0
    avg_hn = _r2(float(np.mean([r["hydro_nuclear_gw"] for r in hourly]))) if hourly else 0.0

    # 与近 7 日历史快照比对，计算日均竞价空间偏离及主导驱动分项
    recent_dates = sorted(d for d in hist_snaps.keys() if d < chosen_date)[-7:]
    hist_bid_avgs: list[float] = []
    hist_load_avgs: list[float] = []
    hist_re_avgs: list[float] = []
    hist_wind_avgs: list[float] = []
    hist_solar_avgs: list[float] = []
    hist_exp_avgs: list[float] = []

    for d_str in recent_dates:
        h_rows = hist_snaps[d_str]
        if not complete_physical_day(h_rows):
            continue
        hist_load_avgs.append(float(np.mean([float(x.get("load_gw") or 0.0) for x in h_rows])))
        hist_re_avgs.append(float(np.mean([_row_re_actual(x) for x in h_rows])))
        if all(x.get("bidding_space_gw") is not None for x in h_rows):
            hist_bid_avgs.append(float(np.mean([float(x["bidding_space_gw"]) for x in h_rows])))
        if all(x.get("wind_actual_gw") is not None and x.get("solar_actual_gw") is not None for x in h_rows):
            hist_wind_avgs.append(float(np.mean([float(x["wind_actual_gw"]) for x in h_rows])))
            hist_solar_avgs.append(float(np.mean([float(x["solar_actual_gw"]) for x in h_rows])))
        if all(x.get("net_export_gw") is not None for x in h_rows):
            hist_exp_avgs.append(float(np.mean([float(x["net_export_gw"]) for x in h_rows])))

    hist_7d_avg = _r2(float(np.mean(hist_bid_avgs))) if len(hist_bid_avgs) >= 2 else None
    delta_vs_7d = _r2(avg_bid - hist_7d_avg) if hist_7d_avg is not None else None

    # 识别对竞价空间变动影响最大的单一因子（影响方向均折算为对竞价空间的增/减 GW）
    dominant_driver = ""
    if len(hist_load_avgs) >= 3:
        impacts: list[tuple[float, str]] = []
        d_load = avg_load - float(np.mean(hist_load_avgs))
        impacts.append((abs(d_load), f"负荷{'偏高' if d_load >= 0 else '偏低'} {d_load:+.1f} GW"))
        if has_ws_split and len(hist_wind_avgs) >= 3 and avg_wind is not None and avg_solar is not None:
            d_wind = avg_wind - float(np.mean(hist_wind_avgs))
            d_solar = avg_solar - float(np.mean(hist_solar_avgs))
            impacts.append((abs(d_wind), f"风电{'走强' if d_wind >= 0 else '偏弱'} {(-d_wind):+.1f} GW"))
            impacts.append((abs(d_solar), f"光伏{'走强' if d_solar >= 0 else '偏弱'} {(-d_solar):+.1f} GW"))
        else:
            d_re = avg_re - float(np.mean(hist_re_avgs))
            impacts.append((abs(d_re), f"风光{'走强' if d_re >= 0 else '偏弱'} {(-d_re):+.1f} GW"))
        if len(hist_exp_avgs) >= 3:
            d_exp = avg_exp - float(np.mean(hist_exp_avgs))
            impacts.append((abs(d_exp), f"外送{'增加' if d_exp >= 0 else '减少'} {d_exp:+.1f} GW"))
        top_mag, top_lbl = max(impacts, key=lambda it: it[0])
        if top_mag >= 0.2:
            dominant_driver = top_lbl

    if not dominant_driver:
        # 历史分项样本不足时，按当日结构给出最显著扣减/增量项
        parts: list[tuple[float, str]] = [
            (avg_re, f"风光抵减 {avg_re:.1f} GW"),
            (abs(avg_exp), f"联络线{'净送出' if avg_exp >= 0 else '净受入'} {abs(avg_exp):.1f} GW"),
            (avg_hn, f"水核基荷 {avg_hn:.1f} GW"),
        ]
        _, dominant_driver = max(parts, key=lambda it: it[0])

    return {
        "has_wind_solar_split": has_ws_split,
        "summary": {
            "avg_gw": avg_bid,
            "min_gw": min_row["bidding_space_gw"],
            "min_hour": min_row["hour"],
            "max_gw": max_row["bidding_space_gw"],
            "max_hour": max_row["hour"],
            "midday_min_gw": midday_min_row["bidding_space_gw"],
            "midday_min_hour": midday_min_row["hour"],
            "evening_max_gw": evening_max_row["bidding_space_gw"],
            "evening_max_hour": evening_max_row["hour"],
            "evening_ramp_gw": _r2(max(0.0, evening_max_row["bidding_space_gw"] - midday_min_row["bidding_space_gw"])),
            "avg_load_gw": avg_load,
            "avg_wind_gw": avg_wind,
            "avg_solar_gw": avg_solar,
            "avg_re_gw": avg_re,
            "avg_net_export_gw": avg_exp,
            "avg_hydro_nuclear_gw": avg_hn,
            "hist_7d_avg_gw": hist_7d_avg,
            "delta_vs_7d_gw": delta_vs_7d,
            "dominant_driver": dominant_driver,
        },
        "hourly": hourly,
    }


def _extract_revision_series(
    rev: dict[str, Any],
    *,
    is_latest: bool,
) -> dict[str, Any]:
    rows = sorted(rev["hours"], key=lambda r: int(r.get("hour", 0)))
    price_p50 = [
        _r1(float(r["price_p50"])) if r.get("price_p50") is not None else None
        for r in rows
    ]
    bidding = [_r2(_row_bidding_space(r)) for r in rows]
    net_load = [_r2(float(r.get("net_load_gw") or 0.0)) for r in rows]
    re_gw = [_r2(_row_re_actual(r)) for r in rows]
    load_gw = [_r2(float(r.get("load_gw") or 0.0)) for r in rows]

    valid_p = [p for p in price_p50 if p is not None]
    return {
        "revision_slot": rev["revision_slot"],
        "label": _format_revision_label(rev["revision_slot"], rev["issued_at"]),
        "issued_at": rev["issued_at"],
        "lead_hours": int(rev["lead_hours"]),
        "is_latest": is_latest,
        "avg_price_p50": _r1(float(np.mean(valid_p))) if valid_p else None,
        "avg_bidding_space_gw": _r2(float(np.mean(bidding))) if bidding else 0.0,
        "avg_re_gw": _r2(float(np.mean(re_gw))) if re_gw else 0.0,
        "avg_load_gw": _r2(float(np.mean(load_gw))) if load_gw else 0.0,
        "price_p50": price_p50,
        "bidding_space_gw": bidding,
        "net_load_gw": net_load,
        "re_gw": re_gw,
        "load_gw": load_gw,
    }


def _compute_delta_pair(
    latest_vals: list[float | None],
    base_vals: list[float | None],
    *,
    is_price: bool,
    ref_scale: float,
) -> dict[str, Any]:
    deltas: list[float | None] = []
    for a, b in zip(latest_vals, base_vals):
        if a is None or b is None:
            deltas.append(None)
        else:
            deltas.append(_r1(a - b) if is_price else _r2(a - b))

    valid = [(h, d) for h, d in enumerate(deltas) if d is not None]
    if not valid:
        return {
            "hourly": deltas,
            "mean_delta": None,
            "max_up_hour": None,
            "max_up_delta": None,
            "max_down_hour": None,
            "max_down_delta": None,
            "significant_hours": [],
            "threshold": None,
        }

    threshold = max(20.0, 0.08 * max(abs(ref_scale), 100.0)) if is_price else max(1.0, 0.05 * max(abs(ref_scale), 5.0))
    sig_hours = [h for h, d in valid if abs(d) >= threshold]
    max_up_h, max_up_d = max(valid, key=lambda it: it[1])
    max_dn_h, max_dn_d = min(valid, key=lambda it: it[1])
    mean_d = float(np.mean([d for _, d in valid]))
    return {
        "hourly": deltas,
        "mean_delta": _r1(mean_d) if is_price else _r2(mean_d),
        "max_up_hour": max_up_h if max_up_d > 0 else None,
        "max_up_delta": max_up_d if max_up_d > 0 else None,
        "max_down_hour": max_dn_h if max_dn_d < 0 else None,
        "max_down_delta": max_dn_d if max_dn_d < 0 else None,
        "significant_hours": sig_hours,
        "threshold": _r1(threshold) if is_price else _r2(threshold),
    }


def _build_drift_section(
    *,
    area_code: str,
    chosen_date: str,
    actual_model: str,
    target_rows: list[dict[str, Any]],
    fc_hourly: list[dict[str, Any]],
    dispatch_generated_at: str,
    engine_version: str,
    data_dir: Path | None,
) -> dict[str, Any]:
    revs = verification.load_forecast_revisions(
        area_code=area_code,
        target_date=chosen_date,
        model=actual_model,
        limit=8,
        data_dir=data_dir,
    )

    # 用当前实时预测构建最新批次，确保曲线与主图完全一致
    try:
        gen_dt = datetime.fromisoformat(dispatch_generated_at.replace("Z", "+00:00")).astimezone(CST)
    except ValueError:
        gen_dt = datetime.now(CST)
    live_slot = verification._revision_slot(gen_dt)
    try:
        t_dt = datetime.fromisoformat(f"{chosen_date}T00:00:00+08:00")
        live_lead = max(0, int((t_dt - gen_dt).total_seconds() // 3600))
    except ValueError:
        live_lead = 24

    fc_by_h = {int(r["hour"]): r for r in fc_hourly}
    live_hours: list[dict[str, Any]] = []
    for r in sorted(target_rows, key=lambda x: int(x.get("hour", 0))):
        h = int(r.get("hour", 0))
        fc_r = fc_by_h.get(h)
        live_hours.append(
            {
                **r,
                **(
                    {
                        "price_p10": fc_r["p10"],
                        "price_p50": fc_r["p50"],
                        "price_p90": fc_r["p90"],
                    }
                    if fc_r and fc_r.get("p50") is not None
                    else {}
                ),
            }
        )

    live_rev = {
        "revision_slot": live_slot,
        "issued_at": gen_dt.isoformat(timespec="seconds"),
        "lead_hours": live_lead,
        "engine_version": engine_version,
        "hours": live_hours,
    }
    if not revs:
        revs = [live_rev]
    elif revs[-1]["revision_slot"] == live_slot:
        if live_rev["issued_at"] >= revs[-1]["issued_at"]:
            revs[-1] = live_rev
    elif live_slot > revs[-1]["revision_slot"]:
        revs = (revs + [live_rev])[-8:]

    series = [_extract_revision_series(rv, is_latest=(i == len(revs) - 1)) for i, rv in enumerate(revs)]

    delta_vs_prev: dict[str, Any] | None = None
    delta_vs_first: dict[str, Any] | None = None
    if len(series) >= 2:
        latest = series[-1]
        prev = series[-2]
        first = series[0]
        ref_price = latest["avg_price_p50"] or 300.0
        ref_load = latest["avg_load_gw"] or 20.0
        delta_vs_prev = {
            "base_slot": prev["revision_slot"],
            "base_label": prev["label"],
            "latest_slot": latest["revision_slot"],
            "latest_label": latest["label"],
            "metrics": {
                "price_p50": _compute_delta_pair(latest["price_p50"], prev["price_p50"], is_price=True, ref_scale=ref_price),
                "bidding_space_gw": _compute_delta_pair(latest["bidding_space_gw"], prev["bidding_space_gw"], is_price=False, ref_scale=ref_load),
                "re_gw": _compute_delta_pair(latest["re_gw"], prev["re_gw"], is_price=False, ref_scale=ref_load),
                "load_gw": _compute_delta_pair(latest["load_gw"], prev["load_gw"], is_price=False, ref_scale=ref_load),
            },
        }
        delta_vs_first = {
            "base_slot": first["revision_slot"],
            "base_label": first["label"],
            "latest_slot": latest["revision_slot"],
            "latest_label": latest["label"],
            "metrics": {
                "price_p50": _compute_delta_pair(latest["price_p50"], first["price_p50"], is_price=True, ref_scale=ref_price),
                "bidding_space_gw": _compute_delta_pair(latest["bidding_space_gw"], first["bidding_space_gw"], is_price=False, ref_scale=ref_load),
                "re_gw": _compute_delta_pair(latest["re_gw"], first["re_gw"], is_price=False, ref_scale=ref_load),
                "load_gw": _compute_delta_pair(latest["load_gw"], first["load_gw"], is_price=False, ref_scale=ref_load),
            },
        }

    return {
        "revision_count": len(series),
        "revisions": series,
        "delta_vs_prev": delta_vs_prev,
        "delta_vs_first": delta_vs_first,
    }


def _fit_supply_curve(xs: list[float], ys: list[float], n_days: int) -> dict[str, Any] | None:
    if len(xs) < 24:
        return None
    x_arr = np.asarray(xs, dtype=float)
    y_arr = np.asarray(ys, dtype=float)
    mask = np.isfinite(x_arr) & np.isfinite(y_arr)
    x_arr = x_arr[mask]
    y_arr = y_arr[mask]
    if len(x_arr) < 24 or float(np.std(x_arr)) < 1e-6 or float(np.std(y_arr)) < 1e-6:
        return None

    slope, intercept = np.polyfit(x_arr, y_arr, 1)
    y_hat = slope * x_arr + intercept
    ss_res = float(np.sum((y_arr - y_hat) ** 2))
    ss_tot = float(np.sum((y_arr - float(np.mean(y_arr))) ** 2))
    r2 = max(0.0, min(1.0, 1.0 - ss_res / max(ss_tot, 1e-9)))
    pearson_r = float(np.corrcoef(x_arr, y_arr)[0, 1])

    x_min = float(np.min(x_arr))
    x_max = float(np.max(x_arr))
    line = [
        [_r2(x_min), _r1(slope * x_min + intercept)],
        [_r2(x_max), _r1(slope * x_max + intercept)],
    ]

    # 等频分箱供给曲线（8–10 档），刻画电力出清边际成本的非线性“曲棍球棒”拐点
    n_bins = min(10, max(5, len(x_arr) // 36))
    order = np.argsort(x_arr)
    x_sorted = x_arr[order]
    y_sorted = y_arr[order]
    splits = np.array_split(np.arange(len(x_sorted)), n_bins)
    curve: list[dict[str, Any]] = []
    for idxs in splits:
        if len(idxs) < 3:
            continue
        bx = x_sorted[idxs]
        by = y_sorted[idxs]
        curve.append(
            {
                "x": _r2(float(np.median(bx))),
                "p25": _r1(float(np.percentile(by, 25))),
                "p50": _r1(float(np.median(by))),
                "p75": _r1(float(np.percentile(by, 75))),
                "n": int(len(idxs)),
            }
        )

    return {
        "n_points": int(len(x_arr)),
        "n_days": int(n_days),
        "slope": _r2(slope),
        "intercept": _r1(intercept),
        "r2": round(r2, 4),
        "pearson_r": round(pearson_r, 4) if math.isfinite(pearson_r) else None,
        "line": line,
        "curve": curve,
    }


def _build_scatter_section(
    *,
    area_code: str,
    chosen_date: str,
    target_rows: list[dict[str, Any]],
    fc_hourly: list[dict[str, Any]],
    hist_snaps: dict[str, list[dict[str, Any]]],
    hist_da: dict[str, list[float]],
    hist_rt: dict[str, list[float]],
    lookback_days: int,
) -> dict[str, Any]:
    paired_dates = sorted(
        d for d in hist_snaps.keys()
        if d < chosen_date and (d in hist_da or d in hist_rt) and complete_physical_day(hist_snaps[d])
    )
    bid_ready_dates = [
        d for d in paired_dates
        if all(r.get("bidding_space_gw") is not None for r in hist_snaps[d])
    ]
    # 保证横轴物理口径完全统一：新口径累计 >= 10 天或占比 >= 60% 时切换全口径竞价空间，否则统一用净负荷
    use_bidding = bool(
        paired_dates
        and (len(bid_ready_dates) >= 10 or len(bid_ready_dates) >= 0.6 * len(paired_dates))
    )
    metric_key = "bidding_space_gw" if use_bidding else "net_load_gw"
    metric_label = "竞价空间" if use_bidding else "净负荷"
    active_dates = bid_ready_dates if use_bidding else paired_dates

    points: list[dict[str, Any]] = []
    da_x: list[float] = []
    da_y: list[float] = []
    rt_x: list[float] = []
    rt_y: list[float] = []
    da_days: set[str] = set()
    rt_days: set[str] = set()

    for d_str in active_dates:
        h_rows = {int(r["hour"]): r for r in hist_snaps[d_str]}
        da_arr = hist_da.get(d_str)
        rt_arr = hist_rt.get(d_str)
        for h in range(24):
            row = h_rows.get(h)
            if row is None:
                continue
            x_val = float(row["bidding_space_gw"]) if use_bidding else float(row.get("net_load_gw") or 0.0)
            da_v = float(da_arr[h]) if (da_arr is not None and h < len(da_arr) and math.isfinite(da_arr[h])) else None
            rt_v = float(rt_arr[h]) if (rt_arr is not None and h < len(rt_arr) and math.isfinite(rt_arr[h])) else None
            if da_v is None and rt_v is None:
                continue
            if da_v is not None:
                da_x.append(x_val)
                da_y.append(da_v)
                da_days.add(d_str)
            if rt_v is not None:
                rt_x.append(x_val)
                rt_y.append(rt_v)
                rt_days.add(d_str)
            points.append(
                {
                    "d": d_str,
                    "h": h,
                    "x": _r2(x_val),
                    "da": _r1(da_v) if da_v is not None else None,
                    "rt": _r1(rt_v) if rt_v is not None else None,
                    "p": _period_for_hour(h),
                }
            )

    fc_by_h = {int(r["hour"]): r for r in fc_hourly}
    target_points: list[dict[str, Any]] = []
    for r in sorted(target_rows, key=lambda x: int(x.get("hour", 0))):
        h = int(r.get("hour", 0))
        fc_r = fc_by_h.get(h)
        if not fc_r or fc_r.get("p50") is None:
            continue
        x_val = _row_bidding_space(r) if use_bidding else float(r.get("net_load_gw") or 0.0)
        target_points.append(
            {
                "h": h,
                "x": _r2(x_val),
                "p50": _r1(float(fc_r["p50"])),
                "p10": _r1(float(fc_r["p10"])),
                "p90": _r1(float(fc_r["p90"])),
                "p": _period_for_hour(h),
            }
        )

    return {
        "lookback_days": lookback_days,
        "metric": metric_key,
        "metric_label": metric_label,
        "unit_x": "GW",
        "unit_y": "元/MWh",
        "day_ahead_fit": _fit_supply_curve(da_x, da_y, len(da_days)),
        "real_time_fit": _fit_supply_curve(rt_x, rt_y, len(rt_days)),
        "points": points,
        "target_points": target_points,
    }


async def get_province_forecast_analysis(
    *,
    area_code: str,
    model: str = "ensemble",
    target_date: str | None = None,
    lookback_days: int = 45,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """返回单省目标交易日的竞价空间拆解、历次起报漂移与历史量价散点拟合。"""
    model_norm = str(model or "ensemble").lower().strip()
    if model_norm not in ("ensemble", "ifs", "gfs", "aifs", "grapes"):
        model_norm = "ensemble"
    lb_days = max(14, min(int(lookback_days), 90))

    pair = await price_forecast.get_spot_price_forecast(
        area_code=area_code,
        model=model_norm,
        target_date=target_date,
        include_dispatch=True,
        data_dir=data_dir,
    )
    fc_resp = pair["forecast"]
    dispatch = pair["dispatch"]
    selected = fc_resp.get("selected") or (fc_resp.get("provinces") or [None])[0]
    if not selected:
        raise ValueError(f"未找到交易区 {area_code} 的电价预测")

    chosen_date = str(selected.get("target_date") or fc_resp.get("target_date"))
    actual_model = str(dispatch.get("model") or model_norm)
    gen_at = str(dispatch.get("generated_at") or fc_resp.get("generated_at") or "")
    engine_version = str(dispatch.get("engine_version") or fc_resp.get("dispatch_engine_version") or "")
    da_ver = price_arb.da_curves_version()
    verif_stamp = verification.db_stamp(data_dir)

    cache_key = (
        area_code,
        chosen_date,
        model_norm,
        actual_model,
        gen_at,
        lb_days,
        da_ver,
        verif_stamp,
    )
    cached = _ANALYSIS_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < _ANALYSIS_CACHE_TTL:
        _ANALYSIS_CACHE.move_to_end(cache_key)
        return cached[1]

    sig = (dispatch.get("spot_signals") or {}).get(area_code) or {}
    target_rows = (sig.get("by_date") or {}).get(chosen_date) or []
    if not complete_physical_day(target_rows):
        raise ValueError(f"{chosen_date} 暂无 {area_code} 完整 24 小时调度数据")

    fc_hourly = list(selected.get("hourly") or [])
    hist_snaps_all = verification.load_historical_snapshots(
        before_date=chosen_date,
        lookback_days=lb_days,
        area_codes=[area_code],
        model=None,
        engine_version=None,
        data_dir=data_dir,
    )
    hist_snaps = hist_snaps_all.get(area_code) or {}
    hist_da = price_forecast.load_historical_hourly_da().get(area_code) or {}
    hist_rt = price_forecast.load_historical_hourly_rt().get(area_code) or {}

    bidding_space = _build_bidding_space_section(target_rows, fc_hourly, hist_snaps, chosen_date)
    drift = _build_drift_section(
        area_code=area_code,
        chosen_date=chosen_date,
        actual_model=actual_model,
        target_rows=target_rows,
        fc_hourly=fc_hourly,
        dispatch_generated_at=gen_at,
        engine_version=engine_version,
        data_dir=data_dir,
    )
    scatter = _build_scatter_section(
        area_code=area_code,
        chosen_date=chosen_date,
        target_rows=target_rows,
        fc_hourly=fc_hourly,
        hist_snaps=hist_snaps,
        hist_da=hist_da,
        hist_rt=hist_rt,
        lookback_days=lb_days,
    )

    result = {
        "area_code": area_code,
        "name": str(selected.get("name") or sig.get("name") or area_code),
        "region": str(selected.get("region") or sig.get("region") or ""),
        "target_date": chosen_date,
        "model": actual_model,
        "dispatch_generated_at": gen_at,
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "bidding_space": bidding_space,
        "drift": drift,
        "scatter": scatter,
    }
    _ANALYSIS_CACHE[cache_key] = (time.monotonic(), result)
    _ANALYSIS_CACHE.move_to_end(cache_key)
    while len(_ANALYSIS_CACHE) > _ANALYSIS_CACHE_MAX:
        _ANALYSIS_CACHE.popitem(last=False)
    return result
