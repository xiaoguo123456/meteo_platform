"""用构造的授权记录检查小时对齐、版本隔离、调度优先级与核验导出。"""
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from app.config import Settings
from app.grid import corridor_history, measurements as m, limit_feed, transmission as tx, transmission_verify

T = datetime(2025, 11, 1, tzinfo=tx.CST)
DAY = timedelta(days=1)
CID = "ac_fj_gd"


def row(ts=T, flow=-300, forward=900, reverse=600, size=60, published=T + DAY, source="样例"):
    return [CID, ts.isoformat(), size, published.isoformat(), flow, forward, reverse, source]


def data(*rows):
    return ("\n".join(",".join(map(str, r)) for r in [m.HEADER, *rows]) + "\n").encode()


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = m.archive(self.root, "")
        self.cfg = Settings(data_dir=self.root, grid_history_url="", grid_limits_url="")
        mock = patch("app.config.get_settings", return_value=self.cfg)
        mock.start()
        self.addCleanup(mock.stop)

    def test_quarters_and_export(self):
        rows = [row(T + timedelta(minutes=i * 15), flow=-100 * i, size=15) for i in range(4)]
        self.assertEqual(m.ingest(self.path, data(*rows), T + DAY), 4)
        self.assertEqual(m.ingest(self.path, data(*rows), T + DAY), 0)
        self.assertEqual(m.read(self.path, T.date(), T + DAY), {})
        out = self.root / "实绩.csv"
        m.export(self.path, out, T.date(), T + 2 * DAY)
        self.assertEqual(transmission_verify._read_actuals(out)["2025-11-01"]["corridor", CID, 0], (-150, 600))
        for index, field in [(4, 100), (6, 500)]:
            sample = [r.copy() for r in rows]
            sample[0][index] = field
            for r in sample:
                r[3] = (T + index * DAY).isoformat()
            m.ingest(self.path, data(*sample), T + index * DAY)
            obs = m.read(self.path, T.date(), T + 10 * DAY)[CID, T]
            self.assertFalse(obs.comparable)
        self.assertEqual(obs.reverse, 500)

    def test_revision_is_atomic_and_cut_off_by_receipt(self):
        m.ingest(self.path, data(row()), T + DAY)
        with self.assertRaises(ValueError):
            m.ingest(self.path, data(row(T + timedelta(hours=1)), row(flow=500)), T + 2 * DAY)
        m.ingest(self.path, data(row(flow=500, published=T + 2 * DAY)), T + 5 * DAY)
        old = m.read(self.path, T.date(), T + 4 * DAY)
        self.assertEqual(len(old), 1)
        self.assertEqual(old[CID, T].flow, -300)
        self.assertEqual(m.read(self.path, T.date(), T + 6 * DAY)[CID, T].flow, 500)

    def test_reject_invalid_or_incomplete(self):
        quarters = [row(T + timedelta(minutes=i * 15), size=15) for i in range(4)]
        for batch in [[row(), row()], [row(size=30)], quarters[1:], [row(flow="NaN")], [row(forward=-1)],
                      [row(flow=2001)], [row(reverse=0)], [row(source="")], [row(published=T)],
                      [row(flow="", forward="", reverse="")], [row(published=T + 2 * DAY)],
                      [row(T + timedelta(minutes=1))], [row(T.replace(tzinfo=None))],
                      [row(size=15, source="其他"), *quarters[1:]], [row(size=15, flow=""), *quarters[1:]]]:
            with self.assertRaises(ValueError):
                m.ingest(self.path, data(*batch), T + DAY)
        self.assertFalse(self.path.exists())

    def test_separate_values_and_outages(self):
        rows = [row(flow="", reverse=""), row(T + timedelta(hours=1), forward="", reverse=""),
                row(T + timedelta(hours=2), flow=0, reverse=0), row(T + timedelta(hours=3), flow=-610)]
        m.ingest(self.path, data(*rows), T + DAY)
        hours = m.read(self.path, T.date(), T + 2 * DAY)
        self.assertEqual([h.trainable for h in hours.values()], [False, True, False, False])
        self.assertIsNone(hours[CID, T].flow)

    def test_profile_and_historical_limits(self):
        issued = T + 14 * DAY
        rows = [row(T + timedelta(hours=i), published=issued) for i in range(14 * 24)]
        m.ingest(self.path, data(*rows), issued)
        self.assertNotIn(CID, corridor_history.live(self.root, issued.date()))
        now = issued + DAY
        profile = corridor_history.live(self.root, now.date())[CID]
        self.assertEqual(profile.hourly, (-300,) * 24)
        self.assertEqual(profile.end, "2025-11-14")
        version, records = tx.read_constraints(self.root, now)
        self.assertTrue(version)
        self.assertEqual(tx.window(records, [T.isoformat()], as_of=now), {})
        inferred = tx.window(records, [now.isoformat()], as_of=now)[CID][0]
        self.assertTrue(inferred.inferred_only)
        self.assertEqual((inferred.forward, inferred.reverse), (900, 600))
        self.assertGreaterEqual(inferred.reverse_samples, 7)
        records[CID, now] = tx.Constraint(0, 0, None, now, "检修")
        explicit = tx.window(records, [now.isoformat()], as_of=now)[CID][0]
        self.assertFalse(explicit.inferred_only)
        blocks = list(corridor_history.blocks(m.EDGES[CID], profile, [now, now + timedelta(hours=1)],
                                              {0: explicit, 1: inferred}, [1, 1], [1, 1], 0))
        self.assertEqual(blocks[0][0], [1])
        self.assertNotEqual(tx.read_constraints(self.root, now + DAY)[0], version)
        self.assertNotIn(CID, corridor_history.live(self.root, (issued + 60 * DAY).date()))

    async def test_authorized_refresh(self):
        url = "https://example.org/sample.csv"
        cfg = Settings(data_dir=self.root, grid_history_url=url, grid_history_token="test")
        def reply(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test")
            if request.url.path == "/next":
                return httpx.Response(302, headers={"Location": url})
            return httpx.Response(200, content=data(row()))
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            self.assertEqual(await limit_feed.refresh_history(cfg, client), 1)
            self.assertEqual(await limit_feed.refresh_history(cfg, client), 0)
            self.assertTrue(m.archive(self.root, url).exists())
            self.assertFalse(self.path.exists())
            cfg.grid_history_url = "https://example.org/next"
            with self.assertRaises(httpx.HTTPStatusError):
                await limit_feed.refresh_history(cfg, client)
            for bad in ["http://example.org", url + "?key=bad", "https://user@example.org"]:
                cfg.grid_history_url = bad
                with self.assertRaises(ValueError):
                    await limit_feed.refresh_history(cfg, client)
