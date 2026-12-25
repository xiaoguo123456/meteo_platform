"""OpenAI 兼容大模型结构化抽取与实体消歧客户端（复用 backend/.env.news 配置与每日配额护栏）。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from . import store

_ENV_NEWS_PATH = Path(__file__).resolve().parents[2] / ".env.news"
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def _read_dotenv_fallback() -> dict[str, str]:
    if not _ENV_NEWS_PATH.exists():
        return {}
    out: dict[str, str] = {}
    try:
        for raw in _ENV_NEWS_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


def get_llm_config() -> dict[str, Any]:
    file_vars = _read_dotenv_fallback()

    def _pick(*names: str, default: str = "") -> str:
        for name in names:
            val = (os.getenv(name) or file_vars.get(name) or "").strip()
            if val:
                return val
        return default

    def _pick_env_only(*names: str, default: str = "") -> str:
        for name in names:
            val = (os.getenv(name) or "").strip()
            if val:
                return val
        return default

    url = _pick("NEWS_LLM_URL", "LLM_BASE_URL")
    key = _pick("NEWS_LLM_KEY", "LLM_API_KEY")
    env_model = _pick("NEWS_LLM_MODEL", "LLM_MODEL", default="deepseek-flash")
    try:
        override_model = store.get_setting("llm_model_override", "").strip()
        override_calls = store.get_setting("llm_daily_calls_limit", "").strip()
        override_tokens = store.get_setting("llm_daily_tokens_limit", "").strip()
    except Exception:
        override_model = ""
        override_calls = ""
        override_tokens = ""
    model = override_model or env_model
    # 严禁读取宿主机新闻简报 .env.news 中的 NEWS_LLM_DAILY_CALLS=1；优先后台在线配置，其次独立环境变量，默认 25,000 次 / 1 亿 Token
    try:
        raw_calls = override_calls or _pick_env_only("STATIONS_LLM_DAILY_CALLS", "NEWS_LLM_DAILY_CALLS", "LLM_DAILY_CALLS", default="25000")
        daily_calls = max(1, int(raw_calls))
    except ValueError:
        daily_calls = 25000
    try:
        raw_tokens = override_tokens or _pick_env_only("STATIONS_LLM_DAILY_TOKENS", "NEWS_LLM_DAILY_TOKENS", "LLM_DAILY_TOKENS", default="100000000")
        daily_tokens = max(1000, int(raw_tokens))
    except ValueError:
        daily_tokens = 100000000

    return {
        "configured": bool(url and key and model),
        "url": url,
        "key": key,
        "model": model,
        "env_default_model": env_model,
        "daily_calls_limit": daily_calls,
        "daily_tokens_limit": daily_tokens,
    }


def _chat_endpoints_for(base_url: str) -> list[str]:
    u = base_url.rstrip("/")
    if u.endswith("/chat/completions"):
        return [u]
    if u.endswith("/responses"):
        root = u[: -len("/responses")]
        return [f"{root}/chat/completions", u]
    if u.endswith("/v1"):
        return [f"{u}/chat/completions"]
    # 未带 /v1 的根域名网关（如 OneAPI / NewAPI）优先尝试 /v1/chat/completions
    return [f"{u}/v1/chat/completions", f"{u}/chat/completions"]


def _endpoint_for(base_url: str) -> str:
    return _chat_endpoints_for(base_url)[0]


def _models_endpoints_for(base_url: str) -> list[str]:
    u = base_url.rstrip("/")
    for suffix in ("/chat/completions", "/responses"):
        if u.endswith(suffix):
            u = u[: -len(suffix)]
            break
    if u.endswith("/v1"):
        return [f"{u}/models"]
    return [f"{u}/v1/models", f"{u}/models"]


def _decode_chat_body(resp: httpx.Response) -> dict[str, Any] | None:
    """解析标准 JSON 或意外返回 SSE（data: {...}）的聊天补全响应；若为 HTML 页面返回 None。"""
    ct = (resp.headers.get("content-type") or "").lower()
    raw = resp.text.strip()
    if "text/html" in ct or raw.startswith(("<!doctype", "<html", "<HTML")):
        return None
    try:
        body = resp.json()
        if isinstance(body, dict):
            return body
    except ValueError:
        pass
    # 兼容部分强制流式转发网关返回的 SSE 块
    if "data:" in raw:
        chunks: list[str] = []
        actual_model = ""
        usage: dict[str, Any] = {}
        for line in raw.splitlines():
            s = line.strip()
            if not s.startswith("data:"):
                continue
            data_str = s[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                obj = json.loads(data_str)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("model"):
                actual_model = str(obj["model"])
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
            for ch in obj.get("choices") or []:
                delta = ch.get("delta") or ch.get("message") or {}
                if delta.get("content"):
                    chunks.append(str(delta["content"]))
        if chunks or actual_model:
            return {
                "model": actual_model,
                "choices": [{"message": {"content": "".join(chunks)}}],
                "usage": usage,
            }
    return None


async def list_available_models(timeout: float = 15.0) -> list[str]:
    """查询当前配置的 OpenAI 兼容网关下可用模型 ID 列表。"""
    cfg = get_llm_config()
    if not cfg["configured"]:
        raise LlmNotConfiguredError("未配置大模型环境变量（NEWS_LLM_URL / NEWS_LLM_KEY）")
    headers = {"Authorization": f"Bearer {cfg['key']}"}
    last_err: Exception | None = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        for ep in _models_endpoints_for(cfg["url"]):
            try:
                resp = await client.get(ep, headers=headers)
                if resp.status_code >= 400:
                    last_err = RuntimeError(f"HTTP {resp.status_code}")
                    continue
                body = resp.json()
                data = body.get("data") if isinstance(body, dict) else body
                if isinstance(data, list):
                    ids = sorted({str(m.get("id")).strip() for m in data if isinstance(m, dict) and m.get("id")})
                    return ids
            except Exception as exc:
                last_err = exc
    raise RuntimeError(f"查询模型列表失败：{last_err or '上游未返回 data 列表'}")


def _is_deepseek_target(url: str, model: str) -> bool:
    u = (url or "").lower()
    m = (model or "").lower()
    return "deepseek" in m or "deepseek.com" in u


async def test_model(model_name: str, timeout: float = 20.0) -> dict[str, Any]:
    """向指定模型发送极简探测请求，验证当前 Key 是否支持该模型（含隐藏别名）。"""
    import time

    cfg = get_llm_config()
    if not cfg["configured"]:
        raise LlmNotConfiguredError("未配置大模型环境变量（NEWS_LLM_URL / NEWS_LLM_KEY）")
    target = (model_name or "").strip() or cfg["model"]
    payload: dict[str, Any] = {
        "model": target,
        "temperature": 0,
        "max_tokens": 128,
        "stream": False,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
    }
    if _is_deepseek_target(cfg["url"], target):
        payload["thinking"] = {"type": "disabled"}
    headers = {
        "Authorization": f"Bearer {cfg['key']}",
        "Content-Type": "application/json",
    }
    t0 = time.monotonic()
    last_result: dict[str, Any] | None = None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            for endpoint in _chat_endpoints_for(cfg["url"]):
                resp = await client.post(endpoint, headers=headers, json=payload)
                dt_ms = int((time.monotonic() - t0) * 1000)
                if resp.status_code >= 400:
                    err_msg = resp.text[:240]
                    try:
                        ebody = resp.json()
                        if isinstance(ebody, dict) and isinstance(ebody.get("error"), dict):
                            err_msg = str(ebody["error"].get("message") or err_msg)[:240]
                    except ValueError:
                        pass
                    last_result = {
                        "ok": False,
                        "model": target,
                        "status_code": resp.status_code,
                        "latency_ms": dt_ms,
                        "error": err_msg,
                    }
                    # 404/405 可能是路径不匹配，继续尝试备选路径；其余业务报错直接返回
                    if resp.status_code in {404, 405}:
                        continue
                    return last_result
                body = _decode_chat_body(resp)
                if body is None:
                    last_result = {
                        "ok": False,
                        "model": target,
                        "status_code": resp.status_code,
                        "latency_ms": dt_ms,
                        "error": f"上游返回非 JSON 内容：{resp.text[:140]}",
                    }
                    continue
                choices = body.get("choices") or []
                reply = ""
                if choices:
                    reply = str((choices[0].get("message") or {}).get("content") or "").strip()[:80]
                actual_model = str(body.get("model") or target)
                return {
                    "ok": True,
                    "model": target,
                    "actual_model": actual_model,
                    "status_code": resp.status_code,
                    "latency_ms": dt_ms,
                    "reply": reply,
                }
        return last_result or {
            "ok": False,
            "model": target,
            "status_code": 0,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": "未找到可用的 chat/completions 接口路径",
        }
    except Exception as exc:
        return {
            "ok": False,
            "model": target,
            "status_code": 0,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc)[:240],
        }


def _parse_json_payload(raw_text: str, *, diag: str = "") -> Any:
    text = _THINK_RE.sub("", raw_text or "").strip()
    m = _CODE_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        # 兜底截取最外层 JSON 对象或数组
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            s = text.find(open_ch)
            e = text.rfind(close_ch)
            if s >= 0 and e > s:
                try:
                    return json.loads(text[s : e + 1])
                except ValueError:
                    continue
        suffix = f" [{diag}]" if diag else ""
        preview = text[:180] if text else "<空内容>"
        raise ValueError(f"LLM 返回内容无法解析为合法 JSON{suffix}：{preview}")


class LlmQuotaExceededError(RuntimeError):
    """触发每日调用次数或 Token 预算上限。"""


class LlmNotConfiguredError(RuntimeError):
    """未配置大模型 URL/KEY。"""


async def _post_chat_once(
    client: httpx.AsyncClient,
    endpoints: list[str],
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, int]]:
    """执行一次 OpenAI 兼容聊天补全请求，若第三方网关不支持 thinking/response_format 返回 400 则自动降级重试。"""
    cur_payload = dict(payload)
    body: dict[str, Any] | None = None
    last_err = ""
    for endpoint in endpoints:
        resp = await client.post(endpoint, headers=headers, json=cur_payload)
        if resp.status_code == 400 and ("thinking" in cur_payload or "response_format" in cur_payload):
            # 部分中转网关不识别 DeepSeek 专属 thinking 或 json_object 参数，自动剥离后重试一次
            fallback = {k: v for k, v in cur_payload.items() if k not in {"thinking", "response_format"}}
            resp = await client.post(endpoint, headers=headers, json=fallback)
        if resp.status_code >= 400:
            last_err = f"HTTP {resp.status_code}：{resp.text[:240]}"
            if resp.status_code in {404, 405}:
                continue
            raise RuntimeError(f"LLM 接口返回 {last_err}")
        body = _decode_chat_body(resp)
        if body is not None:
            break
        last_err = f"返回非 JSON 内容：{resp.text[:160]}"

    if body is None:
        raise RuntimeError(f"LLM 接口调用失败：{last_err or '无法解析上游响应'}")

    usage = body.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    tt = int(usage.get("total_tokens") or (pt + ct))
    store.add_llm_usage(pt, ct, tt)
    return body, {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt}


async def chat_json(
    system_prompt: str,
    user_prompt: str | list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    max_tokens: int = 4096,
    timeout: float = 60.0,
) -> tuple[Any, dict[str, int]]:
    cfg = get_llm_config()
    if not cfg["configured"]:
        raise LlmNotConfiguredError("未配置大模型环境变量（NEWS_LLM_URL / NEWS_LLM_KEY / NEWS_LLM_MODEL）")

    usage_today = store.get_llm_usage_today()
    if usage_today["calls"] >= cfg["daily_calls_limit"]:
        raise LlmQuotaExceededError(f"已达今日 LLM 调用上限（{cfg['daily_calls_limit']} 次）")
    if usage_today["total_tokens"] >= cfg["daily_tokens_limit"]:
        raise LlmQuotaExceededError(f"已达今日 LLM Token 预算上限（{cfg['daily_tokens_limit']}）")

    is_ds = _is_deepseek_target(cfg["url"], cfg["model"])
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if is_ds:
        # DeepSeek V4 Flash/Pro 默认开启 high 强度深度思考，大表格公告易在 reasoning_content 耗尽 max_tokens 导致 content 为空；
        # 显式关闭 thinking 可提速 5~10 倍、省 80%+ Token，并彻底消除空内容截断。
        payload["thinking"] = {"type": "disabled"}

    headers = {
        "Authorization": f"Bearer {cfg['key']}",
        "Content-Type": "application/json",
    }
    endpoints = _chat_endpoints_for(cfg["url"])

    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    async with httpx.AsyncClient(timeout=timeout) as client:
        body, u1 = await _post_chat_once(client, endpoints, headers, payload)
        for k in total_usage:
            total_usage[k] += u1[k]

        choices = body.get("choices") or []
        if not choices:
            raise RuntimeError("LLM 响应缺少 choices 字段")
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
        finish_reason = str(choices[0].get("finish_reason") or "")
        reasoning_len = len(str(msg.get("reasoning_content") or ""))

        # 若命中空回复（如 DeepSeek JSON 模式偶发空格填充，或思考/长度截断导致 content 为空），自动降级重试一次
        if not content.strip():
            retry_payload = dict(payload)
            if finish_reason == "length":
                retry_payload["max_tokens"] = max(max_tokens * 2, 8192)
            else:
                retry_payload.pop("response_format", None)
            body2, u2 = await _post_chat_once(client, endpoints, headers, retry_payload)
            for k in total_usage:
                total_usage[k] += u2[k]
            choices2 = body2.get("choices") or []
            if choices2:
                msg = choices2[0].get("message") or {}
                content = str(msg.get("content") or "")
                finish_reason = str(choices2[0].get("finish_reason") or finish_reason)
                reasoning_len = len(str(msg.get("reasoning_content") or ""))

    diag = f"finish={finish_reason or 'unknown'}, reasoning_chars={reasoning_len}"
    parsed = _parse_json_payload(content, diag=diag)
    return parsed, total_usage


_EXTRACT_SYSTEM = """你是中国电力行业新能源场站数据抽取专家。请严格从给定公告或新闻文本中提取「中国境内的风电或光伏发电场站/发电项目」结构化清单，并仅返回严格合法的 JSON 对象（不要输出任何额外说明）。

