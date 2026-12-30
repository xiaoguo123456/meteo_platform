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
IP_HOURLY_LIMIT = 5
IP_DAILY_LIMIT = 15

from collections import OrderedDict

_MAX_FEEDBACK_RATE_KEYS = 10_000
_init_lock = threading.Lock()
_initialized: set[Path] = set()
_rate_lock = threading.Lock()
_ip_hourly: OrderedDict[str, deque[float]] = OrderedDict()
_ip_daily: OrderedDict[tuple[str, str], int] = OrderedDict()


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _today_cn() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _uploads_dir() -> Path:
    return vpp_store.ROOT / "feedback_uploads"


def reset_feedback_state() -> None:
    """清空内存限流与初始化缓存（供单测隔离使用）。"""
    with _init_lock:
        _initialized.clear()
    with _rate_lock:
        _ip_hourly.clear()
        _ip_daily.clear()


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
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_site_feedback_status_id
                    ON site_feedback(status, id DESC);
                CREATE INDEX IF NOT EXISTS idx_site_feedback_user_id
                    ON site_feedback(user_id, id DESC);
                """
            )
            cols = {str(r[1]) for r in c.execute("PRAGMA table_info(site_feedback)").fetchall()}
            for col in ("admin_reply", "replied_at", "reply_read_at"):
                if col not in cols:
                    c.execute(f"ALTER TABLE site_feedback ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        _initialized.add(target)


def _check_submit_rate_limit(ip: str, *, is_admin: bool) -> None:
    if is_admin:
        return
    now_mono = time.monotonic()
    today = _today_cn()
    with _rate_lock:
        if len(_ip_daily) > _MAX_FEEDBACK_RATE_KEYS:
            for k in list(_ip_daily.keys()):
                if k[1] != today:
                    _ip_daily.pop(k, None)
            while len(_ip_daily) > _MAX_FEEDBACK_RATE_KEYS:
                _ip_daily.popitem(last=False)

        used_today = _ip_daily.get((ip, today), 0)
        if used_today >= IP_DAILY_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="今日反馈提交次数过多，请明天再试",
                headers={"Retry-After": "3600"},
            )

        q = _ip_hourly.get(ip)
        if q is None:
            q = deque()
            _ip_hourly[ip] = q
            while len(_ip_hourly) > _MAX_FEEDBACK_RATE_KEYS:
                _ip_hourly.popitem(last=False)
        else:
            _ip_hourly.move_to_end(ip)
        while q and now_mono - q[0] > 3600.0:
            q.popleft()
        if len(q) >= IP_HOURLY_LIMIT:
            retry_after = max(1, int(3600.0 - (now_mono - q[0])))
            raise HTTPException(
                status_code=429,
                detail="提交过于频繁，请稍后再试",
                headers={"Retry-After": str(retry_after)},
            )
        q.append(now_mono)
        _ip_daily[(ip, today)] = used_today + 1
        _ip_daily.move_to_end((ip, today))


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


def _is_reply_unread(admin_reply: str, replied_at: str, reply_read_at: str) -> bool:
    if not (admin_reply or "").strip() or not (replied_at or "").strip():
        return False
    if not (reply_read_at or "").strip():
        return True
    return reply_read_at < replied_at


def _serialize_item(r: Any) -> dict[str, Any]:
    page_key = (r["page"] or "").strip()
    has_shot = bool((r["screenshot_name"] or "").strip())
    reply_text = (r["admin_reply"] or "").strip()
    replied_at = (r["replied_at"] or "").strip()
    reply_read_at = (r["reply_read_at"] or "").strip()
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
        "admin_reply": reply_text,
        "replied_at": replied_at,
        "reply_read_at": reply_read_at,
        "has_reply": bool(reply_text),
        "reply_unread": _is_reply_unread(reply_text, replied_at, reply_read_at),
        "can_reply": r["user_id"] is not None,
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _serialize_user_item(r: Any) -> dict[str, Any]:
    """面向提交用户本人的脱敏视图，严格不返回 admin_note / IP / UA 等内部字段。"""
    page_key = (r["page"] or "").strip()
    has_shot = bool((r["screenshot_name"] or "").strip())
    reply_text = (r["admin_reply"] or "").strip()
    replied_at = (r["replied_at"] or "").strip()
    reply_read_at = (r["reply_read_at"] or "").strip()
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
        "admin_reply": reply_text,
        "replied_at": replied_at,
        "reply_read_at": reply_read_at,
        "unread": _is_reply_unread(reply_text, replied_at, reply_read_at),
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


def _serve_screenshot_file(shot_name: str) -> FileResponse:
    shot_path = _safe_screenshot_path(shot_name)
    if shot_path is None:
        raise HTTPException(status_code=404, detail="截图文件不存在")

    ext = shot_path.suffix.lower().lstrip(".")
    media_type = {
        "webp": "image/webp",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
    }.get(ext, "application/octet-stream")
    return FileResponse(
        shot_path,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "Content-Encoding": "identity",
        },
    )


@router.get("/api/feedback/mine")
def list_my_feedback(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    user=Depends(vpp_auth.current_user),
) -> dict[str, Any]:
    """登录用户查看自己提交过的反馈及管理员站内回复，返回未读回复数。"""
    vpp_auth.private(response)
    initialize()
    uid = int(user["id"])
    with vpp_store.db() as c:
        rows = c.execute(
            "SELECT * FROM site_feedback WHERE user_id = ? ORDER BY id DESC",
            (uid,),
        ).fetchall()

    items: list[dict[str, Any]] = []
    unread_count = 0
    for idx, r in enumerate(rows):
        if _is_reply_unread(r["admin_reply"] or "", r["replied_at"] or "", r["reply_read_at"] or ""):
            unread_count += 1
        if idx < limit:
            items.append(_serialize_user_item(r))

    return {
        "total": len(rows),
        "unread_count": unread_count,
        "items": items,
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


@router.get("/api/feedback/mine/{feedback_id}/screenshot")
def get_my_feedback_screenshot(
    feedback_id: int,
    user=Depends(vpp_auth.current_user),
) -> FileResponse:
    """登录用户查看自己提交的反馈截图。"""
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


@router.get("/api/admin/feedback")
def admin_list_feedback(
    response: Response,
    status: str = Query("all", pattern="^(all|open|planned|resolved|archived)$"),
    category: str = Query("all", pattern="^(all|bug|data|feature|quota)$"),
    q: str = Query("", max_length=120),
    limit: int = Query(100, ge=1, le=300),
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员查看用户反馈列表、状态汇总与筛选。"""
    vpp_auth.private(response)
    initialize()
    today_prefix = _today_cn()
    q_clean = q.strip().lower()

    with vpp_store.db() as c:
        rows = c.execute("SELECT * FROM site_feedback ORDER BY id DESC").fetchall()

    counts = {
        "total": len(rows),
        "open": 0,
        "planned": 0,
        "resolved": 0,
        "archived": 0,
        "today": 0,
        "replied": 0,
    }
    filtered: list[dict[str, Any]] = []
    for r in rows:
        st = r["status"]
        if st in counts:
            counts[st] += 1
        if (r["admin_reply"] or "").strip():
            counts["replied"] += 1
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
        item = _serialize_item(r)
        if q_clean:
            hay = " ".join(
                (
                    item["message"],
                    item["contact"],
                    item["user_email"],
                    item["page_label"],
                    item["admin_note"],
                    item["admin_reply"],
                )
            ).lower()
            if q_clean not in hay:
                continue
        filtered.append(item)

    return {
        "summary": counts,
        "total": len(filtered),
        "items": filtered[:limit],
    }


