"""开放平台模型、气象要素、场景预设与快捷坐标目录。"""
from __future__ import annotations

from typing import Any

MODELS: list[dict[str, Any]] = [
    {
        "id": "ecmwf_ifs025",
        "alias": "ifs",
        "name": "ECMWF IFS",
        "provider": "欧洲中期天气预报中心",
        "resolution": "0.25° (~25 km)",
        "max_days": 10,
        "update_cycle": "每 6 小时",
        "tag": "推荐 · 综合精度高",
        "description": "全球数值天气预报标杆模型，对中纬度锋面、风电功率与辐照度预报稳定性最佳。",
    },
    {
        "id": "ecmwf_aifs025_single",
        "alias": "aifs",
        "name": "ECMWF AIFS",
        "provider": "ECMWF AI 预报系统",
        "resolution": "0.25° (~25 km)",
        "max_days": 10,
        "update_cycle": "每 6 小时",
        "tag": "AI 大模型",
        "description": "ECMWF 人工智能气象大模型，对大尺度环流与中长期气温/风速趋势捕捉出色。",
    },
    {
        "id": "gfs_global",
        "alias": "gfs",
        "name": "NOAA GFS",
        "provider": "美国国家海洋和大气管理局",
        "resolution": "0.25° (~25 km)",
        "max_days": 14,
        "update_cycle": "每 6 小时",
        "tag": "长时效 14 天",
        "description": "覆盖长达 14 天预报时效，变量体系最完整，适合中长期趋势与多模型集成对照。",
    },
    {
        "id": "cma_grapes_global",
        "alias": "grapes",
        "name": "CMA GRAPES",
        "provider": "中国气象局",
        "resolution": "0.125° (~12.5 km)",
        "max_days": 10,
        "update_cycle": "每 6 小时",
        "tag": "高分辨率 0.125°",
        "description": "中国气象局全球同化预报系统，中国区域地形同化精细，分辨率达 0.125°。",
    },
]

MODEL_ALIAS_MAP: dict[str, str] = {
    "ecmwf_aifs025": "ecmwf_aifs025_single",
    "aifs_025": "ecmwf_aifs025_single",
    "ecmwf_aifs": "ecmwf_aifs025_single",
    "aifs025": "ecmwf_aifs025_single",
    "ecmwf_ifs": "ecmwf_ifs025",
    "ecmwf": "ecmwf_ifs025",
    "ifs025": "ecmwf_ifs025",
    "default": "ecmwf_ifs025",
    "best_match": "ecmwf_ifs025",
    "gfs025": "gfs_global",
    "gfs_seamless": "gfs_global",
    "noaa_gfs": "gfs_global",
    "cma_grapes": "cma_grapes_global",
    "grapes_global": "cma_grapes_global",
    "cma": "cma_grapes_global",
}
for _m in MODELS:
    MODEL_ALIAS_MAP[_m["id"]] = _m["id"]
    MODEL_ALIAS_MAP[_m["alias"]] = _m["id"]

ALLOWED_MODELS: set[str] = {m["id"] for m in MODELS}

VARIABLE_GROUPS: list[dict[str, Any]] = [
    {
        "id": "temperature",
        "label": "温度与湿度",
        "items": [
            {"id": "temperature_2m", "label": "2m 气温", "unit": "°C", "scene": "通用"},
            {"id": "relative_humidity_2m", "label": "2m 相对湿度", "unit": "%", "scene": "通用"},
            {"id": "dew_point_2m", "label": "2m 露点温度", "unit": "°C", "scene": "通用"},
            {"id": "apparent_temperature", "label": "体感温度", "unit": "°C", "scene": "通用"},
        ],
    },
    {
        "id": "wind",
        "label": "风场（风电核心）",
        "items": [
            {"id": "wind_speed_10m", "label": "10m 风速", "unit": "m/s", "scene": "通用"},
            {"id": "wind_direction_10m", "label": "10m 风向", "unit": "°", "scene": "通用"},
            {"id": "wind_speed_80m", "label": "80m 风速", "unit": "m/s", "scene": "风电"},
            {"id": "wind_speed_100m", "label": "100m 风速", "unit": "m/s", "scene": "风电"},
            {"id": "wind_direction_100m", "label": "100m 风向", "unit": "°", "scene": "风电"},
            {"id": "wind_gusts_10m", "label": "10m 阵风", "unit": "m/s", "scene": "极端"},
        ],
    },
    {
        "id": "radiation",
        "label": "辐射与云量（光伏核心）",
        "items": [
            {"id": "shortwave_radiation", "label": "总短波辐射 (GHI)", "unit": "W/m²", "scene": "光伏"},
            {"id": "direct_radiation", "label": "直接辐射 (DNI 水平)", "unit": "W/m²", "scene": "光伏"},
            {"id": "diffuse_radiation", "label": "散射辐射 (DHI)", "unit": "W/m²", "scene": "光伏"},
            {"id": "cloud_cover", "label": "总云量", "unit": "%", "scene": "光伏"},
            {"id": "cloud_cover_low", "label": "低云量", "unit": "%", "scene": "光伏"},
            {"id": "cloud_cover_mid", "label": "中云量", "unit": "%", "scene": "光伏"},
            {"id": "cloud_cover_high", "label": "高云量", "unit": "%", "scene": "光伏"},
        ],
    },
    {
        "id": "precip_pressure",
        "label": "降水与气压",
        "items": [
            {"id": "precipitation", "label": "降水量", "unit": "mm", "scene": "通用"},
            {"id": "rain", "label": "降雨量", "unit": "mm", "scene": "通用"},
            {"id": "snowfall", "label": "降雪量", "unit": "cm", "scene": "极端"},
            {"id": "pressure_msl", "label": "海平面气压", "unit": "hPa", "scene": "通用"},
            {"id": "surface_pressure", "label": "地表气压", "unit": "hPa", "scene": "风电"},
        ],
    },
]

