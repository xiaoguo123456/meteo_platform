"""全国 38 节点调度预报 D+1 自动归档、实盘现货电价每日复盘与四模式打榜引擎（Phase D+）。

核心防泄露机制：
1. 每次 72h 实时联合调度生成后，自动按 29 个现货省沉淀次日（D+1）及后日（D+2）的 24h 预报快照（含 IFS / GFS / AIFS / GRAPES 四套 NWP 模式）；
2. 一旦进入目标交易日（target_date <= 当日北京时间），严禁覆盖已入库的 D+1 事前前瞻快照（lead_hours > 0），确保真前瞻精度绝不被事后信息污染；
3. 当日/次日实盘日前现货电价落盘至 `price.sqlite` 后，自动计算每省每日：
   - 净负荷相关性 r(NetLoad, DA) vs 纯风光相关性 r(RE, DA)；
   - 深谷低价（<150 元/MWh 或当日底部 20%）ROC-AUC 与晚峰高价（当日顶部 20%）ROC-AUC；
   - 晚峰相位误差（预测净负荷晚峰小时 vs 实盘电价晚峰小时）；
   - 储能套利实盘捕获率（按模型预测净负荷选最佳 2h 充 / 2h 放，按次日实盘出清电价结算 / 完美先知最大套利价差）；
4. 输出四模式打榜、逐日滚动精度趋势、29 省稳定性评分卡与模型漂移预警。
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..config import get_settings
from ..price import store as price_store
from .dispatch import compute_price_stress_index

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

_MODELS_ORDER: tuple[str, ...] = ("ifs", "gfs", "aifs", "grapes")
_INITIALIZED_PATHS: set[Path] = set()


def _db_path(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_settings().data_dir
    return base / "grid_verification.sqlite"


@contextmanager
def _db(data_dir: Path | None = None):
    path = _db_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize(data_dir: Path | None = None) -> None:
    target = _db_path(data_dir).resolve()
    if target in _INITIALIZED_PATHS and target.exists():
        return
    with _db(data_dir) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS d1_snapshots (
              target_date TEXT NOT NULL,
              model TEXT NOT NULL,
              area_code TEXT NOT NULL,
              area_name TEXT NOT NULL,
              region TEXT NOT NULL,
              issued_at TEXT NOT NULL,
              engine_version TEXT NOT NULL,
              lead_hours INTEGER NOT NULL,
              hours_json TEXT NOT NULL,
              PRIMARY KEY (target_date, model, area_code)
            );
            CREATE INDEX IF NOT EXISTS idx_d1_snap_date ON d1_snapshots(target_date);

            CREATE TABLE IF NOT EXISTS d1_daily_scores (
              target_date TEXT NOT NULL,
              model TEXT NOT NULL,
              area_code TEXT NOT NULL,
              area_name TEXT NOT NULL,
              region TEXT NOT NULL,
              lead_hours INTEGER NOT NULL,
              valid_hours INTEGER NOT NULL,
              r_net_load REAL,
              r_re REAL,
              net_load_beats_re INTEGER,
              valley_auc REAL,
              peak_auc REAL,
              peak_hour_pred INTEGER,
              peak_hour_actual INTEGER,
              peak_hour_err INTEGER,
              arb_capture_pct REAL,
              oracle_spread REAL,
              mean_da_price REAL,
              curtail_gwh REAL,
              scored_at TEXT NOT NULL,
              PRIMARY KEY (target_date, model, area_code)
            );
            CREATE INDEX IF NOT EXISTS idx_d1_score_date ON d1_daily_scores(target_date);
            CREATE INDEX IF NOT EXISTS idx_d1_score_model ON d1_daily_scores(model, target_date);
            """
        )
    _INITIALIZED_PATHS.add(target)


