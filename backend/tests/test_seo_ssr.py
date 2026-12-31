"""针对服务端直出（SSR）SEO 垂直专栏、29 省现货电价页、每日晨报归档、动态 Sitemap、IndexNow/百度推送与 Nginx Soft-404 防护的单元测试。"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import analytics_attr, seo
from app.config import get_settings
from app.grid import briefing as grid_briefing
from app.price import arbitrage as price_arb
from app.price import fetcher as price_fetcher
from app.price import rules as price_rules
from app.price import store as price_store

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_96_slots(base_price: float, valley: float, peak: float) -> list[dict]:
    slots = []
    for i in range(96):
        end = (i + 1) * 15
        h = (i * 15) // 60
        if 11 <= h <= 14:
            da = valley
        elif 18 <= h <= 21:
            da = peak
        else:
            da = base_price
        rt = round(da + 12.0, 2)
        slots.append(
            {
                "slot_end": end,
                "raw_time": f"{end // 60:02d}:{end % 60:02d}",
                "day_ahead": float(da),
                "real_time": float(rt),
            }
        )
    return slots


class SeoSsrAndSitemapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.price_root = self.root / "price"
        self.orig_price_root = price_store.ROOT
        price_store.ROOT = self.price_root
        price_store._initialized.clear()
        grid_briefing._INITIALIZED_PATHS.clear()
        price_arb._curves_cache["stamp"] = None
        price_arb._curves_cache["data"] = None
        price_arb._rank_cache.clear()
        price_arb._detail_cache.clear()
        price_rules._live_cache["stamp"] = None
        price_rules._live_cache["data"] = None
        seo.clear_ssr_cache()

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "METEO_DATA_DIR": str(self.root),
                "METEO_PUBLIC_ORIGIN": "https://meteo.weishenai.cn",
                "SEO_INDEXNOW_KEY": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                "SEO_INDEXNOW_ENABLED": "true",
            },
            clear=False,
        )
        self.env_patch.start()
        get_settings.cache_clear()

        price_store.initialize()
        price_store.save_curve("140000000000", "2026-12-29", _make_96_slots(310.0, 60.0, 520.0), "2026-12-29T18:00:00+08:00")
        price_store.save_curve("140000000000", "2026-12-30", _make_96_slots(320.0, 40.0, 560.0), "2026-12-30T10:00:00+08:00")
        price_store.save_curve("370000000000", "2026-12-30", _make_96_slots(290.0, -45.0, 510.0), "2026-12-30T10:00:00+08:00")
        price_store.save_curve("320000000000", "2026-12-30", _make_96_slots(350.0, 120.0, 490.0), "2026-12-30T10:00:00+08:00")
        price_store.save_averages(
            "2026-12-30",
            "day_ahead",
            [
                {
                    "area_code": "140000000000",
                    "area_name": "山西",
                    "average_price": 325.5,
                    "solar_mechanism_price": 260.0,
                    "wind_mechanism_price": 280.0,
                    "market_reference_price": 330.0,
                },
                {
                    "area_code": "370000000000",
                    "area_name": "山东",
                    "average_price": 270.0,
                    "solar_mechanism_price": 240.0,
                    "wind_mechanism_price": 255.0,
                    "market_reference_price": 295.0,
                },
            ],
            "2026-12-30T10:00:00+08:00",
        )

        app = FastAPI()
        app.include_router(seo.router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.env_patch.stop()
        get_settings.cache_clear()
        price_store.ROOT = self.orig_price_root
        price_store._initialized.clear()
        grid_briefing._INITIALIZED_PATHS.clear()
        price_arb._curves_cache["stamp"] = None
        price_arb._curves_cache["data"] = None
        price_arb._rank_cache.clear()
        price_arb._detail_cache.clear()
        price_rules._live_cache["stamp"] = None
        price_rules._live_cache["data"] = None
        seo.clear_ssr_cache()
        self.tmp.cleanup()

    def test_province_catalog_covers_all_29_fetcher_areas(self) -> None:
        fetcher_codes = {a["code"] for a in price_fetcher.AREAS}
        catalog_codes = {p["code"] for p in seo.PROVINCE_CATALOG}
        self.assertEqual(catalog_codes, fetcher_codes)
        self.assertEqual(len(seo.PROVINCE_BY_SLUG), len(seo.PROVINCE_CATALOG))

    def test_spot_price_index_and_province_pages_and_404(self) -> None:
        # 1. 无末尾斜杠应 301 重定向至规范路径
        r_redir = self.client.get("/spot-price", follow_redirects=False)
        self.assertEqual(r_redir.status_code, 301)
        self.assertEqual(r_redir.headers["location"], "/spot-price/")

        # 2. 29 省现货电价总览页直出真实行情、负价标签、储能排行与全量分省链接
        r_idx = self.client.get("/spot-price/")
        self.assertEqual(r_idx.status_code, 200)
        body = r_idx.text
        self.assertIn("2026-12-30", body)
        self.assertIn('href="/spot-price/shanxi/"', body)
        self.assertIn('href="/spot-price/shandong/"', body)
        self.assertIn('href="/spot-price/jiangsu/"', body)
        self.assertIn("负价", body)
        self.assertIn('data-seo-page="seo-spot-price"', body)
        self.assertIn('"@type":"Dataset"', body)
        self.assertIn("https://meteo.weishenai.cn/spot-price/", body)

        # 3. 单省分省页：301 规范化 + 24 小时汇总 + 近 14 日历史 + 深链跳转
        r_p_redir = self.client.get("/spot-price/shanxi", follow_redirects=False)
        self.assertEqual(r_p_redir.status_code, 301)
        self.assertEqual(r_p_redir.headers["location"], "/spot-price/shanxi/")

        r_sx = self.client.get("/spot-price/shanxi/")
        self.assertEqual(r_sx.status_code, 200)
        sx = r_sx.text
        self.assertIn("山西电力现货电价查询", sx)
        self.assertIn("520.0", sx)  # 峰谷价差 560 - 40 = 520.0
        self.assertIn("00:00–01:00", sx)
        self.assertIn("2026-12-29", sx)
        self.assertIn("/#price?area=140000000000", sx)
        self.assertIn('href="/spot-rules/shanxi/"', sx)
        self.assertIn('"@type":"BreadcrumbList"', sx)

        # 4. 未知省份必须返回真实 404
        self.assertEqual(self.client.get("/spot-price/unknown-prov/").status_code, 404)
        self.assertEqual(self.client.get("/spot-price/unknown-prov", follow_redirects=False).status_code, 404)

    def test_spot_rules_index_and_province_pages_and_404(self) -> None:
        # 1. 无末尾斜杠 301 重定向
        r_redir = self.client.get("/spot-rules", follow_redirects=False)
        self.assertEqual(r_redir.status_code, 301)
        self.assertEqual(r_redir.headers["location"], "/spot-rules/")

        # 2. 全国 29 省规则总览页 + 内嵌 136/114 测算器 + 全量分省链接
        r_idx = self.client.get("/spot-rules/")
        self.assertEqual(r_idx.status_code, 200)
        body = r_idx.text
        self.assertIn('data-seo-page="seo-spot-rules"', body)
        self.assertIn('"@type":"Dataset"', body)
        self.assertIn('id="policy-calc"', body)
        self.assertIn('href="/spot-rules/shandong/"', body)
        self.assertIn('href="/spot-rules/shanxi/"', body)
        self.assertIn('href="/spot-rules/mengxi/"', body)
        self.assertIn("负电价", body)
        self.assertIn("17 省区", body)
        self.assertIn("9 省区", body)

        # 3. 单省规则页：301 规范化 + JSON-LD + 内嵌测算器 + 主站深链 + 政策依据
        r_p_redir = self.client.get("/spot-rules/shandong", follow_redirects=False)
        self.assertEqual(r_p_redir.status_code, 301)
        self.assertEqual(r_p_redir.headers["location"], "/spot-rules/shandong/")

        r_sd = self.client.get("/spot-rules/shandong/")
        self.assertEqual(r_sd.status_code, 200)
        sd = r_sd.text
        self.assertIn("山东电力现货交易规则", sd)
        self.assertIn("政策依据", sd)
        self.assertIn("鲁发改价格〔2026〕149号", sd)
        self.assertIn('data-seo-page="seo-spot-rules"', sd)
        self.assertIn('id="policy-calc"', sd)
        self.assertIn("/#rules?area=370000000000", sd)
        self.assertIn('href="/spot-price/shandong/"', sd)
        self.assertIn('"@type":"BreadcrumbList"', sd)
        self.assertIn('"@type":"FAQPage"', sd)

        # 4. 未知省份必须返回真实 404
        self.assertEqual(self.client.get("/spot-rules/unknown-prov/").status_code, 404)
        self.assertEqual(self.client.get("/spot-rules/unknown-prov", follow_redirects=False).status_code, 404)

    def test_vpp_storage_ssr_page(self) -> None:
        r_redir = self.client.get("/vpp-storage", follow_redirects=False)
        self.assertEqual(r_redir.status_code, 301)
        self.assertEqual(r_redir.headers["location"], "/vpp-storage/")

        r = self.client.get("/vpp-storage/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("虚拟电厂与独立储能现货套利收益测算", r.text)
        self.assertIn("HiGHS 线性规划", r.text)
        self.assertIn('href="/spot-price/shandong/"', r.text)
        self.assertIn('data-seo-page="seo-vpp-storage"', r.text)

    def test_trading_briefing_cold_fallback_archive_xss_and_404(self) -> None:
        # 归档为空时 /trading-briefing/ 仍能优雅返回 200 实时速览
        r_cold = self.client.get("/trading-briefing/")
        self.assertEqual(r_cold.status_code, 200)
        self.assertIn("电力现货盘前交易晨报", r_cold.text)
        self.assertIn('data-seo-page="seo-trading-briefing"', r_cold.text)

        # 写入两期归档（其中包含潜在 XSS 字符用于校验转义）
        b1 = {
            "target_date": "2026-12-29",
            "generated_at": "2026-12-29T08:00:00+08:00",
            "model": "ensemble",
            "headline": "2026-12-29 山东、山西储能套利居前",
            "markdown": "## 2026-12-29",
            "sections": {
                "top_arbitrage": [
                    {
                        "area_code": "140000000000",
                        "name": "山西",
                        "recommendation": "两充两放",
                        "best_net_per_mwh": 420.0,
                        "best_net_wan": 0.84,
                        "p50_min": 50.0,
                        "p50_max": 540.0,
                        "p50_spread": 490.0,
                        "charge_windows": "11:00-14:00",
                        "discharge_windows": "18:00-21:00",
                    }
                ],
                "deep_valley_watchlist": [],
                "high_peak_watchlist": [],
                "model_divergence_alerts": [],
                "corridor_congestion": [],
                "watershed_hydro_alerts": [],
                "national_nuclear_gw": 56.2,
                "d1_verification_recap": {},
            },
        }
        b2 = {
            **b1,
            "target_date": "2026-12-30",
            "generated_at": "2026-12-30T08:00:00+08:00",
            "headline": "2026-12-30 山东深谷预警 <script>alert(1)</script>",
            "markdown": "## 2026-12-30",
        }
        self.assertTrue(grid_briefing.save_briefing_archive(b1, data_dir=self.root))
        self.assertTrue(grid_briefing.save_briefing_archive(b2, data_dir=self.root))
        seo.clear_ssr_cache()

        r_idx = self.client.get("/trading-briefing/")
        self.assertEqual(r_idx.status_code, 200)
        self.assertIn("2026-12-30", r_idx.text)
        self.assertIn("/trading-briefing/2026-12-29/", r_idx.text)
        self.assertNotIn("<script>alert(1)</script>", r_idx.text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", r_idx.text)

        # 单期文章页 + 上一期链接 + NewsArticle JSON-LD
        r_d_redir = self.client.get("/trading-briefing/2026-12-30", follow_redirects=False)
        self.assertEqual(r_d_redir.status_code, 301)
        self.assertEqual(r_d_redir.headers["location"], "/trading-briefing/2026-12-30/")

        r_day = self.client.get("/trading-briefing/2026-12-30/")
        self.assertEqual(r_day.status_code, 200)
        self.assertIn('"@type":"NewsArticle"', r_day.text)
        self.assertIn("/trading-briefing/2026-12-29/", r_day.text)
        self.assertIn('href="/spot-price/shanxi/"', r_day.text)

        # 不存在或非法日期返回 404
        self.assertEqual(self.client.get("/trading-briefing/2099-01-01/").status_code, 404)
        self.assertEqual(self.client.get("/trading-briefing/not-a-date/").status_code, 404)

    def test_dynamic_sitemap_and_indexnow_key_and_idempotent_push(self) -> None:
        grid_briefing.save_briefing_archive(
            {
                "target_date": "2026-12-30",
                "generated_at": "2026-12-30T08:00:00+08:00",
                "headline": "测试晨报",
                "markdown": "## 测试",
                "sections": {},
            },
            data_dir=self.root,
        )
        seo.clear_ssr_cache()

        r_sm = self.client.get("/sitemap.xml")
        self.assertEqual(r_sm.status_code, 200)
        self.assertIn("application/xml", r_sm.headers["content-type"])
        root = ET.fromstring(r_sm.text)
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = {el.text for el in root.findall("s:url/s:loc", ns)}
        for expected in (
            "https://meteo.weishenai.cn/",
            "https://meteo.weishenai.cn/power-forecast/",
            "https://meteo.weishenai.cn/spot-price/",
            "https://meteo.weishenai.cn/spot-rules/",
            "https://meteo.weishenai.cn/vpp-storage/",
            "https://meteo.weishenai.cn/trading-briefing/",
            "https://meteo.weishenai.cn/trading-briefing/2026-12-30/",
            "https://meteo.weishenai.cn/spot-price/shanxi/",
            "https://meteo.weishenai.cn/spot-price/shandong/",
            "https://meteo.weishenai.cn/spot-price/jiangsu/",
            "https://meteo.weishenai.cn/spot-rules/shanxi/",
            "https://meteo.weishenai.cn/spot-rules/shandong/",
            "https://meteo.weishenai.cn/llms.txt",
        ):
            self.assertIn(expected, locs)
        # 1 首页 + 9 专题 + 29 省现货电价 + 29 省现货规则 + 1 晨报 + 1 llms.txt = 70
        self.assertEqual(len(locs), 70)

        # IndexNow Key 校验端点
        r_key = self.client.get("/a1b2c3d4e5f60718293a4b5c6d7e8f90.txt")
        self.assertEqual(r_key.status_code, 200)
        self.assertEqual(r_key.text, "a1b2c3d4e5f60718293a4b5c6d7e8f90")
        self.assertEqual(self.client.get("/wrongkey1234567890.txt").status_code, 404)

        # 幂等推送：首次推送 IndexNow + 百度，第二次签名未变则跳过
        posted: list[tuple[str, object]] = []

        class _FakeResp:
            status_code = 200
            text = '{"success": 69}'

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, **kwargs):
                posted.append((url, kwargs))
                return _FakeResp()

        with mock.patch.dict(os.environ, {"BAIDU_PUSH_TOKEN": "demo_baidu_token"}, clear=False):
            with mock.patch.object(seo.httpx, "AsyncClient", _FakeAsyncClient):
                res1 = asyncio.run(seo.push_seo_updates_once(data_dir=self.root))
                res2 = asyncio.run(seo.push_seo_updates_once(data_dir=self.root))

        self.assertTrue(res1["indexnow"]["ok"])
        self.assertTrue(res1["baidu"]["ok"])
        self.assertEqual(len(posted), 2)
        self.assertEqual(posted[0][0], "https://api.indexnow.org/indexnow")
        self.assertIn("data.zz.baidu.com/urls", posted[1][0])
        self.assertEqual(res2["indexnow"], {"skipped": "unchanged"})
        self.assertEqual(res2["baidu"], {"skipped": "unchanged"})

    def test_analytics_and_nginx_hardening(self) -> None:
        self.assertIn("rules", analytics_attr.VALID_PAGES)
        for page_key in ("seo-spot-price", "seo-spot-rules", "seo-vpp-storage", "seo-trading-briefing"):
            self.assertIn(page_key, analytics_attr.VALID_PAGES)
            self.assertIn(page_key, analytics_attr.SEO_PAGE_LABELS)

        for conf_path in (REPO_ROOT / "deploy/nginx/qingchuan-site.conf", REPO_ROOT / "frontend/nginx.conf"):
            text = conf_path.read_text(encoding="utf-8")
            self.assertIn("location = /sitemap.xml", text, str(conf_path))
            self.assertIn('location ~ "^/[A-Za-z0-9-]{16,128}\\.txt$"', text, str(conf_path))
            self.assertIn("spot-price|vpp-storage|trading-briefing|spot-rules", text, str(conf_path))
            self.assertIn("location ~ ^/\\.", text, str(conf_path))
            self.assertIn("location ^~ /.well-known/", text, str(conf_path))
            self.assertIn("try_files $uri $uri/ =404;", text, str(conf_path))
            self.assertNotIn("try_files $uri $uri/ /index.html;", text, str(conf_path))


if __name__ == "__main__":
    unittest.main()
