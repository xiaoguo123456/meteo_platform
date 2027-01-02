"""行业知识库 SQLite 持久化层：信息源管理、文章归档、过滤审计、同步日志与配置存储。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..config import get_settings

CST = timezone(timedelta(hours=8))

_init_lock = threading.Lock()
_initialized_paths: set[Path] = set()

VALID_CATEGORIES = (
    "power_forecast",
    "spot_trading",
    "storage_vpp",
    "policy_rules",
    "other",
)

CATEGORY_LABELS: dict[str, str] = {
    "power_forecast": "功率预测与气象",
    "spot_trading": "电力现货与交易",
    "storage_vpp": "储能与虚拟电厂",
    "policy_rules": "政策与市场规则",
    "other": "综合研报",
}

METRIC_TYPE_LABELS: dict[str, str] = {
    "day_ahead_price": "日前均价",
    "realtime_price": "实时均价",
    "price_spread": "峰谷/日前实时价差",
    "negative_price": "负/零电价",
    "mechanism_price": "机制电价/电量",
    "green_value": "绿电环境价值",
    "storage_revenue": "储能收益/套利",
    "forecast_accuracy": "预测精度/误差",
    "market_volume": "市场化/现货电量",
    "curtailment": "弃风弃光/消纳",
    "other": "其他指标",
}

RULE_DIM_LABELS: dict[str, str] = {
    "mechanism_price": "136号文/机制电价",
    "deviation_settlement": "偏差考核与结算",
    "price_limits": "电价上下限",
    "capacity_price": "容量电价/补偿",
    "storage_ancillary": "储能与辅助服务",
    "tou_tariff": "分时电价机制",
    "green_direct": "绿电直连/绿证",
    "market_entry": "入市与交易组织",
    "other": "其他规则",
}

VALID_ARTICLE_STATUSES = ("published", "filtered", "archived")
VALID_CHANNEL_TYPES = ("hybrid", "website", "rss", "tavily_wechat", "weread_mp", "manual")

DEFAULT_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "id": "terraqt",
        "name": "大地量子",
        "wechat_name": "大地量子",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [
                "https://research.terraqt.com/open-research",
                "https://research.terraqt.com/samples",
                "https://research.terraqt.com/flagship",
                "https://www.terraqt.com/",
            ],
            "tavily_queries": [
                '"大地量子" 电力现货 OR 竞价空间 OR 功率预测 OR 气象大模型',
                '"大地量化" OR "大地Research" 电力市场 OR 现货电价 OR 气象',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "lambda",
        "name": "兰木达电力现货",
        "wechat_name": "兰木达电力现货",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [
                '"兰木达电力现货" 现货电价 OR 竞价空间 OR 运行情况分析 OR 复盘',
                '"兰木达电力现货" 负电价 OR 储能 OR 136号文 OR 机制电价',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "tsintergy",
        "name": "清能互联",
        "wechat_name": "清能互联",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [
                '"清能互联" 电力现货 OR 竞价空间 OR 交易规则 OR 负荷预测',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "tradingthink",
        "name": "飔合科技",
        "wechat_name": "飔合科技",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [
                "https://www.tradingthink.cn/hyzb.html",
                "https://www.tradingthink.cn/scfx.html",
            ],
            "tavily_queries": [
                '"飔合科技" 电力现货 OR 机制电价 OR 行业周报 OR 交易策略',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "sprixin",
        "name": "国能日新",
        "wechat_name": "国能日新",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [
                "https://www.sprixin.com/news/Company/",
            ],
            "tavily_queries": [
                '"国能日新" 功率预测 OR 旷冥 OR 电力现货 OR 电价预测',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "mindmargin",
        "name": "心知能源",
        "wechat_name": "心知能源",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [
                "https://www.mindmargin.com/blog",
            ],
            "tavily_queries": [
                '"心知能源" 电力交易 OR 现货电价 OR 气象 OR 功率预测',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "jointernet",
        "name": "中网能量场",
        "wechat_name": "中网能量场",
        "channel_type": "tavily_wechat",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [
                '"中网联合" OR "中网能量场" 电力现货 OR 电价预测 OR 储能托管',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "envision",
        "name": "远景能源与储能",
        "wechat_name": "远景储能",
        "channel_type": "tavily_wechat",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [
                '"远景天机" OR "远景储能" 气象大模型 OR 电力现货 OR 电价预测',
            ],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
    {
        "id": "rmi",
        "name": "落基山研究所 RMI",
        "wechat_name": "落基山研究所RMI",
        "channel_type": "hybrid",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [
                '"落基山研究所" 电力现货 OR 电价体系 OR 竞价空间 OR 储能',
            ],
            "rss_url": "https://rmi.org.cn/feed/",
            "weread_book_id": "",
        },
    },
    {
        "id": "local_import",
        "name": "本地批量导入",
        "wechat_name": "",
        "channel_type": "manual",
        "enabled": 1,
        "config": {
            "website_urls": [],
            "tavily_queries": [],
            "rss_url": "",
            "weread_book_id": "",
        },
    },
)

_TRACKING_PARAMS = frozenset({
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "isappinstalled",
    "scene",
    "subscene",
    "clicktime",
    "enterid",
    "ascene",
    "devicetype",
    "version",
    "nettype",
    "abtest_cookie",
    "lang",
    "exportkey",
    "pass_ticket",
    "wx_header",
})


def now_cn() -> datetime:
    return datetime.now(CST)


def now_iso() -> str:
    return now_cn().isoformat(timespec="seconds")


def data_dir(override: Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    env_dir = (os.getenv("KNOWLEDGE_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return get_settings().data_dir / "knowledge"


def db_path(override: Path | None = None) -> Path:
    return data_dir(override) / "knowledge.sqlite"


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        sp = urlsplit(raw)
        scheme = sp.scheme.lower()
        netloc = sp.netloc.lower()
        path = re.sub(r"/{2,}", "/", sp.path or "/").rstrip("/") or "/"
        pairs = [
            (k, v)
            for k, v in parse_qsl(sp.query, keep_blank_values=False)
            if k.lower() not in _TRACKING_PARAMS
        ]
        pairs.sort()
        query = urlencode(pairs)
        return urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        return raw


def normalize_title(title: str) -> str:
    s = unicodedata.normalize("NFKC", title or "").strip().lower()
    s = re.sub(r"[\s\-—–_·•|｜丨:：,，.。!！?？\"'“”‘’()（）\[\]【】<>《》/\\]+", "", s)
    return s


def canonical_url_hash(url: str, fallback_title: str = "") -> str:
    norm = normalize_url(url)
    key = norm if norm else f"title:{normalize_title(fallback_title)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def title_fingerprint(title: str) -> str:
    norm = normalize_title(title)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


@contextmanager
def _db(override: Path | None = None) -> Iterator[sqlite3.Connection]:
    p = db_path(override)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize(override: Path | None = None) -> None:
    p = db_path(override).resolve()
    if p in _initialized_paths and p.exists():
        return
    with _init_lock:
        if p in _initialized_paths and p.exists():
            return
        with _db(override) as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_sources (
                  id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  wechat_name TEXT NOT NULL DEFAULT '',
                  channel_type TEXT NOT NULL DEFAULT 'hybrid',
                  enabled INTEGER NOT NULL DEFAULT 1,
                  config_json TEXT NOT NULL DEFAULT '{}',
                  last_synced_at TEXT,
                  last_error TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_articles (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  source_id TEXT NOT NULL,
                  source_name TEXT NOT NULL,
                  channel TEXT NOT NULL DEFAULT 'website',
                  title TEXT NOT NULL,
                  url TEXT NOT NULL DEFAULT '',
                  canonical_hash TEXT NOT NULL UNIQUE,
                  title_hash TEXT NOT NULL DEFAULT '',
                  author TEXT NOT NULL DEFAULT '',
                  published_at TEXT NOT NULL DEFAULT '',
                  category TEXT NOT NULL DEFAULT 'other',
                  provinces_json TEXT NOT NULL DEFAULT '[]',
                  tags_json TEXT NOT NULL DEFAULT '[]',
                  summary TEXT NOT NULL DEFAULT '',
                  key_points_json TEXT NOT NULL DEFAULT '[]',
                  content_md TEXT NOT NULL DEFAULT '',
                  content_text TEXT NOT NULL DEFAULT '',
                  word_count INTEGER NOT NULL DEFAULT 0,
                  status TEXT NOT NULL DEFAULT 'published',
                  starred INTEGER NOT NULL DEFAULT 0,
                  relevance_score REAL NOT NULL DEFAULT 0,
                  filter_stage TEXT NOT NULL DEFAULT 'rule',
                  filter_reason TEXT NOT NULL DEFAULT '',
                  admin_note TEXT NOT NULL DEFAULT '',
                  llm_model TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ka_status_pub ON knowledge_articles(status, published_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_ka_source ON knowledge_articles(source_id, status);
                CREATE INDEX IF NOT EXISTS idx_ka_category ON knowledge_articles(category, status);
                CREATE INDEX IF NOT EXISTS idx_ka_title_hash ON knowledge_articles(title_hash);
                CREATE INDEX IF NOT EXISTS idx_ka_starred ON knowledge_articles(starred, status);

                CREATE TABLE IF NOT EXISTS knowledge_sync_runs (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  source_id TEXT NOT NULL DEFAULT 'all',
                  trigger_mode TEXT NOT NULL DEFAULT 'scheduled',
                  started_at TEXT NOT NULL,
                  finished_at TEXT,
                  status TEXT NOT NULL DEFAULT 'running',
                  scanned INTEGER NOT NULL DEFAULT 0,
                  kept INTEGER NOT NULL DEFAULT 0,
                  filtered INTEGER NOT NULL DEFAULT 0,
                  duplicates INTEGER NOT NULL DEFAULT 0,
                  errors INTEGER NOT NULL DEFAULT 0,
                  llm_calls INTEGER NOT NULL DEFAULT 0,
                  message TEXT NOT NULL DEFAULT '',
                  details_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_ksr_started ON knowledge_sync_runs(started_at DESC, id DESC);

                CREATE TABLE IF NOT EXISTS knowledge_settings (
                  key TEXT PRIMARY KEY,
                  value TEXT NOT NULL DEFAULT '',
                  updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_metrics (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  article_id INTEGER NOT NULL REFERENCES knowledge_articles(id) ON DELETE CASCADE,
                  province TEXT NOT NULL DEFAULT '',
                  period TEXT NOT NULL DEFAULT '',
                  metric_type TEXT NOT NULL DEFAULT 'other',
                  metric_label TEXT NOT NULL DEFAULT '',
                  power_type TEXT NOT NULL DEFAULT '全市场',
                  value_num REAL,
                  value_text TEXT NOT NULL DEFAULT '',
                  unit TEXT NOT NULL DEFAULT '',
                  evidence TEXT NOT NULL DEFAULT '',
                  verified INTEGER NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_km_prov_type ON knowledge_metrics(province, metric_type);
                CREATE INDEX IF NOT EXISTS idx_km_article ON knowledge_metrics(article_id);
                CREATE INDEX IF NOT EXISTS idx_km_verified ON knowledge_metrics(verified);

                CREATE TABLE IF NOT EXISTS knowledge_policy_changes (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  article_id INTEGER NOT NULL REFERENCES knowledge_articles(id) ON DELETE CASCADE,
                  province TEXT NOT NULL DEFAULT '',
                  policy_name TEXT NOT NULL DEFAULT '',
                  effective_date TEXT NOT NULL DEFAULT '',
                  rule_dim TEXT NOT NULL DEFAULT 'other',
                  change_summary TEXT NOT NULL DEFAULT '',
                  impact_target TEXT NOT NULL DEFAULT '',
                  evidence TEXT NOT NULL DEFAULT '',
                  verified INTEGER NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kpc_prov_dim ON knowledge_policy_changes(province, rule_dim);
                CREATE INDEX IF NOT EXISTS idx_kpc_article ON knowledge_policy_changes(article_id);
                CREATE INDEX IF NOT EXISTS idx_kpc_verified ON knowledge_policy_changes(verified);

                CREATE TABLE IF NOT EXISTS knowledge_drivers (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  article_id INTEGER NOT NULL REFERENCES knowledge_articles(id) ON DELETE CASCADE,
                  province TEXT NOT NULL DEFAULT '',
                  period TEXT NOT NULL DEFAULT '',
                  meteo_factor TEXT NOT NULL DEFAULT '',
                  market_mechanism TEXT NOT NULL DEFAULT '',
                  strategy_hint TEXT NOT NULL DEFAULT '',
                  evidence TEXT NOT NULL DEFAULT '',
                  verified INTEGER NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kd_prov ON knowledge_drivers(province);
                CREATE INDEX IF NOT EXISTS idx_kd_article ON knowledge_drivers(article_id);
                CREATE INDEX IF NOT EXISTS idx_kd_verified ON knowledge_drivers(verified);
                """
            )
            art_cols = {str(r["name"]) for r in c.execute("PRAGMA table_info(knowledge_articles)").fetchall()}
            if "structured_extracted_at" not in art_cols:
                c.execute("ALTER TABLE knowledge_articles ADD COLUMN structured_extracted_at TEXT NOT NULL DEFAULT ''")
            now = now_iso()
            for src in DEFAULT_SOURCES:
                c.execute(
                    """INSERT OR IGNORE INTO knowledge_sources
                       (id, name, wechat_name, channel_type, enabled, config_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        src["id"],
                        src["name"],
                        src["wechat_name"],
                        src["channel_type"],
                        int(src["enabled"]),
                        json.dumps(src["config"], ensure_ascii=False),
                        now,
                        now,
                    ),
                )
        _initialized_paths.add(p)


def get_setting(key: str, default: str = "", *, override: Path | None = None) -> str:
    initialize(override)
    with _db(override) as c:
        row = c.execute("SELECT value FROM knowledge_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_setting(key: str, value: str, *, override: Path | None = None) -> None:
    initialize(override)
    now = now_iso()
    with _db(override) as c:
        c.execute(
            """INSERT INTO knowledge_settings (key, value, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
            (key, str(value), now),
        )


def get_schedule_config(*, override: Path | None = None) -> dict[str, Any]:
    """返回周度定时任务与过滤引擎配置（敏感 Cookie 仅返回状态，绝不回传明文）。"""
    def _int(key: str, env_name: str, default: int, lo: int, hi: int) -> int:
        raw = get_setting(key, "", override=override).strip() or os.getenv(env_name, "").strip()
        try:
            v = int(raw)
        except (ValueError, TypeError):
            v = default
        return max(lo, min(hi, v))

    def _bool(key: str, env_name: str, default: bool) -> bool:
        raw = get_setting(key, "", override=override).strip() or os.getenv(env_name, "").strip()
        if not raw:
            return default
        return raw.lower() not in {"0", "false", "no", "off"}

    cookie = get_setting("weread_cookie", "", override=override).strip()
    return {
        "enabled": _bool("sync_enabled", "KNOWLEDGE_SYNC_ENABLED", True),
        "weekday": _int("sync_weekday", "KNOWLEDGE_SYNC_WEEKDAY", 0, 0, 6),  # 0=周一 .. 6=周日
        "hour": _int("sync_hour", "KNOWLEDGE_SYNC_HOUR", 6, 0, 23),
        "minute": _int("sync_minute", "KNOWLEDGE_SYNC_MINUTE", 30, 0, 59),
        "llm_filter_enabled": _bool("llm_filter_enabled", "KNOWLEDGE_LLM_FILTER", True),
        "custom_include_keywords": get_setting("custom_include_keywords", "", override=override).strip(),
        "custom_exclude_keywords": get_setting("custom_exclude_keywords", "", override=override).strip(),
        "weread_cookie_configured": bool(cookie),
    }


def _row_to_source(row: sqlite3.Row, counts: dict[str, tuple[int, int]] | None = None) -> dict[str, Any]:
    try:
        cfg = json.loads(row["config_json"] or "{}")
        if not isinstance(cfg, dict):
            cfg = {}
    except ValueError:
        cfg = {}
    kept_n, filt_n = (counts or {}).get(str(row["id"]), (0, 0))
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "wechat_name": str(row["wechat_name"] or ""),
        "channel_type": str(row["channel_type"] or "hybrid"),
        "enabled": bool(row["enabled"]),
        "config": {
            "website_urls": list(cfg.get("website_urls") or []),
            "tavily_queries": list(cfg.get("tavily_queries") or []),
            "rss_url": str(cfg.get("rss_url") or ""),
            "weread_book_id": str(cfg.get("weread_book_id") or ""),
        },
        "last_synced_at": row["last_synced_at"],
        "last_error": str(row["last_error"] or ""),
        "published_count": kept_n,
        "filtered_count": filt_n,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def list_sources(*, enabled_only: bool = False, override: Path | None = None) -> list[dict[str, Any]]:
    initialize(override)
    with _db(override) as c:
        counts: dict[str, tuple[int, int]] = {}
        for r in c.execute(
            """SELECT source_id,
                      SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END) AS pub_cnt,
                      SUM(CASE WHEN status = 'filtered' THEN 1 ELSE 0 END) AS filt_cnt
               FROM knowledge_articles
               GROUP BY source_id"""
        ).fetchall():
            counts[str(r["source_id"])] = (int(r["pub_cnt"] or 0), int(r["filt_cnt"] or 0))
        sql = "SELECT * FROM knowledge_sources"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY CASE WHEN id = 'local_import' THEN 1 ELSE 0 END, created_at ASC, id ASC"
        rows = c.execute(sql).fetchall()
    return [_row_to_source(r, counts) for r in rows]


def get_source(source_id: str, *, override: Path | None = None) -> dict[str, Any] | None:
    initialize(override)
    with _db(override) as c:
        row = c.execute("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,)).fetchone()
    return _row_to_source(row) if row else None


def upsert_source(
    *,
    source_id: str | None,
    name: str,
    wechat_name: str = "",
    channel_type: str = "hybrid",
    enabled: bool = True,
    config: dict[str, Any] | None = None,
    override: Path | None = None,
) -> dict[str, Any]:
    initialize(override)
    clean_name = (name or "").strip()[:64]
    if not clean_name:
        raise ValueError("信息源名称不能为空")
    ct = channel_type if channel_type in VALID_CHANNEL_TYPES else "hybrid"
    sid = (source_id or "").strip()
    if not sid:
        slug = hashlib.sha256(f"{clean_name}:{now_iso()}".encode("utf-8")).hexdigest()[:10]
        sid = f"custom_{slug}"
    elif not re.fullmatch(r"[a-zA-Z0-9_-]{2,48}", sid):
        raise ValueError("信息源 ID 仅支持字母、数字、下划线和连字符")

    raw_cfg = config if isinstance(config, dict) else {}
    clean_cfg = {
        "website_urls": [str(u).strip() for u in (raw_cfg.get("website_urls") or []) if str(u).strip()][:10],
        "tavily_queries": [str(q).strip() for q in (raw_cfg.get("tavily_queries") or []) if str(q).strip()][:6],
        "rss_url": str(raw_cfg.get("rss_url") or "").strip()[:512],
        "weread_book_id": str(raw_cfg.get("weread_book_id") or "").strip()[:128],
    }
    now = now_iso()
    with _db(override) as c:
        c.execute(
            """INSERT INTO knowledge_sources
               (id, name, wechat_name, channel_type, enabled, config_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 name = excluded.name,
                 wechat_name = excluded.wechat_name,
                 channel_type = excluded.channel_type,
                 enabled = excluded.enabled,
                 config_json = excluded.config_json,
                 updated_at = excluded.updated_at""",
            (
                sid,
                clean_name,
                (wechat_name or "").strip()[:64],
                ct,
                1 if enabled else 0,
                json.dumps(clean_cfg, ensure_ascii=False),
                now,
                now,
            ),
        )
    out = get_source(sid, override=override)
    assert out is not None
    return out


def update_source_sync_state(
    source_id: str,
    *,
    last_error: str = "",
    synced_at: str | None = None,
    override: Path | None = None,
) -> None:
    initialize(override)
    now = synced_at or now_iso()
    with _db(override) as c:
        c.execute(
            """UPDATE knowledge_sources
               SET last_synced_at = ?, last_error = ?, updated_at = ?
               WHERE id = ?""",
            (now, (last_error or "")[:300], now, source_id),
        )


def delete_source(source_id: str, *, override: Path | None = None) -> bool:
    if source_id == "local_import":
        raise ValueError("内置本地导入源不可删除")
    initialize(override)
    with _db(override) as c:
        cur = c.execute("DELETE FROM knowledge_sources WHERE id = ?", (source_id,))
        return cur.rowcount > 0


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
    except ValueError:
        pass
    return []


def _row_to_article(row: sqlite3.Row, *, include_content: bool = False) -> dict[str, Any]:
    cat = str(row["category"] or "other")
    item: dict[str, Any] = {
        "id": int(row["id"]),
        "source_id": str(row["source_id"]),
        "source_name": str(row["source_name"]),
        "channel": str(row["channel"]),
        "title": str(row["title"]),
        "url": str(row["url"] or ""),
        "author": str(row["author"] or ""),
        "published_at": str(row["published_at"] or ""),
        "category": cat,
        "category_label": CATEGORY_LABELS.get(cat, "综合研报"),
        "provinces": _parse_json_list(row["provinces_json"]),
        "tags": _parse_json_list(row["tags_json"]),
        "summary": str(row["summary"] or ""),
        "key_points": _parse_json_list(row["key_points_json"]),
        "word_count": int(row["word_count"] or 0),
        "status": str(row["status"]),
        "starred": bool(row["starred"]),
        "relevance_score": round(float(row["relevance_score"] or 0), 1),
        "filter_stage": str(row["filter_stage"] or "rule"),
        "filter_reason": str(row["filter_reason"] or ""),
        "admin_note": str(row["admin_note"] or ""),
        "llm_model": str(row["llm_model"] or ""),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }
    if include_content:
        item["content_md"] = str(row["content_md"] or "")
        item["content_text"] = str(row["content_text"] or "")
    return item


def article_exists(url: str, title: str, *, override: Path | None = None) -> dict[str, Any] | None:
    """按标准化 URL 哈希或标题指纹查重，返回已存在文章的简要信息。"""
    initialize(override)
    ch = canonical_url_hash(url, title)
    th = title_fingerprint(title)
    with _db(override) as c:
        row = c.execute(
            "SELECT id, status, word_count, canonical_hash, title_hash FROM knowledge_articles WHERE canonical_hash = ?",
            (ch,),
        ).fetchone()
        if not row and th:
            row = c.execute(
                "SELECT id, status, word_count, canonical_hash, title_hash FROM knowledge_articles WHERE title_hash = ? LIMIT 1",
                (th,),
            ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "status": str(row["status"]),
        "word_count": int(row["word_count"] or 0),
    }


def upsert_article(
    *,
    source_id: str,
    source_name: str,
    channel: str,
    title: str,
    url: str = "",
    author: str = "",
    published_at: str = "",
    category: str = "other",
    provinces: list[str] | None = None,
    tags: list[str] | None = None,
    summary: str = "",
    key_points: list[str] | None = None,
    content_md: str = "",
    content_text: str = "",
    status: str = "published",
    relevance_score: float = 0.0,
    filter_stage: str = "rule",
    filter_reason: str = "",
    llm_model: str = "",
    upgrade_if_richer: bool = True,
    override: Path | None = None,
) -> tuple[str, int]:
    """写入或去重升级单篇文章，返回 (action: 'inserted'|'upgraded'|'duplicate', article_id)。"""
    initialize(override)
    clean_title = (title or "").strip()[:240]
    if not clean_title:
        raise ValueError("文章标题不能为空")
    clean_url = normalize_url(url)
    ch = canonical_url_hash(clean_url, clean_title)
    th = title_fingerprint(clean_title)
    text_body = (content_text or "").strip()
    md_body = (content_md or text_body).strip()
    if not text_body and md_body:
        text_body = re.sub(r"[#>*`_\[\]\(\)!]+", " ", md_body)
        text_body = re.sub(r"\s+", " ", text_body).strip()
    wc = len(re.sub(r"\s+", "", text_body))
    cat = category if category in VALID_CATEGORIES else "other"
    st = status if status in VALID_ARTICLE_STATUSES else "published"
    now = now_iso()
    pub = (published_at or "").strip()[:32] or now[:10]

    with _db(override) as c:
        existing = c.execute(
            "SELECT id, word_count, status, content_md FROM knowledge_articles WHERE canonical_hash = ?",
            (ch,),
        ).fetchone()
        if not existing and th:
            existing = c.execute(
                "SELECT id, word_count, status, content_md FROM knowledge_articles WHERE title_hash = ? LIMIT 1",
                (th,),
            ).fetchone()

        if existing:
            ex_id = int(existing["id"])
            ex_wc = int(existing["word_count"] or 0)
            # 当新采集版本正文明显更完整（例如本地导出全文替换网页摘要）时升级正文与摘要
            if upgrade_if_richer and wc >= max(ex_wc + 300, int(ex_wc * 1.5)) and wc >= 400:
                c.execute(
                    """UPDATE knowledge_articles
                       SET content_md = ?, content_text = ?, word_count = ?,
                           summary = CASE WHEN ? != '' THEN ? ELSE summary END,
                           key_points_json = CASE WHEN ? != '[]' THEN ? ELSE key_points_json END,
                           provinces_json = CASE WHEN ? != '[]' THEN ? ELSE provinces_json END,
                           tags_json = CASE WHEN ? != '[]' THEN ? ELSE tags_json END,
                           category = ?, relevance_score = ?, filter_stage = ?, filter_reason = ?,
                           status = ?, llm_model = CASE WHEN ? != '' THEN ? ELSE llm_model END,
                           updated_at = ?
                       WHERE id = ?""",
                    (
                        md_body,
                        text_body,
                        wc,
                        summary.strip(),
                        summary.strip(),
                        json.dumps(key_points or [], ensure_ascii=False),
                        json.dumps(key_points or [], ensure_ascii=False),
                        json.dumps(provinces or [], ensure_ascii=False),
                        json.dumps(provinces or [], ensure_ascii=False),
                        json.dumps(tags or [], ensure_ascii=False),
                        json.dumps(tags or [], ensure_ascii=False),
                        cat,
                        float(relevance_score),
                        filter_stage,
                        (filter_reason or "")[:300],
                        st,
                        (llm_model or "")[:64],
                        (llm_model or "")[:64],
                        now,
                        ex_id,
                    ),
                )
                return "upgraded", ex_id
            return "duplicate", ex_id

        cur = c.execute(
            """INSERT INTO knowledge_articles
               (source_id, source_name, channel, title, url, canonical_hash, title_hash, author,
                published_at, category, provinces_json, tags_json, summary, key_points_json,
                content_md, content_text, word_count, status, starred, relevance_score,
                filter_stage, filter_reason, admin_note, llm_model, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, '', ?, ?, ?)""",
            (
                source_id,
                (source_name or source_id)[:64],
                (channel or "website")[:32],
                clean_title,
                clean_url[:1024],
                ch,
                th,
                (author or "")[:64],
                pub,
                cat,
                json.dumps(provinces or [], ensure_ascii=False),
                json.dumps(tags or [], ensure_ascii=False),
                (summary or "")[:1200],
                json.dumps(key_points or [], ensure_ascii=False),
                md_body,
                text_body,
                wc,
                st,
                float(relevance_score),
                (filter_stage or "rule")[:24],
                (filter_reason or "")[:300],
                (llm_model or "")[:64],
                now,
                now,
            ),
        )
        return "inserted", int(cur.lastrowid)


def list_articles(
    *,
    status: str = "published",
    category: str = "",
    source_id: str = "",
    province: str = "",
    starred: bool | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 20,
    include_content: bool = False,
    override: Path | None = None,
) -> dict[str, Any]:
    initialize(override)
    clauses: list[str] = []
    params: list[Any] = []

    if status and status != "all" and status in VALID_ARTICLE_STATUSES:
        clauses.append("status = ?")
        params.append(status)
    if category and category != "all" and category in VALID_CATEGORIES:
        clauses.append("category = ?")
        params.append(category)
    if source_id and source_id != "all":
        clauses.append("source_id = ?")
        params.append(source_id)
    if province and province != "all":
        clauses.append("provinces_json LIKE ?")
        params.append(f'%"{province}"%')
    if starred is True:
        clauses.append("starred = 1")
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        clauses.append(
            "(title LIKE ? OR summary LIKE ? OR tags_json LIKE ? OR key_points_json LIKE ? OR source_name LIKE ? OR content_text LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    safe_page_size = max(1, min(100, int(page_size)))
    safe_page = max(1, int(page))

    with _db(override) as c:
        total = int(c.execute(f"SELECT COUNT(*) FROM knowledge_articles {where_sql}", params).fetchone()[0])
        total_pages = max(1, (total + safe_page_size - 1) // safe_page_size)
        if safe_page > total_pages:
            safe_page = total_pages
        offset = (safe_page - 1) * safe_page_size
        cols = (
            "*"
            if include_content
            else """id, source_id, source_name, channel, title, url, author, published_at, category,
                    provinces_json, tags_json, summary, key_points_json, word_count, status,
                    starred, relevance_score, filter_stage, filter_reason, admin_note, llm_model,
                    created_at, updated_at"""
        )
        rows = c.execute(
            f"""SELECT {cols}
                FROM knowledge_articles
                {where_sql}
                ORDER BY starred DESC, published_at DESC, id DESC
                LIMIT ? OFFSET ?""",
            [*params, safe_page_size, offset],
        ).fetchall()

    return {
        "total": total,
        "page": safe_page,
        "page_size": safe_page_size,
        "total_pages": total_pages,
        "items": [_row_to_article(r, include_content=include_content) for r in rows],
    }


def get_article(article_id: int, *, override: Path | None = None) -> dict[str, Any] | None:
    initialize(override)
    with _db(override) as c:
        row = c.execute("SELECT * FROM knowledge_articles WHERE id = ?", (article_id,)).fetchone()
    return _row_to_article(row, include_content=True) if row else None


def update_article(
    article_id: int,
    *,
    status: str | None = None,
    starred: bool | None = None,
    category: str | None = None,
    tags: list[str] | None = None,
    provinces: list[str] | None = None,
    summary: str | None = None,
    key_points: list[str] | None = None,
    admin_note: str | None = None,
    relevance_score: float | None = None,
    filter_stage: str | None = None,
    filter_reason: str | None = None,
    llm_model: str | None = None,
    override: Path | None = None,
) -> dict[str, Any] | None:
    initialize(override)
    sets: list[str] = []
    params: list[Any] = []
    if status is not None and status in VALID_ARTICLE_STATUSES:
        sets.append("status = ?")
        params.append(status)
    if starred is not None:
        sets.append("starred = ?")
        params.append(1 if starred else 0)
    if category is not None and category in VALID_CATEGORIES:
        sets.append("category = ?")
        params.append(category)
    if tags is not None:
        sets.append("tags_json = ?")
        params.append(json.dumps([str(t).strip()[:32] for t in tags if str(t).strip()][:12], ensure_ascii=False))
    if provinces is not None:
        sets.append("provinces_json = ?")
        params.append(json.dumps([str(p).strip()[:16] for p in provinces if str(p).strip()][:12], ensure_ascii=False))
    if summary is not None:
        sets.append("summary = ?")
        params.append(summary.strip()[:1200])
    if key_points is not None:
        sets.append("key_points_json = ?")
        params.append(json.dumps([str(k).strip()[:200] for k in key_points if str(k).strip()][:8], ensure_ascii=False))
    if admin_note is not None:
        sets.append("admin_note = ?")
        params.append(admin_note.strip()[:2000])
    if relevance_score is not None:
        sets.append("relevance_score = ?")
        params.append(float(relevance_score))
    if filter_stage is not None:
        sets.append("filter_stage = ?")
        params.append(filter_stage[:24])
    if filter_reason is not None:
        sets.append("filter_reason = ?")
        params.append(filter_reason[:300])
    if llm_model is not None:
        sets.append("llm_model = ?")
        params.append(llm_model[:64])

    if not sets:
        return get_article(article_id, override=override)

    sets.append("updated_at = ?")
    params.append(now_iso())
    params.append(article_id)

    with _db(override) as c:
        cur = c.execute(f"UPDATE knowledge_articles SET {', '.join(sets)} WHERE id = ?", params)
        if cur.rowcount == 0:
            return None
    return get_article(article_id, override=override)


def delete_article(article_id: int, *, override: Path | None = None) -> bool:
    initialize(override)
    with _db(override) as c:
        cur = c.execute("DELETE FROM knowledge_articles WHERE id = ?", (article_id,))
        return cur.rowcount > 0


def start_sync_run(source_id: str, trigger_mode: str = "scheduled", *, override: Path | None = None) -> int:
    initialize(override)
    with _db(override) as c:
        cur = c.execute(
            """INSERT INTO knowledge_sync_runs (source_id, trigger_mode, started_at, status)
               VALUES (?, ?, ?, 'running')""",
            (source_id or "all", trigger_mode, now_iso()),
        )
        return int(cur.lastrowid)


def finish_sync_run(
    run_id: int,
    *,
    status: str = "ok",
    scanned: int = 0,
    kept: int = 0,
    filtered: int = 0,
    duplicates: int = 0,
    errors: int = 0,
    llm_calls: int = 0,
    message: str = "",
    details: list[dict[str, Any]] | None = None,
    override: Path | None = None,
) -> None:
    initialize(override)
    with _db(override) as c:
        c.execute(
            """UPDATE knowledge_sync_runs
               SET finished_at = ?, status = ?, scanned = ?, kept = ?, filtered = ?,
                   duplicates = ?, errors = ?, llm_calls = ?, message = ?, details_json = ?
               WHERE id = ?""",
            (
                now_iso(),
                status,
                int(scanned),
                int(kept),
                int(filtered),
                int(duplicates),
                int(errors),
                int(llm_calls),
                (message or "")[:400],
                json.dumps(details or [], ensure_ascii=False)[:16000],
                run_id,
            ),
        )


def mark_interrupted_runs(*, override: Path | None = None) -> int:
    initialize(override)
    with _db(override) as c:
        cur = c.execute(
            """UPDATE knowledge_sync_runs
               SET status = 'interrupted', finished_at = ?, message = '服务重启中断'
               WHERE status = 'running'""",
            (now_iso(),),
        )
        return int(cur.rowcount or 0)


def list_sync_runs(*, limit: int = 20, override: Path | None = None) -> list[dict[str, Any]]:
    initialize(override)
    with _db(override) as c:
        rows = c.execute(
            """SELECT * FROM knowledge_sync_runs
               ORDER BY id DESC LIMIT ?""",
            (max(1, min(100, int(limit))),),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            details = json.loads(r["details_json"] or "[]")
            if not isinstance(details, list):
                details = []
        except ValueError:
            details = []
        out.append(
            {
                "id": int(r["id"]),
                "source_id": str(r["source_id"]),
                "trigger_mode": str(r["trigger_mode"]),
                "started_at": str(r["started_at"]),
                "finished_at": r["finished_at"],
                "status": str(r["status"]),
                "scanned": int(r["scanned"] or 0),
                "kept": int(r["kept"] or 0),
                "filtered": int(r["filtered"] or 0),
                "duplicates": int(r["duplicates"] or 0),
                "errors": int(r["errors"] or 0),
                "llm_calls": int(r["llm_calls"] or 0),
                "message": str(r["message"] or ""),
                "details": details,
            }
        )
    return out


def get_overview_stats(*, override: Path | None = None) -> dict[str, Any]:
    initialize(override)
    week_ago = (now_cn() - timedelta(days=7)).isoformat(timespec="seconds")
    with _db(override) as c:
        row = c.execute(
            """SELECT
                 SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END) AS published,
                 SUM(CASE WHEN status = 'filtered' THEN 1 ELSE 0 END) AS filtered,
                 SUM(CASE WHEN status = 'archived' THEN 1 ELSE 0 END) AS archived,
                 SUM(CASE WHEN starred = 1 AND status = 'published' THEN 1 ELSE 0 END) AS starred,
                 SUM(CASE WHEN status = 'published' AND created_at >= ? THEN 1 ELSE 0 END) AS week_new
               FROM knowledge_articles""",
            (week_ago,),
        ).fetchone()

        by_category = [
            {
                "category": str(r["category"]),
                "label": CATEGORY_LABELS.get(str(r["category"]), "综合研报"),
                "count": int(r["cnt"] or 0),
            }
            for r in c.execute(
                """SELECT category, COUNT(*) AS cnt
                   FROM knowledge_articles
                   WHERE status = 'published'
                   GROUP BY category
                   ORDER BY cnt DESC"""
            ).fetchall()
        ]

        prov_counts: dict[str, int] = {}
        for r in c.execute(
            "SELECT provinces_json FROM knowledge_articles WHERE status = 'published'"
        ).fetchall():
            for p in _parse_json_list(r["provinces_json"]):
                prov_counts[p] = prov_counts.get(p, 0) + 1
        top_provinces = [
            {"province": p, "count": cnt}
            for p, cnt in sorted(prov_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:16]
        ]

        src_row = c.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN enabled = 1 AND channel_type != 'manual' THEN 1 ELSE 0 END) AS active_auto
               FROM knowledge_sources"""
        ).fetchone()

        m_row = c.execute(
            """SELECT COUNT(*) AS total, SUM(CASE WHEN m.verified = 1 THEN 1 ELSE 0 END) AS verified
               FROM knowledge_metrics m
               JOIN knowledge_articles a ON a.id = m.article_id
               WHERE a.status = 'published'"""
        ).fetchone()
        p_row = c.execute(
            """SELECT COUNT(*) AS total, SUM(CASE WHEN p.verified = 1 THEN 1 ELSE 0 END) AS verified
               FROM knowledge_policy_changes p
               JOIN knowledge_articles a ON a.id = p.article_id
               WHERE a.status = 'published'"""
        ).fetchone()
        d_row = c.execute(
            """SELECT COUNT(*) AS total, SUM(CASE WHEN d.verified = 1 THEN 1 ELSE 0 END) AS verified
               FROM knowledge_drivers d
               JOIN knowledge_articles a ON a.id = d.article_id
               WHERE a.status = 'published'"""
        ).fetchone()
        pending_extract = int(
            c.execute(
                """SELECT COUNT(*) FROM knowledge_articles
                   WHERE status = 'published' AND COALESCE(structured_extracted_at, '') = ''"""
            ).fetchone()[0]
        )

    m_tot = int(m_row["total"] or 0)
    p_tot = int(p_row["total"] or 0)
    d_tot = int(d_row["total"] or 0)
    v_tot = int(m_row["verified"] or 0) + int(p_row["verified"] or 0) + int(d_row["verified"] or 0)

    return {
        "published": int(row["published"] or 0),
        "filtered": int(row["filtered"] or 0),
        "archived": int(row["archived"] or 0),
        "starred": int(row["starred"] or 0),
        "week_new": int(row["week_new"] or 0),
        "total_sources": int(src_row["total"] or 0),
        "active_auto_sources": int(src_row["active_auto"] or 0),
        "by_category": by_category,
        "top_provinces": top_provinces,
        "structured": {
            "metrics": m_tot,
            "policies": p_tot,
            "drivers": d_tot,
            "total": m_tot + p_tot + d_tot,
            "verified": v_tot,
            "pending_articles": pending_extract,
        },
    }


# ── 半结构化台账（电价指标 / 政策规则变动 / 气象×电价归因）持久化与查询 ─────────────

def _parse_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    m = re.match(r"^[+-]?\d+(?:\.\d+)?$", s)
    if not m:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def replace_article_structured_data(
    article_id: int,
    *,
    metrics: list[dict[str, Any]] | None = None,
    policy_changes: list[dict[str, Any]] | None = None,
    drivers: list[dict[str, Any]] | None = None,
    mark_extracted: bool = True,
    override: Path | None = None,
) -> dict[str, int]:
    """原子替换单篇文章对应的三类半结构化台账记录，并标记已抽取时间戳。"""
    initialize(override)
    now = now_iso()
    m_cnt = 0
    p_cnt = 0
    d_cnt = 0
    with _db(override) as c:
        exists = c.execute("SELECT 1 FROM knowledge_articles WHERE id = ?", (article_id,)).fetchone()
        if not exists:
            return {"metrics": 0, "policies": 0, "drivers": 0}

        c.execute("DELETE FROM knowledge_metrics WHERE article_id = ?", (article_id,))
        c.execute("DELETE FROM knowledge_policy_changes WHERE article_id = ?", (article_id,))
        c.execute("DELETE FROM knowledge_drivers WHERE article_id = ?", (article_id,))

        for item in (metrics or [])[:12]:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("province") or "").strip()[:24]
            val_txt = str(item.get("value_text") if item.get("value_text") is not None else item.get("value") or "").strip()[:48]
            m_label = str(item.get("metric_label") or "").strip()[:48]
            m_type = str(item.get("metric_type") or "other").strip()
            if m_type not in METRIC_TYPE_LABELS:
                m_type = "other"
            if not val_txt and item.get("value_num") is not None:
                val_txt = str(item["value_num"])
            if not prov or not val_txt:
                continue
            val_num = _parse_float(item.get("value_num") if item.get("value_num") is not None else val_txt)
            c.execute(
                """INSERT INTO knowledge_metrics
                   (article_id, province, period, metric_type, metric_label, power_type,
                    value_num, value_text, unit, evidence, verified, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    article_id,
                    prov,
                    str(item.get("period") or "").strip()[:32],
                    m_type,
                    m_label or METRIC_TYPE_LABELS[m_type],
                    (str(item.get("power_type") or "").strip() or "全市场")[:24],
                    val_num,
                    val_txt,
                    str(item.get("unit") or "").strip()[:24],
                    str(item.get("evidence") or "").strip()[:240],
                    now,
                ),
            )
            m_cnt += 1

        for item in (policy_changes or [])[:8]:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("province") or "").strip()[:24] or "全国"
            summary = str(item.get("change_summary") or "").strip()[:300]
            if not summary:
                continue
            dim = str(item.get("rule_dim") or "other").strip()
            if dim not in RULE_DIM_LABELS:
                dim = "other"
            c.execute(
                """INSERT INTO knowledge_policy_changes
                   (article_id, province, policy_name, effective_date, rule_dim,
                    change_summary, impact_target, evidence, verified, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    article_id,
                    prov,
                    str(item.get("policy_name") or "").strip()[:100],
                    str(item.get("effective_date") or "").strip()[:32],
                    dim,
                    summary,
                    str(item.get("impact_target") or "").strip()[:80],
                    str(item.get("evidence") or "").strip()[:240],
                    now,
                ),
            )
            p_cnt += 1

        for item in (drivers or [])[:6]:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("province") or "").strip()[:24] or "全国"
            meteo = str(item.get("meteo_factor") or "").strip()[:120]
            mech = str(item.get("market_mechanism") or "").strip()[:300]
            if not (meteo and mech):
                continue
            c.execute(
                """INSERT INTO knowledge_drivers
                   (article_id, province, period, meteo_factor, market_mechanism,
                    strategy_hint, evidence, verified, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    article_id,
                    prov,
                    str(item.get("period") or "").strip()[:32],
                    meteo,
                    mech,
                    str(item.get("strategy_hint") or "").strip()[:240],
                    str(item.get("evidence") or "").strip()[:240],
                    now,
                ),
            )
            d_cnt += 1

        if mark_extracted:
            c.execute(
                "UPDATE knowledge_articles SET structured_extracted_at = ?, updated_at = ? WHERE id = ?",
                (now, now, article_id),
            )

    return {"metrics": m_cnt, "policies": p_cnt, "drivers": d_cnt}


def _row_to_metric(r: sqlite3.Row, *, with_article: bool = False) -> dict[str, Any]:
    mt = str(r["metric_type"] or "other")
    out: dict[str, Any] = {
        "id": int(r["id"]),
        "article_id": int(r["article_id"]),
        "province": str(r["province"]),
        "period": str(r["period"]),
        "metric_type": mt,
        "metric_type_label": METRIC_TYPE_LABELS.get(mt, "其他指标"),
        "metric_label": str(r["metric_label"] or METRIC_TYPE_LABELS.get(mt, "其他指标")),
        "power_type": str(r["power_type"] or "全市场"),
        "value_num": float(r["value_num"]) if r["value_num"] is not None else None,
        "value_text": str(r["value_text"]),
        "unit": str(r["unit"]),
        "evidence": str(r["evidence"]),
        "verified": bool(r["verified"]),
        "created_at": str(r["created_at"]),
    }
    if with_article:
        out["article_title"] = str(r["article_title"])
        out["source_name"] = str(r["source_name"])
        out["published_at"] = str(r["published_at"])
        out["article_url"] = str(r["article_url"])
    return out


def _row_to_policy(r: sqlite3.Row, *, with_article: bool = False) -> dict[str, Any]:
    dim = str(r["rule_dim"] or "other")
    out: dict[str, Any] = {
        "id": int(r["id"]),
        "article_id": int(r["article_id"]),
        "province": str(r["province"]),
        "policy_name": str(r["policy_name"]),
        "effective_date": str(r["effective_date"]),
        "rule_dim": dim,
        "rule_dim_label": RULE_DIM_LABELS.get(dim, "其他规则"),
        "change_summary": str(r["change_summary"]),
        "impact_target": str(r["impact_target"]),
        "evidence": str(r["evidence"]),
        "verified": bool(r["verified"]),
        "created_at": str(r["created_at"]),
    }
    if with_article:
        out["article_title"] = str(r["article_title"])
        out["source_name"] = str(r["source_name"])
        out["published_at"] = str(r["published_at"])
        out["article_url"] = str(r["article_url"])
    return out


def _row_to_driver(r: sqlite3.Row, *, with_article: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": int(r["id"]),
        "article_id": int(r["article_id"]),
        "province": str(r["province"]),
        "period": str(r["period"]),
        "meteo_factor": str(r["meteo_factor"]),
        "market_mechanism": str(r["market_mechanism"]),
        "strategy_hint": str(r["strategy_hint"]),
        "evidence": str(r["evidence"]),
        "verified": bool(r["verified"]),
        "created_at": str(r["created_at"]),
    }
    if with_article:
        out["article_title"] = str(r["article_title"])
        out["source_name"] = str(r["source_name"])
        out["published_at"] = str(r["published_at"])
        out["article_url"] = str(r["article_url"])
    return out


def get_article_structured_data(article_id: int, *, override: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    initialize(override)
    with _db(override) as c:
        m_rows = c.execute(
            "SELECT * FROM knowledge_metrics WHERE article_id = ? ORDER BY id ASC",
            (article_id,),
        ).fetchall()
        p_rows = c.execute(
            "SELECT * FROM knowledge_policy_changes WHERE article_id = ? ORDER BY id ASC",
            (article_id,),
        ).fetchall()
        d_rows = c.execute(
            "SELECT * FROM knowledge_drivers WHERE article_id = ? ORDER BY id ASC",
            (article_id,),
        ).fetchall()
    return {
        "metrics": [_row_to_metric(r) for r in m_rows],
        "policies": [_row_to_policy(r) for r in p_rows],
        "drivers": [_row_to_driver(r) for r in d_rows],
    }


def list_metrics(
    *,
    province: str = "",
    metric_type: str = "",
    verified: bool | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 30,
    override: Path | None = None,
) -> dict[str, Any]:
    initialize(override)
    clauses = ["a.status = 'published'"]
    params: list[Any] = []
    if province and province != "all":
        clauses.append("m.province = ?")
        params.append(province)
    if metric_type and metric_type != "all" and metric_type in METRIC_TYPE_LABELS:
        clauses.append("m.metric_type = ?")
        params.append(metric_type)
    if verified is True:
        clauses.append("m.verified = 1")
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        clauses.append(
            "(m.province LIKE ? OR m.metric_label LIKE ? OR m.period LIKE ? OR m.power_type LIKE ? OR m.evidence LIKE ? OR a.title LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}"
    safe_ps = max(1, min(200, int(page_size)))
    safe_p = max(1, int(page))
    with _db(override) as c:
        total = int(
            c.execute(
                f"SELECT COUNT(*) FROM knowledge_metrics m JOIN knowledge_articles a ON a.id = m.article_id {where_sql}",
                params,
            ).fetchone()[0]
        )
        total_pages = max(1, (total + safe_ps - 1) // safe_ps)
        if safe_p > total_pages:
            safe_p = total_pages
        rows = c.execute(
            f"""SELECT m.*, a.title AS article_title, a.source_name, a.published_at, a.url AS article_url
                FROM knowledge_metrics m
                JOIN knowledge_articles a ON a.id = m.article_id
                {where_sql}
                ORDER BY m.verified DESC, a.published_at DESC, m.id DESC
                LIMIT ? OFFSET ?""",
            [*params, safe_ps, (safe_p - 1) * safe_ps],
        ).fetchall()
        provs = [
            str(r[0])
            for r in c.execute(
                """SELECT DISTINCT m.province
                   FROM knowledge_metrics m
                   JOIN knowledge_articles a ON a.id = m.article_id
                   WHERE a.status = 'published' AND m.province != ''
                   ORDER BY m.province ASC"""
            ).fetchall()
        ]
    return {
        "total": total,
        "page": safe_p,
        "page_size": safe_ps,
        "total_pages": total_pages,
        "provinces": provs,
        "items": [_row_to_metric(r, with_article=True) for r in rows],
    }


def list_policy_changes(
    *,
    province: str = "",
    rule_dim: str = "",
    verified: bool | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 30,
    override: Path | None = None,
) -> dict[str, Any]:
    initialize(override)
    clauses = ["a.status = 'published'"]
    params: list[Any] = []
    if province and province != "all":
        clauses.append("p.province = ?")
        params.append(province)
    if rule_dim and rule_dim != "all" and rule_dim in RULE_DIM_LABELS:
        clauses.append("p.rule_dim = ?")
        params.append(rule_dim)
    if verified is True:
        clauses.append("p.verified = 1")
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        clauses.append(
            "(p.province LIKE ? OR p.policy_name LIKE ? OR p.change_summary LIKE ? OR p.impact_target LIKE ? OR p.evidence LIKE ? OR a.title LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}"
    safe_ps = max(1, min(200, int(page_size)))
    safe_p = max(1, int(page))
    with _db(override) as c:
        total = int(
            c.execute(
                f"SELECT COUNT(*) FROM knowledge_policy_changes p JOIN knowledge_articles a ON a.id = p.article_id {where_sql}",
                params,
            ).fetchone()[0]
        )
        total_pages = max(1, (total + safe_ps - 1) // safe_ps)
        if safe_p > total_pages:
            safe_p = total_pages
        rows = c.execute(
            f"""SELECT p.*, a.title AS article_title, a.source_name, a.published_at, a.url AS article_url
                FROM knowledge_policy_changes p
                JOIN knowledge_articles a ON a.id = p.article_id
                {where_sql}
                ORDER BY p.verified DESC, a.published_at DESC, p.id DESC
                LIMIT ? OFFSET ?""",
            [*params, safe_ps, (safe_p - 1) * safe_ps],
        ).fetchall()
        provs = [
            str(r[0])
            for r in c.execute(
                """SELECT DISTINCT p.province
                   FROM knowledge_policy_changes p
                   JOIN knowledge_articles a ON a.id = p.article_id
                   WHERE a.status = 'published' AND p.province != ''
                   ORDER BY p.province ASC"""
            ).fetchall()
        ]
    return {
        "total": total,
        "page": safe_p,
        "page_size": safe_ps,
        "total_pages": total_pages,
        "provinces": provs,
        "items": [_row_to_policy(r, with_article=True) for r in rows],
    }


def list_drivers(
    *,
    province: str = "",
    verified: bool | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 30,
    override: Path | None = None,
) -> dict[str, Any]:
    initialize(override)
    clauses = ["a.status = 'published'"]
    params: list[Any] = []
    if province and province != "all":
        clauses.append("d.province = ?")
        params.append(province)
    if verified is True:
        clauses.append("d.verified = 1")
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        clauses.append(
            "(d.province LIKE ? OR d.meteo_factor LIKE ? OR d.market_mechanism LIKE ? OR d.strategy_hint LIKE ? OR d.evidence LIKE ? OR a.title LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}"
    safe_ps = max(1, min(200, int(page_size)))
    safe_p = max(1, int(page))
    with _db(override) as c:
        total = int(
            c.execute(
                f"SELECT COUNT(*) FROM knowledge_drivers d JOIN knowledge_articles a ON a.id = d.article_id {where_sql}",
                params,
            ).fetchone()[0]
        )
        total_pages = max(1, (total + safe_ps - 1) // safe_ps)
        if safe_p > total_pages:
            safe_p = total_pages
        rows = c.execute(
            f"""SELECT d.*, a.title AS article_title, a.source_name, a.published_at, a.url AS article_url
                FROM knowledge_drivers d
                JOIN knowledge_articles a ON a.id = d.article_id
                {where_sql}
                ORDER BY d.verified DESC, a.published_at DESC, d.id DESC
                LIMIT ? OFFSET ?""",
            [*params, safe_ps, (safe_p - 1) * safe_ps],
        ).fetchall()
        provs = [
            str(r[0])
            for r in c.execute(
                """SELECT DISTINCT d.province
                   FROM knowledge_drivers d
                   JOIN knowledge_articles a ON a.id = d.article_id
                   WHERE a.status = 'published' AND d.province != ''
                   ORDER BY d.province ASC"""
            ).fetchall()
        ]
    return {
        "total": total,
        "page": safe_p,
        "page_size": safe_ps,
        "total_pages": total_pages,
        "provinces": provs,
        "items": [_row_to_driver(r, with_article=True) for r in rows],
    }


_STRUCTURED_TABLES = {
    "metrics": "knowledge_metrics",
    "policies": "knowledge_policy_changes",
    "drivers": "knowledge_drivers",
}


def set_structured_verified(
    kind: str,
    item_id: int,
    verified: bool,
    *,
    override: Path | None = None,
) -> bool:
    table = _STRUCTURED_TABLES.get(kind)
    if not table:
        raise ValueError("不支持的结构化台账类型")
    initialize(override)
    with _db(override) as c:
        cur = c.execute(f"UPDATE {table} SET verified = ? WHERE id = ?", (1 if verified else 0, item_id))
        return cur.rowcount > 0


def delete_structured_item(kind: str, item_id: int, *, override: Path | None = None) -> bool:
    table = _STRUCTURED_TABLES.get(kind)
    if not table:
        raise ValueError("不支持的结构化台账类型")
    initialize(override)
    with _db(override) as c:
        cur = c.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
        return cur.rowcount > 0


def list_articles_pending_extraction(
    *,
    limit: int = 100,
    force: bool = False,
    override: Path | None = None,
) -> list[dict[str, Any]]:
    initialize(override)
    sql = "SELECT * FROM knowledge_articles WHERE status = 'published'"
    if not force:
        sql += " AND COALESCE(structured_extracted_at, '') = ''"
    sql += " ORDER BY id DESC LIMIT ?"
    with _db(override) as c:
        rows = c.execute(sql, (max(1, min(500, int(limit))),)).fetchall()
    return [_row_to_article(r, include_content=True) for r in rows]
