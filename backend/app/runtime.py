"""运行时基础设施：结构化日志、后台协程监督器与 web/worker 角色拆分。"""
from __future__ import annotations

import asyncio
import ctypes
import gc
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

_LOGGING_CONFIGURED = False
_LIBC_HANDLE: Any = False
log = logging.getLogger("app.runtime")


def trim_process_memory() -> None:
    """触发 Python GC 并请求 Linux glibc malloc_trim(0) 将空闲堆归还内核，降低容器匿名内存常驻。"""
    global _LIBC_HANDLE
    try:
        gc.collect()
    except Exception:
        pass
    if sys.platform != "linux":
        return
    if _LIBC_HANDLE is False:
        try:
            libc = ctypes.CDLL("libc.so.6")
            _LIBC_HANDLE = libc if hasattr(libc, "malloc_trim") else None
        except OSError:
            _LIBC_HANDLE = None
    if _LIBC_HANDLE is not None:
        try:
            _LIBC_HANDLE.malloc_trim(0)
        except Exception:
            pass


def configure_logging() -> None:
    """配置统一时间戳与模块名的结构化日志（幂等，重复调用安全）。"""
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return
    level_name = (os.getenv("LOG_LEVEL") or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            if handler.formatter is None:
                handler.setFormatter(formatter)
    root.setLevel(level)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _LOGGING_CONFIGURED = True


def normalized_role(raw: str | None) -> str:
    role = (raw or "all").strip().lower()
    if role in ("web", "worker", "all"):
        return role
    log.warning("未知 METEO_ROLE=%r，回退为 all", raw)
    return "all"


class TaskSupervisor:
    """后台协程监督器：捕获未处理异常、记录状态、指数退避重启并支持并发优雅退出。"""

    def __init__(self, stop_event: asyncio.Event | None = None) -> None:
        self._stop_event = stop_event
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._state: dict[str, dict[str, Any]] = {}

    def start(
        self,
        name: str,
        factory: Callable[[], Coroutine[Any, Any, Any]],
        *,
        oneshot: bool = False,
        initial_delay: float = 0.0,
    ) -> asyncio.Task[None]:
        self._state[name] = {
            "status": "starting",
            "oneshot": oneshot,
            "restarts": 0,
            "last_error": None,
            "last_started_at": None,
        }
        task = asyncio.create_task(
            self._run(name, factory, oneshot=oneshot, initial_delay=max(0.0, float(initial_delay))),
            name=f"bg:{name}",
        )
        self._tasks[name] = task
        return task

    async def _run(
        self,
        name: str,
        factory: Callable[[], Coroutine[Any, Any, Any]],
        *,
        oneshot: bool,
        initial_delay: float = 0.0,
    ) -> None:
        if initial_delay > 0.0:
            try:
                await asyncio.sleep(initial_delay)
            except asyncio.CancelledError:
                self._state[name]["status"] = "stopped"
                raise
            if self._stop_event is not None and self._stop_event.is_set():
                self._state[name]["status"] = "stopped"
                return
        backoff = 5.0
        while True:
            st = self._state[name]
            st["status"] = "running"
            st["last_started_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            try:
                await factory()
            except asyncio.CancelledError:
                st["status"] = "stopped"
                raise
            except Exception as exc:
                st["last_error"] = f"{type(exc).__name__}: {exc}"
                log.exception("后台任务 %s 异常退出", name)
                if oneshot:
                    st["status"] = "failed"
                    return
                if self._stop_event is not None and self._stop_event.is_set():
                    st["status"] = "stopped"
                    return
                st["restarts"] += 1
                st["status"] = "restarting"
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 2.0)
                continue

            if oneshot or (self._stop_event is not None and self._stop_event.is_set()):
                st["status"] = "completed" if oneshot else "stopped"
                return

            # 守护循环在未收到停止信号时意外正常返回，记录并重启
            st["restarts"] += 1
            st["status"] = "restarting"
            st["last_error"] = "unexpected clean exit"
            log.warning("后台守护任务 %s 意外提前返回，%ss 后重启", name, int(backoff))
            await asyncio.sleep(backoff)
            backoff = min(60.0, backoff * 2.0)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {name: dict(info) for name, info in self._state.items()}

    async def stop(self, timeout: float = 8.0) -> None:
        if not self._tasks:
            return
        for task in self._tasks.values():
            if not task.done():
                task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*self._tasks.values(), return_exceptions=True),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            pending = [name for name, t in self._tasks.items() if not t.done()]
            log.warning("后台任务停止超时 (%.1fs)，剩余任务：%s", timeout, ", ".join(pending))
        self._tasks.clear()


