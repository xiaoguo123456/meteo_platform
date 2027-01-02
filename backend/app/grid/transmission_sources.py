"""定期采集能源局年报与官方通道线索。独立进程内顺序读取 PDF，避免与站点解析并发。"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from .annual import ARTICLE, NAMES, ORIGIN, PDF, ROUTES, current_report, references, validate

log = logging.getLogger(__name__)
HEADER = "系统额定输送容量(兆瓦)总输送电量(亿千瓦时)能量利用率(%)"
ROW = re.compile(r"(\S+)\s+(\d{3,5})\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)")


class Page(HTMLParser):
    def __init__(self, url: str, data: bytes):
        super().__init__()
        self.links = {}
        self._base = url
        self._href = ""
        self._label = []
        self._texts = []
        self._hidden = False
        self.feed(data.decode("utf-8"))
        self.close()
        self.text = "".join(self._texts)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._hidden = True
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._label = []

    def handle_data(self, data):
        if not self._hidden:
            data = re.sub(r"\s+", "", data)
            self._texts.append(data)
            if self._href:
                self._label.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._hidden = False
        if tag == "a" and self._href:
            url = urljoin(self._base, self._href)
            if url.startswith("https://" + urlsplit(self._base).netloc + "/") and any(self._label):
                self.links[url] = "".join(self._label)
            self._href = ""


def download(client, url: str, limit: int = 2_000_000) -> bytes:
    buf = bytearray()
    with client.stream("GET", url, follow_redirects=False) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(65536):
            if len(buf) + len(chunk) > limit:
                raise ValueError("下载超过大小限制")
            buf.extend(chunk)
    return bytes(buf)


def parse_pages(pages, year: int) -> dict:
    rows = {}
    for number, text in enumerate(pages, 1):
        text = unicodedata.normalize("NFKC", text)
        compact = re.sub(r"\s+", "", text)
        if number == 1 and f"{year}年全国电力可靠性年度报告" not in compact:
            raise ValueError("报告封面与目录年份不符")
        if HEADER not in compact:
            continue
        # 同页可能还有可靠性表、多端直流表。只取指定表头下的四列数据。
        section = re.split(r"系\s*统\s*额定输送容量", text)[-1]
        for line in section.splitlines():
            if re.match(r"^\s*表\s*\d+[-－]", line):
                break
            match = ROW.fullmatch(line.strip())
            if not match or match[1] not in NAMES:
                continue
            if match[1] in rows:
                raise ValueError(f"{match[1]} 出现重复记录")
            rows[match[1]] = dict(mw=int(match[2]), energy_yi_kwh=float(match[3]),
                                  utilization_pct=float(match[4]), page=number)
    if rows.keys() != NAMES:
        raise ValueError(f"年报缺少系统 {sorted(NAMES - rows.keys())}")
    return rows


def pdf_pages(data: bytes):
    import pypdfium2

    doc = pypdfium2.PdfDocument(data)
    try:
        if not 1 <= len(doc) <= 600:
            raise ValueError("年报页数异常")
        for page in doc:
            try:
                text = page.get_textpage()
                try:
                    yield text.get_text_bounded()
                finally:
                    text.close()
            finally:
                page.close()
    finally:
        doc.close()


def save(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(f.name, path)


def promote(folder: Path, old: dict, report: dict) -> str:
    validate(report)
    if report["year"] < old["year"]:
        raise ValueError("拒绝回退到旧年报")
    if report["sha256"] == old["sha256"]:
        return "年报未变"
    changes = [cid for cid, ref in references(report).items() if ref["mw"] != ROUTES[cid]["base_mw"]]
    changed_systems = [k for k, v in report["systems"].items() if old["systems"][k]["mw"] != v["mw"]]
    if report["year"] == old["year"] or changes or changed_systems:
        save(folder / f"review-{report['year']}-{report['sha256'][:12]}.json",
             dict(report=report, corridors=changes, systems=changed_systems))
        return "同年修订或容量变化，待复核"
    save(folder / "annual.json", report)
    return "已更新年度输送电量"


def collect_report(client, folder: Path) -> dict:
    index = ORIGIN + "/ndbg"
    links = Page(index, download(client, index)).links
    year, url = max((int(m[1]), url) for url, title in links.items()
                    if ARTICLE.fullmatch(url) and (m := re.fullmatch(r"(\d{4})年全国电力可靠性年度报告", title)))
    old = current_report(folder.parent)
    if year < old["year"]:
        raise ValueError("目录未找到当前或更新年报")
    article = Page(url, download(client, url))
    pdf, = [u for u in article.links if PDF.fullmatch(u)]
    published = re.search(r"发布时间[：:](\d{4}-\d\d-\d\d)", article.text)
    if not published:
        raise ValueError("年报缺少发布日期")
    data = download(client, pdf, 30_000_000)
    digest = hashlib.sha256(data).hexdigest()
    report = dict(year=year, url=url, published=published[1], pdf=pdf, sha256=digest,
                  systems=parse_pages(pdf_pages(data), year))
    return dict(year=year, url=url, sha256=digest, status=promote(folder, old, report))


CSG_CHANNELS = ("gsyw", "yxcz")


def _csg_feed(year: int, channel: str) -> str:
    return f"https://www.csg.cn/xwzx/{year}/{year}{channel}/"


def feeds(year: int, month: int | None = None) -> list[str]:
    hosts = "jsb hbj hdj sdb dbj xbj hzj xjb sxb gsb zjb scb henb hunb gzb fjb".split()
    notices = "dbj xbj hzj gsb xjb fjb zjb sxb scb sdb".split()
    industry = "xbj hdj hunb xjb fjb sxb sdb".split()
    csg_years = (year, year - 1) if month == 1 else (year,)
    return [f"https://{h}.nea.gov.cn/dtyw/jgdt/" for h in hosts] + [
        f"https://{h}.nea.gov.cn/dtyw/tzgg/" for h in notices
    ] + [f"https://{h}.nea.gov.cn/dtyw/hyxx/" for h in industry] + [
        "https://nfj.nea.gov.cn/xwzx/hyxx/",
        "https://hbj.nea.gov.cn/dtyw/tzgg/", "https://hdj.nea.gov.cn/dtyw/tzgg/",
        "https://nfj.nea.gov.cn/xwzx/tzgg/", "https://jsb.nea.gov.cn/dtyw/gg/",
        "https://jsb.nea.gov.cn/dtyw/hyxx/", "https://jsb.nea.gov.cn/dtyw/tz/",
        "https://nfj.nea.gov.cn/xwzx/jgdt/", "https://ynb.nea.gov.cn/dtyw/gzdt/",
        "https://www.impc.com.cn/node_1058.html", "https://www.impc.com.cn/node_1052.html",
        *[_csg_feed(y, ch) for y in csg_years for ch in CSG_CHANNELS],
        "https://www.nea.gov.cn/",
    ]


TOPIC = re.compile("潮流|输送电量|送电量|陕电入皖|宁电入湘|川电入渝|渝电入川|通道|联网|送电|断面|输电|特高压|过江|跨省|信息披露|省间|外送|跨区|直流|西电东送|输变电|限额|送出能力|输送能力|额定容量")
POWER = re.compile(r"\d+(?:\.\d+)?(?:、\d+(?:\.\d+)?)*(?:万千瓦|兆瓦|MW|GW|千瓦)(?!时|h)", re.I)
ENERGY = re.compile(r"\d+(?:\.\d+)?(?:[万亿]?千瓦时|[万亿]度电|[MGT]Wh)", re.I)
DISCLOSURE = re.compile("96点潮流|逐小时潮流|实际潮流|平均潮流|运行限额|断面约束|输电限额|正式投入运营|正式投运")
WATCH = {cid: row["watch"] for cid, row in ROUTES.items() if row.get("watch")}


def candidates(text: str) -> dict:
    text = re.sub(r"[-—－]+", "至", re.sub(r"\s+", "", text))
    mentions = list(POWER.finditer(text))
    result = {}
    for cid, aliases in WATCH.items():
        for alias in aliases:
            nearby = []
            for hit in re.finditer(re.escape(alias), text):
                start, end = hit.start() - 120, hit.end() + 120
                values = [m.group() for m in mentions if start <= m.start() < end]
                if values and TOPIC.search(text[max(0, start):end]):
                    nearby.extend(values)
            if nearby:
                result[cid] = {"keyword": alias, "mentions": list(dict.fromkeys(nearby))[:6]}
                break
    return result


def evidence(text: str) -> dict:
    """仅返回待核线索。电量、披露要求和投运消息不会进入功率或运行表。"""
    text = re.sub(r"[-—－]+", "至", re.sub(r"\s+", "", text))
    result = {}
    for cid, aliases in WATCH.items():
        clues = {}
        for alias in aliases:
            for hit in re.finditer(re.escape(alias), text):
                left = re.split("[。！？；]", text[max(0, hit.start() - 90):hit.start()])[-1]
                right = re.split("[。！？；]", text[hit.end():hit.end() + 150], maxsplit=1)[0]
                segment = left + alias + right
                for item in DISCLOSURE.finditer(segment):
                    clues[item.group()] = alias
                for item in ENERGY.finditer(segment):
                    context = segment[:item.start()]
                    if (re.search("累计|送电|输电|输送|入川|入渝|电量|外送", context)
                            and not re.search("预计|计划|目标|有望|每年可|年可|设计|将达|力争", context)):
                        clues[item.group()] = alias
        if clues:
            result[cid] = dict(list(clues.items())[:8])
    return result


def _is_not_found(exc: Exception) -> bool:
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404


def collect_news(client, folder: Path, now: datetime) -> dict:
    urls, errors = {}, []
    path = folder / "candidates.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    sources = feeds(now.year, now.month)
    # 跨年 1 月期间，南网当年栏目尚未建档时常返回 404 或空栏目；若同栏目另一年度抓取成功则不记为告警。
    rollover_peer: dict[str, str] = {}
    if now.month == 1:
        for ch in CSG_CHANNELS:
            curr, prev = _csg_feed(now.year, ch), _csg_feed(now.year - 1, ch)
            rollover_peer[curr] = prev
            rollover_peer[prev] = curr
    succeeded: set[str] = set()
    pending_rollover_errors: list[tuple[str, str, str]] = []
    for address in sources:
        try:
            page = Page(address, download(client, address))
            if not page.links:
                if address in rollover_peer:
                    pending_rollover_errors.append((address, rollover_peer[address], "栏目未读到链接"))
                    continue
                raise ValueError("栏目未读到链接")
            succeeded.add(address)
            for url, title in page.links.items():
                if TOPIC.search(title) and re.fullmatch(r"/[\w./-]+\.html?", urlsplit(url).path):
                    urls[url] = title[:120]
        except (httpx.HTTPError, ValueError) as exc:
            if address in rollover_peer and _is_not_found(exc):
                pending_rollover_errors.append((address, rollover_peer[address], str(exc)[:150]))
            else:
                errors.append([address, str(exc)[:150]])
    for address, peer, reason in pending_rollover_errors:
        if peer not in succeeded:
            errors.append([address, reason])
    found = {}
    articles = list(urls.items())
    if len(articles) > 40:
        # 按日轮换，避免栏目顺序固定导致尾部地区永远无法检查。
        offset = (now.toordinal() % ((len(articles) + 39) // 40)) * 40
        articles = articles[offset:] + articles[:offset]
    for url, title in articles[:40]:
        try:
            page = Page(url, download(client, url))
            text = title + "。" + page.text
            matches, clues = candidates(text), evidence(text)
            if matches or clues:
                found[url] = dict(title=title, seen=now.isoformat(), matches=matches, evidence=clues)
        except (httpx.HTTPError, ValueError) as exc:
            errors.append([url, str(exc)[:150]])
    if found:
        merged = {**old, **found}
        save(path, dict(sorted(merged.items(), key=lambda item: item[1]["seen"], reverse=True)[:500]))
    return dict(feeds=len(sources), watched=len(WATCH), checked=min(len(urls), 40),
                skipped=max(len(urls) - 40, 0), matched=len(found), errors=errors)


def sync(root: Path, *, scheduled: bool = False) -> None:
    folder = root / "grid_sources"
    folder.mkdir(exist_ok=True, parents=True)
    state = folder / "status.json"
    if scheduled and state.exists() and 0 <= time.time() - state.stat().st_mtime < 23 * 3600:
        return
    now = datetime.now(timezone.utc)
    status = {"checked_at": now.isoformat()}
    with httpx.Client(timeout=12, headers={"User-Agent": "Meteo-Grid/1.0"}) as client:
        try:
            status["annual"] = collect_report(client, folder)
        except Exception as exc:
            log.exception("年报采集失败，继续使用已核资料")
            status["annual_error"] = str(exc)[:300]
        try:
            status["news"] = collect_news(client, folder, now)
        except Exception as exc:
            log.exception("通道公告采集失败")
            status["news_error"] = str(exc)[:300]
    save(state, status)
    print(json.dumps(status, ensure_ascii=False))
    if "annual_error" in status or "news_error" in status:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="采集输电年报和官方通道公告")
    parser.add_argument("--data-dir", type=Path, required=True, help="服务数据目录")
    parser.add_argument("--scheduled", action="store_true", help="近期已采集则跳过")
    args = parser.parse_args()
    sync(args.data_dir, scheduled=args.scheduled)
