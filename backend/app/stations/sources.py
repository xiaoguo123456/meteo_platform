"""公开结构化/半结构化场站数据源采集器（OSM Overpass 增量 + 能源局发电许可公告 + 能源局月报统计 + 通用网页解析）。"""
from __future__ import annotations

import asyncio
import ipaddress
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .geocode import is_in_china_bbox, province_for_point

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
}

# 优先使用高可用多槽位镜像，避免单一公网 Overpass 网关 504
OVERPASS_ENDPOINTS = (
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
)

# 将全国拆分为 6 个紧凑区域切片，避免单次大范围 bbox 触发 Overpass 估算超限 / 504 超时
OSM_CHINA_TILES: tuple[tuple[str, tuple[float, float, float, float]], ...] = (
    ("西北疆甘", (36.0, 73.5, 49.2, 102.0)),
    ("青宁蒙西", (34.0, 96.0, 44.5, 112.0)),
    ("华北蒙东", (36.0, 112.0, 46.5, 123.0)),
    ("东北三省", (40.5, 120.0, 53.5, 135.1)),
    ("华东华中", (26.5, 109.0, 36.0, 123.0)),
    ("西南华南", (18.2, 97.5, 32.0, 117.5)),
)

# 国家能源局区域监管局公开行政许可公告列表页（优先收录正文含直出表格的监管局）
NEA_LICENSE_FEEDS: tuple[tuple[str, str], ...] = (
    ("东北能源监管局", "https://dbj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("华东能源监管局", "https://hdj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("华北能源监管局", "https://hbj.nea.gov.cn/xxgk/fdzdgknr/xxxkxxgk/xzxkjggk/index.html"),
    ("西北能源监管局", "https://xbj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("南方能源监管局", "https://nfj.nea.gov.cn/xwzx/tzgg/index.html"),
)

NEA_STATS_FEEDS: tuple[str, ...] = (
    "https://www.nea.gov.cn/sjzz/xny/index.htm",
    "https://www.nea.gov.cn/xwzx/index.htm",
)

_CAPACITY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万千瓦|兆瓦|千瓦|(?:gw|mw|kw|w)(?![a-zA-Z]))", re.IGNORECASE)
_LICENSE_KEYWORDS = ("电力业务许可", "行政许可公告", "行政许可通告", "准予许可", "发电类", "告知承诺制许可")
_LICENSE_EXCLUDE = ("注销", "撤销", "承装", "修、试", "售电公司", "供电类", "提醒", "问答手册")
_STATS_KEYWORDS = (
    "全国电力工业统计数据",
    "全国电力统计数据",
    "可再生能源并网运行情况",
    "风光累计装机",
    "风电太阳能发电新增装机",
)


class _HtmlCleaner(HTMLParser):
    """把含表格的政务/新闻 HTML 转为干净结构化文本，保留行与单元格分隔，便于 LLM 精准抽取。"""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header"}
    BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "tr", "br", "section", "article"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title = ""
        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_link_text: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = True
        elif t == "a":
            href = dict(attrs).get("href")
            if href:
                self._cur_href = href.strip()
                self._cur_link_text = []
        elif t in {"td", "th"}:
            self._chunks.append(" | ")
        elif t in self.BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = False
        elif t == "a" and self._cur_href is not None:
            label = " ".join("".join(self._cur_link_text).split())
            if label:
                self.links.append((self._cur_href, label))
            self._cur_href = None
            self._cur_link_text = []
        elif t in self.BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data
            return
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        self._chunks.append(data)

    def cleaned_text(self) -> str:
        raw = "".join(self._chunks)
        lines = []
        for line in raw.splitlines():
            compact = " ".join(line.split())
            if compact:
                lines.append(compact)
        return "\n".join(lines)


def html_to_clean_text(html: str, base_url: str = "") -> tuple[str, str, list[tuple[str, str]]]:
    parser = _HtmlCleaner()
    parser.feed(html)
    title = " ".join(parser.title.split())
    resolved_links: list[tuple[str, str]] = []
    seen: set[str] = set()
    for href, label in parser.links:
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        full = urljoin(base_url, href) if base_url else href
        if full not in seen:
            seen.add(full)
            resolved_links.append((full, label))
    return title, parser.cleaned_text(), resolved_links


def parse_capacity_kw(raw: Any) -> float | None:
    """解析 OSM 或文本中的容量表达（如 '150 MW' / '20万千瓦' / '50000' -> kW）。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    m = _CAPACITY_RE.search(text)
    if m:
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit in {"gw"}:
            return round(val * 1_000_000.0, 1)
        if unit in {"mw", "兆瓦"}:
            return round(val * 1000.0, 1)
        if unit in {"万千瓦"}:
            return round(val * 10_000.0, 1)
        if unit in {"kw", "千瓦"}:
            return round(val, 1)
        if unit == "w":
            return round(val / 1000.0, 1)
    # 纯数字默认按 OSM 常见 MW 或已标注 W 谨慎忽略，仅接受带单位的值避免误判
    return None


def _decode_response(resp: httpx.Response) -> str:
    content = resp.content
    ct = (resp.headers.get("content-type") or "").lower()
    if "gbk" in ct or "gb2312" in ct or "gb18030" in ct:
        return content.decode("gb18030", errors="replace")
    head = content[:2048].decode("ascii", errors="ignore").lower()
    if "charset=gb" in head or "charset=\"gb" in head:
        return content.decode("gb18030", errors="replace")
    return content.decode("utf-8", errors="replace")


def _assert_public_http_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("仅支持合法的 http/https 网址")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("不允许访问内网或本机地址")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        raise ValueError("不允许访问内网或保留 IP 地址")


async def fetch_webpage_text(url: str, timeout: float = 18.0) -> tuple[str, str, list[tuple[str, str]]]:
    _assert_public_http_url(url)
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        _assert_public_http_url(str(resp.url))
        resp.raise_for_status()
        if len(resp.content) > 3 * 1024 * 1024:
            raise ValueError("目标页面体积超过 3 MB，请粘贴公告文本或选择网页正文链接")
        html = _decode_response(resp)
    return html_to_clean_text(html, str(resp.url))


async def _query_overpass_tile(
    client: httpx.AsyncClient,
    bbox: tuple[float, float, float, float],
    since_iso: str,
    endpoints: list[str],
) -> tuple[list[dict[str, Any]], str] | None:
    s, w, n, e = bbox
    query = (
        f"[out:json][timeout:18];\n"
        f"(\n"
        f'  way["power"="plant"]["plant:source"="wind"](newer:"{since_iso}")({s},{w},{n},{e});\n'
        f'  way["power"="plant"]["plant:source"="solar"](newer:"{since_iso}")({s},{w},{n},{e});\n'
        f");\n"
        f"out center tags 50;\n"
    )
    for ep in endpoints:
        try:
            resp = await client.post(ep, data={"data": query})
            resp.raise_for_status()
            body = resp.json()
            return list(body.get("elements") or []), ep
        except Exception:
            continue
    return None


async def fetch_osm_incremental(lookback_days: int = 30) -> list[dict[str, Any]]:
    """通过 Overpass API 按紧凑区域切片轻量增量抓取近 N 天中国境内新增/变更的 OSM 风光场站。"""
    since_iso = (datetime.now(timezone.utc) - timedelta(days=max(1, min(lookback_days, 90)))).strftime("%Y-%m-%dT%H:%M:%SZ")
    endpoints = list(OVERPASS_ENDPOINTS)
    raw_elements: dict[str, dict[str, Any]] = {}
    tiles_ok = 0

    async with httpx.AsyncClient(
        headers={"User-Agent": "QingchuanMeteo/1.2 (+https://meteo.weishenai.cn)"},
        timeout=26.0,
    ) as client:
        for idx, (_region_label, bbox) in enumerate(OSM_CHINA_TILES):
            if idx > 0:
                await asyncio.sleep(0.6)
            hit = await _query_overpass_tile(client, bbox, since_iso, endpoints)
            if hit is None:
                continue
            elems, winner_ep = hit
            tiles_ok += 1
            # 把最快响应的镜像排到首位，减少后续切片失败重试
            if winner_ep != endpoints[0]:
                endpoints = [winner_ep] + [ep for ep in endpoints if ep != winner_ep]
            for el in elems:
                uid = f"{el.get('type', 'way')}:{el.get('id')}"
                raw_elements[uid] = el

    if tiles_ok == 0:
        raise RuntimeError("OSM Overpass 全部公网镜像暂不可用或网关超时，已跳过本次 OSM 增量")

    items: list[dict[str, Any]] = []
    for elem in raw_elements.values():
        tags = elem.get("tags") or {}
        src_tag = str(tags.get("plant:source") or tags.get("generator:source") or "").lower()
        stype = "solar" if "solar" in src_tag else ("wind" if "wind" in src_tag else "")
        if not stype:
            continue
        center = elem.get("center") or {}
        lat = elem.get("lat", center.get("lat"))
        lon = elem.get("lon", center.get("lon"))
        if lat is None or lon is None:
            continue
        lat_f, lon_f = float(lat), float(lon)
        if not is_in_china_bbox(lon_f, lat_f):
            continue
        # 严格用本地省界多边形剔除切片边界框进来的境外场站
        province = province_for_point(lon_f, lat_f)
        if not province:
            continue
        raw_name = str(
            tags.get("name:zh") or tags.get("name:zh-Hans") or tags.get("name") or tags.get("operator") or ""
        ).strip()
        cap_kw = (
            parse_capacity_kw(tags.get("plant:output:electricity") or tags.get("generator:output:electricity"))
            or parse_capacity_kw(raw_name)
        )
        # 跳过既无名称又无数值容量的纯多边形轮廓，避免噪音灌入审核队列
        if not raw_name and cap_kw is None:
            continue
        name = raw_name or (
            f"{province.replace('省', '').replace('自治区', '').replace('维吾尔', '').replace('回族', '').replace('壮族', '')}"
            f"{'光伏电站' if stype == 'solar' else '风电场'} (OSM-{elem.get('id')})"
        )
        osm_uid = f"{elem.get('type', 'way')}{elem.get('id')}"
        items.append(
            {
                "name": name[:140],
                "type": stype,
                "capacity_kw": cap_kw,
                "latitude": round(lat_f, 6),
                "longitude": round(lon_f, 6),
                "province": province,
                "city": str(tags.get("addr:city") or "").strip(),
                "district": str(tags.get("addr:district") or tags.get("addr:county") or "").strip(),
                "owner_name": str(tags.get("operator") or tags.get("owner") or "").strip(),
                "project_status": "operating",
                "coord_precision": "exact_plant",
                "source": "osm",
                "source_id": osm_uid,
                "source_url": f"https://www.openstreetmap.org/{elem.get('type', 'way')}/{elem.get('id')}",
                "source_title": f"OSM {osm_uid}",
                "raw_excerpt": f"OSM tags: source={src_tag}, output={tags.get('plant:output:electricity') or '未标注'}, operator={tags.get('operator') or '—'}",
            }
        )
    return items


def _is_article_link(href: str, label: str) -> bool:
    """剔除栏目导航页（index.html/目录页）与过短菜单项，仅保留具体公告文章链接。"""
    clean_label = label.strip()
    if len(clean_label) < 8:
        return False
    path = urlparse(href).path.lower().rstrip("/")
    if not path or path.endswith(("index.html", "index.htm", "index.shtml")):
        return False
    return True


async def discover_nea_license_links(max_per_feed: int = 3) -> list[dict[str, str]]:
    """发现各区域能源监管局最新的发电类电力业务许可公示链接。"""
    discovered: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for bureau_name, list_url in NEA_LICENSE_FEEDS:
        try:
            _, _, links = await fetch_webpage_text(list_url, timeout=16.0)
        except Exception:
            continue
        picked = 0
        for href, label in links:
            if href in seen_urls or not _is_article_link(href, label):
                continue
            if not any(kw in label for kw in _LICENSE_KEYWORDS):
                continue
            if any(ex in label for ex in _LICENSE_EXCLUDE):
                continue
            seen_urls.add(href)
            discovered.append({"bureau": bureau_name, "url": href, "title": label})
            picked += 1
            if picked >= max_per_feed:
                break
    return discovered


async def discover_nea_stats_links(max_links: int = 3) -> list[dict[str, str]]:
    """发现国家能源局最新月度《全国电力工业统计数据》与季度《可再生能源并网运行情况》链接。"""
    discovered: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for list_url in NEA_STATS_FEEDS:
        try:
            _, _, links = await fetch_webpage_text(list_url, timeout=16.0)
        except Exception:
            continue
        for href, label in links:
            if href in seen_urls or not _is_article_link(href, label):
                continue
            if any(kw in label for kw in _STATS_KEYWORDS):
                seen_urls.add(href)
                discovered.append({"url": href, "title": label})
                if len(discovered) >= max_links:
                    return discovered
    return discovered
