"""P0 修复项回归测试：省份归一化、北京时间对齐、免 401 会话探测、VPP 只读访客沙盒与 CLI/SEO 卫生。"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import site_forecast
from app.open_api import cli_assets
from app.price import store as price_store
from app.vpp import api as vpp_api
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


class FakeResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class ProvinceAndTimeHygieneTests(unittest.TestCase):
    def test_normalize_province_merges_dirty_variants(self):
        cases = {
            "河北": "河北省",
            "河北省": "河北省",
            "河北沧州孟村县": "河北省",
            "河北孟村回族自治县": "河北省",
            "陕西": "陕西省",
            "陕西省": "陕西省",
            "内蒙古": "内蒙古自治区",
            "内蒙呼和浩特": "内蒙古自治区",
            "新疆乌鲁木齐": "新疆维吾尔自治区",
            "广西": "广西壮族自治区",
            "北京": "北京市",
            "": "",
            None: "",
        }
        for raw, expected in cases.items():
            self.assertEqual(site_forecast._normalize_province(raw), expected, raw)

    def test_list_stations_cleans_dirty_custom_provinces(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            dirty_custom = [
                {
                    "id": "custom-dirty-1",
                    "name": "孟村测试光伏",
                    "short_name": "孟村测试光伏",
                    "type": "solar",
                    "capacity_kw": 50000,
                    "latitude": 38.05,
                    "longitude": 117.10,
                    "province": "河北沧州孟村县",
                    "city": "沧州",
                },
                {
                    "id": "custom-dirty-2",
                    "name": "榆林测试风电",
                    "short_name": "榆林测试风电",
                    "type": "wind",
                    "capacity_kw": 80000,
                    "latitude": 38.28,
                    "longitude": 109.73,
                    "province": "陕西",
                    "city": "榆林",
                },
            ]
            (data_dir / "site_stations.json").write_text(
                json.dumps(dirty_custom, ensure_ascii=False), encoding="utf-8"
            )
            fake_settings = SimpleNamespace(data_dir=data_dir)
            site_forecast._custom_rows.cache_clear()
            with patch.object(site_forecast, "get_settings", return_value=fake_settings):
                try:
                    res = site_forecast.list_stations(keyword="孟村测试光伏", province="河北")
                    ids = {s["id"] for s in res["stations"]}
                    self.assertIn("custom-dirty-1", ids)
                    self.assertEqual(res["stations"][0]["province"], "河北省")
                    self.assertNotIn("河北", res["regions"])
                    self.assertNotIn("河北沧州孟村县", res["regions"])
                    self.assertNotIn("陕西", res["regions"])
                    self.assertIn("河北省", res["regions"])
                    self.assertIn("陕西省", res["regions"])
                finally:
                    site_forecast._custom_rows.cache_clear()

    def test_iso_does_not_duplicate_timezone(self):
        self.assertEqual(site_forecast._iso("2026-12-24T08:00"), "2026-12-24T08:00+08:00")
        self.assertEqual(site_forecast._iso("2026-12-24T08:00+08:00"), "2026-12-24T08:00+08:00")
        self.assertEqual(site_forecast._iso("2026-12-24T08:00:00Z"), "2026-12-24T08:00:00Z")

    def test_batch_model_weather_starts_from_current_beijing_hour_with_offset(self):
        now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
        midnight = now_cst.replace(hour=0)
        raw_times = [(midnight + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(72)]
        payload = {
            "hourly": {
                "time": raw_times,
                "wind_speed_10m": [6.5] * 72,
                "cloud_cover": [20.0] * 72,
                "shortwave_radiation": [350.0] * 72,
            }
        }

        async def fake_get(url, params=None, **kwargs):
            return FakeResponse(payload)

        fake_client = SimpleNamespace(get=fake_get)
        buckets = [{"province": "河北省", "latitude": 38.0, "longitude": 115.0}]
        with patch.object(site_forecast, "_http_client", return_value=fake_client):
            out = asyncio.run(site_forecast._batch_model_weather(buckets, "gfs", hours=24))
        times = out["河北省"]["time"]
        self.assertEqual(len(times), 24)
        self.assertEqual(times[0], now_cst.strftime("%Y-%m-%dT%H:00+08:00"))
        self.assertTrue(all(t.endswith("+08:00") for t in times))


class AuthSessionAndVppDemoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        vpp_store._initialized.clear()
        price_store._initialized.clear()
        vpp_api._demo_plan_cache.clear()
        self.patches = [
            patch.object(vpp_store, "ROOT", root / "vpp"),
            patch.object(price_store, "ROOT", root / "price"),
        ]
        for p in self.patches:
            p.start()
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()

        # 准备 2 天真实结构江苏电价与预测，供只读访客沙盒实时回放
        vpp_store.initialize()
        price_store.initialize()
        rows = [
            (
                (i + 1) * 15,
                f"{((i + 1) * 15) // 60:02d}:{((i + 1) * 15) % 60:02d}",
                180.0 if 36 <= i < 56 else (460.0 if 68 <= i < 84 else 310.0),
                170.0 if 36 <= i < 56 else (490.0 if 68 <= i < 84 else 305.0),
            )
            for i in range(96)
        ]
        with price_store.db() as c:
            for d in ("2026-11-01", "2026-11-02"):
                c.executemany(
                    """
                    INSERT OR REPLACE INTO clear_price_curve
                    (area_code, trade_date, slot_end, raw_time, day_ahead, real_time, fetched_at)
                    VALUES ('320000000000', ?, ?, ?, ?, ?, '2026-11-02T23:00:00+08:00')
                    """,
                    [(d, slot_end, raw_t, da, rt) for slot_end, raw_t, da, rt in rows],
                )
        da_curve = [r[2] for r in rows]
        rt_curve = [r[3] for r in rows]
        with vpp_store.db() as c:
            for d in ("2026-11-01", "2026-11-02"):
                for model_id in ("naive", "ridge", "boost", "blend"):
                    c.execute(
                        """
                        INSERT OR REPLACE INTO forecasts(target_date, model, kind, created_at, train_days, day_ahead, real_time)
                        VALUES (?, ?, 'replay', '2026-11-01T12:00:00+08:00', 10, ?, ?)
                        """,
                        (d, model_id, json.dumps(da_curve), json.dumps(rt_curve)),
                    )

        app = FastAPI()
        app.include_router(vpp_auth.router)
        app.include_router(vpp_api.router)
        app.include_router(vpp_api.demo_router)
        self.client = TestClient(app)

    def tearDown(self):
        vpp_api._demo_plan_cache.clear()
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def test_auth_session_returns_200_without_401_noise(self):
        resp = self.client.get("/api/auth/session")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        self.assertEqual(resp.json(), {"authenticated": False, "email": None, "is_admin": False})
        # 原 /api/auth/me 鉴权契约保持不变
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        reg = self.client.post("/api/auth/register", json={"email": "demo@example.com", "password": "password1"})
        self.assertEqual(reg.status_code, 200)
        authed = self.client.get("/api/auth/session")
        self.assertEqual(authed.status_code, 200)
        self.assertEqual(authed.json(), {"authenticated": True, "email": "demo@example.com", "is_admin": False})

    def test_vpp_demo_endpoints_work_without_login(self):
        ov = self.client.get("/api/vpp/demo/overview?preset=10mw20h&policy=true&model=blend")
        self.assertEqual(ov.status_code, 200, ov.text)
        body = ov.json()
        self.assertTrue(body["is_demo"])
        self.assertEqual(body["preset"], "10mw20h")
        self.assertTrue(body["policy"])
        self.assertEqual(body["active_model"], "blend")
        self.assertEqual(len(body["plants"]), 1)
        self.assertEqual(body["plants"][0]["params"]["power_mw"], 10.0)
        self.assertEqual(body["plants"][0]["params"]["capacity_mwh"], 20.0)
        self.assertGreater(body["plants"][0]["params"]["capacity_price"], 0)
        self.assertIn("rolling", body["items_by_strategy"])
        self.assertIn("fixed", body["items_by_strategy"])
        self.assertEqual(len(body["items_by_strategy"]["rolling"]), 2)

        day = self.client.get("/api/vpp/demo/day?date=2026-11-01&strategy=rolling&preset=10mw20h&policy=true&model=blend")
        self.assertEqual(day.status_code, 200, day.text)
        day_body = day.json()
        self.assertEqual(day_body["date"], "2026-11-01")
        self.assertEqual(len(day_body["charge"]), 96)
        self.assertEqual(len(day_body["soc"]), 96)

        fc = self.client.get("/api/vpp/demo/forecast?date=2026-11-01")
        self.assertEqual(fc.status_code, 200)
        self.assertEqual(fc.json()["date"], "2026-11-01")

        rl = self.client.get("/api/vpp/demo/rolling")
        self.assertEqual(rl.status_code, 200)

        # 未登录用户库仍为空，只读沙盒不写入 users 表
        with vpp_store.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)


class CliAndSeoHygieneTests(unittest.TestCase):
    def test_cli_assets_synced_and_valid(self):
        script = cli_assets.render_cli_script("https://meteo.weishenai.cn")
        compile(script, "qc-meteo", "exec")
        self.assertIn("--detail", script)
        self.assertIn("--list-dates", script)
        self.assertIn("_spot_price_to_csv", script)
        self.assertIn("def run_mcp_stdio(", script)
        self.assertIn("def cmd_mcp(", script)

        custom_script = cli_assets.render_cli_script("https://custom.meteo.example/")
        self.assertIn('DEFAULT_BASE_URL = "https://custom.meteo.example"', custom_script)

        install_sh = cli_assets.render_install_sh("https://meteo.weishenai.cn")
        self.assertIn('export PATH=\\"\\$HOME/.local/bin:\\$PATH\\"', install_sh)
        self.assertIn("/api/v1/cli/qc-meteo", install_sh)
        self.assertIn("/api/v1/cli/SKILL.md", install_sh)
        self.assertIn(".agents/skills/qingchuan-meteo", install_sh)

        skill = cli_assets.render_skill_md("https://meteo.weishenai.cn")
        self.assertIn("--list-dates", skill)
        self.assertIn("7. **29 省电力现货出清电价 & 新能源场站功率预测**", skill)

    def test_llms_seo_and_nginx_utf8(self):
        llms = (REPO_ROOT / "frontend/public/llms.txt").read_text(encoding="utf-8")
        self.assertIn("5. **AI Agent Integration", llms)
        self.assertIn("6. **Renewable Energy & Electricity Trading Platform**", llms)

        for slug in ("weather-api", "warnings", "nwp-api", "ai-skill", "power-forecast"):
            html = (REPO_ROOT / f"frontend/public/{slug}/index.html").read_text(encoding="utf-8")
            self.assertIn('/#observation', html, slug)
            self.assertIn('/#vpp', html, slug)

        for conf in (REPO_ROOT / "deploy/nginx/qingchuan-site.conf", REPO_ROOT / "frontend/nginx.conf"):
            text = conf.read_text(encoding="utf-8")
            self.assertIn("charset utf-8;", text, str(conf))
            self.assertIn("location = /llms.txt", text, str(conf))


if __name__ == "__main__":
    unittest.main()
