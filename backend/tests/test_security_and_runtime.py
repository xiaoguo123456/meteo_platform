"""针对安全加固、SSRF 防护、限流有界 LRU、任务监督器、角色拆分与 SQLite 在线备份的单元测试。"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import main as app_main
from app import net_security, runtime, site_forecast
from app.open_api import api as open_api_api
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store


class NetSecurityTests(unittest.TestCase):
    def test_is_public_ip_blocks_private_cgnat_and_mapped_v6(self):
        blocked = [
            "127.0.0.1",
            "10.0.0.5",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "100.127.255.254",
            "::1",
            "fc00::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "0.0.0.0",
        ]
        for addr in blocked:
            with self.subTest(addr=addr):
                self.assertFalse(net_security.is_public_ip(addr))

        for pub in ("1.1.1.1", "8.8.8.8", "2606:4700:4700::1111"):
            with self.subTest(pub=pub):
                self.assertTrue(net_security.is_public_ip(pub))

    def test_assert_public_url_rejects_internal_credentials_and_scheme(self):
        for bad in (
            "ftp://example.com/a",
            "http://user:pass@example.com/",
            "http://127.0.0.1:8000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.10/secret",
            "http://metadata.google.internal/",
            "http://service.local/api",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    net_security.assert_public_url(bad)

        with self.assertRaises(ValueError):
            net_security.assert_public_url("http://example.com/hook", require_https=True)
        self.assertEqual(
            net_security.assert_public_url("https://example.com/hook", require_https=True),
            "https://example.com/hook",
        )

    def test_bounded_window_limiter_enforces_limit_and_lru_cap(self):
        lim = net_security.BoundedWindowLimiter(max_keys=3)
        ok1, c1, _ = lim.check_and_record("k1", 60, 2)
        ok2, c2, _ = lim.check_and_record("k1", 60, 2)
        ok3, c3, retry = lim.check_and_record("k1", 60, 2)
        self.assertTrue(ok1 and ok2)
        self.assertFalse(ok3)
        self.assertEqual((c1, c2, c3), (1, 2, 2))
        self.assertGreaterEqual(retry, 1)
        # LRU cap keeps size bounded at 3
        lim.record("k2", 60)
        lim.record("k3", 60)
        lim.record("k4", 60)
        self.assertLessEqual(len(lim), 3)


class PublicOriginAndAuthTests(unittest.TestCase):
    def test_public_origin_ignores_x_forwarded_host_injection(self):
        class DummyReq:
            def __init__(self, headers, scheme="https"):
                self.headers = headers
                self.url = type("U", (), {"scheme": scheme})()

        req = DummyReq(
            {
                "host": "meteo.weishenai.cn",
                "x-forwarded-host": "evil.attacker.example",
                "x-forwarded-proto": "https",
            }
        )
        with mock.patch.dict(os.environ, {"METEO_PUBLIC_ORIGIN": ""}, clear=False):
            from app.config import get_settings

            get_settings.cache_clear()
            try:
                self.assertEqual(open_api_api._public_origin(req), "https://meteo.weishenai.cn")
            finally:
                get_settings.cache_clear()

        with mock.patch.dict(os.environ, {"METEO_PUBLIC_ORIGIN": "https://meteo.weishenai.cn/"}, clear=False):
            from app.config import get_settings

            get_settings.cache_clear()
            try:
                bad_req = DummyReq({"host": "spoofed.invalid"})
                self.assertEqual(open_api_api._public_origin(bad_req), "https://meteo.weishenai.cn")
            finally:
                get_settings.cache_clear()

    def test_unknown_station_lookup_does_not_nuke_forecast_cache(self):
        sentinel = ("zhangbei-wind", "gfs", False)
        site_forecast._FORECAST_CACHE[sentinel] = (1e12, {"ok": True})
        try:
            with self.assertRaises(ValueError):
                site_forecast._station("nonexistent-station-xyz-999")
            self.assertIn(sentinel, site_forecast._FORECAST_CACHE)
        finally:
            site_forecast._FORECAST_CACHE.pop(sentinel, None)

    def test_site_stations_post_requires_auth_and_works_when_logged_in(self):
        from app.config import get_settings

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig_vpp_root = vpp_store.ROOT
            vpp_store.ROOT = root / "vpp"
            vpp_auth._failures.clear()
            vpp_auth._signups.clear()
            app_main._SITE_CREATE_LIMITER.clear()
            try:
                with mock.patch.dict(os.environ, {"METEO_DATA_DIR": str(root)}, clear=False):
                    get_settings.cache_clear()
                    site_forecast.reload_station_catalog()
                    vpp_store.initialize()
                    client = TestClient(app_main.app)
                    payload = {
                        "name": "测试风电场",
                        "type": "wind",
                        "capacity_kw": 50000,
                        "latitude": 40.5,
                        "longitude": 115.2,
                        "province": "河北省",
                        "city": "张家口",
                    }
                    unauth = client.post("/api/site-stations", json=payload)
                    self.assertEqual(unauth.status_code, 401)

                    reg = client.post(
                        "/api/auth/register",
                        json={"email": "station-owner@example.com", "password": "StrongPassword123"},
                    )
                    self.assertEqual(reg.status_code, 200)
                    created = client.post("/api/site-stations", json=payload)
                    self.assertEqual(created.status_code, 200)
                    body = created.json()
                    self.assertEqual(body["name"], "测试风电场")
                    self.assertTrue(body["id"].startswith("custom-"))
            finally:
                vpp_store.ROOT = orig_vpp_root
                get_settings.cache_clear()
                site_forecast.reload_station_catalog()
                vpp_auth._failures.clear()
                vpp_auth._signups.clear()
                app_main._SITE_CREATE_LIMITER.clear()

    def test_health_endpoints_return_readiness_payload(self):
        client = TestClient(app_main.app)
        live = client.get("/api/health/live")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.json()["status"], "ok")

        ready = client.get("/api/health")
        self.assertEqual(ready.status_code, 200)
        data = ready.json()
        self.assertIn(data["status"], ("ok", "degraded"))
        self.assertTrue(data["db_ok"])
        self.assertIn("role", data)


class RuntimeAndBackupTests(unittest.TestCase):
    def test_task_supervisor_handles_oneshot_and_daemon_stop(self):
        async def run():
            stop_ev = asyncio.Event()
            sup = runtime.TaskSupervisor(stop_event=stop_ev)
            hits = []

            async def one():
                hits.append("one")

            async def daemon():
                hits.append("daemon")
                await asyncio.sleep(60)

            sup.start("one", one, oneshot=True)
            sup.start("daemon", daemon)
            await asyncio.sleep(0.05)
            snap = sup.snapshot()
            self.assertEqual(snap["one"]["status"], "completed")
            self.assertEqual(snap["daemon"]["status"], "running")
            stop_ev.set()
            await sup.stop(timeout=2.0)
            self.assertEqual(hits.count("one"), 1)

        asyncio.run(run())

    def test_backup_sqlite_script_creates_verified_archive(self):
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "backup_sqlite.py"
        spec = importlib.util.spec_from_file_location("backup_sqlite", script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            dest_dir = root / "backups"
            (data_dir / "vpp").mkdir(parents=True)
            db_file = data_dir / "vpp" / "vpp.sqlite"
            conn = sqlite3.connect(db_file)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
                conn.execute("INSERT INTO t VALUES (1, 'hello')")
                conn.commit()
            finally:
                conn.close()
            (data_dir / "site_stations.json").write_text("[]", encoding="utf-8")

            dest_dir.mkdir(parents=True, exist_ok=True)
            stale = dest_dir / "qingchuan-backup-20200101T000000Z.tar.gz"
            stale.write_bytes(b"old")
            old_ts = time.time() - 4 * 86400
            os.utime(stale, (old_ts, old_ts))
            recent = dest_dir / "qingchuan-backup-20261228T000000Z.tar.gz"
            recent.write_bytes(b"recent")
            recent_ts = time.time() - 1 * 86400
            os.utime(recent, (recent_ts, recent_ts))

            archive = mod.run_backup(data_dir, dest_dir)
            self.assertTrue(archive.exists())
            self.assertFalse(stale.exists())
            self.assertTrue(recent.exists())
            with tarfile.open(archive, "r:gz") as tar:
                names = tar.getnames()
            self.assertIn("vpp/vpp.sqlite", names)
            self.assertIn("site_stations.json", names)

    def test_backup_sqlite_rclone_uses_copyto_with_object_target(self):
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "backup_sqlite.py"
        spec = importlib.util.spec_from_file_location("backup_sqlite_upload", script_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with mock.patch.object(mod.shutil, "which", side_effect=lambda cmd: "/usr/bin/rclone" if cmd == "rclone" else None), \
             mock.patch.object(mod.subprocess, "run") as mock_run:
            mod._upload_remote(Path("/var/backups/qingchuan/a.tar.gz"), "r2:qingchuan-backups/sqlite/")
            mock_run.assert_called_once_with(
                ["rclone", "copyto", "/var/backups/qingchuan/a.tar.gz", "r2:qingchuan-backups/sqlite/a.tar.gz"],
                check=True,
            )

    def test_task_supervisor_initial_delay_and_trim_memory(self):
        async def run():
            stop_ev = asyncio.Event()
            sup = runtime.TaskSupervisor(stop_event=stop_ev)
            ran = []

            async def delayed_job():
                ran.append("ran")

            sup.start("delayed", delayed_job, oneshot=True, initial_delay=0.04)
            await asyncio.sleep(0.01)
            self.assertEqual(ran, [])
            await asyncio.sleep(0.06)
            self.assertEqual(ran, ["ran"])
            self.assertEqual(sup.snapshot()["delayed"]["status"], "completed")
            await sup.stop(timeout=2.0)

        asyncio.run(run())
        runtime.trim_process_memory()

    def test_worker_skips_grid_limits_when_urls_unconfigured(self):
        from app.config import Settings

        recorded: list[tuple[str, float]] = []

        class FakeSupervisor:
            def start(self, name, factory, *, oneshot=False, initial_delay=0.0):
                recorded.append((name, initial_delay))

        empty_settings = Settings(grid_limits_url="", grid_history_url="", grid_sources_enabled=False)
        with mock.patch("app.config.get_settings", return_value=empty_settings):
            runtime.start_worker_tasks(FakeSupervisor())
        names = [n for n, _ in recorded]
        self.assertNotIn("grid_limits", names)
        self.assertIn("nwp_sync", names)
        self.assertIn("ensemble_sync", names)

        recorded.clear()
        configured = Settings(grid_limits_url="https://example.com/limits.csv", grid_history_url="", grid_sources_enabled=False)
        with mock.patch("app.config.get_settings", return_value=configured):
            runtime.start_worker_tasks(FakeSupervisor())
        self.assertIn("grid_limits", [n for n, _ in recorded])


if __name__ == "__main__":
    unittest.main()
