"""大体积准静态 JSON 接口的预序列化与预压缩响应缓存。

避免每次 HTTP 请求都由 Python 重复执行 `json.dumps` 与 `GZipMiddleware(level=6)` 实时压缩，
同时自动支持 `ETag` / `If-None-Match` 304 协商，与 `GZipMiddleware` 协同（响应已携带
`Content-Encoding: gzip` 时中间件会自动透传，不会二次压缩）。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
from collections import OrderedDict
from typing import Any, Mapping

from fastapi import Request, Response

_LOCK = threading.Lock()
_MAX_ENTRIES = 48
_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_ENCODED_BYTES = 0
# cache_key -> (stored_bytes, is_gzipped, strong_etag)
# 大于 1 KB 的响应只常驻 gzip 压缩字节（节省 80%+ 进程内存），极少数不支持 gzip 的客户端按需即时解压。
_ENCODED_CACHE: OrderedDict[Any, tuple[bytes, bool, str]] = OrderedDict()


def clear_http_response_cache() -> None:
    """清空预编码 JSON/gzip 响应缓存。"""
    global _ENCODED_BYTES
    with _LOCK:
        _ENCODED_CACHE.clear()
        _ENCODED_BYTES = 0


def _encode_payload(payload: Any) -> tuple[bytes, bool, str]:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.blake2b(raw, digest_size=12).hexdigest()
    etag = f'"{digest}"'
    if len(raw) >= 1024:
        return gzip.compress(raw, compresslevel=6), True, etag
    return raw, False, etag


def _get_or_encode(cache_key: Any, payload_or_factory: Any) -> tuple[bytes, bool, str]:
    global _ENCODED_BYTES
    with _LOCK:
        hit = _ENCODED_CACHE.get(cache_key)
        if hit is not None:
            _ENCODED_CACHE.move_to_end(cache_key)
            return hit
    payload = payload_or_factory() if callable(payload_or_factory) else payload_or_factory
    encoded = _encode_payload(payload)
    entry_size = len(encoded[0])
    with _LOCK:
        old = _ENCODED_CACHE.pop(cache_key, None)
        if old is not None:
            _ENCODED_BYTES = max(0, _ENCODED_BYTES - len(old[0]))
        _ENCODED_CACHE[cache_key] = encoded
        _ENCODED_CACHE.move_to_end(cache_key)
        _ENCODED_BYTES += entry_size
        while (len(_ENCODED_CACHE) > _MAX_ENTRIES or _ENCODED_BYTES > _MAX_TOTAL_BYTES) and len(_ENCODED_CACHE) > 1:
            _, removed = _ENCODED_CACHE.popitem(last=False)
            _ENCODED_BYTES = max(0, _ENCODED_BYTES - len(removed[0]))
    return encoded


def _accepts_gzip(request: Request) -> bool:
    ae = request.headers.get("accept-encoding") or ""
    return "gzip" in ae.lower()


def _etag_matches(if_none_match: str, etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.removeprefix("W/").strip()
    for part in if_none_match.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.removeprefix("W/").strip() == target:
            return True
    return False


def precompressed_json_response(
    request: Request,
    cache_key: Any,
    payload: Any,
    *,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """返回预序列化并按需预压缩的 JSON Response，命中 If-None-Match 时返回 304。"""
    body, is_gzipped, etag = _get_or_encode(cache_key, payload)
    out_headers: dict[str, str] = dict(headers or {})
    out_headers["ETag"] = etag
    vary_existing = out_headers.get("Vary", "")
    if "accept-encoding" not in vary_existing.lower():
        out_headers["Vary"] = f"{vary_existing}, Accept-Encoding" if vary_existing else "Accept-Encoding"

    if _etag_matches(request.headers.get("if-none-match") or "", etag):
        return Response(status_code=304, headers=out_headers)

    if is_gzipped and _accepts_gzip(request):
        out_headers["Content-Encoding"] = "gzip"
        return Response(
            content=body,
            media_type="application/json; charset=utf-8",
            headers=out_headers,
        )

    raw_content = gzip.decompress(body) if is_gzipped else body
    return Response(
        content=raw_content,
        media_type="application/json; charset=utf-8",
        headers=out_headers,
    )
