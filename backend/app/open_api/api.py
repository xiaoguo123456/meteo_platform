"""开放平台 FastAPI 路由：用户密钥管理、Open-Meteo 兼容网关、Playground、CLI/Skill 与 MCP。"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..vpp.auth import client_ip, current_user, private
from . import store
from .catalog import catalog_payload
from .cities import popular_cities, resolve_location, search_cities
from .cli_assets import render_cli_script, render_install_sh, render_skill_md
from .energy import (
    list_spot_price_dates,
    query_grid_dispatch,
    query_power_forecast,
    query_spot_price,
    query_spot_price_forecast,
    query_trading_briefing,
    query_watershed_hydrology,
    search_energy_stations,
)
from .grid import build_grid_catalog, build_grid_meta, export_grid
from .mcp_server import SERVER_INFO, TOOLS, handle_mcp_post
from .service import OpenApiError, compare_models, fetch_archive, fetch_elevation, fetch_ensemble, fetch_open_meteo_forecast
from .tiles import TileApiError, build_legend_payload, build_tiles_catalog, build_tiles_meta, render_tile
from .warnings import query_warnings
from .weather import fetch_city_weather

import re

from ..config import get_settings

router = APIRouter()
_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,255}$")


def _public_origin(request: Request) -> str:
    configured = (get_settings().public_origin or "").strip().rstrip("/")
    if configured.startswith(("https://", "http://")):
        return configured
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").strip().lower()
    if proto not in {"http", "https"}:
        proto = "https"
    raw_host = (request.headers.get("host") or request.url.netloc or "meteo.weishenai.cn").strip()
    host = raw_host if _SAFE_HOST_RE.match(raw_host) else "meteo.weishenai.cn"
    return f"{proto}://{host}".rstrip("/")


def _extract_api_token(request: Request, apikey: Optional[str] = None) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (apikey or request.headers.get("x-api-key") or "").strip()


def _verify_rest_token(request: Request, apikey: Optional[str] = None):
    token = _extract_api_token(request, apikey)
    return store.verify_and_consume_token(
        token,
        origin=request.headers.get("origin"),
        referer=request.headers.get("referer"),
    )


def _pick_str(*vals: Optional[str]) -> Optional[str]:
    for v in vals:
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None


def _pick_coord(
    latitude: Optional[str],
    longitude: Optional[str],
    lat: Optional[str],
    lon: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    return _pick_str(latitude, lat), _pick_str(longitude, lon)


def _detect_client_type(request: Request) -> str:
    ua = (request.headers.get("user-agent") or "").lower()
    if ua.startswith("qc-meteo/"):
        return "cli"
    return "rest"


class KeyCreatePayload(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    expires_days: Optional[int] = Field(default=None, ge=1, le=365)
    scope: str = Field(default="all", pattern="^(all|tiles_only)$")
    allowed_referers: Optional[list[str] | str] = Field(default=None)


class KeyUpdatePayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    status: Optional[str] = Field(default=None, pattern="^(active|disabled)$")
    allowed_referers: Optional[list[str] | str] = Field(default=None)


# ── 1. 平台元数据与控制台（需要登录） ─────────────────────────────────────────────

@router.get("/api/v1/meteo/models")
@router.get("/api/open-api/catalog")
def open_api_catalog():
    return JSONResponse(catalog_payload(), headers={"Cache-Control": "public, max-age=300"})


@router.get("/api/open-api/token")
def get_my_token(response: Response, user=Depends(current_user)):
    private(response)
    return store.get_or_create_user_token(user["id"])


@router.post("/api/open-api/token/reset")
def reset_my_token(response: Response, user=Depends(current_user)):
    private(response)
    return store.reset_user_token(user["id"])


@router.get("/api/open-api/keys")
def list_user_keys(response: Response, user=Depends(current_user)):
    private(response)
    return store.user_dashboard(user["id"])


@router.post("/api/open-api/keys")
def create_user_key(payload: KeyCreatePayload, response: Response, user=Depends(current_user)):
    private(response)
    try:
        return store.create_key(
            user["id"],
            payload.name,
            expires_days=payload.expires_days,
            scope=payload.scope,
            allowed_referers=payload.allowed_referers,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from None


@router.patch("/api/open-api/keys/{key_id}")
def update_user_key(key_id: int, payload: KeyUpdatePayload, response: Response, user=Depends(current_user)):
    private(response)
    extra_kwargs = {}
    if "allowed_referers" in payload.model_fields_set:
        extra_kwargs["allowed_referers"] = payload.allowed_referers
    try:
        updated = store.update_key(
            user["id"],
            key_id,
            name=payload.name,
            status=payload.status,
            **extra_kwargs,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from None
    if not updated:
        raise HTTPException(status_code=404, detail="密钥不存在或已吊销")
    return updated


@router.delete("/api/open-api/keys/{key_id}")
def delete_user_key(key_id: int, response: Response, user=Depends(current_user)):
    private(response)
    if not store.revoke_key(user["id"], key_id):
        raise HTTPException(status_code=404, detail="密钥不存在或已吊销")
    return {"ok": True}


# ── 2. 在线调试 Playground（免登录低频体验，登录更宽松） ─────────────────────────

def _check_playground_quota(request: Request) -> None:
    logged_in = False
    client_key = f"ip:{client_ip(request)}"
    try:
        user = current_user(request)
        logged_in = True
        client_key = f"user:{user['id']}"
    except HTTPException:
        pass
    ok, limit_err = store.check_playground_rate_limit(client_key, logged_in=logged_in)
    if not ok:
        raise HTTPException(status_code=429, detail=limit_err)


@router.get("/api/open-api/playground/forecast")
async def playground_forecast(
    request: Request,
    latitude: str = Query(...),
    longitude: str = Query(...),
    hourly: Optional[str] = Query(default=None),
    daily: Optional[str] = Query(default=None),
    models: Optional[str] = Query(default="ecmwf_ifs025"),
    preset: Optional[str] = Query(default=None),
    forecast_days: int = Query(default=14, ge=1, le=16),
    past_days: int = Query(default=0, ge=0, le=92),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    timezone: str = Query(default="Asia/Shanghai"),
    wind_speed_unit: str = Query(default="ms"),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data, cache_hit, _ = await fetch_open_meteo_forecast(
            latitude=latitude,
            longitude=longitude,
            hourly=hourly,
            daily=daily,
            models=models,
            preset=preset,
            forecast_days=forecast_days,
            past_days=past_days,
            start_date=start_date,
            end_date=end_date,
            timezone_name=timezone,
            wind_speed_unit=wind_speed_unit,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None

    latency_ms = int((time.monotonic() - t0) * 1000)
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Cache": "HIT" if cache_hit else "MISS",
            "X-Latency-Ms": str(latency_ms),
        },
    )


@router.get("/api/open-api/playground/archive")
async def playground_archive(
    request: Request,
    latitude: str = Query(...),
    longitude: str = Query(...),
    start_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    hourly: Optional[str] = Query(default=None),
    models: Optional[str] = Query(default=None),
    temporal_resolution: Optional[str] = Query(default=None),
    timezone: str = Query(default="Asia/Shanghai"),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data, cache_hit, _ = await fetch_archive(
            latitude=latitude,
            longitude=longitude,
            start_date=start_date,
            end_date=end_date,
            hourly=hourly,
            models=models,
            temporal_resolution=temporal_resolution,
            timezone_name=timezone,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Cache": "HIT" if cache_hit else "MISS",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


@router.get("/api/open-api/playground/ensemble")
async def playground_ensemble(
    request: Request,
    latitude: str = Query(...),
    longitude: str = Query(...),
    hourly: Optional[str] = Query(default=None),
    models: str = Query(default="ecmwf_ifs025"),
    forecast_days: int = Query(default=7, ge=1, le=35),
    timezone: str = Query(default="Asia/Shanghai"),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data, cache_hit, _ = await fetch_ensemble(
            latitude=latitude,
            longitude=longitude,
            hourly=hourly,
            models=models,
            forecast_days=forecast_days,
            timezone_name=timezone,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Cache": "HIT" if cache_hit else "MISS",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


@router.get("/api/open-api/playground/cities")
def playground_cities(
    q: Optional[str] = Query(default=None, max_length=60),
    keyword: Optional[str] = Query(default=None, max_length=60),
    limit: int = Query(default=10, ge=1, le=30),
):
    term = _pick_str(q, keyword)
    items = search_cities(term, limit=limit) if term else popular_cities(limit=limit)
    return JSONResponse({"query": term or "", "count": len(items), "cities": items}, headers={"Cache-Control": "public, max-age=3600"})


@router.get("/api/open-api/playground/weather")
async def playground_weather(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None),
    lon: Optional[str] = Query(default=None),
    days: int = Query(default=7, ge=1, le=14),
    hours: int = Query(default=24, ge=0, le=72),
    model: str = Query(default="ecmwf_ifs025"),
    timezone: str = Query(default="Asia/Shanghai"),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    try:
        data, cache_hit, _ = await fetch_city_weather(
            city=city,
            adcode=adcode,
            latitude=eff_lat,
            longitude=eff_lon,
            days=days,
            hours=hours,
            model=model,
            timezone_name=timezone,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Cache": "HIT" if cache_hit else "MISS",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


def _query_nowcast_for_location(
    *,
    city: Optional[str],
    adcode: Optional[str],
    latitude: Optional[str],
    longitude: Optional[str],
) -> tuple[dict, str]:
    from ..precip_nowcast import query_point_nowcast

    lat_s, lon_s, matched = resolve_location(
        city=city,
        adcode=adcode,
        latitude=latitude,
        longitude=longitude,
    )
    data = query_point_nowcast(float(lon_s), float(lat_s))
    if matched:
        data["location"] = {
            "name": matched.get("name"),
            "display_name": matched.get("display_name"),
            "adcode": matched.get("adcode"),
            "latitude": float(lat_s),
            "longitude": float(lon_s),
        }
        loc_label = matched.get("display_name") or matched.get("name") or f"{lat_s},{lon_s}"
    else:
        data["location"] = {
            "name": f"{float(lat_s):.3f}°N, {float(lon_s):.3f}°E",
            "display_name": f"{float(lat_s):.3f}°N, {float(lon_s):.3f}°E",
            "adcode": None,
            "latitude": float(lat_s),
            "longitude": float(lon_s),
        }
        loc_label = f"({lat_s},{lon_s})"
    return data, loc_label


@router.get("/api/open-api/playground/nowcast")
async def playground_nowcast(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None),
    lon: Optional[str] = Query(default=None),
):
    """免登录体验：东亚（含中国）分钟级短临降水预报（未来 2 小时逐分钟 + 48 小时趋势）。"""
    _check_playground_quota(request)
    t0 = time.monotonic()
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    try:
        data, _ = await asyncio.to_thread(
            _query_nowcast_for_location,
            city=city,
            adcode=adcode,
            latitude=eff_lat,
            longitude=eff_lon,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from None
    except (RuntimeError, OSError) as err:
        raise HTTPException(status_code=503, detail=str(err)) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "public, max-age=60",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


@router.get("/api/open-api/playground/warnings")
async def playground_warnings(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    province: Optional[str] = Query(default=None, max_length=32),
    level: Optional[str] = Query(default=None, max_length=16),
    type: Optional[str] = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data = await query_warnings(
            city=city,
            adcode=adcode,
            latitude=latitude,
            longitude=longitude,
            province=province,
            level=level,
            signal_type=type,
            limit=limit,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


@router.get("/api/open-api/playground/spot-price")
async def playground_spot_price(
    request: Request,
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    province: Optional[str] = Query(default=None, max_length=32),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data, _ = query_spot_price(date=date, province=province, include_slots=True)
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


@router.get("/api/open-api/playground/power-forecast")
async def playground_power_forecast(
    request: Request,
    station_id: Optional[str] = Query(default=None, max_length=80),
    model: str = Query(default="ifs"),
    hours: int = Query(default=24, ge=6, le=48),
    region: Optional[str] = Query(default=None, max_length=24),
):
    _check_playground_quota(request)
    t0 = time.monotonic()
    try:
        data, cache_hit, _ = await query_power_forecast(
            station_id=station_id,
            model=model,
            hours=hours,
            region=region,
        )
    except OpenApiError as err:
        raise HTTPException(status_code=err.status_code, detail=err.message) from None
    return JSONResponse(
        data,
        headers={
            "Cache-Control": "no-store",
            "X-Cache": "HIT" if cache_hit else "MISS",
            "X-Latency-Ms": str(int((time.monotonic() - t0) * 1000)),
        },
    )


# ── 3. 对外商业 API 网关（商业城市天气 + 数值天气预报 + 电力现货与新能源功率） ──

@router.get("/api/v1/meteo/warnings")
async def v1_meteo_warnings(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60, description="城市/区县名（模糊匹配），如 句容、南京"),
    adcode: Optional[str] = Query(default=None, max_length=16, description="6 位国标行政区划码，自动三级匹配区县+市+省"),
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    province: Optional[str] = Query(default=None, max_length=32, description="按省份筛选，如 江苏、陕西"),
    level: Optional[str] = Query(default=None, max_length=16, description="按等级筛选：红/橙/黄/蓝 或 red/orange/yellow/blue"),
    type: Optional[str] = Query(default=None, max_length=32, description="按灾种筛选，如 暴雪、大风、道路结冰、寒潮、暴雨"),
    include_detail: Optional[bool] = Query(default=None, description="是否附带预警正文与防御指南（查具体城市默认开启）"),
    limit: int = Query(default=50, ge=1, le=200),
    apikey: Optional[str] = Query(default=None),
):
    """全国实时气象灾害预警接口（中央气象台主源 + WMO CMA CAP 自动兜底，每 5 分钟同步）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    summary = city or adcode or province or level or type or (f"({eff_lat},{eff_lon})" if eff_lat and eff_lon else "nationwide")
    http_code = 500
    try:
        data = await query_warnings(
            city=city,
            adcode=adcode,
            latitude=eff_lat,
            longitude=eff_lon,
            province=province,
            level=level,
            signal_type=type,
            include_detail=include_detail,
            limit=limit,
        )
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/warnings",
            params_summary=f"warnings {summary}",
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=True,
            client_type=_detect_client_type(request),
        )

