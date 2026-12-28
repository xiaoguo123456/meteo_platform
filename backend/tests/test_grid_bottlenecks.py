"""输电约束的反事实复算，全部采用构造输入，不依赖现网资料。"""
from dataclasses import replace
from datetime import datetime, timedelta
import unittest

import numpy as np

from app.grid import bottlenecks, dispatch, metrics, topology, transmission as tx


class BottleneckTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, tzinfo=tx.CST)
        self.nodes = [replace(n, pumped_hydro_gw=0, bess_gw=0, conv_marginal_cost=4, hydro_gw=0)
                      for n in topology.GRID_NODES[:2]]
        self.u, self.v = [n.node_id for n in self.nodes]
        self.c = topology.GridCorridor("ab", "试验通道", self.u, self.v, "ac_tie", 1000, 500, loss_rate=0)

    def solve(self, *, wind=2000, local=0, load=1500, reverse=False, corridors=None, constraints=None):
        a, b = (self.v, self.u) if reverse else (self.u, self.v)
        zeros = {k: np.zeros(2) for k in (a, b)}
        return dispatch.solve_dispatch_window(
            timestamps=[(self.now + timedelta(hours=h)).isoformat() for h in range(2)],
            nodes=self.nodes, corridors=corridors or (self.c,), analyze_limits=True,
            wind_avail_mw={**zeros, a: np.full(2, float(wind))},
            loads_mw={**zeros, b: np.full(2, float(load))},
            conv_max_mw={**zeros, b: np.full(2, float(local))},
            solar_cent_avail_mw=zeros, solar_dpv_avail_mw=zeros, must_run_mw=zeros,
            constraints=constraints)

    def test_direction_and_supply(self):
        for reverse, expected in ((False, 680), (True, 340)):
            sol = self.solve(reverse=reverse)
            np.testing.assert_allclose(sol["corridors"]["ab"], -expected if reverse else expected)
            impact = sol["impacts"]["ab"]
            self.assertGreater(min(impact["hourly_shadow"]), 0)
            self.assertAlmostEqual(impact["curtail_saved_mwh"], 2 * expected * .1)
            self.assertAlmostEqual(impact["unserved_saved_mwh"], 2 * expected * .1)
            self.assertEqual(sol["diagnostics"]["schedule_deviation_gwh"], 0)

    def test_independent_relaxations_and_outage(self):
        other = replace(self.c, corridor_id="cd", cap_mw=500)
        result = self.solve(local=1500, corridors=(self.c, other), constraints={
            "ab": {1: tx.Constraint(0, 0, 0, self.now, "停运")}})
        a, b = result["impacts"].values()
        self.assertEqual(a["hourly_shadow"][1], 0)
        self.assertEqual(a["unserved_saved_mwh"], 0)
        self.assertEqual(a["curtail_saved_mwh"], 68)
        self.assertEqual(b["curtail_saved_mwh"], 68)
        self.assertEqual(result["corridors"]["ab"][1], 0)
        self.assertEqual(self.solve(load=100)["impacts"]["ab"]["objective_gain"], 0)

    def test_plan_and_reported_limit(self):
        for limit, expected in ((None, 850), (400, 400), (0, 0)):
            op = tx.Constraint(limit, None, 850, self.now, "计划")
            result = self.solve(constraints={"ab": {0: op}})
            self.assertAlmostEqual(result["corridors"]["ab"][0], expected)
            base = dict(corridor_id="ab", eff_cap_gw=.68, normal_cap_gw=.68, eff_rev_cap_gw=.34,
                        operations=[dict(index=0, forward_gw=limit and limit / 1000, plan_gw=.85)])
            row = metrics.corridor_metrics(base, [expected / 1000], ["t"])
            self.assertEqual(row["hourly_loading_pct"], [100 if expected else None])
        self.assertEqual(tx.at((0, 0), tx.Constraint(None, None, 850, self.now, "计划")), (0, 0))

    def test_historical_peak_keeps_floor_and_reverse(self):
        p = dispatch.DispatchParams()
        edge = next(e for e in topology.GRID_CORRIDORS if e.corridor_id == "ac_fj_gd")
        self.assertEqual(tx.normal_capacity(edge, p), (1360, 1360))
        self.assertEqual(tx.baseline(edge, p), (2000, 1360))
        self.assertEqual(tx.at(tx.baseline(edge, p), tx.Constraint(0, None, 1000, self.now, "停运")), (0, 1360))
        sample = {}
        for d in range(1, 29):
            day = self.now - timedelta(days=d)
            sample[edge.corridor_id, day] = tx.Constraint(700 if day.weekday() >= 5 else 1600, None, None, day, "公布")
        weekend = self.now + timedelta(days=5)
        picked = tx.window(sample, [weekend.isoformat()], as_of=self.now)[edge.corridor_id][0]
        self.assertEqual((picked.forward, picked.forward_samples), (700, 8))

    def test_ensemble_alignment_and_disagreement(self):
        weights = {"a": .6, "b": .4}
        times = ["t", "u"]
        positions = {k: {"t": 0, "u": 1} for k in weights}

        def row(flow, saved):
            return dict(hourly_gw=flow, impact=dict(hourly_shadow=[2, 3], objective_gain=1000,
                                                   curtail_saved_mwh=saved, unserved_saved_mwh=0))

        pairs = {"a": row([2, 2], 100), "b": row([-2, 2], 50)}
        mixed = bottlenecks.blend(pairs, weights, times, positions, [.4, 2])
        self.assertEqual(mixed["curtail_saved_mwh"], 80)
        self.assertEqual(mixed["hourly_support"], [.6, 1.])
        self.assertEqual(mixed["hourly_shadow"], [1.2, 3.])
        positions["b"] = {"s": 0, "t": 1}
        shifted = bottlenecks.blend(pairs, weights, times, positions, [2, 2])
        self.assertEqual(shifted["hourly_support"], [1., 1.])
        self.assertNotIn("curtail_saved_mwh", shifted)
        del pairs["a"]["impact"]
        self.assertIsNone(bottlenecks.blend(pairs, weights, times, positions, [2, 2]))
