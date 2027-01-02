import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

const srcDir = resolve(process.cwd(), 'src');

function collectCssFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      results.push(...collectCssFiles(full));
    } else if (entry.endsWith('.css')) {
      results.push(full);
    }
  }
  return results.sort();
}

const cssByRelPath = new Map<string, string>(
  collectCssFiles(srcDir).map((full) => [
    relative(srcDir, full).replace(/\\/g, '/'),
    readFileSync(full, 'utf8').replace(/\/\*[\s\S]*?\*\//g, ''),
  ]),
);

function findRuleBodies(css: string, selectorPattern: RegExp): string[] {
  const bodies: string[] = [];
  for (const match of css.matchAll(/([^{}@]+)\{([^{}]+)\}/g)) {
    const selector = match[1].trim();
    if (selectorPattern.test(selector)) {
      bodies.push(match[2]);
    }
  }
  return bodies;
}

// 1. 公共原语 ui-primitives.css 必须保障：
//    - 卡片头部自带非零 margin-bottom；
//    - SVG 图表 Grid 外壳锁定行高 + overflow: hidden；
//    - 图表内部 svg 使用 position: absolute 脱离固有 1:1 纵横比撑高。
const primitivesCss = cssByRelPath.get('components/ui-primitives.css') ?? '';
assert.ok(primitivesCss.length > 0, '缺少公共原语样式文件 src/components/ui-primitives.css');

const cardHeadRules = findRuleBodies(primitivesCss, /^\.qc-card-head$/).join('\n');
assert.match(cardHeadRules, /margin-bottom\s*:\s*[1-9]\d*px/, '.qc-card-head 必须声明非零 margin-bottom');

const chartGridRules = findRuleBodies(primitivesCss, /^\.qc-chart-grid$/).join('\n');
assert.match(chartGridRules, /grid-template-rows\s*:/, '.qc-chart-grid 必须声明 grid-template-rows 锁定行高');
assert.match(chartGridRules, /overflow\s*:\s*hidden/, '.qc-chart-grid 必须声明 overflow: hidden 防止溢出');

const chartPlotRules = findRuleBodies(primitivesCss, /^\.qc-chart-plot$/).join('\n');
assert.match(chartPlotRules, /min-height\s*:\s*0/, '.qc-chart-plot 必须声明 min-height: 0');
assert.match(chartPlotRules, /overflow\s*:\s*hidden/, '.qc-chart-plot 必须声明 overflow: hidden');

const chartSvgRules = findRuleBodies(primitivesCss, /^\.qc-chart-plot\s*>\s*svg$/).join('\n');
assert.match(chartSvgRules, /position\s*:\s*absolute/, '.qc-chart-plot > svg 必须使用 position: absolute');

// 2. 核心图表组件应复用公共原语，不再手写裸 Grid/SVG 壳子。
const tradingTsx = readFileSync(resolve(srcDir, 'StationTradingCard.tsx'), 'utf8');
assert.match(tradingTsx, /<CardHeader\b/, 'StationTradingCard 应复用 CardHeader');
assert.match(tradingTsx, /<ChartFrame\b/, 'StationTradingCard 应复用 ChartFrame');

const forecastTsx = readFileSync(resolve(srcDir, 'PriceForecastPanel.tsx'), 'utf8');
assert.match(forecastTsx, /<ChartFrame\b/, 'PriceForecastPanel 应复用 ChartFrame');

// 3. 新模块静态 className 必须在 CSS 中有对应定义，防止类名拼写错配导致样式丢失。
const definedClasses = new Set<string>();
for (const css of cssByRelPath.values()) {
  for (const match of css.matchAll(/([^{}@]+)\{/g)) {
    for (const cls of match[1].matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)/g)) {
      definedClasses.add(cls[1]);
    }
  }
}

for (const file of ['StationTradingCard.tsx', 'PriceDartPanel.tsx', 'SpotRulesPage.tsx', 'SpotPolicyDocsView.tsx', 'AdminKnowledgeTab.tsx', 'components/CardHeader.tsx', 'components/ChartFrame.tsx']) {
  const tsx = readFileSync(resolve(srcDir, file), 'utf8');
  const staticClasses = new Set<string>();
  for (const match of tsx.matchAll(/className="([^"]+)"/g)) {
    for (const token of match[1].trim().split(/\s+/)) {
      if (token) staticClasses.add(token);
    }
  }
  const missing = [...staticClasses].filter((cls) => !definedClasses.has(cls));
  assert.deepEqual(missing, [], `${file} 存在未在 CSS 中定义的静态类名: ${missing.join(', ')}`);
}

// 4. 全站模态弹窗必须限制 max-height 并允许内部滚动，避免矮屏笔记本上 Flex 垂直居中把标题栏和底部按钮挤出视口。
const modalHeightChecks: [string, RegExp][] = [
  ['admin.css', /^\.admin-modal$/],
  ['open-api.css', /^\.oa-modal$/],
  ['styles.css', /^\.auth-modal$/],
  ['new-stations-feed.css', /^\.nsf-modal$/],
  ['power-outlook.css', /^\.outlook-feed-modal$/],
  ['price.css', /^\.pf-modal-panel$/],
  ['station-dataset-modal.css', /^\.sdm-panel$/],
];
for (const [cssFile, selector] of modalHeightChecks) {
  const css = cssByRelPath.get(cssFile) ?? '';
  const body = findRuleBodies(css, selector).join('\n');
  assert.match(body, /max-height\s*:/, `${cssFile} 中的 ${selector} 必须声明 max-height 防止超出视口裁切`);
}
const adminCss = cssByRelPath.get('admin.css') ?? '';
const adminModalBody = findRuleBodies(adminCss, /^\.admin-modal-body$/).join('\n');
assert.match(adminModalBody, /overflow-y\s*:\s*auto/, 'admin.css 中 .admin-modal-body 必须允许纵向滚动');
assert.match(adminModalBody, /min-height\s*:\s*0/, 'admin.css 中 .admin-modal-body 必须声明 min-height: 0');

console.log('layoutHygiene.test.ts 通过');