@router.get("/api/v1/meteo/cities")
def v1_meteo_cities(
    q: Optional[str] = Query(default=None, max_length=60, description="城市/区县名称、省市组合、拼音或行政区划码；留空返回热门城市"),
    keyword: Optional[str] = Query(default=None, max_length=60, description="q 参数别名"),
    limit: int = Query(default=10, ge=1, le=50),
):
    """商业级城市模糊搜索（GeoAPI）：覆盖全国 3,577 省/市/区县，支持简称、省市组合、拼音、民族自治县与 adcode。"""
    term = _pick_str(q, keyword)
    items = search_cities(term, limit=limit) if term else popular_cities(limit=limit)
    return JSONResponse(
        {"query": term or "", "count": len(items), "cities": items},
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/api/v1/meteo/weather")
async def v1_meteo_weather(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60, description="城市/区县名，支持模糊匹配，如 北京、江苏南通、朝阳区"),
    adcode: Optional[str] = Query(default=None, max_length=16, description="6 位国标行政区划码或 9 位城市 ID"),
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    days: int = Query(default=7, ge=1, le=14, description="未来逐日预报天数 (1–14)"),
    hours: int = Query(default=24, ge=0, le=72, description="未来逐时预报小时数 (0–72，0 表示仅返回逐日与实况)"),
    model: str = Query(default="ecmwf_ifs025"),
    timezone: str = Query(default="Asia/Shanghai"),
    apikey: Optional[str] = Query(default=None),
):
    """商业级城市天气接口（实况 + 未来 7–14 天 + 未来 0–72 小时 + 生活指数），支持 city / adcode / 经纬度。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    summary = f"{loc_label} · {model} · {days}d/{hours}h"
    http_code = 500
    try:
        data, cache_hit, summary = await fetch_city_weather(
            city=city,
            adcode=adcode,
            latitude=eff_lat,
            longitude=eff_lon,
            days=days,
            hours=hours,
            model=model,
            timezone_name=timezone,
        )
        http_code = 200
        return JSONResponse(
            data,
            headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"},
        )
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/weather",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/nowcast")
async def v1_meteo_nowcast(
    request: Request,
    city: Optional[str] = Query(default=None, max_length=60, description="城市/区县名，支持模糊匹配，如 北京、上海、广州、阜阳"),
    adcode: Optional[str] = Query(default=None, max_length=16, description="6 位国标行政区划码"),
    latitude: Optional[str] = Query(default=None, description="纬度 (0 ~ 60)"),
    longitude: Optional[str] = Query(default=None, description="经度 (65 ~ 150)"),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    apikey: Optional[str] = Query(default=None),
):
    """东亚（含中国）分钟级短临降水预报：未来 120 分钟逐分钟雨强 + 5 分钟步长 + 48 小时融合趋势。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    http_code = 500
    try:
        data, loc_label = await asyncio.to_thread(
            _query_nowcast_for_location,
            city=city,
            adcode=adcode,
            latitude=eff_lat,
            longitude=eff_lon,
        )
        http_code = 200
        return JSONResponse(
            data,
            headers={**rate_headers, "Cache-Control": "public, max-age=60"},
        )
    except ValueError as err:
        http_code = 400
        return JSONResponse({"error": True, "reason": str(err), "detail": str(err)}, status_code=400, headers=rate_headers)
    except (RuntimeError, OSError) as err:
        http_code = 503
        return JSONResponse({"error": True, "reason": str(err), "detail": str(err)}, status_code=503, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/nowcast",
            params_summary=f"{loc_label} · 120m+48h",
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=http_code == 200,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/forecast")
async def v1_meteo_forecast(
    request: Request,
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    hourly: Optional[str] = Query(default=None),
    daily: Optional[str] = Query(default=None),
    current: Optional[str] = Query(default=None),
    models: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None, description="models 参数别名"),
    preset: Optional[str] = Query(default=None),
    forecast_days: Optional[int] = Query(default=None, ge=1, le=16),
    days: Optional[int] = Query(default=None, ge=1, le=16, description="forecast_days 别名"),
    past_days: int = Query(default=0, ge=0, le=92),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    start: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="start_date 别名"),
    end: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="end_date 别名"),
    timezone: str = Query(default="Asia/Shanghai"),
    wind_speed_unit: str = Query(default="ms"),
    temperature_unit: str = Query(default="celsius"),
    precipitation_unit: str = Query(default="mm"),
    apikey: Optional[str] = Query(default=None),
):
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    eff_models = _pick_str(models, model)
    eff_days = forecast_days if forecast_days is not None else (days if days is not None else 3)
    eff_start = _pick_str(start_date, start)
    eff_end = _pick_str(end_date, end)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    span_label = f"{eff_start}~{eff_end}" if (eff_start and eff_end) else f"{eff_days}d" + (f"+past{past_days}d" if past_days else "")
    model_label = eff_models or preset or "default"
    summary = f"{loc_label} · {model_label} · {span_label}"
    http_code = 500
    try:
        lat_s, lon_s, matched_city = resolve_location(latitude=eff_lat, longitude=eff_lon, city=city, adcode=adcode)
        data, cache_hit, summary = await fetch_open_meteo_forecast(
            latitude=lat_s,
            longitude=lon_s,
            hourly=hourly,
            daily=daily,
            current=current,
            models=eff_models,
            preset=preset,
            forecast_days=eff_days,
            past_days=past_days,
            start_date=eff_start,
            end_date=eff_end,
            timezone_name=timezone,
            wind_speed_unit=wind_speed_unit,
            temperature_unit=temperature_unit,
            precipitation_unit=precipitation_unit,
        )
        if matched_city and isinstance(data, dict):
            data = {**data, "location": matched_city}
            summary = f"{matched_city['name']} {summary}"
        http_code = 200
        return JSONResponse(
            data,
            headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"},
        )
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/forecast",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/compare")
async def v1_meteo_compare(
    request: Request,
    latitude: Optional[float] = Query(default=None, ge=-90, le=90),
    longitude: Optional[float] = Query(default=None, ge=-180, le=180),
    lat: Optional[float] = Query(default=None, ge=-90, le=90, description="latitude 别名"),
    lon: Optional[float] = Query(default=None, ge=-180, le=180, description="longitude 别名"),
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    variable: str = Query(default="temperature_2m"),
    models: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None, description="models 别名"),
    forecast_days: Optional[int] = Query(default=None, ge=1, le=10),
    days: Optional[int] = Query(default=None, ge=1, le=10, description="forecast_days 别名"),
    timezone: str = Query(default="Asia/Shanghai"),
    apikey: Optional[str] = Query(default=None),
):
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat = latitude if latitude is not None else lat
    eff_lon = longitude if longitude is not None else lon
    eff_models = _pick_str(models, model) or "ifs,aifs,gfs,grapes"
    eff_days = forecast_days if forecast_days is not None else (days if days is not None else 3)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    summary = f"compare {loc_label} · {variable} · {eff_models}"
    http_code = 500
    try:
        lat_s, lon_s, matched_city = resolve_location(
            latitude=str(eff_lat) if eff_lat is not None else None,
            longitude=str(eff_lon) if eff_lon is not None else None,
            city=city,
            adcode=adcode,
        )
        data, cache_hit, summary = await compare_models(
            latitude=float(lat_s),
            longitude=float(lon_s),
            variable=variable,
            models=eff_models,
            forecast_days=eff_days,
            timezone_name=timezone,
        )
        if matched_city and isinstance(data, dict):
            data = {**data, "location": matched_city}
        http_code = 200
        return JSONResponse(
            data,
            headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"},
        )
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/compare",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/archive")
async def v1_meteo_archive(
    request: Request,
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    start_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    start: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="start_date 别名"),
    end: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="end_date 别名"),
    hourly: Optional[str] = Query(default=None),
    daily: Optional[str] = Query(default=None),
    models: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None, description="models 别名"),
    temporal_resolution: Optional[str] = Query(default=None),
    timezone: str = Query(default="Asia/Shanghai"),
    wind_speed_unit: str = Query(default="ms"),
    apikey: Optional[str] = Query(default=None),
):
    """历史气象再分析数据与葵花卫星辐射实况（/v1/archive，兼容 lat/lon/start/end 别名，支持长跨度并行分片）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    eff_start = _pick_str(start_date, start)
    eff_end = _pick_str(end_date, end)
    eff_models = _pick_str(models, model)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    model_suffix = f" · {eff_models}" if eff_models else ""
    summary = f"archive {loc_label} · {eff_start}~{eff_end}{model_suffix}"
    http_code = 500
    try:
        if not eff_start or not eff_end:
            raise OpenApiError(400, "请提供起止日期参数 start_date 和 end_date（格式 YYYY-MM-DD，也兼容 start / end）")
        lat_s, lon_s, matched_city = resolve_location(latitude=eff_lat, longitude=eff_lon, city=city, adcode=adcode)
        data, cache_hit, summary = await fetch_archive(
            latitude=lat_s,
            longitude=lon_s,
            start_date=eff_start,
            end_date=eff_end,
            hourly=hourly,
            daily=daily,
            models=eff_models,
            temporal_resolution=temporal_resolution,
            timezone_name=timezone,
            wind_speed_unit=wind_speed_unit,
        )
        if matched_city and isinstance(data, dict):
            data = {**data, "location": matched_city}
            summary = f"{matched_city['name']} {summary}"
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/archive",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/ensemble/status")
def v1_meteo_ensemble_status():
    """查看自主商用 ECMWF 51 成员集合预报的最新起报与同步状态。"""
    from ..ensemble_china import ensemble_status
    return JSONResponse(ensemble_status(), headers={"Cache-Control": "no-store"})


@router.get("/api/v1/meteo/ensemble")
async def v1_meteo_ensemble(
    request: Request,
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名"),
    lon: Optional[str] = Query(default=None, description="longitude 别名"),
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    hourly: Optional[str] = Query(default=None),
    models: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None, description="models 别名"),
    forecast_days: Optional[int] = Query(default=None, ge=1, le=35),
    days: Optional[int] = Query(default=None, ge=1, le=35, description="forecast_days 别名"),
    timezone: str = Query(default="Asia/Shanghai"),
    wind_speed_unit: str = Query(default="ms"),
    apikey: Optional[str] = Query(default=None),
):
    """多成员集合预报（Ensemble Forecast）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    eff_models = _pick_str(models, model) or "ecmwf_ifs025"
    eff_days = forecast_days if forecast_days is not None else (days if days is not None else 7)
    loc_label = city or adcode or f"({eff_lat},{eff_lon})"
    summary = f"ensemble {loc_label} · {eff_days}d"
    http_code = 500
    try:
        lat_s, lon_s, matched_city = resolve_location(latitude=eff_lat, longitude=eff_lon, city=city, adcode=adcode)
        data, cache_hit, summary = await fetch_ensemble(
            latitude=lat_s,
            longitude=lon_s,
            hourly=hourly,
            models=eff_models,
            forecast_days=eff_days,
            timezone_name=timezone,
            wind_speed_unit=wind_speed_unit,
        )
        if matched_city and isinstance(data, dict):
            data = {**data, "location": matched_city}
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/ensemble",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/elevation")
async def v1_meteo_elevation(
    request: Request,
    latitude: Optional[str] = Query(default=None),
    longitude: Optional[str] = Query(default=None),
    lat: Optional[str] = Query(default=None, description="latitude 别名，支持逗号分隔最多 100 点"),
    lon: Optional[str] = Query(default=None, description="longitude 别名，支持逗号分隔最多 100 点"),
    city: Optional[str] = Query(default=None, max_length=60),
    adcode: Optional[str] = Query(default=None, max_length=16),
    apikey: Optional[str] = Query(default=None),
):
    """查询指定坐标或城市的海拔高程（米，90m DEM，单次批量最多支持 100 个点）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    eff_lat, eff_lon = _pick_coord(latitude, longitude, lat, lon)
    summary = f"elevation {city or adcode or f'({eff_lat},{eff_lon})'}"
    http_code = 500
    try:
        lat_s, lon_s, matched_city = resolve_location(latitude=eff_lat, longitude=eff_lon, city=city, adcode=adcode)
        data, cache_hit, summary = await fetch_elevation(latitude=lat_s, longitude=lon_s)
        if matched_city and isinstance(data, dict):
            data = {**data, "location": matched_city}
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/elevation",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


# ── 3.5 B 端护城河开放接口：29 省电力现货电价 + 17,842 新能源场站与功率预测 ───────

@router.get("/api/v1/meteo/spot-price/dates")
def v1_meteo_spot_price_dates(limit: int = Query(default=90, ge=1, le=365)):
    """公开元数据：查询已留存的电力现货出清电价日期列表与省份代码目录。"""
    return JSONResponse(list_spot_price_dates(limit=limit), headers={"Cache-Control": "public, max-age=60"})


@router.get("/api/v1/meteo/spot-price")
async def v1_meteo_spot_price(
    request: Request,
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="交易日期 YYYY-MM-DD，留空返回最新一天"),
    province: Optional[str] = Query(default=None, max_length=32, description="按省份名称或代码筛选，如 江苏、山东、JS、SD"),
    area_code: Optional[str] = Query(default=None, max_length=16, description="province 别名（省份代码，如 JS、GD）"),
    include_slots: bool = Query(default=True, description="是否返回分时出清曲线数组"),
    apikey: Optional[str] = Query(default=None),
):
    """中国省级电力现货日前与实时出清电价接口（元/MWh，含峰谷价差与均价汇总）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    prov_filter = _pick_str(province, area_code)
    summary = f"spot-price {date or 'latest'}" + (f" · {prov_filter}" if prov_filter else "")
    http_code = 500
    try:
        data, summary = query_spot_price(date=date, province=prov_filter, include_slots=include_slots)
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/spot-price",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=True,
            client_type=_detect_client_type(request),
        )


