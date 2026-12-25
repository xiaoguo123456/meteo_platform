"""四层零浪费去重漏斗（L1 规范化 URL + L2 清洗内容哈希与 64 位 SimHash + L3 跨媒体事件签名 + L4 规整表格规则直解）。"""
from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

MIN_CAPACITY_KW = 5000.0
MIN_CAPACITY_MW = 5.0

# 仅去除不影响正文语义的追踪参数
_TRACKING_PARAMS = frozenset(
    {
        "from",
        "isappinstalled",
        "spm",
        "ref",
        "referer",
        "share",
        "scene",
        "nsukey",
        "wxshare",
        "source",
        "channel",
        "t",
        "timestamp",
    }
)

# 常见新闻导语/媒体署名/页脚套话（清洗后避免不同媒体转载因套话不同导致哈希失效）
_BOILERPLATE_RE = re.compile(
    r"(?:北极星(?:风力发电|太阳能光伏|电力|储能)?网讯?|索比光伏网讯?|世纪新能源网|维科网(?:风电|光伏)?|中国电力新闻网|中国能源报|国际能源网|记者[:：\s]*[\u4e00-\u9fa5]{2,4}|责任编辑[:：\s]*[\u4e00-\u9fa5]{2,4}|来源[:：\s]*[\u4e00-\u9fa5A-Za-z0-9\-_]+|原标题[:：\s]*|扫一扫在手机打开当前页|版权所有[\s\S]{0,80}$)",
    re.IGNORECASE,
)
_PUNCT_WS_RE = re.compile(r"[^\u4e00-\u9fa5a-z0-9]+", re.IGNORECASE)
_CAP_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[（(]?\s*(万千瓦|兆瓦|千瓦|gw|mw|kw)\s*[）)]?", re.IGNORECASE)
_SYNTHETIC_OSM_RE = re.compile(r"(?:\(OSM-\d+\)|^OSM[-_:\s]?\d+$|^未命名)", re.IGNORECASE)

# 省份全称及常见简称映射（供 L3 零 LLM 跨媒体事件签名抽取）
_PROVINCE_ALIASES: tuple[tuple[str, str], ...] = (
    ("内蒙古", "内蒙古自治区"),
    ("蒙东", "内蒙古自治区"),
    ("蒙西", "内蒙古自治区"),
    ("新疆", "新疆维吾尔自治区"),
    ("广西", "广西壮族自治区"),
    ("宁夏", "宁夏回族自治区"),
    ("西藏", "西藏自治区"),
    ("黑龙江", "黑龙江省"),
    ("辽宁", "辽宁省"),
    ("吉林", "吉林省"),
    ("河北", "河北省"),
    ("山西", "山西省"),
    ("山东", "山东省"),
    ("江苏", "江苏省"),
    ("浙江", "浙江省"),
    ("安徽", "安徽省"),
    ("福建", "福建省"),
    ("江西", "江西省"),
    ("河南", "河南省"),
    ("湖北", "湖北省"),
    ("湖南", "湖南省"),
    ("广东", "广东省"),
    ("海南", "海南省"),
    ("四川", "四川省"),
    ("贵州", "贵州省"),
    ("云南", "云南省"),
    ("陕西", "陕西省"),
    ("甘肃", "甘肃省"),
    ("青海", "青海省"),
    ("北京", "北京市"),
    ("天津", "天津市"),
    ("上海", "上海市"),
    ("重庆", "重庆市"),
)

_EVENT_STOPWORDS = frozenset(
    {
        "风电", "风电场", "风力发电", "风机", "海风", "海上风电", "陆上风电", "分散式风电", "集中式风电",
        "光伏", "光伏电站", "光伏发电", "太阳能", "光热", "新能源", "发电", "项目", "工程", "基地",
        "一期", "二期", "三期", "全容量", "全容", "顺利", "成功", "正式", "实现", "完成", "并网", "投产",
        "送电", "发电成功", "并网发电", "首批", "首台", "机组", "全部", "最大", "首个", "中国", "国家",
        "华能", "大唐", "华电", "国电投", "国家电投", "国家能源集团", "国能", "三峡", "三峡能源",
        "中广核", "中节能", "中核", "中电建", "能建", "中国能建", "华润", "龙源", "协鑫", "晶科",
        "有限公司", "有限责任公司", "分公司", "子公司", "集团", "公司", "电力", "能源", "万千瓦", "兆瓦",
        "配储", "储能", "示范", "试点", "助力", "携手", "推进", "建设", "刷新", "纪录", "耗时",
    }
)

