"""中国 3,500+ 省/市/区县离线地理词典与商业级模糊搜索（GeoAPI）。"""
from __future__ import annotations

import gzip
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .service import OpenApiError

DATA_FILE = Path(__file__).resolve().parent / "china_cities.json.gz"

# 民族自治后缀正则：精确匹配 56 民族名称组合 + 自治[区州县旗]，避免单字字符集误吞地名中的“山/水/白/土”等字
_ETHNIC_AUTONOMOUS_RE = re.compile(
    r"(?:(?:维吾尔|哈萨克|柯尔克孜|乌孜别克|塔吉克|鄂温克|鄂伦春|俄罗斯|达斡尔|塔塔尔|土家|蒙古|朝鲜|布依|哈尼|傈僳|高山|拉祜|东乡|纳西|景颇|仫佬|布朗|撒拉|毛南|仡佬|锡伯|阿昌|普米|德昂|保安|裕固|独龙|赫哲|门巴|珞巴|基诺|汉|满|蒙|回|藏|壮|苗|彝|侗|瑶|白|傣|黎|佤|畲|水|羌|怒|京|土)族?)+自治[区州县旗]$"
)

# 常见开发区 / 功能区 / 撤区并区历史地名映射（避免用户查“亦庄”“雄安”“塘沽”等高频地名返回 404）
AREA_ALIASES: dict[str, str] = {
    "亦庄": "北京大兴",
    "北京亦庄": "北京大兴",
    "雄安": "容城",
    "雄安新区": "容城",
    "横琴": "珠海香洲",
    "前海": "深圳南山",
    "蛇口": "深圳南山",
    "张江": "上海浦东",
    "陆家嘴": "上海浦东",
    "中关村": "北京海淀",
    "光谷": "武汉洪山",
    "天府新区": "成都双流",
    "郑东新区": "郑州金水",
    "苏州工业园区": "苏州",
    "滨海": "天津滨海新区",
    "塘沽": "天津滨海新区",
    "天津塘沽": "天津滨海新区",
    "汉沽": "天津滨海新区",
    "天津汉沽": "天津滨海新区",
    "大港": "天津滨海新区",
    "天津大港": "天津滨海新区",
}

_ADMIN_BOUNDARY_RE = re.compile(r"(?:省|市|区|县|旗|盟|新区|自治州|自治区)")

# 常见行政区划后缀（按长度降序，用于核对词干与消歧）
ADMIN_SUFFIXES = (
    "特别行政区",
    "维吾尔自治区",
    "壮族自治区",
    "回族自治区",
    "自治区",
    "自治州",
    "自治县",
    "自治旗",
    "主城区",
    "城区",
    "市区",
    "新区",
    "地区",
    "省",
    "市",
    "区",
    "县",
    "盟",
    "旗",
)

PROVINCE_SHORT: dict[str, str] = {
    "京": "北京",
    "津": "天津",
    "沪": "上海",
    "渝": "重庆",
    "冀": "河北",
    "晋": "山西",
    "蒙": "内蒙古",
    "辽": "辽宁",
    "吉": "吉林",
    "黑": "黑龙江",
    "苏": "江苏",
    "浙": "浙江",
    "皖": "安徽",
    "闽": "福建",
    "赣": "江西",
    "鲁": "山东",
    "豫": "河南",
    "鄂": "湖北",
    "湘": "湖南",
    "粤": "广东",
    "桂": "广西",
    "琼": "海南",
    "川": "四川",
    "蜀": "四川",
    "黔": "贵州",
    "贵": "贵州",
    "滇": "云南",
    "云": "云南",
    "藏": "西藏",
    "陕": "陕西",
    "秦": "陕西",
    "甘": "甘肃",
    "陇": "甘肃",
    "青": "青海",
    "宁": "宁夏",
    "新": "新疆",
    "港": "香港",
    "澳": "澳门",
    "台": "台湾",
}


def _strip_suffix(text: str) -> str:
    s = text.strip()
    m = _ETHNIC_AUTONOMOUS_RE.search(s)
    if m and m.start() >= 2:
        return s[: m.start()]
    for suf in ADMIN_SUFFIXES:
        if len(s) > len(suf) + 1 and s.endswith(suf):
            return s[: -len(suf)]
    return s


def _display_name(item: dict[str, Any]) -> str:
    adm1 = item["adm1"]
    adm2 = item["adm2"]
    name = item["name"]
    adm1_core = _strip_suffix(adm1)
    adm2_core = _strip_suffix(adm2)
    parts: list[str] = []
    if adm1:
        parts.append(adm1)
    if adm2 and adm2 != adm1 and adm2_core != adm1_core:
        parts.append(adm2)
    if name != adm2_core and name != adm1_core:
        parts.append(name)
    return " · ".join(parts) if parts else name


