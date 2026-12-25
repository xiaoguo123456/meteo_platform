"""全国真实电网分区、100m风电/POA光伏物理模型与 38 节点跨区联合调度引擎单元测试。"""

from __future__ import annotations

import unittest

import numpy as np

from app.grid import calibration, dispatch, physics, topology


class GridDispatchTestCase(unittest.TestCase):
    def test_wind_air_density_and_solar_poa_physics(self) -> None:
        # 1) 同风速下高海拔（拉萨 3700m）空气密度低，出力应明显低于海平面
        cf_sea = physics.wind_cf_100m(8.0, elevation_m=0.0, temperature_c=15.0)
        cf_tibet = physics.wind_cf_100m(8.0, elevation_m=3700.0, temperature_c=5.0)
        self.assertIsNotNone(cf_sea)
        self.assertIsNotNone(cf_tibet)
        assert cf_sea is not None and cf_tibet is not None
        self.assertGreater(cf_sea, cf_tibet)
        self.assertLess(cf_tibet / cf_sea, 0.85)
        self.assertEqual(physics.wind_cf_100m(2.0), 0.0)
        self.assertEqual(physics.wind_cf_100m(27.0, is_offshore=False), 0.0)

        # 2) 北方冬季正午：倾角面 POA 增益应使出力显著高于水平面简单比值，且夜间为 0、受逆变器交流上限削峰
        winter_noon = physics.solar_cf_poa(480.0, "2026-01-15T13:00", latitude=40.0, longitude=116.0, temperature_c=-2.0)
        night_cf = physics.solar_cf_poa(0.0, "2026-01-15T02:00", latitude=40.0, longitude=116.0)
        extreme_cf = physics.solar_cf_poa(1100.0, "2026-06-21T13:00", latitude=36.0, longitude=102.0, temperature_c=10.0)
        self.assertEqual(night_cf, 0.0)
        self.assertIsNotNone(winter_noon)
        assert winter_noon is not None and extreme_cf is not None
        self.assertGreater(winter_noon, 0.42)
        self.assertLessEqual(extreme_cf, 1.0 / 1.15 + 1e-6)

    def test_topology_real_sync_grids_and_subprovincial_routing(self) -> None:
        # 8 大真实电网区 + 38 节点 + 70 走廊完整性校验
        self.assertEqual(len(topology.GRID_REGION_ORDER), 8)
        self.assertEqual(len(topology.GRID_NODES), 38)
        self.assertGreaterEqual(len(topology.GRID_CORRIDORS), 65)
        nids = set(topology.GRID_NODE_BY_ID.keys())
        for cor in topology.GRID_CORRIDORS:
            self.assertIn(cor.from_node, nids)
            self.assertIn(cor.to_node, nids)

        # 验证纠正后的真实同步电网归属（蒙西独立、蒙东归东北、江西归华中、西藏归西南、滇黔归南方）
        self.assertEqual(topology.GRID_NODE_BY_ID["mx_west"].grid_region, "蒙西")
        self.assertEqual(topology.GRID_NODE_BY_ID["md"].grid_region, "东北")
        self.assertEqual(topology.GRID_NODE_BY_ID["jx"].grid_region, "华中")
        self.assertEqual(topology.GRID_NODE_BY_ID["xz"].grid_region, "西南")
        self.assertEqual(topology.GRID_NODE_BY_ID["yn"].grid_region, "南方")
        self.assertEqual(topology.GRID_NODE_BY_ID["gz"].grid_region, "南方")

        # 验证中英文地名 + 经纬度兜底对 6 组省内送出/负荷切分的确定性映射
        cases = [
            ({"province": "甘肃省", "city": "Jiuquan", "latitude": 39.7, "longitude": 98.5}, "gs_hexi"),
            ({"province": "甘肃省", "city": "庆阳市", "latitude": 35.7, "longitude": 107.6}, "gs_east"),
            ({"province": "新疆维吾尔自治区", "city": "Hami", "latitude": 42.8, "longitude": 93.5}, "xj_base"),
            ({"province": "新疆维吾尔自治区", "city": "Changji AP", "latitude": 44.0, "longitude": 87.3}, "xj_load"),
            ({"province": "内蒙古自治区", "city": "Tongliao", "latitude": 43.6, "longitude": 122.2}, "md"),
            ({"province": "内蒙古自治区", "city": "Ordos", "latitude": 39.6, "longitude": 109.8}, "mx_west"),
            ({"province": "内蒙古自治区", "city": "乌兰察布市", "latitude": 41.0, "longitude": 113.1}, "mx_core"),
            ({"province": "河北省", "city": "Zhangjiakou", "latitude": 40.8, "longitude": 114.9}, "hb_north"),
            ({"province": "河北省", "city": "石家庄市", "latitude": 38.0, "longitude": 114.5}, "hb_south"),
            ({"province": "江苏省", "city": "Yancheng", "latitude": 33.4, "longitude": 120.2}, "js_north"),
            ({"province": "江苏省", "city": "苏州市", "latitude": 31.3, "longitude": 120.6}, "js_south"),
            ({"province": "广东省", "city": "阳江市", "latitude": 21.8, "longitude": 111.9}, "gd_wing"),
            ({"province": "广东省", "city": "Guangzhou", "latitude": 23.1, "longitude": 113.3}, "gd_prd"),
        ]
        for st, expected in cases:
            self.assertEqual(topology.assign_station_to_node(st), expected)

    def test_lp_dispatch_corridor_bottleneck_storage_and_ramping(self) -> None:
        # 构造最小双节点电网（送端基地 A -> 受端负荷中心 B）验证通道容量、储能削峰、直流爬坡与功率守恒
        node_a = topology.GridNode(
            "a", "送端基地", "甘肃省", "西北", "酒泉", 39.7, 98.5, 1400,
            20.0, "industrial", 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 0.0, 0.0,
        )
        node_a_with_bess = topology.GridNode(
            "a", "送端基地", "甘肃省", "西北", "酒泉", 39.7, 98.5, 1400,
            20.0, "industrial", 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 4.0, 12.0,
        )
        node_b = topology.GridNode(
            "b", "受端中心", "山东省", "华北", "济南", 36.6, 117.1, 60,
            150.0, "mixed", 0.0, 0.0, 25.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 0.0, 0.0,
        )
        ts = [f"2026-04-15T{h:02d}:00" for h in range(24)]
        # 送端午间光伏爆发 9,000 MW，本地仅 2,000 MW 负荷；受端负荷 15,000 MW
        loads = {"a": np.full(24, 2000.0), "b": np.full(24, 15000.0)}
        solar_curve = np.array([
            0, 0, 0, 0, 0, 0, 200, 1200, 3500, 6200, 8200, 9000,
            9000, 8400, 6500, 3800, 1500, 300, 0, 0, 0, 0, 0, 0,
        ], dtype=float)
        wind = {"a": np.full(24, 500.0), "b": np.zeros(24)}
        sc = {"a": solar_curve, "b": np.zeros(24)}
        dpv = {"a": np.zeros(24), "b": np.zeros(24)}
        mr = {"a": np.full(24, 500.0), "b": np.full(24, 4000.0)}
        cm = {"a": np.full(24, 2000.0), "b": np.full(24, 22000.0)}

        # 场景 1：窄通道 3,000 MW（带 0.4 直流爬坡约束）
        cor_narrow = (topology.GridCorridor("dc_ab", "A-B直流", "a", "b", "uhvdc", 3000.0, 0.0, 0.05, 0.40),)
        r_narrow = dispatch.solve_dispatch_window(
            timestamps=ts, loads_mw=loads, wind_avail_mw=wind, solar_cent_avail_mw=sc,
            solar_dpv_avail_mw=dpv, must_run_mw=mr, conv_max_mw=cm,
            nodes=(node_a, node_b), corridors=cor_narrow,
        )
        curt_narrow = float(np.sum(r_narrow["nodes"]["a"]["solar_cent_curtail_mw"] + r_narrow["nodes"]["a"]["wind_curtail_mw"]))
        self.assertGreater(curt_narrow, 10000.0)

        # 验证特高压直流小时爬坡严格受限
        dc_flow = r_narrow["corridors"]["dc_ab"]
        max_ramp = float(np.max(np.abs(np.diff(dc_flow))))
        eff_cap = 3000.0 * dispatch.DispatchParams().corridor_avail_uhvdc
        self.assertLessEqual(max_ramp, eff_cap * 0.40 * dispatch.DispatchParams().uhvdc_ramp_scale + 1e-3)

        # 验证节点逐小时严格功率守恒
        for nid in ("a", "b"):
            nd = r_narrow["nodes"][nid]
            lhs = nd["wind_actual_mw"] + nd["solar_cent_actual_mw"] + nd["solar_dpv_actual_mw"] + nd["conv_mw"] + nd["unserved_mw"] + nd["storage_dis_mw"] - nd["storage_chg_mw"] - nd["net_export_mw"]
            self.assertLess(float(np.max(np.abs(lhs - nd["load_mw"]))), 1e-2)

        # 场景 2：拓宽通道到 7,500 MW -> 弃电大幅下降
        cor_wide = (topology.GridCorridor("dc_ab", "A-B直流", "a", "b", "uhvdc", 7500.0, 0.0, 0.05, 0.40),)
        r_wide = dispatch.solve_dispatch_window(
            timestamps=ts, loads_mw=loads, wind_avail_mw=wind, solar_cent_avail_mw=sc,
            solar_dpv_avail_mw=dpv, must_run_mw=mr, conv_max_mw=cm,
            nodes=(node_a, node_b), corridors=cor_wide,
        )
        curt_wide = float(np.sum(r_wide["nodes"]["a"]["solar_cent_curtail_mw"] + r_wide["nodes"]["a"]["wind_curtail_mw"]))
        self.assertLess(curt_wide, curt_narrow * 0.40)

        # 场景 3：窄通道 + 送端配建 4GW/12GWh 储能 -> 午间充电削峰、晚间放电，显著减少弃电
        r_bess = dispatch.solve_dispatch_window(
            timestamps=ts, loads_mw=loads, wind_avail_mw=wind, solar_cent_avail_mw=sc,
            solar_dpv_avail_mw=dpv, must_run_mw=mr, conv_max_mw=cm,
            nodes=(node_a_with_bess, node_b), corridors=cor_narrow,
        )
        curt_bess = float(np.sum(r_bess["nodes"]["a"]["solar_cent_curtail_mw"] + r_bess["nodes"]["a"]["wind_curtail_mw"]))
        self.assertLess(curt_bess, curt_narrow - 4000.0)
        self.assertGreater(float(np.sum(r_bess["nodes"]["a"]["storage_chg_mw"])), 4000.0)

    def test_lp_unconditional_feasibility_under_extreme_must_run(self) -> None:
        # 当极端低负荷下必开煤电超过本地负荷+通道上限时，求解器不得无解，必须先 100% 弃风光再启用紧急深调段
        node = topology.GridNode(
            "x", "孤立供热节点", "黑龙江省", "东北", "哈尔滨", 45.8, 126.5, 150,
            100.0, "heating_north", 0.0, 0.0, 20.0, 0.0, 0.0, 0.0, 0.0, True, 0.0, 0.0, 0.0, 0.0,
        )
        ts = [f"2026-02-18T{h:02d}:00" for h in range(6)]
        res = dispatch.solve_dispatch_window(
            timestamps=ts,
            loads_mw={"x": np.full(6, 5000.0)},
            wind_avail_mw={"x": np.full(6, 3000.0)},
            solar_cent_avail_mw={"x": np.zeros(6)},
            solar_dpv_avail_mw={"x": np.zeros(6)},
            must_run_mw={"x": np.full(6, 7000.0)},
            conv_max_mw={"x": np.full(6, 15000.0)},
            nodes=(node,),
            corridors=(),
        )
        nd = res["nodes"]["x"]
        self.assertAlmostEqual(float(np.sum(nd["wind_actual_mw"])), 0.0, places=2)
        self.assertAlmostEqual(float(np.max(nd["conv_mw"])), 5000.0, places=2)


if __name__ == "__main__":
    unittest.main()