_NON_RENEWABLE_RE = re.compile(
    r"(?:火电|燃煤|燃气|热电|水电|抽水蓄能|核电|生物质|垃圾焚烧|余热|煤矸石|独立储能|共享储能|调峰储能|变电站|输变电|承装|承修|承试|供电类|售电|上大压小)",
    re.IGNORECASE,
)
# 明确为风电/光伏本体项目的正向词（用于保护“水光互补光伏”“核电温排区海上光伏”“煤电公司300MW光伏”等真实新能源项目；用 光热(?!电) 避免“瑞光热电”误匹配）
_EXPLICIT_WS_PROJECT_RE = re.compile(
    r"(?:风电|风力|风机|海风|光伏|光热(?!电)|太阳能|水光互补|风光互补|农光|渔光|牧光|林光)"
)
# 即使出现少量关联词也属于明确非风光电源的强特征词（如燃煤“上大压小”、抽蓄、垃圾焚烧、独立储能）
_HARD_NON_RENEWABLE_RE = re.compile(
    r"(?:上大压小|抽水蓄能|垃圾焚烧|垃圾发电|煤矸石发电|煤层气发电|独立储能电站|共享储能电站|电化学储能电站|燃煤机组|超超临界|火电机组|汽轮发电机组|水轮发电机组|燃气轮机)"
)
# 当名称中缺乏明确风/光本体词时，命中以下传统电源/水电/煤电关键词即判定为非风光误入
_SOFT_NON_RENEWABLE_NAME_RE = re.compile(
    r"(?:热电|火电|煤电|燃煤|燃气|燃机|水电|核电|生物质|余热|背压|煤矸石|瓦斯发电|沼气发电|大渡河|枕头坝|中煤广元|西柏坡.*发电|石洞口.*电厂|抽蓄)"
)
_SOFT_NON_RENEWABLE_EVIDENCE_RE = re.compile(
    r"(?:燃煤|煤电|火电|热电联产|超超临界|背压机组|汽轮机|水轮机|抽水蓄能|核电机组|生物质发电|垃圾焚烧|燃气轮机|上大压小|煤矸石)"
)
_WIND_HINT_RE = re.compile(r"(?:风电|风力|风机|海风)")
_SOLAR_HINT_RE = re.compile(r"(?:光伏|太阳能|光热|农光|渔光|牧光|沙戈荒光伏)")
_TABLE_SKIP_ACTION_RE = re.compile(r"(?:注销|撤销|延续|登记事项变更|法定代表人|企业住所|住所变更|名称变更)")
_BUREAU_PROVINCE_MAP: dict[str, str] = {
    "新疆能源监管办": "新疆维吾尔自治区",
    "山西能源监管办": "山西省",
    "山东能源监管办": "山东省",
    "甘肃能源监管办": "甘肃省",
    "江苏能源监管办": "江苏省",
    "浙江能源监管办": "浙江省",
    "云南能源监管办": "云南省",
    "四川能源监管办": "四川省",
    "河南能源监管办": "河南省",
    "湖南能源监管办": "湖南省",
    "贵州能源监管办": "贵州省",
    "福建能源监管办": "福建省",
}


_PROVINCE_ONLY_PREFIXES = frozenset(
    {alias for alias, _ in _PROVINCE_ALIASES}
    | {std for _, std in _PROVINCE_ALIASES}
    | {std.rstrip("省市") for _, std in _PROVINCE_ALIASES}
)


def is_synthetic_or_unnamed(name: str) -> bool:
    """识别无真实场站名的占位符名称（如 `(OSM-1595609758)` 或仅写「广西光伏电站」的省名占位词），不误杀真实短站名。"""
    clean = (name or "").strip()
    if len(clean) < 3:
        return True
    if _SYNTHETIC_OSM_RE.search(clean):
        return True
    m = re.fullmatch(r"([\u4e00-\u9fa5]{2,8})(?:光伏电站|风电场|光伏项目|风电项目)", clean)
    if m and m.group(1) in _PROVINCE_ONLY_PREFIXES:
        return True
    return False


