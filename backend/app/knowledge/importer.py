"""方案 B 本地批量导入解析器：兼容 wechatDownload / WeChat-Publisher 导出的 ZIP、Markdown、HTML、JSON、CSV 与 PDF。"""
from __future__ import annotations

import base64
import csv
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from typing import Any

from .collector import (
    RawArticle,
    decode_bytes,
    extract_pdf_article,
    markdown_to_plain_text,
    normalize_date,
    parse_html_article,
)
from .store import normalize_url

MAX_IMPORT_TOTAL_BYTES = 24 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 10 * 1024 * 1024
MAX_ZIP_FILES = 200
MAX_ZIP_UNCOMPRESSED_BYTES = 45 * 1024 * 1024

_SUPPORTED_EXTS = frozenset({".md", ".markdown", ".txt", ".html", ".htm", ".json", ".csv", ".pdf", ".zip"})

_FRONTMATTER_RE = re.compile(r"^\s*---\s*\n([\s\S]*?)\n---\s*\n?", re.M)


def _clean_filename_title(filename: str) -> tuple[str, str]:
    """从文件名剥离日期前缀与扩展名，返回 (标题, 推测日期)。"""
    stem = PurePosixPath(filename.replace("\\", "/")).stem.strip()
    date_guess = normalize_date(stem)
    cleaned = re.sub(r"^(?:20\d{2}[-_.年]?\d{1,2}[-_.月]?\d{1,2}日?)[\s_\-·—–]+", "", stem).strip()
    return (cleaned or stem or "未命名文章")[:240], date_guess


