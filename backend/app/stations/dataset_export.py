"""新能源场站全量数据集导出服务：快照打包（含 README.md 与 metadata.json）、多格式序列化与下载审计。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import threading
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import site_forecast
from . import distributed_pv, store

SHANGHAI_TZ = timezone(timedelta(hours=8))

DATASET_SCOPES: tuple[str, ...] = (
    "all",
    "centralized",
    "distributed_projects",
    "distributed_counties",
)

EXPORT_FORMATS: tuple[str, ...] = ("csv", "geojson", "json", "jsonl")

DAILY_DOWNLOAD_LIMIT = max(1, int(os.getenv("STATION_DATASET_DAILY_LIMIT", "30")))

_CACHE_LOCK = threading.Lock()
_META_CACHE: tuple[str, dict[str, Any]] | None = None
_CATALOG_GENERATION = 0

_PRECISION_PUBLIC_MAP: dict[str, str] = {
    "exact_plant": "exact_plant",
    "manual_verified": "manual_verified",
    "baidu_poi": "poi_matched",
    "baidu_town": "town_centroid",
    "baidu_county": "county_centroid",
    "county_adcode": "county_centroid",
    "unknown": "catalog_reported",
    "": "catalog_reported",
}

_SOURCE_LABELS: dict[str, str] = {
    "gem": "Global Energy Monitor (GEM) 基座",
    "wri": "World Resources Institute (WRI) 全球电厂库",
    "gem_distributed": "GEM 分布式/工商业光伏核验库",
    "nea_jdlk": "国家能源局可再生能源建档立卡名录",
    "nea_license": "国家能源局 18 个派出机构发电类许可公告",
    "nea_backfill": "国家能源局历史发电许可回溯",
    "wind_tavily": "全网风电并网直采",
    "news_grid": "能源行业并网快讯",
    "osm": "OpenStreetMap (Overpass) 增量",
    "manual_llm": "官方公告结构化解析",
}

_FORMAT_META: tuple[dict[str, str], ...] = (
    {
        "id": "csv",
        "label": "CSV",
        "ext": "csv",
        "badge": "Excel 推荐",
        "description": "UTF-8 with BOM 编码，Windows/macOS Excel 直接双击打开不乱码，适合表格统计与 BI 导入。",
    },
    {
        "id": "geojson",
        "label": "GeoJSON",
        "ext": "geojson",
        "badge": "GIS 地图",
        "description": "标准 RFC 7946 FeatureCollection（WGS-84 / EPSG:4326），可直接拖入 QGIS、ArcGIS、Kepler.gl 或 GeoPandas。",
    },
    {
        "id": "json",
        "label": "JSON",
        "ext": "json",
        "badge": "程序接口",
        "description": "包含顶层 meta 摘要与完整 records 数组，适合前后端程序与脚本直接解析。",
    },
    {
        "id": "jsonl",
        "label": "JSONL",
        "ext": "jsonl",
        "badge": "流式处理",
        "description": "每行一条独立 JSON 对象（NDJSON），适合 Python、DuckDB、Spark 与大模型管线流式读取。",
    },
)

CENTRALIZED_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "short_name",
    "type",
    "is_offshore",
    "capacity_mw",
    "capacity_kw",
    "latitude",
    "longitude",
    "province",
    "city",
    "district",
    "region",
    "owner_name",
    "status",
    "coord_precision",
    "source",
    "source_title",
    "source_url",
    "updated_at",
)

DISTRIBUTED_PROJECT_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "category",
    "capacity_mw",
    "capacity_kw",
    "latitude",
    "longitude",
    "adcode",
    "province",
    "city",
    "county",
    "owner_name",
    "coord_precision",
    "source",
    "source_title",
    "source_url",
    "updated_at",
)

DISTRIBUTED_COUNTY_COLUMNS: tuple[str, ...] = (
    "adcode",
    "province",
    "city",
    "county",
    "region",
    "latitude",
    "longitude",
    "distributed_mw",
    "household_mw",
    "commercial_mw",
    "household_share_pct",
    "is_pilot",
    "urban",
    "rooftop_area_km2",
    "named_project_count",
    "named_project_mw",
    "residual_mw",
    "grid_warning",
    "open_capacity_mw",
    "data_source",
    "period",
    "source_title",
    "source_url",
)

DISTRIBUTED_PROVINCE_COLUMNS: tuple[str, ...] = (
    "period",
    "province",
    "region",
    "latitude",
    "longitude",
    "total_pv_gw",
    "centralized_pv_gw",
    "distributed_pv_gw",
    "household_pv_gw",
    "commercial_pv_gw",
    "distributed_share_pct",
    "household_share_pct",
    "ytd_new_distributed_gw",
    "ytd_new_household_gw",
    "ytd_new_commercial_gw",
    "county_count",
    "pilot_county_count",
    "measured_county_count",
    "calibrated_county_count",
    "warning_county_count",
    "named_project_count",
    "named_project_mw",
    "source_title",
    "source_url",
)


def invalidate_cache() -> None:
    """站点目录或分布式台账更新后失效内存元数据与磁盘快照缓存。"""
    global _META_CACHE, _CATALOG_GENERATION
    with _CACHE_LOCK:
        _META_CACHE = None
        _CATALOG_GENERATION += 1


def _exports_dir() -> Path:
    return store.ROOT / "exports"


def _cn_date_str() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _cn_now_str() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")


def _normalize_precision(raw: str | None, source: str = "") -> str:
    key = (raw or "").strip().lower()
    if key in _PRECISION_PUBLIC_MAP:
        mapped = _PRECISION_PUBLIC_MAP[key]
        if mapped == "catalog_reported" and source in {"gem", "gem_distributed"}:
            return "exact_plant"
        return mapped
    return key or "catalog_reported"


def _safe_float(val: Any, digits: int | None = None) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return round(num, digits) if digits is not None else num


_DL_LOG_LOCK = threading.Lock()
_DL_LOG_INIT_PATHS: set[Path] = set()


def _ensure_download_log_table() -> None:
    store.initialize()
    target = store.db_path().resolve()
    if target in _DL_LOG_INIT_PATHS and target.exists():
        return
    with _DL_LOG_LOCK:
        if target in _DL_LOG_INIT_PATHS and target.exists():
            return
        with store.db() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS dataset_download_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL DEFAULT 0,
                    user_email TEXT NOT NULL DEFAULT '',
                    auth_via TEXT NOT NULL DEFAULT 'cookie',
                    dataset TEXT NOT NULL,
                    format TEXT NOT NULL,
                    province TEXT NOT NULL DEFAULT '',
                    station_type TEXT NOT NULL DEFAULT '',
                    row_count INTEGER NOT NULL DEFAULT 0,
                    bytes_sent INTEGER NOT NULL DEFAULT 0,
                    ip TEXT NOT NULL DEFAULT '',
                    day TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_dataset_dl_user_day ON dataset_download_logs(user_id, day);
                CREATE INDEX IF NOT EXISTS idx_dataset_dl_day ON dataset_download_logs(day);
                CREATE INDEX IF NOT EXISTS idx_dataset_dl_created ON dataset_download_logs(created_at DESC);
                """
            )
        _DL_LOG_INIT_PATHS.add(target)


def check_user_download_quota(user_id: int, *, is_admin: bool = False) -> tuple[bool, int, int]:
    """检查单个登录用户的当日下载次数配额。返回 (allowed, used_today, daily_limit)。"""
    if is_admin:
        return True, 0, 0
    _ensure_download_log_table()
    today = store.today_cn()
    with store.db() as c:
        row = c.execute(
            "SELECT COUNT(*) AS cnt FROM dataset_download_logs WHERE user_id = ? AND day = ?",
            (int(user_id), today),
        ).fetchone()
    used = int(row["cnt"] or 0) if row else 0
    return used < DAILY_DOWNLOAD_LIMIT, used, DAILY_DOWNLOAD_LIMIT