def is_non_renewable_station(name: str, evidence: str = "") -> tuple[bool, str]:
    """硬拦截误标的火电/煤电/热电/水电/核电/独立储能等非风光项目，同时放行水光互补/煤电厂配建光伏等真实风光场站。"""
    n = (name or "").strip()
    ev = (evidence or "").strip()
    has_explicit_ws = bool(_EXPLICIT_WS_PROJECT_RE.search(n))
    m_hard = _HARD_NON_RENEWABLE_RE.search(n)
    if m_hard and not (has_explicit_ws and m_hard.group(0) != "上大压小"):
        return True, f"命中非风光电源特征「{m_hard.group(0)}」"
    if not has_explicit_ws:
        m_name = _SOFT_NON_RENEWABLE_NAME_RE.search(n)
        if m_name:
            return True, f"项目名称命中传统电源/非风光词「{m_name.group(0)}」且无风光标识"
        if ev and not _EXPLICIT_WS_PROJECT_RE.search(ev):
            m_ev = _SOFT_NON_RENEWABLE_EVIDENCE_RE.search(ev)
            if m_ev:
                return True, f"原文依据命中传统电源/非风光词「{m_ev.group(0)}」"
    return False, ""


_DISTRIBUTED_ROOFTOP_RE = re.compile(r"(?:屋顶|屋面|分布式|户用|车棚|rooftop|distributed)", re.IGNORECASE)
_DISTRIBUTED_ROOFTOP_ZH_RE = re.compile(r"(?:屋顶|屋面|分布式|户用|车棚|厂房[^\n]{0,8}光伏|产业园[^\n]{0,12}分布式)")
_UTILITY_GROUND_PROTECT_RE = re.compile(r"(?:渔光|农光|牧光|林光|水面|地面|荒漠|戈壁|沙戈荒|集中式)")
_EXPLICIT_BUILDING_ROOF_RE = re.compile(r"(?:屋顶|屋面|车棚|厂房|园区|户用)")
_QUOTED_PROJECT_TAG_RE = re.compile(r"[“\"「《]([\u4e00-\u9fa5A-Za-z0-9]{3,14})[”\"」》]")
_PARENT_AGGREGATE_HINT_RE = re.compile(r"(?:基地|示范项目|工程|总容量|合计|总计|第一批|第二批|第三批|一期|二期|三期|新能源项目|风电项目|光伏项目)")


def is_distributed_rooftop_pv(
    name: str,
    stype: str,
    capacity_kw: float | None,
    *,
    title: str = "",
    source: str = "",
) -> tuple[bool, str]:
    """严防屋顶/园区/户用分布式光伏混入集中式单站主库（严格对齐国能发新能规〔2025〕7 号：一般工商业 ≤6 MW、大型工商业 ≤50 MW）。"""
    if stype != "solar":
        return False, ""
    n = (name or "").strip()
    t = (title or "").strip()
    combined = f"{n} {t}".strip()
    cap = float(capacity_kw or 0.0)
    # 能源局发电类许可公告及建档立卡集中式(PPC)编码均已按官方口径严格区分分布式光伏，绝不因公告标题含「不含户用光伏」误杀
    if source == "nea_jdlk":
        return False, ""
    if source in {"nea_license", "nea_backfill"}:
        if cap <= 6000.0 and _DISTRIBUTED_ROOFTOP_RE.search(n):
            return True, "≤6 MW 屋顶/分布式光伏（已在独立分布式台账核算，不混入集中式主库）"
        return False, ""
    # 保护大型地面/农光/渔光互补集中式电站（避免标题误含“分布式”误杀，但明确写屋顶/车棚/厂房的除外）
    if _UTILITY_GROUND_PROTECT_RE.search(n) and not _EXPLICIT_BUILDING_ROOF_RE.search(n):
        return False, ""
    if cap <= 6000.0 and _DISTRIBUTED_ROOFTOP_RE.search(combined):
        return True, "≤6 MW 屋顶/分布式光伏（已在独立分布式台账核算，不混入集中式主库）"
    if cap <= 50000.0 and _DISTRIBUTED_ROOFTOP_ZH_RE.search(combined):
        return True, "≤50 MW 工商业/屋顶分布式光伏（按国能发新能规〔2025〕7号已在独立分布式台账核算，不混入集中式主库）"
    return False, ""


def extract_quoted_project_tags(text: str) -> set[str]:
    """提取标题/站名中带引号的专有工程代号（如「阿电入乌」「疆电入渝」），辅助跨媒体同项目防重。"""
    tags: set[str] = set()
    generic = {"渔光互补", "农光互补", "牧光互补", "风光互补", "光储一体", "源网荷储", "多能互补", "沙戈荒", "十四五", "十五五"}
    for m in _QUOTED_PROJECT_TAG_RE.finditer(text or ""):
        tok = m.group(1).strip()
        if tok and tok not in generic and len(tok) >= 3:
            tags.add(tok)
    return tags


