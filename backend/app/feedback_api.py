"""用户反馈与建议收集接口（支持文字 + 截图上传）及管理员处理后台接口。"""
from __future__ import annotations

import base64
import binascii
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .analytics_attr import VALID_PAGES
from .vpp import auth as vpp_auth
from .vpp import store as vpp_store

router = APIRouter()

SHANGHAI_TZ = timezone(timedelta(hours=8))

CATEGORY_LABELS: dict[str, str] = {
    "bug": "问题报错",
    "data": "数据纠错",
    "feature": "功能建议",
    "quota": "提额与合作",
}

STATUS_LABELS: dict[str, str] = {
    "open": "待处理",
    "planned": "计划中",
    "resolved": "已解决",
    "archived": "已归档",
}

ALLOWED_IMAGE_MIME: dict[str, str] = {
    "image/webp": "webp",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
}

MAX_SCREENSHOT_BYTES = 600 * 1024  # 600 KiB 原始二进制上限
MAX_THREAD_MESSAGES = 50
IP_HOURLY_LIMIT = 5
IP_DAILY_LIMIT = 15
FOLLOWUP_HOURLY_LIMIT = 20
FOLLOWUP_DAILY_LIMIT = 60

from collections import OrderedDict

_MAX_FEEDBACK_RATE_KEYS = 10_000
_init_lock = threading.Lock()
_initialized: set[Path] = set()
_rate_lock = threading.Lock()
_ip_hourly: OrderedDict[str, deque[float]] = OrderedDict()
_ip_daily: OrderedDict[tuple[str, str], int] = OrderedDict()
_followup_hourly: OrderedDict[str, deque[float]] = OrderedDict()
_followup_daily: OrderedDict[tuple[str, str], int] = OrderedDict()


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _today_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _uploads_dir() -> Path:
    return vpp_store.ROOT / "feedback_uploads"


def _contact_qr_path() -> Path | None:
    """开发者个人微信二维码（仅保存在服务端私有数据目录，不入公开代码库，仅登录用户可读）。"""
    for name in ("contact_wechat_qr.jpg", "contact_wechat_qr.png", "contact_wechat_qr.webp"):
        p = vpp_store.ROOT / name
        if p.is_file():
            return p
    return None


def reset_feedback_state() -> None:
    """清空内存限流与初始化缓存（供单测隔离使用）。"""
    with _init_lock:
        _initialized.clear()
    with _rate_lock:
        _ip_hourly.clear()
        _ip_daily.clear()
        _followup_hourly.clear()
        _followup_daily.clear()


