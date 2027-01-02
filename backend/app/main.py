import asyncio
import logging
import shutil
import sqlite3
import httpx
from contextlib import asynccontextmanager
from .forecast_cache import read_public_status, cached_field, cached_response, STOP
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from .catalog import MODEL_CATALOG, VARIABLE_CATALOG
from .config import get_settings
from .basemap_service import ensure_china_street_map, ensure_world_imagery
from .net_security import BoundedWindowLimiter
from .runtime import TaskSupervisor, configure_logging, normalized_role, start_web_tasks, start_worker_tasks
from .schemas import BoundaryCollection, FieldManifest, ModelSummary
from .satellite_service import latest_himawari, local_image_bounds, station_image
from .spatial_provider import SpatialDataError
from .weather_service import WeatherDataError, get_weather_grid, get_weather_particles
from .site_forecast import (
    SiteCreate,
    _station,
    close_site_http_client,
    create_station,
    forecast as site_forecast,
    list_station_points,
    list_station_points_compact,
    list_stations,
    power_outlook,
    satellite_radiation,
)
from .http_cache import precompressed_json_response
from .open_api import store as open_api_store
from .open_api.service import close_http_client
from .grid.annual import annual_references_stamp, with_annual_references
from .grid.forecast import grid_dispatch_forecast
from .vpp import auth as vpp_auth
from .vpp import store as vpp_store


configure_logging()
log = logging.getLogger("app.main")
settings = get_settings()
_supervisor = TaskSupervisor(stop_event=STOP)
_SITE_CREATE_LIMITER = BoundedWindowLimiter(max_keys=4096)


@asynccontextmanager
async def lifespan(app):
    configure_logging()
    STOP.clear()
    role = normalized_role(get_settings().role)
    log.info("晴川气象服务启动 (role=%s)", role)
    if role in ("all", "web"):
        start_web_tasks(_supervisor)
    if role in ("all", "worker"):
        start_worker_tasks(_supervisor)
    yield
    STOP.set()
    await _supervisor.stop(timeout=8.0)
    await close_http_client()
    await close_site_http_client()
    log.info("晴川气象服务已安全退出 (role=%s)", role)


