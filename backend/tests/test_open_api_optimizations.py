from __future__ import annotations

import ast
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from app import admin_api, ensemble_china, site_forecast
from app.main import app
from app.open_api import api as open_api_routes
from app.open_api import catalog as open_api_catalog
from app.open_api import cities as open_api_cities
from app.open_api import cli_assets
from app.open_api import energy as open_api_energy
from app.open_api import mcp_server
from app.open_api import service as open_api_service
from app.open_api import store as open_api_store
from app.open_api import weather as open_api_weather
from app.price import store as price_store
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


FAKE_WEATHER_RAW = {
    "latitude": 39.904,
    "longitude": 116.407,
    "elevation": 44.0,
    "timezone": "Asia/Shanghai",
    "hourly": {
        "time": ["2026-12-22T12:00", "2026-12-22T13:00"],
        "temperature_2m": [1.5, 2.0],
        "apparent_temperature": [-2.0, -1.5],
        "relative_humidity_2m": [38, 36],
        "weather_code": [0, 0],
        "wind_speed_10m": [2.5, 2.2],
        "wind_direction_10m": [310, 320],
        "precipitation": [0.0, 0.0],
        "cloud_cover": [5, 10],
        "surface_pressure": [1025.0, 1024.8],
        "shortwave_radiation": [410.0, 390.0],
    },
    "daily": {
        "time": ["2026-12-22"],
        "weather_code": [0],
        "temperature_2m_max": [4.0],
        "temperature_2m_min": [-5.0],
        "precipitation_sum": [0.0],
        "wind_speed_10m_max": [4.0],
        "wind_gusts_10m_max": [7.5],
        "sunrise": ["2026-12-22T07:32"],
        "sunset": ["2026-12-22T16:53"],
    },
}


class BatchABCOptimizationsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        self.key_info = {"id": 1, "user_id": 7, "name": "default"}
        open_api_service._CACHE.clear()
        open_api_service._INFLIGHT.clear()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._disk_patch = patch.object(
            open_api_service,
            "_archive_disk_cache_dir",
            return_value=Path(self._tmp_dir.name) / "archive_cache",
        )
        self._disk_patch.start()

    def tearDown(self) -> None:
        self._disk_patch.stop()
        self._tmp_dir.cleanup()
        open_api_service._CACHE.clear()
        open_api_service._INFLIGHT.clear()

    # ── Batch A: City disambiguation, aliases, hours=0, elevation 100pts, OpenAPI ──

    def test_ethnic_autonomous_counties_and_subareas_resolve_cleanly(self) -> None:
        cases = [
            ("秀山土家族苗族自治县", "秀山"),
            ("酉阳土家族苗族自治县", "酉阳"),
            ("石柱土家族自治县", "石柱"),
            ("乳源瑶族自治县", "乳源"),
            ("北京城区", "北京"),
            ("亦庄", "大兴"),
        ]
        for query, expected_substr in cases:
            hits = open_api_cities.search_cities(query, limit=3)
            self.assertTrue(hits, f"expected match for {query}")
            self.assertIn(expected_substr, hits[0]["name"] + hits[0]["display_name"], f"wrong top match for {query}: {hits[0]}")

    def test_cities_empty_query_returns_popular_and_keyword_alias_works(self) -> None:
        r_empty = self.client.get("/api/v1/meteo/cities")
        self.assertEqual(r_empty.status_code, 200)
        self.assertGreaterEqual(r_empty.json()["count"], 5)

        r_kw = self.client.get("/api/v1/meteo/cities", params={"keyword": "杭州", "limit": 3})
        self.assertEqual(r_kw.status_code, 200)
        self.assertGreaterEqual(r_kw.json()["count"], 1)
        self.assertIn("杭州", r_kw.json()["cities"][0]["display_name"])

    def test_weather_hours_zero_and_lat_lon_aliases(self) -> None:
        with patch.object(
            open_api_routes.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
        ), patch.object(
            open_api_routes.store, "record_usage"
        ), patch.object(
            open_api_weather, "fetch_open_meteo_forecast", new=AsyncMock(return_value=(FAKE_WEATHER_RAW, True, "mock"))
        ), patch.object(
            open_api_weather, "get_warnings_for_location", new=AsyncMock(return_value=[])
        ):
            resp = self.client.get(
                "/api/v1/meteo/weather",
                params={"city": "北京", "days": 7, "hours": 0},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["hourly"], [])
            self.assertTrue(body["daily"])
            self.assertIn("temp", body["now"])

            resp_ll = self.client.get(
                "/api/v1/meteo/weather",
                params={"lat": "39.904", "lon": "116.407", "days": 3, "hours": 0},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            self.assertEqual(resp_ll.status_code, 200)

    def test_model_aliases_and_forecast_archive_param_aliases(self) -> None:
        self.assertEqual(
            open_api_catalog.normalize_models("aifs_025,cma_grapes,ecmwf_ifs,gfs025"),
            ["ecmwf_aifs025_single", "cma_grapes_global", "ecmwf_ifs025", "gfs_global"],
        )
        captured_fc: dict[str, object] = {}
        captured_arc: dict[str, object] = {}

        async def fake_fc(**kw):
            captured_fc.update(kw)
            return {"hourly": {"time": []}}, True, "mock-fc"

        async def fake_arc(**kw):
            captured_arc.update(kw)
            return {"hourly": {"time": []}}, True, "mock-arc"

        with patch.object(
            open_api_routes.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
        ), patch.object(
            open_api_routes.store, "record_usage"
        ), patch.object(
            open_api_routes, "fetch_open_meteo_forecast", new=AsyncMock(side_effect=fake_fc)
        ), patch.object(
            open_api_routes, "fetch_archive", new=AsyncMock(side_effect=fake_arc)
        ):
            r_fc = self.client.get(
                "/api/v1/meteo/forecast",
                params={"lat": "31.98", "lon": "121.09", "model": "aifs_025", "days": 5},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            self.assertEqual(r_fc.status_code, 200)
            self.assertEqual(captured_fc["latitude"], "31.98")
            self.assertEqual(captured_fc["models"], "aifs_025")
            self.assertEqual(captured_fc["forecast_days"], 5)

            r_arc = self.client.get(
                "/api/v1/meteo/archive",
                params={"lat": "31.23", "lon": "121.47", "start": "2025-01-01", "end": "2025-01-05"},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            self.assertEqual(r_arc.status_code, 200)
            self.assertEqual(captured_arc["start_date"], "2025-01-01")
            self.assertEqual(captured_arc["end_date"], "2025-01-05")

    def test_elevation_supports_up_to_100_batch_points(self) -> None:
        lats = ",".join(f"{29.7 + i * 0.001:.4f}" for i in range(35))
        lons = ",".join(f"{121.1 + i * 0.001:.4f}" for i in range(35))
        fake_client = MagicMock()
        fake_client.get = AsyncMock(return_value=httpx.Response(200, json={"elevation": [100.0] * 35}))
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            data, hit, summary = asyncio.run(open_api_service.fetch_elevation(latitude=lats, longitude=lons))
        self.assertFalse(hit)
        self.assertEqual(len(data["elevation"]), 35)
        self.assertIn("+34", summary)

    def test_openapi_schema_and_swagger_docs_exposed_under_api(self) -> None:
        r1 = self.client.get("/api/openapi.json")
        self.assertEqual(r1.status_code, 200)
        paths = r1.json().get("paths") or {}
        self.assertIn("/api/v1/meteo/spot-price", paths)
        self.assertIn("/api/v1/meteo/power-forecast", paths)

        r2 = self.client.get("/api/v1/openapi.json")
        self.assertEqual(r2.status_code, 200)
        r3 = self.client.get("/api/docs")
        self.assertEqual(r3.status_code, 200)

    # ── Batch B: S3 backoff, ERA5 chunking + disk cache ──

    def test_ensemble_s3_retries_503_with_backoff(self) -> None:
        responses = [
            httpx.Response(503, text="SlowDown"),
            httpx.Response(503, text="SlowDown"),
            httpx.Response(200, content=b"ok-bytes"),
        ]
        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=responses)
        with patch.object(ensemble_china.asyncio, "sleep", new=AsyncMock()):
            resp = asyncio.run(ensemble_china._s3_get_with_retry(fake_client, "https://example.test/grib"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"ok-bytes")
        self.assertEqual(fake_client.get.call_count, 3)

        req = httpx.Request("GET", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/20261231/00z/ifs/0p25/enfo/test.grib2")
        err_503 = httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))
        msg = ensemble_china._format_sync_error(err_503, step=90)
        self.assertIn("step 90h", msg)
        self.assertIn("503", msg)
        self.assertNotIn("mozilla.org", msg)
        self.assertNotIn("amazonaws.com", msg)

    def test_archive_parallel_chunks_merge_and_persist_to_disk_cache(self) -> None:
        calls: list[tuple[str, str]] = []

        async def fake_get(url: str, params: dict, timeout: httpx.Timeout):
            calls.append((params["start_date"], params["end_date"]))
            # Generate 24 hours per chunk so disk cache persists it
            s = params["start_date"]
            times = [f"{s}T{h:02d}:00" for h in range(24)]
            return httpx.Response(
                200,
                json={"latitude": 35.0, "longitude": 111.0, "hourly": {"time": times, "temperature_2m": [10.0] * 24}},
            )

        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=fake_get)
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            data1, hit1, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=35.037,
                    longitude=110.997,
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                    models="era5_seamless",
                )
            )
        self.assertFalse(hit1)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(data1["hourly"]["time"]), 96)

        # Clear memory cache and verify persistent disk cache hits without upstream call
        open_api_service._CACHE.clear()
        fake_client.get.reset_mock()
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            data2, hit2, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=35.037,
                    longitude=110.997,
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                    models="era5_seamless",
                )
            )
        self.assertTrue(hit2)
        self.assertEqual(fake_client.get.call_count, 0)
        self.assertEqual(len(data2["hourly"]["time"]), 96)

    # ── Batch C: Spot Price, Stations, Power Forecast REST + MCP + CLI ──

    def test_spot_price_rest_and_mcp(self) -> None:
        orig_root = price_store.ROOT
        try:
            price_store.ROOT = Path(self._tmp_dir.name) / "price_db"
            price_store.initialize()
            price_store.save_curve(
                "JS",
                "2026-12-21",
                [
                    {"slot_end": 60, "raw_time": "01:00", "day_ahead": 220.0, "real_time": 210.0},
                    {"slot_end": 720, "raw_time": "12:00", "day_ahead": 150.0, "real_time": 140.0},
                    {"slot_end": 1140, "raw_time": "19:00", "day_ahead": 480.0, "real_time": 510.0},
                ],
                "2026-12-21T08:00:00+08:00",
            )
            price_store.save_averages(
                "2026-12-21",
                "day_ahead",
                [
                    {
                        "area_code": "JS",
                        "area_name": "江苏",
                        "average_price": 283.33,
                        "solar_mechanism_price": None,
                        "wind_mechanism_price": None,
                        "market_reference_price": None,
                    }
                ],
                "2026-12-21T08:00:00+08:00",
            )

            # 写入次日仅含机制电价（average_price=None）的空行，验证不传 date 时仍优先返回有真实曲线的 2026-12-21
            price_store.save_averages(
                "2026-12-22",
                "day_ahead",
                [
                    {
                        "area_code": "JS",
                        "area_name": "江苏",
                        "average_price": None,
                        "solar_mechanism_price": 340.0,
                        "wind_mechanism_price": 360.0,
                        "market_reference_price": None,
                    }
                ],
                "2026-12-22T01:00:00+08:00",
            )

            r_dates = self.client.get("/api/v1/meteo/spot-price/dates")
            self.assertEqual(r_dates.status_code, 200)
            self.assertEqual(r_dates.json()["latest_date"], "2026-12-21")

            with patch.object(
                open_api_routes.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
            ), patch.object(
                open_api_routes.store, "record_usage"
            ), patch.object(
                mcp_server.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
            ), patch.object(
                mcp_server.store, "record_usage"
            ):
                r_default = self.client.get(
                    "/api/v1/meteo/spot-price",
                    params={"province": "江苏"},
                    headers={"Authorization": "Bearer qc_live_test"},
                )
                self.assertEqual(r_default.status_code, 200)
                self.assertEqual(r_default.json()["date"], "2026-12-21")
                self.assertEqual(r_default.json()["provinces"][0]["points"], 3)

                r_sp = self.client.get(
                    "/api/v1/meteo/spot-price",
                    params={"province": "江苏", "date": "2026-12-21"},
                    headers={"Authorization": "Bearer qc_live_test"},
                )
                self.assertEqual(r_sp.status_code, 200)
                sp = r_sp.json()
                self.assertEqual(sp["province_count"], 1)
                self.assertEqual(sp["provinces"][0]["summary"]["day_ahead_spread"], 330.0)
                self.assertEqual(sp["provinces"][0]["summary"]["day_ahead_peak_time"], "19:00")

                r_404 = self.client.get(
                    "/api/v1/meteo/spot-price",
                    params={"province": "火星省", "date": "2026-12-21"},
                    headers={"Authorization": "Bearer qc_live_test"},
                )
                self.assertEqual(r_404.status_code, 404)

                r_mcp = self.client.post(
                    "/api/mcp",
                    headers={"Authorization": "Bearer qc_live_test"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 9,
                        "method": "tools/call",
                        "params": {"name": "get_spot_price", "arguments": {"province": "江苏", "date": "2026-12-21"}},
                    },
                )
                self.assertEqual(r_mcp.status_code, 200)
                res = r_mcp.json()["result"]
                self.assertFalse(res["isError"])
                parsed = json.loads(res["content"][0]["text"])
                self.assertEqual(parsed["provinces"][0]["area_code"], "JS")
        finally:
            price_store.ROOT = orig_root

    def test_stations_and_power_forecast_rest_and_mcp(self) -> None:
        r_st = self.client.get("/api/v1/meteo/stations", params={"q": "张北", "limit": 5})
        self.assertEqual(r_st.status_code, 200)
        self.assertGreaterEqual(r_st.json()["total"], 1)

        fake_outlook = {
            "generated_at": "2026-12-22T06:00:00+00:00",
            "hours": 24,
            "station_count": 17842,
            "models": [{"id": "ifs", "name": "ECMWF IFS"}],
            "totals": {"capacity_kw": 500000000.0, "current_kw": 120000000.0, "peak_kw": 180000000.0, "next_ramp_kw": 5000000.0, "confidence": 88, "series": []},
            "alerts": [{"region": "西北", "message": "西北区域预计上升 5000 MW", "time": "2026-12-22T15:00"}],
            "regions": [{"region": "西北", "station_count": 3000, "capacity_kw": 120000000.0, "series": []}],
        }
        with patch.object(
            open_api_routes.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
        ), patch.object(
            open_api_routes.store, "record_usage"
        ), patch.object(
            mcp_server.store, "verify_and_consume_token", return_value=(self.key_info, "", 200, {})
        ), patch.object(
            mcp_server.store, "record_usage"
        ), patch.object(
            site_forecast, "power_outlook", new=AsyncMock(return_value=fake_outlook)
        ):
            r_pf = self.client.get(
                "/api/v1/meteo/power-forecast",
                params={"region": "西北", "hours": 24},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            self.assertEqual(r_pf.status_code, 200)
            body = r_pf.json()
            self.assertEqual(body["mode"], "regional_outlook")
            self.assertEqual(body["totals"]["capacity_mw"], 500000.0)
            self.assertEqual(len(body["regions"]), 1)

            r_mcp = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "get_power_forecast", "arguments": {"region": "西北", "hours": 24}},
                },
            )
            self.assertEqual(r_mcp.status_code, 200)
            res = r_mcp.json()["result"]
            self.assertFalse(res["isError"])
            parsed = json.loads(res["content"][0]["text"])
            self.assertEqual(parsed["mode"], "regional_outlook")

    def test_cli_script_parses_and_contains_new_subcommands(self) -> None:
        script = cli_assets.render_cli_script("https://meteo.weishenai.cn")
        ast.parse(script)
        for token in ("spot-price", "stations", "power-forecast", "_merge_hourly_parts"):
            self.assertIn(token, script)

    def test_token_soft_rate_limit_rpm_daily_and_admin_exempt(self) -> None:
        orig_root = vpp_store.ROOT
        orig_soft_rpm = open_api_store.SOFT_RPM_LIMIT
        orig_soft_daily = open_api_store.SOFT_DAILY_LIMIT
        open_api_store.reset_rate_limit_state()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                vpp_store.ROOT = Path(tmp)
                open_api_store._initialized.clear()
                admin_api._initialized.clear()
                vpp_store.initialize()
                open_api_store.initialize()

                # 创建普通用户和管理员用户
                with vpp_store.db() as c:
                    uid = c.execute(
                        "INSERT INTO users(email,password_hash,model,created_at) VALUES(?,?,?,?)",
                        ("user1@example.com", vpp_auth.hash_password("pass1234"), vpp_store.DEFAULT_MODEL, "2026-12-22T00:00:00+00:00"),
                    ).lastrowid
                    admin_email = sorted(vpp_auth.admin_emails())[0]
                    aid = c.execute(
                        "INSERT INTO users(email,password_hash,model,created_at) VALUES(?,?,?,?)",
                        (admin_email, vpp_auth.hash_password("pass1234"), vpp_store.DEFAULT_MODEL, "2026-12-22T00:00:00+00:00"),
                    ).lastrowid

                # 设置较小的软限额方便单测验证 RPM 与日上限
                open_api_store.SOFT_RPM_LIMIT = 2
                open_api_store.SOFT_DAILY_LIMIT = 3
                tok_user = open_api_store.get_or_create_user_token(uid)["token"]
                tok_admin = open_api_store.get_or_create_user_token(aid)["token"]

                # 普通用户第 1、2 次放行，第 3 次触发 RPM 429
                k1, _, st1, h1 = open_api_store.verify_and_consume_token(tok_user)
                self.assertEqual(st1, 200)
                self.assertIsNotNone(k1)
                self.assertEqual(h1.get("X-RateLimit-Limit-Minute"), "2")
                self.assertEqual(h1.get("X-RateLimit-Remaining-Minute"), "1")

                _, _, st2, _ = open_api_store.verify_and_consume_token(tok_user)
                self.assertEqual(st2, 200)

                k3, err3, st3, h3 = open_api_store.verify_and_consume_token(tok_user)
                self.assertIsNone(k3)
                self.assertEqual(st3, 429)
                self.assertIn("防刷保护", err3 or "")
                self.assertIn("Retry-After", h3)

                # 清空分钟桶后测试日限额（此前已用 2 次，第 3 次成功，第 4 次触发日限额 429）
                open_api_store._rpm_buckets.clear()
                _, _, st_ok, _ = open_api_store.verify_and_consume_token(tok_user)
                self.assertEqual(st_ok, 200)
                _, err_day, st_day, h_day = open_api_store.verify_and_consume_token(tok_user)
                self.assertEqual(st_day, 429)
                self.assertIn("软性限额", err_day or "")
                self.assertEqual(h_day.get("X-RateLimit-Remaining-Day"), "0")

                # 管理员免软限流
                for _ in range(5):
                    ka, _, sta, _ = open_api_store.verify_and_consume_token(tok_admin)
                    self.assertEqual(sta, 200)
                    self.assertIsNotNone(ka)
        finally:
            vpp_store.ROOT = orig_root
            open_api_store.SOFT_RPM_LIMIT = orig_soft_rpm
            open_api_store.SOFT_DAILY_LIMIT = orig_soft_daily
            open_api_store._initialized.clear()
            open_api_store.reset_rate_limit_state()

    def test_internal_site_forecast_rate_limit_and_retired_satellite_410(self) -> None:
        # 1. 已下线的极轨卫星路径返回可缓存的 410 Gone
        r_gone = self.client.get("/api/satellites/metop-c")
        self.assertEqual(r_gone.status_code, 410)
        self.assertIn("max-age=86400", r_gone.headers.get("cache-control", ""))

        # 2. 内部 /api/site-forecast 对匿名 IP 做轻量防刷限流
        open_api_store.reset_rate_limit_state()
        fake_resp = {"station": {"id": "zhangbei-wind"}, "model": "gfs", "hourly": [], "days": []}
        try:
            with patch("app.main.site_forecast", new=AsyncMock(return_value=fake_resp)):
                last_status = 200
                last_body = {}
                for _ in range(32):
                    r = self.client.get(
                        "/api/site-forecast",
                        params={"station_id": "zhangbei-wind", "model": "gfs"},
                        headers={"X-Real-IP": "198.51.100.77"},
                    )
                    last_status = r.status_code
                    last_body = r.json()
                    if r.status_code == 429:
                        break
                self.assertEqual(last_status, 429)
                self.assertIn("/api/v1/meteo/power-forecast", last_body.get("detail", ""))
        finally:
            open_api_store.reset_rate_limit_state()

    def test_admin_reset_user_password(self) -> None:
        orig_root = vpp_store.ROOT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                vpp_store.ROOT = Path(tmp)
                open_api_store._initialized.clear()
                admin_api._initialized.clear()
                vpp_auth._failures.clear()
                vpp_auth._signups.clear()
                vpp_store.initialize()

                admin_email = sorted(vpp_auth.admin_emails())[0]
                client = TestClient(app)

                # 注册普通用户并拿到其 user_id
                r_reg = client.post("/api/auth/register", json={"email": "victim@example.com", "password": "oldpassword1"})
                self.assertEqual(r_reg.status_code, 200)
                with vpp_store.db() as c:
                    uid = c.execute("SELECT id FROM users WHERE email='victim@example.com'").fetchone()[0]

                # 普通用户无权重置密码 -> 403
                r_forbid = client.post(f"/api/admin/users/{uid}/reset-password", json={})
                self.assertEqual(r_forbid.status_code, 403)

                # 注册并以管理员登录
                client.post("/api/auth/logout")
                r_areg = client.post("/api/auth/register", json={"email": admin_email, "password": "adminpassword1"})
                self.assertEqual(r_areg.status_code, 200)

                # 密码过短 -> 422
                r_short = client.post(f"/api/admin/users/{uid}/reset-password", json={"password": "short"})
                self.assertEqual(r_short.status_code, 422)

                # 自动生成临时密码并清空原会话
                r_reset = client.post(f"/api/admin/users/{uid}/reset-password", json={})
                self.assertEqual(r_reset.status_code, 200)
                data = r_reset.json()
                temp_pwd = data["temporary_password"]
                self.assertEqual(len(temp_pwd), 12)
                self.assertTrue(data["sessions_cleared"])

                # 用旧密码登录失败，用新临时密码登录成功
                client.post("/api/auth/logout")
                r_old = client.post("/api/auth/login", json={"email": "victim@example.com", "password": "oldpassword1"})
                self.assertEqual(r_old.status_code, 401)
                r_new = client.post("/api/auth/login", json={"email": "victim@example.com", "password": temp_pwd})
                self.assertEqual(r_new.status_code, 200)

                # 管理员单用户调整配额（自定义 -> 不限流 -> 恢复默认）
                client.post("/api/auth/logout")
                client.post("/api/auth/login", json={"email": admin_email, "password": "adminpassword1"})
                r_q = client.post(f"/api/admin/users/{uid}/quota", json={"rpm_limit": 300, "daily_limit": 50000})
                self.assertEqual(r_q.status_code, 200)
                self.assertEqual(r_q.json()["effective_rpm_limit"], 300)
                self.assertEqual(r_q.json()["effective_daily_limit"], 50000)

                r_unlim = client.post(f"/api/admin/users/{uid}/quota", json={"rpm_limit": -1, "daily_limit": -1})
                self.assertEqual(r_unlim.status_code, 200)
                self.assertEqual(r_unlim.json()["effective_rpm_limit"], 0)
                self.assertEqual(r_unlim.json()["effective_daily_limit"], 0)

                r_list = client.get("/api/admin/users", params={"q": "victim@example.com"})
                self.assertEqual(r_list.status_code, 200)
                self.assertEqual(r_list.json()["items"][0]["rpm_limit"], -1)
                self.assertEqual(r_list.json()["items"][0]["effective_daily_limit"], 0)

                # 恢复系统默认 -> 生效日限额为 200,000
                r_def = client.post(f"/api/admin/users/{uid}/quota", json={"rpm_limit": 0, "daily_limit": 0})
                self.assertEqual(r_def.status_code, 200)
                self.assertEqual(r_def.json()["effective_daily_limit"], open_api_store.SOFT_DAILY_LIMIT)
                self.assertEqual(r_def.json()["effective_daily_limit"], 200000)
        finally:
            vpp_store.ROOT = orig_root
            open_api_store._initialized.clear()
            admin_api._initialized.clear()

    def test_default_daily_quota_200k_and_legacy_migration(self) -> None:
        self.assertEqual(open_api_store.DEFAULT_DAILY_LIMIT, 200000)
        self.assertEqual(open_api_store.SOFT_DAILY_LIMIT, 200000)
        orig_root = vpp_store.ROOT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                vpp_store.ROOT = Path(tmp)
                open_api_store._initialized.clear()
                vpp_store.initialize()
                open_api_store.initialize()

                # 模拟历史遗留 Token：10000 旧默认、2000 早期默认、50000 管理员自定义、-1 白名单
                with vpp_store.db() as c:
                    c.execute("DELETE FROM meta WHERE key='open_api_daily_limit_migration'")
                    users = []
                    for email in ("u10k@example.com", "u2k@example.com", "ucustom@example.com", "uunlim@example.com"):
                        uid = c.execute(
                            "INSERT INTO users(email,password_hash,model,created_at) VALUES(?,?,?,?)",
                            (email, vpp_auth.hash_password("pass1234"), vpp_store.DEFAULT_MODEL, "2026-12-22T00:00:00+00:00"),
                        ).lastrowid
                        users.append(uid)
                    cases = [
                        (users[0], "h10k", 120, 10000),
                        (users[1], "h2k", 60, 2000),
                        (users[2], "hcust", 300, 50000),
                        (users[3], "hunlim", -1, -1),
                    ]
                    for uid, h, rpm, daily in cases:
                        c.execute(
                            """
                            INSERT INTO api_keys(user_id, name, key_prefix, key_suffix, key_hash, key_plain, status, rpm_limit, daily_limit, created_at)
                            VALUES (?, '专属 Token', 'qc_live_test', '1234', ?, ?, 'active', ?, ?, '2026-12-22T00:00:00+00:00')
                            """,
                            (uid, open_api_store.hash_token(h), h, rpm, daily),
                        )

                # 重新触发 initialize 执行一次性迁移
                open_api_store._initialized.clear()
                open_api_store.initialize()

                with vpp_store.db() as c:
                    rows = {
                        r["user_id"]: (r["rpm_limit"], r["daily_limit"])
                        for r in c.execute("SELECT user_id, rpm_limit, daily_limit FROM api_keys").fetchall()
                    }
                self.assertEqual(rows[users[0]], (0, 0))
                self.assertEqual(rows[users[1]], (0, 0))
                self.assertEqual(rows[users[2]], (300, 50000))
                self.assertEqual(rows[users[3]], (-1, -1))

                # 校验生效配额：旧默认用户已升级到 200,000/日
                self.assertEqual(open_api_store.user_dashboard(users[0])["summary"]["daily_limit"], 200000)
                self.assertEqual(open_api_store.user_dashboard(users[1])["summary"]["daily_limit"], 200000)
                self.assertEqual(open_api_store.user_dashboard(users[2])["summary"]["daily_limit"], 50000)
                self.assertEqual(open_api_store.user_dashboard(users[3])["summary"]["daily_limit"], 0)
        finally:
            vpp_store.ROOT = orig_root
            open_api_store._initialized.clear()

    def test_city_fuzzy_search_punctuation_aliases_and_hierarchical_fallback(self) -> None:
        # 点号/斜杠分隔与撤区并区历史别名、层级地址兜底
        cases = [
            ("重庆.九龙坡", "九龙坡"),
            ("广东/深圳", "深圳"),
            ("塘沽", "滨海新区"),
            ("塘沽区", "滨海新区"),
            ("天津市滨海新区塘沽", "滨海新区"),
            ("北京市海淀区中关村", "海淀"),
        ]
        for query, expected_substr in cases:
            hits = open_api_cities.search_cities(query, limit=3)
            self.assertTrue(hits, f"expected match for {query}")
            self.assertIn(expected_substr, hits[0]["name"] + hits[0]["display_name"], f"wrong match for {query}: {hits[0]}")

        # 纯非行政商业 POI 或无效参数继续保持空结果，不误匹配
        for bad_query in ("万菱汇", "太古汇", "地中海国际酒店", "--help"):
            self.assertEqual(open_api_cities.search_cities(bad_query, limit=3), [], f"should not match {bad_query}")

    def test_public_endpoints_anti_scraping_limits_and_stations_offset_cap(self) -> None:
        open_api_store.reset_rate_limit_state()
        try:
            # 1. 匿名深翻页 /api/v1/meteo/stations?offset=600 -> 403 并引导至数据集下载
            r_deep = self.client.get(
                "/api/v1/meteo/stations",
                params={"limit": 10, "offset": 600},
                headers={"X-Real-IP": "198.51.100.88"},
            )
            self.assertEqual(r_deep.status_code, 403)
            self.assertIn("/api/stations/dataset/download", r_deep.json().get("detail", ""))

            # 2. 携带有效 Token 时放行深翻页
            with patch.object(
                open_api_routes.store,
                "identify_token_actor",
                return_value={"user_id": 9, "email": "dev@example.com", "is_admin": False},
            ):
                r_auth = self.client.get(
                    "/api/v1/meteo/stations",
                    params={"limit": 5, "offset": 600},
                    headers={"Authorization": "Bearer qc_live_valid", "X-Real-IP": "198.51.100.88"},
                )
                self.assertEqual(r_auth.status_code, 200)

            # 3. 匿名高频遍历 /api/distributed-pv/projects 触发 429
            with patch("app.stations.distributed_pv.get_projects", return_value={"total": 0, "items": []}):
                last_code = 200
                last_msg = ""
                for _ in range(28):
                    r_dpv = self.client.get(
                        "/api/distributed-pv/projects",
                        params={"province": "浙江省", "limit": 10},
                        headers={"X-Real-IP": "198.51.100.89"},
                    )
                    last_code = r_dpv.status_code
                    if last_code == 429:
                        last_msg = r_dpv.json().get("detail", "")
                        break
                self.assertEqual(last_code, 429)
                self.assertIn("/api/stations/dataset/download", last_msg)

            # 4. 匿名高频遍历 /api/price/nexus 触发 429 并引导至 Token 接口
            with patch("app.price.nexus.province_nexus", new=AsyncMock(return_value={"ok": True})):
                last_code = 200
                last_msg = ""
                for _ in range(28):
                    r_nx = self.client.get(
                        "/api/price/nexus",
                        params={"area_code": "320000000000"},
                        headers={"X-Real-IP": "198.51.100.90"},
                    )
                    last_code = r_nx.status_code
                    if last_code == 429:
                        last_msg = r_nx.json().get("detail", "")
                        break
                self.assertEqual(last_code, 429)
                self.assertIn("/api/v1/meteo/spot-price", last_msg)

            # 5. 匿名高频遍历 /api/price/day 触发 429 并引导至 Token 接口
            last_code = 200
            last_msg = ""
            for _ in range(33):
                r_day = self.client.get(
                    "/api/price/day",
                    headers={"X-Real-IP": "198.51.100.91"},
                )
                last_code = r_day.status_code
                if last_code == 429:
                    last_msg = r_day.json().get("detail", "")
                    break
            self.assertEqual(last_code, 429)
            self.assertIn("/api/v1/meteo/spot-price", last_msg)
        finally:
            open_api_store.reset_rate_limit_state()

    def test_ensemble_partial_sync_promotion_guard_and_fallback_run(self) -> None:
        import numpy as np

        # 新批次仅有晚于 24h 的 4 个时次，在已有旧起报时不得提前切换 active_run
        self.assertFalse(ensemble_china._should_promote_run([48, 51, 90, 96], has_existing_other=True))
        self.assertTrue(
            ensemble_china._should_promote_run(
                [0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 36, 39, 42, 45],
                has_existing_other=True,
            )
        )

        # 当 active_run 缺少 <=24h 时次时，query_point_ensemble 自动回退到磁盘上的完整旧批次，避免 503
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_dir = root / "20261228_00z"
            new_dir = root / "20261228_12z"
            old_dir.mkdir(parents=True)
            new_dir.mkdir(parents=True)

            cube = np.zeros((4, ensemble_china.N_MEMBERS, ensemble_china.N_LAT, ensemble_china.N_LON), dtype=np.float16)
            cube[0] = 12.0  # 2m temp
            cube[1] = 6.5   # 100m wind
            for s in (0, 3, 6, 9):
                np.save(old_dir / f"step_{s:03d}.npy", cube)
            # 新批次仅有 step_048（超出 forecast_days=1 的 24h 窗口）
            np.save(new_dir / "step_048.npy", cube)
            (root / "status.json").write_text(
                json.dumps({"active_run": "20261228_12z", "ready_steps": 1, "steps": [48]}),
                encoding="utf-8",
            )

            with patch.object(ensemble_china, "_root_dir", return_value=root):
                res = ensemble_china.query_point_ensemble(
                    latitude=36.0,
                    longitude=117.0,
                    variables=["temperature_2m", "wind_speed_100m"],
                    forecast_days=1,
                )
            self.assertEqual(res["run_time"], "2026-12-28T00:00:00+00:00")
            self.assertEqual(res["ready_steps"], 4)

    def test_cross_ip_script_ua_scraping_guard_and_anonymous_dpv_limit_cap(self) -> None:
        open_api_store.reset_rate_limit_state()
        try:
            # 1. 匿名请求 distributed-pv/projects?limit=300 返回 403，前端合法的 limit=150 放行
            with patch("app.stations.distributed_pv.get_projects", return_value={"total": 0, "items": []}):
                r_over = self.client.get(
                    "/api/distributed-pv/projects",
                    params={"province": "浙江省", "limit": 300},
                    headers={"X-Real-IP": "198.51.100.101"},
                )
                self.assertEqual(r_over.status_code, 403)
                self.assertIn("/api/stations/dataset/download", r_over.json().get("detail", ""))

                r_ok = self.client.get(
                    "/api/distributed-pv/projects",
                    params={"province": "浙江省", "limit": 150},
                    headers={"X-Real-IP": "198.51.100.102"},
                )
                self.assertEqual(r_ok.status_code, 200)

                # 持有效 Token 时允许 limit=300
                with patch.object(
                    open_api_store,
                    "identify_token_actor",
                    return_value={"user_id": 19, "email": "dev@example.com", "is_admin": False},
                ):
                    r_auth = self.client.get(
                        "/api/distributed-pv/projects",
                        params={"province": "浙江省", "limit": 300},
                        headers={"Authorization": "Bearer qc_live_ok", "X-Real-IP": "198.51.100.103"},
                    )
                    self.assertEqual(r_auth.status_code, 200)

                # 2. 代理池轮换不同 IP 但使用非浏览器脚本 UA（如 QingchuanClient/1.0），跨 IP 共享匿名脚本配额触发 429
                blocked = False
                for i in range(15):
                    r_scrape = self.client.get(
                        "/api/distributed-pv/projects",
                        params={"province": "浙江省", "limit": 80},
                        headers={
                            "X-Real-IP": f"198.51.101.{i + 1}",
                            "User-Agent": "QingchuanClient/1.0",
                        },
                    )
                    if r_scrape.status_code == 429:
                        blocked = True
                        self.assertIn("/api/stations/dataset/download", r_scrape.json().get("detail", ""))
                        break
                self.assertTrue(blocked, "跨 IP 轮换的匿名脚本 UA 应在 10 RPM 内被拦截")

                # 3. 真实浏览器 UA 跨不同 IP 访问互不影响
                chrome_ua = (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
                )
                for i in range(12):
                    r_browser = self.client.get(
                        "/api/distributed-pv/projects",
                        params={"province": "江苏省", "limit": 80},
                        headers={"X-Real-IP": f"198.51.102.{i + 1}", "User-Agent": chrome_ua},
                    )
                    self.assertEqual(r_browser.status_code, 200)

                # 4. 已鉴权用户即使使用自定义 UA 也不受匿名脚本桶限制
                with patch.object(
                    open_api_store,
                    "identify_token_actor",
                    return_value={"user_id": 21, "email": "pro@example.com", "is_admin": False},
                ):
                    r_tok_script = self.client.get(
                        "/api/distributed-pv/projects",
                        params={"province": "江苏省", "limit": 80},
                        headers={
                            "Authorization": "Bearer qc_live_pro",
                            "X-Real-IP": "198.51.103.1",
                            "User-Agent": "QingchuanClient/1.0",
                        },
                    )
                    self.assertEqual(r_tok_script.status_code, 200)
        finally:
            open_api_store.reset_rate_limit_state()


if __name__ == "__main__":
    unittest.main()
