"""Tavily 搜索 API 多密钥轮询池：自动均衡消耗额度、遇限流/配额耗尽无缝切换备用 Key，严禁日志打印任何明文密钥。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from . import store

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_COOLDOWN_SETTING_KEY = "tavily_key_cooldowns_v1"
_DEFAULT_DAILY_CALL_LIMIT = 1200

_pool_lock = threading.Lock()
_rr_cursor = 0


class TavilyNotConfiguredError(RuntimeError):
    """未配置任何 Tavily API 密钥。"""


class TavilyPoolExhaustedError(RuntimeError):
    """密钥池中全部 Tavily Key 均已触发额度耗尽或限流冷却。"""


def _load_raw_keys() -> list[str]:
    """从环境变量 TAVILY_API_KEYS（逗号/换行/分号分隔）及 TAVILY_API_KEY 加载并去重，严禁硬编码或外泄。"""
    chunks: list[str] = []
    for var in ("TAVILY_API_KEYS", "TAVILY_API_KEY"):
        val = os.getenv(var, "").strip()
        if val:
            chunks.append(val)
    seen: set[str] = set()
    keys: list[str] = []
    for raw in chunks:
        for tok in re.split(r"[\s,;]+", raw):
            k = tok.strip().strip('"').strip("'")
            if k and k not in seen:
                seen.add(k)
                keys.append(k)
    return keys


def _key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _load_cooldowns() -> dict[str, dict[str, str]]:
    raw = store.get_setting(_COOLDOWN_SETTING_KEY, "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cooldowns(cooldowns: dict[str, dict[str, str]]) -> None:
    try:
        store.set_setting(_COOLDOWN_SETTING_KEY, json.dumps(cooldowns, ensure_ascii=False))
    except Exception:
        pass


def _is_in_cooldown(entry: dict[str, str] | None, now_utc: datetime) -> bool:
    if not entry:
        return False
    until_raw = str(entry.get("until") or "").strip()
    if not until_raw:
        return False
    try:
        until_dt = datetime.fromisoformat(until_raw)
        if until_dt.tzinfo is None:
            until_dt = until_dt.replace(tzinfo=timezone.utc)
        return now_utc < until_dt
    except Exception:
        return False


def _daily_usage_key() -> str:
    return f"tavily_calls_{store.today_cn()}"


def _get_calls_today() -> int:
    try:
        return int(store.get_setting(_daily_usage_key(), "0") or 0)
    except Exception:
        return 0


def _inc_calls_today() -> int:
    with _pool_lock:
        cur = _get_calls_today() + 1
        try:
            store.set_setting(_daily_usage_key(), str(cur))
        except Exception:
            pass
        return cur


def daily_call_limit() -> int:
    try:
        return max(10, int(os.getenv("TAVILY_DAILY_CALLS_LIMIT", str(_DEFAULT_DAILY_CALL_LIMIT))))
    except Exception:
        return _DEFAULT_DAILY_CALL_LIMIT


def get_tavily_pool_status() -> dict[str, Any]:
    """返回 Tavily 密钥池健康状态摘要（仅数量与配额计数，绝不包含任何密钥内容）。"""
    keys = _load_raw_keys()
    cooldowns = _load_cooldowns()
    now_utc = datetime.now(timezone.utc)
    healthy = 0
    exhausted = 0
    for k in keys:
        fp = _key_fingerprint(k)
        if _is_in_cooldown(cooldowns.get(fp), now_utc):
            exhausted += 1
        else:
            healthy += 1
    return {
        "configured": len(keys) > 0,
        "total_keys": len(keys),
        "healthy_keys": healthy,
        "exhausted_keys": exhausted,
        "calls_today": _get_calls_today(),
        "daily_limit": daily_call_limit(),
    }


def _mark_key_cooldown(fp: str, *, hours: float, reason: str) -> None:
    with _pool_lock:
        cds = _load_cooldowns()
        until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")
        cds[fp] = {"until": until, "reason": reason[:80]}
        _save_cooldowns(cds)


def _select_ordered_candidates() -> list[tuple[str, str]]:
    """按轮询指针返回当前可用的 (fingerprint, api_key) 顺序列表，自动摊平各 Key 消耗。"""
    global _rr_cursor
    keys = _load_raw_keys()
    if not keys:
        raise TavilyNotConfiguredError("未配置 TAVILY_API_KEYS 环境变量")
    cooldowns = _load_cooldowns()
    now_utc = datetime.now(timezone.utc)
    active: list[tuple[str, str]] = []
    for k in keys:
        fp = _key_fingerprint(k)
        if not _is_in_cooldown(cooldowns.get(fp), now_utc):
            active.append((fp, k))
    if not active:
        raise TavilyPoolExhaustedError(f"Tavily 密钥池全部 {len(keys)} 个 Key 均处于配额冷却中")
    with _pool_lock:
        start = _rr_cursor % len(active)
        _rr_cursor = (_rr_cursor + 1) % max(1, len(active))
    return active[start:] + active[:start]


def _classify_failure(status_code: int, body_text: str) -> tuple[bool, float, str]:
    """判定是否应切换下一个 Key，以及冷却时长（小时）。返回 (should_rotate, cooldown_hours, reason)。"""
    low = (body_text or "").lower()
    if status_code in {401, 402, 403, 432, 433}:
        return True, 24.0 * 15, f"HTTP {status_code} 额度耗尽或密钥失效"
    if status_code == 429:
        if any(tok in low for tok in ("plan", "credit", "quota", "exceeded", "usage limit")):
            return True, 24.0 * 15, "HTTP 429 额度已用尽"
        return True, 2.0, "HTTP 429 频控冷却"
    if any(tok in low for tok in ("usage limit", "credit limit", "quota exceeded", "unauthorized", "invalid api key")):
        return True, 24.0 * 15, "响应提示额度耗尽或密钥无效"
    return False, 0.0, f"HTTP {status_code}"


async def search_tavily(
    query: str,
    *,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    max_results: int = 10,
    search_depth: str = "basic",
    include_raw_content: bool = False,
    timeout: float = 16.0,
) -> list[dict[str, str]]:
    """使用密钥池执行单次 Tavily 搜索：遇 429/432/433/401 自动无缝切至下一可用 Key 重试。"""
    q = (query or "").strip()
    if not q:
        return []
    if _get_calls_today() >= daily_call_limit():
        raise TavilyPoolExhaustedError(f"已达今日 Tavily 调用上限（{daily_call_limit()} 次），自动熔断保护额度")

    candidates = _select_ordered_candidates()
    last_err: Exception | None = None

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        for fp, api_key in candidates:
            body: dict[str, Any] = {
                "api_key": api_key,
                "query": q,
                "search_depth": search_depth,
                "max_results": max(1, min(int(max_results), 20)),
                "include_raw_content": bool(include_raw_content),
                "include_answer": False,
            }
            if include_domains:
                body["include_domains"] = list(include_domains)
            if exclude_domains:
                body["exclude_domains"] = list(exclude_domains)
            try:
                resp = await client.post(
                    TAVILY_SEARCH_URL,
                    json=body,
                    headers={"Content-Type": "application/json", "User-Agent": "QingchuanMeteo/1.0"},
                )
            except httpx.HTTPError as exc:
                last_err = exc
                continue

            if resp.status_code == 200:
                _inc_calls_today()
                try:
                    data = resp.json()
                except Exception as exc:
                    last_err = exc
                    continue
                results = data.get("results") or []
                out: list[dict[str, str]] = []
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    url = str(item.get("url") or "").strip()
                    title = str(item.get("title") or "").strip()
                    content = str(item.get("content") or "").strip()
                    raw_c = str(item.get("raw_content") or "").strip()[:14000] if include_raw_content else ""
                    pub = str(item.get("published_date") or "").strip()
                    if url.startswith(("http://", "https://")) and title:
                        rec = {
                            "url": url,
                            "title": title,
                            "content": content,
                            "published_date": pub,
                        }
                        if raw_c:
                            rec["raw_content"] = raw_c
                        out.append(rec)
                return out

            should_rotate, cooldown_hours, reason = _classify_failure(resp.status_code, resp.text[:400])
            if should_rotate:
                _mark_key_cooldown(fp, hours=cooldown_hours, reason=reason)
                last_err = RuntimeError(f"Tavily key[{fp[:6]}] {reason}")
                continue
            last_err = RuntimeError(f"Tavily 搜索失败（HTTP {resp.status_code}）")
            break

    if last_err is not None:
        raise TavilyPoolExhaustedError(str(last_err))
    return []
