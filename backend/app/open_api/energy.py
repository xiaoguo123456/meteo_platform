"""新能源与电力现货开放 API 聚合服务（供 REST /api/v1/meteo/*、Playground 与 Remote MCP 共享）。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

import httpx

from .. import site_forecast
from ..price import store as price_store
from ..price.api import clock as price_clock
from ..price.fetcher import areas as price_areas
from .service import OpenApiError

POWER_MODEL_ALIAS: dict[str, str] = {
    "gfs": "gfs",
    "gfs_global": "gfs",
    "noaa_gfs": "gfs",
    "ifs": "ifs",
    "ecmwf_ifs025": "ifs",
    "ecmwf_ifs": "ifs",
    "ecmwf": "ifs",
    "aifs": "aifs",
    "ecmwf_aifs025": "aifs",
    "ecmwf_aifs025_single": "aifs",
    "aifs_025": "aifs",
    "grapes": "grapes",
    "cma_grapes_global": "grapes",
    "cma_grapes": "grapes",
    "all": "all",
}


def _strip_prov(name: str) -> str:
    s = (name or "").strip()
    for suf in ("维吾尔自治区", "壮族自治区", "回族自治区", "自治区", "省", "市"):
        if len(s) > len(suf) + 1 and s.endswith(suf):
            return s[: -len(suf)]
    return s


def _match_province_filter(query: str, code: str, name: str) -> bool:
    q = (query or "").strip()
    if not q:
        return True
    q_low = q.lower()
    if q_low == (code or "").lower():
        return True
    q_core = _strip_prov(q)
    n_core = _strip_prov(name or "")
    return q in (name or "") or q_core == n_core or (len(q_core) >= 2 and q_core in (name or ""))


def list_spot_price_dates(limit: int = 90) -> dict[str, Any]:
    """返回已留存的电力现货出清电价日期列表与覆盖省份目录。"""
    price_store.initialize()
    with price_store.db() as c:
        curve_dates = {
            r[0]
            for r in c.execute(
                "SELECT DISTINCT trade_date FROM clear_price_curve WHERE day_ahead IS NOT NULL OR real_time IS NOT NULL"
            )
        }
        avg_dates = {r[0] for r in c.execute("SELECT DISTINCT info_date FROM province_average WHERE average_price IS NOT NULL")}
    all_dates = sorted(curve_dates | avg_dates, reverse=True)
    items = [
        {"date": d, "has_curve": d in curve_dates, "has_average": d in avg_dates}
        for d in all_dates[: max(1, min(limit, 365))]
    ]
    area_list = [{"area_code": a["code"], "name": a["name"]} for a in price_areas()]
    return {
        "latest_date": all_dates[0] if all_dates else None,
        "total_dates": len(all_dates),
        "dates": items,
        "provinces": area_list,
    }


def _summarize_slots(slots: list[dict[str, Any]]) -> dict[str, Any]:
    da_pts = [(s["label"], float(s["day_ahead"])) for s in slots if s.get("day_ahead") is not None]
    rt_pts = [(s["label"], float(s["real_time"])) for s in slots if s.get("real_time") is not None]
    both_diffs = [
        float(s["real_time"]) - float(s["day_ahead"])
        for s in slots
        if s.get("day_ahead") is not None and s.get("real_time") is not None
    ]
    out: dict[str, Any] = {
        "day_ahead_avg": None,
        "day_ahead_min": None,
        "day_ahead_max": None,
        "day_ahead_spread": None,
        "day_ahead_peak_time": None,
        "day_ahead_valley_time": None,
        "real_time_avg": None,
        "real_time_min": None,
        "real_time_max": None,
        "real_time_spread": None,
        "rt_minus_da_avg": None,
    }
    if da_pts:
        vals = [v for _, v in da_pts]
        mx_t, mx_v = max(da_pts, key=lambda x: x[1])
        mn_t, mn_v = min(da_pts, key=lambda x: x[1])
        out["day_ahead_avg"] = round(sum(vals) / len(vals), 2)
        out["day_ahead_min"] = round(mn_v, 2)
        out["day_ahead_max"] = round(mx_v, 2)
        out["day_ahead_spread"] = round(mx_v - mn_v, 2)
        out["day_ahead_peak_time"] = mx_t
        out["day_ahead_valley_time"] = mn_t
    if rt_pts:
        vals = [v for _, v in rt_pts]
        out["real_time_avg"] = round(sum(vals) / len(vals), 2)
        out["real_time_min"] = round(min(vals), 2)
        out["real_time_max"] = round(max(vals), 2)
        out["real_time_spread"] = round(max(vals) - min(vals), 2)
    if both_diffs:
        out["rt_minus_da_avg"] = round(sum(both_diffs) / len(both_diffs), 2)
    return out


def query_spot_price(
    *,
    date: str | None = None,
    province: str | None = None,
    include_slots: bool = True,
    sample_hourly: bool = False,
) -> tuple[dict[str, Any], str]:
    """查询指定日期（默认最新）的中国省级电力现货日前与实时出清电价（元/MWh）。"""
    price_store.initialize()
    today_str = price_store.today()
    clean_date = (date or "").strip()
    clean_prov = (province or "").strip()

    with price_store.db() as c:
        if not clean_date:
            # 优先取已有真实分时出清曲线的最新交易日（避免次日仅有机制电价/空均价行或全空占位行时默认查出空曲线）
            matched_codes = [a["code"] for a in price_areas() if clean_prov and _match_province_filter(clean_prov, a["code"], a["name"])]
            latest_curve = None
            if matched_codes:
                placeholders = ",".join("?" for _ in matched_codes)
                latest_curve = c.execute(
                    f"SELECT max(trade_date) FROM clear_price_curve WHERE area_code IN ({placeholders}) AND (day_ahead IS NOT NULL OR real_time IS NOT NULL)",
                    matched_codes,
                ).fetchone()[0]
            if not latest_curve:
                latest_curve = c.execute(
                    "SELECT max(trade_date) FROM clear_price_curve WHERE day_ahead IS NOT NULL OR real_time IS NOT NULL"
                ).fetchone()[0]
            if not latest_curve:
                latest_curve = c.execute(
                    "SELECT max(info_date) FROM province_average WHERE average_price IS NOT NULL"
                ).fetchone()[0]
            clean_date = latest_curve or today_str
        curve_rows = c.execute(
            "SELECT * FROM clear_price_curve WHERE trade_date=? ORDER BY area_code, slot_end",
            (clean_date,),
        ).fetchall()
        avg_rows = c.execute(
            "SELECT * FROM province_average WHERE info_date=?",
            (clean_date,),
        ).fetchall()

    names = {a["code"]: a["name"] for a in price_areas()}
    curves_by_code: dict[str, list[Any]] = {}
    for r in curve_rows:
        curves_by_code.setdefault(r["area_code"], []).append(r)
    curves_by_code = {
        code: rows
        for code, rows in curves_by_code.items()
        if any(s["day_ahead"] is not None or s["real_time"] is not None for s in rows)
    }

    avg_by_code: dict[str, dict[str, Any]] = {}
    for r in avg_rows:
        item = avg_by_code.setdefault(
            r["area_code"],
            {
                "area_code": r["area_code"],
                "area_name": r["area_name"] or names.get(r["area_code"], r["area_code"]),
                "day_ahead": None,
                "real_time": None,
                "solar_mechanism_price": r["solar_mechanism_price"],
                "wind_mechanism_price": r["wind_mechanism_price"],
            },
        )
        if r["average_price"] is not None:
            item[r["price_type"]] = round(float(r["average_price"]), 2)

    all_codes = sorted(set(curves_by_code.keys()) | set(avg_by_code.keys()), key=lambda c: (c not in names, c))
    provinces_out: list[dict[str, Any]] = []
    for code in all_codes:
        prov_name = names.get(code) or (avg_by_code.get(code) or {}).get("area_name") or code
        if clean_prov and not _match_province_filter(clean_prov, code, prov_name):
            continue
        raw_slots = curves_by_code.get(code) or []
        starts = [0] + [s["slot_end"] for s in raw_slots[:-1]] if raw_slots else []
        slots = [
            {
                "start": b,
                "end": s["slot_end"],
                "label": price_clock(s["slot_end"]),
                "day_ahead": s["day_ahead"],
                "real_time": s["real_time"],
            }
            for s, b in zip(raw_slots, starts)
        ]
        stats = _summarize_slots(slots)
        avg_meta = avg_by_code.get(code) or {}
        if stats["day_ahead_avg"] is None and avg_meta.get("day_ahead") is not None:
            stats["day_ahead_avg"] = avg_meta["day_ahead"]
        if stats["real_time_avg"] is None and avg_meta.get("real_time") is not None:
            stats["real_time_avg"] = avg_meta["real_time"]

        entry: dict[str, Any] = {
            "area_code": code,
            "name": prov_name,
            "points": len(slots),
            "fetched_at": max((s["fetched_at"] for s in raw_slots), default=None),
            "summary": stats,
            "solar_mechanism_price": avg_meta.get("solar_mechanism_price"),
            "wind_mechanism_price": avg_meta.get("wind_mechanism_price"),
        }
        if include_slots and slots:
            if sample_hourly and len(slots) > 24:
                step = max(1, len(slots) // 24)
                entry["slots"] = slots[::step]
            else:
                entry["slots"] = slots
        provinces_out.append(entry)

    if clean_prov and not provinces_out:
        avail = "、".join(sorted({names.get(c, c) for c in all_codes})[:12])
        hint = f"，当前日期可用省份：{avail}" if avail else ""
        raise OpenApiError(404, f"日期 {clean_date} 暂无「{clean_prov}」的现货电价数据{hint}")

    averages_out = sorted(
        [
            v
            for code, v in avg_by_code.items()
            if not clean_prov or _match_province_filter(clean_prov, code, v.get("area_name") or names.get(code, code))
        ],
        key=lambda v: (v["day_ahead"] is None, -(v["day_ahead"] or 0)),
    )

    payload = {
        "date": clean_date,
        "unit": "元/MWh",
        "is_today": clean_date == today_str,
        "province_count": len(provinces_out),
        "provinces": provinces_out,
        "averages": averages_out,
    }
    summary = f"spot-price {clean_date}" + (f" · {clean_prov}" if clean_prov else f" · {len(provinces_out)}省")
    return payload, summary


def search_energy_stations(
    *,
    q: str = "",
    station_type: str | None = None,
    province: str = "",
    sort: str = "capacity",
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """检索全国 17,842 个风电与光伏新能源场站目录。"""
    st_type = station_type if station_type in ("wind", "solar") else None
    clean_sort = sort if sort in ("capacity", "name") else "capacity"
    res = site_forecast.list_stations(
        keyword=(q or "").strip(),
        type_=st_type,
        province=(province or "").strip(),
        sort=clean_sort,
        limit=max(1, min(limit, 100)),
        offset=max(0, offset),
    )
    return {
        "query": (q or "").strip(),
        "total": res.get("total", 0),
        "has_more": bool(res.get("has_more")),
        "counts": res.get("counts") or {},
        "provinces": res.get("regions") or [],
        "stations": res.get("stations") or [],
    }


def _compact_station_forecast(raw: dict[str, Any]) -> dict[str, Any]:
    """为 LLM/MCP 压缩单站功率预测载荷：保留完整当前状态、逐日发电量与未来 48h 抽样功率曲线。"""
    hourly = raw.get("hourly") or []
    today_idx = int(raw.get("today_index") or 0)
    start_h = max(0, today_idx * 24)
    future_48 = hourly[start_h : start_h + 48]
    sampled = future_48[::3] if len(future_48) > 16 else future_48
    return {
        "station": raw.get("station"),
        "model": raw.get("model"),
        "model_name": raw.get("model_name"),
        "timezone": raw.get("timezone"),
        "updated_at": raw.get("updated_at"),
        "current": raw.get("current"),
        "days": raw.get("days"),
        "future_48h_sample": sampled,
    }


async def query_power_forecast(
    *,
    station_id: str | None = None,
    model: str = "ifs",
    hours: int = 24,
    region: str | None = None,
    compact: bool = False,
) -> tuple[dict[str, Any], bool, str]:
    """
    新能源风光功率预测开放接口：
    - 传入 station_id：返回单站 14 天（过去 7 天 + 未来 7 天）风电/光伏逐时功率与逐日发电量预测（支持 model=ifs|aifs|gfs|grapes|all）
    - 不传 station_id：返回全国 17,842 场站七大区域四模型出力态势（P10/P50/P90、爬坡预警与一致性评分）
    """
    clean_sid = (station_id or "").strip()
    if clean_sid:
        m_key = POWER_MODEL_ALIAS.get((model or "ifs").strip().lower())
        if not m_key:
            raise OpenApiError(400, f"不支持的功率预测模型：{model}，可选 ifs / aifs / gfs / grapes / all")
        try:
            if m_key == "all":
                model_ids = ("ifs", "aifs", "gfs", "grapes")
                results = await asyncio.gather(
                    *(site_forecast.forecast(clean_sid, model=m, include_satellite=False) for m in model_ids),
                    return_exceptions=True,
                )
                ok_map: dict[str, Any] = {}
                errs: list[str] = []
                station_meta = None
                for m, res in zip(model_ids, results):
                    if isinstance(res, KeyError):
                        raise OpenApiError(404, f"未找到新能源场站：{clean_sid}，请先调用 /api/v1/meteo/stations 搜索")
                    if isinstance(res, Exception):
                        errs.append(f"{m}: {res}")
                    else:
                        station_meta = station_meta or res.get("station")
                        ok_map[m] = _compact_station_forecast(res) if compact else res
                if not ok_map:
                    raise OpenApiError(502, f"四模型功率预测全部失败：{'; '.join(errs)}")
                payload = {
                    "mode": "station_multi_model",
                    "station": station_meta,
                    "models": list(ok_map.keys()),
                    "errors": errs,
                    "forecasts": ok_map,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                }
                return payload, False, f"power-forecast {clean_sid} · all"

            raw = await site_forecast.forecast(clean_sid, model=m_key, include_satellite=False)
        except KeyError:
            raise OpenApiError(404, f"未找到新能源场站：{clean_sid}，请先调用 /api/v1/meteo/stations 搜索") from None
        except ValueError as err:
            raise OpenApiError(400, str(err)) from None
        except (RuntimeError, httpx.HTTPError) as err:
            raise OpenApiError(502, f"场站功率预测请求失败：{err}") from None

        out = _compact_station_forecast(raw) if compact else raw
        out = {"mode": "station", **out}
        return out, False, f"power-forecast {clean_sid} · {m_key}"

    # 区域/全国态势模式
    clamped_hours = max(6, min(int(hours or 24), 48))
    try:
        outlook = await site_forecast.power_outlook(hours=clamped_hours)
    except (RuntimeError, httpx.HTTPError) as err:
        raise OpenApiError(502, f"全国新能源态势计算失败：{err}") from None

    clean_region = (region or "").strip()
    regions = outlook.get("regions") or []
    alerts = outlook.get("alerts") or []
    if clean_region:
        regions = [r for r in regions if clean_region in (r.get("region") or "")]
        alerts = [a for a in alerts if clean_region in (a.get("region") or "")]
        if not regions:
            raise OpenApiError(404, f"未匹配到区域「{clean_region}」，可选：西北、华北、东北、华东、华中、华南、西南")

    totals = outlook.get("totals") or {}
    payload = {
        "mode": "regional_outlook",
        "generated_at": outlook.get("generated_at"),
        "hours": outlook.get("hours", clamped_hours),
        "station_count": outlook.get("station_count", 0),
        "models": outlook.get("models") or [],
        "totals": {
            "capacity_kw": totals.get("capacity_kw"),
            "capacity_mw": round((totals.get("capacity_kw") or 0) / 1000.0, 1),
            "current_mw": round((totals.get("current_kw") or 0) / 1000.0, 1),
            "peak_mw": round((totals.get("peak_kw") or 0) / 1000.0, 1),
            "next_ramp_mw": round((totals.get("next_ramp_kw") or 0) / 1000.0, 1),
            "confidence": totals.get("confidence"),
            "series": (totals.get("series") or [])[::2] if compact else (totals.get("series") or []),
        },
        "alerts": alerts,
        "regions": [
            {
                **r,
                "capacity_mw": round((r.get("capacity_kw") or 0) / 1000.0, 1),
                "series": (r.get("series") or [])[::3] if compact else (r.get("series") or []),
            }
            for r in regions
        ],
    }
    summary = f"power-outlook {clamped_hours}h" + (f" · {clean_region}" if clean_region else " · nationwide")
    return payload, True, summary


def _resolve_spot_area_code(province: str | None) -> str | None:
    clean = (province or "").strip()
    if not clean:
        return None
    from ..grid.forecast import SPOT_AREA_TO_NODES

    for code, (name, _) in SPOT_AREA_TO_NODES.items():
        if _match_province_filter(clean, code, name):
            return code
    # 兼容省简称代码（如 JS/SD/GD）
    abbr_map = {
        "hb": "130000000001", "sx": "140000000000", "mx": "150000000000", "md": "150000000001",
        "ln": "210000000000", "jl": "220000000000", "hl": "230000000000", "sh": "310000000000",
        "js": "320000000000", "zj": "330000000000", "ah": "340000000000", "fj": "350000000000",
        "jx": "360000000000", "sd": "370000000000", "ha": "410000000000", "hb_c": "420000000000",
        "hn": "430000000000", "gd": "440000000000", "gx": "450000000000", "hi": "460000000000",
        "cq": "500000000000", "sc": "510000000000", "gz": "520000000000", "yn": "530000000000",
        "sn": "610000000000", "gs": "620000000000", "qh": "630000000000", "nx": "640000000000",
        "xj": "650000000000",
    }
    if clean.lower() in abbr_map:
        return abbr_map[clean.lower()]
    raise OpenApiError(404, f"未匹配到现货市场省份「{clean}」，示例：江苏、山东、山西、广东、甘肃、蒙西、四川")


async def query_grid_dispatch(
    *,
    hours: int = 48,
    model: str = "ensemble",
    region: str | None = None,
    compact: bool = False,
) -> tuple[dict[str, Any], bool, str]:
    """全国 8 大同步电网区 / 38 节点 / 70 通道 24–72h 动态消纳、弃风弃光与通道拥堵开放接口。"""
    from ..grid.forecast import grid_dispatch_forecast

    clamped_h = max(24, min(int(hours or 48), 72))
    m_raw = (model or "ensemble").strip().lower()
    m_key = "ensemble" if m_raw in ("ensemble", "best", "optimal") else POWER_MODEL_ALIAS.get(m_raw, "")
    if not m_key or m_key == "all":
        raise OpenApiError(400, f"不支持的调度模型：{model}，可选 ensemble / ifs / aifs / gfs / grapes")

    try:
        raw = await grid_dispatch_forecast(hours=clamped_h, model=m_key)
    except (ValueError, RuntimeError, httpx.HTTPError) as err:
        raise OpenApiError(502, f"全国电网调度预报暂不可用：{err}") from None

    clean_reg = (region or "").strip()
    regions = raw.get("regions") or []
    nodes = raw.get("nodes") or []
    corridors = raw.get("corridors") or []
    alerts = raw.get("alerts") or []
    if clean_reg:
        regions = [r for r in regions if clean_reg in (r.get("region") or "")]
        nodes = [n for n in nodes if clean_reg in (n.get("region") or "") or clean_reg in (n.get("province") or "")]
        corridors = [
            c for c in corridors
            if clean_reg in (c.get("from_region") or "") or clean_reg in (c.get("to_region") or "")
        ]
        alerts = [a for a in alerts if clean_reg in (a.get("region") or "")]
        if not regions and not nodes:
            raise OpenApiError(404, f"未匹配到电网区域「{clean_reg}」，可选：华北、东北、蒙西、西北、华东、华中、西南、南方")

    nat = raw.get("national") or {}
    nat_series = nat.get("series") or []
    payload = {
        "generated_at": raw.get("generated_at"),
        "engine_version": raw.get("engine_version"),
        "model": raw.get("model"),
        "ensemble_meta": raw.get("ensemble_meta"),
        "hours": raw.get("hours", clamped_h),
        "national_summary": nat.get("summary"),
        "national_series": nat_series[::3] if compact else nat_series,
        "regions": [
            {k: v for k, v in r.items() if k != "series"}
            if compact
            else r
            for r in regions
        ],
        "top_nodes": [
            {k: v for k, v in n.items() if k != "hourly"}
            for n in sorted(nodes, key=lambda x: -float(x.get("re_curtail_gwh") or 0.0))[: (12 if compact else len(nodes))]
        ],
        "top_corridors": [
            {k: v for k, v in c.items() if k != "hourly_gw"}
            for c in corridors[: (12 if compact else len(corridors))]
        ],
        "intra_bottlenecks": raw.get("intra_bottlenecks") or [],
        "alerts": alerts[:10],
    }
    summary = f"grid-dispatch {m_key} {clamped_h}h" + (f" · {clean_reg}" if clean_reg else " · nationwide")
    return payload, True, summary


async def query_watershed_hydrology(
    *,
    basin: str | None = None,
    model: str = "ifs",
    compact: bool = False,
) -> tuple[dict[str, Any], bool, str]:
    """90m-DEM 18 大水电流域水文径流、积雪融雪、72h 洪峰演进与 20 座沿海核电基地可用容量开放接口。"""
    from ..grid.forecast import grid_dispatch_forecast

    m_key = POWER_MODEL_ALIAS.get((model or "ifs").strip().lower(), "ifs")
    if m_key == "all":
        m_key = "ifs"
    try:
        raw = await grid_dispatch_forecast(hours=72, model=m_key)
    except (ValueError, RuntimeError, httpx.HTTPError) as err:
        raise OpenApiError(502, f"流域水文与核电数据暂不可用：{err}") from None

    hn = raw.get("hydro_nuclear") or {}
    basins = hn.get("basins") or []
    clean_b = (basin or "").strip().lower()
    if clean_b:
        basins = [
            b for b in basins
            if clean_b in str(b.get("basin_id") or "").lower()
            or clean_b in str(b.get("name") or "").lower()
            or clean_b in str(b.get("river_system") or "").lower()
        ]
        if not basins:
            raise OpenApiError(404, f"未匹配到水电流域「{basin}」，示例：长江三峡、雅砻江、大渡河、澜沧江、金沙江、红水河")

    cleaned_basins = []
    for b in basins:
        if compact:
            item = {k: v for k, v in b.items() if k not in ("outline", "hypsometry_bins")}
            if isinstance(item.get("hourly_q_m3s"), list) and len(item["hourly_q_m3s"]) > 24:
                item["hourly_q_m3s"] = item["hourly_q_m3s"][::3]
            cleaned_basins.append(item)
        else:
            cleaned_basins.append(b)

    payload = {
        "generated_at": raw.get("generated_at"),
        "model": raw.get("model"),
        "source": hn.get("source"),
        "basin_count": len(cleaned_basins),
        "watershed_l6_count": hn.get("watershed_l6_count"),
        "watershed_zone_count": hn.get("watershed_zone_count"),
        "national_hydro_gw": hn.get("national_hydro_gw"),
        "national_nuclear_gw": hn.get("national_nuclear_gw"),
        "basins": cleaned_basins,
        "nuclear_bases": hn.get("nuclear_bases") or [],
    }
    summary = f"watersheds {basin or 'all18'}"
    return payload, True, summary


async def query_spot_price_forecast(
    *,
    province: str | None = None,
    date: str | None = None,
    model: str = "ensemble",
    power_mw: float = 10.0,
    capacity_mwh: float = 20.0,
    round_trip_eff: float = 0.85,
    degradation_cost: float = 50.0,
    compact: bool = False,
) -> tuple[dict[str, Any], bool, str]:
    """29 省定量日前现货电价预测（元/MWh · P10/P50/P90 置信带）、四模式分歧与明日储能实战充放电计划开放接口。"""
    from ..grid.price_forecast import get_spot_price_forecast

    area_code = _resolve_spot_area_code(province)
    m_raw = (model or "ensemble").strip().lower()
    m_key = "ensemble" if m_raw in ("ensemble", "best", "optimal") else POWER_MODEL_ALIAS.get(m_raw, "")
    if not m_key or m_key == "all":
        raise OpenApiError(400, f"不支持的模型：{model}，可选 ensemble / ifs / aifs / gfs / grapes")

    try:
        data = await get_spot_price_forecast(
            area_code=area_code,
            model=m_key,
            target_date=(date or "").strip() or None,
            power_mw=float(power_mw),
            capacity_mwh=float(capacity_mwh),
            round_trip_eff=float(round_trip_eff),
            degradation_cost=float(degradation_cost),
        )
    except ValueError as err:
        raise OpenApiError(400, str(err)) from None
    except (RuntimeError, httpx.HTTPError) as err:
        raise OpenApiError(502, f"定量日前电价预测暂不可用：{err}") from None

    if compact and not area_code:
        # 全国 29 省 MCP 模式下精简逐小时数组节省 LLM Token，保留完整汇总、概率、分歧度与明日充放电窗口
        slim_provs = []
        for p in data.get("provinces") or []:
            sp = p["storage_plan"]
            slim_provs.append(
                {
                    "area_code": p["area_code"],
                    "name": p["name"],
                    "region": p["region"],
                    "target_date": p["target_date"],
                    "calibration_mode": p["calibration_mode"],
                    "price_available": p["price_available"],
                    "recommended_mode": sp["recommended_mode"],
                    "stress_mode": sp["stress_mode"],
                    "summary": p["summary"],
                    "divergence": p["divergence"],
                    "curtail_gwh": p.get("curtail_gwh"),
                    "recommendation": sp["recommendation"],
                    "confidence": sp["confidence"],
                    "one_cycle": {k: v for k, v in sp["one_cycle"].items() if k != "hourly_action"} if sp["one_cycle"] else None,
                    "two_cycle": {k: v for k, v in sp["two_cycle"].items() if k != "hourly_action"} if sp["two_cycle"] else None,
                }
            )
        data = {**data, "provinces": slim_provs}

    summary = f"spot-forecast {m_key}" + (f" · {province}" if province else f" · {data.get('province_count', 0)}省")
    return data, True, summary


async def query_trading_briefing(
    *,
    model: str = "ensemble",
    date: str | None = None,
    include_markdown: bool = True,
) -> tuple[dict[str, Any], bool, str]:
    """每日 08:00 电力现货盘前交易晨报开放接口（Top 5 套利省份、深谷/冲高预警、四模式分歧、通道拥堵与水核电动态）。"""
    from ..grid.briefing import build_daily_briefing

    m_raw = (model or "ensemble").strip().lower()
    m_key = "ensemble" if m_raw in ("ensemble", "best", "optimal") else POWER_MODEL_ALIAS.get(m_raw, "ensemble")
    if m_key == "all":
        m_key = "ensemble"
    try:
        data = await build_daily_briefing(model=m_key, target_date=(date or "").strip() or None)
    except (ValueError, RuntimeError, httpx.HTTPError) as err:
        raise OpenApiError(502, f"盘前交易晨报暂不可用：{err}") from None

    if not include_markdown:
        data = {k: v for k, v in data.items() if k != "markdown"}
    return data, True, f"trading-briefing {data.get('target_date')} · {m_key}"