def _format_city(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["id"],
        "adcode": item["adcode"],
        "name": item["name"],
        "city": item["adm2"],
        "province": item["adm1"],
        "country": "中国",
        "pinyin": item["en"],
        "latitude": item["lat"],
        "longitude": item["lon"],
        "timezone": item["tz"],
        "display_name": item["display"],
    }


@lru_cache(maxsize=1)
def _load_index() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    with gzip.open(DATA_FILE, "rt", encoding="utf-8") as gf:
        raw: list[dict[str, Any]] = json.load(gf)

    items: list[dict[str, Any]] = []
    by_adcode: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}

    for r in raw:
        adm1_core = _strip_suffix(r["adm1"])
        adm2_core = _strip_suffix(r["adm2"])
        name_core = _strip_suffix(r["name"])
        full_zh = f"{adm1_core}{adm2_core}{name_core}"
        # 去除直辖市重复前缀（如 北京北京朝阳 -> 北京朝阳）
        compact_parts: list[str] = []
        for p in (adm1_core, adm2_core, name_core):
            if p and (not compact_parts or compact_parts[-1] != p):
                compact_parts.append(p)
        compact_zh = "".join(compact_parts)
        en_low = r["en"].lower().replace(" ", "").replace("-", "")
        entry = {
            **r,
            "adm1_core": adm1_core,
            "adm2_core": adm2_core,
            "name_core": name_core,
            "full_zh": full_zh,
            "compact_zh": compact_zh,
            "en_low": en_low,
            "display": _display_name(r),
            "is_prefecture_center": r["rank"] >= 3,
        }
        items.append(entry)
        by_id[r["id"]] = entry
        if r["adcode"]:
            # 若同一 adcode 出现多条，保留行政级别更高者
            prev = by_adcode.get(r["adcode"])
            if prev is None or entry["rank"] > prev["rank"]:
                by_adcode[r["adcode"]] = entry

    return items, by_adcode, by_id


def lookup_city_by_code(code: str) -> dict[str, Any] | None:
    """按 6 位国标 adcode（如 320600）或 9 位城市 ID（如 101190501）精准查询。"""
    c = code.strip()
    if not c:
        return None
    _, by_adcode, by_id = _load_index()
    hit = by_adcode.get(c) or by_id.get(c)
    return _format_city(hit) if hit else None


def nearest_city(lat: float, lon: float, max_deg: float = 0.8) -> dict[str, Any] | None:
    """根据经纬度查找最近的中国省/市/区县（用于坐标查询自动匹配当地气象预警）。"""
    items, _, _ = _load_index()
    best: dict[str, Any] | None = None
    best_d2 = max_deg * max_deg
    for it in items:
        dlat = it["lat"] - lat
        dlon = (it["lon"] - lon) * 0.82
        d2 = dlat * dlat + dlon * dlon
        if d2 < best_d2:
            best_d2 = d2
            best = it
    return _format_city(best) if best else None


def popular_cities(limit: int = 20) -> list[dict[str, Any]]:
    """当未提供搜索词时，返回全国高行政级别热门城市列表（避免空 q 直接 422）。"""
    items, _, _ = _load_index()
    ranked = sorted(items, key=lambda it: (-it["rank"], len(it["compact_zh"]), it["adcode"]))
    return [_format_city(it) for it in ranked[: max(1, min(limit, 50))]]


