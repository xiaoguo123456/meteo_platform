"""行业知识库模块完整单测：SQLite 存储与去重、两级相关性过滤、多格式批量导入、周度定时与纯管理端 API 鉴权。"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import main as app_main
from app.knowledge import collector, filtering, importer, pipeline, store
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


class KnowledgeFilterTests(unittest.TestCase):
    def test_rule_filter_keeps_core_domain_articles(self):
        cases = [
            (
                "大地量子：基于气象大模型与集合数值天气预报的风电光伏短期功率预测订正",
                "针对山东风电场轮毂高度风速突变与光伏辐照度云量衰减，本文融合 ECMWF 集合预报与气象大模型 NWP 数据，"
                "将风功率超短期与短期预测 MAPE 降至 5.8%，新能源出力置信区间覆盖率提升至 92%，有效压降弃风弃光。",
                ("power_forecast",),
                "山东",
            ),
            (
                "大地量子：寒潮来袭下山东电力现货负电价与风电功率预测复盘",
                "2026年2月受强寒潮影响，山东风电出力峰值突破 21000 MW，竞价空间骤降至 8500 MW，"
                "日前出清电价多次触及 -80 元/MWh 地板价。基于 ECMWF 与气象大模型集合预报，"
                "风功率短期预测 MAPE 降低至 6.2%，显著缩小日前-实时价差偏差考核损失。",
                ("power_forecast", "spot_trading"),
                "山东",
            ),
            (
                "兰木达电力现货：2026年1月四川与广东现货市场运行情况分析",
                "本月广东日前电价均值 365.4 元/MWh，实时电价 352.1 元/MWh，竞价空间在午间光伏大发时段显著收窄。"
                "结合 SCUC/SCED 节点电价出清机制与分时供需边界，本文复盘了报价策略与峰谷价差变化。",
                ("spot_trading",),
                "广东",
            ),
            (
                "136号文深度解读：机制电价、机制电量与差价结算实施细则拆解",
                "按照发改价格〔2025〕136号文要求，新能源全面入市后通过机制电价与市场均价进行差价结算。"
                "本文结合各省征求意见稿与零售市场实施细则，测算超额收益回收对风电、光伏项目IRR的影响。",
                ("policy_rules",),
                "全国",
            ),
            (
                "独立储能参与山东现货套利与两充两放充放电策略测算",
                "针对独立储能电站参与现货市场与二次调频辅助服务，结合可靠容量补偿机制，"
                "优化充放电策略可使单日峰谷价差套利收益提升 18.5 元/MWh，虚拟电厂负荷聚合协同增收。",
                ("storage_vpp",),
                "山东",
            ),
        ]
        for title, body, expected_cats, expected_prov in cases:
            with self.subTest(title=title):
                dec, needs_llm = filtering.evaluate_by_rules(title, body)
                self.assertTrue(dec.keep, f"应保留却被淘汰: {dec.filter_reason}")
                self.assertTrue(needs_llm)
                self.assertIn(dec.category, expected_cats)
                self.assertGreaterEqual(dec.relevance_score, 60.0)
                self.assertIn(expected_prov, dec.provinces)
                self.assertTrue(dec.summary)

    def test_rule_filter_rejects_pr_recruiting_training_and_holiday_noise(self):
        noise_cases = [
            (
                "喜报！大地量子完成数亿元B轮融资，荣获国家级专精特新小巨人称号",
                "近日公司宣布完成融资，由多家知名机构领投、跟投。公司将持续赋能能源数字化转型，欢迎联系我们商务合作。",
            ),
            (
                "2026春季热招｜诚聘算法工程师、销售经理，加入我们共创未来",
                "我们正在招聘以下岗位，薪资面议，欢迎投递简历至 hr@example.com，公司提供丰富团建与年会福利。",
            ),
            (
                "第二十期电力交易员实训营圆满结业！下一期火热报名开启",
                "为期三天的实训营圆满收官，现场颁发结业证书并合影留念。早鸟价优惠最后三天，扫码报名锁定席位！",
            ),
            (
                "某市领导一行莅临公司调研指导，双方签署战略合作协议",
                "领导一行莅临我司参观交流，董事长表示热烈欢迎，双方就未来合作致辞表示愿景并签署战略合作协议。",
            ),
            (
                "新春快乐！2026年春节放假通知",
                "值此新春佳节之际，祝各位合作伙伴春节快乐，阖家幸福！我司放假安排如下。",
            ),
        ]
        for title, body in noise_cases:
            with self.subTest(title=title):
                dec, needs_llm = filtering.evaluate_by_rules(title, body)
                self.assertFalse(dec.keep, f"噪音文章应被拦截: {title}")
                self.assertFalse(needs_llm)
                self.assertTrue(dec.filter_reason)

    def test_custom_exclude_keywords_override(self):
        dec, _ = filtering.evaluate_by_rules(
            "电力现货市场直播回放与课件领取",
            "本期围绕电力现货出清电价与竞价空间展开讨论，扫码领取直播回放。",
            custom_exclude="直播回放, 课件领取",
        )
        self.assertFalse(dec.keep)
        self.assertIn("自定义屏蔽词", dec.filter_reason)

    def test_llm_stage_refines_and_falls_back_cleanly(self):
        title = "某公司新一代电力交易辅助平台重磅发布，助力企业降本增效"
        body = (
            "随着电力现货市场推进，公司推出全新电力交易平台，具备电价预测、报价策略展示等模块，"
            "帮助客户提升效率。欢迎预约演示，联系我们获取试用账号。"
        )
        fake_llm_reject = (
            {
                "keep": False,
                "relevance_score": 25,
                "category": "spot_trading",
                "reject_reason": "属于产品发布软文，缺少算法原理与实测数据",
                "summary": "产品宣传稿",
                "key_points": [],
                "provinces": [],
                "tags": ["电力交易"],
            },
            {"total_tokens": 300},
        )
        with (
            mock.patch("app.stations.llm_client.get_llm_config", return_value={"configured": True, "model": "mock-llm"}),
            mock.patch("app.stations.llm_client.chat_json", new=mock.AsyncMock(return_value=fake_llm_reject)),
        ):
            dec = asyncio.run(filtering.evaluate_article(title, body, source_name="测试源", use_llm=True))
            self.assertFalse(dec.keep)
            self.assertEqual(dec.filter_stage, "llm")
            self.assertTrue(dec.llm_called)
            self.assertIn("软文", dec.filter_reason)

        # LLM 异常时应优雅降级为规则引擎结果，不中断流水线
        good_title = "2026年2月蒙西电力现货竞价空间与风电功率预测复盘"
        good_body = (
            "蒙西地区2月风电出力高达 32000 MW，竞价空间大幅下降导致实时电价多次跌至 0 元/MWh。"
            "基于数值天气预报 NWP 偏差订正，风功率短期预测准确率提升 3.4%。"
        )
        with (
            mock.patch("app.stations.llm_client.get_llm_config", return_value={"configured": True, "model": "mock-llm"}),
            mock.patch("app.stations.llm_client.chat_json", new=mock.AsyncMock(side_effect=RuntimeError("timeout"))),
        ):
            dec2 = asyncio.run(filtering.evaluate_article(good_title, good_body, source_name="大地量子", use_llm=True))
            self.assertTrue(dec2.keep)
            self.assertEqual(dec2.filter_stage, "rule")
            self.assertFalse(dec2.llm_called)

    def test_llm_single_pass_structured_extraction_and_sanitization(self):
        title = "2026年Q1山东现货市场复盘与136号文机制电价解读"
        body = (
            "一季度山东日前出清均价 263.82 元/MWh，午间光伏大发期间多次出现 -40 元/MWh 负电价。"
            "发改价格〔2025〕136号文明确机制电价区间 0.20~0.4012 元/kWh。"
            "受强寒潮驱动，山东风电大发导致竞价空间骤降，实时电价深跌。"
        )
        fake_llm_keep = (
            {
                "keep": True,
                "relevance_score": 92,
                "category": "spot_trading",
                "reject_reason": "",
                "summary": "山东一季度日前均价 263.82 元/MWh，含负电价与 136 号文测算。",
                "key_points": ["日前均价 263.82 元/MWh", "寒潮风电大发压低竞价空间"],
                "provinces": ["山东"],
                "tags": ["竞价空间", "负电价", "136号文"],
                "metrics": [
                    {
                        "province": "山东",
                        "period": "2026-Q1",
                        "metric_type": "day_ahead_price",
                        "metric_label": "日前出清均价",
                        "power_type": "全市场",
                        "value_num": 263.82,
                        "value_text": "263.82",
                        "unit": "元/MWh",
                        "evidence": "一季度山东日前出清均价 263.82 元/MWh",
                    },
                    {
                        "province": "山东",
                        "period": "2026-Q1",
                        "metric_type": "invalid_enum",
                        "metric_label": "负电价极值",
                        "power_type": "光伏",
                        "value_num": None,
                        "value_text": "-40",
                        "unit": "元/MWh",
                        "evidence": "午间多次出现 -40 元/MWh 负电价",
                    },
                    {"province": "", "value_text": "100"},  # 缺省省份应被过滤
                ],
                "policy_changes": [
                    {
                        "province": "山东",
                        "policy_name": "136号文",
                        "effective_date": "2026-01",
                        "rule_dim": "mechanism_price",
                        "change_summary": "机制电价区间明确为 0.20~0.4012 元/kWh",
                        "impact_target": "风电/光伏新能源项目",
                        "evidence": "机制电价区间 0.20~0.4012 元/kWh",
                    }
                ],
                "drivers": [
                    {
                        "province": "山东",
                        "period": "2026-Q1",
                        "meteo_factor": "强寒潮大风",
                        "market_mechanism": "风电大发压低竞价空间引发实时电价深跌",
                        "strategy_hint": "日前增持高价时段申报并控制午间偏差",
                        "evidence": "强寒潮驱动风电大发导致竞价空间骤降",
                    }
                ],
            },
            {"total_tokens": 900},
        )
        with (
            mock.patch("app.stations.llm_client.get_llm_config", return_value={"configured": True, "model": "mock-llm"}),
            mock.patch("app.stations.llm_client.chat_json", new=mock.AsyncMock(return_value=fake_llm_keep)),
        ):
            dec = asyncio.run(filtering.evaluate_article(title, body, source_name="兰木达电力现货", use_llm=True))
            self.assertTrue(dec.keep)
            self.assertEqual(len(dec.metrics), 2)
            self.assertEqual(dec.metrics[0]["metric_type"], "day_ahead_price")
            self.assertEqual(dec.metrics[1]["metric_type"], "other")
            self.assertEqual(dec.metrics[1]["value_num"], -40.0)
            self.assertEqual(len(dec.policy_changes), 1)
            self.assertEqual(len(dec.drivers), 1)


class CollectorAndImporterTests(unittest.TestCase):
    def test_parse_wechat_html_and_detect_captcha(self):
        wx_html = """<!doctype html><html><head><title>微信公众平台</title></head><body>
        <h1 id="activity-name">2026年2月广东电力现货出清电价复盘</h1>
        <a id="js_name">兰木达电力现货</a>
        <em id="publish_time">2026-03-01 08:30</em>
        <div id="js_content">
          <h2>一、竞价空间变化</h2>
          <p>2月广东新能源出力大增，午间竞价空间收窄，日前电价均值为 340 元/MWh。</p>
          <p>阅读原文</p>
        </div>
        </body></html>"""
        art = collector.parse_html_article(wx_html, url="https://mp.weixin.qq.com/s/abc123?utm_source=test")
        self.assertEqual(art.title, "2026年2月广东电力现货出清电价复盘")
        self.assertEqual(art.author, "兰木达电力现货")
        self.assertEqual(art.published_at, "2026-03-01")
        self.assertIn("竞价空间变化", art.content_md)
        self.assertNotIn("阅读原文", art.content_md)
        self.assertEqual(art.url, "https://mp.weixin.qq.com/s/abc123")

        captcha_html = "<html><body>当前环境异常，完成验证后即可继续访问 wappoc_appmsgcaptcha</body></html>"
        with self.assertRaises(RuntimeError):
            collector.parse_html_article(captcha_html, url="https://mp.weixin.qq.com/s/blocked")

    def test_parse_rss_and_extract_candidate_links(self):
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel>
            <title>行业订阅</title>
            <item>
              <title>四川水电来水与电力现货电价联动分析</title>
              <link>https://example.com/articles/2026-03-sichuan?utm_medium=rss</link>
              <pubDate>Mon, 02 Mar 2026 02:00:00 GMT</pubDate>
              <author>大地量子</author>
              <content:encoded><![CDATA[<p>四川汛期来水径流显著影响现货出清电价与跨省外送。</p>]]></content:encoded>
            </item>
          </channel>
        </rss>"""
        items = collector.parse_rss_or_atom(rss_xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].published_at, "2026-03-02")
        self.assertEqual(items[0].url, "https://example.com/articles/2026-03-sichuan")
        self.assertIn("径流", items[0].content_text)

        list_html = """<html><body>
          <a href="/login">登录</a>
          <a href="/assets/banner.png">图片</a>
          <a href="/news/2026/03/spot-review.html">2026年3月电力现货市场深度复盘</a>
          <a href="https://mp.weixin.qq.com/s/xyz987">大地量子气象大模型技术白皮书</a>
          <a href="https://other.org/report.pdf">2026新能源入市研究报告</a>
        </body></html>"""
        links = collector.extract_candidate_links(list_html, "https://www.terraqt.com/news")
        urls = [u for u, _ in links]
        self.assertIn("https://www.terraqt.com/news/2026/03/spot-review.html", urls)
        self.assertIn("https://mp.weixin.qq.com/s/xyz987", urls)
        self.assertIn("https://other.org/report.pdf", urls)
        self.assertFalse(any("/login" in u or ".png" in u for u in urls))

    def test_zip_importer_parses_formats_and_blocks_zip_slip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "大地量子/2026-03-02_寒潮与竞价空间分析.md",
                "---\ntitle: 寒潮天气对风电功率预测与竞价空间的影响\ndate: 2026-03-02\n---\n"
                "寒潮过境期间风速预测误差直接放大电力现货日前-实时价差，实测波动达 180 元/MWh。",
            )
            zf.writestr(
                "export.json",
                json.dumps(
                    [
                        {
                            "标题": "136号文机制电价差价结算测算",
                            "正文": "发改价格〔2025〕136号文明确新能源全面入市与机制电价差价结算规则。",
                            "公众号": "兰木达电力现货",
                            "发布时间": "2026-03-01",
                        }
                    ],
                    ensure_ascii=False,
                ),
            )
            zf.writestr(
                "list.csv",
                "标题,公众号,发布时间,正文\n"
                "山东独立储能两充两放策略,飔合科技,2026-02-28,独立储能参与山东现货市场峰谷套利策略实证分析 45 元/MWh。\n",
            )
            zf.writestr("../evil_escape.md", "malicious path traversal")

        arts, warnings = importer.parse_zip_file("batch.zip", buf.getvalue())
        self.assertEqual(len(arts), 3)
        self.assertTrue(any("不安全压缩包路径" in w for w in warnings))
        hints = {a.title: a.source_hint for a in arts}
        self.assertEqual(hints["寒潮天气对风电功率预测与竞价空间的影响"], "大地量子")
        self.assertEqual(hints["136号文机制电价差价结算测算"], "兰木达电力现货")

    def test_weekly_schedule_seconds_calculation(self):
        # 2026-03-02 是周一
        mon_early = datetime(2026, 3, 2, 5, 30, 0, tzinfo=store.CST)
        sec1 = pipeline.seconds_until_next_weekly_run(0, 6, 30, now=mon_early)
        self.assertEqual(int(sec1), 3600)

        mon_after = datetime(2026, 3, 2, 7, 0, 0, tzinfo=store.CST)
        sec2 = pipeline.seconds_until_next_weekly_run(0, 6, 30, now=mon_after)
        self.assertEqual(int(sec2), 7 * 86400 - 1800)


class KnowledgeAdminApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_vpp_root = vpp_store.ROOT
        vpp_store.ROOT = self.root / "vpp"
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()
        store._initialized_paths.clear()
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "METEO_DATA_DIR": str(self.root),
                "KNOWLEDGE_DATA_DIR": str(self.root / "knowledge"),
                "ADMIN_EMAILS": "kb-admin@example.com",
                "NEWS_LLM_URL": "",
                "NEWS_LLM_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()
        vpp_store.initialize()
        store.initialize()

    def tearDown(self):
        self._env_patch.stop()
        vpp_store.ROOT = self._orig_vpp_root
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()
        store._initialized_paths.clear()
        self._tmp.cleanup()

    def _register_and_login(self, client: TestClient, email: str) -> None:
        resp = client.post("/api/auth/register", json={"email": email, "password": "StrongPassword123!"})
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_admin_only_access_control(self):
        anon = TestClient(app_main.app)
        self.assertEqual(anon.get("/api/admin/knowledge/overview").status_code, 401)
        self.assertEqual(anon.get("/api/admin/knowledge/articles").status_code, 401)
        self.assertEqual(anon.post("/api/admin/knowledge/sync", json={"source_id": "all"}).status_code, 401)
        self.assertEqual(anon.get("/api/admin/knowledge/structured/metrics").status_code, 401)
        self.assertEqual(anon.get("/api/admin/knowledge/structured/export?kind=metrics").status_code, 401)
        self.assertEqual(anon.post("/api/admin/knowledge/structured/backfill", json={}).status_code, 401)

        user_client = TestClient(app_main.app)
        self._register_and_login(user_client, "normal-user@example.com")
        self.assertEqual(user_client.get("/api/admin/knowledge/overview").status_code, 403)
        self.assertEqual(user_client.get("/api/admin/knowledge/sources").status_code, 403)
        self.assertEqual(user_client.get("/api/admin/knowledge/structured/metrics").status_code, 403)
        self.assertEqual(user_client.get("/api/admin/knowledge/structured/policies").status_code, 403)
        self.assertEqual(user_client.get("/api/admin/knowledge/structured/drivers").status_code, 403)
        self.assertEqual(user_client.post("/api/admin/knowledge/structured/backfill", json={}).status_code, 403)

    def test_end_to_end_import_filter_audit_settings_and_export(self):
        admin = TestClient(app_main.app)
        self._register_and_login(admin, "kb-admin@example.com")

        # 1. 验证默认预置信息源包含大地量子与兰木达
        srcs = admin.get("/api/admin/knowledge/sources")
        self.assertEqual(srcs.status_code, 200)
        src_ids = {s["id"] for s in srcs.json()["items"]}
        self.assertIn("terraqt", src_ids)
        self.assertIn("lambda", src_ids)

        # 2. 信息源 SSRF 拦截测试
        bad_src = admin.post(
            "/api/admin/knowledge/sources",
            json={
                "name": "内网探测源",
                "channel_type": "website",
                "config": {"website_urls": ["http://127.0.0.1:8000/secret"]},
            },
        )
        self.assertEqual(bad_src.status_code, 400)

        # 3. 批量导入 ZIP：1 篇高价值技术文（自动匹配大地量子） + 1 篇公司宣传稿（自动拦截至已过滤）
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr(
                "大地量子/2026-03-01_气象大模型与现货电价.md",
                "---\ntitle: 气象大模型在新能源功率预测与电力现货竞价空间中的实战应用\n"
                "url: https://www.terraqt.com/article/1001\ndate: 2026-03-01\n---\n"
                "通过集合预报与风功率预测融合模型，在山西与山东电力现货市场中，日前电价预测 MAE 降至 18.5 元/MWh，"
                "有效规避午间负电价风险并优化报量报价策略。",
            )
            zf.writestr(
                "大地量子/2026-03-02_团建喜报.md",
                "---\ntitle: 喜报！公司荣获年度优秀品牌并举办春季团建\n"
                "url: https://www.terraqt.com/article/1002\ndate: 2026-03-02\n---\n"
                "近日我司荣获行业大奖并组织员工春季团建活动，欢迎联系我们洽谈商务合作。",
            )
        imp = admin.post(
            "/api/admin/knowledge/import/files",
            json={
                "source_id": "auto",
                "bypass_filter": False,
                "files": [
                    {
                        "filename": "wechat_export.zip",
                        "content_base64": base64.b64encode(zbuf.getvalue()).decode("ascii"),
                    }
                ],
            },
        )
        self.assertEqual(imp.status_code, 200, imp.text)
        imp_data = imp.json()
        self.assertEqual(imp_data["scanned"], 2)
        self.assertEqual(imp_data["kept"], 1)
        self.assertEqual(imp_data["filtered"], 1)

        # 重复导入应被去重
        imp_dup = admin.post(
            "/api/admin/knowledge/import/files",
            json={
                "source_id": "auto",
                "files": [
                    {
                        "filename": "wechat_export.zip",
                        "content_base64": base64.b64encode(zbuf.getvalue()).decode("ascii"),
                    }
                ],
            },
        )
        self.assertEqual(imp_dup.status_code, 200)
        self.assertEqual(imp_dup.json()["duplicates"], 2)

        # 4. 校验文章库（published）与噪音审计库（filtered）
        pub_list = admin.get("/api/admin/knowledge/articles?status=published").json()
        self.assertEqual(pub_list["total"], 1)
        pub_art = pub_list["items"][0]
        self.assertEqual(pub_art["source_id"], "terraqt")
        self.assertIn("山东", pub_art["provinces"])

        filt_list = admin.get("/api/admin/knowledge/articles?status=filtered").json()
        self.assertEqual(filt_list["total"], 1)
        filt_id = filt_list["items"][0]["id"]
        self.assertTrue(filt_list["items"][0]["filter_reason"])

        # 管理员一键恢复被过滤文章并保存批注
        restored = admin.patch(
            f"/api/admin/knowledge/articles/{filt_id}",
            json={"status": "published", "starred": True, "admin_note": "人工复核保留"},
        )
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json()["status"], "published")
        self.assertTrue(restored.json()["starred"])
        self.assertEqual(restored.json()["admin_note"], "人工复核保留")

        # 5. 更新周度定时与敏感 Cookie 配置（绝不回传 Cookie 明文）
        upd_cfg = admin.post(
            "/api/admin/knowledge/settings",
            json={
                "enabled": True,
                "weekday": 4,
                "hour": 8,
                "minute": 0,
                "custom_exclude_keywords": "软文推广, 培训招生",
                "weread_cookie": "wr_skey=secret_token_value",
            },
        )
        self.assertEqual(upd_cfg.status_code, 200)
        cfg_body = upd_cfg.json()
        self.assertEqual(cfg_body["weekday"], 4)
        self.assertTrue(cfg_body["weread_cookie_configured"])
        self.assertNotIn("secret_token_value", json.dumps(cfg_body))

        # 6. 导出 Markdown ZIP
        exp = admin.get("/api/admin/knowledge/export?format=zip&status=published")
        self.assertEqual(exp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(exp.content)) as zout:
            md_names = [n for n in zout.namelist() if n.endswith(".md")]
            self.assertEqual(len(md_names), 2)
            sample = zout.read(md_names[0]).decode("utf-8")
            self.assertIn("---", sample)
            self.assertIn("## 正文", sample)

        # 7. 手动触发单源采集（Mock 外网抓取）
        mocked_raw = [
            collector.RawArticle(
                title="2026年3月山西电力现货竞价空间与煤电机组报价策略",
                url="https://www.terraqt.com/article/2001",
                published_at="2026-03-03",
                content_md="山西电力现货市场3月新能源大发，竞价空间收窄，日前出清电价低谷跌破 50 元/MWh。",
                content_text="山西电力现货市场3月新能源大发，竞价空间收窄，日前出清电价低谷跌破 50 元/MWh。",
                channel="website",
            )
        ]
        with (
            mock.patch.object(collector, "collect_website_source", new=mock.AsyncMock(return_value=(mocked_raw, 0, []))),
            mock.patch.object(collector, "collect_rss_source", new=mock.AsyncMock(return_value=([], 0, []))),
            mock.patch.object(collector, "collect_weread_mp_source", new=mock.AsyncMock(return_value=([], 0, []))),
            mock.patch.object(collector, "collect_tavily_source", new=mock.AsyncMock(return_value=([], 0, []))),
        ):
            sync_resp = admin.post("/api/admin/knowledge/sync", json={"source_id": "terraqt", "wait": True})
            self.assertEqual(sync_resp.status_code, 200, sync_resp.text)
            self.assertEqual(sync_resp.json()["kept"], 1)

        # 8. 概览与采集记录核验
        ov = admin.get("/api/admin/knowledge/overview").json()
        self.assertEqual(ov["stats"]["published"], 3)
        runs = admin.get("/api/admin/knowledge/runs").json()["items"]
        self.assertGreaterEqual(len(runs), 3)

    def test_structured_ledgers_backfill_verify_export_and_cascade_delete(self):
        admin = TestClient(app_main.app)
        self._register_and_login(admin, "kb-admin@example.com")

        # 1. 手工录入一篇文章（尚未配置 LLM 时不会抽取结构化台账 -> pending_articles=1）
        imp = admin.post(
            "/api/admin/knowledge/import/manual",
            json={
                "title": "2026年5月四川与山东电力现货出清复盘与136号文落地",
                "content_md": (
                    "2026年5月山东午间光伏大发，现货实时最低电价跌至 -40 元/MWh，日前均价 248.6 元/MWh。"
                    "四川丰水期来水偏丰叠加外送通道受阻，竞价空间收窄。"
                    "136号文落地后机制电价差价结算规则调整。"
                ),
                "source_id": "terraqt",
                "published_at": "2026-05-20",
                "bypass_filter": True,
                "use_llm": False,
            },
        )
        self.assertEqual(imp.status_code, 200, imp.text)
        art_id = imp.json()["article"]["id"]

        ov0 = admin.get("/api/admin/knowledge/overview").json()
        self.assertEqual(ov0["stats"]["structured"]["pending_articles"], 1)
        self.assertEqual(ov0["stats"]["structured"]["total"], 0)
        self.assertTrue(len(ov0["metric_types"]) >= 5)
        self.assertTrue(len(ov0["rule_dims"]) >= 5)

        # 2. Mock LLM 执行同步补抽
        fake_extracted = (
            {
                "metrics": [
                    {
                        "province": "山东",
                        "period": "2026-05",
                        "metric_type": "negative_price",
                        "metric_label": "午间最低实时电价",
                        "power_type": "光伏",
                        "value_num": -40,
                        "value_text": "-40",
                        "unit": "元/MWh",
                        "evidence": "现货实时最低电价跌至 -40 元/MWh",
                    },
                    {
                        "province": "山东",
                        "period": "2026-05",
                        "metric_type": "day_ahead_price",
                        "metric_label": "日前出清均价",
                        "power_type": "全市场",
                        "value_num": 248.6,
                        "value_text": "248.6",
                        "unit": "元/MWh",
                        "evidence": "=CMD测试注入防御",
                    },
                ],
                "policy_changes": [
                    {
                        "province": "全国",
                        "policy_name": "136号文",
                        "effective_date": "2026-05",
                        "rule_dim": "mechanism_price",
                        "change_summary": "新能源全面入市并按机制电价差价结算",
                        "impact_target": "风光场站",
                        "evidence": "136号文落地后机制电价差价结算规则调整",
                    }
                ],
                "drivers": [
                    {
                        "province": "四川",
                        "period": "2026-05",
                        "meteo_factor": "丰水期来水偏丰",
                        "market_mechanism": "来水偏丰叠加外送受阻压缩竞价空间",
                        "strategy_hint": "汛期降低中长期高价持仓比例",
                        "evidence": "四川丰水期来水偏丰叠加外送通道受阻",
                    }
                ],
            },
            {"total_tokens": 600},
        )
        with (
            mock.patch("app.stations.llm_client.get_llm_config", return_value={"configured": True, "model": "mock-llm"}),
            mock.patch("app.stations.llm_client.chat_json", new=mock.AsyncMock(return_value=fake_extracted)),
        ):
            bf = admin.post("/api/admin/knowledge/structured/backfill", json={"limit": 50, "force": False, "wait": True})
            self.assertEqual(bf.status_code, 200, bf.text)
            bf_body = bf.json()
            self.assertEqual(bf_body["processed"], 1)
            self.assertEqual(bf_body["metrics"], 2)
            self.assertEqual(bf_body["policies"], 1)
            self.assertEqual(bf_body["drivers"], 1)

        # 3. 概览统计、文章详情附带结构化块、三张台账筛选查询
        ov1 = admin.get("/api/admin/knowledge/overview").json()
        self.assertEqual(ov1["stats"]["structured"]["pending_articles"], 0)
        self.assertEqual(ov1["stats"]["structured"]["total"], 4)
        self.assertEqual(ov1["stats"]["structured"]["verified"], 0)

        detail = admin.get(f"/api/admin/knowledge/articles/{art_id}").json()
        self.assertEqual(len(detail["structured"]["metrics"]), 2)
        self.assertEqual(len(detail["structured"]["policies"]), 1)
        self.assertEqual(len(detail["structured"]["drivers"]), 1)

        m_list = admin.get("/api/admin/knowledge/structured/metrics?province=山东&metric_type=negative_price").json()
        self.assertEqual(m_list["total"], 1)
        m_id = m_list["items"][0]["id"]
        self.assertEqual(m_list["items"][0]["value_num"], -40.0)

        p_list = admin.get("/api/admin/knowledge/structured/policies?rule_dim=mechanism_price").json()
        self.assertEqual(p_list["total"], 1)

        d_list = admin.get("/api/admin/knowledge/structured/drivers?province=四川").json()
        self.assertEqual(d_list["total"], 1)
        d_id = d_list["items"][0]["id"]

        # 4. 人工核验切换与已核验筛选
        ver = admin.patch(f"/api/admin/knowledge/structured/metrics/{m_id}", json={"verified": True})
        self.assertEqual(ver.status_code, 200)
        self.assertTrue(ver.json()["verified"])
        only_ver = admin.get("/api/admin/knowledge/structured/metrics?verified=true").json()
        self.assertEqual(only_ver["total"], 1)
        self.assertEqual(admin.get("/api/admin/knowledge/overview").json()["stats"]["structured"]["verified"], 1)

        # 5. CSV 导出：含 UTF-8 BOM、保留负数 -40、转义公式 =CMD
        csv_resp = admin.get("/api/admin/knowledge/structured/export?kind=metrics&format=csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp.content.startswith(b"\xef\xbb\xbf"))
        csv_text = csv_resp.content.decode("utf-8-sig")
        self.assertIn("省份,周期,指标分类", csv_text)
        self.assertIn(",-40,", csv_text)
        self.assertIn("'=CMD测试注入防御", csv_text)

        # 6. 单条删除与删除原文级联清理
        self.assertEqual(admin.delete(f"/api/admin/knowledge/structured/drivers/{d_id}").status_code, 200)
        self.assertEqual(admin.get("/api/admin/knowledge/structured/drivers").json()["total"], 0)

        self.assertEqual(admin.delete(f"/api/admin/knowledge/articles/{art_id}").status_code, 200)
        self.assertEqual(admin.get("/api/admin/knowledge/structured/metrics").json()["total"], 0)
        self.assertEqual(admin.get("/api/admin/knowledge/structured/policies").json()["total"], 0)


class LocalSyncScriptTests(unittest.TestCase):
    def test_discover_batch_and_incremental_state(self):
        import importlib.util

        script_path = Path(__file__).resolve().parents[2] / "scripts" / "sync_knowledge_local.py"
        spec = importlib.util.spec_from_file_location("sync_knowledge_local", script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            export_dir = root / "exports"
            (export_dir / "大地量子").mkdir(parents=True)
            (export_dir / "兰木达电力现货").mkdir(parents=True)
            (export_dir / "大地量子" / "2026-03-01_寒潮复盘.md").write_text(
                "# 寒潮与风电功率预测\n山东风功率预测与竞价空间分析 250 元/MWh。",
                encoding="utf-8",
            )
            (export_dir / "兰木达电力现货" / "2026-03-02_广东复盘.md").write_text(
                "# 广东现货复盘\n广东日前出清电价与竞价空间分析 310 元/MWh。",
                encoding="utf-8",
            )
            (export_dir / ".hidden.md").write_text("ignored", encoding="utf-8")

            found = mod.discover_files([str(export_dir)])
            self.assertEqual(len(found), 2)
            arcs = {arc for _, arc in found}
            self.assertIn("大地量子/2026-03-01_寒潮复盘.md", arcs)
            self.assertIn("兰木达电力现货/2026-03-02_广东复盘.md", arcs)

            pending = [(fp, arc, mod.file_sha256(fp)) for fp, arc in found]
            batches = mod.build_upload_batches(pending)
            self.assertEqual(len(batches), 1)
            fname, raw_zip, meta = batches[0]
            self.assertTrue(fname.endswith(".zip"))
            self.assertEqual(len(meta), 2)
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                self.assertEqual(set(zf.namelist()), arcs)

            # 模拟端到端上传与第二次增量跳过
            state_file = root / "state.json"
            fake_client = mock.MagicMock()
            fake_client.login.return_value = {"email": "a@b.com", "is_admin": True}
            fake_client.import_batch.return_value = {
                "scanned": 2,
                "kept": 2,
                "filtered": 0,
                "duplicates": 0,
                "llm_calls": 0,
                "warnings": [],
            }
            with (
                mock.patch.dict(os.environ, {"METEO_ADMIN_PASSWORD": "SecretPassword123"}, clear=False),
                mock.patch.object(mod, "KnowledgeAdminClient", return_value=fake_client),
            ):
                rc1 = mod.main([str(export_dir), "--email", "a@b.com", "--state-file", str(state_file)])
                self.assertEqual(rc1, 0)
                self.assertEqual(fake_client.import_batch.call_count, 1)
                self.assertEqual(fake_client.logout.call_count, 1)

                # 第二次运行应全部命中本地已同步状态跳过上传
                rc2 = mod.main([str(export_dir), "--email", "a@b.com", "--state-file", str(state_file)])
                self.assertEqual(rc2, 0)
                self.assertEqual(fake_client.import_batch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
