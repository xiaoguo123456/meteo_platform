"""管理员专用的全自动多源新能源场站同步、LLM 公告解析、审计日志与模型切换 API。"""
from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import site_forecast
from ..vpp import auth as vpp_auth
from . import distributed_pv, llm_client, pipeline, store

router = APIRouter(prefix="/api/admin/stations", tags=["admin-stations"])
public_router = APIRouter(tags=["stations-public"])

# 持有后台手动同步任务引用，防止执行期间被 GC 提前回收
_background_tasks: set[asyncio.Task[Any]] = set()


class SyncTriggerPayload(BaseModel):
    source: Literal["all", "osm", "nea_license", "nea_backfill", "news_grid", "nea_stats", "distributed_county"] = "all"


@public_router.get("/api/stations/new-feed")
def public_new_stations_feed(
    days: int = Query(default=30, ge=1, le=180),
    limit: int = Query(default=60, ge=1, le=120),
    type: Optional[str] = Query(default=None, pattern="^(wind|solar)$"),
) -> JSONResponse:
    """公开用户端「每日新增场站播报」接口：返回按日分组的自动收录场站与信息来源溯源。"""
    payload = store.list_new_stations_feed(days=days, limit=limit, stype=type)
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=60, s-maxage=120, stale-while-revalidate=60",
            "CDN-Cache-Control": "max-age=120, stale-while-revalidate=60",
        },
    )


@public_router.get("/api/distributed-pv/overview")
def public_distributed_pv_overview() -> JSONResponse:
    """独立分布式光伏 31 省台账接口（国家能源局官方口径 + 2,846 县级聚合，与集中式场站目录严格隔离）。"""
    payload = distributed_pv.get_overview()
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=300, s-maxage=1800, stale-while-revalidate=600",
            "CDN-Cache-Control": "max-age=1800, stale-while-revalidate=600",
        },
    )


@public_router.get("/api/distributed-pv/counties")
def public_distributed_pv_counties(
    province: str = Query(default="", max_length=32),
    city: str = Query(default="", max_length=32),
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=0, ge=0, le=3000),
) -> JSONResponse:
    """独立分布式光伏省→市→县三级下钻接口（含各县 WGS-84 中心坐标与 24h 实时预测出力，不混入集中式场站）。"""
    county_fc = site_forecast.cached_county_forecasts(24)
    payload = distributed_pv.get_counties(
        province=province,
        city=city,
        search=q,
        limit=limit,
        county_forecast_map=county_fc,
    )
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=120, s-maxage=600, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=600, stale-while-revalidate=300",
        },
    )


@public_router.get("/api/distributed-pv/projects")
def public_distributed_pv_projects(
    province: str = Query(default="", max_length=32),
    adcode: str = Query(default="", max_length=12),
    city: str = Query(default="", max_length=32),
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=80, ge=1, le=300),
) -> JSONResponse:
    """独立分布式光伏有名有坐标工商业/屋顶项目明细接口（严格与集中式场站隔离，供省/县下钻展示）。"""
    payload = distributed_pv.get_projects(
        province=province,
        adcode=adcode,
        city=city,
        search=q,
        limit=limit,
    )
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=120, s-maxage=600, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=600, stale-while-revalidate=300",
        },
    )


class CountyCsvImportPayload(BaseModel):
    csv_text: str = Field(..., min_length=5, max_length=500000)
    period: str = Field(default="", max_length=20)
    source_title: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=500)


class ManualIngestPayload(BaseModel):
    title: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=40000)
    url: str = Field(default="", max_length=1000)


class ModelSwitchPayload(BaseModel):
    # 留空表示恢复使用环境变量 NEWS_LLM_MODEL 默认值
    model: str = Field(default="", max_length=120)


