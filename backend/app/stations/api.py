"""管理员专用的全自动多源新能源场站同步、LLM 公告解析、审计日志与模型切换 API。"""
from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .. import site_forecast
from ..open_api import store as open_api_store
from ..vpp import auth as vpp_auth
from . import dataset_export, distributed_pv, llm_client, pipeline, store

router = APIRouter(prefix="/api/admin/stations", tags=["admin-stations"])
public_router = APIRouter(tags=["stations-public"])

# 持有后台手动同步任务引用，防止执行期间被 GC 提前回收
_background_tasks: set[asyncio.Task[Any]] = set()


class SyncTriggerPayload(BaseModel):
    source: Literal["all", "nea_jdlk", "wind_tavily", "osm", "nea_license", "nea_backfill", "news_grid", "nea_stats", "distributed_county"] = "all"


@public_router.get("/api/stations/new-feed")
def public_new_stations_feed(
    request: Request,
    days: int = Query(default=30, ge=1, le=180),
    limit: int = Query(default=60, ge=1, le=120),
    type: Optional[str] = Query(default=None, pattern="^(wind|solar)$"),
) -> Response:
    """公开用户端「每日新增场站播报」接口：返回按日分组的自动收录场站与信息来源溯源。"""
    from ..http_cache import precompressed_json_response

    payload = store.list_new_stations_feed(days=days, limit=limit, stype=type)
    summary = payload.get("summary") or {}
    return precompressed_json_response(
        request,
        ("stations_new_feed", store.db_stamp(), summary.get("today"), days, limit, type),
        payload,
        headers={
            "Cache-Control": "public, max-age=60, s-maxage=120, stale-while-revalidate=60",
            "CDN-Cache-Control": "max-age=120, stale-while-revalidate=60",
        },
    )


@public_router.get("/api/stations/dataset/meta")
def public_stations_dataset_meta() -> JSONResponse:
    """公开新能源场站数据集概况接口：返回实时体量统计、可选格式、字段口径与样例预览（免登录可查看）。"""
    payload = dataset_export.get_dataset_metadata()
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=120, s-maxage=300, stale-while-revalidate=60",
            "CDN-Cache-Control": "max-age=300, stale-while-revalidate=60",
        },
    )


@public_router.get("/api/stations/dataset/readme")
def public_stations_dataset_readme(
    dataset: str = Query(default="all", pattern="^(all|centralized|distributed_projects|distributed_counties)$"),
    format: str = Query(default="csv", pattern="^(csv|geojson|json|jsonl)$"),
    province: str = Query(default="", max_length=32),
    type: str = Query(default="", pattern="^(|wind|solar)$"),
    download: bool = Query(default=False),
) -> PlainTextResponse:
    """公开返回与所选数据包完全一致的 README.md 说明文档，支持弹窗内联预览或单独下载。"""
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    md = dataset_export.render_readme_markdown(
        dataset=dataset,
        fmt=format,
        province=norm_prov,
        station_type=type if dataset == "centralized" else "",
    )
    headers = {
        "Cache-Control": "public, max-age=120, s-maxage=300, stale-while-revalidate=60",
    }
    if download:
        headers["Content-Disposition"] = 'attachment; filename="README.md"; filename*=UTF-8\'\'README.md'
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8", headers=headers)


