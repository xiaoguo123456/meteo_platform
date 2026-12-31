import assert from 'node:assert/strict';
import { calcRenewable136, calcStorage114 } from '../src/spotRulesCalc';

// 1. 136 号文：机制电价高于市场均价时，产生正差价补贴
{
  const res = calcRenewable136({
    capacityMw: 100,
    utilHours: 1300, // 130,000 MWh = 13,000 万 kWh
    mechRatioPct: 70,
    mechPrice: 300,
    midLongRatioPct: 60,
    midLongPrice: 280,
    marketAvgPrice: 240,
    captureRatioPct: 90, // 现货捕价 = 216 元/MWh
    assessmentYuanMwh: 8,
  });

  assert.equal(res.annualMwh, 130000);
  assert.equal(res.annualWanKwh, 13000);
  assert.ok(Math.abs(res.spotCapturedPrice - 216) < 1e-6);

  // 市场电能量均价 = 0.6*280 + 0.4*216 = 168 + 86.4 = 254.4 元/MWh -> 3307.2 万元
  assert.ok(Math.abs(res.marketEnergyWan - 3307.2) < 1e-6);
  // 机制差价 = 130000 * 0.7 * (300 - 240) / 1e4 = 546 万元
  assert.ok(Math.abs(res.mechDiffWan - 546) < 1e-6);
  // 考核 = 130000 * 8 / 1e4 = 104 万元
  assert.ok(Math.abs(res.assessmentWan - 104) < 1e-6);
  // 总收入 = 3307.2 + 546 - 104 = 3749.2 万元
  assert.ok(Math.abs(res.totalRevenueWan - 3749.2) < 1e-6);
  assert.ok(Math.abs(res.effectivePrice - (3749.2 * 10000) / 130000) < 1e-6);
  assert.ok(res.deltaVsPureSpot > 0);
}

// 2. 136 号文：机制电价低于市场均价时（多退少补 -> 负差价扣回）
{
  const res = calcRenewable136({
    capacityMw: 50,
    utilHours: 1000,
    mechRatioPct: 80,
    mechPrice: 200,
    midLongRatioPct: 0,
    midLongPrice: 0,
    marketAvgPrice: 260,
    captureRatioPct: 100,
    assessmentYuanMwh: 0,
  });

  // 差价 = 50000 * 0.8 * (200 - 260) / 1e4 = -240 万元
  assert.ok(Math.abs(res.mechDiffWan - -240) < 1e-6);
  // 净收入 = 50000*260/1e4 - 240 = 1300 - 240 = 1060 万元 -> 均价 212 元/MWh
  assert.ok(Math.abs(res.totalRevenueWan - 1060) < 1e-6);
  assert.ok(Math.abs(res.effectivePrice - 212) < 1e-6);
  assert.ok(Math.abs(res.deltaVsPureSpot - -48) < 1e-6);
}

