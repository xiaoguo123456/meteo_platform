"""开放平台 API Token 存储、配额统计、滑动窗口限流与请求日志。"""
from __future__ import annotations

import atexit
import hashlib
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..vpp import auth as vpp_auth
from ..vpp import store as vpp_store

TOKEN_PREFIX = "qc_live_"
TILE_TOKEN_PREFIX = "qc_tile_"
KEY_SCOPE_ALL = "all"
KEY_SCOPE_TILES_ONLY = "tiles_only"
VALID_KEY_SCOPES = {KEY_SCOPE_ALL, KEY_SCOPE_TILES_ONLY}
MAX_ACTIVE_KEYS_PER_USER = 10
MAX_ALLOWED_REFERERS = 20
_UNSET: Any = object()
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_IPV4_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
DEFAULT_RPM_LIMIT = max(0, int(os.getenv("OPEN_API_SOFT_RPM_LIMIT", "120")))
DEFAULT_DAILY_LIMIT = max(0, int(os.getenv("OPEN_API_SOFT_DAILY_LIMIT", "200000")))
SOFT_RPM_LIMIT = DEFAULT_RPM_LIMIT
SOFT_DAILY_LIMIT = DEFAULT_DAILY_LIMIT
MAX_LOGS_PER_USER = max(10, int(os.getenv("OPEN_API_MAX_LOGS_PER_USER", "200")))
LOG_RETENTION_DAYS = max(1, min(90, int(os.getenv("OPEN_API_LOG_RETENTION_DAYS", "7"))))
MAX_TOTAL_LOGS = max(500, int(os.getenv("OPEN_API_MAX_TOTAL_LOGS", "10000")))
_LOG_USER_PRUNE_BATCH = 20
_LOG_GLOBAL_PRUNE_BATCH = 500
_LOG_GLOBAL_PRUNE_INTERVAL_SEC = 600.0
_MAX_RATE_KEYS = 10_000

_init_lock = threading.Lock()
_initialized: set[Path] = set()
_rate_lock = threading.Lock()
_rpm_buckets: OrderedDict[str, deque[float]] = OrderedDict()
_playground_daily: OrderedDict[tuple[str, str], int] = OrderedDict()
_token_daily_mem: OrderedDict[tuple[int, str], int] = OrderedDict()
_internal_daily: OrderedDict[tuple[str, str, str], int] = OrderedDict()
_tile_daily_mem: OrderedDict[tuple[int, str], int] = OrderedDict()
_grid_daily_mem: OrderedDict[tuple[int, str], int] = OrderedDict()
_grid_bbox_daily_mem: OrderedDict[tuple[int, str], int] = OrderedDict()
_tile_token_cache: OrderedDict[str, tuple[float, dict[str, Any] | None]] = OrderedDict()
_tile_usage_buf: dict[tuple[int, str, str], dict[str, Any]] = {}
_TILE_TOKEN_CACHE_TTL_SEC = 30.0
_TILE_TOKEN_CACHE_MAX = 1024
_TILE_USAGE_FLUSH_COUNT = 50
_TILE_USAGE_FLUSH_SEC = 60.0
DEFAULT_TILE_RPM_LIMIT = max(0, int(os.getenv("OPEN_API_TILE_RPM_LIMIT", "3600")))
DEFAULT_TILE_DAILY_LIMIT = max(0, int(os.getenv("OPEN_API_TILE_DAILY_LIMIT", "200000")))
DEFAULT_GRID_RPM_LIMIT = max(0, int(os.getenv("OPEN_API_GRID_RPM_LIMIT", "120")))
DEFAULT_GRID_DAILY_LIMIT = max(0, int(os.getenv("OPEN_API_GRID_DAILY_LIMIT", "5000")))
DEFAULT_GRID_BBOX_RPM_LIMIT = max(0, int(os.getenv("OPEN_API_GRID_BBOX_RPM_LIMIT", "30")))
DEFAULT_GRID_BBOX_DAILY_LIMIT = max(0, int(os.getenv("OPEN_API_GRID_BBOX_DAILY_LIMIT", "1000")))
_log_prune_lock = threading.Lock()
_last_global_prune: dict[Path, float] = {}
_global_write_counts: dict[Path, int] = {}
_user_write_counts: OrderedDict[tuple[Path, int], int] = OrderedDict()


def _touch_rpm_bucket(bucket_key: str) -> deque[float]:
    q = _rpm_buckets.get(bucket_key)
    if q is None:
        q = deque()
        _rpm_buckets[bucket_key] = q
        while len(_rpm_buckets) > _MAX_RATE_KEYS:
            _rpm_buckets.popitem(last=False)
    else:
        _rpm_buckets.move_to_end(bucket_key)
    return q


def _inc_daily_counter(table: OrderedDict, key: tuple, today: str, day_idx: int, new_value: int) -> None:
    if len(table) > _MAX_RATE_KEYS:
        for k in list(table.keys()):
            if k[day_idx] != today:
                table.pop(k, None)
        while len(table) > _MAX_RATE_KEYS:
            table.popitem(last=False)
    table[key] = new_value
    table.move_to_end(key)

SHANGHAI_TZ = timezone(timedelta(hours=8))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _today_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _month_prefix_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def invalidate_tile_token_cache() -> None:
    """密钥状态变更或吊销时立即清空瓦片鉴权内存缓存。"""
    with _rate_lock:
        _tile_token_cache.clear()


def reset_rate_limit_state() -> None:
    """清空内存限流桶与日志裁剪节流状态（主要供单元测试隔离状态使用）。"""
    with _rate_lock:
        _rpm_buckets.clear()
        _playground_daily.clear()
        _token_daily_mem.clear()
        _internal_daily.clear()
        _tile_daily_mem.clear()
        _grid_daily_mem.clear()
        _grid_bbox_daily_mem.clear()
        _tile_token_cache.clear()
        _tile_usage_buf.clear()
    with _log_prune_lock:
        _last_global_prune.clear()
        _global_write_counts.clear()
        _user_write_counts.clear()


def _effective_token_limits(rpm_limit: int | None, daily_limit: int | None, *, is_admin: bool) -> tuple[int, int]:
    """计算单个 Token 实际生效的 RPM 与日限额（0 表示无限制）。"""
    if is_admin:
        return 0, 0
    if rpm_limit is not None and rpm_limit < 0:
        eff_rpm = 0
    elif rpm_limit and rpm_limit > 0:
        eff_rpm = int(rpm_limit)
    else:
        eff_rpm = SOFT_RPM_LIMIT

    if daily_limit is not None and daily_limit < 0:
        eff_daily = 0
    elif daily_limit and daily_limit > 0:
        eff_daily = int(daily_limit)
    else:
        eff_daily = SOFT_DAILY_LIMIT
    return eff_rpm, eff_daily


def mask_token(prefix: str, suffix: str) -> str:
    return f"{prefix}••••{suffix}"


def _effective_tile_limits(rpm_limit: int | None, daily_limit: int | None, *, is_admin: bool) -> tuple[int, int]:
    """计算单个 Token 实际生效的瓦片 RPM 与日限额（默认 3,600 张/分、200,000 张/日，0 表示无限制）。"""
    if is_admin:
        return 0, 0
    if rpm_limit is not None and rpm_limit < 0:
        eff_rpm = 0
    elif rpm_limit and rpm_limit > 0:
        eff_rpm = max(DEFAULT_TILE_RPM_LIMIT, int(rpm_limit) * 5)
    else:
        eff_rpm = DEFAULT_TILE_RPM_LIMIT

    if daily_limit is not None and daily_limit < 0:
        eff_daily = 0
    elif daily_limit and daily_limit > 0:
        eff_daily = max(DEFAULT_TILE_DAILY_LIMIT, int(daily_limit))
    else:
        eff_daily = DEFAULT_TILE_DAILY_LIMIT
    return eff_rpm, eff_daily


