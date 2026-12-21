"""全国实时气象预警同步与查询引擎（中央气象台主源 + WMO CMA CAP 官方源自动降级兜底）。"""
from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .cities import lookup_city_by_code, nearest_city, search_cities
from .service import OpenApiError

logger = logging.getLogger(__name__)

SHANGHAI_TZ = timezone(timedelta(hours=8))
NMC_LIST_URL = "http://www.nmc.cn/rest/findAlarm?pageNo=1&pageSize=2000&signaltype=&signallevel=&province="
NMC_ORIGIN = "http://www.nmc.cn"
WMO_CAP_RSS_URL = "https://severeweather.wmo.int/v2/cap-alerts/cn-cma-xx/rss.xml"

SYNC_INTERVAL_SECONDS = 300.0
MAX_DETAIL_CACHE = 2000

PROVINCE_BY_PREFIX: dict[str, str] = {
    "11": "北京市",
    "12": "天津市",
    "13": "河北省",
    "14": "山西省",
    "15": "内蒙古自治区",
    "21": "辽宁省",
    "22": "吉林省",
    "23": "黑龙江省",
    "31": "上海市",
    "32": "江苏省",
    "33": "浙江省",
    "34": "安徽省",
    "35": "福建省",
    "36": "江西省",
    "37": "山东省",
    "41": "河南省",
    "42": "湖北省",
    "43": "湖南省",
    "44": "广东省",
    "45": "广西壮族自治区",
    "46": "海南省",
    "50": "重庆市",
    "51": "四川省",
    "52": "贵州省",
    "53": "云南省",
    "54": "西藏自治区",
    "61": "陕西省",
    "62": "甘肃省",
    "63": "青海省",
    "64": "宁夏回族自治区",
    "65": "新疆维吾尔自治区",
    "71": "台湾省",
    "81": "香港特别行政区",
    "82": "澳门特别行政区",
}

MUNICIPALITY_PREFIXES = {"11", "12", "31", "50", "81", "82"}

LEVEL_INFO: dict[str, tuple[str, str, int]] = {
    "红": ("红色", "red", 4),
    "红色": ("红色", "red", 4),
    "red": ("红色", "red", 4),
    "橙": ("橙色", "orange", 3),
    "橙色": ("橙色", "orange", 3),
    "orange": ("橙色", "orange", 3),
    "黄": ("黄色", "yellow", 2),
    "黄色": ("黄色", "yellow", 2),
    "yellow": ("黄色", "yellow", 2),
    "蓝": ("蓝色", "blue", 1),
    "蓝色": ("蓝色", "blue", 1),
    "blue": ("蓝色", "blue", 1),
    "白": ("白色", "white", 0),
    "白色": ("白色", "white", 0),
    "white": ("白色", "white", 0),
}

TITLE_RE = re.compile(
    r"^(?P<issuer>.+?)(?:继续发布|变更发布|更新发布|发布|解除)(?P<type>[^\s，。]+?)(?P<level>红色|橙色|黄色|蓝色|白色)预警(?:信号)?$"
)
EN_LEVEL_RE = re.compile(r"\b(red|orange|yellow|blue)\s+warning\b", re.I)

_STATE: dict[str, Any] = {
    "source": "中央气象台 (nmc.cn)",
    "updated_at": None,
    "fetched_ts": 0.0,
    "last_error": None,
    "items": [],
    "by_adcode": {},
    "by_pref": {},
    "by_prov": {},
    "summary": {"by_level": {"red": 0, "orange": 0, "yellow": 0, "blue": 0}, "top_provinces": [], "top_types": []},
}
_SYNC_LOCK = asyncio.Lock()
_DETAIL_CACHE: dict[str, tuple[str, str]] = {}


def _parse_issue_time(raw: str) -> str:
    s = (raw or "").strip()
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=SHANGHAI_TZ)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            continue
    return s


