"""内置 Remote MCP Server（Streamable HTTP / JSON-RPC 2.0），与 REST API 共用同一套 API Token 鉴权与配额。"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from ..site_forecast import list_stations
from . import store
from .catalog import catalog_payload
from .cities import resolve_location, search_cities
from .energy import (
    query_grid_dispatch,
    query_power_forecast,
    query_spot_price,
    query_spot_price_forecast,
    query_trading_briefing,
    query_watershed_hydrology,
)
from .service import OpenApiError, build_llm_forecast_digest, compare_models, fetch_open_meteo_forecast
from .warnings import query_warnings
from .weather import fetch_city_weather

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "qingchuan-meteo-mcp", "version": "1.4.0"}


def _read_only_annotations(title: str, *, open_world: bool) -> dict[str, Any]:
    return {
        "title": title,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": open_world,
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_china_cities",
        "title": "Search China Cities",
        "description": "模糊搜索中国 3,577 个省/市/区/县，支持简称、省+市组合、拼音和 6 位国标 adcode，返回精准经纬度与行政区划码。",
        "annotations": _read_only_annotations("Search China Cities", open_world=False),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "城市或区县关键词，如 北京、朝阳、朝阳市、江苏南通、shanghai、110105"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_city_weather",
        "title": "Get China City Weather",
        "description": "获取中国城市商业级天气（实时中文天气、体感温度、风向风力等级、7~14天预报含日出日落、24~72小时逐时预报、5项生活指数，以及自动附带的中央气象台实时生效预警）。",
        "annotations": _read_only_annotations("Get China City Weather", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市或区县名，如 北京、上海浦东、杭州、成都"},
                "adcode": {"type": "string", "description": "可选，6 位国标行政区划码，如 110105"},
                "latitude": {"type": "number", "description": "可选，纬度 (-90 ~ 90)"},
                "longitude": {"type": "number", "description": "可选，经度 (-180 ~ 180)"},
                "days": {"type": "integer", "minimum": 1, "maximum": 14, "default": 7},
                "hours": {"type": "integer", "minimum": 0, "maximum": 72, "default": 24, "description": "未来逐时小时数 (0-72，0 表示仅返回逐日与实况)"},
            },
        },
    },
    {
        "name": "get_precipitation_nowcast",
        "title": "Get Minute-Level Precipitation Nowcast",
        "description": "获取东亚（含中国）任意城市或经纬度的分钟级短临降水预报（未来 120 分钟逐分钟雨强、5 分钟步长序列、简洁中文降雨起止摘要，以及无缝衔接的 48 小时逐时降水趋势）。数据源为 NOAA RRQPE 4km 实况 + 光流外推 + ECMWF IFS 9km 融合。",
        "annotations": _read_only_annotations("Get Minute-Level Precipitation Nowcast", open_world=False),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市或区县名，如 北京、上海、广州、杭州、阜阳"},
                "adcode": {"type": "string", "description": "可选，6 位国标行政区划码"},
                "latitude": {"type": "number", "description": "可选，纬度 (0 ~ 60)"},
                "longitude": {"type": "number", "description": "可选，经度 (65 ~ 150)"},
            },
        },
    },
    {
        "name": "get_weather_warnings",
        "title": "Get China Weather Warnings",
        "description": "查询中国全国或指定省/市/县当前实时生效的气象灾害预警（每 5 分钟同步中央气象台，含暴雨/台风/寒潮/大风等红橙黄蓝预警正文与防御指南）。",
        "annotations": _read_only_annotations("Get China Weather Warnings", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "可选，按城市或区县查询（自动匹配县/市/省三级生效预警）"},
                "adcode": {"type": "string", "description": "可选，按 6 位国标行政区划码查询"},
                "province": {"type": "string", "description": "可选，按省份筛选，如 广东、山东、湖北"},
                "level": {"type": "string", "enum": ["red", "orange", "yellow", "blue"], "description": "可选，预警级别"},
                "type": {"type": "string", "description": "可选，灾种关键词，如 暴雨、台风、大风、寒潮、大雾、道路结冰"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "detail": {"type": "boolean", "default": True, "description": "是否附带预警正文描述与防御指南"},
            },
        },
    },
    {
        "name": "get_weather_forecast",
        "title": "Get Global NWP Forecast",
        "description": "获取全球任意经纬度的多模型逐时气象预报摘要（自动压缩为极值、分日统计与抽样时序以节省 Token），支持常规、风电、光伏与极端天气预设。",
        "annotations": _read_only_annotations("Get Global NWP Forecast", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "纬度，范围 -90 ~ 90，如 31.98"},
                "longitude": {"type": "number", "description": "经度，范围 -180 ~ 180，如 121.09"},
                "models": {
                    "type": "string",
                    "description": "数值预报模型，支持逗号多选：ecmwf_ifs025 (ifs)、ecmwf_aifs025 (aifs)、gfs_global (gfs)、cma_grapes_global (grapes)",
                    "default": "ecmwf_ifs025",
                },
                "preset": {
                    "type": "string",
                    "enum": ["basic", "wind_power", "solar_power", "extreme"],
                    "description": "场景要素预设包（未指定 hourly 时生效）",
                    "default": "basic",
                },
                "hourly": {
                    "type": "string",
                    "description": "可选，自定义逐时要素（逗号分隔），如 temperature_2m,wind_speed_100m,shortwave_radiation",
                },
                "forecast_days": {"type": "integer", "minimum": 1, "maximum": 14, "default": 3, "description": "预报天数 (1-14)"},
            },
            "required": ["latitude", "longitude"],
        },
    },
    {
        "name": "compare_nwp_models",
        "title": "Compare NWP Models",
        "description": "在指定坐标横向对比 ECMWF IFS / AIFS / NOAA GFS / CMA GRAPES 多套数值天气预报模型，返回各模型极值、集合均值与最大分歧时刻。",
        "annotations": _read_only_annotations("Compare NWP Models", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "纬度 (-90 ~ 90)"},
                "longitude": {"type": "number", "description": "经度 (-180 ~ 180)"},
                "variable": {
                    "type": "string",
                    "description": "要对比的气象要素，如 temperature_2m、wind_speed_100m、shortwave_radiation、precipitation",
                    "default": "temperature_2m",
                },
                "models": {"type": "string", "default": "ifs,aifs,gfs,grapes", "description": "对比的模型列表（逗号分隔）"},
                "forecast_days": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
            },
            "required": ["latitude", "longitude"],
        },
    },
    {
        "name": "search_station",
        "title": "Search Renewable Stations",
        "description": "按场站名或省份检索中国风电/光伏新能源场站目录，获取经纬度与装机容量以便进一步查询气象预报。",
        "annotations": _read_only_annotations("Search Renewable Stations", open_world=False),
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "场站名称、城市或省份关键词，如 张北、酒泉、通州"},
                "type": {"type": "string", "enum": ["wind", "solar"], "description": "可选：只查风电 (wind) 或光伏 (solar)"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "get_spot_price",
        "title": "Get China Electricity Spot Price",
        "description": "查询中国 29 个省级/区域电网的日前与实时电力现货出清电价（元/MWh），返回各省均价、峰谷极值与价差摘要，以及可选分时出清曲线。",
        "annotations": _read_only_annotations("Get China Electricity Spot Price", open_world=False),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "可选，交易日期 YYYY-MM-DD；留空返回最新一天"},
                "province": {"type": "string", "description": "可选，按省份名称或代码筛选，如 江苏、山东、山西、广东、甘肃、JS、SD"},
                "include_slots": {"type": "boolean", "default": False, "description": "是否附带 24 点抽样分时曲线（查单省建议 true，查全国建议 false 省 Token）"},
            },
        },
    },
    {
        "name": "get_power_forecast",
        "title": "Get Renewable Power Forecast",
        "description": "查询中国风电/光伏功率预测：传入 station_id 返回单站 14 天多模型功率与发电量预测；不传 station_id 返回全国 17,842 场站七大区域四模型出力 P10/P50/P90 态势与 6 小时爬坡预警。",
        "annotations": _read_only_annotations("Get Renewable Power Forecast", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "station_id": {"type": "string", "description": "可选，风电/光伏场站 ID（可先调用 search_station 获取），留空返回全国/区域态势"},
                "model": {
                    "type": "string",
                    "enum": ["ifs", "aifs", "gfs", "grapes", "all"],
                    "default": "ifs",
                    "description": "单站模式下的数值模型，all 表示四模型并行对比",
                },
                "region": {"type": "string", "description": "区域态势筛选：西北、华北、东北、华东、华中、华南、西南"},
                "hours": {"type": "integer", "minimum": 6, "maximum": 48, "default": 24, "description": "区域态势预测窗口小时数"},
            },
        },
    },
    {
        "name": "get_grid_dispatch",
        "title": "Get China National Grid Dispatch",
        "description": "查询中国 8 大同步电网区、38 个调度节点与 70 条特高压/省内通道未来 24–72h 动态消纳、弃风弃光与拥堵预报（默认使用近 14 日实盘最优的四模式融合 Ensemble）。",
        "annotations": _read_only_annotations("Get China National Grid Dispatch", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours": {"type": "integer", "minimum": 24, "maximum": 72, "default": 48, "description": "预报窗口小时数 (24-72)"},
                "model": {
                    "type": "string",
                    "enum": ["ensemble", "ifs", "aifs", "gfs", "grapes"],
                    "default": "ensemble",
                    "description": "调度模型，默认 ensemble 四模式动态最优融合",
                },
                "region": {"type": "string", "description": "可选，按电网区域筛选：华北、东北、蒙西、西北、华东、华中、西南、南方"},
            },
        },
    },
    {
        "name": "get_watershed_hydrology",
        "title": "Get 90m-DEM Watershed Hydrology & Nuclear",
        "description": "查询中国 18 大主力水电流域（90m-DEM 258 子流域 + 4 高程带 HBV-Snow + 新安江-河网演进）的实时来水丰枯、72h 降雨/融雪洪峰预警及沿海 20 座核电基地可用容量。",
        "annotations": _read_only_annotations("Get 90m-DEM Watershed Hydrology & Nuclear", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "basin": {"type": "string", "description": "可选，按流域名称筛选，如 长江三峡、雅砻江、大渡河、澜沧江、金沙江、红水河"},
                "model": {"type": "string", "enum": ["ifs", "aifs", "gfs", "grapes"], "default": "ifs"},
            },
        },
    },
    {
        "name": "get_spot_price_forecast",
        "title": "Get 29-Province Quantitative Spot Price Forecast",
        "description": "获取中国 29 省次日定量日前现货电价预测（元/MWh · P10/P50/P90 保形置信带）、深谷/高价概率、四模式天气分歧度（DART 风险）及明日储能 1 充 1 放 / 2 充 2 放最优充放电计划与预期净收益。",
        "annotations": _read_only_annotations("Get 29-Province Quantitative Spot Price Forecast", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "province": {"type": "string", "description": "可选，省份名称或代码（如 山东、江苏、山西、广东、甘肃、SD、JS）；留空返回全国 29 省套利排行摘要"},
                "date": {"type": "string", "description": "可选，目标预测日期 YYYY-MM-DD，默认明日 (D+1)"},
                "model": {"type": "string", "enum": ["ensemble", "ifs", "aifs", "gfs", "grapes"], "default": "ensemble"},
                "power_mw": {"type": "number", "default": 10.0, "description": "储能测算功率 (MW)"},
                "capacity_mwh": {"type": "number", "default": 20.0, "description": "储能测算容量 (MWh)"},
            },
        },
    },
    {
        "name": "get_trading_briefing",
        "title": "Get Daily Electricity Trading Morning Briefing",
        "description": "获取晴川观象每日盘前电力现货交易晨报（Top 5 储能套利高地、深谷/负电价与晚峰冲高预警、四模式天气分歧度、跨区通道拥堵、90m-DEM 流域来水与近 14 日实盘复盘），含结构化数据与完整 Markdown。",
        "annotations": _read_only_annotations("Get Daily Electricity Trading Morning Briefing", open_world=True),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "可选，目标交易日 YYYY-MM-DD，默认明日"},
                "model": {"type": "string", "enum": ["ensemble", "ifs", "aifs", "gfs", "grapes"], "default": "ensemble"},
            },
        },
    },
    {
        "name": "list_meteo_catalog",
        "title": "List Weather Models Catalog",
        "description": "列出晴川观象自部署 Open-Meteo 平台支持的全部气象模型、要素字典与场景预设。",
        "annotations": _read_only_annotations("List Weather Models Catalog", open_world=False),
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _extract_token(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.query_params.get("apikey") or request.headers.get("x-api-key") or "").strip()


def _rpc_ok(req_id: Any, result: dict[str, Any], headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result}, headers=headers or {})


def _rpc_err(req_id: Any, code: int, message: str, http_status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        status_code=http_status,
        headers=headers or {},
    )


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


async def handle_mcp_post(request: Request) -> Response:
    token = _extract_token(request)
    try:
        body = await request.json()
    except ValueError:
        return _rpc_err(None, -32700, "Invalid JSON payload", http_status=400)

    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return _rpc_err(body.get("id") if isinstance(body, dict) else None, -32600, "Invalid JSON-RPC 2.0 request", http_status=400)

    method = body.get("method")
    req_id = body.get("id")
    params = body.get("params") or {}

    if method == "initialize":
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "notifications/initialized" or ("id" not in body and isinstance(method, str) and method.startswith("notifications/")):
        return Response(status_code=202)
    if method == "ping":
        return _rpc_ok(req_id, {})
    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": TOOLS})

    if method != "tools/call":
        return _rpc_err(req_id, -32601, f"Method not found: {method}")

    # 执行工具调用必须校验 API Token 并计入配额
    key_info, err_msg, status, rate_headers = store.verify_and_consume_token(
        token,
        origin=request.headers.get("origin"),
        referer=request.headers.get("referer"),
    )
    if not key_info:
        return _rpc_err(req_id, -32001 if status == 401 else -32002, err_msg or "Unauthorized", http_status=status, headers=rate_headers)

    tool_name = params.get("name")
    raw_args = params.get("arguments")
    t0 = time.monotonic()
    cache_hit = False
    summary = f"mcp:{tool_name}"
    http_code = 500
    try:
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            raise ValueError("arguments 必须为 JSON 对象")

        if tool_name == "list_meteo_catalog":
            result_data = catalog_payload()
            cache_hit = True
        elif tool_name == "search_china_cities":
            q = str(args.get("query") or "").strip()
            limit = max(1, min(20, int(args.get("limit") or 8)))
            matches = search_cities(q, limit=limit)
            result_data = {"query": q, "count": len(matches), "cities": matches}
            summary = f"mcp:search_china_cities({q})"
            cache_hit = True
        elif tool_name == "get_city_weather":
            raw_hours = args.get("hours")
            hours_val = 24 if raw_hours is None else max(0, min(72, int(raw_hours)))
            result_data, cache_hit, summary = await fetch_city_weather(
                city=_opt_str(args.get("city")),
                adcode=_opt_str(args.get("adcode")),
                latitude=_opt_str(args.get("latitude") if args.get("latitude") is not None else args.get("lat")),
                longitude=_opt_str(args.get("longitude") if args.get("longitude") is not None else args.get("lon")),
                days=max(1, min(14, int(args.get("days") or 7))),
                hours=hours_val,
            )
        elif tool_name == "get_precipitation_nowcast":
            from ..precip_nowcast import query_point_nowcast

            lat_s, lon_s, matched_city = resolve_location(
                city=_opt_str(args.get("city")),
                adcode=_opt_str(args.get("adcode")),
                latitude=_opt_str(args.get("latitude") if args.get("latitude") is not None else args.get("lat")),
                longitude=_opt_str(args.get("longitude") if args.get("longitude") is not None else args.get("lon")),
            )
            try:
                raw_nc = query_point_nowcast(float(lon_s), float(lat_s))
            except RuntimeError as err:
                raise OpenApiError(503, str(err)) from None
            # MCP 响应做紧凑压缩，避免 120 条逐分钟对象浪费 LLM Token，保留核心 5 分钟曲线与 48h 有雨时段
            rain_windows = [h for h in raw_nc.get("hourly_48h") or [] if (h.get("rain_rate_mm_h") or 0) >= 0.1][:24]
            result_data = {
                "location": matched_city or {"latitude": raw_nc["latitude"], "longitude": raw_nc["longitude"]},
                "source": raw_nc["source"],
                "obs_time": raw_nc["obs_time"],
                "updated_at": raw_nc["updated_at"],
                "summary": raw_nc["summary"],
                "current": raw_nc["current"],
                "stats_2h": raw_nc["stats_2h"],
                "step_5m": raw_nc["step_5m"],
                "hourly_48h_rain_windows": rain_windows,
            }
            summary = f"mcp:nowcast({(matched_city or {}).get('display_name') or f'{lat_s},{lon_s}'})"
            cache_hit = True
        elif tool_name == "get_weather_warnings":
            detail_val = args.get("detail")
            result_data = await query_warnings(
                city=_opt_str(args.get("city")),
                adcode=_opt_str(args.get("adcode")),
                latitude=_opt_str(args.get("latitude")),
                longitude=_opt_str(args.get("longitude")),
                province=_opt_str(args.get("province")),
                level=_opt_str(args.get("level")),
                signal_type=_opt_str(args.get("type")),
                limit=max(1, min(50, int(args.get("limit") or 20))),
                include_detail=True if detail_val is None else bool(detail_val),
            )
            summary = f"mcp:warnings({args.get('city') or args.get('province') or args.get('level') or 'all'})"
            cache_hit = True
        elif tool_name == "search_station":
            kw = str(args.get("keyword") or "").strip()
            st_type = args.get("type") if args.get("type") in ("wind", "solar") else None
            limit = max(1, min(20, int(args.get("limit") or 8)))
            res = list_stations(keyword=kw, type_=st_type, limit=limit)
            result_data = {"total": res.get("total", 0), "items": res.get("stations", [])}
            summary = f"mcp:search_station({kw})"
            cache_hit = True
        elif tool_name == "get_weather_forecast":
            lat_s, lon_s, matched_city = resolve_location(
                latitude=_opt_str(args.get("latitude") if args.get("latitude") is not None else args.get("lat")),
                longitude=_opt_str(args.get("longitude") if args.get("longitude") is not None else args.get("lon")),
                city=_opt_str(args.get("city")),
                adcode=_opt_str(args.get("adcode")),
            )
            raw, cache_hit, summary = await fetch_open_meteo_forecast(
                latitude=lat_s,
                longitude=lon_s,
                models=args.get("models") or args.get("model") or "ecmwf_ifs025",
                preset=args.get("preset") or "basic",
                hourly=args.get("hourly"),
                forecast_days=int(args.get("forecast_days") or args.get("days") or 3),
            )
            result_data = build_llm_forecast_digest(raw)
            if matched_city:
                result_data["matched_city"] = matched_city
        elif tool_name == "compare_nwp_models":
            lat_s, lon_s, matched_city = resolve_location(
                latitude=_opt_str(args.get("latitude") if args.get("latitude") is not None else args.get("lat")),
                longitude=_opt_str(args.get("longitude") if args.get("longitude") is not None else args.get("lon")),
                city=_opt_str(args.get("city")),
                adcode=_opt_str(args.get("adcode")),
            )
            cmp_data, cache_hit, summary = await compare_models(
                latitude=float(lat_s),
                longitude=float(lon_s),
                variable=str(args.get("variable") or "temperature_2m"),
                models=args.get("models") or args.get("model") or "ifs,aifs,gfs,grapes",
                forecast_days=int(args.get("forecast_days") or args.get("days") or 3),
            )
            # 精简 series 抽样，避免撑爆 LLM 上下文
            times = cmp_data.get("times") or []
            step = max(1, len(times) // 36) if times else 1
            result_data = {
                **cmp_data,
                "times": times[::step],
                "series": {k: v[::step] for k, v in (cmp_data.get("series") or {}).items()},
                "ensemble_mean": (cmp_data.get("ensemble_mean") or [])[::step],
                "model_spread": (cmp_data.get("model_spread") or [])[::step],
            }
            if matched_city:
                result_data["location"] = matched_city
        elif tool_name == "get_spot_price":
            prov = _opt_str(args.get("province") or args.get("area_code"))
            inc_slots = args.get("include_slots")
            use_slots = bool(prov) if inc_slots is None else bool(inc_slots)
            result_data, summary = query_spot_price(
                date=_opt_str(args.get("date")),
                province=prov,
                include_slots=use_slots,
                sample_hourly=True,
            )
            cache_hit = True
        elif tool_name == "get_power_forecast":
            result_data, cache_hit, summary = await query_power_forecast(
                station_id=_opt_str(args.get("station_id")),
                model=_opt_str(args.get("model")) or "ifs",
                hours=int(args.get("hours") or 24),
                region=_opt_str(args.get("region")),
                compact=True,
            )
        elif tool_name == "get_grid_dispatch":
            result_data, cache_hit, summary = await query_grid_dispatch(
                hours=int(args.get("hours") or 48),
                model=_opt_str(args.get("model")) or "ensemble",
                region=_opt_str(args.get("region")),
                compact=True,
            )
        elif tool_name == "get_watershed_hydrology":
            result_data, cache_hit, summary = await query_watershed_hydrology(
                basin=_opt_str(args.get("basin")),
                model=_opt_str(args.get("model")) or "ifs",
                compact=True,
            )
        elif tool_name == "get_spot_price_forecast":
            result_data, cache_hit, summary = await query_spot_price_forecast(
                province=_opt_str(args.get("province") or args.get("area_code")),
                date=_opt_str(args.get("date")),
                model=_opt_str(args.get("model")) or "ensemble",
                power_mw=float(args.get("power_mw") or 10.0),
                capacity_mwh=float(args.get("capacity_mwh") or 20.0),
                compact=True,
            )
        elif tool_name == "get_trading_briefing":
            result_data, cache_hit, summary = await query_trading_briefing(
                model=_opt_str(args.get("model")) or "ensemble",
                date=_opt_str(args.get("date")),
                include_markdown=True,
            )
        else:
            http_code = 400
            return _rpc_err(req_id, -32602, f"Unknown tool: {tool_name}", headers=rate_headers)

        http_code = 200
        return _rpc_ok(
            req_id,
            {
                "content": [{"type": "text", "text": json.dumps(result_data, ensure_ascii=False)}],
                "isError": False,
            },
            headers={**rate_headers, "X-Cache": "HIT" if cache_hit else "MISS"},
        )
    except (KeyError, ValueError, TypeError) as err:
        http_code = 400
        return _rpc_ok(
            req_id,
            {"content": [{"type": "text", "text": f"参数错误：{err}"}], "isError": True},
            headers=rate_headers,
        )
    except OpenApiError as err:
        http_code = err.status_code
        return _rpc_ok(
            req_id,
            {"content": [{"type": "text", "text": err.message}], "isError": True},
            headers=rate_headers,
        )
    finally:
        latency_ms = int((time.monotonic() - t0) * 1000)
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint=f"/mcp/{tool_name}",
            params_summary=summary,
            status_code=http_code,
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            client_type="mcp",
        )