输出 JSON 格式：
{
  "stations": [
    {
      "name": "场站或项目中文全称（如：华能酒泉瓜州200MW风电项目）",
      "type": "wind 或 solar（仅限这两个值，火电/水电/储能/核电/生物质/输变电一律跳过不要提取）",
      "capacity_mw": 200.0,
      "province": "省级行政区标准全称（如：江苏省、内蒙古自治区、新疆维吾尔自治区）",
      "city": "地级市/盟/州名，无法确定填空字符串",
      "district": "县/区/旗名，无法确定填空字符串",
      "location_hint": "文中提到的乡镇/园区/具体场址地名（用于地理编码），没有填空字符串",
      "owner_name": "投资建设或运营企业全称，没有填空字符串",
      "status": "operating | under_construction | planned | unknown",
      "evidence": "原文中证明该项目类型、容量和并网/许可状态的关键原句（不超过80字）"
    }
  ]
}

严格规则：
1. 绝对不要编造经纬度，也不要编造原文未提及的容量（原文没写装机规模时 capacity_mw 填 null）。
2. 容量统一换算为 MW（1万千瓦 = 10 MW，1GW = 1000 MW，1000kW = 1 MW）；**仅提取装机容量 ≥ 5 MW 的集中式风电/光伏场站及 ≥ 5 MW 分散式风电**；按国能发新能规〔2025〕7 号，**所有屋顶、厂房、车棚、户用及明确标注「分布式光伏」（含 6–50 MW 大型工商业园区分布式光伏）均归分布式台账，一律跳过不要提取**。
3. status 与并网容量铁律：
   - 仅当原文明确表明「已全容量并网 / 首批并网 / 投产发电 / 商业运行 / 准予发电类电力业务许可（新申请或增容变更）」时，才填 "operating"；
   - **严禁把未并网的总规划容量当成在运容量**：若新闻仅报道「首批/一期 16 MW 并网带电」而总项目规划为 200 MW，capacity_mw 必须填实际已并网的 16（不得填 200）；
   - 仅「核准 / 备案 / 签约 / 中标 / 开工 / 吊装 / 建设中」填 "under_construction" 或 "planned"；无法确定填 "unknown"。