def _parse_nmc_item(raw: dict[str, Any]) -> dict[str, Any]:
    alert_id = str(raw.get("alertid") or "").strip()
    title = str(raw.get("title") or "").strip()
    rel_url = str(raw.get("url") or "").strip()
    adcode = alert_id[:6] if len(alert_id) >= 6 and alert_id[:6].isdigit() else ""
    prov_prefix = adcode[:2] if adcode else ""
    province = PROVINCE_BY_PREFIX.get(prov_prefix, "")

    issuer = ""
    w_type = "气象灾害"
    level_zh = "蓝色"
    level_en = "blue"
    severity = 1

    m = TITLE_RE.match(title)
    if m:
        issuer = m.group("issuer").strip()
        w_type = m.group("type").strip()
        lv = m.group("level").strip()
        level_zh, level_en, severity = LEVEL_INFO.get(lv, ("蓝色", "blue", 1))
    else:
        for lv_key in ("红色", "橙色", "黄色", "蓝色", "白色"):
            if lv_key in title:
                level_zh, level_en, severity = LEVEL_INFO[lv_key]
                break

    if not province and title:
        for _, pname in PROVINCE_BY_PREFIX.items():
            short = pname.replace("省", "").replace("市", "").replace("自治区", "").replace("壮族", "").replace("回族", "").replace("维吾尔", "").replace("特别行政区", "")
            if title.startswith(short):
                province = pname
                break

    source_url = f"{NMC_ORIGIN}{rel_url}" if rel_url.startswith("/") else rel_url
    return {
        "id": alert_id,
        "adcode": adcode,
        "province": province,
        "issuer": issuer or province or "气象台",
        "title": title,
        "type": w_type,
        "level": level_zh,
        "level_en": level_en,
        "severity": severity,
        "issue_time": _parse_issue_time(str(raw.get("issuetime") or "")),
        "icon_url": str(raw.get("pic") or ""),
        "source_url": source_url,
    }


