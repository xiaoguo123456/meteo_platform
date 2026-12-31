"""网站轻量访问埋点（PV/UV/渠道/模块）与管理员运营后台接口。"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from .analytics_attr import (
    CHANNEL_LABELS,
    SEARCH_HOSTS,
    SEARCH_UTM_EXACT,
    SEARCH_UTM_PREFIXES,
    SELF_HOSTS,
    SEO_PAGE_LABELS,
    VALID_PAGES,
    classify_channel as _classify_channel,
    is_internal_or_ip_host,
    is_search_utm as _is_search_utm,
)
from .build_info import build_info
from .ensemble_china import ensemble_status
from .forecast_cache import read_public_status
from .open_api import service as open_api_service
from .open_api import store as open_api_store
from .price import store as price_store
from .vpp import auth as vpp_auth
from .vpp import store as vpp_store

router = APIRouter()

SHANGHAI_TZ = timezone(timedelta(hours=8))
_initialized: set[Path] = set()
_last_prune_day: str = ""
_prune_lock = threading.Lock()

BOT_KEYWORDS = (
    "bot",
    "spider",
    "crawler",
    "slurp",
    "mediapartners",
    "bingpreview",
    "curl/",
    "wget/",
    "python-httpx",
    "python-requests",
    "python-urllib",
    "aiohttp",
    "go-http-client",
    "okhttp",
    "apache-httpclient",
    "node-fetch",
    "undici",
    "headlesschrome",
    "playwright",
    "puppeteer",
    "selenium",
    "phantomjs",
    "scrapy",
    "prerender",
    "lighthouse",
    "uptimerobot",
    "pingdom",
    "statuscake",
    "monitoring",
    "bytespider",
    "gptbot",
    "claudebot",
    "censys",
    "zgrab",
    "masscan",
    "nmap",
)


def _now_cn() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _today_cn() -> str:
    return _now_cn().strftime("%Y-%m-%d")


def _day_range(days: int) -> list[str]:
    today = _now_cn().date()
    return [(today - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]


def _iso_to_cn_day(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
    except ValueError:
        return iso_str[:10] if len(iso_str) >= 10 else None


def initialize() -> None:
    vpp_store.initialize()
    open_api_store.initialize()
    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    if target in _initialized and target.exists():
        return
    with vpp_store.db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS site_pv_daily (
                day TEXT NOT NULL,
                page TEXT NOT NULL,
                channel TEXT NOT NULL,
                device TEXT NOT NULL,
                pv INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, page, channel, device)
            );
            CREATE INDEX IF NOT EXISTS idx_site_pv_day ON site_pv_daily(day);

            CREATE TABLE IF NOT EXISTS site_uv_daily (
                day TEXT NOT NULL,
                visitor_hash TEXT NOT NULL,
                first_page TEXT NOT NULL,
                channel TEXT NOT NULL,
                device TEXT NOT NULL,
                pv INTEGER NOT NULL DEFAULT 1,
                last_seen TEXT NOT NULL,
                entered_app INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, visitor_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_site_uv_day ON site_uv_daily(day);

            CREATE TABLE IF NOT EXISTS site_referer_daily (
                day TEXT NOT NULL,
                host TEXT NOT NULL,
                pv INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, host)
            );
            CREATE INDEX IF NOT EXISTS idx_site_ref_day ON site_referer_daily(day);
            """
        )
        uv_cols = {r[1] for r in c.execute("PRAGMA table_info(site_uv_daily)")}
        if "entered_app" not in uv_cols:
            c.execute("ALTER TABLE site_uv_daily ADD COLUMN entered_app INTEGER NOT NULL DEFAULT 0")
    _initialized.add(target)


def _is_bot(ua: str) -> bool:
    if not ua or len(ua) < 8:
        return True
    low = ua.lower()
    return any(k in low for k in BOT_KEYWORDS)


def _classify_device(ua: str, screen_width: int | None) -> str:
    low = ua.lower()
    if any(k in low for k in ("mobile", "android", "iphone", "ipad", "ipod", "harmonyos")):
        return "mobile"
    if isinstance(screen_width, int) and 0 < screen_width < 768:
        return "mobile"
    return "desktop"


def _maybe_prune(day: str) -> None:
    global _last_prune_day
    if _last_prune_day == day:
        return
    with _prune_lock:
        if _last_prune_day == day:
            return
        cutoff = (_now_cn().date() - timedelta(days=90)).isoformat()
        try:
            with vpp_store.db() as c:
                c.execute("DELETE FROM site_uv_daily WHERE day < ?", (cutoff,))
            _last_prune_day = day
        except Exception:
            pass


_MAX_PV_BODY_BYTES = 4096


def _persist_pageview(
    day: str,
    page: str,
    channel: str,
    device: str,
    visitor_hash: str,
    now_iso: str,
    entered_app: int,
    ref_host: str,
) -> None:
    initialize()
    try:
        with vpp_store.db() as c:
            c.execute(
                """
                INSERT INTO site_pv_daily(day, page, channel, device, pv)
                VALUES(?, ?, ?, ?, 1)
                ON CONFLICT(day, page, channel, device)
                DO UPDATE SET pv = pv + 1
                """,
                (day, page, channel, device),
            )
            c.execute(
                """
                INSERT INTO site_uv_daily(day, visitor_hash, first_page, channel, device, pv, last_seen, entered_app)
                VALUES(?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(day, visitor_hash)
                DO UPDATE SET
                    pv = pv + 1,
                    last_seen = excluded.last_seen,
                    entered_app = CASE WHEN site_uv_daily.entered_app = 1 OR excluded.entered_app = 1 THEN 1 ELSE 0 END
                """,
                (day, visitor_hash, page, channel, device, now_iso, entered_app),
            )
            if ref_host and channel in ("referral", "search", "wechat"):
                c.execute(
                    """
                    INSERT INTO site_referer_daily(day, host, pv)
                    VALUES(?, ?, 1)
                    ON CONFLICT(day, host)
                    DO UPDATE SET pv = pv + 1
                    """,
                    (day, ref_host),
                )
    except Exception:
        pass
    _maybe_prune(day)


