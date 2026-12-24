"""管理员专用的全自动多源新能源场站同步、LLM 公告解析、审计日志与模型切换 API。"""
from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..vpp import auth as vpp_auth
from . import distributed_pv, llm_client, pipeline, store

router = APIRouter(prefix="/api/admin/stations", tags=["admin-stations"])
public_router = APIRouter(tags=["stations-public"])

# 持有后台手动同步任务引用，防止执行期间被 GC 提前回收
_background_tasks: set[asyncio.Task[Any]] = set()


class SyncTriggerPayload(BaseModel):
    source: Literal["all", "osm", "nea_license", "nea_backfill", "news_grid", "nea_stats"] = "all"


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
    """独立分布式光伏 31 省台账接口（国家能源局官方口径，与集中式场站目录严格隔离）。"""
    payload = distributed_pv.get_overview()
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=300, s-maxage=1800, stale-while-revalidate=600",
            "CDN-Cache-Control": "max-age=1800, stale-while-revalidate=600",
        },
    )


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
