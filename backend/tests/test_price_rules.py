"""针对全国 29 省现货交易规则、136/114 号文参数底座及只读 API 的单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import seo
from app.price import api as price_api
from app.price import arbitrage as price_arb
from app.price import fetcher as price_fetcher
from app.price import rules as price_rules
from app.price import store as price_store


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
        slots.append(
            {
                "slot_end": end,
                "raw_time": f"{end // 60:02d}:{end % 60:02d}",
                "day_ahead": float(da),
                "real_time": float(da + 15.0),
            }
        )
    return slots


class PriceRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_price_root = price_store.ROOT
        price_store.ROOT = self.root / "price"
        price_store._initialized.clear()
        price_arb._curves_cache["stamp"] = None
        price_arb._curves_cache["data"] = None
        price_arb._rank_cache.clear()
        price_arb._detail_cache.clear()
        price_rules._live_cache["stamp"] = None
        price_rules._live_cache["data"] = None

        price_store.initialize()
        price_store.save_curve("370000000000", "2026-12-30", _make_96_slots(290.0, -50.0, 520.0), "2026-12-30T10:00:00+08:00")
        price_store.save_averages(
            "2026-12-30",
            "day_ahead",
            [
                {
                    "area_code": "370000000000",
                    "area_name": "山东",
                    "average_price": 275.0,
                    "solar_mechanism_price": 228.5,
                    "wind_mechanism_price": 316.0,
                    "market_reference_price": 295.0,
                },
            ],
            "2026-12-30T10:00:00+08:00",
        )

        app = FastAPI()
        app.include_router(price_api.router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        price_store.ROOT = self.orig_price_root
        price_store._initialized.clear()
        price_arb._curves_cache["stamp"] = None
        price_arb._curves_cache["data"] = None
        price_arb._rank_cache.clear()
        price_arb._detail_cache.clear()
        price_rules._live_cache["stamp"] = None
        price_rules._live_cache["data"] = None
        self.tmp.cleanup()

    def test_29_province_parity_with_fetcher_and_seo_catalog(self) -> None:
        fetcher_codes = {a["code"] for a in price_fetcher.AREAS}
        seo_codes = {p["code"] for p in seo.PROVINCE_CATALOG}
        seo_slugs = {p["code"]: p["slug"] for p in seo.PROVINCE_CATALOG}
        rule_codes = {r["area_code"] for r in price_rules.PROVINCE_RULES}

        self.assertEqual(len(price_rules.PROVINCE_RULES), 29)
        self.assertEqual(rule_codes, fetcher_codes)
        self.assertEqual(rule_codes, seo_codes)
        for r in price_rules.PROVINCE_RULES:
            self.assertEqual(r["slug"], seo_slugs[r["area_code"]], f"slug mismatch for {r['name']}")
            self.assertLessEqual(r["spot"]["clear_floor"], r["spot"]["clear_ceiling"])
            self.assertGreater(r["mech_136"]["stock_price"], 0)
            self.assertGreater(r["storage_114"]["peak_hours"], 0)
            self.assertIn(r["storage_114"].get("policy_status"), {"enacted", "draft", "national_default"})
            self.assertTrue(r.get("policy_refs"), f"policy_refs missing for {r['name']}")

    def test_list_rules_filters_and_live_enrichment(self) -> None:
        resp = self.client.get("/api/price/rules")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("max-age=300", resp.headers.get("cache-control", ""))
        payload = resp.json()
        self.assertEqual(payload["updated_at"], "2026-12-31")
        self.assertEqual(payload["summary"]["total"], 29)
        self.assertEqual(payload["summary"]["formal_count"], 17)
        self.assertEqual(payload["summary"]["continuous_count"], 12)
        self.assertEqual(payload["summary"]["negative_count"], 9)
        self.assertEqual(payload["summary"]["explicit_storage_cap_count"], 16)
        self.assertEqual(payload["summary"]["enacted_storage_cap_count"], 10)
        self.assertEqual(payload["summary"]["draft_storage_cap_count"], 6)
        self.assertEqual(len(payload["items"]), 29)

        # 山东实盘数据应正确注入 live 与 calc_defaults
        sd = next(i for i in payload["items"] if i["slug"] == "shandong")
        self.assertEqual(sd["live"]["latest_date"], "2026-12-30")
        self.assertEqual(sd["live"]["avg_spread_30d"], 570.0)  # 520 - (-50)
        self.assertGreater(sd["live"]["neg_hours_30d"], 0)
        self.assertEqual(sd["live"]["live_solar_mech"], 228.5)
        self.assertEqual(sd["calc_defaults"]["solar"]["mech_price"], 228.5)
        self.assertEqual(sd["calc_defaults"]["storage"]["spread_yuan_mwh"], 570.0)

        # 关键省份核验纠偏回归断言
        by_slug = {i["slug"]: i for i in payload["items"]}
        self.assertEqual(by_slug["henan"]["storage_114"]["policy_status"], "national_default")
        self.assertEqual(by_slug["henan"]["storage_114"]["policy_mode"], "national_114_default")
        self.assertEqual(by_slug["ningxia"]["spot"]["da_cutoff"], "D-1 09:15")
        self.assertEqual(by_slug["ningxia"]["spot"]["clear_floor"], 40.0)
        self.assertEqual(by_slug["ningxia"]["spot"]["clear_ceiling"], 800.0)
        self.assertEqual(by_slug["jiangxi"]["spot"]["stage_code"], "formal")
        self.assertEqual(by_slug["jiangxi"]["spot"]["clear_floor"], -100.0)
        self.assertEqual(by_slug["guangdong"]["spot"]["clear_floor"], -50.0)
        self.assertEqual(by_slug["guangdong"]["spot"]["clear_ceiling"], 1800.0)
        self.assertEqual(by_slug["hebei-nanwang"]["spot"]["stage_code"], "formal")
        self.assertEqual(by_slug["hebei-nanwang"]["spot"]["clear_ceiling"], 1200.0)
        self.assertEqual(by_slug["hebei-nanwang"]["storage_114"]["capacity_base_yuan_kw_yr"], 200.0)

        # 大区 / 阶段 / 负电价 / 关键词（含文号）过滤
        r_neg = self.client.get("/api/price/rules", params={"negative_only": "true"})
        self.assertEqual(r_neg.status_code, 200)
        self.assertEqual(
            {i["slug"] for i in r_neg.json()["items"]},
            {"mengxi", "mengdong", "zhejiang", "jiangxi", "shandong", "guangdong", "hainan", "sichuan", "guizhou"},
        )

        r_formal = self.client.get("/api/price/rules", params={"stage": "formal"})
        self.assertEqual(len(r_formal.json()["items"]), 17)

        r_nw = self.client.get("/api/price/rules", params={"region": "西北"})
        self.assertEqual({i["name"] for i in r_nw.json()["items"]}, {"陕西", "甘肃", "青海", "宁夏", "新疆"})

        r_kw = self.client.get("/api/price/rules", params={"q": "蒙西"})
        self.assertEqual([i["slug"] for i in r_kw.json()["items"]], ["mengxi"])

        r_doc = self.client.get("/api/price/rules", params={"q": "617号"})
        self.assertEqual([i["slug"] for i in r_doc.json()["items"]], ["ningxia"])

        # 国家顶层政策文档库与分省结构化政策依据校验
        nat_docs = payload.get("national_docs") or []
        self.assertEqual([d["id"] for d in nat_docs], ["ndrc-136", "ndrc-114", "ndrc-1217", "nea-411"])
        for doc in nat_docs:
            self.assertTrue(doc["doc_no"])
            self.assertTrue(doc["official_links"])
            self.assertTrue(doc["key_points"])
            self.assertTrue(doc["original_sections"])
        for item in payload["items"]:
            self.assertEqual(len(item["policy_docs"]), len(item["policy_refs"]))
        sd_576 = next(d for d in sd["policy_docs"] if d["ref"] == "鲁发改价格〔2025〕576号")
        self.assertIn("shandong.gov.cn", sd_576["url"])

    def test_detail_endpoint_by_code_slug_name_and_404(self) -> None:
        r_code = self.client.get("/api/price/rules/370000000000")
        r_slug = self.client.get("/api/price/rules/shandong")
        r_name = self.client.get("/api/price/rules/山东")
        self.assertEqual(r_code.status_code, 200)
        self.assertEqual(r_slug.status_code, 200)
        self.assertEqual(r_name.status_code, 200)
        self.assertEqual(r_code.json()["area_code"], r_slug.json()["area_code"])
        self.assertEqual(r_code.json()["area_code"], r_name.json()["area_code"])
        self.assertTrue(r_slug.json().get("policy_docs"))
        self.assertEqual(self.client.get("/api/price/rules/not-a-province").status_code, 404)


if __name__ == "__main__":
    unittest.main()
