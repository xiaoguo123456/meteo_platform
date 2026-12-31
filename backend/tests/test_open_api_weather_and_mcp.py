from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.open_api import api as open_api_routes
from app.open_api import mcp_server
from app.open_api import service as open_api_service
from app.open_api import weather as open_api_weather


FAKE_OPEN_METEO_WEATHER = {
    "latitude": 39.904,
    "longitude": 116.407,
    "elevation": 44.0,
    "timezone": "Asia/Shanghai",
    "hourly": {
        "time": ["2026-12-21T14:00", "2026-12-21T15:00"],
        "temperature_2m": [2.5, 3.1],
        "apparent_temperature": [-1.2, -0.5],
        "relative_humidity_2m": [35, 33],
        "weather_code": [0, 1],
        "wind_speed_10m": [3.2, 2.8],
        "wind_direction_10m": [315, 330],
        "precipitation": [0.0, 0.0],
        "cloud_cover": [10, 20],
        "surface_pressure": [1024.5, 1024.0],
        "shortwave_radiation": [420.0, 350.0],
    },
    "daily": {
        "time": ["2026-12-21"],
        "weather_code": [0],
        "temperature_2m_max": [5.0],
        "temperature_2m_min": [-4.0],
        "precipitation_sum": [0.0],
        "wind_speed_10m_max": [4.5],
        "wind_gusts_10m_max": [8.2],
        "sunrise": ["2026-12-21T07:32"],
        "sunset": ["2026-12-21T16:53"],
    },
}


class WeatherAndMcpRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.key_info = {"id": 1, "user_id": 7, "name": "default"}
        self.client = TestClient(app)

    def test_v1_meteo_weather_succeeds_with_city_and_coordinates(self) -> None:
        recorded: list[dict[str, object]] = []

        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", side_effect=lambda **kw: recorded.append(kw)
        ), patch.object(
            open_api_weather,
            "fetch_open_meteo_forecast",
            new=AsyncMock(return_value=(FAKE_OPEN_METEO_WEATHER, False, "(39.904,116.407)")),
        ), patch.object(
            open_api_weather,
            "get_warnings_for_location",
            new=AsyncMock(return_value=[]),
        ):
            r_city = self.client.get(
                "/api/v1/meteo/weather",
                params={"city": "北京", "days": 3, "hours": 12},
                headers={"Authorization": "Bearer qc_live_test"},
            )
            r_coord = self.client.get(
                "/api/v1/meteo/weather",
                params={"latitude": "30.25127", "longitude": "120.1245", "days": 6, "hours": 24},
                headers={"Authorization": "Bearer qc_live_test"},
            )

        self.assertEqual(r_city.status_code, 200)
        self.assertEqual(r_city.json()["location"]["name"], "北京")
        self.assertEqual(r_coord.status_code, 200)
        self.assertIn("now", r_coord.json())
        self.assertEqual(len(recorded), 2)
        self.assertEqual(recorded[0]["status_code"], 200)
        self.assertEqual(recorded[1]["status_code"], 200)

    def test_v1_meteo_weather_error_preserves_summary_and_status(self) -> None:
        recorded: dict[str, object] = {}

        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", side_effect=lambda **kw: recorded.update(kw)
        ), patch.object(
            open_api_routes,
            "fetch_city_weather",
            new=AsyncMock(side_effect=open_api_service.OpenApiError(504, "气象数据引擎响应超时")),
        ):
            resp = self.client.get(
                "/api/v1/meteo/weather",
                params={"city": "杭州", "days": 7, "hours": 24, "model": "ecmwf_ifs025"},
                headers={"Authorization": "Bearer qc_live_test"},
            )

        self.assertEqual(resp.status_code, 504)
        self.assertEqual(recorded["status_code"], 504)
        self.assertIn("杭州", str(recorded["params_summary"]))
        self.assertIn("7d/24h", str(recorded["params_summary"]))

    def test_v1_meteo_weather_unhandled_exception_records_500(self) -> None:
        recorded: dict[str, object] = {}
        client = TestClient(app, raise_server_exceptions=False)

        with patch.object(
            open_api_routes.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            open_api_routes.store, "record_usage", side_effect=lambda **kw: recorded.update(kw)
        ), patch.object(
            open_api_routes,
            "fetch_city_weather",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ):
            resp = client.get(
                "/api/v1/meteo/weather",
                params={"city": "上海"},
                headers={"Authorization": "Bearer qc_live_test"},
            )

        self.assertEqual(resp.status_code, 500)
        self.assertEqual(recorded["status_code"], 500)

    def test_mcp_get_returns_405_with_allow_post(self) -> None:
        for path in ("/api/mcp", "/mcp"):
            resp = self.client.get(path, headers={"Accept": "text/event-stream"})
            self.assertEqual(resp.status_code, 405)
            self.assertEqual(resp.headers.get("allow"), "POST")
            body = resp.json()
            self.assertEqual(body["transport"], "streamable-http")
            self.assertIn("get_city_weather", body["tools"])

    def test_mcp_glama_claim_endpoint(self) -> None:
        resp = self.client.get("/api/mcp/.well-known/glama.json")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["$schema"], "https://glama.ai/mcp/schemas/connector.json")
        self.assertTrue(body["claim"].startswith("glama_claim_"))

    def test_mcp_tools_list_includes_titles_and_read_only_annotations(self) -> None:
        resp = self.client.post(
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        self.assertEqual(resp.status_code, 200)
        tools = resp.json()["result"]["tools"]
        self.assertEqual(len(tools), 14)
        tool_names = {t["name"] for t in tools}
        self.assertIn("get_precipitation_nowcast", tool_names)
        self.assertIn("get_spot_price", tool_names)
        self.assertIn("get_power_forecast", tool_names)
        self.assertIn("get_grid_dispatch", tool_names)
        self.assertIn("get_watershed_hydrology", tool_names)
        self.assertIn("get_spot_price_forecast", tool_names)
        self.assertIn("get_trading_briefing", tool_names)
        for tool in tools:
            self.assertTrue(tool.get("title"), f"missing title on {tool['name']}")
            ann = tool.get("annotations") or {}
            self.assertEqual(ann.get("title"), tool["title"])
            self.assertIs(ann.get("readOnlyHint"), True)
            self.assertIs(ann.get("destructiveHint"), False)
            self.assertIs(ann.get("idempotentHint"), True)
            self.assertIn("openWorldHint", ann)

    def test_mcp_notifications_return_empty_202(self) -> None:
        for method in ("notifications/initialized", "notifications/cancelled"):
            resp = self.client.post(
                "/api/mcp",
                json={"jsonrpc": "2.0", "method": method},
            )
            self.assertEqual(resp.status_code, 202)
            self.assertEqual(resp.content, b"")

    def test_mcp_get_city_weather_works_with_city_and_numeric_coords(self) -> None:
        recorded: list[dict[str, object]] = []

        with patch.object(
            mcp_server.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            mcp_server.store, "record_usage", side_effect=lambda **kw: recorded.append(kw)
        ), patch.object(
            open_api_weather,
            "fetch_open_meteo_forecast",
            new=AsyncMock(return_value=(FAKE_OPEN_METEO_WEATHER, True, "(39.904,116.407)")),
        ), patch.object(
            open_api_weather,
            "get_warnings_for_location",
            new=AsyncMock(return_value=[]),
        ):
            r_city = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_city_weather", "arguments": {"city": "北京", "days": 3, "hours": 12}},
                },
            )
            r_num = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "get_city_weather",
                        "arguments": {"latitude": 39.904, "longitude": 116.407, "days": 1, "hours": 2},
                    },
                },
            )

        self.assertEqual(r_city.status_code, 200)
        res_city = r_city.json()["result"]
        self.assertFalse(res_city["isError"])
        payload_city = json.loads(res_city["content"][0]["text"])
        self.assertEqual(payload_city["location"]["name"], "北京")

        self.assertEqual(r_num.status_code, 200)
        res_num = r_num.json()["result"]
        self.assertFalse(res_num["isError"])
        self.assertEqual([r["status_code"] for r in recorded], [200, 200])

    def test_mcp_get_weather_warnings_passes_correct_arguments(self) -> None:
        captured: dict[str, object] = {}
        recorded: dict[str, object] = {}

        async def fake_query_warnings(**kwargs):
            captured.update(kwargs)
            return {"source": "mock", "total_active": 1, "matched": 1, "warnings": [{"title": "大风蓝色预警"}]}

        with patch.object(
            mcp_server.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            mcp_server.store, "record_usage", side_effect=lambda **kw: recorded.update(kw)
        ), patch.object(
            mcp_server, "query_warnings", new=AsyncMock(side_effect=fake_query_warnings)
        ):
            resp = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "get_weather_warnings",
                        "arguments": {
                            "city": "北京",
                            "type": "大风",
                            "level": "blue",
                            "limit": 5,
                            "detail": False,
                        },
                    },
                },
            )

        self.assertEqual(resp.status_code, 200)
        res = resp.json()["result"]
        self.assertFalse(res["isError"])
        self.assertEqual(captured["city"], "北京")
        self.assertEqual(captured["signal_type"], "大风")
        self.assertEqual(captured["level"], "blue")
        self.assertEqual(captured["limit"], 5)
        self.assertFalse(captured["include_detail"])
        self.assertEqual(recorded["status_code"], 200)

    def test_mcp_search_station_returns_stations_list(self) -> None:
        fake_res = {
            "total": 1,
            "stations": [{"id": "s1", "name": "张北风电场", "type": "wind", "latitude": 41.15, "longitude": 114.7}],
        }
        with patch.object(
            mcp_server.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            mcp_server.store, "record_usage"
        ), patch.object(
            mcp_server, "list_stations", return_value=fake_res
        ):
            resp = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "search_station", "arguments": {"keyword": "张北"}},
                },
            )

        self.assertEqual(resp.status_code, 200)
        res = resp.json()["result"]
        self.assertFalse(res["isError"])
        data = json.loads(res["content"][0]["text"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["name"], "张北风电场")

    def test_mcp_non_dict_arguments_returns_400_tool_error(self) -> None:
        recorded: dict[str, object] = {}
        with patch.object(
            mcp_server.store,
            "verify_and_consume_token",
            return_value=(self.key_info, "", 200, {}),
        ), patch.object(
            mcp_server.store, "record_usage", side_effect=lambda **kw: recorded.update(kw)
        ):
            resp = self.client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer qc_live_test"},
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "get_city_weather", "arguments": "北京"},
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["result"]["isError"])
        self.assertEqual(recorded["status_code"], 400)

    def test_cli_distribution_endpoints_reflect_public_origin(self) -> None:
        hdrs = {
            "x-forwarded-proto": "https",
            "host": "meteo.example.cn",
            "x-forwarded-host": "evil.attacker.invalid",
        }

        r_cli = self.client.get("/api/v1/cli/qc-meteo", headers=hdrs)
        self.assertEqual(r_cli.status_code, 200)
        self.assertIn('DEFAULT_BASE_URL = "https://meteo.example.cn"', r_cli.text)
        self.assertNotIn("evil.attacker.invalid", r_cli.text)
        self.assertIn("def run_mcp_stdio(", r_cli.text)

        r_sh = self.client.get("/api/v1/cli/install.sh", headers=hdrs)
        self.assertEqual(r_sh.status_code, 200)
        self.assertIn("BASE_URL='https://meteo.example.cn'", r_sh.text)
        self.assertIn("/api/v1/cli/SKILL.md", r_sh.text)

        r_skill = self.client.get("/api/v1/cli/SKILL.md", headers=hdrs)
        self.assertEqual(r_skill.status_code, 200)
        self.assertIn("https://meteo.example.cn/api/v1/cli/install.sh", r_skill.text)
        self.assertIn("name: qingchuan-meteo", r_skill.text)


if __name__ == "__main__":
    unittest.main()