def start_web_tasks(supervisor: TaskSupervisor) -> None:
    """Web 进程内轻量内存预热协程（串行预热 + 逐步归还堆内存，不执行重型网格抓取与写盘）。"""
    from .open_api.service import open_api_warmup_loop
    from .open_api.warnings import warnings_sync_loop
    from .price.arbitrage import warm_readonly_caches as warm_price_readonly
    from .province_stats import shapes as load_province_shapes
    from .site_forecast import list_stations as warm_list_stations
    from .stations.distributed_pv import build_county_ledger as warm_county_ledger
    from .vpp.service import warm_readonly_caches as warm_vpp_readonly

    async def _warm_web_sequential() -> None:
        steps: tuple[tuple[str, Callable[[], Any]], ...] = (
            ("shapes", load_province_shapes),
            ("vpp", warm_vpp_readonly),
            ("price", warm_price_readonly),
            ("stations", warm_list_stations),
            ("county_ledger", warm_county_ledger),
        )
        for step_name, fn in steps:
            try:
                await asyncio.to_thread(fn)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Web 预热步骤 %s 跳过", step_name, exc_info=True)
            trim_process_memory()

    async def _periodic_memory_trim_loop() -> None:
        """定期回收 Python 堆与 glibc arena 空闲页，防止长驻 Web 容器匿名内存缓步爬升。"""
        interval = max(60.0, float(os.getenv("WEB_MEMORY_TRIM_SECONDS", "600")))
        while True:
            await asyncio.to_thread(trim_process_memory)
            await asyncio.sleep(interval)

    supervisor.start("web_warm", _warm_web_sequential, oneshot=True)
    supervisor.start("warnings_sync", warnings_sync_loop, initial_delay=15.0)
    supervisor.start("open_api_warmup", open_api_warmup_loop, initial_delay=30.0)
    supervisor.start("web_memory_trim", _periodic_memory_trim_loop, initial_delay=120.0)


def start_worker_tasks(supervisor: TaskSupervisor) -> None:
    """Worker 进程内重型落盘与 SQLite 同步协程（错峰启动，避免重启瞬间并发峰值叠加触发 cgroup OOM）。"""
    from .basemap_service import warm_world_imagery
    from .config import get_settings
    from .ecmwf_ifs01_ea import ifs01_ea_sync_loop
    from .ensemble_china import ensemble_sync_loop
    from .forecast_cache import sync_loop
    from .grid.briefing import briefing_loop
    from .grid.forecast import grid_dispatch_loop
    from .grid.limit_feed import limit_loop
    from .grid.source_loop import source_loop
    from .price.fetcher import price_loop
    from .precip_nowcast import precip_nowcast_sync_loop
    from .satellite_service import satellite_loop
    from .seo import seo_push_loop
    from .site_forecast import power_outlook_loop
    from .stations.pipeline import station_sync_loop
    from .knowledge.pipeline import knowledge_sync_loop
    from .vpp.service import vpp_loop

    settings = get_settings()
    supervisor.start("nwp_sync", sync_loop, initial_delay=0.0)
    supervisor.start("price_sync", price_loop, initial_delay=5.0)
    supervisor.start("satellite_sync", satellite_loop, initial_delay=10.0)
    supervisor.start("power_outlook", power_outlook_loop, initial_delay=12.0)
    supervisor.start("basemap_warm", warm_world_imagery, oneshot=True, initial_delay=15.0)
    supervisor.start("grid_dispatch", grid_dispatch_loop, initial_delay=20.0)
    supervisor.start("briefing_push", briefing_loop, initial_delay=25.0)
    supervisor.start("vpp_sync", vpp_loop, initial_delay=35.0)
    if settings.grid_limits_url or settings.grid_history_url:
        supervisor.start("grid_limits", lambda: limit_loop(settings), initial_delay=30.0)
    if settings.grid_sources_enabled:
        supervisor.start("grid_sources", lambda: source_loop(settings.data_dir), initial_delay=45.0)
    supervisor.start("ifs01_ea_sync", ifs01_ea_sync_loop, initial_delay=50.0)
    supervisor.start("ensemble_sync", ensemble_sync_loop, initial_delay=60.0)
    supervisor.start("precip_nowcast_sync", precip_nowcast_sync_loop, initial_delay=65.0)
    supervisor.start("station_sync", station_sync_loop, initial_delay=75.0)
    supervisor.start("seo_push", seo_push_loop, initial_delay=90.0)
    supervisor.start("knowledge_sync", knowledge_sync_loop, initial_delay=95.0)
