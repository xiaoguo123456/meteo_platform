import assert from 'node:assert/strict';
import {
  computeSeriesBounds,
  detectDayBoundaries,
  findCurrentHourIndex,
  formatAxisTime,
  formatTooltipTime,
  parseTimeMs,
} from '../src/compositeMeteogramMath.ts';

// 1. UTC ISO 与北京本地字符串应解析为同一时间戳
const utc = parseTimeMs('2027-01-01T14:00Z');
const localT = parseTimeMs('2027-01-01T22:00');
const localSpace = parseTimeMs('2027-01-01 22:00');
assert.ok(utc !== null);
assert.equal(localT, utc);
assert.equal(localSpace, utc);

// 2. 当前时刻定位：覆盖窗口内准确命中，历史存档不误标
const times = [
  '2027-01-01T20:00',
  '2027-01-01T21:00',
  '2027-01-01T22:00',
  '2027-01-01T23:00',
  '2027-01-02T00:00',
];
const nowAt2210 = parseTimeMs('2027-01-01T22:10')!;
assert.equal(findCurrentHourIndex(times, nowAt2210), 2);
const historical = ['2024-07-01T00:00', '2024-07-01T01:00', '2024-07-01T02:00'];
assert.equal(findCurrentHourIndex(historical, nowAt2210), null);

// 3. 跨日分隔线同时识别本地 00:00 与 UTC 16:00Z（北京 00:00）
const localTimes = ['2027-01-01T22:00', '2027-01-01T23:00', '2027-01-02T00:00', '2027-01-02T01:00'];
assert.deepEqual(detectDayBoundaries(localTimes), [2]);
const utcTimes = ['2027-01-01T14:00Z', '2027-01-01T15:00Z', '2027-01-01T16:00Z', '2027-01-01T17:00Z'];
assert.deepEqual(detectDayBoundaries(utcTimes), [2]);

// 4. 坐标轴与浮窗时间格式化（北京时 + 星期几 + 紧凑模式）
assert.equal(formatAxisTime('2027-01-02T08:00', false), '01-02 周六 08:00');
assert.equal(formatAxisTime('2027-01-02T00:00Z', false), '01-02 周六 08:00');
assert.equal(formatAxisTime('2027-01-02T08:00', true), '01-02 08:00');
assert.equal(formatTooltipTime('2027-01-01T14:00Z'), '01-01 周五 22:00');

// 5. 多要素自适应刻度边界：全 0 降水柱留白、有雨从 0 起、负气温保留下边距
const dryBars = computeSeriesBounds([0, 0, 0], { isBar: true, minZero: true });
assert.equal(dryBars.min, 0);
assert.equal(dryBars.max, 2);
assert.equal(dryBars.ticks.length, 5);

const rainBars = computeSeriesBounds([0, 1.5, 4.0], { isBar: true, minZero: true });
assert.equal(rainBars.min, 0);
assert.ok(rainBars.max > 4.0);

const tempBounds = computeSeriesBounds([-4, 2, 10]);
assert.ok(tempBounds.min < -4);
assert.ok(tempBounds.max > 10);

console.log('通过：多要素综合图时间轴、当前线与自适应刻度测试');