ANONYMOUS_STATIONS_MAX_OFFSET = 500


def _resolve_optional_public_actor(request: Request, apikey: Optional[str] = None) -> tuple[str, bool, bool]:
    """识别公开接口访问者身份（Cookie 登录态或可选 API Token），匿名回退为 IP。"""
    try:
        user = current_user(request)
        return f"user:{user['id']}", True, bool(user.get("is_admin"))
    except HTTPException:
        pass
    token = _extract_api_token(request, apikey)
    if token:
        actor = store.identify_token_actor(token)
        if actor:
            return f"tok:{actor['user_id']}", True, bool(actor.get("is_admin"))
    return f"ip:{client_ip(request)}", False, False


@router.get("/api/v1/meteo/stations")
def v1_meteo_stations(
    request: Request,
    q: Optional[str] = Query(default=None, max_length=60, description="场站名、城市或省份关键词，留空按装机容量排序返回"),
    keyword: Optional[str] = Query(default=None, max_length=60, description="q 别名"),
    type: Optional[str] = Query(default=None, description="筛选类型：wind（风电）或 solar（光伏）"),
    province: Optional[str] = Query(default=None, max_length=32, description="按省份筛选，如 河北、甘肃、江苏"),
    sort: str = Query(default="capacity", description="排序方式：capacity（装机容量）或 name"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=25000),
    apikey: Optional[str] = Query(default=None),
):
    """公开目录：检索全国 17,842 个风电与光伏新能源场站（返回 station_id、经纬度与装机容量）。"""
    client_key, authenticated, is_admin = _resolve_optional_public_actor(request, apikey)
    ok, limit_err, rate_headers = store.check_public_endpoint_rate_limit(
        client_key,
        "meteo-stations",
        authenticated=authenticated,
        is_admin=is_admin,
        user_agent=request.headers.get("user-agent") or "",
    )
    if not ok:
        return JSONResponse({"error": True, "reason": limit_err, "detail": limit_err}, status_code=429, headers=rate_headers)
    if not authenticated and offset > ANONYMOUS_STATIONS_MAX_OFFSET:
        msg = (
            f"匿名分页检索仅开放前 {ANONYMOUS_STATIONS_MAX_OFFSET} 条（offset <= {ANONYMOUS_STATIONS_MAX_OFFSET}）；"
            "如需获取全国全量新能源场站目录，请免费登录后使用「场站数据集下载」(/api/stations/dataset/download) 一键导出 CSV/GeoJSON，或携带个人 API Token 查询"
        )
        return JSONResponse({"error": True, "reason": msg, "detail": msg}, status_code=403, headers=rate_headers)
    cache_headers = (
        {"Cache-Control": "private, no-store"}
        if authenticated
        else {"Cache-Control": "public, max-age=300", "Vary": "Authorization, Cookie"}
    )
    return JSONResponse(
        search_energy_stations(
            q=_pick_str(q, keyword) or "",
            station_type=type,
            province=province or "",
            sort=sort,
            limit=limit,
            offset=offset,
        ),
        headers={**rate_headers, **cache_headers},
    )