// 3. 114 号文：固定容量电价模式（含高峰时长折算上限 100% 及充缴放退损耗费）
{
  const res2h = calcStorage114({
    powerMw: 100,
    durationHours: 2,
    rtePct: 85,
    dailyCycles: 1.5,
    operatingDays: 330,
    spreadYuanMwh: 320,
    captureEfficiencyPct: 80,
    valleyChargePrice: 100,
    policyMode: 'fixed_capacity',
    capacityBaseYuanKwYr: 330,
    peakHours: 6,
    effectiveFactor: 1.0,
    dischargeCompYuanMwh: 0,
    chargeSysFeeYuanMwh: 70,
    tdFeeYuanMwh: 120,
    capexYuanWh: 0.95,
  });

  assert.equal(res2h.capacityMwh, 200);
  // 2h / 6h = 33.333...% -> 有效容量电价 110 元/kW·年 -> 100MW * 1000 * 110 / 1e4 = 1100 万元
  assert.ok(Math.abs(res2h.durationRatioPct - (2 / 6) * 100) < 1e-6);
  assert.ok(Math.abs(res2h.effectiveCapRateYuanKwYr - 110) < 1e-6);
  assert.ok(Math.abs(res2h.capacityIncomeWan - 1100) < 1e-6);

  // 充放电量：dis = 200 * 1.5 * 330 = 99,000 MWh；chg = 99,000 / 0.85；loss = chg - dis
  const dis = 99000;
  const chg = dis / 0.85;
  const loss = chg - dis;
  assert.ok(Math.abs(res2h.annualDischargeMwh - dis) < 1e-6);
  assert.ok(Math.abs(res2h.annualChargeMwh - chg) < 1e-6);
  // 充缴放退净输配损耗费 = loss * 120 / 1e4
  assert.ok(Math.abs(res2h.netTdCostWan - (loss * 120) / 1e4) < 1e-6);
  // 造价 = 200 MWh * 100 * 0.95 = 19,000 万元
  assert.ok(Math.abs(res2h.capexWan - 19000) < 1e-6);
  assert.ok(res2h.paybackYears != null && res2h.paybackYears > 0);

  // 8h 超过 6h 高峰时长时，折算比例应封顶为 100%
  const res8h = calcStorage114({
    powerMw: 100,
    durationHours: 8,
    rtePct: 85,
    dailyCycles: 1.0,
    operatingDays: 330,
    spreadYuanMwh: 320,
    captureEfficiencyPct: 80,
    valleyChargePrice: 100,
    policyMode: 'fixed_capacity',
    capacityBaseYuanKwYr: 330,
    peakHours: 6,
    effectiveFactor: 1.0,
    dischargeCompYuanMwh: 0,
    chargeSysFeeYuanMwh: 70,
    tdFeeYuanMwh: 120,
    capexYuanWh: 0.95,
  });
  assert.equal(res8h.durationRatioPct, 100);
  assert.equal(res8h.effectiveCapRateYuanKwYr, 330);
  assert.ok(Math.abs(res8h.capacityIncomeWan - 3300) < 1e-6);
}

// 4. 蒙西 / 蒙东放电量补偿模式（discharge_energy）
{
  const res = calcStorage114({
    powerMw: 100,
    durationHours: 4,
    rtePct: 85,
    dailyCycles: 1.0,
    operatingDays: 300,
    spreadYuanMwh: 260,
    captureEfficiencyPct: 80,
    valleyChargePrice: 80,
    policyMode: 'discharge_energy',
    capacityBaseYuanKwYr: 165,
    peakHours: 6,
    effectiveFactor: 1.0,
    dischargeCompYuanMwh: 280,
    chargeSysFeeYuanMwh: 65,
    tdFeeYuanMwh: 115,
    capexYuanWh: 0.9,
  });
  // 年放电量 = 400 * 1 * 300 = 120,000 MWh；放电量补偿 = 120,000 * 280 / 1e4 = 3360 万元
  assert.ok(Math.abs(res.capacityIncomeWan - 3360) < 1e-6);
  // 同时也保留 114 等效容量基准参考：100*1000*(165*(4/6))/1e4 = 1100 万元
  assert.ok(Math.abs(res.capacityEquivalent114Wan - 1100) < 1e-6);
}

// 5. 边界值与 0 装机防御，不得出现 NaN / Infinity
{
  const zeroRen = calcRenewable136({
    capacityMw: 0,
    utilHours: 0,
    mechRatioPct: 200,
    mechPrice: Number.NaN,
    midLongRatioPct: -10,
    midLongPrice: 300,
    marketAvgPrice: 250,
    captureRatioPct: 90,
    assessmentYuanMwh: -5,
  });
  assert.equal(zeroRen.totalRevenueWan, 0);
  assert.equal(zeroRen.effectivePrice, 0);
  assert.ok(Number.isFinite(zeroRen.deltaVsPureSpot));

  const zeroSto = calcStorage114({
    powerMw: 0,
    durationHours: 2,
    rtePct: 85,
    dailyCycles: 1,
    operatingDays: 330,
    spreadYuanMwh: 200,
    captureEfficiencyPct: 80,
    valleyChargePrice: 100,
    policyMode: 'fixed_capacity',
    capacityBaseYuanKwYr: 165,
    peakHours: 4,
    effectiveFactor: 1,
    dischargeCompYuanMwh: 0,
    chargeSysFeeYuanMwh: 70,
    tdFeeYuanMwh: 120,
    capexYuanWh: 0.95,
  });
  assert.equal(zeroSto.annualNetWan, 0);
  assert.equal(zeroSto.annualNetWanPerMw, 0);
  assert.equal(zeroSto.paybackYears, null);
}

console.log('spotRulesCalc.test.ts 通过');
