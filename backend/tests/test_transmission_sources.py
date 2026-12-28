"""用随附年报和构造的授权响应验证采集、回退与分时接入。"""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from app.config import Settings
from app.grid import annual, limit_feed, transmission as tx, transmission_sources as collector


class AnnualTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "grid_sources"
        self.folder.mkdir()
        self.report = annual.current_report(self.root)

    def test_coverage_and_units(self):
        self.assertEqual(len(collector.WATCH), 58)
        self.assertEqual(len(annual.NAMES), 20)
        refs = annual.references(self.report)
        self.assertEqual(len(refs), 18)
        self.assertEqual(refs["dc_zhaoyi"]["twh"], 44.825)
        self.assertEqual(refs["dc_sc_js"]["twh"], 59.617)
        self.assertEqual(refs["dc_hb_gd"]["mw"], 3000)
        for cid, ref in refs.items():
            self.assertEqual(ref["mw"], annual.ROUTES[cid]["base_mw"])
        payload = {"corridors": [{"corridor_id": "dc_zhaoyi"}, {"corridor_id": "sec_js"}]}
        out = annual.with_annual_references(payload, self.root)
        self.assertNotIn("annual", payload["corridors"][0])
        self.assertNotIn("annual", out["corridors"][1])
        self.assertTrue(out["corridors"][0]["annual"]["url"].endswith("#page=127"))

    def test_table_layout_and_missing_system(self):
        rows = self.report["systems"]
        lines = [f"{n} {v['mw']} {v['energy_yi_kwh']} {v['utilization_pct']}" for n, v in rows.items()]
        cover = "2024 年全国电力可靠性\n年度报告"
        header = "系统 额定输送容量(兆瓦)\n总输送电量 (亿千瓦时) 能量利用率(%)"
        table = header + "\n" + "\n".join(lines)
        data = collector.parse_pages([cover, "昭沂 9999 23 45", table], 2024)
        self.assertEqual(data["昭沂"]["mw"], 10000)
        for pages in ([cover, table, table], [cover, table.replace("兆瓦", "千瓦")],
                      [cover, table.replace("金塘", "未知")], ["2023 年全国电力可靠性年度报告", table]):
            with self.assertRaises(ValueError):
                collector.parse_pages(pages, 2024)

    def test_publish_and_protect(self):
        newer = copy.deepcopy(self.report)
        newer.update(year=2025, published="2026-01-01", sha256="a" * 64)
        collector.promote(self.folder, self.report, newer)
        self.assertEqual(annual.current_report(self.root), newer)
        with self.assertRaises(ValueError):
            collector.promote(self.folder, newer, self.report)
        revised = copy.deepcopy(newer)
        revised["sha256"] = "b" * 64
        collector.promote(self.folder, newer, revised)
        self.assertTrue(list(self.folder.glob("review-*.json")))
        revised["systems"]["昭沂"]["energy_yi_kwh"] *= 10
        with self.assertRaises(ValueError):
            collector.promote(self.folder, newer, revised)
        self.assertEqual(annual.current_report(self.root), newer)
        (self.folder / "annual.json").write_text(json.dumps({"year": 2025}))
        self.assertEqual(annual.current_report(self.root), self.report)

    def test_changed_capacity_needs_review(self):
        revised = copy.deepcopy(self.report)
        revised.update(year=2025, published="2026-01-01", sha256="a" * 64)
        row = revised["systems"]["江城"]
        row["mw"] *= 2
        row["energy_yi_kwh"] *= 2
        collector.promote(self.folder, self.report, revised)
        self.assertEqual(annual.current_report(self.root), self.report)
        collector.save(self.folder / "annual.json", revised)
        self.assertEqual(annual.current_report(self.root), self.report)
        review = next(self.folder.glob("review-*.json"))
        self.assertEqual(json.loads(review.read_text())["corridors"], ["dc_hb_gd"])

    def test_hourly_and_energy_clues(self):
        text = "宁电入湘累计送电量突破30亿千瓦时。江苏过江通道的96点潮流与断面约束。"
        clues = collector.evidence(text)
        self.assertIn("30亿千瓦时", clues["dc_ningxiang"])
        self.assertIn("96点潮流", clues["sec_js"])
        self.assertNotIn("96点潮流", clues["dc_ningxiang"])
        self.assertNotIn("30亿千瓦时", clues["sec_js"])
        self.assertFalse(collector.candidates(text))
        self.assertFalse(collector.evidence("陕电入皖工程预计每年可输送360亿千瓦时。"))
        self.assertIn("ac_fj_gd", collector.evidence("闽粤联网累计输送电量106.06亿千瓦时"))
        self.assertIn("dc_jinshang", collector.evidence("金上—湖北直流正式投运"))

    def test_candidates_not_limits(self):
        page = collector.Page("https://jsb.nea.gov.cn/", (
            '<a href="https://elsewhere.invalid/a.html">外送通道</a>'
            '<a href="/a.html">过江<span>通道</span></a><script>额定2500万千瓦</script>'
        ).encode())
        self.assertEqual(page.links, {"https://jsb.nea.gov.cn/a.html": "过江通道"})
        self.assertFalse(collector.candidates(page.text + "日送电量35000万千瓦时"))
        matches = collector.candidates("过江输电通道总输电能力近2500万千瓦，单日3.5亿千瓦时")
        self.assertEqual(matches["sec_js"]["mentions"], ["2500万千瓦"])
        self.assertEqual(collector.candidates("东西两翼至珠三角送出能力由1550万千瓦提升至3266万千瓦")["sec_gd"]["mentions"],
                         ["1550万千瓦", "3266万千瓦"])
        self.assertIn("ac_mx_hb", collector.candidates("蒙西—京津冀输电工程800万千瓦计划明年投产"))
        self.assertEqual(collector.candidates("呼丰、呼包断面极限为820、520万千瓦")["sec_mx"]["mentions"],
                         ["820、520万千瓦"])
        self.assertFalse((self.root / "grid_limits.csv").exists())


class FeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_merge_revision_and_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = Settings(data_dir=root, grid_limits_url="https://grid.example.org/limits.csv",
                           grid_limits_token="测试".encode().hex())
            now = datetime.now(tx.CST).replace(microsecond=0)
            hour = now.replace(minute=0, second=0) + timedelta(hours=1)
            header = "corridor_id,hour,published_at,forward_mw,reverse_mw,plan_mw,source\n"
            row = f"sec_js,{hour.isoformat()},{now.isoformat()},0,,,样例\n"
            data = (header + row).encode()

            def respond(request):
                self.assertEqual(request.headers["authorization"], "Bearer " + cfg.grid_limits_token.get_secret_value())
                return httpx.Response(200, content=data)

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                await limit_feed.refresh(cfg, client)
                with self.assertRaises(ValueError):
                    await limit_feed.refresh(cfg.model_copy(update={"grid_limits_url": "http://example.org"}), client)
            path = tx.feed_path(root, cfg.grid_limits_url)
            self.assertEqual(path.read_bytes(), data)
            manual = root / "grid_limits.csv"
            with patch("app.config.get_settings", return_value=cfg):
                version, rows = tx.read_constraints(root, now)
                self.assertEqual(rows["sec_js", hour].forward, 0)
                manual.write_text(header + row.replace(",0,", ",8000,"))
                revision, rows = tx.read_constraints(root, now)
                self.assertNotEqual(version, revision)
                self.assertEqual(rows["sec_js", hour].forward, 8000)
            for invalid in (header + row * 2, header, header + row.replace(",0,", ",90000,"),
                            header + row.replace(",0,", ",1,"), header + row.replace("sec_js", "sec_gd"),
                            header + row.replace(now.isoformat(), (now + timedelta(hours=1)).isoformat())):
                with self.assertRaises(ValueError):
                    limit_feed.publish(path, invalid.encode(), now)
                self.assertEqual(path.read_bytes(), data)