def search_cities(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """
    商业级中文/拼音/行政区划模糊匹配：
    - 支持精准 adcode / ID（如 320600 / 101010100）
    - 支持全称与简称（如 南京 / 南京市 / 江苏南京 / 江苏省南京市 / 沪）
    - 支持省市区组合消歧（如 北京朝阳 vs 辽宁朝阳，杭州余杭）
    - 支持后缀偏好（如 朝阳市 优先匹配辽宁朝阳市，朝阳区 优先匹配北京朝阳区）
    - 支持拼音/英文（如 beijing / nantong / urumqi）
    """
    raw = (query or "").strip()
    if not raw:
        return []

    items, by_adcode, by_id = _load_index()

    # 1. 纯数字：精准查 adcode 或 location id
    if raw.isdigit():
        exact = by_adcode.get(raw) or by_id.get(raw)
        if exact:
            return [_format_city(exact)]
        # 前缀匹配 adcode（例如 3206 匹配南通及其下属区县）
        matched = [it for it in items if it["adcode"].startswith(raw) or it["id"].startswith(raw)]
        matched.sort(key=lambda x: (-x["rank"], x["adcode"]))
        return [_format_city(x) for x in matched[:limit]]

    # 2. 清理中英文标点与空格（兼容 "重庆.九龙坡"、"广东/深圳"、"北京·海淀" 等格式）
    tokens = [t for t in re.split(r"[\s,，.。、/·|:：>\-]+", raw) if t]
    joined = "".join(tokens)
    if not joined:
        return []

    # 3. 单字省份简称（如 京/沪/津/渝）及高频功能区/历史区划别名（如 亦庄/雄安/塘沽/塘沽区）
    if len(joined) == 1 and joined in PROVINCE_SHORT:
        raw = PROVINCE_SHORT[joined]
        tokens = [raw]
        joined = raw
    else:
        alias_hit = AREA_ALIASES.get(raw) or AREA_ALIASES.get(joined) or AREA_ALIASES.get(_strip_suffix(joined))
        if alias_hit:
            raw = alias_hit
            tokens = [t for t in re.split(r"[\s,，.。、/·|:：>\-]+", raw) if t]
            joined = "".join(tokens)

    joined_low = joined.lower()
    is_ascii = joined_low.isascii()

    # 捕获用户是否显式写了 "市" 或 "区"/"县" 用于同名词消歧
    prefers_city_level = joined.endswith("市") and not joined.endswith("市区")
    prefers_district_level = joined.endswith(("区", "县", "旗")) and not joined.endswith(("城区", "市区"))

    # 剥离末尾后缀得到核心词，并拆解可能带省/市前缀的组合查询（如 江苏南通 / 江苏省南通市）
    core_tokens = [_strip_suffix(t) for t in tokens if _strip_suffix(t)]
    core_joined = _strip_suffix(joined)
    # 同时去掉中间夹杂的 "省"/"市"/"自治区" 或民族自治后缀，如 "重庆秀山土家族苗族自治县" -> "重庆秀山"
    cleaned_chain = _ETHNIC_AUTONOMOUS_RE.sub("", joined)
    cleaned_chain = re.sub(
        r"(特别行政区|维吾尔自治区|壮族自治区|回族自治区|自治区|自治州|自治县|自治旗|主城区|城区|市区|新区|地区|省|市|区|县|盟|旗)",
        "",
        cleaned_chain,
    )
    if not cleaned_chain:
        cleaned_chain = core_joined

    scored: list[tuple[float, dict[str, Any]]] = []

    for it in items:
        score = 0.0
        rank = it["rank"]

        if is_ascii:
            en = it["en_low"]
            if en == joined_low:
                score = 120.0
            elif en.startswith(joined_low) and len(joined_low) >= 2:
                score = 88.0 - (len(en) - len(joined_low)) * 0.6
            elif len(joined_low) >= 3 and joined_low in en:
                score = 62.0
            # 支持 "jiangsu nantong" 组合拼音
            if len(tokens) >= 2 and all(
                tok.lower() in en or tok.lower() in it["adm1"].lower() or tok.lower() in it["adm2"].lower()
                for tok in tokens
            ):
                score = max(score, 95.0)
        else:
            name = it["name"]
            name_core = it["name_core"]
            adm1_core = it["adm1_core"]
            adm2_core = it["adm2_core"]
            compact = it["compact_zh"]

            # A. 精确命中地点名或剥离后缀后精确命中（如 "北京" / "南京市" / "朝阳" / "朝阳区"）
            if joined == name or core_joined == name or core_joined == name_core:
                score = 120.0
                if prefers_city_level:
                    score += 18.0 if it["is_prefecture_center"] else -8.0
                elif prefers_district_level:
                    score += 14.0 if not it["is_prefecture_center"] else -8.0

            # B. 精确命中组合全路径（如 "江苏南通" / "江苏省南通市" / "北京朝阳" / "辽宁朝阳" / "浙江杭州余杭"）
            elif (
                cleaned_chain == compact
                or cleaned_chain == f"{adm1_core}{name_core}"
                or cleaned_chain == f"{adm2_core}{name_core}"
                or cleaned_chain == f"{adm1_core}{adm2_core}"
            ):
                score = 132.0
                if cleaned_chain == f"{adm1_core}{adm2_core}" and it["is_prefecture_center"]:
                    score += 10.0

            # C. 多词组合（空格/逗号分隔，如 "江苏 南通" 或 "北京 朝阳"）
            elif len(core_tokens) >= 2 and all(
                (t in compact or t in it["adm1"] or t in it["adm2"] or t in name) for t in core_tokens
            ):
                last_t = core_tokens[-1]
                if last_t == name_core or last_t == name:
                    score = 128.0
                else:
                    score = 96.0

            # D. 地名前缀匹配（如 "乌鲁木" -> "乌鲁木齐", "呼和" -> "呼和浩特"）
            elif name.startswith(core_joined) or name_core.startswith(core_joined):
                score = 92.0 - (len(name) - len(core_joined)) * 2.0

            # E. 组合路径前缀或包含（如 "江苏南" / "南通崇川"）
            elif len(cleaned_chain) >= 2 and cleaned_chain in compact:
                score = 78.0 + (12.0 if compact.endswith(cleaned_chain) else 0.0)

            # F. 地点名包含子串（如 "双版纳" -> "西双版纳"）
            elif len(core_joined) >= 2 and core_joined in name:
                score = 70.0

        if score > 0:
            # 结合行政级别权重（直辖市 5 > 省会/一线 4 > 地级市 3 > 一线区 2 > 普通区县 1）
            # 对北京/上海/天津/重庆的核心区在同名词（如“朝阳”）上给予轻微热门加权
            final_score = score + rank * 4.5
            if not is_ascii and joined == "朝阳" and it["adm1"] == "北京市":
                final_score += 5.0
            scored.append((final_score, it))

    # G. 层级地名兜底：当用户输入“省/市/区 + 街道/镇/片区”（如“天津市滨海新区塘沽”、“北京市海淀区中关村”）
    # 且前序未命中时，按最长行政前缀回退到所属区县，同时保持纯非行政 POI（如“万菱汇”“太古汇”）继续返回空
    if not scored and not is_ascii and len(cleaned_chain) >= 4 and _ADMIN_BOUNDARY_RE.search(joined):
        best_prefix_len = 0
        prefix_hits: list[tuple[int, dict[str, Any]]] = []
        for it in items:
            candidates_prefix = {it["compact_zh"], f"{it['adm1_core']}{it['name_core']}", f"{it['adm2_core']}{it['name_core']}"}
            matched_len = 0
            for pref in candidates_prefix:
                if len(pref) >= 3 and cleaned_chain.startswith(pref):
                    matched_len = max(matched_len, len(pref))
            if matched_len > 0:
                prefix_hits.append((matched_len, it))
                if matched_len > best_prefix_len:
                    best_prefix_len = matched_len
        for mlen, it in prefix_hits:
            # 越长的前缀（精确到区县而非只到省/市）权重越高；同长度下优先非地级中心（具体区县）
            specificity_bonus = 0.0 if it["is_prefecture_center"] else 3.0
            scored.append((60.0 + mlen * 6.0 + specificity_bonus + it["rank"] * 1.5, it))

    scored.sort(key=lambda x: (-x[0], -x[1]["rank"], len(x[1]["compact_zh"]), x[1]["adcode"]))
    return [_format_city(it) for _, it in scored[: max(1, min(limit, 50))]]


def resolve_location(
    latitude: str | float | int | None = None,
    longitude: str | float | int | None = None,
    city: str | None = None,
    adcode: str | int | None = None,
) -> tuple[str, str, dict[str, Any] | None]:
    """
    商业天气 API 统一位置解析器：
    1. 若同时传入 latitude & longitude，直接按经纬度查询（向后完全兼容）；
    2. 否则若传入 adcode，按行政区划码精准解析；
    3. 否则若传入 city，走商业级模糊匹配解析 Top 1；
    4. 否则返回 400 提示。
    """
    lat_s = str(latitude).strip() if latitude is not None else ""
    lon_s = str(longitude).strip() if longitude is not None else ""
    if lat_s and lon_s:
        return lat_s, lon_s, None
    if lat_s or lon_s:
        raise OpenApiError(400, "经纬度查询需同时提供 latitude 和 longitude 参数")

    code_s = str(adcode).strip() if adcode is not None else ""
    if code_s:
        matched = lookup_city_by_code(code_s)
        if not matched:
            raise OpenApiError(404, f"未找到行政区划代码 {code_s}，请先调用 /api/v1/meteo/cities 搜索确认")
        return str(matched["latitude"]), str(matched["longitude"]), matched

    city_s = str(city).strip() if city is not None else ""
    if city_s:
        candidates = search_cities(city_s, limit=1)
        if not candidates:
            raise OpenApiError(404, f"未匹配到城市「{city_s}」，请检查名称或先调用 /api/v1/meteo/cities 搜索")
        top = candidates[0]
        return str(top["latitude"]), str(top["longitude"]), top

    raise OpenApiError(400, "请提供位置参数：latitude+longitude，或 city（如 city=北京），或 adcode（如 adcode=110000）")
