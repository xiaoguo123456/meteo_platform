"""东亚（含中国）EPSG:4326 原始气象格点导出引擎。

与 Web Mercator 瓦片引擎（open_api/tiles.py）共用底层 64 MB 东亚气象场缓存与数据源注册表，
直接面向需要自定义投影（Cesium 3D 球面、Albers/Lambert 中国地图、QGIS/GDAL）与自定义色带/
算法计算的开发者输出未重投影的规则经纬度物理场：

- .png : EPSG:4326 无损数据编码图（标量 rg16-linear 16-bit / 风场 uv8-linear RGB），浏览器零依赖进 WebGL 纹理；
- .bin : 行优先 IEEE-754 浮点二进制（float32 / float16，支持 gzip 传输），直接 np.frombuffer / Float32Array 读取；
- .tif : 纯 Python 零 GDAL 依赖生成的标准 GeoTIFF（EPSG:4326 + Float32 + DEFLATE 压缩），QGIS / ArcGIS / GDAL 原生识别；
- .json: 结构化 JSON 格点数组（受单次 <= 20,000 格点保护，适合小区域裁剪或抽稀后直接给 ECharts / 脚本消费）。

所有导出格式统一采用标准图像/GIS 行序：北向南（row 0 = north）、西向东（col 0 = west）。
"""
from __future__ import annotations

import gzip
import io
import math
import struct
import zlib
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

from .tiles import (
    EAST_ASIA_BBOX,
    EAST_ASIA_EAST,
    EAST_ASIA_NORTH,
    EAST_ASIA_SOUTH,
    EAST_ASIA_WEST,
    TILE_LAYERS,
    TILE_MODELS,
    TileApiError,
    _format_ts_token,
    _load_east_asia_field_cached,
    _model_runtime_status,
    _pick_default_forecast_ts,
    _resolve_ts_from_list,
    build_legend_payload,
    resolve_tile_model,
    validate_layer_for_model,
)

GRID_SUPPORTED_MODELS: tuple[str, ...] = tuple(
    mid for mid, info in TILE_MODELS.items() if info.get("kind") in ("forecast", "nowcast")
)
GRID_FORMATS: tuple[str, ...] = ("png", "bin", "tif", "json")
GRID_DTYPES: tuple[str, ...] = ("float32", "float16")


def _ascii_unit(unit: str) -> str:
    """将物理单位规范为纯 ASCII，确保 HTTP 响应头与 GeoTIFF ASCII 标签严格兼容 UTF-8/HTTP2。"""
    return str(unit).replace("°", "deg").replace("²", "2").encode("ascii", "replace").decode("ascii")

MAX_BINARY_GRID_CELLS = 900_000
MAX_JSON_GRID_CELLS = 20_000
MAX_STRIDE = 8

# 各模型东亚原生网格估算规格（用于目录/元数据展示）
_MODEL_NATIVE_GRID_SPECS: dict[str, dict[str, Any]] = {
    "ifs01": {"dx": 0.1, "dy": 0.1, "width": 851, "height": 601},
    "grapes": {"dx": 0.125, "dy": 0.125, "width": 681, "height": 481},
    "ifs025": {"dx": 0.25, "dy": 0.25, "width": 341, "height": 241},
    "aifs": {"dx": 0.25, "dy": 0.25, "width": 341, "height": 241},
    "nowcast": {"dx": 0.04, "dy": 0.04, "width": 2126, "height": 1501, "default_full_stride": 2},
}


@dataclass(frozen=True)
class GridExportResult:
    body: bytes
    content_type: str
    headers: dict[str, str]
    pinned: bool
    meta: dict[str, Any]


def resolve_grid_model(raw_model: str | None, layer: str | None = None) -> str:
    """解析并校验原始格点数据源（不支持静态卫星光学影像）。"""
    clean = (raw_model or "auto").strip().lower()
    if clean in ("himawari9", "himawari", "satellite"):
        raise TileApiError(
            400,
            "葵花-9 卫星为静态光学影像，请使用瓦片接口 /api/v1/meteo/tiles/himawari9/...；"
            f"原始格点接口支持：{', '.join(GRID_SUPPORTED_MODELS)}",
        )
    resolved = resolve_tile_model(raw_model, layer)
    if resolved not in GRID_SUPPORTED_MODELS:
        raise TileApiError(
            400,
            f"数据源 '{resolved}' 不提供原始格点导出，支持：{', '.join(GRID_SUPPORTED_MODELS)}",
        )
    return resolved


