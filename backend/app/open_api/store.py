"""开放平台 API Token 存储、配额统计、滑动窗口限流与请求日志。"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..vpp import store as vpp_store

TOKEN_PREFIX = "qc_live_"
MAX_ACTIVE_KEYS_PER_USER = 5
DEFAULT_RPM_LIMIT = 60
DEFAULT_DAILY_LIMIT = 2000
MAX_LOGS_PER_USER = 100

_initialized: set[Path] = set()
_rate_lock = threading.Lock()
_rpm_buckets: dict[str, deque[float]] = {}
_playground_daily: dict[tuple[str, str], int] = {}

SHANGHAI_TZ = timezone(timedelta(hours=8))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _today_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _month_prefix_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mask_token(prefix: str, suffix: str) -> str:
    return f"{prefix}••••{suffix}"


def initialize() -> None:
    vpp_store.initialize()
    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    if target in _initialized and target.exists():
        return
    with vpp_store.db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL,
                key_suffix TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'active',
                rpm_limit INTEGER NOT NULL DEFAULT 60,
                daily_limit INTEGER NOT NULL DEFAULT 2000,
                expires_at TEXT,
                last_used_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_api_keys_user ON api_keys(user_id);

            CREATE TABLE IF NOT EXISTS api_usage_daily (
                api_key_id INTEGER NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                day TEXT NOT NULL,
                request_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                cache_hit_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (api_key_id, day)
            );
            CREATE INDEX IF NOT EXISTS idx_api_usage_user_day ON api_usage_daily(user_id, day);

            CREATE TABLE IF NOT EXISTS api_request_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                api_key_id INTEGER REFERENCES api_keys(id) ON DELETE SET NULL,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                key_name TEXT NOT NULL DEFAULT '',
                endpoint TEXT NOT NULL,
                params_summary TEXT NOT NULL DEFAULT '',
                status_code INTEGER NOT NULL,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                cache_hit INTEGER NOT NULL DEFAULT 0,
                client_type TEXT NOT NULL DEFAULT 'rest',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_api_logs_user_id ON api_request_logs(user_id, id DESC);
            """
        )
        cols = {r[1] for r in c.execute("PRAGMA table_info(api_keys)")}
        if "key_plain" not in cols:
            c.execute("ALTER TABLE api_keys ADD COLUMN key_plain TEXT NOT NULL DEFAULT ''")
    _initialized.add(target)


def get_or_create_user_token(user_id: int) -> dict[str, Any]:
    """每个用户默认持有唯一一个专属 Token；首次获取时自动创建。"""
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT id, name, key_plain, created_at, last_used_at
            FROM api_keys
            WHERE user_id=? AND status='active' AND key_plain!=''
            ORDER BY id DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        if row:
            return {
                "token": row["key_plain"],
                "created_at": row["created_at"],
                "last_used_at": row["last_used_at"],
            }
        # 清理旧版无明文或失效记录，生成唯一专属 Token
        c.execute("UPDATE api_keys SET status='revoked' WHERE user_id=? AND status!='revoked'", (user_id,))
        raw_secret = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
        plain = f"{TOKEN_PREFIX}{raw_secret}"
        now_iso = _utc_now().isoformat()
        c.execute(
            """
            INSERT INTO api_keys(user_id, name, key_prefix, key_suffix, key_hash, key_plain, status, rpm_limit, daily_limit, expires_at, created_at)
            VALUES (?, '专属 Token', ?, ?, ?, ?, 'active', 0, 0, NULL, ?)
            """,
            (user_id, plain[:12], plain[-4:], hash_token(plain), plain, now_iso),
        )
    return {"token": plain, "created_at": now_iso, "last_used_at": None}


def reset_user_token(user_id: int) -> dict[str, Any]:
    """吊销旧 Token 并重新生成一把新的专属 Token。"""
    initialize()
    with vpp_store.db() as c:
        c.execute("UPDATE api_keys SET status='revoked' WHERE user_id=? AND status!='revoked'", (user_id,))
    return get_or_create_user_token(user_id)


