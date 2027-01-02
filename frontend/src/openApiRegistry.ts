/** 晴川观象开放平台声明式 API 产品目录与文档注册表（高德开放平台式可扩展架构）。
 *
 * 扩展新产品线或新接口时，只需在 API_PRODUCT_LINES 中追加一条声明，
 * 左侧产品树、产品总览矩阵、全文检索、正文参数表、多语言代码示例与右侧 TOC 均自动渲染。
 */

export interface ApiParamSpec {
  name: string;
  location: 'path' | 'query' | 'header';
  type: string;
  required: boolean;
  defaultVal?: string;
  description: string;
}

export interface ApiFieldSpec {
  name: string;
  type: string;
  description: string;
}

export interface ApiCodeTab {
  id: string;
  label: string;
  code: (origin: string, token: string) => string;
}

export interface ApiDocNote {
  title: string;
  items: string[];
}

export interface ApiDocPage {
  id: string;
  productId: string;
  title: string;
  badge?: string;
  summary: string;
  method?: 'GET' | 'POST';
  path?: string;
  auth?: 'public' | 'token';
  rateLimit?: string;
  kind?: 'overview' | 'endpoint' | 'dictionary' | 'errors' | 'guide';
  params?: ApiParamSpec[];
  responseFields?: ApiFieldSpec[];
  responseHeaders?: ApiFieldSpec[];
  examples?: ApiCodeTab[];
  sampleResponse?: string;
  notes?: ApiDocNote[];
  /** 可选快捷跳转：去示例中心或在线调试体验当前接口 */
  actionLink?: {
    label: string;
    targetTab: 'demo' | 'playground' | 'console';
    hashQuery?: string;
  };
}

export interface ApiProductLine {
  id: string;
  name: string;
  shortName: string;
  badge?: string;
  summary: string;
  highlights: string[];
  docs: ApiDocPage[];
}

export interface TileCodeContext {
  origin: string;
  token: string;
  model: string;
  layer: string;
  runKey: string;
  ts: string;
  ext?: 'webp' | 'png';
  mode?: 'visual' | 'data';
}

/** 生成四大主流地图 SDK + cURL 的东亚气象瓦片接入代码（文档中心与示例中心共用） */
export function buildTileIntegrationSnippets(ctx: TileCodeContext): { id: string; label: string; code: string }[] {
  const ext = ctx.ext ?? (ctx.mode === 'data' ? 'png' : 'webp');
  const modeQ = ctx.mode === 'data' ? 'mode=data&' : '';
  const base = `${ctx.origin}/api/v1/meteo/tiles`;

  return [
    {
      id: 'amap',
      label: '高德地图 AMap',
      code: `const API_KEY = "${ctx.token}";
const BASE = "${base}";

// 1. 获取最新起报批次与可用时间轴
const meta = await fetch(
  \`\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}\`
).then((r) => r.json());

// 2. 叠加晴川东亚气象瓦片图层（EPSG:3857，范围外自动 204 透明）
const weatherLayer = new AMap.TileLayer({
  tileUrl:
    \`\${BASE}/\${meta.model}/\${meta.layer}/\${meta.run_key}/\${meta.default_ts}\` +
    \`/[z]/[x]/[y].${ext}?${modeQ}apikey=\${API_KEY}\`,
  opacity: 0.78,
  zIndex: 120,
  zooms: [meta.min_zoom, meta.max_zoom],
});
map.add(weatherLayer);`,
    },
    {
      id: 'maplibre',
      label: 'MapLibre GL',
      code: `const API_KEY = "${ctx.token}";
const BASE = "${base}";

const meta = await fetch(
  \`\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}\`
).then((r) => r.json());

map.addSource("qc-weather", {
  type: "raster",
  tiles: [
    \`\${BASE}/\${meta.model}/\${meta.layer}/\${meta.run_key}/\${meta.default_ts}\` +
      \`/{z}/{x}/{y}.${ext}?${modeQ}apikey=\${API_KEY}\`,
  ],
  tileSize: 256,
  bounds: meta.bounds, // [65, 0, 150, 60]
  minzoom: meta.min_zoom,
  maxzoom: meta.max_zoom,
  attribution: meta.attribution,
});

map.addLayer({
  id: "qc-weather-layer",
  type: "raster",
  source: "qc-weather",
  paint: { "raster-opacity": 0.78 },
});`,
    },
    {
      id: 'leaflet',
      label: 'Leaflet',
      code: `const API_KEY = "${ctx.token}";
const BASE = "${base}";

const meta = await fetch(
  \`\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}\`
).then((r) => r.json());

const tileUrl =
  \`\${BASE}/\${meta.model}/\${meta.layer}/\${meta.run_key}/\${meta.default_ts}\` +
  \`/{z}/{x}/{y}.${ext}?${modeQ}apikey=\${API_KEY}\`;

L.tileLayer(tileUrl, {
  tileSize: 256,
  opacity: 0.78,
  minZoom: meta.min_zoom,
  maxZoom: meta.max_zoom,
  bounds: [[meta.bounds[1], meta.bounds[0]], [meta.bounds[3], meta.bounds[2]]],
  crossOrigin: "anonymous",
  attribution: meta.attribution,
}).addTo(map);`,
    },
    {
      id: 'curl',
      label: 'cURL',
      code: `API_KEY="${ctx.token}"
BASE="${base}"

# 1. 获取时间轴与最新起报批次
curl -s "\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}" \\
  | jq '{model, layer, run_key, default_ts, frame_count}'

# 2. 拉取单张东亚气象瓦片（例：北京附近 z=5, x=26, y=12）
curl -i "\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}/5/26/12.${ext}?${modeQ}apikey=\${API_KEY}" \\
  -o tile_5_26_12.${ext}`,
    },
  ];
}