def _require_dataset_download_auth(request: Request, apikey: Optional[str] = None) -> dict[str, Any]:
    """全量数据集下载鉴权：支持网页登录态 Cookie（vpp_session）或个人 API Token（qc_live_）。"""
    try:
        user = vpp_auth.current_user(request)
        return {
            "user_id": int(user["id"]),
            "email": str(user["email"]),
            "is_admin": bool(user.get("is_admin")),
            "auth_via": "cookie",
        }
    except HTTPException:
        pass

    auth_header = request.headers.get("authorization") or ""
    token = (
        auth_header[7:].strip()
        if auth_header.lower().startswith("bearer ")
        else (apikey or request.headers.get("x-api-key") or "").strip()
    )
    if token:
        key_info, err_msg, status, rate_headers = open_api_store.verify_and_consume_token(
            token,
            origin=request.headers.get("origin"),
            referer=request.headers.get("referer"),
        )
        if key_info:
            email = str(key_info.get("email") or "")
            return {
                "user_id": int(key_info["user_id"]),
                "email": email,
                "is_admin": vpp_auth.is_admin_email(email),
                "auth_via": "token",
            }
        raise HTTPException(
            status_code=status,
            detail=err_msg or "API Token 无效，请先登录或检查 Token",
            headers={"Cache-Control": "no-store", **rate_headers},
        )

    raise HTTPException(
        status_code=401,
        detail="请先登录后下载全量新能源场站数据集",
        headers={"Cache-Control": "no-store"},
    )


@public_router.get("/api/stations/dataset/download")
def download_stations_dataset(
    request: Request,
    dataset: str = Query(default="all", pattern="^(all|centralized|distributed_projects|distributed_counties)$"),
    format: str = Query(default="csv", pattern="^(csv|geojson|json|jsonl)$"),
    province: str = Query(default="", max_length=32),
    type: str = Query(default="", pattern="^(|wind|solar)$"),
    apikey: Optional[str] = Query(default=None),
) -> Response:
    """登录用户专属：下载全量（或按条件筛选）新能源场站数据集 ZIP 包（内置所选格式数据 + README.md + metadata.json）。"""
    actor = _require_dataset_download_auth(request, apikey=apikey)
    allowed, used_today, daily_limit = dataset_export.check_user_download_quota(
        actor["user_id"], is_admin=actor["is_admin"]
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"今日全量数据集下载次数已达上限（{used_today}/{daily_limit} 次/天），请明天 00:00 后再试",
            headers={"Cache-Control": "no-store"},
        )

    try:
        bundle = dataset_export.build_or_get_download_bundle(
            dataset=dataset,
            fmt=format,
            province=province,
            station_type=type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    dataset_export.record_download_log(
        user_id=actor["user_id"],
        user_email=actor["email"],
        auth_via=actor["auth_via"],
        dataset=dataset,
        fmt=format,
        province=site_forecast._normalize_province(province) if province.strip() else "",
        station_type=type if dataset == "centralized" else "",
        row_count=int(bundle["row_count"]),
        bytes_sent=int(bundle["size_bytes"]),
        ip=vpp_auth.client_ip(request),
    )

    disp = (
        f'attachment; filename="{bundle["ascii_filename"]}"; '
        f"filename*=UTF-8''{quote(bundle['filename'])}"
    )
    headers = {
        "Cache-Control": "no-store",
        "CDN-Cache-Control": "no-store",
        "Content-Encoding": "identity",
        "Content-Disposition": disp,
        "X-Dataset-Version": str(bundle["version"]),
        "X-Dataset-Rows": str(bundle["row_count"]),
        "X-Dataset-Cache": "HIT" if bundle["cache_hit"] else "MISS",
        "Access-Control-Expose-Headers": "Content-Disposition, X-Dataset-Version, X-Dataset-Rows, X-Dataset-Cache",
    }

    if bundle.get("path") is not None:
        return FileResponse(bundle["path"], media_type="application/zip", headers=headers)
    return Response(content=bundle["bytes"], media_type="application/zip", headers=headers)


@public_router.get("/api/distributed-pv/overview")
def public_distributed_pv_overview() -> JSONResponse:
    """独立分布式光伏 31 省台账接口（国家能源局官方口径 + 2,846 县级聚合，与集中式场站目录严格隔离）。"""
    payload = distributed_pv.get_overview()
    return JSONResponse(
        payload,
        headers={
            "Cache-Control": "public, max-age=300, s-maxage=1800, stale-while-revalidate=600",
            "CDN-Cache-Control": "max-age=1800, stale-while-revalidate=600",
        },
    )


ANONYMOUS_DISTRIBUTED_PROJECTS_MAX_LIMIT = 150


def _guard_public_station_endpoint(request: Request, endpoint: str) -> tuple[dict[str, str], bool]:
    """对分布式光伏省/县/项目明细接口执行 IP 与匿名脚本双维度防遍历限流，引导批量需求走登录数据集下载。"""
    authenticated = False
    is_admin = False
    client_key = f"ip:{vpp_auth.client_ip(request)}"
    try:
        user = vpp_auth.current_user(request)
        authenticated = True
        is_admin = bool(user.get("is_admin"))
        client_key = f"user:{user['id']}"
    except HTTPException:
        auth_header = request.headers.get("authorization") or ""
        token = (
            auth_header[7:].strip()
            if auth_header.lower().startswith("bearer ")
            else (request.headers.get("x-api-key") or request.query_params.get("apikey") or "").strip()
        )
        if token:
            actor = open_api_store.identify_token_actor(token)
            if actor:
                authenticated = True
                is_admin = bool(actor.get("is_admin"))
                client_key = f"tok:{actor['user_id']}"

    ok, err_msg, rate_headers = open_api_store.check_public_endpoint_rate_limit(
        client_key,
        endpoint,
        authenticated=authenticated,
        is_admin=is_admin,
        user_agent=request.headers.get("user-agent") or "",
    )
    if not ok:
        raise HTTPException(status_code=429, detail=err_msg, headers=rate_headers)
    return rate_headers, authenticated


@public_router.get("/api/distributed-pv/counties")
def public_distributed_pv_counties(
    request: Request,
    province: str = Query(default="", max_length=32),
    city: str = Query(default="", max_length=32),
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=0, ge=0, le=3000),
) -> JSONResponse:
    """独立分布式光伏省→市→县三级下钻接口（含各县 WGS-84 中心坐标与 24h 实时预测出力，不混入集中式场站）。"""
    rate_headers, _ = _guard_public_station_endpoint(request, "distributed-pv-counties")
    county_fc = site_forecast.cached_county_forecasts(24)
    payload = distributed_pv.get_counties(
        province=province,
        city=city,
        search=q,
        limit=limit,
        county_forecast_map=county_fc,
    )
    return JSONResponse(
        payload,
        headers={
            **rate_headers,
            "Cache-Control": "public, max-age=120, s-maxage=600, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=600, stale-while-revalidate=300",
        },
    )


