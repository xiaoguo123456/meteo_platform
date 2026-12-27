"""只读回放日前电价的历史分时基准与储能策略，不以事后天气代替事前调度预测。

在仓库根目录运行 PYTHONPATH=backend python scripts/audit_grid_prices.py 目录 [--storage] [--csv 分区回放.csv]
目录中的文件是按天保存的 /api/price/day?date=YYYY-MM-DD 响应。
只使用交易日前一天北京时间 08:00 已抓取的完整历史曲线，所有方法比较同一批交易区日。
最终抓取时间晚于截点时保守弃用，无法还原被覆盖的早期发布版本。
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from app.grid.price_forecast import CST, _causal_diurnal_anchor, _price_interval, build_tomorrow_storage_plan, pack_hourly_schedule
from app.grid.forecast import SPOT_AREA_TO_NODES
from app.price.arbitrage import _resample_day_to_96, _unit_params
from app.vpp.optimize import solve


def load_prices(folder: Path):
    series = defaultdict(dict)
    names = {}
    dropped = Counter()
    dates = set()
    for path in sorted(folder.glob("????-??-??.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        day = data["date"]
        if path.stem != day or day in dates or datetime.fromisoformat(day).date().isoformat() != day:
            raise ValueError(f"文件日期错位或重复 {path.name}")
        dates.add(day)
        seen = set()
        for area in data["provinces"]:
            code = area["area_code"]
            if code in seen:
                raise ValueError(f"同日交易区重复 {code} {day}")
            seen.add(code)
            names[code] = SPOT_AREA_TO_NODES[code][0] if code in SPOT_AREA_TO_NODES else area["name"]
            fetched = datetime.fromisoformat(area["fetched_at"])
            if fetched.tzinfo is None:
                raise ValueError(f"抓取时间缺少时区 {code} {day}")
            rows = [
                {"slot_end": slot["end"], "day_ahead": slot["day_ahead"], "real_time": None, "fetched_at": ""}
                for slot in area["slots"]
            ]
            da, _, _ = _resample_day_to_96(rows)
            if len(da) != 96 or any(v is None or not np.isfinite(v) for v in da):
                dropped[code] += 1
                continue
            arr = np.asarray(da, dtype=float)
            series[code][day] = (fetched, arr, arr.reshape(24, 4).mean(axis=1))
    if not dates:
        raise ValueError("目录中没有按日期命名的电价响应")
    return series, names, dropped, sorted(dates)


def replay_storage(p50, p10, p90, actual):
    """比较原有收益门槛与叠加压力情景约束后的选择，按真实刻钟价复算，观望计零。"""
    hourly = [{"p10": lo, "p50": mid, "p90": hi} for lo, mid, hi in zip(p10, p50, p90)]
    plans = build_tomorrow_storage_plan(hourly)
    cache = {}

    def settle(plan):
        if not plan:
            return None
        cycles = plan["max_cycles"]
        if cycles not in cache:
            params = _unit_params(2.0, 0.85, cycles, 50.0)
            params.update(power_mw=10.0, capacity_mwh=20.0)
            charge, discharge = pack_hourly_schedule(*solve(p50.repeat(4), params, adjust=False))
            if np.any(np.minimum(charge, discharge) > 1e-6):
                raise ValueError("出现同一刻钟充放冲突")
            cache[cycles] = float(np.dot(actual, np.subtract(discharge, charge)) - 50 * sum(discharge))
        return cache[cycles]

    return settle(plans.get(plans["recommended_mode"])), settle(plans.get(plans["stress_mode"]))


def paired_blocks(errors, realized, block=7, draws=2000):
    """整日带入所有交易区，连续七天成块重抽，避免把相邻小时当作独立样本。"""
    if not errors:
        return None
    dates = sorted({row[0] for row in errors})
    first = datetime.fromisoformat(dates[0])
    span = (datetime.fromisoformat(dates[-1]) - first).days + 1
    if len(dates) < 2 * block:
        return None
    index = {d: (datetime.fromisoformat(d) - first).days for d in dates}
    # 按日存分子和分母，重抽后再按交易区日加权。一个块内保留原有缺口。
    methods = list(errors[0][2])
    totals = np.zeros((span, 1 + len(methods) + 6))
    for d, _, diffs in errors:
        row = totals[index[d]]
        row[0] += 1
        for j, method in enumerate(methods, 1):
            row[j] += np.abs(diffs[method]).mean()
    for d, _, base, stress in realized:
        for j, value in enumerate((base, stress)):
            if value is not None:
                totals[index[d], -6 + 3 * j] += 1
                totals[index[d], -5 + 3 * j] += int(value < -0.01)
                totals[index[d], -4 + 3 * j] += value
    rng = np.random.default_rng(20261227)
    starts = rng.integers(0, span - block + 1, (draws, (span + block - 1) // block))
    samples = (starts[:, :, None] + np.arange(block)).reshape(draws, -1)[:, :span]
    resampled = totals[samples].sum(axis=1)
    resampled = resampled[resampled[:, 0] > 0]

    def bounds(values):
        if not len(values):
            return None
        return np.round(np.quantile(values, [0.025, 0.975]), 2).tolist()

    current = resampled[:, 1 + methods.index("现行分时基准")]
    out = {
        "连续天数": block, "重抽次数": draws,
        "现行分时基准减对照MAE": {
            m: bounds((current - resampled[:, i]) / resampled[:, 0])
            for i, m in enumerate(methods, 1) if m != "现行分时基准"
        },
    }
    if realized:
        r = resampled[(resampled[:, -6] > 0) & (resampled[:, -3] > 0)]
        out["压力筛选减原规则负值比例百分点"] = bounds(100 * (r[:, -2] / r[:, -3] - r[:, -5] / r[:, -6]))
        out["压力筛选减原规则平均复算净值"] = bounds((resampled[:, -1] - resampled[:, -4]) / resampled[:, 0])
    return out


def evaluate(folder: Path, storage: bool = False):
    series, names, dropped, dates = load_prices(folder)
    errors, realized, intervals, events = [], [], [], []
    for code, by_day in sorted(series.items()):
        residuals = {}
        for day, (_, actual_96, actual) in sorted(by_day.items()):
            cutoff = datetime.fromisoformat(day).replace(tzinfo=CST) - timedelta(hours=16)
            history = {d: curve for d, (ts, _, curve) in by_day.items() if d < day and ts <= cutoff}
            past = sorted(history)
            if len(past) < 2:
                continue
            anchor, _, sigma, floor, cap = _causal_diurnal_anchor(day, past, history)
            residuals[day] = actual - anchor
            if len(past) < 7:
                continue
            earlier = [residuals[d] for d in past[-21:] if d in residuals]
            p10, p90 = _price_interval(anchor, earlier, sigma, floor, cap, np.zeros(24))
            intervals.append((day, code, np.mean((actual >= p10) & (actual <= p90))))
            # 复核页面深谷、高价和负价阈值，另测千元尖峰。区间触及阈值和中枢判断分别统计。
            for tag, observed, estimates in (
                ("负价", actual < 0, {"P50": anchor < 0, "P10": p10 < 0}),
                ("低于150元", actual < 150, {"P50": anchor < 150, "P10": p10 < 150}),
                ("不低于500元", actual >= 500, {"P50": anchor >= 500, "P90": p90 >= 500}),
                ("不低于1000元", actual >= 1000, {"P50": anchor >= 1000, "P90": p90 >= 1000}),
            ):
                for quantile, alarm in estimates.items():
                    events.append((day, code, tag + quantile, int(observed.sum()), int(alarm.sum()),
                                   int((observed & alarm).sum())))
            median = np.median([history[d] for d in past[-7:]], axis=0)
            estimates = {
                "最近完整日": history[past[-1]],
                "近七个完整日分时中位数": median,
                "现行分时基准": anchor,
                "等权组合试验": (anchor + median) / 2,
            }
            errors.append((day, code, {k: p - actual for k, p in estimates.items()}))
            if storage:
                realized.append((day, code, *replay_storage(anchor, p10, p90, actual_96)))

    def summary(start: str, area: str | None = None):
        def included(row):
            return row[0] >= start and (area is None or row[1] == area)

        matched = [r for r in errors if included(r)]
        if not matched:
            return {"交易区日": 0}
        result = {
            "起止": [min(r[0] for r in matched), max(r[0] for r in matched)],
            "交易日": len({r[0] for r in matched}), "交易区": len({r[1] for r in matched}),
            "交易区日": len(matched), "逐时点": len(matched) * 24,
        }
        for method in matched[0][2]:
            diff = np.stack([r[2][method] for r in matched])
            result[method] = {
                "逐时MAE": round(float(np.mean(np.abs(diff))), 2),
                "逐时RMSE": round(float(np.sqrt(np.mean(diff ** 2))), 2),
                "交易区日MAE中位数": round(float(np.median(np.abs(diff).mean(axis=1))), 2),
                "逐时偏差": round(float(np.mean(diff)), 2),
            }
        result["分时基准区间覆盖率%"] = round(100 * float(np.mean([r[2] for r in intervals if included(r)])), 2)
        counts = defaultdict(Counter)
        for row in events:
            if included(row):
                counts[row[2]].update({"实价小时": row[3], "提示小时": row[4], "命中小时": row[5]})
        result["极端小时"] = {}
        for key, obs in counts.items():
            actual, alarm, hit = obs["实价小时"], obs["提示小时"], obs["命中小时"]
            result["极端小时"][key] = {
                **obs, "漏报小时": actual - hit, "误报小时": alarm - hit,
                "查准率%": round(100 * hit / alarm, 1) if alarm else None,
                "召回率%": round(100 * hit / actual, 1) if actual else None,
            }
        if storage:
            for idx, label in enumerate(["仅收益门槛", "叠加压力情景大于零"], 2):
                trades = [r[idx] for r in realized if included(r) and r[idx] is not None]
                losses = [v for v in trades if v < -0.01]
                result[label] = {
                    "动作日": len(trades), "观望日": len(matched) - len(trades),
                    "按实价复算为负的动作日": len(losses),
                    "按实价复算为负的比例%": round(100 * len(losses) / len(trades), 1) if trades else None,
                    "全部交易区日平均复算净值": round(sum(trades) / len(matched), 2),
                    "全部交易区日平均负值绝对额": round(-sum(losses) / len(matched), 2),
                }
        return result

    return {
        "原始日期": [dates[0], dates[-1]], "日期数": len(dates), "交易区总数": len(names),
        "完整日前曲线": sum(map(len, series.values())), "无完整日前曲线": sum(dropped.values()),
        "按区统计完整日": {names[c]: len(series.get(c, {})) for c in sorted(names)},
        "逐日回放": summary(dates[0]), "末十四个日期": summary(dates[-min(14, len(dates))]),
        "按连续日期重抽的差值范围95%": paired_blocks(errors, realized),
        "分交易区回放": {names[c]: summary(dates[0], c) for c in sorted(names)},
    }


def write_area_csv(report, dest: Path):
    """逐区导出。未覆盖的交易区、没有完整日的交易区和没有动作的策略分别处理。"""
    rows = []
    for code, (name, _) in SPOT_AREA_TO_NODES.items():
        rec = report["分交易区回放"].get(name, {})
        days = report["按区统计完整日"].get(name)
        status = ("未返回记录" if days is None else "无完整日前曲线" if not days else
                  "历史不足" if not rec.get("交易区日") else "可回放")
        lo, hi = rec.get("起止", (None, None))
        row = {
            "交易区": name, "交易区代码": code, "状态": status, "完整日前曲线数": days,
            "首日": lo, "末日": hi, "回放交易区日": rec.get("交易区日"), "逐时样本量": rec.get("逐时点"),
        }
        for method in ("现行分时基准", "最近完整日", "近七个完整日分时中位数", "等权组合试验"):
            for metric in ("逐时MAE", "逐时RMSE", "逐时偏差"):
                row[f"{method}{metric}（元/MWh）"] = rec.get(method, {}).get(metric)
        row["分时基准区间覆盖率（%）"] = rec.get("分时基准区间覆盖率%")
        for key in report["逐日回放"].get("极端小时", {}):
            for count in ("实价小时", "提示小时", "命中小时"):
                row[f"{key}·{count}"] = rec.get("极端小时", {}).get(key, {}).get(count)
        for strategy in ("仅收益门槛", "叠加压力情景大于零"):
            if strategy not in report["逐日回放"]:
                continue
            for key in report["逐日回放"][strategy]:
                unit = "（元）" if "平均" in key else ""
                row[f"{strategy}·{key}{unit}"] = rec.get(strategy, {}).get(key)
        rows.append(row)
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="电价日响应所在目录")
    parser.add_argument("--storage", action="store_true", help="同期复算历史分时基准驱动的储能规则")
    parser.add_argument("--csv", type=Path, help="按调度交易区目录导出中文明细")
    args = parser.parse_args()
    report = evaluate(args.folder, args.storage)
    if args.csv:
        write_area_csv(report, args.csv)
    print(json.dumps(report, ensure_ascii=False, indent=2))