@router.patch("/api/admin/feedback/{feedback_id}")
def admin_update_feedback(
    feedback_id: int,
    payload: FeedbackUpdatePayload,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员更新反馈处理状态、内部备注及面向登录用户的站内回复。"""
    vpp_auth.private(response)
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="反馈记录不存在")
        next_status = payload.status if payload.status is not None else row["status"]
        next_note = payload.admin_note.strip() if payload.admin_note is not None else row["admin_note"]
        next_reply = (row["admin_reply"] or "").strip()
        next_replied_at = (row["replied_at"] or "").strip()
        next_reply_read_at = (row["reply_read_at"] or "").strip()
        now_iso = _now_utc().isoformat(timespec="seconds")

        if payload.admin_reply is not None:
            cleaned_reply = payload.admin_reply.strip()
            if cleaned_reply and row["user_id"] is None:
                raise HTTPException(
                    status_code=400,
                    detail="该反馈为匿名游客提交，未关联账号，无法发送站内回复",
                )
            if cleaned_reply != next_reply:
                next_reply = cleaned_reply
                if cleaned_reply:
                    next_replied_at = now_iso
                    next_reply_read_at = ""
                else:
                    next_replied_at = ""
                    next_reply_read_at = ""

        c.execute(
            """
            UPDATE site_feedback
            SET status = ?,
                admin_note = ?,
                admin_reply = ?,
                replied_at = ?,
                reply_read_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                next_status,
                next_note,
                next_reply,
                next_replied_at,
                next_reply_read_at,
                now_iso,
                feedback_id,
            ),
        )
        updated = c.execute("SELECT * FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
    return {"ok": True, "item": _serialize_item(updated)}


@router.delete("/api/admin/feedback/{feedback_id}")
def admin_delete_feedback(
    feedback_id: int,
    response: Response,
    _admin=Depends(vpp_auth.require_admin),
) -> dict[str, Any]:
    """管理员删除指定反馈及其关联截图文件。"""
    vpp_auth.private(response)
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT screenshot_name FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="反馈记录不存在")
        shot_name = row["screenshot_name"] or ""
        c.execute("DELETE FROM site_feedback WHERE id = ?", (feedback_id,))

    if shot_name:
        shot_path = _safe_screenshot_path(shot_name)
        if shot_path is not None:
            shot_path.unlink(missing_ok=True)
    return {"ok": True, "deleted_id": feedback_id}


@router.get("/api/admin/feedback/{feedback_id}/screenshot")
def admin_get_feedback_screenshot(
    feedback_id: int,
    _admin=Depends(vpp_auth.require_admin),
) -> FileResponse:
    """管理员私有接口：读取反馈附带的截图原图。"""
    initialize()
    with vpp_store.db() as c:
        row = c.execute("SELECT screenshot_name FROM site_feedback WHERE id = ?", (feedback_id,)).fetchone()
    if not row or not (row["screenshot_name"] or "").strip():
        raise HTTPException(status_code=404, detail="该反馈未附带截图")
    return _serve_screenshot_file(row["screenshot_name"])
