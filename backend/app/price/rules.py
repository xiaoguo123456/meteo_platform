"""全国 29 省电力现货交易规则、136 号文机制电价与 114 号文独立储能容量电价底座。

单一事实源，同时服务于：
1. 主站「电力交易 · 规则与测算」（/#rules）及现货电价参考线（/#price）；
2. 独立 SSR 公开页（/spot-rules/、/spot-rules/{slug}/）与 /spot-price/{slug}/ 规则增强；
3. 后端只读接口（/api/price/rules、/api/price/rules/{area_or_slug}），自动叠加 price.sqlite 近 30 日实盘统计。
"""

from __future__ import annotations

import logging
import math
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from . import arbitrage as price_arb
from . import policy_docs as price_policy_docs
from . import store as price_store

log = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

RULES_UPDATED_AT = "2026-12-31"
REGION_ORDER: tuple[str, ...] = ("华北", "东北", "华东", "华中", "华南", "西南", "西北")

# 全国 29 个电力现货交易区（与 price/fetcher.py AREAS 及 seo.py PROVINCE_CATALOG 一一对应）。
# 政策口径截至 2026-12-31，逐省对照 2025–2026 国家及省级正式印发文件、征求意见稿、国网/南网竞价公示及 2026 年 12 月代理购电表整理；
# 单位统一：电价 元/MWh、容量电价 元/kW·年；未出台独立储能省级容量价标的省区明确标记 policy_status="national_default"。
PROVINCE_RULES: tuple[dict[str, Any], ...] = (
    {
        "area_code": "130000000001",
        "name": "河北南网",
        "slug": "hebei-nanwang",
        "region": "华北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1200.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1200.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 364.4,
            "stock_price": 364.4,
            "stock_ratio_note": "集中风电 70% / 集中光伏 40% / 10kV+工商业分布 80% / 其余分布 100%",
            "inc_solar_ref": 319.0,
            "inc_wind_ref": 353.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "光伏 12 年 / 风电 10 年",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次已公示（光 319 / 风 353）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "draft",
            "policy_label": "拟 200 元/6h（2026.12 征求）",
            "capacity_base_yuan_kw_yr": 200.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 63.2,
            "td_fee_yuan_mwh": 140.0,
            "td_refund_on_discharge": True,
            "note": "现行 100 元/kW·年（冀发改能价〔2025〕366号）；2026.12 征求意见拟 2027.01 起提至 200 元/kW·年并按 6h 净负荷高峰时长折算。",
        },
        "two_rules": {
            "region_grid": "华北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026.08.01 转正式运行（全国第 8 个），申报与出清上限 1200 元/MWh，强化中短期功率预测偏差考核。",
        },
        "policy_refs": [
            "河北南网2026.08正式运行批复",
            "冀发改能价〔2026〕994号",
            "冀发改能价〔2025〕1066号",
            "河北南网2026.12储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1320, "wind_hours": 2150, "market_avg": 320.0, "spread": 290.0, "storage_hours": 4.0},
    },
    {
        "area_code": "140000000000",
        "name": "山西",
        "slug": "shanxi",
        "region": "华北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 09:30",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 332.0,
            "stock_price": 332.0,
            "stock_ratio_note": "存量按 332.0 元托底（户用分布全额，集中式自主衔接）",
            "inc_solar_ref": 316.8,
            "inc_wind_ref": 277.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 10,
            "term_note": "风光统一 10 年（上限 80%）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 批次已公示（光 316.8 / 风 277.0）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 113.7,
            "td_fee_yuan_mwh": 122.2,
            "td_refund_on_discharge": True,
            "note": "尚未印发独立储能省级固定容量电价，现行以现货套利与一次调频为主，测算暂按国家 114 号文 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "华北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "全国首个现货正式运行省份（2023.12 转正），严格考核新能源预测上报率与准确率并衔接现货偏差结算。",
        },
        "policy_refs": [
            "山西电力现货市场规则体系",
            "晋发改价格〔2026〕38号",
            "晋发改商品发〔2025〕322号",
        ],
        "defaults": {"solar_hours": 1420, "wind_hours": 2250, "market_avg": 295.0, "spread": 360.0, "storage_hours": 2.0},
    },
    {
        "area_code": "150000000000",
        "name": "蒙西",
        "slug": "mengxi",
        "region": "华北",
        "grid_operator": "内蒙古电力",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧分区）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": -50.0,
            "bid_ceiling": 1500.0,
            "clear_floor": -50.0,
            "clear_ceiling": 1500.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 282.9,
            "stock_price": 282.9,
            "stock_ratio_note": "存量按分类利用小时数核定机制电量（满 20 年/全生命周期）",
            "inc_solar_ref": None,
            "inc_wind_ref": None,
            "inc_max_ratio_pct": 0,
            "inc_term_years": 0,
            "term_note": "增量暂不安排新增机制电量",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "增量全量入市（暂不竞价）",
        },
        "storage_114": {
            "policy_mode": "discharge_energy",
            "policy_status": "enacted",
            "policy_label": "现行 280 元/MWh 放电补偿（拟转 165/4h）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 280.0,
            "charge_sys_fee_yuan_mwh": 31.8,
            "td_fee_yuan_mwh": 102.9,
            "td_refund_on_discharge": True,
            "note": "2026 现行放电量补偿 0.28 元/kWh（2025 及以前 0.35 元，日充 ≤1.5 次）；2026.11 征求拟 2027.01 起新项目转 165 元/kW·年按 4h 折算。",
        },
        "two_rules": {
            "region_grid": "华北",
            "short_term_target_pct": 83.0,
            "ultra_short_target_pct": 88.0,
            "key_note": "2025.02 转正式运行，明确允许负电价（-50 ~ 1500 元/MWh），大风季弃风与预测偏差考核敏感度高。",
        },
        "policy_refs": [
            "内发改价费字〔2025〕660号",
            "内蒙古2026.11独立储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1580, "wind_hours": 2550, "market_avg": 235.0, "spread": 310.0, "storage_hours": 4.0},
    },
    {
        "area_code": "150000000001",
        "name": "蒙东",
        "slug": "mengdong",
        "region": "东北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": -50.0,
            "bid_ceiling": 1500.0,
            "clear_floor": -50.0,
            "clear_ceiling": 1500.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 303.5,
            "stock_price": 303.5,
            "stock_ratio_note": "存量按分类保障小时数衔接（满 20 年/全生命周期）",
            "inc_solar_ref": None,
            "inc_wind_ref": None,
            "inc_max_ratio_pct": 0,
            "inc_term_years": 0,
            "term_note": "增量暂不安排新增机制电量",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "增量全量入市（暂不竞价）",
        },
        "storage_114": {
            "policy_mode": "discharge_energy",
            "policy_status": "enacted",
            "policy_label": "现行 280 元/MWh 放电补偿（拟转 165/5h）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 5.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 280.0,
            "charge_sys_fee_yuan_mwh": 69.2,
            "td_fee_yuan_mwh": 173.2,
            "td_refund_on_discharge": True,
            "note": "执行内蒙古自治区 2026 放电量补偿 0.28 元/kWh；2026.11 征求拟 2027.01 起新项目转 165 元/kW·年按 5h 折算。",
        },
        "two_rules": {
            "region_grid": "东北",
            "short_term_target_pct": 83.0,
            "ultra_short_target_pct": 88.0,
            "key_note": "内发改价费字〔2025〕661号明确蒙东现货申报上下限 -50 ~ 1500 元/MWh，冬季供暖期调峰约束紧。",
        },
        "policy_refs": [
            "内发改价费字〔2025〕661号",
            "内蒙古2026.11独立储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1480, "wind_hours": 2480, "market_avg": 245.0, "spread": 250.0, "storage_hours": 4.0},
    },
    {
        "area_code": "210000000000",
        "name": "辽宁",
        "slug": "liaoning",
        "region": "东北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1100.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1100.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 374.9,
            "stock_price": 374.9,
            "stock_ratio_note": "存量按 374.9 元衔接（剩余寿命/20 年）",
            "inc_solar_ref": 200.0,
            "inc_wind_ref": 300.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 10,
            "term_note": "2027 批次风光统一 10 年（上限 300 元）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 批次已公示（光 200 全国最低 / 风 300 顶格）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "draft",
            "policy_label": "拟 370 元/kW·年（2027 征求）",
            "capacity_base_yuan_kw_yr": 370.0,
            "peak_hours": 6.0,
            "effective_factor": 0.98,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 116.6,
            "td_fee_yuan_mwh": 188.1,
            "td_refund_on_discharge": True,
            "note": "征求意见稿拟 2027 起执行 370 元/kW·年（全国最高档），按净负荷前 3% 时段考核折算（暂按 6h、系数 0.98 估算）。",
        },
        "two_rules": {
            "region_grid": "东北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "辽发改价格〔2025〕734号明确现阶段申报上限 1100 元/MWh；冬季热电联产期调峰与风电预测考核严格。",
        },
        "policy_refs": [
            "辽发改价格〔2025〕734号",
            "辽发改价格〔2026〕521号",
            "辽宁独立储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1350, "wind_hours": 2280, "market_avg": 325.0, "spread": 270.0, "storage_hours": 4.0},
    },
    {
        "area_code": "220000000000",
        "name": "吉林",
        "slug": "jilin",
        "region": "东北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 373.1,
            "stock_price": 373.1,
            "stock_ratio_note": "分布式全额纳入，集中式风电 200h / 光伏 150h 衔接",
            "inc_solar_ref": 334.0,
            "inc_wind_ref": 250.0,
            "inc_max_ratio_pct": 85,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（上限 85%）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2025–2026 竞价已落地（光 334 顶格 / 风 250）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 330 元/8h 折算",
            "capacity_base_yuan_kw_yr": 330.0,
            "peak_hours": 8.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 173.7,
            "td_fee_yuan_mwh": 247.0,
            "td_refund_on_discharge": True,
            "note": "2026.05 起正式执行 330 元/kW·年，按净负荷前 1% 高峰 8 小时折算（12 月 66kV 输配电价 247 元、系统运行费+线损 173.7 元）。",
        },
        "two_rules": {
            "region_grid": "东北",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "采暖期 5 个月供热机组刚性约束强，风电功率预测偏差直接影响出清与考核（限价以当期交易公告为准）。",
        },
        "policy_refs": [
            "吉发改价格联〔2025〕558号",
            "吉林2026.05独立储能容量电价机制",
        ],
        "defaults": {"solar_hours": 1380, "wind_hours": 2320, "market_avg": 295.0, "spread": 280.0, "storage_hours": 4.0},
    },
    {
        "area_code": "230000000000",
        "name": "黑龙江",
        "slug": "heilongjiang",
        "region": "东北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 374.0,
            "stock_price": 374.0,
            "stock_ratio_note": "存量按 374.0 元衔接（不低于 90%）",
            "inc_solar_ref": 228.1,
            "inc_wind_ref": 284.5,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "风光 12 年（2027 首批风电 284.5 / 2025-2026 光 228.1）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 第 1 批风电涨至 284.5（+24.7%）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "已发清单·省价标待出（暂按 114 参考）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 163.3,
            "td_fee_yuan_mwh": 241.0,
            "td_refund_on_discharge": True,
            "note": "2026.02 已发布首批 14 个 150 万千瓦独立储能清单纳入容量电价机制，省级价标尚未印发，暂按 165 元/6h 参考。",
        },
        "two_rules": {
            "region_grid": "东北",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "2025.08 起连续结算（运营规则 2.1 版），冬季供暖叠加风电大发曾现长时 0 元电价，预测偏差考核严。",
        },
        "policy_refs": [
            "黑龙江电力市场运营规则(试行2.1版)",
            "黑发改价格〔2025〕818号",
            "黑龙江2027第1批风电竞价公示",
            "黑龙江2026.02首批独立储能清单",
        ],
        "defaults": {"solar_hours": 1320, "wind_hours": 2300, "market_avg": 290.0, "spread": 260.0, "storage_hours": 4.0},
    },
    {
        "area_code": "310000000000",
        "name": "上海",
        "slug": "shanghai",
        "region": "华东",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1400.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1400.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 415.5,
            "stock_price": 415.5,
            "stock_ratio_note": "存量按煤电基准价 415.5 元托底衔接",
            "inc_solar_ref": 390.0,
            "inc_wind_ref": 390.0,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2027.01.01 起结算）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2026.12.29 公布竞价 390.0（全国最高梯队）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 15.9,
            "td_fee_yuan_mwh": 165.6,
            "td_refund_on_discharge": True,
            "note": "尚未出台独立储能省级容量电价，暂按 114 号文 165 元/4h 参考；2026.12 系统运行费 2.6 元/MWh 为全国最低。",
        },
        "two_rules": {
            "region_grid": "华东",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "沪发改价管〔2026〕5号明确 2026.04 起现货申报与出清限价 0–1400 元/MWh，另设煤耗浮动二级限价。",
        },
        "policy_refs": [
            "沪发改价管〔2026〕5号",
            "沪发改价管〔2026〕54号",
            "沪发改价管〔2025〕45号",
        ],
        "defaults": {"solar_hours": 1080, "wind_hours": 2400, "market_avg": 395.0, "spread": 290.0, "storage_hours": 2.0},
    },
    {
        "area_code": "320000000000",
        "name": "江苏",
        "slug": "jiangsu",
        "region": "华东",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧分区加权）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 391.0,
            "stock_price": 391.0,
            "stock_ratio_note": "存量按 391.0 元托底（比例 90%–100%）",
            "inc_solar_ref": 358.8,
            "inc_wind_ref": None,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 10,
            "term_note": "光伏 10 年 / 海风 15 年单列（陆风不单设机制价）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次光伏 358.8（2026.12.29 公示，131.1 亿度全国第一）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 60.5,
            "td_fee_yuan_mwh": 162.1,
            "td_refund_on_discharge": True,
            "note": "省级 114 独立储能容量电价细则待印发（衔接原迎峰度夏/冬顶峰补贴及爬坡辅助服务），暂按 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "华东",
            "short_term_target_pct": 86.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026 转现货正式运行（运营规则 V2.1 版），叠加苏北过江断面阻塞，新能源预测与储能 SOC 准确率均受考核。",
        },
        "policy_refs": [
            "江苏省电力现货市场运营规则V2.1",
            "苏发改价格发〔2025〕1208号",
            "国网新能源云2026.12.29江苏2027光伏竞价公示",
        ],
        "defaults": {"solar_hours": 1150, "wind_hours": 2350, "market_avg": 365.0, "spread": 310.0, "storage_hours": 2.0},
    },
    {
        "area_code": "330000000000",
        "name": "浙江",
        "slug": "zhejiang",
        "region": "华东",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 10:15",
            "granularity": "48 点（30 分钟）",
            "bid_floor": -200.0,
            "bid_ceiling": 800.0,
            "clear_floor": -200.0,
            "clear_ceiling": 1200.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 415.3,
            "stock_price": 415.3,
            "stock_ratio_note": "存量按 415.3 元托底（比例不低于 90%）",
            "inc_solar_ref": 381.6,
            "inc_wind_ref": 381.6,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2026 第 2 批 133.25 亿度待公示）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 第 1 批出清 381.6（较 2025 批 392.9 微降）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发清单补偿（2026 年 170 元）",
            "capacity_base_yuan_kw_yr": 170.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 51.7,
            "td_fee_yuan_mwh": 150.0,
            "td_refund_on_discharge": True,
            "note": "省级示范/清单（首批 17 项目 116.4 万 kW）2024–2026 按 200/180/170 元/kW·年补偿；2026.10 入现货、2027.01 起报量报价。",
        },
        "two_rules": {
            "region_grid": "华东",
            "short_term_target_pct": 86.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2027 运行方案维持申报 -200 ~ 800、出清 -200 ~ 1200 元/MWh，午间光伏鸭子曲线负电价与晚峰爬坡价差突出。",
        },
        "policy_refs": [
            "2027年浙江电力现货市场运行方案",
            "浙发改能源〔2026〕53号",
            "浙发改能源〔2026〕220号",
        ],
        "defaults": {"solar_hours": 1100, "wind_hours": 2200, "market_avg": 385.0, "spread": 340.0, "storage_hours": 2.0},
    },
    {
        "area_code": "340000000000",
        "name": "安徽",
        "slug": "anhui",
        "region": "华东",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 384.4,
            "stock_price": 384.4,
            "stock_ratio_note": "分布式 100% 纳入，集中式按原保障衔接",
            "inc_solar_ref": 384.0,
            "inc_wind_ref": 383.7,
            "inc_max_ratio_pct": 85,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2027 细则已印发）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2025–2026 竞价出清 383.7 / 384.0（贴近上限）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 165 元/6h（2027.01 执行）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 101.9,
            "td_fee_yuan_mwh": 134.4,
            "td_refund_on_discharge": True,
            "note": "2026.09.30 正式印发并发布项目清单，2027.01.01 起执行 165 元/kW·年按 6h 折算，月内响应未达 98% 分档扣减 10%/50%/100%。",
        },
        "two_rules": {
            "region_grid": "华东",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026.09.09 正式转现货正式运行，受皖电东送外送与省内午间光伏爬坡双重影响。",
        },
        "policy_refs": [
            "安徽2026.09.09现货转正式运行公告",
            "皖发改价格〔2025〕505号",
            "安徽2026.09.30独立储能容量电价通知",
        ],
        "defaults": {"solar_hours": 1160, "wind_hours": 2050, "market_avg": 345.0, "spread": 295.0, "storage_hours": 2.0},
    },
    {
        "area_code": "350000000000",
        "name": "福建",
        "slug": "fujian",
        "region": "华东",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1000.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1000.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 393.2,
            "stock_price": 393.2,
            "stock_ratio_note": "存量 100% 全额纳入机制电量",
            "inc_solar_ref": 388.0,
            "inc_wind_ref": 388.0,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（上限 90%）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次统一出清 388.0（2026.11.16 公示）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 60.8,
            "td_fee_yuan_mwh": 123.3,
            "td_refund_on_discharge": True,
            "note": "尚未出台省级独立储能容量电价文件，测算暂按国家 114 号文 165 元/4h 及 2026.12 输配/运行费口径参考。",
        },
        "two_rules": {
            "region_grid": "华东",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026 转正式运行，2026.12.30 印发《福建电力现货市场交易实施细则（2027修订版）》明确限价 0–1000 元/MWh。",
        },
        "policy_refs": [
            "福建电力现货市场交易实施细则(2027修订版)",
            "国网新能源云2026.11.16福建2027竞价公示",
        ],
        "defaults": {"solar_hours": 1180, "wind_hours": 2850, "market_avg": 345.0, "spread": 240.0, "storage_hours": 2.0},
    },
    {
        "area_code": "360000000000",
        "name": "江西",
        "slug": "jiangxi",
        "region": "华中",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "日前 96 点 / 实时 288 点（5 分钟）",
            "bid_floor": -100.0,
            "bid_ceiling": 1200.0,
            "clear_floor": -100.0,
            "clear_ceiling": 1200.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 414.3,
            "stock_price": 414.3,
            "stock_ratio_note": "集中式 85% / 分布式 95% / 光伏帮扶 100%",
            "inc_solar_ref": 352.0,
            "inc_wind_ref": 377.0,
            "inc_max_ratio_pct": 70,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2026.12.01 起执行）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 批次出清光 352 / 风 377（较上轮抬升）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "draft",
            "policy_label": "拟 165 元/10h（2026.12 征求）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 10.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 100.3,
            "td_fee_yuan_mwh": 131.6,
            "td_refund_on_discharge": True,
            "note": "2026.12.15 征求意见拟执行 165 元/kW·年、按 10 小时折算（与湖北同口径，压空/飞轮等长时技术可上浮 10%）。",
        },
        "two_rules": {
            "region_grid": "华中",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026.12.26 转现货正式运行（全国第 14 个），实时出清缩至 5 分钟，规则 4.0 版明确允许负电价（-100 ~ 1200 元/MWh）。",
        },
        "policy_refs": [
            "华中监能市场规〔2025〕82号",
            "江西2026.12.26现货转正式运行公告",
            "赣发改价管〔2026〕578号",
            "江西2026.12.15储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1120, "wind_hours": 2000, "market_avg": 375.0, "spread": 270.0, "storage_hours": 2.0},
    },
    {
        "area_code": "370000000000",
        "name": "山东",
        "slug": "shandong",
        "region": "华北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": -80.0,
            "bid_ceiling": 1300.0,
            "clear_floor": -100.0,
            "clear_ceiling": 1500.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 394.9,
            "stock_price": 394.9,
            "stock_ratio_note": "存量统一按 394.9 元/MWh 托底（鲁发改价格〔2025〕576号）",
            "inc_solar_ref": 261.0,
            "inc_wind_ref": 310.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 10,
            "term_note": "风光 10 年（光上限 80%/风 70%，深远海 380 元/15 年）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 批次光 261 / 风 310（较 2025 首轮 225/319 企稳）",
        },
        "storage_114": {
            "policy_mode": "market_capacity",
            "policy_status": "draft",
            "policy_label": "拟 2027 转可靠容量 343 元（现 0.0705 元/kWh）",
            "capacity_base_yuan_kw_yr": 343.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 54.4,
            "td_fee_yuan_mwh": 189.1,
            "td_refund_on_discharge": True,
            "note": "现行市场化容量补偿（用户侧 0.0705 元/kWh）；2026.11.23 二次征求拟 2027.01 起转 343 元/kW·年可靠容量补偿（前 3% 净负荷 263h，废止 2 倍长时红利）。",
        },
        "two_rules": {
            "region_grid": "华北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026.08 征求拟将负价下限进一步拓宽至申报 -120 / 出清 -140 元/MWh；细则删除限电免考并实施超偏差分档加倍考核。",
        },
        "policy_refs": [
            "鲁发改价格〔2026〕149号",
            "鲁发改价格〔2025〕576号",
            "山东2026.11.23可靠容量补偿二次征求意见稿",
        ],
        "defaults": {"solar_hours": 1320, "wind_hours": 2200, "market_avg": 290.0, "spread": 430.0, "storage_hours": 2.0},
    },
    {
        "area_code": "410000000000",
        "name": "河南",
        "slug": "henan",
        "region": "华中",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 0.0,
            "bid_ceiling": 1200.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1200.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 377.9,
            "stock_price": 377.9,
            "stock_ratio_note": "380V 及以下分布式 100%，其余存量 80%（工商业分布不纳入增量）",
            "inc_solar_ref": 276.0,
            "inc_wind_ref": 304.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2027 光伏竞价区间 152–339 元）",
            "diff_basis": "月度同类现货/市场均价",
            "status_note": "2025–2026 竞价出清光 276 / 风 304",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "省政策研究制定中·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 82.2,
            "td_fee_yuan_mwh": 114.5,
            "td_refund_on_discharge": True,
            "note": "河南省发改委 2026.08 明确储能容量电价政策仍在研究制定中，尚未出台省级价标，暂按国家 114 号文 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "华中",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2025.09.30 起连续结算，申报与出清上限暂定 1200 元/MWh；分布式光伏装机高，午间净负荷骤降放大预测偏差考核。",
        },
        "policy_refs": [
            "河南电力现货连续结算试运行方案(2025.10)",
            "豫发改价管〔2025〕902号",
            "河南省发改委2026.08.05储能容量电价答复",
        ],
        "defaults": {"solar_hours": 1220, "wind_hours": 2050, "market_avg": 325.0, "spread": 310.0, "storage_hours": 2.0},
    },
    {
        "area_code": "420000000000",
        "name": "湖北",
        "slug": "hubei",
        "region": "华中",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 416.1,
            "stock_price": 416.1,
            "stock_ratio_note": "集中式存量上限 12.5% / 分布式 80% / 扶贫 100%",
            "inc_solar_ref": 360.0,
            "inc_wind_ref": 387.0,
            "inc_max_ratio_pct": 50,
            "inc_term_years": 12,
            "term_note": "风光 12 年（分布式自发自用高可延至 14 年，上限 50%）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 批次已公示（2026.12.16，光 360 / 风 387）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 165 元/10h 折算",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 10.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 95.4,
            "td_fee_yuan_mwh": 150.3,
            "td_refund_on_discharge": True,
            "note": "正式执行 165 元/kW·年，净负荷高峰折算时长 10 小时，循环次数不足将扣回 20% 容量电费。",
        },
        "two_rules": {
            "region_grid": "华中",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "华中枢纽水火风光交织，重点考核功率预测精度及独立储能调峰循环次数达标。",
        },
        "policy_refs": [
            "鄂发改价管〔2025〕222号",
            "鄂发改价管〔2026〕277号",
            "湖北独立储能容量电价机制",
        ],
        "defaults": {"solar_hours": 1120, "wind_hours": 1980, "market_avg": 360.0, "spread": 270.0, "storage_hours": 2.0},
    },
    {
        "area_code": "430000000000",
        "name": "湖南",
        "slug": "hunan",
        "region": "华中",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 0.0,
            "bid_ceiling": 900.0,
            "clear_floor": 0.0,
            "clear_ceiling": 900.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 450.0,
            "stock_price": 450.0,
            "stock_ratio_note": "扶贫 100% / 分布式 80% / 集中式 60%（5 年期）",
            "inc_solar_ref": 230.0,
            "inc_wind_ref": 348.0,
            "inc_max_ratio_pct": 70,
            "inc_term_years": 10,
            "term_note": "风光 10 年（2027 申报上限降至 60%–70%）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 批次已公示（2026.12.04，光 230 触底 / 风 348）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 102.8,
            "td_fee_yuan_mwh": 200.9,
            "td_refund_on_discharge": True,
            "note": "尚未出台独立储能省级固定容量电价细则（现行以调峰/现货价差为主），测算暂按国家 114 号文 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "华中",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "连续结算工作方案明确现货申报与出清上限均为 900 元/MWh、下限 0；冬季覆冰期风电出力突变需重点防范。",
        },
        "policy_refs": [
            "湖南电力现货及调频连续结算试运行工作方案",
            "湘发改价调〔2026〕612号",
            "湘发改价调〔2025〕711号",
        ],
        "defaults": {"solar_hours": 1060, "wind_hours": 2020, "market_avg": 385.0, "spread": 280.0, "storage_hours": 2.0},
    },
    {
        "area_code": "440000000000",
        "name": "广东",
        "slug": "guangdong",
        "region": "华南",
        "grid_operator": "南方电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（南网区域统一出清）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": -50.0,
            "bid_ceiling": 1800.0,
            "clear_floor": -50.0,
            "clear_ceiling": 1800.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 453.0,
            "stock_price": 453.0,
            "stock_ratio_note": "110kV 以下 100%，110kV 及以上集中光伏 50% / 其他 70%",
            "inc_solar_ref": 300.0,
            "inc_wind_ref": None,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "分布式光伏 12 年 / 海风 14 年单列（集中光伏与陆风不参与竞价）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次分布式光伏 300.0（2026.11.03 公示，79.34 亿度）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "现行试点 100 元/kW·年",
            "capacity_base_yuan_kw_yr": 100.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 82.6,
            "td_fee_yuan_mwh": 151.9,
            "td_refund_on_discharge": True,
            "note": "现行试点独立储能容量电价 100 元/kW·年（4h），叠加南方区域调频市场与现货峰谷套利（珠三角 35–110kV 输配 151.9 元）。",
        },
        "two_rules": {
            "region_grid": "南方",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "南方电网总调〔2026〕16号明确广东现货限价 -50 ~ 1800 元/MWh，允许负电价；台风季海风出力预报误差考核严格。",
        },
        "policy_refs": [
            "南方电网总调〔2026〕16号",
            "粤发改价格〔2025〕263号",
            "广东电力交易中心2026.11.03分布式光伏竞价公示",
        ],
        "defaults": {"solar_hours": 1180, "wind_hours": 2450, "market_avg": 370.0, "spread": 290.0, "storage_hours": 2.0},
    },
    {
        "area_code": "450000000000",
        "name": "广西",
        "slug": "guangxi",
        "region": "华南",
        "grid_operator": "南方电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（南网区域统一出清）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 0.0,
            "bid_ceiling": 1125.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1125.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 420.7,
            "stock_price": 420.7,
            "stock_ratio_note": "存量 100% 全额纳入机制电量",
            "inc_solar_ref": 305.0,
            "inc_wind_ref": 359.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次已公示（光 305 / 风 359，桂发改价费〔2026〕749号）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 79.8,
            "td_fee_yuan_mwh": 119.9,
            "td_refund_on_discharge": True,
            "note": "尚未印发省级独立储能固定容量电价，测算暂按国家 114 号文 165 元/4h 与 2026.12 输配/运行费参考。",
        },
        "two_rules": {
            "region_grid": "南方",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "随南方区域电力市场转正式运行（限价 0 ~ 1125 元/MWh），丰水期新能源低谷报价与偏差考核需协同。",
        },
        "policy_refs": [
            "南方电网总调〔2026〕16号",
            "桂发改价费〔2026〕749号",
            "桂发改价费〔2026〕84号",
        ],
        "defaults": {"solar_hours": 1180, "wind_hours": 2180, "market_avg": 340.0, "spread": 250.0, "storage_hours": 2.0},
    },
    {
        "area_code": "460000000000",
        "name": "海南",
        "slug": "hainan",
        "region": "华南",
        "grid_operator": "南方电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（南网区域统一出清）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": -57.0,
            "bid_ceiling": 1260.0,
            "clear_floor": -57.0,
            "clear_ceiling": 1260.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 429.8,
            "stock_price": 429.8,
            "stock_ratio_note": "按投产年份梯度保障（2023–2025 为 90%/85%/80%）",
            "inc_solar_ref": 399.8,
            "inc_wind_ref": 399.8,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "陆风/光伏 12 年（上限 80%）/ 海风 14 年单列（上限 429.8）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "陆风/光伏方案基准 399.8（全国高位）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "拟 2027 纳入可靠容量·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 115.4,
            "td_fee_yuan_mwh": 189.3,
            "td_refund_on_discharge": True,
            "note": "2026.12.11 征求《发电侧可靠容量补偿机制实施细则》，2027 视情况纳入独立储能（取近 3 年前 5% 净负荷高峰），暂按 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "南方",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "随南方区域市场正式运行，限价 -57 ~ 1260 元/MWh 允许负电价；海岛型电网受热带对流与台风影响大。",
        },
        "policy_refs": [
            "南方电网总调〔2026〕16号",
            "海南发改委2025新能源机制实施方案",
            "海南2026.12.11可靠容量补偿征求意见稿",
        ],
        "defaults": {"solar_hours": 1350, "wind_hours": 2400, "market_avg": 385.0, "spread": 270.0, "storage_hours": 2.0},
    },
    {
        "area_code": "500000000000",
        "name": "重庆",
        "slug": "chongqing",
        "region": "西南",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96/288 点（15/5 分钟混合）",
            "bid_floor": 0.0,
            "bid_ceiling": 1500.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1500.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 396.4,
            "stock_price": 396.4,
            "stock_ratio_note": "存量 100% 全额纳入机制电量",
            "inc_solar_ref": 389.9,
            "inc_wind_ref": 389.6,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（上限 90%）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 批次已公示（光 389.9 / 风 389.6，贴近 390 上限）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 80.0,
            "td_fee_yuan_mwh": 138.0,
            "td_refund_on_discharge": True,
            "note": "尚未出台省级独立储能固定容量电价，夏季极端高温空调尖峰显著，测算暂按国家 114 号文 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "西南",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2025.11.01 起连续结算试运行，明确申报与出清限价 0 ~ 1500 元/MWh，受川渝互济与夏季高温尖峰影响显著。",
        },
        "policy_refs": [
            "重庆电力现货连续结算实施方案(2025.10)",
            "渝发改价格〔2026〕1152号",
            "渝发改价格〔2025〕1252号",
        ],
        "defaults": {"solar_hours": 980, "wind_hours": 1950, "market_avg": 370.0, "spread": 295.0, "storage_hours": 2.0},
    },
    {
        "area_code": "510000000000",
        "name": "四川",
        "slug": "sichuan",
        "region": "西南",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（丰枯分季/发侧节点）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": -50.0,
            "bid_ceiling": 800.0,
            "clear_floor": -50.0,
            "clear_ceiling": 800.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 401.2,
            "stock_price": 401.2,
            "stock_ratio_note": "存量按煤电基准价 401.2 元托底衔接",
            "inc_solar_ref": 370.5,
            "inc_wind_ref": 391.3,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 批次已公示（2026.12.21，光 370.5 / 风 391.3）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·按煤电 70%（231 元）参考",
            "capacity_base_yuan_kw_yr": 231.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 63.4,
            "td_fee_yuan_mwh": 145.0,
            "td_refund_on_discharge": True,
            "note": "尚未印发省级独立储能固定容量价标；四川属煤电转型较快省份，2026 煤电容量电价按 70%（约 231 元/kW·年）作 114 参考。",
        },
        "two_rules": {
            "region_grid": "西南",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "2026 电力市场方案明确申报与出清限价均为 -50 ~ 800 元/MWh，丰水期曾现负电价，枯水期顶峰价差明显。",
        },
        "policy_refs": [
            "四川2026年电力市场交易总体方案",
            "川发改价格〔2025〕537号",
            "四川2026.12.21 2027批次竞价公示",
        ],
        "defaults": {"solar_hours": 1480, "wind_hours": 2400, "market_avg": 265.0, "spread": 250.0, "storage_hours": 2.0},
    },
    {
        "area_code": "520000000000",
        "name": "贵州",
        "slug": "guizhou",
        "region": "西南",
        "grid_operator": "南方电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（南网区域统一出清）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": -6.0,
            "bid_ceiling": 1124.0,
            "clear_floor": -6.0,
            "clear_ceiling": 1124.0,
            "allows_negative": True,
        },
        "mech_136": {
            "coal_benchmark": 351.5,
            "stock_price": 351.5,
            "stock_ratio_note": "110kV 以下 100%，110kV 及以上 80%",
            "inc_solar_ref": 345.0,
            "inc_wind_ref": 335.0,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（充足率 125%）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2026 批次顶格出清（光 345 / 风 335，黔发改价格〔2026〕257号）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·暂按 114 参考",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 74.0,
            "td_fee_yuan_mwh": 128.0,
            "td_refund_on_discharge": True,
            "note": "尚未出台省级独立储能固定容量电价，西电东送重要送端，测算暂按国家 114 号文 165 元/4h 参考。",
        },
        "two_rules": {
            "region_grid": "南方",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "随南方区域市场正式运行，限价 -6 ~ 1124 元/MWh 允许负电价；山地风电与冬季凝冻期功率预测考核权重高。",
        },
        "policy_refs": [
            "南方电网总调〔2026〕16号",
            "黔发改价格〔2026〕257号",
            "黔发改价格〔2026〕79号",
        ],
        "defaults": {"solar_hours": 1150, "wind_hours": 2120, "market_avg": 320.0, "spread": 230.0, "storage_hours": 2.0},
    },
    {
        "area_code": "530000000000",
        "name": "云南",
        "slug": "yunnan",
        "region": "西南",
        "grid_operator": "南方电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（南网区域统一出清）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 0.0,
            "bid_ceiling": 1032.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1032.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 335.8,
            "stock_price": 335.8,
            "stock_ratio_note": "集中式光伏按并网时点梯度保障（100%/80%/65%/55%）",
            "inc_solar_ref": 331.0,
            "inc_wind_ref": 335.1,
            "inc_max_ratio_pct": 75,
            "inc_term_years": 12,
            "term_note": "风光 12 年（光伏上限 75% / 风电 65%）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 第 1 批已公示（光 331.0 / 风 335.1，2026.06.16）",
        },
        "storage_114": {
            "policy_mode": "national_114_default",
            "policy_status": "national_default",
            "policy_label": "未出省细则·按煤电 70%（231 元）参考",
            "capacity_base_yuan_kw_yr": 231.0,
            "peak_hours": 4.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 32.4,
            "td_fee_yuan_mwh": 122.0,
            "td_refund_on_discharge": True,
            "note": "尚未出台独立储能省级固定容量电价；云南属煤电转型较快省份，2026 煤电容量电价按 70%（231 元/kW·年）作 114 参考。",
        },
        "two_rules": {
            "region_grid": "南方",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "随南方区域市场正式运行（限价 0 ~ 1032 元/MWh），高比例水电与光伏叠加，丰枯切换期市场均价波动大。",
        },
        "policy_refs": [
            "南方电网总调〔2026〕16号",
            "昆明电力交易中心2026.06.16 2027首批竞价公示",
        ],
        "defaults": {"solar_hours": 1460, "wind_hours": 2480, "market_avg": 255.0, "spread": 225.0, "storage_hours": 2.0},
    },
    {
        "area_code": "610000000000",
        "name": "陕西",
        "slug": "shaanxi",
        "region": "西北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1000.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1000.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 354.5,
            "stock_price": 354.5,
            "stock_ratio_note": "存量按 354.5 元衔接（项目自主确定比例）",
            "inc_solar_ref": 313.0,
            "inc_wind_ref": 329.0,
            "inc_max_ratio_pct": 90,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（2027 竞价出清 61.91 亿度）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 批次已公示（2026.12.10，光 313 / 风 329）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "draft",
            "policy_label": "拟 165 元/6h（已发首批清单）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 129.9,
            "td_fee_yuan_mwh": 124.0,
            "td_refund_on_discharge": True,
            "note": "2026.06 已公示首批 15 个 202 万千瓦独立储能清单，征求意见拟执行 165 元/kW·年按 6h 折算；2026.12 系统运行费 114.9 元居全国前四。",
        },
        "two_rules": {
            "region_grid": "西北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2026 转现货正式运行，限价调整为 0 ~ 1000 元/MWh；陕发改价格〔2026〕1584号明确 2027 起系统运行费纳入工商业分时浮动。",
        },
        "policy_refs": [
            "陕西电力现货正式运行实施方案",
            "国网新能源云2026.12.10陕西2027竞价公示",
            "陕发改价格〔2026〕1584号",
            "陕西2026.06首批独立储能清单",
        ],
        "defaults": {"solar_hours": 1440, "wind_hours": 2250, "market_avg": 295.0, "spread": 290.0, "storage_hours": 4.0},
    },
    {
        "area_code": "620000000000",
        "name": "甘肃",
        "slug": "gansu",
        "region": "西北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "正式运行",
            "stage_code": "formal",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 40.0,
            "bid_ceiling": 500.0,
            "clear_floor": 40.0,
            "clear_ceiling": 1000.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 307.8,
            "stock_price": 307.8,
            "stock_ratio_note": "存量按保障规模 154 亿千瓦时衔接（307.8 元）",
            "inc_solar_ref": 244.7,
            "inc_wind_ref": 244.0,
            "inc_max_ratio_pct": 80,
            "inc_term_years": 12,
            "term_note": "风光 12 年（较 2025 两轮 195.4 显著回升）",
            "diff_basis": "月度同类现货市场均价",
            "status_note": "2027 上半年批次已公示（光 244.7 顶格 / 风 244.0）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 330 元/6h（含供需系数）",
            "capacity_base_yuan_kw_yr": 330.0,
            "peak_hours": 6.0,
            "effective_factor": 0.895,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 68.0,
            "td_fee_yuan_mwh": 118.0,
            "td_refund_on_discharge": True,
            "note": "2026.01.01 正式执行 330 元/kW·年、6h 折算，并乘容量供需系数（约 89.53%）及扣厂用电率，由省内与外送电量共担。",
        },
        "two_rules": {
            "region_grid": "西北",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "2026.01.01 起申报限价收窄至 40–500 元/MWh、出清限价 40–1000 元/MWh，河西风光基地午谷贴近 40 元地板价。",
        },
        "policy_refs": [
            "甘肃2025.12.31电力现货限价调整通知",
            "甘发改价格〔2025〕521号",
            "国网新能源云2026.05.11甘肃2027上半年竞价公示",
            "甘肃2026.01可靠容量补偿机制",
        ],
        "defaults": {"solar_hours": 1560, "wind_hours": 2380, "market_avg": 215.0, "spread": 320.0, "storage_hours": 4.0},
    },
    {
        "area_code": "630000000000",
        "name": "青海",
        "slug": "qinghai",
        "region": "西北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 0.0,
            "bid_ceiling": 1000.0,
            "clear_floor": 0.0,
            "clear_ceiling": 1000.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 324.7,
            "stock_price": 227.7,
            "stock_ratio_note": "存量按 227.7 元衔接（平价 12 年 / 保障 20 年）",
            "inc_solar_ref": 226.8,
            "inc_wind_ref": 240.0,
            "inc_max_ratio_pct": 40,
            "inc_term_years": 12,
            "term_note": "风光统一 12 年（单项目上限 40%）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 批次已公示（2026.11.30，光 226.8 / 风 240.0）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 185 元/8h（有效系数 0.824）",
            "capacity_base_yuan_kw_yr": 185.0,
            "peak_hours": 8.0,
            "effective_factor": 0.824,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 66.0,
            "td_fee_yuan_mwh": 114.0,
            "td_refund_on_discharge": True,
            "note": "2026.07.07 正式印发 185 元/kW·年、按前 3% 时段 8h 折算，乘供需系数 0.92 并扣 10.39% 厂用电率（综合系数 0.824）。",
        },
        "two_rules": {
            "region_grid": "西北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "2025.11 起连续结算，新能源装机占比超 72%，午间光伏消纳与黄河上游水电调峰协同决定日内价差。",
        },
        "policy_refs": [
            "青海2025新能源机制实施方案",
            "青海2026.11.30 2027批次竞价公示",
            "青海2026.07.07可靠容量补偿机制",
        ],
        "defaults": {"solar_hours": 1680, "wind_hours": 2200, "market_avg": 210.0, "spread": 290.0, "storage_hours": 4.0},
    },
    {
        "area_code": "640000000000",
        "name": "宁夏",
        "slug": "ningxia",
        "region": "西北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 09:15",
            "granularity": "96 点（15 分钟结算）",
            "bid_floor": 40.0,
            "bid_ceiling": 800.0,
            "clear_floor": 40.0,
            "clear_ceiling": 800.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 259.5,
            "stock_price": 259.5,
            "stock_ratio_note": "分布式 100% / 集中补贴 10% / 2024.06 前平价 30%、之后 10%",
            "inc_solar_ref": 259.5,
            "inc_wind_ref": 259.5,
            "inc_max_ratio_pct": 70,
            "inc_term_years": 12,
            "term_note": "风光同场竞价 12 年（全员上限成交）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2025–2026 竞价顶格 259.5（102 亿度）",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "draft",
            "policy_label": "拟 165 元/6h（征求意见）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 68.0,
            "td_fee_yuan_mwh": 116.0,
            "td_refund_on_discharge": True,
            "note": "2025.09 征求意见拟执行 165 元/kW·年按 6h 折算；宁发改电力〔2026〕617号明确独立储能放电按节点价、充电按统一结算价。",
        },
        "two_rules": {
            "region_grid": "西北",
            "short_term_target_pct": 85.0,
            "ultra_short_target_pct": 90.0,
            "key_note": "宁发改电力〔2026〕617号（V3.0）明确日前 D-1 09:15 截标、限价 40–800 元/MWh，用户侧均价超 337 元触发等比例修正。",
        },
        "policy_refs": [
            "宁发改电力〔2026〕617号",
            "宁发改价格(管理)〔2025〕679号",
            "宁夏2025.09储能容量电价征求意见稿",
        ],
        "defaults": {"solar_hours": 1580, "wind_hours": 2260, "market_avg": 230.0, "spread": 295.0, "storage_hours": 4.0},
    },
    {
        "area_code": "650000000000",
        "name": "新疆",
        "slug": "xinjiang",
        "region": "西北",
        "grid_operator": "国家电网",
        "spot": {
            "stage": "连续结算试运行",
            "stage_code": "continuous",
            "pricing_mode": "节点边际电价（发侧节点/用侧统一）",
            "da_cutoff": "D-1 上午（按公告）",
            "granularity": "96 点（15 分钟）",
            "bid_floor": 40.0,
            "bid_ceiling": 650.0,
            "clear_floor": 40.0,
            "clear_ceiling": 650.0,
            "allows_negative": False,
        },
        "mech_136": {
            "coal_benchmark": 250.0,
            "stock_price": 262.0,
            "stock_ratio_note": "存量补贴 250 元（30%）/ 平价 262 元（50%）",
            "inc_solar_ref": 259.0,
            "inc_wind_ref": 230.0,
            "inc_max_ratio_pct": 50,
            "inc_term_years": 10,
            "term_note": "风光统一 10 年（单项目上限 50%）",
            "diff_basis": "月度同类市场交易均价",
            "status_note": "2027 上半年批次：光 259（较 2026 的 150 反弹 72.7%）/ 风 230",
        },
        "storage_114": {
            "policy_mode": "fixed_capacity",
            "policy_status": "enacted",
            "policy_label": "已印发 165 元/6h（2026.06 执行）",
            "capacity_base_yuan_kw_yr": 165.0,
            "peak_hours": 6.0,
            "effective_factor": 1.0,
            "discharge_comp_yuan_mwh": 0.0,
            "charge_sys_fee_yuan_mwh": 64.0,
            "td_fee_yuan_mwh": 108.0,
            "td_refund_on_discharge": True,
            "note": "2026.06.01 起由原 0.128 元/kWh 放电量补偿正式切换为 165 元/kW·年容量电价，按 6h 净负荷高峰时长折算。",
        },
        "two_rules": {
            "region_grid": "西北",
            "short_term_target_pct": 84.0,
            "ultra_short_target_pct": 89.0,
            "key_note": "2026.12《新疆 2027 电力中长期实施方案》明确省内现货限价 40–650 元/MWh；受时差影响午谷集中在北京时间 14:00–16:00。",
        },
        "policy_refs": [
            "新疆2027年电力中长期交易实施方案(2026.12.04)",
            "新发改能价〔2025〕350号",
            "新疆电力2026.07.08 2027上半年竞价公示",
            "新疆2026.06独立储能容量电价通知",
        ],
        "defaults": {"solar_hours": 1560, "wind_hours": 2450, "market_avg": 210.0, "spread": 270.0, "storage_hours": 4.0},
    },
)

