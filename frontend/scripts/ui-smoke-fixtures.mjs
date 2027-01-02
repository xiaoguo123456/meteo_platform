// 确定性前端冒烟测试接口夹具：供 ui-smoke.mjs 离线驱动 #station / #price / #outlook / #vpp 核心路由渲染真实图表与卡片。

const ONE_BY_ONE_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=',
  'base64',
);

const BASE_DATE = '2026-12-30';

function pad2(n) {
  return String(n).padStart(2, '0');
}

function addDays(iso, delta) {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + delta);
  return d.toISOString().slice(0, 10);
}

function makeStationForecast() {
  const station = {
    id: 'gansu-qingyang-b1',
    name: '甘肃庆阳风光综合新能源示范项目B1区 (华能)等12期',
    short_name: '甘肃庆阳风光综合新能源示范...',
    province: '甘肃省',
    city: '庆阳市',
    type: 'wind',
    latitude: 35.73,
    longitude: 107.64,
    capacity_kw: 4501000,
    is_catalog: true,
  };
  const days = [];
  const hourly = [];
  for (let offset = -7; offset <= 6; offset += 1) {
    const date = addDays(BASE_DATE, offset);
    let peak = 0;
    let energy = 0;
    for (let h = 0; h < 24; h += 1) {
      const wave = 0.45 + 0.35 * Math.cos(((h - 2) / 24) * Math.PI * 2) + (offset % 3) * 0.05;
      const powerKw = Math.max(120000, Math.round(station.capacity_kw * Math.min(0.82, Math.max(0.08, wave))));
      peak = Math.max(peak, powerKw);
      energy += powerKw;
      hourly.push({
        time: `${date}T${pad2(h)}:00:00+08:00`,
        temperature: Number((-12 + 4 * Math.sin(((h - 6) / 24) * Math.PI * 2)).toFixed(1)),
        humidity: 48,
        wind_speed: Number((5.5 + 4.2 * Math.cos((h / 24) * Math.PI * 2)).toFixed(1)),
        wind_direction: (280 + h * 4) % 360,
        cloud_cover: 35,
        precipitation: 0,
        radiation: h >= 7 && h <= 17 ? Math.round(420 * Math.sin(((h - 7) / 10) * Math.PI)) : 0,
        power_kw: powerKw,
      });
    }
    days.push({
      date,
      temperature_max: -8,
      temperature_min: -15,
      precipitation: 0,
      wind_speed_max: 11.2,
      power_peak_kw: peak,
      energy_kwh: energy,
    });
  }
  const todayMid = hourly[7 * 24 + 10];
  return {
    station,
    model: 'gfs',
    model_name: 'GFS',
    source: 'UI Smoke Fixture',
    updated_at: `${BASE_DATE}T08:00:00+08:00`,
    today_index: 7,
    current: todayMid,
    hourly,
    days,
  };
}

function makeStationTrading() {
  const hourly = Array.from({ length: 24 }, (_, hour) => {
    const p50 = Number((2600 - hour * 95 + 220 * Math.sin((hour / 24) * Math.PI * 2)).toFixed(1));
    const p50Clamped = Math.max(120, p50);
    const p10 = Number((p50Clamped * 0.78).toFixed(1));
    const p90 = Number((p50Clamped * 1.18).toFixed(1));
    const price = Number((180 - 90 * Math.sin(((hour - 4) / 24) * Math.PI * 2) + (hour >= 17 && hour <= 21 ? 75 : 0)).toFixed(1));
    return {
      hour,
      time: `${pad2(hour)}:00`,
      p10_mw: p10,
      p50_mw: p50Clamped,
      p90_mw: p90,
      spread_mw: Number((p90 - p10).toFixed(1)),
      models: {
        ifs: Number((p50Clamped * 1.04).toFixed(1)),
        aifs: Number((p50Clamped * 0.96).toFixed(1)),
        gfs: Number((p50Clamped * 1.12).toFixed(1)),
        grapes: Number((p50Clamped * 0.88).toFixed(1)),
      },
      price_da: price,
      price_rt: Number((price + 12).toFixed(1)),
      price_p10: Number((price - 30).toFixed(1)),
      price_p90: Number((price + 35).toFixed(1)),
      neg_prob_pct: hour === 12 || hour === 13 ? 35 : 4,
      is_negative: false,
    };
  });
  return {
    station: {
      id: 'gansu-qingyang-b1',
      name: '甘肃庆阳风光综合新能源示范项目B1区 (华能)等12期',
      short_name: '甘肃庆阳风光综合新能源示范...',
      province: '甘肃省',
      city: '庆阳市',
      type: 'wind',
      capacity_mw: 4501,
    },
    date: BASE_DATE,
    models_available: ['ifs', 'aifs', 'gfs', 'grapes'],
    divergence: {
      max_hour: 9,
      max_time: '09:00',
      max_spread_mw: 1197.4,
      max_spread_pct: 26.6,
    },
    market: {
      status: 'ok',
      area_code: '620000000000',
      area_name: '甘肃',
      source: 'actual',
      source_label: '实盘出清',
    },
    revenue: {
      energy_mwh: 37577.8,
      revenue_yuan: 6964100,
      revenue_wan: 696.41,
      revenue_p10_wan: 540.2,
      revenue_p90_wan: 812.6,
      weighted_price: 185.3,
      market_avg_price: 176.9,
      capture_rate_pct: 104.8,
      negative_hours: 0,
      negative_risk_hours: 2,
      negative_energy_mwh: 0,
      avoidable_loss_yuan: 0,
      avoidable_loss_wan: 0,
      negative_windows: ['12:00–14:00'],
      peak_revenue_hour: 19,
    },
    hourly,
  };
}

function makePriceSlots(offset = 0) {
  return Array.from({ length: 96 }, (_, idx) => {
    const start = idx * 15;
    const end = start + 15;
    const h = start / 60;
    const da = Number((260 + offset - 130 * Math.sin(((h - 6) / 24) * Math.PI * 2) + (h >= 17 && h <= 21 ? 140 : 0)).toFixed(1));
    const rt = Number((da + 18 * Math.cos((h / 12) * Math.PI)).toFixed(1));
    return {
      start,
      end,
      label: `${pad2(Math.floor(start / 60))}:${pad2(start % 60)}`,
      day_ahead: da,
      real_time: rt,
    };
  });
}

function makePriceDay() {
  const provinces = [
    { area_code: '320000000000', name: '江苏', basis: 'end', points: 96, resolution: [15], fetched_at: `${BASE_DATE}T08:05:00+08:00`, slots: makePriceSlots(0) },
    { area_code: '460000000000', name: '海南', basis: 'end', points: 96, resolution: [15], fetched_at: `${BASE_DATE}T08:05:00+08:00`, slots: makePriceSlots(-45) },
    { area_code: '370000000000', name: '山东', basis: 'end', points: 96, resolution: [15], fetched_at: `${BASE_DATE}T08:05:00+08:00`, slots: makePriceSlots(-20) },
  ];
  return {
    date: BASE_DATE,
    is_today: true,
    provinces,
    averages: provinces.map((p, idx) => ({
      area_code: p.area_code,
      area_name: p.name,
      day_ahead: 285 - idx * 32,
      real_time: 292 - idx * 28,
      solar_mechanism_price: 260,
      wind_mechanism_price: 278,
    })),
  };
}

function makePriceNexus() {
  const slots = makePriceSlots(0);
  return {
    area_code: '320000000000',
    name: '江苏',
    date: BASE_DATE,
    model: 'ifs',
    weather_status: 'ok',
    weather_error: '',
    grid: {
      province: '江苏省',
      load_city: '南京',
      station_count: 1837,
      wind_capacity_mw: 24500,
      solar_capacity_mw: 38200,
      total_capacity_mw: 62700,
    },
    price_slots: slots,
    hourly: Array.from({ length: 24 }, (_, hour) => ({
      hour,
      time: `${pad2(hour)}:00`,
      wind_mw: 6400 + Math.round(1800 * Math.cos((hour / 24) * Math.PI * 2)),
      solar_mw: hour >= 7 && hour <= 17 ? Math.round(19500 * Math.sin(((hour - 7) / 10) * Math.PI)) : 0,
      total_mw: 6400 + (hour >= 7 && hour <= 17 ? Math.round(19500 * Math.sin(((hour - 7) / 10) * Math.PI)) : 0),
      renewable_cf: 0.34,
      wind_speed_100m: 6.8,
      ghi: hour >= 7 && hour <= 17 ? Math.round(620 * Math.sin(((hour - 7) / 10) * Math.PI)) : 0,
      clear_sky_ghi: hour >= 7 && hour <= 17 ? Math.round(740 * Math.sin(((hour - 7) / 10) * Math.PI)) : 0,
      cloud_cover: 28,
      temperature: Number((6 + 5 * Math.sin(((hour - 6) / 24) * Math.PI * 2)).toFixed(1)),
    })),
    correlation_power_price: -0.68,
    insights: ['午间光伏大发拉低现货出清均价，晚峰净负荷快速爬坡抬升边际电价。'],
    dispatch_signal: null,
    ai_attribution: null,
  };
}

function makePriceForecast(targetDate = addDays(BASE_DATE, 1), model = 'ensemble') {
  const hourly = Array.from({ length: 24 }, (_, hour) => {
    const p50 = Number((280 - 150 * Math.sin(((hour - 6) / 24) * Math.PI * 2) + (hour >= 18 && hour <= 20 ? 150 : 0)).toFixed(1));
    return {
      hour,
      time: `${pad2(hour)}:00`,
      p10: Number((p50 - 65).toFixed(1)),
      p50,
      p90: Number((p50 + 75).toFixed(1)),
      band_width: 140,
      valley_prob_pct: hour >= 11 && hour <= 14 ? 62 : 8,
      neg_prob_pct: hour === 12 || hour === 13 ? 18 : 0,
      peak_prob_pct: hour >= 18 && hour <= 20 ? 74 : 5,
      net_load_gw: 58,
      re_avail_gw: 24,
      re_curtail_gw: 0.4,
      price_stress: 0.35,
      net_load_spread_gw: 2.3,
    };
  });
  const cyclePlan = {
    max_cycles: 1,
    charge_windows: [{ start: '11:00', end: '14:00', hours: 3, energy_mwh: 19.6 }],
    discharge_windows: [{ start: '18:00', end: '21:00', hours: 3, energy_mwh: 16.7 }],
    charge_mwh: 19.6,
    discharge_mwh: 16.7,
    avg_charge_price: 118,
    avg_discharge_price: 512,
    gross_spread: 394,
    net_revenue_yuan: 6820,
    net_revenue_wan: 0.682,
    net_per_mwh: 348,
    conservative_yuan: 5120,
    upside_yuan: 8450,
    hourly_action: Array.from({ length: 24 }, (_, hour) => ({
      hour,
      action: hour >= 11 && hour < 14 ? 'charge' : hour >= 18 && hour < 21 ? 'discharge' : 'idle',
      charge_mwh: hour >= 11 && hour < 14 ? 6.5 : 0,
      discharge_mwh: hour >= 18 && hour < 21 ? 5.6 : 0,
    })),
  };
  return {
    generated_at: `${BASE_DATE}T08:00:00+08:00`,
    target_date: targetDate,
    model,
    ensemble_meta: {
      available_models: ['ifs', 'gfs', 'aifs', 'grapes'],
      model_count: 4,
      weights: { ifs: 0.34, gfs: 0.22, aifs: 0.28, grapes: 0.16 },
      weight_source: 'prior',
      evaluated_days: 30,
    },
    unit: '元/MWh',
    province_count: 1,
    storage_config: { power_mw: 10, capacity_mwh: 20, round_trip_eff: 0.85, degradation_cost: 50 },
    national_highlights: {
      high_valley_count: 4,
      high_peak_count: 6,
      high_divergence_count: 2,
      top_arbitrage_province: '江苏',
      top_arbitrage_yuan_mwh: 348,
    },
    provinces: [
      {
        area_code: '320000000000',
        name: '江苏',
        region: '华东',
        target_date: targetDate,
        calibration_mode: 'quantile',
        price_available: true,
        train_price_days: 30,
        train_paired_days: 30,
        p_floor: -50,
        p_cap: 1500,
        curtail_gwh: 0.8,
        re_util_pct: 96.4,
        curtail_risk: 'medium',
        bottleneck_note: '午间光伏高发，晚峰爬坡抬价',
        divergence: {
          models_used: ['ifs', 'gfs', 'aifs', 'grapes'],
          max_nl_spread_gw: 2.3,
          max_re_spread_gw: 1.9,
          divergence_index_pct: 12.5,
          level: 'medium',
          peak_hour: 19,
        },
        summary: {
          p50_avg: 286.4,
          p50_min: 112.0,
          p50_min_hour: 12,
          p50_max: 538.0,
          p50_max_hour: 19,
          p50_spread: 426.0,
          avg_band_width: 140.0,
          max_valley_prob_pct: 62,
          max_valley_hour: 12,
          max_neg_prob_pct: 18,
          max_peak_prob_pct: 74,
          max_peak_hour: 19,
          hist_7d_avg: 274.0,
          hist_7d_std: 42.5,
        },
        hourly,
        storage_plan: {
          power_mw: 10,
          capacity_mwh: 20,
          round_trip_eff: 0.85,
          degradation_cost: 50,
          recommended_mode: 'one_cycle',
          stress_mode: 'one_cycle',
          recommendation: '午间深谷充电，晚峰放电',
          confidence: 'high',
          one_cycle: cyclePlan,
          two_cycle: cyclePlan,
        },
        analog_pool_days: 30,
        analog_days: [
          {
            date: addDays(BASE_DATE, -5),
            weekday: '周五',
            is_rest_day: false,
            similarity_pct: 91,
            tags: ['光伏高发', '晚峰爬坡'],
            da_hourly: hourly.map((h) => Number((h.p50 + 18).toFixed(1))),
            rt_hourly: hourly.map((h) => Number((h.p50 + 26).toFixed(1))),
            da_avg: 279,
            da_min: 118,
            da_max: 520,
            da_spread: 402,
            dart_avg: 14,
          },
          {
            date: addDays(BASE_DATE, -12),
            weekday: '周六',
            is_rest_day: true,
            similarity_pct: 86,
            tags: ['周末低负荷'],
            da_hourly: hourly.map((h) => Number((h.p50 - 22).toFixed(1))),
            rt_hourly: hourly.map((h) => Number((h.p50 - 15).toFixed(1))),
            da_avg: 265,
            da_min: 96,
            da_max: 492,
            da_spread: 396,
            dart_avg: -9,
          },
          {
            date: addDays(BASE_DATE, -19),
            weekday: '周四',
            is_rest_day: false,
            similarity_pct: 82,
            tags: ['寒潮负荷'],
            da_hourly: hourly.map((h) => Number((h.p50 + 28).toFixed(1))),
            rt_hourly: hourly.map((h) => Number((h.p50 + 35).toFixed(1))),
            da_avg: 298,
            da_min: 132,
            da_max: 556,
            da_spread: 424,
            dart_avg: 21,
          },
        ],
      },
    ],
  };
}

