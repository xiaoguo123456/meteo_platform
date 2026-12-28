"""Phase G & Phase H 综合单元测试：四模式融合、定量 P10/P50/P90 电价预测、储能计划、08:00 晨报/Webhook、Open API/MCP 与 VPP 实时联动。"""

from __future__ import annotations

import asyncio
import copy
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from app import main as main_mod
from app.grid import briefing, price_forecast, verification
from app.open_api import mcp_server, store as open_api_store
from app.price import store as price_store

CST = timezone(timedelta(hours=8))


def _make_sample_dispatch(model: str, re_shift: float = 0.0, load_shift: float = 0.0) -> dict:
    base_d = date(2026, 12, 26)
    times = [(datetime(2026, 12, 26, 0, 0, tzinfo=CST) + timedelta(hours=h)).isoformat() for h in range(48)]
    nat_series = []
    js_by_date: dict[str, list[dict]] = {}
    sd_by_date: dict[str, list[dict]] = {}
    for ti, ts in enumerate(times):
        hr = ti % 24
        d_str = ts[:10]
        solar = max(0.0, 220.0 * np.sin((hr - 6) * np.pi / 12.0)) if 6 <= hr <= 18 else 0.0
        wind = 140.0 + 25.0 * np.sin(ti / 6.0) + re_shift
        re_avail = max(0.0, wind + solar)
        curt = max(0.0, (re_avail - 280.0) * 0.4)
        re_act = re_avail - curt
        load = 900.0 + 180.0 * np.sin((hr - 8) * np.pi / 12.0) + load_shift
        nl = max(0.0, load - re_act)
        nat_series.append(
            {
                "time": ts,
                "load_gw": round(load, 2),
                "net_load_gw": round(nl, 2),
                "wind_avail_gw": round(wind, 2),
                "wind_actual_gw": round(wind - curt * 0.4, 2),
                "wind_curtail_gw": round(curt * 0.4, 2),
                "solar_avail_gw": round(solar, 2),
                "solar_actual_gw": round(solar - curt * 0.6, 2),
                "solar_curtail_gw": round(curt * 0.6, 2),
                "dpv_actual_gw": round(solar * 0.4, 2),
                "re_avail_gw": round(re_avail, 2),
                "re_actual_gw": round(re_act, 2),
                "re_curtail_gw": round(curt, 2),
                "conv_gw": round(nl, 2),
                "storage_chg_gw": 5.0 if 11 <= hr <= 13 else 0.0,
                "storage_dis_gw": 5.0 if 18 <= hr <= 20 else 0.0,
                "util_pct": round(re_act / max(re_avail, 0.1) * 100.0, 1),
            }
        )
        for by_d, scale in ((js_by_date, 0.08), (sd_by_date, 0.09)):
            l_a = load * scale
            ra_a = re_avail * scale
            cu_a = curt * scale
            ract_a = ra_a - cu_a
            nl_a = max(0.0, l_a - ract_a)
            by_d.setdefault(d_str, []).append(
                {
                    "hour": hr,
                    "time": f"{hr:02d}:00",
                    "load_gw": round(l_a, 2),
                    "net_load_gw": round(nl_a, 2),
                    "re_avail_gw": round(ra_a, 2),
                    "re_actual_gw": round(ract_a, 2),
                    "re_curtail_gw": round(cu_a, 2),
                    "net_export_gw": round(-l_a * 0.1, 2),
                    "storage_net_gw": 0.0,
                    "util_pct": round(ract_a / max(ra_a, 0.1) * 100.0, 1),
                    "price_stress": round((nl_a / max(l_a, 0.1)) - (cu_a / max(l_a, 0.1)) * 2.0, 4),
                }
            )
    return {
        "generated_at": "2026-12-26T08:00:00+08:00",
        "engine_version": "phase_f_v5",
        "load_model": "apparent_temp_sunset_lon_sector_v4",
        "hours": 48,
        "model": model,
        "model_requested": model,
        "station_count": 100,
        "county_count": 20,
        "grid_point_count": 50,
        "region_count": 1,
        "node_count": 1,
        "corridor_count": 1,
        "fetch_ms": 10,
        "solve_ms": 10,
        "times": times,
        "national": {"summary": {"wind_cap_gw": 500.0, "solar_cap_gw": 800.0, "re_util_pct": 95.0}, "series": nat_series},
        "regions": [
            {
                "region": "华东",
                "operator": "国家电网",
                "role": "受端",
                "node_ids": ["js_south"],
                "node_count": 1,
                "provinces": ["江苏省"],
                "wind_cap_gw": 40.0,
                "solar_cap_gw": 60.0,
                "series": [{**r, "net_export_gw": -20.0} for r in nat_series],
            }
        ],
        "nodes": [
            {
                "node_id": "js_south",
                "name": "苏南",
                "region": "华东",
                "province": "江苏省",
                "load_lat": 31.5,
                "load_lon": 120.5,
                "dpv_red_share_pct": 5.0,
                "wind_cap_gw": 10.0,
                "solar_cap_gw": 20.0,
                "total_re_cap_gw": 30.0,
                "hourly": {
                    k: [r.get(k, 0.0) for r in nat_series]
                    for k in (
                        "load_gw", "net_load_gw", "wind_avail_gw", "wind_actual_gw",
                        "solar_avail_gw", "solar_actual_gw", "dpv_actual_gw", "re_avail_gw",
                        "re_actual_gw", "re_curtail_gw", "conv_gw", "storage_chg_gw", "storage_dis_gw",
                    )
                }
                | {"net_export_gw": [-5.0] * 48, "util_pct": [96.0] * 48},
            }
        ],
        "corridors": [
            {
                "corridor_id": "sec_js",
                "name": "苏北→苏南断面",
                "kind": "intra_section",
                "from_node": "js_north",
                "from_name": "苏北",
                "from_region": "华东",
                "to_node": "js_south",
                "to_name": "苏南",
                "to_region": "华东",
                "cap_gw": 12.0,
                "eff_cap_gw": 10.8,
                "net_gwh": 320.0,
                "peak_gw": 10.2,
                "avg_loading_pct": 72.0,
                "peak_loading_pct": 94.4,
                "peak_time": times[12],
                "peak_index": 12,
                "congested_hours": 8,
                "hourly_gw": [9.8 if 10 <= (i % 24) <= 15 else 6.0 for i in range(48)],
            }
        ],
        "intra_bottlenecks": [],
        "alerts": [],
        "spot_signals": {
            "320000000000": {
                "area_code": "320000000000",
                "name": "江苏",
                "region": "华东",
                "node_ids": ["js_south"],
                "target_date": "2026-12-27",
                "curtail_gwh": 1.2,
                "curtail_hours": 3,
                "peak_curtail_gw": 0.5,
                "re_util_pct": 97.5,
                "re_penetration_peak_pct": 42.0,
                "valley_stress_max": 0.12,
                "peak_stress_hour": 19,
                "net_load_min_gw": 35.0,
                "net_load_max_gw": 78.0,
                "evening_net_load_ramp_gw": 26.0,
                "net_export_gwh": -140.0,
                "curtail_risk": "low",
                "bottleneck_note": "",
                "by_date": js_by_date,
            },
            "370000000000": {
                "area_code": "370000000000",
                "name": "山东",
                "region": "华北",
                "node_ids": ["js_south"],
                "target_date": "2026-12-27",
                "curtail_gwh": 6.4,
                "curtail_hours": 5,
                "peak_curtail_gw": 2.1,
                "re_util_pct": 91.0,
                "re_penetration_peak_pct": 68.0,
                "valley_stress_max": 0.45,
                "peak_stress_hour": 18,
                "net_load_min_gw": 28.0,
                "net_load_max_gw": 88.0,
                "evening_net_load_ramp_gw": 34.0,
                "net_export_gwh": -60.0,
                "curtail_risk": "high",
                "bottleneck_note": "",
                "by_date": sd_by_date,
            },
        },
        "hydro_nuclear": {
            "source": "dem90m_xinanjiang_hbv_glofas_fusion",
            "basin_count": 1,
            "watershed_l6_count": 258,
            "watershed_zone_count": 35,
            "national_hydro_gw": 140.5,
            "national_nuclear_gw": 68.4,
            "basins": [
                {
                    "basin_id": "yangtze_tg",
                    "name": "长江三峡",
                    "river_system": "长江",
                    "status": "平水",
                    "wetness": 0.52,
                    "rain_72h_mm": 18.5,
                    "snowmelt_72h_mm": 2.1,
                    "flood_wave_flag": False,
                    "outline": [[105.0, 29.0], [111.0, 31.0]],
                    "hourly_q_m3s": [8500.0] * 48,
                }
            ],
            "nuclear_bases": [{"base_id": "nuc_tianwan", "name": "田湾核电", "installed_gw": 6.6, "avail_pct": 95.0}],
        },
    }