app = FastAPI(
    title=settings.app_name,
    version="1.2.0",
    lifespan=lifespan,
    openapi_url="/api/openapi.json",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _check_readiness() -> tuple[int, dict[str, Any]]:
    role = normalized_role(get_settings().role)
    db_ok = True
    db_error: str | None = None
    try:
        vpp_db = vpp_store.ROOT / "vpp.sqlite"
        if vpp_db.exists():
            conn = sqlite3.connect(f"{vpp_db.resolve().as_uri()}?mode=ro", uri=True, timeout=3)
            try:
                conn.execute("PRAGMA busy_timeout=3000")
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
    except Exception as exc:
        db_ok = False
        db_error = f"{type(exc).__name__}: {exc}"

    disk_target = settings.data_dir if settings.data_dir.exists() else Path("/")
    disk_free_gb: float | None = None
    disk_ok = True
    try:
        du = shutil.disk_usage(disk_target)
        disk_free_gb = round(du.free / (1024**3), 2)
        disk_ok = du.free >= 200 * 1024 * 1024
    except OSError:
        disk_ok = True

    tasks = _supervisor.snapshot()
    degraded = (not disk_ok) or any(t.get("status") in ("restarting", "failed") for t in tasks.values())
    status = "error" if not db_ok else ("degraded" if degraded else "ok")
    payload: dict[str, Any] = {
        "status": status,
        "service": "meteo-api",
        "role": role,
        "db_ok": db_ok,
        "disk_ok": disk_ok,
        "disk_free_gb": disk_free_gb,
        "tasks": {name: info.get("status") for name, info in tasks.items()},
    }
    if db_error:
        payload["db_error"] = db_error
    return (200 if db_ok else 503), payload


@app.get("/api/health/live")
def health_live() -> dict[str, str]:
    return {"status": "ok", "service": "meteo-api", "role": normalized_role(get_settings().role)}


@app.get("/api/health")
def health():
    code, payload = _check_readiness()
    return JSONResponse(payload, status_code=code, headers={"Cache-Control": "no-store"})


@app.get("/api/v1/openapi.json", include_in_schema=False)
@app.get("/api/v1/meteo/openapi.json", include_in_schema=False)
def openapi_alias():
    """兼容开发者与 Dify/Coze/Apifox 导入常用的 OpenAPI 路径别名。"""
    from fastapi.responses import JSONResponse

    return JSONResponse(app.openapi(), headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/version")
def version():
    """返回当前运行代码对应的 git 提交，用于核对线上部署版本。"""
    from fastapi.responses import JSONResponse
    from .build_info import build_info
    return JSONResponse(build_info(), headers={"Cache-Control": "no-store", "CDN-Cache-Control": "no-store"})


@app.get("/api/basemap/world-imagery")
async def world_imagery_basemap():
    """服务端缓存 Esri 全球影像，浏览器后续直接命中本地响应。"""
    from fastapi.responses import FileResponse

    try:
        path, state = await ensure_world_imagery()
        return FileResponse(
            path,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "public, max-age=604800, stale-while-revalidate=86400",
                "Content-Encoding": "identity",
                "X-Basemap-Cache": state,
            },
        )
    except (httpx.HTTPError, OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail=f"Esri 底图加载失败：{error}") from error


@app.get("/api/basemap/china-street")
async def china_street_basemap():
    """服务端缓存与态势地图投影一致的 Esri 中国浅色底图。"""
    from fastapi.responses import FileResponse

    try:
        path, state = await ensure_china_street_map()
        return FileResponse(
            path,
            media_type="image/png",
            headers={
                "Cache-Control": "public, max-age=604800, stale-while-revalidate=86400",
                "Content-Encoding": "identity",
                "X-Basemap-Cache": state,
                "X-Basemap-Attribution": "Esri, HERE, Garmin, (c) OpenStreetMap contributors",
            },
        )
    except (httpx.HTTPError, OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail=f"Esri 中国底图加载失败：{error}") from error


@app.get("/api/models", response_model=list[ModelSummary])
def models() -> list[dict[str, str]]:
    return MODEL_CATALOG


@app.get("/api/variables")
def variables() -> list[dict[str, str]]:
    return VARIABLE_CATALOG


@app.get("/api/site-stations")
def site_stations(
    keyword: str = Query(default="", max_length=80),
    type: Optional[str] = Query(default=None, pattern="^(wind|solar)$"),
    province: str = Query(default="", max_length=32),
    sort: str = Query(default="capacity", pattern="^(capacity|name)$"),
    limit: int = Query(default=60, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    """EnerSight 风格的公开站点目录，站点预测不需要登录。"""
    from fastapi.responses import JSONResponse
    return JSONResponse(
        list_stations(keyword=keyword, type_=type, province=province, sort=sort, limit=limit, offset=offset),
        headers={
            "Cache-Control": "public, max-age=60, s-maxage=300, stale-while-revalidate=60",
            "CDN-Cache-Control": "max-age=300, stale-while-revalidate=60",
        },
    )


@app.get("/api/power-outlook/stations")
def power_outlook_stations(
    request: Request,
    format: str = Query(default="full", pattern="^(full|compact)$"),
):
    """返回全量新能源站点轻量坐标，前端只做密度聚合，不触发逐站预测。"""
    from .site_forecast import _maybe_refresh_synced_catalog
    from .stations import store as stations_store

    _maybe_refresh_synced_catalog()
    payload = list_station_points_compact() if format == "compact" else list_station_points()
    return precompressed_json_response(
        request,
        ("power_outlook_stations", format, stations_store.catalog_stamp(), payload.get("station_count"), id(payload)),
        payload,
        headers={
            "Cache-Control": "public, max-age=300, s-maxage=1800, stale-while-revalidate=600",
            "CDN-Cache-Control": "max-age=1800, stale-while-revalidate=600",
        },
    )


@app.post("/api/site-stations")
def create_site_station(payload: SiteCreate, user=Depends(vpp_auth.current_user)) -> dict[str, object]:
    """新增自定义场站，需登录并限流，数据保存在服务端 data 目录。"""
    allowed, _, retry_after = _SITE_CREATE_LIMITER.check_and_record(f"user:{user['id']}", 3600, 10)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="每小时最多新增 10 个自定义场站，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        return create_station(payload)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _guard_internal_site_endpoint(request: Request, endpoint: str) -> tuple[bool, dict[str, str]]:
    """对内部场站预测/卫星辐射接口做轻量 IP 防刷保护；登录态或携带有效 API Token 享有更高配额。"""
    authenticated = False
    client_key = f"ip:{vpp_auth.client_ip(request)}"
    try:
        user = vpp_auth.current_user(request)
        authenticated = True
        client_key = f"user:{user['id']}"
    except HTTPException:
        auth = request.headers.get("authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else (
            request.headers.get("x-api-key") or request.query_params.get("apikey") or ""
        ).strip()
        if token:
            key_info, err_msg, status, tok_headers = open_api_store.verify_and_consume_token(token)
            if key_info:
                authenticated = True
                client_key = f"tok:{key_info['user_id']}"
            elif status == 429:
                raise HTTPException(status_code=429, detail=err_msg, headers=tok_headers)

    ok, err_msg, rate_headers = open_api_store.check_internal_site_rate_limit(
        client_key,
        endpoint,
        authenticated=authenticated,
        user_agent=request.headers.get("user-agent") or "",
    )
    if not ok:
        raise HTTPException(status_code=429, detail=err_msg, headers=rate_headers)
    return authenticated, rate_headers


@app.get("/api/site-forecast")
async def site_forecast_data(request: Request, station_id: str = "zhangbei-wind", model: str = "gfs") -> dict[str, object]:
    authenticated, rate_headers = _guard_internal_site_endpoint(request, "site-forecast")
    cache_headers = (
        {"Cache-Control": "private, no-store"}
        if authenticated
        else {
            "Cache-Control": "public, max-age=0, s-maxage=30, stale-while-revalidate=60",
            "CDN-Cache-Control": "max-age=30, stale-while-revalidate=60",
            "Vary": "Authorization, Cookie",
        }
    )
    try:
        return JSONResponse(
            await site_forecast(station_id, model, include_satellite=False),
            headers={**rate_headers, **cache_headers},
        )
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/site-forecast/trading")
async def site_forecast_trading_data(
    request: Request,
    station_id: str = "zhangbei-wind",
    date: str = Query(default="", pattern=r"^$|^\d{4}-\d{2}-\d{2}$"),
) -> Response:
    """单站四模型融合功率预测 + 本省现货电价联动收益测算。"""
    authenticated, rate_headers = _guard_internal_site_endpoint(request, "site-forecast-trading")
    cache_headers = (
        {"Cache-Control": "private, no-store"}
        if authenticated
        else {
            "Cache-Control": "public, max-age=0, s-maxage=60, stale-while-revalidate=120",
            "CDN-Cache-Control": "max-age=60, stale-while-revalidate=120",
            "Vary": "Authorization, Cookie",
        }
    )
    from . import site_trading

    try:
        raw = await site_trading.station_trading_view(station_id, target_date=date)
        payload = {k: v for k, v in raw.items() if not k.startswith("_internal_")}
        return JSONResponse(payload, headers={**rate_headers, **cache_headers})
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/site-forecast/export-96")
async def site_forecast_export_96_csv(
    request: Request,
    station_id: str = "zhangbei-wind",
    date: str = Query(default="", pattern=r"^$|^\d{4}-\d{2}-\d{2}$"),
) -> Response:
    """导出单站标准 96 点（15 分钟）四模型融合与本省现货电价申报参考 CSV。"""
    _, rate_headers = _guard_internal_site_endpoint(request, "site-forecast-export")
    from . import site_trading

    try:
        filename, csv_text = await site_trading.export_station_96_csv(station_id, target_date=date)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            **rate_headers,
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get("/api/site-satellite")
async def site_satellite_data(request: Request, station_id: str = "ningxia-solar") -> dict[str, object]:
    authenticated, rate_headers = _guard_internal_site_endpoint(request, "site-satellite")
    cache_headers = (
        {"Cache-Control": "private, no-store"}
        if authenticated
        else {
            "Cache-Control": "public, max-age=0, s-maxage=300, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=300, stale-while-revalidate=300",
            "Vary": "Authorization, Cookie",
        }
    )
    try:
        return JSONResponse(
            await satellite_radiation(station_id),
            headers={**rate_headers, **cache_headers},
        )
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/power-outlook")
async def power_outlook_data(
    request: Request,
    hours: int = Query(default=24, ge=6, le=48),
    limit: int = Query(default=12, ge=1, le=24),
):
    """新能源态势：聚合全量站点的多模型区域功率区间和爬坡预警。"""
    try:
        payload = await power_outlook(hours=hours, limit=limit)
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return precompressed_json_response(
        request,
        ("power_outlook", hours, limit, payload.get("generated_at"), payload.get("station_count")),
        payload,
        headers={
            "Cache-Control": "public, max-age=60, s-maxage=300, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=300, stale-while-revalidate=300",
        },
    )


@app.get("/api/grid/dispatch")
async def grid_dispatch_data(
    request: Request,
    hours: int = Query(default=72, ge=24, le=72),
    model: str = Query(default="ifs", pattern="^(ensemble|ifs|gfs|aifs|grapes)$"),
):
    """全国 8 区、38 节点、72 通道的 24 至 72 小时消纳与潮流推演，支持单模型和多模型融合。"""
    try:
        payload = await grid_dispatch_forecast(hours=hours, model=model)
        meta = payload.get("ensemble_meta") or {}
        cache_key = (
            "grid_dispatch",
            hours,
            model,
            payload.get("model"),
            payload.get("generated_at"),
            payload.get("engine_version"),
            payload.get("limit_version"),
            payload.get("catalog_version"),
            tuple(sorted((meta.get("source_times") or {}).items())),
            tuple(sorted((meta.get("weights") or {}).items())),
            annual_references_stamp(settings.data_dir),
        )
        return precompressed_json_response(
            request,
            cache_key,
            lambda: with_annual_references(payload, settings.data_dir),
            headers={
                "Cache-Control": "public, max-age=60, s-maxage=300, stale-while-revalidate=300",
                "CDN-Cache-Control": "max-age=300, stale-while-revalidate=300",
            },
        )
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=f"全国动态消纳调度预报暂不可用：{error}") from error


@app.get("/api/grid/verification")
async def grid_verification_data(
    request: Request,
    days: int = Query(default=30, ge=7, le=180),
    model: str = Query(default="all", pattern="^(all|ensemble|ifs|gfs|aifs|grapes)$"),
    engine_version: str = Query(default="all", pattern=r"^[A-Za-z0-9_.-]{1,64}$"),
):
    """按交易日前一天 08:00 前的有效归档复盘。current 只看当前引擎，all 保留跨版本回顾。"""
    from .grid.forecast import _ENGINE_VERSION
    from .grid.verification import db_stamp as verif_db_stamp, get_verification_dashboard

    version = {"all": None, "current": _ENGINE_VERSION}.get(engine_version, engine_version)
    payload = await asyncio.to_thread(get_verification_dashboard, days=days, model=model, engine_version=version)
    cache_key = (
        "grid_verification",
        days,
        model,
        version or "__all__",
        verif_db_stamp(),
        payload.get("generated_at"),
    )
    return precompressed_json_response(
        request,
        cache_key,
        payload,
        headers={
            "Cache-Control": "public, max-age=60, s-maxage=120, stale-while-revalidate=120",
            "CDN-Cache-Control": "max-age=120, stale-while-revalidate=120",
        },
    )


@app.get("/api/grid/briefing")
async def grid_trading_briefing(
    request: Request,
    model: str = Query(default="ensemble", pattern="^(ensemble|ifs|gfs|aifs|grapes)$"),
    date: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """每日 08:00 电力现货盘前交易晨报（含结构化指标与一键复制 Markdown）。"""
    from .grid.briefing import build_daily_briefing
    from .grid.verification import db_stamp as verif_db_stamp
    from .price.arbitrage import da_curves_version

    try:
        payload = await build_daily_briefing(model=model, target_date=date)
        cache_key = (
            "grid_briefing",
            model,
            date or "",
            payload.get("target_date"),
            payload.get("generated_at"),
            da_curves_version(),
            verif_db_stamp(),
        )
        return precompressed_json_response(
            request,
            cache_key,
            payload,
            headers={
                "Cache-Control": "public, max-age=60, s-maxage=180, stale-while-revalidate=180",
                "CDN-Cache-Control": "max-age=180, stale-while-revalidate=180",
            },
        )
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=f"盘前交易晨报暂不可用：{error}") from error


@app.get("/api/grid/panorama-assets")
async def grid_panorama_assets(request: Request):
    """电力全景图全量风光场站、县域分布式光伏、大型水电站与核电基地紧凑台账。"""
    from .grid.panorama import get_panorama_assets

    payload = await asyncio.to_thread(get_panorama_assets)
    return precompressed_json_response(
        request,
        ("panorama_assets", payload.get("catalog_version")),
        payload,
        headers={
            "Cache-Control": "public, max-age=300, s-maxage=900, stale-while-revalidate=900",
            "CDN-Cache-Control": "max-age=900, stale-while-revalidate=900",
        },
    )


@app.get("/api/grid/panorama-weather")
async def grid_panorama_weather(
    model: str = Query(default="ensemble", pattern="^(ensemble|ifs|gfs|aifs|grapes)$"),
    field: str = Query(default="wind", pattern="^(wind|temperature|cloud|precipitation)$"),
    valid_time: Optional[str] = Query(default=None),
) -> dict[str, object]:
    """电力全景图中国区 1.0° 实时气象风矢量与标量场切片（本地缓存直出，无缓存时优雅降级）。"""
    from fastapi.responses import JSONResponse
    from .grid.panorama import get_panorama_weather

    payload = await asyncio.to_thread(
        get_panorama_weather,
        model=model,
        field=field,
        valid_time=valid_time,
    )
    max_age = 300 if payload.get("available") else 15
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": f"public, max-age={min(60, max_age)}, s-maxage={max_age}",
            "CDN-Cache-Control": f"max-age={max_age}",
        },
    )