function makePriceDart() {
  const hourly = Array.from({ length: 24 }, (_, hour) => {
    const meanDart = Number((28 * Math.sin(((hour - 9) / 24) * Math.PI * 2)).toFixed(1));
    return {
      hour,
      time: `${pad2(hour)}:00`,
      mean_da: 275,
      mean_rt: Number((275 + meanDart).toFixed(1)),
      mean_dart: meanDart,
      median_dart: Number((meanDart * 0.85).toFixed(1)),
      p10_dart: Number((meanDart - 42).toFixed(1)),
      p90_dart: Number((meanDart + 46).toFixed(1)),
      rt_higher_pct: meanDart >= 0 ? 64 : 36,
      samples: 30,
    };
  });
  const matrix = Array.from({ length: 7 }, (_, i) => {
    const d = addDays(BASE_DATE, -(i + 1));
    const vals = hourly.map((h, idx) => Number((h.mean_dart + ((idx + i) % 5 - 2) * 8).toFixed(1)));
    return {
      date: d,
      weekday: ['周一', '周二', '周三', '周四', '周五', '周六', '周日'][i % 7],
      is_rest_day: i % 7 >= 5,
      mean_da: 272,
      mean_rt: 281,
      mean_dart: 9.2 - i * 2.1,
      max_pos_dart: 58,
      max_neg_dart: -44,
      hourly_dart: vals,
    };
  });
  return {
    generated_at: `${BASE_DATE}T08:00:00+08:00`,
    area_code: '320000000000',
    name: '江苏',
    days_requested: 30,
    total_paired_days: 30,
    paired_days: 30,
    first_date: addDays(BASE_DATE, -30),
    last_date: addDays(BASE_DATE, -1),
    has_data: true,
    summary: {
      mean_dart: 8.4,
      median_dart: 5.2,
      abs_mean_dart: 29.6,
      rt_higher_pct: 56.2,
      p10_dart: -41.0,
      p90_dart: 63.5,
      max_pos_hour: { hour: 19, time: '19:00', mean_dart: 32.4, rt_higher_pct: 71.0 },
      max_neg_hour: { hour: 12, time: '12:00', mean_dart: -26.8, rt_higher_pct: 29.0 },
    },
    hourly,
    matrix,
    regimes: [
      { label: '工作日', days: 22, mean_dart: 11.2, abs_mean_dart: 31.4, rt_higher_pct: 59.0, midday_dart: -18.2, evening_dart: 36.1 },
      { label: '周末/节假日', days: 8, mean_dart: 1.4, abs_mean_dart: 24.8, rt_higher_pct: 48.0, midday_dart: -29.4, evening_dart: 19.8 },
    ],
    available_areas: [
      { area_code: '320000000000', name: '江苏', paired_days: 30 },
      { area_code: '370000000000', name: '山东', paired_days: 28 },
    ],
  };
}

function makePowerOutlook() {
  const series = Array.from({ length: 24 }, (_, h) => {
    const p50 = Math.round((165 + 48 * Math.sin(((h - 6) / 24) * Math.PI * 2)) * 1e6);
    return {
      time: `${BASE_DATE}T${pad2(h)}:00:00+08:00`,
      p10_kw: Math.round(p50 * 0.85),
      p50_kw: p50,
      p90_kw: Math.round(p50 * 1.12),
      ramp_kw: h === 17 ? -18e6 : 4e6,
      confidence: 0.86,
    };
  });
  return {
    generated_at: `${BASE_DATE}T08:00:00+08:00`,
    hours: 24,
    station_count: 13367,
    errors: [],
    totals: {
      capacity_kw: 780e6,
      current_kw: 182e6,
      next_ramp_kw: 14e6,
      peak_kw: 228e6,
      confidence: 0.87,
      series,
    },
    alerts: [
      {
        station_id: 'gansu-qingyang-b1',
        station_name: '甘肃庆阳风光综合新能源示范项目B1区',
        region: '西北',
        type: 'wind',
        time: `${BASE_DATE}T18:00:00+08:00`,
        ramp_mw: -640,
        direction: 'down',
        confidence: 0.84,
        severity: 'high',
        message: '晚峰时段风速回落，出力下爬坡显著',
      },
    ],
    regions: [
      { region: '西北', station_count: 3120, capacity_kw: 210e6, series },
      { region: '华北', station_count: 2840, capacity_kw: 195e6, series },
      { region: '华东', station_count: 2410, capacity_kw: 152e6, series },
    ],
    provinces: [
      {
        province: '甘肃省',
        station_count: 680,
        wind_count: 320,
        solar_count: 360,
        capacity_kw: 54e6,
        wind_capacity_kw: 31e6,
        solar_capacity_kw: 23e6,
        current_kw: 21e6,
        wind_current_kw: 13e6,
        solar_current_kw: 8e6,
        peak_kw: 29e6,
        next_ramp_kw: -2.1e6,
        confidence: 0.86,
        series,
      },
      {
        province: '江苏省',
        station_count: 1837,
        wind_count: 420,
        solar_count: 1417,
        capacity_kw: 62.7e6,
        wind_capacity_kw: 24.5e6,
        solar_capacity_kw: 38.2e6,
        current_kw: 22.4e6,
        wind_current_kw: 9.2e6,
        solar_current_kw: 13.2e6,
        peak_kw: 31.8e6,
        next_ramp_kw: 1.8e6,
        confidence: 0.88,
        series,
      },
    ],
    stations: [
      {
        station: {
          id: 'gansu-qingyang-b1',
          short_name: '甘肃庆阳风光综合新能源示范...',
          name: '甘肃庆阳风光综合新能源示范项目B1区 (华能)等12期',
          province: '甘肃省',
          city: '庆阳市',
          type: 'wind',
          latitude: 35.73,
          longitude: 107.64,
          capacity_kw: 4501000,
        },
        current_kw: 2450000,
        peak_kw: 3510000,
        ramp_kw: -320000,
        ramp_time: `${BASE_DATE}T18:00:00+08:00`,
        confidence: 0.85,
        series,
      },
    ],
    distributed_pv: (() => {
      const dpvSeries = series.map((pt, i) => {
        const solar = Math.max(0, Math.sin(((i - 6) / 12) * Math.PI));
        const p50 = Math.round(solar * 185e6);
        return {
          time: pt.time,
          p10_kw: Math.round(p50 * 0.86),
          p50_kw: p50,
          p90_kw: Math.round(p50 * 1.12),
          ramp_kw: i === 0 ? 0 : Math.round((solar - Math.max(0, Math.sin(((i - 7) / 12) * Math.PI))) * 185e6),
          confidence: 0.88,
        };
      });
      const provSpecs = [
        ['山东省', '华北', 52.4, 28.2, 24.2],
        ['河南省', '华中', 43.1, 27.6, 15.5],
        ['江苏省', '华东', 41.8, 12.6, 29.2],
        ['浙江省', '华东', 36.2, 9.8, 26.4],
        ['河北省', '华北', 35.6, 21.4, 14.2],
        ['安徽省', '华东', 31.0, 16.5, 14.5],
        ['广东省', '华南', 26.8, 8.2, 18.6],
        ['山西省', '华北', 18.4, 9.5, 8.9],
        ['湖北省', '华中', 16.2, 7.6, 8.6],
        ['湖南省', '华中', 14.8, 6.4, 8.4],
        ['江西省', '华中', 13.5, 6.1, 7.4],
        ['福建省', '华东', 11.4, 3.2, 8.2],
        ['陕西省', '西北', 10.6, 5.4, 5.2],
        ['辽宁省', '东北', 8.9, 4.1, 4.8],
      ];
      return {
        period: '2026Q3',
        source_title: '国家能源局分布式光伏台账',
        source_url: 'https://www.nea.gov.cn',
        isolated_from_centralized: true,
        province_count: provSpecs.length,
        county_count: 2846,
        pilot_county_count: 676,
        measured_county_count: 1420,
        calibrated_county_count: 860,
        warning_county_count: 112,
        named_project_count: 4280,
        named_project_mw: 18420,
        exact_coord_project_count: 3120,
        named_covered_counties: 640,
        capacity_kw: 360.7e6,
        total_distributed_gw: 360.7,
        household_gw: 166.6,
        commercial_gw: 194.1,
        household_share_pct: 46.2,
        commercial_share_pct: 53.8,
        distributed_share_of_pv_pct: 44.5,
        ytd_new_distributed_gw: 78.4,
        ytd_new_household_gw: 32.1,
        ytd_new_commercial_gw: 46.3,
        current_kw: 98.4e6,
        next_ramp_kw: 12.6e6,
        peak_kw: 185.0e6,
        confidence: 0.88,
        series: dpvSeries,
        regions: [
          { region: '华东', province_count: 4, capacity_kw: 120.4e6, distributed_pv_gw: 120.4, household_gw: 42.1, commercial_gw: 78.3, series: dpvSeries },
          { region: '华北', province_count: 3, capacity_kw: 106.4e6, distributed_pv_gw: 106.4, household_gw: 59.1, commercial_gw: 47.3, series: dpvSeries },
          { region: '华中', province_count: 4, capacity_kw: 87.6e6, distributed_pv_gw: 87.6, household_gw: 47.7, commercial_gw: 39.9, series: dpvSeries },
        ],
        provinces: provSpecs.map(([province, region, gw, hh, com], idx) => ({
          province,
          region,
          county_count: 90 - idx * 3,
          pilot_county_count: 20,
          measured_county_count: 48,
          calibrated_county_count: 24,
          warning_county_count: idx < 3 ? 8 : 2,
          named_project_count: 240 - idx * 10,
          named_project_mw: 1200 - idx * 50,
          distributed_pv_gw: gw,
          household_pv_gw: hh,
          commercial_pv_gw: com,
          centralized_pv_gw: Number((gw * 0.45).toFixed(1)),
          total_pv_gw: Number((gw * 1.45).toFixed(1)),
          distributed_share_pct: 68.9,
          household_share_pct: Number(((hh / gw) * 100).toFixed(1)),
          ytd_new_distributed_gw: Number((gw * 0.18).toFixed(1)),
          capacity_kw: gw * 1e6,
          current_kw: gw * 0.34e6,
          peak_kw: gw * 0.62e6,
          series: dpvSeries.map((pt) => ({ time: pt.time, p50_kw: Math.round(pt.p50_kw * (gw / 360.7)), confidence: 0.88 })),
        })),
      };
    })(),
  };
}