4. **严格排除非风光电源，严禁凭空猜测电源类型**：
   - 如果文档是电力业务许可注销/撤销、售电公司公示、承装（修、试）许可、或涉及火电/燃煤/热电/“上大压小”煤电/水电/抽水蓄能/核电/燃气/生物质/垃圾焚烧/独立储能电站，返回 {"stations": []} 或跳过该行；
   - **当许可表格仅给出企业名和容量（如“中煤XX能源有限公司 1000MW”“XX新能源有限公司 可再生能源发电（水电除外）100MW”），既无“风电/风力/光伏/太阳能”字样又无明确机组特征（如数百台 0.3MW 组串逆变器必为光伏）时，一律跳过，绝不强行盲猜成 solar 或 wind！**
5. **严禁同篇报道父子项目重复计容**：若一篇文章既提到某基地/批次总规模（如“第二批 120 万千瓦工程”）又列出了下属具体子场站及各自容量（如“红格尔 50 万千瓦 + 大板梁 70 万千瓦”），**只提取具体子场站，绝不同时提取父级汇总工程**！
6. 同一篇文章若包含多个独立风电/光伏项目（如行政许可名单表格或同一基地的风电+光伏两类电源），请逐条提取；**但对于新闻报道，仅提取与文章【标题】直接对应的主体项目，严禁提取页面侧边栏、相关阅读、推荐文章或历史背景对比案例中顺带提及的其他场站！**"""


def _normalize_extracted_stations(parsed: Any) -> list[dict[str, Any]]:
    raw_list = parsed.get("stations") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    cleaned: list[dict[str, Any]] = []
    for item in raw_list or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        stype = str(item.get("type") or "").strip().lower()
        if not name or stype not in {"wind", "solar"}:
            continue
        cap_raw = item.get("capacity_mw")
        cap_mw: float | None = None
        if cap_raw is not None and str(cap_raw).strip() != "":
            try:
                val = float(cap_raw)
                if 0.1 <= val <= 15000:
                    cap_mw = round(val, 3)
            except (TypeError, ValueError):
                cap_mw = None
        status = str(item.get("status") or "unknown").strip().lower()
        if status not in {"operating", "under_construction", "planned", "unknown"}:
            status = "unknown"
        cleaned.append(
            {
                "name": name[:140],
                "type": stype,
                "capacity_mw": cap_mw,
                "province": str(item.get("province") or "").strip(),
                "city": str(item.get("city") or "").strip(),
                "district": str(item.get("district") or "").strip(),
                "location_hint": str(item.get("location_hint") or "").strip(),
                "owner_name": str(item.get("owner_name") or "").strip(),
                "status": status,
                "evidence": str(item.get("evidence") or "").strip()[:300],
            }
        )
    return cleaned


async def extract_stations_from_text(
    title: str,
    text: str,
    source_hint: str = "",
) -> list[dict[str, Any]]:
    snippet = text.strip()[:10000]
    user_prompt = f"来源类型：{source_hint or '公开新能源公告/快讯'}\n标题：{title.strip()}\n\n正文内容：\n{snippet}"
    parsed, _ = await chat_json(_EXTRACT_SYSTEM, user_prompt, max_tokens=8192)
    return _normalize_extracted_stations(parsed)


async def extract_stations_from_images(
    title: str,
    image_data_urls: list[str],
    *,
    source_hint: str = "",
    extra_text: str = "",
) -> list[dict[str, Any]]:
    """对扫描版红头文件 PDF 页面图片执行多模态直接识图抽取（适配 DeepSeek V4 Flash 等视觉模型）。"""
    imgs = [u for u in (image_data_urls or []) if isinstance(u, str) and u.startswith("data:image/")][:8]
    if not imgs:
        return []
    intro = (
        f"来源类型：{source_hint or '国家能源局发电类电力业务许可扫描公告'}\n"
        f"标题：{title.strip()}\n"
        f"说明：以下共 {len(imgs)} 张图片为官方行政许可公告扫描件页面。"
        "请逐页识别表格中明确为「发电类」的风电/光伏项目（严禁把火电/燃煤/热电/“上大压小”/水电/抽水蓄能/核电或无法确认电源类型的传统电厂猜成风电或光伏；跳过承装修试、供电类、注销/撤销/登记变更及 < 5 MW 项），"
        "严格返回 JSON 对象 {\"stations\": [...]}。"
    )
    if extra_text.strip():
        intro += f"\n\n附：网页摘要文本：\n{extra_text.strip()[:1200]}"
    parts: list[dict[str, Any]] = [{"type": "text", "text": intro}]
    for data_url in imgs:
        parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "high"}})
    parsed, _ = await chat_json(_EXTRACT_SYSTEM, parts, max_tokens=8192, timeout=90.0)
    return _normalize_extracted_stations(parsed)


_NEA_STATS_SYSTEM = """你是中国电力统计数据解析专家。请从国家能源局发布的《全国电力工业统计数据》或《可再生能源并网运行情况》通稿中提取截至该统计期末的累计并网装机容量，仅返回合法 JSON。

