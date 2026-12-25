"""多源场站融合清洗、空间/名称实体消歧、置信度分级入库与每日自动调度。"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any

from .. import site_forecast
from . import dedup, distributed_pv, geocode, llm_client, sources, store, tavily_pool

SHANGHAI_TZ = timezone(timedelta(hours=8))

# 来源可信度优先级（数值越高越优先覆盖名称与容量）
SOURCE_PRIORITY: dict[str, int] = {
    "custom": 100,
    "nea_jdlk": 95,
    "nea_license": 90,
    "nea_backfill": 90,
    "news_grid": 86,
    "manual_llm": 85,
    "wind_tavily": 84,
    "gem": 80,
    "osm": 70,
    "wri": 50,
}

_NOISE_TOKENS = re.compile(
    r"(有限公司|有限责任公司|新能源|能源开发|风力发电|光伏发电|发电项目|风电场|光伏电站|光伏项目|风电项目|一期|二期|三期|\d+(?:\.\d+)?\s*(?:MW|GW|kW|兆瓦|万千瓦)|[（）()·\s\-—])",
    re.IGNORECASE,
)

_sync_lock = asyncio.Lock()


def _name_core(name: str) -> str:
    return _NOISE_TOKENS.sub("", name or "").lower()


def _name_similarity(a: str, b: str) -> float:
    ca, cb = _name_core(a), _name_core(b)
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 0.96 if len(ca) >= 4 else 0.75
    shorter, longer = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    if len(shorter) >= 4 and shorter in longer:
        ratio = len(shorter) / len(longer)
        if ratio >= 0.6:
            return round(0.84 + 0.12 * ratio, 2)
        return round(0.55 + 0.3 * ratio, 2)
    sa, sb = set(ca), set(cb)
    inter = len(sa & sb)
    union = len(sa | sb)
    return round(inter / union, 2) if union else 0.0


class _SpatialIndex:
    """对 1.78 万存量场站建立 1°×1° 网格索引，单次邻近检索耗时 < 0.2ms。"""

    def __init__(self, stations: list[dict[str, Any]]) -> None:
        self.grid: dict[tuple[str, int, int], list[dict[str, Any]]] = {}
        self.by_province_type: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.by_id: dict[str, dict[str, Any]] = {}
        for st in stations:
            sid = str(st.get("id") or "")
            if sid:
                self.by_id[sid] = st
            stype = st.get("type")
            if stype not in {"wind", "solar"}:
                continue
            lat = st.get("latitude")
            lon = st.get("longitude")
            if lat is not None and lon is not None:
                key = (stype, int(float(lat)), int(float(lon)))
                self.grid.setdefault(key, []).append(st)
            prov = site_forecast._normalize_province(st.get("province"))
            if prov:
                self.by_province_type.setdefault((prov, stype), []).append(st)

    def add(self, st: dict[str, Any]) -> None:
        sid = str(st.get("id") or "")
        if sid:
            self.by_id[sid] = st
        stype = st.get("type")
        if stype not in {"wind", "solar"}:
            return
        lat = st.get("latitude")
        lon = st.get("longitude")
        if lat is not None and lon is not None:
            self.grid.setdefault((stype, int(float(lat)), int(float(lon))), []).append(st)
        prov = site_forecast._normalize_province(st.get("province"))
        if prov:
            self.by_province_type.setdefault((prov, stype), []).append(st)

    def find_nearby(
        self,
        stype: str,
        lat: float | None,
        lon: float | None,
        province: str,
        name: str,
        radius_km: float = 3.5,
    ) -> list[dict[str, Any]]:
        matches: dict[str, dict[str, Any]] = {}
        if lat is not None and lon is not None:
            ilat, ilon = int(lat), int(lon)
            for dlat in (-1, 0, 1):
                for dlon in (-1, 0, 1):
                    for st in self.grid.get((stype, ilat + dlat, ilon + dlon), ()):
                        dist = geocode.haversine_km(lon, lat, float(st["longitude"]), float(st["latitude"]))
                        if dist <= radius_km:
                            matches[st["id"]] = {**st, "distance_km": round(dist, 2), "name_sim": round(_name_similarity(name, st["name"]), 2)}

        norm_prov = site_forecast._normalize_province(province)
        if norm_prov and name:
            name_tags = dedup.extract_quoted_project_tags(name)
            for st in self.by_province_type.get((norm_prov, stype), ()):
                sim = _name_similarity(name, st["name"])
                shared_tag = bool(name_tags and (name_tags & dedup.extract_quoted_project_tags(str(st.get("name") or ""))))
                if sim >= 0.68 or shared_tag:
                    dist = (
                        round(geocode.haversine_km(lon, lat, float(st["longitude"]), float(st["latitude"])), 2)
                        if lat is not None and lon is not None
                        else None
                    )
                    eff_sim = round(max(sim, 0.85) if shared_tag else sim, 2)
                    if st["id"] not in matches:
                        matches[st["id"]] = {**st, "distance_km": dist, "name_sim": eff_sim, "shared_tag": shared_tag}
                    elif shared_tag:
                        matches[st["id"]]["shared_tag"] = True
                        matches[st["id"]]["name_sim"] = max(matches[st["id"]]["name_sim"], eff_sim)

        ordered = sorted(
            matches.values(),
            key=lambda m: (
                0 if m.get("shared_tag") else 1,
                m["distance_km"] if m["distance_km"] is not None else 999.0,
                -m["name_sim"],
            ),
        )
        return ordered[:5]


def _make_station_id(source: str, source_id: str, name: str, province: str) -> str:
    if source_id:
        clean = re.sub(r"[^a-zA-Z0-9:_-]", "", source_id)[:48]
        if clean:
            return f"{source}:{clean}"
    digest = hashlib.sha1(f"{source}|{province}|{name}".encode("utf-8")).hexdigest()[:12]
    return f"{source}:{digest}"


def _score_confidence(
    source: str,
    project_status: str,
    capacity_kw: float | None,
    coord_precision: str,
) -> float:
    base = (
        0.78
        if source == "nea_jdlk"
        else (0.72 if source in {"nea_license", "nea_backfill", "news_grid", "wind_tavily", "manual_llm"} else (0.68 if source == "osm" else 0.55))
    )
    if project_status == "operating":
        base += 0.1
    else:
        base -= 0.25
    if capacity_kw is not None and capacity_kw >= dedup.MIN_CAPACITY_KW:
        base += 0.1
    else:
        base -= 0.22
    if coord_precision in {"exact_plant", "baidu_poi", "baidu_town"}:
        base += 0.08
    elif coord_precision == "county_adcode":
        base -= 0.04
    elif coord_precision == "baidu_county":
        base -= 0.1
    else:
        base -= 0.25
    return round(max(0.1, min(0.99, base)), 2)


QUALIFIED_PRECISIONS = {"exact_plant", "manual_verified", "baidu_poi", "baidu_town", "baidu_county", "county_adcode"}

_BATCH_AGGREGATE_RE = re.compile(
    r"(?:(?:省|自治区|全国|全区)第?[一二三四五首]批.{0,18}(?:万千瓦|GW|MW|风电|光伏)|"
    r"第?[一二三四五首]批.{0,12}(?:大型风电光伏基地|沙戈荒基地|夜间高原风电|新能源基地)项目$)"
)
_REPOWERING_RE = re.compile(r"(?:以大代小|等容技改|老旧风机改造|技改增容)")


def is_batch_or_provincial_aggregate(name: str, cap_kw: float | None, *, source: str = "") -> tuple[bool, str]:
    """识别省级批次汇总、风光混装大基地总包、以大代小等容技改及新闻泛称标题，防与下属具体单场站重复计容。"""
    s = (name or "").strip()
    if not s or cap_kw is None:
        return False, ""
    mw = float(cap_kw) / 1000.0
    if mw >= 800.0 and _BATCH_AGGREGATE_RE.search(s):
        return True, f"识别为省级/大基地批次汇总占位项（{mw:.0f} MW），防与具体子场站重复计容"
    if source in {"wind_tavily", "news_grid"}:
        if _REPOWERING_RE.search(s):
            return True, f"识别为老旧风电「以大代小/等容技改」项目（{mw:.0f} MW，库内已有原场站装机，防重复计容）"
        has_wind_word = any(k in s for k in ("风电", "风力", "风场"))
        has_solar_word = any(k in s for k in ("光伏", "太阳能"))
        if mw >= 800.0 and ("新能源项目" in s or ("基地" in s and "新能源" in s)) and not has_wind_word and not has_solar_word:
            return True, f"识别为风光混装大基地总包「{s}」（{mw:.0f} MW，未拆分纯风电/纯光伏口径）"
        if mw >= 300.0 and ("风电光伏" in s or "风光" in s) and not any(k in s for k in ("风电部分", "光伏部分", "标段", "风电场")):
            if (
                any(k in s for k in ("首批", "第一批", "第二批", "基地"))
                or ("风电光伏一体化" in s and "风电" not in s.replace("风电光伏", ""))
            ):
                return True, f"识别为风光一体化混装总容量「{s}」（{mw:.0f} MW，含光伏混计）"
        if "全国单体最大" in s or "单体最大" in s:
            return True, f"识别为新闻泛称标题「{s}」（非规范场站名，易与真实站名重复）"
        if "漂浮式" in s and mw <= 30.0:
            return True, f"识别为海上漂浮式试验平台「{s}」（{mw:.1f} MW，非规模化并网风电场）"
    return False, ""


def _evaluate_qualification(
    *,
    name: str = "",
    evidence: str = "",
    source_title: str = "",
    source: str = "",
    dedup_action: str,
    dedup_reason: str,
    project_status: str,
    stype: str,
    cap_kw: float | None,
    lat: float | None,
    lon: float | None,
    province: str,
    precision: str,
) -> tuple[bool, str]:
    """全自动入库质检门禁：真实站名 + 非传统火/水/核/储能 + 在运 + 明确装机容量(>=5MW) + 非分布式屋顶光伏(<=50MW) + 中国境内区县级以上坐标 + 非重复才入库。"""
    if dedup_action == "duplicate":
        return False, dedup_reason or "与库内既有场站重合，自动排除"
    if dedup.is_synthetic_or_unnamed(name):
        return False, "缺少真实场站名称（禁止仅 OSM 编号或空泛占位名），自动排除"
    is_batch, batch_reason = is_batch_or_provincial_aggregate(name, cap_kw, source=source)
    if is_batch:
        return False, f"{batch_reason}，自动排除"
    is_non_ren, non_ren_reason = dedup.is_non_renewable_station(name, evidence)
    if is_non_ren:
        return False, f"{non_ren_reason}，非风电/光伏场站自动排除"
    if stype not in {"wind", "solar"}:
        return False, f"非风电/光伏场站类型（{stype}），自动排除"
    if project_status != "operating":
        return False, f"项目状态为「{project_status}」（非在运/已并网），自动排除"
    if cap_kw is None:
        return False, "缺少有效装机容量（需 ≥ 5 MW），自动排除"
    if float(cap_kw) < dedup.MIN_CAPACITY_KW:
        return False, f"装机容量仅 {float(cap_kw) / 1000.0:.2f} MW（低于 5 MW 集中式入库门槛），自动排除"
    is_dist_roof, dist_reason = dedup.is_distributed_rooftop_pv(
        name,
        stype,
        cap_kw,
        title=source_title,
        source=source,
    )
    if is_dist_roof:
        return False, f"{dist_reason}，自动排除"
    if lat is None or lon is None or not geocode.is_in_china_bbox(float(lon), float(lat)):
        return False, "无法定位中国境内合法经纬度坐标，自动排除"
    if not province:
        return False, "坐标未落入中国省级行政区边界内，自动排除"
    if precision not in QUALIFIED_PRECISIONS:
        return False, f"地理定位精度不足（{precision}，需达到区县级及以上），自动排除"
    return True, ""


async def _process_candidate_record(
    raw: dict[str, Any],
    index: _SpatialIndex,
    *,
    allow_auto_merge: bool = True,
    use_llm_disambig: bool = True,
) -> tuple[str, dict[str, Any]]:
    """对单条提取记录执行：省份归一化 → 百度地理编码 → 空间/名称消歧 → 全自动质检入库或自动排除留痕。"""
    province = site_forecast._normalize_province(raw.get("province"))
    city = str(raw.get("city") or "").strip()
    district = str(raw.get("district") or "").strip()
    location_hint = str(raw.get("location_hint") or "").strip()
    name = str(raw.get("name") or "").strip()
    stype = raw["type"]
    cap_kw = raw.get("capacity_kw")
    if cap_kw is None and raw.get("capacity_mw") is not None:
        cap_kw = round(float(raw["capacity_mw"]) * 1000.0, 1)

    lat = raw.get("latitude")
    lon = raw.get("longitude")
    precision = str(raw.get("coord_precision") or "unknown")

    if lat is None or lon is None:
        geo_res = await geocode.geocode_station(
            name=name,
            province=province,
            city=city,
            district=district,
            location_hint=location_hint,
            owner_name=str(raw.get("owner_name") or ""),
        )
        lat = geo_res.get("latitude")
        lon = geo_res.get("longitude")
        precision = str(geo_res.get("precision") or "none")
        if not province and geo_res.get("province"):
            province = site_forecast._normalize_province(geo_res["province"])
        if not city and geo_res.get("city"):
            city = str(geo_res["city"]).strip()
        if not district and geo_res.get("district"):
            district = str(geo_res["district"]).strip()
        # 百度未命中或仅命中地市级（偏远山区/沙戈荒/海上风电常见）时，按国标 2,846 县名精确匹配或海风地市驻地保底落位
        if lat is None or lon is None or precision not in QUALIFIED_PRECISIONS:
            cmeta = None
            if district or location_hint:
                cmeta = distributed_pv.resolve_county_adcode(
                    province=province,
                    city=city,
                    county_name=district or location_hint,
                )
            if cmeta is None:
                is_offshore = any(k in f"{name} {location_hint}" for k in ("海上风电", "海上风场", "海风"))
                cmeta = distributed_pv.find_county_in_text(
                    f"{district} {location_hint} {name}",
                    province=province,
                    city=city,
                    allow_city_seat=bool(is_offshore or (stype == "wind" and (city or precision == "baidu_city"))),
                )
            if cmeta is not None:
                lat = round(float(cmeta["lat"]), 6)
                lon = round(float(cmeta["lon"]), 6)
                precision = "county_adcode"
                province = site_forecast._normalize_province(cmeta["province"] or province)
                city = city or str(cmeta["city"] or "")
                district = district or str(cmeta["county"] or "")
    elif not province:
        province = site_forecast._normalize_province(geocode.province_for_point(float(lon), float(lat)))

    project_status = str(raw.get("project_status") or raw.get("status") or "operating").strip()
    source = str(raw.get("source") or "manual_llm").strip()
    confidence = _score_confidence(source, project_status, cap_kw, precision)

    nearby = index.find_nearby(stype, lat, lon, province, name)
    dedup_action = "new"
    matched_id = ""
    matched_name = ""
    matched_old_cap: float = 0.0
    match_dist: float | None = None
    llm_reason = ""
    llm_called = 0

    # 优先做 40km 跨信源高置信查重（覆盖「企业名 vs 工程名」同业主+同地名/核心场址词+同容量 ±6%），避免许可/快讯/建档立卡/GEM 重复计容
    cs_hit, cs_dist, cs_reason = _find_cross_source_duplicate(
        name=name,
        stype=stype,
        cap_kw=cap_kw,
        province=province,
        city=city,
        district=district,
        lat=lat,
        lon=lon,
        source=source,
        index=index,
    )
    if cs_hit is not None:
        dedup_action = "duplicate"
        matched_id = str(cs_hit["id"])
        matched_name = str(cs_hit.get("name") or "")
        matched_old_cap = float(cs_hit.get("capacity_kw") or 0.0)
        match_dist = cs_dist
        llm_reason = cs_reason
    elif nearby:
        top = nearby[0]
        top_dist = top.get("distance_km")
        top_sim = top.get("name_sim", 0.0)
        top_cap = float(top.get("capacity_kw") or 0)
        cand_phases = _extract_phase_tags(name)
        top_phases = _extract_phase_tags(str(top.get("name") or ""))
        phases_conflict = _phases_conflict(cand_phases, top_phases)
        cand_owners = _extract_owner_tags(name)
        top_owners = _extract_owner_tags(str(top.get("name") or ""))
        owners_conflict = bool(cand_owners and top_owners and not (cand_owners & top_owners))
        same_cap = (
            cap_kw is not None
            and top_cap > 0
            and abs(float(cap_kw) - top_cap) / max(float(cap_kw), top_cap) <= 0.06
        )
        same_project_across_county = (
            same_cap
            and not phases_conflict
            and not owners_conflict
            and (top_dist is None or top_dist <= 120.0)
            and (
                bool(top.get("shared_tag"))
                or (top_sim >= 0.72 and len(_name_core(name)) >= 4)
            )
        )
        # 严防县中心 0km 坐标把完全无关的 20MW 旧站与 500MW 新大基地误合并：仅在非县中心兜底、业主/分期不冲突且未发生无名 3 倍暴涨时触发 <=1.2km 合并
        huge_unrelated_jump = bool(
            cap_kw is not None
            and top_cap > 0
            and float(cap_kw) >= top_cap * 3.0
            and float(cap_kw) >= 200_000.0
            and top_sim < 0.65
        )
        near_exact_hit = (
            top_dist is not None
            and top_dist <= 1.2
            and precision != "county_adcode"
            and str(top.get("coord_precision") or "") != "county_adcode"
            and not phases_conflict
            and not owners_conflict
            and not huge_unrelated_jump
        )
        # 极近（<=1.2km 非县中心）、高置信同名且不远（<=8km）、或同省同容量且共享专有工程代号/高相似名称（<=120km）直接按规则判定
        if (
            near_exact_hit
            or (top_sim >= 0.88 and not phases_conflict and (top_dist is None or top_dist <= 8.0))
            or same_project_across_county
        ):
            matched_id = top["id"]
            matched_name = top["name"]
            matched_old_cap = top_cap
            match_dist = top_dist
            src_prio = SOURCE_PRIORITY.get(source, 60)
            old_prio = SOURCE_PRIORITY.get(str(top.get("source") or "gem"), 60)
            # 严禁小容量覆盖大站，亦严禁把 20MW 旧站误扩容 3 倍以上成同县 500MW 新大站
            if (
                cap_kw
                and matched_old_cap > 0
                and float(cap_kw) >= matched_old_cap * 1.15
                and src_prio >= old_prio
                and not huge_unrelated_jump
            ):
                dedup_action = "update_capacity"
                llm_reason = f"邻近已有场站「{top['name']}」（{top_dist if top_dist is not None else '同区'}km），装机容量由 {matched_old_cap / 1000.0:.1f} MW 扩容至 {float(cap_kw) / 1000.0:.1f} MW"
            else:
                dedup_action = "duplicate"
                llm_reason = f"与库内既有场站「{top['name']}」（{matched_old_cap / 1000.0:.1f} MW）重合，保留更大整站容量"
        elif use_llm_disambig and llm_client.get_llm_config()["configured"]:
            try:
                verdict = await llm_client.disambiguate_station(
                    {
                        "name": name,
                        "type": stype,
                        "capacity_kw": cap_kw,
                        "province": province,
                        "city": city,
                        "district": district,
                        "owner_name": raw.get("owner_name", ""),
                        "source": source,
                    },
                    nearby,
                )
                llm_called = 1
                dedup_action = verdict["action"]
                llm_reason = verdict["reason"]
                hit = next((m for m in nearby if m["id"] == verdict["matched_id"]), None)
                if hit:
                    matched_id = hit["id"]
                    matched_name = hit["name"]
                    matched_old_cap = float(hit.get("capacity_kw") or 0)
                    match_dist = hit.get("distance_km")
                    # 二次护栏：即便是 LLM 消歧返回 update_capacity，也不允许将既有场站容量改小
                    if dedup_action == "update_capacity" and cap_kw is not None and matched_old_cap > 0 and float(cap_kw) < matched_old_cap * 1.05:
                        dedup_action = "duplicate"
                        llm_reason = f"命中既有场站「{matched_name}」（{matched_old_cap / 1000.0:.1f} MW），新报容量未超出原站，保留既有整站容量"
            except (llm_client.LlmQuotaExceededError, llm_client.LlmNotConfiguredError):
                matched_id = top["id"]
                matched_name = top["name"]
                matched_old_cap = float(top.get("capacity_kw") or 0)
                match_dist = top_dist
            except Exception:
                pass
        else:
            matched_id = top["id"]
            matched_name = top["name"]
            matched_old_cap = float(top.get("capacity_kw") or 0)
            match_dist = top_dist

    raw_evidence = str(raw.get("raw_excerpt") or raw.get("evidence") or "")
    qualified, exclude_reason = _evaluate_qualification(
        name=name,
        evidence=raw_evidence,
        source_title=str(raw.get("source_title") or ""),
        source=source,
        dedup_action=dedup_action,
        dedup_reason=llm_reason,
        project_status=project_status,
        stype=stype,
        cap_kw=cap_kw,
        lat=lat,
        lon=lon,
        province=province,
        precision=precision,
    )
    should_merge = allow_auto_merge and qualified
    archived_dpv: dict[str, Any] | None = None
    if (
        not should_merge
        and stype == "solar"
        and project_status == "operating"
        and not dedup.is_synthetic_or_unnamed(name)
        and cap_kw is not None
        and 500.0 <= float(cap_kw) <= 50000.0
        and lat is not None
        and lon is not None
        and geocode.is_in_china_bbox(float(lon), float(lat))
        and precision in QUALIFIED_PRECISIONS
    ):
        is_dist_roof_flag, _ = dedup.is_distributed_rooftop_pv(
            name,
            stype,
            cap_kw,
            title=str(raw.get("source_title") or ""),
            source=source,
        )
        small_named_dist = float(cap_kw) < dedup.MIN_CAPACITY_KW and any(
            k in f"{name} {raw.get('source_title') or ''}" for k in ("分布式", "屋顶", "屋面", "厂房", "园区", "车棚", "户用")
        )
        if is_dist_roof_flag or small_named_dist:
            archived_dpv = distributed_pv.archive_named_distributed_project(
                {
                    "name": name,
                    "capacity_kw": float(cap_kw),
                    "latitude": float(lat),
                    "longitude": float(lon),
                    "province": province,
                    "city": city,
                    "district": district,
                    "coord_precision": precision,
                    "owner_name": raw.get("owner_name", "") or "",
                    "source": source,
                    "source_id": raw.get("source_id", "") or "",
                    "source_url": raw.get("source_url", "") or "",
                    "source_title": raw.get("source_title", "") or "",
                    "raw_excerpt": raw_evidence,
                }
            )

    final_status = "auto_merged" if should_merge else "excluded"
    if should_merge:
        final_reason = llm_reason or "容量、坐标与状态齐备，AI 质检合格自动入库"
    elif archived_dpv:
        final_reason = (
            f"已自动分流归档至独立分布式光伏项目台账（{archived_dpv['province']}{archived_dpv['county']}，"
            f"保留站名与精确坐标），不混入集中式主库"
        )
    else:
        final_reason = exclude_reason or llm_reason or "字段不完整，自动排除"

    # 对重复/自动排除记录去重，防止定时任务每天重复写入同一条排除记录
    cand_id = 0
    if should_merge or not store.has_audit_record(source, name, "excluded"):
        cand_id = store.add_candidate(
            {
                "dedup_action": dedup_action,
                "matched_station_id": matched_id,
                "matched_station_name": matched_name,
                "match_distance_km": match_dist,
                "name": name,
                "type": stype,
                "capacity_kw": cap_kw,
                "province": province,
                "city": city,
                "district": district,
                "location_hint": location_hint,
                "latitude": lat,
                "longitude": lon,
                "coord_precision": precision,
                "owner_name": raw.get("owner_name", "") or "",
                "project_status": project_status,
                "source": source,
                "source_id": raw.get("source_id", "") or "",
                "source_url": raw.get("source_url", "") or "",
                "source_title": raw.get("source_title", "") or "",
                "raw_excerpt": raw_evidence,
                "llm_reason": final_reason,
                "confidence": confidence,
                "review_status": final_status,
            }
        )

    if should_merge:
        target_id = (
            matched_id
            if dedup_action == "update_capacity" and matched_id
            else _make_station_id(source, str(raw.get("source_id") or ""), name, province)
        )
        effective_cap_kw = max(float(cap_kw), matched_old_cap) if dedup_action == "update_capacity" else float(cap_kw)
        master_rec = {
            "id": target_id,
            "name": name,
            "short_name": name[:18],
            "type": stype,
            "capacity_kw": effective_cap_kw,
            "latitude": float(lat),
            "longitude": float(lon),
            "province": province,
            "city": city,
            "district": district,
            "owner_name": raw.get("owner_name", "") or "",
            "status": "operating",
            "source": source,
            "source_id": raw.get("source_id", "") or "",
            "source_url": raw.get("source_url", "") or "",
            "source_title": raw.get("source_title", "") or "",
            "raw_excerpt": raw_evidence,
            "coord_precision": precision,
            "confidence": confidence,
        }
        store.upsert_master_station(master_rec)
        index.add(master_rec)
        return "auto_merged", {
            "candidate_id": cand_id,
            "station_id": target_id,
            "llm_calls": llm_called,
            "reason": final_reason,
            "province": province,
            "city": city,
            "district": district,
            "precision": precision,
            "capacity_mw": round(effective_cap_kw / 1000.0, 2),
        }

    return "excluded", {
        "candidate_id": cand_id,
        "llm_calls": llm_called,
        "reason": final_reason,
        "matched_id": matched_id,
        "province": province,
        "precision": precision,
    }


def _short_text(text: str, limit: int = 38) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _log_candidate_result(
    run_id: int,
    source: str,
    item: dict[str, Any],
    outcome: str,
    info: dict[str, Any],
    *,
    log_excluded: bool = True,
) -> None:
    name = str(item.get("name") or "未命名").strip()
    if outcome == "auto_merged":
        stype_cn = "风电" if item.get("type") == "wind" else "光伏"
        cap_mw = info.get("capacity_mw")
        cap_str = f"{float(cap_mw):.1f} MW" if cap_mw is not None else "—"
        loc = "".join(p for p in (info.get("province") or "", info.get("city") or "", info.get("district") or "") if p)
        prec = info.get("precision") or ""
        store.append_sync_log(
            run_id,
            source,
            f"✓ 入库：{name}（{stype_cn} · {cap_str} · {loc or '中国'} · {prec}）",
            "ok",
        )
    elif log_excluded:
        reason = _short_text(str(info.get("reason") or "未通过质检"), 96)
        store.append_sync_log(run_id, source, f"× 排除：{name} — {reason}", "warn")


async def sync_osm(trigger_mode: str = "scheduled", lookback_days: int = 30) -> dict[str, Any]:
    run_id = store.start_sync_run("osm", trigger_mode)
    auto_merged = excluded = llm_calls = 0
    try:
        store.append_sync_log(run_id, "osm", f"启动 OSM 增量采集（回溯近 {lookback_days} 天中国境内风光要素）…", "info")
        store.update_sync_run_progress(run_id, message=f"正在查询 Overpass API 近 {lookback_days} 天中国风光要素…")
        rows = await sources.fetch_osm_incremental(lookback_days=lookback_days)
        target_rows = rows[:120]
        store.append_sync_log(
            run_id,
            "osm",
            f"OSM 返回 {len(rows)} 条要素，开始逐条执行 ≥5MW 与真实站名质检（本次扫描 {len(target_rows)} 条）",
            "info",
        )
        store.update_sync_run_progress(run_id, message=f"已拉取 {len(rows)} 条 OSM 要素，正在逐条质检…")
        index = _SpatialIndex(site_forecast._all_stations())
        for idx, raw in enumerate(target_rows, 1):
            outcome, info = await _process_candidate_record(raw, index, allow_auto_merge=True, use_llm_disambig=False)
            llm_calls += int(info.get("llm_calls") or 0)
            if outcome == "auto_merged":
                auto_merged += 1
                site_forecast.reload_station_catalog()
                _log_candidate_result(run_id, "osm", raw, outcome, info)
            else:
                excluded += 1
                if not dedup.is_synthetic_or_unnamed(str(raw.get("name") or "")):
                    _log_candidate_result(run_id, "osm", raw, outcome, info)
            if outcome == "auto_merged" or idx % 15 == 0 or idx == len(target_rows):
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=idx,
                    llm_calls=llm_calls,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=f"已质检 {idx}/{len(target_rows)} 条 OSM 要素（入库 +{auto_merged} / 排除 {excluded}）",
                )
        msg = f"OSM 近 {lookback_days} 天检出 {len(rows)} 条中国境内风光要素：自动入库 {auto_merged}，自动排除 {excluded}"
        store.finish_sync_run(run_id, "ok", len(rows), llm_calls, auto_merged, 0, excluded, msg)
        store.append_sync_log(run_id, "osm", f"任务完成：{msg}", "ok")
        return {
            "ok": True,
            "source": "osm",
            "docs_scanned": len(rows),
            "auto_merged": auto_merged,
            "excluded": excluded,
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", 0, llm_calls, auto_merged, 0, excluded, str(exc))
        store.append_sync_log(run_id, "osm", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "osm", "message": str(exc)}


def _event_exists_in_catalog(ev: dict[str, Any] | None, index: _SpatialIndex) -> dict[str, Any] | None:
    """L3 存量目录快筛：单项目快讯若在现有 1.78 万库内已有同省同类型同容量(±5%)且核心地名高度重合的场站，直接跳过 LLM。"""
    if not ev:
        return None
    prov = site_forecast._normalize_province(ev.get("province"))
    stype = ev.get("type")
    cap_kw = float(ev.get("capacity_mw") or 0.0) * 1000.0
    tokens = ev.get("tokens") or []
    if not prov or stype not in {"wind", "solar"} or cap_kw < dedup.MIN_CAPACITY_KW or not tokens:
        return None
    for st in index.by_province_type.get((prov, stype), ()):
        st_cap = float(st.get("capacity_kw") or 0.0)
        if st_cap <= 0 or abs(st_cap - cap_kw) / max(st_cap, cap_kw) > 0.05:
            continue
        st_name = str(st.get("name") or "")
        # 需命中至少 1 个 2 字以上独立地名/项目核心词
        if any(len(tok) >= 2 and tok in st_name for tok in tokens):
            return st
    return None


async def sync_nea_licenses(
    trigger_mode: str = "scheduled",
    max_docs: int = 120,
    max_pages: int = 2,
    max_per_feed: int = 12,
    source_tag: str = "nea_license",
) -> dict[str, Any]:
    run_id = store.start_sync_run(source_tag, trigger_mode)
    docs_scanned = llm_calls = auto_merged = excluded = att_parsed = dedup_saved = rule_parsed_docs = vision_docs = 0
    l1_skipped = no_cap_skipped = 0
    try:
        llm_ready = llm_client.get_llm_config()["configured"]
        mode_desc = (
            f"历史许可多页回溯（单次上限 {max_docs} 篇 · 最多 {max_pages} 页/局 · 含扫描 PDF 识图）"
            if source_tag == "nea_backfill"
            else f"能源局许可日常同步（单次上限 {max_docs} 篇 · 含扫描 PDF 识图）"
        )
        store.append_sync_log(
            run_id,
            source_tag,
            f"启动 {mode_desc}，正在并发扫描全国 {len(sources.NEA_LICENSE_FEEDS)} 个能源监管局/办…",
            "info",
        )
        store.update_sync_run_progress(
            run_id,
            message=f"正在并发扫描全国 {len(sources.NEA_LICENSE_FEEDS)} 个监管局/办公告列表…",
        )
        links = await sources.discover_nea_license_links(max_per_feed=max_per_feed, max_pages=max_pages)
        store.append_sync_log(
            run_id,
            source_tag,
            f"扫描完成：共发现 {len(links)} 篇公告链接，开始 L1–L4 去重与场站提取（单次上限 {max_docs} 篇）",
            "info",
        )
        store.update_sync_run_progress(
            run_id,
            message=f"发现 {len(links)} 篇公告链接，开始逐篇去重与抽取…",
        )
        index = _SpatialIndex(site_forecast._all_stations())
        for link_idx, link in enumerate(links, 1):
            if docs_scanned >= max_docs:
                break
            url = link["url"]
            bureau = str(link.get("bureau") or "能源局")
            # L1 规范化 URL 去重
            if store.is_document_processed(url):
                l1_skipped += 1
                if l1_skipped == 1 or l1_skipped % 25 == 0:
                    store.update_sync_run_progress(
                        run_id,
                        docs_scanned=docs_scanned,
                        llm_calls=llm_calls,
                        auto_merged=auto_merged,
                        skipped=excluded,
                        message=f"进度 {link_idx}/{len(links)} · L1 已跳过历史已读公告 {l1_skipped} 篇 · 新解析 {docs_scanned} 篇",
                    )
                continue
            try:
                doc = await sources.fetch_document_rich(url, max_scan_pages=8)
                page_title = str(doc.get("title") or "")
                clean_text = str(doc.get("text") or "")
                used_atts = list(doc.get("used_attachments") or [])
                scan_imgs = list(doc.get("scanned_pdf_images") or [])
                scan_hash = str(doc.get("scan_content_hash") or "")
                title = sources.clean_article_title(link["title"] or page_title)
                if used_atts:
                    att_parsed += len(used_atts)

                # 正文与可提取附件判断是否含有效装机容量；若文本无信号且不是扫描 PDF，跳过并打 [v3] 标记防重复扫描
                has_renewable = any(k in clean_text for k in ("风电", "光伏", "太阳能", "新能源", "发电类", "机组"))
                has_text_signal = len(clean_text) >= 200 and has_renewable and sources.has_capacity_signal(clean_text)
                if not has_text_signal and not scan_imgs:
                    no_cap_skipped += 1
                    store.record_document(
                        source_tag,
                        url,
                        title,
                        extracted_count=0,
                        status="ok",
                        error="无装机容量字段[v3]（跳过不耗配额）",
                    )
                    if no_cap_skipped <= 3 or no_cap_skipped % 5 == 0:
                        store.update_sync_run_progress(
                            run_id,
                            docs_scanned=docs_scanned,
                            llm_calls=llm_calls,
                            auto_merged=auto_merged,
                            skipped=excluded,
                            message=f"进度 {link_idx}/{len(links)} · 已解析 {docs_scanned}/{max_docs} 篇 · 跳过无容量/已读 {no_cap_skipped + l1_skipped} 篇",
                        )
                    continue

                if has_text_signal:
                    # L2 清洗正文精确哈希 + 64位 SimHash 近似去重
                    ch = dedup.content_sha256(clean_text)
                    sh = dedup.simhash_to_hex(dedup.simhash64(clean_text))
                    dup = store.find_duplicate_document(content_hash=ch, simhash_hex=sh)
                    if dup:
                        dedup_saved += 1
                        store.record_document(
                            source_tag,
                            url,
                            title,
                            extracted_count=0,
                            status="ok",
                            error=f"{dup['layer']} 重复公告（跳过不耗配额）",
                            content_hash=ch,
                            simhash_hex=sh,
                        )
                        store.append_sync_log(
                            run_id,
                            source_tag,
                            f"防重省流（{dup['layer']}）· [{bureau}] {_short_text(title)}",
                            "skip",
                        )
                        continue

                    # L4 固定表头规则直解：规整风光许可清单 0 Token 提取，仅不规整表或含混名称回退 LLM
                    rule_items, needs_llm = dedup.parse_structured_nea_table(clean_text, bureau_name=bureau)
                    if not needs_llm:
                        docs_scanned += 1
                        rule_parsed_docs += 1
                        extracted = rule_items
                        store.append_sync_log(
                            run_id,
                            source_tag,
                            f"规则直解（0 Token）· [{bureau}] {_short_text(title)} → 提取 {len(extracted)} 条",
                            "info",
                        )
                    else:
                        if not llm_ready:
                            continue
                        docs_scanned += 1
                        att_hint = f" · 附件 {len(used_atts)} 份" if used_atts else ""
                        store.update_sync_run_progress(
                            run_id,
                            docs_scanned=docs_scanned,
                            llm_calls=llm_calls,
                            auto_merged=auto_merged,
                            skipped=excluded,
                            message=f"AI 解析中 ({docs_scanned}/{max_docs}) · [{bureau}] {_short_text(title, 26)}",
                        )
                        store.append_sync_log(
                            run_id,
                            source_tag,
                            f"AI 解析 ({docs_scanned}/{max_docs}) · [{bureau}] {_short_text(title)}{att_hint}",
                            "info",
                        )
                        extracted = await llm_client.extract_stations_from_text(
                            title=title,
                            text=sources.compact_nea_license_text(clean_text),
                            source_hint=f"国家能源局{bureau}发电类电力业务许可公示",
                        )
                        llm_calls += 1
                        if not extracted:
                            store.append_sync_log(
                                run_id,
                                source_tag,
                                f"无 ≥5MW 在运风光场站 · [{bureau}] {_short_text(title)}",
                                "skip",
                            )
                else:
                    # 扫描版红头文件 PDF 多模态识图分支（如西北能源监管局 PDF）
                    ch = scan_hash
                    sh = ""
                    if ch:
                        dup = store.find_duplicate_document(content_hash=ch)
                        if dup:
                            dedup_saved += 1
                            store.record_document(
                                source_tag,
                                url,
                                title,
                                extracted_count=0,
                                status="ok",
                                error=f"{dup['layer']} 重复扫描 PDF（跳过不耗配额）",
                                content_hash=ch,
                            )
                            store.append_sync_log(
                                run_id,
                                source_tag,
                                f"防重省流（{dup['layer']} 扫描件）· [{bureau}] {_short_text(title)}",
                                "skip",
                            )
                            continue
                    if not llm_ready:
                        continue
                    docs_scanned += 1
                    vision_docs += 1
                    store.update_sync_run_progress(
                        run_id,
                        docs_scanned=docs_scanned,
                        llm_calls=llm_calls,
                        auto_merged=auto_merged,
                        skipped=excluded,
                        message=f"AI 识图 ({docs_scanned}/{max_docs}) · [{bureau}] {_short_text(title, 24)}（{len(scan_imgs)} 页）",
                    )
                    store.append_sync_log(
                        run_id,
                        source_tag,
                        f"AI 识图解析 ({docs_scanned}/{max_docs}) · [{bureau}] {_short_text(title)}（扫描 PDF {len(scan_imgs)} 页）",
                        "info",
                    )
                    extracted = await llm_client.extract_stations_from_images(
                        title=title,
                        image_data_urls=scan_imgs,
                        source_hint=f"国家能源局{bureau}发电类电力业务许可扫描公告",
                        extra_text=sources.compact_nea_license_text(clean_text),
                    )
                    llm_calls += 1
                    if not extracted:
                        store.append_sync_log(
                            run_id,
                            source_tag,
                            f"扫描 PDF 无 ≥5MW 在运风光场站 · [{bureau}] {_short_text(title)}",
                            "skip",
                        )

                doc_merged = 0
                for item in extracted:
                    item.update(
                        {
                            "source": source_tag,
                            "source_url": url,
                            "source_title": title,
                            "project_status": item.get("status") or "operating",
                        }
                    )
                    outcome, info = await _process_candidate_record(item, index, allow_auto_merge=True, use_llm_disambig=llm_ready)
                    llm_calls += int(info.get("llm_calls") or 0)
                    _log_candidate_result(run_id, source_tag, item, outcome, info)
                    if outcome == "auto_merged":
                        auto_merged += 1
                        doc_merged += 1
                    else:
                        excluded += 1
                if doc_merged > 0:
                    # 每解析完一篇有新站入库的公告即热重载目录，保证播报点击立即可查看功率预测
                    site_forecast.reload_station_catalog()
                store.record_document(
                    source_tag,
                    url,
                    title,
                    extracted_count=len(extracted),
                    status="ok",
                    content_hash=ch,
                    simhash_hex=sh,
                )
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=(
                        f"进度 {link_idx}/{len(links)} · 已解析 {docs_scanned}/{max_docs} 篇"
                        f"（入库 +{auto_merged} / 排除 {excluded} / 识图 {vision_docs} / 防重省流 {dedup_saved + l1_skipped}）"
                    ),
                )
            except llm_client.LlmQuotaExceededError as qerr:
                store.finish_sync_run(run_id, "partial", docs_scanned, llm_calls, auto_merged, 0, excluded, str(qerr))
                store.append_sync_log(run_id, source_tag, f"触发每日配额熔断：{qerr}", "warn")
                if auto_merged > 0:
                    site_forecast.reload_station_catalog()
                return {"ok": True, "source": source_tag, "message": str(qerr), "auto_merged": auto_merged, "excluded": excluded}
            except Exception as err:
                store.record_document(source_tag, url, link["title"], status="error", error=str(err))
                store.append_sync_log(
                    run_id,
                    source_tag,
                    f"解析异常 · [{bureau}] {_short_text(link['title'])}：{str(err)[:110]}",
                    "error",
                )

        if auto_merged > 0:
            site_forecast.reload_station_catalog()
        msg = (
            f"扫描 {len(sources.NEA_LICENSE_FEEDS)} 局/办发现 {len(links)} 篇公告，解析 {docs_scanned} 篇"
            f"（附件 {att_parsed} 份 · 识图 {vision_docs} 篇 · 规则直解 {rule_parsed_docs} 篇 · 防重省流 {dedup_saved} 篇 · 跳过已读 {l1_skipped} 篇）："
            f"自动入库 {auto_merged}，自动排除 {excluded}"
        )
        store.finish_sync_run(run_id, "ok", docs_scanned, llm_calls, auto_merged, 0, excluded, msg)
        store.append_sync_log(run_id, source_tag, f"任务完成：{msg}", "ok")
        return {
            "ok": True,
            "source": source_tag,
            "docs_scanned": docs_scanned,
            "llm_calls": llm_calls,
            "auto_merged": auto_merged,
            "excluded": excluded,
            "dedup_saved": dedup_saved,
            "rule_parsed_docs": rule_parsed_docs,
            "vision_docs": vision_docs,
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", docs_scanned, llm_calls, auto_merged, 0, excluded, str(exc))
        store.append_sync_log(run_id, source_tag, f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": source_tag, "message": str(exc)}


_CN_PHASE_DIGIT = {
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
    "六": "6", "七": "7", "八": "8", "九": "9", "十": "10",
    "Ⅰ": "1", "Ⅱ": "2", "Ⅲ": "3", "Ⅳ": "4", "Ⅴ": "5",
    "I": "1", "II": "2", "III": "3", "IV": "4", "V": "5",
}
_PHASE_P_RE = re.compile(r"第?\s*([一二三四五六七八九十1-9ⅠⅡⅢⅣⅤ])\s*期")
_PHASE_B_RE = re.compile(r"第?\s*([一二三四五六七八九十1-9ⅠⅡⅢⅣⅤ])\s*标段|(?<![A-Za-z])([ⅠⅡⅢⅣⅤI]{1,3})\s*标(?![准])")
_PHASE_Z_RE = re.compile(r"(?<![A-Za-z])([A-Ha-h])\s*区")
_PHASE_N_RE = re.compile(
    r"([一二三四五六七八九十1-9]|\d+)\s*号(?:风场|风电|机组)?|"
    r"第\s*([一二三四五六七八九十1-9]{1,2})(?=\s*(?:风|光|电|场|站))|"
    r"#\s*(\d+)"
)
_JDLK_NOISE_RE = re.compile(
    r"(?:有限责任公司|股份有限公司|有限公司|新能源|清洁能源|绿色能源|综合能源|能源开发|能源投资|能源科技|"
    r"风力发电项目|风电场项目|风电项目|风电场|光伏发电项目|光伏电站项目|光伏项目|发电工程|发电项目|"
    r"农光互补|渔光互补|牧光互补|林光互补|茶光互补|水光互补|水风光互补|光储一体|光储氢|源网荷储|风光互补|示范项目|基地项目|"
    r"十四五|十五五|十三五|农业|光照|光热|集中式|分布式|陆上|海上|一体化|多能互补|风光储|光储|风储|储能|"
    r"国家电投|国家能源|中国电建|中国能建|中国华能|中国华电|中国大唐|中国三峡|中国广核|中国节能|中国核电|"
    r"国电投|中广核|中电建|中能建|中节能|华润|润电|华能|华电|大唐|国能|三峡|中核|龙源|京能|申能|浙能|粤电|鲁能|国投|中煤|深能|"
    r"第一期|第二期|第三期|第四期|一期|二期|三期|四期|五期|项目|工程|基地|分公司|集团|科技|电力|发电|可再生能源|"
    r"\d+(?:\.\d+)?\s*(?:GW|MWp?|kW|兆瓦|万千瓦|千瓦)|[“”\"'（）()【】\[\]·\-—_\s，,。.、\dA-Za-z])",
    re.IGNORECASE,
)

_PLACE_CORE_NOISE_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:万千瓦|兆瓦|千瓦|千伏|GW|MWp?|kW|kV)|"
    r"十四五|十五五|十三五|市场化并网|配套储能|荒漠治理|生态治理|防沙治沙|混合储能|构网型|主动支撑|新型智慧|"
    r"绿电消纳|平价上网|低碳园区|碳中和|灵活性改造|自备电厂|可再生能源替代|可再生能源|综合智慧|绿色基材|绿色供电|"
    r"特高压外送|特高压通道|直流外送|吉电入鲁|疆内平衡|源网荷储|风光火储制研一体化|风光火储|风光储输|风光储|光储氢|风储|光储|储能|"
    r"农光互补|渔光互补|牧光互补|林光互补|茶光互补|水光互补|水风光互补|余光互补|畜光互补|多能互补|互补|复合|一体化|风光同场|风电光伏|风光|"
    r"农业|林业|渔业|牧业|百万千瓦级|百万千瓦|经济技术开发区|高新技术产业开发区|产业园|开发区|沙漠|沙地|综合应用|区域互济|测试认证|创新|装备|"
    r"以大代小|等容技改|技术改造|主体工程|风电部分|光伏部分|保障性|市场化|集中式|分布式|分散式|陆上|海上|潮间带|"
    r"全国单体最大|单体最大|夜间高原|沙戈荒|治沙|并网|配套|配置|场址|风区|片区|示范|试点|扩建|续建|新建|增容|改造|升级|外送|通道|直连|部分|"
    r"风力发电场|风力发电|风电电场|风光电场|风电场|光伏电站|新能源|清洁能源|绿色能源|太阳能|光伏|风力|风电|发电|电站|风场|电场|项目|工程|基地|"
    r"有限责任公司|股份有限公司|有限公司|分公司|集团|开发|投资|科技|电力|能源|公司|北京|西北院|北方|南方|国际|中国|国家|"
    r"等\s*[2-9二三四五六七八九十]\s*期|"
    r"第?\s*[一二三四五六七八九十1-9ⅠⅡⅢⅣⅤ]+\s*(?:期|标段|批|号|标)|"
    r"第\s*[一二三四五六七八九十1-9]{1,2}(?=\s*(?:风|光|电|场|站|$))|"
    r"(?<![A-Za-z])[A-Ha-h]\s*区|"
    r"#\s*\d+|"
    r"1\+N|[\+\-—_·\s“”\"'（）()【】\[\]、，,。.0-9A-Za-z])",
    re.IGNORECASE,
)


_OWNER_TAG_MAP: tuple[tuple[str, str], ...] = (
    ("内蒙古能源集团", "蒙能"),
    ("内蒙古能源", "蒙能"),
    ("国家能源集团", "国能"),
    ("国家能源", "国能"),
    ("国能集团", "国能"),
    ("龙源电力", "国能"),
    ("龙源", "国能"),
    ("国华", "国能"),
    ("国神", "国能"),
    ("国家电投集团", "国电投"),
    ("国家电投", "国电投"),
    ("五凌电力", "国电投"),
    ("五凌", "国电投"),
    ("黄河上游", "国电投"),
    ("吉电", "国电投"),
    ("中国华能", "华能"),
    ("华能北方", "华能"),
    ("中国华电", "华电"),
    ("中国大唐", "大唐"),
    ("中国三峡", "三峡"),
    ("三峡集团", "三峡"),
    ("中国广核", "中广核"),
    ("中国电建", "中电建"),
    ("中国水电", "中电建"),
    ("中国能源建设", "中能建"),
    ("中国能建", "中能建"),
    ("中能建投", "中能建"),
    ("中电工程", "中能建"),
    ("中国节能", "中节能"),
    ("中国核电", "中核"),
    ("中核汇能", "中核"),
    ("中国船舶", "中船"),
    ("中国中车", "中车"),
    ("广东能源", "粤电"),
    ("吉林油田", "中石油"),
    ("陕西水电", "陕投"),
    ("新华水力", "新华水电"),
    ("新华水电", "新华水电"),
    ("新华发电", "新华水电"),
    ("中电智慧", "中电智慧"),
    ("山东能源", "山能"),
    ("山东发展", "山发"),
    ("新疆能源", "新疆能源"),
    ("时代绿能", "时代绿能"),
    ("京能国际", "京能"),
    ("国网能源", "国网"),
    ("河北交投", "河北交投"),
    ("云南能投", "云南能投"),
    ("国电投", "国电投"),
    ("中广核", "中广核"),
    ("中电建", "中电建"),
    ("中能建", "中能建"),
    ("中节能", "中节能"),
    ("中绿电", "中绿电"),
    ("中石油", "中石油"),
    ("粤水电", "粤水电"),
    ("宁国运", "宁国运"),
    ("深能源", "深能"),
    ("绿巨人", "绿巨人"),
    ("云绿能", "云绿能"),
    ("电投", "国电投"),
    ("蒙能", "蒙能"),
    ("吉油", "中石油"),
    ("润电", "华润"),
    ("宝丰", "宝丰"),
    ("陕投", "陕投"),
    ("中合", "中合"),
    ("中铝", "中铝"),
    ("中船", "中船"),
    ("中车", "中车"),
    ("华润", "华润"),
    ("华能", "华能"),
    ("华电", "华电"),
    ("大唐", "大唐"),
    ("国能", "国能"),
    ("三峡", "三峡"),
    ("中核", "中核"),
    ("京能", "京能"),
    ("申能", "申能"),
    ("浙能", "浙能"),
    ("粤电", "粤电"),
    ("鲁能", "鲁能"),
    ("国投", "国投"),
    ("中煤", "中煤"),
    ("深能", "深能"),
    ("通威", "通威"),
    ("晶科", "晶科"),
    ("隆基", "隆基"),
    ("正泰", "正泰"),
    ("远景", "远景"),
    ("金风", "金风"),
    ("明阳", "明阳"),
    ("运达", "运达"),
    ("特变", "特变"),
    ("立新", "立新"),
    ("皖能", "皖能"),
    ("晋能", "晋能"),
    ("陕煤", "陕煤"),
    ("苏能", "苏能"),
    ("重能", "重能"),
    ("黄河", "国电投"),
    ("协合", "协合"),
    ("协鑫", "协鑫"),
    ("国信", "国信"),
    ("天润", "天润"),
    ("华睿", "华睿"),
    ("巨化", "巨化"),
    ("恒联", "恒联"),
    ("汇能", "汇能"),
    ("润化", "润化"),
    ("中泰", "中泰"),
    ("中昆", "中昆"),
    ("利豪", "利豪"),
    ("复睿", "复睿"),
    ("力诺", "力诺"),
    ("晶冠", "晶冠"),
    ("悦达", "悦达"),
    ("泓泰", "泓泰"),
    ("润广", "润广"),
    ("宸枫", "宸枫"),
    ("湖大", "湖大"),
    ("舜丰", "舜丰"),
    ("中科", "中科"),
    ("京开", "京开"),
    ("国源", "国源"),
    ("丰华", "丰华"),
    ("东润", "东润"),
    ("长安", "长安"),
)

_VAST_PROVINCES: frozenset[str] = frozenset({
    "新疆维吾尔自治区",
    "内蒙古自治区",
    "青海省",
    "西藏自治区",
    "甘肃省",
    "黑龙江省",
})

_CROSS_PROVINCE_CLUES: tuple[tuple[str, str], ...] = (
    ("内蒙古", "内蒙古自治区"),
    ("蒙东", "内蒙古自治区"),
    ("蒙西", "内蒙古自治区"),
    ("蒙能", "内蒙古自治区"),
    ("北方公司", "内蒙古自治区"),
    ("新疆", "新疆维吾尔自治区"),
)


def _extract_owner_tags(name: str) -> set[str]:
    text = name or ""
    out: set[str] = set()
    for raw, norm in _OWNER_TAG_MAP:
        if raw in text:
            out.add(norm)
    return out


_MULTI_PHASE_GEM_RE = re.compile(r"等\s*[2-9二三四五六七八九十]\s*期")
_SITE_ORDINAL_PHASE_RE = re.compile(
    r"(?:青洲|甲子|帆石|港口|神泉|三山岛|勒门|石碑山|沙扒|阳西|南鹏岛|洲仔岛|川岛|外罗|徐闻|六鳌|平潭|长乐|苍南|象山|嘉兴|普陀|嵊泗|大丰|如东|射阳|滨海|东台|灌云|防城港|儋州|东方|万宁)"
    r"[（(]?([一二三四五六七八九十ⅠⅡⅢⅣⅤ])(?:[）)])?"
    r"(?:[、,，与和及]([一二三四五六七八九十ⅠⅡⅢⅣⅤ]))?"
)
_OFFSHORE_BLOCK_RE = re.compile(
    r"(?<![A-Za-z0-9])(CZ\d{1,2}|H\d{1,2}(?:-\d{1,2})?|U\d{1,2})(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])([A-Za-z]{1,2})\s*场址|"
    r"(?<![A-Za-z0-9])P([AB])(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_ADMIN_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,5}(?:自治州|自治县|自治旗|联合旗|前旗|中旗|后旗|左旗|右旗|地区|市|县|区|旗|盟)"
)


def _extract_phase_tags(name: str) -> set[str]:
    """提取带族前缀的分期/标段/分区/编号标签（p:/b:/z:/n:/blk:），支持各族独立冲突判定。"""
    s = name or ""
    # GEM 合并多期基座（如「南澳勒门Ⅰ海上风电扩建项目等2期」）包含多个分期，不视为单一分期以免与真实分期冲突
    if _MULTI_PHASE_GEM_RE.search(s):
        return set()
    tags: set[str] = set()
    for m in _PHASE_P_RE.finditer(s):
        d = _CN_PHASE_DIGIT.get(m.group(1), m.group(1))
        tags.add(f"p:{d}")
    for m in _PHASE_B_RE.finditer(s):
        g = m.group(1) or m.group(2)
        if g:
            d = _CN_PHASE_DIGIT.get(g, g)
            tags.add(f"b:{d}")
    for m in _PHASE_Z_RE.finditer(s):
        tags.add(f"z:{m.group(1).lower()}")
    for m in _PHASE_N_RE.finditer(s):
        g = m.group(1) or m.group(2) or m.group(3)
        if g:
            d = _CN_PHASE_DIGIT.get(g, g)
            tags.add(f"n:{d}")
    for m in _SITE_ORDINAL_PHASE_RE.finditer(s):
        d1 = _CN_PHASE_DIGIT.get(m.group(1), m.group(1))
        tags.add(f"p:{d1}")
        if m.group(2):
            d2 = _CN_PHASE_DIGIT.get(m.group(2), m.group(2))
            tags.add(f"p:{d2}")
    for m in _OFFSHORE_BLOCK_RE.finditer(s):
        if m.group(1):
            tags.add(f"blk:{m.group(1).lower()}")
        elif m.group(2):
            tags.add(f"blk:site_{m.group(2).lower()}")
        elif m.group(3):
            tags.add(f"blk:p{m.group(3).lower()}")
    return tags


def _phases_conflict(ph1: set[str], ph2: set[str]) -> bool:
    """按分期族（期 p / 标段 b / 区 z / 号 n / 海风块 blk）独立校验冲突：任一共同族无交集即视为不同分期。"""
    if not ph1 or not ph2:
        return False
    f1: dict[str, set[str]] = {}
    f2: dict[str, set[str]] = {}
    for t in ph1:
        fam = t.split(":", 1)[0] if ":" in t else t[:1]
        f1.setdefault(fam, set()).add(t)
    for t in ph2:
        fam = t.split(":", 1)[0] if ":" in t else t[:1]
        f2.setdefault(fam, set()).add(t)
    common_fams = f1.keys() & f2.keys()
    if common_fams:
        for fam in common_fams:
            if not (f1[fam] & f2[fam]):
                return True
        return False
    return False


def _strip_province_tokens(text: str, province: str) -> str:
    s = text
    g = (province or "").strip()
    if g:
        s = s.replace(g, " ")
        short = re.sub(r"(?:省|市|自治区|自治州|自治县|自治旗|壮族|回族|维吾尔|地区|盟)+$", "", g)
        if len(short) >= 2:
            s = s.replace(short, " ")
    return s


def _token_bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for tok in re.findall(r"[\u4e00-\u9fa5]{2,}", text):
        for i in range(len(tok) - 1):
            out.add(tok[i : i + 2])
    return out


def _place_core_bigrams(name: str, province: str = "", city: str = "", district: str = "") -> set[str]:
    """提取剥离业主、通用能源词与省份名后的地域+场址双字词（保留地市与区县名，按连续词段切分不跨词拼假双字词）。"""
    s = name or ""
    for raw, _norm in _OWNER_TAG_MAP:
        if raw in s:
            s = s.replace(raw, " ")
    s = _strip_province_tokens(s, province)
    s = _PLACE_CORE_NOISE_RE.sub(" ", s)
    return _token_bigrams(s)


def _site_specific_bigrams(name: str, province: str = "", city: str = "", district: str = "") -> set[str]:
    """提取对称剥离业主、全量省市区县简称与通用能源词后的纯场址专名双字词（保留六鳌/三山岛/四眼坪等含数地名，GEM 英文区县与中文记录完全对称）。"""
    s = name or ""
    # 1) 先剥离业主（确保 三峡/五凌/中能建投/中国能建 在其他清洗前完整剥离）
    for raw, _norm in _OWNER_TAG_MAP:
        if raw in s:
            s = s.replace(raw, " ")
    # 2) 剥离省份全称与简称（+$ 完整剥离 维吾尔自治区/壮族自治区/回族自治区）
    norm_p = site_forecast._normalize_province(province) if province else ""
    s = _strip_province_tokens(s, norm_p or province)
    # 3) 对称剥离该省全部地级市/区县/地州简称（消除 GEM 英文区县与中文补录的不对称差异）
    if norm_p:
        for adm in distributed_pv.province_admin_short_names(norm_p):
            if adm in s:
                s = s.replace(adm, " ")
    for geo in (city, district):
        g = (geo or "").strip()
        if not g:
            continue
        s = s.replace(g, " ")
        short = re.sub(r"(?:自治州|自治县|自治旗|联合旗|前旗|中旗|后旗|左旗|右旗|地区|盟|市|区|县|旗)+$", "", g)
        if len(short) >= 2:
            s = s.replace(short, " ")
    # 4) 剥离残留行政后缀、通用能源/技术修饰词与显式分期（严禁误删 六鳌/三山岛/四眼坪 中的数字）
    s = _ADMIN_TOKEN_RE.sub(" ", s)
    s = _PLACE_CORE_NOISE_RE.sub(" ", s)
    return _token_bigrams(s)


def _jdlk_core_bigrams(name: str, province: str = "", city: str = "", district: str = "") -> set[str]:
    clean = _JDLK_NOISE_RE.sub("", name or "")
    for geo in (province, city, district):
        g = (geo or "").strip()
        if not g:
            continue
        clean = clean.replace(g, "")
        short = re.sub(r"(?:省|市|自治区|自治州|自治县|自治旗|壮族|回族|维吾尔|地区|盟|区|县|旗)+$", "", g)
        if len(short) >= 2:
            clean = clean.replace(short, "")
    if len(clean) >= 2:
        return {clean[i : i + 2] for i in range(len(clean) - 1)}
    return {clean} if clean else set()


def _raw_char_similarity(a: str, b: str) -> float:
    sa = re.sub(r"[\s\+\-—_·“”\"'（）()【】\[\]、，,。.]", "", a or "")
    sb = re.sub(r"[\s\+\-—_·“”\"'（）()【】\[\]、，,。.]", "", b or "")
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    return SequenceMatcher(None, sa, sb).ratio()


def _match_v8_pair_duplicate(
    *,
    c_name: str,
    c_cap: float,
    c_src: str,
    c_ph: set[str],
    c_own: set[str],
    c_geo_bg: set[str],
    c_site_bg: set[str],
    s_name: str,
    s_cap: float,
    s_src: str,
    s_ph: set[str],
    s_own: set[str],
    s_geo_bg: set[str],
    s_site_bg: set[str],
    dk: float | None,
    province: str = "",
) -> tuple[int, str]:
    """v9 精确场址词跨源/同源判重核心（0 误伤同县不同站与不同编号分期/标段，覆盖海风 140km 与大西部地州 360km 真重复）。返回 (rank, reason)，0 表示不重复。"""
    if c_cap <= 0 or s_cap <= 0:
        return 0, ""
    cap_diff = abs(c_cap - s_cap) / max(c_cap, s_cap)
    if cap_diff > 0.08:
        return 0, ""
    if _phases_conflict(c_ph, s_ph):
        return 0, ""
    if c_own and s_own and not (c_own & s_own):
        return 0, ""
    norm_prov = site_forecast._normalize_province(province) if province else ""
    is_vast = norm_prov in _VAST_PROVINCES
    max_dk_lim = 380.0 if (is_vast and c_cap >= 100_000.0) else 220.0
    if dk is not None and dk > max_dk_lim:
        return 0, ""

    c_core = _name_core(c_name)
    s_core = _name_core(s_name)
    # 两条不同官方建档立卡编码仅在名称与容量完全一致（极罕见重发码）时判重，绝不误合并同县同业主独立建档项目
    if c_src == "nea_jdlk" and s_src == "nea_jdlk":
        if c_name.strip() == s_name.strip() or (len(c_core) >= 5 and c_core == s_core):
            return 4, f"建档立卡同项目重发编码重复「{s_name}」（{dk if dk is not None else '同省'}km）"
        return 0, ""

    if (
        c_name.strip() == s_name.strip()
        or (len(c_name.strip()) >= 12 and c_name.strip()[:16] == s_name.strip()[:16])
        or (len(c_core) >= 4 and c_core == s_core)
    ):
        return 4, f"与既有场站「{s_name}」名称及装机一致（{dk if dk is not None else '同省'}km）"

    sim = _name_similarity(c_name, s_name)
    if sim >= 0.78 and (dk is None or dk <= (360.0 if is_vast else 140.0)):
        return 4, f"与既有场站「{s_name}」名称高度重合且容量一致（sim={sim:.2f}, {dk if dk is not None else '同省'}km）"

    shared_site = c_site_bg & s_site_bg
    shared_geo = c_geo_bg & s_geo_bg
    same_own = bool(c_own and s_own and (c_own & s_own))
    both_offshore = any(k in c_name or k in s_name for k in ("海上", "海风"))
    both_have_distinct_sites = bool(c_site_bg and s_site_bg and not shared_site)
    # 防止仅共享 1 个片区词但各自带完全不同具体村镇/山名时误合并（如 晴隆光照猫猫井 vs 关岭光照岗乌）
    both_have_extra_distinct_sites = bool(
        len(shared_site) == 1
        and len(c_site_bg - s_site_bg) >= 2
        and len(s_site_bg - c_site_bg) >= 2
    )

    # 1) 同源去重：直采/快讯/许可补录放开换序同站与近距同场址去重（建档立卡已在上方严格收口）
    if c_src == s_src:
        if len(shared_site) >= 2 and (dk is None or dk <= (320.0 if is_vast else 140.0)):
            return 3, f"同源同场址重复「{s_name}」（{dk if dk is not None else '同省'}km）"
        if len(shared_site) >= 1 and not both_have_distinct_sites and not both_have_extra_distinct_sites and (dk is None or dk <= 45.0):
            return 3, f"同源近距同场址重复「{s_name}」（{dk if dk is not None else '同省'}km）"
        if same_own and not both_have_distinct_sites and len(shared_geo) >= 2 and (dk is None or dk <= (320.0 if is_vast else 120.0)):
            return 3, f"同源同业主同地域换序重复「{s_name}」（{dk if dk is not None else '同省'}km）"
        return 0, ""

    # 2) 跨源同业主规则
    max_own_d = (360.0 if is_vast else 140.0) if (both_offshore or c_cap >= 200_000.0) else (160.0 if is_vast else 60.0)
    if same_own and len(shared_site) >= 1 and not both_have_extra_distinct_sites and (dk is None or dk <= max_own_d):
        return 3, f"跨源同业主同场址同容量命中既有场站「{s_name}」（{dk if dk is not None else '同省'}km）"
    if same_own and not both_have_distinct_sites and len(shared_geo) >= 1 and (dk is None or dk <= min(max_own_d, 360.0 if is_vast else 90.0)):
        return 3, f"跨源同业主同地域同容量命中既有场站「{s_name}」（{dk if dk is not None else '同省'}km）"
    if same_own and not both_have_distinct_sites and (not c_site_bg or not s_site_bg) and dk is not None and dk <= 65.0 and c_cap >= 200_000.0 and cap_diff <= 0.04:
        return 2, f"跨源同业主近距同容量大站命中既有场站「{s_name}」（{dk}km）"

    # 3) 跨源大基地原名高相似（覆盖省略业主前缀但保留完整工程特征的大站，如「巴州混合储能+100万」vs「华电巴州混合储能 100万」）
    if (
        c_cap >= 400_000.0
        and cap_diff <= 0.02
        and not both_have_distinct_sites
        and len(shared_geo) >= 1
        and (dk is None or dk <= (360.0 if is_vast else 140.0))
        and _raw_char_similarity(c_name, s_name) >= 0.72
    ):
        return 3, f"跨源大站工程名高度一致命中既有场站「{s_name}」（{dk if dk is not None else '同省'}km）"

    # 3b) 跨源海风场址编号精确重合（如 海南CZ2一期 603MW vs GEM 海南CZ2一期 600MW，或 大丰H8-2 / 渤中G场址）
    c_blks = {t for t in c_ph if t.startswith("blk:")}
    s_blks = {t for t in s_ph if t.startswith("blk:")}
    if c_blks and s_blks and (c_blks & s_blks) and (dk is None or dk <= 160.0):
        return 3, f"跨源同海风场址编号（{','.join(sorted(c_blks & s_blks))}）与装机重合，命中既有场站「{s_name}」"

    # 4) 跨源纯场址专名重合（如 勒门/后湖/神泉/六鳌/大丰H8-2/渤中G/安棚/子良/红星/撒永山/欧玛亭嘎）
    site2_lim = 110.0 if c_src == "nea_jdlk" else (360.0 if is_vast else (140.0 if both_offshore else 75.0))
    if len(shared_site) >= 2 and (dk is None or dk <= site2_lim):
        return 2, f"跨源核心场址专名与装机重合，命中既有场站「{s_name}」（{dk if dk is not None else '同省'}km）"
    if len(shared_site) >= 1 and both_offshore and not both_have_extra_distinct_sites and (dk is None or dk <= 140.0):
        return 2, f"跨源海上风电场址专名与装机重合，命中既有场站「{s_name}」（{dk if dk is not None else '同省'}km）"
    if len(shared_site) >= 1 and not both_have_distinct_sites and not both_have_extra_distinct_sites and dk is not None and dk <= (75.0 if c_cap >= 200_000.0 else 55.0):
        return 2, f"跨源近距同场址同容量命中既有场站「{s_name}」（{dk}km）"

    # 5) 至少一方极简地市/企业名（无独立场址词且无双业主冲突）且同县近距
    if not both_have_distinct_sites and (not c_site_bg or not s_site_bg) and not (c_own and s_own) and len(shared_geo) >= 1 and dk is not None:
        county_lim = 25.0 if c_src == "nea_jdlk" else (55.0 if c_cap >= 200_000.0 else 35.0)
        if dk <= county_lim and (c_src != "nea_jdlk" or (not c_site_bg and not s_site_bg) or sim >= 0.55):
            return 1, f"跨源同县近距同容量命中既有场站「{s_name}」（{dk}km）"

    # 6) 许可公司名/新闻直采大站（>=200MW）与同县既有同容量大站极近（<=2km）且无冲突场址/业主
    if (
        c_cap >= 200_000.0
        and cap_diff <= 0.02
        and dk is not None
        and dk <= 2.0
        and c_src in {"wind_tavily", "news_grid", "nea_backfill"}
        and not both_have_distinct_sites
        and (len(shared_geo) >= 1 or "有限公司" in c_name)
    ):
        return 1, f"跨源同县极近（≤2km）同容量大站命中既有场站「{s_name}」（{dk}km）"

    # 6b) 极简县名直采小站（<=120MW 无业主无场址无分期，如「山西寿阳风电场 98MW」「内蒙古白旗风电场 49.5MW」）与同县既有同容量站重合
    if (
        c_src == "wind_tavily"
        and c_cap <= 120_000.0
        and cap_diff <= 0.06
        and not c_own
        and not c_ph
        and not c_site_bg
        and len(shared_geo) >= 1
        and dk is not None
        and dk <= (160.0 if is_vast else 60.0)
    ):
        return 1, f"跨源同县无业主极简名与既有同容量站「{s_name}」重合（{dk}km）"

    return 0, ""


def _find_cross_source_duplicate(
    *,
    name: str,
    stype: str,
    cap_kw: float | None,
    province: str,
    city: str,
    district: str,
    lat: float | None,
    lon: float | None,
    source: str,
    index: _SpatialIndex,
) -> tuple[dict[str, Any] | None, float | None, str]:
    """v9 精确跨信源查重：对称省市区县剥离 + 分期族独立校验 + 跨省误定位核验 + 泛称占位拦截 + 子标段/GEM多期/无分期父子加和防重。"""
    if cap_kw is None or float(cap_kw) <= 0:
        return None, None, ""
    norm_prov = site_forecast._normalize_province(province)
    if not norm_prov:
        return None, None, ""

    c_cap = float(cap_kw)
    c_name = (name or "").strip()
    c_ph = _extract_phase_tags(c_name)
    c_own = _extract_owner_tags(c_name)
    c_geo_bg = _place_core_bigrams(c_name, norm_prov)
    c_site_bg = _site_specific_bigrams(c_name, norm_prov, city, district)
    is_vast = norm_prov in _VAST_PROVINCES
    max_dk_lim = 380.0 if (is_vast and c_cap >= 100_000.0) else 220.0

    # 0) 跨省误定位检查（如「华能北方公司金和新能源48万」被误定位到广东省，实为内蒙古已有 480MW）
    if source in {"wind_tavily", "news_grid"} and c_cap >= 200_000.0 and c_own:
        for clue, exp_prov in _CROSS_PROVINCE_CLUES:
            if clue in c_name and exp_prov != norm_prov:
                for st in index.by_province_type.get((exp_prov, stype), ()):
                    s_cap = float(st.get("capacity_kw") or 0.0)
                    if s_cap > 0 and abs(c_cap - s_cap) / max(c_cap, s_cap) <= 0.02:
                        if c_own & _extract_owner_tags(str(st.get("name") or "")):
                            return st, None, f"跨省误定位重复：与 {exp_prov} 既有同业主同容量场站「{st.get('name', '')}」重合"

    best: dict[str, Any] | None = None
    best_dist: float | None = None
    best_reason = ""
    best_rank = 0
    sub_children: list[tuple[dict[str, Any], set[str], set[str]]] = []
    same_geo_auth_sum = 0.0
    same_geo_auth_sample: dict[str, Any] | None = None
    dedup_prio = {"gem": 90, "nea_jdlk": 85, "nea_license": 75, "nea_backfill": 75, "news_grid": 65, "wind_tavily": 62, "wri": 50, "osm": 40}
    src_prio = dedup_prio.get(source, 30)
    has_cap_in_name = bool(re.search(r"\d+(?:\.\d+)?\s*(?:万千瓦|兆瓦|MW|GW)", c_name, re.I))
    is_base_or_cumulative = ("基地" in c_name) or (not has_cap_in_name)

    for st in index.by_province_type.get((norm_prov, stype), ()):
        s_cap = float(st.get("capacity_kw") or 0.0)
        if s_cap <= 0:
            continue
        s_name = str(st.get("name") or "").strip()
        s_src = str(st.get("source") or "gem")
        s_prio = dedup_prio.get(s_src, 30)
        s_own = _extract_owner_tags(s_name)
        dk: float | None = None
        if lat is not None and lon is not None and st.get("latitude") is not None and st.get("longitude") is not None:
            dk = round(geocode.haversine_km(float(lon), float(lat), float(st["longitude"]), float(st["latitude"])), 2)
            if dk > max_dk_lim:
                continue

        s_geo_bg = _place_core_bigrams(s_name, norm_prov)
        s_site_bg = _site_specific_bigrams(s_name, norm_prov, str(st.get("city") or ""), str(st.get("district") or ""))
        s_ph = _extract_phase_tags(s_name)

        # 累计同地域权威基座容量，用于拦截 >=200MW 无业主/无场址/无分期的泛称占位名（如 盐城海上风电场 / 江苏东台海上风电项目）
        if (
            source in {"wind_tavily", "news_grid"}
            and stype == "wind"
            and c_cap >= 200_000.0
            and not c_own
            and not c_site_bg
            and not c_ph
            and s_src in {"gem", "nea_jdlk"}
            and bool(c_geo_bg & s_geo_bg)
            and (dk is None or dk <= 100.0)
        ):
            same_geo_auth_sum += s_cap
            if same_geo_auth_sample is None:
                same_geo_auth_sample = st

        if c_own and s_own and not (c_own & s_own):
            continue

        # 3a) 直采/快讯子标段或小分期被更大的权威多期/大基地项目包含（如 天山北麓Ⅱ标段 900MW、半岛南U1 450MW、如东二期 250MW、白音华 300MW）
        if source in {"wind_tavily", "news_grid"} and s_prio > src_prio and s_cap > c_cap * 1.10 and not _phases_conflict(c_ph, s_ph):
            if dk is None or dk <= (250.0 if is_vast else 100.0):
                if "标段" in c_name and bool(c_site_bg & s_site_bg) and s_cap >= c_cap * 1.50:
                    return st, dk, f"子标段已包含在权威大项目「{s_name}」（{s_cap / 1000.0:.0f} MW）中"
                if s_src == "gem" and _MULTI_PHASE_GEM_RE.search(s_name) and (
                    (c_site_bg and (c_site_bg & s_site_bg))
                    or (not c_site_bg and c_own and (c_own & s_own) and (c_geo_bg & s_geo_bg))
                ):
                    return st, dk, f"已包含在既有基座多期合计数「{s_name}」（{s_cap / 1000.0:.0f} MW）中"
                if len(c_site_bg & s_site_bg) >= 2 and not c_ph and dk is not None and dk <= 35.0:
                    return st, dk, f"同场址已被更大权威站「{s_name}」（{s_cap / 1000.0:.0f} MW, {dk}km）覆盖"

        # 收集无分期大项目潜在子站（用于父子加和与总包覆盖判重）
        if not c_ph and c_cap >= 400_000.0 and 0 < s_cap < c_cap * 0.92 and (dk is None or dk <= (200.0 if is_vast else 120.0)):
            if (c_site_bg and (c_site_bg & s_site_bg)) or (
                not c_site_bg and is_base_or_cumulative and c_own and (c_own & s_own) and (c_geo_bg & s_geo_bg)
            ):
                sub_children.append((st, s_site_bg, s_geo_bg))

        rank, reason = _match_v8_pair_duplicate(
            c_name=c_name,
            c_cap=c_cap,
            c_src=source,
            c_ph=c_ph,
            c_own=c_own,
            c_geo_bg=c_geo_bg,
            c_site_bg=c_site_bg,
            s_name=s_name,
            s_cap=s_cap,
            s_src=s_src,
            s_ph=s_ph,
            s_own=s_own,
            s_geo_bg=s_geo_bg,
            s_site_bg=s_site_bg,
            dk=dk,
            province=norm_prov,
        )
        if rank > best_rank:
            best_rank = rank
            best = st
            best_dist = dk
            best_reason = reason

    if best is not None:
        return best, best_dist, best_reason

    if same_geo_auth_sample is not None and same_geo_auth_sum >= c_cap * 0.70:
        return (
            same_geo_auth_sample,
            None,
            f"泛称地市风电占位（无业主/无场址/无分期，同区已有基座/建档立卡 {same_geo_auth_sum / 1000.0:.0f} MW）",
        )

    # 3b) 跨源父子容量加和/无分期总项目覆盖分期子项目判重
    if not c_ph and sub_children:
        from itertools import combinations
        site_subs = [(st, sb) for st, sb, _gb in sub_children if c_site_bg and (c_site_bg & sb)]
        for r_sz in range(2, min(5, len(site_subs) + 1)):
            for combo in combinations(site_subs, r_sz):
                tot_c = sum(float(x[0].get("capacity_kw") or 0.0) for x in combo)
                if abs(tot_c - c_cap) / c_cap <= 0.10:
                    common_site = set(c_site_bg)
                    for _st, sb in combo:
                        common_site &= sb
                    if len(common_site) >= 1:
                        names = " + ".join(str(x[0].get("name") or "")[:14] for x in combo[:3])
                        return combo[0][0], None, f"跨源父子重复：装机 {c_cap / 1000.0:.0f} MW 等于库内已有同场址分期（{names}）之和"
        if source in {"wind_tavily", "news_grid"}:
            hi_subs = [
                st for st, _sb, _gb in sub_children
                if dedup_prio.get(str(st.get("source") or "gem"), 30) > src_prio
            ]
            hi_sum = sum(float(st.get("capacity_kw") or 0.0) for st in hi_subs)
            thresh = 0.38 if ("基地" in c_name and c_cap >= 1_000_000.0) else 0.50
            if hi_sum >= c_cap * thresh and (len(hi_subs) >= 2 or (len(hi_subs) == 1 and float(hi_subs[0].get("capacity_kw") or 0.0) >= c_cap * thresh)):
                names = " + ".join(str(st.get("name") or "")[:14] for st in hi_subs[:3])
                return hi_subs[0], None, f"无分期总项目（{c_cap / 1000.0:.0f} MW）与库内既有权威站（{hi_sum / 1000.0:.0f} MW：{names}）重叠"

    return None, None, ""


def _station_match_tokens(
    st: dict[str, Any],
    cache: dict[str, tuple[set[str], set[str], str, set[str], set[str], set[str]]],
) -> tuple[set[str], set[str], str, set[str], set[str], set[str]]:
    sid = str(st.get("id") or "")
    hit = cache.get(sid)
    if hit is not None:
        return hit
    st_name = str(st.get("name") or "")
    st_prov = str(st.get("province") or "")
    st_city = str(st.get("city") or "")
    st_dist = str(st.get("district") or "")
    res = (
        _extract_phase_tags(st_name),
        _jdlk_core_bigrams(st_name, st_prov, st_city, st_dist),
        _name_core(st_name),
        _extract_owner_tags(st_name),
        _site_specific_bigrams(st_name, st_prov, st_city, st_dist),
        _place_core_bigrams(st_name, st_prov),
    )
    if sid:
        cache[sid] = res
    return res


def _find_jdlk_existing_match(
    *,
    code: str,
    name: str,
    stype: str,
    cap_kw: float,
    province: str,
    city: str,
    district: str,
    county_lat: float | None,
    county_lon: float | None,
    index: _SpatialIndex,
    token_cache: dict[str, tuple[set[str], set[str], str, set[str], set[str], set[str]]] | None = None,
) -> tuple[str, dict[str, Any] | None, str]:
    """零 LLM 实体消歧：按建档立卡唯一编码 → 严保不同官方编码独立性 → 同省分期族隔离 + 对称场址词/容量约束 + GEM多期包含 + v9跨源防重。"""
    exact_id = f"nea_jdlk:{code}"
    if exact_id in index.by_id:
        return "duplicate", index.by_id[exact_id], f"建档立卡编码 {code} 已在主库中"

    norm_prov = site_forecast._normalize_province(province)
    if not norm_prov:
        return "new", None, ""

    cache = token_cache if token_cache is not None else {}
    cand_phases = _extract_phase_tags(name)
    cand_bigrams = _jdlk_core_bigrams(name, province, city, district)
    cand_full_core = _name_core(name)
    cand_owners = _extract_owner_tags(name)
    cand_site_bg = _site_specific_bigrams(name, norm_prov, city, district)
    cand_geo_bg = _place_core_bigrams(name, norm_prov)
    cand_chars = set(cand_full_core)
    is_vast = norm_prov in _VAST_PROVINCES
    dist_short = re.sub(r"(?:自治县|自治旗|新区|矿区|林区|特区|区|县|市|旗)$", "", (district or "").strip())
    best_match: dict[str, Any] | None = None
    best_score = 0.0
    best_dist: float | None = None

    for st in index.by_province_type.get((norm_prov, stype), ()):
        st_src = str(st.get("source") or "gem")
        st_name = str(st.get("name") or "")
        st_phases, st_bigrams, st_full_core, st_owners, st_site_bg, st_geo_bg = _station_match_tokens(st, cache)
        # 明确不同分期/标段/分区/编号/海风块（如 一期 vs 二期、A区 vs F区、#1 vs #2）绝不误判为重复
        if _phases_conflict(cand_phases, st_phases):
            continue
        # 明确不同业主绝不误合并
        if cand_owners and st_owners and not (cand_owners & st_owners):
            continue

        st_cap = float(st.get("capacity_kw") or 0.0)
        cap_ratio = (cap_kw / st_cap) if st_cap > 0 else 1.0
        same_cap_tight = st_cap > 0 and abs(cap_kw - st_cap) / max(cap_kw, st_cap) <= 0.08
        same_cap_loose = st_cap > 0 and 0.55 <= cap_ratio <= 1.85

        # 国家能源局不同建档立卡编码代表各自独立批复并网项目（同县多项目共享 0km 县中心坐标），仅在项目名称与装机完全一致时判重
        if st_src == "nea_jdlk":
            if (
                st_cap > 0
                and abs(cap_kw - st_cap) / max(cap_kw, st_cap) <= 0.06
                and (name.strip() == st_name.strip() or (len(cand_full_core) >= 5 and cand_full_core == st_full_core))
            ):
                return (
                    "duplicate",
                    st,
                    f"建档立卡编码 {code} 与库内既有编码项目「{st_name}」完全同名同容量，跳过防重复计容",
                )
            continue

        dist = None
        if county_lat is not None and county_lon is not None and st.get("latitude") is not None and st.get("longitude") is not None:
            dist = geocode.haversine_km(float(county_lon), float(county_lat), float(st["longitude"]), float(st["latitude"]))

        same_owner = bool(cand_owners and st_owners and (cand_owners & st_owners))
        same_county_name = bool(len(dist_short) >= 2 and dist_short in st_name)
        both_distinct_sites = bool(cand_site_bg and st_site_bg and not (cand_site_bg & st_site_bg))

        # GEM 多期合计数包含校验（如 GEM「半岛南U场址等4期 1503.5MW」已覆盖「半岛南U场址一期 450.5MW」）
        if (
            st_src == "gem"
            and _MULTI_PHASE_GEM_RE.search(st_name)
            and st_cap > cap_kw * 1.15
            and (dist is None or dist <= (200.0 if is_vast else 100.0))
            and (
                (cand_site_bg and (cand_site_bg & st_site_bg))
                or (not cand_site_bg and same_owner and bool(cand_geo_bg & st_geo_bg))
            )
        ):
            return (
                "duplicate",
                st,
                f"建档立卡编码 {code} 已包含在既有基座多期合计数「{st_name}」（{st_cap / 1000.0:.1f} MW）中，跳过防重复计容",
            )

        bigram_sim = 0.0
        shared_bigrams = 0
        if cand_bigrams and st_bigrams:
            shared_bigrams = len(cand_bigrams & st_bigrams)
            denom = min(len(cand_bigrams), len(st_bigrams))
            bigram_sim = (shared_bigrams / denom) if denom > 0 else 0.0

        hit_score = 0.0
        if cand_full_core and len(cand_full_core) >= 5 and cand_full_core == st_full_core and 0.45 <= cap_ratio <= 2.5:
            hit_score = 0.95
        elif bigram_sim >= 0.78 and same_cap_loose and not both_distinct_sites and (dist is None or dist <= 80.0):
            hit_score = 0.92 + 0.05 * bigram_sim
        elif same_owner and same_cap_tight and not both_distinct_sites and ((dist is not None and dist <= 35.0) or same_county_name):
            hit_score = 0.88
        elif same_county_name and same_cap_tight and not both_distinct_sites and (dist is not None and dist <= 20.0) and not (cand_owners and st_owners):
            hit_score = 0.86
        elif bigram_sim >= 0.55 and same_cap_loose and not both_distinct_sites and (dist is None or dist <= 55.0):
            hit_score = 0.85 + 0.05 * bigram_sim
        elif dist is not None and dist <= 35.0 and same_cap_tight and not both_distinct_sites and shared_bigrams >= 1:
            hit_score = 0.84
        elif cand_chars and st_full_core and same_cap_loose and not both_distinct_sites and (dist is None or dist <= 35.0):
            st_chars = set(st_full_core)
            inter = len(cand_chars & st_chars)
            union = len(cand_chars | st_chars)
            if union and (inter / union) >= 0.82:
                hit_score = inter / union

        if hit_score > best_score:
            best_score = hit_score
            best_match = st
            best_dist = dist

    if best_match is None:
        x_dup, _x_dist, x_reason = _find_cross_source_duplicate(
            name=name,
            stype=stype,
            cap_kw=cap_kw,
            province=norm_prov,
            city=city,
            district=district,
            lat=county_lat,
            lon=county_lon,
            source="nea_jdlk",
            index=index,
        )
        if x_dup is not None:
            return "duplicate", x_dup, f"建档立卡编码 {code} {x_reason}"
        return "new", None, ""

    old_cap = float(best_match.get("capacity_kw") or 0.0)
    old_prio = SOURCE_PRIORITY.get(str(best_match.get("source") or "gem"), 60)
    dist_txt = f"{best_dist:.1f}km" if best_dist is not None else "同省"
    huge_unrelated_jump = bool(old_cap > 0 and cap_kw >= old_cap * 3.0 and cap_kw >= 200_000.0 and best_score < 0.94)
    if cap_kw >= old_cap * 1.15 and old_cap > 0 and SOURCE_PRIORITY["nea_jdlk"] >= old_prio and not huge_unrelated_jump:
        return (
            "update_capacity",
            best_match,
            f"建档立卡编码 {code} 命中既有场站「{best_match['name']}」（{dist_txt}），官方装机由 {old_cap / 1000.0:.1f} MW 校准扩容至 {cap_kw / 1000.0:.1f} MW",
        )
    if huge_unrelated_jump:
        return "new", None, ""
    return (
        "duplicate",
        best_match,
        f"建档立卡编码 {code} 与库内既有场站「{best_match['name']}」（{old_cap / 1000.0:.1f} MW · {dist_txt}）重合，跳过防重复计容",
    )


async def sync_nea_jdlk(
    trigger_mode: str = "scheduled",
    max_months: int = 36,
    max_baidu_geocodes: int = 600,
    *,
    wind_only: bool = False,
    force_rescan: bool = False,
) -> dict[str, Any]:
    """零 LLM 官方权威直采：自动抓取国家能源局月度《全国新增建档立卡新能源发电项目公告》(.docx/.doc)，
    按项目编码前缀严守集中式风光（PWC/PWS/PWD/PPC）与工商业分布式（PPD）隔离，内嵌 6 位国标县级区划码保底零丢站。"""
    run_id = store.start_sync_run("nea_jdlk", trigger_mode)
    months_scanned = auto_merged = upgraded = excluded = ppd_archived = l1_skipped = baidu_used = 0
    wind_added_mw = solar_added_mw = 0.0
    try:
        distributed_pv.ensure_seeded()
        distributed_pv.ensure_projects_seeded()
        mode_tag = "（风电单口径高精度回捞重扫）" if (wind_only and force_rescan) else ""
        store.append_sync_log(
            run_id,
            "nea_jdlk",
            f"启动国家能源局《建档立卡》月度名录零 LLM 权威直采{mode_tag}（最多扫描 {max_months} 期公告，含 2024-05 至今全量）…",
            "info",
        )
        store.update_sync_run_progress(run_id, message="正在扫描国家能源局月度《新增建档立卡》公告列表…")
        bulletins = await sources.discover_nea_jdlk_links(max_pages=16)
        bulletins = bulletins[: max(1, max_months)]
        store.append_sync_log(
            run_id,
            "nea_jdlk",
            f"共发现 {len(bulletins)} 期国家能源局《建档立卡》月度公告，开始解析 .docx/.doc 表格",
            "info",
        )
        index = _SpatialIndex(site_forecast._all_stations())
        token_cache: dict[str, tuple[set[str], set[str], str, set[str], set[str], set[str]]] = {}

        # 读取各县当前分布式光伏官方容量与已建档有名项目容量，确保 PPD 归档绝不导致任何县出现 named > total
        county_dpv_budget: dict[str, list[float]] = {}
        if not wind_only:
            dpv_counties_payload = distributed_pv.get_counties(limit=0)
            county_dpv_budget = {
                str(c["adcode"]): [float(c.get("distributed_mw") or 0.0), float(c.get("named_project_mw") or 0.0)]
                for c in (dpv_counties_payload.get("counties") or [])
                if c.get("adcode")
            }

        geo_sem = asyncio.Semaphore(6)

        for idx_m, bul in enumerate(bulletins, 1):
            url = bul["url"]
            period = bul.get("period") or ""
            title = bul["title"]
            if not force_rescan and store.is_document_processed(url):
                l1_skipped += 1
                continue
            try:
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=months_scanned,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=f"正在下载解析 {period or title[:16]} 建档立卡官方附件 ({idx_m}/{len(bulletins)})…",
                )
                att: dict[str, Any] = {}
                last_fetch_err: Exception | None = None
                for attempt in range(2):
                    try:
                        att = await sources.fetch_nea_jdlk_attachment(url)
                        last_fetch_err = None
                        break
                    except Exception as ferr:
                        last_fetch_err = ferr
                        if attempt == 0:
                            await asyncio.sleep(1.2)
                if last_fetch_err is not None:
                    raise last_fetch_err
                content = att.get("content") or b""
                filename = str(att.get("filename") or "")
                eff_title = title or str(att.get("title") or f"国家能源局建档立卡公告 {period}")
                if not content:
                    if not force_rescan:
                        store.record_document("nea_jdlk", url, eff_title, extracted_count=0, status="ok", error="公告页未发现 .docx/.doc 附件")
                    continue

                parsed = sources.parse_nea_jdlk_document(
                    content,
                    filename,
                    source_url=str(att.get("bulletin_url") or url),
                    source_title=eff_title,
                )
                cent_items = parsed["centralized"]
                ppd_items = parsed["distributed_ppd"]
                months_scanned += 1

                # 第一阶段：快速本地县码对齐 + 实体消歧，筛出真正全新/需扩容的集中式场站
                pending_new: list[tuple[dict[str, Any], dict[str, Any] | None, str, dict[str, Any] | None, str]] = []
                month_merged = month_upgraded = month_excluded = month_ppd = 0

                for item in cent_items:
                    stype = str(item.get("type") or "")
                    if wind_only and stype != "wind":
                        continue
                    cap_kw = float(item.get("capacity_kw") or 0.0)
                    if cap_kw < dedup.MIN_CAPACITY_KW:
                        month_excluded += 1
                        excluded += 1
                        continue
                    code = str(item.get("project_code") or "")
                    name = str(item.get("name") or "")
                    adcode = str(item.get("adcode") or "")
                    county_meta = distributed_pv.resolve_county_adcode(
                        province=str(item.get("province") or ""),
                        city=str(item.get("city") or ""),
                        county_name=str(item.get("district") or item.get("location_hint") or ""),
                        adcode=adcode,
                    )
                    prov = site_forecast._normalize_province(
                        (county_meta["province"] if county_meta else "") or item.get("province") or ""
                    )
                    city = (county_meta["city"] if county_meta else "") or str(item.get("city") or "")
                    dist = (county_meta["county"] if county_meta else "") or str(item.get("district") or "")
                    c_lat = float(county_meta["lat"]) if county_meta else None
                    c_lon = float(county_meta["lon"]) if county_meta else None

                    action, matched, reason = _find_jdlk_existing_match(
                        code=code,
                        name=name,
                        stype=stype,
                        cap_kw=cap_kw,
                        province=prov,
                        city=city,
                        district=dist,
                        county_lat=c_lat,
                        county_lon=c_lon,
                        index=index,
                        token_cache=token_cache,
                    )
                    if action == "duplicate":
                        month_excluded += 1
                        excluded += 1
                        continue
                    item["province"] = prov
                    item["city"] = city
                    item["district"] = dist
                    pending_new.append((item, county_meta, action, matched, reason))

                # 第二阶段：仅对真正新增场站做并发百度县域内精定位（超配额或未命中直接用国标县中心兜底，零丢站）
                async def _resolve_coord(entry: tuple[dict[str, Any], dict[str, Any] | None, str, dict[str, Any] | None, str]) -> dict[str, Any]:
                    nonlocal baidu_used
                    it, cmeta, act, matched_st, _rsn = entry
                    if act == "update_capacity" and matched_st and matched_st.get("latitude") is not None and matched_st.get("longitude") is not None:
                        return {
                            "latitude": float(matched_st["latitude"]),
                            "longitude": float(matched_st["longitude"]),
                            "province": it["province"] or str(matched_st.get("province") or ""),
                            "city": it["city"] or str(matched_st.get("city") or ""),
                            "district": it["district"] or str(matched_st.get("district") or ""),
                            "precision": str(matched_st.get("coord_precision") or "exact_plant"),
                        }
                    if cmeta is not None:
                        if geocode.baidu_ak() and baidu_used < max_baidu_geocodes:
                            baidu_used += 1
                            async with geo_sem:
                                return await geocode.refine_station_within_county(
                                    name=it["name"],
                                    province=it["province"],
                                    city=it["city"],
                                    district=it["district"],
                                    county_lat=float(cmeta["lat"]),
                                    county_lon=float(cmeta["lon"]),
                                )
                        return {
                            "latitude": round(float(cmeta["lat"]), 6),
                            "longitude": round(float(cmeta["lon"]), 6),
                            "province": it["province"],
                            "city": it["city"],
                            "district": it["district"],
                            "precision": "county_adcode",
                        }
                    # 极少数历史区划代码调整未命中本地县库时，走标准百度地理编码兜底
                    async with geo_sem:
                        return await geocode.geocode_station(
                            name=it["name"],
                            province=it["province"],
                            city=it["city"],
                            district=it["district"],
                            location_hint=str(it.get("location_hint") or ""),
                        )

                coord_results = await asyncio.gather(*(_resolve_coord(e) for e in pending_new)) if pending_new else []
                month_master_recs: list[dict[str, Any]] = []
                month_cand_recs: list[dict[str, Any]] = []

                for (item, _cmeta, action, matched_st, reason), geo_res in zip(pending_new, coord_results):
                    lat = geo_res.get("latitude")
                    lon = geo_res.get("longitude")
                    precision = str(geo_res.get("precision") or "none")
                    prov = site_forecast._normalize_province(item.get("province") or geo_res.get("province") or "")
                    city = str(item.get("city") or geo_res.get("city") or "").strip()
                    dist = str(item.get("district") or geo_res.get("district") or "").strip()
                    cap_kw = float(item["capacity_kw"])
                    stype = str(item["type"])
                    name = str(item["name"])
                    code = str(item["project_code"])

                    # 精定位拿到真实坐标后再做一次 1.2km 空间防重（避免同县内恰好和存量非建档立卡站完全重叠）
                    if action == "new" and lat is not None and lon is not None and precision != "county_adcode":
                        near = index.find_nearby(stype, float(lat), float(lon), prov, name, radius_km=1.2)
                        if near:
                            top = near[0]
                            top_src = str(top.get("source") or "gem")
                            top_phases = _extract_phase_tags(str(top.get("name") or ""))
                            cand_phases = _extract_phase_tags(name)
                            if top_src != "nea_jdlk" and not _phases_conflict(cand_phases, top_phases):
                                top_cap = float(top.get("capacity_kw") or 0.0)
                                if cap_kw >= top_cap * 1.15 and top_cap > 0:
                                    action = "update_capacity"
                                    matched_st = top
                                    reason = f"精定位命中既有场站「{top['name']}」（{top.get('distance_km')}km），装机扩容至 {cap_kw / 1000.0:.1f} MW"
                                else:
                                    action = "duplicate"
                                    reason = f"精定位与既有场站「{top['name']}」（{top.get('distance_km')}km）重合"

                    qualified, exclude_reason = _evaluate_qualification(
                        name=name,
                        evidence=str(item.get("raw_excerpt") or ""),
                        source_title=eff_title,
                        source="nea_jdlk",
                        dedup_action=action,
                        dedup_reason=reason,
                        project_status="operating",
                        stype=stype,
                        cap_kw=cap_kw,
                        lat=lat,
                        lon=lon,
                        province=prov,
                        precision=precision,
                    )
                    if not qualified:
                        month_excluded += 1
                        excluded += 1
                        continue

                    matched_id = str(matched_st["id"]) if matched_st else ""
                    matched_old_cap = float(matched_st.get("capacity_kw") or 0.0) if matched_st else 0.0
                    target_id = matched_id if (action == "update_capacity" and matched_id) else f"nea_jdlk:{code}"
                    eff_cap_kw = max(cap_kw, matched_old_cap) if action == "update_capacity" else cap_kw
                    delta_mw = (eff_cap_kw - matched_old_cap) / 1000.0 if action == "update_capacity" else eff_cap_kw / 1000.0
                    confidence = _score_confidence("nea_jdlk", "operating", eff_cap_kw, precision)

                    master_rec = {
                        "id": target_id,
                        "name": name,
                        "short_name": name[:18],
                        "type": stype,
                        "capacity_kw": eff_cap_kw,
                        "latitude": float(lat),
                        "longitude": float(lon),
                        "province": prov,
                        "city": city,
                        "district": dist,
                        "owner_name": "",
                        "status": "operating",
                        "source": "nea_jdlk",
                        "source_id": code,
                        "source_url": str(item.get("source_url") or url),
                        "source_title": eff_title,
                        "raw_excerpt": str(item.get("raw_excerpt") or ""),
                        "coord_precision": precision,
                        "confidence": confidence,
                    }
                    month_master_recs.append(master_rec)
                    if matched_st is not None and action == "update_capacity":
                        matched_st["capacity_kw"] = eff_cap_kw
                        matched_st["source"] = "nea_jdlk"
                    else:
                        index.add(master_rec)
                    month_cand_recs.append(
                        {
                            "dedup_action": action,
                            "matched_station_id": matched_id,
                            "matched_station_name": str(matched_st.get("name") or "") if matched_st else "",
                            "match_distance_km": None,
                            "name": name,
                            "type": stype,
                            "capacity_kw": eff_cap_kw,
                            "province": prov,
                            "city": city,
                            "district": dist,
                            "location_hint": str(item.get("location_hint") or ""),
                            "latitude": float(lat),
                            "longitude": float(lon),
                            "coord_precision": precision,
                            "owner_name": "",
                            "project_status": "operating",
                            "source": "nea_jdlk",
                            "source_id": code,
                            "source_url": str(item.get("source_url") or url),
                            "source_title": eff_title,
                            "raw_excerpt": str(item.get("raw_excerpt") or ""),
                            "llm_reason": reason or f"国家能源局建档立卡权威名录零 LLM 自动入库（{code}）",
                            "confidence": confidence,
                            "review_status": "auto_merged",
                        }
                    )
                    auto_merged += 1
                    month_merged += 1
                    if action == "update_capacity":
                        upgraded += 1
                        month_upgraded += 1
                    if stype == "wind":
                        wind_added_mw += max(0.0, delta_mw)
                    else:
                        solar_added_mw += max(0.0, delta_mw)

                if month_master_recs or month_cand_recs:
                    store.bulk_upsert_master_and_candidates(month_master_recs, month_cand_recs)

                # 第三阶段：单事务批量归档 PPD 工商业分布式项目（>=0.5MW），严守县级容量不溢出且绝不进集中式主库
                if not wind_only:
                    month_ppd_recs: list[dict[str, Any]] = []
                    for p_item in ppd_items:
                        p_cap_kw = float(p_item.get("capacity_kw") or 0.0)
                        if p_cap_kw < 500.0 or p_cap_kw > 50000.0:
                            continue
                        cmeta = distributed_pv.resolve_county_adcode(
                            province=str(p_item.get("province") or ""),
                            city=str(p_item.get("city") or ""),
                            county_name=str(p_item.get("district") or p_item.get("location_hint") or ""),
                            adcode=str(p_item.get("adcode") or ""),
                        )
                        if not cmeta:
                            continue
                        ad = str(cmeta["adcode"])
                        budget = county_dpv_budget.get(ad)
                        p_mw = p_cap_kw / 1000.0
                        if budget is None or (budget[1] + p_mw) > budget[0] * 0.98:
                            continue
                        budget[1] += p_mw
                        p_name = str(p_item["name"]).strip()[:140]
                        p_code = str(p_item["project_code"])
                        month_ppd_recs.append(
                            {
                                "id": f"dpv_nea_jdlk:{p_code}",
                                "name": p_name,
                                "capacity_kw": round(p_cap_kw, 1),
                                "latitude": round(float(cmeta["lat"]), 5),
                                "longitude": round(float(cmeta["lon"]), 5),
                                "adcode": ad,
                                "province": cmeta["province"],
                                "city": cmeta["city"],
                                "county": cmeta["county"],
                                "category": distributed_pv.classify_distributed_category(p_name, eff_title),
                                "coord_precision": "county_adcode",
                                "owner_name": "",
                                "source": "nea_jdlk",
                                "source_id": p_code,
                                "source_url": str(p_item.get("source_url") or url)[:500],
                                "source_title": eff_title[:200],
                                "raw_excerpt": str(p_item.get("raw_excerpt") or "")[:500],
                            }
                        )
                    if month_ppd_recs:
                        inserted_ppd = store.bulk_seed_distributed_pv_projects(month_ppd_recs)
                        month_ppd += inserted_ppd
                        ppd_archived += inserted_ppd

                if (month_merged > 0 or month_ppd > 0) and (months_scanned % 10 == 0 or idx_m == len(bulletins)):
                    site_forecast.reload_station_catalog()

                if not force_rescan:
                    store.record_document(
                        "nea_jdlk",
                        url,
                        eff_title,
                        extracted_count=month_merged + month_ppd,
                        status="ok",
                    )
                store.append_sync_log(
                    run_id,
                    "nea_jdlk",
                    f"✓ [{period or '月度'}] 集中式入库 +{month_merged}（含扩容 {month_upgraded}）/ 去重跳过 {month_excluded}"
                    + (f" / 分布式独立归档 +{month_ppd}" if month_ppd else "")
                    + f" · 累计净增风电 +{wind_added_mw / 1000.0:.2f} GW · 光伏 +{solar_added_mw / 1000.0:.2f} GW",
                    "ok" if month_merged > 0 else "info",
                )
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=months_scanned,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=(
                        f"已处理 {months_scanned} 期建档立卡（跳过已读 {l1_skipped} 期）· "
                        f"入库 +{auto_merged}（风 +{wind_added_mw / 1000.0:.2f}GW / 光 +{solar_added_mw / 1000.0:.2f}GW）"
                    ),
                )
            except Exception as err:
                if not force_rescan:
                    store.record_document("nea_jdlk", url, title, status="error", error=str(err))
                store.append_sync_log(
                    run_id,
                    "nea_jdlk",
                    f"解析异常 · [{period or _short_text(title, 20)}]：{str(err)[:110]}",
                    "error",
                )

        if auto_merged > 0 or ppd_archived > 0:
            site_forecast.reload_station_catalog()
        msg = (
            f"扫描 {len(bulletins)} 期国家能源局《建档立卡》公告，新解析 {months_scanned} 期（跳过已读 {l1_skipped} 期 · 零 LLM 消耗）："
            f"集中式入库 +{auto_merged} 座（含扩容 {upgraded} · 净增风电 +{wind_added_mw / 1000.0:.2f} GW / 集中光伏 +{solar_added_mw / 1000.0:.2f} GW），"
            f"去重排除 {excluded} 座"
            + (f"，独立归档分布式有名项目 +{ppd_archived} 座" if ppd_archived else "")
        )
        store.finish_sync_run(run_id, "ok", months_scanned, 0, auto_merged, 0, excluded, msg)
        store.append_sync_log(run_id, "nea_jdlk", f"任务完成：{msg}", "ok")
        return {
            "ok": True,
            "source": "nea_jdlk",
            "docs_scanned": months_scanned,
            "llm_calls": 0,
            "auto_merged": auto_merged,
            "upgraded": upgraded,
            "excluded": excluded,
            "ppd_archived": ppd_archived,
            "wind_added_gw": round(wind_added_mw / 1000.0, 2),
            "solar_added_gw": round(solar_added_mw / 1000.0, 2),
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", months_scanned, 0, auto_merged, 0, excluded, str(exc))
        store.append_sync_log(run_id, "nea_jdlk", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "nea_jdlk", "message": str(exc)}


async def sync_nea_backfill(trigger_mode: str = "manual", max_docs: int = 1400, max_pages: int = 30) -> dict[str, Any]:
    """覆盖全国 18 局/办的历史许可公告深翻回溯任务（每局最多 30 页/160 篇，华北/东北/新疆/山东/江苏/山西/云南/河南/浙江自动深翻至 60 页，含多表 0-Token 直解与扫描 PDF 识图）。"""
    store.unlock_upgraded_bureaus_v5_once()
    store.unlock_upgraded_bureaus_v6_once()
    return await sync_nea_licenses(
        trigger_mode=trigger_mode,
        max_docs=max_docs,
        max_pages=max_pages,
        max_per_feed=160,
        source_tag="nea_backfill",
    )


async def sync_wind_tavily(
    trigger_mode: str = "scheduled",
    max_queries: int = 140,
    max_docs: int = 680,
    portal_max_pages: int = 90,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """风电单口径 95%+ 缺口自动补扫：免费垂直风电门户深翻（北极星风电项目/要闻/海风 + 中电新闻网 + 世纪新能源）+ Tavily 11-Key 池央企/EPC/地市精准直采，8 路并发提取 + 140km 跨源与父子加和防重 + 国标县码/海风地市保底。"""
    store.unlock_wind_tavily_v1_once()
    run_id = store.start_sync_run("wind_tavily", trigger_mode)
    docs_scanned = llm_calls = auto_merged = excluded = dedup_saved = l1_skipped = tavily_queries = 0
    wind_added_mw = 0.0
    try:
        if not llm_client.get_llm_config()["configured"]:
            msg = "未配置大模型环境变量，跳过风电缺口全网直采"
            store.finish_sync_run(run_id, "skipped", 0, 0, 0, 0, 0, msg)
            store.append_sync_log(run_id, "wind_tavily", msg, "warn")
            return {"ok": False, "source": "wind_tavily", "message": msg}

        store.append_sync_log(
            run_id,
            "wind_tavily",
            f"启动风电缺口全自动补扫（风电门户深翻 {portal_max_pages} 页 + Tavily 11-Key 池 {max_queries} 次检索 · 8 路并发上限 {max_docs} 篇）…",
            "info",
        )
        store.update_sync_run_progress(run_id, message="正在并发扫描北极星风电/海上风电与 Tavily 分省风电并网清单…")
        portal_links, tavily_res = await asyncio.gather(
            sources.discover_wind_portal_links(max_pages=portal_max_pages, max_links=max(240, max_docs * 2)),
            sources.discover_tavily_wind_gap_links(
                max_queries=max_queries,
                force_refresh=force_refresh,
            ),
        )
        tavily_links, tavily_queries = tavily_res if isinstance(tavily_res, tuple) else ([], 0)
        links = sources._interleave_buckets(
            [b for b in (tavily_links, portal_links) if b],
            max_total=max(1, max_docs * 3),
        )
        index = _SpatialIndex(site_forecast._all_stations())

        # 先执行零 HTTP / 零 LLM 的 L1 已读 + L3 标题事件签名预筛，把并发额度全部留给全新风电并网报道
        pending_items: list[dict[str, str]] = []
        for item in links:
            if len(pending_items) >= max_docs:
                break
            url = item["url"]
            title = item["title"]
            if store.is_document_processed(url):
                l1_skipped += 1
                continue
            title_ev = dedup.extract_event_signature(title)
            if title_ev:
                dup_t = store.find_duplicate_document(event_sig=title_ev)
                if dup_t:
                    dedup_saved += 1
                    store.record_document(
                        "wind_tavily",
                        url,
                        title,
                        extracted_count=0,
                        status="ok",
                        error=f"L3 跨媒体同风电项目重复跳过：{dup_t['title'][:32]}",
                        event_sig=title_ev["sig_str"],
                    )
                    continue
                cat_hit = _event_exists_in_catalog(title_ev, index)
                if cat_hit:
                    dedup_saved += 1
                    store.record_document(
                        "wind_tavily",
                        url,
                        title,
                        extracted_count=0,
                        status="ok",
                        error=f"L3 库内已有同风电项目「{cat_hit['name'][:24]}」跳过",
                        event_sig=title_ev["sig_str"],
                    )
                    continue
            pending_items.append(item)

        store.append_sync_log(
            run_id,
            "wind_tavily",
            f"发现 {len(links)} 篇风电并网候选（Tavily {len(tavily_links)} 篇/{tavily_queries} 次 · 风电门户 {len(portal_links)} 篇），"
            f"L1/L3 预筛跳过 {l1_skipped + dedup_saved} 篇，启动 8 路并发解析 {len(pending_items)} 篇全新报道",
            "info",
        )

        worker_sem = asyncio.Semaphore(8)
        state_lock = asyncio.Lock()
        quota_hit = False
        quota_msg = ""

        async def _handle_one(item: dict[str, str]) -> None:
            nonlocal docs_scanned, llm_calls, auto_merged, excluded, dedup_saved, wind_added_mw, quota_hit, quota_msg
            if quota_hit:
                return
            url = item["url"]
            title = item["title"]
            media = item.get("media") or "全网风电"
            prov_hint = item.get("province_hint") or ""
            fallback_text = str(item.get("fallback_text") or "")

            async with worker_sem:
                if quota_hit:
                    return
                try:
                    doc_text = ""
                    eff_title = title
                    used_fallback = False
                    try:
                        doc = await sources.fetch_document_rich(url, timeout=16.0, max_attachments=2, max_scan_pages=0)
                        doc_text = str(doc.get("text") or "")
                        if doc.get("title"):
                            eff_title = sources.clean_article_title(str(doc["title"])) or title
                    except Exception:
                        doc_text = ""

                    # 若直抓遇 403/WAF 或正文过短，自动无缝回落至 Tavily raw_content/snippet 原文
                    if len(doc_text.strip()) < 120 and len(fallback_text.strip()) >= 40:
                        doc_text = fallback_text
                        used_fallback = True
                    if len(doc_text.strip()) < 40:
                        async with state_lock:
                            docs_scanned += 1
                            store.record_document("wind_tavily", url, eff_title, extracted_count=0, status="ok", error="正文过短跳过")
                        return

                    clean_body = doc_text
                    if not used_fallback:
                        trimmed = sources.extract_news_main_body(doc_text, title=eff_title)
                        if len(trimmed.strip()) >= 120:
                            clean_body = trimmed

                    ch = dedup.content_sha256(clean_body)
                    sh = dedup.simhash_to_hex(dedup.simhash64(clean_body))
                    ev = dedup.extract_event_signature(eff_title, clean_body)
                    ev_str = ev["sig_str"] if ev else ""

                    async with state_lock:
                        if quota_hit:
                            return
                        dup = store.find_duplicate_document(content_hash=ch, simhash_hex=sh, event_sig=ev)
                        if dup:
                            dedup_saved += 1
                            store.record_document(
                                "wind_tavily",
                                url,
                                eff_title,
                                extracted_count=0,
                                status="ok",
                                error=f"{dup['layer']} 重复/洗稿报道跳过",
                                content_hash=ch,
                                simhash_hex=sh,
                                event_sig=ev_str,
                            )
                            return
                        if ev:
                            cat_body = _event_exists_in_catalog(ev, index)
                            if cat_body:
                                dedup_saved += 1
                                store.record_document(
                                    "wind_tavily",
                                    url,
                                    eff_title,
                                    extracted_count=0,
                                    status="ok",
                                    error=f"L3 库内已有「{cat_body['name'][:24]}」跳过",
                                    content_hash=ch,
                                    simhash_hex=sh,
                                    event_sig=ev_str,
                                )
                                return
                        if not sources.has_capacity_signal(f"{eff_title}\n{clean_body}"):
                            dedup_saved += 1
                            store.record_document(
                                "wind_tavily",
                                url,
                                eff_title,
                                extracted_count=0,
                                status="ok",
                                error="正文无具体容量信息跳过",
                                content_hash=ch,
                                simhash_hex=sh,
                                event_sig=ev_str,
                            )
                            return
                        docs_scanned += 1
                        cur_idx = docs_scanned
                        store.append_sync_log(
                            run_id,
                            "wind_tavily",
                            f"AI 解析 ({cur_idx}/{len(pending_items)}) · [{media}] {_short_text(eff_title, 42)}",
                            "info",
                        )

                    extracted = await llm_client.extract_stations_from_text(
                        title=eff_title,
                        text=clean_body,
                        source_hint=(
                            f"风电并网/投产报道（{media} {prov_hint} · 仅提取中国境内 ≥ 5 MW 已并网/送电/投产风电场，"
                            "忽略光伏、未并网的核准/吊装/开工/招标项目及海外项目）"
                        ),
                    )
                    # 严守本通道仅收录在运集中式/分散式风电（>=5MW），不重复碰光伏防虚增
                    wind_only = [
                        r for r in extracted
                        if str(r.get("type") or "").strip().lower() == "wind"
                        and str(r.get("status") or "operating").strip().lower() == "operating"
                    ]
                    wind_only, dropped_parents = dedup.filter_parent_child_duplicates(wind_only, cap_key="capacity_mw")

                    async with state_lock:
                        llm_calls += 1
                        if dropped_parents:
                            excluded += len(dropped_parents)
                        doc_merged = 0
                        for raw in wind_only:
                            if prov_hint and not str(raw.get("province") or "").strip():
                                raw["province"] = prov_hint
                            cand_payload = {
                                "name": raw["name"],
                                "type": "wind",
                                "capacity_mw": raw.get("capacity_mw"),
                                "capacity_kw": raw.get("capacity_kw"),
                                "province": raw.get("province", ""),
                                "city": raw.get("city", ""),
                                "district": raw.get("district", ""),
                                "location_hint": raw.get("location_hint", ""),
                                "owner_name": raw.get("owner_name", ""),
                                "project_status": "operating",
                                "source": "wind_tavily",
                                "source_id": "",
                                "source_url": url,
                                "source_title": eff_title,
                                "raw_excerpt": raw.get("evidence", ""),
                            }
                            status, detail = await _process_candidate_record(
                                cand_payload,
                                index=index,
                                allow_auto_merge=True,
                                use_llm_disambig=False,
                            )
                            _log_candidate_result(run_id, "wind_tavily", cand_payload, status, detail)
                            if status == "auto_merged":
                                auto_merged += 1
                                doc_merged += 1
                                cap_mw = float(detail.get("capacity_mw") or 0.0)
                                wind_added_mw += max(0.0, cap_mw)
                            else:
                                excluded += 1

                        if doc_merged > 0:
                            site_forecast.reload_station_catalog()
                        store.record_document(
                            "wind_tavily",
                            url,
                            eff_title,
                            extracted_count=doc_merged,
                            status="ok",
                            content_hash=ch,
                            simhash_hex=sh,
                            event_sig=ev_str,
                        )
                        store.update_sync_run_progress(
                            run_id,
                            docs_scanned=docs_scanned,
                            llm_calls=llm_calls,
                            auto_merged=auto_merged,
                            skipped=excluded,
                            message=(
                                f"已解析 {docs_scanned}/{len(pending_items)} 篇风电报道（Tavily {tavily_queries} 次）· "
                                f"新入库 +{auto_merged} 座（+{wind_added_mw / 1000.0:.2f} GW）"
                            ),
                        )
                except llm_client.LlmQuotaExceededError as qerr:
                    async with state_lock:
                        if not quota_hit:
                            quota_hit = True
                            quota_msg = str(qerr)
                            store.append_sync_log(run_id, "wind_tavily", f"触达每日大模型配额上限，提前保存进度：{qerr}", "warn")
                except Exception as err:
                    async with state_lock:
                        store.record_document("wind_tavily", url, title, status="error", error=str(err))
                        store.append_sync_log(
                            run_id,
                            "wind_tavily",
                            f"解析异常 · [{media}] {_short_text(title, 26)}：{str(err)[:90]}",
                            "error",
                        )

        await asyncio.gather(*(_handle_one(it) for it in pending_items))

        if auto_merged > 0:
            site_forecast.reload_station_catalog()
        msg = (
            f"风电缺口补扫完成：Tavily {tavily_queries} 次检索 + 风电门户深翻发现 {len(links)} 篇，新解析 {docs_scanned} 篇"
            f"（跳过已读 {l1_skipped} · 防重省流 {dedup_saved} · AI {llm_calls} 次）："
            f"自动入库风电 +{auto_merged} 座（净增 +{wind_added_mw / 1000.0:.2f} GW），去重/排除 {excluded} 座"
        )
        if quota_hit and quota_msg:
            msg = f"{msg}（配额熔断：{quota_msg}）"
        store.finish_sync_run(run_id, "partial" if quota_hit else "ok", docs_scanned, llm_calls, auto_merged, 0, excluded, msg)
        store.append_sync_log(run_id, "wind_tavily", f"任务完成：{msg}", "ok" if not quota_hit else "warn")
        return {
            "ok": True,
            "source": "wind_tavily",
            "docs_scanned": docs_scanned,
            "tavily_queries": tavily_queries,
            "llm_calls": llm_calls,
            "auto_merged": auto_merged,
            "excluded": excluded,
            "wind_added_gw": round(wind_added_mw / 1000.0, 2),
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", docs_scanned, llm_calls, auto_merged, 0, excluded, str(exc))
        store.append_sync_log(run_id, "wind_tavily", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "wind_tavily", "message": str(exc)}


async def sync_grid_news(trigger_mode: str = "scheduled", max_docs: int = 320, max_pages: int = 16) -> dict[str, Any]:
    """并发采集多路高产行业媒体风光并网/投产快讯，经 L1-L3 四层防重后仅对全新项目调用 LLM 抽取入库。"""
    run_id = store.start_sync_run("news_grid", trigger_mode)
    docs_scanned = llm_calls = auto_merged = excluded = dedup_saved = l1_skipped = 0
    try:
        if not llm_client.get_llm_config()["configured"]:
            msg = "未配置大模型环境变量，跳过行业并网快讯解析"
            store.finish_sync_run(run_id, "skipped", 0, 0, 0, 0, 0, msg)
            store.append_sync_log(run_id, "news_grid", msg, "warn")
            return {"ok": False, "source": "news_grid", "message": msg}

        store.append_sync_log(
            run_id,
            "news_grid",
            f"启动行业并网快讯采集（{len(sources.NEWS_GRID_FEEDS)} 个行业媒体 · 最多 {max_pages} 页 · 单次上限 {max_docs} 篇）…",
            "info",
        )
        store.update_sync_run_progress(
            run_id,
            message=f"正在并发扫描 {len(sources.NEWS_GRID_FEEDS)} 个行业媒体并网快讯列表…",
        )
        links = await sources.discover_grid_news_links(max_links=600, max_pages=max_pages)
        store.append_sync_log(
            run_id,
            "news_grid",
            f"共发现 {len(links)} 篇快讯链接，开始 L1–L3 去重与 AI 抽取",
            "info",
        )
        store.update_sync_run_progress(run_id, message=f"发现 {len(links)} 篇快讯，开始 L1–L3 防重与解析…")
        index = _SpatialIndex(site_forecast._all_stations())
        for link_idx, link in enumerate(links, 1):
            if docs_scanned >= max_docs:
                break
            url = link["url"]
            media = str(link.get("media") or "行业媒体")
            # L1 规范化 URL 去重
            if store.is_document_processed(url):
                l1_skipped += 1
                continue

            # L3 标题级事件签名快筛（零 HTTP、零 LLM 拦截跨媒体重复报道）
            title_ev = dedup.extract_event_signature(link["title"])
            if title_ev:
                dup_title = store.find_duplicate_document(event_sig=title_ev)
                if dup_title:
                    dedup_saved += 1
                    store.record_document(
                        "news_grid",
                        url,
                        link["title"],
                        extracted_count=0,
                        status="ok",
                        error=f"L3 跨媒体同项目重复报道（跳过不耗配额：{dup_title['title'][:36]}）",
                        event_sig=title_ev["sig_str"],
                    )
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"防重省流（L3 跨媒体）· [{media}] {_short_text(link['title'])}",
                        "skip",
                    )
                    continue
                cat_hit = _event_exists_in_catalog(title_ev, index)
                if cat_hit:
                    dedup_saved += 1
                    store.record_document(
                        "news_grid",
                        url,
                        link["title"],
                        extracted_count=0,
                        status="ok",
                        error=f"L3 库内已有同省同容量场站「{cat_hit['name'][:24]}」（跳过不耗配额）",
                        event_sig=title_ev["sig_str"],
                    )
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"防重省流（L3 库内已有）· [{media}] {_short_text(link['title'])}",
                        "skip",
                    )
                    continue

            try:
                page_title, raw_text, _ = await sources.fetch_webpage_text(url)
                title = sources.clean_article_title(link["title"] or page_title)
                clean_text = sources.extract_news_main_body(raw_text, title=title)
                if len(clean_text) < 100 or not sources.has_capacity_signal(clean_text):
                    store.record_document("news_grid", url, title, extracted_count=0, status="ok", error="正文无具体容量信息")
                    continue

                # L2 清洗正文哈希 + 64位 SimHash + L3 正文事件签名联合判重
                ch = dedup.content_sha256(clean_text)
                sh = dedup.simhash_to_hex(dedup.simhash64(clean_text))
                ev = title_ev or dedup.extract_event_signature(title, clean_text)
                ev_str = ev["sig_str"] if ev else ""
                dup = store.find_duplicate_document(content_hash=ch, simhash_hex=sh, event_sig=ev)
                if dup:
                    dedup_saved += 1
                    store.record_document(
                        "news_grid",
                        url,
                        title,
                        extracted_count=0,
                        status="ok",
                        error=f"{dup['layer']} 重复/洗稿报道（跳过不耗配额：{dup['title'][:36]}）",
                        content_hash=ch,
                        simhash_hex=sh,
                        event_sig=ev_str,
                    )
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"防重省流（{dup['layer']}）· [{media}] {_short_text(title)}",
                        "skip",
                    )
                    continue

                cat_hit_body = _event_exists_in_catalog(ev, index) if ev and not title_ev else None
                if cat_hit_body:
                    dedup_saved += 1
                    store.record_document(
                        "news_grid",
                        url,
                        title,
                        extracted_count=0,
                        status="ok",
                        error=f"L3 库内已有同场站「{cat_hit_body['name'][:24]}」（跳过不耗配额）",
                        content_hash=ch,
                        simhash_hex=sh,
                        event_sig=ev_str,
                    )
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"防重省流（L3 库内已有）· [{media}] {_short_text(title)}",
                        "skip",
                    )
                    continue

                docs_scanned += 1
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=f"AI 解析中 ({docs_scanned}/{max_docs}) · [{media}] {_short_text(title, 26)}",
                )
                store.append_sync_log(
                    run_id,
                    "news_grid",
                    f"AI 解析 ({docs_scanned}/{max_docs}) · [{media}] {_short_text(title)}",
                    "info",
                )
                extracted = await llm_client.extract_stations_from_text(
                    title=title,
                    text=clean_text,
                    source_hint=f"{media}风电/光伏并网投产报道（仅提取中国境内 ≥ 5 MW 已并网/送电/投产场站，忽略规划/在建/招标/海外项目）",
                )
                llm_calls += 1
                extracted, dropped_parents = dedup.filter_parent_child_duplicates(extracted)
                for dp in dropped_parents:
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"防父子重复 · 折叠汇总项目「{_short_text(str(dp.get('name') or ''), 32)}」（{dp.get('capacity_mw')} MW），保留同文子场站",
                        "skip",
                    )
                if not extracted:
                    store.append_sync_log(
                        run_id,
                        "news_grid",
                        f"无 ≥5MW 已并网风光场站 · [{media}] {_short_text(title)}",
                        "skip",
                    )
                doc_merged = 0
                for item in extracted:
                    item.update(
                        {
                            "source": "news_grid",
                            "source_url": url,
                            "source_title": title,
                            "project_status": item.get("status") or "operating",
                        }
                    )
                    outcome, info = await _process_candidate_record(item, index, allow_auto_merge=True, use_llm_disambig=True)
                    llm_calls += int(info.get("llm_calls") or 0)
                    _log_candidate_result(run_id, "news_grid", item, outcome, info)
                    if outcome == "auto_merged":
                        auto_merged += 1
                        doc_merged += 1
                    else:
                        excluded += 1
                if doc_merged > 0:
                    site_forecast.reload_station_catalog()
                store.record_document(
                    "news_grid",
                    url,
                    title,
                    extracted_count=len(extracted),
                    status="ok",
                    content_hash=ch,
                    simhash_hex=sh,
                    event_sig=ev_str,
                )
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=auto_merged,
                    skipped=excluded,
                    message=(
                        f"进度 {link_idx}/{len(links)} · 已解析 {docs_scanned}/{max_docs} 篇"
                        f"（入库 +{auto_merged} / 排除 {excluded} / 防重省流 {dedup_saved + l1_skipped}）"
                    ),
                )
            except llm_client.LlmQuotaExceededError as qerr:
                store.finish_sync_run(run_id, "partial", docs_scanned, llm_calls, auto_merged, 0, excluded, str(qerr))
                store.append_sync_log(run_id, "news_grid", f"触发每日配额熔断：{qerr}", "warn")
                if auto_merged > 0:
                    site_forecast.reload_station_catalog()
                return {"ok": True, "source": "news_grid", "message": str(qerr), "auto_merged": auto_merged, "excluded": excluded}
            except Exception as err:
                store.record_document("news_grid", url, link["title"], status="error", error=str(err))
                store.append_sync_log(
                    run_id,
                    "news_grid",
                    f"解析异常 · [{media}] {_short_text(link['title'])}：{str(err)[:110]}",
                    "error",
                )

        if auto_merged > 0:
            site_forecast.reload_station_catalog()
        msg = (
            f"扫描 {len(sources.NEWS_GRID_FEEDS)} 媒体发现 {len(links)} 篇并网快讯，新解析 {docs_scanned} 篇"
            f"（防重省流 {dedup_saved} 篇 · 跳过已读 {l1_skipped} 篇）："
            f"自动入库 {auto_merged}，自动排除 {excluded}"
        )
        store.finish_sync_run(run_id, "ok", docs_scanned, llm_calls, auto_merged, 0, excluded, msg)
        store.append_sync_log(run_id, "news_grid", f"任务完成：{msg}", "ok")
        return {
            "ok": True,
            "source": "news_grid",
            "docs_scanned": docs_scanned,
            "llm_calls": llm_calls,
            "auto_merged": auto_merged,
            "excluded": excluded,
            "dedup_saved": dedup_saved,
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", docs_scanned, llm_calls, auto_merged, 0, excluded, str(exc))
        store.append_sync_log(run_id, "news_grid", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "news_grid", "message": str(exc)}


async def sync_nea_stats(trigger_mode: str = "scheduled") -> dict[str, Any]:
    run_id = store.start_sync_run("nea_stats", trigger_mode)
    docs_scanned = llm_calls = updated = 0
    try:
        # 始终确保独立 31 省分布式光伏基线已就绪（与集中式场站严格隔离）
        distributed_pv.ensure_seeded()
        if not llm_client.get_llm_config()["configured"]:
            msg = "未配置大模型环境变量，跳过国家能源局统计通稿解析（已保留 31 省分布式光伏官方基线）"
            store.finish_sync_run(run_id, "skipped", 0, 0, 0, 0, 0, msg)
            store.append_sync_log(run_id, "nea_stats", msg, "warn")
            return {"ok": False, "source": "nea_stats", "message": msg}

        store.append_sync_log(run_id, "nea_stats", "开始检查国家能源局全国电力统计通稿与各省分布式光伏建设情况…", "info")
        store.update_sync_run_progress(run_id, message="正在扫描国家能源局月度/季度统计通稿…")
        links = await sources.discover_nea_stats_links(max_links=5)
        for link in links:
            url = link["url"]
            if store.is_document_processed(url):
                continue
            docs_scanned += 1
            try:
                page_title, clean_text, _ = await sources.fetch_webpage_text(url)
                title = link["title"] or page_title
                store.append_sync_log(run_id, "nea_stats", f"AI 提取统计口径：{_short_text(title)}", "info")
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=updated,
                    message=f"正在解析能源局统计通稿：{_short_text(title, 28)}",
                )
                doc_updated = 0
                # 季度/年度《光伏发电建设情况》通常以 PNG 统计表发布全国 31 省集中式/分布式/户用明细，优先识图提取
                if "光伏发电建设情况" in title:
                    img_url = await sources.fetch_page_table_image_data_url(url)
                    if img_url:
                        dpv_parsed = await llm_client.extract_distributed_pv_table_from_image(title, img_url)
                        llm_calls += 1
                        dpv_period = str(dpv_parsed.get("period") or "").strip()
                        dpv_provs = dpv_parsed.get("provinces") or []
                        if dpv_period and re.match(r"^\d{4}-\d{2}$", dpv_period) and len(dpv_provs) >= 25:
                            norm_rows = []
                            for r in dpv_provs:
                                if not isinstance(r, dict):
                                    continue
                                prov = site_forecast._normalize_province(r.get("province"))
                                if not prov:
                                    continue
                                norm_rows.append({**r, "province": prov})
                            if len(norm_rows) >= 25:
                                written = store.upsert_distributed_pv_provinces(
                                    dpv_period,
                                    norm_rows,
                                    source_title=title,
                                    source_url=url,
                                )
                                doc_updated += written
                                updated += written
                                tot_d = sum(float(x.get("distributed_pv_gw") or 0) for x in norm_rows)
                                store.append_sync_log(
                                    run_id,
                                    "nea_stats",
                                    f"✓ 已独立更新 {dpv_period} 全国 {written} 省分布式光伏台账（合计 {tot_d:.2f} GW）",
                                    "ok",
                                )
                if doc_updated == 0:
                    parsed = await llm_client.extract_nea_stats_from_text(title, clean_text)
                    llm_calls += 1
                    period = str(parsed.get("period") or "").strip()
                    if period and re.match(r"^\d{4}-\d{2}$", period):
                        nat = parsed.get("national")
                        if isinstance(nat, dict) and (nat.get("wind_gw") or nat.get("solar_gw")):
                            store.upsert_calibration(
                                period=period,
                                scope="national",
                                wind_gw=nat.get("wind_gw"),
                                solar_gw=nat.get("solar_gw"),
                                distributed_solar_gw=nat.get("distributed_solar_gw"),
                                source_url=url,
                                source_title=title,
                            )
                            doc_updated += 1
                            updated += 1
                        for item in parsed.get("provinces") or []:
                            if not isinstance(item, dict) or not item.get("province"):
                                continue
                            prov = site_forecast._normalize_province(item.get("province"))
                            if prov and (item.get("wind_gw") or item.get("solar_gw")):
                                store.upsert_calibration(
                                    period=period,
                                    scope=prov,
                                    wind_gw=item.get("wind_gw"),
                                    solar_gw=item.get("solar_gw"),
                                    distributed_solar_gw=item.get("distributed_solar_gw"),
                                    source_url=url,
                                    source_title=title,
                                )
                                doc_updated += 1
                                updated += 1
                store.record_document("nea_stats", url, title, extracted_count=doc_updated, status="ok")
            except Exception as err:
                store.record_document("nea_stats", url, link["title"], status="error", error=str(err))
                store.append_sync_log(run_id, "nea_stats", f"统计通稿解析异常：{str(err)[:110]}", "error")

        msg = f"检查国家能源局统计公告 {len(links)} 篇，新解析 {docs_scanned} 篇，更新校准/分布式记录 {updated} 条"
        store.finish_sync_run(run_id, "ok", docs_scanned, llm_calls, updated, 0, 0, msg)
        store.append_sync_log(run_id, "nea_stats", f"任务完成：{msg}", "ok")
        return {"ok": True, "source": "nea_stats", "docs_scanned": docs_scanned, "updated": updated, "message": msg}
    except Exception as exc:
        store.finish_sync_run(run_id, "error", docs_scanned, llm_calls, updated, 0, 0, str(exc))
        store.append_sync_log(run_id, "nea_stats", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "nea_stats", "message": str(exc)}


_WARNING_SEVERITY = {"": 0, "green": 1, "yellow": 2, "red": 3}


async def sync_distributed_counties(
    trigger_mode: str = "scheduled",
    max_docs: int = 120,
    force_tavily: bool = False,
) -> dict[str, Any]:
    """四通道全自动采集全国省/市/县级分布式光伏承载力预警（红/黄/绿）、可开放容量及已并网容量，多模态 AI 抽表并精确落位到 6 位行政区划码。"""
    run_id = store.start_sync_run("distributed_county", trigger_mode)
    docs_scanned = llm_calls = counties_updated = unmatched_total = dedup_saved = l1_skipped = fallback_used = 0
    try:
        distributed_pv.ensure_seeded()
        distributed_pv.ensure_projects_seeded()
        if not llm_client.get_llm_config()["configured"]:
            msg = "未配置大模型环境变量，跳过县级分布式光伏承载力自动解析"
            store.finish_sync_run(run_id, "skipped", 0, 0, 0, 0, 0, msg)
            store.append_sync_log(run_id, "distributed_county", msg, "warn")
            return {"ok": False, "source": "distributed_county", "message": msg}

        # 动态按「低覆盖率 × 高分布式装机」对 31 省排序，优先让 Tavily 补齐山东/河南/安徽/湖北等缺口大省
        dpv_ov = distributed_pv.get_overview()
        prov_scores: list[tuple[float, str]] = []
        for p in dpv_ov.get("provinces") or []:
            cnt = max(1, int(p.get("county_count") or 1))
            aligned = int(p.get("measured_county_count") or 0) + int(p.get("calibrated_county_count") or 0)
            missing_ratio = max(0.0, 1.0 - aligned / float(cnt))
            gw = float(p.get("distributed_pv_gw") or 0.0)
            prov_scores.append((missing_ratio * (gw + 2.0), str(p["province"])))
        prov_scores.sort(key=lambda x: x[0], reverse=True)
        priority_provs = [p for _sc, p in prov_scores]

        tv_status = tavily_pool.get_tavily_pool_status()
        tv_desc = (
            f" · Tavily 密钥池 {tv_status['healthy_keys']}/{tv_status['total_keys']} 可用"
            if tv_status["configured"]
            else ""
        )
        store.append_sync_log(
            run_id,
            "distributed_county",
            f"启动四通道县级分布式光伏承载力全自动采集（索比光伏+世纪新能源+省级官网+Tavily .gov.cn · 上限 {max_docs} 篇{tv_desc}）…",
            "info",
        )
        store.update_sync_run_progress(
            run_id,
            message="正在四通道并发检索全国省/市/县分布式光伏承载力与 .gov.cn 原文公示…",
        )
        links = await sources.discover_distributed_county_links(
            max_links=max(180, max_docs * 2),
            priority_provinces=priority_provs,
            use_tavily=True,
            max_tavily_queries=34 if trigger_mode == "manual" or force_tavily else 24,
            force_tavily=force_tavily,
        )
        store.append_sync_log(
            run_id,
            "distributed_county",
            f"四通道共发现 {len(links)} 篇 2025–2026 县级分布式承载力公示，开始 L1–L2 去重与多模态 AI 抽表落位",
            "info",
        )
        store.update_sync_run_progress(
            run_id,
            message=f"发现 {len(links)} 篇县级承载力公示，开始逐篇去重与 AI 解析…",
        )

        for link_idx, link in enumerate(links, 1):
            if docs_scanned >= max_docs:
                break
            url = link["url"]
            if store.is_document_processed(url):
                l1_skipped += 1
                continue
            try:
                title = sources.clean_article_title(link.get("title") or "")
                body_text = ""
                imgs: list[str] = []
                published_at = str(link.get("published_at") or "")
                ch = ""
                used_fallback = False

                try:
                    doc = await sources.fetch_article_body_and_images(url, max_images=12)
                    title = sources.clean_article_title(link.get("title") or str(doc.get("title") or ""))
                    body_text = str(doc.get("text") or "")
                    imgs = list(doc.get("image_data_urls") or [])
                    published_at = str(doc.get("published_at") or published_at)
                    ch = str(doc.get("content_hash") or "")
                except Exception as fetch_err:
                    fb = str(link.get("fallback_text") or "").strip()
                    if len(fb) >= 100 and any(k in fb for k in ("可开放容量", "承载力", "红区", "黄区", "绿区", "MW", "万千瓦")):
                        body_text = f"【政府官网检索正文摘要】\n{fb}"
                        ch = hashlib.sha256(body_text[:4000].encode("utf-8", errors="ignore")).hexdigest()[:32]
                        used_fallback = True
                        fallback_used += 1
                    else:
                        raise fetch_err

                if len(body_text) < 80 and not imgs:
                    fb = str(link.get("fallback_text") or "").strip()
                    if len(fb) >= 100 and any(k in fb for k in ("可开放容量", "承载力", "红区", "黄区", "绿区", "MW", "万千瓦")):
                        body_text = f"【政府官网检索正文摘要】\n{fb}"
                        ch = hashlib.sha256(body_text[:4000].encode("utf-8", errors="ignore")).hexdigest()[:32]
                        used_fallback = True
                        fallback_used += 1

                if len(body_text) < 40 and not imgs:
                    store.record_document("distributed_county", url, title, status="ok", error="正文与表格图均为空，跳过")
                    continue

                if ch:
                    dup = store.find_duplicate_document(content_hash=ch)
                    if dup:
                        dedup_saved += 1
                        store.record_document(
                            "distributed_county",
                            url,
                            title,
                            extracted_count=0,
                            status="ok",
                            error=f"{dup['layer']} 重复承载力公示（跳过不耗配额）",
                            content_hash=ch,
                        )
                        store.append_sync_log(
                            run_id,
                            "distributed_county",
                            f"防重省流（{dup['layer']}）· {_short_text(title)}",
                            "skip",
                        )
                        continue

                docs_scanned += 1
                media_tag = f"[{link.get('media')}] " if link.get("media") else ""
                img_hint = (
                    f" · 识图 {len(imgs)} 张"
                    if imgs
                    else (" · Tavily 摘要兜底" if used_fallback else " · 纯文本/表格")
                )
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=counties_updated,
                    skipped=unmatched_total,
                    message=f"AI 抽表 ({docs_scanned}/{max_docs}) · {media_tag}{_short_text(title, 24)}{img_hint}",
                )
                store.append_sync_log(
                    run_id,
                    "distributed_county",
                    f"AI 抽表 ({docs_scanned}/{max_docs}) · {media_tag}{_short_text(title)}{img_hint}",
                    "info",
                )

                parsed, calls_used = await llm_client.extract_county_distributed_pv(
                    title=title,
                    text=body_text,
                    image_data_urls=imgs,
                    published_at=published_at,
                )
                llm_calls += calls_used
                period = str(parsed.get("period") or "").strip()
                doc_prov = (
                    site_forecast._normalize_province(parsed.get("province"))
                    or site_forecast._normalize_province(link.get("province_hint"))
                )
                raw_counties = parsed.get("counties") or []

                to_write, doc_unmatched = _resolve_county_extraction_rows(raw_counties, doc_prov)
                unmatched_total += doc_unmatched
                written = 0
                if to_write:
                    written = store.upsert_distributed_pv_county_overrides(
                        to_write,
                        period=period or distributed_pv.OFFICIAL_SEED_PERIOD,
                        source_title=title,
                        source_url=url,
                    )
                    counties_updated += written
                    if written > 0:
                        site_forecast.reload_station_catalog()
                    r_cnt = sum(1 for x in to_write if x["grid_warning"] == "red")
                    y_cnt = sum(1 for x in to_write if x["grid_warning"] == "yellow")
                    g_cnt = sum(1 for x in to_write if x["grid_warning"] == "green")
                    meas_cnt = sum(1 for x in to_write if x["distributed_mw"] is not None)
                    prov_lbl = doc_prov or (to_write[0]["province"] if to_write else "全国")
                    store.append_sync_log(
                        run_id,
                        "distributed_county",
                        f"✓ 落位 {written}/{len(to_write)} 县 · [{prov_lbl} {period or '最新'}] 红{r_cnt}/黄{y_cnt}/绿{g_cnt}"
                        + (f" · 实测装机 {meas_cnt} 县" if meas_cnt else "")
                        + (f"（未匹配 {doc_unmatched} 项）" if doc_unmatched else ""),
                        "ok",
                    )
                else:
                    store.append_sync_log(
                        run_id,
                        "distributed_county",
                        f"未提取到可落位区县明细 · {_short_text(title)}",
                        "skip",
                    )

                store.record_document(
                    "distributed_county",
                    url,
                    title,
                    published_at=published_at,
                    extracted_count=len(to_write),
                    status="ok",
                    content_hash=ch,
                )
                store.update_sync_run_progress(
                    run_id,
                    docs_scanned=docs_scanned,
                    llm_calls=llm_calls,
                    auto_merged=counties_updated,
                    skipped=unmatched_total,
                    message=(
                        f"进度 {link_idx}/{len(links)} · 已解析 {docs_scanned}/{max_docs} 篇"
                        f"（已落位 {counties_updated} 县 · 防重省流 {dedup_saved + l1_skipped} 篇）"
                    ),
                )
            except llm_client.LlmQuotaExceededError as qerr:
                store.finish_sync_run(run_id, "partial", docs_scanned, llm_calls, counties_updated, 0, unmatched_total, str(qerr))
                store.append_sync_log(run_id, "distributed_county", f"触发每日配额熔断：{qerr}", "warn")
                if counties_updated > 0:
                    site_forecast.reload_station_catalog()
                return {"ok": True, "source": "distributed_county", "message": str(qerr), "updated": counties_updated}
            except Exception as err:
                store.record_document("distributed_county", url, link.get("title", ""), status="error", error=str(err))
                store.append_sync_log(
                    run_id,
                    "distributed_county",
                    f"解析异常 · {_short_text(link.get('title', ''))}：{str(err)[:110]}",
                    "error",
                )

        if counties_updated > 0:
            site_forecast.reload_station_catalog()
        msg = (
            f"四通道发现 {len(links)} 篇县级分布式承载力公示，新解析 {docs_scanned} 篇"
            f"（防重省流 {dedup_saved} 篇 · 跳过已读 {l1_skipped} 篇"
            + (f" · Tavily 摘要兜底 {fallback_used} 篇" if fallback_used else "")
            + f"）：更新区县记录 {counties_updated} 条"
        )
        store.finish_sync_run(run_id, "ok", docs_scanned, llm_calls, counties_updated, 0, unmatched_total, msg)
        store.append_sync_log(run_id, "distributed_county", f"任务完成：{msg}", "ok")
        return {
            "ok": True,
            "source": "distributed_county",
            "docs_scanned": docs_scanned,
            "llm_calls": llm_calls,
            "updated": counties_updated,
            "unmatched": unmatched_total,
            "message": msg,
        }
    except Exception as exc:
        store.finish_sync_run(run_id, "error", docs_scanned, llm_calls, counties_updated, 0, unmatched_total, str(exc))
        store.append_sync_log(run_id, "distributed_county", f"任务异常中止：{exc}", "error")
        return {"ok": False, "source": "distributed_county", "message": str(exc)}


async def ingest_manual_document(
    *,
    title: str = "",
    text: str = "",
    url: str = "",
    auto_approve: bool = True,
) -> dict[str, Any]:
    """粘贴任意公告/并网新闻文本或 URL，全自动完成 LLM 抽取 + 百度地理编码 + 质检入库或排除留痕。"""
    source_url = url.strip()
    doc_title = title.strip()
    doc_text = text.strip()
    scan_imgs: list[str] = []
    scan_hash = ""
    if source_url and not doc_text:
        doc = await sources.fetch_document_rich(source_url, max_scan_pages=6)
        doc_title = doc_title or str(doc.get("title") or "")
        doc_text = str(doc.get("text") or "")
        scan_imgs = list(doc.get("scanned_pdf_images") or [])
        scan_hash = str(doc.get("scan_content_hash") or "")
    if (not doc_text or len(doc_text) < 12) and not scan_imgs:
        raise ValueError("请提供待解析的公告/新闻正文或可访问的网页链接")

    if scan_imgs and not sources.has_capacity_signal(doc_text):
        extracted = await llm_client.extract_stations_from_images(
            title=doc_title or "手动提交扫描公告",
            image_data_urls=scan_imgs,
            source_hint="新能源并网/发电业务许可扫描公告",
            extra_text=doc_text,
        )
    else:
        extracted = await llm_client.extract_stations_from_text(
            title=doc_title or "手动提交公告",
            text=doc_text,
            source_hint="新能源并网/发电业务许可公告",
        )
    extracted, _ = dedup.filter_parent_child_duplicates(extracted)
    index = _SpatialIndex(site_forecast._all_stations())
    auto_merged = excluded = 0
    results = []
    for item in extracted:
        item.update(
            {
                "source": "manual_llm",
                "source_url": source_url,
                "source_title": doc_title or "AI 公告解析",
                "project_status": item.get("status") or "operating",
            }
        )
        outcome, info = await _process_candidate_record(
            item,
            index,
            allow_auto_merge=True,
            use_llm_disambig=True,
        )
        if outcome == "auto_merged":
            auto_merged += 1
        else:
            excluded += 1
        results.append(
            {
                "name": item["name"],
                "type": item["type"],
                "capacity_mw": item.get("capacity_mw"),
                "outcome": outcome,
                **info,
            }
        )

    if source_url:
        store.record_document(
            "manual_llm",
            source_url,
            doc_title,
            extracted_count=len(extracted),
            status="ok",
            content_hash=scan_hash or dedup.content_sha256(doc_text),
            simhash_hex="" if scan_hash else dedup.simhash_to_hex(dedup.simhash64(doc_text)),
        )
    if auto_merged > 0:
        site_forecast.reload_station_catalog()

    return {
        "ok": True,
        "extracted_count": len(extracted),
        "auto_merged": auto_merged,
        "excluded": excluded,
        "items": results,
    }


def repair_master_stations_quality() -> dict[str, int]:
    """零 LLM 自动质检修复：清理非风光/屋顶分布式误入记录、跨源高置信去重与误扩容回滚、恢复被分期改小的存量站，并一次性解锁已升级局办与风电直采的旧 0-提取文档。"""
    unlocked_docs = (
        store.unlock_upgraded_bureaus_once()
        + store.unlock_upgraded_bureaus_v5_once()
        + store.unlock_upgraded_bureaus_v6_once()
        + store.unlock_wind_tavily_v1_once()
    )
    purged_ids = store.purge_unqualified_master_stations(dedup.MIN_CAPACITY_KW)
    dedup_stats = store.cleanup_master_duplicates_once()
    base_rows = site_forecast._catalog_rows()
    base_cap_map = {
        str(r["id"]): float(r.get("capacity_kw") or 0.0)
        for r in base_rows
        if r.get("id") and float(r.get("capacity_kw") or 0.0) > 0
    }
    restored = store.restore_shrunken_base_stations(base_cap_map)
    cross_stats = store.cleanup_cross_source_duplicates_v6_once(base_rows)
    v7_stats = store.cleanup_cross_source_duplicates_v7_once(base_rows)
    v8_stats = store.repair_v7_overdeleted_v8_once(base_rows)
    v9_stats = store.cleanup_precision_v9_once(base_rows)
    dedup_changed = (
        dedup_stats["parent_removed"]
        + dedup_stats["dup_removed"]
        + dedup_stats["cap_adjusted"]
        + cross_stats["upgrade_reverted"]
        + cross_stats["cross_dup_removed"]
        + v7_stats["batch_removed"]
        + v7_stats["far_dup_removed"]
        + v7_stats["parent_sum_removed"]
        + v8_stats["v8_restored"]
        + v8_stats["v8_dedup_removed"]
        + v9_stats["v9_bloat_removed"]
        + v9_stats["v9_dup_removed"]
        + v9_stats["v9_parent_removed"]
    )
    if purged_ids or restored or unlocked_docs or dedup_changed:
        if purged_ids or restored or dedup_changed:
            site_forecast.reload_station_catalog()
        parts = []
        if restored:
            recovered_mw = sum(max(0.0, float(x["base_mw"]) - float(x["old_mw"])) for x in restored)
            parts.append(f"恢复被分期改小的存量站 {len(restored)} 座（回补 +{recovered_mw / 1000.0:.2f} GW）")
        if purged_ids:
            parts.append(f"清理非风光/分布式(≤50MW)/不合规误入站 {len(purged_ids)} 座")
        if dedup_stats["parent_removed"]:
            parts.append(f"折叠同篇报道父子重复工程 {dedup_stats['parent_removed']} 座")
        if dedup_stats["dup_removed"]:
            parts.append(f"清理跨源同项目重复站 {dedup_stats['dup_removed']} 座")
        if dedup_stats["cap_adjusted"]:
            parts.append(f"校准首批并网误录总容量 {dedup_stats['cap_adjusted']} 座")
        if cross_stats["upgrade_reverted"]:
            parts.append(f"回滚存量小站误扩容重复计容 {cross_stats['upgrade_reverted']} 座")
        if cross_stats["cross_dup_removed"]:
            parts.append(f"清理跨信源(许可↔建档立卡↔基座)重复站 {cross_stats['cross_dup_removed']} 座")
        if v7_stats["batch_removed"]:
            parts.append(f"清理省级批次汇总占位项 {v7_stats['batch_removed']} 座")
        if v7_stats["far_dup_removed"]:
            parts.append(f"清理远距海风/戈壁跨源重复站 {v7_stats['far_dup_removed']} 座")
        if v7_stats["parent_sum_removed"]:
            parts.append(f"清理跨源父子加和重复站 {v7_stats['parent_sum_removed']} 座")
        if v8_stats["v8_restored"]:
            parts.append(f"v8 精确场址词复核零 LLM 回捞独立场站 {v8_stats['v8_restored']} 座")
        if v8_stats["v8_dedup_removed"]:
            parts.append(f"v8 精确清理残留海风/跨源重复站 {v8_stats['v8_dedup_removed']} 座")
        if v9_stats["v9_bloat_removed"]:
            parts.append(f"v9 清理混装大基地/以大代小/泛称占位 {v9_stats['v9_bloat_removed']} 座")
        if v9_stats["v9_dup_removed"]:
            parts.append(f"v9 对称场址词清理跨源/同源/跨省重复 {v9_stats['v9_dup_removed']} 座")
        if v9_stats["v9_parent_removed"]:
            parts.append(f"v9 清理子标段/多期包含及汇总重复 {v9_stats['v9_parent_removed']} 座")
        if unlocked_docs:
            parts.append(f"解锁局办/风电直采历史空提取文档 {unlocked_docs} 篇待自动重扫")
        store.append_sync_log(0, "system", "质检自愈完成：" + "，".join(parts), "ok")
    return {
        "purged": len(purged_ids),
        "restored": len(restored),
        "unlocked_docs": unlocked_docs,
        **dedup_stats,
        **cross_stats,
        **v7_stats,
        **v8_stats,
        **v9_stats,
    }


def reconcile_legacy_pending() -> dict[str, int]:
    """清理历史误入记录、恢复被改小存量站，并结算历史遗留 pending 记录。"""
    rep = repair_master_stations_quality()
    legacy = store.list_candidates("pending", limit=200)
    merged = excluded = 0
    for cand in legacy:
        prov = site_forecast._normalize_province(cand.get("province"))
        lat = cand.get("latitude")
        lon = cand.get("longitude")
        if not prov and lat is not None and lon is not None:
            prov = site_forecast._normalize_province(geocode.province_for_point(float(lon), float(lat)))
        qualified, reason = _evaluate_qualification(
            name=str(cand.get("name") or ""),
            evidence=str(cand.get("raw_excerpt") or ""),
            dedup_action=str(cand.get("dedup_action") or "new"),
            dedup_reason=str(cand.get("llm_reason") or ""),
            project_status=str(cand.get("project_status") or "operating"),
            stype=str(cand.get("type") or ""),
            cap_kw=cand.get("capacity_kw"),
            lat=lat,
            lon=lon,
            province=prov,
            precision=str(cand.get("coord_precision") or "none"),
        )
        if qualified:
            target_id = (
                cand["matched_station_id"]
                if cand.get("dedup_action") == "update_capacity" and cand.get("matched_station_id")
                else _make_station_id(cand["source"], cand.get("source_id") or f"cand-{cand['id']}", cand["name"], prov)
            )
            store.upsert_master_station(
                {
                    "id": target_id,
                    "name": cand["name"],
                    "short_name": cand["name"][:18],
                    "type": cand["type"],
                    "capacity_kw": float(cand["capacity_kw"]),
                    "latitude": float(lat),
                    "longitude": float(lon),
                    "province": prov,
                    "city": cand.get("city") or "",
                    "district": cand.get("district") or "",
                    "owner_name": cand.get("owner_name") or "",
                    "status": "operating",
                    "source": cand["source"],
                    "source_id": cand.get("source_id") or f"cand-{cand['id']}",
                    "source_url": cand.get("source_url") or "",
                    "source_title": cand.get("source_title") or "",
                    "raw_excerpt": cand.get("raw_excerpt") or "",
                    "coord_precision": str(cand.get("coord_precision") or "unknown"),
                    "confidence": float(cand.get("confidence") or 0.85),
                }
            )
            store.mark_candidate_reviewed(
                cand["id"],
                "auto_merged",
                {"province": prov, "llm_reason": cand.get("llm_reason") or "容量、坐标与状态齐备，AI 质检合格自动入库"},
            )
            merged += 1
        else:
            store.mark_candidate_reviewed(
                cand["id"],
                "excluded",
                {"llm_reason": reason},
            )
            excluded += 1
    if merged > 0:
        site_forecast.reload_station_catalog()
    return {"merged": merged, "excluded": excluded, "purged": rep["purged"], "restored": rep["restored"]}


async def run_sync(source: str = "all", trigger_mode: str = "manual") -> dict[str, Any]:
    if _sync_lock.locked():
        return {"ok": False, "message": "已有场站同步任务正在运行，请稍后刷新查看"}
    async with _sync_lock:
        repair_master_stations_quality()
        if source == "nea_jdlk":
            return await sync_nea_jdlk(trigger_mode=trigger_mode)
        if source == "wind_tavily":
            return await sync_wind_tavily(
                trigger_mode=trigger_mode,
                force_refresh=(trigger_mode == "manual"),
            )
        if source == "osm":
            return await sync_osm(trigger_mode=trigger_mode)
        if source == "nea_license":
            return await sync_nea_licenses(trigger_mode=trigger_mode)
        if source == "nea_backfill":
            return await sync_nea_backfill(trigger_mode=trigger_mode)
        if source == "news_grid":
            return await sync_grid_news(trigger_mode=trigger_mode)
        if source == "nea_stats":
            return await sync_nea_stats(trigger_mode=trigger_mode)
        if source == "distributed_county":
            return await sync_distributed_counties(
                trigger_mode=trigger_mode,
                max_docs=160,
                force_tavily=(trigger_mode == "manual"),
            )
        results = [
            await sync_nea_jdlk(trigger_mode=trigger_mode),
            await sync_nea_licenses(trigger_mode=trigger_mode),
            await sync_wind_tavily(trigger_mode=trigger_mode, max_queries=24, max_docs=60, portal_max_pages=8),
            await sync_grid_news(trigger_mode=trigger_mode),
            await sync_osm(trigger_mode=trigger_mode),
            await sync_nea_stats(trigger_mode=trigger_mode),
            await sync_distributed_counties(trigger_mode=trigger_mode, max_docs=30),
        ]
        return {"ok": any(r.get("ok") for r in results), "source": "all", "results": results}


def sync_overview() -> dict[str, Any]:
    store.initialize()
    if not _sync_lock.locked():
        interrupted = store.mark_interrupted_runs()
        if interrupted:
            store.append_sync_log(
                0,
                "system",
                f"检测到 {interrupted} 个服务重启前中断的同步任务，已自动标记为「已中断」（已入库场站与已读公告已保留，可重新触发续跑）",
                "warn",
            )
    repair_master_stations_quality()
    summary = store.master_summary()
    if summary["candidates_by_status"].get("pending", 0) > 0:
        reconcile_legacy_pending()
        summary = store.master_summary()
    all_rows = site_forecast._all_stations()
    total_cap_gw = round(sum(float(r.get("capacity_kw") or 0) for r in all_rows) / 1e6, 2)
    wind_gw = round(sum(float(r.get("capacity_kw") or 0) for r in all_rows if r.get("type") == "wind") / 1e6, 2)
    solar_gw = round(sum(float(r.get("capacity_kw") or 0) for r in all_rows if r.get("type") == "solar") / 1e6, 2)
    cfg = llm_client.get_llm_config()
    usage = store.get_llm_usage_today()
    raw_cand = summary["candidates_by_status"]
    merged_total = raw_cand.get("auto_merged", 0) + raw_cand.get("approved", 0)
    excluded_total = raw_cand.get("excluded", 0) + raw_cand.get("rejected", 0)
    dpv_ov = distributed_pv.get_overview()
    dpv_sum = dpv_ov["summary"]
    return {
        "catalog": {
            "total_stations": len(all_rows),
            "total_capacity_gw": total_cap_gw,
            "wind_capacity_gw": wind_gw,
            "solar_capacity_gw": solar_gw,
            "synced_master_count": summary["master_total"],
            "master_by_source": summary["master_by_source"],
        },
        "candidates": {
            "auto_merged": merged_total,
            "excluded": excluded_total,
            "total": merged_total + excluded_total,
        },
        "processed_documents": summary["processed_documents"],
        "sources_coverage": {
            "nea_bureaus": len(sources.NEA_LICENSE_FEEDS),
            "news_portals": len(sources.NEWS_GRID_FEEDS),
            "distributed_county_queries": len(sources.DISTRIBUTED_COUNTY_QUERIES) + len(sources.SOLARBE_COUNTY_SOURCES),
            "distributed_gov_feeds": len(sources.DISTRIBUTED_GOV_FEEDS),
            "min_capacity_mw": dedup.MIN_CAPACITY_MW,
        },
        "llm": {
            "configured": cfg["configured"],
            "model": cfg["model"] if cfg["configured"] else "",
            "env_default_model": cfg.get("env_default_model", "") if cfg["configured"] else "",
            "calls_today": usage["calls"],
            "calls_limit": cfg["daily_calls_limit"],
            "tokens_today": usage["total_tokens"],
            "tokens_limit": cfg["daily_tokens_limit"],
        },
        "tavily_pool": tavily_pool.get_tavily_pool_status(),
        "baidu_geocoder_configured": bool(geocode.baidu_ak()),
        "sync_running": _sync_lock.locked(),
        "calibration": store.latest_calibration(),
        "distributed_pv": {
            "period": dpv_ov["period"],
            "total_distributed_gw": dpv_sum["total_distributed_gw"],
            "household_gw": dpv_sum["household_gw"],
            "commercial_gw": dpv_sum["commercial_gw"],
            "province_count": dpv_sum["province_count"],
            "county_count": dpv_sum["county_count"],
            "measured_county_count": dpv_sum["measured_county_count"],
            "calibrated_county_count": dpv_sum["calibrated_county_count"],
            "warning_county_count": dpv_sum["warning_county_count"],
            "named_project_count": dpv_sum.get("named_project_count", 0),
            "named_project_mw": dpv_sum.get("named_project_mw", 0.0),
            "exact_coord_project_count": dpv_sum.get("exact_coord_project_count", 0),
            "rooftop_prior_cities": dpv_sum.get("rooftop_prior_cities", 0),
        },
        "recent_runs": store.recent_sync_runs(15),
    }


def _seconds_until_next_daily_run(target_hour: int = 3, target_minute: int = 30) -> float:
    now = datetime.now(SHANGHAI_TZ)
    next_run = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return max(60.0, (next_run - now).total_seconds())


async def rescue_failed_geocodes(limit: int = 250) -> dict[str, int]:
    """零 LLM 自动补救：对此前仅因定位失败被误排除的 ≥5MW 在运风光场站重新执行百度定位并合格入库。"""
    if not geocode.baidu_ak():
        return {"checked": 0, "rescued": 0}
    store.clear_negative_geocode_cache()
    failed = store.list_geocode_failed_candidates(limit=limit)
    if not failed:
        return {"checked": 0, "rescued": 0}

    store.append_sync_log(
        0,
        "system",
        f"定位补救启动：发现 {len(failed)} 条此前因无法定位被排除的 ≥5MW 在运场站，开始零 LLM 重新地理编码…",
        "info",
    )
    index = _SpatialIndex(site_forecast._all_stations())
    rescued = 0
    for cand in failed:
        name = str(cand.get("name") or "").strip()
        stype = str(cand.get("type") or "").strip()
        cap_kw = cand.get("capacity_kw")
        prov = site_forecast._normalize_province(cand.get("province"))
        city = str(cand.get("city") or "").strip()
        district = str(cand.get("district") or "").strip()
        loc_hint = str(cand.get("location_hint") or "").strip()
        owner = str(cand.get("owner_name") or "").strip()
        source = str(cand.get("source") or "nea_backfill")

        geo_res = await geocode.geocode_station(
            name=name,
            province=prov,
            city=city,
            district=district,
            location_hint=loc_hint,
            owner_name=owner,
        )
        lat = geo_res.get("latitude")
        lon = geo_res.get("longitude")
        precision = str(geo_res.get("precision") or "none")
        if not prov and geo_res.get("province"):
            prov = site_forecast._normalize_province(geo_res["province"])
        if not city and geo_res.get("city"):
            city = str(geo_res["city"]).strip()
        if not district and geo_res.get("district"):
            district = str(geo_res["district"]).strip()

        nearby = index.find_nearby(stype, lat, lon, prov, name)
        dedup_action = "new"
        matched_id = ""
        dedup_reason = ""
        if nearby:
            top = nearby[0]
            top_dist = top.get("distance_km")
            top_sim = top.get("name_sim", 0.0)
            if (top_dist is not None and top_dist <= 1.2) or (top_sim >= 0.88 and (top_dist is None or top_dist <= 8.0)):
                matched_id = top["id"]
                dedup_action = "duplicate"
                dedup_reason = f"与库内既有场站「{top['name']}」重合（距离 {top_dist if top_dist is not None else '—'}km）"

        qualified, reason = _evaluate_qualification(
            name=name,
            evidence=str(cand.get("raw_excerpt") or ""),
            dedup_action=dedup_action,
            dedup_reason=dedup_reason,
            project_status="operating",
            stype=stype,
            cap_kw=cap_kw,
            lat=lat,
            lon=lon,
            province=prov,
            precision=precision,
        )
        if qualified:
            target_id = _make_station_id(source, str(cand.get("source_id") or ""), name, prov)
            confidence = _score_confidence(source, "operating", cap_kw, precision)
            master_rec = {
                "id": target_id,
                "name": name,
                "short_name": name[:18],
                "type": stype,
                "capacity_kw": float(cap_kw),
                "latitude": float(lat),
                "longitude": float(lon),
                "province": prov,
                "city": city,
                "district": district,
                "owner_name": owner,
                "status": "operating",
                "source": source,
                "source_id": str(cand.get("source_id") or ""),
                "source_url": str(cand.get("source_url") or ""),
                "source_title": str(cand.get("source_title") or ""),
                "raw_excerpt": str(cand.get("raw_excerpt") or ""),
                "coord_precision": precision,
                "confidence": confidence,
            }
            store.upsert_master_station(master_rec)
            index.add(master_rec)
            store.mark_candidate_reviewed(
                int(cand["id"]),
                "auto_merged",
                {
                    "province": prov,
                    "city": city,
                    "district": district,
                    "latitude": float(lat),
                    "longitude": float(lon),
                    "coord_precision": precision,
                    "llm_reason": "定位逻辑修复后零 LLM 自动补救入库",
                },
            )
            rescued += 1
            loc_str = "".join(p for p in (prov, city, district) if p)
            store.append_sync_log(
                0,
                "system",
                f"✓ 补救入库：{name}（{'风电' if stype == 'wind' else '光伏'} · {float(cap_kw)/1000.0:.1f} MW · {loc_str or '中国'} · {precision}）",
                "ok",
            )
        else:
            store.mark_candidate_reviewed(
                int(cand["id"]),
                "excluded",
                {"llm_reason": f"{reason} [已复检]"},
            )

    if rescued > 0:
        site_forecast.reload_station_catalog()
    store.append_sync_log(
        0,
        "system",
        f"定位补救完成：复检 {len(failed)} 条，成功补救入库 {rescued} 座（零 LLM 消耗）",
        "ok" if rescued > 0 else "info",
    )
    return {"checked": len(failed), "rescued": rescued}


def _resolve_county_extraction_rows(
    raw_counties: list[dict[str, Any]],
    doc_prov: str,
) -> tuple[list[dict[str, Any]], int]:
    """按 6 位行政区划码确定性对齐 AI 抽出的区县列表，同篇多图重叠或分站重复命中同一区县时安全合并。"""
    by_adcode: dict[str, dict[str, Any]] = {}
    doc_unmatched = 0
    for item in raw_counties:
        p_hint = site_forecast._normalize_province(item.get("province")) or doc_prov
        c_hint = str(item.get("city") or "").strip()
        county_raw = str(item.get("county") or "").strip()
        target = distributed_pv.resolve_county_adcode(p_hint, c_hint, county_raw)
        if not target:
            doc_unmatched += 1
            continue
        code = target["adcode"]
        inst_mw = item.get("installed_mw")
        h_mw = item.get("household_mw")
        cm_mw = item.get("commercial_mw")
        open_mw = item.get("open_capacity_mw")
        warn = str(item.get("grid_warning") or "")
        prev = by_adcode.get(code)
        if prev is None:
            by_adcode[code] = {
                "adcode": code,
                "province": target["province"],
                "city": target["city"],
                "county": target["county"],
                "distributed_mw": inst_mw,
                "household_mw": h_mw,
                "commercial_mw": cm_mw,
                "grid_warning": warn,
                "open_capacity_mw": open_mw,
            }
        else:
            if prev["distributed_mw"] is None and inst_mw is not None:
                prev["distributed_mw"] = inst_mw
                prev["household_mw"] = h_mw
                prev["commercial_mw"] = cm_mw
            if open_mw is not None and (prev["open_capacity_mw"] is None or open_mw > prev["open_capacity_mw"]):
                prev["open_capacity_mw"] = open_mw
            if _WARNING_SEVERITY.get(warn, 0) > _WARNING_SEVERITY.get(prev["grid_warning"], 0):
                prev["grid_warning"] = warn
    return list(by_adcode.values()), doc_unmatched


_UNIT_REPAIR_URL_SUBSTRINGS = (
    "50030541.html",  # 广东省 2026Q4（原多页识图未锁表头单位，第 2-3 批发生 0.1x/10x 漂移）
    "50021516.html",  # 内蒙古阿拉善盟（原表单位为 kW，需按 ÷1000 换算为 MW）
    "show-211822.html",  # 四川攀枝花市（排查盐边县 2841 MW 疑似 kW/MW 量纲误读）
)


async def repair_distributed_county_units_once(
    migration_key: str = "dpv_unit_fix_v4",
) -> dict[str, Any]:
    """一次性幂等单位自愈（v4）：仅定向重抽已确认发生多页单位漂移或 kW 未换算的少数公告（~5 次 LLM 调用），不重扫其他 800+ 正常区县。"""
    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_repaired"}
    if not llm_client.get_llm_config()["configured"]:
        return {"ran": False, "reason": "llm_not_configured"}

    targets = store.list_distributed_county_urls_for_repair(
        url_substrings=_UNIT_REPAIR_URL_SUBSTRINGS,
        max_installed_mw=4000.0,
        max_open_mw=10000.0,
    )
    if not targets:
        store.set_setting(migration_key, "1")
        return {"ran": True, "repaired_urls": 0, "counties_updated": 0}

    repaired_urls = 0
    failed_urls = 0
    total_written = 0
    for item in targets:
        url = item["source_url"]
        url_key = f"{migration_key}:{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"
        if store.get_setting(url_key, "") == "1":
            continue
        try:
            doc = await sources.fetch_article_body_and_images(url, max_images=12)
            title = sources.clean_article_title(str(doc.get("title") or item.get("source_title") or ""))
            body_text = str(doc.get("text") or "")
            imgs = list(doc.get("image_data_urls") or [])
            published_at = str(doc.get("published_at") or "")
            if len(body_text) < 40 and not imgs:
                failed_urls += 1
                continue
            parsed, calls_used = await llm_client.extract_county_distributed_pv(
                title=title,
                text=body_text,
                image_data_urls=imgs,
                published_at=published_at,
            )
            period = str(parsed.get("period") or "").strip()
            doc_prov = site_forecast._normalize_province(parsed.get("province")) or site_forecast._normalize_province(
                item.get("province")
            )
            to_write, _unmatched = _resolve_county_extraction_rows(parsed.get("counties") or [], doc_prov)
            if not to_write:
                failed_urls += 1
                continue
            # 确认新抽结果有效后再原子替换该篇来源的旧县级覆盖，避免网络异常清空已有数据
            store.delete_distributed_pv_county_overrides_by_url(url)
            written = store.upsert_distributed_pv_county_overrides(
                to_write,
                period=period or distributed_pv.OFFICIAL_SEED_PERIOD,
                source_title=title,
                source_url=url,
            )
            store.set_setting(url_key, "1")
            repaired_urls += 1
            total_written += written
            unit_lbl = parsed.get("table_unit") or "MW"
            store.append_sync_log(
                0,
                "distributed_county",
                f"✓ 单位纠偏自愈完成 · [{doc_prov or '全国'}] 重抽 {written} 县（锁定原表单位 {unit_lbl} · {calls_used} 次识图）· {_short_text(title, 34)}",
                "ok",
            )
        except Exception as exc:
            failed_urls += 1
            store.append_sync_log(
                0,
                "distributed_county",
                f"单位纠偏重抽暂失败（保留旧值待下次重试）· {_short_text(url, 48)}：{str(exc)[:90]}",
                "warn",
            )

    if total_written > 0:
        site_forecast.reload_station_catalog()
    if failed_urls == 0:
        store.set_setting(migration_key, "1")
    return {
        "ran": True,
        "repaired_urls": repaired_urls,
        "failed_urls": failed_urls,
        "counties_updated": total_written,
    }


async def bootstrap_distributed_counties_once(
    migration_key: str = "distributed_county_bootstrapped_v3",
) -> dict[str, Any]:
    """一次性幂等增量补跑（v3）：零 LLM 加载有名有坐标分布式光伏种子与历史回捞，随后通过索比光伏网 + 省级官网 + Tavily 11-Key 全网 .gov.cn 四通道自动补齐缺口省份（已解析公告保留 L1 缓存绝不重花额度）。"""
    seeded_cnt = distributed_pv.ensure_projects_seeded()
    rescued_dpv = distributed_pv.rescue_excluded_distributed_candidates()
    if seeded_cnt or rescued_dpv:
        store.append_sync_log(
            0,
            "distributed_county",
            f"独立有名分布式项目台账初始化：加载历史精确坐标项目 {seeded_cnt} 座 · 零 LLM 回捞被拦截屋顶项目 {rescued_dpv} 座",
            "ok",
        )
        site_forecast.reload_station_catalog()

    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_bootstrapped", "seeded": seeded_cnt, "rescued_dpv": rescued_dpv}
    if not llm_client.get_llm_config()["configured"]:
        return {"ran": False, "reason": "llm_not_configured", "seeded": seeded_cnt, "rescued_dpv": rescued_dpv}

    res = await run_sync("distributed_county", trigger_mode="manual")
    if res.get("ok"):
        store.set_setting(migration_key, "1")
    return {"ran": True, "seeded": seeded_cnt, "rescued_dpv": rescued_dpv, "result": res}


async def bootstrap_nea_jdlk_once(
    migration_key: str = "nea_jdlk_bootstrapped_v1",
) -> dict[str, Any]:
    """一次性幂等零 LLM 权威回溯：服务启动后自动拉取国家能源局 2024-05 至今全部月度《新增建档立卡》.docx/.doc 名录并严守集中/分布式隔离。"""
    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_bootstrapped"}
    res = await run_sync("nea_jdlk", trigger_mode="manual")
    if res.get("ok"):
        store.set_setting(migration_key, "1")
    return {"ran": True, "result": res}


async def bootstrap_nea_jdlk_wind_recovery_once(
    migration_key: str = "nea_jdlk_wind_recovery_v2",
) -> dict[str, Any]:
    """一次性幂等零 LLM 官方建档立卡风电高精度回捞（v2）+ v10 复核去重：
    修复不同建档立卡编码互吞与 F-H区/#N/CZ海风块分期识别后，零 LLM 全量重扫 2024-05 至今全部月度公告中的遗漏在运风电项目，
    并立刻执行 v10 精度去重清理（含漂浮式试验平台、CZ2 海风重复与极简县名直采小站重复），确保零虚增、零重复。
    """
    already_recovered = store.get_setting(migration_key, "") == "1"
    res: dict[str, Any] | None = None
    v10_stats: dict[str, int] = {"v9_bloat_removed": 0, "v9_dup_removed": 0, "v9_parent_removed": 0}
    async with _sync_lock:
        if not already_recovered:
            res = await sync_nea_jdlk(
                trigger_mode="manual",
                max_months=36,
                max_baidu_geocodes=0,
                wind_only=True,
                force_rescan=True,
            )
            if res.get("ok") and int(res.get("docs_scanned") or 0) >= 20:
                store.set_setting(migration_key, "1")
        v10_stats = store.cleanup_precision_v9_once(
            site_forecast._catalog_rows(),
            migration_key="migration_dedup_precision_v10",
        )
        v10_removed = sum(v10_stats.values())
        if v10_removed > 0 or (res and int(res.get("auto_merged") or 0) > 0):
            site_forecast.reload_station_catalog()
        if v10_removed > 0:
            store.append_sync_log(
                0,
                "system",
                f"v10 复核去重完成：清理漂浮试验台/海风块及残留重复 {v10_removed} 座"
                f"（泛称/试验台 {v10_stats['v9_bloat_removed']} · 跨源重复 {v10_stats['v9_dup_removed']} · 多期/汇总 {v10_stats['v9_parent_removed']}）",
                "ok",
            )
    return {
        "ran": not already_recovered or sum(v10_stats.values()) > 0,
        "result": res,
        "v10_cleanup": v10_stats,
    }


async def bootstrap_nea_backfill_v5_once(
    migration_key: str = "nea_backfill_v5_bootstrapped_v1",
) -> dict[str, Any]:
    """一次性幂等回溯（v5）：在建档立卡入库后，使用修复后的华北/东北/河南 0-Token 多表直解与浙江发电类承诺书解析，自动加深回溯全国 18 局/办风电与集中光伏许可。"""
    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_bootstrapped"}
    res = await run_sync("nea_backfill", trigger_mode="manual")
    if res.get("ok"):
        store.set_setting(migration_key, "1")
    return {"ran": True, "result": res}


async def bootstrap_wind_tavily_once(
    migration_key: str = "wind_tavily_bootstrapped_v6",
) -> dict[str, Any]:
    """一次性幂等风电缺口全网补扫（v6）：在 v9 严格反虚增与对称场址词防重及 Tavily 1200/日池限生效后，直击低覆盖省份与 2025-2026 海上/陆上风电缺口，确保干净无水分的风电单口径稳稳超过 95%+。"""
    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_bootstrapped"}
    if not llm_client.get_llm_config()["configured"]:
        return {"ran": False, "reason": "llm_not_configured"}
    res = await run_sync("wind_tavily", trigger_mode="manual")
    if res.get("ok") and (int(res.get("tavily_queries") or 0) > 0 or int(res.get("docs_scanned") or 0) > 0):
        store.set_setting(migration_key, "1")
    return {"ran": True, "result": res}


async def bootstrap_nea_backfill_v6_once(
    migration_key: str = "nea_backfill_v6_bootstrapped_v1",
) -> dict[str, Any]:
    """一次性幂等回溯（v6）：使用修复截断与 0-Token 直解的华北局 PDF 解析器及东北局重试机制，重扫解锁后的华北/东北风电许可。"""
    if store.get_setting(migration_key, "") == "1":
        return {"ran": False, "reason": "already_bootstrapped"}
    res = await run_sync("nea_backfill", trigger_mode="manual")
    if res.get("ok"):
        store.set_setting(migration_key, "1")
    return {"ran": True, "result": res}


async def station_sync_loop() -> None:
    """每日北京时间 03:30 自动执行多源场站增量采集、LLM 抽取与装机口径校准。"""
    if os.getenv("STATION_SYNC_ENABLED", "1").strip().lower() in {"0", "false", "no"}:
        return
    store.initialize()
    distributed_pv.ensure_seeded()
    distributed_pv.ensure_projects_seeded()
    interrupted = store.mark_interrupted_runs()
    if interrupted:
        store.append_sync_log(
            0,
            "system",
            f"服务启动：已将 {interrupted} 个重启前中断的同步任务标记为「已中断」（已入库场站与已读公告已保留，可重新触发续跑）",
            "warn",
        )
    reconcile_legacy_pending()
    try:
        await rescue_failed_geocodes()
    except Exception as exc:
        store.append_sync_log(0, "system", f"定位补救任务异常：{str(exc)[:140]}", "warn")
    try:
        # 等待服务就绪后依次执行一次性幂等自愈与权威名录回溯（建档立卡 0 Token → 建档立卡风电高精度回捞+v10复核 → 风电缺口直采 → 华北/东北 0-Token 许可回溯）
        await asyncio.sleep(6.0)
        await repair_distributed_county_units_once()
        await bootstrap_distributed_counties_once()
        await bootstrap_nea_jdlk_once()
        await bootstrap_nea_jdlk_wind_recovery_once()
        await bootstrap_wind_tavily_once()
        await bootstrap_nea_backfill_v6_once()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        store.append_sync_log(0, "system", f"启动自动回溯异常：{str(exc)[:160]}", "error")
    while True:
        wait_s = _seconds_until_next_daily_run(3, 30)
        await asyncio.sleep(wait_s)
        try:
            await run_sync("all", trigger_mode="scheduled")
        except asyncio.CancelledError:
            raise
        except Exception:
            # 定时任务单次异常绝不影响主服务
            await asyncio.sleep(600)
