"""行业知识库纯管理端 API（全部路由强制管理员鉴权 + private 防缓存，绝不对外开放）。"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import zipfile
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import net_security
from ..vpp import auth as vpp_auth
from . import collector, filtering, importer, pipeline, store

log = logging.getLogger("app.knowledge.api")

router = APIRouter(
    prefix="/api/admin/knowledge",
    tags=["admin-knowledge"],
    dependencies=[Depends(vpp_auth.require_admin)],
)

# 持有后台手动采集任务引用，防止执行期间被 GC 提前回收
_background_tasks: set[asyncio.Task[Any]] = set()


class SourceConfigPayload(BaseModel):
    website_urls: list[str] = Field(default_factory=list, max_length=10)
    tavily_queries: list[str] = Field(default_factory=list, max_length=6)
    rss_url: str = Field(default="", max_length=512)
    weread_book_id: str = Field(default="", max_length=128)


class SourceCreatePayload(BaseModel):
    id: Optional[str] = Field(default=None, max_length=48)
    name: str = Field(min_length=1, max_length=64)
    wechat_name: str = Field(default="", max_length=64)
    channel_type: Literal["hybrid", "website", "rss", "tavily_wechat", "weread_mp", "manual"] = "hybrid"
    enabled: bool = True
    config: SourceConfigPayload = Field(default_factory=SourceConfigPayload)


class SourcePatchPayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    wechat_name: Optional[str] = Field(default=None, max_length=64)
    channel_type: Optional[Literal["hybrid", "website", "rss", "tavily_wechat", "weread_mp", "manual"]] = None
    enabled: Optional[bool] = None
    config: Optional[SourceConfigPayload] = None


class ArticlePatchPayload(BaseModel):
    status: Optional[Literal["published", "filtered", "archived"]] = None
    starred: Optional[bool] = None
    category: Optional[Literal["power_forecast", "spot_trading", "storage_vpp", "policy_rules", "other"]] = None
    tags: Optional[list[str]] = None
    provinces: Optional[list[str]] = None
    summary: Optional[str] = Field(default=None, max_length=1200)
    key_points: Optional[list[str]] = None
    admin_note: Optional[str] = Field(default=None, max_length=2000)


class ArticleReanalyzePayload(BaseModel):
    apply_status: bool = False


class SyncTriggerPayload(BaseModel):
    source_id: str = Field(default="all", max_length=48)
    wait: bool = False


class UploadedFilePayload(BaseModel):
    filename: str = Field(min_length=1, max_length=260)
    content_base64: Optional[str] = None
    content_text: Optional[str] = None


class FileImportPayload(BaseModel):
    source_id: str = Field(default="auto", max_length=48)
    bypass_filter: bool = False
    use_llm: Optional[bool] = None
    files: list[UploadedFilePayload] = Field(min_length=1, max_length=80)


class UrlImportPayload(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=20)
    source_id: str = Field(default="auto", max_length=48)
    bypass_filter: bool = False
    use_llm: Optional[bool] = None


class ManualImportPayload(BaseModel):
    title: str = Field(min_length=2, max_length=240)
    content_md: str = Field(min_length=10, max_length=300_000)
    url: str = Field(default="", max_length=1024)
    author: str = Field(default="", max_length=64)
    published_at: str = Field(default="", max_length=32)
    source_id: str = Field(default="local_import", max_length=48)
    bypass_filter: bool = True
    use_llm: Optional[bool] = None


class SettingsUpdatePayload(BaseModel):
    enabled: Optional[bool] = None
    weekday: Optional[int] = Field(default=None, ge=0, le=6)
    hour: Optional[int] = Field(default=None, ge=0, le=23)
    minute: Optional[int] = Field(default=None, ge=0, le=59)
    llm_filter_enabled: Optional[bool] = None
    custom_include_keywords: Optional[str] = Field(default=None, max_length=2000)
    custom_exclude_keywords: Optional[str] = Field(default=None, max_length=2000)
    weread_cookie: Optional[str] = Field(default=None, max_length=4096)
    clear_weread_cookie: bool = False


class StructuredVerifyPayload(BaseModel):
    verified: bool


class StructuredBackfillPayload(BaseModel):
    limit: int = Field(default=100, ge=1, le=500)
    force: bool = False
    wait: bool = False


def _validate_source_config(cfg: SourceConfigPayload) -> dict[str, Any]:
    clean_urls: list[str] = []
    for u in cfg.website_urls:
        su = (u or "").strip()
        if not su:
            continue
        try:
            net_security.assert_public_url(su)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"官网网址不合法 ({su}): {exc}") from exc
        clean_urls.append(su)

    rss_url = (cfg.rss_url or "").strip()
    if rss_url:
        try:
            net_security.assert_public_url(rss_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"RSS 网址不合法: {exc}") from exc

    return {
        "website_urls": clean_urls,
        "tavily_queries": [q.strip() for q in cfg.tavily_queries if q.strip()],
        "rss_url": rss_url,
        "weread_book_id": (cfg.weread_book_id or "").strip(),
    }


def _resolve_import_source(
    requested_source_id: str,
    raw: collector.RawArticle,
    all_sources: list[dict[str, Any]],
) -> tuple[str, str]:
    req = (requested_source_id or "").strip()
    if req and req != "auto":
        for s in all_sources:
            if s["id"] == req:
                return str(s["id"]), str(s["name"])
    matched = importer.match_source_from_hint(raw.source_hint or raw.author, all_sources)
    if matched:
        return str(matched["id"]), str(matched["name"])
    return "local_import", "本地批量导入"


@router.get("/overview")
def admin_knowledge_overview(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    from ..stations import llm_client, tavily_pool

    stats = store.get_overview_stats()
    schedule = store.get_schedule_config()
    schedule["next_run_at"] = pipeline.next_weekly_run_iso(schedule)
    llm_cfg = llm_client.get_llm_config()
    return {
        "stats": stats,
        "schedule": schedule,
        "sync_status": pipeline.get_sync_runtime_status(),
        "backfill_status": pipeline.get_backfill_runtime_status(),
        "llm": {
            "configured": bool(llm_cfg.get("configured")),
            "model": str(llm_cfg.get("model") or ""),
        },
        "tavily": tavily_pool.get_tavily_pool_status(),
        "categories": [{"id": k, "label": v} for k, v in store.CATEGORY_LABELS.items()],
        "metric_types": [{"id": k, "label": v} for k, v in store.METRIC_TYPE_LABELS.items()],
        "rule_dims": [{"id": k, "label": v} for k, v in store.RULE_DIM_LABELS.items()],
        "recent_runs": store.list_sync_runs(limit=5),
    }


@router.get("/articles")
def admin_knowledge_articles(
    response: Response,
    status: str = Query(default="published", pattern="^(published|filtered|archived|all)$"),
    category: str = Query(default="", max_length=32),
    source_id: str = Query(default="", max_length=48),
    province: str = Query(default="", max_length=32),
    starred: Optional[bool] = Query(default=None),
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=500),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return store.list_articles(
        status=status,
        category=category,
        source_id=source_id,
        province=province,
        starred=starred,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/articles/{article_id}")
def admin_knowledge_article_detail(
    article_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    art = store.get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="文章不存在")
    art["structured"] = store.get_article_structured_data(article_id)
    return art


@router.patch("/articles/{article_id}")
def admin_knowledge_article_patch(
    article_id: int,
    payload: ArticlePatchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    updated = store.update_article(
        article_id,
        status=payload.status,
        starred=payload.starred,
        category=payload.category,
        tags=payload.tags,
        provinces=payload.provinces,
        summary=payload.summary,
        key_points=payload.key_points,
        admin_note=payload.admin_note,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="文章不存在")
    updated["structured"] = store.get_article_structured_data(article_id)
    return updated


@router.delete("/articles/{article_id}")
def admin_knowledge_article_delete(
    article_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if not store.delete_article(article_id):
        raise HTTPException(status_code=404, detail="文章不存在")
    return {"deleted": True, "id": article_id}


@router.post("/articles/{article_id}/reanalyze")
async def admin_knowledge_article_reanalyze(
    article_id: int,
    payload: ArticleReanalyzePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    art = store.get_article(article_id)
    if not art:
        raise HTTPException(status_code=404, detail="文章不存在")
    cfg = store.get_schedule_config()
    decision = await filtering.evaluate_article(
        art["title"],
        art.get("content_text") or art.get("content_md") or "",
        source_name=art.get("source_name") or "",
        use_llm=bool(cfg.get("llm_filter_enabled", True)),
        custom_include=cfg.get("custom_include_keywords", ""),
        custom_exclude=cfg.get("custom_exclude_keywords", ""),
    )
    next_status = ("published" if decision.keep else "filtered") if payload.apply_status else None
    updated = store.update_article(
        article_id,
        status=next_status,
        category=decision.category,
        tags=decision.tags,
        provinces=decision.provinces,
        summary=decision.summary,
        key_points=decision.key_points,
        relevance_score=decision.relevance_score,
        filter_stage=decision.filter_stage,
        filter_reason=decision.filter_reason,
        llm_model=decision.llm_model,
    )
    assert updated is not None
    if updated["status"] == "published" and (
        decision.llm_called or decision.metrics or decision.policy_changes or decision.drivers
    ):
        store.replace_article_structured_data(
            article_id,
            metrics=decision.metrics,
            policy_changes=decision.policy_changes,
            drivers=decision.drivers,
            mark_extracted=decision.llm_called,
        )
    updated["structured"] = store.get_article_structured_data(article_id)
    return updated


@router.get("/sources")
def admin_knowledge_sources(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return {"items": store.list_sources()}


@router.post("/sources")
def admin_knowledge_source_create(
    payload: SourceCreatePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    clean_cfg = _validate_source_config(payload.config)
    try:
        return store.upsert_source(
            source_id=payload.id,
            name=payload.name,
            wechat_name=payload.wechat_name,
            channel_type=payload.channel_type,
            enabled=payload.enabled,
            config=clean_cfg,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/sources/{source_id}")
def admin_knowledge_source_patch(
    source_id: str,
    payload: SourcePatchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    existing = store.get_source(source_id)
    if not existing:
        raise HTTPException(status_code=404, detail="信息源不存在")
    cfg = _validate_source_config(payload.config) if payload.config is not None else existing["config"]
    try:
        return store.upsert_source(
            source_id=source_id,
            name=payload.name if payload.name is not None else existing["name"],
            wechat_name=payload.wechat_name if payload.wechat_name is not None else existing["wechat_name"],
            channel_type=payload.channel_type if payload.channel_type is not None else existing["channel_type"],
            enabled=payload.enabled if payload.enabled is not None else existing["enabled"],
            config=cfg,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/sources/{source_id}")
def admin_knowledge_source_delete(
    source_id: str,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        deleted = store.delete_source(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="信息源不存在")
    return {"deleted": True, "id": source_id}


@router.post("/sync")
async def admin_knowledge_sync(
    payload: SyncTriggerPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    sid = (payload.source_id or "all").strip() or "all"
    if sid != "all" and not store.get_source(sid):
        raise HTTPException(status_code=404, detail=f"未找到信息源：{sid}")
    if pipeline.get_sync_runtime_status().get("running"):
        raise HTTPException(status_code=409, detail="当前已有采集任务正在执行，请稍候")

    if payload.wait:
        try:
            return await pipeline.run_sync(sid, trigger_mode="manual")
        except pipeline.SyncAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    async def _runner() -> None:
        try:
            await pipeline.run_sync(sid, trigger_mode="manual")
        except Exception:
            log.exception("后台手动触发知识库采集失败 (source=%s)", sid)

    task = asyncio.create_task(_runner(), name=f"knowledge-sync:{sid}")
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"started": True, "source_id": sid}


@router.post("/import/files")
async def admin_knowledge_import_files(
    payload: FileImportPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        raw_articles, warnings = importer.parse_uploaded_files([f.model_dump() for f in payload.files])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    all_sources = store.list_sources()
    run_id = store.start_sync_run(payload.source_id or "auto", trigger_mode="import_files")
    kept = 0
    filtered_n = 0
    dups = 0
    llm_calls = 0
    results: list[dict[str, Any]] = []

    try:
        for raw in raw_articles:
            sid, sname = _resolve_import_source(payload.source_id, raw, all_sources)
            res = await pipeline.process_raw_article(
                raw,
                source_id=sid,
                source_name=sname,
                bypass_filter=payload.bypass_filter,
                use_llm=payload.use_llm,
            )
            if res.get("llm_called"):
                llm_calls += 1
            act = res.get("action")
            if act == "duplicate":
                dups += 1
            elif act in {"inserted", "upgraded"}:
                if res.get("kept"):
                    kept += 1
                else:
                    filtered_n += 1
            results.append(
                {
                    "title": raw.title,
                    "source_name": sname,
                    "action": act,
                    "status": res.get("status", ""),
                    "article_id": res.get("article_id"),
                    "relevance_score": res.get("relevance_score", 0),
                    "filter_reason": res.get("filter_reason", ""),
                }
            )

        msg = f"批量导入 {len(raw_articles)} 篇：收录 {kept} 篇，过滤 {filtered_n} 篇，去重 {dups} 篇"
        store.finish_sync_run(
            run_id,
            status="ok",
            scanned=len(raw_articles),
            kept=kept,
            filtered=filtered_n,
            duplicates=dups,
            errors=len(warnings),
            llm_calls=llm_calls,
            message=msg,
            details=[{"warnings": warnings[:10]}] if warnings else [],
        )
    except Exception as exc:
        store.finish_sync_run(run_id, status="error", scanned=len(raw_articles), errors=1, message=str(exc))
        raise HTTPException(status_code=500, detail=f"导入失败：{exc}") from exc

    return {
        "run_id": run_id,
        "scanned": len(raw_articles),
        "kept": kept,
        "filtered": filtered_n,
        "duplicates": dups,
        "llm_calls": llm_calls,
        "warnings": warnings,
        "items": results[:100],
    }


@router.post("/import/urls")
async def admin_knowledge_import_urls(
    payload: UrlImportPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    clean_urls: list[str] = []
    errors: list[str] = []
    for raw_u in payload.urls:
        u = (raw_u or "").strip()
        if not u:
            continue
        try:
            net_security.assert_public_url(u)
            clean_urls.append(u)
        except ValueError as exc:
            errors.append(f"{u}: {exc}")

    if not clean_urls and errors:
        raise HTTPException(status_code=400, detail=errors[0])

    all_sources = store.list_sources()
    run_id = store.start_sync_run(payload.source_id or "auto", trigger_mode="import_urls")
    kept = 0
    filtered_n = 0
    dups = 0
    llm_calls = 0
    results: list[dict[str, Any]] = []

    for u in clean_urls:
        try:
            raw = await collector.fetch_url_article(u, channel="url_import")
            sid, sname = _resolve_import_source(payload.source_id, raw, all_sources)
            res = await pipeline.process_raw_article(
                raw,
                source_id=sid,
                source_name=sname,
                bypass_filter=payload.bypass_filter,
                use_llm=payload.use_llm,
            )
            if res.get("llm_called"):
                llm_calls += 1
            act = res.get("action")
            if act == "duplicate":
                dups += 1
            elif act in {"inserted", "upgraded"}:
                if res.get("kept"):
                    kept += 1
                else:
                    filtered_n += 1
            results.append(
                {
                    "url": u,
                    "title": raw.title,
                    "source_name": sname,
                    "action": act,
                    "status": res.get("status", ""),
                    "article_id": res.get("article_id"),
                    "relevance_score": res.get("relevance_score", 0),
                    "filter_reason": res.get("filter_reason", ""),
                }
            )
        except Exception as exc:
            errors.append(f"{u}: {exc}")

    msg = f"网址抓取 {len(clean_urls)} 条：收录 {kept} 篇，过滤 {filtered_n} 篇，去重 {dups} 篇"
    store.finish_sync_run(
        run_id,
        status="partial" if errors and (kept or filtered_n or dups) else ("error" if errors else "ok"),
        scanned=len(clean_urls),
        kept=kept,
        filtered=filtered_n,
        duplicates=dups,
        errors=len(errors),
        llm_calls=llm_calls,
        message=msg,
        details=[{"errors": errors[:10]}] if errors else [],
    )
    return {
        "run_id": run_id,
        "scanned": len(clean_urls),
        "kept": kept,
        "filtered": filtered_n,
        "duplicates": dups,
        "llm_calls": llm_calls,
        "errors": errors,
        "items": results,
    }


@router.post("/import/manual")
async def admin_knowledge_import_manual(
    payload: ManualImportPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    clean_url = (payload.url or "").strip()
    if clean_url:
        try:
            net_security.assert_public_url(clean_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"原文链接不合法: {exc}") from exc

    all_sources = store.list_sources()
    raw = collector.RawArticle(
        title=payload.title.strip(),
        url=clean_url,
        author=payload.author.strip(),
        published_at=collector.normalize_date(payload.published_at),
        content_md=payload.content_md.strip(),
        content_text=collector.markdown_to_plain_text(payload.content_md),
        channel="manual",
        source_hint=payload.author.strip(),
    )
    sid, sname = _resolve_import_source(payload.source_id, raw, all_sources)
    res = await pipeline.process_raw_article(
        raw,
        source_id=sid,
        source_name=sname,
        bypass_filter=payload.bypass_filter,
        use_llm=payload.use_llm,
    )
    art = store.get_article(int(res["article_id"])) if res.get("article_id") else None
    return {"result": res, "article": art}


@router.get("/runs")
def admin_knowledge_runs(
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return {
        "items": store.list_sync_runs(limit=limit),
        "sync_status": pipeline.get_sync_runtime_status(),
    }


@router.get("/settings")
def admin_knowledge_settings_get(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    cfg = store.get_schedule_config()
    cfg["next_run_at"] = pipeline.next_weekly_run_iso(cfg)
    return cfg


@router.post("/settings")
def admin_knowledge_settings_update(
    payload: SettingsUpdatePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if payload.enabled is not None:
        store.set_setting("sync_enabled", "1" if payload.enabled else "0")
    if payload.weekday is not None:
        store.set_setting("sync_weekday", str(int(payload.weekday)))
    if payload.hour is not None:
        store.set_setting("sync_hour", str(int(payload.hour)))
    if payload.minute is not None:
        store.set_setting("sync_minute", str(int(payload.minute)))
    if payload.llm_filter_enabled is not None:
        store.set_setting("llm_filter_enabled", "1" if payload.llm_filter_enabled else "0")
    if payload.custom_include_keywords is not None:
        store.set_setting("custom_include_keywords", payload.custom_include_keywords.strip())
    if payload.custom_exclude_keywords is not None:
        store.set_setting("custom_exclude_keywords", payload.custom_exclude_keywords.strip())
    if payload.clear_weread_cookie:
        store.set_setting("weread_cookie", "")
    elif payload.weread_cookie is not None and payload.weread_cookie.strip():
        store.set_setting("weread_cookie", payload.weread_cookie.strip())

    cfg = store.get_schedule_config()
    cfg["next_run_at"] = pipeline.next_weekly_run_iso(cfg)
    return cfg


def _safe_filename(title: str, idx: int) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (title or "").strip()).strip(" ._")
    if not cleaned:
        cleaned = f"article_{idx}"
    return cleaned[:64]


def _render_article_markdown(art: dict[str, Any]) -> str:
    lines = [
        "---",
        f"title: {json.dumps(art['title'], ensure_ascii=False)}",
        f"source: {json.dumps(art['source_name'], ensure_ascii=False)}",
        f"category: {json.dumps(art['category_label'], ensure_ascii=False)}",
        f"published_at: {json.dumps(art['published_at'], ensure_ascii=False)}",
        f"provinces: {json.dumps(art['provinces'], ensure_ascii=False)}",
        f"tags: {json.dumps(art['tags'], ensure_ascii=False)}",
        f"url: {json.dumps(art['url'], ensure_ascii=False)}",
        f"relevance_score: {art['relevance_score']}",
        "---",
        "",
        f"# {art['title']}",
        "",
    ]
    if art.get("summary"):
        lines.extend(["> " + art["summary"], ""])
    if art.get("key_points"):
        lines.append("## 核心要点")
        for kp in art["key_points"]:
            lines.append(f"- {kp}")
        lines.append("")
    if art.get("admin_note"):
        lines.extend(["## 内部批注", art["admin_note"], ""])
    lines.extend(["## 正文", "", art.get("content_md") or art.get("content_text") or ""])
    return "\n".join(lines).strip() + "\n"


@router.get("/export")
def admin_knowledge_export(
    format: Literal["zip", "json"] = Query(default="zip"),
    status: str = Query(default="published", pattern="^(published|filtered|archived|all)$"),
    category: str = Query(default="", max_length=32),
    source_id: str = Query(default="", max_length=48),
    province: str = Query(default="", max_length=32),
    q: str = Query(default="", max_length=120),
    _admin=Depends(vpp_auth.require_admin),
) -> Response:
    # 分页拉取最多 500 篇
    all_items: list[dict[str, Any]] = []
    for page_no in range(1, 6):
        batch = store.list_articles(
            status=status,
            category=category,
            source_id=source_id,
            province=province,
            q=q,
            page=page_no,
            page_size=100,
            include_content=True,
        )
        all_items.extend(batch["items"])
        if page_no >= batch["total_pages"]:
            break

    date_tag = store.now_cn().strftime("%Y%m%d")
    if format == "json":
        body = json.dumps(
            {"exported_at": store.now_iso(), "count": len(all_items), "items": all_items},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="knowledge_{date_tag}.json"',
            },
        )

    buf = io.BytesIO()
    used_names: set[str] = set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, art in enumerate(all_items, start=1):
            folder = _safe_filename(art.get("source_name") or "未分类", idx)
            pub_prefix = (art.get("published_at") or "0000-00-00")[:10]
            base = f"{folder}/{pub_prefix}_{_safe_filename(art['title'], idx)}.md"
            name = base
            suffix = 2
            while name in used_names:
                name = f"{folder}/{pub_prefix}_{_safe_filename(art['title'], idx)}_{suffix}.md"
                suffix += 1
            used_names.add(name)
            zf.writestr(name, _render_article_markdown(art).encode("utf-8"))

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="knowledge_md_{date_tag}.zip"',
        },
    )


def _csv_cell(val: Any) -> str:
    """防止电子表格公式注入，同时保留合法负数（如 -40 元/MWh）。"""
    s = "" if val is None else str(val)
    if not s:
        return ""
    ch = s[0]
    if ch in ("=", "@", "\t", "\r"):
        return "'" + s
    if ch in ("+", "-") and not re.match(r"^[+-]\d", s):
        return "'" + s
    return s


@router.get("/structured/metrics")
def admin_knowledge_structured_metrics(
    response: Response,
    province: str = Query(default="", max_length=32),
    metric_type: str = Query(default="", max_length=32),
    verified: Optional[bool] = Query(default=None),
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=500),
    page_size: int = Query(default=30, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return store.list_metrics(
        province=province,
        metric_type=metric_type,
        verified=verified,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/structured/policies")
def admin_knowledge_structured_policies(
    response: Response,
    province: str = Query(default="", max_length=32),
    rule_dim: str = Query(default="", max_length=32),
    verified: Optional[bool] = Query(default=None),
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=500),
    page_size: int = Query(default=30, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return store.list_policy_changes(
        province=province,
        rule_dim=rule_dim,
        verified=verified,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get("/structured/drivers")
def admin_knowledge_structured_drivers(
    response: Response,
    province: str = Query(default="", max_length=32),
    verified: Optional[bool] = Query(default=None),
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=500),
    page_size: int = Query(default=30, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return store.list_drivers(
        province=province,
        verified=verified,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.post("/structured/backfill")
async def admin_knowledge_structured_backfill(
    payload: StructuredBackfillPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if pipeline.get_backfill_runtime_status().get("running"):
        raise HTTPException(status_code=409, detail="当前已有结构化台账补抽任务正在执行，请稍候")

    if payload.wait:
        try:
            return await pipeline.backfill_structured_data(limit=payload.limit, force=payload.force)
        except pipeline.BackfillAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    async def _runner() -> None:
        try:
            await pipeline.backfill_structured_data(limit=payload.limit, force=payload.force)
        except Exception:
            log.exception("后台结构化台账补抽失败")

    task = asyncio.create_task(_runner(), name="knowledge-structured-backfill")
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"started": True, "limit": payload.limit, "force": payload.force}


@router.get("/structured/export")
def admin_knowledge_structured_export(
    kind: Literal["metrics", "policies", "drivers"] = Query(default="metrics"),
    format: Literal["csv", "json"] = Query(default="csv"),
    province: str = Query(default="", max_length=32),
    metric_type: str = Query(default="", max_length=32),
    rule_dim: str = Query(default="", max_length=32),
    verified: Optional[bool] = Query(default=None),
    q: str = Query(default="", max_length=120),
    _admin=Depends(vpp_auth.require_admin),
) -> Response:
    all_items: list[dict[str, Any]] = []
    for page_no in range(1, 11):
        if kind == "metrics":
            batch = store.list_metrics(
                province=province,
                metric_type=metric_type,
                verified=verified,
                q=q,
                page=page_no,
                page_size=200,
            )
        elif kind == "policies":
            batch = store.list_policy_changes(
                province=province,
                rule_dim=rule_dim,
                verified=verified,
                q=q,
                page=page_no,
                page_size=200,
            )
        else:
            batch = store.list_drivers(
                province=province,
                verified=verified,
                q=q,
                page=page_no,
                page_size=200,
            )
        all_items.extend(batch["items"])
        if page_no >= batch["total_pages"]:
            break

    date_tag = store.now_cn().strftime("%Y%m%d")
    if format == "json":
        body = json.dumps(
            {"exported_at": store.now_iso(), "kind": kind, "count": len(all_items), "items": all_items},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="knowledge_{kind}_{date_tag}.json"',
            },
        )

    sio = io.StringIO()
    sio.write("\ufeff")
    writer = csv.writer(sio)
    if kind == "metrics":
        writer.writerow([
            "省份", "周期", "指标分类", "指标名称", "电源类型", "数值", "文本值", "单位",
            "核验状态", "原文依据", "来源机构", "来源文章", "发布日期", "原文链接",
        ])
        for it in all_items:
            writer.writerow([
                _csv_cell(it.get("province")),
                _csv_cell(it.get("period")),
                _csv_cell(it.get("metric_type_label")),
                _csv_cell(it.get("metric_label")),
                _csv_cell(it.get("power_type")),
                _csv_cell("" if it.get("value_num") is None else it.get("value_num")),
                _csv_cell(it.get("value_text")),
                _csv_cell(it.get("unit")),
                "已核验" if it.get("verified") else "待核验",
                _csv_cell(it.get("evidence")),
                _csv_cell(it.get("source_name")),
                _csv_cell(it.get("article_title")),
                _csv_cell(it.get("published_at")),
                _csv_cell(it.get("article_url")),
            ])
    elif kind == "policies":
        writer.writerow([
            "省份", "规则维度", "政策名称", "生效时间", "核心变动", "影响对象",
            "核验状态", "原文依据", "来源机构", "来源文章", "发布日期", "原文链接",
        ])
        for it in all_items:
            writer.writerow([
                _csv_cell(it.get("province")),
                _csv_cell(it.get("rule_dim_label")),
                _csv_cell(it.get("policy_name")),
                _csv_cell(it.get("effective_date")),
                _csv_cell(it.get("change_summary")),
                _csv_cell(it.get("impact_target")),
                "已核验" if it.get("verified") else "待核验",
                _csv_cell(it.get("evidence")),
                _csv_cell(it.get("source_name")),
                _csv_cell(it.get("article_title")),
                _csv_cell(it.get("published_at")),
                _csv_cell(it.get("article_url")),
            ])
    else:
        writer.writerow([
            "省份", "时段", "气象/物理驱动因子", "竞价空间与电价机制", "策略启示",
            "核验状态", "原文依据", "来源机构", "来源文章", "发布日期", "原文链接",
        ])
        for it in all_items:
            writer.writerow([
                _csv_cell(it.get("province")),
                _csv_cell(it.get("period")),
                _csv_cell(it.get("meteo_factor")),
                _csv_cell(it.get("market_mechanism")),
                _csv_cell(it.get("strategy_hint")),
                "已核验" if it.get("verified") else "待核验",
                _csv_cell(it.get("evidence")),
                _csv_cell(it.get("source_name")),
                _csv_cell(it.get("article_title")),
                _csv_cell(it.get("published_at")),
                _csv_cell(it.get("article_url")),
            ])

    return Response(
        content=sio.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="knowledge_{kind}_{date_tag}.csv"',
        },
    )


@router.patch("/structured/{kind}/{item_id}")
def admin_knowledge_structured_patch(
    kind: Literal["metrics", "policies", "drivers"],
    item_id: int,
    payload: StructuredVerifyPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if not store.set_structured_verified(kind, item_id, payload.verified):
        raise HTTPException(status_code=404, detail="台账记录不存在")
    return {"id": item_id, "kind": kind, "verified": payload.verified}


@router.delete("/structured/{kind}/{item_id}")
def admin_knowledge_structured_delete(
    kind: Literal["metrics", "policies", "drivers"],
    item_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if not store.delete_structured_item(kind, item_id):
        raise HTTPException(status_code=404, detail="台账记录不存在")
    return {"deleted": True, "id": item_id, "kind": kind}
