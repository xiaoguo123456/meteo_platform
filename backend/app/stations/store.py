"""场站多源同步 SQLite 存储层：增量主库、候选审核队列、文档去重、官方装机校准与 LLM 配额统计。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

SHANGHAI_TZ = timezone(timedelta(hours=8))

DEFAULT_ROOT = Path(
    os.getenv(
        "STATIONS_DATA_DIR",
        str(Path(os.getenv("METEO_DATA_DIR", str(Path(__file__).resolve().parents[3] / "data"))) / "stations"),
    )
)
ROOT = DEFAULT_ROOT

_init_lock = threading.Lock()
_initialized_paths: set[Path] = set()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def db_path() -> Path:
    return ROOT / "stations.sqlite"


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    ROOT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    target = db_path().resolve()
    if target in _initialized_paths and target.exists():
        return
    with _init_lock:
        if target in _initialized_paths and target.exists():
            return
        with db() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS stations_master (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    short_name TEXT NOT NULL,
                    type TEXT NOT NULL CHECK(type IN ('wind', 'solar')),
                    capacity_kw REAL NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    province TEXT NOT NULL DEFAULT '',
                    city TEXT NOT NULL DEFAULT '',
                    district TEXT NOT NULL DEFAULT '',
                    owner_name TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'operating',
                    source TEXT NOT NULL DEFAULT 'manual',
                    source_id TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    coord_precision TEXT NOT NULL DEFAULT 'unknown',
                    confidence REAL NOT NULL DEFAULT 0.8,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_stations_master_status ON stations_master(status);
                CREATE INDEX IF NOT EXISTS idx_stations_master_province ON stations_master(province, type);

                CREATE TABLE IF NOT EXISTS station_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_action TEXT NOT NULL DEFAULT 'new',
                    matched_station_id TEXT DEFAULT '',
                    matched_station_name TEXT DEFAULT '',
                    match_distance_km REAL,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL CHECK(type IN ('wind', 'solar')),
                    capacity_kw REAL,
                    province TEXT NOT NULL DEFAULT '',
                    city TEXT NOT NULL DEFAULT '',
                    district TEXT NOT NULL DEFAULT '',
                    location_hint TEXT NOT NULL DEFAULT '',
                    latitude REAL,
                    longitude REAL,
                    coord_precision TEXT NOT NULL DEFAULT 'unknown',
                    owner_name TEXT DEFAULT '',
                    project_status TEXT NOT NULL DEFAULT 'operating',
                    source TEXT NOT NULL,
                    source_id TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    source_title TEXT DEFAULT '',
                    raw_excerpt TEXT DEFAULT '',
                    llm_reason TEXT DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.5,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_candidates_status ON station_candidates(review_status, created_at DESC);

                CREATE TABLE IF NOT EXISTS source_documents (
                    url_hash TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    published_at TEXT DEFAULT '',
                    fetched_at TEXT NOT NULL,
                    extracted_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_source_docs_source ON source_documents(source, fetched_at DESC);

                CREATE TABLE IF NOT EXISTS province_calibration (
                    period TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    wind_gw REAL,
                    solar_gw REAL,
                    distributed_solar_gw REAL,
                    source_url TEXT DEFAULT '',
                    source_title TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (period, scope)
                );

                CREATE TABLE IF NOT EXISTS sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    trigger_mode TEXT NOT NULL DEFAULT 'scheduled',
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL DEFAULT 'running',
                    docs_scanned INTEGER NOT NULL DEFAULT 0,
                    llm_calls INTEGER NOT NULL DEFAULT 0,
                    auto_merged INTEGER NOT NULL DEFAULT 0,
                    queued_review INTEGER NOT NULL DEFAULT 0,
                    skipped INTEGER NOT NULL DEFAULT 0,
                    message TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_sync_runs_source ON sync_runs(source, id DESC);

                CREATE TABLE IF NOT EXISTS geocode_cache (
                    query_key TEXT PRIMARY KEY,
                    latitude REAL,
                    longitude REAL,
                    province TEXT DEFAULT '',
                    city TEXT DEFAULT '',
                    district TEXT DEFAULT '',
                    precision TEXT NOT NULL DEFAULT 'none',
                    provider TEXT NOT NULL DEFAULT 'baidu',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS llm_usage_daily (
                    day TEXT PRIMARY KEY,
                    calls INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS station_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        _initialized_paths.add(target)


def url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:32]


def is_document_processed(url: str) -> bool:
    initialize()
    with db() as c:
        row = c.execute(
            "SELECT status FROM source_documents WHERE url_hash = ?",
            (url_hash(url),),
        ).fetchone()
    return bool(row and row["status"] == "ok")


def record_document(
    source: str,
    url: str,
    title: str = "",
    published_at: str = "",
    extracted_count: int = 0,
    status: str = "ok",
    error: str = "",
) -> None:
    initialize()
    with db() as c:
        c.execute(
            """
            INSERT OR REPLACE INTO source_documents
            (url_hash, source, url, title, published_at, fetched_at, extracted_count, status, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (url_hash(url), source, url.strip(), title[:240], published_at[:40], now_iso(), extracted_count, status, error[:400]),
        )


