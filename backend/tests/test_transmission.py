"""输电依据、运行表、停运约束与事前验证。以下分时计划及实绩均为构造样本。"""
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

from app.grid import dispatch, metrics, topology, transmission as tx, transmission_verify, verification

NOW = datetime(2026, 12, 27, 8, tzinfo=tx.CST)
START = NOW + timedelta(hours=16)
HEADER = "corridor_id,hour,published_at,forward_mw,reverse_mw,plan_mw,source\n"
EDGES = {e.corridor_id: e for e in topology.GRID_CORRIDORS}


class TransmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "grid_limits.csv"

    def test_registry_and_energy(self):
        book = json.loads(Path(topology.__file__).with_name("corridor_reference.json").read_text())
        self.assertEqual(len(EDGES), 72)
        self.assertEqual(len({s["url"] for s in book["sources"].values()}), len(book["sources"]))
        for s in book["sources"].values():
            self.assertTrue(s["title"].strip())
            host = urlparse(s["url"]).hostname
            self.assertTrue(host.endswith(".gov.cn") or host in {"www.impc.com.cn", "www.csg.cn"})
            self.assertLessEqual(datetime.fromisoformat(s["date"]), datetime.fromisoformat(book["reviewed"]))
        for cid, edge in EDGES.items():
            row = book["corridors"][cid]
            self.assertTrue(edge.sources and edge.note and all(row["search"]), cid)
            self.assertEqual(edge.cap_mw, row["base_mw"])
            if "energy_reference" in row:
                ref = row["energy_reference"]
                hours = ((datetime.fromisoformat(ref["end"]) - datetime.fromisoformat(ref["start"])).days + 1) * 24
                self.assertLessEqual(ref["twh"] * 1e6 / hours, tx.baseline(edge, dispatch.DispatchParams())[0])
        self.assertEqual(EDGES["dc_jinshang"].cap_mw, 8000)
        self.assertEqual(tx.baseline(EDGES["dc_shanwan"], dispatch.DispatchParams()), (0, 0))

    def test_revisions_and_zero(self):
        self.assertEqual(tx.read_constraints(self.root, NOW), ("", {}))
        row = f"dc_qingyu,{START.isoformat()},{NOW.isoformat()},4000,,3500,示例\n"
        self.path.write_text(HEADER + row + f"dc_qingyu,{START.isoformat()},2026-12-27T08:10+08:00,0,,,检修\n")
        v1, data = tx.read_constraints(self.root, NOW)
        self.assertEqual(data["dc_qingyu", START].plan, 3500)
        v2, data = tx.read_constraints(self.root, NOW + timedelta(minutes=10))
        self.assertNotEqual(v1, v2)
        self.assertEqual(tx.at((6080, 0), data["dc_qingyu", START]), (0, 0))
        self.assertIsNone(data["dc_qingyu", START].plan)
        for bad in [row * 2, row.replace("4000", "9000"), row.replace("4000", "nan"),
                    row.replace("4000,", "4000,1"), row.replace("+08:00", ""), row.replace("示例", "")]:
            self.path.write_text(HEADER + bad)
            with self.assertRaises(ValueError):
                tx.read_constraints(self.root, NOW)

    def test_median_limit_is_directional_and_does_not_leak(self):
        def record(f, r=None, p=None):
            return tx.Constraint(f, r, p, NOW, "样例")
        cid = "ac_fj_gd"
        records = {(cid, START - timedelta(days=d)): record(1000 + d, 900, 300) for d in range(1, 8)}
        records[cid, START] = record(None, 0, 100)
        records[cid, START - timedelta(days=8)] = record(0)
        records[cid, START + timedelta(days=2)] = record(1800, 1700)
        times = [START.isoformat(), (START + timedelta(days=1)).isoformat()]
        limits = tx.window(records, times)[cid]
        self.assertEqual((limits[0].forward, limits[0].reverse, limits[0].plan), (1004, 0, 100))
        self.assertEqual((limits[1].forward_samples, limits[1].reverse, limits[1].plan), (7, 900, None))
        del records[cid, START - timedelta(days=7)]
        self.assertNotIn(1, tx.window(records, times)[cid])
        pending = {("dc_shanwan", t): r for (_, t), r in records.items() if t < START}
        self.assertEqual(tx.window(pending, times), {})

    def test_outage_plan_and_restart(self):
        cid = "dc_shanwan"
        edge = EDGES[cid]
        nodes = tuple(replace(topology.GRID_NODE_BY_ID[n], pumped_hydro_gw=0, bess_gw=0)
                      for n in (edge.from_node, edge.to_node))
        times = [(START + timedelta(hours=h)).isoformat() for h in range(5)]
        zeros = {n.node_id: np.zeros(5) for n in nodes}
        load = {**zeros, edge.to_node: np.full(5, 6000.)}
        cm = {n.node_id: np.full(5, 10000.) for n in nodes}
        limits = {i: tx.Constraint(cap, None, 3000, NOW, "示例") for i, cap in enumerate([4000, 0, 4000, 4000])}
        result = dispatch.solve_dispatch_window(
            timestamps=times, loads_mw=load, wind_avail_mw=zeros, solar_cent_avail_mw=zeros,
            solar_dpv_avail_mw=zeros, must_run_mw=zeros, conv_max_mw=cm, nodes=nodes, corridors=(edge,),
            constraints={cid: limits})
        flow = result["corridors"][cid]
        np.testing.assert_allclose(flow[[0, 1, 3, 4]], [3000, 0, 3000, 0])
        self.assertGreater(flow[2], 0)
        self.assertLessEqual(flow[2], edge.cap_mw * edge.ramp_ratio_per_h * dispatch.DispatchParams().uhvdc_ramp_scale)
        self.assertAlmostEqual(result["diagnostics"]["schedule_deviation_gwh"], (12000 - sum(flow)) / 1000, places=4)

    def test_loading_and_boundary(self):
        base = dict(corridor_id="test", eff_cap_gw=0, eff_rev_cap_gw=0)
        stopped = metrics.corridor_metrics(base, np.zeros(2), ["a", "b"])
        self.assertIsNone(stopped["peak_loading_pct"])
        self.assertIsNone(stopped["peak_time"])
        active = metrics.corridor_metrics(dict(base, operations=[dict(index=1, reverse_gw=2)]),
                                          np.array([0, -1.8]), ["a", "b"])
        self.assertEqual(active["hourly_loading_pct"], [None, 90])
        self.assertEqual(active["avg_loading_pct"], 90)
        nodes = [dict(node_id=k, province=p) for k, p in zip("abc", "甲甲乙")]
        edges = [dict(from_node=k, to_node=v, hourly_gw=[2, -1], loss_pct=5) for k, v in ("ab", "bc")]
        self.assertEqual(metrics.province_exchange(nodes, edges, 2), {"甲": [2, -.95], "乙": [-1.9, 1]})

    def test_verification_cutoff_and_matching(self):
        payload = dict(model="ifs", engine_version="测试", province_net_gw={"甘肃省": [1] * 24},
                       times=[(START + timedelta(hours=h)).isoformat() for h in range(24)],
                       corridors=[dict(corridor_id="dc_qingyu", hourly_gw=[1] * 24, hourly_loading_pct=[91] * 24)])
        path = self.root / "actuals.csv"
        path.write_text("kind,key,hour,flow_mw,limit_mw,source\n"
                        "corridor,dc_qingyu,2026-12-28T00:00+08:00,950,1000,示例\n"
                        "corridor,dc_qingyu,2026-12-28T01:00+08:00,800,,示例\n"
                        "province,甘肃省,2026-12-28T00:00+08:00,-1000,,示例\n")
        verification.archive_dispatch_payload(payload, data_dir=self.root, archived_at=NOW + timedelta(seconds=1))
        self.assertFalse(transmission_verify.evaluate(self.root, path)["分组"])
        verification.archive_dispatch_payload(payload, data_dir=self.root, archived_at=NOW)
        payload["corridors"][0]["hourly_gw"] = [5] * 24
        for delta in [1, -1]:
            verification.archive_dispatch_payload(payload, data_dir=self.root, archived_at=NOW + timedelta(seconds=delta))
        report = {r["对象"]: r for r in transmission_verify.evaluate(self.root, path)["分组"]}
        self.assertEqual(report["dc_qingyu"]["平均绝对误差MW"], 125)
        self.assertEqual(report["dc_qingyu"]["高载可评小时数"], 1)
        self.assertEqual(report["dc_qingyu"]["高载召回率"], 1)
        self.assertEqual(report["甘肃省"]["方向命中率"], 0)
        self.assertIsNone(report["甘肃省"]["高载准确率"])
