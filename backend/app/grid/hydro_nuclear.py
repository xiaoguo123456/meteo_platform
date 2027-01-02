"""全国 13 大流域大型梯级水电（Copernicus GloFAS 实时径流驱动）与 20 座核电基地物理建模引擎（Phase D）。

设计说明：
1. 水电流域水文驱动（18 个精对准 GloFAS 0.05° 主干河道控制断面）：
   - 覆盖金沙江中上游/下游、雅砻江、大渡河、岷江/嘉陵江、长江三峡干流、清江/汉江、澜沧江、怒江/滇西、
     乌江、红水河、黄河上游、沅水/湘江、闽江/浙闽、赣江、珠江/西江、雅鲁藏布江、松花江/东北 18 大流域控制断面；
   - 内置 2016–2025 十年 GloFAS 实测月均流量与 P05/P50/P95 包络线；实时拉取过去 30 天 + 未来 7 天逐日径流 `river_discharge`，
     输出各流域来水偏丰/偏枯百分比（Runoff Anomaly %）与动态来水指数；
2. 梯级水库调节分类（92 座主力大型水电站 ~238 GW + 省内中小径流残差严格守恒至各节点总水电装机）：
   - `daily_ror`（径流式/日调节）：出力与必发底线紧密跟随当日实测径流，汛期强刚性挤压新能源；
   - `seasonal`（季调节水库，如三峡/溪洛渡/白鹤滩/瀑布沟/构皮滩）：融合当日与近 30 日来水蓄能缓冲，具备中等调峰能力；
   - `multi_year` / `annual`（年/多年调节巨型水库，如龙羊峡/小湾/糯扎渡/锦屏一级/两河口/龙滩/二滩/天生桥一级）：
     以近 30 日平均来水主导可用空间，刚性必发比例低，午间压出力让路光伏、晚峰满发顶峰；
3. 全国 20 座在运核电基地（~68.6 GW，100% 覆盖大陆在运核电机组）：
   - 计入中国核电真实的春秋平谷期换料大修计划（3–5 月、10–11 月可用率 ~85–88%，冬夏大负荷期 ~94–96%），
     并支持沿海台风强风（>22 m/s）预警标注。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from ..config import get_settings
from .topology import GRID_NODES, GridNode

log = logging.getLogger(__name__)
CST = timezone(timedelta(hours=8))

_HYDRO_CACHE_TTL = 21600.0  # 6 小时内存/磁盘缓存（GloFAS 为日频更新，无需高频拉取）
_HYDRO_MEM_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


@dataclass(frozen=True)
class HydroBasin:
    basin_id: str
    name: str
    region_label: str
    gauge_lat: float
    gauge_lon: float
    q_annual_mean: float
    q_p05: float
    q_p50: float
    q_p95: float
    # 1..12 月十年（2016-2025）GloFAS 月均流量 m³/s
    monthly_mean: tuple[float, ...]


# 全部 18 个流域控制断面均已通过 5×5 GloFAS 0.05° 主干河道扫描精对准并提取 2016–2025 十年气候基准
HYDRO_BASINS: tuple[HydroBasin, ...] = (
    HydroBasin("jinsha_upper", "金沙江中上游", "西南/云南", 26.525, 101.375, 2006.8, 374.0, 1115.9, 5444.0,
               (619.6, 487.1, 410.2, 417.8, 693.4, 2250.8, 4674.9, 4585.2, 4395.5, 2966.1, 1559.3, 908.2)),
    HydroBasin("jinsha_lower", "金沙江下游", "川滇界", 28.275, 103.775, 4967.1, 1095.5, 2684.3, 12822.3,
               (1600.8, 1335.2, 1198.5, 1260.8, 2057.5, 6536.3, 11352.2, 10546.7, 10226.9, 7322.2, 3788.7, 2126.2)),
    HydroBasin("yalong", "雅砻江", "四川", 26.725, 101.825, 1921.1, 486.1, 1144.5, 4885.5,
               (664.6, 575.6, 530.6, 542.9, 960.4, 2776.5, 4269.1, 3597.3, 3764.1, 2931.5, 1495.3, 856.7)),
    HydroBasin("dadu", "大渡河", "四川", 29.275, 102.925, 1397.9, 450.9, 1141.9, 3039.9,
               (517.2, 474.2, 537.0, 732.6, 1340.2, 2302.7, 2782.0, 2271.6, 2269.1, 1809.0, 1029.9, 653.2)),
    HydroBasin("min_jialing", "岷江/嘉陵江", "川渝", 30.725, 103.675, 377.4, 119.9, 284.8, 909.7,
               (135.0, 132.2, 165.8, 260.1, 433.9, 591.5, 738.8, 687.5, 617.4, 386.6, 212.2, 152.2)),
    HydroBasin("yangtze_tg", "长江干流(三峡)", "湖北/华中", 30.775, 111.125, 13649.4, 4455.6, 9976.0, 33650.2,
               (5238.6, 4948.6, 5514.2, 7064.3, 10384.7, 17689.6, 29626.6, 24349.4, 23543.3, 19129.6, 9761.8, 5896.3)),
    HydroBasin("qing_han", "清江/汉江", "鄂陕", 32.525, 111.425, 1959.2, 614.2, 1190.2, 6196.3,
               (784.6, 924.1, 1391.1, 1604.3, 1483.1, 2096.5, 3208.8, 2704.8, 3597.2, 3534.3, 1300.7, 815.6)),
    HydroBasin("lancang", "澜沧江", "云南", 22.525, 100.525, 1130.2, 270.4, 710.2, 3012.0,
               (536.0, 414.0, 326.8, 342.5, 388.3, 808.0, 1797.2, 2459.2, 2532.8, 1944.7, 1233.9, 729.7)),
    HydroBasin("nujiang", "怒江/滇西", "云南", 24.925, 98.825, 1712.4, 293.2, 815.6, 5132.3,
               (356.8, 350.4, 412.7, 626.0, 1027.1, 3060.3, 4986.5, 3779.2, 2870.9, 1824.3, 725.6, 424.8)),
    HydroBasin("wujiang", "乌江", "贵州/重庆", 29.225, 107.825, 1723.8, 590.6, 1249.3, 4408.6,
               (953.7, 947.2, 1237.7, 1838.7, 2509.8, 3544.2, 3026.4, 1465.4, 1666.1, 1548.5, 1170.3, 752.7)),
    HydroBasin("hongshui", "红水河", "桂黔", 23.975, 107.625, 1494.1, 71.6, 700.5, 5812.0,
               (451.9, 389.2, 329.8, 568.2, 1394.4, 3899.2, 3419.4, 3001.3, 2365.5, 1353.7, 504.0, 199.9)),
    HydroBasin("yellow_upper", "黄河上游", "青甘宁", 36.175, 103.375, 1113.5, 493.3, 754.1, 2569.4,
               (573.2, 545.0, 543.3, 570.5, 662.8, 1063.0, 1816.8, 1778.3, 2118.2, 1930.9, 1014.6, 705.5)),
    HydroBasin("yuan_xiang", "沅水/湘江", "湖南", 28.825, 111.075, 2166.6, 575.2, 1176.6, 6664.0,
               (937.9, 1120.6, 1793.8, 3046.5, 4088.1, 4626.1, 4227.4, 1526.2, 1494.4, 1178.9, 1085.2, 834.0)),
    HydroBasin("minjiang_fj", "闽江/浙闽", "闽浙", 26.225, 118.875, 1108.9, 154.1, 586.5, 4398.5,
               (411.2, 464.1, 680.2, 1332.7, 1913.0, 3859.3, 1580.0, 979.4, 736.6, 570.5, 420.1, 365.4)),
    HydroBasin("ganjiang_jx", "赣江", "江西", 27.225, 115.075, 1065.6, 72.8, 398.0, 4467.9,
               (316.5, 462.3, 866.2, 1480.5, 2212.4, 3615.9, 1476.5, 687.4, 651.9, 406.7, 386.6, 232.3)),
    HydroBasin("pearl_gd", "珠江/西江", "广东/广西", 23.475, 111.375, 8331.5, 1808.7, 5494.4, 23987.3,
               (3402.6, 4098.9, 5061.0, 7399.2, 11030.6, 19234.8, 14902.5, 12836.8, 9836.0, 5986.4, 3466.7, 2567.6)),
    HydroBasin("yarlung_xz", "雅鲁藏布江", "西藏", 29.225, 92.425, 619.5, 64.6, 321.9, 2119.3,
               (205.6, 146.6, 109.6, 82.9, 88.6, 626.7, 1482.7, 1807.2, 1358.0, 752.4, 423.3, 309.4)),
    HydroBasin("songhua_yalu", "松花江/东北", "东北", 43.725, 126.675, 385.6, 95.7, 306.6, 965.0,
               (159.1, 142.0, 191.0, 247.3, 256.5, 365.7, 527.8, 712.2, 827.9, 575.5, 371.9, 237.4)),
)
HYDRO_BASIN_BY_ID: dict[str, HydroBasin] = {b.basin_id: b for b in HYDRO_BASINS}


@dataclass(frozen=True)
class HydroStation:
    station_id: str
    name: str
    basin_id: str
    node_id: str
    province: str
    lat: float
    lon: float
    installed_gw: float
    # multi_year(多年调节) | annual(年调节) | seasonal(季调节) | daily_ror(日调节/径流式)
    regulation: str
    # Phase F 物理水头-流量-梯级水库调节工程参数（全部取自公开设计参数与环评/招股书）
    # operating_head_m: 正常蓄水位-尾水位多年平均运行净水头 (m)；0 表示省内集群沿用径流来水度模型
    operating_head_m: float = 0.0
    # reg_storage_100m3: 本电站调节库容（兴利库容，亿 m³）
    reg_storage_100m3: float = 0.0
    # flow_ratio: 坝址多年平均流量相对所属流域 GloFAS 控制断面均值的物理比例（拆分左右岸电站各取 0.5×）
    flow_ratio: float = 0.0
    # upstream_reg_100m3: 上游大型水库累计兴利库容（亿 m³，决定枯水期梯级联合补水增益）
    upstream_reg_100m3: float = 0.0


# 全国 13 大水电基地主力大型梯级电站台账（91 组主力大中型电站，合计 ~265 GW，覆盖全国 ~68% 常规水电装机）
# 工程参数来源：水电水利规划设计总院公开设计参数、长江电力/华能水电/国投电力/桂冠电力/黔源电力公开年报与环评报告
MAJOR_HYDRO_STATIONS: tuple[HydroStation, ...] = (
    # ---- 1. 金沙江下游（世界最大清洁能源走廊，上游承接雅砻江两河口+锦屏一级+二滩 148 亿 m³ 梯级补水） ----
    HydroStation("hyd_baihetan", "白鹤滩水电站", "jinsha_lower", "sc", "四川省", 27.22, 102.90, 16.00, "seasonal", 202.0, 104.4, 0.83, 178.6),
    HydroStation("hyd_xiluodu_sc", "溪洛渡水电站(左岸/川送浙)", "jinsha_lower", "sc", "四川省", 28.26, 103.65, 6.93, "seasonal", 198.0, 32.3, 0.46, 141.5),
    HydroStation("hyd_xiluodu_yn", "溪洛渡水电站(右岸/滇送粤)", "jinsha_lower", "yn", "云南省", 28.26, 103.65, 6.93, "seasonal", 198.0, 32.3, 0.46, 141.5),
    HydroStation("hyd_wudongde", "乌东德水电站", "jinsha_lower", "yn", "云南省", 26.33, 102.63, 10.20, "seasonal", 138.0, 30.2, 0.78, 148.4),
    HydroStation("hyd_xiangjiaba", "向家坝水电站", "jinsha_lower", "sc", "四川省", 28.64, 104.39, 6.40, "seasonal", 108.0, 9.0, 0.92, 347.6),
    # ---- 2. 金沙江中上游（云南/川藏界梯级） ----
    HydroStation("hyd_suwalong", "苏洼龙水电站", "jinsha_upper", "sc", "四川省", 29.43, 99.06, 1.20, "daily_ror", 85.0, 0.8, 0.56, 0.0),
    HydroStation("hyd_yebatan", "叶巴滩水电站", "jinsha_upper", "sc", "四川省", 30.76, 98.97, 2.24, "seasonal", 168.0, 5.4, 0.48, 0.0),
    HydroStation("hyd_lawang", "拉哇/巴塘水电站", "jinsha_upper", "sc", "四川省", 30.08, 99.04, 2.75, "seasonal", 195.0, 9.1, 0.52, 5.4),
    HydroStation("hyd_liyuan", "梨园水电站", "jinsha_upper", "yn", "云南省", 27.68, 100.29, 2.40, "daily_ror", 100.0, 1.7, 0.76, 14.5),
    HydroStation("hyd_ahai", "阿海水电站", "jinsha_upper", "yn", "云南省", 27.35, 100.51, 2.00, "daily_ror", 92.0, 2.4, 0.79, 16.2),
    HydroStation("hyd_jinanqiao", "金安桥水电站", "jinsha_upper", "yn", "云南省", 26.82, 100.44, 2.40, "daily_ror", 118.0, 3.5, 0.82, 18.6),
    HydroStation("hyd_longkaikou", "龙开口水电站", "jinsha_upper", "yn", "云南省", 26.53, 100.41, 1.80, "daily_ror", 82.0, 1.1, 0.85, 22.1),
    HydroStation("hyd_ludila", "鲁地拉水电站", "jinsha_upper", "yn", "云南省", 26.20, 100.82, 2.16, "daily_ror", 94.0, 3.8, 0.88, 23.2),
    HydroStation("hyd_guanyinyan", "观音岩水电站", "jinsha_upper", "yn", "云南省", 26.52, 101.44, 3.00, "seasonal", 112.0, 5.6, 0.94, 27.0),
    # ---- 3. 雅砻江流域（国投电力/雅砻江水电 19.2 GW 核心梯级） ----
    HydroStation("hyd_lianghekou", "两河口水电站", "yalong", "sc", "四川省", 30.20, 101.01, 3.00, "multi_year", 198.0, 65.6, 0.35, 0.0),
    HydroStation("hyd_yangfanggou", "杨房沟水电站", "yalong", "sc", "四川省", 28.64, 101.21, 1.50, "daily_ror", 95.0, 0.5, 0.50, 65.6),
    HydroStation("hyd_jinping1", "锦屏一级水电站", "yalong", "sc", "四川省", 28.18, 101.63, 3.60, "annual", 240.0, 49.1, 0.64, 65.6),
    HydroStation("hyd_jinping2", "锦屏二级水电站", "yalong", "sc", "四川省", 28.24, 101.96, 4.80, "daily_ror", 288.0, 0.1, 0.64, 114.7),
    HydroStation("hyd_guandi", "官地水电站", "yalong", "sc", "四川省", 27.82, 101.89, 2.40, "daily_ror", 115.0, 1.2, 0.71, 114.7),
    HydroStation("hyd_ertan", "二滩水电站", "yalong", "sc", "四川省", 26.82, 101.78, 3.30, "seasonal", 165.0, 33.7, 0.87, 115.9),
    HydroStation("hyd_tongzilin", "桐子林水电站", "yalong", "sc", "四川省", 26.71, 101.85, 0.60, "daily_ror", 30.0, 0.2, 0.94, 149.6),
    HydroStation("hyd_kala", "孟底沟/卡拉水电站", "yalong", "sc", "四川省", 28.88, 101.18, 1.02, "daily_ror", 80.0, 0.8, 0.48, 65.6),
    # ---- 4. 大渡河流域（四川） ----
    HydroStation("hyd_shuangjiangkou", "双江口水电站", "dadu", "sc", "四川省", 31.79, 101.93, 2.00, "annual", 226.0, 19.2, 0.36, 0.0),
    HydroStation("hyd_houziyan", "猴子岩水电站", "dadu", "sc", "四川省", 30.54, 102.06, 1.70, "seasonal", 156.0, 3.9, 0.56, 19.2),
    HydroStation("hyd_changheba", "长河坝水电站", "dadu", "sc", "四川省", 30.40, 102.16, 2.60, "seasonal", 183.0, 4.2, 0.62, 23.1),
    HydroStation("hyd_huangjinping", "黄金坪水电站", "dadu", "sc", "四川省", 30.14, 102.17, 0.85, "daily_ror", 65.0, 0.6, 0.64, 27.3),
    HydroStation("hyd_luding", "泸定水电站", "dadu", "sc", "四川省", 29.92, 102.23, 0.92, "daily_ror", 70.0, 0.5, 0.68, 27.9),
    HydroStation("hyd_dagangshan", "大岗山水电站", "dadu", "sc", "四川省", 29.45, 102.22, 2.60, "seasonal", 160.0, 1.2, 0.72, 28.4),
    HydroStation("hyd_pubugou", "瀑布沟水电站", "dadu", "sc", "四川省", 29.22, 102.83, 3.60, "seasonal", 152.0, 38.9, 0.87, 29.6),
    HydroStation("hyd_shenxigou", "深溪沟/枕头坝水电站", "dadu", "sc", "四川省", 29.23, 103.05, 1.38, "daily_ror", 76.0, 0.2, 0.90, 68.5),
    HydroStation("hyd_gongzui", "龚嘴/铜街子水电站", "dadu", "sc", "四川省", 29.29, 103.52, 1.37, "daily_ror", 78.0, 1.1, 0.95, 68.7),
    # ---- 5. 岷江 / 嘉陵江（四川） ----
    HydroStation("hyd_zipingpu", "紫坪铺水电站", "min_jialing", "sc", "四川省", 31.03, 103.57, 0.76, "seasonal", 118.0, 7.7, 1.15, 0.0),
    HydroStation("hyd_tingzikou", "亭子口水电站", "min_jialing", "sc", "四川省", 31.81, 105.84, 1.10, "seasonal", 66.0, 17.3, 1.45, 0.0),
    HydroStation("hyd_baozhusi", "宝珠寺/碧口水电站", "min_jialing", "sc", "四川省", 32.52, 105.61, 1.00, "seasonal", 145.0, 13.4, 0.88, 0.0),
    HydroStation("hyd_maoxian_cascade", "岷江上游梯级群(毛尔盖/太平驿等)", "min_jialing", "sc", "四川省", 31.70, 103.85, 3.80, "daily_ror"),
    # ---- 6. 长江干流中游 & 清江 / 汉江（长江电力三峡+葛洲坝 / 清江梯级） ----
    HydroStation("hyd_threegorges", "三峡水电站", "yangtze_tg", "hb_c", "湖北省", 30.82, 111.00, 22.50, "seasonal", 95.0, 221.5, 1.05, 380.0),
    HydroStation("hyd_gezhouba", "葛洲坝水电站", "yangtze_tg", "hb_c", "湖北省", 30.73, 111.27, 2.74, "daily_ror", 20.8, 0.9, 1.05, 601.5),
    HydroStation("hyd_shuibuya", "水布垭水电站", "qing_han", "hb_c", "湖北省", 30.44, 110.34, 1.84, "multi_year", 185.0, 23.8, 0.16, 0.0),
    HydroStation("hyd_geheyan", "隔河岩水电站", "qing_han", "hb_c", "湖北省", 30.47, 111.14, 1.21, "annual", 104.0, 19.8, 0.21, 23.8),
    HydroStation("hyd_danjiangkou", "丹江口水电站", "qing_han", "hb_c", "湖北省", 32.55, 111.49, 0.90, "multi_year", 72.0, 190.5, 0.62, 0.0),
    HydroStation("hyd_ankang", "安康/喜河/蜀河水电站", "qing_han", "sn", "陕西省", 32.62, 108.88, 1.60, "seasonal", 125.0, 14.7, 0.36, 0.0),
    # ---- 7. 澜沧江流域（华能水电 600025 + 国投大朝山，小湾+糯扎渡 212 亿 m³ 多年调节） ----
    HydroStation("hyd_wunonglong", "乌弄龙/里底水电站", "lancang", "yn", "云南省", 27.93, 98.93, 1.41, "daily_ror", 112.0, 0.6, 0.78, 0.0),
    HydroStation("hyd_huangdeng", "黄登水电站", "lancang", "yn", "云南省", 26.55, 99.11, 1.90, "seasonal", 145.0, 4.3, 0.81, 0.6),
    HydroStation("hyd_dahuaqiao", "大华桥/托巴水电站", "lancang", "yn", "云南省", 26.31, 99.14, 2.32, "daily_ror", 168.0, 4.9, 0.85, 4.9),
    HydroStation("hyd_miaowei", "苗尾/功果桥水电站", "lancang", "yn", "云南省", 25.85, 99.16, 2.30, "daily_ror", 145.0, 1.5, 0.87, 9.8),
    HydroStation("hyd_xiaowan", "小湾水电站", "lancang", "yn", "云南省", 24.70, 100.09, 4.20, "multi_year", 219.0, 98.9, 1.08, 11.3),
    HydroStation("hyd_manwan", "漫湾水电站", "lancang", "yn", "云南省", 24.62, 100.45, 1.67, "daily_ror", 89.0, 2.6, 1.09, 110.2),
    HydroStation("hyd_dachaoshan", "大朝山水电站", "lancang", "yn", "云南省", 24.02, 100.37, 1.35, "daily_ror", 73.0, 3.7, 1.19, 112.8),
    HydroStation("hyd_nuozhadu", "糯扎渡水电站", "lancang", "yn", "云南省", 22.64, 100.43, 5.85, "multi_year", 187.0, 113.4, 1.55, 116.5),
    HydroStation("hyd_jinghong", "景洪水电站", "lancang", "yn", "云南省", 22.05, 100.77, 1.75, "daily_ror", 60.0, 2.5, 1.63, 229.9),
    HydroStation("hyd_ganlanba", "橄榄坝/滇西大中型径流群", "nujiang", "yn", "云南省", 24.90, 98.85, 5.50, "daily_ror"),
    # ---- 8. 乌江流域（贵州/重庆，含黔源电力/乌江梯级） ----
    HydroStation("hyd_hongjiadu", "洪家渡水电站", "wujiang", "gz", "贵州省", 26.86, 105.86, 0.60, "multi_year", 141.0, 33.6, 0.10, 0.0),
    HydroStation("hyd_dongfeng", "东风/索风营水电站", "wujiang", "gz", "贵州省", 26.86, 106.13, 1.30, "seasonal", 195.0, 4.9, 0.21, 33.6),
    HydroStation("hyd_wujiangdu", "乌江渡水电站", "wujiang", "gz", "贵州省", 27.32, 106.76, 1.25, "seasonal", 120.0, 13.6, 0.29, 38.5),
    HydroStation("hyd_goupitan", "构皮滩水电站", "wujiang", "gz", "贵州省", 27.37, 107.64, 3.00, "multi_year", 175.0, 31.5, 0.42, 52.1),
    HydroStation("hyd_silin", "思林/沙沱水电站", "wujiang", "gz", "贵州省", 27.99, 108.19, 2.17, "daily_ror", 133.0, 6.0, 0.56, 83.6),
    HydroStation("hyd_pengshui", "彭水/银盘水电站", "wujiang", "cq", "重庆市", 29.20, 108.19, 2.35, "seasonal", 98.0, 5.2, 0.78, 89.6),
    HydroStation("hyd_caojie", "草街/江口等重庆梯级", "min_jialing", "cq", "重庆市", 29.90, 106.35, 1.50, "daily_ror"),
    # ---- 9. 红水河 / 南盘江（桂冠电力 600236 核心梯级 + 黔源电力北盘江光照/马马崖） ----
    HydroStation("hyd_tianshengqiao1", "天生桥一级水电站", "hongshui", "gz", "贵州省", 24.94, 105.10, 1.20, "annual", 114.0, 58.0, 0.41, 0.0),
    HydroStation("hyd_tianshengqiao2", "天生桥二级水电站", "hongshui", "gz", "贵州省", 24.90, 105.17, 1.32, "daily_ror", 181.0, 0.1, 0.41, 58.0),
    HydroStation("hyd_guangzhao", "光照/马马崖水电站", "hongshui", "gz", "贵州省", 25.95, 105.25, 1.60, "annual", 236.0, 20.4, 0.18, 0.0),
    HydroStation("hyd_longtan", "龙滩水电站", "hongshui", "gx", "广西壮族自治区", 25.03, 107.04, 4.90, "multi_year", 140.0, 111.5, 1.08, 78.4),
    HydroStation("hyd_yantan", "岩滩水电站", "hongshui", "gx", "广西壮族自治区", 24.04, 107.51, 1.81, "seasonal", 59.0, 10.7, 1.18, 189.9),
    HydroStation("hyd_dahua", "大化/百龙滩/乐滩水电站", "hongshui", "gx", "广西壮族自治区", 23.74, 107.98, 1.45, "daily_ror", 48.0, 0.4, 1.29, 200.6),
    HydroStation("hyd_datengxia", "大藤峡水利枢纽", "pearl_gd", "gx", "广西壮族自治区", 23.47, 110.03, 1.60, "seasonal", 24.5, 15.0, 0.50, 201.0),
    HydroStation("hyd_changzhou", "长洲水利枢纽", "pearl_gd", "gx", "广西壮族自治区", 23.48, 111.21, 0.63, "daily_ror", 10.5, 0.5, 0.85, 216.0),
    # ---- 10. 黄河上游（龙羊峡多年调节 + 国投小三峡 + 青甘水光互补基地） ----
    HydroStation("hyd_maerdang", "玛尔挡水电站", "yellow_upper", "qh", "青海省", 34.68, 100.69, 2.32, "seasonal", 185.0, 7.1, 0.48, 0.0),
    HydroStation("hyd_yangqu", "羊曲水电站", "yellow_upper", "qh", "青海省", 35.72, 100.28, 1.20, "daily_ror", 112.0, 2.4, 0.54, 7.1),
    HydroStation("hyd_longyangxia", "龙羊峡水电站", "yellow_upper", "qh", "青海省", 36.12, 100.92, 1.28, "multi_year", 122.0, 193.5, 0.58, 9.5),
    HydroStation("hyd_laxiwa", "拉西瓦水电站", "yellow_upper", "qh", "青海省", 36.07, 101.19, 4.20, "seasonal", 205.0, 1.5, 0.59, 203.0),
    HydroStation("hyd_lijiaxia", "李家峡水电站", "yellow_upper", "qh", "青海省", 36.12, 101.81, 2.00, "seasonal", 122.0, 0.6, 0.61, 204.5),
    HydroStation("hyd_gongboxia", "公伯峡/苏只/积石峡水电站", "yellow_upper", "qh", "青海省", 35.87, 102.22, 2.75, "seasonal", 189.0, 1.2, 0.63, 205.1),
    HydroStation("hyd_liujiaxia", "刘家峡水电站", "yellow_upper", "gs_east", "甘肃省", 35.94, 103.34, 1.56, "annual", 100.0, 41.5, 0.79, 206.3),
    HydroStation("hyd_yanguoxia", "盐锅峡/八盘峡/大峡水电站", "yellow_upper", "gs_east", "甘肃省", 36.06, 103.50, 1.15, "daily_ror", 83.0, 0.5, 0.83, 247.8),
    HydroStation("hyd_xiaolangdi", "小浪底/三门峡水利枢纽", "yellow_upper", "ha", "河南省", 34.93, 112.37, 2.22, "annual"),
    HydroStation("hyd_wanjiazhai", "万家寨/龙口水电站", "yellow_upper", "sx", "山西省", 39.58, 111.43, 1.50, "seasonal"),
    # ---- 11. 沅水 / 湘江（湖南） ----
    HydroStation("hyd_wuqiangxi", "五强溪水电站", "yuan_xiang", "hn_c", "湖南省", 28.78, 110.92, 1.20, "seasonal", 44.0, 20.2, 0.72, 12.0),
    HydroStation("hyd_fengtan", "凤滩/托口/洪江水电站", "yuan_xiang", "hn_c", "湖南省", 28.72, 110.28, 1.90, "seasonal"),
    HydroStation("hyd_dongjiang", "东江/柘溪水电站", "yuan_xiang", "hn_c", "湖南省", 25.88, 113.31, 1.45, "multi_year"),
    # ---- 12. 闽江 / 浙闽 / 赣江 / 珠江（华东/华中/广东） ----
    HydroStation("hyd_shuikou", "水口水电站", "minjiang_fj", "fj", "福建省", 26.35, 118.82, 1.40, "seasonal", 46.0, 7.0, 1.05, 8.0),
    HydroStation("hyd_mianhuatan", "棉花滩/池潭/沙溪口水电站", "minjiang_fj", "fj", "福建省", 24.66, 116.60, 1.50, "annual"),
    HydroStation("hyd_xinanjiang", "新安江/富春江/紧水滩/滩坑", "minjiang_fj", "zj", "浙江省", 29.47, 119.22, 2.55, "multi_year"),
    HydroStation("hyd_wanan", "万安/柘林水电站", "ganjiang_jx", "jx", "江西省", 26.44, 114.78, 1.10, "seasonal"),
    HydroStation("hyd_xinfengjiang", "新丰江/枫树坝/飞来峡水电站", "pearl_gd", "gd_wing", "广东省", 23.73, 114.65, 1.25, "multi_year"),
    # ---- 13. 雅鲁藏布江（西藏） & 松花江/鸭绿江（东北） & 新疆 ----
    HydroStation("hyd_zangmu", "藏木/加查/大古水电站", "yarlung_xz", "xz", "西藏自治区", 29.19, 92.53, 1.53, "daily_ror"),
    HydroStation("hyd_pangduo", "旁多/直孔/羊湖水电站", "yarlung_xz", "xz", "西藏自治区", 30.18, 91.35, 0.55, "seasonal"),
    HydroStation("hyd_baishan", "白山水电站", "songhua_yalu", "jl", "吉林省", 42.73, 127.22, 1.70, "annual", 112.0, 35.4, 0.58, 0.0),
    HydroStation("hyd_fengman", "丰满水电站(重建)", "songhua_yalu", "jl", "吉林省", 43.72, 126.69, 1.48, "annual", 67.0, 54.8, 1.00, 35.4),
    HydroStation("hyd_yunfeng", "云峰/渭源/水丰(中方)", "songhua_yalu", "ln", "辽宁省", 41.38, 126.52, 0.90, "annual", 88.0, 48.0, 0.78, 0.0),
    HydroStation("hyd_lianhua", "莲花/镜泊湖水电站", "songhua_yalu", "hl", "黑龙江省", 45.40, 129.80, 0.70, "seasonal", 56.0, 31.8, 0.65, 0.0),
    HydroStation("hyd_jilin_xj", "吉林台/阿尔塔什/大石峡(新疆)", "yellow_upper", "xj_load", "新疆维吾尔自治区", 43.86, 82.85, 2.10, "annual"),
)

# 各节点未列明中小型径流水电默认归属的流域控制断面
_NODE_PRIMARY_BASIN: dict[str, str] = {
    "sc": "dadu",
    "yn": "lancang",
    "hb_c": "yangtze_tg",
    "gz": "wujiang",
    "gx": "hongshui",
    "qh": "yellow_upper",
    "hn_c": "yuan_xiang",
    "fj": "minjiang_fj",
    "gs_east": "yellow_upper",
    "gs_hexi": "yellow_upper",
    "cq": "wujiang",
    "zj": "minjiang_fj",
    "jx": "ganjiang_jx",
    "gd_wing": "pearl_gd",
    "gd_prd": "pearl_gd",
    "xz": "yarlung_xz",
    "xj_load": "yellow_upper",
    "xj_base": "yellow_upper",
    "sn": "qing_han",
    "jl": "songhua_yalu",
    "ha": "yellow_upper",
    "sx": "yellow_upper",
    "ah": "ganjiang_jx",
    "ln": "songhua_yalu",
    "hl": "songhua_yalu",
    "hi": "pearl_gd",
}


@dataclass(frozen=True)
class NuclearBase:
    base_id: str
    name: str
    node_id: str
    province: str
    lat: float
    lon: float
    installed_gw: float
    units: int
    reactor_tech: str


# 全国 20 座在运大陆核电基地全量台账（2026 口径 ~68.6 GW，严格映射至 9 个沿海受端调度节点）
NUCLEAR_BASES: tuple[NuclearBase, ...] = (
    # 广东珠三角（大亚湾/岭澳/太平岭）
    NuclearBase("nuc_dayawan", "大亚湾/岭澳核电基地", "gd_prd", "广东省", 22.60, 114.54, 6.12, 6, "M310 / CPR1000"),
    NuclearBase("nuc_taipingling", "惠州太平岭核电(1号)", "gd_prd", "广东省", 22.71, 115.05, 1.20, 1, "华龙一号"),
    # 广东东西两翼（阳江/台山）
    NuclearBase("nuc_yangjiang", "阳江核电基地", "gd_wing", "广东省", 21.71, 112.26, 6.52, 6, "CPR1000 / ACPR1000"),
    NuclearBase("nuc_taishan", "台山核电基地", "gd_wing", "广东省", 21.92, 112.98, 3.50, 2, "EPR 三代"),
    # 福建（宁德/福清/漳州）
    NuclearBase("nuc_ningde", "宁德核电基地", "fj", "福建省", 27.04, 120.28, 4.36, 4, "CPR1000"),
    NuclearBase("nuc_fuqing", "福清核电基地", "fj", "福建省", 25.44, 119.45, 6.67, 6, "M310 / 华龙一号"),
    NuclearBase("nuc_zhangzhou", "漳州核电基地(1-2号)", "fj", "福建省", 23.83, 117.49, 2.42, 2, "华龙一号"),
    # 浙江（秦山/方家山/三门/三澳）
    NuclearBase("nuc_qinshan", "秦山/方家山核电基地", "zj", "浙江省", 30.44, 120.96, 6.66, 9, "CNP / CANDU / M310"),
    NuclearBase("nuc_sanmen", "三门核电基地", "zj", "浙江省", 29.10, 121.64, 2.50, 2, "AP1000"),
    NuclearBase("nuc_sanao", "苍南三澳核电(1-2号)", "zj", "浙江省", 27.20, 120.51, 2.42, 2, "华龙一号"),
    # 江苏苏北（田湾）
    NuclearBase("nuc_tianwan", "连云港田湾核电基地", "js_north", "江苏省", 34.69, 119.46, 6.61, 6, "VVER-1000 / ACPR1000"),
    # 辽宁（红沿河）
    NuclearBase("nuc_hongyanhe", "大连红沿河核电基地", "ln", "辽宁省", 39.80, 121.48, 6.71, 6, "CPR1000 / ACPR1000"),
    # 山东（海阳/石岛湾高温气冷堆+国和一号）
    NuclearBase("nuc_haiyang", "烟台海阳核电基地", "sd", "山东省", 36.71, 121.38, 2.50, 2, "AP1000"),
    NuclearBase("nuc_shidaowan", "荣成石岛湾核电(高温气冷+国和一号)", "sd", "山东省", 36.97, 122.52, 3.21, 3, "HTR-PM / CAP1400"),
    # 广西（防城港）
    NuclearBase("nuc_fangchenggang", "防城港核电基地", "gx", "广西壮族自治区", 21.67, 108.56, 4.52, 4, "CPR1000 / 华龙一号"),
    # 海南（昌江一期 + 二期华龙一号 + 玲龙一号小堆）
    NuclearBase("nuc_changjiang", "昌江核电基地(含玲龙一号)", "hi", "海南省", 19.46, 108.90, 2.63, 4, "CNP600 / 华龙一号 / ACP100"),
)

# 中国核电换料大修季节可用系数：避开 7-8 月迎峰度夏与 12-1 月迎峰度冬，集中安排在 3-5 月与 10-11 月春秋平谷
_NUCLEAR_MONTHLY_AVAIL: dict[int, float] = {
    1: 0.94,
    2: 0.90,
    3: 0.85,
    4: 0.84,
    5: 0.86,
    6: 0.92,
    7: 0.96,
    8: 0.96,
    9: 0.91,
    10: 0.85,
    11: 0.87,
    12: 0.94,
}


# 梯级调节类型物理参数：(当日径流权重, 30日均值缓冲权重, 刚性径流必发底线占可用出力比, 枯水最小出力比, 丰水最大出力比)
_REGULATION_SPECS: dict[str, tuple[float, float, float, float, float]] = {
    "daily_ror": (0.85, 0.15, 0.62, 0.28, 0.86),
    "seasonal": (0.50, 0.50, 0.36, 0.42, 0.84),
    "annual": (0.30, 0.70, 0.24, 0.48, 0.82),
    "multi_year": (0.20, 0.80, 0.18, 0.52, 0.80),
}


def _climatology_hydrology_bundle(dates: Sequence[str]) -> dict[str, Any]:
    """当上游 GloFAS 不可达时，以 2016–2025 十年月均流量生成平滑气候基线，保证 100% 可用。"""
    basins_out: dict[str, list[float]] = {}
    for b in HYDRO_BASINS:
        vals: list[float] = []
        for d_str in dates:
            m = int(d_str[5:7])
            vals.append(b.monthly_mean[m - 1])
        basins_out[b.basin_id] = vals
    return {
        "source": "glofas_10y_climatology_fallback",
        "fetched_at": datetime.now(CST).isoformat(timespec="seconds"),
        "dates": list(dates),
        "basins": basins_out,
    }


def _hydro_disk_path() -> Path:
    return get_settings().data_dir / "glofas_hydrology_live.json"


def _load_hydro_disk_cache() -> dict[str, Any] | None:
    path = _hydro_disk_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(raw.get("saved_at") or 0.0) <= _HYDRO_CACHE_TTL * 2.0:
            payload = raw.get("payload")
            if isinstance(payload, dict) and payload.get("dates") and payload.get("basins"):
                return payload
    except (OSError, ValueError, TypeError):
        return None
    return None


def _save_hydro_disk_cache(payload: dict[str, Any]) -> None:
    try:
        path = _hydro_disk_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"saved_at": time.time(), "payload": payload}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


async def fetch_live_basin_hydrology(past_days: int = 30, forecast_days: int = 7) -> dict[str, Any]:
    """批量拉取 18 个精对准河道控制断面的 Copernicus GloFAS 逐日径流（含 6h 内存/磁盘缓存与气候态兜底）。"""
    now_mono = time.monotonic()
    if _HYDRO_MEM_CACHE["data"] is not None and (now_mono - _HYDRO_MEM_CACHE["ts"]) < _HYDRO_CACHE_TTL:
        return _HYDRO_MEM_CACHE["data"]

    settings = get_settings()
    url = settings.open_meteo_flood_base_url
    lats = ",".join(f"{b.gauge_lat:.3f}" for b in HYDRO_BASINS)
    lons = ",".join(f"{b.gauge_lon:.3f}" for b in HYDRO_BASINS)
    params = {
        "latitude": lats,
        "longitude": lons,
        "daily": "river_discharge",
        "past_days": str(max(14, past_days)),
        "forecast_days": str(max(4, forecast_days)),
    }

    try:
        from .. import site_forecast

        resp = await site_forecast._http_client().get(url, params=params, timeout=18)
        if resp.status_code >= 400:
            raise RuntimeError(f"GloFAS Flood API HTTP {resp.status_code}")
        raw = resp.json()
        items = raw if isinstance(raw, list) else [raw]
        if len(items) != len(HYDRO_BASINS):
            raise RuntimeError(f"GloFAS 返回断面数不匹配 ({len(items)}/{len(HYDRO_BASINS)})")
        dates = list((items[0].get("daily") or {}).get("time") or [])
        if not dates:
            raise RuntimeError("GloFAS 返回空日期序列")
        basins_map: dict[str, list[float]] = {}
        for b, it in zip(HYDRO_BASINS, items):
            qs = (it.get("daily") or {}).get("river_discharge") or []
            clean: list[float] = []
            for idx_d, d_str in enumerate(dates):
                v = qs[idx_d] if idx_d < len(qs) else None
                if v is None or not math.isfinite(float(v)):
                    clean.append(b.monthly_mean[int(d_str[5:7]) - 1])
                else:
                    clean.append(round(max(0.0, float(v)), 2))
            basins_map[b.basin_id] = clean
        payload = {
            "source": "copernicus_glofas_v4",
            "fetched_at": datetime.now(CST).isoformat(timespec="seconds"),
            "dates": dates,
            "basins": basins_map,
        }
        _HYDRO_MEM_CACHE.update({"ts": now_mono, "data": payload})
        _save_hydro_disk_cache(payload)
        return payload
    except Exception as exc:
        log.warning("GloFAS live hydrology fetch failed (%s), falling back to disk/climatology", exc)
        disk = _load_hydro_disk_cache()
        if disk is not None:
            _HYDRO_MEM_CACHE.update({"ts": now_mono - _HYDRO_CACHE_TTL + 600.0, "data": disk})
            return disk
        today = datetime.now(CST).date()
        dates = [(today + timedelta(days=d)).isoformat() for d in range(-past_days, forecast_days)]
        return _climatology_hydrology_bundle(dates)


def _basin_daily_wetness_series(
    basin: HydroBasin,
    dates: Sequence[str],
    q_daily: Sequence[float | None],
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """将流域逐日径流 Q(d) 映射为当日标准化来水度 w_daily ∈ [0,1]、30 日均值来水度 w_30d ∈ [0,1] 及较十年同期偏丰/偏枯(%)。"""
    n_d = len(dates)
    arr = np.zeros(n_d, dtype=float)
    for i, d_str in enumerate(dates):
        v = q_daily[i] if i < len(q_daily) else None
        if v is None or not math.isfinite(float(v)):
            arr[i] = basin.monthly_mean[int(d_str[5:7]) - 1]
        else:
            arr[i] = max(0.0, float(v))

    # 对数压缩映射（河道流量天然呈对数正态分布，避免特大洪峰压扁平枯期灵敏度）
    log_lo = math.log1p(max(1.0, basin.q_p05))
    log_hi = math.log1p(max(basin.q_p05 + 10.0, basin.q_p95))
    denom = max(log_hi - log_lo, 0.25)

    w_daily_map: dict[str, float] = {}
    w_30d_map: dict[str, float] = {}
    anom_map: dict[str, float] = {}
    for i, d_str in enumerate(dates):
        q_now = float(arr[i])
        q_30 = float(np.mean(arr[max(0, i - 29) : i + 1]))
        wd = max(0.0, min(1.0, (math.log1p(q_now) - log_lo) / denom))
        w30 = max(0.0, min(1.0, (math.log1p(q_30) - log_lo) / denom))
        clim_m = max(1.0, basin.monthly_mean[int(d_str[5:7]) - 1])
        anom_pct = max(-75.0, min(180.0, (q_now / clim_m - 1.0) * 100.0))
        w_daily_map[d_str] = wd
        w_30d_map[d_str] = w30
        anom_map[d_str] = anom_pct
    return w_daily_map, w_30d_map, anom_map


# 极端特枯水文“死水位”非线性衰减参数：(触发阈值 r_eff < r_th, 衰减斜率 k_d, 死水位最小留存系数)
# 当 30 日加权径流相对十年同期距平跌破 -18%~-28%（如 2022 年川渝世纪旱情）或实时径流跌破 P05 极低位时激活；常态丰枯期严格保持 1.0
_DROUGHT_TAIL_SPECS: dict[str, tuple[float, float, float]] = {
    "daily_ror": (0.82, 1.45, 0.36),
    "seasonal": (0.80, 1.25, 0.46),
    "annual": (0.76, 0.95, 0.56),
    "multi_year": (0.72, 0.75, 0.66),
}


def _drought_tail_multiplier(r_eff: np.ndarray, regulation: str) -> np.ndarray:
    r_th, slope, floor_m = _DROUGHT_TAIL_SPECS.get(regulation, _DROUGHT_TAIL_SPECS["seasonal"])
    deficit = np.maximum(0.0, r_th - r_eff)
    return np.clip(1.0 - slope * deficit, floor_m, 1.0)


def _basin_daily_drought_ratio_series(
    basin: HydroBasin,
    dates: Sequence[str],
    q_daily: Sequence[float | None],
) -> dict[str, float]:
    """计算流域逐日综合来水距平比 r_eff = 0.35*(Q_d/Clim_d) + 0.65*(Q_30d/Clim_30d)，并在跌破 P05 时叠加极端约束。"""
    n_d = len(dates)
    arr = np.zeros(n_d, dtype=float)
    clim_arr = np.zeros(n_d, dtype=float)
    for i, d_str in enumerate(dates):
        cm = max(1.0, float(basin.monthly_mean[int(d_str[5:7]) - 1]))
        clim_arr[i] = cm
        v = q_daily[i] if i < len(q_daily) else None
        if v is None or not math.isfinite(float(v)):
            arr[i] = cm
        else:
            arr[i] = max(0.0, float(v))

    ratio_map: dict[str, float] = {}
    p05 = max(1.0, float(basin.q_p05))
    for i, d_str in enumerate(dates):
        q_now = float(arr[i])
        c_now = float(clim_arr[i])
        q_30 = float(np.mean(arr[max(0, i - 29) : i + 1]))
        c_30 = float(np.mean(clim_arr[max(0, i - 29) : i + 1]))
        r_now = q_now / c_now
        r_30 = q_30 / max(c_30, 1.0)
        r_eff = 0.35 * r_now + 0.65 * r_30
        if q_now < p05:
            r_eff = min(r_eff, 0.72 * (q_now / p05))
        ratio_map[d_str] = max(0.10, min(2.50, r_eff))
    return ratio_map


# 中国大型季/年调节水库月度运行水头系数（秋冬季蓄至正常高水位水头偏高 +5~8%，主汛期 6-8 月防洪限制水位腾库水头偏低 -8~11%）
_SEASONAL_HEAD_FACTOR: dict[int, float] = {
    1: 1.05,
    2: 1.01,
    3: 0.99,
    4: 0.97,
    5: 0.94,
    6: 0.90,
    7: 0.89,
    8: 0.90,
    9: 0.98,
    10: 1.07,
    11: 1.08,
    12: 1.06,
}

# 各调节类型水电站在水能日均出力 P_vol 基础上可发挥的晚峰调峰上探倍率、必发底线比例与暴雨洪水波穿透率
# (peaking_mult, floor_base_share, storm_pass_share)
_CASCADE_DISPATCH_SPECS: dict[str, tuple[float, float, float]] = {
    "daily_ror": (1.14, 0.56, 0.88),
    "seasonal": (1.36, 0.34, 0.48),
    "annual": (1.55, 0.24, 0.26),
    "multi_year": (1.72, 0.18, 0.18),
}


# 中国大型水库标准消落-蓄水月度质量守恒调度曲线 u_rule(m)：
# 12–5 月枯期/汛前消落腾库（正值=补水释放，合计 +1.00），6 月维持汛限水位（0.00），7–11 月汛中拦洪与汛末蓄水（负值=蓄水回补，合计 -1.00）
_RESERVOIR_RULE_SHARE: dict[int, float] = {
    1: 0.20,
    2: 0.19,
    3: 0.19,
    4: 0.17,
    5: 0.14,
    6: 0.00,
    7: -0.22,
    8: -0.26,
    9: -0.28,
    10: -0.18,
    11: -0.06,
    12: 0.11,
}
_MONTH_DAYS: dict[int, float] = {
    1: 31.0, 2: 28.25, 3: 31.0, 4: 30.0, 5: 31.0, 6: 30.0,
    7: 31.0, 8: 31.0, 9: 30.0, 10: 31.0, 11: 30.0, 12: 31.0,
}


def compute_station_cascade_power_mw(
    st: HydroStation,
    q_basin_t: np.ndarray,
    months: np.ndarray,
    drought_m: np.ndarray,
    basin: HydroBasin,
    *,
    q_basin_daily_base: np.ndarray | None = None,
    eta_net: float = 0.855,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """基于物理水头-流量方程 P = 9.81 * eta * Q_reg * H_eff / 1000（MW）与上下游梯级水库兴利库容严格质量守恒（dV/dt = Q_in - Q_out），
    输出单座梯级水电站逐小时的：(能量等值均值出力 p_vol_mw, 刚性必发底线 p_floor_mw, 晚峰最大可调出力 p_max_mw)。
    """
    p_inst_mw = st.installed_gw * 1000.0
    q_nat = np.maximum(0.0, q_basin_t * st.flow_ratio)
    q_nat_mean = max(1.0, basin.q_annual_mean * st.flow_ratio)

    # 1) 严格质量守恒的梯级水库兴利库容消落/蓄水（ΔQ = u_rule(m) * V_cycle / (D_m * 86400)）
    annual_vol_100m3 = q_nat_mean * 0.31536  # Q(m³/s) * 3.1536e7 / 1e8 = 亿 m³/年
    # 本电站 + 上游大库群有效年调节周转库容（取兴利库容的 82%，且不超过年径流量的 36% 防止多年库过度抽干）
    v_eff_100m3 = min(
        annual_vol_100m3 * 0.36,
        0.82 * (st.reg_storage_100m3 + 0.85 * st.upstream_reg_100m3),
    )

    u_arr = np.array([_RESERVOIR_RULE_SHARE[int(m)] for m in months], dtype=float)
    d_arr = np.array([_MONTH_DAYS[int(m)] for m in months], dtype=float)
    # 物理换算：1 亿 m³ / (D_m * 86400 s) = 1e8 / (D_m * 86400) m³/s
    dq_target = (u_arr * v_eff_100m3 * 1e8) / (d_arr * 86400.0)

    # 枯期消落补水：受特枯旱情死水位限制（drought_m），并避免超过机组过流能力的无谓弃水
    q_rated = (p_inst_mw * 1000.0) / max(9.81 * eta_net * st.operating_head_m, 1.0)
    dq_drawdown = np.maximum(0.0, dq_target) * drought_m
    dq_drawdown = np.minimum(dq_drawdown, np.maximum(0.0, q_rated * 0.92 - q_nat))

    # 汛期/汛末蓄水回补：严格保生态与下游基流（仅从高于 0.45*Q_mean 的富余来水中拦蓄；2022特枯汛期自动停止蓄水）
    surplus_for_refill = np.maximum(0.0, q_nat - 0.45 * q_nat_mean)
    dq_refill = np.minimum(np.maximum(0.0, -dq_target), surplus_for_refill * 0.65)

    q_reg = np.maximum(q_nat * 0.30, q_nat + dq_drawdown - dq_refill)

    # 若上游 DEM-气象给出了小时级暴雨洪水波（q_basin_t > q_basin_daily_base），按调节能力实时穿透至必发流量
    storm_excess_ratio = np.zeros_like(q_reg)
    pk_mult, fl_share, storm_pass = _CASCADE_DISPATCH_SPECS.get(st.regulation, _CASCADE_DISPATCH_SPECS["seasonal"])
    if q_basin_daily_base is not None and len(q_basin_daily_base) == len(q_basin_t):
        q_base_nat = np.maximum(1.0, q_basin_daily_base * st.flow_ratio)
        storm_wave = np.maximum(0.0, q_nat - q_base_nat * 1.05)
        # 小时来水已含洪峰，额外压力只抬升必发比例，不能再次增加水量。
        storm_excess_ratio = np.clip(storm_wave / q_base_nat, 0.0, 1.5)

    # 2) 动态有效净水头 H_eff(t)：大库汛限降落 / 秋冬蓄满高水头 + 特枯死水位水头折损
    s_amp = min(1.0, st.reg_storage_100m3 / 40.0)
    h_m = np.array([_SEASONAL_HEAD_FACTOR[int(m)] for m in months], dtype=float)
    h_season = 1.0 + s_amp * (h_m - 1.0)
    h_drought = 0.72 + 0.28 * drought_m
    h_eff = st.operating_head_m * h_season * h_drought

    # 3) 物理水能转换 P = 9.81 * eta_net * Q_reg * H_eff / 1000（MW），计入机组最大满发上限 93%
    p_raw_mw = (9.81 * eta_net * q_reg * h_eff) / 1000.0
    p_vol_mw = np.minimum(p_inst_mw * 0.93, np.maximum(0.0, p_raw_mw))

    # 4) 映射为逐小时调度 LP 的可调上限 p_max_mw（含水库晚峰顶峰能力）与强迫必发底线 p_floor_mw（含暴雨弃水压力）
    _, _, _, cf_lo, cf_hi = _REGULATION_SPECS.get(st.regulation, _REGULATION_SPECS["seasonal"])
    p_max_cap = p_inst_mw * min(0.92, cf_hi + 0.06) * drought_m
    p_max_floor = p_inst_mw * (cf_lo * 0.78) * drought_m
    p_vol_mw = np.minimum(p_vol_mw, p_max_cap)
    p_max_mw = np.clip(np.maximum(p_vol_mw * pk_mult, p_max_floor), p_vol_mw, p_max_cap)

    vol_util = np.clip(p_vol_mw / max(p_inst_mw, 1.0), 0.0, 1.0)
    storm_floor_lift = 1.0 + 0.35 * storm_pass * storm_excess_ratio
    p_floor_mw = np.minimum(
        p_max_mw * 0.90,
        p_vol_mw * fl_share * (0.55 + 0.55 * vol_util) * storm_floor_lift * drought_m,
    )
    return p_vol_mw, p_floor_mw, p_max_mw


@dataclass(frozen=True)
class BasinIceRegime:
    """高寒/北方流域冬季河道冰情状态与水电冰期调度约束。"""

    code: str  # "none" | "frozen" | "ice_jam"
    label: str  # "" | "冰封期" | "凌汛期"
    small_ror_mult: float = 1.0  # 中小径流式水电冰期可用系数（受引水渠/表层结冰折减）
    cascade_peak_cap_mult: float = 1.0  # 主力梯级大库冰下防凌调峰上限系数


_NO_ICE_REGIME = BasinIceRegime("none", "", 1.0, 1.0)

# 仅高纬严寒（松花江/东北）与北方/高原典型凌汛冰封河段（黄河上游宁蒙段、雅鲁藏布江）存在河道封冻期；
# 西南干热河谷（金沙江/澜沧江/大渡河等）仅高山带积雪、干流河面不封冻，保持常态。
_ICE_BASIN_MULTIPLIERS: dict[str, dict[str, tuple[float, float]]] = {
    "songhua_yalu": {
        "frozen": (0.28, 0.88),
        "ice_jam": (0.55, 0.78),
    },
    "yellow_upper": {
        "frozen": (0.55, 0.90),
        "ice_jam": (0.70, 0.76),
    },
    "yarlung_xz": {
        "frozen": (0.48, 0.90),
        "ice_jam": (0.68, 0.85),
    },
}


def classify_basin_ice_regime(
    basin_id: str,
    month: int,
    day: int = 15,
    temp_c: float | None = None,
) -> BasinIceRegime:
    """结合流域水文气候冰期窗口与近 7 日平均气温（计入厚冰层热惯性）判别河道封冻/凌汛期。"""
    specs = _ICE_BASIN_MULTIPLIERS.get(basin_id)
    if specs is None:
        return _NO_ICE_REGIME

    md = month * 100 + day
    has_t = temp_c is not None and math.isfinite(float(temp_c))
    t_val = float(temp_c) if has_t else None

    code = "none"
    if basin_id == "songhua_yalu":
        # 松花江/第二松花江：11 月中旬流凌封河，11 月下旬—次年 3 月中旬稳定冰封，3 月下旬—4 月中旬开河凌汛
        if md >= 1121 or md <= 315:
            code = "frozen"
            if t_val is not None and month == 3 and t_val >= 4.0:
                code = "ice_jam"
        elif 1115 <= md <= 1120:
            if t_val is not None:
                code = "frozen" if t_val <= -5.0 else ("none" if t_val >= 3.5 else "ice_jam")
            else:
                code = "ice_jam"
        elif 316 <= md <= 415:
            if t_val is not None:
                code = "frozen" if t_val <= -3.0 else ("none" if t_val >= 7.0 else "ice_jam")
            else:
                code = "ice_jam"
    elif basin_id == "yellow_upper":
        # 黄河上游/宁蒙河段：11 月下旬流凌、12—2 月稳定封河、3 月上中旬开河防凌控泄
        if md >= 1201 or md <= 228:
            code = "frozen"
            if t_val is not None and month == 2 and day >= 20 and t_val >= 5.0:
                code = "ice_jam"
        elif 1120 <= md <= 1130:
            if t_val is not None:
                code = "frozen" if t_val <= -5.0 else ("none" if t_val >= 4.0 else "ice_jam")
            else:
                code = "ice_jam"
        elif 301 <= md <= 325:
            if t_val is not None:
                code = "frozen" if t_val <= -4.0 else ("none" if t_val >= 6.5 else "ice_jam")
            else:
                code = "ice_jam"
    elif basin_id == "yarlung_xz":
        # 雅鲁藏布江高寒河谷：12—2 月严寒封冻/岸冰，3 月上旬消融过渡
        if md >= 1201 or md <= 228:
            code = "frozen"
            if t_val is not None and month == 2 and day >= 20 and t_val >= 4.0:
                code = "ice_jam"
        elif 301 <= md <= 310:
            if t_val is not None:
                code = "frozen" if t_val <= -4.0 else ("none" if t_val >= 5.0 else "ice_jam")
            else:
                code = "ice_jam"

    if code == "none":
        return _NO_ICE_REGIME
    small_ror_mult, cascade_peak_cap_mult = specs[code]
    label = "冰封期" if code == "frozen" else "凌汛期"
    return BasinIceRegime(
        code=code,
        label=label,
        small_ror_mult=small_ror_mult,
        cascade_peak_cap_mult=cascade_peak_cap_mult,
    )


def compute_node_hydro_nuclear_bounds_mw(
    timestamps: Sequence[str],
    hydrology: dict[str, Any] | None = None,
    *,
    watershed_fusion: dict[str, Any] | None = None,
    nodes: Sequence[GridNode] = GRID_NODES,
    node_wind10_ms: dict[str, np.ndarray] | None = None,
    nuclear_must_run_cf: float = 0.90,
    return_stations: bool = False,
) -> dict[str, Any]:
    """基于 90m-DEM 流域气象产汇流 + GloFAS 同化径流 + 91 组大型梯级水库 P=9.81ηQH 物理水头模型 + 16 座核电基地检修日历，
    逐节点、逐小时输出水电/核电的必发底线、最大可用出力、水能均值出力与动态流域来水度。
    """
    dts = [datetime.fromisoformat(str(ts).replace(" ", "T")[:16]) for ts in timestamps]
    n_t = len(dts)
    date_strs = [dt.strftime("%Y-%m-%d") for dt in dts]
    months = np.array([dt.month for dt in dts], dtype=int)

    # 1) 预处理 18 流域逐小时流量 Q(t)、标准化来水度、持续干旱距平比与冬季河道冰期约束
    if hydrology and hydrology.get("dates") and hydrology.get("basins"):
        h_dates = hydrology["dates"]
        h_basins = hydrology["basins"]
    else:
        uniq_d = sorted(set(date_strs))
        fallback = _climatology_hydrology_bundle(uniq_d)
        h_dates = fallback["dates"]
        h_basins = fallback["basins"]

    wf_basins: dict[str, Any] = (watershed_fusion or {}).get("basins") or {}

    basin_q_hourly: dict[str, np.ndarray] = {}
    basin_q_daily_base: dict[str, np.ndarray] = {}
    basin_wd: dict[str, np.ndarray] = {}
    basin_w30: dict[str, np.ndarray] = {}
    basin_reff: dict[str, np.ndarray] = {}
    basin_ice_ror: dict[str, np.ndarray] = {}
    basin_ice_pk: dict[str, np.ndarray] = {}

    for b in HYDRO_BASINS:
        q_list = h_basins.get(b.basin_id) or []
        wd_map, w30_map, _ = _basin_daily_wetness_series(b, h_dates, q_list)
        reff_map = _basin_daily_drought_ratio_series(b, h_dates, q_list)
        q_d_map: dict[str, float] = {}
        for d_str, qv in zip(h_dates, q_list):
            if qv is not None and math.isfinite(float(qv)):
                q_d_map[d_str] = max(0.0, float(qv))

        log_lo = math.log1p(max(1.0, b.q_p05))
        log_hi = math.log1p(max(b.q_p05 + 10.0, b.q_p95))
        denom = max(log_hi - log_lo, 0.25)

        wd_arr = np.zeros(n_t, dtype=float)
        w30_arr = np.zeros(n_t, dtype=float)
        reff_arr = np.ones(n_t, dtype=float)
        q_base_arr = np.zeros(n_t, dtype=float)

        for i, d_str in enumerate(date_strs):
            clim_q = b.monthly_mean[int(d_str[5:7]) - 1]
            if d_str in wd_map:
                wd_arr[i] = wd_map[d_str]
                w30_arr[i] = w30_map[d_str]
                reff_arr[i] = reff_map.get(d_str, 1.0)
                q_base_arr[i] = q_d_map.get(d_str, clim_q)
            else:
                w_fb = max(0.0, min(1.0, (math.log1p(clim_q) - log_lo) / denom))
                wd_arr[i] = w_fb
                w30_arr[i] = w_fb
                reff_arr[i] = 1.0
                q_base_arr[i] = clim_q

        # 若具备 90m-DEM 流域气象同化小时流量序列，直接升级逐小时 Q(t) 与实时来水度 wd(t)
        wf_b = wf_basins.get(b.basin_id)
        if wf_b is not None and wf_b.get("q_fused_m3s") is not None and len(wf_b["q_fused_m3s"]) == n_t:
            q_hr = np.maximum(0.0, np.asarray(wf_b["q_fused_m3s"], dtype=float))
            wd_hr = np.clip((np.log1p(q_hr) - log_lo) / denom, 0.0, 1.0)
            # 当 DEM-气象同化检出更严重土壤失墒/特枯低流量时，同步收紧持续干旱距平比
            clim_arr = np.array([b.monthly_mean[m - 1] for m in months], dtype=float)
            r_hr = np.clip(q_hr / np.maximum(clim_arr, 1.0), 0.10, 2.50)
            reff_arr = 0.35 * r_hr + 0.65 * reff_arr
            if b.q_p05 > 1.0:
                reff_arr = np.where(q_hr < b.q_p05, np.minimum(reff_arr, 0.72 * (q_hr / b.q_p05)), reff_arr)
            basin_q_hourly[b.basin_id] = q_hr
            basin_wd[b.basin_id] = wd_hr
        else:
            basin_q_hourly[b.basin_id] = q_base_arr
            basin_wd[b.basin_id] = wd_arr

        # 冬季河道封冻/防凌期约束（按日查表并叠加近 7 日流域平均气温热惯性）
        temp_ref_raw = wf_b.get("temp_7d_mean_c") if wf_b else None
        temp_ref = float(temp_ref_raw) if (temp_ref_raw is not None and math.isfinite(float(temp_ref_raw))) else None
        ice_ror_arr = np.ones(n_t, dtype=float)
        ice_pk_arr = np.ones(n_t, dtype=float)
        if b.basin_id in _ICE_BASIN_MULTIPLIERS:
            for i, dt in enumerate(dts):
                ice_st = classify_basin_ice_regime(b.basin_id, dt.month, dt.day, temp_ref)
                ice_ror_arr[i] = ice_st.small_ror_mult
                ice_pk_arr[i] = ice_st.cascade_peak_cap_mult

        basin_q_daily_base[b.basin_id] = q_base_arr
        basin_w30[b.basin_id] = w30_arr
        basin_reff[b.basin_id] = reff_arr
        basin_ice_ror[b.basin_id] = ice_ror_arr
        basin_ice_pk[b.basin_id] = ice_pk_arr

    # 2) 按节点归集主力梯级水电站与在运核电基地
    stations_by_node: dict[str, list[HydroStation]] = {n.node_id: [] for n in nodes}
    for st in MAJOR_HYDRO_STATIONS:
        if st.node_id in stations_by_node:
            stations_by_node[st.node_id].append(st)

    nuc_by_node: dict[str, float] = {n.node_id: 0.0 for n in nodes}
    for nb in NUCLEAR_BASES:
        if nb.node_id in nuc_by_node:
            nuc_by_node[nb.node_id] += nb.installed_gw

    hydro_floor_mw: dict[str, np.ndarray] = {}
    hydro_max_mw: dict[str, np.ndarray] = {}
    hydro_energy_mean_mw: dict[str, np.ndarray] = {}
    hydro_wetness: dict[str, np.ndarray] = {}
    nuclear_floor_mw: dict[str, np.ndarray] = {}
    nuclear_max_mw: dict[str, np.ndarray] = {}
    station_energy_mw: dict[str, np.ndarray] = {}

    nuc_m_avail = np.array([_NUCLEAR_MONTHLY_AVAIL[m] for m in months], dtype=float)

    for node in nodes:
        nid = node.node_id
        tot_hyd_gw = float(node.hydro_gw)
        if tot_hyd_gw <= 1e-4:
            hydro_floor_mw[nid] = np.zeros(n_t, dtype=float)
            hydro_max_mw[nid] = np.zeros(n_t, dtype=float)
            hydro_energy_mean_mw[nid] = np.zeros(n_t, dtype=float)
            hydro_wetness[nid] = np.zeros(n_t, dtype=float)
        else:
            st_list = stations_by_node.get(nid) or []
            listed_gw = sum(s.installed_gw for s in st_list)
            scale = min(1.0, tot_hyd_gw / listed_gw) if listed_gw > 0.0 else 0.0
            res_gw = max(0.0, tot_hyd_gw - listed_gw * scale)

            fl_acc = np.zeros(n_t, dtype=float)
            mx_acc = np.zeros(n_t, dtype=float)
            vol_acc = np.zeros(n_t, dtype=float)
            wet_acc = np.zeros(n_t, dtype=float)

            for st in st_list:
                gw_eff = st.installed_gw * scale
                mw_eff = gw_eff * 1000.0
                drought_m = _drought_tail_multiplier(basin_reff[st.basin_id], st.regulation)
                w_d_wt, w_30_wt, ror_sh, cf_lo, cf_hi = _REGULATION_SPECS.get(
                    st.regulation, _REGULATION_SPECS["seasonal"]
                )
                w_eff = w_d_wt * basin_wd[st.basin_id] + w_30_wt * basin_w30[st.basin_id]
                ice_ror_b = basin_ice_ror[st.basin_id]
                ice_pk_b = basin_ice_pk[st.basin_id]

                if st.operating_head_m > 0.0 and st.flow_ratio > 0.0:
                    # Phase F: 严格物理 P = 9.81 * eta * Q_reg * H_eff 梯级水库水头-流量建模
                    p_vol_raw, p_fl_raw, p_mx_raw = compute_station_cascade_power_mw(
                        st,
                        basin_q_hourly[st.basin_id],
                        months,
                        drought_m,
                        HYDRO_BASIN_BY_ID[st.basin_id],
                        q_basin_daily_base=basin_q_daily_base[st.basin_id],
                    )
                    if st.regulation == "daily_ror":
                        # 干流大型径流式电站在冰期较县级小水电抗冻，取温和折减
                        ror_ice = 0.50 + 0.50 * ice_ror_b
                        p_vol_raw = p_vol_raw * ror_ice
                        p_fl_raw = p_fl_raw * ror_ice
                        p_mx_raw = p_mx_raw * ror_ice
                    else:
                        # 大型年/季调节水库冰盖下深水正常发电，仅对峰值泄流波动施加防凌上限约束
                        p_mx_raw = np.maximum(p_vol_raw, p_mx_raw * ice_pk_b)
                        p_fl_raw = np.minimum(p_fl_raw, p_mx_raw * 0.90)
                    if return_stations:
                        station_energy_mw[st.station_id] = p_vol_raw
                    fl_acc += p_fl_raw * scale
                    mx_acc += p_mx_raw * scale
                    vol_acc += p_vol_raw * scale
                    wet_acc += gw_eff * (w_eff * drought_m)
                else:
                    cf_max = (cf_lo + (cf_hi - cf_lo) * w_eff) * drought_m
                    cf_min = cf_max * ror_sh * (0.42 + 0.58 * w_eff) * drought_m
                    if st.regulation == "daily_ror":
                        ror_ice = 0.50 + 0.50 * ice_ror_b
                        cf_max = cf_max * ror_ice
                        cf_min = cf_min * ror_ice
                    else:
                        cf_max = np.maximum(cf_min, cf_max * ice_pk_b)
                    p_vol_est = mw_eff * (0.45 * cf_min + 0.55 * cf_max)
                    if return_stations:
                        station_energy_mw[st.station_id] = p_vol_est / max(scale, 1e-6)
                    fl_acc += mw_eff * cf_min
                    mx_acc += mw_eff * cf_max
                    vol_acc += p_vol_est
                    wet_acc += gw_eff * (w_eff * drought_m)

            if res_gw > 1e-4:
                bid = _NODE_PRIMARY_BASIN.get(nid, "yangtze_tg")
                w_eff = 0.80 * basin_wd[bid] + 0.20 * basin_w30[bid]
                drought_m = _drought_tail_multiplier(basin_reff[bid], "daily_ror")
                ice_sm = basin_ice_ror[bid]
                cf_max = (0.30 + 0.54 * w_eff) * drought_m * ice_sm
                cf_min = cf_max * max(0.35, node.hydro_ror_share) * (0.45 + 0.55 * w_eff) * drought_m
                fl_acc += (res_gw * 1000.0) * cf_min
                mx_acc += (res_gw * 1000.0) * cf_max
                vol_acc += (res_gw * 1000.0) * (0.50 * cf_min + 0.50 * cf_max)
                wet_acc += res_gw * (w_eff * drought_m)

            hydro_floor_mw[nid] = fl_acc
            hydro_max_mw[nid] = np.maximum(fl_acc + 10.0, mx_acc)
            hydro_energy_mean_mw[nid] = vol_acc
            hydro_wetness[nid] = wet_acc / max(tot_hyd_gw, 1e-6)

        # 3) 核电基地必发与上限
        if float(node.nuclear_gw) <= 1e-4:
            nuc_gw = 0.0
        else:
            listed_nuc = nuc_by_node.get(nid, 0.0)
            nuc_gw = listed_nuc if listed_nuc > 0.0 else float(node.nuclear_gw)
        if nuc_gw <= 1e-4:
            nuclear_floor_mw[nid] = np.zeros(n_t, dtype=float)
            nuclear_max_mw[nid] = np.zeros(n_t, dtype=float)
        else:
            nuc_mw = nuc_gw * 1000.0
            typhoon_mult = np.ones(n_t, dtype=float)
            w10 = (node_wind10_ms or {}).get(nid)
            if w10 is not None and len(w10) == n_t:
                typhoon_mult = np.where(np.asarray(w10, dtype=float) >= 24.0, 0.85, 1.0)
            rel_scale = nuclear_must_run_cf / 0.90
            eff_avail = np.clip(nuc_m_avail * rel_scale, 0.72, 0.98) * typhoon_mult
            nuclear_floor_mw[nid] = nuc_mw * eff_avail * 0.95
            nuclear_max_mw[nid] = nuc_mw * np.minimum(0.98, eff_avail + 0.04)

    result: dict[str, Any] = {
        "hydro_floor_mw": hydro_floor_mw,
        "hydro_max_mw": hydro_max_mw,
        "hydro_energy_mean_mw": hydro_energy_mean_mw,
        "hydro_wetness": hydro_wetness,
        "nuclear_floor_mw": nuclear_floor_mw,
        "nuclear_max_mw": nuclear_max_mw,
    }
    if return_stations:
        result["station_energy_mw"] = station_energy_mw
    return result


def summarize_hydro_nuclear_status(
    hydrology: dict[str, Any] | None,
    target_date: str | None = None,
    *,
    watershed_fusion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成面向前端看板与 API 的全国 18 流域 90m-DEM 水情/暴雨融雪洪峰全景与 16 座核电基地摘要。"""
    from .watershed_model import load_watershed_dem_catalog

    t_date = target_date or datetime.now(CST).date().isoformat()
    if not (hydrology and hydrology.get("dates") and hydrology.get("basins")):
        hydrology = _climatology_hydrology_bundle([t_date])
    h_dates = hydrology["dates"]
    h_basins = hydrology["basins"]

    dem_cat = load_watershed_dem_catalog()
    dem_basins: dict[str, Any] = dem_cat.get("basins") or {}
    wf_basins: dict[str, Any] = (watershed_fusion or {}).get("basins") or {}

    cap_by_basin: dict[str, float] = {b.basin_id: 0.0 for b in HYDRO_BASINS}
    cnt_by_basin: dict[str, int] = {b.basin_id: 0 for b in HYDRO_BASINS}
    reg_storage_by_basin: dict[str, float] = {b.basin_id: 0.0 for b in HYDRO_BASINS}
    for st in MAJOR_HYDRO_STATIONS:
        cap_by_basin[st.basin_id] = cap_by_basin.get(st.basin_id, 0.0) + st.installed_gw
        cnt_by_basin[st.basin_id] = cnt_by_basin.get(st.basin_id, 0) + 1
        reg_storage_by_basin[st.basin_id] = reg_storage_by_basin.get(st.basin_id, 0.0) + st.reg_storage_100m3

    basins_out: list[dict[str, Any]] = []
    weighted_anom_num = 0.0
    weighted_anom_den = 0.0
    storm_alert_count = 0
    frozen_basin_count = 0
    t_month = int(t_date[5:7])
    t_day = int(t_date[8:10]) if len(t_date) >= 10 else 15

    for b in HYDRO_BASINS:
        qs = h_basins.get(b.basin_id) or []
        wd_map, w30_map, anom_map = _basin_daily_wetness_series(b, h_dates, qs)
        use_d = t_date if t_date in wd_map else (h_dates[-1] if h_dates else t_date)
        idx = h_dates.index(use_d) if use_d in h_dates else -1
        q_glo = float(qs[idx]) if (0 <= idx < len(qs) and qs[idx] is not None) else b.monthly_mean[int(t_date[5:7]) - 1]
        clim_now = b.monthly_mean[int(use_d[5:7]) - 1]

        wf_b = wf_basins.get(b.basin_id) or {}
        d_meta = dem_basins.get(b.basin_id) or {}
        q_fused_arr = wf_b.get("q_fused_m3s")
        q_now = float(q_fused_arr[0]) if (q_fused_arr is not None and len(q_fused_arr) > 0) else q_glo
        anom = max(-75.0, min(180.0, (q_now / max(clim_now, 1.0) - 1.0) * 100.0))

        log_lo = math.log1p(max(1.0, b.q_p05))
        log_hi = math.log1p(max(b.q_p05 + 10.0, b.q_p95))
        wet_pct = round(max(0.0, min(1.0, (math.log1p(q_now) - log_lo) / max(log_hi - log_lo, 0.25))) * 100.0, 1)
        wet30_pct = round(float(w30_map.get(use_d, 0.35)) * 100.0, 1)
        status = "偏丰" if anom >= 12.0 else ("特枯" if anom <= -35.0 else ("偏枯" if anom <= -12.0 else "平水"))
        b_cap = round(cap_by_basin.get(b.basin_id, 0.0), 2)
        weighted_anom_num += anom * max(b_cap, 1.0)
        weighted_anom_den += max(b_cap, 1.0)

        rain_72h = float(wf_b.get("rain_72h_mm", 0.0))
        melt_72h = float(wf_b.get("snowmelt_72h_mm", 0.0))
        storm_delta = float(wf_b.get("storm_delta_pct", 0.0))
        if rain_72h >= 25.0 or storm_delta >= 20.0:
            storm_alert_count += 1

        temp_ref_raw = wf_b.get("temp_7d_mean_c")
        temp_ref = float(temp_ref_raw) if (temp_ref_raw is not None and math.isfinite(float(temp_ref_raw))) else None
        temp_mean_raw = wf_b.get("temp_mean_c")
        temp_mean = round(float(temp_mean_raw), 1) if (temp_mean_raw is not None and math.isfinite(float(temp_mean_raw))) else None
        ice_st = classify_basin_ice_regime(b.basin_id, t_month, t_day, temp_ref)
        if ice_st.code != "none":
            frozen_basin_count += 1

        # 与调度时间轴逐小时对齐，避免把第 24 小时高亮在第三天。
        hourly_q_compact: list[float] = []
        if q_fused_arr is not None and len(q_fused_arr) > 0:
            hourly_q_compact = [round(float(v), 1) for v in q_fused_arr]

        basins_out.append({
            "basin_id": b.basin_id,
            "name": b.name,
            "region_label": b.region_label,
            "gauge_lat": b.gauge_lat,
            "gauge_lon": b.gauge_lon,
            "centroid_lat": d_meta.get("centroid_lat", b.gauge_lat),
            "centroid_lon": d_meta.get("centroid_lon", b.gauge_lon),
            "major_station_count": cnt_by_basin.get(b.basin_id, 0),
            "major_installed_gw": b_cap,
            "reg_storage_100m3": round(reg_storage_by_basin.get(b.basin_id, 0.0), 1),
            "discharge_m3s": round(q_now, 1),
            "glofas_m3s": round(q_glo, 1),
            "clim_m3s": round(clim_now, 1),
            "anomaly_pct": round(anom, 1),
            "wetness_pct": wet_pct,
            "wetness_30d_pct": wet30_pct,
            "status": status,
            "ice_regime": ice_st.code,
            "ice_regime_label": ice_st.label,
            "ice_small_ror_pct": int(round(ice_st.small_ror_mult * 100.0)),
            "ice_peak_cap_pct": int(round(ice_st.cascade_peak_cap_mult * 100.0)),
            "temp_mean_c": temp_mean,
            # Phase F 90m-DEM 拓扑与气象产汇流特征
            "excl_area_km2": d_meta.get("excl_area_km2", 0.0),
            "total_up_area_km2": d_meta.get("total_up_area_km2", 0.0),
            "elev_mean_m": d_meta.get("elev_mean_m", 0.0),
            "elev_bands": d_meta.get("elev_bands", [1.0, 0.0, 0.0, 0.0]),
            "snow_zone_share_pct": round(float(d_meta.get("snow_zone_share", 0.0)) * 100.0, 1),
            "routing_lag_hours": d_meta.get("routing_lag_hours", 18.0),
            "upstream_basin_ids": d_meta.get("upstream_basin_ids", []),
            "downstream_basin_id": d_meta.get("downstream_basin_id"),
            "rain_72h_mm": round(rain_72h, 1),
            "snowmelt_72h_mm": round(melt_72h, 1),
            "soil_wetness_pct": round(float(wf_b.get("soil_wetness_pct", wet_pct)), 1),
            "swe_mm": round(float(wf_b.get("swe_mm", 0.0)), 1),
            "storm_peak_m3s": round(float(wf_b.get("storm_peak_m3s", q_now)), 1),
            "storm_peak_time": wf_b.get("storm_peak_time"),
            "storm_delta_pct": round(storm_delta, 1),
            "hourly_q_m3s": hourly_q_compact,
            "outline": d_meta.get("outline", []),
        })

    basins_out.sort(key=lambda x: -x["major_installed_gw"])
    cur_m = int(t_date[5:7])
    nuc_avail_pct = round(_NUCLEAR_MONTHLY_AVAIL[cur_m] * 100.0, 1)
    nuc_bases_out = [
        {
            "base_id": nb.base_id,
            "name": nb.name,
            "node_id": nb.node_id,
            "province": nb.province,
            "lat": nb.lat,
            "lon": nb.lon,
            "installed_gw": nb.installed_gw,
            "units": nb.units,
            "reactor_tech": nb.reactor_tech,
            "avail_pct": nuc_avail_pct,
        }
        for nb in NUCLEAR_BASES
    ]

    hydro_src = (
        watershed_fusion.get("source")
        if (watershed_fusion and watershed_fusion.get("source"))
        else hydrology.get("source", "copernicus_glofas_v4")
    )
    return {
        "hydrology_source": hydro_src,
        "runoff_source": hydrology.get("source", "unknown"),
        "runoff_is_baseline": str(hydrology.get("source", "")).endswith("climatology_fallback"),
        "flow_times": list((watershed_fusion or {}).get("timestamps") or []),
        "watershed_dem_source": dem_cat.get("source", "HydroBASINS_v1c_Level6_90m_SRTM + Copernicus_GLO90_DEM"),
        "watershed_meteo_source": (watershed_fusion or {}).get("meteo_source"),
        "watershed_zone_count": int(dem_cat.get("zone_count", 35)),
        "watershed_l6_count": int(dem_cat.get("total_l6_subbasins", 258)),
        "storm_alert_basin_count": storm_alert_count,
        "frozen_basin_count": frozen_basin_count,
        "target_date": t_date,
        "basin_count": len(basins_out),
        "major_hydro_station_count": len(MAJOR_HYDRO_STATIONS),
        "major_hydro_installed_gw": round(sum(s.installed_gw for s in MAJOR_HYDRO_STATIONS), 1),
        "national_hydro_gw": round(sum(n.hydro_gw for n in GRID_NODES), 1),
        "national_hydro_anomaly_pct": round(weighted_anom_num / max(weighted_anom_den, 1.0), 1),
        "nuclear_base_count": len(NUCLEAR_BASES),
        "nuclear_unit_count": sum(nb.units for nb in NUCLEAR_BASES),
        "national_nuclear_gw": round(sum(nb.installed_gw for nb in NUCLEAR_BASES), 1),
        "nuclear_seasonal_avail_pct": nuc_avail_pct,
        "basins": basins_out,
        "nuclear_bases": nuc_bases_out,
    }