def list_operating_master_stations() -> list[dict[str, Any]]:
    """读取 SQLite 主库中所有在运增量/覆盖场站，供 site_forecast 与基座目录合并。"""
    initialize()
    with db() as c:
        rows = c.execute(
            """
            SELECT id, name, short_name, type, capacity_kw, latitude, longitude,
                   province, city, district, owner_name, source, source_url,
                   coord_precision, confidence, updated_at
            FROM stations_master
            WHERE status = 'operating'
            """
        ).fetchall()
    result = []
    for r in rows:
        result.append(
            {
                "id": r["id"],
                "name": r["name"],
                "short_name": r["short_name"],
                "province": r["province"] or "",
                "city": r["city"] or "",
                "district": r["district"] or "",
                "type": r["type"],
                "latitude": float(r["latitude"]),
                "longitude": float(r["longitude"]),
                "capacity_kw": float(r["capacity_kw"]),
                "source": r["source"],
                "source_url": r["source_url"] or "",
                "owner_name": r["owner_name"] or None,
                "coord_precision": r["coord_precision"],
                "confidence": float(r["confidence"]),
                "updated_at": r["updated_at"],
                "is_synced": True,
            }
        )
    return result


def upsert_master_station(record: dict[str, Any]) -> dict[str, Any]:
    """写入或融合更新主库场站记录，保留多源溯源列表。"""
    initialize()
    ts = now_iso()
    sid = str(record["id"]).strip()
    name = str(record["name"]).strip()[:128]
    short_name = (str(record.get("short_name") or name).strip())[:18]
    source_entry = {
        "source": record.get("source", "manual"),
        "source_id": record.get("source_id", ""),
        "source_url": record.get("source_url", ""),
        "updated_at": ts,
    }
    with db() as c:
        existing = c.execute("SELECT sources_json, created_at FROM stations_master WHERE id = ?", (sid,)).fetchone()
        sources: list[dict[str, Any]] = []
        if existing:
            try:
                sources = json.loads(existing["sources_json"] or "[]")
            except ValueError:
                sources = []
        if not any(
            s.get("source") == source_entry["source"] and s.get("source_id") == source_entry["source_id"]
            for s in sources
        ):
            sources.append(source_entry)
        sources = sources[-10:]
        created_at = existing["created_at"] if existing else ts
        c.execute(
            """
            INSERT OR REPLACE INTO stations_master (
                id, name, short_name, type, capacity_kw, latitude, longitude,
                province, city, district, owner_name, status, source, source_id,
                source_url, coord_precision, confidence, sources_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                name,
                short_name,
                record["type"],
                float(record["capacity_kw"]),
                float(record["latitude"]),
                float(record["longitude"]),
                record.get("province", "") or "",
                record.get("city", "") or "",
                record.get("district", "") or "",
                record.get("owner_name", "") or "",
                record.get("status", "operating") or "operating",
                record.get("source", "manual") or "manual",
                record.get("source_id", "") or "",
                record.get("source_url", "") or "",
                record.get("coord_precision", "unknown") or "unknown",
                float(record.get("confidence", 0.85)),
                json.dumps(sources, ensure_ascii=False),
                created_at,
                ts,
            ),
        )
    return {"id": sid, "name": name, "updated_at": ts}


def add_candidate(item: dict[str, Any]) -> int:
    initialize()
    ts = now_iso()
    with db() as c:
        cur = c.execute(
            """
            INSERT INTO station_candidates (
                dedup_action, matched_station_id, matched_station_name, match_distance_km,
                name, type, capacity_kw, province, city, district, location_hint,
                latitude, longitude, coord_precision, owner_name, project_status,
                source, source_id, source_url, source_title, raw_excerpt,
                llm_reason, confidence, review_status, created_at, reviewed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.get("dedup_action", "new"),
                item.get("matched_station_id", "") or "",
                item.get("matched_station_name", "") or "",
                item.get("match_distance_km"),
                str(item["name"]).strip()[:140],
                item["type"],
                item.get("capacity_kw"),
                item.get("province", "") or "",
                item.get("city", "") or "",
                item.get("district", "") or "",
                item.get("location_hint", "") or "",
                item.get("latitude"),
                item.get("longitude"),
                item.get("coord_precision", "unknown") or "unknown",
                item.get("owner_name", "") or "",
                item.get("project_status", "operating") or "operating",
                item.get("source", "manual"),
                item.get("source_id", "") or "",
                item.get("source_url", "") or "",
                (item.get("source_title", "") or "")[:200],
                (item.get("raw_excerpt", "") or "")[:360],
                (item.get("llm_reason", "") or "")[:300],
                float(item.get("confidence", 0.5)),
                item.get("review_status", "excluded"),
                ts,
                ts if item.get("review_status") in {"auto_merged", "excluded", "approved", "rejected"} else None,
            ),
        )
        return int(cur.lastrowid)


