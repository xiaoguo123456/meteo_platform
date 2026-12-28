"""每日在独立进程内检查一次输电公开资料。"""
import asyncio
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)


async def source_loop(root: Path) -> None:
    await asyncio.sleep(180)
    while True:
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "app.grid.transmission_sources",
                "--data-dir", str(root.resolve()), "--scheduled",
                cwd=Path(__file__).resolve().parents[2],
            )
            try:
                if await asyncio.wait_for(proc.wait(), timeout=600):
                    log.warning("输电资料更新未完成，请查看 grid_sources/status.json 和采集日志")
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        except (OSError, asyncio.TimeoutError) as exc:
            log.warning("输电资料采集未完成 %s", exc)
        await asyncio.sleep(24 * 3600)