@router.get("/api/v1/meteo/power-forecast")
async def v1_meteo_power_forecast(
    request: Request,
    station_id: Optional[str] = Query(default=None, max_length=80, description="场站 ID（如 zhangbei-wind）；留空则返回全国/区域新能源出力态势与爬坡预警"),
    model: str = Query(default="ifs", description="单站预测模型：ifs / aifs / gfs / grapes / all（四模型并行对比）"),
    hours: int = Query(default=24, ge=6, le=48, description="区域态势预测小时数 (6-48)"),
    region: Optional[str] = Query(default=None, max_length=24, description="区域态势筛选：西北/华北/东北/华东/华中/华南/西南"),
    apikey: Optional[str] = Query(default=None),
):
    """新能源风电/光伏功率预测开放接口：支持单站 14 天多模型功率预测，或全国 17,842 场站七大区域出力与爬坡预警。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    summary = f"power-forecast {station_id or region or 'nationwide'} · {model}"
    http_code = 500
    try:
        data, cache_hit, summary = await query_power_forecast(
            station_id=station_id,
            model=model,
            hours=hours,
            region=region,
        )
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/power-forecast",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/grid/dispatch")
async def v1_grid_dispatch(
    request: Request,
    hours: int = Query(default=48, ge=24, le=72, description="预报窗口小时数 (24–72)"),
    model: str = Query(default="ensemble", description="调度模型：ensemble（四模式动态最优融合）/ ifs / aifs / gfs / grapes"),
    region: Optional[str] = Query(default=None, max_length=24, description="按电网区域筛选：华北/东北/蒙西/西北/华东/华中/西南/南方"),
    apikey: Optional[str] = Query(default=None),
):
    """全国 8 大同步电网区 / 38 节点 / 70 通道 24–72h 动态消纳、弃风弃光与跨区拥堵开放接口。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    summary = f"grid-dispatch {model} {hours}h"
    http_code = 500
    try:
        data, cache_hit, summary = await query_grid_dispatch(hours=hours, model=model, region=region)
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/grid/dispatch",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/grid/watersheds")
async def v1_grid_watersheds(
    request: Request,
    basin: Optional[str] = Query(default=None, max_length=40, description="按流域名称或 ID 筛选，如 长江三峡、雅砻江、澜沧江"),
    model: str = Query(default="ifs", description="驱动气象模型：ifs / aifs / gfs / grapes"),
    compact: bool = Query(default=True, description="是否省略流域多边形边界以压缩体积"),
    apikey: Optional[str] = Query(default=None),
):
    """90m-DEM 18 大水电流域水文径流、72h 降雨+融雪洪峰预警与 20 座沿海核电基地可用容量接口。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    summary = f"watersheds {basin or 'all18'}"
    http_code = 500
    try:
        data, cache_hit, summary = await query_watershed_hydrology(basin=basin, model=model, compact=compact)
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/grid/watersheds",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/energy/spot-forecast")
async def v1_energy_spot_forecast(
    request: Request,
    province: Optional[str] = Query(default=None, max_length=32, description="按省份名或代码筛选（如 山东、江苏、SD、JS）；留空返回全国 29 省"),
    area_code: Optional[str] = Query(default=None, max_length=20, description="province 别名（12 位区域代码）"),
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="目标预测日期 YYYY-MM-DD，默认次日 (D+1)"),
    model: str = Query(default="ensemble", description="驱动模型：ensemble（推荐四模式融合）/ ifs / aifs / gfs / grapes"),
    power_mw: float = Query(default=10.0, gt=0.0, le=1000.0, description="储能测算装机功率 (MW)"),
    capacity_mwh: float = Query(default=20.0, gt=0.0, le=4000.0, description="储能测算额定容量 (MWh)"),
    round_trip_eff: float = Query(default=0.85, ge=0.5, le=0.98, description="储能往返效率"),
    degradation_cost: float = Query(default=50.0, ge=0.0, le=1000.0, description="循环度电折旧成本 (元/MWh)"),
    apikey: Optional[str] = Query(default=None),
):
    """29 省定量日前现货电价预测（元/MWh · P10/P50/P90 置信带）、四模式分歧度与明日储能实战充放电计划接口。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    prov_filter = _pick_str(province, area_code)
    summary = f"spot-forecast {model}" + (f" · {prov_filter}" if prov_filter else "")
    http_code = 500
    try:
        data, cache_hit, summary = await query_spot_price_forecast(
            province=prov_filter,
            date=date,
            model=model,
            power_mw=power_mw,
            capacity_mwh=capacity_mwh,
            round_trip_eff=round_trip_eff,
            degradation_cost=degradation_cost,
        )
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/energy/spot-forecast",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/energy/trading-briefing")
async def v1_energy_trading_briefing(
    request: Request,
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="目标交易日 YYYY-MM-DD，默认明日"),
    model: str = Query(default="ensemble", description="驱动模型：ensemble / ifs / aifs / gfs / grapes"),
    include_markdown: bool = Query(default=True, description="是否附带可直接推送/复制的 Markdown 正文"),
    apikey: Optional[str] = Query(default=None),
):
    """每日 08:00 电力现货盘前交易晨报开放接口（Top 5 套利省份、深谷/高价预警、四模式分歧与通道水核电动态）。"""
    key_info, err_msg, status, rate_headers = _verify_rest_token(request, apikey)
    if not key_info:
        return JSONResponse({"error": True, "reason": err_msg, "detail": err_msg}, status_code=status, headers=rate_headers)

    t0 = time.monotonic()
    cache_hit = False
    summary = f"trading-briefing {date or 'tomorrow'} · {model}"
    http_code = 500
    try:
        data, cache_hit, summary = await query_trading_briefing(model=model, date=date, include_markdown=include_markdown)
        http_code = 200
        return JSONResponse(data, headers={**rate_headers, "Cache-Control": "no-store", "X-Cache": "HIT" if cache_hit else "MISS"})
    except OpenApiError as err:
        http_code = err.status_code
        return JSONResponse({"error": True, "reason": err.message, "detail": err.message}, status_code=err.status_code, headers=rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/energy/trading-briefing",
            params_summary=summary,
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=cache_hit,
            client_type=_detect_client_type(request),
        )