def has_audit_record(source: str, name: str, review_status: str) -> bool:
    """避免同一来源、同名称的自动排除/入库记录在多次定时同步中重复刷屏。"""
    initialize()
    with db() as c:
        row = c.execute(
            "SELECT 1 FROM station_candidates WHERE source = ? AND name = ? AND review_status = ? LIMIT 1",
            (source, str(name).strip()[:140], review_status),
        ).fetchone()
    return bool(row)


def list_candidates(review_status: str = "all", limit: int = 50) -> list[dict[str, Any]]:
    initialize()
    lim = max(1, min(limit, 200))
    with db() as c:
        if review_status == "all":
            rows = c.execute(
                "SELECT * FROM station_candidates ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        elif review_status == "auto_merged":
            rows = c.execute(
                "SELECT * FROM station_candidates WHERE review_status IN ('auto_merged', 'approved') ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        elif review_status == "excluded":
            rows = c.execute(
                "SELECT * FROM station_candidates WHERE review_status IN ('excluded', 'rejected') ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM station_candidates WHERE review_status = ? ORDER BY id DESC LIMIT ?",
                (review_status, lim),
            ).fetchall()
    return [dict(r) for r in rows]


def get_candidate(candidate_id: int) -> dict[str, Any] | None:
    initialize()
    with db() as c:
        row = c.execute("SELECT * FROM station_candidates WHERE id = ?", (candidate_id,)).fetchone()
    return dict(row) if row else None


def mark_candidate_reviewed(candidate_id: int, status: str, updates: dict[str, Any] | None = None) -> None:
    initialize()
    updates = updates or {}
    allowed = {
        "name",
        "type",
        "capacity_kw",
        "province",
        "city",
        "district",
        "latitude",
        "longitude",
        "coord_precision",
        "llm_reason",
    }
    sets = ["review_status = ?", "reviewed_at = ?"]
    params: list[Any] = [status, now_iso()]
    for k, v in updates.items():
        if k in allowed and v is not None:
            sets.append(f"{k} = ?")
            params.append(v)
    params.append(candidate_id)
    with db() as c:
        c.execute(f"UPDATE station_candidates SET {', '.join(sets)} WHERE id = ?", params)


def get_setting(key: str, default: str = "") -> str:
    initialize()
    with db() as c:
        row = c.execute("SELECT value FROM station_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_setting(key: str, value: str) -> None:
    initialize()
    clean = (value or "").strip()
    with db() as c:
        if not clean:
            c.execute("DELETE FROM station_settings WHERE key = ?", (key,))
        else:
            c.execute(
                "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (key, clean, now_iso()),
            )


def upsert_calibration(
    period: str,
    scope: str,
    wind_gw: float | None,
    solar_gw: float | None,
    distributed_solar_gw: float | None = None,
    source_url: str = "",
    source_title: str = "",
) -> None:
    initialize()
    with db() as c:
        c.execute(
            """
            INSERT OR REPLACE INTO province_calibration
            (period, scope, wind_gw, solar_gw, distributed_solar_gw, source_url, source_title, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (period, scope, wind_gw, solar_gw, distributed_solar_gw, source_url, source_title[:240], now_iso()),
        )


def latest_calibration() -> dict[str, Any]:
    initialize()
    with db() as c:
        latest = c.execute("SELECT MAX(period) AS p FROM province_calibration").fetchone()
        if not latest or not latest["p"]:
            return {"period": None, "national": None, "provinces": []}
        period = latest["p"]
        rows = c.execute(
            "SELECT * FROM province_calibration WHERE period = ? ORDER BY scope",
            (period,),
        ).fetchall()
    national = None
    provinces = []
    for r in rows:
        item = dict(r)
        if item["scope"] == "national":
            national = item
        else:
            provinces.append(item)
    return {"period": period, "national": national, "provinces": provinces}


def start_sync_run(source: str, trigger_mode: str = "scheduled") -> int:
    initialize()
    with db() as c:
        cur = c.execute(
            "INSERT INTO sync_runs (source, trigger_mode, started_at, status) VALUES (?, ?, ?, 'running')",
            (source, trigger_mode, now_iso()),
        )
        return int(cur.lastrowid)


def finish_sync_run(
    run_id: int,
    status: str,
    docs_scanned: int = 0,
    llm_calls: int = 0,
    auto_merged: int = 0,
    queued_review: int = 0,
    skipped: int = 0,
    message: str = "",
) -> None:
    initialize()
    with db() as c:
        c.execute(
            """
            UPDATE sync_runs
            SET finished_at = ?, status = ?, docs_scanned = ?, llm_calls = ?,
                auto_merged = ?, queued_review = ?, skipped = ?, message = ?
            WHERE id = ?
            """,
            (now_iso(), status, docs_scanned, llm_calls, auto_merged, queued_review, skipped, message[:500], run_id),
        )


def recent_sync_runs(limit: int = 20) -> list[dict[str, Any]]:
    initialize()
    with db() as c:
        rows = c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (max(1, min(limit, 100)),)).fetchall()
    return [dict(r) for r in rows]


def get_geocode_cache(query_key: str) -> dict[str, Any] | None:
    initialize()
    with db() as c:
        row = c.execute("SELECT * FROM geocode_cache WHERE query_key = ?", (query_key,)).fetchone()
    return dict(row) if row else None


def put_geocode_cache(
    query_key: str,
    latitude: float | None,
    longitude: float | None,
    province: str = "",
    city: str = "",
    district: str = "",
    precision: str = "none",
    provider: str = "baidu",
) -> None:
    initialize()
    with db() as c:
        c.execute(
            """
            INSERT OR REPLACE INTO geocode_cache
            (query_key, latitude, longitude, province, city, district, precision, provider, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (query_key, latitude, longitude, province, city, district, precision, provider, now_iso()),
        )


def get_llm_usage_today() -> dict[str, int]:
    initialize()
    day = today_cn()
    with db() as c:
        row = c.execute("SELECT * FROM llm_usage_daily WHERE day = ?", (day,)).fetchone()
    if not row:
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "calls": int(row["calls"]),
        "prompt_tokens": int(row["prompt_tokens"]),
        "completion_tokens": int(row["completion_tokens"]),
        "total_tokens": int(row["total_tokens"]),
    }


def add_llm_usage(prompt_tokens: int, completion_tokens: int, total_tokens: int) -> None:
    initialize()
    day = today_cn()
    ts = now_iso()
    with db() as c:
        c.execute(
            """
            INSERT INTO llm_usage_daily (day, calls, prompt_tokens, completion_tokens, total_tokens, updated_at)
            VALUES (?, 1, ?, ?, ?, ?)
            ON CONFLICT(day) DO UPDATE SET
                calls = calls + 1,
                prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                completion_tokens = completion_tokens + excluded.completion_tokens,
                total_tokens = total_tokens + excluded.total_tokens,
                updated_at = excluded.updated_at
            """,
            (day, max(0, prompt_tokens), max(0, completion_tokens), max(0, total_tokens), ts),
        )


def master_summary() -> dict[str, Any]:
    initialize()
    with db() as c:
        by_src = c.execute(
            "SELECT source, COUNT(*) AS cnt, COALESCE(SUM(capacity_kw), 0) AS cap_kw FROM stations_master WHERE status = 'operating' GROUP BY source"
        ).fetchall()
        cand = c.execute(
            "SELECT review_status, COUNT(*) AS cnt FROM station_candidates GROUP BY review_status"
        ).fetchall()
        docs_cnt = c.execute("SELECT COUNT(*) FROM source_documents").fetchone()[0]
    return {
        "master_by_source": [
            {"source": r["source"], "count": int(r["cnt"]), "capacity_gw": round(float(r["cap_kw"]) / 1e6, 3)}
            for r in by_src
        ],
        "master_total": sum(int(r["cnt"]) for r in by_src),
        "candidates_by_status": {r["review_status"]: int(r["cnt"]) for r in cand},
        "processed_documents": int(docs_cnt),
    }
