"""东亚（含中国）高分辨率气象瓦片渲染与元数据引擎。

核心能力：
1. 覆盖范围统一收敛至东亚（65°E–150°E, 0°N–60°N），超出范围的 XYZ 瓦片直接返回 None（HTTP 204）；
2. 多源预报统一接入：默认旗舰源 ECMWF IFS 0.1° (~9 km 东亚专享)、CMA GRAPES 0.125° (~13 km)、
   ECMWF IFS 0.25°、ECMWF AIFS 0.25° (15 天 AI) 以及葵花-9 号 10 分钟实况卫星云图；
3. 支持双模输出：
   - mode=visual：WebP / PNG 彩色渲染叠加图层（256×256 RGBA，降水/云量/辐射自带透明底图语义）；
   - mode=data：无损 PNG 数值编码瓦片（标量 16-bit RG 线性量化，风场 8-bit RGB=u/v/speed），
     配合响应头 X-Data-* 支持前端 WebGL 粒子风场与任意点击读数；
4. 严格内存护栏：仅缓存东亚子切片（有界 64 MB LRU）+ 单飞锁防止并发冷启动雪崩。
"""
from __future__ import annotations

import io
import math
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np
from PIL import Image

from .. import ecmwf_ifs01_ea, forecast_cache, precip_nowcast, satellite_service
from ..spatial_provider import MODEL_GRIDS, SpatialDataError, model_fields

# 东亚统一覆盖范围（西、南、东、北，WGS-84 / EPSG:4326）
EAST_ASIA_WEST = 65.0
EAST_ASIA_SOUTH = 0.0
EAST_ASIA_EAST = 150.0
EAST_ASIA_NORTH = 60.0
EAST_ASIA_BBOX: tuple[float, float, float, float] = (
    EAST_ASIA_WEST,
    EAST_ASIA_SOUTH,
    EAST_ASIA_EAST,
    EAST_ASIA_NORTH,
)

TILE_SIZE = 256
MIN_ZOOM = 0
MAX_ZOOM = 8
SATELLITE_MAX_ZOOM = 6

# 有界内存缓存（东亚 float32 子切片单帧仅 0.3–2.0 MB，64 MB 可缓存 30+ 完整东亚时次）
_FIELD_CACHE_LIMIT = max(16, min(192, int(os.getenv("TILE_FIELD_CACHE_MB", "64")))) * 1024 * 1024
_FIELD_CACHE: OrderedDict[tuple[str, str, str, str], tuple[dict[str, np.ndarray], dict[str, Any], int]] = OrderedDict()
_FIELD_CACHE_BYTES = 0
_FIELD_CACHE_LOCK = threading.Lock()
_INFLIGHT_LOCKS: dict[tuple[str, str, str, str], threading.Lock] = {}

_SAT_IMG_CACHE: OrderedDict[tuple[str, str], Image.Image] = OrderedDict()
_SAT_IMG_CACHE_MAX = 2
_SAT_IMG_LOCK = threading.Lock()


