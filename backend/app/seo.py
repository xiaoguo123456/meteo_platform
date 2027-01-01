"""服务端渲染（SSR）SEO 垂直专栏、29 省电力现货电价行情页、每日盘前交易晨报归档、动态 Sitemap 与 IndexNow/百度主动推送。

设计原则：
1. 内存克制与低延迟：所有查询直接走只读 SQLite 聚合 + 已有内存缓存（如 storage_rank），SSR HTML 缓存有界（<= 96 条），绝不因爬虫触发重型计算；
2. 完整 HTML 语义化直出：真实日前/实时电价、峰谷价差、24h 分时汇总、近 14 日趋势、储能套利排行、每日盘前晨报全文与 JSON-LD 结构化数据全部直接渲染进初始 HTML；
3. 兼顾防爬边界：分省行情页输出 24 小时汇总与日均统计，原始 96 点明细与批量下载仍引导至登录/Token 开放接口；
4. 严格 XSS 转义、Canonical 301 规范化（统一末尾斜杠）、未知路径返回真实 404 消除 Soft-404。
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from .config import get_settings
from .grid import briefing as grid_briefing
from .price import arbitrage as price_arb
from .price import rules as price_rules
from .price import store as price_store

log = logging.getLogger("app.seo")
CST = timezone(timedelta(hours=8))

router = APIRouter(include_in_schema=False)

DEFAULT_PUBLIC_ORIGIN = "https://meteo.weishenai.cn"
# IndexNow 协议要求验证 Key 通过 https://<host>/<key>.txt 公开托管，本身是公开站点归属标识而非私密凭据；
# 仍支持通过环境变量 SEO_INDEXNOW_KEY 自定义覆盖。
DEFAULT_INDEXNOW_KEY = "9c4e7f2a8b1d4063a5e8f1c9b2d47a0e"
_INDEXNOW_KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,128}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 29 个省级/区域电力现货市场标准目录（与 price/fetcher.py AREAS 一一对应）
PROVINCE_CATALOG: tuple[dict[str, str], ...] = (
    {"code": "130000000001", "name": "河北南网", "slug": "hebei-nanwang", "region": "华北", "profile": "华北高负荷受端电网，光伏装机增速显著，午间低谷与晚峰供需切换明显。"},
    {"code": "140000000000", "name": "山西", "slug": "shanxi", "region": "华北", "profile": "全国最早转入正式运行的电力现货试点之一，煤电与风光外送大省，零价/低谷与晚高峰价差特征突出。"},
    {"code": "150000000000", "name": "蒙西", "slug": "mengxi", "region": "华北", "profile": "内蒙古西部独立电网，新能源装机占比高，大风时段现货价格波动剧烈。"},
    {"code": "150000000001", "name": "蒙东", "slug": "mengdong", "region": "东北", "profile": "内蒙古东部新能源富集外送区，受风电大发与跨区通道制约影响显著。"},
    {"code": "210000000000", "name": "辽宁", "slug": "liaoning", "region": "东北", "profile": "东北工业负荷中心与核电/风电大省，冬季供暖期调峰与现货峰谷特征鲜明。"},
    {"code": "220000000000", "name": "吉林", "slug": "jilin", "region": "东北", "profile": "东北陆上风电与光伏大省，大风季午间与夜间风电出力对出清电价扰动显著。"},
    {"code": "230000000000", "name": "黑龙江", "slug": "heilongjiang", "region": "东北", "profile": "高纬度风电与热电联产并存电网，冬季热电解耦时段价格弹性大。"},
    {"code": "310000000000", "name": "上海", "slug": "shanghai", "region": "华东", "profile": "典型特大型受端负荷中心，高度依赖外来电与气电调峰，冬夏尖峰负荷对价格敏感。"},
    {"code": "320000000000", "name": "江苏", "slug": "jiangsu", "region": "华东", "profile": "华东核心工业与海上风电、分布式光伏大省，电力现货流动性强，储能与虚拟电厂套利活跃。"},
    {"code": "330000000000", "name": "浙江", "slug": "zhejiang", "region": "华东", "profile": "工商业负荷密集且分布式光伏渗透率高，午间光伏鸭子曲线与晚峰爬坡价差明显。"},
    {"code": "340000000000", "name": "安徽", "slug": "anhui", "region": "华东", "profile": "长三角重要煤电与新能源基地，受皖电东送与省内光伏出力双重影响。"},
    {"code": "350000000000", "name": "福建", "slug": "fujian", "region": "华东", "profile": "沿海核电、海上风电与水电兼具，台风季与丰枯水期对现货出清曲线影响突出。"},
    {"code": "360000000000", "name": "江西", "slug": "jiangxi", "region": "华中", "profile": "华中受端特征明显，水电来水、外电受入与迎峰度夏负荷共同主导现货价格。"},
    {"code": "370000000000", "name": "山东", "slug": "shandong", "region": "华北", "profile": "全国现货市场代表省份，分布式光伏规模全国领先，午间深谷与负电价频发、独立储能套利典型。"},
    {"code": "410000000000", "name": "河南", "slug": "henan", "region": "华中", "profile": "中原人口与工业负荷大省，新能源装机快速扩张，午间光伏压低边际成本效应增强。"},
    {"code": "420000000000", "name": "湖北", "slug": "hubei", "region": "华中", "profile": "三峡及华中电网枢纽，水电来水丰枯与跨区外送对现货中枢影响显著。"},
    {"code": "430000000000", "name": "湖南", "slug": "hunan", "region": "华中", "profile": "华中季节性受端电网，冬夏极端气温驱动空调/采暖负荷尖峰特征突出。"},
    {"code": "440000000000", "name": "广东", "slug": "guangdong", "region": "华南", "profile": "南方区域电力现货核心枢纽，交易活跃度高、节点/统一结算机制成熟，气电与西电东送影响边际电价。"},
    {"code": "450000000000", "name": "广西", "slug": "guangxi", "region": "华南", "profile": "水电、核电与新能源多元并存，丰水期低价与枯水期火电顶峰价差明显。"},
    {"code": "460000000000", "name": "海南", "slug": "hainan", "region": "华南", "profile": "海岛型电网与热带负荷特征，气电、核电及光伏出力主导日内分时电价。"},
    {"code": "500000000000", "name": "重庆", "slug": "chongqing", "region": "西南", "profile": "西南重要受端直辖市，夏季高温负荷冲高与川渝水电互济深刻影响现货价格。"},
    {"code": "510000000000", "name": "四川", "slug": "sichuan", "region": "西南", "profile": "全国水电装机第一大省，丰水期低电价与枯水期供需偏紧形成鲜明季节切换。"},
    {"code": "520000000000", "name": "贵州", "slug": "guizhou", "region": "西南", "profile": "南方电网西电东送重要电源点，水火互济与风光并网共同塑造电价曲线。"},
    {"code": "530000000000", "name": "云南", "slug": "yunnan", "region": "西南", "profile": "高比例水电与光伏清洁能源大省，丰枯期电价差异及电解铝等工业负荷影响突出。"},
    {"code": "610000000000", "name": "陕西", "slug": "shaanxi", "region": "西北", "profile": "西北火电与陕北风光基地并重，外送直流通道检修及风光大发易引发价格波动。"},
    {"code": "620000000000", "name": "甘肃", "slug": "gansu", "region": "西北", "profile": "河西走廊风光大基地核心省份，新能源高渗透率带来显著午间低谷与跨时段套利空间。"},
    {"code": "630000000000", "name": "青海", "slug": "qinghai", "region": "西北", "profile": "全国清洁能源装机占比最高省份之一，光伏与黄河上游梯级水电协同特征鲜明。"},
    {"code": "640000000000", "name": "宁夏", "slug": "ningxia", "region": "西北", "profile": "西北新能源外送枢纽，风光装机密度高，直流外送曲线与省内消纳深度耦合。"},
    {"code": "650000000000", "name": "新疆", "slug": "xinjiang", "region": "西北", "profile": "疆电外送战略基地，由于时差因素光伏高峰偏晚（北京时间 14–16 时），电价峰谷节奏独具特色。"},
)

PROVINCE_BY_SLUG: dict[str, dict[str, str]] = {p["slug"]: p for p in PROVINCE_CATALOG}
PROVINCE_BY_CODE: dict[str, dict[str, str]] = {p["code"]: p for p in PROVINCE_CATALOG}
PROVINCE_BY_NAME: dict[str, dict[str, str]] = {p["name"]: p for p in PROVINCE_CATALOG}
REGION_ORDER: tuple[str, ...] = ("华北", "东北", "华东", "华中", "华南", "西南", "西北")

_SSR_CACHE: dict[tuple[Any, ...], str] = {}
_SSR_CACHE_MAX = 96


def clear_ssr_cache() -> None:
    _SSR_CACHE.clear()


def public_origin() -> str:
    raw = (get_settings().public_origin or "").strip().rstrip("/")
    if raw.startswith(("http://", "https://")):
        return raw
    return DEFAULT_PUBLIC_ORIGIN


def indexnow_key() -> str:
    raw = (os.getenv("SEO_INDEXNOW_KEY") or "").strip()
    if raw and _INDEXNOW_KEY_RE.fullmatch(raw):
        return raw
    return DEFAULT_INDEXNOW_KEY


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _json_ld(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("</", "<\\/")


def _fmt_price(v: float | None, decimals: int = 1) -> str:
    if v is None:
        return "—"
    return f"{v:.{decimals}f}"


def _fmt_clock(minutes: int | None) -> str:
    if minutes is None:
        return "—"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _cache_get(key: tuple[Any, ...]) -> str | None:
    return _SSR_CACHE.get(key)


def _cache_set(key: tuple[Any, ...], value: str) -> str:
    if len(_SSR_CACHE) >= _SSR_CACHE_MAX:
        _SSR_CACHE.clear()
    _SSR_CACHE[key] = value
    return value


def _province_slug_for(area_code: str = "", name: str = "") -> str | None:
    if area_code and area_code in PROVINCE_BY_CODE:
        return PROVINCE_BY_CODE[area_code]["slug"]
    if name and name in PROVINCE_BY_NAME:
        return PROVINCE_BY_NAME[name]["slug"]
    return None


def _render_shell(
    *,
    title: str,
    description: str,
    keywords: str,
    canonical_path: str,
    active_nav: str,
    cta_href: str,
    cta_label: str,
    body_html: str,
    seo_page_id: str,
    json_ld_items: list[dict[str, Any]],
    og_type: str = "website",
) -> str:
    origin = public_origin()
    canonical = f"{origin}{canonical_path}"
    nav_links = (
        ("/power-forecast/", "功率预测", "power-forecast"),
        ("/spot-price/", "现货电价", "spot-price"),
        ("/spot-rules/", "现货规则", "spot-rules"),
        ("/vpp-storage/", "储能套利", "vpp-storage"),
        ("/trading-briefing/", "交易晨报", "trading-briefing"),
        ("/weather-api/", "城市天气", "weather-api"),
        ("/warnings/", "气象预警", "warnings"),
        ("/nwp-api/", "数值预报", "nwp-api"),
        ("/ai-skill/", "AI 接入", "ai-skill"),
    )
    nav_html = "\n        ".join(
        f'<a href="{href}"{" class=\"active\"" if key == active_nav else ""}>{label}</a>'
        for href, label, key in nav_links
    )
    ld_scripts = "\n  ".join(
        f'<script type="application/ld+json">{_json_ld(item)}</script>'
        for item in json_ld_items
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_esc(title)}</title>
  <meta name="description" content="{_esc(description)}" />
  <meta name="keywords" content="{_esc(keywords)}" />
  <link rel="canonical" href="{_esc(canonical)}" />
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <link rel="stylesheet" href="/seo.css" />
  <meta property="og:type" content="{_esc(og_type)}" />
  <meta property="og:site_name" content="晴川观象" />
  <meta property="og:title" content="{_esc(title)}" />
  <meta property="og:description" content="{_esc(description)}" />
  <meta property="og:url" content="{_esc(canonical)}" />
  <meta property="og:image" content="{_esc(origin)}/og-cover.jpg" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="{_esc(title)}" />
  <meta name="twitter:description" content="{_esc(description)}" />
  <meta name="twitter:image" content="{_esc(origin)}/og-cover.jpg" />
  {ld_scripts}
</head>
<body>
  <header class="seo-header">
    <div class="seo-header-inner">
      <a class="seo-brand" href="/"><img src="/favicon.svg" alt="晴川观象" />晴川观象</a>
      <nav class="seo-nav" aria-label="栏目导航">
        {nav_html}
      </nav>
      <a class="seo-cta-sm" href="{_esc(cta_href)}">{_esc(cta_label)}</a>
    </div>
  </header>

  <main class="seo-main">
{body_html}
  </main>

  <footer class="seo-footer">
    <div class="seo-footer-inner">
      <div class="seo-footer-brand">
        <strong>晴川观象</strong>
        <span>meteo.weishenai.cn</span>
      </div>
      <div class="seo-footer-links">
        <a href="/">全球态势</a>
        <a href="/power-forecast/">功率预测</a>
        <a href="/spot-price/">现货电价</a>
        <a href="/spot-rules/">现货规则</a>
        <a href="/vpp-storage/">储能套利</a>
        <a href="/trading-briefing/">交易晨报</a>
        <a href="/weather-api/">城市天气 API</a>
        <a href="/warnings/">气象预警 API</a>
        <a href="/nwp-api/">数值预报 / ERA5</a>
        <a href="/ai-skill/">AI Skill / MCP</a>
        <a href="/#observation">葵花卫星</a>
        <a href="/#vpp">虚拟电厂</a>
        <a href="/llms.txt">llms.txt</a>
      </div>
    </div>
  </footer>

  <script src="/seo-track.js" data-seo-page="{_esc(seo_page_id)}" defer></script>
</body>
</html>
"""


# ── 数据查询（严格只读 SQLite 聚合 + 内存缓存复用） ────────────────────────────────