RULES_BY_CODE: dict[str, dict[str, Any]] = {r["area_code"]: r for r in PROVINCE_RULES}
RULES_BY_SLUG: dict[str, dict[str, Any]] = {r["slug"]: r for r in PROVINCE_RULES}
RULES_BY_NAME: dict[str, dict[str, Any]] = {r["name"]: r for r in PROVINCE_RULES}

_live_lock = threading.Lock()
_live_cache: dict[str, Any] = {"stamp": None, "data": None}


def _r1(v: float | None) -> float | None:
    if v is None or not math.isfinite(float(v)):
        return None
    return round(float(v), 1)


def _r2(v: float | None) -> float | None:
    if v is None or not math.isfinite(float(v)):
        return None
    return round(float(v), 2)


def _query_live_snapshots() -> dict[str, dict[str, Any]]:
    """从 price.sqlite 只读聚合近 30 日现货日前/实时均价、峰谷价差、负价时长及最新机制电价。"""
    stamp = price_store.db_stamp()
    with _live_lock:
        if _live_cache["stamp"] == stamp and _live_cache["data"] is not None:
            return _live_cache["data"]

    result: dict[str, dict[str, Any]] = {}
    try:
        price_store.initialize()
        curves = price_arb.load_all_96_curves()
    except Exception as exc:
        log.debug("rules live curve snapshot skipped: %s", exc)
        curves = {}

    # 1. 近 30 个有曲线交易日的日前均价、峰谷价差、负价小时
    for code, by_date in curves.items():
        if not by_date:
            continue
        sorted_dates = sorted(by_date.keys(), reverse=True)[:30]
        da_avgs: list[float] = []
        rt_avgs: list[float] = []
        spreads: list[float] = []
        neg_hours = 0.0
        for d in sorted_dates:
            entry = by_date[d]
            da_vals = [float(v) for v in (entry.get("day_ahead") or []) if v is not None]
            rt_vals = [float(v) for v in (entry.get("real_time") or []) if v is not None]
            if da_vals:
                da_avgs.append(sum(da_vals) / len(da_vals))
                spreads.append(max(da_vals) - min(da_vals))
                neg_hours += sum(1 for v in da_vals if v < 0) * 0.25
            if rt_vals:
                rt_avgs.append(sum(rt_vals) / len(rt_vals))
        result[code] = {
            "latest_date": sorted_dates[0],
            "valid_days_30d": len(da_avgs),
            "da_avg_30d": _r1(sum(da_avgs) / len(da_avgs)) if da_avgs else None,
            "rt_avg_30d": _r1(sum(rt_avgs) / len(rt_avgs)) if rt_avgs else None,
            "avg_spread_30d": _r1(sum(spreads) / len(spreads)) if spreads else None,
            "neg_hours_30d": _r1(neg_hours),
            "live_solar_mech": None,
            "live_wind_mech": None,
            "storage_annual_wan_per_mw": None,
        }

    # 2. 补充 province_average 最新机制电价与日均价（如蒙西无曲线但可能有均价）
    try:
        with price_store.db() as conn:
            rows = conn.execute(
                """
                SELECT a.area_code, a.info_date, a.average_price,
                       a.solar_mechanism_price, a.wind_mechanism_price
                FROM province_average a
                JOIN (
                    SELECT area_code, MAX(info_date) AS max_d
                    FROM province_average
                    WHERE price_type = 'day_ahead'
                    GROUP BY area_code
                ) m ON a.area_code = m.area_code AND a.info_date = m.max_d
                WHERE a.price_type = 'day_ahead'
                """
            ).fetchall()
            for r in rows:
                code = str(r["area_code"])
                snap = result.setdefault(
                    code,
                    {
                        "latest_date": str(r["info_date"]),
                        "valid_days_30d": 0,
                        "da_avg_30d": None,
                        "rt_avg_30d": None,
                        "avg_spread_30d": None,
                        "neg_hours_30d": 0.0,
                        "live_solar_mech": None,
                        "live_wind_mech": None,
                        "storage_annual_wan_per_mw": None,
                    },
                )
                if snap["da_avg_30d"] is None and r["average_price"] is not None:
                    snap["da_avg_30d"] = _r1(float(r["average_price"]))
                if r["solar_mechanism_price"] is not None:
                    snap["live_solar_mech"] = _r1(float(r["solar_mechanism_price"]))
                if r["wind_mechanism_price"] is not None:
                    snap["live_wind_mech"] = _r1(float(r["wind_mechanism_price"]))
    except Exception as exc:
        log.debug("rules live province_average snapshot skipped: %s", exc)

    # 3. 复用已缓存的 30 日储能套利年化收益（避免触发重型 LP）
    try:
        rank = price_arb.storage_rank(days=30, power_mw=10.0, duration_hours=2.0, rte=0.85, max_cycles=2.0)
        for item in rank.get("items") or []:
            if item.get("status") != "ok":
                continue
            code = str(item.get("area_code") or "")
            if code in result and item.get("annual_profit_per_mw") is not None:
                result[code]["storage_annual_wan_per_mw"] = _r2(float(item["annual_profit_per_mw"]) / 10000.0)
    except Exception as exc:
        log.debug("rules storage_rank enrichment skipped: %s", exc)

    with _live_lock:
        _live_cache["stamp"] = stamp
        _live_cache["data"] = result
    return result


