"""场站多源同步 SQLite 存储层：增量主库、候选审核队列、文档去重、官方装机校准与 LLM 配额统计。"""
from __future__ import annotations

import hashlib
import json
import os
import re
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
_cache_lock = threading.Lock()
_WRITE_EPOCH = 0
_NEW_FEED_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_NEW_FEED_CACHE_MAX = 32
_DPV_STAMP_CACHE: dict[str, Any] = {"db_stamp": None, "value": None}
_CATALOG_STAMP_CACHE: dict[str, Any] = {"db_stamp": None, "value": None}


def _bump_write_epoch() -> None:
    global _WRITE_EPOCH
    with _cache_lock:
        _WRITE_EPOCH += 1
        _NEW_FEED_CACHE.clear()
        _DPV_STAMP_CACHE["db_stamp"] = None
        _CATALOG_STAMP_CACHE["db_stamp"] = None


def db_stamp() -> tuple[str, int, int, int, int, int]:
    """返回 stations.sqlite 与 WAL 的文件状态及进程内写版本号，供上层毫秒级判定缓存新鲜度。"""
    path = db_path()
    wal = path.with_name(path.name + "-wal")
    try:
        st1 = path.stat() if path.exists() else None
        st2 = wal.stat() if wal.exists() else None
        return (
            str(path.resolve()),
            st1.st_mtime_ns if st1 else 0,
            st1.st_size if st1 else 0,
            st2.st_mtime_ns if st2 else 0,
            st2.st_size if st2 else 0,
            _WRITE_EPOCH,
        )
    except OSError:
        return (str(path), 0, 0, 0, 0, _WRITE_EPOCH)


def distributed_pv_stamp() -> tuple[Any, ...]:
    """返回分布式光伏三张核心表的内容版本戳，屏蔽 sync_logs / llm_usage_daily / geocode_cache 等无关写入。"""
    raw_stamp = db_stamp()
    if _DPV_STAMP_CACHE["db_stamp"] == raw_stamp and _DPV_STAMP_CACHE["value"] is not None:
        return _DPV_STAMP_CACHE["value"]
    path = db_path()
    if not path.exists():
        val: tuple[Any, ...] = (str(path), 0, "", 0.0, 0, "", 0.0, 0.0, 0, "", 0.0)
        _DPV_STAMP_CACHE["db_stamp"] = raw_stamp
        _DPV_STAMP_CACHE["value"] = val
        return val
    try:
        initialize()
        with db() as c:
            row = c.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM distributed_pv_provinces),
                    (SELECT COALESCE(MAX(updated_at), '') FROM distributed_pv_provinces),
                    (SELECT COALESCE(ROUND(SUM(distributed_pv_gw), 4), 0.0) FROM distributed_pv_provinces),
                    (SELECT COUNT(*) FROM distributed_pv_county_overrides),
                    (SELECT COALESCE(MAX(updated_at), '') FROM distributed_pv_county_overrides),
                    (SELECT COALESCE(ROUND(SUM(COALESCE(distributed_mw, 0.0)), 3), 0.0) FROM distributed_pv_county_overrides),
                    (SELECT COALESCE(ROUND(SUM(COALESCE(open_capacity_mw, 0.0)), 3), 0.0) FROM distributed_pv_county_overrides),
                    (SELECT COUNT(*) FROM distributed_pv_projects),
                    (SELECT COALESCE(MAX(updated_at), '') FROM distributed_pv_projects),
                    (SELECT COALESCE(ROUND(SUM(capacity_kw), 2), 0.0) FROM distributed_pv_projects)
                """
            ).fetchone()
        val = (str(path.resolve()), *(row[i] for i in range(10)))
    except Exception:
        val = raw_stamp
    with _cache_lock:
        _DPV_STAMP_CACHE["db_stamp"] = raw_stamp
        _DPV_STAMP_CACHE["value"] = val
    return val


def catalog_stamp() -> tuple[Any, ...]:
    """返回集中式场站主库 + 分布式光伏台账的内容版本戳，屏蔽无关日志/配额/缓存表写入。"""
    raw_stamp = db_stamp()
    if _CATALOG_STAMP_CACHE["db_stamp"] == raw_stamp and _CATALOG_STAMP_CACHE["value"] is not None:
        return _CATALOG_STAMP_CACHE["value"]
    path = db_path()
    if not path.exists():
        val: tuple[Any, ...] = (str(path), 0, "", 0.0, distributed_pv_stamp())
        _CATALOG_STAMP_CACHE["db_stamp"] = raw_stamp
        _CATALOG_STAMP_CACHE["value"] = val
        return val
    try:
        initialize()
        dpv = distributed_pv_stamp()
        with db() as c:
            m = c.execute(
                """
                SELECT
                    COUNT(*),
                    COALESCE(MAX(updated_at), ''),
                    COALESCE(ROUND(SUM(capacity_kw), 2), 0.0),
                    COALESCE(ROUND(SUM(latitude + longitude), 4), 0.0)
                FROM stations_master
                WHERE status = 'operating'
                """
            ).fetchone()
        val = (str(path.resolve()), int(m[0]), str(m[1]), float(m[2]), float(m[3]), dpv)
    except Exception:
        val = raw_stamp
    with _cache_lock:
        _CATALOG_STAMP_CACHE["db_stamp"] = raw_stamp
        _CATALOG_STAMP_CACHE["value"] = val
    return val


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
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        yield conn
        conn.commit()
        if conn.total_changes:
            _bump_write_epoch()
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
            c.execute("PRAGMA journal_mode=WAL")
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
                CREATE INDEX IF NOT EXISTS idx_stations_master_status_created
                    ON stations_master(status, created_at DESC, updated_at DESC);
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
                CREATE INDEX IF NOT EXISTS idx_candidates_name_status ON station_candidates(name, review_status, id DESC);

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

                CREATE TABLE IF NOT EXISTS sync_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT '',
                    level TEXT NOT NULL DEFAULT 'info',
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sync_logs_run ON sync_logs(run_id, id DESC);

                CREATE TABLE IF NOT EXISTS distributed_pv_provinces (
                    period TEXT NOT NULL,
                    province TEXT NOT NULL,
                    total_pv_gw REAL NOT NULL DEFAULT 0,
                    centralized_pv_gw REAL NOT NULL DEFAULT 0,
                    distributed_pv_gw REAL NOT NULL DEFAULT 0,
                    household_pv_gw REAL NOT NULL DEFAULT 0,
                    commercial_pv_gw REAL NOT NULL DEFAULT 0,
                    ytd_new_distributed_gw REAL NOT NULL DEFAULT 0,
                    ytd_new_household_gw REAL NOT NULL DEFAULT 0,
                    ytd_new_commercial_gw REAL NOT NULL DEFAULT 0,
                    source_title TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (period, province)
                );
                CREATE INDEX IF NOT EXISTS idx_dist_pv_period ON distributed_pv_provinces(period DESC, distributed_pv_gw DESC);

                CREATE TABLE IF NOT EXISTS distributed_pv_county_overrides (
                    adcode TEXT PRIMARY KEY,
                    province TEXT NOT NULL,
                    city TEXT NOT NULL DEFAULT '',
                    county TEXT NOT NULL,
                    distributed_mw REAL,
                    household_mw REAL,
                    commercial_mw REAL,
                    grid_warning TEXT NOT NULL DEFAULT '',
                    open_capacity_mw REAL,
                    period TEXT NOT NULL DEFAULT '',
                    source_title TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_dist_pv_county_prov ON distributed_pv_county_overrides(province);

                CREATE TABLE IF NOT EXISTS distributed_pv_projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    capacity_kw REAL NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    adcode TEXT NOT NULL DEFAULT '',
                    province TEXT NOT NULL DEFAULT '',
                    city TEXT NOT NULL DEFAULT '',
                    county TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'commercial',
                    coord_precision TEXT NOT NULL DEFAULT 'exact_plant',
                    owner_name TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'gem_distributed',
                    source_id TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    source_title TEXT NOT NULL DEFAULT '',
                    raw_excerpt TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_dpv_proj_adcode ON distributed_pv_projects(adcode, capacity_kw DESC);
                CREATE INDEX IF NOT EXISTS idx_dpv_proj_prov ON distributed_pv_projects(province, capacity_kw DESC);
                """
            )
            # 兼容既有生产库：无损补充 source_title 与 raw_excerpt 溯源字段，供用户端播报展示信息源
            existing_cols = {
                row["name"] for row in c.execute("PRAGMA table_info(stations_master)").fetchall()
            }
            if "source_title" not in existing_cols:
                c.execute("ALTER TABLE stations_master ADD COLUMN source_title TEXT DEFAULT ''")
            if "raw_excerpt" not in existing_cols:
                c.execute("ALTER TABLE stations_master ADD COLUMN raw_excerpt TEXT DEFAULT ''")

            # 兼容既有生产库：无损补充 L1-L3 四层防重指纹列（规范化 URL / 正文 SHA256 / 64位 SimHash / 事件签名）
            doc_cols = {
                row["name"] for row in c.execute("PRAGMA table_info(source_documents)").fetchall()
            }
            if "canonical_url_hash" not in doc_cols:
                c.execute("ALTER TABLE source_documents ADD COLUMN canonical_url_hash TEXT DEFAULT ''")
            if "content_hash" not in doc_cols:
                c.execute("ALTER TABLE source_documents ADD COLUMN content_hash TEXT DEFAULT ''")
            if "simhash" not in doc_cols:
                c.execute("ALTER TABLE source_documents ADD COLUMN simhash TEXT DEFAULT ''")
            if "event_sig" not in doc_cols:
                c.execute("ALTER TABLE source_documents ADD COLUMN event_sig TEXT DEFAULT ''")
            c.execute("CREATE INDEX IF NOT EXISTS idx_docs_canon ON source_documents(canonical_url_hash)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_docs_content ON source_documents(content_hash)")

            # 兼容既有生产库：将 distributed_pv_county_overrides.distributed_mw 由 NOT NULL 无损放宽为可空，
            # 以便承接仅公示「红黄绿预警 + 可开放容量」的承载力公告，同时保留既有实测装机记录
            dpv_cols = c.execute("PRAGMA table_info(distributed_pv_county_overrides)").fetchall()
            dist_col = next((row for row in dpv_cols if row["name"] == "distributed_mw"), None)
            if dist_col and int(dist_col["notnull"] or 0) == 1:
                c.execute(
                    """
                    CREATE TABLE distributed_pv_county_overrides_v2 (
                        adcode TEXT PRIMARY KEY,
                        province TEXT NOT NULL,
                        city TEXT NOT NULL DEFAULT '',
                        county TEXT NOT NULL,
                        distributed_mw REAL,
                        household_mw REAL,
                        commercial_mw REAL,
                        grid_warning TEXT NOT NULL DEFAULT '',
                        open_capacity_mw REAL,
                        period TEXT NOT NULL DEFAULT '',
                        source_title TEXT NOT NULL DEFAULT '',
                        source_url TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                c.execute(
                    """
                    INSERT INTO distributed_pv_county_overrides_v2 (
                        adcode, province, city, county, distributed_mw, household_mw, commercial_mw,
                        grid_warning, open_capacity_mw, period, source_title, source_url, updated_at
                    )
                    SELECT adcode, province, city, county, distributed_mw, household_mw, commercial_mw,
                           grid_warning, open_capacity_mw, period, source_title, source_url, updated_at
                    FROM distributed_pv_county_overrides
                    """
                )
                c.execute("DROP TABLE distributed_pv_county_overrides")
                c.execute("ALTER TABLE distributed_pv_county_overrides_v2 RENAME TO distributed_pv_county_overrides")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dist_pv_county_prov ON distributed_pv_county_overrides(province)")
        _initialized_paths.add(target)


def url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:32]


def is_document_processed(url: str) -> bool:
    """L1 URL 去重：同时检查原始 URL 哈希与规范化 URL 哈希，防同文异链重复解析。"""
    from . import dedup

    initialize()
    uh = url_hash(url)
    ch = dedup.canonical_url_hash(url)
    with db() as c:
        row = c.execute(
            "SELECT status, error FROM source_documents WHERE url_hash = ? OR canonical_url_hash = ? ORDER BY fetched_at DESC LIMIT 1",
            (uh, ch),
        ).fetchone()
    if not row or row["status"] != "ok":
        return False
    # 此前因未支持附件、括号单位 300(MW)、表头单位(MW)或扫描件 PDF 识图而被误跳过的旧版公告，放开重跑一次（新版会打 [v3] 标记不再重复扫描）
    err = row["error"] or ""
    if "仅附件" in err or err == "无装机容量字段（跳过不耗配额）":
        return False
    # 浙江能源监管办此前因仅抓取前 2 份附件漏掉发电类企业 PDF，放开旧版 [v2] 跳过记录重跑一次
    if "zjb.nea.gov.cn" in (url or "").lower() and "[v2]" in err and "[v3]" not in err:
        return False
    return True


def find_duplicate_document(
    *,
    content_hash: str = "",
    simhash_hex: str = "",
    event_sig: dict[str, Any] | None = None,
    max_hamming: int = 6,
    lookback_days: int = 90,
) -> dict[str, Any] | None:
    """L2 + L3 零 LLM 内容/事件去重：依次匹配清洗正文 SHA256、64位 SimHash 近似转载、以及跨媒体同项目事件签名。"""
    from . import dedup

    initialize()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, lookback_days))).isoformat(timespec="seconds")
    with db() as c:
        if content_hash:
            hit = c.execute(
                "SELECT url, title FROM source_documents WHERE status = 'ok' AND content_hash = ? LIMIT 1",
                (content_hash,),
            ).fetchone()
            if hit:
                return {"layer": "L2_exact", "url": hit["url"], "title": hit["title"], "distance": 0}

        if simhash_hex or event_sig:
            rows = c.execute(
                """
                SELECT url, title, simhash, event_sig, fetched_at
                FROM source_documents
                WHERE status = 'ok'
                  AND fetched_at >= ?
                  AND (simhash != '' OR event_sig != '')
                ORDER BY fetched_at DESC
                LIMIT 2000
                """,
                (cutoff,),
            ).fetchall()
            if simhash_hex:
                for r in rows:
                    sh = r["simhash"] or ""
                    if sh:
                        dist = dedup.hamming_distance_hex(simhash_hex, sh)
                        if dist <= max_hamming:
                            return {"layer": "L2_simhash", "url": r["url"], "title": r["title"], "distance": dist}
            if event_sig:
                ev_cutoff = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
                for r in rows:
                    es = r["event_sig"] or ""
                    if es and (r["fetched_at"] or "") >= ev_cutoff and dedup.event_signatures_match(event_sig, es):
                        return {"layer": "L3_event", "url": r["url"], "title": r["title"], "distance": 0}
    return None


def record_document(
    source: str,
    url: str,
    title: str = "",
    published_at: str = "",
    extracted_count: int = 0,
    status: str = "ok",
    error: str = "",
    content_hash: str = "",
    simhash_hex: str = "",
    event_sig: str = "",
) -> None:
    from . import dedup

    initialize()
    uh = url_hash(url)
    ch = dedup.canonical_url_hash(url)
    with db() as c:
        c.execute(
            """
            INSERT OR REPLACE INTO source_documents
            (url_hash, canonical_url_hash, source, url, title, published_at, fetched_at,
             extracted_count, status, error, content_hash, simhash, event_sig)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uh,
                ch,
                source,
                url.strip(),
                title[:240],
                published_at[:40],
                now_iso(),
                extracted_count,
                status,
                error[:400],
                (content_hash or "")[:32],
                (simhash_hex or "")[:16],
                (event_sig or "")[:200],
            ),
        )


