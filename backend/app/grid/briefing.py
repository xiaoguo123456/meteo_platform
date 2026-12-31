"""Phase H：每日 08:00 盘前交易晨报引擎与企业 Webhook（飞书/钉钉/企业微信/通用 JSON）自动推送服务。

特性：
1. 融合 29 省定量日前电价预测（P10/P50/P90 元/MWh）、明日储能实战充放电计划、四模式分歧度（DART 风险）、
   全国 38 节点弃电与通道拥堵、18 流域 90m-DEM 72h 洪峰/枯水预警与 D+1 实盘打榜复盘，一键生成结构化 JSON + Markdown 晨报；
2. 内置 SQLite Webhook 管理与幂等定时推送循环（默认北京时间每日 08:00 自动推送，重启绝不重复发送）；
3. 严格安全护栏：Webhook URL 强制 HTTPS + 禁止内网/回环/云元数据 SSRF 地址，接口返回一律脱敏遮罩。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from ..config import get_settings

CST = timezone(timedelta(hours=8))
log = logging.getLogger(__name__)

VALID_CHANNELS: tuple[str, ...] = ("feishu", "dingtalk", "wecom", "generic_json")
_INITIALIZED_PATHS: set[Path] = set()


def _db_path(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_settings().data_dir
    return base / "briefing_webhooks.sqlite"


@contextmanager
def _db(data_dir: Path | None = None):
    path = _db_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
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
            CREATE TABLE IF NOT EXISTS briefing_webhooks (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              name TEXT NOT NULL,
              channel_type TEXT NOT NULL,
              url TEXT NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              push_hour INTEGER NOT NULL DEFAULT 8,
              push_minute INTEGER NOT NULL DEFAULT 0,
              last_sent_date TEXT DEFAULT '',
              last_status TEXT DEFAULT '',
              last_error TEXT DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS briefing_push_logs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              webhook_id INTEGER NOT NULL,
              webhook_name TEXT NOT NULL,
              channel_type TEXT NOT NULL,
              target_date TEXT NOT NULL,
              trigger_type TEXT NOT NULL,
              ok INTEGER NOT NULL,
              http_status INTEGER,
              message TEXT NOT NULL,
              sent_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_briefing_logs_sent ON briefing_push_logs(sent_at DESC);

            CREATE TABLE IF NOT EXISTS briefing_archive (
              target_date TEXT PRIMARY KEY,
              generated_at TEXT NOT NULL,
              model TEXT NOT NULL DEFAULT 'ensemble',
              headline TEXT NOT NULL DEFAULT '',
              briefing_json TEXT NOT NULL,
              markdown TEXT NOT NULL DEFAULT '',
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_briefing_archive_updated ON briefing_archive(updated_at DESC);

            CREATE TABLE IF NOT EXISTS seo_push_state (
              channel TEXT PRIMARY KEY,
              last_signature TEXT NOT NULL DEFAULT '',
              last_pushed_at TEXT NOT NULL DEFAULT '',
              last_status TEXT NOT NULL DEFAULT '',
              last_count INTEGER NOT NULL DEFAULT 0
            );
            """
        )
    _INITIALIZED_PATHS.add(target)


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def archive_stamp(data_dir: Path | None = None) -> tuple[str, int, int, int, int]:
    """返回 briefing_webhooks.sqlite 与 WAL 文件戳，供 SSR 与动态 Sitemap 缓存失效。"""
    db_file = _db_path(data_dir)
    wal_file = db_file.with_name(db_file.name + "-wal")
    st1 = db_file.stat() if db_file.exists() else None
    st2 = wal_file.stat() if wal_file.exists() else None
    return (
        str(db_file),
        st1.st_mtime_ns if st1 else 0,
        st1.st_size if st1 else 0,
        st2.st_mtime_ns if st2 else 0,
        st2.st_size if st2 else 0,
    )


def save_briefing_archive(briefing: dict[str, Any], *, data_dir: Path | None = None) -> bool:
    """将每日盘前交易晨报持久化至 SQLite 归档表（按 target_date 幂等更新，供 SEO 专栏页直出）。"""
    t_date = str(briefing.get("target_date") or "").strip()
    if not _ISO_DATE_RE.fullmatch(t_date):
        return False
    initialize(data_dir)
    now_iso = datetime.now(CST).isoformat(timespec="seconds")
    gen_at = str(briefing.get("generated_at") or now_iso)[:64]
    model_name = str(briefing.get("model") or "ensemble")[:32]
    headline = str(briefing.get("headline") or "")[:500]
    markdown = str(briefing.get("markdown") or "")
    payload_str = json.dumps(briefing, ensure_ascii=False, separators=(",", ":"))
    with _db(data_dir) as c:
        c.execute(
            """INSERT INTO briefing_archive
               (target_date, generated_at, model, headline, briefing_json, markdown, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(target_date) DO UPDATE SET
                 generated_at = excluded.generated_at,
                 model = excluded.model,
                 headline = excluded.headline,
                 briefing_json = excluded.briefing_json,
                 markdown = excluded.markdown,
                 updated_at = excluded.updated_at""",
            (t_date, gen_at, model_name, headline, payload_str, markdown, now_iso),
        )
    return True


