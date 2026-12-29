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
# cache_key -> (raw_json_bytes, gzip_json_bytes, strong_etag)
_ENCODED_CACHE: OrderedDict[Any, tuple[bytes, bytes, str]] = OrderedDict()


def clear_http_response_cache() -> None:
    """清空预编码 JSON/gzip 响应缓存。"""
    with _LOCK:
        _ENCODED_CACHE.clear()


def _encode_payload(payload: Any) -> tuple[bytes, bytes, str]:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=6)
    digest = hashlib.blake2b(raw, digest_size=12).hexdigest()
    etag = f'"{digest}"'
    return raw, gz, etag


def _get_or_encode(cache_key: Any, payload_or_factory: Any) -> tuple[bytes, bytes, str]:
    with _LOCK:
        hit = _ENCODED_CACHE.get(cache_key)
        if hit is not None:
            _ENCODED_CACHE.move_to_end(cache_key)
            return hit
    payload = payload_or_factory() if callable(payload_or_factory) else payload_or_factory
    encoded = _encode_payload(payload)
    with _LOCK:
        _ENCODED_CACHE[cache_key] = encoded
        _ENCODED_CACHE.move_to_end(cache_key)
        while len(_ENCODED_CACHE) > _MAX_ENTRIES:
            _ENCODED_CACHE.popitem(last=False)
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
    raw, gz, etag = _get_or_encode(cache_key, payload)
    out_headers: dict[str, str] = dict(headers or {})
    out_headers["ETag"] = etag
    vary_existing = out_headers.get("Vary", "")
    if "accept-encoding" not in vary_existing.lower():
        out_headers["Vary"] = f"{vary_existing}, Accept-Encoding" if vary_existing else "Accept-Encoding"

    if _etag_matches(request.headers.get("if-none-match") or "", etag):
        return Response(status_code=304, headers=out_headers)

    if len(raw) >= 1024 and _accepts_gzip(request):
        out_headers["Content-Encoding"] = "gzip"
        return Response(
            content=gz,
            media_type="application/json; charset=utf-8",
            headers=out_headers,
        )

    return Response(
        content=raw,
        media_type="application/json; charset=utf-8",
        headers=out_headers,
    )
