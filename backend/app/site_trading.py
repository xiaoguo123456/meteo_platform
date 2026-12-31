"""P0-1：单站四模型功率融合、本省现货电价联动测算（实盘 + 预测）与 96 点（15 分钟）申报表导出。"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy.interpolate import PchipInterpolator

from . import site_forecast
from .price import arbitrage as price_arb
from .price import nexus as price_nexus

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

MODELS_ORDER: tuple[str, ...] = ("ifs", "aifs", "gfs", "grapes")


def _r1(v: float) -> float:
    return round(float(v), 1)


def _r2(v: float) -> float:
    return round(float(v), 2)


def _r3(v: float) -> float:
    return round(float(v), 3)


def resolve_station_area(station: dict[str, Any]) -> dict[str, str] | None:
    """将单座新能源场站精确映射到 29 个现货交易区之一（自动区分河北南网/冀北、蒙西/蒙东）。"""
    for code, profile in price_nexus.GRID_PROFILES.items():
        if price_nexus._belongs_to_grid(station, code, profile):
            return {
                "area_code": code,
                "area_name": str(profile["name"]),
                "province": str(profile["province"]),
            }
    return None


def interpolate_24_to_96(
    values_24: list[float | None],
    *,
    cap_mw: float | None = None,
    clamp_zero_hours: bool = False,
) -> list[float | None]:
    """将 24 点逐时功率（MW）通过保形单调三次样条（PCHIP）转换为标准 96 点（15 分钟）曲线。

    - 保形无过冲，严禁产生负功率或超过装机容量；
    - 对光伏夜间零出力时段强制保持 0，避免晨昏插值拖尾。
    """
    if len(values_24) != 24:
        return [None] * 96
    valid_x = [h + 0.5 for h, v in enumerate(values_24) if v is not None and math.isfinite(float(v))]
    valid_y = [float(values_24[h]) for h, v in enumerate(values_24) if v is not None and math.isfinite(float(v))]
    if not valid_x:
        return [None] * 96
    if len(valid_x) == 1:
        val = max(0.0, valid_y[0])
        if cap_mw is not None:
            val = min(cap_mw, val)
        return [_r3(val)] * 96

    x_arr = np.asarray(valid_x, dtype=float)
    y_arr = np.asarray(valid_y, dtype=float)
    # 端点水平延拓至 [0, 24] 防止边缘外推畸变
    x_ext = np.concatenate(([0.0], x_arr, [24.0]))
    y_ext = np.concatenate(([y_arr[0]], y_arr, [y_arr[-1]]))
    interp = PchipInterpolator(x_ext, y_ext)

    slot_centers = np.array([(i + 0.5) * 0.25 for i in range(96)], dtype=float)
    raw_96 = interp(slot_centers)

    out: list[float | None] = []
    for i in range(96):
        h = i // 4
        if values_24[h] is None:
            out.append(None)
            continue
        if clamp_zero_hours and float(values_24[h]) <= 1e-6:
            out.append(0.0)
            continue
        v = float(raw_96[i])
        if not math.isfinite(v):
            v = float(values_24[h])
        v = max(0.0, v)
        if cap_mw is not None and cap_mw > 0:
            v = min(cap_mw, v)
        out.append(_r3(v))
    return out


def _extract_day_power_mw(fc_payload: dict[str, Any], target_date: str) -> list[float | None]:
    by_h: list[float | None] = [None] * 24
    for row in fc_payload.get("hourly") or []:
        ts = str(row.get("time") or "")
        if len(ts) < 13 or ts[:10] != target_date:
            continue
        try:
            h = int(ts[11:13])
        except ValueError:
            continue
        if 0 <= h < 24 and row.get("power_kw") is not None:
            by_h[h] = _r3(float(row["power_kw"]) / 1000.0)
    return by_h


def _merge_negative_windows(hours: list[int]) -> list[str]:
    if not hours:
        return []
    ordered = sorted(set(hours))
    wins: list[str] = []
    start = ordered[0]
    prev = ordered[0]
    for h in ordered[1:]:
        if h == prev + 1:
            prev = h
        else:
            wins.append(f"{start:02d}:00–{prev + 1:02d}:00")
            start = prev = h
    wins.append(f"{start:02d}:00–{prev + 1:02d}:00")
    return wins


def _load_actual_day_prices(area_code: str, target_date: str) -> dict[str, Any] | None:
    """读取 price.sqlite 中该交易区该日期的真实出清电价（若存在日前分时曲线）。"""
    curves = price_arb.load_all_96_curves()
    entry = (curves.get(area_code) or {}).get(target_date)
    if not entry:
        return None
    da_96 = entry.get("day_ahead") or []
    rt_96 = entry.get("real_time") or []
    if len(da_96) != 96 or not any(v is not None for v in da_96):
        return None

    da_24: list[float | None] = []
    rt_24: list[float | None] = []
    for h in range(24):
        da_blk = [float(v) for v in da_96[h * 4 : h * 4 + 4] if v is not None]
        rt_blk = [float(v) for v in rt_96[h * 4 : h * 4 + 4] if v is not None]
        da_24.append(_r1(sum(da_blk) / len(da_blk)) if da_blk else None)
        rt_24.append(_r1(sum(rt_blk) / len(rt_blk)) if rt_blk else None)

    return {
        "source": "actual",
        "source_label": "实盘出清",
        "da_24": da_24,
        "rt_24": rt_24,
        "p10_24": None,
        "p90_24": None,
        "neg_prob_24": None,
        "da_96": [None if v is None else _r1(float(v)) for v in da_96],
        "rt_96": [None if v is None else _r1(float(v)) for v in rt_96],
    }


async def _load_forecast_day_prices(
    area_code: str,
    target_date: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """当目标日尚无实盘出清价时，尝试读取该省定量日前电价预测（P10/P50/P90）。"""
    from .grid import price_forecast

    try:
        res = await price_forecast.get_spot_price_forecast(
            area_code=area_code,
            model="ensemble",
            target_date=target_date,
            data_dir=data_dir,
        )
    except Exception as exc:
        log.debug("station forecast price lookup skipped (%s %s): %s", area_code, target_date, exc)
        return None

    provs = res.get("provinces") or []
    if not provs:
        return None
    prov = provs[0]
    if not prov.get("price_available") or not prov.get("hourly") or len(prov["hourly"]) != 24:
        return None

    rows = sorted(prov["hourly"], key=lambda r: int(r["hour"]))
    p50_24 = [_r1(float(r["p50"])) for r in rows]
    p10_24 = [_r1(float(r["p10"])) for r in rows]
    p90_24 = [_r1(float(r["p90"])) for r in rows]
    neg_prob_24 = [_r1(float(r.get("neg_prob_pct") or 0.0)) for r in rows]
    p50_96 = [p50_24[i // 4] for i in range(96)]

    return {
        "source": "forecast",
        "source_label": "日前预测",
        "da_24": p50_24,
        "rt_24": [None] * 24,
        "p10_24": p10_24,
        "p90_24": p90_24,
        "neg_prob_24": neg_prob_24,
        "da_96": p50_96,
        "rt_96": [None] * 96,
    }


def _compute_revenue_summary(
    p50_24: list[float | None],
    price_block: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not price_block:
        return None
    da_24: list[float | None] = price_block["da_24"]
    p10_24: list[float | None] | None = price_block.get("p10_24")
    p90_24: list[float | None] | None = price_block.get("p90_24")
    neg_prob_24: list[float | None] | None = price_block.get("neg_prob_24")

    valid_prices = [float(p) for p in da_24 if p is not None]
    if not valid_prices:
        return None

    energy_mwh = 0.0
    rev_yuan = 0.0
    rev_p10_yuan = 0.0
    rev_p90_yuan = 0.0
    neg_hours: list[int] = []
    neg_risk_hours: list[int] = []
    neg_energy_mwh = 0.0
    avoidable_loss_yuan = 0.0
    peak_rev_h: int | None = None
    peak_rev_val = -1e18

    for h in range(24):
        pw = p50_24[h]
        pr = da_24[h]
        if pw is None or pr is None:
            continue
        pw_f = max(0.0, float(pw))
        pr_f = float(pr)
        energy_mwh += pw_f
        h_rev = pw_f * pr_f
        rev_yuan += h_rev
        if h_rev > peak_rev_val:
            peak_rev_val = h_rev
            peak_rev_h = h
        if p10_24 is not None and p10_24[h] is not None:
            rev_p10_yuan += pw_f * float(p10_24[h])
        if p90_24 is not None and p90_24[h] is not None:
            rev_p90_yuan += pw_f * float(p90_24[h])
        if pr_f < 0.0:
            neg_hours.append(h)
            neg_energy_mwh += pw_f
            avoidable_loss_yuan += pw_f * (-pr_f)
        if pr_f < 0.0 or (neg_prob_24 is not None and (neg_prob_24[h] or 0.0) >= 30.0):
            neg_risk_hours.append(h)

    market_avg = sum(valid_prices) / len(valid_prices)
    weighted_price = (rev_yuan / energy_mwh) if energy_mwh > 1e-6 else None
    capture_rate_pct = (
        round(weighted_price / market_avg * 100.0, 1)
        if weighted_price is not None and abs(market_avg) > 1.0 and market_avg > 0
        else None
    )

    return {
        "energy_mwh": _r1(energy_mwh),
        "revenue_yuan": round(rev_yuan, 0),
        "revenue_wan": _r2(rev_yuan / 10000.0),
        "revenue_p10_wan": _r2(rev_p10_yuan / 10000.0) if p10_24 is not None else None,
        "revenue_p90_wan": _r2(rev_p90_yuan / 10000.0) if p90_24 is not None else None,
        "weighted_price": _r1(weighted_price) if weighted_price is not None else None,
        "market_avg_price": _r1(market_avg),
        "capture_rate_pct": capture_rate_pct,
        "negative_hours": len(neg_hours),
        "negative_risk_hours": len(neg_risk_hours),
        "negative_energy_mwh": _r1(neg_energy_mwh),
        "avoidable_loss_yuan": round(avoidable_loss_yuan, 0),
        "avoidable_loss_wan": _r2(avoidable_loss_yuan / 10000.0),
        "negative_windows": _merge_negative_windows(neg_hours or neg_risk_hours),
        "peak_revenue_hour": peak_rev_h,
    }


async def station_trading_view(
    station_id: str,
    *,
    target_date: str = "",
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """聚合单站四模型功率预测（P10/P50/P90）+ 本省现货电价联动（实盘优先，无实盘回退预测）+ 交易收益测算。"""
    station = site_forecast._station(station_id)
    cap_mw = round(float(station.get("capacity_kw") or 0.0) / 1000.0, 3)
    is_solar = station.get("type") == "solar"

    results = await asyncio.gather(
        *(site_forecast.forecast(station_id, m, include_satellite=False) for m in MODELS_ORDER),
        return_exceptions=True,
    )
    by_model: dict[str, dict[str, Any]] = {}
    for m, res in zip(MODELS_ORDER, results):
        if isinstance(res, dict) and res.get("hourly"):
            by_model[m] = res
    if not by_model:
        first_err = next((r for r in results if isinstance(r, Exception)), RuntimeError("四套数值模式均暂不可用"))
        raise RuntimeError(str(first_err))

    anchor = by_model.get("ifs") or next(iter(by_model.values()))
    avail_days = [str(d["date"]) for d in (anchor.get("days") or []) if d.get("date")]
    today_cst = datetime.now(CST).date().isoformat()
    chosen_date = target_date.strip()
    if not chosen_date or (avail_days and chosen_date not in avail_days):
        chosen_date = today_cst if today_cst in avail_days else (avail_days[anchor.get("today_index", 0)] if avail_days else today_cst)

    models_24: dict[str, list[float | None]] = {
        m: _extract_day_power_mw(payload, chosen_date)
        for m, payload in by_model.items()
    }
    avail_models = list(by_model.keys())

    p10_24: list[float | None] = []
    p50_24: list[float | None] = []
    p90_24: list[float | None] = []
    spread_24: list[float] = []
    for h in range(24):
        vals = [models_24[m][h] for m in avail_models if models_24[m][h] is not None]
        if not vals:
            p10_24.append(None)
            p50_24.append(None)
            p90_24.append(None)
            spread_24.append(0.0)
            continue
        arr = np.asarray(vals, dtype=float)
        p10_24.append(_r3(float(np.percentile(arr, 10))))
        p50_24.append(_r3(float(np.median(arr))))
        p90_24.append(_r3(float(np.percentile(arr, 90))))
        spread_24.append(_r3(float(np.max(arr) - np.min(arr))))

    max_div_h = int(np.argmax(spread_24)) if spread_24 else 0
    max_div_mw = spread_24[max_div_h] if spread_24 else 0.0
    max_div_pct = _r1(max_div_mw / max(cap_mw, 0.01) * 100.0) if cap_mw > 0 else 0.0

    area = resolve_station_area(station)
    price_block: dict[str, Any] | None = None
    price_status = "unmapped"
    if area is not None:
        price_block = _load_actual_day_prices(area["area_code"], chosen_date)
        if price_block is None and chosen_date >= today_cst:
            price_block = await _load_forecast_day_prices(area["area_code"], chosen_date, data_dir=data_dir)
        price_status = "ok" if price_block is not None else "unavailable"

    revenue = _compute_revenue_summary(p50_24, price_block)

    hourly_out: list[dict[str, Any]] = []
    for h in range(24):
        pr = price_block["da_24"][h] if price_block else None
        pr_rt = price_block["rt_24"][h] if price_block else None
        pr_p10 = price_block["p10_24"][h] if (price_block and price_block.get("p10_24")) else None
        pr_p90 = price_block["p90_24"][h] if (price_block and price_block.get("p90_24")) else None
        neg_p = price_block["neg_prob_24"][h] if (price_block and price_block.get("neg_prob_24")) else None
        hourly_out.append(
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "p10_mw": p10_24[h],
                "p50_mw": p50_24[h],
                "p90_mw": p90_24[h],
                "spread_mw": spread_24[h],
                "models": {m: models_24[m][h] for m in avail_models},
                "price_da": pr,
                "price_rt": pr_rt,
                "price_p10": pr_p10,
                "price_p90": pr_p90,
                "neg_prob_pct": neg_p,
                "is_negative": bool(pr is not None and pr < 0.0),
            }
        )

    return {
        "station": {
            "id": station["id"],
            "name": station["name"],
            "short_name": station.get("short_name") or station["name"],
            "province": station.get("province") or "",
            "city": station.get("city") or "",
            "type": station["type"],
            "capacity_mw": cap_mw,
        },
        "date": chosen_date,
        "available_dates": avail_days,
        "models_available": avail_models,
        "divergence": {
            "max_hour": max_div_h,
            "max_time": f"{max_div_h:02d}:00",
            "max_spread_mw": max_div_mw,
            "max_spread_pct": max_div_pct,
        },
        "market": {
            "status": price_status,
            "area_code": area["area_code"] if area else None,
            "area_name": area["area_name"] if area else None,
            "source": price_block["source"] if price_block else None,
            "source_label": price_block["source_label"] if price_block else None,
        },
        "revenue": revenue,
        "hourly": hourly_out,
        "_internal_price_96": price_block["da_96"] if price_block else [None] * 96,
        "_internal_is_solar": is_solar,
    }


async def export_station_96_csv(
    station_id: str,
    *,
    target_date: str = "",
    data_dir: Path | None = None,
) -> tuple[str, str]:
    """生成标准 96 点（15 分钟）UTF-8-BOM 申报参考 CSV，返回 (filename, csv_text)。"""
    view = await station_trading_view(station_id, target_date=target_date, data_dir=data_dir)
    station = view["station"]
    cap_mw = float(station["capacity_mw"])
    is_solar = bool(view.get("_internal_is_solar"))
    avail_models: list[str] = list(view["models_available"])
    hourly = view["hourly"]
    price_96: list[float | None] = view.get("_internal_price_96") or [None] * 96
    price_label = view["market"].get("source_label") or "无电价"

    p50_96 = interpolate_24_to_96([r["p50_mw"] for r in hourly], cap_mw=cap_mw, clamp_zero_hours=is_solar)
    p10_96 = interpolate_24_to_96([r["p10_mw"] for r in hourly], cap_mw=cap_mw, clamp_zero_hours=is_solar)
    p90_96 = interpolate_24_to_96([r["p90_mw"] for r in hourly], cap_mw=cap_mw, clamp_zero_hours=is_solar)
    model_96 = {
        m: interpolate_24_to_96([r["models"].get(m) for r in hourly], cap_mw=cap_mw, clamp_zero_hours=is_solar)
        for m in MODELS_ORDER
    }

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "日期",
            "时段起",
            "时段止",
            "融合P50功率(MW)",
            "P10保守功率(MW)",
            "P90乐观功率(MW)",
            "IFS功率(MW)",
            "AIFS功率(MW)",
            "GFS功率(MW)",
            "GRAPES功率(MW)",
            "本省电价(元/MWh)",
            "电价口径",
            "时段提示",
        ]
    )

    def _fmt(v: float | None, d: int = 3) -> str:
        return "" if v is None else f"{v:.{d}f}"

    d_str = view["date"]
    for i in range(96):
        s_min = i * 15
        e_min = (i + 1) * 15
        t_start = f"{s_min // 60:02d}:{s_min % 60:02d}"
        t_end = f"{e_min // 60:02d}:{e_min % 60:02d}"
        pr = price_96[i]
        h_row = hourly[i // 4]
        if pr is not None and pr < 0:
            tip = "负电价关注限电"
        elif (h_row.get("neg_prob_pct") or 0.0) >= 30.0:
            tip = "存在负价风险"
        elif cap_mw > 0 and (h_row.get("spread_mw") or 0.0) / cap_mw >= 0.30:
            tip = "四模型分歧偏大"
        else:
            tip = "正常"
        writer.writerow(
            [
                d_str,
                t_start,
                t_end,
                _fmt(p50_96[i]),
                _fmt(p10_96[i]),
                _fmt(p90_96[i]),
                _fmt(model_96["ifs"][i] if "ifs" in avail_models else None),
                _fmt(model_96["aifs"][i] if "aifs" in avail_models else None),
                _fmt(model_96["gfs"][i] if "gfs" in avail_models else None),
                _fmt(model_96["grapes"][i] if "grapes" in avail_models else None),
                _fmt(pr, 1),
                price_label if pr is not None else "",
                tip,
            ]
        )

    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(station["id"]))[:48]
    filename = f"{safe_id}_{d_str}_96pt.csv"
    return filename, "\ufeff" + buf.getvalue()