/** 生成多投影 / 原始格点（EPSG:4326）接入代码：Cesium 3D、WebGL、Python Cartopy、GDAL GeoTIFF 与 cURL */
export function buildGridIntegrationSnippets(ctx: TileCodeContext): { id: string; label: string; code: string }[] {
  const base = `${ctx.origin}/api/v1/meteo/grid`;
  const isWind = ctx.layer === 'wind' || ctx.layer === 'wind_100m';
  const decodeBlock = isWind
    ? `  // 风矢量 (uv8-linear)：R=u, G=v, B=speed, A=0 表示缺测
  const u = min + (r / 255) * (max - min);
  const v = min + (g / 255) * (max - min);
  const speed = Math.hypot(u, v);`
    : `  // 标量要素 (rg16-linear)：16-bit 高精度线性反解，A=0 表示缺测
  const value = min + ((r * 256 + g) / 65535) * (max - min);`;
  const pythonRead = isWind
    ? `arr = np.frombuffer(r.content, dtype="<f4").reshape(2, h, w)  # (u, v) 北向南
u, v = arr[0], arr[1]
field = np.hypot(u, v)`
    : `field = np.frombuffer(r.content, dtype="<f4").reshape(h, w)  # (height, width) 北向南`;

  return [
    {
      id: 'cesium',
      label: 'Cesium 3D 球面',
      code: `const API_KEY = "${ctx.token}";
const BASE = "${base}";

// 1. 拉取东亚 EPSG:4326 原始格点元数据（无 Web Mercator 变形）
const meta = await fetch(
  \`\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}\`
).then((r) => r.json());

// 2. 拉取整幅 EPSG:4326 无损数据 PNG（可自由贴合 3D 球面或传入自定义 Shader 配色）
const gridUrl =
  \`\${BASE}/\${meta.model}/\${meta.layer}/\${meta.run_key}/\${meta.default_ts}.png?apikey=\${API_KEY}\`;
const resp = await fetch(gridUrl);
const [west, south, east, north] = resp.headers.get("X-Grid-BBox").split(",").map(Number);

// 可将 resp.blob() 解码并渲染为自定义色带 Canvas 后直接贴到 Cesium 3D 地球
const provider = new Cesium.SingleTileImageryProvider({
  url: URL.createObjectURL(await resp.blob()),
  rectangle: Cesium.Rectangle.fromDegrees(west, south, east, north),
});
viewer.imageryLayers.addImageryProvider(provider);`,
    },
    {
      id: 'webgl',
      label: 'WebGL / 自定义色带',
      code: `const API_KEY = "${ctx.token}";
const BASE = "${base}";

// 单次请求整幅东亚 EPSG:4326 原始数据纹理（北向南、西向东，可直接上传 WebGL2 纹理）
const resp = await fetch(
  \`\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.png?apikey=\${API_KEY}\`
);
const width = Number(resp.headers.get("X-Grid-Width"));
const height = Number(resp.headers.get("X-Grid-Height"));
const [west, south, east, north] = resp.headers.get("X-Grid-BBox").split(",").map(Number);
const min = Number(resp.headers.get("X-Data-Min"));
const max = Number(resp.headers.get("X-Data-Max"));

const bmp = await createImageBitmap(await resp.blob());
const canvas = new OffscreenCanvas(width, height);
const ctx2d = canvas.getContext("2d");
ctx2d.drawImage(bmp, 0, 0);
const pixels = ctx2d.getImageData(0, 0, width, height).data;

// 任意经纬度 (lon, lat) 按等经纬度直接映射行列，零墨卡托反算开销
function sample(lon, lat) {
  const col = Math.round(((lon - west) / (east - west)) * (width - 1));
  const row = Math.round(((north - lat) / (north - south)) * (height - 1));
  const i = (row * width + col) * 4;
  const [r, g, b, a] = [pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]];
  if (a === 0) return null;
${decodeBlock}
  return ${isWind ? '{ u, v, speed }' : 'value'};
}`,
    },
    {
      id: 'cartopy',
      label: 'Python Cartopy 兰伯特',
      code: `import numpy as np
import requests
import matplotlib.pyplot as plt
import cartopy.crs as ccrs

API_KEY = "${ctx.token}"
url = "${base}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.bin"
r = requests.get(url, params={"dtype": "float32"}, headers={"Authorization": f"Bearer {API_KEY}"}, timeout=20)
r.raise_for_status()

w, h = int(r.headers["X-Grid-Width"]), int(r.headers["X-Grid-Height"])
west, south, east, north = map(float, r.headers["X-Grid-BBox"].split(","))
${pythonRead}
lons = np.linspace(west, east, w)
lats = np.linspace(north, south, h)  # 行序严格北向南

# 任意投影绘制（例：中国标准兰伯特正形圆锥投影 LambertConformal）
proj = ccrs.LambertConformal(central_longitude=105, standard_parallels=(25, 47))
fig, ax = plt.subplots(figsize=(9, 7), subplot_kw={"projection": proj})
ax.set_extent([73, 136, 17, 54], crs=ccrs.PlateCarree())
ax.pcolormesh(lons, lats, field, transform=ccrs.PlateCarree(), shading="auto", cmap="turbo")
ax.coastlines()
plt.savefig("china_lambert.png", dpi=150, bbox_inches="tight")`,
    },
    {
      id: 'gdal',
      label: 'GDAL / QGIS GeoTIFF',
      code: `API_KEY="${ctx.token}"
BASE="${base}"

# 1. 直接下载标准 EPSG:4326 Float32 DEFLATE GeoTIFF（QGIS / ArcGIS 拖入即识别投影与物理值）
curl -sL "\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.tif?apikey=\${API_KEY}" \\
  -o ${ctx.model}_${ctx.layer}.tif

# 2. 用 GDAL 一行重投影至中国 Albers 等积或 CGCS2000 投影
gdalwarp -t_srs "+proj=aea +lat_1=25 +lat_2=47 +lon_0=105 +datum=WGS84" \\
  -r bilinear -co COMPRESS=DEFLATE \\
  ${ctx.model}_${ctx.layer}.tif ${ctx.model}_${ctx.layer}_albers.tif`,
    },
    {
      id: 'curl',
      label: 'cURL',
      code: `API_KEY="${ctx.token}"
BASE="${base}"

# 1. 查询可用起报批次、EPSG:4326 网格维度与导出模板
curl -s "\${BASE}/meta?model=${ctx.model}&layer=${ctx.layer}&apikey=\${API_KEY}" \\
  | jq '{model, layer, run_key, default_ts, crs, native_grid}'

# 2. 下载整幅东亚无损数据 PNG（WebGL/Cesium 推荐）或 gzip 浮点二进制
curl -i "\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.png?apikey=\${API_KEY}" -o grid.png
curl --compressed -i "\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.bin?dtype=float16&apikey=\${API_KEY}" -o grid.bin

# 3. 按 bbox 裁剪四川区域导出 JSON（west,south,east,north）
curl -s "\${BASE}/${ctx.model}/${ctx.layer}/${ctx.runKey}/${ctx.ts}.json?bbox=97,26,109,34&apikey=\${API_KEY}" | jq '{grid, stats}'`,
    },
  ];
}