class TileApiError(Exception):
    """瓦片接口可控业务错误（含 HTTP 状态码）。"""

    def __init__(self, status_code: int, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.retry_after = retry_after


@dataclass(frozen=True)
class TileResult:
    body: bytes
    content_type: str
    headers: dict[str, str]
    pinned: bool


# ── 模型注册表 ────────────────────────────────────────────────────────────────────

TILE_MODELS: dict[str, dict[str, Any]] = {
    "ifs01": {
        "id": "ifs01",
        "name": "ECMWF IFS 9km（东亚高清）",
        "provider": "ECMWF Open Data",
        "license": "CC-BY-4.0",
        "resolution": "0.1° (~9 km)",
        "step_hours": 3,
        "horizon_days": 6,
        "update_cycle": "每 6 小时（00/06/12/18 UTC）",
        "kind": "forecast",
        "default": True,
        "max_zoom": MAX_ZOOM,
        "layers": ["temperature", "wind", "wind_100m", "precipitation", "humidity", "pressure", "cloud", "radiation"],
        "description": "ECMWF 官方 0.1° 高分辨率全球模式东亚精裁版，兼顾 9 km 空间精细度与 100m 风电/光伏辐射要素。",
    },
    "grapes": {
        "id": "grapes",
        "name": "CMA GRAPES 13km",
        "provider": "中国气象局（Open-Meteo S3）",
        "license": "CC-BY-4.0",
        "resolution": "0.125° (~13 km)",
        "step_hours": 3,
        "horizon_days": 5,
        "update_cycle": "每 6 小时",
        "kind": "forecast",
        "default": False,
        "max_zoom": MAX_ZOOM,
        "layers": ["temperature", "wind", "precipitation", "humidity", "pressure", "cloud"],
        "description": "中国气象局全球同化预报系统，中国区域地形同化与局地温湿细节表现出色。",
    },
    "ifs025": {
        "id": "ifs025",
        "name": "ECMWF IFS 25km",
        "provider": "ECMWF（Open-Meteo S3）",
        "license": "CC-BY-4.0",
        "resolution": "0.25° (~25 km)",
        "step_hours": 3,
        "horizon_days": 6,
        "update_cycle": "每 6 小时",
        "kind": "forecast",
        "default": False,
        "max_zoom": 7,
        "layers": ["temperature", "wind", "precipitation", "humidity", "pressure", "cloud"],
        "description": "欧洲中心 0.25° 标准预报场，大尺度环流与海平面气压场平滑稳定。",
    },
    "aifs": {
        "id": "aifs",
        "name": "ECMWF AIFS（AI 15天）",
        "provider": "ECMWF AI（Open-Meteo S3）",
        "license": "CC-BY-4.0",
        "resolution": "0.25° (~25 km)",
        "step_hours": 6,
        "horizon_days": 15,
        "update_cycle": "每 6 小时",
        "kind": "forecast",
        "default": False,
        "max_zoom": 7,
        "layers": ["temperature", "wind", "precipitation", "humidity", "pressure", "cloud"],
        "description": "ECMWF 人工智能气象大模型，覆盖长达 15 天中长期趋势，适合与物理模式交叉比对。",
    },
    "nowcast": {
        "id": "nowcast",
        "name": "短临降水融合（4km / 56h）",
        "provider": "NOAA RRQPE + 晴川光流 + ECMWF IFS 9km",
        "license": "NOAA Open Data / CC-BY-4.0",
        "resolution": "0.04° (~4 km，2h 后平滑融合 9 km)",
        "step_hours": 0,
        "horizon_days": 2,
        "update_cycle": "每 10 分钟（过去 2h + 未来 54h）",
        "kind": "nowcast",
        "default": False,
        "max_zoom": MAX_ZOOM,
        "layers": ["precip_nowcast"],
        "description": "NOAA 静止卫星全球降水实况叠加金字塔光流 5 分钟外推，并与东亚 9 km 数值预报无缝融合至 56 小时。",
    },
    "himawari9": {
        "id": "himawari9",
        "name": "葵花-9 号卫星实况",
        "provider": "日本气象厅 JMA Himawari-9",
        "license": "JMA Public Data",
        "resolution": "原生 Web Mercator（10 分钟实况）",
        "step_hours": 0,
        "horizon_days": 0,
        "update_cycle": "每 10 分钟（近 6 小时滚动）",
        "kind": "observation",
        "default": False,
        "max_zoom": SATELLITE_MAX_ZOOM,
        "layers": ["sat_truecolor", "sat_infrared"],
        "description": "静止气象卫星葵花-9 号全圆盘实况云图，提供真彩色可见光与 B13 红外亮温双通道。",
    },
}

TILE_MODEL_ALIASES: dict[str, str] = {
    "ifs01": "ifs01",
    "ecmwf_ifs01": "ifs01",
    "ecmwf_9km": "ifs01",
    "ifs9km": "ifs01",
    "ifs_9km": "ifs01",
    "grapes": "grapes",
    "cma_grapes": "grapes",
    "cma_grapes_global": "grapes",
    "ifs025": "ifs025",
    "ifs": "ifs025",
    "ecmwf_ifs025": "ifs025",
    "aifs": "aifs",
    "ecmwf_aifs025": "aifs",
    "ecmwf_aifs025_single": "aifs",
    "nowcast": "nowcast",
    "precip_nowcast": "nowcast",
    "rain_nowcast": "nowcast",
    "rrqpe": "nowcast",
    "himawari9": "himawari9",
    "himawari": "himawari9",
    "satellite": "himawari9",
}

_FORECAST_CACHE_MODEL_MAP: dict[str, str] = {
    "grapes": "grapes",
    "ifs025": "ifs",
    "aifs": "aifs",
}

_SATELLITE_PRODUCT_MAP: dict[str, str] = {
    "sat_truecolor": "truecolor",
    "sat_infrared": "infrared",
}


# ── 图层规格与色带定义（与平台 windMath.ts 保持一致） ─────────────────────────────

# stops 格式：(value, r, g, b, alpha)
TILE_LAYERS: dict[str, dict[str, Any]] = {
    "temperature": {
        "id": "temperature",
        "label": "2m 气温",
        "group": "常规气象",
        "unit": "°C",
        "level": "2m",
        "kind": "scalar",
        "min": -40.0,
        "max": 40.0,
        "data_min": -60.0,
        "data_max": 60.0,
        "stops": [
            [-40, 75, 54, 160, 220],
            [-20, 53, 130, 204, 215],
            [0, 172, 222, 218, 210],
            [20, 248, 207, 103, 215],
            [40, 191, 49, 54, 225],
        ],
    },
    "wind": {
        "id": "wind",
        "label": "10m 风速",
        "group": "风场",
        "unit": "m/s",
        "level": "10m",
        "kind": "vector",
        "min": 0.0,
        "max": 50.0,
        "data_min": -60.0,
        "data_max": 60.0,
        "stops": [
            [0, 32, 20, 110, 145],
            [3, 27, 39, 145, 185],
            [7, 21, 90, 132, 205],
            [12, 24, 137, 105, 215],
            [18, 83, 163, 63, 220],
            [25, 185, 179, 46, 228],
            [35, 212, 86, 37, 235],
            [50, 145, 29, 95, 242],
        ],
    },
    "wind_100m": {
        "id": "wind_100m",
        "label": "100m 轮毂风速",
        "group": "新能源专项",
        "unit": "m/s",
        "level": "100m",
        "kind": "vector",
        "min": 0.0,
        "max": 40.0,
        "data_min": -60.0,
        "data_max": 60.0,
        "stops": [
            [0, 32, 20, 110, 145],
            [3, 27, 39, 145, 185],
            [7, 21, 90, 132, 205],
            [11, 24, 137, 105, 215],
            [16, 83, 163, 63, 220],
            [22, 185, 179, 46, 228],
            [30, 212, 86, 37, 235],
            [40, 145, 29, 95, 242],
        ],
    },
    "precipitation": {
        "id": "precipitation",
        "label": "时段降水",
        "group": "降水与云量",
        "unit": "mm",
        "level": "地面 · 3h 累计",
        "kind": "scalar",
        "min": 0.0,
        "max": 50.0,
        "data_min": 0.0,
        "data_max": 200.0,
        "transparent_below": 0.1,
        "stops": [
            [0.0, 232, 240, 239, 0],
            [0.1, 180, 232, 218, 95],
            [1.0, 143, 214, 198, 170],
            [5.0, 62, 169, 177, 205],
            [10.0, 65, 112, 186, 222],
            [25.0, 123, 66, 166, 235],
            [50.0, 182, 47, 93, 245],
        ],
    },
    "precip_nowcast": {
        "id": "precip_nowcast",
        "label": "短临降水",
        "group": "降水与云量",
        "unit": "mm/h",
        "level": "地面 · 4km 瞬时降水率",
        "kind": "scalar",
        "min": 0.0,
        "max": 50.0,
        "data_min": 0.0,
        "data_max": 200.0,
        "transparent_below": 0.1,
        "stops": [
            [0.0, 160, 216, 255, 0],
            [0.1, 134, 212, 252, 115],
            [0.5, 64, 196, 152, 175],
            [2.0, 110, 208, 76, 205],
            [5.0, 245, 212, 62, 220],
            [12.0, 245, 138, 42, 232],
            [25.0, 228, 56, 56, 240],
            [50.0, 168, 48, 186, 248],
        ],
    },
    "humidity": {
        "id": "humidity",
        "label": "2m 相对湿度",
        "group": "常规气象",
        "unit": "%",
        "level": "2m",
        "kind": "scalar",
        "min": 0.0,
        "max": 100.0,
        "data_min": 0.0,
        "data_max": 100.0,
        "stops": [
            [0, 231, 217, 177, 195],
            [25, 201, 218, 178, 200],
            [50, 111, 191, 166, 205],
            [75, 44, 143, 160, 212],
            [100, 46, 68, 135, 220],
        ],
    },
    "pressure": {
        "id": "pressure",
        "label": "海平面气压",
        "group": "常规气象",
        "unit": "hPa",
        "level": "海平面",
        "kind": "scalar",
        "min": 960.0,
        "max": 1040.0,
        "data_min": 880.0,
        "data_max": 1080.0,
        "stops": [
            [960, 81, 63, 163, 210],
            [980, 56, 140, 197, 205],
            [1000, 159, 216, 200, 200],
            [1020, 246, 212, 121, 205],
            [1040, 199, 74, 49, 215],
        ],
    },
    "cloud": {
        "id": "cloud",
        "label": "总云量",
        "group": "降水与云量",
        "unit": "%",
        "level": "整层",
        "kind": "scalar",
        "min": 0.0,
        "max": 100.0,
        "data_min": 0.0,
        "data_max": 100.0,
        "transparent_below": 2.0,
        "stops": [
            [0, 220, 232, 244, 0],
            [25, 226, 236, 246, 65],
            [50, 236, 242, 248, 125],
            [75, 245, 248, 252, 180],
            [100, 255, 255, 255, 225],
        ],
    },
    "radiation": {
        "id": "radiation",
        "label": "太阳短波辐射 (GHI)",
        "group": "新能源专项",
        "unit": "W/m²",
        "level": "地面 · 3h 平均",
        "kind": "scalar",
        "min": 0.0,
        "max": 1100.0,
        "data_min": 0.0,
        "data_max": 1400.0,
        "transparent_below": 5.0,
        "stops": [
            [0, 30, 35, 65, 0],
            [5, 64, 72, 130, 75],
            [150, 217, 136, 48, 165],
            [400, 246, 178, 56, 200],
            [750, 254, 224, 96, 220],
            [1100, 255, 250, 210, 235],
        ],
    },
    "sat_truecolor": {
        "id": "sat_truecolor",
        "label": "葵花-9 真彩色云图",
        "group": "卫星实况",
        "unit": "RGB",
        "level": "静止卫星观测",
        "kind": "satellite",
        "min": 0.0,
        "max": 255.0,
        "stops": [],
    },
    "sat_infrared": {
        "id": "sat_infrared",
        "label": "葵花-9 红外云图 (B13)",
        "group": "卫星实况",
        "unit": "TBB",
        "level": "10.4 μm 红外通道",
        "kind": "satellite",
        "min": 0.0,
        "max": 255.0,
        "stops": [],
    },
}


def _build_lut(layer_spec: dict[str, Any], size: int = 1024) -> np.ndarray | None:
    stops = layer_spec.get("stops")
    if not stops:
        return None
    vmin = float(layer_spec["min"])
    vmax = float(layer_spec["max"])
    xs = np.linspace(vmin, vmax, size, dtype=np.float32)
    stop_vals = np.array([s[0] for s in stops], dtype=np.float32)
    lut = np.empty((size, 4), dtype=np.uint8)
    for ch in range(4):
        ch_vals = np.array([s[ch + 1] for s in stops], dtype=np.float32)
        lut[:, ch] = np.clip(np.rint(np.interp(xs, stop_vals, ch_vals)), 0, 255).astype(np.uint8)
    return lut


_LAYER_LUTS: dict[str, np.ndarray | None] = {lid: _build_lut(spec) for lid, spec in TILE_LAYERS.items()}


# ── 模型/图层校验与状态发现 ───────────────────────────────────────────────────────

def _model_runtime_status(model_id: str) -> dict[str, Any]:
    if model_id == "ifs01":
        return ecmwf_ifs01_ea.read_status()
    if model_id == "nowcast":
        return precip_nowcast.read_status()
    if model_id in _FORECAST_CACHE_MODEL_MAP:
        return forecast_cache.read_status(_FORECAST_CACHE_MODEL_MAP[model_id])
    if model_id == "himawari9":
        tc = satellite_service.catalog("truecolor")
        ir = satellite_service.catalog("infrared")
        times = ir.get("times") or tc.get("times") or []
        return {
            "model": "himawari9",
            "run_time": times[-1] if times else None,
            "key": "live",
            "times": times,
            "state": "ready" if times else "syncing",
            "products": {
                "sat_truecolor": tc.get("times") or [],
                "sat_infrared": ir.get("times") or [],
            },
        }
    raise TileApiError(400, f"不支持的瓦片数据源：{model_id}")


def resolve_tile_model(raw_model: str | None, layer: str | None = None) -> str:
    """规范化数据源名称；支持 auto/default 自动择优（优先 ifs01，冷启动期间平滑回退 grapes/ifs025）。"""
    if layer in _SATELLITE_PRODUCT_MAP:
        if raw_model and raw_model.strip().lower() not in ("", "auto", "default", "himawari9", "himawari", "satellite"):
            raise TileApiError(400, f"卫星实况图层 {layer} 仅支持数据源 himawari9")
        return "himawari9"

    if (layer or "").strip().lower() == "precip_nowcast":
        if raw_model and raw_model.strip().lower() not in ("", "auto", "default", "nowcast", "precip_nowcast", "rain_nowcast", "rrqpe"):
            raise TileApiError(400, "短临降水图层 precip_nowcast 仅支持数据源 nowcast")
        return "nowcast"

    clean = (raw_model or "auto").strip().lower()
    if clean in ("", "auto", "default"):
        # 优先 ECMWF 0.1° 东亚；若首次部署尚在冷启动同步中，自动回退已就绪的高清本地源
        candidates = ("ifs01", "grapes", "ifs025", "aifs")
        for cid in candidates:
            if layer and layer not in TILE_MODELS[cid]["layers"]:
                continue
            st = _model_runtime_status(cid)
            if st.get("times"):
                return cid
        return "ifs01"

    canonical = TILE_MODEL_ALIASES.get(clean)
    if not canonical or canonical not in TILE_MODELS:
        allowed = ", ".join(TILE_MODELS.keys())
        raise TileApiError(400, f"不支持的瓦片数据源 '{raw_model}'，可选：{allowed}")
    return canonical


def validate_layer_for_model(model_id: str, layer: str) -> dict[str, Any]:
    lid = (layer or "").strip().lower()
    if lid not in TILE_LAYERS:
        allowed = ", ".join(TILE_LAYERS.keys())
        raise TileApiError(400, f"不支持的气象图层 '{layer}'，可选：{allowed}")
    spec = TILE_MODELS[model_id]
    if lid not in spec["layers"]:
        supported_models = [m for m, info in TILE_MODELS.items() if lid in info["layers"]]
        raise TileApiError(
            400,
            f"数据源 {model_id} 不提供图层 '{lid}'，支持该图层的数据源：{', '.join(supported_models)}",
        )
    return TILE_LAYERS[lid]


def build_legend_payload(layer: str) -> dict[str, Any]:
    lid = (layer or "").strip().lower()
    spec = TILE_LAYERS.get(lid)
    if not spec:
        raise TileApiError(404, f"未找到图层 '{layer}' 的图例配置")
    payload: dict[str, Any] = {
        "layer": lid,
        "label": spec["label"],
        "group": spec["group"],
        "unit": spec["unit"],
        "level": spec["level"],
        "kind": spec["kind"],
        "min": spec["min"],
        "max": spec["max"],
        "supported_models": [m for m, info in TILE_MODELS.items() if lid in info["layers"]],
        "stops": [
            {"value": s[0], "rgba": [s[1], s[2], s[3], s[4]], "hex": f"#{s[1]:02x}{s[2]:02x}{s[3]:02x}"}
            for s in spec.get("stops") or []
        ],
    }
    if spec["kind"] == "scalar":
        payload["data_mode"] = {
            "encoding": "rg16-linear",
            "format": "png",
            "min": spec["data_min"],
            "max": spec["data_max"],
            "formula": "value = min + ((R * 256 + G) / 65535.0) * (max - min) (A == 0 表示缺测或范围外)",
        }
    elif spec["kind"] == "vector":
        payload["data_mode"] = {
            "encoding": "uv8-linear",
            "format": "png",
            "min": spec["data_min"],
            "max": spec["data_max"],
            "formula": "u = min + (R / 255.0) * (max - min); v = min + (G / 255.0) * (max - min); speed = (B / 255.0) * max",
        }
    return payload


def build_tiles_catalog(origin: str) -> dict[str, Any]:
    """返回东亚气象瓦片能力总览，供文档中心与第三方客户端自动发现。"""
    default_model = resolve_tile_model("auto")
    models_out: list[dict[str, Any]] = []
    for mid, info in TILE_MODELS.items():
        st = _model_runtime_status(mid)
        times = st.get("times") or []
        models_out.append(
            {
                "id": mid,
                "name": info["name"],
                "provider": info["provider"],
                "license": info["license"],
                "resolution": info["resolution"],
                "step_hours": info["step_hours"],
                "horizon_days": info["horizon_days"],
                "update_cycle": info["update_cycle"],
                "kind": info["kind"],
                "is_default": mid == default_model,
                "max_zoom": info["max_zoom"],
                "layers": info["layers"],
                "description": info["description"],
                "state": st.get("state") or ("ready" if times else "syncing"),
                "run_time": st.get("run_time"),
                "run_key": st.get("key"),
                "frame_count": len(times),
            }
        )

    layers_out = [build_legend_payload(lid) for lid in TILE_LAYERS]
    return {
        "service": "qingchuan-weather-tiles",
        "region": "east_asia",
        "region_label": "东亚（含中国、南海诸岛、日韩及西太台风区）",
        "crs": "EPSG:3857",
        "bounds": {
            "west": EAST_ASIA_WEST,
            "south": EAST_ASIA_SOUTH,
            "east": EAST_ASIA_EAST,
            "north": EAST_ASIA_NORTH,
            "bbox": list(EAST_ASIA_BBOX),
        },
        "tile_size": TILE_SIZE,
        "min_zoom": MIN_ZOOM,
        "max_zoom": MAX_ZOOM,
        "formats": ["webp", "png"],
        "modes": ["visual", "data"],
        "default_model": default_model,
        "out_of_bounds_status": 204,
        "url_templates": {
            "authenticated": f"{origin}/api/v1/meteo/tiles/{{model}}/{{layer}}/{{run}}/{{ts}}/{{z}}/{{x}}/{{y}}.webp?apikey={{YOUR_API_KEY}}",
            "meta": f"{origin}/api/v1/meteo/tiles/meta?model={{model}}&layer={{layer}}&apikey={{YOUR_API_KEY}}",
            "legend": f"{origin}/api/v1/meteo/tiles/legend/{{layer}}?apikey={{YOUR_API_KEY}}",
            "playground": f"{origin}/api/open-api/playground/tiles/{{model}}/{{layer}}/{{run}}/{{ts}}/{{z}}/{{x}}/{{y}}.webp",
        },
        "models": models_out,
        "layers": layers_out,
    }


def _format_ts_token(valid_time: str) -> str:
    """将 ISO 时刻编码为无冒号的 URL 友好 Token（如 2026-12-31T03:00Z -> 20261231T0300Z）。"""
    clean = valid_time.strip()
    if len(clean) == 14 and clean.isdigit():
        return clean
    return clean.replace("-", "").replace(":", "")


def _resolve_ts_from_list(raw_ts: str, times: list[str]) -> tuple[str, bool]:
    """将 URL 里的 ts（支持 latest、紧凑 20261231T0300Z 或完整 ISO）映射为内部标准时刻。"""
    if not times:
        raise TileApiError(503, "当前数据源暂无已就绪的预报或观测时刻，请稍候重试", retry_after=30)
    clean = (raw_ts or "latest").strip()
    if clean.lower() == "latest":
        return times[-1] if len(times[0]) == 14 and times[0].isdigit() else times[0], False
    if clean in times:
        return clean, True
    norm = clean.replace("-", "").replace(":", "").upper()
    if not norm.endswith("Z") and len(norm) == 13 and "T" in norm:
        norm += "Z"
    for item in times:
        if _format_ts_token(item).upper() == norm:
            return item, True
    raise TileApiError(404, f"请求的时刻 '{raw_ts}' 不属于当前批次，请重新请求 /tiles/meta 获取最新时间轴")


def _parse_utc_iso(iso_str: str) -> datetime | None:
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _pick_default_forecast_ts(
    timeline: list[dict[str, str]],
    layer_id: str,
    now_utc: datetime | None = None,
) -> str:
    """为预报瓦片选择最贴近当前时刻的默认帧；短波辐射遇东亚夜间自动定位至最近白昼正午帧。"""
    if not timeline:
        return ""
    now = now_utc or datetime.now(timezone.utc)
    parsed: list[tuple[dict[str, str], datetime]] = []
    for item in timeline:
        dt = _parse_utc_iso(item.get("iso", ""))
        if dt is not None:
            parsed.append((item, dt))
    if not parsed:
        return timeline[0]["ts"]

    nearest_item, nearest_dt = min(parsed, key=lambda pair: abs((pair[1] - now).total_seconds()))
    if layer_id == "radiation":
        # 3h 平均辐射：03Z (08-11 CST) / 06Z (11-14 CST) / 09Z (14-17 CST) 为东亚有效日照时段
        if nearest_dt.hour not in (3, 6, 9):
            daytime = [pair for pair in parsed if pair[1].hour in (3, 6)]
            if daytime:
                day_item, _ = min(daytime, key=lambda pair: abs((pair[1] - now).total_seconds()))
                return day_item["ts"]
    return nearest_item["ts"]


def build_tiles_meta(origin: str, model: str | None, layer: str) -> dict[str, Any]:
    """单次返回指定 (model, layer) 的最新起报批次、可用时间轴、瓦片模板与图例。"""
    resolved_model = resolve_tile_model(model, layer)
    layer_spec = validate_layer_for_model(resolved_model, layer)
    model_info = TILE_MODELS[resolved_model]

    if resolved_model == "himawari9":
        product = _SATELLITE_PRODUCT_MAP[layer_spec["id"]]
        sat_cat = satellite_service.catalog(product)
        times = list(sat_cat.get("times") or [])
        if not times:
            raise TileApiError(503, "葵花-9 卫星实况影像正在同步中，请稍候重试", retry_after=30)
        run_key = "live"
        latest_token = times[-1]
        timeline = [{"ts": t, "iso": f"{t[0:4]}-{t[4:6]}-{t[6:8]}T{t[8:10]}:{t[10:12]}:{t[12:14]}Z"} for t in times]
        run_time = timeline[-1]["iso"]
    elif resolved_model == "nowcast":
        st = _model_runtime_status("nowcast")
        times = list(st.get("times") or [])
        if not times or not st.get("key"):
            raise TileApiError(503, "短临降水数据正在后台同步中，请稍候重试", retry_after=30)
        run_key = str(st["key"])
        run_time = str(st.get("run_time") or "")
        phases = st.get("phases") or {}
        timeline = [{"ts": _format_ts_token(t), "iso": t, "phase": phases.get(t, "nowcast")} for t in times]
        obs_iso = str(st.get("obs_time") or "")
        obs_tok = _format_ts_token(obs_iso) if obs_iso else ""
        latest_token = obs_tok if any(item["ts"] == obs_tok for item in timeline) else _pick_default_forecast_ts(timeline, layer_spec["id"])
    else:
        st = _model_runtime_status(resolved_model)
        field_times = (st.get("field_times") or {}).get(layer_spec["id"])
        times = list(field_times if field_times is not None else (st.get("times") or []))
        if not times or not st.get("key"):
            hint = "，可暂切 model=grapes 或 ifs025" if resolved_model == "ifs01" else ""
            raise TileApiError(503, f"数据源 {resolved_model} 正在后台同步中{hint}", retry_after=60)
        run_key = str(st["key"])
        run_time = str(st.get("run_time") or "")
        timeline = [{"ts": _format_ts_token(t), "iso": t} for t in times]
        latest_token = _pick_default_forecast_ts(timeline, layer_spec["id"])

    return {
        "model": resolved_model,
        "model_name": model_info["name"],
        "resolution": model_info["resolution"],
        "layer": layer_spec["id"],
        "layer_label": layer_spec["label"],
        "run_key": run_key,
        "run_time": run_time,
        "default_ts": latest_token,
        "frame_count": len(timeline),
        "times": timeline,
        "bounds": list(EAST_ASIA_BBOX),
        "min_zoom": MIN_ZOOM,
        "max_zoom": model_info["max_zoom"],
        "tile_size": TILE_SIZE,
        "attribution": f"晴川观象 · {model_info['provider']} ({model_info['license']})",
        "tile_url_template": f"{origin}/api/v1/meteo/tiles/{resolved_model}/{layer_spec['id']}/{run_key}/{{ts}}/{{z}}/{{x}}/{{y}}.webp",
        "playground_tile_url_template": f"{origin}/api/open-api/playground/tiles/{resolved_model}/{layer_spec['id']}/{run_key}/{{ts}}/{{z}}/{{x}}/{{y}}.webp",
        "grid_url_template": (
            f"{origin}/api/v1/meteo/grid/{resolved_model}/{layer_spec['id']}/{run_key}/{{ts}}.{{format}}"
            if resolved_model != "himawari9"
            else None
        ),
        "legend": build_legend_payload(layer_spec["id"]),
    }


# ── Web Mercator 瓦片坐标与东亚裁剪 ───────────────────────────────────────────────

def tile_bounds_lonlat(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """返回 XYZ 瓦片 (west, south, east, north) 地理经纬度边界。"""
    n = float(1 << z)
    west = (x / n) * 360.0 - 180.0
    east = ((x + 1) / n) * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return west, south, east, north


def intersects_east_asia(z: int, x: int, y: int) -> bool:
    west, south, east, north = tile_bounds_lonlat(z, x, y)
    return not (
        east <= EAST_ASIA_WEST
        or west >= EAST_ASIA_EAST
        or north <= EAST_ASIA_SOUTH
        or south >= EAST_ASIA_NORTH
    )


def _tile_pixel_lonlat(z: int, x: int, y: int) -> tuple[np.ndarray, np.ndarray]:
    """返回 256×256 瓦片各列经度 (256,) 与各行纬度 (256,，北向南)。"""
    n = float(1 << z)
    frac = (np.arange(TILE_SIZE, dtype=np.float64) + 0.5) / TILE_SIZE
    lons = ((x + frac) / n) * 360.0 - 180.0
    lats = np.degrees(np.arctan(np.sinh(np.pi * (1.0 - 2.0 * (y + frac) / n))))
    return lons, lats


def _crop_global_to_east_asia(
    arrays: dict[str, np.ndarray],
    grid: dict[str, Any],
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """将全球规则格点裁剪为东亚子切片（含 2 格插值缓冲带），大幅降低内存缓存占用。"""
    dx = float(grid["dx"])
    dy = float(grid["dy"])
    lon0 = float(grid["lon0"])
    lat0 = float(grid["lat0"])
    width = int(grid["width"])
    height = int(grid["height"])

    r0 = max(0, int(math.floor((EAST_ASIA_SOUTH - lat0) / dy)) - 2)
    r1 = min(height, int(math.ceil((EAST_ASIA_NORTH - lat0) / dy)) + 3)
    c0 = max(0, int(math.floor((EAST_ASIA_WEST - lon0) / dx)) - 2)
    c1 = min(width, int(math.ceil((EAST_ASIA_EAST - lon0) / dx)) + 3)

    cropped = {k: np.ascontiguousarray(v[r0:r1, c0:c1], dtype=np.float32) for k, v in arrays.items()}
    sub_grid = {
        "width": c1 - c0,
        "height": r1 - r0,
        "lon0": lon0 + c0 * dx,
        "lat0": lat0 + r0 * dy,
        "dx": dx,
        "dy": dy,
    }
    return cropped, sub_grid


def _load_east_asia_field_cached(
    model_id: str,
    layer_id: str,
    run_key: str,
    valid_time: str,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """带 64 MB 有界 LRU 与单飞锁的东亚气象场读取器。"""
    global _FIELD_CACHE_BYTES
    cache_key = (model_id, layer_id, run_key, valid_time)

    with _FIELD_CACHE_LOCK:
        hit = _FIELD_CACHE.get(cache_key)
        if hit is not None:
            _FIELD_CACHE.move_to_end(cache_key)
            return hit[0], hit[1]
        key_lock = _INFLIGHT_LOCKS.get(cache_key)
        if key_lock is None:
            key_lock = threading.Lock()
            _INFLIGHT_LOCKS[cache_key] = key_lock

    with key_lock:
        try:
            with _FIELD_CACHE_LOCK:
                hit = _FIELD_CACHE.get(cache_key)
                if hit is not None:
                    _FIELD_CACHE.move_to_end(cache_key)
                    return hit[0], hit[1]

            try:
                if model_id == "ifs01":
                    arrays, _ = ecmwf_ifs01_ea.load_field_arrays(run_key, valid_time, layer_id)
                    grid_meta = dict(ecmwf_ifs01_ea.GRID_META)
                elif model_id == "nowcast":
                    arrays, grid_meta = precip_nowcast.load_frame_for_tiles(run_key, valid_time)
                else:
                    fc_model = _FORECAST_CACHE_MODEL_MAP[model_id]
                    if layer_id not in model_fields(fc_model):
                        raise TileApiError(400, f"数据源 {model_id} 不提供图层 {layer_id}")
                    status = forecast_cache.read_run_status(fc_model, _run_key_to_iso(run_key))
                    expected = status.get("expected_times") or status.get("times") or []
                    if valid_time not in expected:
                        raise TileApiError(404, f"时刻 {valid_time} 不在批次 {run_key} 中")
                    index = expected.index(valid_time)
                    native = forecast_cache.read_cached_native(fc_model, layer_id, status, valid_time, index)
                    raw_arrays = native["arrays"]
                    need = ("u", "v") if layer_id == "wind" else (layer_id,)
                    if not all(k in raw_arrays for k in need):
                        raise TileApiError(404, f"该预报时刻缺少要素 {layer_id}")
                    selected = {k: raw_arrays[k] for k in need}
                    arrays, grid_meta = _crop_global_to_east_asia(selected, MODEL_GRIDS[fc_model])
            except TileApiError:
                raise
            except (SpatialDataError, ValueError, FileNotFoundError) as exc:
                raise TileApiError(404, str(exc)) from None

            nbytes = sum(a.nbytes for a in arrays.values())
            with _FIELD_CACHE_LOCK:
                old = _FIELD_CACHE.pop(cache_key, None)
                if old is not None:
                    _FIELD_CACHE_BYTES -= old[2]
                _FIELD_CACHE[cache_key] = (arrays, grid_meta, nbytes)
                _FIELD_CACHE_BYTES += nbytes
                while _FIELD_CACHE_BYTES > _FIELD_CACHE_LIMIT and _FIELD_CACHE:
                    _, evicted = _FIELD_CACHE.popitem(last=False)
                    _FIELD_CACHE_BYTES -= evicted[2]
            return arrays, grid_meta
        finally:
            with _FIELD_CACHE_LOCK:
                _INFLIGHT_LOCKS.pop(cache_key, None)


def _run_key_to_iso(run_key: str) -> str:
    clean = run_key.strip()
    if len(clean) == 13 and "T" in clean and clean.replace("T", "").isdigit():
        return f"{clean[0:4]}-{clean[4:6]}-{clean[6:8]}T{clean[9:11]}:{clean[11:13]}:00Z"
    return clean


def _bilinear_sample_2d(
    arr: np.ndarray,
    grid: dict[str, Any],
    lons: np.ndarray,
    lats: np.ndarray,
) -> np.ndarray:
    """向量化双线性插值：将 (H, W) 规则网格采样至 256×256 Web Mercator 像素点。"""
    h, w = arr.shape
    fx = (lons - float(grid["lon0"])) / float(grid["dx"])
    fy = (lats - float(grid["lat0"])) / float(grid["dy"])

    valid_x = (lons >= EAST_ASIA_WEST) & (lons <= EAST_ASIA_EAST) & (fx >= 0.0) & (fx <= w - 1.0)
    valid_y = (lats >= EAST_ASIA_SOUTH) & (lats <= EAST_ASIA_NORTH) & (fy >= 0.0) & (fy <= h - 1.0)

    ix0 = np.clip(np.floor(fx).astype(np.int32), 0, max(0, w - 2))
    iy0 = np.clip(np.floor(fy).astype(np.int32), 0, max(0, h - 2))
    ix1 = np.minimum(ix0 + 1, w - 1)
    iy1 = np.minimum(iy0 + 1, h - 1)

    wx = np.clip(fx - ix0, 0.0, 1.0).astype(np.float32)[None, :]
    wy = np.clip(fy - iy0, 0.0, 1.0).astype(np.float32)[:, None]

    v00 = arr[iy0[:, None], ix0[None, :]]
    v01 = arr[iy0[:, None], ix1[None, :]]
    v10 = arr[iy1[:, None], ix0[None, :]]
    v11 = arr[iy1[:, None], ix1[None, :]]

    out = (
        v00 * (1.0 - wy) * (1.0 - wx)
        + v01 * (1.0 - wy) * wx
        + v10 * wy * (1.0 - wx)
        + v11 * wy * wx
    ).astype(np.float32, copy=False)

    value_scale = float(grid.get("value_scale", 1.0))
    if value_scale != 1.0:
        out = out * value_scale

    mask = valid_y[:, None] & valid_x[None, :]
    if not mask.all():
        out = np.where(mask, out, np.nan)
    return out


# ── 图像与数值编码 ────────────────────────────────────────────────────────────────

def _encode_image(rgba: np.ndarray, ext: str, *, lossless: bool = False) -> tuple[bytes, str]:
    img = Image.fromarray(rgba, mode="RGBA")
    buf = io.BytesIO()
    if ext == "png" or lossless:
        img.save(buf, format="PNG", compress_level=6)
        return buf.getvalue(), "image/png"
    img.save(buf, format="WEBP", quality=82, method=4)
    return buf.getvalue(), "image/webp"


def _render_visual_rgba(layer_id: str, scalar: np.ndarray) -> np.ndarray:
    spec = TILE_LAYERS[layer_id]
    lut = _LAYER_LUTS[layer_id]
    assert lut is not None
    vmin = float(spec["min"])
    vmax = float(spec["max"])
    span = max(1e-6, vmax - vmin)

    valid = np.isfinite(scalar)
    transparent_below = spec.get("transparent_below")
    if transparent_below is not None:
        valid = valid & (scalar >= float(transparent_below))

    norm = np.clip((np.where(valid, scalar, vmin) - vmin) / span, 0.0, 1.0)
    idx = np.rint(norm * (len(lut) - 1)).astype(np.int32)
    rgba = lut[idx].copy()
    if not valid.all():
        rgba[~valid] = 0
    return rgba


def _render_data_rgba_scalar(layer_id: str, scalar: np.ndarray) -> tuple[np.ndarray, dict[str, str]]:
    spec = TILE_LAYERS[layer_id]
    dmin = float(spec["data_min"])
    dmax = float(spec["data_max"])
    span = max(1e-6, dmax - dmin)

    valid = np.isfinite(scalar)
    norm = np.clip((np.where(valid, scalar, dmin) - dmin) / span, 0.0, 1.0)
    q = np.rint(norm * 65535.0).astype(np.uint16)

    rgba = np.zeros((TILE_SIZE, TILE_SIZE, 4), dtype=np.uint8)
    rgba[:, :, 0] = (q >> 8).astype(np.uint8)
    rgba[:, :, 1] = (q & 0xFF).astype(np.uint8)
    rgba[:, :, 3] = np.where(valid, 255, 0).astype(np.uint8)
    headers = {
        "X-Data-Encoding": "rg16-linear",
        "X-Data-Min": str(dmin),
        "X-Data-Max": str(dmax),
        "X-Data-Unit": str(spec["unit"]),
    }
    return rgba, headers


def _render_data_rgba_wind(layer_id: str, u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, dict[str, str]]:
    spec = TILE_LAYERS[layer_id]
    dmin = float(spec["data_min"])
    dmax = float(spec["data_max"])
    span = max(1e-6, dmax - dmin)

    valid = np.isfinite(u) & np.isfinite(v)
    speed = np.hypot(np.where(valid, u, 0.0), np.where(valid, v, 0.0))

    rgba = np.zeros((TILE_SIZE, TILE_SIZE, 4), dtype=np.uint8)
    rgba[:, :, 0] = np.clip(np.rint((np.where(valid, u, dmin) - dmin) / span * 255.0), 0, 255).astype(np.uint8)
    rgba[:, :, 1] = np.clip(np.rint((np.where(valid, v, dmin) - dmin) / span * 255.0), 0, 255).astype(np.uint8)
    rgba[:, :, 2] = np.clip(np.rint(speed / max(1e-6, dmax) * 255.0), 0, 255).astype(np.uint8)
    rgba[:, :, 3] = np.where(valid, 255, 0).astype(np.uint8)
    headers = {
        "X-Data-Encoding": "uv8-linear",
        "X-Data-Min": str(dmin),
        "X-Data-Max": str(dmax),
        "X-Data-Unit": str(spec["unit"]),
    }
    return rgba, headers


def _render_satellite_tile(
    layer_id: str,
    raw_ts: str,
    z: int,
    x: int,
    y: int,
    ext: str,
) -> TileResult | None:
    if z > SATELLITE_MAX_ZOOM:
        raise TileApiError(400, f"葵花-9 卫星瓦片最大支持缩放层级 z={SATELLITE_MAX_ZOOM}")
    if not intersects_east_asia(z, x, y):
        return None

    product = _SATELLITE_PRODUCT_MAP[layer_id]
    cat = satellite_service.catalog(product)
    times = list(cat.get("times") or [])
    valid_ts, pinned = _resolve_ts_from_list(raw_ts, times)

    cache_key = (product, valid_ts)
    with _SAT_IMG_LOCK:
        mosaic = _SAT_IMG_CACHE.get(cache_key)
        if mosaic is not None:
            _SAT_IMG_CACHE.move_to_end(cache_key)

    if mosaic is None:
        img_path = satellite_service.product_root(product) / f"{valid_ts}.webp"
        if not img_path.exists():
            raise TileApiError(404, f"葵花-9 观测帧 {valid_ts} 不存在或已过期")
        with Image.open(img_path) as loaded:
            mosaic = loaded.convert("RGBA")
        with _SAT_IMG_LOCK:
            _SAT_IMG_CACHE[cache_key] = mosaic
            while len(_SAT_IMG_CACHE) > _SAT_IMG_CACHE_MAX:
                _SAT_IMG_CACHE.popitem(last=False)

    # 2048×2048 对应 Web Mercator zoom=3 全球拼图
    mosaic_size = float(mosaic.width)
    span = mosaic_size / float(1 << z)
    box = (x * span, y * span, (x + 1) * span, (y + 1) * span)
    resample = Image.Resampling.LANCZOS if span > TILE_SIZE else Image.Resampling.BILINEAR
    cropped = mosaic.crop(box).resize((TILE_SIZE, TILE_SIZE), resample=resample)

    # 仅保留东亚区域像素（边界瓦片外置透明，与预报图层保持严格一致）
    lons, lats = _tile_pixel_lonlat(z, x, y)
    mask = ((lats >= EAST_ASIA_SOUTH) & (lats <= EAST_ASIA_NORTH))[:, None] & (
        (lons >= EAST_ASIA_WEST) & (lons <= EAST_ASIA_EAST)
    )[None, :]
    rgba = np.array(cropped, dtype=np.uint8)
    if not mask.all():
        rgba[~mask] = 0
    if not np.any(rgba[:, :, 3] > 0):
        return None

    body, content_type = _encode_image(rgba, ext, lossless=False)
    return TileResult(
        body=body,
        content_type=content_type,
        headers={
            "X-Tile-Model": "himawari9",
            "X-Tile-Layer": layer_id,
            "X-Tile-Run": "live",
            "X-Tile-Valid": valid_ts,
            "X-Tile-Mode": "visual",
        },
        pinned=pinned,
    )


# ── 主入口：渲染单张东亚 XYZ 瓦片 ─────────────────────────────────────────────────

def render_tile(
    *,
    model: str,
    layer: str,
    run: str,
    ts: str,
    z: int,
    x: int,
    y: int,
    ext: str = "webp",
    mode: str = "visual",
) -> TileResult | None:
    """渲染单张东亚气象 XYZ 瓦片；超出东亚边界返回 None（调用方回 204 No Content）。"""
    clean_ext = (ext or "webp").strip().lower()
    if clean_ext not in ("webp", "png"):
        raise TileApiError(400, "瓦片格式仅支持 webp 或 png")
    clean_mode = (mode or "visual").strip().lower()
    if clean_mode not in ("visual", "data"):
        raise TileApiError(400, "瓦片模式 mode 仅支持 visual 或 data")

    resolved_model = resolve_tile_model(model, layer)
    layer_spec = validate_layer_for_model(resolved_model, layer)
    max_zoom = int(TILE_MODELS[resolved_model]["max_zoom"])

    if z < MIN_ZOOM or z > max_zoom:
        raise TileApiError(400, f"数据源 {resolved_model} 缩放层级 z 需在 {MIN_ZOOM}..{max_zoom} 之间")
    limit = 1 << z
    if x < 0 or x >= limit or y < 0 or y >= limit:
        raise TileApiError(400, f"瓦片行列号 (x={x}, y={y}) 超出 z={z} 有效范围 0..{limit - 1}")

    if resolved_model == "himawari9":
        if clean_mode == "data":
            raise TileApiError(400, "卫星云图仅支持 mode=visual 可视化模式")
        return _render_satellite_tile(layer_spec["id"], ts, z, x, y, clean_ext)

    if not intersects_east_asia(z, x, y):
        return None

    # 解析起报批次与时刻（支持 run=latest / ts=latest 快捷别名）
    clean_run = (run or "latest").strip()
    run_pinned = clean_run.lower() not in ("latest", "live")
    if resolved_model == "ifs01":
        try:
            st = ecmwf_ifs01_ea.read_run_status(None if not run_pinned else clean_run)
        except ValueError as exc:
            raise TileApiError(404, str(exc)) from None
    elif resolved_model == "nowcast":
        try:
            st = precip_nowcast.read_run_status(None if not run_pinned else clean_run)
        except ValueError as exc:
            raise TileApiError(404, str(exc)) from None
    else:
        fc_model = _FORECAST_CACHE_MODEL_MAP[resolved_model]
        try:
            st = forecast_cache.read_run_status(fc_model, None if not run_pinned else _run_key_to_iso(clean_run))
        except SpatialDataError as exc:
            raise TileApiError(404, str(exc)) from None

    run_key = str(st.get("key") or "")
    field_times = (st.get("field_times") or {}).get(layer_spec["id"])
    times = list(field_times if field_times is not None else (st.get("times") or []))
    if not run_key or not times:
        hint = "，可暂切 model=grapes 或 ifs025" if resolved_model == "ifs01" else ""
        raise TileApiError(503, f"数据源 {resolved_model} 尚未同步完成{hint}", retry_after=60)

    if resolved_model == "nowcast" and (ts or "latest").strip().lower() == "latest":
        obs_iso = str(st.get("obs_time") or "")
        valid_time = obs_iso if obs_iso in times else times[0]
        ts_pinned = False
    else:
        valid_time, ts_pinned = _resolve_ts_from_list(ts, times)
    pinned = run_pinned and ts_pinned and (model.strip().lower() not in ("", "auto", "default"))

    arrays, grid_meta = _load_east_asia_field_cached(resolved_model, layer_spec["id"], run_key, valid_time)
    lons, lats = _tile_pixel_lonlat(z, x, y)

    extra_headers: dict[str, str] = {}
    if layer_spec["kind"] == "vector":
        u_key, v_key = ("u100", "v100") if layer_spec["id"] == "wind_100m" else ("u", "v")
        u_grid = _bilinear_sample_2d(arrays[u_key], grid_meta, lons, lats)
        v_grid = _bilinear_sample_2d(arrays[v_key], grid_meta, lons, lats)
        if clean_mode == "data":
            rgba, extra_headers = _render_data_rgba_wind(layer_spec["id"], u_grid, v_grid)
            body, content_type = _encode_image(rgba, "png", lossless=True)
        else:
            speed = np.hypot(u_grid, v_grid)
            rgba = _render_visual_rgba(layer_spec["id"], speed)
            body, content_type = _encode_image(rgba, clean_ext, lossless=False)
    else:
        scalar = _bilinear_sample_2d(arrays[layer_spec["id"]], grid_meta, lons, lats)
        if clean_mode == "data":
            rgba, extra_headers = _render_data_rgba_scalar(layer_spec["id"], scalar)
            body, content_type = _encode_image(rgba, "png", lossless=True)
        else:
            rgba = _render_visual_rgba(layer_spec["id"], scalar)
            # 降水/云量/辐射在无雨/晴空/夜间全透明时直接回 204 省流量
            if layer_spec.get("transparent_below") is not None and not np.any(rgba[:, :, 3] > 0):
                return None
            body, content_type = _encode_image(rgba, clean_ext, lossless=False)

    return TileResult(
        body=body,
        content_type=content_type,
        headers={
            "X-Tile-Model": resolved_model,
            "X-Tile-Layer": layer_spec["id"],
            "X-Tile-Run": run_key,
            "X-Tile-Valid": _format_ts_token(valid_time),
            "X-Tile-Mode": clean_mode,
            **extra_headers,
        },
        pinned=pinned,
    )