def _parse_wmo_rss(xml_bytes: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    out: list[dict[str, Any]] = []
    for idx, it in enumerate(root.findall(".//item")):
        title = (it.findtext("title") or "").strip()
        if not title or "lifts " in title.lower():
            continue
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        issue_iso = pub
        try:
            issue_iso = parsedate_to_datetime(pub).astimezone(SHANGHAI_TZ).isoformat(timespec="seconds")
        except Exception:
            pass
        level_zh, level_en, severity = ("蓝色", "blue", 1)
        mlv = EN_LEVEL_RE.search(title)
        if mlv:
            level_zh, level_en, severity = LEVEL_INFO.get(mlv.group(1).lower(), ("蓝色", "blue", 1))
        out.append(
            {
                "id": f"wmo_{idx}_{abs(hash(link or title)) % 10_000_000}",
                "adcode": "",
                "province": "",
                "issuer": "CMA (via WMO CAP)",
                "title": title,
                "type": "气象预警",
                "level": level_zh,
                "level_en": level_en,
                "severity": severity,
                "issue_time": issue_iso,
                "icon_url": "",
                "source_url": link,
            }
        )
    return out


def _rebuild_index(items: list[dict[str, Any]], source: str) -> None:
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    by_adcode: dict[str, list[dict[str, Any]]] = {}
    by_pref: dict[str, list[dict[str, Any]]] = {}
    by_prov: dict[str, list[dict[str, Any]]] = {}
    level_counts = {"red": 0, "orange": 0, "yellow": 0, "blue": 0}
    prov_counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}

    for item in items:
        aid = item["id"]
        if aid in seen:
            continue
        seen.add(aid)
        clean.append(item)

        ad = item.get("adcode") or ""
        if len(ad) == 6:
            by_adcode.setdefault(ad, []).append(item)
            by_pref.setdefault(ad[:4], []).append(item)
            by_prov.setdefault(ad[:2], []).append(item)

        lv = item.get("level_en") or "blue"
        if lv in level_counts:
            level_counts[lv] += 1
        prov = item.get("province") or ""
        if prov:
            prov_counts[prov] = prov_counts.get(prov, 0) + 1
        wt = item.get("type") or ""
        if wt:
            type_counts[wt] = type_counts.get(wt, 0) + 1

    # 按等级降序 + 发布时间降序排列
    clean.sort(key=lambda x: (-x["severity"], x["issue_time"]), reverse=False)
    clean.sort(key=lambda x: (x["severity"], x["issue_time"]), reverse=True)

    top_provinces = [
        {"province": k, "count": v}
        for k, v in sorted(prov_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]
    ]
    top_types = [
        {"type": k, "count": v}
        for k, v in sorted(type_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    ]

    _STATE.update(
        {
            "source": source,
            "updated_at": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
            "fetched_ts": time.monotonic(),
            "last_error": None,
            "items": clean,
            "by_adcode": by_adcode,
            "by_pref": by_pref,
            "by_prov": by_prov,
            "summary": {
                "by_level": level_counts,
                "top_provinces": top_provinces,
                "top_types": top_types,
            },
        }
    )


async def sync_warnings_once(force: bool = False) -> None:
    if not force and _STATE["items"] and (time.monotonic() - _STATE["fetched_ts"]) < SYNC_INTERVAL_SECONDS * 0.8:
        return
    async with _SYNC_LOCK:
        if not force and _STATE["items"] and (time.monotonic() - _STATE["fetched_ts"]) < SYNC_INTERVAL_SECONDS * 0.8:
            return
        headers = {"User-Agent": "Mozilla/5.0 (compatible; QingchuanMeteo/1.0)"}
        async with httpx.AsyncClient(timeout=15.0, headers=headers, follow_redirects=True) as client:
            # 1. 主源：中央气象台全量生效预警（1 次请求拿全量 1000+ 区县级中文预警）
            try:
                resp = await client.get(NMC_LIST_URL)
                resp.raise_for_status()
                payload = resp.json()
                raw_list = ((payload.get("data") or {}).get("page") or {}).get("list") or []
                if isinstance(raw_list, list) and len(raw_list) > 0:
                    parsed = [_parse_nmc_item(r) for r in raw_list if isinstance(r, dict)]
                    _rebuild_index(parsed, "中央气象台 (nmc.cn)")
                    logger.info("Synced %d active China warnings from NMC", len(parsed))
                    return
            except Exception as exc:
                logger.warning("NMC warning sync failed, trying WMO CAP fallback: %s", exc)
                _STATE["last_error"] = f"NMC: {exc}"

            # 2. 兜底源：WMO SWIC 官方 CMA CAP RSS
            try:
                resp = await client.get(WMO_CAP_RSS_URL)
                resp.raise_for_status()
                parsed = _parse_wmo_rss(resp.content)
                if parsed:
                    _rebuild_index(parsed, "WMO SWIC / CMA CAP (official)")
                    logger.info("Synced %d active China warnings from WMO CAP fallback", len(parsed))
                    return
            except Exception as exc:
                logger.warning("WMO CAP fallback sync failed: %s", exc)
                _STATE["last_error"] = f"WMO CAP: {exc}"


async def warnings_sync_loop() -> None:
    """后台每 5 分钟同步一次全国实时气象预警。"""
    await asyncio.sleep(2.0)
    while True:
        try:
            await sync_warnings_once(force=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("warnings_sync_loop error: %s", exc)
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)


def _extract_nmc_detail(html_text: str) -> tuple[str, str]:
    blocks = re.findall(r"<div[^>]*id=['\"]?alarmtext['\"]?[^>]*>(.*?)</div>", html_text, flags=re.S | re.I)
    cleaned: list[str] = []
    for blk in blocks:
        txt = re.sub(r"<br\s*/?>", "\n", blk, flags=re.I)
        txt = re.sub(r"<[^>]+>", "", txt)
        txt = html_lib.unescape(txt)
        lines = [line.strip() for line in txt.splitlines() if line.strip()]
        cleaned.append("\n".join(lines))
    desc = cleaned[0] if len(cleaned) >= 1 else ""
    guide = cleaned[1] if len(cleaned) >= 2 else ""
    if guide.startswith("防御指南："):
        guide = guide[len("防御指南："):].strip()
    return desc, guide


async def _fetch_detail(item: dict[str, Any]) -> tuple[str, str]:
    aid = item["id"]
    if aid in _DETAIL_CACHE:
        return _DETAIL_CACHE[aid]
    url = item.get("source_url") or ""
    if not url or "nmc.cn/publish/alarm/" not in url:
        return ("", "")
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                desc, guide = _extract_nmc_detail(resp.text)
                if len(_DETAIL_CACHE) >= MAX_DETAIL_CACHE:
                    for k in list(_DETAIL_CACHE.keys())[:400]:
                        _DETAIL_CACHE.pop(k, None)
                _DETAIL_CACHE[aid] = (desc, guide)
                return desc, guide
    except Exception:
        pass
    return ("", "")


def match_warnings_for_adcode(adcode: str, include_sub_districts: bool = False) -> list[dict[str, Any]]:
    """
    按 6 位国标 adcode 精准三级匹配：
    - 区县（如 321183 句容市）：本区县预警 + 所属地级市（321100）+ 所属省级（320000）
    - 地级市（如 320100 南京市）：市级本体 + 省级，若 include_sub_districts=True 则附带下属区县
    - 直辖市（如 110000 北京市）：市级本体，若 include_sub_districts=True 则附带下属区
    """
    if not adcode or len(adcode) != 6 or not adcode.isdigit():
        return []
    by_ad = _STATE["by_adcode"]
    by_pref = _STATE["by_pref"]
    by_prov = _STATE["by_prov"]

    prov_prefix = adcode[:2]
    prov_code = f"{prov_prefix}0000"
    pref_code = f"{adcode[:4]}00"

    seen: set[str] = set()
    matched: list[dict[str, Any]] = []

    def _add(rows: list[dict[str, Any]], scope: str) -> None:
        for r in rows:
            if r["id"] not in seen:
                seen.add(r["id"])
                matched.append({**r, "match_scope": scope})

    if adcode.endswith("0000"):
        _add(by_ad.get(adcode, []), "province")
        if include_sub_districts:
            _add(by_prov.get(prov_prefix, []), "district")
    elif adcode.endswith("00"):
        _add(by_ad.get(adcode, []), "city")
        _add(by_ad.get(prov_code, []), "province")
        if include_sub_districts:
            _add(by_pref.get(adcode[:4], []), "district")
    else:
        _add(by_ad.get(adcode, []), "district")
        _add(by_ad.get(pref_code, []), "city")
        _add(by_ad.get(prov_code, []), "province")

    scope_prio = {"district": 3, "city": 2, "province": 1}
    matched.sort(key=lambda x: (x["severity"], scope_prio.get(x["match_scope"], 0), x["issue_time"]), reverse=True)
    return matched


async def get_warnings_for_location(
    *,
    matched_city: dict[str, Any] | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    include_detail: bool = True,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    """供 /api/v1/meteo/weather 联动的轻量预警查询。"""
    if not _STATE["items"]:
        await sync_warnings_once()

    city_obj = matched_city
    if not city_obj and latitude is not None and longitude is not None:
        city_obj = nearest_city(latitude, longitude)
    if not city_obj or not city_obj.get("adcode"):
        return []

    adcode = str(city_obj["adcode"])
    # 对直辖市/地级市同时附上本市预警（若本市本体无预警，可纳入下属区县前几条以便用户看到本地高风险）
    alerts = match_warnings_for_adcode(adcode, include_sub_districts=adcode.endswith("00"))
    top = alerts[:max_items]
    if include_detail and top:
        details = await asyncio.gather(*[_fetch_detail(it) for it in top])
        enriched = []
        for it, (desc, guide) in zip(top, details):
            enriched.append({**it, "description": desc, "defense_guide": guide})
        return enriched
    return top


async def query_warnings(
    *,
    city: str | None = None,
    adcode: str | int | None = None,
    latitude: str | float | int | None = None,
    longitude: str | float | int | None = None,
    province: str | None = None,
    level: str | None = None,
    signal_type: str | None = None,
    include_detail: bool | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """全国实时气象预警主查询函数（支持按城市/adcode/经纬度/省份/等级/灾种筛选）。"""
    if not _STATE["items"]:
        await sync_warnings_once()

    matched_loc: dict[str, Any] | None = None
    candidates: list[dict[str, Any]]

    city_s = str(city).strip() if city is not None else ""
    code_s = str(adcode).strip() if adcode is not None else ""
    lat_s = str(latitude).strip() if latitude is not None else ""
    lon_s = str(longitude).strip() if longitude is not None else ""

    has_loc = bool(city_s or code_s or (lat_s and lon_s))
    if code_s:
        matched_loc = lookup_city_by_code(code_s)
        if not matched_loc and not (len(code_s) == 6 and code_s.isdigit()):
            raise OpenApiError(404, f"未找到行政区划代码 {code_s}")
        target_code = matched_loc["adcode"] if matched_loc else code_s
        candidates = match_warnings_for_adcode(target_code, include_sub_districts=True)
    elif city_s:
        hits = search_cities(city_s, limit=1)
        if not hits:
            raise OpenApiError(404, f"未匹配到城市「{city_s}」，请检查名称或先调用 /api/v1/meteo/cities 搜索")
        matched_loc = hits[0]
        candidates = match_warnings_for_adcode(matched_loc["adcode"], include_sub_districts=True)
    elif lat_s and lon_s:
        try:
            lat_f, lon_f = float(lat_s), float(lon_s)
        except ValueError as exc:
            raise OpenApiError(400, "经纬度格式不正确") from exc
        matched_loc = nearest_city(lat_f, lon_f)
        candidates = match_warnings_for_adcode(matched_loc["adcode"], include_sub_districts=True) if matched_loc else []
    else:
        candidates = list(_STATE["items"])

    # 按省筛选
    prov_s = (province or "").strip()
    if prov_s:
        prov_core = prov_s.replace("省", "").replace("市", "").replace("自治区", "").replace("壮族", "").replace("回族", "").replace("维吾尔", "").replace("特别行政区", "")
        candidates = [
            it for it in candidates
            if prov_core in (it.get("province") or "") or prov_core in (it.get("title") or "")
        ]

    # 按等级筛选
    lv_s = (level or "").strip().lower()
    if lv_s:
        lv_info = LEVEL_INFO.get(lv_s)
        if not lv_info:
            raise OpenApiError(400, "level 参数仅支持：红/橙/黄/蓝 或 red/orange/yellow/blue")
        target_en = lv_info[1]
        candidates = [it for it in candidates if it.get("level_en") == target_en]

    # 按灾种筛选（模糊包含，如 暴雪、大风、结冰、暴雨、寒潮）
    type_s = (signal_type or "").strip()
    if type_s:
        candidates = [
            it for it in candidates
            if type_s in (it.get("type") or "") or type_s in (it.get("title") or "")
        ]

    total_matched = len(candidates)
    out = candidates[: max(1, min(limit, 200))]

    # 查具体城市时默认带详情正文与防御指南（最多并发拉前 5 条，其余秒返）
    want_detail = include_detail if include_detail is not None else has_loc
    if want_detail and out:
        enrich_n = min(len(out), 8)
        details = await asyncio.gather(*[_fetch_detail(it) for it in out[:enrich_n]])
        enriched_out = []
        for idx, it in enumerate(out):
            if idx < enrich_n:
                desc, guide = details[idx]
                enriched_out.append({**it, "description": desc, "defense_guide": guide})
            else:
                enriched_out.append(it)
        out = enriched_out

    return {
        "source": _STATE["source"],
        "updated_at": _STATE["updated_at"],
        "total_active": len(_STATE["items"]),
        "matched": total_matched,
        "location": matched_loc,
        "summary": _STATE["summary"],
        "warnings": out,
    }


def warnings_status() -> dict[str, Any]:
    return {
        "source": _STATE["source"],
        "updated_at": _STATE["updated_at"],
        "total_active": len(_STATE["items"]),
        "last_error": _STATE["last_error"],
        "detail_cache_entries": len(_DETAIL_CACHE),
    }
