"""管理员专用的多源新能源场站同步、LLM 公告抽取与候选入库复核 API。"""
from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..vpp import auth as vpp_auth
from . import llm_client, pipeline, store

router = APIRouter(prefix="/api/admin/stations", tags=["admin-stations"])

# 持有后台手动同步任务引用，防止执行期间被 GC 提前回收
_background_tasks: set[asyncio.Task[Any]] = set()


class SyncTriggerPayload(BaseModel):
    source: Literal["all", "osm", "nea_license", "nea_stats"] = "all"


class ManualIngestPayload(BaseModel):
    title: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=40000)
    url: str = Field(default="", max_length=1000)
    auto_approve: bool = False


class CandidateReviewPayload(BaseModel):
    action: Literal["approve", "reject"]
    name: Optional[str] = Field(default=None, max_length=140)
    type: Optional[Literal["wind", "solar"]] = None
    capacity_kw: Optional[float] = Field(default=None, gt=0, le=50_000_000)
    province: Optional[str] = Field(default=None, max_length=40)
    city: Optional[str] = Field(default=None, max_length=40)
    district: Optional[str] = Field(default=None, max_length=40)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    coord_precision: Optional[str] = Field(default=None, max_length=32)


@router.get("/sync-overview")
def admin_stations_overview(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return pipeline.sync_overview()


@router.get("/candidates")
def admin_stations_candidates(
    response: Response,
    status: str = Query("pending", pattern="^(pending|auto_merged|approved|rejected|all)$"),
    limit: int = Query(60, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    items = store.list_candidates(review_status=status, limit=limit)
    return {"status": status, "count": len(items), "items": items}


@router.post("/candidates/{candidate_id}/review")
def admin_stations_review(
    candidate_id: int,
    payload: CandidateReviewPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    overrides = payload.model_dump(exclude={"action"}, exclude_none=True)
    try:
        return pipeline.review_candidate(candidate_id, payload.action, overrides=overrides)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
    # 让事件循环推进一拍，确保任务先拿锁并落库 running 记录，前端紧接着轮询即可看到运行态
    await asyncio.sleep(0)
    return {
        "ok": True,
        "started": True,
        "sync_running": pipeline._sync_lock.locked(),
        "source": payload.source,
        "message": f"已启动 {payload.source} 场站同步任务，将在后台执行并自动记录日志",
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
            auto_approve=payload.auto_approve,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (llm_client.LlmNotConfiguredError, llm_client.LlmQuotaExceededError, httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
