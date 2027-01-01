# 东亚原始气象格点 API（EPSG:4326）

晴川观象除提供开箱即用的 Web Mercator（EPSG:3857）气象 XYZ 瓦片外，同步开放**未重投影的东亚标准等经纬度（EPSG:4326）原始气象物理场导出接口**，面向需要自定义投影、自定义色带、3D 地球渲染、GIS 叠加与数值计算的开发者。

## 瓦片 API vs 原始格点 API 选型

| 维度 | 气象瓦片 API (`/api/v1/meteo/tiles/*`) | 原始格点 API (`/api/v1/meteo/grid/*`) |
| :--- | :--- | :--- |
| **坐标系** | 固定 Web Mercator（`EPSG:3857`）XYZ 切片 | 原生等经纬度（`EPSG:4326` / WGS-84） |
| **典型场景** | 高德 / 天地图 / Leaflet / Mapbox 2D 地图 3 行代码叠加 | Cesium 3D 球面、Albers / Lambert 中国投影、QGIS / ArcGIS、WebGL 自定义色带与粒子风场、Python / NumPy 算法 |
| **是否二次插值** | 服务端双线性重采样至墨卡托 256×256 像素 | 零投影变形，直出模型原生规则网格物理值 |
| **输出格式** | `webp` / `png`（`visual` 彩色与 `data` 数值双模） | `png`（无损数据图）、`bin`（gzip 浮点二进制）、`tif`（标准 GeoTIFF）、`json`（受限小区域） |
| **区域裁剪** | 按 `z/x/y` 瓦片号拉取 | 支持任意 `bbox=west,south,east,north` 与 `stride=1..8` 抽稀 |

---

## 覆盖范围与数据源

- **统一空间范围**：东亚 `65°E–150°E, 0°N–60°N`（覆盖中国陆地与近海、南海诸岛、日韩及西太台风源区）。
- **数组行序约定**：所有导出格式统一按标准图像与 GIS 行序输出——**北向南（`row 0 = north`）、西向东（`col 0 = west`）**：
  - 第 `col` 列经度：`lon(col) = west + col * dx`（`col = 0 .. width - 1`）
  - 第 `row` 行纬度：`lat(row) = north - row * dy`（`row = 0 .. height - 1`）

| 数据源 ID | 说明 | 东亚原生网格 | 支持要素 |
| :--- | :--- | :--- | :--- |
| `ifs01`（默认） | ECMWF IFS 0.1° (~9 km，CC-BY-4.0) | `851 × 601`（`0.1°`） | `temperature`, `wind`, `wind_100m`, `precipitation`, `humidity`, `pressure`, `cloud`, `radiation` |
| `grapes` | CMA GRAPES 0.125° (~13 km，CC-BY-4.0) | `681 × 481`（`0.125°`） | `temperature`, `wind`, `precipitation`, `humidity`, `pressure`, `cloud` |
| `ifs025` | ECMWF IFS 0.25° (~25 km，CC-BY-4.0) | `341 × 241`（`0.25°`） | `temperature`, `wind`, `precipitation`, `humidity`, `pressure`, `cloud` |
| `aifs` | ECMWF AIFS 0.25° 15 天 AI 模式（CC-BY-4.0） | `341 × 241`（`0.25°`） | `temperature`, `wind`, `precipitation`, `humidity`, `pressure`, `cloud` |
| `nowcast` | 东亚短临降水融合 0.04° (~4 km，56h 92 帧) | 整幅默认 `stride=2`（`~0.08°`）；传 `bbox` 自动保留 `0.04°` 原精度 | `precip_nowcast` |

> 葵花-9 号静止卫星为光学观测影像，请继续通过瓦片接口 `/api/v1/meteo/tiles/himawari9/...` 访问。

---

## 接口清单

### 1. 查询能力目录

```http
GET /api/v1/meteo/grid/catalog?apikey={YOUR_TOKEN}
```

返回全部支持原始格点导出的模型列表、各模型当前起报批次状态、原生网格规格、支持格式与限额信息。

### 2. 查询单模型/要素元数据与时间轴

```http
GET /api/v1/meteo/grid/meta?model=ifs01&layer=temperature&apikey={YOUR_TOKEN}
```

返回最新 `run_key`、可用时刻列表 `times[]`、推荐帧 `default_ts`、`variables`、`native_grid`、`data_encoding`（含 `min/max/unit` 解码区间）与 `grid_url_template`。

### 3. 导出单帧原始格点

```http
GET /api/v1/meteo/grid/{model}/{layer}/{run}/{ts}.{format}
```

**路径与查询参数**：