function makeVppDemoOverview() {
  const params = {
    name: '苏州 1MW/2MWh 储能',
    power_mw: 1,
    capacity_mwh: 2,
    charge_efficiency: 0.92,
    discharge_efficiency: 0.92,
    soc_min: 0.05,
    soc_max: 0.95,
    max_cycles: 1,
    degradation_cost: 50,
    capex_per_kwh: 800,
    om_rate: 0.02,
    capacity_price: 0,
    ancillary_income: 0,
    discharge_subsidy: 0,
    charge_fee: 0,
    transmission_fee: 0,
    aux_price: 0,
  };
  const summary = {
    days: 30,
    live_days: 15,
    revenue: 19800,
    aux_income: 0,
    subsidy: 0,
    fee_cost: 0,
    trans_cost: 0,
    degradation: 2700,
    om: 2630,
    net: 14470,
    optimal: 18600,
    capture: 0.78,
    spot_profit: 17100,
    classic_profit: 12100,
    classic_loss_days: 2,
    algo_gain: 2370,
    naive_profit: 10400,
    naive_loss_days: 4,
    vs_naive_gain: 4070,
    loss_days: 1,
    capex: 1600000,
    annual_cash: 176000,
    payback_years: 9.1,
    other: 0,
    fixed_income: 0,
    econ: null,
  };
  const items = Array.from({ length: 14 }, (_, idx) => {
    const d = addDays(BASE_DATE, -(13 - idx));
    return {
      strategy: 'rolling',
      bid: { pc: 165, pd: 420, expected: 540, scenarios: 50, source: 'ensemble', idle: false },
      market: 'real_time',
      model: 'blend',
      date: d,
      kind: idx >= 7 ? 'live' : 'replay',
      status: 'settled',
      preliminary: false,
      charge_mwh: 1.9,
      discharge_mwh: 1.62,
      expected: 540,
      profit: 480 + ((idx % 4) - 1) * 95,
      optimal: 650,
      classic_profit: 390,
      naive_profit: 320,
    };
  });
  return {
    is_demo: true,
    preset: '1mw2h',
    policy: false,
    active_model: 'blend',
    models: [
      { id: 'blend', name: '集成融合' },
      { id: 'boost', name: 'GBDT' },
      { id: 'ridge', name: '岭回归' },
      { id: 'naive', name: '昨日基线' },
    ],
    plants: [
      {
        id: 1,
        params,
        strategies: {
          rolling: { summary, compare: summary, live: summary, items },
          fixed: { summary, compare: summary, live: summary, items },
          bid: { summary, compare: summary, live: summary, items },
        },
      },
    ],
    items_by_strategy: { rolling: items, fixed: items },
    accuracy: {
      day_ahead: { days: 30, mae: { blend: 29.4, boost: 33.2, ridge: 36.8, naive: 48.1 } },
      real_time: { days: 30, mae: { blend: 35.1, boost: 38.6, ridge: 41.2, naive: 53.7 } },
    },
    rolling_accuracy: {
      days: 30,
      buckets: ['06:00', '12:00', '18:00'],
      models: {
        blend: { '06:00': { mae: 28, day_before_mae: 35 }, '12:00': { mae: 25, day_before_mae: 34 }, '18:00': { mae: 31, day_before_mae: 39 } },
        boost: {},
        ridge: {},
        naive: {},
      },
    },
    ensemble: { days: 30, first: addDays(BASE_DATE, -30), last: BASE_DATE },
    data: { first: addDays(BASE_DATE, -30), last: BASE_DATE, days: 30, missing: [], incomplete: [] },
    date_range: { first: addDays(BASE_DATE, -30), last: BASE_DATE },
    status: { last_run_at: `${BASE_DATE}T08:00:00+08:00`, error: '' },
    email: '',
  };
}

function makeVppDayDetail() {
  const slots = makePriceSlots(0);
  const da = slots.map((s) => s.day_ahead);
  const rt = slots.map((s) => s.real_time);
  const charge = Array.from({ length: 96 }, (_, i) => (i >= 44 && i < 52 ? 1.0 : 0));
  const discharge = Array.from({ length: 96 }, (_, i) => (i >= 72 && i < 80 ? 1.0 : 0));
  const soc = Array.from({ length: 96 }, (_, i) => {
    if (i < 44) return 0.1;
    if (i < 52) return Number((0.1 + ((i - 43) / 8) * 0.8).toFixed(3));
    if (i < 72) return 0.9;
    if (i < 80) return Number((0.9 - ((i - 71) / 8) * 0.8).toFixed(3));
    return 0.1;
  });
  return {
    strategy: 'rolling',
    bid: { pc: 165, pd: 420, expected: 540, scenarios: 50, source: 'ensemble', idle: false },
    cleared: true,
    market: 'real_time',
    model: 'blend',
    date: BASE_DATE,
    kind: 'live',
    created_at: `${BASE_DATE}T08:00:00+08:00`,
    params: makeVppDemoOverview().plants[0].params,
    init_soc: 0.1,
    train_days: 30,
    predicted: { day_ahead: da.map((v) => v + 12), real_time: rt.map((v) => v - 10) },
    actual: { day_ahead: da, real_time: rt },
    charge,
    discharge,
    soc,
  };
}

