import assert from 'node:assert/strict';
import { gwFromKw, gwFromMw, powerLabel } from '../src/outlookPower';

assert.equal(gwFromKw(473_219_700), '473.22');
assert.equal(gwFromKw(134_528_800), '134.53');
assert.equal(powerLabel(-156_225_400, true), '-156.23 GW');
assert.equal(gwFromMw(-156_225.4), '-156.23');
assert.equal(powerLabel(1_250_000, true), '+1.25 GW');
assert.equal(gwFromKw(125_000), gwFromMw(125));
assert.equal(gwFromMw(0.25), '0.00025');
assert.equal(gwFromKw(0.1), '0.0000001');
assert.equal(gwFromKw(0), '0.00');
assert.equal(gwFromMw(null), '—');
assert.equal(powerLabel(undefined, true), '—');
assert.equal(powerLabel(Number.NaN), '—');

console.log('态势页 GW 单位、正负号和小功率精度测试通过');
