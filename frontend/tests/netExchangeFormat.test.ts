import assert from 'node:assert/strict';
import {
  exchangeDirection,
  exchangeDirectionLabel,
  formatNetExchangeGw,
  formatNetExchangeGwh,
  formatSignedNumber,
  normalizeZero,
} from '../src/netExchangeFormat';

// 归零保护：杜绝 -0.0 / +0.0
assert.equal(normalizeZero(-0.04, 1), 0);
assert.equal(normalizeZero(-0.004, 2), 0);
assert.equal(normalizeZero(0.06, 1), 0.06);

// 方向判定与文案
assert.equal(exchangeDirection(26.4, 1), 'export');
assert.equal(exchangeDirection(-26.4, 1), 'import');
assert.equal(exchangeDirection(-0.001, 2), 'balanced');
assert.equal(exchangeDirectionLabel(-26.4), '净受入');
assert.equal(exchangeDirectionLabel(26.4), '净送出');
assert.equal(exchangeDirectionLabel(-0.001), '送受平衡');

// 功率型净送受：方向词 + 非负数值，绝不出现双负号
assert.equal(formatNetExchangeGw(-26.4, 1), '净受入 26.4 GW');
assert.equal(formatNetExchangeGw(-26.4, 2), '净受入 26.40 GW');
assert.equal(formatNetExchangeGw(12.35, 2), '净送出 12.35 GW');
assert.equal(formatNetExchangeGw(-0.002, 2), '送受平衡');
assert.equal(formatNetExchangeGw(-26.4, 1, { compact: true, showUnit: false, tight: true, zeroLabel: '0.0' }), '受26.4');
assert.equal(formatNetExchangeGw(34.0, 1, { compact: true, showUnit: false, tight: true, zeroLabel: '0.0' }), '送34.0');
assert.equal(formatNetExchangeGw(-0.02, 1, { compact: true, showUnit: false, tight: true, zeroLabel: '0.0' }), '0.0');

// 电量型净送受：彻底消除「净受电 -651.0 GWh」「受-651G」
assert.equal(formatNetExchangeGwh(-651.0), '净受入 651.0 GWh');
assert.equal(formatNetExchangeGwh(120.5), '净送出 120.5 GWh');
assert.equal(formatNetExchangeGwh(-0.04), '送受平衡');
assert.equal(formatNetExchangeGwh(-1850, { autoTwh: true }), '净受入 1.85 TWh');
assert.equal(formatNetExchangeGwh(-651.0, { digits: 0, compact: true, shortUnit: true }), '受 651G');
assert.equal(formatNetExchangeGwh(120.4, { digits: 0, compact: true, shortUnit: true }), '送 120G');
assert.equal(formatNetExchangeGwh(-0.4, { digits: 0, compact: true, shortUnit: true }), '平衡');

// 纯带符号数值（无方向词场景）
assert.equal(formatSignedNumber(12.34, 1), '+12.3');
assert.equal(formatSignedNumber(-12.34, 1), '-12.3');
assert.equal(formatSignedNumber(-0.04, 1), '0.0');
assert.equal(formatSignedNumber(0.04, 1), '0.0');
assert.equal(formatSignedNumber(null, 1), '—');

console.log('全站净送受与正负号统一格式化测试通过');
