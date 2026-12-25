"""公开结构化/半结构化场站数据源采集器（OSM Overpass 增量 + 能源局发电许可公告 + 能源局月报统计 + 通用网页解析）。"""
from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlparse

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

# 国家能源局全部 18 个派出机构（6 大区域监管局 + 12 个省级监管办）发电类许可公告列表页，覆盖全国 31 省
NEA_LICENSE_FEEDS: tuple[tuple[str, str], ...] = (
    ("东北能源监管局", "https://dbj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("南方能源监管局", "https://nfj.nea.gov.cn/xxgk/fdzdgknr/xzxk/index.html"),
    ("华北能源监管局", "https://hbj.nea.gov.cn/xxgk/fdzdgknr/xxxkxxgk/xzxkjggk/index.html"),
    ("西北能源监管局", "https://xbj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("华东能源监管局", "https://hdj.nea.gov.cn/dtyw/tzgg/index.html"),
    ("华中能源监管局", "https://hzj.nea.gov.cn/dtyw/xzxk/index.html"),
    ("新疆能源监管办", "https://xjb.nea.gov.cn/dtyw/tzgg/index.html"),
    ("山西能源监管办", "https://sxb.nea.gov.cn/dtyw/tzgg/index.html"),
    ("山东能源监管办", "https://sdb.nea.gov.cn/zxbs/xzxkgs/index.html"),
    ("甘肃能源监管办", "https://gsb.nea.gov.cn/xxgk/fdzdgknr/xzxk/index.html"),
    ("江苏能源监管办", "https://jsb.nea.gov.cn/dtyw/gg/index.html"),
    ("浙江能源监管办", "https://zjb.nea.gov.cn/dtyw/xkgsgg/index.html"),
    ("云南能源监管办", "https://ynb.nea.gov.cn/dtyw/gsgg/index.html"),
    ("四川能源监管办", "https://scb.nea.gov.cn/xxgk/xzxk/index.html"),
    ("河南能源监管办", "https://henb.nea.gov.cn/dtyw/jggg/index.html"),
    ("湖南能源监管办", "https://hunb.nea.gov.cn/dtyw/tzgg/xzxk/index.html"),
    ("贵州能源监管办", "https://gzb.nea.gov.cn/dtyw/tzgg/index.html"),
    ("福建能源监管办", "https://fjb.nea.gov.cn/dtyw/gzcnzgs/index.html"),
    ("福建能源监管办(公告)", "https://fjb.nea.gov.cn/dtyw/tzgg/index.html"),
)

# 实测可达的无 WAF 高产行业并网快讯源（风电 + 集中式光伏项目翻页 + 风光配储 + 央媒电力新闻）
NEWS_GRID_FEEDS: tuple[tuple[str, str, bool], ...] = (
    ("索比光伏项目", "https://news.solarbe.com/xiangmu/", True),
    ("北极星风电项目", "https://fd.bjx.com.cn/xm/", True),
    ("北极星风电要闻", "https://fd.bjx.com.cn/yw/", True),
    ("北极星储能项目", "https://chuneng.bjx.com.cn/xm/", True),
    ("中国电力新闻网", "https://www.cpnn.com.cn/news/xny/", True),
    ("世纪新能源光伏", "https://www.ne21.com/news/list-725.html", False),
    ("世纪新能源风电", "https://www.ne21.com/news/list-1683.html", False),
    ("中国能源网", "https://www.china5e.com/", False),
    ("索比光伏网", "https://news.solarbe.com/", False),
    ("世纪新能源网", "https://www.ne21.com/", False),
    ("维科网风电", "https://windpower.ofweek.com/", False),
    ("维科网光伏", "https://solar.ofweek.com/", False),
    ("中国能源报", "https://www.cnenergynews.cn/", False),
)

NEA_STATS_FEEDS: tuple[str, ...] = (
    "https://www.nea.gov.cn/sjzz/xny/index.htm",
    "https://www.nea.gov.cn/xwzx/index.htm",
)

_CAPACITY_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[（(]?\s*(万千瓦|兆瓦|千瓦|(?:gw|mw|kw|w)(?![a-zA-Z]))\s*[）)]?",
    re.IGNORECASE,
)
_HAS_MW_SIGNAL_RE = re.compile(
    r"\d+(?:\.\d+)?\s*[（(]?\s*(?:GW|MW|万千瓦|兆瓦|千瓦|kW)\s*[）)]?",
    re.IGNORECASE,
)
_TABLE_HEADER_CAP_UNIT_RE = re.compile(
    r"(?:装机容量|装机规模|总容量|总装机|容量|规模)[^\n]{0,14}[（(]\s*(?:GW|MW|万千瓦|兆瓦|千瓦|kW)\s*[）)]",
    re.IGNORECASE,
)
_LICENSE_KEYWORDS = (
    "电力业务许可",
    "电力业务许可证",
    "行政许可公告",
    "行政许可的公告",
    "行政许可通告",
    "行政许可决定",
    "行政许可的决定",
    "行政许可公示",
    "许可公告",
    "许可企业清单",
    "审批结果公示",
    "许可证办理情况",
    "准予许可",
    "发电类",
    "告知承诺制许可",
    "告知承诺许可",
    "一般程序许可",
    "一般流程许可",
)
_LICENSE_EXCLUDE = (
    "注销",
    "撤销",
    "承装",
    "修、试",
    "修,试",
    "售电公司",
    "供电类",
    "输电类",
    "机组延长服役",
    "延长服役",
    "保证安全施工",
    "防范违规代办",
    "责令",
    "提醒",
    "问答手册",
    "不保持",
    "未持续保持",
    "登记事项变更",
    "延续工作",
    "行政处罚",
)
_NEWS_GRID_KEYWORDS = ("并网", "投产", "送电", "发电", "全容量", "全容并网", "首批机组", "首台机组")
_NEWS_STRICT_GRID_KEYWORDS = ("并网", "投产", "送电", "全容量", "全容并网", "首批机组", "首台机组")
_NEWS_RENEWABLE_KEYWORDS = ("风电", "风机", "光伏", "风光", "光热", "太阳能", "新能源", "海风")
_NEWS_EXCLUDE = (
    "招标",
    "中标",
    "候选",
    "废止",
    "撤销",
    "签约",
    "开工",
    "核准",
    "备案",
    "规划",
    "优选",
    "建档立卡",
    "征求意见",
    "管理办法",
    "论坛",
    "屋顶",
    "户用",
    "十五五",
    "产线",
    "电池",
    "组件",
    "逆变器",
    "整机",
    "吊装",
    "单月",
    "累计装机",
    "新增装机",
    "突破",
    "出口",
    "太空光伏",
    "政策",
    "补贴",
    "电价",
    "哈萨克斯坦",
    "乌兹别克",
    "沙特",
    "阿联酋",
    "巴西",
    "智利",
    "越南",
    "印尼",
    "苏门答腊",
    "巴淡岛",
    "马来西亚",
    "泰国",
    "菲律宾",
    "印度",
    "巴基斯坦",
    "非洲",
    "南非",
    "埃及",
    "中东",
    "拉美",
    "墨西哥",
    "阿根廷",
    "土耳其",
    "欧洲",
    "澳洲",
    "美国",
    "日本",
    "韩国",
    "阿塞拜疆",
    "海外",
    "境外",
)
_STATS_KEYWORDS = (
    "全国电力工业统计数据",
    "全国电力统计数据",
    "可再生能源并网运行情况",
    "光伏发电建设情况",
    "风光累计装机",
    "风电太阳能发电新增装机",
)

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\ufeff]")
_LEADING_BADGE_RE = re.compile(r"^(?:\d+\s*图\s*|[·•▪■▶►\-—\s]+)+")
_TRAILING_DATE_RE = re.compile(r"\s+20\d{2}-\d{2}-\d{2}$")

_NEWS_TAIL_STOP_MARKERS = (
    "相关阅读",
    "相关新闻",
    "延伸阅读",
    "推荐阅读",
    "热门推荐",
    "猜你喜欢",
    "新闻排行榜",
    "最新活动",
    "往期推荐",
    "免责声明",
    "版权声明",
    "版权所有",
    "扫一扫在手机打开当前页",
    "上一篇：",
    "上一篇:",
    "下一篇：",
    "下一篇:",
    "责任编辑：",
    "责任编辑:",
)


def clean_article_title(title: str) -> str:
    """清洗列表抓取的标题噪声（如 `3图 `、前导圆点 `·`、零宽字符与尾部日期后缀）。"""
    s = _ZERO_WIDTH_RE.sub("", title or "")
    s = " ".join(s.split())
    s = _LEADING_BADGE_RE.sub("", s)
    s = _TRAILING_DATE_RE.sub("", s)
    return s.strip()


def extract_news_main_body(text: str, title: str = "") -> str:
    """裁掉新闻页顶部导航菜单和底部侧边栏/相关阅读/版权声明，防止侧边栏推荐文章被 LLM 误抽为正文项目。"""
    raw_lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not raw_lines:
        return ""

    # 1) 定位正文起点：优先从「当前位置」/「标题」/「发布时间」之后开始，过滤顶部几十行栏目导航
    start_idx = 0
    clean_t = clean_article_title(title)
    t_prefix = clean_t[:12] if len(clean_t) >= 8 else ""
    for i, ln in enumerate(raw_lines[:80]):
        if "当前位置" in ln or (t_prefix and t_prefix in ln):
            start_idx = i
            break
        if any(k in ln for k in ("发布时间", "来源：")) and i < 60:
            start_idx = max(0, i - 1)
            break

    # 2) 截断正文终点：遇到责任编辑/版权声明/相关阅读/新闻排行榜立即截断
    kept: list[str] = []
    body_chars = 0
    for ln in raw_lines[start_idx:]:
        if body_chars >= 40 and any(mk in ln for mk in _NEWS_TAIL_STOP_MARKERS):
            break
        kept.append(ln)
        body_chars += len(ln)
        if body_chars >= 6500:
            break

    result = "\n".join(kept).strip()
    return result if len(result) >= 40 else "\n".join(raw_lines[:80])


_NEA_CHROME_EXACT = {
    "设为首页", "工作邮箱", "搜索", "首页", "机构概览", "动态要闻", "信息公开",
    "在线办事", "互动回应", "专题专栏", "Aa", "字体：", "字体:", "小", "中", "大", "|",
    "网站地图", "联系我们", "扫一扫在手机打开当前页",
}
_NEA_CHROME_SUBSTRS = (
    "京公网安备", "京ICP备", "网站标识码", "版权所有", "主办单位:", "主办单位：",
    "通信地址：", "通信地址:", "邮政编码：", "邮政编码:", "地址:", "邮编:",
    "告知承诺书",
)
_NEA_NOISE_ROW_MARKERS = (
    "承装修试", "承装（修、试）", "承装(修、试)", "到期注销", "注销许可",
    "撤销许可", "予以注销", "申请注销", "登记事项变更", "法定代表人姓名变更",
    "发电业务许可证有效期到期申请延续",
)
_NEA_KEEP_SIGNAL_RE = re.compile(r"(?:MW|GW|kW|兆瓦|万千瓦|千瓦|风电|风力|光伏|太阳能|光热)", re.IGNORECASE)


_NEA_CONTRACTOR_GRADE_RE = re.compile(r"(?:[1-5]\s*级\s+[1-5]\s*级|\b\d-\d-\d{4,6}-20\d{2}\b)")


def compact_nea_license_text(text: str) -> str:
    """无损精简能源局许可公示大表：剔除导航页脚与明确的承装修试/注销/纯法人变更行，绝对保留所有含容量或风光关键词的行。"""
    raw_lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not raw_lines:
        return ""
    kept: list[str] = []
    for ln in raw_lines:
        if ln in _NEA_CHROME_EXACT:
            continue
        if any(mk in ln for mk in _NEA_CHROME_SUBSTRS) and not _NEA_KEEP_SIGNAL_RE.search(ln):
            continue
        if re.match(r"^[^\s]{1,60}\.(?:rar|zip|7z)$", ln, re.IGNORECASE):
            continue
        # 只要出现容量单位或风光关键词，无条件保留，绝不误删
        if not _NEA_KEEP_SIGNAL_RE.search(ln):
            if any(mk in ln for mk in _NEA_NOISE_ROW_MARKERS):
                continue
            if "承装" in ln and ("承修" in ln or "承试" in ln):
                continue
            if _NEA_CONTRACTOR_GRADE_RE.search(ln):
                continue
        kept.append(ln)
    compacted = "\n".join(kept).strip()
    return compacted if len(compacted) >= 80 else "\n".join(raw_lines)