| 参数 | 位置 | 必填 | 默认值 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `model` | path | 是 | — | `auto` / `ifs01` / `grapes` / `ifs025` / `aifs` / `nowcast` |
| `layer` | path | 是 | — | 对应数据源支持的要素 ID |
| `run` | path | 是 | — | 起报批次键（如 `20261231T0000`，填固定值可命中强缓存）或 `latest` |
| `ts` | path | 是 | — | 预报时刻 Token（如 `20261231T0300Z`）或 `latest` |
| `format` | path | 是 | — | `png` / `bin` / `tif` / `json` |
| `bbox` | query | 否 | 东亚全幅 | 区域裁剪：`west,south,east,north`（EPSG:4326，自动与东亚范围求交） |
| `stride` | query | 否 | 自动 | 抽稀步长 `1..8`（常规模型默认 `1`；`nowcast` 未裁整幅默认 `2`） |
| `dtype` | query | 否 | `float32` | 仅 `.bin` 有效：`float32` 或 `float16` |
| `apikey` | query | 否 | — | 支持全能 Token（`qc_live_*`）或前端地图专用 Key（`qc_tile_*` + 域名白名单），亦可用 `Authorization: Bearer` / `X-API-Key` |

---

## 四种输出格式与二进制协议

所有响应均返回完整地理与编码响应头（已通过 CORS `Access-Control-Expose-Headers` 暴露给浏览器）：
- `X-Grid-Model` / `X-Grid-Layer` / `X-Grid-Run` / `X-Grid-Valid`
- `X-Grid-CRS: EPSG:4326`、`X-Grid-Order: north-to-south`
- `X-Grid-Width`、`X-Grid-Height`、`X-Grid-BBox`（`west,south,east,north`）、`X-Grid-Step`（`dx,dy`）、`X-Grid-Stride`
- `X-Grid-Variables`（标量为要素名，风场为 `u,v`）、`X-Data-Encoding`、`X-Data-Unit`

### 1. `.png` — 无损数据编码 PNG（WebGL / Cesium / 自定义投影首选）
- 尺寸即 `(X-Grid-Width, X-Grid-Height)`，零墨卡托变形，单帧东亚 IFS 0.1° 仅 ~150–450 KB。
- **标量要素**（`X-Data-Encoding: rg16-linear`）：
  $$\text{value} = \text{min} + \frac{R \times 256 + G}{65535} \times (\text{max} - \text{min})$$
  其中 `Alpha = 0` 表示缺测，`min`/`max` 取自响应头 `X-Data-Min` / `X-Data-Max`。
- **风矢量要素**（`X-Data-Encoding: uv8-linear`）：
  $$u = \text{min} + \frac{R}{255} \times (\text{max} - \text{min}), \quad v = \text{min} + \frac{G}{255} \times (\text{max} - \text{min}), \quad \text{speed} = \frac{B}{255} \times \text{max}$$

### 2. `.bin` — 行优先浮点二进制（Python / 量化 / GPU 浮点纹理）
- Little-Endian IEEE-754（`<f4` 或 `<f2`），无额外私有文件头，直接按 `(height, width)`（标量）或 `(2, height, width)`（风场：平面 0 为 `u`、平面 1 为 `v`）重塑。
- 请求携带 `Accept-Encoding: gzip` 时自动返回预压缩 gzip 流（`Content-Encoding: gzip`）。

### 3. `.tif` — 标准 GeoTIFF（QGIS / ArcGIS / GDAL / rasterio）
- 符合 TIFF 6.0 + OGC GeoTIFF 1.1 规范：EPSG:4326、`Float32`、Adobe `DEFLATE` 条带压缩、`GDAL_NODATA = nan`。
- 标量输出 1 波段，风场输出 2 波段（Band 1 = `u`，Band 2 = `v`，Chunky 布局）。
- 像元配准采用 `RasterPixelIsArea`，左上角 Tiepoint 位于 `(west - dx/2, north + dy/2)`，使像元 `(col, row)` 中心严格对准 `(west + col*dx, north - row*dy)`。
- 可直接拖入 QGIS/ArcGIS，或用 `gdalwarp` 转换为任意投影（如中国 Albers、Lambert、CGCS2000）。

### 4. `.json` — 结构化 JSON（小区域裁剪或抽稀）
- 单次限制 **≤ 20,000 格点**（适合按 `bbox` 裁单省/流域或增大 `stride` 后供 ECharts / 轻脚本直接使用）；大区域请使用 `.png` / `.bin` / `.tif`（单次上限 **900,000 格点**）。

---

## 认证、缓存与限流

- **认证兼容**：同时支持个人全能 Token（`qc_live_*`）和「前端瓦片专用 Key」（`qc_tile_*`，支持 Origin/Referer 域名白名单，适合浏览器侧 Cesium / WebGL 直连）。
- **边缘共享缓存**：使用固定 `run` 与 `ts` 且未传自定义 `bbox` 的请求，经 Nginx `auth_request` 鉴权后命中 2 GB 跨用户共享缓存（6 小时有效，返回 `X-Cache-Status: HIT/MISS`）。
- **独立限流配额**：
  - 整幅标准格点：默认 **120 次/分钟、5,000 次/日**；
  - 自定义 `bbox` 动态裁剪：默认 **30 次/分钟、1,000 次/日**。
