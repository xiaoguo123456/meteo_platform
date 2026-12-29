"""共享网络安全、SSRF 防护、流式限字节抓取与有界限流工具。"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import threading
import time
from collections import OrderedDict, deque
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

_BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})


def is_public_ip(ip_str: str) -> bool:
    """仅放行公网可路由 IP（拦截私网、回环、链路本地、组播、保留、未指定及 CGNAT 100.64.0.0/10）。"""
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_public_url(url: str, *, require_https: bool = False) -> str:
    """同步校验 URL 协议、主机名与字面量 IP（不做 DNS 阻塞解析）。"""
    clean = (url or "").strip()
    parsed = urlparse(clean)
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        raise ValueError("出于安全限制，仅支持合法的 HTTPS 网址" if require_https else "仅支持合法的 http/https 网址")
    if parsed.username or parsed.password:
        raise ValueError("出于安全限制，网址不能包含内嵌账号密码")
    host = (parsed.hostname or "").strip().lower()
    if (
        not host
        or host in _BLOCKED_HOSTS
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        raise ValueError("不允许访问内网或本机地址")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return clean
    if not is_public_ip(host):
        raise ValueError("不允许访问内网或保留 IP 地址")
    return clean


async def resolve_and_verify_public_host(url: str, *, require_https: bool = False) -> list[str]:
    """异步解析目标主机 DNS 并校验全部解析结果均为公网 IP，失败时默认拒绝（fail-closed）。"""
    clean = assert_public_url(url, require_https=require_https)
    parsed = urlparse(clean)
    host = (parsed.hostname or "").strip()
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"目标域名解析失败，已拦截：{host}") from exc

    ips: list[str] = []
    for _, _, _, _, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise ValueError(f"目标域名解析至非公网地址 ({ip_str})，已拦截")
        if ip_str not in ips:
            ips.append(ip_str)
    if not ips:
        raise ValueError(f"目标域名未返回有效公网地址：{host}")
    return ips


async def safe_fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 18.0,
    max_bytes: int = 3 * 1024 * 1024,
    max_redirects: int = 5,
    require_https: bool = False,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str, httpx.Headers]:
    """逐跳 SSRF 校验 + 流式字节上限安全抓取，杜绝重定向穿透内网与大响应体 OOM。"""
    current_url = assert_public_url(url, require_https=require_https)
    own_client = client is None
    active_client = client or httpx.AsyncClient(headers=headers, follow_redirects=False, timeout=timeout)
    try:
        for _ in range(max_redirects + 1):
            await resolve_and_verify_public_host(current_url, require_https=require_https)
            req_headers = headers if not own_client else None
            async with active_client.stream("GET", current_url, headers=req_headers, follow_redirects=False) as resp:
                if resp.status_code in {301, 302, 303, 307, 308}:
                    loc = resp.headers.get("location")
                    if not loc:
                        resp.raise_for_status()
                    current_url = assert_public_url(urljoin(str(resp.url), loc), require_https=require_https)
                    continue
                resp.raise_for_status()
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise ValueError(f"目标资源体积超过 {max_bytes // (1024 * 1024)} MB 上限")
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError(f"目标资源体积超过 {max_bytes // (1024 * 1024)} MB 上限")
                return bytes(buf), str(resp.url), resp.headers
        raise ValueError("重定向次数过多，已拦截")
    finally:
        if own_client:
            await active_client.aclose()


class BoundedWindowLimiter:
    """线程安全、带键数量上限的滑动窗口计数器（LRU 淘汰，杜绝内存泄漏）。"""

    def __init__(self, max_keys: int = 10_000) -> None:
        self._max_keys = max(1, int(max_keys))
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buckets)

    def count_recent(self, key: str, window_seconds: float) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                return 0
            while q and now - q[0] >= window_seconds:
                q.popleft()
            if not q:
                self._buckets.pop(key, None)
                return 0
            self._buckets.move_to_end(key)
            return len(q)

    def record(self, key: str, window_seconds: float) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                q = deque()
                self._buckets[key] = q
            else:
                while q and now - q[0] >= window_seconds:
                    q.popleft()
                self._buckets.move_to_end(key)
            q.append(now)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return len(q)

    def check_and_record(self, key: str, window_seconds: float, limit: int) -> tuple[bool, int, int]:
        """原子检查并记入一次请求，返回 (allowed, current_count, retry_after_seconds)。"""
        now = time.monotonic()
        with self._lock:
            q = self._buckets.get(key)
            if q is not None:
                while q and now - q[0] >= window_seconds:
                    q.popleft()
                if not q:
                    self._buckets.pop(key, None)
                    q = None
            if q is not None and len(q) >= limit:
                self._buckets.move_to_end(key)
                retry_after = max(1, int(window_seconds - (now - q[0])))
                return False, len(q), retry_after
            if q is None:
                q = deque()
                self._buckets[key] = q
            else:
                self._buckets.move_to_end(key)
            q.append(now)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return True, len(q), 0

    def pop(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()