class _HtmlCleaner(HTMLParser):
    """把含表格的政务/新闻 HTML 转为干净结构化文本，保持每个表格行 `<tr>` 单行完整，便于零 LLM 规则直解与节省 Token。"""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside"}
    BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "tr", "br", "section", "article"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._tr_depth = 0
        self._cell_depth = 0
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
        elif t == "tr":
            self._tr_depth += 1
            self._chunks.append("\n")
        elif t in {"td", "th"}:
            self._cell_depth += 1
            self._chunks.append(" | ")
        elif t in self.BLOCK_TAGS:
            # 表格行/单元格内部的 <p>/<div>/<br> 不换行，确保一行 <tr> 完整保持在单行中
            self._chunks.append(" " if (self._tr_depth > 0 or self._cell_depth > 0) else "\n")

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
            label = clean_article_title("".join(self._cur_link_text))
            if label:
                self.links.append((self._cur_href, label))
            self._cur_href = None
            self._cur_link_text = []
        elif t in {"td", "th"}:
            self._cell_depth = max(0, self._cell_depth - 1)
        elif t == "tr":
            self._tr_depth = max(0, self._tr_depth - 1)
            self._chunks.append("\n")
        elif t in self.BLOCK_TAGS:
            self._chunks.append(" " if (self._tr_depth > 0 or self._cell_depth > 0) else "\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data
            return
        if self._cur_href is not None:
            self._cur_link_text.append(data)
        if self._tr_depth > 0:
            # 替换 <tr> 内部源码换行符为空格，防止 `<td>...\n</td>\n<td>` 拆断同一表格行
            data = data.replace("\r", " ").replace("\n", " ")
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
    title = clean_article_title(parser.title)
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
            tags.get("name:zh") or tags.get("name:zh-Hans") or tags.get("name") or ""
        ).strip()
        cap_kw = (
            parse_capacity_kw(tags.get("plant:output:electricity") or tags.get("generator:output:electricity"))
            or parse_capacity_kw(raw_name)
        )
        # 严控 OSM 质量：必须同时具备真实场站名与 ≥ 5 MW 装机容量，彻底禁止无名 (OSM-xxxx) 占位站与小屋顶灌入
        from . import dedup

        if not raw_name or dedup.is_synthetic_or_unnamed(raw_name):
            continue
        if cap_kw is None or cap_kw < dedup.MIN_CAPACITY_KW:
            continue
        osm_uid = f"{elem.get('type', 'way')}{elem.get('id')}"
        items.append(
            {
                "name": raw_name[:140],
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


def has_capacity_signal(text: str) -> bool:
    """判断清洗后的正文或附件中是否包含明确的装机容量表达（兼容 300(MW) 括号单位与「容量（MW）」表头单位）。"""
    s = text or ""
    if _HAS_MW_SIGNAL_RE.search(s):
        return True
    if _TABLE_HEADER_CAP_UNIT_RE.search(s):
        return bool(re.search(r"(?<!\d)(?:[5-9]|[1-9]\d{1,4})(?:\.\d+)?(?!\d)", s))
    return False


def _extract_pdf_text(data: bytes, max_pages: int = 12) -> str:
    try:
        import logging
        from pypdf import PdfReader

        logging.getLogger("pypdf").setLevel(logging.ERROR)
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        chunks: list[str] = []
        for page in reader.pages[:max_pages]:
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(txt)
        return "\n".join(chunks)
    except Exception:
        return ""


def render_pdf_pages_as_data_urls(
    data: bytes,
    *,
    max_pages: int = 6,
    tail_pages: int = 0,
    scale: float = 1.8,
    max_edge: int = 1440,
    jpeg_quality: int = 80,
) -> list[str]:
    """使用 pypdfium2 将扫描版/MRC 压缩 PDF 渲染为清晰的 JPEG data URL 列表，供多模态大模型直接识图抽取。"""
    if max_pages <= 0 or not data:
        return []
    try:
        import pypdfium2 as pdfium
        from PIL import Image
    except ImportError:
        return []
    out: list[str] = []
    doc = None
    try:
        doc = pdfium.PdfDocument(data)
        num_pages = len(doc)
        if tail_pages > 0 and num_pages > max_pages:
            # 告知承诺书等长模板 PDF 的前几页多为固定法条，实际机组/容量填报表集中在尾部几页
            n_tail = min(tail_pages, max_pages, num_pages)
            page_indices = list(range(num_pages - n_tail, num_pages))
        else:
            page_indices = list(range(min(num_pages, max_pages)))
        for idx in page_indices:
            page = doc[idx]
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil().convert("RGB")
            w, h = pil_img.size
            longest = max(w, h)
            if longest > max_edge:
                ratio = max_edge / float(longest)
                pil_img = pil_img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.LANCZOS)
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            out.append(f"data:image/jpeg;base64,{b64}")
    except Exception:
        return out
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
    return out


def _extract_docx_text(data: bytes) -> str:
    """用标准库 zipfile + ElementTree 提取 DOCX 段落与表格行，零额外依赖。"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        lines: list[str] = []
        # 先提取表格行（能源局许可清单多在表格里）
        for tbl in root.iter():
            if not tbl.tag.endswith("}tbl"):
                continue
            for tr in tbl:
                if not tr.tag.endswith("}tr"):
                    continue
                cells: list[str] = []
                for tc in tr:
                    if not tc.tag.endswith("}tc"):
                        continue
                    cell_txt = "".join(t.text or "" for t in tc.iter() if t.tag.endswith("}t")).strip()
                    cells.append(" ".join(cell_txt.split()))
                if any(cells):
                    lines.append(" | ".join(cells))
        if lines:
            return "\n".join(lines)
        # 兜底提取普通段落
        for p in root.iter():
            if p.tag.endswith("}p"):
                txt = "".join(t.text or "" for t in p.iter() if t.tag.endswith("}t")).strip()
                if txt:
                    lines.append(" ".join(txt.split()))
        return "\n".join(lines)
    except Exception:
        return ""


def _extract_xlsx_text(data: bytes, max_rows: int = 180) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError:
        return ""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines: list[str] = []
        for ws in wb.worksheets[:3]:
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                if idx >= max_rows:
                    break
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if vals:
                    lines.append(" | ".join(vals))
        wb.close()
        return "\n".join(lines)
    except Exception:
        return ""


def _extract_xls_text(data: bytes, max_rows: int = 180) -> str:
    try:
        import xlrd
    except ImportError:
        return ""
    try:
        book = xlrd.open_workbook(file_contents=data)
        lines: list[str] = []
        for si in range(min(book.nsheets, 3)):
            sheet = book.sheet_by_index(si)
            for ri in range(min(sheet.nrows, max_rows)):
                vals = []
                for v in sheet.row_values(ri):
                    s = str(v).strip()
                    if s:
                        if s.endswith(".0") and s[:-2].isdigit():
                            s = s[:-2]
                        vals.append(s)
                if vals:
                    lines.append(" | ".join(vals))
        return "\n".join(lines)
    except Exception:
        return ""


_BINARY_DOC_EXTS = (".pdf", ".docx", ".xlsx", ".xls")


def _extract_binary_doc_text(url_path_lower: str, content: bytes) -> str:
    if url_path_lower.endswith(".pdf"):
        return _extract_pdf_text(content)
    if url_path_lower.endswith(".docx"):
        return _extract_docx_text(content)
    if url_path_lower.endswith(".xlsx"):
        return _extract_xlsx_text(content)
    if url_path_lower.endswith(".xls"):
        return _extract_xls_text(content)
    return ""


def _select_priority_attachments(
    body_text: str,
    att_links: list[tuple[str, str]],
    max_attachments: int,
) -> list[tuple[str, str]]:
    """当公告含多份单企业附件（如浙江能源监管办 20+ 份 PDF 清单）时，优先只抓取「发电类」新申请/变更企业附件，跳过承装（修、试）与注销件。"""
    if len(att_links) <= max_attachments and "承装" not in body_text:
        return att_links[:max_attachments]

    gen_entities: list[str] = []
    skip_entities: list[str] = []
    for raw_ln in (body_text or "").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        cells = [c.strip() for c in ln.split("|") if c.strip()]
        if len(cells) < 3:
            continue
        # 典型表格行：序号 | 企业名称 | 许可证类别(发电类企业/承装类) | 申请事项
        row_joined = " ".join(cells)
        entity_candidates = [c for c in cells if len(c) >= 4 and any(k in c for k in ("公司", "电厂", "电站", "风电", "光伏", "能源", "电力", "厂"))]
        if not entity_candidates:
            continue
        ent = entity_candidates[0]
        if "发电类" in row_joined and not any(bad in row_joined for bad in ("注销", "撤销", "登记事项变更", "延续")):
            gen_entities.append(ent)
        elif any(bad in row_joined for bad in ("承装", "承修", "承试", "注销", "撤销", "登记事项变更", "延续")):
            skip_entities.append(ent)

    if not gen_entities and not skip_entities:
        return att_links[:max_attachments]

    gen_matched: list[tuple[str, str]] = []
    other_ok: list[tuple[str, str]] = []
    for href, label in att_links:
        lb = (label or "").strip()
        if any(ent in lb for ent in gen_entities):
            gen_matched.append((href, label))
            continue
        if any(ent in lb for ent in skip_entities):
            continue
        if any(k in lb for k in ("发电", "风电", "光伏", "新能源", "太阳能", "汇总", "公告", "决定书", "清单")):
            other_ok.append((href, label))
    # 若正文表格明确列出了企业明细但没有任何发电类新申请/许可事项变更，直接跳过全部承装/注销附件
    if not gen_entities and skip_entities and not other_ok:
        return []
    ordered = gen_matched + other_ok
    return ordered[:max_attachments]


async def fetch_document_rich(
    url: str,
    *,
    timeout: float = 18.0,
    max_attachments: int = 6,
    max_scan_pages: int = 8,
) -> dict[str, Any]:
    """抓取公告网页正文及结构化附件；当 PDF 附件为扫描版图片件（纯文本 < 40 字）时自动渲染为高清 JPEG 供多模态模型识图。"""
    import hashlib

    low_direct = urlparse(url).path.lower()
    if low_direct.endswith(_BINARY_DOC_EXTS):
        _assert_public_http_url(url)
        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=max(timeout, 22.0)) as client:
            resp = await client.get(url)
            _assert_public_http_url(str(resp.url))
            resp.raise_for_status()
            if len(resp.content) > 6 * 1024 * 1024:
                raise ValueError("目标文档体积超过 6 MB")
            final_low = urlparse(str(resp.url)).path.lower()
            eff_low = final_low if final_low.endswith(_BINARY_DOC_EXTS) else low_direct
            extracted = _extract_binary_doc_text(eff_low, resp.content)
            scanned_imgs: list[str] = []
            scanned_urls: list[str] = []
            scan_hash = ""
            if eff_low.endswith(".pdf") and len(extracted.strip()) < 40 and max_scan_pages > 0:
                scanned_imgs = render_pdf_pages_as_data_urls(resp.content, max_pages=max_scan_pages)
                if scanned_imgs:
                    scanned_urls.append(url)
                    scan_hash = hashlib.sha256(resp.content).hexdigest()[:32]
        return {
            "title": Path_name(url),
            "text": extracted[:18000],
            "used_attachments": [url] if (extracted.strip() or scanned_imgs) else [],
            "scanned_pdf_images": scanned_imgs,
            "scanned_pdf_urls": scanned_urls,
            "scan_content_hash": scan_hash,
        }

    try:
        title, body_text, links = await fetch_webpage_text(url, timeout=timeout)
    except httpx.TimeoutException:
        if ".nea.gov.cn" not in (urlparse(url).hostname or "").lower():
            raise
        await asyncio.sleep(1.0)
        title, body_text, links = await fetch_webpage_text(url, timeout=max(timeout, 28.0))
    used_attachments: list[str] = []
    scanned_imgs: list[str] = []
    scanned_urls: list[str] = []
    scan_hash_parts: list[str] = []

    # 筛选页面上的结构化文档附件（注销/撤销/承装直接跳过；「告知承诺书」交由 _select_priority_attachments 仅保留发电类企业附件）
    att_links: list[tuple[str, str]] = []
    for href, label in links:
        low = urlparse(href).path.lower()
        if not low.endswith(_BINARY_DOC_EXTS):
            continue
        if any(skip in label for skip in ("注销", "撤销", "承装")):
            continue
        att_links.append((href, label))

    # 若页面不是按企业清单分列（如单份全量承诺书汇编），仍过滤无关的纯「告知承诺书」附件防误下；若页面明确列出了「发电类」企业，则允许精准匹配该发电类企业的告知承诺书 PDF
    has_gen_table = "发电类" in body_text
    if not has_gen_table:
        att_links = [(h, lb) for h, lb in att_links if "告知承诺书" not in lb]

    selected_atts = _select_priority_attachments(body_text, att_links, max_attachments=max_attachments)
    if has_gen_table:
        # 仅保留真正匹配到发电类企业或核心公告的附件，过滤未被发电类企业命中的无关承诺书
        selected_atts = [
            (h, lb)
            for h, lb in selected_atts
            if ("告知承诺书" not in lb) or any(k in lb for k in ("发电", "风电", "光伏", "新能源", "太阳能", "能源", "电力", "电厂", "电站"))
        ]

    # 当正文缺少直出容量表或字数偏短时，自动下载解析同页 PDF/DOCX/XLSX/XLS 附件
    need_att = bool(selected_atts) and (not has_capacity_signal(body_text) or len(body_text) < 900)
    if need_att:
        att_chunks: list[str] = []
        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=22.0) as client:
            for href, label in selected_atts:
                try:
                    _assert_public_http_url(href)
                    resp = await client.get(href)
                    _assert_public_http_url(str(resp.url))
                    resp.raise_for_status()
                    if len(resp.content) > 6 * 1024 * 1024:
                        continue
                    low = urlparse(str(resp.url)).path.lower()
                    extracted = _extract_binary_doc_text(low, resp.content)
                    if extracted and len(extracted.strip()) >= 40:
                        att_chunks.append(f"【附件：{label or Path_name(href)}】\n{extracted[:18000]}")
                        used_attachments.append(href)
                    elif low.endswith(".pdf") and max_scan_pages > len(scanned_imgs):
                        # 扫描版红头文件（如西北/四川/福建/浙江监管局 PDF）：纯文本为空，转为高清 JPEG 供多模态识图
                        remain = max_scan_pages - len(scanned_imgs)
                        is_commitment_pdf = "告知承诺书" in (label or "")
                        imgs = render_pdf_pages_as_data_urls(
                            resp.content,
                            max_pages=min(remain, 3) if is_commitment_pdf else remain,
                            tail_pages=3 if is_commitment_pdf else 0,
                        )
                        if imgs:
                            scanned_imgs.extend(imgs)
                            scanned_urls.append(href)
                            used_attachments.append(href)
                            scan_hash_parts.append(hashlib.sha256(resp.content).hexdigest()[:16])
                except Exception:
                    continue
        if att_chunks:
            body_text = f"{body_text}\n\n" + "\n\n".join(att_chunks)

    scan_hash = (
        hashlib.sha256("|".join(scan_hash_parts).encode("ascii")).hexdigest()[:32]
        if scan_hash_parts
        else ""
    )
    return {
        "title": title,
        "text": body_text,
        "used_attachments": used_attachments,
        "scanned_pdf_images": scanned_imgs,
        "scanned_pdf_urls": scanned_urls,
        "scan_content_hash": scan_hash,
    }


async def fetch_document_with_attachments(
    url: str,
    *,
    timeout: float = 18.0,
    max_attachments: int = 2,
) -> tuple[str, str, list[str]]:
    """向后兼容的文本抓取接口：返回 (title, body_text, used_attachments)。"""
    res = await fetch_document_rich(url, timeout=timeout, max_attachments=max_attachments, max_scan_pages=0)
    return res["title"], res["text"], res["used_attachments"]


async def fetch_page_table_image_data_url(url: str, timeout: float = 18.0) -> str:
    """抓取国家能源局《光伏发电建设情况》等页面中正文核心统计表图片，转为 JPEG data URL 供视觉大模型提取 31 省明细。"""
    _assert_public_http_url(url)
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        _assert_public_http_url(str(resp.url))
        resp.raise_for_status()
        html = resp.text
        final_url = str(resp.url)
        img_srcs = re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
        candidates: list[str] = []
        for src in img_srcs:
            low = src.lower()
            if not low.endswith((".png", ".jpg", ".jpeg")):
                continue
            if any(skip in low for skip in ("logo", "icon", "qrcode", "ewm", "banner", "header", "footer", "share")):
                continue
            candidates.append(urljoin(final_url, src))
        for img_url in candidates[:3]:
            try:
                _assert_public_http_url(img_url)
                ir = await client.get(img_url)
                ir.raise_for_status()
                if len(ir.content) < 40_000 or len(ir.content) > 6 * 1024 * 1024:
                    continue
                try:
                    from PIL import Image

                    pil = Image.open(io.BytesIO(ir.content)).convert("RGB")
                    w, h = pil.size
                    longest = max(w, h)
                    if longest > 1800:
                        ratio = 1800.0 / float(longest)
                        pil = pil.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.LANCZOS)
                    buf = io.BytesIO()
                    pil.save(buf, format="JPEG", quality=85, optimize=True)
                    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                except Exception:
                    mime = "image/png" if img_url.lower().endswith(".png") else "image/jpeg"
                    return f"data:{mime};base64," + base64.b64encode(ir.content).decode("ascii")
            except Exception:
                continue
    return ""


def Path_name(url: str) -> str:
    return urlparse(url).path.rsplit("/", 1)[-1] or "attachment"


def _is_article_link(href: str, label: str) -> bool:
    """剔除栏目导航页（index.html/目录页）与过短菜单项，仅保留具体公告文章链接。"""
    clean_label = label.strip()
    if len(clean_label) < 8:
        return False
    path = urlparse(href).path.lower().rstrip("/")
    if not path or path.endswith(("index.html", "index.htm", "index.shtml")):
        return False
    return True


def _nea_page_url(base_index_url: str, page_idx: int) -> str:
    if page_idx <= 0:
        return base_index_url
    if base_index_url.endswith("index.html"):
        return base_index_url[:-10] + f"index_{page_idx}.html"
    if base_index_url.endswith("index.htm"):
        return base_index_url[:-9] + f"index_{page_idx}.htm"
    return base_index_url


def _interleave_buckets(buckets: list[list[dict[str, str]]], max_total: int | None = None) -> list[dict[str, str]]:
    """按信源轮询交错合并，确保全部 18 个能源局/9 个快讯媒体均能雨露均沾，不被前 2 个站点占满配额。"""
    merged: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for b in buckets:
            if idx >= len(b):
                continue
            item = b[idx]
            u = item["url"]
            if u in seen_urls:
                continue
            seen_urls.add(u)
            merged.append(item)
            if max_total is not None and len(merged) >= max_total:
                return merged
    return merged


_HIGH_VOLUME_NEA_HOSTS: tuple[str, ...] = (
    "sxb.nea.gov.cn",
    "ynb.nea.gov.cn",
    "hbj.nea.gov.cn",
    "dbj.nea.gov.cn",
    "xjb.nea.gov.cn",
    "sdb.nea.gov.cn",
    "jsb.nea.gov.cn",
    "henb.nea.gov.cn",
    "zjb.nea.gov.cn",
)


async def discover_nea_license_links(max_per_feed: int = 4, max_pages: int = 1) -> list[dict[str, str]]:
    """并发发现全国 18 个区域能源监管局及省级监管办的发电类电力业务许可公示链接（轮询交错、支持深翻多页）。"""
    pages = max(1, min(max_pages, 60))
    sem = asyncio.Semaphore(6)

    async def _scan_one(bureau_name: str, list_url: str) -> list[dict[str, str]]:
        async with sem:
            local: list[dict[str, str]] = []
            local_seen: set[str] = set()
            empty_streak = 0
            host = (urlparse(list_url).hostname or "").lower()
            # 华北/东北/新疆/山东/江苏/山西/云南/河南/浙江等高密度或混合栏目历史回溯时自动加深翻页并放宽空页容忍，避免中途截断
            is_high_vol = any(h in host for h in _HIGH_VOLUME_NEA_HOSTS)
            feed_pages = min(pages * 2, 60) if (is_high_vol and pages >= 15) else pages
            max_empty_streak = 10 if is_high_vol else 5
            for p in range(feed_pages):
                if len(local) >= max_per_feed:
                    break
                page_url = _nea_page_url(list_url, p)
                try:
                    _, _, links = await fetch_webpage_text(page_url, timeout=14.0)
                except Exception:
                    break
                page_hits = 0
                for href, label in links:
                    if href in local_seen or not _is_article_link(href, label):
                        continue
                    if not any(kw in label for kw in _LICENSE_KEYWORDS):
                        continue
                    if any(ex in label for ex in _LICENSE_EXCLUDE):
                        continue
                    local_seen.add(href)
                    local.append({"bureau": bureau_name, "url": href, "title": label})
                    page_hits += 1
                    if len(local) >= max_per_feed:
                        break
                if page_hits == 0:
                    empty_streak += 1
                    if p > 0 and empty_streak >= max_empty_streak:
                        break
                else:
                    empty_streak = 0
            return local

    buckets = await asyncio.gather(*(_scan_one(name, url) for name, url in NEA_LICENSE_FEEDS))
    return _interleave_buckets(list(buckets))


async def discover_grid_news_links(max_links: int = 30, max_pages: int = 2) -> list[dict[str, str]]:
    """并发从多路无 WAF 高产行业媒体发现中国风光并网/投产快讯（含索比光伏项目深翻分页，标题含 MW 优先、按媒体轮询交错）。"""
    pages = max(1, min(max_pages, 20))
    sem = asyncio.Semaphore(6)

    async def _scan_media(media_name: str, base_url: str, supports_paging: bool) -> list[dict[str, str]]:
        async with sem:
            priority_mw: list[dict[str, str]] = []
            secondary_grid: list[dict[str, str]] = []
            seen: set[str] = set()
            page_urls = [base_url]
            if supports_paging and pages > 1:
                if "cpnn.com.cn" in base_url:
                    for p in range(1, pages):
                        page_urls.append(f"{base_url.rstrip('/')}/index_{p}.html")
                elif "news.solarbe.com" in base_url:
                    for p in range(2, pages + 1):
                        page_urls.append(f"{base_url.rstrip('/')}/?page={p}")
                else:
                    for p in range(2, pages + 1):
                        page_urls.append(f"{base_url.rstrip('/')}/{p}/")
            for list_url in page_urls:
                try:
                    _, _, links = await fetch_webpage_text(list_url, timeout=14.0)
                except Exception:
                    continue
                for href, label in links:
                    if href in seen or not _is_article_link(href, label):
                        continue
                    if not any(rk in label for rk in _NEWS_RENEWABLE_KEYWORDS):
                        continue
                    if any(ex in label for ex in _NEWS_EXCLUDE):
                        continue
                    has_mw = has_capacity_signal(label)
                    if has_mw:
                        caps = [parse_capacity_kw(m.group(0)) for m in _CAPACITY_RE.finditer(label)]
                        valid_caps = [c for c in caps if c is not None]
                        is_dist_hint = any(dk in label for dk in ("分布式", "屋顶", "屋面", "厂房"))
                        min_cap_kw = 1000.0 if is_dist_hint else 5000.0
                        if valid_caps and max(valid_caps) < min_cap_kw:
                            continue
                    if has_mw and any(kw in label for kw in _NEWS_GRID_KEYWORDS):
                        seen.add(href)
                        priority_mw.append({"media": media_name, "url": href, "title": label})
                    elif any(kw in label for kw in _NEWS_STRICT_GRID_KEYWORDS):
                        seen.add(href)
                        secondary_grid.append({"media": media_name, "url": href, "title": label})
            return priority_mw + secondary_grid[:36]

    buckets = await asyncio.gather(*(_scan_media(m, u, p) for m, u, p in NEWS_GRID_FEEDS))
    return _interleave_buckets(list(buckets), max_total=max_links)


async def discover_nea_stats_links(max_links: int = 5) -> list[dict[str, str]]:
    """发现国家能源局最新月度《全国电力工业统计数据》与季度《可再生能源并网运行情况》《光伏发电建设情况》链接。"""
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


# ---------------- 国家能源局月度《全国新增建档立卡新能源发电项目公告》零 LLM 权威直采 ---------------- #

NEA_JDLK_INDEX_BASE = "https://www.nea.gov.cn/sjzz/xny/"
# 2024 年 5–6 月早期归档页（原挂在 zfxxgk.nea.gov.cn，未在 xny 首页前 3 页列出），与动态翻页合并防遗漏
NEA_JDLK_ARCHIVE_BULLETINS: tuple[tuple[str, str], ...] = (
    ("关于2024年6月全国新增建档立卡新能源发电项目情况的公告", "http://zfxxgk.nea.gov.cn/2024-08/01/c_1310783682.htm"),
    ("关于2024年5月全国新增建档立卡新能源发电项目情况的公告", "http://zfxxgk.nea.gov.cn/2024-06/24/c_1212375050.htm"),
)
_JDLK_CODE_RE = re.compile(r"^P[A-Z]{2}\d{10}[0-9A-Z]{1,6}$")
_JDLK_PERIOD_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月")
_JDLK_LOC_RE = re.compile(
    r"^(?P<prov>[\u4e00-\u9fa5]{2,8}?(?:省|市|自治区|特别行政区))"
    r"(?P<city>[\u4e00-\u9fa5]{2,12}?(?:市|地区|盟|自治州|省直辖县级行政区划))?"
    r"(?P<dist>[\u4e00-\u9fa5]{2,14}?(?:自治县|自治旗|林区|特区|新区|矿区|区|县|市|旗))?"
)


def _jdlk_period_from_title(title: str) -> str:
    m = _JDLK_PERIOD_RE.search(title or "")
    if not m:
        return ""
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"


def _parse_jdlk_location(loc: str) -> tuple[str, str, str]:
    clean = re.sub(r"\s+", "", loc or "")
    if not clean:
        return "", "", ""
    m = _JDLK_LOC_RE.match(clean)
    if not m:
        return "", "", clean
    prov = (m.group("prov") or "").strip()
    city = (m.group("city") or "").strip()
    dist = (m.group("dist") or "").strip()
    if prov in {"北京市", "天津市", "上海市", "重庆市"} and not dist and city:
        dist = city
        city = prov
    return prov, city, dist


async def discover_nea_jdlk_links(max_pages: int = 12) -> list[dict[str, str]]:
    """自动翻页发现国家能源局全部月度《全国新增建档立卡新能源发电项目情况的公告》（2024-05 至今及未来新月份）。"""
    pages = max(1, min(max_pages, 25))
    discovered: list[dict[str, str]] = []
    seen_periods: set[str] = set()
    seen_urls: set[str] = set()

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=18.0) as client:
        empty_pages = 0
        for p in range(1, pages + 1):
            list_url = f"{NEA_JDLK_INDEX_BASE}index.htm" if p == 1 else f"{NEA_JDLK_INDEX_BASE}index_{p}.htm"
            try:
                resp = await client.get(list_url)
                if resp.status_code != 200:
                    break
                html = resp.content.decode("utf-8", errors="ignore")
            except Exception:
                break
            page_hits = 0
            for m in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.S | re.I):
                href = m.group(1).strip()
                title = clean_article_title(re.sub(r"<[^>]+>", "", m.group(2)))
                if "新增建档立卡" not in title or "公告" not in title:
                    continue
                full_url = urljoin(list_url, href)
                period = _jdlk_period_from_title(title)
                if full_url in seen_urls or (period and period in seen_periods):
                    continue
                seen_urls.add(full_url)
                if period:
                    seen_periods.add(period)
                discovered.append({"title": title, "url": full_url, "period": period})
                page_hits += 1
            if page_hits == 0:
                empty_pages += 1
                if p >= 3 and empty_pages >= 2:
                    break
            else:
                empty_pages = 0

    for title, url in NEA_JDLK_ARCHIVE_BULLETINS:
        period = _jdlk_period_from_title(title)
        if url in seen_urls or (period and period in seen_periods):
            continue
        seen_urls.add(url)
        if period:
            seen_periods.add(period)
        discovered.append({"title": title, "url": url, "period": period})

    discovered.sort(key=lambda x: x.get("period") or "", reverse=True)
    return discovered


async def fetch_nea_jdlk_attachment(bulletin_url: str, *, timeout: float = 30.0) -> dict[str, Any]:
    """抓取单期国家能源局《建档立卡》公告页并下载其官方结构化附件（.docx / .doc），自动跟随 JS 跳转。"""
    _assert_public_http_url(bulletin_url)
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(bulletin_url)
        _assert_public_http_url(str(resp.url))
        resp.raise_for_status()
        html = resp.content.decode("utf-8", errors="ignore")
        # 早期 zfxxgk 页面可能用 window.location.href 跳转至正式正文页
        m_redir = re.search(r'window\.location\.href\s*=\s*["\']([^"\']+)["\']', html)
        if m_redir:
            target = urljoin(str(resp.url), m_redir.group(1).strip())
            _assert_public_http_url(target)
            resp = await client.get(target)
            _assert_public_http_url(str(resp.url))
            resp.raise_for_status()
            html = resp.content.decode("utf-8", errors="ignore")

        final_url = str(resp.url)
        m_title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        page_title = clean_article_title(re.sub(r"<[^>]+>", "", m_title.group(1))) if m_title else ""
        atts = list(
            dict.fromkeys(
                urljoin(final_url, m.group(1).strip())
                for m in re.finditer(r'href=["\']([^"\']+\.(?:docx|doc))["\']', html, re.I)
            )
        )
        # 优先选择 .docx，回退 .doc
        atts.sort(key=lambda u: 0 if urlparse(u).path.lower().endswith(".docx") else 1)
        if not atts:
            return {"title": page_title, "bulletin_url": final_url, "attachment_url": "", "filename": "", "content": b""}

        att_url = atts[0]
        _assert_public_http_url(att_url)
        att_resp = await client.get(att_url)
        _assert_public_http_url(str(att_resp.url))
        att_resp.raise_for_status()
        if len(att_resp.content) > 25 * 1024 * 1024:
            raise ValueError("建档立卡附件超过 25 MB 上限")
        return {
            "title": page_title,
            "bulletin_url": final_url,
            "attachment_url": str(att_resp.url),
            "filename": Path_name(str(att_resp.url)),
            "content": att_resp.content,
        }


def _build_jdlk_record(
    code: str,
    name: str,
    mw: float,
    loc: str,
    *,
    source_url: str,
    source_title: str,
) -> tuple[str, dict[str, Any]] | None:
    """将单行建档立卡官方表格记录按项目编码前缀严格分流：PWC/PWS/PWD → 风电，PPC → 集中式光伏，PPD → 独立分布式光伏，其余跳过。"""
    c = (code or "").strip().upper()
    if not _JDLK_CODE_RE.match(c):
        return None
    pref = c[:3]
    if pref in {"PWC", "PWS", "PWD"}:
        bucket = "centralized"
        stype = "wind"
        sub_label = "海上风电" if pref == "PWS" else ("分散式风电" if pref == "PWD" else "陆上风电")
    elif pref == "PPC":
        bucket = "centralized"
        stype = "solar"
        sub_label = "集中式光伏"
    elif pref == "PPD":
        bucket = "distributed_ppd"
        stype = "solar"
        sub_label = "工商业分布式光伏"
    else:
        return None

    clean_name = " ".join((name or "").split()).strip()
    if not clean_name or mw <= 0 or mw > 20000.0:
        return None

    adcode = c[7:13] if len(c) >= 13 and c[7:13].isdigit() else ""
    prov, city, dist = _parse_jdlk_location(loc)
    cap_kw = round(mw * 1000.0, 1)
    return bucket, {
        "project_code": c,
        "source_id": c,
        "name": clean_name[:140],
        "type": stype,
        "capacity_mw": round(mw, 4),
        "capacity_kw": cap_kw,
        "adcode": adcode,
        "province": prov,
        "city": city,
        "district": dist,
        "location_hint": (loc or "").strip()[:80],
        "project_status": "operating",
        "source": "nea_jdlk",
        "source_url": source_url,
        "source_title": source_title,
        "raw_excerpt": f"国家能源局建档立卡编码 {c}（{sub_label} · {mw:g} MW · {loc or '中国'}）",
    }


def _parse_jdlk_docx_rows(content: bytes) -> list[tuple[str, str, float, str]]:
    """纯标准库解析 .docx XML 表格，提取 (项目编码, 项目名称, 容量MW, 项目所在地)。"""
    rows_out: list[tuple[str, str, float, str]] = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    for tbl in root.findall(".//w:tbl", ns):
        trs = tbl.findall(".//w:tr", ns)
        if len(trs) < 2:
            continue
        hdr = ["".join(t.text or "" for t in tc.findall(".//w:t", ns)).strip() for tc in trs[0].findall(".//w:tc", ns)]
        col_code = next((i for i, h in enumerate(hdr) if "编码" in h), None)
        col_cap = next((i for i, h in enumerate(hdr) if "容量" in h or "规模" in h), None)
        col_name = next((i for i, h in enumerate(hdr) if "名称" in h), None)
        col_loc = next((i for i, h in enumerate(hdr) if "所在" in h or "地区" in h or "地址" in h), None)
        if col_code is None or col_cap is None or col_name is None:
            continue
        unit_mult = 10.0 if any("万千瓦" in h for h in hdr) else (0.001 if any("千瓦" in h and "万千瓦" not in h for h in hdr) else 1.0)
        for tr in trs[1:]:
            cells = ["".join(t.text or "" for t in tc.findall(".//w:t", ns)).strip() for tc in tr.findall(".//w:tc", ns)]
            if len(cells) <= max(col_code, col_cap, col_name):
                continue
            code = cells[col_code].strip().upper()
            cap_s = re.sub(r"[^0-9.]", "", cells[col_cap])
            if not cap_s:
                continue
            try:
                mw = float(cap_s) * unit_mult
            except ValueError:
                continue
            loc = cells[col_loc].strip() if col_loc is not None and col_loc < len(cells) else ""
            rows_out.append((code, cells[col_name].strip(), mw, loc))
    return rows_out


def _parse_jdlk_doc_legacy_rows(content: bytes) -> list[tuple[str, str, float, str]]:
    """纯 Python 解析老版 Word 97-2003 (.doc) 中以 \\x07 分隔的 UTF-16-LE 建档立卡表格（覆盖 2024-05 公告）。"""
    text = content.decode("utf-16-le", errors="ignore")
    rows_out: list[tuple[str, str, float, str]] = []
    # 典型行格式：序号 \x07 项目编码 \x07 项目名称 \x07 装机容量(MW) \x07 项目所在地 \x07\x07
    pat = re.compile(
        r"(P[A-Z]{2}\d{10}[0-9A-Z]{1,6})\x07([^\x07\r\n]{2,180})\x07([0-9]+(?:\.[0-9]+)?)\x07([^\x07\r\n]{2,80})\x07"
    )
    for m in pat.finditer(text):
        try:
            mw = float(m.group(3))
        except ValueError:
            continue
        rows_out.append((m.group(1).strip().upper(), m.group(2).strip(), mw, m.group(4).strip()))
    return rows_out


def parse_nea_jdlk_document(
    content: bytes,
    filename: str,
    *,
    source_url: str = "",
    source_title: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """零 LLM 解析国家能源局月度《建档立卡》.docx / .doc 附件，严格分流集中式风光与工商业分布式光伏。"""
    if not content:
        return {"centralized": [], "distributed_ppd": []}
    is_zip = content[:4] == b"PK\x03\x04" or (filename or "").lower().endswith(".docx")
    raw_rows = _parse_jdlk_docx_rows(content) if is_zip else _parse_jdlk_doc_legacy_rows(content)
    centralized: list[dict[str, Any]] = []
    distributed_ppd: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for code, name, mw, loc in raw_rows:
        if code in seen_codes:
            continue
        built = _build_jdlk_record(code, name, mw, loc, source_url=source_url, source_title=source_title)
        if not built:
            continue
        seen_codes.add(code)
        bucket, rec = built
        if bucket == "centralized":
            centralized.append(rec)
        else:
            distributed_ppd.append(rec)
    return {"centralized": centralized, "distributed_ppd": distributed_ppd}


# 实测无 WAF 的全国县级分布式光伏承载力/可开放容量自动检索源（世纪新能源网 + 索比光伏网 + 省级能源局官网 + Tavily 全网 .gov.cn）
DISTRIBUTED_COUNTY_QUERIES: tuple[tuple[str, int], ...] = (
    ("可开放容量", 3),
    ("承载力评估", 2),
    ("承载能力", 2),
    ("分布式光伏接入", 2),
    ("分布式光伏红区", 1),
    ("接网预警", 1),
    ("消纳受限", 1),
)
SOLARBE_COUNTY_SOURCES: tuple[tuple[str, int], ...] = (
    ("tag:可开放容量", 1),
    ("tag:承载力", 1),
    ("kw:可开放容量", 4),
    ("kw:承载力", 3),
    ("kw:河北 可开放容量", 1),
    ("kw:辽宁 可开放容量", 1),
    ("kw:广东 可开放容量", 1),
    ("kw:山东 可开放容量", 1),
    ("kw:江苏 可开放容量", 1),
    ("kw:浙江 可开放容量", 1),
    ("kw:海南 可开放容量", 1),
    ("kw:河南 可开放容量", 1),
    ("kw:安徽 可开放容量", 1),
    ("kw:湖北 可开放容量", 1),
    ("kw:湖南 可开放容量", 1),
    ("kw:江西 可开放容量", 1),
    ("kw:山西 可开放容量", 1),
    ("kw:陕西 可开放容量", 1),
    ("kw:福建 可开放容量", 1),
    ("kw:四川 可开放容量", 1),
)
DISTRIBUTED_GOV_FEEDS: tuple[tuple[str, str], ...] = (
    ("吉林省能源局", "https://nyj.jl.gov.cn/zwgk/tzgg/"),
    ("辽宁省发改委", "https://fgw.ln.gov.cn/fgw/index/tzgg/"),
    ("江苏省发改委", "https://fzggw.jiangsu.gov.cn/"),
    ("广东省发改委", "https://drc.gd.gov.cn/"),
)
_DIST_COUNTY_TITLE_KEYWORDS = (
    "可开放容量",
    "承载力",
    "承载能力",
    "红区",
    "黄区",
    "绿区",
    "接网预警",
    "消纳困难",
    "消纳受限",
)
_DIST_COUNTY_TITLE_EXCLUDE = (
    "十五五",
    "征求意见",
    "管理办法",
    "配储",
    "免除",
    "修订",
    "鼓励",
    "论坛",
    "储能配置",
    "独立储能",
    "定期开展",
    "重点围绕",
    "动态发布",
    "导则",
    "充电设施",
    "绿电直连",
    "行业标准",
    "暂停备案",
    "现货市场",
    "竞价细则",
    "机制电价",
    "2021",
    "2022",
    "2023",
    "2024",
)
_IMG_SKIP_PATTERNS = (
    "lazy.gif",
    "logo",
    "icon",
    "qrcode",
    "ewm",
    "banner",
    "header",
    "footer",
    "share",
    "avatar",
    "201902",
    "detail-top-ad",
    "sbgf.png",
    "2code.png",
    "top-triangle",
    "sprite",
    "jiucuo",
    "red.png",
    "blue.png",
    "gov_icon",
    "conac",
)
_BODY_STOP_MARKERS = (
    "</article>",
    "标签：",
    "标签:",
    'class="bshare',
    "点赞",
    "上一篇",
    "下一篇",
    "相关新闻",
    "相关阅读",
    'class="related',
    'class="recommend',
    'class="comment',
    'id="comment',
    "免责声明",
    "版权声明",
)


def _extract_article_body_html(html: str) -> str:
    """精确裁剪文章正文容器（兼容世纪新能源网、索比光伏网 `<article>` 与各级 `.gov.cn` 政务 CMS），剔除侧边栏广告与推荐缩略图。"""
    if not html:
        return ""
    start_idx = -1
    for marker in (
        "<article",
        'id="article"',
        "id='article'",
        'class="TRS_Editor"',
        'class="view TRS_UEDITOR',
        'class="pages_content"',
        'class="article-content"',
        'class="detailContentEditor"',
        'class="zwgk-content"',
        'id="zoom"',
        'id="content"',
        'class="content"',
    ):
        pos = html.find(marker)
        if pos >= 0:
            gt = html.find(">", pos)
            start_idx = gt + 1 if gt >= 0 else pos
            break
    chunk = html[start_idx : start_idx + 120_000] if start_idx >= 0 else html[:120_000]
    for stopper in _BODY_STOP_MARKERS:
        pos = chunk.find(stopper)
        if pos > 80:
            chunk = chunk[:pos]
    return chunk


def _extract_article_image_urls(body_html: str, base_url: str = "") -> list[str]:
    """从正文 HTML 提取所有表格/公告图片链接，兼容 `original` / `data-original` / `data-src` 懒加载属性。"""
    urls: list[str] = []
    seen: set[str] = set()
    for tag in re.findall(r"<img\b[^>]*>", body_html or "", re.IGNORECASE):
        picked = ""
        for attr in ("original", "data-original", "data-src", "src"):
            m = re.search(rf'\b{attr}\s*=\s*["\']([^"\']+)["\']', tag, re.IGNORECASE)
            if not m:
                continue
            cand = m.group(1).strip()
            low = cand.lower()
            if not cand or cand.startswith("data:") or any(sk in low for sk in _IMG_SKIP_PATTERNS):
                continue
            path_low = urlparse(cand).path.lower()
            if not path_low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            picked = cand
            break
        if not picked:
            continue
        full = urljoin(base_url, picked) if base_url else picked
        if full not in seen:
            seen.add(full)
            urls.append(full)
    return urls


async def fetch_article_body_and_images(
    url: str,
    *,
    timeout: float = 18.0,
    max_images: int = 8,
) -> dict[str, Any]:
    """抓取县级分布式光伏承载力公示网页：提取正文、HTML 表格、内嵌高清表格图片（兼容懒加载）与附件文本。"""
    import hashlib

    _assert_public_http_url(url)
    parsed_u = urlparse(url)
    origin_referer = f"{parsed_u.scheme}://{parsed_u.netloc}/"
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        _assert_public_http_url(str(resp.url))
        resp.raise_for_status()
        if len(resp.content) > 4 * 1024 * 1024:
            raise ValueError("目标页面体积超过 4 MB")
        final_url = str(resp.url)
        html = _decode_response(resp)

        full_title, _, _ = html_to_clean_text(html, final_url)
        body_html = _extract_article_body_html(html)
        _, body_text, body_links = html_to_clean_text(body_html or html, final_url)
        body_text = extract_news_main_body(body_text, title=full_title) if not body_html else body_text

        # 提取页面发布日期（用于辅助年份补全）
        dt_m = re.search(r"(202[5-9]-\d{2}-\d{2})", html[:30000])
        published_at = dt_m.group(1) if dt_m else ""

        # 解析正文内可能附带的 Excel/PDF/DOCX 附件
        att_chunks: list[str] = []
        used_atts: list[str] = []
        for href, label in body_links:
            low = urlparse(href).path.lower()
            if not low.endswith(_BINARY_DOC_EXTS):
                continue
            try:
                _assert_public_http_url(href)
                ar = await client.get(href, headers={**DEFAULT_HEADERS, "Referer": origin_referer})
                _assert_public_http_url(str(ar.url))
                ar.raise_for_status()
                if len(ar.content) > 6 * 1024 * 1024:
                    continue
                eff_low = urlparse(str(ar.url)).path.lower()
                extracted = _extract_binary_doc_text(eff_low if eff_low.endswith(_BINARY_DOC_EXTS) else low, ar.content)
                if extracted and len(extracted.strip()) >= 30:
                    att_chunks.append(f"【附件：{label or Path_name(href)}】\n{extracted[:18000]}")
                    used_atts.append(href)
                if len(used_atts) >= 3:
                    break
            except Exception:
                continue
        if att_chunks:
            body_text = f"{body_text}\n\n" + "\n\n".join(att_chunks)

        # 下载正文表格图片并校验尺寸（过滤小图标/二维码），缩放至 <= 2000px JPEG 保证小字清晰可读
        img_urls = _extract_article_image_urls(body_html, final_url)
        image_data_urls: list[str] = []
        kept_img_urls: list[str] = []
        for img_url in img_urls[: max(max_images + 4, 12)]:
            if len(image_data_urls) >= max_images:
                break
            try:
                _assert_public_http_url(img_url)
                ir = await client.get(img_url, headers={**DEFAULT_HEADERS, "Referer": origin_referer})
                ir.raise_for_status()
                if len(ir.content) < 6_000 or len(ir.content) > 6 * 1024 * 1024:
                    continue
                try:
                    from PIL import Image

                    pil = Image.open(io.BytesIO(ir.content)).convert("RGB")
                    w, h = pil.size
                    # 跳过过小图标和典型方形二维码
                    if w < 260 or h < 120:
                        continue
                    if w <= 340 and h <= 340 and abs(w - h) <= 28:
                        continue
                    # 对超长竖版表格截图（如微信长图 h > 2200 且高宽比 > 2.2）自动纵向切片并留 120px 重叠，避免等比缩放压糊小字
                    tiles = []
                    if h > 2200 and h > w * 2.2:
                        step = 1680
                        y = 0
                        while y < h and len(tiles) < 4:
                            tiles.append(pil.crop((0, y, w, min(h, y + 1800))))
                            if y + 1800 >= h:
                                break
                            y += step
                    else:
                        tiles.append(pil)
                    for tile in tiles:
                        if len(image_data_urls) >= max_images:
                            break
                        tw, th = tile.size
                        longest = max(tw, th)
                        if longest > 2000:
                            ratio = 2000.0 / float(longest)
                            tile = tile.resize((max(1, int(tw * ratio)), max(1, int(th * ratio))), Image.LANCZOS)
                        buf = io.BytesIO()
                        tile.save(buf, format="JPEG", quality=85, optimize=True)
                        image_data_urls.append("data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
                    kept_img_urls.append(img_url)
                except Exception:
                    continue
            except Exception:
                continue

    hash_src = (body_text[:4000] + "|" + "|".join(kept_img_urls)).encode("utf-8", errors="ignore")
    content_hash = hashlib.sha256(hash_src).hexdigest()[:32]
    return {
        "title": full_title,
        "text": body_text,
        "published_at": published_at,
        "image_data_urls": image_data_urls,
        "image_urls": kept_img_urls,
        "used_attachments": used_atts,
        "content_hash": content_hash,
    }


def _short_province_for_search(province: str) -> str:
    return re.sub(r"(?:省|市|壮族自治区|回族自治区|维吾尔自治区|自治区)$", "", (province or "").strip())


def _is_valid_dist_county_title(title: str) -> bool:
    clean_lbl = clean_article_title(title)
    if len(clean_lbl) < 8:
        return False
    if not any(k in clean_lbl for k in _DIST_COUNTY_TITLE_KEYWORDS):
        return False
    if any(ex in clean_lbl for ex in _DIST_COUNTY_TITLE_EXCLUDE):
        return False
    return True


async def _discover_solarbe_distributed_links() -> list[dict[str, str]]:
    """通道 2：索比光伏网（无 WAF、自带高清 PNG 原表）全自动按标签与关键词翻页发现 2025–2026 省/市/县承载力公示。"""
    sem = asyncio.Semaphore(4)
    seen: dict[str, tuple[str, str]] = {}

    async def _scan(spec: str, pages: int) -> list[tuple[str, str, str]]:
        hits: list[tuple[str, str, str]] = []
        async with sem:
            for p in range(1, max(1, pages) + 1):
                if spec.startswith("tag:"):
                    tag_val = spec[4:]
                    url = f"https://news.solarbe.com/tag/{quote(tag_val)}/"
                else:
                    kw_val = spec[3:]
                    url = f"https://news.solarbe.com/search?kw={quote(kw_val)}" + (f"&page={p}" if p > 1 else "")
                try:
                    _, _, links = await fetch_webpage_text(url, timeout=14.0)
                except Exception:
                    break
                page_found = 0
                for href, label in links:
                    m_art = re.search(r"solarbe\.com/(202[56]\d{2}/\d{2}/\d+)\.html$", href, re.IGNORECASE)
                    if not m_art:
                        continue
                    clean_lbl = clean_article_title(re.sub(r"202\d-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}$", "", label).strip())
                    if not _is_valid_dist_county_title(clean_lbl):
                        continue
                    sort_key = m_art.group(1)
                    hits.append((sort_key, href, clean_lbl))
                    page_found += 1
                if page_found == 0 and p > 1:
                    break
        return hits

    batches = await asyncio.gather(*(_scan(spec, pgs) for spec, pgs in SOLARBE_COUNTY_SOURCES))
    for batch in batches:
        for sk, href, lbl in batch:
            if href not in seen or len(lbl) > len(seen[href][1]):
                seen[href] = (sk, lbl)

    ordered = sorted(((sk, href, lbl) for href, (sk, lbl) in seen.items()), key=lambda x: x[0], reverse=True)
    return [{"media": "索比光伏网", "url": href, "title": lbl} for _sk, href, lbl in ordered]


async def _discover_gov_direct_distributed_links() -> list[dict[str, str]]:
    """通道 3：省级能源局/发改委直连官网公示扫描。"""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for media_name, feed_url in DISTRIBUTED_GOV_FEEDS:
        try:
            _, _, links = await fetch_webpage_text(feed_url, timeout=14.0)
        except Exception:
            continue
        for href, label in links:
            if href in seen or not _is_article_link(href, label):
                continue
            clean_lbl = clean_article_title(label)
            if not _is_valid_dist_county_title(clean_lbl):
                continue
            seen.add(href)
            out.append({"media": media_name, "url": href, "title": clean_lbl})
    return out


async def discover_tavily_gov_distributed_links(
    *,
    priority_provinces: list[str] | None = None,
    max_queries: int = 28,
    force_refresh: bool = False,
) -> tuple[list[dict[str, str]], int]:
    """通道 4：通过 Tavily 11-Key 轮询密钥池直扫全国各级 `.gov.cn` 2025–2026 县级分布式光伏承载力与可开放容量公示。

    自动按省 10 天冷却防重复烧额度，并保留 Tavily 返回的 clean snippet 作为防火墙/超时政府站的兜底正文。
    返回 (links, queries_used)。
    """
    from datetime import datetime, timedelta, timezone

    from . import store, tavily_pool

    status = tavily_pool.get_tavily_pool_status()
    if not status["configured"] or status["healthy_keys"] <= 0:
        return [], 0

    default_provinces = [
        "山东省", "河南省", "安徽省", "湖北省", "江西省", "山西省", "陕西省",
        "福建省", "湖南省", "辽宁省", "江苏省", "河北省", "广东省", "浙江省",
        "四川省", "云南省", "贵州省", "甘肃省", "广西壮族自治区", "吉林省",
        "重庆市", "内蒙古自治区", "宁夏回族自治区", "新疆维吾尔自治区",
        "海南省", "上海市", "北京市", "天津市", "青海省", "黑龙江省",
    ]
    target_provinces = list(priority_provinces) if priority_provinces else default_provinces

    # 读取各省上次 Tavily 扫描时间戳（10 天冷却避免每日任务重复烧额度）
    cache_key = "tavily_dpv_prov_scanned_v1"
    raw_ts = store.get_setting(cache_key, "")
    scanned_ts: dict[str, str] = {}
    if raw_ts:
        try:
            loaded = json.loads(raw_ts)
            if isinstance(loaded, dict):
                scanned_ts = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            scanned_ts = {}

    now_utc = datetime.now(timezone.utc)
    due_provinces: list[str] = []
    for prov in target_provinces:
        if force_refresh:
            due_provinces.append(prov)
            continue
        last_iso = scanned_ts.get(prov, "")
        if not last_iso:
            due_provinces.append(prov)
            continue
        try:
            dt = datetime.fromisoformat(last_iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if now_utc - dt >= timedelta(days=10):
                due_provinces.append(prov)
        except Exception:
            due_provinces.append(prov)

    if not due_provinces:
        return [], 0

    # 为重点大省构造精准查询词（每省 1 次 basic 查询 = 1 credit；前 6 个缺口大省额外补 1 次红黄绿承载力查询）
    query_plan: list[tuple[str, str]] = []
    for idx, prov in enumerate(due_provinces):
        sp = _short_province_for_search(prov)
        if not sp:
            continue
        query_plan.append((prov, f"{sp} 分布式光伏 可开放容量 2026 县 承载力"))
        if idx < 6 and len(query_plan) < max_queries:
            query_plan.append((prov, f"{sp} 分布式光伏 承载力评估 红区 黄区 2026"))
        if len(query_plan) >= max_queries:
            break
    query_plan = query_plan[: max(1, max_queries)]

    discovered: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    queries_used = 0
    touched_provs: set[str] = set()

    for prov, q_str in query_plan:
        try:
            items = await tavily_pool.search_tavily(
                q_str,
                include_domains=["gov.cn"],
                max_results=10,
                search_depth="basic",
                timeout=16.0,
            )
            queries_used += 1
            touched_provs.add(prov)
        except (tavily_pool.TavilyPoolExhaustedError, tavily_pool.TavilyNotConfiguredError):
            break
        except Exception:
            continue

        for it in items:
            href = it["url"]
            if href in seen_urls:
                continue
            title = clean_article_title(it["title"])
            snippet = it.get("content", "")
            # 标题或摘要中须明确含承载力/可开放容量信号，且剔除 2021–2024 旧政策/无关意见稿
            title_ok = _is_valid_dist_county_title(title)
            snip_ok = (
                not any(ex in title for ex in _DIST_COUNTY_TITLE_EXCLUDE)
                and any(k in (title + " " + snippet[:300]) for k in ("可开放容量", "承载力", "承载能力", "红区", "黄区", "绿区"))
                and any(yr in (title + " " + href + " " + snippet[:300]) for yr in ("2025", "2026", "2027"))
            )
            if not (title_ok or snip_ok):
                continue
            seen_urls.add(href)
            discovered.append(
                {
                    "media": f"政府官网({prov[:2]})",
                    "url": href,
                    "title": title,
                    "province_hint": prov,
                    "fallback_text": snippet,
                    "published_at": it.get("published_date", ""),
                }
            )

    if touched_provs:
        stamp = now_utc.isoformat(timespec="seconds")
        for p in touched_provs:
            scanned_ts[p] = stamp
        try:
            store.set_setting(cache_key, json.dumps(scanned_ts, ensure_ascii=False))
        except Exception:
            pass

    return discovered, queries_used


async def discover_distributed_county_links(
    max_links: int = 180,
    *,
    priority_provinces: list[str] | None = None,
    use_tavily: bool = True,
    max_tavily_queries: int = 28,
    force_tavily: bool = False,
) -> list[dict[str, str]]:
    """四通道全自动并发发现 2025–2026 全国省/市/县级分布式光伏承载力预警与可开放容量公示：
    1) 索比光伏网（最新全省高清原表，优先排前）
    2) 世纪新能源网（历史与最新全覆盖）
    3) 省级能源局/发改委直连官网
    4) Tavily 11-Key 密钥池全网 `.gov.cn` 县/市级原文直扫（优先补齐低覆盖省份）
    """
    sem = asyncio.Semaphore(4)
    ne21_seen: dict[str, tuple[int, str]] = {}

    async def _scan_ne21(kw: str, pages: int) -> list[tuple[int, str, str]]:
        hits: list[tuple[int, str, str]] = []
        async with sem:
            for p in range(1, max(1, pages) + 1):
                url = f"https://www.ne21.com/news/search.php?kw={quote(kw)}" + (f"&page={p}" if p > 1 else "")
                try:
                    _, _, links = await fetch_webpage_text(url, timeout=14.0)
                except Exception:
                    break
                page_found = 0
                for href, label in links:
                    m_id = re.search(r"show-(\d+)\.html$", urlparse(href).path, re.IGNORECASE)
                    if not m_id:
                        continue
                    article_id = int(m_id.group(1))
                    if article_id < 205000:
                        continue
                    clean_lbl = clean_article_title(label)
                    if not _is_valid_dist_county_title(clean_lbl):
                        continue
                    hits.append((article_id, href, clean_lbl))
                    page_found += 1
                if page_found == 0 and p > 1:
                    break
        return hits

    ne21_task = asyncio.gather(*(_scan_ne21(kw, pgs) for kw, pgs in DISTRIBUTED_COUNTY_QUERIES))
    solarbe_task = _discover_solarbe_distributed_links()
    gov_task = _discover_gov_direct_distributed_links()
    tavily_task = (
        discover_tavily_gov_distributed_links(
            priority_provinces=priority_provinces,
            max_queries=max_tavily_queries,
            force_refresh=force_tavily,
        )
        if use_tavily
        else asyncio.sleep(0, result=([], 0))
    )

    ne21_batches, solarbe_links, gov_links, tavily_res = await asyncio.gather(
        ne21_task,
        solarbe_task,
        gov_task,
        tavily_task,
    )
    tavily_links = tavily_res[0] if isinstance(tavily_res, tuple) else []

    for batch in ne21_batches:
        for aid, href, lbl in batch:
            if href not in ne21_seen or len(lbl) > len(ne21_seen[href][1]):
                ne21_seen[href] = (aid, lbl)
    ne21_links = [
        {"media": "世纪新能源网", "url": href, "title": lbl}
        for _aid, href, lbl in sorted(
            ((aid, href, lbl) for href, (aid, lbl) in ne21_seen.items()),
            key=lambda x: x[0],
            reverse=True,
        )
    ]

    # 轮询交错合并四路发现，确保索比最新全省表、Tavily `.gov.cn` 缺口省原文、省级官网与世纪新能源网均衡消费
    buckets = [b for b in (solarbe_links, tavily_links, gov_links, ne21_links) if b]
    return _interleave_buckets(buckets, max_total=max(1, max_links))


# ---------------- 风电单口径 95%+ 缺口自动补扫（免费垂直风电门户深翻 + Tavily 11-Key 分省定向直采） ---------------- #

WIND_GAP_TARGET_PROVINCES: tuple[str, ...] = (
    "内蒙古自治区",
    "新疆维吾尔自治区",
    "河北省",
    "山东省",
    "甘肃省",
    "辽宁省",
    "吉林省",
    "黑龙江省",
    "山西省",
    "陕西省",
    "河南省",
    "广西壮族自治区",
    "广东省",
    "云南省",
    "宁夏回族自治区",
    "江苏省",
    "青海省",
    "湖南省",
    "湖北省",
    "四川省",
    "安徽省",
    "贵州省",
    "福建省",
    "浙江省",
)

_WIND_PORTAL_FEEDS: tuple[tuple[str, str, int, bool], ...] = (
    # (媒体名, 列表首页, 最大深翻页数上限, 是否允许标题省略MW数字后由正文复核)
    ("北极星风电项目", "https://fd.bjx.com.cn/xm/", 90, True),
    ("北极星风电要闻", "https://fd.bjx.com.cn/yw/", 65, True),
    ("北极星海上风电", "https://fd.bjx.com.cn/hsfd/", 35, True),
    ("中国电力新闻网", "https://www.cpnn.com.cn/news/xny/", 20, False),
    ("世纪新能源风电", "https://www.ne21.com/news/list-1683.html", 6, True),
)

_WIND_TAVILY_DOMAINS: tuple[str, ...] = (
    "gov.cn",
    "bjx.com.cn",
    "in-en.com",
    "cpnn.com.cn",
    "ne21.com",
    "solarbe.com",
    "china5e.com",
    "news.cn",
    "xinhuanet.com",
    "ce.cn",
    "people.com.cn",
    "sasac.gov.cn",
    "cnenergynews.cn",
    "ofweek.com",
    "escn.com.cn",
    "sohu.com",
    "sina.com.cn",
    "163.com",
    "chnenergy.com.cn",
    "chng.com.cn",
    "chd.com.cn",
    "spic.com.cn",
    "ctg.com.cn",
    "cgnpc.com.cn",
    "powerchina.cn",
    "ceec.net.cn",
)

# 严禁放进泛化的「发电」「首台」「首批」（避免把「光伏发电项目核准」「首台风机吊装」误判为并网）
_WIND_TAVILY_GRID_SIGNALS: tuple[str, ...] = (
    "并网",
    "投产",
    "全容量",
    "全容并网",
    "送电",
    "带电",
    "并网发电",
    "投产发电",
    "建成投运",
    "投运",
    "倒送电",
    "电力业务许可",
    "许可公告",
)
_WIND_TAVILY_HARD_EXCLUDE: tuple[str, ...] = (
    "招标",
    "中标",
    "候选",
    "废止",
    "撤销",
    "征求意见",
    "管理办法",
    "股价",
    "财报",
    "业绩",
    "招聘",
    "论坛",
    "大会",
    "展会",
    "拍卖",
    "转让",
    "整机",
    "叶片",
    "塔筒",
    "主机商",
    "齿轮箱",
    "轴承",
    "到2030",
    "2030年",
    "十五五",
    "发电量",
    "利用小时",
    "弃风",
    "电价",
    "海外",
    "越南",
    "巴西",
    "沙特",
    "哈萨克",
    "乌兹别克",
    "欧洲",
    "英国",
    "德国",
    "美国",
    "澳洲",
    "印度",
    "非洲",
    "智利",
    "墨西哥",
    "俄罗斯",
    "日本",
    "韩国",
    "老挝",
    "柬埔寨",
    "巴基斯坦",
    "埃及",
    "南非",
    "土耳其",
)
_WIND_TAVILY_PRECON_ONLY: tuple[str, ...] = (
    "核准",
    "开工",
    "签约",
    "备案",
    "竞配",
    "优选",
    "公示",
    "环评",
    "用地",
    "吊装",
    "基础浇筑",
    "力争",
    "规划",
    "指标",
    "获批",
)

_WIND_ROUNDUP_TAVILY_QUERIES: tuple[tuple[str, str], ...] = (
    # 1) 全国风电与大基地汇总榜
    ("", "2025年 风电项目 并网 投产 汇总 盘点 万千瓦 MW"),
    ("", "2026年 风电项目 并网 投产 汇总 盘点 万千瓦 MW"),
    ("", "2025年 海上风电 全容量并网 投产 项目 汇总 清单 万千瓦"),
    ("", "2026年 海上风电 全容量并网 投产 项目 汇总 清单 万千瓦"),
    ("", "沙戈荒 风电 大基地 全容量并网 投产 2025 2026 万千瓦"),
    ("", "以大代小 老旧风电场 改造 增容 并网 投产 2025 2026 万千瓦"),
    # 2) 五大六小与大型央国企开发商 + EPC 承建商 2025-2026 全容量并网直采
    ("", "华能 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "国家能源集团 OR 龙源电力 风电项目 全容量并网 投产 2025 2026 万千瓦"),
    ("", "华电 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "大唐 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "国家电投 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "三峡能源 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "中广核 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "华润电力 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "中核汇能 OR 中核 风电项目 全容量并网 投产 2025 2026 万千瓦"),
    ("", "京能 OR 申能 OR 粤电 OR 鲁能 OR 陕投 OR 中煤 风电 全容量并网 2025 2026 万千瓦"),
    ("", "远景 OR 金风 OR 明阳 OR 运达 风电项目 全容量并网 投产 2025 2026 万千瓦"),
    ("", "中国电建 承建 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "中国能建 承建 风电项目 全容量并网 投产 2025 2026 万千瓦 MW"),
    ("", "水电四局 OR 水电五局 OR 葛洲坝 OR 山东电建 风电 全容量并网 2025 2026 万千瓦"),
    # 3) 重点缺口省地市级大基地与县域精准深采
    ("内蒙古自治区", "内蒙古能源集团 OR 蒙能 风电 全容量并网 投产 2025 2026 万千瓦"),
    ("内蒙古自治区", "锡林郭勒 OR 乌兰察布 OR 巴彦淖尔 风电 全容量并网 2025 2026 万千瓦"),
    ("内蒙古自治区", "通辽 OR 赤峰 OR 兴安盟 OR 呼伦贝尔 风电 全容量并网 2025 2026 万千瓦"),
    ("内蒙古自治区", "鄂尔多斯 OR 包头 OR 阿拉善 OR 乌海 风电 全容量并网 2025 2026 万千瓦"),
    ("新疆维吾尔自治区", "哈密 OR 昌吉 OR 准东 OR 吐鲁番 风电 全容量并网 2025 2026 万千瓦"),
    ("新疆维吾尔自治区", "塔城 OR 阿勒泰 OR 博州 OR 伊犁 风电 全容量并网 2025 2026 万千瓦"),
    ("新疆维吾尔自治区", "巴州 OR 若羌 OR 达坂城 OR 喀什 OR 阿克苏 风电 全容量并网 2025 2026 万千瓦"),
    ("河北省", "张家口 OR 承德 风电项目 全容量并网 投产 2025 2026 万千瓦"),
    ("河北省", "唐山 OR 沧州 OR 邯郸 OR 邢台 OR 保定 OR 衡水 风电 全容量并网 2025 2026 万千瓦"),
    ("山东省", "滨州 OR 德州 OR 菏泽 OR 聊城 OR 潍坊 风电 全容量并网 2025 2026 万千瓦"),
    ("山东省", "东营 OR 烟台 OR 威海 OR 济宁 OR 临沂 风电 全容量并网 2025 2026 万千瓦"),
    ("甘肃省", "酒泉 OR 瓜州 OR 玉门 OR 张掖 OR 武威 风电 全容量并网 2025 2026 万千瓦"),
    ("甘肃省", "庆阳 OR 白银 OR 定西 OR 平凉 OR 金昌 风电 全容量并网 2025 2026 万千瓦"),
    ("辽宁省", "辽宁 阜新 OR 朝阳 OR 锦州 OR 铁岭 OR 大连 OR 营口 风电 全容量并网 2025 2026 万千瓦"),
    ("吉林省", "吉林 白城 OR 松原 OR 四平 OR 通榆 OR 乾安 OR 大安 风电 全容量并网 2025 2026 万千瓦"),
    ("黑龙江省", "黑龙江 大庆 OR 齐齐哈尔 OR 绥化 OR 佳木斯 OR 鸡西 OR 双鸭山 风电 并网 2025 2026 万千瓦"),
    ("山西省", "山西 朔州 OR 大同 OR 忻州 OR 吕梁 OR 长治 OR 运城 风电 全容量并网 2025 2026 万千瓦"),
    ("陕西省", "陕西 榆林 OR 延安 OR 渭南 OR 咸阳 OR 宝鸡 风电 全容量并网 2025 2026 万千瓦"),
    ("河南省", "河南 商丘 OR 周口 OR 驻马店 OR 南阳 OR 洛阳 OR 信阳 风电 全容量并网 2025 2026 万千瓦"),
    ("广西壮族自治区", "广西 百色 OR 河池 OR 桂林 OR 玉林 OR 贵港 OR 防城港 风电 全容量并网 2025 2026 万千瓦"),
    ("云南省", "云南 曲靖 OR 楚雄 OR 大理 OR 红河 OR 玉溪 OR 昭通 风电 全容量并网 2025 2026 万千瓦"),
    ("宁夏回族自治区", "宁夏 腾格里 OR 吴忠 OR 中卫 OR 固原 OR 石嘴山 风电 全容量并网 2025 2026 万千瓦"),
    ("青海省", "青海 海西 OR 海南州 OR 格尔木 OR 共和 OR 德令哈 风电 全容量并网 2025 2026 万千瓦"),
    ("广东省", "广东 阳江 OR 汕尾 OR 湛江 OR 揭阳 OR 茂名 OR 惠州 风电 全容量并网 2025 2026 万千瓦"),
    ("江苏省", "江苏 盐城 OR 射阳 OR 大丰 OR 如东 OR 滨海 OR 南通 OR 连云港 风电 并网 2025 2026 万千瓦"),
    ("湖南省", "湖南 永州 OR 郴州 OR 邵阳 OR 常德 OR 怀化 OR 益阳 风电 全容量并网 2025 2026 万千瓦"),
    ("湖北省", "湖北 随州 OR 襄阳 OR 荆门 OR 孝感 OR 黄冈 OR 恩施 风电 全容量并网 2025 2026 万千瓦"),
    ("四川省", "四川 凉山 OR 广元 OR 绵阳 OR 甘孜 OR 阿坝 风电 全容量并网 2025 2026 万千瓦"),
    ("安徽省", "安徽 宿州 OR 亳州 OR 阜阳 OR 滁州 OR 淮北 OR 蚌埠 风电 全容量并网 2025 2026 万千瓦"),
    ("贵州省", "贵州 毕节 OR 六盘水 OR 黔南 OR 黔东南 OR 遵义 OR 铜仁 风电 全容量并网 2025 2026 万千瓦"),
)


def _is_valid_wind_grid_hit(
    title: str,
    snippet: str = "",
    *,
    allow_no_cap_in_title: bool = False,
) -> bool:
    """严格判定文章是否为具备明确风电在运/并网装机信号的高价值页面，前置拦截招投标/核准/吊装/海外/设备商新闻。"""
    t = (title or "").strip()
    if len(t) < 6:
        return False
    if any(ex in t for ex in _WIND_TAVILY_HARD_EXCLUDE):
        return False
    combo = f"{t} {(snippet or '')[:500]}"
    if not any(wk in combo for wk in ("风电", "风电场", "风力发电", "海风", "风储", "风光基地", "沙戈荒")):
        return False
    has_grid_in_title = any(gk in t for gk in _WIND_TAVILY_GRID_SIGNALS)
    has_grid_in_combo = any(gk in combo for gk in _WIND_TAVILY_GRID_SIGNALS)
    if not has_grid_in_combo:
        return False
    # 标题明确是核准/开工/签约/竞配/吊装且标题不含并网/投产/送电/许可时，直接跳过防录未并网在建项目
    if any(pk in t for pk in _WIND_TAVILY_PRECON_ONLY) and not has_grid_in_title:
        return False
    if not has_capacity_signal(combo):
        # 垂直风电项目栏目里许多 500MW–2GW 大项目标题不写容量（如「三峡青洲五、七海上风电项目全容量并网」），正文仍会复核容量
        if not (allow_no_cap_in_title and has_grid_in_title):
            return False
    caps = [parse_capacity_kw(m.group(0)) for m in _CAPACITY_RE.finditer(t)]
    valid_caps = [c for c in caps if c is not None]
    if valid_caps and max(valid_caps) < 5000.0:
        return False
    return True


async def discover_wind_portal_links(max_pages: int = 90, max_links: int = 900) -> list[dict[str, str]]:
    """零 Tavily 额度：并发深翻北极星风电项目/要闻/海上风电、中电新闻网及世纪新能源风电，覆盖 2022–2026 全国陆上与海上并网风电项目。"""
    req_pages = max(1, min(int(max_pages), 100))
    sem = asyncio.Semaphore(10)

    async def _fetch_page(list_url: str, allow_no_cap: bool) -> list[tuple[str, str]]:
        async with sem:
            try:
                _, _, links = await fetch_webpage_text(list_url, timeout=14.0)
            except Exception:
                return []
            out: list[tuple[str, str]] = []
            for href, label in links:
                if not _is_article_link(href, label):
                    continue
                if not _is_valid_wind_grid_hit(label, allow_no_cap_in_title=allow_no_cap):
                    continue
                out.append((href, label))
            return out

    async def _scan_one(media_name: str, base_url: str, feed_cap: int, allow_no_cap: bool) -> list[dict[str, str]]:
        pages = max(1, min(req_pages, feed_cap))
        page_urls = [base_url]
        if pages > 1:
            if "cpnn.com.cn" in base_url:
                for p in range(1, pages):
                    page_urls.append(f"{base_url.rstrip('/')}/index_{p}.html")
            elif "ne21.com" in base_url and base_url.endswith(".html"):
                stem = base_url[:-5]
                for p in range(2, pages + 1):
                    page_urls.append(f"{stem}-{p}.html")
            else:
                for p in range(2, pages + 1):
                    page_urls.append(f"{base_url.rstrip('/')}/{p}/")
        batches = await asyncio.gather(*(_fetch_page(u, allow_no_cap) for u in page_urls))
        hits: list[dict[str, str]] = []
        seen: set[str] = set()
        for batch in batches:
            for href, label in batch:
                if href in seen:
                    continue
                seen.add(href)
                hits.append({"media": media_name, "url": href, "title": label, "province_hint": "", "fallback_text": ""})
        return hits

    buckets = await asyncio.gather(*(_scan_one(m, u, cap, anc) for m, u, cap, anc in _WIND_PORTAL_FEEDS))
    return _interleave_buckets(list(buckets), max_total=max(1, max_links))


_WIND_TAVILY_EXCLUDE_DOMAINS: tuple[str, ...] = (
    "zhihu.com",
    "baidu.com",
    "baike.baidu.com",
    "douyin.com",
    "bilibili.com",
    "xiaohongshu.com",
    "weibo.com",
    "taobao.com",
    "jd.com",
    "1688.com",
    "pinduoduo.com",
    "xueqiu.com",
    "guba.eastmoney.com",
    "qichacha.com",
    "tianyancha.com",
    "aiqicha.baidu.com",
    "liepin.com",
    "zhipin.com",
    "51job.com",
    "zhaopin.com",
    "doc88.com",
    "docin.com",
    "renrendoc.com",
    "book118.com",
)

_WIND_WAVE3_OPEN_QUERIES: tuple[tuple[str, str], ...] = (
    ("内蒙古自治区", "内蒙古 风电场 并网发电 投运 2025 2026 MW 兆瓦"),
    ("内蒙古自治区", "锡林郭勒 OR 乌兰察布 OR 赤峰 OR 通辽 风电 并网 2025 2026 兆瓦 MW"),
    ("内蒙古自治区", "巴彦淖尔 OR 鄂尔多斯 OR 阿拉善 OR 呼伦贝尔 风电 并网 2025 2026 兆瓦 MW"),
    ("河北省", "河北 张家口 OR 承德 OR 唐山 OR 沧州 风电 并网发电 投产 2025 2026 MW 兆瓦"),
    ("河北省", "河北 邢台 OR 邯郸 OR 保定 OR 衡水 OR 石家庄 风电 并网 2025 2026 MW 兆瓦"),
    ("新疆维吾尔自治区", "新疆 哈密 OR 昌吉 OR 吐鲁番 OR 巴州 风电 并网发电 2025 2026 MW 兆瓦"),
    ("新疆维吾尔自治区", "新疆 塔城 OR 阿勒泰 OR 博州 OR 伊犁 OR 喀什 风电 并网 2025 2026 MW 兆瓦"),
    ("山东省", "山东 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("山东省", "山东 海上风电 OR 陆上风电 首批并网 全容量并网 2025 2026 兆瓦"),
    ("辽宁省", "辽宁 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("吉林省", "吉林 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("黑龙江省", "黑龙江 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("甘肃省", "甘肃 酒泉 OR 张掖 OR 武威 OR 庆阳 OR 白银 风电 并网发电 2025 2026 MW 兆瓦"),
    ("山西省", "山西 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("陕西省", "陕西 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("河南省", "河南 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("江苏省", "江苏 海上风电 OR 陆上风电 并网发电 投产 2025 2026 MW 兆瓦"),
    ("广东省", "广东 海上风电 OR 陆上风电 并网发电 投产 2025 2026 MW 兆瓦"),
    ("广西壮族自治区", "广西 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("云南省", "云南 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("宁夏回族自治区", "宁夏 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("青海省", "青海 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("湖南省", "湖南 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("湖北省", "湖北 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("四川省", "四川 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("安徽省", "安徽 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("贵州省", "贵州 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
    ("福建省", "福建 海上风电 OR 陆上风电 并网发电 投产 2025 2026 MW 兆瓦"),
    ("浙江省", "浙江 海上风电 OR 陆上风电 并网发电 投产 2025 2026 MW 兆瓦"),
    ("江西省", "江西 风电项目 并网发电 投产 2025 2026 MW 兆瓦"),
)

# Wave 4 缺口省份与 2025-2026 海上/陆上风电精准补扫（优先直击此前 0 增量或低覆盖省份）
_WIND_WAVE4_GAP_QUERIES: tuple[tuple[str, str], ...] = (
    ("浙江省", "浙江 苍南 OR 象山 OR 普陀 OR 玉环 OR 瑞安 OR 舟山 海上风电 并网 2025 2026 兆瓦 万千瓦"),
    ("浙江省", "浙江 华能 OR 国能 OR 浙能 OR 中广核 OR 华润 风电项目 全容量并网 2025 2026"),
    ("江苏省", "江苏 国信大丰 OR 三峡大丰 OR 龙源射阳 OR 盐城 海上风电 并网 2025 2026 万千瓦 MW"),
    ("江苏省", "江苏 陆上风电 OR 分散式风电 连云港 OR 宿迁 OR 淮安 OR 徐州 并网 2025 2026 MW"),
    ("福建省", "福建 连江外海 OR 平潭 OR 长乐外海 OR 莆田 OR 霞浦 OR 宁德 海上风电 并网 2025 2026"),
    ("海南省", "海南 申能CZ2 OR 大唐CZ3 OR 东方CZ8 OR 临高CZ1 OR 儋州 海上风电 并网 2025 2026 万千瓦"),
    ("广西壮族自治区", "广西 防城港 OR 钦州 OR 北海 海上风电 全容量并网 2025 2026 万千瓦 MW"),
    ("广西壮族自治区", "广西 贵港 OR 百色 OR 崇左 OR 河池 OR 玉林 OR 桂林 风电场 并网 2025 2026 MW"),
    ("广东省", "广东 三山岛 OR 阳江青洲 OR 红海湾 OR 徐闻东 OR 湛江 海上风电 全容量并网 2025 2026"),
    ("山东省", "山东 渤中G OR 半岛北N OR 半岛北L OR 日照 OR 乳山 海上风电 全容量并网 2025 2026"),
    ("山东省", "山东 菏泽 OR 德州 OR 聊城 OR 滨州 OR 潍坊 OR 济宁 风电项目 并网 2025 2026 MW"),
    ("山西省", "山西 大同 OR 朔州 OR 忻州 OR 长治 OR 晋中 OR 运城 风电项目 并网发电 2025 2026 MW"),
    ("山西省", "山西 晋能控股 OR 华能 OR 华电 OR 大唐 OR 国能 风电场 全容量并网 2025 2026 万千瓦"),
    ("安徽省", "安徽 宿州 OR 亳州 OR 阜阳 OR 滁州 OR 六安 OR 淮北 风电项目 全容量并网 2025 2026 MW"),
    ("江西省", "江西 赣州 OR 吉安 OR 九江 OR 抚州 OR 上饶 OR 宜春 风电场 全容量并网 2025 2026 MW"),
    ("河北省", "河北 承德 OR 张家口 OR 唐山 OR 沧州 OR 保定 风电项目 全容量并网 2025 2026 万千瓦"),
    ("河北省", "河北 冀北 OR 冀南 华能 OR 大唐 OR 国能 OR 国家电投 OR 河北建投 风电 并网 2025 2026"),
    ("甘肃省", "甘肃 酒泉 OR 庆阳 OR 武威 OR 张掖 OR 白银 OR 陇东 风电项目 全容量并网 2025 2026 万千瓦"),
    ("甘肃省", "甘肃 瓜州 OR 玉门 OR 民勤 OR 凉州 OR 景泰 风电场 全容量并网 2025 2026 MW"),
    ("辽宁省", "辽宁 大连 OR 庄河 OR 营口 OR 丹东 OR 锦州 OR 朝阳 风电 全容量并网 2025 2026 万千瓦"),
    ("吉林省", "吉林 白城 OR 松原 OR 四平 OR 通榆 OR 乾安 OR 大安 风电项目 全容量并网 2025 2026 万千瓦"),
    ("黑龙江省", "黑龙江 齐齐哈尔 OR 大庆 OR 绥化 OR 佳木斯 OR 牡丹江 OR 鸡西 风电 全容量并网 2025 2026"),
    ("宁夏回族自治区", "宁夏 中卫 OR 吴忠 OR 固原 OR 盐池 OR 同心 风电项目 全容量并网 2025 2026 万千瓦"),
    ("陕西省", "陕西 榆林 OR 延安 OR 渭南 OR 咸阳 OR 宝鸡 风电项目 全容量并网 2025 2026 万千瓦"),
    ("河南省", "河南 商丘 OR 周口 OR 驻马店 OR 南阳 OR 洛阳 OR 濮阳 风电项目 全容量并网 2025 2026 MW"),
    ("湖北省", "湖北 襄阳 OR 荆门 OR 随州 OR 孝感 OR 恩施 OR 宜昌 风电项目 全容量并网 2025 2026 MW"),
    ("湖南省", "湖南 永州 OR 郴州 OR 邵阳 OR 怀化 OR 常德 OR 衡阳 风电场 全容量并网 2025 2026 MW"),
    ("四川省", "四川 凉山 OR 攀枝花 OR 广元 OR 绵阳 OR 德阳 风电场 全容量并网 2025 2026 万千瓦"),
    ("贵州省", "贵州 毕节 OR 黔西南 OR 黔南 OR 六盘水 OR 铜仁 OR 遵义 风电场 全容量并网 2025 2026 MW"),
    ("云南省", "云南 曲靖 OR 红河 OR 大理 OR 楚雄 OR 文山 OR 昭通 风电场 全容量并网 2025 2026 万千瓦"),
    ("青海省", "青海 海西 OR 海南州 OR 格尔木 OR 共和 OR 德令哈 风电项目 全容量并网 2025 2026 万千瓦"),
    ("内蒙古自治区", "内蒙古 鄂尔多斯 OR 锡林郭勒 OR 赤峰 OR 呼伦贝尔 OR 兴安盟 风电项目 全容量并网 2025 2026 万千瓦"),
    ("新疆维吾尔自治区", "新疆 哈密 OR 昌吉 OR 木垒 OR 若羌 OR 托里 OR 博州 风电项目 全容量并网 2025 2026 万千瓦"),
    ("", "2025年 海上风电 全容量并网 投产 项目 兆瓦 万千瓦 汇总"),
    ("", "2026年 海上风电 全容量并网 投产 项目 兆瓦 万千瓦"),
    ("", "2025年 陆上风电项目 全容量并网发电 投运 万千瓦 MW"),
    ("", "2026年 风电项目 全容量并网发电 投运 50MW OR 100MW OR 200MW OR 300MW"),
    ("", "国家能源集团 OR 龙源电力 风电项目 全容量并网 2025 2026 万千瓦 MW"),
    ("", "中国华能 OR 华电新能 风电项目 全容量并网 2025 2026 万千瓦 MW"),
    ("", "中国大唐 OR 国家电投 风电项目 全容量并网 2025 2026 万千瓦 MW"),
    ("", "三峡能源 OR 中广核新能源 风电项目 全容量并网 2025 2026 万千瓦 MW"),
    ("", "华润电力 OR 中核汇能 OR 中节能风电 风电项目 全容量并网 2025 2026 MW"),
    ("", "运达股份 OR 金风科技 OR 明阳智能 OR 远景能源 OR 三一重能 风电项目 并网发电 2025 2026 MW"),
    ("", "中国电建 OR 中国能建 承建 风电项目 全容量并网 2025 2026 万千瓦 MW"),
    ("重庆市", "重庆 风电场 全容量并网 投产 2025 2026 MW 万千瓦"),
    ("天津市", "天津 风电项目 并网发电 投产 2025 2026 MW 万千瓦"),
    ("西藏自治区", "西藏 高海拔 风电项目 并网发电 投产 2025 2026 万千瓦 MW"),
)


async def discover_tavily_wind_gap_links(
    *,
    priority_provinces: list[str] | None = None,
    max_queries: int = 110,
    force_refresh: bool = False,
) -> tuple[list[dict[str, str]], int]:
    """通过 Tavily 11-Key 轮询池并发直采 2024–2026 全国风电并网项目（max_results=20 + 开放全网剔除垃圾站，覆盖 MW/兆瓦/万千瓦、首批并网/投运与各省地市大基地）。

    - 优先编排 Wave 4 缺口省/海风精准词 + 开放全网 MW/兆瓦/并网发电 30 省查询 + 央企/EPC/地市大基地专题词；
    - 自动启用 include_raw_content=True（basic 深度 0 额外额度），遇 403/WAF 自动无缝回落至 Tavily 原文；
    - 按省 10 天冷却（station_settings["tavily_wind_prov_scanned_v1"]），避免每日 03:30 重复烧额度；
    - 返回 (links, queries_used)。
    """
    from . import store, tavily_pool

    status = tavily_pool.get_tavily_pool_status()
    if not status["configured"] or status["healthy_keys"] <= 0:
        return [], 0

    target_provinces = list(priority_provinces) if priority_provinces else list(WIND_GAP_TARGET_PROVINCES)
    cache_key = "tavily_wind_prov_scanned_v1"
    raw_ts = store.get_setting(cache_key, "")
    scanned_ts: dict[str, str] = {}
    if raw_ts:
        try:
            loaded = json.loads(raw_ts)
            if isinstance(loaded, dict):
                scanned_ts = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            scanned_ts = {}

    now_utc = datetime.now(timezone.utc)
    due_provinces: list[str] = []
    for prov in target_provinces:
        if force_refresh:
            due_provinces.append(prov)
            continue
        last_iso = scanned_ts.get(prov, "")
        if not last_iso:
            due_provinces.append(prov)
            continue
        try:
            dt = datetime.fromisoformat(last_iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if now_utc - dt >= timedelta(days=10):
                due_provinces.append(prov)
        except Exception:
            due_provinces.append(prov)

    if not due_provinces:
        return [], 0

    # 先排 Wave 4 缺口省/海风精准词，再补开放全网 30 省词与央企/EPC/地市大基地专题词
    query_plan: list[tuple[str, str, bool]] = []
    if force_refresh or len(due_provinces) >= 8:
        for p, q in _WIND_WAVE4_GAP_QUERIES:
            query_plan.append((p, q, True))
        for p, q in _WIND_WAVE3_OPEN_QUERIES:
            query_plan.append((p, q, True))
        for p, q in _WIND_ROUNDUP_TAVILY_QUERIES:
            query_plan.append((p, q, True))
    for idx, prov in enumerate(due_provinces):
        sp = _short_province_for_search(prov)
        if not sp:
            continue
        query_plan.append((prov, f"{sp} 风电项目 全容量并网 投产 2025 2026 万千瓦 MW", False))
        if idx < 18:
            query_plan.append((prov, f"{sp} 风电场 并网发电 名单 清单 汇总 2024 2025 2026 万千瓦", False))
        if len(query_plan) >= max_queries:
            break
    query_plan = query_plan[: max(1, max_queries)]

    discovered: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    queries_used = 0
    touched_provs: set[str] = set()
    sem = asyncio.Semaphore(8)

    async def _run_one(prov: str, q_str: str, open_web: bool) -> tuple[str, list[dict[str, str]], bool]:
        async with sem:
            try:
                items = await tavily_pool.search_tavily(
                    q_str,
                    include_domains=None if open_web else list(_WIND_TAVILY_DOMAINS),
                    exclude_domains=list(_WIND_TAVILY_EXCLUDE_DOMAINS) if open_web else None,
                    max_results=20,
                    search_depth="basic",
                    include_raw_content=True,
                    timeout=20.0,
                )
                return prov, items, True
            except (tavily_pool.TavilyPoolExhaustedError, tavily_pool.TavilyNotConfiguredError):
                return prov, [], False
            except Exception:
                return prov, [], False

    results = await asyncio.gather(*(_run_one(p, q, ow) for p, q, ow in query_plan))
    for prov, items, ok_q in results:
        if ok_q:
            queries_used += 1
            if prov:
                touched_provs.add(prov)
        for it in items:
            href = it["url"]
            if href in seen_urls:
                continue
            title = clean_article_title(it["title"])
            snippet = it.get("content", "")
            raw_c = it.get("raw_content", "")
            if not _is_valid_wind_grid_hit(title, snippet, allow_no_cap_in_title=False):
                continue
            seen_urls.add(href)
            fallback_body = raw_c if len(raw_c) >= len(snippet) else snippet
            discovered.append(
                {
                    "media": f"全网风电({prov[:2]})" if prov else "全网风电汇总",
                    "url": href,
                    "title": title,
                    "province_hint": prov,
                    "fallback_text": fallback_body[:14000],
                    "published_at": it.get("published_date", ""),
                }
            )

    if touched_provs:
        stamp = now_utc.isoformat(timespec="seconds")
        for p in touched_provs:
            scanned_ts[p] = stamp
        try:
            store.set_setting(cache_key, json.dumps(scanned_ts, ensure_ascii=False))
        except Exception:
            pass

    return discovered, queries_used


