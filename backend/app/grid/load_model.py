"""精细化气象敏感型全国 38 节点负荷合成引擎（Phase E）。

物理与结构建模特性（零电价信息泄露，纯气象、天文与电力系统机理驱动）：
1. 体感温度驱动（Apparent Temperature）：
   - 高温制冷（T > 24℃）：结合 2m 相对湿度（缺省时按区域气候湿度先验）计算 Steadman/NOAA 湿热体感温度，
     准确反映南方/华东/川渝桑拿天与极端热浪（40℃+）对空调负荷的非线性放大，并按真实空调使用节律分配增量；
   - 低温采暖（T < 10℃）：结合 10m 风速计算风寒等效温度（Wind Chill），按晚间/夜间采暖偏重节律分配增量；
2. 真实经度时差 + 天文日落季节相位偏移（Longitude × Latitude × Day-of-Year Sunset Shift）：
   - 中国统一采用北京时间（120°E），东西横跨 39° 经度、南北横跨 26° 纬度；
   - 在经度社会作息偏移基础上，引入严格的天文日落时刻计算：北方冬季 16:00–17:15 天黑时，照明/采暖/晚间居民负荷
     与尚未结束的工商业日间负荷叠加，形成真实的冬季早晚峰（16:30–18:00）；盛夏 19:00–20:30 日落则自然呈现午后空调+晚间双峰；
3. 38 节点分产业用电结构合成（工业 / 商业 / 居民三部门基波）；
4. 2025–2027 中国法定节假日 + 春节前后爬坡 + 调休补班完整日历；
5. 窗长无关（Time-Invariant）定标归一化：仅按年化气候常态均值锚定电量，绝不在 72h 预报窗或单月极端热浪窗内
   反向抵消持续高温/寒潮增负荷或春节/国庆节假日降负荷。
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Sequence

import numpy as np

from .topology import GRID_NODES, GridNode

# 三大基础用电部门 24 小时标准日负荷形态（均值归一化为 1.0，北京时间 120°E 春秋分基准）
# 1) 工业部门：24h 连续生产 + 分时谷电移峰，日间 09-17h 稳态高位，11-13h 轻微午休回落，18h 后温和回落
_SECTOR_INDUSTRIAL = np.array([
    0.96, 0.95, 0.94, 0.94, 0.95, 0.96, 0.98, 1.00,
    1.03, 1.04, 1.03, 0.99, 0.97, 0.99, 1.02, 1.04,
    1.05, 1.05, 1.04, 1.03, 1.02, 1.00, 0.98, 0.97,
], dtype=float)
# 2) 商业与第三产业：日间办公/商业 09-18h + 晚间商圈餐饮延续至 20-21h，11-13h 午休浅谷
_SECTOR_COMMERCIAL = np.array([
    0.87, 0.85, 0.84, 0.83, 0.84, 0.87, 0.92, 0.97,
    1.02, 1.04, 1.03, 0.99, 0.96, 0.99, 1.03, 1.07,
    1.11, 1.14, 1.15, 1.13, 1.09, 1.04, 0.99, 0.93,
], dtype=float)
# 3) 居民生活与慢充负荷：含深夜家充/热水器谷电移峰，午间浅谷，傍晚照明/炊事/居家晚峰主导
_SECTOR_RESIDENTIAL = np.array([
    0.90, 0.88, 0.87, 0.86, 0.87, 0.90, 0.94, 0.97,
    0.97, 0.96, 0.95, 0.94, 0.94, 0.94, 0.96, 1.01,
    1.08, 1.15, 1.19, 1.18, 1.14, 1.08, 1.01, 0.94,
], dtype=float)

for _s_arr in (_SECTOR_INDUSTRIAL, _SECTOR_COMMERCIAL, _SECTOR_RESIDENTIAL):
    _s_arr /= float(np.mean(_s_arr))

# 空调制冷与冬季采暖的 24h 时段权重（均值约 1.0）
_CDD_DIURNAL_WEIGHT = np.array([
    0.80, 0.76, 0.72, 0.70, 0.70, 0.74, 0.80, 0.90,
    0.98, 1.04, 1.08, 1.10, 1.12, 1.16, 1.19, 1.20,
    1.19, 1.16, 1.15, 1.16, 1.14, 1.08, 0.98, 0.88,
], dtype=float)
_HDD_DIURNAL_WEIGHT = np.array([
    1.07, 1.09, 1.10, 1.11, 1.10, 1.09, 1.07, 1.03,
    0.96, 0.90, 0.86, 0.84, 0.82, 0.85, 0.90, 0.98,
    1.08, 1.13, 1.13, 1.11, 1.09, 1.07, 1.06, 1.06,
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
_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_MONTH_FAC_ANNUAL_MEAN: float = (
    sum(MONTHLY_LOAD_FACTOR[m + 1] * _MONTH_DAYS[m] for m in range(12)) / 365.0
)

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


def is_rest_day(day: date) -> bool:
    """按负荷日历区分休息日与工作日，补班优先于周末。"""
    return day not in _TIAOXIU_WORKDAYS and (
        day.weekday() >= 5 or day in _MAJOR_HOLIDAYS or day in _SPRING_FESTIVAL_CORE
    )


def solar_sunset_hour_cst(lat_deg: float, lon_deg: float, doy: int) -> tuple[float, float]:
    """计算指定经纬度与年积日(1..366)的精确天文日落北京时间(小时)与半昼长(小时)。"""
    d = max(1, min(366, int(doy)))
    decl = math.radians(23.44 * math.sin(2.0 * math.pi * (284.0 + d) / 365.0))
    lat = math.radians(max(-60.0, min(60.0, float(lat_deg))))
    cos_w = max(-0.98, min(0.98, -math.tan(lat) * math.tan(decl)))
    half_day_h = math.degrees(math.acos(cos_w)) / 15.0
    b = 2.0 * math.pi * (d - 81.0) / 365.0
    eot_h = (9.87 * math.sin(2.0 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)) / 60.0
    noon_cst = 12.0 + (120.0 - float(lon_deg)) / 15.0 - eot_h
    return noon_cst + half_day_h, half_day_h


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
        # Steadman 简式水汽压体感增量，对 26-42℃ × 45-90% RH 区间平滑且单调
        e_hpa = (rhh / 100.0) * 6.105 * np.exp(17.27 * th / (237.7 + th))
        hi_delta = np.clip((e_hpa - 18.0) * 0.18, -1.2, 6.5)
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


def _sector_mix_for_node(node: GridNode) -> tuple[float, float, float]:
    if node.node_id in _NODE_SECTOR_MIX:
        return _NODE_SECTOR_MIX[node.node_id]
    if node.load_profile == "industrial":
        return (0.78, 0.11, 0.11)
    if node.load_profile == "commercial":
        return (0.34, 0.40, 0.26)
    if node.load_profile == "heating_north":
        return (0.64, 0.16, 0.20)
    return (0.60, 0.20, 0.20)


def _node_lon_shift_hours(node: GridNode) -> float:
    """真实经度社会-太阳时偏移（小时）：120°E 为 0，乌鲁木齐 87.6°E 约 +1.55h，哈尔滨约 -0.31h。"""
    return max(-0.45, min(1.75, (120.0 - float(node.load_lon)) / 15.0 * 0.72))


def node_diurnal_profile_24(node: GridNode, doy: int | None = None) -> np.ndarray:
    """按节点产业结构权重 + 真实经度时差 + 天文日落季节相位偏移生成专属 24h 日负荷基波。"""
    w_ind, w_com, w_res = _sector_mix_for_node(node)
    base = w_ind * _SECTOR_INDUSTRIAL + w_com * _SECTOR_COMMERCIAL + w_res * _SECTOR_RESIDENTIAL
    lon_shift = _node_lon_shift_hours(node)

    if doy is None:
        return _shift_cyclic_24(base, lon_shift)

    sunset_h, half_day_h = solar_sunset_hour_cst(node.load_lat, node.load_lon, doy)
    sunset_delta = half_day_h - 6.0  # 冬季为负 (-0.6..-1.8h)，夏季为正 (+0.6..+1.8h)

    # 商业大都市晚间商圈活动更受社会作息约束，工矿/综合省份傍晚峰更紧贴天文日落
    is_metro_com = w_com >= 0.27
    if sunset_delta < 0.0:
        dusk_shift = (0.35 if is_metro_com else 0.78) * sunset_delta
    else:
        dusk_shift = (0.18 if is_metro_com else 0.26) * sunset_delta

    # 构造平滑时变偏移：清晨/上午锚定工作钟点 (lon_shift)，午后至傍晚平滑叠加天文日落季节偏移 (dusk_shift)
    hrs = np.arange(24, dtype=float)
    # 傍晚权重窗在 14..21h 达到 1.0，夜间与上午平滑退回 0.0
    eve_gate = 0.5 * (1.0 + np.tanh((hrs - 13.5) / 1.4)) * 0.5 * (1.0 - np.tanh((hrs - 22.0) / 1.4))
    eff_shift = lon_shift + dusk_shift * eve_gate

    src = (hrs - eff_shift) % 24.0
    i0 = np.floor(src).astype(int) % 24
    i1 = (i0 + 1) % 24
    frac = src - np.floor(src)
    shifted = base[i0] * (1.0 - frac) + base[i1] * frac

    # 冬季早日落叠加效应：北方/中部冬日 16:00–17:40 天黑时，日间工商业尚未下班即与晚间照明/采暖重合，形成傍晚叠峰
    if sunset_delta < -0.15:
        dusk_center = sunset_h + (0.95 if is_metro_com else 0.40)
        winter_strength = min(1.0, abs(sunset_delta) / 1.45)
        amp = (0.025 if is_metro_com else 0.055) * winter_strength
        d_hr = ((hrs - dusk_center + 12.0) % 24.0) - 12.0
        dusk_bump = amp * np.exp(-0.5 * (d_hr / 1.45) ** 2)
        shifted = shifted + dusk_bump

    return shifted / float(np.mean(shifted))


def _holiday_multiplier(dt: datetime, industrial_share: float) -> float:
    d = dt.date()
    # 工业占比越高，连续生产越多、节假日跌幅越温和
    ind_blend = max(0.0, min(1.0, (industrial_share - 0.30) / 0.55))
    if d in _TIAOXIU_WORKDAYS:
        return 1.0
    if d in _SPRING_FESTIVAL_CORE:
        return 0.79 + 0.11 * ind_blend
    if d in _SPRING_FESTIVAL_SHOULDER:
        return 0.90 + 0.05 * ind_blend
    if d in _MAJOR_HOLIDAYS:
        return 0.89 + 0.06 * ind_blend
    if d.weekday() >= 5:
        return 0.945 + 0.035 * ind_blend
    return 1.0


def _holiday_annual_clim_mean(industrial_share: float) -> float:
    """法定节假日与周末乘数的全年气候态期望值（用于窗长无关定标，不抵消短窗假日降负荷）。"""
    ib = max(0.0, min(1.0, (industrial_share - 0.30) / 0.55))
    return (
        237.0 * 1.0
        + 98.0 * (0.945 + 0.035 * ib)
        + 18.0 * (0.89 + 0.06 * ib)
        + 4.0 * (0.90 + 0.05 * ib)
        + 8.0 * (0.79 + 0.11 * ib)
    ) / 365.0


def _temp_annual_clim_mean(node: GridNode) -> float:
    """气象温度弹性乘数的全年气候态期望值（窗长无关，保证极端热浪/寒潮在 72h 或单月窗中不被均值归一化吃掉）。"""
    return 1.0 + 0.55 * float(node.cdd_sens) + 0.48 * float(node.hdd_sens)


_DIURNAL_DOY_CACHE: dict[tuple[str, float, float, str, int], np.ndarray] = {}


def _cached_diurnal_profile_24(node: GridNode, doy: int) -> np.ndarray:
    key = (node.node_id, round(float(node.load_lat), 2), round(float(node.load_lon), 2), node.load_profile, doy)
    prof = _DIURNAL_DOY_CACHE.get(key)
    if prof is None:
        prof = node_diurnal_profile_24(node, doy)
        _DIURNAL_DOY_CACHE[key] = prof
    return prof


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
    月度季节性 × 产业结构/经度/天文日落日负荷 × 法定假日/调休 × 体感温度(湿热+风寒)时段弹性，
    采用窗长无关（Time-Invariant）年化气候定标，严保极端高温热浪与长假真实电量响应。
    """
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for ts in timestamps]
    n_t = len(dts)
    if n_t == 0:
        return {n.node_id: np.zeros(0, dtype=float) for n in nodes}

    months = np.array([dt.month for dt in dts], dtype=int)
    hours = np.array([dt.hour for dt in dts], dtype=int)
    doys = np.array([dt.timetuple().tm_yday for dt in dts], dtype=int)
    month_fac = np.array([MONTHLY_LOAD_FACTOR[m] / _MONTH_FAC_ANNUAL_MEAN for m in months], dtype=float)
    uniq_doys = np.unique(doys)

    out: dict[str, np.ndarray] = {}
    for node in nodes:
        # 严格按逐日年积日 doy 计算天文日落季节相位（带缓存），确保 24h / 72h / 8760h 严格逐小时窗长无关
        diurnal = np.empty(n_t, dtype=float)
        for d_val in uniq_doys:
            prof = _cached_diurnal_profile_24(node, int(d_val))
            mask_d = doys == d_val
            diurnal[mask_d] = prof[hours[mask_d]]

        w_ind = _sector_mix_for_node(node)[0]
        hol_norm = _holiday_annual_clim_mean(w_ind)
        hol = np.array([_holiday_multiplier(dt, w_ind) / hol_norm for dt in dts], dtype=float)

        lon_shift = _node_lon_shift_hours(node)
        cdd_w = _shift_cyclic_24(_CDD_DIURNAL_WEIGHT, lon_shift)[hours]
        hdd_w = _shift_cyclic_24(_HDD_DIURNAL_WEIGHT, lon_shift)[hours]

        temps = node_temps_c.get(node.node_id)
        if temps is not None and len(temps) == n_t:
            rh_arr = (node_rh_pct or {}).get(node.node_id)
            w10_arr = (node_wind10_ms or {}).get(node.node_id)
            default_rh = _REGION_RH_PRIOR.get(node.grid_region, 60.0)
            t_app = apparent_temperature_c(temps, rh_arr, w10_arr, default_rh_pct=default_rh)
            # 空调制冷与冬季电采暖随体感温度非线性响应；采用平滑软饱和（上限 22%），既贴合常态 1557 GW 峰荷，
            # 又能真实释放 40-43℃ 极端热浪（如 2022 川渝）下的超额空调尖峰负荷
            cdd = np.maximum(0.0, t_app - 26.5)
            hdd = np.maximum(0.0, 3.5 - t_app)
            raw_delta = node.cdd_sens * 0.44 * cdd * cdd_w + node.hdd_sens * 0.46 * hdd * hdd_w
            temp_mult = (1.0 + 0.22 * np.tanh(raw_delta / 0.22)) / _temp_annual_clim_mean(node)
        else:
            temp_mult = np.ones(n_t, dtype=float)

        annual_avg_mw = (node.annual_load_twh * 1_000_000.0) / 8760.0 * float(load_scale)
        out[node.node_id] = np.maximum(10.0, annual_avg_mw * month_fac * diurnal * hol * temp_mult)
    return out

