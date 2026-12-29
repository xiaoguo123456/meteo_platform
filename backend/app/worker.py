"""独立后台 Worker 进程入口：承载重型磁盘与 SQLite 同步协程，与 Web API 解耦隔离。"""
from __future__ import annotations

import asyncio
import logging
import signal

from .forecast_cache import STOP
from .open_api.service import close_http_client
from .runtime import TaskSupervisor, configure_logging, start_worker_tasks
from .site_forecast import close_site_http_client

log = logging.getLogger("app.worker")


async def run_worker() -> None:
    configure_logging()
    STOP.clear()
    supervisor = TaskSupervisor(stop_event=STOP)
    shutdown_event = asyncio.Event()

    loop = asyncio.get_running_loop()

    def _request_stop(sig_name: str) -> None:
        log.info("Worker 收到信号 %s，开始优雅退出...", sig_name)
        STOP.set()
        shutdown_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop, sig.name)
        except (NotImplementedError, RuntimeError):
            pass

    log.info("晴川气象 Worker 启动，开始挂载后台同步协程...")
    start_worker_tasks(supervisor)
    try:
        await shutdown_event.wait()
    finally:
        STOP.set()
        await supervisor.stop(timeout=8.0)
        await close_http_client()
        await close_site_http_client()
        log.info("晴川气象 Worker 已安全退出")


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
