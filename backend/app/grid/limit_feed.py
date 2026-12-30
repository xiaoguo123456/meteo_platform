"""授权来源的整表同步。保持独立缓存，人工表不写入网络下载内容。"""
import asyncio
import logging
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from ..config import Settings
from .transmission import CST, feed_path, parse_constraints

log = logging.getLogger(__name__)


def publish(path: Path, data: bytes, now: datetime) -> None:
    releases, batches = parse_constraints(data)
    if not releases or releases[-1] > now:
        raise ValueError("空表或包含未来发布的批次")
    latest = {}
    for ts in releases:
        latest.update(batches[ts])
    if not any(t >= now.replace(minute=0, second=0, microsecond=0) for _, t in latest):
        raise ValueError("缺少当前或未来时段")
    if path.exists():
        previous = path.read_bytes()
        if previous == data:
            return
        try:
            _, old = parse_constraints(previous)
        except ValueError:
            old = {}
        for issued, rows in old.items():
            for key, row in rows.items():
                if key[1] < now - timedelta(days=29):
                    continue
                new = latest.get(key)
                if not new or new.published < issued or (new.published == issued and new != row):
                    raise ValueError("快照缺行、批次回退或未变更发布时间")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    os.replace(tmp.name, path)


async def _download(client: httpx.AsyncClient, address: str, token: str) -> bytes:
    url = httpx.URL(address)
    if url.scheme != "https" or not url.host or url.userinfo or url.fragment or url.query:
        raise ValueError("授权地址须使用无凭据、无查询参数的 HTTPS 地址")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = bytearray()
    async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
        response.raise_for_status()
        async for block in response.aiter_bytes(65536):
            if len(data) + len(block) > 16_000_000:
                raise ValueError("运行表超过大小限制")
            data.extend(block)
    return bytes(data)


async def refresh(settings: Settings, client: httpx.AsyncClient) -> None:
    data = await _download(client, settings.grid_limits_url, settings.grid_limits_token.get_secret_value())
    path = feed_path(settings.data_dir, settings.grid_limits_url)
    await asyncio.to_thread(publish, path, data, datetime.now(CST))


async def refresh_history(settings: Settings, client: httpx.AsyncClient) -> int:
    from . import measurements

    data = await _download(client, settings.grid_history_url, settings.grid_history_token.get_secret_value())
    path = measurements.archive(settings.data_dir, settings.grid_history_url)
    count = await asyncio.to_thread(measurements.ingest, path, data, datetime.now(CST))
    log.info("通道实绩同步成功，新增 %d 条区间记录", count)
    return count


async def _loop(settings, update, label, seconds):
    async with httpx.AsyncClient(timeout=20) as client:
        while True:
            try:
                await asyncio.wait_for(update(settings, client), timeout=90)
            except Exception as exc:
                # 不将认证头、远端内容、带业务标识的地址写入服务日志。
                log.warning("%s同步失败，保留已有资料 %s", label, type(exc).__name__)
            await asyncio.sleep(seconds)


async def limit_loop(settings: Settings) -> None:
    jobs = []
    if settings.grid_limits_url:
        jobs.append(_loop(settings, refresh, "分时限额", 900))
    if settings.grid_history_url:
        jobs.append(_loop(settings, refresh_history, "通道实绩", 3600))
    if not jobs:
        return
    await asyncio.gather(*jobs)
