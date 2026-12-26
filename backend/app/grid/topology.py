"""中国真实同步电网拓扑：8 大电网区域、38 个调度子节点、60 条特高压直流/省间交流/省内窝电断面与官方基准。

设计说明：
1. 纠正地理大区与真实同步电网的错位：
   - 蒙西独立成区（内蒙古电力集团，非西北主网）；
   - 蒙东归东北电网；
   - 江西归华中电网；
   - 西藏归西南电网；
   - 广东/广西/云南/贵州/海南归南方电网。
2. 在 33 个省级/电网区基础上，将 5 个全国最典型的新能源窝电省份拆出「基地送出子节点 → 省内负荷中心」断面：
   - 新疆：疆东/南疆沙戈荒基地 (xj_base) → 乌昌负荷中心 (xj_load)
   - 甘肃：河西走廊基地 (gs_hexi) → 兰白/陇东中心 (gs_east)
   - 蒙西：西部基地群 (mx_west) → 呼包鄂东负荷中心 (mx_core)
   - 江苏：苏北风光集群 (js_north) → 苏南过江负荷中心 (js_south)
   - 广东：粤东西海风两翼 (gd_wing) → 珠三角负荷中心 (gd_prd)
   （河北本身已按真实电网切分为冀北 hb_north 与河北南网 hb_south）。
3. 全网电源与负荷基准严格对齐国家能源局 2025 全年与 2026 年前三季度/11 月底官方统计：
   - 全社会年化用电量 ~10,650 TWh（2025 年 10,368 TWh，2026 Q1-Q3 8,073 TWh）
   - 常规煤气火电 ~1,585 GW、常规水电 ~389 GW、核电 ~68.6 GW、抽蓄 ~70 GW、新型储能 ~167 GW / 435 GWh
   - 25 条在运特高压直流（含 2025-2026 投运的陇东-山东、宁夏-湖南、哈密-重庆、金上-湖北、陕西-安徽）+ 同步网省间交流断面 + 5 条省内窝电断面。
"""

from __future__ import annotations

from dataclasses import dataclass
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
        155.0, "industrial", 0.005, 0.006, 46.0, 1.0, 0.0, 4.5, 0.35, False, 0.0, 0.0, 12.5, 42.0, "650000000000", True, 3.15,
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


@dataclass(frozen=True)
class GridCorridor:
    corridor_id: str
    name: str
    from_node: str
    to_node: str
    # uhvdc: 特高压直流（单向或主送受，带阶梯爬坡与高电压线损）
    # ac_tie: 同步网内省间交流联络断面（双向灵活互济）
    # intra_section: 省内新能源窝电送出断面（双向但送出受限）
    kind: str
    cap_mw: float  # 正向额定/有效输电上限 (MW)
    rev_cap_mw: float = 0.0  # 反向输电上限 (MW)，直流通常为 0
    loss_rate: float = 0.04  # 通道线损率
    ramp_ratio_per_h: float = 1.0  # 每小时最大爬坡比例（直流 ~0.35-0.45）
    min_flow_ratio: float = 0.0  # 直流最小稳态运行比例（0 允许停运/低谷压低）