def _parse_simple_yaml(block: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for line in block.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'").strip()
        if key and val:
            meta[key] = val
    return meta


def parse_markdown_file(filename: str, raw_bytes: bytes, *, folder_hint: str = "") -> list[RawArticle]:
    text = decode_bytes(raw_bytes)
    if not text.strip():
        return []
    meta: dict[str, str] = {}
    body = text
    m = _FRONTMATTER_RE.match(text)
    if m:
        meta = _parse_simple_yaml(m.group(1))
        body = text[m.end() :].lstrip()

    fname_title, fname_date = _clean_filename_title(filename)
    heading_title = ""
    for ln in body.splitlines()[:8]:
        s = ln.strip()
        if s.startswith("#"):
            heading_title = s.lstrip("#").strip()
            break

    title = (meta.get("title") or meta.get("标题") or heading_title or fname_title).strip()[:240]
    url = normalize_url(meta.get("url") or meta.get("link") or meta.get("source_url") or meta.get("原文链接") or "")
    author = (meta.get("author") or meta.get("作者") or meta.get("source") or meta.get("account") or folder_hint or "").strip()[:64]
    pub = (
        normalize_date(
            meta.get("published_at")
            or meta.get("publish_time")
            or meta.get("date")
            or meta.get("create_time")
            or meta.get("发布时间")
            or ""
        )
        or fname_date
        or normalize_date(body[:600])
    )
    source_hint = (
        meta.get("source")
        or meta.get("source_name")
        or meta.get("account")
        or meta.get("wechat")
        or meta.get("mp_name")
        or meta.get("公众号")
        or folder_hint
        or author
    ).strip()

    plain = markdown_to_plain_text(body)
    return [
        RawArticle(
            title=title,
            url=url,
            author=author,
            published_at=pub,
            content_md=body.strip(),
            content_text=plain,
            channel="file_import",
            source_hint=source_hint,
        )
    ]


def parse_html_file(filename: str, raw_bytes: bytes, *, folder_hint: str = "") -> list[RawArticle]:
    html_str = decode_bytes(raw_bytes)
    if not html_str.strip():
        return []
    fname_title, fname_date = _clean_filename_title(filename)
    art = parse_html_article(html_str, url="", channel="file_import", fallback_title=fname_title)
    if not art.published_at and fname_date:
        art.published_at = fname_date
    if not art.source_hint and folder_hint:
        art.source_hint = folder_hint
    if not art.author and folder_hint:
        art.author = folder_hint[:64]
    return [art] if art.title else []


def _pick_field(rec: dict[str, Any], keys: tuple[str, ...]) -> str:
    lower_map = {str(k).strip().lower(): v for k, v in rec.items()}
    for k in keys:
        val = rec.get(k)
        if val is None:
            val = lower_map.get(k.lower())
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _record_to_raw_article(rec: dict[str, Any], *, folder_hint: str = "") -> RawArticle | None:
    title = _pick_field(rec, ("title", "标题", "name", "article_title", "msg_title"))[:240]
    url = normalize_url(_pick_field(rec, ("url", "link", "article_url", "source_url", "原文链接", "链接")))
    author = _pick_field(rec, ("author", "作者", "nickname", "account", "mp_name"))[:64]
    source_hint = _pick_field(
        rec,
        ("source_name", "source", "公众号", "来源", "account", "mp_name", "nickname", "wechat_name"),
    ) or folder_hint or author
    pub = normalize_date(
        _pick_field(
            rec,
            ("published_at", "publish_time", "pub_date", "date", "create_time", "发布时间", "发布日期", "时间"),
        )
    )
    raw_content = _pick_field(
        rec,
        ("content_md", "markdown", "content", "content_text", "text", "body", "正文", "内容", "html", "summary", "摘要"),
    )
    if not title and not raw_content:
        return None
    if raw_content and ("<p" in raw_content.lower() or "<div" in raw_content.lower() or "<section" in raw_content.lower()):
        parsed = parse_html_article(
            f"<html><body><article>{raw_content}</article></body></html>",
            url=url,
            channel="file_import",
            fallback_title=title,
        )
        md = parsed.content_md
        plain = parsed.content_text
        if not title:
            title = parsed.title
    else:
        md = raw_content
        plain = markdown_to_plain_text(md)
    if not title:
        title = (plain[:40] or "未命名文章").strip()
    if not pub:
        pub = normalize_date(plain[:500])
    return RawArticle(
        title=title[:240],
        url=url,
        author=author,
        published_at=pub,
        content_md=md,
        content_text=plain,
        channel="file_import",
        source_hint=source_hint,
    )


def parse_json_file(filename: str, raw_bytes: bytes, *, folder_hint: str = "") -> list[RawArticle]:
    text = decode_bytes(raw_bytes)
    data = json.loads(text)
    rows: list[Any]
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = []
        for k in ("articles", "items", "data", "list", "records"):
            if isinstance(data.get(k), list):
                rows = data[k]
                break
        if not rows and any(k in data for k in ("title", "标题", "content", "正文")):
            rows = [data]
    else:
        rows = []

    out: list[RawArticle] = []
    for rec in rows[:MAX_ZIP_FILES]:
        if isinstance(rec, dict):
            art = _record_to_raw_article(rec, folder_hint=folder_hint)
            if art:
                out.append(art)
    return out


def parse_csv_file(filename: str, raw_bytes: bytes, *, folder_hint: str = "") -> list[RawArticle]:
    text = decode_bytes(raw_bytes)
    reader = csv.DictReader(io.StringIO(text))
    out: list[RawArticle] = []
    for idx, row in enumerate(reader):
        if idx >= MAX_ZIP_FILES:
            break
        if isinstance(row, dict):
            art = _record_to_raw_article(row, folder_hint=folder_hint)
            if art:
                out.append(art)
    return out


def _parse_single_bytes(filename: str, raw_bytes: bytes, *, folder_hint: str = "") -> list[RawArticle]:
    ext = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if ext in {".md", ".markdown", ".txt"}:
        return parse_markdown_file(filename, raw_bytes, folder_hint=folder_hint)
    if ext in {".html", ".htm"}:
        return parse_html_file(filename, raw_bytes, folder_hint=folder_hint)
    if ext == ".json":
        return parse_json_file(filename, raw_bytes, folder_hint=folder_hint)
    if ext == ".csv":
        return parse_csv_file(filename, raw_bytes, folder_hint=folder_hint)
    if ext == ".pdf":
        fname_title, fname_date = _clean_filename_title(filename)
        art = extract_pdf_article(raw_bytes, channel="file_import", fallback_title=fname_title)
        if not art.published_at and fname_date:
            art.published_at = fname_date
        if folder_hint:
            art.source_hint = folder_hint
        return [art]
    return []


def parse_zip_file(filename: str, raw_bytes: bytes) -> tuple[list[RawArticle], list[str]]:
    """安全解压并解析 ZIP 导出包（防路径穿越、防解压炸弹、按子目录名自动识别公众号归属）。"""
    articles: list[RawArticle] = []
    warnings: list[str] = []
    total_uncompressed = 0
    processed_files = 0

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member_name = info.filename.replace("\\", "/")
            p = PurePosixPath(member_name)
            if p.is_absolute() or ".." in p.parts:
                warnings.append(f"已拦截不安全压缩包路径: {member_name}")
                continue
            if any(part.startswith("__MACOSX") or part.startswith("._") for part in p.parts):
                continue

            ext = p.suffix.lower()
            if ext not in _SUPPORTED_EXTS or ext == ".zip":
                continue

            if processed_files >= MAX_ZIP_FILES:
                warnings.append(f"压缩包文件数超过 {MAX_ZIP_FILES} 个上限，已截断其余文件")
                break
            if info.file_size > MAX_SINGLE_FILE_BYTES:
                warnings.append(f"跳过超大文件 ({member_name})")
                continue
            if total_uncompressed + info.file_size > MAX_ZIP_UNCOMPRESSED_BYTES:
                warnings.append(f"压缩包总解压体积超过 {MAX_ZIP_UNCOMPRESSED_BYTES // (1024 * 1024)} MB 上限，已停止")
                break

            with zf.open(info, "r") as fp:
                chunk = fp.read(MAX_SINGLE_FILE_BYTES + 1)
            if len(chunk) > MAX_SINGLE_FILE_BYTES:
                warnings.append(f"跳过实际体积超限文件 ({member_name})")
                continue
            total_uncompressed += len(chunk)
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                warnings.append("压缩包实际解压体积超限，已停止")
                break

            processed_files += 1
            # 识别一级/父级目录名作为公众号归属线索（如 兰木达电力现货/2026-03-02_广东复盘.md）
            folder_hint = ""
            if len(p.parts) >= 2:
                candidate = p.parts[-2].strip()
                if candidate and candidate.lower() not in {"articles", "posts", "export", "markdown", "html", "files"}:
                    folder_hint = candidate
            try:
                articles.extend(_parse_single_bytes(p.name, chunk, folder_hint=folder_hint))
            except Exception as exc:
                warnings.append(f"解析失败 ({member_name}): {exc}")

    return articles, warnings


def parse_uploaded_files(files: list[dict[str, Any]]) -> tuple[list[RawArticle], list[str]]:
    """解析前端 JSON 上传的文件列表（每项含 filename + content_base64 或 content_text）。"""
    articles: list[RawArticle] = []
    warnings: list[str] = []
    total_bytes = 0

    for item in files:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or "").strip()
        if not filename:
            continue
        ext = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
        if ext not in _SUPPORTED_EXTS:
            warnings.append(f"不支持的文件格式: {filename}")
            continue

        b64 = item.get("content_base64")
        txt = item.get("content_text")
        if isinstance(b64, str) and b64.strip():
            # 兼容 data:xxx;base64,... 前缀
            clean_b64 = b64.split(",", 1)[-1].strip()
            try:
                raw_bytes = base64.b64decode(clean_b64, validate=False)
            except Exception:
                warnings.append(f"Base64 解码失败: {filename}")
                continue
        elif isinstance(txt, str):
            raw_bytes = txt.encode("utf-8")
        else:
            continue

        if len(raw_bytes) > MAX_SINGLE_FILE_BYTES:
            warnings.append(f"单文件超过 10MB 上限: {filename}")
            continue
        total_bytes += len(raw_bytes)
        if total_bytes > MAX_IMPORT_TOTAL_BYTES:
            raise ValueError(f"单次批量导入总大小不能超过 {MAX_IMPORT_TOTAL_BYTES // (1024 * 1024)} MB")

        try:
            if ext == ".zip":
                zip_arts, zip_warns = parse_zip_file(filename, raw_bytes)
                articles.extend(zip_arts)
                warnings.extend(zip_warns)
            else:
                articles.extend(_parse_single_bytes(filename, raw_bytes))
        except Exception as exc:
            warnings.append(f"解析失败 ({filename}): {exc}")

    return articles, warnings


def match_source_from_hint(hint: str, sources: list[dict[str, Any]]) -> dict[str, Any] | None:
    """根据导入文章的作者/目录线索自动匹配已配置信息源（如「大地量子」-> terraqt）。"""
    clean = (hint or "").strip().lower()
    if not clean:
        return None
    for src in sources:
        if src.get("id") == "local_import":
            continue
        candidates = [
            str(src.get("id") or "").lower(),
            str(src.get("name") or "").lower(),
            str(src.get("wechat_name") or "").lower(),
        ]
        for c in candidates:
            if c and (c == clean or c in clean or clean in c):
                return src
    return None