function makeGridDispatch() {
  const times = Array.from({ length: 72 }, (_, idx) => {
    const dayOffset = Math.floor(idx / 24);
    const hr = idx % 24;
    return `${addDays(BASE_DATE, dayOffset)}T${pad2(hr)}:00:00+08:00`;
  });
  const makeSummary = (overrides = {}) => ({
    wind_cap_gw: 520,
    solar_cap_gw: 880,
    total_re_cap_gw: 1400,
    load_gwh: 72000,
    peak_load_gw: 1120,
    wind_avail_gwh: 12800,
    wind_actual_gwh: 12420,
    wind_curtail_gwh: 380,
    wind_util_pct: 97.0,
    solar_avail_gwh: 10800,
    solar_actual_gwh: 10214,
    solar_curtail_gwh: 585.6,
    solar_util_pct: 94.6,
    re_avail_gwh: 23600,
    re_actual_gwh: 22634.4,
    re_curtail_gwh: 965.6,
    re_util_pct: 95.9,
    re_share_pct: 31.4,
    curtail_hours: 18,
    peak_curtail_gw: 144.8,
    peak_curtail_time: times[12],
    peak_curtail_index: 12,
    storage_charge_gwh: 420,
    storage_discharge_gwh: 360,
    net_export_gwh: 0,
    min_net_load_gw: 560,
    max_net_load_gw: 940,
    max_net_load_ramp_gw: 86,
    risk_level: 'medium',
    ...overrides,
  });
  const makeSeries = (scale = 1) =>
    times.map((t, idx) => {
      const hr = idx % 24;
      const load = Number(((960 + 140 * Math.sin(((hr - 8) / 24) * Math.PI * 2)) * scale).toFixed(2));
      const windA = Number(((185 + 32 * Math.cos((idx / 24) * Math.PI * 2)) * scale).toFixed(2));
      const solarA =
        hr >= 7 && hr <= 17
          ? Number((320 * Math.sin(((hr - 7) / 10) * Math.PI) * scale).toFixed(2))
          : 0;
      const curt = hr >= 11 && hr <= 14 ? Number((28 * scale).toFixed(2)) : 0;
      const reA = Number((windA + solarA).toFixed(2));
      const reAct = Number(Math.max(0, reA - curt).toFixed(2));
      const windAct = Number(Math.max(0, windA - curt * 0.35).toFixed(2));
      const solarAct = Number(Math.max(0, reAct - windAct).toFixed(2));
      const conv = Number(Math.max(120 * scale, load - reAct).toFixed(2));
      return {
        time: t,
        load_gw: load,
        net_load_gw: Number((load - reAct).toFixed(2)),
        wind_avail_gw: windA,
        wind_actual_gw: windAct,
        wind_curtail_gw: Number((windA - windAct).toFixed(2)),
        solar_avail_gw: solarA,
        solar_actual_gw: solarAct,
        solar_curtail_gw: Number((solarA - solarAct).toFixed(2)),
        dpv_actual_gw: Number((solarAct * 0.38).toFixed(2)),
        re_avail_gw: reA,
        re_actual_gw: reAct,
        re_curtail_gw: curt,
        conv_gw: conv,
        storage_chg_gw: hr >= 11 && hr <= 14 ? Number((14 * scale).toFixed(2)) : 0,
        storage_dis_gw: hr >= 18 && hr <= 21 ? Number((12 * scale).toFixed(2)) : 0,
        util_pct: reA > 0 ? Number(((reAct / reA) * 100).toFixed(1)) : 100,
        net_export_gw: 0,
      };
    });
  const natSeries = makeSeries(1);
  const makeNode = (node_id, name, region, province, load_lat, load_lon, scale, extra = {}) => {
    const s = makeSeries(scale);
    return {
      ...makeSummary({ re_curtail_gwh: Number((95 * scale).toFixed(1)), net_export_gwh: extra.net_export_gwh ?? 12.5, ...extra }),
      node_id,
      name,
      region,
      province,
      load_lat,
      load_lon,
      dpv_red_share_pct: 22,
      hourly: {
        load_gw: s.map((p) => p.load_gw),
        net_load_gw: s.map((p) => p.net_load_gw),
        wind_avail_gw: s.map((p) => p.wind_avail_gw),
        wind_actual_gw: s.map((p) => p.wind_actual_gw),
        solar_avail_gw: s.map((p) => p.solar_avail_gw),
        solar_actual_gw: s.map((p) => p.solar_actual_gw),
        dpv_actual_gw: s.map((p) => p.dpv_actual_gw),
        re_avail_gw: s.map((p) => p.re_avail_gw),
        re_actual_gw: s.map((p) => p.re_actual_gw),
        re_curtail_gw: s.map((p) => p.re_curtail_gw),
        conv_gw: s.map((p) => p.conv_gw),
        net_export_gw: s.map(() => 2.4),
        storage_chg_gw: s.map((p) => p.storage_chg_gw),
        storage_dis_gw: s.map((p) => p.storage_dis_gw),
        util_pct: s.map((p) => p.util_pct),
      },
    };
  };
  const nodes = [
    makeNode('sc', '四川电网', '西南', '四川省', 30.67, 104.06, 0.14, { re_util_pct: 96.4 }),
    makeNode('hb_c', '湖北电网', '华中', '湖北省', 30.59, 114.3, 0.12, { re_util_pct: 98.1 }),
    makeNode('yn', '云南电网', '南方', '云南省', 25.04, 102.71, 0.11, { re_util_pct: 95.8 }),
    makeNode('gd_prd', '广东珠三角', '南方', '广东省', 23.13, 113.26, 0.16, { re_util_pct: 99.2, net_export_gwh: -84 }),
    makeNode('fj', '福建电网', '华东', '福建省', 26.07, 119.3, 0.09, { re_util_pct: 98.6 }),
    makeNode('zj', '浙江电网', '华东', '浙江省', 30.27, 120.15, 0.15, { re_util_pct: 98.8, net_export_gwh: -62 }),
    makeNode('ln', '辽宁电网', '东北', '辽宁省', 41.8, 123.43, 0.08, { re_util_pct: 92.4 }),
    makeNode('js_north', '江苏苏北', '华东', '江苏省', 33.96, 119.12, 0.12, { re_util_pct: 95.2 }),
    makeNode('sd', '山东电网', '华北', '山东省', 36.65, 117.12, 0.14, { re_util_pct: 93.8 }),
    makeNode('gx', '广西电网', '南方', '广西壮族自治区', 22.82, 108.37, 0.07, { re_util_pct: 97.1 }),
    makeNode('hi', '海南电网', '南方', '海南省', 20.04, 110.2, 0.04, { re_util_pct: 99.1 }),
  ];
  const regions = [
    { ...makeSummary({ re_util_pct: 97.6, risk_level: 'low' }), region: '华东', operator: '国家电网华东分部', role: '核心受端', node_ids: ['zj', 'js_north', 'fj'], node_count: 3, provinces: ['浙江省', '江苏省', '福建省'], series: makeSeries(0.36) },
    { ...makeSummary({ re_util_pct: 98.1, risk_level: 'low' }), region: '南方', operator: '南方电网', role: '西电东送受端', node_ids: ['gd_prd', 'yn', 'gx', 'hi'], node_count: 4, provinces: ['广东省', '云南省', '广西壮族自治区', '海南省'], series: makeSeries(0.38) },
    { ...makeSummary({ re_util_pct: 96.4, risk_level: 'medium' }), region: '西南', operator: '国家电网西南分部', role: '水电送端', node_ids: ['sc'], node_count: 1, provinces: ['四川省'], series: makeSeries(0.14) },
    { ...makeSummary({ re_util_pct: 92.4, risk_level: 'high' }), region: '东北', operator: '国家电网东北分部', role: '新能源送端', node_ids: ['ln'], node_count: 1, provinces: ['辽宁省'], series: makeSeries(0.08) },
  ];
  const basins = [
    {
      basin_id: 'jinsha_lower',
      name: '金沙江下游',
      region_label: '川滇界',
      gauge_lat: 27.9,
      gauge_lon: 103.6,
      centroid_lat: 27.6,
      centroid_lon: 102.9,
      major_station_count: 4,
      major_installed_gw: 46.5,
      reg_storage_100m3: 245,
      discharge_m3s: 1780,
      clim_m3s: 1600,
      anomaly_pct: 11,
      wetness_pct: 20,
      wetness_30d_pct: 22,
      status: '平水',
      ice_regime: 'none',
      excl_area_km2: 128000,
      total_up_area_km2: 458000,
      elev_mean_m: 1874,
      elev_bands: [0.22, 0.44, 0.28, 0.06],
      routing_lag_hours: 18,
      rain_72h_mm: 0.2,
      snowmelt_72h_mm: 0,
      soil_wetness_pct: 36,
      swe_mm: 1.2,
      hourly_q_m3s: Array.from({ length: 24 }, (_, i) => Math.round(1720 + 90 * Math.sin(i / 4))),
      outline: [[101.2, 26.4], [104.2, 26.4], [104.5, 29.0], [101.5, 29.0]],
    },
    {
      basin_id: 'yangtze_tg',
      name: '长江干流(三峡)',
      region_label: '湖北/华中',
      gauge_lat: 30.8,
      gauge_lon: 111.0,
      centroid_lat: 30.5,
      centroid_lon: 109.6,
      major_station_count: 2,
      major_installed_gw: 25.2,
      reg_storage_100m3: 221,
      discharge_m3s: 7600,
      clim_m3s: 5240,
      anomaly_pct: 45,
      wetness_pct: 26,
      wetness_30d_pct: 28,
      status: '偏丰',
      ice_regime: 'none',
      excl_area_km2: 184000,
      total_up_area_km2: 1000000,
      elev_mean_m: 820,
      elev_bands: [0.68, 0.26, 0.06, 0],
      routing_lag_hours: 24,
      upstream_basin_ids: ['jinsha_lower'],
      rain_72h_mm: 32.0,
      snowmelt_72h_mm: 0,
      soil_wetness_pct: 48,
      swe_mm: 0,
      storm_delta_pct: 22.0,
      hourly_q_m3s: Array.from({ length: 24 }, (_, i) => Math.round(7400 + 320 * Math.sin(i / 5))),
      outline: [[106.8, 29.2], [111.8, 29.2], [111.8, 31.6], [106.8, 31.6]],
    },
    {
      basin_id: 'lancang',
      name: '澜沧江',
      region_label: '云南',
      gauge_lat: 24.7,
      gauge_lon: 100.1,
      centroid_lat: 25.8,
      centroid_lon: 99.6,
      major_station_count: 8,
      major_installed_gw: 22.8,
      reg_storage_100m3: 237,
      discharge_m3s: 883,
      clim_m3s: 536,
      anomaly_pct: 65,
      wetness_pct: 49,
      wetness_30d_pct: 45,
      status: '偏丰',
      ice_regime: 'none',
      excl_area_km2: 142000,
      elev_mean_m: 3189,
      elev_bands: [0.12, 0.34, 0.36, 0.18],
      routing_lag_hours: 20,
      rain_72h_mm: 0,
      snowmelt_72h_mm: 0,
      soil_wetness_pct: 42,
      swe_mm: 3.4,
      hourly_q_m3s: Array.from({ length: 24 }, (_, i) => Math.round(860 + 45 * Math.sin(i / 4))),
      outline: [[98.6, 22.8], [100.9, 22.8], [100.9, 28.4], [98.6, 28.4]],
    },
    {
      basin_id: 'songhua_yalu',
      name: '松花江/鸭绿江',
      region_label: '东北',
      gauge_lat: 43.2,
      gauge_lon: 126.9,
      centroid_lat: 43.5,
      centroid_lon: 127.0,
      major_station_count: 4,
      major_installed_gw: 4.8,
      reg_storage_100m3: 170,
      discharge_m3s: 310,
      clim_m3s: 295,
      anomaly_pct: 5,
      wetness_pct: 18,
      wetness_30d_pct: 19,
      status: '平水',
      ice_regime: 'frozen',
      ice_regime_label: '冰封期',
      ice_peak_cap_pct: 88,
      ice_small_ror_pct: 28,
      temp_mean_c: -11.4,
      excl_area_km2: 96000,
      elev_mean_m: 480,
      elev_bands: [0.92, 0.08, 0, 0],
      routing_lag_hours: 16,
      rain_72h_mm: 0.4,
      snowmelt_72h_mm: 0,
      soil_wetness_pct: 28,
      swe_mm: 24.5,
      hourly_q_m3s: Array.from({ length: 24 }, () => 310),
      outline: [[124.8, 41.4], [129.8, 41.4], [129.8, 45.6], [124.8, 45.6]],
    },
    ...[
      ['yalong', '雅砻江', '四川', 28.4, 101.6, 19.2, 6, 980, 920, 7, '平水'],
      ['dadu', '大渡河', '四川', 29.5, 102.2, 16.4, 7, 740, 690, 7, '平水'],
      ['yellow_upper', '黄河上游', '青海/甘肃', 36.0, 101.5, 15.8, 8, 620, 610, 2, '平水'],
      ['wujiang', '乌江', '贵州', 27.6, 107.4, 11.6, 6, 480, 520, -8, '平水'],
      ['hongshui', '红水河', '广西/贵州', 24.6, 107.2, 11.2, 5, 1120, 980, 14, '偏丰'],
      ['minjiang_fj', '闽江/浙闽', '福建/浙江', 26.8, 118.8, 5.5, 3, 640, 590, 8, '平水'],
    ].map(([basin_id, name, region_label, lat, lon, major_installed_gw, major_station_count, discharge_m3s, clim_m3s, anomaly_pct, status]) => ({
      basin_id,
      name,
      region_label,
      gauge_lat: lat,
      gauge_lon: lon,
      centroid_lat: lat,
      centroid_lon: lon,
      major_station_count,
      major_installed_gw,
      reg_storage_100m3: 88,
      discharge_m3s,
      clim_m3s,
      anomaly_pct,
      wetness_pct: 28,
      wetness_30d_pct: 28,
      status,
      ice_regime: 'none',
      excl_area_km2: 80000,
      elev_mean_m: 1400,
      routing_lag_hours: 18,
      rain_72h_mm: 0.2,
      snowmelt_72h_mm: 0,
      soil_wetness_pct: 34,
      swe_mm: 0,
      hourly_q_m3s: Array.from({ length: 24 }, () => discharge_m3s),
      outline: [[lon - 1.1, lat - 0.9], [lon + 1.1, lat - 0.9], [lon + 1.1, lat + 0.9], [lon - 1.1, lat + 0.9]],
    })),
  ];
  const nuclear_bases = [
    { base_id: 'nuc_dayawan', name: '大亚湾/岭澳核电基地', node_id: 'gd_prd', province: '广东省', lat: 22.6, lon: 114.54, installed_gw: 6.12, units: 6, reactor_tech: 'M310 / CPR1000', avail_pct: 94 },
    { base_id: 'nuc_taipingling', name: '惠州太平岭核电(1号)', node_id: 'gd_prd', province: '广东省', lat: 22.71, lon: 115.05, installed_gw: 1.2, units: 1, reactor_tech: '华龙一号', avail_pct: 94 },
    { base_id: 'nuc_yangjiang', name: '阳江核电基地', node_id: 'gd_prd', province: '广东省', lat: 21.71, lon: 112.26, installed_gw: 6.52, units: 6, reactor_tech: 'CPR1000 / ACPR1000', avail_pct: 94 },
    { base_id: 'nuc_taishan', name: '台山核电基地', node_id: 'gd_prd', province: '广东省', lat: 21.92, lon: 112.98, installed_gw: 3.5, units: 2, reactor_tech: 'EPR 三代', avail_pct: 94 },
    { base_id: 'nuc_ningde', name: '宁德核电基地', node_id: 'fj', province: '福建省', lat: 27.04, lon: 120.28, installed_gw: 4.36, units: 4, reactor_tech: 'CPR1000', avail_pct: 94 },
    { base_id: 'nuc_fuqing', name: '福清核电基地', node_id: 'fj', province: '福建省', lat: 25.44, lon: 119.45, installed_gw: 6.67, units: 6, reactor_tech: 'M310 / 华龙一号', avail_pct: 94 },
    { base_id: 'nuc_zhangzhou', name: '漳州核电基地(1-2号)', node_id: 'fj', province: '福建省', lat: 23.83, lon: 117.49, installed_gw: 2.42, units: 2, reactor_tech: '华龙一号', avail_pct: 94 },
    { base_id: 'nuc_qinshan', name: '秦山/方家山核电基地', node_id: 'zj', province: '浙江省', lat: 30.44, lon: 120.96, installed_gw: 6.66, units: 9, reactor_tech: 'CNP / CANDU / M310', avail_pct: 94 },
    { base_id: 'nuc_sanmen', name: '三门核电基地', node_id: 'zj', province: '浙江省', lat: 29.1, lon: 121.64, installed_gw: 2.5, units: 2, reactor_tech: 'AP1000', avail_pct: 94 },
    { base_id: 'nuc_sanao', name: '苍南三澳核电(1-2号)', node_id: 'zj', province: '浙江省', lat: 27.2, lon: 120.51, installed_gw: 2.42, units: 2, reactor_tech: '华龙一号', avail_pct: 94 },
    { base_id: 'nuc_hongyanhe', name: '大连红沿河核电基地', node_id: 'ln', province: '辽宁省', lat: 39.8, lon: 121.48, installed_gw: 6.71, units: 6, reactor_tech: 'CPR1000 / ACPR1000', avail_pct: 94 },
    { base_id: 'nuc_tianwan', name: '连云港田湾核电基地', node_id: 'js_north', province: '江苏省', lat: 34.69, lon: 119.46, installed_gw: 6.61, units: 6, reactor_tech: 'VVER-1000 / ACPR1000', avail_pct: 94 },
    { base_id: 'nuc_haiyang', name: '烟台海阳核电基地', node_id: 'sd', province: '山东省', lat: 36.71, lon: 121.38, installed_gw: 2.5, units: 2, reactor_tech: 'AP1000', avail_pct: 94 },
    { base_id: 'nuc_shidaowan', name: '荣成石岛湾核电', node_id: 'sd', province: '山东省', lat: 36.97, lon: 122.52, installed_gw: 3.21, units: 3, reactor_tech: 'HTR-PM / CAP1400', avail_pct: 94 },
    { base_id: 'nuc_fangchenggang', name: '防城港核电基地', node_id: 'gx', province: '广西壮族自治区', lat: 21.67, lon: 108.56, installed_gw: 4.52, units: 4, reactor_tech: 'CPR1000 / 华龙一号', avail_pct: 94 },
    { base_id: 'nuc_changjiang', name: '昌江核电基地', node_id: 'hi', province: '海南省', lat: 19.46, lon: 108.9, installed_gw: 2.63, units: 4, reactor_tech: 'CNP600 / 华龙一号', avail_pct: 94 },
  ];
  return {
    generated_at: new Date().toISOString(),
    hours: 72,
    model: 'ifs',
    model_requested: 'ifs',
    station_count: 17842,
    county_count: 2846,
    grid_point_count: 1420,
    region_count: regions.length,
    node_count: nodes.length,
    corridor_count: 2,
    fetch_ms: 42,
    solve_ms: 18,
    times,
    national: {
      summary: makeSummary(),
      series: natSeries,
    },
    regions,
    nodes,
    corridors: [
      {
        corridor_id: 'sc_zj_uhvdc',
        name: '白鹤滩—浙江直流',
        kind: 'uhvdc',
        from_node: 'sc',
        from_name: '四川电网',
        from_region: '西南',
        to_node: 'zj',
        to_name: '浙江电网',
        to_region: '华东',
        cap_gw: 8.0,
        eff_cap_gw: 8.0,
        net_gwh: 412,
        peak_gw: 7.4,
        avg_loading_pct: 72.5,
        peak_loading_pct: 92.5,
        peak_time: times[12],
        peak_index: 12,
        congested_hours: 4,
        hourly_gw: times.map((_, i) => Number((5.2 + 2.2 * Math.sin((i / 24) * Math.PI * 2)).toFixed(2))),
      },
      {
        corridor_id: 'yn_gd_uhvdc',
        name: '楚穗直流',
        kind: 'uhvdc',
        from_node: 'yn',
        from_name: '云南电网',
        from_region: '南方',
        to_node: 'gd_prd',
        to_name: '广东珠三角',
        to_region: '南方',
        cap_gw: 5.0,
        eff_cap_gw: 5.0,
        net_gwh: 290,
        peak_gw: 4.5,
        avg_loading_pct: 80.5,
        peak_loading_pct: 90.0,
        peak_time: times[13],
        peak_index: 13,
        congested_hours: 2,
        hourly_gw: times.map((_, i) => Number((3.8 + 0.7 * Math.sin((i / 24) * Math.PI * 2)).toFixed(2))),
      },
    ],
    intra_bottlenecks: [],
    alerts: [
      ['al-1', 'curtailment', 'high', '东北', 'ln', '辽宁电网', null, '辽宁午间新能源消纳承压', '午间风电高发叠加供热机组必开约束，预计出现阶段性弃风。', 2.8, 18.4, 89.2],
      ['al-2', 'curtailment', 'high', '西北', 'xj_base', '新疆电源送出区', null, '新疆午间光伏弃电风险', '午间辐照走强叠加通道外送上限约束。', 3.4, 21.6, 86.5],
      ['al-3', 'corridor', 'high', '西北', null, null, 'uhv_qd', '吉泉直流重载预警', '午间高载运行持续 6 小时，峰值负载率 96%。', null, null, null],
      ['al-4', 'curtailment', 'medium', '西北', 'gs_hexi', '甘肃河西', null, '河西走廊风光出力抬升', '午后通道余量收紧，建议提前安排储能充电。', 1.6, 9.8, 92.4],
      ['al-5', 'curtailment', 'medium', '华北', 'mx_west', '蒙西西部', null, '蒙西夜间风电爬坡', '低谷时段风电大发，火电调峰逼近下限。', 1.9, 11.2, 91.0],
      ['al-6', 'curtailment', 'medium', '西北', 'qh', '青海电网', null, '青海光伏午峰消纳偏紧', '水光互补库容偏高，午间弃光风险抬升。', 1.2, 7.5, 93.8],
      ['al-7', 'curtailment', 'medium', '华北', 'sd', '山东电网', null, '山东分布式午间反送压力', '午间分布式光伏高发压低净负荷。', 1.5, 8.1, 94.1],
    ].map(([id, kind, severity, region, node_id, node_name, corridor_id, title, detail, curtail_gw, curtail_gwh, util_pct], idx) => ({
      id,
      kind,
      severity,
      region,
      node_id,
      node_name,
      corridor_id,
      corridor_name: corridor_id ? '吉泉直流' : null,
      time: times[10 + idx],
      time_index: 10 + idx,
      curtail_gw,
      curtail_gwh,
      util_pct,
      peak_loading_pct: corridor_id ? 96.2 : null,
      congested_hours: corridor_id ? 6 : null,
      title,
      detail,
    })),
    spot_signals: {},
    hydro_nuclear: {
      hydrology_source: 'copernicus_glofas_v4',
      target_date: BASE_DATE,
      basin_count: basins.length,
      major_hydro_station_count: 18,
      major_hydro_installed_gw: 99.3,
      national_hydro_gw: 375.0,
      national_hydro_anomaly_pct: 28.4,
      nuclear_base_count: nuclear_bases.length,
      nuclear_unit_count: nuclear_bases.reduce((acc, b) => acc + b.units, 0),
      national_nuclear_gw: Number(nuclear_bases.reduce((acc, b) => acc + b.installed_gw, 0).toFixed(1)),
      nuclear_seasonal_avail_pct: 94,
      storm_alert_basin_count: 0,
      frozen_basin_count: 1,
      basins,
      nuclear_bases,
    },
  };
}

