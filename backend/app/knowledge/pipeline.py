"""行业知识库采集入库流水线与周度定时同步调度器。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import collector, filtering, store
from .collector import RawArticle

log = logging.getLogger("app.knowledge.pipeline")

_sync_lock = asyncio.Lock()
_sync_runtime: dict[str, Any] = {
    "running": False,
    "source_id": "",
    "trigger_mode": "",
    "started_at": "",
    "run_id": None,
}

_backfill_lock = asyncio.Lock()
_backfill_runtime: dict[str, Any] = {
    "running": False,
    "started_at": "",
    "total": 0,
    "done": 0,
    "metrics": 0,
    "policies": 0,
    "drivers": 0,
    "errors": 0,
}


class SyncAlreadyRunningError(RuntimeError):
    """已有采集任务正在执行。"""


class BackfillAlreadyRunningError(RuntimeError):
    """已有结构化补抽任务正在执行。"""


def get_sync_runtime_status() -> dict[str, Any]:
    return dict(_sync_runtime)


def get_backfill_runtime_status() -> dict[str, Any]:
    return dict(_backfill_runtime)


def seconds_until_next_weekly_run(
    weekday: int,
    hour: int,
    minute: int,
    now: datetime | None = None,
) -> float:
    """计算距离下一次每周定时采集（北京时间 CST）的秒数。weekday: 0=周一 .. 6=周日。"""
    cur = now.astimezone(store.CST) if now is not None else store.now_cn()
    wd = max(0, min(6, int(weekday)))
    hr = max(0, min(23, int(hour)))
    mn = max(0, min(59, int(minute)))

    days_ahead = (wd - cur.weekday()) % 7
    target = cur.replace(hour=hr, minute=mn, second=0, microsecond=0) + timedelta(days=days_ahead)
    if target <= cur + timedelta(seconds=5):
        target += timedelta(days=7)
    return max(1.0, (target - cur).total_seconds())


def next_weekly_run_iso(cfg: dict[str, Any] | None = None, now: datetime | None = None) -> str:
    c = cfg or store.get_schedule_config()
    if not c.get("enabled", True):
        return ""
    cur = now.astimezone(store.CST) if now is not None else store.now_cn()
    sec = seconds_until_next_weekly_run(int(c["weekday"]), int(c["hour"]), int(c["minute"]), now=cur)
    return (cur + timedelta(seconds=sec)).isoformat(timespec="seconds")


async def process_raw_article(
    raw: RawArticle,
    *,
    source_id: str,
    source_name: str,
    bypass_filter: bool = False,
    use_llm: bool | None = None,
    override: Path | None = None,
) -> dict[str, Any]:
    """单篇文章去重 -> 两级相关度过滤与摘要提纯 -> 写入 SQLite。"""
    cfg = store.get_schedule_config(override=override)
    llm_enabled = cfg["llm_filter_enabled"] if use_llm is None else bool(use_llm)

    clean_title = (raw.title or "").strip()[:240]
    if not clean_title:
        return {"action": "skipped", "kept": False, "reason": "标题为空", "llm_called": False}

    # 先查重：若已存在且新正文并未明显更完整，直接跳过过滤与 LLM，避免重复消耗额度
    existing = store.article_exists(raw.url, clean_title, override=override)
    plain = (raw.content_text or "").strip()
    md = (raw.content_md or plain).strip()
    if not plain and md:
        plain = collector.markdown_to_plain_text(md)
    incoming_wc = len("".join(plain.split()))
    if existing is not None:
        ex_wc = int(existing.get("word_count") or 0)
        is_richer = incoming_wc >= max(ex_wc + 300, int(ex_wc * 1.5)) and incoming_wc >= 400
        if not is_richer:
            return {
                "action": "duplicate",
                "article_id": existing["id"],
                "kept": existing["status"] == "published",
                "status": existing["status"],
                "title": clean_title,
                "llm_called": False,
            }

    decision = await filtering.evaluate_article(
        clean_title,
        plain or md,
        source_name=source_name,
        use_llm=llm_enabled,
        custom_include=cfg["custom_include_keywords"],
        custom_exclude=cfg["custom_exclude_keywords"],
    )

    if bypass_filter:
        decision.keep = True
        decision.relevance_score = max(decision.relevance_score, 75.0)
        decision.filter_stage = "manual"
        decision.filter_reason = ""

    status = "published" if decision.keep else "filtered"
    action, article_id = store.upsert_article(
        source_id=source_id,
        source_name=source_name,
        channel=raw.channel,
        title=clean_title,
        url=raw.url,
        author=raw.author,
        published_at=raw.published_at,
        category=decision.category,
        provinces=decision.provinces,
        tags=decision.tags,
        summary=decision.summary,
        key_points=decision.key_points,
        content_md=md,
        content_text=plain,
        status=status,
        relevance_score=decision.relevance_score,
        filter_stage=decision.filter_stage,
        filter_reason=decision.filter_reason,
        llm_model=decision.llm_model,
        upgrade_if_richer=True,
        override=override,
    )
    structured_counts = {"metrics": 0, "policies": 0, "drivers": 0}
    if status == "published" and action in {"inserted", "upgraded"} and (
        decision.llm_called or decision.metrics or decision.policy_changes or decision.drivers
    ):
        structured_counts = store.replace_article_structured_data(
            article_id,
            metrics=decision.metrics,
            policy_changes=decision.policy_changes,
            drivers=decision.drivers,
            mark_extracted=decision.llm_called,
            override=override,
        )
    return {
        "action": action,
        "article_id": article_id,
        "kept": decision.keep,
        "status": status,
        "relevance_score": decision.relevance_score,
        "category": decision.category,
        "filter_stage": decision.filter_stage,
        "filter_reason": decision.filter_reason,
        "llm_called": decision.llm_called,
        "structured_counts": structured_counts,
        "title": clean_title,
    }


async def _collect_for_source(
    source: dict[str, Any],
    *,
    weread_cookie: str,
    override: Path | None = None,
) -> tuple[list[RawArticle], int, list[str]]:
    ct = str(source.get("channel_type") or "hybrid")
    if ct == "manual":
        return [], 0, []

    def _exists(url: str, title: str) -> bool:
        return store.article_exists(url, title, override=override) is not None

    collected: list[RawArticle] = []
    skipped_dup = 0
    errors: list[str] = []

    if ct in {"hybrid", "website"}:
        arts, sk, errs = await collector.collect_website_source(source, existing_checker=_exists)
        collected.extend(arts)
        skipped_dup += sk
        errors.extend(errs)

    if ct in {"hybrid", "rss"}:
        arts, sk, errs = await collector.collect_rss_source(source, existing_checker=_exists)
        collected.extend(arts)
        skipped_dup += sk
        errors.extend(errs)

    if ct in {"hybrid", "weread_mp"}:
        arts, sk, errs = await collector.collect_weread_mp_source(
            source,
            weread_cookie,
            existing_checker=_exists,
        )
        collected.extend(arts)
        skipped_dup += sk
        errors.extend(errs)

    if ct in {"hybrid", "tavily_wechat"}:
        arts, sk, errs = await collector.collect_tavily_source(source, existing_checker=_exists)
        collected.extend(arts)
        skipped_dup += sk
        errors.extend(errs)

    return collected, skipped_dup, errors


async def run_sync(
    source_id: str = "all",
    *,
    trigger_mode: str = "manual",
    override: Path | None = None,
) -> dict[str, Any]:
    """执行全量或单源采集与过滤入库任务（单锁互斥，记录完整审计日志）。"""
    store.initialize(override)
    if _sync_lock.locked():
        raise SyncAlreadyRunningError("当前已有行业知识库采集任务在运行，请稍后再试")

    async with _sync_lock:
        target_id = (source_id or "all").strip() or "all"
        if target_id == "all":
            sources = [
                s for s in store.list_sources(enabled_only=True, override=override)
                if s.get("channel_type") != "manual"
            ]
        else:
            src = store.get_source(target_id, override=override)
            if not src:
                raise ValueError(f"未找到信息源：{target_id}")
            sources = [src]

        run_id = store.start_sync_run(target_id, trigger_mode=trigger_mode, override=override)
        _sync_runtime.update(
            {
                "running": True,
                "source_id": target_id,
                "trigger_mode": trigger_mode,
                "started_at": store.now_iso(),
                "run_id": run_id,
            }
        )

        total_scanned = 0
        total_kept = 0
        total_filtered = 0
        total_dups = 0
        total_errors = 0
        total_llm = 0
        details: list[dict[str, Any]] = []
        weread_cookie = store.get_setting("weread_cookie", "", override=override).strip()

        try:
            for src in sources:
                sid = str(src["id"])
                sname = str(src["name"])
                src_kept = 0
                src_filt = 0
                src_dups = 0
                src_errs: list[str] = []

                try:
                    raw_articles, pre_dups, collect_errs = await _collect_for_source(
                        src,
                        weread_cookie=weread_cookie,
                        override=override,
                    )
                    src_dups += pre_dups
                    src_errs.extend(collect_errs)

                    for raw in raw_articles:
                        total_scanned += 1
                        try:
                            res = await process_raw_article(
                                raw,
                                source_id=sid,
                                source_name=sname,
                                override=override,
                            )
                            if res.get("llm_called"):
                                total_llm += 1
                            act = res.get("action")
                            if act == "duplicate":
                                src_dups += 1
                            elif act in {"inserted", "upgraded"}:
                                if res.get("kept"):
                                    src_kept += 1
                                else:
                                    src_filt += 1
                        except Exception as exc:
                            src_errs.append(f"处理文章失败 ({raw.title[:30]}): {exc}")
                except Exception as exc:
                    src_errs.append(str(exc))

                total_kept += src_kept
                total_filtered += src_filt
                total_dups += src_dups
                total_errors += len(src_errs)

                store.update_source_sync_state(
                    sid,
                    last_error="; ".join(src_errs[:2]) if src_errs else "",
                    override=override,
                )
                details.append(
                    {
                        "source_id": sid,
                        "source_name": sname,
                        "kept": src_kept,
                        "filtered": src_filt,
                        "duplicates": src_dups,
                        "errors": src_errs[:4],
                    }
                )

            final_status = "ok"
            if total_errors > 0 and total_kept == 0 and total_filtered == 0 and total_dups == 0:
                final_status = "error"
            elif total_errors > 0:
                final_status = "partial"

            msg = f"完成 {len(sources)} 个信息源：收录 {total_kept} 篇，过滤 {total_filtered} 篇，去重 {total_dups} 篇"
            if total_errors:
                msg += f"，异常 {total_errors} 条"

            store.finish_sync_run(
                run_id,
                status=final_status,
                scanned=total_scanned + total_dups,
                kept=total_kept,
                filtered=total_filtered,
                duplicates=total_dups,
                errors=total_errors,
                llm_calls=total_llm,
                message=msg,
                details=details,
                override=override,
            )
            log.info("行业知识库采集完成 (run=%s, mode=%s): %s", run_id, trigger_mode, msg)
            return {
                "run_id": run_id,
                "status": final_status,
                "scanned": total_scanned + total_dups,
                "kept": total_kept,
                "filtered": total_filtered,
                "duplicates": total_dups,
                "errors": total_errors,
                "llm_calls": total_llm,
                "message": msg,
                "details": details,
            }
        except Exception as exc:
            store.finish_sync_run(
                run_id,
                status="error",
                scanned=total_scanned,
                kept=total_kept,
                filtered=total_filtered,
                duplicates=total_dups,
                errors=total_errors + 1,
                llm_calls=total_llm,
                message=f"采集异常中止: {exc}",
                details=details,
                override=override,
            )
            raise
        finally:
            _sync_runtime.update(
                {
                    "running": False,
                    "source_id": "",
                    "trigger_mode": "",
                    "started_at": "",
                    "run_id": None,
                }
            )


async def backfill_structured_data(
    *,
    limit: int = 100,
    force: bool = False,
    override: Path | None = None,
) -> dict[str, Any]:
    """批量补抽已收录文章的三类半结构化台账（电价指标 / 政策变动 / 气象×电价归因）。"""
    store.initialize(override)
    if _backfill_lock.locked():
        raise BackfillAlreadyRunningError("当前已有结构化台账补抽任务正在执行，请稍候")

    async with _backfill_lock:
        articles = store.list_articles_pending_extraction(limit=limit, force=force, override=override)
        _backfill_runtime.update(
            {
                "running": True,
                "started_at": store.now_iso(),
                "total": len(articles),
                "done": 0,
                "metrics": 0,
                "policies": 0,
                "drivers": 0,
                "errors": 0,
            }
        )
        processed = 0
        m_total = 0
        p_total = 0
        d_total = 0
        errors: list[str] = []

        try:
            for art in articles:
                art_id = int(art["id"])
                title = str(art.get("title") or "")
                body = str(art.get("content_text") or art.get("content_md") or "")
                res = await filtering.extract_structured_only(
                    title,
                    body,
                    source_name=str(art.get("source_name") or ""),
                )
                if res.get("llm_called"):
                    counts = store.replace_article_structured_data(
                        art_id,
                        metrics=res["metrics"],
                        policy_changes=res["policy_changes"],
                        drivers=res["drivers"],
                        mark_extracted=True,
                        override=override,
                    )
                    processed += 1
                    m_total += counts["metrics"]
                    p_total += counts["policies"]
                    d_total += counts["drivers"]
                else:
                    err = res.get("error") or "LLM 未返回有效结果"
                    errors.append(f"#{art_id} {title[:24]}: {err}")
                    if err == "未配置 LLM 模型":
                        break

                _backfill_runtime.update(
                    {
                        "done": processed + len(errors),
                        "metrics": m_total,
                        "policies": p_total,
                        "drivers": d_total,
                        "errors": len(errors),
                    }
                )
            log.info(
                "行业知识库结构化补抽完成：总计 %d 篇，成功 %d 篇（指标 %d / 政策 %d / 归因 %d），异常 %d",
                len(articles),
                processed,
                m_total,
                p_total,
                d_total,
                len(errors),
            )
            return {
                "total": len(articles),
                "processed": processed,
                "metrics": m_total,
                "policies": p_total,
                "drivers": d_total,
                "errors": len(errors),
                "error_samples": errors[:8],
            }
        finally:
            _backfill_runtime.update(
                {
                    "running": False,
                    "started_at": "",
                }
            )


async def knowledge_sync_loop() -> None:
    """Worker 后台周度定时任务：默认每周一 06:30（北京时间）执行一次全源采集。"""
    store.initialize()
    interrupted = store.mark_interrupted_runs()
    if interrupted:
        log.warning("行业知识库启动恢复：已将 %d 条遗留 running 任务标记为 interrupted", interrupted)

    while True:
        cfg = store.get_schedule_config()
        if not cfg.get("enabled", True):
            await asyncio.sleep(1800)
            continue

        wait_sec = seconds_until_next_weekly_run(
            int(cfg["weekday"]),
            int(cfg["hour"]),
            int(cfg["minute"]),
        )
        # 分段休眠（每小时重读一次配置），管理端修改周几/时间后无需重启 worker 即可生效
        if wait_sec > 3600:
            await asyncio.sleep(3600)
            continue

        log.info(
            "行业知识库周度定时采集已排程：约 %.0f 秒后触发（周%d %02d:%02d CST）",
            wait_sec,
            int(cfg["weekday"]) + 1,
            int(cfg["hour"]),
            int(cfg["minute"]),
        )
        await asyncio.sleep(wait_sec)

        cfg_now = store.get_schedule_config()
        if not cfg_now.get("enabled", True):
            continue
        try:
            await run_sync("all", trigger_mode="scheduled")
        except SyncAlreadyRunningError:
            log.info("周度定时采集触发时已有手动任务运行，跳过本轮")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("行业知识库周度定时采集失败")
        await asyncio.sleep(65)
