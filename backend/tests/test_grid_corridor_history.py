"""历史校准的时间隔离、通道口径、双向潮流和调度优先级。"""
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

import numpy as np

from app.grid import corridor_history as ch, dispatch, topology, transmission as tx


class CorridorHistoryTests(unittest.TestCase):
    def test_no_lookahead_and_correct_annual_mapping(self):
        self.assertEqual(ch.select(2022, before=date(2026, 12, 28)), {})
        early = ch.select(2024, before=date(2024, 11, 5))
        self.assertEqual(early["dc_jiquan"].year, 2022)
        self.assertNotIn("dc_sc_zj", early)
        refs = ch.select(2024, before=date(2025, 1, 1))
        self.assertEqual({r.year for r in refs.values()}, {2023})
        self.assertAlmostEqual(refs["dc_sc_js"].mw * 8760 / 1e5, 543)
        self.assertAlmostEqual(refs["dc_yanhuai"].mw * 8760 / 1e5, 472)
        older = ch.select(2025, before=date(2025, 3, 31))
        newer = ch.select(2025, before=date(2025, 4, 1))
        self.assertEqual(older["dc_yanhuai"].year, 2023)
        self.assertEqual(newer["dc_yanhuai"].year, 2024)
        self.assertNotEqual(ch.version(older), ch.version(newer))
        self.assertAlmostEqual(newer["dc_lingshao"].mw * 8784 / 1e5, 557.13)

    def test_actual_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            refs = ch.live(Path(td), date(2026, 12, 28))
        self.assertEqual(Counter(r.kind for r in refs.values()), {
            "年度送电": 17, "区间送电": 2, "双向总量": 3, "分项下界": 3, "分项核对": 3})
        self.assertNotIn("ac_fj_gd", refs)
        self.assertNotIn("dc_shanwan", refs)
        self.assertEqual(refs["dc_jiquan"].year, 2025)
        self.assertAlmostEqual(refs["dc_hayu"].mw, 27.67e6 / (273 * 24))
        self.assertEqual(tx.baseline(ch.EDGES["dc_lingshao"], dispatch.DispatchParams()), (8000, 0))

    def test_real_hours_and_cutoff(self):
        now = date(2026, 12, 28)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "grid_history.csv"
            text = "kind,key,hour,flow_mw,limit_mw,source\n"
            for d in range(15):
                for h in range(24):
                    text += f"corridor,ac_gs_nx,{now-timedelta(days=d)}T{h:02d}:00+08:00,{-d},200,核验\n"
            (root / "grid_actuals.csv").write_text(text)
            self.assertNotIn("ac_gs_nx", ch.live(root, now))
            path.write_text(text)
            self.assertNotIn("ac_gs_nx", ch.live(root, now - timedelta(days=1)))
            self.assertEqual(ch.live(root, now)["ac_gs_nx"].hourly, (-7.5,) * 24)
            path.write_text(text.replace(",-1,", ",-999999,"))
            self.assertNotIn("ac_gs_nx", ch.live(root, now))

    def test_bidirectional_net_and_overrides(self):
        nodes = [replace(n, pumped_hydro_gw=0, bess_gw=0, conv_marginal_cost=4, hydro_gw=0)
                 for n in topology.GRID_NODES[:2]]
        a, b = [n.node_id for n in nodes]
        edge = topology.GridCorridor("ab", "试验通道", a, b, "ac_tie", 1000, 500, loss_rate=0)
        when = tx.hour("2026-12-28T00:00+08:00")
        zeros = {k: np.zeros(3) for k in (a, b)}
        def solve(ref):
            return dispatch.solve_dispatch_window(
                timestamps=[(when + timedelta(hours=h)).isoformat() for h in range(3)],
                nodes=nodes, corridors=[edge], analyze_limits=True, history={"ab": ref},
                constraints={"ab": {1: tx.Constraint(0, 0, None, when, "停运"),
                                    2: tx.Constraint(None, None, 100, when, "计划")}},
                wind_avail_mw=zeros, loads_mw={k: np.full(3, 500.) for k in (a, b)},
                conv_max_mw={k: np.full(3, 1500.) for k in (a, b)},
                solar_cent_avail_mw=zeros, solar_dpv_avail_mw=zeros, must_run_mw=zeros)
        hourly = ch.Reference(2026, "逐时实绩", -200, "", "", (-200.,) * 24, "2026-12-27")
        result = solve(hourly)
        np.testing.assert_allclose(result["corridors"]["ab"], [-170, 0, 100], atol=1e-6)
        self.assertEqual(result["diagnostics"]["schedule_hours"], 1)
        self.assertEqual(result["diagnostics"]["history_blocks"], 1)
        self.assertEqual(solve(replace(hourly, end="2026-12-28"))["diagnostics"]["history_blocks"], 0)
        gross = ch.Reference(2024, "双向总量", 200, "", "")
        self.assertAlmostEqual(solve(gross)["corridors"]["ab"][0], 0)
        self.assertEqual(solve(replace(gross, kind="分项核对"))["diagnostics"]["history_blocks"], 0)