def parse_bbox_param(raw_bbox: str | None) -> tuple[float, float, float, float] | None:
    """解析并校验 bbox=west,south,east,north 参数，并与东亚覆盖范围求交。"""
    if raw_bbox is None or not raw_bbox.strip():
        return None
    parts = [p.strip() for p in raw_bbox.split(",")]
    if len(parts) != 4:
        raise TileApiError(400, "bbox 格式错误，应为 4 个逗号分隔数值：west,south,east,north（如 97,26,109,34）")
    try:
        west, south, east, north = (float(p) for p in parts)
    except ValueError:
        raise TileApiError(400, "bbox 必须为合法十进制度数值：west,south,east,north") from None
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        raise TileApiError(400, "bbox 不能包含 NaN 或 Infinity")
    if west < -180.0 or east > 180.0 or south < -90.0 or north > 90.0:
        raise TileApiError(400, "bbox 经纬度超出合法范围（经度 -180..180，纬度 -90..90）")
    if west >= east or south >= north:
        raise TileApiError(400, "bbox 边界方向无效：必须满足 west < east 且 south < north")

    clip_w = max(west, EAST_ASIA_WEST)
    clip_s = max(south, EAST_ASIA_SOUTH)
    clip_e = min(east, EAST_ASIA_EAST)
    clip_n = min(north, EAST_ASIA_NORTH)
    if clip_w >= clip_e or clip_s >= clip_n:
        raise TileApiError(
            400,
            f"bbox [{west}, {south}, {east}, {north}] 与东亚覆盖范围 {list(EAST_ASIA_BBOX)} 无交集",
        )
    return clip_w, clip_s, clip_e, clip_n


def build_grid_catalog(origin: str) -> dict[str, Any]:
    """返回东亚原始气象格点 API 能力清单、网格规格与导出格式模板。"""
    default_model = resolve_grid_model("auto")
    models_out: list[dict[str, Any]] = []
    for mid in GRID_SUPPORTED_MODELS:
        info = TILE_MODELS[mid]
        st = _model_runtime_status(mid)
        times = st.get("times") or []
        native_spec = _MODEL_NATIVE_GRID_SPECS.get(mid, {})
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
                "layers": info["layers"],
                "native_grid": {
                    "crs": "EPSG:4326",
                    "order": "north-to-south",
                    "bounds": list(EAST_ASIA_BBOX),
                    **native_spec,
                },
                "state": st.get("state") or ("ready" if times else "syncing"),
                "run_time": st.get("run_time"),
                "run_key": st.get("key"),
                "frame_count": len(times),
            }
        )

    layers_out = [
        build_legend_payload(lid)
        for lid, spec in TILE_LAYERS.items()
        if spec.get("kind") != "satellite"
    ]
    return {
        "service": "qingchuan-weather-grid",
        "region": "east_asia",
        "region_label": "东亚（含中国、南海诸岛、日韩及西太台风区）",
        "crs": "EPSG:4326",
        "order": "north-to-south, west-to-east",
        "bounds": {
            "west": EAST_ASIA_WEST,
            "south": EAST_ASIA_SOUTH,
            "east": EAST_ASIA_EAST,
            "north": EAST_ASIA_NORTH,
            "bbox": list(EAST_ASIA_BBOX),
        },
        "formats": [
            {"id": "png", "content_type": "image/png", "description": "EPSG:4326 无损数据编码图（WebGL / Cesium / 自定义投影）"},
            {"id": "bin", "content_type": "application/octet-stream", "description": "行优先浮点二进制（float32 / float16，支持 gzip）"},
            {"id": "tif", "content_type": "image/tiff", "description": "标准 GeoTIFF（EPSG:4326 Float32 DEFLATE，QGIS / GDAL 直读）"},
            {"id": "json", "content_type": "application/json", "description": "结构化 JSON 数组（限 <= 20,000 格点，适合 bbox 裁剪或抽稀）"},
        ],
        "limits": {
            "max_binary_cells": MAX_BINARY_GRID_CELLS,
            "max_json_cells": MAX_JSON_GRID_CELLS,
            "stride_range": [1, MAX_STRIDE],
        },
        "default_model": default_model,
        "url_templates": {
            "grid": f"{origin}/api/v1/meteo/grid/{{model}}/{{layer}}/{{run}}/{{ts}}.{{format}}?apikey={{YOUR_API_KEY}}",
            "grid_bbox": f"{origin}/api/v1/meteo/grid/{{model}}/{{layer}}/{{run}}/{{ts}}.{{format}}?bbox={{west}},{{south}},{{east}},{{north}}&stride=1&apikey={{YOUR_API_KEY}}",
            "meta": f"{origin}/api/v1/meteo/grid/meta?model={{model}}&layer={{layer}}&apikey={{YOUR_API_KEY}}",
        },
        "models": models_out,
        "layers": layers_out,
    }


