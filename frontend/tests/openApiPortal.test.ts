import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import {
  ALL_API_DOCS,
  API_PRODUCT_LINES,
  buildGridIntegrationSnippets,
  buildTileIntegrationSnippets,
  filterProductLines,
  findApiDocById,
} from '../src/openApiRegistry';
import {
  DEFAULT_CENTER,
  computeVisibleTiles,
  formatTileTimeCn,
  lonLatToViewportPx,
  lonLatToWorldPx,
  tileBoundsLonLat,
  tileIntersectsEastAsia,
  worldPxToLonLat,
} from '../src/tileMapMath';

// 1. Web Mercator 经纬度与像素双向投影精度验证
{
  const [wx, wy] = lonLatToWorldPx(116.407, 39.904, 5);
  const [lon, lat] = worldPxToLonLat(wx, wy, 5);
  assert.ok(Math.abs(lon - 116.407) < 1e-4, `经度反解偏差过大: ${lon}`);
  assert.ok(Math.abs(lat - 39.904) < 1e-4, `纬度反解偏差过大: ${lat}`);

  const [vx, vy] = lonLatToViewportPx(
    DEFAULT_CENTER.lon,
    DEFAULT_CENTER.lat,
    DEFAULT_CENTER.lon,
    DEFAULT_CENTER.lat,
    4,
    800,
    460,
  );
  assert.ok(Math.abs(vx - 400) < 1e-6 && Math.abs(vy - 230) < 1e-6, '中心点应投影到视口正中央');
}

// 2. 东亚瓦片相交判定：北京(z5/26/12)命中，大西洋/北美(z5/9/12)排除
{
  assert.equal(tileIntersectsEastAsia(5, 26, 12), true, '北京所在瓦片应位于东亚覆盖范围');
  assert.equal(tileIntersectsEastAsia(5, 9, 12), false, '北美瓦片不应位于东亚覆盖范围');
  const b = tileBoundsLonLat(4, 13, 6);
  assert.ok(b.east > b.west && b.north > b.south, '瓦片地理边界方向应合法');

  const visible = computeVisibleTiles(DEFAULT_CENTER.lon, DEFAULT_CENTER.lat, 4, 860, 460);
  assert.ok(visible.length >= 6 && visible.length <= 24, `视口瓦片数量异常: ${visible.length}`);
  assert.ok(visible.some((t) => t.inEastAsia), '默认东亚视口必须包含有效东亚瓦片');
}

// 3. 东八区时刻格式化（预报 ISO 与 14 位葵花卫星时间戳）
{
  assert.equal(formatTileTimeCn('2026-12-31T00:00:00Z'), '12-31 08:00');
  assert.equal(formatTileTimeCn('20261231031000'), '12-31 11:10');
}

// 4. 声明式文档注册表完整性与检索
{
  assert.ok(API_PRODUCT_LINES.length >= 6, '应包含指南/瓦片/天气/数值/电力/AI 六大产品线');
  const ids = ALL_API_DOCS.map((d) => d.id);
  assert.equal(new Set(ids).size, ids.length, '文档节点 ID 不能重复');
  assert.equal(findApiDocById('tiles-xyz').id, 'tiles-xyz');
  assert.equal(findApiDocById('nonexistent-id').id, 'overview', '未知 doc ID 应安全回退至产品总览');

  const tileMatches = filterProductLines('ECMWF 9km');
  assert.ok(tileMatches.some((line) => line.id === 'tiles'), '搜索 ECMWF 9km 应命中气象瓦片产品线');

  const visualSnippets = buildTileIntegrationSnippets({
    origin: 'https://meteo.weishenai.cn',
    token: 'qc_live_demo',
    model: 'ifs01',
    layer: 'temperature',
    runKey: '20261231T0000',
    ts: '20261231T0300Z',
  });
  assert.deepEqual(
    visualSnippets.map((s) => s.id),
    ['amap', 'maplibre', 'leaflet', 'curl'],
  );
  assert.match(visualSnippets[0].code, /^const API_KEY = "qc_live_demo";/);
  assert.match(visualSnippets[0].code, /AMap\.TileLayer/);
  assert.match(visualSnippets[0].code, /\/meta\?model=ifs01&layer=temperature&apikey=\$\{API_KEY\}/);
  assert.match(visualSnippets[3].code, /^API_KEY="qc_live_demo"/);
  assert.match(visualSnippets[3].code, /20261231T0000\/20261231T0300Z\/5\/26\/12\.webp\?apikey=\$\{API_KEY\}/);
  assert.equal(findApiDocById('tiles-meta').auth, 'token', '瓦片元数据对外接口必须声明为 Token 认证');
  assert.equal(findApiDocById('tiles-xyz').rateLimit, '3,600 张/分钟 · 200,000 张/日', '瓦片限额应更新为 3,600/分 · 200,000/日');

  const dataSnippets = buildTileIntegrationSnippets({
    origin: 'https://meteo.weishenai.cn',
    token: 'qc_live_demo',
    model: 'ifs01',
    layer: 'wind_100m',
    runKey: '20261231T0000',
    ts: '20261231T0300Z',
    mode: 'data',
  });
  assert.match(dataSnippets[3].code, /\.png\?mode=data&apikey=\$\{API_KEY\}/);

  assert.equal(findApiDocById('grid-meta').id, 'grid-meta');
  assert.equal(findApiDocById('grid-raw').id, 'grid-raw');
  assert.equal(findApiDocById('grid-raw').auth, 'token');
  const gridMatches = filterProductLines('GeoTIFF');
  assert.ok(gridMatches.some((line) => line.id === 'tiles'), '搜索 GeoTIFF 应命中瓦片与格点产品线');

  const gridSnippets = buildGridIntegrationSnippets({
    origin: 'https://meteo.weishenai.cn',
    token: 'qc_live_demo',
    model: 'ifs01',
    layer: 'wind_100m',
    runKey: '20261231T0000',
    ts: '20261231T0300Z',
  });
  assert.deepEqual(
    gridSnippets.map((s) => s.id),
    ['cesium', 'webgl', 'cartopy', 'gdal', 'curl'],
  );
  assert.match(gridSnippets[0].code, /Cesium\.SingleTileImageryProvider/);
  assert.match(gridSnippets[2].code, /LambertConformal/);
  assert.match(gridSnippets[3].code, /gdalwarp/);
  assert.match(gridSnippets[4].code, /\/api\/v1\/meteo\/grid/);
}

// 5. 静态 CSS 类名卫生检查：新开放平台页面不允许引用未定义的 CSS 类
{
  const srcDir = resolve(process.cwd(), 'src');
  const css = readFileSync(resolve(srcDir, 'open-api.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const definedClasses = new Set<string>();
  for (const match of css.matchAll(/([^{}@]+)\{/g)) {
    for (const cls of match[1].matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)/g)) {
      definedClasses.add(cls[1]);
    }
  }
  for (const file of ['OpenApiPage.tsx', 'OpenApiDocs.tsx', 'OpenApiTileDemo.tsx', 'OpenApiAi.tsx']) {
    const tsx = readFileSync(resolve(srcDir, file), 'utf8');
    const staticClasses = new Set<string>();
    for (const match of tsx.matchAll(/className="([^"]+)"/g)) {
      for (const token of match[1].trim().split(/\s+/)) {
        if (token) staticClasses.add(token);
      }
    }
    const missing = [...staticClasses].filter((cls) => !definedClasses.has(cls));
    assert.deepEqual(missing, [], `${file} 存在未在 open-api.css 中定义的静态类名: ${missing.join(', ')}`);
  }
}

console.log('openApiPortal.test.ts 通过');