def _enrich_rule(base: dict[str, Any], live_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    code = base["area_code"]
    live = live_map.get(code) or {
        "latest_date": None,
        "valid_days_30d": 0,
        "da_avg_30d": None,
        "rt_avg_30d": None,
        "avg_spread_30d": None,
        "neg_hours_30d": 0.0,
        "live_solar_mech": None,
        "live_wind_mech": None,
        "storage_annual_wan_per_mw": None,
    }
    mech = base["mech_136"]
    st = base["storage_114"]
    defs = base["defaults"]

    market_avg = live["da_avg_30d"] if live["da_avg_30d"] is not None else defs["market_avg"]
    spread = live["avg_spread_30d"] if live["avg_spread_30d"] is not None else defs["spread"]

    has_solar_inc = live["live_solar_mech"] is not None or mech["inc_solar_ref"] is not None
    has_wind_inc = live["live_wind_mech"] is not None or mech["inc_wind_ref"] is not None

    solar_mech_eff = (
        live["live_solar_mech"]
        if live["live_solar_mech"] is not None
        else (mech["inc_solar_ref"] if mech["inc_solar_ref"] is not None else mech["stock_price"])
    )
    wind_mech_eff = (
        live["live_wind_mech"]
        if live["live_wind_mech"] is not None
        else (mech["inc_wind_ref"] if mech["inc_wind_ref"] is not None else mech["stock_price"])
    )
    base_mech_ratio = min(70, mech["inc_max_ratio_pct"]) if mech["inc_max_ratio_pct"] > 0 else 0
    solar_mech_ratio = base_mech_ratio if has_solar_inc else 0
    wind_mech_ratio = base_mech_ratio if has_wind_inc else 0

    # 独立储能 2h / 4h 等效年容量电费参考（元/kW·年）
    def _cap_eff(dur: float) -> float:
        return round(
            st["capacity_base_yuan_kw_yr"] * min(1.0, dur / max(1.0, st["peak_hours"])) * st["effective_factor"],
            1,
        )

    calc_defaults = {
        "solar": {
            "capacity_mw": 100.0,
            "util_hours": defs["solar_hours"],
            "mech_ratio_pct": solar_mech_ratio,
            "mech_price": round(float(solar_mech_eff), 1),
            "stock_price": mech["stock_price"],
            "market_avg_price": round(float(market_avg), 1),
            "capture_ratio_pct": 88.0 if base["spot"]["allows_negative"] else 93.0,
            "mid_long_ratio_pct": 60.0,
            "mid_long_price": round(float(min(mech["coal_benchmark"], max(market_avg, mech["coal_benchmark"] * 0.88))), 1),
            "assessment_yuan_mwh": 8.0,
        },
        "wind": {
            "capacity_mw": 100.0,
            "util_hours": defs["wind_hours"],
            "mech_ratio_pct": wind_mech_ratio,
            "mech_price": round(float(wind_mech_eff), 1),
            "stock_price": mech["stock_price"],
            "market_avg_price": round(float(market_avg), 1),
            "capture_ratio_pct": 94.0 if base["spot"]["allows_negative"] else 97.0,
            "mid_long_ratio_pct": 60.0,
            "mid_long_price": round(float(min(mech["coal_benchmark"], max(market_avg, mech["coal_benchmark"] * 0.9))), 1),
            "assessment_yuan_mwh": 10.0,
        },
        "storage": {
            "power_mw": 100.0,
            "duration_hours": defs["storage_hours"],
            "rte_pct": 85.0,
            "daily_cycles": 1.5,
            "operating_days": 330,
            "spread_yuan_mwh": round(float(spread), 1),
            "capture_efficiency_pct": 78.0,
            "capacity_base_yuan_kw_yr": st["capacity_base_yuan_kw_yr"],
            "peak_hours": st["peak_hours"],
            "effective_factor": st["effective_factor"],
            "discharge_comp_yuan_mwh": st["discharge_comp_yuan_mwh"],
            "charge_sys_fee_yuan_mwh": st["charge_sys_fee_yuan_mwh"],
            "td_fee_yuan_mwh": st["td_fee_yuan_mwh"],
            "capex_yuan_wh": 0.95,
            "cap_2h_yuan_kw_yr": _cap_eff(2.0),
            "cap_4h_yuan_kw_yr": _cap_eff(4.0),
        },
    }

    return {
        "area_code": code,
        "name": base["name"],
        "slug": base["slug"],
        "region": base["region"],
        "grid_operator": base["grid_operator"],
        "spot": dict(base["spot"]),
        "mech_136": dict(mech),
        "storage_114": dict(st),
        "two_rules": dict(base["two_rules"]),
        "policy_refs": list(base.get("policy_refs") or []),
        "policy_docs": price_policy_docs.build_provincial_policy_docs(base),
        "live": dict(live),
        "calc_defaults": calc_defaults,
    }


def list_rules(
    *,
    region: str | None = None,
    stage: str | None = None,
    negative_only: bool = False,
    q: str | None = None,
) -> dict[str, Any]:
    """返回全国 29 省现货交易规则、136/114 号文参数与近 30 日实盘快照。"""
    live_map = _query_live_snapshots()
    all_items = [_enrich_rule(r, live_map) for r in PROVINCE_RULES]

    summary = {
        "total": len(all_items),
        "formal_count": sum(1 for i in all_items if i["spot"]["stage_code"] == "formal"),
        "continuous_count": sum(1 for i in all_items if i["spot"]["stage_code"] == "continuous"),
        "negative_count": sum(1 for i in all_items if i["spot"]["allows_negative"]),
        "explicit_storage_cap_count": sum(
            1 for i in all_items if i["storage_114"]["policy_mode"] != "national_114_default"
        ),
        "enacted_storage_cap_count": sum(
            1 for i in all_items if i["storage_114"].get("policy_status") == "enacted"
        ),
        "draft_storage_cap_count": sum(
            1 for i in all_items if i["storage_114"].get("policy_status") == "draft"
        ),
    }

    filtered = all_items
    if region and region.strip():
        rg = region.strip()
        filtered = [i for i in filtered if i["region"] == rg]
    if stage and stage.strip():
        st = stage.strip().lower()
        filtered = [i for i in filtered if i["spot"]["stage_code"] == st]
    if negative_only:
        filtered = [i for i in filtered if i["spot"]["allows_negative"]]
    if q and q.strip():
        kw = q.strip().lower()
        filtered = [
            i
            for i in filtered
            if kw in i["name"].lower()
            or kw in i["slug"].lower()
            or kw in i["region"].lower()
            or kw in i["grid_operator"].lower()
            or kw in i["storage_114"]["policy_label"].lower()
            or kw in i["mech_136"]["status_note"].lower()
            or any(kw in ref.lower() for ref in (i.get("policy_refs") or []))
        ]

    return {
        "updated_at": RULES_UPDATED_AT,
        "regions": list(REGION_ORDER),
        "summary": summary,
        "items": filtered,
        "national_docs": price_policy_docs.get_national_policy_docs(),
    }


def get_rule(identifier: str) -> dict[str, Any] | None:
    """按 12 位 area_code、URL slug 或中文省名查找单个交易区规则（含近 30 日实盘统计）。"""
    clean = (identifier or "").strip()
    if not clean:
        return None
    base = RULES_BY_CODE.get(clean) or RULES_BY_SLUG.get(clean.lower()) or RULES_BY_NAME.get(clean)
    if not base:
        return None
    live_map = _query_live_snapshots()
    return _enrich_rule(base, live_map)
