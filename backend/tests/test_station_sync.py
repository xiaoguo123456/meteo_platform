"""多源新能源场站自动同步、LLM 抽取、百度地理编码与管理员审核流水线单元测试。"""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app import site_forecast
from app.main import app
from app.stations import geocode, llm_client, pipeline, sources, store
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
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "status": 0,
            "result": {
                "location": {"lng": 116.403874, "lat": 39.914885},
                "level": "电力设施",
                "comprehension": 85,
            },
        }
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value.get = AsyncMock(return_value=mock_resp)

        with patch.dict(os.environ, {"BAIDU_MAP_AK": "test-dummy-ak"}):
            with patch("app.stations.geocode.httpx.AsyncClient", return_value=mock_client):
                res1 = asyncio.run(geocode.geocode_station("延庆风电场", province="北京市", district="延庆区"))
                res2 = asyncio.run(geocode.geocode_station("延庆风电场", province="北京市", district="延庆区"))

        self.assertEqual(res1["precision"], "baidu_poi")
        self.assertEqual(res1["province"], "北京市")
        self.assertEqual(res1["latitude"], res2["latitude"])
        # 第二次调用必须命中 SQLite 缓存，仅发起 1 次 HTTP 请求
        self.assertEqual(mock_client.__aenter__.return_value.get.await_count, 1)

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

        async def fake_geocode(name: str, province: str = "", city: str = "", district: str = "", location_hint: str = ""):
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
        finally:
            app.dependency_overrides.pop(vpp_auth.require_admin, None)


if __name__ == "__main__":
    unittest.main()
