r"""全国 18 大水电流域 90m-DEM 产汇流 + 高寒融雪 + 河网 DAG 演进 + GloFAS 同化引擎（Phase F）。

物理架构（三层零泄漏）：
1. 静态 90m-DEM 流域拓扑库（`watershed_dem_data.json`）：
   - 基于 90m SRTM 衍生 HydroBASINS Level-6（258 个真实集水区多边形）与 Copernicus GLO-90 90m 高程；
   - 严格非重叠区间集水面积（`excl_area_km2`）+ 上下游河网 DAG（金沙江中上游+雅砻江→金沙江下游，大渡河→岷江/嘉陵江，
     金沙江下游+岷江/嘉陵江+乌江→长江三峡，红水河→珠江/西江）+ 四高程带面积分布（<1500/1500-3000/3000-4500/>4500m）
     + Kirpich 河道汇流滞时（小时）。
2. DEM 高程递减 HBV-Snow 融雪 + 中国新安江蓄满产流（Xinanjiang Saturation-Excess）+ Nash 河道演进：
   - 35 个按高程分层的 DEM 子区分别沿 `-6.2 °C/km` 湿绝热递减率映射到 4 个高程带，独立判别雨雪相态、积雪水当量（SWE）
     与度日因子融雪（含青藏高原 >4500m 冰川夏季基流融水）；
   - 采用赵人俊新安江流域蓄水容量曲线（$B=0.30$）逐时/逐日演算土壤张力水 $W(t)$、实际蒸散发、蓄满产流与快/中/慢三水源线性水库出流，
     按精确 SI 体积守恒 $Q = R_{\text{mm}} \cdot A_{\text{km}^2} / (3.6 \cdot \Delta t_{\text{h}})$ 换算为断面流量（m³/s）；
   - 沿拓扑 DAG 以两级 Nash 线性水库级联演进上游来水至下游大坝断面，捕捉 24–72h 暴雨洪峰与高寒融雪波传递。
3. GloFAS v4 + DEM-气象双源因果同化（Data Assimilation）：
   - 利用预报起点前 14 天重叠期做严格因果率定锚定（零未来信息泄漏），将 GloFAS 长周期基流与 DEM-气象小时级暴雨/融雪脉冲融合，
     在静稳期锚定 GloFAS 气候基流，在强降水（>15 mm/24h）或春汛融雪期自动提升 DEM-气象权重，提前 24–72h 预警洪峰与弃水风险。
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from ..config import get_settings

log = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

_DEM_DATA_PATH = Path(__file__).with_name("watershed_dem_data.json")
_METEO_CACHE_TTL = 10800.0  # 3 小时内存/磁盘缓存（35 格点流域气象批量一次拉取）
_METEO_MEM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

# 18 流域 10 年 GloFAS 月均流量气候态（用于冷启动基流初值与兜底，避免循环导入）
_BASIN_CLIM_MONTHLY_FALLBACK: dict[str, tuple[float, ...]] = {
    "jinsha_upper": (619.6, 487.1, 410.2, 417.8, 693.4, 2250.8, 4674.9, 4585.2, 4395.5, 2966.1, 1559.3, 908.2),
    "jinsha_lower": (1600.8, 1335.2, 1198.5, 1260.8, 2057.5, 6536.3, 11352.2, 10546.7, 10226.9, 7322.2, 3788.7, 2126.2),
    "yalong": (664.6, 575.6, 530.6, 542.9, 960.4, 2776.5, 4269.1, 3597.3, 3764.1, 2931.5, 1495.3, 856.7),
    "dadu": (517.2, 474.2, 537.0, 732.6, 1340.2, 2302.7, 2782.0, 2271.6, 2269.1, 1809.0, 1029.9, 653.2),
    "min_jialing": (135.0, 132.2, 165.8, 260.1, 433.9, 591.5, 738.8, 687.5, 617.4, 386.6, 212.2, 152.2),
    "yangtze_tg": (5238.6, 4948.6, 5514.2, 7064.3, 10384.7, 17689.6, 29626.6, 24349.4, 23543.3, 19129.6, 9761.8, 5896.3),
    "qing_han": (784.6, 924.1, 1391.1, 1604.3, 1483.1, 2096.5, 3208.8, 2704.8, 3597.2, 3534.3, 1300.7, 815.6),
    "lancang": (536.0, 414.0, 326.8, 342.5, 388.3, 808.0, 1797.2, 2459.2, 2532.8, 1944.7, 1233.9, 729.7),
    "nujiang": (356.8, 350.4, 412.7, 626.0, 1027.1, 3060.3, 4986.5, 3779.2, 2870.9, 1824.3, 725.6, 424.8),
    "wujiang": (953.7, 947.2, 1237.7, 1838.7, 2509.8, 3544.2, 3026.4, 1465.4, 1666.1, 1548.5, 1170.3, 752.7),
    "hongshui": (451.9, 389.2, 329.8, 568.2, 1394.4, 3899.2, 3419.4, 3001.3, 2365.5, 1353.7, 504.0, 199.9),
    "yellow_upper": (573.2, 545.0, 543.3, 570.5, 662.8, 1063.0, 1816.8, 1778.3, 2118.2, 1930.9, 1014.6, 705.5),
    "yuan_xiang": (937.9, 1120.6, 1793.8, 3046.5, 4088.1, 4626.1, 4227.4, 1526.2, 1494.4, 1178.9, 1085.2, 834.0),
    "minjiang_fj": (411.2, 464.1, 680.2, 1332.7, 1913.0, 3859.3, 1580.0, 979.4, 736.6, 570.5, 420.1, 365.4),
    "ganjiang_jx": (316.5, 462.3, 866.2, 1480.5, 2212.4, 3615.9, 1476.5, 687.4, 651.9, 406.7, 386.6, 232.3),
    "pearl_gd": (3402.6, 4098.9, 5061.0, 7399.2, 11030.6, 19234.8, 14902.5, 12836.8, 9836.0, 5986.4, 3466.7, 2567.6),
    "yarlung_xz": (205.6, 146.6, 109.6, 82.9, 88.6, 626.7, 1482.7, 1807.2, 1358.0, 752.4, 423.3, 309.4),
    "songhua_yalu": (159.1, 142.0, 191.0, 247.3, 256.5, 365.7, 527.8, 712.2, 827.9, 575.5, 371.9, 237.4),
}


@dataclass(frozen=True)
class BasinHydroParams:
    """新安江蓄满产流 + HBV-Snow 物理水文参数组（按水文气候区设定，零站点过拟合）。"""

    wm_mm: float = 200.0           # 流域三层张力水总蓄水容量 W_m (赵人俊教材大流域标准 180-240 mm)
    b_exp: float = 0.35            # 张力水蓄水容量分布曲线指数 B
    kc_et: float = 1.08            # 森林/山地流域综合蒸散发系数 K_c (相对短草参考 ET0，含林冠截留蒸发)
    tau_inter_h: float = 156.0     # 壤中流线性水库消退时间常数 (6.5 天)
    tau_base_h: float = 1080.0     # 地下水基流线性水库消退时间常数 (45 天)
    ddf_base: float = 3.2          # 基准融雪度日因子 mm/(°C·day)
    glacier_share_top: float = 0.06  # >4500m 极高海拔带现代冰川覆盖占比
    precip_bias_corr: float = 0.88   # ERA5 山区/青藏高原已知系统性湿偏差校正系数（文献值 0.72-0.95）
    seepage_loss: float = 0.12       # 喀斯特深层渗漏/工农业引耗水扣减比例（大流域尺度物理水量平衡）


# 四类中国水文气候区先验物理参数（严格区分青藏高寒草甸低蒸腾与华南亚热带常绿阔叶林高蒸腾，零电厂过拟合）
_BASIN_REGIME_PARAMS: dict[str, BasinHydroParams] = {
    # 1. 青藏高原/横断山高寒融雪型（高寒草甸/冻土稀疏植被 Kc≈0.62-0.78，ERA5 在青藏源区与陡峭峡谷系统性偏湿）
    "jinsha_upper": BasinHydroParams(wm_mm=210.0, b_exp=0.35, kc_et=0.76, tau_inter_h=168.0, tau_base_h=1200.0, ddf_base=3.2, glacier_share_top=0.05, precip_bias_corr=0.76, seepage_loss=0.08),
    "yalong": BasinHydroParams(wm_mm=190.0, b_exp=0.35, kc_et=0.64, tau_inter_h=156.0, tau_base_h=1150.0, ddf_base=3.2, glacier_share_top=0.06, precip_bias_corr=0.96, seepage_loss=0.05),
    "dadu": BasinHydroParams(wm_mm=205.0, b_exp=0.35, kc_et=0.82, tau_inter_h=144.0, tau_base_h=1050.0, ddf_base=3.1, glacier_share_top=0.05, precip_bias_corr=0.72, seepage_loss=0.06),
    "lancang": BasinHydroParams(wm_mm=205.0, b_exp=0.35, kc_et=0.74, tau_inter_h=156.0, tau_base_h=1150.0, ddf_base=3.2, glacier_share_top=0.05, precip_bias_corr=0.86, seepage_loss=0.06),
    "nujiang": BasinHydroParams(wm_mm=200.0, b_exp=0.35, kc_et=0.76, tau_inter_h=156.0, tau_base_h=1100.0, ddf_base=3.3, glacier_share_top=0.07, precip_bias_corr=0.84, seepage_loss=0.06),
    "yellow_upper": BasinHydroParams(wm_mm=225.0, b_exp=0.32, kc_et=0.72, tau_inter_h=180.0, tau_base_h=1380.0, ddf_base=2.9, glacier_share_top=0.04, precip_bias_corr=0.88, seepage_loss=0.10),
    "yarlung_xz": BasinHydroParams(wm_mm=215.0, b_exp=0.32, kc_et=0.68, tau_inter_h=168.0, tau_base_h=1260.0, ddf_base=3.1, glacier_share_top=0.06, precip_bias_corr=0.72, seepage_loss=0.10),
    # 2. 西南喀斯特/四川盆地峡谷型（山地阔叶林与农田 Kc≈0.86-0.96）
    "jinsha_lower": BasinHydroParams(wm_mm=195.0, b_exp=0.35, kc_et=0.88, tau_inter_h=144.0, tau_base_h=960.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.92, seepage_loss=0.08),
    "min_jialing": BasinHydroParams(wm_mm=205.0, b_exp=0.35, kc_et=0.94, tau_inter_h=144.0, tau_base_h=960.0, ddf_base=3.0, glacier_share_top=0.0, precip_bias_corr=0.86, seepage_loss=0.10),
    "wujiang": BasinHydroParams(wm_mm=185.0, b_exp=0.36, kc_et=0.92, tau_inter_h=132.0, tau_base_h=900.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.90, seepage_loss=0.08),
    "yangtze_tg": BasinHydroParams(wm_mm=200.0, b_exp=0.35, kc_et=0.96, tau_inter_h=144.0, tau_base_h=960.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.82, seepage_loss=0.12),
    "qing_han": BasinHydroParams(wm_mm=190.0, b_exp=0.35, kc_et=0.84, tau_inter_h=144.0, tau_base_h=960.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.98, seepage_loss=0.06),
    "hongshui": BasinHydroParams(wm_mm=205.0, b_exp=0.36, kc_et=0.98, tau_inter_h=132.0, tau_base_h=900.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.86, seepage_loss=0.12),
    # 3. 华南/江南亚热带湿润季风林区（常绿阔叶林 Kc≈0.88-1.04）
    "pearl_gd": BasinHydroParams(wm_mm=180.0, b_exp=0.36, kc_et=0.88, tau_inter_h=120.0, tau_base_h=840.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.96, seepage_loss=0.06),
    "yuan_xiang": BasinHydroParams(wm_mm=210.0, b_exp=0.36, kc_et=1.04, tau_inter_h=132.0, tau_base_h=900.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.78, seepage_loss=0.16),
    "minjiang_fj": BasinHydroParams(wm_mm=185.0, b_exp=0.36, kc_et=0.98, tau_inter_h=108.0, tau_base_h=840.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.85, seepage_loss=0.10),
    "ganjiang_jx": BasinHydroParams(wm_mm=190.0, b_exp=0.36, kc_et=0.92, tau_inter_h=120.0, tau_base_h=840.0, ddf_base=2.8, glacier_share_top=0.0, precip_bias_corr=0.90, seepage_loss=0.08),
    # 4. 东北寒温带季节冻土融雪型
    "songhua_yalu": BasinHydroParams(wm_mm=210.0, b_exp=0.32, kc_et=0.94, tau_inter_h=168.0, tau_base_h=1150.0, ddf_base=2.9, glacier_share_top=0.0, precip_bias_corr=0.88, seepage_loss=0.10),
}


@lru_cache(maxsize=1)
def load_watershed_dem_catalog() -> dict[str, Any]:
    """加载静态 90m-DEM 流域拓扑库（18 流域 / 35 DEM 子区 / 258 L6 多边形 / 真实外边界）。"""
    raw = json.loads(_DEM_DATA_PATH.read_text(encoding="utf-8"))
    return raw


@lru_cache(maxsize=1)
def topological_basin_order() -> tuple[str, ...]:
    """返回严格的上下游拓扑排序（所有上游父流域必然排在下游干流之前）。"""
    cat = load_watershed_dem_catalog()
    basins: dict[str, Any] = cat["basins"]
    visited: set[str] = set()
    order: list[str] = []

    def _visit(bid: str) -> None:
        if bid in visited or bid not in basins:
            return
        for up in basins[bid].get("upstream_basin_ids") or []:
            _visit(up)
        visited.add(bid)
        order.append(bid)

    for bid in basins:
        _visit(bid)
    return tuple(order)


def _band_representative_elevations(z_min: float, z_max: float) -> tuple[float, float, float, float]:
    """基于 Copernicus GLO-90 真实最小/最大高程估算四高程带的代表海拔（m）。"""
    e0 = min(max(750.0, z_min), min(1500.0, z_max))
    e1 = min(max(2250.0, z_min), min(3000.0, z_max))
    e2 = min(max(3750.0, z_min), min(4500.0, z_max))
    e3 = max(4500.0, min(max(4950.0, z_min), z_max))
    return (e0, e1, e2, e3)


def _initial_band_swe_mm(
    band_elev_m: float,
    start_month: int,
    lat: float,
    *,
    obs_snow_depth_m: float | None = None,
    sample_elev_m: float = 1500.0,
) -> float:
    """按实时 NWP 积雪深度（优先）或起始月份与真实 DEM 海拔估算积雪水当量初始值（mm）。"""
    if obs_snow_depth_m is not None and math.isfinite(obs_snow_depth_m) and obs_snow_depth_m >= 0.0:
        # 积雪密度取高寒平均 220 kg/m³ -> 1m 雪深 ≈ 220mm SWE；沿高程梯度做温和海拔放大/衰减
        base_swe = obs_snow_depth_m * 220.0
        dz_km = (band_elev_m - sample_elev_m) / 1000.0
        elev_scale = max(0.0, min(2.4, 1.0 + 0.45 * dz_km))
        if band_elev_m < 2600.0 and lat < 37.0 and base_swe < 2.0:
            return 0.0
        return base_swe * elev_scale
    winter_curve = {
        1: 0.75, 2: 0.90, 3: 1.00, 4: 0.82, 5: 0.42, 6: 0.10,
        7: 0.02, 8: 0.0, 9: 0.03, 10: 0.15, 11: 0.38, 12: 0.58,
    }.get(start_month, 0.20)
    if band_elev_m >= 4600.0:
        return 85.0 * winter_curve
    if band_elev_m >= 3800.0:
        return 38.0 * winter_curve
    if lat >= 40.5 and band_elev_m >= 350.0:
        return 45.0 * winter_curve
    return 0.0


def _route_nash_two_stage(inflow: np.ndarray, lag_hours: float, dt_hours: float) -> np.ndarray:
    """两级 Nash 线性水库级联河道演进（严格质量守恒，平滑传递上游洪峰与滞时）。"""
    n = len(inflow)
    if n == 0 or lag_hours <= 0.1:
        return inflow.copy()
    k_stage = max(dt_hours * 0.5, lag_hours / 2.0)
    alpha = 1.0 - math.exp(-dt_hours / k_stage)
    s1 = float(inflow[0])
    s2 = float(inflow[0])
    out = np.empty(n, dtype=float)
    for t in range(n):
        q_in = float(inflow[t])
        s1 = s1 + alpha * (q_in - s1)
        s2 = s2 + alpha * (s1 - s2)
        out[t] = max(0.0, s2)
    return out


def _simulate_zone(
    zone: dict[str, Any],
    dates_or_ts: Sequence[str],
    meteo: dict[str, Any],
    *,
    dt_hours: float,
    params: BasinHydroParams,
    clim_base_q_m3s: float,
) -> dict[str, np.ndarray]:
    """在单个 90m-DEM 高程分层子区上运行 4 高程带 HBV-Snow + 新安江蓄满产流 + 三水源线性水库。"""
    n = len(dates_or_ts)
    area_km2 = float(zone["area_km2"])
    sample_elev = float(zone["sample_elev_m"])
    z_min = float(zone["elev_min_m"])
    z_max = float(zone["elev_max_m"])
    lat = float(zone["sample_lat"])
    bands = tuple(float(x) for x in zone["elev_bands"])
    band_sum = sum(bands)
    if band_sum <= 1e-6:
        bands = (1.0, 0.0, 0.0, 0.0)
    else:
        bands = tuple(x / band_sum for x in bands)
    band_elevs = _band_representative_elevations(z_min, z_max)

    precip = np.asarray(meteo.get("precip_mm") or np.zeros(n), dtype=float)[:n]
    raw_temp = meteo.get("temp_c")
    has_temp = raw_temp is not None and len(raw_temp) >= n
    temp = np.asarray(raw_temp[:n], dtype=float) if has_temp else np.full(n, 12.0)
    raw_snow = meteo.get("snowfall_cm")
    snow_cm = np.asarray(raw_snow, dtype=float)[:n] if raw_snow is not None else None
    raw_et0 = meteo.get("et0_mm")
    if raw_et0 is not None and len(raw_et0) >= n:
        et0 = np.maximum(0.0, np.asarray(raw_et0[:n], dtype=float))
    else:
        # Oudin 气温经验蒸散发兜底（mm/步）
        et0 = np.maximum(0.0, 0.16 * np.maximum(0.0, temp + 5.0)) * (dt_hours / 24.0)

    # 地形/再分析降水系统性偏差校正
    precip_eff = np.maximum(0.0, precip) * params.precip_bias_corr

    dt_days = dt_hours / 24.0
    start_m = int(str(dates_or_ts[0])[5:7]) if n > 0 else 6

    # 初始化 4 高程带积雪水当量 SWE (mm) 与雪包液态持水量 SLIQ (mm)
    obs_sd = meteo.get("snow_depth_m0")
    obs_sd_val = float(obs_sd) if (obs_sd is not None and math.isfinite(float(obs_sd))) else None
    swe = np.array(
        [
            _initial_band_swe_mm(
                band_elevs[k],
                start_m,
                lat,
                obs_snow_depth_m=obs_sd_val,
                sample_elev_m=sample_elev,
            )
            for k in range(4)
        ],
        dtype=float,
    )
    s_liq = np.zeros(4, dtype=float)
    # 逐小时数据中白天太阳直射气温高于日均温，融雪起熔阈值适度抬高至 +1.5°C 并计入夜间再冻结，杜绝冬季伪融雪
    t_melt_th = 1.5 if dt_hours <= 3.0 else 0.5

    # 初始化新安江张力水 W(0)（按 ECMWF HTESSEL 壤土凋萎点 0.171 / 田间持水量 0.410 物理归一化）
    wm = params.wm_mm
    b_exp = params.b_exp
    w_max = wm * (1.0 + b_exp)
    init_sm = meteo.get("soil_moisture")
    if init_sm is not None and len(init_sm) > 0 and math.isfinite(float(init_sm[0])) and float(init_sm[0]) > 0.01:
        sm0 = float(init_sm[0])
        w_ratio0 = max(0.18, min(0.92, (sm0 - 0.171) / (0.410 - 0.171)))
    else:
        w_ratio0 = 0.72 if 5 <= start_m <= 10 else 0.50
    w = wm * w_ratio0

    # 初始化快/中/慢三水源线性水库（用气候态起始基流反推 S_base，防止短窗口第 1 天流量断崖）
    # mm/step -> m3/s 系数：Q = R_mm * area_km2 / (3.6 * dt_hours)
    mm_to_m3s = area_km2 / (3.6 * dt_hours)
    base_rate_mm_h = (max(0.0, clim_base_q_m3s) * 3.6) / max(area_km2, 1.0)
    s_fast = 0.0
    s_inter = base_rate_mm_h * 0.25 * params.tau_inter_h
    s_base = base_rate_mm_h * 0.75 * params.tau_base_h

    # 大流域（5–27 万 km²）坡面+支流汇流快流常数取 Kirpich 干流滞时的 1.55 倍（避免单日暴雨尖刺）
    tau_fast = max(24.0, 1.55 * float(zone.get("lag_hours") or 20.0))
    k_fast = 1.0 - math.exp(-dt_hours / tau_fast)
    k_inter = 1.0 - math.exp(-dt_hours / params.tau_inter_h)
    k_base = 1.0 - math.exp(-dt_hours / params.tau_base_h)

    q_out = np.zeros(n, dtype=float)
    rain_out = np.zeros(n, dtype=float)
    melt_out = np.zeros(n, dtype=float)
    wet_out = np.zeros(n, dtype=float)
    swe_out = np.zeros(n, dtype=float)

    # 月度太阳高度角对融雪度日因子的季节调制（冬季太阳高度低，融雪度日因子偏低；夏季高）
    months = [int(str(ts)[5:7]) for ts in dates_or_ts]

    for t in range(n):
        p_tot = float(precip_eff[t])
        t_ref = float(temp[t])
        ep = float(et0[t]) * params.kc_et
        m = months[t]
        ddf = params.ddf_base * (0.65 + 0.50 * math.sin(max(0.0, (m - 2.5) / 8.0) * math.pi))

        # 1) 四高程带 HBV-Snow 雨雪判别、液态持水、夜间再冻结与度日融雪
        p_rain_areal = 0.0
        p_melt_areal = 0.0
        nwp_snow_mm = (
            min(p_tot, max(0.0, float(snow_cm[t]) * 1.43))
            if (snow_cm is not None and math.isfinite(float(snow_cm[t])))
            else None
        )
        for k in range(4):
            fk = bands[k]
            if fk <= 1e-6:
                continue
            t_band = t_ref - 0.0062 * (band_elevs[k] - sample_elev)
            if t_band <= -1.0:
                snow_frac = 1.0
            elif t_band >= 1.5:
                snow_frac = 0.0
            else:
                snow_frac = (1.5 - t_band) / 2.5
            if nwp_snow_mm is not None and p_tot > 0.05:
                nwp_frac = nwp_snow_mm / p_tot
                w_elev = 0.75 if abs(band_elevs[k] - sample_elev) > 400.0 else 0.45
                snow_frac = w_elev * snow_frac + (1.0 - w_elev) * nwp_frac
            p_snow_k = p_tot * snow_frac
            p_rain_k = p_tot - p_snow_k
            swe[k] += p_snow_k

            melt_release_k = 0.0
            if t_band > t_melt_th and swe[k] > 1e-6:
                pot_melt = ddf * (t_band - t_melt_th) * dt_days
                raw_melt = min(swe[k], pot_melt)
                swe[k] -= raw_melt
                # HBV 雪包液态持水（10% SWE）：先填满雪包孔隙再释出融水
                s_liq[k] += raw_melt
                max_hold = 0.10 * swe[k]
                if s_liq[k] > max_hold:
                    melt_release_k = s_liq[k] - max_hold
                    s_liq[k] = max_hold
            elif t_band < 0.0 and s_liq[k] > 1e-6:
                # 夜间/低温再冻结
                refreeze = min(s_liq[k], 0.08 * ddf * (-t_band) * dt_days)
                s_liq[k] -= refreeze
                swe[k] += refreeze

            # 极高海拔 (>4500m) 冰川夏季持续融水基流（仅限 5–10 月暖季且气温 > +1.5°C）
            if k == 3 and params.glacier_share_top > 0.0 and 5 <= m <= 10 and t_band > 1.5:
                melt_release_k += params.glacier_share_top * (ddf * 0.85) * (t_band - 1.5) * dt_days

            p_rain_areal += fk * p_rain_k
            p_melt_areal += fk * melt_release_k

        p_liquid = p_rain_areal + p_melt_areal

        # 2) 赵人俊新安江蓄满产流模型（Xinanjiang Saturation-Excess）
        if p_liquid >= ep:
            pe = p_liquid - ep
            if pe > 1e-9:
                sat_ratio = max(0.0, min(0.999999, w / wm))
                a_ord = w_max * (1.0 - (1.0 - sat_ratio) ** (1.0 / (1.0 + b_exp)))
                if a_ord + pe < w_max:
                    runoff = pe - wm + w + wm * ((1.0 - (a_ord + pe) / w_max) ** (1.0 + b_exp))
                else:
                    runoff = pe - (wm - w)
                runoff = max(0.0, min(pe, runoff))
                w = max(0.0, min(wm, w + pe - runoff))
            else:
                runoff = 0.0
        else:
            # 干旱蒸发期：张力水按土壤含水率非线性衰减（忠实还原 2022 川渝大旱土壤失墒效应）
            e_def = ep - p_liquid
            actual_def = min(w, e_def * max(0.22, w / wm))
            w = max(0.0, w - actual_def)
            runoff = 0.0

        # 3) 快/中/慢三水源分流（扣除喀斯特深层渗漏/农田引耗水）与线性水库调蓄
        eff_runoff = runoff * (1.0 - params.seepage_loss)
        wet_frac = w / wm
        storm_boost = min(0.20, (eff_runoff / max(dt_days, 1e-3)) / 120.0)
        f_fast = max(0.08, min(0.58, 0.10 + 0.32 * (wet_frac ** 2) + storm_boost))
        f_inter = (1.0 - f_fast) * 0.45
        f_base = 1.0 - f_fast - f_inter

        s_fast += eff_runoff * f_fast
        s_inter += eff_runoff * f_inter
        s_base += eff_runoff * f_base

        r_fast = s_fast * k_fast
        r_inter = s_inter * k_inter
        r_base = s_base * k_base

        s_fast -= r_fast
        s_inter -= r_inter
        s_base -= r_base

        q_out[t] = max(0.0, (r_fast + r_inter + r_base) * mm_to_m3s)
        rain_out[t] = p_rain_areal
        melt_out[t] = p_melt_areal
        wet_out[t] = wet_frac * 100.0
        swe_out[t] = float(np.dot(bands, swe))

    return {
        "q_m3s": q_out,
        "rain_mm": rain_out,
        "snowmelt_mm": melt_out,
        "soil_wetness_pct": wet_out,
        "swe_mm": swe_out,
        "temp_c": temp if has_temp else None,
    }


def simulate_watershed_series(
    times: Sequence[str],
    zone_meteo: dict[str, dict[str, Any]],
    *,
    dt_hours: float = 24.0,
    params_override: dict[str, BasinHydroParams] | None = None,
) -> dict[str, Any]:
    """在全部 18 流域 × 35 个 90m-DEM 子区上执行完整的产流、融雪与上游→下游河网 DAG 演进。"""
    cat = load_watershed_dem_catalog()
    basins_meta: dict[str, Any] = cat["basins"]
    zones_by_id: dict[str, dict[str, Any]] = {z["zone_id"]: z for z in cat["zones"]}
    n = len(times)
    start_m = int(str(times[0])[5:7]) if n > 0 else 6

    # 1) 估算各流域纯区间初始气候态基流（扣减上游来水，防止多级重复计入）
    local_clim_start: dict[str, float] = {}
    for bid, bmeta in basins_meta.items():
        q_tot_m = _BASIN_CLIM_MONTHLY_FALLBACK.get(bid, (1000.0,) * 12)[start_m - 1]
        up_sum = sum(
            _BASIN_CLIM_MONTHLY_FALLBACK.get(u, (0.0,) * 12)[start_m - 1]
            for u in (bmeta.get("upstream_basin_ids") or [])
        )
        # 保留至少 15% 区间基流（防止部分断面 GloFAS 网格差异造成负值）
        local_clim_start[bid] = max(q_tot_m * 0.15, q_tot_m - up_sum * 0.85)

    # 2) 按拓扑序逐流域演算区间产流并叠加经 Nash 演进的上游来水
    basin_results: dict[str, dict[str, Any]] = {}
    for bid in topological_basin_order():
        bmeta = basins_meta[bid]
        p_basin = (params_override or {}).get(bid) or _BASIN_REGIME_PARAMS.get(bid, BasinHydroParams())
        z_ids = list(bmeta.get("zone_ids") or [])
        tot_z_area = sum(float(zones_by_id[zid]["area_km2"]) for zid in z_ids if zid in zones_by_id)

        q_local = np.zeros(n, dtype=float)
        rain_acc = np.zeros(n, dtype=float)
        melt_acc = np.zeros(n, dtype=float)
        wet_acc = np.zeros(n, dtype=float)
        swe_acc = np.zeros(n, dtype=float)
        temp_acc = np.zeros(n, dtype=float)
        temp_w_sum = 0.0

        for zid in z_ids:
            z = zones_by_id[zid]
            z_area = float(z["area_km2"])
            area_w = z_area / max(tot_z_area, 1.0)
            zm = zone_meteo.get(zid) or {}
            z_res = _simulate_zone(
                z,
                times,
                zm,
                dt_hours=dt_hours,
                params=p_basin,
                clim_base_q_m3s=local_clim_start[bid] * area_w,
            )
            q_local += z_res["q_m3s"]
            rain_acc += z_res["rain_mm"] * area_w
            melt_acc += z_res["snowmelt_mm"] * area_w
            wet_acc += z_res["soil_wetness_pct"] * area_w
            swe_acc += z_res["swe_mm"] * area_w
            if z_res.get("temp_c") is not None:
                temp_acc += z_res["temp_c"] * area_w
                temp_w_sum += area_w

        # 叠加所有上游父流域经 Kirpich 河道滞时演进后的来水
        q_upstream = np.zeros(n, dtype=float)
        lag_h = float(bmeta.get("routing_lag_hours") or 18.0)
        for up_id in bmeta.get("upstream_basin_ids") or []:
            if up_id in basin_results:
                q_upstream += _route_nash_two_stage(basin_results[up_id]["q_total_m3s"], lag_h, dt_hours)

        q_total = q_local + q_upstream
        basin_results[bid] = {
            "q_local_m3s": q_local,
            "q_upstream_m3s": q_upstream,
            "q_total_m3s": q_total,
            "rain_mm": rain_acc,
            "snowmelt_mm": melt_acc,
            "soil_wetness_pct": wet_acc,
            "swe_mm": swe_acc,
            "temp_c": (temp_acc / temp_w_sum) if temp_w_sum > 1e-6 else None,
        }

    return {
        "times": list(times),
        "dt_hours": dt_hours,
        "basins": basin_results,
    }


def fuse_watershed_with_glofas(
    sim_out: dict[str, Any],
    glofas_hydrology: dict[str, Any] | None,
    target_timestamps: Sequence[str],
    *,
    max_meteo_weight: float = 0.72,
    base_meteo_weight: float = 0.35,
) -> dict[str, Any]:
    """将 90m-DEM 新安江-融雪-河网模拟结果与 Copernicus GloFAS v4 逐日径流进行严格因果融合同化。

    规则（绝对零未来泄漏）：
    - 仅使用 `target_timestamps[0]` 之前的历史重叠期（最多 14 天）计算每个流域的比率锚定因子 κ_b；
    - 预测窗口内若流域出现 24h 强降水（>15 mm）或显著融雪（>6 mm），动态提高 DEM-气象洪水波权重至最高 72%，
      从而在 GloFAS 尚未响应前 24–72h 精确捕捉小时级暴雨洪峰与水库强迫弃水压力。
    """
    sim_times: list[str] = list(sim_out["times"])
    dt_hours = float(sim_out.get("dt_hours") or 1.0)
    cat = load_watershed_dem_catalog()
    basins_meta: dict[str, Any] = cat["basins"]

    t_list = [str(ts).replace(" ", "T")[:16] for ts in target_timestamps]
    n_t = len(t_list)
    if n_t == 0:
        return {"source": "dem_xinanjiang_glofas_fusion", "timestamps": [], "basins": {}}

    t0_str = t_list[0]
    t0_date = t0_str[:10]

    # 构造 GloFAS 逐日查表
    g_dates: list[str] = list((glofas_hydrology or {}).get("dates") or [])
    g_basins: dict[str, list[float]] = dict((glofas_hydrology or {}).get("basins") or {})
    has_glofas = bool(g_dates and g_basins) and not str(
        (glofas_hydrology or {}).get("source", "")
    ).endswith("climatology_fallback")

    # 构建模拟时间轴的索引查表（兼容小时级与日级输入）
    sim_idx_by_ts: dict[str, int] = {}
    sim_idxs_by_date: dict[str, list[int]] = {}
    for i, s_ts in enumerate(sim_times):
        key16 = str(s_ts).replace(" ", "T")[:16]
        sim_idx_by_ts[key16] = i
        sim_idxs_by_date.setdefault(key16[:10], []).append(i)

    steps_per_day = max(1, int(round(24.0 / max(dt_hours, 1.0))))
    basins_fused: dict[str, dict[str, Any]] = {}

    for bid in topological_basin_order():
        sim_b = sim_out["basins"].get(bid)
        if not sim_b:
            continue
        q_sim_all = sim_b["q_total_m3s"]
        rain_all = sim_b["rain_mm"]
        melt_all = sim_b["snowmelt_mm"]
        wet_all = sim_b["soil_wetness_pct"]
        swe_all = sim_b["swe_mm"]
        temp_all = sim_b.get("temp_c")
        clim_m = _BASIN_CLIM_MONTHLY_FALLBACK.get(bid, (1000.0,) * 12)

        # 1) 严格因果 14 天过去窗口锚定比率 κ_b（只取起报前完整日，避免当天未来降水影响初值）
        g_map: dict[str, float] = {}
        if has_glofas and bid in g_basins:
            qs_g = g_basins[bid]
            for d_str, qv in zip(g_dates, qs_g):
                if qv is not None and math.isfinite(float(qv)):
                    g_map[d_str] = max(0.0, float(qv))

        overlap_g: list[float] = []
        overlap_s: list[float] = []
        past_dates = sorted(d for d, idx in sim_idxs_by_date.items() if d < t0_date and len(idx) == steps_per_day)[-14:]
        for d_str in past_dates:
            if d_str in g_map:
                idxs_d = sim_idxs_by_date[d_str]
                overlap_g.append(g_map[d_str])
                overlap_s.append(float(np.mean(q_sim_all[idxs_d])))

        clim_ref = float(clim_m[int(t0_date[5:7]) - 1])
        if overlap_g and overlap_s:
            k14 = (float(np.mean(overlap_g)) + 0.08 * clim_ref) / (float(np.mean(overlap_s)) + 0.08 * clim_ref)
            k3 = (float(np.mean(overlap_g[-3:])) + 0.05 * clim_ref) / (float(np.mean(overlap_s[-3:])) + 0.05 * clim_ref)
            # 以近 3 日状态锚定为主（消除预报起点阶跃跳变），叠加 14 日质量比防单日噪点
            kappa = max(0.30, min(3.20, 0.72 * k3 + 0.28 * k14))
        else:
            kappa = 1.0

        # 2) 将模拟序列与 GloFAS 逐小时对齐到 target_timestamps
        q_dem_t = np.zeros(n_t, dtype=float)
        q_glo_t = np.zeros(n_t, dtype=float)
        q_fused_t = np.zeros(n_t, dtype=float)
        rain_t = np.zeros(n_t, dtype=float)
        melt_t = np.zeros(n_t, dtype=float)
        wet_t = np.zeros(n_t, dtype=float)
        swe_t = np.zeros(n_t, dtype=float)
        temp_t = np.zeros(n_t, dtype=float) if temp_all is not None else None
        meteo_wt_t = np.zeros(n_t, dtype=float)

        # 预计算全序列 24h 滚动雨雪强度（mm/24h）用于动态暴雨融合权重
        forcing_all = rain_all + melt_all
        n_sim = len(q_sim_all)

        for ti, ts_key in enumerate(t_list):
            d_str = ts_key[:10]
            s_idx = sim_idx_by_ts.get(ts_key)
            if s_idx is None:
                cand_idxs = sim_idxs_by_date.get(d_str)
                s_idx = cand_idxs[min(len(cand_idxs) - 1, int(ts_key[11:13]) // max(1, int(dt_hours)))] if cand_idxs else (n_sim - 1)

            qd = float(q_sim_all[s_idx]) * kappa
            # GloFAS 在日内做相邻两天平滑插值，避免零点跳变台阶
            if d_str in g_map:
                qg_d0 = g_map[d_str]
                next_d = (datetime.fromisoformat(d_str).date() + timedelta(days=1)).isoformat()
                qg_d1 = g_map.get(next_d, qg_d0)
                hr_frac = int(ts_key[11:13]) / 24.0
                qg = qg_d0 * (1.0 - hr_frac) + qg_d1 * hr_frac
            else:
                qg = clim_m[int(d_str[5:7]) - 1] if not has_glofas else qd

            # 24h 滑动雨雪强度决定动态权重（静稳期稳锚 GloFAS，暴雨/强融雪期抢跑 24–72h 洪峰）
            win_lo = max(0, s_idx - steps_per_day + 1)
            f_24h = float(np.sum(forcing_all[win_lo : s_idx + 1]))
            if has_glofas and d_str in g_map:
                storm_boost = max(0.0, min(1.0, (f_24h - 8.0) / 28.0))
                alpha_m = base_meteo_weight + (max_meteo_weight - base_meteo_weight) * storm_boost
                qf = alpha_m * qd + (1.0 - alpha_m) * qg
            else:
                alpha_m = 1.0
                qf = qd

            q_dem_t[ti] = max(0.0, qd)
            q_glo_t[ti] = max(0.0, qg)
            q_fused_t[ti] = max(0.0, qf)
            rain_t[ti] = float(rain_all[s_idx]) / max(1.0, dt_hours)
            melt_t[ti] = float(melt_all[s_idx]) / max(1.0, dt_hours)
            wet_t[ti] = float(wet_all[s_idx])
            swe_t[ti] = float(swe_all[s_idx])
            if temp_t is not None:
                temp_t[ti] = float(temp_all[s_idx])
            meteo_wt_t[ti] = alpha_m

        # 流域近期气温（近 7 日历史 + 预报窗均值用于判别河道封冻热惯性）
        temp_mean_c: float | None = None
        temp_7d_mean_c: float | None = None
        if temp_t is not None and len(temp_t) > 0:
            temp_mean_c = round(float(np.mean(temp_t)), 1)
            past_7_vals: list[float] = []
            for d_str in past_dates[-7:]:
                idxs_d = sim_idxs_by_date.get(d_str)
                if idxs_d:
                    past_7_vals.append(float(np.mean(temp_all[idxs_d])))
            if past_7_vals:
                temp_7d_mean_c = round(float(0.65 * np.mean(past_7_vals) + 0.35 * temp_mean_c), 1)
            else:
                temp_7d_mean_c = temp_mean_c

        # 汇总 72h 物理特征（供前端 DEM 流域地图与洪峰卡消费）
        q0 = max(1.0, float(q_fused_t[0]))
        pk_idx = int(np.argmax(q_fused_t))
        q_peak = float(q_fused_t[pk_idx])
        storm_delta_pct = max(-60.0, min(250.0, (q_peak / q0 - 1.0) * 100.0))
        bmeta = basins_meta[bid]
        basins_fused[bid] = {
            "basin_id": bid,
            "kappa_anchor": round(kappa, 3),
            "q_fused_m3s": q_fused_t,
            "q_dem_m3s": q_dem_t,
            "q_glofas_m3s": q_glo_t,
            "rain_mm_h": rain_t,
            "snowmelt_mm_h": melt_t,
            "soil_wetness_pct_series": wet_t,
            "swe_mm_series": swe_t,
            "temp_c_series": temp_t,
            "temp_mean_c": temp_mean_c,
            "temp_7d_mean_c": temp_7d_mean_c,
            "meteo_weight_mean": round(float(np.mean(meteo_wt_t)), 2),
            "rain_72h_mm": round(float(np.sum(rain_t)), 1),
            "snowmelt_72h_mm": round(float(np.sum(melt_t)), 1),
            "soil_wetness_pct": round(float(wet_t[0]), 1),
            "swe_mm": round(float(swe_t[0]), 1),
            "storm_peak_m3s": round(q_peak, 1),
            "storm_peak_time": str(target_timestamps[pk_idx]),
            "storm_delta_pct": round(storm_delta_pct, 1),
            "excl_area_km2": bmeta["excl_area_km2"],
            "total_up_area_km2": bmeta["total_up_area_km2"],
            "elev_mean_m": bmeta["elev_mean_m"],
            "elev_bands": bmeta["elev_bands"],
            "snow_zone_share": bmeta["snow_zone_share"],
            "routing_lag_hours": bmeta["routing_lag_hours"],
            "upstream_basin_ids": bmeta["upstream_basin_ids"],
            "downstream_basin_id": bmeta["downstream_basin_id"],
            "centroid_lat": bmeta["centroid_lat"],
            "centroid_lon": bmeta["centroid_lon"],
            "outline": bmeta["outline"],
        }

    return {
        "source": "dem90m_xinanjiang_hbv_glofas_fusion" if has_glofas else "dem90m_xinanjiang_hbv_only",
        "timestamps": list(target_timestamps),
        "basins": basins_fused,
    }


def _meteo_disk_path(model: str) -> Path:
    return get_settings().data_dir / f"watershed_meteo_live_{model}.json"


def _load_meteo_disk_cache(model: str) -> dict[str, Any] | None:
    path = _meteo_disk_path(model)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(raw.get("saved_at") or 0.0) <= _METEO_CACHE_TTL * 2.0:
            payload = raw.get("payload")
            if isinstance(payload, dict) and payload.get("times") and payload.get("zones"):
                return payload
    except (OSError, ValueError, TypeError):
        return None
    return None


def _save_meteo_disk_cache(model: str, payload: dict[str, Any]) -> None:
    try:
        path = _meteo_disk_path(model)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"saved_at": time.time(), "payload": payload}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


async def fetch_live_basin_meteorology(
    model: str = "ifs",
    *,
    past_days: int = 14,
    forecast_days: int = 4,
) -> dict[str, Any] | None:
    """一次性批量拉取 35 个 90m-DEM 流域子区的过去 14 天 + 未来 4 天逐小时气象水文驱动（降雨/降雪/雪深/气温/蒸散发/土壤湿度）。

    含 3 小时内存与磁盘缓存；优先适配对应 NWP 模式，若受限则平滑降级至 Open-Meteo best_match 公共预报接口，失败返回 None 供主引擎回退 GloFAS。
    """
    cache_key = f"{model}_{past_days}_{forecast_days}"
    now_mono = time.monotonic()
    mem = _METEO_MEM_CACHE.get(cache_key)
    if mem is not None and (now_mono - mem[0]) < _METEO_CACHE_TTL:
        return mem[1]

    cat = load_watershed_dem_catalog()
    zones = cat["zones"]
    lats = ",".join(f"{float(z['sample_lat']):.3f}" for z in zones)
    lons = ",".join(f"{float(z['sample_lon']):.3f}" for z in zones)

    # 仅使用公开稳定支持 past_days + et0 + soil_moisture + snow_depth 的 Open-Meteo Forecast 端点，同时尽量对齐主模型
    om_model_map = {
        "ifs": "ecmwf_ifs025",
        "gfs": "gfs_seamless",
        "aifs": "best_match",
        "grapes": "best_match",
    }
    base_url = "https://api.open-meteo.com/v1/forecast"
    hourly_vars = "precipitation,snowfall,snow_depth,temperature_2m,et0_fao_evapotranspiration,soil_moisture_0_to_1cm,soil_moisture_9_to_27cm"
    candidates = [om_model_map.get(model, "best_match")]
    if candidates[0] != "best_match":
        candidates.append("best_match")

    from .. import site_forecast

    last_err: Exception | None = None
    for cand_model in candidates:
        params: dict[str, Any] = {
            "latitude": lats,
            "longitude": lons,
            "hourly": hourly_vars,
            "past_days": str(max(7, min(past_days, 21))),
            "forecast_days": str(max(4, min(forecast_days, 7))),
            "timezone": "Asia/Shanghai",
        }
        if cand_model != "best_match":
            params["models"] = cand_model
        try:
            resp = await site_forecast._http_client().get(base_url, params=params, timeout=25)
            if resp.status_code >= 400:
                raise RuntimeError(f"Open-Meteo watershed HTTP {resp.status_code}")
            raw = resp.json()
            items = raw if isinstance(raw, list) else [raw]
            if len(items) != len(zones):
                raise RuntimeError(f"watershed meteo zone count mismatch ({len(items)}/{len(zones)})")
            times = list((items[0].get("hourly") or {}).get("time") or [])
            if len(times) < 72:
                raise RuntimeError("watershed meteo returned too few hours")
            zones_out: dict[str, dict[str, Any]] = {}
            valid_precip_any = False
            for z, it in zip(zones, items):
                h = it.get("hourly") or {}
                p_arr = [0.0 if v is None else max(0.0, round(float(v), 3)) for v in (h.get("precipitation") or [])]
                s_arr = [0.0 if v is None else max(0.0, round(float(v), 3)) for v in (h.get("snowfall") or [])]
                sd_raw = h.get("snow_depth") or []
                sd0 = next((float(v) for v in sd_raw[:24] if v is not None and math.isfinite(float(v))), None)
                t_arr = [12.0 if v is None else round(float(v), 2) for v in (h.get("temperature_2m") or [])]
                e_raw = h.get("et0_fao_evapotranspiration")
                e_arr = (
                    [0.0 if v is None else max(0.0, round(float(v), 4)) for v in e_raw]
                    if isinstance(e_raw, list) and any(v is not None for v in e_raw)
                    else None
                )
                sm0 = h.get("soil_moisture_0_to_1cm") or []
                sm1 = h.get("soil_moisture_9_to_27cm") or []
                sm_arr: list[float] | None = None
                if sm0 or sm1:
                    sm_vals: list[float] = []
                    for idx_h in range(min(len(times), max(len(sm0), len(sm1)))):
                        v0 = sm0[idx_h] if idx_h < len(sm0) and sm0[idx_h] is not None else None
                        v1 = sm1[idx_h] if idx_h < len(sm1) and sm1[idx_h] is not None else None
                        if v0 is not None and v1 is not None:
                            sm_vals.append(round(0.35 * float(v0) + 0.65 * float(v1), 4))
                        elif v1 is not None:
                            sm_vals.append(round(float(v1), 4))
                        elif v0 is not None:
                            sm_vals.append(round(float(v0), 4))
                        else:
                            sm_vals.append(0.26)
                    sm_arr = sm_vals
                if any(v > 0.0 for v in p_arr):
                    valid_precip_any = True
                zones_out[z["zone_id"]] = {
                    "precip_mm": p_arr,
                    "snowfall_cm": s_arr if len(s_arr) == len(times) else None,
                    "snow_depth_m0": round(sd0, 4) if sd0 is not None else None,
                    "temp_c": t_arr,
                    "et0_mm": e_arr,
                    "soil_moisture": sm_arr,
                }
            # 若选定模型缺少 et0 或 precipitation（极少数情况），换 best_match 重试
            if not valid_precip_any and cand_model != "best_match":
                raise RuntimeError(f"{cand_model} returned zero precipitation everywhere")
            payload = {
                "source": f"open_meteo_{cand_model}",
                "fetched_at": datetime.now(CST).isoformat(timespec="seconds"),
                "dt_hours": 1.0,
                "times": times,
                "zones": zones_out,
            }
            _METEO_MEM_CACHE[cache_key] = (now_mono, payload)
            _save_meteo_disk_cache(model, payload)
            return payload
        except Exception as exc:
            last_err = exc
            log.warning("watershed live meteo fetch (%s) failed: %s", cand_model, exc)
            continue

    log.warning("watershed live meteo falling back to disk cache (%s)", last_err)
    disk = _load_meteo_disk_cache(model)
    if disk is not None:
        _METEO_MEM_CACHE[cache_key] = (now_mono - _METEO_CACHE_TTL + 600.0, disk)
        return disk
    return None


def run_watershed_fusion_for_window(
    target_timestamps: Sequence[str],
    glofas_hydrology: dict[str, Any] | None,
    watershed_meteo: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """便捷封装：若具备 DEM 流域气象，则执行 90m-DEM 产汇流 + GloFAS 同化；否则返回 None 供下游平滑回退。"""
    if not watershed_meteo or not watershed_meteo.get("times") or not watershed_meteo.get("zones"):
        return None
    sim = simulate_watershed_series(
        watershed_meteo["times"],
        watershed_meteo["zones"],
        dt_hours=float(watershed_meteo.get("dt_hours") or 1.0),
    )
    fused = fuse_watershed_with_glofas(sim, glofas_hydrology, target_timestamps)
    fused["meteo_source"] = watershed_meteo.get("source", "unknown")
    return fused