const STATION_FORECAST = makeStationForecast();
const STATION_TRADING = makeStationTrading();
const PRICE_DAY = makePriceDay();
const PRICE_NEXUS = makePriceNexus();
const PRICE_FORECAST = makePriceForecast();
const PRICE_DART = makePriceDart();
const POWER_OUTLOOK = makePowerOutlook();
const GRID_DISPATCH = makeGridDispatch();
const VPP_OVERVIEW = makeVppDemoOverview();
const VPP_DAY = makeVppDayDetail();

function makeStorageRank() {
  const item = {
    rank: 1,
    area_code: '320000000000',
    province_code: '320000',
    name: '江苏',
    status: 'ok',
    valid_days: 30,
    rt_days: 30,
    first_date: addDays(BASE_DATE, -29),
    last_date: BASE_DATE,
    avg_da_price: 278.4,
    avg_spread: 382.5,
    max_spread: 620.0,
    negative_hours: 14,
    negative_charge_share: 0.18,
    total_profit: 19800,
    daily_profit: 660,
    annual_profit_per_mw: 240900,
    annual_net_cash: 208900,
    tou_total_profit: 14200,
    vs_tou_gain: 5600,
    rt_oracle_total_profit: 23400,
    rt_extra_potential: 3600,
    avg_daily_cycles: 1.05,
    total_discharge_mwh: 52.4,
    capex: 1600000,
    om_year: 32000,
    payback_years: 7.7,
  };
  const slots = makePriceSlots(0);
  const daily = Array.from({ length: 14 }, (_, idx) => ({
    date: addDays(BASE_DATE, -(13 - idx)),
    da_avg: 270 + (idx % 5) * 12,
    rt_avg: 276 + (idx % 4) * 14,
    spread: 350 + (idx % 6) * 28,
    neg_hours: idx % 3 === 0 ? 2 : 0,
    profit: 580 + (idx % 5) * 65,
    tou_profit: 430 + (idx % 4) * 40,
    rt_oracle_profit: 720 + (idx % 5) * 70,
    cycles: 1.0,
    discharge_mwh: 1.72,
  }));
  const detail = {
    area_code: '320000000000',
    name: '江苏',
    summary: item,
    daily,
    day_detail: {
      date: BASE_DATE,
      market_used: 'day_ahead',
      day_ahead: slots.map((s) => s.day_ahead),
      real_time: slots.map((s) => s.real_time),
      charge: VPP_DAY.charge,
      discharge: VPP_DAY.discharge,
      soc: VPP_DAY.soc,
      profit: 660,
      gross: 750,
      degradation: 90,
      discharge_mwh: 1.68,
      cycles: 1.0,
      spread: 412,
    },
  };
  return {
    rank: {
      generated_at: `${BASE_DATE}T08:00:00+08:00`,
      params: {
        days: 30,
        power_mw: 1,
        capacity_mwh: 2,
        duration_hours: 2,
        round_trip_eff: 0.85,
        max_cycles: 1,
        degradation_cost: 50,
        capex_per_kwh: 800,
        om_rate: 0.02,
        market: 'day_ahead',
      },
      window: { first_date: addDays(BASE_DATE, -29), last_date: BASE_DATE, total_days: 30 },
      summary: {
        total_areas: 29,
        active_areas: 26,
        top_area: '江苏',
        top_area_code: '320000000000',
        top_annual_profit_per_mw: 240900,
        top_payback_years: 7.7,
        avg_annual_profit_per_mw: 168400,
        avg_spread: 295.2,
      },
      items: [item],
      top_detail: detail,
    },
    detail,
  };
}

const STORAGE_RANK = makeStorageRank();

