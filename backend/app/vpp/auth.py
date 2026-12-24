"""邮箱 + 密码注册登录。初期不验证邮箱，只检查格式。会话令牌放在 HttpOnly Cookie 里，库里只存哈希。"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..analytics_attr import classify_channel, is_external_referrer, normalize_landing_page
from . import store

router = APIRouter(prefix='/api/auth')
COOKIE = 'vpp_session'
SESSION_DAYS = 30
EMAIL = re.compile(r'^[^\s@]{1,64}@[^\s@.]+(\.[^\s@.]+)+$')
DEFAULT_ADMIN_EMAILS = '2312582607@qq.com'


def admin_emails() -> set[str]:
    raw = os.getenv('ADMIN_EMAILS', DEFAULT_ADMIN_EMAILS)
    return {e.strip().lower() for e in raw.split(',') if e.strip()}


def is_admin_email(email: str) -> bool:
    return email.strip().lower() in admin_emails()
# PBKDF2 在所有 Python 构建里都可用；60 万次迭代是 OWASP 对 SHA-256 的推荐值。
ITERATIONS = 600_000
# 内存里的失败计数，重启清零：同一邮箱 15 分钟内最多失败 8 次；同一 IP 每小时最多注册 10 个账号。
WINDOW = 15*60
MAX_FAILURES = 8
SIGNUPS_PER_HOUR = 10
_failures, _signups = {}, {}


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)


class RegisterCredentials(Credentials):
    source: str = Field(default='', max_length=64)
    referrer: str = Field(default='', max_length=512)
    landing_page: str = Field(default='', max_length=64)


def now():
    return datetime.now(timezone.utc)


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    return f'pbkdf2${salt.hex()}${hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS).hex()}'


def check_password(password, stored):
    try:
        _, salt, digest = stored.split('$')
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), ITERATIONS)
    except ValueError:
        return False
    return hmac.compare_digest(actual, bytes.fromhex(digest))


def normalize(email):
    email = email.strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(422, '邮箱格式不正确')
    return email


def client_ip(request):
    # 站点前面只有本机 Nginx，X-Real-IP 由它写入；直连时退回连接地址。
    return request.headers.get('x-real-ip') or (request.client.host if request.client else '-')


def recent(table, key, window):
    stamps = [t for t in table.get(key, []) if time.monotonic() - t < window]
    table[key] = stamps
    return stamps


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(response, request, user_id):
    token = secrets.token_urlsafe(32)
    expires = now() + timedelta(days=SESSION_DAYS)
    with store.db() as c:
        c.execute('DELETE FROM sessions WHERE expires_at<?', (now().isoformat(),))
        c.execute('INSERT INTO sessions VALUES(?,?,?,?)', (digest(token), user_id, now().isoformat(), expires.isoformat()))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS*86400, path='/api', httponly=True, samesite='lax',
                        secure=request.headers.get('x-forwarded-proto') == 'https')


def current_user(request: Request):
    """依赖：读取登录用户，未登录返回 401。"""
    token = request.cookies.get(COOKIE)
    if token:
        store.initialize()
        with store.db() as c:
            row = c.execute('''SELECT u.id,u.email FROM sessions s JOIN users u ON u.id=s.user_id
              WHERE s.token_hash=? AND s.expires_at>?''', (digest(token), now().isoformat())).fetchone()
        if row:
            return {'id': row['id'], 'email': row['email'], 'is_admin': is_admin_email(row['email'])}
    raise HTTPException(401, '请先登录')


def require_admin(user=Depends(current_user)):
    """依赖：仅允许管理员邮箱访问。"""
    if not user.get('is_admin'):
        raise HTTPException(403, '无管理员权限')
    return user


def private(response: Response):
    response.headers['Cache-Control'] = 'no-store'


@router.post('/register')
def register(payload: RegisterCredentials, request: Request, response: Response):
    private(response)
    email = normalize(payload.email)
    if len(payload.password) < 8:
        raise HTTPException(422, '密码至少 8 位')
    ip = client_ip(request)
    if len(recent(_signups, ip, 3600)) >= SIGNUPS_PER_HOUR:
        raise HTTPException(429, '注册太频繁，请稍后再试')
    ua = request.headers.get('user-agent', '')
    req_host = request.headers.get('x-forwarded-host') or request.headers.get('host') or ''
    raw_ref = payload.referrer.strip()[:512]
    clean_ref = raw_ref if is_external_referrer(raw_ref, req_host) else ''
    signup_channel, signup_source = classify_channel(ua, clean_ref, payload.source, request_host=req_host)
    signup_landing_page = normalize_landing_page(payload.landing_page)
    store.initialize()
    try:
        with store.db() as c:
            user_id = c.execute(
                '''INSERT INTO users(email,password_hash,model,created_at,
                   signup_channel,signup_source,signup_landing_page,signup_referrer)
                   VALUES(?,?,?,?,?,?,?,?)''',
                (
                    email,
                    hash_password(payload.password),
                    store.DEFAULT_MODEL,
                    now().isoformat(),
                    signup_channel,
                    signup_source,
                    signup_landing_page,
                    clean_ref,
                ),
            ).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409, '这个邮箱已经注册，请直接登录') from None
    _signups.setdefault(ip, []).append(time.monotonic())
    open_session(response, request, user_id)
    return {'email': email, 'is_admin': is_admin_email(email)}


@router.post('/login')
def login(payload: Credentials, request: Request, response: Response):
    private(response)
    email = payload.email.strip().lower()
    if len(recent(_failures, email, WINDOW)) >= MAX_FAILURES:
        raise HTTPException(429, '尝试次数太多，请 15 分钟后再试')
    store.initialize()
    with store.db() as c:
        row = c.execute('SELECT id,password_hash FROM users WHERE email=?', (email,)).fetchone()
    # 邮箱不存在时也做一次哈希，避免靠响应时间判断邮箱是否注册。
    ok = check_password(payload.password, row['password_hash'] if row else hash_password('x'))
    if not (row and ok):
        _failures.setdefault(email, []).append(time.monotonic())
        raise HTTPException(401, '邮箱或密码不正确')
    _failures.pop(email, None)
    open_session(response, request, row['id'])
    return {'email': email, 'is_admin': is_admin_email(email)}


@router.post('/logout')
def logout(request: Request, response: Response):
    private(response)
    token = request.cookies.get(COOKIE)
    if token:
        with store.db() as c:
            c.execute('DELETE FROM sessions WHERE token_hash=?', (digest(token),))
    response.delete_cookie(COOKIE, path='/api')
    return {'ok': True}


@router.get('/session')
def session_status(request: Request, response: Response):
    """静默探测当前登录态：未登录返回 200 authenticated=false，避免未登录访问时控制台出现 401 报错。"""
    private(response)
    token = request.cookies.get(COOKIE)
    if token:
        store.initialize()
        with store.db() as c:
            row = c.execute('''SELECT u.id,u.email FROM sessions s JOIN users u ON u.id=s.user_id
              WHERE s.token_hash=? AND s.expires_at>?''', (digest(token), now().isoformat())).fetchone()
        if row:
            return {'authenticated': True, 'email': row['email'], 'is_admin': is_admin_email(row['email'])}
    return {'authenticated': False, 'email': None, 'is_admin': False}


@router.get('/me')
def me(response: Response, user=Depends(current_user)):
    private(response)
    return {'email': user['email'], 'is_admin': bool(user.get('is_admin'))}
