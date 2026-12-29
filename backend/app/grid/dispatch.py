"""全国 38 节点 × 72 条输电走廊 × 抽蓄/新型储能联合逐时调度引擎（SciPy HiGHS 稀疏线性规划）。

核心物理闭环（逐节点 n、逐小时 t）：
  本地用电负荷 L[n,t] + 走廊送出 sum(F_out) + 储能充电 P_chg
    = 集中式风光实际并网 P_re_cent + 分布式光伏实际并网 P_dpv + 常规电源 P_conv
      + 走廊受入(扣线损) sum((1-loss)*F_in) + 储能放电 P_dis + 缺电松弛 P_unserved

严守物理边界：
1. 负荷建模：月度季节性 + 节假日/周末效应 + 工业/综合/商业/北方供暖日负荷曲线 + 气温制冷(CDD)/采暖(HDD)弹性；
2. 常规电源刚性底线：核电基荷 + 煤电供热期“以热定电”/非供热期深度调峰下限 × 季节在线开机率 + 水电丰枯季径流必发；
3. 四级电网容量约束：特高压直流（带额定上限、线损与小时阶梯爬坡）+ 同步网省间双向交流断面 + 5 条省内窝电断面 + 县级红区配网承载力；
4. 储能跨时段连续守恒：抽水蓄能 + 新型储能功率/能量上下限、往返效率与跨窗 SOC 连续传递。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

import numpy as np
from scipy import sparse
from scipy.optimize import linprog

from .hydro_nuclear import compute_node_hydro_nuclear_bounds_mw
from .load_model import synthesize_node_loads_mw as _synthesize_refined_loads_mw
from . import bottlenecks, corridor_history, transmission
from .topology import (
    ASYNC_TIE_CORRIDOR_IDS,
    GRID_CORRIDORS,
    GRID_NODE_BY_ID,
    GRID_NODES,
    GRID_REGION_ORDER,
    GridCorridor,
    GridNode,
)


@dataclass
class DispatchParams:
    # 煤电最小技术出力系数（占当前在线开机煤电容量；依据《新一代煤电升级专项行动实施方案（2025—2027年）》发改能源〔2025〕363号）：
    # 纯凝煤电改造后 35% Pe、未改造 45–50% Pe -> 2026 混合机群 ~38% Pe；
    # 采暖供热机组午间 6h（10–15时）蓄热深调最低 ~43% Pe，其余 18h（夜间/晚峰）保供热与蓄热回充维持 ~56% Pe。
    coal_min_cf_non_heating: float = 0.38
    coal_min_cf_heating: float = 0.43
    coal_min_cf_heating_night: float = 0.56
    # 供热机组容量按北方城市用电负荷封顶（区分城市供热煤电与蒙西/新疆等大型坑口纯凝外送煤电）
    coal_chp_max_share: float = 0.72
    coal_chp_load_ratio: float = 0.95
    # 煤电可用率（冬夏大负荷与采暖期 92%，春秋季计划检修 86%）及纯凝煤电最低热备用旋转比例
    coal_avail_peak: float = 0.92
    coal_avail_mild: float = 0.86
    coal_cond_spin_share: float = 0.25
    # 煤电机群小时持续爬坡率（363 号文：中低负荷 1.0–1.2% Pe/min、高负荷 2.2–2.5% Pe/min -> 机群持续 ~22%/h）及开机承诺周期（48–72h 启停约束）
    coal_ramp_rate_per_h: float = 0.22
    coal_uc_block_hours: int = 72
    # 保留兼容字段（历史回放或外部脚本读取）
    coal_online_mild: float = 0.67
    coal_online_peak: float = 0.85
    coal_online_heating: float = 0.76
    # 气电最小必开比例（极灵活）与最大出力系数
    gas_min_cf: float = 0.08
    gas_max_cf: float = 0.90
    # 核电刚性基荷出力系数
    nuclear_must_run_cf: float = 0.90
    # 常规水电出力上下限（按月度来水曲线缩放）
    hydro_wet_max_cf: float = 0.82
    hydro_dry_max_cf: float = 0.44
    # 无逐时资料时的情景假设，不能视作实测可用率。
    corridor_avail_uhvdc: float = 0.76
    corridor_avail_ac: float = 0.68
    corridor_avail_intra: float = 0.70
    schedule_penalty: float = 6.0  # 计划偏差的双向软惩罚，低于缺供和必开代价
    # 特高压直流小时最大爬坡率缩放（反映直流按时段阶梯调功与受端接纳步进约束）
    uhvdc_ramp_scale: float = 0.55
    # 电网可统一调用的储能有效调节比例：抽蓄直调可用率 70%，新型储能 42%（反映新能源配建储能年均 ~177 次/独立储能 ~250 次循环，对齐 NEA 2026 储能统计）
    storage_avail: float = 0.55
    pumped_hydro_avail: float = 0.70
    bess_avail: float = 0.42
    storage_rte: float = 0.82
    # 区域瞬时非同步新能源渗透率安全上限 SNSP（对应西北等高比例电网 75–80% 瞬时极值）及同步交流断面惯量折算权重（异步直流不计入）
    snsp_max_share: float = 0.78
    snsp_ac_sync_weight: float = 0.25
    # 是否启用纯凝煤电多日开机承诺与小时爬坡约束（可设为 False 复现旧版无承诺/爬坡消融对照）
    enable_coal_uc_ramp: bool = True
    # 弃电在风电与集中光伏间按实时可发比例中性拆分（取消人为 1.25 光伏偏置）
    solar_curtail_weight: float = 1.0
    # 以常规电源基准边际成本为集中式弃电惩罚，沿用分布式优先级 1.35 倍。
    # 全部为模型相对权重，避免把优先级分数与线损、过网费混作不同量级。
    dpv_curtail_penalty: float = 5.4
    cent_curtail_penalty: float = 4.0
    # 调峰成本与过网权重沿用相对量纲，未接入分时市场成交报价。
    conv_cost: float = 4.0
    # 情景参数。三段报价围绕原节点成本展开，跨时调节按净变动量计费。
    merit_spread: float = 0.15
    redispatch_cost: float = 0.05
    ac_wheel_cost: float = 0.35
    dc_wheel_cost: float = 0.85
    storage_cycle_cost: float = 0.45
    unserved_penalty: float = 10000.0
    # 高于常规供给边际成本，低于紧急深调与缺供的代价。
    reserve_shortfall_cost: float = 10.0
    # 煤电开机承诺极小破平权重及煤电深调/爬坡/SNSP 应急松弛惩罚（高于弃风光惩罚、远低于缺供惩罚，保证 LP 无条件可行）
    coal_commit_cost: float = 0.02
    coal_uc_slack_cost: float = 25.0
    coal_ramp_slack_cost: float = 20.0
    snsp_slack_cost: float = 30.0


# 24 小时典型日负荷形态（均值归一化为 1.0；体现中国高比例制造业谷电平滑、午间 11-13h 午休浅谷与 17-21h 晚峰主导特征）
_DIURNAL_PROFILES: dict[str, np.ndarray] = {
    "industrial": np.array([
        0.95, 0.94, 0.93, 0.93, 0.94, 0.95, 0.97, 0.99,
        1.02, 1.03, 1.02, 0.99, 0.97, 0.99, 1.01, 1.02,
        1.04, 1.06, 1.07, 1.07, 1.06, 1.03, 1.00, 0.97,
    ], dtype=float),
    "mixed": np.array([
        0.92, 0.90, 0.89, 0.88, 0.89, 0.91, 0.95, 0.98,
        1.01, 1.02, 1.01, 0.97, 0.95, 0.97, 1.00, 1.03,
        1.07, 1.11, 1.13, 1.13, 1.11, 1.07, 1.01, 0.96,
    ], dtype=float),
    "commercial": np.array([
        0.87, 0.85, 0.84, 0.83, 0.84, 0.87, 0.92, 0.97,
        1.02, 1.04, 1.03, 0.99, 0.96, 0.99, 1.02, 1.06,
        1.10, 1.14, 1.16, 1.15, 1.12, 1.07, 1.01, 0.94,
    ], dtype=float),
    "heating_north": np.array([
        0.90, 0.89, 0.88, 0.88, 0.89, 0.92, 0.96, 1.00,
        1.02, 1.02, 1.01, 0.98, 0.96, 0.98, 1.01, 1.04,
        1.09, 1.13, 1.14, 1.12, 1.09, 1.04, 0.99, 0.94,
    ], dtype=float),
}
for _k, _arr in _DIURNAL_PROFILES.items():
    _DIURNAL_PROFILES[_k] = _arr / float(np.mean(_arr))

# 中国全社会用电量月度基线季节因子（不含春节专项扣减：春节低谷由 _holiday_factor 独立刻画，避免 2 月双重压低）
_MONTHLY_LOAD_FACTOR: dict[int, float] = {
    1: 1.02,
    2: 0.98,
    3: 0.95,
    4: 0.92,
    5: 0.94,
    6: 1.02,
    7: 1.13,
    8: 1.13,
    9: 1.00,
    10: 0.93,
    11: 0.98,
    12: 1.04,
}

# 月度水电来水丰枯系数 (0=最枯, 1=最丰)
_MONTHLY_HYDRO_WETNESS: dict[int, float] = {
    1: 0.15,
    2: 0.10,
    3: 0.18,
    4: 0.30,
    5: 0.55,
    6: 0.82,
    7: 0.96,
    8: 1.00,
    9: 0.92,
    10: 0.72,
    11: 0.42,
    12: 0.22,
}

# 2025-2027 主要中国法定春节长假日期集合（工业与商业用电显著回落，最易触发全网弃电）
_SPRING_FESTIVAL_DATES: set[date] = {
    # 2025 春节 (1月28日-2月4日)
    *(date(2025, 1, d) for d in range(27, 32)),
    *(date(2025, 2, d) for d in range(1, 6)),
    # 2026 春节 (2月16日-2月23日)
    *(date(2026, 2, d) for d in range(15, 25)),
    # 2027 春节 (2月5日-2月14日)
    *(date(2027, 2, d) for d in range(5, 15)),
}


def _holiday_factor(dt: datetime, load_profile: str) -> float:
    d = dt.date()
    is_ind = load_profile == "industrial"
    if d in _SPRING_FESTIVAL_DATES:
        return 0.89 if is_ind else 0.80
    # 国庆黄金周 (10.1-10.7) 与 五一 (5.1-5.5)
    if (d.month == 10 and 1 <= d.day <= 7) or (d.month == 5 and 1 <= d.day <= 5):
        return 0.94 if is_ind else 0.88
    # 普通周末
    if d.weekday() >= 5:
        return 0.98 if is_ind else 0.95
    return 1.0


def synthesize_node_loads_mw(
    timestamps: Sequence[str],
    node_temps_c: dict[str, np.ndarray],
    *,
    node_rh_pct: dict[str, np.ndarray] | None = None,
    node_wind10_ms: dict[str, np.ndarray] | None = None,
    nodes: Sequence[GridNode] = GRID_NODES,
    load_scale: float = 1.0,
) -> dict[str, np.ndarray]:
    """合成 38 节点逐小时精细化气象负荷 (MW)：委托 Phase D `load_model`（湿热体感+风寒+经度错峰+三部门产业结构+调休假日）。"""
    return _synthesize_refined_loads_mw(
        timestamps,
        node_temps_c,
        node_rh_pct=node_rh_pct,
        node_wind10_ms=node_wind10_ms,
        nodes=nodes,
        load_scale=load_scale,
    )


# 严寒长供暖期节点（东北黑吉蒙东及新疆，法定供暖期约 10 月中下旬至次年 4 月中旬）
_FAR_NORTH_HEATING_IDS: frozenset[str] = frozenset({"hl", "jl", "md", "xj_base", "xj_load"})


def _node_coal_structure(
    node: GridNode,
    months: np.ndarray,
    days: np.ndarray,
    hours: np.ndarray,
    p: DispatchParams,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """按能源局 363 号文拆分节点煤电的城市供热开机容量、日内供热最小出力、可用总容量与纯凝容量。

    返回 (chp_online_mw, chp_floor_mw, coal_avail_mw, cond_cap_mw, chp_cf)。
    """
    n_t = len(months)
    coal_mw = node.coal_gw * 1000.0
    is_peak_season = np.isin(months, [7, 8, 12, 1])

    if node.is_heating_north and coal_mw > 0.0:
        if node.node_id in _FAR_NORTH_HEATING_IDS:
            hw = np.where(
                np.isin(months, [11, 12, 1, 2, 3]),
                1.0,
                np.where(((months == 4) & (days <= 15)) | ((months == 10) & (days >= 20)), 0.45, 0.0),
            )
        else:
            hw = np.where(
                np.isin(months, [12, 1, 2]) | ((months == 3) & (days <= 15)) | ((months == 11) & (days >= 15)),
                1.0,
                np.where(((months == 3) & (days > 15)) | ((months == 11) & (days < 15)), 0.40, 0.0),
            )
        avg_load_mw = node.annual_load_twh * 1e6 / 8760.0
        chp_cap_mw = min(coal_mw * p.coal_chp_max_share, avg_load_mw * p.coal_chp_load_ratio)
        chp_on = chp_cap_mw * hw
        # 363 号文附表注 4：采暖供热深度调峰 6h（午间光伏高峰 10–15 时）最低 ~43% Pe，其余 18h 维持 ~56% Pe
        is_midday_6h = (hours >= 10) & (hours <= 15)
        chp_cf = np.where(is_midday_6h, p.coal_min_cf_heating, p.coal_min_cf_heating_night)
        chp_fl = chp_on * chp_cf
    else:
        hw = np.zeros(n_t, dtype=float)
        chp_on = np.zeros(n_t, dtype=float)
        chp_cf = np.full(n_t, p.coal_min_cf_non_heating, dtype=float)
        chp_fl = np.zeros(n_t, dtype=float)

    coal_avail = coal_mw * np.where(is_peak_season | (hw > 0.5), p.coal_avail_peak, p.coal_avail_mild)
    cond_cap = np.maximum(0.0, coal_avail - chp_on)
    return chp_on, chp_fl, coal_avail, cond_cap, chp_cf


def compute_conventional_bounds_mw(
    timestamps: Sequence[str],
    loads_mw: dict[str, np.ndarray],
    *,
    nodes: Sequence[GridNode] = GRID_NODES,
    params: DispatchParams | None = None,
    hydrology: dict[str, Any] | None = None,
    node_wind10_ms: dict[str, np.ndarray] | None = None,
    hydro_nuclear_bounds: dict[str, dict[str, np.ndarray]] | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """计算每个节点每小时的常规电源刚性必开下限 P_must_run (MW) 与最大可调常规出力上限 P_conv_max (MW)。
    其中水电由 18 流域 GloFAS 实测径流与 92 座大型梯级调节特性驱动，核电由 20 座核电基地检修日历与沿海防台风降载驱动。
    """
    p = params or DispatchParams()
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for ts in timestamps]
    n_t = len(dts)
    months = np.array([dt.month for dt in dts], dtype=int)
    days = np.array([dt.day for dt in dts], dtype=int)
    hours = np.array([dt.hour for dt in dts], dtype=int)
    is_summer_peak = np.isin(months, [7, 8])

    hn = hydro_nuclear_bounds or compute_node_hydro_nuclear_bounds_mw(
        timestamps,
        hydrology,
        nodes=nodes,
        node_wind10_ms=node_wind10_ms,
        nuclear_must_run_cf=p.nuclear_must_run_cf,
    )

    # 旧版静态开机比例回退（仅当 enable_coal_uc_ramp=False 用于旧版消融对照时启用）
    std_heat_w = np.where(
        np.isin(months, [12, 1, 2]) | ((months == 3) & (days <= 15)) | ((months == 11) & (days >= 15)),
        1.0,
        np.where(((months == 3) & (days > 15)) | ((months == 11) & (days < 15)), 0.40, 0.0),
    )
    far_north_heat_w = np.where(
        np.isin(months, [11, 12, 1, 2, 3]),
        1.0,
        np.where(((months == 4) & (days <= 15)) | ((months == 10) & (days >= 20)), 0.45, 0.0),
    )
    legacy_far_north = {"hl", "jl", "md"}

    must_run_map: dict[str, np.ndarray] = {}
    conv_max_map: dict[str, np.ndarray] = {}

    for node in nodes:
        nid = node.node_id
        coal_mw = node.coal_gw * 1000.0
        gas_mw = node.gas_gw * 1000.0

        # 1) 核电刚性基荷（20 座在运核电基地 + 春秋换料大修 + 沿海强台风预警降载）
        nuc_floor = hn["nuclear_floor_mw"][nid]
        nuc_max = hn["nuclear_max_mw"][nid]

        # 2) 煤电刚性下限与可用上限
        if p.enable_coal_uc_ramp:
            _chp_on, chp_fl, coal_avail, cond_cap, _chp_cf = _node_coal_structure(node, months, days, hours, p)
            coal_floor = chp_fl + cond_cap * p.coal_cond_spin_share * p.coal_min_cf_non_heating
            coal_max = coal_avail
        else:
            if node.is_heating_north:
                hw = far_north_heat_w if nid in legacy_far_north else std_heat_w
                base_online = np.where(is_summer_peak, p.coal_online_peak, p.coal_online_mild)
                online_share = base_online + hw * (p.coal_online_heating - base_online)
                coal_min_cf = p.coal_min_cf_non_heating + hw * (p.coal_min_cf_heating - p.coal_min_cf_non_heating)
            else:
                online_share = np.where(
                    is_summer_peak | np.isin(months, [1, 12]),
                    p.coal_online_peak,
                    p.coal_online_mild,
                )
                coal_min_cf = np.full(n_t, p.coal_min_cf_non_heating, dtype=float)
            coal_floor = coal_mw * online_share * coal_min_cf
            coal_max = coal_mw * np.clip(online_share + 0.12, 0.75, 0.95)

        # 3) 气电（高度灵活，仅极小必开）
        gas_floor = np.full(n_t, gas_mw * p.gas_min_cf, dtype=float)
        gas_max = np.full(n_t, gas_mw * p.gas_max_cf, dtype=float)

        # 4) 水电（18 流域 GloFAS 实测径流 + 92 座大型梯级调节特性 + 省内中小径流残差）
        hyd_floor = hn["hydro_floor_mw"][nid]
        hyd_max = hn["hydro_max_mw"][nid]

        total_floor = nuc_floor + coal_floor + gas_floor + hyd_floor
        total_max = np.maximum(total_floor + 50.0, nuc_max + coal_max + gas_max + hyd_max)

        must_run_map[nid] = total_floor
        conv_max_map[nid] = total_max

    return must_run_map, conv_max_map


def solve_dispatch_window(
    *,
    timestamps: Sequence[str],
    loads_mw: dict[str, np.ndarray],
    wind_avail_mw: dict[str, np.ndarray],
    solar_cent_avail_mw: dict[str, np.ndarray],
    solar_dpv_avail_mw: dict[str, np.ndarray],
    must_run_mw: dict[str, np.ndarray],
    conv_max_mw: dict[str, np.ndarray],
    dpv_red_share: dict[str, float] | None = None,
    node_hydro_wetness: dict[str, np.ndarray] | None = None,
    hydro_nuclear_bounds: dict[str, dict[str, np.ndarray]] | None = None,
    initial_soc_mwh: dict[str, float] | None = None,
    initial_dc_flow_mw: dict[str, float] | None = None,
    analyze_limits: bool = False,
    constraints: dict[str, dict[int, transmission.Constraint]] | None = None,
    history: dict[str, corridor_history.Reference] | None = None,
    nodes: Sequence[GridNode] = GRID_NODES,
    corridors: Sequence[GridCorridor] = GRID_CORRIDORS,
    params: DispatchParams | None = None,
) -> dict[str, Any]:
    """用 SciPy HiGHS 稀疏线性规划联立求解全网 T 小时（推荐 24h–168h）最优调度。

    返回各节点逐时理论/实际/弃风/弃光/用电/常规电源/储能/净外送、各走廊逐时潮流以及末端 SOC 与直流潮流状态（用于滚窗连续拼接）。
    """
    p = params or DispatchParams()
    n_nodes = len(nodes)
    n_t = len(timestamps)
    node_idx = {n.node_id: i for i, n in enumerate(nodes)}
    red_share = dpv_red_share or {}

    # 解析时间戳以构建逐小时水电丰枯折价与晚峰调峰边际成本矩阵 (N, T)
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for ts in timestamps]
    months_t = np.array([dt.month for dt in dts], dtype=int)
    days_t = np.array([dt.day for dt in dts], dtype=int)
    wet_t = np.array([_MONTHLY_HYDRO_WETNESS[dt.month] for dt in dts], dtype=float)
    hr_t = np.array([dt.hour for dt in dts], dtype=int)
    # 晚峰 (17-21h) 启用高成本气电/次临界煤电 (+16%)，深夜 (01-06h) 运行高效率基荷 (-8%)
    tod_mult = np.where((hr_t >= 17) & (hr_t <= 21), 1.16, np.where((hr_t >= 1) & (hr_t <= 6), 0.92, 1.00))
    cost_scale = p.conv_cost / 4.0
    node_conv_cost = np.zeros((n_nodes, n_t), dtype=float)
    for i, node in enumerate(nodes):
        base_c = float(getattr(node, "conv_marginal_cost", 4.0)) * cost_scale
        hydro_frac = node.hydro_gw / max(node.coal_gw + node.gas_gw + node.hydro_gw, 1.0)
        wet_node = (
            node_hydro_wetness[node.node_id]
            if (node_hydro_wetness is not None and node.node_id in node_hydro_wetness)
            else wet_t
        )
        # 丰水期巨型水电送端边际成本随实测流域径流显著下探，枯水期自动回升，自然呈现真实水电丰送枯收规律
        seasonal_c = base_c * (1.0 - 0.52 * hydro_frac * wet_node)
        node_conv_cost[i] = np.maximum(1.2, seasonal_c * tod_mult)

    # 有效通道上限（乘以安全/检修可用系数），同步统计各节点有效同步交流互联容量（剔除异步直流与背靠背直流）
    eff_corridors: list[tuple[int, GridCorridor, float, float]] = []
    constraints = constraints or {}
    plans = []
    energy_bands = []
    ac_sync_mw = np.zeros(n_nodes, dtype=float)
    for ci, cor in enumerate(corridors):
        fwd_cap, rev_cap = transmission.baseline(cor, p)
        eff_corridors.append((ci, cor, fwd_cap, rev_cap))
        if cor.kind != "uhvdc" and cor.corridor_id not in ASYNC_TIE_CORRIDOR_IDS:
            cap_sync = max(fwd_cap, rev_cap)
            ac_sync_mw[node_idx[cor.from_node]] += cap_sync
            ac_sync_mw[node_idx[cor.to_node]] += cap_sync
        records = constraints.get(cor.corridor_id, {})
        ref = (history or {}).get(cor.corridor_id)
        if ref and (ref.end < dts[0].date().isoformat() if ref.end else ref.year < dts[0].year):
            source = nodes[node_idx[cor.from_node]]
            share = source.hydro_gw / max(1., source.hydro_gw + source.coal_gw + source.gas_gw)
            wet = (node_hydro_wetness or {}).get(cor.from_node, wet_t)
            energy_bands.extend((ci, *band) for band in corridor_history.blocks(
                cor, ref, dts, records, loads_mw[cor.to_node], wet, share))
        for t, record in records.items():
            if record.plan is not None:
                plans.append((ci, t, record.plan))

    bidir_edges = [(ci, cor, fwd, rev) for ci, cor, fwd, rev in eff_corridors if rev > 0.0]
    bidir_pos = {ci: bi for bi, (ci, _, _, _) in enumerate(bidir_edges)}
    n_cor = len(eff_corridors)
    n_rev = len(bidir_edges)

    # 储能参数（区分电网直调抽水蓄能与新型储能有效可调率；兼容旧参数 storage_avail 整体缩放）
    st_scale = (p.storage_avail / 0.55) if abs(p.storage_avail - 0.55) > 1e-9 else 1.0
    ph_avail = min(1.0, max(0.0, p.pumped_hydro_avail * st_scale))
    bess_avail = min(1.0, max(0.0, p.bess_avail * st_scale))
    st_p_mw = np.array(
        [(n.pumped_hydro_gw * ph_avail + n.bess_gw * bess_avail) * 1000.0 for n in nodes], dtype=float
    )
    st_e_mwh = np.array(
        [(n.pumped_hydro_gwh * ph_avail + n.bess_gwh * bess_avail) * 1000.0 for n in nodes], dtype=float
    )
    st_nodes = [i for i in range(n_nodes) if st_p_mw[i] > 1.0 and st_e_mwh[i] > 1.0]
    st_pos = {ni: si for si, ni in enumerate(st_nodes)}
    n_st = len(st_nodes)
    eta = math.sqrt(max(0.5, min(0.98, p.storage_rte)))

    # 预抽出矩阵 (N, T)
    L = np.vstack([loads_mw[n.node_id] for n in nodes])
    W_av = np.vstack([wind_avail_mw[n.node_id] for n in nodes])
    SC_av = np.vstack([solar_cent_avail_mw[n.node_id] for n in nodes])
    DPV_av = np.vstack([solar_dpv_avail_mw[n.node_id] for n in nodes])
    RE_av = W_av + SC_av
    MR = np.vstack([must_run_mw[n.node_id] for n in nodes])
    CM = np.vstack([conv_max_mw[n.node_id] for n in nodes])
    CFLEX = np.maximum(0.0, CM - MR)

    # 每个小时的变量布局 (vars_per_step):
    # [0 .. N-1]             p_re_cent   (集中式风+光总实际并网)
    # [N .. 2N-1]            p_dpv       (分布式光伏实际并网)
    # [2N .. 3N-1]           p_conv_base (必开常规电源段 [0, must_run]，高奖励保必开，仅极端低谷允许启停调峰/弃水)
    # [3N .. 4N-1]           p_conv_flex (灵活常规电源段 [0, conv_max - must_run])
    # [4N .. 5N-1]           p_unserved  (极端缺电松弛)
    # [5N .. 5N+E-1]         f_fwd       (走廊正向潮流)
    # [5N+E .. 5N+E+R-1]     f_rev       (双向走廊反向潮流)
    # [5N+E+R .. +S-1]       p_chg       (储能充电)
    # [+S .. +2S-1]          p_dis       (储能放电)
    # [+2S .. +3S-1]         soc         (时段末储能电量 MWh)
    off_re = 0
    off_dpv = n_nodes
    off_cbase = 2 * n_nodes
    off_cflex = 3 * n_nodes
    off_uns = 4 * n_nodes
    off_fwd = 5 * n_nodes
    off_rev = off_fwd + n_cor
    off_chg = off_rev + n_rev
    off_dis = off_chg + n_st
    off_soc = off_dis + n_st
    # 追加常规中段、峰段和相邻小时出力变化量。保留前面所有索引。
    off_mid = off_soc + n_st
    off_peak = off_mid + n_nodes
    off_change = off_peak + n_nodes
    vps = off_change + n_nodes
    normal = [transmission.normal_capacity(edge, p)[0] for edge in corridors]
    # 历史峰值只作为额外调节能力。分时限额或计划已有更直接的依据。
    extra = [(i, t) for i, edge, fwd, _ in eff_corridors if fwd > normal[i]
             for t in range(n_t) if t not in constraints.get(edge.corridor_id, {})]

    # grid_v10 物理增强约束预筛（全部追加在 off_history + len(energy_bands) 之后，严格不改动 bottlenecks.py 索引）：
    # 1) 纯凝煤电窗口内多日开机承诺（coal_uc_block_hours，默认 72h 对应煤电机组 48–72h 启停约束）
    # 2) 常规电源小时持续爬坡软约束（复用 off_change 变量，精确剔除恒不触发行）
    # 3) 区域瞬时非同步新能源渗透率 SNSP 安全上限（剔除异步直流，精确剔除恒不触发行）
    uc_blk_h = max(24, int(p.coal_uc_block_hours))
    blk_of_t = [t // uc_blk_h for t in range(n_t)]
    n_blks = (max(blk_of_t) + 1) if n_t > 0 else 0

    FAST_MAX = np.zeros((n_nodes, n_t), dtype=float)
    CHP_ONLINE = np.zeros((n_nodes, n_t), dtype=float)
    RIGID_FL = np.zeros((n_nodes, n_t), dtype=float)
    COND_CAP = np.zeros((n_nodes, n_t), dtype=float)
    HYD_FLEX = np.zeros((n_nodes, n_t), dtype=float)

    node_thermal_active = [
        (hydro_nuclear_bounds is not None or float(np.max(MR[i])) > 1e-3)
        for i in range(n_nodes)
    ]
    for i, node in enumerate(nodes):
        if not node_thermal_active[i]:
            continue
        nid = node.node_id
        gas_mw = node.gas_gw * 1000.0
        gas_fl = np.full(n_t, gas_mw * p.gas_min_cf, dtype=float)
        gas_mx = np.full(n_t, gas_mw * p.gas_max_cf, dtype=float)
        if hydro_nuclear_bounds is not None and nid in hydro_nuclear_bounds.get("hydro_max_mw", {}):
            nuc_fl = hydro_nuclear_bounds["nuclear_floor_mw"][nid]
            nuc_mx = hydro_nuclear_bounds["nuclear_max_mw"][nid]
            hyd_fl = hydro_nuclear_bounds["hydro_floor_mw"][nid]
            hyd_mx = hydro_nuclear_bounds["hydro_max_mw"][nid]
        else:
            wet_node = (
                node_hydro_wetness[nid]
                if (node_hydro_wetness is not None and nid in node_hydro_wetness)
                else wet_t
            )
            nuc_fl = np.full(n_t, node.nuclear_gw * 1000.0 * p.nuclear_must_run_cf, dtype=float)
            nuc_mx = nuc_fl
            hyd_mx = node.hydro_gw * 1000.0 * (p.hydro_dry_max_cf + (p.hydro_wet_max_cf - p.hydro_dry_max_cf) * wet_node)
            hyd_fl = hyd_mx * node.hydro_ror_share * (0.35 + 0.65 * wet_node)

        chp_on, chp_fl, _coal_avail, _cond_cap, chp_cf = _node_coal_structure(node, months_t, days_t, hr_t, p)
        FAST_MAX[i] = np.minimum(CM[i], nuc_mx + hyd_mx + gas_mx)
        CHP_ONLINE[i] = np.minimum(chp_on, np.maximum(0.0, CM[i] - FAST_MAX[i]))
        eff_chp_fl = np.minimum(chp_fl, CHP_ONLINE[i] * chp_cf)
        RIGID_FL[i] = np.minimum(MR[i], nuc_fl + hyd_fl + gas_fl + eff_chp_fl)
        COND_CAP[i] = np.maximum(0.0, CM[i] - FAST_MAX[i] - CHP_ONLINE[i])
        HYD_FLEX[i] = np.maximum(0.0, hyd_mx - hyd_fl)

    coal_nodes = [
        i for i, n in enumerate(nodes)
        if p.enable_coal_uc_ramp and node_thermal_active[i] and n.coal_gw * 1000.0 > 1.0 and float(np.max(COND_CAP[i])) > 1.0
    ]
    coal_pos = {ni: ci for ci, ni in enumerate(coal_nodes)}
    n_cn = len(coal_nodes)

    ramp_active: list[tuple[int, int, float]] = []
    if p.enable_coal_uc_ramp and p.coal_ramp_rate_per_h > 0.0:
        for i, node in enumerate(nodes):
            if not node_thermal_active[i]:
                continue
            gas_ramp = node.gas_gw * 1000.0 * p.gas_max_cf * 0.85
            for t in range(1, n_t):
                base_r = gas_ramp + float(HYD_FLEX[i, t]) * 0.65 + p.coal_ramp_rate_per_h * float(CHP_ONLINE[i, t])
                max_possible_swing = max(float(CM[i, t] - MR[i, t - 1]), float(CM[i, t - 1] - MR[i, t]))
                if max_possible_swing > base_r + 1e-3:
                    ramp_active.append((i, t, base_r))

    snsp_gamma = float(p.snsp_max_share)
    k_snsp = (snsp_gamma / (1.0 - snsp_gamma)) if 0.0 < snsp_gamma < 0.999 else 0.0
    snsp_static_rhs = np.array(
        [
            k_snsp * (n.pumped_hydro_gw * 1000.0 * 0.35 + p.snsp_ac_sync_weight * float(ac_sync_mw[i]))
            for i, n in enumerate(nodes)
        ],
        dtype=float,
    )
    snsp_active: list[tuple[int, int]] = []
    if k_snsp > 0.0:
        for i in range(n_nodes):
            if not node_thermal_active[i]:
                continue
            for t in range(n_t):
                if CM[i, t] > 1.0 and (RE_av[i, t] + DPV_av[i, t]) > snsp_static_rhs[i] + 1e-3:
                    snsp_active.append((i, t))

    # 逐时变量之后，依次排布期末储备缺额、交易计划偏差、超常态调节段、历史电量偏差，以及 v10 煤电 UC / 爬坡 / SNSP 松弛变量。
    off_reserve = vps * n_t
    off_plan = off_reserve + n_st
    off_extra = off_plan + len(plans)
    off_history = off_extra + len(extra)
    off_uc = off_history + len(energy_bands)
    off_uc_slack = off_uc + n_cn * n_blks
    off_ramp_slack = off_uc_slack + n_cn * n_t
    off_snsp_slack = off_ramp_slack + len(ramp_active)
    n_vars = off_snsp_slack + len(snsp_active)

    c = np.zeros(n_vars, dtype=float)
    lb = np.zeros(n_vars, dtype=float)
    ub = np.full(n_vars, np.inf, dtype=float)

    # 低成本段和峰段等宽，气电调峰空间大的节点峰段更宽，满出力总报价不变。
    gas = np.array([n.gas_gw for n in nodes])[:, None] * 1000 * (p.gas_max_cf - p.gas_min_cf)
    block = np.minimum(CFLEX * .4, np.maximum(CFLEX * .25, gas))

    # 红区分布式光伏配网反向过载硬约束：仅限制红区县的极端配网反送上限，非红区不设额外上限
    dpv_cap = DPV_av.copy()
    for i, node in enumerate(nodes):
        rs = float(red_share.get(node.node_id, 0.0))
        if rs > 0.01:
            red_max = DPV_av[i] * (1.0 - rs) + np.minimum(DPV_av[i] * rs, L[i] * rs * 0.85 + 200.0)
            dpv_cap[i] = np.minimum(DPV_av[i], red_max)

    # 以风光最高弃电惩罚为损耗的机会成本。线路计实际线损，储能在充入时一次计提
    # 一个完整循环的损耗，避免给无效循环、长距离绕送或期末不放电额外奖励。
    loss_cost = max(p.cent_curtail_penalty, p.dpv_curtail_penalty)
    # 设置目标系数与变量上下界
    # 优先级（成本越低越优先保留）：必开常规电源 > 分布式光伏 > 集中式风光 > 灵活常规
    for t in range(n_t):
        base = t * vps
        c[base + off_re : base + off_re + n_nodes] = -p.cent_curtail_penalty
        ub[base + off_re : base + off_re + n_nodes] = RE_av[:, t]

        c[base + off_dpv : base + off_dpv + n_nodes] = -p.dpv_curtail_penalty
        ub[base + off_dpv : base + off_dpv + n_nodes] = dpv_cap[:, t]

        c[base + off_cbase : base + off_cbase + n_nodes] = -600.0
        ub[base + off_cbase : base + off_cbase + n_nodes] = MR[:, t]

        for off, multiplier, width in (
            (off_cflex, 1 - p.merit_spread, block[:, t]),
            (off_mid, 1., CFLEX[:, t] - 2 * block[:, t]),
            (off_peak, 1 + p.merit_spread, block[:, t]),
        ):
            c[base + off:base + off + n_nodes] = node_conv_cost[:, t] * multiplier
            ub[base + off:base + off + n_nodes] = width
        c[base + off_change:base + off_change + n_nodes] = p.redispatch_cost

        c[base + off_uns : base + off_uns + n_nodes] = p.unserved_penalty

        for ci, cor, fwd_cap, _rev_cap in eff_corridors:
            idx = base + off_fwd + ci
            wheel = p.dc_wheel_cost if cor.kind == "uhvdc" else p.ac_wheel_cost
            c[idx] = wheel + loss_cost * cor.loss_rate
            record = constraints.get(cor.corridor_id, {}).get(t)
            limit, _ = transmission.at((fwd_cap, _rev_cap), record)
            # 明确的停运或低送电计划优先于缺省基荷。
            floor = min(limit, normal[ci]) * cor.min_flow_ratio
            if record and record.plan is not None:
                floor = min(floor, max(0.0, record.plan))
            lb[idx] = floor
            ub[idx] = limit
        for bi, (_ci, cor, _fwd_cap, rev_cap) in enumerate(bidir_edges):
            idx = base + off_rev + bi
            c[idx] = p.ac_wheel_cost + loss_cost * cor.loss_rate
            _, ub[idx] = transmission.at((_fwd_cap, rev_cap), constraints.get(cor.corridor_id, {}).get(t))

        for si, ni in enumerate(st_nodes):
            c[base + off_chg + si] = p.storage_cycle_cost + loss_cost * (1.0 - eta * eta)
            ub[base + off_chg + si] = st_p_mw[ni]
            c[base + off_dis + si] = p.storage_cycle_cost
            ub[base + off_dis + si] = st_p_mw[ni]
            lb[base + off_soc + si] = 0.08 * st_e_mwh[ni]
            ub[base + off_soc + si] = 0.95 * st_e_mwh[ni]

    # 等式约束：
    # 1) 节点逐时功率平衡: N * T 行
    # 2) 储能 SOC 逐时守恒: S * T 行
    eq_rows: list[int] = []
    eq_cols: list[int] = []
    eq_vals: list[float] = []
    b_eq = np.zeros((n_nodes + n_st) * n_t, dtype=float)

    out_fwd: list[list[int]] = [[] for _ in range(n_nodes)]
    in_fwd: list[list[tuple[int, float]]] = [[] for _ in range(n_nodes)]
    out_rev: list[list[int]] = [[] for _ in range(n_nodes)]
    in_rev: list[list[tuple[int, float]]] = [[] for _ in range(n_nodes)]
    for ci, cor, _fwd, rev in eff_corridors:
        u = node_idx[cor.from_node]
        v = node_idx[cor.to_node]
        out_fwd[u].append(ci)
        in_fwd[v].append((ci, 1.0 - cor.loss_rate))
        if rev > 0.0:
            bi = bidir_pos[ci]
            out_rev[v].append(bi)
            in_rev[u].append((bi, 1.0 - cor.loss_rate))

    init_soc_arr = np.array(
        [
            float((initial_soc_mwh or {}).get(nodes[ni].node_id, 0.35 * st_e_mwh[ni]))
            for ni in st_nodes
        ],
        dtype=float,
    )
    init_soc_arr = np.clip(init_soc_arr, 0.08 * st_e_mwh[st_nodes], 0.95 * st_e_mwh[st_nodes]) if n_st else init_soc_arr

    row_cursor = 0
    for t in range(n_t):
        base = t * vps
        for i in range(n_nodes):
            r = row_cursor
            row_cursor += 1
            b_eq[r] = L[i, t]
            eq_rows.extend((r, r, r, r, r))
            eq_cols.extend((
                base + off_re + i,
                base + off_dpv + i,
                base + off_cbase + i,
                base + off_cflex + i,
                base + off_uns + i,
            ))
            eq_vals.extend((1.0, 1.0, 1.0, 1.0, 1.0))
            for off in (off_mid, off_peak):
                eq_rows.append(r)
                eq_cols.append(base + off + i)
                eq_vals.append(1.)
            if i in st_pos:
                si = st_pos[i]
                eq_rows.extend((r, r))
                eq_cols.extend((base + off_chg + si, base + off_dis + si))
                eq_vals.extend((-1.0, 1.0))
            for ci in out_fwd[i]:
                eq_rows.append(r)
                eq_cols.append(base + off_fwd + ci)
                eq_vals.append(-1.0)
            for ci, keep in in_fwd[i]:
                eq_rows.append(r)
                eq_cols.append(base + off_fwd + ci)
                eq_vals.append(keep)
            for bi in out_rev[i]:
                eq_rows.append(r)
                eq_cols.append(base + off_rev + bi)
                eq_vals.append(-1.0)
            for bi, keep in in_rev[i]:
                eq_rows.append(r)
                eq_cols.append(base + off_rev + bi)
                eq_vals.append(keep)

    inv_eta = 1.0 / eta
    for t in range(n_t):
        base = t * vps
        prev_base = (t - 1) * vps
        for si in range(n_st):
            r = row_cursor
            row_cursor += 1
            eq_rows.extend((r, r, r))
            eq_cols.extend((base + off_soc + si, base + off_chg + si, base + off_dis + si))
            eq_vals.extend((1.0, -eta, inv_eta))
            if t == 0:
                b_eq[r] = init_soc_arr[si]
            else:
                eq_rows.append(r)
                eq_cols.append(prev_base + off_soc + si)
                eq_vals.append(-1.0)
                b_eq[r] = 0.0

    a_eq = sparse.csc_matrix((eq_vals, (eq_rows, eq_cols)), shape=(row_cursor, n_vars))

    # 不等式约束：特高压直流小时阶梯爬坡 |f[t] - f[t-1]| <= ramp_mw
    ub_rows: list[int] = []
    ub_cols: list[int] = []
    ub_vals: list[float] = []
    b_ub_list: list[float] = []
    ub_cursor = 0
    # 期末优先保留期初基准电量。滚动时不锁死上窗结余，缺供时允许动用储备。
    # SOC(T) + shortfall >= min(SOC(0), 35% 可用容量)，代价远低于缺供惩罚。
    reserve = np.minimum(init_soc_arr, 0.35 * st_e_mwh[st_nodes])
    for si in range(n_st):
        c[off_reserve + si] = p.reserve_shortfall_cost
        ub[off_reserve + si] = reserve[si]
        ub_rows.extend((ub_cursor, ub_cursor))
        ub_cols.extend(((n_t - 1) * vps + off_soc + si, off_reserve + si))
        ub_vals.extend((-1.0, -1.0))
        b_ub_list.append(-reserve[si])
        ub_cursor += 1
    # d >= |正送 - 反送 - 计划|，使网络安全限额优先于交易计划。
    for j, (ci, t, target) in enumerate(plans):
        c[off_plan + j] = p.schedule_penalty
        for sign in (1, -1):
            ub_rows.extend((ub_cursor, ub_cursor))
            ub_cols.extend((t * vps + off_fwd + ci, off_plan + j))
            ub_vals.extend((sign, -1.0))
            if ci in bidir_pos:
                ub_rows.append(ub_cursor)
                ub_cols.append(t * vps + off_rev + bidir_pos[ci])
                ub_vals.append(-sign)
            b_ub_list.append(sign * target)
            ub_cursor += 1
    # 超过常态容量的调节段按额外一档输送权重计价，不改变物理线损。
    for j, (ci, t) in enumerate(extra):
        c[off_extra + j] = c[t * vps + off_fwd + ci]
        ub_rows.extend((ub_cursor, ub_cursor))
        ub_cols.extend((t * vps + off_fwd + ci, off_extra + j))
        ub_vals.extend((1., -1.))
        b_ub_list.append(normal[ci])
        ub_cursor += 1

    # 历史偏差按时段累计，允许段内自由调节。双向合计只设置上界，绝不强制周转。
    for j, (ci, indices, low, high, weight) in enumerate(energy_bands):
        slack = off_history + j
        c[slack] = weight
        for sign, bound in ((-1, low), (1, high)):
            if bound is None:
                continue
            cols = [t * vps + off_fwd + ci for t in indices]
            if ci in bidir_pos:
                cols.extend(t * vps + off_rev + bidir_pos[ci] for t in indices)
            ub_rows.extend([ub_cursor] * (len(cols) + 1))
            ub_cols.extend([*cols, slack])
            ub_vals.extend([sign] * len(indices))
            if ci in bidir_pos:
                # 分向逐时实绩按净潮流，年报只有双向总量时按周转量。
                ub_vals.extend([sign if low is None else -sign] * len(indices))
            ub_vals.append(-1.)
            b_ub_list.append(sign * bound)
            ub_cursor += 1

    # 同一节点常规总出力变动的绝对值。软约束避免用硬爬坡制造缺供。
    if p.redispatch_cost > 0 or ramp_active:
        for t in range(1, n_t):
            for i in range(n_nodes):
                for sign in (1, -1):
                    for off in (off_cbase, off_cflex, off_mid, off_peak):
                        col = t * vps + off + i
                        ub_rows.extend((ub_cursor, ub_cursor))
                        ub_cols.extend((col, col - vps))
                        ub_vals.extend((sign, -sign))
                    ub_rows.append(ub_cursor)
                    ub_cols.append(t * vps + off_change + i)
                    ub_vals.append(-1.)
                    b_ub_list.append(0.)
                    ub_cursor += 1
    dc_edges = [
        (ci, cor, fwd_cap, (normal[ci] or cor.cap_mw) * min(1.0, cor.ramp_ratio_per_h * p.uhvdc_ramp_scale))
        for ci, cor, fwd_cap, _ in eff_corridors
        if cor.kind == "uhvdc" and cor.ramp_ratio_per_h * p.uhvdc_ramp_scale < 0.99
    ]
    for ci, cor, _fwd_cap, ramp_mw in dc_edges:
        # 检修前后允许降至零。只有限额强制骤降时放宽下坡，复运仍按正常速率爬升。
        indices = np.arange(n_t) * vps + off_fwd + ci
        for prev, cur in zip(indices, indices[1:]):
            lb[cur] = min(lb[cur], lb[prev] + ramp_mw)
        for t in range(n_t):
            col_cur = t * vps + off_fwd + ci
            if t == 0:
                if initial_dc_flow_mw and cor.corridor_id in initial_dc_flow_mw:
                    prev_f = max(0.0, min(cor.cap_mw, float(initial_dc_flow_mw[cor.corridor_id])))
                    lb[col_cur] = min(lb[col_cur], prev_f + ramp_mw)
                    ub_rows.append(ub_cursor)
                    ub_cols.append(col_cur)
                    ub_vals.append(1.0)
                    b_ub_list.append(prev_f + ramp_mw)
                    ub_cursor += 1
                    ub_rows.append(ub_cursor)
                    ub_cols.append(col_cur)
                    ub_vals.append(-1.0)
                    b_ub_list.append(-min(prev_f - ramp_mw, ub[col_cur]))
                    ub_cursor += 1
            else:
                col_prev = (t - 1) * vps + off_fwd + ci
                ub_rows.extend((ub_cursor, ub_cursor))
                ub_cols.extend((col_cur, col_prev))
                ub_vals.extend((1.0, -1.0))
                b_ub_list.append(ramp_mw)
                ub_cursor += 1
                ub_rows.extend((ub_cursor, ub_cursor))
                ub_cols.extend((col_cur, col_prev))
                ub_vals.extend((-1.0, 1.0))
                b_ub_list.append(max(ramp_mw, ub[col_prev] - ub[col_cur]))
                ub_cursor += 1

    # 纯凝煤电窗口内多日开机承诺（363 号文：晚峰拉升所开启的纯凝煤电无法在午间 2–3 小时冷停再热启，午间必须保留最小技术出力）
    for ci_n, i in enumerate(coal_nodes):
        for b in range(n_blks):
            u_col = off_uc + ci_n * n_blks + b
            bts = [t for t in range(n_t) if blk_of_t[t] == b]
            c[u_col] = p.coal_commit_cost
            lb[u_col] = float(np.mean(COND_CAP[i, bts])) * p.coal_cond_spin_share
            ub[u_col] = float(np.max(COND_CAP[i, bts]))
        for t in range(n_t):
            b = blk_of_t[t]
            u_col = off_uc + ci_n * n_blks + b
            s_col = off_uc_slack + ci_n * n_t + t
            c[s_col] = p.coal_uc_slack_cost
            base = t * vps
            # P_conv[i,t] <= FAST_MAX[i,t] + CHP_ONLINE[i,t] + U_cond[i,b]
            for off in (off_cbase, off_cflex, off_mid, off_peak):
                ub_rows.append(ub_cursor)
                ub_cols.append(base + off + i)
                ub_vals.append(1.0)
            ub_rows.append(ub_cursor)
            ub_cols.append(u_col)
            ub_vals.append(-1.0)
            b_ub_list.append(float(FAST_MAX[i, t] + CHP_ONLINE[i, t]))
            ub_cursor += 1
            # P_conv[i,t] + s_uc[i,t] >= RIGID_FL[i,t] + coal_min_cf_non_heating * U_cond[i,b]
            ub_rows.append(ub_cursor)
            ub_cols.append(u_col)
            ub_vals.append(p.coal_min_cf_non_heating)
            for off in (off_cbase, off_cflex, off_mid, off_peak):
                ub_rows.append(ub_cursor)
                ub_cols.append(base + off + i)
                ub_vals.append(-1.0)
            ub_rows.append(ub_cursor)
            ub_cols.append(s_col)
            ub_vals.append(-1.0)
            b_ub_list.append(-float(RIGID_FL[i, t]))
            ub_cursor += 1

    # 常规电源小时持续爬坡软约束（复用 off_change[i,t] >= |P_conv[i,t] - P_conv[i,t-1]|）
    for j, (i, t, base_r) in enumerate(ramp_active):
        rs_col = off_ramp_slack + j
        c[rs_col] = p.coal_ramp_slack_cost
        ub_rows.extend((ub_cursor, ub_cursor))
        ub_cols.extend((t * vps + off_change + i, rs_col))
        ub_vals.extend((1.0, -1.0))
        ci_n = coal_pos.get(i)
        if ci_n is not None:
            ub_rows.append(ub_cursor)
            ub_cols.append(off_uc + ci_n * n_blks + blk_of_t[t])
            ub_vals.append(-p.coal_ramp_rate_per_h)
        b_ub_list.append(base_r)
        ub_cursor += 1

    # 区域瞬时非同步新能源渗透率 SNSP 安全上限：P_re + P_dpv <= k_snsp * (P_conv + 0.35*PH + ac_beta*AC_sync) + s_snsp
    for j, (i, t) in enumerate(snsp_active):
        base = t * vps
        ss_col = off_snsp_slack + j
        c[ss_col] = p.snsp_slack_cost
        ub_rows.extend((ub_cursor, ub_cursor))
        ub_cols.extend((base + off_re + i, base + off_dpv + i))
        ub_vals.extend((1.0, 1.0))
        for off in (off_cbase, off_cflex, off_mid, off_peak):
            ub_rows.append(ub_cursor)
            ub_cols.append(base + off + i)
            ub_vals.append(-k_snsp)
        ub_rows.append(ub_cursor)
        ub_cols.append(ss_col)
        ub_vals.append(-1.0)
        b_ub_list.append(float(snsp_static_rhs[i]))
        ub_cursor += 1

    a_ub = sparse.csc_matrix((ub_vals, (ub_rows, ub_cols)), shape=(ub_cursor, n_vars)) if ub_cursor > 0 else None
    b_ub = np.asarray(b_ub_list, dtype=float) if ub_cursor > 0 else None

    # 负弃电成本可能鼓励同一储能同时充放、同一通道对送，用损耗虚增消纳。
    # 先求松弛解，再固定冲突方向并重解全部平衡、爬坡和 SOC 约束。
    # 这是可行解启发式，不能将其宣称为含互斥约束的全局最优解。
    reverse_fwd = np.asarray([ci for ci, *_ in bidir_edges], dtype=int) + off_fwd
    reverse_rev = np.arange(n_rev) + off_rev
    charge = np.arange(n_st) + off_chg
    discharge = np.arange(n_st) + off_dis
    upper = ub[:off_reserve].reshape(n_t, vps)
    lower = lb[:off_reserve].reshape(n_t, vps)
    lp = None
    if analyze_limits:
        try:
            lp = bottlenecks.DispatchLP(c, lb, ub, a_eq, b_eq, a_ub, b_ub)
        except (ImportError, RuntimeError):
            bottlenecks.log.warning("无法初始化通道试算，仅运行基础调度", exc_info=True)
    pairs = [(charge, discharge, eta * eta), (reverse_fwd, reverse_rev, 1.0)]
    for pass_no in range(7):
        if lp:
            try:
                solution = lp.solve(ub)
                values = np.asarray(solution.col_value)
            except RuntimeError:
                bottlenecks.log.warning("通道试算求解器不可用，切换到基础调度", exc_info=True)
                lp = None
        if lp is None:
            res = linprog(
                c, A_ub=a_ub, b_ub=b_ub, A_eq=a_eq, b_eq=b_eq,
                bounds=np.column_stack((lb, ub)), method="highs",
            )
            if not res.success or res.x is None:
                raise RuntimeError(f"全网联合调度求解失败，{res.message}")
            values = res.x
        x = values[:off_reserve].reshape(n_t, vps)
        conflicts = False
        for forward, reverse, factor in pairs:
            fwd, rev = x[:, forward], x[:, reverse]
            overlap = (fwd > 1e-6) & (rev > 1e-6)
            conflicts = conflicts or bool(overlap.any())
            if not overlap.any() and pass_no != 5:
                continue
            # 按电量增减选充放方向，线路按净潮流选方向，保留强制送电下界。
            # 极端退化时一并锁定剩余方向，使求解次数有上界。
            if pass_no >= 5:
                overlap = (upper[:, forward] > 0) & (upper[:, reverse] > 0)
            t_idx, pair_idx = np.nonzero(overlap)
            keep_fwd = (fwd * factor >= rev) | (lower[:, forward] > 0)
            disabled = np.where(keep_fwd[t_idx, pair_idx], reverse[pair_idx], forward[pair_idx])
            upper[t_idx, disabled] = 0.0
        if not conflicts:
            break
    else:
        raise RuntimeError("储能或通道互斥校验未通过")
    p_re_mat = np.clip(x[:, off_re : off_re + n_nodes].T, 0.0, RE_av)
    p_dpv_mat = np.clip(x[:, off_dpv : off_dpv + n_nodes].T, 0.0, DPV_av)
    p_conv_mat = np.maximum(0.0, sum(x[:, off:off + n_nodes].T for off in (off_cbase, off_cflex, off_mid, off_peak)))
    p_uns_mat = np.maximum(0.0, x[:, off_uns : off_uns + n_nodes].T)
    f_fwd_mat = np.maximum(0.0, x[:, off_fwd : off_fwd + n_cor].T)
    f_rev_mat = np.maximum(0.0, x[:, off_rev : off_rev + n_rev].T)

    # 集中式总弃电按实时出力权重公平拆分为弃风与集中式弃光（杜绝单纯形任意退化）
    curt_cent = np.maximum(0.0, RE_av - p_re_mat)
    w_wt = W_av
    s_wt = SC_av * p.solar_curtail_weight
    denom = w_wt + s_wt
    w_share = np.where(denom > 1e-6, w_wt / np.maximum(denom, 1e-6), 0.0)
    wind_curt = np.minimum(W_av, curt_cent * w_share)
    solar_cent_curt = np.minimum(SC_av, np.maximum(0.0, curt_cent - wind_curt))
    # 若光伏权重裁剪后有残差，回补给风电保证严格守恒
    rem_curt = np.maximum(0.0, curt_cent - wind_curt - solar_cent_curt)
    wind_curt = np.minimum(W_av, wind_curt + rem_curt)

    wind_act = np.maximum(0.0, W_av - wind_curt)
    solar_cent_act = np.maximum(0.0, SC_av - solar_cent_curt)
    dpv_curt = np.maximum(0.0, DPV_av - p_dpv_mat)

    chg_mat = np.zeros((n_nodes, n_t), dtype=float)
    dis_mat = np.zeros((n_nodes, n_t), dtype=float)
    end_soc: dict[str, float] = {}
    for si, ni in enumerate(st_nodes):
        chg_mat[ni] = np.maximum(0.0, x[:, off_chg + si])
        dis_mat[ni] = np.maximum(0.0, x[:, off_dis + si])
        end_soc[nodes[ni].node_id] = float(x[-1, off_soc + si])

    # 计算每节点净送出潮流 (>0 表示净外送, <0 表示净受入) 与每条走廊净潮流
    net_export = np.zeros((n_nodes, n_t), dtype=float)
    corridor_net: dict[str, np.ndarray] = {}
    end_dc_flow: dict[str, float] = {}
    for ci, cor, _fwd, rev in eff_corridors:
        u = node_idx[cor.from_node]
        v = node_idx[cor.to_node]
        ff = f_fwd_mat[ci]
        fr = f_rev_mat[bidir_pos[ci]] if rev > 0.0 else np.zeros(n_t, dtype=float)
        corridor_net[cor.corridor_id] = ff - fr
        net_export[u] += ff - (1.0 - cor.loss_rate) * fr
        net_export[v] += fr - (1.0 - cor.loss_rate) * ff
        if cor.kind == "uhvdc":
            end_dc_flow[cor.corridor_id] = float(ff[-1])

    node_results: dict[str, dict[str, np.ndarray]] = {}
    for i, node in enumerate(nodes):
        nid = node.node_id
        node_results[nid] = {
            "load_mw": L[i],
            "wind_avail_mw": W_av[i],
            "wind_actual_mw": wind_act[i],
            "wind_curtail_mw": wind_curt[i],
            "solar_cent_avail_mw": SC_av[i],
            "solar_cent_actual_mw": solar_cent_act[i],
            "solar_cent_curtail_mw": solar_cent_curt[i],
            "solar_dpv_avail_mw": DPV_av[i],
            "solar_dpv_actual_mw": p_dpv_mat[i],
            "solar_dpv_curtail_mw": dpv_curt[i],
            "conv_mw": p_conv_mat[i],
            "must_run_mw": MR[i],
            "storage_chg_mw": chg_mat[i],
            "storage_dis_mw": dis_mat[i],
            "net_export_mw": net_export[i],
            "unserved_mw": p_uns_mat[i],
        }

    return {
        "nodes": node_results,
        "corridors": corridor_net,
        "impacts": bottlenecks.evaluate(
            lp, x=x, dual=solution.col_dual, upper=ub, pairs=pairs, corridors=corridors,
            reverse=bidir_pos, offsets=(off_re, off_dpv, off_uns, off_fwd, off_rev), n_nodes=n_nodes,
        ) if lp else {},
        "end_soc_mwh": end_soc,
        "end_dc_flow_mw": end_dc_flow,
        "direction_resolves": pass_no,
        "diagnostics": {
            "schedule_hours": len(plans),
            "history_blocks": len(energy_bands),
            "history_deviation_gwh": round(float(values[off_history:off_uc].sum()) / 1000, 4),
            "schedule_deviation_gwh": round(float(values[off_plan:off_extra].sum()) / 1000, 4),
            "line_loss_gwh": round(float(net_export.sum()) / 1000.0, 3),
            "storage_loss_gwh": round(float(chg_mat.sum() * (1 - eta) + dis_mat.sum() * (inv_eta - 1)) / 1000.0, 3),
            "start_soc_gwh": round(float(init_soc_arr.sum()) / 1000.0, 3),
            "end_soc_gwh": round(sum(end_soc.values()) / 1000.0, 3),
            "reserve_shortfall_gwh": round(float(np.maximum(0.0, reserve - x[-1, off_soc:off_mid]).sum()) / 1000.0, 3),
            "must_run_reduction_gwh": round(float(np.maximum(0.0, MR - p_conv_mat).sum()) / 1000.0, 3),
            "uc_slack_gwh": round(float(values[off_uc_slack:off_ramp_slack].sum()) / 1000.0, 4),
            "ramp_slack_gwh": round(float(values[off_ramp_slack:off_snsp_slack].sum()) / 1000.0, 4),
            "snsp_slack_gwh": round(float(values[off_snsp_slack:n_vars].sum()) / 1000.0, 4),
        },
    }


def run_rolling_dispatch(
    *,
    timestamps: Sequence[str],
    loads_mw: dict[str, np.ndarray],
    wind_avail_mw: dict[str, np.ndarray],
    solar_cent_avail_mw: dict[str, np.ndarray],
    solar_dpv_avail_mw: dict[str, np.ndarray],
    must_run_mw: dict[str, np.ndarray],
    conv_max_mw: dict[str, np.ndarray],
    dpv_red_share: dict[str, float] | None = None,
    node_hydro_wetness: dict[str, np.ndarray] | None = None,
    hydro_nuclear_bounds: dict[str, dict[str, np.ndarray]] | None = None,
    window_hours: int = 72,
    history: dict[str, corridor_history.Reference] | None = None,
    nodes: Sequence[GridNode] = GRID_NODES,
    corridors: Sequence[GridCorridor] = GRID_CORRIDORS,
    params: DispatchParams | None = None,
) -> dict[str, Any]:
    """长周期（如全年 8760h）分窗连续滚动求解，跨窗无缝传递储能 SOC 与特高压直流潮流状态。"""
    n_t = len(timestamps)
    step = max(24, int(window_hours))
    keys = (
        "load_mw",
        "wind_avail_mw", "wind_actual_mw", "wind_curtail_mw",
        "solar_cent_avail_mw", "solar_cent_actual_mw", "solar_cent_curtail_mw",
        "solar_dpv_avail_mw", "solar_dpv_actual_mw", "solar_dpv_curtail_mw",
        "conv_mw", "must_run_mw", "storage_chg_mw", "storage_dis_mw", "net_export_mw", "unserved_mw",
    )
    out_nodes: dict[str, dict[str, np.ndarray]] = {
        n.node_id: {k: np.zeros(n_t, dtype=float) for k in keys} for n in nodes
    }
    out_cors: dict[str, np.ndarray] = {c.corridor_id: np.zeros(n_t, dtype=float) for c in corridors}

    soc_state: dict[str, float] | None = None
    dc_state: dict[str, float] | None = None

    for start in range(0, n_t, step):
        end = min(n_t, start + step)
        sl = slice(start, end)
        hn_sl = (
            {
                k: {nid: arr[sl] for nid, arr in sub.items()}
                for k, sub in hydro_nuclear_bounds.items()
                if isinstance(sub, dict)
            }
            if hydro_nuclear_bounds is not None
            else None
        )
        win = solve_dispatch_window(
            timestamps=timestamps[start:end],
            loads_mw={nid: arr[sl] for nid, arr in loads_mw.items()},
            wind_avail_mw={nid: arr[sl] for nid, arr in wind_avail_mw.items()},
            solar_cent_avail_mw={nid: arr[sl] for nid, arr in solar_cent_avail_mw.items()},
            solar_dpv_avail_mw={nid: arr[sl] for nid, arr in solar_dpv_avail_mw.items()},
            must_run_mw={nid: arr[sl] for nid, arr in must_run_mw.items()},
            conv_max_mw={nid: arr[sl] for nid, arr in conv_max_mw.items()},
            dpv_red_share=dpv_red_share,
            node_hydro_wetness=(
                {nid: arr[sl] for nid, arr in node_hydro_wetness.items()}
                if node_hydro_wetness is not None
                else None
            ),
            hydro_nuclear_bounds=hn_sl,
            initial_soc_mwh=soc_state,
            initial_dc_flow_mw=dc_state,
            history=history,
            nodes=nodes,
            corridors=corridors,
            params=params,
        )
        for nid, ndata in win["nodes"].items():
            for k in keys:
                out_nodes[nid][k][sl] = ndata[k]
        for cid, flow in win["corridors"].items():
            out_cors[cid][sl] = flow
        soc_state = win["end_soc_mwh"]
        dc_state = win["end_dc_flow_mw"]

    return {"timestamps": list(timestamps), "nodes": out_nodes, "corridors": out_cors}


def aggregate_region_summary(
    dispatch_result: dict[str, Any],
    *,
    wind_cap_gw: dict[str, float],
    solar_cent_cap_gw: dict[str, float],
    solar_dpv_cap_gw: dict[str, float],
    time_mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """将 38 节点逐时调度结果汇总到全国、8 大真实电网区域、省级与 38 节点，并计算弃风/弃光率、时段分布与跨区净外送电量。"""
    timestamps = dispatch_result["timestamps"]
    n_t = len(timestamps)
    mask = np.ones(n_t, dtype=bool) if time_mask is None else np.asarray(time_mask, dtype=bool)
    hrs = int(np.sum(mask))
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for i, ts in enumerate(timestamps) if mask[i]]
    hours_arr = np.array([dt.hour for dt in dts], dtype=int)
    months_arr = np.array([dt.month for dt in dts], dtype=int)
    midday_mask = (hours_arr >= 10) & (hours_arr <= 17)
    spring_autumn_mask = np.isin(months_arr, [3, 4, 5, 9, 10])

    def _summarize_ids(nids: Sequence[str], label: str) -> dict[str, Any]:
        w_av = sum(dispatch_result["nodes"][nid]["wind_avail_mw"][mask] for nid in nids)
        w_ac = sum(dispatch_result["nodes"][nid]["wind_actual_mw"][mask] for nid in nids)
        w_cu = sum(dispatch_result["nodes"][nid]["wind_curtail_mw"][mask] for nid in nids)
        sc_av = sum(dispatch_result["nodes"][nid]["solar_cent_avail_mw"][mask] for nid in nids)
        sc_ac = sum(dispatch_result["nodes"][nid]["solar_cent_actual_mw"][mask] for nid in nids)
        sc_cu = sum(dispatch_result["nodes"][nid]["solar_cent_curtail_mw"][mask] for nid in nids)
        dp_av = sum(dispatch_result["nodes"][nid]["solar_dpv_avail_mw"][mask] for nid in nids)
        dp_ac = sum(dispatch_result["nodes"][nid]["solar_dpv_actual_mw"][mask] for nid in nids)
        dp_cu = sum(dispatch_result["nodes"][nid]["solar_dpv_curtail_mw"][mask] for nid in nids)
        ld = sum(dispatch_result["nodes"][nid]["load_mw"][mask] for nid in nids)
        cv = sum(dispatch_result["nodes"][nid]["conv_mw"][mask] for nid in nids)
        exp = sum(dispatch_result["nodes"][nid]["net_export_mw"][mask] for nid in nids)
        # 节点平衡包含所有线损，汇总区域时剔除区域内部线路的损耗。
        for edge in GRID_CORRIDORS:
            if edge.from_node in nids and edge.to_node in nids:
                exp -= np.abs(dispatch_result["corridors"][edge.corridor_id][mask]) * edge.loss_rate
        chg = sum(dispatch_result["nodes"][nid]["storage_chg_mw"][mask] for nid in nids)
        dis = sum(dispatch_result["nodes"][nid]["storage_dis_mw"][mask] for nid in nids)

        w_cap = sum(wind_cap_gw.get(nid, 0.0) for nid in nids)
        s_cap = sum(solar_cent_cap_gw.get(nid, 0.0) + solar_dpv_cap_gw.get(nid, 0.0) for nid in nids)
        w_av_twh = float(np.sum(w_av)) / 1e6
        w_ac_twh = float(np.sum(w_ac)) / 1e6
        w_cu_twh = float(np.sum(w_cu)) / 1e6
        s_av_twh = float(np.sum(sc_av + dp_av)) / 1e6
        s_ac_twh = float(np.sum(sc_ac + dp_ac)) / 1e6
        s_cu_twh = float(np.sum(sc_cu + dp_cu)) / 1e6
        tot_cu_arr = w_cu + sc_cu + dp_cu
        tot_cu_twh = float(np.sum(tot_cu_arr)) / 1e6
        load_twh = float(np.sum(ld)) / 1e6
        exp_twh = float(np.sum(exp)) / 1e6
        chg_twh = float(np.sum(chg)) / 1e6
        dis_twh = float(np.sum(dis)) / 1e6

        return {
            "name": label,
            "hours": hrs,
            "wind_cap_gw": round(w_cap, 2),
            "solar_cap_gw": round(s_cap, 2),
            "load_twh": round(load_twh, 2),
            "peak_load_gw": round(float(np.max(ld)) / 1000.0, 2) if len(ld) else 0.0,
            "wind_avail_twh": round(w_av_twh, 2),
            "wind_actual_twh": round(w_ac_twh, 2),
            "wind_curtail_twh": round(w_cu_twh, 2),
            "wind_util_pct": round((w_ac_twh / w_av_twh) * 100.0, 2) if w_av_twh > 1e-6 else 100.0,
            "wind_avail_hours": round((w_av_twh * 1000.0) / w_cap, 1) if w_cap > 1e-4 else 0.0,
            "wind_actual_hours": round((w_ac_twh * 1000.0) / w_cap, 1) if w_cap > 1e-4 else 0.0,
            "solar_avail_twh": round(s_av_twh, 2),
            "solar_actual_twh": round(s_ac_twh, 2),
            "solar_curtail_twh": round(s_cu_twh, 2),
            "solar_util_pct": round((s_ac_twh / s_av_twh) * 100.0, 2) if s_av_twh > 1e-6 else 100.0,
            "solar_avail_hours": round((s_av_twh * 1000.0) / s_cap, 1) if s_cap > 1e-4 else 0.0,
            "solar_actual_hours": round((s_ac_twh * 1000.0) / s_cap, 1) if s_cap > 1e-4 else 0.0,
            "re_actual_twh": round(w_ac_twh + s_ac_twh, 2),
            "re_curtail_twh": round(tot_cu_twh, 2),
            "re_share_of_load_pct": round(((w_ac_twh + s_ac_twh) / load_twh) * 100.0, 2) if load_twh > 1e-6 else 0.0,
            "conv_twh": round(float(np.sum(cv)) / 1e6, 2),
            "net_export_twh": round(exp_twh, 2),
            "storage_charge_twh": round(chg_twh, 2),
            "storage_discharge_twh": round(dis_twh, 2),
            "midday_curtail_share_pct": round((float(np.sum(tot_cu_arr[midday_mask])) / max(float(np.sum(tot_cu_arr)), 1e-6)) * 100.0, 1) if tot_cu_twh > 1e-4 else 0.0,
            "spring_autumn_curtail_share_pct": round((float(np.sum(tot_cu_arr[spring_autumn_mask])) / max(float(np.sum(tot_cu_arr)), 1e-6)) * 100.0, 1) if tot_cu_twh > 1e-4 else 0.0,
        }

    all_ids = [n.node_id for n in GRID_NODES]
    national = _summarize_ids(all_ids, "全国")

    regions = [
        _summarize_ids([n.node_id for n in GRID_NODES if n.grid_region == reg], reg)
        for reg in GRID_REGION_ORDER
    ]

    prov_groups: dict[str, list[str]] = {}
    for n in GRID_NODES:
        prov_groups.setdefault(n.province, []).append(n.node_id)
    provinces = [_summarize_ids(nids, prov) for prov, nids in prov_groups.items()]
    provinces.sort(key=lambda r: r["re_actual_twh"], reverse=True)

    node_rows = [_summarize_ids([n.node_id], f"{n.node_id}:{n.name}") for n in GRID_NODES]

    # 跨区走廊全年输送电量排行
    corridor_rows = []
    for cor in GRID_CORRIDORS:
        fl = dispatch_result["corridors"][cor.corridor_id][mask]
        net_twh = float(np.sum(fl)) / 1e6
        gross_twh = float(np.sum(np.abs(fl))) / 1e6
        peak_gw = float(np.max(np.abs(fl))) / 1000.0 if len(fl) else 0.0
        util_pct = (gross_twh * 1e6 / max(1.0, cor.cap_mw * hrs)) * 100.0
        corridor_rows.append({
            "corridor_id": cor.corridor_id,
            "name": cor.name,
            "kind": cor.kind,
            "from_node": cor.from_node,
            "to_node": cor.to_node,
            "cap_gw": round(cor.cap_mw / 1000.0, 2),
            "net_twh": round(net_twh, 2),
            "peak_gw": round(peak_gw, 2),
            "load_factor_pct": round(util_pct, 1),
        })
    corridor_rows.sort(key=lambda r: abs(r["net_twh"]), reverse=True)

    return {
        "national": national,
        "regions": regions,
        "provinces": provinces,
        "nodes": node_rows,
        "corridors": corridor_rows,
    }


def compute_price_stress_index(
    load_gw: Sequence[float] | np.ndarray,
    net_load_gw: Sequence[float] | np.ndarray,
    re_curtail_gw: Sequence[float] | np.ndarray | None = None,
    *,
    conv_gw: Sequence[float] | np.ndarray | None = None,
    conv_max_gw: Sequence[float] | np.ndarray | None = None,
) -> np.ndarray:
    """计算纯物理机理驱动的逐小时现货出清压力指数（零电价信息泄露）。

    物理构成：
    1. 归一化净负荷水平 NetLoad / mean(Load)；
    2. 日落光伏断崖上爬坡稀缺项：max(0, ΔNetLoad_1h) 与 2 小时累计上爬坡（刻画火电爬坡顶满时的边际稀缺溢价）；
    3. 常规电源充裕度凸性项：当 Conv / ConvMax > 0.68 时触发二次方尖峰溢价（对应气电/老旧次临界机组顶峰）；
    4. 新能源弃电压价项：弃电率抬升直接触发深谷/零电价压力。
    """
    l_arr = np.asarray(load_gw, dtype=float)
    nl_arr = np.asarray(net_load_gw, dtype=float)
    n_t = len(nl_arr)
    if n_t == 0:
        return np.zeros(0, dtype=float)
    l_ref = max(float(np.mean(l_arr)) if len(l_arr) == n_t else 1.0, 0.1)

    level = nl_arr / l_ref
    if n_t >= 2:
        d1 = np.maximum(0.0, np.diff(nl_arr, prepend=nl_arr[0]))
    else:
        d1 = np.zeros(n_t, dtype=float)
    if n_t >= 3:
        d2 = np.empty(n_t, dtype=float)
        d2[0] = d1[0]
        d2[1] = d1[1]
        d2[2:] = np.maximum(0.0, nl_arr[2:] - nl_arr[:-2])
    else:
        d2 = d1.copy()
    ramp_scarcity = (0.55 * d1 + 0.25 * d2) / l_ref

    if re_curtail_gw is not None and len(re_curtail_gw) == n_t:
        curt_dep = 1.40 * (np.maximum(0.0, np.asarray(re_curtail_gw, dtype=float)) / l_ref)
    else:
        curt_dep = np.zeros(n_t, dtype=float)

    if conv_gw is not None and conv_max_gw is not None and len(conv_gw) == n_t and len(conv_max_gw) == n_t:
        util = np.asarray(conv_gw, dtype=float) / np.maximum(np.asarray(conv_max_gw, dtype=float), 0.1)
        tight = 2.50 * (np.maximum(0.0, util - 0.68) ** 2)
    else:
        tight = np.zeros(n_t, dtype=float)

    return level + ramp_scarcity + tight - curt_dep
