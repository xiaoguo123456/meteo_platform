"""P0-2：08:00 盘前交易晨报 LLM 策略综述 + 异常现货电价日 Tavily & LLM 自动归因引擎。

设计铁律：
1. 全部由后台 Worker 定时生成并持久化至 `briefing_webhooks.sqlite`（自动纳入 R2 异地热备），
   前台 HTTP 请求仅做毫秒级只读缓存查询，绝不在用户看盘时阻塞调外部 LLM/Tavily；
2. 严格配额护栏：每日晨报仅 1 次 LLM + 至多 2 次 Tavily；异常电价归因每日全局上限 Top 5 省；
3. 严防幻觉：所有外部新闻链接强制校验必须命中本次 Tavily 返回白名单，未检出公开事件时诚实降级，绝不编造；
4. 无感降级：未配置 LLM/Tavily、超时或配额耗尽时静默跳过，零影响晨报推送与电价看盘主链路。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from . import briefing as grid_briefing

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

_DRIVER_LABELS: dict[str, str] = {
    "weather_re": "风光气象主导",
    "load_calendar": "负荷作息主导",
    "grid_policy": "电网/政策外生主导",
    "mixed": "多因子复合驱动",
    "unconfirmed": "待公开信息核验",
}
_VALID_TAGS = ("供需主线", "确定性机会", "风险预警", "电网动态")
_VALID_CONFIDENCE = ("high", "medium", "low")


def initialize(data_dir: Path | None = None) -> None:
    """在 briefing_webhooks.sqlite 中初始化 AI 晨报综述与异常电价归因表。"""
    grid_briefing.initialize(data_dir)
    with grid_briefing._db(data_dir) as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS briefing_ai_insights (
              target_date TEXT PRIMARY KEY,
              model_used TEXT NOT NULL DEFAULT '',
              summary_json TEXT NOT NULL,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS price_anomaly_attributions (
              area_code TEXT NOT NULL,
              trade_date TEXT NOT NULL,
              area_name TEXT NOT NULL DEFAULT '',
              trigger_tags_json TEXT NOT NULL DEFAULT '[]',
              severity_score REAL NOT NULL DEFAULT 0.0,
              attribution_json TEXT NOT NULL,
              model_used TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              PRIMARY KEY (area_code, trade_date)
            );
            CREATE INDEX IF NOT EXISTS idx_price_attr_date ON price_anomaly_attributions(trade_date DESC);
            """
        )


def get_briefing_ai_strategy(target_date: str, *, data_dir: Path | None = None) -> dict[str, Any] | None:
    """毫秒级只读读取指定目标日的已缓存 LLM 盘前策略综述。"""
    t_date = (target_date or "").strip()
    if not t_date:
        return None
    initialize(data_dir)
    with grid_briefing._db(data_dir) as c:
        row = c.execute(
            "SELECT target_date, model_used, summary_json, updated_at FROM briefing_ai_insights WHERE target_date = ?",
            (t_date,),
        ).fetchone()
    if not row:
        return None
    try:
        parsed = json.loads(row["summary_json"])
        if isinstance(parsed, dict):
            return {
                **parsed,
                "model_used": row["model_used"],
                "updated_at": row["updated_at"],
            }
    except (ValueError, TypeError):
        return None
    return None


def save_briefing_ai_strategy(
    target_date: str,
    strategy: dict[str, Any],
    *,
    model_used: str = "",
    data_dir: Path | None = None,
) -> None:
    initialize(data_dir)
    now_iso = datetime.now(CST).isoformat(timespec="seconds")
    payload_str = json.dumps(strategy, ensure_ascii=False, separators=(",", ":"))
    with grid_briefing._db(data_dir) as c:
        c.execute(
            """INSERT INTO briefing_ai_insights (target_date, model_used, summary_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(target_date) DO UPDATE SET
                 model_used = excluded.model_used,
                 summary_json = excluded.summary_json,
                 updated_at = excluded.updated_at""",
            (target_date, model_used[:64], payload_str, now_iso, now_iso),
        )


