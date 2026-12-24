"""Agent-Native CLI (qc-meteo)、一键安装脚本与 SKILL.md 动态生成器。"""
from __future__ import annotations

QC_METEO_SCRIPT = r'''#!/usr/bin/env python3
"""qc-meteo — 晴川观象 Agent-Native 气象 CLI（零第三方依赖，支持 JSON/CSV/Table 输出）。"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date as _date, timedelta as _timedelta
from pathlib import Path

DEFAULT_BASE_URL = "__BASE_URL__"
CLI_VERSION = "1.3.0"
CONFIG_DIR = Path.home() / ".config" / "qc-meteo"
CONFIG_FILE = CONFIG_DIR / "config.json"


def _load_cfg() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}


def _save_cfg(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass


def _resolve_auth(args) -> tuple[str, str]:
    cfg = _load_cfg()
    base = (getattr(args, "base_url", None) or os.getenv("QINGCHUAN_BASE_URL") or cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    token = getattr(args, "token", None) or os.getenv("QINGCHUAN_API_KEY") or cfg.get("token") or ""
    return base, token


def _emit(ok: bool, data=None, error: str | None = None, fmt: str = "json", exit_code: int = 0) -> None:
    if fmt == "json":
        payload = {"ok": ok, "data": data} if ok else {"ok": False, "error": error}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if not ok:
            print(f"ERROR: {error}", file=sys.stderr)
        elif isinstance(data, str):
            print(data)
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2))
    if exit_code:
        sys.exit(exit_code)


def _http_get(url: str, token: str, *, timeout: int = 30) -> dict:
    headers = {"Accept": "application/json", "User-Agent": f"qc-meteo/{CLI_VERSION}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw).get("detail") or raw
        except ValueError:
            detail = raw
        raise RuntimeError(f"HTTP {err.code}: {detail}") from None
    except (TimeoutError, socket.timeout):
        raise RuntimeError(f"请求超时（>{timeout}s），请稍后重试或缩小查询日期跨度") from None
    except urllib.error.URLError as err:
        if isinstance(err.reason, (TimeoutError, socket.timeout)):
            raise RuntimeError(f"请求超时（>{timeout}s），请稍后重试或缩小查询日期跨度") from None
        raise RuntimeError(f"网络错误：{err.reason}") from None


def _write_text_file(path_str: str, content: str) -> Path:
    out_path = Path(path_str)
    if out_path.parent and not out_path.parent.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    return out_path


def _hourly_to_csv(payload: dict) -> str:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    keys = ["time"] + [k for k in hourly.keys() if k != "time"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(keys)
    for idx in range(len(times)):
        writer.writerow([hourly[k][idx] if idx < len(hourly[k]) else "" for k in keys])
    return buf.getvalue()


def _hourly_to_table(payload: dict, limit: int = 24) -> str:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    keys = ["time"] + [k for k in hourly.keys() if k != "time"][:6]
    rows = [keys]
    for idx in range(min(len(times), limit)):
        rows.append([str(hourly[k][idx] if idx < len(hourly[k]) else "") for k in keys])
    widths = [max(len(r[i]) for r in rows) for i in range(len(keys))]
    lines = ["  ".join(r[i].ljust(widths[i]) for i in range(len(keys))) for r in rows]
    if len(times) > limit:
        lines.append(f"... 共 {len(times)} 小时，可使用 --format csv --output out.csv 导出完整数据")
    return "\n".join(lines)


def _spot_price_to_csv(payload: dict) -> tuple[str, int]:
    date_str = payload.get("date") or ""
    unit = payload.get("unit") or "元/MWh"
    provinces = payload.get("provinces") or []
    has_slots = any(bool(p.get("slots")) for p in provinces)

    buf = io.StringIO()
    writer = csv.writer(buf)
    row_count = 0

    if has_slots:
        writer.writerow(["date", "area_code", "province", "slot_start", "slot_end", "time", "day_ahead", "real_time", "unit"])
        for p in provinces:
            area_code = p.get("area_code") or ""
            name = p.get("name") or ""
            for slot in (p.get("slots") or []):
                writer.writerow([
                    date_str,
                    area_code,
                    name,
                    slot.get("start", ""),
                    slot.get("end", ""),
                    slot.get("label", ""),
                    "" if slot.get("day_ahead") is None else slot.get("day_ahead"),
                    "" if slot.get("real_time") is None else slot.get("real_time"),
                    unit,
                ])
                row_count += 1
    else:
        writer.writerow([
            "date",
            "area_code",
            "province",
            "day_ahead_avg",
            "real_time_avg",
            "day_ahead_min",
            "day_ahead_max",
            "day_ahead_spread",
            "day_ahead_peak_time",
            "day_ahead_valley_time",
            "real_time_min",
            "real_time_max",
            "real_time_spread",
            "rt_minus_da_avg",
            "solar_mechanism_price",
            "wind_mechanism_price",
            "unit",
        ])
        for p in provinces:
            s = p.get("summary") or {}
            writer.writerow([
                date_str,
                p.get("area_code") or "",
                p.get("name") or "",
                "" if s.get("day_ahead_avg") is None else s.get("day_ahead_avg"),
                "" if s.get("real_time_avg") is None else s.get("real_time_avg"),
                "" if s.get("day_ahead_min") is None else s.get("day_ahead_min"),
                "" if s.get("day_ahead_max") is None else s.get("day_ahead_max"),
                "" if s.get("day_ahead_spread") is None else s.get("day_ahead_spread"),
                s.get("day_ahead_peak_time") or "",
                s.get("day_ahead_valley_time") or "",
                "" if s.get("real_time_min") is None else s.get("real_time_min"),
                "" if s.get("real_time_max") is None else s.get("real_time_max"),
                "" if s.get("real_time_spread") is None else s.get("real_time_spread"),
                "" if s.get("rt_minus_da_avg") is None else s.get("rt_minus_da_avg"),
                "" if p.get("solar_mechanism_price") is None else p.get("solar_mechanism_price"),
                "" if p.get("wind_mechanism_price") is None else p.get("wind_mechanism_price"),
                unit,
            ])
            row_count += 1

    return buf.getvalue(), row_count


def _power_forecast_to_csv(payload: dict) -> tuple[str, int]:
    buf = io.StringIO()
    writer = csv.writer(buf)
    row_count = 0

    if payload.get("mode") == "regional_outlook":
        writer.writerow(["region", "time", "p10_kw", "p50_kw", "p90_kw", "ramp_kw", "confidence"])
        regions = payload.get("regions") or []
        totals_series = (payload.get("totals") or {}).get("series") or []
        if len(regions) != 1 and totals_series:
            for item in totals_series:
                writer.writerow([
                    "全国",
                    item.get("time", ""),
                    "" if item.get("p10_kw") is None else item.get("p10_kw"),
                    "" if item.get("p50_kw") is None else item.get("p50_kw"),
                    "" if item.get("p90_kw") is None else item.get("p90_kw"),
                    "" if item.get("ramp_kw") is None else item.get("ramp_kw"),
                    "" if item.get("confidence") is None else item.get("confidence"),
                ])
                row_count += 1
        for reg in regions:
            reg_name = reg.get("region") or ""
            for item in (reg.get("series") or []):
                writer.writerow([
                    reg_name,
                    item.get("time", ""),
                    "" if item.get("p10_kw") is None else item.get("p10_kw"),
                    "" if item.get("p50_kw") is None else item.get("p50_kw"),
                    "" if item.get("p90_kw") is None else item.get("p90_kw"),
                    "" if item.get("ramp_kw") is None else item.get("ramp_kw"),
                    "" if item.get("confidence") is None else item.get("confidence"),
                ])
                row_count += 1
        return buf.getvalue(), row_count

    st = payload.get("station") or {}
    st_id = st.get("id") or ""
    st_name = st.get("name") or ""
    preferred_fields = [
        "time",
        "power_kw",
        "wind_speed",
        "wind_direction",
        "radiation",
        "temperature",
        "humidity",
        "cloud_cover",
        "precipitation",
    ]

    model_entries: list[tuple[str, list[dict]]] = []
    if isinstance(payload.get("forecasts"), dict):
        for model_key, sub in payload["forecasts"].items():
            if isinstance(sub, dict) and isinstance(sub.get("hourly"), list):
                model_entries.append((str(sub.get("model") or model_key), sub["hourly"]))
    elif isinstance(payload.get("hourly"), list):
        model_entries.append((str(payload.get("model") or ""), payload["hourly"]))

    extra_fields: list[str] = []
    for _, hourly_rows in model_entries:
        for row in hourly_rows:
            if isinstance(row, dict):
                for k in row.keys():
                    if k not in preferred_fields and k not in extra_fields:
                        extra_fields.append(k)
    data_fields = preferred_fields + extra_fields
    writer.writerow(["station_id", "station_name", "model"] + data_fields)

    for model_id, hourly_rows in model_entries:
        for row in hourly_rows:
            if not isinstance(row, dict):
                continue
            writer.writerow(
                [st_id, st_name, model_id]
                + ["" if row.get(k) is None else row.get(k) for k in data_fields]
            )
            row_count += 1

    return buf.getvalue(), row_count


def _parse_coord_list(raw: str, label: str) -> list[str]:
    parts = [p.strip() for p in str(raw).split(",") if p.strip()]
    if not parts:
        raise ValueError(f"{label} 不能为空")
    for p in parts:
        try:
            float(p)
        except ValueError:
            raise ValueError(f"{label} 包含无效数值: {p}") from None
    return parts


def cmd_auth_login(args) -> None:
    cfg = _load_cfg()
    cfg["token"] = args.token.strip()
    if args.base_url:
        cfg["base_url"] = args.base_url.rstrip("/")
    elif "base_url" not in cfg:
        cfg["base_url"] = DEFAULT_BASE_URL
    _save_cfg(cfg)
    masked = cfg["token"][:12] + "••••" + cfg["token"][-4:] if len(cfg["token"]) > 16 else "****"
    _emit(True, {"saved": str(CONFIG_FILE), "base_url": cfg["base_url"], "token": masked}, fmt=args.format)


def cmd_auth_status(args) -> None:
    base, token = _resolve_auth(args)
    masked = token[:12] + "••••" + token[-4:] if len(token) > 16 else ("(未配置)" if not token else "****")
    _emit(True, {"configured": bool(token), "base_url": base, "token": masked, "config_file": str(CONFIG_FILE)}, fmt=args.format)


def cmd_auth_logout(args) -> None:
    if CONFIG_FILE.exists():
        CONFIG_FILE.unlink()
    _emit(True, {"logged_out": True}, fmt=args.format)


def cmd_models(args) -> None:
    base, token = _resolve_auth(args)
    data = _http_get(f"{base}/api/v1/meteo/models", token)
    _emit(True, data, fmt=args.format)


def cmd_schema(args) -> None:
    schema = {
        "cli": "qc-meteo",
        "version": CLI_VERSION,
        "commands": {
            "auth login": "qc-meteo auth login --token qc_live_xxx [--base-url URL]",
            "auth status": "qc-meteo auth status --format json",
            "models": "qc-meteo models --format json",
            "cities": "qc-meteo cities [朝阳 | --q 朝阳] [--limit 10] [--format json|text]",
            "weather": "qc-meteo weather (--city 北京 | --adcode 110000 | --lat 39.9 --lon 116.4) [--days 7] [--hours 0-72] [--format json|text]",
            "warnings": "qc-meteo warnings [--city 南京 | --adcode 320100 | --province 江苏] [--level 红|橙|黄|蓝] [--type 暴雪|大风] [--detail] [--limit 30] [--format json|text]",
            "forecast": "qc-meteo forecast (--city 南通 | --lat 31.98 --lon 121.09) [--model ecmwf_ifs025] [--preset basic|wind_power|solar_power|extreme] [--hourly temperature_2m,wind_speed_100m] [--days 7] [--past-days 0] [--format json|csv|table] [--output file.csv]",
            "archive": "qc-meteo archive (--city 南通 | --lat 31.98 --lon 121.09) --start 2023-01-01 --end 2025-12-31 [--model era5_seamless] [--hourly shortwave_radiation,temperature_2m] [--format json|csv|table] [--output hist.csv]（超过 1 年自动按年分段合并）",
            "ensemble": "qc-meteo ensemble (--city 南通 | --lat 31.98 --lon 121.09) [--model ecmwf_ifs025] [--hourly temperature_2m,wind_speed_100m] [--days 7] [--format json] [--output ens.json]",
            "elevation": "qc-meteo elevation (--city 南通 | --lat 31.98[,32.05] --lon 121.09[,118.78]) [--format json|text]",
            "compare": "qc-meteo compare (--city 南通 | --lat 31.98 --lon 121.09) --variable wind_speed_100m [--models ifs,aifs,gfs,grapes] [--days 3] [--format json] [--output cmp.json]",
            "spot-price": "qc-meteo spot-price [--date YYYY-MM-DD] [--province 江苏] [--summary-only] [--list-dates] [--format json|text|csv] [--output spot.csv]",
            "stations": "qc-meteo stations [张北 | --q 张北] [--province 河北] [--type wind|solar] [--sort capacity|name] [--limit 20] [--offset 0] [--format json|text]",
            "power-forecast": "qc-meteo power-forecast [--station-id zhangbei-wind --model ifs|aifs|gfs|grapes|all | --region 西北 --hours 24] [--format json|text|csv] [--output power.csv]",
        },
    }
    _emit(True, schema, fmt=args.format)


def _location_params(args) -> dict[str, str]:
    params: dict[str, str] = {}
    if getattr(args, "lat", None) is not None and getattr(args, "lon", None) is not None:
        params["latitude"] = str(args.lat)
        params["longitude"] = str(args.lon)
    elif getattr(args, "adcode", None):
        params["adcode"] = str(args.adcode)
    elif getattr(args, "city", None):
        params["city"] = str(args.city)
    else:
        raise ValueError("请提供 --city（如 --city 北京）、--adcode 或 --lat + --lon")
    return params


def cmd_cities(args) -> None:
    base, token = _resolve_auth(args)
    q = args.q if args.q is not None else (args.query or "")
    url = f"{base}/api/v1/meteo/cities?{urllib.parse.urlencode({'q': q, 'limit': str(args.limit)})}"
    data = _http_get(url, token)
    if args.format == "text":
        cities = data.get("cities") or []
        header = f"匹配城市 {data.get('count', len(cities))} 个"
        if data.get("query"):
            header += f"（关键词：{data.get('query')}）"
        print(header + "：")
        for c in cities:
            name = c.get("display_name") or c.get("name") or ""
            coords = f"{c.get('latitude')}, {c.get('longitude')}"
            pinyin = c.get("pinyin") or ""
            line = f"  {c.get('adcode') or '-'} | {name} | {coords}"
            if pinyin:
                line += f" | {pinyin}"
            print(line)
        return
    _emit(True, data, fmt=args.format)


def cmd_weather(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params = {
        **_location_params(args),
        "days": str(args.days),
        "hours": str(args.hours),
        "model": args.model,
        "timezone": args.timezone,
    }
    url = f"{base}/api/v1/meteo/weather?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.format == "text":
        loc = data.get("location") or {}
        now = data.get("now") or {}
        lines = [
            f"{loc.get('display_name') or loc.get('name')}  当前: {now.get('text')} {now.get('temp')}°C (体感 {now.get('feels_like')}°C)  {now.get('wind_dir')} {now.get('wind_scale')}  湿度 {now.get('humidity')}%",
        ]
        warnings = data.get("warnings") or []
        if warnings:
            lines.append(f"生效预警 ({len(warnings)} 条):")
            for w in warnings:
                lines.append(f"  [{w.get('level')}·{w.get('type')}] {w.get('title')} ({w.get('issue_time')})")
        for d in (data.get("daily") or []):
            lines.append(f"  {d.get('date')}  {d.get('text')}  {d.get('temp_min')}~{d.get('temp_max')}°C  {d.get('wind_dir')} {d.get('wind_scale_max') or d.get('wind_scale')}  降水 {d.get('precipitation')}mm")
        indices = data.get("indices") or []
        idx_parts = [f"{i.get('name')}: {i.get('level')}" for i in indices if isinstance(i, dict) and i.get("name")]
        if idx_parts:
            lines.append("生活指数: " + " | ".join(idx_parts))
        print("\n".join(lines))
        return
    _emit(True, data, fmt=args.format)


def cmd_warnings(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params: dict[str, str] = {"limit": str(args.limit)}
    if args.lat is not None and args.lon is not None:
        params["latitude"] = str(args.lat)
        params["longitude"] = str(args.lon)
    elif args.adcode:
        params["adcode"] = str(args.adcode)
    elif args.city:
        params["city"] = str(args.city)
    if args.province:
        params["province"] = args.province
    if args.level:
        params["level"] = args.level
    if args.type:
        params["type"] = args.type
    if args.detail:
        params["include_detail"] = "true"
    url = f"{base}/api/v1/meteo/warnings?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.format == "text":
        print(f"全国生效预警: {data.get('total_active')} 条 | 匹配: {data.get('matched')} 条 | 来源: {data.get('source')}")
        for w in (data.get("warnings") or []):
            print(f"  [{w.get('level')}·{w.get('type')}] {w.get('title')} ({w.get('issue_time')})")
            desc = w.get("description") or ""
            if desc:
                if args.detail:
                    print(f"    {desc}")
                else:
                    snippet = desc[:140] + ("..." if len(desc) > 140 else "")
                    print(f"    {snippet}")
            guide = w.get("defense_guide") or ""
            if args.detail and guide:
                print("    防御指南:")
                for line in str(guide).splitlines():
                    if line.strip():
                        print(f"      {line.strip()}")
        return
    _emit(True, data, fmt=args.format)


def cmd_forecast(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params = {
        **_location_params(args),
        "forecast_days": str(args.days),
        "timezone": args.timezone,
    }
    if args.past_days:
        params["past_days"] = str(args.past_days)
    if args.model:
        params["models"] = args.model
    if args.preset:
        params["preset"] = args.preset
    if args.hourly:
        params["hourly"] = args.hourly
    url = f"{base}/api/v1/meteo/forecast?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)

    if args.output:
        if args.format == "csv" or Path(args.output).suffix.lower() == ".csv":
            out_path = _write_text_file(args.output, _hourly_to_csv(data))
        else:
            out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
        _emit(True, {"saved": str(out_path.resolve()), "hours": len((data.get("hourly") or {}).get("time") or [])}, fmt="json")
        return

    if args.format == "csv":
        print(_hourly_to_csv(data), end="")
    elif args.format == "table":
        print(_hourly_to_table(data))
    else:
        _emit(True, data, fmt="json")


def _merge_hourly_parts(parts: list[dict]) -> dict:
    if len(parts) == 1:
        return parts[0]
    merged = {k: v for k, v in parts[0].items() if k not in ("hourly", "daily")}
    for sec in ("hourly", "daily"):
        if not any(isinstance(p.get(sec), dict) for p in parts):
            continue
        keys: list[str] = []
        for p in parts:
            if isinstance(p.get(sec), dict):
                for k in p[sec].keys():
                    if k not in keys:
                        keys.append(k)
        merged_sec: dict[str, list] = {k: [] for k in keys}
        for p in parts:
            sec_dict = p.get(sec) if isinstance(p.get(sec), dict) else {}
            n_rows = len(sec_dict.get("time") or [])
            for k in keys:
                vals = sec_dict.get(k)
                if isinstance(vals, list):
                    if len(vals) < n_rows:
                        merged_sec[k].extend(vals + [None] * (n_rows - len(vals)))
                    else:
                        merged_sec[k].extend(vals)
                else:
                    merged_sec[k].extend([None] * n_rows)
        merged[sec] = merged_sec
    return merged


def cmd_archive(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    s_d = _date.fromisoformat(args.start)
    e_d = _date.fromisoformat(args.end)
    if e_d < s_d:
        raise ValueError("结束日期 --end 不能早于 --start")
    windows: list[tuple[str, str]] = []
    cur = s_d
    while cur <= e_d:
        nxt = min(e_d, cur + _timedelta(days=364))
        windows.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + _timedelta(days=1)

    parts: list[dict] = []
    for ws, we in windows:
        params = {
            **_location_params(args),
            "start_date": ws,
            "end_date": we,
            "timezone": args.timezone,
        }
        if args.model:
            params["models"] = args.model
        if args.hourly:
            params["hourly"] = args.hourly
        if args.temporal_resolution:
            params["temporal_resolution"] = args.temporal_resolution
        url = f"{base}/api/v1/meteo/archive?{urllib.parse.urlencode(params)}"
        parts.append(_http_get(url, token, timeout=70))
    data = _merge_hourly_parts(parts)
    if args.output:
        if args.format == "csv" or Path(args.output).suffix.lower() == ".csv":
            out_path = _write_text_file(args.output, _hourly_to_csv(data))
        else:
            out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
        _emit(True, {"saved": str(out_path.resolve()), "hours": len((data.get("hourly") or {}).get("time") or []), "chunks": len(parts)}, fmt="json")
        return
    if args.format == "csv":
        print(_hourly_to_csv(data), end="")
    elif args.format == "table":
        print(_hourly_to_table(data))
    else:
        _emit(True, data, fmt="json")


def cmd_ensemble(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params = {
        **_location_params(args),
        "models": args.model,
        "forecast_days": str(args.days),
        "timezone": args.timezone,
    }
    if args.hourly:
        params["hourly"] = args.hourly
    url = f"{base}/api/v1/meteo/ensemble?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.output:
        out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
        _emit(True, {"saved": str(out_path.resolve())}, fmt="json")
        return
    _emit(True, data, fmt=args.format)


def cmd_elevation(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params: dict[str, str] = {}
    if args.lat is not None or args.lon is not None:
        if args.lat is None or args.lon is None:
            raise ValueError("使用经纬度查询时必须同时提供 --lat 和 --lon")
        lats = _parse_coord_list(args.lat, "--lat")
        lons = _parse_coord_list(args.lon, "--lon")
        if len(lats) != len(lons):
            raise ValueError(f"--lat ({len(lats)} 个) 与 --lon ({len(lons)} 个) 坐标数量不一致")
        params["latitude"] = ",".join(lats)
        params["longitude"] = ",".join(lons)
    else:
        params = _location_params(args)
    url = f"{base}/api/v1/meteo/elevation?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.format == "text":
        elev = data.get("elevation")
        if isinstance(elev, list):
            for idx, val in enumerate(elev, 1):
                print(f"点 {idx}: {val} m")
            return
        if elev is not None:
            loc = data.get("location") or {}
            prefix = loc.get("display_name") or loc.get("name") or f"{data.get('latitude')}, {data.get('longitude')}"
            print(f"{prefix}: 海拔 {elev} m")
            return
    _emit(True, data, fmt=args.format)


def cmd_compare(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params = {
        **_location_params(args),
        "variable": args.variable,
        "forecast_days": str(args.days),
        "timezone": args.timezone,
    }
    if args.models:
        params["models"] = args.models
    url = f"{base}/api/v1/meteo/compare?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.output:
        out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
        _emit(True, {"saved": str(out_path.resolve()), "models": data.get("models")}, fmt="json")
        return
    _emit(True, data, fmt=args.format)


def cmd_spot_price(args) -> None:
    base, token = _resolve_auth(args)
    if args.list_dates:
        url = f"{base}/api/v1/meteo/spot-price/dates"
        data = _http_get(url, token)
        if args.output:
            out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
            _emit(True, {"saved": str(out_path.resolve()), "total_dates": data.get("total_dates")}, fmt="json")
            return
        if args.format == "text":
            dates = data.get("dates") or []
            provs = data.get("provinces") or []
            print(f"已留存现货电价交易日: 共 {data.get('total_dates', len(dates))} 天（最新: {data.get('latest_date')}） | 覆盖 {len(provs)} 省/区")
            for item in dates[:10]:
                flags = []
                if item.get("has_curve"):
                    flags.append("96点曲线")
                if item.get("has_average"):
                    flags.append("日均价")
                print(f"  {item.get('date')}  ({', '.join(flags) or '-'})")
            if provs:
                print("覆盖省份: " + "、".join(p.get("name", "") for p in provs if p.get("name")))
            return
        _emit(True, data, fmt=args.format)
        return

    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params: dict[str, str] = {"include_slots": "false" if args.summary_only else "true"}
    if args.date:
        params["date"] = args.date
    if args.province:
        params["province"] = args.province
    url = f"{base}/api/v1/meteo/spot-price?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)

    if args.output:
        if args.format == "csv" or Path(args.output).suffix.lower() == ".csv":
            csv_text, rows = _spot_price_to_csv(data)
            out_path = _write_text_file(args.output, csv_text)
            _emit(True, {"saved": str(out_path.resolve()), "date": data.get("date"), "rows": rows, "provinces": len(data.get("provinces") or [])}, fmt="json")
        else:
            out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
            _emit(True, {"saved": str(out_path.resolve()), "date": data.get("date"), "provinces": len(data.get("provinces") or [])}, fmt="json")
        return

    if args.format == "csv":
        csv_text, _ = _spot_price_to_csv(data)
        print(csv_text, end="")
        return
    if args.format == "text":
        print(f"电力现货出清电价 · {data.get('date')}（单位：{data.get('unit', '元/MWh')}）")
        for p in (data.get("provinces") or []):
            s = p.get("summary") or {}
            print(f"  {p.get('name')} ({p.get('area_code')}): 日前均价 {s.get('day_ahead_avg')} | 实时均价 {s.get('real_time_avg')} | 日前峰谷 {s.get('day_ahead_min')}~{s.get('day_ahead_max')} (价差 {s.get('day_ahead_spread')})")
        return
    _emit(True, data, fmt=args.format)


def cmd_stations(args) -> None:
    base, token = _resolve_auth(args)
    q = args.q if args.q is not None else (args.query or "")
    params: dict[str, str] = {"limit": str(args.limit)}
    if q:
        params["q"] = q
    if args.province:
        params["province"] = args.province
    if args.type:
        params["type"] = args.type
    if args.sort:
        params["sort"] = args.sort
    if args.offset:
        params["offset"] = str(args.offset)
    url = f"{base}/api/v1/meteo/stations?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token)
    if args.format == "text":
        print(f"匹配场站 {data.get('total')} 个（展示 {len(data.get('stations') or [])} 个）：")
        for s in (data.get("stations") or []):
            print(f"  {s.get('id')} | {s.get('name')} | {s.get('province')} | {s.get('type')} | {round((s.get('capacity_kw') or 0)/1000, 1)} MW")
        return
    _emit(True, data, fmt=args.format)


def cmd_power_forecast(args) -> None:
    base, token = _resolve_auth(args)
    if not token:
        _emit(False, error="未配置 API Token，请先执行: qc-meteo auth login --token <YOUR_TOKEN>", fmt=args.format, exit_code=2)
    params: dict[str, str] = {"model": args.model, "hours": str(args.hours)}
    if args.station_id:
        params["station_id"] = args.station_id
    if args.region:
        params["region"] = args.region
    url = f"{base}/api/v1/meteo/power-forecast?{urllib.parse.urlencode(params)}"
    data = _http_get(url, token, timeout=45)

    if args.output:
        if args.format == "csv" or Path(args.output).suffix.lower() == ".csv":
            csv_text, rows = _power_forecast_to_csv(data)
            out_path = _write_text_file(args.output, csv_text)
            _emit(True, {"saved": str(out_path.resolve()), "mode": data.get("mode"), "rows": rows}, fmt="json")
        else:
            out_path = _write_text_file(args.output, json.dumps(data, ensure_ascii=False, indent=2))
            _emit(True, {"saved": str(out_path.resolve()), "mode": data.get("mode")}, fmt="json")
        return

    if args.format == "csv":
        csv_text, _ = _power_forecast_to_csv(data)
        print(csv_text, end="")
        return
    if args.format == "text":
        if data.get("mode") == "regional_outlook":
            tot = data.get("totals") or {}
            print(f"全国新能源态势（{data.get('station_count')} 站）: 总装机 {tot.get('capacity_mw')} MW | 当前出力 {tot.get('current_mw')} MW | 峰值 {tot.get('peak_mw')} MW | 一致性 {tot.get('confidence')}%")
            for reg in (data.get("regions") or []):
                series = reg.get("series") or []
                cur_mw = round((series[0].get("p50_kw") or 0) / 1000, 1) if series else "-"
                peak_mw = round(max((s.get("p50_kw") or 0) for s in series) / 1000, 1) if series else "-"
                print(f"  [{reg.get('region')}] {reg.get('station_count')} 站 | 装机 {reg.get('capacity_mw')} MW | 当前 P50 {cur_mw} MW | 区间峰值 {peak_mw} MW")
            for a in (data.get("alerts") or [])[:6]:
                print(f"  [爬坡预警] {a.get('message')} ({a.get('time')})")
        elif isinstance(data.get("forecasts"), dict):
            st = data.get("station") or {}
            print(f"单站多模型功率预测: {st.get('name')} ({st.get('province')} · {st.get('type')})")
            for model_key, sub in data["forecasts"].items():
                model_label = (sub.get("model_name") or model_key) if isinstance(sub, dict) else model_key
                print(f"  [{model_label}]")
                for d in ((sub.get("days") if isinstance(sub, dict) else None) or [])[-7:]:
                    print(f"    {d.get('date')} 峰值 {d.get('power_peak_kw')} kW | 日发电量 {d.get('energy_kwh')} kWh")
            errors = data.get("errors") or {}
            if isinstance(errors, dict):
                for m_key, err_msg in errors.items():
                    print(f"  [{m_key}] 获取失败: {err_msg}")
        else:
            st = data.get("station") or {}
            print(f"单站功率预测: {st.get('name')} ({st.get('province')} · {st.get('type')})")
            for d in (data.get("days") or [])[-7:]:
                print(f"  {d.get('date')} 峰值 {d.get('power_peak_kw')} kW | 日发电量 {d.get('energy_kwh')} kWh")
        return
    _emit(True, data, fmt=args.format)


def main() -> None:
    parser = argparse.ArgumentParser(prog="qc-meteo", description="晴川观象气象数据 Agent-Native CLI")
    parser.add_argument("-V", "--version", action="version", version=f"qc-meteo {CLI_VERSION}")
    parser.add_argument("--base-url", help="覆盖服务端地址")
    parser.add_argument("--token", help="覆盖 API Token")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_auth = sub.add_parser("auth", help="认证管理")
    sub_auth = p_auth.add_subparsers(dest="auth_cmd", required=True)
    p_login = sub_auth.add_parser("login", help="保存 API Token 到本地配置")
    p_login.add_argument("--token", required=True, help="晴川观象 API Token (qc_live_...)")
    p_login.add_argument("--base-url", help="自定义服务地址")
    p_login.add_argument("--format", choices=["json", "text"], default="json")
    p_login.set_defaults(func=cmd_auth_login)

    p_status = sub_auth.add_parser("status", help="查看当前认证状态")
    p_status.add_argument("--format", choices=["json", "text"], default="json")
    p_status.set_defaults(func=cmd_auth_status)

    p_logout = sub_auth.add_parser("logout", help="清除本地 Token")
    p_logout.add_argument("--format", choices=["json", "text"], default="json")
    p_logout.set_defaults(func=cmd_auth_logout)

    p_models = sub.add_parser("models", help="查看可用气象模型与要素目录")
    p_models.add_argument("--format", choices=["json", "text"], default="json")
    p_models.set_defaults(func=cmd_models)

    p_schema = sub.add_parser("schema", help="输出 CLI 命令结构供 AI Agent 自发现")
    p_schema.add_argument("--format", choices=["json", "text"], default="json")
    p_schema.set_defaults(func=cmd_schema)

    p_cities = sub.add_parser("cities", help="模糊搜索全国 3,577 省市区县（GeoAPI）")
    p_cities.add_argument("query", nargs="?", default=None, help="城市名、省市组合、拼音或 adcode（位置参数，可替代 --q）")
    p_cities.add_argument("--q", default=None, help="城市名、省市组合、拼音或 adcode；留空返回热门城市")
    p_cities.add_argument("--limit", type=int, default=10)
    p_cities.add_argument("--format", choices=["json", "text"], default="json")
    p_cities.set_defaults(func=cmd_cities)

    p_weather = sub.add_parser("weather", help="商业级城市天气（实况+7~14天+逐时+生活指数）")
    p_weather.add_argument("--city", help="城市/区县名，支持模糊匹配，如 北京、江苏南通")
    p_weather.add_argument("--adcode", help="6 位国标行政区划码，如 110000")
    p_weather.add_argument("--lat", type=float, help="纬度 (-90~90)")
    p_weather.add_argument("--lon", type=float, help="经度 (-180~180)")
    p_weather.add_argument("--days", type=int, default=7, help="未来天数 (1-14)")
    p_weather.add_argument("--hours", type=int, default=24, help="未来小时数 (0-72，0 表示仅返回逐日与实况)")
    p_weather.add_argument("--model", default="ecmwf_ifs025")
    p_weather.add_argument("--timezone", default="Asia/Shanghai")
    p_weather.add_argument("--format", choices=["json", "text"], default="json")
    p_weather.set_defaults(func=cmd_weather)

    p_warn = sub.add_parser("warnings", help="查询全国实时气象灾害预警（红/橙/黄/蓝）")
    p_warn.add_argument("--city", help="按城市/区县名筛选，如 南京、句容")
    p_warn.add_argument("--adcode", help="按 6 位国标行政区划码筛选")
    p_warn.add_argument("--lat", type=float)
    p_warn.add_argument("--lon", type=float)
    p_warn.add_argument("--province", help="按省份筛选，如 江苏、陕西")
    p_warn.add_argument("--level", help="按等级筛选：红/橙/黄/蓝 或 red/orange/yellow/blue")
    p_warn.add_argument("--type", help="按灾种筛选，如 暴雪、大风、道路结冰、寒潮")
    p_warn.add_argument("--detail", "--include-detail", dest="detail", action="store_true", help="附带完整预警正文与防御指南")
    p_warn.add_argument("--limit", type=int, default=30)
    p_warn.add_argument("--format", choices=["json", "text"], default="json")
    p_warn.set_defaults(func=cmd_warnings)

    p_fc = sub.add_parser("forecast", help="拉取指定城市或坐标逐时气象预报")
    p_fc.add_argument("--city", help="城市/区县名，如 江苏南通")
    p_fc.add_argument("--adcode", help="6 位国标行政区划码")
    p_fc.add_argument("--lat", type=float, help="纬度 (-90~90)")
    p_fc.add_argument("--lon", type=float, help="经度 (-180~180)")
    p_fc.add_argument("--model", default="ecmwf_ifs025", help="模型 ID 或别名，支持逗号多选，如 ifs,gfs")
    p_fc.add_argument("--preset", choices=["basic", "wind_power", "solar_power", "extreme"], help="场景预设要素包")
    p_fc.add_argument("--hourly", help="自定义逐时要素，逗号分隔")
    p_fc.add_argument("--days", type=int, default=3, help="预报天数 (1-16)")
    p_fc.add_argument("--past-days", type=int, default=0, help="回溯历史天数 (0-92)")
    p_fc.add_argument("--timezone", default="Asia/Shanghai", help="时区")
    p_fc.add_argument("--format", choices=["json", "csv", "table"], default="json")
    p_fc.add_argument("--output", "-o", help="导出到本地文件路径（支持 .csv / .json）")
    p_fc.set_defaults(func=cmd_forecast)

    p_arc = sub.add_parser("archive", help="拉取历史气象再分析数据")
    p_arc.add_argument("--city", help="城市/区县名")
    p_arc.add_argument("--adcode", help="6 位国标行政区划码")
    p_arc.add_argument("--lat", type=float)
    p_arc.add_argument("--lon", type=float)
    p_arc.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    p_arc.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_arc.add_argument("--model", help="历史模型，如 era5_seamless")
    p_arc.add_argument("--hourly", help="逐时要素，逗号分隔")
    p_arc.add_argument("--temporal-resolution", choices=["hourly", "native", "hourly_3", "hourly_6"])
    p_arc.add_argument("--timezone", default="Asia/Shanghai")
    p_arc.add_argument("--format", choices=["json", "csv", "table"], default="json")
    p_arc.add_argument("--output", "-o", help="导出到本地文件路径")
    p_arc.set_defaults(func=cmd_archive)

    p_ens = sub.add_parser("ensemble", help="拉取多成员集合预报（评估预报不确定性）")
    p_ens.add_argument("--city", help="城市/区县名")
    p_ens.add_argument("--adcode", help="6 位国标行政区划码")
    p_ens.add_argument("--lat", type=float)
    p_ens.add_argument("--lon", type=float)
    p_ens.add_argument("--model", default="ecmwf_ifs025", help="集合预报模型")
    p_ens.add_argument("--hourly", default="temperature_2m,wind_speed_100m,shortwave_radiation")
    p_ens.add_argument("--days", type=int, default=7)
    p_ens.add_argument("--timezone", default="Asia/Shanghai")
    p_ens.add_argument("--format", choices=["json", "text"], default="json")
    p_ens.add_argument("--output", "-o", help="保存 JSON 文件路径")
    p_ens.set_defaults(func=cmd_ensemble)

    p_elv = sub.add_parser("elevation", help="查询城市或坐标海拔高程（米，支持逗号分隔批量最多 100 点）")
    p_elv.add_argument("--city", help="城市/区县名")
    p_elv.add_argument("--adcode", help="6 位国标行政区划码")
    p_elv.add_argument("--lat", type=str, help="纬度，支持逗号分隔批量坐标，如 31.98,32.05")
    p_elv.add_argument("--lon", type=str, help="经度，支持逗号分隔批量坐标，如 121.09,118.78")
    p_elv.add_argument("--format", choices=["json", "text"], default="json")
    p_elv.set_defaults(func=cmd_elevation)

    p_cmp = sub.add_parser("compare", help="横向对比多个数值天气预报模型")
    p_cmp.add_argument("--city", help="城市/区县名")
    p_cmp.add_argument("--adcode", help="6 位国标行政区划码")
    p_cmp.add_argument("--lat", type=float)
    p_cmp.add_argument("--lon", type=float)
    p_cmp.add_argument("--variable", default="temperature_2m", help="对比的气象要素")
    p_cmp.add_argument("--models", default="ifs,aifs,gfs,grapes", help="模型列表，逗号分隔")
    p_cmp.add_argument("--days", type=int, default=3)
    p_cmp.add_argument("--timezone", default="Asia/Shanghai")
    p_cmp.add_argument("--format", choices=["json", "text"], default="json")
    p_cmp.add_argument("--output", "-o", help="保存 JSON 文件路径")
    p_cmp.set_defaults(func=cmd_compare)

    p_price = sub.add_parser("spot-price", help="查询中国 29 省电力现货日前与实时出清电价（元/MWh）")
    p_price.add_argument("--date", help="交易日期 YYYY-MM-DD，留空返回最新一天")
    p_price.add_argument("--province", help="按省份筛选，如 江苏、山东、JS、SD")
    p_price.add_argument("--summary-only", action="store_true", help="仅输出峰谷与均价摘要，省略分时曲线")
    p_price.add_argument("--list-dates", action="store_true", help="查询已留存的交易日期列表与 29 省目录（免 Token）")
    p_price.add_argument("--format", choices=["json", "text", "csv"], default="json")
    p_price.add_argument("--output", "-o", help="导出到本地文件路径（支持 .csv / .json）")
    p_price.set_defaults(func=cmd_spot_price)

    p_st = sub.add_parser("stations", help="检索全国 17,842 个风电与光伏新能源场站目录")
    p_st.add_argument("query", nargs="?", default=None, help="场站名、城市或省份关键词（位置参数，可替代 --q）")
    p_st.add_argument("--q", default=None, help="场站名、城市或省份关键词")
    p_st.add_argument("--province", help="按省份筛选")
    p_st.add_argument("--type", choices=["wind", "solar"], help="仅风电或光伏")
    p_st.add_argument("--sort", choices=["capacity", "name"], help="排序方式：capacity（装机容量）或 name")
    p_st.add_argument("--limit", type=int, default=20)
    p_st.add_argument("--offset", type=int, default=0)
    p_st.add_argument("--format", choices=["json", "text"], default="json")
    p_st.set_defaults(func=cmd_stations)

    p_pf = sub.add_parser("power-forecast", help="查询单站风光功率预测或全国/区域新能源出力态势与爬坡预警")
    p_pf.add_argument("--station-id", help="场站 ID（留空则查询全国/区域态势）")
    p_pf.add_argument("--model", default="ifs", help="单站模型：ifs / aifs / gfs / grapes / all")
    p_pf.add_argument("--region", help="区域态势筛选：西北/华北/东北/华东/华中/华南/西南")
    p_pf.add_argument("--hours", type=int, default=24, help="区域态势小时数 (6-48)")
    p_pf.add_argument("--format", choices=["json", "text", "csv"], default="json")
    p_pf.add_argument("--output", "-o", help="导出到本地文件路径（支持 .csv / .json）")
    p_pf.set_defaults(func=cmd_power_forecast)

    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as exc:
        _emit(False, error=str(exc), fmt=getattr(args, "format", "json"), exit_code=1)


if __name__ == "__main__":
    main()
'''

