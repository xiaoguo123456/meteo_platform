import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import admin_api
from app.admin_api import _classify_channel
from app.analytics_attr import is_internal_or_ip_host
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


class AnalyticsAttributionTest(unittest.TestCase):
    UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

    def test_explicit_utm_source_does_not_misclassify_so_substrings(self) -> None:
        # "mcpso" and "solarbe" contain "so" and must remain referral, not search.
        self.assertEqual(_classify_channel(self.UA, "", "mcpso"), ("referral", "utm:mcpso"))
        self.assertEqual(_classify_channel(self.UA, "", "solarbe"), ("referral", "utm:solarbe"))
        self.assertEqual(_classify_channel(self.UA, "", "modelscope"), ("referral", "utm:modelscope"))
        self.assertEqual(_classify_channel(self.UA, "", "06climate"), ("referral", "utm:06climate"))

    def test_explicit_utm_takes_precedence_over_external_referrer(self) -> None:
        self.assertEqual(
            _classify_channel(self.UA, "https://link.zhihu.com/?target=https://meteo.weishenai.cn", "zhihu"),
            ("referral", "utm:zhihu"),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://meteo.weishenai.cn/weather-api/", "modelscope"),
            ("referral", "utm:modelscope"),
        )

    def test_search_utm_and_natural_search_referrer(self) -> None:
        self.assertEqual(_classify_channel(self.UA, "", "bing"), ("search", "utm:bing"))
        self.assertEqual(_classify_channel(self.UA, "", "baidu_seo"), ("search", "utm:baidu_seo"))
        self.assertEqual(_classify_channel(self.UA, "", "so"), ("search", "utm:so"))
        self.assertEqual(_classify_channel(self.UA, "", "360"), ("search", "utm:360"))
        self.assertEqual(
            _classify_channel(self.UA, "https://cn.bing.com/search?q=meteo", ""),
            ("search", "cn.bing.com"),
        )

    def test_wechat_and_direct_classification(self) -> None:
        self.assertEqual(
            _classify_channel(self.UA + " MicroMessenger/8.0", "", "wechat-power"),
            ("wechat", "utm:wechat-power"),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://meteo.weishenai.cn/power-forecast/", ""),
            ("direct", ""),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://github.com/marcelscruz/public-apis", ""),
            ("referral", "github.com"),
        )

    def test_internal_and_ip_hosts_are_not_counted_as_external_referrers(self) -> None:
        self.assertTrue(is_internal_or_ip_host("49.51.229.109"))
        self.assertTrue(is_internal_or_ip_host("192.168.2.1"))
        self.assertTrue(is_internal_or_ip_host("10.0.0.15"))
        self.assertTrue(is_internal_or_ip_host("localhost"))
        self.assertTrue(is_internal_or_ip_host("staging.example.com", "staging.example.com:8091"))
        self.assertFalse(is_internal_or_ip_host("cn.bing.com", "meteo.weishenai.cn"))
        self.assertEqual(_classify_channel(self.UA, "http://49.51.229.109:8091/", ""), ("direct", ""))
        self.assertEqual(_classify_channel(self.UA, "http://192.168.2.1:5173/", ""), ("direct", ""))