def get_price_attribution(
    area_code: str,
    trade_date: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """毫秒级只读读取单省单日已缓存的异常电价 AI 归因。"""
    ac = (area_code or "").strip()
    td = (trade_date or "").strip()
    if not ac or not td:
        return None
    initialize(data_dir)
    with grid_briefing._db(data_dir) as c:
        row = c.execute(
            """SELECT area_code, trade_date, area_name, trigger_tags_json, severity_score,
                      attribution_json, model_used, created_at
               FROM price_anomaly_attributions
               WHERE area_code = ? AND trade_date = ?""",
            (ac, td),
        ).fetchone()
    if not row:
        return None
    try:
        attr = json.loads(row["attribution_json"])
        tags = json.loads(row["trigger_tags_json"])
        if not isinstance(attr, dict):
            return None
        return {
            "area_code": row["area_code"],
            "trade_date": row["trade_date"],
            "area_name": row["area_name"],
            "trigger_tags": tags if isinstance(tags, list) else [],
            "severity_score": round(float(row["severity_score"] or 0.0), 1),
            **attr,
            "model_used": row["model_used"],
            "created_at": row["created_at"],
        }
    except (ValueError, TypeError):
        return None


def save_price_attribution(
    *,
    area_code: str,
    trade_date: str,
    area_name: str,
    trigger_tags: list[str],
    severity_score: float,
    attribution: dict[str, Any],
    model_used: str = "",
    data_dir: Path | None = None,
) -> None:
    initialize(data_dir)
    now_iso = datetime.now(CST).isoformat(timespec="seconds")
    with grid_briefing._db(data_dir) as c:
        c.execute(
            """INSERT INTO price_anomaly_attributions
               (area_code, trade_date, area_name, trigger_tags_json, severity_score,
                attribution_json, model_used, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(area_code, trade_date) DO UPDATE SET
                 area_name = excluded.area_name,
                 trigger_tags_json = excluded.trigger_tags_json,
                 severity_score = excluded.severity_score,
                 attribution_json = excluded.attribution_json,
                 model_used = excluded.model_used,
                 created_at = excluded.created_at""",
            (
                area_code,
                trade_date,
                area_name[:40],
                json.dumps(trigger_tags, ensure_ascii=False),
                float(severity_score),
                json.dumps(attribution, ensure_ascii=False, separators=(",", ":")),
                model_used[:64],
                now_iso,
            ),
        )


def list_recent_attributions(*, limit: int = 20, data_dir: Path | None = None) -> list[dict[str, Any]]:
    initialize(data_dir)
    cap = max(1, min(100, int(limit)))
    with grid_briefing._db(data_dir) as c:
        rows = c.execute(
            """SELECT area_code, trade_date, area_name, trigger_tags_json, severity_score,
                      attribution_json, model_used, created_at
               FROM price_anomaly_attributions
               ORDER BY trade_date DESC, severity_score DESC
               LIMIT ?""",
            (cap,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            attr = json.loads(row["attribution_json"])
            tags = json.loads(row["trigger_tags_json"])
            if isinstance(attr, dict):
                out.append(
                    {
                        "area_code": row["area_code"],
                        "trade_date": row["trade_date"],
                        "area_name": row["area_name"],
                        "trigger_tags": tags if isinstance(tags, list) else [],
                        "severity_score": round(float(row["severity_score"] or 0.0), 1),
                        **attr,
                        "model_used": row["model_used"],
                        "created_at": row["created_at"],
                    }
                )
        except (ValueError, TypeError):
            continue
    return out


# ── 1. 08:00 盘前晨报 LLM 交易策略综述 ────────────────────────────────────────────


_BRIEFING_STRATEGY_SYSTEM = """你是中国电力现货市场资深交易总监。请根据给定的明日定量盘前数据、生效气象灾害预警与隔夜公开电网情报，输出精炼、克制、可直接指导申报的盘前交易策略 JSON（严禁输出额外说明）。

输出严格合法 JSON：
{
  "headline": "不超过 80 字的一句话核心策略导语（直指供需主线与最关键的省域机会/风险）",
  "bullets": [
    {"tag": "供需主线 | 确定性机会 | 风险预警 | 电网动态", "text": "不超过 65 字的可执行研判，仅引用输入中存在的真实数字与省份"}
  ],
  "external_events": [
    {"title": "新闻标题", "url": "必须严格原样复制自输入的 web_news.url", "impact": "不超过 38 字对次日电价/消纳的影响"}
  ]
}

绝对铁律：
1. bullets 严格控制在 3 至 4 条，每条不超过 65 字，杜绝空泛套话与废话。
2. 严禁编造输入数据中不存在的电价数字、省份名或政策文号。
3. external_events 仅收录与「特高压/电网检修、核电/煤电大修、电力现货规则调整、迎峰保供/限电」高度相关的条目，url 必须与输入完全一致；若输入 web_news 中无高相关条目，必须返回空数组 []，绝不强行凑数。"""


async def _fetch_overnight_grid_news(target_date: str) -> list[dict[str, str]]:
    """通过 Tavily 密钥池抓取近 48h 电网检修、特高压限额、核电大修及保供动态（最多 2 次查询）。"""
    from ..stations import tavily_pool

    status = tavily_pool.get_tavily_pool_status()
    if not status.get("configured") or status.get("healthy_keys", 0) <= 0:
        return []

    ym = f"{target_date[:4]}年{int(target_date[5:7])}月" if len(target_date) >= 7 else ""
    queries = (
        f"中国 特高压 检修 OR 降功率 OR 核电 换料大修 电网 {ym}".strip(),
        f"中国 电力现货 市场规则 OR 限价 OR 迎峰负荷新高 OR 阻塞断面 {ym}".strip(),
    )
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for q in queries:
        try:
            hits = await tavily_pool.search_tavily(
                q,
                max_results=5,
                search_depth="basic",
                timeout=14.0,
            )
        except Exception as exc:
            log.debug("briefing Tavily query skipped: %s", exc)
            continue
        for h in hits:
            url = str(h.get("url") or "").strip()
            title = str(h.get("title") or "").strip()
            if not url or not title or url in seen:
                continue
            seen.add(url)
            items.append(
                {
                    "title": title[:120],
                    "url": url,
                    "snippet": str(h.get("content") or "")[:300],
                    "published_date": str(h.get("published_date") or ""),
                }
            )
    return items[:8]


async def _collect_severe_weather_warnings() -> list[dict[str, str]]:
    """读取本机已同步的中央气象台红/橙色高影响预警（仅取影响风光与负荷的灾种，零外部请求）。"""
    try:
        from ..open_api import warnings as weather_warnings

        res = await weather_warnings.query_warnings(limit=25, detail=False)
        raw_items = res.get("warnings") or []
    except Exception:
        return []

    relevant_types = ("寒潮", "台风", "大风", "高温", "暴雨", "暴雪", "沙尘", "冰冻", "雷暴")
    picked: list[dict[str, str]] = []
    for w in raw_items:
        lvl = str(w.get("level") or "").lower()
        wtype = str(w.get("type") or "")
        if lvl not in ("red", "orange"):
            continue
        if not any(k in wtype for k in relevant_types):
            continue
        picked.append(
            {
                "province": str(w.get("province") or ""),
                "type": wtype,
                "level": str(w.get("level_zh") or lvl),
                "title": str(w.get("title") or "")[:60],
            }
        )
        if len(picked) >= 6:
            break
    return picked


def _sanitize_briefing_ai(
    parsed: Any,
    allowed_urls: dict[str, str],
) -> dict[str, Any] | None:
    if not isinstance(parsed, dict):
        return None
    headline = str(parsed.get("headline") or "").strip()[:120]
    raw_bullets = parsed.get("bullets") or []
    bullets: list[dict[str, str]] = []
    for item in raw_bullets:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") or "").strip()[:120]
        if not txt:
            continue
        tag = str(item.get("tag") or "供需主线").strip()
        if tag not in _VALID_TAGS:
            tag = "供需主线"
        bullets.append({"tag": tag, "text": txt})
        if len(bullets) >= 4:
            break
    if not headline and not bullets:
        return None

    # 严格 URL 白名单过滤，彻底杜绝 LLM 幻觉链接
    events: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for ev in parsed.get("external_events") or []:
        if not isinstance(ev, dict):
            continue
        url = str(ev.get("url") or "").strip()
        if not url or url not in allowed_urls or url in seen_u:
            continue
        seen_u.add(url)
        title = str(ev.get("title") or allowed_urls[url]).strip()[:100]
        impact = str(ev.get("impact") or "").strip()[:80]
        if title and impact:
            events.append({"title": title, "url": url, "impact": impact})
        if len(events) >= 3:
            break

    return {
        "headline": headline,
        "bullets": bullets,
        "external_events": events,
    }


async def generate_briefing_ai_strategy(
    briefing_payload: dict[str, Any],
    *,
    force: bool = False,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """为指定盘前晨报生成并持久化 LLM 交易策略综述；已存在时直接命中缓存。"""
    from ..stations import llm_client

    t_date = str(briefing_payload.get("target_date") or "").strip()
    if not t_date:
        return None
    if not force:
        existing = get_briefing_ai_strategy(t_date, data_dir=data_dir)
        if existing is not None:
            return existing

    cfg = llm_client.get_llm_config()
    if not cfg.get("configured"):
        return None

    web_news, severe_warnings = await asyncio.gather(
        _fetch_overnight_grid_news(t_date),
        _collect_severe_weather_warnings(),
    )
    allowed_urls = {n["url"]: n["title"] for n in web_news}

    sec = briefing_payload.get("sections") or {}
    digest = {
        "target_date": t_date,
        "rule_headline": briefing_payload.get("headline", ""),
        "top_arbitrage": (sec.get("top_arbitrage") or [])[:5],
        "deep_valley_watchlist": (sec.get("deep_valley_watchlist") or [])[:5],
        "high_peak_watchlist": (sec.get("high_peak_watchlist") or [])[:5],
        "model_divergence_alerts": (sec.get("model_divergence_alerts") or [])[:4],
        "corridor_congestion": (sec.get("corridor_congestion") or [])[:3],
        "watershed_hydro_alerts": (sec.get("watershed_hydro_alerts") or [])[:3],
        "national_nuclear_gw": sec.get("national_nuclear_gw"),
        "severe_weather_warnings": severe_warnings,
        "web_news": web_news,
    }
    try:
        parsed, _ = await llm_client.chat_json(
            _BRIEFING_STRATEGY_SYSTEM,
            json.dumps(digest, ensure_ascii=False),
            temperature=0.1,
            max_tokens=1024,
            timeout=45.0,
        )
    except Exception as exc:
        log.warning("briefing LLM strategy skipped for %s: %s", t_date, exc)
        return None

    clean = _sanitize_briefing_ai(parsed, allowed_urls)
    if clean is None:
        return None
    save_briefing_ai_strategy(t_date, clean, model_used=str(cfg.get("model") or ""), data_dir=data_dir)
    return {**clean, "model_used": str(cfg.get("model") or ""), "updated_at": datetime.now(CST).isoformat(timespec="seconds")}


# ── 2. 异常电价日自动检测与 Tavily + LLM 归因侦探 ──────────────────────────────


def detect_price_anomalies(
    *,
    lookback_days: int = 3,
    max_candidates: int = 5,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """扫描最近 N 天完整出清曲线，识别深度负价、极端尖峰、DART 大幅偏离或模型高残差的异常交易日。"""
    from ..price import arbitrage as price_arb
    from ..price.nexus import GRID_PROFILES
    from . import verification

    initialize(data_dir)
    all_curves = price_arb.load_all_96_curves()
    if not all_curves:
        return []

    # 读取已归因记录，严格幂等去重
    with grid_briefing._db(data_dir) as c:
        done_pairs = {
            (str(r["area_code"]), str(r["trade_date"]))
            for r in c.execute("SELECT area_code, trade_date FROM price_anomaly_attributions").fetchall()
        }

    # 读取近期 D+1 复盘误差（用于识别纯供需模型无法解释的高残差异常日）
    verif_scores: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        verification.initialize(data_dir)
        with verification._db(data_dir) as vc:
            for r in vc.execute(
                """SELECT area_code, target_date, price_mae, r_net_load, r_re
                   FROM d1_daily_scores
                   WHERE model IN ('ensemble', 'ifs')
                   ORDER BY target_date DESC LIMIT 300"""
            ).fetchall():
                key = (str(r["area_code"]), str(r["target_date"]))
                if key not in verif_scores:
                    verif_scores[key] = {
                        "price_mae": r["price_mae"],
                        "r_net_load": r["r_net_load"],
                        "r_re": r["r_re"],
                    }
    except Exception:
        pass

    today_str = datetime.now(CST).date().isoformat()
    cutoff_str = (datetime.now(CST).date() - timedelta(days=max(1, int(lookback_days)))).isoformat()

    candidates: list[dict[str, Any]] = []
    for area_code, by_date in all_curves.items():
        complete_dates = sorted(d for d, e in by_date.items() if e.get("da_complete"))
        if not complete_dates:
            continue
        area_name = str((GRID_PROFILES.get(area_code) or {}).get("name") or area_code)

        # 预计算 30 天内完整日前均价基线
        for d_str in complete_dates:
            if d_str < cutoff_str or d_str > today_str:
                continue
            if (area_code, d_str) in done_pairs:
                continue

            entry = by_date[d_str]
            da_96 = np.asarray(entry["day_ahead"], dtype=float)
            if len(da_96) != 96 or not np.isfinite(da_96).all():
                continue
            da_24 = np.mean(da_96.reshape(24, 4), axis=1)
            da_avg = float(np.mean(da_24))
            da_min = float(np.min(da_24))
            da_max = float(np.max(da_24))
            min_hour = int(np.argmin(da_24))
            max_hour = int(np.argmax(da_24))
            neg_hours = float(np.sum(da_96 < 0.0) * 0.25)

            # 近 30 日历史基线（严格 d < d_str）
            hist_dates = [hd for hd in complete_dates if hd < d_str][-30:]
            if len(hist_dates) >= 5:
                hist_vals = np.concatenate([np.asarray(by_date[hd]["day_ahead"], dtype=float) for hd in hist_dates])
                hist_mean = float(np.mean(hist_vals))
                hist_std = float(np.std(hist_vals))
            else:
                hist_mean, hist_std = da_avg, 0.0

            rt_avg: float | None = None
            dart_bias: float | None = None
            max_dart_abs = 0.0
            if entry.get("rt_complete"):
                rt_96 = np.asarray(entry["real_time"], dtype=float)
                if len(rt_96) == 96 and np.isfinite(rt_96).all():
                    rt_24 = np.mean(rt_96.reshape(24, 4), axis=1)
                    rt_avg = float(np.mean(rt_24))
                    dart_bias = rt_avg - da_avg
                    max_dart_abs = float(np.max(np.abs(rt_24 - da_24)))

            v_sc = verif_scores.get((area_code, d_str)) or {}
            price_mae = v_sc.get("price_mae")
            r_nl = v_sc.get("r_net_load")

            tags: list[str] = []
            score = 0.0

            if neg_hours >= 2.0 or da_min <= -20.0:
                tags.append("深度负价")
                score += 35.0 + min(40.0, neg_hours * 5.0 + max(0.0, -da_min) * 0.4)
            if da_max >= 700.0 or (hist_std >= 15.0 and da_max >= hist_mean + 3.0 * hist_std and da_max >= 550.0):
                tags.append("极端尖峰")
                score += 30.0 + min(45.0, max(0.0, da_max - 500.0) * 0.08)
            if dart_bias is not None and (abs(dart_bias) >= 60.0 or max_dart_abs >= 220.0):
                tags.append("DART大幅偏离")
                score += 25.0 + min(35.0, abs(dart_bias) * 0.35 + max_dart_abs * 0.05)
            if price_mae is not None and float(price_mae) >= 100.0 and (r_nl is None or abs(float(r_nl)) < 0.25):
                tags.append("非气象高残差")
                score += 28.0 + min(30.0, float(price_mae) * 0.12)

            if not tags:
                continue

            candidates.append(
                {
                    "area_code": area_code,
                    "area_name": area_name,
                    "trade_date": d_str,
                    "trigger_tags": tags,
                    "severity_score": round(score, 1),
                    "metrics": {
                        "da_avg": round(da_avg, 1),
                        "da_min": round(da_min, 1),
                        "da_min_hour": min_hour,
                        "da_max": round(da_max, 1),
                        "da_max_hour": max_hour,
                        "neg_hours": round(neg_hours, 2),
                        "hist_30d_mean": round(hist_mean, 1),
                        "rt_avg": round(rt_avg, 1) if rt_avg is not None else None,
                        "dart_bias": round(dart_bias, 1) if dart_bias is not None else None,
                        "max_dart_abs": round(max_dart_abs, 1) if rt_avg is not None else None,
                        "d1_price_mae": round(float(price_mae), 1) if price_mae is not None else None,
                        "d1_r_net_load": round(float(r_nl), 2) if r_nl is not None else None,
                    },
                }
            )

    candidates.sort(key=lambda x: (-x["severity_score"], x["trade_date"]), reverse=False)
    return candidates[: max(1, int(max_candidates))]


_ANOMALY_ATTR_SYSTEM = """你是中国电力现货市场交易复盘专家。请结合给定某省某交易日的实盘异常指标与当日公开新闻检索结果，输出结构化异常归因 JSON（严禁输出额外说明）。

输出严格合法 JSON：
{
  "primary_driver": "weather_re | load_calendar | grid_policy | mixed | unconfirmed",
  "confidence": "high | medium | low",
  "summary": "不超过 70 字的一句话核心归因结论",
  "factors": ["不超过 55 字的具体因素1", "因素2", "因素3"],
  "sources": [
    {"title": "新闻标题", "url": "必须严格原样复制自输入的 web_news.url"}
  ]
}

绝对铁律：
1. 只能引用输入中真实存在的电价数值、时段与新闻来源，严禁编造任何机组检修、政策文件或链接。
2. 若 web_news 中没有直接对应该省当日异动的公开事件，且无法仅从给定指标确认外生原因，必须坦诚设 primary_driver="unconfirmed" 或结合已知指标设低置信度 confidence="low"，并在 factors 中注明「未检出公开电网检修或新政公告」，严禁强行编造原因！
3. factors 最多 3 条，sources 最多 2 条且 url 必须严格匹配输入白名单。"""


def _sanitize_attribution(parsed: Any, allowed_urls: dict[str, str]) -> dict[str, Any] | None:
    if not isinstance(parsed, dict):
        return None
    driver = str(parsed.get("primary_driver") or "unconfirmed").strip()
    if driver not in _DRIVER_LABELS:
        driver = "unconfirmed"
    conf = str(parsed.get("confidence") or "low").strip().lower()
    if conf not in _VALID_CONFIDENCE:
        conf = "low"
    summary = str(parsed.get("summary") or "").strip()[:120]
    factors = [str(f).strip()[:90] for f in (parsed.get("factors") or []) if str(f).strip()][:3]
    if not summary and not factors:
        return None

    sources: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for src in parsed.get("sources") or []:
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "").strip()
        if not url or url not in allowed_urls or url in seen_u:
            continue
        seen_u.add(url)
        title = str(src.get("title") or allowed_urls[url]).strip()[:100]
        sources.append({"title": title, "url": url})
        if len(sources) >= 2:
            break

    return {
        "primary_driver": driver,
        "primary_driver_label": _DRIVER_LABELS[driver],
        "confidence": conf,
        "summary": summary,
        "factors": factors,
        "sources": sources,
    }


async def attribute_single_anomaly(
    candidate: dict[str, Any],
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """对单条异常省日执行 1 次 Tavily 检索 + 1 次 LLM 归因并落盘缓存。"""
    from ..stations import llm_client, tavily_pool

    cfg = llm_client.get_llm_config()
    if not cfg.get("configured"):
        return None

    area_code = str(candidate["area_code"])
    area_name = str(candidate["area_name"])
    trade_date = str(candidate["trade_date"])
    ym = f"{trade_date[:4]}年{int(trade_date[5:7])}月" if len(trade_date) >= 7 else ""

    web_news: list[dict[str, str]] = []
    tv_status = tavily_pool.get_tavily_pool_status()
    if tv_status.get("configured") and tv_status.get("healthy_keys", 0) > 0:
        q = f"{area_name} 电力现货 电价 OR 负电价 OR 检修 OR 负荷 {ym}".strip()
        try:
            hits = await tavily_pool.search_tavily(q, max_results=5, search_depth="basic", timeout=14.0)
            for h in hits:
                url = str(h.get("url") or "").strip()
                title = str(h.get("title") or "").strip()
                if url and title:
                    web_news.append(
                        {
                            "title": title[:120],
                            "url": url,
                            "snippet": str(h.get("content") or "")[:300],
                            "published_date": str(h.get("published_date") or ""),
                        }
                    )
        except Exception as exc:
            log.debug("anomaly Tavily search skipped (%s %s): %s", area_name, trade_date, exc)

    allowed_urls = {n["url"]: n["title"] for n in web_news}
    prompt_obj = {
        "area_name": area_name,
        "trade_date": trade_date,
        "trigger_tags": candidate.get("trigger_tags") or [],
        "metrics": candidate.get("metrics") or {},
        "web_news": web_news,
    }
    try:
        parsed, _ = await llm_client.chat_json(
            _ANOMALY_ATTR_SYSTEM,
            json.dumps(prompt_obj, ensure_ascii=False),
            temperature=0.1,
            max_tokens=900,
            timeout=45.0,
        )
    except Exception as exc:
        log.warning("anomaly LLM attribution failed (%s %s): %s", area_name, trade_date, exc)
        return None

    clean = _sanitize_attribution(parsed, allowed_urls)
    if clean is None:
        return None

    model_used = str(cfg.get("model") or "")
    save_price_attribution(
        area_code=area_code,
        trade_date=trade_date,
        area_name=area_name,
        trigger_tags=list(candidate.get("trigger_tags") or []),
        severity_score=float(candidate.get("severity_score") or 0.0),
        attribution=clean,
        model_used=model_used,
        data_dir=data_dir,
    )
    return {
        "area_code": area_code,
        "trade_date": trade_date,
        "area_name": area_name,
        "trigger_tags": list(candidate.get("trigger_tags") or []),
        "severity_score": float(candidate.get("severity_score") or 0.0),
        **clean,
        "model_used": model_used,
    }


async def run_daily_anomaly_attributions(
    *,
    lookback_days: int = 3,
    max_per_run: int = 5,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """批处理扫描并归因最近 N 天未处理的异常现货电价省日（每次上限 5 省，保护配额）。"""
    from ..stations import llm_client

    if not llm_client.get_llm_config().get("configured"):
        return []
    candidates = detect_price_anomalies(
        lookback_days=lookback_days,
        max_candidates=max_per_run,
        data_dir=data_dir,
    )
    results: list[dict[str, Any]] = []
    for cand in candidates:
        res = await attribute_single_anomaly(cand, data_dir=data_dir)
        if res is not None:
            results.append(res)
    return results