def create_key(user_id: int, name: str, expires_days: int | None = None) -> dict[str, Any]:
    initialize()
    clean_name = (name or "").strip()[:60] or "默认 API Key"
    with vpp_store.db() as c:
        active_cnt = c.execute(
            "SELECT COUNT(*) FROM api_keys WHERE user_id=? AND status!='revoked'",
            (user_id,),
        ).fetchone()[0]
        if active_cnt >= MAX_ACTIVE_KEYS_PER_USER:
            raise ValueError(f"每个账号最多同时持有 {MAX_ACTIVE_KEYS_PER_USER} 个密钥，请先删除不用的密钥")
        raw_secret = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
        plain = f"{TOKEN_PREFIX}{raw_secret}"
        key_prefix = plain[:12]
        key_suffix = plain[-4:]
        now = _utc_now()
        expires_at = (now + timedelta(days=expires_days)).isoformat() if expires_days else None
        cursor = c.execute(
            """
            INSERT INTO api_keys(user_id, name, key_prefix, key_suffix, key_hash, status, rpm_limit, daily_limit, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
            """,
            (
                user_id,
                clean_name,
                key_prefix,
                key_suffix,
                hash_token(plain),
                DEFAULT_RPM_LIMIT,
                DEFAULT_DAILY_LIMIT,
                expires_at,
                now.isoformat(),
            ),
        )
        key_id = cursor.lastrowid
    return {
        "id": key_id,
        "name": clean_name,
        "token": plain,
        "masked_key": mask_token(key_prefix, key_suffix),
        "status": "active",
        "rpm_limit": DEFAULT_RPM_LIMIT,
        "daily_limit": DEFAULT_DAILY_LIMIT,
        "expires_at": expires_at,
        "created_at": now.isoformat(),
    }


def update_key(user_id: int, key_id: int, *, name: str | None = None, status: str | None = None) -> dict[str, Any] | None:
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            "SELECT * FROM api_keys WHERE id=? AND user_id=? AND status!='revoked'",
            (key_id, user_id),
        ).fetchone()
        if not row:
            return None
        next_name = (name.strip()[:60] if name is not None else row["name"]) or row["name"]
        next_status = status if status in ("active", "disabled") else row["status"]
        c.execute(
            "UPDATE api_keys SET name=?, status=? WHERE id=? AND user_id=?",
            (next_name, next_status, key_id, user_id),
        )
        updated = c.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
    return _format_key_row(updated, 0)


def revoke_key(user_id: int, key_id: int) -> bool:
    initialize()
    with vpp_store.db() as c:
        cur = c.execute(
            "UPDATE api_keys SET status='revoked' WHERE id=? AND user_id=? AND status!='revoked'",
            (key_id, user_id),
        )
        return cur.rowcount > 0


def _format_key_row(row: Any, total_requests: int) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "masked_key": mask_token(row["key_prefix"], row["key_suffix"]),
        "status": row["status"],
        "rpm_limit": row["rpm_limit"],
        "daily_limit": row["daily_limit"],
        "expires_at": row["expires_at"],
        "last_used_at": row["last_used_at"],
        "created_at": row["created_at"],
        "total_requests": total_requests,
    }


