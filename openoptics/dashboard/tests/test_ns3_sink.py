# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
"""Ns3MetricSink without ns-3: its snapshot callbacks are plain Python."""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from openoptics.dashboard.collectors.ns3_metrics import Ns3MetricSink
from openoptics.dashboard.events import MetricSample
from openoptics.dashboard.storage.repository import Repository

ROWS_PER_TOR_SNAPSHOT = 8


class TestNs3MetricSink(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "db.sqlite3"
        self.repo = Repository(self.db_path)
        self.addCleanup(self.repo.close)
        self.epoch = self.repo.create_epoch("test")
        self.published = []
        self.broker = SimpleNamespace(publish_threadsafe=self.published.append)
        # Count the transactions.
        self.writes = []
        real_insert = self.repo.insert_samples

        def insert(samples, **kw):
            samples = list(samples)
            self.writes.append(len(samples))
            real_insert(samples, **kw)

        self.repo.insert_samples = insert

    def sink(self, **kw):
        kw.setdefault("flush_interval_s", 60)    # no timer flush unless asked
        sink = Ns3MetricSink(**kw)
        sink.bind(self.repo, self.broker, self.epoch.id)
        self.addCleanup(sink.close)
        return sink

    def stored(self):
        # As another process sees it: only what is committed.
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        return conn.execute(
            "SELECT metric_type, device, value, timestep FROM metric_samples "
            "ORDER BY id").fetchall()

    def snapshot(self, sink, sim_time_us, nb_tor=16):
        for tor in range(nb_tor):
            sink.on_tor_snapshot(sim_time_us, tor, 1, 2, 3, 4, 5, 6, 7, 8)

    def test_snapshots_are_written_in_batches_not_one_by_one(self):
        sink = self.sink(flush_rows=1000)
        for step in range(20):
            self.snapshot(sink, step * 100)
        total = 20 * 16 * ROWS_PER_TOR_SNAPSHOT            # 2560
        self.assertEqual(self.writes, [1000, 1000])
        self.assertEqual(len(self.stored()), 2000)
        sink.flush()
        self.assertEqual(self.writes, [1000, 1000, total - 2000])
        self.assertEqual(len(self.stored()), total)
        sink.flush()                                       # nothing left
        self.assertEqual(len(self.writes), 3)

    def test_close_writes_what_is_left_and_keeps_the_order(self):
        sink = self.sink(flush_rows=100)
        for step in range(5):
            sink.on_ocs_snapshot(step * 100, step, 0)
        self.assertEqual(self.stored(), [])
        sink.close()
        self.assertEqual(
            [(t, v) for m, _, v, t in self.stored() if m == "ocs_forward"],
            [(0, 0), (100, 1), (200, 2), (300, 3), (400, 4)])

    def test_tail_is_written_by_the_timer_without_another_snapshot(self):
        sink = self.sink(flush_rows=10_000, flush_interval_s=0.05)
        sink.on_ocs_snapshot(100, 1, 0)
        deadline = time.monotonic() + 5
        while not self.stored() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.stored()), 2)
        # And the timer is armed again for later samples.
        sink.on_ocs_snapshot(200, 2, 0)
        deadline = time.monotonic() + 5
        while len(self.stored()) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.stored()), 4)

    def test_timestep_keeps_microsecond_resolution(self):
        """100 us slices: every snapshot gets its own timestep."""
        sink = self.sink()
        for step in range(5000):
            sink.on_ocs_snapshot(step * 100, step, 0)
        sink.flush()
        steps = [t for m, _, _, t in self.stored() if m == "ocs_forward"]
        self.assertEqual(steps, [step * 100 for step in range(5000)])

    def test_every_sample_is_still_published_live_at_once(self):
        sink = self.sink(flush_rows=10_000)
        self.snapshot(sink, 100, nb_tor=2)
        self.assertEqual(self.writes, [])                  # not stored yet
        self.assertEqual(len(self.published), 2 * ROWS_PER_TOR_SNAPSHOT)
        self.assertTrue(all(isinstance(e, MetricSample) for e in self.published))
        self.assertEqual({e.timestep for e in self.published}, {100})

    def test_a_failed_write_is_logged_and_later_ones_go_through(self):
        sink = self.sink(flush_rows=2)
        counting_insert = self.repo.insert_samples

        def fail(samples, **kw):
            raise sqlite3.OperationalError("disk full")

        self.repo.insert_samples = fail
        with self.assertLogs("openoptics.dashboard.collectors.ns3_metrics", "ERROR"):
            sink.on_ocs_snapshot(100, 1, 0)
        self.repo.insert_samples = counting_insert
        sink.on_ocs_snapshot(200, 2, 0)
        self.assertEqual({t for _, _, _, t in self.stored()}, {200})

    def test_flush_and_close_before_bind_are_safe(self):
        sink = Ns3MetricSink()
        sink.flush()
        sink.close()


if __name__ == "__main__":
    unittest.main()