def purge_unqualified_master_stations(min_capacity_kw: float = 5000.0) -> list[str]:
    """清理历史误入主库的低于 5 MW、无真实站名、屋顶/工商业分布式光伏(≤50 MW)或非风光电源（煤电/热电/水电/核电/抽蓄等）自动同步记录，并同步更新审计状态。"""
    from . import dedup

    initialize()
    purged_ids: list[str] = []
    ts = now_iso()
    with db() as c:
        rows = c.execute(
            "SELECT id, name, type, capacity_kw, source, source_title, raw_excerpt FROM stations_master WHERE source != 'custom'"
        ).fetchall()
        for r in rows:
            sid = str(r["id"])
            name = str(r["name"] or "")
            stype = str(r["type"] or "")
            cap_kw = float(r["capacity_kw"] or 0.0)
            src = str(r["source"] or "")
            src_title = str(r["source_title"] or "")
            excerpt = str(r["raw_excerpt"] or "")
            bad_cap = cap_kw < min_capacity_kw
            bad_name = dedup.is_synthetic_or_unnamed(name)
            bad_non_ren, non_ren_reason = dedup.is_non_renewable_station(name, excerpt)
            bad_dist, dist_reason = dedup.is_distributed_rooftop_pv(name, stype, cap_kw, title=src_title, source=src)
            if not bad_cap and not bad_name and not bad_non_ren and not bad_dist:
                continue
            reasons = []
            if bad_non_ren:
                reasons.append(non_ren_reason)
            if bad_dist:
                reasons.append(dist_reason)
            if bad_name:
                reasons.append("无真实场站名称（仅 OSM 编号或空泛占位名）")
            if bad_cap:
                reasons.append(f"装机容量 {cap_kw / 1000.0:.2f} MW 低于 {min_capacity_kw / 1000.0:.0f} MW 集中式门槛")
            reason_msg = "、".join(reasons) + "，已自动清理出主库"
            c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
            c.execute(
                """
                UPDATE station_candidates
                SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                WHERE (name = ? OR source_id = ?) AND review_status IN ('auto_merged', 'approved')
                """,
                (reason_msg, ts, name, sid.split(":", 1)[-1]),
            )
            purged_ids.append(sid)
    return purged_ids


_UPGRADED_BUREAU_HOSTS: tuple[str, ...] = (
    "hbj.nea.gov.cn",
    "hunb.nea.gov.cn",
    "fjb.nea.gov.cn",
    "zjb.nea.gov.cn",
)


_UPGRADED_BUREAU_HOSTS_V5: tuple[str, ...] = (
    "hbj.nea.gov.cn",
    "dbj.nea.gov.cn",
    "henb.nea.gov.cn",
    "zjb.nea.gov.cn",
)


def unlock_upgraded_bureaus_v5_once(migration_key: str = "migration_unlock_bureaus_v5") -> int:
    """一次性幂等迁移（v5）：解锁华北局/东北局/河南办/浙江办在多表直解与发电类告知承诺书附件修复前 extracted_count=0 的旧文档。"""
    initialize()
    if get_setting(migration_key, "") == "1":
        return 0
    like_clauses = " OR ".join("LOWER(url) LIKE ?" for _ in _UPGRADED_BUREAU_HOSTS_V5)
    params = [f"%{host}%" for host in _UPGRADED_BUREAU_HOSTS_V5]
    with db() as c:
        cur = c.execute(
            f"DELETE FROM source_documents WHERE extracted_count = 0 AND ({like_clauses})",
            params,
        )
        unlocked = int(cur.rowcount or 0)
        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, now_iso()),
        )
    return unlocked


_UPGRADED_BUREAU_HOSTS_V6: tuple[str, ...] = (
    "hbj.nea.gov.cn",
    "dbj.nea.gov.cn",
)


def unlock_upgraded_bureaus_v6_once(migration_key: str = "migration_unlock_bureaus_v6") -> int:
    """一次性幂等迁移（v6）：解锁华北局（修复纯文本 PDF 截断与 0-Token 直解）与东北局（增加超时重试）旧空提取文档。"""
    initialize()
    if get_setting(migration_key, "") == "1":
        return 0
    like_clauses = " OR ".join("LOWER(url) LIKE ?" for _ in _UPGRADED_BUREAU_HOSTS_V6)
    params = [f"%{host}%" for host in _UPGRADED_BUREAU_HOSTS_V6]
    with db() as c:
        cur = c.execute(
            f"DELETE FROM source_documents WHERE extracted_count = 0 AND ({like_clauses})",
            params,
        )
        unlocked = int(cur.rowcount or 0)
        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, now_iso()),
        )
    return unlocked


def unlock_wind_tavily_v1_once(migration_key: str = "migration_unlock_wind_tavily_v2") -> int:
    """一次性幂等迁移（v2）：解锁首轮 wind_tavily 因未透传 capacity_mw 字段而误排除的文档与候选记录，并重置分省 Tavily 冷却以干净重扫。"""
    initialize()
    if get_setting(migration_key, "") == "1":
        return 0
    with db() as c:
        cur = c.execute("DELETE FROM source_documents WHERE source = 'wind_tavily' AND extracted_count = 0")
        unlocked = int(cur.rowcount or 0)
        c.execute(
            "DELETE FROM station_candidates WHERE source = 'wind_tavily' AND review_status = 'excluded' AND llm_reason LIKE '%缺少有效装机容量%'"
        )
        c.execute("DELETE FROM station_settings WHERE key = 'tavily_wind_prov_scanned_v1'")
        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, now_iso()),
        )
    return unlocked