# ── 3b. 东亚气象瓦片 API（ECMWF 9km / GRAPES / IFS25 / AIFS / 葵花-9 卫星） ──────

_TILE_CORS_HEADERS: dict[str, str] = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, X-API-Key",
    "Access-Control-Expose-Headers": (
        "X-Tile-Model, X-Tile-Layer, X-Tile-Run, X-Tile-Valid, X-Tile-Mode, "
        "X-Grid-Model, X-Grid-Layer, X-Grid-Run, X-Grid-Valid, X-Grid-CRS, X-Grid-Order, "
        "X-Grid-Width, X-Grid-Height, X-Grid-BBox, X-Grid-Step, X-Grid-Stride, "
        "X-Grid-Variables, X-Grid-DType, "
        "X-Data-Encoding, X-Data-Min, X-Data-Max, X-Data-Unit, X-Cache-Status"
    ),
    "X-Content-Type-Options": "nosniff",
}


def _tile_error_response(err: TileApiError, extra_headers: dict[str, str] | None = None) -> JSONResponse:
    headers = {**_TILE_CORS_HEADERS, **(extra_headers or {})}
    if err.retry_after:
        headers["Retry-After"] = str(err.retry_after)
    return JSONResponse(
        {"error": True, "reason": err.message, "detail": err.message},
        status_code=err.status_code,
        headers=headers,
    )


