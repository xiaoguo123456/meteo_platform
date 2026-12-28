"""按发布批次选择输送实绩。电量只形成分时段软约束，不替代运行计划和限额。"""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import median

import numpy as np

from . import annual
from .load_model import MONTHLY_LOAD_FACTOR
from .topology import CORRIDOR_SOURCES, GRID_CORRIDORS, GridCorridor

BOOK = json.loads(Path(__file__).with_name("corridor_history.json").read_text(encoding="utf-8"))
SYSTEMS = {**annual.SYSTEMS, **BOOK["mapping"]}
PARTIAL = {"dc_hb_sh", "dc_yn_gd", "dc_gz_gd", "dc_lugu", "dc_gaoling", "dc_yn_gx"}
EDGES = {e.corridor_id: e for e in GRID_CORRIDORS}
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reference:
    year: int
    kind: str
    mw: float
    source: str
    systems: str
    hourly: tuple[float, ...] = ()
    end: str = ""


def select(year: int, *, before: date, root: Path | None = None) -> dict[str, Reference]:
    """只选早于目标年、在起报前已公布的完整年度。允许回测明确指定事后出版截止日。"""
    reports = list(BOOK["reports"])
    for doc in (annual.read_report(annual.DEFAULT), annual.current_report(root) if root else None):
        if doc:
            reports.append(dict(year=doc["year"], published=doc["published"], url=doc["url"],
                                values={k: v["energy_yi_kwh"] for k, v in doc["systems"].items()}))
    result = {}
    for report in sorted(reports, key=lambda r: (r["year"], r["published"])):
        y = report["year"]
        available = max(report["published"], report.get("available", ""))
        if not 1 <= year - y <= 3 or date.fromisoformat(available) >= before:
            continue
        hours = 8784 if calendar.isleap(y) else 8760
        for cid, names in SYSTEMS.items():
            edge = EDGES[cid]
            if edge.pending or not set(names) <= report["values"].keys():
                continue
            mw = sum(report["values"][n] for n in names) * 100000 / hours
            if not 0 < mw <= max(edge.cap_mw, edge.rev_cap_mw):
                raise ValueError(f"{cid} 历史电量超出工程范围")
            if cid in PARTIAL:
                kind = "分项核对" if edge.rev_cap_mw else "分项下界"
            else:
                kind = "双向总量" if edge.rev_cap_mw else "年度送电"
            result[cid] = Reference(y, kind, mw, report["url"], "、".join(names))
    return result


@lru_cache(maxsize=4)
def _profiles(path: Path, stamp: tuple[int, int, int], cutoff: date):
    """从独立的训练文件提取近八周同小时中位数。核验文件永不自动参与训练。"""
    from .transmission_verify import _read_actuals

    samples = {}
    for day, rows in _read_actuals(path).items():
        if not 1 <= (cutoff - date.fromisoformat(day)).days <= 56:
            continue
        for (kind, cid, hour), (flow, limit) in rows.items():
            if kind != "corridor" or limit == 0 or EDGES[cid].pending:
                continue
            edge = EDGES[cid]
            if not -edge.rev_cap_mw <= flow <= edge.cap_mw or limit is not None and abs(flow) > limit:
                raise ValueError(f"{cid} 历史潮流与容量不一致")
            samples.setdefault(cid, [[] for _ in range(24)])[hour].append(flow)
    return {cid: tuple(median(group) for group in hours)
            for cid, hours in samples.items() if min(map(len, hours)) >= 14}


def public_references(cutoff: date, root: Path | None = None) -> dict[str, Reference]:
    refs = select(cutoff.year, before=cutoff, root=root)
    # 投运首年不按全年折算。无完整年报时，只用覆盖至少半年的已结束运行区间。
    for cid, row in annual.ROUTES.items():
        period = row.get("energy_reference")
        if not period or cid in refs or EDGES[cid].pending or EDGES[cid].rev_cap_mw:
            continue
        source = CORRIDOR_SOURCES[period["source"]]
        start, end = (date.fromisoformat(period[key]) for key in ("start", "end"))
        days = (end - start).days + 1
        if days >= 180 and 0 < (cutoff - end).days <= 365 and source["date"] < cutoff.isoformat():
            mw = period["twh"] * 1e6 / (24 * days)
            if 0 < mw <= EDGES[cid].cap_mw:
                refs[cid] = Reference(end.year, "区间送电", mw, source["url"], row["name"], end=end.isoformat())
    return refs


def live(root: Path, cutoff: date) -> dict[str, Reference]:
    refs = public_references(cutoff, root)
    from .measurements import recent

    for cid, (profile, end) in recent(root, cutoff).profiles.items():
        refs[cid] = Reference(end.year, "逐时实绩", sum(profile) / 24, "", "近八周", profile, end.isoformat())
    path = root / "grid_history.csv"
    try:
        stat = path.stat()
        profiles = _profiles(path, (stat.st_ino, stat.st_mtime_ns, stat.st_size), cutoff)
    except FileNotFoundError:
        return refs
    except (ValueError, OSError) as exc:
        log.warning("手工历史潮流文件不可用，保留归档或公开资料校准：%s", exc)
        return refs
    end = cutoff - timedelta(days=1)
    for cid, profile in profiles.items():
        refs[cid] = Reference(end.year, "逐时实绩", sum(profile) / 24, "", "近八周", profile, end.isoformat())
    return refs


def version(refs: dict[str, Reference]) -> str:
    data = json.dumps({cid: asdict(v) for cid, v in refs.items()}, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def blocks(edge: GridCorridor, ref: Reference, dates, records, load, wetness, hydro_share):
    """每六小时累计送电量的软区间。以受端负荷分配日内形状，水电送端随丰枯变化。"""
    if edge.pending or ref.kind == "分项核对":
        return
    days = np.array([calendar.monthrange(dates[0].year, m)[1] for m in range(1, 13)])
    mean_load = np.average(list(MONTHLY_LOAD_FACTOR.values()), weights=days)
    for start in range(0, len(dates), 24):
        end = min(start + 24, len(dates))
        mean = max(1., np.mean(load[start:end]))
        for first in range(start, end, 6):
            # 有分时资料时完全交还实时模型，不把停运期间少送的电量摊给其他时段。
            indices = [i for i in range(first, min(end, first + 6))
                       if i not in records or (ref.hourly and records[i].inferred_only)]
            if not indices:
                continue
            if ref.hourly:
                values = [ref.hourly[dates[i].hour] for i in indices]
                target = sum(values)
                margin = .15 * sum(map(abs, values))
                yield indices, target - margin, target + margin, 3.5
                continue
            target = 0.
            for i in indices:
                season = MONTHLY_LOAD_FACTOR[dates[i].month] / mean_load
                hydro = 1 + .8 * hydro_share * (np.clip(wetness[i], 0, 1) - .53)
                shape = 1 + .5 * (np.clip(load[i] / mean, .5, 1.5) - 1)
                target += ref.mw * season * hydro * shape
            # 分项只约束最低量级，双向合计只抑制过度周转，禁止奖励对送。
            if ref.kind == "年度送电":
                yield indices, .95 * target, 1.05 * target, 3.5
            elif ref.kind == "区间送电":
                yield indices, .85 * target, 1.15 * target, 2.
            elif ref.kind == "分项下界":
                yield indices, .85 * target, None, 1.
            elif ref.kind == "双向总量":
                yield indices, None, 1.25 * target, 1.
