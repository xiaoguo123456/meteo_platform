"""有权使用的历史实绩归档。只接收已结束的实测区间和实际运行限额，保留原始粒度及修订批次。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import logging
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import median

from .topology import GRID_CORRIDORS
from .transmission import CST, Constraint, instant, number

log = logging.getLogger(__name__)
EDGES = {edge.corridor_id: edge for edge in GRID_CORRIDORS}
HEADER = "corridor_id,start,minutes,published_at,flow_mw,forward_mw,reverse_mw,source".split(",")
SCHEMA = """CREATE TABLE IF NOT EXISTS observations(
    cid TEXT NOT NULL, start TEXT NOT NULL, published TEXT NOT NULL, minutes INTEGER NOT NULL,
    flow REAL, forward REAL, reverse REAL, source TEXT NOT NULL, received TEXT NOT NULL,
    PRIMARY KEY(start, cid, published)
) WITHOUT ROWID"""


@dataclass(frozen=True)
class Hour:
    flow: float | None
    forward: float | None
    reverse: float | None
    published: datetime
    # 如果小时内换向或限额变化，不能按小时净潮流除以最小限额来验证高载。
    comparable: bool
    trainable: bool
    source: str


def archive(root: Path, url: str) -> Path:
    key = hashlib.sha256(url.encode()).hexdigest()[:16] if url else "manual"
    return root / "grid_sources" / f"measurements-{key}.sqlite"


def parse(data: bytes, now: datetime):
    if not now.tzinfo:
        raise ValueError("接收时间必须含时区")
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
    if rows.fieldnames != HEADER:
        raise ValueError("实绩列名或顺序错误")
    groups = defaultdict(dict)
    for row in rows:
        if None in row or None in row.values():
            raise ValueError(f"第 {rows.line_num} 行列数错误")
        cid = row["corridor_id"]
        edge = EDGES.get(cid)
        ts, issued = instant(row["start"]), instant(row["published_at"])
        minutes = int(row["minutes"])
        source = row["source"].strip()
        flow, fwd, rev = (number(row[k]) for k in HEADER[4:7])
        if (not edge or not source or minutes not in (15, 60) or ts.minute % minutes
                or ts.second or ts.microsecond or not ts + timedelta(minutes=minutes) <= issued <= now
                or all(v is None for v in (flow, fwd, rev))
                or flow is not None and not -edge.rev_cap_mw <= flow <= edge.cap_mw
                or fwd is not None and not 0 <= fwd <= edge.cap_mw
                or rev is not None and not 0 <= rev <= edge.rev_cap_mw
                or flow is not None and (flow > 0 and fwd == 0 or flow < 0 and rev == 0)):
            raise ValueError(f"第 {rows.line_num} 行通道、时间、方向、范围或来源错误")
        group = groups[cid, ts.replace(minute=0), issued]
        if ts.minute in group:
            raise ValueError("同一批次重复时段")
        group[ts.minute] = (minutes, flow, fwd, rev, source)
    if not groups:
        raise ValueError("实绩表为空")
    for (cid, start, issued), group in groups.items():
        minutes = group[0][0] if 0 in group else 0
        if (not minutes or set(group) != set(range(0, 60, minutes))
                or len({(v[0], v[4], tuple(x is None for x in v[1:4])) for v in group.values()}) != 1):
            raise ValueError("每小时必须有同源同批的完整四个区间或一个小时，字段不得缺点")
        for minute, values in group.items():
            yield ((start + timedelta(minutes=minute)).isoformat(), cid, issued.isoformat(), *values)


def ingest(path: Path, data: bytes, now: datetime) -> int:
    """整批校验后增量写入。重复下载幂等，新版本按发布时间覆盖整小时，不删除旧版本。"""
    records = list(parse(data, now))
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path, timeout=20)) as db, db:
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute(SCHEMA)
        for start, cid, issued, *values in records:
            old = db.execute("SELECT minutes, flow, forward, reverse, source FROM observations "
                             "WHERE start=? AND cid=? AND published=?", (start, cid, issued)).fetchone()
            if old:
                if tuple(values) != old:
                    raise ValueError("同一发布批次内容冲突，请使用新修订批次")
                continue
            db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?)",
                       (cid, start, issued, *values, now.astimezone(CST).isoformat()))
        return db.total_changes


def read(path: Path, begin: date, cutoff: datetime) -> dict[tuple[str, datetime], Hour]:
    """限额取小时内保守值，潮流按等长时段取有符号均值。仅取截止时点前已发布且已接收的版本。"""
    if not cutoff.tzinfo:
        raise ValueError("截止时间必须含时区")
    cutoff = cutoff.astimezone(CST)
    grouped = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
        db.execute("PRAGMA busy_timeout=15000")
        rows = db.execute("""SELECT cid, start, published, minutes, flow, forward, reverse, source FROM observations
                             WHERE start >= ? AND start < ? AND published < ? AND received < ?
                             ORDER BY start, cid, published""",
                          (begin.isoformat(), cutoff.isoformat(), cutoff.isoformat(), cutoff.isoformat()))
        for cid, stamp, release, size, flow, forward, reverse, source in rows:
            start = instant(stamp).replace(minute=0)
            key = cid, start
            if key not in grouped or release > grouped[key][0]:
                grouped[key] = release, [], source
            if release == grouped[key][0]:
                grouped[key][1].append((size, flow, forward, reverse))
    result = {}
    for key, (release, parts, source) in grouped.items():
        sizes, flows, forwards, reverses = zip(*parts)
        if sum(sizes) != 60 or len(set(sizes)) != 1:
            raise ValueError("已归档实绩存在缺点")
        flow = None if None in flows else sum(flows) / len(flows)
        fwd = None if None in forwards else min(forwards)
        rev = None if None in reverses else min(reverses)
        comparable = (flow is not None and not min(flows) < 0 < max(flows)
                      and len(set(reverses if flow < 0 else forwards)) == 1)
        usable = flow is not None and all(
            not (f == 0 and (a == 0 or b == 0))
            and (a is None or f <= 0 or f <= a) and (b is None or f >= 0 or -f <= b)
            for _, f, a, b in parts)
        result[key] = Hour(flow, fwd, rev, instant(release), comparable, usable, source)
    return result


@dataclass(frozen=True)
class Summary:
    profiles: dict[str, tuple[tuple[float, ...], date]]
    limits: dict[tuple[str, datetime], Constraint]
    version: str


@lru_cache(maxsize=3)
def _recent(path: Path, stamp: tuple, day: date):
    rows = read(path, day - timedelta(days=56), datetime.combine(day, datetime.min.time(), CST))
    samples = defaultdict(lambda: [[] for _ in range(24)])
    last = {}
    limits = {}
    digest = hashlib.sha256()
    for (cid, ts), row in rows.items():
        edge = EDGES.get(cid)
        # 台账变更后，旧资料若超出当前建模范围，不再自动进入调度。
        if (not edge or edge.pending or (row.forward or 0) > edge.cap_mw
                or (row.reverse or 0) > edge.rev_cap_mw
                or not -edge.rev_cap_mw <= (row.flow or 0) <= edge.cap_mw):
            continue
        if row.trainable:
            samples[cid][ts.hour].append(row.flow)
            last[cid] = ts.date()
        if (day - ts.date()).days <= 28 and (row.forward is not None or row.reverse is not None):
            limits[cid, ts] = Constraint(row.forward, row.reverse, None, row.published, "归档限额", historical=True)
            digest.update(repr((cid, ts, row.forward, row.reverse, row.published)).encode())
    profiles = {cid: (tuple(median(group) for group in hours), last[cid])
                for cid, hours in samples.items() if min(map(len, hours)) >= 14}
    version = day.isoformat() + "-" + digest.hexdigest()[:16] if limits else ""
    return Summary(profiles, limits, version)


def recent(root: Path, day: date) -> Summary:
    from ..config import get_settings

    path = archive(root, get_settings().grid_history_url)
    try:
        info = path.stat()
        return _recent(path, (info.st_ino, info.st_mtime_ns, info.st_size), day)
    except FileNotFoundError:
        return Summary({}, {}, "")
    except (sqlite3.Error, ValueError, OSError) as exc:
        log.warning("读取实绩归档失败，使用已有依据 %s", type(exc).__name__)
        return Summary({}, {}, "")


def export(path: Path, dest: Path, begin: date, now: datetime) -> None:
    rows = read(path, begin, now)
    with dest.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["kind", "key", "hour", "flow_mw", "limit_mw", "source"])
        for (cid, ts), row in rows.items():
            if row.flow is None:
                continue
            limit = row.reverse if row.flow < 0 else row.forward
            writer.writerow(["corridor", cid, ts.isoformat(), row.flow, limit if row.comparable else None,
                             f"实绩归档 {row.source} {row.published.isoformat()}"])


if __name__ == "__main__":
    from ..config import get_settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--import-csv", type=Path)
    parser.add_argument("--export-csv", type=Path)
    parser.add_argument("--begin", type=date.fromisoformat, default=date(2020, 1, 1))
    args = parser.parse_args()
    cfg = get_settings()
    path = archive(args.data_dir, cfg.grid_history_url)
    if args.import_csv:
        if cfg.grid_history_url:
            parser.error("请勿将手工导入内容写入远端来源的归档")
        print("新增原始记录", ingest(path, args.import_csv.read_bytes(), datetime.now(CST)))
    if not path.exists():
        parser.error("当前来源尚未接收实绩")
    if args.export_csv:
        export(path, args.export_csv, args.begin, datetime.now(CST))
    rows = read(path, args.begin, datetime.now(CST))
    paired = [cid for (cid, _), obs in rows.items() if obs.comparable
              and (obs.reverse if obs.flow < 0 else obs.forward)]
    print("归档通道小时数", len(rows), "可核验高载的通道数", len(set(paired)), "可核验高载的通道小时数", len(paired))