def user_dashboard(user_id: int) -> dict[str, Any]:
    initialize()
    today = _today_cn()
    month_like = f"{_month_prefix_cn()}-%"
    now_cn = datetime.now(SHANGHAI_TZ)
    days_14 = [(now_cn - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    first_day = days_14[0]

    with vpp_store.db() as c:
        key_rows = c.execute(
            """
            SELECT k.*, COALESCE(SUM(u.request_count), 0) AS total_requests
            FROM api_keys k
            LEFT JOIN api_usage_daily u ON u.api_key_id = k.id
            WHERE k.user_id=? AND k.status!='revoked'
            GROUP BY k.id
            ORDER BY k.id DESC
            """,
            (user_id,),
        ).fetchall()

        today_row = c.execute(
            "SELECT COALESCE(SUM(request_count),0) AS req, COALESCE(SUM(error_count),0) AS err, COALESCE(SUM(cache_hit_count),0) AS hit FROM api_usage_daily WHERE user_id=? AND day=?",
            (user_id, today),
        ).fetchone()
        month_row = c.execute(
            "SELECT COALESCE(SUM(request_count),0) AS req FROM api_usage_daily WHERE user_id=? AND day LIKE ?",
            (user_id, month_like),
        ).fetchone()

        trend_rows = c.execute(
            """
            SELECT day, SUM(request_count) AS req, SUM(error_count) AS err
            FROM api_usage_daily
            WHERE user_id=? AND day>=?
            GROUP BY day
            """,
            (user_id, first_day),
        ).fetchall()
        trend_map = {r["day"]: (int(r["req"] or 0), int(r["err"] or 0)) for r in trend_rows}

        log_rows = c.execute(
            """
            SELECT id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at
            FROM api_request_logs
            WHERE user_id=?
            ORDER BY id DESC
            LIMIT 50
            """,
            (user_id,),
        ).fetchall()

    keys = [_format_key_row(r, int(r["total_requests"] or 0)) for r in key_rows]
    active_count = sum(1 for k in keys if k["status"] == "active")
    daily_limit = max((k["daily_limit"] for k in keys), default=DEFAULT_DAILY_LIMIT)
    rpm_limit = max((k["rpm_limit"] for k in keys), default=DEFAULT_RPM_LIMIT)

    trend = [
        {"day": d, "requests": trend_map.get(d, (0, 0))[0], "errors": trend_map.get(d, (0, 0))[1]}
        for d in days_14
    ]
    logs = [
        {
            "id": r["id"],
            "key_name": r["key_name"],
            "endpoint": r["endpoint"],
            "params_summary": r["params_summary"],
            "status_code": r["status_code"],
            "latency_ms": r["latency_ms"],
            "cache_hit": bool(r["cache_hit"]),
            "client_type": r["client_type"],
            "created_at": r["created_at"],
        }
        for r in log_rows
    ]

    return {
        "summary": {
            "today_requests": int(today_row["req"] or 0),
            "today_errors": int(today_row["err"] or 0),
            "today_cache_hits": int(today_row["hit"] or 0),
            "month_requests": int(month_row["req"] or 0),
            "daily_limit": daily_limit,
            "rpm_limit": rpm_limit,
            "active_keys": active_count,
            "max_keys": MAX_ACTIVE_KEYS_PER_USER,
        },
        "keys": keys,
        "trend": trend,
        "logs": logs,
    }


def verify_and_consume_token(token: str) -> tuple[dict[str, Any] | None, str | None, int, dict[str, str]]:
    """校验 API Token（不设每日调用限额）。"""
    initialize()
    clean = (token or "").strip()
    if not clean:
        return None, "缺少 API Token，请在 Header 中传入 Authorization: Bearer <token> 或参数 ?apikey=<token>", 401, {}

    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT k.id, k.user_id, k.name, k.status, k.expires_at, u.email
            FROM api_keys k
            JOIN users u ON u.id = k.user_id
            WHERE k.key_hash=?
            """,
            (hash_token(clean),),
        ).fetchone()
        if not row or row["status"] == "revoked":
            return None, "API Token 无效或已重置", 401, {}
        if row["status"] != "active":
            return None, "API Token 未启用", 401, {}
        if row["expires_at"]:
            try:
                if datetime.fromisoformat(row["expires_at"]) < _utc_now():
                    return None, "API Token 已过期", 401, {}
            except ValueError:
                pass

    return (
        {
            "id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
        },
        None,
        200,
        {},
    )


def check_playground_rate_limit(client_key: str, *, logged_in: bool) -> tuple[bool, str | None]:
    """Playground 试用限流：登录用户宽松，游客按 IP 保护上游。"""
    rpm_limit = 30 if logged_in else 15
    daily_limit = 500 if logged_in else 60
    now_mono = time.monotonic()
    today = _today_cn()
    bucket_key = f"pg:{client_key}"
    daily_key = (client_key, today)

    with _rate_lock:
        # 清理非今天的计数，防止内存增长
        if len(_playground_daily) > 4096:
            for k in list(_playground_daily.keys()):
                if k[1] != today:
                    _playground_daily.pop(k, None)
        used = _playground_daily.get(daily_key, 0)
        if used >= daily_limit:
            hint = "请登录后继续使用，或创建 API Key 通过接口调用" if not logged_in else "今日在线调试次数已达上限，请使用 API Key 调用"
            return False, f"在线调试已达每日限额（{daily_limit} 次），{hint}"

        q = _rpm_buckets.setdefault(bucket_key, deque())
        while q and now_mono - q[0] > 60.0:
            q.popleft()
        if len(q) >= rpm_limit:
            return False, f"调试请求过于频繁（{rpm_limit} 次/分钟），请稍候再试"
        q.append(now_mono)
        _playground_daily[daily_key] = used + 1
    return True, None


def record_usage(
    *,
    api_key_id: int,
    user_id: int,
    key_name: str,
    endpoint: str,
    params_summary: str,
    status_code: int,
    latency_ms: int,
    cache_hit: bool,
    client_type: str = "rest",
) -> None:
    initialize()
    today = _today_cn()
    now_iso = _utc_now().isoformat()
    is_err = 1 if status_code >= 400 else 0
    is_hit = 1 if cache_hit else 0
    with vpp_store.db() as c:
        c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now_iso, api_key_id))
        c.execute(
            """
            INSERT INTO api_usage_daily(api_key_id, user_id, day, request_count, error_count, cache_hit_count)
            VALUES (?, ?, ?, 1, ?, ?)
            ON CONFLICT(api_key_id, day) DO UPDATE SET
                request_count = request_count + 1,
                error_count = error_count + excluded.error_count,
                cache_hit_count = cache_hit_count + excluded.cache_hit_count
            """,
            (api_key_id, user_id, today, is_err, is_hit),
        )
        c.execute(
            """
            INSERT INTO api_request_logs(api_key_id, user_id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (api_key_id, user_id, key_name, endpoint, params_summary[:180], status_code, int(latency_ms), is_hit, client_type, now_iso),
        )
        # 滚动保留每个用户最近 MAX_LOGS_PER_USER 条日志，避免 SQLite 无限膨胀
        c.execute(
            """
            DELETE FROM api_request_logs
            WHERE user_id=? AND id NOT IN (
                SELECT id FROM api_request_logs WHERE user_id=? ORDER BY id DESC LIMIT ?
            )
            """,
            (user_id, user_id, MAX_LOGS_PER_USER),
        )