VARIABLE_META: dict[str, dict[str, str]] = {
    item["id"]: {**item, "group": grp["label"]}
    for grp in VARIABLE_GROUPS
    for item in grp["items"]
}

ALLOWED_HOURLY: set[str] = set(VARIABLE_META.keys()) | {
    "weather_code",
    "visibility",
    "precipitation_probability",
    "uv_index",
    "is_day",
    "sunshine_duration",
    "wind_speed_120m",
    "wind_speed_180m",
    "wind_direction_80m",
    "wind_direction_120m",
    "wind_direction_180m",
    "direct_normal_irradiance",
    "global_tilted_irradiance",
    "temperature_80m",
    "temperature_100m",
    "soil_temperature_0cm",
    "evapotranspiration",
}

ALLOWED_DAILY: set[str] = {
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "apparent_temperature_max",
    "apparent_temperature_min",
    "precipitation_sum",
    "precipitation_probability_max",
    "rain_sum",
    "snowfall_sum",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "wind_direction_10m_dominant",
    "shortwave_radiation_sum",
    "uv_index_max",
    "daylight_duration",
    "sunshine_duration",
    "sunrise",
    "sunset",
}

PRESETS: dict[str, dict[str, Any]] = {
    "basic": {
        "id": "basic",
        "label": "常规气象",
        "description": "气温、湿度、10m 风速、降水与总云量",
        "hourly": ["temperature_2m", "relative_humidity_2m", "wind_speed_10m", "precipitation", "cloud_cover"],
        "default_models": ["ecmwf_ifs025"],
    },
    "wind_power": {
        "id": "wind_power",
        "label": "风电专项",
        "description": "100m / 80m / 10m 风速风向、阵风与气温",
        "hourly": ["wind_speed_100m", "wind_speed_80m", "wind_speed_10m", "wind_direction_100m", "wind_gusts_10m", "temperature_2m"],
        "default_models": ["ecmwf_ifs025", "gfs_global"],
    },
    "solar_power": {
        "id": "solar_power",
        "label": "光伏专项",
        "description": "总短波辐射、直接/散射辐射、总云量与 2m 气温",
        "hourly": ["shortwave_radiation", "direct_radiation", "diffuse_radiation", "cloud_cover", "temperature_2m"],
        "default_models": ["ecmwf_ifs025", "gfs_global"],
    },
    "extreme": {
        "id": "extreme",
        "label": "极端天气",
        "description": "强降水、10m 阵风、降雪、气压与气温突变",
        "hourly": ["precipitation", "wind_gusts_10m", "snowfall", "pressure_msl", "temperature_2m"],
        "default_models": ["ecmwf_ifs025", "gfs_global"],
    },
}

QUICK_LOCATIONS: list[dict[str, Any]] = [
    {"id": "nantong-solar", "name": "江苏南通 · 通州光伏", "latitude": 31.98, "longitude": 121.09, "tag": "光伏"},
    {"id": "zhangbei-wind", "name": "河北张北 · 风电示范站", "latitude": 41.16, "longitude": 114.70, "tag": "风电"},
    {"id": "jiuquan-wind", "name": "甘肃酒泉 · 新能源基地", "latitude": 39.74, "longitude": 98.52, "tag": "风电"},
    {"id": "ningxia-solar", "name": "宁夏中卫 · 沙漠光伏", "latitude": 37.50, "longitude": 105.19, "tag": "光伏"},
    {"id": "beijing", "name": "北京 · 市区", "latitude": 39.904, "longitude": 116.407, "tag": "城市"},
    {"id": "shanghai", "name": "上海 · 市区", "latitude": 31.230, "longitude": 121.474, "tag": "城市"},
    {"id": "nanjing", "name": "江苏南京 · 市区", "latitude": 32.060, "longitude": 118.797, "tag": "城市"},
    {"id": "guangzhou", "name": "广东广州 · 市区", "latitude": 23.129, "longitude": 113.264, "tag": "城市"},
]


def normalize_models(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return ["ecmwf_ifs025"]
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    result: list[str] = []
    for item in items:
        key = item.strip().lower()
        if not key:
            continue
        canonical = MODEL_ALIAS_MAP.get(key)
        if canonical and canonical not in result:
            result.append(canonical)
    return result or ["ecmwf_ifs025"]


def catalog_payload() -> dict[str, Any]:
    return {
        "models": MODELS,
        "variable_groups": VARIABLE_GROUPS,
        "presets": list(PRESETS.values()),
        "quick_locations": QUICK_LOCATIONS,
        "tiles": {
            "region": "east_asia",
            "bounds": [65.0, 0.0, 150.0, 60.0],
            "default_model": "ifs01",
            "models": ["ifs01", "grapes", "ifs025", "aifs", "nowcast", "himawari9"],
            "layers": [
                "precip_nowcast",
                "temperature",
                "wind",
                "wind_100m",
                "precipitation",
                "humidity",
                "pressure",
                "cloud",
                "radiation",
                "sat_truecolor",
                "sat_infrared",
            ],
            "catalog_endpoint": "/api/v1/meteo/tiles/catalog",
            "meta_endpoint": "/api/v1/meteo/tiles/meta",
            "tile_endpoint": "/api/v1/meteo/tiles/{model}/{layer}/{run}/{ts}/{z}/{x}/{y}.{ext}",
        },
    }
