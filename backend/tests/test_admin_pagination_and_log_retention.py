"""管理后台分页（默认 20 条/页）与 API 明细日志保留/自动清理策略单元测试。"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import admin_api, feedback_api
from app.main import app
from app.open_api import store as open_api_store
from app.stations import dataset_export
from app.stations import store as stations_store
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


class AdminPaginationAndLogRetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self._orig_vpp_root = vpp_store.ROOT
        self._orig_stations_root = stations_store.ROOT
        vpp_store.ROOT = self.tmp_dir / "vpp"
        stations_store.ROOT = self.tmp_dir / "stations"
        vpp_store._initialized.clear()
        open_api_store._initialized.clear()
        admin_api._initialized.clear()
        feedback_api._initialized.clear()
        stations_store._initialized_paths.clear()
        dataset_export._DL_LOG_INIT_PATHS.clear()
        open_api_store.reset_rate_limit_state()
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()

        self._env_patch = patch.dict(os.environ, {"ADMIN_EMAILS": "admin@example.com"}, clear=False)
        self._env_patch.start()
        self.client = TestClient(app)

        vpp_store.initialize()
        open_api_store.initialize()
        admin_api.initialize()
        feedback_api.initialize()
        stations_store.initialize()

        # 注册并登录管理员
        r = self.client.post("/api/auth/register", json={"email": "admin@example.com", "password": "AdminPassword1"})
        self.assertEqual(r.status_code, 200, r.text)
        with vpp_store.db() as c:
            self.admin_id = int(
                c.execute("SELECT id FROM users WHERE email='admin@example.com'").fetchone()["id"]
            )

    def tearDown(self) -> None:
        self._env_patch.stop()
        vpp_store.ROOT = self._orig_vpp_root
        stations_store.ROOT = self._orig_stations_root
        vpp_store._initialized.clear()
        open_api_store._initialized.clear()
        admin_api._initialized.clear()
        feedback_api._initialized.clear()
        stations_store._initialized_paths.clear()
        dataset_export._DL_LOG_INIT_PATHS.clear()
        open_api_store.reset_rate_limit_state()
        self._tmp.cleanup()

    def _seed_user(
        self,
        email: str,
        *,
        token_status: str | None = None,
        rpm_limit: int = 0,
        daily_limit: int = 0,
        plants: int = 0,
    ) -> tuple[int, int | None]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with vpp_store.db() as c:
            cur = c.execute(
                "INSERT INTO users(email, password_hash, model, created_at) VALUES(?, 'dummy', 'blend', ?)",
                (email, now_iso),
            )
            uid = int(cur.lastrowid)
            key_id: int | None = None
            if token_status in ("active", "revoked"):
                plain = f"qc_live_{uid:032d}"
                kcur = c.execute(
                    """
                    INSERT INTO api_keys(
                        user_id, name, key_prefix, key_suffix, key_hash, key_plain,
                        status, rpm_limit, daily_limit, created_at
                    ) VALUES (?, '专属 Token', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        plain[:12],
                        plain[-4:],
                        open_api_store.hash_token(plain),
                        plain,
                        token_status,
                        rpm_limit,
                        daily_limit,
                        now_iso,
                    ),
                )
                key_id = int(kcur.lastrowid)
            for _ in range(plants):
                c.execute(
                    "INSERT INTO plants(user_id, params, created_at, updated_at) VALUES (?, '{}', ?, ?)",
                    (uid, now_iso, now_iso),
                )
        return uid, key_id

    def test_admin_users_pagination_filter_and_global_summary(self) -> None:
        # 额外造 25 个用户（加上管理员共 26 位）
        for i in range(25):
            if i < 10:
                self._seed_user(f"active{i:02d}@example.com", token_status="active", rpm_limit=300 if i < 3 else 0, plants=1 if i < 4 else 0)
            elif i < 15:
                self._seed_user(f"revoked{i:02d}@example.com", token_status="revoked")
            else:
                self._seed_user(f"notok{i:02d}@example.com", token_status=None)

        # 默认第 1 页，每页 20 条
        r1 = self.client.get("/api/admin/users")
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1["total"], 26)
        self.assertEqual(b1["page"], 1)
        self.assertEqual(b1["page_size"], 20)
        self.assertEqual(b1["total_pages"], 2)
        self.assertEqual(len(b1["items"]), 20)
        # 全局 summary 必须覆盖全部 26 位用户，而非仅当前页 20 位
        self.assertEqual(b1["summary"]["total_users"], 26)
        self.assertEqual(b1["summary"]["active_tokens"], 10)
        self.assertEqual(b1["summary"]["custom_quota"], 3)
        self.assertEqual(b1["summary"]["total_plants"], 4)

        # 第 2 页剩余 6 位，且与第 1 页无重复
        r2 = self.client.get("/api/admin/users", params={"page": 2, "page_size": 20})
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertEqual(b2["page"], 2)
        self.assertEqual(len(b2["items"]), 6)
        ids_p1 = {it["id"] for it in b1["items"]}
        ids_p2 = {it["id"] for it in b2["items"]}
        self.assertEqual(len(ids_p1 & ids_p2), 0)

        # 越界页码自动夹紧到末页
        r_over = self.client.get("/api/admin/users", params={"page": 99, "page_size": 20})
        self.assertEqual(r_over.json()["page"], 2)
        self.assertEqual(len(r_over.json()["items"]), 6)

        # 服务端按 token_status 筛选 + 分页，summary 仍保持全库统计
        r_act = self.client.get("/api/admin/users", params={"token_status": "active", "page": 2, "page_size": 4})
        self.assertEqual(r_act.status_code, 200)
        ba = r_act.json()
        self.assertEqual(ba["total"], 10)
        self.assertEqual(ba["total_pages"], 3)
        self.assertEqual(ba["page"], 2)
        self.assertEqual(len(ba["items"]), 4)
        self.assertTrue(all(it["token_status"] == "active" for it in ba["items"]))
        self.assertEqual(ba["summary"]["total_users"], 26)

        # 兼容旧版 limit 参数
        r_lim = self.client.get("/api/admin/users", params={"limit": 10})
        self.assertEqual(len(r_lim.json()["items"]), 10)

    def test_api_request_logs_retention_ttl_per_user_and_global_caps(self) -> None:
        uid_a, kid_a = self._seed_user("heavy@example.com", token_status="active")
        uid_b, kid_b = self._seed_user("light@example.com", token_status="active")
        assert kid_a is not None and kid_b is not None

        old_day = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
        old_iso = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        recent_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

        # 写入 10 天前的日聚合统计 + 15 条超期明细日志 + 6 条近期明细日志
        with vpp_store.db() as c:
            c.execute(
                "INSERT INTO api_usage_daily(api_key_id, user_id, day, request_count, error_count, cache_hit_count) VALUES (?, ?, ?, 12345, 5, 10000)",
                (kid_a, uid_a, old_day),
            )
            for i in range(15):
                c.execute(
                    """
                    INSERT INTO api_request_logs(api_key_id, user_id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at)
                    VALUES (?, ?, 'k', '/api/v1/meteo/weather', ?, 200, 12, 1, 'rest', ?)
                    """,
                    (kid_a, uid_a, f"old={i}", old_iso),
                )
            for i in range(6):
                c.execute(
                    """
                    INSERT INTO api_request_logs(api_key_id, user_id, key_name, endpoint, params_summary, status_code, latency_ms, cache_hit, client_type, created_at)
                    VALUES (?, ?, 'k', '/api/v1/meteo/weather', ?, 200, 15, 0, 'rest', ?)
                    """,
                    (kid_b, uid_b, f"recent={i}", recent_iso),
                )

        # 1. 按 7 天 TTL 清理：超期 15 条全部清除，近期 6 条保留，且 api_usage_daily 永久汇总不受影响
        res = open_api_store.prune_request_logs(retention_days=7, max_total=10000)
        self.assertEqual(res["deleted_expired"], 15)
        self.assertEqual(res["deleted_overflow"], 0)
        self.assertEqual(res["remaining"], 6)
        with vpp_store.db() as c:
            daily_cnt = c.execute(
                "SELECT request_count FROM api_usage_daily WHERE api_key_id=? AND day=?",
                (kid_a, old_day),
            ).fetchone()["request_count"]
            self.assertEqual(daily_cnt, 12345)

        # 2. 单用户高频调用（模拟重度脚本）：明细受 MAX_LOGS_PER_USER 封顶，但日汇总精准累计
        with patch.object(open_api_store, "MAX_LOGS_PER_USER", 15), patch.object(open_api_store, "_LOG_USER_PRUNE_BATCH", 5):
            for i in range(40):
                open_api_store.record_usage(
                    api_key_id=kid_a,
                    user_id=uid_a,
                    key_name="专属 Token",
                    endpoint="/api/v1/meteo/power-forecast",
                    params_summary=f"idx={i}",
                    status_code=200,
                    latency_ms=20,
                    cache_hit=True,
                    client_type="rest",
                )
        with vpp_store.db() as c:
            cnt_a = c.execute("SELECT COUNT(*) FROM api_request_logs WHERE user_id=?", (uid_a,)).fetchone()[0]
            cnt_b = c.execute("SELECT COUNT(*) FROM api_request_logs WHERE user_id=?", (uid_b,)).fetchone()[0]
            today_cnt_a = c.execute(
                "SELECT request_count FROM api_usage_daily WHERE api_key_id=? AND day=?",
                (kid_a, open_api_store._today_cn()),
            ).fetchone()["request_count"]
        self.assertEqual(cnt_a, 15)
        self.assertEqual(cnt_b, 6)  # 另一用户未被挤掉
        self.assertEqual(today_cnt_a, 40)

        # 3. 全局封顶清理
        res_cap = open_api_store.prune_request_logs(retention_days=7, max_total=10)
        self.assertEqual(res_cap["deleted_overflow"], 11)
        self.assertEqual(res_cap["remaining"], 10)

    def test_admin_api_stats_and_api_logs_pagination_search_and_retention(self) -> None:
        uid, kid = self._seed_user("dev@example.com", token_status="active")
        assert kid is not None
        for i in range(25):
            open_api_store.record_usage(
                api_key_id=kid,
                user_id=uid,
                key_name="专属 Token",
                endpoint="/api/v1/meteo/power-forecast" if i % 2 == 0 else "/api/v1/meteo/spot-price",
                params_summary=f"city=nanjing&seq={i}",
                status_code=500 if i < 5 else 200,
                latency_ms=30 + i,
                cache_hit=(i % 3 == 0),
                client_type="mcp" if i < 4 else "rest",
            )

        r_stats = self.client.get("/api/admin/api-stats", params={"days": 14})
        self.assertEqual(r_stats.status_code, 200)
        bs = r_stats.json()
        self.assertEqual(len(bs["recent_logs"]), 20)
        self.assertEqual(bs["logs_pagination"]["total"], 25)
        self.assertEqual(bs["logs_pagination"]["page"], 1)
        self.assertEqual(bs["logs_pagination"]["page_size"], 20)
        self.assertEqual(bs["logs_pagination"]["total_pages"], 2)
        self.assertEqual(bs["retention"]["retention_days"], open_api_store.LOG_RETENTION_DAYS)
        self.assertEqual(bs["retention"]["current_log_count"], 25)

        r_p2 = self.client.get("/api/admin/api-logs", params={"days": 14, "page": 2, "page_size": 20})
        self.assertEqual(r_p2.status_code, 200)
        bp2 = r_p2.json()
        self.assertEqual(bp2["page"], 2)
        self.assertEqual(bp2["total"], 25)
        self.assertEqual(len(bp2["items"]), 5)

        r_err = self.client.get("/api/admin/api-logs", params={"days": 14, "errors_only": "true"})
        self.assertEqual(r_err.status_code, 200)
        self.assertEqual(r_err.json()["total"], 5)
        self.assertTrue(all(it["status_code"] >= 400 for it in r_err.json()["items"]))

        r_q = self.client.get("/api/admin/api-logs", params={"days": 14, "q": "spot-price"})
        self.assertEqual(r_q.status_code, 200)
        self.assertEqual(r_q.json()["total"], 12)

        r_mcp = self.client.get("/api/admin/api-logs", params={"days": 14, "client_type": "mcp"})
        self.assertEqual(r_mcp.status_code, 200)
        self.assertEqual(r_mcp.json()["total"], 4)
        self.assertTrue(all(it["client_type"] == "mcp" for it in r_mcp.json()["items"]))

    def test_admin_api_stats_dual_track_tile_rollups_and_channel_filter(self) -> None:
        uid, kid = self._seed_user("tiledev@example.com", token_status="active")
        assert kid is not None
        tile_key = open_api_store.create_key(
            uid,
            "前端地图瓦片",
            scope="tiles_only",
            allowed_referers=["map.example.com"],
        )

        # 写入 6 次常规数据接口（高延迟 120ms，2 次异常）与 2 次 MCP 调用
        for i in range(6):
            open_api_store.record_usage(
                api_key_id=kid,
                user_id=uid,
                key_name="专属 Token",
                endpoint="/api/v1/meteo/weather",
                params_summary=f"beijing-{i}",
                status_code=500 if i < 2 else 200,
                latency_ms=120,
                cache_hit=(i >= 3),
                client_type="rest",
            )
        for i in range(2):
            open_api_store.record_usage(
                api_key_id=kid,
                user_id=uid,
                key_name="专属 Token",
                endpoint="/mcp/get_city_weather",
                params_summary=f"mcp-{i}",
                status_code=200,
                latency_ms=80,
                cache_hit=True,
                client_type="mcp",
            )

        # 写入少量鉴权瓦片（远低于 50 张批上限，故意不传 force_flush，验证查询后台自动落库不漏记）
        for _ in range(12):
            open_api_store.record_tile_usage_batched(
                api_key_id=tile_key["id"],
                user_id=uid,
                key_name=tile_key["name"],
                tile_target="ifs01/temperature",
                summary="ifs01/temperature",
                client_type="tile",
            )
        for _ in range(5):
            open_api_store.record_tile_usage_batched(
                api_key_id=tile_key["id"],
                user_id=uid,
                key_name=tile_key["name"],
                tile_target="himawari9/sat_infrared",
                summary="himawari9/sat_infrared",
                client_type="tile",
            )

        r = self.client.get("/api/admin/api-stats", params={"days": 14})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        summary = body["summary"]
        self.assertEqual(summary["data_calls"], 8)
        self.assertEqual(summary["tile_calls"], 17)
        self.assertEqual(summary["total_calls"], 25)
        self.assertEqual(summary["active_tile_keys"], 1)
        self.assertEqual(summary["total_errors"], 2)
        # 延迟只统计数据/AI 接口（80ms / 120ms），不被瓦片 1ms 缓存批记录拉低
        self.assertGreaterEqual(summary["avg_latency_ms"], 100)
        self.assertEqual(summary["p95_latency_ms"], 120)

        # 按模型×图层精准拆解瓦片张数
        tile_layers = {it["key"]: it["count"] for it in body["tile_layers"]}
        self.assertEqual(tile_layers, {"ifs01/temperature": 12, "himawari9/sat_infrared": 5})

        # 通道占比按真实请求数/瓦片张数汇总（而非明细日志行数）
        clients = {it["client"]: it["count"] for it in body["clients"]}
        self.assertEqual(clients["tile"], 17)
        self.assertEqual(clients["rest"], 6)
        self.assertEqual(clients["mcp"], 2)

        # 活跃用户 Top 10 同时给出数据次与瓦片张数
        user_row = next(u for u in body["top_users"] if u["email"] == "tiledev@example.com")
        self.assertEqual(user_row["data_calls"], 8)
        self.assertEqual(user_row["tile_calls"], 17)
        self.assertEqual(user_row["errors"], 2)

        # 明细日志支持 client_type=tile 精准筛选
        r_tile_logs = self.client.get("/api/admin/api-logs", params={"days": 14, "client_type": "tile"})
        self.assertEqual(r_tile_logs.status_code, 200)
        self.assertEqual(r_tile_logs.json()["total"], 2)
        self.assertTrue(all(it["client_type"] == "tile" for it in r_tile_logs.json()["items"]))

    def test_admin_feedback_pagination(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with vpp_store.db() as c:
            for i in range(25):
                c.execute(
                    """
                    INSERT INTO site_feedback(
                        category, message, contact, page, page_url, viewport,
                        user_id, user_email, ip, user_agent, screenshot_name,
                        status, admin_note, created_at, updated_at
                    ) VALUES ('bug', ?, '', 'home', '/', '', ?, 'admin@example.com', '127.0.0.1', 'ua', '', 'open', '', ?, ?)
                    """,
                    (f"反馈消息 #{i}", self.admin_id, now_iso, now_iso),
                )

        r1 = self.client.get("/api/admin/feedback")
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertEqual(b1["total"], 25)
        self.assertEqual(b1["page"], 1)
        self.assertEqual(b1["page_size"], 20)
        self.assertEqual(b1["total_pages"], 2)
        self.assertEqual(len(b1["items"]), 20)

        r2 = self.client.get("/api/admin/feedback", params={"page": 2, "page_size": 20})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(r2.json()["items"]), 5)

        # 兼容侧边栏角标只取 1 条的请求
        r_badge = self.client.get("/api/admin/feedback", params={"status": "open", "limit": 1})
        self.assertEqual(r_badge.status_code, 200)
        self.assertEqual(len(r_badge.json()["items"]), 1)
        self.assertEqual(r_badge.json()["summary"]["open"], 25)

    def test_admin_download_logs_and_station_candidates_pagination(self) -> None:
        dataset_export._ensure_download_log_table()
        for i in range(25):
            dataset_export.record_download_log(
                user_id=100 + i,
                user_email=f"dl{i:02d}@example.com",
                auth_via="cookie" if i % 2 == 0 else "token",
                dataset="centralized" if i < 15 else "distributed_counties",
                fmt="csv" if i % 2 == 0 else "json",
                province="江苏省" if i < 7 else "",
                station_type="wind" if i < 5 else "",
                row_count=1000 + i,
                bytes_sent=50000 + i,
                ip="127.0.0.1",
            )

        r_dl = self.client.get("/api/admin/stations/dataset-downloads", params={"days": 14})
        self.assertEqual(r_dl.status_code, 200)
        bdl = r_dl.json()
        self.assertEqual(len(bdl["recent_logs"]), 20)
        self.assertEqual(bdl["logs_pagination"]["total"], 25)
        self.assertEqual(bdl["logs_pagination"]["total_pages"], 2)

        r_dl2 = self.client.get("/api/admin/stations/dataset-downloads/logs", params={"page": 2, "page_size": 20})
        self.assertEqual(r_dl2.status_code, 200)
        self.assertEqual(len(r_dl2.json()["items"]), 5)

        r_dl_q = self.client.get("/api/admin/stations/dataset-downloads/logs", params={"q": "江苏"})
        self.assertEqual(r_dl_q.status_code, 200)
        self.assertEqual(r_dl_q.json()["total"], 7)

        # 场站审计记录分页
        now_iso = datetime.now(timezone.utc).isoformat()
        with stations_store.db() as c:
            for i in range(25):
                c.execute(
                    """
                    INSERT INTO station_candidates(
                        dedup_action, name, type, capacity_kw, province, city, district,
                        location_hint, coord_precision, owner_name, project_status, source,
                        source_id, source_url, source_title, raw_excerpt, llm_reason,
                        confidence, review_status, created_at
                    ) VALUES ('insert', ?, 'wind', 100000, '江苏省', '', '', '', 'exact_plant', '', '并网', 'nea_jdlk', ?, '', '', '', '', 0.9, ?, ?)
                    """,
                    (f"测试风电场 {i}", f"src-{i}", "auto_merged" if i < 18 else "excluded", now_iso),
                )

        r_c1 = self.client.get("/api/admin/stations/candidates", params={"status": "all"})
        self.assertEqual(r_c1.status_code, 200)
        bc1 = r_c1.json()
        self.assertEqual(bc1["total"], 25)
        self.assertEqual(bc1["page"], 1)
        self.assertEqual(bc1["page_size"], 20)
        self.assertEqual(bc1["total_pages"], 2)
        self.assertEqual(bc1["count"], 20)

        r_c2 = self.client.get("/api/admin/stations/candidates", params={"status": "all", "page": 2, "page_size": 20})
        self.assertEqual(r_c2.status_code, 200)
        self.assertEqual(r_c2.json()["count"], 5)


if __name__ == "__main__":
    unittest.main()
