#!/usr/bin/env python3
"""本地公众号导出目录一键同步脚本（零第三方依赖，仅使用 Python 标准库）。

适用场景（方案 B）：
  在个人电脑上使用 wechatDownload / WeChat-Publisher 等工具将「兰木达电力现货」「大地量子」
  「清能互联」等公众号文章导出为本地文件夹（.md / .html / .json / .csv / .pdf / .zip）后，
  运行本脚本即可自动打包增量上传到晴川观象管理后台「行业知识库」，自动按目录名归属公众号、
  去重并经过两级相关性过滤入库。

示例：
  python3 scripts/sync_knowledge_local.py ./wechat_exports --email 2312582607@qq.com
  METEO_ADMIN_EMAIL=2312582607@qq.com METEO_ADMIN_PASSWORD='xxx' \\
      python3 scripts/sync_knowledge_local.py ./wechat_exports
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import http.cookiejar
import io
import json
import os
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

SUPPORTED_EXTS = frozenset({".md", ".markdown", ".txt", ".html", ".htm", ".json", ".csv", ".pdf", ".zip"})
SKIP_DIRS = frozenset({".git", "__MACOSX", "node_modules", ".venv", "venv", "__pycache__"})
DEFAULT_BASE_URL = "https://meteo.weishenai.cn"
DEFAULT_STATE_FILE = Path.home() / ".meteo_knowledge_synced.json"
MAX_BATCH_RAW_BYTES = 8 * 1024 * 1024
MAX_BATCH_FILES = 120
MAX_SINGLE_ZIP_BYTES = 20 * 1024 * 1024


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_files(targets: list[str]) -> list[tuple[Path, str]]:
    """递归扫描目标路径，返回 [(绝对路径, 相对归档名)]，保留父目录名用于自动匹配公众号。"""
    found: list[tuple[Path, str]] = []
    seen: set[Path] = set()

    for raw in targets:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            print(f"[跳过] 路径不存在：{raw}", file=sys.stderr)
            continue
        if p.is_file():
            if p.suffix.lower() in SUPPORTED_EXTS and p not in seen:
                seen.add(p)
                parent_hint = p.parent.name
                arc = f"{parent_hint}/{p.name}" if parent_hint else p.name
                found.append((p, arc))
            continue

        for root, dirs, files in os.walk(p):
            dirs[:] = [d for d in sorted(dirs) if d not in SKIP_DIRS and not d.startswith(".")]
            root_path = Path(root)
            for fname in sorted(files):
                if fname.startswith(".") or fname.startswith("._"):
                    continue
                fp = (root_path / fname).resolve()
                if fp.suffix.lower() not in SUPPORTED_EXTS or fp in seen:
                    continue
                seen.add(fp)
                rel = fp.relative_to(p).as_posix()
                # 若直接放在导出根目录下，补一层根目录名作为公众号目录线索（例如 ./大地量子/xxx.md）
                if "/" not in rel and p.name:
                    arc = f"{p.name}/{rel}"
                else:
                    arc = rel
                found.append((fp, arc))

    return found


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {"synced": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("synced"), dict):
            return data
    except Exception:
        pass
    return {"synced": {}}


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_path)


def build_upload_batches(
    entries: list[tuple[Path, str, str]],
) -> list[tuple[str, bytes, list[tuple[Path, str]]]]:
    """将待上传文件打包成多个批量负载，返回 [(filename, bytes, [(path, sha256), ...])]。"""
    batches: list[tuple[str, bytes, list[tuple[Path, str]]]] = []
    loose_buf: list[tuple[Path, str, str, bytes]] = []
    loose_bytes = 0
    batch_idx = 0

    def _flush_loose() -> None:
        nonlocal loose_buf, loose_bytes, batch_idx
        if not loose_buf:
            return
        batch_idx += 1
        zbuf = io.BytesIO()
        used: set[str] = set()
        meta_list: list[tuple[Path, str]] = []
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fp, arc, digest, raw in loose_buf:
                name = arc.lstrip("/")
                if name in used:
                    stem = Path(name).stem
                    suf = Path(name).suffix
                    parent = Path(name).parent.as_posix()
                    name = f"{parent}/{stem}_{digest[:6]}{suf}" if parent and parent != "." else f"{stem}_{digest[:6]}{suf}"
                used.add(name)
                zf.writestr(name, raw)
                meta_list.append((fp, digest))
        batches.append((f"local_sync_batch_{batch_idx}.zip", zbuf.getvalue(), meta_list))
        loose_buf = []
        loose_bytes = 0

    for fp, arc, digest in entries:
        raw = fp.read_bytes()
        if fp.suffix.lower() == ".zip":
            if len(raw) > MAX_SINGLE_ZIP_BYTES:
                print(
                    f"[跳过] 压缩包超过 {MAX_SINGLE_ZIP_BYTES // (1024 * 1024)} MB 上限：{fp}",
                    file=sys.stderr,
                )
                continue
            _flush_loose()
            batches.append((fp.name, raw, [(fp, digest)]))
            continue

        if loose_buf and (
            loose_bytes + len(raw) > MAX_BATCH_RAW_BYTES or len(loose_buf) >= MAX_BATCH_FILES
        ):
            _flush_loose()
        loose_buf.append((fp, arc, digest, raw))
        loose_bytes += len(raw)

    _flush_loose()
    return batches


class KnowledgeAdminClient:
    """使用标准库 CookieJar 对接晴川观象管理端会话登录与知识库导入接口。"""

    def __init__(self, base_url: str, *, timeout: float = 180.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _request_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/json",
            "User-Agent": "QingchuanKnowledgeSync/1.0",
        }
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            detail = ""
            try:
                parsed = json.loads(err_body)
                detail = str(parsed.get("detail") or parsed.get("reason") or "")
            except Exception:
                detail = err_body[:200]
            raise RuntimeError(f"HTTP {exc.code} ({path}): {detail or exc.reason}") from exc

    def login(self, email: str, password: str) -> dict[str, Any]:
        res = self._request_json("POST", "/api/auth/login", {"email": email, "password": password})
        if not res.get("is_admin"):
            raise RuntimeError(f"账号 {email} 不是管理员，无法写入内部知识库")
        return res

    def logout(self) -> None:
        try:
            self._request_json("POST", "/api/auth/logout")
        except Exception:
            pass

    def import_batch(
        self,
        filename: str,
        raw_bytes: bytes,
        *,
        source_id: str = "auto",
        bypass_filter: bool = False,
        use_llm: bool | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source_id": source_id,
            "bypass_filter": bool(bypass_filter),
            "files": [
                {
                    "filename": filename,
                    "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
                }
            ],
        }
        if use_llm is not None:
            payload["use_llm"] = bool(use_llm)
        return self._request_json("POST", "/api/admin/knowledge/import/files", payload)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="将本地公众号导出目录（ZIP/MD/HTML/JSON/CSV/PDF）增量同步至晴川观象管理端行业知识库。",
    )
    ap.add_argument("paths", nargs="+", help="待上传的本地文件或导出目录（支持多个路径）")
    ap.add_argument(
        "--base-url",
        default=os.getenv("METEO_BASE_URL", DEFAULT_BASE_URL),
        help=f"站点地址（默认：{DEFAULT_BASE_URL}）",
    )
    ap.add_argument(
        "--email",
        default=os.getenv("METEO_ADMIN_EMAIL", ""),
        help="管理员登录邮箱（也可通过环境变量 METEO_ADMIN_EMAIL 传入）",
    )
    ap.add_argument(
        "--source",
        default="auto",
        help="归属信息源 ID（默认 auto：按目录名或文章作者自动匹配公众号，如 terraqt / lambda）",
    )
    ap.add_argument(
        "--bypass-filter",
        action="store_true",
        help="跳过两级相关性过滤直接收录（默认开启过滤以拦截公司宣传/软文）",
    )
    ap.add_argument(
        "--no-llm",
        action="store_true",
        help="仅使用规则过滤，不调用大模型（适合大批量历史归档提速）",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="忽略本地已同步缓存，强制重新上传（服务端仍会按 URL/标题自动去重）",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="仅扫描统计待上传文件与分批情况，不发起网络请求",
    )
    ap.add_argument(
        "--state-file",
        default=str(DEFAULT_STATE_FILE),
        help=f"本地增量状态缓存路径（默认：{DEFAULT_STATE_FILE}）",
    )
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    discovered = discover_files(args.paths)
    if not discovered:
        print("未在指定路径中发现可导入的文章文件（支持 .zip/.md/.html/.json/.csv/.pdf）。")
        return 0

    state_path = Path(args.state_file).expanduser()
    state = load_state(state_path)
    synced_map: dict[str, str] = state.setdefault("synced", {})

    pending: list[tuple[Path, str, str]] = []
    skipped_local = 0
    for fp, arc in discovered:
        digest = file_sha256(fp)
        if not args.force and digest in synced_map:
            skipped_local += 1
            continue
        pending.append((fp, arc, digest))

    print(f"扫描到 {len(discovered)} 个文件：本地已同步跳过 {skipped_local} 个，本次待上传 {len(pending)} 个。")
    if not pending:
        print("无新增文件需要同步。")
        return 0

    batches = build_upload_batches(pending)
    print(f"已规划 {len(batches)} 个上传批次。")
    if args.dry_run:
        for idx, (fname, raw, meta) in enumerate(batches, start=1):
            print(f"  [试运行] 批次 {idx}: {fname} ({len(meta)} 个文件, {len(raw) / 1024:.1f} KB)")
        return 0

    email = (args.email or "").strip() or input("管理员邮箱: ").strip()
    if not email:
        print("错误：未提供管理员邮箱。", file=sys.stderr)
        return 2
    password = os.getenv("METEO_ADMIN_PASSWORD") or getpass.getpass("管理员密码: ")
    if not password:
        print("错误：未提供管理员密码。", file=sys.stderr)
        return 2

    client = KnowledgeAdminClient(args.base_url)
    try:
        client.login(email, password)
        print(f"已登录管理端：{args.base_url} ({email})")

        tot_scanned = 0
        tot_kept = 0
        tot_filtered = 0
        tot_dups = 0
        tot_llm = 0
        all_warnings: list[str] = []

        for idx, (fname, raw, meta) in enumerate(batches, start=1):
            print(f"[{idx}/{len(batches)}] 上传 {fname} ({len(meta)} 文件, {len(raw) / 1024:.1f} KB)...")
            res = client.import_batch(
                fname,
                raw,
                source_id=args.source,
                bypass_filter=args.bypass_filter,
                use_llm=False if args.no_llm else None,
            )
            sc = int(res.get("scanned") or 0)
            kp = int(res.get("kept") or 0)
            fl = int(res.get("filtered") or 0)
            dp = int(res.get("duplicates") or 0)
            lc = int(res.get("llm_calls") or 0)
            warns = list(res.get("warnings") or [])
            tot_scanned += sc
            tot_kept += kp
            tot_filtered += fl
            tot_dups += dp
            tot_llm += lc
            all_warnings.extend(warns)
            print(f"    -> 解析 {sc} 篇：收录 {kp} 篇，过滤噪音 {fl} 篇，去重 {dp} 篇（AI 评审 {lc} 次）")
            for fp, digest in meta:
                synced_map[digest] = str(fp)
            save_state(state_path, state)

        print(
            f"\n同步完成：共解析 {tot_scanned} 篇 | 收录 {tot_kept} 篇 | "
            f"过滤 {tot_filtered} 篇 | 去重 {tot_dups} 篇 | AI 调用 {tot_llm} 次"
        )
        if all_warnings:
            print(f"提示/告警 ({len(all_warnings)} 条):")
            for w in all_warnings[:10]:
                print(f"  - {w}")
        return 0
    except Exception as exc:
        print(f"同步失败：{exc}", file=sys.stderr)
        return 1
    finally:
        client.logout()


if __name__ == "__main__":
    raise SystemExit(main())