SKILL_MD_TEMPLATE = r"""---
name: qingchuan-meteo
description: 通过晴川观象气象开放平台（qc-meteo CLI 或 REST API）查询中国 3,577 城商业级天气与全国实时气象预警、任意经纬度 4 大全球数值天气预报模型（ECMWF IFS/AIFS、NOAA GFS、CMA GRAPES）、51 成员集合预报、ERA5 历史数据、29 省电力现货电价与 17,842 新能源场站风光功率预测。当用户需要查询天气、气象预警、风光新能源气象/功率曲线、电力现货电价、多模型分歧度或导出 CSV 数据时使用此 Skill。
---

# 晴川观象气象数据 Skill

## 认证检查
首次使用前确认本机是否已配置 Token：
```bash
qc-meteo auth status --format json
```
若未安装 CLI，可一键安装：
```bash
curl -fsSL __BASE_URL__/api/v1/cli/install.sh | sh
qc-meteo auth login --token "<YOUR_API_KEY>"
```
也可以通过环境变量 `QINGCHUAN_API_KEY` 临时传入，或直接用 `curl` 访问 `__BASE_URL__/api/v1/meteo/forecast`（Header 带 `Authorization: Bearer <YOUR_API_KEY>`）。

## 常用命令（均返回统一 JSON 信封 `{"ok": true, "data": ...}`）

1. **城市模糊搜索与商业级城市天气（推荐日常天气查询）**
```bash
# 搜索全国 3,577 省/市/区县（支持简称、省市组合、拼音、adcode，位置参数与 --q 均可）
qc-meteo cities 朝阳 --format text
qc-meteo cities --q 朝阳 --format json

# 一键查实况 + 生效预警 + 未来 7–14 天 + 逐时 + 生活指数（穿衣/带伞/防晒/运动/洗车）
qc-meteo weather --city 北京 --days 7 --hours 24 --format json
qc-meteo weather --city 江苏南通 --format text

# 查询全国或指定城市/省份的实时气象灾害预警（红/橙/黄/蓝，加 --detail 输出完整正文与防御指南）
qc-meteo warnings --city 南京 --detail --format text
qc-meteo warnings --province 陕西 --level 橙 --format json
```

2. **查看可用模型与要素目录**
```bash
qc-meteo models --format json
```

3. **按城市或坐标查询多模型数值天气预报与导出 CSV**
- 所有命令均支持 `--city 南京`、`--adcode 320100` 或 `--lat 31.98 --lon 121.09`
- 预设：`basic`（常规）、`wind_power`（风电）、`solar_power`（光伏）、`extreme`（极端）
```bash
qc-meteo forecast --city 江苏南通 --model ecmwf_ifs025 --preset solar_power --days 3 --format json

# 导出 CSV 供 Python / Pandas 画图或回测
qc-meteo forecast --lat 41.16 --lon 114.70 --model ifs,gfs --preset wind_power --days 7 --format csv --output ./zhangbei_wind.csv
```

4. **多模型横向对比（评估预报不确定性与分歧度）**
```bash
qc-meteo compare --lat 31.98 --lon 121.09 --variable shortwave_radiation --models ifs,aifs,gfs,grapes --days 3 --format json
```

5. **ERA5 历史气象再分析数据（支持多年自动按年分段合并 CSV）**
```bash
# 查询历史气象再分析（ERA5 约有 5 天发布延迟，跨度超 1 年自动分段拉取并合并）
qc-meteo archive --lat 31.98 --lon 121.09 --start 2023-01-01 --end 2025-12-31 --model era5_seamless --hourly temperature_2m,wind_speed_100m,shortwave_radiation --format csv --output era5_3years.csv

# 查询近几日短期历史分析场 + 未来预报
qc-meteo forecast --lat 31.98 --lon 121.09 --model ifs --past-days 7 --days 7 --format json
```

6. **ECMWF 51 成员集合预报与批量海拔查询（单次支持最多 100 个轨迹点）**
```bash
qc-meteo ensemble --lat 31.98 --lon 121.09 --hourly temperature_2m,wind_speed_100m,shortwave_radiation,precipitation --days 7 --format json
qc-meteo elevation --lat 31.98,32.05 --lon 121.09,118.78 --format text
```

7. **29 省电力现货出清电价 & 新能源场站功率预测**
```bash
# 查看已留存交易日与 29 省目录（免 Token）
qc-meteo spot-price --list-dates --format text

# 查询全国或指定省份最新日前/实时现货电价与峰谷价差，或导出 96 点 CSV
qc-meteo spot-price --province 江苏 --format text
qc-meteo spot-price --province 山东 --format csv -o shandong_spot.csv

# 检索全国风电/光伏场站并查询单站四模型功率预测或全国区域爬坡预警（支持导出 CSV）
qc-meteo stations 张北 --type wind --format text
qc-meteo power-forecast --station-id zhangbei-wind --model all --format text
qc-meteo power-forecast --station-id zhangbei-wind --model ifs --format csv -o zhangbei_power.csv
qc-meteo power-forecast --region 西北 --hours 24 --format text
```

## 最佳实践
- 分析风光出力时，优先同时对比 `ifs`（ECMWF IFS）和 `gfs`（NOAA GFS）以识别模型分歧风险。
- 需要给用户展示趋势分析时，先总结极值、峰值时段和风险窗口，必要时导出 CSV 进一步计算。
"""


def render_cli_script(base_url: str) -> str:
    return QC_METEO_SCRIPT.replace("__BASE_URL__", base_url.rstrip("/"))


def render_install_sh(base_url: str) -> str:
    clean = base_url.rstrip("/")
    return f"""#!/usr/bin/env sh
set -eu

INSTALL_DIR="${{HOME}}/.local/bin"
TARGET="${{INSTALL_DIR}}/qc-meteo"
mkdir -p "${{INSTALL_DIR}}"

echo "正在下载晴川观象 CLI (qc-meteo) ..."
curl -fsSL "{clean}/api/v1/cli/qc-meteo" -o "${{TARGET}}"
chmod +x "${{TARGET}}"

echo "安装完成: ${{TARGET}}"
case ":${{PATH}}:" in
  *:"${{INSTALL_DIR}}":*) ;;
  *) echo "提示: 请将 ~/.local/bin 加入 PATH，例如: export PATH=\\"\\$HOME/.local/bin:\\$PATH\\"" ;;
esac
echo "下一步: qc-meteo auth login --token <你的API_KEY>"
"""


def render_skill_md(base_url: str) -> str:
    return SKILL_MD_TEMPLATE.replace("__BASE_URL__", base_url.rstrip("/"))