def _check_playground_tile_quota(request: Request) -> None:
    logged_in = False
    is_admin = False
    client_key = f"ip:{client_ip(request)}"
    try:
        user = current_user(request)
        logged_in = True
        is_admin = bool(user.get("is_admin"))
        client_key = f"user:{user['id']}"
    except HTTPException:
        pass
    ok, limit_err = store.check_playground_tile_rate_limit(
        client_key,
        logged_in=logged_in,
        is_admin=is_admin,
    )
    if not ok:
        raise HTTPException(status_code=429, detail=limit_err)


def _verify_tile_request_token(request: Request, apikey: Optional[str] = None, *, consume: bool = True):
    token = _extract_api_token(request, apikey)
    return store.verify_and_consume_tile_token(
        token,
        consume=consume,
        origin=request.headers.get("origin"),
        referer=request.headers.get("referer"),
    )


@router.get("/api/v1/meteo/tiles/catalog")
def v1_meteo_tiles_catalog(
    request: Request,
    apikey: Optional[str] = Query(default=None),
):
    """返回东亚气象瓦片能力清单、数据源实时状态、图层图例与标准 XYZ URL 模板。"""
    key_info, err_msg, status, rate_headers = _verify_tile_request_token(request, apikey, consume=True)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    t0 = time.monotonic()
    payload = build_tiles_catalog(_public_origin(request))
    store.record_usage(
        api_key_id=key_info["id"],
        user_id=key_info["user_id"],
        key_name=key_info["name"],
        endpoint="/api/v1/meteo/tiles/catalog",
        params_summary="tiles catalog",
        status_code=200,
        latency_ms=int((time.monotonic() - t0) * 1000),
        cache_hit=True,
        client_type=_detect_client_type(request),
    )
    return JSONResponse(
        payload,
        headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
    )