输出 JSON 格式：
{
  "period": "YYYY-MM（例如 2026-06、2026-11；若无法确定填 null）",
  "national": {
    "wind_gw": 680.0,
    "solar_gw": 1270.0,
    "distributed_solar_gw": null
  },
  "provinces": [
    {"province": "山东省", "wind_gw": 28.5, "solar_gw": 72.1, "distributed_solar_gw": 48.2}
  ]
}

换算规则：
- 统一换算为 GW（1亿千瓦 = 100 GW，1万千瓦 = 0.01 GW，100万千瓦 = 1 GW）。
- 原文未提及的数值一律填 null，严禁猜测。
- 如果文章不包含全国或分省风电/太阳能累计装机统计，返回 {"period": null, "national": null, "provinces": []}。"""


async def extract_nea_stats_from_text(title: str, text: str) -> dict[str, Any]:
    snippet = text.strip()[:12000]
    parsed, _ = await chat_json(_NEA_STATS_SYSTEM, f"标题：{title.strip()}\n\n正文：\n{snippet}", max_tokens=1800)
    if not isinstance(parsed, dict):
        return {"period": None, "national": None, "provinces": []}
    return parsed


_NEA_DIST_PV_TABLE_SYSTEM = """你是中国国家能源局《光伏发电建设情况》分省统计表识图专家。请精确识别图片中 31 个省（区、市）的光伏装机统计表（通常单位为「万千瓦」），统一换算为 GW（1 万千瓦 = 0.01 GW），仅返回严格合法 JSON：
{
  "period": "YYYY-MM（如 2026年一季度->2026-03、上半年->2026-06、前三季度->2026-09、2026年全年->2026-12）",
  "provinces": [
    {
      "province": "江苏省",
      "total_pv_gw": 102.48,
      "centralized_pv_gw": 31.51,
      "distributed_pv_gw": 70.97,
      "household_pv_gw": 25.06,
      "ytd_new_distributed_gw": 6.95,
      "ytd_new_household_gw": 2.78
    }
  ]
}
注意：跳过「总计」行，只输出 31 个省级行政区，保留 3 位小数，绝不编造数字。"""


async def extract_distributed_pv_table_from_image(title: str, image_data_url: str) -> dict[str, Any]:
    """对国家能源局《光伏发电建设情况》分省统计表 PNG 图片执行识图提取，自动更新全国 31 省独立分布式光伏台账。"""
    if not image_data_url or not image_data_url.startswith("data:image/"):
        return {"period": None, "provinces": []}
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": f"标题：{title.strip()}\n请精确识别图片中各省累计并网容量与当年新增并网容量（集中式、分布式、户用），统一换算为 GW。"},
        {"type": "image_url", "image_url": {"url": image_data_url, "detail": "high"}},
    ]
    parsed, _ = await chat_json(_NEA_DIST_PV_TABLE_SYSTEM, parts, max_tokens=4096, timeout=90.0)
    if not isinstance(parsed, dict):
        return {"period": None, "provinces": []}
    return parsed


_DIST_COUNTY_SYSTEM = """你是中国电网分布式光伏承载力与县域装机数据解析专家。请严格从给定的官方公示文本或表格图片中，提取「区县级（县/市/区/旗）」的分布式光伏承载力预警等级、可开放容量及已并网容量，仅返回严格合法的 JSON 对象（不要输出任何额外说明）。