def _summarize_slots(rows: list[Any]) -> dict[str, Any]:
    """根据 clear_price_curve 的单日明细计算时长加权日前/实时均价、最高/最低、峰谷价差与负价时长。"""
    if not rows:
        return {
            "da_avg": None,
            "rt_avg": None,
            "da_max": None,
            "da_max_time": None,
            "da_min": None,
            "da_min_time": None,
            "spread": None,
            "neg_hours": 0.0,
            "points": 0,
            "hourly": [],
        }

    da_sum = da_w = 0.0
    rt_sum = rt_w = 0.0
    da_max = da_min = None
    da_max_end = da_min_end = None
    neg_mins = 0
    hourly_da_sum = [0.0] * 24
    hourly_da_w = [0.0] * 24
    hourly_rt_sum = [0.0] * 24
    hourly_rt_w = [0.0] * 24

    prev_end = 0
    for r in rows:
        end = int(r["slot_end"])
        if end <= prev_end or end > 1440:
            continue
        start = prev_end
        prev_end = end
        dur = end - start
        da = r["day_ahead"]
        rt = r["real_time"]
        hour_idx = min(23, max(0, start // 60))
        if da is not None:
            v = float(da)
            da_sum += v * dur
            da_w += dur
            hourly_da_sum[hour_idx] += v * dur
            hourly_da_w[hour_idx] += dur
            if da_max is None or v > da_max:
                da_max = v
                da_max_end = end
            if da_min is None or v < da_min:
                da_min = v
                da_min_end = end
            if v < 0:
                neg_mins += dur
        if rt is not None:
            rv = float(rt)
            rt_sum += rv * dur
            rt_w += dur
            hourly_rt_sum[hour_idx] += rv * dur
            hourly_rt_w[hour_idx] += dur

    da_avg = round(da_sum / da_w, 1) if da_w > 0 else None
    rt_avg = round(rt_sum / rt_w, 1) if rt_w > 0 else None
    spread = round(da_max - da_min, 1) if (da_max is not None and da_min is not None) else None
    hourly = []
    for h in range(24):
        if hourly_da_w[h] > 0 or hourly_rt_w[h] > 0:
            hourly.append(
                {
                    "hour": f"{h:02d}:00–{h + 1:02d}:00",
                    "da": round(hourly_da_sum[h] / hourly_da_w[h], 1) if hourly_da_w[h] > 0 else None,
                    "rt": round(hourly_rt_sum[h] / hourly_rt_w[h], 1) if hourly_rt_w[h] > 0 else None,
                }
            )
    return {
        "da_avg": da_avg,
        "rt_avg": rt_avg,
        "da_max": round(da_max, 1) if da_max is not None else None,
        "da_max_time": _fmt_clock(da_max_end),
        "da_min": round(da_min, 1) if da_min is not None else None,
        "da_min_time": _fmt_clock(da_min_end),
        "spread": spread,
        "neg_hours": round(neg_mins / 60.0, 2),
        "points": len(rows),
        "hourly": hourly,
    }


def _query_spot_overview_data() -> dict[str, Any]:
    """查询最新交易日全国 29 省现货电价概览（纯 SQLite 只读，毫秒级）。"""
    price_store.initialize()
    with price_store.db() as c:
        latest_curve_date = c.execute("SELECT MAX(trade_date) FROM clear_price_curve").fetchone()[0]
        latest_avg_date = c.execute(
            "SELECT MAX(info_date) FROM province_average WHERE average_price IS NOT NULL"
        ).fetchone()[0]
        latest_date = max(d for d in (latest_curve_date, latest_avg_date) if d) if (latest_curve_date or latest_avg_date) else None
        total_days = int(
            c.execute(
                """SELECT COUNT(*) FROM (
                     SELECT DISTINCT trade_date AS d FROM clear_price_curve
                     UNION
                     SELECT DISTINCT info_date AS d FROM province_average WHERE average_price IS NOT NULL
                   )"""
            ).fetchone()[0]
        )

        # 每省最新日期（供 Sitemap 与无当日数据时回退展示）
        prov_latest_rows = c.execute(
            "SELECT area_code, MAX(trade_date) AS d FROM clear_price_curve WHERE day_ahead IS NOT NULL OR real_time IS NOT NULL GROUP BY area_code"
        ).fetchall()
        prov_latest = {r["area_code"]: r["d"] for r in prov_latest_rows}

        curve_by_code: dict[str, list[Any]] = {}
        avg_by_code: dict[str, dict[str, Any]] = {}
        if latest_date:
            for r in c.execute(
                "SELECT area_code, slot_end, day_ahead, real_time FROM clear_price_curve WHERE trade_date=? ORDER BY area_code, slot_end",
                (latest_date,),
            ).fetchall():
                curve_by_code.setdefault(r["area_code"], []).append(r)
            for r in c.execute(
                """SELECT area_code, area_name, price_type, average_price, solar_mechanism_price, wind_mechanism_price
                   FROM province_average WHERE info_date=?""",
                (latest_date,),
            ).fetchall():
                item = avg_by_code.setdefault(
                    r["area_code"],
                    {
                        "day_ahead": None,
                        "real_time": None,
                        "solar_mechanism_price": r["solar_mechanism_price"],
                        "wind_mechanism_price": r["wind_mechanism_price"],
                    },
                )
                if r["average_price"] is not None:
                    item[r["price_type"]] = round(float(r["average_price"]), 1)
                if r["solar_mechanism_price"] is not None:
                    item["solar_mechanism_price"] = round(float(r["solar_mechanism_price"]), 1)
                if r["wind_mechanism_price"] is not None:
                    item["wind_mechanism_price"] = round(float(r["wind_mechanism_price"]), 1)

    rows_out: list[dict[str, Any]] = []
    for meta in PROVINCE_CATALOG:
        code = meta["code"]
        curve_sum = _summarize_slots(curve_by_code.get(code, []))
        avg_row = avg_by_code.get(code, {})
        da_avg = curve_sum["da_avg"] if curve_sum["da_avg"] is not None else avg_row.get("day_ahead")
        rt_avg = curve_sum["rt_avg"] if curve_sum["rt_avg"] is not None else avg_row.get("real_time")
        rows_out.append(
            {
                **meta,
                "latest_date": prov_latest.get(code) or latest_date,
                "da_avg": da_avg,
                "rt_avg": rt_avg,
                "da_max": curve_sum["da_max"],
                "da_min": curve_sum["da_min"],
                "spread": curve_sum["spread"],
                "neg_hours": curve_sum["neg_hours"],
                "solar_mech": avg_row.get("solar_mechanism_price"),
                "wind_mech": avg_row.get("wind_mechanism_price"),
            }
        )

    rows_out.sort(key=lambda x: (x["spread"] is None, -(x["spread"] or 0.0), x["da_avg"] is None, -(x["da_avg"] or 0.0)))
    return {
        "latest_date": latest_date,
        "total_days": total_days,
        "provinces": rows_out,
        "prov_latest": prov_latest,
    }


def _query_province_detail_data(meta: dict[str, str]) -> dict[str, Any]:
    """查询单省最新交易日 24 小时汇总与近 14 个交易日历史出清统计。"""
    code = meta["code"]
    price_store.initialize()
    with price_store.db() as c:
        curve_dates = [
            r[0]
            for r in c.execute(
                "SELECT DISTINCT trade_date FROM clear_price_curve WHERE area_code=? AND (day_ahead IS NOT NULL OR real_time IS NOT NULL) ORDER BY trade_date DESC LIMIT 14",
                (code,),
            ).fetchall()
        ]
        avg_dates = [
            r[0]
            for r in c.execute(
                "SELECT DISTINCT info_date FROM province_average WHERE area_code=? AND average_price IS NOT NULL ORDER BY info_date DESC LIMIT 14",
                (code,),
            ).fetchall()
        ]
        recent_dates = sorted(set(curve_dates) | set(avg_dates), reverse=True)[:14]
        latest_date = recent_dates[0] if recent_dates else None

        history: list[dict[str, Any]] = []
        latest_summary = _summarize_slots([])
        latest_mech: dict[str, float | None] = {"solar": None, "wind": None}

        if recent_dates:
            placeholders = ",".join("?" for _ in recent_dates)
            c_rows = c.execute(
                f"SELECT trade_date, slot_end, day_ahead, real_time FROM clear_price_curve WHERE area_code=? AND trade_date IN ({placeholders}) ORDER BY trade_date DESC, slot_end ASC",
                [code, *recent_dates],
            ).fetchall()
            a_rows = c.execute(
                f"SELECT info_date, price_type, average_price, solar_mechanism_price, wind_mechanism_price FROM province_average WHERE area_code=? AND info_date IN ({placeholders})",
                [code, *recent_dates],
            ).fetchall()

            by_date_slots: dict[str, list[Any]] = {}
            for r in c_rows:
                by_date_slots.setdefault(r["trade_date"], []).append(r)

            by_date_avg: dict[str, dict[str, Any]] = {}
            for r in a_rows:
                d_entry = by_date_avg.setdefault(r["info_date"], {"day_ahead": None, "real_time": None, "solar": None, "wind": None})
                if r["average_price"] is not None:
                    d_entry[r["price_type"]] = round(float(r["average_price"]), 1)
                if r["solar_mechanism_price"] is not None:
                    d_entry["solar"] = round(float(r["solar_mechanism_price"]), 1)
                if r["wind_mechanism_price"] is not None:
                    d_entry["wind"] = round(float(r["wind_mechanism_price"]), 1)

            for idx, d in enumerate(recent_dates):
                s = _summarize_slots(by_date_slots.get(d, []))
                av = by_date_avg.get(d, {})
                da_avg = s["da_avg"] if s["da_avg"] is not None else av.get("day_ahead")
                rt_avg = s["rt_avg"] if s["rt_avg"] is not None else av.get("real_time")
                if idx == 0:
                    latest_summary = {**s, "da_avg": da_avg, "rt_avg": rt_avg}
                    latest_mech = {"solar": av.get("solar"), "wind": av.get("wind")}
                history.append(
                    {
                        "date": d,
                        "da_avg": da_avg,
                        "rt_avg": rt_avg,
                        "da_max": s["da_max"],
                        "da_min": s["da_min"],
                        "spread": s["spread"],
                        "neg_hours": s["neg_hours"],
                    }
                )

    return {
        "latest_date": latest_date,
        "latest": latest_summary,
        "mechanism": latest_mech,
        "history": history,
    }


def _safe_storage_rank(days: int = 30) -> dict[str, Any]:
    """安全复用 storage_rank 缓存，空库或异常时优雅回退为空结构。"""
    try:
        return price_arb.storage_rank(days=days)
    except Exception as exc:
        log.warning("seo storage_rank fallback: %s", exc)
        return {"window": {}, "summary": {}, "items": []}


def _render_province_grid(active_slug: str = "", base_path: str = "/spot-price") -> str:
    blocks: list[str] = []
    for region in REGION_ORDER:
        provs = [p for p in PROVINCE_CATALOG if p["region"] == region]
        pills = "".join(
            f'<a class="seo-prov-pill{" active" if p["slug"] == active_slug else ""}" href="{base_path}/{p["slug"]}/">{_esc(p["name"])}</a>'
            for p in provs
        )
        blocks.append(f'<div class="seo-region-row"><span class="seo-region-tag">{_esc(region)}</span><div class="seo-prov-pills">{pills}</div></div>')
    return "\n".join(blocks)


# ── 1. /spot-price/ （中国 29 省电力现货电价查询总览） ──────────────────────────────


@router.get("/spot-price")
def seo_spot_price_redirect() -> RedirectResponse:
    return RedirectResponse("/spot-price/", status_code=301)


@router.get("/spot-price/", response_class=HTMLResponse)
def seo_spot_price_index() -> HTMLResponse:
    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("spot-price-index", price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    data = _query_spot_overview_data()
    rank_data = _safe_storage_rank(days=30)
    latest_date = data["latest_date"] or today_str
    total_days = data["total_days"]
    provs = data["provinces"]
    active_provs = [p for p in provs if p["da_avg"] is not None]
    max_spread_prov = max((p for p in provs if p["spread"] is not None), key=lambda p: p["spread"], default=None)
    neg_provs = [p for p in provs if (p["neg_hours"] or 0) > 0]
    rank_items = [i for i in (rank_data.get("items") or []) if i.get("status") == "ok"][:8]

    table_rows = []
    for p in provs:
        neg_badge = f' <span class="seo-tag-neg">负价 {p["neg_hours"]:.1f}h</span>' if (p["neg_hours"] or 0) > 0 else ""
        table_rows.append(
            f"<tr>"
            f'<td><a href="/spot-price/{p["slug"]}/"><strong>{_esc(p["name"])}</strong></a>{neg_badge}</td>'
            f'<td>{_esc(p["region"])}</td>'
            f'<td class="num">{_fmt_price(p["da_avg"])}</td>'
            f'<td class="num">{_fmt_price(p["rt_avg"])}</td>'
            f'<td class="num">{_fmt_price(p["da_min"])} ～ {_fmt_price(p["da_max"])}</td>'
            f'<td class="num"><strong>{_fmt_price(p["spread"])}</strong></td>'
            f'<td class="num">{_fmt_price(p["solar_mech"])} / {_fmt_price(p["wind_mech"])}</td>'
            f'<td><a href="/#price?area={_esc(p["code"])}">分时曲线 →</a></td>'
            f"</tr>"
        )
    table_body = "\n            ".join(table_rows)

    rank_rows = []
    for it in rank_items:
        slug = _province_slug_for(it["area_code"], it["name"])
        name_html = f'<a href="/spot-price/{slug}/"><strong>{_esc(it["name"])}</strong></a>' if slug else f'<strong>{_esc(it["name"])}</strong>'
        payback = f'{it["payback_years"]:.1f} 年' if it.get("payback_years") else "—"
        ann_wan = f'{it["annual_profit_per_mw"] / 10000:.1f} 万' if it.get("annual_profit_per_mw") is not None else "—"
        rank_rows.append(
            f"<tr>"
            f'<td>#{it["rank"]}</td>'
            f"<td>{name_html}</td>"
            f'<td class="num">{_fmt_price(it.get("avg_spread"))} 元/MWh</td>'
            f'<td class="num"><strong>{ann_wan}</strong></td>'
            f'<td class="num">{payback}</td>'
            f"</tr>"
        )
    rank_section = (
        f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>近 30 日独立储能现货套利收益 Top {len(rank_rows)}（10MW/20MWh · RTE 85%）</h2>
        <a href="/vpp-storage/">查看完整 29 省储能套利测算与排行 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead>
            <tr><th>排名</th><th>交易区</th><th class="num">平均峰谷价差</th><th class="num">年化净利 / MW</th><th class="num">静态回本周期</th></tr>
          </thead>
          <tbody>
            {"".join(rank_rows)}
          </tbody>
        </table>
      </div>
    </section>"""
        if rank_rows
        else ""
    )

    max_spread_text = (
        f'{_esc(max_spread_prov["name"])} {_fmt_price(max_spread_prov["spread"])}'
        if max_spread_prov
        else "实时更新"
    )
    neg_stat_text = f"{len(neg_provs)} 省出现负价" if neg_provs else "暂未触发负价"

    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><span>29 省电力现货电价</span></div>

    <section class="seo-hero">
      <span class="seo-badge">29 省电力现货行情</span>
      <h1>中国 29 省电力现货电价查询（{_esc(latest_date)} 日前与实时出清行情）</h1>
      <p>每日同步并历史留存全国 29 个省级/区域电网的日前与实时出清电价（元/MWh）、峰谷价差、负电价时长与光伏/风电机制价，联动四模式新能源出力预测及独立储能套利测算。</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#price">打开现货电价看板</a>
        <a class="btn-secondary" href="/#price?tab=forecast">明日日前电价预测</a>
        <a class="btn-secondary" href="/trading-briefing/">今日盘前交易晨报</a>
      </div>
    </section>

    <section class="seo-stats" aria-label="核心行情指标">
      <div class="seo-stat"><strong>29 省/区</strong><span>全国电力现货行情覆盖</span></div>
      <div class="seo-stat"><strong>{_esc(latest_date)}</strong><span>最新交易日 · 留存 {total_days} 天</span></div>
      <div class="seo-stat"><strong>{max_spread_text}</strong><span>当日最大日前峰谷价差（元/MWh）</span></div>
      <div class="seo-stat"><strong>{len(active_provs)} / 29</strong><span>已发布均价（{neg_stat_text}）</span></div>
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>按省份查看分时行情与近 14 日走势</h2>
        <a href="/#grid-map">进入全国电力全景图 →</a>
      </div>
      {_render_province_grid()}
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>{_esc(latest_date)} 全国 29 省日前 / 实时出清均价与峰谷价差</h2>
        <a href="/#price?tab=compare">跨省电价曲线对比 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead>
            <tr>
              <th>省份 / 交易区</th>
              <th>区域</th>
              <th class="num">日前均价</th>
              <th class="num">实时均价</th>
              <th class="num">日前谷 / 峰</th>
              <th class="num">峰谷价差</th>
              <th class="num">光伏 / 风电机制价</th>
              <th>交互看板</th>
            </tr>
          </thead>
          <tbody>
            {table_body}
          </tbody>
        </table>
      </div>
      <p class="seo-footnote">单位：元/MWh（除以 1000 即为元/kWh）。点击省份名称进入单省 24 小时分时汇总与近 14 日趋势页。</p>
    </section>
{rank_section}

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>API 与 CLI 调用示例</h2>
        <a href="/#api-ai">获取个人 API Token →</a>
      </div>
      <pre><code># 查询指定省份最新交易日日前 / 实时出清电价与峰谷价差
curl -sG "{_esc(public_origin())}/api/v1/meteo/spot-price" \\
  --data-urlencode "province=山西" \\
  -H "Authorization: Bearer qc_live_YOUR_TOKEN"

# 使用 qc-meteo 命令行直接导出 CSV
pip install qc-meteo
qc-meteo spot-price --province 山东 --format csv --output shandong_spot.csv</code></pre>
    </section>

    <section class="seo-section seo-faq">
      <h2>常见问题</h2>
      <details open>
        <summary>晴川观象的电力现货电价覆盖哪些省份？包含哪些指标？</summary>
        <p>覆盖河北南网、山西、蒙西、蒙东、辽宁、吉林、黑龙江、上海、江苏、浙江、安徽、福建、江西、山东、河南、湖北、湖南、广东、广西、海南、重庆、四川、贵州、云南、陕西、甘肃、青海、宁夏、新疆共 29 个省级/区域电网，包含日前与实时分时出清曲线、日均价、峰谷极值、峰谷价差、负电价时长以及光伏/风电机制价。</p>
      </details>
      <details>
        <summary>如何在平台上结合气象与新能源出力做日前电价预测和交易复盘？</summary>
        <p>进入 <a href="/#price">现货电价看板</a> 后可开启「单省三轨联动（电价 × 出力 × 气象）」，同屏对比 96 点电价曲线、风光预测出力与 ECMWF/GFS/GRAPES 气象要素；也可切换至「日前电价预测与储能计划」或每日阅读 <a href="/trading-briefing/">08:00 盘前交易晨报</a>。</p>
      </details>
      <details>
        <summary>现货电价单位 元/MWh 如何换算为每度电价格？</summary>
        <p>1 MWh = 1,000 kWh（千瓦时，即 1,000 度电）。例如出清电价 320 元/MWh 折合 0.32 元/度；负电价 -50 元/MWh 表示新能源大发或调峰困难时段发电侧需向市场支付 0.05 元/度。</p>
      </details>
    </section>

    <section class="seo-bottom-cta">
      <div>
        <h2>进入交互看板，同屏联动电价、风光出力与储能套利</h2>
        <p>支持 96 点曲线缩放、历史日期回看、四模式电价 P10/P50/P90 区间预测与独立储能报价模拟。</p>
      </div>
      <div class="seo-actions">
        <a class="btn-primary" href="/#price">打开现货电价看板</a>
        <a class="btn-secondary" href="/vpp-storage/">储能套利排行</a>
      </div>
    </section>"""

    origin = public_origin()
    title = f"中国 29 省电力现货电价查询（{latest_date} 日前/实时出清均价与峰谷价差）— 晴川观象"
    desc = (
        f"免费查询中国 29 个省级/区域电网 {latest_date} 电力现货日前与实时出清电价（元/MWh）、峰谷价差、负电价时长及光伏/风电机制价，"
        f"覆盖山西、山东、江苏、广东、甘肃、蒙西等省份，配套明日电价预测、独立储能套利排行与免费现货电价 API。"
    )
    keywords = "电力现货电价查询,电力交易,日前电价,实时电价,峰谷价差,负电价查询,山西现货电价,山东现货电价,江苏现货电价,广东现货电价,电力现货API,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "中国 29 省电力现货日前与实时出清电价行情数据集",
            "url": f"{origin}/spot-price/",
            "description": desc,
            "temporalCoverage": f"2026/{latest_date}",
            "spatialCoverage": {"@type": "Place", "name": "中国 29 个省级及区域电力现货市场"},
            "creator": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
            "license": "https://creativecommons.org/licenses/by/4.0/",
        },
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "晴川观象的电力现货电价覆盖哪些省份？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": "覆盖山西、山东、江苏、广东、浙江、甘肃、蒙西、蒙东、河北南网、四川、新疆、福建、安徽等全国 29 个省级/区域电网的日前与实时出清电价、峰谷价差与负电价时长。",
                    },
                },
                {
                    "@type": "Question",
                    "name": "电力现货电价支持免费 API 调用和 CSV 导出吗？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": "支持。注册账号免费领取个人 API Token 后即可调用 GET /api/v1/meteo/spot-price，或使用 qc-meteo CLI 一键导出 CSV，也支持 Remote MCP 接入 AI Agent。",
                    },
                },
            ],
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path="/spot-price/",
        active_nav="spot-price",
        cta_href="/#price",
        cta_label="现货看板",
        body_html=body_html,
        seo_page_id="seo-spot-price",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