@app.get("/api/models/{model_id}/runs")
def model_runs(model_id: str) -> dict[str, object]:
    try:
        from fastapi.responses import JSONResponse
        # 国内经 Cloudflare 洛杉矶节点回源很慢：边缘缓存 5 秒、过期后 30 秒内先返回旧清单并后台刷新，
        # 每 10 秒的轮询大多在边缘直接返回。切换后上一批仍保留，晚几十秒看到新批次也不会读取失败。
        # 浏览器不缓存（前端另以 no-store 请求，绕过 Cloudflare 规则改写的浏览器缓存时间）。
        edge = "max-age=5, stale-while-revalidate=30"
        return JSONResponse(
            read_public_status(model_id),
            headers={
                "Cache-Control": "no-cache",
                "CDN-Cache-Control": edge,
                "Cloudflare-CDN-Cache-Control": edge,
            },
        )
    except SpatialDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/fields/{model_id}")
async def weather_grid(model_id: str, hours: int = 48, refresh: bool = False) -> dict[str, object]:
    try:
        return await get_weather_grid(model_id, hours=hours, force_refresh=refresh)
    except (SpatialDataError, WeatherDataError, ValueError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/fields/{model_id}/particles")
async def weather_particles(model_id: str, hours: int = 48, max_points: int = 6000, refresh: bool = False) -> dict[str, object]:
    try:
        return await get_weather_particles(model_id, hours=hours, max_points=max_points, force_refresh=refresh)
    except (SpatialDataError, WeatherDataError, ValueError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/wind/{model_id}")
async def native_wind(request: Request, model_id: str, field: str = "wind", run_time: str = None, valid_time: str = None, format: str = "raw"):
    from fastapi.responses import Response
    from fastapi.responses import FileResponse
    try:
        if format == 'packed':
            path = await asyncio.to_thread(cached_response, model_id, field, run_time, valid_time)
            headers = {"Vary": "Accept-Encoding", "Cache-Control": "public, max-age=31536000, immutable" if run_time and valid_time else "no-cache"}
            if 'gzip' in request.headers.get('accept-encoding', ''):
                headers['Content-Encoding'] = 'gzip'
                return FileResponse(path, media_type='application/octet-stream', headers=headers)
            import gzip
            body = await asyncio.to_thread(lambda: gzip.decompress(path.read_bytes()))
            return Response(body, media_type='application/octet-stream', headers=headers)
        return Response(await asyncio.to_thread(cached_field, model_id, field, run_time, valid_time), media_type="application/octet-stream",
                        headers={"Cache-Control": "no-cache"})
    except SpatialDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/fields/{model_id}/{valid_time}", response_model=FieldManifest)
def field_manifest(model_id: str, valid_time: str) -> FieldManifest:
    return FieldManifest(
        model=model_id,
        run_time=datetime.now(timezone.utc).isoformat(),
        valid_time=valid_time,
        bbox=[-180, -90, 180, 90],
        width=720,
        height=361,
        variables=["u10", "v10", "temperature_2m", "surface_pressure"],
        encoding="float32-gzip",
        data_url=None,
    )


@app.get("/api/satellite/himawari/latest")
async def himawari_latest(product: str = 'truecolor') -> dict[str, object]:
    try:return await latest_himawari(product)
    except ValueError as error:raise HTTPException(status_code=400, detail=str(error)) from error


@app.get('/api/satellite/himawari/station/{station_id}')
async def himawari_station_image(station_id: str, product: str = 'truecolor'):
    """按场站周边 bbox 获取葵花局部瓦片，前端右侧直接展示。"""
    from fastapi.responses import Response
    try:
        station = _station(station_id)
        observed, content = await station_image(station_id, station['latitude'], station['longitude'], product)
        west, south, east, north = local_image_bounds(station['longitude'], station['latitude'])
        return Response(content, media_type='image/webp', headers={
            'Cache-Control': 'public, max-age=60',
            'X-Satellite-Time': observed,
            'X-Satellite-Product': product,
            'X-Satellite-Bounds': f'{west:.6f},{south:.6f},{east:.6f},{north:.6f}',
        })
    except (ValueError, RuntimeError, httpx.HTTPError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get('/api/boundaries/provinces')
def province_boundaries():
    from fastapi.responses import FileResponse
    return FileResponse(Path(__file__).parent/'data/provinces.geojson', media_type='application/geo+json',
                        headers={'Cache-Control':'public, max-age=86400'})

@app.get('/api/tiles/{model_id}')
async def native_tiles(model_id: str, field: str, run_time: str, valid_time: str, tiles: str, version: int = 3, scale: int = 1):
    from .tile_cache import cached_tiles
    from fastapi.responses import StreamingResponse
    try:
        ids = [int(value) for value in tiles.split(',')]
        stream, length = await asyncio.to_thread(cached_tiles, model_id, field, run_time, valid_time, ids, version, scale)
        return StreamingResponse(stream, media_type='application/octet-stream', headers={
            'Content-Length': str(length), 'Cache-Control':'public, max-age=31536000, immutable',
            # 分块内部已 gzip，禁止中间件再次压缩，保持逐块到达。
            'Content-Encoding':'identity', 'X-Accel-Buffering':'no'})
    except (ValueError, SpatialDataError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

@app.get('/api/point/{model_id}')
async def point_series(model_id: str, longitude: float, latitude: float, field: str = 'temperature', run_time: str = None):
    from .point_forecast import point_forecast
    try:
        return await asyncio.to_thread(point_forecast, model_id, field, longitude, latitude, run_time)
    except (ValueError, SpatialDataError, OSError, KeyError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get('/api/nowcast/point')
async def nowcast_point(longitude: float, latitude: float):
    """东亚单点未来 2 小时分钟级短临降水及 48 小时趋势（从本地空间分块索引毫秒级读取）。"""
    from .precip_nowcast import query_point_nowcast

    try:
        payload = await asyncio.to_thread(query_point_nowcast, longitude, latitude)
        return JSONResponse(payload, headers={'Cache-Control': 'public, max-age=60'})
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    except (RuntimeError, OSError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from None

@app.get('/api/provinces')
def provinces():
    from fastapi.responses import JSONResponse
    from .province_stats import province_list
    return JSONResponse(province_list(), headers={'Cache-Control': 'public, max-age=86400'})

@app.get('/api/provinces/locate')
def locate_province(longitude: float, latitude: float):
    """点击位置所在省份；境外或海上返回 null。"""
    from .province_stats import locate
    return locate(longitude, latitude)

@app.get('/api/provinces/shapes')
def province_shapes(request: Request):
    from .province_stats import shapes

    payload = shapes()
    return precompressed_json_response(
        request,
        ('provinces_shapes', id(payload), len(payload.get('features', ()))),
        payload,
        headers={
            'Cache-Control': 'public, max-age=86400, s-maxage=86400, stale-while-revalidate=86400',
            'CDN-Cache-Control': 'max-age=86400, stale-while-revalidate=86400',
        },
    )

@app.get('/api/province-map/{model_id}')
async def province_values(model_id: str, field: str, run_time: str, valid_time: str):
    """某一时刻全部省份的省平均，固定批次与时刻的结果不会变化。"""
    from fastapi.responses import JSONResponse
    from .province_stats import province_map
    try:
        value = await asyncio.to_thread(province_map, model_id, field, run_time, valid_time)
    except (ValueError, SpatialDataError, OSError, KeyError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return JSONResponse(value, headers={'Cache-Control': 'public, max-age=86400'})

@app.get('/api/provinces/{code}/outline')
def province_outline(code: str):
    from fastapi.responses import JSONResponse
    from .province_stats import regions
    region = regions().get(code)
    if not region:
        raise HTTPException(status_code=404, detail='省份代码无效')
    return JSONResponse({'type': 'Feature', 'properties': {'code': code, 'name': region['name']}, 'geometry': region['geometry']},
                        headers={'Cache-Control': 'public, max-age=86400'})

@app.get('/api/province-forecast/{model_id}')
async def province_series(model_id: str, code: str, field: str = 'temperature', run_time: str = None):
    from .province_stats import province_forecast
    try:
        return await asyncio.to_thread(province_forecast, model_id, field, code, run_time)
    except (ValueError, SpatialDataError, OSError, KeyError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

@app.get('/api/satellite/himawari/images/{product}/{time}.display.webp')
async def satellite_image(product: str, time: str):
    from .satellite_service import display_path
    from fastapi.responses import FileResponse
    try:
        return FileResponse(display_path(time,product), media_type='image/webp', headers={'Cache-Control':'public, max-age=86400, immutable','Content-Encoding':'identity'})
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/satellites/{legacy_id:path}", include_in_schema=False)
def retired_satellite_channel(legacy_id: str):
    """历史已下线极轨卫星轮询路径（如 metop-c），返回可长期缓存的 410 Gone，减少老页面持续触发 404。"""
    from fastapi.responses import JSONResponse

    return JSONResponse(
        {"detail": f"卫星接口 /api/satellites/{legacy_id} 已下线，请改用葵花-9 接口 /api/satellite/himawari/latest"},
        status_code=410,
        headers={
            "Cache-Control": "public, max-age=86400",
            "CDN-Cache-Control": "max-age=86400",
        },
    )

from .price.api import router as price_router
app.include_router(price_router)
from .vpp.api import demo_router as vpp_demo_router, router as vpp_router
from .vpp.auth import router as auth_router
from .open_api.api import router as open_api_router
from .admin_api import router as admin_router
from .feedback_api import router as feedback_router
from .stations.api import public_router as stations_public_router, router as stations_admin_router
from .knowledge.api import router as knowledge_admin_router
from .seo import router as seo_router
app.include_router(auth_router)
app.include_router(vpp_demo_router)
app.include_router(vpp_router)
app.include_router(open_api_router)
app.include_router(admin_router)
app.include_router(feedback_router)
app.include_router(stations_admin_router)
app.include_router(stations_public_router)
app.include_router(knowledge_admin_router)
app.include_router(seo_router)