def normalize_key_scope(raw: str | None) -> str:
    val = (raw or KEY_SCOPE_ALL).strip().lower()
    if val not in VALID_KEY_SCOPES:
        raise ValueError("密钥作用域仅支持 all 或 tiles_only")
    return val


def _validate_host_token(host: str, *, allow_single_label: bool) -> None:
    if not host or len(host) > 253:
        raise ValueError(f"无效的域名规则：{host!r}")
    if host == "localhost":
        return
    if _IPV4_RE.match(host):
        parts = host.split(".")
        if all(0 <= int(p) <= 255 for p in parts):
            return
        raise ValueError(f"无效的 IPv4 地址：{host}")
    labels = host.split(".")
    if not allow_single_label and len(labels) < 2:
        raise ValueError(f"域名白名单须包含主域名（如 example.com 或 *.example.com）：{host}")
    for lbl in labels:
        if not _HOST_LABEL_RE.match(lbl):
            raise ValueError(f"无效的域名规则：{host}")


def normalize_allowed_referers(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """规范化 Referer/Origin 域名白名单（支持逗号/换行分隔、URL 自动提取主机、*.domain.tld 与可选端口）。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = [t for t in re.split(r"[\s,;，；]+", raw.strip()) if t]
    elif isinstance(raw, (list, tuple)):
        tokens = []
        for item in raw:
            if item is None:
                continue
            tokens.extend(t for t in re.split(r"[\s,;，；]+", str(item).strip()) if t)
    else:
        raise ValueError("域名白名单格式不正确")

    cleaned: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        s = tok.strip().lower()
        if not s:
            continue
        if s in ("*", "*:*", "*/*"):
            raise ValueError("通配符必须指定主域名（如 *.example.com）；如需不限域名请留空")
        if "://" in s:
            s = s.split("://", 1)[1]
        for sep in ("/", "?", "#"):
            if sep in s:
                s = s.split(sep, 1)[0]
        if "@" in s:
            raise ValueError(f"域名白名单不允许包含用户信息：{tok}")
        s = s.rstrip(".")
        if not s:
            continue

        port_str = ""
        host_part = s
        if ":" in s:
            if s.count(":") > 1:
                raise ValueError(f"无效的域名或端口规则：{tok}")
            host_part, port_raw = s.rsplit(":", 1)
            if not port_raw.isdigit():
                raise ValueError(f"端口号必须为数字：{tok}")
            port_num = int(port_raw)
            if not (1 <= port_num <= 65535):
                raise ValueError(f"端口号须在 1–65535 之间：{tok}")
            port_str = f":{port_num}"

        host_part = host_part.rstrip(".")
        if host_part.startswith("*."):
            base = host_part[2:]
            if "*" in base:
                raise ValueError(f"通配符仅允许出现在最左侧（如 *.example.com）：{tok}")
            if _IPV4_RE.match(base) or base == "localhost":
                raise ValueError(f"IP 或 localhost 不支持通配符前缀：{tok}")
            _validate_host_token(base, allow_single_label=False)
            norm = f"*.{base}{port_str}"
        else:
            if "*" in host_part:
                raise ValueError(f"通配符仅允许 *.domain.tld 形式：{tok}")
            _validate_host_token(host_part, allow_single_label=False)
            norm = f"{host_part}{port_str}"

        if norm not in seen:
            seen.add(norm)
            cleaned.append(norm)
            if len(cleaned) > MAX_ALLOWED_REFERERS:
                raise ValueError(f"单个密钥最多配置 {MAX_ALLOWED_REFERERS} 条域名白名单规则")
    return cleaned


def parse_allowed_referers(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip().lower() for item in str(raw).split(",") if item.strip()]


def extract_request_host_port(*, origin: str | None, referer: str | None) -> tuple[str, int] | None:
    """从 Origin（优先）或 Referer 请求头提取小写主机名与端口。"""
    for raw_val in (origin, referer):
        val = (raw_val or "").strip()
        if not val or val.lower() == "null":
            continue
        try:
            parsed = urlsplit(val)
        except ValueError:
            continue
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            continue
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            continue
        try:
            port = parsed.port
        except ValueError:
            continue
        eff_port = int(port) if port is not None else (443 if scheme == "https" else 80)
        return host, eff_port
    return None


def match_referer_whitelist(
    allowed_patterns: list[str],
    *,
    origin: str | None,
    referer: str | None,
) -> bool:
    """校验请求 Origin / Referer 是否命中密钥域名白名单；白名单非空且缺失合法来源头时拒绝。"""
    if not allowed_patterns:
        return True
    hp = extract_request_host_port(origin=origin, referer=referer)
    if hp is None:
        return False
    req_host, req_port = hp
    for pat in allowed_patterns:
        pat_host = pat
        pat_port: int | None = None
        if ":" in pat:
            pat_host, p_raw = pat.rsplit(":", 1)
            try:
                pat_port = int(p_raw)
            except ValueError:
                continue
        if pat_port is not None and req_port != pat_port:
            continue
        if pat_host.startswith("*."):
            suffix = pat_host[1:]  # 包含前导点号（如 ".example.com"），杜绝 evil-example.com 绕过
            if req_host.endswith(suffix) and len(req_host) > len(suffix):
                return True
        elif req_host == pat_host:
            return True
    return False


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
                key_plain TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL DEFAULT 'all',
                allowed_referers TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                rpm_limit INTEGER NOT NULL DEFAULT 0,
                daily_limit INTEGER NOT NULL DEFAULT 0,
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
                tile_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (api_key_id, day)
            );
            CREATE INDEX IF NOT EXISTS idx_api_usage_user_day ON api_usage_daily(user_id, day);

            CREATE TABLE IF NOT EXISTS api_endpoint_daily (
                day TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                client_type TEXT NOT NULL DEFAULT 'rest',
                request_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                cache_hit_count INTEGER NOT NULL DEFAULT 0,
                latency_sum_ms INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, endpoint, client_type)
            );
            CREATE INDEX IF NOT EXISTS idx_api_ep_daily_day ON api_endpoint_daily(day);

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
            CREATE INDEX IF NOT EXISTS idx_api_logs_created_at ON api_request_logs(created_at);
            """
        )
        cols = {r[1] for r in c.execute("PRAGMA table_info(api_keys)")}
        if "key_plain" not in cols:
            c.execute("ALTER TABLE api_keys ADD COLUMN key_plain TEXT NOT NULL DEFAULT ''")
        if "scope" not in cols:
            c.execute("ALTER TABLE api_keys ADD COLUMN scope TEXT NOT NULL DEFAULT 'all'")
        if "allowed_referers" not in cols:
            c.execute("ALTER TABLE api_keys ADD COLUMN allowed_referers TEXT NOT NULL DEFAULT ''")
        usage_cols = {r[1] for r in c.execute("PRAGMA table_info(api_usage_daily)")}
        if "tile_count" not in usage_cols:
            c.execute("ALTER TABLE api_usage_daily ADD COLUMN tile_count INTEGER NOT NULL DEFAULT 0")
        mig = c.execute(
            "SELECT value FROM meta WHERE key='open_api_daily_limit_migration'"
        ).fetchone()
        if not mig or mig[0] != "2026-12-200k":
            # 历史按旧默认配额（2000 或 10000）写入的 Token 迁移为 0（跟随系统默认 200,000/日），
            # 保留管理员自定义限额与 -1（不限流）配置。
            c.execute(
                """
                UPDATE api_keys
                SET rpm_limit = CASE WHEN rpm_limit IN (60, 120) THEN 0 ELSE rpm_limit END,
                    daily_limit = 0
                WHERE daily_limit IN (2000, 10000)
                """
            )
            c.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('open_api_daily_limit_migration', ?)",
                ("2026-12-200k",),
            )
        ep_mig = c.execute(
            "SELECT value FROM meta WHERE key='api_endpoint_daily_backfill_v1'"
        ).fetchone()
        if not ep_mig:
            # 将现存明细日志一次性汇总回填到日级聚合表，避免上线初期接口/通道分布为空
            c.execute(
                """
                INSERT OR IGNORE INTO api_endpoint_daily(
                    day, endpoint, client_type, request_count, error_count, cache_hit_count, latency_sum_ms
                )
                SELECT
                    date(substr(created_at, 1, 19), '+8 hours') AS day,
                    COALESCE(NULLIF(endpoint, ''), 'unknown') AS endpoint,
                    COALESCE(NULLIF(client_type, ''), 'rest') AS client_type,
                    COUNT(*) AS request_count,
                    SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END) AS error_count,
                    SUM(CASE WHEN cache_hit != 0 THEN 1 ELSE 0 END) AS cache_hit_count,
                    SUM(COALESCE(latency_ms, 0)) AS latency_sum_ms
                FROM api_request_logs
                WHERE created_at IS NOT NULL AND length(created_at) >= 19
                GROUP BY 1, 2, 3
                """
            )
            c.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('api_endpoint_daily_backfill_v1', '1')"
            )
        _prune_logs_in_conn(c)
    with _log_prune_lock:
        _last_global_prune[target] = time.monotonic()
        _global_write_counts[target] = 0
    _initialized.add(target)


