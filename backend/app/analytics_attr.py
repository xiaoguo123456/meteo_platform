"""共享访问与注册来源归因工具（供访问埋点与用户注册共同使用）。"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

VALID_PAGES: dict[str, str] = {
    "home": "首页 · 天气态势",
    "api-playground": "气象 API · 在线调试",
    "api-ai": "气象 API · AI 接入",
    "api-docs": "气象 API · 开发文档",
    "observation": "葵花卫星",
    "outlook": "功率预测 · 新能源态势",
    "station": "功率预测 · 站点预测",
    "grid-map": "电力交易 · 电力全景图",
    "price": "电力交易 · 现货电价",
    "vpp": "电力交易 · 虚拟电厂",
    "rules": "电力交易 · 规则与测算",
    "seo-weather-api": "SEO 落地页 · 城市天气 API",
    "seo-warnings": "SEO 落地页 · 气象预警 API",
    "seo-nwp-api": "SEO 落地页 · 数值预报与 ERA5",
    "seo-ai-skill": "SEO 落地页 · AI Skill 与 MCP",
    "seo-power-forecast": "SEO 落地页 · 新能源功率预测",
    "seo-spot-price": "SEO 落地页 · 29 省电力现货电价",
    "seo-spot-rules": "SEO 落地页 · 29 省现货规则与测算",
    "seo-vpp-storage": "SEO 落地页 · 虚拟电厂与储能测算",
    "seo-trading-briefing": "SEO 落地页 · 每日盘前交易晨报",
}

SEO_PAGE_LABELS: dict[str, str] = {
    "seo-weather-api": "城市天气 API",
    "seo-warnings": "气象预警 API",
    "seo-nwp-api": "数值预报与 ERA5",
    "seo-ai-skill": "AI Skill 与 MCP",
    "seo-power-forecast": "新能源功率预测",
    "seo-spot-price": "29 省电力现货电价",
    "seo-spot-rules": "29 省现货规则与测算",
    "seo-vpp-storage": "虚拟电厂与储能测算",
    "seo-trading-briefing": "每日盘前交易晨报",
}

CHANNEL_LABELS: dict[str, str] = {
    "wechat": "微信 / 公众号",
    "direct": "直接访问",
    "search": "搜索引擎",
    "referral": "外部链接",
}

SEARCH_HOSTS = (
    "baidu.com",
    "google.",
    "bing.com",
    "sogou.com",
    "so.com",
    "quark.cn",
    "sm.cn",
    "duckduckgo.com",
    "yandex.",
)

SELF_HOSTS = {
    "meteo.weishenai.cn",
    "localhost",
    "127.0.0.1",
    "49.51.229.109",
}

SEARCH_UTM_EXACT = {
    "baidu",
    "google",
    "bing",
    "sogou",
    "so",
    "360",
    "360so",
    "haosou",
    "quark",
    "sm",
    "duckduckgo",
    "yandex",
    "seo",
}

SEARCH_UTM_PREFIXES = (
    "baidu-",
    "baidu_",
    "google-",
    "google_",
    "bing-",
    "bing_",
    "sogou-",
    "sogou_",
    "360-",
    "360_",
    "seo-",
    "seo_",
)


def _strip_host_port(host: str) -> str:
    raw = (host or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end > 0 else raw.strip("[]")
    if ":" in raw and raw.count(":") == 1:
        return raw.split(":", 1)[0]
    return raw


def is_internal_or_ip_host(host: str, request_host: str = "") -> bool:
    """判断域名是否为本站、内网/本地主机或裸 IP 地址（不应计入外部来源域名）。"""
    h = _strip_host_port(host)
    if not h:
        return True
    req_h = _strip_host_port(request_host)
    if req_h and h == req_h:
        return True
    if h in SELF_HOSTS:
        return True
    if h.endswith((".local", ".internal", ".lan", ".localhost")) or "." not in h:
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def is_external_referrer(referrer: str, request_host: str = "") -> bool:
    if not referrer:
        return False
    try:
        ref_host = (urlparse(referrer).hostname or "").lower()
    except ValueError:
        return False
    return not is_internal_or_ip_host(ref_host, request_host)


def normalize_landing_page(page: str) -> str:
    clean = (page or "").strip().lower()
    return clean if clean in VALID_PAGES else ""


def is_search_utm(clean_source: str) -> bool:
    return clean_source in SEARCH_UTM_EXACT or any(clean_source.startswith(p) for p in SEARCH_UTM_PREFIXES)


def classify_channel(
    ua: str,
    referrer: str,
    source: str = "",
    request_host: str = "",
) -> tuple[str, str]:
    low_ua = (ua or "").lower()
    clean_source = "".join(ch for ch in (source or "").strip().lower() if ch.isalnum() or ch in "-_.")[:48]
    ref_host = ""
    if referrer:
        try:
            parsed_host = (urlparse(referrer).hostname or "").lower()
            if parsed_host and not is_internal_or_ip_host(parsed_host, request_host):
                ref_host = parsed_host
        except ValueError:
            ref_host = ""
    if (
        "micromessenger" in low_ua
        or "weixin.qq.com" in ref_host
        or "wechat" in ref_host
        or clean_source in ("wechat", "weixin", "gzh")
        or clean_source.startswith(("wechat-", "wechat_", "weixin-", "weixin_", "gzh-", "gzh_"))
    ):
        return "wechat", (f"utm:{clean_source}" if clean_source else ref_host)
    if clean_source:
        if is_search_utm(clean_source):
            return "search", f"utm:{clean_source}"
        return "referral", f"utm:{clean_source}"
    if ref_host:
        if any(s in ref_host for s in SEARCH_HOSTS):
            return "search", ref_host
        return "referral", ref_host[:120]
    return "direct", ""
