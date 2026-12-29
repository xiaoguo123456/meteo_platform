from __future__ import annotations

import ast
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.open_api import api as open_api_routes
from app.open_api import cli_assets
from app.open_api import service as open_api_service


class OpenApiArchiveOptimizationTests(unittest.TestCase):
    def setUp(self) -> None:
        open_api_service._CACHE.clear()
        open_api_service._INFLIGHT.clear()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._disk_patch = patch.object(
            open_api_service,
            "_archive_disk_cache_dir",
            return_value=Path(self._tmp_dir.name),
        )
        self._disk_patch.start()

    def tearDown(self) -> None:
        self._disk_patch.stop()
        self._tmp_dir.cleanup()
        open_api_service._CACHE.clear()
        open_api_service._INFLIGHT.clear()

    def test_archive_date_validation_and_span_limit(self) -> None:
        with self.assertRaises(open_api_service.OpenApiError) as ctx_bad:
            asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2026-02-30",
                    end_date="2026-03-01",
                )
            )
        self.assertEqual(ctx_bad.exception.status_code, 400)

        with self.assertRaises(open_api_service.OpenApiError) as ctx_order:
            asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2026-12-10",
                    end_date="2026-12-01",
                )
            )
        self.assertEqual(ctx_order.exception.status_code, 400)

        with self.assertRaises(open_api_service.OpenApiError) as ctx_span:
            asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2024-01-01",
                    end_date="2025-01-01",
                )
            )
        self.assertEqual(ctx_span.exception.status_code, 400)
        self.assertIn("366", ctx_span.exception.message)

    def test_archive_uses_60s_read_timeout_and_allows_leap_year(self) -> None:
        captured: dict[str, object] = {}

        async def fake_get(url: str, params: dict, timeout: httpx.Timeout):
            captured["url"] = url
            captured["params"] = params
            captured["timeout"] = timeout
            return httpx.Response(200, json={"hourly": {"time": ["2024-01-01T00:00"]}})

        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=fake_get)
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            data, cache_hit, summary = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.127908,
                    longitude=116.514971,
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                    models="era5_seamless",
                )
            )

        self.assertFalse(cache_hit)
        self.assertIn("hourly", data)
        self.assertIn("2024-01-01~2024-12-31", summary)
        self.assertIn("era5_seamless", summary)
        timeout = captured["timeout"]
        self.assertIsInstance(timeout, httpx.Timeout)
        self.assertEqual(timeout.read, 60.0)
        self.assertEqual(timeout.connect, 8.0)

    def test_remote_protocol_error_retries_once(self) -> None:
        calls = 0

        async def fake_get(url: str, params: dict, timeout: httpx.Timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            return httpx.Response(200, json={"hourly": {"time": []}})

        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=fake_get)
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            data, cache_hit, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2026-12-01",
                    end_date="2026-12-05",
                )
            )

        self.assertEqual(calls, 2)
        self.assertFalse(cache_hit)
        self.assertEqual(data, {"hourly": {"time": []}})

    def test_archive_timeout_logs_warning_and_returns_504(self) -> None:
        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=httpx.ReadTimeout("timed out"))

        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            with self.assertLogs(open_api_service.logger, level="WARNING") as logs:
                with self.assertRaises(open_api_service.OpenApiError) as ctx:
                    asyncio.run(
                        open_api_service.fetch_archive(
                            latitude=38.128,
                            longitude=116.515,
                            start_date="2026-01-01",
                            end_date="2026-06-30",
                            models="era5_seamless",
                        )
                    )

        self.assertEqual(ctx.exception.status_code, 504)
        self.assertIn("缩小日期跨度", ctx.exception.message)
        self.assertTrue(any("2026-01-01" in line and "2026-06-30" in line for line in logs.output))

    def test_v1_archive_timeout_preserves_date_range_and_model_in_usage_log(self) -> None:
        recorded: dict[str, object] = {}
        key_info = {"id": 1, "user_id": 7, "name": "default"}

        def fake_record_usage(**kwargs):
            recorded.update(kwargs)

        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", side_effect=fake_record_usage
        ), patch.object(
            open_api_routes,
            "fetch_archive",
            new=AsyncMock(side_effect=open_api_service.OpenApiError(504, "气象数据引擎响应超时")),
        ):
            client = TestClient(app)
            resp = client.get(
                "/api/v1/meteo/archive",
                params={
                    "latitude": "38.127908",
                    "longitude": "116.514971",
                    "start_date": "2025-01-01",
                    "end_date": "2025-12-31",
                    "models": "era5_seamless",
                },
                headers={"Authorization": "Bearer qc_live_test", "User-Agent": "qc-meteo/1.0"},
            )

        self.assertEqual(resp.status_code, 504)
        self.assertEqual(recorded.get("status_code"), 504)
        self.assertEqual(recorded.get("client_type"), "cli")
        summary = str(recorded.get("params_summary") or "")
        self.assertIn("38.127908,116.514971", summary)
        self.assertIn("2025-01-01~2025-12-31", summary)
        self.assertIn("era5_seamless", summary)

    def test_rendered_cli_script_is_valid_python_with_archive_timeout(self) -> None:
        script = cli_assets.render_cli_script("https://meteo.weishenai.cn")
        ast.parse(script)
        self.assertIn("timeout=70", script)
        self.assertIn("socket.timeout", script)

    def test_archive_never_bloats_ram_cache_and_caches_recent_on_disk(self) -> None:
        from datetime import date, timedelta

        calls = 0

        async def fake_get(url: str, params: dict, timeout: httpx.Timeout):
            nonlocal calls
            calls += 1
            s = params["start_date"]
            times = [f"{s}T{h:02d}:00" for h in range(24)]
            return httpx.Response(200, json={"hourly": {"time": times, "temperature_2m": [8.0] * 24}})

        fake_client = MagicMock()
        fake_client.get = AsyncMock(side_effect=fake_get)
        recent_start = (date.today() - timedelta(days=2)).isoformat()
        recent_end = date.today().isoformat()
        with patch.object(open_api_service, "_http_client", return_value=fake_client):
            # 1. 定稿历史长跨度（>120 天）：走磁盘缓存且严禁写入内存 _CACHE
            d1, hit1, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                    models="era5_seamless",
                )
            )
            self.assertFalse(hit1)
            self.assertEqual(len(open_api_service._CACHE), 0)
            self.assertGreaterEqual(len(d1["hourly"]["time"]), 24)

            d2, hit2, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=38.128,
                    longitude=116.515,
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                    models="era5_seamless",
                )
            )
            self.assertTrue(hit2)
            self.assertEqual(len(open_api_service._CACHE), 0)
            self.assertEqual(len(d2["hourly"]["time"]), len(d1["hourly"]["time"]))

            # 2. 近期未定稿数据：走 1 小时磁盘缓存，同样不占内存 _CACHE
            before_recent = calls
            _, rhit1, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=31.23,
                    longitude=121.47,
                    start_date=recent_start,
                    end_date=recent_end,
                    models="era5",
                )
            )
            _, rhit2, _ = asyncio.run(
                open_api_service.fetch_archive(
                    latitude=31.23,
                    longitude=121.47,
                    start_date=recent_start,
                    end_date=recent_end,
                    models="era5",
                )
            )
            self.assertFalse(rhit1)
            self.assertTrue(rhit2)
            self.assertEqual(calls, before_recent + 1)
            self.assertEqual(len(open_api_service._CACHE), 0)

    def test_v1_archive_dedicated_rate_limit_and_exemptions(self) -> None:
        from app.open_api import store as open_api_store

        orig_rpm = open_api_store.ARCHIVE_RPM_LIMIT
        orig_daily = open_api_store.ARCHIVE_DAILY_LIMIT
        open_api_store.reset_rate_limit_state()
        try:
            open_api_store.ARCHIVE_RPM_LIMIT = 2
            open_api_store.ARCHIVE_DAILY_LIMIT = 3

            ok1, _, h1 = open_api_store.check_archive_rate_limit(101)
            ok2, _, _ = open_api_store.check_archive_rate_limit(101)
            ok3, err3, h3 = open_api_store.check_archive_rate_limit(101)
            self.assertTrue(ok1 and ok2)
            self.assertFalse(ok3)
            self.assertEqual(h1.get("X-RateLimit-Archive-Limit-Minute"), "2")
            self.assertIn("Retry-After", h3)
            self.assertIn("ERA5", err3 or "")

            # 清空分钟桶后测试日限额（此前已用 2 次，第 3 次通过，第 4 次触发日上限）
            open_api_store._rpm_buckets.clear()
            ok_day3, _, _ = open_api_store.check_archive_rate_limit(101)
            ok_day4, err_day4, h_day4 = open_api_store.check_archive_rate_limit(101)
            self.assertTrue(ok_day3)
            self.assertFalse(ok_day4)
            self.assertEqual(h_day4.get("X-RateLimit-Archive-Remaining-Day"), "0")
            self.assertIn("2000" if orig_daily == 2000 and False else "上限", err_day4 or "")

            # 管理员与 -1 白名单免限流
            for _ in range(5):
                self.assertTrue(open_api_store.check_archive_rate_limit(101, is_admin=True)[0])
                self.assertTrue(open_api_store.check_archive_rate_limit(101, custom_daily_limit=-1)[0])
        finally:
            open_api_store.ARCHIVE_RPM_LIMIT = orig_rpm
            open_api_store.ARCHIVE_DAILY_LIMIT = orig_daily
            open_api_store.reset_rate_limit_state()


if __name__ == "__main__":
    unittest.main()