@router.post("/api/analytics/pv", status_code=204)
async def record_pageview(request: Request) -> Response:
    """前端无阻塞页面浏览埋点（支持 sendBeacon text/plain 或 JSON）。"""
    import asyncio

    ua = request.headers.get("user-agent", "")
    if _is_bot(ua):
        return Response(status_code=204)

    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > _MAX_PV_BODY_BYTES:
        return Response(status_code=204)

    body_bytes = (await request.body())[:_MAX_PV_BODY_BYTES]
    payload: dict[str, Any] = {}
    if body_bytes:
        try:
            parsed = json.loads(body_bytes.decode("utf-8", errors="ignore"))
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = {}

    page = str(payload.get("page") or "home").strip().lower()
    if page not in VALID_PAGES:
        return Response(status_code=204)

    # 仅使用前端传入的外部 referrer，绝不回退读 HTTP Referer 头（那是当前站内页面自身，会把 IP/内网访问误记为外链）。
    referrer = str(payload.get("referrer") or "").strip()[:512]
    source = str(payload.get("source") or "").strip()[:64]
    screen_width = payload.get("screen_width")
    if not isinstance(screen_width, int):
        screen_width = None

    request_host = request.headers.get("host") or ""
    channel, ref_host = _classify_channel(ua, referrer, source, request_host=request_host)
    device = _classify_device(ua, screen_width)
    entered_app = 0 if page.startswith("seo-") else 1
    day = _today_cn()
    ip = vpp_auth.client_ip(request)
    visitor_hash = hashlib.sha256(f"{day}|{ip}|{ua[:120]}|qc-pv-v1".encode("utf-8")).hexdigest()[:24]
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    await asyncio.to_thread(
        _persist_pageview,
        day,
        page,
        channel,
        device,
        visitor_hash,
        now_iso,
        entered_app,
        ref_host,
    )
    return Response(status_code=204)