def record_download_log(
    *,
    user_id: int,
    user_email: str,
    auth_via: str,
    dataset: str,
    fmt: str,
    province: str = "",
    station_type: str = "",
    row_count: int = 0,
    bytes_sent: int = 0,
    ip: str = "",
) -> None:
    """写入数据集下载审计记录，用于配额统计与后续运营分析。"""
    _ensure_download_log_table()
    with store.db() as c:
        c.execute(
            """
            INSERT INTO dataset_download_logs (
                user_id, user_email, auth_via, dataset, format,
                province, station_type, row_count, bytes_sent, ip, day, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(user_id),
                (user_email or "")[:120],
                (auth_via or "cookie")[:20],
                dataset[:40],
                fmt[:16],
                (province or "")[:32],
                (station_type or "")[:16],
                int(row_count),
                int(bytes_sent),
                (ip or "")[:64],
                store.today_cn(),
                store.now_iso(),
            ),
        )


_DATASET_LABELS: dict[str, str] = {
    "all": "全套完整数据包",
    "centralized": "集中式风光场站",
    "distributed_projects": "分布式有名项目",
    "distributed_counties": "县级分布式台账",
}

_AUTH_LABELS: dict[str, str] = {
    "cookie": "网页登录下载",
    "token": "API Token 下载",
}


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _format_download_log_row(r: Any) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "user_id": int(r["user_id"] or 0),
        "email": str(r["user_email"] or ""),
        "auth_via": str(r["auth_via"] or "cookie"),
        "dataset": str(r["dataset"] or ""),
        "dataset_label": _DATASET_LABELS.get(str(r["dataset"] or ""), str(r["dataset"] or "")),
        "format": str(r["format"] or "").upper(),
        "province": str(r["province"] or ""),
        "station_type": str(r["station_type"] or ""),
        "row_count": int(r["row_count"] or 0),
        "bytes_sent": int(r["bytes_sent"] or 0),
        "ip": str(r["ip"] or ""),
        "day": str(r["day"] or ""),
        "created_at": str(r["created_at"] or ""),
    }


def _query_download_logs_in_conn(
    c: Any,
    *,
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    clauses: list[str] = []
    params: list[Any] = []
    q_clean = q.strip().lower()
    if q_clean:
        like_pat = f"%{_escape_like(q_clean)}%"
        or_parts = [
            "LOWER(user_email) LIKE ? ESCAPE '\\'",
            "LOWER(dataset) LIKE ? ESCAPE '\\'",
            "LOWER(format) LIKE ? ESCAPE '\\'",
            "LOWER(province) LIKE ? ESCAPE '\\'",
            "LOWER(station_type) LIKE ? ESCAPE '\\'",
            "LOWER(ip) LIKE ? ESCAPE '\\'",
            "LOWER(auth_via) LIKE ? ESCAPE '\\'",
        ]
        params.extend([like_pat] * 7)
        matched_datasets = [k for k, lbl in _DATASET_LABELS.items() if q_clean in lbl.lower()]
        if matched_datasets:
            ph = ",".join("?" for _ in matched_datasets)
            or_parts.append(f"dataset IN ({ph})")
            params.extend(matched_datasets)
        if q_clean in "全国全量":
            or_parts.append("TRIM(province) = ''")
        if "风电" in q_clean:
            or_parts.append("station_type = 'wind'")
        if "光伏" in q_clean:
            or_parts.append("station_type = 'solar'")
        clauses.append("(" + " OR ".join(or_parts) + ")")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = int(c.execute(f"SELECT COUNT(*) FROM dataset_download_logs {where_sql}", params).fetchone()[0])
    size = max(1, min(int(page_size or 20), 200))
    total_pages = max(1, (total + size - 1) // size)
    safe_page = min(max(1, int(page or 1)), total_pages)
    offset = (safe_page - 1) * size
    rows = c.execute(
        f"""
        SELECT
            id, user_id, user_email, auth_via, dataset, format,
            province, station_type, row_count, bytes_sent, ip, day, created_at
        FROM dataset_download_logs
        {where_sql}
        ORDER BY id DESC
        LIMIT ? OFFSET ?
        """,
        (*params, size, offset),
    ).fetchall()
    return [_format_download_log_row(r) for r in rows], {
        "total": total,
        "page": safe_page,
        "page_size": size,
        "total_pages": total_pages,
    }


def list_download_logs(*, q: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """分页检索新能源场站数据集下载明细流水。"""
    _ensure_download_log_table()
    with store.db() as c:
        items, pagination = _query_download_logs_in_conn(c, q=q, page=page, page_size=page_size)
    return {**pagination, "items": items}


def get_download_stats(
    *,
    days: int = 14,
    limit: int | None = None,
    q: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """汇总管理员运营看板所需的新能源数据集下载统计（累计/今日/近 N 天趋势、维度分布、活跃用户与流水）。"""
    _ensure_download_log_table()
    clamped_days = max(1, min(int(days or 14), 90))
    effective_page_size = max(1, min(int(limit), 200)) if limit is not None else max(1, min(int(page_size or 20), 100))

    now_cn = datetime.now(SHANGHAI_TZ)
    today_date = now_cn.date()
    today_str = today_date.isoformat()
    yesterday_str = (today_date - timedelta(days=1)).isoformat()
    day_list = [(today_date - timedelta(days=clamped_days - 1 - i)).isoformat() for i in range(clamped_days)]
    start_day = day_list[0]

    with store.db() as c:
        tot_row = c.execute(
            """
            SELECT
                COUNT(*) AS total_downloads,
                COUNT(DISTINCT CASE WHEN user_id > 0 THEN CAST(user_id AS TEXT) ELSE LOWER(user_email) END) AS unique_users,
                COALESCE(SUM(bytes_sent), 0) AS total_bytes,
                COALESCE(SUM(row_count), 0) AS total_rows
            FROM dataset_download_logs
            """
        ).fetchone()

        period_row = c.execute(
            """
            SELECT
                COUNT(*) AS period_downloads,
                COUNT(DISTINCT CASE WHEN user_id > 0 THEN CAST(user_id AS TEXT) ELSE LOWER(user_email) END) AS unique_users,
                COALESCE(SUM(bytes_sent), 0) AS period_bytes
            FROM dataset_download_logs
            WHERE day >= ?
            """,
            (start_day,),
        ).fetchone()

        daily_rows = c.execute(
            """
            SELECT
                day,
                COUNT(*) AS downloads,
                COUNT(DISTINCT CASE WHEN user_id > 0 THEN CAST(user_id AS TEXT) ELSE LOWER(user_email) END) AS unique_users,
                COALESCE(SUM(bytes_sent), 0) AS bytes_sent
            FROM dataset_download_logs
            WHERE day >= ?
            GROUP BY day
            ORDER BY day ASC
            """,
            (start_day,),
        ).fetchall()

        ds_rows = c.execute(
            """
            SELECT dataset, COUNT(*) AS cnt
            FROM dataset_download_logs
            WHERE day >= ?
            GROUP BY dataset
            ORDER BY cnt DESC, dataset ASC
            """,
            (start_day,),
        ).fetchall()

        fmt_rows = c.execute(
            """
            SELECT format, COUNT(*) AS cnt
            FROM dataset_download_logs
            WHERE day >= ?
            GROUP BY format
            ORDER BY cnt DESC, format ASC
            """,
            (start_day,),
        ).fetchall()

        prov_rows = c.execute(
            """
            SELECT CASE WHEN TRIM(province) = '' THEN '全国全量' ELSE province END AS prov_label, COUNT(*) AS cnt
            FROM dataset_download_logs
            WHERE day >= ?
            GROUP BY prov_label
            ORDER BY cnt DESC, prov_label ASC
            LIMIT 10
            """,
            (start_day,),
        ).fetchall()

        auth_rows = c.execute(
            """
            SELECT auth_via, COUNT(*) AS cnt
            FROM dataset_download_logs
            WHERE day >= ?
            GROUP BY auth_via
            ORDER BY cnt DESC
            """,
            (start_day,),
        ).fetchall()

        top_user_rows = c.execute(
            """
            SELECT
                user_id,
                MAX(user_email) AS email,
                COUNT(*) AS downloads,
                SUM(CASE WHEN day >= ? THEN 1 ELSE 0 END) AS period_downloads,
                COALESCE(SUM(bytes_sent), 0) AS total_bytes,
                GROUP_CONCAT(DISTINCT UPPER(format)) AS formats_csv,
                MAX(created_at) AS last_download_at
            FROM dataset_download_logs
            GROUP BY CASE WHEN user_id > 0 THEN CAST(user_id AS TEXT) ELSE LOWER(user_email) END
            ORDER BY downloads DESC, last_download_at DESC
            LIMIT 20
            """,
            (start_day,),
        ).fetchall()

        recent_logs, logs_pagination = _query_download_logs_in_conn(
            c,
            q=q,
            page=page,
            page_size=effective_page_size,
        )

    daily_map = {
        str(r["day"]): {
            "downloads": int(r["downloads"] or 0),
            "unique_users": int(r["unique_users"] or 0),
            "bytes_sent": int(r["bytes_sent"] or 0),
        }
        for r in daily_rows
    }
    daily = [
        {
            "day": d,
            "downloads": daily_map.get(d, {}).get("downloads", 0),
            "unique_users": daily_map.get(d, {}).get("unique_users", 0),
            "bytes_sent": daily_map.get(d, {}).get("bytes_sent", 0),
        }
        for d in day_list
    ]

    period_dl = int(period_row["period_downloads"] or 0) if period_row else 0

    def _share(cnt: int) -> float:
        return round(cnt / period_dl * 100.0, 1) if period_dl > 0 else 0.0

    by_dataset = [
        {
            "key": str(r["dataset"]),
            "label": _DATASET_LABELS.get(str(r["dataset"]), str(r["dataset"])),
            "count": int(r["cnt"] or 0),
            "share": _share(int(r["cnt"] or 0)),
        }
        for r in ds_rows
    ]
    by_format = [
        {
            "key": str(r["format"]),
            "label": str(r["format"]).upper(),
            "count": int(r["cnt"] or 0),
            "share": _share(int(r["cnt"] or 0)),
        }
        for r in fmt_rows
    ]
    by_province = [
        {
            "province": str(r["prov_label"]),
            "count": int(r["cnt"] or 0),
            "share": _share(int(r["cnt"] or 0)),
        }
        for r in prov_rows
    ]
    by_auth = [
        {
            "key": str(r["auth_via"]),
            "label": _AUTH_LABELS.get(str(r["auth_via"]), str(r["auth_via"])),
            "count": int(r["cnt"] or 0),
            "share": _share(int(r["cnt"] or 0)),
        }
        for r in auth_rows
    ]

    top_users = [
        {
            "user_id": int(r["user_id"] or 0),
            "email": str(r["email"] or f"用户#{r['user_id']}"),
            "downloads": int(r["downloads"] or 0),
            "period_downloads": int(r["period_downloads"] or 0),
            "total_bytes": int(r["total_bytes"] or 0),
            "formats": sorted(f.strip() for f in str(r["formats_csv"] or "").split(",") if f.strip()),
            "last_download_at": str(r["last_download_at"] or ""),
        }
        for r in top_user_rows
    ]

    today_stats = daily_map.get(today_str, {"downloads": 0, "unique_users": 0})
    yesterday_stats = daily_map.get(yesterday_str, {"downloads": 0, "unique_users": 0})

    return {
        "days": clamped_days,
        "today": today_str,
        "summary": {
            "total_downloads": int(tot_row["total_downloads"] or 0) if tot_row else 0,
            "total_unique_users": int(tot_row["unique_users"] or 0) if tot_row else 0,
            "total_bytes": int(tot_row["total_bytes"] or 0) if tot_row else 0,
            "total_rows": int(tot_row["total_rows"] or 0) if tot_row else 0,
            "today_downloads": int(today_stats["downloads"]),
            "yesterday_downloads": int(yesterday_stats["downloads"]),
            "today_unique_users": int(today_stats["unique_users"]),
            "period_downloads": period_dl,
            "period_unique_users": int(period_row["unique_users"] or 0) if period_row else 0,
            "period_bytes": int(period_row["period_bytes"] or 0) if period_row else 0,
            "daily_limit": DAILY_DOWNLOAD_LIMIT,
        },
        "daily": daily,
        "by_dataset": by_dataset,
        "by_format": by_format,
        "by_province": by_province,
        "by_auth": by_auth,
        "top_users": top_users,
        "recent_logs": recent_logs,
        "logs_pagination": logs_pagination,
    }


def _clean_centralized_rows(
    *,
    province: str = "",
    station_type: str = "",
) -> list[dict[str, Any]]:
    """读取并规范化对外发布的集中式风光场站表（自动排除用户自建测试站与无来源示范站）。"""
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    st_type = station_type.strip().lower()
    raw_rows = site_forecast.grid_stations()

    cleaned: list[dict[str, Any]] = []
    for r in raw_rows:
        r_type = str(r.get("type") or "").strip().lower()
        if r_type not in {"wind", "solar"}:
            continue
        if st_type and r_type != st_type:
            continue
        prov = site_forecast._normalize_province(r.get("province"))
        if norm_prov and prov != norm_prov:
            continue
        lat = _safe_float(r.get("latitude"), 5)
        lon = _safe_float(r.get("longitude"), 5)
        if lat is None or lon is None:
            continue
        cap_kw = _safe_float(r.get("capacity_kw"), 1) or 0.0
        src = str(r.get("source") or "gem").strip()
        is_offshore = bool(r.get("is_offshore")) if r_type == "wind" else False
        cleaned.append(
            {
                "id": str(r.get("id") or ""),
                "name": str(r.get("name") or ""),
                "short_name": str(r.get("short_name") or r.get("name") or "")[:18],
                "type": r_type,
                "is_offshore": is_offshore,
                "capacity_mw": round(cap_kw / 1000.0, 3),
                "capacity_kw": cap_kw,
                "latitude": lat,
                "longitude": lon,
                "province": prov,
                "city": str(r.get("city") or ""),
                "district": str(r.get("district") or ""),
                "region": site_forecast._region_for_province(prov),
                "owner_name": str(r.get("owner_name") or ""),
                "status": str(r.get("status") or "operating"),
                "coord_precision": _normalize_precision(r.get("coord_precision"), source=src),
                "source": src,
                "source_title": str(r.get("source_title") or ""),
                "source_url": str(r.get("source_url") or ""),
                "updated_at": str(r.get("updated_at") or ""),
            }
        )
    cleaned.sort(key=lambda x: (-float(x["capacity_kw"]), x["id"]))
    return cleaned


def _clean_distributed_project_rows(*, province: str = "") -> list[dict[str, Any]]:
    """读取并规范化独立分布式光伏有名有坐标项目表。"""
    distributed_pv.ensure_projects_seeded()
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    raw_rows = store.list_distributed_pv_projects(province=norm_prov, limit=0)

    cleaned: list[dict[str, Any]] = []
    for r in raw_rows:
        lat = _safe_float(r.get("latitude"), 5)
        lon = _safe_float(r.get("longitude"), 5)
        if lat is None or lon is None:
            continue
        cap_kw = _safe_float(r.get("capacity_kw"), 1) or 0.0
        src = str(r.get("source") or "gem_distributed").strip()
        cleaned.append(
            {
                "id": str(r.get("id") or ""),
                "name": str(r.get("name") or ""),
                "category": str(r.get("category") or "commercial"),
                "capacity_mw": round(cap_kw / 1000.0, 3),
                "capacity_kw": cap_kw,
                "latitude": lat,
                "longitude": lon,
                "adcode": str(r.get("adcode") or ""),
                "province": str(r.get("province") or ""),
                "city": str(r.get("city") or ""),
                "county": str(r.get("county") or ""),
                "owner_name": str(r.get("owner_name") or ""),
                "coord_precision": _normalize_precision(r.get("coord_precision"), source=src),
                "source": src,
                "source_title": str(r.get("source_title") or ""),
                "source_url": str(r.get("source_url") or ""),
                "updated_at": str(r.get("updated_at") or ""),
            }
        )
    cleaned.sort(key=lambda x: (-float(x["capacity_kw"]), x["id"]))
    return cleaned


def _clean_distributed_county_rows(*, province: str = "") -> list[dict[str, Any]]:
    """读取并规范化全国 2,846 县分布式光伏装机与电网承载力台账。"""
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    raw_rows = distributed_pv.build_county_ledger(norm_prov)

    cleaned: list[dict[str, Any]] = []
    for r in raw_rows:
        cleaned.append(
            {
                "adcode": str(r.get("adcode") or ""),
                "province": str(r.get("province") or ""),
                "city": str(r.get("city") or ""),
                "county": str(r.get("county") or ""),
                "region": str(r.get("region") or ""),
                "latitude": _safe_float(r.get("latitude"), 5),
                "longitude": _safe_float(r.get("longitude"), 5),
                "distributed_mw": _safe_float(r.get("distributed_mw"), 2),
                "household_mw": _safe_float(r.get("household_mw"), 2),
                "commercial_mw": _safe_float(r.get("commercial_mw"), 2),
                "household_share_pct": _safe_float(r.get("household_share_pct"), 1),
                "is_pilot": bool(r.get("is_pilot")),
                "urban": bool(r.get("urban")),
                "rooftop_area_km2": _safe_float(r.get("rooftop_area_km2"), 2),
                "named_project_count": int(r.get("named_project_count") or 0),
                "named_project_mw": _safe_float(r.get("named_project_mw"), 2),
                "residual_mw": _safe_float(r.get("residual_mw"), 2),
                "grid_warning": str(r.get("grid_warning") or ""),
                "open_capacity_mw": _safe_float(r.get("open_capacity_mw"), 2),
                "data_source": str(r.get("data_source") or ""),
                "period": str(r.get("period") or ""),
                "source_title": str(r.get("source_title") or ""),
                "source_url": str(r.get("source_url") or ""),
            }
        )
    return cleaned


def _clean_distributed_province_rows(*, province: str = "") -> list[dict[str, Any]]:
    """读取并规范化全国 31 省分布式光伏官方基线表。"""
    ov = distributed_pv.get_overview()
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    period = str(ov.get("period") or distributed_pv.OFFICIAL_SEED_PERIOD)
    src_title = str(ov.get("source_title") or distributed_pv.OFFICIAL_SEED_TITLE)
    src_url = str(ov.get("source_url") or distributed_pv.OFFICIAL_SEED_URL)

    cleaned: list[dict[str, Any]] = []
    for p in ov.get("provinces") or []:
        if norm_prov and p.get("province") != norm_prov:
            continue
        cleaned.append(
            {
                "period": period,
                "province": str(p.get("province") or ""),
                "region": str(p.get("region") or ""),
                "latitude": _safe_float(p.get("latitude"), 4),
                "longitude": _safe_float(p.get("longitude"), 4),
                "total_pv_gw": _safe_float(p.get("total_pv_gw"), 3),
                "centralized_pv_gw": _safe_float(p.get("centralized_pv_gw"), 3),
                "distributed_pv_gw": _safe_float(p.get("distributed_pv_gw"), 3),
                "household_pv_gw": _safe_float(p.get("household_pv_gw"), 3),
                "commercial_pv_gw": _safe_float(p.get("commercial_pv_gw"), 3),
                "distributed_share_pct": _safe_float(p.get("distributed_share_pct"), 1),
                "household_share_pct": _safe_float(p.get("household_share_pct"), 1),
                "ytd_new_distributed_gw": _safe_float(p.get("ytd_new_distributed_gw"), 3),
                "ytd_new_household_gw": _safe_float(p.get("ytd_new_household_gw"), 3),
                "ytd_new_commercial_gw": _safe_float(p.get("ytd_new_commercial_gw"), 3),
                "county_count": int(p.get("county_count") or 0),
                "pilot_county_count": int(p.get("pilot_county_count") or 0),
                "measured_county_count": int(p.get("measured_county_count") or 0),
                "calibrated_county_count": int(p.get("calibrated_county_count") or 0),
                "warning_county_count": int(p.get("warning_county_count") or 0),
                "named_project_count": int(p.get("named_project_count") or 0),
                "named_project_mw": _safe_float(p.get("named_project_mw"), 2),
                "source_title": src_title,
                "source_url": src_url,
            }
        )
    return cleaned


def _dataset_fingerprint() -> str:
    """基于实际导出业务表的记录数与最近更新时间计算指纹，避免下载日志或同步日志写入误触发缓存失效。"""
    store.initialize()
    distributed_pv.ensure_seeded()
    distributed_pv.ensure_projects_seeded()
    with store.db() as c:
        m = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM stations_master WHERE status = 'operating'"
        ).fetchone()
        p = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM distributed_pv_projects"
        ).fetchone()
        o = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM distributed_pv_county_overrides"
        ).fetchone()
        dp = c.execute(
            "SELECT COUNT(*), COALESCE(MAX(period), ''), COALESCE(MAX(updated_at), '') FROM distributed_pv_provinces"
        ).fetchone()
    raw = (
        f"{_cn_date_str()}|{store.ROOT}|gen={_CATALOG_GENERATION}|"
        f"m={m[0]}:{m[1]}|p={p[0]}:{p[1]}|o={o[0]}:{o[1]}|dp={dp[0]}:{dp[1]}:{dp[2]}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def get_dataset_metadata() -> dict[str, Any]:
    """返回公开数据集基本情况、统计摘要、可选格式、字段说明与样例预览（免登录可查看）。"""
    global _META_CACHE
    fp = _dataset_fingerprint()
    with _CACHE_LOCK:
        if _META_CACHE is not None and _META_CACHE[0] == fp:
            return _META_CACHE[1]

    cent = _clean_centralized_rows()
    dpv_proj = _clean_distributed_project_rows()
    dpv_ov = distributed_pv.get_overview()
    dpv_counties = _clean_distributed_county_rows()

    wind_rows = [r for r in cent if r["type"] == "wind"]
    solar_rows = [r for r in cent if r["type"] == "solar"]
    offshore_cnt = sum(1 for r in wind_rows if r["is_offshore"])
    cent_gw = round(sum(float(r["capacity_kw"]) for r in cent) / 1_000_000.0, 2)
    wind_gw = round(sum(float(r["capacity_kw"]) for r in wind_rows) / 1_000_000.0, 2)
    solar_gw = round(sum(float(r["capacity_kw"]) for r in solar_rows) / 1_000_000.0, 2)

    src_counter = Counter(r["source"] for r in cent)
    sources_summary = [
        {
            "source": src,
            "label": _SOURCE_LABELS.get(src, src),
            "count": cnt,
        }
        for src, cnt in src_counter.most_common()
    ]

    dpv_proj_gw = round(sum(float(r["capacity_kw"]) for r in dpv_proj) / 1_000_000.0, 2)
    dpv_proj_counties = len({r["adcode"] for r in dpv_proj if r["adcode"]})
    measured_cnt = sum(1 for r in dpv_counties if r["data_source"] == "official_measured")
    calibrated_cnt = sum(1 for r in dpv_counties if r["data_source"] == "grid_warning_calibrated")
    warning_cnt = sum(1 for r in dpv_counties if r["grid_warning"] or r["open_capacity_mw"] is not None)
    pilot_cnt = sum(1 for r in dpv_counties if r["is_pilot"])

    provinces = sorted(
        {r["province"] for r in cent if r["province"]}
        | {r["province"] for r in dpv_counties if r["province"]}
    )
    latest_updated = max(
        (
            ts
            for ts in (
                *(r["updated_at"] for r in cent if r["updated_at"]),
                *(r["updated_at"] for r in dpv_proj if r["updated_at"]),
            )
            if ts
        ),
        default="",
    )

    version_date = _cn_date_str()
    meta: dict[str, Any] = {
        "version": version_date,
        "fingerprint": fp,
        "generated_at": _cn_now_str(),
        "latest_sync_at": latest_updated,
        "crs": "WGS-84 (EPSG:4326)",
        "license_summary": "多源融合公开数据集（GEM / WRI / Nature Comm. 遵守 CC BY 4.0，OSM 增量遵守 ODbL 1.0，能源局公开数据标注原始出处）",
        "daily_download_limit": DAILY_DOWNLOAD_LIMIT,
        "includes_readme": True,
        "provinces": provinces,
        "formats": list(_FORMAT_META),
        "datasets": [
            {
                "id": "all",
                "name": "全套完整数据包（推荐）",
                "subtitle": "集中式场站 + 分布式有名项目 + 2,846 县台账 + 31 省官方基线",
                "recommended": True,
                "record_count": len(cent) + len(dpv_proj) + len(dpv_counties) + len(dpv_ov.get("provinces") or []),
                "files": [
                    "centralized_stations",
                    "distributed_pv_projects",
                    "distributed_pv_counties",
                    "distributed_pv_provinces",
                ],
                "supports_province_filter": True,
                "supports_type_filter": False,
            },
            {
                "id": "centralized",
                "name": "集中式风电 / 光伏场站目录",
                "subtitle": f"{len(cent):,} 座场站 · {cent_gw:.1f} GW（风电 {len(wind_rows):,} / 光伏 {len(solar_rows):,}）",
                "recommended": False,
                "record_count": len(cent),
                "files": ["centralized_stations"],
                "supports_province_filter": True,
                "supports_type_filter": True,
            },
            {
                "id": "distributed_projects",
                "name": "分布式光伏有名精确坐标项目",
                "subtitle": f"{len(dpv_proj):,} 座工商业/屋顶项目 · {dpv_proj_gw:.2f} GW · 覆盖 {dpv_proj_counties:,} 县",
                "recommended": False,
                "record_count": len(dpv_proj),
                "files": ["distributed_pv_projects"],
                "supports_province_filter": True,
                "supports_type_filter": False,
            },
            {
                "id": "distributed_counties",
                "name": "全国县级分布式光伏与承载力台账",
                "subtitle": f"{len(dpv_counties):,} 县 · {float(dpv_ov.get('total_distributed_gw') or 0):.1f} GW · 含红黄绿预警与可开放容量",
                "recommended": False,
                "record_count": len(dpv_counties),
                "files": ["distributed_pv_counties", "distributed_pv_provinces"],
                "supports_province_filter": True,
                "supports_type_filter": False,
            },
        ],
        "summary": {
            "centralized_count": len(cent),
            "centralized_gw": cent_gw,
            "wind_count": len(wind_rows),
            "wind_gw": wind_gw,
            "offshore_wind_count": offshore_cnt,
            "solar_count": len(solar_rows),
            "solar_gw": solar_gw,
            "distributed_projects_count": len(dpv_proj),
            "distributed_projects_gw": dpv_proj_gw,
            "distributed_projects_counties": dpv_proj_counties,
            "distributed_province_count": int(dpv_ov.get("province_count") or 31),
            "distributed_county_count": len(dpv_counties),
            "distributed_total_gw": round(float(dpv_ov.get("total_distributed_gw") or 0.0), 2),
            "distributed_household_gw": round(float(dpv_ov.get("household_gw") or 0.0), 2),
            "distributed_commercial_gw": round(float(dpv_ov.get("commercial_gw") or 0.0), 2),
            "distributed_period": str(dpv_ov.get("period") or distributed_pv.OFFICIAL_SEED_PERIOD),
            "measured_county_count": measured_cnt,
            "calibrated_county_count": calibrated_cnt,
            "warning_county_count": warning_cnt,
            "pilot_county_count": pilot_cnt,
            "province_count": len(provinces),
            "sources": sources_summary,
        },
        "preview": {
            "centralized": cent[:3],
            "distributed_projects": dpv_proj[:3],
            "distributed_counties": dpv_counties[:3],
        },
    }

    with _CACHE_LOCK:
        _META_CACHE = (fp, meta)
    return meta


def render_readme_markdown(
    *,
    dataset: str = "all",
    fmt: str = "csv",
    province: str = "",
    station_type: str = "",
    file_stats: list[dict[str, Any]] | None = None,
) -> str:
    """动态生成随包附带的 README.md（含数据概况、完整字段字典、口径说明、读取代码与合规署名）。"""
    meta = get_dataset_metadata()
    s = meta["summary"]
    version = meta["version"]
    generated_at = _cn_now_str()
    ext = next((f["ext"] for f in _FORMAT_META if f["id"] == fmt), "csv")

    scope_titles = {
        "all": "全套完整数据包（集中式场站 + 分布式有名项目 + 县级/省级分布式台账）",
        "centralized": "集中式风电 / 光伏场站目录",
        "distributed_projects": "分布式光伏有名有坐标项目明细",
        "distributed_counties": "全国县级与省级分布式光伏装机及承载力台账",
    }
    filter_desc_parts: list[str] = []
    if province:
        filter_desc_parts.append(f"省份={province}")
    if station_type:
        filter_desc_parts.append(f"电源类型={'风电 (wind)' if station_type == 'wind' else '光伏 (solar)'}")
    filter_desc = "、".join(filter_desc_parts) if filter_desc_parts else "全国全量（无筛选）"

    lines: list[str] = [
        "# 晴川观象 · 中国新能源场站与分布式光伏公开数据集",
        "",
        f"> **版本日期**：`{version}`  ",
        f"> **导出时间**：`{generated_at}`  ",
        f"> **数据范围**：{scope_titles.get(dataset, dataset)}  ",
        f"> **筛选条件**：{filter_desc}  ",
        f"> **文件格式**：`{fmt.upper()}`（统一坐标系：`WGS-84 / EPSG:4326`）  ",
        "> **在线平台与实时功率预测**：https://meteo.weishenai.cn",
        "",
        "---",
        "",
        "## 1. 数据集概况（当前全库基准）",
        "",
        "| 模块 | 规模 | 说明 |",
        "| :--- | :--- | :--- |",
        f"| **集中式风电/光伏场站** | **{s['centralized_count']:,} 座 / {s['centralized_gw']:.2f} GW** | 风电 {s['wind_count']:,} 座（{s['wind_gw']:.2f} GW，含海上风电 {s['offshore_wind_count']} 座）；光伏 {s['solar_count']:,} 座（{s['solar_gw']:.2f} GW） |",
        f"| **分布式光伏有名项目** | **{s['distributed_projects_count']:,} 座 / {s['distributed_projects_gw']:.2f} GW** | 有真实项目名与精确坐标的工商业/屋顶/园区光伏项目，覆盖 {s['distributed_projects_counties']:,} 县 |",
        f"| **县级分布式光伏台账** | **{s['distributed_province_count']} 省 / {s['distributed_county_count']:,} 县（{s['distributed_total_gw']:.2f} GW）** | 国家能源局 {s['distributed_period']} 官方分省口径硬约束；含 {s['measured_county_count']} 个官方实测县、{s['calibrated_county_count']} 个承载力校准县、{s['pilot_county_count']} 个整县试点 |",
        "",
        "- **严格隔离防重算**：集中式场站表与分布式光伏台账严格分表管理，不包含平台用户自建测试站或无来源示范站。",
        "- **统一坐标系**：所有经纬度字段均为国际标准 **WGS-84（EPSG:4326）**；由国内地图接口补充定位的新增场站均已完成 BD-09/GCJ-02 → WGS-84 纠偏。",
        "",
    ]

    if file_stats:
        lines.extend(
            [
                "## 2. 本压缩包文件清单",
                "",
                "| 文件名 | 记录数 | 大小 | 说明 |",
                "| :--- | ---: | ---: | :--- |",
            ]
        )
        for item in file_stats:
            kb = item["size_bytes"] / 1024.0
            size_txt = f"{kb / 1024.0:.2f} MB" if kb >= 1024 else f"{kb:.1f} KB"
            lines.append(f"| `{item['filename']}` | {item['rows']:,} | {size_txt} | {item['description']} |")
        lines.extend(
            [
                "| `README.md` | — | — | 本数据说明文档（字段字典、口径与引用方式） |",
                "| `metadata.json` | — | — | 机器可读的快照版本、筛选参数与各文件 SHA-256 校验值 |",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "## 2. 数据文件组织",
                "",
                f"- `centralized_stations.{ext}`：全国集中式风电与光伏场站目录",
                f"- `distributed_pv_projects.{ext}`：独立分布式光伏有名有坐标项目明细",
                f"- `distributed_pv_counties.{ext}`：全国 2,846 县分布式光伏装机与电网承载力台账",
                f"- `distributed_pv_provinces.{ext}`：全国 31 省国家能源局分布式光伏官方统计基线",
                "- `README.md` + `metadata.json`：字段说明与校验清单",
                "",
            ]
        )

    lines.extend(
        [
            "## 3. 字段字典",
            "",
        ]
    )

    include_cent = dataset in {"all", "centralized"}
    include_dpv_proj = dataset in {"all", "distributed_projects"}
    include_dpv_county = dataset in {"all", "distributed_counties"}

    if include_cent:
        lines.extend(
            [
                f"### 3.1 集中式风电/光伏场站（`centralized_stations.{ext}`）",
                "",
                "| 字段 | 类型 | 单位/取值 | 说明 |",
                "| :--- | :--- | :--- | :--- |",
                "| `id` | string | 唯一主键 | 如 `gem:L100001014894`、`nea_license:...` |",
                "| `name` | string | 中文优先 | 场站完整名称 |",
                "| `short_name` | string | ≤18 字 | 场站简称 |",
                "| `type` | string | `wind` / `solar` | 电源类型：风电或光伏 |",
                "| `is_offshore` | boolean | `true` / `false` | 是否海上风电（光伏恒为 `false`） |",
                "| `capacity_mw` | float | MW | 装机容量（兆瓦） |",
                "| `capacity_kw` | float | kW | 装机容量（千瓦） |",
                "| `latitude` / `longitude` | float | 度（WGS-84） | 场站纬度 / 经度 |",
                "| `province` / `city` / `district` | string | 行政区划 | 归属省、市、区县（省份已归一化为国标全称） |",
                "| `region` | string | 七大电网区域 | 西北 / 华北 / 东北 / 华东 / 华中 / 华南 / 西南 |",
                "| `owner_name` | string | 可空 | 项目业主或开发企业名称 |",
                "| `status` | string | `operating` | 场站状态（默认仅导出在运场站） |",
                "| `coord_precision` | string | 见第 4 节 | 坐标精度分级（厂区实测 / POI / 乡镇 / 县级质心） |",
                "| `source` | string | 见第 5 节 | 主要信源标识 |",
                "| `source_title` / `source_url` | string | 可空 | 原始公告或报道标题与溯源链接 |",
                "| `updated_at` | string | ISO-8601 UTC | 增量同步记录最近更新时间（基座记录可能为空） |",
                "",
            ]
        )

    if include_dpv_proj:
        lines.extend(
            [
                f"### 3.2 分布式光伏有名有坐标项目（`distributed_pv_projects.{ext}`）",
                "",
                "| 字段 | 类型 | 单位/取值 | 说明 |",
                "| :--- | :--- | :--- | :--- |",
                "| `id` | string | 唯一主键 | 独立分布式项目 ID（前缀 `dpv_`） |",
                "| `name` | string | — | 项目完整名称 |",
                "| `category` | string | `rooftop` / `industrial_park` / `commercial` / `household_cluster` | 屋顶 / 工业园区 / 工商业分布式 / 整村户用集群 |",
                "| `capacity_mw` / `capacity_kw` | float | MW / kW | 项目装机容量 |",
                "| `latitude` / `longitude` | float | 度（WGS-84） | 项目经纬度坐标 |",
                "| `adcode` | string | 6 位国标码 | 归属区县行政区划代码 |",
                "| `province` / `city` / `county` | string | 行政区划 | 省、市、县名称 |",
                "| `owner_name` | string | 可空 | 业主/屋顶企业名称 |",
                "| `coord_precision` | string | 见第 4 节 | 坐标精度分级 |",
                "| `source` / `source_title` / `source_url` | string | — | 数据来源与溯源链接 |",
                "| `updated_at` | string | ISO-8601 UTC | 记录更新时间 |",
                "",
            ]
        )

    if include_dpv_county:
        lines.extend(
            [
                f"### 3.3 全国县级分布式光伏与承载力台账（`distributed_pv_counties.{ext}`）",
                "",
                "| 字段 | 类型 | 单位/取值 | 说明 |",
                "| :--- | :--- | :--- | :--- |",
                "| `adcode` | string | 6 位国标码 | 县级行政区划代码（CSV 打开请保持文本格式） |",
                "| `province` / `city` / `county` / `region` | string | 行政区划 | 省、市、县及七大区域 |",
                "| `latitude` / `longitude` | float | 度（WGS-84） | 县级行政中心坐标 |",
                "| `distributed_mw` | float | MW | 该县分布式光伏总装机（户用 + 工商业） |",
                "| `household_mw` / `commercial_mw` | float | MW | 户用分布式 / 工商业分布式装机 |",
                "| `household_share_pct` | float | % | 户用占该县分布式比例 |",
                "| `is_pilot` / `urban` | boolean | `true` / `false` | 是否国家能源局 676 整县试点 / 城区标识 |",
                "| `rooftop_area_km2` | float | km²（可空） | 卫星建筑屋顶面积先验（Nature Comm. 2023） |",
                "| `named_project_count` / `named_project_mw` | int / float | 座 / MW | 该县已归档有名分布式项目数与合计装机 |",
                "| `residual_mw` | float | MW | 扣减精确坐标有名项目后的县域残差装机（防重算） |",
                "| `grid_warning` | string | `red` / `yellow` / `green` / 空 | 电网分布式光伏承载力红黄绿预警等级 |",
                "| `open_capacity_mw` | float | MW（可空） | 公示剩余可开放接入容量 |",
                "| `data_source` | string | 见第 4 节 | `official_measured` / `grid_warning_calibrated` / `nea_provincial_downscaled` |",
                "| `period` / `source_title` / `source_url` | string | — | 统计期次与出处链接 |",
                "",
                f"### 3.4 省级分布式光伏官方基线（`distributed_pv_provinces.{ext}`）",
                "",
                "按全国 31 省汇总国家能源局官方口径的总光伏、集中式、分布式、户用、工商业累计装机（GW）与当年新增装机（GW），以及各省已对齐实测/承载力县数和有名项目统计。",
                "",
            ]
        )

    lines.extend(
        [
            "## 4. 坐标精度与数据口径说明",
            "",
            "### `coord_precision`（坐标精度分级）",
            "- `exact_plant`：场区级卫星/实测坐标（GEM 等精确点位）。",
            "- `manual_verified`：人工核验场区坐标。",
            "- `poi_matched`：通过场站/园区地理检索匹配并反算至 WGS-84 的点位坐标。",
            "- `town_centroid`：定位精度为乡镇/街道级质心，适合区域与网格聚合分析。",
            "- `county_centroid`：定位精度为区县级行政中心，单站微尺度选址请结合卫星图复核。",
            "- `catalog_reported`：沿用上游公开电厂台账提供的坐标。",
            "",
            "### `data_source`（县级分布式台账口径）",
            "- `official_measured`：直接采用地方能源局/电网公开的县级实测已并网分布式容量。",
            "- `grid_warning_calibrated`：已采集该县红/黄/绿承载力预警或可开放容量，结合饱和度系数在省级官方总量约束下校准。",
            "- `nea_provincial_downscaled`：在国家能源局分省官方总量硬约束下，结合卫星屋顶面积、太阳辐照度、整县试点与有名项目实证密度降尺度分配。",
            "",
            "## 5. 快速打开与读取示例",
            "",
            "### Excel / WPS",
            "- 本包内 `.csv` 文件采用 **UTF-8 with BOM** 编码，直接双击即可正常显示中文。",
            "- 如需避免 `adcode` 被转为数值，可在 Excel「数据 → 从文本/CSV」中将该列设为文本类型。",
            "",
            "### Python (pandas / geopandas)",
            "```python",
            "import pandas as pd",
            "",
            "# 1. 读取集中式场站 CSV",
            'df = pd.read_csv("centralized_stations.csv", dtype={"id": str})',
            'print(df.groupby(["province", "type"])["capacity_mw"].sum().unstack(fill_value=0).head())',
            "",
            "# 2. 读取 GeoJSON（需安装 geopandas）",
            "# import geopandas as gpd",
            '# gdf = gpd.read_file("centralized_stations.geojson")',
            "```",
            "",
            "### QGIS / ArcGIS",
            "- `.geojson` 文件直接拖入画布即可渲染（默认 `EPSG:4326`）。",
            "- `.csv` 文件使用「添加分隔文本图层」，指定 `X = longitude`、`Y = latitude`、坐标系选 `EPSG:4326`。",
            "",
            "## 6. 数据来源、许可协议与免责声明",
            "",
            "本数据集由「晴川观象（meteo.weishenai.cn）」多源采集、清洗、跨源去重与空间校准整合而成，包含以下上游公开来源：",
            "",
            "1. **Global Energy Monitor (GEM)** Global Wind / Solar Power Tracker（CC BY 4.0）",
            "2. **World Resources Institute (WRI)** Global Power Plant Database（CC BY 4.0）",
            "3. **国家能源局及 18 个派出机构** 公开统计表、可再生能源建档立卡与发电类电力业务许可公示",
            "4. **地方发改委/能源局及电网公司** 分布式光伏承载力红黄绿预警与可开放容量公开公告",
            "5. **OpenStreetMap** 贡献者增量数据（仅 `source = osm` 条目受 ODbL 1.0 协议约束）",
            "6. **Nature Communications (2023)** 全国 351 城建筑屋顶面积与年辐照度先验（CC BY 4.0）",
            "",
            "**使用与引用建议**：",
            "- 科研、分析、商业研究使用时请保留来源署名，并遵守对应上游信源的开源协议（特别是 `source=osm` 条目的 ODbL 1.0 署名与相同方式共享要求）。",
            "- 推荐引用格式：`晴川观象 (Qingchuan Meteo). 中国新能源场站与分布式光伏公开数据集 (v"
            + version
            + "). https://meteo.weishenai.cn`",
            "- 本数据集按现状提供，供气象研究、功率预测、电网分析与学术研究参考；正式工程投资或调度决策请以电网及监管部门最新官方文件为准。",
            "",
            "---",
            "",
            "更多能力（单站 14 天四模型风光功率预测、29 省电力现货电价、开放 REST API / `qc-meteo` CLI / Remote MCP）：",
            "👉 https://meteo.weishenai.cn",
            "",
        ]
    )
    return "\n".join(lines)


def _serialize_table(
    rows: list[dict[str, Any]],
    columns: tuple[str, ...],
    fmt: str,
    *,
    table_name: str,
    version: str,
) -> bytes:
    """将标准化记录列表序列化为 CSV(UTF-8 BOM) / GeoJSON / JSON / JSONL 字节流。"""
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(columns), extrasaction="ignore", lineterminator="\r\n")
        writer.writeheader()
        for row in rows:
            out_row: dict[str, Any] = {}
            for col in columns:
                v = row.get(col)
                if isinstance(v, bool):
                    out_row[col] = "true" if v else "false"
                elif v is None:
                    out_row[col] = ""
                else:
                    out_row[col] = v
            writer.writerow(out_row)
        return buf.getvalue().encode("utf-8-sig")

    if fmt == "geojson":
        features: list[dict[str, Any]] = []
        for row in rows:
            lat = row.get("latitude")
            lon = row.get("longitude")
            if lat is None or lon is None:
                continue
            props = {k: row.get(k) for k in columns if k not in {"latitude", "longitude"}}
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [lon, lat],
                    },
                    "properties": props,
                }
            )
        fc = {
            "type": "FeatureCollection",
            "name": table_name,
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
            "metadata": {
                "source": "晴川观象 (https://meteo.weishenai.cn)",
                "version": version,
                "count": len(features),
            },
            "features": features,
        }
        return json.dumps(fc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if fmt == "jsonl":
        buf = io.StringIO()
        for row in rows:
            ordered = {k: row.get(k) for k in columns}
            buf.write(json.dumps(ordered, ensure_ascii=False, separators=(",", ":")))
            buf.write("\n")
        return buf.getvalue().encode("utf-8")

    if fmt == "json":
        payload = {
            "meta": {
                "table": table_name,
                "source": "晴川观象 (https://meteo.weishenai.cn)",
                "version": version,
                "crs": "WGS-84 (EPSG:4326)",
                "count": len(rows),
                "fields": list(columns),
            },
            "records": [{k: row.get(k) for k in columns} for row in rows],
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    raise ValueError(f"不支持的导出格式：{fmt}")


def _build_zip_bytes(
    *,
    dataset: str,
    fmt: str,
    province: str = "",
    station_type: str = "",
) -> tuple[bytes, int, str]:
    """构建包含所选数据文件 + README.md + metadata.json 的完整 ZIP 压缩包。"""
    if dataset not in DATASET_SCOPES:
        raise ValueError(f"不支持的数据集范围：{dataset}")
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"不支持的导出格式：{fmt}")

    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    st_type = station_type.strip().lower()
    if st_type and st_type not in {"wind", "solar"}:
        raise ValueError(f"不支持的电源类型：{station_type}")

    version = _cn_date_str()
    ext = next(f["ext"] for f in _FORMAT_META if f["id"] == fmt)

    tables: list[tuple[str, str, tuple[str, ...], list[dict[str, Any]]]] = []
    if dataset in {"all", "centralized"}:
        tables.append(
            (
                f"centralized_stations.{ext}",
                "全国集中式风电与光伏场站目录",
                CENTRALIZED_COLUMNS,
                _clean_centralized_rows(province=norm_prov, station_type=st_type if dataset == "centralized" else ""),
            )
        )
    if dataset in {"all", "distributed_projects"}:
        tables.append(
            (
                f"distributed_pv_projects.{ext}",
                "独立分布式光伏有名有坐标项目明细",
                DISTRIBUTED_PROJECT_COLUMNS,
                _clean_distributed_project_rows(province=norm_prov),
            )
        )
    if dataset in {"all", "distributed_counties"}:
        tables.append(
            (
                f"distributed_pv_counties.{ext}",
                "全国县级分布式光伏装机与电网承载力台账",
                DISTRIBUTED_COUNTY_COLUMNS,
                _clean_distributed_county_rows(province=norm_prov),
            )
        )
        tables.append(
            (
                f"distributed_pv_provinces.{ext}",
                "全国省级分布式光伏官方统计基线",
                DISTRIBUTED_PROVINCE_COLUMNS,
                _clean_distributed_province_rows(province=norm_prov),
            )
        )

    file_stats: list[dict[str, Any]] = []
    encoded_files: list[tuple[str, bytes]] = []
    total_rows = 0

    for filename, desc, cols, rows in tables:
        raw_bytes = _serialize_table(rows, cols, fmt, table_name=filename.rsplit(".", 1)[0], version=version)
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        file_stats.append(
            {
                "filename": filename,
                "description": desc,
                "rows": len(rows),
                "size_bytes": len(raw_bytes),
                "sha256": sha256,
            }
        )
        encoded_files.append((filename, raw_bytes))
        total_rows += len(rows)

    readme_text = render_readme_markdown(
        dataset=dataset,
        fmt=fmt,
        province=norm_prov,
        station_type=st_type if dataset == "centralized" else "",
        file_stats=file_stats,
    )
    metadata_doc = {
        "name": "qingchuan-china-renewable-stations",
        "source": "晴川观象 (https://meteo.weishenai.cn)",
        "version": version,
        "generated_at": _cn_now_str(),
        "crs": "WGS-84 (EPSG:4326)",
        "dataset": dataset,
        "format": fmt,
        "filters": {
            "province": norm_prov or None,
            "type": (st_type or None) if dataset == "centralized" else None,
        },
        "total_rows": total_rows,
        "files": file_stats,
    }

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("README.md", readme_text.encode("utf-8"))
        zf.writestr("metadata.json", json.dumps(metadata_doc, ensure_ascii=False, indent=2).encode("utf-8"))
        for fname, content in encoded_files:
            zf.writestr(fname, content)

    return zbuf.getvalue(), total_rows, version


def _prune_old_snapshots(exports_dir: Path, keep_fp: str) -> None:
    """清理旧指纹缓存快照，控制磁盘占用。"""
    try:
        for p in exports_dir.glob("snapshot-*.zip"):
            if f"-{keep_fp}." not in p.name:
                p.unlink(missing_ok=True)
        for p in exports_dir.glob("snapshot-*.meta.json"):
            if f"-{keep_fp}." not in p.name:
                p.unlink(missing_ok=True)
    except OSError:
        pass


def build_or_get_download_bundle(
    *,
    dataset: str = "all",
    fmt: str = "csv",
    province: str = "",
    station_type: str = "",
) -> dict[str, Any]:
    """返回可下载的数据包信息：无筛选全量包优先命中磁盘原子快照，有筛选条件则实时打包。"""
    if dataset not in DATASET_SCOPES:
        raise ValueError(f"不支持的数据集范围：{dataset}")
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"不支持的导出格式：{fmt}")

    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    st_type = station_type.strip().lower() if dataset == "centralized" else ""
    if st_type and st_type not in {"wind", "solar"}:
        raise ValueError(f"不支持的电源类型：{station_type}")

    version = _cn_date_str()
    suffix_parts = [dataset, fmt]
    if norm_prov:
        suffix_parts.append(norm_prov)
    if st_type:
        suffix_parts.append(st_type)
    download_filename = f"qingchuan-renewable-stations-{'-'.join(suffix_parts)}-{version}.zip"
    ascii_filename = f"qingchuan-renewable-stations-{dataset}-{fmt}-{version}.zip"

    is_full_unfiltered = not norm_prov and not st_type
    if is_full_unfiltered:
        fp = _dataset_fingerprint()
        exports_dir = _exports_dir()
        exports_dir.mkdir(parents=True, exist_ok=True)
        snap_zip = exports_dir / f"snapshot-{dataset}-{fmt}-{fp}.zip"
        snap_meta = exports_dir / f"snapshot-{dataset}-{fmt}-{fp}.meta.json"
        if snap_zip.exists() and snap_meta.exists():
            try:
                info = json.loads(snap_meta.read_text(encoding="utf-8"))
                return {
                    "path": snap_zip,
                    "bytes": None,
                    "size_bytes": snap_zip.stat().st_size,
                    "row_count": int(info.get("row_count") or 0),
                    "version": str(info.get("version") or version),
                    "filename": download_filename,
                    "ascii_filename": ascii_filename,
                    "cache_hit": True,
                }
            except Exception:
                pass

        raw_zip, total_rows, ver = _build_zip_bytes(dataset=dataset, fmt=fmt)
        tmp_zip = snap_zip.with_suffix(".zip.tmp")
        tmp_meta = snap_meta.with_suffix(".json.tmp")
        try:
            tmp_zip.write_bytes(raw_zip)
            tmp_zip.replace(snap_zip)
            tmp_meta.write_text(
                json.dumps({"row_count": total_rows, "version": ver}, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_meta.replace(snap_meta)
            _prune_old_snapshots(exports_dir, fp)
            return {
                "path": snap_zip,
                "bytes": None,
                "size_bytes": len(raw_zip),
                "row_count": total_rows,
                "version": ver,
                "filename": download_filename,
                "ascii_filename": ascii_filename,
                "cache_hit": False,
            }
        except OSError:
            # 磁盘只读或权限异常时优雅退回内存返回
            return {
                "path": None,
                "bytes": raw_zip,
                "size_bytes": len(raw_zip),
                "row_count": total_rows,
                "version": ver,
                "filename": download_filename,
                "ascii_filename": ascii_filename,
                "cache_hit": False,
            }

    raw_zip, total_rows, ver = _build_zip_bytes(
        dataset=dataset,
        fmt=fmt,
        province=norm_prov,
        station_type=st_type,
    )
    return {
        "path": None,
        "bytes": raw_zip,
        "size_bytes": len(raw_zip),
        "row_count": total_rows,
        "version": ver,
        "filename": download_filename,
        "ascii_filename": ascii_filename,
        "cache_hit": False,
    }