def _pearson_safe(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 12:
        return None
    sx = float(np.std(x))
    sy = float(np.std(y))
    if sx < 1e-8 or sy < 1e-8:
        return None
    r = float(np.corrcoef(x, y)[0, 1])
    return round(r, 4) if math.isfinite(r) else None


def _roc_auc_safe(y_true: np.ndarray, scores: np.ndarray) -> float | None:
    pos = scores[y_true == 1]
    neg = scores[y_true == 0]
    if len(pos) < 2 or len(neg) < 2:
        return None
    diff = pos[:, None] - neg[None, :]
    auc = float(np.mean((diff > 0) + 0.5 * (diff == 0)))
    return round(auc, 4) if math.isfinite(auc) else None


def _arb_capture_ratio(net_load: np.ndarray, prices: np.ndarray, k: int = 2) -> tuple[float | None, float]:
    """按模型预测的净负荷最低 k 小时充电、最高 k 小时放电，在次日实盘电价上结算，计算相对完美先知的价差捕获率(%)。"""
    if len(prices) < 18 or len(prices) != len(net_load):
        return None, 0.0
    order_p = np.argsort(prices)
    oracle_spread = float(np.mean(prices[order_p[-k:]]) - np.mean(prices[order_p[:k]]))
    if oracle_spread < 30.0:
        return None, round(oracle_spread, 2)
    order_nl = np.argsort(net_load)
    chg_idx = order_nl[:k]
    dis_idx = order_nl[-k:]
    realized_spread = float(np.mean(prices[dis_idx]) - np.mean(prices[chg_idx]))
    ratio = max(-100.0, min(100.0, (realized_spread / oracle_spread) * 100.0))
    return round(ratio, 2), round(oracle_spread, 2)


def archive_dispatch_payload(payload: dict[str, Any], *, data_dir: Path | None = None) -> int:
    """将一次实时调度结果按 29 省现货区归档至 `d1_snapshots`。

    规则：
    - 仅归档完整覆盖 >= 20 小时的自然日；
    - 未来日期（target_date > 当日）作为真 D+1/D+2 前瞻快照持续更新至开盘前；
    - 当日或历史日期若已存在 lead_hours > 0 的事前前瞻快照，则绝不覆盖，防止事后信息污染。
    """
    initialize(data_dir)
    spot_signals = payload.get("spot_signals") or {}
    if not isinstance(spot_signals, dict) or not spot_signals:
        return 0
    model = str(payload.get("model") or "ifs").lower()
    if model not in _MODELS_ORDER:
        return 0
    issued_at = str(payload.get("generated_at") or datetime.now(CST).isoformat(timespec="seconds"))
    engine_version = str(payload.get("engine_version") or "phase_d_v3")
    now_cst = datetime.now(CST)
    today_str = now_cst.date().isoformat()

    written = 0
    with _db(data_dir) as c:
        for area_code, sig in spot_signals.items():
            by_date = sig.get("by_date") or {}
            if not isinstance(by_date, dict):
                continue
            area_name = str(sig.get("name") or area_code)
            region = str(sig.get("region") or "")
            for target_date, rows in by_date.items():
                if not isinstance(rows, list) or len(rows) < 20:
                    continue
                try:
                    t_dt = datetime.fromisoformat(f"{target_date}T00:00:00+08:00")
                except ValueError:
                    continue
                lead_h = max(0, int(round((t_dt - now_cst).total_seconds() / 3600.0)))
                existing = c.execute(
                    "SELECT lead_hours FROM d1_snapshots WHERE target_date=? AND model=? AND area_code=?",
                    (target_date, model, area_code),
                ).fetchone()
                # 防泄露锁：已进入交易日且存在事前前瞻快照时，绝不覆盖
                if existing is not None and target_date <= today_str and int(existing["lead_hours"]) > 0:
                    continue
                if existing is not None and target_date <= today_str and lead_h == 0:
                    # 已有当日快照也不必重复覆盖
                    continue
                compact_rows = [
                    {
                        "hour": int(r.get("hour", 0)),
                        "load_gw": round(float(r.get("load_gw") or 0.0), 3),
                        "net_load_gw": round(float(r.get("net_load_gw") or 0.0), 3),
                        "re_avail_gw": round(float(r.get("re_avail_gw") or 0.0), 3),
                        "re_actual_gw": round(float(r.get("re_actual_gw") or 0.0), 3),
                        "re_curtail_gw": round(float(r.get("re_curtail_gw") or 0.0), 3),
                        **(
                            {"price_stress": round(float(r["price_stress"]), 4)}
                            if r.get("price_stress") is not None
                            else {}
                        ),
                    }
                    for r in rows
                ]
                c.execute(
                    """INSERT INTO d1_snapshots
                       (target_date, model, area_code, area_name, region, issued_at, engine_version, lead_hours, hours_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(target_date, model, area_code) DO UPDATE SET
                         area_name=excluded.area_name,
                         region=excluded.region,
                         issued_at=excluded.issued_at,
                         engine_version=excluded.engine_version,
                         lead_hours=excluded.lead_hours,
                         hours_json=excluded.hours_json""",
                    (
                        target_date,
                        model,
                        area_code,
                        area_name,
                        region,
                        issued_at,
                        engine_version,
                        lead_h,
                        json.dumps(compact_rows, separators=(",", ":")),
                    ),
                )
                written += 1
    return written


def _load_hourly_da_prices(trade_date: str) -> dict[str, dict[int, float]]:
    """从 `price.sqlite` 读取指定交易日全部省份的逐小时日前出清均价。"""
    price_store.initialize()
    out_raw: dict[str, dict[int, list[float]]] = {}
    try:
        with price_store.db() as pc:
            rows = pc.execute(
                "SELECT area_code, slot_end, day_ahead FROM clear_price_curve WHERE trade_date=? AND day_ahead IS NOT NULL ORDER BY area_code, slot_end",
                (trade_date,),
            ).fetchall()
    except sqlite3.Error as exc:
        log.warning("verification failed to read price.sqlite for %s: %s", trade_date, exc)
        return {}

    prev_end: dict[str, int] = {}
    for r in rows:
        code = str(r["area_code"])
        end_m = int(r["slot_end"])
        start_m = prev_end.get(code, 0)
        if end_m <= start_m:
            start_m = max(0, end_m - 15)
        prev_end[code] = end_m
        hr = min(23, max(0, start_m // 60))
        out_raw.setdefault(code, {}).setdefault(hr, []).append(float(r["day_ahead"]))

    return {
        code: {hr: sum(vals) / len(vals) for hr, vals in hmap.items()}
        for code, hmap in out_raw.items()
    }


def evaluate_pending_dates(max_days: int = 45, *, data_dir: Path | None = None) -> int:
    """将已归档的 D+1/当日预报快照与 `price.sqlite` 中已出清的实盘日前电价逐省逐日自动打分。"""
    initialize(data_dir)
    scored_now = datetime.now(CST).isoformat(timespec="seconds")
    cutoff = (datetime.now(CST).date() - timedelta(days=max_days)).isoformat()

    with _db(data_dir) as c:
        snap_dates = [
            str(r[0])
            for r in c.execute(
                "SELECT DISTINCT target_date FROM d1_snapshots WHERE target_date >= ? ORDER BY target_date ASC",
                (cutoff,),
            ).fetchall()
        ]

    total_scored = 0
    for trade_date in snap_dates:
        da_map = _load_hourly_da_prices(trade_date)
        if not da_map:
            continue
        with _db(data_dir) as c:
            snaps = c.execute(
                "SELECT * FROM d1_snapshots WHERE target_date=?",
                (trade_date,),
            ).fetchall()
            for snap in snaps:
                area_code = str(snap["area_code"])
                hr_prices = da_map.get(area_code)
                if not hr_prices or len(hr_prices) < 18:
                    continue
                try:
                    pred_rows = json.loads(snap["hours_json"])
                except ValueError:
                    continue
                pred_by_hr = {int(r["hour"]): r for r in pred_rows if "hour" in r}
                common_hrs = sorted(set(pred_by_hr.keys()) & set(hr_prices.keys()))
                if len(common_hrs) < 18:
                    continue

                p_arr = np.array([hr_prices[h] for h in common_hrs], dtype=float)
                l_arr = np.array([float(pred_by_hr[h]["load_gw"]) for h in common_hrs], dtype=float)
                nl_arr = np.array([float(pred_by_hr[h]["net_load_gw"]) for h in common_hrs], dtype=float)
                re_arr = np.array([float(pred_by_hr[h]["re_avail_gw"]) for h in common_hrs], dtype=float)
                cu_arr = np.array([float(pred_by_hr[h]["re_curtail_gw"]) for h in common_hrs], dtype=float)

                # Phase E 纯物理出清压力指数（融合净负荷 + 日落爬坡稀缺 + 常规裕度凸性 - 弃电压价；旧快照自动等价推导）
                if all(pred_by_hr[h].get("price_stress") is not None for h in common_hrs):
                    ps_arr = np.array([float(pred_by_hr[h]["price_stress"]) for h in common_hrs], dtype=float)
                else:
                    ps_arr = compute_price_stress_index(l_arr, nl_arr, cu_arr)

                r_nl = _pearson_safe(ps_arr, p_arr)
                r_re = _pearson_safe(re_arr, p_arr)
                beats = None
                if r_nl is not None and r_re is not None:
                    beats = 1 if r_nl > abs(r_re) else 0

                # 深谷预警 ROC-AUC：优先按 <150 元/MWh 绝对门槛，若当日无 <150 则回退当日底部 20%
                valley_score = (cu_arr / np.maximum(l_arr, 0.1)) * 3.0 - (nl_arr / np.maximum(l_arr, 0.1))
                y_val = (p_arr < 150.0).astype(int)
                if int(np.sum(y_val)) < 2:
                    p20 = float(np.percentile(p_arr, 20))
                    y_val = (p_arr <= p20).astype(int)
                valley_auc = _roc_auc_safe(y_val, valley_score)

                # 晚峰/高价尖峰 ROC-AUC（当日顶部 20%）
                p80 = float(np.percentile(p_arr, 80))
                y_pk = (p_arr >= p80).astype(int)
                peak_auc = _roc_auc_safe(y_pk, ps_arr)

                # 晚峰相位对齐误差 (15:00..23:00)
                eve_mask = [i for i, h in enumerate(common_hrs) if 15 <= h <= 23]
                pk_pred = pk_act = pk_err = None
                if len(eve_mask) >= 5 and float(np.std(p_arr[eve_mask])) > 1.0:
                    pk_pred = common_hrs[eve_mask[int(np.argmax(ps_arr[eve_mask]))]]
                    pk_act = common_hrs[eve_mask[int(np.argmax(p_arr[eve_mask]))]]
                    pk_err = abs(pk_pred - pk_act)

                arb_cap, oracle_sp = _arb_capture_ratio(ps_arr, p_arr, k=2)

                c.execute(
                    """INSERT INTO d1_daily_scores (
                         target_date, model, area_code, area_name, region, lead_hours, valid_hours,
                         r_net_load, r_re, net_load_beats_re, valley_auc, peak_auc,
                         peak_hour_pred, peak_hour_actual, peak_hour_err,
                         arb_capture_pct, oracle_spread, mean_da_price, curtail_gwh, scored_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(target_date, model, area_code) DO UPDATE SET
                         lead_hours=excluded.lead_hours,
                         valid_hours=excluded.valid_hours,
                         r_net_load=excluded.r_net_load,
                         r_re=excluded.r_re,
                         net_load_beats_re=excluded.net_load_beats_re,
                         valley_auc=excluded.valley_auc,
                         peak_auc=excluded.peak_auc,
                         peak_hour_pred=excluded.peak_hour_pred,
                         peak_hour_actual=excluded.peak_hour_actual,
                         peak_hour_err=excluded.peak_hour_err,
                         arb_capture_pct=excluded.arb_capture_pct,
                         oracle_spread=excluded.oracle_spread,
                         mean_da_price=excluded.mean_da_price,
                         curtail_gwh=excluded.curtail_gwh,
                         scored_at=excluded.scored_at""",
                    (
                        trade_date,
                        str(snap["model"]),
                        area_code,
                        str(snap["area_name"]),
                        str(snap["region"]),
                        int(snap["lead_hours"]),
                        len(common_hrs),
                        r_nl,
                        r_re,
                        beats,
                        valley_auc,
                        peak_auc,
                        pk_pred,
                        pk_act,
                        pk_err,
                        arb_cap,
                        oracle_sp,
                        round(float(np.mean(p_arr)), 2),
                        round(float(np.sum(cu_arr)), 2),
                        scored_now,
                    ),
                )
                total_scored += 1
    return total_scored


def _median_or_none(vals: list[float], ndigits: int = 3) -> float | None:
    clean = [v for v in vals if v is not None and math.isfinite(v)]
    if not clean:
        return None
    return round(float(np.median(clean)), ndigits)


def _mean_or_none(vals: list[float], ndigits: int = 3) -> float | None:
    clean = [v for v in vals if v is not None and math.isfinite(v)]
    if not clean:
        return None
    return round(float(np.mean(clean)), ndigits)


def get_verification_dashboard(days: int = 30, model: str = "all", *, data_dir: Path | None = None) -> dict[str, Any]:
    """返回 D+1 自动复盘全景看板数据：总体评分卡、四模式打榜、逐日趋势、29 省稳定性表与漂移预警。"""
    initialize(data_dir)
    # 每次查询前尝试毫秒级补齐最新已出清日期的评分
    evaluate_pending_dates(max_days=max(days, 30), data_dir=data_dir)

    days = max(7, min(int(days), 180))
    cutoff = (datetime.now(CST).date() - timedelta(days=days)).isoformat()
    today_str = datetime.now(CST).date().isoformat()
    model_norm = model.lower().strip()
    if model_norm not in ("all", *_MODELS_ORDER):
        model_norm = "all"

    with _db(data_dir) as c:
        all_rows = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM d1_daily_scores WHERE target_date >= ? ORDER BY target_date ASC, area_code ASC",
                (cutoff,),
            ).fetchall()
        ]
        upcoming_rows = [
            dict(r)
            for r in c.execute(
                """SELECT target_date, model, count(*) AS area_count, max(lead_hours) AS lead_hours, max(issued_at) AS issued_at
                   FROM d1_snapshots
                   WHERE target_date >= ?
                   GROUP BY target_date, model
                   ORDER BY target_date ASC, model ASC""",
                (today_str,),
            ).fetchall()
        ]

    # 1. 四模式横向打榜（始终基于全量 4 模式计算，方便直接对比）
    model_leaderboard: list[dict[str, Any]] = []
    for m in _MODELS_ORDER:
        m_rows = [r for r in all_rows if r["model"] == m]
        if not m_rows:
            model_leaderboard.append(
                {
                    "model": m,
                    "dates": 0,
                    "samples": 0,
                    "prospective_samples": 0,
                    "r_net_load_median": None,
                    "valley_auc_median": None,
                    "peak_auc_median": None,
                    "arb_capture_median": None,
                    "peak_hour_mae": None,
                    "beats_re_pct": None,
                }
            )
            continue
        beats_vals = [r["net_load_beats_re"] for r in m_rows if r["net_load_beats_re"] is not None]
        model_leaderboard.append(
            {
                "model": m,
                "dates": len({r["target_date"] for r in m_rows}),
                "samples": len(m_rows),
                "prospective_samples": sum(1 for r in m_rows if int(r["lead_hours"]) > 0),
                "r_net_load_median": _median_or_none([r["r_net_load"] for r in m_rows], 3),
                "valley_auc_median": _median_or_none([r["valley_auc"] for r in m_rows], 3),
                "peak_auc_median": _median_or_none([r["peak_auc"] for r in m_rows], 3),
                "arb_capture_median": _median_or_none([r["arb_capture_pct"] for r in m_rows], 1),
                "peak_hour_mae": _mean_or_none([r["peak_hour_err"] for r in m_rows], 2),
                "beats_re_pct": round(sum(beats_vals) / len(beats_vals) * 100.0, 1) if beats_vals else None,
            }
        )
    model_leaderboard.sort(
        key=lambda x: (
            x["samples"] == 0,
            -(x["arb_capture_median"] or -999.0),
            -(x["r_net_load_median"] or -999.0),
        )
    )

    # 2. 筛选当前聚焦模型（all 默认优先展示 ifs 汇总，若无 ifs 则合并全部）
    if model_norm != "all":
        focus_rows = [r for r in all_rows if r["model"] == model_norm]
    else:
        ifs_rows = [r for r in all_rows if r["model"] == "ifs"]
        focus_rows = ifs_rows if ifs_rows else all_rows

    # 3. 逐日精度趋势
    by_date: dict[str, list[dict[str, Any]]] = {}
    for r in focus_rows:
        by_date.setdefault(r["target_date"], []).append(r)

    daily_trend: list[dict[str, Any]] = []
    for d_str in sorted(by_date.keys()):
        d_rows = by_date[d_str]
        beats = [r["net_load_beats_re"] for r in d_rows if r["net_load_beats_re"] is not None]
        daily_trend.append(
            {
                "date": d_str,
                "provinces": len({r["area_code"] for r in d_rows}),
                "prospective": any(int(r["lead_hours"]) > 0 for r in d_rows),
                "lead_hours": max(int(r["lead_hours"]) for r in d_rows),
                "r_net_load_median": _median_or_none([r["r_net_load"] for r in d_rows], 3),
                "valley_auc_median": _median_or_none([r["valley_auc"] for r in d_rows], 3),
                "peak_auc_median": _median_or_none([r["peak_auc"] for r in d_rows], 3),
                "arb_capture_median": _median_or_none([r["arb_capture_pct"] for r in d_rows], 1),
                "beats_re_pct": round(sum(beats) / len(beats) * 100.0, 1) if beats else None,
            }
        )

    # 4. 29 省滚动评分卡与漂移预警
    by_area: dict[str, list[dict[str, Any]]] = {}
    for r in focus_rows:
        by_area.setdefault(r["area_code"], []).append(r)

    provinces_out: list[dict[str, Any]] = []
    drift_alerts: list[dict[str, Any]] = []
    for code, a_rows in by_area.items():
        r_nl_med = _median_or_none([r["r_net_load"] for r in a_rows], 3)
        r_re_med = _median_or_none([r["r_re"] for r in a_rows], 3)
        val_auc = _median_or_none([r["valley_auc"] for r in a_rows], 3)
        pk_auc = _median_or_none([r["peak_auc"] for r in a_rows], 3)
        arb_med = _median_or_none([r["arb_capture_pct"] for r in a_rows], 1)
        pk_mae = _mean_or_none([r["peak_hour_err"] for r in a_rows], 2)
        sp_med = _median_or_none([r["oracle_spread"] for r in a_rows], 1)
        beats = [r["net_load_beats_re"] for r in a_rows if r["net_load_beats_re"] is not None]
        # 仅在市场价差充裕 (>= 50 元/MWh) 的省份做漂移预警，避免重庆等窄幅限价省误报
        status = "healthy"
        if (sp_med or 0.0) >= 50.0:
            if (r_nl_med is not None and r_nl_med < 0.35) or (arb_med is not None and arb_med < 45.0):
                status = "drift"
            elif (r_nl_med is not None and r_nl_med < 0.50) or (arb_med is not None and arb_med < 60.0):
                status = "watch"
        entry = {
            "area_code": code,
            "name": a_rows[-1]["area_name"],
            "region": a_rows[-1]["region"],
            "days": len({r["target_date"] for r in a_rows}),
            "r_net_load": r_nl_med,
            "r_re": r_re_med,
            "valley_auc": val_auc,
            "peak_auc": pk_auc,
            "arb_capture_pct": arb_med,
            "peak_hour_mae": pk_mae,
            "oracle_spread": sp_med,
            "beats_re_pct": round(sum(beats) / len(beats) * 100.0, 1) if beats else None,
            "status": status,
        }
        provinces_out.append(entry)
        if status == "drift":
            drift_alerts.append(
                {
                    "area_code": code,
                    "name": entry["name"],
                    "region": entry["region"],
                    "r_net_load": r_nl_med,
                    "arb_capture_pct": arb_med,
                    "reason": f"{entry['name']} 近 {entry['days']} 日实盘相关性 {r_nl_med} / 储能套利捕获 {arb_med}%，建议排查市场规则或装机变动",
                }
            )
    provinces_out.sort(key=lambda x: (-(x["arb_capture_pct"] or -999.0), -(x["r_net_load"] or -999.0)))

    beats_all = [r["net_load_beats_re"] for r in focus_rows if r["net_load_beats_re"] is not None]
    summary = {
        "window_days": days,
        "focus_model": "ifs" if (model_norm == "all" and any(r["model"] == "ifs" for r in all_rows)) else model_norm,
        "evaluated_dates": len(by_date),
        "prospective_dates": len({r["target_date"] for r in focus_rows if int(r["lead_hours"]) > 0}),
        "evaluated_samples": len(focus_rows),
        "province_count": len(by_area),
        "r_net_load_median": _median_or_none([r["r_net_load"] for r in focus_rows], 3),
        "valley_auc_median": _median_or_none([r["valley_auc"] for r in focus_rows], 3),
        "peak_auc_median": _median_or_none([r["peak_auc"] for r in focus_rows], 3),
        "arb_capture_median": _median_or_none([r["arb_capture_pct"] for r in focus_rows], 1),
        "peak_hour_mae": _mean_or_none([r["peak_hour_err"] for r in focus_rows], 2),
        "beats_re_pct": round(sum(beats_all) / len(beats_all) * 100.0, 1) if beats_all else None,
        "drift_count": len(drift_alerts),
    }

    return {
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "summary": summary,
        "model_leaderboard": model_leaderboard,
        "daily_trend": daily_trend,
        "provinces": provinces_out,
        "drift_alerts": drift_alerts,
        "archived_upcoming": upcoming_rows,
    }
