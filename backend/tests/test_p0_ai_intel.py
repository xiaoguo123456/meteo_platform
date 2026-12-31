"""P0-2 单元测试：08:00 晨报 LLM 交易策略综述、防幻觉 URL 白名单、异常电价自动检测与归因。"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import main as main_mod
from app import seo
from app.grid import ai_intel, briefing
from app.price import nexus, store as price_store
from app.stations import llm_client, tavily_pool

CST = timezone(timedelta(hours=8))


def _make_96_rows(da_24: list[float], rt_24: list[float | None]) -> list[dict]:
    rows = []
    for h in range(24):
        for q in range(4):
            end = h * 60 + (q + 1) * 15
            rows.append(
                {
                    "slot_end": end,
                    "raw_time": f"{end // 60:02d}:{end % 60:02d}",
                    "day_ahead": float(da_24[h]),
                    "real_time": None if rt_24[h] is None else float(rt_24[h]),
                }
            )
    return rows


class AiIntelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.price_dir = self.tmp_dir / "price"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.price_dir.mkdir(parents=True, exist_ok=True)
        briefing._INITIALIZED_PATHS.clear()
        briefing._BRIEFING_CACHE.clear()

    def tearDown(self) -> None:
        briefing._INITIALIZED_PATHS.clear()
        briefing._BRIEFING_CACHE.clear()
        self._tmp.cleanup()

    def test_briefing_ai_strategy_whitelist_caching_and_markdown(self) -> None:
        sample_br = {
            "generated_at": "2026-12-29T07:45:00+08:00",
            "target_date": "2026-12-30",
            "model": "ensemble",
            "headline": "2026-12-30 有 25 个交易区可估价",
            "sections": {
                "top_arbitrage": [
                    {
                        "area_code": "320000000000",
                        "name": "江苏",
                        "recommendation": "建议 2 充 2 放",
                        "best_net_per_mwh": 195.0,
                        "best_net_wan": 0.39,
                        "p50_min": 110.0,
                        "p50_max": 520.0,
                        "p50_spread": 410.0,
                        "charge_windows": "11:00-14:00",
                        "discharge_windows": "18:00-20:00",
                    }
                ],
                "deep_valley_watchlist": [],
                "high_peak_watchlist": [],
                "model_divergence_alerts": [],
                "corridor_congestion": [],
                "watershed_hydro_alerts": [],
                "national_nuclear_gw": 58.2,
                "d1_verification_recap": {},
            },
        }

        real_url = "https://www.nea.gov.cn/2026-12/real-notice.htm"
        fake_url = "https://hallucinated.example.com/fake-news"

        mock_tavily = AsyncMock(
            return_value=[
                {"url": real_url, "title": "某特高压直流开展年度检修", "content": "预计降功率运行2天", "published_date": "2026-12-29"}
            ]
        )
        mock_llm = AsyncMock(
            return_value=(
                {
                    "headline": "明日江苏峰谷差 410 元确定性高，重点把握午充晚放。",
                    "bullets": [
                        {"tag": "确定性机会", "text": "江苏四模式一致度高，11:00-14:00 低谷可满充，晚峰 18:00-20:00 冲高至 520 元。"},
                        {"tag": "电网动态", "text": "关注华东受入直流检修对晚峰顶峰空间的边际收紧影响。"},
                    ],
                    "external_events": [
                        {"title": "某特高压直流开展年度检修", "url": real_url, "impact": "受端晚峰紧平衡加剧"},
                        {"title": "模型捏造的链接", "url": fake_url, "impact": "不应通过校验"},
                    ],
                },
                {"total_tokens": 350},
            )
        )

        with (
            patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-flash"}),
            patch.object(llm_client, "chat_json", mock_llm),
            patch.object(tavily_pool, "get_tavily_pool_status", return_value={"configured": True, "healthy_keys": 2}),
            patch.object(tavily_pool, "search_tavily", mock_tavily),
        ):
            strat = asyncio.run(ai_intel.generate_briefing_ai_strategy(sample_br, data_dir=self.data_dir))
            self.assertIsNotNone(strat)
            self.assertEqual(len(strat["bullets"]), 2)
            # 幻觉链接被严格拦截，只保留白名单真实链接
            self.assertEqual([e["url"] for e in strat["external_events"]], [real_url])

            # 二次调用命中 SQLite 缓存，绝不重复调 LLM
            strat2 = asyncio.run(ai_intel.generate_briefing_ai_strategy(sample_br, data_dir=self.data_dir))
            self.assertEqual(mock_llm.await_count, 1)
            self.assertEqual(strat2["headline"], strat["headline"])

        # 验证 Markdown 与 SSR 渲染正常输出策略内容
        enriched = {**sample_br, "ai_strategy": strat}
        md = briefing.render_briefing_markdown(enriched)
        self.assertIn("盘前交易策略综述", md)
        self.assertIn(real_url, md)
        self.assertNotIn(fake_url, md)

        ssr_html = seo._render_briefing_sections(enriched)
        self.assertIn("盘前交易策略综述", ssr_html)
        self.assertIn("江苏四模式一致度高", ssr_html)

    def test_briefing_ai_graceful_fallback_when_unconfigured(self) -> None:
        with patch.object(llm_client, "get_llm_config", return_value={"configured": False}):
            res = asyncio.run(
                ai_intel.generate_briefing_ai_strategy({"target_date": "2026-12-30", "sections": {}}, data_dir=self.data_dir)
            )
            self.assertIsNone(res)

    def test_detect_and_attribute_price_anomalies_with_idempotency(self) -> None:
        today = datetime.now(CST).date()
        d_anom = (today - timedelta(days=1)).isoformat()
        d_norm = (today - timedelta(days=1)).isoformat()

        with patch.object(price_store, "ROOT", self.price_dir):
            price_store.initialize()
            # 1) 山东：午间 4h 深度负电价 (-50 元) -> 必须检出「深度负价」
            sd_da = [260.0] * 11 + [-50.0, -50.0, -50.0, -50.0] + [280.0] * 9
            price_store.save_curve("370000000000", d_anom, _make_96_rows(sd_da, [None] * 24), "2026-12-29T23:55:00+00:00")

            # 2) 广东：晚峰 780 元 + 实时比日前高 85 元 -> 必须检出「极端尖峰」和「DART大幅偏离」
            gd_da = [310.0] * 17 + [780.0, 760.0, 720.0] + [320.0] * 4
            gd_rt = [v + 85.0 for v in gd_da]
            price_store.save_curve("440000000000", d_anom, _make_96_rows(gd_da, gd_rt), "2026-12-29T23:55:00+00:00")

            # 3) 江苏：平稳正常日 (240~360 元, DART +5 元) -> 不应误报异常
            js_da = [240.0 if 11 <= h <= 14 else (360.0 if 18 <= h <= 20 else 300.0) for h in range(24)]
            js_rt = [v + 5.0 for v in js_da]
            price_store.save_curve("320000000000", d_norm, _make_96_rows(js_da, js_rt), "2026-12-29T23:55:00+00:00")

            cands = ai_intel.detect_price_anomalies(lookback_days=3, max_candidates=5, data_dir=self.data_dir)
            found_codes = {c["area_code"]: c["trigger_tags"] for c in cands}
            self.assertIn("370000000000", found_codes)
            self.assertIn("深度负价", found_codes["370000000000"])
            self.assertIn("440000000000", found_codes)
            self.assertIn("极端尖峰", found_codes["440000000000"])
            self.assertIn("DART大幅偏离", found_codes["440000000000"])
            self.assertNotIn("320000000000", found_codes)

            news_url = "https://www.cpnn.com.cn/news/2026-12/gd-spot.html"
            mock_tv = AsyncMock(
                return_value=[{"url": news_url, "title": "省内主力机组检修致晚峰偏紧", "content": "晚峰电价走高", "published_date": d_anom}]
            )
            mock_llm = AsyncMock(
                return_value=(
                    {
                        "primary_driver": "grid_policy",
                        "confidence": "high",
                        "summary": "主力机组检修叠加晚峰负荷走高，推升实时与日前尖峰电价。",
                        "factors": ["公开报道显示省内机组检修", "晚峰 17-19 时段供需偏紧"],
                        "sources": [
                            {"title": "省内主力机组检修致晚峰偏紧", "url": news_url},
                            {"title": "捏造来源", "url": "https://fake.invalid/no"},
                        ],
                    },
                    {"total_tokens": 220},
                )
            )
            with (
                patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-flash"}),
                patch.object(llm_client, "chat_json", mock_llm),
                patch.object(tavily_pool, "get_tavily_pool_status", return_value={"configured": True, "healthy_keys": 1}),
                patch.object(tavily_pool, "search_tavily", mock_tv),
            ):
                done = asyncio.run(ai_intel.run_daily_anomaly_attributions(lookback_days=3, max_per_run=5, data_dir=self.data_dir))
                self.assertEqual(len(done), 2)
                # 再次运行应完全幂等，返回空列表且不再调用 LLM
                prev_calls = mock_llm.await_count
                done2 = asyncio.run(ai_intel.run_daily_anomaly_attributions(lookback_days=3, max_per_run=5, data_dir=self.data_dir))
                self.assertEqual(done2, [])
                self.assertEqual(mock_llm.await_count, prev_calls)

            # 验证缓存读取与 URL 白名单过滤
            gd_attr = ai_intel.get_price_attribution("440000000000", d_anom, data_dir=self.data_dir)
            self.assertIsNotNone(gd_attr)
            self.assertEqual(gd_attr["primary_driver_label"], "电网/政策外生主导")
            self.assertEqual([s["url"] for s in gd_attr["sources"]], [news_url])
            self.assertIsNone(ai_intel.get_price_attribution("320000000000", d_norm, data_dir=self.data_dir))

    def test_admin_ai_intel_requires_admin_auth(self) -> None:
        client = TestClient(main_mod.app)
        resp = client.post("/api/admin/ai-intel/run?scope=briefing")
        self.assertIn(resp.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
