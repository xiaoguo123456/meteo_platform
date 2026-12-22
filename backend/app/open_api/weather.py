"""商业级生活天气预报引擎（墨迹 / 和风风格：中文天气现象、风力风向、日出日落与生活指数）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .catalog import normalize_models
from .cities import resolve_location
from .service import OpenApiError, fetch_open_meteo_forecast
from .warnings import get_warnings_for_location

SHANGHAI_TZ = timezone(timedelta(hours=8))

# WMO 4677 天气现象编码 -> (中文描述, 白天图标, 夜间图标)
WMO_WEATHER_MAP: dict[int, tuple[str, str, str]] = {
    0: ("晴", "sunny", "clear_night"),
    1: ("晴间多云", "partly_cloudy", "partly_cloudy_night"),
    2: ("多云", "cloudy", "cloudy_night"),
    3: ("阴", "overcast", "overcast"),
    45: ("雾", "fog", "fog"),
    48: ("冻雾", "fog", "fog"),
    51: ("小毛毛雨", "drizzle", "drizzle"),
    53: ("毛毛雨", "drizzle", "drizzle"),
    55: ("浓毛毛雨", "drizzle", "drizzle"),
    56: ("轻冻雨", "freezing_rain", "freezing_rain"),
    57: ("冻雨", "freezing_rain", "freezing_rain"),
    61: ("小雨", "light_rain", "light_rain"),
    63: ("中雨", "moderate_rain", "moderate_rain"),
    65: ("大雨", "heavy_rain", "heavy_rain"),
    66: ("小冻雨", "freezing_rain", "freezing_rain"),
    67: ("大冻雨", "freezing_rain", "freezing_rain"),
    71: ("小雪", "light_snow", "light_snow"),
    73: ("中雪", "moderate_snow", "moderate_snow"),
    75: ("大雪", "heavy_snow", "heavy_snow"),
    77: ("米雪", "light_snow", "light_snow"),
    80: ("小阵雨", "shower", "shower"),
    81: ("阵雨", "shower", "shower"),
    82: ("强阵雨", "heavy_rain", "heavy_rain"),
    85: ("小阵雪", "snow_shower", "snow_shower"),
    86: ("大阵雪", "snow_shower", "snow_shower"),
    95: ("雷阵雨", "thunderstorm", "thunderstorm"),
    96: ("雷阵雨伴小冰雹", "thunderstorm_hail", "thunderstorm_hail"),
    99: ("雷阵雨伴冰雹", "thunderstorm_hail", "thunderstorm_hail"),
}

WIND_DIRS = ("北风", "东北风", "东风", "东南风", "南风", "西南风", "西风", "西北风")

# 蒲福风力等级表（m/s 上限）
BEAUFORT_THRESHOLDS = (
    (0.3, 0, "无风"),
    (1.6, 1, "1级"),
    (3.4, 2, "2级"),
    (5.5, 3, "3级"),
    (8.0, 4, "4级"),
    (10.8, 5, "5级"),
    (13.9, 6, "6级"),
    (17.2, 7, "7级"),
    (20.8, 8, "8级"),
    (24.5, 9, "9级"),
    (28.5, 10, "10级"),
    (32.7, 11, "11级"),
)


def decode_weather_code(code: int | float | None, is_day: bool = True) -> tuple[str, str]:
    if code is None:
        return ("未知", "unknown")
    c = int(round(float(code)))
    entry = WMO_WEATHER_MAP.get(c)
    if not entry:
        return ("多云", "cloudy")
    text, day_icon, night_icon = entry
    return (text, day_icon if is_day else night_icon)


def wind_deg_to_zh(deg: float | int | None) -> str:
    if deg is None:
        return "无持续风向"
    idx = int((float(deg) % 360.0 + 22.5) // 45) % 8
    return WIND_DIRS[idx]


def wind_ms_to_scale(speed_ms: float | int | None) -> tuple[int, str]:
    if speed_ms is None:
        return (0, "微风")
    v = max(0.0, float(speed_ms))
    for limit, level, label in BEAUFORT_THRESHOLDS:
        if v < limit:
            return (level, label)
    return (12, "12级以上")


def _short_hhmm(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    if "T" in iso_str:
        return iso_str.split("T", 1)[1][:5]
    return iso_str[:5]


def _is_daytime(time_str: str, sunrise_hhmm: str | None, sunset_hhmm: str | None) -> bool:
    hhmm = _short_hhmm(time_str) or "12:00"
    sr = sunrise_hhmm or "06:30"
    ss = sunset_hhmm or "18:30"
    return sr <= hhmm < ss


def _safe_round(val: Any, digits: int = 1) -> float | None:
    if val is None:
        return None
    try:
        return round(float(val), digits)
    except (TypeError, ValueError):
        return None


def _compute_indices(
    today_daily: dict[str, Any] | None,
    tomorrow_daily: dict[str, Any] | None,
    now_item: dict[str, Any],
    peak_radiation: float,
) -> list[dict[str, str]]:
    t_max = today_daily.get("temp_max") if today_daily else now_item.get("temp")
    t_min = today_daily.get("temp_min") if today_daily else now_item.get("temp")
    t_ref = ((t_max + t_min) / 2.0) if (t_max is not None and t_min is not None) else (now_item.get("temp") or 15.0)
    precip_today = (today_daily.get("precipitation") if today_daily else 0.0) or 0.0
    precip_tmr = (tomorrow_daily.get("precipitation") if tomorrow_daily else 0.0) or 0.0
    wind_max = (today_daily.get("wind_speed_max") if today_daily else now_item.get("wind_speed")) or 0.0

    # 1. 穿衣指数
    if t_ref >= 28:
        dress = ("炎热", "建议穿短袖、薄裙等清凉透气夏装，注意防暑。")
    elif t_ref >= 22:
        dress = ("热", "建议穿短袖、薄长裤或轻薄衬衫。")
    elif t_ref >= 16:
        dress = ("舒适", "建议穿长袖 T 恤、薄外套或休闲西装。")
    elif t_ref >= 10:
        dress = ("较凉", "早晚偏凉，建议穿风衣、卫衣或针织衫加外套。")
    elif t_ref >= 3:
        dress = ("较冷", "建议穿大衣、薄羽绒服或加绒外套保暖。")
    elif t_ref >= -5:
        dress = ("寒冷", "天气寒冷，建议穿厚羽绒服、棉服并注意防风。")
    else:
        dress = ("严寒", "严寒天气，请穿厚羽绒服、保暖内衣并配帽子手套。")

    # 2. 雨伞指数
    if precip_today >= 5.0:
        umb = ("必带雨具", f"今日预计降水 {precip_today:.1f} mm，出门请务必携带雨伞或雨衣。")
    elif precip_today >= 0.3:
        umb = ("建议带伞", f"今日有少量降水（约 {precip_today:.1f} mm），建议随身备伞。")
    else:
        umb = ("不带伞", "今日基本无降水，出门无需带伞。")

    # 3. 紫外线 / 防晒指数（基于日间峰值总短波辐射 W/m²）
    if peak_radiation >= 750:
        uv = ("很强", "日照强烈，外出请涂抹 SPF30+ 防晒霜并佩戴遮阳帽/墨镜。")
    elif peak_radiation >= 500:
        uv = ("强", "午间紫外线较强，户外活动建议做好防晒措施。")
    elif peak_radiation >= 260:
        uv = ("中等", "紫外线中等，长时间户外活动可适当防晒。")
    else:
        uv = ("弱", "紫外线较弱，无需特别防晒。")

    # 4. 户外运动指数
    if precip_today >= 3.0 or wind_max >= 10.8 or t_ref <= -8 or t_ref >= 35:
        sport = ("不适宜", "受降水、大风或极端气温影响，建议转为室内运动。")
    elif precip_today >= 0.3 or wind_max >= 7.5 or t_ref <= 0 or t_ref >= 30:
        sport = ("较适宜", "可进行适度户外活动，注意防风保暖或避开降水时段。")
    else:
        sport = ("适宜", "天气条件良好，非常适合跑步、骑行等户外运动。")

    # 5. 洗车指数
    if precip_today >= 0.5 or precip_tmr >= 1.0:
        car = ("不适宜", "今明两天预计有降水，洗车后容易变脏。")
    elif wind_max >= 9.0:
        car = ("较适宜", "风力偏大易起尘，洗车后注意停放防尘。")
    else:
        car = ("适宜", "今明两天天气平稳无雨，非常适合洗车。")

    return [
        {"id": "dressing", "name": "穿衣", "level": dress[0], "advice": dress[1]},
        {"id": "umbrella", "name": "带伞", "level": umb[0], "advice": umb[1]},
        {"id": "uv", "name": "防晒", "level": uv[0], "advice": uv[1]},
        {"id": "sport", "name": "运动", "level": sport[0], "advice": sport[1]},
        {"id": "car_wash", "name": "洗车", "level": car[0], "advice": car[1]},
    ]


async def fetch_city_weather(
    *,
    city: str | None = None,
    adcode: str | None = None,
    latitude: str | None = None,
    longitude: str | None = None,
    days: int = 7,
    hours: int = 24,
    model: str = "ecmwf_ifs025",
    timezone_name: str = "Asia/Shanghai",
) -> tuple[dict[str, Any], bool, str]:
    """
    商业级生活天气预报接口：
    一次返回 location + now（实时天气）+ daily（未来 1–14 天）+ hourly（未来 0–72 小时，0 表示省略逐时数组）+ indices（生活指数）。
    """
    if days < 1 or days > 14:
        raise OpenApiError(400, "参数 days 必须在 1 到 14 之间")
    if hours < 0 or hours > 72:
        raise OpenApiError(400, "参数 hours 必须在 0 到 72 之间")

    lat_s, lon_s, matched_city = resolve_location(
        latitude=latitude, longitude=longitude, city=city, adcode=adcode
    )

    # ECMWF IFS 最长 10 天；若请求 11-14 天且使用默认模型，自动切换至 GFS 保证全时段非空
    effective_model = normalize_models(model)[0]
    if days > 10 and effective_model in ("ecmwf_ifs025", "ecmwf_aifs025_single"):
        effective_model = "gfs_global"

    hourly_vars = [
        "temperature_2m",
        "apparent_temperature",
        "relative_humidity_2m",
        "weather_code",
        "wind_speed_10m",
        "wind_direction_10m",
        "precipitation",
        "cloud_cover",
        "surface_pressure",
        "shortwave_radiation",
    ]
    daily_vars = [
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_sum",
        "wind_speed_10m_max",
        "wind_gusts_10m_max",
        "sunrise",
        "sunset",
    ]

    raw, cache_hit, summary = await fetch_open_meteo_forecast(
        latitude=lat_s,
        longitude=lon_s,
        hourly=",".join(hourly_vars),
        daily=",".join(daily_vars),
        models=effective_model,
        forecast_days=days,
        timezone_name=timezone_name,
        wind_speed_unit="ms",
    )
    if isinstance(raw, list):
        raise OpenApiError(400, "城市天气接口仅支持单个坐标点查询")

    hourly_block: dict[str, list[Any]] = raw.get("hourly") or {}
    daily_block: dict[str, list[Any]] = raw.get("daily") or {}
    h_times: list[str] = hourly_block.get("time") or []
    d_times: list[str] = daily_block.get("time") or []

    # 建立每日日出/日落与主导风向索引
    sun_by_day: dict[str, tuple[str | None, str | None]] = {}
    sunrises = daily_block.get("sunrise") or []
    sunsets = daily_block.get("sunset") or []
    for i, d in enumerate(d_times):
        sr = _short_hhmm(sunrises[i] if i < len(sunrises) else None)
        ss = _short_hhmm(sunsets[i] if i < len(sunsets) else None)
        sun_by_day[d] = (sr, ss)

    # 定位当前小时索引（Asia/Shanghai）
    now_cn = datetime.now(SHANGHAI_TZ)
    now_hour_key = now_cn.strftime("%Y-%m-%dT%H:00")
    now_idx = 0
    for i, t in enumerate(h_times):
        if t >= now_hour_key:
            now_idx = i
            break
    else:
        now_idx = max(0, len(h_times) - 1)

    def _h(field: str, idx: int) -> Any:
        arr = hourly_block.get(field)
        if not arr or idx >= len(arr):
            return None
        return arr[idx]

    def _build_hour(idx: int) -> dict[str, Any]:
        t = h_times[idx]
        day_part = t[:10]
        sr, ss = sun_by_day.get(day_part, (None, None))
        is_day = _is_daytime(t, sr, ss)
        wc = _h("weather_code", idx)
        text, icon = decode_weather_code(wc, is_day=is_day)
        ws = _safe_round(_h("wind_speed_10m", idx), 1)
        wdeg = _safe_round(_h("wind_direction_10m", idx), 0)
        scale_num, scale_label = wind_ms_to_scale(ws)
        return {
            "time": t,
            "temp": _safe_round(_h("temperature_2m", idx), 1),
            "feels_like": _safe_round(_h("apparent_temperature", idx), 1),
            "text": text,
            "icon": icon,
            "weather_code": int(round(float(wc))) if wc is not None else None,
            "is_day": is_day,
            "humidity": _safe_round(_h("relative_humidity_2m", idx), 0),
            "wind_speed": ws,
            "wind_deg": int(wdeg) if wdeg is not None else None,
            "wind_dir": wind_deg_to_zh(wdeg),
            "wind_scale_num": scale_num,
            "wind_scale": scale_label,
            "pressure": _safe_round(_h("surface_pressure", idx), 1),
            "cloud": _safe_round(_h("cloud_cover", idx), 0),
            "precipitation": _safe_round(_h("precipitation", idx), 2),
        }

    now_item = _build_hour(now_idx) if h_times else {}
    hourly_out = [_build_hour(i) for i in range(now_idx, min(len(h_times), now_idx + hours))] if hours > 0 else []

    # 按天汇总每日本地代表风向与日间峰值辐射
    day_wind_deg: dict[str, list[float]] = {}
    day_peak_rad: dict[str, float] = {}
    for i, t in enumerate(h_times):
        d = t[:10]
        wd = _h("wind_direction_10m", i)
        if wd is not None:
            day_wind_deg.setdefault(d, []).append(float(wd))
        rad = _h("shortwave_radiation", i)
        if rad is not None:
            day_peak_rad[d] = max(day_peak_rad.get(d, 0.0), float(rad))

    daily_out: list[dict[str, Any]] = []
    for i, d in enumerate(d_times[:days]):
        def _d(field: str) -> Any:
            arr = daily_block.get(field)
            return arr[i] if arr and i < len(arr) else None

        wc = _d("weather_code")
        text, icon = decode_weather_code(wc, is_day=True)
        ws_max = _safe_round(_d("wind_speed_10m_max"), 1)
        wg_max = _safe_round(_d("wind_gusts_10m_max"), 1)
        scale_num, scale_label = wind_ms_to_scale(ws_max)
        degs = day_wind_deg.get(d) or []
        rep_deg = degs[len(degs) // 2] if degs else None
        sr, ss = sun_by_day.get(d, (None, None))
        daily_out.append(
            {
                "date": d,
                "text": text,
                "icon": icon,
                "weather_code": int(round(float(wc))) if wc is not None else None,
                "temp_max": _safe_round(_d("temperature_2m_max"), 1),
                "temp_min": _safe_round(_d("temperature_2m_min"), 1),
                "precipitation": _safe_round(_d("precipitation_sum"), 2),
                "wind_speed_max": ws_max,
                "wind_gusts_max": wg_max,
                "wind_scale_num": scale_num,
                "wind_scale": scale_label,
                "wind_dir": wind_deg_to_zh(rep_deg),
                "sunrise": sr,
                "sunset": ss,
            }
        )

    today_str = now_cn.strftime("%Y-%m-%d")
    today_daily = next((x for x in daily_out if x["date"] == today_str), daily_out[0] if daily_out else None)
    tmr_daily = daily_out[1] if len(daily_out) > 1 else None
    peak_rad = day_peak_rad.get(today_str, day_peak_rad.get(d_times[0], 0.0) if d_times else 0.0)

    location = (
        {
            **matched_city,
            "elevation": raw.get("elevation"),
        }
        if matched_city
        else {
            "id": None,
            "adcode": None,
            "name": f"{float(lat_s):.2f}, {float(lon_s):.2f}",
            "city": None,
            "province": None,
            "country": None,
            "pinyin": None,
            "display_name": f"{float(lat_s):.2f}°N, {float(lon_s):.2f}°E",
            "latitude": raw.get("latitude", float(lat_s)),
            "longitude": raw.get("longitude", float(lon_s)),
            "elevation": raw.get("elevation"),
            "timezone": raw.get("timezone", timezone_name),
        }
    )

    try:
        active_warnings = await get_warnings_for_location(
            matched_city=matched_city,
            latitude=float(lat_s),
            longitude=float(lon_s),
            include_detail=True,
            max_items=5,
        )
    except Exception:
        active_warnings = []

    result = {
        "location": location,
        "model": effective_model,
        "updated_at": now_item.get("time") or now_hour_key,
        "now": now_item,
        "warnings": active_warnings,
        "daily": daily_out,
        "hourly": hourly_out,
        "indices": _compute_indices(today_daily, tmr_daily, now_item, peak_rad),
    }

    loc_summary = matched_city["name"] if matched_city else summary
    return result, cache_hit, f"{loc_summary} weather {days}d/{hours}h"