# ── 2. /spot-price/{slug}/ （29 省单省电力现货电价详情页） ────────────────────────


@router.get("/spot-price/{slug}")
def seo_spot_price_province_redirect(slug: str):
    clean = slug.strip().lower()
    if clean not in PROVINCE_BY_SLUG:
        raise HTTPException(status_code=404, detail="未找到对应的省级现货市场")
    return RedirectResponse(f"/spot-price/{clean}/", status_code=301)


@router.get("/spot-price/{slug}/", response_class=HTMLResponse)
def seo_spot_price_province(slug: str) -> HTMLResponse:
    clean = slug.strip().lower()
    meta = PROVINCE_BY_SLUG.get(clean)
    if not meta:
        raise HTTPException(status_code=404, detail="未找到对应的省级现货市场")

    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("spot-price-prov", clean, price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    detail = _query_province_detail_data(meta)
    rank_data = _safe_storage_rank(days=30)
    rank_item = next((i for i in (rank_data.get("items") or []) if i.get("area_code") == meta["code"]), None)

    name = meta["name"]
    region = meta["region"]
    code = meta["code"]
    latest_date = detail["latest_date"] or today_str
    latest = detail["latest"]
    mech = detail["mechanism"]
    history = detail["history"]

    hourly_rows = []
    for h in latest.get("hourly") or []:
        da_cls = ' class="num neg"' if (h["da"] is not None and h["da"] < 0) else ' class="num"'
        rt_cls = ' class="num neg"' if (h["rt"] is not None and h["rt"] < 0) else ' class="num"'
        hourly_rows.append(
            f'<tr><td>{_esc(h["hour"])}</td><td{da_cls}>{_fmt_price(h["da"])}</td><td{rt_cls}>{_fmt_price(h["rt"])}</td></tr>'
        )
    if len(hourly_rows) > 12:
        mid = (len(hourly_rows) + 1) // 2
        hourly_body = f"""      <div class="seo-hourly-grid">
        <div class="seo-table-wrap">
          <table class="seo-table seo-table-compact">
            <thead><tr><th>时段（北京时间）</th><th class="num">日前均价</th><th class="num">实时均价</th></tr></thead>
            <tbody>{"".join(hourly_rows[:mid])}</tbody>
          </table>
        </div>
        <div class="seo-table-wrap">
          <table class="seo-table seo-table-compact">
            <thead><tr><th>时段（北京时间）</th><th class="num">日前均价</th><th class="num">实时均价</th></tr></thead>
            <tbody>{"".join(hourly_rows[mid:])}</tbody>
          </table>
        </div>
      </div>"""
    else:
        hourly_body = f"""      <div class="seo-table-wrap">
        <table class="seo-table seo-table-compact">
          <thead><tr><th>时段（北京时间）</th><th class="num">日前均价</th><th class="num">实时均价</th></tr></thead>
          <tbody>{"".join(hourly_rows)}</tbody>
        </table>
      </div>"""

    hourly_section = (
        f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>{_esc(name)} {_esc(latest_date)} 24 小时分时出清电价（元/MWh）</h2>
        <a href="/#price?area={_esc(code)}">查看完整 96 点交互曲线 →</a>
      </div>
{hourly_body}
    </section>"""
        if hourly_rows
        else f"""
    <section class="seo-section">
      <h2>{_esc(name)}分时出清曲线</h2>
      <p>当前交易日暂无完整分时明细曲线，可查看下方近 14 日均价记录，或进入 <a href="/#price?area={_esc(code)}">现货电价看板</a> 切换历史交易日。</p>
    </section>"""
    )

    hist_rows = []
    for row in history:
        neg_txt = f'{row["neg_hours"]:.1f}h' if (row["neg_hours"] or 0) > 0 else "0"
        hist_rows.append(
            f"<tr>"
            f'<td>{_esc(row["date"])}</td>'
            f'<td class="num">{_fmt_price(row["da_avg"])}</td>'
            f'<td class="num">{_fmt_price(row["rt_avg"])}</td>'
            f'<td class="num">{_fmt_price(row["da_min"])}</td>'
            f'<td class="num">{_fmt_price(row["da_max"])}</td>'
            f'<td class="num"><strong>{_fmt_price(row["spread"])}</strong></td>'
            f'<td class="num">{neg_txt}</td>'
            f"</tr>"
        )
    history_section = (
        f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>{_esc(name)}近 {len(hist_rows)} 个交易日出清趋势</h2>
        <a href="/#price?area={_esc(code)}">打开历史日历 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead>
            <tr><th>交易日</th><th class="num">日前均价</th><th class="num">实时均价</th><th class="num">日前最低</th><th class="num">日前最高</th><th class="num">峰谷价差</th><th class="num">负价时长</th></tr>
          </thead>
          <tbody>{"".join(hist_rows)}</tbody>
        </table>
      </div>
    </section>"""
        if hist_rows
        else ""
    )

    if rank_item and rank_item.get("status") == "ok":
        ann_wan = f'{rank_item["annual_profit_per_mw"] / 10000:.1f} 万元/MW'
        daily_wan = f'{rank_item["daily_profit"] / 10000:.2f} 万元/日' if rank_item.get("daily_profit") is not None else "—"
        payback = f'{rank_item["payback_years"]:.1f} 年' if rank_item.get("payback_years") else "—"
        storage_card = f"""
    <section class="seo-live-card" aria-label="{_esc(name)}独立储能套利基准">
      <div class="seo-live-head">
        <h2 class="seo-live-title"><span class="seo-live-dot" aria-hidden="true"></span>{_esc(name)}独立储能现货套利（近 {rank_item["valid_days"]} 日 · 全国 #{rank_item["rank"]}）</h2>
        <a href="/#vpp" style="font-size:13.5px;font-weight:500;">自定义装机与报价策略 →</a>
      </div>
      <div class="seo-live-pills">
        <span class="seo-live-pill blue">10MW / 20MWh · RTE 85%</span>
        <span class="seo-live-pill">30 日均峰谷价差：{_fmt_price(rank_item.get("avg_spread"))} 元/MWh</span>
        <span class="seo-live-pill">日均净利：{daily_wan}</span>
        <span class="seo-live-pill">年化净利：{ann_wan}</span>
        <span class="seo-live-pill">静态回本：{payback}</span>
      </div>
      <p class="seo-live-meta">{_esc(meta["profile"])}</p>
    </section>"""
    else:
        storage_card = f"""
    <section class="seo-live-card">
      <div class="seo-live-head">
        <h2 class="seo-live-title">{_esc(name)}电力现货市场特征（{_esc(region)}电网）</h2>
        <a href="/vpp-storage/" style="font-size:13.5px;font-weight:500;">查看全国储能套利排行 →</a>
      </div>
      <p class="seo-live-meta">{_esc(meta["profile"])}</p>
    </section>"""

    mech_note = ""
    if mech.get("solar") is not None or mech.get("wind") is not None:
        mech_note = f'，参考机制价：光伏 {_fmt_price(mech.get("solar"))} 元/MWh、风电 {_fmt_price(mech.get("wind"))} 元/MWh'

    neg_val = latest.get("neg_hours") or 0.0
    neg_summary = f"{neg_val:.1f} 小时" if neg_val > 0 else "0 小时"

    rule_item = price_rules.get_rule(code)
    rule_summary_card = ""
    if rule_item:
        rs = rule_item["spot"]
        rm = rule_item["mech_136"]
        rst = rule_item["storage_114"]
        cap_suffix = "·参考" if rst.get("policy_status") == "national_default" else ""
        cap_txt = (
            f'{rst["discharge_comp_yuan_mwh"]:.0f} 元/MWh 放电量补偿'
            if rst["policy_mode"] == "discharge_energy"
            else f'{rst["capacity_base_yuan_kw_yr"]:.0f} 元/kW·年（{rst["peak_hours"]:.0f}h折算{cap_suffix}）'
        )
        inc_txt = (
            "增量暂不竞价"
            if rm["inc_solar_ref"] is None and rm["inc_wind_ref"] is None
            else f'光 {_fmt_price(rm["inc_solar_ref"])} / 风 {_fmt_price(rm["inc_wind_ref"])} 元/MWh'
        )
        rule_summary_card = f"""
    <section class="seo-live-card" aria-label="{_esc(name)}现货规则与136/114要点">
      <div class="seo-live-head">
        <h2 class="seo-live-title">{_esc(name)}交易规则与 136 / 114 号文速览</h2>
        <a href="/spot-rules/{_esc(clean)}/" style="font-size:13.5px;font-weight:500;">完整规则与 3 秒测算 →</a>
      </div>
      <div class="seo-live-pills">
        <span class="seo-live-pill blue">{_esc(rs["stage"])}</span>
        <span class="seo-live-pill">申报截止：{_esc(rs["da_cutoff"])}</span>
        <span class="seo-live-pill">出清限价：{rs["clear_floor"]:.0f} ~ {rs["clear_ceiling"]:.0f} 元/MWh</span>
        <span class="seo-live-pill">136 存量：{rm["stock_price"]:.1f} · {inc_txt}</span>
        <span class="seo-live-pill">114 储能：{cap_txt}</span>
      </div>
    </section>"""

    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><a href="/spot-price/">29 省现货电价</a><span>/</span><span>{_esc(name)}</span></div>

    <section class="seo-hero">
      <span class="seo-badge">{_esc(region)}电网 · {_esc(latest_date)}</span>
      <h1>{_esc(name)}电力现货电价查询（{_esc(latest_date)} 日前与实时出清行情）</h1>
      <p>实时跟踪{_esc(name)}电力现货日前与实时出清电价、日内峰谷价差及负电价时段{mech_note}，联动{_esc(region)}区域新能源出力预测与独立储能套利测算。</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#price?area={_esc(code)}">打开{_esc(name)} 96 点交互曲线</a>
        <a class="btn-secondary" href="/spot-rules/{_esc(clean)}/">{_esc(name)}规则与 136/114 测算</a>
        <a class="btn-secondary" href="/#vpp">测算储能收益</a>
      </div>
    </section>

    <section class="seo-stats" aria-label="{_esc(name)}核心出清指标">
      <div class="seo-stat"><strong>{_fmt_price(latest.get("da_avg"))}</strong><span>日前均价（元/MWh）</span></div>
      <div class="seo-stat"><strong>{_fmt_price(latest.get("rt_avg"))}</strong><span>实时均价（元/MWh）</span></div>
      <div class="seo-stat"><strong>{_fmt_price(latest.get("spread"))}</strong><span>日前峰谷价差（元/MWh）</span></div>
      <div class="seo-stat"><strong>{_fmt_price(latest.get("da_min"))} / {_fmt_price(latest.get("da_max"))}</strong><span>谷 {_esc(latest.get("da_min_time"))} · 峰 {_esc(latest.get("da_max_time"))} · 负价 {neg_summary}</span></div>
    </section>
{storage_card}
{rule_summary_card}
{hourly_section}
{history_section}

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>API 拉取{_esc(name)}电力现货电价</h2>
        <a href="/#api-ai">获取个人 API Token →</a>
      </div>
      <pre><code>curl -sG "{_esc(public_origin())}/api/v1/meteo/spot-price" \\
  --data-urlencode "province={_esc(name)}" \\
  -H "Authorization: Bearer qc_live_YOUR_TOKEN"</code></pre>
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>切换查看其他省份现货电价</h2>
        <a href="/spot-price/">返回 29 省现货总榜 →</a>
      </div>
      {_render_province_grid(active_slug=clean)}
    </section>

    <section class="seo-section seo-faq">
      <h2>{_esc(name)}电力现货电价常见问题</h2>
      <details open>
        <summary>{_esc(name)}今日日前与实时现货出清均价是多少？</summary>
        <p>截至最新留存交易日 {_esc(latest_date)}，{_esc(name)}日前现货均价为 {_fmt_price(latest.get("da_avg"))} 元/MWh，实时均价为 {_fmt_price(latest.get("rt_avg"))} 元/MWh，日前峰谷价差 {_fmt_price(latest.get("spread"))} 元/MWh（最低 {_fmt_price(latest.get("da_min"))} 元/MWh，最高 {_fmt_price(latest.get("da_max"))} 元/MWh）。点击上方按钮可查看完整分时曲线与历史日历。</p>
      </details>
      <details>
        <summary>为什么{_esc(name)}会出现低谷价差或新能源出力与电价强联动？</summary>
        <p>{_esc(meta["profile"])} 在晴川观象 <a href="/#price?area={_esc(code)}">单省三轨联动视图</a> 中，可同屏叠加{_esc(name)}分时电价、区域风光预测出力和四模式数值天气要素，辅助判断日前与实时（DART）价差偏离。</p>
      </details>
    </section>"""

    origin = public_origin()
    title = f"{name}电力现货电价查询（{latest_date} 日前均价 {_fmt_price(latest.get('da_avg'))} 元/MWh · 峰谷价差）— 晴川观象"
    desc = (
        f"{name} {latest_date} 电力现货出清行情：日前均价 {_fmt_price(latest.get('da_avg'))} 元/MWh，"
        f"实时均价 {_fmt_price(latest.get('rt_avg'))} 元/MWh，峰谷价差 {_fmt_price(latest.get('spread'))} 元/MWh。"
        f"提供{name} 24 小时分时汇总、近 14 日趋势、独立储能套利测算与免费现货电价 API。"
    )
    keywords = f"{name}电力现货电价,{name}现货电价查询,{name}日前电价,{name}实时电价,{name}峰谷价差,{name}独立储能套利,{name}电力交易,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{origin}/"},
                {"@type": "ListItem", "position": 2, "name": "29 省现货电价", "item": f"{origin}/spot-price/"},
                {"@type": "ListItem", "position": 3, "name": f"{name}电力现货电价", "item": f"{origin}/spot-price/{clean}/"},
            ],
        },
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": f"{name}电力现货日前与实时出清电价数据",
            "url": f"{origin}/spot-price/{clean}/",
            "description": desc,
            "temporalCoverage": f"2026/{latest_date}",
            "spatialCoverage": {"@type": "Place", "name": name},
            "creator": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
        },
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": f"{name}最新电力现货出清均价与峰谷价差是多少？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": f"截至 {latest_date}，{name}日前出清均价为 {_fmt_price(latest.get('da_avg'))} 元/MWh，实时均价为 {_fmt_price(latest.get('rt_avg'))} 元/MWh，峰谷价差为 {_fmt_price(latest.get('spread'))} 元/MWh。",
                    },
                }
            ],
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path=f"/spot-price/{clean}/",
        active_nav="spot-price",
        cta_href=f"/#price?area={code}",
        cta_label="分时曲线",
        body_html=body_html,
        seo_page_id="seo-spot-price",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


# ── 2b. /spot-rules/ 与 /spot-rules/{slug}/ （29 省现货规则速查与 136/114 测算） ──


def _calc_ssr_baseline_136(rule: dict[str, Any]) -> dict[str, float]:
    d = rule["calc_defaults"]["solar"]
    annual_mwh = d["capacity_mw"] * d["util_hours"]
    ml_share = d["mid_long_ratio_pct"] / 100.0
    mech_share = d["mech_ratio_pct"] / 100.0
    spot_cap = d["market_avg_price"] * (d["capture_ratio_pct"] / 100.0)
    mkt_yuan = annual_mwh * (ml_share * d["mid_long_price"] + (1.0 - ml_share) * spot_cap)
    diff_yuan = annual_mwh * mech_share * (d["mech_price"] - d["market_avg_price"])
    assess_yuan = annual_mwh * d["assessment_yuan_mwh"]
    total_yuan = mkt_yuan + diff_yuan - assess_yuan
    eff = total_yuan / annual_mwh if annual_mwh > 0 else 0.0
    return {
        "total_wan": total_yuan / 10000.0,
        "eff_price": eff,
        "delta_spot": eff - spot_cap,
        "mkt_wan": mkt_yuan / 10000.0,
        "diff_wan": diff_yuan / 10000.0,
        "assess_wan": assess_yuan / 10000.0,
    }


def _render_ssr_rules_calc(items: list[dict[str, Any]], active: dict[str, Any], *, allow_select: bool) -> str:
    """生成零依赖的 SSR 内嵌 136/114 号文 3 秒收益测算器（无 JS 时也直出完整初值）。"""
    d_sol = active["calc_defaults"]["solar"]
    d_sto = active["calc_defaults"]["storage"]
    base = _calc_ssr_baseline_136(active)
    diff_sign = "+" if base["diff_wan"] >= 0 else ""
    delta_sign = "+" if base["delta_spot"] >= 0 else ""

    payload = [
        {
            "code": it["area_code"],
            "name": it["name"],
            "slug": it["slug"],
            "policy_mode": it["storage_114"]["policy_mode"],
            "solar": it["calc_defaults"]["solar"],
            "storage": it["calc_defaults"]["storage"],
        }
        for it in items
    ]
    prov_select_html = ""
    if allow_select:
        opts = "".join(
            f'<option value="{_esc(it["area_code"])}"{" selected" if it["area_code"] == active["area_code"] else ""}>{_esc(it["name"])}（{_esc(it["region"])}）</option>'
            for it in items
        )
        prov_select_html = f"""          <div class="seo-calc-field full">
            <label for="sc-prov">选择省份 <span>自动带入 136 / 114 与近 30 日现货均值</span></label>
            <select id="sc-prov">{opts}</select>
          </div>"""

    return f"""    <section class="seo-calc-card" id="policy-calc" aria-label="136与114号文3秒收益测算器">
      <div class="seo-calc-head">
        <h2 id="sc-title">{_esc(active["name"])} · 136 / 114 号文 3 秒收益测算</h2>
        <div class="seo-calc-tabs" role="tablist">
          <button type="button" class="active" data-sc-tab="136" aria-selected="true">136 号文 · 新能源</button>
          <button type="button" data-sc-tab="114" aria-selected="false">114 号文 · 独立储能</button>
        </div>
      </div>
      <div class="seo-calc-grid">
        <div class="seo-calc-inputs" id="sc-inputs-136">
{prov_select_html}
          <div class="seo-calc-field"><label for="sc-r-cap">装机容量 <span>MW</span></label><input id="sc-r-cap" type="number" step="10" min="1" value="{d_sol["capacity_mw"]:.0f}" /></div>
          <div class="seo-calc-field"><label for="sc-r-hrs">年利用小时 <span>h</span></label><input id="sc-r-hrs" type="number" step="50" min="100" value="{d_sol["util_hours"]:.0f}" /></div>
          <div class="seo-calc-field"><label for="sc-r-mratio">机制电量占比 <span>%</span></label><input id="sc-r-mratio" type="number" step="5" min="0" max="100" value="{d_sol["mech_ratio_pct"]:.0f}" /></div>
          <div class="seo-calc-field"><label for="sc-r-mprice">机制电价 <span>元/MWh</span></label><input id="sc-r-mprice" type="number" step="5" min="0" value="{d_sol["mech_price"]:.1f}" /></div>
          <div class="seo-calc-field"><label for="sc-r-mkt">同类市场均价 <span>元/MWh</span></label><input id="sc-r-mkt" type="number" step="5" min="0" value="{d_sol["market_avg_price"]:.1f}" /></div>
          <div class="seo-calc-field"><label for="sc-r-ml">中长期均价（60%） <span>元/MWh</span></label><input id="sc-r-ml" type="number" step="5" min="0" value="{d_sol["mid_long_price"]:.1f}" /></div>
        </div>
        <div class="seo-calc-inputs" id="sc-inputs-114" style="display:none;">
          <div class="seo-calc-field"><label for="sc-s-pow">额定功率 <span>MW</span></label><input id="sc-s-pow" type="number" step="10" min="1" value="{d_sto["power_mw"]:.0f}" /></div>
          <div class="seo-calc-field"><label for="sc-s-dur">放电时长 <span>小时</span></label><input id="sc-s-dur" type="number" step="0.5" min="1" max="12" value="{d_sto["duration_hours"]:.1f}" /></div>
          <div class="seo-calc-field"><label for="sc-s-spr">现货峰谷价差 <span>元/MWh</span></label><input id="sc-s-spr" type="number" step="10" min="0" value="{d_sto["spread_yuan_mwh"]:.1f}" /></div>
          <div class="seo-calc-field"><label for="sc-s-cyc">日均循环 <span>次/日</span></label><input id="sc-s-cyc" type="number" step="0.1" min="0.5" max="3" value="{d_sto["daily_cycles"]:.1f}" /></div>
          <div class="seo-calc-field"><label for="sc-s-cap">容量电价基准 <span>元/kW·年</span></label><input id="sc-s-cap" type="number" step="5" min="0" value="{d_sto["capacity_base_yuan_kw_yr"]:.0f}" /></div>
          <div class="seo-calc-field"><label for="sc-s-peak">净负荷高峰时长 <span>小时</span></label><input id="sc-s-peak" type="number" step="1" min="1" max="12" value="{d_sto["peak_hours"]:.0f}" /></div>
        </div>
        <div class="seo-calc-out">
          <div class="seo-calc-kpis">
            <div class="seo-calc-kpi"><span id="sc-k1-l">年综合净收入</span><strong class="brand" id="sc-k1-v">{base["total_wan"]:.1f} 万元</strong></div>
            <div class="seo-calc-kpi"><span id="sc-k2-l">综合结算均价</span><strong id="sc-k2-v">{base["eff_price"]:.1f} 元/MWh</strong></div>
            <div class="seo-calc-kpi"><span id="sc-k3-l">较纯现货捕价</span><strong id="sc-k3-v">{delta_sign}{base["delta_spot"]:.1f} 元</strong></div>
          </div>
          <div class="seo-calc-rows">
            <div class="seo-calc-row"><span id="sc-r1-l">市场化电能量收入</span><strong id="sc-r1-v">{base["mkt_wan"]:.1f} 万元</strong></div>
            <div class="seo-calc-row"><span id="sc-r2-l">136 机制差价结算</span><strong class="{"pos" if base["diff_wan"] >= 0 else "neg"}" id="sc-r2-v">{diff_sign}{base["diff_wan"]:.1f} 万元</strong></div>
            <div class="seo-calc-row"><span id="sc-r3-l">两个细则考核扣减</span><strong class="neg" id="sc-r3-v">−{base["assess_wan"]:.1f} 万元</strong></div>
          </div>
        </div>
      </div>
    </section>
    <script>
    (function(){{
      var DATA={_json_ld(payload)};
      var map={{}};DATA.forEach(function(x){{map[x.code]=x;}});
      var cur=map[{_json_ld(active["area_code"])}]||DATA[0];
      var tab='136';
      var $=function(id){{return document.getElementById(id);}};
      var num=function(id){{var v=parseFloat($(id).value);return isFinite(v)?v:0;}};
      function fill(p){{
        cur=p;
        $('sc-title').textContent=p.name+' · 136 / 114 号文 3 秒收益测算';
        $('sc-r-cap').value=p.solar.capacity_mw;$('sc-r-hrs').value=p.solar.util_hours;
        $('sc-r-mratio').value=p.solar.mech_ratio_pct;$('sc-r-mprice').value=p.solar.mech_price;
        $('sc-r-mkt').value=p.solar.market_avg_price;$('sc-r-ml').value=p.solar.mid_long_price;
        $('sc-s-pow').value=p.storage.power_mw;$('sc-s-dur').value=p.storage.duration_hours;
        $('sc-s-spr').value=p.storage.spread_yuan_mwh;$('sc-s-cyc').value=p.storage.daily_cycles;
        $('sc-s-cap').value=p.storage.capacity_base_yuan_kw_yr;$('sc-s-peak').value=p.storage.peak_hours;
        render();
      }}
      function render(){{
        if(tab==='136'){{
          var cap=Math.max(0,num('sc-r-cap')),hrs=Math.max(0,num('sc-r-hrs')),mr=Math.min(100,Math.max(0,num('sc-r-mratio')))/100;
          var mp=num('sc-r-mprice'),mkt=num('sc-r-mkt'),ml=num('sc-r-ml');
          var mwh=cap*hrs,spotCap=mkt*(cur.solar.capture_ratio_pct/100);
          var mktY=mwh*(0.6*ml+0.4*spotCap),diffY=mwh*mr*(mp-mkt),assY=mwh*cur.solar.assessment_yuan_mwh;
          var tot=mktY+diffY-assY,eff=mwh>0?tot/mwh:0,dlt=eff-spotCap;
          $('sc-k1-l').textContent='年综合净收入';$('sc-k1-v').textContent=(tot/1e4).toFixed(1)+' 万元';
          $('sc-k2-l').textContent='综合结算均价';$('sc-k2-v').textContent=eff.toFixed(1)+' 元/MWh';
          $('sc-k3-l').textContent='较纯现货捕价';$('sc-k3-v').textContent=(dlt>=0?'+':'')+dlt.toFixed(1)+' 元';
          $('sc-r1-l').textContent='市场化电能量收入';$('sc-r1-v').textContent=(mktY/1e4).toFixed(1)+' 万元';
          $('sc-r2-l').textContent='136 机制差价结算';$('sc-r2-v').textContent=(diffY>=0?'+':'')+(diffY/1e4).toFixed(1)+' 万元';
          $('sc-r2-v').className=diffY>=0?'pos':'neg';
          $('sc-r3-l').textContent='两个细则考核扣减';$('sc-r3-v').textContent='−'+(assY/1e4).toFixed(1)+' 万元';
        }}else{{
          var pw=Math.max(0,num('sc-s-pow')),dur=Math.max(0.5,num('sc-s-dur')),spr=Math.max(0,num('sc-s-spr'));
          var cyc=Math.max(0,num('sc-s-cyc')),cb=Math.max(0,num('sc-s-cap')),pk=Math.max(1,num('sc-s-peak'));
          var rte=cur.storage.rte_pct/100,days=cur.storage.operating_days;
          var dis=pw*dur*cyc*days,chg=dis/rte,loss=chg-dis;
          var valley=Math.max(20,cur.solar.market_avg_price-0.45*spr);
          var arb=dis*(spr*cur.storage.capture_efficiency_pct/100)-loss*valley;
          var ratio=Math.min(1,dur/pk),capRate=cb*ratio*cur.storage.effective_factor;
          var capY=(cur.policy_mode==='discharge_energy'&&cur.storage.discharge_comp_yuan_mwh>0)?(dis*cur.storage.discharge_comp_yuan_mwh):(pw*1000*capRate);
          var feeY=chg*cur.storage.charge_sys_fee_yuan_mwh+loss*cur.storage.td_fee_yuan_mwh;
          var net=(arb+capY-feeY)/1e4,capex=pw*dur*100*cur.storage.capex_yuan_wh;
          $('sc-k1-l').textContent='年净现金流';$('sc-k1-v').textContent=net.toFixed(1)+' 万元';
          $('sc-k2-l').textContent='单 MW 年净利';$('sc-k2-v').textContent=(pw>0?net/pw:0).toFixed(1)+' 万元';
          $('sc-k3-l').textContent='静态回本年限';$('sc-k3-v').textContent=(net>0?(capex/net).toFixed(1)+' 年':'—');
          $('sc-r1-l').textContent='现货峰谷套利毛利';$('sc-r1-v').textContent=(arb/1e4).toFixed(1)+' 万元';
          $('sc-r2-l').textContent=cur.policy_mode==='discharge_energy'?'放电量补偿收入':'114 容量电价底薪（折算 '+(ratio*100).toFixed(0)+'%）';
          $('sc-r2-v').textContent='+'+(capY/1e4).toFixed(1)+' 万元';$('sc-r2-v').className='pos';
          $('sc-r3-l').textContent='充电线损及输配损耗费';$('sc-r3-v').textContent='−'+(feeY/1e4).toFixed(1)+' 万元';
        }}
      }}
      document.querySelectorAll('[data-sc-tab]').forEach(function(btn){{
        btn.addEventListener('click',function(){{
          tab=btn.getAttribute('data-sc-tab');
          document.querySelectorAll('[data-sc-tab]').forEach(function(b){{
            var on=b.getAttribute('data-sc-tab')===tab;b.className=on?'active':'';b.setAttribute('aria-selected',on?'true':'false');
          }});
          $('sc-inputs-136').style.display=tab==='136'?'grid':'none';
          $('sc-inputs-114').style.display=tab==='114'?'grid':'none';
          render();
        }});
      }});
      var sel=$('sc-prov');
      if(sel)sel.addEventListener('change',function(){{if(map[sel.value])fill(map[sel.value]);}});
      document.querySelectorAll('#policy-calc input').forEach(function(inp){{inp.addEventListener('input',render);}});
    }})();
    </script>"""


@router.get("/spot-rules")
def seo_spot_rules_redirect() -> RedirectResponse:
    return RedirectResponse("/spot-rules/", status_code=301)


@router.get("/spot-rules/", response_class=HTMLResponse)
def seo_spot_rules_index() -> HTMLResponse:
    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("spot-rules-index", price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    data = price_rules.list_rules()
    items = data["items"]
    summary = data["summary"]
    default_item = next((i for i in items if i["slug"] == "shandong"), items[0])

    rows_html: list[str] = []
    for p in items:
        sp = p["spot"]
        m136 = p["mech_136"]
        st = p["storage_114"]
        lv = p["live"]
        stage_cls = "formal" if sp["stage_code"] == "formal" else "continuous"
        neg_tag = ' <span class="seo-rule-badge neg">负电价</span>' if sp["allows_negative"] else ""
        inc_sol = lv["live_solar_mech"] if lv["live_solar_mech"] is not None else m136["inc_solar_ref"]
        inc_wnd = lv["live_wind_mech"] if lv["live_wind_mech"] is not None else m136["inc_wind_ref"]
        inc_txt = "暂不竞价" if (inc_sol is None and inc_wnd is None) else f'{_fmt_price(inc_sol)} / {_fmt_price(inc_wnd)}'
        cap_suffix = "·参考" if st.get("policy_status") == "national_default" else ""
        cap_txt = (
            f'{st["discharge_comp_yuan_mwh"]:.0f} 元/MWh'
            if st["policy_mode"] == "discharge_energy"
            else f'{st["capacity_base_yuan_kw_yr"]:.0f} 元/kW·年（{st["peak_hours"]:.0f}h{cap_suffix}）'
        )
        rows_html.append(
            f"<tr>"
            f'<td><a href="/spot-rules/{_esc(p["slug"])}/"><strong>{_esc(p["name"])}</strong></a>{neg_tag}</td>'
            f'<td><span class="seo-rule-badge {stage_cls}">{_esc(sp["stage"])}</span></td>'
            f'<td>{_esc(sp["da_cutoff"])}</td>'
            f'<td class="num{" neg" if sp["allows_negative"] else ""}">{sp["clear_floor"]:.0f} ~ {sp["clear_ceiling"]:.0f}</td>'
            f'<td class="num">{m136["stock_price"]:.1f}</td>'
            f'<td class="num">{inc_txt}</td>'
            f"<td>{_esc(cap_txt)}</td>"
            f'<td class="num">{_fmt_price(lv["da_avg_30d"])}</td>'
            f"</tr>"
        )

    neg_names = " / ".join(p["name"] for p in items if p["spot"]["allows_negative"])
    calc_html = _render_ssr_rules_calc(items, default_item, allow_select=True)
    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><span>29 省电力现货规则与 136/114 号文测算</span></div>

    <section class="seo-hero">
      <span class="seo-badge">全国 29 省交易区 · 口径 {_esc(data["updated_at"])}</span>
      <h1>全国 29 省电力现货交易规则速查与 136 / 114 号文收益测算</h1>
      <p>汇总全国 29 个电力现货交易区的市场运行阶段、日前申报截止时间、出清上下限价（含负电价）、发改价格〔2025〕136 号新能源机制电价与发改价格〔2026〕114 号独立储能容量电价，并联动近 30 日实盘行情提供 3 秒收益测算。</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#rules">打开完整规则与测算工作台</a>
        <a class="btn-secondary" href="/spot-price/">查看 29 省今日现货电价</a>
        <a class="btn-secondary" href="/vpp-storage/">独立储能套利排行</a>
      </div>
    </section>

    <section class="seo-stats" aria-label="全国现货规则统计">
      <div class="seo-stat"><strong>{summary["total"]} 省区</strong><span>覆盖国网 / 南网 / 蒙西</span></div>
      <div class="seo-stat"><strong>{summary["formal_count"]} 省区</strong><span>现货正式运行（{summary["continuous_count"]} 省连续结算）</span></div>
      <div class="seo-stat"><strong>{summary["negative_count"]} 省区</strong><span>允许负电价（{_esc(neg_names)}）</span></div>
      <div class="seo-stat"><strong>{summary["explicit_storage_cap_count"]} 省区</strong><span>明确储能容量标准（{summary["enacted_storage_cap_count"]} 已印发 / {summary["draft_storage_cap_count"]} 征求）</span></div>
    </section>

{calc_html}

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>全国 29 省电力现货规则、136 机制电价与 114 容量电价总表</h2>
        <a href="/#rules">筛选与多省对比 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead>
            <tr>
              <th>省区</th>
              <th>现货阶段</th>
              <th>日前截止</th>
              <th class="num">出清限价（元/MWh）</th>
              <th class="num">136 存量基准</th>
              <th class="num">136 增量（光/风）</th>
              <th>114 独立储能容量政策</th>
              <th class="num">30日均价</th>
            </tr>
          </thead>
          <tbody>{"".join(rows_html)}</tbody>
        </table>
      </div>
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>按大区直达各省交易规则与算账页</h2>
        <a href="/spot-price/">查看 29 省实时电价 →</a>
      </div>
      {_render_province_grid(base_path="/spot-rules")}
    </section>

    <section class="seo-section seo-faq">
      <h2>2026–2027 电力现货规则与 136 / 114 号文常见问题</h2>
      <details open>
        <summary>哪些省份已经允许电力现货市场出现负电价？</summary>
        <p>截至 2026 年底，全国已有 {summary["negative_count"]} 个交易区明确允许现货负电价出清：浙江（-200 元/MWh）、山东（出清 -100 / 申报 -80）、江西（-100）、海南（-57）、蒙西（-50）、蒙东（-50）、四川（-50）、广东（-50）及贵州（-6）；甘肃、宁夏、新疆现行地板价为 40 元/MWh，其余省份多为 0 元/MWh。</p>
      </details>
      <details>
        <summary>136 号文“机制电价差价结算”如何计算新能源实际收益？</summary>
        <p>新能源全电量进入电力市场结算后，对纳入可持续发展价格结算机制的电量部分，按“机制电价 − 同类项目月度市场交易均价”在市场外进行多退少补差价结算。因此场站最终收益同时取决于中长期仓位、现货捕价率与两个细则偏差考核。</p>
      </details>
      <details>
        <summary>114 号文独立储能容量电价和充缴放退输配电费如何测算？</summary>
        <p>电网侧独立新型储能容量电价以当地煤电容量电价为基准，按“满功率连续放电时长 ÷ 全年最长净负荷高峰持续时长”折算（最高取 1）；充电时按单一制缴纳输配电价、线损及系统运行费，放电电量相应退减输配电费，仅充放电效率损耗部分承担净输配成本。</p>
      </details>
    </section>"""

    origin = public_origin()
    title = "全国 29 省电力现货规则速查表（136号文机制电价 · 114号文储能容量电价 · 限价）— 晴川观象"
    desc = "全国 29 个电力现货交易区最新规则速查与在线收益测算器：涵盖日前申报截止时间、负电价与出清上下限、2026–2027 136 号文新能源存量/增量机制电价、114 号文独立储能容量电价折算及两个细则考核要点。"
    keywords = "电力现货交易规则,29省现货限价,负电价省份,136号文机制电价汇总,114号文独立储能容量电价,新能源收益测算,储能容量电价计算器,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": "全国 29 省电力现货交易规则与 136/114 号文参数库",
            "url": f"{origin}/spot-rules/",
            "description": desc,
            "temporalCoverage": f"2025/{data['updated_at']}",
            "creator": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
        },
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "哪些省份允许电力现货市场出现负电价？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": f"截至 2026 年底，{neg_names} 共 {summary['negative_count']} 个交易区已允许负电价出清；甘肃、宁夏、新疆现行地板价为 40 元/MWh，其余省份多为 0 元/MWh。",
                    },
                },
                {
                    "@type": "Question",
                    "name": "114 号文独立储能容量电价如何折算？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": "以当地煤电容量电价为基准，按 min(1, 满功率连续放电时长 ÷ 全年最长净负荷高峰持续时长) 折算，各省高峰折算时长多为 4 至 10 小时。",
                    },
                },
            ],
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path="/spot-rules/",
        active_nav="spot-rules",
        cta_href="/#rules",
        cta_label="规则与测算",
        body_html=body_html,
        seo_page_id="seo-spot-rules",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