def filter_parent_child_duplicates(
    items: list[dict[str, Any]],
    *,
    cap_key: str = "capacity_mw",
    tol: float = 0.025,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """同篇报道/同源 URL 内父子容量加和防重：若某大项目容量精确等于同类型 2~4 个子场站之和（±2.5%），保留细粒度子场站并剔除汇总父项目。"""
    if len(items) < 3:
        return list(items), []

    from itertools import combinations

    def _cap(rec: dict[str, Any]) -> float:
        val = rec.get(cap_key)
        if val is None and cap_key == "capacity_mw" and rec.get("capacity_kw") is not None:
            val = float(rec["capacity_kw"]) / 1000.0
        try:
            return float(val) if val is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    drop_indices: set[int] = set()
    by_type: dict[str, list[int]] = {}
    for idx, rec in enumerate(items):
        st = str(rec.get("type") or "")
        if st in {"wind", "solar"} and _cap(rec) > 0:
            by_type.setdefault(st, []).append(idx)

    for _st, idxs in by_type.items():
        if len(idxs) < 3:
            continue
        ordered = sorted(idxs, key=lambda i: _cap(items[i]), reverse=True)
        for p_idx in ordered:
            if p_idx in drop_indices:
                continue
            p_rec = items[p_idx]
            p_cap = _cap(p_rec)
            p_name = str(p_rec.get("name") or "")
            p_prov = str(p_rec.get("province") or "")
            children = [
                c_idx
                for c_idx in ordered
                if c_idx != p_idx
                and c_idx not in drop_indices
                and _cap(items[c_idx]) < p_cap * 0.92
                and (not p_prov or not items[c_idx].get("province") or items[c_idx].get("province") == p_prov)
            ]
            if len(children) < 2:
                continue
            max_k = min(4, len(children))
            matched_subset = False
            for k in range(2, max_k + 1):
                for comb in combinations(children[:10], k):
                    s = sum(_cap(items[ci]) for ci in comb)
                    if s > 0 and abs(s - p_cap) / p_cap <= tol:
                        # 确认大项具有总项目/分批/基地汇总命名特征，或名称显著长于子场站，避免误删恰好凑整的独立场站
                        child_max_len = max(len(str(items[ci].get("name") or "")) for ci in comb)
                        if _PARENT_AGGREGATE_HINT_RE.search(p_name) or len(p_name) >= child_max_len + 4:
                            drop_indices.add(p_idx)
                            matched_subset = True
                            break
                if matched_subset:
                    break

    kept = [rec for idx, rec in enumerate(items) if idx not in drop_indices]
    dropped = [rec for idx, rec in enumerate(items) if idx in drop_indices]
    return kept, dropped


# ---------------- L1: Canonical URL Normalization ---------------- #


def canonicalize_url(url: str) -> str:
    """规范化 URL（统一 https、小写主机、剔除追踪参数与锚点、统一 index 路径），防止同文异链重复解析。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = "https" if parsed.scheme.lower() in {"http", "https"} else parsed.scheme.lower()
    netloc = (parsed.hostname or "").lower()
    if parsed.port and not ((scheme == "https" and parsed.port == 443) or (scheme == "http" and parsed.port == 80)):
        netloc = f"{netloc}:{parsed.port}"
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    path = re.sub(r"/index\.(?:html?|shtml)$", "/", path, flags=re.IGNORECASE)
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    clean_query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    clean_query_pairs.sort()
    query = urlencode(clean_query_pairs)
    return urlunparse((scheme, netloc, path, "", query, ""))


def canonical_url_hash(url: str) -> str:
    norm = canonicalize_url(url)
    return hashlib.sha256((norm or url.strip()).encode("utf-8")).hexdigest()[:32]


# ---------------- L2: Cleaned Content Hash + 64-bit SimHash ---------------- #


def normalize_for_fingerprint(text: str) -> str:
    cleaned = _BOILERPLATE_RE.sub("", text or "")
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"\b20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}[日]?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?", "", cleaned)
    return _PUNCT_WS_RE.sub("", cleaned).lower()


def content_sha256(text: str) -> str:
    norm = normalize_for_fingerprint(text)
    if len(norm) < 40:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def simhash64(text: str) -> int | None:
    """基于确定性 blake2b 的 64-bit 汉字 3-gram + 容量词加权 SimHash，用于跨媒体洗稿/转载近似判重。"""
    norm = normalize_for_fingerprint(text)
    if len(norm) < 120:
        return None
    # 控制计算长度（前 3000 有效字符足够稳定表征正文主体）
    sample = norm[:3000]
    features: dict[str, int] = {}
    for i in range(0, len(sample) - 2):
        gram = sample[i : i + 3]
        features[gram] = features.get(gram, 0) + 1
    # 给文中的容量数值词赋予更高权重，避免不同容量但模板相近的短讯误判为重复
    for m in _CAP_TOKEN_RE.finditer(text or ""):
        tok = f"cap:{m.group(1)}{m.group(2).lower()}"
        features[tok] = features.get(tok, 0) + 6

    v = [0] * 64
    for feat, weight in features.items():
        h = int.from_bytes(hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest(), "big")
        for bit in range(64):
            if (h >> bit) & 1:
                v[bit] += weight
            else:
                v[bit] -= weight
    fp = 0
    for bit in range(64):
        if v[bit] > 0:
            fp |= 1 << bit
    return fp


def simhash_to_hex(fp: int | None) -> str:
    if fp is None:
        return ""
    return f"{fp:016x}"


def hamming_distance_hex(h1: str, h2: str) -> int:
    if not h1 or not h2 or len(h1) != 16 or len(h2) != 16:
        return 64
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except ValueError:
        return 64


# ---------------- L3: Zero-LLM Cross-Media Event Signature ---------------- #


def _extract_capacity_mw_from_text(text: str) -> float | None:
    best: float | None = None
    for m in _CAP_TOKEN_RE.finditer(text or ""):
        try:
            val = float(m.group(1))
        except ValueError:
            continue
        unit = m.group(2).lower()
        if unit == "gw":
            mw = val * 1000.0
        elif unit in {"mw", "兆瓦"}:
            mw = val
        elif unit == "万千瓦":
            mw = val * 10.0
        elif unit in {"kw", "千瓦"}:
            mw = val / 1000.0
        else:
            continue
        if MIN_CAPACITY_MW <= mw <= 15000.0:
            best = round(mw, 3)
            break
    return best


def _extract_province_from_text(text: str) -> str:
    for alias, std in _PROVINCE_ALIASES:
        if alias in (text or ""):
            return std
    return ""


def _extract_geo_tokens(title: str, province: str) -> list[str]:
    clean = re.sub(r"\d+(?:\.\d+)?\s*(?:GW|MW|kW|MWh|万千瓦|兆瓦|千瓦|台|期)", " ", title or "", flags=re.IGNORECASE)
    if province:
        for alias, std in _PROVINCE_ALIASES:
            if std == province:
                clean = clean.replace(alias, " ")
        clean = clean.replace(province, " ")
    chunks = re.findall(r"[\u4e00-\u9fa5]{2,}", clean)
    tokens: list[str] = []
    for ch in chunks:
        # 剥除常见尾部通用词
        stripped = ch
        for sw in sorted(_EVENT_STOPWORDS, key=len, reverse=True):
            if sw in stripped:
                stripped = stripped.replace(sw, " ")
        for piece in stripped.split():
            if len(piece) >= 2 and piece not in _EVENT_STOPWORDS and piece not in tokens:
                tokens.append(piece[:6])
    return tokens[:6]


def extract_event_signature(title: str, text: str = "") -> dict[str, Any] | None:
    """为单项目并网快讯提取轻量事件签名（省份 + 类型 + 容量MW + 地名/项目核心词），用于 L3 跨媒体零 LLM 去重。"""
    head = f"{title or ''}\n{(text or '')[:450]}"
    has_wind = bool(_WIND_HINT_RE.search(title or ""))
    has_solar = bool(_SOLAR_HINT_RE.search(title or ""))
    # 若标题同时出现风光互补或多项目汇总，不做单项目事件签名跳过，避免漏抽多场站报道
    if has_wind and has_solar:
        return None
    if not has_wind and not has_solar:
        has_wind = bool(_WIND_HINT_RE.search(head))
        has_solar = bool(_SOLAR_HINT_RE.search(head))
        if has_wind == has_solar:
            return None
    stype = "wind" if has_wind else "solar"
    cap_mw = _extract_capacity_mw_from_text(title or "") or _extract_capacity_mw_from_text((text or "")[:450])
    if cap_mw is None:
        return None
    prov = _extract_province_from_text(title or "") or _extract_province_from_text((text or "")[:450])
    if not prov:
        return None
    tokens = _extract_geo_tokens(title or "", prov)
    if not tokens:
        return None
    return {
        "province": prov,
        "type": stype,
        "capacity_mw": cap_mw,
        "tokens": tokens,
        "sig_str": f"{prov}|{stype}|{cap_mw:.1f}|{','.join(tokens)}",
    }


def event_signatures_match(sig_a: dict[str, Any] | None, sig_b_str: str) -> bool:
    """判断两篇快讯是否指向同一中国新能源场站并网事件（同省 + 同类型 + 容量误差 <= 5% + 核心地名/项目词重合）。"""
    if not sig_a or not sig_b_str:
        return False
    parts = sig_b_str.split("|", 3)
    if len(parts) != 4:
        return False
    prov_b, type_b, cap_b_str, toks_b_str = parts
    if sig_a["province"] != prov_b or sig_a["type"] != type_b:
        return False
    try:
        cap_b = float(cap_b_str)
    except ValueError:
        return False
    cap_a = float(sig_a["capacity_mw"])
    if max(cap_a, cap_b) <= 0 or abs(cap_a - cap_b) / max(cap_a, cap_b) > 0.05:
        return False
    toks_b = [t for t in toks_b_str.split(",") if len(t) >= 2]
    for ta in sig_a["tokens"]:
        for tb in toks_b:
            if ta == tb or (len(ta) >= 2 and (ta in tb or tb in ta)):
                return True
    return False


# ---------------- L4: Zero-LLM Structured NEA Table Parser ---------------- #


def _parse_row_capacity_kw(text: str, *, header_unit: str = "", raw_cap_cell: str = "") -> float | None:
    """优先提取许可事项中的总容量/新建机组容量（kW），兼容 300(MW) 括号单位与表头单位（如 装机容量(MW)）。"""
    # 优先抓「总容量 XX MW」或「新建...容量 XX MW」
    m_total = re.search(
        r"(?:总装机|总容量|装机容量|装机规模|容量)[^0-9]{0,6}(\d+(?:\.\d+)?)\s*[（(]?\s*(万千瓦|兆瓦|千瓦|gw|mw|kw)\s*[）)]?",
        text,
        re.IGNORECASE,
    )
    target_text = m_total.group(0) if m_total else text
    mw = _extract_capacity_mw_from_text(target_text)
    if mw is None and header_unit and raw_cap_cell:
        m_num = re.search(r"(\d+(?:\.\d+)?)", raw_cap_cell)
        if m_num:
            mw = _extract_capacity_mw_from_text(f"{m_num.group(1)} {header_unit}")
    if mw is None:
        return None
    return round(mw * 1000.0, 1)


_HBJ_PDF_ROW_RE = re.compile(
    r"^\s*\d+\s+([^\s]{4,60}(?:公司|电厂|电站|风电场|发电厂|分公司|项目部))\s+"
    r"(新申请|许可事项变更|登记事项变更|延续|续期|注销|变更)\s+"
    r"(\d+(?:\.\d+)?|/)\s+([\dA-Za-z-]{6,})"
)
# 国家能源局电力业务许可证编码第 3-5 位省级机构代码（华北区域：101北京/102天津/103河北/105内蒙古）
_NEA_LICENSE_PROV_MAP: dict[str, str] = {
    "101": "北京市",
    "102": "天津市",
    "103": "河北省",
    "105": "内蒙古自治区",
}


def _parse_hbj_plain_pdf_table(text: str, bureau_name: str = "") -> tuple[list[dict[str, Any]], bool]:
    """解析华北能源监管局等纯文本 PDF 发电类许可表格（格式：`序号 单位名称 许可类型 容量（MW） 许可证号`），零 LLM 提取。"""
    s = text or ""
    if "电力业务许可审批企业名单" not in s and "容量（MW）" not in s and "容量(MW)" not in s:
        return [], True
    # 定位到「一、电力业务许可审批企业名单」之后再截断「二、承装（修、试）」，避免被正文开头的《承装（修、试）管理办法》提前截断
    start = s.find("电力业务许可审批企业名单")
    if start < 0:
        start = s.find("容量（MW）")
    if start < 0:
        start = s.find("容量(MW)")
    if start < 0:
        start = 0
    cut = s.find("承装（修、试）", start)
    if cut < 0:
        cut = s.find("承装(修、试)", start)
    section = s[start:cut] if cut > start + 20 else s[start:]
    default_prov = _BUREAU_PROVINCE_MAP.get(bureau_name, "")
    extracted: list[dict[str, Any]] = []
    ambiguous = 0
    seen_rows = 0
    from .. import site_forecast

    for ln in section.splitlines():
        m = _HBJ_PDF_ROW_RE.match(ln.strip())
        if not m:
            continue
        seen_rows += 1
        entity_name, action_txt, cap_str, lic_no = (
            m.group(1).strip(),
            m.group(2).strip(),
            m.group(3).strip(),
            m.group(4).strip(),
        )
        if cap_str == "/" or _TABLE_SKIP_ACTION_RE.search(action_txt):
            continue
        try:
            mw = float(cap_str)
        except ValueError:
            continue
        cap_kw = round(mw * 1000.0, 1)
        if cap_kw < MIN_CAPACITY_KW:
            continue
        if _NON_RENEWABLE_RE.search(entity_name) and not (_WIND_HINT_RE.search(entity_name) or _SOLAR_HINT_RE.search(entity_name)):
            continue
        has_wind = bool(_WIND_HINT_RE.search(entity_name))
        has_solar = bool(_SOLAR_HINT_RE.search(entity_name))
        if has_wind == has_solar:
            ambiguous += 1
            continue
        stype = "wind" if has_wind else "solar"
        lic_prov = _NEA_LICENSE_PROV_MAP.get(lic_no[2:5], "") if len(lic_no) >= 5 else ""
        prov = site_forecast._normalize_province(_extract_province_from_text(entity_name) or lic_prov or default_prov)
        extracted.append(
            {
                "name": entity_name[:140],
                "type": stype,
                "capacity_mw": round(mw, 3),
                "capacity_kw": cap_kw,
                "province": prov,
                "city": "",
                "district": "",
                "location_hint": "",
                "owner_name": entity_name[:100] if "公司" in entity_name else "",
                "status": "operating",
                "evidence": ln.strip()[:140],
            }
        )
    if seen_rows == 0:
        return [], True
    return extracted, False


def _match_table_header(cells: list[str]) -> dict[str, Any] | None:
    """识别含企业/项目名称及容量/许可事项列的发电类表头，跳过纯承装（修、试）等级表头。"""
    if len(cells) < 3:
        return None
    joined = " ".join(cells)
    if not any(k in joined for k in ("企业名称", "申请企业", "单位名称", "项目名称")):
        return None
    if not any(k in joined for k in ("许可事项", "装机", "容量", "机组", "申请事项", "许可内容", "许可类型")):
        return None
    # 承装（修、试）表头多含「承装」「等级」，不含「容量」「机组」「许可内容」时直接跳过，继续找后面的发电类表
    if any(k in joined for k in ("承装", "承修", "承试", "类别和等级")) and not any(k in joined for k in ("容量", "机组", "装机", "许可内容")):
        return None

    name_col = cat_col = action_col = detail_col = cap_col = addr_col = -1
    cap_header_unit = ""
    for ci, h in enumerate(cells):
        if name_col < 0 and any(k in h for k in ("项目名称", "企业名称", "申请企业", "单位名称")):
            name_col = ci
        elif cat_col < 0 and any(k in h for k in ("类别", "许可证类别", "业务类别")):
            cat_col = ci
        elif action_col < 0 and any(k in h for k in ("申请事项", "办理类型", "事项类型", "申请类型", "许可性质", "许可类型")):
            action_col = ci
        elif cap_col < 0 and any(k in h for k in ("装机容量", "装机规模", "总容量", "许可机组及容量", "容量")):
            cap_col = ci
            mu = re.search(r"[（(]\s*(GW|MW|kW|万千瓦|兆瓦|千瓦)\s*[）)]", h, re.IGNORECASE)
            if mu:
                cap_header_unit = mu.group(1)
        elif detail_col < 0 and any(k in h for k in ("许可事项", "许可内容", "业务内容", "机组", "备注")):
            detail_col = ci
        elif addr_col < 0 and any(k in h for k in ("地址", "地区", "所在地", "市", "县")):
            addr_col = ci
    if name_col < 0 or (detail_col < 0 and cap_col < 0):
        return None
    return {
        "name_col": name_col,
        "cat_col": cat_col,
        "action_col": action_col,
        "detail_col": detail_col,
        "cap_col": cap_col,
        "cap_header_unit": cap_header_unit,
        "addr_col": addr_col,
    }


def parse_structured_nea_table(
    text: str,
    bureau_name: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    """L4 规则直解：尝试零 LLM 直接解析表头规范的能源局发电类电力业务许可表格（支持多表公告如河南办及华北局纯文本 PDF 表）。

    返回 (items, needs_llm):
    - 若整篇表格结构清晰且所有含容量的发电类行都能明确判定类型（风/光/非风光），returns (items, False) -> 省掉整次 LLM 调用！
    - 若存在「新能源有限公司」等无法仅凭文字规则判断风/光的含容量行，或并非标准表格式公告，returns ([], True) -> 交由 LLM 精细解析。
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if "|" in ln]
    if len(lines) < 2:
        return _parse_hbj_plain_pdf_table(text, bureau_name=bureau_name)

    default_prov = _BUREAU_PROVINCE_MAP.get(bureau_name, "")
    extracted: list[dict[str, Any]] = []
    ambiguous_rows = 0
    seen_data_rows = 0
    found_any_header = False
    active_hdr: dict[str, Any] | None = None

    from .. import site_forecast

    for ln in lines:
        cells = [c.strip() for c in ln.split("|") if c.strip()]
        if len(cells) < 3:
            continue
        # 检测新表格的表头（支持同页先「一、承装（修、试）」再「二、电力业务许可（发电类）」的多表公告）
        maybe_hdr = _match_table_header(cells)
        if maybe_hdr is not None:
            active_hdr = maybe_hdr
            found_any_header = True
            continue
        # 若遇到承装（修、试）新表头，重置 active_hdr 以免把承装行错读为发电类行
        joined_line = " ".join(cells)
        if any(k in joined_line for k in ("企业名称", "单位名称")) and any(k in joined_line for k in ("承装", "类别和等级")):
            active_hdr = None
            continue
        if active_hdr is None:
            continue

        name_col = active_hdr["name_col"]
        cat_col = active_hdr["cat_col"]
        action_col = active_hdr["action_col"]
        detail_col = active_hdr["detail_col"]
        cap_col = active_hdr["cap_col"]
        cap_header_unit = active_hdr["cap_header_unit"]
        addr_col = active_hdr["addr_col"]

        if len(cells) <= name_col:
            continue
        if any(k in cells[name_col] for k in ("企业名称", "项目名称", "单位名称")):
            continue
        seen_data_rows += 1
        row_text = " | ".join(cells)
        cat_txt = cells[cat_col] if 0 <= cat_col < len(cells) else ""
        action_txt = cells[action_col] if 0 <= action_col < len(cells) else ""
        detail_txt = cells[detail_col] if 0 <= detail_col < len(cells) else ""
        cap_txt = cells[cap_col] if 0 <= cap_col < len(cells) else detail_txt
        addr_txt = cells[addr_col] if 0 <= addr_col < len(cells) else ""
        entity_name = cells[name_col]

        if cat_txt and any(k in cat_txt for k in ("承装", "承修", "承试", "供电", "输电")):
            continue
        if _TABLE_SKIP_ACTION_RE.search(action_txt) and not re.search(r"新建|新增|扩建|投产", f"{detail_txt} {cap_txt}"):
            continue
        if _NON_RENEWABLE_RE.search(row_text) and not (_WIND_HINT_RE.search(row_text) or _SOLAR_HINT_RE.search(row_text)):
            continue

        cap_kw = _parse_row_capacity_kw(
            f"{cap_txt} {detail_txt} {entity_name}",
            header_unit=cap_header_unit,
            raw_cap_cell=cells[cap_col] if 0 <= cap_col < len(cells) else "",
        )
        if cap_kw is None or cap_kw < MIN_CAPACITY_KW:
            continue

        has_wind = bool(_WIND_HINT_RE.search(row_text))
        has_solar = bool(_SOLAR_HINT_RE.search(row_text))
        if has_wind == has_solar:
            # 含 5 MW+ 发电容量但行内没写清是风电还是光伏（如「XX新能源有限公司 69.98MW」），交 LLM 判断
            ambiguous_rows += 1
            continue

        stype = "wind" if has_wind else "solar"
        prov = site_forecast._normalize_province(_extract_province_from_text(f"{entity_name} {addr_txt} {detail_txt}") or default_prov)
        extracted.append(
            {
                "name": entity_name[:140],
                "type": stype,
                "capacity_mw": round(cap_kw / 1000.0, 3),
                "capacity_kw": cap_kw,
                "province": prov,
                "city": "",
                "district": "",
                "location_hint": addr_txt[:80],
                "owner_name": entity_name[:100] if "公司" in entity_name else "",
                "status": "operating",
                "evidence": row_text[:140],
            }
        )

    if not found_any_header or seen_data_rows == 0:
        return _parse_hbj_plain_pdf_table(text, bureau_name=bureau_name)
    if ambiguous_rows > 0:
        return [], True
    return extracted, False