class PhaseGHForecastCommercialTestCase(unittest.TestCase):
    def test_no_mixed_transmission_versions(self) -> None:
        a = _make_sample_dispatch("ifs", re_shift=0.0, load_shift=0.0)
        b = _make_sample_dispatch("gfs", re_shift=0.0, load_shift=0.0)
        a["limit_version"], b["limit_version"] = "早批", "晚批"
        blended = price_forecast.blend_dispatch_payloads({"ifs": a, "gfs": b})
        self.assertEqual(blended["ensemble_meta"]["available_models"], ["ifs"])
        self.assertEqual(blended["limit_version"], "早批")

    def test_ensemble_blend_conservation_and_causal_weights(self) -> None:
        # 1. 验证四模式融合功率守恒、加权输出与分歧度检测
        p_ifs = _make_sample_dispatch("ifs", re_shift=0.0, load_shift=0.0)
        p_gfs = _make_sample_dispatch("gfs", re_shift=65.0, load_shift=-25.0)
        p_aifs = _make_sample_dispatch("aifs", re_shift=-40.0, load_shift=20.0)
        p_grapes = _make_sample_dispatch("grapes", re_shift=15.0, load_shift=10.0)

        blended = price_forecast.blend_dispatch_payloads(
            {"ifs": p_ifs, "gfs": p_gfs, "aifs": p_aifs, "grapes": p_grapes}
        )
        self.assertEqual(blended["model"], "ensemble")
        self.assertEqual(blended["ensemble_meta"]["model_count"], 4)
        self.assertAlmostEqual(sum(blended["ensemble_meta"]["weights"].values()), 1.0, places=4)
        self.assertGreater(blended["national"]["summary"]["max_re_spread_gw"], 80.0)
        for pt in blended["national"]["series"]:
            self.assertAlmostEqual(pt["re_actual_gw"] + pt["re_curtail_gw"], pt["re_avail_gw"], delta=0.05)
            self.assertAlmostEqual(pt["net_load_gw"], pt["load_gw"] - pt["re_actual_gw"], delta=0.05)
        self.assertGreater(blended["spot_signals"]["320000000000"]["divergence"]["max_nl_spread_gw"], 1.0)

        # 2. 验证因果 14 日动态权重：严格排除 target_date >= before_date，且高分模型权重自动抬升
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            verification.initialize(td_path)
            with verification._db(td_path) as c:
                for d_off in range(1, 12):
                    d_str = (date(2026, 12, 26) - timedelta(days=d_off)).isoformat()
                    for m, r_val, arb_val in (("ifs", 0.85, 86.0), ("aifs", 0.80, 82.0), ("gfs", 0.62, 65.0), ("grapes", 0.55, 58.0)):
                        c.execute(
                            """INSERT INTO d1_daily_scores
                               (target_date, model, area_code, area_name, region, lead_hours, valid_hours,
                                r_net_load, arb_capture_pct, scored_at)
                               VALUES (?, ?, '320000000000', '江苏', '华东', 16, 24, ?, ?, '2026-12-26T00:00:00+08:00')""",
                            (d_str, m, r_val, arb_val),
                        )
                        issued_at = (date.fromisoformat(d_str) - timedelta(days=1)).isoformat() + "T08:00:00+08:00"
                        c.execute(
                            """INSERT INTO d1_snapshots VALUES
                               (?, ?, '320000000000', '江苏', '华东', ?, '测试版', 16, '[]')""",
                            (d_str, m, issued_at),
                        )
                # 写入一条“未来/当日”极端异常数据验证严格因果屏蔽
                c.execute(
                    """INSERT INTO d1_daily_scores
                       (target_date, model, area_code, area_name, region, lead_hours, valid_hours,
                        r_net_load, arb_capture_pct, scored_at)
                       VALUES ('2026-12-26', 'grapes', '320000000000', '江苏', '华东', 16, 24, 0.99, 99.0, '2026-12-26T00:00:00+08:00')"""
                )
            w_info = verification.compute_ensemble_weights(lookback_days=14, before_date="2026-12-26", data_dir=td_path)
            self.assertEqual(w_info["source"], "d1_rolling_14d")
            self.assertAlmostEqual(sum(w_info["weights"].values()), 1.0, places=3)
            self.assertGreater(w_info["weights"]["ifs"], w_info["weights"]["grapes"])

    def test_causal_price_forecast_zero_leakage_and_storage_plan(self) -> None:
        # 构造 16 天历史电价与物理供需栈，验证零未来泄露、P10<=P50<=P90 及储能计划
        base_shape = np.array(
            [
                320, 305, 295, 290, 295, 315, 350, 375,
                340, 240, 120, 45, 20, 65, 160, 280,
                430, 560, 630, 650, 590, 490, 400, 350,
            ],
            dtype=float,
        )
        hist_da: dict[str, np.ndarray] = {}
        hist_phys: dict[str, list[dict]] = {}
        for i in range(16):
            d_str = (date(2026, 12, 10) + timedelta(days=i)).isoformat()
            shift = (i % 4 - 1.5) * 18.0
            hist_da[d_str] = np.clip(base_shape + shift, -20.0, 1000.0)
            hist_phys[d_str] = [
                {
                    "hour": h,
                    "load_gw": 60.0 + (12.0 if 17 <= h <= 21 else 0.0),
                    "net_load_gw": 40.0 + (base_shape[h] - 320.0) / 18.0 + shift / 20.0,
                    "re_avail_gw": max(0.0, 25.0 - (base_shape[h] - 320.0) / 25.0),
                    "re_curtail_gw": 4.0 if 11 <= h <= 13 else 0.0,
                    "price_stress": (base_shape[h] - 320.0) / 300.0 + shift / 300.0,
                    "price_stress_spread": 0.12,
                    "net_load_spread_gw": 2.4,
                }
                for h in range(24)
            ]

        target_date = "2026-12-26"
        target_rows = hist_phys["2026-12-25"]

        # 1. 热态预测（16 天配对样本 -> online_ridge_supply_stack）
        fc_clean = price_forecast.forecast_province_day_causal(
            area_code="370000000000",
            area_name="山东",
            region="华北",
            target_date=target_date,
            target_hours=target_rows,
            hist_da_by_date=hist_da,
            hist_phys_by_date=hist_phys,
        )
        self.assertEqual(fc_clean["calibration_mode"], "online_ridge_supply_stack")
        for r in fc_clean["hourly"]:
            self.assertLessEqual(r["p10"], r["p50"])
            self.assertLessEqual(r["p50"], r["p90"])
            self.assertGreaterEqual(r["valley_prob_pct"], 0.0)
            self.assertLessEqual(r["valley_prob_pct"], 100.0)

        # 2. 严格零未来泄露验证：注入目标日及次日 1500 元极端价格，输出必须完全逐比特一致
        hist_da_polluted = {**hist_da, target_date: np.full(24, 1500.0), "2026-12-27": np.full(24, -100.0)}
        fc_polluted = price_forecast.forecast_province_day_causal(
            area_code="370000000000",
            area_name="山东",
            region="华北",
            target_date=target_date,
            target_hours=target_rows,
            hist_da_by_date=hist_da_polluted,
            hist_phys_by_date=hist_phys,
        )
        self.assertEqual(
            [r["p50"] for r in fc_clean["hourly"]],
            [r["p50"] for r in fc_polluted["hourly"]],
        )
        self.assertEqual(
            [r["p10"] for r in fc_clean["hourly"]],
            [r["p10"] for r in fc_polluted["hourly"]],
        )

        # 3. 明日储能 1 充 1 放与 2 充 2 放 LP 调度计划
        plan = price_forecast.build_tomorrow_storage_plan(fc_clean["hourly"], power_mw=10.0, capacity_mwh=20.0)
        self.assertGreater(plan["one_cycle"]["net_revenue_yuan"], 1000.0)
        self.assertLessEqual(plan["one_cycle"]["conservative_yuan"], plan["one_cycle"]["net_revenue_yuan"])
        self.assertGreaterEqual(plan["one_cycle"]["upside_yuan"], plan["one_cycle"]["net_revenue_yuan"])
        self.assertTrue(len(plan["one_cycle"]["charge_windows"]) >= 1)
        self.assertTrue(len(plan["one_cycle"]["discharge_windows"]) >= 1)

    def test_d1_verification_quantitative_price_mae_and_ensemble_row(self) -> None:
        now_cst = datetime.now(CST)
        today_str = now_cst.date().isoformat()
        da_24 = [
            320, 310, 300, 295, 300, 320, 355, 380,
            345, 250, 140, 80, 60, 90, 175, 295,
            430, 520, 600, 640, 600, 500, 410, 360,
        ]
        rows_24 = [
            {
                "hour": h,
                "time": f"{h:02d}:00",
                "load_gw": 60.0,
                "net_load_gw": 40.0 + (da_24[h] - 320.0) / 15.0,
                "re_avail_gw": 20.0,
                "re_actual_gw": 18.0,
                "re_curtail_gw": 2.0 if 11 <= h <= 13 else 0.0,
                "price_p10": float(da_24[h] - 45.0),
                "price_p50": float(da_24[h] + 10.0),
                "price_p90": float(da_24[h] + 55.0),
            }
            for h in range(24)
        ]
        ens_payload = {
            "generated_at": now_cst.isoformat(timespec="seconds"),
            "engine_version": "phase_f_v5",
            "model": "ensemble",
            "spot_signals": {
                "320000000000": {"name": "江苏", "region": "华东", "by_date": {today_str: rows_24}}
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
                    {"slot_end": (h + 1) * 60, "raw_time": f"{h + 1:02d}:00", "day_ahead": float(da_24[h]), "real_time": None}
                    for h in range(24)
                ]
                price_store.save_curve("320000000000", today_str, slots, now_cst.isoformat(timespec="seconds"))
                issued = (now_cst - timedelta(days=1)).replace(hour=7, minute=30)
                written = verification.archive_dispatch_payload(ens_payload, data_dir=td_path, archived_at=issued)
                self.assertEqual(written, 1)
                dash = verification.get_verification_dashboard(days=30, model="all", data_dir=td_path)
                self.assertEqual(dash["summary"]["focus_model"], "ensemble")
                self.assertAlmostEqual(dash["summary"]["price_mae_median"], 10.0, places=1)
                self.assertAlmostEqual(dash["summary"]["p10_p90_cov_median"], 100.0, places=1)
                self.assertEqual(len(dash["model_leaderboard"]), 5)
                self.assertEqual(dash["model_leaderboard"][0]["model"], "ensemble")

    def test_briefing_webhook_ssrf_masking_and_idempotent_schedule(self) -> None:
        # 1. SSRF 护栏拦截 HTTP、回环、内网 IP 与元数据地址
        for bad_url in (
            "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
            "https://localhost/hook",
            "https://127.0.0.1/hook",
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.1/hook",
            "https://192.168.1.5/hook",
        ):
            with self.assertRaises(ValueError):
                briefing.validate_webhook_url(bad_url)

        # 2. URL 脱敏遮罩 + 幂等 08:00 定时调度
        secret_url = "https://open.feishu.cn/open-apis/bot/v2/hook/a1b2c3d4-secret-99887766"
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            saved = briefing.upsert_webhook(
                name="交易团队飞书",
                channel_type="feishu",
                url=secret_url,
                enabled=True,
                push_hour=8,
                push_minute=0,
                data_dir=td_path,
            )
            self.assertNotIn("secret", saved["url_masked"])
            self.assertIn("****", saved["url_masked"])

            listed = briefing.list_webhooks(data_dir=td_path)
            self.assertEqual(len(listed["webhooks"]), 1)
            self.assertNotIn("secret", json.dumps(listed))

            fake_briefing = {
                "generated_at": "2026-12-26T08:02:00+08:00",
                "target_date": "2026-12-27",
                "model": "ensemble",
                "headline": "测试晨报",
                "markdown": "## 测试盘前晨报",
                "sections": {},
            }
            mock_resp = SimpleNamespace(status_code=200, text="ok")
            mock_client = AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            mock_client.post.return_value = mock_resp

            with (
                patch.object(briefing, "build_daily_briefing", new=AsyncMock(return_value=fake_briefing)),
                patch.object(briefing, "_check_resolved_host_public", return_value=None),
                patch.object(briefing.httpx, "AsyncClient", return_value=mock_client),
            ):
                t_0805 = datetime(2026, 12, 26, 8, 5, tzinfo=CST)
                sent1 = asyncio.run(briefing.run_scheduled_briefings_once(now_cst=t_0805, data_dir=td_path))
                self.assertEqual(sent1, 1)
                # 同一天 08:10 再次触发必须幂等返回 0，绝不重复推送
                t_0810 = datetime(2026, 12, 26, 8, 10, tzinfo=CST)
                sent2 = asyncio.run(briefing.run_scheduled_briefings_once(now_cst=t_0810, data_dir=td_path))
                self.assertEqual(sent2, 0)

            # 验证协议格式（飞书/钉钉/企微）
            self.assertEqual(briefing.format_webhook_payload("feishu", fake_briefing)["msg_type"], "interactive")
            self.assertEqual(briefing.format_webhook_payload("dingtalk", fake_briefing)["msgtype"], "markdown")
            self.assertEqual(briefing.format_webhook_payload("wecom", fake_briefing)["msgtype"], "markdown")

    def test_phase_gh_rest_open_api_mcp_and_vpp_live_endpoints(self) -> None:
        fake_disp = _make_sample_dispatch("ensemble")
        fake_disp["ensemble_meta"] = {
            "available_models": ["ifs", "gfs", "aifs", "grapes"],
            "model_count": 4,
            "weights": {"ifs": 0.34, "aifs": 0.28, "gfs": 0.22, "grapes": 0.16},
            "weight_source": "prior",
            "evaluated_days": 0,
        }
        fake_key_info = {"id": 1, "user_id": 1, "name": "test-key"}
        price_forecast._FORECAST_CACHE.clear()

        with (
            patch("app.grid.forecast.grid_dispatch_forecast", new=AsyncMock(return_value=fake_disp)),
            patch.object(price_forecast, "_tomorrow_cst", return_value="2026-12-27"),
            patch.object(price_forecast, "load_historical_hourly_da", return_value={
                "320000000000": {"2026-12-25": np.linspace(100, 400, 24)},
            }),
            patch.object(open_api_store, "verify_and_consume_token", return_value=(fake_key_info, None, 200, {})),
            patch.object(open_api_store, "record_usage", return_value=None),
        ):
            client = TestClient(main_mod.app)

            # 1. /api/price/forecast
            r_pf = client.get("/api/price/forecast?model=ensemble")
            self.assertEqual(r_pf.status_code, 200, r_pf.text)
            pf_body = r_pf.json()
            self.assertEqual(pf_body["province_count"], 2)
            self.assertIn("storage_plan", pf_body["provinces"][0])

            # 2. /api/grid/briefing
            r_br = client.get("/api/grid/briefing?model=ensemble")
            self.assertEqual(r_br.status_code, 200, r_br.text)
            br_body = r_br.json()
            self.assertIn("markdown", br_body)
            self.assertIn("top_arbitrage", br_body["sections"])

            # 3. 4 个商业 Open API v1 端点
            for path in (
                "/api/v1/grid/dispatch?hours=48&model=ensemble",
                "/api/v1/grid/watersheds?basin=长江三峡",
                "/api/v1/energy/spot-forecast?province=山东",
                "/api/v1/energy/trading-briefing",
            ):
                resp = client.get(path, headers={"Authorization": "Bearer test_token"})
                self.assertEqual(resp.status_code, 200, f"{path}: {resp.text}")

            # 4. Remote MCP v1.4.0 tools/list & tools/call
            r_list = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_list.status_code, 200)
            tool_names = {t["name"] for t in r_list.json()["result"]["tools"]}
            self.assertTrue(
                {"get_grid_dispatch", "get_watershed_hydrology", "get_spot_price_forecast", "get_trading_briefing"}.issubset(tool_names)
            )
            self.assertEqual(mcp_server.SERVER_INFO["version"], "1.4.0")

            r_call = client.post(
                "/api/mcp",
                headers={"Authorization": "Bearer test_token"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_spot_price_forecast", "arguments": {"province": "江苏"}},
                },
            )
            self.assertEqual(r_call.status_code, 200, r_call.text)
            self.assertFalse(r_call.json()["result"]["isError"])

            # 5. VPP 实时物理电网联动接口
            r_vpp = client.get("/api/vpp/demo/live-grid-plan?preset=10mw20h&area_code=320000000000")
            self.assertEqual(r_vpp.status_code, 200, r_vpp.text)
            vpp_body = r_vpp.json()
            self.assertEqual(vpp_body["area_name"], "江苏")
            self.assertEqual(len(vpp_body["schedule"]["p50_96"]), 96)
            self.assertIn("grid_signal", vpp_body)

    def test_pack_hourly_schedule_and_divergence_calibration(self):
        # 1. 18:00-19:30 + 19:45-20:00 应紧致合并为单段连续窗 18:00-19:45，能量与收益严格守恒
        c_96 = [0.0] * 96
        d_96 = [0.0] * 96
        for idx in (72, 73, 74, 75, 76, 77, 79):  # 18:00-19:30 + 19:45-20:00
            d_96[idx] = 2.5
        c_pack, d_pack = price_forecast.pack_hourly_schedule(c_96, d_96)
        self.assertAlmostEqual(sum(d_pack), sum(d_96), places=6)
        wins = price_forecast._slots_to_windows(d_pack)
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["start"], "18:00")
        self.assertEqual(wins[0]["end"], "19:45")
        self.assertAlmostEqual(wins[0]["energy_mwh"], 17.5, places=2)

        # 2. 分歧度阈值校准：大省正常 7.9% / 8.5 GW 为低分歧，新疆 54.5% / 29.9 GW 为高分歧
        self.assertEqual(price_forecast._divergence_level(7.9, 8.58), "low")
        self.assertEqual(price_forecast._divergence_level(23.1, 6.98), "medium")
        self.assertEqual(price_forecast._divergence_level(54.5, 29.91), "high")


if __name__ == "__main__":
    unittest.main()
