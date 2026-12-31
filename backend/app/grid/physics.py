"""高精度新能源物理出力模型（100m 轮毂风速 + 空气密度修正 + 海陆区分；POA 倾角辐射 + 温度降额 + 容配比削峰）。

设计说明：
1. 风电：优先使用 100m 轮毂风速（缺省时按陆上 0.143 / 海上 0.11 风切变指数从 10m 推算），
   引入标准大气/气压空气密度修正 (rho / 1.225)^(1/3)，解决青藏/云贵高原高海拔出力高估问题；
   采用考虑场群空间平滑效应的现代化风电机组 S 型功率曲线与尾流/可用率综合效率。
2. 光伏：不再对 Open-Meteo shortwave_radiation (GHI) 做重复云量折减（GHI 本身已含云衰减），
   采用 Erbs 散射分解 + Hay-Davies 倾角面 (POA) 辐射转置 + Faiman 组件温升 + 晶硅温度系数 (-0.38%/℃)
   + 直流/交流容配比逆变器削峰，统一输出交流并网标幺出力 (AC capacity factor)。
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Iterable

import numpy as np

_RHO_STD = 1.225  # 标准海平面空气密度 kg/m³ (15℃, 1013.25 hPa)
_R_DRY_AIR = 287.058  # 干空气气体常数 J/(kg·K)

# 现代化风电场群等效功率曲线节点 (m/s -> 额定功率比，反映 4–10 MW 机组在场群空间平滑后的综合响应)
_WIND_SPEED_KNOTS_ONSHORE = np.array(
    [0.0, 2.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 10.8, 12.0, 22.0, 24.5, 26.0],
    dtype=float,
)
_WIND_CF_KNOTS_ONSHORE = np.array(
    [0.0, 0.0, 0.022, 0.075, 0.165, 0.295, 0.460, 0.640, 0.805, 0.925, 0.985, 1.000, 1.000, 0.650, 0.0],
    dtype=float,
)

_WIND_SPEED_KNOTS_OFFSHORE = np.array(
    [0.0, 2.8, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 9.5, 10.5, 11.5, 12.5, 25.0, 27.5, 29.0],
    dtype=float,
)
_WIND_CF_KNOTS_OFFSHORE = np.array(
    [0.0, 0.0, 0.028, 0.085, 0.175, 0.305, 0.465, 0.640, 0.800, 0.920, 0.985, 1.000, 1.000, 0.650, 0.0],
    dtype=float,
)


def air_density_kg_m3(
    temperature_c: float | np.ndarray | None = 15.0,
    surface_pressure_hpa: float | np.ndarray | None = None,
    elevation_m: float = 0.0,
) -> float | np.ndarray:
    """根据地面气压（或海拔）与气温计算空气密度（kg/m³），自动兜底缺失/NaN 气象输入。"""
    t_raw = np.asarray(15.0 if temperature_c is None else temperature_c, dtype=float)
    t_clean = np.where(np.isfinite(t_raw), t_raw, 15.0)
    t_k = np.clip(t_clean + 273.15, 210.0, 330.0)
    elev = max(0.0, float(elevation_m or 0.0))
    p_std_pa = 101325.0 * ((1.0 - 2.25577e-5 * elev) ** 5.25588)
    if surface_pressure_hpa is not None:
        p_raw = np.asarray(surface_pressure_hpa, dtype=float)
        p_clean = np.where(np.isfinite(p_raw), p_raw, p_std_pa / 100.0)
        p_pa = np.clip(p_clean, 450.0, 1060.0) * 100.0
    else:
        p_pa = p_std_pa
    rho = p_pa / (_R_DRY_AIR * t_k)
    if np.ndim(rho) == 0:
        return float(rho)
    return rho


def wind_cf_100m_vec(
    v100_ms: np.ndarray | None,
    v10_ms: np.ndarray | None = None,
    *,
    temperature_c: np.ndarray | None = None,
    surface_pressure_hpa: np.ndarray | None = None,
    elevation_m: float = 0.0,
    is_offshore: bool = False,
    fleet_efficiency: float | None = None,
    wind_speed_scale: float = 1.0,
) -> np.ndarray:
    """向量化 100m 轮毂风电交流出力系数（0..1）。"""
    shear = (100.0 / 10.0) ** (0.11 if is_offshore else 0.143)
    if v100_ms is not None:
        v = np.asarray(v100_ms, dtype=float)
        if v10_ms is not None:
            # 局部缺报逐格用近地风切变外推，保留有效的零风速。
            v = np.where(np.isfinite(v), v, np.asarray(v10_ms, dtype=float) * shear)
    elif v10_ms is not None:
        v = np.asarray(v10_ms, dtype=float) * shear
    else:
        return np.zeros(0, dtype=float)

    v = np.where(np.isfinite(v), np.maximum(0.0, v), 0.0) * float(wind_speed_scale)
    rho = air_density_kg_m3(
        temperature_c=temperature_c if temperature_c is not None else 15.0,
        surface_pressure_hpa=surface_pressure_hpa,
        elevation_m=elevation_m,
    )
    # 空气密度等效风速折算 (IEC 61400-12-1)
    v_eff = v * np.power(np.clip(rho / _RHO_STD, 0.55, 1.25), 1.0 / 3.0)
    knots_x = _WIND_SPEED_KNOTS_OFFSHORE if is_offshore else _WIND_SPEED_KNOTS_ONSHORE
    knots_y = _WIND_CF_KNOTS_OFFSHORE if is_offshore else _WIND_CF_KNOTS_ONSHORE
    raw_cf = np.interp(v_eff, knots_x, knots_y, left=0.0, right=0.0)
    eff = (0.90 if is_offshore else 0.87) if fleet_efficiency is None else float(fleet_efficiency)
    return np.clip(raw_cf * eff, 0.0, 1.0)


def wind_cf_100m(
    v100_ms: float | None,
    v10_ms: float | None = None,
    *,
    temperature_c: float | None = 15.0,
    surface_pressure_hpa: float | None = None,
    elevation_m: float = 0.0,
    is_offshore: bool = False,
    fleet_efficiency: float | None = None,
    wind_speed_scale: float = 1.0,
) -> float | None:
    """单点 100m 风电出力系数。"""
    if v100_ms is None and v10_ms is None:
        return None
    arr = wind_cf_100m_vec(
        np.array([v100_ms], dtype=float) if v100_ms is not None else None,
        np.array([v10_ms], dtype=float) if v10_ms is not None else None,
        temperature_c=np.array([15.0 if temperature_c is None else temperature_c], dtype=float),
        surface_pressure_hpa=np.array([surface_pressure_hpa], dtype=float) if surface_pressure_hpa is not None else None,
        elevation_m=elevation_m,
        is_offshore=is_offshore,
        fleet_efficiency=fleet_efficiency,
        wind_speed_scale=wind_speed_scale,
    )
    return float(arr[0]) if len(arr) else None


def optimal_pv_tilt_deg(latitude: float, *, is_distributed: bool = False) -> float:
    """按中国各纬度计算固定式光伏阵列最佳倾角（度）；屋顶分布式取平缓倾角。"""
    lat = abs(float(latitude))
    if is_distributed:
        return round(max(8.0, min(22.0, 0.42 * lat)), 1)
    return round(max(14.0, min(38.0, 0.78 * lat - 1.5)), 1)


def _parse_local_hour_and_doy(timestamps: Iterable[str]) -> tuple[np.ndarray, np.ndarray]:
    """解析 Asia/Shanghai ISO 时间戳为年内积日 (1..366) 与时段中点当地钟时（Open-Meteo 辐射为整点前 1h 均值，取 t-0.5h）。"""
    doys: list[int] = []
    hours: list[float] = []
    for raw in timestamps:
        s = str(raw).strip().replace(" ", "T")
        if len(s) >= 16:
            dt = datetime.fromisoformat(s[:16])
        else:
            dt = datetime.fromisoformat(s)
        doys.append(dt.timetuple().tm_yday)
        # Open-Meteo hourly shortwave_radiation 代表过去 1 小时平均辐射，取时段中点提高早晚 POA 转置精度
        hours.append(dt.hour + dt.minute / 60.0 - 0.5)
    return np.asarray(doys, dtype=float), np.asarray(hours, dtype=float)


def solar_cf_poa_vec(
    ghi_w_m2: np.ndarray,
    timestamps: Iterable[str],
    latitude: float,
    longitude: float,
    *,
    temperature_c: np.ndarray | None = None,
    wind_10m_ms: np.ndarray | None = None,
    direct_radiation_w_m2: np.ndarray | None = None,
    diffuse_radiation_w_m2: np.ndarray | None = None,
    is_distributed: bool = False,
    dc_ac_ratio: float | None = None,
    system_pr: float | None = None,
    albedo: float = 0.20,
) -> np.ndarray:
    """向量化光伏交流并网出力系数（0..1）：Erbs 散射分解 + Hay-Davies 倾角 POA 转置 + Faiman 温升 + 逆变器容配比削峰。"""
    ghi = np.asarray(ghi_w_m2, dtype=float)
    ghi = np.where(np.isfinite(ghi), np.maximum(0.0, ghi), 0.0)
    n = len(ghi)
    if n == 0:
        return np.zeros(0, dtype=float)

    doy, local_hr = _parse_local_hour_and_doy(timestamps)
    lat_rad = math.radians(float(latitude))
    tilt_rad = math.radians(optimal_pv_tilt_deg(latitude, is_distributed=is_distributed))

    # 1) 太阳几何：赤纬角 delta、时差 EoT、真太阳时与时角 omega（东八区标准经度 120°E）
    b = 2.0 * math.pi * (doy - 1.0) / 365.0
    decl = (
        0.006918
        - 0.399912 * np.cos(b)
        + 0.070257 * np.sin(b)
        - 0.006758 * np.cos(2.0 * b)
        + 0.000907 * np.sin(2.0 * b)
        - 0.002697 * np.cos(3.0 * b)
        + 0.001480 * np.sin(3.0 * b)
    )
    eot_min = 229.18 * (
        0.000075
        + 0.001868 * np.cos(b)
        - 0.032077 * np.sin(b)
        - 0.014615 * np.cos(2.0 * b)
        - 0.040849 * np.sin(2.0 * b)
    )
    solar_time_h = local_hr + (4.0 * (float(longitude) - 120.0) + eot_min) / 60.0
    omega = np.radians(15.0 * (solar_time_h - 12.0))

    cos_z = np.sin(lat_rad) * np.sin(decl) + np.cos(lat_rad) * np.cos(decl) * np.cos(omega)
    # 朝正南倾斜面（方位角 0°）太阳入射角余弦
    cos_aoi = (
        np.sin(lat_rad - tilt_rad) * np.sin(decl)
        + np.cos(lat_rad - tilt_rad) * np.cos(decl) * np.cos(omega)
    )

    # 2) 地外水平辐射与 Erbs 散射分解（若有上游直接/散射辐射则直接使用）
    e0 = 1361.0 * (1.0 + 0.033 * np.cos(2.0 * math.pi * doy / 365.0))
    cos_z_eff = np.maximum(cos_z, 0.085)  # 限制低太阳高度角时几何放大因子发散
    daylit = (ghi > 1.0) & (cos_z > 0.02)

    if direct_radiation_w_m2 is not None and diffuse_radiation_w_m2 is not None:
        gh_dir = np.clip(np.asarray(direct_radiation_w_m2, dtype=float), 0.0, ghi)
        dhi = np.clip(np.asarray(diffuse_radiation_w_m2, dtype=float), 0.0, ghi)
    else:
        ghi_extra = np.maximum(1.0, e0 * cos_z_eff)
        kt = np.clip(ghi / ghi_extra, 0.0, 1.0)
        df = np.where(
            kt <= 0.22,
            1.0 - 0.09 * kt,
            np.where(
                kt <= 0.80,
                0.9511 - 0.1604 * kt + 4.388 * kt**2 - 16.638 * kt**3 + 12.336 * kt**4,
                0.165,
            ),
        )
        dhi = ghi * np.clip(df, 0.12, 1.0)
        gh_dir = np.maximum(0.0, ghi - dhi)

    # 3) Hay-Davies 倾角面辐射转置 (POA)
    rb = np.clip(np.maximum(0.0, cos_aoi) / cos_z_eff, 0.0, 3.2)
    dni = np.minimum(e0, gh_dir / cos_z_eff)
    ai = np.clip(dni / np.maximum(1.0, e0), 0.0, 1.0)
    poa_beam = gh_dir * rb
    poa_diff = dhi * (ai * rb + (1.0 - ai) * 0.5 * (1.0 + math.cos(tilt_rad)))
    poa_ground = ghi * float(albedo) * 0.5 * (1.0 - math.cos(tilt_rad))
    poa = np.where(daylit, np.clip(poa_beam + poa_diff + poa_ground, 0.0, 1300.0), 0.0)

    # 4) Faiman 组件电池温度与晶硅温度降额 (-0.38%/℃)
    t_amb = np.full(n, 20.0, dtype=float) if temperature_c is None else np.where(
        np.isfinite(temperature_c), np.asarray(temperature_c, dtype=float), 20.0
    )
    v10 = np.full(n, 2.5, dtype=float) if wind_10m_ms is None else np.where(
        np.isfinite(wind_10m_ms), np.maximum(0.5, np.asarray(wind_10m_ms, dtype=float)), 2.5
    )
    # 屋顶分布式组件背面散热较弱（u0 略低），电池温升更高
    u0 = 21.0 if is_distributed else 25.0
    u1 = 5.2 if is_distributed else 6.84
    t_cell = t_amb + poa / (u0 + u1 * v10)
    temp_factor = np.clip(1.0 - 0.0038 * (t_cell - 25.0), 0.72, 1.12)

    # 5) 系统综合效率 PR（含积灰/失配/线损/阴影/逆变器效率/ERA5晴空辐射正偏修正）与逆变器交流上限削峰
    #    注：中国场站目录容量（GEM/NEA）按组件标称直流容量（MWp）或等效装机登记，不能再额外乘以 >1 的容配比虚增，
    #    而是用 1/dc_ac_ratio 作为交流并网峰值上限（约 0.85–0.92）实现真实的午间逆变器削峰。
    ratio = (1.08 if is_distributed else 1.15) if dc_ac_ratio is None else float(dc_ac_ratio)
    pr = (0.64 if is_distributed else 0.69) if system_pr is None else float(system_pr)
    ac_ceiling = min(1.0, 1.0 / max(1.0, ratio))
    ac_cf = (poa / 1000.0) * temp_factor * pr
    return np.clip(ac_cf, 0.0, ac_ceiling)


def solar_cf_poa(
    ghi_w_m2: float | None,
    timestamp: str,
    latitude: float,
    longitude: float,
    *,
    temperature_c: float | None = 20.0,
    wind_10m_ms: float | None = 2.5,
    is_distributed: bool = False,
    dc_ac_ratio: float | None = None,
    system_pr: float | None = None,
) -> float | None:
    """单点光伏 POA 交流出力系数。"""
    if ghi_w_m2 is None:
        return None
    arr = solar_cf_poa_vec(
        np.array([ghi_w_m2], dtype=float),
        [timestamp],
        latitude,
        longitude,
        temperature_c=np.array([20.0 if temperature_c is None else temperature_c], dtype=float),
        wind_10m_ms=np.array([2.5 if wind_10m_ms is None else wind_10m_ms], dtype=float),
        is_distributed=is_distributed,
        dc_ac_ratio=dc_ac_ratio,
        system_pr=system_pr,
    )
    return float(arr[0]) if len(arr) else None


def clear_sky_ghi_vec(
    timestamps: Iterable[str],
    latitude: float,
    longitude: float,
    *,
    elevation_m: float = 0.0,
) -> np.ndarray:
    """向量化晴空理论水平总短波辐射 GHI (W/m²)：Ineichen-Perez 模型 + 海拔/季节水汽浑浊度 + 过去 1 小时 5 点积分。

    与 Open-Meteo `shortwave_radiation` 的前 1 小时均值时间口径完全对齐，可直接作为云衰减对照包络。
    """
    ts_list = list(timestamps)
    n = len(ts_list)
    if n == 0:
        return np.zeros(0, dtype=float)

    doy, mid_hr = _parse_local_hour_and_doy(ts_list)
    hr_end = mid_hr + 0.5  # 还原整点时刻，便于在 [t-1h, t] 上做 5 点中点积分

    lat_rad = math.radians(float(latitude))
    h = max(0.0, min(5500.0, float(elevation_m or 0.0)))
    fh1 = math.exp(-h / 8000.0)
    fh2 = math.exp(-h / 1250.0)
    cg1 = 5.09e-5 * h + 0.868
    cg2 = 3.92e-5 * h + 0.0387
    # 季节水汽 + 海拔 Linke 浑浊度（冬季干冷 ~2.0，夏季湿润 ~2.9，高海拔更洁净）
    tl_eff = np.clip(
        2.45 - 0.45 * np.cos(2.0 * math.pi * (doy - 15.0) / 365.0) - 0.00018 * min(h, 3500.0),
        1.6,
        3.6,
    )

    b = 2.0 * math.pi * (doy - 1.0) / 365.0
    decl = (
        0.006918
        - 0.399912 * np.cos(b)
        + 0.070257 * np.sin(b)
        - 0.006758 * np.cos(2.0 * b)
        + 0.000907 * np.sin(2.0 * b)
        - 0.002697 * np.cos(3.0 * b)
        + 0.001480 * np.sin(3.0 * b)
    )
    eot_min = 229.18 * (
        0.000075
        + 0.001868 * np.cos(b)
        - 0.032077 * np.sin(b)
        - 0.014615 * np.cos(2.0 * b)
        - 0.040849 * np.sin(2.0 * b)
    )
    e0 = 1361.0 * (1.0 + 0.033 * np.cos(2.0 * math.pi * doy / 365.0))

    acc = np.zeros(n, dtype=float)
    for offset in (0.1, 0.3, 0.5, 0.7, 0.9):
        local_hr = hr_end - offset
        solar_time_h = local_hr + (4.0 * (float(longitude) - 120.0) + eot_min) / 60.0
        omega = np.radians(15.0 * (solar_time_h - 12.0))
        cos_z = np.sin(lat_rad) * np.sin(decl) + np.cos(lat_rad) * np.cos(decl) * np.cos(omega)
        pos = cos_z > 0.005
        if np.any(pos):
            cz = cos_z[pos]
            zen_deg = np.degrees(np.arccos(np.clip(cz, 0.0, 1.0)))
            am = 1.0 / (cz + 0.50572 * np.power(np.maximum(0.5, 96.07995 - zen_deg), -1.6364))
            am_c = np.minimum(am, 38.0)
            val = (
                cg1
                * e0[pos]
                * cz
                * np.exp(-cg2 * am_c * (fh1 + fh2 * (tl_eff[pos] - 1.0)))
                * np.exp(0.01 * np.power(np.minimum(am_c, 10.0), 1.8))
            )
            acc[pos] += np.clip(val, 0.0, 1300.0)
    return acc / 5.0