export function resolveMockApi(rawUrl) {
  const url = new URL(rawUrl, 'http://127.0.0.1');
  const p = url.pathname;

  if (p === '/api/auth/session') {
    return { status: 200, json: { authenticated: false, email: null, is_admin: false } };
  }
  if (p === '/api/analytics/pv') {
    return { status: 200, json: { ok: true } };
  }
  if (p === '/api/site-stations') {
    return {
      status: 200,
      json: {
        stations: [
          STATION_FORECAST.station,
          {
            id: 'xinjiang-chongqi',
            name: 'Xinjiang - Chongqi',
            short_name: 'Xinjiang - Chongqi',
            province: '新疆维吾尔自治区',
            city: '哈密市',
            type: 'wind',
            latitude: 42.82,
            longitude: 93.51,
            capacity_kw: 4200000,
          },
        ],
        total: 2,
        has_more: false,
        counts: { all: 13367, wind: 6420, solar: 6947 },
        regions: ['甘肃省', '江苏省', '新疆维吾尔自治区'],
      },
    };
  }
  if (p === '/api/site-forecast') {
    return { status: 200, json: STATION_FORECAST };
  }
  if (p === '/api/site-forecast/trading') {
    return { status: 200, json: STATION_TRADING };
  }
  if (p.startsWith('/api/satellite/himawari/station/')) {
    return {
      status: 200,
      binary: ONE_BY_ONE_PNG,
      contentType: 'image/png',
      headers: {
        'X-Satellite-Bounds': '104.0,32.0,111.0,39.0',
        'X-Satellite-Time': '202612300000',
      },
    };
  }
  if (p === '/api/stations/new-feed') {
    return {
      status: 200,
      json: {
        generated_at: `${BASE_DATE}T08:00:00+08:00`,
        days: 30,
        total_new: 2,
        total_mw: 8701,
        wind_count: 2,
        solar_count: 0,
        items: [
          {
            id: 'gansu-qingyang-b1',
            short_name: '甘肃庆阳风光综合新能源示范...',
            name: '甘肃庆阳风光综合新能源示范项目B1区 (华能)等12期',
            province: '甘肃省',
            city: '庆阳市',
            type: 'wind',
            capacity_mw: 4501,
            discovered_at: `${BASE_DATE}T01:00:00+08:00`,
          },
        ],
      },
    };
  }
  if (p === '/api/price/status') {
    return {
      status: 200,
      json: {
        state: 'valid',
        message: '正常',
        checked_at: `${BASE_DATE}T08:00:00+08:00`,
        token_updated_at: `${BASE_DATE}T00:00:00+08:00`,
        issued_at: `${BASE_DATE}T00:00:00+08:00`,
        estimated_expire_at: '2027-01-30T00:00:00+08:00',
        last_data_at: `${BASE_DATE}T08:00:00+08:00`,
        next_run_at: `${BASE_DATE}T09:00:00+08:00`,
      },
    };
  }
  if (p === '/api/price/dates') {
    return {
      status: 200,
      json: {
        items: [
          { date: BASE_DATE, has_curve: true, has_average: true },
          { date: addDays(BASE_DATE, -1), has_curve: true, has_average: true },
        ],
      },
    };
  }
  if (p === '/api/price/day') {
    return { status: 200, json: PRICE_DAY };
  }
  if (p === '/api/price/nexus') {
    return { status: 200, json: PRICE_NEXUS };
  }
  if (p === '/api/price/forecast') {
    const reqDate = url.searchParams.get('date') || url.searchParams.get('target_date') || addDays(BASE_DATE, 1);
    const reqModel = url.searchParams.get('model') || 'ensemble';
    return {
      status: 200,
      json: makePriceForecast(reqDate, reqModel),
    };
  }
  if (p === '/api/price/forecast-analysis') {
    const areaCode = url.searchParams.get('area_code') || '320000000000';
    const reqDate = url.searchParams.get('date') || addDays(BASE_DATE, 1);
    const reqModel = url.searchParams.get('model') || 'ensemble';
    const lookback = Number(url.searchParams.get('lookback_days') || 45);
    const hourly = Array.from({ length: 24 }, (_, h) => {
      const load = Number((68 + (h >= 17 && h <= 21 ? 14 : h <= 5 ? -8 : 2)).toFixed(2));
      const wind = Number((7.5 + (h % 4) * 0.5).toFixed(2));
      const solar = h >= 7 && h <= 18 ? Number(Math.max(0, 18 * (1 - Math.abs(h - 12.5) / 5.5)).toFixed(2)) : 0;
      const re = Number((wind + solar).toFixed(2));
      const hn = 4.2;
      const netExp = -8.5;
      const bid = Number((load + netExp - wind - solar - hn).toFixed(2));
      const p50 = Number((130 + bid * 5.2).toFixed(1));
      return {
        hour: h,
        time: `${String(h).padStart(2, '0')}:00`,
        load_gw: load,
        wind_actual_gw: wind,
        solar_actual_gw: solar,
        re_actual_gw: re,
        re_curtail_gw: 0,
        net_export_gw: netExp,
        hydro_floor_gw: 0.4,
        nuclear_floor_gw: 3.8,
        hydro_nuclear_gw: hn,
        net_load_gw: Number((load - re).toFixed(2)),
        bidding_space_gw: bid,
        price_p50: p50,
      };
    });
    const prevP50 = hourly.map((r) => Number((r.price_p50 - (r.hour >= 17 && r.hour <= 20 ? 32 : 6)).toFixed(1)));
    const prevBid = hourly.map((r) => Number((r.bidding_space_gw - (r.hour >= 17 && r.hour <= 20 ? 2.6 : 0.4)).toFixed(2)));
    const prevRe = hourly.map((r) => Number((r.re_actual_gw + 1.1).toFixed(2)));
    const prevLoad = hourly.map((r) => Number((r.load_gw - 0.5).toFixed(2)));
    const deltaP = hourly.map((r, i) => Number((r.price_p50 - prevP50[i]).toFixed(1)));
    const deltaBid = hourly.map((r, i) => Number((r.bidding_space_gw - prevBid[i]).toFixed(2)));
    const deltaRe = hourly.map((r, i) => Number((r.re_actual_gw - prevRe[i]).toFixed(2)));
    const deltaLoad = hourly.map((r, i) => Number((r.load_gw - prevLoad[i]).toFixed(2)));
    const scatterPoints = [];
    for (let d = 1; d <= 10; d++) {
      const ds = addDays(BASE_DATE, -d);
      for (const r of hourly) {
        const x = Number((r.bidding_space_gw + ((d % 5) - 2) * 1.6).toFixed(2));
        const da = Number((125 + x * 5.1 + ((d + r.hour) % 3 - 1) * 12).toFixed(1));
        scatterPoints.push({
          d: ds,
          h: r.hour,
          x,
          da,
          rt: Number((da + 8).toFixed(1)),
          p: r.hour >= 10 && r.hour <= 15 ? 'valley' : r.hour >= 17 && r.hour <= 21 ? 'peak' : 'other',
        });
      }
    }
    const fitObj = {
      n_points: scatterPoints.length,
      n_days: 10,
      slope: 5.1,
      intercept: 125.0,
      r2: 0.91,
      pearson_r: 0.95,
      line: [[25, 252.5], [72, 492.2]],
      curve: [
        { x: 28, p25: 245, p50: 268, p75: 290, n: 40 },
        { x: 38, p25: 295, p50: 319, p75: 342, n: 40 },
        { x: 48, p25: 345, p50: 370, p75: 395, n: 40 },
        { x: 58, p25: 398, p50: 421, p75: 446, n: 40 },
        { x: 68, p25: 448, p50: 472, p75: 498, n: 40 },
      ],
    };
    return {
      status: 200,
      json: {
        area_code: areaCode,
        name: areaCode === '370000000000' ? '山东' : '江苏',
        region: areaCode === '370000000000' ? '华北' : '华东',
        target_date: reqDate,
        model: reqModel,
        dispatch_generated_at: `${BASE_DATE}T12:15:00+08:00`,
        generated_at: `${BASE_DATE}T12:16:00+08:00`,
        bidding_space: {
          has_wind_solar_split: true,
          summary: {
            avg_gw: 43.2,
            min_gw: 28.4,
            min_hour: 12,
            max_gw: 62.5,
            max_hour: 19,
            midday_min_gw: 28.4,
            midday_min_hour: 12,
            evening_max_gw: 62.5,
            evening_max_hour: 19,
            evening_ramp_gw: 34.1,
            avg_load_gw: 71.2,
            avg_wind_gw: 8.2,
            avg_solar_gw: 7.1,
            avg_re_gw: 15.3,
            avg_net_export_gw: -8.5,
            avg_hydro_nuclear_gw: 4.2,
            hist_7d_avg_gw: 41.0,
            delta_vs_7d_gw: 2.2,
            dominant_driver: '风电偏弱 +1.8 GW',
          },
          hourly,
        },
        drift: {
          revision_count: 2,
          revisions: [
            {
              revision_slot: `${BASE_DATE}T06`,
              label: `${BASE_DATE.slice(5)} 06时`,
              issued_at: `${BASE_DATE}T06:30:00+08:00`,
              lead_hours: 17,
              is_latest: false,
              avg_price_p50: 342.0,
              avg_bidding_space_gw: 42.3,
              avg_re_gw: 16.4,
              avg_load_gw: 70.7,
              price_p50: prevP50,
              bidding_space_gw: prevBid,
              net_load_gw: prevBid,
              re_gw: prevRe,
              load_gw: prevLoad,
            },
            {
              revision_slot: `${BASE_DATE}T12`,
              label: `${BASE_DATE.slice(5)} 12时`,
              issued_at: `${BASE_DATE}T12:15:00+08:00`,
              lead_hours: 11,
              is_latest: true,
              avg_price_p50: 354.5,
              avg_bidding_space_gw: 43.2,
              avg_re_gw: 15.3,
              avg_load_gw: 71.2,
              price_p50: hourly.map((r) => r.price_p50),
              bidding_space_gw: hourly.map((r) => r.bidding_space_gw),
              net_load_gw: hourly.map((r) => r.net_load_gw),
              re_gw: hourly.map((r) => r.re_actual_gw),
              load_gw: hourly.map((r) => r.load_gw),
            },
          ],
          delta_vs_prev: {
            base_slot: `${BASE_DATE}T06`,
            base_label: `${BASE_DATE.slice(5)} 06时`,
            latest_slot: `${BASE_DATE}T12`,
            latest_label: `${BASE_DATE.slice(5)} 12时`,
            metrics: {
              price_p50: { hourly: deltaP, mean_delta: 10.3, max_up_hour: 19, max_up_delta: 32.0, max_down_hour: null, max_down_delta: null, significant_hours: [17, 18, 19, 20], threshold: 28.0 },
              bidding_space_gw: { hourly: deltaBid, mean_delta: 0.9, max_up_hour: 19, max_up_delta: 2.6, max_down_hour: null, max_down_delta: null, significant_hours: [17, 18, 19, 20], threshold: 2.0 },
              re_gw: { hourly: deltaRe, mean_delta: -1.1, max_up_hour: null, max_up_delta: null, max_down_hour: 12, max_down_delta: -1.1, significant_hours: [], threshold: 2.0 },
              load_gw: { hourly: deltaLoad, mean_delta: 0.5, max_up_hour: 19, max_up_delta: 0.5, max_down_hour: null, max_down_delta: null, significant_hours: [], threshold: 2.0 },
            },
          },
          delta_vs_first: null,
        },
        scatter: {
          lookback_days: lookback,
          metric: 'bidding_space_gw',
          metric_label: '竞价空间',
          unit_x: 'GW',
          unit_y: '元/MWh',
          day_ahead_fit: fitObj,
          real_time_fit: fitObj,
          points: scatterPoints,
          target_points: hourly.map((r) => ({
            h: r.hour,
            x: r.bidding_space_gw,
            p50: r.price_p50,
            p10: Number((r.price_p50 - 30).toFixed(1)),
            p90: Number((r.price_p50 + 30).toFixed(1)),
            p: r.hour >= 10 && r.hour <= 15 ? 'valley' : r.hour >= 17 && r.hour <= 21 ? 'peak' : 'other',
          })),
        },
      },
    };
  }
  if (p === '/api/price/dart') {
    return { status: 200, json: PRICE_DART };
  }
  if (p === '/api/price/risk-radar') {
    return {
      status: 200,
      json: {
        generated_at: `${BASE_DATE}T08:00:00+08:00`,
        model: 'ifs',
        target_date: BASE_DATE,
        items: [
          {
            area_code: '320000000000',
            province_code: '320000',
            name: '江苏',
            load_city: '南京',
            valley_risk: 'medium',
            valley_score: 64,
            peak_risk: 'high',
            peak_score: 82,
            midday_cf: 0.56,
            evening_drop_cf: 0.42,
            midday_ghi: 610,
            temp_min: 1,
            temp_max: 9,
            wind_avg: 6.2,
            summary: '午间光伏高发，晚峰净负荷陡升',
          },
        ],
      },
    };
  }
  if (p === '/api/price/compare') {
    return { status: 200, json: { date: BASE_DATE, provinces: PRICE_DAY.provinces } };
  }
  if (p === '/api/power-outlook') {
    return { status: 200, json: POWER_OUTLOOK };
  }
  if (p === '/api/grid/dispatch') {
    return { status: 200, json: GRID_DISPATCH };
  }
  if (p === '/api/power-outlook/stations') {
    return {
      status: 200,
      json: {
        total: 1,
        points: [
          {
            id: 'gansu-qingyang-b1',
            name: '甘肃庆阳风光综合新能源示范项目B1区',
            short_name: '甘肃庆阳风光综合新能源示范...',
            province: '甘肃省',
            type: 'wind',
            lat: 35.73,
            lon: 107.64,
            cap_mw: 4501,
            cur_mw: 2450,
          },
        ],
      },
    };
  }
  if (p === '/api/price/storage-rank') {
    return { status: 200, json: STORAGE_RANK.rank };
  }
  if (p === '/api/price/storage-detail') {
    return { status: 200, json: STORAGE_RANK.detail };
  }
  if (p === '/api/vpp/demo/live-grid-plan' || p === '/api/vpp/live-grid-plan') {
    return {
      status: 200,
      json: {
        generated_at: `${BASE_DATE}T08:00:00+08:00`,
        target_date: addDays(BASE_DATE, 1),
        area_code: '320000000000',
        area_name: '江苏',
        region: '华东',
        model: 'ensemble',
        calibration_mode: 'quantile',
        ensemble_meta: {
          available_models: ['ifs', 'gfs', 'aifs', 'grapes'],
          weights: { ifs: 0.34, gfs: 0.22, aifs: 0.28, grapes: 0.16 },
          weight_source: 'prior',
        },
        price_summary: {
          p50_avg: 286.4,
          p50_min: 112.0,
          p50_min_hour: 12,
          p50_max: 538.0,
          p50_max_hour: 19,
          p50_spread: 426.0,
          max_valley_prob_pct: 62,
          max_peak_prob_pct: 74,
        },
        divergence: {
          level: 'medium',
          divergence_index_pct: 12.5,
          max_nl_spread_gw: 2.3,
          peak_hour: 19,
        },
        grid_signal: {
          curtail_gwh: 0.8,
          curtail_hours: 2,
          re_util_pct: 96.4,
          evening_net_load_ramp_gw: 14.2,
          curtail_risk: 'medium',
          bottleneck_note: '午间光伏高发，晚峰爬坡抬价',
          related_corridors: [
            { corridor_id: 'jin-su', name: '锦苏特高压', peak_loading_pct: 84, congested_hours: 3 },
          ],
        },
        schedule: {
          charge_windows: [{ start: '11:00', end: '14:00', hours: 3, energy_mwh: 1.96 }],
          discharge_windows: [{ start: '18:00', end: '21:00', hours: 3, energy_mwh: 1.67 }],
          charge_mwh: 1.96,
          discharge_mwh: 1.67,
          expected_profit_yuan: 682,
          conservative_profit_yuan: 512,
          upside_profit_yuan: 845,
        },
      },
    };
  }
  if (p === '/api/vpp/demo/overview') {
    return { status: 200, json: VPP_OVERVIEW };
  }
  if (p === '/api/vpp/demo/day') {
    return { status: 200, json: VPP_DAY };
  }
  if (p === '/api/vpp/demo/rolling' || p === '/api/vpp/demo/forecast') {
    return {
      status: 200,
      json: {
        date: BASE_DATE,
        dates: [BASE_DATE],
        is_today: true,
        cutoffs: [6, 12, 18],
        models: {},
        day_ahead: VPP_DAY.actual.day_ahead,
        actual: p.endsWith('/forecast') ? VPP_DAY.actual : VPP_DAY.actual.real_time,
      },
    };
  }
  if (p === '/api/open-api/playground/tile-catalog') {
    return {
      status: 200,
      json: {
        default_model: 'ifs01',
        models: [
          { id: 'ifs01', name: 'ECMWF IFS 9km（东亚高清）', resolution: '0.1° (~9 km)', kind: 'forecast', is_default: true, max_zoom: 8, layers: ['temperature', 'wind', 'wind_100m', 'precipitation', 'humidity', 'pressure', 'cloud', 'radiation'], state: 'ready', run_time: `${BASE_DATE}T00:00:00Z`, run_key: '20261230T0000', frame_count: 16 },
          { id: 'grapes', name: 'CMA GRAPES 13km', resolution: '0.125° (~13 km)', kind: 'forecast', is_default: false, max_zoom: 8, layers: ['temperature', 'wind', 'precipitation', 'humidity', 'pressure', 'cloud'], state: 'ready', run_time: `${BASE_DATE}T00:00:00Z`, run_key: '20261230T0000', frame_count: 16 },
          { id: 'himawari9', name: '葵花-9 号卫星实况', resolution: '10 分钟实况', kind: 'observation', is_default: false, max_zoom: 6, layers: ['sat_truecolor', 'sat_infrared'], state: 'ready', run_time: `${BASE_DATE}T03:00:00Z`, run_key: 'live', frame_count: 12 },
        ],
        layers: [],
      },
    };
  }
  if (p === '/api/open-api/playground/tile-meta') {
    return {
      status: 200,
      json: {
        model: 'ifs01',
        model_name: 'ECMWF IFS 9km（东亚高清）',
        resolution: '0.1° (~9 km)',
        layer: 'temperature',
        layer_label: '2m 气温',
        run_key: '20261230T0000',
        run_time: `${BASE_DATE}T00:00:00Z`,
        default_ts: '20261230T0000Z',
        frame_count: 3,
        times: [
          { ts: '20261230T0000Z', iso: `${BASE_DATE}T00:00:00Z` },
          { ts: '20261230T0300Z', iso: `${BASE_DATE}T03:00:00Z` },
          { ts: '20261230T0600Z', iso: `${BASE_DATE}T06:00:00Z` },
        ],
        bounds: [65, 0, 150, 60],
        min_zoom: 0,
        max_zoom: 8,
        attribution: '晴川观象 · ECMWF Open Data (CC-BY-4.0)',
        tile_url_template: 'https://meteo.weishenai.cn/api/v1/meteo/tiles/ifs01/temperature/20261230T0000/{ts}/{z}/{x}/{y}.webp',
        playground_tile_url_template: '/api/open-api/playground/tiles/ifs01/temperature/20261230T0000/{ts}/{z}/{x}/{y}.webp',
        legend: {
          layer: 'temperature',
          label: '2m 气温',
          group: '常规气象',
          unit: '°C',
          level: '2m',
          kind: 'scalar',
          min: -40,
          max: 40,
          supported_models: ['ifs01', 'grapes', 'ifs025', 'aifs'],
          stops: [
            { value: -40, rgba: [75, 54, 160, 220], hex: '#4b36a0' },
            { value: 0, rgba: [172, 222, 218, 210], hex: '#acdeda' },
            { value: 40, rgba: [191, 49, 54, 225], hex: '#bf3136' },
          ],
        },
      },
    };
  }
  if (p.startsWith('/api/open-api/playground/tiles/')) {
    return { status: 200, binary: ONE_BY_ONE_PNG, contentType: 'image/png' };
  }
  if (p === '/api/price/rules') {
    const sample = (area_code, name, slug, region, stage, stage_code, floor, ceil, neg, stock, sol, wnd, capBase, peakH, polStatus, polLabel, refs) => ({
      area_code,
      name,
      slug,
      region,
      grid_operator: '国家电网',
      spot: {
        stage,
        stage_code,
        pricing_mode: '节点边际电价（发侧节点/用侧统一）',
        da_cutoff: slug === 'ningxia' ? 'D-1 09:15' : 'D-1 上午（按公告）',
        granularity: '96 点（15 分钟）',
        bid_floor: floor,
        bid_ceiling: ceil,
        clear_floor: floor,
        clear_ceiling: ceil,
        allows_negative: neg,
      },
      mech_136: {
        coal_benchmark: stock,
        stock_price: stock,
        stock_ratio_note: '存量按煤电基准价托底衔接',
        inc_solar_ref: sol,
        inc_wind_ref: wnd,
        inc_max_ratio_pct: 80,
        inc_term_years: 10,
        term_note: '风光统一 10 年',
        diff_basis: '月度同类现货市场均价',
        status_note: '2026 批次竞价已公示',
      },
      storage_114: {
        policy_mode: polStatus === 'national_default' ? 'national_114_default' : 'fixed_capacity',
        policy_status: polStatus,
        policy_label: polLabel,
        capacity_base_yuan_kw_yr: capBase,
        peak_hours: peakH,
        effective_factor: 1.0,
        discharge_comp_yuan_mwh: 0,
        charge_sys_fee_yuan_mwh: 60.5,
        td_fee_yuan_mwh: 162.1,
        td_refund_on_discharge: true,
        note: '按当地容量电价与充缴放退输配电价测算参考。',
      },
      two_rules: {
        region_grid: region,
        short_term_target_pct: 85,
        ultra_short_target_pct: 90,
        key_note: '强化功率预测准确率与现货偏差考核。',
      },
      policy_refs: refs,
      policy_docs: refs.map((ref) => ({
        ref,
        title: ref === '鲁发改价格〔2025〕576号' ? '山东省新能源上网电价市场化改革实施方案及配套差价结算/竞价实施细则' : ref,
        issuer: ref === '鲁发改价格〔2025〕576号' ? '山东省发改委 · 山东省能源局' : '',
        category: ref.includes('储能') || ref.includes('容量') ? '114 储能容量' : '136 号文细则',
        status: ref.includes('征求意见') ? '征求意见' : '正式印发',
        status_code: ref.includes('征求意见') ? 'draft' : 'enacted',
        url: ref === '鲁发改价格〔2025〕576号' ? 'http://gb.shandong.gov.cn/art/2026/1/18/art_100623_47048.html' : null,
        source_label: ref === '鲁发改价格〔2025〕576号' ? '山东省人民政府公报' : null,
        excerpt: ref === '鲁发改价格〔2025〕576号' ? '第十二条【存量项目】存量项目机制电价，按照我省燃煤基准电价（每千瓦时0.3949元，含增值税）执行。' : undefined,
      })),
      live: {
        latest_date: BASE_DATE,
        valid_days_30d: 30,
        da_avg_30d: 285.0,
        rt_avg_30d: 292.0,
        avg_spread_30d: 340.0,
        neg_hours_30d: neg ? 12.5 : 0,
        live_solar_mech: sol,
        live_wind_mech: wnd,
        storage_annual_wan_per_mw: 28.5,
      },
      calc_defaults: {
        solar: { capacity_mw: 100, util_hours: 1320, mech_ratio_pct: 70, mech_price: sol, stock_price: stock, market_avg_price: 285, capture_ratio_pct: 88, mid_long_ratio_pct: 60, mid_long_price: 345, assessment_yuan_mwh: 8 },
        wind: { capacity_mw: 100, util_hours: 2200, mech_ratio_pct: 70, mech_price: wnd, stock_price: stock, market_avg_price: 285, capture_ratio_pct: 94, mid_long_ratio_pct: 60, mid_long_price: 350, assessment_yuan_mwh: 10 },
        storage: { power_mw: 100, duration_hours: 2, rte_pct: 85, daily_cycles: 1.5, operating_days: 330, spread_yuan_mwh: 340, capture_efficiency_pct: 78, capacity_base_yuan_kw_yr: capBase, peak_hours: peakH, effective_factor: 1.0, discharge_comp_yuan_mwh: 0, charge_sys_fee_yuan_mwh: 60.5, td_fee_yuan_mwh: 162.1, capex_yuan_wh: 0.95, cap_2h_yuan_kw_yr: capBase * Math.min(1, 2 / peakH), cap_4h_yuan_kw_yr: capBase * Math.min(1, 4 / peakH) },
      },
    });
    return {
      status: 200,
      json: {
        updated_at: '2026-12-31',
        regions: ['华北', '东北', '华东', '华中', '华南', '西南', '西北'],
        summary: {
          total: 29,
          formal_count: 17,
          continuous_count: 12,
          negative_count: 9,
          explicit_storage_cap_count: 16,
          enacted_storage_cap_count: 10,
          draft_storage_cap_count: 6,
        },
        items: [
          sample('370000000000', '山东', 'shandong', '华北', '正式运行', 'formal', -100, 1500, true, 394.9, 261.0, 310.0, 343.0, 6, 'draft', '拟 2027 转可靠容量 343 元', ['鲁发改价格〔2026〕149号', '鲁发改价格〔2025〕576号', '山东2026.11.23可靠容量补偿二次征求意见稿']),
          sample('320000000000', '江苏', 'jiangsu', '华东', '正式运行', 'formal', 0, 1500, false, 391.0, 358.8, 391.0, 165.0, 4, 'national_default', '未出省细则·暂按 114 参考', ['苏发改价格发〔2025〕1208号']),
          sample('460000000000', '海南', 'hainan', '华南', '正式运行', 'formal', -57, 1260, true, 429.8, 399.8, 399.8, 165.0, 4, 'national_default', '拟 2027 纳入可靠容量·暂按 114 参考', ['南方电网总调〔2026〕16号']),
        ],
        national_docs: [
          {
            id: 'ndrc-136',
            short_title: '136 号文 · 新能源电价改革',
            badge: '136 号文',
            title: '关于深化新能源上网电价市场化改革 促进新能源高质量发展的通知',
            doc_no: '发改价格〔2025〕136号',
            issuer: '国家发展改革委 · 国家能源局',
            issued_date: '2025-01-27',
            published_date: '2025-02-09',
            status: '现行有效',
            status_code: 'enacted',
            calc_tab: '136',
            summary: '确立风电、光伏上网电量原则上全面进入电力市场，并在市场外建立“多退少补”的新能源可持续发展价格结算机制。',
            official_links: [
              { label: '国家发改委原文', url: 'https://www.ndrc.gov.cn/xxgk/zcfb/tz/202502/t20250209_1396066.html', kind: 'official' },
              { label: '官方答记者问', url: 'https://www.ndrc.gov.cn/xxgk/jd/jd/202502/t20250209_1396069.html', kind: 'qa' },
            ],
            key_points: [
              {
                tag: '存量托底',
                title: '2025 年 6 月 1 日前投产存量项目：机制电价不高于当地煤电基准价',
                detail: '电量规模妥善衔接现行保障性政策，项目每年可自主下调执行比例（不得高于上一年）。',
                clause_ref: '三、（五）存量项目',
                calc_link: '对应测算器「存量项目」预设（默认以各省煤电基准价托底）',
              },
              {
                tag: '差价结算',
                title: '场外按月开展“多退少补”差价结算，差额纳入系统运行费用',
                detail: '电力现货市场连续运行地区以月度发电侧实时市场同类项目加权平均价格确定结算基准。',
                clause_ref: '三、（四）、（六）',
                calc_link: '公式：机制差价 = 机制电量 × (机制电价 − 同类市场均价)',
              },
            ],
            original_text_mode: 'full',
            original_note: '以下为国家发展改革委网站公布的《发改价格〔2025〕136号》正式通知全文。',
            original_sections: [
              {
                heading: '一、总体思路',
                paragraphs: [
                  '按照价格市场形成、责任公平承担、区分存量增量、政策统筹协调的要求，深化新能源上网电价市场化改革。',
                ],
              },
              {
                heading: '三、建立健全支持新能源高质量发展的制度机制',
                paragraphs: [
                  '（四）建立新能源可持续发展价格结算机制。对纳入机制的电量，市场交易均价低于或高于机制电价的部分，由电网企业按规定开展差价结算，结算费用纳入当地系统运行费用。',
                ],
              },
            ],
          },
          {
            id: 'ndrc-114',
            short_title: '114 号文 · 发电侧容量电价',
            badge: '114 号文',
            title: '关于完善发电侧容量电价机制的通知',
            doc_no: '发改价格〔2026〕114号',
            issuer: '国家发展改革委 · 国家能源局',
            issued_date: '2026-01-27',
            published_date: '2026-01-30',
            status: '现行有效',
            status_code: 'enacted',
            calc_tab: '114',
            summary: '首次在国家层面建立电网侧独立新型储能容量电价机制，按顶峰持续时长折算煤电容量基准。',
            official_links: [
              { label: '国家发改委原文', url: 'https://www.ndrc.gov.cn/xxgk/zcfb/tz/202601/t20260130_1403524.html', kind: 'official' },
            ],
            key_points: [
              {
                tag: '独立储能容量',
                title: '以当地煤电容量电价为基础，按顶峰持续时长比例折算（封顶 100%）',
                detail: '折算比例为满功率连续放电时长除以全年最长净负荷高峰持续时长，最高不超过 1。',
                clause_ref: '二、（三）',
                calc_link: '公式：等效容量电价 = 容量基准 × min(1, 放电时长 / 净负荷高峰时长)',
              },
            ],
            original_text_mode: 'full',
            original_note: '以下为国家发展改革委网站公布的《发改价格〔2026〕114号》正式通知全文。',
            original_sections: [
              {
                heading: '二、分类完善容量电价机制',
                paragraphs: [
                  '（三）建立电网侧独立新型储能容量电价机制。对服务于电力系统安全运行、未参与配储的电网侧独立新型储能电站，各地可给予容量电价。',
                ],
              },
            ],
          },
        ],
      },
    };
  }
  if (p === '/api/distributed-pv/counties') {
    const prov = url.searchParams.get('province') || '山东省';
    const cities = [
      { province: prov, city: '济南市', county_count: 3, pilot_count: 2, measured_count: 2, calibrated_count: 1, named_project_count: 18, named_project_mw: 145, distributed_mw: 4200, household_mw: 2100, commercial_mw: 2100, current_mw: 1420, peak_mw: 2560 },
      { province: prov, city: '青岛市', county_count: 3, pilot_count: 1, measured_count: 2, calibrated_count: 1, named_project_count: 14, named_project_mw: 112, distributed_mw: 3800, household_mw: 1500, commercial_mw: 2300, current_mw: 1290, peak_mw: 2310 },
      { province: prov, city: '潍坊市', county_count: 2, pilot_count: 1, measured_count: 1, calibrated_count: 1, named_project_count: 10, named_project_mw: 86, distributed_mw: 3100, household_mw: 1900, commercial_mw: 1200, current_mw: 1050, peak_mw: 1880 },
    ];
    const counties = [
      ['370102', '济南市', '历下区', 36.67, 117.07, 860, 320, 540, true, 'green', 420],
      ['370112', '济南市', '历城区', 36.68, 117.06, 1680, 920, 760, true, 'yellow', 180],
      ['370113', '济南市', '长清区', 36.55, 116.75, 1660, 860, 800, false, 'green', 340],
      ['370211', '青岛市', '黄岛区', 35.96, 120.19, 1520, 540, 980, true, 'green', 510],
      ['370214', '青岛市', '城阳区', 36.30, 120.39, 1240, 460, 780, false, 'yellow', 150],
      ['370281', '青岛市', '胶州市', 36.26, 120.03, 1040, 500, 540, false, 'green', 290],
      ['370781', '潍坊市', '青州市', 36.68, 118.48, 1620, 980, 640, true, 'red', 0],
      ['370783', '潍坊市', '寿光市', 36.86, 118.79, 1480, 920, 560, false, 'yellow', 110],
    ].map(([adcode, city, county, latitude, longitude, distributed_mw, household_mw, commercial_mw, is_pilot, grid_warning, open_capacity_mw]) => ({
      adcode,
      province: prov,
      city,
      county,
      region: '华北',
      latitude,
      longitude,
      distributed_mw,
      household_mw,
      commercial_mw,
      household_share_pct: Number(((household_mw / distributed_mw) * 100).toFixed(1)),
      is_pilot,
      rooftop_area_km2: 24.5,
      named_project_count: 6,
      named_project_mw: 42,
      exact_coord_project_count: 5,
      exact_coord_mw: 38,
      residual_mw: distributed_mw - 42,
      grid_warning,
      open_capacity_mw,
      data_source: 'provincial_measured',
      current_mw: Math.round(distributed_mw * 0.34),
      peak_mw: Math.round(distributed_mw * 0.61),
    }));
    return {
      status: 200,
      json: {
        period: '2026Q3',
        province: prov,
        summary: {
          county_count: counties.length,
          city_count: cities.length,
          measured_county_count: 5,
          calibrated_county_count: 3,
          warning_county_count: 1,
          downscaled_county_count: 0,
          pilot_county_count: 4,
          named_project_count: 42,
          named_project_mw: 343,
          distributed_mw: 11100,
          distributed_gw: 11.1,
        },
        cities,
        counties,
      },
    };
  }
  if (p === '/api/distributed-pv/projects') {
    const prov = url.searchParams.get('province') || '山东省';
    return {
      status: 200,
      json: {
        province: prov,
        adcode: url.searchParams.get('adcode') || '',
        count: 2,
        total_mw: 34.5,
        items: [
          { id: 'dpv-p1', name: '济南高新区工业园屋顶光伏一期', capacity_mw: 18.5, latitude: 36.6721, longitude: 117.1312, adcode: '370112', province: prov, city: '济南市', county: '历城区', category: 'industrial_rooftop', coord_precision: 'exact', source: 'gem_solar' },
          { id: 'dpv-p2', name: '青岛前湾港物流园分布式光伏', capacity_mw: 16.0, latitude: 36.0124, longitude: 120.2041, adcode: '370211', province: prov, city: '青岛市', county: '黄岛区', category: 'commercial_rooftop', coord_precision: 'exact', source: 'nea_filing' },
        ],
      },
    };
  }
  if (p === '/api/grid/verification') {
    const provList = [
      ['320000000000', '江苏', '华东', 0.86, 0.89, 0.91, 84.2, 1.1, 210, 82, 34.2, 86.0, 81.4, 'healthy'],
      ['370000000000', '山东', '华北', 0.88, 0.90, 0.92, 86.5, 0.9, 265, 88, 31.8, 88.2, 84.1, 'healthy'],
      ['140000000000', '山西', '华北', 0.84, 0.86, 0.89, 81.0, 1.3, 240, 79, 36.5, 84.0, 79.2, 'healthy'],
      ['440000000000', '广东', '南方', 0.82, 0.85, 0.88, 79.4, 1.4, 195, 76, 38.4, 83.1, 77.8, 'healthy'],
      ['620000000000', '甘肃', '西北', 0.85, 0.88, 0.87, 82.6, 1.2, 230, 81, 35.1, 85.4, 80.5, 'healthy'],
      ['150000000000', '蒙西', '华北', 0.81, 0.84, 0.86, 78.2, 1.5, 225, 74, 41.2, 81.9, 76.4, 'watch'],
      ['330000000000', '浙江', '华东', 0.83, 0.86, 0.88, 80.1, 1.2, 185, 78, 35.8, 84.6, 78.9, 'healthy'],
      ['510000000000', '四川', '西南', 0.79, 0.82, 0.84, 75.8, 1.6, 170, 71, 42.6, 80.4, 74.1, 'watch'],
      ['130000000001', '河北南网', '华北', 0.80, 0.83, 0.85, 77.3, 1.4, 198, 75, 39.0, 82.2, 76.0, 'healthy'],
      ['340000000000', '安徽', '华东', 0.81, 0.84, 0.86, 78.9, 1.3, 182, 77, 37.2, 83.5, 77.5, 'healthy'],
      ['410000000000', '河南', '华中', 0.78, 0.81, 0.83, 74.6, 1.6, 176, 70, 43.1, 79.8, 73.2, 'watch'],
      ['420000000000', '湖北', '华中', 0.80, 0.82, 0.85, 76.4, 1.5, 168, 73, 40.4, 81.0, 75.0, 'healthy'],
      ['610000000000', '陕西', '西北', 0.82, 0.85, 0.86, 79.1, 1.3, 190, 76, 38.0, 83.0, 77.1, 'healthy'],
      ['650000000000', '新疆', '西北', 0.77, 0.80, 0.82, 73.5, 1.7, 215, 69, 44.8, 78.9, 72.0, 'watch'],
    ];
    return {
      status: 200,
      json: {
        generated_at: `${BASE_DATE}T08:00:00+08:00`,
        summary: {
          window_days: 30,
          focus_model: 'ensemble',
          evaluated_dates: 28,
          prospective_dates: 24,
          evaluated_samples: 392,
          province_count: provList.length,
          r_net_load_median: 0.825,
          valley_auc_median: 0.852,
          peak_auc_median: 0.871,
          arb_capture_median: 79.6,
          peak_hour_mae: 1.3,
          beats_re_pct: 77.4,
          price_mae_median: 37.6,
          p10_p90_cov_median: 83.2,
          pred_arb_capture_median: 77.8,
          drift_count: 0,
        },
        ensemble_weights: {
          weights: { ifs: 0.34, aifs: 0.28, gfs: 0.22, grapes: 0.16 },
          source: 'rolling_30d_brier',
          evaluated_days: 28,
        },
        model_leaderboard: [
          { model: 'ensemble', dates: 28, samples: 392, prospective_samples: 336, r_net_load_median: 0.825, valley_auc_median: 0.852, peak_auc_median: 0.871, arb_capture_median: 79.6, peak_hour_mae: 1.3, beats_re_pct: 77.4, price_mae_median: 37.6, p10_p90_cov_median: 83.2, pred_arb_capture_median: 77.8 },
          { model: 'ifs', dates: 28, samples: 392, prospective_samples: 336, r_net_load_median: 0.812, valley_auc_median: 0.841, peak_auc_median: 0.862, arb_capture_median: 78.1, peak_hour_mae: 1.4, beats_re_pct: 75.0, price_mae_median: 39.2, p10_p90_cov_median: 81.4, pred_arb_capture_median: 76.2 },
          { model: 'aifs', dates: 28, samples: 392, prospective_samples: 336, r_net_load_median: 0.806, valley_auc_median: 0.836, peak_auc_median: 0.854, arb_capture_median: 77.4, peak_hour_mae: 1.5, beats_re_pct: 73.8, price_mae_median: 40.5, p10_p90_cov_median: 80.6, pred_arb_capture_median: 75.4 },
        ],
        daily_trend: Array.from({ length: 14 }, (_, i) => ({
          date: addDays(BASE_DATE, -14 + i),
          provinces: 14,
          prospective: i >= 2,
          lead_hours: 18,
          r_net_load_median: Number((0.79 + 0.05 * Math.sin(i / 3)).toFixed(3)),
          valley_auc_median: Number((0.83 + 0.03 * Math.cos(i / 4)).toFixed(3)),
          peak_auc_median: Number((0.85 + 0.03 * Math.sin(i / 4)).toFixed(3)),
          arb_capture_median: Number((77 + 4 * Math.sin(i / 3)).toFixed(1)),
          beats_re_pct: 76,
          price_mae_median: Number((39 - 3 * Math.sin(i / 3)).toFixed(1)),
          p10_p90_cov_median: 83.0,
        })),
        provinces: provList.map(([area_code, name, region, r_net_load, valley_auc, peak_auc, arb_capture_pct, peak_hour_mae, oracle_spread, beats_re_pct, price_mae, p10_p90_cov_pct, pred_arb_capture_pct, status]) => ({
          area_code,
          name,
          region,
          days: 28,
          r_net_load,
          r_re: Number((r_net_load - 0.14).toFixed(2)),
          valley_auc,
          peak_auc,
          arb_capture_pct,
          peak_hour_mae,
          oracle_spread,
          beats_re_pct,
          price_mae,
          p10_p90_cov_pct,
          pred_arb_capture_pct,
          status,
        })),
        drift_alerts: [],
        archived_upcoming: [],
      },
    };
  }
  if (p === '/api/feedback/unread') {
    return { status: 200, json: { unread: 0 } };
  }

  // 未显式建模的可选接口返回 404，避免组件拿到空 {} 后访问嵌套字段崩溃
  return { status: 404, json: { detail: `unmocked smoke api: ${p}` } };
}