@router.get("/spot-rules/{slug}")
def seo_spot_rules_province_redirect(slug: str) -> RedirectResponse:
    clean = slug.strip().lower()
    if clean not in PROVINCE_BY_SLUG:
        raise HTTPException(status_code=404, detail="未找到对应的省级现货规则")
    return RedirectResponse(f"/spot-rules/{clean}/", status_code=301)


@router.get("/spot-rules/{slug}/", response_class=HTMLResponse)
def seo_spot_rules_province(slug: str) -> HTMLResponse:
    clean = slug.strip().lower()
    meta = PROVINCE_BY_SLUG.get(clean)
    rule = price_rules.get_rule(clean)
    if not meta or not rule:
        raise HTTPException(status_code=404, detail="未找到对应的省级现货规则")

    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("spot-rules-prov", clean, price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    name = rule["name"]
    region = rule["region"]
    code = rule["area_code"]
    sp = rule["spot"]
    m136 = rule["mech_136"]
    st = rule["storage_114"]
    tr = rule["two_rules"]
    lv = rule["live"]
    cd_sto = rule["calc_defaults"]["storage"]

    inc_sol = lv["live_solar_mech"] if lv["live_solar_mech"] is not None else m136["inc_solar_ref"]
    inc_wnd = lv["live_wind_mech"] if lv["live_wind_mech"] is not None else m136["inc_wind_ref"]
    inc_display = (
        "增量暂不安排竞价（全量入市）"
        if inc_sol is None and inc_wnd is None
        else f'光伏 {_fmt_price(inc_sol)} / 风电 {_fmt_price(inc_wnd)} 元/MWh'
    )
    cap_suffix = "·国家114参考" if st.get("policy_status") == "national_default" else ""
    cap_display = (
        f'{st["discharge_comp_yuan_mwh"]:.0f} 元/MWh（放电量补偿）'
        if st["policy_mode"] == "discharge_energy"
        else f'{st["capacity_base_yuan_kw_yr"]:.0f} 元/kW·年（{st["peak_hours"]:.0f}h 折算{cap_suffix}）'
    )
    policy_refs_html = (
        f'<tr><th>政策依据</th><td>{_esc(" · ".join(rule.get("policy_refs") or []))}</td></tr>'
        if rule.get("policy_refs")
        else ""
    )

    calc_html = _render_ssr_rules_calc([rule], rule, allow_select=False)
    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><a href="/spot-rules/">29 省现货规则</a><span>/</span><span>{_esc(name)}</span></div>

    <section class="seo-hero">
      <span class="seo-badge">{_esc(region)}电网 · {_esc(sp["stage"])}</span>
      <h1>{_esc(name)}电力现货交易规则、136 号文机制电价与 114 号文储能容量电价</h1>
      <p>{_esc(name)}当前处于{_esc(sp["stage"])}，日前申报截止 {_esc(sp["da_cutoff"])}，出清限价 {sp["clear_floor"]:.0f} ~ {sp["clear_ceiling"]:.0f} 元/MWh；燃煤基准价 {m136["coal_benchmark"]:.1f} 元/MWh，136 号文增量参考 {inc_display}；独立储能执行 {cap_display}。</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#rules?area={_esc(code)}">在交互工作台测算{_esc(name)}</a>
        <a class="btn-secondary" href="/spot-price/{_esc(clean)}/">查看{_esc(name)}今日现货行情</a>
        <a class="btn-secondary" href="/#price?area={_esc(code)}">打开 96 点分时曲线</a>
      </div>
    </section>

    <section class="seo-stats" aria-label="{_esc(name)}核心交易规则">
      <div class="seo-stat"><strong>{_esc(sp["da_cutoff"])}</strong><span>日前申报截止 · {_esc(sp["granularity"])}</span></div>
      <div class="seo-stat"><strong>{sp["clear_floor"]:.0f} ~ {sp["clear_ceiling"]:.0f}</strong><span>出清上下限（元/MWh）</span></div>
      <div class="seo-stat"><strong>{m136["stock_price"]:.1f}</strong><span>136 存量基准（元/MWh）</span></div>
      <div class="seo-stat"><strong>{cd_sto["cap_2h_yuan_kw_yr"]:.1f} / {cd_sto["cap_4h_yuan_kw_yr"]:.1f}</strong><span>2h / 4h 折算容量电价（元/kW·年）</span></div>
    </section>

{calc_html}

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>{_esc(name)}电力市场核心规则明细</h2>
        <a href="/spot-price/{_esc(clean)}/">查看{_esc(name)}实时出清电价 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <tbody>
            <tr><th style="width:220px;">所属电网与市场阶段</th><td>{_esc(rule["grid_operator"])}（{_esc(region)}）· {_esc(sp["stage"])}</td></tr>
            <tr><th>定价与出清机制</th><td>{_esc(sp["pricing_mode"])}</td></tr>
            <tr><th>日前申报截止与颗粒度</th><td>{_esc(sp["da_cutoff"])} · {_esc(sp["granularity"])}</td></tr>
            <tr><th>申报限价 / 出清限价</th><td>申报 {sp["bid_floor"]:.0f} ~ {sp["bid_ceiling"]:.0f} 元/MWh；出清 {sp["clear_floor"]:.0f} ~ {sp["clear_ceiling"]:.0f} 元/MWh（{"允许负电价" if sp["allows_negative"] else "不含负电价"}）</td></tr>
            <tr><th>136 号文存量与增量机制</th><td>燃煤基准 {m136["coal_benchmark"]:.1f} 元/MWh；存量 {m136["stock_price"]:.1f} 元/MWh（{_esc(m136["stock_ratio_note"])}）；增量参考 {inc_display}；{_esc(m136["term_note"])}（{_esc(m136["status_note"])}）</td></tr>
            <tr><th>114 号文独立储能容量政策</th><td>{_esc(st["policy_label"])}：{cap_display}。{_esc(st["note"])}</td></tr>
            <tr><th>两个细则功率预测考核</th><td>{_esc(tr["region_grid"])}区域参考：短期 {tr["short_term_target_pct"]:.0f}% / 超短期 {tr["ultra_short_target_pct"]:.0f}%。{_esc(tr["key_note"])}</td></tr>
            {policy_refs_html}
            <tr><th>近 30 日站内实盘快照</th><td>日前均价 {_fmt_price(lv["da_avg_30d"])} 元/MWh · 平均峰谷价差 {_fmt_price(lv["avg_spread_30d"])} 元/MWh · 负价时长 {_fmt_price(lv["neg_hours_30d"])} 小时</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>切换查看其他省份现货交易规则</h2>
        <a href="/spot-rules/">返回 29 省规则总表 →</a>
      </div>
      {_render_province_grid(active_slug=clean, base_path="/spot-rules")}
    </section>

    <section class="seo-section seo-faq">
      <h2>{_esc(name)}电力现货规则常见问题</h2>
      <details open>
        <summary>{_esc(name)}电力现货市场允许负电价吗？出清限价是多少？</summary>
        <p>{_esc(name)}电力现货当前处于{_esc(sp["stage"])}，申报限价 {sp["bid_floor"]:.0f} ~ {sp["bid_ceiling"]:.0f} 元/MWh，出清限价 {sp["clear_floor"]:.0f} ~ {sp["clear_ceiling"]:.0f} 元/MWh，{"已允许负电价出清" if sp["allows_negative"] else "现行规则不设负电价下限"}。</p>
      </details>
      <details>
        <summary>{_esc(name)}136 号文新能源机制电价与 114 号文独立储能容量电价怎么算？</summary>
        <p>{_esc(name)}136 号文存量项目以 {m136["stock_price"]:.1f} 元/MWh 为基准，增量参考 {inc_display}；独立储能方面，{_esc(st["note"])} 可直接在上方测算器修改装机容量与运行时长实时试算。</p>
      </details>
    </section>"""

    origin = public_origin()
    title = f"{name}电力现货交易规则（136号文机制电价 · 114号文储能容量电价 · 限价测算）— 晴川观象"
    desc = (
        f"{name}电力现货规则与收益测算：{sp['stage']}，日前截止 {sp['da_cutoff']}，出清限价 {sp['clear_floor']:.0f}~{sp['clear_ceiling']:.0f} 元/MWh，"
        f"136 存量基准 {m136['stock_price']:.1f} 元/MWh，独立储能 {cap_display}。支持在线测算新能源与储能收益。"
    )
    keywords = f"{name}电力现货规则,{name}136号文机制电价,{name}114号文储能容量电价,{name}现货限价,{name}负电价,{name}两个细则,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{origin}/"},
                {"@type": "ListItem", "position": 2, "name": "29 省现货规则", "item": f"{origin}/spot-rules/"},
                {"@type": "ListItem", "position": 3, "name": f"{name}电力现货规则", "item": f"{origin}/spot-rules/{clean}/"},
            ],
        },
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": f"{name}电力现货规则与 136/114 号文参数",
            "url": f"{origin}/spot-rules/{clean}/",
            "description": desc,
            "spatialCoverage": {"@type": "Place", "name": name},
            "creator": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
        },
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": f"{name}电力现货出清限价和日前申报截止时间是多少？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": f"{name}电力现货日前申报截止时间参考为 {sp['da_cutoff']}，出清价格上下限为 {sp['clear_floor']:.0f} ~ {sp['clear_ceiling']:.0f} 元/MWh。",
                    },
                }
            ],
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path=f"/spot-rules/{clean}/",
        active_nav="spot-rules",
        cta_href=f"/#rules?area={code}",
        cta_label="交互测算",
        body_html=body_html,
        seo_page_id="seo-spot-rules",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


# ── 3. /vpp-storage/ （虚拟电厂与独立储能现货套利测算专题） ───────────────────────


@router.get("/vpp-storage")
def seo_vpp_storage_redirect() -> RedirectResponse:
    return RedirectResponse("/vpp-storage/", status_code=301)


@router.get("/vpp-storage/", response_class=HTMLResponse)
def seo_vpp_storage() -> HTMLResponse:
    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("vpp-storage", price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    rank_data = _safe_storage_rank(days=30)
    summary = rank_data.get("summary") or {}
    window = rank_data.get("window") or {}
    active_items = [i for i in (rank_data.get("items") or []) if i.get("status") == "ok"]

    rows_html = []
    for it in active_items[:20]:
        slug = _province_slug_for(it["area_code"], it["name"])
        prov_link = f'<a href="/spot-price/{slug}/"><strong>{_esc(it["name"])}</strong></a>' if slug else f'<strong>{_esc(it["name"])}</strong>'
        ann_wan = f'{it["annual_profit_per_mw"] / 10000:.1f} 万' if it.get("annual_profit_per_mw") is not None else "—"
        daily_wan = f'{it["daily_profit"] / 10000:.2f} 万' if it.get("daily_profit") is not None else "—"
        payback = f'{it["payback_years"]:.1f} 年' if it.get("payback_years") else "—"
        rows_html.append(
            f"<tr>"
            f'<td>#{it["rank"]}</td>'
            f"<td>{prov_link}</td>"
            f'<td class="num">{_fmt_price(it.get("avg_da_price"))}</td>'
            f'<td class="num">{_fmt_price(it.get("avg_spread"))}</td>'
            f'<td class="num">{it.get("negative_hours", 0.0):.1f}h</td>'
            f'<td class="num">{daily_wan}</td>'
            f'<td class="num"><strong>{ann_wan}</strong></td>'
            f'<td class="num">{payback}</td>'
            f"</tr>"
        )

    rank_table = (
        f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>全国独立储能现货套利收益排行（近 {window.get("total_days", 30)} 日真实电价 · 10MW/20MWh · RTE 85%）</h2>
        <a href="/#vpp">自定义装机、效率与衰减成本测算 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead>
            <tr>
              <th>排名</th>
              <th>省份 / 交易区</th>
              <th class="num">日前均价</th>
              <th class="num">日均峰谷价差</th>
              <th class="num">负价时长</th>
              <th class="num">日均净利</th>
              <th class="num">年化净利 / MW</th>
              <th class="num">静态回本</th>
            </tr>
          </thead>
          <tbody>{"".join(rows_html)}</tbody>
        </table>
      </div>
      <p class="seo-footnote">测算窗口：{_esc(window.get("first_date") or "—")} 至 {_esc(window.get("last_date") or "—")}。采用 HiGHS 线性规划按 96 点真实日前出清电价优化充放电策略（默认单日上限 1 循环、电池衰减 50 元/MWh、造价 800 元/kWh、年运维 2%）。</p>
    </section>"""
        if rows_html
        else ""
    )

    top_area = summary.get("top_area") or "全国 29 省"
    top_ann = f'{summary["top_annual_profit_per_mw"] / 10000:.1f} 万/MW' if summary.get("top_annual_profit_per_mw") else "实时更新"
    top_pb = f'{summary["top_payback_years"]:.1f} 年' if summary.get("top_payback_years") else "按省测算"
    avg_sp = f'{summary["avg_spread"]:.1f} 元/MWh' if summary.get("avg_spread") else "动态追踪"

    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><span>虚拟电厂与独立储能</span></div>

    <section class="seo-hero">
      <span class="seo-badge">虚拟电厂与独立储能</span>
      <h1>虚拟电厂与独立储能现货套利收益测算平台</h1>
      <p>基于全国 29 省真实日前/实时现货出清电价与四模式气象电价预测，通过 HiGHS 线性规划自动优化独立储能与虚拟电厂充放电计划，支持两段式阶梯报价模拟、效率损耗、衰减成本与静态回本周期测算。</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#vpp">打开储能模拟器</a>
        <a class="btn-secondary" href="/#price?tab=forecast">明日充放电计划</a>
        <a class="btn-secondary" href="/spot-price/">29 省现货电价</a>
      </div>
    </section>

    <section class="seo-stats" aria-label="独立储能套利概览">
      <div class="seo-stat"><strong>{_esc(top_area)}</strong><span>近 30 日套利榜首交易区</span></div>
      <div class="seo-stat"><strong>{top_ann}</strong><span>榜首年化净利（10MW/20MWh）</span></div>
      <div class="seo-stat"><strong>{top_pb}</strong><span>纯现货套利最快静态回本</span></div>
      <div class="seo-stat"><strong>{avg_sp}</strong><span>有效省份平均日前峰谷价差</span></div>
    </section>
{rank_table}

    <section class="seo-section">
      <h2>核心测算能力</h2>
      <div class="seo-grid">
        <div class="seo-card">
          <h3>全国 29 省真实电价选址</h3>
          <p>横向对比山西、山东、江苏、广东、甘肃、蒙东、浙江等 29 省峰谷价差、负电价充电红利与静态回本周期，定位储能运营高地。</p>
          <a class="seo-card-link" href="/spot-price/">按省看电价 →</a>
        </div>
        <div class="seo-card">
          <h3>HiGHS 线性规划 96 点排程</h3>
          <p>在额定功率、SOC 上下限、往返效率（RTE）与循环次数约束下求解 15 分钟粒度最优充放电计划，量化对比固定峰谷策略超额收益。</p>
          <a class="seo-card-link" href="/#vpp">自定义参数测算 →</a>
        </div>
        <div class="seo-card">
          <h3>两段式报价与滚动实盘记账</h3>
          <p>结合四模式气象预报与日前电价预测生成次日报量报价方案，真实出清落地后自动结算盈亏并复盘套利捕获率。</p>
          <a class="seo-card-link" href="/#vpp">创建自定义电站 →</a>
        </div>
        <div class="seo-card">
          <h3>每日 08:00 盘前储能计划</h3>
          <p>每日盘前输出各省一充一放 / 两充两放最优充放电时段窗口、保守收益底线与四模式天气分歧度预警。</p>
          <a class="seo-card-link" href="/trading-briefing/">查看今日晨报 →</a>
        </div>
      </div>
    </section>

    <section class="seo-section seo-faq">
      <h2>常见问题</h2>
      <details open>
        <summary>独立储能现货套利的收益测算采用什么算法？考虑充放电损耗和电池衰减吗？</summary>
        <p>平台采用开源工业级 HiGHS 线性规划求解器，在 96 点（15 分钟）现货电价曲线上求解全局最优充放电策略，完整计入往返效率（默认 RTE 85%）、电池度电衰减成本（默认 50 元/MWh）、单日最大循环次数、单位投资造价与年运维费率，且全部参数均可在交互页自由调整。</p>
      </details>
      <details>
        <summary>什么是“两充两放”和“一充一放”策略？平台如何推荐？</summary>
        <p>在山东、山西、甘肃、江苏等午间光伏大发形成深谷甚至负电价的省份，储能可在凌晨低谷和午间光伏深谷分别充电、在早峰和晚峰放电实现两充两放；平台结合次日预测电价与循环衰减门槛自动比较一充一放与两充两放净收益，给出推荐执行策略。</p>
      </details>
      <details>
        <summary>平台测算结果包含容量电价、容量租赁或辅助服务收益吗？</summary>
        <p>全国 29 省现货排行榜默认展示纯电力现货峰谷套利基准（便于各省公平横向对比）；在 <a href="/#vpp">虚拟电厂交互页面</a> 中，可按项目实际参数叠加容量电价/租赁补贴与固定成本，完整评估全生命周期投资回报。</p>
      </details>
    </section>

    <section class="seo-bottom-cta">
      <div>
        <h2>创建自定义储能电站，开展滚动实盘模拟</h2>
        <p>免费体验 29 省真实电价回测、明日 96 点充放电计划与每日盘前交易晨报。</p>
      </div>
      <div class="seo-actions">
        <a class="btn-primary" href="/#vpp">进入虚拟电厂测算</a>
        <a class="btn-secondary" href="/spot-price/">查看 29 省现货电价</a>
      </div>
    </section>"""

    origin = public_origin()
    title = "虚拟电厂与独立储能现货套利收益测算（29 省真实电价排行）— 晴川观象"
    desc = (
        "基于全国 29 省真实日前/实时电力现货电价与 HiGHS 线性规划，免费测算独立储能与虚拟电厂（VPP）峰谷套利收益、两段式阶梯报价策略、充放电损耗与静态回本周期，附全国 29 省储能套利实时排行。"
    )
    keywords = "虚拟电厂,独立储能套利测算,储能收益计算器,电力现货套利,独立储能回本周期,两段式报价,VPP模拟,29省储能排行,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "WebApplication",
            "name": "晴川观象虚拟电厂与独立储能现货套利测算平台",
            "url": f"{origin}/vpp-storage/",
            "applicationCategory": "FinanceApplication",
            "operatingSystem": "Web",
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "CNY"},
            "description": desc,
        },
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": "独立储能现货套利测算支持哪些省份与参数？",
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": "支持山西、山东、江苏、广东、甘肃、蒙东、浙江等全国 29 个省级/区域电网真实历史现货电价，自定义装机功率、储能时长、往返效率 RTE、最大日循环数、电池衰减成本、单位造价与年运维费率。",
                    },
                }
            ],
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path="/vpp-storage/",
        active_nav="vpp-storage",
        cta_href="/#vpp",
        cta_label="储能测算",
        body_html=body_html,
        seo_page_id="seo-vpp-storage",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


# ── 4. /trading-briefing/ 与 /trading-briefing/{YYYY-MM-DD}/ （每日盘前交易晨报专栏） ─


def _render_briefing_sections(br: dict[str, Any]) -> str:
    sections = br.get("sections") or {}
    top_arb = sections.get("top_arbitrage") or []
    deep_valley = sections.get("deep_valley_watchlist") or []
    high_peak = sections.get("high_peak_watchlist") or []
    model_div = sections.get("model_divergence_alerts") or []
    corridors = sections.get("corridor_congestion") or []
    ws_alerts = sections.get("watershed_hydro_alerts") or []
    nuc_gw = sections.get("national_nuclear_gw")
    recap = sections.get("d1_verification_recap") or {}

    parts: list[str] = []

    ai_strat = br.get("ai_strategy") or {}
    ai_bullets = ai_strat.get("bullets") or []
    ai_events = ai_strat.get("external_events") or []
    if ai_bullets or ai_strat.get("headline"):
        hl_html = f'<p class="seo-note" style="margin-bottom:10px;color:#1d2129;font-weight:500;">{_esc(ai_strat.get("headline"))}</p>' if ai_strat.get("headline") else ""
        b_rows = "".join(
            f'<li><strong>[{_esc(b.get("tag") or "策略")}]</strong> {_esc(b.get("text") or "")}</li>'
            for b in ai_bullets
            if isinstance(b, dict) and b.get("text")
        )
        ev_rows = "".join(
            f'<li><a href="{_esc(ev.get("url") or "")}" target="_blank" rel="noopener noreferrer">{_esc(ev.get("title") or "")}</a>：{_esc(ev.get("impact") or "")}</li>'
            for ev in ai_events
            if isinstance(ev, dict) and ev.get("url") and ev.get("title")
        )
        ev_block = f'<ul style="margin:8px 0 0;padding-left:18px;font-size:13px;color:#4e5969;">{ev_rows}</ul>' if ev_rows else ""
        parts.append(
            f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>盘前交易策略综述</h2>
      </div>
      {hl_html}
      <ul style="margin:0;padding-left:18px;line-height:1.8;font-size:14px;">{b_rows}</ul>
      {ev_block}
    </section>"""
        )

    if top_arb:
        rows = []
        for idx, p in enumerate(top_arb, 1):
            slug = _province_slug_for(p.get("area_code", ""), p.get("name", ""))
            prov_html = f'<a href="/spot-price/{slug}/"><strong>{_esc(p.get("name"))}</strong></a>' if slug else f'<strong>{_esc(p.get("name"))}</strong>'
            rows.append(
                f"<tr>"
                f"<td>#{idx}</td>"
                f"<td>{prov_html}</td>"
                f'<td>{_esc(p.get("recommendation") or "—")}</td>'
                f'<td class="num"><strong>{float(p.get("best_net_per_mwh") or 0):.0f} 元/MWh</strong>（{float(p.get("best_net_wan") or 0):.2f} 万）</td>'
                f'<td class="num">{float(p.get("p50_min") or 0):.0f} – {float(p.get("p50_max") or 0):.0f}（差 {float(p.get("p50_spread") or 0):.0f}）</td>'
                f'<td>充 <code>{_esc(p.get("charge_windows") or "—")}</code><br/>放 <code>{_esc(p.get("discharge_windows") or "—")}</code></td>'
                f"</tr>"
            )
        parts.append(
            f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>1. 储能套利收益高地 Top {len(rows)}（10MW/20MWh · RTE 85%）</h2>
        <a href="/#price?tab=forecast">进入明日电价预测与储能计划 →</a>
      </div>
      <div class="seo-table-wrap">
        <table class="seo-table">
          <thead><tr><th>排名</th><th>省份</th><th>推荐策略</th><th class="num">预期净收益</th><th class="num">P50 峰谷（元/MWh）</th><th>建议充放窗口</th></tr></thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
      </div>
    </section>"""
        )

    valley_items = []
    for p in deep_valley:
        slug = _province_slug_for(p.get("area_code", ""), p.get("name", ""))
        prov_html = f'<a href="/spot-price/{slug}/"><strong>{_esc(p.get("name"))}</strong></a>' if slug else f'<strong>{_esc(p.get("name"))}</strong>'
        neg_txt = f' · 负价概率 {float(p.get("max_neg_prob_pct") or 0):.0f}%' if float(p.get("max_neg_prob_pct") or 0) >= 5.0 else ""
        curt_txt = f' · LP 弃电 {float(p.get("curtail_gwh") or 0):.1f} GWh' if float(p.get("curtail_gwh") or 0) >= 0.5 else ""
        valley_items.append(
            f'<div class="seo-live-item"><div>{prov_html} · {int(p.get("max_valley_hour") or 0):02d}:00 深谷概率 <strong>{float(p.get("max_valley_prob_pct") or 0):.0f}%</strong>{neg_txt}{curt_txt}</div>'
            f'<span>预计谷价 P50 {float(p.get("p50_min") or 0):.0f} 元/MWh</span></div>'
        )
    peak_items = []
    for p in high_peak:
        slug = _province_slug_for(p.get("area_code", ""), p.get("name", ""))
        prov_html = f'<a href="/spot-price/{slug}/"><strong>{_esc(p.get("name"))}</strong></a>' if slug else f'<strong>{_esc(p.get("name"))}</strong>'
        peak_items.append(
            f'<div class="seo-live-item"><div>{prov_html} · {int(p.get("max_peak_hour") or 0):02d}:00 冲高概率 <strong>{float(p.get("max_peak_prob_pct") or 0):.0f}%</strong></div>'
            f'<span>P50 {float(p.get("p50_max") or 0):.0f} 元 · P90 {float(p.get("p90_max") or 0):.0f} 元/MWh</span></div>'
        )

    parts.append(
        f"""
    <section class="seo-section">
      <h2>2. 深谷低价（&lt;150 元/MWh）与晚峰冲高（≥500 元/MWh）风险预警</h2>
      <div class="seo-grid">
        <div class="seo-card">
          <h3>深谷 / 负电价关注名单</h3>
          <div class="seo-live-list">{"".join(valley_items) or '<p>当前目标日暂无显著深谷风险省份。</p>'}</div>
        </div>
        <div class="seo-card">
          <h3>晚峰冲高关注名单</h3>
          <div class="seo-live-list">{"".join(peak_items) or '<p>当前目标日晚峰整体温和，无高概率尖峰省份。</p>'}</div>
        </div>
      </div>
    </section>"""
    )

    div_items = []
    for d in model_div:
        slug = _province_slug_for(d.get("area_code", ""), d.get("name", ""))
        prov_html = f'<a href="/spot-price/{slug}/"><strong>{_esc(d.get("name"))}</strong></a>' if slug else f'<strong>{_esc(d.get("name"))}</strong>'
        div_items.append(
            f'<div class="seo-live-item"><div>{prov_html}（{_esc(str(d.get("level") or "").upper())}）· {int(d.get("peak_hour") or 12):02d}:00 净负荷模式分歧 <strong>{float(d.get("max_nl_spread_gw") or 0):.1f} GW</strong>（占负荷 {float(d.get("divergence_index_pct") or 0):.1f}%）</div>'
            f'<span>P10–P90 均宽 {float(d.get("avg_band_width") or 0):.0f} 元/MWh</span></div>'
        )
    parts.append(
        f"""
    <section class="seo-section">
      <h2>3. 四模式天气分歧度（DART 日前 / 实时套利风险）</h2>
      <div class="seo-live-list">{"".join(div_items) or '<p>ECMWF IFS / AIFS / NOAA GFS / CMA GRAPES 四套数值天气模式走势较为一致，天气引发的 DART 偏离风险较低。</p>'}</div>
    </section>"""
    )

    grid_lines = []
    if corridors:
        corr_txt = "；".join(
            f'{_esc(c.get("name"))} 峰值负载 {float(c.get("peak_loading_pct") or 0):.0f}%（拥堵 {int(c.get("congested_hours") or 0)}h）'
            for c in corridors[:4]
        )
        grid_lines.append(f'<div class="seo-live-item"><strong>跨区 / 省内输电通道拥堵</strong><span>{corr_txt}</span></div>')
    if ws_alerts:
        ws_txt = "；".join(
            f'{_esc(b.get("name"))}（{_esc(b.get("status"))}，72h 雨+雪融 {float(b.get("rain_snow_72h_mm") or 0):.0f}mm）'
            for b in ws_alerts[:4]
        )
        grid_lines.append(f'<div class="seo-live-item"><strong>18 大水电流域（90m-DEM 来水）</strong><span>{ws_txt}</span></div>')
    if nuc_gw:
        grid_lines.append(
            f'<div class="seo-live-item"><strong>全国核电可用基荷</strong><span>{float(nuc_gw):.1f} GW（沿海 20 基地实时耦合）</span></div>'
        )
    if recap.get("evaluated_dates") and recap.get("leader_model"):
        mae_str = f' · 定量电价 MAE {float(recap["price_mae_median"]):.1f} 元/MWh' if recap.get("price_mae_median") is not None else ""
        grid_lines.append(
            f'<div class="seo-live-item"><strong>近 14 日实盘复盘</strong><span>已滚动验证 {int(recap["evaluated_dates"])} 天 · 领跑模型 {_esc(str(recap["leader_model"]).upper())}（r={_esc(recap.get("leader_r"))} · 价差捕获率 {_esc(recap.get("leader_arb_capture_pct"))}%{mae_str}）</span></div>'
        )
    if grid_lines:
        parts.append(
            f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>4. 跨区输电通道拥堵、流域水电与近 14 日实盘复盘</h2>
        <a href="/#grid-map">打开全国电力全景图 →</a>
      </div>
      <div class="seo-live-list">{"".join(grid_lines)}</div>
    </section>"""
        )

    return "\n".join(parts)