def build_grid_meta(origin: str, model: str | None, layer: str) -> dict[str, Any]:
    """返回指定 (model, layer) 的原始格点起报批次、时间轴、坐标系规格与导出模板。"""
    resolved_model = resolve_grid_model(model, layer)
    layer_spec = validate_layer_for_model(resolved_model, layer)
    model_info = TILE_MODELS[resolved_model]

    if resolved_model == "nowcast":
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
        latest_token = (
            obs_tok
            if any(item["ts"] == obs_tok for item in timeline)
            else _pick_default_forecast_ts(timeline, layer_spec["id"])
        )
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

    native_spec = _MODEL_NATIVE_GRID_SPECS.get(resolved_model, {})
    is_vector = layer_spec["kind"] == "vector"
    legend = build_legend_payload(layer_spec["id"])

    return {
        "model": resolved_model,
        "model_name": model_info["name"],
        "resolution": model_info["resolution"],
        "layer": layer_spec["id"],
        "layer_label": layer_spec["label"],
        "kind": layer_spec["kind"],
        "unit": layer_spec["unit"],
        "variables": ["u", "v"] if is_vector else [layer_spec["id"]],
        "run_key": run_key,
        "run_time": run_time,
        "default_ts": latest_token,
        "frame_count": len(timeline),
        "times": timeline,
        "crs": "EPSG:4326",
        "order": "north-to-south",
        "bounds": list(EAST_ASIA_BBOX),
        "native_grid": {
            "west": EAST_ASIA_WEST,
            "south": EAST_ASIA_SOUTH,
            "east": EAST_ASIA_EAST,
            "north": EAST_ASIA_NORTH,
            **native_spec,
        },
        "formats": list(GRID_FORMATS),
        "attribution": f"晴川观象 · {model_info['provider']} ({model_info['license']})",
        "grid_url_template": f"{origin}/api/v1/meteo/grid/{resolved_model}/{layer_spec['id']}/{run_key}/{{ts}}.{{format}}",
        "data_encoding": legend.get("data_encoding"),
        "legend": legend,
    }