输出 JSON 格式：
{
  "period": "YYYY-Q1 | YYYY-Q2 | YYYY-Q3 | YYYY-Q4 | YYYY-MM（例如 2026-Q4、2026-08；若文章未写年份请结合发布日期推断）",
  "province": "省级行政区标准全称（如：青海省、黑龙江省、浙江省、广东省、天津市；跨省文章填最主要省份或在每条中注明）",
  "table_unit": "本批图片或表格表头明确标注的原始容量单位：'MW' | '万千瓦' | 'kW' | 'GW' | 'MVA' | ''（若本批续页未出现表头单位，请填 ''，严禁凭空猜测）",
  "counties": [
    {
      "province": "若跨省可填该县所属省，单省可省略或同上",
      "city": "地级市/州/盟名（如：西宁市、台州市、邢台市；直辖市填北京市/天津市/上海市/重庆市）",
      "county": "标准区县名（如：城东区、温岭市、临城县、白沙县；严禁填变电站名、乡镇名、街道名或「合计/小计/全省」）",
      "installed_mw": null,
      "household_mw": null,
      "commercial_mw": null,
      "open_capacity_mw": 12.5,
      "grid_warning": "red | yellow | green | 空字符串"
    }
  ]
}

绝对铁律：
1. **严禁混淆「已并网/已接入容量」与「可开放/剩余容量」**：
   - 仅当原文或表格列明确标明「已并网容量 / 已接入分布式光伏容量 / 累计装机容量」时，才填写 `installed_mw`（及可选 `household_mw`、`commercial_mw`）；
   - **绝大多数电网承载力公示只公布「可开放容量 / 剩余可接入容量 / 新增承载能力」和「红/黄/绿等级」，此时 `installed_mw` 必须填 `null`，把可开放数值填入 `open_capacity_mw`！绝不允许把可开放容量填入 `installed_mw`！**
2. **先核对表头与列名括号中的原始单位，再严格统一换算为 MW**：
   - 必须仔细检查表头右上角（如「单位：兆瓦」「单位：万千瓦」）以及每一列标题括号内的单位（如「已接入分布式光伏容量（kW）」「剩余可开放容量（kW）」），并将真实原始单位如实填入 `table_unit`；
   - **原始单位为 `MW` / `兆瓦` / `MVA`**：直接按原数字（×1）输出，**绝不可乘以 10 或除以 10**！
   - **原始单位为 `万千瓦` / `万千伏安`**：统一 ×10 换算为 MW（1 万千瓦 = 10 MW）；
   - **原始单位为 `kW` / `千瓦`**：统一 ÷1000 换算为 MW（例如 `12714.8 kW` 必须换算为 `12.715`，**严禁把原始千瓦数直接当 MW 输出**！）；
   - **原始单位为 `GW`**：统一 ×1000 换算为 MW；
   - **多页长表续页若无表头单位**：若用户输入提示了【硬性单位锁定】，必须 100% 严格沿用前页锁定的单位口径与数量级，严禁自行改换单位！
   - 保留最多 3 位小数；原文未给出数值填 `null`。
