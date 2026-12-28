"""新能源场站全量数据集导出（多格式 + 随包 README.md + 登录鉴权 + 快照缓存 + 每日限额）单元测试。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import site_forecast
from app.open_api import store as open_api_store
from app.stations import api as stations_api
from app.stations import dataset_export, store as stations_store
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


def _make_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(vpp_auth.router)
    test_app.include_router(stations_api.router)
    test_app.include_router(stations_api.public_router)
    return test_app


class StationDatasetExportTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmp.name)

        self._orig_stations_root = stations_store.ROOT
        stations_store.ROOT = tmp_path / "stations"
        stations_store._initialized_paths.clear()
        stations_store.initialize()

        self._orig_vpp_root = vpp_store.ROOT
        vpp_store.ROOT = tmp_path / "vpp"
        vpp_store._initialized.clear()
        open_api_store._initialized.clear()
        open_api_store.reset_rate_limit_state()
        vpp_store.initialize()

        vpp_auth._failures.clear()
        vpp_auth._signups.clear()

        site_forecast.reload_station_catalog()
        dataset_export.invalidate_cache()
        self.client = TestClient(_make_test_app())

    def tearDown(self) -> None:
        stations_store.ROOT = self._orig_stations_root
        stations_store._initialized_paths.clear()
        vpp_store.ROOT = self._orig_vpp_root
        vpp_store._initialized.clear()
        open_api_store._initialized.clear()
        site_forecast.reload_station_catalog()
        dataset_export.invalidate_cache()
        self._tmp.cleanup()

    def _register_and_login(self, email: str = "researcher@example.com", password: str = "Passw0rd123!") -> None:
        resp = self.client.post(
            "/api/auth/register",
            json={"email": email, "password": password},
        )
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_public_meta_and_readme_no_login_required(self) -> None:
        resp = self.client.get("/api/stations/dataset/meta")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()

        self.assertEqual(body["crs"], "WGS-84 (EPSG:4326)")
        self.assertTrue(body["includes_readme"])
        self.assertGreater(body["summary"]["centralized_count"], 1000)
        self.assertGreater(body["summary"]["distributed_projects_count"], 1000)
        self.assertGreater(body["summary"]["distributed_county_count"], 2500)
        self.assertEqual(
            [f["id"] for f in body["formats"]],
            ["csv", "geojson", "json", "jsonl"],
        )
        self.assertEqual(
            [d["id"] for d in body["datasets"]],
            ["all", "centralized", "distributed_projects", "distributed_counties"],
        )

        # README 预览与单独下载无需登录
        r_md = self.client.get("/api/stations/dataset/readme?dataset=centralized&format=geojson&province=江苏&type=wind")
        self.assertEqual(r_md.status_code, 200)
        self.assertIn("text/markdown", r_md.headers["content-type"])
        self.assertIn("WGS-84", r_md.text)
        self.assertIn("centralized_stations.geojson", r_md.text)
        self.assertIn("江苏省", r_md.text)
        self.assertIn("风电 (wind)", r_md.text)

        r_dl = self.client.get("/api/stations/dataset/readme?download=true")
        self.assertEqual(r_dl.status_code, 200)
        self.assertIn('filename="README.md"', r_dl.headers.get("content-disposition", ""))

    def test_download_requires_login(self) -> None:
        resp = self.client.get("/api/stations/dataset/download?dataset=all&format=csv")
        self.assertEqual(resp.status_code, 401)
        self.assertIn("请先登录", resp.json().get("detail", ""))

    def test_logged_in_full_csv_bundle_contains_readme_metadata_and_clean_rows(self) -> None:
        # 写入一条带百度精度标记和原文摘录的增量站，验证对外字段规范化与脱敏
        stations_store.upsert_master_station(
            {
                "id": "nea_license:export-test-1",
                "name": "测试射阳海上风电项目",
                "type": "wind",
                "capacity_kw": 300000.0,
                "latitude": 33.81,
                "longitude": 120.42,
                "province": "江苏省",
                "city": "盐城市",
                "district": "射阳县",
                "owner_name": "测试新能源有限公司",
                "source": "nea_license",
                "source_id": "lic-exp-1",
                "source_title": "江苏能源监管办许可公示",
                "source_url": "https://jsb.nea.gov.cn/demo",
                "raw_excerpt": "不应被导出的长段新闻正文摘录",
                "coord_precision": "baidu_poi",
                "confidence": 0.95,
            }
        )
        site_forecast.reload_station_catalog()

        self._register_and_login()
        r1 = self.client.get("/api/stations/dataset/download?dataset=all&format=csv")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.headers.get("content-type"), "application/zip")
        self.assertEqual(r1.headers.get("content-encoding"), "identity")
        self.assertEqual(r1.headers.get("x-dataset-cache"), "MISS")
        self.assertIn(".zip", r1.headers.get("content-disposition", ""))

        with zipfile.ZipFile(io.BytesIO(r1.content)) as zf:
            names = set(zf.namelist())
            self.assertEqual(
                names,
                {
                    "README.md",
                    "metadata.json",
                    "centralized_stations.csv",
                    "distributed_pv_projects.csv",
                    "distributed_pv_counties.csv",
                    "distributed_pv_provinces.csv",
                },
            )
            readme = zf.read("README.md").decode("utf-8")
            self.assertIn("## 2. 本压缩包文件清单", readme)
            self.assertIn("centralized_stations.csv", readme)
            self.assertIn("distributed_pv_counties.csv", readme)

            meta = json.loads(zf.read("metadata.json").decode("utf-8"))
            self.assertEqual(meta["dataset"], "all")
            self.assertEqual(meta["format"], "csv")
            self.assertEqual(len(meta["files"]), 4)
            for item in meta["files"]:
                actual_bytes = zf.read(item["filename"])
                self.assertEqual(len(actual_bytes), item["size_bytes"])
                self.assertEqual(hashlib.sha256(actual_bytes).hexdigest(), item["sha256"])

            cent_raw = zf.read("centralized_stations.csv")
            # 确认 UTF-8 BOM 以兼容 Excel
            self.assertTrue(cent_raw.startswith(b"\xef\xbb\xbf"))
            reader = list(csv.DictReader(io.StringIO(cent_raw.decode("utf-8-sig"))))
            self.assertGreater(len(reader), 1000)
            self.assertNotIn("raw_excerpt", reader[0])
            # 精选无来源示范站（如 zhangbei-wind）不应混入对外台账
            ids = {r["id"] for r in reader}
            self.assertNotIn("zhangbei-wind", ids)
            synced = next(r for r in reader if r["id"] == "nea_license:export-test-1")
            self.assertEqual(synced["coord_precision"], "poi_matched")
            self.assertEqual(synced["capacity_mw"], "300.0")

        # 二次下载相同全量包应直接命中磁盘快照缓存
        r2 = self.client.get("/api/stations/dataset/download?dataset=all&format=csv")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.headers.get("x-dataset-cache"), "HIT")

    def test_filtered_geojson_json_and_jsonl_formats(self) -> None:
        self._register_and_login("analyst@example.com")

        # 1. GeoJSON 过滤：江苏省风电
        r_geo = self.client.get("/api/stations/dataset/download?dataset=centralized&format=geojson&province=江苏&type=wind")
        self.assertEqual(r_geo.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_geo.content)) as zf:
            self.assertEqual(set(zf.namelist()), {"README.md", "metadata.json", "centralized_stations.geojson"})
            fc = json.loads(zf.read("centralized_stations.geojson").decode("utf-8"))
            self.assertEqual(fc["type"], "FeatureCollection")
            self.assertGreater(len(fc["features"]), 0)
            for feat in fc["features"][:20]:
                self.assertEqual(feat["geometry"]["type"], "Point")
                self.assertEqual(feat["properties"]["province"], "江苏省")
                self.assertEqual(feat["properties"]["type"], "wind")

        # 2. JSON：县级分布式台账（含省级基线）
        r_json = self.client.get("/api/stations/dataset/download?dataset=distributed_counties&format=json&province=浙江")
        self.assertEqual(r_json.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_json.content)) as zf:
            self.assertEqual(
                set(zf.namelist()),
                {"README.md", "metadata.json", "distributed_pv_counties.json", "distributed_pv_provinces.json"},
            )
            counties_doc = json.loads(zf.read("distributed_pv_counties.json").decode("utf-8"))
            self.assertGreater(counties_doc["meta"]["count"], 50)
            self.assertTrue(all(r["province"] == "浙江省" for r in counties_doc["records"]))

        # 3. JSONL：分布式有名项目
        r_jsonl = self.client.get("/api/stations/dataset/download?dataset=distributed_projects&format=jsonl&province=山东")
        self.assertEqual(r_jsonl.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_jsonl.content)) as zf:
            lines = [ln for ln in zf.read("distributed_pv_projects.jsonl").decode("utf-8").splitlines() if ln.strip()]
            self.assertGreater(len(lines), 0)
            first = json.loads(lines[0])
            self.assertEqual(first["province"], "山东省")

    def test_api_token_auth_and_daily_quota_limit(self) -> None:
        self._register_and_login("tokenuser@example.com")
        with vpp_store.db() as c:
            uid = int(c.execute("SELECT id FROM users WHERE email=?", ("tokenuser@example.com",)).fetchone()[0])
        tok_info = open_api_store.get_or_create_user_token(uid)
        token = tok_info["token"]

        # 清空 Cookie，改用 Bearer Token 下载
        self.client.cookies.clear()
        with patch.object(dataset_export, "DAILY_DOWNLOAD_LIMIT", 2):
            r1 = self.client.get(
                "/api/stations/dataset/download?dataset=distributed_counties&format=csv&province=北京",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(r1.status_code, 200)

            r2 = self.client.get(
                "/api/stations/dataset/download?dataset=distributed_counties&format=csv&province=上海",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(r2.status_code, 200)

            r3 = self.client.get(
                "/api/stations/dataset/download?dataset=distributed_counties&format=csv&province=天津",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(r3.status_code, 429)
            self.assertIn("已达上限", r3.json().get("detail", ""))

        # 确认下载日志落库
        with stations_store.db() as c:
            rows = c.execute("SELECT auth_via, dataset, format, province FROM dataset_download_logs ORDER BY id ASC").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["auth_via"], "token")
        self.assertEqual(rows[0]["province"], "北京市")

    def test_admin_download_stats_dashboard_endpoint(self) -> None:
        # 1. 未登录返回 401
        r_unauth = self.client.get("/api/admin/stations/dataset-downloads?days=7")
        self.assertEqual(r_unauth.status_code, 401)

        # 2. 普通用户下载两次，但访问后台统计接口返回 403
        self._register_and_login("user-a@example.com")
        self.assertEqual(
            self.client.get("/api/stations/dataset/download?dataset=distributed_counties&format=csv&province=江苏").status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/stations/dataset/download?dataset=centralized&format=geojson&province=浙江&type=wind").status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/admin/stations/dataset-downloads?days=7").status_code, 403)

        # 3. 第二个普通用户下载一次
        self.client.cookies.clear()
        self._register_and_login("user-b@example.com")
        self.assertEqual(
            self.client.get("/api/stations/dataset/download?dataset=distributed_counties&format=json").status_code,
            200,
        )

        # 4. 管理员登录查询看板，验证去重人数=2、总下载=3 及多维聚合结果
        self.client.cookies.clear()
        self._register_and_login(vpp_auth.DEFAULT_ADMIN_EMAILS)
        r_admin = self.client.get("/api/admin/stations/dataset-downloads?days=7&limit=50")
        self.assertEqual(r_admin.status_code, 200, r_admin.text)
        body = r_admin.json()

        self.assertEqual(body["days"], 7)
        self.assertEqual(len(body["daily"]), 7)
        self.assertEqual(body["summary"]["total_downloads"], 3)
        self.assertEqual(body["summary"]["total_unique_users"], 2)
        self.assertEqual(body["summary"]["today_downloads"], 3)
        self.assertEqual(body["summary"]["today_unique_users"], 2)
        self.assertEqual(body["summary"]["period_downloads"], 3)
        self.assertEqual(body["summary"]["period_unique_users"], 2)
        self.assertGreater(body["summary"]["total_bytes"], 0)
        self.assertGreater(body["summary"]["total_rows"], 0)

        self.assertEqual(len(body["top_users"]), 2)
        self.assertEqual(body["top_users"][0]["email"], "user-a@example.com")
        self.assertEqual(body["top_users"][0]["downloads"], 2)
        self.assertEqual(body["top_users"][0]["formats"], ["CSV", "GEOJSON"])
        self.assertEqual(body["top_users"][1]["email"], "user-b@example.com")
        self.assertEqual(body["top_users"][1]["downloads"], 1)

        prov_counts = {p["province"]: p["count"] for p in body["by_province"]}
        self.assertEqual(prov_counts.get("江苏省"), 1)
        self.assertEqual(prov_counts.get("浙江省"), 1)
        self.assertEqual(prov_counts.get("全国全量"), 1)

        self.assertEqual(len(body["recent_logs"]), 3)
        self.assertEqual(body["recent_logs"][0]["email"], "user-b@example.com")
        self.assertEqual(body["recent_logs"][0]["format"], "JSON")


if __name__ == "__main__":
    unittest.main()
