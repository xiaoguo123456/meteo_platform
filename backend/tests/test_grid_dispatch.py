"""全国真实电网分区、100m风电/POA光伏物理模型与 38 节点跨区联合调度引擎单元测试。"""

from __future__ import annotations

import unittest

import numpy as np

from app.config import Settings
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

        # 3) 气象输入含 NaN（温度/气压缺测）时，空气密度与风电出力必须严格有限，不向 LP 传播 NaN
        cf_nan_guard = physics.wind_cf_100m_vec(
            np.array([8.0, 9.0, float("nan")]),
            temperature_c=np.array([float("nan"), 10.0, 15.0]),
            surface_pressure_hpa=np.array([1010.0, float("nan"), 1000.0]),
            elevation_m=500.0,
        )
        self.assertTrue(bool(np.isfinite(cf_nan_guard).all()))
        self.assertGreater(float(cf_nan_guard[0]), 0.1)
        self.assertEqual(float(cf_nan_guard[2]), 0.0)

        # 4) 晴空理论短波辐射（Ineichen-Perez）：夜间严格为 0，夏季高于冬季，高海拔高于海平面，且新疆正午晚于江苏约 2 小时
        ts_winter = [f"2026-12-22T{h:02d}:00" for h in range(24)]
        ts_summer = [f"2026-06-21T{h:02d}:00" for h in range(24)]
        cs_js_win = physics.clear_sky_ghi_vec(ts_winter, latitude=32.5, longitude=120.0, elevation_m=10.0)
        cs_js_sum = physics.clear_sky_ghi_vec(ts_summer, latitude=32.5, longitude=120.0, elevation_m=10.0)
        cs_qh_high = physics.clear_sky_ghi_vec(ts_winter, latitude=36.5, longitude=95.0, elevation_m=3000.0)
        cs_qh_sea = physics.clear_sky_ghi_vec(ts_winter, latitude=36.5, longitude=95.0, elevation_m=0.0)
        cs_xj_win = physics.clear_sky_ghi_vec(ts_winter, latitude=43.8, longitude=87.6, elevation_m=800.0)
        self.assertEqual(float(cs_js_win[0]), 0.0)
        self.assertEqual(float(cs_js_win[23]), 0.0)
        self.assertGreater(float(np.max(cs_js_win)), 480.0)
        self.assertLess(float(np.max(cs_js_win)), 680.0)
        self.assertGreater(float(np.max(cs_js_sum)), float(np.max(cs_js_win)) + 300.0)
        self.assertGreater(float(np.max(cs_qh_high)), float(np.max(cs_qh_sea)) + 25.0)
        self.assertGreaterEqual(int(np.argmax(cs_xj_win)) - int(np.argmax(cs_js_win)), 2)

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
        # grid_v10 计入煤电 22%/h 爬坡、纯凝开机承诺与孤立送端 SNSP 约束后，拓宽通道仍可消减近一半弃电
        self.assertLess(curt_wide, curt_narrow * 0.60)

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

    def test_live_grid_dispatch_api_and_fallback(self) -> None:
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        from fastapi.testclient import TestClient

        from app import main as main_mod
        from app import site_forecast
        from app.grid import forecast as grid_fc

        now_cst = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
        times_96 = [(now_cst + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(96)]
        ghi_96 = [
            round(max(0.0, 820.0 * (1.0 - abs((h % 24) - 12.5) / 5.5)), 1) if 7 <= (h % 24) <= 18 else 0.0
            for h in range(96)
        ]
        w10_96 = [round(4.5 + 2.5 * np.sin(h / 7.0), 2) for h in range(96)]
        t2m_96 = [round(4.0 + 9.0 * max(0.0, np.sin(((h % 24) - 6) * np.pi / 14.0)), 1) for h in range(96)]

        # 刻意模拟上游缺省 wind_speed_100m 与 surface_pressure 的模型（如 GRAPES），验证自动 10m 切变 + 海拔回退
        def _fake_payload(lat_str: str) -> list[dict]:
            n_pts = len(lat_str.split(","))
            return [
                {
                    "elevation": 800.0,
                    "hourly": {
                        "time": times_96,
                        "wind_speed_100m": [None] * 96,
                        "wind_speed_10m": w10_96,
                        "shortwave_radiation": ghi_96,
                        "temperature_2m": t2m_96,
                        "surface_pressure": [None] * 96,
                    },
                }
                for _ in range(n_pts)
            ]

        class _FakeResp:
            status_code = 200

            def __init__(self, data):
                self._data = data

            def json(self):
                return self._data

        calls = {"n": 0}

        async def _fake_get(url, params=None, **kwargs):
            calls["n"] += 1
            return _FakeResp(_fake_payload(str((params or {}).get("latitude", "35.0"))))

        with tempfile.TemporaryDirectory() as td:
            grid_fc.invalidate_grid_dispatch_cache()
            grid_fc._DISPATCH_INFLIGHT.clear()
            fake_settings = Settings(
                _env_file=None,
                grid_extra_weather_points=48,
                data_dir=Path(td),
                open_meteo_base_url="http://127.0.0.1:8090/v1/forecast",
            )
            with (
                patch.object(grid_fc, "get_settings", return_value=fake_settings),
                patch.object(site_forecast, "_http_client", return_value=SimpleNamespace(get=_fake_get)),
            ):
                client = TestClient(main_mod.app)
                r1 = client.get("/api/grid/dispatch?hours=48&model=ifs")
                self.assertEqual(r1.status_code, 200, r1.text)
                body = r1.json()
                self.assertEqual(body["hours"], 48)
                self.assertEqual(body["engine_version"], "grid_v10")
                self.assertEqual(body["load_model"], "apparent_temp_sunset_lon_sector_v4")
                self.assertEqual(body["region_count"], 8)
                self.assertEqual(body["node_count"], 38)
                self.assertGreaterEqual(body["grid_point_count"], body["base_grid_point_count"])
                self.assertEqual(
                    (body["grid_point_count"] + 71) // 72, (body["base_grid_point_count"] + 71) // 72,
                )
                self.assertEqual(body["corridor_count"], len(topology.GRID_CORRIDORS))
                self.assertEqual([r["region"] for r in body["regions"]], list(topology.GRID_REGION_ORDER))
                self.assertEqual(len(body["intra_bottlenecks"]), 6)
                self.assertEqual(len(body["spot_signals"]), 29)
                self.assertEqual(len(body["national"]["series"]), 48)
                hn = body.get("hydro_nuclear") or {}
                self.assertEqual(hn.get("basin_count"), 18)
                self.assertEqual(hn.get("watershed_l6_count"), 258)
                self.assertEqual(hn.get("watershed_zone_count"), 35)
                self.assertEqual(len(hn.get("basins") or []), 18)
                self.assertTrue(all(len(b.get("outline") or []) >= 10 for b in hn["basins"]))
                self.assertGreater(hn.get("national_nuclear_gw", 0.0), 65.0)

                # 验证全国逐小时功率严格守恒：actual + curtail == avail，net_load == max(0, load - actual)
                for pt in body["national"]["series"]:
                    self.assertAlmostEqual(pt["re_actual_gw"] + pt["re_curtail_gw"], pt["re_avail_gw"], delta=0.08)
                    self.assertAlmostEqual(pt["net_load_gw"], max(0.0, pt["load_gw"] - pt["re_actual_gw"]), delta=0.08)

                # 第二次请求命中内存 SWR 缓存，不得再调用上游 Open-Meteo
                prev_calls = calls["n"]
                r2 = client.get("/api/grid/dispatch?hours=48&model=ifs")
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(calls["n"], prev_calls)

                # 验证磁盘快照可在冷启动时无网读取
                grid_fc._DISPATCH_CACHE.clear()
                cached = grid_fc.cached_grid_dispatch(48, "ifs")
                self.assertIsNotNone(cached)
                assert cached is not None
                self.assertIn("320000000000", cached["spot_signals"])
                js_sig = cached["spot_signals"]["320000000000"]
                self.assertIn("re_penetration_peak_pct", js_sig)
                self.assertIn("valley_stress_max", js_sig)
                self.assertIn("peak_stress_hour", js_sig)
                first_day_rows = next(iter(js_sig["by_date"].values()))
                self.assertIn("price_stress", first_day_rows[0])

                # 新批次发布后，两个缓存均须失效。明确为零的限额覆盖默认直流下限。
                (Path(td) / "grid_limits.csv").write_text(
                    "corridor_id,hour,published_at,forward_mw,reverse_mw,plan_mw,source\n"
                    f"dc_qingyu,{body['times'][1]},{now_cst.isoformat()},0,,3000,内部检修样例\n",
                    encoding="utf-8",
                )
                self.assertIsNone(grid_fc.cached_grid_dispatch(48, "ifs"))
                updated = client.get("/api/grid/dispatch?hours=48&model=ifs")
                self.assertEqual(updated.status_code, 200, updated.text)
                payload = updated.json()
                self.assertNotEqual(payload["limit_version"], body["limit_version"])
                self.assertNotIn("内部检修样例", updated.text)
                edge = next(c for c in payload["corridors"] if c["corridor_id"] == "dc_qingyu")
                self.assertEqual(edge["operations"][0]["plan_gw"], 3)
                self.assertEqual(edge["hourly_gw"][1], 0)
                self.assertIsNone(edge["hourly_loading_pct"][1])
                self.assertTrue(payload["corridor_sources"][edge["source_ids"][0]]["title"])
                self.assertEqual(len(payload["province_net_gw"]), 31)
            grid_fc.invalidate_grid_dispatch_cache()

    def test_phase_c_calibration_invariants(self) -> None:
        # 1) 北京多向进京通道完备（冀北 + 天津 + 河北南网），且全部 25 条特高压直流均配置最小换相/基荷下限
        bj_in = {c.corridor_id for c in topology.GRID_CORRIDORS if c.to_node == "bj"}
        self.assertTrue({"ac_hbn_bj", "ac_tj_bj", "ac_hbs_bj"}.issubset(bj_in))
        uhvdcs = [c for c in topology.GRID_CORRIDORS if c.kind == "uhvdc"]
        self.assertEqual(len(uhvdcs), 25)
        self.assertTrue(all(0.10 <= c.min_flow_ratio <= 0.35 for c in uhvdcs))

        # 2) 区域边际成本梯度 + 直流基荷：送端低成本水/煤电应稳定经直流东送至高成本受端，且严格满足 min_flow_ratio
        cheap_send = topology.GridNode(
            "s", "西部低价基地", "新疆维吾尔自治区", "西北", "哈密", 42.8, 93.5, 950,
            50.0, "industrial", 0.0, 0.0, 20.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 0.0, 0.0, "", True, 3.10,
        )
        costly_recv = topology.GridNode(
            "r", "沿海受端中心", "浙江省", "华东", "杭州", 30.2, 120.2, 30,
            200.0, "mixed", 0.0, 0.0, 30.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 0.0, 0.0, "", False, 4.95,
        )
        cor_dc = (topology.GridCorridor("dc_sr", "西电东送直流", "s", "r", "uhvdc", 8000.0, 0.0, 0.05, 0.35, 0.25),)
        ts = [f"2026-07-15T{h:02d}:00" for h in range(24)]
        p = dispatch.DispatchParams()
        r_dc = dispatch.solve_dispatch_window(
            timestamps=ts,
            loads_mw={"s": np.full(24, 4000.0), "r": np.full(24, 20000.0)},
            wind_avail_mw={"s": np.zeros(24), "r": np.zeros(24)},
            solar_cent_avail_mw={"s": np.zeros(24), "r": np.zeros(24)},
            solar_dpv_avail_mw={"s": np.zeros(24), "r": np.zeros(24)},
            must_run_mw={"s": np.full(24, 2000.0), "r": np.full(24, 6000.0)},
            conv_max_mw={"s": np.full(24, 18000.0), "r": np.full(24, 28000.0)},
            nodes=(cheap_send, costly_recv),
            corridors=cor_dc,
            params=p,
        )
        fl = r_dc["corridors"]["dc_sr"]
        eff_cap = 8000.0 * p.corridor_avail_uhvdc
        self.assertGreaterEqual(float(np.min(fl)), eff_cap * 0.25 - 1e-3)
        self.assertGreater(float(np.mean(fl)), eff_cap * 0.65)

        # 3) 2 月春节不再与月度系数双降：2026-02 全月日均负荷相对 2026-01 不得低于 84%
        ts_jf = [f"2026-01-{d:02d}T{h:02d}:00" for d in range(1, 32) for h in range(24)] + [
            f"2026-02-{d:02d}T{h:02d}:00" for d in range(1, 29) for h in range(24)
        ]
        temps_jf = {n.node_id: np.full(len(ts_jf), 5.0) for n in topology.GRID_NODES}
        lds = dispatch.synthesize_node_loads_mw(ts_jf, temps_jf)
        jan_daily = sum(float(np.mean(lds[n.node_id][: 31 * 24])) for n in topology.GRID_NODES)
        feb_daily = sum(float(np.mean(lds[n.node_id][31 * 24 :])) for n in topology.GRID_NODES)
        self.assertGreater(feb_daily / jan_daily, 0.85)

    def test_phase_d_apparent_temp_and_longitudinal_load(self) -> None:
        from app.grid import load_model

        # 1) 湿热体感与风寒效应方向性
        t_hot = np.array([33.0, 33.0])
        t_app_hot = load_model.apparent_temperature_c(t_hot, rh_pct=np.array([85.0, 30.0]))
        self.assertGreater(t_app_hot[0], t_app_hot[1] + 2.0)

        t_cold = np.array([-6.0, -6.0])
        t_app_cold = load_model.apparent_temperature_c(t_cold, wind10_ms=np.array([12.0, 0.5]))
        self.assertLess(t_app_cold[0], t_app_cold[1] - 2.0)

        # 2) 真实经度太阳时-社会作息错峰：乌鲁木齐 (87.6°E) 晚峰严格晚于上海 (121.5°E)
        sh_prof = load_model.node_diurnal_profile_24(topology.GRID_NODE_BY_ID["sh"])
        xj_prof = load_model.node_diurnal_profile_24(topology.GRID_NODE_BY_ID["xj_load"])
        self.assertAlmostEqual(float(np.mean(sh_prof)), 1.0, places=5)
        self.assertAlmostEqual(float(np.mean(xj_prof)), 1.0, places=5)
        self.assertGreater(int(np.argmax(xj_prof)), int(np.argmax(sh_prof)))

        # 3) 调休补班日 (2026-02-28 周六) 不做周末负荷折扣
        ts_tx = [f"2026-02-28T{h:02d}:00" for h in range(24)] + [f"2026-03-07T{h:02d}:00" for h in range(24)]
        temps_tx = {n.node_id: np.full(48, 12.0) for n in topology.GRID_NODES}
        lds_tx = load_model.synthesize_node_loads_mw(ts_tx, temps_tx)
        # 商业占比高的上海在 2026-02-28 补班负荷明显高于 2026-03-07 普通周六（扣除月度微小差异仍显著偏高）
        self.assertGreater(float(np.mean(lds_tx["sh"][:24])), float(np.mean(lds_tx["sh"][24:])))

    def test_phase_d_hydro_nuclear_catalog_and_wet_dry_bounds(self) -> None:
        from app.grid import hydro_nuclear

        # 1) 18 流域、92 座主力梯级水电、20 座核电基地完整性和拓扑对齐
        self.assertEqual(len(hydro_nuclear.HYDRO_BASINS), 18)
        self.assertGreaterEqual(len(hydro_nuclear.MAJOR_HYDRO_STATIONS), 85)
        self.assertGreater(sum(s.installed_gw for s in hydro_nuclear.MAJOR_HYDRO_STATIONS), 230.0)
        self.assertGreater(sum(nb.installed_gw for nb in hydro_nuclear.NUCLEAR_BASES), 68.0)
        for b in hydro_nuclear.HYDRO_BASINS:
            self.assertEqual(len(b.monthly_mean), 12)
            self.assertLess(b.q_p05, b.q_p50)
            self.assertLess(b.q_p50, b.q_p95)
        for st in hydro_nuclear.MAJOR_HYDRO_STATIONS:
            self.assertIn(st.basin_id, hydro_nuclear.HYDRO_BASIN_BY_ID)
            self.assertIn(st.node_id, topology.GRID_NODE_BY_ID)
        for nb in hydro_nuclear.NUCLEAR_BASES:
            self.assertIn(nb.node_id, topology.GRID_NODE_BY_ID)

        # 2) 丰枯实测径流差异：洪水径流下的四川/云南水电必发底线、可用上限与来水度均应严格高于特枯情境
        ts_day = [f"2026-07-20T{h:02d}:00" for h in range(24)]
        flood_h = {"dates": ["2026-07-20"], "basins": {b.basin_id: [b.q_p95 * 1.1] for b in hydro_nuclear.HYDRO_BASINS}}
        dry_h = {"dates": ["2026-07-20"], "basins": {b.basin_id: [b.q_p05 * 0.9] for b in hydro_nuclear.HYDRO_BASINS}}
        b_flood = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(ts_day, flood_h)
        b_dry = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(ts_day, dry_h)
        for nid in ("sc", "yn", "hb_c"):
            self.assertGreater(float(np.mean(b_flood["hydro_max_mw"][nid])), float(np.mean(b_dry["hydro_max_mw"][nid])) * 1.45)
            self.assertGreater(float(np.mean(b_flood["hydro_floor_mw"][nid])), float(np.mean(b_dry["hydro_floor_mw"][nid])) * 2.0)
            self.assertGreater(float(np.mean(b_flood["hydro_wetness"][nid])), 0.90)
            self.assertLess(float(np.mean(b_dry["hydro_wetness"][nid])), 0.10)

        # 3) 核电春秋换料大修 (4月 < 8月) + 沿海强台风 (>=24 m/s) 预防性降载
        b_apr = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw([f"2026-04-15T{h:02d}:00" for h in range(6)])
        b_aug = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw([f"2026-08-15T{h:02d}:00" for h in range(6)])
        b_typ = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(
            [f"2026-08-15T{h:02d}:00" for h in range(6)],
            node_wind10_ms={"gd_prd": np.full(6, 26.0)},
        )
        self.assertLess(float(np.mean(b_apr["nuclear_floor_mw"]["gd_prd"])), float(np.mean(b_aug["nuclear_floor_mw"]["gd_prd"])))
        self.assertLess(float(np.mean(b_typ["nuclear_floor_mw"]["gd_prd"])), float(np.mean(b_aug["nuclear_floor_mw"]["gd_prd"])) * 0.90)

    def test_phase_d_verification_archive_lock_and_scoring(self) -> None:
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        from fastapi.testclient import TestClient

        from app import main as main_mod
        from app.grid import verification
        from app.price import store as price_store

        now_cst = datetime.now(timezone(timedelta(hours=8)))
        today_str = now_cst.date().isoformat()
        tomorrow_str = (now_cst.date() + timedelta(days=1)).isoformat()

        # 构造典型午谷晚峰 24h 净负荷与同相实盘日前电价
        nl_24 = [
            42, 40, 39, 38, 39, 41, 44, 46,
            42, 34, 24, 16, 14, 18, 26, 36,
            48, 56, 62, 65, 63, 56, 49, 45,
        ]
        da_24 = [
            340, 325, 315, 310, 315, 330, 360, 380,
            350, 260, 140, 80, 65, 95, 175, 290,
            430, 520, 590, 640, 610, 510, 420, 370,
        ]
        rows_24 = [
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "load_gw": 55.0 + (10.0 if 18 <= h <= 21 else 0.0),
                "net_load_gw": float(nl_24[h]),
                "re_avail_gw": max(0.0, 55.0 - nl_24[h]),
                "re_actual_gw": max(0.0, 55.0 - nl_24[h] - (2.0 if 11 <= h <= 13 else 0.0)),
                "re_curtail_gw": 2.0 if 11 <= h <= 13 else 0.0,
            }
            for h in range(24)
        ]

        payload_ifs = {
            "generated_at": now_cst.isoformat(timespec="seconds"),
            "engine_version": "phase_d_v3",
            "model": "ifs",
            "spot_signals": {
                "320000000000": {
                    "name": "江苏",
                    "region": "华东",
                    "by_date": {today_str: rows_24, tomorrow_str: rows_24},
                }
            },
        }

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            price_dir = td_path / "price"
            with (
                patch.object(price_store, "ROOT", price_dir),
                patch.object(verification, "get_settings", return_value=SimpleNamespace(data_dir=td_path)),
            ):
                price_store.initialize()
                slots = [
                    {
                        "slot_end": (h + 1) * 60,
                        "raw_time": f"{h + 1:02d}:00",
                        "day_ahead": float(da_24[h]),
                        "real_time": None,
                    }
                    for h in range(24)
                ]
                price_store.save_curve("320000000000", today_str, slots, now_cst.isoformat(timespec="seconds"))

                # 1) 用昨日 06:00 真实归档路径建立提前 18 小时的事前记录。
                issued = (now_cst - timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
                written = verification.archive_dispatch_payload(payload_ifs, data_dir=td_path, archived_at=issued)
                self.assertEqual(written, 2)

                # 2) 事前归档不能被同日刷新覆盖。
                verification.archive_dispatch_payload(payload_ifs, data_dir=td_path)
                with verification._db(td_path) as conn:
                    row = conn.execute(
                        "SELECT lead_hours, issued_at FROM d1_snapshots WHERE target_date=? AND model='ifs'",
                        (today_str,),
                    ).fetchone()
                self.assertEqual(int(row["lead_hours"]), 18)
                self.assertEqual(row["issued_at"], issued.isoformat())

                # 3) 自动结算并校验接口返回与所有精度指标
                client = TestClient(main_mod.app)
                resp = client.get("/api/grid/verification?days=30&model=all")
                self.assertEqual(resp.status_code, 200, resp.text)
                dash = resp.json()
                sm = dash["summary"]
                self.assertEqual(sm["evaluated_dates"], 1)
                current = client.get("/api/grid/verification?days=30&engine_version=current").json()
                self.assertEqual(current["summary"]["engine_version"], "grid_v10")
                self.assertEqual(current["summary"]["evaluated_dates"], 0)
                self.assertEqual(current["archived_upcoming"], [])
                historic = client.get("/api/grid/verification?days=30&engine_version=phase_d_v3").json()
                self.assertEqual(historic["summary"]["evaluated_dates"], 1)
                self.assertEqual(sm["prospective_dates"], 1)
                self.assertGreater(sm["r_net_load_median"], 0.90)
                self.assertGreater(sm["valley_auc_median"], 0.90)
                self.assertGreater(sm["peak_auc_median"], 0.90)
                self.assertGreater(sm["arb_capture_median"], 85.0)
                self.assertLessEqual(sm["peak_hour_mae"], 1.0)
                self.assertEqual(len(dash["model_leaderboard"]), 4)
                self.assertGreaterEqual(len(dash["archived_upcoming"]), 1)

    def test_phase_e_sunset_shift_window_invariance_drought_tail_and_ramp_stress(self) -> None:
        from app.grid import hydro_nuclear, load_model

        # 1) 天文日落季节相位：北方（山东/黑龙江）冬至日落较夏至早 >3h，驱动冬季晚峰严格早于夏季
        sd_node = topology.GRID_NODE_BY_ID["sd"]
        hl_node = topology.GRID_NODE_BY_ID["hl"]
        ss_win, _ = load_model.solar_sunset_hour_cst(hl_node.load_lat, hl_node.load_lon, 355)
        ss_sum, _ = load_model.solar_sunset_hour_cst(hl_node.load_lat, hl_node.load_lon, 172)
        self.assertLess(ss_win, 16.0)
        self.assertGreater(ss_sum, 19.2)
        prof_sd_win = load_model.node_diurnal_profile_24(sd_node, 355)
        prof_sd_sum = load_model.node_diurnal_profile_24(sd_node, 172)
        self.assertAlmostEqual(float(np.mean(prof_sd_win)), 1.0, places=5)
        self.assertLess(int(np.argmax(prof_sd_win)), int(np.argmax(prof_sd_sum)))

        # 2) 窗长无关性（Time-Invariant）：72h 极端热浪窗与 30 天窗逐小时严格相等，且 42℃ 负荷严格高于 32℃
        ts_aug = [f"2022-08-{d:02d}T{h:02d}:00" for d in range(1, 31) for h in range(24)]
        temps_hot = {n.node_id: np.full(len(ts_aug), 42.0) for n in topology.GRID_NODES}
        temps_mild = {n.node_id: np.full(len(ts_aug), 30.0) for n in topology.GRID_NODES}
        ld_full = load_model.synthesize_node_loads_mw(ts_aug, temps_hot)
        ld_mild = load_model.synthesize_node_loads_mw(ts_aug, temps_mild)
        sl = slice(14 * 24, 17 * 24)
        ld_72 = load_model.synthesize_node_loads_mw(
            ts_aug[sl], {k: v[sl] for k, v in temps_hot.items()}
        )
        self.assertLess(float(np.max(np.abs(ld_full["cq"][sl] - ld_72["cq"]))), 1e-6)
        self.assertGreater(float(np.max(ld_full["cq"])), float(np.max(ld_mild["cq"])) * 1.07)

        # 3) 百年特枯死水位非线性折减：持续 30 天 -50% 旱情下四川可用水电显著下降并标记“特枯”，常态 ±10% 不受干扰
        dates_30 = [f"2022-08-{d:02d}" for d in range(1, 31)]
        ts_d30 = [f"2022-08-30T{h:02d}:00" for h in range(24)]
        drought_50 = {
            "dates": dates_30,
            "basins": {b.basin_id: [b.monthly_mean[7] * 0.50] * 30 for b in hydro_nuclear.HYDRO_BASINS},
        }
        normal_90 = {
            "dates": dates_30,
            "basins": {b.basin_id: [b.monthly_mean[7] * 0.90] * 30 for b in hydro_nuclear.HYDRO_BASINS},
        }
        b_clim = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(ts_d30, None)
        b_dr50 = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(ts_d30, drought_50)
        sc_drop = 1.0 - float(np.mean(b_dr50["hydro_max_mw"]["sc"])) / float(np.mean(b_clim["hydro_max_mw"]["sc"]))
        self.assertGreater(sc_drop, 0.25)
        self.assertTrue(all(
            hydro_nuclear._drought_tail_multiplier(np.array([0.90]), reg)[0] == 1.0
            for reg in ("daily_ror", "seasonal", "annual", "multi_year")
        ))
        status_dr = hydro_nuclear.summarize_hydro_nuclear_status(drought_50, "2022-08-30")
        self.assertTrue(all(b["status"] == "特枯" for b in status_dr["basins"]))
        status_norm = hydro_nuclear.summarize_hydro_nuclear_status(normal_90, "2022-08-30")
        self.assertTrue(all(b["status"] == "平水" for b in status_norm["basins"]))

        # 4) 日落光伏断崖爬坡稀缺压力指数：上爬坡尖峰推高压力，午间弃电压低压力
        ld = np.full(24, 50.0)
        nl = np.array([
            40, 39, 38, 38, 39, 40, 42, 43,
            38, 28, 18, 12, 10, 14, 22, 34,
            48, 50, 50, 50, 48, 45, 43, 41,
        ], dtype=float)
        curt = np.zeros(24)
        curt[11:14] = 8.0
        ps = dispatch.compute_price_stress_index(ld, nl, curt)
        self.assertIn(int(np.argmax(ps[15:23])) + 15, (16, 17))
        self.assertEqual(int(np.argmin(ps)), 12)

    def test_phase_f_dem_watershed_snowmelt_dag_and_cascade_head_flow(self) -> None:
        from app.grid import hydro_nuclear, watershed_model

        # 1) 静态 90m-DEM 拓扑库完整性与严格无重叠流域面积守恒
        cat = watershed_model.load_watershed_dem_catalog()
        self.assertEqual(cat["basin_count"], 18)
        self.assertEqual(cat["zone_count"], 35)
        self.assertEqual(cat["total_l6_subbasins"], 258)
        bs = cat["basins"]
        tg_parts = ("jinsha_upper", "yalong", "jinsha_lower", "dadu", "min_jialing", "wujiang", "yangtze_tg")
        self.assertAlmostEqual(
            sum(bs[k]["excl_area_km2"] for k in tg_parts),
            bs["yangtze_tg"]["total_up_area_km2"],
            delta=2.0,
        )
        self.assertAlmostEqual(
            bs["hongshui"]["excl_area_km2"] + bs["pearl_gd"]["excl_area_km2"],
            bs["pearl_gd"]["total_up_area_km2"],
            delta=2.0,
        )
        # 拓扑序中每个父流域严格先于下游干流
        order = watershed_model.topological_basin_order()
        pos = {bid: i for i, bid in enumerate(order)}
        for bid, bmeta in bs.items():
            for up in bmeta["upstream_basin_ids"]:
                self.assertLess(pos[up], pos[bid])

        # 2) 高寒 4 高程带 HBV-Snow 积雪/融雪与新安江-河网 DAG 暴雨波向下游演进
        # 构造 20 天逐日序列：前 10 天低温(-6°C)强降雪，后 10 天升温(+14°C)触发青藏高原融雪与中下游暴雨演进
        dates_20 = [f"2026-04-{d:02d}" for d in range(1, 21)]
        zone_meteo = {}
        for z in cat["zones"]:
            zid = z["zone_id"]
            p_arr = [0.0] * 20
            t_arr = [-6.0 if i < 10 else 14.0 for i in range(20)]
            if z["basin_id"] == "jinsha_upper":
                p_arr[2] = 45.0  # 低温降雪 -> 积雪封存，后 10 天升温才融雪产流
            if z["basin_id"] == "wujiang":
                p_arr[12] = 85.0  # 下游暴雨 -> 经 DAG 演进推高三峡断面流量
            zone_meteo[zid] = {
                "precip_mm": p_arr,
                "snowfall_cm": None,
                "temp_c": t_arr,
                "et0_mm": [2.0] * 20,
            }
        sim = watershed_model.simulate_watershed_series(dates_20, zone_meteo, dt_hours=24.0)
        ju = sim["basins"]["jinsha_upper"]
        # 低温降雪期 SWE 显著抬升，升温期产生明显融雪径流
        self.assertGreater(float(ju["swe_mm"][3]), float(ju["swe_mm"][0]) + 15.0)
        self.assertGreater(float(np.sum(ju["snowmelt_mm"][10:])), 10.0)
        # 乌江暴雨同时抬升乌江自身与下游长江三峡流量（严格拓扑演进）
        wj_q = sim["basins"]["wujiang"]["q_total_m3s"]
        tg_q = sim["basins"]["yangtze_tg"]["q_total_m3s"]
        self.assertGreater(float(np.max(wj_q[12:])), float(wj_q[11]) * 1.4)
        self.assertGreater(float(np.max(tg_q[12:])), float(tg_q[11]) * 1.15)

        # 3) 因果同化：在无异常暴雨下，t=0 与 GloFAS 平滑衔接无剧烈跳变；在暴雨窗内实时响应洪峰
        ts_48 = [f"2026-04-{13 + h // 24:02d}T{h % 24:02d}:00+08:00" for h in range(48)]
        glo_mock = {
            "source": "copernicus_glofas_v4",
            "dates": dates_20,
            "basins": {b.basin_id: [b.monthly_mean[3]] * 20 for b in hydro_nuclear.HYDRO_BASINS},
        }
        fused = watershed_model.fuse_watershed_with_glofas(sim, glo_mock, ts_48)
        self.assertEqual(fused["source"], "dem90m_xinanjiang_hbv_glofas_fusion")
        self.assertGreater(fused["basins"]["wujiang"]["rain_72h_mm"], 0.0)
        self.assertGreater(float(np.max(fused["basins"]["wujiang"]["q_fused_m3s"])), hydro_nuclear.HYDRO_BASIN_BY_ID["wujiang"].monthly_mean[3])

        # 4) 梯级水库兴利库容消落-蓄水严格年质量守恒 & P = 9.81 * eta * Q * H 物理方程校验
        self.assertAlmostEqual(sum(hydro_nuclear._RESERVOIR_RULE_SHARE.values()), 0.0, places=6)
        tg_st = next(s for s in hydro_nuclear.MAJOR_HYDRO_STATIONS if s.station_id == "hyd_threegorges")
        tg_basin = hydro_nuclear.HYDRO_BASIN_BY_ID["yangtze_tg"]
        # 同流量下：10 月高蓄水位（175m）水头显著高于 7 月汛限水位（145m）
        q_const = np.full(24, 14000.0)
        p_jul, _, _ = hydro_nuclear.compute_station_cascade_power_mw(
            tg_st, q_const, np.full(24, 7, dtype=int), np.ones(24), tg_basin
        )
        p_oct, _, _ = hydro_nuclear.compute_station_cascade_power_mw(
            tg_st, q_const, np.full(24, 10, dtype=int), np.ones(24), tg_basin
        )
        self.assertGreater(float(np.mean(p_oct)), float(np.mean(p_jul)) * 1.08)
        # 枯期有上游大库群（小湾+糯扎渡 212 亿 m³）的景洪电站枯期出力高于无调节同规模径流
        jh_st = next(s for s in hydro_nuclear.MAJOR_HYDRO_STATIONS if s.station_id == "hyd_jinghong")
        jh_no_reg = hydro_nuclear.HydroStation(
            jh_st.station_id, jh_st.name, jh_st.basin_id, jh_st.node_id, jh_st.province,
            jh_st.lat, jh_st.lon, jh_st.installed_gw, jh_st.regulation,
            jh_st.operating_head_m, 0.0, jh_st.flow_ratio, 0.0,
        )
        lc_basin = hydro_nuclear.HYDRO_BASIN_BY_ID["lancang"]
        q_dry = np.full(24, lc_basin.monthly_mean[2])  # 3 月最枯
        p_comp, _, _ = hydro_nuclear.compute_station_cascade_power_mw(
            jh_st, q_dry, np.full(24, 3, dtype=int), np.ones(24), lc_basin
        )
        p_unreg, _, _ = hydro_nuclear.compute_station_cascade_power_mw(
            jh_no_reg, q_dry, np.full(24, 3, dtype=int), np.ones(24), lc_basin
        )
        self.assertGreater(float(np.mean(p_comp)), float(np.mean(p_unreg)) * 1.35)

    def test_grid_v10_capacity_alignment_thermal_uc_and_snsp(self) -> None:
        from app.grid import catalog

        # 1) 拓扑修复：新疆哈密/南疆基地应执行北方供热期；异步直流/背靠背直流通道不计入同步惯量
        self.assertTrue(topology.GRID_NODE_BY_ID["xj_base"].is_heating_north)
        self.assertTrue({"dc_gaoling", "dc_debao", "dc_yn_gx", "ac_xz_qh", "ac_cq_hb", "ac_fj_gd"}.issubset(
            topology.ASYNC_TIE_CORRIDOR_IDS
        ))

        # 2) 官方 2026Q3 分省装机口径下限补齐：只补台账漏录缺口，绝不缩减已有容量，且严格保持省内子节点比例
        stations, dpv_counties, _, _ = catalog.load_grid_catalog()
        raw_cl = calibration.build_node_clusters(stations, dpv_counties, align_official_capacity=False)
        aligned_cl = calibration.build_node_clusters(stations, dpv_counties, align_official_capacity=True)
        meta = aligned_cl.get("capacity_alignment") or {}
        self.assertEqual(meta.get("period"), "2026-09")
        self.assertGreaterEqual(sum(aligned_cl["wind_cap_gw"].values()), 695.0)
        self.assertGreaterEqual(sum(aligned_cl["solar_cent_cap_gw"].values()), 710.0)
        for nid in raw_cl["wind_cap_gw"]:
            self.assertGreaterEqual(aligned_cl["wind_cap_gw"][nid], raw_cl["wind_cap_gw"][nid] - 1e-6)
            self.assertGreaterEqual(aligned_cl["solar_cent_cap_gw"][nid], raw_cl["solar_cent_cap_gw"][nid] - 1e-6)
        # 新疆省内基地/负荷中心占比在补齐前后严格不变
        raw_xj_ratio = raw_cl["solar_cent_cap_gw"]["xj_base"] / (
            raw_cl["solar_cent_cap_gw"]["xj_base"] + raw_cl["solar_cent_cap_gw"]["xj_load"]
        )
        al_xj_ratio = aligned_cl["solar_cent_cap_gw"]["xj_base"] / (
            aligned_cl["solar_cent_cap_gw"]["xj_base"] + aligned_cl["solar_cent_cap_gw"]["xj_load"]
        )
        self.assertAlmostEqual(raw_xj_ratio, al_xj_ratio, places=6)

        # 3) 能源局 363 号文供热机组日内深调：北方冬季午间 6h(10-15时) 必开下限严格低于夜间 18h，且坑口外送基地按负荷封顶不把 100% 煤电算供热
        ts_win = [f"2026-01-15T{h:02d}:00" for h in range(24)]
        loads_dummy = {n.node_id: np.full(24, n.annual_load_twh * 1e6 / 8760.0) for n in topology.GRID_NODES}
        mr_win, _ = dispatch.compute_conventional_bounds_mw(ts_win, loads_dummy)
        self.assertLess(float(np.mean(mr_win["hl"][10:16])), float(np.mean(mr_win["hl"][0:6])) * 0.88)
        self.assertLess(float(np.mean(mr_win["xj_base"][10:16])), float(np.mean(mr_win["xj_base"][0:6])) * 0.92)
        # 蒙西西部大型坑口基地 (56 GW 煤电, 18.8 GW 年均负荷) 供热容量受城市负荷封顶，冬季午间必开应远低于全煤电 43%
        self.assertLess(float(np.mean(mr_win["mx_west"][10:16])), 56000.0 * 0.30)

        # 4) 纯凝煤电窗口开机承诺 + 爬坡 + SNSP 物理机制校验（关闭 vs 开启应形成可解释的午间弃电增量，且带通道试算 analyze_limits=True 无异常）
        iso = topology.GridNode(
            "iso", "高比例送端", "青海省", "西北", "西宁", 36.6, 101.8, 2850,
            80.0, "industrial", 0.0, 0.0, 12.0, 0.0, 0.0, 0.0, 0.0, False, 0.0, 0.0, 0.0, 0.0,
        )
        ts_24 = [f"2026-04-15T{h:02d}:00" for h in range(24)]
        load_iso = {"iso": np.array([9000.0 if (h < 7 or h >= 18) else 9500.0 for h in range(24)], dtype=float)}
        solar_iso = {
            "iso": np.array([
                0, 0, 0, 0, 0, 0, 500, 2500, 5500, 8200, 10000, 11000,
                11000, 10200, 8500, 5800, 2500, 500, 0, 0, 0, 0, 0, 0,
            ], dtype=float)
        }
        zero_iso = {"iso": np.zeros(24)}
        mr_iso = {"iso": np.full(24, 1000.0)}
        cm_iso = {"iso": np.full(24, 11000.0)}
        p_off = dispatch.DispatchParams(enable_coal_uc_ramp=False, snsp_max_share=0.0)
        p_on = dispatch.DispatchParams(enable_coal_uc_ramp=True, snsp_max_share=0.78)
        r_off = dispatch.solve_dispatch_window(
            timestamps=ts_24, loads_mw=load_iso, wind_avail_mw=zero_iso,
            solar_cent_avail_mw=solar_iso, solar_dpv_avail_mw=zero_iso,
            must_run_mw=mr_iso, conv_max_mw=cm_iso, nodes=(iso,), corridors=(), params=p_off,
        )
        r_on = dispatch.solve_dispatch_window(
            timestamps=ts_24, loads_mw=load_iso, wind_avail_mw=zero_iso,
            solar_cent_avail_mw=solar_iso, solar_dpv_avail_mw=zero_iso,
            must_run_mw=mr_iso, conv_max_mw=cm_iso, nodes=(iso,), corridors=(), params=p_on,
            analyze_limits=True,
        )
        curt_off = float(np.sum(r_off["nodes"]["iso"]["solar_cent_curtail_mw"]))
        curt_on = float(np.sum(r_on["nodes"]["iso"]["solar_cent_curtail_mw"]))
        # 晚峰 9000 MW 迫使纯凝煤电承诺 >= 9000 MW，午间煤电保留 >= 38% 出力且受 SNSP 约束，弃光严格高于无承诺/无 SNSP 基准，且零缺供
        self.assertGreater(curt_on, curt_off + 10000.0)
        self.assertGreaterEqual(float(np.min(r_on["nodes"]["iso"]["conv_mw"])), 9000.0 * 0.38 - 1e-2)
        self.assertAlmostEqual(float(np.sum(r_on["nodes"]["iso"]["unserved_mw"])), 0.0, places=4)
        self.assertIn("snsp_slack_gwh", r_on["diagnostics"])

    def test_northern_winter_ice_regime_and_northeast_cascade_params(self) -> None:
        from app.grid import hydro_nuclear

        # 1) 松花江/东北冬季冰封、春季凌汛、夏季解冻；西南干热河谷/长江干流全年不封冻
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("songhua_yalu", 1, 15, -14.0).code, "frozen")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("songhua_yalu", 4, 5, 2.0).code, "ice_jam")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("songhua_yalu", 4, 12, 9.0).code, "none")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("songhua_yalu", 7, 15, 23.0).code, "none")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("yellow_upper", 3, 12, 1.5).code, "ice_jam")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("jinsha_lower", 1, 15, 8.0).code, "none")
        self.assertEqual(hydro_nuclear.classify_basin_ice_regime("yangtze_tg", 1, 15, 5.0).code, "none")

        # 2) 摘要接口补齐东北主力梯级兴利库容与冬季冰封态字段
        st_win = hydro_nuclear.summarize_hydro_nuclear_status(None, "2026-01-15")
        st_sum = hydro_nuclear.summarize_hydro_nuclear_status(None, "2026-07-15")
        self.assertEqual(st_win["frozen_basin_count"], 3)
        self.assertEqual(st_sum["frozen_basin_count"], 0)
        sh_win = next(b for b in st_win["basins"] if b["basin_id"] == "songhua_yalu")
        self.assertGreaterEqual(sh_win["reg_storage_100m3"], 150.0)
        self.assertEqual(sh_win["ice_regime"], "frozen")
        self.assertEqual(sh_win["ice_regime_label"], "冰封期")
        self.assertEqual(sh_win["ice_small_ror_pct"], 28)

        # 3) 冬季冰封期：主力大库（白山/丰满）继续冰下发电，且同日同流量下封冻期总出力上限严格低于解冻期
        ts_jan = [f"2026-01-15T{h:02d}:00" for h in range(24)]
        jl_bounds = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(ts_jan, None)
        self.assertGreater(float(np.mean(jl_bounds["hydro_energy_mean_mw"]["jl"])), 250.0)
        self.assertLessEqual(
            float(np.max(jl_bounds["hydro_floor_mw"]["jl"])),
            float(np.min(jl_bounds["hydro_max_mw"]["jl"])),
        )
        ts_apr = [f"2026-04-10T{h:02d}:00" for h in range(24)]
        q_apr = np.full(24, hydro_nuclear.HYDRO_BASIN_BY_ID["songhua_yalu"].monthly_mean[3])
        wf_frozen = {"basins": {"songhua_yalu": {"q_fused_m3s": q_apr, "temp_7d_mean_c": -4.5, "temp_mean_c": -4.0}}}
        wf_open = {"basins": {"songhua_yalu": {"q_fused_m3s": q_apr, "temp_7d_mean_c": 9.5, "temp_mean_c": 10.0}}}
        jl_node = topology.GRID_NODE_BY_ID["jl"]
        b_frozen = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(
            ts_apr, None, watershed_fusion=wf_frozen, nodes=(jl_node,),
        )
        b_open = hydro_nuclear.compute_node_hydro_nuclear_bounds_mw(
            ts_apr, None, watershed_fusion=wf_open, nodes=(jl_node,),
        )
        self.assertLess(
            float(np.mean(b_frozen["hydro_max_mw"]["jl"])),
            float(np.mean(b_open["hydro_max_mw"]["jl"])) * 0.85,
        )
        self.assertGreater(float(np.mean(b_frozen["hydro_energy_mean_mw"]["jl"])), 250.0)


if __name__ == "__main__":
    unittest.main()