def list_briefing_archives(*, limit: int = 180, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """按目标交易日倒序列出已归档的每日盘前交易晨报摘要。"""
    initialize(data_dir)
    cap = max(1, min(365, int(limit)))
    with _db(data_dir) as c:
        rows = c.execute(
            """SELECT target_date, generated_at, model, headline, updated_at
               FROM briefing_archive
               ORDER BY target_date DESC
               LIMIT ?""",
            (cap,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_briefing_archive(
    target_date: str | None = None,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """读取指定目标交易日（或最新一日）的已归档盘前交易晨报。"""
    if target_date is not None and not _ISO_DATE_RE.fullmatch(target_date.strip()):
        return None
    initialize(data_dir)
    with _db(data_dir) as c:
        if target_date:
            row = c.execute(
                "SELECT * FROM briefing_archive WHERE target_date = ?",
                (target_date.strip(),),
            ).fetchone()
        else:
            row = c.execute(
                "SELECT * FROM briefing_archive ORDER BY target_date DESC LIMIT 1"
            ).fetchone()
    if not row:
        return None
    try:
        parsed = json.loads(row["briefing_json"])
        if isinstance(parsed, dict):
            parsed.setdefault("target_date", row["target_date"])
            parsed.setdefault("generated_at", row["generated_at"])
            parsed.setdefault("headline", row["headline"])
            parsed.setdefault("markdown", row["markdown"])
            parsed["archived_updated_at"] = row["updated_at"]
            return parsed
    except (ValueError, TypeError):
        return None
    return None


def get_seo_push_state(channel: str, *, data_dir: Path | None = None) -> dict[str, Any] | None:
    initialize(data_dir)
    with _db(data_dir) as c:
        row = c.execute("SELECT * FROM seo_push_state WHERE channel = ?", (channel,)).fetchone()
    return dict(row) if row else None


def set_seo_push_state(
    channel: str,
    *,
    signature: str,
    status: str,
    count: int,
    data_dir: Path | None = None,
) -> None:
    initialize(data_dir)
    now_iso = datetime.now(CST).isoformat(timespec="seconds")
    with _db(data_dir) as c:
        c.execute(
            """INSERT INTO seo_push_state (channel, last_signature, last_pushed_at, last_status, last_count)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(channel) DO UPDATE SET
                 last_signature = excluded.last_signature,
                 last_pushed_at = excluded.last_pushed_at,
                 last_status = excluded.last_status,
                 last_count = excluded.last_count""",
            (channel, signature[:128], now_iso, status[:240], int(count)),
        )


def mask_webhook_url(url: str) -> str:
    """脱敏遮罩 Webhook URL 中的 token/secret，防止管理界面或日志泄露完整推送地址。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        host = parsed.netloc
        path = parsed.path or ""
        tail = path.rsplit("/", 1)[-1]
        if len(tail) > 8:
            masked_tail = f"{tail[:4]}****{tail[-4:]}"
        elif tail:
            masked_tail = "****"
        else:
            masked_tail = ""
        prefix_path = path.rsplit("/", 1)[0] if "/" in path else ""
        q_hint = "?***" if parsed.query else ""
        return f"{parsed.scheme}://{host}{prefix_path}/{masked_tail}{q_hint}" if masked_tail else f"{parsed.scheme}://{host}{path}{q_hint}"
    except Exception:
        return "https://***"


def validate_webhook_url(url: str) -> str:
    """校验 Webhook URL：强制 HTTPS 且拦截内网/回环/链路本地/CGNAT 地址，防止 SSRF。"""
    from ..net_security import assert_public_url

    clean = (url or "").strip()
    if len(clean) < 12 or len(clean) > 1024:
        raise ValueError("Webhook URL 长度须在 12–1024 字符之间")
    return assert_public_url(clean, require_https=True)


def _check_resolved_host_public(url: str) -> None:
    """发送前二次校验解析 IP 为公网可路由地址（fail-closed），防止 DNS 重绑定 SSRF。"""
    from ..net_security import is_public_ip

    host = (urlparse(url).hostname or "").strip()
    if not host:
        raise ValueError("无效的 Webhook 主机名")
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ValueError(f"Webhook 域名解析失败，已拦截：{host}") from exc
    if not infos:
        raise ValueError(f"Webhook 域名未返回有效公网地址：{host}")
    for _, _, _, _, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise ValueError(f"Webhook 域名解析至非公网地址 ({ip_str})，已拦截")


# ── Webhook CRUD（供 Admin 管理后台调用） ──────────────────────────────────────────


def list_webhooks(*, data_dir: Path | None = None) -> dict[str, Any]:
    initialize(data_dir)
    with _db(data_dir) as c:
        hooks = [dict(r) for r in c.execute("SELECT * FROM briefing_webhooks ORDER BY id DESC").fetchall()]
        logs = [dict(r) for r in c.execute("SELECT * FROM briefing_push_logs ORDER BY id DESC LIMIT 30").fetchall()]
    sanitized = [
        {
            "id": h["id"],
            "name": h["name"],
            "channel_type": h["channel_type"],
            "url_masked": mask_webhook_url(h["url"]),
            "enabled": bool(h["enabled"]),
            "push_hour": int(h["push_hour"]),
            "push_minute": int(h["push_minute"]),
            "last_sent_date": h["last_sent_date"] or "",
            "last_status": h["last_status"] or "",
            "last_error": h["last_error"] or "",
            "created_at": h["created_at"],
            "updated_at": h["updated_at"],
        }
        for h in hooks
    ]
    return {
        "webhooks": sanitized,
        "logs": [
            {
                "id": lg["id"],
                "webhook_id": lg["webhook_id"],
                "webhook_name": lg["webhook_name"],
                "channel_type": lg["channel_type"],
                "target_date": lg["target_date"],
                "trigger_type": lg["trigger_type"],
                "ok": bool(lg["ok"]),
                "http_status": lg["http_status"],
                "message": lg["message"],
                "sent_at": lg["sent_at"],
            }
            for lg in logs
        ],
    }


def upsert_webhook(
    *,
    name: str,
    channel_type: str,
    url: str,
    enabled: bool = True,
    push_hour: int = 8,
    push_minute: int = 0,
    webhook_id: int | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    initialize(data_dir)
    clean_name = (name or "").strip()[:60]
    if not clean_name:
        raise ValueError("请填写推送通道名称")
    ch = (channel_type or "").strip().lower()
    if ch not in VALID_CHANNELS:
        raise ValueError(f"不支持的推送渠道：{channel_type}，可选 {', '.join(VALID_CHANNELS)}")
    hr = max(0, min(23, int(push_hour)))
    mn = max(0, min(59, int(push_minute)))
    now_iso = datetime.now(CST).isoformat(timespec="seconds")

    with _db(data_dir) as c:
        if webhook_id is not None:
            existing = c.execute("SELECT * FROM briefing_webhooks WHERE id=?", (webhook_id,)).fetchone()
            if not existing:
                raise ValueError("指定的 Webhook 配置不存在")
            final_url = validate_webhook_url(url) if (url and "****" not in url) else str(existing["url"])
            c.execute(
                """UPDATE briefing_webhooks
                   SET name=?, channel_type=?, url=?, enabled=?, push_hour=?, push_minute=?, updated_at=?
                   WHERE id=?""",
                (clean_name, ch, final_url, 1 if enabled else 0, hr, mn, now_iso, webhook_id),
            )
            row = dict(c.execute("SELECT * FROM briefing_webhooks WHERE id=?", (webhook_id,)).fetchone())
        else:
            final_url = validate_webhook_url(url)
            cur = c.execute(
                """INSERT INTO briefing_webhooks
                   (name, channel_type, url, enabled, push_hour, push_minute, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (clean_name, ch, final_url, 1 if enabled else 0, hr, mn, now_iso, now_iso),
            )
            row = dict(c.execute("SELECT * FROM briefing_webhooks WHERE id=?", (cur.lastrowid,)).fetchone())

    return {
        "id": row["id"],
        "name": row["name"],
        "channel_type": row["channel_type"],
        "url_masked": mask_webhook_url(row["url"]),
        "enabled": bool(row["enabled"]),
        "push_hour": int(row["push_hour"]),
        "push_minute": int(row["push_minute"]),
        "last_sent_date": row["last_sent_date"] or "",
        "last_status": row["last_status"] or "",
        "last_error": row["last_error"] or "",
        "updated_at": row["updated_at"],
    }


def delete_webhook(webhook_id: int, *, data_dir: Path | None = None) -> bool:
    initialize(data_dir)
    with _db(data_dir) as c:
        cur = c.execute("DELETE FROM briefing_webhooks WHERE id=?", (webhook_id,))
        return cur.rowcount > 0


# ── 盘前交易晨报构建与 Markdown 渲染 ─────────────────────────────────────────────


def _fmt_windows(wins: list[dict[str, Any]]) -> str:
    if not wins:
        return "—"
    return " / ".join(f"{w['start']}-{w['end']}" for w in wins[:2])


def render_briefing_markdown(briefing: dict[str, Any]) -> str:
    """将结构化盘前晨报渲染为适合飞书/钉钉/企业微信与交易员一键复制的 Markdown。"""
    t_date = briefing["target_date"]
    gen_at = briefing["generated_at"]
    sections = briefing["sections"]
    ens = briefing.get("ensemble_meta") or {}
    models_str = "/".join(m.upper() for m in (ens.get("available_models") or [briefing.get("model", "IFS")]))

    lines: list[str] = [
        f"## 晴川观象 · 电力现货盘前晨报（目标日 {t_date}）",
        f"> 生成时间：{gen_at} CST ｜ 融合模型：{models_str}",
        f"> **核心研判**：{briefing['headline']}",
    ]

    ai_strat = briefing.get("ai_strategy")
    if isinstance(ai_strat, dict) and (ai_strat.get("headline") or ai_strat.get("bullets")):
        lines.append("")
        lines.append("### 盘前交易策略综述（AI 研判）")
        if ai_strat.get("headline"):
            lines.append(f"> {ai_strat['headline']}")
        for b in (ai_strat.get("bullets") or [])[:4]:
            if isinstance(b, dict) and b.get("text"):
                lines.append(f"- **[{b.get('tag') or '策略'}]** {b['text']}")
        for ev in (ai_strat.get("external_events") or [])[:3]:
            if isinstance(ev, dict) and ev.get("title") and ev.get("url"):
                lines.append(f"- **外部动态**：[{ev['title']}]({ev['url']}) — {ev.get('impact') or ''}")

    lines.extend([
        "",
        "### 1. 明日储能套利收益 Top 5（10MW/20MWh · RTE 85%）",
    ])
    for idx, p in enumerate(sections["top_arbitrage"][:5], 1):
        lines.append(
            f"{idx}. **{p['name']}**（{p['recommendation']}）：预期净收益 **{p['best_net_per_mwh']:.0f} 元/MWh**（约 **{p['best_net_wan']:.2f} 万元/日**）｜"
            f"P50 峰谷 {p['p50_min']:.0f}–{p['p50_max']:.0f} 元（差 {p['p50_spread']:.0f}）｜充 `{p['charge_windows']}` / 放 `{p['discharge_windows']}`"
        )

    lines.append("")
    lines.append("### 2. 深谷低价 (<150 元/MWh) 与负电价风险预警")
    if sections["deep_valley_watchlist"]:
        for p in sections["deep_valley_watchlist"][:5]:
            neg_txt = f"（负价概率 {p['max_neg_prob_pct']:.0f}%）" if p.get("max_neg_prob_pct", 0) >= 5.0 else ""
            curt_txt = f"｜LP 弃电 {p['curtail_gwh']:.1f} GWh" if p.get("curtail_gwh", 0) >= 0.5 else ""
            lines.append(
                f"- **{p['name']}**：{p['max_valley_hour']:02d}:00 深谷概率 **{p['max_valley_prob_pct']:.0f}%**{neg_txt}，预计谷价 P50 `{p['p50_min']:.0f} 元`{curt_txt}"
            )
    else:
        lines.append("- 明日暂无显著深谷风险省份。")

    lines.append("")
    lines.append("### 3. 晚峰冲高 (≥500 元/MWh) 重点关注")
    if sections["high_peak_watchlist"]:
        for p in sections["high_peak_watchlist"][:5]:
            lines.append(
                f"- **{p['name']}**：{p['max_peak_hour']:02d}:00 冲高概率 **{p['max_peak_prob_pct']:.0f}%**，预计峰值 P50 `{p['p50_max']:.0f} 元`（P90 `{p['p90_max']:.0f} 元`）"
            )
    else:
        lines.append("- 明日晚峰整体温和，无 ≥500 元高概率尖峰省份。")

    lines.append("")
    lines.append("### 4. 四模式天气分歧度（DART 日前/实时套利风险）")
    if sections["model_divergence_alerts"]:
        for d in sections["model_divergence_alerts"][:4]:
            lines.append(
                f"- **{d['name']}**（{d['level'].upper()}）：{d['peak_hour']:02d}:00 净负荷模式分歧 **{d['max_nl_spread_gw']:.1f} GW**（占负荷 {d['divergence_index_pct']:.1f}%），P10–P90 均宽 {d['avg_band_width']:.0f} 元"
            )
    else:
        lines.append("- IFS/GFS/AIFS/GRAPES 四模式走势较为一致，确定性较高。")

    lines.append("")
    lines.append("### 5. 通道拥堵与 90m-DEM 流域水电 / 核电动态")
    if sections["corridor_congestion"]:
        corr_str = "；".join(
            f"{c['name']} 峰值负载 {c['peak_loading_pct']:.0f}%（拥堵 {c['congested_hours']}h）"
            for c in sections["corridor_congestion"][:3]
        )
        lines.append(f"- **跨区/省内通道**：{corr_str}")
    ws_alerts = sections["watershed_hydro_alerts"]
    if ws_alerts:
        ws_str = "；".join(
            f"{b['name']}（{b['status']}，72h 雨+雪融 {b['rain_snow_72h_mm']:.0f}mm）"
            for b in ws_alerts[:3]
        )
        lines.append(f"- **流域水电（18 流域 90m-DEM）**：{ws_str}")
    nuc_gw = sections.get("national_nuclear_gw")
    if nuc_gw:
        lines.append(f"- **全国核电可用基荷**：{nuc_gw:.1f} GW（沿海 20 基地实时台风/换料大修耦合）")

    recap = sections.get("d1_verification_recap") or {}
    if recap.get("evaluated_dates") and recap.get("leader_model"):
        mae_txt = f" · 定量电价 MAE {recap['price_mae_median']:.1f} 元/MWh" if recap.get("price_mae_median") is not None else ""
        lines.append("")
        lines.append(
            f"> **近 14 日实盘复盘**：已滚动验证 {recap['evaluated_dates']} 天，领跑模型 `{str(recap['leader_model']).upper()}`"
            f"（中位相关性 r={recap.get('leader_r')} · 高低时段价差捕获率 {recap.get('leader_arb_capture_pct')}%{mae_txt}）"
        )
    return "\n".join(lines)


_BRIEFING_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_BRIEFING_CACHE_MAX = 16


async def build_daily_briefing(
    *,
    model: str = "ensemble",
    target_date: str | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """构建每日盘前交易晨报（结构化 JSON + Markdown 文本）。"""
    from ..price import arbitrage as price_arb
    from . import forecast as grid_fc
    from . import price_forecast, verification

    pf_data, disp_data = await asyncio.gather(
        price_forecast.get_spot_price_forecast(model=model, target_date=target_date, data_dir=data_dir),
        grid_fc.grid_dispatch_forecast(hours=72, model=model),
    )
    verif_dash = await asyncio.to_thread(
        verification.get_verification_dashboard, 14, "all",
        engine_version=disp_data.get("engine_version"), data_dir=data_dir,
    )
    briefing_key = (
        model,
        target_date or "",
        pf_data.get("target_date"),
        pf_data.get("generated_at"),
        disp_data.get("generated_at"),
        disp_data.get("engine_version"),
        price_arb.da_curves_version(),
        verification.db_stamp(data_dir),
        archive_stamp(data_dir),
        datetime.now(CST).date().isoformat(),
    )
    cached_briefing = _BRIEFING_CACHE.get(briefing_key)
    if cached_briefing is not None:
        return cached_briefing

    provs = [p for p in pf_data.get("provinces") or [] if p.get("train_price_days") != 0]
    top_arb: list[dict[str, Any]] = []
    for p in provs:
        if len(top_arb) >= 8:
            break
        if p["storage_plan"]["recommended_mode"] == "hold":
            continue
        sp = p["storage_plan"]
        use_2 = sp["recommended_mode"] == "two_cycle"
        best = sp["two_cycle"] if use_2 else sp["one_cycle"]
        top_arb.append(
            {
                "area_code": p["area_code"],
                "name": p["name"],
                "region": p["region"],
                "recommendation": sp["recommendation"],
                "recommended_mode": sp["recommended_mode"],
                "confidence": sp["confidence"],
                "best_net_per_mwh": best["net_per_mwh"],
                "best_net_yuan": best["net_revenue_yuan"],
                "best_net_wan": best["net_revenue_wan"],
                "conservative_yuan": best["conservative_yuan"],
                "p50_min": p["summary"]["p50_min"],
                "p50_max": p["summary"]["p50_max"],
                "p50_spread": p["summary"]["p50_spread"],
                "charge_windows": _fmt_windows(best["charge_windows"]),
                "discharge_windows": _fmt_windows(best["discharge_windows"]),
            }
        )

    valley_list = sorted(
        [p for p in provs if p["summary"]["max_valley_prob_pct"] >= 30.0 or p["summary"]["p50_min"] <= 160.0],
        key=lambda p: (-p["summary"]["max_valley_prob_pct"], p["summary"]["p50_min"]),
    )[:6]
    deep_valley = [
        {
            "area_code": p["area_code"],
            "name": p["name"],
            "region": p["region"],
            "max_valley_prob_pct": p["summary"]["max_valley_prob_pct"],
            "max_valley_hour": p["summary"]["max_valley_hour"],
            "max_neg_prob_pct": p["summary"]["max_neg_prob_pct"],
            "p50_min": p["summary"]["p50_min"],
            "curtail_gwh": p.get("curtail_gwh", 0.0),
            "re_util_pct": p.get("re_util_pct", 100.0),
        }
        for p in valley_list
    ]

    peak_list = sorted(
        [p for p in provs if p["summary"]["max_peak_prob_pct"] >= 20.0 or p["summary"]["p50_max"] >= 460.0],
        key=lambda p: (-p["summary"]["max_peak_prob_pct"], -p["summary"]["p50_max"]),
    )[:6]
    high_peak = [
        {
            "area_code": p["area_code"],
            "name": p["name"],
            "region": p["region"],
            "max_peak_prob_pct": p["summary"]["max_peak_prob_pct"],
            "max_peak_hour": p["summary"]["max_peak_hour"],
            "p50_max": p["summary"]["p50_max"],
            "p90_max": max((h["p90"] for h in p["hourly"]), default=p["summary"]["p50_max"]),
        }
        for p in peak_list
    ]

    div_list = sorted(
        provs,
        key=lambda p: (
            -(p.get("divergence") or {}).get("divergence_index_pct", 0.0),
            -p["summary"]["avg_band_width"],
        ),
    )
    model_div = [
        {
            "area_code": p["area_code"],
            "name": p["name"],
            "region": p["region"],
            "level": (p.get("divergence") or {}).get("level", "low"),
            "divergence_index_pct": (p.get("divergence") or {}).get("divergence_index_pct", 0.0),
            "max_nl_spread_gw": (p.get("divergence") or {}).get("max_nl_spread_gw", 0.0),
            "peak_hour": (p.get("divergence") or {}).get("peak_hour", 12),
            "avg_band_width": p["summary"]["avg_band_width"],
        }
        for p in div_list[:5]
        if (p.get("divergence") or {}).get("divergence_index_pct", 0.0) >= 3.0 or p["summary"]["avg_band_width"] >= 120.0
    ]

    corridors = [
        {
            "corridor_id": c["corridor_id"],
            "name": c["name"],
            "kind": c["kind"],
            "peak_loading_pct": c["peak_loading_pct"],
            "congested_hours": c["congested_hours"],
            "peak_gw": c["peak_gw"],
        }
        for c in (disp_data.get("corridors") or [])[:5]
        if (c.get("peak_loading_pct") or 0) >= 75.0
    ]

    hn = disp_data.get("hydro_nuclear") or {}
    basins = hn.get("basins") or []
    ws_alerts = sorted(
        [
            {
                "basin_id": b["basin_id"],
                "name": b["name"],
                "status": b.get("status", "平水"),
                "rain_snow_72h_mm": round(float(b.get("rain_72h_mm") or 0.0) + float(b.get("snowmelt_72h_mm") or 0.0), 1),
                "wetness_pct": round(float(b.get("wetness") or 0.5) * 100.0, 1),
                "flood_wave_flag": bool(b.get("flood_wave_flag")),
            }
            for b in basins
        ],
        key=lambda b: (not b["flood_wave_flag"], b["status"] not in ("丰水", "特枯", "偏枯"), -b["rain_snow_72h_mm"]),
    )[:5]

    lb = [r for r in (verif_dash.get("model_leaderboard") or []) if r.get("samples", 0) > 0]
    leader = lb[0] if lb else {}
    verif_sum = verif_dash.get("summary") or {}
    recap = {
        "evaluated_dates": verif_sum.get("evaluated_dates", 0),
        "leader_model": leader.get("model"),
        "leader_r": leader.get("r_net_load_median"),
        "leader_arb_capture_pct": leader.get("arb_capture_median"),
        "price_mae_median": leader.get("price_mae_median"),
        "p10_p90_cov_median": leader.get("p10_p90_cov_median"),
        "ensemble_weights": (verif_dash.get("ensemble_weights") or {}).get("weights") or {},
    }

    t_date = pf_data["target_date"]
    top_names = "、".join(p["name"] for p in top_arb[:2]) if top_arb else "全国"
    hl_parts = [
        f"{t_date} 有 {len(provs)} 个交易区可估价，{pf_data['national_highlights']['high_valley_count']} 个深谷预警、{pf_data['national_highlights']['high_peak_count']} 个高价预警" if provs else f"{t_date} 暂无可用电价预测",
        f"{top_names} 储能套利居前（最高 {top_arb[0]['best_net_per_mwh']:.0f} 元/MWh）" if top_arb else "",
    ]
    if pf_data["national_highlights"]["high_divergence_count"] > 0:
        hl_parts.append(f"{pf_data['national_highlights']['high_divergence_count']} 省四模式分歧度高（警惕 DART 偏离）")
    headline = "；".join(x for x in hl_parts if x)

    ai_strategy = None
    try:
        from . import ai_intel

        ai_strategy = await asyncio.to_thread(ai_intel.get_briefing_ai_strategy, t_date, data_dir=data_dir)
    except Exception:
        ai_strategy = None

    briefing: dict[str, Any] = {
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "target_date": t_date,
        "model": pf_data.get("model", model),
        "ensemble_meta": pf_data.get("ensemble_meta"),
        "headline": headline,
        "ai_strategy": ai_strategy,
        "highlights": pf_data.get("national_highlights") or {},
        "sections": {
            "top_arbitrage": top_arb,
            "deep_valley_watchlist": deep_valley,
            "high_peak_watchlist": high_peak,
            "model_divergence_alerts": model_div,
            "corridor_congestion": corridors,
            "watershed_hydro_alerts": ws_alerts,
            "national_nuclear_gw": hn.get("national_nuclear_gw"),
            "d1_verification_recap": recap,
        },
    }
    briefing["markdown"] = render_briefing_markdown(briefing)
    if model == "ensemble" and t_date:
        try:
            await asyncio.to_thread(save_briefing_archive, briefing, data_dir=data_dir)
        except Exception as exc:
            log.warning("save_briefing_archive skipped for %s: %s", t_date, exc)
    if len(_BRIEFING_CACHE) >= _BRIEFING_CACHE_MAX:
        _BRIEFING_CACHE.clear()
    _BRIEFING_CACHE[briefing_key] = briefing
    return briefing


def format_webhook_payload(channel_type: str, briefing: dict[str, Any]) -> dict[str, Any]:
    """按飞书 / 钉钉 / 企业微信 / 通用 JSON 协议格式化推送请求体。"""
    ch = channel_type.lower().strip()
    title = f"晴川电力现货盘前晨报 ({briefing['target_date']})"
    md = briefing["markdown"]
    if ch == "feishu":
        return {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": "blue",
                    "title": {"tag": "plain_text", "content": title},
                },
                "elements": [
                    {"tag": "markdown", "content": md},
                ],
            },
        }
    if ch == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": md},
        }
    if ch == "wecom":
        return {
            "msgtype": "markdown",
            "markdown": {"content": md[:3800]},
        }
    return {
        "event": "qingchuan.daily_trading_briefing",
        "title": title,
        "briefing": briefing,
    }


async def send_webhook_briefing(
    webhook_id: int,
    *,
    trigger_type: str = "manual_test",
    scheduled_for: datetime | None = None,
    briefing: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """向指定 Webhook 发送盘前交易晨报并持久化推送日志。"""
    initialize(data_dir)
    with _db(data_dir) as c:
        row = c.execute("SELECT * FROM briefing_webhooks WHERE id=?", (webhook_id,)).fetchone()
    if not row:
        raise ValueError("指定的 Webhook 不存在")

    hook = dict(row)
    url = validate_webhook_url(hook["url"])
    await asyncio.to_thread(_check_resolved_host_public, url)

    br = briefing or await build_daily_briefing(data_dir=data_dir)
    body = format_webhook_payload(hook["channel_type"], br)
    sent_at = datetime.now(CST).isoformat(timespec="seconds")
    today_str = (scheduled_for or datetime.now(CST)).date().isoformat()
    ok = False
    http_status: int | None = None
    msg = ""

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            resp = await client.post(url, json=body)
            http_status = resp.status_code
            if 200 <= resp.status_code < 300:
                ok = True
                msg = f"推送成功（HTTP {resp.status_code}）"
            else:
                msg = f"对端返回 HTTP {resp.status_code}：{resp.text[:160]}"
    except Exception as exc:
        msg = f"推送异常：{exc}"

    with _db(data_dir) as c:
        c.execute(
            """INSERT INTO briefing_push_logs
               (webhook_id, webhook_name, channel_type, target_date, trigger_type, ok, http_status, message, sent_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                hook["id"],
                hook["name"],
                hook["channel_type"],
                br["target_date"],
                trigger_type,
                1 if ok else 0,
                http_status,
                msg,
                sent_at,
            ),
        )
        c.execute(
            """UPDATE briefing_webhooks
               SET last_sent_date = CASE WHEN ? = 1 AND ? = 'scheduled' THEN ? ELSE last_sent_date END,
                   last_status = ?,
                   last_error = ?,
                   updated_at = ?
               WHERE id = ?""",
            (
                1 if ok else 0,
                trigger_type,
                today_str,
                "ok" if ok else "failed",
                "" if ok else msg,
                sent_at,
                hook["id"],
            ),
        )

    return {
        "ok": ok,
        "webhook_id": hook["id"],
        "webhook_name": hook["name"],
        "channel_type": hook["channel_type"],
        "target_date": br["target_date"],
        "http_status": http_status,
        "message": msg,
        "sent_at": sent_at,
    }


async def _enrich_briefing_with_ai(
    br: dict[str, Any],
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """在 Worker 后台任务中按需补全 LLM 盘前交易策略综述并重渲染 Markdown 归档（失败静默降级）。"""
    if br.get("ai_strategy"):
        return br
    try:
        from . import ai_intel

        strat = await ai_intel.generate_briefing_ai_strategy(br, data_dir=data_dir)
        if strat is not None:
            enriched = {**br, "ai_strategy": strat}
            enriched["markdown"] = render_briefing_markdown(enriched)
            await asyncio.to_thread(save_briefing_archive, enriched, data_dir=data_dir)
            _BRIEFING_CACHE.clear()
            return enriched
    except Exception as exc:
        log.warning("briefing AI enrichment skipped: %s", exc)
    return br


async def run_scheduled_briefings_once(*, now_cst: datetime | None = None, data_dir: Path | None = None) -> int:
    """检查到达每日推送时间窗且今日尚未发送的启用 Webhook，执行幂等推送。"""
    initialize(data_dir)
    now_dt = now_cst or datetime.now(CST)
    today_str = now_dt.date().isoformat()
    now_mins = now_dt.hour * 60 + now_dt.minute

    with _db(data_dir) as c:
        enabled_hooks = [
            dict(r)
            for r in c.execute("SELECT * FROM briefing_webhooks WHERE enabled = 1 ORDER BY id ASC").fetchall()
        ]
    due = []
    for h in enabled_hooks:
        if (h.get("last_sent_date") or "") == today_str:
            continue
        target_mins = int(h["push_hour"]) * 60 + int(h["push_minute"])
        # 允许 0..120 分钟内的补偿窗口，避免 08:01 重启漏发，同时防止午后新建通道误触发当日推送
        if 0 <= (now_mins - target_mins) <= 120:
            due.append(h)

    if not due:
        return 0

    br = await build_daily_briefing(data_dir=data_dir)
    br = await _enrich_briefing_with_ai(br, data_dir=data_dir)
    sent_count = 0
    for h in due:
        try:
            res = await send_webhook_briefing(h["id"], trigger_type="scheduled", scheduled_for=now_dt, briefing=br, data_dir=data_dir)
            if res["ok"]:
                sent_count += 1
        except Exception as exc:
            log.warning("scheduled briefing push failed for webhook %s: %s", h["id"], exc)
    return sent_count


async def ensure_daily_briefing_archived(*, now_cst: datetime | None = None, data_dir: Path | None = None) -> bool:
    """每日自动归档一份盘前交易晨报至 SQLite（即使未配置企业 Webhook 也持续沉淀 SEO 晨报专栏与 AI 策略综述）。"""
    initialize(data_dir)
    now_dt = now_cst or datetime.now(CST)
    today_str = now_dt.date().isoformat()
    latest = await asyncio.to_thread(list_briefing_archives, limit=1, data_dir=data_dir)
    if latest:
        last_updated = str(latest[0].get("updated_at") or "")
        # 当日 07:30 后已更新过一次归档则跳过，避免高频重算占用 Worker 内存
        if last_updated[:10] == today_str:
            return False
        if now_dt.hour < 7 or (now_dt.hour == 7 and now_dt.minute < 30):
            return False
    br = await build_daily_briefing(model="ensemble", data_dir=data_dir)
    br = await _enrich_briefing_with_ai(br, data_dir=data_dir)
    return bool(br.get("target_date"))


async def briefing_loop() -> None:
    """后台守护任务：每 60 秒检查一次北京时间 08:00 盘前晨报定时推送，并定期沉淀 AI 晨报归档与异常电价归因。"""
    import time as _time

    await asyncio.sleep(25.0)
    last_archive_attempt = 0.0
    while True:
        try:
            await run_scheduled_briefings_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("briefing_loop check skipped: %s", exc)

        now_mono = _time.monotonic()
        if now_mono - last_archive_attempt >= 1800.0:
            last_archive_attempt = now_mono
            try:
                await ensure_daily_briefing_archived()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("daily briefing archive skipped: %s", exc)
            try:
                from . import ai_intel

                await ai_intel.run_daily_anomaly_attributions(lookback_days=3, max_per_run=5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("daily anomaly attribution skipped: %s", exc)
        await asyncio.sleep(60.0)
