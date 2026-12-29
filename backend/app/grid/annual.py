"""直流年报与调度通道的对应关系。年电量可作历史参考，不能覆盖逐时约束。"""
from __future__ import annotations

import calendar
import json
import logging
import re
from functools import lru_cache
from datetime import date
from pathlib import Path

log = logging.getLogger(__name__)
_HERE = Path(__file__).parent
ROUTES = json.loads((_HERE / "corridor_reference.json").read_text(encoding="utf-8"))["corridors"]
SYSTEMS = {cid: row["annual_systems"] for cid, row in ROUTES.items() if "annual_systems" in row}
NAMES = {name for group in SYSTEMS.values() for name in group}
ORIGIN = "https://prpq.nea.gov.cn"
ARTICLE = re.compile(re.escape(ORIGIN) + r"/ndbg/\d+\.html")
PDF = re.compile(re.escape(ORIGIN) + r"/uploads/file\d*/\d{8}/[a-zA-Z0-9_-]+\.pdf")
DEFAULT = _HERE / "transmission_annual.json"


def validate(report: dict) -> None:
    year = report["year"]
    if (type(year) is not int or not 2023 <= year <= date.today().year
            or not ARTICLE.fullmatch(report["url"]) or not PDF.fullmatch(report["pdf"])
            or not re.fullmatch("[a-f0-9]{64}", report["sha256"])
            or not date(year, 12, 31) < date.fromisoformat(report["published"]) <= date.today()
            or set(report["systems"]) != NAMES):
        raise ValueError("年报来源、年份或系统清单不完整")
    hours = 8784 if calendar.isleap(year) else 8760
    for name, row in report["systems"].items():
        mw, energy, util = row["mw"], row["energy_yi_kwh"], row["utilization_pct"]
        if not (type(mw) is int and 100 <= mw <= 20000 and 0 <= energy <= mw * hours / 100000
                and 0 <= util <= 100 and abs(energy * 10000000 / (mw * hours) - util) <= 1
                and type(row["page"]) is int and 1 <= row["page"] <= 600):
            raise ValueError(f"{name} 额定容量、电量、利用率或页码异常")


def read_report(path: Path) -> dict:
    report = json.loads(path.read_text(encoding="utf-8"))
    validate(report)
    return report


@lru_cache(maxsize=1)
def _bundled() -> dict:
    return read_report(DEFAULT)


_REPORT_CACHE: dict[Path, tuple[tuple[int, int] | None, dict, dict]] = {}


def _annual_file_stamp(root: Path) -> tuple[int, int] | None:
    path = root / "grid_sources" / "annual.json"
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def annual_references_stamp(root: Path) -> tuple[str, tuple[int, int] | None]:
    """返回输电年报缓存状态戳，供 HTTP 响应预压缩缓存做键。"""
    return (str(root), _annual_file_stamp(root))


def current_report(root: Path) -> dict:
    stamp = _annual_file_stamp(root)
    hit = _REPORT_CACHE.get(root)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    bundled = _bundled()
    chosen = bundled
    if stamp is not None:
        try:
            newer = read_report(root / "grid_sources" / "annual.json")
            if newer["year"] > bundled["year"]:
                if any(row["mw"] != bundled["systems"][name]["mw"] for name, row in newer["systems"].items()):
                    raise ValueError("缓存与核定容量不符")
                chosen = newer
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            log.warning("输电年报缓存异常，使用随附年报 %s", exc)
    _REPORT_CACHE[root] = (stamp, chosen, references(chosen))
    return chosen


def references(report: dict) -> dict:
    result = {}
    for cid, names in SYSTEMS.items():
        rows = [report["systems"][name] for name in names]
        result[cid] = {
            "year": report["year"], "published": report["published"],
            "url": report["pdf"] + "#page=" + str(rows[0]["page"]),
            "mw": sum(row["mw"] for row in rows),
            "twh": round(sum(row["energy_yi_kwh"] for row in rows) / 10, 3),
        }
    return result


def with_annual_references(payload: dict, root: Path) -> dict:
    """在响应阶段合并，避免改动求解缓存或向历史回放引入未来信息。"""
    if not payload.get("corridors"):
        return payload
    current_report(root)
    hit = _REPORT_CACHE.get(root)
    refs = hit[2] if hit is not None else references(current_report(root))
    return {**payload, "corridors": [
        {**row, "annual": refs[row["corridor_id"]]} if row.get("corridor_id") in refs else row
        for row in payload["corridors"]
    ]}