def cleanup_cross_source_duplicates_v6_once(
    base_rows: list[dict[str, Any]],
    migration_key: str = "migration_dedup_cross_source_v6",
) -> dict[str, int]:
    """一次性幂等高精跨源去重自愈（v6）：
    1) 回滚将存量小站（如 20–100MW GEM）误扩容 3 倍以上成同县已存在的 300–1000MW 大站导致的重复计容；
    2) 清理跨信源（电力业务许可 ↔ 建档立卡 ↔ GEM 基座 ↔ 并网快讯）高置信重复站（同省同类型同容量 ±6%、非冲突分期、非冲突业主，且命中同业主+同地名/≥2地名词/同名）。
    严守：绝不删除 GEM 基座记录、绝不合并不同业主、绝不合并不同分期、绝不仅凭县中心 0km 误删独立场站。
    """
    from . import geocode, pipeline

    initialize()
    if get_setting(migration_key, "") == "1":
        return {"upgrade_reverted": 0, "cross_dup_removed": 0}

    ts = now_iso()
    upgrade_reverted = 0
    cross_dup_removed = 0
    base_by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): dict(r)
        for r in (base_rows or [])
        if r.get("id") and float(r.get("capacity_kw") or 0.0) > 0
    }

    with db() as c:
        master_rows = [
            dict(r)
            for r in c.execute(
                """
                SELECT id, name, short_name, type, capacity_kw, latitude, longitude,
                       province, city, district, source, source_id, source_url, source_title
                FROM stations_master
                WHERE status = 'operating' AND source != 'custom'
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
        ]
        # 组装完整场站视图（基座 GEM + 主库覆盖/增量）用于跨源比对
        merged_by_id: dict[str, dict[str, Any]] = {
            sid: {**row, "_is_base": True, "_in_master": False, "_eff_src": "gem"}
            for sid, row in base_by_id.items()
        }
        for mr in master_rows:
            sid = str(mr["id"])
            is_base = sid in base_by_id
            prev = merged_by_id.get(sid)
            merged_by_id[sid] = {
                **(prev or {}),
                **mr,
                "_is_base": is_base,
                "_in_master": True,
                "_eff_src": "gem" if is_base else str(mr.get("source") or "other"),
            }

        by_pt: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in merged_by_id.values():
            by_pt.setdefault((str(row.get("province") or ""), str(row.get("type") or "")), []).append(row)

        # 第一遍：回滚把存量小站误扩容 ≥3 倍且同省 50km 内已存在同容量（±10%）非冲突业主大站的重复扩容
        reverted_ids: set[str] = set()
        for (prov, _stype), grp in by_pt.items():
            for row in grp:
                sid = str(row["id"])
                if not row["_is_base"] or not row["_in_master"]:
                    continue
                b_cap = float(base_by_id[sid].get("capacity_kw") or 0.0)
                s_cap = float(row.get("capacity_kw") or 0.0)
                if b_cap <= 0 or s_cap < b_cap * 3.0 or s_cap < 200_000.0:
                    continue
                s_name = str(row.get("name") or row.get("short_name") or "")
                s_own = pipeline._extract_owner_tags(s_name)
                s_bg = pipeline._place_core_bigrams(s_name, prov, str(row.get("city") or ""), str(row.get("district") or ""))
                s_ph = pipeline._extract_phase_tags(s_name)
                dup_big: dict[str, Any] | None = None
                for other in grp:
                    oid = str(other["id"])
                    if oid == sid or oid in reverted_ids:
                        continue
                    o_cap = float(other.get("capacity_kw") or 0.0)
                    if o_cap <= 0 or abs(s_cap - o_cap) / max(s_cap, o_cap) > 0.10:
                        continue
                    o_name = str(other.get("name") or other.get("short_name") or "")
                    o_ph = pipeline._extract_phase_tags(o_name)
                    if s_ph and o_ph and not (s_ph & o_ph):
                        continue
                    o_own = pipeline._extract_owner_tags(o_name)
                    if s_own and o_own and not (s_own & o_own):
                        continue
                    try:
                        dk = geocode.haversine_km(
                            float(row["longitude"]), float(row["latitude"]),
                            float(other["longitude"]), float(other["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    if dk > 50.0:
                        continue
                    o_bg = pipeline._place_core_bigrams(o_name, prov, str(other.get("city") or ""), str(other.get("district") or ""))
                    if (s_own and o_own and (s_own & o_own)) or (s_bg & o_bg) or dk <= 5.0:
                        dup_big = other
                        break
                if dup_big is not None:
                    reverted_ids.add(sid)
                    upgrade_reverted += 1
                    row["capacity_kw"] = b_cap
                    orig_name = str(base_by_id[sid].get("name") or row.get("name") or "")
                    c.execute(
                        "UPDATE stations_master SET capacity_kw = ?, name = ?, short_name = ?, updated_at = ? WHERE id = ?",
                        (b_cap, orig_name[:128], orig_name[:18], ts, sid),
                    )
                    c.execute(
                        """
                        UPDATE station_candidates
                        SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                        WHERE matched_station_id = ? AND dedup_action = 'update_capacity'
                          AND review_status IN ('auto_merged', 'approved')
                        """,
                        (
                            f"存量小站扩容后与同域既有同容量大站「{dup_big.get('name', '')}」重合，自动回滚至原基座装机 {b_cap / 1000.0:.1f} MW 防重复计容",
                            ts,
                            sid,
                        ),
                    )

        # 第二遍：清理跨信源高置信重复站（绝不删基座 GEM）
        prio_map = {"gem": 90, "nea_jdlk": 85, "nea_license": 75, "news_grid": 65, "wind_tavily": 62, "wri": 50, "osm": 40}
        for (prov, _stype), grp in by_pt.items():
            ordered = sorted(
                grp,
                key=lambda r: (
                    0 if r["_is_base"] else 1,
                    -prio_map.get(str(r["_eff_src"]), 30),
                    -float(r.get("capacity_kw") or 0.0),
                    str(r["id"]),
                ),
            )
            kept: list[dict[str, Any]] = []
            for row in ordered:
                sid = str(row["id"])
                if row["_is_base"] or not row["_in_master"]:
                    kept.append(row)
                    continue
                s_src = str(row["_eff_src"])
                s_cap = float(row.get("capacity_kw") or 0.0)
                s_name = str(row.get("name") or row.get("short_name") or "")
                s_ph = pipeline._extract_phase_tags(s_name)
                s_own = pipeline._extract_owner_tags(s_name)
                s_bg = pipeline._place_core_bigrams(s_name, prov, str(row.get("city") or ""), str(row.get("district") or ""))
                dup_of: dict[str, Any] | None = None
                dup_reason = ""
                for prev in kept:
                    p_src = str(prev["_eff_src"])
                    p_cap = float(prev.get("capacity_kw") or 0.0)
                    if p_cap <= 0 or s_cap <= 0:
                        continue
                    if abs(s_cap - p_cap) / max(s_cap, p_cap) > 0.06:
                        continue
                    p_name = str(prev.get("name") or prev.get("short_name") or "")
                    p_ph = pipeline._extract_phase_tags(p_name)
                    if s_ph and p_ph and not (s_ph & p_ph):
                        continue
                    p_own = pipeline._extract_owner_tags(p_name)
                    if s_own and p_own and not (s_own & p_own):
                        continue
                    try:
                        dk = geocode.haversine_km(
                            float(row["longitude"]), float(row["latitude"]),
                            float(prev["longitude"]), float(prev["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    if dk > 40.0:
                        continue
                    # 1) 同省同容量且规范名称完全一致（含同源重复录入）
                    if s_name.strip() == p_name.strip() or (len(s_name.strip()) >= 12 and s_name.strip()[:16] == p_name.strip()[:16]):
                        dup_of = prev
                        dup_reason = f"与既有场站「{p_name}」名称及装机完全一致（{dk:.1f}km）"
                        break
                    # 以下规则仅用于跨信源去重（避免同县多期/多标段同源项目被误删）
                    if p_src == s_src:
                        continue
                    p_bg = pipeline._place_core_bigrams(p_name, prov, str(prev.get("city") or ""), str(prev.get("district") or ""))
                    shared = s_bg & p_bg
                    same_own = bool(s_own and p_own and (s_own & p_own))
                    if same_own and len(shared) >= 1 and dk <= 40.0:
                        dup_of = prev
                        dup_reason = f"跨源同业主同地域同容量命中既有场站「{p_name}」（{dk:.1f}km）"
                        break
                    if len(shared) >= 2 and dk <= 30.0:
                        dup_of = prev
                        dup_reason = f"跨源核心场址词与装机重合，命中既有场站「{p_name}」（{dk:.1f}km）"
                        break
                    if len(shared) >= 1 and dk <= 15.0 and not (s_own and p_own):
                        dup_of = prev
                        dup_reason = f"跨源同县近距同容量命中既有场站「{p_name}」（{dk:.1f}km）"
                        break
                if dup_of is not None:
                    cross_dup_removed += 1
                    c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
                    c.execute(
                        """
                        UPDATE station_candidates
                        SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                        WHERE name = ? AND source = ? AND review_status IN ('auto_merged', 'approved')
                        """,
                        (dup_reason[:300], ts, s_name[:140], str(row.get("source") or "")),
                    )
                else:
                    kept.append(row)

        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, ts),
        )
    return {"upgrade_reverted": upgrade_reverted, "cross_dup_removed": cross_dup_removed}


def cleanup_cross_source_duplicates_v7_once(
    base_rows: list[dict[str, Any]],
    migration_key: str = "migration_dedup_cross_source_v7",
) -> dict[str, int]:
    """一次性幂等严格防重自愈（v7）：
    1) 清理省级批次汇总占位项（如「青海省首批200万千瓦夜间高原风电项目」）；
    2) 放宽海风/戈壁远距跨源去重上限至 140km（覆盖海上风电与陆上县城坐标 40–110km 偏移及同省同名重复录入）；
    3) 清理跨源父子加和重复（如 1000MW 总项目与 250+750MW 分期并存、GEM 等X期 750MW 与建档立卡 450+300MW 并存、无分期 2000MW 总项目与已有 999MW 二期并存）。
    严守：绝不删除 GEM 基座记录、绝不合并冲突业主或冲突分期。
    """
    from . import geocode, pipeline

    initialize()
    if get_setting(migration_key, "") == "1":
        return {"batch_removed": 0, "far_dup_removed": 0, "parent_sum_removed": 0}

    ts = now_iso()
    batch_removed = 0
    far_dup_removed = 0
    parent_sum_removed = 0
    base_by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): dict(r)
        for r in (base_rows or [])
        if r.get("id") and float(r.get("capacity_kw") or 0.0) > 0
    }

    with db() as c:
        master_rows = [
            dict(r)
            for r in c.execute(
                """
                SELECT id, name, short_name, type, capacity_kw, latitude, longitude,
                       province, city, district, source, source_id, source_url, source_title
                FROM stations_master
                WHERE status = 'operating' AND source != 'custom'
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
        ]
        merged_by_id: dict[str, dict[str, Any]] = {
            sid: {**row, "_is_base": True, "_in_master": False, "_eff_src": "gem"}
            for sid, row in base_by_id.items()
        }
        for mr in master_rows:
            sid = str(mr["id"])
            is_base = sid in base_by_id
            prev = merged_by_id.get(sid)
            merged_by_id[sid] = {
                **(prev or {}),
                **mr,
                "_is_base": is_base,
                "_in_master": True,
                "_eff_src": "gem" if is_base else str(mr.get("source") or "other"),
            }

        removed_ids: set[str] = set()

        def _delete_master(row: dict[str, Any], reason: str) -> None:
            sid = str(row["id"])
            if sid in removed_ids or row["_is_base"]:
                return
            removed_ids.add(sid)
            s_name = str(row.get("name") or row.get("short_name") or "")
            c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
            c.execute(
                """
                UPDATE station_candidates
                SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                WHERE name = ? AND source = ? AND review_status IN ('auto_merged', 'approved')
                """,
                (reason[:300], ts, s_name[:140], str(row.get("source") or "")),
            )

        # 第一遍：清理省级批次汇总占位记录
        for row in list(merged_by_id.values()):
            if row["_is_base"] or not row["_in_master"]:
                continue
            s_name = str(row.get("name") or row.get("short_name") or "")
            s_cap = float(row.get("capacity_kw") or 0.0)
            is_batch, b_reason = pipeline.is_batch_or_provincial_aggregate(s_name, s_cap)
            if is_batch:
                _delete_master(row, b_reason)
                batch_removed += 1

        by_pt: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for sid, row in merged_by_id.items():
            if sid in removed_ids:
                continue
            by_pt.setdefault((str(row.get("province") or ""), str(row.get("type") or "")), []).append(row)

        # 第二遍：0–140km 精确场址专名跨源/同源去重（严格保留同县不同站与不同编号分期）
        prio_map = {"gem": 90, "nea_jdlk": 85, "nea_license": 75, "nea_backfill": 75, "news_grid": 65, "wind_tavily": 62, "wri": 50, "osm": 40}
        for (prov, _stype), grp in by_pt.items():
            ordered = sorted(
                grp,
                key=lambda r: (
                    0 if r["_is_base"] else 1,
                    -prio_map.get(str(r["_eff_src"]), 30),
                    -float(r.get("capacity_kw") or 0.0),
                    str(r["id"]),
                ),
            )
            kept: list[dict[str, Any]] = []
            for row in ordered:
                if row["_is_base"] or not row["_in_master"]:
                    kept.append(row)
                    continue
                s_src = str(row["_eff_src"])
                s_cap = float(row.get("capacity_kw") or 0.0)
                s_name = str(row.get("name") or row.get("short_name") or "")
                s_ph = pipeline._extract_phase_tags(s_name)
                s_own = pipeline._extract_owner_tags(s_name)
                s_geo_bg = pipeline._place_core_bigrams(s_name, prov)
                s_site_bg = pipeline._site_specific_bigrams(s_name, prov, str(row.get("city") or ""), str(row.get("district") or ""))
                dup_reason = ""
                for prev in kept:
                    p_src = str(prev["_eff_src"])
                    p_cap = float(prev.get("capacity_kw") or 0.0)
                    p_name = str(prev.get("name") or prev.get("short_name") or "")
                    try:
                        dk = geocode.haversine_km(
                            float(row["longitude"]), float(row["latitude"]),
                            float(prev["longitude"]), float(prev["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    rank, reason = pipeline._match_v8_pair_duplicate(
                        c_name=s_name,
                        c_cap=s_cap,
                        c_src=s_src,
                        c_ph=s_ph,
                        c_own=s_own,
                        c_geo_bg=s_geo_bg,
                        c_site_bg=s_site_bg,
                        s_name=p_name,
                        s_cap=p_cap,
                        s_src=p_src,
                        s_ph=pipeline._extract_phase_tags(p_name),
                        s_own=pipeline._extract_owner_tags(p_name),
                        s_geo_bg=pipeline._place_core_bigrams(p_name, prov),
                        s_site_bg=pipeline._site_specific_bigrams(p_name, prov, str(prev.get("city") or ""), str(prev.get("district") or "")),
                        dk=dk,
                    )
                    if rank > 0:
                        dup_reason = reason
                        break
                if dup_reason:
                    _delete_master(row, dup_reason)
                    far_dup_removed += 1
                else:
                    kept.append(row)

            # 第三遍：跨源父子加和及无分期总项目覆盖分期子项目清理（严格按纯场址专名交集 + 绝不误删带具体编号的分期）
            active = list(kept)
            # 3a) GEM 合并多期基座（如「惠州港口二PA等2期 750MW」）等于 2+ 条非 GEM 同场址子分期之和（±8%）
            for base_parent in [r for r in active if r["_is_base"] and float(r.get("capacity_kw") or 0.0) >= 400_000.0]:
                bp_name = str(base_parent.get("name") or "")
                if "等" not in bp_name and "海上" not in bp_name:
                    continue
                bp_cap = float(base_parent.get("capacity_kw") or 0.0)
                bp_site = pipeline._site_specific_bigrams(bp_name, prov, str(base_parent.get("city") or ""), str(base_parent.get("district") or ""))
                if not bp_site:
                    continue
                subs = []
                for cand in active:
                    cid = str(cand["id"])
                    if cid in removed_ids or cand["_is_base"] or not cand["_in_master"]:
                        continue
                    c_cap = float(cand.get("capacity_kw") or 0.0)
                    if not (0 < c_cap < bp_cap * 0.90):
                        continue
                    c_site = pipeline._site_specific_bigrams(str(cand.get("name") or ""), prov, str(cand.get("city") or ""), str(cand.get("district") or ""))
                    if bp_site & c_site:
                        try:
                            dk = geocode.haversine_km(
                                float(base_parent["longitude"]), float(base_parent["latitude"]),
                                float(cand["longitude"]), float(cand["latitude"]),
                            )
                        except (TypeError, ValueError):
                            continue
                        if dk <= 120.0:
                            subs.append((cand, c_site))
                if len(subs) >= 2:
                    from itertools import combinations
                    matched_combo = None
                    for r_sz in range(2, min(5, len(subs) + 1)):
                        for combo in combinations(subs, r_sz):
                            tot_c = sum(float(x[0].get("capacity_kw") or 0.0) for x in combo)
                            if abs(tot_c - bp_cap) / bp_cap <= 0.08:
                                common_site = set(bp_site)
                                for _sub, sb in combo:
                                    common_site &= sb
                                if len(common_site) >= 1:
                                    matched_combo = [x[0] for x in combo]
                                    break
                        if matched_combo:
                            break
                    if matched_combo:
                        for sub in matched_combo:
                            _delete_master(
                                sub,
                                f"已包含在既有基座多期合计数「{bp_name}」（{bp_cap / 1000.0:.0f} MW）中，自动清理防重复计容",
                            )
                            parent_sum_removed += 1

            # 3b) 非 GEM 无分期大项目（>=400MW）等于 2+ 条已有同场址分期之和（±10%），或无分期 >=1000MW 新闻/直采项目覆盖同业主权威分期
            for parent in sorted(
                [r for r in active if not r["_is_base"] and r["_in_master"] and str(r["id"]) not in removed_ids],
                key=lambda x: -float(x.get("capacity_kw") or 0.0),
            ):
                pid = str(parent["id"])
                if pid in removed_ids:
                    continue
                p_cap = float(parent.get("capacity_kw") or 0.0)
                if p_cap < 400_000.0:
                    continue
                p_name = str(parent.get("name") or "")
                p_ph = pipeline._extract_phase_tags(p_name)
                if p_ph:
                    # 明确带项目/分期编号的独立项目（如 青洲五、青洲七 / 青洲六）绝不当作其他分期之和误删
                    continue
                p_site = pipeline._site_specific_bigrams(p_name, prov, str(parent.get("city") or ""), str(parent.get("district") or ""))
                p_geo = pipeline._place_core_bigrams(p_name, prov)
                p_own = pipeline._extract_owner_tags(p_name)
                children = []
                for other in active:
                    oid = str(other["id"])
                    if oid == pid or oid in removed_ids:
                        continue
                    o_cap = float(other.get("capacity_kw") or 0.0)
                    if not (0 < o_cap < p_cap * 0.90):
                        continue
                    o_name = str(other.get("name") or "")
                    o_own = pipeline._extract_owner_tags(o_name)
                    if p_own and o_own and not (p_own & o_own):
                        continue
                    o_site = pipeline._site_specific_bigrams(o_name, prov, str(other.get("city") or ""), str(other.get("district") or ""))
                    o_geo = pipeline._place_core_bigrams(o_name, prov)
                    if not ((p_site and (p_site & o_site)) or (not p_site and p_own and (p_own & o_own) and (p_geo & o_geo))):
                        continue
                    try:
                        dk = geocode.haversine_km(
                            float(parent["longitude"]), float(parent["latitude"]),
                            float(other["longitude"]), float(other["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    if dk <= 120.0:
                        children.append((other, o_site, o_geo))
                if not children:
                    continue
                from itertools import combinations
                sum_dup = False
                site_children = [(o, osb) for o, osb, _ogb in children if p_site and (p_site & osb)]
                for r_sz in range(2, min(5, len(site_children) + 1)):
                    for combo in combinations(site_children, r_sz):
                        tot_c = sum(float(x[0].get("capacity_kw") or 0.0) for x in combo)
                        if abs(tot_c - p_cap) / p_cap <= 0.10:
                            common_site = set(p_site)
                            for _o, osb in combo:
                                common_site &= osb
                            if len(common_site) >= 1:
                                sum_dup = True
                                break
                    if sum_dup:
                        break
                if sum_dup:
                    _delete_master(parent, f"跨源父子重复：装机 {p_cap / 1000.0:.0f} MW 等于库内已有同场址分期之和，自动清理防重复计容")
                    parent_sum_removed += 1
                    continue
                if p_cap >= 1_000_000.0 and str(parent["_eff_src"]) in {"wind_tavily", "news_grid"}:
                    overlap_child = next(
                        (
                            ch for ch, csb, cgb in children
                            if float(ch.get("capacity_kw") or 0.0) >= 300_000.0
                            and prio_map.get(str(ch["_eff_src"]), 30) > prio_map.get(str(parent["_eff_src"]), 30)
                            and bool(p_own and (pipeline._extract_owner_tags(str(ch.get("name") or "")) & p_own))
                            and (bool(p_site & csb) or (not p_site and bool(p_geo & cgb) and float(ch.get("capacity_kw") or 0.0) >= 500_000.0))
                        ),
                        None,
                    )
                    if overlap_child is not None:
                        _delete_master(
                            parent,
                            f"无分期总项目（{p_cap / 1000.0:.0f} MW）与库内既有权威分期「{overlap_child.get('name', '')}」重叠，自动清理防重复计容",
                        )
                        parent_sum_removed += 1

        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, ts),
        )
    return {
        "batch_removed": batch_removed,
        "far_dup_removed": far_dup_removed,
        "parent_sum_removed": parent_sum_removed,
    }


def repair_v7_overdeleted_v8_once(
    base_rows: list[dict[str, Any]],
    migration_key: str = "migration_repair_v7_precision_v8",
) -> dict[str, int]:
    """一次性零 LLM 精确修复（v8）：
    1) 从 station_candidates 审计表中无损回捞被旧版 v7 误删的独立场站（如青洲五七 2000MW、青洲六 1000MW 及同县不同名建档立卡站），严格以 v8 纯场址专名规则复核后恢复入库；
    2) 在最新 v8 精确规则下再清理一次残留真重复（如 华能勒门二、大唐阿拉善400MW、京能国际通辽238万千瓦覆盖通辽100万千瓦）。
    """
    from . import dedup, geocode, pipeline

    initialize()
    if get_setting(migration_key, "") == "1":
        return {"v8_restored": 0, "v8_dedup_removed": 0}

    ts = now_iso()
    v8_restored = 0
    prio_map = {"gem": 90, "nea_jdlk": 85, "nea_license": 75, "nea_backfill": 75, "news_grid": 65, "wind_tavily": 62, "wri": 50, "osm": 40}

    # 第一步：用 v8 精确规则先复检当前主库，清理残留真重复（不碰基座 GEM）
    v8_clean = cleanup_cross_source_duplicates_v7_once(
        base_rows,
        migration_key=f"{migration_key}:preclean",
    )
    v8_dedup_removed = (
        v8_clean["batch_removed"] + v8_clean["far_dup_removed"] + v8_clean["parent_sum_removed"]
    )

    # 第二步：构建当前完整目录空间索引，逐条零 LLM 复核此前被 v7 剔除的在运合格候选
    with db() as c:
        current_master = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM stations_master WHERE status = 'operating'"
            ).fetchall()
        ]
        cands = [
            dict(r)
            for r in c.execute(
                """
                SELECT * FROM station_candidates
                WHERE review_status = 'excluded'
                  AND project_status = 'operating'
                  AND type IN ('wind', 'solar')
                  AND capacity_kw >= ?
                  AND latitude IS NOT NULL AND longitude IS NOT NULL
                  AND province IS NOT NULL AND province != ''
                  AND (
                    llm_reason LIKE '%跨源核心场址词与装机重合%'
                    OR llm_reason LIKE '%已包含在既有基座多期合计数%'
                    OR llm_reason LIKE '%跨源父子重复：装机%'
                    OR llm_reason LIKE '%无分期总项目（%'
                    OR llm_reason LIKE '%跨源同业主同地域同容量命中%'
                    OR llm_reason LIKE '%跨源同县近距同容量命中%'
                    OR llm_reason LIKE '%与既有场站「%'
                    OR llm_reason LIKE '%同源同业主核心场址重合%'
                  )
                ORDER BY id DESC
                """,
                (dedup.MIN_CAPACITY_KW,),
            ).fetchall()
        ]

    # 按来源优先级与装机降序处理，且同一 (source, province, name) 只取最新一条
    dedup_cands: list[dict[str, Any]] = []
    seen_key: set[tuple[str, str, str]] = set()
    cands.sort(
        key=lambda r: (
            -prio_map.get(str(r.get("source") or ""), 30),
            -float(r.get("capacity_kw") or 0.0),
            -int(r.get("id") or 0),
        )
    )
    for r in cands:
        key = (str(r.get("source") or ""), str(r.get("province") or ""), str(r.get("name") or "").strip())
        if key in seen_key or not key[2]:
            continue
        seen_key.add(key)
        dedup_cands.append(r)

    merged_rows: dict[str, dict[str, Any]] = {
        str(r["id"]): dict(r) for r in (base_rows or []) if r.get("id")
    }
    for mr in current_master:
        merged_rows[str(mr["id"])] = dict(mr)
    index = pipeline._SpatialIndex(list(merged_rows.values()))

    to_restore: list[tuple[dict[str, Any], int]] = []
    for cand in dedup_cands:
        name = str(cand.get("name") or "").strip()
        stype = str(cand.get("type") or "").strip()
        cap_kw = float(cand.get("capacity_kw") or 0.0)
        lat = float(cand["latitude"])
        lon = float(cand["longitude"])
        prov = str(cand.get("province") or "").strip()
        city = str(cand.get("city") or "").strip()
        district = str(cand.get("district") or "").strip()
        src = str(cand.get("source") or "nea_backfill")
        prec = str(cand.get("coord_precision") or "county_adcode")
        if prec not in pipeline.QUALIFIED_PRECISIONS:
            continue
        if not geocode.is_in_china_bbox(lon, lat):
            continue
        is_batch, _ = pipeline.is_batch_or_provincial_aggregate(name, cap_kw)
        if is_batch:
            continue
        is_nr, _ = dedup.is_non_renewable_station(name, str(cand.get("raw_excerpt") or ""))
        if is_nr:
            continue
        is_dpv, _ = dedup.is_distributed_rooftop_pv(name, stype, cap_kw, title=str(cand.get("source_title") or ""), source=src)
        if is_dpv:
            continue
        cs_hit, _cs_d, _cs_r = pipeline._find_cross_source_duplicate(
            name=name,
            stype=stype,
            cap_kw=cap_kw,
            province=prov,
            city=city,
            district=district,
            lat=lat,
            lon=lon,
            source=src,
            index=index,
        )
        if cs_hit is not None:
            continue
        sid = pipeline._make_station_id(src, str(cand.get("source_id") or ""), name, prov)
        if sid in merged_rows:
            continue
        master_rec = {
            "id": sid,
            "name": name[:140],
            "short_name": name[:18],
            "type": stype,
            "capacity_kw": cap_kw,
            "latitude": lat,
            "longitude": lon,
            "province": prov,
            "city": city,
            "district": district,
            "owner_name": str(cand.get("owner_name") or ""),
            "status": "operating",
            "source": src,
            "source_id": str(cand.get("source_id") or ""),
            "source_url": str(cand.get("source_url") or ""),
            "source_title": str(cand.get("source_title") or ""),
            "raw_excerpt": str(cand.get("raw_excerpt") or ""),
            "coord_precision": prec,
            "confidence": float(cand.get("confidence") or 0.85),
        }
        index.add(master_rec)
        merged_rows[sid] = master_rec
        to_restore.append((master_rec, int(cand["id"])))

    if to_restore:
        with db() as c:
            for master_rec, cand_id in to_restore:
                c.execute(
                    """
                    INSERT OR REPLACE INTO stations_master (
                        id, name, short_name, type, capacity_kw, latitude, longitude,
                        province, city, district, owner_name, status, source, source_id,
                        source_url, source_title, raw_excerpt, coord_precision, confidence,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'operating', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        master_rec["id"],
                        master_rec["name"],
                        master_rec["short_name"],
                        master_rec["type"],
                        master_rec["capacity_kw"],
                        master_rec["latitude"],
                        master_rec["longitude"],
                        master_rec["province"],
                        master_rec["city"],
                        master_rec["district"],
                        master_rec["owner_name"],
                        master_rec["source"],
                        master_rec["source_id"],
                        master_rec["source_url"],
                        master_rec["source_title"],
                        master_rec["raw_excerpt"],
                        master_rec["coord_precision"],
                        master_rec["confidence"],
                        ts,
                        ts,
                    ),
                )
                c.execute(
                    "UPDATE station_candidates SET review_status = 'auto_merged', llm_reason = ?, reviewed_at = ? WHERE id = ?",
                    ("v8 精确场址词复核确认为独立场站，零 LLM 自动回捞恢复入库", ts, cand_id),
                )
                v8_restored += 1

    # 第三步：回捞后若恢复出跨源双期与基座合并，再跑一次纯 v8 精确核验确保零重复
    if v8_restored > 0:
        post_clean = cleanup_cross_source_duplicates_v7_once(
            base_rows,
            migration_key=f"{migration_key}:postclean",
        )
        v8_dedup_removed += post_clean["batch_removed"] + post_clean["far_dup_removed"] + post_clean["parent_sum_removed"]

    with db() as c:
        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, ts),
        )
    return {"v8_restored": v8_restored, "v8_dedup_removed": v8_dedup_removed}


def cleanup_precision_v9_once(
    base_rows: list[dict[str, Any]],
    migration_key: str = "migration_dedup_precision_v9",
) -> dict[str, int]:
    """一次性幂等 v9 反虚增与高精度跨源/同源去重自愈：
    1) 清理风光混装大基地总包（如天山北麓600万/古尔班通古特135万/通辽防沙治沙首批110万/阿电入乌170万）、以大代小等容技改及新闻泛称标题；
    2) 清理跨省误定位重复大站（如华能北方公司金和48万被误定位到广东）；
    3) 对称剥离省市区县简称 + 分期族独立校验 + 大西部地州 360km + 子公司业主归一化，清理全部残留跨源/同源真重复及 ≥200MW 泛称地市风电占位；
    4) 清理直采子标段/GEM多期已含小分期/同场址小站覆盖与无分期总项目汇总重复（如京能通辽238万/达坂城946.8MW/如东482MW/锦屏西1103MW/半岛南U1 450MW）。
    严守：绝不删除 GEM 基座记录、绝不合并不同业主或不同分期/标段/分区。
    """
    import re as _re
    from . import geocode, pipeline

    initialize()
    if get_setting(migration_key, "") == "1":
        return {"v9_bloat_removed": 0, "v9_dup_removed": 0, "v9_parent_removed": 0}

    ts = now_iso()
    v9_bloat_removed = 0
    v9_dup_removed = 0
    v9_parent_removed = 0
    base_by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): dict(r)
        for r in (base_rows or [])
        if r.get("id") and float(r.get("capacity_kw") or 0.0) > 0
    }

    with db() as c:
        master_rows = [
            dict(r)
            for r in c.execute(
                """
                SELECT id, name, short_name, type, capacity_kw, latitude, longitude,
                       province, city, district, source, source_id, source_url, source_title
                FROM stations_master
                WHERE status = 'operating' AND source != 'custom'
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
        ]
        merged_by_id: dict[str, dict[str, Any]] = {
            sid: {**row, "_is_base": True, "_in_master": False, "_eff_src": "gem"}
            for sid, row in base_by_id.items()
        }
        for mr in master_rows:
            sid = str(mr["id"])
            is_base = sid in base_by_id
            prev = merged_by_id.get(sid)
            merged_by_id[sid] = {
                **(prev or {}),
                **mr,
                "_is_base": is_base,
                "_in_master": True,
                "_eff_src": "gem" if is_base else str(mr.get("source") or "other"),
            }

        removed_ids: set[str] = set()

        def _delete_master(row: dict[str, Any], reason: str) -> None:
            sid = str(row["id"])
            if sid in removed_ids or row["_is_base"]:
                return
            removed_ids.add(sid)
            s_name = str(row.get("name") or row.get("short_name") or "")
            c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
            c.execute(
                """
                UPDATE station_candidates
                SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                WHERE name = ? AND source = ? AND review_status IN ('auto_merged', 'approved')
                """,
                (reason[:300], ts, s_name[:140], str(row.get("source") or "")),
            )

        # 预计算全部场站的分期族、归一化业主、对称场址词与地域词
        for row in merged_by_id.values():
            r_name = str(row.get("name") or row.get("short_name") or "")
            r_prov = str(row.get("province") or "")
            row["_name_eff"] = r_name
            row["_ph"] = pipeline._extract_phase_tags(r_name)
            row["_own"] = pipeline._extract_owner_tags(r_name)
            row["_geo"] = pipeline._place_core_bigrams(r_name, r_prov)
            row["_site"] = pipeline._site_specific_bigrams(
                r_name, r_prov, str(row.get("city") or ""), str(row.get("district") or "")
            )

        # 第一遍：清理风光混装大基地、以大代小等容技改与新闻泛称占位项
        for row in list(merged_by_id.values()):
            if row["_is_base"] or not row["_in_master"]:
                continue
            is_b, b_reason = pipeline.is_batch_or_provincial_aggregate(
                row["_name_eff"],
                float(row.get("capacity_kw") or 0.0),
                source=str(row["_eff_src"]),
            )
            if is_b:
                _delete_master(row, b_reason)
                v9_bloat_removed += 1

        # 第一遍 B：跨省误定位大站清理（如华能北方公司48万被误定位到广东，实为内蒙古已有同业主同容量站）
        by_pt_all: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for sid, row in merged_by_id.items():
            if sid in removed_ids:
                continue
            by_pt_all.setdefault((str(row.get("province") or ""), str(row.get("type") or "")), []).append(row)

        for row in list(merged_by_id.values()):
            sid = str(row["id"])
            if sid in removed_ids or row["_is_base"] or not row["_in_master"]:
                continue
            if str(row["_eff_src"]) not in {"wind_tavily", "news_grid"}:
                continue
            r_cap = float(row.get("capacity_kw") or 0.0)
            if r_cap < 200_000.0 or not row["_own"]:
                continue
            r_prov = str(row.get("province") or "")
            r_type = str(row.get("type") or "")
            for clue, exp_prov in pipeline._CROSS_PROVINCE_CLUES:
                if clue in row["_name_eff"] and exp_prov != r_prov:
                    hit_other = next(
                        (
                            o for o in by_pt_all.get((exp_prov, r_type), ())
                            if str(o["id"]) not in removed_ids
                            and str(o["id"]) != sid
                            and float(o.get("capacity_kw") or 0.0) > 0
                            and abs(float(o["capacity_kw"]) - r_cap) / max(float(o["capacity_kw"]), r_cap) <= 0.02
                            and bool(row["_own"] & o["_own"])
                        ),
                        None,
                    )
                    if hit_other is not None:
                        _delete_master(
                            row,
                            f"跨省误定位重复：与 {exp_prov} 既有同业主同容量场站「{hit_other['_name_eff']}」重合",
                        )
                        v9_dup_removed += 1
                        break

        by_pt: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for sid, row in merged_by_id.items():
            if sid in removed_ids:
                continue
            by_pt.setdefault((str(row.get("province") or ""), str(row.get("type") or "")), []).append(row)

        prio_map = {
            "gem": 90,
            "nea_jdlk": 85,
            "nea_license": 75,
            "nea_backfill": 75,
            "news_grid": 65,
            "wind_tavily": 62,
            "wri": 50,
            "osm": 40,
        }
        cap_in_name_re = _re.compile(r"\d+(?:\.\d+)?\s*(?:万千瓦|兆瓦|MW|GW)", _re.IGNORECASE)

        for (prov, stype), grp in by_pt.items():
            is_vast = prov in pipeline._VAST_PROVINCES
            ordered = sorted(
                grp,
                key=lambda r: (
                    0 if r["_is_base"] else 1,
                    -prio_map.get(str(r["_eff_src"]), 30),
                    -float(r.get("capacity_kw") or 0.0),
                    str(r["id"]),
                ),
            )
            kept: list[dict[str, Any]] = []
            # 第二遍：v9 泛称地市风电占位清理 + 跨源/同源精确判重
            for row in ordered:
                if row["_is_base"] or not row["_in_master"]:
                    kept.append(row)
                    continue
                s_src = str(row["_eff_src"])
                s_cap = float(row.get("capacity_kw") or 0.0)
                s_name = row["_name_eff"]

                # 拦截 >=200MW 无业主/无场址/无分期的泛称地市风电占位（如 盐城海上风电场 / 江苏东台海上风电项目 / 内蒙古乌兰察布风电项目）
                if (
                    s_src in {"wind_tavily", "news_grid"}
                    and stype == "wind"
                    and s_cap >= 200_000.0
                    and not row["_own"]
                    and not row["_site"]
                    and not row["_ph"]
                ):
                    auth_sum = 0.0
                    for prev in kept:
                        if not (prev["_is_base"] or str(prev["_eff_src"]) == "nea_jdlk"):
                            continue
                        if not (row["_geo"] & prev["_geo"]):
                            continue
                        try:
                            dk = geocode.haversine_km(
                                float(row["longitude"]), float(row["latitude"]),
                                float(prev["longitude"]), float(prev["latitude"]),
                            )
                        except (TypeError, ValueError):
                            continue
                        if dk <= 100.0:
                            auth_sum += float(prev.get("capacity_kw") or 0.0)
                    if auth_sum >= s_cap * 0.70:
                        _delete_master(
                            row,
                            f"泛称地市风电占位（无业主/无场址/无分期，同区既有权威基座 {auth_sum / 1000.0:.0f} MW）",
                        )
                        v9_bloat_removed += 1
                        continue

                dup_reason = ""
                for prev in kept:
                    try:
                        dk = geocode.haversine_km(
                            float(row["longitude"]), float(row["latitude"]),
                            float(prev["longitude"]), float(prev["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    rank, reason = pipeline._match_v8_pair_duplicate(
                        c_name=s_name,
                        c_cap=s_cap,
                        c_src=s_src,
                        c_ph=row["_ph"],
                        c_own=row["_own"],
                        c_geo_bg=row["_geo"],
                        c_site_bg=row["_site"],
                        s_name=prev["_name_eff"],
                        s_cap=float(prev.get("capacity_kw") or 0.0),
                        s_src=str(prev["_eff_src"]),
                        s_ph=prev["_ph"],
                        s_own=prev["_own"],
                        s_geo_bg=prev["_geo"],
                        s_site_bg=prev["_site"],
                        dk=dk,
                        province=prov,
                    )
                    if rank > 0:
                        dup_reason = reason
                        break
                if dup_reason:
                    _delete_master(row, dup_reason)
                    v9_dup_removed += 1
                else:
                    kept.append(row)

            # 第三遍 A：直采/快讯子标段、GEM多期已含小分期、同场址已被更大权威站覆盖清理
            active = list(kept)
            for cand in [x for x in active if str(x["_eff_src"]) in {"wind_tavily", "news_grid"} and str(x["id"]) not in removed_ids]:
                c_cap = float(cand.get("capacity_kw") or 0.0)
                c_name = cand["_name_eff"]
                c_prio = prio_map.get(str(cand["_eff_src"]), 60)
                for parent in active:
                    pid = str(parent["id"])
                    if pid == str(cand["id"]) or pid in removed_ids:
                        continue
                    if prio_map.get(str(parent["_eff_src"]), 30) <= c_prio:
                        continue
                    p_cap = float(parent.get("capacity_kw") or 0.0)
                    if p_cap <= c_cap * 1.10:
                        continue
                    if cand["_own"] and parent["_own"] and not (cand["_own"] & parent["_own"]):
                        continue
                    if pipeline._phases_conflict(cand["_ph"], parent["_ph"]):
                        continue
                    try:
                        dk = geocode.haversine_km(
                            float(cand["longitude"]), float(cand["latitude"]),
                            float(parent["longitude"]), float(parent["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    if dk > (250.0 if is_vast else 100.0):
                        continue
                    if "标段" in c_name and bool(cand["_site"] & parent["_site"]) and p_cap >= c_cap * 1.50:
                        _delete_master(
                            cand,
                            f"子标段已包含在权威大项目「{parent['_name_eff']}」（{p_cap / 1000.0:.0f} MW）中",
                        )
                        v9_parent_removed += 1
                        break
                    if parent["_is_base"] and pipeline._MULTI_PHASE_GEM_RE.search(parent["_name_eff"]) and (
                        (cand["_site"] and (cand["_site"] & parent["_site"]))
                        or (not cand["_site"] and cand["_own"] and (cand["_own"] & parent["_own"]) and (cand["_geo"] & parent["_geo"]))
                    ):
                        _delete_master(
                            cand,
                            f"已包含在既有基座多期合计数「{parent['_name_eff']}」（{p_cap / 1000.0:.0f} MW）中",
                        )
                        v9_parent_removed += 1
                        break
                    if len(cand["_site"] & parent["_site"]) >= 2 and not cand["_ph"] and dk <= 35.0:
                        _delete_master(
                            cand,
                            f"同场址已被更大权威站「{parent['_name_eff']}」（{p_cap / 1000.0:.0f} MW, {dk:.1f}km）覆盖",
                        )
                        v9_parent_removed += 1
                        break

            # 第三遍 B：直采/快讯无分期大项目（>=400MW）覆盖库内既有权威分期/单站汇总清理
            for parent in sorted(
                [
                    x for x in active
                    if str(x["_eff_src"]) in {"wind_tavily", "news_grid"}
                    and str(x["id"]) not in removed_ids
                    and float(x.get("capacity_kw") or 0.0) >= 400_000.0
                ],
                key=lambda x: -float(x.get("capacity_kw") or 0.0),
            ):
                if parent["_ph"]:
                    continue
                pid = str(parent["id"])
                p_cap = float(parent.get("capacity_kw") or 0.0)
                p_name = parent["_name_eff"]
                p_prio = prio_map.get(str(parent["_eff_src"]), 60)
                is_base_or_cum = ("基地" in p_name) or (not cap_in_name_re.search(p_name))
                hi_children: list[dict[str, Any]] = []
                for other in active:
                    oid = str(other["id"])
                    if oid == pid or oid in removed_ids:
                        continue
                    if prio_map.get(str(other["_eff_src"]), 30) <= p_prio:
                        continue
                    o_cap = float(other.get("capacity_kw") or 0.0)
                    if not (0 < o_cap < p_cap * 0.92):
                        continue
                    if parent["_own"] and other["_own"] and not (parent["_own"] & other["_own"]):
                        continue
                    try:
                        dk = geocode.haversine_km(
                            float(parent["longitude"]), float(parent["latitude"]),
                            float(other["longitude"]), float(other["latitude"]),
                        )
                    except (TypeError, ValueError):
                        continue
                    if dk > (200.0 if is_vast else 120.0):
                        continue
                    same_site = bool(parent["_site"] and (parent["_site"] & other["_site"]))
                    same_own_geo = bool(
                        not parent["_site"]
                        and is_base_or_cum
                        and parent["_own"]
                        and (parent["_own"] & other["_own"])
                        and (parent["_geo"] & other["_geo"])
                    )
                    if same_site or same_own_geo:
                        hi_children.append(other)
                if not hi_children:
                    continue
                hi_sum = sum(float(o.get("capacity_kw") or 0.0) for o in hi_children)
                thresh = 0.38 if ("基地" in p_name and p_cap >= 1_000_000.0) else 0.50
                if hi_sum >= p_cap * thresh and (
                    len(hi_children) >= 2
                    or (len(hi_children) == 1 and float(hi_children[0].get("capacity_kw") or 0.0) >= p_cap * thresh)
                ):
                    names = " + ".join(o["_name_eff"][:14] for o in hi_children[:3])
                    _delete_master(
                        parent,
                        f"无分期汇总项目（{p_cap / 1000.0:.0f} MW）覆盖既有权威站（{hi_sum / 1000.0:.0f} MW：{names}），自动清理防重复计容",
                    )
                    v9_parent_removed += 1

        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, ts),
        )
    return {
        "v9_bloat_removed": v9_bloat_removed,
        "v9_dup_removed": v9_dup_removed,
        "v9_parent_removed": v9_parent_removed,
    }



def unlock_upgraded_bureaus_once(migration_key: str = "migration_unlock_bureaus_v4") -> int:
    """一次性幂等迁移：解锁华北局(河北/蒙西)、湖南办、福建办、浙江办在表格压缩与附件优先级修复前产生且 extracted_count=0 的旧文档，使下次历史回溯自动重扫而不重复消耗已成功文档的配额。"""
    initialize()
    if get_setting(migration_key, "") == "1":
        return 0
    like_clauses = " OR ".join("LOWER(url) LIKE ?" for _ in _UPGRADED_BUREAU_HOSTS)
    params = [f"%{host}%" for host in _UPGRADED_BUREAU_HOSTS]
    with db() as c:
        cur = c.execute(
            f"DELETE FROM source_documents WHERE extracted_count = 0 AND ({like_clauses})",
            params,
        )
        unlocked = int(cur.rowcount or 0)
        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, now_iso()),
        )
    return unlocked


def cleanup_master_duplicates_once(migration_key: str = "migration_dedup_master_v5") -> dict[str, int]:
    """一次性幂等自愈：清理主库中同源新闻父子容量重复（如 1200MW 总工程与 500+700MW 子风场并存）、跨媒体引号代号/同容量重复站，以及新闻标题明确标注首批小容量并网却误录为总规划容量的记录。"""
    from . import dedup, geocode, pipeline, sources

    initialize()
    if get_setting(migration_key, "") == "1":
        return {"parent_removed": 0, "dup_removed": 0, "cap_adjusted": 0}

    ts = now_iso()
    parent_removed = 0
    dup_removed = 0
    cap_adjusted = 0

    with db() as c:
        rows = [
            dict(r)
            for r in c.execute(
                """
                SELECT id, name, type, capacity_kw, latitude, longitude, province, source, source_url, source_title
                FROM stations_master
                WHERE status = 'operating' AND source != 'custom'
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
        ]
        removed_ids: set[str] = set()

        # 1) 同源 news_grid URL 内父子容量加和防重（如乌兰察布 1200MW 父工程 vs 500MW+700MW 子风场）
        by_news_url: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if r["source"] == "news_grid" and (r.get("source_url") or "").strip():
                by_news_url.setdefault(r["source_url"].strip(), []).append(r)
        for _u, grp in by_news_url.items():
            if len(grp) < 3:
                continue
            _, dropped = dedup.filter_parent_child_duplicates(grp, cap_key="capacity_kw")
            for rec in dropped:
                sid = str(rec["id"])
                if sid in removed_ids:
                    continue
                removed_ids.add(sid)
                parent_removed += 1
                reason_msg = "同篇报道已录入细粒度子场站且容量之和与父级工程一致，自动清理父级汇总记录防重复计容"
                c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
                c.execute(
                    """
                    UPDATE station_candidates
                    SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                    WHERE name = ? AND review_status IN ('auto_merged', 'approved')
                    """,
                    (reason_msg, ts, rec["name"]),
                )

        # 2) 跨源同省同类型同容量(±5%)且共享专有引号代号（如「阿电入乌」）或名称高度重合(>=0.78)的重复站去重
        live_rows = [r for r in rows if str(r["id"]) not in removed_ids]
        # 优先保留基座/高优先级来源（gem/nea > news_grid），同源按先入库保留
        live_rows.sort(
            key=lambda r: (
                0 if str(r["id"]).startswith(("gem:", "wri:")) else 1,
                -pipeline.SOURCE_PRIORITY.get(str(r["source"] or ""), 50),
                str(r["id"]),
            )
        )
        kept: list[dict[str, Any]] = []
        for rec in live_rows:
            sid = str(rec["id"])
            prov = str(rec.get("province") or "")
            stype = str(rec.get("type") or "")
            cap = float(rec.get("capacity_kw") or 0.0)
            tags = dedup.extract_quoted_project_tags(str(rec.get("name") or ""))
            dup_of: dict[str, Any] | None = None
            for prev in kept:
                if prev["province"] != prov or prev["type"] != stype:
                    continue
                p_cap = float(prev.get("capacity_kw") or 0.0)
                if p_cap <= 0 or abs(p_cap - cap) / max(p_cap, cap) > 0.05:
                    continue
                prev_tags = dedup.extract_quoted_project_tags(str(prev.get("name") or ""))
                shared_tag = bool(tags and (tags & prev_tags))
                sim = pipeline._name_similarity(str(rec["name"]), str(prev["name"]))
                dist = geocode.haversine_km(
                    float(rec["longitude"]), float(rec["latitude"]),
                    float(prev["longitude"]), float(prev["latitude"]),
                )
                if (shared_tag and dist <= 120.0) or (sim >= 0.78 and dist <= 80.0):
                    dup_of = prev
                    break
            if dup_of is not None:
                removed_ids.add(sid)
                dup_removed += 1
                reason_msg = f"与主库既有同项目「{dup_of['name']}」同省同容量重合，自动清理重复入库记录"
                c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
                c.execute(
                    """
                    UPDATE station_candidates
                    SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                    WHERE name = ? AND review_status IN ('auto_merged', 'approved')
                    """,
                    (reason_msg, ts, rec["name"]),
                )
            else:
                kept.append(rec)

        # 3) 修正新闻标题明确写「某容量并网/带电」却把规划总容量录为在运容量的快讯（如标题写 16MW 并网带电、误录 200MW）
        for rec in kept:
            if rec["source"] != "news_grid":
                continue
            title = str(rec.get("source_title") or "")
            if not title or not any(k in title for k in ("并网", "带电", "投产", "送电")):
                continue
            if any(k in title for k in ("全容量", "全容并网")):
                continue
            title_caps = [sources.parse_capacity_kw(m.group(0)) for m in sources._CAPACITY_RE.finditer(title)]
            valid_caps = [float(x) for x in title_caps if x is not None and float(x) >= 5000.0]
            if len(valid_caps) == 1:
                t_kw = valid_caps[0]
                cur_kw = float(rec.get("capacity_kw") or 0.0)
                if cur_kw >= t_kw * 3.0:
                    c.execute(
                        "UPDATE stations_master SET capacity_kw = ?, updated_at = ? WHERE id = ?",
                        (t_kw, ts, rec["id"]),
                    )
                    cap_adjusted += 1

        c.execute(
            "INSERT OR REPLACE INTO station_settings (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, ts),
        )
    return {"parent_removed": parent_removed, "dup_removed": dup_removed, "cap_adjusted": cap_adjusted}


def restore_shrunken_base_stations(base_cap_map: dict[str, float]) -> list[dict[str, Any]]:
    """恢复因许可变更/分期机组覆盖而被改小的基座存量站（gem:*/wri:*），防止 500 MW 大站被 50 MW 分期覆盖丢容。"""
    if not base_cap_map:
        return []
    initialize()
    restored: list[dict[str, Any]] = []
    ts = now_iso()
    with db() as c:
        rows = c.execute(
            "SELECT id, name, capacity_kw, source FROM stations_master WHERE source != 'custom'"
        ).fetchall()
        for r in rows:
            sid = str(r["id"])
            base_kw = base_cap_map.get(sid)
            if base_kw is None or base_kw <= 0:
                continue
            cur_kw = float(r["capacity_kw"] or 0.0)
            if cur_kw >= base_kw * 0.98:
                continue
            name = str(r["name"] or "")
            reason_msg = (
                f"许可变更/分期容量（{cur_kw / 1000.0:.1f} MW）小于既有基座整站容量（{base_kw / 1000.0:.1f} MW），"
                "已自动回退保留基座完整装机容量"
            )
            c.execute("DELETE FROM stations_master WHERE id = ?", (sid,))
            c.execute(
                """
                UPDATE station_candidates
                SET review_status = 'excluded', llm_reason = ?, reviewed_at = ?
                WHERE (matched_station_id = ? OR name = ?) AND review_status IN ('auto_merged', 'approved')
                """,
                (reason_msg, ts, sid, name),
            )
            restored.append({"id": sid, "name": name, "old_mw": round(cur_kw / 1000.0, 2), "base_mw": round(base_kw / 1000.0, 2)})
    return restored


def list_operating_master_stations() -> list[dict[str, Any]]:
    """读取 SQLite 主库中所有在运增量/覆盖场站，供 site_forecast 与基座目录合并。"""
    initialize()
    with db() as c:
        rows = c.execute(
            """
            SELECT id, name, short_name, type, capacity_kw, latitude, longitude,
                   province, city, district, owner_name, source, source_url,
                   source_title, raw_excerpt, coord_precision, confidence,
                   created_at, updated_at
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
                "source_title": r["source_title"] or "",
                "raw_excerpt": r["raw_excerpt"] or "",
                "owner_name": r["owner_name"] or None,
                "coord_precision": r["coord_precision"],
                "confidence": float(r["confidence"]),
                "created_at": r["created_at"],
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
        "source_title": (record.get("source_title", "") or "")[:200],
        "updated_at": ts,
    }
    with db() as c:
        existing = c.execute(
            "SELECT sources_json, created_at, source_title, raw_excerpt FROM stations_master WHERE id = ?",
            (sid,),
        ).fetchone()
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
        source_title = (record.get("source_title") or (existing["source_title"] if existing else "") or "")[:200]
        raw_excerpt = (record.get("raw_excerpt") or (existing["raw_excerpt"] if existing else "") or "")[:360]
        c.execute(
            """
            INSERT OR REPLACE INTO stations_master (
                id, name, short_name, type, capacity_kw, latitude, longitude,
                province, city, district, owner_name, status, source, source_id,
                source_url, source_title, raw_excerpt, coord_precision, confidence,
                sources_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                source_title,
                raw_excerpt,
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


def bulk_upsert_master_and_candidates(
    master_records: list[dict[str, Any]],
    candidate_records: list[dict[str, Any]],
) -> int:
    """单事务批量写入主库场站与自动入库溯源记录，消除建档立卡月度批量同步的逐行 SQLite 提交开销。"""
    initialize()
    if not master_records and not candidate_records:
        return 0
    ts = now_iso()
    written = 0
    with db() as c:
        existing_map: dict[str, sqlite3.Row] = {}
        ids = [str(r["id"]).strip() for r in master_records if r.get("id")]
        for chunk_start in range(0, len(ids), 400):
            chunk = ids[chunk_start : chunk_start + 400]
            placeholders = ",".join("?" for _ in chunk)
            rows = c.execute(
                f"SELECT id, sources_json, created_at, source_title, raw_excerpt FROM stations_master WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            for row in rows:
                existing_map[str(row["id"])] = row

        master_rows = []
        for record in master_records:
            sid = str(record["id"]).strip()
            if not sid:
                continue
            name = str(record["name"]).strip()[:128]
            short_name = (str(record.get("short_name") or name).strip())[:18]
            source_entry = {
                "source": record.get("source", "manual"),
                "source_id": record.get("source_id", ""),
                "source_url": record.get("source_url", ""),
                "source_title": (record.get("source_title", "") or "")[:200],
                "updated_at": ts,
            }
            existing = existing_map.get(sid)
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
            source_title = (record.get("source_title") or (existing["source_title"] if existing else "") or "")[:200]
            raw_excerpt = (record.get("raw_excerpt") or (existing["raw_excerpt"] if existing else "") or "")[:360]
            master_rows.append(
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
                    source_title,
                    raw_excerpt,
                    record.get("coord_precision", "unknown") or "unknown",
                    float(record.get("confidence", 0.85)),
                    json.dumps(sources, ensure_ascii=False),
                    created_at,
                    ts,
                )
            )
            written += 1

        if master_rows:
            c.executemany(
                """
                INSERT OR REPLACE INTO stations_master (
                    id, name, short_name, type, capacity_kw, latitude, longitude,
                    province, city, district, owner_name, status, source, source_id,
                    source_url, source_title, raw_excerpt, coord_precision, confidence,
                    sources_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                master_rows,
            )

        if candidate_records:
            cand_rows = [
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
                )
                for item in candidate_records
            ]
            c.executemany(
                """
                INSERT INTO station_candidates (
                    dedup_action, matched_station_id, matched_station_name, match_distance_km,
                    name, type, capacity_kw, province, city, district, location_hint,
                    latitude, longitude, coord_precision, owner_name, project_status,
                    source, source_id, source_url, source_title, raw_excerpt,
                    llm_reason, confidence, review_status, created_at, reviewed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                cand_rows,
            )
    return written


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


def list_candidates_paginated(
    review_status: str = "all",
    *,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """按状态分页查询自动入库与排除审计记录。"""
    initialize()
    size = max(1, min(int(page_size or 20), 200))
    req_page = max(1, int(page or 1))
    where_sql = ""
    params: list[Any] = []
    if review_status == "auto_merged":
        where_sql = "WHERE review_status IN ('auto_merged', 'approved')"
    elif review_status == "excluded":
        where_sql = "WHERE review_status IN ('excluded', 'rejected')"
    elif review_status != "all":
        where_sql = "WHERE review_status = ?"
        params.append(review_status)

    with db() as c:
        total = int(c.execute(f"SELECT COUNT(*) FROM station_candidates {where_sql}", params).fetchone()[0])
        total_pages = max(1, (total + size - 1) // size)
        safe_page = min(req_page, total_pages)
        offset = (safe_page - 1) * size
        rows = c.execute(
            f"SELECT * FROM station_candidates {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, size, offset),
        ).fetchall()
    return {
        "total": total,
        "page": safe_page,
        "page_size": size,
        "total_pages": total_pages,
        "items": [dict(r) for r in rows],
    }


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


def list_geocode_failed_candidates(limit: int = 200) -> list[dict[str, Any]]:
    """查询此前仅因定位失败被排除的 ≥5MW 在运风光候选，供定位逻辑修复后零 LLM 自动补救。"""
    initialize()
    lim = max(1, min(limit, 500))
    with db() as c:
        rows = c.execute(
            """
            SELECT * FROM station_candidates
            WHERE review_status = 'excluded'
              AND project_status = 'operating'
              AND type IN ('wind', 'solar')
              AND capacity_kw >= 5000
              AND (latitude IS NULL OR longitude IS NULL)
              AND llm_reason LIKE '%无法定位%'
              AND llm_reason NOT LIKE '%已复检%'
            ORDER BY id DESC
            LIMIT ?
            """,
            (lim,),
        ).fetchall()
    return [dict(r) for r in rows]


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


def update_sync_run_progress(
    run_id: int,
    *,
    docs_scanned: int = 0,
    llm_calls: int = 0,
    auto_merged: int = 0,
    skipped: int = 0,
    message: str = "",
) -> None:
    """运行中实时刷新 sync_runs 进度，避免长回溯期间后台表格一直显示 0 / +0 / —。"""
    initialize()
    with db() as c:
        c.execute(
            """
            UPDATE sync_runs
            SET docs_scanned = ?, llm_calls = ?, auto_merged = ?, skipped = ?, message = ?
            WHERE id = ? AND status = 'running'
            """,
            (docs_scanned, llm_calls, auto_merged, skipped, message[:500], run_id),
        )


def mark_interrupted_runs() -> int:
    """服务重启时把残留的 running 记录修正为 interrupted，说明已解析数据已安全保留可断点续跑。"""
    initialize()
    with db() as c:
        cur = c.execute(
            """
            UPDATE sync_runs
            SET status = 'interrupted',
                finished_at = COALESCE(finished_at, ?),
                message = CASE
                    WHEN message IS NOT NULL AND message != '' THEN message || '（服务重启中断，已入库场站与已读公告已保留，可重新触发续跑）'
                    ELSE '服务重启中断（已入库场站与已读公告已保留，可重新触发续跑）'
                END
            WHERE status = 'running'
            """,
            (now_iso(),),
        )
        return int(cur.rowcount or 0)


def append_sync_log(run_id: int, source: str, message: str, level: str = "info") -> int:
    """追加一条实时同步日志，自动裁剪仅保留最近 600 条防止表体积膨胀。"""
    initialize()
    lvl = level if level in {"info", "ok", "skip", "warn", "error"} else "info"
    with db() as c:
        cur = c.execute(
            "INSERT INTO sync_logs (run_id, source, level, message, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(run_id), (source or "")[:32], lvl, (message or "")[:500], now_iso()),
        )
        row_id = int(cur.lastrowid)
        if row_id % 50 == 0:
            c.execute("DELETE FROM sync_logs WHERE id <= ?", (row_id - 600,))
        return row_id


def list_sync_logs(limit: int = 120, run_id: int | None = None) -> list[dict[str, Any]]:
    """按时间正序返回最近 N 条同步日志，便于后台终端面板自上而下阅读。"""
    initialize()
    lim = max(1, min(limit, 300))
    with db() as c:
        if run_id is not None:
            rows = c.execute(
                "SELECT * FROM sync_logs WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                (int(run_id), lim),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [dict(r) for r in reversed(rows)]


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


def clear_negative_geocode_cache() -> int:
    """清理历史可能因瞬时限流写入的空坐标负缓存，确保定位补救可重新查询百度接口。"""
    initialize()
    with db() as c:
        cur = c.execute("DELETE FROM geocode_cache WHERE latitude IS NULL OR longitude IS NULL")
        return int(cur.rowcount or 0)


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


SOURCE_PUBLIC_LABELS: dict[str, str] = {
    "nea_jdlk": "国家能源局建档立卡名录",
    "nea_license": "国家能源局发电业务许可",
    "nea_backfill": "国家能源局发电业务许可",
    "wind_tavily": "全网风电并网直采",
    "news_grid": "行业并网快讯",
    "osm": "OpenStreetMap 实测地图",
    "manual_llm": "官方公告 AI 收录",
    "custom": "平台核验收录",
}


def _iso_to_cn_day(iso_str: str | None) -> str:
    if not iso_str:
        return today_cn()
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
    except ValueError:
        return iso_str[:10] if len(iso_str) >= 10 else today_cn()


def list_new_stations_feed(days: int = 30, limit: int = 60, stype: str | None = None) -> dict[str, Any]:
    """面向公开用户端的「每日新增场站播报」数据集：按北京时间日期分组，附带完整场站参数与信息来源溯源。"""
    initialize()
    lim = max(1, min(limit, 120))
    window_days = max(1, min(days, 180))
    now_cn = datetime.now(SHANGHAI_TZ)
    today_str = now_cn.strftime("%Y-%m-%d")
    week_cutoff = (now_cn - timedelta(days=6)).strftime("%Y-%m-%d")
    window_cutoff = (now_cn - timedelta(days=window_days - 1)).strftime("%Y-%m-%d")

    cache_key = (db_stamp(), today_str, window_days, lim, stype if stype in {"wind", "solar"} else None)
    with _cache_lock:
        cached = _NEW_FEED_CACHE.get(cache_key)
        if cached is not None:
            return cached

    today_count = 0
    today_kw = 0.0
    week_count = 0
    week_kw = 0.0
    total_count = 0
    total_kw = 0.0
    picked_rows: list[tuple[sqlite3.Row, str, float]] = []

    with db() as c:
        # 1. 轻量汇总在运场站总数与今日/近7日统计（只取 3 列，无关联子查询）
        for sr in c.execute(
            "SELECT capacity_kw, created_at, updated_at FROM stations_master WHERE status = 'operating'"
        ):
            total_count += 1
            cap_kw = float(sr["capacity_kw"] or 0.0)
            total_kw += cap_kw
            day = _iso_to_cn_day(sr["created_at"] or sr["updated_at"])
            if day == today_str:
                today_count += 1
                today_kw += cap_kw
            if day >= week_cutoff:
                week_count += 1
                week_kw += cap_kw

        # 2. 按索引倒序仅拾取前 lim 条展示记录，避免对上万条场站逐行反查 candidate 表
        type_clause = " AND m.type = ?" if stype in {"wind", "solar"} else ""
        type_params: tuple[Any, ...] = (stype,) if stype in {"wind", "solar"} else ()
        cursor = c.execute(
            f"""
            SELECT m.id, m.name, m.short_name, m.type, m.capacity_kw, m.latitude, m.longitude,
                   m.province, m.city, m.district, m.owner_name, m.source, m.source_url,
                   m.source_title, m.raw_excerpt, m.coord_precision, m.confidence,
                   m.sources_json, m.created_at, m.updated_at
            FROM stations_master m
            WHERE m.status = 'operating'{type_clause}
            ORDER BY m.created_at DESC, m.updated_at DESC
            """,
            type_params,
        )
        for r in cursor:
            day = _iso_to_cn_day(r["created_at"] or r["updated_at"])
            if day < window_cutoff and len(picked_rows) >= 20:
                continue
            picked_rows.append((r, day, float(r["capacity_kw"] or 0.0)))
            if len(picked_rows) >= lim:
                break
        cursor.close()

        # 3. 仅对缺失标题或摘录的少量待展示场站（<= 120 条）走索引批量回填一次 candidate 溯源
        missing_names = sorted({
            r["name"] for r, _, _ in picked_rows
            if r["name"] and (not r["source_title"] or not r["raw_excerpt"])
        })
        cand_by_name: dict[str, tuple[str, str]] = {}
        if missing_names:
            placeholders = ",".join("?" for _ in missing_names)
            for cr in c.execute(
                f"""
                SELECT name, source_title, raw_excerpt
                FROM station_candidates
                WHERE review_status IN ('auto_merged', 'approved')
                  AND name IN ({placeholders})
                ORDER BY id DESC
                """,
                missing_names,
            ):
                cname = cr["name"]
                if cname not in cand_by_name:
                    cand_by_name[cname] = (cr["source_title"] or "", cr["raw_excerpt"] or "")

        last_run = c.execute(
            "SELECT finished_at FROM sync_runs WHERE status = 'ok' AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()

    sliced: list[dict[str, Any]] = []
    for r, day, cap_kw in picked_rows:
        try:
            sources_list = json.loads(r["sources_json"] or "[]")
        except ValueError:
            sources_list = []
        src_code = r["source"] or "manual_llm"
        cand_title, cand_excerpt = cand_by_name.get(r["name"], ("", ""))
        sliced.append(
            {
                "id": r["id"],
                "name": r["name"],
                "short_name": r["short_name"] or r["name"][:18],
                "type": r["type"],
                "capacity_kw": cap_kw,
                "capacity_mw": round(cap_kw / 1000.0, 2),
                "latitude": float(r["latitude"]),
                "longitude": float(r["longitude"]),
                "province": r["province"] or "",
                "city": r["city"] or "",
                "district": r["district"] or "",
                "owner_name": r["owner_name"] or "",
                "coord_precision": r["coord_precision"] or "unknown",
                "confidence": float(r["confidence"] or 0.85),
                "source": src_code,
                "source_label": SOURCE_PUBLIC_LABELS.get(src_code, "公开来源自动收录"),
                "source_url": r["source_url"] or "",
                "source_title": r["source_title"] or cand_title or "",
                "raw_excerpt": r["raw_excerpt"] or cand_excerpt or "",
                "sources": sources_list,
                "added_day": day,
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        )

    by_day_map: dict[str, dict[str, Any]] = {}
    for item in sliced:
        d = item["added_day"]
        grp = by_day_map.setdefault(
            d,
            {"day": d, "count": 0, "wind_count": 0, "solar_count": 0, "capacity_mw": 0.0, "items": []},
        )
        grp["count"] += 1
        if item["type"] == "wind":
            grp["wind_count"] += 1
        else:
            grp["solar_count"] += 1
        grp["capacity_mw"] = round(grp["capacity_mw"] + item["capacity_mw"], 2)
        grp["items"].append(item)

    by_day = [by_day_map[k] for k in sorted(by_day_map.keys(), reverse=True)]
    result = {
        "summary": {
            "today": today_str,
            "today_count": today_count,
            "today_capacity_mw": round(today_kw / 1000.0, 1),
            "week_count": week_count,
            "week_capacity_mw": round(week_kw / 1000.0, 1),
            "total_synced_count": total_count,
            "total_synced_capacity_mw": round(total_kw / 1000.0, 1),
            "latest_sync_at": last_run["finished_at"] if last_run else None,
        },
        "by_day": by_day,
        "items": sliced,
    }
    with _cache_lock:
        if len(_NEW_FEED_CACHE) >= _NEW_FEED_CACHE_MAX:
            _NEW_FEED_CACHE.pop(next(iter(_NEW_FEED_CACHE)))
        _NEW_FEED_CACHE[cache_key] = result
    return result


def upsert_distributed_pv_provinces(
    period: str,
    provinces: list[dict[str, Any]],
    *,
    source_title: str = "",
    source_url: str = "",
) -> int:
    """独立写入/更新国家能源局各省分布式光伏装机台账（与集中式场站 stations_master 严格隔离）。"""
    initialize()
    ts = now_iso()
    written = 0
    with db() as c:
        for row in provinces:
            prov = str(row.get("province") or "").strip()
            if not prov:
                continue
            dist_gw = max(0.0, float(row.get("distributed_pv_gw") or 0.0))
            house_gw = max(0.0, min(dist_gw, float(row.get("household_pv_gw") or 0.0)))
            comm_raw = row.get("commercial_pv_gw")
            comm_gw = max(0.0, float(comm_raw)) if comm_raw is not None else round(max(0.0, dist_gw - house_gw), 4)
            cent_gw = max(0.0, float(row.get("centralized_pv_gw") or 0.0))
            tot_raw = row.get("total_pv_gw")
            tot_gw = max(dist_gw, float(tot_raw)) if tot_raw is not None else round(cent_gw + dist_gw, 4)
            ytd_dist = float(row.get("ytd_new_distributed_gw") or 0.0)
            ytd_house = float(row.get("ytd_new_household_gw") or 0.0)
            ytd_comm_raw = row.get("ytd_new_commercial_gw")
            ytd_comm = float(ytd_comm_raw) if ytd_comm_raw is not None else round(max(0.0, ytd_dist - ytd_house), 4)
            c.execute(
                """
                INSERT OR REPLACE INTO distributed_pv_provinces (
                    period, province, total_pv_gw, centralized_pv_gw, distributed_pv_gw,
                    household_pv_gw, commercial_pv_gw, ytd_new_distributed_gw,
                    ytd_new_household_gw, ytd_new_commercial_gw, source_title, source_url, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    period.strip(),
                    prov,
                    round(tot_gw, 4),
                    round(cent_gw, 4),
                    round(dist_gw, 4),
                    round(house_gw, 4),
                    round(comm_gw, 4),
                    round(ytd_dist, 4),
                    round(ytd_house, 4),
                    round(ytd_comm, 4),
                    (source_title or "")[:200],
                    (source_url or "")[:500],
                    ts,
                ),
            )
            written += 1
    return written


def latest_distributed_pv_provinces() -> dict[str, Any] | None:
    """读取最新一期 31 省独立分布式光伏台账；若库内尚未写入则返回 None（调用方可回退到内置权威基线）。"""
    initialize()
    with db() as c:
        row = c.execute("SELECT period FROM distributed_pv_provinces ORDER BY period DESC LIMIT 1").fetchone()
        if not row:
            return None
        period = str(row["period"])
        rows = c.execute(
            """
            SELECT period, province, total_pv_gw, centralized_pv_gw, distributed_pv_gw,
                   household_pv_gw, commercial_pv_gw, ytd_new_distributed_gw,
                   ytd_new_household_gw, ytd_new_commercial_gw, source_title, source_url, updated_at
            FROM distributed_pv_provinces
            WHERE period = ?
            ORDER BY distributed_pv_gw DESC
            """,
            (period,),
        ).fetchall()
    if not rows:
        return None
    items = [dict(r) for r in rows]
    return {
        "period": period,
        "source_title": items[0].get("source_title") or "",
        "source_url": items[0].get("source_url") or "",
        "updated_at": items[0].get("updated_at") or "",
        "provinces": items,
    }


def _period_sort_key(period: str) -> tuple[int, int]:
    """将 '2026-Q4' / '2026-09' / '2026年第四季度' 等统计期归一化为可比较的 (year, month_end) 序对。"""
    s = (period or "").strip().upper()
    if not s:
        return (0, 0)
    m_q = re.search(r"(20\d{2})[\s\-/年]*Q([1-4])", s)
    if m_q:
        return (int(m_q.group(1)), int(m_q.group(2)) * 3)
    m_cn_q = re.search(r"(20\d{2})年?第?([一二三四1234])季度", s)
    if m_cn_q:
        q_map = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
        return (int(m_cn_q.group(1)), q_map.get(m_cn_q.group(2), 0) * 3)
    m_ym = re.search(r"(20\d{2})[\s\-/年]+(0?[1-9]|1[0-2])", s)
    if m_ym:
        return (int(m_ym.group(1)), int(m_ym.group(2)))
    m_y = re.search(r"(20\d{2})", s)
    if m_y:
        return (int(m_y.group(1)), 0)
    return (0, 0)


def upsert_distributed_pv_county_overrides(
    rows: list[dict[str, Any]],
    *,
    period: str = "",
    source_title: str = "",
    source_url: str = "",
) -> int:
    """写入或无损合并县级实测分布式光伏容量 / 承载力红黄绿预警与可开放容量（严格独立于 stations_master）。

    防倒退与无损合并规则：
    - 支持仅含 `grid_warning` / `open_capacity_mw` 的 B 类承载力公告（`distributed_mw` 可为 None）；
    - 新公告不覆盖既有实测 `distributed_mw`（除非新公告本身带有更新的实测装机容量）；
    - 严格按统计期（如 2026-Q4 > 2026-Q3 > 2025-Q4）比较，旧期历史公告绝不倒退覆盖新期预警与可开放容量。
    """
    initialize()
    ts = now_iso()
    written = 0
    with db() as c:
        for row in rows:
            adcode = str(row.get("adcode") or "").strip()
            prov = str(row.get("province") or "").strip()
            county = str(row.get("county") or "").strip()
            if not adcode or not prov or not county:
                continue

            dist_raw = row.get("distributed_mw")
            dist_mw: float | None = None
            if dist_raw is not None and str(dist_raw).strip() != "":
                val = float(dist_raw)
                if val > 0:
                    dist_mw = round(val, 3)

            house_raw = row.get("household_mw")
            comm_raw = row.get("commercial_mw")
            house_mw: float | None = None
            comm_mw: float | None = None
            if dist_mw is not None:
                if house_raw is not None and str(house_raw).strip() != "":
                    house_mw = round(max(0.0, min(dist_mw, float(house_raw))), 3)
                if comm_raw is not None and str(comm_raw).strip() != "":
                    comm_mw = round(max(0.0, min(dist_mw, float(comm_raw))), 3)
                if house_mw is not None and comm_mw is None:
                    comm_mw = round(max(0.0, dist_mw - house_mw), 3)
                elif comm_mw is not None and house_mw is None:
                    house_mw = round(max(0.0, dist_mw - comm_mw), 3)

            open_raw = row.get("open_capacity_mw")
            open_mw: float | None = None
            if open_raw is not None and str(open_raw).strip() != "":
                open_mw = round(max(0.0, float(open_raw)), 3)

            warning = str(row.get("grid_warning") or "").strip().lower()
            if warning not in {"red", "yellow", "green"}:
                warning = ""

            # 既无实测容量、又无预警等级、又无可开放容量的空记录直接忽略
            if dist_mw is None and not warning and open_mw is None:
                continue

            inc_period = (str(row.get("period") or period or "")).strip()[:20]
            inc_title = (str(row.get("source_title") or source_title or "")).strip()[:200]
            inc_url = (str(row.get("source_url") or source_url or "")).strip()[:500]
            inc_city = str(row.get("city") or "").strip()

            existing = c.execute(
                "SELECT * FROM distributed_pv_county_overrides WHERE adcode = ?",
                (adcode,),
            ).fetchone()

            if existing:
                old_period = str(existing["period"] or "")
                old_dist = existing["distributed_mw"]
                old_house = existing["household_mw"]
                old_comm = existing["commercial_mw"]
                old_warn = str(existing["grid_warning"] or "")
                old_open = existing["open_capacity_mw"]
                old_title = str(existing["source_title"] or "")
                old_url = str(existing["source_url"] or "")
                old_city = str(existing["city"] or "")

                inc_key = _period_sort_key(inc_period)
                old_key = _period_sort_key(old_period)

                if old_key > inc_key:
                    # 旧期公告绝不倒退覆盖新期预警/可开放容量；仅当库内尚缺实测装机容量且旧期带实测值时补充
                    if old_dist is None and dist_mw is not None:
                        final_dist = dist_mw
                        final_house = house_mw
                        final_comm = comm_mw
                        final_warn = old_warn or warning
                        final_open = old_open if old_open is not None else open_mw
                        final_period = old_period or inc_period
                        final_title = old_title or inc_title
                        final_url = old_url or inc_url
                    else:
                        continue
                else:
                    # 新期或同期公告：实测装机容量仅在 incoming 有值时更新，否则无损保留既有实测值
                    if dist_mw is not None:
                        final_dist = dist_mw
                        final_house = house_mw
                        final_comm = comm_mw
                    else:
                        final_dist = old_dist
                        final_house = old_house
                        final_comm = old_comm

                    same_year = inc_key[0] > 0 and inc_key[0] == old_key[0]
                    final_warn = warning or (old_warn if (inc_key == old_key or same_year) else "")
                    final_open = open_mw if open_mw is not None else (old_open if (inc_key == old_key or same_year) else None)
                    final_period = inc_period or old_period
                    final_title = inc_title or old_title
                    final_url = inc_url or old_url
                final_city = inc_city or old_city
            else:
                final_dist = dist_mw
                final_house = house_mw
                final_comm = comm_mw
                final_warn = warning
                final_open = open_mw
                final_period = inc_period
                final_title = inc_title
                final_url = inc_url
                final_city = inc_city

            c.execute(
                """
                INSERT OR REPLACE INTO distributed_pv_county_overrides (
                    adcode, province, city, county, distributed_mw, household_mw, commercial_mw,
                    grid_warning, open_capacity_mw, period, source_title, source_url, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    adcode,
                    prov,
                    final_city,
                    county,
                    final_dist,
                    final_house,
                    final_comm,
                    final_warn,
                    final_open,
                    final_period,
                    final_title,
                    final_url,
                    ts,
                ),
            )
            written += 1
    return written


def list_distributed_pv_county_overrides(province: str | None = None) -> list[dict[str, Any]]:
    """查询县级实测分布式光伏与承载力预警覆盖记录。"""
    initialize()
    with db() as c:
        if province:
            rows = c.execute(
                "SELECT * FROM distributed_pv_county_overrides WHERE province = ? ORDER BY COALESCE(distributed_mw, -1) DESC, adcode ASC",
                (province,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM distributed_pv_county_overrides ORDER BY COALESCE(distributed_mw, -1) DESC, adcode ASC"
            ).fetchall()
    return [dict(r) for r in rows]


def delete_distributed_pv_county_override(adcode: str) -> bool:
    """删除单条县级覆盖记录（恢复为省级官方口径降尺度）。"""
    initialize()
    with db() as c:
        cur = c.execute("DELETE FROM distributed_pv_county_overrides WHERE adcode = ?", (adcode.strip(),))
    return cur.rowcount > 0


def delete_distributed_pv_county_overrides_by_url(source_url: str) -> int:
    """按来源 URL 清除该篇公告写入的所有县级覆盖记录，便于定向重抽单位纠偏。"""
    initialize()
    url = (source_url or "").strip()
    if not url:
        return 0
    with db() as c:
        cur = c.execute("DELETE FROM distributed_pv_county_overrides WHERE source_url = ?", (url,))
    return int(cur.rowcount or 0)


def clear_county_override_open_capacity(adcode: str, *, min_open_mw: float = 2000.0) -> int:
    """清空单县已确认属于源表小数点遗漏/超量纲异常的 open_capacity_mw（保留其红黄绿预警等级与实测装机）。"""
    initialize()
    code = (adcode or "").strip()
    if not code:
        return 0
    with db() as c:
        cur = c.execute(
            "UPDATE distributed_pv_county_overrides SET open_capacity_mw = NULL, updated_at = ? WHERE adcode = ? AND open_capacity_mw >= ?",
            (now_iso(), code, float(min_open_mw)),
        )
    return int(cur.rowcount or 0)


def purge_distributed_pv_projects(project_ids: list[str] | tuple[str, ...]) -> int:
    """批量清理已确认坐标跨省漂移的有名分布式项目记录。"""
    initialize()
    ids = [str(pid or "").strip() for pid in project_ids if str(pid or "").strip()]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with db() as c:
        cur = c.execute(f"DELETE FROM distributed_pv_projects WHERE id IN ({placeholders})", ids)
    return int(cur.rowcount or 0)


def rebind_distributed_pv_project_county(
    project_id: str,
    *,
    adcode: str,
    province: str,
    city: str,
    county: str,
) -> int:
    """修正因县界邻近质心匹配偏差导致的有名分布式项目所属区县。"""
    initialize()
    pid = (project_id or "").strip()
    if not pid:
        return 0
    with db() as c:
        cur = c.execute(
            """
            UPDATE distributed_pv_projects
            SET adcode = ?, province = ?, city = ?, county = ?, updated_at = ?
            WHERE id = ?
            """,
            (adcode.strip(), province.strip(), city.strip(), county.strip(), now_iso(), pid),
        )
    return int(cur.rowcount or 0)


def list_distributed_county_urls_for_repair(
    url_substrings: tuple[str, ...] = (),
    *,
    max_installed_mw: float = 4000.0,
    max_open_mw: float = 10000.0,
) -> list[dict[str, str]]:
    """检索需做单位纠偏重抽的县级覆盖来源 URL（匹配指定特征子串或存在明显超量纲异常值的公告）。"""
    initialize()
    conds = ["distributed_mw > ?", "open_capacity_mw > ?"]
    params: list[Any] = [float(max_installed_mw), float(max_open_mw)]
    for sub in url_substrings:
        s = (sub or "").strip()
        if s:
            conds.append("source_url LIKE ?")
            params.append(f"%{s}%")
    where_sql = " OR ".join(conds)
    with db() as c:
        rows = c.execute(
            f"""
            SELECT source_url, MAX(source_title) AS source_title, MAX(province) AS province, COUNT(*) AS cnt
            FROM distributed_pv_county_overrides
            WHERE source_url != '' AND ({where_sql})
            GROUP BY source_url
            ORDER BY cnt DESC
            """,
            params,
        ).fetchall()
    return [
        {
            "source_url": str(r["source_url"] or ""),
            "source_title": str(r["source_title"] or ""),
            "province": str(r["province"] or ""),
            "count": int(r["cnt"] or 0),
        }
        for r in rows
        if r["source_url"]
    ]


def _dpv_project_precision_rank(precision: str) -> int:
    return {
        "manual_verified": 5,
        "exact_plant": 4,
        "baidu_poi": 4,
        "baidu_town": 3,
        "baidu_county": 2,
        "county_center": 1,
    }.get((precision or "").strip().lower(), 0)


def upsert_distributed_pv_project(rec: dict[str, Any]) -> bool:
    """写入或无损更新单条有名有坐标的独立分布式光伏项目（严格隔离于 stations_master，不混入集中式台账）。"""
    initialize()
    pid = str(rec.get("id") or "").strip()
    name = str(rec.get("name") or "").strip()[:140]
    if not pid or not name:
        return False
    cap_kw = float(rec.get("capacity_kw") or 0.0)
    if cap_kw <= 0 or cap_kw > 60000.0:
        return False
    lat = rec.get("latitude")
    lon = rec.get("longitude")
    if lat is None or lon is None:
        return False
    lat_f, lon_f = float(lat), float(lon)
    if not (15.0 <= lat_f <= 56.0 and 70.0 <= lon_f <= 138.0):
        return False

    adcode = str(rec.get("adcode") or "").strip()[:12]
    province = str(rec.get("province") or "").strip()[:32]
    city = str(rec.get("city") or "").strip()[:32]
    county = str(rec.get("county") or "").strip()[:48]
    category = str(rec.get("category") or "commercial").strip()[:32]
    precision = str(rec.get("coord_precision") or "exact_plant").strip()[:32]
    owner_name = str(rec.get("owner_name") or "").strip()[:100]
    source = str(rec.get("source") or "news_grid").strip()[:40]
    source_id = str(rec.get("source_id") or "").strip()[:80]
    source_url = str(rec.get("source_url") or "").strip()[:500]
    source_title = str(rec.get("source_title") or "").strip()[:200]
    raw_excerpt = str(rec.get("raw_excerpt") or "").strip()[:500]
    ts = now_iso()

    with db() as c:
        existing = c.execute(
            "SELECT * FROM distributed_pv_projects WHERE id = ?",
            (pid,),
        ).fetchone()
        if not existing and adcode:
            # 同县同名防重：按原名精确匹配避免重复写入
            existing = c.execute(
                "SELECT * FROM distributed_pv_projects WHERE adcode = ? AND name = ? LIMIT 1",
                (adcode, name),
            ).fetchone()
        if existing:
            target_id = str(existing["id"])
            old_cap = float(existing["capacity_kw"] or 0.0)
            old_prec = str(existing["coord_precision"] or "")
            keep_new_coord = _dpv_project_precision_rank(precision) >= _dpv_project_precision_rank(old_prec)
            final_lat = lat_f if keep_new_coord else float(existing["latitude"])
            final_lon = lon_f if keep_new_coord else float(existing["longitude"])
            final_prec = precision if keep_new_coord else old_prec
            final_cap = max(old_cap, cap_kw)
            c.execute(
                """
                UPDATE distributed_pv_projects
                SET name = ?, capacity_kw = ?, latitude = ?, longitude = ?,
                    adcode = COALESCE(NULLIF(?, ''), adcode),
                    province = COALESCE(NULLIF(?, ''), province),
                    city = COALESCE(NULLIF(?, ''), city),
                    county = COALESCE(NULLIF(?, ''), county),
                    category = COALESCE(NULLIF(?, ''), category),
                    coord_precision = ?,
                    owner_name = COALESCE(NULLIF(?, ''), owner_name),
                    source_url = COALESCE(NULLIF(?, ''), source_url),
                    source_title = COALESCE(NULLIF(?, ''), source_title),
                    raw_excerpt = COALESCE(NULLIF(?, ''), raw_excerpt),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    round(final_cap, 1),
                    round(final_lat, 5),
                    round(final_lon, 5),
                    adcode,
                    province,
                    city,
                    county,
                    category,
                    final_prec,
                    owner_name,
                    source_url,
                    source_title,
                    raw_excerpt,
                    ts,
                    target_id,
                ),
            )
            return True

        c.execute(
            """
            INSERT INTO distributed_pv_projects (
                id, name, capacity_kw, latitude, longitude, adcode, province, city, county,
                category, coord_precision, owner_name, source, source_id, source_url,
                source_title, raw_excerpt, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pid,
                name,
                round(cap_kw, 1),
                round(lat_f, 5),
                round(lon_f, 5),
                adcode,
                province,
                city,
                county,
                category,
                precision,
                owner_name,
                source,
                source_id,
                source_url,
                source_title,
                raw_excerpt,
                ts,
                ts,
            ),
        )
    return True


def bulk_seed_distributed_pv_projects(records: list[dict[str, Any]]) -> int:
    """幂等批量导入历史有名有坐标分布式光伏项目种子（INSERT OR IGNORE，零 LLM 消耗、不覆盖后续增量更新）。"""
    initialize()
    if not records:
        return 0
    ts = now_iso()
    rows_to_insert = []
    for r in records:
        pid = str(r.get("id") or "").strip()
        name = str(r.get("name") or "").strip()[:140]
        cap_kw = float(r.get("capacity_kw") or 0.0)
        lat = r.get("latitude")
        lon = r.get("longitude")
        if not pid or not name or cap_kw <= 0 or lat is None or lon is None:
            continue
        rows_to_insert.append(
            (
                pid,
                name,
                round(cap_kw, 1),
                round(float(lat), 5),
                round(float(lon), 5),
                str(r.get("adcode") or "").strip()[:12],
                str(r.get("province") or "").strip()[:32],
                str(r.get("city") or "").strip()[:32],
                str(r.get("county") or "").strip()[:48],
                str(r.get("category") or "commercial").strip()[:32],
                str(r.get("coord_precision") or "exact_plant").strip()[:32],
                str(r.get("owner_name") or "").strip()[:100],
                str(r.get("source") or "gem_distributed").strip()[:40],
                str(r.get("source_id") or "").strip()[:80],
                str(r.get("source_url") or "").strip()[:500],
                str(r.get("source_title") or "").strip()[:200],
                str(r.get("raw_excerpt") or "").strip()[:500],
                ts,
                ts,
            )
        )
    if not rows_to_insert:
        return 0
    with db() as c:
        before = int(c.execute("SELECT COUNT(*) FROM distributed_pv_projects").fetchone()[0])
        c.executemany(
            """
            INSERT OR IGNORE INTO distributed_pv_projects (
                id, name, capacity_kw, latitude, longitude, adcode, province, city, county,
                category, coord_precision, owner_name, source, source_id, source_url,
                source_title, raw_excerpt, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        after = int(c.execute("SELECT COUNT(*) FROM distributed_pv_projects").fetchone()[0])
    return max(0, after - before)


def count_distributed_pv_projects() -> int:
    initialize()
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM distributed_pv_projects").fetchone()[0])


def list_distributed_pv_projects(
    *,
    province: str = "",
    adcode: str = "",
    city: str = "",
    search: str = "",
    limit: int = 80,
    exact_only: bool = False,
) -> list[dict[str, Any]]:
    """查询有名有坐标的独立分布式光伏项目列表（按装机容量降序）。"""
    initialize()
    clauses: list[str] = []
    params: list[Any] = []
    if adcode.strip():
        clauses.append("adcode = ?")
        params.append(adcode.strip())
    if province.strip():
        clauses.append("province = ?")
        params.append(province.strip())
    if city.strip():
        clauses.append("city LIKE ?")
        params.append(f"%{city.strip()}%")
    if search.strip():
        q = f"%{search.strip()}%"
        clauses.append("(name LIKE ? OR county LIKE ? OR city LIKE ? OR owner_name LIKE ?)")
        params.extend([q, q, q, q])
    if exact_only:
        clauses.append("coord_precision IN ('exact_plant', 'manual_verified', 'baidu_poi', 'baidu_town')")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM distributed_pv_projects {where} ORDER BY capacity_kw DESC, id ASC"
    if limit and limit > 0:
        sql += " LIMIT ?"
        params.append(int(limit))
    with db() as c:
        rows = c.execute(sql, tuple(params)).fetchall()
    return [dict(r) for r in rows]


def query_distributed_pv_projects(
    *,
    province: str = "",
    adcode: str = "",
    category: str = "",
    source: str = "",
    search: str = "",
    sort: str = "capacity_desc",
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    """后台全量检索与分页查询有名有坐标分布式光伏项目（含命中总容量统计与可选筛选维度）。"""
    initialize()
    clauses: list[str] = []
    params: list[Any] = []
    if adcode.strip():
        clauses.append("adcode = ?")
        params.append(adcode.strip())
    if province.strip():
        clauses.append("province = ?")
        params.append(province.strip())
    if category.strip():
        clauses.append("category = ?")
        params.append(category.strip())
    if source.strip():
        clauses.append("source = ?")
        params.append(source.strip())
    if search.strip():
        q = f"%{search.strip()}%"
        clauses.append("(name LIKE ? OR county LIKE ? OR city LIKE ? OR province LIKE ? OR owner_name LIKE ? OR adcode LIKE ?)")
        params.extend([q, q, q, q, q, q])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    order_map = {
        "capacity_desc": "capacity_kw DESC, id ASC",
        "capacity_asc": "capacity_kw ASC, id ASC",
        "updated_desc": "updated_at DESC, capacity_kw DESC",
        "name_asc": "name ASC, capacity_kw DESC",
    }
    order_sql = order_map.get(sort, order_map["capacity_desc"])
    safe_page = max(1, int(page))
    safe_size = max(1, min(int(page_size), 100))
    offset = (safe_page - 1) * safe_size

    with db() as c:
        agg = c.execute(
            f"""
            SELECT COUNT(*) AS cnt,
                   COALESCE(SUM(capacity_kw), 0) AS total_kw,
                   COUNT(DISTINCT CASE WHEN adcode != '' THEN adcode END) AS covered_counties
            FROM distributed_pv_projects {where}
            """,
            tuple(params),
        ).fetchone()
        rows = c.execute(
            f"SELECT * FROM distributed_pv_projects {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            (*params, safe_size, offset),
        ).fetchall()
        provinces = [
            str(r[0])
            for r in c.execute(
                "SELECT DISTINCT province FROM distributed_pv_projects WHERE province != '' ORDER BY province ASC"
            ).fetchall()
        ]
        sources_list = [
            str(r[0])
            for r in c.execute(
                "SELECT DISTINCT source FROM distributed_pv_projects WHERE source != '' ORDER BY source ASC"
            ).fetchall()
        ]

    total = int(agg["cnt"] or 0) if agg else 0
    total_mw = round(float(agg["total_kw"] or 0.0) / 1000.0, 2) if agg else 0.0
    covered_counties = int(agg["covered_counties"] or 0) if agg else 0
    total_pages = max(1, (total + safe_size - 1) // safe_size)
    return {
        "total": total,
        "page": safe_page,
        "page_size": safe_size,
        "total_pages": total_pages,
        "summary": {
            "total_mw": total_mw,
            "covered_counties": covered_counties,
        },
        "provinces": provinces,
        "sources": sources_list,
        "items": [dict(r) for r in rows],
    }


def distributed_pv_project_stats() -> dict[str, Any]:
    """按县区/省份/全国汇总已归档的有名有坐标分布式光伏项目统计。"""
    initialize()
    with db() as c:
        by_adcode_rows = c.execute(
            """
            SELECT adcode,
                   COUNT(*) AS cnt,
                   SUM(capacity_kw) AS total_kw,
                   SUM(CASE WHEN coord_precision IN ('exact_plant', 'manual_verified', 'baidu_poi', 'baidu_town') THEN 1 ELSE 0 END) AS exact_cnt,
                   SUM(CASE WHEN coord_precision IN ('exact_plant', 'manual_verified', 'baidu_poi', 'baidu_town') THEN capacity_kw ELSE 0 END) AS exact_kw
            FROM distributed_pv_projects
            WHERE adcode != ''
            GROUP BY adcode
            """
        ).fetchall()
        by_prov_rows = c.execute(
            """
            SELECT province,
                   COUNT(*) AS cnt,
                   SUM(capacity_kw) AS total_kw,
                   COUNT(DISTINCT CASE WHEN adcode != '' THEN adcode END) AS covered_counties
            FROM distributed_pv_projects
            WHERE province != ''
            GROUP BY province
            """
        ).fetchall()
        totals = c.execute(
            """
            SELECT COUNT(*) AS cnt,
                   COALESCE(SUM(capacity_kw), 0) AS total_kw,
                   COUNT(DISTINCT CASE WHEN adcode != '' THEN adcode END) AS covered_counties,
                   SUM(CASE WHEN coord_precision IN ('exact_plant', 'manual_verified', 'baidu_poi', 'baidu_town') THEN 1 ELSE 0 END) AS exact_cnt
            FROM distributed_pv_projects
            """
        ).fetchone()
    by_adcode = {
        str(r["adcode"]): {
            "count": int(r["cnt"] or 0),
            "total_mw": round(float(r["total_kw"] or 0.0) / 1000.0, 2),
            "exact_count": int(r["exact_cnt"] or 0),
            "exact_mw": round(float(r["exact_kw"] or 0.0) / 1000.0, 2),
        }
        for r in by_adcode_rows
    }
    by_province = {
        str(r["province"]): {
            "count": int(r["cnt"] or 0),
            "total_mw": round(float(r["total_kw"] or 0.0) / 1000.0, 2),
            "covered_counties": int(r["covered_counties"] or 0),
        }
        for r in by_prov_rows
    }
    return {
        "total_projects": int(totals["cnt"] or 0) if totals else 0,
        "total_mw": round(float(totals["total_kw"] or 0.0) / 1000.0, 2) if totals else 0.0,
        "covered_counties": int(totals["covered_counties"] or 0) if totals else 0,
        "exact_coord_projects": int(totals["exact_cnt"] or 0) if totals else 0,
        "by_adcode": by_adcode,
        "by_province": by_province,
    }


def list_excluded_distributed_candidates(limit: int = 500) -> list[dict[str, Any]]:
    """查询历史上因分布式/屋顶属性被集中式门禁排除、但具备有效容量与坐标的候选项目，供零 LLM 自动回捞至独立分布式项目台账。"""
    initialize()
    with db() as c:
        rows = c.execute(
            """
            SELECT * FROM station_candidates
            WHERE review_status = 'excluded'
              AND type = 'solar'
              AND project_status = 'operating'
              AND capacity_kw IS NOT NULL
              AND capacity_kw >= 500
              AND capacity_kw <= 50000
              AND latitude IS NOT NULL
              AND longitude IS NOT NULL
              AND (llm_reason LIKE '%分布式%' OR llm_reason LIKE '%屋顶%')
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