class AnalyticsEndToEndTest(unittest.TestCase):
    UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.patches = [patch.object(vpp_store, "ROOT", root / "vpp")]
        for p in self.patches:
            p.start()
        vpp_store._initialized.clear()
        admin_api._initialized.clear()
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()
        admin_api.initialize()

        app = FastAPI()
        app.include_router(vpp_auth.router)
        app.include_router(admin_api.router)
        self.client = TestClient(app)

        # 注册管理员用于查后台接口
        res = self.client.post(
            "/api/auth/register",
            json={"email": "2312582607@qq.com", "password": "password123"},
            headers={"user-agent": self.UA},
        )
        self.assertEqual(res.status_code, 200)

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def test_pv_ignores_http_referer_ip_records_seo_entry_and_wechat_utm(self) -> None:
        # 1. 直接通过服务器 IP 访问，HTTP Referer 头是服务器 IP，payload.referrer 为空：不应进入外部来源榜
        r1 = self.client.post(
            "/api/analytics/pv",
            json={"page": "home", "referrer": "", "source": "", "screen_width": 1440},
            headers={
                "user-agent": self.UA,
                "referer": "http://49.51.229.109:8091/",
                "x-real-ip": "1.1.1.1",
            },
        )
        self.assertEqual(r1.status_code, 204)

        # 2. 从 Bing 进 SEO 预警落地页，随后点击进入 Playground
        self.client.post(
            "/api/analytics/pv",
            json={
                "page": "seo-warnings",
                "referrer": "https://cn.bing.com/search?q=气象预警API",
                "source": "",
                "screen_width": 1440,
            },
            headers={"user-agent": self.UA, "x-real-ip": "2.2.2.2"},
        )
        self.client.post(
            "/api/analytics/pv",
            json={
                "page": "api-playground",
                "referrer": "https://cn.bing.com/search?q=气象预警API",
                "source": "",
                "screen_width": 1440,
            },
            headers={"user-agent": self.UA, "x-real-ip": "2.2.2.2"},
        )

        # 2.5 访问电力全景图 #grid-map，验证不再被静默丢弃且能作为注册落地页归因
        r_grid = self.client.post(
            "/api/analytics/pv",
            json={"page": "grid-map", "referrer": "", "source": "", "screen_width": 1440},
            headers={"user-agent": self.UA, "x-real-ip": "4.4.4.4"},
        )
        self.assertEqual(r_grid.status_code, 204)

        # 3. 微信带 utm 参数访问，应计入来源明细
        self.client.post(
            "/api/analytics/pv",
            json={"page": "seo-power-forecast", "referrer": "", "source": "wechat-power", "screen_width": 390},
            headers={"user-agent": self.UA + " MicroMessenger/8.0", "x-real-ip": "3.3.3.3"},
        )

        # 4. 模拟一条历史污染记录（裸 IP 留在 site_referer_daily），确认 overview 会过滤掉
        with vpp_store.db() as c:
            c.execute(
                "INSERT INTO site_referer_daily(day, host, pv) VALUES(?, ?, ?)",
                (admin_api._today_cn(), "192.168.2.1", 99),
            )

        # 5. 新用户带着首次触达信息注册
        reg = self.client.post(
            "/api/auth/register",
            json={
                "email": "seo_user@example.com",
                "password": "password123",
                "source": "",
                "referrer": "https://cn.bing.com/search?q=气象预警API",
                "landing_page": "seo-warnings",
            },
            headers={"user-agent": self.UA, "x-real-ip": "2.2.2.2"},
        )
        self.assertEqual(reg.status_code, 200)

        # 重新用管理员登录查后台
        self.client.post(
            "/api/auth/login",
            json={"email": "2312582607@qq.com", "password": "password123"},
            headers={"user-agent": self.UA},
        )
        ov = self.client.get("/api/admin/overview?days=14").json()
        ref_hosts = [r["host"] for r in ov["referrers"]]
        self.assertIn("cn.bing.com", ref_hosts)
        self.assertIn("utm:wechat-power", ref_hosts)
        self.assertNotIn("49.51.229.109", ref_hosts)
        self.assertNotIn("192.168.2.1", ref_hosts)

        seo_map = {item["page"]: item for item in ov["seo_conversion"]}
        self.assertEqual(seo_map["seo-warnings"]["landing_uv"], 1)
        self.assertEqual(seo_map["seo-warnings"]["entered_app_uv"], 1)
        self.assertEqual(seo_map["seo-warnings"]["enter_rate"], 100.0)
        self.assertEqual(seo_map["seo-warnings"]["signups"], 1)
        self.assertEqual(seo_map["seo-power-forecast"]["landing_uv"], 1)
        self.assertEqual(seo_map["seo-power-forecast"]["entered_app_uv"], 0)

        page_map = {item["key"]: item for item in ov["pages"]}
        self.assertIn("grid-map", page_map)
        self.assertEqual(page_map["grid-map"]["label"], "电力交易 · 电力全景图")
        self.assertEqual(page_map["grid-map"]["pv"], 1)

        users = self.client.get("/api/admin/users?q=seo-warnings").json()
        self.assertEqual(users["total"], 1)
        u = users["items"][0]
        self.assertEqual(u["email"], "seo_user@example.com")
        self.assertEqual(u["signup_channel"], "search")
        self.assertEqual(u["signup_source"], "cn.bing.com")
        self.assertEqual(u["signup_landing_page"], "seo-warnings")

    def test_legacy_db_schema_migrates_without_losing_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "vpp"
            with patch.object(vpp_store, "ROOT", root):
                vpp_store._initialized.clear()
                admin_api._initialized.clear()
                with vpp_store.db() as c:
                    c.executescript(
                        """
                        CREATE TABLE users(
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            email TEXT NOT NULL UNIQUE,
                            password_hash TEXT NOT NULL,
                            model TEXT NOT NULL DEFAULT 'blend',
                            created_at TEXT NOT NULL
                        );
                        INSERT INTO users(email, password_hash, model, created_at)
                        VALUES('legacy@example.com', 'hash', 'blend', '2026-12-01T00:00:00+00:00');

                        CREATE TABLE site_uv_daily(
                            day TEXT NOT NULL,
                            visitor_hash TEXT NOT NULL,
                            first_page TEXT NOT NULL,
                            channel TEXT NOT NULL,
                            device TEXT NOT NULL,
                            pv INTEGER NOT NULL DEFAULT 1,
                            last_seen TEXT NOT NULL,
                            PRIMARY KEY (day, visitor_hash)
                        );
                        INSERT INTO site_uv_daily(day, visitor_hash, first_page, channel, device, pv, last_seen)
                        VALUES('2026-12-20', 'abc', 'seo-warnings', 'search', 'desktop', 2, '2026-12-20T10:00:00+00:00');
                        """
                    )
                admin_api.initialize()
                with vpp_store.db() as c:
                    user_cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
                    uv_cols = {r[1] for r in c.execute("PRAGMA table_info(site_uv_daily)")}
                    legacy = c.execute(
                        "SELECT email, signup_channel, signup_source, signup_landing_page FROM users WHERE email='legacy@example.com'"
                    ).fetchone()
                    uv = c.execute("SELECT entered_app FROM site_uv_daily WHERE visitor_hash='abc'").fetchone()
                self.assertTrue({"signup_channel", "signup_source", "signup_landing_page", "signup_referrer"} <= user_cols)
                self.assertIn("entered_app", uv_cols)
                self.assertEqual((legacy["signup_channel"], legacy["signup_source"], legacy["signup_landing_page"]), ("", "", ""))
                self.assertEqual(uv["entered_app"], 0)


if __name__ == "__main__":
    unittest.main()