3. **`grid_warning` 严格映射**：
   - `"red"`：红、红区、红色、受限、不可接入、暂缓接入、消纳困难、亮红灯；
   - `"yellow"`：黄、黄区、黄色、一般、谨慎接入、亮黄灯；
   - `"green"`：绿、绿区、绿色、良好、充裕、正常接入、亮绿灯；
   - 未明确说明填空字符串 `""`。
4. **必须落位到县级（区/县/县级市/旗），每县只输出 1 条汇总记录**：
   - 如果表格细化到变电站（220kV/110kV/35kV）或乡镇/街道，请按所属**区县**聚合输出 1 条（可开放容量与已并网容量各自累加，或直接读取该县「小计/合计」行）；
   - 跳过「全省合计」「全市合计」「总计」「小计」等非区县汇总行；
   - 如果文章是纯政策文件/新闻评论、没有任何具体区县的预警等级、可开放容量或已并网容量数据，返回 `{"period": null, "province": "", "table_unit": "", "counties": []}`。"""


def _norm_dist_period(raw_period: Any, title: str = "", published_at: str = "") -> str:
    s = str(raw_period or "").strip().upper()
    m_q = re.search(r"(20\d{2})[\s\-/年]*Q([1-4])", s)
    if m_q:
        return f"{m_q.group(1)}-Q{m_q.group(2)}"
    m_ym = re.search(r"(20\d{2})[\s\-/年]+(0?[1-9]|1[0-2])", s)
    if m_ym:
        return f"{m_ym.group(1)}-{int(m_ym.group(2)):02d}"
    # 回退从标题 + 发布日期推断季度
    pub_year_m = re.search(r"(20\d{2})", published_at or "") or re.search(r"(20\d{2})", title or "")
    yr = pub_year_m.group(1) if pub_year_m else ""
    if yr:
        t = (title or "").upper()
        for pat, q in (
            (r"(?:Q4|第四季度|四季度|4季度)", "Q4"),
            (r"(?:Q3|第三季度|三季度|3季度)", "Q3"),
            (r"(?:Q2|第二季度|二季度|2季度)", "Q2"),
            (r"(?:Q1|第一季度|一季度|1季度)", "Q1"),
        ):
            if re.search(pat, t):
                return f"{yr}-{q}"
        m_mon = re.search(r"(1[0-2]|[1-9])月份?", title or "")
        if m_mon:
            return f"{yr}-{int(m_mon.group(1)):02d}"
        if published_at and re.match(r"^20\d{2}-\d{2}", published_at):
            return published_at[:7]
    return ""


def _norm_dist_warning(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in {"red", "红", "红区", "红色", "受限", "消纳困难", "不可接入"}:
        return "red"
    if s in {"yellow", "黄", "黄区", "黄色", "一般", "谨慎"}:
        return "yellow"
    if s in {"green", "绿", "绿区", "绿色", "良好", "充裕"}:
        return "green"
    return ""


def _norm_table_unit(raw: Any) -> str:
    """将模型识别或表头提取的原始容量单位归一化为 MW / 万千瓦 / kW / GW / MVA / ''。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower().replace(" ", "")
    if "万千瓦" in s or "万kw" in low or "万千伏安" in s or "万kva" in low:
        return "万千瓦"
    if "兆瓦" in s or low in {"mw", "mwp", "mw(兆瓦)", "兆瓦(mw)"} or "mw" in low:
        return "MW"
    if "mva" in low or "兆伏安" in s:
        return "MVA"
    if "gw" in low or "吉瓦" in s:
        return "GW"
    if "千瓦" in s or "kw" in low or "千伏安" in s or "kva" in low:
        return "kW"
    return ""


def _format_unit_lock_hint(unit: str, anchors: list[dict[str, Any]]) -> str:
    """生成注入给续页批次（第 2、3… 批）的硬性单位锁定与首页参考锚点提示，根治多页长表 ×10 / ÷10 漂移。"""
    unit_rules = {
        "MW": "「MW（兆瓦）」——图片中的数字本身就是 MW，必须严格按原数字（×1）输出，严禁按万千瓦乘以 10 或除以 10！",
        "MVA": "「MVA（兆伏安，1 MVA ≈ 1 MW）」——图片中的数字直接按原数字（×1）作为 MW 输出，严禁乘以 10 或除以 10！",
        "万千瓦": "「万千瓦」——换算为 MW 必须严格统一乘以 10（1 万千瓦 = 10 MW），绝不可漏乘或重复乘！",
        "kW": "「kW（千瓦）」——换算为 MW 必须严格统一除以 1000（1000 kW = 1 MW），绝不可把千瓦原数直接当 MW 输出！",
        "GW": "「GW（吉瓦）」——换算为 MW 必须严格统一乘以 1000（1 GW = 1000 MW）！",
    }
    lines: list[str] = []
    if unit in unit_rules:
        lines.append(
            f"【硬性单位锁定】前页表头已明确本表原始单位为{unit_rules[unit]}"
            "若本批续页图片没有重复印制表头单位，必须 100% 沿用上述单位口径。"
        )
    if anchors:
        sample_parts: list[str] = []
        for a in anchors[:3]:
            cname = f"{a.get('city') or ''}{a.get('county') or ''}".strip()
            if not cname:
                continue
            segs: list[str] = []
            if a.get("installed_mw") is not None:
                segs.append(f"已并网 {a['installed_mw']} MW")
            if a.get("open_capacity_mw") is not None:
                segs.append(f"可开放 {a['open_capacity_mw']} MW")
            if segs:
                sample_parts.append(f"{cname}({' / '.join(segs)})")
        if sample_parts:
            lines.append("【前页同表参考锚点】" + "；".join(sample_parts) + "（请保持同表数量级与单位换算完全一致）。")
    return "\n".join(lines)


