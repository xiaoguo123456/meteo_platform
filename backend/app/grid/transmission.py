"""按北京时间和发布批次选取通道运行资料，工程容量、调度限额、计划和实测分开使用。"""
from __future__ import annotations

import csv
import hashlib
import io
import math
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import median

from .load_model import is_rest_day
from .topology import GRID_CORRIDORS, GridCorridor

CST = timezone(timedelta(hours=8))
_BY_ID = {edge.corridor_id: edge for edge in GRID_CORRIDORS}


@dataclass(frozen=True)
class Constraint:
    forward: float | None
    reverse: float | None
    plan: float | None
    published: datetime
    source: str
    forward_samples: int = 0
    reverse_samples: int = 0
    historical: bool = False

    @property
    def inferred_only(self) -> bool:
        return (self.plan is None and (self.forward is None or self.forward_samples > 0)
                and (self.reverse is None or self.reverse_samples > 0))


def instant(value: str) -> datetime:
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("资料时间必须含时区")
    return t.astimezone(CST)


def hour(value: str) -> datetime:
    t = instant(value)
    if t.minute or t.second or t.microsecond:
        raise ValueError("必须使用整点小时起点")
    return t


def number(field: str) -> float | None:
    if not field.strip():
        return None
    v = float(field)
    if not math.isfinite(v):
        raise ValueError("功率必须为有限数值")
    return v


def read_constraints(root: Path, now: datetime) -> tuple[str, dict[tuple[str, datetime], Constraint]]:
    """同一通道同一小时采用最新已发布整行，空字段恢复估值。缺文件时仍可离线推演。"""
    if now.tzinfo is None:
        raise ValueError("推演时间必须含时区")
    from .measurements import recent

    version, records = _operations(root, now)
    history = recent(root, now.astimezone(CST).date())
    if not history.limits:
        return version, records
    # 历史归档只补空缺时段，已发布的运行表整行优先，包括停运、撤回与计划。
    return version + "/" + history.version, {**history.limits, **records}


def _operations(root: Path, now: datetime):
    from ..config import get_settings

    version, manual = _read_path(root / "grid_limits.csv", now)
    url = get_settings().grid_limits_url
    if not url:
        return version, manual
    try:
        fetched_version, fetched = _read_path(feed_path(root, url), now)
    except (OSError, ValueError):
        # 更换工程基准后旧文件可能不兼容。保留人工表，不让远端缓存阻塞求解。
        return version, manual
    if not fetched_version:
        return version, manual
    merged = dict(fetched)
    for key, row in manual.items():
        if key not in merged or row.published >= merged[key].published:
            merged[key] = row
    return version + "/" + fetched_version, merged


def feed_path(root: Path, url: str) -> Path:
    return root / "grid_sources" / ("limits-" + hashlib.sha256(url.encode()).hexdigest()[:16] + ".csv")


def _read_path(path: Path, now: datetime) -> tuple[str, dict]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return "", {}
    # 运行表可包含近一个月历史。按文件版本缓存，未来批次到达发布时刻后立即失效。
    key = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    releases, _ = _read_file(key)
    count = bisect_right(releases, now)
    if count == 0:
        return "", {}
    version, latest = _published(key, count)
    return now.astimezone(CST).strftime("%Y%m%d-") + version, latest


@lru_cache(maxsize=2)
def _read_file(key: tuple):
    return parse_constraints(key[0].read_bytes())


def parse_constraints(data: bytes):
    batches = {}
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    fields = ["corridor_id", "hour", "published_at", "forward_mw", "reverse_mw", "plan_mw", "source"]
    if rows.fieldnames != fields:
        raise ValueError("通道运行表列名不符，应为 " + ",".join(fields))
    for row in rows:
        if None in row or None in row.values():
            raise ValueError(f"通道运行表第 {rows.line_num} 行列数不符")
        edge = _BY_ID.get(row["corridor_id"])
        if not edge or not row["source"].strip():
            raise ValueError(f"通道运行表第 {rows.line_num} 行通道或来源缺失")
        ts, published = hour(row["hour"]), instant(row["published_at"])
        batch = batches.setdefault(published, {})
        entry = edge.corridor_id, ts
        if entry in batch:
            raise ValueError(f"{edge.name} 同时刻同批次存在重复限额")
        f, r, plan = (number(row[k]) for k in fields[3:6])
        if ((f is not None and not 0 <= f <= edge.cap_mw) or
                (r is not None and not 0 <= r <= edge.rev_cap_mw) or
                (plan is not None and not -edge.rev_cap_mw <= plan <= edge.cap_mw)):
            raise ValueError(f"{edge.name} 运行资料超出建模范围，请先核对方向和工程基准")
        batch[entry] = Constraint(f, r, plan, published, row["source"].strip())
    return sorted(batches), batches