@router.get("/api/admin/overview")
def admin_overview(
    response: Response,
    days: int = Query(14, ge=7, le=90),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    initialize()
    day_list = _day_range(days)
    start_day = day_list[0]
    today = day_list[-1]
    yesterday = day_list[-2] if len(day_list) >= 2 else today
    week_start = day_list[-7] if len(day_list) >= 7 else start_day
    now_iso = datetime.now(timezone.utc).isoformat()

    with vpp_store.db() as c:
        pv_rows = c.execute(
            "SELECT day, SUM(pv) AS pv FROM site_pv_daily WHERE day >= ? GROUP BY day",
            (start_day,),
        ).fetchall()
        uv_rows = c.execute(
            "SELECT day, COUNT(*) AS uv FROM site_uv_daily WHERE day >= ? GROUP BY day",
            (start_day,),
        ).fetchall()
        api_rows = c.execute(
            """
            SELECT day, SUM(request_count) AS calls, SUM(error_count) AS errs
            FROM api_usage_daily WHERE day >= ? GROUP BY day
            """,
            (start_day,),
        ).fetchall()
        user_rows = c.execute(
            "SELECT id, created_at, signup_channel, signup_source, signup_landing_page FROM users"
        ).fetchall()
        seo_uv_rows = c.execute(
            """
            SELECT first_page, COUNT(*) AS uv, COALESCE(SUM(entered_app), 0) AS entered_uv
            FROM site_uv_daily
            WHERE day >= ? AND first_page LIKE 'seo-%'
            GROUP BY first_page
            """,
            (start_day,),
        ).fetchall()
        active_sessions = c.execute(
            "SELECT COUNT(DISTINCT user_id) FROM sessions WHERE expires_at > ?",
            (now_iso,),
        ).fetchone()[0]
        total_plants = c.execute("SELECT COUNT(*) FROM plants").fetchone()[0]
        users_with_plants = c.execute("SELECT COUNT(DISTINCT user_id) FROM plants").fetchone()[0]
        users_with_api = c.execute("SELECT COUNT(DISTINCT user_id) FROM api_usage_daily").fetchone()[0]
        period_uv_total = c.execute(
            "SELECT COUNT(*) FROM site_uv_daily WHERE day >= ?",
            (start_day,),
        ).fetchone()[0]
        period_pv_total = c.execute(
            "SELECT COALESCE(SUM(pv), 0) FROM site_pv_daily WHERE day >= ?",
            (start_day,),
        ).fetchone()[0]

        channel_rows = c.execute(
            "SELECT channel, SUM(pv) AS pv FROM site_pv_daily WHERE day >= ? GROUP BY channel ORDER BY pv DESC",
            (start_day,),
        ).fetchall()
        device_rows = c.execute(
            "SELECT device, SUM(pv) AS pv FROM site_pv_daily WHERE day >= ? GROUP BY device ORDER BY pv DESC",
            (start_day,),
        ).fetchall()
        page_rows = c.execute(
            "SELECT page, SUM(pv) AS pv FROM site_pv_daily WHERE day >= ? GROUP BY page ORDER BY pv DESC",
            (start_day,),
        ).fetchall()
        ref_rows = c.execute(
            """
            SELECT host, SUM(pv) AS pv FROM site_referer_daily
            WHERE day >= ? GROUP BY host ORDER BY pv DESC LIMIT 50
            """,
            (start_day,),
        ).fetchall()

    pv_map = {r["day"]: int(r["pv"]) for r in pv_rows}
    uv_map = {r["day"]: int(r["uv"]) for r in uv_rows}
    api_map = {r["day"]: (int(r["calls"]), int(r["errs"])) for r in api_rows}

    signup_map: dict[str, int] = {}
    signup_channel_counts: dict[str, int] = {}
    signup_source_counts: dict[str, int] = {}
    seo_signups_period: dict[str, int] = {}
    seo_signups_total: dict[str, int] = {}
    period_signups_total = 0
    for u in user_rows:
        d = _iso_to_cn_day(u["created_at"])
        lp = (u["signup_landing_page"] or "").strip()
        ch = (u["signup_channel"] or "").strip()
        src = (u["signup_source"] or "").strip()
        if lp in SEO_PAGE_LABELS:
            seo_signups_total[lp] = seo_signups_total.get(lp, 0) + 1
        if d:
            signup_map[d] = signup_map.get(d, 0) + 1
            if d >= start_day:
                period_signups_total += 1
                ch_key = ch or "unknown"
                signup_channel_counts[ch_key] = signup_channel_counts.get(ch_key, 0) + 1
                if src:
                    signup_source_counts[src] = signup_source_counts.get(src, 0) + 1
                if lp in SEO_PAGE_LABELS:
                    seo_signups_period[lp] = seo_signups_period.get(lp, 0) + 1

    series = []
    for d in day_list:
        calls, errs = api_map.get(d, (0, 0))
        series.append(
            {
                "day": d,
                "pv": pv_map.get(d, 0),
                "uv": uv_map.get(d, 0),
                "signups": signup_map.get(d, 0),
                "api_calls": calls,
                "api_errors": errs,
            }
        )

    week_signups = sum(cnt for d, cnt in signup_map.items() if d >= week_start)
    today_api, _ = api_map.get(today, (0, 0))
    yesterday_api, _ = api_map.get(yesterday, (0, 0))

    channels = [
        {
            "key": r["channel"],
            "label": CHANNEL_LABELS.get(r["channel"], r["channel"]),
            "pv": int(r["pv"]),
            "share": round(int(r["pv"]) / period_pv_total * 100, 1) if period_pv_total else 0.0,
        }
        for r in channel_rows
    ]
    devices = [
        {
            "key": r["device"],
            "label": "移动端" if r["device"] == "mobile" else "桌面端",
            "pv": int(r["pv"]),
            "share": round(int(r["pv"]) / period_pv_total * 100, 1) if period_pv_total else 0.0,
        }
        for r in device_rows
    ]
    pages = [
        {
            "key": r["page"],
            "label": VALID_PAGES.get(r["page"], r["page"]),
            "pv": int(r["pv"]),
            "share": round(int(r["pv"]) / period_pv_total * 100, 1) if period_pv_total else 0.0,
        }
        for r in page_rows
    ]
    page_pv_map = {r["page"]: int(r["pv"]) for r in page_rows}
    seo_uv_map = {r["first_page"]: (int(r["uv"]), int(r["entered_uv"])) for r in seo_uv_rows}
    seo_conversion = sorted(
        [
            {
                "page": page_key,
                "label": label,
                "pv": page_pv_map.get(page_key, 0),
                "landing_uv": seo_uv_map.get(page_key, (0, 0))[0],
                "entered_app_uv": seo_uv_map.get(page_key, (0, 0))[1],
                "enter_rate": (
                    round(seo_uv_map[page_key][1] / seo_uv_map[page_key][0] * 100, 1)
                    if page_key in seo_uv_map and seo_uv_map[page_key][0]
                    else 0.0
                ),
                "signups": seo_signups_period.get(page_key, 0),
                "signups_total": seo_signups_total.get(page_key, 0),
            }
            for page_key, label in SEO_PAGE_LABELS.items()
        ],
        key=lambda x: (x["pv"], x["landing_uv"]),
        reverse=True,
    )
    signup_channels = sorted(
        [
            {
                "key": key,
                "label": CHANNEL_LABELS.get(key, "未记录（历史）"),
                "count": cnt,
                "share": round(cnt / period_signups_total * 100, 1) if period_signups_total else 0.0,
            }
            for key, cnt in signup_channel_counts.items()
        ],
        key=lambda x: x["count"],
        reverse=True,
    )
    signup_sources = sorted(
        [{"source": src, "count": cnt} for src, cnt in signup_source_counts.items()],
        key=lambda x: x["count"],
        reverse=True,
    )[:8]
    referrers = [
        {"host": r["host"], "pv": int(r["pv"])}
        for r in ref_rows
        if r["host"].startswith("utm:") or not is_internal_or_ip_host(r["host"])
    ][:10]

    return {
        "days": days,
        "today": today,
        "kpis": {
            "today_pv": pv_map.get(today, 0),
            "yesterday_pv": pv_map.get(yesterday, 0),
            "today_uv": uv_map.get(today, 0),
            "yesterday_uv": uv_map.get(yesterday, 0),
            "total_users": len(user_rows),
            "today_signups": signup_map.get(today, 0),
            "week_signups": week_signups,
            "today_api_calls": today_api,
            "yesterday_api_calls": yesterday_api,
            "active_sessions": int(active_sessions),
            "total_plants": int(total_plants),
            "period_pv": int(period_pv_total),
            "period_uv": int(period_uv_total),
        },
        "series": series,
        "channels": channels,
        "devices": devices,
        "pages": pages,
        "referrers": referrers,
        "seo_conversion": seo_conversion,
        "signup_channels": signup_channels,
        "signup_sources": signup_sources,
        "funnel": [
            {"label": f"近 {days} 天访客（人次）", "value": int(period_uv_total)},
            {"label": f"近 {days} 天新增注册", "value": int(period_signups_total)},
            {"label": "累计注册用户", "value": len(user_rows)},
            {"label": "已调用气象 API 用户", "value": int(users_with_api)},
            {"label": "已创建虚拟电厂用户", "value": int(users_with_plants)},
        ],
    }


@router.get("/api/admin/users")
def admin_users(
    response: Response,
    q: str = Query("", max_length=120),
    token_status: str = Query("", pattern="^(|active|revoked|none)$"),
    sort: str = Query("recent", pattern="^(recent|api|active)$"),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(20, ge=1, le=100),
    limit: Optional[int] = Query(None, ge=1, le=500),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    initialize()
    today = _today_cn()
    now_iso = datetime.now(timezone.utc).isoformat()
    q_clean = q.strip().lower()

    with vpp_store.db() as c:
        rows = c.execute(
            """
            SELECT
                u.id,
                u.email,
                u.created_at,
                u.signup_channel,
                u.signup_source,
                u.signup_landing_page,
                (SELECT COUNT(*) FROM plants p WHERE p.user_id = u.id) AS plants_count,
                (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id AND s.expires_at > ?) AS active_sessions,
                (SELECT MAX(s.created_at) FROM sessions s WHERE s.user_id = u.id) AS last_login_at,
                (SELECT k.id FROM api_keys k WHERE k.user_id = u.id ORDER BY (k.scope = 'all') DESC, k.id DESC LIMIT 1) AS token_id,
                (SELECT k.status FROM api_keys k WHERE k.user_id = u.id ORDER BY (k.scope = 'all') DESC, k.id DESC LIMIT 1) AS token_status,
                (SELECT k.last_used_at FROM api_keys k WHERE k.user_id = u.id ORDER BY (k.scope = 'all') DESC, k.id DESC LIMIT 1) AS token_last_used_at,
                (SELECT k.rpm_limit FROM api_keys k WHERE k.user_id = u.id ORDER BY (k.scope = 'all') DESC, k.id DESC LIMIT 1) AS rpm_limit,
                (SELECT k.daily_limit FROM api_keys k WHERE k.user_id = u.id ORDER BY (k.scope = 'all') DESC, k.id DESC LIMIT 1) AS daily_limit,
                (SELECT COALESCE(SUM(d.request_count), 0) FROM api_usage_daily d WHERE d.user_id = u.id) AS api_calls_total,
                (SELECT COALESCE(SUM(d.request_count), 0) FROM api_usage_daily d WHERE d.user_id = u.id AND d.day = ?) AS api_calls_today
            FROM users u
            ORDER BY u.id DESC
            """,
            (now_iso, today),
        ).fetchall()

    summary = {
        "total_users": len(rows),
        "active_tokens": 0,
        "custom_quota": 0,
        "total_plants": 0,
    }
    items = []
    for r in rows:
        email = r["email"]
        ch = (r["signup_channel"] or "").strip()
        ch_label = CHANNEL_LABELS.get(ch, "未记录") if ch else "未记录"
        src = (r["signup_source"] or "").strip()
        lp = (r["signup_landing_page"] or "").strip()
        lp_label = VALID_PAGES.get(lp, lp) if lp else ""
        t_status = r["token_status"] or "none"
        raw_rpm = int(r["rpm_limit"]) if r["rpm_limit"] is not None else 0
        raw_daily = int(r["daily_limit"]) if r["daily_limit"] is not None else 0
        plants_cnt = int(r["plants_count"])

        if t_status == "active":
            summary["active_tokens"] += 1
        if raw_rpm != 0 or raw_daily != 0:
            summary["custom_quota"] += 1
        summary["total_plants"] += plants_cnt

        if token_status and t_status != token_status:
            continue
        if q_clean:
            haystack = " ".join((email, ch, ch_label, src, lp, lp_label)).lower()
            if q_clean not in haystack:
                continue
        last_active = max(
            [x for x in (r["token_last_used_at"], r["last_login_at"], r["created_at"]) if x],
            default=r["created_at"],
        )
        is_adm = vpp_auth.is_admin_email(email)
        eff_rpm, eff_daily = open_api_store._effective_token_limits(raw_rpm, raw_daily, is_admin=is_adm)
        items.append(
            {
                "id": int(r["id"]),
                "email": email,
                "is_admin": is_adm,
                "created_at": r["created_at"],
                "last_active_at": last_active,
                "signup_channel": ch,
                "signup_channel_label": ch_label,
                "signup_source": src,
                "signup_landing_page": lp,
                "signup_landing_label": lp_label,
                "plants_count": plants_cnt,
                "active_sessions": int(r["active_sessions"]),
                "token_id": int(r["token_id"]) if r["token_id"] is not None else None,
                "token_status": t_status,
                "token_last_used_at": r["token_last_used_at"],
                "rpm_limit": raw_rpm,
                "daily_limit": raw_daily,
                "effective_rpm_limit": eff_rpm,
                "effective_daily_limit": eff_daily,
                "api_calls_total": int(r["api_calls_total"]),
                "api_calls_today": int(r["api_calls_today"]),
            }
        )

    if sort == "api":
        items.sort(key=lambda x: (x["api_calls_total"], x["id"]), reverse=True)
    elif sort == "active":
        items.sort(key=lambda x: (x["last_active_at"] or "", x["id"]), reverse=True)
    else:
        items.sort(key=lambda x: x["id"], reverse=True)

    effective_size = limit if limit is not None else page_size
    total = len(items)
    total_pages = max(1, (total + effective_size - 1) // effective_size)
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * effective_size
    paged_items = items[start : start + effective_size]

    return {
        "total": total,
        "page": safe_page,
        "page_size": effective_size,
        "total_pages": total_pages,
        "summary": summary,
        "items": paged_items,
    }


class TokenStatusPayload(BaseModel):
    status: str


class UserQuotaPayload(BaseModel):
    rpm_limit: int = Field(ge=-1, le=100000, description="每分钟限额：0=恢复系统默认，-1=不限流，正数=自定义 RPM")
    daily_limit: int = Field(ge=-1, le=10000000, description="每日限额：0=恢复系统默认，-1=不限流，正数=自定义日限额")


@router.post("/api/admin/users/{user_id}/quota")
def admin_set_user_quota(
    user_id: int,
    payload: UserQuotaPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员按用户单独调整 API Token 速率与日限额（如为重度开发者/企业用户免费扩容）。"""
    vpp_auth.private(response)
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        has_key = c.execute(
            "SELECT id FROM api_keys WHERE user_id = ? AND status != 'revoked' LIMIT 1",
            (user_id,),
        ).fetchone()
    if not has_key:
        open_api_store.get_or_create_user_token(user_id)
    with vpp_store.db() as c:
        c.execute(
            "UPDATE api_keys SET rpm_limit = ?, daily_limit = ? WHERE user_id = ? AND status != 'revoked'",
            (payload.rpm_limit, payload.daily_limit, user_id),
        )
    open_api_store.invalidate_tile_token_cache()
    eff_rpm, eff_daily = open_api_store._effective_token_limits(
        payload.rpm_limit,
        payload.daily_limit,
        is_admin=vpp_auth.is_admin_email(row["email"]),
    )
    return {
        "ok": True,
        "user_id": user_id,
        "email": row["email"],
        "rpm_limit": payload.rpm_limit,
        "daily_limit": payload.daily_limit,
        "effective_rpm_limit": eff_rpm,
        "effective_daily_limit": eff_daily,
    }


class PasswordResetPayload(BaseModel):
    password: Optional[str] = Field(default=None, max_length=128)


_TEMP_PWD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


@router.post("/api/admin/users/{user_id}/reset-password")
def admin_reset_user_password(
    user_id: int,
    payload: PasswordResetPayload,
    response: Response,
    admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员重置指定用户密码（留空自动生成 12 位临时密码，并清空其现有登录会话）。"""
    vpp_auth.private(response)
    custom = (payload.password or "").strip()
    if custom:
        if len(custom) < 8:
            raise HTTPException(422, "新密码至少 8 位")
        new_password = custom
    else:
        new_password = "".join(secrets.choice(_TEMP_PWD_ALPHABET) for _ in range(12))

    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        if user_id != admin["id"] and vpp_auth.is_admin_email(row["email"]):
            raise HTTPException(400, "不能重置其他管理员账号的密码")
        c.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (vpp_auth.hash_password(new_password), user_id),
        )
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    return {
        "ok": True,
        "user_id": user_id,
        "email": row["email"],
        "temporary_password": new_password,
        "sessions_cleared": True,
    }


@router.post("/api/admin/users/{user_id}/token-status")
def admin_set_token_status(
    user_id: int,
    payload: TokenStatusPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if payload.status not in ("active", "revoked"):
        raise HTTPException(422, "status 仅支持 active 或 revoked")
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            "SELECT id FROM api_keys WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "该用户尚未生成 API Token")
        if payload.status == "revoked":
            c.execute("UPDATE api_keys SET status = 'revoked' WHERE user_id = ?", (user_id,))
        else:
            c.execute("UPDATE api_keys SET status = 'active' WHERE id = ?", (row["id"],))
    open_api_store.invalidate_tile_token_cache()
    return {"ok": True, "user_id": user_id, "token_id": int(row["id"]), "status": payload.status}


@router.delete("/api/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    response: Response,
    admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if user_id == admin["id"]:
        raise HTTPException(400, "不能删除当前管理员账号")
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        if vpp_auth.is_admin_email(row["email"]):
            raise HTTPException(400, "不能删除管理员账号")
        c.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return {"ok": True, "deleted_user_id": user_id, "email": row["email"]}


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _query_api_request_logs(
    c: Any,
    *,
    cutoff_iso: str,
    errors_only: bool = False,
    client_type: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    clauses = ["l.created_at >= ?"]
    params: list[Any] = [cutoff_iso]
    if errors_only:
        clauses.append("l.status_code >= 400")
    ct_clean = (client_type or "").strip().lower()
    if ct_clean in ("rest", "tile", "cli", "mcp"):
        clauses.append("l.client_type = ?")
        params.append(ct_clean)
    q_clean = q.strip().lower()
    if q_clean:
        like_pat = f"%{_escape_like(q_clean)}%"
        clauses.append(
            "("
            "LOWER(u.email) LIKE ? ESCAPE '\\' OR "
            "LOWER(l.endpoint) LIKE ? ESCAPE '\\' OR "
            "LOWER(l.params_summary) LIKE ? ESCAPE '\\' OR "
            "LOWER(l.client_type) LIKE ? ESCAPE '\\' OR "
            "CAST(l.status_code AS TEXT) LIKE ? ESCAPE '\\'"
            ")"
        )
        params.extend([like_pat] * 5)

    where_sql = " AND ".join(clauses)
    total = int(
        c.execute(
            f"SELECT COUNT(*) FROM api_request_logs l JOIN users u ON u.id = l.user_id WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(max(1, page), total_pages)
    offset = (safe_page - 1) * page_size

    rows = c.execute(
        f"""
        SELECT l.id, u.email, l.endpoint, l.params_summary, l.status_code,
               l.latency_ms, l.cache_hit, l.client_type, l.created_at
        FROM api_request_logs l
        JOIN users u ON u.id = l.user_id
        WHERE {where_sql}
        ORDER BY l.id DESC
        LIMIT ? OFFSET ?
        """,
        (*params, page_size, offset),
    ).fetchall()

    items = [
        {
            "id": int(r["id"]),
            "email": r["email"],
            "endpoint": r["endpoint"] or "unknown",
            "params_summary": r["params_summary"],
            "status_code": int(r["status_code"]),
            "latency_ms": int(r["latency_ms"]),
            "cache_hit": bool(r["cache_hit"]),
            "client_type": r["client_type"] or "rest",
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    pagination = {
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }
    return items, pagination


@router.get("/api/admin/api-stats")
def admin_api_stats(
    response: Response,
    days: int = Query(14, ge=7, le=90),
    errors_only: bool = Query(False),
    client_type: str = Query("", max_length=20),
    q: str = Query("", max_length=120),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    initialize()
    open_api_store.flush_tile_usage_buffers()
    open_api_store.maybe_prune_request_logs()
    day_list = _day_range(days)
    start_day = day_list[0]
    cutoff_iso = (_now_cn() - timedelta(days=days)).astimezone(timezone.utc).isoformat()

    with vpp_store.db() as c:
        daily_rows = c.execute(
            """
            SELECT day,
                   SUM(request_count) AS calls,
                   SUM(tile_count) AS tile_calls,
                   SUM(error_count) AS errs,
                   SUM(cache_hit_count) AS hits
            FROM api_usage_daily
            WHERE day >= ?
            GROUP BY day
            """,
            (start_day,),
        ).fetchall()

        top_users_rows = c.execute(
            """
            SELECT u.id,
                   u.email,
                   SUM(d.request_count) AS calls,
                   SUM(CASE WHEN d.request_count > d.tile_count THEN d.request_count - d.tile_count ELSE 0 END) AS data_calls,
                   SUM(d.tile_count) AS tile_calls,
                   SUM(d.error_count) AS errs
            FROM api_usage_daily d
            JOIN users u ON u.id = d.user_id
            WHERE d.day >= ?
            GROUP BY u.id, u.email
            ORDER BY calls DESC
            LIMIT 10
            """,
            (start_day,),
        ).fetchall()

        ep_rows = c.execute(
            """
            SELECT endpoint,
                   client_type,
                   SUM(request_count) AS cnt,
                   SUM(error_count) AS errs,
                   SUM(cache_hit_count) AS hits,
                   SUM(latency_sum_ms) AS lat_sum
            FROM api_endpoint_daily
            WHERE day >= ?
            GROUP BY endpoint, client_type
            """,
            (start_day,),
        ).fetchall()

        active_tile_keys = int(
            c.execute(
                "SELECT COUNT(*) FROM api_keys WHERE scope='tiles_only' AND status='active'"
            ).fetchone()[0]
            or 0
        )

        sample_rows = c.execute(
            """
            SELECT l.endpoint, l.latency_ms, l.client_type
            FROM api_request_logs l
            WHERE l.created_at >= ? AND l.client_type != 'tile'
            ORDER BY l.id DESC
            LIMIT 2000
            """,
            (cutoff_iso,),
        ).fetchall()

        recent_logs, logs_pagination = _query_api_request_logs(
            c,
            cutoff_iso=cutoff_iso,
            errors_only=errors_only,
            client_type=client_type,
            q=q,
            page=page,
            page_size=page_size,
        )
        retention = open_api_store.log_retention_policy(c)

    daily_map = {
        r["day"]: (int(r["calls"] or 0), int(r["tile_calls"] or 0), int(r["errs"] or 0), int(r["hits"] or 0))
        for r in daily_rows
    }
    daily = []
    total_calls = 0
    total_tile_calls = 0
    total_errors = 0
    total_hits = 0
    for d in day_list:
        calls, tile_c, errs, hits = daily_map.get(d, (0, 0, 0, 0))
        data_c = max(0, calls - tile_c)
        total_calls += calls
        total_tile_calls += tile_c
        total_errors += errs
        total_hits += hits
        daily.append(
            {
                "day": d,
                "calls": calls,
                "data_calls": data_c,
                "tile_calls": tile_c,
                "errors": errs,
                "cache_hits": hits,
            }
        )

    total_data_calls = max(0, total_calls - total_tile_calls)
    data_hits = max(0, total_hits - total_tile_calls)
    cache_hit_rate = (
        round(min(100.0, data_hits / total_data_calls * 100), 1)
        if total_data_calls
        else (100.0 if total_tile_calls else 0.0)
    )
    err_denom = total_data_calls if total_data_calls else total_calls
    error_rate = round(total_errors / err_denom * 100, 2) if err_denom else 0.0

    # 仅使用非瓦片明细计算常规数据与 AI 接口的延迟分位数，避免瓦片 1ms 缓存批记录拉低 P95
    latencies: list[int] = []
    ep_latencies: dict[str, list[int]] = {}
    for r in sample_rows:
        lat = int(r["latency_ms"] or 0)
        ep = r["endpoint"] or "unknown"
        latencies.append(lat)
        ep_latencies.setdefault(ep, []).append(lat)
    latencies.sort()
    avg_ms = round(sum(latencies) / len(latencies)) if latencies else 0
    p95_ms = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    ep_p95: dict[str, int] = {}
    for ep_key, vals in ep_latencies.items():
        vals.sort()
        ep_p95[ep_key] = vals[min(len(vals) - 1, int(len(vals) * 0.95))]

    # 按日级全量聚合表汇总数据接口分布、瓦片模型/图层分布与调用通道分布
    ep_agg: dict[str, dict[str, int]] = {}
    tile_agg: dict[str, int] = {}
    client_counts: dict[str, int] = {}
    for r in ep_rows:
        ep = str(r["endpoint"] or "unknown")
        ct = str(r["client_type"] or "rest").lower()
        cnt = int(r["cnt"] or 0)
        errs = int(r["errs"] or 0)
        hits = int(r["hits"] or 0)
        lat_sum = int(r["lat_sum"] or 0)
        if cnt <= 0:
            continue
        is_tile_row = ct == "tile" or ep.startswith("tile:") or ep == "/api/v1/meteo/tiles"
        norm_ct = "tile" if is_tile_row else ct
        client_counts[norm_ct] = client_counts.get(norm_ct, 0) + cnt
        if is_tile_row:
            tkey = ep[5:] if ep.startswith("tile:") else "east_asia/tiles"
            tile_agg[tkey] = tile_agg.get(tkey, 0) + cnt
        else:
            bucket = ep_agg.setdefault(ep, {"count": 0, "errors": 0, "hits": 0, "lat_sum": 0})
            bucket["count"] += cnt
            bucket["errors"] += errs
            bucket["hits"] += hits
            bucket["lat_sum"] += lat_sum

    ep_total = sum(v["count"] for v in ep_agg.values())
    endpoints = []
    for ep_key, v in sorted(ep_agg.items(), key=lambda kv: kv[1]["count"], reverse=True):
        cnt = v["count"]
        errs = v["errors"]
        hits = v["hits"]
        avg_ep = round(v["lat_sum"] / cnt) if cnt else 0
        endpoints.append(
            {
                "endpoint": ep_key,
                "count": cnt,
                "errors": errs,
                "error_rate": round(errs / cnt * 100, 2) if cnt else 0.0,
                "cache_hit_rate": round(hits / cnt * 100, 1) if cnt else 0.0,
                "avg_ms": avg_ep,
                "p95_ms": ep_p95.get(ep_key, avg_ep),
                "share": round(cnt / ep_total * 100, 1) if ep_total else 0.0,
            }
        )

    tile_total = sum(tile_agg.values())
    tile_layers = []
    for tkey, cnt in sorted(tile_agg.items(), key=lambda kv: kv[1], reverse=True):
        if "/" in tkey:
            model_id, layer_id = tkey.split("/", 1)
        else:
            model_id, layer_id = tkey, "tiles"
        tile_layers.append(
            {
                "key": tkey,
                "model": model_id,
                "layer": layer_id,
                "count": cnt,
                "share": round(cnt / tile_total * 100, 1) if tile_total else 0.0,
            }
        )

    client_total = sum(client_counts.values())
    clients = [
        {
            "client": k,
            "count": v,
            "share": round(v / client_total * 100, 1) if client_total else 0.0,
        }
        for k, v in sorted(client_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    top_users = [
        {
            "id": int(r["id"]),
            "email": r["email"],
            "calls": int(r["calls"] or 0),
            "data_calls": int(r["data_calls"] or 0),
            "tile_calls": int(r["tile_calls"] or 0),
            "errors": int(r["errs"] or 0),
        }
        for r in top_users_rows
    ]

    return {
        "days": days,
        "summary": {
            "total_calls": total_calls,
            "data_calls": total_data_calls,
            "tile_calls": total_tile_calls,
            "active_tile_keys": active_tile_keys,
            "total_errors": total_errors,
            "error_rate": error_rate,
            "cache_hit_rate": cache_hit_rate,
            "avg_latency_ms": avg_ms,
            "p95_latency_ms": p95_ms,
        },
        "daily": daily,
        "endpoints": endpoints,
        "tile_layers": tile_layers,
        "clients": clients,
        "top_users": top_users,
        "recent_logs": recent_logs,
        "logs_pagination": logs_pagination,
        "retention": retention,
    }


@router.get("/api/admin/api-logs")
def admin_api_logs(
    response: Response,
    days: int = Query(14, ge=1, le=90),
    errors_only: bool = Query(False),
    client_type: str = Query("", max_length=20),
    q: str = Query("", max_length=120),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """轻量分页查询保留窗口内的 API 明细请求日志（支持通道筛选、关键字检索与仅看异常）。"""
    vpp_auth.private(response)
    initialize()
    open_api_store.flush_tile_usage_buffers()
    open_api_store.maybe_prune_request_logs()
    cutoff_iso = (_now_cn() - timedelta(days=days)).astimezone(timezone.utc).isoformat()
    with vpp_store.db() as c:
        items, pagination = _query_api_request_logs(
            c,
            cutoff_iso=cutoff_iso,
            errors_only=errors_only,
            client_type=client_type,
            q=q,
            page=page,
            page_size=page_size,
        )
        retention = open_api_store.log_retention_policy(c)
    return {
        "days": days,
        **pagination,
        "retention": retention,
        "items": items,
    }


def _parse_cgroup_memory_stat(path: Path) -> dict[str, int]:
    """解析 cgroup v2/v1 的 memory.stat 键值表（字节）。"""
    stats: dict[str, int] = {}
    if not path.exists():
        return stats
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                stats[parts[0]] = int(parts[1])
    except OSError:
        pass
    return stats


def _read_cgroup_mem_info(cgroup_root: Path = Path("/sys/fs/cgroup")) -> dict[str, Any] | None:
    """优先读取容器 cgroup v2 / v1 工作集内存占用（扣除可随时回收的 inactive_file 页缓存，与 docker stats 一致）。"""
    try:
        cur_v2 = cgroup_root / "memory.current"
        max_v2 = cgroup_root / "memory.max"
        if cur_v2.exists() and max_v2.exists():
            raw_max = max_v2.read_text(encoding="utf-8").strip()
            if raw_max.isdigit():
                limit_bytes = int(raw_max)
                raw_used_bytes = int(cur_v2.read_text(encoding="utf-8").strip())
                if 0 < limit_bytes < (1 << 50):
                    stat = _parse_cgroup_memory_stat(cgroup_root / "memory.stat")
                    inactive_file = stat.get("inactive_file", 0)
                    file_bytes = stat.get("file", inactive_file)
                    working_set = max(0, raw_used_bytes - inactive_file)
                    anon_bytes = stat.get("anon")
                    return {
                        "total_mb": round(limit_bytes / (1024 * 1024)),
                        "used_mb": round(working_set / (1024 * 1024)),
                        "used_pct": round(working_set / limit_bytes * 100, 1),
                        "rss_mb": round(anon_bytes / (1024 * 1024)) if anon_bytes is not None else None,
                        "cache_mb": round(inactive_file / (1024 * 1024)),
                        "file_cache_mb": round(file_bytes / (1024 * 1024)),
                        "raw_used_mb": round(raw_used_bytes / (1024 * 1024)),
                        "scope": "container",
                    }
        cur_v1 = cgroup_root / "memory" / "memory.usage_in_bytes"
        max_v1 = cgroup_root / "memory" / "memory.limit_in_bytes"
        if cur_v1.exists() and max_v1.exists():
            limit_bytes = int(max_v1.read_text(encoding="utf-8").strip())
            raw_used_bytes = int(cur_v1.read_text(encoding="utf-8").strip())
            if 0 < limit_bytes < (1 << 50):
                stat = _parse_cgroup_memory_stat(cgroup_root / "memory" / "memory.stat")
                inactive_file = stat.get(
                    "total_inactive_file",
                    stat.get("inactive_file", stat.get("total_cache", stat.get("cache", 0))),
                )
                file_bytes = stat.get("total_cache", stat.get("cache", inactive_file))
                rss_bytes = stat.get("total_rss", stat.get("rss"))
                working_set = max(0, raw_used_bytes - inactive_file)
                return {
                    "total_mb": round(limit_bytes / (1024 * 1024)),
                    "used_mb": round(working_set / (1024 * 1024)),
                    "used_pct": round(working_set / limit_bytes * 100, 1),
                    "rss_mb": round(rss_bytes / (1024 * 1024)) if rss_bytes is not None else None,
                    "cache_mb": round(inactive_file / (1024 * 1024)),
                    "file_cache_mb": round(file_bytes / (1024 * 1024)),
                    "raw_used_mb": round(raw_used_bytes / (1024 * 1024)),
                    "scope": "container",
                }
    except Exception:
        pass
    return None


def _read_mem_info() -> dict[str, Any] | None:
    cg = _read_cgroup_mem_info()
    if cg is not None:
        return cg
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    vals: dict[str, int] = {}
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                num = parts[1].strip().split()[0]
                if num.isdigit():
                    vals[parts[0]] = int(num)
        total_kb = vals.get("MemTotal", 0)
        avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total_kb <= 0:
            return None
        used_kb = max(0, total_kb - avail_kb)
        return {
            "total_mb": round(total_kb / 1024),
            "used_mb": round(used_kb / 1024),
            "used_pct": round(used_kb / total_kb * 100, 1),
            "scope": "host",
        }
    except Exception:
        return None


def _file_size_mb(path: Path) -> float:
    try:
        if path.exists():
            return round(path.stat().st_size / (1024 * 1024), 2)
    except OSError:
        pass
    return 0.0


@router.get("/api/admin/system")
def admin_system(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    initialize()

    disk_target = vpp_store.ROOT if vpp_store.ROOT.exists() else Path("/")
    du = shutil.disk_usage(disk_target)
    disk = {
        "total_gb": round(du.total / (1024**3), 1),
        "used_gb": round(du.used / (1024**3), 1),
        "free_gb": round(du.free / (1024**3), 1),
        "used_pct": round(du.used / du.total * 100, 1) if du.total else 0.0,
    }

    nwp_models = []
    for mid in ("gfs", "ifs", "aifs", "grapes"):
        try:
            st = read_public_status(mid)
            nwp_models.append(
                {
                    "model": mid,
                    "run_time": st.get("run_time"),
                    "state": st.get("state"),
                    "cached": len(st.get("times") or []),
                    "total": st.get("total", 0),
                    "error": st.get("error") or st.get("pending_error"),
                }
            )
        except Exception as exc:
            nwp_models.append({"model": mid, "state": "error", "error": str(exc)})

    price_info: dict[str, Any] = {"latest_date": None, "provinces": 0, "last_fetched_at": None}
    try:
        price_store.initialize()
        with price_store.db() as pc:
            row = pc.execute(
                "SELECT (SELECT MAX(trade_date) FROM clear_price_curve) AS d, "
                "(SELECT MAX(fetched_at) FROM clear_price_curve) AS f"
            ).fetchone()
            if row and row["d"]:
                cnt = pc.execute(
                    "SELECT COUNT(DISTINCT area_code) FROM clear_price_curve WHERE trade_date = ?",
                    (row["d"],),
                ).fetchone()[0]
                price_info = {
                    "latest_date": row["d"],
                    "provinces": int(cnt),
                    "last_fetched_at": row["f"],
                }
    except Exception:
        pass

    from .config import get_settings
    from .runtime import normalized_role
    from .stations import store as stations_store

    return {
        "version": build_info(),
        "role": normalized_role(get_settings().role),
        "disk": disk,
        "memory": _read_mem_info(),
        "databases": {
            "vpp_sqlite_mb": _file_size_mb(vpp_store.ROOT / "vpp.sqlite"),
            "price_sqlite_mb": _file_size_mb(price_store.ROOT / "price.sqlite"),
            "stations_sqlite_mb": _file_size_mb(stations_store.db_path()),
        },
        "open_api_cache_entries": len(open_api_service._CACHE),
        "ensemble": ensemble_status(),
        "nwp_models": nwp_models,
        "spot_price": price_info,
        "admin_emails": sorted(vpp_auth.admin_emails()),
    }


class BriefingWebhookPayload(BaseModel):
    id: Optional[int] = None
    name: str = Field(min_length=1, max_length=60)
    channel_type: str = Field(pattern=r"^(feishu|dingtalk|wecom|generic_json)$")
    url: str = Field(default="", max_length=1024)
    enabled: bool = True
    push_hour: int = Field(default=8, ge=0, le=23)
    push_minute: int = Field(default=0, ge=0, le=59)


@router.get("/api/admin/briefing/webhooks")
def admin_list_briefing_webhooks(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员查看盘前晨报 Webhook 配置（URL 已脱敏）及近 30 条推送日志。"""
    from .grid import briefing as grid_briefing

    vpp_auth.private(response)
    return grid_briefing.list_webhooks()


@router.post("/api/admin/briefing/webhooks")
def admin_save_briefing_webhook(
    payload: BriefingWebhookPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员新增或更新飞书/钉钉/企业微信/通用 JSON 盘前晨报 Webhook。"""
    from .grid import briefing as grid_briefing

    vpp_auth.private(response)
    try:
        item = grid_briefing.upsert_webhook(
            name=payload.name,
            channel_type=payload.channel_type,
            url=payload.url,
            enabled=payload.enabled,
            push_hour=payload.push_hour,
            push_minute=payload.push_minute,
            webhook_id=payload.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "webhook": item}


@router.delete("/api/admin/briefing/webhooks/{webhook_id}")
def admin_delete_briefing_webhook(
    webhook_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员删除指定盘前晨报 Webhook。"""
    from .grid import briefing as grid_briefing

    vpp_auth.private(response)
    deleted = grid_briefing.delete_webhook(webhook_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Webhook 不存在")
    return {"ok": True}


@router.post("/api/admin/briefing/webhooks/{webhook_id}/test")
async def admin_test_briefing_webhook(
    webhook_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员手动触发一次盘前交易晨报测试推送。"""
    from .grid import briefing as grid_briefing

    vpp_auth.private(response)
    try:
        return await grid_briefing.send_webhook_briefing(webhook_id, trigger_type="manual_test")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/api/admin/ai-intel/recent")
def admin_list_ai_attributions(
    response: Response,
    limit: int = Query(20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员查看近期已缓存的异常电价 AI 归因列表。"""
    from .grid import ai_intel

    vpp_auth.private(response)
    return {"items": ai_intel.list_recent_attributions(limit=limit)}


@router.post("/api/admin/ai-intel/run")
async def admin_run_ai_intel(
    response: Response,
    scope: str = Query("all", pattern="^(all|briefing|anomalies)$"),
    force: bool = Query(False),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员手动触发盘前晨报 LLM 策略综述或异常电价 Tavily+LLM 自动归因。"""
    from .grid import ai_intel
    from .grid import briefing as grid_briefing

    vpp_auth.private(response)
    out: dict[str, Any] = {"ok": True, "scope": scope}
    if scope in ("all", "briefing"):
        br = await grid_briefing.build_daily_briefing(model="ensemble")
        strat = await ai_intel.generate_briefing_ai_strategy(br, force=force)
        if strat is not None:
            br = await grid_briefing.build_daily_briefing(model="ensemble")
            grid_briefing.save_briefing_archive(br)
        out["briefing_ai_ready"] = strat is not None
        out["briefing_target_date"] = br.get("target_date")
    if scope in ("all", "anomalies"):
        attrs = await ai_intel.run_daily_anomaly_attributions(lookback_days=3, max_per_run=5)
        out["anomalies_attributed"] = len(attrs)
    return out