def _render_archive_list(archives: list[dict[str, Any]], active_date: str = "") -> str:
    if not archives:
        return '<p class="seo-live-meta">每日 08:00 CST 自动归档最新一期盘前交易晨报，也可在 <a href="/#price?briefing=1">在线晨报弹窗</a> 实时查看。</p>'
    items = []
    for a in archives[:30]:
        d = a["target_date"]
        cur_cls = " active" if d == active_date else ""
        items.append(
            f'<div class="seo-live-item{cur_cls}">'
            f'<div><a href="/trading-briefing/{_esc(d)}/"><strong>{_esc(d)} 电力现货盘前交易晨报</strong></a>'
            f'<div style="font-size:13px;color:var(--ink-2);margin-top:2px;">{_esc(a.get("headline") or "每日 29 省现货电价预测与储能套利研判")}</div></div>'
            f'<a href="/trading-briefing/{_esc(d)}/" style="white-space:nowrap;">阅读全文 →</a>'
            f"</div>"
        )
    return f'<div class="seo-live-list">{"".join(items)}</div>'


@router.get("/trading-briefing")
def seo_trading_briefing_redirect() -> RedirectResponse:
    return RedirectResponse("/trading-briefing/", status_code=301)


@router.get("/trading-briefing/", response_class=HTMLResponse)
def seo_trading_briefing_index() -> HTMLResponse:
    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("trading-briefing-index", grid_briefing.archive_stamp(), price_store.db_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=300, must-revalidate"})

    archives = grid_briefing.list_briefing_archives(limit=60)
    latest = grid_briefing.get_briefing_archive()

    if latest:
        t_date = latest["target_date"]
        gen_at = latest.get("generated_at") or ""
        headline = latest.get("headline") or f"{t_date} 全国电力现货盘前交易研判"
        main_content = _render_briefing_sections(latest)
        hero_title = f"电力现货盘前交易晨报（{t_date}）"
        hero_lead = headline
        third_action = f'<a class="btn-secondary" href="/trading-briefing/{_esc(t_date)}/">本期归档页</a>'
    else:
        # 归档库冷启动兜底：利用已有 price.sqlite 与 storage_rank 缓存渲染实时行情速览，绝不在 Web 进程阻塞重型调度计算
        overview = _query_spot_overview_data()
        t_date = overview["latest_date"] or today_str
        gen_at = datetime.now(CST).isoformat(timespec="seconds")
        top_spreads = [p for p in overview["provinces"] if p["spread"] is not None][:6]
        lead_items = "".join(
            f'<div class="seo-live-item"><div><a href="/spot-price/{p["slug"]}/"><strong>{_esc(p["name"])}</strong></a>（{_esc(p["region"])}）· 日前均价 {_fmt_price(p["da_avg"])} 元/MWh</div>'
            f'<span>峰谷价差 <strong>{_fmt_price(p["spread"])} 元/MWh</strong></span></div>'
            for p in top_spreads
        )
        hero_title = f"中国电力现货盘前交易晨报（{t_date}）"
        hero_lead = "汇总 29 省日前电价 P10/P50/P90 预测、独立储能套利窗口、四模式天气分歧度（DART 风险）、72 条跨区输电通道拥堵与 18 大水电流域来水预警。"
        main_content = f"""
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>最新交易日（{_esc(t_date)}）高价差活跃省份速览</h2>
        <a href="/spot-price/">查看全部 29 省现货电价 →</a>
      </div>
      <div class="seo-live-list">{lead_items or '<p class="seo-live-meta" style="padding:12px 16px;">正在同步最新交易日出清电价，可点击上方按钮实时生成今日晨报。</p>'}</div>
    </section>"""
        third_action = '<a class="btn-secondary" href="/spot-price/">29 省现货电价</a>'

    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><span>每日盘前交易晨报</span></div>

    <section class="seo-hero">
      <span class="seo-badge">每日 08:00 盘前研判</span>
      <h1>{_esc(hero_title)}</h1>
      <p>{_esc(hero_lead)}</p>
      <div class="seo-actions">
        <a class="btn-primary" href="/#price?briefing=1">打开实时交易晨报</a>
        <a class="btn-secondary" href="/#grid-map">全国电力全景图</a>
        {third_action}
      </div>
    </section>

    <section class="seo-stats" aria-label="交易晨报核心维度">
      <div class="seo-stat"><strong>29 省</strong><span>P10 / P50 / P90 日前电价预测</span></div>
      <div class="seo-stat"><strong>72 条通道</strong><span>8 大电网区跨区输电拥堵推演</span></div>
      <div class="seo-stat"><strong>18 大流域</strong><span>90m-DEM 258 子流域水电与核电</span></div>
      <div class="seo-stat"><strong>{len(archives)} 期</strong><span>归档更新 · {_esc(gen_at[:16])}</span></div>
    </section>
{main_content}

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>往期盘前交易晨报归档</h2>
        <a href="/ai-skill/">通过 MCP / Webhook 自动接收 →</a>
      </div>
      {_render_archive_list(archives, active_date=latest["target_date"] if latest else "")}
    </section>

    <section class="seo-section">
      <div class="seo-section-head">
        <h2>自动化接入与 API 订阅</h2>
        <a href="/#api-ai">获取个人 API Token →</a>
      </div>
      <p>支持在后台配置飞书、钉钉、企业微信 Webhook 每日 08:00 准点推送，也可通过 Remote MCP 工具 <code>get_trading_briefing</code> 或 REST API 订阅：</p>
      <pre><code>curl -s "{_esc(public_origin())}/api/v1/energy/trading-briefing" \\
  -H "Authorization: Bearer qc_live_YOUR_TOKEN"</code></pre>
    </section>"""

    origin = public_origin()
    title = f"中国电力现货盘前交易晨报（{t_date} 储能套利高地 · 负电价预警 · 电力全景图）— 晴川观象"
    desc = (
        f"晴川观象每日 08:00 自动发布中国电力现货盘前交易晨报（最新目标日 {t_date}），涵盖 29 省日前电价预测、独立储能套利 Top 5、"
        f"深谷/负电价与晚峰冲高预警、ECMWF/GFS/GRAPES 四模式天气分歧度、跨区通道拥堵及 18 流域水电来水分析。"
    )
    keywords = "电力交易晨报,电力现货交易,电力现货预测,负电价预警,储能套利高地,全国电力全景图,DART价差风险,跨区输电拥堵,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": "晴川观象每日盘前电力现货交易晨报",
            "url": f"{origin}/trading-briefing/",
            "description": desc,
            "publisher": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
        }
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path="/trading-briefing/",
        active_nav="trading-briefing",
        cta_href="/#price?briefing=1",
        cta_label="实时晨报",
        body_html=body_html,
        seo_page_id="seo-trading-briefing",
        json_ld_items=ld,
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=300, must-revalidate"})


@router.get("/trading-briefing/{trade_date}")
def seo_trading_briefing_detail_redirect(trade_date: str):
    clean = trade_date.strip()
    if not _ISO_DATE_RE.fullmatch(clean):
        raise HTTPException(status_code=404, detail="无效的交易晨报日期")
    return RedirectResponse(f"/trading-briefing/{clean}/", status_code=301)


@router.get("/trading-briefing/{trade_date}/", response_class=HTMLResponse)
def seo_trading_briefing_detail(trade_date: str) -> HTMLResponse:
    clean = trade_date.strip()
    if not _ISO_DATE_RE.fullmatch(clean):
        raise HTTPException(status_code=404, detail="无效的交易晨报日期")

    cache_key = ("trading-briefing-day", clean, grid_briefing.archive_stamp())
    cached = _cache_get(cache_key)
    if cached is not None:
        return HTMLResponse(cached, headers={"Cache-Control": "public, max-age=600, must-revalidate"})

    br = grid_briefing.get_briefing_archive(clean)
    if br is None:
        raise HTTPException(status_code=404, detail="该交易日暂无已归档的盘前交易晨报")

    archives = grid_briefing.list_briefing_archives(limit=60)
    dates_ordered = [a["target_date"] for a in archives]
    prev_link = next_link = ""
    if clean in dates_ordered:
        idx = dates_ordered.index(clean)
        if idx + 1 < len(dates_ordered):
            prev_d = dates_ordered[idx + 1]
            prev_link = f'<a class="btn-secondary" href="/trading-briefing/{_esc(prev_d)}/">← 上一期（{_esc(prev_d)}）</a>'
        if idx > 0:
            next_d = dates_ordered[idx - 1]
            next_link = f'<a class="btn-secondary" href="/trading-briefing/{_esc(next_d)}/">下一期（{_esc(next_d)}）→</a>'

    gen_at = str(br.get("generated_at") or f"{clean}T08:00:00+08:00")
    headline = str(br.get("headline") or f"{clean} 中国电力现货盘前交易研判")
    ens_meta = br.get("ensemble_meta") or {}
    models_str = " / ".join(str(m).upper() for m in (ens_meta.get("available_models") or [br.get("model") or "ENSEMBLE"]))

    pager_html = (
        f"""    <nav class="seo-actions" aria-label="期数切换" style="margin-bottom:20px;justify-content:space-between;">
      <div>{prev_link}</div>
      <div>{next_link}</div>
    </nav>"""
        if (prev_link or next_link)
        else ""
    )

    body_html = f"""    <div class="seo-breadcrumb"><a href="/">首页</a><span>/</span><a href="/trading-briefing/">盘前交易晨报</a><span>/</span><span>{_esc(clean)}</span></div>

    <article>
      <section class="seo-hero">
        <span class="seo-badge">{_esc(clean)} · {_esc(models_str)}</span>
        <h1>{_esc(clean)} 中国电力现货盘前交易晨报</h1>
        <p>{_esc(headline)}</p>
        <div class="seo-actions">
          <a class="btn-primary" href="/#price?tab=forecast">打开电价预测看板</a>
          <a class="btn-secondary" href="/#grid-map">全国电力全景图</a>
          <a class="btn-secondary" href="/spot-price/">29 省现货电价</a>
        </div>
      </section>
{_render_briefing_sections(br)}
    </article>
{pager_html}
    <section class="seo-section">
      <div class="seo-section-head">
        <h2>往期盘前交易晨报</h2>
        <a href="/trading-briefing/">返回晨报首页 →</a>
      </div>
      {_render_archive_list(archives[:15], active_date=clean)}
    </section>"""

    origin = public_origin()
    title = f"{clean} 中国电力现货盘前交易晨报（储能套利高地与负电价预警）— 晴川观象"
    desc = f"{clean} 晴川观象电力现货盘前交易晨报：{headline}"
    keywords = f"{clean}电力现货,{clean}交易晨报,电力现货电价预测,储能套利窗口,负电价预警,晴川观象"
    ld = [
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "首页", "item": f"{origin}/"},
                {"@type": "ListItem", "position": 2, "name": "盘前交易晨报", "item": f"{origin}/trading-briefing/"},
                {"@type": "ListItem", "position": 3, "name": f"{clean} 盘前晨报", "item": f"{origin}/trading-briefing/{clean}/"},
            ],
        },
        {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": f"{clean} 中国电力现货盘前交易晨报",
            "description": desc,
            "datePublished": gen_at,
            "dateModified": str(br.get("archived_updated_at") or gen_at),
            "author": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
            "publisher": {"@type": "Organization", "name": "晴川观象", "url": f"{origin}/"},
            "mainEntityOfPage": f"{origin}/trading-briefing/{clean}/",
        },
    ]
    page_html = _render_shell(
        title=title,
        description=desc,
        keywords=keywords,
        canonical_path=f"/trading-briefing/{clean}/",
        active_nav="trading-briefing",
        cta_href="/#price?briefing=1",
        cta_label="实时晨报",
        body_html=body_html,
        seo_page_id="seo-trading-briefing",
        json_ld_items=ld,
        og_type="article",
    )
    _cache_set(cache_key, page_html)
    return HTMLResponse(page_html, headers={"Cache-Control": "public, max-age=600, must-revalidate"})


# ── 5. 动态 /sitemap.xml ────────────────────────────────────────────────────────


def build_sitemap_entries(*, data_dir: Path | None = None) -> list[dict[str, str]]:
    """收集全站需要收录的 URL 列表及其真实 lastmod（供 /sitemap.xml 与 IndexNow/百度推送共用）。"""
    origin = public_origin()
    today_str = datetime.now(CST).date().isoformat()
    overview = _query_spot_overview_data()
    latest_price = overview["latest_date"] or today_str
    prov_latest = overview["prov_latest"]
    archives = grid_briefing.list_briefing_archives(limit=180, data_dir=data_dir)
    latest_briefing = archives[0]["target_date"] if archives else latest_price

    entries: list[dict[str, str]] = [
        {"loc": f"{origin}/", "lastmod": latest_price, "changefreq": "daily", "priority": "1.0"},
        {"loc": f"{origin}/power-forecast/", "lastmod": today_str, "changefreq": "daily", "priority": "0.95"},
        {"loc": f"{origin}/spot-price/", "lastmod": latest_price, "changefreq": "daily", "priority": "0.95"},
        {"loc": f"{origin}/spot-rules/", "lastmod": latest_price, "changefreq": "weekly", "priority": "0.94"},
        {"loc": f"{origin}/vpp-storage/", "lastmod": latest_price, "changefreq": "daily", "priority": "0.92"},
        {"loc": f"{origin}/trading-briefing/", "lastmod": latest_briefing, "changefreq": "daily", "priority": "0.92"},
        {"loc": f"{origin}/weather-api/", "lastmod": today_str, "changefreq": "daily", "priority": "0.90"},
        {"loc": f"{origin}/warnings/", "lastmod": today_str, "changefreq": "hourly", "priority": "0.90"},
        {"loc": f"{origin}/nwp-api/", "lastmod": today_str, "changefreq": "daily", "priority": "0.88"},
        {"loc": f"{origin}/ai-skill/", "lastmod": today_str, "changefreq": "weekly", "priority": "0.88"},
    ]
    for p in PROVINCE_CATALOG:
        entries.append(
            {
                "loc": f"{origin}/spot-price/{p['slug']}/",
                "lastmod": prov_latest.get(p["code"]) or latest_price,
                "changefreq": "daily",
                "priority": "0.85",
            }
        )
    for p in PROVINCE_CATALOG:
        entries.append(
            {
                "loc": f"{origin}/spot-rules/{p['slug']}/",
                "lastmod": prov_latest.get(p["code"]) or latest_price,
                "changefreq": "weekly",
                "priority": "0.84",
            }
        )
    for a in archives:
        updated_day = str(a.get("updated_at") or a["target_date"])[:10]
        entries.append(
            {
                "loc": f"{origin}/trading-briefing/{a['target_date']}/",
                "lastmod": updated_day if _ISO_DATE_RE.fullmatch(updated_day) else a["target_date"],
                "changefreq": "weekly",
                "priority": "0.80",
            }
        )
    entries.append({"loc": f"{origin}/llms.txt", "lastmod": today_str, "changefreq": "weekly", "priority": "0.70"})
    return entries


@router.get("/sitemap.xml")
def dynamic_sitemap() -> Response:
    today_str = datetime.now(CST).date().isoformat()
    cache_key = ("sitemap-xml", price_store.db_stamp(), grid_briefing.archive_stamp(), today_str)
    cached = _cache_get(cache_key)
    if cached is None:
        entries = build_sitemap_entries()
        body_lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for item in entries:
            body_lines.append("  <url>")
            body_lines.append(f"    <loc>{_esc(item['loc'])}</loc>")
            body_lines.append(f"    <lastmod>{_esc(item['lastmod'])}</lastmod>")
            body_lines.append(f"    <changefreq>{_esc(item['changefreq'])}</changefreq>")
            body_lines.append(f"    <priority>{_esc(item['priority'])}</priority>")
            body_lines.append("  </url>")
        body_lines.append("</urlset>\n")
        cached = _cache_set(cache_key, "\n".join(body_lines))
    return Response(
        content=cached,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=1800, must-revalidate"},
    )


# ── 6. IndexNow 验证密钥托管与 Worker 定时主动推送（IndexNow + 百度普通收录） ─────


@router.get("/{key_name}.txt", response_class=PlainTextResponse)
def indexnow_key_file(key_name: str) -> PlainTextResponse:
    expected = indexnow_key()
    if key_name != expected:
        raise HTTPException(status_code=404, detail="Not Found")
    return PlainTextResponse(
        content=expected,
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _is_public_https_origin(origin: str) -> bool:
    parsed = urlparse(origin)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    if host in ("localhost", "127.0.0.1") or host.endswith((".local", ".internal", ".localhost")):
        return False
    return "." in host


def _compute_push_signature(urls: list[str], latest_price: str, latest_briefing: str) -> str:
    raw = f"{latest_price}|{latest_briefing}|{len(urls)}|" + "|".join(urls[:60])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def push_seo_updates_once(*, force: bool = False, data_dir: Path | None = None) -> dict[str, Any]:
    """检测新增交易日行情或晨报归档，幂等向 IndexNow（必应等）及百度普通收录 API 推送 URL。"""
    origin = public_origin()
    if not _is_public_https_origin(origin):
        return {"skipped": "non_public_origin"}

    entries = await asyncio.to_thread(build_sitemap_entries, data_dir=data_dir)
    urls = [e["loc"] for e in entries if not e["loc"].endswith("/llms.txt")]
    overview = await asyncio.to_thread(_query_spot_overview_data)
    archives = await asyncio.to_thread(grid_briefing.list_briefing_archives, limit=1, data_dir=data_dir)
    latest_price = str(overview.get("latest_date") or "")
    latest_briefing = str(archives[0]["target_date"]) if archives else ""
    sig = _compute_push_signature(urls, latest_price, latest_briefing)

    results: dict[str, Any] = {"signature": sig, "url_count": len(urls)}

    # 1) IndexNow（必应 / Yandex / Seznam / Naver 实时通知）
    indexnow_enabled = (os.getenv("SEO_INDEXNOW_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off"))
    if indexnow_enabled:
        prev = await asyncio.to_thread(grid_briefing.get_seo_push_state, "indexnow", data_dir=data_dir)
        if force or not prev or prev.get("last_signature") != sig:
            key = indexnow_key()
            host = urlparse(origin).hostname or ""
            payload = {
                "host": host,
                "key": key,
                "keyLocation": f"{origin}/{key}.txt",
                "urlList": urls[:200],
            }
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post("https://api.indexnow.org/indexnow", json=payload)
                ok = resp.status_code in (200, 202)
                status_txt = f"HTTP {resp.status_code}"
                if ok:
                    await asyncio.to_thread(
                        grid_briefing.set_seo_push_state,
                        "indexnow",
                        signature=sig,
                        status=status_txt,
                        count=len(payload["urlList"]),
                        data_dir=data_dir,
                    )
                    log.info("IndexNow 推送成功：%d 条 URL（%s）", len(payload["urlList"]), status_txt)
                else:
                    log.warning("IndexNow 推送返回 %s: %s", resp.status_code, resp.text[:160])
                results["indexnow"] = {"ok": ok, "status": status_txt, "count": len(payload["urlList"])}
            except Exception as exc:
                log.warning("IndexNow 推送异常：%s", exc)
                results["indexnow"] = {"ok": False, "error": str(exc)}
        else:
            results["indexnow"] = {"skipped": "unchanged"}

    # 2) 百度搜索资源平台普通收录 API（配置 BAIDU_PUSH_TOKEN 后自动启用）
    baidu_token = (os.getenv("BAIDU_PUSH_TOKEN") or "").strip()
    if baidu_token:
        prev_bd = await asyncio.to_thread(grid_briefing.get_seo_push_state, "baidu", data_dir=data_dir)
        if force or not prev_bd or prev_bd.get("last_signature") != sig:
            # 百度普通收录配额有限，优先推送核心专题、最新 1 期晨报与 29 省现货页（最多 50 条）
            batch = urls[:50]
            endpoint = f"http://data.zz.baidu.com/urls?site={origin}&token={baidu_token}"
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        endpoint,
                        content="\n".join(batch).encode("utf-8"),
                        headers={"Content-Type": "text/plain"},
                    )
                ok = resp.status_code == 200
                status_txt = f"HTTP {resp.status_code}: {resp.text[:120]}"
                if ok:
                    await asyncio.to_thread(
                        grid_briefing.set_seo_push_state,
                        "baidu",
                        signature=sig,
                        status=status_txt,
                        count=len(batch),
                        data_dir=data_dir,
                    )
                    log.info("百度普通收录推送成功：%d 条 URL（%s）", len(batch), status_txt)
                else:
                    log.warning("百度普通收录推送失败：%s", status_txt)
                results["baidu"] = {"ok": ok, "status": status_txt, "count": len(batch)}
            except Exception as exc:
                log.warning("百度普通收录推送异常：%s", exc)
                results["baidu"] = {"ok": False, "error": str(exc)}
        else:
            results["baidu"] = {"skipped": "unchanged"}

    return results


async def seo_push_loop() -> None:
    """Worker 后台定时推送循环：每 2 小时检查是否有新电价或新晨报并幂等推送至搜索引擎。"""
    await asyncio.sleep(90.0)
    while True:
        try:
            await push_seo_updates_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("seo_push_loop skipped: %s", exc)
        await asyncio.sleep(7200.0)