@public_router.get("/api/distributed-pv/projects")
def public_distributed_pv_projects(
    request: Request,
    province: str = Query(default="", max_length=32),
    adcode: str = Query(default="", max_length=12),
    city: str = Query(default="", max_length=32),
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=80, ge=1, le=300),
) -> JSONResponse:
    """独立分布式光伏有名有坐标工商业/屋顶项目明细接口（严格与集中式场站隔离，供省/县下钻展示）。"""
    rate_headers, authenticated = _guard_public_station_endpoint(request, "distributed-pv-projects")
    if not authenticated and limit > ANONYMOUS_DISTRIBUTED_PROJECTS_MAX_LIMIT:
        msg = (
            f"匿名查询分布式光伏项目明细单次上限为 {ANONYMOUS_DISTRIBUTED_PROJECTS_MAX_LIMIT} 条；"
            "如需批量获取全量独立分布式光伏项目明细，请免费登录后通过「场站数据集下载」(/api/stations/dataset/download) 一键导出 CSV/GeoJSON"
        )
        return JSONResponse({"error": True, "reason": msg, "detail": msg}, status_code=403, headers=rate_headers)
    payload = distributed_pv.get_projects(
        province=province,
        adcode=adcode,
        city=city,
        search=q,
        limit=limit,
    )
    return JSONResponse(
        payload,
        headers={
            **rate_headers,
            "Cache-Control": "public, max-age=120, s-maxage=600, stale-while-revalidate=300",
            "CDN-Cache-Control": "max-age=600, stale-while-revalidate=300",
        },
    )


class CountyCsvImportPayload(BaseModel):
    csv_text: str = Field(..., min_length=5, max_length=500000)
    period: str = Field(default="", max_length=20)
    source_title: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=500)


