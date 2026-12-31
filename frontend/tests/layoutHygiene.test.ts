import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const srcDir = resolve(process.cwd(), 'src');
const cssFiles = readdirSync(srcDir)
  .filter((name) => name.endsWith('.css'))
  .sort();

const cssByFile = new Map<string, string>(
  cssFiles.map((name) => [name, readFileSync(resolve(srcDir, name), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')]),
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

// 1. SVG-in-CSS-Grid charts with fixed height MUST lock grid-template-rows and clip overflow
//    so <svg viewBox="0 0 100 100"> cannot expand implicit auto rows to a 1:1 square.
const stationCss = cssByFile.get('station-forecast.css') ?? '';
const priceCss = cssByFile.get('price.css') ?? '';

for (const [label, css, gridSel, svgSel] of [
  ['StationTradingCard (.st-chart-shell)', stationCss, /^\.st-chart-shell$/, /^\.st-svg-wrap\s+svg$/],
  ['PriceForecastPanel (.pf-chart-grid)', priceCss, /^\.pf-chart-grid$/, /^\.pf-svg-wrap\s+svg$/],
] as const) {
  const gridRules = findRuleBodies(css, gridSel).join('\n');
  assert.match(gridRules, /grid-template-rows\s*:/, `${label} 必须声明 grid-template-rows 锁定行高`);
  assert.match(gridRules, /overflow\s*:\s*hidden/, `${label} 必须声明 overflow: hidden 防止溢出`);

  const svgRules = findRuleBodies(css, svgSel).join('\n');
  assert.match(svgRules, /position\s*:\s*absolute/, `${label} 内部 svg 必须使用 position: absolute 脱离固有纵横比撑高`);
}

// 2. StationTradingCard card header MUST keep explicit bottom breathing room before .st-kpi-grid.
const tradingHeadRules = findRuleBodies(stationCss, /^\.station-trading-card\s+\.station-card-head$/).join('\n');
assert.match(
  tradingHeadRules,
  /margin-bottom\s*:\s*[1-9]\d*px/,
  '.station-trading-card .station-card-head 必须保留非零 margin-bottom，避免按钮和标题紧贴 KPI 卡片',
);

// 3. Static class names used in newly added trading components MUST exist in src/*.css.
const definedClasses = new Set<string>();
for (const css of cssByFile.values()) {
  for (const match of css.matchAll(/([^{}@]+)\{/g)) {
    for (const cls of match[1].matchAll(/\.([a-zA-Z_-][a-zA-Z0-9_-]*)/g)) {
      definedClasses.add(cls[1]);
    }
  }
}

for (const file of ['StationTradingCard.tsx', 'PriceDartPanel.tsx']) {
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

console.log('layoutHygiene.test.ts 通过');
