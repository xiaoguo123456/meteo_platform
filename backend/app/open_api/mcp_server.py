"""内置 Remote MCP Server（Streamable HTTP / JSON-RPC 2.0），与 REST API 共用同一套 API Token 鉴权与配额。"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from ..site_forecast import list_stations
from . import store
from .catalog import catalog_payload
from .service import OpenApiError, build_llm_forecast_digest, compare_models, fetch_open_meteo_forecast

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "qingchuan-meteo-mcp", "version": "1.0.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_weather_forecast",
        "description": "获取全球任意经纬度的多模型逐时气象预报摘要（自动压缩为极值、分日统计与抽样时序以节省 Token），支持常规、风电、光伏与极端天气预设。",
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
        "description": "在指定坐标横向对比 ECMWF IFS / AIFS / NOAA GFS / CMA GRAPES 多套数值天气预报模型，返回各模型极值、集合均值与最大分歧时刻。",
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
        "description": "按场站名或省份检索中国风电/光伏新能源场站目录，获取经纬度与装机容量以便进一步查询气象预报。",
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
        "name": "list_meteo_catalog",
        "description": "列出晴川观象自部署 Open-Meteo 平台支持的全部气象模型、要素字典与场景预设。",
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


async def handle_mcp_post(request: Request) -> JSONResponse:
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
    if method == "notifications/initialized":
        return JSONResponse({}, status_code=202)
    if method == "ping":
        return _rpc_ok(req_id, {})
    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": TOOLS})

    if method != "tools/call":
        return _rpc_err(req_id, -32601, f"Method not found: {method}")

    # 执行工具调用必须校验 API Token 并计入配额
    key_info, err_msg, status, rate_headers = store.verify_and_consume_token(token)
    if not key_info:
        return _rpc_err(req_id, -32001 if status == 401 else -32002, err_msg or "Unauthorized", http_status=status, headers=rate_headers)

    tool_name = params.get("name")
    args = params.get("arguments") or {}
    t0 = time.monotonic()
    cache_hit = False
    summary = f"mcp:{tool_name}"
    http_code = 200
    try:
        if tool_name == "list_meteo_catalog":
            result_data = catalog_payload()
            cache_hit = True
        elif tool_name == "search_station":
            kw = str(args.get("keyword") or "").strip()
            st_type = args.get("type") if args.get("type") in ("wind", "solar") else None
            limit = max(1, min(20, int(args.get("limit") or 8)))
            res = list_stations(keyword=kw, type_=st_type, limit=limit)
            result_data = {"total": res.get("total", 0), "items": res.get("items", [])}
            summary = f"mcp:search_station({kw})"
            cache_hit = True
        elif tool_name == "get_weather_forecast":
            raw, cache_hit, summary = await fetch_open_meteo_forecast(
                latitude=args["latitude"],
                longitude=args["longitude"],
                models=args.get("models") or "ecmwf_ifs025",
                preset=args.get("preset") or "basic",
                hourly=args.get("hourly"),
                forecast_days=int(args.get("forecast_days") or 3),
            )
            result_data = build_llm_forecast_digest(raw)
        elif tool_name == "compare_nwp_models":
            cmp_data, cache_hit, summary = await compare_models(
                latitude=float(args["latitude"]),
                longitude=float(args["longitude"]),
                variable=str(args.get("variable") or "temperature_2m"),
                models=args.get("models") or "ifs,aifs,gfs,grapes",
                forecast_days=int(args.get("forecast_days") or 3),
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
        else:
            http_code = 400
            return _rpc_err(req_id, -32602, f"Unknown tool: {tool_name}", headers=rate_headers)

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