def initialize() -> None:
    vpp_store.initialize()
    target = (vpp_store.ROOT / "vpp.sqlite").resolve()
    if target in _initialized and target.exists():
        return
    with _init_lock:
        if target in _initialized and target.exists():
            return
        with vpp_store.db() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS site_feedback (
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
                    admin_reply TEXT NOT NULL DEFAULT '',
                    replied_at TEXT NOT NULL DEFAULT '',
                    reply_read_at TEXT NOT NULL DEFAULT '',
                    admin_read_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_site_feedback_status_id
                    ON site_feedback(status, id DESC);
                CREATE INDEX IF NOT EXISTS idx_site_feedback_user_id
                    ON site_feedback(user_id, id DESC);

                CREATE TABLE IF NOT EXISTS site_feedback_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    feedback_id INTEGER NOT NULL,
                    sender_role TEXT NOT NULL,
                    sender_email TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    screenshot_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_site_feedback_messages_fb_id
                    ON site_feedback_messages(feedback_id, id ASC);
                """
            )
            cols = {str(r[1]) for r in c.execute("PRAGMA table_info(site_feedback)").fetchall()}
            for col in ("admin_reply", "replied_at", "reply_read_at", "admin_read_at"):
                if col not in cols:
                    c.execute(f"ALTER TABLE site_feedback ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")

            # 将旧版单条 admin_reply 平滑回填到连续对话表（仅回填尚无明细的历史记录）
            legacy_replied = c.execute(
                """
                SELECT f.id, f.admin_reply, f.replied_at, f.updated_at
                FROM site_feedback f
                WHERE TRIM(f.admin_reply) != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM site_feedback_messages m WHERE m.feedback_id = f.id
                  )
                """
            ).fetchall()
            for row in legacy_replied:
                ts = (row["replied_at"] or "").strip() or (row["updated_at"] or "").strip() or _now_utc().isoformat(timespec="seconds")
                c.execute(
                    """
                    INSERT INTO site_feedback_messages(feedback_id, sender_role, sender_email, body, screenshot_name, created_at)
                    VALUES(?, 'admin', '', ?, '', ?)
                    """,
                    (int(row["id"]), (row["admin_reply"] or "").strip(), ts),
                )
        _initialized.add(target)


def _check_window_rate_limit(
    key: str,
    *,
    hourly_map: OrderedDict[str, deque[float]],
    daily_map: OrderedDict[tuple[str, str], int],
    hourly_limit: int,
    daily_limit: int,
    daily_msg: str,
    hourly_msg: str,
    is_admin: bool,
) -> None:
    if is_admin:
        return
    now_mono = time.monotonic()
    today = _today_cn()
    with _rate_lock:
        if len(daily_map) > _MAX_FEEDBACK_RATE_KEYS:
            for k in list(daily_map.keys()):
                if k[1] != today:
                    daily_map.pop(k, None)
            while len(daily_map) > _MAX_FEEDBACK_RATE_KEYS:
                daily_map.popitem(last=False)

        used_today = daily_map.get((key, today), 0)
        if used_today >= daily_limit:
            raise HTTPException(
                status_code=429,
                detail=daily_msg,
                headers={"Retry-After": "3600"},
            )

        q = hourly_map.get(key)
        if q is None:
            q = deque()
            hourly_map[key] = q
            while len(hourly_map) > _MAX_FEEDBACK_RATE_KEYS:
                hourly_map.popitem(last=False)
        else:
            hourly_map.move_to_end(key)
        while q and now_mono - q[0] > 3600.0:
            q.popleft()
        if len(q) >= hourly_limit:
            retry_after = max(1, int(3600.0 - (now_mono - q[0])))
            raise HTTPException(
                status_code=429,
                detail=hourly_msg,
                headers={"Retry-After": str(retry_after)},
            )
        q.append(now_mono)
        daily_map[(key, today)] = used_today + 1
        daily_map.move_to_end((key, today))


def _check_submit_rate_limit(ip: str, *, is_admin: bool) -> None:
    _check_window_rate_limit(
        ip,
        hourly_map=_ip_hourly,
        daily_map=_ip_daily,
        hourly_limit=IP_HOURLY_LIMIT,
        daily_limit=IP_DAILY_LIMIT,
        daily_msg="今日反馈提交次数过多，请明天再试",
        hourly_msg="提交过于频繁，请稍后再试",
        is_admin=is_admin,
    )


def _check_followup_rate_limit(key: str, *, is_admin: bool) -> None:
    _check_window_rate_limit(
        key,
        hourly_map=_followup_hourly,
        daily_map=_followup_daily,
        hourly_limit=FOLLOWUP_HOURLY_LIMIT,
        daily_limit=FOLLOWUP_DAILY_LIMIT,
        daily_msg="今日追问消息过多，请明天再试",
        hourly_msg="发送过于频繁，请稍后再试",
        is_admin=is_admin,
    )


def _detect_image_ext(raw: bytes) -> str | None:
    """按文件魔数校验真实图片格式，杜绝伪造 MIME 或 SVG/HTML 注入。"""
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "jpg"
    return None


def _save_screenshot_data_url(data_url: str) -> str:
    cleaned = (data_url or "").strip()
    if not cleaned:
        return ""
    if not cleaned.startswith("data:") or ";base64," not in cleaned:
        raise HTTPException(status_code=400, detail="截图格式无效，请上传 PNG / JPG / WebP 图片")
    header, b64_part = cleaned.split(";base64,", 1)
    mime = header[5:].strip().lower()
    if mime not in ALLOWED_IMAGE_MIME:
        raise HTTPException(status_code=400, detail="仅支持 PNG / JPG / WebP 格式截图")
    # 提前按 base64 长度拦截明显超大的负载
    if len(b64_part) > int(MAX_SCREENSHOT_BYTES * 1.45):
        raise HTTPException(status_code=400, detail="截图体积过大（上限 600 KB），请裁剪或压缩后重试")
    try:
        raw = base64.b64decode(b64_part, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="截图编码无效，请重新粘贴或选择图片") from None
    if not raw or len(raw) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(status_code=400, detail="截图体积超过 600 KB 上限")

    real_ext = _detect_image_ext(raw)
    if not real_ext:
        raise HTTPException(status_code=400, detail="图片文件内容无效，仅支持 PNG / JPG / WebP 截图")

    day_tag = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
    filename = f"fb_{day_tag}_{secrets.token_hex(8)}.{real_ext}"
    out_dir = _uploads_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / filename
    target.write_bytes(raw)
    return filename


def _safe_screenshot_path(filename: str) -> Path | None:
    clean = (filename or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return None
    p = (_uploads_dir() / clean).resolve()
    root = _uploads_dir().resolve()
    try:
        p.relative_to(root)
    except ValueError:
        return None
    return p if p.is_file() else None


class FeedbackSubmitPayload(BaseModel):
    category: Literal["bug", "data", "feature", "quota"] = "feature"
    message: str = Field(min_length=2, max_length=1500)
    contact: str = Field(default="", max_length=120)
    page: str = Field(default="", max_length=64)
    page_url: str = Field(default="", max_length=512)
    viewport: str = Field(default="", max_length=32)
    screenshot: Optional[str] = Field(default=None, max_length=950_000)
    website: str = Field(default="", max_length=120)  # 蜜罐字段，正常前端留空


class FeedbackUpdatePayload(BaseModel):
    status: Optional[Literal["open", "planned", "resolved", "archived"]] = None
    admin_note: Optional[str] = Field(default=None, max_length=500)
    admin_reply: Optional[str] = Field(default=None, max_length=2000)


class FeedbackMarkReadPayload(BaseModel):
    ids: Optional[list[int]] = Field(default=None, max_length=200)


class UserFollowupPayload(BaseModel):
    body: str = Field(min_length=1, max_length=1500)
    screenshot: Optional[str] = Field(default=None, max_length=950_000)


class AdminMessageCreatePayload(BaseModel):
    body: str = Field(min_length=1, max_length=2000)
    screenshot: Optional[str] = Field(default=None, max_length=950_000)
    status: Optional[Literal["open", "planned", "resolved", "archived"]] = None


def _is_reply_unread(admin_reply: str, replied_at: str, reply_read_at: str) -> bool:
    if not (admin_reply or "").strip() or not (replied_at or "").strip():
        return False
    if not (reply_read_at or "").strip():
        return True
    return reply_read_at < replied_at


def _is_admin_unread(latest_followup_at: str, admin_read_at: str) -> bool:
    if not latest_followup_at:
        return False
    if not (admin_read_at or "").strip():
        return True
    return admin_read_at < latest_followup_at


def _load_messages_by_feedback(c: Any, feedback_ids: list[int]) -> dict[int, list[Any]]:
    if not feedback_ids:
        return {}
    placeholders = ",".join("?" for _ in feedback_ids)
    rows = c.execute(
        f"""
        SELECT * FROM site_feedback_messages
        WHERE feedback_id IN ({placeholders})
        ORDER BY feedback_id ASC, id ASC
        """,
        tuple(feedback_ids),
    ).fetchall()
    grouped: dict[int, list[Any]] = {fid: [] for fid in feedback_ids}
    for m in rows:
        grouped.setdefault(int(m["feedback_id"]), []).append(m)
    return grouped


def _serialize_message(m: Any, *, for_admin: bool) -> dict[str, Any]:
    fb_id = int(m["feedback_id"])
    msg_id = int(m["id"])
    has_shot = bool((m["screenshot_name"] or "").strip())
    shot_url = (
        f"/api/admin/feedback/{fb_id}/messages/{msg_id}/screenshot"
        if for_admin
        else f"/api/feedback/mine/{fb_id}/messages/{msg_id}/screenshot"
    )
    out: dict[str, Any] = {
        "id": msg_id,
        "feedback_id": fb_id,
        "sender_role": m["sender_role"],
        "body": m["body"],
        "has_screenshot": has_shot,
        "screenshot_url": shot_url if has_shot else None,
        "created_at": m["created_at"],
    }
    if for_admin:
        out["sender_email"] = m["sender_email"] or ""
    return out


def _thread_meta(r: Any, msg_rows: list[Any]) -> dict[str, Any]:
    admin_msgs = [m for m in msg_rows if m["sender_role"] == "admin"]
    user_followups = [m for m in msg_rows if m["sender_role"] == "user"]
    latest_admin = admin_msgs[-1] if admin_msgs else None
    latest_followup = user_followups[-1] if user_followups else None
    latest_msg = msg_rows[-1] if msg_rows else None

    reply_text = (latest_admin["body"] if latest_admin is not None else (r["admin_reply"] or "")).strip()
    replied_at = (latest_admin["created_at"] if latest_admin is not None else (r["replied_at"] or "")).strip()
    reply_read_at = (r["reply_read_at"] or "").strip()
    admin_read_at = (r["admin_read_at"] or "").strip() if "admin_read_at" in r.keys() else ""
    latest_followup_at = (latest_followup["created_at"] or "").strip() if latest_followup is not None else ""

    if latest_msg is not None:
        last_role = str(latest_msg["sender_role"])
        last_preview = " ".join((latest_msg["body"] or "").split())[:120]
        last_at = (latest_msg["created_at"] or "").strip() or r["created_at"]
    else:
        last_role = "user"
        last_preview = " ".join((r["message"] or "").split())[:120]
        last_at = r["created_at"]

    return {
        "admin_reply": reply_text,
        "replied_at": replied_at,
        "reply_read_at": reply_read_at,
        "admin_read_at": admin_read_at,
        "has_reply": bool(reply_text),
        "user_unread": _is_reply_unread(reply_text, replied_at, reply_read_at),
        "admin_unread": _is_admin_unread(latest_followup_at, admin_read_at),
        "message_count": 1 + len(msg_rows),
        "reply_count": len(admin_msgs),
        "followup_count": len(user_followups),
        "last_message_role": last_role,
        "last_message_preview": last_preview,
        "last_message_at": last_at,
        "can_followup": (r["status"] != "archived") and (len(msg_rows) < MAX_THREAD_MESSAGES),
    }


def _sync_parent_reply_columns(
    c: Any,
    feedback_id: int,
    *,
    reset_user_read: bool = False,
    mark_admin_read: bool = False,
    next_status: Optional[str] = None,
    now_iso: str,
) -> Any:
    """根据 site_feedback_messages 同步主表的最新回复快照、状态及已读时间戳。"""
    row = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
    latest_admin = c.execute(
        """
        SELECT body, created_at FROM site_feedback_messages
        WHERE feedback_id = ? AND sender_role = 'admin'
        ORDER BY id DESC LIMIT 1
        """,
        (feedback_id,),
    ).fetchone()
    latest_followup = c.execute(
        """
        SELECT created_at FROM site_feedback_messages
        WHERE feedback_id = ? AND sender_role = 'user'
        ORDER BY id DESC LIMIT 1
        """,
        (feedback_id,),
    ).fetchone()

    if latest_admin is not None:
        admin_reply = (latest_admin["body"] or "").strip()
        replied_at = (latest_admin["created_at"] or "").strip()
        reply_read_at = "" if reset_user_read else (row["reply_read_at"] or "").strip()
    else:
        admin_reply = ""
        replied_at = ""
        reply_read_at = ""

    admin_read_at = (row["admin_read_at"] or "").strip() if "admin_read_at" in row.keys() else ""
    if mark_admin_read:
        latest_fu_at = (latest_followup["created_at"] or "").strip() if latest_followup is not None else ""
        admin_read_at = max(now_iso, latest_fu_at) if latest_fu_at else now_iso

    status_val = next_status if next_status is not None else row["status"]
    c.execute(
        """
        UPDATE site_feedback
        SET status = ?,
            admin_reply = ?,
            replied_at = ?,
            reply_read_at = ?,
            admin_read_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (status_val, admin_reply, replied_at, reply_read_at, admin_read_at, now_iso, feedback_id),
    )
    return c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()