# 全国 72 条核心输电走廊：覆盖 25 条在运特高压直流（含 2025-2026 新投产通道与最小换相/中长期送电基荷）+ 同步网省间交流断面 + 5 条省内窝电断面
GRID_CORRIDORS: tuple[GridCorridor, ...] = (
    # -------------------- A. 省内核心新能源窝电断面（5 条） --------------------
    GridCorridor("sec_xj", "新疆东/南疆↔乌昌/准东750kV断面", "xj_base", "xj_load", "intra_section", 17500, 10500, 0.025),
    GridCorridor("sec_gs", "甘肃河西走廊→兰白750kV断面", "gs_hexi", "gs_east", "intra_section", 15000, 5000, 0.025),
    GridCorridor("sec_mx", "蒙西西部基地→呼包负荷断面", "mx_west", "mx_core", "intra_section", 18000, 8000, 0.020),
    GridCorridor("sec_js", "江苏苏北→苏南过江500kV断面", "js_north", "js_south", "intra_section", 19000, 12000, 0.018),
    GridCorridor("sec_gd", "广东东西两翼海风→珠三角断面", "gd_wing", "gd_prd", "intra_section", 20000, 10000, 0.018),

    # -------------------- B. 跨区特高压直流 UHVDC（2026 年在运主干，含最小换相/年度基荷底线） --------------------
    # 新疆外送（昌吉准东→古泉 ±1100kV + 哈密南→郑州 + 哈密北→重庆）
    GridCorridor("dc_jiquan", "昌吉—古泉 ±1100kV 特高压直流", "xj_load", "ah", "uhvdc", 11200, 0, 0.055, 0.35, 0.28),
    GridCorridor("dc_hazheng", "哈密南—郑州 ±800kV 特高压直流", "xj_base", "ha", "uhvdc", 7600, 0, 0.050, 0.35, 0.28),
    GridCorridor("dc_hayu", "哈密北—重庆 ±800kV 特高压直流（2025投运）", "xj_base", "cq", "uhvdc", 7600, 0, 0.050, 0.35, 0.25),
    # 甘肃外送（祁韶 + 2025 投运陇东—山东）
    GridCorridor("dc_qishao", "酒泉—湖南 ±800kV 祁韶特高压直流", "gs_hexi", "hn_c", "uhvdc", 6800, 0, 0.050, 0.35, 0.25),
    GridCorridor("dc_longlu", "陇东—山东 ±800kV 特高压直流（2025投运）", "gs_east", "sd", "uhvdc", 7200, 0, 0.045, 0.35, 0.22),
    # 青海外送（青豫直流，纯绿电通道）
    GridCorridor("dc_qingyu", "青海—河南 ±800kV 绿电特高压直流", "qh", "ha", "uhvdc", 6500, 0, 0.048, 0.38, 0.14),
    # 宁夏外送（银东 + 灵绍 + 2025 投运宁夏—湖南）
    GridCorridor("dc_yindong", "宁东—山东 ±660kV 直流", "nx", "sd", "uhvdc", 3800, 0, 0.045, 0.40, 0.25),
    GridCorridor("dc_lingshao", "灵州—绍兴 ±800kV 特高压直流", "nx", "zj", "uhvdc", 7200, 0, 0.048, 0.35, 0.25),
    GridCorridor("dc_ningxiang", "宁夏—湖南 ±800kV 沙戈荒特高压直流（2025投运）", "nx", "hn_c", "uhvdc", 7200, 0, 0.048, 0.38, 0.20),
    # 陕西外送（陕武 + 2026 投运陕皖）
    GridCorridor("dc_shanwu", "陕北—武汉 ±800kV 特高压直流", "sn", "hb_c", "uhvdc", 7200, 0, 0.042, 0.38, 0.22),
    GridCorridor("dc_shanwan", "陕北—安徽 ±800kV 特高压直流（2026投运）", "sn", "ah", "uhvdc", 7200, 0, 0.045, 0.38, 0.20),
    # 蒙西外送（上海庙—山东 + 锡盟—江苏 + 蒙西—华北特高压交流/直流通道）
    GridCorridor("dc_zhaoyi", "上海庙—山东 ±800kV 昭沂特高压直流", "mx_west", "sd", "uhvdc", 9000, 0, 0.045, 0.35, 0.25),
    GridCorridor("dc_xitai", "锡盟—泰州 ±800kV 特高压直流", "mx_core", "js_north", "uhvdc", 9000, 0, 0.045, 0.35, 0.25),
    GridCorridor("ac_mx_hb", "蒙西—冀北/京津唐 1000kV/500kV 东送通道", "mx_core", "hb_north", "ac_tie", 13000, 4000, 0.030),
    GridCorridor("ac_mx_sx", "蒙西—山西 1000kV 特高压交流通道", "mx_west", "sx", "ac_tie", 7500, 3500, 0.025),
    # 蒙东/东北外送（扎青直流 + 鲁固直流 + 高岭背靠背）
    GridCorridor("dc_zhaqing", "扎鲁特—青州 ±800kV 特高压直流", "md", "sd", "uhvdc", 8800, 0, 0.045, 0.35, 0.22),
    GridCorridor("dc_lugu", "呼伦贝尔—辽宁 ±500kV 伊敏/鲁固外送通道", "md", "ln", "ac_tie", 6500, 2000, 0.030),
    GridCorridor("dc_gaoling", "东北—华北 高岭背靠背/绥中联网通道", "ln", "hb_north", "ac_tie", 4800, 2500, 0.030),
    # 山西外送（雁淮直流 + 晋东南—南阳特高压交流 + 晋电入京冀）
    GridCorridor("dc_yanhuai", "雁门关—淮安 ±800kV 特高压直流", "sx", "js_north", "uhvdc", 7200, 0, 0.042, 0.38, 0.22),
    GridCorridor("ac_sx_ha", "晋东南—南阳—荆门 1000kV 特高压交流", "sx", "ha", "ac_tie", 5500, 3000, 0.025),
    GridCorridor("ac_sx_hbs", "山西—河北南网 1000kV/500kV 外送通道", "sx", "hb_south", "ac_tie", 11000, 4000, 0.022),
    GridCorridor("ac_sx_bj", "山西—冀北/京津 500kV 通道", "sx", "hb_north", "ac_tie", 6500, 3000, 0.022),
    # 四川/西藏水风光外送（白江/白浙/锦苏/复奉/宾金/雅中-江西 + 2025 投运金上-湖北 + 德宝）
    GridCorridor("dc_jinshang", "金上—湖北 ±800kV 特高压直流（2025投运）", "sc", "hb_c", "uhvdc", 7200, 0, 0.048, 0.38, 0.12),
    GridCorridor("dc_sc_js", "锦屏/白鹤滩—江苏 ±800kV 特高压直流群", "sc", "js_south", "uhvdc", 14200, 0, 0.050, 0.38, 0.15),
    GridCorridor("dc_sc_zj", "溪洛渡/白鹤滩—浙江 ±800kV 特高压直流群", "sc", "zj", "uhvdc", 14200, 0, 0.050, 0.38, 0.15),
    GridCorridor("dc_sc_sh", "向家坝—上海 ±800kV 复奉特高压直流", "sc", "sh", "uhvdc", 6000, 0, 0.050, 0.38, 0.15),
    GridCorridor("dc_sc_jx", "雅中—江西 ±800kV 特高压直流", "sc", "jx", "uhvdc", 7200, 0, 0.048, 0.38, 0.12),
    GridCorridor("dc_debao", "德阳—宝鸡 ±500kV 直流（川陕互济）", "sc", "sn", "ac_tie", 2800, 2800, 0.035),
    # 华中三峡外送华东/广东
    GridCorridor("dc_hb_sh", "葛洲坝/龙政/林枫—华东(沪苏)直流群", "hb_c", "sh", "uhvdc", 6000, 0, 0.040, 0.42, 0.12),
    GridCorridor("dc_hb_js", "龙泉—政平 ±500kV 直流", "hb_c", "js_south", "uhvdc", 3000, 0, 0.038, 0.42, 0.12),
    GridCorridor("dc_hb_gd", "三峡—广东 ±500kV 江城直流", "hb_c", "gd_prd", "uhvdc", 2800, 0, 0.042, 0.42, 0.12),
    # 南方电网西电东送直流群（云南/贵州 → 广东/广西，按真实西电东送日阶梯计划爬坡率约束）
    GridCorridor("dc_yn_gd", "云南—广东 特高压直流群（楚穗/普侨/新东/昆柳龙等）", "yn", "gd_prd", "uhvdc", 29500, 0, 0.048, 0.14, 0.22),
    GridCorridor("dc_yn_gx", "云南—广西 昆柳龙/鲁西交直流通道", "yn", "gx", "ac_tie", 5500, 2500, 0.032),
    GridCorridor("dc_gz_gd", "贵州—广东 ±500kV 高肇/兴安及交流西电东送通道", "gz", "gd_prd", "uhvdc", 12500, 0, 0.040, 0.16, 0.18),
    GridCorridor("ac_gz_gx", "贵州—广西 500kV 联络断面", "gz", "gx", "ac_tie", 3800, 2500, 0.025),
    GridCorridor("ac_gx_gd", "广西—广东 500kV 东送断面", "gx", "gd_wing", "ac_tie", 9500, 4000, 0.025),
    GridCorridor("ac_gd_hi", "广东—海南 500kV 海底电缆联网通道", "gd_wing", "hi", "ac_tie", 1200, 600, 0.030),

    # -------------------- C. 同步网内省间交流互济断面（双向） --------------------
    # 西北 750kV 主网环网
    GridCorridor("ac_xj_gs", "新疆—甘肃 750kV 联网四通道断面", "xj_base", "gs_hexi", "ac_tie", 6800, 4500, 0.030),
    GridCorridor("ac_qh_gs", "青海—甘肃 750kV 省间交流断面", "qh", "gs_east", "ac_tie", 7200, 5500, 0.025),
    GridCorridor("ac_gs_nx", "甘肃—宁夏 750kV 省间交流断面", "gs_east", "nx", "ac_tie", 5500, 5500, 0.022),
    GridCorridor("ac_gs_sn", "甘肃—陕西 750kV 省间交流断面", "gs_east", "sn", "ac_tie", 6500, 5000, 0.025),
    GridCorridor("ac_nx_sn", "宁夏—陕西 750kV 省间交流断面", "nx", "sn", "ac_tie", 5500, 4500, 0.022),
    # 西南川渝藏联网（含川渝 1000kV 特高压交流 + 青藏/川藏联网）
    GridCorridor("ac_xz_sc", "西藏—四川 500kV 川藏联网通道", "xz", "sc", "ac_tie", 650, 1100, 0.040),
    GridCorridor("ac_xz_qh", "西藏—青海 ±400kV 青藏直流（丰水外送/枯水受电）", "xz", "qh", "ac_tie", 550, 1000, 0.045),
    GridCorridor("ac_sc_cq", "四川—重庆 1000kV/500kV 特高压交流环网", "sc", "cq", "ac_tie", 11500, 5000, 0.020),
    GridCorridor("ac_cq_hb", "重庆—湖北 500kV 渝鄂背靠背柔直通道", "cq", "hb_c", "ac_tie", 4500, 4500, 0.025),
    # 华北 1000kV/500kV 同步网（京津/冀南多向进京环网 + 真实冀北张承送出断面约束）
    GridCorridor("ac_hbn_bj", "冀北—北京 500kV/张北柔直进京通道", "hb_north", "bj", "ac_tie", 12500, 4000, 0.018),
    GridCorridor("ac_tj_bj", "天津—北京 500kV/1000kV 进京联络断面", "tj", "bj", "ac_tie", 6500, 4500, 0.015),
    GridCorridor("ac_hbs_bj", "河北南网—北京 1000kV/500kV 进京通道", "hb_south", "bj", "ac_tie", 8000, 4000, 0.018),
    GridCorridor("ac_hbn_tj", "冀北—天津 500kV 通道", "hb_north", "tj", "ac_tie", 7500, 4000, 0.018),
    GridCorridor("ac_hbn_hbs", "冀北—河北南网 1000kV/500kV 通道", "hb_north", "hb_south", "ac_tie", 6500, 5000, 0.020),
    GridCorridor("ac_hbs_sd", "河北南网—山东 1000kV 特高压交流双环网", "hb_south", "sd", "ac_tie", 10500, 9500, 0.020),
    GridCorridor("ac_tj_sd", "天津—山东 1000kV 特高压交流通道", "tj", "sd", "ac_tie", 6500, 6500, 0.020),
    # 东北 500kV 同步网
    GridCorridor("ac_hl_jl", "黑龙江—吉林 500kV 断面", "hl", "jl", "ac_tie", 7500, 4000, 0.022),
    GridCorridor("ac_jl_ln", "吉林—辽宁 500kV 断面", "jl", "ln", "ac_tie", 7000, 4500, 0.022),
    GridCorridor("ac_md_jl", "蒙东—吉林 500kV 联络断面", "md", "jl", "ac_tie", 4000, 3000, 0.022),
    # 华东 1000kV 特高压交流环网
    GridCorridor("ac_ah_jss", "安徽—江苏(苏南) 1000kV/500kV 皖电东送通道", "ah", "js_south", "ac_tie", 13000, 9000, 0.018),
    GridCorridor("ac_ah_zj", "安徽—浙江 1000kV 特高压交流通道", "ah", "zj", "ac_tie", 11000, 8000, 0.018),
    GridCorridor("ac_jss_sh", "江苏(苏南)—上海 1000kV/500kV 通道", "js_south", "sh", "ac_tie", 15000, 6000, 0.015),
    GridCorridor("ac_zj_sh", "浙江—上海 1000kV/500kV 通道", "zj", "sh", "ac_tie", 9500, 7000, 0.015),
    GridCorridor("ac_jss_zj", "江苏(苏南)—浙江 1000kV/500kV 通道", "js_south", "zj", "ac_tie", 10500, 9500, 0.015),
    GridCorridor("ac_fj_zj", "福建—浙江 1000kV 榕浙特高压交流通道", "fj", "zj", "ac_tie", 8000, 6000, 0.020),
    GridCorridor("ac_fj_gd", "福建—广东 闽粤联网背靠背直流", "fj", "gd_wing", "ac_tie", 2000, 2000, 0.025),
    # 华中 1000kV/500kV 同步网
    GridCorridor("ac_ha_hb", "河南—湖北 1000kV/500kV 联络断面", "ha", "hb_c", "ac_tie", 8500, 8500, 0.020),
    GridCorridor("ac_hb_hn", "湖北—湖南 1000kV/500kV 联络断面", "hb_c", "hn_c", "ac_tie", 9500, 7500, 0.020),
    GridCorridor("ac_hb_jx", "湖北—江西 1000kV/500kV 联络断面", "hb_c", "jx", "ac_tie", 8000, 6500, 0.020),
    GridCorridor("ac_hn_jx", "湖南—江西 1000kV 潇湘—南昌特高压交流", "hn_c", "jx", "ac_tie", 6500, 6500, 0.020),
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
