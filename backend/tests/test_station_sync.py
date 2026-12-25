"""多源新能源场站自动同步、LLM 抽取、百度地理编码与管理员审核流水线单元测试。"""
from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from app import site_forecast
from app.main import app
from app.stations import dedup, geocode, llm_client, pipeline, sources, store
from app.vpp import auth as vpp_auth


class StationSyncTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = store.ROOT
        store.ROOT = Path(self._tmp.name)
        store._initialized_paths.clear()
        store.initialize()
        site_forecast.reload_station_catalog()

    def tearDown(self) -> None:
        store.ROOT = self._orig_root
        store._initialized_paths.clear()
        site_forecast.reload_station_catalog()
        self._tmp.cleanup()

    def test_store_master_upsert_and_sources_history(self) -> None:
        store.upsert_master_station(
            {
                "id": "nea_license:demo-1",
                "name": "哈密十三间房一期风电场",
                "type": "wind",
                "capacity_kw": 200000.0,
                "latitude": 43.21,
                "longitude": 91.74,
                "province": "新疆维吾尔自治区",
                "city": "哈密市",
                "source": "nea_license",
                "source_id": "lic-001",
                "coord_precision": "baidu_town",
                "confidence": 0.92,
            }
        )
        # 同一 ID 二次写入不同来源时应保留来源溯源历史并更新装机容量
        store.upsert_master_station(
            {
                "id": "nea_license:demo-1",
                "name": "哈密十三间房风电场（含扩建）",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 43.21,
                "longitude": 91.74,
                "province": "新疆维吾尔自治区",
                "city": "哈密市",
                "source": "manual_llm",
                "source_id": "man-002",
                "coord_precision": "exact_plant",
                "confidence": 0.96,
            }
        )
        rows = store.list_operating_master_stations()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["capacity_kw"], 300000.0)
        self.assertTrue(rows[0]["is_synced"])
        with store.db() as c:
            raw = c.execute("SELECT sources_json FROM stations_master WHERE id = ?", ("nea_license:demo-1",)).fetchone()
        self.assertIn("nea_license", raw["sources_json"])
        self.assertIn("manual_llm", raw["sources_json"])

    def test_store_document_dedup_and_calibration(self) -> None:
        url = "https://hdj.nea.gov.cn/xxgk/2026/demo.html"
        self.assertFalse(store.is_document_processed(url))
        store.record_document("nea_license", url, "华东局准予许可公告", extracted_count=3, status="ok")
        self.assertTrue(store.is_document_processed(url))

        store.upsert_calibration(
            period="2026-03",
            scope="national",
            wind_gw=545.2,
            solar_gw=912.6,
            distributed_solar_gw=380.1,
            source_url="https://www.nea.gov.cn/demo.htm",
            source_title="2026年1-3月全国电力工业统计数据",
        )
        store.upsert_calibration(
            period="2026-03",
            scope="山东省",
            wind_gw=29.8,
            solar_gw=82.5,
        )
        cal = store.latest_calibration()
        self.assertEqual(cal["period"], "2026-03")
        self.assertEqual(cal["national"]["wind_gw"], 545.2)
        self.assertEqual(len(cal["provinces"]), 1)
        self.assertEqual(cal["provinces"][0]["scope"], "山东省")

    def test_geocode_coordinate_conversion_and_province_lookup(self) -> None:
        # 天安门附近 GCJ-02 / BD-09 反算应精确回落到 WGS-84 附近（误差 < 100m）
        wgs_lon, wgs_lat = geocode.gcj02_to_wgs84(116.403874, 39.914885)
        self.assertAlmostEqual(wgs_lon, 116.3976, delta=0.003)
        self.assertAlmostEqual(wgs_lat, 39.9135, delta=0.003)

        bd_wgs_lon, bd_wgs_lat = geocode.bd09_to_wgs84(116.4103, 39.9209)
        self.assertTrue(geocode.is_in_china_bbox(bd_wgs_lon, bd_wgs_lat))
        self.assertLess(geocode.haversine_km(bd_wgs_lon, bd_wgs_lat, 116.3976, 39.9135), 0.5)

        # 本地 province_shapes.json 离线省界反查
        self.assertEqual(geocode.province_for_point(116.3976, 39.9135), "北京市")
        self.assertEqual(geocode.province_for_point(121.47, 31.23), "上海市")
        self.assertEqual(geocode.province_for_point(139.69, 35.68), "")  # 境外（东京）

    def test_geocode_baidu_api_uses_sqlite_cache(self) -> None:
        def make_resp(url: str, params: dict | None = None):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            if "place/v2/search" in url:
                q = (params or {}).get("query", "")
                if "延庆" in q:
                    resp.json.return_value = {
                        "status": 0,
                        "results": [
                            {
                                "name": "延庆风电场",
                                "location": {"lng": 116.403874, "lat": 39.914885},
                                "city": "北京市",
                                "area": "延庆区",
                            }
                        ],
                    }
                else:
                    resp.json.return_value = {"status": 0, "results": []}
            else:
                resp.json.return_value = {
                    "status": 0,
                    "result": {
                        "location": {"lng": 116.403874, "lat": 39.914885},
                        "level": "电力设施",
                        "comprehension": 85,
                    },
                }
            return resp

        mock_get = AsyncMock(side_effect=make_resp)
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value.get = mock_get

        with patch.dict(os.environ, {"BAIDU_MAP_AK": "test-dummy-ak"}):
            with patch("app.stations.geocode.httpx.AsyncClient", return_value=mock_client):
                res1 = asyncio.run(geocode.geocode_station("延庆风电场", province="北京市", district="延庆区"))
                res2 = asyncio.run(geocode.geocode_station("延庆风电场", province="北京市", district="延庆区"))

        self.assertEqual(res1["precision"], "baidu_poi")
        self.assertEqual(res1["province"], "北京市")
        self.assertEqual(res1["district"], "延庆区")
        self.assertEqual(res1["latitude"], res2["latitude"])
        # 第二次调用必须命中 SQLite 缓存，仅发起 1 次 HTTP 请求
        self.assertEqual(mock_get.await_count, 1)

    def test_sources_html_table_capacity_and_ssrf_guard(self) -> None:
        html = """
        <html><head><title>华东能源监管局准予行政许可公告</title></head>
        <body>
          <script>var secret = 1;</script>
          <table>
            <tr><th>企业名称</th><th>项目</th><th>装机规模</th></tr>
            <tr><td>国能江苏新能源</td><td>如东海上风电</td><td>30万千瓦风电项目</td></tr>
          </table>
          <a href="/xxgk/2026/a.html">发电类电力业务许可公告</a>
        </body></html>
        """
        title, text, links = sources.html_to_clean_text(html, "https://hdj.nea.gov.cn/xxgk/index.html")
        self.assertIn("华东能源监管局", title)
        self.assertIn("如东海上风电", text)
        self.assertNotIn("var secret", text)
        self.assertEqual(links[0][0], "https://hdj.nea.gov.cn/xxgk/2026/a.html")

        self.assertEqual(sources.parse_capacity_kw("30万千瓦风电项目"), 300000.0)
        self.assertEqual(sources.parse_capacity_kw("150 MW"), 150000.0)
        self.assertEqual(sources.parse_capacity_kw("1.2 GW"), 1200000.0)
        self.assertEqual(sources.parse_capacity_kw("48000 kW"), 48000.0)
        self.assertEqual(sources.parse_capacity_kw("50兆瓦光伏电站"), 50000.0)

        with self.assertRaises(ValueError):
            sources._assert_public_http_url("http://127.0.0.1:8000/api/health")
        with self.assertRaises(ValueError):
            sources._assert_public_http_url("http://169.254.169.254/latest/meta-data/")
        with self.assertRaises(ValueError):
            sources._assert_public_http_url("file:///etc/passwd")

        self.assertFalse(sources._is_article_link("https://hdj.nea.gov.cn/xxgk/index.html", "电力业务许可与监管"))
        self.assertFalse(sources._is_article_link("https://hdj.nea.gov.cn/a.html", "行政许可"))
        self.assertTrue(
            sources._is_article_link(
                "https://dbj.nea.gov.cn/dtyw/tzgg/202612/t20261217_314595.html",
                "2026年第48期电力业务许可公告",
            )
        )

    def test_llm_json_parsing_and_quota_guard(self) -> None:
        raw = '<think>分析中...</think>\n```json\n{"stations": [{"name": "测试风场", "type": "wind"}]}\n```'
        parsed = llm_client._parse_json_payload(raw)
        self.assertEqual(parsed["stations"][0]["name"], "测试风场")

        # 触发每日调用上限时必须拒绝继续调用
        store.add_llm_usage(100, 50, 150)
        with patch.dict(
            os.environ,
            {
                "NEWS_LLM_URL": "https://llm.example.com/v1",
                "NEWS_LLM_KEY": "test-key",
                "NEWS_LLM_MODEL": "demo-model",
                "NEWS_LLM_DAILY_CALLS": "1",
                "NEWS_LLM_DAILY_TOKENS": "250000",
            },
        ):
            with self.assertRaises(llm_client.LlmQuotaExceededError):
                asyncio.run(llm_client.chat_json("sys", "user"))

    def test_pipeline_ingest_dedup_and_manual_review_hot_reload(self) -> None:
        existing_station = {
            "id": "L100000000001",
            "name": "既有测试风电场",
            "short_name": "既有测试风电场",
            "province": "河北省",
            "type": "wind",
            "latitude": 41.2000,
            "longitude": 114.6000,
            "capacity_kw": 100000.0,
            "source": "gem",
        }
        extracted_mock = [
            # 1) 高置信新场站（有容量、POI 定位、在运）-> auto_approve=True 时自动入库
            {
                "name": "张北新能源一期风电场",
                "type": "wind",
                "capacity_mw": 150.0,
                "capacity_kw": 150000.0,
                "province": "河北省",
                "city": "张家口市",
                "district": "张北县",
                "location_hint": "张北县公会镇",
                "owner_name": "华能河北新能源",
                "status": "operating",
                "evidence": "装机容量 150MW 已全容量并网",
            },
            # 2) 缺少装机容量的光伏电站 -> 进入待复核队列
            {
                "name": "康保牧光互补光伏电站",
                "type": "solar",
                "capacity_mw": None,
                "capacity_kw": None,
                "province": "河北省",
                "city": "张家口市",
                "district": "康保县",
                "location_hint": "康保县忠义乡",
                "owner_name": "国电投河北",
                "status": "operating",
                "evidence": "近期完成并网",
            },
            # 3) 与库内既有场站重合（距离 < 1 km 且容量相同）-> 自动跳过
            {
                "name": "既有测试风电场项目",
                "type": "wind",
                "capacity_mw": 100.0,
                "capacity_kw": 100000.0,
                "province": "河北省",
                "city": "张家口市",
                "district": "尚义县",
                "location_hint": "尚义县",
                "owner_name": "",
                "status": "operating",
                "evidence": "装机 100MW",
            },
        ]

        async def fake_geocode(
            name: str,
            province: str = "",
            city: str = "",
            district: str = "",
            location_hint: str = "",
            owner_name: str = "",
        ):
            if "张北" in name:
                return {"latitude": 41.45, "longitude": 114.72, "province": "河北省", "precision": "baidu_poi"}
            if "康保" in name:
                return {"latitude": 41.85, "longitude": 114.61, "province": "河北省", "precision": "baidu_county"}
            return {"latitude": 41.201, "longitude": 114.601, "province": "河北省", "precision": "baidu_poi"}

        with (
            patch.object(site_forecast, "_catalog_rows", return_value=(existing_station,)),
            patch.object(site_forecast, "_custom_rows", return_value=()),
            patch.object(llm_client, "extract_stations_from_text", new=AsyncMock(return_value=extracted_mock)),
            patch.object(geocode, "geocode_station", new=AsyncMock(side_effect=fake_geocode)),
        ):
            site_forecast.reload_station_catalog()
            res = asyncio.run(
                pipeline.ingest_manual_document(
                    title="张家口新能源并网公告",
                    text="张北新能源一期风电场 150MW 全容量并网，康保牧光互补光伏电站并网，既有测试风电场 100MW。",
                )
            )
            self.assertEqual(res["extracted_count"], 3)
            self.assertEqual(res["auto_merged"], 1)
            self.assertEqual(res["excluded"], 2)

            # 合格的张北风电直接自动入库；缺容量的康保光伏与重合的既有风电均自动排除并写入只读审计记录
            all_names = {s["name"] for s in site_forecast._all_stations()}
            self.assertIn("张北新能源一期风电场", all_names)
            self.assertNotIn("康保牧光互补光伏电站", all_names)

            merged_records = store.list_candidates("auto_merged")
            excluded_records = store.list_candidates("excluded")
            self.assertEqual(len(merged_records), 1)
            self.assertEqual(len(excluded_records), 2)
            reasons = " | ".join(r["llm_reason"] for r in excluded_records)
            self.assertIn("缺少有效装机容量", reasons)
            self.assertIn("重合", reasons)

            # 模拟历史遗留 pending 记录（1 条合格、1 条缺坐标），reconcile_legacy_pending 应自动结算清零
            store.add_candidate(
                {
                    "name": "尚义县示范光伏电站",
                    "type": "solar",
                    "capacity_kw": 80000.0,
                    "province": "河北省",
                    "latitude": 41.08,
                    "longitude": 113.97,
                    "coord_precision": "baidu_county",
                    "project_status": "operating",
                    "source": "nea_license",
                    "review_status": "pending",
                }
            )
            store.add_candidate(
                {
                    "name": "未定位规划项目",
                    "type": "wind",
                    "capacity_kw": 50000.0,
                    "province": "河北省",
                    "latitude": None,
                    "longitude": None,
                    "coord_precision": "none",
                    "project_status": "operating",
                    "source": "nea_license",
                    "review_status": "pending",
                }
            )
            ov = pipeline.sync_overview()
            self.assertEqual(ov["catalog"]["synced_master_count"], 2)
            self.assertEqual(ov["catalog"]["total_stations"], len(site_forecast.STATIONS) + 3)
            self.assertEqual(ov["candidates"]["auto_merged"], 2)
            self.assertEqual(ov["candidates"]["excluded"], 3)
            self.assertEqual(store.list_candidates("pending"), [])

    def test_admin_api_auth_audit_and_model_switch(self) -> None:
        client = TestClient(app)
        # 未登录禁止访问
        unauth = client.get("/api/admin/stations/sync-overview")
        self.assertEqual(unauth.status_code, 401)

        store.add_candidate(
            {
                "name": "自动排除示例项目",
                "type": "solar",
                "capacity_kw": None,
                "province": "山东省",
                "latitude": 36.65,
                "longitude": 117.12,
                "coord_precision": "baidu_county",
                "source": "nea_license",
                "llm_reason": "缺少有效装机容量（需 ≥ 1 MW），自动排除",
                "review_status": "excluded",
            }
        )
        app.dependency_overrides[vpp_auth.require_admin] = lambda: {
            "id": 1,
            "email": "admin@example.com",
            "is_admin": True,
        }
        try:
            ov = client.get("/api/admin/stations/sync-overview")
            self.assertEqual(ov.status_code, 200)
            body = ov.json()
            self.assertIn("catalog", body)
            self.assertIn("llm", body)
            self.assertEqual(body["candidates"].get("excluded"), 1)

            cands = client.get("/api/admin/stations/candidates?status=excluded")
            self.assertEqual(cands.status_code, 200)
            self.assertEqual(cands.json()["count"], 1)

            with patch.dict(
                os.environ,
                {
                    "NEWS_LLM_URL": "https://llm.example.com/v1",
                    "NEWS_LLM_KEY": "test-key",
                    "NEWS_LLM_MODEL": "gpt-5.6-luna",
                },
            ):
                with patch.object(
                    llm_client,
                    "list_available_models",
                    new=AsyncMock(return_value=["gpt-5.6-luna", "gpt-5.8-luna", "deepseek-chat"]),
                ):
                    mres = client.get("/api/admin/stations/models")
                    self.assertEqual(mres.status_code, 200)
                    self.assertEqual(mres.json()["luna_models"], ["gpt-5.6-luna", "gpt-5.8-luna"])

                sw = client.post("/api/admin/stations/model", json={"model": "gpt-5.8-luna"})
                self.assertEqual(sw.status_code, 200)
                self.assertEqual(sw.json()["model"], "gpt-5.8-luna")
                self.assertEqual(llm_client.get_llm_config()["model"], "gpt-5.8-luna")

                with patch.object(
                    llm_client,
                    "test_model",
                    new=AsyncMock(return_value={"ok": True, "model": "gpt-6-luna", "status_code": 200, "latency_ms": 320, "reply": "OK"}),
                ):
                    tres = client.post("/api/admin/stations/model/test", json={"model": "gpt-6-luna"})
                    self.assertEqual(tres.status_code, 200)
                    self.assertTrue(tres.json()["ok"])

                revert = client.post("/api/admin/stations/model", json={"model": ""})
                self.assertEqual(revert.status_code, 200)
                self.assertEqual(revert.json()["model"], "gpt-5.6-luna")

                qres = client.post(
                    "/api/admin/stations/quota",
                    json={"daily_calls_limit": 800, "daily_tokens_limit": 3000000},
                )
                self.assertEqual(qres.status_code, 200)
                self.assertEqual(qres.json()["daily_calls_limit"], 800)
                self.assertEqual(llm_client.get_llm_config()["daily_calls_limit"], 800)
                self.assertEqual(llm_client.get_llm_config()["daily_tokens_limit"], 3000000)
        finally:
            app.dependency_overrides.pop(vpp_auth.require_admin, None)

    def test_sources_docx_capacity_signal_and_news_discovery(self) -> None:
        self.assertTrue(sources.has_capacity_signal("大唐新疆200MW风电项目全容量并网"))
        self.assertTrue(sources.has_capacity_signal("装机规模 15 万千瓦光伏电站"))
        self.assertFalse(sources.has_capacity_signal("关于准予华东某电力公司变更法定代表人的决定"))

        self.assertEqual(
            sources._nea_page_url("https://dbj.nea.gov.cn/dtyw/tzgg/index.html", 0),
            "https://dbj.nea.gov.cn/dtyw/tzgg/index.html",
        )
        self.assertEqual(
            sources._nea_page_url("https://dbj.nea.gov.cn/dtyw/tzgg/index.html", 2),
            "https://dbj.nea.gov.cn/dtyw/tzgg/index_2.html",
        )

        # 构造内存中的标准 DOCX XML 表格，验证附件文本提取
        buf = io.BytesIO()
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:tbl><w:tr>"
            "<w:tc><w:p><w:r><w:t>国能哈密新能源有限公司</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>300MW风电项目</w:t></w:r></w:p></w:tc>"
            "</w:tr></w:tbl></w:body></w:document>"
        )
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        extracted = sources._extract_docx_text(buf.getvalue())
        self.assertIn("国能哈密新能源有限公司", extracted)
        self.assertIn("300MW风电项目", extracted)

        # 验证仅保留已并网/投运的中国风光项目快讯，排除招标、开工及海外报道
        fake_links = [
            ("https://fd.bjx.com.cn/html/20261224/1001.shtml", "内蒙古300MW风电项目全容量并网发电"),
            ("https://fd.bjx.com.cn/html/20261224/1002.shtml", "某省500MW风电项目启动风机招标采购"),
            ("https://fd.bjx.com.cn/html/20261224/1003.shtml", "沙特800MW光伏电站并网发电"),
        ]
        with patch.object(
            sources,
            "fetch_webpage_text",
            new=AsyncMock(return_value=("北极星风电", "", fake_links)),
        ):
            with patch.object(
                sources,
                "NEWS_GRID_FEEDS",
                [("北极星风电", "https://fd.bjx.com.cn/xm/", True)],
            ):
                links = asyncio.run(sources.discover_grid_news_links(max_links=10, max_pages=1))
        self.assertEqual(len(links), 1)
        self.assertIn("内蒙古300MW风电项目全容量并网发电", links[0]["title"])

    def test_public_new_stations_feed_api(self) -> None:
        store.upsert_master_station(
            {
                "id": "news_grid:nm-wind-300",
                "name": "巴彦淖尔300MW风电场",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 40.75,
                "longitude": 107.39,
                "province": "内蒙古自治区",
                "city": "巴彦淖尔市",
                "district": "乌拉特中旗",
                "owner_name": "华能内蒙古新能源",
                "source": "news_grid",
                "source_id": "bjx-1001",
                "source_url": "https://fd.bjx.com.cn/html/20261224/1001.shtml",
                "source_title": "内蒙古300MW风电项目全容量并网发电",
                "raw_excerpt": "位于巴彦淖尔市乌拉特中旗的300MW风电项目于今日实现全容量并网。",
                "coord_precision": "baidu_poi",
                "confidence": 0.94,
            }
        )
        store.upsert_master_station(
            {
                "id": "nea_license:xj-solar-200",
                "name": "哈密伊州200MW光伏电站",
                "type": "solar",
                "capacity_kw": 200000.0,
                "latitude": 42.83,
                "longitude": 93.51,
                "province": "新疆维吾尔自治区",
                "city": "哈密市",
                "district": "伊州区",
                "owner_name": "国电投新疆能源",
                "source": "nea_license",
                "source_id": "xj-01",
                "source_url": "https://xjb.nea.gov.cn/demo.html",
                "source_title": "新疆能源监管办2026年电力业务许可公告",
                "raw_excerpt": "准予国电投新疆能源200MW光伏项目发电业务许可。",
                "coord_precision": "baidu_county",
                "confidence": 0.91,
            }
        )

        # 未登录即可公开访问每日新增场站播报接口
        client = TestClient(app)
        resp = client.get("/api/stations/new-feed?days=30&limit=20")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["summary"]["total_synced_count"], 2)
        self.assertEqual(body["summary"]["total_synced_capacity_mw"], 500.0)
        self.assertGreaterEqual(len(body["by_day"]), 1)
        by_id = {item["id"]: item for item in body["items"]}
        wind_item = by_id["news_grid:nm-wind-300"]
        self.assertEqual(wind_item["source_label"], "行业并网快讯")
        self.assertEqual(wind_item["source_url"], "https://fd.bjx.com.cn/html/20261224/1001.shtml")
        self.assertIn("全容量并网", wind_item["raw_excerpt"])
        self.assertEqual(wind_item["capacity_mw"], 300.0)

        # 类型筛选
        solar_only = client.get("/api/stations/new-feed?type=solar")
        self.assertEqual(solar_only.status_code, 200)
        self.assertEqual(len(solar_only.json()["items"]), 1)
        self.assertEqual(solar_only.json()["items"][0]["id"], "nea_license:xj-solar-200")

    def test_five_mw_gate_and_unnamed_osm_purge(self) -> None:
        # 1) 小于 5 MW 应被门禁自动排除
        ok_small, reason_small = pipeline._evaluate_qualification(
            name="某县屋顶分布式光伏电站",
            dedup_action="new",
            dedup_reason="",
            project_status="operating",
            stype="solar",
            cap_kw=4350.0,
            lat=21.71,
            lon=108.44,
            province="广西壮族自治区",
            precision="exact_plant",
        )
        self.assertFalse(ok_small)
        self.assertIn("5 MW", reason_small)

        # 2) 无真实站名（OSM 编号占位名）即使 >= 5 MW 也必须被拒
        ok_osm, reason_osm = pipeline._evaluate_qualification(
            name="广西光伏电站 (OSM-1595609758)",
            dedup_action="new",
            dedup_reason="",
            project_status="operating",
            stype="solar",
            cap_kw=50000.0,
            lat=21.71,
            lon=108.44,
            province="广西壮族自治区",
            precision="exact_plant",
        )
        self.assertFalse(ok_osm)
        self.assertIn("真实场站名称", reason_osm)

        # 3) 历史已入库的无名 OSM 站与 < 5 MW 站应由 purge_unqualified_master_stations 自动清理，合规 >= 5 MW 真名站保留
        store.upsert_master_station(
            {
                "id": "osm:way1595609758",
                "name": "广西光伏电站 (OSM-1595609758)",
                "type": "solar",
                "capacity_kw": 4350.0,
                "latitude": 21.715,
                "longitude": 108.447,
                "province": "广西壮族自治区",
                "source": "osm",
                "coord_precision": "exact_plant",
            }
        )
        store.upsert_master_station(
            {
                "id": "nea_license:valid-50mw",
                "name": "钦州浦北50MW风电场",
                "type": "wind",
                "capacity_kw": 50000.0,
                "latitude": 22.27,
                "longitude": 109.55,
                "province": "广西壮族自治区",
                "source": "nea_license",
                "coord_precision": "baidu_poi",
            }
        )
        purged = store.purge_unqualified_master_stations(dedup.MIN_CAPACITY_KW)
        self.assertEqual(purged, ["osm:way1595609758"])
        remaining = {r["id"] for r in store.list_operating_master_stations()}
        self.assertEqual(remaining, {"nea_license:valid-50mw"})

    def test_four_layer_zero_waste_dedup_funnel(self) -> None:
        # L1 规范化 URL：http/https、utm 追踪参数、锚点变化仍应命中已处理
        base_url = "https://fd.bjx.com.cn/html/20261224/1001.shtml"
        article_a = (
            "北极星风力发电网讯：近日，华能集团位于内蒙古自治区巴彦淖尔市乌拉特中旗的300MW陆上风电项目顺利完成全部风机吊装与调试，"
            "实现全容量并网发电。该项目总投资约18亿元，安装50台单机容量6MW风力发电机组，配套建设一座220千伏升压站及储能系统，"
            "投产后预计年上网电量可达8.5亿千瓦时，每年可节约标准煤约26万吨，减少二氧化碳排放约70万吨，有力支撑蒙西电网绿色低碳转型。"
        )
        ch_a = dedup.content_sha256(article_a)
        sh_a = dedup.simhash_to_hex(dedup.simhash64(article_a))
        ev_a = dedup.extract_event_signature("内蒙古乌拉特中旗300MW风电项目全容量并网发电", article_a)
        self.assertIsNotNone(ev_a)
        store.record_document(
            "news_grid",
            base_url,
            "内蒙古乌拉特中旗300MW风电项目全容量并网发电",
            extracted_count=1,
            status="ok",
            content_hash=ch_a,
            simhash_hex=sh_a,
            event_sig=ev_a["sig_str"],
        )
        self.assertTrue(store.is_document_processed("http://fd.bjx.com.cn/html/20261224/1001.shtml?utm_source=wx&from=share#top"))

        # L2 近似 SimHash：不同媒体洗稿转载（改导语与媒体署名）应被零 LLM 拦截
        article_repost = (
            "索比光伏网讯：来源：中国电力新闻网。近日，华能集团位于内蒙古自治区巴彦淖尔市乌拉特中旗的300MW陆上风电项目顺利完成全部风机吊装与调试，"
            "实现全容量并网发电。该项目总投资约18亿元，安装50台单机容量6MW风力发电机组，配套建设一座220千伏升压站及储能系统，"
            "投产后预计年上网电量可达8.5亿千瓦时，每年可节约标准煤约26万吨，减少二氧化碳排放约70万吨，有力支撑蒙西电网绿色低碳转型。责任编辑：张三"
        )
        sh_b = dedup.simhash_to_hex(dedup.simhash64(article_repost))
        self.assertLessEqual(dedup.hamming_distance_hex(sh_a, sh_b), 6)
        hit_l2 = store.find_duplicate_document(content_hash=dedup.content_sha256(article_repost), simhash_hex=sh_b)
        self.assertIsNotNone(hit_l2)
        self.assertIn(hit_l2["layer"], {"L2_exact", "L2_simhash"})

        # L3 跨媒体同项目事件签名：完全不同措辞的另一篇快讯仍命中同省 + 同类型 + 同容量(30万千瓦=300MW) + 核心地名
        ev_c = dedup.extract_event_signature("华能内蒙古乌拉特中旗30万千瓦风电场顺利投产送电")
        self.assertIsNotNone(ev_c)
        hit_l3 = store.find_duplicate_document(event_sig=ev_c)
        self.assertIsNotNone(hit_l3)
        self.assertEqual(hit_l3["layer"], "L3_event")

        # L4 规则直解：表头规整且行内明确风/光类型的能源局表格 0 LLM 提取，自动跳过火电/承装/小于5MW
        clean_table = "\n".join(
            [
                "| 序号 | 类别 | 企业名称 | 申请事项 | 许可事项 |",
                "| 1 | 发电类企业 | 大唐酒泉瓜州风力发电有限公司 | 新申请 | 新建风电机组，总容量 200 MW |",
                "| 2 | 发电类企业 | 国能肃州光伏发电有限公司 | 新申请 | 新建光伏发电单元，装机容量 15 万千瓦 |",
                "| 3 | 发电类企业 | 某县屋顶光伏有限公司 | 新申请 | 新建光伏机组，总容量 2.5 MW |",
                "| 4 | 发电类企业 | 某热电厂有限公司 | 新申请 | 新建燃煤火电机组，总容量 600 MW |",
                "| 5 | 承装修试类企业 | 某电力安装公司 | 新申请 | 承装二级、承修二级 |",
            ]
        )
        items, needs_llm = dedup.parse_structured_nea_table(clean_table, bureau_name="甘肃能源监管办")
        self.assertFalse(needs_llm)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["type"], "wind")
        self.assertEqual(items[0]["capacity_kw"], 200000.0)
        self.assertEqual(items[1]["type"], "solar")
        self.assertEqual(items[1]["capacity_kw"], 150000.0)
        self.assertEqual(items[1]["province"], "甘肃省")

        # 含混名称（仅写「新能源有限公司」且未标风/光）必须回退 LLM，不瞎猜
        ambiguous_table = "\n".join(
            [
                "| 序号 | 类别 | 企业名称 | 申请事项 | 许可事项 |",
                "| 1 | 发电类企业 | 兴化市天宿汇新能源有限公司 | 新申请 | 新建#1机组（容量69.98 MW）,总容量69.98 MW |",
            ]
        )
        _, needs_llm_amb = dedup.parse_structured_nea_table(ambiguous_table, bureau_name="江苏能源监管办")
        self.assertTrue(needs_llm_amb)

    def test_expanded_sources_and_single_line_table_cleaner(self) -> None:
        self.assertGreaterEqual(len(sources.NEA_LICENSE_FEEDS), 18)
        self.assertEqual(len(sources.NEWS_GRID_FEEDS), 13)

        # 验证 <tr> 内含源码换行符与 <p> 标签时仍保持完整单行
        html = """
        <table>
          <tr>
            <td><p>1</p></td>
            <td><p>发电类企业</p></td>
            <td><p>兴化风电有限公司</p></td>
            <td><p>100 MW</p></td>
          </tr>
        </table>
        """
        _, text, _ = sources.html_to_clean_text(html)
        lines = [ln for ln in text.splitlines() if "兴化风电有限公司" in ln]
        self.assertEqual(len(lines), 1)
        self.assertIn("100 MW", lines[0])

        # 验证真实短站名（如「云南洒谷风电场」）不被误判为省名占位词，仅拦截「广西光伏电站」类空泛省名占位词
        self.assertFalse(dedup.is_synthetic_or_unnamed("云南洒谷风电场"))
        self.assertTrue(dedup.is_synthetic_or_unnamed("广西光伏电站"))
        self.assertTrue(dedup.is_synthetic_or_unnamed("广西光伏电站 (OSM-1595609758)"))

        # 验证标题清洗与新闻正文侧边栏截断（防「相关阅读/新闻排行榜」被误抽）
        self.assertEqual(sources.clean_article_title("3图 新疆油田阿勒泰吉木乃80万千瓦风光发电项目\u200c"), "新疆油田阿勒泰吉木乃80万千瓦风光发电项目")
        self.assertEqual(sources.clean_article_title("·湖北省首个风光一体项目 2026-12-14"), "湖北省首个风光一体项目")
        messy_news = "\n".join(
            [
                "首页",
                "要闻",
                "当前位置：首页 > 项目 > 正文",
                "华能巴代光伏电站实现全容量并网投产",
                "12月10日，华能澜沧江公司糯扎渡电厂水光一体化基地巴代光伏电站实现全容量并网投产，电站总装机240兆瓦，年均发电量3.74亿千瓦时。",
                "责任编辑：肖舟",
                "相关阅读",
                "山东东营垦利100万千瓦海上光伏项目并网发电",
            ]
        )
        trimmed = sources.extract_news_main_body(messy_news, title="华能巴代光伏电站实现全容量并网投产")
        self.assertIn("240兆瓦", trimmed)
        self.assertNotIn("东营垦利", trimmed)

    def test_station_lookup_auto_reloads_newly_synced_station(self) -> None:
        # 先预热目录缓存，模拟服务运行期间后台任务新写入了一座场站
        site_forecast.reload_station_catalog()
        _ = site_forecast._all_stations()

        new_id = "nea_backfill:live-hot-001"
        store.upsert_master_station(
            {
                "id": new_id,
                "name": "吉林白城镇赉200MW风电场",
                "type": "wind",
                "capacity_kw": 200000.0,
                "latitude": 45.84,
                "longitude": 123.20,
                "province": "吉林省",
                "city": "白城市",
                "district": "镇赉县",
                "source": "nea_backfill",
                "coord_precision": "baidu_county",
            }
        )
        # 不手工调 reload_station_catalog()，直接查 _station 应自动热重载并命中，绝不报「站点不存在」
        found = site_forecast._station(new_id)
        self.assertEqual(found["id"], new_id)
        self.assertEqual(found["name"], "吉林白城镇赉200MW风电场")

        with self.assertRaises(ValueError):
            site_forecast._station("nea_backfill:definitely-missing")

    def test_sync_progress_logs_interrupted_recovery_and_api(self) -> None:
        run_id = store.start_sync_run("nea_backfill", "manual")
        store.update_sync_run_progress(
            run_id,
            docs_scanned=12,
            llm_calls=9,
            auto_merged=4,
            skipped=7,
            message="进度 30/240 · 已解析 12/240 篇",
        )
        store.append_sync_log(run_id, "nea_backfill", "启动历史许可多页回溯…", "info")
        store.append_sync_log(run_id, "nea_backfill", "✓ 入库：吉林白城镇赉200MW风电场", "ok")
        store.append_sync_log(run_id, "nea_backfill", "防重省流（L2_exact）· 某重复公告", "skip")

        runs = store.recent_sync_runs(5)
        self.assertEqual(runs[0]["id"], run_id)
        self.assertEqual(runs[0]["status"], "running")
        self.assertEqual(runs[0]["docs_scanned"], 12)
        self.assertEqual(runs[0]["auto_merged"], 4)
        self.assertIn("12/240", runs[0]["message"])

        logs = store.list_sync_logs(limit=20, run_id=run_id)
        self.assertEqual(len(logs), 3)
        self.assertEqual([item["level"] for item in logs], ["info", "ok", "skip"])

        app.dependency_overrides[vpp_auth.require_admin] = lambda: {"id": 1, "role": "admin"}
        try:
            client = TestClient(app)
            # 访问 sync-overview（锁空闲时）应自动把重启残留的 running 修正为 interrupted
            ov = client.get("/api/admin/stations/sync-overview")
            self.assertEqual(ov.status_code, 200)
            self.assertEqual(ov.json()["recent_runs"][0]["status"], "interrupted")
            self.assertIn("服务重启中断", ov.json()["recent_runs"][0]["message"])

            res = client.get(f"/api/admin/stations/logs?limit=50&run_id={run_id}")
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertFalse(body["sync_running"])
            self.assertEqual(body["count"], 3)
            self.assertIn("入库", body["items"][1]["message"])
        finally:
            app.dependency_overrides.pop(vpp_auth.require_admin, None)

    def test_geocode_rejects_cross_province_and_hq_office_drift(self) -> None:
        self.assertEqual(geocode._infer_place_from_name("华电榆树市能源有限公司"), "榆树市")
        self.assertEqual(geocode._infer_place_from_name("大唐吉林省白城市镇赉县光伏电站"), "镇赉县")
        self.assertEqual(geocode._infer_place_from_name("国家电投阿巴嘎旗风电场"), "阿巴嘎旗")
        self.assertEqual(geocode._infer_place_from_name("某省经济开发区光伏电站"), "")

        # 场景 1：镇赉分公司 POI 漂移到长春市朝阳区总部 → 必须被拒绝并回退到镇赉县坐标
        hq_hit = {
            "latitude": 43.88,
            "longitude": 125.29,
            "province": "吉林省",
            "city": "长春市",
            "district": "朝阳区",
            "precision": "baidu_poi",
        }
        county_hit = {
            "latitude": 45.84,
            "longitude": 123.20,
            "province": "吉林省",
            "city": "白城市",
            "district": "镇赉县",
            "precision": "baidu_county",
        }

        async def fake_geo_once(addr: str, city_hint: str = ""):
            if "镇赉" in addr:
                return county_hit
            return hq_hit

        with patch.object(geocode, "baidu_ak", return_value="test-ak"), patch.object(
            geocode, "_query_baidu_place", new=AsyncMock(return_value=hq_hit)
        ), patch.object(geocode, "_query_baidu_once", side_effect=fake_geo_once):
            res = asyncio.run(
                geocode.geocode_station(
                    name="华能吉林发电有限公司镇赉分公司",
                    province="吉林省",
                    city="白城市",
                    district="镇赉县",
                )
            )
        self.assertEqual(res["district"], "镇赉县")
        self.assertAlmostEqual(res["latitude"], 45.84, places=2)

        # 场景 2：华电榆树市能源有限公司无显式 district 时自动推断「榆树市」，拒绝跨省飘到包头市
        wrong_prov_hit = {
            "latitude": 40.66,
            "longitude": 109.84,
            "province": "内蒙古自治区",
            "city": "包头市",
            "district": "昆都仑区",
            "precision": "baidu_poi",
        }
        yushu_hit = {
            "latitude": 44.83,
            "longitude": 126.55,
            "province": "吉林省",
            "city": "长春市",
            "district": "榆树市",
            "precision": "baidu_county",
        }
        with patch.object(geocode, "baidu_ak", return_value="test-ak"), patch.object(
            geocode, "_query_baidu_place", new=AsyncMock(return_value=wrong_prov_hit)
        ), patch.object(geocode, "_query_baidu_once", new=AsyncMock(return_value=yushu_hit)):
            res2 = asyncio.run(
                geocode.geocode_station(
                    name="华电榆树市能源有限公司",
                    province="",
                    city="",
                    district="",
                )
            )
        self.assertEqual(res2["district"], "榆树市")
        self.assertEqual(res2["province"], "吉林省")

    def test_deepseek_non_thinking_json_retry_and_nea_compaction(self) -> None:
        # 1) DeepSeek 请求自动附带 thinking.disabled + json_object，且命中空 content 时自动重试恢复
        captured_payloads: list[dict[str, object]] = []
        responses = [
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "length",
                            "message": {"content": "", "reasoning_content": "长篇思考占满预算..."},
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 4096, "total_tokens": 4216},
                },
            ),
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"stations": [{"name": "测试风电场", "type": "wind"}]}'},
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 48, "total_tokens": 168},
                },
            ),
        ]

        async def fake_post(self_client, url, headers=None, json=None):
            captured_payloads.append(dict(json or {}))
            return responses.pop(0)

        with patch.dict(
            os.environ,
            {
                "NEWS_LLM_URL": "https://api.deepseek.com",
                "NEWS_LLM_KEY": "test-ds-key",
                "NEWS_LLM_MODEL": "deepseek-flash",
                "STATIONS_LLM_DAILY_CALLS": "100",
                "STATIONS_LLM_DAILY_TOKENS": "1000000",
            },
            clear=False,
        ), patch.object(httpx.AsyncClient, "post", new=fake_post):
            parsed, usage = asyncio.run(llm_client.chat_json("返回 JSON", "测试正文", max_tokens=4096))

        self.assertEqual(len(captured_payloads), 2)
        self.assertEqual(captured_payloads[0].get("thinking"), {"type": "disabled"})
        self.assertEqual(captured_payloads[0].get("response_format"), {"type": "json_object"})
        self.assertEqual(captured_payloads[1].get("max_tokens"), 8192)
        self.assertEqual(parsed["stations"][0]["name"], "测试风电场")
        self.assertEqual(usage["total_tokens"], 4384)

        # 2) 非 DeepSeek 网关不传 thinking；若中转网关对 response_format 报 400 则自动剥离并重试成功
        non_ds_payloads: list[dict[str, object]] = []
        non_ds_resps = [
            httpx.Response(400, json={"error": {"message": "unsupported response_format"}}),
            httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"stations": []}'}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
                },
            ),
        ]

        async def fake_post_non_ds(self_client, url, headers=None, json=None):
            non_ds_payloads.append(dict(json or {}))
            return non_ds_resps.pop(0)

        with patch.dict(
            os.environ,
            {
                "NEWS_LLM_URL": "https://proxy.example.com/v1",
                "NEWS_LLM_KEY": "test-key",
                "NEWS_LLM_MODEL": "gpt-5.6-luna",
                "STATIONS_LLM_DAILY_CALLS": "100",
                "STATIONS_LLM_DAILY_TOKENS": "1000000",
            },
            clear=False,
        ), patch.object(httpx.AsyncClient, "post", new=fake_post_non_ds):
            parsed2, _ = asyncio.run(llm_client.chat_json("返回 JSON", "测试正文"))

        self.assertNotIn("thinking", non_ds_payloads[0])
        self.assertIn("response_format", non_ds_payloads[0])
        self.assertNotIn("response_format", non_ds_payloads[1])
        self.assertEqual(parsed2, {"stations": []})

        # 3) 能源局大表无损精简：剔除承装修试、到期注销与导航页脚，绝对保留含容量与风光行
        raw_nea = "\n".join(
            [
                "设为首页",
                "工作邮箱",
                "告知承诺制流程许可公告（[2026]48号）",
                "告知承诺书1.rar",
                "| 序号 | 类别 | 企业名称 | 申请事项 | 许可事项",
                "| 1 | 承装修试类企业 | 某电力建设有限公司 | 许可事项变更 | 承装三级、承修三级、承试三级",
                "| 2 | 发电类企业 | 某新能源风电有限公司 | 新申请 | 新建风电机组，总容量 100 MW",
                "| 3 | 发电类企业 | 某光伏科技有限公司 | 登记事项变更 | 法定代表人姓名变更",
                "60 某工程有限公司 到期注销许可",
                "京ICP备11044902号",
            ]
        )
        compacted = sources.compact_nea_license_text(raw_nea)
        self.assertIn("100 MW", compacted)
        self.assertIn("某光伏科技有限公司", compacted)
        self.assertNotIn("承装修试类企业", compacted)
        self.assertNotIn("到期注销许可", compacted)
        self.assertNotIn("告知承诺书1.rar", compacted)
        self.assertNotIn("京ICP备11044902号", compacted)

    def test_parenthesized_header_capacity_rescan_unlock_and_scanned_pdf_vision(self) -> None:
        # 1) 东北局 300(MW) 括号单位 + 华北/甘肃表头「容量（MW）」均应命中容量信号，纯法人变更仍为 False
        self.assertTrue(sources.has_capacity_signal("| 1 | 大庆圣泉绿色风电有限公司 | 新申请 | 新建#1-#30风电机组300(MW) | 准予许可"))
        self.assertTrue(sources.has_capacity_signal("序号 单位名称 许可类型 容量（MW） 许可证号\n1 蒙能新能源 新申请 1000 1010526-01365"))
        self.assertTrue(sources.has_capacity_signal("序号 | 企业名称 | 装机容量(MW)\n1 | 甘肃电投风电公司 | 50.34"))
        self.assertFalse(sources.has_capacity_signal("| 1 | 某电力公司 | 登记事项变更 | 法定代表人由张三变更为李四 |"))

        # 2) L4 规则直解：东北 300(MW) 与甘肃表头 装机容量(MW) 均可 0 Token 提取
        ne_table = "\n".join(
            [
                "| 序号 | 企业名称 | 申请事项 | 许可内容 | 决定",
                "| 1 | 大庆圣泉绿色风电有限公司 | 新申请 | 新建#1-#30风电机组300(MW) | 准予许可",
                "| 2 | 辽宁沈煤红阳热电有限公司 | 登记事项变更 | 法定代表人变更 | 准予变更",
            ]
        )
        ne_items, ne_llm = dedup.parse_structured_nea_table(ne_table, bureau_name="东北能源监管局")
        self.assertFalse(ne_llm)
        self.assertEqual(len(ne_items), 1)
        self.assertEqual(ne_items[0]["type"], "wind")
        self.assertEqual(ne_items[0]["capacity_kw"], 300000.0)

        gs_table = "\n".join(
            [
                "序号 | 许可证编号 | 企业名称 | 装机容量(MW) | 许可性质",
                "1 | / | 大唐景泰风电有限责任公司 | 50.34 | 新申请",
            ]
        )
        gs_items, gs_llm = dedup.parse_structured_nea_table(gs_table, bureau_name="甘肃能源监管办")
        self.assertFalse(gs_llm)
        self.assertEqual(len(gs_items), 1)
        self.assertEqual(gs_items[0]["capacity_kw"], 50340.0)
        self.assertEqual(gs_items[0]["province"], "甘肃省")

        # 3) 旧版 v1 误跳过记录自动放开重扫一次，新版 [v2] 跳过与正常已解析记录仍 L1 锁定
        u_old = "https://dbj.nea.gov.cn/dtyw/tzgg/202612/t20261215_old.html"
        u_v2 = "https://dbj.nea.gov.cn/dtyw/tzgg/202612/t20261215_v2.html"
        u_ok = "https://dbj.nea.gov.cn/dtyw/tzgg/202612/t20261215_ok.html"
        store.record_document("nea_backfill", u_old, "旧误杀", status="ok", error="无装机容量字段（跳过不耗配额）")
        store.record_document("nea_backfill", u_v2, "新真无容量", status="ok", error="无装机容量字段[v2]（跳过不耗配额）")
        store.record_document("nea_backfill", u_ok, "已解析", status="ok", extracted_count=2)
        self.assertFalse(store.is_document_processed(u_old))
        self.assertTrue(store.is_document_processed(u_v2))
        self.assertTrue(store.is_document_processed(u_ok))

        # 4) 扫描版 PDF 触发多模态识图：校验发送给 DeepSeek 的 image_url 载荷结构与 pipeline 识图分支
        captured: list[dict[str, object]] = []

        async def fake_vision_post(self_client, url, headers=None, json=None):
            captured.append(dict(json or {}))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": '{"stations": [{"name": "宁夏石嘴山200MW风电场", "type": "wind", "capacity_mw": 200, "province": "宁夏回族自治区", "city": "石嘴山市", "district": "平罗县", "status": "operating", "evidence": "第1页表格 200MW 风电"}]}'
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980},
                },
            )

        fake_img = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD="
        with patch.dict(
            os.environ,
            {
                "NEWS_LLM_URL": "https://api.deepseek.com",
                "NEWS_LLM_KEY": "test-ds-key",
                "NEWS_LLM_MODEL": "deepseek-flash",
                "STATIONS_LLM_DAILY_CALLS": "100",
                "STATIONS_LLM_DAILY_TOKENS": "1000000",
            },
            clear=False,
        ), patch.object(httpx.AsyncClient, "post", new=fake_vision_post):
            items = asyncio.run(
                llm_client.extract_stations_from_images(
                    "国家能源局西北监管局行政许可公告（2026年第54号）",
                    [fake_img],
                    source_hint="国家能源局西北能源监管局发电类电力业务许可扫描公告",
                )
            )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "宁夏石嘴山200MW风电场")
        self.assertEqual(captured[0].get("thinking"), {"type": "disabled"})
        user_content = captured[0]["messages"][1]["content"]
        self.assertIsInstance(user_content, list)
        self.assertEqual(user_content[1]["type"], "image_url")
        self.assertEqual(user_content[1]["image_url"]["detail"], "high")

    def test_geocoding_v3_without_district_and_zero_llm_rescue(self) -> None:
        # 复现真实故障：百度 Geocoding v3 返回体不含 district 字段、仅回填 city_hint（如 贵阳市），此前被误杀
        v3_hit = {
            "latitude": 26.84,
            "longitude": 106.59,
            "province": "贵州省",
            "city": "贵阳市",
            "precision": "baidu_county",
            "provider": "baidu",
        }
        with patch.object(geocode, "baidu_ak", return_value="test-ak"), patch.object(
            geocode, "_query_baidu_place", new=AsyncMock(return_value=None)
        ), patch.object(geocode, "_query_baidu_once", new=AsyncMock(return_value=v3_hit)):
            res = asyncio.run(
                geocode.geocode_station(
                    name="修文县高仓风电场",
                    province="贵州省",
                    city="贵阳市",
                    district="修文县",
                )
            )
        self.assertEqual(res["precision"], "baidu_county")
        self.assertAlmostEqual(res["latitude"], 26.84, places=2)

        # 验证启动零 LLM 补救：把此前因「无法定位」误排除的候选自动补救入库并热重载目录
        store.put_geocode_cache("baidu:贵阳市|贵州省贵阳市修文县", None, None, precision="none", provider="baidu")
        cand_id = store.add_candidate(
            {
                "name": "修文县高仓风电场",
                "type": "wind",
                "capacity_kw": 100000.0,
                "province": "贵州省",
                "city": "贵阳市",
                "district": "修文县",
                "project_status": "operating",
                "source": "nea_backfill",
                "source_url": "https://gzb.nea.gov.cn/demo70.html",
                "source_title": "行政许可决定书（黔监能许可〔2026〕70号）",
                "llm_reason": "无法定位中国境内合法经纬度坐标，自动排除",
                "review_status": "excluded",
            }
        )
        with patch.object(geocode, "baidu_ak", return_value="test-ak"), patch.object(
            geocode, "_query_baidu_place", new=AsyncMock(return_value=None)
        ), patch.object(geocode, "_query_baidu_once", new=AsyncMock(return_value=v3_hit)):
            report = asyncio.run(pipeline.rescue_failed_geocodes(limit=20))
        self.assertEqual(report["checked"], 1)
        self.assertEqual(report["rescued"], 1)
        updated_cand = store.get_candidate(cand_id)
        self.assertEqual(updated_cand["review_status"], "auto_merged")
        self.assertAlmostEqual(float(updated_cand["latitude"]), 26.84, places=2)
        masters = store.list_operating_master_stations()
        self.assertTrue(any(m["name"] == "修文县高仓风电场" for m in masters))

    def test_non_renewable_guard_and_purge(self) -> None:
        # 1) 真实误入的煤电/水电/热电必须被拦截
        for bad_name in (
            "中煤广元能源有限公司",
            "国家电投贵州金元织金“上大压小”异地改建项目",
            "国能大渡河枕头坝发电有限公司",
            "山东淄博瑞光热电有限公司",
            "河北建投西柏坡第三发电有限责任公司",
        ):
            is_bad, _ = dedup.is_non_renewable_station(bad_name)
            self.assertTrue(is_bad, f"Expected {bad_name} to be flagged as non-renewable")

        # 2) 真实水光互补/核电温排区海上光伏/煤电厂配建光伏/粤水电风电必须放行
        for good_name in (
            "毛尔盖水电站42万KW水光互补项目（光伏）",
            "中广核宁德核电温排区200MW海上光伏",
            "国网能源和丰煤电有限公司300MW光伏项目",
            "阿瓦提县粤水电能源有限公司400MW光伏",
            "威宁县象鼻岭水电站水风光互补风电场",
        ):
            is_bad, reason = dedup.is_non_renewable_station(good_name)
            self.assertFalse(is_bad, f"False positive on {good_name}: {reason}")

        # 3) purge_unqualified_master_stations 自动清掉已入库的非风光误入站
        store.upsert_master_station(
            {
                "id": "nea_backfill:coal-1000",
                "name": "中煤广元能源有限公司",
                "type": "wind",
                "capacity_kw": 1000000.0,
                "latitude": 32.43,
                "longitude": 105.84,
                "province": "四川省",
                "source": "nea_backfill",
                "coord_precision": "baidu_county",
            }
        )
        store.upsert_master_station(
            {
                "id": "nea_backfill:real-pv-200",
                "name": "中广核宁德核电温排区200MW海上光伏",
                "type": "solar",
                "capacity_kw": 200000.0,
                "latitude": 27.04,
                "longitude": 120.28,
                "province": "福建省",
                "source": "nea_backfill",
                "coord_precision": "baidu_county",
            }
        )
        purged = store.purge_unqualified_master_stations(dedup.MIN_CAPACITY_KW)
        self.assertIn("nea_backfill:coal-1000", purged)
        self.assertNotIn("nea_backfill:real-pv-200", purged)

    def test_no_shrink_on_update_capacity_and_base_restore(self) -> None:
        # 1) 分期小容量（50 MW）命中已有 500 MW 大站时，不得覆盖改小，应判 duplicate 保留原容量
        base_station = {
            "id": "gem:L100001018964",
            "name": "三峡新能源新疆达坂城风电场",
            "type": "wind",
            "capacity_kw": 500000.0,
            "latitude": 43.36,
            "longitude": 88.31,
            "province": "新疆维吾尔自治区",
            "source": "gem",
        }
        idx = pipeline._SpatialIndex([base_station])
        outcome, info = asyncio.run(
            pipeline._process_candidate_record(
                {
                    "name": "三峡新能源新疆达坂城风电有限公司50MW扩建",
                    "type": "wind",
                    "capacity_kw": 50000.0,
                    "latitude": 43.361,
                    "longitude": 88.311,
                    "province": "新疆维吾尔自治区",
                    "source": "nea_backfill",
                    "coord_precision": "baidu_town",
                    "project_status": "operating",
                },
                idx,
                allow_auto_merge=True,
                use_llm_disambig=False,
            )
        )
        self.assertEqual(outcome, "excluded")
        self.assertIn("保留更大整站容量", info["reason"])

        # 2) restore_shrunken_base_stations 自动回退已被改小的 gem:* 覆盖，同时保留真正扩容的 gem:*
        store.upsert_master_station(
            {
                "id": "gem:L100001018964",
                "name": "三峡新能源新疆达坂城风电有限公司50MW",
                "type": "wind",
                "capacity_kw": 50000.0,
                "latitude": 43.36,
                "longitude": 88.31,
                "province": "新疆维吾尔自治区",
                "source": "nea_backfill",
                "coord_precision": "baidu_town",
            }
        )
        store.upsert_master_station(
            {
                "id": "gem:L100000803313",
                "name": "吴忠第六十五光伏电站",
                "type": "solar",
                "capacity_kw": 1000000.0,
                "latitude": 37.99,
                "longitude": 106.20,
                "province": "宁夏回族自治区",
                "source": "nea_backfill",
                "coord_precision": "baidu_town",
            }
        )
        restored = store.restore_shrunken_base_stations(
            {"gem:L100001018964": 500000.0, "gem:L100000803313": 30000.0}
        )
        self.assertEqual([r["id"] for r in restored], ["gem:L100001018964"])
        remaining_ids = {m["id"] for m in store.list_operating_master_stations()}
        self.assertNotIn("gem:L100001018964", remaining_ids)
        self.assertIn("gem:L100000803313", remaining_ids)

    def test_zhejiang_priority_attachments_and_hbj_compaction(self) -> None:
        # 1) 浙江办 20+ 附件列表：跳过前排承装企业，精准挑出第 6 行的发电类企业 PDF
        zjb_body = "\n".join(
            [
                "| 1 | 宁波恒信工程检测有限公司 | 承装（修、试）类企业 | 许可事项变更",
                "| 2 | 宁波冬日机电设备有限公司 | 承装（修、试）类企业 | 登记事项变更",
                "| 6 | 宁波枫林绿色能源开发有限公司 | 发电类企业 | 许可事项变更",
                "| 20 | 宁波中华纸业有限公司 | 发电类企业 | 主动注销",
            ]
        )
        atts = [
            ("https://zjb.nea.gov.cn/p1.pdf", "准予宁波恒信工程检测有限公司行政许可的决定.pdf"),
            ("https://zjb.nea.gov.cn/p2.pdf", "准予宁波冬日机电设备有限公司行政许可的决定.pdf"),
            ("https://zjb.nea.gov.cn/p6.pdf", "准予宁波枫林绿色能源开发有限公司行政许可的决定.pdf"),
            ("https://zjb.nea.gov.cn/p20.pdf", "准予宁波中华纸业有限公司行政许可的决定.pdf"),
        ]
        picked = sources._select_priority_attachments(zjb_body, atts, max_attachments=6)
        self.assertEqual([u for u, _ in picked], ["https://zjb.nea.gov.cn/p6.pdf"])

        # 2) 华北局大表精简：剔除“3 级 3 级 3 级”承装修试行，保留发电类容量行
        hbj_raw = "\n".join(
            [
                "华北能源监管局行政许可公告（2026年第50期）",
                "一、电力业务许可审批企业名单",
                "序号 单位名称 许可类型 容量（MW） 许可证号",
                "2 邯郸市宏强风力发电有限公司 新申请 50 1910326-01770",
                "1 天津市国为电力科技有限公司 新申请 3 级 3 级 3 级 1-2-00210-2026",
                "2 河北满谷建筑工程有限公司 新申请 3 级 3 级 3 级 1-3-00760-2026",
            ]
        )
        compacted = sources.compact_nea_license_text(hbj_raw)
        self.assertIn("邯郸市宏强风力发电有限公司", compacted)
        self.assertNotIn("河北满谷建筑工程有限公司", compacted)
        self.assertNotIn("天津市国为电力科技有限公司", compacted)

    def test_independent_distributed_pv_dataset_and_api(self) -> None:
        from app.stations import distributed_pv

        client = TestClient(app)
        resp = client.get("/api/distributed-pv/overview")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["isolated_from_centralized"])
        self.assertEqual(body["period"], "2026-09")
        self.assertEqual(body["summary"]["province_count"], 31)
        self.assertAlmostEqual(body["summary"]["total_distributed_gw"], 598.64, delta=0.1)
        self.assertAlmostEqual(body["summary"]["household_gw"], 245.26, delta=0.1)
        self.assertAlmostEqual(body["summary"]["commercial_gw"], 353.39, delta=0.1)
        # 严禁混入集中式 stations_master
        self.assertEqual(len(store.list_operating_master_stations()), 0)
        # 江苏居全国分布式第一
        self.assertEqual(body["provinces"][0]["province"], "江苏省")
        self.assertGreater(body["provinces"][0]["distributed_pv_gw"], 70.0)
        self.assertEqual(body["summary"]["county_count"], 2846)
        self.assertGreater(body["summary"]["pilot_county_count"], 550)

    def test_county_distributed_pv_ledger_reconciliation_and_csv_override(self) -> None:
        from app.stations import distributed_pv

        ov = distributed_pv.get_overview()
        counties = distributed_pv.build_county_ledger()
        self.assertEqual(len(counties), 2846)
        # 严格校验全国 31 省每一省的县级合计与国家能源局官方分省总量对齐（误差 <= 1 MW）
        by_prov: dict[str, float] = {}
        for c in counties:
            by_prov[c["province"]] = by_prov.get(c["province"], 0.0) + c["distributed_mw"]
        for p in ov["provinces"]:
            self.assertAlmostEqual(by_prov[p["province"]], p["distributed_pv_gw"] * 1000.0, delta=1.5)

        # 导入福建石狮市官方实测值与红区预警，校验该县锁定为实测且全省总量仍守恒
        csv_text = "省份,区县,已并网MW,预警等级,可开放MW\n福建省,石狮市,360.65,红区,0\n"
        imp = distributed_pv.import_county_overrides_csv(csv_text, period="2026-09", source_title="石狮发改局通告")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["written"], 1)

        client = TestClient(app)
        resp = client.get("/api/distributed-pv/counties?province=福建省")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["isolated_from_centralized"])
        self.assertEqual(body["summary"]["measured_county_count"], 1)
        shishi = next(c for c in body["counties"] if c["county"] == "石狮市")
        self.assertEqual(shishi["data_source"], "official_measured")
        self.assertAlmostEqual(shishi["distributed_mw"], 360.65, places=2)
        self.assertEqual(shishi["grid_warning"], "red")
        self.assertEqual(shishi["open_capacity_mw"], 0.0)
        # 福建全省总容量仍守恒在 18,525 MW（18.525 GW）
        self.assertAlmostEqual(body["summary"]["distributed_mw"], 18525.0, delta=2.0)

        # 删除覆盖后应恢复为省级口径降尺度
        self.assertTrue(store.delete_distributed_pv_county_override(shishi["adcode"]))
        after = distributed_pv.get_counties(province="福建省")
        self.assertEqual(after["summary"]["measured_county_count"], 0)

    def test_station_coordinate_and_county_center_fine_grid_outlook(self) -> None:
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from app import site_forecast
        from app.stations import distributed_pv

        now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
        times = [(now_cst + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(24)]

        # 构造同一省（山东省）东西两端 2 座集中式光伏站：鲁西(115.5°E)全晴 850 W/m²，胶东(122.0°E)全阴 0 W/m²
        fake_stations = [
            {
                "id": "test:sd-west",
                "name": "菏泽集中光伏",
                "province": "山东省",
                "type": "solar",
                "latitude": 35.25,
                "longitude": 115.50,
                "capacity_kw": 100000.0,
            },
            {
                "id": "test:sd-east",
                "name": "威海集中光伏",
                "province": "山东省",
                "type": "solar",
                "latitude": 37.50,
                "longitude": 122.00,
                "capacity_kw": 100000.0,
            },
        ]
        # 构造 2 个县级分布式单元（鲁西晴天县 + 胶东阴雨县）
        fake_counties = [
            {
                "adcode": "371702",
                "province": "山东省",
                "city": "菏泽市",
                "county": "牡丹区",
                "region": "华北",
                "latitude": 35.25,
                "longitude": 115.50,
                "distributed_kw": 500000.0,
                "distributed_mw": 500.0,
                "household_mw": 250.0,
                "commercial_mw": 250.0,
                "is_pilot": True,
                "data_source": "nea_provincial_downscaled",
                "grid_warning": "",
            },
            {
                "adcode": "371002",
                "province": "山东省",
                "city": "威海市",
                "county": "环翠区",
                "region": "华北",
                "latitude": 37.50,
                "longitude": 122.00,
                "distributed_kw": 500000.0,
                "distributed_mw": 500.0,
                "household_mw": 250.0,
                "commercial_mw": 250.0,
                "is_pilot": False,
                "data_source": "nea_provincial_downscaled",
                "grid_warning": "",
            },
        ]

        async def fake_batch(buckets, model, hours, semaphore=None):
            out = {}
            for b in buckets:
                key = b.get("key") or b["province"]
                # 东经 < 118° 晴天 850 W/m²，>= 118° 阴天 0 W/m²
                rad = 850.0 if float(b["longitude"]) < 118.0 else 0.0
                out[key] = {
                    "time": [f"{t}+08:00" for t in times[:hours]],
                    "wind_speed_10m": [0.0] * hours,
                    "cloud_cover": [0.0] * hours,
                    "shortwave_radiation": [rad] * hours,
                }
            return out

        with (
            patch.object(site_forecast, "_all_stations", return_value=fake_stations),
            patch.object(distributed_pv, "all_counties_for_forecast", return_value=fake_counties),
            patch.object(site_forecast, "_batch_model_weather", side_effect=fake_batch),
            patch.object(site_forecast, "_save_outlook_disk_cache"),
        ):
            res = asyncio.run(site_forecast._compute_power_outlook(24))

        # 集中式与分布式统一使用 physics.solar_cf_poa_vec（100m风电/POA光伏物理引擎）：仅鲁西亮、胶东为 0
        import numpy as np
        from app.grid.physics import solar_cf_poa_vec

        iso_24 = [f"{t}+08:00" for t in times[:24]]
        exp_cent_cfs = solar_cf_poa_vec(
            np.full(24, 850.0), iso_24, 35.25, 115.50,
            temperature_c=np.full(24, 15.0),
            wind_10m_ms=np.zeros(24),
            is_distributed=False,
            dc_ac_ratio=site_forecast._PHYS_CAL.solar_dc_ac_cent,
            system_pr=site_forecast._PHYS_CAL.solar_pr_cent,
        )
        exp_dpv_cfs = solar_cf_poa_vec(
            np.full(24, 850.0), iso_24, 35.25, 115.50,
            temperature_c=np.full(24, 15.0),
            wind_10m_ms=np.zeros(24),
            is_distributed=True,
            dc_ac_ratio=site_forecast._PHYS_CAL.solar_dc_ac_dpv,
            system_pr=site_forecast._PHYS_CAL.solar_pr_dpv,
        )
        self.assertGreater(float(np.max(exp_cent_cfs)), 0.5)
        self.assertAlmostEqual(res["totals"]["peak_kw"], 100000.0 * float(np.max(exp_cent_cfs)), delta=2.0)
        self.assertAlmostEqual(res["totals"]["current_kw"], 100000.0 * float(exp_cent_cfs[0]), delta=2.0)
        self.assertEqual(res["spatial_resolution"]["physics_engine"], site_forecast._PHYSICS_ENGINE_VERSION)
        self.assertEqual(res["spatial_resolution"]["centralized_mode"], "station_coordinate_native_grid")
        self.assertEqual(res["spatial_resolution"]["centralized_grid_cells"], 2)
        self.assertEqual(res["spatial_resolution"]["distributed_mode"], "county_center_native_grid")
        self.assertEqual(res["spatial_resolution"]["distributed_grid_cells"], 2)
        self.assertEqual(res["spatial_resolution"]["total_unique_grid_cells"], 2)

        # 分布式：仅牡丹区(500MW)按屋顶 POA 模型发电，环翠区为 0 MW
        self.assertAlmostEqual(res["distributed_pv"]["peak_kw"], 500000.0 * float(np.max(exp_dpv_cfs)), delta=5.0)
        self.assertAlmostEqual(res["distributed_pv"]["current_kw"], 500000.0 * float(exp_dpv_cfs[0]), delta=5.0)
        cfc = site_forecast.cached_county_forecasts(24)
        self.assertAlmostEqual(cfc["371702"]["peak_kw"], 500000.0 * float(np.max(exp_dpv_cfs)), delta=5.0)
        self.assertAlmostEqual(cfc["371002"]["peak_kw"], 0.0, delta=1.0)

    def test_batch_model_weather_chunked_concurrency(self) -> None:
        from datetime import datetime, timedelta, timezone
        from app import site_forecast

        now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
        raw_times = [(now_cst + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(48)]
        chunk_calls: list[int] = []

        class _FakeResp:
            status_code = 200

            def __init__(self, n: int):
                self._n = n

            def json(self):
                item = {
                    "hourly": {
                        "time": raw_times,
                        "wind_speed_10m": [5.0] * 48,
                        "cloud_cover": [10.0] * 48,
                        "shortwave_radiation": [400.0] * 48,
                    }
                }
                return [item for _ in range(self._n)] if self._n > 1 else item

        async def fake_get(url, params=None, **kwargs):
            n = len(str(params["latitude"]).split(","))
            chunk_calls.append(n)
            return _FakeResp(n)

        buckets = [
            {"key": f"cell-{i}", "province": "测试省", "latitude": 30.0 + i * 0.01, "longitude": 115.0}
            for i in range(25)
        ]
        fake_client = type("C", (), {"get": staticmethod(fake_get)})()
        with (
            patch.object(site_forecast, "_WEATHER_CHUNK_SIZE", 10),
            patch.object(site_forecast, "_http_client", return_value=fake_client),
        ):
            out = asyncio.run(site_forecast._batch_model_weather(buckets, "gfs", hours=24))
        self.assertEqual(len(out), 25)
        self.assertEqual(sorted(chunk_calls), [5, 10, 10])

    def test_cleaned_gem_catalog_invariants(self) -> None:
        import gzip
        import json
        from app import site_forecast
        from app.stations import dedup, geocode

        with gzip.open(site_forecast.CATALOG_PATH, "rt", encoding="utf-8") as f:
            rows = json.load(f)

        self.assertGreater(len(rows), 11000)
        self.assertLess(len(rows), 12000)
        by_id = {r["id"]: r for r in rows}

        # 确认历史混入的小容量与单位误标记录已彻底剥离
        self.assertNotIn("gem:L100001015672", by_id)  # 1MW 分布式
        self.assertNotIn("gem:L100001013756", by_id)  # 19.8kW 误标为 19.8MW
        self.assertNotIn("gem:L100001015270", by_id)  # 5.9kW 误标为 5.9MW

        # 确认历史跨省错位与缺省记录均已修正到正确县级坐标
        self.assertEqual(by_id["wri:WRI1071515"]["province"], "宁夏回族自治区")
        self.assertEqual(by_id["wri:WRI1071515"]["district"], "盐池县")
        self.assertEqual(by_id["gem:L100001001221"]["province"], "河南省")
        self.assertEqual(by_id["gem:L100000903455"]["province"], "云南省")
        self.assertGreater(float(by_id["gem:L100000903455"]["latitude"]), 25.0)  # 不再误落澳门 22.19°N

        # 逐条校验全量硬不变量：>=5MW、无屋顶分布式混入、100% 具省份与区县、无整数省质心、全在中国境内
        for r in rows:
            cap_kw = float(r.get("capacity_kw") or 0.0)
            self.assertGreaterEqual(cap_kw, dedup.MIN_CAPACITY_KW, f"Found <5MW station: {r['id']}")
            self.assertTrue((r.get("province") or "").strip(), f"Missing province: {r['id']}")
            self.assertTrue((r.get("district") or "").strip(), f"Missing district: {r['id']}")
            lat, lon = float(r["latitude"]), float(r["longitude"])
            self.assertTrue(geocode.is_in_china_bbox(lon, lat), f"Out of China: {r['id']}")
            self.assertFalse(
                abs(lat - round(lat)) < 1e-4 and abs(lon - round(lon)) < 1e-4,
                f"Integer province centroid remains: {r['id']} ({lat}, {lon})",
            )
            if r["type"] == "solar":
                bad_roof, _ = dedup.is_distributed_rooftop_pv(
                    f"{r.get('name_local') or ''} {r.get('name') or ''}" if cap_kw <= 6000.0 else str(r.get("name_local") or ""),
                    "solar",
                    cap_kw,
                )
                self.assertFalse(bad_roof, f"Rooftop distributed PV leaked into catalog: {r['id']}")

    def test_rooftop_distributed_pv_guard_and_purge(self) -> None:
        from app.stations import dedup, pipeline, store

        # 屋顶分布式光伏被明确拦截，大基地地面/渔光互补集中式电站正常放行
        bad1, _ = dedup.is_distributed_rooftop_pv("河北新河12.18MW屋顶分布式光伏发电项目", "solar", 12180.0)
        self.assertTrue(bad1)
        bad2, _ = dedup.is_distributed_rooftop_pv("Anhui Dongzhi 5.8MW Rooftop Solar", "solar", 5800.0)
        self.assertTrue(bad2)
        ok1, _ = dedup.is_distributed_rooftop_pv("河南省唐河县150MW渔光互补光伏发电项目", "solar", 150000.0)
        self.assertFalse(ok1)
        ok2, _ = dedup.is_distributed_rooftop_pv("山东某厂区屋顶周边10MW分散式风电项目", "wind", 10000.0)
        self.assertFalse(ok2)

        ok_q, reason = pipeline._evaluate_qualification(
            name="某物流园10MW屋顶分布式光伏项目",
            evidence="10MW屋顶光伏",
            dedup_action="new",
            dedup_reason="",
            project_status="operating",
            stype="solar",
            cap_kw=10000.0,
            lat=32.0,
            lon=118.8,
            province="江苏省",
            precision="baidu_poi",
        )
        self.assertFalse(ok_q)
        self.assertIn("分布式", reason)

        # purge_unqualified_master_stations 应自动清理已误入主库的屋顶分布式光伏，保留集中式光伏
        store.upsert_master_station(
            {
                "id": "news_grid:roof1",
                "name": "某工业园12MW屋顶分布式光伏项目",
                "type": "solar",
                "capacity_kw": 12000.0,
                "latitude": 31.2,
                "longitude": 120.6,
                "province": "江苏省",
                "source": "news_grid",
            }
        )
        store.upsert_master_station(
            {
                "id": "news_grid:util1",
                "name": "盐城大丰200MW渔光互补光伏电站",
                "type": "solar",
                "capacity_kw": 200000.0,
                "latitude": 33.2,
                "longitude": 120.5,
                "province": "江苏省",
                "source": "news_grid",
            }
        )
        purged = store.purge_unqualified_master_stations(5000.0)
        self.assertEqual(purged, ["news_grid:roof1"])
        rem_ids = {r["id"] for r in store.list_operating_master_stations()}
        self.assertNotIn("news_grid:roof1", rem_ids)
        self.assertIn("news_grid:util1", rem_ids)

    def test_unlock_upgraded_bureaus_once_idempotent(self) -> None:
        from app.stations import store

        # 写入华北局(0提取 + 有提取)、湖南办(0提取)、江苏办(0提取)四条记录
        store.record_document("nea_backfill", "https://hbj.nea.gov.cn/a1.html", "华北第1期", extracted_count=0, status="ok")
        store.record_document("nea_backfill", "https://hbj.nea.gov.cn/a2.html", "华北第2期", extracted_count=3, status="ok")
        store.record_document("nea_backfill", "https://hunb.nea.gov.cn/h1.html", "湖南第1期", extracted_count=0, status="ok")
        store.record_document("nea_backfill", "https://jsb.nea.gov.cn/j1.html", "江苏第1期", extracted_count=0, status="ok")

        unlocked1 = store.unlock_upgraded_bureaus_once()
        self.assertEqual(unlocked1, 2)
        self.assertFalse(store.is_document_processed("https://hbj.nea.gov.cn/a1.html"))
        self.assertFalse(store.is_document_processed("https://hunb.nea.gov.cn/h1.html"))
        # 已成功提取的华北局文档与其他局办文档必须保留，避免浪费 LLM 额度
        self.assertTrue(store.is_document_processed("https://hbj.nea.gov.cn/a2.html"))
        self.assertTrue(store.is_document_processed("https://jsb.nea.gov.cn/j1.html"))

        # 幂等性：再次写入 0-提取并重调迁移必须返回 0，绝不循环解锁
        store.record_document("nea_backfill", "https://hbj.nea.gov.cn/a1.html", "华北第1期", extracted_count=0, status="ok")
        self.assertEqual(store.unlock_upgraded_bureaus_once(), 0)
        self.assertTrue(store.is_document_processed("https://hbj.nea.gov.cn/a1.html"))

    def test_solarbe_pagination_and_shanxi_high_volume_discovery(self) -> None:
        from app.stations import sources

        # 1) 验证索比光伏项目 ?page=N 翻页 URL 生成与过滤
        fetched_news_urls: list[str] = []

        async def fake_fetch_news(url: str, timeout: float = 14.0):
            fetched_news_urls.append(url)
            if "news.solarbe.com/xiangmu" in url:
                return (
                    "索比项目",
                    "",
                    [
                        (f"{url}#ok", "华润镇江100MW渔光互补光伏发电项目全容量并网"),
                        (f"{url}#skip", "某园区10MW屋顶分布式光伏项目并网"),
                    ],
                )
            return ("", "", [])

        with (
            patch.object(sources, "NEWS_GRID_FEEDS", (("索比光伏项目", "https://news.solarbe.com/xiangmu/", True),)),
            patch.object(sources, "fetch_webpage_text", side_effect=fake_fetch_news),
        ):
            items = asyncio.run(sources.discover_grid_news_links(max_links=20, max_pages=3))

        self.assertEqual(
            fetched_news_urls,
            [
                "https://news.solarbe.com/xiangmu/",
                "https://news.solarbe.com/xiangmu/?page=2",
                "https://news.solarbe.com/xiangmu/?page=3",
            ],
        )
        self.assertEqual(len(items), 3)
        self.assertTrue(all("渔光互补" in x["title"] for x in items))

        # 2) 验证山西办连续 5 页全为供电类/承装类时不会提前截断，能挖出第 6 页发电类新申请
        fetched_nea_urls: list[str] = []

        async def fake_fetch_nea(url: str, timeout: float = 14.0):
            fetched_nea_urls.append(url)
            if "index_5.html" in url:
                return (
                    "山西办",
                    "",
                    [
                        ("https://sxb.nea.gov.cn/dtyw/tzgg/202612/t20261216_1.html", "朔州新能源有限公司《发电类电力业务许可证》新申请行政许可公示"),
                        ("https://sxb.nea.gov.cn/dtyw/tzgg/202612/t20261216_2.html", "某煤电厂《发电类电力业务许可证》机组延长服役行政许可公示"),
                        ("https://sxb.nea.gov.cn/dtyw/tzgg/202612/t20261216_3.html", "国网山西《输电类电力业务许可证》许可公示"),
                    ],
                )
            return (
                "山西办",
                "",
                [("https://sxb.nea.gov.cn/dtyw/tzgg/202612/t20261216_0.html", "国网万荣《供电类电力业务许可证》许可公示")],
            )

        with (
            patch.object(sources, "NEA_LICENSE_FEEDS", (("山西能源监管办", "https://sxb.nea.gov.cn/dtyw/tzgg/index.html"),)),
            patch.object(sources, "fetch_webpage_text", side_effect=fake_fetch_nea),
        ):
            lic_items = asyncio.run(sources.discover_nea_license_links(max_per_feed=20, max_pages=15))

        self.assertEqual(len(lic_items), 1)
        self.assertIn("朔州新能源", lic_items[0]["title"])
        self.assertGreaterEqual(len(fetched_nea_urls), 6)

    def test_50mw_distributed_gate_parent_child_and_self_healing_cleanup(self) -> None:
        from app.stations import dedup, pipeline, store

        # 1) 50 MW 大型工商业分布式拦截（对齐国能发新能规〔2025〕7 号），同时放行渔光互补/能源局发证项目/风电
        bad_45, _ = dedup.is_distributed_rooftop_pv(
            "中天钢铁常州智造科技产业园45.12MW分布式光伏项目",
            "solar",
            45120.0,
            title="常州市最大单体分布式光伏并网发电",
            source="news_grid",
        )
        self.assertTrue(bad_45)
        ok_fish, _ = dedup.is_distributed_rooftop_pv(
            "盐城30MW渔光互补光伏项目",
            "solar",
            30000.0,
            title="盐城分布式能源示范区30MW渔光互补并网",
            source="news_grid",
        )
        self.assertFalse(ok_fish)
        ok_nea, _ = dedup.is_distributed_rooftop_pv(
            "某公司30MW光伏发电项目",
            "solar",
            30000.0,
            title="某园区分布式配套30MW发电许可",
            source="nea_backfill",
        )
        self.assertFalse(ok_nea)

        # 2) 同文父子容量加和防重：1200 MW 汇总工程 == 500 MW + 700 MW 子风场，自动剔除父项目
        extracted = [
            {"name": "红格尔第二风电场", "type": "wind", "capacity_mw": 500.0, "province": "内蒙古自治区"},
            {"name": "大板梁第二风电场", "type": "wind", "capacity_mw": 700.0, "province": "内蒙古自治区"},
            {
                "name": "国家电投乌兰察布风电基地一期600万千瓦示范项目第二批120万千瓦本地消纳工程",
                "type": "wind",
                "capacity_mw": 1200.0,
                "province": "内蒙古自治区",
            },
        ]
        kept, dropped = dedup.filter_parent_child_duplicates(extracted)
        self.assertEqual([x["name"] for x in kept], ["红格尔第二风电场", "大板梁第二风电场"])
        self.assertEqual(len(dropped), 1)
        self.assertAlmostEqual(dropped[0]["capacity_mw"], 1200.0)

        # 3) 跨媒体引号代号防重：两座「阿电入乌」300 MW 风电相距 ~68 km 仍零 LLM 判重
        existing = [
            {
                "id": "gem:L100000922812",
                "name": "内蒙古200万千瓦“阿电入乌”区域互济新能源项目风电部分",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 39.417001,
                "longitude": 106.646122,
                "province": "内蒙古自治区",
                "source": "news_grid",
            }
        ]
        idx = pipeline._SpatialIndex(existing)
        outcome, info = asyncio.run(
            pipeline._process_candidate_record(
                {
                    "name": "“阿电入乌”区域互济新能源项目（30万千瓦风电）",
                    "type": "wind",
                    "capacity_kw": 300000.0,
                    "latitude": 39.545733,
                    "longitude": 105.86113,
                    "province": "内蒙古自治区",
                    "coord_precision": "baidu_county",
                    "project_status": "operating",
                    "source": "news_grid",
                },
                idx,
                allow_auto_merge=True,
                use_llm_disambig=False,
            )
        )
        self.assertEqual(outcome, "excluded")
        self.assertEqual(info["matched_id"], "gem:L100000922812")
        self.assertEqual(info["llm_calls"], 0)

        # 4) 生产库自愈清理：同时覆盖 45.12MW 分布式、乌兰察布父子重复、阿电入乌重复风电、唐县首批 16MW 校准
        store.upsert_master_station(
            {
                "id": "news_grid:roof45",
                "name": "中天钢铁常州智造科技产业园45.12MW分布式光伏项目",
                "type": "solar",
                "capacity_kw": 45120.0,
                "latitude": 31.706,
                "longitude": 120.075,
                "province": "江苏省",
                "source": "news_grid",
                "source_title": "常州市最大单体分布式光伏并网发电",
            }
        )
        for sid, nm, cap_kw, lat, lon in [
            ("news_grid:wlcb_c1", "红格尔第二风电场", 500000.0, 41.738, 111.985),
            ("news_grid:wlcb_c2", "大板梁第二风电场", 700000.0, 41.743, 112.869),
            ("news_grid:wlcb_p", "国家电投乌兰察布风电基地一期600万千瓦示范项目第二批120万千瓦本地消纳工程", 1200000.0, 41.531, 111.699),
        ]:
            store.upsert_master_station(
                {
                    "id": sid,
                    "name": nm,
                    "type": "wind",
                    "capacity_kw": cap_kw,
                    "latitude": lat,
                    "longitude": lon,
                    "province": "内蒙古自治区",
                    "source": "news_grid",
                    "source_url": "https://www.ne21.com/news/show-wlcb.html",
                    "source_title": "乌兰察布风电基地第二批首台风机并网",
                }
            )
        store.upsert_master_station(
            {
                "id": "gem:L100000922812",
                "name": "内蒙古200万千瓦“阿电入乌”区域互济新能源项目风电部分",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 39.417,
                "longitude": 106.646,
                "province": "内蒙古自治区",
                "source": "news_grid",
            }
        )
        store.upsert_master_station(
            {
                "id": "news_grid:adru_dup",
                "name": "“阿电入乌”区域互济新能源项目（30万千瓦风电）",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 39.546,
                "longitude": 105.861,
                "province": "内蒙古自治区",
                "source": "news_grid",
            }
        )
        store.upsert_master_station(
            {
                "id": "news_grid:tangxian",
                "name": "中国安能一局唐县200兆瓦光储示范项目",
                "type": "solar",
                "capacity_kw": 200000.0,
                "latitude": 38.932,
                "longitude": 114.841,
                "province": "河北省",
                "source": "news_grid",
                "source_title": "唐县光伏整片区域16兆瓦顺利并网带电",
            }
        )

        res1 = pipeline.repair_master_stations_quality()
        self.assertEqual(res1["purged"], 1)
        self.assertEqual(res1["parent_removed"], 1)
        self.assertEqual(res1["dup_removed"], 1)
        self.assertEqual(res1["cap_adjusted"], 1)

        live_map = {r["id"]: r for r in store.list_operating_master_stations()}
        self.assertNotIn("news_grid:roof45", live_map)
        self.assertNotIn("news_grid:wlcb_p", live_map)
        self.assertIn("news_grid:wlcb_c1", live_map)
        self.assertIn("news_grid:wlcb_c2", live_map)
        self.assertNotIn("news_grid:adru_dup", live_map)
        self.assertIn("gem:L100000922812", live_map)
        self.assertAlmostEqual(live_map["news_grid:tangxian"]["capacity_kw"], 16000.0)

        # 二次调用严格幂等
        res2 = store.cleanup_master_duplicates_once()
        self.assertEqual(res2, {"parent_removed": 0, "dup_removed": 0, "cap_adjusted": 0})

    def test_county_adcode_resolver_ethnic_aliases_and_disambiguation(self) -> None:
        from app.stations import distributed_pv

        # 1) 民族自治县简称与电网供电公司名自动对齐
        self.assertEqual(distributed_pv.resolve_county_adcode("青海省", "海东市", "互助县")["county"], "互助土族自治县")
        self.assertEqual(distributed_pv.resolve_county_adcode("青海省", "海北藏族自治州", "门源县")["county"], "门源回族自治县")
        self.assertEqual(distributed_pv.resolve_county_adcode("海南省", "", "白沙县")["county"], "白沙黎族自治县")
        self.assertEqual(distributed_pv.resolve_county_adcode("黑龙江省", "大庆市", "杜尔伯特县")["county"], "杜尔伯特蒙古族自治县")
        self.assertEqual(distributed_pv.resolve_county_adcode("甘肃省", "", "国网卓尼县供电公司")["county"], "卓尼县")
        self.assertEqual(distributed_pv.resolve_county_adcode("甘肃省", "", "平凉市崆峒区")["county"], "崆峒区")
        # 含民族单字的普通县绝不被误剥离
        self.assertEqual(distributed_pv.resolve_county_adcode("甘肃省", "天水市", "清水县")["county"], "清水县")
        self.assertEqual(distributed_pv.resolve_county_adcode("陕西省", "渭南市", "白水县")["county"], "白水县")

        # 2) 国家级新区/高新区别名映射
        self.assertEqual(distributed_pv.resolve_county_adcode("山东省", "青岛市", "西海岸新区")["adcode"], "370211")
        self.assertEqual(distributed_pv.resolve_county_adcode("江苏省", "苏州市", "苏州工业园区")["adcode"], "320506")
        self.assertEqual(distributed_pv.resolve_county_adcode("河北省", "", "雄安新区")["adcode"], "130629")

        # 3) 同省同名区必须按地市严格消歧，缺地市歧义时返回 None 绝不乱挂
        self.assertEqual(distributed_pv.resolve_county_adcode("河北省", "石家庄市", "桥西区")["adcode"], "130104")
        self.assertEqual(distributed_pv.resolve_county_adcode("河北省", "张家口市", "桥西区")["adcode"], "130703")
        self.assertIsNone(distributed_pv.resolve_county_adcode("河北省", "", "桥西区"))
        self.assertIsNone(distributed_pv.resolve_county_adcode("青海省", "", "全省合计"))

    def test_distributed_county_nullable_migration_freshness_and_calibration(self) -> None:
        import sqlite3
        from app.stations import distributed_pv, store

        # 1) 模拟旧生产库 distributed_mw NOT NULL 结构并预置 1 条实测记录，验证 initialize() 无损放宽为可空
        store._initialized_paths.clear()
        with sqlite3.connect(store.db_path()) as raw_conn:
            raw_conn.execute("DROP TABLE IF EXISTS distributed_pv_county_overrides")
            raw_conn.execute(
                """
                CREATE TABLE distributed_pv_county_overrides (
                    adcode TEXT PRIMARY KEY,
                    province TEXT NOT NULL,
                    city TEXT NOT NULL DEFAULT '',
                    county TEXT NOT NULL,
                    distributed_mw REAL NOT NULL,
                    household_mw REAL,
                    commercial_mw REAL,
                    grid_warning TEXT NOT NULL DEFAULT '',
                    open_capacity_mw REAL,
                    period TEXT NOT NULL DEFAULT '',
                    source_title TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            raw_conn.execute(
                """
                INSERT INTO distributed_pv_county_overrides
                VALUES ('630102', '青海省', '西宁市', '城东区', 120.5, NULL, NULL, 'yellow', 25.0, '2026-Q3', '旧实测', 'https://example.com/q3', '2026-10-01T00:00:00Z')
                """
            )
            raw_conn.commit()
        store.initialize()
        with store.db() as c:
            cols = {r["name"]: r for r in c.execute("PRAGMA table_info(distributed_pv_county_overrides)").fetchall()}
            self.assertEqual(int(cols["distributed_mw"]["notnull"]), 0)

        # 2) 新期 2026-Q4 B 类（无已并网容量、仅有预警+可开放容量）写入：保留既有实测 120.5 MW，同时更新预警与可开放容量
        w1 = store.upsert_distributed_pv_county_overrides(
            [
                {
                    "adcode": "630102",
                    "province": "青海省",
                    "city": "西宁市",
                    "county": "城东区",
                    "distributed_mw": None,
                    "grid_warning": "red",
                    "open_capacity_mw": 0.0,
                },
                {
                    "adcode": "630103",
                    "province": "青海省",
                    "city": "西宁市",
                    "county": "城中区",
                    "distributed_mw": None,
                    "grid_warning": "red",
                    "open_capacity_mw": 1.5,
                },
                {
                    "adcode": "630104",
                    "province": "青海省",
                    "city": "西宁市",
                    "county": "城西区",
                    "distributed_mw": None,
                    "grid_warning": "green",
                    "open_capacity_mw": 80.0,
                },
            ],
            period="2026-Q4",
            source_title="青海2026年Q4分布式光伏可开放容量",
            source_url="https://www.ne21.com/news/show-235111.html",
        )
        self.assertEqual(w1, 3)

        # 3) 防倒退：旧期 2025-Q3 公告绝不覆盖新期 2026-Q4
        w_old = store.upsert_distributed_pv_county_overrides(
            [
                {
                    "adcode": "630103",
                    "province": "青海省",
                    "city": "西宁市",
                    "county": "城中区",
                    "distributed_mw": None,
                    "grid_warning": "green",
                    "open_capacity_mw": 999.0,
                }
            ],
            period="2025-Q3",
            source_title="过时历史公告",
            source_url="https://www.ne21.com/news/show-205001.html",
        )
        self.assertEqual(w_old, 0)

        # 4) 验证校准输出、省总量严格守恒与红区/绿区校准权重差异
        qh = distributed_pv.get_counties(province="青海省")
        by_code = {c["adcode"]: c for c in qh["counties"]}
        self.assertEqual(by_code["630102"]["data_source"], "official_measured")
        self.assertAlmostEqual(by_code["630102"]["distributed_mw"], 120.5, places=1)
        self.assertEqual(by_code["630102"]["grid_warning"], "red")
        self.assertEqual(by_code["630102"]["open_capacity_mw"], 0.0)

        self.assertEqual(by_code["630103"]["data_source"], "grid_warning_calibrated")
        self.assertEqual(by_code["630103"]["grid_warning"], "red")
        self.assertEqual(by_code["630103"]["open_capacity_mw"], 1.5)
        self.assertEqual(by_code["630103"]["period"], "2026-Q4")
        self.assertEqual(by_code["630103"]["source_url"], "https://www.ne21.com/news/show-235111.html")

        self.assertEqual(qh["summary"]["measured_county_count"], 1)
        self.assertEqual(qh["summary"]["calibrated_county_count"], 2)
        self.assertEqual(qh["summary"]["warning_county_count"], 3)
        # 青海省总分布式装机严格守恒在 507 MW（50.7 万千瓦）
        self.assertAlmostEqual(qh["summary"]["distributed_mw"], 507.0, delta=2.0)

    def test_automated_distributed_county_discovery_images_and_pipeline(self) -> None:
        from app.stations import llm_client, pipeline, sources, store

        # 1) 验证 ne21 正文容器裁剪与懒加载 original= 属性提取，绝不混入侧边栏广告图
        sample_html = """
        <html><head><title>青海公布2026年四季度分布式光伏可开放容量</title></head>
        <body>
          <div class="sidebar"><img src="https://aimg.ne21.com/202611/03/sidebar_ad.jpg" /></div>
          <div id="article">
            <p>青海省2026年第四季度分布式光伏电网承载能力评估等级及可开放容量明细表</p>
            <img src="https://www.ne21.com/static/image/lazy.gif" original="https://aimg.ne21.com/202612/01/table1.png" />
            <img data-original="https://www.ne21.com/file/upload/202612/01/table2.jpg" src="lazy.gif" />
            <img src="https://www.ne21.com/images/qrcode.png" />
          </div>
          <p>标签：分布式光伏</p>
          <div class="related"><img original="https://aimg.ne21.com/202612/01/footer_ad.png" /></div>
        </body></html>
        """
        body_html = sources._extract_article_body_html(sample_html)
        self.assertNotIn("sidebar_ad.jpg", body_html)
        self.assertNotIn("footer_ad.png", body_html)
        self.assertFalse(body_html.lstrip().startswith('id="article"'))
        img_urls = sources._extract_article_image_urls(body_html, "https://www.ne21.com/news/show-235111.html")
        self.assertEqual(
            img_urls,
            [
                "https://aimg.ne21.com/202612/01/table1.png",
                "https://www.ne21.com/file/upload/202612/01/table2.jpg",
            ],
        )

        # 2) 验证长表多图（6 张）按每批 2 张自动分片调用大模型并合并，防 100+ 县稠密表截断
        fake_imgs = [f"data:image/jpeg;base64,img{i}" for i in range(6)]
        batch_sizes: list[int] = []

        async def fake_chat_json(sys_p, user_p, **kwargs):
            n_imgs = sum(1 for part in user_p if isinstance(part, dict) and part.get("type") == "image_url")
            batch_sizes.append(n_imgs)
            if len(batch_sizes) == 1:
                return (
                    {
                        "period": "2026-Q4",
                        "province": "青海省",
                        "counties": [{"city": "海东市", "county": "互助县", "installed_mw": None, "open_capacity_mw": 15.2, "grid_warning": "yellow"}],
                    },
                    {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                )
            if len(batch_sizes) == 2:
                return (
                    {
                        "period": "2026-Q4",
                        "province": "青海省",
                        "counties": [{"city": "海北州", "county": "门源县", "installed_mw": None, "open_capacity_mw": 8.6, "grid_warning": "yellow"}],
                    },
                    {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                )
            return (
                {"period": "2026-Q4", "province": "青海省", "counties": []},
                {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            )

        with patch.object(llm_client, "chat_json", side_effect=fake_chat_json):
            merged, calls = asyncio.run(
                llm_client.extract_county_distributed_pv(
                    "45个县市全部黄区！青海公布2026年四季度分布式光伏可开放容量",
                    text="青海省发改委公示",
                    image_data_urls=fake_imgs,
                    published_at="2026-12-01",
                )
            )
        self.assertEqual(batch_sizes, [2, 2, 2])
        self.assertEqual(calls, 3)
        self.assertEqual(merged["period"], "2026-Q4")
        self.assertEqual(len(merged["counties"]), 2)

        # 3) 验证全自动流水线 sync_distributed_counties 端到端落库 + 二次运行 L1 零消耗跳过
        fake_links = [
            {
                "media": "世纪新能源网",
                "url": "https://www.ne21.com/news/show-235111.html",
                "title": "45个县市全部黄区！青海公布2026年四季度分布式光伏可开放容量",
            }
        ]
        fake_doc = {
            "title": "青海公布2026年四季度分布式光伏可开放容量",
            "text": "青海省2026年第四季度分布式光伏电网承载能力评估等级及可开放容量公示",
            "published_at": "2026-12-01",
            "image_data_urls": ["data:image/jpeg;base64,fake"],
            "image_urls": ["https://aimg.ne21.com/202612/01/table1.png"],
            "used_attachments": [],
            "content_hash": "abc1234567890abcdef1234567890abc",
        }
        fake_extracted = (
            {
                "period": "2026-Q4",
                "province": "青海省",
                "counties": [
                    {"province": "青海省", "city": "海东市", "county": "互助县", "installed_mw": None, "household_mw": None, "commercial_mw": None, "open_capacity_mw": 15.2, "grid_warning": "yellow"},
                    {"province": "青海省", "city": "西宁市", "county": "城东区", "installed_mw": None, "household_mw": None, "commercial_mw": None, "open_capacity_mw": 0.0, "grid_warning": "red"},
                ],
            },
            1,
        )
        with (
            patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-flash", "daily_calls_limit": 1000, "daily_tokens_limit": 1000000}),
            patch.object(sources, "discover_distributed_county_links", new=AsyncMock(return_value=fake_links)),
            patch.object(sources, "fetch_article_body_and_images", new=AsyncMock(return_value=fake_doc)),
            patch.object(llm_client, "extract_county_distributed_pv", new=AsyncMock(return_value=fake_extracted)) as mock_extract,
        ):
            r1 = asyncio.run(pipeline.sync_distributed_counties(trigger_mode="manual", max_docs=10))
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["updated"], 2)
            self.assertEqual(mock_extract.await_count, 1)

            # 第二次全自动运行：L1 跳过已读公示，0 次大模型消耗
            r2 = asyncio.run(pipeline.sync_distributed_counties(trigger_mode="scheduled", max_docs=10))
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["docs_scanned"], 0)
            self.assertEqual(mock_extract.await_count, 1)

        # 验证 /api/distributed-pv/counties 与 sync-overview 实时反映全自动落位结果
        client = TestClient(app)
        qh_resp = client.get("/api/distributed-pv/counties?province=青海省")
        self.assertEqual(qh_resp.status_code, 200)
        qh_body = qh_resp.json()
        self.assertEqual(qh_body["summary"]["calibrated_county_count"], 2)
        huzhu = next(c for c in qh_body["counties"] if c["county"] == "互助土族自治县")
        self.assertEqual(huzhu["data_source"], "grid_warning_calibrated")
        self.assertEqual(huzhu["grid_warning"], "yellow")
        self.assertAlmostEqual(huzhu["open_capacity_mw"], 15.2, places=1)
        self.assertEqual(huzhu["source_url"], "https://www.ne21.com/news/show-235111.html")

        app.dependency_overrides[vpp_auth.require_admin] = lambda: {"id": 1, "role": "admin"}
        try:
            ov_resp = client.get("/api/admin/stations/sync-overview")
            self.assertEqual(ov_resp.status_code, 200)
            self.assertEqual(ov_resp.json()["distributed_pv"]["calibrated_county_count"], 2)
        finally:
            app.dependency_overrides.pop(vpp_auth.require_admin, None)

        # 4) 验证 v3 增量补跑幂等引导：加载有名分布式种子、零 LLM 回捞并保留 L1 缓存，且严格只执行一次
        with (
            patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-flash", "daily_calls_limit": 1000, "daily_tokens_limit": 1000000}),
            patch.object(pipeline, "run_sync", new=AsyncMock(return_value={"ok": True, "updated": 120})) as mock_run,
        ):
            boot1 = asyncio.run(pipeline.bootstrap_distributed_counties_once("test_boot_key_v3"))
            self.assertTrue(boot1["ran"])
            self.assertEqual(mock_run.await_count, 1)
            self.assertTrue(store.is_document_processed("https://www.ne21.com/news/show-235111.html"))

            boot2 = asyncio.run(pipeline.bootstrap_distributed_counties_once("test_boot_key_v3"))
            self.assertFalse(boot2["ran"])
            self.assertEqual(boot2["reason"], "already_bootstrapped")
            self.assertEqual(mock_run.await_count, 1)

    def test_tavily_key_pool_rotation_failover_and_zero_secret_leak(self) -> None:
        from app.stations import tavily_pool

        fake_keys = "tvly-fake-alpha-001,tvly-fake-beta-002,tvly-fake-gamma-003"
        seen_keys: list[str] = []

        async def fake_post(self_client, url, json=None, headers=None):
            used = (json or {}).get("api_key", "")
            seen_keys.append(used)
            if used == "tvly-fake-alpha-001":
                return httpx.Response(432, json={"detail": "Plan usage limit exceeded"})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://www.sd.gov.cn/art/2026/10/demo.html",
                            "title": "山东省某县2026年Q4分布式光伏可开放容量公示",
                            "content": "某县2026年第四季度分布式光伏可开放容量为 128.5 MW，评估等级为绿区。",
                            "published_date": "2026-10-20",
                        }
                    ]
                },
            )

        with (
            patch.dict(os.environ, {"TAVILY_API_KEYS": fake_keys}, clear=False),
            patch.object(httpx.AsyncClient, "post", new=fake_post),
        ):
            tavily_pool._rr_cursor = 0
            results = asyncio.run(tavily_pool.search_tavily("山东 分布式光伏 可开放容量 2026", include_domains=["gov.cn"]))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["url"], "https://www.sd.gov.cn/art/2026/10/demo.html")
            # 第 1 个 Key 命中 432 自动熔断，立即无缝切到第 2 个 Key 成功返回
            self.assertEqual(seen_keys, ["tvly-fake-alpha-001", "tvly-fake-beta-002"])

            # 状态接口绝不暴露任何明文 Key，仅返回健康计数
            st = tavily_pool.get_tavily_pool_status()
            self.assertTrue(st["configured"])
            self.assertEqual(st["total_keys"], 3)
            self.assertEqual(st["healthy_keys"], 2)
            self.assertEqual(st["exhausted_keys"], 1)
            self.assertEqual(st["calls_today"], 1)
            self.assertNotIn("tvly-fake", str(st))

            # 下一次查询自动绕过已冷却的 alpha，直接轮询到 gamma
            results2 = asyncio.run(tavily_pool.search_tavily("河南 分布式光伏 可开放容量 2026", include_domains=["gov.cn"]))
            self.assertEqual(len(results2), 1)
            self.assertEqual(seen_keys[-1], "tvly-fake-gamma-003")

    def test_named_distributed_pv_projects_seed_autoroute_floor_and_api(self) -> None:
        from app.main import app
        from app.stations import distributed_pv

        # 1) 历史种子库应加载 6,000+ 座精确坐标项目，且绝不写入集中式 stations_master
        distributed_pv.ensure_seeded()
        seeded = distributed_pv.ensure_projects_seeded()
        self.assertGreater(seeded, 5000)
        self.assertEqual(store.master_summary()["master_total"], 0)

        # 2) 新闻同步遇到有名有坐标工商业屋顶光伏（≤50 MW）时，不再丢弃，而是自动分流进独立 distributed_pv_projects
        idx = pipeline._SpatialIndex([])
        status, rec = asyncio.run(
            pipeline._process_candidate_record(
                {
                    "name": "中天钢铁常州智造科技产业园45.12MW屋顶分布式光伏项目",
                    "type": "solar",
                    "capacity_mw": 45.12,
                    "province": "江苏省",
                    "city": "常州市",
                    "district": "武进区",
                    "latitude": 31.7186,
                    "longitude": 119.9542,
                    "coord_precision": "baidu_poi",
                    "project_status": "operating",
                    "source": "news_grid",
                    "source_url": "https://news.solarbe.com/202612/25/test-dpv.html",
                    "source_title": "45.12MW屋顶分布式光伏项目成功并网",
                },
                idx,
                allow_auto_merge=True,
                use_llm_disambig=False,
            )
        )
        # 绝不进入集中式主库
        self.assertEqual(status, "excluded")
        self.assertEqual(store.master_summary()["master_total"], 0)
        self.assertIn("独立分布式光伏项目台账", rec["reason"])

        # 但已成功落入独立分布式项目台账并绑定武进区 320412
        client = TestClient(app)
        p_resp = client.get("/api/distributed-pv/projects?adcode=320412&q=中天钢铁")
        self.assertEqual(p_resp.status_code, 200)
        p_body = p_resp.json()
        self.assertTrue(p_body["isolated_from_centralized"])
        self.assertEqual(p_body["count"], 1)
        self.assertAlmostEqual(p_body["items"][0]["capacity_mw"], 45.12, places=2)
        self.assertEqual(p_body["items"][0]["county"], "武进区")

        # 3) 县级台账中武进区工商业装机 >= 县内已观测有名项目之和，且 exact_coord_mw + residual_mw == distributed_mw
        c_resp = client.get("/api/distributed-pv/counties?province=江苏省&q=武进")
        self.assertEqual(c_resp.status_code, 200)
        wujin = next(c for c in c_resp.json()["counties"] if c["adcode"] == "320412")
        self.assertGreaterEqual(wujin["named_project_count"], 1)
        self.assertGreaterEqual(wujin["commercial_mw"], wujin["named_project_mw"] - 0.1)
        self.assertAlmostEqual(
            wujin["exact_coord_mw"] + wujin["residual_mw"],
            wujin["distributed_mw"],
            places=1,
        )

    def test_vintage_scaling_rooftop_prior_and_solarbe_fallback_extraction(self) -> None:
        from app.stations import distributed_pv

        # 1) 验证 351 城卫星屋顶面积先验加载正常
        priors = distributed_pv.load_rooftop_priors()
        self.assertGreater(len(priors), 300)
        self.assertIn("浙江省|杭州市", priors)

        # 2) 验证海南 24/24 全县均为 2025-Q1 旧期实测（2786 MW）vs 能源局 2026-09（3820 MW）时，等比放缩对齐省总并保持县间真实占比
        distributed_pv.ensure_seeded()
        hainan_counties = [c for c in distributed_pv.load_county_catalog() if c["province"] == "海南省"]
        self.assertGreaterEqual(len(hainan_counties), 18)
        old_overrides = [
            {
                "adcode": c["adcode"],
                "province": c["province"],
                "city": c["city"],
                "county": c["county"],
                "distributed_mw": 200.0 if i == 0 else 100.0,
            }
            for i, c in enumerate(hainan_counties)
        ]
        store.upsert_distributed_pv_county_overrides(
            old_overrides,
            period="2025-Q1",
            source_title="海南2025Q1旧期实测",
        )
        hn_rows = distributed_pv.build_county_ledger("海南省")
        hn_sum = sum(r["distributed_mw"] for r in hn_rows)
        # 应自动等比放缩至 2026-09 海南省总量 3820 MW（误差 < 1 MW）
        self.assertAlmostEqual(hn_sum, 3820.0, delta=1.0)
        # 第一县（200 MW）仍严格是其余县（100 MW）的 2.0 倍
        by_code = {r["adcode"]: r for r in hn_rows}
        ratio = by_code[hainan_counties[0]["adcode"]]["distributed_mw"] / by_code[hainan_counties[1]["adcode"]]["distributed_mw"]
        self.assertAlmostEqual(ratio, 2.0, places=2)
        self.assertIn("2025-Q1→2026-09", by_code[hainan_counties[0]["adcode"]]["period"])

        # 3) 验证索比光伏网 `<article>` 精确去广告提图，以及 .gov.cn 直连失败时自动回退 Tavily 摘要兜底
        solarbe_html = (
            '<div class="detail-left"><a class="detail-top-ad"><img src="https://public1.solarbe.com/solarbe_news/public/images/detail-top-ad.jpg"></a>'
            '<article><div><p>河北省公布2026年第四季度可开放容量</p>'
            '<img src="https://public.solarbe.com/webupload/image/News/20261026/hebei_q4.png">'
            '</div></article>'
            '<div class="recommend-content"><img src="https://public.solarbe.com/webupload/image/News/ad_rec.png"></div></div>'
        )
        body = sources._extract_article_body_html(solarbe_html)
        imgs = sources._extract_article_image_urls(body, "https://news.solarbe.com/202610/26/50030882.html")
        self.assertEqual(imgs, ["https://public.solarbe.com/webupload/image/News/20261026/hebei_q4.png"])

        fake_tavily_link = [
            {
                "media": "政府官网(山东)",
                "url": "https://liangshan.gov.cn/art/2026/1/6/test.html",
                "title": "梁山县2026年1月份分布式光伏可开放容量公告",
                "province_hint": "山东省",
                "fallback_text": "关于梁山县2026年1月份分布式光伏可开放容量信息公开发布的公告：经测算，梁山县2026年1月分布式光伏可开放容量为 0 MW，电网承载力等级为红区受限，请各开发企业合理安排建设时序。" * 2,
                "published_at": "2026-01-06",
            }
        ]
        fake_extracted = (
            {
                "period": "2026-01",
                "province": "",
                "counties": [{"province": "", "city": "济宁市", "county": "梁山县", "installed_mw": None, "open_capacity_mw": 0.0, "grid_warning": "red"}],
            },
            1,
        )
        with (
            patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-flash", "daily_calls_limit": 1000, "daily_tokens_limit": 1000000}),
            patch.object(sources, "discover_distributed_county_links", new=AsyncMock(return_value=fake_tavily_link)),
            patch.object(sources, "fetch_article_body_and_images", new=AsyncMock(side_effect=httpx.ConnectTimeout("timeout"))),
            patch.object(llm_client, "extract_county_distributed_pv", new=AsyncMock(return_value=fake_extracted)),
        ):
            r_fb = asyncio.run(pipeline.sync_distributed_counties(trigger_mode="manual", max_docs=5))
            self.assertTrue(r_fb["ok"])
            self.assertEqual(r_fb["updated"], 1)
            self.assertIn("Tavily 摘要兜底 1 篇", r_fb["message"])
            sd_ovs = {o["adcode"]: o for o in store.list_distributed_pv_county_overrides("山东省")}
            self.assertIn("370832", sd_ovs)
            self.assertEqual(sd_ovs["370832"]["grid_warning"], "red")

    def test_admin_catalog_and_distributed_search_apis(self) -> None:
        from app.main import app
        from app.stations import distributed_pv
        from app.vpp import auth as vpp_auth

        distributed_pv.ensure_seeded()
        distributed_pv.ensure_projects_seeded()
        store.upsert_master_station(
            {
                "id": "news_grid:admin-search-test",
                "name": "测试华能海风示范风电场",
                "short_name": "测试华能海风示范风电场",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 33.4,
                "longitude": 120.5,
                "province": "江苏省",
                "city": "盐城市",
                "district": "大丰区",
                "owner_name": "华能新能源",
                "status": "operating",
                "source": "news_grid",
                "source_url": "https://example.com/wind-demo",
                "source_title": "江苏300MW海风并网",
                "coord_precision": "baidu_poi",
                "confidence": 0.92,
            }
        )
        site_forecast.reload_station_catalog()

        client = TestClient(app)
        # 未登录管理员应返回 401
        self.assertEqual(client.get("/api/admin/stations/catalog").status_code, 401)

        app.dependency_overrides[vpp_auth.require_admin] = lambda: {"id": 1, "role": "admin"}
        try:
            # 1) 集中式风光检索（关键词 + 类型 + 仅增量来源）
            r_cat = client.get("/api/admin/stations/catalog?q=华能海风&type=wind&source=synced")
            self.assertEqual(r_cat.status_code, 200)
            cat_body = r_cat.json()
            self.assertEqual(cat_body["total"], 1)
            self.assertEqual(cat_body["items"][0]["id"], "news_grid:admin-search-test")
            self.assertAlmostEqual(cat_body["items"][0]["capacity_mw"], 300.0, places=1)
            self.assertEqual(cat_body["summary"]["synced_count"], 1)

            # 2) 分布式有名场站分页与省份筛选
            r_proj = client.get("/api/admin/stations/distributed-projects?province=浙江省&page=1&page_size=10")
            self.assertEqual(r_proj.status_code, 200)
            proj_body = r_proj.json()
            self.assertGreater(proj_body["total"], 1000)
            self.assertEqual(len(proj_body["items"]), 10)
            self.assertGreater(proj_body["summary"]["total_mw"], 1000.0)
            self.assertTrue(all(it["province"] == "浙江省" for it in proj_body["items"]))

            # 3) 分布式县域分配多维筛选与排序
            r_ct = client.get("/api/admin/stations/distributed-counties?province=浙江省&has_named=true&sort=named_desc&page=1&page_size=10")
            self.assertEqual(r_ct.status_code, 200)
            ct_body = r_ct.json()
            self.assertGreater(ct_body["total"], 30)
            self.assertEqual(len(ct_body["items"]), 10)
            self.assertTrue(all(it["named_project_count"] > 0 for it in ct_body["items"]))
            self.assertGreaterEqual(ct_body["items"][0]["named_project_mw"], ct_body["items"][1]["named_project_mw"])
        finally:
            app.dependency_overrides.pop(vpp_auth.require_admin, None)

    def test_county_vision_unit_lock_kw_guard_and_repair(self) -> None:
        from app.stations import distributed_pv

        # 1) 多页分批识图：第 1 批识别到「单位：兆瓦」后，第 2 批 prompt 必须注入硬性单位锁定与首页参考锚点
        seen_prompts: list[str] = []
        fake_imgs = [
            "data:image/png;base64,iVBORw0KGgo=",
            "data:image/png;base64,iVBORw0KGgo=",
            "data:image/png;base64,iVBORw0KGgo=",
        ]

        async def fake_chat_json(system, user_content, **kwargs):
            text_part = user_content[0]["text"] if isinstance(user_content, list) else str(user_content)
            seen_prompts.append(text_part)
            if len(seen_prompts) == 1:
                return (
                    {
                        "period": "2026-Q4",
                        "province": "广东省",
                        "table_unit": "兆瓦",
                        "counties": [
                            {"city": "广州市", "county": "越秀区", "installed_mw": 2.0, "open_capacity_mw": 0.2, "grid_warning": "yellow"},
                            {"city": "佛山市", "county": "南海区", "installed_mw": 2126.0, "open_capacity_mw": 865.0, "grid_warning": "green"},
                        ],
                    },
                    {},
                )
            return (
                {
                    "period": "2026-Q4",
                    "province": "广东省",
                    "table_unit": "",
                    "counties": [
                        {"city": "揭阳市", "county": "普宁市", "installed_mw": 554.0, "open_capacity_mw": 120.0, "grid_warning": "green"},
                    ],
                },
                {},
            )

        with patch.object(llm_client, "chat_json", new=fake_chat_json):
            parsed, calls = asyncio.run(
                llm_client.extract_county_distributed_pv(
                    "广东省2026年第四季度分布式光伏可开放容量",
                    image_data_urls=fake_imgs,
                    published_at="2026-10-19",
                )
            )
        self.assertEqual(calls, 2)
        self.assertEqual(parsed["table_unit"], "MW")
        self.assertEqual(len(parsed["counties"]), 3)
        self.assertNotIn("硬性单位锁定", seen_prompts[0])
        self.assertIn("硬性单位锁定", seen_prompts[1])
        self.assertIn("MW（兆瓦）", seen_prompts[1])
        self.assertIn("南海区", seen_prompts[1])

        # 2) kW 表头漏除 1000 确定性兜底 + 单县超量纲熔断
        kw_merged = llm_client._merge_county_extraction_chunks(
            [
                {
                    "period": "2026-Q1",
                    "province": "内蒙古自治区",
                    "table_unit": "kW",
                    "counties": [
                        {"city": "阿拉善盟", "county": "额济纳旗", "installed_mw": 35.2, "open_capacity_mw": 12714.8, "grid_warning": "green"},
                    ],
                }
            ],
            "阿拉善供电公司一季度分布式光伏可开放容量",
            "2026-04-13",
        )
        self.assertEqual(len(kw_merged["counties"]), 1)
        self.assertAlmostEqual(kw_merged["counties"][0]["open_capacity_mw"], 12.715, places=3)
        self.assertAlmostEqual(kw_merged["counties"][0]["installed_mw"], 0.035, places=3)

        # 已正确换算的 kW 表不重复除以 1000
        kw_ok = llm_client._merge_county_extraction_chunks(
            [
                {
                    "period": "2026-Q1",
                    "province": "内蒙古自治区",
                    "table_unit": "kW",
                    "counties": [
                        {"city": "阿拉善盟", "county": "额济纳旗", "installed_mw": 0.035, "open_capacity_mw": 12.715, "grid_warning": "green"},
                    ],
                }
            ],
            "阿拉善",
            "2026-04-13",
        )
        self.assertAlmostEqual(kw_ok["counties"][0]["open_capacity_mw"], 12.715, places=3)

        # 超量纲单县 installed_mw (> 8000 MW) 自动拦截（放行东莞等直筒子地级市 5.96 GW 实测值）
        capped = llm_client._merge_county_extraction_chunks(
            [
                {
                    "period": "2026-Q4",
                    "province": "广东省",
                    "table_unit": "MW",
                    "counties": [
                        {"city": "揭阳市", "county": "普宁市", "installed_mw": 9540.0, "open_capacity_mw": 120.0, "grid_warning": "green"},
                    ],
                }
            ],
            "广东",
            "2026-10-19",
        )
        self.assertIsNone(capped["counties"][0]["installed_mw"])
        self.assertAlmostEqual(capped["counties"][0]["open_capacity_mw"], 120.0, places=1)

        # 3) 启动一次性定向单位自愈 repair_distributed_county_units_once：原位替换 5540 -> 554 且二次幂等跳过
        distributed_pv.ensure_seeded()
        gd_url = "https://news.solarbe.com/202610/19/50030541.html"
        store.upsert_distributed_pv_county_overrides(
            [
                {
                    "adcode": "445281",
                    "province": "广东省",
                    "city": "揭阳市",
                    "county": "普宁市",
                    "distributed_mw": 5540.0,
                    "open_capacity_mw": 1200.0,
                    "grid_warning": "green",
                }
            ],
            period="2026-Q4",
            source_title="广东省2026年Q4",
            source_url=gd_url,
        )
        fake_doc = {
            "title": "广东省2026年第四季度分布式光伏可开放容量",
            "text": "广东省能源局公布2026年第四季度数据",
            "image_data_urls": fake_imgs,
            "published_at": "2026-10-19",
        }
        with patch.object(llm_client, "get_llm_config", return_value={"configured": True}), patch.object(
            sources, "fetch_article_body_and_images", new=AsyncMock(return_value=fake_doc)
        ), patch.object(llm_client, "chat_json", new=fake_chat_json):
            rep1 = asyncio.run(pipeline.repair_distributed_county_units_once(migration_key="test_dpv_fix_v4"))
            rep2 = asyncio.run(pipeline.repair_distributed_county_units_once(migration_key="test_dpv_fix_v4"))

        self.assertTrue(rep1["ran"])
        self.assertEqual(rep1["repaired_urls"], 1)
        self.assertEqual(rep1["failed_urls"], 0)
        self.assertFalse(rep2["ran"])
        self.assertEqual(rep2["reason"], "already_repaired")

        ovs = {r["adcode"]: r for r in store.list_distributed_pv_county_overrides("广东省")}
        self.assertAlmostEqual(ovs["445281"]["distributed_mw"], 554.0, places=1)
        self.assertAlmostEqual(ovs["445281"]["open_capacity_mw"], 120.0, places=1)

    def _build_jdlk_docx_bytes(self, tables_rows: list[list[list[str]]]) -> bytes:
        ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        tbl_xmls = []
        for rows in tables_rows:
            tr_xmls = []
            for r in rows:
                tc_xmls = "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r)
                tr_xmls.append(f"<w:tr>{tc_xmls}</w:tr>")
            tbl_xmls.append(f"<w:tbl>{''.join(tr_xmls)}</w:tbl>")
        doc_xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>{"".join(tbl_xmls)}</w:body></w:document>'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        return buf.getvalue()

    def test_parse_nea_jdlk_docx_and_legacy_doc_prefix_isolation(self) -> None:
        docx_bytes = self._build_jdlk_docx_bytes(
            [
                [
                    ["序号", "项目编码", "项目名称", "装机容量(MW)", "项目所在地"],
                    ["1", "PWC2410620702001L", "中电建平山湖一期100MW风力发电项目", "100", "甘肃省张掖市甘州区"],
                    ["2", "PWS1812441704002N", "中广核阳江帆石二海上风电场项目", "999", "广东省阳江市阳东区"],
                    ["3", "PPC2406341004001H", "中广核徽州区徽韵200MW茶光互补光伏发电项目", "200", "安徽省黄山市徽州区"],
                    ["4", "PPD2406320115001A", "江宁汽车产业园8MW屋顶分布式光伏项目", "8", "江苏省南京市江宁区"],
                    ["5", "PBW2210445224001I", "惠来县生活垃圾焚烧发电项目", "25", "广东省揭阳市惠来县"],
                ]
            ]
        )
        res = sources.parse_nea_jdlk_document(
            docx_bytes,
            "202611.docx",
            source_url="https://www.nea.gov.cn/demo.html",
            source_title="关于2026年11月全国新增建档立卡新能源发电（不含户用光伏）项目情况的公告",
        )
        # 集中式仅保留 PWC/PWS/PPC（生物质 PBW 跳过、PPD 严守隔离）
        self.assertEqual(len(res["centralized"]), 3)
        self.assertEqual([r["type"] for r in res["centralized"]], ["wind", "wind", "solar"])
        self.assertEqual(res["centralized"][0]["adcode"], "620702")
        self.assertEqual(res["centralized"][2]["capacity_kw"], 200000.0)
        # PPD 独立分流至 distributed_ppd
        self.assertEqual(len(res["distributed_ppd"]), 1)
        self.assertEqual(res["distributed_ppd"][0]["project_code"], "PPD2406320115001A")
        self.assertEqual(res["distributed_ppd"][0]["adcode"], "320115")

        # 老版 Word .doc（UTF-16-LE \x07 分隔表，覆盖 2024-05 公告）
        legacy_text = (
            "一、风电\r序号\x07项目编码\x07项目名称\x07装机容量(MW)\x07项目所在地\x07\x07"
            "1\x07PWC2112500236001J\x07重庆华电奉节龙家坪50MW风电项目\x0750\x07重庆市奉节县\x07\x07"
            "2\x07PPD2405330110001K\x07余杭工业园3.5MW分布式光伏\x073.5\x07浙江省杭州市余杭区\x07\x07"
        )
        res_doc = sources.parse_nea_jdlk_document(
            legacy_text.encode("utf-16-le"),
            "202405.doc",
            source_url="http://zfxxgk.nea.gov.cn/demo.htm",
            source_title="关于2024年5月全国新增建档立卡新能源发电项目情况的公告",
        )
        self.assertEqual(len(res_doc["centralized"]), 1)
        self.assertEqual(res_doc["centralized"][0]["project_code"], "PWC2112500236001J")
        self.assertEqual(res_doc["centralized"][0]["adcode"], "500236")
        self.assertEqual(len(res_doc["distributed_ppd"]), 1)

    def test_sync_nea_jdlk_end_to_end_zero_llm_and_phase_dedup(self) -> None:
        # 预置一座「一期 100MW」老站，验证同期同名被去重、二期独立入库、标题含「不含户用光伏」绝不误杀 PPC 集中式光伏、PPD 独立归档不进主库
        store.upsert_master_station(
            {
                "id": "gem:TEST_PHASE1",
                "name": "测试平山湖一期风电场",
                "type": "wind",
                "capacity_kw": 100000.0,
                "latitude": 38.93,
                "longitude": 100.45,
                "province": "甘肃省",
                "city": "张掖市",
                "district": "甘州区",
                "source": "gem",
                "source_id": "TEST_PHASE1",
                "coord_precision": "exact_plant",
                "confidence": 0.9,
            }
        )
        site_forecast.reload_station_catalog()

        docx_bytes = self._build_jdlk_docx_bytes(
            [
                [
                    ["序号", "项目编码", "项目名称", "装机容量(MW)", "项目所在地"],
                    ["1", "PWC2410620702001L", "中电建（张掖）新能源有限公司测试平山湖一期10万千瓦风力发电项目", "100", "甘肃省张掖市甘州区"],
                    ["2", "PWC2510620702002M", "中电建（张掖）新能源有限公司测试平山湖二期15万千瓦风力发电项目", "150", "甘肃省张掖市甘州区"],
                    ["3", "PPC2508341004009Z", "中广核徽州独有测试站30MW光伏发电项目", "30", "安徽省黄山市徽州区"],
                    ["4", "PPD2408320115009X", "江宁独有测试屋顶分布式2.5MW光伏项目", "2.5", "江苏省南京市江宁区"],
                ]
            ]
        )
        fake_buls = [
            {
                "title": "关于2026年11月全国新增建档立卡新能源发电（不含户用光伏）项目情况的公告",
                "url": "https://www.nea.gov.cn/sjzz/xny/20261218/test_jdlk.html",
                "period": "2026-11",
            }
        ]
        fake_att = {
            "title": fake_buls[0]["title"],
            "bulletin_url": fake_buls[0]["url"],
            "attachment_url": "https://www.nea.gov.cn/sjzz/xny/20261218/test_jdlk.docx",
            "filename": "test_jdlk.docx",
            "content": docx_bytes,
        }
        with patch.object(sources, "discover_nea_jdlk_links", new=AsyncMock(return_value=fake_buls)), patch.object(
            sources, "fetch_nea_jdlk_attachment", new=AsyncMock(return_value=fake_att)
        ), patch.object(geocode, "baidu_ak", return_value=""):
            res1 = asyncio.run(pipeline.sync_nea_jdlk(trigger_mode="manual", max_months=5))
            res2 = asyncio.run(pipeline.sync_nea_jdlk(trigger_mode="manual", max_months=5))

        self.assertTrue(res1["ok"])
        self.assertEqual(res1["llm_calls"], 0)
        # 一期被去重排除，二期(150MW) + 徽州30MW集中光伏(虽公告标题含「户用」)均入库，PPD 独立入分布式表
        self.assertEqual(res1["auto_merged"], 2)
        self.assertEqual(res1["excluded"], 1)
        self.assertEqual(res1["ppd_archived"], 1)
        self.assertAlmostEqual(res1["wind_added_gw"], 0.15, places=2)
        self.assertAlmostEqual(res1["solar_added_gw"], 0.03, places=2)

        master_ids = {r["id"] for r in store.list_operating_master_stations()}
        self.assertIn("nea_jdlk:PWC2510620702002M", master_ids)
        self.assertIn("nea_jdlk:PPC2508341004009Z", master_ids)
        self.assertNotIn("nea_jdlk:PWC2410620702001L", master_ids)
        self.assertNotIn("nea_jdlk:PPD2408320115009X", master_ids)

        dpv_rows = store.query_distributed_pv_projects(search="江宁独有测试屋顶")["items"]
        self.assertEqual(len(dpv_rows), 1)
        self.assertEqual(dpv_rows[0]["adcode"], "320115")

        # 二次运行 L1 跳过已处理月份
        self.assertEqual(res2["docs_scanned"], 0)
        self.assertEqual(res2["auto_merged"], 0)

    def test_parse_structured_nea_table_multi_table_and_hbj_pdf(self) -> None:
        # 1) 河南办多表公告：表一为承装（修、试），表二为电力业务许可（发电类）
        henan_text = "\n".join(
            [
                "一、承装（修、试）电力设施许可",
                "| 序号 | 企业名称 | 申请事项 | 承装 | 承修 | 承试 |",
                "| 1 | 河南甲电力工程有限公司 | 新申请 | 3 | 3 | 3 |",
                "二、电力业务许可（发电类）",
                "| 序号 | 单位名称 | 许可类型 | 业务内容 | 申请方式 | 许可机组及容量 |",
                "| 1 | 南阳国电投方城风力发电有限公司 | 新申请 | 方城风电项目 | 承诺制 | 100MW |",
                "| 2 | 淅川丹源水电有限公司 | 登记事项变更 | 法定代表人变更 | 承诺制 | / |",
            ]
        )
        items_hn, needs_llm_hn = dedup.parse_structured_nea_table(henan_text, bureau_name="河南能源监管办")
        self.assertFalse(needs_llm_hn)
        self.assertEqual(len(items_hn), 1)
        self.assertEqual(items_hn[0]["type"], "wind")
        self.assertEqual(items_hn[0]["capacity_mw"], 100.0)
        self.assertEqual(items_hn[0]["province"], "河南省")

        # 2) 华北局纯文本 PDF 表（含网页头 小 | 中 | 大 与正文开头《承装（修、试）管理办法》防误截断，0 Token 直解明确风光行）
        hbj_pdf_text = "\n".join(
            [
                "字体： 小 | 中 | 大",
                "华北能源监管局行政许可公告（2026年第50期）",
                "根据《电力业务许可证管理规定》 《承装（修、试）电力设施许可证管理办法》有关规定：",
                "一、电力业务许可审批企业名单",
                "序号 单位名称 许可类型 容量（MW） 许可证号",
                "1 河北建投西柏坡第三发电有限责任公司 新申请 660 1910326-01771",
                "2 邯郸市宏强风力发电有限公司 新申请 50 1910326-01770",
                "3 天津中天恩能光伏发电有限公司 登记事项变更 / 1010217-00049",
                "二、承装（修、试）电力设施许可审批企业名单",
                "1 天津市国为电力科技有限公司 新申请 3级 1-2-00210-2026",
            ]
        )
        items_hb, needs_llm_hb = dedup.parse_structured_nea_table(hbj_pdf_text, bureau_name="华北能源监管局")
        self.assertFalse(needs_llm_hb)
        self.assertEqual(len(items_hb), 1)
        self.assertEqual(items_hb[0]["name"], "邯郸市宏强风力发电有限公司")
        self.assertEqual(items_hb[0]["type"], "wind")
        self.assertEqual(items_hb[0]["capacity_mw"], 50.0)
        self.assertEqual(items_hb[0]["province"], "河北省")

    def test_cleanup_cross_source_duplicates_v6_reverts_false_upgrades_and_dedups_safely(self) -> None:
        base_rows = [
            {
                "id": "gem_hbks_20",
                "name": "华电福新和布克赛尔20MW光伏电站",
                "short_name": "华电福新和布克赛尔20MW",
                "type": "solar",
                "capacity_kw": 20000.0,
                "latitude": 46.79,
                "longitude": 85.72,
                "province": "新疆维吾尔自治区",
                "city": "塔城地区",
                "district": "和布克赛尔蒙古自治县",
            },
            {
                "id": "gem_hbks_500",
                "name": "华电和布克赛尔500MW光伏发电项目",
                "short_name": "华电和布克赛尔500MW",
                "type": "solar",
                "capacity_kw": 500000.0,
                "latitude": 46.80,
                "longitude": 85.73,
                "province": "新疆维吾尔自治区",
                "city": "塔城地区",
                "district": "和布克赛尔蒙古自治县",
            },
            {
                "id": "gem_dengkou_1600",
                "name": "内蒙古巴彦淖尔蒙能能源有限公司磴口县160万千瓦光伏",
                "short_name": "内蒙古巴彦淖尔蒙能磴口县",
                "type": "solar",
                "capacity_kw": 1600000.0,
                "latitude": 40.33,
                "longitude": 107.01,
                "province": "内蒙古自治区",
                "city": "巴彦淖尔市",
                "district": "磴口县",
            },
        ]
        # 1) 误将 20MW 老站扩容 25 倍为 500MW，与既有 500MW 重合
        store.upsert_master_station(
            {
                "id": "gem_hbks_20",
                "name": "华电福新和布克赛尔能源发展有限公司500MW光伏",
                "type": "solar",
                "capacity_kw": 500000.0,
                "latitude": 46.79,
                "longitude": 85.72,
                "province": "新疆维吾尔自治区",
                "source": "nea_license",
                "coord_precision": "baidu_county",
            }
        )
        # 2) 跨源 32km 同业主(蒙能)+同县(磴口)+同容量(1600MW)重复站
        store.upsert_master_station(
            {
                "id": "nea_license:dengkou_dup",
                "name": "内蒙古磴口蒙能新能源有限公司新能源项目",
                "type": "solar",
                "capacity_kw": 1600000.0,
                "latitude": 40.55,
                "longitude": 106.82,
                "province": "内蒙古自治区",
                "source": "nea_license",
                "coord_precision": "baidu_county",
            }
        )
        # 3) 两座落于同县中心 0km 的不同独立建档立卡电站（绝不可误删）
        store.upsert_master_station(
            {
                "id": "nea_jdlk:PPC2026150621001",
                "name": "库布其云恒光储电站",
                "type": "solar",
                "capacity_kw": 800000.0,
                "latitude": 40.40,
                "longitude": 110.03,
                "province": "内蒙古自治区",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            }
        )
        store.upsert_master_station(
            {
                "id": "nea_jdlk:PPC2026150621002",
                "name": "库布其洁能光储电站",
                "type": "solar",
                "capacity_kw": 800000.0,
                "latitude": 40.40,
                "longitude": 110.03,
                "province": "内蒙古自治区",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            }
        )
        # 4) 同县不同业主（大唐 vs 三峡）同容量风电（绝不可误删）
        store.upsert_master_station(
            {
                "id": "nea_jdlk:PWC2026150223001",
                "name": "大唐达茂旗500MW风电项目",
                "type": "wind",
                "capacity_kw": 500000.0,
                "latitude": 41.70,
                "longitude": 110.43,
                "province": "内蒙古自治区",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            }
        )
        store.upsert_master_station(
            {
                "id": "nea_license:sanxia_damao",
                "name": "三峡新能源达茂旗500MW风电项目",
                "type": "wind",
                "capacity_kw": 500000.0,
                "latitude": 41.71,
                "longitude": 110.44,
                "province": "内蒙古自治区",
                "source": "nea_license",
                "coord_precision": "baidu_county",
            }
        )

        res = store.cleanup_cross_source_duplicates_v6_once(base_rows)
        self.assertEqual(res["upgrade_reverted"], 1)
        self.assertEqual(res["cross_dup_removed"], 1)

        by_id = {r["id"]: r for r in store.list_operating_master_stations()}
        self.assertAlmostEqual(float(by_id["gem_hbks_20"]["capacity_kw"]), 20000.0, places=1)
        self.assertNotIn("nea_license:dengkou_dup", by_id)
        self.assertIn("nea_jdlk:PPC2026150621001", by_id)
        self.assertIn("nea_jdlk:PPC2026150621002", by_id)
        self.assertIn("nea_jdlk:PWC2026150223001", by_id)
        self.assertIn("nea_license:sanxia_damao", by_id)

        # 二次调用严格幂等
        res2 = store.cleanup_cross_source_duplicates_v6_once(base_rows)
        self.assertEqual(res2, {"upgrade_reverted": 0, "cross_dup_removed": 0})

    def test_sync_wind_tavily_wind_only_county_fallback_and_cross_dedup(self) -> None:
        # 1) 过滤规则验证：剔除吊装/启动优选误报，允许垂直风电门户无标题容量但明确「全容量并网」的大项目
        self.assertFalse(sources._is_valid_wind_grid_hit("中广核阳江三山岛五海上风电场首台18MW风机完成吊装"))
        self.assertFalse(sources._is_valid_wind_grid_hit("内蒙古伊金霍洛旗110MW分散式风电、分布式光伏发电项目启动优选"))
        self.assertTrue(
            sources._is_valid_wind_grid_hit("三峡青洲五、七海上风电项目全容量并网", allow_no_cap_in_title=True)
        )
        self.assertFalse(
            sources._is_valid_wind_grid_hit("三峡青洲五、七海上风电项目全容量并网", allow_no_cap_in_title=False)
        )

        # 2) 验证 v1 误排除文档解锁迁移 + 幂等性
        store.record_document("wind_tavily", "https://wind.in-en.com/html/wind-2499999.shtml", "旧空记录", extracted_count=0, status="ok")
        store.set_setting("tavily_wind_prov_scanned_v1", '{"内蒙古自治区": "2026-12-25T09:50:00+00:00"}')
        self.assertEqual(store.unlock_wind_tavily_v1_once(), 1)
        self.assertFalse(store.is_document_processed("https://wind.in-en.com/html/wind-2499999.shtml"))
        self.assertEqual(store.get_setting("tavily_wind_prov_scanned_v1", ""), "")
        self.assertEqual(store.unlock_wind_tavily_v1_once(), 0)

        fake_links = [
            {
                "media": "全网风电(内蒙)",
                "url": "https://wind.in-en.com/html/wind-2499999.shtml",
                "title": "内蒙古达茂旗237.5MW陆上风电项目全容量并网发电",
                "province_hint": "内蒙古自治区",
                "fallback_text": (
                    "2026年11月，内蒙古包头市达尔罕茂明安联合旗华润明安237.5MW陆上风电项目全容量并网发电，"
                    "同期配套150MW光伏项目与未开工500MW规划项目也在推进中。"
                ),
            },
            {
                "media": "北极星海上风电",
                "url": "https://news.bjx.com.cn/html/20261224/1529999.shtml",
                "title": "华电阳江三山岛六海上风电场项目全容量并网",
                "province_hint": "",
                "fallback_text": (
                    "2026年12月24日，广东阳江市华电阳江三山岛六海上风电场500MW项目顺利实现全容量并网发电。"
                ),
            },
        ]

        # 严格模拟 llm_client._normalize_extracted_stations 真实返回（仅含 capacity_mw，不含 capacity_kw！）
        def _fake_llm_impl(title: str, text: str, source_hint: str = ""):
            if "三山岛六" in title:
                return [
                    {
                        "name": "华电阳江三山岛六海上风电场项目",
                        "type": "wind",
                        "capacity_mw": 500.0,
                        "province": "广东省",
                        "city": "阳江市",
                        "district": "",
                        "location_hint": "",
                        "owner_name": "中国华电",
                        "status": "operating",
                        "evidence": "广东阳江市华电阳江三山岛六海上风电场500MW项目顺利实现全容量并网发电",
                    }
                ]
            return [
                {
                    "name": "华润明安达尔罕茂明安联合旗237.5MW风电项目",
                    "type": "wind",
                    "capacity_mw": 237.5,
                    "province": "内蒙古自治区",
                    "city": "包头市",
                    "district": "达尔罕茂明安联合旗",
                    "location_hint": "达尔罕茂明安联合旗",
                    "owner_name": "华润新能源",
                    "status": "operating",
                    "evidence": "达尔罕茂明安联合旗华润明安237.5MW陆上风电项目全容量并网发电",
                },
                {
                    "name": "达茂旗配套150MW光伏项目",
                    "type": "solar",
                    "capacity_mw": 150.0,
                    "province": "内蒙古自治区",
                    "city": "包头市",
                    "district": "达尔罕茂明安联合旗",
                    "status": "operating",
                    "evidence": "同期配套150MW光伏项目",
                },
                {
                    "name": "达茂旗规划500MW风电项目",
                    "type": "wind",
                    "capacity_mw": 500.0,
                    "province": "内蒙古自治区",
                    "city": "包头市",
                    "district": "达尔罕茂明安联合旗",
                    "status": "planned",
                    "evidence": "未开工500MW规划项目",
                },
            ]

        async def _fake_portal(*_a, **_kw):
            return [fake_links[1]]

        async def _fake_tavily(*_a, **_kw):
            return [fake_links[0]], 1

        async def _fake_fetch_403(*_a, **_kw):
            raise RuntimeError("403 Forbidden WAF")

        async def _fake_llm(*a, **kw):
            return _fake_llm_impl(kw.get("title", a[0] if a else ""), kw.get("text", ""), kw.get("source_hint", ""))

        async def _fake_geo_miss(*_a, **kw):
            if "三山岛六" in str(kw.get("name", "")):
                return {"latitude": 21.85, "longitude": 111.98, "precision": "baidu_city", "province": "广东省", "city": "阳江市"}
            return {"latitude": None, "longitude": None, "precision": "none", "province": "内蒙古自治区"}

        with (
            patch.object(llm_client, "get_llm_config", return_value={"configured": True, "model": "deepseek-chat"}),
            patch.object(sources, "discover_wind_portal_links", side_effect=_fake_portal),
            patch.object(sources, "discover_tavily_wind_gap_links", side_effect=_fake_tavily),
            patch.object(sources, "fetch_document_rich", side_effect=_fake_fetch_403),
            patch.object(llm_client, "extract_stations_from_text", side_effect=_fake_llm),
            patch.object(geocode, "geocode_station", side_effect=_fake_geo_miss),
        ):
            res = asyncio.run(pipeline.sync_wind_tavily(trigger_mode="manual", max_queries=4, max_docs=10, portal_max_pages=2))

        self.assertTrue(res["ok"])
        self.assertEqual(res["auto_merged"], 2)
        self.assertAlmostEqual(res["wind_added_gw"], 0.74, places=2)
        rows = [r for r in store.list_operating_master_stations() if r.get("source") == "wind_tavily"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["type"] == "wind" for r in rows))
        self.assertTrue(all(r["coord_precision"] == "county_adcode" for r in rows))
        self.assertEqual({r["province"] for r in rows}, {"内蒙古自治区", "广东省"})
        self.assertTrue(all(not str(r["id"]).startswith("wind_tavily:wind_tavily:") for r in rows))

    def test_cleanup_cross_source_duplicates_v7_offshore_batch_and_parent_sum(self) -> None:
        base_rows = [
            {
                "id": "gem:L100000903247",
                "name": "广东汕尾后湖海上风电场",
                "short_name": "广东汕尾后湖海上风电场",
                "type": "wind",
                "capacity_kw": 500_000.0,
                "latitude": 22.65,
                "longitude": 115.65,
                "province": "广东省",
                "city": "汕尾市",
                "district": "",
            },
            {
                "id": "gem:L100000903221",
                "name": "广东惠州港口一海上风电场",
                "short_name": "广东惠州港口一海上风电场",
                "type": "wind",
                "capacity_kw": 250_000.0,
                "latitude": 22.40,
                "longitude": 114.90,
                "province": "广东省",
                "city": "惠州市",
                "district": "",
            },
            {
                "id": "gem:L100000903222",
                "name": "广东惠州港口二 PA 海上风电场等2期",
                "short_name": "广东惠州港口二 PA 海上风电场等2",
                "type": "wind",
                "capacity_kw": 750_000.0,
                "latitude": 22.36,
                "longitude": 114.94,
                "province": "广东省",
                "city": "惠州市",
                "district": "",
            },
            {
                "id": "gem:L100001018790",
                "name": "华能新疆公司吐鲁番风电公司吐鲁番市100万千瓦风电项目",
                "short_name": "华能新疆公司吐鲁番风电公司吐鲁番市1",
                "type": "wind",
                "capacity_kw": 1_000_000.0,
                "latitude": 42.95,
                "longitude": 89.18,
                "province": "新疆维吾尔自治区",
                "city": "吐鲁番市",
                "district": "",
            },
        ]
        # 写入各类真实线上复现的重复项 + 1 条必须保留的真新增海风站
        for rec in [
            # 1) 省级批次汇总占位项 -> 必删
            {
                "id": "wind_tavily:batchqh01",
                "name": "青海省首批200万千瓦夜间高原风电项目",
                "short_name": "青海省首批200万千瓦夜间高原风电项目",
                "type": "wind",
                "capacity_kw": 2_000_000.0,
                "latitude": 36.60,
                "longitude": 96.50,
                "province": "青海省",
                "city": "海西州",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "county_adcode",
            },
            # 2) 64.7km 远距海风重复 -> 必删
            {
                "id": "wind_tavily:houhu001",
                "name": "中国广核集团汕尾后湖50万千瓦海上风电项目",
                "short_name": "中国广核集团汕尾后湖50万千瓦海上",
                "type": "wind",
                "capacity_kw": 500_000.0,
                "latitude": 23.15,
                "longitude": 115.35,
                "province": "广东省",
                "city": "汕尾市",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "baidu_town",
            },
            # 3) 42.4km 吐鲁番同业主重复（修复保留市名 bigram 后必命中）-> 必删
            {
                "id": "wind_tavily:tulufan1",
                "name": "华能吐鲁番市100万千瓦风电项目",
                "short_name": "华能吐鲁番市100万千瓦风电项目",
                "type": "wind",
                "capacity_kw": 1_000_000.0,
                "latitude": 43.25,
                "longitude": 89.50,
                "province": "新疆维吾尔自治区",
                "city": "吐鲁番市",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "baidu_county",
            },
            # 4) 跨源父子加和重复：惠州港口 1000MW = 250+750 & JDLK 450+300 = GEM 750 -> 全删，仅留 GEM 基座 250+750
            {
                "id": "wind_tavily:hzgk1000",
                "name": "中国广核集团惠州港口海上风电场",
                "short_name": "中国广核集团惠州港口海上风电场",
                "type": "wind",
                "capacity_kw": 1_000_000.0,
                "latitude": 22.75,
                "longitude": 114.80,
                "province": "广东省",
                "city": "惠州市",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "baidu_county",
            },
            {
                "id": "nea_jdlk:PWS1811PA",
                "name": "中广核惠州港口二PA海上风电场项目",
                "short_name": "中广核惠州港口二PA海上风电场项目",
                "type": "wind",
                "capacity_kw": 450_000.0,
                "latitude": 22.65,
                "longitude": 114.82,
                "province": "广东省",
                "city": "惠州市",
                "district": "",
                "status": "operating",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            },
            {
                "id": "nea_jdlk:PWS1812PB",
                "name": "中广核惠州港口二PB海上风电场项目",
                "short_name": "中广核惠州港口二PB海上风电场项目",
                "type": "wind",
                "capacity_kw": 300_000.0,
                "latitude": 22.65,
                "longitude": 114.82,
                "province": "广东省",
                "city": "惠州市",
                "district": "",
                "status": "operating",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            },
            # 5) 帆石二 (nea_jdlk 999MW) 与 无分期帆石 (wind_tavily 2000MW) 重叠 -> 保留帆石二、删无分期总项目防双计
            {
                "id": "nea_jdlk:PWS1812FS2",
                "name": "中广核阳江帆石二海上风电场项目",
                "short_name": "中广核阳江帆石二海上风电场项目",
                "type": "wind",
                "capacity_kw": 999_000.0,
                "latitude": 21.55,
                "longitude": 111.95,
                "province": "广东省",
                "city": "阳江市",
                "district": "",
                "status": "operating",
                "source": "nea_jdlk",
                "coord_precision": "county_adcode",
            },
            {
                "id": "wind_tavily:fanshi2k",
                "name": "中广核广东阳江帆石200万千瓦海上风电项目",
                "short_name": "中广核广东阳江帆石200万千瓦海上",
                "type": "wind",
                "capacity_kw": 2_000_000.0,
                "latitude": 21.85,
                "longitude": 111.98,
                "province": "广东省",
                "city": "阳江市",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "baidu_county",
            },
            # 6) 真实全新 2000MW 项目（阳江青洲五、青洲七）-> 必须保留！
            {
                "id": "wind_tavily:qz57real",
                "name": "三峡阳江青洲五、青洲七海上风电项目",
                "short_name": "三峡阳江青洲五、青洲七海上风电项目",
                "type": "wind",
                "capacity_kw": 2_000_000.0,
                "latitude": 21.65,
                "longitude": 111.88,
                "province": "广东省",
                "city": "阳江市",
                "district": "",
                "status": "operating",
                "source": "wind_tavily",
                "coord_precision": "baidu_county",
            },
        ]:
            store.upsert_master_station(rec)

        res = store.cleanup_cross_source_duplicates_v7_once(base_rows)
        self.assertEqual(res["batch_removed"], 1)
        self.assertEqual(res["far_dup_removed"], 2)
        self.assertEqual(res["parent_sum_removed"], 4)

        kept_ids = {r["id"] for r in store.list_operating_master_stations()}
        self.assertIn("wind_tavily:qz57real", kept_ids)
        self.assertIn("nea_jdlk:PWS1812FS2", kept_ids)
        for bad_id in (
            "wind_tavily:batchqh01",
            "wind_tavily:houhu001",
            "wind_tavily:tulufan1",
            "wind_tavily:hzgk1000",
            "nea_jdlk:PWS1811PA",
            "nea_jdlk:PWS1812PB",
            "wind_tavily:fanshi2k",
        ):
            self.assertNotIn(bad_id, kept_ids)

        # 二次调用严格幂等
        res2 = store.cleanup_cross_source_duplicates_v7_once(base_rows)
        self.assertEqual(res2, {"batch_removed": 0, "far_dup_removed": 0, "parent_sum_removed": 0})

    def test_v8_site_specific_precision_and_zero_llm_v7_restore(self) -> None:
        base_rows = [
            # 阳江青洲一~四（合计 2008MW，青洲一+二 = 1000MW）
            {"id": "gem:qz1", "name": "广东阳江青洲一海上风电场项目", "short_name": "青洲一", "type": "wind", "capacity_kw": 400_000.0, "latitude": 21.40, "longitude": 111.80, "province": "广东省", "city": "阳江市", "district": ""},
            {"id": "gem:qz2", "name": "广东阳江青洲二海上风电场项目", "short_name": "青洲二", "type": "wind", "capacity_kw": 600_000.0, "latitude": 21.42, "longitude": 111.82, "province": "广东省", "city": "阳江市", "district": ""},
            {"id": "gem:qz3", "name": "广东阳江青洲三海上风电场项目", "short_name": "青洲三", "type": "wind", "capacity_kw": 503_000.0, "latitude": 21.44, "longitude": 111.84, "province": "广东省", "city": "阳江市", "district": ""},
            {"id": "gem:qz4", "name": "广东阳江青洲四海上风电场项目", "short_name": "青洲四", "type": "wind", "capacity_kw": 505_000.0, "latitude": 21.46, "longitude": 111.86, "province": "广东省", "city": "阳江市", "district": ""},
            # 广东汕头南澳勒门Ⅰ扩建等2期（599MW）
            {"id": "gem:lemen", "name": "南澳勒门Ⅰ海上风电扩建项目等2期", "short_name": "南澳勒门Ⅰ扩建等2期", "type": "wind", "capacity_kw": 599_000.0, "latitude": 23.30, "longitude": 117.10, "province": "广东省", "city": "汕头市", "district": ""},
            # 内蒙古通辽京能 1000MW
            {"id": "gem:tl1000", "name": "京能国际通辽科尔沁左翼后旗100万千瓦风电项目", "short_name": "京能通辽100万", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 43.30, "longitude": 122.35, "province": "内蒙古自治区", "city": "通辽市", "district": ""},
            # 新疆哈密市伊州区华能北山 200MW
            {"id": "gem:hm_bs", "name": "新疆哈密市伊州区华能北山200MW风电项目", "short_name": "华能北山200MW", "type": "wind", "capacity_kw": 200_000.0, "latitude": 42.90, "longitude": 93.60, "province": "新疆维吾尔自治区", "city": "哈密市", "district": "伊州区"},
        ]
        # 1) 写入应保留的同县不同站（华能南湖 200MW）+ 应清理的真重复（勒门二 600MW、通辽238万千瓦覆盖100万千瓦）
        for rec in [
            {"id": "nea_jdlk:hm_nh", "name": "新疆哈密市伊州区华能南湖200MW风电项目", "short_name": "华能南湖200MW", "type": "wind", "capacity_kw": 200_000.0, "latitude": 42.75, "longitude": 93.55, "province": "新疆维吾尔自治区", "city": "哈密市", "district": "伊州区", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "wind_tavily:lemen2", "name": "华能汕头勒门（二）海上风电场项目", "short_name": "华能勒门二", "type": "wind", "capacity_kw": 600_000.0, "latitude": 23.45, "longitude": 116.72, "province": "广东省", "city": "汕头市", "district": "", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            {"id": "wind_tavily:tl2380", "name": "京能国际通辽238万千瓦风电基地项目", "short_name": "京能通辽238万", "type": "wind", "capacity_kw": 2_380_000.0, "latitude": 43.62, "longitude": 122.26, "province": "内蒙古自治区", "city": "通辽市", "district": "", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
        ]:
            store.upsert_master_station(rec)

        # 2) 在 station_candidates 中模拟旧版 v7 误删的 青洲五七 (2000MW) + 青洲六 (1000MW) + 真重复 青洲四 (500MW)
        for cand in [
            {"name": "三峡阳江青洲五、青洲七海上风电项目", "type": "wind", "capacity_kw": 2_000_000.0, "latitude": 21.65, "longitude": 111.88, "province": "广东省", "city": "阳江市", "district": "", "coord_precision": "baidu_county", "project_status": "operating", "source": "wind_tavily", "source_id": "", "review_status": "excluded", "llm_reason": "跨源父子重复：装机 2000 MW 等于库内已有同场址分期之和，自动清理防重复计容"},
            {"name": "三峡阳江青洲六海上风电场项目", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 21.60, "longitude": 111.85, "province": "广东省", "city": "阳江市", "district": "", "coord_precision": "county_adcode", "project_status": "operating", "source": "nea_jdlk", "source_id": "PWS1812QZ6", "review_status": "excluded", "llm_reason": "跨源父子重复：装机 1000 MW 等于库内已有同场址分期之和，自动清理防重复计容"},
            {"name": "明阳阳江青洲四海上风电场项目", "type": "wind", "capacity_kw": 500_000.0, "latitude": 21.85, "longitude": 111.98, "province": "广东省", "city": "阳江市", "district": "", "coord_precision": "county_adcode", "project_status": "operating", "source": "nea_jdlk", "source_id": "PWS1812QZ4", "review_status": "excluded", "llm_reason": "跨源核心场址词与装机重合，命中既有场站「广东阳江青洲四海上风电场项目」"},
        ]:
            store.add_candidate(cand)

        res = store.repair_v7_overdeleted_v8_once(base_rows)
        self.assertEqual(res["v8_dedup_removed"], 2)  # 勒门二 + 通辽238万
        self.assertEqual(res["v8_restored"], 2)  # 青洲五七 + 青洲六（明阳青洲四仍保持排除！）

        kept_names = {r["name"] for r in store.list_operating_master_stations()}
        self.assertIn("新疆哈密市伊州区华能南湖200MW风电项目", kept_names)
        self.assertIn("三峡阳江青洲五、青洲七海上风电项目", kept_names)
        self.assertIn("三峡阳江青洲六海上风电场项目", kept_names)
        self.assertNotIn("明阳阳江青洲四海上风电场项目", kept_names)
        self.assertNotIn("华能汕头勒门（二）海上风电场项目", kept_names)
        self.assertNotIn("京能国际通辽238万千瓦风电基地项目", kept_names)

        # 幂等复验
        res2 = store.repair_v7_overdeleted_v8_once(base_rows)
        self.assertEqual(res2, {"v8_restored": 0, "v8_dedup_removed": 0})

    def test_v9_anti_bloat_symmetric_dedup_and_phase_families(self) -> None:
        # 1) 裸中文数字保留（六鳌/三山岛）+ 分期族独立冲突（二期七标段 vs 二期六标段，B区 vs C区）
        self.assertIn("六鳌", pipeline._site_specific_bigrams("三峡福建漳浦六鳌海上风电场二期项目(G 区)", "福建省", "Zhangzhou", "Zhangpu"))
        self.assertIn("六鳌", pipeline._site_specific_bigrams("福建漳浦六鳌二期海上风电项目", "福建省", "漳州市", "漳浦县"))
        self.assertTrue(
            pipeline._phases_conflict(
                pipeline._extract_phase_tags("青豫直流二期外送项目七标段青海格尔木50万千瓦风电"),
                pipeline._extract_phase_tags("青豫直流二期海西基地华电六标段50万千瓦风电"),
            )
        )
        self.assertTrue(
            pipeline._phases_conflict(
                pipeline._extract_phase_tags("杨家窑第三风光电场"),
                pipeline._extract_phase_tags("杨家窑第一风电场"),
            )
        )
        # 2) 反虚增门禁：风光混装大基地、以大代小、泛称新闻标题必须被拦截；纯风电基地合法项目必须放行
        self.assertTrue(pipeline.is_batch_or_provincial_aggregate("新疆华电天山北麓基地600万千瓦新能源项目", 6_000_000.0, source="wind_tavily")[0])
        self.assertTrue(pipeline.is_batch_or_provincial_aggregate("通辽市防沙治沙和风电光伏一体化工程首批110万千瓦项目", 1_100_000.0, source="wind_tavily")[0])
        self.assertTrue(pipeline.is_batch_or_provincial_aggregate("宁夏龙源贺兰山“以大代小”等容技改风电项目", 79_500.0, source="wind_tavily")[0])
        self.assertTrue(pipeline.is_batch_or_provincial_aggregate("全国单体最大陆上风电项目（巴彦淖尔市150万千瓦）", 1_500_000.0, source="wind_tavily")[0])
        self.assertFalse(pipeline.is_batch_or_provincial_aggregate("国家电投内蒙古乌兰察布基地一期120万千瓦风电项目", 1_200_000.0, source="wind_tavily")[0])

        # 3) 端到端 v9 迁移测试：精准清理真重复/混装/跨省误定位/子标段，同时 100% 保留合法独立站
        base_rows = [
            # GEM 英文区县 vs 中文补录对称性：福建六鳌二期 400MW
            {"id": "gem:liuao", "name": "三峡福建漳浦六鳌海上风电场二期项目(G 区)", "short_name": "六鳌二期", "type": "wind", "capacity_kw": 400_000.0, "latitude": 23.92, "longitude": 118.18, "province": "福建省", "city": "Zhangzhou", "district": "Zhangpu"},
            # 新疆大西部 310km 巴州混合储能 1000MW
            {"id": "gem:bazhou", "name": "华电巴州混合储能 100万千瓦风电一体化项目", "short_name": "巴州混合储能", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 39.23, "longitude": 88.48, "province": "新疆维吾尔自治区", "city": "Bayingolin AP", "district": "Ruoqiang"},
            # 山东半岛南 U 场址多期 1503.5MW
            {"id": "gem:bdn_u", "name": "国家电投山东能源山东半岛南U场址海上风电项目一期等4期", "short_name": "半岛南U场址", "type": "wind", "capacity_kw": 1_503_500.0, "latitude": 36.72, "longitude": 121.71, "province": "山东省", "city": "Weihai", "district": "Rushan"},
            # 河北光伏 中合尚义 600MW（GEM 英文 district vs 中文 尚义县）
            {"id": "gem:sy_pv", "name": "中合尚义600MW光伏发电项目", "short_name": "中合尚义", "type": "solar", "capacity_kw": 600_000.0, "latitude": 41.08, "longitude": 113.97, "province": "河北省", "city": "Zhangjiakou", "district": "Shangyi"},
            # 贵州农业光伏 关岭岗乌 200MW（不应与纳雍曙光农业光伏撞词）
            {"id": "gem:gz_gw", "name": "关岭县岗乌卓阳200兆瓦农业光伏电站", "short_name": "关岭岗乌", "type": "solar", "capacity_kw": 200_000.0, "latitude": 25.80, "longitude": 105.50, "province": "贵州省", "city": "Anshun", "district": "Guanling"},
        ]
        for rec in [
            # 必删 1：风光混装大基地 6000MW
            {"id": "wind_tavily:tsbl6k", "name": "新疆华电天山北麓基地600万千瓦新能源项目", "short_name": "天山北麓600万", "type": "wind", "capacity_kw": 6_000_000.0, "latitude": 43.79, "longitude": 87.63, "province": "新疆维吾尔自治区", "city": "乌鲁木齐市", "district": "", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 权威分期保留：天山北麓风电 2300MW (nea_jdlk)
            {"id": "nea_jdlk:tsbl2300", "name": "重能新疆天山北麓新能源基地风电项目（2300MW）", "short_name": "天山北麓2300", "type": "wind", "capacity_kw": 2_300_000.0, "latitude": 43.60, "longitude": 93.02, "province": "新疆维吾尔自治区", "city": "哈密市", "district": "巴里坤哈萨克自治县", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            # 必删 2：天山北麓风电主体工程Ⅱ标段 900MW（已被 2300MW 包含）
            {"id": "wind_tavily:tsbl900", "name": "新疆天山北麓新能源基地风电主体工程Ⅱ标段900兆瓦风电项目", "short_name": "天山北麓Ⅱ标段", "type": "wind", "capacity_kw": 900_000.0, "latitude": 43.76, "longitude": 94.99, "province": "新疆维吾尔自治区", "city": "哈密市", "district": "伊吾县", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 必删 3：福建六鳌二期重复 400MW
            {"id": "wind_tavily:liuao_dup", "name": "福建漳浦六鳌二期海上风电项目", "short_name": "六鳌二期", "type": "wind", "capacity_kw": 400_000.0, "latitude": 23.94, "longitude": 117.75, "province": "福建省", "city": "漳州市", "district": "漳浦县", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 必删 4：巴州混合储能省略业主 310km 重复 1000MW
            {"id": "wind_tavily:bazhou_dup", "name": "巴州混合储能+100万千瓦风电一体化项目", "short_name": "巴州混合储能", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 41.76, "longitude": 86.14, "province": "新疆维吾尔自治区", "city": "巴音郭楞蒙古自治州", "district": "库尔勒市", "status": "operating", "source": "wind_tavily", "coord_precision": "county_adcode"},
            # 必删 5：山东半岛南 U1 450MW（已含在 GEM U场址等4期 1503.5MW 中）
            {"id": "wind_tavily:bdn_u1", "name": "国家电投山东半岛南U1场址海上风电项目一期", "short_name": "半岛南U1一期", "type": "wind", "capacity_kw": 450_000.0, "latitude": 36.87, "longitude": 121.50, "province": "山东省", "city": "威海市", "district": "乳山市", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 必删 6：跨省误定位重复（华能北方公司金和 480MW 误定位广东 vs 内蒙古华能金桥和林 480MW）
            {"id": "wind_tavily:nm_jh", "name": "华能金桥和林48万千瓦风电项目", "short_name": "华能金桥和林", "type": "wind", "capacity_kw": 480_000.0, "latitude": 40.38, "longitude": 111.82, "province": "内蒙古自治区", "city": "呼和浩特市", "district": "和林格尔县", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            {"id": "wind_tavily:gd_jh_bad", "name": "华能北方公司金和新能源48万千瓦风电项目", "short_name": "华能北方金和", "type": "wind", "capacity_kw": 480_000.0, "latitude": 23.10, "longitude": 114.50, "province": "广东省", "city": "惠州市", "district": "", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 必删 7：同源换序重复（阿拉善右旗 1000MW × 2，只留 1 座）
            {"id": "wind_tavily:als1", "name": "内蒙古能源集团阿拉善右旗100万千瓦风储基地保障性项目", "short_name": "蒙能阿拉善右旗", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 39.22, "longitude": 101.67, "province": "内蒙古自治区", "city": "阿拉善盟", "district": "阿拉善右旗", "status": "operating", "source": "wind_tavily", "coord_precision": "county_adcode"},
            {"id": "wind_tavily:als2", "name": "阿拉善右旗内蒙古能源集团100万千瓦风储基地保障性项目", "short_name": "阿拉善右旗蒙能", "type": "wind", "capacity_kw": 1_000_000.0, "latitude": 40.26, "longitude": 104.51, "province": "内蒙古自治区", "city": "阿拉善盟", "district": "阿拉善右旗", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            # 必删 8：河北中合尚义 600MW 光伏重复（GEM 英文 vs 中文）
            {"id": "nea_backfill:sy_pv_dup", "name": "中合信为尚义太阳能发电有限公司光伏发电项目", "short_name": "中合信为尚义", "type": "solar", "capacity_kw": 600_000.0, "latitude": 41.09, "longitude": 114.15, "province": "河北省", "city": "张家口市", "district": "尚义县", "status": "operating", "source": "nea_backfill", "coord_precision": "baidu_county"},
            # 必留 1：贵州不同农业光伏（纳雍曙光 200MW，不应与关岭岗乌农业光伏冲突）
            {"id": "nea_backfill:gz_ny", "name": "纳雍县曙光农业光伏电站", "short_name": "纳雍曙光光伏", "type": "solar", "capacity_kw": 200_000.0, "latitude": 26.78, "longitude": 105.38, "province": "贵州省", "city": "毕节市", "district": "纳雍县", "status": "operating", "source": "nea_backfill", "coord_precision": "county_adcode"},
            # 必留 2：同县不同场址双 500MW（辽宁铁岭昌图润荣 vs 昌图润航）
            {"id": "nea_jdlk:ct_rr", "name": "铁岭昌图润荣500MW风力发电项目", "short_name": "昌图润荣", "type": "wind", "capacity_kw": 500_000.0, "latitude": 42.78, "longitude": 124.10, "province": "辽宁省", "city": "铁岭市", "district": "昌图县", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "wind_tavily:ct_rh", "name": "辽宁铁岭昌图润航50万千瓦风力发电项目", "short_name": "昌图润航", "type": "wind", "capacity_kw": 500_000.0, "latitude": 42.78, "longitude": 124.10, "province": "辽宁省", "city": "铁岭市", "district": "昌图县", "status": "operating", "source": "wind_tavily", "coord_precision": "county_adcode"},
        ]:
            store.upsert_master_station(rec)

        res = store.cleanup_precision_v9_once(base_rows)
        self.assertEqual(res["v9_bloat_removed"], 1)  # tsbl6k
        self.assertEqual(res["v9_dup_removed"], 5)    # liuao_dup, bazhou_dup, gd_jh_bad, als2, sy_pv_dup
        self.assertEqual(res["v9_parent_removed"], 2) # tsbl900, bdn_u1

        kept_ids = {r["id"] for r in store.list_operating_master_stations()}
        for must_keep in ("nea_jdlk:tsbl2300", "wind_tavily:nm_jh", "wind_tavily:als1", "nea_backfill:gz_ny", "nea_jdlk:ct_rr", "wind_tavily:ct_rh"):
            self.assertIn(must_keep, kept_ids)
        for must_drop in ("wind_tavily:tsbl6k", "wind_tavily:tsbl900", "wind_tavily:liuao_dup", "wind_tavily:bazhou_dup", "wind_tavily:bdn_u1", "wind_tavily:gd_jh_bad", "wind_tavily:als2", "nea_backfill:sy_pv_dup"):
            self.assertNotIn(must_drop, kept_ids)

        # 幂等复验
        res2 = store.cleanup_precision_v9_once(base_rows)
        self.assertEqual(res2, {"v9_bloat_removed": 0, "v9_dup_removed": 0, "v9_parent_removed": 0})

    def test_jdlk_distinct_codes_recovery_and_v10_offshore_block_cleanup(self) -> None:
        # 1) 验证不同建档立卡编码（同县同业主多项目、F区、#1/#2/#3）绝不互相误杀，同时 GEM 多期仍能准确拦截子期
        base_rows = [
            {"id": "gem:bdn_u4", "name": "国家电投山东能源山东半岛南U场址海上风电项目一期等4期", "short_name": "半岛南U场址", "type": "wind", "capacity_kw": 1_503_500.0, "latitude": 36.72, "longitude": 121.71, "province": "山东省", "city": "Weihai", "district": "Rushan"},
            {"id": "gem:hn_cz2", "name": "海南CZ2海上示范风电场（一期）", "short_name": "海南CZ2一期", "type": "wind", "capacity_kw": 600_000.0, "latitude": 19.72, "longitude": 109.10, "province": "海南省", "city": "Danzhou", "district": "Danzhou"},
            {"id": "gem:sx_sy", "name": "华能寿阳松塔风电场", "short_name": "寿阳松塔", "type": "wind", "capacity_kw": 98_000.0, "latitude": 37.89, "longitude": 113.17, "province": "山西省", "city": "Jinzhong", "district": "Shouyang"},
        ]
        # 预置既有建档立卡站（同县中心 0km 坐标）
        existing_jdlk = [
            {"id": "nea_jdlk:PWC2401001", "name": "山东能源“陇电入鲁”配套白银10万千瓦风电项目", "short_name": "陇电入鲁白银10万", "type": "wind", "capacity_kw": 100_000.0, "latitude": 36.55, "longitude": 104.14, "province": "甘肃省", "city": "白银市", "district": "景泰县", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "nea_jdlk:PWC2401002", "name": "山东发展投资（景泰）A区10万千瓦风电项目", "short_name": "山发景泰A区", "type": "wind", "capacity_kw": 100_000.0, "latitude": 37.18, "longitude": 104.06, "province": "甘肃省", "city": "白银市", "district": "景泰县", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "nea_jdlk:PWC2401003", "name": "蒙能悠沐#1风电项目", "short_name": "蒙能悠沐#1", "type": "wind", "capacity_kw": 334_000.0, "latitude": 41.00, "longitude": 113.10, "province": "内蒙古自治区", "city": "乌兰察布市", "district": "察哈尔右翼后旗", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
        ]
        idx = pipeline._SpatialIndex(base_rows + existing_jdlk)

        # 同县同业主不同建档立卡编码（白银200MW/300MW、景泰F区、蒙能悠沐#2/#3）全部判定为 new
        for code, name, cap_kw, prov, city, dist, lat, lon in [
            ("PWC2401011", "山东能源“陇电入鲁”配套白银20万千瓦风电项目", 200_000.0, "甘肃省", "白银市", "景泰县", 36.55, 104.14),
            ("PWC2401012", "山东能源“陇电入鲁”配套白银30万千瓦风电项目", 300_000.0, "甘肃省", "白银市", "景泰县", 36.55, 104.14),
            ("PWC2401013", "山东发展投资（景泰）F区10万千瓦风电项目", 100_000.0, "甘肃省", "白银市", "景泰县", 37.18, 104.06),
            ("PWC2401014", "蒙能悠沐#2风电项目", 334_000.0, "内蒙古自治区", "乌兰察布市", "察哈尔右翼后旗", 41.00, 113.10),
            ("PWC2401015", "蒙能悠沐#3风电项目", 334_000.0, "内蒙古自治区", "乌兰察布市", "察哈尔右翼后旗", 41.00, 113.10),
        ]:
            act, matched, reason = pipeline._find_jdlk_existing_match(
                code=code,
                name=name,
                stype="wind",
                cap_kw=cap_kw,
                province=prov,
                city=city,
                district=dist,
                county_lat=lat,
                county_lon=lon,
                index=idx,
            )
            self.assertEqual(act, "new", f"不应误判独立官方编码 {code} ({name}) 为重复：{reason}")

        # GEM 多期合计数仍拦截子分期
        act_bdn, _, _ = pipeline._find_jdlk_existing_match(
            code="PWS2409001",
            name="国家电投山东半岛南U场址海上风电项目一期",
            stype="wind",
            cap_kw=450_500.0,
            province="山东省",
            city="威海市",
            district="乳山市",
            county_lat=36.87,
            county_lon=121.50,
            index=idx,
        )
        self.assertEqual(act_bdn, "duplicate")

        # 2) 验证 v10 复核清理：CZ2 海风块重复、漂浮式 16MW 试验平台、极简县名直采小站重复均被清理，CZ3 保留
        for rec in existing_jdlk + [
            {"id": "nea_jdlk:PWC2401013", "name": "山东发展投资（景泰）F区10万千瓦风电项目", "short_name": "山发景泰F区", "type": "wind", "capacity_kw": 100_000.0, "latitude": 37.18, "longitude": 104.06, "province": "甘肃省", "city": "白银市", "district": "景泰县", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "nea_jdlk:PWC2401014", "name": "蒙能悠沐#2风电项目", "short_name": "蒙能悠沐#2", "type": "wind", "capacity_kw": 334_000.0, "latitude": 41.00, "longitude": 113.10, "province": "内蒙古自治区", "city": "乌兰察布市", "district": "察哈尔右翼后旗", "status": "operating", "source": "nea_jdlk", "coord_precision": "county_adcode"},
            {"id": "wind_tavily:cz2_dup", "name": "申能海南CZ2海上风电示范项目一期", "short_name": "申能海南CZ2一期", "type": "wind", "capacity_kw": 603_000.0, "latitude": 19.65, "longitude": 109.20, "province": "海南省", "city": "儋州市", "district": "儋州市", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            {"id": "wind_tavily:cz3_ok", "name": "大唐海南CZ3海上风电示范项目一期", "short_name": "大唐海南CZ3一期", "type": "wind", "capacity_kw": 600_000.0, "latitude": 19.55, "longitude": 109.05, "province": "海南省", "city": "儋州市", "district": "儋州市", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            {"id": "wind_tavily:float_16", "name": "三峡领航号漂浮式海上风电平台", "short_name": "三峡领航号", "type": "wind", "capacity_kw": 16_000.0, "latitude": 24.10, "longitude": 120.50, "province": "台湾省", "city": "", "district": "", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
            {"id": "wind_tavily:sy_dup", "name": "山西寿阳风电场", "short_name": "山西寿阳风电场", "type": "wind", "capacity_kw": 98_000.0, "latitude": 37.95, "longitude": 113.20, "province": "山西省", "city": "晋中市", "district": "寿阳县", "status": "operating", "source": "wind_tavily", "coord_precision": "baidu_county"},
        ]:
            store.upsert_master_station(rec)

        v10 = store.cleanup_precision_v9_once(base_rows, migration_key="migration_dedup_precision_v10_test")
        self.assertEqual(v10["v9_bloat_removed"], 1)  # float_16
        self.assertEqual(v10["v9_dup_removed"], 2)    # cz2_dup, sy_dup
        kept_ids = {r["id"] for r in store.list_operating_master_stations()}
        for must_keep in ("nea_jdlk:PWC2401001", "nea_jdlk:PWC2401002", "nea_jdlk:PWC2401003", "nea_jdlk:PWC2401013", "nea_jdlk:PWC2401014", "wind_tavily:cz3_ok"):
            self.assertIn(must_keep, kept_ids)
        for must_drop in ("wind_tavily:cz2_dup", "wind_tavily:float_16", "wind_tavily:sy_dup"):
            self.assertNotIn(must_drop, kept_ids)


if __name__ == "__main__":
    unittest.main()




