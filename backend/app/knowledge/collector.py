"""行业知识库多通道采集器：官网直采、RSS/Atom、微信读书公众号(可选)与 Tavily 网页转载发现。

全部外网抓取均经由 `net_security.safe_fetch_bytes`（逐跳 SSRF 校验 + 流式字节上限），
并仅使用 Python 标准库与已安装的 `httpx` / `pypdf`，零额外依赖、低内存占用。
"""
from __future__ import annotations

import asyncio
import email.utils
import html
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from .. import net_security
from .store import CST, normalize_url

log = logging.getLogger("app.knowledge.collector")

BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "iframe", "form", "button", "select", "textarea"})
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_CHROME_TAGS = frozenset({"nav", "footer", "header", "aside"})
_ASSET_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".eot",
    ".mp4", ".mp3", ".avi", ".mov", ".zip", ".rar", ".7z", ".exe", ".dmg",
})
_NOISE_URL_SEGMENTS = (
    "/login", "/signin", "/register", "/signup", "/logout", "/cart",
    "/about", "/contact", "/join", "/career", "/recruit", "/privacy",
    "/terms", "/legal", "/cookie", "/sitemap", "/search", "/tag/",
    "/author/", "/page/", "/what_we_do/", "/product/", "/prduct/",
    "javascript:", "mailto:", "tel:",
)
_NOISE_DOMAINS = frozenset({
    "baike.baidu.com",
    "zhidao.baidu.com",
    "qichacha.com",
    "www.qichacha.com",
    "qcc.com",
    "www.qcc.com",
    "tianyancha.com",
    "www.tianyancha.com",
    "aiqicha.baidu.com",
    "www.zhipin.com",
    "www.liepin.com",
    "www.zhaopin.com",
    "www.51job.com",
    "jobs.51job.com",
})
_WECHAT_CAPTCHA_MARKERS = (
    "环境异常",
    "完成验证",
    "wappoc_appmsgcaptcha",
    "secitptpage/verify",
    "当前环境异常",
)
_MAIN_CONTENT_IDS = frozenset({
    "js_content",
    "article-content",
    "article_content",
    "post-content",
    "news-content",
    "entry-content",
    "detail-content",
    "main-content",
})
_MAIN_CONTENT_CLASSES = (
    "rich_media_content",
    "article-content",
    "article_content",
    "article-body",
    "article_box",
    "post-content",
    "entry-content",
    "news-content",
    "news_content",
    "news-detail",
    "news_detail",
    "detail-content",
    "info-content",
    "blog-content",
    "markdown-body",
    "join3_btm_02",
    "prose",
)
_BOILERPLATE_LINES = (
    "点击上方蓝字关注",
    "点击阅读原文",
    "阅读原文",
    "预览时标签不可点",
    "收录于合集",
    "喜欢此内容的人还喜欢",
    "微信扫一扫",
    "使用小程序",
    "取消",
    "允许",
    "赞",
    "在看",
    "分享",
    "收藏",
)


@dataclass
class RawArticle:
    title: str
    url: str = ""
    author: str = ""
    published_at: str = ""
    content_md: str = ""
    content_text: str = ""
    channel: str = "website"
    source_hint: str = ""


def decode_bytes(raw: bytes, content_type: str = "") -> str:
    """稳健解码网页/文件字节流（支持 UTF-8 / GB18030 / meta charset）。"""
    if not raw:
        return ""
    m = re.search(r"charset=([^\s;\"']+)", content_type or "", re.I)
    candidates: list[str] = []
    if m:
        candidates.append(m.group(1).strip().lower())
    head = raw[:2048].decode("ascii", errors="ignore")
    m2 = re.search(r"charset=['\"]?([a-zA-Z0-9_-]+)", head, re.I)
    if m2:
        candidates.append(m2.group(1).strip().lower())
    candidates.extend(["utf-8-sig", "utf-8", "gb18030", "gbk"])
    seen: set[str] = set()
    for enc in candidates:
        if enc in seen:
            continue
        seen.add(enc)
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def normalize_date(raw: str | int | float | None) -> str:
    """将常见日期格式（ISO/中文/RFC2822/Unix秒级时间戳）统一归一化为 YYYY-MM-DD。"""
    if raw is None:
        return ""
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1_000_000_000_000:
            ts /= 1000.0
        if 1_200_000_000 <= ts <= 2_500_000_000:
            return datetime.fromtimestamp(ts, tz=CST).strftime("%Y-%m-%d")
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{10,13}", s):
        return normalize_date(int(s))
    m = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m_compact = re.search(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)", s)
    if m_compact:
        y, mo, d = int(m_compact.group(1)), int(m_compact.group(2)), int(m_compact.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CST).strftime("%Y-%m-%d")
    except Exception:
        pass
    try:
        dt2 = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt2.tzinfo is None:
            return dt2.strftime("%Y-%m-%d")
        return dt2.astimezone(CST).strftime("%Y-%m-%d")
    except Exception:
        return ""