class ManualIngestPayload(BaseModel):
    title: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=40000)
    url: str = Field(default="", max_length=1000)


class ModelSwitchPayload(BaseModel):
    # 留空表示恢复使用环境变量 NEWS_LLM_MODEL 默认值
    model: str = Field(default="", max_length=120)


@router.get("/sync-overview")
def admin_stations_overview(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    return pipeline.sync_overview()


@router.get("/dataset-downloads")
def admin_dataset_downloads(
    response: Response,
    days: int = Query(default=14, ge=1, le=90),
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=5000),
    page_size: int = Query(default=20, ge=1, le=100),
    limit: Optional[int] = Query(default=None, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员运营看板：返回新能源场站数据集累计/今日/近 N 天下载人数、次数、分布与分页明细流水。"""
    vpp_auth.private(response)
    return dataset_export.get_download_stats(days=days, limit=limit, q=q, page=page, page_size=page_size)


@router.get("/dataset-downloads/logs")
def admin_dataset_download_logs(
    response: Response,
    q: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1, le=5000),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """轻量分页检索新能源场站数据集下载明细流水。"""
    vpp_auth.private(response)
    return dataset_export.list_download_logs(q=q, page=page, page_size=page_size)


@router.get("/catalog")
def admin_stations_catalog(
    response: Response,
    q: str = Query(default="", max_length=80),
    type: str = Query(default="", pattern="^(|wind|solar)$"),
    province: str = Query(default="", max_length=32),
    source: str = Query(default="", max_length=40),
    min_mw: Optional[float] = Query(default=None, ge=0),
    max_mw: Optional[float] = Query(default=None, ge=0),
    sort: str = Query(default="capacity_desc", pattern="^(capacity_desc|capacity_asc|updated_desc|name_asc)$"),
    page: int = Query(default=1, ge=1, le=2000),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """后台集中式风电/光伏全量场站目录检索与分页（基座 + 增量热合并）。"""
    vpp_auth.private(response)
    all_rows = site_forecast._all_stations()
    all_provinces = sorted({str(r.get("province") or "") for r in all_rows if r.get("province")})
    all_sources = sorted({str(r.get("source") or "gem") for r in all_rows if r.get("source") or True})

    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    kw = q.strip().lower()
    src_f = source.strip().lower()

    filtered: list[dict[str, Any]] = []
    for row in all_rows:
        if type and row.get("type") != type:
            continue
        if norm_prov and row.get("province") != norm_prov:
            continue
        row_src = str(row.get("source") or "gem").strip().lower()
        if src_f == "synced":
            if row_src in {"gem", "wri", "catalog", ""}:
                continue
        elif src_f and row_src != src_f:
            continue
        cap_mw = float(row.get("capacity_kw") or 0.0) / 1000.0
        if min_mw is not None and cap_mw < min_mw:
            continue
        if max_mw is not None and cap_mw > max_mw:
            continue
        if kw:
            hay = " ".join(
                str(row.get(k) or "")
                for k in ("id", "name", "short_name", "province", "city", "district", "owner_name", "source_title")
            ).lower()
            if kw not in hay:
                continue
        filtered.append(row)

    if sort == "capacity_asc":
        filtered.sort(key=lambda r: (float(r.get("capacity_kw") or 0.0), str(r.get("name") or "")))
    elif sort == "updated_desc":
        filtered.sort(key=lambda r: (str(r.get("updated_at") or ""), float(r.get("capacity_kw") or 0.0)), reverse=True)
    elif sort == "name_asc":
        filtered.sort(key=lambda r: (str(r.get("name") or ""), str(r.get("id") or "")))
    else:
        filtered.sort(key=lambda r: (-float(r.get("capacity_kw") or 0.0), str(r.get("name") or "")))

    total = len(filtered)
    total_mw = round(sum(float(r.get("capacity_kw") or 0.0) for r in filtered) / 1000.0, 2)
    wind_cnt = sum(1 for r in filtered if r.get("type") == "wind")
    solar_cnt = sum(1 for r in filtered if r.get("type") == "solar")
    synced_cnt = sum(1 for r in filtered if str(r.get("source") or "gem").lower() not in {"gem", "wri", "catalog", ""})

    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * page_size
    sliced = filtered[start : start + page_size]

    items = [
        {
            "id": str(r.get("id") or ""),
            "name": str(r.get("name") or ""),
            "short_name": str(r.get("short_name") or ""),
            "type": str(r.get("type") or "wind"),
            "capacity_mw": round(float(r.get("capacity_kw") or 0.0) / 1000.0, 2),
            "capacity_kw": float(r.get("capacity_kw") or 0.0),
            "latitude": float(r["latitude"]) if r.get("latitude") is not None else None,
            "longitude": float(r["longitude"]) if r.get("longitude") is not None else None,
            "province": str(r.get("province") or ""),
            "city": str(r.get("city") or ""),
            "district": str(r.get("district") or ""),
            "owner_name": str(r.get("owner_name") or ""),
            "status": str(r.get("status") or "operating"),
            "source": str(r.get("source") or "gem"),
            "source_url": str(r.get("source_url") or ""),
            "source_title": str(r.get("source_title") or ""),
            "coord_precision": str(r.get("coord_precision") or ("exact_plant" if str(r.get("source") or "gem") == "gem" else "unknown")),
            "updated_at": str(r.get("updated_at") or ""),
        }
        for r in sliced
    ]
    return {
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "summary": {
            "total_mw": total_mw,
            "total_gw": round(total_mw / 1000.0, 2),
            "wind_count": wind_cnt,
            "solar_count": solar_cnt,
            "synced_count": synced_cnt,
        },
        "provinces": all_provinces,
        "sources": all_sources,
        "items": items,
    }


@router.get("/distributed-projects")
def admin_distributed_pv_projects(
    response: Response,
    q: str = Query(default="", max_length=80),
    province: str = Query(default="", max_length=32),
    adcode: str = Query(default="", max_length=12),
    category: str = Query(default="", pattern="^(|rooftop|industrial_park|commercial|household_cluster)$"),
    source: str = Query(default="", max_length=40),
    sort: str = Query(default="capacity_desc", pattern="^(capacity_desc|capacity_asc|updated_desc|name_asc)$"),
    page: int = Query(default=1, ge=1, le=2000),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """后台独立分布式光伏有名有坐标场站全量检索与分页。"""
    vpp_auth.private(response)
    distributed_pv.ensure_projects_seeded()
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    res = store.query_distributed_pv_projects(
        province=norm_prov,
        adcode=adcode,
        category=category,
        source=source,
        search=q,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    items = [
        {
            "id": str(r["id"]),
            "name": str(r["name"]),
            "capacity_mw": round(float(r.get("capacity_kw") or 0.0) / 1000.0, 2),
            "capacity_kw": float(r.get("capacity_kw") or 0.0),
            "latitude": float(r["latitude"]),
            "longitude": float(r["longitude"]),
            "adcode": str(r.get("adcode") or ""),
            "province": str(r.get("province") or ""),
            "city": str(r.get("city") or ""),
            "county": str(r.get("county") or ""),
            "category": str(r.get("category") or "commercial"),
            "coord_precision": str(r.get("coord_precision") or "exact_plant"),
            "owner_name": str(r.get("owner_name") or ""),
            "source": str(r.get("source") or "gem_distributed"),
            "source_url": str(r.get("source_url") or ""),
            "source_title": str(r.get("source_title") or ""),
            "updated_at": str(r.get("updated_at") or ""),
        }
        for r in res["items"]
    ]
    return {**res, "items": items}


@router.get("/distributed-counties")
def admin_distributed_pv_counties(
    response: Response,
    q: str = Query(default="", max_length=80),
    province: str = Query(default="", max_length=32),
    data_source: str = Query(default="", pattern="^(|official_measured|grid_warning_calibrated|nea_provincial_downscaled)$"),
    grid_warning: str = Query(default="", pattern="^(|red|yellow|green|any)$"),
    pilot_only: bool = Query(default=False),
    has_named: bool = Query(default=False),
    sort: str = Query(default="distributed_desc", pattern="^(distributed_desc|named_desc|open_desc|open_asc|county_asc)$"),
    page: int = Query(default=1, ge=1, le=500),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """后台全国 2,846 县独立分布式光伏装机分配、承载力预警与残差全量检索与分页。"""
    vpp_auth.private(response)
    norm_prov = site_forecast._normalize_province(province) if province.strip() else ""
    all_counties = distributed_pv.build_county_ledger(norm_prov)
    all_provinces = sorted({c["province"] for c in distributed_pv.load_county_catalog()})

    kw = q.strip().lower()
    filtered: list[dict[str, Any]] = []
    for c in all_counties:
        if data_source and c.get("data_source") != data_source:
            continue
        if grid_warning == "any":
            if not c.get("grid_warning"):
                continue
        elif grid_warning and c.get("grid_warning") != grid_warning:
            continue
        if pilot_only and not c.get("is_pilot"):
            continue
        if has_named and int(c.get("named_project_count") or 0) <= 0:
            continue
        if kw:
            hay = f"{c['province']} {c['city']} {c['county']} {c['adcode']} {c.get('source_title') or ''}".lower()
            if kw not in hay:
                continue
        filtered.append(c)

    if sort == "named_desc":
        filtered.sort(key=lambda x: (-float(x.get("named_project_mw") or 0.0), -float(x["distributed_mw"])))
    elif sort == "open_desc":
        filtered.sort(key=lambda x: (x.get("open_capacity_mw") is None, -(float(x["open_capacity_mw"]) if x.get("open_capacity_mw") is not None else -1.0)))
    elif sort == "open_asc":
        filtered.sort(key=lambda x: (x.get("open_capacity_mw") is None, float(x["open_capacity_mw"]) if x.get("open_capacity_mw") is not None else 1e12))
    elif sort == "county_asc":
        filtered.sort(key=lambda x: (x["province"], x["city"], x["county"]))
    else:
        filtered.sort(key=lambda x: (-float(x["distributed_mw"]), x["adcode"]))

    total = len(filtered)
    total_mw = round(sum(float(x["distributed_mw"]) for x in filtered), 2)
    house_mw = round(sum(float(x["household_mw"]) for x in filtered), 2)
    comm_mw = round(sum(float(x["commercial_mw"]) for x in filtered), 2)
    meas_cnt = sum(1 for x in filtered if x["data_source"] == "official_measured")
    cal_cnt = sum(1 for x in filtered if x["data_source"] == "grid_warning_calibrated")
    named_cnt = sum(int(x.get("named_project_count") or 0) for x in filtered)
    named_mw = round(sum(float(x.get("named_project_mw") or 0.0) for x in filtered), 2)

    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * page_size
    sliced = filtered[start : start + page_size]

    return {
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "summary": {
            "total_mw": total_mw,
            "total_gw": round(total_mw / 1000.0, 2),
            "household_mw": house_mw,
            "commercial_mw": comm_mw,
            "measured_count": meas_cnt,
            "calibrated_count": cal_cnt,
            "downscaled_count": total - meas_cnt - cal_cnt,
            "named_project_count": named_cnt,
            "named_project_mw": named_mw,
        },
        "provinces": all_provinces,
        "items": sliced,
    }


@router.get("/candidates")
def admin_stations_audit_records(
    response: Response,
    status: str = Query("all", pattern="^(all|auto_merged|excluded|approved|rejected|pending)$"),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(20, ge=1, le=100),
    limit: Optional[int] = Query(None, ge=1, le=200),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    effective_size = limit if limit is not None else page_size
    res = store.list_candidates_paginated(review_status=status, page=page, page_size=effective_size)
    return {
        "status": status,
        "count": len(res["items"]),
        "total": res["total"],
        "page": res["page"],
        "page_size": res["page_size"],
        "total_pages": res["total_pages"],
        "items": res["items"],
    }


@router.get("/logs")
def admin_stations_sync_logs(
    response: Response,
    limit: int = Query(120, ge=10, le=300),
    run_id: Optional[int] = Query(default=None, ge=0),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    items = store.list_sync_logs(limit=limit, run_id=run_id)
    return {
        "sync_running": pipeline._sync_lock.locked(),
        "count": len(items),
        "items": items,
    }


@router.get("/models")
async def admin_stations_models(
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    cfg = llm_client.get_llm_config()
    try:
        models = await llm_client.list_available_models()
    except (llm_client.LlmNotConfiguredError, httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    luna_models = [m for m in models if "luna" in m.lower()]
    return {
        "current": cfg["model"],
        "env_default": cfg.get("env_default_model", ""),
        "luna_models": luna_models,
        "models": models,
    }


@router.post("/model")
def admin_stations_set_model(
    payload: ModelSwitchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    model_name = payload.model.strip()
    store.set_setting("llm_model_override", model_name)
    cfg = llm_client.get_llm_config()
    return {
        "ok": True,
        "model": cfg["model"],
        "env_default": cfg.get("env_default_model", ""),
        "overridden": bool(model_name),
    }


class QuotaUpdatePayload(BaseModel):
    daily_calls_limit: int = Field(ge=10, le=500_000)
    daily_tokens_limit: int = Field(ge=50000, le=5_000_000_000)


@router.post("/model/test")
async def admin_stations_test_model(
    payload: ModelSwitchPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        return await llm_client.test_model(payload.model)
    except llm_client.LlmNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/quota")
def admin_stations_set_quota(
    payload: QuotaUpdatePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    store.set_setting("llm_daily_calls_limit", str(payload.daily_calls_limit))
    store.set_setting("llm_daily_tokens_limit", str(payload.daily_tokens_limit))
    cfg = llm_client.get_llm_config()
    return {
        "ok": True,
        "daily_calls_limit": cfg["daily_calls_limit"],
        "daily_tokens_limit": cfg["daily_tokens_limit"],
    }


@router.post("/sync")
async def admin_stations_trigger_sync(
    payload: SyncTriggerPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    if pipeline._sync_lock.locked():
        return {
            "ok": False,
            "started": False,
            "sync_running": True,
            "source": payload.source,
            "message": "已有场站同步任务正在运行，请稍后刷新查看",
        }
    task = asyncio.create_task(pipeline.run_sync(payload.source, trigger_mode="manual"))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    await asyncio.sleep(0)
    return {
        "ok": True,
        "started": True,
        "sync_running": pipeline._sync_lock.locked(),
        "source": payload.source,
        "message": f"已启动 {payload.source} 全自动场站同步任务，合格项自动入库、不合格项自动排除并留痕",
    }


@router.post("/ingest")
async def admin_stations_manual_ingest(
    payload: ManualIngestPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    vpp_auth.private(response)
    try:
        return await pipeline.ingest_manual_document(
            title=payload.title,
            text=payload.text,
            url=payload.url,
            auto_approve=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (llm_client.LlmNotConfiguredError, llm_client.LlmQuotaExceededError, httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/distributed-pv/import-counties")
def admin_import_distributed_pv_counties(
    payload: CountyCsvImportPayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """批量导入县级分布式光伏实测容量与红/黄/绿承载力预警 CSV（自动匹配 6 位区划码并锁定为实测口径）。"""
    vpp_auth.private(response)
    return distributed_pv.import_county_overrides_csv(
        payload.csv_text,
        period=payload.period,
        source_title=payload.source_title,
        source_url=payload.source_url,
    )


@router.delete("/distributed-pv/counties/{adcode}")
def admin_delete_distributed_pv_county_override(
    adcode: str,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """移除单县实测覆盖记录，恢复为省级官方口径双通道降尺度。"""
    vpp_auth.private(response)
    deleted = store.delete_distributed_pv_county_override(adcode)
    if deleted:
        site_forecast.reload_station_catalog()
    return {"ok": deleted, "adcode": adcode}