def _slice_grid_north_to_south(
    arrays: dict[str, np.ndarray],
    grid_meta: dict[str, Any],
    *,
    bbox: tuple[float, float, float, float] | None,
    stride: int | None,
    fmt: str,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """按 bbox 裁剪、按 stride 抽稀并翻转为北向南（Top=North, Left=West）标准格点布局。"""
    src_w = int(grid_meta["width"])
    src_h = int(grid_meta["height"])
    lon0 = float(grid_meta["lon0"])
    lat0 = float(grid_meta["lat0"])
    dx = float(grid_meta["dx"])
    dy = float(grid_meta["dy"])

    req_w, req_s, req_e, req_n = bbox if bbox is not None else EAST_ASIA_BBOX

    c0 = max(0, int(math.floor((req_w - lon0) / dx + 1e-9)))
    c1 = min(src_w - 1, int(math.ceil((req_e - lon0) / dx - 1e-9)))
    r0 = max(0, int(math.floor((req_s - lat0) / dy + 1e-9)))
    r1 = min(src_h - 1, int(math.ceil((req_n - lat0) / dy - 1e-9)))
    if c1 < c0:
        nearest_c = min(max(0, int(round((0.5 * (req_w + req_e) - lon0) / dx))), src_w - 1)
        c0 = c1 = nearest_c
    if r1 < r0:
        nearest_r = min(max(0, int(round((0.5 * (req_s + req_n) - lat0) / dy))), src_h - 1)
        r0 = r1 = nearest_r

    raw_w = c1 - c0 + 1
    raw_h = r1 - r0 + 1

    if stride is None:
        eff_stride = 1
        if raw_w * raw_h > MAX_BINARY_GRID_CELLS:
            for cand in range(2, MAX_STRIDE + 1):
                cw = (raw_w - 1) // cand + 1
                ch = (raw_h - 1) // cand + 1
                if cw * ch <= MAX_BINARY_GRID_CELLS:
                    eff_stride = cand
                    break
            else:
                eff_stride = MAX_STRIDE
    else:
        if stride < 1 or stride > MAX_STRIDE:
            raise TileApiError(400, f"stride 参数必须在 1..{MAX_STRIDE} 之间")
        eff_stride = int(stride)

    c_indices = range(c0, c1 + 1, eff_stride)
    r_indices = range(r0, r1 + 1, eff_stride)
    out_w = len(c_indices)
    out_h = len(r_indices)
    total_cells = out_w * out_h

    if fmt == "json" and total_cells > MAX_JSON_GRID_CELLS:
        raise TileApiError(
            400,
            f"JSON 格点导出单次最多支持 {MAX_JSON_GRID_CELLS:,} 个格点"
            f"（当前 {out_w}×{out_h} = {total_cells:,}），请缩小 bbox、增大 stride，"
            "或改用 .png / .bin / .tif 格式",
        )
    if total_cells > MAX_BINARY_GRID_CELLS:
        raise TileApiError(
            400,
            f"单次格点导出最多支持 {MAX_BINARY_GRID_CELLS:,} 个格点"
            f"（当前 {out_w}×{out_h} = {total_cells:,}），请传入 bbox 裁剪目标区域或增大 stride",
        )

    value_scale = float(grid_meta.get("value_scale", 1.0))
    out_arrays: dict[str, np.ndarray] = {}
    for k, v in arrays.items():
        sliced = np.ascontiguousarray(v[r0 : r1 + 1 : eff_stride, c0 : c1 + 1 : eff_stride][::-1, :], dtype=np.float32)
        if value_scale != 1.0:
            sliced = sliced * value_scale
        out_arrays[k] = sliced
    first_c, last_c = c_indices[0], c_indices[-1]
    first_r, last_r = r_indices[0], r_indices[-1]
    out_dx = round(dx * eff_stride, 6)
    out_dy = round(dy * eff_stride, 6)
    out_meta = {
        "width": out_w,
        "height": out_h,
        "west": round(lon0 + first_c * dx, 6),
        "south": round(lat0 + first_r * dy, 6),
        "east": round(lon0 + last_c * dx, 6),
        "north": round(lat0 + last_r * dy, 6),
        "dx": out_dx,
        "dy": out_dy,
        "stride": eff_stride,
    }
    return out_arrays, out_meta


def _vector_uv(layer_id: str, arrays: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """提取风场矢量分量 (u, v)，兼容 wind (u/v) 与 wind_100m (u100/v100)。"""
    u_key, v_key = ("u100", "v100") if layer_id == "wind_100m" else ("u", "v")
    if u_key in arrays and v_key in arrays:
        return arrays[u_key], arrays[v_key]
    return arrays["u"], arrays["v"]


def _encode_grid_data_png(
    layer_id: str,
    arrays: dict[str, np.ndarray],
) -> tuple[bytes, dict[str, str]]:
    """将北向南 EPSG:4326 物理场编码为无损 RGBA PNG（复用瓦片 mode=data 线性解码协议）。"""
    spec = TILE_LAYERS[layer_id]
    dmin = float(spec["data_min"])
    dmax = float(spec["data_max"])
    span = max(1e-6, dmax - dmin)

    if spec["kind"] == "vector":
        u, v = _vector_uv(layer_id, arrays)
        h, w = u.shape
        valid = np.isfinite(u) & np.isfinite(v)
        speed = np.hypot(np.where(valid, u, 0.0), np.where(valid, v, 0.0))
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = np.clip(np.rint((np.where(valid, u, dmin) - dmin) / span * 255.0), 0, 255).astype(np.uint8)
        rgba[:, :, 1] = np.clip(np.rint((np.where(valid, v, dmin) - dmin) / span * 255.0), 0, 255).astype(np.uint8)
        rgba[:, :, 2] = np.clip(np.rint(speed / max(1e-6, dmax) * 255.0), 0, 255).astype(np.uint8)
        rgba[:, :, 3] = np.where(valid, 255, 0).astype(np.uint8)
        enc_headers = {
            "X-Data-Encoding": "uv8-linear",
            "X-Data-Min": str(dmin),
            "X-Data-Max": str(dmax),
            "X-Data-Unit": _ascii_unit(spec["unit"]),
        }
    else:
        scalar = arrays[layer_id]
        h, w = scalar.shape
        valid = np.isfinite(scalar)
        norm = np.clip((np.where(valid, scalar, dmin) - dmin) / span, 0.0, 1.0)
        q = np.rint(norm * 65535.0).astype(np.uint16)
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = (q >> 8).astype(np.uint8)
        rgba[:, :, 1] = (q & 0xFF).astype(np.uint8)
        rgba[:, :, 3] = np.where(valid, 255, 0).astype(np.uint8)
        enc_headers = {
            "X-Data-Encoding": "rg16-linear",
            "X-Data-Min": str(dmin),
            "X-Data-Max": str(dmax),
            "X-Data-Unit": _ascii_unit(spec["unit"]),
        }

    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", compress_level=6)
    return buf.getvalue(), enc_headers


def _encode_grid_binary(
    layer_id: str,
    arrays: dict[str, np.ndarray],
    *,
    dtype: str,
    accept_gzip: bool,
) -> tuple[bytes, dict[str, str]]:
    """编码行优先（北向南）Little-Endian 浮点二进制流。"""
    np_dtype = np.dtype("<f2") if dtype == "float16" else np.dtype("<f4")
    if TILE_LAYERS[layer_id]["kind"] == "vector":
        u, v = _vector_uv(layer_id, arrays)
        stacked = np.stack([u, v], axis=0)
        raw = np.ascontiguousarray(stacked, dtype=np_dtype).tobytes()
    else:
        raw = np.ascontiguousarray(arrays[layer_id], dtype=np_dtype).tobytes()

    headers: dict[str, str] = {
        "X-Grid-DType": dtype,
        "X-Data-Encoding": f"raw-{dtype}-le",
        "X-Data-Unit": _ascii_unit(TILE_LAYERS[layer_id]["unit"]),
        "Vary": "Accept-Encoding",
    }
    if accept_gzip:
        body = gzip.compress(raw, compresslevel=6)
        headers["Content-Encoding"] = "gzip"
        return body, headers
    return raw, headers


def encode_geotiff_float32(
    bands: list[np.ndarray],
    *,
    west: float,
    north: float,
    dx: float,
    dy: float,
    description: str = "",
) -> bytes:
    """纯 Python 零依赖写入标准 EPSG:4326 Float32 DEFLATE GeoTIFF（TIFF 6.0 + OGC GeoTIFF 1.1）。

    坐标配准采用 RasterPixelIsArea（GDAL/QGIS 默认兼容度最高），tiepoint 置于左上像元外角
    (west - dx/2, north + dy/2)，使每个像元 (col, row) 中心精确落于 (west + col*dx, north - row*dy)。
    """
    if not bands:
        raise ValueError("GeoTIFF 至少需要 1 个波段")
    samples = len(bands)
    if samples not in (1, 2):
        raise ValueError(f"当前 GeoTIFF 编码器仅支持 1 或 2 波段，收到 {samples}")

    h, w = bands[0].shape
    if samples == 1:
        interleaved = np.ascontiguousarray(bands[0], dtype="<f4")
    else:
        interleaved = np.ascontiguousarray(np.stack(bands, axis=-1), dtype="<f4")

    rows_per_strip = min(32, h)
    strips: list[bytes] = []
    for r in range(0, h, rows_per_strip):
        chunk = interleaved[r : r + rows_per_strip].tobytes()
        strips.append(zlib.compress(chunk, level=6))
    n_strips = len(strips)
    strip_counts = [len(s) for s in strips]

    # TIFF 字段类型常量
    TYPE_ASCII = 2
    TYPE_SHORT = 3
    TYPE_LONG = 4
    TYPE_DOUBLE = 12

    desc_bytes = (description or "Qingchuan Meteo EPSG:4326 Grid").encode("ascii", "replace") + b"\x00"
    nodata_bytes = b"nan\x00"
    pixel_scale_bytes = struct.pack("<3d", float(dx), float(dy), 0.0)
    tiepoint_bytes = struct.pack(
        "<6d",
        0.0,
        0.0,
        0.0,
        float(west) - 0.5 * float(dx),
        float(north) + 0.5 * float(dy),
        0.0,
    )
    # GeoKeyDirectoryTag:
    # Header: KeyDirectoryVersion=1, KeyRevision=1, MinorRevision=0, NumberOfKeys=3
    # 1024 GTModelTypeGeoKey = 2 (ModelTypeGeographic)
    # 1025 GTRasterTypeGeoKey = 1 (RasterPixelIsArea)
    # 2048 GeographicTypeGeoKey = 4326 (GCS_WGS_84)
    geokey_bytes = struct.pack(
        "<16H",
        1, 1, 0, 3,
        1024, 0, 1, 2,
        1025, 0, 1, 1,
        2048, 0, 1, 4326,
    )

    # 先构建除 StripOffsets 外的全部有序 IFD 项：(tag, dtype, count, raw_bytes)
    entries: list[tuple[int, int, int, bytes]] = [
        (256, TYPE_LONG, 1, struct.pack("<I", w)),
        (257, TYPE_LONG, 1, struct.pack("<I", h)),
        (258, TYPE_SHORT, samples, struct.pack(f"<{samples}H", *([32] * samples))),
        (259, TYPE_SHORT, 1, struct.pack("<H", 8)),  # Adobe DEFLATE
        (262, TYPE_SHORT, 1, struct.pack("<H", 1)),  # MinIsBlack
        (270, TYPE_ASCII, len(desc_bytes), desc_bytes),
        (273, TYPE_LONG, n_strips, b"\x00" * (4 * n_strips)),  # 占位，稍后回填真实 StripOffsets
        (277, TYPE_SHORT, 1, struct.pack("<H", samples)),
        (278, TYPE_LONG, 1, struct.pack("<I", rows_per_strip)),
        (279, TYPE_LONG, n_strips, struct.pack(f"<{n_strips}I", *strip_counts)),
        (284, TYPE_SHORT, 1, struct.pack("<H", 1)),  # Chunky
    ]
    if samples == 2:
        entries.append((338, TYPE_SHORT, 1, struct.pack("<H", 0)))  # ExtraSamples = Unspecified
    entries.extend(
        [
            (339, TYPE_SHORT, samples, struct.pack(f"<{samples}H", *([3] * samples))),  # IEEE Float
            (33550, TYPE_DOUBLE, 3, pixel_scale_bytes),
            (33922, TYPE_DOUBLE, 6, tiepoint_bytes),
            (34735, TYPE_SHORT, 16, geokey_bytes),
            (42113, TYPE_ASCII, len(nodata_bytes), nodata_bytes),
        ]
    )
    entries.sort(key=lambda item: item[0])

    # 计算精确偏移：Header(8) + IFD(2 + 12*N + 4) + ExternalData + Strips
    ifd_offset = 8
    ifd_size = 2 + 12 * len(entries) + 4
    ext_cursor = ifd_offset + ifd_size
    ext_offsets: dict[int, int] = {}
    for tag, _, _, raw in entries:
        if len(raw) > 4:
            if ext_cursor % 2:
                ext_cursor += 1
            ext_offsets[tag] = ext_cursor
            ext_cursor += len(raw)

    # 条带数据紧跟外部值区之后（2 字节对齐）
    if ext_cursor % 2:
        ext_cursor += 1
    strip_offsets: list[int] = []
    strip_cursor = ext_cursor
    for s in strips:
        strip_offsets.append(strip_cursor)
        strip_cursor += len(s)

    # 回填 StripOffsets 真实字节
    strip_offsets_bytes = struct.pack(f"<{n_strips}I", *strip_offsets)
    entries = [
        (tag, dtype, count, strip_offsets_bytes if tag == 273 else raw)
        for tag, dtype, count, raw in entries
    ]

    out = bytearray()
    out += b"II" + struct.pack("<HI", 42, ifd_offset)
    out += struct.pack("<H", len(entries))
    for tag, dtype, count, raw in entries:
        if len(raw) <= 4:
            val_field = raw.ljust(4, b"\x00")
        else:
            val_field = struct.pack("<I", ext_offsets[tag])
        out += struct.pack("<HHI", tag, dtype, count) + val_field
    out += struct.pack("<I", 0)  # Next IFD offset = 0

    for tag, _, _, raw in entries:
        if len(raw) > 4:
            if len(out) % 2:
                out.append(0)
            assert len(out) == ext_offsets[tag]
            out += raw

    if len(out) % 2:
        out.append(0)
    for idx, s in enumerate(strips):
        assert len(out) == strip_offsets[idx]
        out += s

    return bytes(out)


def _encode_grid_json(
    *,
    model_id: str,
    layer_id: str,
    run_key: str,
    valid_time: str,
    arrays: dict[str, np.ndarray],
    grid_meta: dict[str, Any],
) -> bytes:
    import json

    spec = TILE_LAYERS[layer_id]
    is_vector = spec["kind"] == "vector"

    def _round_list(arr: np.ndarray) -> list[float | None]:
        flat = arr.ravel()
        return [round(float(x), 2) if math.isfinite(float(x)) else None for x in flat]

    payload: dict[str, Any] = {
        "model": model_id,
        "layer": layer_id,
        "layer_label": spec["label"],
        "unit": spec["unit"],
        "run_key": run_key,
        "valid_time": valid_time,
        "crs": "EPSG:4326",
        "order": "north-to-south",
        "grid": grid_meta,
        "variables": ["u", "v"] if is_vector else [layer_id],
    }

    if is_vector:
        u, v = _vector_uv(layer_id, arrays)
        valid = np.isfinite(u) & np.isfinite(v)
        speed = np.hypot(np.where(valid, u, 0.0), np.where(valid, v, 0.0))
        valid_spd = speed[valid]
        payload["stats"] = {
            "speed_min": round(float(valid_spd.min()), 2) if valid_spd.size else None,
            "speed_max": round(float(valid_spd.max()), 2) if valid_spd.size else None,
            "valid_count": int(valid.sum()),
        }
        payload["u"] = _round_list(u)
        payload["v"] = _round_list(v)
    else:
        arr = arrays[layer_id]
        valid = np.isfinite(arr)
        vals = arr[valid]
        payload["stats"] = {
            "min": round(float(vals.min()), 2) if vals.size else None,
            "max": round(float(vals.max()), 2) if vals.size else None,
            "valid_count": int(vals.size),
        }
        payload["values"] = _round_list(arr)

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def export_grid(
    *,
    model: str,
    layer: str,
    run: str,
    ts: str,
    fmt: str,
    bbox: str | None = None,
    stride: int | None = None,
    dtype: str = "float32",
    accept_gzip: bool = False,
) -> GridExportResult:
    """导出单帧东亚 EPSG:4326 原始气象物理格点（支持 png / bin / tif / json 与 bbox 裁剪）。"""
    clean_fmt = (fmt or "").strip().lower()
    if clean_fmt == "tiff":
        clean_fmt = "tif"
    if clean_fmt not in GRID_FORMATS:
        raise TileApiError(400, f"不支持的导出格式 '{fmt}'，支持：{', '.join(GRID_FORMATS)}")

    clean_dtype = (dtype or "float32").strip().lower()
    if clean_dtype not in GRID_DTYPES:
        raise TileApiError(400, f"不支持的二进制精度 '{dtype}'，支持：{', '.join(GRID_DTYPES)}")

    parsed_bbox = parse_bbox_param(bbox)
    resolved_model = resolve_grid_model(model, layer)
    layer_spec = validate_layer_for_model(resolved_model, layer)
    layer_id = layer_spec["id"]

    st = _model_runtime_status(resolved_model)
    active_run_key = str(st.get("key") or "")
    if not active_run_key:
        raise TileApiError(503, f"数据源 {resolved_model} 正在后台同步中，请稍候重试", retry_after=30)

    clean_run = (run or "latest").strip()
    if clean_run.lower() == "latest":
        effective_run = active_run_key
        run_pinned = False
    else:
        effective_run = clean_run
        run_pinned = True

    field_times = (st.get("field_times") or {}).get(layer_id)
    times = list(field_times if field_times is not None else (st.get("times") or []))
    if (ts or "latest").strip().lower() == "latest":
        if resolved_model == "nowcast" and st.get("obs_time") in times:
            valid_time, ts_pinned = str(st["obs_time"]), False
        else:
            timeline = [{"ts": _format_ts_token(t), "iso": t} for t in times]
            pick_tok = _pick_default_forecast_ts(timeline, layer_id)
            valid_time, _ = _resolve_ts_from_list(pick_tok, times)
            ts_pinned = False
    else:
        valid_time, ts_pinned = _resolve_ts_from_list(ts, times)

    raw_arrays, raw_grid_meta = _load_east_asia_field_cached(
        resolved_model,
        layer_id,
        effective_run,
        valid_time,
    )
    arrays, out_meta = _slice_grid_north_to_south(
        raw_arrays,
        raw_grid_meta,
        bbox=parsed_bbox,
        stride=stride,
        fmt=clean_fmt,
    )

    is_vector = layer_spec["kind"] == "vector"
    variables = "u,v" if is_vector else layer_id
    common_headers: dict[str, str] = {
        "X-Grid-Model": resolved_model,
        "X-Grid-Layer": layer_id,
        "X-Grid-Run": effective_run,
        "X-Grid-Valid": valid_time,
        "X-Grid-CRS": "EPSG:4326",
        "X-Grid-Order": "north-to-south",
        "X-Grid-Width": str(out_meta["width"]),
        "X-Grid-Height": str(out_meta["height"]),
        "X-Grid-BBox": f"{out_meta['west']},{out_meta['south']},{out_meta['east']},{out_meta['north']}",
        "X-Grid-Step": f"{out_meta['dx']},{out_meta['dy']}",
        "X-Grid-Stride": str(out_meta["stride"]),
        "X-Grid-Variables": variables,
        "X-Data-Unit": _ascii_unit(layer_spec["unit"]),
    }

    ts_token = _format_ts_token(valid_time)
    if clean_fmt == "png":
        body, extra = _encode_grid_data_png(layer_id, arrays)
        content_type = "image/png"
    elif clean_fmt == "bin":
        body, extra = _encode_grid_binary(layer_id, arrays, dtype=clean_dtype, accept_gzip=accept_gzip)
        content_type = "application/octet-stream"
    elif clean_fmt == "tif":
        bands = list(_vector_uv(layer_id, arrays)) if is_vector else [arrays[layer_id]]
        ascii_unit = _ascii_unit(layer_spec["unit"])
        desc = (
            f"Qingchuan Meteo {resolved_model}/{layer_id} ({variables}, unit={ascii_unit}) "
            f"run={effective_run} valid={valid_time}"
        )
        body = encode_geotiff_float32(
            bands,
            west=out_meta["west"],
            north=out_meta["north"],
            dx=out_meta["dx"],
            dy=out_meta["dy"],
            description=desc,
        )
        content_type = "image/tiff"
        extra = {
            "X-Data-Encoding": "geotiff-float32-deflate",
            "Content-Disposition": f'inline; filename="{resolved_model}_{layer_id}_{effective_run}_{ts_token}.tif"',
        }
    else:
        body = _encode_grid_json(
            model_id=resolved_model,
            layer_id=layer_id,
            run_key=effective_run,
            valid_time=valid_time,
            arrays=arrays,
            grid_meta=out_meta,
        )
        content_type = "application/json; charset=utf-8"
        extra = {"X-Data-Encoding": "json-grid"}

    model_pinned = (model or "").strip().lower() not in ("", "auto", "default")
    return GridExportResult(
        body=body,
        content_type=content_type,
        headers={**common_headers, **extra},
        pinned=run_pinned and ts_pinned and model_pinned,
        meta=out_meta,
    )