def get_or_create_user_token(user_id: int) -> dict[str, Any]:
    """每个用户默认持有唯一一个全能专属 Token（scope='all'）；首次获取时自动创建，不影响前端瓦片专用 Key。"""
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT id, name, key_plain, created_at, last_used_at
            FROM api_keys
            WHERE user_id=? AND status='active' AND scope='all' AND key_plain!=''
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
        # 仅替换旧版无明文或失效的全能 Token，保留前端瓦片专用 Key
        quota_row = c.execute(
            """
            SELECT rpm_limit, daily_limit
            FROM api_keys
            WHERE user_id=? AND status!='revoked'
            ORDER BY (scope='all') DESC, id DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        init_rpm = int(quota_row["rpm_limit"]) if quota_row else 0
        init_daily = int(quota_row["daily_limit"]) if quota_row else 0
        c.execute(
            "UPDATE api_keys SET status='revoked' WHERE user_id=? AND scope='all' AND status!='revoked'",
            (user_id,),
        )
        raw_secret = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
        plain = f"{TOKEN_PREFIX}{raw_secret}"
        now_iso = _utc_now().isoformat()
        c.execute(
            """
            INSERT INTO api_keys(user_id, name, key_prefix, key_suffix, key_hash, key_plain, scope, allowed_referers, status, rpm_limit, daily_limit, expires_at, created_at)
            VALUES (?, '专属 Token', ?, ?, ?, ?, 'all', '', 'active', ?, ?, NULL, ?)
            """,
            (user_id, plain[:12], plain[-4:], hash_token(plain), plain, init_rpm, init_daily, now_iso),
        )
    return {"token": plain, "created_at": now_iso, "last_used_at": None}


def reset_user_token(user_id: int) -> dict[str, Any]:
    """吊销旧的全能专属 Token 并重新生成一把新 Token（不影响前端瓦片专用 Key）。"""
    initialize()
    with vpp_store.db() as c:
        c.execute(
            "UPDATE api_keys SET status='revoked' WHERE user_id=? AND scope='all' AND status!='revoked'",
            (user_id,),
        )
    invalidate_tile_token_cache()
    return get_or_create_user_token(user_id)


def create_key(
    user_id: int,
    name: str,
    expires_days: int | None = None,
    *,
    scope: str = KEY_SCOPE_ALL,
    allowed_referers: str | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    initialize()
    clean_scope = normalize_key_scope(scope)
    clean_referers = normalize_allowed_referers(allowed_referers)
    default_name = "前端瓦片专用 Key" if clean_scope == KEY_SCOPE_TILES_ONLY else "默认 API Key"
    clean_name = (name or "").strip()[:60] or default_name
    prefix_head = TILE_TOKEN_PREFIX if clean_scope == KEY_SCOPE_TILES_ONLY else TOKEN_PREFIX

    with vpp_store.db() as c:
        active_cnt = c.execute(
            "SELECT COUNT(*) FROM api_keys WHERE user_id=? AND status!='revoked'",
            (user_id,),
        ).fetchone()[0]
        if active_cnt >= MAX_ACTIVE_KEYS_PER_USER:
            raise ValueError(f"每个账号最多同时持有 {MAX_ACTIVE_KEYS_PER_USER} 个密钥，请先删除不用的密钥")
        quota_row = c.execute(
            """
            SELECT rpm_limit, daily_limit
            FROM api_keys
            WHERE user_id=? AND status!='revoked'
            ORDER BY (scope='all') DESC, id DESC LIMIT 1
            """,
            (user_id,),
        ).fetchone()
        init_rpm = int(quota_row["rpm_limit"]) if quota_row else 0
        init_daily = int(quota_row["daily_limit"]) if quota_row else 0
        raw_secret = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
        plain = f"{prefix_head}{raw_secret}"
        key_prefix = plain[:12]
        key_suffix = plain[-4:]
        now = _utc_now()
        expires_at = (now + timedelta(days=expires_days)).isoformat() if expires_days else None
        stored_plain = plain if clean_scope == KEY_SCOPE_TILES_ONLY else ""
        cursor = c.execute(
            """
            INSERT INTO api_keys(user_id, name, key_prefix, key_suffix, key_hash, key_plain, scope, allowed_referers, status, rpm_limit, daily_limit, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
            """,
            (
                user_id,
                clean_name,
                key_prefix,
                key_suffix,
                hash_token(plain),
                stored_plain,
                clean_scope,
                ",".join(clean_referers),
                init_rpm,
                init_daily,
                expires_at,
                now.isoformat(),
            ),
        )
        key_id = cursor.lastrowid
    invalidate_tile_token_cache()
    eff_rpm, eff_daily = (
        _effective_tile_limits(init_rpm, init_daily, is_admin=False)
        if clean_scope == KEY_SCOPE_TILES_ONLY
        else _effective_token_limits(init_rpm, init_daily, is_admin=False)
    )
    return {
        "id": key_id,
        "name": clean_name,
        "token": plain,
        "masked_key": mask_token(key_prefix, key_suffix),
        "scope": clean_scope,
        "allowed_referers": clean_referers,
        "status": "active",
        "rpm_limit": eff_rpm,
        "daily_limit": eff_daily,
        "expires_at": expires_at,
        "created_at": now.isoformat(),
    }


def update_key(
    user_id: int,
    key_id: int,
    *,
    name: str | None = None,
    status: str | None = None,
    allowed_referers: Any = _UNSET,
) -> dict[str, Any] | None:
    initialize()
    next_referers_str: str | None = None
    if allowed_referers is not _UNSET:
        next_referers_str = ",".join(normalize_allowed_referers(allowed_referers))
    with vpp_store.db() as c:
        row = c.execute(
            "SELECT * FROM api_keys WHERE id=? AND user_id=? AND status!='revoked'",
            (key_id, user_id),
        ).fetchone()
        if not row:
            return None
        next_name = (name.strip()[:60] if name is not None else row["name"]) or row["name"]
        next_status = status if status in ("active", "disabled") else row["status"]
        final_referers = row["allowed_referers"] if next_referers_str is None else next_referers_str
        c.execute(
            "UPDATE api_keys SET name=?, status=?, allowed_referers=? WHERE id=? AND user_id=?",
            (next_name, next_status, final_referers, key_id, user_id),
        )
        updated = c.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
        total_req = int(
            c.execute(
                "SELECT COALESCE(SUM(request_count), 0) FROM api_usage_daily WHERE api_key_id=?",
                (key_id,),
            ).fetchone()[0]
            or 0
        )
    invalidate_tile_token_cache()
    return _format_key_row(updated, total_req)


def revoke_key(user_id: int, key_id: int) -> bool:
    initialize()
    with vpp_store.db() as c:
        cur = c.execute(
            "UPDATE api_keys SET status='revoked' WHERE id=? AND user_id=? AND status!='revoked'",
            (key_id, user_id),
        )
        revoked = cur.rowcount > 0
    if revoked:
        invalidate_tile_token_cache()
    return revoked


def _format_key_row(row: Any, total_requests: int) -> dict[str, Any]:
    row_keys = set(row.keys()) if hasattr(row, "keys") else set()
    scope = str(row["scope"] or KEY_SCOPE_ALL) if "scope" in row_keys else KEY_SCOPE_ALL
    referers_raw = row["allowed_referers"] if "allowed_referers" in row_keys else ""
    plain = str(row["key_plain"] or "") if "key_plain" in row_keys else ""
    out: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "masked_key": mask_token(row["key_prefix"], row["key_suffix"]),
        "scope": scope,
        "allowed_referers": parse_allowed_referers(referers_raw),
        "status": row["status"],
        "rpm_limit": row["rpm_limit"],
        "daily_limit": row["daily_limit"],
        "expires_at": row["expires_at"],
        "last_used_at": row["last_used_at"],
        "created_at": row["created_at"],
        "total_requests": total_requests,
    }
    if scope == KEY_SCOPE_TILES_ONLY and plain:
        out["token"] = plain
    return out


def user_dashboard(user_id: int) -> dict[str, Any]:
    initialize()
    flush_tile_usage_buffers()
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
    user_row = None
    with vpp_store.db() as c:
        user_row = c.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
    is_admin = bool(user_row and vpp_auth.is_admin_email(user_row["email"]))
    quota_keys = [k for k in keys if k["scope"] == KEY_SCOPE_ALL] or keys
    raw_daily = -1 if any(k["daily_limit"] < 0 for k in quota_keys) else max((k["daily_limit"] for k in quota_keys), default=0)
    raw_rpm = -1 if any(k["rpm_limit"] < 0 for k in quota_keys) else max((k["rpm_limit"] for k in quota_keys), default=0)
    rpm_limit, daily_limit = _effective_token_limits(raw_rpm, raw_daily, is_admin=is_admin)
    tile_rpm_limit, tile_daily_limit = _effective_tile_limits(raw_rpm, raw_daily, is_admin=is_admin)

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
            "tile_rpm_limit": tile_rpm_limit,
            "tile_daily_limit": tile_daily_limit,
            "active_keys": active_count,
            "max_keys": MAX_ACTIVE_KEYS_PER_USER,
        },
        "keys": keys,
        "trend": trend,
        "logs": logs,
    }


def verify_and_consume_token(
    token: str,
    *,
    origin: str | None = None,
    referer: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, int, dict[str, str]]:
    """校验 API Token 并执行作用域、域名白名单与个人免费软性防刷限流（默认 120 RPM / 200,000 次/日，管理员免限流）。"""
    initialize()
    clean = (token or "").strip()
    if not clean:
        return None, "缺少 API Token，请在 Header 中传入 Authorization: Bearer <token> 或参数 ?apikey=<token>", 401, {}

    today = _today_cn()
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT k.id, k.user_id, k.name, k.scope, k.allowed_referers, k.status, k.expires_at, k.rpm_limit, k.daily_limit, u.email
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

        key_scope = str(row["scope"] or KEY_SCOPE_ALL)
        if key_scope == KEY_SCOPE_TILES_ONLY:
            return None, "该 Key 为前端瓦片专用 Key，仅支持 /api/v1/meteo/tiles/* 接口；调用数据接口请使用全能 API Token", 403, {}

        allowed_refs = parse_allowed_referers(row["allowed_referers"])
        if allowed_refs and not match_referer_whitelist(allowed_refs, origin=origin, referer=referer):
            return None, "请求来源域名不在该 Key 的白名单中", 403, {}

        db_today_count = int(
            c.execute(
                "SELECT COALESCE(SUM(request_count), 0) FROM api_usage_daily WHERE user_id=? AND day=?",
                (row["user_id"], today),
            ).fetchone()[0]
            or 0
        )

    is_admin = vpp_auth.is_admin_email(row["email"])
    eff_rpm, eff_daily = _effective_token_limits(row["rpm_limit"], row["daily_limit"], is_admin=is_admin)
    rate_headers: dict[str, str] = {}

    if eff_rpm > 0 or eff_daily > 0:
        now_mono = time.monotonic()
        user_id = int(row["user_id"])
        bucket_key = f"tok:{user_id}"
        daily_key = (user_id, today)
        with _rate_lock:
            used_today = max(db_today_count, _token_daily_mem.get(daily_key, 0))
            if eff_daily > 0 and used_today >= eff_daily:
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = "0"
                rate_headers["Retry-After"] = "3600"
                return (
                    None,
                    f"今日 API 调用已达个人免费软性限额（{eff_daily} 次/日），次日 00:00 (UTC+8) 自动重置；如需更高配额请联系管理员免费扩容",
                    429,
                    rate_headers,
                )

            q = _touch_rpm_bucket(bucket_key)
            while q and now_mono - q[0] > 60.0:
                q.popleft()
            if eff_rpm > 0 and len(q) >= eff_rpm:
                retry_after = max(1, int(60.0 - (now_mono - q[0])))
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = "0"
                if eff_daily > 0:
                    rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                    rate_headers["X-RateLimit-Remaining-Day"] = str(max(0, eff_daily - used_today))
                rate_headers["Retry-After"] = str(retry_after)
                return (
                    None,
                    f"请求过于频繁，已触发个人免费额度防刷保护（{eff_rpm} 次/分钟），请约 {retry_after} 秒后重试或降低并发频次",
                    429,
                    rate_headers,
                )

            if eff_rpm > 0:
                q.append(now_mono)
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = str(max(0, eff_rpm - len(q)))
            if eff_daily > 0:
                new_used = used_today + 1
                _inc_daily_counter(_token_daily_mem, daily_key, today, 1, new_used)
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = str(max(0, eff_daily - new_used))

    return (
        {
            "id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
            "scope": key_scope,
            "is_admin": is_admin,
            "rpm_limit": int(row["rpm_limit"] or 0),
            "daily_limit": int(row["daily_limit"] or 0),
        },
        None,
        200,
        rate_headers,
    )


def identify_token_actor(token: str) -> dict[str, Any] | None:
    """轻量只读校验全能 Token 归属（用于公开前端接口提额，不消耗 Open API 日配额；前端瓦片专用 Key 不予提权）。"""
    clean = (token or "").strip()
    if not clean:
        return None
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT k.user_id, k.scope, k.status, k.expires_at, u.email
            FROM api_keys k
            JOIN users u ON u.id = k.user_id
            WHERE k.key_hash=?
            """,
            (hash_token(clean),),
        ).fetchone()
    if not row or row["status"] != "active":
        return None
    if str(row["scope"] or KEY_SCOPE_ALL) != KEY_SCOPE_ALL:
        return None
    if row["expires_at"]:
        try:
            if datetime.fromisoformat(row["expires_at"]) < _utc_now():
                return None
        except ValueError:
            pass
    email = str(row["email"] or "")
    return {
        "user_id": int(row["user_id"]),
        "email": email,
        "is_admin": vpp_auth.is_admin_email(email),
    }


# 公开交互接口防全库拖取策略：(anon_rpm, anon_daily, auth_rpm, auth_daily, label, guide)
PUBLIC_ENDPOINT_POLICIES: dict[str, tuple[int, int, int, int, str, str]] = {
    "site-forecast": (
        30,
        300,
        120,
        5000,
        "站点预测内部接口",
        "程序化批量调用请免费领取个人 Token 并改用 /api/v1/meteo/power-forecast",
    ),
    "site-satellite": (
        20,
        200,
        90,
        3000,
        "站点卫星辐射内部接口",
        "程序化批量调用请免费领取个人 Token 并改用 /api/v1/meteo/power-forecast",
    ),
    "distributed-pv-projects": (
        25,
        80,
        60,
        600,
        "分布式光伏项目明细接口",
        "如需批量获取全国场站与分布式光伏全量数据，请免费登录后通过「场站数据集下载」(/api/stations/dataset/download) 一键导出 CSV/GeoJSON",
    ),
    "distributed-pv-counties": (
        30,
        120,
        60,
        600,
        "分布式光伏县级台账接口",
        "如需批量获取全国县级分布式光伏全量台账，请免费登录后通过 /api/stations/dataset/download 一键导出",
    ),
    "meteo-stations": (
        30,
        200,
        60,
        1000,
        "场站目录检索接口",
        "如需导出全国 17,842 个新能源场站全量目录，请免费登录后使用 /api/stations/dataset/download 一键导出，或携带个人 API Token 查询",
    ),
    "price-day": (
        30,
        150,
        90,
        600,
        "现货电价看板接口",
        "程序化批量获取省级电力现货电价请免费领取个人 Token 并改用 /api/v1/meteo/spot-price",
    ),
    "price-nexus": (
        25,
        120,
        60,
        400,
        "电价与风光联动接口",
        "程序化批量获取电价与功率数据请免费领取个人 Token 并改用 /api/v1/meteo/spot-price 与 /api/v1/meteo/power-forecast",
    ),
}

# 跨 IP 共享的匿名非浏览器脚本配额（rpm, daily）：专门拦截代理池轮换 IP 抓取，不影响正常浏览器及已登录/持 Token 用户
ANONYMOUS_SCRIPT_UA_POLICIES: dict[str, tuple[int, int]] = {
    "distributed-pv-projects": (10, 30),
    "distributed-pv-counties": (10, 30),
    "price-day": (10, 30),
    "price-nexus": (10, 30),
    "site-forecast": (15, 60),
    "site-satellite": (15, 60),
    "meteo-stations": (20, 120),
}

_BROWSER_ENGINE_HINTS = (
    "applewebkit/",
    "gecko/",
    "firefox/",
    "chrome/",
    "safari/",
    "edg/",
    "micromessenger",
    "harmonyos",
)
_SCRIPT_UA_HINTS = (
    "headless",
    "playwright",
    "puppeteer",
    "selenium",
    "scrapy",
    "python",
    "curl/",
    "wget/",
    "httpx",
    "urllib",
    "okhttp",
    "go-http-client",
    "node",
    "undici",
    "axios",
    "postman",
    "insomnia",
)


def _anonymous_script_fingerprint(user_agent: str) -> str | None:
    """识别匿名非浏览器脚本/自定义爬虫 UA；正常桌面与移动浏览器以及单测 testclient 返回 None。"""
    raw = (user_agent or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low == "testclient" or low.startswith("testclient/"):
        return None
    if len(low) < 8:
        return "ua:short"
    is_browser = (
        "mozilla/5.0" in low
        and any(tok in low for tok in _BROWSER_ENGINE_HINTS)
        and not any(bad in low for bad in _SCRIPT_UA_HINTS)
    )
    if is_browser:
        return None
    # 归并版本号差异（如 QingchuanClient/1.0 -> qingchuanclient），防止微调 UA 版本号绕过
    first_tok = low.split()[0].split("/")[0][:48]
    return f"ua:{first_tok or 'script'}"


def check_public_endpoint_rate_limit(
    client_key: str,
    endpoint: str,
    *,
    authenticated: bool,
    is_admin: bool = False,
    user_agent: str = "",
) -> tuple[bool, str | None, dict[str, str]]:
    """公开前端交互/目录接口统一轻量防爬限流（不影响正常浏览，拦截单 IP 与代理池遍历脚本）。"""
    if is_admin:
        return True, None, {}
    policy = PUBLIC_ENDPOINT_POLICIES.get(endpoint, PUBLIC_ENDPOINT_POLICIES["site-forecast"])
    anon_rpm, anon_daily, auth_rpm, auth_daily, label, guide = policy
    rpm_limit = auth_rpm if authenticated else anon_rpm
    daily_limit = auth_daily if authenticated else anon_daily

    now_mono = time.monotonic()
    today = _today_cn()
    bucket_key = f"pub:{endpoint}:{client_key}"
    daily_key = (endpoint, client_key, today)
    ua_fp = None if authenticated else _anonymous_script_fingerprint(user_agent)
    ua_policy = ANONYMOUS_SCRIPT_UA_POLICIES.get(endpoint) if ua_fp else None

    with _rate_lock:
        if ua_fp and ua_policy:
            ua_rpm_limit, ua_daily_limit = ua_policy
            ua_daily_key = (f"ua:{endpoint}", ua_fp, today)
            ua_used = _internal_daily.get(ua_daily_key, 0)
            if ua_used >= ua_daily_limit:
                headers = {
                    "X-RateLimit-Limit-Day": str(ua_daily_limit),
                    "X-RateLimit-Remaining-Day": "0",
                    "Retry-After": "3600",
                }
                return (
                    False,
                    f"{label}检测到匿名脚本批量抓取已触发日保护上限（{ua_daily_limit} 次/日）；{guide}",
                    headers,
                )
            ua_q = _touch_rpm_bucket(f"pub-ua:{endpoint}:{ua_fp}")
            while ua_q and now_mono - ua_q[0] > 60.0:
                ua_q.popleft()
            if len(ua_q) >= ua_rpm_limit:
                retry_after = max(1, int(60.0 - (now_mono - ua_q[0])))
                headers = {
                    "X-RateLimit-Limit-Minute": str(ua_rpm_limit),
                    "X-RateLimit-Remaining-Minute": "0",
                    "X-RateLimit-Limit-Day": str(ua_daily_limit),
                    "X-RateLimit-Remaining-Day": str(max(0, ua_daily_limit - ua_used)),
                    "Retry-After": str(retry_after),
                }
                return (
                    False,
                    f"{label}检测到匿名脚本高频抓取（{ua_rpm_limit} 次/分钟），请约 {retry_after} 秒后再试；{guide}",
                    headers,
                )

        used = _internal_daily.get(daily_key, 0)
        if used >= daily_limit:
            headers = {
                "X-RateLimit-Limit-Day": str(daily_limit),
                "X-RateLimit-Remaining-Day": "0",
                "Retry-After": "3600",
            }
            return (
                False,
                f"{label}已达单日调用保护上限（{daily_limit} 次/日）；{guide}",
                headers,
            )

        q = _touch_rpm_bucket(bucket_key)
        while q and now_mono - q[0] > 60.0:
            q.popleft()
        if len(q) >= rpm_limit:
            retry_after = max(1, int(60.0 - (now_mono - q[0])))
            headers = {
                "X-RateLimit-Limit-Minute": str(rpm_limit),
                "X-RateLimit-Remaining-Minute": "0",
                "X-RateLimit-Limit-Day": str(daily_limit),
                "X-RateLimit-Remaining-Day": str(max(0, daily_limit - used)),
                "Retry-After": str(retry_after),
            }
            return (
                False,
                f"{label}请求过于频繁（{rpm_limit} 次/分钟），请约 {retry_after} 秒后再试；{guide}",
                headers,
            )

        q.append(now_mono)
        _inc_daily_counter(_internal_daily, daily_key, today, 2, used + 1)
        if ua_fp and ua_policy:
            ua_q.append(now_mono)
            _inc_daily_counter(_internal_daily, ua_daily_key, today, 2, ua_used + 1)
        headers = {
            "X-RateLimit-Limit-Minute": str(rpm_limit),
            "X-RateLimit-Remaining-Minute": str(max(0, rpm_limit - len(q))),
            "X-RateLimit-Limit-Day": str(daily_limit),
            "X-RateLimit-Remaining-Day": str(max(0, daily_limit - (used + 1))),
        }
    return True, None, headers


def check_internal_site_rate_limit(
    client_key: str,
    endpoint: str,
    *,
    authenticated: bool,
    user_agent: str = "",
) -> tuple[bool, str | None, dict[str, str]]:
    """内部未鉴权站点接口（/api/site-forecast、/api/site-satellite）轻量防刷限流。"""
    return check_public_endpoint_rate_limit(
        client_key, endpoint, authenticated=authenticated, user_agent=user_agent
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
        used = _playground_daily.get(daily_key, 0)
        if used >= daily_limit:
            hint = "请登录后继续使用，或创建 API Key 通过接口调用" if not logged_in else "今日在线调试次数已达上限，请使用 API Key 调用"
            return False, f"在线调试已达每日限额（{daily_limit} 次），{hint}"

        q = _touch_rpm_bucket(bucket_key)
        while q and now_mono - q[0] > 60.0:
            q.popleft()
        if len(q) >= rpm_limit:
            return False, f"调试请求过于频繁（{rpm_limit} 次/分钟），请稍候再试"
        q.append(now_mono)
        _inc_daily_counter(_playground_daily, daily_key, today, 1, used + 1)
    return True, None


def _prune_user_logs_in_conn(c: Any, user_id: int, *, max_per_user: int | None = None) -> int:
    """按单用户上限裁剪 api_request_logs（走 idx_api_logs_user_id 索引，O(log N) 定位边界）。"""
    cap = max(1, int(MAX_LOGS_PER_USER if max_per_user is None else max_per_user))
    cur = c.execute(
        """
        DELETE FROM api_request_logs
        WHERE user_id=? AND id < (
            SELECT id FROM api_request_logs
            WHERE user_id=?
            ORDER BY id DESC
            LIMIT 1 OFFSET ?
        )
        """,
        (user_id, user_id, cap - 1),
    )
    return int(cur.rowcount) if cur.rowcount and cur.rowcount > 0 else 0


def _prune_logs_in_conn(
    c: Any,
    *,
    retention_days: int | None = None,
    max_total: int | None = None,
) -> dict[str, int]:
    """清理超期（默认 >7 天）与超全局上限（默认 >10,000 条）的 API 明细日志；不影响 api_usage_daily 永久汇总。"""
    days = max(1, int(LOG_RETENTION_DAYS if retention_days is None else retention_days))
    cap = max(1, int(MAX_TOTAL_LOGS if max_total is None else max_total))
    cutoff_iso = (_utc_now() - timedelta(days=days)).isoformat()

    cur_exp = c.execute("DELETE FROM api_request_logs WHERE created_at < ?", (cutoff_iso,))
    deleted_expired = int(cur_exp.rowcount) if cur_exp.rowcount and cur_exp.rowcount > 0 else 0

    cur_over = c.execute(
        """
        DELETE FROM api_request_logs
        WHERE id < (
            SELECT id FROM api_request_logs
            ORDER BY id DESC
            LIMIT 1 OFFSET ?
        )
        """,
        (cap - 1,),
    )
    deleted_overflow = int(cur_over.rowcount) if cur_over.rowcount and cur_over.rowcount > 0 else 0
    return {
        "deleted_expired": deleted_expired,
        "deleted_overflow": deleted_overflow,
    }


def prune_request_logs(
    *,
    retention_days: int | None = None,
    max_total: int | None = None,
) -> dict[str, int]:
    """立即执行一次 API 明细日志过期与全局上限清理，并返回清理统计。"""
    initialize()
    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    with vpp_store.db() as c:
        res = _prune_logs_in_conn(c, retention_days=retention_days, max_total=max_total)
        remaining = int(c.execute("SELECT COUNT(*) FROM api_request_logs").fetchone()[0])
    with _log_prune_lock:
        _last_global_prune[target] = time.monotonic()
        _global_write_counts[target] = 0
    res["remaining"] = remaining
    return res


def maybe_prune_request_logs(*, force: bool = False) -> None:
    """节流触发全局过期清理（默认每 10 分钟最多一次），适用于无写入时后台查看触发过期回收。"""
    initialize()
    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    now_mono = time.monotonic()
    with _log_prune_lock:
        last_ts = _last_global_prune.get(target, 0.0)
        if not force and (now_mono - last_ts) < _LOG_GLOBAL_PRUNE_INTERVAL_SEC:
            return
        _last_global_prune[target] = now_mono
        _global_write_counts[target] = 0
    with vpp_store.db() as c:
        _prune_logs_in_conn(c)


def log_retention_policy(conn: Any | None = None) -> dict[str, int]:
    """返回 API 明细日志保留策略与当前库内留存条数（供管理后台展示）。"""
    if conn is not None:
        current_count = int(conn.execute("SELECT COUNT(*) FROM api_request_logs").fetchone()[0])
    else:
        initialize()
        with vpp_store.db() as c:
            current_count = int(c.execute("SELECT COUNT(*) FROM api_request_logs").fetchone()[0])
    return {
        "retention_days": LOG_RETENTION_DAYS,
        "max_logs_per_user": MAX_LOGS_PER_USER,
        "max_total_logs": MAX_TOTAL_LOGS,
        "current_log_count": current_count,
    }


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

    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    now_mono = time.monotonic()
    should_prune_user = False
    should_prune_global = False
    user_batch = min(_LOG_USER_PRUNE_BATCH, max(1, MAX_LOGS_PER_USER))
    with _log_prune_lock:
        ukey = (target, int(user_id))
        ucnt = _user_write_counts.get(ukey, 0) + 1
        if ucnt >= user_batch:
            should_prune_user = True
            ucnt = 0
        _user_write_counts[ukey] = ucnt
        _user_write_counts.move_to_end(ukey)
        while len(_user_write_counts) > _MAX_RATE_KEYS:
            _user_write_counts.popitem(last=False)

        gcnt = _global_write_counts.get(target, 0) + 1
        last_ts = _last_global_prune.get(target, 0.0)
        if gcnt >= _LOG_GLOBAL_PRUNE_BATCH or (now_mono - last_ts) >= _LOG_GLOBAL_PRUNE_INTERVAL_SEC:
            should_prune_global = True
            _global_write_counts[target] = 0
            _last_global_prune[target] = now_mono
        else:
            _global_write_counts[target] = gcnt

    with vpp_store.db() as c:
        c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now_iso, api_key_id))
        c.execute(
            """
            INSERT INTO api_usage_daily(api_key_id, user_id, day, request_count, error_count, cache_hit_count, tile_count)
            VALUES (?, ?, ?, 1, ?, ?, 0)
            ON CONFLICT(api_key_id, day) DO UPDATE SET
                request_count = request_count + 1,
                error_count = error_count + excluded.error_count,
                cache_hit_count = cache_hit_count + excluded.cache_hit_count
            """,
            (api_key_id, user_id, today, is_err, is_hit),
        )
        c.execute(
            """
            INSERT INTO api_endpoint_daily(day, endpoint, client_type, request_count, error_count, cache_hit_count, latency_sum_ms)
            VALUES (?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(day, endpoint, client_type) DO UPDATE SET
                request_count = request_count + 1,
                error_count = error_count + excluded.error_count,
                cache_hit_count = cache_hit_count + excluded.cache_hit_count,
                latency_sum_ms = latency_sum_ms + excluded.latency_sum_ms
            """,
            (today, endpoint or "unknown", client_type or "rest", is_err, is_hit, max(0, int(latency_ms))),
        )
        c.execute(
            """
            INSERT INTO api_request_logs(api_key_id, user_id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (api_key_id, user_id, key_name, endpoint, params_summary[:180], status_code, int(latency_ms), is_hit, client_type, now_iso),
        )
        # 批量触发单用户滚动上限与全局 TTL/上限清理，兼顾 5 万次/日高吞吐写入性能与 SQLite 体积封顶
        if should_prune_user:
            _prune_user_logs_in_conn(c, user_id)
        if should_prune_global:
            _prune_logs_in_conn(c)


def _lookup_tile_token_cached(clean_token: str) -> dict[str, Any] | None:
    """高并发瓦片鉴权专用的 30 秒内存 Token 查找缓存，避免每张瓦片击打 SQLite。"""
    key_hash = hash_token(clean_token)
    now_mono = time.monotonic()
    with _rate_lock:
        cached = _tile_token_cache.get(key_hash)
        if cached is not None and (now_mono - cached[0]) < _TILE_TOKEN_CACHE_TTL_SEC:
            _tile_token_cache.move_to_end(key_hash)
            return dict(cached[1]) if cached[1] is not None else None

    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT k.id, k.user_id, k.name, k.scope, k.allowed_referers, k.status, k.expires_at, k.rpm_limit, k.daily_limit, u.email
            FROM api_keys k
            JOIN users u ON u.id = k.user_id
            WHERE k.key_hash=?
            """,
            (key_hash,),
        ).fetchone()
    entry: dict[str, Any] | None = (
        {
            "id": int(row["id"]),
            "user_id": int(row["user_id"]),
            "name": str(row["name"]),
            "scope": str(row["scope"] or KEY_SCOPE_ALL),
            "allowed_referers": parse_allowed_referers(row["allowed_referers"]),
            "status": str(row["status"]),
            "expires_at": row["expires_at"],
            "rpm_limit": int(row["rpm_limit"] or 0),
            "daily_limit": int(row["daily_limit"] or 0),
            "email": str(row["email"] or ""),
        }
        if row
        else None
    )
    with _rate_lock:
        _tile_token_cache[key_hash] = (now_mono, entry)
        _tile_token_cache.move_to_end(key_hash)
        while len(_tile_token_cache) > _TILE_TOKEN_CACHE_MAX:
            _tile_token_cache.popitem(last=False)
    return dict(entry) if entry is not None else None


def verify_and_consume_tile_token(
    token: str,
    *,
    consume: bool = True,
    origin: str | None = None,
    referer: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, int, dict[str, str]]:
    """高速校验瓦片 API Token（支持全能 Token 与前端瓦片专用 Key + 域名白名单）并执行独立限流（默认 3,600 张/分、200,000 张/日）。"""
    clean = (token or "").strip()
    if not clean:
        return None, "缺少 API Token，请在 Header 中传入 Authorization: Bearer <token> 或参数 ?apikey=<token>", 401, {}

    row = _lookup_tile_token_cached(clean)
    if not row or row["status"] == "revoked":
        return None, "API Token 无效或已重置", 401, {}
    if row["status"] != "active":
        return None, "API Token 未启用", 401, {}
    if row["expires_at"]:
        try:
            if datetime.fromisoformat(str(row["expires_at"])) < _utc_now():
                return None, "API Token 已过期", 401, {}
        except ValueError:
            pass

    allowed_refs = list(row.get("allowed_referers") or [])
    if allowed_refs and not match_referer_whitelist(allowed_refs, origin=origin, referer=referer):
        return (
            None,
            "请求来源域名不在该瓦片 Key 的白名单中",
            403,
            {"X-Tile-Auth-Error": "referer"},
        )

    is_admin = vpp_auth.is_admin_email(row["email"])
    eff_rpm, eff_daily = _effective_tile_limits(row["rpm_limit"], row["daily_limit"], is_admin=is_admin)
    rate_headers: dict[str, str] = {}

    if consume and (eff_rpm > 0 or eff_daily > 0):
        now_mono = time.monotonic()
        today = _today_cn()
        user_id = int(row["user_id"])
        bucket_key = f"tile:{user_id}"
        daily_key = (user_id, today)
        with _rate_lock:
            used_today = _tile_daily_mem.get(daily_key, 0)
            if eff_daily > 0 and used_today >= eff_daily:
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = "0"
                rate_headers["Retry-After"] = "3600"
                rate_headers["X-Tile-Auth-Error"] = "ratelimit"
                return (
                    None,
                    f"今日瓦片请求已达免费软性限额（{eff_daily} 张/日），次日 00:00 (UTC+8) 自动重置",
                    429,
                    rate_headers,
                )

            q = _touch_rpm_bucket(bucket_key)
            while q and now_mono - q[0] > 60.0:
                q.popleft()
            if eff_rpm > 0 and len(q) >= eff_rpm:
                retry_after = max(1, int(60.0 - (now_mono - q[0])))
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = "0"
                rate_headers["Retry-After"] = str(retry_after)
                rate_headers["X-Tile-Auth-Error"] = "ratelimit"
                return (
                    None,
                    f"瓦片请求过于频繁（上限 {eff_rpm} 张/分钟），请约 {retry_after} 秒后重试",
                    429,
                    rate_headers,
                )

            if eff_rpm > 0:
                q.append(now_mono)
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = str(max(0, eff_rpm - len(q)))
            if eff_daily > 0:
                new_used = used_today + 1
                _inc_daily_counter(_tile_daily_mem, daily_key, today, 1, new_used)
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = str(max(0, eff_daily - new_used))

    return (
        {
            "id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
            "scope": row.get("scope", KEY_SCOPE_ALL),
            "allowed_referers": allowed_refs,
            "is_admin": is_admin,
            "rpm_limit": eff_rpm,
            "daily_limit": eff_daily,
        },
        None,
        200,
        rate_headers,
    )


def verify_and_consume_grid_token(
    token: str,
    *,
    has_bbox: bool = False,
    consume: bool = True,
    origin: str | None = None,
    referer: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, int, dict[str, str]]:
    """高速校验原始气象格点 API Token（兼容全能 Token 与前端地图专用 Key + 域名白名单）。

    - 整幅标准东亚格点（has_bbox=False，可命中 Nginx 共享缓存）：默认 120 次/分、5,000 次/日；
    - 自定义 bbox 动态裁剪（has_bbox=True，穿透后端实时切片）：默认 30 次/分、1,000 次/日。
    """
    clean = (token or "").strip()
    if not clean:
        return None, "缺少 API Token，请在 Header 中传入 Authorization: Bearer <token> 或参数 ?apikey=<token>", 401, {}

    row = _lookup_tile_token_cached(clean)
    if not row or row["status"] == "revoked":
        return None, "API Token 无效或已重置", 401, {}
    if row["status"] != "active":
        return None, "API Token 未启用", 401, {}
    if row["expires_at"]:
        try:
            if datetime.fromisoformat(str(row["expires_at"])) < _utc_now():
                return None, "API Token 已过期", 401, {}
        except ValueError:
            pass

    allowed_refs = list(row.get("allowed_referers") or [])
    if allowed_refs and not match_referer_whitelist(allowed_refs, origin=origin, referer=referer):
        return (
            None,
            "请求来源域名不在该 Key 的白名单中",
            403,
            {"X-Tile-Auth-Error": "referer"},
        )

    is_admin = vpp_auth.is_admin_email(row["email"])
    if is_admin:
        eff_rpm, eff_daily = 0, 0
    elif has_bbox:
        eff_rpm, eff_daily = DEFAULT_GRID_BBOX_RPM_LIMIT, DEFAULT_GRID_BBOX_DAILY_LIMIT
    else:
        eff_rpm, eff_daily = DEFAULT_GRID_RPM_LIMIT, DEFAULT_GRID_DAILY_LIMIT

    rate_headers: dict[str, str] = {}
    if consume and (eff_rpm > 0 or eff_daily > 0):
        now_mono = time.monotonic()
        today = _today_cn()
        user_id = int(row["user_id"])
        bucket_key = f"grid_bbox:{user_id}" if has_bbox else f"grid:{user_id}"
        daily_store = _grid_bbox_daily_mem if has_bbox else _grid_daily_mem
        daily_key = (user_id, today)
        label = "bbox 裁剪格点" if has_bbox else "原始格点"
        with _rate_lock:
            used_today = daily_store.get(daily_key, 0)
            if eff_daily > 0 and used_today >= eff_daily:
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = "0"
                rate_headers["Retry-After"] = "3600"
                rate_headers["X-Tile-Auth-Error"] = "ratelimit"
                return (
                    None,
                    f"今日{label}请求已达免费软性限额（{eff_daily} 次/日），次日 00:00 (UTC+8) 自动重置",
                    429,
                    rate_headers,
                )

            q = _touch_rpm_bucket(bucket_key)
            while q and now_mono - q[0] > 60.0:
                q.popleft()
            if eff_rpm > 0 and len(q) >= eff_rpm:
                retry_after = max(1, int(60.0 - (now_mono - q[0])))
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = "0"
                rate_headers["Retry-After"] = str(retry_after)
                rate_headers["X-Tile-Auth-Error"] = "ratelimit"
                return (
                    None,
                    f"{label}请求过于频繁（上限 {eff_rpm} 次/分钟），请约 {retry_after} 秒后重试",
                    429,
                    rate_headers,
                )

            if eff_rpm > 0:
                q.append(now_mono)
                rate_headers["X-RateLimit-Limit-Minute"] = str(eff_rpm)
                rate_headers["X-RateLimit-Remaining-Minute"] = str(max(0, eff_rpm - len(q)))
            if eff_daily > 0:
                new_used = used_today + 1
                _inc_daily_counter(daily_store, daily_key, today, 1, new_used)
                rate_headers["X-RateLimit-Limit-Day"] = str(eff_daily)
                rate_headers["X-RateLimit-Remaining-Day"] = str(max(0, eff_daily - new_used))

    return (
        {
            "id": row["id"],
            "user_id": row["user_id"],
            "name": row["name"],
            "email": row["email"],
            "scope": row.get("scope", KEY_SCOPE_ALL),
            "allowed_referers": allowed_refs,
            "is_admin": is_admin,
            "rpm_limit": eff_rpm,
            "daily_limit": eff_daily,
        },
        None,
        200,
        rate_headers,
    )


def check_playground_tile_rate_limit(
    client_key: str,
    *,
    logged_in: bool,
    is_admin: bool = False,
) -> tuple[bool, str | None]:
    """文档与示例中心地图预览专用瓦片限流：支持平滑拖拽、切换图层与时间轴播放。"""
    if is_admin:
        return True, None
    rpm_limit = 1800 if logged_in else 900
    daily_limit = 50000 if logged_in else 15000
    now_mono = time.monotonic()
    today = _today_cn()
    bucket_key = f"pgtile:{client_key}"
    daily_key = (f"pgtile:{client_key}", today)

    with _rate_lock:
        used = _playground_daily.get(daily_key, 0)
        if used >= daily_limit:
            hint = "请登录后继续预览，或使用个人 API Key 接入瓦片服务" if not logged_in else "今日示例瓦片预览已达上限，请使用 API Key 接入"
            return False, f"示例瓦片预览已达每日限额（{daily_limit} 张），{hint}"

        q = _touch_rpm_bucket(bucket_key)
        while q and now_mono - q[0] > 60.0:
            q.popleft()
        if len(q) >= rpm_limit:
            return False, f"瓦片预览过于频繁（{rpm_limit} 张/分钟），请稍候再试"
        q.append(now_mono)
        _inc_daily_counter(_playground_daily, daily_key, today, 1, used + 1)
    return True, None


def _normalize_tile_target(tile_target: str, summary: str) -> str:
    raw = (tile_target or "").strip().lower()
    if raw and "/" in raw:
        parts = [p.strip() for p in raw.split("/", 1)]
        if parts[0] and parts[1]:
            return f"{parts[0][:32]}/{parts[1][:32]}"
    for tok in (summary or "").strip().split():
        if "/" in tok:
            parts = [p.strip().lower() for p in tok.split("/", 1)]
            if parts[0] and parts[1]:
                return f"{parts[0][:32]}/{parts[1][:32]}"
    return "east_asia/tiles"


def _flush_tile_entries(entries: list[dict[str, Any]]) -> int:
    valid = [e for e in entries if int(e.get("count") or 0) > 0]
    if not valid:
        return 0
    initialize()
    now_iso = _utc_now().isoformat()
    total_flushed = 0
    with vpp_store.db() as c:
        for item in valid:
            cnt = int(item["count"])
            total_flushed += cnt
            target = str(item.get("tile_target") or "east_asia/tiles")
            ctype = str(item.get("client_type") or "tile")
            c.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now_iso, item["api_key_id"]))
            c.execute(
                """
                INSERT INTO api_usage_daily(api_key_id, user_id, day, request_count, error_count, cache_hit_count, tile_count)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(api_key_id, day) DO UPDATE SET
                    request_count = request_count + excluded.request_count,
                    cache_hit_count = cache_hit_count + excluded.cache_hit_count,
                    tile_count = tile_count + excluded.tile_count
                """,
                (item["api_key_id"], item["user_id"], item["day"], cnt, cnt, cnt),
            )
            c.execute(
                """
                INSERT INTO api_endpoint_daily(day, endpoint, client_type, request_count, error_count, cache_hit_count, latency_sum_ms)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(day, endpoint, client_type) DO UPDATE SET
                    request_count = request_count + excluded.request_count,
                    cache_hit_count = cache_hit_count + excluded.cache_hit_count,
                    latency_sum_ms = latency_sum_ms + excluded.latency_sum_ms
                """,
                (item["day"], f"tile:{target}", "tile", cnt, cnt, cnt),
            )
            c.execute(
                """
                INSERT INTO api_request_logs(api_key_id, user_id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at)
                VALUES (?, ?, ?, ?, ?, 200, 1, 1, ?, ?)
                """,
                (
                    item["api_key_id"],
                    item["user_id"],
                    item["key_name"],
                    "/api/v1/meteo/tiles",
                    f"{target} (×{cnt} 张)"[:180],
                    ctype,
                    now_iso,
                ),
            )
    return total_flushed


