"""精细化气象敏感型全国 38 节点负荷合成引擎（Phase D）。

物理与结构建模特性（零电价信息泄露，纯气象与电力系统机理驱动）：
1. 体感温度驱动（Apparent Temperature）：
   - 高温制冷（T > 24℃）：结合 2m 相对湿度（缺省时按区域气候湿度先验）计算 Steadman/NOAA 湿热体感温度，
     准确反映南方/华东桑拿天对空调负荷的非线性放大，并按真实空调使用节律（午后 13-17h + 晚间 19-22h 双峰）分配增量；
   - 低温采暖（T < 10℃）：结合 10m 风速计算风寒等效温度（Wind Chill），按晚间/夜间采暖偏重节律分配增量；
2. 真实经度时差偏移（Longitudinal Solar-Social Clock Shift）：
   - 中国统一采用北京时间（120°E），但东西横跨 39° 经度（乌鲁木齐 87.6°E 至哈尔滨 126.5°E）；
   - 按 0.72 × (120 - lon) / 15 对各节点 24h 日负荷波形做周期连续平移，还原新疆 20:30–22:30 晚峰、西南滞后 ~0.8h、东北提前 ~0.3h 的真实错峰效应，自然消除全国同步峰荷虚高；
3. 38 节点分产业用电结构合成（工业 / 商业 / 居民三部门基波）：
   - 依据各省/子节点工业、第三产业、居民生活用电真实结构权重合成日负荷基波，还原沿海制造业午休浅谷与谷电平滑特征；
4. 2025–2027 中国法定节假日 + 春节前后爬坡 + 调休补班完整日历。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Sequence

import numpy as np

from .topology import GRID_NODES, GridNode

# 三大基础用电部门 24 小时标准日负荷形态（均值归一化为 1.0，北京时间 120°E 基准）
# 1) 工业部门：24h 连续生产 + 分时谷电移峰，午间 11-13h 轻微午休回落，整体平缓
_SECTOR_INDUSTRIAL = np.array([
    0.96, 0.95, 0.94, 0.94, 0.95, 0.96, 0.98, 1.00,
    1.02, 1.03, 1.02, 0.98, 0.96, 0.98, 1.01, 1.02,
    1.04, 1.05, 1.06, 1.06, 1.05, 1.03, 1.00, 0.97,
], dtype=float)
# 2) 商业与第三产业：含夜间制冷/数据中心/市政基荷，11-13h 午休浅谷，晚间商业餐饮延续至 21h
_SECTOR_COMMERCIAL = np.array([
    0.87, 0.85, 0.84, 0.83, 0.84, 0.87, 0.92, 0.97,
    1.02, 1.04, 1.03, 0.99, 0.96, 0.99, 1.02, 1.06,
    1.10, 1.13, 1.15, 1.14, 1.11, 1.06, 1.00, 0.94,
], dtype=float)
# 3) 居民生活与慢充负荷：含深夜家充/热水器谷电移峰，午间浅谷，18-21h 晚峰主导
_SECTOR_RESIDENTIAL = np.array([
    0.90, 0.88, 0.87, 0.86, 0.87, 0.90, 0.94, 0.97,
    0.97, 0.96, 0.95, 0.94, 0.94, 0.94, 0.96, 1.00,
    1.06, 1.14, 1.19, 1.20, 1.17, 1.11, 1.03, 0.95,
], dtype=float)

for _s_arr in (_SECTOR_INDUSTRIAL, _SECTOR_COMMERCIAL, _SECTOR_RESIDENTIAL):
    _s_arr /= float(np.mean(_s_arr))

# 空调制冷与冬季采暖的 24h 时段权重（均值约 1.0；因体感温度本身含湿热/风寒日循环，避免过度叠加放大尖峰）
_CDD_DIURNAL_WEIGHT = np.array([
    0.80, 0.76, 0.72, 0.70, 0.70, 0.74, 0.80, 0.90,
    0.98, 1.04, 1.08, 1.10, 1.12, 1.16, 1.19, 1.20,
    1.19, 1.16, 1.15, 1.16, 1.14, 1.08, 0.98, 0.88,
], dtype=float)
_HDD_DIURNAL_WEIGHT = np.array([
    1.08, 1.10, 1.11, 1.12, 1.11, 1.10, 1.08, 1.04,
    0.96, 0.90, 0.86, 0.84, 0.82, 0.84, 0.88, 0.94,
    1.02, 1.08, 1.12, 1.13, 1.12, 1.10, 1.08, 1.08,
], dtype=float)

# 38 节点真实产业用电结构权重 (工业占比, 商业/三产占比, 居民占比) — 依据国家统计局/中电联分省用电结构，零电价泄露
_NODE_SECTOR_MIX: dict[str, tuple[float, float, float]] = {
    # 蒙西：高载能重工业绝对主导
    "mx_west": (0.86, 0.07, 0.07),
    "mx_core": (0.78, 0.11, 0.11),
    # 西北：工业/高载能主导，陕西混合偏高
    "xj_base": (0.84, 0.08, 0.08),
    "xj_load": (0.76, 0.12, 0.12),
    "gs_hexi": (0.80, 0.10, 0.10),
    "gs_east": (0.72, 0.14, 0.14),
    "qh": (0.84, 0.08, 0.08),
    "nx": (0.84, 0.08, 0.08),
    "sn": (0.60, 0.20, 0.20),
    # 华北：京津三产高，山西/冀北工业重，冀南/山东制造业混合
    "bj": (0.18, 0.50, 0.32),
    "tj": (0.58, 0.24, 0.18),
    "hb_north": (0.74, 0.13, 0.13),
    "hb_south": (0.66, 0.16, 0.18),
    "sx": (0.78, 0.11, 0.11),
    "sd": (0.68, 0.15, 0.17),
    # 东北：老工业+冬季民用采暖
    "md": (0.76, 0.11, 0.13),
    "ln": (0.68, 0.15, 0.17),
    "jl": (0.62, 0.18, 0.20),
    "hl": (0.58, 0.19, 0.23),
    # 华东：江苏/浙江制造业体量巨大，上海商业/居民占比最高
    "sh": (0.36, 0.40, 0.24),
    "js_north": (0.72, 0.13, 0.15),
    "js_south": (0.68, 0.17, 0.15),
    "zj": (0.64, 0.19, 0.17),
    "ah": (0.62, 0.18, 0.20),
    "fj": (0.62, 0.19, 0.19),
    # 华中：制造业 + 居民晚峰明显（尤其江西/湖南/湖北）
    "ha": (0.60, 0.18, 0.22),
    "hb_c": (0.56, 0.21, 0.23),
    "hn_c": (0.52, 0.22, 0.26),
    "jx": (0.56, 0.20, 0.24),
    # 西南：四川/云南水电高载能 + 重庆商业/居民突出
    "sc": (0.58, 0.20, 0.22),
    "cq": (0.46, 0.28, 0.26),
    "xz": (0.48, 0.28, 0.24),
    # 南方：珠三角制造+三产，云南电解铝工业重，海南旅游三产/居民重
    "gd_wing": (0.62, 0.18, 0.20),
    "gd_prd": (0.54, 0.25, 0.21),
    "gx": (0.64, 0.17, 0.19),
    "yn": (0.74, 0.12, 0.14),
    "gz": (0.62, 0.18, 0.20),
    "hi": (0.34, 0.38, 0.28),
}

# 区域默认相对湿度气候先验（%），用于离线历史回测无 RH 字段时的湿热体感修正
_REGION_RH_PRIOR: dict[str, float] = {
    "南方": 78.0,
    "华东": 74.0,
    "华中": 72.0,
    "西南": 70.0,
    "华北": 52.0,
    "东北": 54.0,
    "蒙西": 40.0,
    "西北": 36.0,
}

# 中国全社会用电量月度基线季节因子（不含春节专项扣减：春节由假日日历独立刻画）
MONTHLY_LOAD_FACTOR: dict[int, float] = {
    1: 1.02,
    2: 0.98,
    3: 0.95,
    4: 0.92,
    5: 0.94,
    6: 1.02,
    7: 1.12,
    8: 1.12,
    9: 1.00,
    10: 0.93,
    11: 0.98,
    12: 1.04,
}

# 2025–2027 中国法定节假日与春节前后爬坡日历
_SPRING_FESTIVAL_CORE: set[date] = {
    *(date(2025, 1, d) for d in range(28, 32)),
    *(date(2025, 2, d) for d in range(1, 5)),
    *(date(2026, 2, d) for d in range(16, 24)),
    *(date(2027, 2, d) for d in range(5, 13)),
}
_SPRING_FESTIVAL_SHOULDER: set[date] = {
    date(2025, 1, 26), date(2025, 1, 27), date(2025, 2, 5), date(2025, 2, 6),
    date(2026, 2, 14), date(2026, 2, 15), date(2026, 2, 24), date(2026, 2, 25),
    date(2027, 2, 3), date(2027, 2, 4), date(2027, 2, 13), date(2027, 2, 14),
}
_MAJOR_HOLIDAYS: set[date] = {
    # 元旦
    date(2025, 1, 1), date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3), date(2027, 1, 1),
    # 清明 (4.4-4.6)
    *(date(y, 4, d) for y in (2025, 2026, 2027) for d in (4, 5, 6)),
    # 五一 (5.1-5.5)
    *(date(y, 5, d) for y in (2025, 2026, 2027) for d in range(1, 6)),
    # 端午
    date(2025, 5, 31), date(2025, 6, 1), date(2025, 6, 2),
    date(2026, 6, 19), date(2026, 6, 20), date(2026, 6, 21),
    date(2027, 6, 9), date(2027, 6, 10), date(2027, 6, 11),
    # 中秋 + 国庆 (10.1-10.7)
    *(date(y, 10, d) for y in (2025, 2026, 2027) for d in range(1, 8)),
    date(2025, 10, 8),
    date(2026, 9, 25), date(2026, 9, 26), date(2026, 9, 27),
    date(2027, 9, 15), date(2027, 9, 16), date(2027, 9, 17),
}
# 法定调休补班周末（按正常工作日负荷计，不做周末扣减）
_TIAOXIU_WORKDAYS: set[date] = {
    date(2025, 1, 26), date(2025, 2, 8), date(2025, 4, 27), date(2025, 9, 28), date(2025, 10, 11),
    date(2026, 1, 4), date(2026, 2, 14), date(2026, 2, 28), date(2026, 5, 9), date(2026, 9, 20), date(2026, 10, 10),
    date(2027, 2, 14), date(2027, 5, 8), date(2027, 9, 26), date(2027, 10, 9),
}


def apparent_temperature_c(
    temp_c: np.ndarray,
    rh_pct: np.ndarray | None = None,
    wind10_ms: np.ndarray | None = None,
    *,
    default_rh_pct: float = 60.0,
) -> np.ndarray:
    """计算融合湿热体感（Heat Index）与风寒效应（Wind Chill）的等效负荷体感温度 (℃)。"""
    t = np.where(np.isfinite(temp_c), np.asarray(temp_c, dtype=float), 18.0)
    if rh_pct is not None and len(rh_pct) == len(t):
        rh = np.clip(np.where(np.isfinite(rh_pct), np.asarray(rh_pct, dtype=float), default_rh_pct), 10.0, 100.0)
    else:
        rh = np.full(len(t), default_rh_pct, dtype=float)
    if wind10_ms is not None and len(wind10_ms) == len(t):
        w = np.clip(np.where(np.isfinite(wind10_ms), np.asarray(wind10_ms, dtype=float), 2.5), 0.0, 35.0)
    else:
        w = np.full(len(t), 2.5, dtype=float)

    t_app = t.copy()
    # 高温湿热修正（T > 24℃ 且 RH > 45%）：桑拿天每高 10% 相对湿度体感升温约 0.5–1.3℃
    hot_mask = t > 24.0
    if np.any(hot_mask):
        th = t[hot_mask]
        rhh = rh[hot_mask]
        # Steadman 简式水汽压体感增量，对 26-38℃ × 50-90% RH 区间平滑且单调
        e_hpa = (rhh / 100.0) * 6.105 * np.exp(17.27 * th / (237.7 + th))
        hi_delta = np.clip((e_hpa - 18.0) * 0.18, -1.2, 6.0)
        t_app[hot_mask] = th + hi_delta

    # 低温风寒修正（T < 10℃ 且风速 > 1.3 m/s）：大风寒潮显著加大建筑热损与电采暖负荷
    cold_mask = (t < 10.0) & (w > 1.3)
    if np.any(cold_mask):
        tc = t[cold_mask]
        v_kmh = np.maximum(4.8, w[cold_mask] * 3.6)
        wci = 13.12 + 0.6215 * tc - 11.37 * (v_kmh ** 0.16) + 0.3965 * tc * (v_kmh ** 0.16)
        # 建筑围护结构对风寒有约 45% 衰减（室外体感与室内采暖热损折中）
        t_app[cold_mask] = tc + np.clip((wci - tc) * 0.45, -7.0, 0.0)

    return t_app


def _shift_cyclic_24(profile_24: np.ndarray, shift_hours: float) -> np.ndarray:
    """将 24 小时周期负荷曲线向右平移 shift_hours 小时（西部省区晚于北京时间），保持均值严格不变。"""
    hrs = np.arange(24, dtype=float)
    src = (hrs - float(shift_hours)) % 24.0
    i0 = np.floor(src).astype(int) % 24
    i1 = (i0 + 1) % 24
    frac = src - np.floor(src)
    shifted = profile_24[i0] * (1.0 - frac) + profile_24[i1] * frac
    return shifted / float(np.mean(shifted))


def node_diurnal_profile_24(node: GridNode) -> np.ndarray:
    """按节点产业结构权重 + 真实经度时差生成专属 24h 日负荷基波。"""
    if node.node_id in _NODE_SECTOR_MIX:
        w_ind, w_com, w_res = _NODE_SECTOR_MIX[node.node_id]
    elif node.load_profile == "industrial":
        w_ind, w_com, w_res = (0.78, 0.11, 0.11)
    elif node.load_profile == "commercial":
        w_ind, w_com, w_res = (0.34, 0.40, 0.26)
    elif node.load_profile == "heating_north":
        w_ind, w_com, w_res = (0.64, 0.16, 0.20)
    else:
        w_ind, w_com, w_res = (0.60, 0.20, 0.20)

    base = w_ind * _SECTOR_INDUSTRIAL + w_com * _SECTOR_COMMERCIAL + w_res * _SECTOR_RESIDENTIAL
    # 真实经度太阳时-社会作息偏移：120°E 为 0，乌鲁木齐 87.6°E 约 +1.55h，成渝昆兰约 +0.8h，哈尔滨约 -0.3h
    lon_shift = max(-0.45, min(1.75, (120.0 - float(node.load_lon)) / 15.0 * 0.72))
    return _shift_cyclic_24(base, lon_shift)


def _holiday_multiplier(dt: datetime, industrial_share: float) -> float:
    d = dt.date()
    # 工业占比越高，连续生产越多、节假日跌幅越温和
    ind_blend = max(0.0, min(1.0, (industrial_share - 0.30) / 0.55))
    if d in _SPRING_FESTIVAL_CORE:
        return 0.79 + 0.11 * ind_blend
    if d in _SPRING_FESTIVAL_SHOULDER:
        return 0.90 + 0.05 * ind_blend
    if d in _MAJOR_HOLIDAYS:
        return 0.89 + 0.06 * ind_blend
    if d in _TIAOXIU_WORKDAYS:
        return 1.0
    if d.weekday() >= 5:
        return 0.945 + 0.035 * ind_blend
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
    """合成 38 节点逐小时精细化气象负荷 (MW)：
    月度季节性 × 产业结构+经度错峰日负荷 × 法定假日/调休 × 体感温度(湿热+风寒)时段弹性，并按时间窗准确守恒电量。
    """
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for ts in timestamps]
    n_t = len(dts)
    if n_t == 0:
        return {n.node_id: np.zeros(0, dtype=float) for n in nodes}

    months = np.array([dt.month for dt in dts], dtype=int)
    hours = np.array([dt.hour for dt in dts], dtype=int)
    month_fac = np.array([MONTHLY_LOAD_FACTOR[m] for m in months], dtype=float)
    expected_window_month_mean = float(np.mean(month_fac))

    out: dict[str, np.ndarray] = {}
    for node in nodes:
        prof = node_diurnal_profile_24(node)
        diurnal = prof[hours]

        w_ind = _NODE_SECTOR_MIX.get(node.node_id, (0.60, 0.20, 0.20))[0]
        hol = np.array([_holiday_multiplier(dt, w_ind) for dt in dts], dtype=float)

        lon_shift = max(-0.45, min(1.75, (120.0 - float(node.load_lon)) / 15.0 * 0.72))
        cdd_w = _shift_cyclic_24(_CDD_DIURNAL_WEIGHT, lon_shift)[hours]
        hdd_w = _shift_cyclic_24(_HDD_DIURNAL_WEIGHT, lon_shift)[hours]

        temps = node_temps_c.get(node.node_id)
        if temps is not None and len(temps) == n_t:
            rh_arr = (node_rh_pct or {}).get(node.node_id)
            w10_arr = (node_wind10_ms or {}).get(node.node_id)
            default_rh = _REGION_RH_PRIOR.get(node.grid_region, 60.0)
            t_app = apparent_temperature_c(temps, rh_arr, w10_arr, default_rh_pct=default_rh)
            # 空调制冷与冬季电采暖随体感温度 + 时段占空比非线性响应
            cdd = np.maximum(0.0, t_app - 26.5)
            hdd = np.maximum(0.0, 3.5 - t_app)
            temp_mult = 1.0 + np.clip(
                node.cdd_sens * 0.42 * cdd * cdd_w + node.hdd_sens * 0.46 * hdd * hdd_w,
                0.0,
                0.13,
            )
        else:
            temp_mult = np.ones(n_t, dtype=float)

        raw = month_fac * diurnal * hol * temp_mult
        raw_mean = float(np.mean(raw)) if n_t > 0 else 1.0
        annual_avg_mw = (node.annual_load_twh * 1_000_000.0) / 8760.0 * float(load_scale)
        target_mean_mw = annual_avg_mw * expected_window_month_mean
        scale = target_mean_mw / max(raw_mean, 1e-6)
        out[node.node_id] = np.maximum(10.0, raw * scale)
    return out