@lru_cache(maxsize=2)
def _published(key: tuple, count: int):
    releases, batches = _read_file(key)
    latest = {}
    digest = hashlib.sha256()
    for issued in releases[:count]:
        latest.update(batches[issued])
        digest.update(repr(batches[issued]).encode())
    return digest.hexdigest()[:16], latest


def window(rows: dict, times: list[str], *, as_of: datetime | None = None) -> dict[str, dict[int, Constraint]]:
    if not rows or not times:
        return {}
    # 使用起报日前的完整自然日，使同日不同模式的分时历史样本一致。既不回填计划，也不把停运当作常态。
    dates = [hour(t) for t in times]
    cutoff = (as_of or dates[0]).astimezone(CST).replace(hour=0, minute=0, second=0, microsecond=0)
    by_edge: dict[str, dict[int, Constraint]] = {}
    for cid in sorted({cid for cid, _ in rows}):
        edge = _BY_ID[cid]
        for i, ts in enumerate(dates):
            explicit = rows.get((cid, ts))
            if explicit and explicit.historical:
                explicit = None
            current = explicit
            if not edge.pending and (not explicit or explicit.forward is None or
                                     (edge.rev_cap_mw and explicit.reverse is None)):
                end = min(ts, cutoff.replace(hour=ts.hour))
                days = (end - timedelta(days=d) for d in range(1, 29))
                history = [(day, rows[cid, day]) for day in days if (cid, day) in rows]
                for field in ("forward", "reverse"):
                    if explicit and getattr(explicit, field) is not None:
                        continue
                    sample = [r for _, r in history if (getattr(r, field) or 0) > 0]
                    # 样本充足时分工作日和休息日估计，避免两类限额相互稀释。
                    peers = [r for day, r in history if is_rest_day(day.date()) == is_rest_day(ts.date())
                             and (getattr(r, field) or 0) > 0]
                    if len(peers) >= 7:
                        sample = peers
                    if len(sample) < 7:
                        continue
                    if current is None:
                        current = Constraint(None, None, None, max(r.published for r in sample), "历史同小时中位数")
                    current = replace(current, **{field: median(getattr(r, field) for r in sample),
                                                  field + "_samples": len(sample)})
            if current:
                by_edge.setdefault(cid, {})[i] = current
    return by_edge


def normal_capacity(edge: GridCorridor, params) -> tuple[float, float]:
    """基准只折算一次。运行限额待核的工程仅允许明确的分时资料启用。"""
    if edge.pending:
        return 0.0, 0.0
    factor = {"uhvdc": params.corridor_avail_uhvdc, "ac_tie": params.corridor_avail_ac,
              "intra_section": params.corridor_avail_intra}[edge.kind]
    return edge.cap_mw * factor, edge.rev_cap_mw * factor


def baseline(edge: GridCorridor, params) -> tuple[float, float]:
    """历史送电记录只扩展有证据的正向调节段，不提高基荷或爬坡速度。"""
    fwd, rev = normal_capacity(edge, params)
    if fwd > 0:
        fwd = max(fwd, min(edge.observed_forward_mw, edge.cap_mw))
    return fwd, rev


def at(base: tuple[float, float], record: Constraint | None) -> tuple[float, float]:
    if not record:
        return base
    # 计划可以修正缺资料时的折减假设，不能覆盖明确限额、停运或启用限额待核工程。
    plan = record.plan or 0.0
    return (record.forward if record.forward is not None else max(base[0], plan) if base[0] else 0.0,
            record.reverse if record.reverse is not None else max(base[1], -plan) if base[1] else 0.0)