def flush_tile_usage_buffers() -> int:
    """将内存中尚未满批的鉴权瓦片调用计数立即落库，确保后台与控制台实时可见且不漏记。"""
    with _rate_lock:
        if not _tile_usage_buf:
            return 0
        pending = list(_tile_usage_buf.values())
        _tile_usage_buf.clear()
    return _flush_tile_entries(pending)


def _atexit_flush_tile_usage() -> None:
    try:
        flush_tile_usage_buffers()
    except Exception:
        pass


atexit.register(_atexit_flush_tile_usage)


def record_tile_usage_batched(
    *,
    api_key_id: int,
    user_id: int,
    key_name: str,
    summary: str = "east_asia tiles",
    tile_target: str = "",
    client_type: str = "tile",
    force_flush: bool = False,
) -> None:
    """批量归集鉴权瓦片调用量（每 50 张、每 60 秒或后台查询触发落库），按模型/图层精准记账。"""
    today = _today_cn()
    now_mono = time.monotonic()
    norm_target = _normalize_tile_target(tile_target, summary)
    buf_key = (int(api_key_id), today, norm_target)
    flush_payload: dict[str, Any] | None = None

    with _rate_lock:
        entry = _tile_usage_buf.get(buf_key)
        if entry is None:
            entry = {
                "api_key_id": int(api_key_id),
                "user_id": int(user_id),
                "key_name": key_name,
                "day": today,
                "tile_target": norm_target,
                "count": 0,
                "first_mono": now_mono,
                "summary": summary,
                "client_type": "tile" if client_type in ("", "rest", "tile") else client_type,
            }
            _tile_usage_buf[buf_key] = entry
        entry["count"] += 1
        entry["summary"] = summary
        if force_flush or entry["count"] >= _TILE_USAGE_FLUSH_COUNT or (now_mono - entry["first_mono"]) >= _TILE_USAGE_FLUSH_SEC:
            flush_payload = _tile_usage_buf.pop(buf_key, None)

    if flush_payload:
        _flush_tile_entries([flush_payload])

