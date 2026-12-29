from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import feedback_api
from app.vpp import auth as vpp_auth
from app.vpp import store as vpp_store

# 1x1 透明合法 PNG 二进制
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TINY_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")


class FeedbackApiTests(unittest.TestCase):
    UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "vpp"
        self.patcher = patch.object(vpp_store, "ROOT", self.root)
        self.patcher.start()
        vpp_store._initialized.clear()
        feedback_api.reset_feedback_state()
        vpp_auth._failures.clear()
        vpp_auth._signups.clear()
        feedback_api.initialize()

        app = FastAPI()
        app.include_router(vpp_auth.router)
        app.include_router(feedback_api.router)
        self.client = TestClient(app)
        self.admin_email = sorted(vpp_auth.admin_emails())[0]

    def tearDown(self) -> None:
        self.patcher.stop()
        feedback_api.reset_feedback_state()
        self.temp.cleanup()

    def test_submit_with_screenshot_and_admin_lifecycle(self) -> None:
        # 1. 游客匿名提交带截图反馈
        r1 = self.client.post(
            "/api/feedback",
            json={
                "category": "data",
                "message": "山西某风电场装机容量显示偏小，附页面截图供核对。",
                "contact": "tester@example.com",
                "page": "grid-map",
                "page_url": "/#grid-map",
                "viewport": "1440x900",
                "screenshot": TINY_PNG_DATA_URL,
            },
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.10"},
        )
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertTrue(b1["ok"])
        self.assertTrue(b1["has_screenshot"])
        fb_id = b1["id"]

        # 2. 隐藏蜜罐字段命中时不入库
        r_spam = self.client.post(
            "/api/feedback",
            json={
                "category": "feature",
                "message": "spam content",
                "website": "https://spam.example",
            },
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.11"},
        )
        self.assertEqual(r_spam.status_code, 200)
        self.assertEqual(r_spam.json()["id"], 0)

        # 3. 伪造图片（如 SVG 伪装成 PNG MIME）必须拒绝
        fake_svg = "data:image/png;base64," + base64.b64encode(b"<svg onload=alert(1)></svg>").decode("ascii")
        r_bad = self.client.post(
            "/api/feedback",
            json={"category": "bug", "message": "伪造图片测试", "screenshot": fake_svg},
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.12"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # 4. 非管理员不能访问后台列表和私有截图
        self.assertEqual(self.client.get("/api/admin/feedback").status_code, 401)
        self.assertEqual(self.client.get(f"/api/admin/feedback/{fb_id}/screenshot").status_code, 401)

        # 注册普通用户后提交，自动关联 user_email，且无法访问后台（403）
        self.client.post(
            "/api/auth/register",
            json={"email": "normal@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.13"},
        )
        r2 = self.client.post(
            "/api/feedback",
            json={"category": "quota", "message": "希望能扩容 ERA5 每日额度", "page": "api-ai"},
            headers={"x-real-ip": "198.51.100.13"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(self.client.get("/api/admin/feedback").status_code, 403)

        # 5. 管理员登录查看、读取截图、更新状态与备注、删除清理磁盘文件
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/register",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.14"},
        )

        r_list = self.client.get("/api/admin/feedback")
        self.assertEqual(r_list.status_code, 200)
        data = r_list.json()
        self.assertEqual(data["summary"]["total"], 2)
        self.assertEqual(data["summary"]["open"], 2)
        by_id = {it["id"]: it for it in data["items"]}
        self.assertEqual(by_id[fb_id]["page_label"], "电力交易 · 电力全景图")
        self.assertEqual(by_id[r2.json()["id"]]["user_email"], "normal@example.com")
        self.assertEqual(by_id[r2.json()["id"]]["contact"], "normal@example.com")

        # 读取私有截图
        r_shot = self.client.get(f"/api/admin/feedback/{fb_id}/screenshot")
        self.assertEqual(r_shot.status_code, 200)
        self.assertEqual(r_shot.headers.get("content-type"), "image/png")
        self.assertEqual(r_shot.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_shot.content, TINY_PNG)

        # 更新状态与备注
        r_upd = self.client.patch(
            f"/api/admin/feedback/{fb_id}",
            json={"status": "resolved", "admin_note": "已核对并修正容量"},
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["item"]["status"], "resolved")
        self.assertEqual(r_upd.json()["item"]["admin_note"], "已核对并修正容量")

        # 确认磁盘上截图存在，删除后同步清理
        files_before = list((self.root / "feedback_uploads").glob("fb_*.png"))
        self.assertEqual(len(files_before), 1)
        r_del = self.client.delete(f"/api/admin/feedback/{fb_id}")
        self.assertEqual(r_del.status_code, 200)
        files_after = list((self.root / "feedback_uploads").glob("fb_*.png"))
        self.assertEqual(len(files_after), 0)

    def test_hourly_rate_limit_blocks_spam_ip(self) -> None:
        for i in range(feedback_api.IP_HOURLY_LIMIT):
            r = self.client.post(
                "/api/feedback",
                json={"category": "feature", "message": f"第 {i + 1} 条建议"},
                headers={"x-real-ip": "198.51.100.55"},
            )
            self.assertEqual(r.status_code, 200)
        r_block = self.client.post(
            "/api/feedback",
            json={"category": "feature", "message": "超频提交"},
            headers={"x-real-ip": "198.51.100.55"},
        )
        self.assertEqual(r_block.status_code, 429)
        self.assertIn("Retry-After", r_block.headers)


if __name__ == "__main__":
    unittest.main()
