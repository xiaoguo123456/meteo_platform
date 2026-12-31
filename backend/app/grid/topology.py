"""全国 38 个等值调度节点和 72 条输电通道。工程资料与模型估算分项记录于 corridor_reference.json。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


GRID_REGION_ORDER: tuple[str, ...] = (
    "蒙西",
    "西北",
    "华北",
    "东北",
    "华东",
    "华中",
    "西南",
    "南方",
)

GRID_REGION_META: dict[str, dict[str, str]] = {
    "蒙西": {"code": "im_west", "operator": "内蒙古电力集团", "role": "独立省级同步电网（大型送端）"},
    "西北": {"code": "northwest", "operator": "国网西北分部", "role": "全国核心沙戈荒外送基地"},
    "华北": {"code": "north", "operator": "国网华北分部", "role": "京津冀鲁受端 + 冀北/山西送端"},
    "东北": {"code": "northeast", "operator": "国网东北分部", "role": "冬季供热强约束送端（含蒙东）"},
    "华东": {"code": "east", "operator": "国网华东分部", "role": "核心负荷受端 + 分布式光伏高密区"},
    "华中": {"code": "central", "operator": "国网华中分部", "role": "水火风光混联枢纽受端（含江西）"},
    "西南": {"code": "southwest", "operator": "国网西南分部", "role": "川渝藏高比例水电与外送枢纽"},
    "南方": {"code": "south", "operator": "中国南方电网", "role": "独立同步网（滇黔西电东送粤桂琼）"},
}


@dataclass(frozen=True)
class GridNode:
    node_id: str
    name: str
    province: str
    grid_region: str
    load_city: str
    load_lat: float
    load_lon: float
    elevation_m: float
    # 2026 年化全社会用电量 (TWh)
    annual_load_twh: float
    # 负荷形态: industrial | mixed | commercial | heating_north
    load_profile: str
    # 气温敏感系数（每超出 25℃ 制冷 / 低于 5℃ 采暖 1℃ 带来的相对负荷增量）
    cdd_sens: float
    hdd_sens: float
    # 常规电源装机 (GW, 对齐 NEA 2026-11)
    coal_gw: float
    gas_gw: float
    nuclear_gw: float
    hydro_gw: float
    hydro_ror_share: float  # 径流/必发水电占比（汛期不可压减）
    is_heating_north: bool  # 是否执行北方冬季 11-3 月供热期煤电最小技术出力
    # 储能装机（抽水蓄能 + 新型储能，对齐 NEA 2026-09: 抽蓄 70GW + 新型储能 167GW/435GWh）
    pumped_hydro_gw: float
    pumped_hydro_gwh: float
    bess_gw: float
    bess_gwh: float
    # 与 29 省现货电价库对应的区域码（若有）
    price_area_code: str = ""
    # 省内节点是否为纯新能源基地送出子节点
    is_export_subnode: bool = False
    # 常规电源边际发电成本（模型相对标度，1.0 ≈ 100 元/MWh：西部坑口煤电 ~3.25–3.45，中东部煤电 ~3.95–4.30，沿海煤气电 ~4.65–4.95；巨型水电区枯水期 ~3.55，丰水期在 dispatch.py 内生折价至 ~1.8）
    conv_marginal_cost: float = 4.0


GRID_NODES: tuple[GridNode, ...] = (
    # ======================== 1. 蒙西独立电网 ========================
    GridNode(
        "mx_west", "蒙西西部基地", "内蒙古自治区", "蒙西", "鄂尔多斯", 39.61, 109.78, 1300,
        165.0, "industrial", 0.005, 0.006, 56.0, 1.0, 0.0, 0.5, 0.25, True, 0.0, 0.0, 9.5, 34.0, "150000000000", True, 3.30,
    ),
    GridNode(
        "mx_core", "蒙西呼包负荷区", "内蒙古自治区", "蒙西", "呼和浩特", 40.84, 111.75, 1050,
        245.0, "industrial", 0.006, 0.008, 42.0, 1.5, 0.0, 1.2, 0.25, True, 2.4, 14.4, 8.5, 30.0, "150000000000", False, 3.40,
    ),

    # ======================== 2. 西北电网 ========================
    GridNode(
        "xj_base", "新疆哈密/南疆基地", "新疆维吾尔自治区", "西北", "哈密", 42.83, 93.51, 950,
        155.0, "industrial", 0.005, 0.006, 46.0, 1.0, 0.0, 4.5, 0.35, True, 0.0, 0.0, 12.5, 42.0, "650000000000", True, 3.15,
    ),
    GridNode(
        "xj_load", "新疆乌昌/北疆中心", "新疆维吾尔自治区", "西北", "乌鲁木齐", 43.83, 87.62, 850,
        285.0, "industrial", 0.006, 0.009, 44.0, 2.0, 0.0, 5.0, 0.35, True, 1.4, 8.4, 9.5, 32.0, "650000000000", False, 3.25,
    ),
    GridNode(
        "gs_hexi", "甘肃河西走廊基地", "甘肃省", "西北", "酒泉", 39.73, 98.49, 1480,
        52.0, "industrial", 0.004, 0.006, 12.0, 0.2, 0.0, 1.8, 0.35, True, 0.0, 0.0, 4.5, 13.5, "620000000000", True, 3.40,
    ),
    GridNode(
        "gs_east", "甘肃兰白/陇东中心", "甘肃省", "西北", "兰州", 36.06, 103.83, 1520,
        132.0, "industrial", 0.006, 0.008, 18.0, 0.5, 0.0, 8.2, 0.40, True, 1.2, 7.2, 4.0, 11.5, "620000000000", False, 3.50,
    ),
    GridNode(
        "qh", "青海", "青海省", "西北", "西宁", 36.62, 101.78, 2850,
        118.0, "industrial", 0.003, 0.006, 4.5, 0.3, 0.0, 15.8, 0.32, True, 0.0, 0.0, 5.2, 16.0, "630000000000", False, 3.45,
    ),
    GridNode(
        "nx", "宁夏", "宁夏回族自治区", "西北", "银川", 38.49, 106.23, 1150,
        152.0, "industrial", 0.005, 0.007, 34.0, 0.8, 0.0, 0.5, 0.30, True, 0.0, 0.0, 7.5, 18.0, "640000000000", False, 3.40,
    ),
    GridNode(
        "sn", "陕西", "陕西省", "西北", "西安", 34.34, 108.94, 480,
        295.0, "mixed", 0.013, 0.010, 68.0, 2.0, 0.0, 4.2, 0.35, True, 1.4, 8.4, 4.5, 11.0, "610000000000", False, 3.50,
    ),

    # ======================== 3. 华北电网 ========================
    GridNode(
        "bj", "北京", "北京市", "华北", "北京", 39.90, 116.41, 50,
        146.0, "commercial", 0.022, 0.015, 1.0, 10.5, 0.0, 0.2, 0.20, True, 0.8, 4.8, 0.8, 2.0, "", False, 4.85,
    ),
    GridNode(
        "tj", "天津", "天津市", "华北", "天津", 39.13, 117.20, 15,
        112.0, "mixed", 0.018, 0.013, 13.0, 4.5, 0.0, 0.0, 0.20, True, 1.0, 6.0, 1.0, 2.2, "", False, 4.55,
    ),
    GridNode(
        "hb_north", "冀北", "河北省", "华北", "张家口", 40.82, 114.88, 780,
        185.0, "industrial", 0.008, 0.010, 22.0, 1.5, 0.0, 0.5, 0.20, True, 5.4, 32.4, 6.5, 17.5, "", True, 3.85,
    ),
    GridNode(
        "hb_south", "河北南网", "河北省", "华北", "石家庄", 38.04, 114.51, 85,
        355.0, "mixed", 0.015, 0.011, 46.0, 2.5, 0.0, 0.6, 0.20, True, 2.8, 16.8, 5.5, 13.5, "130000000001", False, 4.10,
    ),
    GridNode(
        "sx", "山西", "山西省", "华北", "太原", 37.87, 112.55, 850,
        312.0, "industrial", 0.008, 0.009, 78.0, 2.0, 0.0, 2.3, 0.30, True, 2.4, 14.4, 5.0, 11.5, "140000000000", False, 3.45,
    ),
    GridNode(
        "sd", "山东", "山东省", "华北", "济南", 36.65, 117.12, 60,
        885.0, "mixed", 0.016, 0.011, 112.0, 4.0, 5.8, 0.5, 0.20, True, 4.0, 24.0, 11.5, 25.0, "370000000000", False, 4.25,
    ),

    # ======================== 4. 东北电网 ========================
    GridNode(
        "md", "蒙东", "内蒙古自治区", "东北", "通辽", 43.65, 122.24, 240,
        125.0, "heating_north", 0.005, 0.009, 32.0, 0.5, 0.0, 0.6, 0.25, True, 1.2, 7.2, 3.8, 11.0, "150000000001", True, 3.35,
    ),
    GridNode(
        "ln", "辽宁", "辽宁省", "东北", "沈阳", 41.81, 123.43, 60,
        292.0, "heating_north", 0.009, 0.011, 39.0, 1.0, 6.7, 1.4, 0.25, True, 2.6, 15.6, 2.5, 6.5, "210000000000", False, 3.95,
    ),
    GridNode(
        "jl", "吉林", "吉林省", "东北", "长春", 43.82, 125.32, 230,
        102.0, "heating_north", 0.007, 0.011, 19.0, 0.4, 0.0, 4.2, 0.30, True, 2.0, 12.0, 2.2, 6.0, "220000000000", False, 3.80,
    ),
    GridNode(
        "hl", "黑龙江", "黑龙江省", "东北", "哈尔滨", 45.80, 126.53, 150,
        122.0, "heating_north", 0.006, 0.012, 21.5, 0.4, 0.0, 1.2, 0.25, True, 1.2, 7.2, 1.8, 5.0, "230000000000", False, 3.75,
    ),

    # ======================== 5. 华东电网 ========================
    GridNode(
        "sh", "上海", "上海市", "华东", "上海", 31.23, 121.47, 10,
        215.0, "commercial", 0.024, 0.013, 16.5, 11.0, 0.0, 0.0, 0.20, False, 0.0, 0.0, 1.2, 2.8, "310000000000", False, 4.90,
    ),
    GridNode(
        "js_north", "江苏苏北风光区", "江苏省", "华东", "盐城", 33.35, 120.16, 10,
        305.0, "industrial", 0.016, 0.010, 42.0, 6.0, 6.7, 0.0, 0.20, False, 0.0, 0.0, 6.8, 15.5, "320000000000", True, 4.45,
    ),
    GridNode(
        "js_south", "江苏苏南负荷区", "江苏省", "华东", "南京", 32.06, 118.80, 25,
        615.0, "industrial", 0.022, 0.012, 54.0, 16.0, 0.0, 0.2, 0.20, False, 3.8, 22.8, 5.2, 11.5, "320000000000", False, 4.80,
    ),
    GridNode(
        "zj", "浙江", "浙江省", "华东", "杭州", 30.27, 120.16, 30,
        720.0, "mixed", 0.022, 0.012, 56.0, 18.0, 11.4, 6.8, 0.30, False, 7.8, 46.8, 6.2, 14.0, "330000000000", False, 4.90,
    ),
    GridNode(
        "ah", "安徽", "安徽省", "华东", "合肥", 31.82, 117.23, 45,
        395.0, "mixed", 0.019, 0.011, 61.0, 2.5, 0.0, 2.0, 0.30, False, 4.6, 27.6, 4.5, 10.5, "340000000000", False, 4.25,
    ),
    GridNode(
        "fj", "福建", "福建省", "华东", "福州", 26.07, 119.30, 35,
        355.0, "mixed", 0.018, 0.008, 35.0, 6.5, 13.4, 13.0, 0.40, False, 3.8, 22.8, 2.2, 5.2, "350000000000", False, 4.55,
    ),

    # ======================== 6. 华中电网 ========================
    GridNode(
        "ha", "河南", "河南省", "华中", "郑州", 34.75, 113.63, 120,
        465.0, "mixed", 0.019, 0.012, 72.0, 3.0, 0.0, 4.1, 0.30, True, 3.6, 21.6, 4.5, 10.5, "410000000000", False, 4.20,
    ),
    GridNode(
        "hb_c", "湖北", "湖北省", "华中", "武汉", 30.59, 114.31, 40,
        315.0, "mixed", 0.021, 0.012, 39.0, 2.5, 0.0, 38.0, 0.45, False, 2.6, 15.6, 4.2, 10.0, "420000000000", False, 4.15,
    ),
    GridNode(
        "hn_c", "湖南", "湖南省", "华中", "长沙", 28.23, 112.94, 65,
        262.0, "mixed", 0.021, 0.013, 30.0, 1.5, 0.0, 15.8, 0.42, False, 2.4, 14.4, 4.0, 9.5, "430000000000", False, 4.35,
    ),
    GridNode(
        "jx", "江西", "江西省", "华中", "南昌", 28.68, 115.86, 45,
        232.0, "mixed", 0.020, 0.011, 31.0, 1.5, 0.0, 6.6, 0.40, False, 2.2, 13.2, 2.5, 6.0, "360000000000", False, 4.35,
    ),

    # ======================== 7. 西南电网 ========================
    GridNode(
        "sc", "四川", "四川省", "西南", "成都", 30.57, 104.07, 520,
        442.0, "mixed", 0.017, 0.010, 18.0, 4.5, 0.0, 98.0, 0.48, False, 1.2, 7.2, 3.0, 7.5, "510000000000", False, 3.55,
    ),
    GridNode(
        "cq", "重庆", "重庆市", "西南", "重庆", 29.56, 106.55, 280,
        175.0, "commercial", 0.023, 0.010, 16.0, 4.0, 0.0, 7.5, 0.42, False, 1.2, 7.2, 2.2, 5.0, "500000000000", False, 4.45,
    ),
    GridNode(
        "xz", "西藏", "西藏自治区", "西南", "拉萨", 29.65, 91.17, 3700,
        18.5, "mixed", 0.002, 0.008, 0.2, 0.1, 0.0, 4.2, 0.50, False, 0.0, 0.0, 0.6, 2.2, "", False, 3.30,
    ),

    # ======================== 8. 南方电网 ========================
    GridNode(
        "gd_wing", "广东东西两翼海风区", "广东省", "南方", "阳江", 21.86, 111.98, 20,
        215.0, "mixed", 0.018, 0.004, 34.0, 6.0, 11.5, 4.8, 0.35, False, 3.4, 20.4, 3.5, 8.0, "440000000000", True, 4.65,
    ),
    GridNode(
        "gd_prd", "广东珠三角负荷区", "广东省", "南方", "广州", 23.13, 113.26, 20,
        775.0, "mixed", 0.023, 0.005, 46.0, 32.0, 6.1, 4.2, 0.35, False, 6.8, 40.8, 5.5, 12.5, "440000000000", False, 4.95,
    ),
    GridNode(
        "gx", "广西", "广西壮族自治区", "南方", "南宁", 22.82, 108.37, 85,
        282.0, "mixed", 0.017, 0.006, 27.0, 1.5, 4.6, 17.5, 0.45, False, 1.2, 7.2, 4.2, 9.5, "450000000000", False, 4.05,
    ),
    GridNode(
        "yn", "云南", "云南省", "南方", "昆明", 24.88, 102.83, 1890,
        295.0, "industrial", 0.006, 0.006, 15.0, 0.5, 0.0, 82.0, 0.45, False, 0.6, 3.6, 4.5, 11.0, "530000000000", False, 3.60,
    ),
    GridNode(
        "gz", "贵州", "贵州省", "南方", "贵阳", 26.65, 106.63, 1070,
        210.0, "mixed", 0.011, 0.011, 37.0, 0.5, 0.0, 22.5, 0.42, False, 1.0, 6.0, 3.2, 7.5, "520000000000", False, 3.80,
    ),
    GridNode(
        "hi", "海南", "海南省", "南方", "海口", 20.04, 110.20, 15,
        58.0, "mixed", 0.020, 0.002, 5.2, 2.5, 2.4, 0.9, 0.35, False, 0.6, 3.6, 0.45, 1.0, "460000000000", False, 4.80,
    ),
)

GRID_NODE_BY_ID: dict[str, GridNode] = {n.node_id: n for n in GRID_NODES}

# 38 节点多城负荷权重代表点 (城市, 纬度, 经度, 负荷权重)：
# 用于 38 节点联合调度负荷体感温度与 29 省现货联动看板负荷气温的统一多点加权口径，避免单省会代表全省/沿海内陆温差失真。
NODE_LOAD_CENTERS: dict[str, tuple[tuple[str, float, float, float], ...]] = {
    "mx_west": (("鄂尔多斯", 39.61, 109.78, 0.55), ("巴彦淖尔", 40.74, 107.39, 0.25), ("乌海", 39.66, 106.79, 0.20)),
    "mx_core": (("呼和浩特", 40.84, 111.75, 0.45), ("包头", 40.66, 109.84, 0.40), ("乌兰察布", 40.99, 113.13, 0.15)),
    "xj_base": (("哈密", 42.83, 93.51, 0.35), ("库尔勒", 41.76, 86.15, 0.35), ("喀什", 39.47, 75.99, 0.30)),
    "xj_load": (("乌鲁木齐", 43.83, 87.62, 0.55), ("克拉玛依", 45.58, 84.89, 0.25), ("伊宁", 43.92, 81.32, 0.20)),
    "gs_hexi": (("酒泉", 39.73, 98.49, 0.55), ("武威", 37.93, 102.64, 0.45)),
    "gs_east": (("兰州", 36.06, 103.83, 0.55), ("天水", 34.58, 105.72, 0.25), ("庆阳", 35.71, 107.64, 0.20)),
    "qh": (("西宁", 36.62, 101.78, 0.68), ("格尔木", 36.41, 94.90, 0.32)),
    "nx": (("银川", 38.49, 106.23, 0.58), ("吴忠", 37.99, 106.20, 0.22), ("中卫", 37.50, 105.20, 0.20)),
    "sn": (("西安", 34.34, 108.94, 0.54), ("榆林", 38.29, 109.73, 0.26), ("宝鸡", 34.36, 107.24, 0.20)),
    "bj": (("北京", 39.90, 116.41, 1.00),),
    "tj": (("天津", 39.13, 117.20, 1.00),),
    "hb_north": (("唐山", 39.63, 118.18, 0.50), ("张家口", 40.82, 114.88, 0.25), ("廊坊", 39.54, 116.70, 0.25)),
    "hb_south": (("石家庄", 38.04, 114.51, 0.36), ("保定", 38.87, 115.46, 0.24), ("邯郸", 36.63, 114.49, 0.22), ("沧州", 38.30, 116.84, 0.18)),
    "sx": (("太原", 37.87, 112.55, 0.38), ("大同", 40.08, 113.30, 0.20), ("运城", 35.03, 111.01, 0.22), ("长治", 36.20, 113.12, 0.20)),
    "sd": (("济南", 36.65, 117.12, 0.24), ("青岛", 36.07, 120.38, 0.28), ("烟台", 37.46, 121.45, 0.24), ("临沂", 35.10, 118.36, 0.24)),
    "md": (("通辽", 43.65, 122.24, 0.36), ("赤峰", 42.26, 118.89, 0.36), ("呼伦贝尔", 49.21, 119.77, 0.28)),
    "ln": (("沈阳", 41.81, 123.43, 0.42), ("大连", 38.91, 121.61, 0.36), ("鞍山", 41.11, 122.99, 0.22)),
    "jl": (("长春", 43.82, 125.32, 0.56), ("吉林市", 43.84, 126.55, 0.24), ("松原", 45.14, 124.83, 0.20)),
    "hl": (("哈尔滨", 45.80, 126.53, 0.50), ("大庆", 46.59, 125.10, 0.28), ("齐齐哈尔", 47.35, 123.92, 0.22)),
    "sh": (("上海", 31.23, 121.47, 1.00),),
    "js_north": (("盐城", 33.35, 120.16, 0.34), ("南通", 31.98, 120.89, 0.36), ("徐州", 34.26, 117.18, 0.30)),
    "js_south": (("南京", 32.06, 118.80, 0.36), ("苏州", 31.30, 120.62, 0.40), ("无锡", 31.57, 120.30, 0.24)),
    "zj": (("杭州", 30.27, 120.16, 0.35), ("宁波", 29.87, 121.55, 0.27), ("温州", 28.00, 120.70, 0.20), ("金华", 29.08, 119.65, 0.18)),
    "ah": (("合肥", 31.82, 117.23, 0.42), ("芜湖", 31.35, 118.38, 0.28), ("阜阳", 32.89, 115.81, 0.30)),
    "fj": (("福州", 26.07, 119.30, 0.34), ("泉州", 24.87, 118.68, 0.44), ("三明", 26.26, 117.64, 0.22)),
    "ha": (("郑州", 34.75, 113.63, 0.36), ("洛阳", 34.62, 112.45, 0.22), ("南阳", 32.99, 112.53, 0.22), ("新乡", 35.30, 113.93, 0.20)),
    "hb_c": (("武汉", 30.59, 114.31, 0.46), ("宜昌", 30.69, 111.29, 0.27), ("襄阳", 32.01, 112.12, 0.27)),
    "hn_c": (("长沙", 28.23, 112.94, 0.44), ("衡阳", 26.89, 112.57, 0.28), ("岳阳", 29.36, 113.13, 0.28)),
    "jx": (("南昌", 28.68, 115.86, 0.38), ("赣州", 25.83, 114.93, 0.30), ("九江", 29.71, 116.00, 0.32)),
    "sc": (("成都", 30.57, 104.07, 0.50), ("绵阳", 31.47, 104.68, 0.18), ("宜宾", 28.75, 104.64, 0.18), ("攀枝花", 26.58, 101.72, 0.14)),
    "cq": (("重庆", 29.56, 106.55, 0.75), ("万州", 30.81, 108.41, 0.25)),
    "xz": (("拉萨", 29.65, 91.17, 0.75), ("日喀则", 29.27, 88.88, 0.25)),
    "gd_wing": (("阳江", 21.86, 111.98, 0.35), ("湛江", 21.27, 110.36, 0.30), ("汕头", 23.35, 116.68, 0.35)),
    "gd_prd": (("广州", 23.13, 113.26, 0.48), ("深圳", 22.54, 114.06, 0.52)),
    "gx": (("南宁", 22.82, 108.37, 0.36), ("柳州", 24.33, 109.42, 0.26), ("桂林", 25.27, 110.29, 0.18), ("钦州", 21.98, 108.65, 0.20)),
    "yn": (("昆明", 24.88, 102.83, 0.44), ("曲靖", 25.49, 103.80, 0.24), ("红河", 23.36, 103.38, 0.16), ("大理", 25.60, 100.27, 0.16)),
    "gz": (("贵阳", 26.65, 106.63, 0.42), ("遵义", 27.73, 106.93, 0.30), ("六盘水", 26.59, 104.83, 0.28)),
    "hi": (("海口", 20.04, 110.20, 0.62), ("三亚", 18.25, 109.51, 0.38)),
}


def load_centers_for_node(node_id: str) -> tuple[tuple[str, float, float, float], ...]:
    """返回单个调度节点的多城负荷加权代表点 (城市, 纬度, 经度, 权重)。"""
    centers = NODE_LOAD_CENTERS.get(node_id)
    if centers:
        return centers
    node = GRID_NODE_BY_ID.get(node_id)
    if node is None:
        return ()
    return ((node.load_city, float(node.load_lat), float(node.load_lon), 1.0),)


def load_centers_for_area(area_code: str) -> tuple[tuple[str, float, float, float], ...]:
    """按节点年用电量加权汇总单个现货交易区的多城负荷代表点（权重归一化至 1.0）。"""
    matched = [n for n in GRID_NODES if n.price_area_code == area_code]
    if not matched:
        return ()
    total_twh = sum(max(n.annual_load_twh, 1.0) for n in matched)
    items: list[tuple[str, float, float, float]] = []
    for node in matched:
        node_share = max(node.annual_load_twh, 1.0) / total_twh
        centers = load_centers_for_node(node.node_id)
        sub_sum = sum(w for _, _, _, w in centers) or 1.0
        for city, lat, lon, w in centers:
            items.append((city, lat, lon, node_share * (w / sub_sum)))
    items.sort(key=lambda x: -x[3])
    return tuple(items)



@dataclass(frozen=True)
class GridCorridor:
    corridor_id: str
    name: str
    from_node: str
    to_node: str
    # uhvdc 为按阶梯爬坡建模的直流送电组
    # ac_tie 为双向联络组，含背靠背直流和省内跨网联络
    # intra_section 为省内新能源汇集断面组
    kind: str
    cap_mw: float  # 正向工程或估算基准 (MW)
    rev_cap_mw: float = 0.0  # 反向输电上限 (MW)，直流通常为 0
    loss_rate: float = 0.04  # 通道线损率
    ramp_ratio_per_h: float = 1.0  # 每小时最大爬坡比例（直流 ~0.35-0.45）
    min_flow_ratio: float = 0.0  # 直流最小稳态运行比例（0 允许停运/低谷压低）
    basis: str = "通道估算"
    note: str = ""
    sources: tuple[str, ...] = ()
    pending: bool = False
    previous_mw: float | None = None
    observed_forward_mw: float = 0.0  # 有公开运行记录的正向功率，仅用于估算调节段


def _read_corridors() -> tuple[tuple[GridCorridor, ...], dict[str, Any], str]:
    raw = Path(__file__).with_name("corridor_reference.json").read_bytes()
    book = json.loads(raw)
    sources = book["sources"]
    routes = book["corridors"]
    if len(routes) != 72 or sum(row.get("kunliulong_mw", 0) for row in routes.values()) != 8000:
        raise ValueError("通道数量或昆柳龙两端容量校验失败")
    edges = []
    for cid, row in routes.items():
        capacity, rev = row["base_mw"], row["reverse_mw"]
        if (not row["sources"] or not set(row["sources"]) <= sources.keys()
                or row["kind"] not in {"ac_tie", "uhvdc", "intra_section"}
                or not 0 < row["ramp_ratio"] <= 1 or not row["note"] or row["from_node"] == row["to_node"]
                or row["from_node"] not in GRID_NODE_BY_ID or row["to_node"] not in GRID_NODE_BY_ID
                or not 0 <= row["loss_rate"] < 1 or not 0 <= row["minimum_ratio"] <= 1
                or not 0 <= row.get("observed_forward_mw", 0) <= capacity
                or capacity <= 0 or rev < 0):
            raise ValueError(f"通道 {cid} 台账无效")
        edges.append(GridCorridor(
            cid, row["name"], row["from_node"], row["to_node"], row["kind"], capacity, rev,
            row["loss_rate"], row["ramp_ratio"], row["minimum_ratio"], row["basis"],
            row["note"], tuple(row["sources"]), row.get("pending", False), row["previous_mw"], row.get("observed_forward_mw", 0),
        ))
    return tuple(edges), sources, hashlib.sha256(raw).hexdigest()[:16]


GRID_CORRIDORS, CORRIDOR_SOURCES, CORRIDOR_VERSION = _read_corridors()

# 台账中归入 ac_tie（双向联络组）但物理上属于异步直流 / 背靠背直流的通道：
# 这些通道可双向功率互济，但不向对端同步电网传递旋转惯量与短路容量支撑（用于 SNSP 同步稳定性校验）。
ASYNC_TIE_CORRIDOR_IDS: frozenset[str] = frozenset(
    {
        "dc_gaoling",  # 东北—华北 高岭背靠背直流
        "dc_debao",    # 川陕 德阳—宝鸡 ±500kV 直流
        "dc_yn_gx",    # 云南—广西 鲁西背靠背/昆柳龙异步联网
        "ac_xz_qh",    # 西藏—青海 ±400kV 青藏直流
        "ac_cq_hb",    # 重庆—湖北 渝鄂 500kV 背靠背柔直
        "ac_fj_gd",    # 福建—广东 闽粤联网背靠背直流
    }
)


# 国家能源局 / 全国新能源消纳监测预警中心官方基准（用于 8760h 回测对账）
OFFICIAL_BENCHMARKS: dict[str, Any] = {
    "2025_full_year": {
        "source": "国家能源局 2026-02-12 & 全国新能源消纳监测预警中心 2026-02-06",
        "total_load_twh": 10368.2,
        "wind_generation_twh": 1130.0,
        "solar_generation_twh": 1170.0,
        "wind_util_hours": 2031,
        "solar_util_hours": 1090,
        "wind_utilization_pct": 94.3,
        "solar_utilization_pct": 94.8,
        "midday_curtail_share_pct": 70.0,  # 10:00-17:00 占全天 >70%
        "spring_autumn_curtail_share_pct": 66.7,  # 春秋季占全年 ~2/3
        "key_provinces_solar_util_pct": {
            "西藏自治区": 64.9,
            "青海省": 83.4,
            "新疆维吾尔自治区": 86.3,
            "甘肃省": 89.6,
        },
        "key_provinces_wind_util_pct": {
            "西藏自治区": 68.6,
        },
    },
    "2026_q1_q3": {
        "source": "国家能源局 2026-10-30 新闻发布会实录",
        "total_load_twh": 8073.4,
        "max_load_gw": 1557.0,
        "wind_generation_twh": 855.4,
        "solar_generation_twh": 1064.2,
        "wind_solar_total_twh": 1919.6,
        "wind_utilization_pct": 92.1,
        "solar_utilization_pct": 93.1,
        "wind_solar_share_of_load_pct": 23.8,
        "storage_pumped_gw": 70.0,
        "storage_bess_gw": 167.0,
        "storage_bess_gwh": 435.0,
        "uhvdc_count": 25,
        "west_to_east_gw": 340.0,
    },
    "2026_11_installed": {
        "source": "国家能源局 2026-12-24 1-11月电力统计",
        "wind_gw": 720.0,
        "solar_gw": 1340.0,
        "hydro_gw": 459.4,
        "thermal_gw": 1608.3,
        "nuclear_gw": 68.6,
    },
}


# 省内切分子节点规则（兼容中英文地名 + 经纬度硬边界）
_MENGDONG_TOKENS = ("呼伦贝尔", "兴安", "通辽", "赤峰", "hulunbuir", "hinggan", "tongliao", "chifeng")
_MX_WEST_TOKENS = ("鄂尔多斯", "巴彦淖尔", "阿拉善", "乌海", "ordos", "bayannur", "alxa", "wuhai")
_JIBEI_TOKENS = ("张家口", "承德", "唐山", "秦皇岛", "廊坊", "zhangjiakou", "chengde", "tangshan", "qinhuangdao", "langfang")
_GS_HEXI_TOKENS = ("酒泉", "嘉峪关", "张掖", "金昌", "武威", "jiuquan", "jiayuguan", "zhangye", "jinchang", "wuwei")
_XJ_BASE_TOKENS = (
    "哈密", "吐鲁番", "巴音郭楞", "阿克苏", "喀什", "和田", "克孜勒苏",
    "hami", "turpan", "bayingolin", "aksu", "kashgar", "hotan", "kizilsu",
)
_JS_NORTH_TOKENS = (
    "盐城", "南通", "连云港", "淮安", "宿迁", "徐州", "扬州", "泰州",
    "yancheng", "nantong", "lianyungang", "huai'an", "huaian", "suqian", "xuzhou", "yangzhou", "taizhou",
)
_GD_PRD_TOKENS = (
    "广州", "深圳", "珠海", "佛山", "东莞", "中山", "惠州", "江门", "肇庆",
    "guangzhou", "shenzhen", "zhuhai", "foshan", "dongguan", "zhongshan", "huizhou", "jiangmen", "zhaoqing",
)

_PROVINCE_DEFAULT_NODE: dict[str, str] = {
    "北京市": "bj",
    "天津市": "tj",
    "山西省": "sx",
    "山东省": "sd",
    "辽宁省": "ln",
    "吉林省": "jl",
    "黑龙江省": "hl",
    "上海市": "sh",
    "浙江省": "zj",
    "安徽省": "ah",
    "福建省": "fj",
    "河南省": "ha",
    "湖北省": "hb_c",
    "湖南省": "hn_c",
    "江西省": "jx",
    "四川省": "sc",
    "重庆市": "cq",
    "西藏自治区": "xz",
    "广西壮族自治区": "gx",
    "云南省": "yn",
    "贵州省": "gz",
    "海南省": "hi",
    "陕西省": "sn",
    "青海省": "qh",
    "宁夏回族自治区": "nx",
}


def grid_region_for_province(province: str, *, city: str = "", lon: float | None = None) -> str:
    """将标准省份（含蒙西/蒙东切分）映射到 8 大真实电网区域。"""
    p = (province or "").strip()
    if p == "内蒙古自治区":
        c_low = (city or "").lower()
        if any(tok in c_low for tok in _MENGDONG_TOKENS) or (not c_low and lon is not None and lon >= 117.5):
            return "东北"
        return "蒙西"
    nid = _PROVINCE_DEFAULT_NODE.get(p)
    if nid and nid in GRID_NODE_BY_ID:
        return GRID_NODE_BY_ID[nid].grid_region
    if p == "新疆维吾尔自治区" or p == "甘肃省":
        return "西北"
    if p == "河北省":
        return "华北"
    if p == "江苏省":
        return "华东"
    if p == "广东省":
        return "南方"
    return "华东"


def assign_location_to_node(
    province: str,
    city: str = "",
    district: str = "",
    lat: float | None = None,
    lon: float | None = None,
) -> str | None:
    """将任意场站或区县确定性地分配到全国 38 个真实调度节点之一（港澳台返回 None）。"""
    p = (province or "").strip()
    if p in {"台湾省", "香港特别行政区", "澳门特别行政区"}:
        return None
    if p in _PROVINCE_DEFAULT_NODE:
        return _PROVINCE_DEFAULT_NODE[p]

    loc_low = f"{city or ''} {district or ''}".lower()
    f_lat = float(lat) if lat is not None else None
    f_lon = float(lon) if lon is not None else None

    if p == "内蒙古自治区":
        if any(t in loc_low for t in _MENGDONG_TOKENS):
            return "md"
        if any(t in loc_low for t in _MX_WEST_TOKENS):
            return "mx_west"
        if f_lon is not None:
            if f_lon >= 117.5:
                return "md"
            if f_lon <= 110.2:
                return "mx_west"
        return "mx_core"

    if p == "河北省":
        if any(t in loc_low for t in _JIBEI_TOKENS):
            return "hb_north"
        if f_lat is not None and f_lat >= 39.25:
            return "hb_north"
        return "hb_south"

    if p == "甘肃省":
        if any(t in loc_low for t in _GS_HEXI_TOKENS):
            return "gs_hexi"
        if f_lon is not None and f_lon <= 103.3:
            return "gs_hexi"
        return "gs_east"

    if p == "新疆维吾尔自治区":
        if any(t in loc_low for t in _XJ_BASE_TOKENS):
            return "xj_base"
        if f_lon is not None and f_lat is not None:
            # 哈密/吐鲁番以东或南疆 (lat < 42.5) 归基地送出节点，乌昌/克拉玛依/塔城/阿勒泰/伊犁归乌昌北疆中心
            if f_lon >= 89.2 or f_lat <= 42.3:
                return "xj_base"
        return "xj_load"

    if p == "江苏省":
        if any(t in loc_low for t in _JS_NORTH_TOKENS):
            return "js_north"
        if f_lat is not None and f_lat >= 32.15:
            return "js_north"
        return "js_south"

    if p == "广东省":
        if any(t in loc_low for t in _GD_PRD_TOKENS):
            return "gd_prd"
        if f_lat is not None and f_lon is not None:
            if 22.0 <= f_lat <= 23.7 and 112.4 <= f_lon <= 114.6:
                return "gd_prd"
        return "gd_wing"

    return None


def assign_station_to_node(station: dict[str, Any]) -> str | None:
    return assign_location_to_node(
        province=str(station.get("province") or ""),
        city=str(station.get("city") or ""),
        district=str(station.get("district") or ""),
        lat=station.get("latitude"),
        lon=station.get("longitude"),
    )


def assign_county_to_node(county: dict[str, Any]) -> str | None:
    return assign_location_to_node(
        province=str(county.get("province") or ""),
        city=str(county.get("city") or ""),
        district=str(county.get("county") or county.get("district") or ""),
        lat=county.get("latitude") if county.get("latitude") is not None else county.get("lat"),
        lon=county.get("longitude") if county.get("longitude") is not None else county.get("lon"),
    )