export const API_PRODUCT_LINES: ApiProductLine[] = [
  {
    id: 'guide',
    name: '平台指南',
    shortName: '指南',
    summary: '产品能力总览、Token 认证方式、限流规格与错误码速查。',
    highlights: ['统一 Token', 'UTF-8 JSON + WebP/PNG/GeoTIFF', 'OpenAPI 3.1'],
    docs: [
      {
        id: 'overview',
        productId: 'guide',
        title: '产品总览',
        kind: 'overview',
        summary: '晴川观象开放平台提供东亚气象瓦片与 EPSG:4326 原始格点、城市实况预警、多模型数值预报、电力现货电价与新能源功率预测，一套 Token 全量通用。',
      },
      {
        id: 'auth-and-limits',
        productId: 'guide',
        title: '身份认证与配额',
        kind: 'guide',
        summary: '登录后自动生成个人专属 Token，REST API、气象瓦片、原始格点、CLI 与 Remote MCP 共用同一凭据。',
        params: [
          { name: 'Authorization', location: 'header', type: 'string', required: false, description: '推荐方式：Bearer <YOUR_TOKEN>' },
          { name: 'X-API-Key', location: 'header', type: 'string', required: false, description: '自定义 Header 传参，等效于 Bearer' },
          { name: 'apikey', location: 'query', type: 'string', required: false, description: 'Query 传参，适合地图 TileLayer / Cesium / WebGL 浏览器直连' },
        ],
        notes: [
          {
            title: '调用额度与并发规格',
            items: [
              '常规 JSON 数据接口：个人默认 120 次/分钟、200,000 次/日',
              '东亚气象瓦片接口：地图专用独立桶 3,600 张/分钟（60 QPS）、200,000 张/日，支持高并发地图拖拽与时间轴连续播放',
              '东亚原始格点接口（/api/v1/meteo/grid/*）：整幅标准格点 120 次/分钟（5,000 次/日），自定义 bbox 动态裁剪 30 次/分钟（1,000 次/日）',
              '前端地图站点建议在控制台创建「前端瓦片专用 Key」（qc_tile_*），仅限访问 /api/v1/meteo/tiles/* 与 /api/v1/meteo/grid/*，支持配置 Referer / Origin 域名白名单（如 *.example.com、localhost）',
              '所有响应均附带 X-RateLimit-Limit-Minute 与 X-RateLimit-Remaining-Minute 响应头',
            ],
          },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# 推荐：通过 Authorization Bearer Header 认证
curl -sG "${origin}/api/v1/meteo/weather" \\
  --data-urlencode "city=北京" -d "days=7" \\
  -H "Authorization: Bearer ${token}"

# 地图瓦片推荐：通过 URL Query 参数认证
curl -s "${origin}/api/v1/meteo/tiles/ifs01/temperature/latest/latest/5/26/12.webp?apikey=${token}" -o tile.webp

# 原始格点导出（EPSG:4326 GeoTIFF，支持任意投影重采样）
curl -s "${origin}/api/v1/meteo/grid/ifs01/temperature/latest/latest.tif?apikey=${token}" -o temp_ea.tif`,
          },
          {
            id: 'python',
            label: 'Python',
            code: (origin, token) => `import requests

headers = {"Authorization": "Bearer ${token}"}
r = requests.get(
    "${origin}/api/v1/meteo/weather",
    params={"city": "北京", "days": 7, "hours": 24},
    headers=headers,
    timeout=15,
)
r.raise_for_status()
data = r.json()
print(data["location"]["display_name"], data["now"]["text"], f"{data['now']['temp']}°C")`,
          },
        ],
        actionLink: { label: '前往控制台获取 Token', targetTab: 'console' },
      },
      {
        id: 'errors',
        productId: 'guide',
        title: '错误码参考',
        kind: 'errors',
        summary: '标准 HTTP 状态码与错误 JSON 响应结构（{"error": true, "reason": "...", "detail": "..."}）。',
      },
    ],
  },
  {
    id: 'tiles',
    name: '瓦片与格点 API',
    shortName: '瓦片/格点',
    badge: 'NEW',
    summary: '东亚高分辨率（ECMWF 9 km）气象图层双轨供给：提供开箱即用的 EPSG:3857 XYZ 瓦片，以及支持任意投影与自定义渲染的 EPSG:4326 原始物理格点（PNG / Binary / GeoTIFF / JSON）。',
    highlights: ['ECMWF 0.1° (9km)', 'XYZ 瓦片', 'EPSG:4326 原始格点'],
    docs: [
      {
        id: 'tiles-meta',
        productId: 'tiles',
        title: '目录与时间轴元数据',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/tiles/meta',
        auth: 'token',
        rateLimit: '3,600 次/分钟（与瓦片共享桶）',
        summary: '单次返回指定数据源与图层的最新起报批次、可用预报/观测时间轴、瓦片模板、边界与色带图例。',
        params: [
          { name: 'model', location: 'query', type: 'string', required: false, defaultVal: 'auto', description: '数据源：auto（优先 ifs01，冷启动自动回退 grapes/ifs025）、ifs01、grapes、ifs025、aifs、nowcast、himawari9' },
          { name: 'layer', location: 'query', type: 'string', required: false, defaultVal: 'temperature', description: '图层 ID：precip_nowcast、temperature、wind、wind_100m、precipitation、humidity、pressure、cloud、radiation、sat_truecolor、sat_infrared' },
          { name: 'apikey', location: 'query', type: 'string', required: false, description: '全能 API Token 或前端瓦片专用 Key（亦可通过 Authorization: Bearer 或 X-API-Key 传入）' },
        ],
        responseFields: [
          { name: 'model', type: 'string', description: '实际生效的数据源 ID（如 ifs01）' },
          { name: 'run_key', type: 'string', description: '固定起报批次键（如 20261231T0000），填入瓦片路径 {run} 可命中强缓存' },
          { name: 'default_ts', type: 'string', description: '默认推荐时刻 Token（填入瓦片路径 {ts}）' },
          { name: 'times[]', type: 'array', description: '全部可用帧数组，每项含 ts（URL Token）与 iso（UTC ISO 时间）' },
          { name: 'bounds', type: 'number[4]', description: '东亚覆盖范围 [west, south, east, north] = [65, 0, 150, 60]' },
          { name: 'tile_url_template', type: 'string', description: '标准 XYZ 瓦片模板地址' },
          { name: 'legend', type: 'object', description: '色带节点 stops、量程 min/max、单位与 mode=data 数值解码公式' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `API_KEY="${token}"
BASE="${origin}/api/v1/meteo/tiles"

# 1. 查询全部东亚瓦片能力与各数据源实时状态
curl -s "\${BASE}/catalog" -H "Authorization: Bearer \${API_KEY}"

# 2. 查询 ECMWF 9km 气温图层时间轴与图例
curl -s "\${BASE}/meta?model=ifs01&layer=temperature&apikey=\${API_KEY}"

# 3. 单独查询某个图层的色带与数值解码公式
curl -s "\${BASE}/legend/precipitation?apikey=\${API_KEY}"`,
          },
        ],
        sampleResponse: `{
  "model": "ifs01",
  "model_name": "ECMWF IFS 9km（东亚高清）",
  "resolution": "0.1° (~9 km)",
  "layer": "temperature",
  "run_key": "20261231T0000",
  "run_time": "2026-12-31T00:00:00Z",
  "default_ts": "20261231T0000Z",
  "frame_count": 49,
  "bounds": [65.0, 0.0, 150.0, 60.0],
  "min_zoom": 0,
  "max_zoom": 8,
  "tile_url_template": "https://meteo.weishenai.cn/api/v1/meteo/tiles/ifs01/temperature/20261231T0000/{ts}/{z}/{x}/{y}.webp"
}`,
        actionLink: { label: '去示例中心实时预览瓦片', targetTab: 'demo' },
      },
      {
        id: 'tiles-xyz',
        productId: 'tiles',
        title: '标准 XYZ 预报瓦片',
        badge: '9km',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/tiles/{model}/{layer}/{run}/{ts}/{z}/{x}/{y}.{ext}',
        auth: 'token',
        rateLimit: '3,600 张/分钟 · 200,000 张/日',
        summary: '按 EPSG:3857 Web Mercator 标准返回 256×256 东亚气象瓦片；支持彩色可视化（WebP/PNG）与数值编码（无损 PNG），东亚范围外及无降水/晴空瓦片返回 204 No Content。',
        params: [
          { name: 'model', location: 'path', type: 'string', required: true, description: 'ifs01（ECMWF 9km，默认旗舰）、grapes（CMA 13km）、ifs025（ECMWF 25km）、aifs（15 天 AI）、nowcast（短临降水融合 4km / 56h）或 auto' },
          { name: 'layer', location: 'path', type: 'string', required: true, description: 'precip_nowcast / temperature / wind / wind_100m / precipitation / humidity / pressure / cloud / radiation' },
          { name: 'run', location: 'path', type: 'string', required: true, description: '起报批次（如 20261231T0000），支持 latest 别名' },
          { name: 'ts', location: 'path', type: 'string', required: true, description: '预报时刻 Token（如 20261231T0300Z），支持 latest 别名' },
          { name: 'z / x / y', location: 'path', type: 'integer', required: true, description: '标准 XYZ 瓦片缩放与行列号，z ∈ [0, 8]' },
          { name: 'ext', location: 'path', type: 'string', required: true, description: '输出图像格式：webp（推荐，体积小）或 png' },
          { name: 'mode', location: 'query', type: 'string', required: false, defaultVal: 'visual', description: 'visual（彩色叠加图）或 data（无损数值编码 PNG）' },
          { name: 'apikey', location: 'query', type: 'string', required: false, description: '全能 API Token 或前端瓦片专用 Key（浏览器直连推荐使用 qc_tile_* 并配置域名白名单）' },
        ],
        responseHeaders: [
          { name: 'X-Tile-Model / X-Tile-Layer', type: 'string', description: '实际命中的数据源与图层 ID' },
          { name: 'X-Tile-Run / X-Tile-Valid', type: 'string', description: '实际渲染的起报批次与预报时刻' },
          { name: 'X-Data-Encoding', type: 'string', description: 'mode=data 时返回：rg16-linear（标量 16-bit）或 uv8-linear（风矢量 RGB=u/v/speed）' },
          { name: 'X-Data-Min / X-Data-Max / X-Data-Unit', type: 'string', description: 'mode=data 线性反解区间与物理单位' },
          { name: 'Access-Control-Allow-Origin', type: 'string', description: '固定返回 *，支持 WebGL crossOrigin="anonymous" 读取像素' },
        ],
        notes: [
          {
            title: '前端集成安全与 mode=data 数值瓦片解码公式',
            items: [
              '浏览器侧嵌入 AMap / MapLibre / Leaflet 时，推荐在控制台创建「前端瓦片专用 Key」（qc_tile_*）并绑定域名白名单（支持 *.example.com、localhost），避免全能 Token 暴露且防止跨站盗刷',
              '标量要素（rg16-linear）：value = min + ((R * 256 + G) / 65535.0) * (max - min)，Alpha = 0 表示缺测或东亚范围外',
              '风矢量（uv8-linear）：u = -60 + (R / 255.0) * 120，v = -60 + (G / 255.0) * 120，speed = (B / 255.0) * 60（单位 m/s）',
              '新能源专项图层 wind_100m（100m 轮毂风速）与 radiation（短波辐射 GHI）由 ifs01 数据源原生提供',
            ],
          },
        ],
        examples: [
          {
            id: 'amap',
            label: '高德地图 AMap',
            code: (origin, token) =>
              buildTileIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[0].code,
          },
          {
            id: 'maplibre',
            label: 'MapLibre GL',
            code: (origin, token) =>
              buildTileIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[1].code,
          },
          {
            id: 'leaflet',
            label: 'Leaflet',
            code: (origin, token) =>
              buildTileIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[2].code,
          },
          {
            id: 'data-js',
            label: '数值瓦片解码 (JS)',
            code: (origin, token) => `const API_KEY = "${token}";
const BASE = "${origin}/api/v1/meteo/tiles";

// 请求无损 16-bit 标量数值瓦片并还原任意像素精确物理值
const resp = await fetch(
  \`\${BASE}/ifs01/temperature/latest/latest/5/26/12.png?mode=data&apikey=\${API_KEY}\`
);
const min = Number(resp.headers.get("X-Data-Min"));
const max = Number(resp.headers.get("X-Data-Max"));
const bitmap = await createImageBitmap(await resp.blob());
const canvas = new OffscreenCanvas(256, 256);
const ctx = canvas.getContext("2d");
ctx.drawImage(bitmap, 0, 0);
const { data } = ctx.getImageData(128, 128, 1, 1); // 读取中心点像素
if (data[3] > 0) {
  const tempC = min + ((data[0] * 256 + data[1]) / 65535) * (max - min);
  console.log("2m 气温 (°C):", tempC.toFixed(2));
}`,
          },
        ],
        actionLink: { label: '打开瓦片示例中心', targetTab: 'demo' },
      },
      {
        id: 'tiles-nowcast',
        productId: 'tiles',
        title: '短临降水融合瓦片',
        badge: '4km·56h',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/tiles/nowcast/precip_nowcast/{run}/{ts}/{z}/{x}/{y}.webp',
        auth: 'token',
        rateLimit: '3,600 张/分钟 · 200,000 张/日',
        summary: '东亚 56 小时无缝动态降水瓦片（过去 2h 实况 + 未来 2h 每 5 分钟光流外推 + 2–54h 高分数值融合演变），支持彩色视觉 WebP 与 16-bit 数值 PNG。',
        params: [
          { name: 'run', location: 'path', type: 'string', required: true, description: '批次键（如 20261231T1010）或 latest' },
          { name: 'ts', location: 'path', type: 'string', required: true, description: '时刻 Token（支持 latest 自动定位当前实况帧，或从 /tiles/meta 获取 92 帧时间轴）' },
          { name: 'z / x / y', location: 'path', type: 'integer', required: true, description: '缩放层级 z ∈ [0, 8]' },
          { name: 'mode', location: 'query', type: 'string', required: false, defaultVal: 'visual', description: 'visual（彩色雨云，无雨透明返回 204）或 data（16-bit 降水率 mm/h 无损 PNG）' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `API_KEY="${token}"
BASE="${origin}/api/v1/meteo/tiles"

# 1. 获取 56 小时短临降水时间轴与当前基准帧
curl -s "\${BASE}/meta?model=nowcast&layer=precip_nowcast&apikey=\${API_KEY}"

# 2. 获取当前实况降水瓦片 (z=5, x=26, y=13)
curl -s "\${BASE}/nowcast/precip_nowcast/latest/latest/5/26/13.webp?apikey=\${API_KEY}" -o rain.webp`,
          },
        ],
        actionLink: { label: '预览 56 小时短临降水瓦片', targetTab: 'demo', hashQuery: 'model=nowcast&layer=precip_nowcast' },
      },
      {
        id: 'tiles-satellite',
        productId: 'tiles',
        title: '葵花-9 卫星实况瓦片',
        badge: '10m实况',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/tiles/himawari9/{layer}/live/{ts}/{z}/{x}/{y}.webp',
        auth: 'token',
        rateLimit: '3,600 张/分钟 · 200,000 张/日',
        summary: '日本气象厅葵花-9 号静止气象卫星全圆盘观测的东亚 XYZ 切片，每 10 分钟滚动保留近 6 小时（36 帧），提供真彩色与 B13 红外双通道。',
        params: [
          { name: 'layer', location: 'path', type: 'string', required: true, description: 'sat_truecolor（真彩色可见光）或 sat_infrared（10.4 μm B13 红外亮温）' },
          { name: 'ts', location: 'path', type: 'string', required: true, description: '观测时间戳 YYYYMMDDHHMMSS（如 20261231030000）或 latest' },
          { name: 'z / x / y', location: 'path', type: 'integer', required: true, description: '缩放层级 z ∈ [0, 6]' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `API_KEY="${token}"
BASE="${origin}/api/v1/meteo/tiles"

# 1. 获取近 6 小时葵花-9 真彩色可用帧列表
curl -s "\${BASE}/meta?model=himawari9&layer=sat_truecolor&apikey=\${API_KEY}"

# 2. 获取最新一帧东亚中心瓦片 (z=4, x=13, y=6)
curl -s "\${BASE}/himawari9/sat_truecolor/live/latest/4/13/6.webp?apikey=\${API_KEY}" -o sat.webp`,
          },
        ],
        actionLink: { label: '预览葵花-9 实时云图瓦片', targetTab: 'demo', hashQuery: 'model=himawari9&layer=sat_infrared' },
      },
      {
        id: 'grid-meta',
        productId: 'tiles',
        title: '原始格点目录与元数据',
        badge: 'EPSG:4326',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/grid/meta',
        auth: 'token',
        rateLimit: '120 次/分钟 · 5,000 次/日',
        summary: '查询东亚未重投影（EPSG:4326）原始气象格点的最新起报批次、可用时间轴、原生网格维度、变量清单与导出模板；另提供 /api/v1/meteo/grid/catalog 返回全模型清单。',
        params: [
          { name: 'model', location: 'query', type: 'string', required: false, defaultVal: 'auto', description: '数据源：auto / ifs01 / grapes / ifs025 / aifs / nowcast（不支持卫星光学影像）' },
          { name: 'layer', location: 'query', type: 'string', required: false, defaultVal: 'temperature', description: '气象要素 ID：temperature、wind、wind_100m、precipitation、humidity、pressure、cloud、radiation、precip_nowcast' },
          { name: 'apikey', location: 'query', type: 'string', required: false, description: '全能 API Token 或前端瓦片专用 Key（qc_tile_*，支持域名白名单）' },
        ],
        responseFields: [
          { name: 'crs / order', type: 'string', description: '固定返回 EPSG:4326 与 north-to-south（第 0 行位于北边界 north，第 0 列位于西边界 west）' },
          { name: 'variables[]', type: 'string[]', description: '导出的物理量顺序：标量为 [layer]，风场为 ["u", "v"]' },
          { name: 'native_grid', type: 'object', description: '东亚原生网格尺寸（width/height）、经纬度范围与步长（dx/dy）' },
          { name: 'run_key / default_ts / times[]', type: 'object', description: '固定批次键、默认推荐帧与完整时间轴，填入路径可命中强缓存' },
          { name: 'grid_url_template', type: 'string', description: '原始格点导出模板地址（{format} 可取 png / bin / tif / json）' },
          { name: 'data_encoding', type: 'object', description: '.png 数值图的线性编码类型与 min/max/unit 反解参数' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `API_KEY="${token}"
BASE="${origin}/api/v1/meteo/grid"

# 1. 获取全部支持原始格点导出的模型能力清单
curl -s "\${BASE}/catalog?apikey=\${API_KEY}" | jq '{crs, order, formats, models: [.models[] | {id, resolution, native_grid}]}'

# 2. 获取 ECMWF 9km 100m 风场的起报批次、时间轴与导出模板
curl -s "\${BASE}/meta?model=ifs01&layer=wind_100m&apikey=\${API_KEY}"`,
          },
        ],
        sampleResponse: `{
  "model": "ifs01",
  "model_name": "ECMWF IFS 9km（东亚高清）",
  "resolution": "0.1° (~9 km)",
  "layer": "temperature",
  "unit": "°C",
  "variables": ["temperature"],
  "run_key": "20261231T0000",
  "default_ts": "20261231T0300Z",
  "crs": "EPSG:4326",
  "order": "north-to-south",
  "native_grid": { "west": 65.0, "south": 0.0, "east": 150.0, "north": 60.0, "dx": 0.1, "dy": 0.1, "width": 851, "height": 601 },
  "formats": ["png", "bin", "tif", "json"],
  "grid_url_template": "https://meteo.weishenai.cn/api/v1/meteo/grid/ifs01/temperature/20261231T0000/{ts}.{format}"
}`,
        actionLink: { label: '在示例中心获取格点代码', targetTab: 'demo' },
      },
      {
        id: 'grid-raw',
        productId: 'tiles',
        title: '原始气象格点导出',
        badge: '任意投影',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/grid/{model}/{layer}/{run}/{ts}.{format}',
        auth: 'token',
        rateLimit: '整幅 120 次/分钟（5,000/日）· bbox 裁剪 30 次/分钟（1,000/日）',
        summary: '直出未重投影的东亚标准 EPSG:4326 规则网格物理场（北向南、西向东），支持无损数据 PNG、gzip 浮点二进制、标准 GeoTIFF 与小区域 JSON，彻底摆脱固定 Web Mercator 投影限制，适合 Cesium 3D 球面、Albers/Lambert 中国投影、QGIS/GDAL 与自定义 WebGL 渲染。',
        params: [
          { name: 'model', location: 'path', type: 'string', required: true, description: 'ifs01（ECMWF 9km）、grapes（CMA 13km）、ifs025、aifs、nowcast（4km 短临降水）或 auto' },
          { name: 'layer', location: 'path', type: 'string', required: true, description: 'temperature / wind / wind_100m / precipitation / humidity / pressure / cloud / radiation / precip_nowcast' },
          { name: 'run', location: 'path', type: 'string', required: true, description: '起报批次键（如 20261231T0000，命中 6 小时共享缓存）或 latest' },
          { name: 'ts', location: 'path', type: 'string', required: true, description: '预报时刻 Token（如 20261231T0300Z）或 latest' },
          { name: 'format', location: 'path', type: 'string', required: true, description: 'png（EPSG:4326 无损数据图）、bin（float32/float16 二进制）、tif（标准 GeoTIFF）、json（<= 20,000 点）' },
          { name: 'bbox', location: 'query', type: 'string', required: false, description: '可选区域裁剪 west,south,east,north（EPSG:4326，如四川 97,26,109,34），自动与东亚范围求交' },
          { name: 'stride', location: 'query', type: 'integer', required: false, defaultVal: '自动', description: '抽稀步长 1..8（常规模型默认 1；nowcast 整幅默认 2 即 ~0.08°，传 bbox 裁剪自动恢复原 0.04°）' },
          { name: 'dtype', location: 'query', type: 'string', required: false, defaultVal: 'float32', description: '仅 format=bin 有效：float32（精度完整）或 float16（体积减半）' },
          { name: 'apikey', location: 'query', type: 'string', required: false, description: '支持全能 Token（qc_live_*）或前端瓦片专用 Key（qc_tile_* + 域名白名单）' },
        ],
        responseHeaders: [
          { name: 'X-Grid-CRS / X-Grid-Order', type: 'string', description: '固定 EPSG:4326 与 north-to-south（row 0 = north，col 0 = west）' },
          { name: 'X-Grid-Width / X-Grid-Height', type: 'integer', description: '导出网格的实际列数与行数' },
          { name: 'X-Grid-BBox', type: 'string', description: '实际网格中心起止范围 west,south,east,north（度）' },
          { name: 'X-Grid-Step / X-Grid-Stride', type: 'string', description: '实际经纬步长 dx,dy（度）与生效抽稀步长' },
          { name: 'X-Grid-Variables / X-Grid-DType', type: 'string', description: '变量顺序（标量或 u,v）与 .bin 精度（float32 / float16）' },
          { name: 'X-Data-Encoding / X-Data-Min / X-Data-Max / X-Data-Unit', type: 'string', description: '.png 数值解码协议（rg16-linear / uv8-linear）与物理单位，已全部通过 CORS 暴露给浏览器' },
        ],
        notes: [
          {
            title: '四种导出格式选型与安全护栏',
            items: [
              '.png（推荐前端/Cesium/WebGL）：单帧东亚 IFS 0.1° 仅 ~150–450 KB，浏览器原生零依赖解码入 GPU 纹理；解码公式与瓦片 mode=data 完全一致',
              '.bin（推荐 Python/量化/WebGL 浮点纹理）：无私有文件头，行优先小端 float32/float16（风场按 (2, height, width) 依次排布 u、v 平面），请求带 Accept-Encoding: gzip 自动压缩传输',
              '.tif（推荐 QGIS/ArcGIS/GDAL）：标准 EPSG:4326 Float32 DEFLATE GeoTIFF（风场为 2-band u/v），像元中心严格对齐格点经纬度，可直接 gdalwarp 重投影',
              '.json（推荐小区域脚本/ECharts）：单次限 <= 20,000 格点（需传 bbox 或增大 stride）；二进制/图像格式单次限 <= 900,000 格点；固定批次且不带 bbox 命中 6 小时跨用户共享缓存',
            ],
          },
        ],
        examples: [
          {
            id: 'cesium',
            label: 'Cesium 3D 球面',
            code: (origin, token) =>
              buildGridIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[0].code,
          },
          {
            id: 'webgl',
            label: 'WebGL / 自定义色带',
            code: (origin, token) =>
              buildGridIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[1].code,
          },
          {
            id: 'cartopy',
            label: 'Python Cartopy 兰伯特',
            code: (origin, token) =>
              buildGridIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[2].code,
          },
          {
            id: 'gdal',
            label: 'GDAL / QGIS GeoTIFF',
            code: (origin, token) =>
              buildGridIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[3].code,
          },
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) =>
              buildGridIntegrationSnippets({
                origin,
                token,
                model: 'ifs01',
                layer: 'temperature',
                runKey: 'latest',
                ts: 'latest',
              })[4].code,
          },
        ],
        actionLink: { label: '前往示例中心体验并复制代码', targetTab: 'demo' },
      },
    ],
  },
  {
    id: 'weather',
    name: '城市天气与预警',
    shortName: '天气',
    summary: '覆盖全国 3,577 省市区县的商业级城市实况、分钟级短临降水、7–14 天预报与实时灾害预警。',
    highlights: ['3,577 城 GeoAPI', '分钟级短临降水', '自动附带预警'],
    docs: [
      {
        id: 'weather-nowcast',
        productId: 'weather',
        title: '分钟级短临降水预报',
        badge: '分钟级',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/nowcast',
        auth: 'token',
        summary: '查询东亚（含中国）任意城市或经纬度未来 120 分钟逐分钟降水率（mm/h）、5 分钟原生外推序列、中文降雨起止摘要及 48 小时逐时融合趋势。',
        params: [
          { name: 'city', location: 'query', type: 'string', required: false, description: '城市/区县名，如 上海、杭州、阜阳（与 adcode 或 lat/lon 任选其一）' },
          { name: 'adcode', location: 'query', type: 'string', required: false, description: '6 位国标行政区划码，如 310000' },
          { name: 'latitude / longitude', location: 'query', type: 'number', required: false, description: '东亚坐标（纬度 0–60，经度 65–150），支持简写 lat / lon' },
        ],
        responseFields: [
          { name: 'summary', type: 'string', description: '中文降雨起止提示（如“预计约 20 分钟后开始小雨，峰值 2.4 mm/h”）' },
          { name: 'current', type: 'object', description: '当前降水率 rain_rate_mm_h、中文等级 level 与 is_raining' },
          { name: 'stats_2h', type: 'object', description: '未来 2 小时峰值、峰值时刻、起雨/停雨分钟数与累计降水量' },
          { name: 'minutely[]', type: 'array', description: '未来 120 分钟逐分钟降水率序列（0–119 min）' },
          { name: 'step_5m[]', type: 'array', description: '未来 2 小时每 5 分钟原生光流外推序列（25 帧）' },
          { name: 'hourly_48h[]', type: 'array', description: '未来 0–48 小时连续整点融合降水率趋势（48 小时无跳点）' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -s "${origin}/api/v1/meteo/nowcast?city=上海" \\
  -H "Authorization: Bearer ${token}"`,
          },
          {
            id: 'python',
            label: 'Python',
            code: (origin, token) => `import requests

r = requests.get(
    "${origin}/api/v1/meteo/nowcast",
    params={"latitude": 31.23, "longitude": 121.47},
    headers={"Authorization": "Bearer ${token}"},
    timeout=15,
).json()
print(r["summary"], "当前:", r["current"]["rain_rate_mm_h"], "mm/h")`,
          },
        ],
        sampleResponse: `{
  "obs_time": "2026-12-31T10:10Z",
  "resolution_km": 4,
  "summary": "预计约 20 分钟后开始小雨（峰值 2.4 mm/h）",
  "current": { "rain_rate_mm_h": 0.0, "level": "无雨", "is_raining": false },
  "stats_2h": { "peak_mm_h": 2.4, "peak_in_minutes": 45, "rain_start_in_minutes": 20, "accumulated_mm": 1.65 },
  "minutely": [{ "minute": 0, "time": "2026-12-31T10:10Z", "rain_rate_mm_h": 0.0 }]
}`,
        actionLink: { label: '在在线调试中体验', targetTab: 'playground', hashQuery: 'tab=nowcast' },
      },
      {
        id: 'weather-cities',
        productId: 'weather',
        title: '城市模糊搜索 (GeoAPI)',
        badge: '公开',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/cities',
        auth: 'public',
        summary: '覆盖全国 3,577 个省/市/区县的模糊检索，支持中文名、拼音、民族自治县、adcode 与重名消歧。',
        params: [
          { name: 'q', location: 'query', type: 'string', required: true, description: '关键词、拼音或 6 位 adcode（如 朝阳 / chaoyang / 110105）' },
          { name: 'limit', location: 'query', type: 'integer', required: false, defaultVal: '10', description: '返回条数，1–50' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin) => `curl -sG "${origin}/api/v1/meteo/cities" --data-urlencode "q=朝阳" -d "limit=5"`,
          },
        ],
        actionLink: { label: '在在线调试中体验', targetTab: 'playground', hashQuery: 'tab=weather' },
      },
      {
        id: 'weather-city',
        productId: 'weather',
        title: '商业级城市天气',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/weather',
        auth: 'token',
        summary: '一次返回当前实况、当地生效预警、未来 1–14 天逐日（含日出日落）、0–72 小时逐时预报与 5 项生活指数。',
        params: [
          { name: 'city / adcode', location: 'query', type: 'string', required: false, description: '城市名或行政区划代码（与经纬度二选一）' },
          { name: 'latitude / longitude', location: 'query', type: 'number', required: false, description: '经纬度坐标（兼容 lat / lon 别名）' },
          { name: 'days', location: 'query', type: 'integer', required: false, defaultVal: '7', description: '逐日预报天数，1–14' },
          { name: 'hours', location: 'query', type: 'integer', required: false, defaultVal: '24', description: '逐小时预报长度，0–72（0 省略逐时）' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -sG "${origin}/api/v1/meteo/weather" \\
  --data-urlencode "city=北京" -d "days=7" -d "hours=24" \\
  -H "Authorization: Bearer ${token}"`,
          },
          {
            id: 'python',
            label: 'Python',
            code: (origin, token) => `import requests

resp = requests.get(
    "${origin}/api/v1/meteo/weather",
    headers={"Authorization": "Bearer ${token}"},
    params={"city": "北京", "days": 7, "hours": 24},
    timeout=15,
)
data = resp.json()
print(data["location"]["display_name"], data["now"]["text"], data["now"]["temp"])`,
          },
        ],
        sampleResponse: `{
  "location": { "adcode": "110000", "name": "北京", "display_name": "北京市", "latitude": 39.905, "longitude": 116.4053 },
  "now": { "temp": -4.2, "feels_like": -8.1, "text": "晴", "humidity": 42, "wind_dir": "西北风", "wind_scale": "2级", "pressure": 1034.5 },
  "daily": [ { "date": "2026-12-31", "text": "晴", "temp_min": -10.2, "temp_max": -3.5, "sunrise": "07:36", "sunset": "16:58" } ],
  "warnings": []
}`,
        actionLink: { label: '去在线调试查城市天气', targetTab: 'playground', hashQuery: 'tab=weather' },
      },
      {
        id: 'weather-warnings',
        productId: 'weather',
        title: '全国实时气象预警',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/warnings',
        auth: 'token',
        summary: '全国省/市/区县三级实时气象灾害预警，包含预警正文、等级、灾种与防御指南。',
        params: [
          { name: 'city / adcode', location: 'query', type: 'string', required: false, description: '按城市或区县自动匹配区县/市/省三级预警' },
          { name: 'province', location: 'query', type: 'string', required: false, description: '按省份筛选（如 江苏）' },
          { name: 'level', location: 'query', type: 'string', required: false, description: '预警级别：红 / 橙 / 黄 / 蓝' },
          { name: 'type', location: 'query', type: 'string', required: false, description: '灾种关键词（如 暴雪 / 大风 / 寒潮 / 台风）' },
          { name: 'limit', location: 'query', type: 'integer', required: false, defaultVal: '50', description: '返回条数上限' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -sG "${origin}/api/v1/meteo/warnings" \\
  --data-urlencode "province=江苏" --data-urlencode "level=黄" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试查全国预警', targetTab: 'playground', hashQuery: 'tab=warnings' },
      },
    ],
  },
  {
    id: 'nwp',
    name: '数值预报与历史',
    shortName: '数值',
    summary: 'ECMWF IFS/AIFS、NOAA GFS、CMA GRAPES 四模式单点预报、横向对比、51 成员集合预报与 ERA5 历史再分析。',
    highlights: ['4 大 NWP 模型', '51 成员集合预报', 'ERA5 1940+'],
    docs: [
      {
        id: 'nwp-forecast',
        productId: 'nwp',
        title: '多模型数值天气预报',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/forecast',
        auth: 'token',
        summary: '单点或最多 10 点批量逐时 / 逐日数值预报（最长 14 天），支持 past_days 短期历史回溯与多模型同时返回。',
        params: [
          { name: 'city / adcode / latitude+longitude', location: 'query', type: 'string', required: true, description: '目标位置（支持逗号分隔最多 10 点批量坐标）' },
          { name: 'models', location: 'query', type: 'string', required: false, defaultVal: 'ecmwf_ifs025', description: '模型列表（逗号多选，支持 ifs / aifs / gfs / grapes 别名）' },
          { name: 'hourly / daily', location: 'query', type: 'string', required: false, description: '逐时/逐日要素 ID 列表，见要素字典' },
          { name: 'forecast_days', location: 'query', type: 'integer', required: false, defaultVal: '7', description: '预报天数，1–16' },
          { name: 'past_days', location: 'query', type: 'integer', required: false, defaultVal: '0', description: '过去天数回溯，0–92' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -sG "${origin}/api/v1/meteo/forecast" \\
  --data-urlencode "city=江苏南通" \\
  -d "models=ecmwf_ifs025,cma_grapes_global" \\
  -d "hourly=temperature_2m,wind_speed_100m,shortwave_radiation" \\
  -d "forecast_days=7" -d "timezone=Asia/Shanghai" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试拉预报曲线', targetTab: 'playground', hashQuery: 'tab=forecast' },
      },
      {
        id: 'nwp-compare',
        productId: 'nwp',
        title: '多模型分歧对比',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/compare',
        auth: 'token',
        summary: '横向对比 ECMWF IFS / AIFS / GFS / GRAPES 单要素走势，返回集合均值、各模型极值与最大分歧时刻。',
        params: [
          { name: 'latitude / longitude', location: 'query', type: 'number', required: true, description: '坐标（也支持 city / adcode）' },
          { name: 'variable', location: 'query', type: 'string', required: false, defaultVal: 'temperature_2m', description: '对比气象要素 ID' },
          { name: 'models', location: 'query', type: 'string', required: false, defaultVal: 'ifs,aifs,gfs,grapes', description: '参与对比的模型列表' },
          { name: 'forecast_days', location: 'query', type: 'integer', required: false, defaultVal: '3', description: '对比天数，1–10' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -sG "${origin}/api/v1/meteo/compare" \\
  -d "latitude=41.16" -d "longitude=114.70" \\
  -d "variable=wind_speed_100m" -d "models=ifs,aifs,gfs,grapes" -d "forecast_days=5" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试对比模型', targetTab: 'playground', hashQuery: 'tab=compare' },
      },
      {
        id: 'nwp-ensemble',
        productId: 'nwp',
        title: '51 成员集合预报',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/ensemble',
        auth: 'token',
        summary: '中国区 ECMWF IFS 51 成员集合预报（15°–55°N, 70°–138°E），同时返回 51 路成员与 mean / p10 / p50 / p90 / min / max 分位汇总。',
        params: [
          { name: 'city / latitude+longitude', location: 'query', type: 'string', required: true, description: '中国及周边区域位置' },
          { name: 'hourly', location: 'query', type: 'string', required: false, description: 'temperature_2m / wind_speed_100m / shortwave_radiation / precipitation' },
          { name: 'forecast_days', location: 'query', type: 'integer', required: false, defaultVal: '7', description: '预报天数，1–7' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# 查询 51 成员集合预报与分位置信带
curl -sG "${origin}/api/v1/meteo/ensemble" \\
  --data-urlencode "city=张北" \\
  -d "hourly=wind_speed_100m,temperature_2m" -d "forecast_days=5" \\
  -H "Authorization: Bearer ${token}"

# 查询集合预报最新起报状态（公开）
curl -s "${origin}/api/v1/meteo/ensemble/status"`,
          },
        ],
        actionLink: { label: '去在线调试看概率带', targetTab: 'playground', hashQuery: 'tab=ensemble' },
      },
      {
        id: 'nwp-archive',
        productId: 'nwp',
        title: 'ERA5 历史与 90m 高程',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/archive',
        auth: 'token',
        summary: 'ERA5 历史气象再分析（1940 年至今，单次跨度上限 366 天），另提供 90m DEM 批量海拔高程查询（/api/v1/meteo/elevation，单次最多 100 点）。',
        params: [
          { name: 'latitude / longitude', location: 'query', type: 'string', required: true, description: '坐标或 city / adcode' },
          { name: 'start_date / end_date', location: 'query', type: 'string', required: true, description: '起止日期 YYYY-MM-DD（兼容 start / end）' },
          { name: 'models', location: 'query', type: 'string', required: false, defaultVal: 'era5_seamless', description: '再分析模型' },
          { name: 'hourly', location: 'query', type: 'string', required: false, description: '历史逐时气象要素' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# ERA5 历史再分析
curl -sG "${origin}/api/v1/meteo/archive" \\
  --data-urlencode "city=南京" -d "start_date=2025-07-01" -d "end_date=2025-07-07" \\
  -d "hourly=temperature_2m,shortwave_radiation" \\
  -H "Authorization: Bearer ${token}"

# 90m DEM 批量海拔高程（最多 100 点）
curl -sG "${origin}/api/v1/meteo/elevation" \\
  -d "lat=39.904,29.65" -d "lon=116.407,91.11" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试查 ERA5 历史', targetTab: 'playground', hashQuery: 'tab=archive' },
      },
      {
        id: 'nwp-dictionary',
        productId: 'nwp',
        title: '模型与要素字典',
        kind: 'dictionary',
        summary: '全部数值预报模型 ID / 别名及 hourly 气象要素参数清单，支持实时筛选。',
      },
    ],
  },
  {
    id: 'energy',
    name: '电力交易与新能源',
    shortName: '电力',
    summary: '29 省电力现货出清电价、定量日前电价预测、盘前交易晨报、17,800+ 场站功率预测与全国电网水核电调度。',
    highlights: ['29 省现货电价', '定量 P10/P50/P90', '17,800+ 场站'],
    docs: [
      {
        id: 'energy-spot-price',
        productId: 'energy',
        title: '省级电力现货出清电价',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/spot-price',
        auth: 'token',
        summary: '中国 29 省电力现货日前与实时出清电价（元/MWh），含峰谷价差、均价与分时曲线；另提供可用日期列表 /api/v1/meteo/spot-price/dates。',
        params: [
          { name: 'date', location: 'query', type: 'string', required: false, description: '交易日期 YYYY-MM-DD（留空返回最新交易日）' },
          { name: 'province / area_code', location: 'query', type: 'string', required: false, description: '省份名称或编码（如 江苏 / 山东）' },
          { name: 'include_slots', location: 'query', type: 'boolean', required: false, defaultVal: 'true', description: '是否包含 24/96 点分时电价曲线' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `curl -sG "${origin}/api/v1/meteo/spot-price" \\
  --data-urlencode "province=江苏" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试查现货电价', targetTab: 'playground', hashQuery: 'tab=spot-price' },
      },
      {
        id: 'energy-spot-forecast',
        productId: 'energy',
        title: '日前电价预测与盘前晨报',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/energy/spot-forecast',
        auth: 'token',
        summary: '29 省次日定量日前电价预测（P10/P50/P90 置信带）与储能充放计划；配套每日 08:00 盘前交易晨报 /api/v1/energy/trading-briefing。',
        params: [
          { name: 'province / area_code', location: 'query', type: 'string', required: true, description: '目标省份' },
          { name: 'date', location: 'query', type: 'string', required: false, description: '目标交易日 YYYY-MM-DD' },
          { name: 'model', location: 'query', type: 'string', required: false, defaultVal: 'ensemble', description: 'ensemble / ifs / aifs / gfs / grapes' },
          { name: 'power_mw / capacity_mwh', location: 'query', type: 'number', required: false, description: '自定义储能装机功率与容量，输出套利充放时段' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# 1. 省级定量日前电价预测 + 储能计划
curl -sG "${origin}/api/v1/energy/spot-forecast" \\
  --data-urlencode "province=山东" -d "power_mw=10" -d "capacity_mwh=20" \\
  -H "Authorization: Bearer ${token}"

# 2. 每日 08:00 盘前交易晨报
curl -sG "${origin}/api/v1/energy/trading-briefing" -d "include_markdown=true" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
      },
      {
        id: 'energy-power',
        productId: 'energy',
        title: '场站检索与风光功率预测',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/meteo/power-forecast',
        auth: 'token',
        summary: '配合 /api/v1/meteo/stations（公开检索 17,800+ 场站），传 station_id 返回单站 14 天多模型功率与发电量预测，留空返回全国七大区出力态势。',
        params: [
          { name: 'station_id', location: 'query', type: 'string', required: false, description: '场站 ID（留空则查询区域聚合态势）' },
          { name: 'region', location: 'query', type: 'string', required: false, description: '电网区域（如 西北 / 华东 / 华北）' },
          { name: 'model', location: 'query', type: 'string', required: false, defaultVal: 'ifs', description: 'ifs / aifs / gfs / grapes / all' },
          { name: 'hours', location: 'query', type: 'integer', required: false, defaultVal: '24', description: '区域态势预测小时数（6–48）' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# 1. 检索风电/光伏场站 ID（公开）
curl -sG "${origin}/api/v1/meteo/stations" --data-urlencode "q=张北" -d "type=wind" -d "limit=5"

# 2. 查询西北区域未来 24 小时新能源功率预测
curl -sG "${origin}/api/v1/meteo/power-forecast" --data-urlencode "region=西北" -d "hours=24" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
        actionLink: { label: '去在线调试查功率预测', targetTab: 'playground', hashQuery: 'tab=power' },
      },
      {
        id: 'energy-grid',
        productId: 'energy',
        title: '电网潮流消纳与流域水核电',
        kind: 'endpoint',
        method: 'GET',
        path: '/api/v1/grid/dispatch',
        auth: 'token',
        summary: '全国 8 大同步电网区 / 38 节点 / 72 通道动态消纳与弃风弃光预报；配套 18 大水电流域 72h 径流与 20 座核电基地接口 /api/v1/grid/watersheds。',
        params: [
          { name: 'hours', location: 'query', type: 'integer', required: false, defaultVal: '48', description: '推演小时数，24–72' },
          { name: 'model', location: 'query', type: 'string', required: false, defaultVal: 'ensemble', description: 'ensemble / ifs / aifs / gfs / grapes' },
          { name: 'region', location: 'query', type: 'string', required: false, description: '可选筛选特定电网分区' },
        ],
        examples: [
          {
            id: 'curl',
            label: 'cURL',
            code: (origin, token) => `# 全国电网潮流与风光消纳
curl -sG "${origin}/api/v1/grid/dispatch" -d "hours=48" \\
  -H "Authorization: Bearer ${token}"

# 18 大水电流域 72h 来水与沿海核电可用容量
curl -sG "${origin}/api/v1/grid/watersheds" --data-urlencode "basin=长江三峡" \\
  -H "Authorization: Bearer ${token}"`,
          },
        ],
      },
    ],
  },
  {
    id: 'ai-tools',
    name: 'AI 接入与工具',
    shortName: 'AI 工具',
    summary: '面向 Claude Code、Cursor、Antigravity、OpenClaw 与 Dify 的 Remote MCP、qc-meteo CLI 与 SKILL.md。',
    highlights: ['Streamable HTTP MCP', '13 只读工具', 'qc-meteo CLI'],
    docs: [
      {
        id: 'ai-cli',
        productId: 'ai-tools',
        title: 'CLI 与 SKILL.md',
        kind: 'guide',
        summary: '提供跨平台命令行工具 qc-meteo（支持 PyPI pip install qc-meteo 或一键脚本安装）及标准 Agent SKILL.md 说明文件。',
        examples: [
          {
            id: 'shell',
            label: 'Shell 安装',
            code: (origin, token) => `# 方式一：一键脚本安装
curl -fsSL "${origin}/api/v1/cli/install.sh" | sh
qc-meteo auth login --token "${token}"
qc-meteo weather --city 北京 --days 3 --hours 0 --format text

# 方式二：PyPI 安装
pip install qc-meteo`,
          },
        ],
        actionLink: { label: '前往控制台复制 Agent 指令', targetTab: 'console', hashQuery: 'section=ai' },
      },
      {
        id: 'ai-mcp',
        productId: 'ai-tools',
        title: 'Remote MCP Server',
        badge: 'POST /api/mcp',
        kind: 'endpoint',
        method: 'POST',
        path: '/api/mcp',
        auth: 'token',
        summary: '标准 Streamable HTTP / JSON-RPC 2.0 远程 MCP 服务端点，零本地安装即可接入 13 个气象与电力现货只读工具。',
        examples: [
          {
            id: 'mcp-json',
            label: 'MCP JSON 配置',
            code: (origin, token) =>
              JSON.stringify(
                {
                  mcpServers: {
                    'qingchuan-meteo': {
                      url: `${origin}/api/mcp`,
                      headers: { Authorization: `Bearer ${token}` },
                    },
                  },
                },
                null,
                2,
              ),
          },
        ],
        actionLink: { label: '前往控制台一键复制配置', targetTab: 'console', hashQuery: 'section=ai' },
      },
    ],
  },
];

export const ALL_API_DOCS: ApiDocPage[] = API_PRODUCT_LINES.flatMap((line) => line.docs);

export function findApiDocById(docId: string | null | undefined): ApiDocPage {
  if (docId) {
    const found = ALL_API_DOCS.find((d) => d.id === docId);
    if (found) return found;
  }
  return ALL_API_DOCS[0];
}

export function filterProductLines(query: string): ApiProductLine[] {
  const q = query.trim().toLowerCase();
  if (!q) return API_PRODUCT_LINES;
  const out: ApiProductLine[] = [];
  for (const line of API_PRODUCT_LINES) {
    const lineMatch =
      line.name.toLowerCase().includes(q) || line.summary.toLowerCase().includes(q);
    const docs = line.docs.filter(
      (d) =>
        lineMatch ||
        d.title.toLowerCase().includes(q) ||
        d.summary.toLowerCase().includes(q) ||
        (d.path || '').toLowerCase().includes(q) ||
        (d.params || []).some(
          (p) => p.name.toLowerCase().includes(q) || p.description.toLowerCase().includes(q),
        ),
    );
    if (docs.length > 0) {
      out.push({ ...line, docs });
    }
  }
  return out;
}