def _serialize_item(r: Any, msg_rows: Optional[list[Any]] = None) -> dict[str, Any]:
    page_key = (r["page"] or "").strip()
    has_shot = bool((r["screenshot_name"] or "").strip())
    rows_list = msg_rows if msg_rows is not None else []
    meta = _thread_meta(r, rows_list)
    return {
        "id": int(r["id"]),
        "category": r["category"],
        "category_label": CATEGORY_LABELS.get(r["category"], r["category"]),
        "message": r["message"],
        "contact": r["contact"] or "",
        "page": page_key,
        "page_label": VALID_PAGES.get(page_key, page_key or "未记录"),
        "page_url": r["page_url"] or "",
        "viewport": r["viewport"] or "",
        "user_id": int(r["user_id"]) if r["user_id"] is not None else None,
        "user_email": r["user_email"] or "",
        "ip": r["ip"] or "",
        "user_agent": r["user_agent"] or "",
        "has_screenshot": has_shot,
        "screenshot_url": f"/api/admin/feedback/{int(r['id'])}/screenshot" if has_shot else None,
        "status": r["status"],
        "status_label": STATUS_LABELS.get(r["status"], r["status"]),
        "admin_note": r["admin_note"] or "",
        "admin_reply": meta["admin_reply"],
        "replied_at": meta["replied_at"],
        "reply_read_at": meta["reply_read_at"],
        "admin_read_at": meta["admin_read_at"],
        "has_reply": meta["has_reply"],
        "reply_unread": meta["user_unread"],
        "admin_unread": meta["admin_unread"],
        "can_reply": r["user_id"] is not None,
        "message_count": meta["message_count"],
        "reply_count": meta["reply_count"],
        "followup_count": meta["followup_count"],
        "last_message_role": meta["last_message_role"],
        "last_message_preview": meta["last_message_preview"],
        "last_message_at": meta["last_message_at"],
        "messages": [_serialize_message(m, for_admin=True) for m in rows_list],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _serialize_user_item(r: Any, msg_rows: Optional[list[Any]] = None) -> dict[str, Any]:
    """面向提交用户本人的脱敏视图，严格不返回 admin_note / IP / UA / 管理员邮箱等内部字段。"""
    page_key = (r["page"] or "").strip()
    has_shot = bool((r["screenshot_name"] or "").strip())
    rows_list = msg_rows if msg_rows is not None else []
    meta = _thread_meta(r, rows_list)
    return {
        "id": int(r["id"]),
        "category": r["category"],
        "category_label": CATEGORY_LABELS.get(r["category"], r["category"]),
        "message": r["message"],
        "page": page_key,
        "page_label": VALID_PAGES.get(page_key, page_key or "未记录"),
        "has_screenshot": has_shot,
        "screenshot_url": f"/api/feedback/mine/{int(r['id'])}/screenshot" if has_shot else None,
        "status": r["status"],
        "status_label": STATUS_LABELS.get(r["status"], r["status"]),
        "admin_reply": meta["admin_reply"],
        "replied_at": meta["replied_at"],
        "reply_read_at": meta["reply_read_at"],
        "unread": meta["user_unread"],
        "message_count": meta["message_count"],
        "reply_count": meta["reply_count"],
        "followup_count": meta["followup_count"],
        "last_message_role": meta["last_message_role"],
        "last_message_preview": meta["last_message_preview"],
        "last_message_at": meta["last_message_at"],
        "can_followup": meta["can_followup"],
        "messages": [_serialize_message(m, for_admin=False) for m in rows_list],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


@router.post("/api/feedback")
def submit_feedback(
    payload: FeedbackSubmitPayload,
    request: Request,
    response: Response,
    user=Depends(vpp_auth.current_user),
) -> dict[str, Any]:
    """登录用户反馈提交入口（可选附带 1 张压缩截图，支持管理员站内回复）。"""
    vpp_auth.private(response)

    # 隐藏蜜罐拦截自动化垃圾表单
    if (payload.website or "").strip():
        return {"ok": True, "id": 0}

    msg = payload.message.strip()
    if len(msg) < 2:
        raise HTTPException(status_code=422, detail="请至少输入 2 个字的反馈内容")

    user_id = int(user["id"])
    user_email = str(user["email"])
    is_admin = bool(user.get("is_admin"))

    ip = vpp_auth.client_ip(request)
    _check_submit_rate_limit(ip, is_admin=is_admin)

    screenshot_name = _save_screenshot_data_url(payload.screenshot) if payload.screenshot else ""
    contact = payload.contact.strip()[:120] or user_email
    page = payload.page.strip().lower()[:64]
    page_url = payload.page_url.strip()[:512]
    viewport = payload.viewport.strip()[:32]
    ua = (request.headers.get("user-agent") or "").strip()[:240]
    now_iso = _now_utc().isoformat(timespec="seconds")

    initialize()
    try:
        with vpp_store.db() as c:
            cur = c.execute(
                """
                INSERT INTO site_feedback(
                    category, message, contact, page, page_url, viewport,
                    user_id, user_email, ip, user_agent, screenshot_name,
                    status, admin_note, created_at, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', '', ?, ?)
                """,
                (
                    payload.category,
                    msg,
                    contact,
                    page,
                    page_url,
                    viewport,
                    user_id,
                    user_email,
                    ip,
                    ua,
                    screenshot_name,
                    now_iso,
                    now_iso,
                ),
            )
            fb_id = int(cur.lastrowid)
    except Exception:
        if screenshot_name:
            try:
                (_uploads_dir() / screenshot_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {"ok": True, "id": fb_id, "has_screenshot": bool(screenshot_name)}


def _serve_image_file(file_path: Path) -> FileResponse:
    ext = file_path.suffix.lower().lstrip(".")
    media_type = {
        "webp": "image/webp",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
    }.get(ext, "application/octet-stream")
    return FileResponse(
        file_path,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "Content-Encoding": "identity",
        },
    )


def _serve_screenshot_file(shot_name: str) -> FileResponse:
    shot_path = _safe_screenshot_path(shot_name)
    if shot_path is None:
        raise HTTPException(status_code=404, detail="截图文件不存在")
    return _serve_image_file(shot_path)


@router.get("/api/feedback/contact-qr")
def get_contact_wechat_qr(
    _user=Depends(vpp_auth.current_user),
) -> FileResponse:
    """登录用户专属：获取开发者个人微信二维码（未登录严格 401，防止公开爬虫抓取）。"""
    qr_path = _contact_qr_path()
    if qr_path is None:
        raise HTTPException(status_code=404, detail="暂未配置开发者微信二维码")
    return _serve_image_file(qr_path)


@router.get("/api/feedback/mine")
def list_my_feedback(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    user=Depends(vpp_auth.current_user),
) -> dict[str, Any]:
    """登录用户查看自己提交过的全部反馈与连续对话记录，返回未读回复数及二维码可用状态。"""
    vpp_auth.private(response)
    initialize()
    uid = int(user["id"])
    with vpp_store.db() as c:
        rows = c.execute(
            "SELECT * FROM site_feedback WHERE user_id = ? ORDER BY id DESC",
            (uid,),
        ).fetchall()
        msg_map = _load_messages_by_feedback(c, [int(r["id"]) for r in rows])

    serialized = [_serialize_user_item(r, msg_map.get(int(r["id"]), [])) for r in rows]
    serialized.sort(key=lambda it: (it["last_message_at"], it["id"]), reverse=True)
    unread_count = sum(1 for it in serialized if it["unread"])
    has_qr = _contact_qr_path() is not None

    return {
        "total": len(serialized),
        "unread_count": unread_count,
        "has_contact_qr": has_qr,
        "contact_qr_url": "/api/feedback/contact-qr" if has_qr else None,
        "items": serialized[:limit],
    }


@router.post("/api/feedback/mine/read")
def mark_my_feedback_read(
    response: Response,
    payload: Optional[FeedbackMarkReadPayload] = None,
    user=Depends(vpp_auth.current_user),
) -> dict[str, Any]:
    """将当前登录用户的未读管理员回复标记为已读。"""
    vpp_auth.private(response)
    initialize()
    uid = int(user["id"])
    now_iso = _now_utc().isoformat(timespec="seconds")

    with vpp_store.db() as c:
        marked = 0
        if payload is not None and payload.ids is not None:
            clean_ids = sorted({int(x) for x in payload.ids if isinstance(x, int) and x > 0})
            if clean_ids:
                placeholders = ",".join("?" for _ in clean_ids)
                cur = c.execute(
                    f"""
                    UPDATE site_feedback
                    SET reply_read_at = CASE WHEN ? < replied_at THEN replied_at ELSE ? END
                    WHERE user_id = ?
                      AND id IN ({placeholders})
                      AND admin_reply != ''
                      AND replied_at != ''
                      AND (reply_read_at = '' OR reply_read_at < replied_at)
                    """,
                    (now_iso, now_iso, uid, *clean_ids),
                )
                marked = cur.rowcount
        else:
            cur = c.execute(
                """
                UPDATE site_feedback
                SET reply_read_at = CASE WHEN ? < replied_at THEN replied_at ELSE ? END
                WHERE user_id = ?
                  AND admin_reply != ''
                  AND replied_at != ''
                  AND (reply_read_at = '' OR reply_read_at < replied_at)
                """,
                (now_iso, now_iso, uid),
            )
            marked = cur.rowcount

        remaining = c.execute(
            """
            SELECT COUNT(*) FROM site_feedback
            WHERE user_id = ?
              AND admin_reply != ''
              AND replied_at != ''
              AND (reply_read_at = '' OR reply_read_at < replied_at)
            """,
            (uid,),
        ).fetchone()[0]

    return {"ok": True, "marked": int(marked), "unread_count": int(remaining)}


@router.post("/api/feedback/mine/{feedback_id}/messages")
def post_my_feedback_followup(
    feedback_id: int,
    payload: UserFollowupPayload,
    request: Request,
    response: Response,
    user=Depends(vpp_auth.current_user),
) -> dict[str, Any]:
    """登录用户在自己的反馈工单下继续追问（支持文字与可选截图）。"""
    vpp_auth.private(response)
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="请输入追问内容")

    uid = int(user["id"])
    user_email = str(user["email"])
    is_admin = bool(user.get("is_admin"))
    ip = vpp_auth.client_ip(request)
    _check_followup_rate_limit(f"{ip}:{uid}", is_admin=is_admin)

    initialize()
    screenshot_name = _save_screenshot_data_url(payload.screenshot) if payload.screenshot else ""
    now_iso = _now_utc().isoformat(timespec="seconds")

    try:
        with vpp_store.db() as c:
            row = c.execute(
                "SELECT * FROM site_feedback WHERE id = ? AND user_id = ?",
                (feedback_id, uid),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="反馈记录不存在")
            if row["status"] == "archived":
                raise HTTPException(status_code=400, detail="该反馈已归档，请提交一条新反馈继续沟通")
            existing_count = int(
                c.execute(
                    "SELECT COUNT(*) FROM site_feedback_messages WHERE feedback_id = ?",
                    (feedback_id,),
                ).fetchone()[0]
            )
            if existing_count >= MAX_THREAD_MESSAGES:
                raise HTTPException(status_code=400, detail="该对话消息条数已达上限，请提交一条新反馈继续沟通")

            cur = c.execute(
                """
                INSERT INTO site_feedback_messages(feedback_id, sender_role, sender_email, body, screenshot_name, created_at)
                VALUES(?, 'user', ?, ?, ?, ?)
                """,
                (feedback_id, user_email, body, screenshot_name, now_iso),
            )
            msg_id = int(cur.lastrowid)

            # 若用户对「已解决」的反馈继续追问，自动重新激活为「待处理」防止漏看
            next_status = "open" if row["status"] == "resolved" else row["status"]
            replied_at = (row["replied_at"] or "").strip()
            read_val = (max(now_iso, replied_at) if replied_at else (row["reply_read_at"] or "").strip())
            c.execute(
                """
                UPDATE site_feedback
                SET status = ?,
                    reply_read_at = ?,
                    admin_read_at = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (next_status, read_val, now_iso, feedback_id),
            )
            updated = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
            msg_rows = _load_messages_by_feedback(c, [feedback_id]).get(feedback_id, [])
            created_msg = next((m for m in msg_rows if int(m["id"]) == msg_id), None)
    except Exception:
        if screenshot_name:
            try:
                (_uploads_dir() / screenshot_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "ok": True,
        "message": _serialize_message(created_msg, for_admin=False) if created_msg is not None else None,
        "item": _serialize_user_item(updated, msg_rows),
    }


@router.get("/api/feedback/mine/{feedback_id}/screenshot")
def get_my_feedback_screenshot(
    feedback_id: int,
    user=Depends(vpp_auth.current_user),
) -> FileResponse:
    """登录用户查看自己提交的反馈首条截图。"""
    initialize()
    uid = int(user["id"])
    with vpp_store.db() as c:
        row = c.execute(
            "SELECT screenshot_name FROM site_feedback WHERE id = ? AND user_id = ?",
            (feedback_id, uid),
        ).fetchone()
    if not row or not (row["screenshot_name"] or "").strip():
        raise HTTPException(status_code=404, detail="截图不存在")
    return _serve_screenshot_file(row["screenshot_name"])


@router.get("/api/feedback/mine/{feedback_id}/messages/{message_id}/screenshot")
def get_my_feedback_message_screenshot(
    feedback_id: int,
    message_id: int,
    user=Depends(vpp_auth.current_user),
) -> FileResponse:
    """登录用户查看自己工单对话中某条消息附带的截图。"""
    initialize()
    uid = int(user["id"])
    with vpp_store.db() as c:
        row = c.execute(
            """
            SELECT m.screenshot_name
            FROM site_feedback_messages m
            JOIN site_feedback f ON f.id = m.feedback_id
            WHERE m.id = ? AND m.feedback_id = ? AND f.user_id = ?
            """,
            (message_id, feedback_id, uid),
        ).fetchone()
    if not row or not (row["screenshot_name"] or "").strip():
        raise HTTPException(status_code=404, detail="截图不存在")
    return _serve_screenshot_file(row["screenshot_name"])


@router.get("/api/admin/feedback")
def admin_list_feedback(
    response: Response,
    status: str = Query("all", pattern="^(all|open|planned|resolved|archived)$"),
    category: str = Query("all", pattern="^(all|bug|data|feature|quota)$"),
    q: str = Query("", max_length=120),
    page: int = Query(1, ge=1, le=5000),
    page_size: int = Query(20, ge=1, le=100),
    limit: Optional[int] = Query(None, ge=1, le=300),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员查看用户反馈列表、多轮对话历史、状态汇总、筛选与分页。"""
    vpp_auth.private(response)
    initialize()
    today_prefix = _today_cn()
    q_clean = q.strip().lower()

    with vpp_store.db() as c:
        rows = c.execute("SELECT * FROM site_feedback ORDER BY id DESC").fetchall()
        msg_map = _load_messages_by_feedback(c, [int(r["id"]) for r in rows])

    counts = {
        "total": len(rows),
        "open": 0,
        "planned": 0,
        "resolved": 0,
        "archived": 0,
        "today": 0,
        "replied": 0,
        "unread_followups": 0,
    }
    filtered: list[dict[str, Any]] = []
    for r in rows:
        st = r["status"]
        if st in counts:
            counts[st] += 1
        item = _serialize_item(r, msg_map.get(int(r["id"]), []))
        if item["has_reply"]:
            counts["replied"] += 1
        if item["admin_unread"]:
            counts["unread_followups"] += 1
        try:
            dt = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d") == today_prefix:
                counts["today"] += 1
        except ValueError:
            pass

        if status != "all" and st != status:
            continue
        if category != "all" and r["category"] != category:
            continue
        if q_clean:
            msg_bodies = " ".join(m["body"] for m in item["messages"])
            hay = " ".join(
                (
                    item["message"],
                    item["contact"],
                    item["user_email"],
                    item["page_label"],
                    item["admin_note"],
                    item["admin_reply"],
                    msg_bodies,
                )
            ).lower()
            if q_clean not in hay:
                continue
        filtered.append(item)

    filtered.sort(key=lambda it: (it["last_message_at"], it["id"]), reverse=True)

    effective_size = limit if limit is not None else page_size
    total = len(filtered)
    total_pages = max(1, (total + effective_size - 1) // effective_size)
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * effective_size
    paged = filtered[start : start + effective_size]

    return {
        "summary": counts,
        "total": total,
        "page": safe_page,
        "page_size": effective_size,
        "total_pages": total_pages,
        "items": paged,
    }


@router.post("/api/admin/feedback/{feedback_id}/messages")
def admin_post_feedback_message(
    feedback_id: int,
    payload: AdminMessageCreatePayload,
    response: Response,
    admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员在反馈工单下追加一条站内回复消息（支持连续多轮回复与可选截图）。"""
    vpp_auth.private(response)
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="请输入回复内容")

    initialize()
    screenshot_name = _save_screenshot_data_url(payload.screenshot) if payload.screenshot else ""
    now_iso = _now_utc().isoformat(timespec="seconds")

    try:
        with vpp_store.db() as c:
            row = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="反馈记录不存在")
            if row["user_id"] is None:
                raise HTTPException(
                    status_code=400,
                    detail="该反馈为匿名游客提交，未关联账号，无法发送站内回复",
                )
            existing_count = int(
                c.execute(
                    "SELECT COUNT(*) FROM site_feedback_messages WHERE feedback_id = ?",
                    (feedback_id,),
                ).fetchone()[0]
            )
            if existing_count >= MAX_THREAD_MESSAGES:
                raise HTTPException(status_code=400, detail="该对话消息条数已达上限")

            cur = c.execute(
                """
                INSERT INTO site_feedback_messages(feedback_id, sender_role, sender_email, body, screenshot_name, created_at)
                VALUES(?, 'admin', ?, ?, ?, ?)
                """,
                (feedback_id, str(admin.get("email") or ""), body, screenshot_name, now_iso),
            )
            msg_id = int(cur.lastrowid)
            updated = _sync_parent_reply_columns(
                c,
                feedback_id,
                reset_user_read=True,
                mark_admin_read=True,
                next_status=payload.status,
                now_iso=now_iso,
            )
            msg_rows = _load_messages_by_feedback(c, [feedback_id]).get(feedback_id, [])
            created_msg = next((m for m in msg_rows if int(m["id"]) == msg_id), None)
    except Exception:
        if screenshot_name:
            try:
                (_uploads_dir() / screenshot_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "ok": True,
        "message": _serialize_message(created_msg, for_admin=True) if created_msg is not None else None,
        "item": _serialize_item(updated, msg_rows),
    }


@router.delete("/api/admin/feedback/{feedback_id}/messages/{message_id}")
def admin_delete_feedback_message(
    feedback_id: int,
    message_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员撤回自己发出的某条回复消息，并同步刷新工单最新回复状态。"""
    vpp_auth.private(response)
    initialize()
    now_iso = _now_utc().isoformat(timespec="seconds")
    shot_name = ""
    with vpp_store.db() as c:
        msg = c.execute(
            "SELECT * FROM site_feedback_messages WHERE id = ? AND feedback_id = ?",
            (message_id, feedback_id),
        ).fetchone()
        if not msg:
            raise HTTPException(status_code=404, detail="消息不存在")
        if msg["sender_role"] != "admin":
            raise HTTPException(status_code=400, detail="仅支持撤回管理员发出的回复消息")
        shot_name = msg["screenshot_name"] or ""
        c.execute("DELETE FROM site_feedback_messages WHERE id = ?", (message_id,))
        updated = _sync_parent_reply_columns(
            c,
            feedback_id,
            reset_user_read=False,
            mark_admin_read=False,
            now_iso=now_iso,
        )
        msg_rows = _load_messages_by_feedback(c, [feedback_id]).get(feedback_id, [])

    if shot_name:
        shot_path = _safe_screenshot_path(shot_name)
        if shot_path is not None:
            shot_path.unlink(missing_ok=True)

    return {"ok": True, "deleted_message_id": message_id, "item": _serialize_item(updated, msg_rows)}


@router.post("/api/admin/feedback/{feedback_id}/read")
def admin_mark_feedback_read(
    feedback_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员将指定工单中的用户新追问标记为已读。"""
    vpp_auth.private(response)
    initialize()
    now_iso = _now_utc().isoformat(timespec="seconds")
    with vpp_store.db() as c:
        row = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="反馈记录不存在")
        updated = _sync_parent_reply_columns(
            c,
            feedback_id,
            reset_user_read=False,
            mark_admin_read=True,
            now_iso=now_iso,
        )
        msg_rows = _load_messages_by_feedback(c, [feedback_id]).get(feedback_id, [])
    return {"ok": True, "item": _serialize_item(updated, msg_rows)}


@router.patch("/api/admin/feedback/{feedback_id}")
def admin_update_feedback(
    feedback_id: int,
    payload: FeedbackUpdatePayload,
    response: Response,
    admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员更新反馈处理状态、内部备注及兼容旧版单条回复更新。"""
    vpp_auth.private(response)
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="反馈记录不存在")
        next_status = payload.status if payload.status is not None else row["status"]
        next_note = payload.admin_note.strip() if payload.admin_note is not None else row["admin_note"]
        now_iso = _now_utc().isoformat(timespec="seconds")

        c.execute(
            "UPDATE site_feedback SET status = ?, admin_note = ?, updated_at = ? WHERE id = ?",
            (next_status, next_note, now_iso, feedback_id),
        )

        reset_user_read = False
        mark_admin_read = False
        if payload.admin_reply is not None:
            cleaned_reply = payload.admin_reply.strip()
            if cleaned_reply and row["user_id"] is None:
                raise HTTPException(
                    status_code=400,
                    detail="该反馈为匿名游客提交，未关联账号，无法发送站内回复",
                )
            current_reply = (row["admin_reply"] or "").strip()
            if cleaned_reply != current_reply:
                if cleaned_reply:
                    last_msg = c.execute(
                        "SELECT * FROM site_feedback_messages WHERE feedback_id = ? ORDER BY id DESC LIMIT 1",
                        (feedback_id,),
                    ).fetchone()
                    if last_msg is not None and last_msg["sender_role"] == "admin":
                        c.execute(
                            "UPDATE site_feedback_messages SET body = ?, created_at = ? WHERE id = ?",
                            (cleaned_reply, now_iso, int(last_msg["id"])),
                        )
                    else:
                        c.execute(
                            """
                            INSERT INTO site_feedback_messages(feedback_id, sender_role, sender_email, body, screenshot_name, created_at)
                            VALUES(?, 'admin', ?, ?, '', ?)
                            """,
                            (feedback_id, str(admin.get("email") or ""), cleaned_reply, now_iso),
                        )
                    reset_user_read = True
                    mark_admin_read = True
                else:
                    c.execute(
                        "DELETE FROM site_feedback_messages WHERE feedback_id = ? AND sender_role = 'admin'",
                        (feedback_id,),
                    )

        updated = _sync_parent_reply_columns(
            c,
            feedback_id,
            reset_user_read=reset_user_read,
            mark_admin_read=mark_admin_read,
            next_status=next_status,
            now_iso=now_iso,
        )
        msg_rows = _load_messages_by_feedback(c, [feedback_id]).get(feedback_id, [])
    return {"ok": True, "item": _serialize_item(updated, msg_rows)}


@router.delete("/api/admin/feedback/{feedback_id}")
def admin_delete_feedback(
    feedback_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员删除指定反馈、所有对话明细及全部关联截图文件。"""
    vpp_auth.private(response)
    initialize()
    shot_names: list[str] = []
    with vpp_store.db() as c:
        row = c.execute("SELECT screenshot_name FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="反馈记录不存在")
        if (row["screenshot_name"] or "").strip():
            shot_names.append(row["screenshot_name"])
        msg_shots = c.execute(
            "SELECT screenshot_name FROM site_feedback_messages WHERE feedback_id = ? AND screenshot_name != ''",
            (feedback_id,),
        ).fetchall()
        for m in msg_shots:
            if (m["screenshot_name"] or "").strip():
                shot_names.append(m["screenshot_name"])
        c.execute("DELETE FROM site_feedback_messages WHERE feedback_id = ?", (feedback_id,))
        c.execute("DELETE FROM site_feedback WHERE id = ?", (feedback_id,))

    for shot_name in shot_names:
        shot_path = _safe_screenshot_path(shot_name)
        if shot_path is not None:
            shot_path.unlink(missing_ok=True)
    return {"ok": True, "deleted_id": feedback_id}


@router.get("/api/admin/feedback/{feedback_id}/screenshot")
def admin_get_feedback_screenshot(
    feedback_id: int,
    _admin=Depends(vpp_auth.require_admin),
) -> FileResponse:
    """管理员私有接口：读取反馈首条附带的截图原图。"""
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT screenshot_name FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
    if not row or not (row["screenshot_name"] or "").strip():
        raise HTTPException(status_code=404, detail="该反馈未附带截图")
    return _serve_screenshot_file(row["screenshot_name"])


@router.get("/api/admin/feedback/{feedback_id}/messages/{message_id}/screenshot")
def admin_get_feedback_message_screenshot(
    feedback_id: int,
    message_id: int,
    _admin=Depends(vpp_auth.require_admin),
) -> FileResponse:
    """管理员私有接口：读取反馈对话中某条消息附带的截图原图。"""
    initialize()
    with vpp_store.db() as c:
        row = c.execute(
            "SELECT screenshot_name FROM site_feedback_messages WHERE id = ? AND feedback_id = ?",
            (message_id, feedback_id),
        ).fetchone()
    if not row or not (row["screenshot_name"] or "").strip():
        raise HTTPException(status_code=404, detail="该消息未附带截图")
    return _serve_screenshot_file(row["screenshot_name"])