@router.get("/api/v1/meteo/tiles/meta")
def v1_meteo_tiles_meta(
    request: Request,
    model: str = Query(default="auto", description="数据源：auto / ifs01 / grapes / ifs025 / aifs / himawari9"),
    layer: str = Query(default="temperature", description="气象图层 ID"),
    apikey: Optional[str] = Query(default=None),
):
    """单次查询指定数据源与图层的最新起报批次、可用时间轴、瓦片模板与图例色带。"""
    key_info, err_msg, status, rate_headers = _verify_tile_request_token(request, apikey, consume=True)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    t0 = time.monotonic()
    http_code = 500
    try:
        payload = build_tiles_meta(_public_origin(request), model=model, layer=layer)
        http_code = 200
        return JSONResponse(
            payload,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    except TileApiError as err:
        http_code = err.status_code
        return _tile_error_response(err, rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/tiles/meta",
            params_summary=f"tile-meta {model}/{layer}",
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=True,
            client_type=_detect_client_type(request),
        )


@router.get("/api/v1/meteo/tiles/legend/{layer}")
def v1_meteo_tiles_legend(
    request: Request,
    layer: str,
    apikey: Optional[str] = Query(default=None),
):
    """返回指定图层的色带节点、物理量程与 mode=data 数值瓦片解码公式。"""
    key_info, err_msg, status, rate_headers = _verify_tile_request_token(request, apikey, consume=True)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    t0 = time.monotonic()
    http_code = 500
    try:
        payload = build_legend_payload(layer)
        http_code = 200
        return JSONResponse(
            payload,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    except TileApiError as err:
        http_code = err.status_code
        return _tile_error_response(err, rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/tiles/legend",
            params_summary=f"tile-legend {layer}",
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=True,
            client_type=_detect_client_type(request),
        )


@router.get("/api/open-api/playground/tile-catalog", include_in_schema=False)
def playground_tiles_catalog(request: Request):
    """开放平台示例中心专用瓦片目录接口（免登录，受防刷限流保护）。"""
    _check_playground_tile_quota(request)
    payload = build_tiles_catalog(_public_origin(request))
    return JSONResponse(
        payload,
        headers={**_TILE_CORS_HEADERS, "Cache-Control": "public, max-age=30"},
    )


@router.get("/api/open-api/playground/tile-meta", include_in_schema=False)
def playground_tiles_meta(
    request: Request,
    model: str = Query(default="auto"),
    layer: str = Query(default="temperature"),
):
    """开放平台示例中心专用时间轴元数据接口（免登录，受防刷限流保护）。"""
    _check_playground_tile_quota(request)
    try:
        payload = build_tiles_meta(_public_origin(request), model=model, layer=layer)
    except TileApiError as err:
        return _tile_error_response(err)
    return JSONResponse(
        payload,
        headers={**_TILE_CORS_HEADERS, "Cache-Control": "public, max-age=30"},
    )


@router.get("/api/open-api/playground/tile-legend/{layer}", include_in_schema=False)
def playground_tiles_legend(request: Request, layer: str):
    """开放平台示例中心专用色带图例接口（免登录，受防刷限流保护）。"""
    _check_playground_tile_quota(request)
    try:
        payload = build_legend_payload(layer)
    except TileApiError as err:
        return _tile_error_response(err)
    return JSONResponse(
        payload,
        headers={**_TILE_CORS_HEADERS, "Cache-Control": "public, max-age=300"},
    )


_TILE_URI_TARGET_RE = re.compile(r"^/api/v1/meteo/tiles/([^/?#]+)/([^/?#]+)/")


def _extract_tile_target_from_uri(orig_uri: str) -> str:
    m = _TILE_URI_TARGET_RE.match((orig_uri or "").strip())
    if not m:
        return "east_asia/tiles"
    model = m.group(1).strip().lower()[:32]
    layer = m.group(2).strip().lower()[:32]
    return f"{model}/{layer}" if model and layer else "east_asia/tiles"


@router.get("/api/_internal/tiles-auth", include_in_schema=False)
def internal_tiles_auth(
    request: Request,
    apikey: Optional[str] = Query(default=None),
):
    """仅供本机 Nginx auth_request 子请求调用的高速瓦片鉴权与限流入口。"""
    orig_uri = request.headers.get("x-original-uri") or ""
    eff_apikey = apikey
    if not eff_apikey and "?" in orig_uri:
        from urllib.parse import parse_qs

        qs = parse_qs(orig_uri.split("?", 1)[1], keep_blank_values=False)
        if qs.get("apikey"):
            eff_apikey = qs["apikey"][0]
    key_info, err_msg, status, rate_headers = _verify_tile_request_token(request, eff_apikey, consume=True)
    if not key_info:
        # Nginx auth_request 仅识别 2xx/401/403（其余状态码会被转成 500）；
        # 限流 429 时对 Nginx 子请求返回 403 并携带 X-Tile-Auth-Error: ratelimit，
        # 域名白名单拒绝时返回 403 并携带 X-Tile-Auth-Error: referer，由 Nginx @tiles_auth_403 精准区分。
        out_status = 403 if (status == 429 and request.headers.get("x-nginx-auth-request") == "1") else status
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=out_status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    tile_target = _extract_tile_target_from_uri(orig_uri)
    store.record_tile_usage_batched(
        api_key_id=key_info["id"],
        user_id=key_info["user_id"],
        key_name=key_info["name"],
        summary=tile_target,
        tile_target=tile_target,
        client_type="tile",
    )
    return Response(status_code=204, headers={**rate_headers, "Cache-Control": "no-store"})


@router.get("/api/v1/meteo/tiles/{model}/{layer}/{run}/{ts}/{z}/{x}/{y}.{ext}")
async def v1_meteo_tile(
    request: Request,
    model: str,
    layer: str,
    run: str,
    ts: str,
    z: int,
    x: int,
    y: int,
    ext: str,
    mode: str = Query(default="visual", pattern="^(visual|data)$"),
    apikey: Optional[str] = Query(default=None),
):
    """标准东亚气象 XYZ 瓦片接口（EPSG:3857，支持 WebP/PNG 及 visual/data 双模）。"""
    # 经 Nginx auth_request 放行后的缓存回源带 X-QC-Tile-Prechecked=1（外网请求头由 Nginx 公共段强制清除），
    # 后端仍做零开销内存复核（consume=False）确保绝对无法绕过鉴权且不重复扣减 3,600 RPM。
    prechecked = request.headers.get("x-qc-tile-prechecked") == "1"
    key_info, err_msg, status, rate_headers = _verify_tile_request_token(request, apikey, consume=not prechecked)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )

    if not prechecked:
        tile_target = f"{model.strip().lower()[:32]}/{layer.strip().lower()[:32]}"
        store.record_tile_usage_batched(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            summary=tile_target,
            tile_target=tile_target,
            client_type="tile",
        )

    try:
        result = await asyncio.to_thread(
            render_tile,
            model=model,
            layer=layer,
            run=run,
            ts=ts,
            z=z,
            x=x,
            y=y,
            ext=ext,
            mode=mode,
        )
    except TileApiError as err:
        return _tile_error_response(err, rate_headers)

    if result is None:
        return Response(
            status_code=204,
            headers={
                **_TILE_CORS_HEADERS,
                **rate_headers,
                "Cache-Control": "private, max-age=21600, immutable",
            },
        )

    cache_ctrl = "private, max-age=21600, immutable" if result.pinned else "private, max-age=60"
    return Response(
        content=result.body,
        media_type=result.content_type,
        headers={
            **_TILE_CORS_HEADERS,
            **rate_headers,
            **result.headers,
            "Cache-Control": cache_ctrl,
        },
    )


@router.get("/api/open-api/playground/tiles/{model}/{layer}/{run}/{ts}/{z}/{x}/{y}.{ext}")
async def playground_meteo_tile(
    request: Request,
    model: str,
    layer: str,
    run: str,
    ts: str,
    z: int,
    x: int,
    y: int,
    ext: str,
):
    """开放平台文档与示例中心专用免登录瓦片体验接口（仅限 visual 模式，受防刷限流保护）。"""
    _check_playground_tile_quota(request)
    try:
        result = await asyncio.to_thread(
            render_tile,
            model=model,
            layer=layer,
            run=run,
            ts=ts,
            z=z,
            x=x,
            y=y,
            ext=ext,
            mode="visual",
        )
    except TileApiError as err:
        return _tile_error_response(err)

    if result is None:
        return Response(
            status_code=204,
            headers={**_TILE_CORS_HEADERS, "Cache-Control": "public, max-age=21600, immutable"},
        )

    cache_ctrl = "public, max-age=21600, immutable" if result.pinned else "public, max-age=60"
    return Response(
        content=result.body,
        media_type=result.content_type,
        headers={
            **_TILE_CORS_HEADERS,
            **result.headers,
            "Cache-Control": cache_ctrl,
        },
    )


# ── 3c. 东亚原始气象格点 API（EPSG:4326：PNG 数值图 / Binary / GeoTIFF / JSON） ──

_GRID_URI_TARGET_RE = re.compile(r"^/api/v1/meteo/grid/([^/?#]+)/([^/?#]+)/")


def _extract_grid_target_from_uri(orig_uri: str) -> str:
    m = _GRID_URI_TARGET_RE.match((orig_uri or "").strip())
    if not m:
        return "east_asia/grid"
    model = m.group(1).strip().lower()[:32]
    layer = m.group(2).strip().lower()[:32]
    return f"{model}/{layer}" if model and layer else "east_asia/grid"


def _verify_grid_request_token(
    request: Request,
    apikey: Optional[str] = None,
    *,
    has_bbox: bool = False,
    consume: bool = True,
):
    token = _extract_api_token(request, apikey)
    return store.verify_and_consume_grid_token(
        token,
        has_bbox=has_bbox,
        consume=consume,
        origin=request.headers.get("origin"),
        referer=request.headers.get("referer"),
    )


@router.get("/api/v1/meteo/grid/catalog")
def v1_meteo_grid_catalog(
    request: Request,
    apikey: Optional[str] = Query(default=None),
):
    """返回东亚原始气象格点 API 能力清单、各模型原生网格规格与导出格式模板。"""
    key_info, err_msg, status, rate_headers = _verify_grid_request_token(request, apikey, has_bbox=False, consume=True)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    t0 = time.monotonic()
    payload = build_grid_catalog(_public_origin(request))
    store.record_usage(
        api_key_id=key_info["id"],
        user_id=key_info["user_id"],
        key_name=key_info["name"],
        endpoint="/api/v1/meteo/grid/catalog",
        params_summary="grid catalog",
        status_code=200,
        latency_ms=int((time.monotonic() - t0) * 1000),
        cache_hit=True,
        client_type=_detect_client_type(request),
    )
    return JSONResponse(
        payload,
        headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
    )


@router.get("/api/v1/meteo/grid/meta")
def v1_meteo_grid_meta(
    request: Request,
    model: str = Query(default="auto", description="数据源：auto / ifs01 / grapes / ifs025 / aifs / nowcast"),
    layer: str = Query(default="temperature", description="气象要素 ID"),
    apikey: Optional[str] = Query(default=None),
):
    """查询指定数据源与气象要素的最新起报批次、可用时间轴、EPSG:4326 网格规格与导出模板。"""
    key_info, err_msg, status, rate_headers = _verify_grid_request_token(request, apikey, has_bbox=False, consume=True)
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    t0 = time.monotonic()
    http_code = 500
    try:
        payload = build_grid_meta(_public_origin(request), model=model, layer=layer)
        http_code = 200
        return JSONResponse(
            payload,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    except TileApiError as err:
        http_code = err.status_code
        return _tile_error_response(err, rate_headers)
    finally:
        store.record_usage(
            api_key_id=key_info["id"],
            user_id=key_info["user_id"],
            key_name=key_info["name"],
            endpoint="/api/v1/meteo/grid/meta",
            params_summary=f"grid-meta {model}/{layer}",
            status_code=http_code,
            latency_ms=int((time.monotonic() - t0) * 1000),
            cache_hit=True,
            client_type=_detect_client_type(request),
        )


@router.get("/api/_internal/grid-auth", include_in_schema=False)
def internal_grid_auth(
    request: Request,
    apikey: Optional[str] = Query(default=None),
):
    """仅供本机 Nginx auth_request 子请求调用的高速原始格点鉴权与限流入口。"""
    orig_uri = request.headers.get("x-original-uri") or ""
    eff_apikey = apikey
    has_bbox = False
    if "?" in orig_uri:
        from urllib.parse import parse_qs

        qs = parse_qs(orig_uri.split("?", 1)[1], keep_blank_values=False)
        if not eff_apikey and qs.get("apikey"):
            eff_apikey = qs["apikey"][0]
        has_bbox = bool(qs.get("bbox"))
    key_info, err_msg, status, rate_headers = _verify_grid_request_token(
        request,
        eff_apikey,
        has_bbox=has_bbox,
        consume=True,
    )
    if not key_info:
        out_status = 403 if (status == 429 and request.headers.get("x-nginx-auth-request") == "1") else status
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=out_status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )
    grid_target = _extract_grid_target_from_uri(orig_uri)
    store.record_usage(
        api_key_id=key_info["id"],
        user_id=key_info["user_id"],
        key_name=key_info["name"],
        endpoint="/api/v1/meteo/grid",
        params_summary=f"{grid_target}{' (bbox)' if has_bbox else ''}",
        status_code=200,
        latency_ms=0,
        cache_hit=not has_bbox,
        client_type=_detect_client_type(request),
    )
    return Response(status_code=204, headers={**rate_headers, "Cache-Control": "no-store"})


@router.get("/api/v1/meteo/grid/{model}/{layer}/{run}/{ts}.{ext}")
async def v1_meteo_grid(
    request: Request,
    model: str,
    layer: str,
    run: str,
    ts: str,
    ext: str,
    bbox: Optional[str] = Query(default=None, description="可选区域裁剪：west,south,east,north（EPSG:4326）"),
    stride: Optional[int] = Query(default=None, ge=1, le=8, description="可选抽稀步长 1..8（1=原分辨率）"),
    dtype: str = Query(default="float32", pattern="^(float32|float16)$", description="仅 .bin 有效：float32 或 float16"),
    apikey: Optional[str] = Query(default=None),
):
    """东亚 EPSG:4326 原始气象格点导出接口（支持无损数据 PNG、gzip 二进制、标准 GeoTIFF 与小区域 JSON）。"""
    has_bbox = bool((bbox or "").strip())
    prechecked = request.headers.get("x-qc-tile-prechecked") == "1"
    key_info, err_msg, status, rate_headers = _verify_grid_request_token(
        request,
        apikey,
        has_bbox=has_bbox,
        consume=not prechecked,
    )
    if not key_info:
        return JSONResponse(
            {"error": True, "reason": err_msg, "detail": err_msg},
            status_code=status,
            headers={**_TILE_CORS_HEADERS, **rate_headers, "Cache-Control": "no-store"},
        )

    t0 = time.monotonic()
    http_code = 500
    accept_gzip = "gzip" in (request.headers.get("accept-encoding") or "").lower()
    try:
        result = await asyncio.to_thread(
            export_grid,
            model=model,
            layer=layer,
            run=run,
            ts=ts,
            fmt=ext,
            bbox=bbox,
            stride=stride,
            dtype=dtype,
            accept_gzip=accept_gzip,
        )
        http_code = 200
    except TileApiError as err:
        http_code = err.status_code
        return _tile_error_response(err, rate_headers)
    finally:
        if not prechecked:
            summary = f"{model.strip().lower()[:32]}/{layer.strip().lower()[:32]}.{ext.strip().lower()[:8]}"
            if has_bbox:
                summary += " (bbox)"
            store.record_usage(
                api_key_id=key_info["id"],
                user_id=key_info["user_id"],
                key_name=key_info["name"],
                endpoint="/api/v1/meteo/grid",
                params_summary=summary,
                status_code=http_code,
                latency_ms=int((time.monotonic() - t0) * 1000),
                cache_hit=False,
                client_type=_detect_client_type(request),
            )

    cache_ctrl = "private, max-age=21600, immutable" if result.pinned else "private, max-age=60"
    return Response(
        content=result.body,
        media_type=result.content_type,
        headers={
            **_TILE_CORS_HEADERS,
            **rate_headers,
            **result.headers,
            "Cache-Control": cache_ctrl,
        },
    )


# ── 4. Agent-Native CLI 与 SKILL.md 分发 ─────────────────────────────────────────

@router.get("/api/v1/cli/install.sh")
def cli_install_script(request: Request):
    return PlainTextResponse(render_install_sh(_public_origin(request)), media_type="text/x-shellscript; charset=utf-8")


@router.get("/api/v1/cli/qc-meteo")
def cli_binary_script(request: Request):
    return PlainTextResponse(
        render_cli_script(_public_origin(request)),
        media_type="text/x-python; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="qc-meteo"'},
    )


@router.get("/api/v1/cli/SKILL.md")
def cli_skill_markdown(request: Request):
    return PlainTextResponse(
        render_skill_md(_public_origin(request)),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="SKILL.md"'},
    )


# ── 5. Remote MCP Server（同时挂在 /api/mcp 与 /mcp，确保穿过 Nginx /api/ 代理） ───

GLAMA_CONNECTOR_CLAIM = {
    "$schema": "https://glama.ai/mcp/schemas/connector.json",
    "claim": "glama_claim_ys17JHnFIFp47TG5NL9WsTNlCIAXZf-k",
}


@router.get("/api/mcp/.well-known/glama.json")
@router.get("/mcp/.well-known/glama.json")
def mcp_glama_claim():
    return JSONResponse(GLAMA_CONNECTOR_CLAIM, headers={"Cache-Control": "public, max-age=300"})


@router.get("/api/mcp")
@router.get("/mcp")
def mcp_get_not_allowed(request: Request):
    # 按 MCP Streamable HTTP (2025-03-26) 规范，无状态服务不提供 GET SSE 流时必须返回 405，
    # 否则客户端会把 200 立即断流当成 SSE 异常断开并触发无限重连风暴。
    return JSONResponse(
        {
            "error": "Method Not Allowed: this stateless Streamable HTTP MCP endpoint does not offer a GET SSE stream; send JSON-RPC 2.0 requests via POST.",
            "server": SERVER_INFO,
            "transport": "streamable-http",
            "endpoint": f"{_public_origin(request)}/api/mcp",
            "auth": "Authorization: Bearer <YOUR_API_KEY>",
            "tools": [t["name"] for t in TOOLS],
        },
        status_code=405,
        headers={"Allow": "POST", "Cache-Control": "no-store"},
    )


@router.post("/api/mcp")
@router.post("/mcp")
async def mcp_post_endpoint(request: Request):
    return await handle_mcp_post(request)