@router.get("/sync-overview")
def admin_stations_overview(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return pipeline.sync_overview()


@router.get("/candidates")
def admin_stations_audit_records(
    response: Response,
    status: str = Query("all", pattern="^(all|auto_merged|excluded|approved|rejected|pending)$"),
    limit: int = Query(80, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    items = store.list_candidates(review_status=status, limit=limit)
    return {"status": status, "count": len(items), "items": items}


@router.get("/logs")
def admin_stations_sync_logs(
    response: Response,
    limit: int = Query(120, ge=10, le=300),
    run_id: Optional[int] = Query(default=None, ge=0),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    items = store.list_sync_logs(limit=limit, run_id=run_id)
    return {
        "sync_running": pipeline._sync_lock.locked(),
        "count": len(items),
        "items": items,
    }


@router.get("/models")
async def admin_stations_models(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    cfg = llm_client.get_llm_config()
    try:
        models = await llm_client.list_available_models()
    except (llm_client.LlmNotConfiguredError, httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    luna_models = [m for m in models if "luna" in m.lower()]
    return {
        "current": cfg["model"],
        "env_default": cfg.get("env_default_model", ""),
        "luna_models": luna_models,
        "models": models,
    }


@router.post("/model")
def admin_stations_set_model(
    payload: ModelSwitchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    model_name = payload.model.strip()
    store.set_setting("llm_model_override", model_name)
    cfg = llm_client.get_llm_config()
    return {
        "ok": True,
        "model": cfg["model"],
        "env_default": cfg.get("env_default_model", ""),
        "overridden": bool(model_name),
    }


class QuotaUpdatePayload(BaseModel):
    daily_calls_limit: int = Field(ge=10, le=500_000)
    daily_tokens_limit: int = Field(ge=50000, le=5_000_000_000)


@router.post("/model/test")
async def admin_stations_test_model(
    payload: ModelSwitchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        return await llm_client.test_model(payload.model)
    except llm_client.LlmNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/quota")
def admin_stations_set_quota(
    payload: QuotaUpdatePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    store.set_setting("llm_daily_calls_limit", str(payload.daily_calls_limit))
    store.set_setting("llm_daily_tokens_limit", str(payload.daily_tokens_limit))
    cfg = llm_client.get_llm_config()
    return {
        "ok": True,
        "daily_calls_limit": cfg["daily_calls_limit"],
        "daily_tokens_limit": cfg["daily_tokens_limit"],
    }


@router.post("/sync")
async def admin_stations_trigger_sync(
    payload: SyncTriggerPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if pipeline._sync_lock.locked():
        return {
            "ok": False,
            "started": False,
            "sync_running": True,
            "source": payload.source,
            "message": "已有场站同步任务正在运行，请稍后刷新查看",
        }
    task = asyncio.create_task(pipeline.run_sync(payload.source, trigger_mode="manual"))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    await asyncio.sleep(0)
    return {
        "ok": True,
        "started": True,
        "sync_running": pipeline._sync_lock.locked(),
        "source": payload.source,
        "message": f"已启动 {payload.source} 全自动场站同步任务，合格项自动入库、不合格项自动排除并留痕",
    }


@router.post("/ingest")
async def admin_stations_manual_ingest(
    payload: ManualIngestPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        return await pipeline.ingest_manual_document(
            title=payload.title,
            text=payload.text,
            url=payload.url,
            auto_approve=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (llm_client.LlmNotConfiguredError, llm_client.LlmQuotaExceededError, httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/distributed-pv/import-counties")
def admin_import_distributed_pv_counties(
    payload: CountyCsvImportPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """批量导入县级分布式光伏实测容量与红/黄/绿承载力预警 CSV（自动匹配 6 位区划码并锁定为实测口径）。"""
    vpp_auth.private(response)
    return distributed_pv.import_county_overrides_csv(
        payload.csv_text,
        period=payload.period,
        source_title=payload.source_title,
        source_url=payload.source_url,
    )


@router.delete("/distributed-pv/counties/{adcode}")
def admin_delete_distributed_pv_county_override(
    adcode: str,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """移除单县实测覆盖记录，恢复为省级官方口径双通道降尺度。"""
    vpp_auth.private(response)
    deleted = store.delete_distributed_pv_county_override(adcode)
    if deleted:
        site_forecast.reload_station_catalog()
    return {"ok": deleted, "adcode": adcode}

