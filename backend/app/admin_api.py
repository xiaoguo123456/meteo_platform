"""网站轻量访问埋点（PV/UV/渠道/模块）与管理员运营后台接口。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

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

VALID_PAGES = {
    "home": "首页 · 天气态势",
    "api-playground": "气象 API · 在线调试",
    "api-ai": "气象 API · AI 接入",
    "api-docs": "气象 API · 开发文档",
    "observation": "葵花卫星",
    "outlook": "功率预测 · 新能源态势",
    "station": "功率预测 · 站点预测",
    "price": "电力交易 · 现货电价",
    "vpp": "电力交易 · 虚拟电厂",
    "seo-weather-api": "SEO 落地页 · 城市天气 API",
    "seo-warnings": "SEO 落地页 · 气象预警 API",
    "seo-nwp-api": "SEO 落地页 · 数值预报与 ERA5",
    "seo-ai-skill": "SEO 落地页 · AI Skill 与 MCP",
    "seo-power-forecast": "SEO 落地页 · 新能源与电价",
}

CHANNEL_LABELS = {
    "wechat": "微信 / 公众号",
    "direct": "直接访问",
    "search": "搜索引擎",
    "referral": "外部链接",
}

BOT_KEYWORDS = (
    "bot",
    "spider",
    "crawler",
    "slurp",
    "mediapartners",
    "curl/",
    "wget/",
    "python-httpx",
    "python-requests",
    "go-http-client",
    "headlesschrome",
    "lighthouse",
    "uptimerobot",
    "pingdom",
    "statuscake",
    "monitoring",
    "bytespider",
    "gptbot",
    "claudebot",
)

SEARCH_HOSTS = (
    "baidu.com",
    "google.",
    "bing.com",
    "sogou.com",
    "so.com",
    "quark.cn",
    "sm.cn",
    "duckduckgo.com",
    "yandex.",
)

SELF_HOSTS = {
    "meteo.weishenai.cn",
    "localhost",
    "127.0.0.1",
}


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
    _initialized.add(target)


def _is_bot(ua: str) -> bool:
    if not ua or len(ua) < 8:
        return True
    low = ua.lower()
    return any(k in low for k in BOT_KEYWORDS)


SEARCH_UTM_EXACT = {
    "baidu",
    "google",
    "bing",
    "sogou",
    "so",
    "360",
    "360so",
    "haosou",
    "quark",
    "sm",
    "duckduckgo",
    "yandex",
    "seo",
}
SEARCH_UTM_PREFIXES = (
    "baidu-",
    "baidu_",
    "google-",
    "google_",
    "bing-",
    "bing_",
    "sogou-",
    "sogou_",
    "360-",
    "360_",
    "seo-",
    "seo_",
)


def _is_search_utm(clean_source: str) -> bool:
    return clean_source in SEARCH_UTM_EXACT or any(clean_source.startswith(p) for p in SEARCH_UTM_PREFIXES)


def _classify_channel(ua: str, referrer: str, source: str = "") -> tuple[str, str]:
    low_ua = ua.lower()
    clean_source = "".join(ch for ch in source.strip().lower() if ch.isalnum() or ch in "-_.")[:48]
    ref_host = ""
    if referrer:
        try:
            ref_host = (urlparse(referrer).hostname or "").lower()
        except ValueError:
            ref_host = ""
    if (
        "micromessenger" in low_ua
        or "weixin.qq.com" in ref_host
        or "wechat" in ref_host
        or clean_source in ("wechat", "weixin", "gzh")
        or clean_source.startswith(("wechat-", "wechat_", "weixin-", "weixin_", "gzh-", "gzh_"))
    ):
        return "wechat", (f"utm:{clean_source}" if clean_source else ref_host)
    if clean_source:
        if _is_search_utm(clean_source):
            return "search", f"utm:{clean_source}"
        return "referral", f"utm:{clean_source}"
    if ref_host and ref_host not in SELF_HOSTS:
        if any(s in ref_host for s in SEARCH_HOSTS):
            return "search", ref_host
        return "referral", ref_host[:120]
    return "direct", ""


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


@router.post("/api/analytics/pv", status_code=204)
async def record_pageview(request: Request) -> Response:
    """前端无阻塞页面浏览埋点（支持 sendBeacon text/plain 或 JSON）。"""
    ua = request.headers.get("user-agent", "")
    if _is_bot(ua):
        return Response(status_code=204)

    body_bytes = await request.body()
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

    referrer = str(payload.get("referrer") or request.headers.get("referer") or "").strip()[:512]
    source = str(payload.get("source") or "").strip()[:64]
    screen_width = payload.get("screen_width")
    if not isinstance(screen_width, int):
        screen_width = None

    channel, ref_host = _classify_channel(ua, referrer, source)
    device = _classify_device(ua, screen_width)
    day = _today_cn()
    ip = vpp_auth.client_ip(request)
    visitor_hash = hashlib.sha256(f"{day}|{ip}|{ua[:120]}|qc-pv-v1".encode("utf-8")).hexdigest()[:24]
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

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
                INSERT INTO site_uv_daily(day, visitor_hash, first_page, channel, device, pv, last_seen)
                VALUES(?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(day, visitor_hash)
                DO UPDATE SET pv = pv + 1, last_seen = excluded.last_seen
                """,
                (day, visitor_hash, page, channel, device, now_iso),
            )
            if ref_host and channel in ("referral", "search"):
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
        user_rows = c.execute("SELECT id, created_at FROM users").fetchall()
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
            WHERE day >= ? GROUP BY host ORDER BY pv DESC LIMIT 10
            """,
            (start_day,),
        ).fetchall()

    pv_map = {r["day"]: int(r["pv"]) for r in pv_rows}
    uv_map = {r["day"]: int(r["uv"]) for r in uv_rows}
    api_map = {r["day"]: (int(r["calls"]), int(r["errs"])) for r in api_rows}

    signup_map: dict[str, int] = {}
    for u in user_rows:
        d = _iso_to_cn_day(u["created_at"])
        if d:
            signup_map[d] = signup_map.get(d, 0) + 1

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
    referrers = [{"host": r["host"], "pv": int(r["pv"])} for r in ref_rows]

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
        "funnel": [
            {"label": f"近 {days} 天访客（人次）", "value": int(period_uv_total)},
            {"label": "累计注册用户", "value": len(user_rows)},
            {"label": "已调用气象 API 用户", "value": int(users_with_api)},
            {"label": "已创建虚拟电厂用户", "value": int(users_with_plants)},
        ],
    }


@router.get("/api/admin/users")
def admin_users(
    response: Response,
    q: str = Query("", max_length=120),
    sort: str = Query("recent", pattern="^(recent|api|active)$"),
    limit: int = Query(100, ge=1, le=500),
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
                (SELECT COUNT(*) FROM plants p WHERE p.user_id = u.id) AS plants_count,
                (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id AND s.expires_at > ?) AS active_sessions,
                (SELECT MAX(s.created_at) FROM sessions s WHERE s.user_id = u.id) AS last_login_at,
                (SELECT k.id FROM api_keys k WHERE k.user_id = u.id ORDER BY k.id DESC LIMIT 1) AS token_id,
                (SELECT k.status FROM api_keys k WHERE k.user_id = u.id ORDER BY k.id DESC LIMIT 1) AS token_status,
                (SELECT k.last_used_at FROM api_keys k WHERE k.user_id = u.id ORDER BY k.id DESC LIMIT 1) AS token_last_used_at,
                (SELECT COALESCE(SUM(d.request_count), 0) FROM api_usage_daily d WHERE d.user_id = u.id) AS api_calls_total,
                (SELECT COALESCE(SUM(d.request_count), 0) FROM api_usage_daily d WHERE d.user_id = u.id AND d.day = ?) AS api_calls_today
            FROM users u
            ORDER BY u.id DESC
            """,
            (now_iso, today),
        ).fetchall()

    items = []
    for r in rows:
        email = r["email"]
        if q_clean and q_clean not in email.lower():
            continue
        last_active = max(
            [x for x in (r["token_last_used_at"], r["last_login_at"], r["created_at"]) if x],
            default=r["created_at"],
        )
        items.append(
            {
                "id": int(r["id"]),
                "email": email,
                "is_admin": vpp_auth.is_admin_email(email),
                "created_at": r["created_at"],
                "last_active_at": last_active,
                "plants_count": int(r["plants_count"]),
                "active_sessions": int(r["active_sessions"]),
                "token_id": int(r["token_id"]) if r["token_id"] is not None else None,
                "token_status": r["token_status"] or "none",
                "token_last_used_at": r["token_last_used_at"],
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

    return {"total": len(items), "items": items[:limit]}


class TokenStatusPayload(BaseModel):
    status: str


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
        c.execute("UPDATE api_keys SET status = ? WHERE id = ?", (payload.status, row["id"]))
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


@router.get("/api/admin/api-stats")
def admin_api_stats(
    response: Response,
    days: int = Query(14, ge=7, le=90),
    errors_only: bool = Query(False),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    initialize()
    day_list = _day_range(days)
    start_day = day_list[0]
    cutoff_iso = (_now_cn() - timedelta(days=days)).astimezone(timezone.utc).isoformat()

    with vpp_store.db() as c:
        daily_rows = c.execute(
            """
            SELECT day, SUM(request_count) AS calls, SUM(error_count) AS errs, SUM(cache_hit_count) AS hits
            FROM api_usage_daily
            WHERE day >= ?
            GROUP BY day
            """,
            (start_day,),
        ).fetchall()

        top_users_rows = c.execute(
            """
            SELECT u.id, u.email, SUM(d.request_count) AS calls, SUM(d.error_count) AS errs
            FROM api_usage_daily d
            JOIN users u ON u.id = d.user_id
            WHERE d.day >= ?
            GROUP BY u.id, u.email
            ORDER BY calls DESC
            LIMIT 10
            """,
            (start_day,),
        ).fetchall()

        log_rows = c.execute(
            """
            SELECT l.id, u.email, l.endpoint, l.params_summary, l.status_code,
                   l.latency_ms, l.cache_hit, l.client_type, l.created_at
            FROM api_request_logs l
            JOIN users u ON u.id = l.user_id
            WHERE l.created_at >= ?
            ORDER BY l.id DESC
            LIMIT 500
            """,
            (cutoff_iso,),
        ).fetchall()

    daily_map = {
        r["day"]: (int(r["calls"]), int(r["errs"]), int(r["hits"]))
        for r in daily_rows
    }
    daily = []
    total_calls = 0
    total_errors = 0
    total_hits = 0
    for d in day_list:
        calls, errs, hits = daily_map.get(d, (0, 0, 0))
        total_calls += calls
        total_errors += errs
        total_hits += hits
        daily.append({"day": d, "calls": calls, "errors": errs, "cache_hits": hits})

    endpoint_counts: dict[str, int] = {}
    client_counts: dict[str, int] = {}
    latencies: list[int] = []
    recent_logs = []
    for r in log_rows:
        ep = r["endpoint"] or "unknown"
        ct = r["client_type"] or "rest"
        endpoint_counts[ep] = endpoint_counts.get(ep, 0) + 1
        client_counts[ct] = client_counts.get(ct, 0) + 1
        latencies.append(int(r["latency_ms"]))
        if errors_only and int(r["status_code"]) < 400:
            continue
        if len(recent_logs) < 40:
            recent_logs.append(
                {
                    "id": int(r["id"]),
                    "email": r["email"],
                    "endpoint": ep,
                    "params_summary": r["params_summary"],
                    "status_code": int(r["status_code"]),
                    "latency_ms": int(r["latency_ms"]),
                    "cache_hit": bool(r["cache_hit"]),
                    "client_type": ct,
                    "created_at": r["created_at"],
                }
            )

    latencies.sort()
    avg_ms = round(sum(latencies) / len(latencies)) if latencies else 0
    p95_ms = latencies[int(len(latencies) * 0.95)] if latencies else 0

    endpoints = sorted(
        [{"endpoint": k, "count": v} for k, v in endpoint_counts.items()],
        key=lambda x: x["count"],
        reverse=True,
    )
    clients = sorted(
        [{"client": k, "count": v} for k, v in client_counts.items()],
        key=lambda x: x["count"],
        reverse=True,
    )
    top_users = [
        {"id": int(r["id"]), "email": r["email"], "calls": int(r["calls"]), "errors": int(r["errs"])}
        for r in top_users_rows
    ]

    return {
        "days": days,
        "summary": {
            "total_calls": total_calls,
            "total_errors": total_errors,
            "error_rate": round(total_errors / total_calls * 100, 2) if total_calls else 0.0,
            "cache_hit_rate": round(total_hits / total_calls * 100, 1) if total_calls else 0.0,
            "avg_latency_ms": avg_ms,
            "p95_latency_ms": p95_ms,
        },
        "daily": daily,
        "endpoints": endpoints,
        "clients": clients,
        "top_users": top_users,
        "recent_logs": recent_logs,
    }


def _read_mem_info() -> dict[str, Any] | None:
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
                "SELECT MAX(trade_date) AS d, MAX(fetched_at) AS f FROM clear_price_curve"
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

    return {
        "version": build_info(),
        "disk": disk,
        "memory": _read_mem_info(),
        "databases": {
            "vpp_sqlite_mb": _file_size_mb(vpp_store.ROOT / "vpp.sqlite"),
            "price_sqlite_mb": _file_size_mb(price_store.ROOT / "price.sqlite"),
        },
        "open_api_cache_entries": len(open_api_service._CACHE),
        "ensemble": ensemble_status(),
        "nwp_models": nwp_models,
        "spot_price": price_info,
        "admin_emails": sorted(vpp_auth.admin_emails()),
    }