def _parse_opt_mw(raw: Any, *, max_mw: float = 15000.0) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() in {"null", "none", "nan", "-", "—", "/"}:
        return None
    try:
        val = float(s.replace(",", ""))
    except ValueError:
        return None
    if val < 0 or val > max_mw:
        return None
    return round(val, 3)


def _merge_county_extraction_chunks(chunks: list[dict[str, Any]], title: str, published_at: str) -> dict[str, Any]:
    period = ""
    province = ""
    detected_unit = ""
    merged_counties: list[dict[str, Any]] = []
    for ch in chunks:
        if not isinstance(ch, dict):
            continue
        if not period:
            period = _norm_dist_period(ch.get("period"), title=title, published_at=published_at)
        if not province and ch.get("province"):
            province = str(ch.get("province") or "").strip()
        ch_unit = _norm_table_unit(ch.get("table_unit"))
        if ch_unit and not detected_unit:
            detected_unit = ch_unit
        eff_unit = ch_unit or detected_unit

        # 确定性兜底：若原始表头已明确为 kW（千瓦），但模型遗忘 ÷1000（导致出现 > 1000 的千瓦原数），自动 ÷1000 纠偏
        raw_items = [it for it in (ch.get("counties") or []) if isinstance(it, dict)]
        kw_scale = 1.0
        if eff_unit == "kW" and raw_items:
            raw_nums: list[float] = []
            for it in raw_items:
                for fld in ("installed_mw", "open_capacity_mw", "household_mw", "commercial_mw"):
                    v = _parse_opt_mw(it.get(fld), max_mw=5_000_000.0)
                    if v is not None and v > 0:
                        raw_nums.append(v)
            if raw_nums and max(raw_nums) > 1000.0:
                kw_scale = 0.001

        for item in raw_items:
            cname = str(item.get("county") or "").strip()
            if not cname:
                continue
            raw_inst = _parse_opt_mw(item.get("installed_mw"), max_mw=5_000_000.0 if kw_scale < 1.0 else 8000.0)
            inst_mw = round(raw_inst * kw_scale, 3) if raw_inst is not None else None
            if inst_mw is not None and (inst_mw <= 0 or inst_mw > 8000.0):
                inst_mw = None

            raw_h = _parse_opt_mw(item.get("household_mw"), max_mw=5_000_000.0 if kw_scale < 1.0 else 8000.0)
            h_mw = round(raw_h * kw_scale, 3) if raw_h is not None else None
            if h_mw is not None and h_mw > 8000.0:
                h_mw = None

            raw_c = _parse_opt_mw(item.get("commercial_mw"), max_mw=5_000_000.0 if kw_scale < 1.0 else 8000.0)
            c_mw = round(raw_c * kw_scale, 3) if raw_c is not None else None
            if c_mw is not None and c_mw > 8000.0:
                c_mw = None

            raw_open = _parse_opt_mw(item.get("open_capacity_mw"), max_mw=5_000_000.0 if kw_scale < 1.0 else 12000.0)
            open_mw = round(raw_open * kw_scale, 3) if raw_open is not None else None
            if open_mw is not None and open_mw > 12000.0:
                open_mw = None

            warn = _norm_dist_warning(item.get("grid_warning"))
            if inst_mw is None and open_mw is None and not warn:
                continue
            merged_counties.append(
                {
                    "province": str(item.get("province") or province or "").strip(),
                    "city": str(item.get("city") or "").strip(),
                    "county": cname[:40],
                    "installed_mw": inst_mw,
                    "household_mw": h_mw,
                    "commercial_mw": c_mw,
                    "open_capacity_mw": open_mw,
                    "grid_warning": warn,
                }
            )
    if not period:
        period = _norm_dist_period("", title=title, published_at=published_at)
    return {"period": period, "province": province, "table_unit": detected_unit, "counties": merged_counties}


