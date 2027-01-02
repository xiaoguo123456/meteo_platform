#!/usr/bin/env python3
"""晴川气象 SQLite 在线一致性备份工具。

特性：
1. 使用 Python 标准库 sqlite3.Connection.backup() 执行在线热备份，支持 WAL 并发读写，无锁死风险；
2. 备份后对每个数据库执行 PRAGMA integrity_check 校验完整性；
3. 顺带归档自定义场站 JSON、电价 Token 与反馈截图目录；
4. 打包为时间戳 .tar.gz 归档并按保留天数自动清理旧快照；
5. 若配置了 --remote-uri 或环境变量 BACKUP_REMOTE_URI（支持 rclone / s3://），自动同步到异地对象存储。
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("backup_sqlite")

SQLITE_REL_PATHS = (
    "vpp/vpp.sqlite",
    "price/price.sqlite",
    "stations/stations.sqlite",
    "knowledge/knowledge.sqlite",
    "grid_verification.sqlite",
    "briefing_webhooks.sqlite",
)

EXTRA_FILES = (
    "site_stations.json",
    "price/token.json",
)

EXTRA_DIRS = (
    "feedback_uploads",
)


def backup_one_sqlite(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        src_conn.execute("PRAGMA busy_timeout=30000")
        dst_conn = sqlite3.connect(dst)
        try:
            src_conn.backup(dst_conn, pages=256, sleep=0.05)
            row = dst_conn.execute("PRAGMA integrity_check").fetchone()
            if not row or row[0] != "ok":
                raise RuntimeError(f"integrity_check failed for {src.name}: {row}")
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def discover_sqlite_files(data_dir: Path) -> list[Path]:
    found: list[Path] = []
    for rel in SQLITE_REL_PATHS:
        p = data_dir / rel
        if p.exists() and p.is_file():
            found.append(p)
    grid_sources = data_dir / "grid_sources"
    if grid_sources.is_dir():
        for p in sorted(grid_sources.glob("measurements-*.sqlite")):
            if p.is_file():
                found.append(p)
    return found


def run_backup(
    data_dir: Path,
    dest_dir: Path,
    *,
    keep_days: int = 3,
    remote_uri: str = "",
) -> Path:
    data_dir = data_dir.resolve()
    dest_dir = dest_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_name = f"qingchuan-backup-{stamp}.tar.gz"
    archive_path = dest_dir / archive_name
    tmp_archive = dest_dir / f".{archive_name}.part"

    db_files = discover_sqlite_files(data_dir)
    if not db_files:
        log.warning("数据目录 %s 未发现任何 SQLite 文件，仍继续归档配置文件", data_dir)

    with tempfile.TemporaryDirectory(prefix="qingchuan-bk-") as stage_raw:
        stage = Path(stage_raw)
        backed_up = 0
        for src in db_files:
            rel = src.relative_to(data_dir)
            dst = stage / rel
            backup_one_sqlite(src, dst)
            backed_up += 1
            log.info("SQLite 热备校验通过: %s (%d KB)", rel, dst.stat().st_size // 1024)

        for rel in EXTRA_FILES:
            src = data_dir / rel
            if src.exists() and src.is_file():
                dst = stage / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

        for rel in EXTRA_DIRS:
            src = data_dir / rel
            if src.exists() and src.is_dir():
                shutil.copytree(src, stage / rel, dirs_exist_ok=True)

        with tarfile.open(tmp_archive, "w:gz", compresslevel=6) as tar:
            for item in sorted(stage.rglob("*")):
                tar.add(item, arcname=str(item.relative_to(stage)), recursive=False)
        os.chmod(tmp_archive, 0o600)
        tmp_archive.replace(archive_path)

    log.info(
        "归档完成: %s (SQLite=%d, size=%.2f MB)",
        archive_path,
        backed_up,
        archive_path.stat().st_size / (1024 * 1024),
    )

    # 清理过期本地备份
    if keep_days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
        for old in sorted(dest_dir.glob("qingchuan-backup-*.tar.gz")):
            if old == archive_path:
                continue
            try:
                mtime = datetime.fromtimestamp(old.stat().st_mtime, tz=timezone.utc)
                if mtime < cutoff:
                    old.unlink()
                    log.info("清理过期备份: %s", old.name)
            except OSError as exc:
                log.warning("清理旧备份失败 %s: %s", old.name, exc)

    # 可选异地同步（配置 BACKUP_REMOTE_URI 时启用）
    remote_uri = remote_uri.strip()
    if remote_uri:
        _upload_remote(archive_path, remote_uri)

    return archive_path


def _upload_remote(archive_path: Path, remote_uri: str) -> None:
    target = f"{remote_uri.rstrip('/')}/{archive_path.name}"
    if remote_uri.startswith("s3://") and shutil.which("aws"):
        subprocess.run(["aws", "s3", "cp", str(archive_path), target, "--only-show-errors"], check=True)
        log.info("已同步至 S3: %s", target)
        return
    if shutil.which("rclone"):
        # 使用 copyto 直接写入目标对象键，避免旧版 rclone copy 先执行 Mkdir/桶检查触发 R2 501 NotImplemented
        subprocess.run(["rclone", "copyto", str(archive_path), target], check=True)
        log.info("已通过 rclone 同步至: %s", target)
        return
    log.warning("已配置 BACKUP_REMOTE_URI=%s，但宿主机未安装 aws/rclone，跳过异地同步", remote_uri)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    parser = argparse.ArgumentParser(description="晴川气象 SQLite 在线备份脚本")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.getenv("METEO_DATA_DIR", "/opt/qingchuan/data")),
        help="数据目录路径（默认 /opt/qingchuan/data）",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=Path(os.getenv("BACKUP_DIR", "/var/backups/qingchuan")),
        help="本地归档输出目录（默认 /var/backups/qingchuan）",
    )
    parser.add_argument(
        "--keep-days",
        type=int,
        default=int(os.getenv("BACKUP_KEEP_DAYS", "3")),
        help="本地备份保留天数（默认 3 天）",
    )
    parser.add_argument(
        "--remote-uri",
        default=os.getenv("BACKUP_REMOTE_URI", ""),
        help="可选异地目标（如 s3://bucket/qingchuan 或 rclone remote:path）",
    )
    args = parser.parse_args(argv)
    run_backup(
        args.data_dir,
        args.dest,
        keep_days=args.keep_days,
        remote_uri=args.remote_uri,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