def markdown_to_plain_text(md: str) -> str:
    """将 Markdown 规整为纯文本用于检索、字数统计与关键词过滤。"""
    s = md or ""
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"^[#>\-*+\s]+", "", s, flags=re.M)
    s = re.sub(r"[`*_~]+", "", s)
    s = re.sub(r"\n{2,}", "\n", s)
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _clean_markdown_lines(raw_md: str) -> str:
    lines: list[str] = []
    prev_blank = False
    for raw_line in raw_md.splitlines():
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if not line:
            if not prev_blank and lines:
                lines.append("")
                prev_blank = True
            continue
        if line in _BOILERPLATE_LINES:
            continue
        lines.append(line)
        prev_blank = False
    return "\n".join(lines).strip()


class _HtmlArticleParser(HTMLParser):
    """零依赖轻量 HTML 转 Markdown + 元信息解析器，兼容微信公众号与企业官网。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.doc_title: str = ""
        self.h1_title: str = ""
        self.h2_title: str = ""
        self.wx_title: str = ""
        self.wx_author: str = ""
        self.wx_time: str = ""
        self.time_datetime: str = ""

        self._in_title = False
        self._in_h1 = False
        self._in_h2 = False
        self._h2_buf: list[str] = []
        self._capture_target: str | None = None
        self._capture_depth = 0

        self._skip_depth = 0
        self._chrome_depth = 0
        self._main_depth = 0
        self._in_main = False

        self._main_chunks: list[str] = []
        self._body_chunks: list[str] = []
        self._in_body = False
        self._heading_prefix = ""

    def _emit(self, text: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_main:
            self._main_chunks.append(text)
        if self._in_body and self._chrome_depth == 0:
            self._body_chunks.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        el_id = attr_map.get("id", "").lower()
        el_cls = attr_map.get("class", "").lower()

        if t == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").lower()
            val = attr_map.get("content") or ""
            if key and val and key not in self.meta:
                self.meta[key] = val
            return

        if t == "body":
            self._in_body = True

        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return

        if self._skip_depth > 0:
            return

        is_void = t in _VOID_TAGS

        if t in _CHROME_TAGS and not self._in_main and not is_void:
            self._chrome_depth += 1

        if t == "title":
            self._in_title = True
        elif t == "h1" and not self.h1_title:
            self._in_h1 = True
        elif t == "h2" and not self.h2_title:
            self._in_h2 = True
            self._h2_buf = []

        if el_id == "activity-name":
            self._capture_target = "wx_title"
            self._capture_depth = 1
        elif el_id == "js_name":
            self._capture_target = "wx_author"
            self._capture_depth = 1
        elif el_id == "publish_time":
            self._capture_target = "wx_time"
            self._capture_depth = 1
        elif self._capture_target and not is_void:
            self._capture_depth += 1

        if t == "time" and not self.time_datetime:
            dt_attr = attr_map.get("datetime", "")
            if dt_attr:
                self.time_datetime = dt_attr

        is_main_candidate = (
            el_id in _MAIN_CONTENT_IDS
            or t in {"article", "main"}
            or any(c in el_cls for c in _MAIN_CONTENT_CLASSES)
        )
        if not self._in_main and is_main_candidate and not is_void:
            self._in_main = True
            self._main_depth = 1
        elif self._in_main and not is_void:
            self._main_depth += 1

        if t in {"h1", "h2", "h3", "h4"}:
            level = min(4, int(t[1]))
            self._heading_prefix = "#" * level + " "
            self._emit(f"\n\n{self._heading_prefix}")
        elif t in {"p", "div", "section", "article", "blockquote", "tr"}:
            if t == "blockquote":
                self._emit("\n\n> ")
            else:
                self._emit("\n\n")
        elif t == "br":
            self._emit("\n")
        elif t == "li":
            self._emit("\n- ")
        elif t in {"td", "th"}:
            self._emit(" | ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "meta":
            self.handle_starttag(tag, attrs)
        elif t == "br":
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_TAGS:
            return
        if t in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = False
        elif t == "h1":
            self._in_h1 = False
        elif t == "h2" and self._in_h2:
            self._in_h2 = False
            cand = re.sub(r"\s+", " ", "".join(self._h2_buf)).strip()
            if len(cand) >= 8 and not _is_generic_title(cand):
                self.h2_title = cand
            self._h2_buf = []

        if self._capture_target:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                self._capture_target = None

        if t in {"h1", "h2", "h3", "h4", "p", "div", "section", "blockquote", "tr", "li"}:
            self._emit("\n")
            if t in {"h1", "h2", "h3", "h4"}:
                self._heading_prefix = ""

        if self._in_main:
            self._main_depth -= 1
            if self._main_depth <= 0:
                self._in_main = False

        if t in _CHROME_TAGS and self._chrome_depth > 0 and not self._in_main:
            self._chrome_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_title:
            self.doc_title += data
        if self._in_h1:
            self.h1_title += data
        if self._in_h2:
            self._h2_buf.append(data)
        if self._capture_target == "wx_title":
            self.wx_title += data
        elif self._capture_target == "wx_author":
            self.wx_author += data
        elif self._capture_target == "wx_time":
            self.wx_time += data
        self._emit(data)

    def extracted_markdown(self) -> str:
        main_md = _clean_markdown_lines("".join(self._main_chunks))
        body_md = _clean_markdown_lines("".join(self._body_chunks))
        if len(main_md) >= 160 or (len(main_md) >= 60 and len(main_md) >= len(body_md) * 0.4):
            return main_md
        return body_md or main_md


_GENERIC_PAGE_TITLES = frozenset({
    "公司新闻", "新闻动态", "行业周报", "市场分析", "行业报告", "微信公众平台", "首页",
})


def _strip_site_title_suffix(title: str) -> str:
    s = re.sub(r"\s+", " ", (title or "")).strip()
    if not s:
        return ""
    for sep in (" - ", " | ", "｜", " — ", " · ", "_", "-"):
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            if len(parts) >= 2 and len(parts[0]) >= 6 and parts[0] not in _GENERIC_PAGE_TITLES:
                return parts[0]
    return s


def _is_generic_title(t: str) -> bool:
    clean = (t or "").strip()
    if len(clean) < 4:
        return True
    base = re.split(r"[\s_\-|｜·]+", clean)[0]
    return clean in _GENERIC_PAGE_TITLES or base in _GENERIC_PAGE_TITLES


def parse_html_article(
    html_str: str,
    *,
    url: str = "",
    channel: str = "website",
    fallback_title: str = "",
) -> RawArticle:
    """解析微信公众号或常规网页 HTML 为结构化 RawArticle。"""
    if any(m in html_str for m in _WECHAT_CAPTCHA_MARKERS) and "mp.weixin.qq.com" in (url or html_str):
        raise RuntimeError("微信公众号页面触发频控验证，建议改用本地批量导入或 RSS 源")

    parser = _HtmlArticleParser()
    parser.feed(html_str)
    parser.close()

    # 微信公众号内嵌 JS 元信息提取（ct/nickname/msg_title）
    wx_js_title = ""
    wx_js_author = ""
    wx_js_ct = ""
    m_t = re.search(r"var\s+msg_title\s*=\s*['\"]([^'\"]+)['\"]", html_str)
    if m_t:
        wx_js_title = html.unescape(m_t.group(1)).strip()
    m_a = re.search(r"var\s+nickname\s*=\s*(?:htmlDecode\()?['\"]([^'\"]+)['\"]", html_str)
    if m_a:
        wx_js_author = html.unescape(m_a.group(1)).strip()
    m_c = re.search(r"var\s+(?:ct|create_time)\s*=\s*['\"]?(\d{10})['\"]?", html_str)
    if m_c:
        wx_js_ct = m_c.group(1)

    wx_t = re.sub(r"\s+", " ", parser.wx_title).strip()
    if len(wx_t) > 90 and "mp.weixin.qq.com" not in (url or ""):
        wx_t = ""
    doc_clean = _strip_site_title_suffix(parser.doc_title)
    og_clean = _strip_site_title_suffix(parser.meta.get("og:title", "").strip())
    h1_clean = re.sub(r"\s+", " ", parser.h1_title).strip()
    h2_clean = re.sub(r"\s+", " ", parser.h2_title).strip()
    fb_clean = re.sub(r"\s+", " ", fallback_title).strip()

    title_candidates = [
        wx_t,
        wx_js_title,
        og_clean if not _is_generic_title(og_clean) else "",
        doc_clean if not _is_generic_title(doc_clean) else "",
        h1_clean if not _is_generic_title(h1_clean) else "",
        h2_clean if not _is_generic_title(h2_clean) else "",
        fb_clean,
        h1_clean,
        doc_clean,
    ]
    title = next((t for t in title_candidates if t and len(t) >= 2), "").strip()[:240]

    author_candidates = [
        parser.wx_author.strip(),
        wx_js_author,
        parser.meta.get("author", "").strip(),
        parser.meta.get("og:site_name", "").strip(),
    ]
    author = next((a for a in author_candidates if a), "").strip()[:64]

    date_candidates = [
        parser.wx_time,
        wx_js_ct,
        parser.meta.get("article:published_time", ""),
        parser.meta.get("og:release_date", ""),
        parser.meta.get("pubdate", ""),
        parser.meta.get("publishdate", ""),
        parser.time_datetime,
    ]
    published_at = ""
    for cand in date_candidates:
        nd = normalize_date(cand)
        if nd:
            published_at = nd
            break

    md = parser.extracted_markdown()
    text = markdown_to_plain_text(md)
    if not published_at:
        published_at = normalize_date(text[:500])

    return RawArticle(
        title=title,
        url=normalize_url(url),
        author=author,
        published_at=published_at,
        content_md=md,
        content_text=text,
        channel=channel,
        source_hint=author,
    )


def extract_pdf_article(
    raw_bytes: bytes,
    *,
    url: str = "",
    channel: str = "website",
    fallback_title: str = "",
    max_pages: int = 30,
) -> RawArticle:
    """使用内置 pypdf 提取 PDF 研报文本（限制页数避免内存与耗时失控）。"""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    meta_title = ""
    try:
        if reader.metadata and reader.metadata.title:
            meta_title = str(reader.metadata.title).strip()
    except Exception:
        pass

    pages_text: list[str] = []
    for idx, page in enumerate(reader.pages[:max_pages]):
        try:
            txt = (page.extract_text() or "").strip()
        except Exception:
            txt = ""
        if txt:
            pages_text.append(txt)
    full_text = "\n\n".join(pages_text).strip()
    first_line = next((ln.strip() for ln in full_text.splitlines() if len(ln.strip()) >= 6), "")
    title = (meta_title or fallback_title or first_line or "PDF 行业报告").strip()[:240]
    published_at = normalize_date(title) or normalize_date(full_text[:800])

    return RawArticle(
        title=title,
        url=normalize_url(url),
        author="",
        published_at=published_at,
        content_md=full_text,
        content_text=re.sub(r"\s+", " ", full_text).strip(),
        channel=channel,
    )


async def _fetch_with_retry(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 24.0,
    max_bytes: int = 8 * 1024 * 1024,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str, httpx.Headers]:
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            return await net_security.safe_fetch_bytes(
                url,
                headers=headers or BROWSER_HEADERS,
                timeout=timeout,
                max_bytes=max_bytes,
                client=client,
            )
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.8)
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _fmt_exc(exc: Exception) -> str:
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


async def fetch_url_article(
    url: str,
    *,
    channel: str = "website",
    fallback_title: str = "",
    client: httpx.AsyncClient | None = None,
) -> RawArticle:
    """安全抓取单个公网文章/研报链接（逐跳 SSRF 校验 + 8MB 字节上限）。"""
    raw, final_url, headers = await _fetch_with_retry(
        url,
        headers=BROWSER_HEADERS,
        timeout=24.0,
        max_bytes=8 * 1024 * 1024,
        client=client,
    )
    ctype = (headers.get("content-type") or "").lower()
    path_low = urlsplit(final_url).path.lower()
    if "application/pdf" in ctype or path_low.endswith(".pdf"):
        return extract_pdf_article(raw, url=final_url, channel=channel, fallback_title=fallback_title)
    text_body = decode_bytes(raw, ctype)
    if "text/plain" in ctype or "text/markdown" in ctype or path_low.endswith((".md", ".txt")):
        lines = [ln.strip() for ln in text_body.splitlines() if ln.strip()]
        title = fallback_title or (lines[0].lstrip("# ").strip() if lines else final_url)
        return RawArticle(
            title=title[:240],
            url=normalize_url(final_url),
            published_at=normalize_date(text_body[:500]),
            content_md=text_body.strip(),
            content_text=markdown_to_plain_text(text_body),
            channel=channel,
        )
    return parse_html_article(text_body, url=final_url, channel=channel, fallback_title=fallback_title)


class _LinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
            href = attr_map.get("href", "")
            if href:
                self._cur_href = href
                self._cur_text = [attr_map.get("title", "")]

    def handle_data(self, data: str) -> None:
        if self._cur_href is not None and data:
            self._cur_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._cur_href is not None:
            txt = re.sub(r"\s+", " ", " ".join(self._cur_text)).strip()
            self.links.append((self._cur_href, txt))
            self._cur_href = None
            self._cur_text = []


def _root_domain(host: str) -> str:
    parts = [p for p in (host or "").lower().split(".") if p]
    if len(parts) >= 3 and parts[-1] == "cn" and parts[-2] in {"com", "org", "gov", "edu", "net"}:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host.lower()


def extract_candidate_links(html_str: str, base_url: str, *, max_links: int = 18) -> list[tuple[str, str]]:
    """从官网列表页提取可能是文章或研报的链接列表，过滤导航/静态资源/登录页。"""
    parser = _LinkExtractor()
    parser.feed(html_str)
    parser.close()

    base_sp = urlsplit(base_url)
    base_root = _root_domain(base_sp.hostname or "")
    base_norm = normalize_url(base_url)

    scored: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for href, text in parser.links:
        h = (href or "").strip()
        if not h or h.startswith("#") or any(seg in h.lower() for seg in ("javascript:", "mailto:", "tel:")):
            continue
        full = normalize_url(urljoin(base_url, h))
        if not full.startswith(("http://", "https://")) or full == base_norm or full in seen:
            continue
        sp = urlsplit(full)
        host = (sp.hostname or "").lower()
        path_low = (sp.path or "/").lower()
        if any(path_low.endswith(ext) for ext in _ASSET_EXTS):
            continue
        if any(seg in path_low for seg in _NOISE_URL_SEGMENTS):
            continue

        same_site = _root_domain(host) == base_root
        is_wx = host == "mp.weixin.qq.com" and "/s" in path_low
        is_pdf = path_low.endswith(".pdf")
        if not (same_site or is_wx or is_pdf):
            continue
        if path_low in {"/", "/index.html", "/index.htm"} and not sp.query:
            continue

        title = (text or "").strip()[:180]
        score = 0
        if is_pdf or is_wx:
            score += 4
        if re.search(
            r"/(?:news|blog|insight|insights|article|articles|post|posts|research|report|reports|hyzb|scfx|hybg|detail|info|view)/",
            path_low,
        ):
            score += 3
        if re.search(r"(?:/20\d{2}/|\d{3,}\.html?$|id=\d+)", full, re.I):
            score += 3
        if len(title) >= 8:
            score += 3
        elif len(title) >= 4:
            score += 1
        else:
            score -= 2

        if score < 3:
            continue
        seen.add(full)
        scored.append((score, full, title))

    scored.sort(key=lambda x: -x[0])
    return [(u, t) for _, u, t in scored[:max_links]]


async def collect_website_source(
    source: dict[str, Any],
    *,
    max_new_per_url: int = 12,
    existing_checker: Callable[[str, str], bool] | None = None,
) -> tuple[list[RawArticle], int, list[str]]:
    """采集配置了官网列表页的信息源，返回 (新文章列表, 跳过重复数, 错误列表)。"""
    urls = list((source.get("config") or {}).get("website_urls") or [])
    articles: list[RawArticle] = []
    skipped = 0
    errors: list[str] = []
    if not urls:
        return articles, skipped, errors

    async with httpx.AsyncClient(headers=BROWSER_HEADERS, follow_redirects=False, timeout=24.0) as client:
        for list_url in urls[:6]:
            try:
                raw, final_url, headers = await _fetch_with_retry(
                    list_url,
                    headers=BROWSER_HEADERS,
                    timeout=24.0,
                    max_bytes=4 * 1024 * 1024,
                    client=client,
                )
                page_html = decode_bytes(raw, headers.get("content-type") or "")
                links = extract_candidate_links(page_html, final_url, max_links=max_new_per_url + 6)
            except Exception as exc:
                errors.append(f"官网列表抓取失败 ({list_url}): {_fmt_exc(exc)}")
                continue

            fetched_this_url = 0
            for link_url, link_title in links:
                if fetched_this_url >= max_new_per_url:
                    break
                if existing_checker and existing_checker(link_url, link_title):
                    skipped += 1
                    continue
                try:
                    art = await fetch_url_article(
                        link_url,
                        channel="website",
                        fallback_title=link_title,
                        client=client,
                    )
                    if art.title and (art.content_text or art.content_md):
                        articles.append(art)
                        fetched_this_url += 1
                except Exception as exc:
                    log.debug("抓取官网文章失败 %s: %s", link_url, exc)
                await asyncio.sleep(0.25)

    return articles, skipped, errors


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def parse_rss_or_atom(xml_text: str) -> list[RawArticle]:
    """解析标准 RSS 2.0 / Atom 订阅源（兼容 we-mp-rss / Wechat2RSS 等自建 Feed）。"""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text.strip().encode("utf-8"))
    out: list[RawArticle] = []

    items = [el for el in root.iter() if _local_tag(el.tag) in {"item", "entry"}]
    for el in items:
        title = ""
        link = ""
        author = ""
        pub = ""
        body_html = ""
        summary_html = ""

        for child in el:
            lt = _local_tag(child.tag)
            txt = (child.text or "").strip()
            if lt == "title" and not title:
                title = html.unescape(txt)
            elif lt == "link" and not link:
                href = (child.attrib.get("href") or "").strip()
                link = href or txt
            elif lt in {"author", "creator"} and not author:
                if txt:
                    author = txt
                else:
                    for sub in child:
                        if _local_tag(sub.tag) == "name" and (sub.text or "").strip():
                            author = (sub.text or "").strip()
                            break
            elif lt in {"pubdate", "published", "updated", "date"} and not pub:
                pub = normalize_date(txt)
            elif lt in {"encoded", "content"} and len(txt) > len(body_html):
                body_html = txt
            elif lt in {"description", "summary"} and len(txt) > len(summary_html):
                summary_html = txt

        raw_body = body_html or summary_html
        if raw_body and ("<" in raw_body and ">" in raw_body):
            parsed = parse_html_article(
                f"<html><body><article>{raw_body}</article></body></html>",
                url=link,
                channel="rss",
                fallback_title=title,
            )
            md = parsed.content_md
            plain = parsed.content_text
        else:
            md = html.unescape(raw_body).strip()
            plain = markdown_to_plain_text(md)

        if title:
            out.append(
                RawArticle(
                    title=title[:240],
                    url=normalize_url(link),
                    author=author[:64],
                    published_at=pub,
                    content_md=md,
                    content_text=plain,
                    channel="rss",
                    source_hint=author,
                )
            )
    return out


async def collect_rss_source(
    source: dict[str, Any],
    *,
    max_items: int = 25,
    existing_checker: Callable[[str, str], bool] | None = None,
) -> tuple[list[RawArticle], int, list[str]]:
    rss_url = str((source.get("config") or {}).get("rss_url") or "").strip()
    articles: list[RawArticle] = []
    skipped = 0
    errors: list[str] = []
    if not rss_url:
        return articles, skipped, errors

    try:
        raw, _final_url, headers = await net_security.safe_fetch_bytes(
            rss_url,
            headers=BROWSER_HEADERS,
            timeout=20.0,
            max_bytes=4 * 1024 * 1024,
        )
        xml_text = decode_bytes(raw, headers.get("content-type") or "")
        parsed = parse_rss_or_atom(xml_text)
    except Exception as exc:
        errors.append(f"RSS 订阅解析失败 ({rss_url}): {exc}")
        return articles, skipped, errors

    async with httpx.AsyncClient(headers=BROWSER_HEADERS, follow_redirects=False, timeout=18.0) as client:
        for item in parsed[:max_items]:
            if existing_checker and existing_checker(item.url, item.title):
                skipped += 1
                continue
            # 若 RSS 仅给短摘要且链接非微信（避免触发微信频控），尝试补全正文
            if len(item.content_text) < 260 and item.url and "mp.weixin.qq.com" not in item.url:
                try:
                    full = await fetch_url_article(
                        item.url,
                        channel="rss",
                        fallback_title=item.title,
                        client=client,
                    )
                    if len(full.content_text) > len(item.content_text):
                        item.content_md = full.content_md
                        item.content_text = full.content_text
                        item.published_at = item.published_at or full.published_at
                        item.author = item.author or full.author
                except Exception:
                    pass
                await asyncio.sleep(0.2)
            articles.append(item)

    return articles, skipped, errors


async def collect_weread_mp_source(
    source: dict[str, Any],
    cookie: str,
    *,
    max_items: int = 15,
    existing_checker: Callable[[str, str], bool] | None = None,
) -> tuple[list[RawArticle], int, list[str]]:
    """可选增量通道：通过微信读书网页端 Cookie 读取已绑定公众号（bookId）最新文章。"""
    book_id = str((source.get("config") or {}).get("weread_book_id") or "").strip()
    articles: list[RawArticle] = []
    skipped = 0
    errors: list[str] = []
    if not book_id or not (cookie or "").strip():
        return articles, skipped, errors

    hdrs = {
        **BROWSER_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://weread.qq.com/",
        "Cookie": cookie.strip(),
    }
    cover_url = f"https://weread.qq.com/api/mp/cover?bookId={book_id}"
    try:
        raw, _final, _resp_h = await net_security.safe_fetch_bytes(
            cover_url,
            headers=hdrs,
            timeout=18.0,
            max_bytes=2 * 1024 * 1024,
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        errors.append(f"微信读书接口请求失败: {exc}")
        return articles, skipped, errors

    err_code = data.get("errCode") if isinstance(data, dict) else None
    if err_code in {-2012, -2041, -2010}:
        errors.append("微信读书 Cookie 已过期，请在「筛选与定时」中更新 Cookie")
        return articles, skipped, errors
    if isinstance(data, dict) and err_code not in (None, 0):
        errors.append(f"微信读书返回异常（errCode={err_code}）")
        return articles, skipped, errors

    rows = []
    if isinstance(data, dict):
        for key in ("reviews", "items", "articles", "data"):
            val = data.get(key)
            if isinstance(val, list):
                rows = val
                break

    for item in rows[:max_items]:
        if not isinstance(item, dict):
            continue
        review = item.get("review") if isinstance(item.get("review"), dict) else item
        mp_info = review.get("mpInfo") if isinstance(review.get("mpInfo"), dict) else review
        title = str(mp_info.get("title") or review.get("title") or "").strip()
        link = str(mp_info.get("doc_url") or mp_info.get("url") or review.get("url") or "").strip()
        abstract = str(mp_info.get("content") or review.get("abstract") or review.get("content") or "").strip()
        pub = normalize_date(mp_info.get("time") or review.get("createTime") or item.get("createTime"))
        if not title:
            continue
        if existing_checker and existing_checker(link, title):
            skipped += 1
            continue
        articles.append(
            RawArticle(
                title=title[:240],
                url=normalize_url(link),
                author=str(source.get("wechat_name") or source.get("name") or ""),
                published_at=pub,
                content_md=abstract,
                content_text=markdown_to_plain_text(abstract),
                channel="weread_mp",
                source_hint=str(source.get("wechat_name") or source.get("name") or ""),
            )
        )
    return articles, skipped, errors


def clean_web_markdown(raw_md: str) -> str:
    """清洗 Tavily raw_content 等网页抓取 Markdown 中的导航菜单、图片标记与重复空行。"""
    s = (raw_md or "").strip()
    if not s:
        return ""
    # 剥离嵌套图片链接 [![alt](img)](url) 与普通图片 ![alt](img)
    s = re.sub(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)", "", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", s)

    out_lines: list[str] = []
    for raw_line in s.splitlines():
        line = raw_line.strip()
        if not line:
            if out_lines and out_lines[-1] != "":
                out_lines.append("")
            continue
        # 丢弃纯导航链接行（如 "* [首页](/)" 或连续多个短链接菜单 "[产品A](/p1) [产品B](/p2)"）
        links_in_line = re.findall(r"\[([^\]]{1,40})\]\([^)]+\)", line)
        stripped_without_links = re.sub(r"\[[^\]]*\]\([^)]+\)", "", line)
        stripped_without_links = re.sub(r"[\s*\-+|｜/·•>]+", "", stripped_without_links)
        if links_in_line and not stripped_without_links:
            if len(links_in_line) >= 2 or len(links_in_line[0]) <= 12:
                continue
        # 将正文中的内联链接还原为可读文本
        clean_line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        clean_line = re.sub(r"\s+", " ", clean_line).strip()
        if not clean_line or clean_line in _BOILERPLATE_LINES:
            continue
        if clean_line in {"首页", "关于我们", "联系我们", "返回顶部", "登录", "注册", "法律声明", "隐私政策", "网站地图", "查看详情", "了解更多"}:
            continue
        out_lines.append(clean_line)

    return "\n".join(out_lines).strip()


async def collect_tavily_source(
    source: dict[str, Any],
    *,
    max_queries: int = 2,
    max_results_per_query: int = 8,
    existing_checker: Callable[[str, str], bool] | None = None,
) -> tuple[list[RawArticle], int, list[str]]:
    """复用全站 Tavily 轮询池，按周检索目标公众号在各行业平台的网页转载与研究报告。"""
    queries = list((source.get("config") or {}).get("tavily_queries") or [])
    articles: list[RawArticle] = []
    skipped = 0
    errors: list[str] = []
    if not queries:
        return articles, skipped, errors

    from ..stations import tavily_pool

    status = tavily_pool.get_tavily_pool_status()
    if not status.get("configured"):
        return articles, skipped, errors

    seen_urls: set[str] = set()
    async with httpx.AsyncClient(headers=BROWSER_HEADERS, follow_redirects=False, timeout=16.0) as client:
        for q in queries[:max_queries]:
            try:
                hits = await tavily_pool.search_tavily(
                    q,
                    max_results=max_results_per_query,
                    search_depth="basic",
                    include_raw_content=True,
                    timeout=18.0,
                )
            except (tavily_pool.TavilyNotConfiguredError, tavily_pool.TavilyPoolExhaustedError) as exc:
                errors.append(str(exc))
                break
            except Exception as exc:
                errors.append(f"Tavily 检索失败: {exc}")
                continue

            for hit in hits:
                url = normalize_url(hit.get("url") or "")
                title = (hit.get("title") or "").strip()[:240]
                if not url or not title or url in seen_urls:
                    continue
                host = (urlsplit(url).hostname or "").lower()
                if host in _NOISE_DOMAINS:
                    continue
                seen_urls.add(url)
                if existing_checker and existing_checker(url, title):
                    skipped += 1
                    continue

                raw_c = clean_web_markdown((hit.get("raw_content") or "").strip())
                snippet = (hit.get("content") or "").strip()
                pub = normalize_date(hit.get("published_date") or "")

                md = raw_c if len(raw_c) >= 350 else snippet
                plain = markdown_to_plain_text(md)

                # 若 Tavily 仅返回短摘要且非微信页，尝试直接抓取全文（失败时安全回退摘要）
                if len(plain) < 350 and "mp.weixin.qq.com" not in host:
                    try:
                        fetched = await fetch_url_article(
                            url,
                            channel="tavily_wechat",
                            fallback_title=title,
                            client=client,
                        )
                        if len(fetched.content_text) > len(plain):
                            md = fetched.content_md
                            plain = fetched.content_text
                            pub = pub or fetched.published_at
                    except Exception:
                        pass
                    await asyncio.sleep(0.2)

                if not pub:
                    pub = normalize_date(plain[:600])

                articles.append(
                    RawArticle(
                        title=title,
                        url=url,
                        author=str(source.get("wechat_name") or source.get("name") or ""),
                        published_at=pub,
                        content_md=md,
                        content_text=plain,
                        channel="tavily_wechat",
                        source_hint=str(source.get("wechat_name") or source.get("name") or ""),
                    )
                )

    return articles, skipped, errors