async def extract_county_distributed_pv(
    title: str,
    *,
    text: str = "",
    image_data_urls: list[str] | None = None,
    published_at: str = "",
) -> tuple[dict[str, Any], int]:
    """全自动提取县级分布式光伏承载力预警（红/黄/绿）、可开放容量及已并网容量，长表格图按每批 2 张分片识图并跨批锁定原始表头单位防漂移。"""
    imgs = [u for u in (image_data_urls or []) if isinstance(u, str) and u.startswith("data:image/")][:16]
    clean_text = (text or "").strip()[:10000]
    pub_hint = f"\n发布日期：{published_at}" if published_at else ""

    if not imgs:
        if len(clean_text) < 40:
            return {"period": _norm_dist_period("", title, published_at), "province": "", "table_unit": "", "counties": []}, 0
        prompt = f"标题：{title.strip()}{pub_hint}\n\n正文与表格内容：\n{clean_text}"
        parsed, _ = await chat_json(_DIST_COUNTY_SYSTEM, prompt, max_tokens=8192, timeout=80.0)
        return _merge_county_extraction_chunks([parsed if isinstance(parsed, dict) else {}], title, published_at), 1

    # 多图长表格（如广东 124 县 4 页表、黑龙江 121 县 4 页表）每批最多 2 张独立识图，并把首页识别到的 table_unit + 样例锚点透传给续页防 ×10 / ÷10 漂移
    chunk_size = 2
    chunks: list[dict[str, Any]] = []
    calls = 0
    locked_unit = ""
    anchor_samples: list[dict[str, Any]] = []

    for idx in range(0, len(imgs), chunk_size):
        batch = imgs[idx : idx + chunk_size]
        batch_no = idx // chunk_size + 1
        total_batches = (len(imgs) + chunk_size - 1) // chunk_size
        intro = (
            f"标题：{title.strip()}{pub_hint}\n"
            f"说明：以下为官方分布式光伏承载力/可开放容量公示表格图片（第 {batch_no}/{total_batches} 批，共 {len(batch)} 张）。"
            "请逐行精确提取图片中的每个区县记录，先核对表头与列名的容量单位并写入 table_unit，严格区分「可开放容量」与「已并网容量」（未报已并网容量时 installed_mw 必须填 null），仅返回合法 JSON。"
        )
        if batch_no > 1 and (locked_unit or anchor_samples):
            lock_hint = _format_unit_lock_hint(locked_unit, anchor_samples)
            if lock_hint:
                intro += f"\n\n{lock_hint}"
        if clean_text and batch_no == 1:
            intro += f"\n\n正文摘要：\n{clean_text[:2500]}"
        elif clean_text:
            intro += f"\n\n正文背景：\n{clean_text[:600]}"
        parts: list[dict[str, Any]] = [{"type": "text", "text": intro}]
        for data_url in batch:
            parts.append({"type": "image_url", "image_url": {"url": data_url, "detail": "high"}})
        parsed, _ = await chat_json(_DIST_COUNTY_SYSTEM, parts, max_tokens=8192, timeout=95.0)
        calls += 1
        if isinstance(parsed, dict):
            chunks.append(parsed)
            if not locked_unit:
                u = _norm_table_unit(parsed.get("table_unit"))
                if u:
                    locked_unit = u
            if not anchor_samples:
                # 选取前页中带有数值的代表性样本行（覆盖小/中/大值），作为续页单位量级锚点
                batch_rows = [
                    it
                    for it in (parsed.get("counties") or [])
                    if isinstance(it, dict)
                    and (it.get("installed_mw") is not None or it.get("open_capacity_mw") is not None)
                ]
                if batch_rows:
                    def _row_mag(r: dict[str, Any]) -> float:
                        for k in ("installed_mw", "open_capacity_mw"):
                            v = _parse_opt_mw(r.get(k), max_mw=5_000_000.0)
                            if v is not None and v > 0:
                                return v
                        return 0.0

                    ordered = sorted(batch_rows, key=_row_mag)
                    picks = [ordered[0], ordered[len(ordered) // 2], ordered[-1]]
                    seen_c: set[str] = set()
                    anchor_samples = []
                    for pk in picks:
                        key = f"{pk.get('city') or ''}|{pk.get('county') or ''}"
                        if key not in seen_c:
                            seen_c.add(key)
                            anchor_samples.append(pk)

    return _merge_county_extraction_chunks(chunks, title, published_at), calls


_DISAMBIG_SYSTEM = """你是新能源场站主数据实体消歧助手。给定一条新采集到的候选场站和若干条已有库中空间距离较近或同区县的场站，判断它们是否指向同一座物理场站。仅返回 JSON：
{
  "action": "new | update_capacity | duplicate",
  "matched_id": "若为 update_capacity 或 duplicate 则填命中的已有场站 id，否则填空字符串",
  "reason": "不超过40字的简洁中文判断依据"
}
判别标准：
- 同一场址同类型，新记录为同一场站的不同别名/重复报道 → duplicate；
- 同一场址同类型，新记录来自更权威来源且提供了更新的扩建/全容量装机 → update_capacity；
- 明显属于不同业主或不同地点的独立项目 → new。"""


async def disambiguate_station(
    candidate: dict[str, Any],
    nearby_existing: list[dict[str, Any]],
) -> dict[str, str]:
    prompt = json.dumps(
        {
            "candidate": {
                "name": candidate.get("name"),
                "type": candidate.get("type"),
                "capacity_mw": round((candidate.get("capacity_kw") or 0) / 1000, 2) if candidate.get("capacity_kw") else None,
                "province": candidate.get("province"),
                "city": candidate.get("city"),
                "district": candidate.get("district"),
                "owner_name": candidate.get("owner_name"),
                "source": candidate.get("source"),
            },
            "existing_candidates": [
                {
                    "id": item["id"],
                    "name": item["name"],
                    "type": item["type"],
                    "capacity_mw": round(float(item["capacity_kw"]) / 1000, 2),
                    "province": item.get("province"),
                    "city": item.get("city"),
                    "distance_km": item.get("distance_km"),
                    "source": item.get("source"),
                }
                for item in nearby_existing[:5]
            ],
        },
        ensure_ascii=False,
    )
    parsed, _ = await chat_json(_DISAMBIG_SYSTEM, prompt, max_tokens=300)
    if not isinstance(parsed, dict):
        return {"action": "new", "matched_id": "", "reason": "LLM 消歧响应格式异常，按新站待审"}
    action = str(parsed.get("action") or "new").strip()
    if action not in {"new", "update_capacity", "duplicate"}:
        action = "new"
    return {
        "action": action,
        "matched_id": str(parsed.get("matched_id") or "").strip(),
        "reason": str(parsed.get("reason") or "").strip()[:120],
    }
