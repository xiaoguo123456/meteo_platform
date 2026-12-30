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
        # 1. 未登录游客提交反馈必须拦截（401），确保每条反馈均可站内回复
        r_unauth = self.client.post(
            "/api/feedback",
            json={
                "category": "data",
                "message": "游客尝试提交反馈",
                "contact": "tester@example.com",
            },
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.10"},
        )
        self.assertEqual(r_unauth.status_code, 401)

        # 2. 注册普通用户后提交带截图反馈，自动关联 user_email
        self.client.post(
            "/api/auth/register",
            json={"email": "normal@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.13"},
        )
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
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.13"},
        )
        self.assertEqual(r1.status_code, 200)
        b1 = r1.json()
        self.assertTrue(b1["ok"])
        self.assertTrue(b1["has_screenshot"])
        fb_id = b1["id"]

        # 3. 隐藏蜜罐字段命中时不入库
        r_spam = self.client.post(
            "/api/feedback",
            json={
                "category": "feature",
                "message": "spam content",
                "website": "https://spam.example",
            },
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.13"},
        )
        self.assertEqual(r_spam.status_code, 200)
        self.assertEqual(r_spam.json()["id"], 0)

        # 4. 伪造图片（如 SVG 伪装成 PNG MIME）必须拒绝
        fake_svg = "data:image/png;base64," + base64.b64encode(b"<svg onload=alert(1)></svg>").decode("ascii")
        r_bad = self.client.post(
            "/api/feedback",
            json={"category": "bug", "message": "伪造图片测试", "screenshot": fake_svg},
            headers={"user-agent": self.UA, "x-real-ip": "198.51.100.13"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # 5. 普通用户提交不填 contact 时默认回填登录邮箱，且无法访问管理后台（403）
        r2 = self.client.post(
            "/api/feedback",
            json={"category": "quota", "message": "希望能扩容 ERA5 每日额度", "page": "api-ai"},
            headers={"x-real-ip": "198.51.100.13"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(self.client.get("/api/admin/feedback").status_code, 403)
        self.assertEqual(self.client.get(f"/api/admin/feedback/{fb_id}/screenshot").status_code, 403)

        # 6. 退出登录后访问管理后台返回 401
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/admin/feedback").status_code, 401)
        self.assertEqual(self.client.get(f"/api/admin/feedback/{fb_id}/screenshot").status_code, 401)

        # 7. 管理员登录查看、读取截图、更新状态与备注、删除清理磁盘文件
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
        self.assertEqual(by_id[fb_id]["user_email"], "normal@example.com")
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
        self.client.post(
            "/api/auth/register",
            json={"email": "spammer@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.55"},
        )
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

    def test_in_site_reply_read_lifecycle_and_user_isolation(self) -> None:
        # 1. 未登录不能读取 /api/feedback/mine
        self.assertEqual(self.client.get("/api/feedback/mine").status_code, 401)
        self.assertEqual(self.client.post("/api/feedback/mine/read").status_code, 401)

        # 2. 写入一条历史匿名记录（模拟旧库遗留），验证后台仍拒绝站内回复
        with vpp_store.db() as c:
            cur = c.execute(
                """
                INSERT INTO site_feedback(
                    category, message, contact, user_id, user_email, status, created_at, updated_at
                )
                VALUES('feature', '历史匿名反馈', 'guest@example.com', NULL, '', 'open',
                       '2026-12-30T08:00:00+00:00', '2026-12-30T08:00:00+00:00')
                """
            )
            guest_fb_id = int(cur.lastrowid)

        # 3. 用户 A 登录并提交带截图反馈
        self.client.post(
            "/api/auth/register",
            json={"email": "alice@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.21"},
        )
        r_alice = self.client.post(
            "/api/feedback",
            json={
                "category": "feature",
                "message": "这些通道数据是怎么获取的呀",
                "page": "grid-map",
                "screenshot": TINY_PNG_DATA_URL,
            },
            headers={"x-real-ip": "198.51.100.21"},
        )
        self.assertEqual(r_alice.status_code, 200)
        alice_fb_id = r_alice.json()["id"]

        # 4. 管理员登录：验证历史匿名反馈不可站内回复，已登录反馈可回复并写内部备注
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/register",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.22"},
        )
        r_guest_reply = self.client.patch(
            f"/api/admin/feedback/{guest_fb_id}",
            json={"admin_reply": "给匿名游客发站内回复"},
        )
        self.assertEqual(r_guest_reply.status_code, 400)

        r_reply = self.client.patch(
            f"/api/admin/feedback/{alice_fb_id}",
            json={
                "status": "resolved",
                "admin_note": "仅内部可见：已按公开资料口径回复",
                "admin_reply": "静态台账来自能源局等公开资料，逐时潮流由调度模型推演。",
            },
        )
        self.assertEqual(r_reply.status_code, 200)
        replied_item = r_reply.json()["item"]
        self.assertTrue(replied_item["has_reply"])
        self.assertTrue(replied_item["reply_unread"])
        self.assertTrue(replied_item["can_reply"])
        self.assertTrue(replied_item["replied_at"])
        self.assertEqual(replied_item["reply_read_at"], "")

        # 管理员可通过回复关键词检索，summary.replied 计数正确
        r_search = self.client.get("/api/admin/feedback?q=调度模型推演")
        self.assertEqual(r_search.status_code, 200)
        self.assertEqual(r_search.json()["summary"]["replied"], 1)
        self.assertEqual(len(r_search.json()["items"]), 1)

        # 5. 用户 B 登录：严格隔离，不能看到用户 A 的反馈与截图
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/register",
            json={"email": "bob@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.23"},
        )
        r_bob = self.client.get("/api/feedback/mine")
        self.assertEqual(r_bob.status_code, 200)
        self.assertEqual(r_bob.json()["total"], 0)
        self.assertEqual(r_bob.json()["unread_count"], 0)
        self.assertEqual(self.client.get(f"/api/feedback/mine/{alice_fb_id}/screenshot").status_code, 404)

        # 6. 用户 A 重新登录：看到 1 条未读回复、可查看自己截图，且响应严格不泄露 admin_note / ip
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.21"},
        )
        r_mine = self.client.get("/api/feedback/mine")
        self.assertEqual(r_mine.status_code, 200)
        mine_data = r_mine.json()
        self.assertEqual(mine_data["total"], 1)
        self.assertEqual(mine_data["unread_count"], 1)
        my_item = mine_data["items"][0]
        self.assertEqual(my_item["id"], alice_fb_id)
        self.assertTrue(my_item["unread"])
        self.assertIn("调度模型推演", my_item["admin_reply"])
        self.assertNotIn("admin_note", my_item)
        self.assertNotIn("ip", my_item)
        self.assertNotIn("user_agent", my_item)

        r_my_shot = self.client.get(f"/api/feedback/mine/{alice_fb_id}/screenshot")
        self.assertEqual(r_my_shot.status_code, 200)
        self.assertEqual(r_my_shot.content, TINY_PNG)

        # 7. 用户 A 标记已读后，未读数归零
        r_read = self.client.post("/api/feedback/mine/read", json={"ids": [alice_fb_id]})
        self.assertEqual(r_read.status_code, 200)
        self.assertEqual(r_read.json()["marked"], 1)
        self.assertEqual(r_read.json()["unread_count"], 0)
        self.assertEqual(self.client.get("/api/feedback/mine").json()["unread_count"], 0)

        # 8. 管理员查看已读状态；仅改备注不重置已读；编辑回复内容会重新标为未读；撤回回复清空状态
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.22"},
        )
        r_note_only = self.client.patch(
            f"/api/admin/feedback/{alice_fb_id}",
            json={"admin_note": "更新内部备注"},
        )
        self.assertEqual(r_note_only.status_code, 200)
        self.assertFalse(r_note_only.json()["item"]["reply_unread"])
        self.assertTrue(r_note_only.json()["item"]["reply_read_at"])

        r_edit = self.client.patch(
            f"/api/admin/feedback/{alice_fb_id}",
            json={"admin_reply": "补充说明：点开任意通道的「容量依据」即可查看官方原文。"},
        )
        self.assertEqual(r_edit.status_code, 200)
        self.assertTrue(r_edit.json()["item"]["reply_unread"])
        self.assertEqual(r_edit.json()["item"]["reply_read_at"], "")

        r_clear = self.client.patch(
            f"/api/admin/feedback/{alice_fb_id}",
            json={"admin_reply": ""},
        )
        self.assertEqual(r_clear.status_code, 200)
        self.assertFalse(r_clear.json()["item"]["has_reply"])
        self.assertFalse(r_clear.json()["item"]["reply_unread"])
        self.assertEqual(r_clear.json()["item"]["replied_at"], "")

    def test_legacy_table_migration_adds_reply_columns(self) -> None:
        # 模拟旧库（缺少 admin_reply / replied_at / reply_read_at 列）平滑迁移
        with vpp_store.db() as c:
            c.executescript(
                """
                DROP TABLE site_feedback;
                CREATE TABLE site_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    message TEXT NOT NULL,
                    contact TEXT NOT NULL DEFAULT '',
                    page TEXT NOT NULL DEFAULT '',
                    page_url TEXT NOT NULL DEFAULT '',
                    viewport TEXT NOT NULL DEFAULT '',
                    user_id INTEGER,
                    user_email TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    screenshot_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    admin_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO site_feedback(category, message, user_id, user_email, created_at, updated_at)
                VALUES('feature', '旧表遗留记录', 1, 'legacy@example.com', '2026-12-30T08:00:00+00:00', '2026-12-30T08:00:00+00:00');
                """
            )
        feedback_api.reset_feedback_state()
        feedback_api.initialize()
        with vpp_store.db() as c:
            cols = {str(r[1]) for r in c.execute("PRAGMA table_info(site_feedback)").fetchall()}
            row = c.execute("SELECT admin_reply, replied_at, reply_read_at FROM site_feedback WHERE id = 1").fetchone()
        self.assertTrue({"admin_reply", "replied_at", "reply_read_at", "admin_read_at"}.issubset(cols))
        self.assertEqual(row["admin_reply"], "")
        self.assertEqual(row["replied_at"], "")
        self.assertEqual(row["reply_read_at"], "")

    def test_multi_turn_conversation_and_auto_reopen(self) -> None:
        # 1. 用户 A 登录并提交反馈
        self.client.post(
            "/api/auth/register",
            json={"email": "thread_a@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.31"},
        )
        r_fb = self.client.post(
            "/api/feedback",
            json={"category": "feature", "message": "第一轮：请问通道数据怎么来的？", "page": "grid-map"},
            headers={"x-real-ip": "198.51.100.31"},
        )
        self.assertEqual(r_fb.status_code, 200)
        fb_id = r_fb.json()["id"]

        # 2. 管理员追加第一条回复并标记已解决
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/register",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.32"},
        )
        r_admin1 = self.client.post(
            f"/api/admin/feedback/{fb_id}/messages",
            json={"body": "第一条官方回复：来自公开资料与调度模型。", "status": "resolved"},
        )
        self.assertEqual(r_admin1.status_code, 200)
        it1 = r_admin1.json()["item"]
        self.assertEqual(it1["status"], "resolved")
        self.assertEqual(it1["message_count"], 2)
        self.assertTrue(it1["reply_unread"])
        self.assertFalse(it1["admin_unread"])

        # 3. 用户 A 登录查看、标已读，并发送带截图的追问 -> 自动重新激活为 open
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": "thread_a@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.31"},
        )
        r_mine1 = self.client.get("/api/feedback/mine")
        self.assertEqual(r_mine1.json()["unread_count"], 1)
        self.assertEqual(len(r_mine1.json()["items"][0]["messages"]), 1)

        r_fu = self.client.post(
            f"/api/feedback/mine/{fb_id}/messages",
            json={"body": "第二轮追问：能看某条特高压历史数据吗？", "screenshot": TINY_PNG_DATA_URL},
            headers={"x-real-ip": "198.51.100.31"},
        )
        self.assertEqual(r_fu.status_code, 200)
        fu_msg = r_fu.json()["message"]
        fu_item = r_fu.json()["item"]
        self.assertEqual(fu_item["status"], "open")  # 已解决被追问后自动重开
        self.assertEqual(fu_item["message_count"], 3)
        self.assertFalse(fu_item["unread"])
        self.assertTrue(fu_msg["has_screenshot"])

        # 用户本人可查看自己的追问截图
        r_u_shot = self.client.get(fu_msg["screenshot_url"])
        self.assertEqual(r_u_shot.status_code, 200)
        self.assertEqual(r_u_shot.content, TINY_PNG)

        # 4. 用户 B 无法往用户 A 工单追问，也无法看追问截图
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/register",
            json={"email": "thread_b@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.33"},
        )
        self.assertEqual(
            self.client.post(f"/api/feedback/mine/{fb_id}/messages", json={"body": "越权追问"}).status_code,
            404,
        )
        self.assertEqual(self.client.get(fu_msg["screenshot_url"]).status_code, 404)

        # 5. 管理员登录：看到 admin_unread=True、unread_followups=1、可按追问关键词搜索、可看截图、继续回复并支持撤回
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.32"},
        )
        r_adm_list = self.client.get("/api/admin/feedback?q=特高压历史数据")
        self.assertEqual(r_adm_list.status_code, 200)
        self.assertEqual(r_adm_list.json()["summary"]["unread_followups"], 1)
        self.assertEqual(len(r_adm_list.json()["items"]), 1)
        adm_it = r_adm_list.json()["items"][0]
        self.assertTrue(adm_it["admin_unread"])
        self.assertEqual(len(adm_it["messages"]), 2)
        adm_shot_url = adm_it["messages"][1]["screenshot_url"]
        self.assertEqual(self.client.get(adm_shot_url).content, TINY_PNG)

        # 管理员继续发送第二条回复
        r_admin2 = self.client.post(
            f"/api/admin/feedback/{fb_id}/messages",
            json={"body": "第二条官方回复：可以在通道详情里看 2024 年报电量。"},
        )
        self.assertEqual(r_admin2.status_code, 200)
        msg2_id = r_admin2.json()["message"]["id"]
        it2 = r_admin2.json()["item"]
        self.assertEqual(it2["message_count"], 4)
        self.assertFalse(it2["admin_unread"])
        self.assertTrue(it2["reply_unread"])

        # 管理员撤回第二条回复后，主表 admin_reply 回退到第一条回复
        r_withdraw = self.client.delete(f"/api/admin/feedback/{fb_id}/messages/{msg2_id}")
        self.assertEqual(r_withdraw.status_code, 200)
        self.assertIn("第一条官方回复", r_withdraw.json()["item"]["admin_reply"])
        self.assertEqual(r_withdraw.json()["item"]["message_count"], 3)

        # 归档后用户不能继续追问
        self.assertEqual(
            self.client.patch(f"/api/admin/feedback/{fb_id}", json={"status": "archived"}).status_code,
            200,
        )
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": "thread_a@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.31"},
        )
        self.assertEqual(
            self.client.post(f"/api/feedback/mine/{fb_id}/messages", json={"body": "归档后再问"}).status_code,
            400,
        )

        # 管理员删除工单时同步清理对话消息的截图文件
        self.client.post("/api/auth/logout")
        self.client.post(
            "/api/auth/login",
            json={"email": self.admin_email, "password": "adminpassword1"},
            headers={"x-real-ip": "198.51.100.32"},
        )
        self.assertEqual(len(list((self.root / "feedback_uploads").glob("fb_*.png"))), 1)
        self.assertEqual(self.client.delete(f"/api/admin/feedback/{fb_id}").status_code, 200)
        self.assertEqual(len(list((self.root / "feedback_uploads").glob("fb_*.png"))), 0)

    def test_contact_wechat_qr_requires_auth_and_legacy_reply_backfill(self) -> None:
        # 1. 未登录访问微信二维码接口严格返回 401
        self.assertEqual(self.client.get("/api/feedback/contact-qr").status_code, 401)

        # 2. 登录但未放置二维码文件时，mine 返回 has_contact_qr=False，二维码接口返回 404
        self.client.post(
            "/api/auth/register",
            json={"email": "qruser@example.com", "password": "password123"},
            headers={"x-real-ip": "198.51.100.41"},
        )
        r_no_qr = self.client.get("/api/feedback/mine")
        self.assertFalse(r_no_qr.json()["has_contact_qr"])
        self.assertIsNone(r_no_qr.json()["contact_qr_url"])
        self.assertEqual(self.client.get("/api/feedback/contact-qr").status_code, 404)

        # 3. 放置二维码文件后，登录用户可读（200 + private cache），未登录仍 401
        qr_file = self.root / "contact_wechat_qr.jpg"
        qr_bytes = b"\xff\xd8\xff\xe0dummy-jpeg-qr"
        qr_file.write_bytes(qr_bytes)

        r_has_qr = self.client.get("/api/feedback/mine")
        self.assertTrue(r_has_qr.json()["has_contact_qr"])
        self.assertEqual(r_has_qr.json()["contact_qr_url"], "/api/feedback/contact-qr")
        r_qr = self.client.get("/api/feedback/contact-qr")
        self.assertEqual(r_qr.status_code, 200)
        self.assertEqual(r_qr.headers.get("content-type"), "image/jpeg")
        self.assertEqual(r_qr.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_qr.content, qr_bytes)

        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/feedback/contact-qr").status_code, 401)

        # 4. 验证旧版仅填了 admin_reply 的记录在初始化时自动回填到 site_feedback_messages
        with vpp_store.db() as c:
            cur = c.execute(
                """
                INSERT INTO site_feedback(
                    category, message, user_id, user_email, status,
                    admin_reply, replied_at, created_at, updated_at
                )
                VALUES('feature', '旧版已回复记录', 1, 'qruser@example.com', 'resolved',
                       '旧版单条回复内容', '2026-12-30T09:00:00+00:00',
                       '2026-12-30T08:00:00+00:00', '2026-12-30T09:00:00+00:00')
                """
            )
            legacy_id = int(cur.lastrowid)
        feedback_api.reset_feedback_state()
        feedback_api.initialize()
        with vpp_store.db() as c:
            msgs = c.execute(
                "SELECT sender_role, body, created_at FROM site_feedback_messages WHERE feedback_id = ?",
                (legacy_id,),
            ).fetchall()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["sender_role"], "admin")
        self.assertEqual(msgs[0]["body"], "旧版单条回复内容")


if __name__ == "__main__":
    unittest.main()
