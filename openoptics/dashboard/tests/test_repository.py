# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from openoptics.dashboard.events import MetricSample
from openoptics.dashboard.storage.repository import Repository


class TestRepository(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.repo = Repository(Path(self._tmpdir.name) / "test.sqlite3")

    def tearDown(self):
        self.repo.close()
        self._tmpdir.cleanup()

    def test_init_seeds_builtin_metric_types(self):
        types = {m.metric_type for m in self.repo.list_metric_types()}
        self.assertIn("queue_depth", types)
        self.assertIn("drop_count", types)

    def test_metric_types_listed_by_sort_order(self):
        ordered = [m.metric_type for m in self.repo.list_metric_types()]
        self.assertLess(
            ordered.index("queue_depth"), ordered.index("drop_count"),
            "queue_depth should come before drop_count per its sort_order",
        )

    def test_custom_metric_type_sort_order(self):
        # A type with a low sort_order should come before the built-ins.
        self.repo.upsert_metric_type(
            "top_priority", display_name="Top", unit=None, chart_kind="line",
            sort_order=1,
        )
        ordered = [m.metric_type for m in self.repo.list_metric_types()]
        self.assertEqual(ordered[0], "top_priority")

    def test_epoch_naming_appends_suffix_on_collision(self):
        names = [self.repo.create_unique_epoch("21-04-2026").display_name
                 for _ in range(3)]
        self.assertEqual(names, ["21-04-2026", "21-04-2026 (1)", "21-04-2026 (2)"])

    def test_insert_and_query_samples_round_trip(self):
        epoch = self.repo.create_epoch("ep1")
        samples = [
            MetricSample(
                metric_type="queue_depth",
                device="tor0",
                value=float(i),
                timestep=i,
                timestamp=time.time(),
                epoch_id=epoch.id,
                labels={"port": 0, "queue": i},
            )
            for i in range(3)
        ]
        self.repo.insert_samples(samples)

        out = self.repo.query_samples(epoch.id)
        self.assertEqual([s.timestep for s in out], [0, 1, 2])
        self.assertEqual(out[0].labels, {"port": 0, "queue": 0})

    def test_query_samples_filters(self):
        epoch = self.repo.create_epoch("ep2")
        now = time.time()
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", 1, 0, now, epoch.id, {}),
            MetricSample("drop_count", "tor0", 5, 0, now, epoch.id, {}),
            MetricSample("queue_depth", "tor1", 2, 0, now, epoch.id, {}),
        ])
        other = self.repo.create_epoch("other")
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", 99, 0, now, other.id, {}),
        ])

        def rows(**kw):
            return sorted((s.metric_type, s.device, s.value)
                          for s in self.repo.query_samples(epoch.id, **kw))

        self.assertEqual(rows(metric_type="queue_depth"),
                         [("queue_depth", "tor0", 1), ("queue_depth", "tor1", 2)])
        self.assertEqual(rows(device="tor0"),
                         [("drop_count", "tor0", 5), ("queue_depth", "tor0", 1)])
        self.assertEqual(rows(metric_type="queue_depth", device="tor1"),
                         [("queue_depth", "tor1", 2)])

    def test_a_batch_is_saved_completely_or_not_at_all(self):
        epoch = self.repo.create_epoch("ep")
        now = time.time()
        good = MetricSample("queue_depth", "tor0", 1, 0, now, epoch.id, {})
        bad = MetricSample("queue_depth", "tor0", 1, 0, now, 12345, {})
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.insert_samples([good, bad, good])
        self.assertEqual(self.repo.query_samples(epoch.id), [])
        # The failure must not leave a transaction open.
        self.repo.insert_samples([good])
        self.assertEqual(len(self.repo.query_samples(epoch.id)), 1)

    def test_a_failed_commit_saves_nothing_and_does_not_block_later_writes(self):
        epoch = self.repo.create_epoch("ep")
        insert = ("INSERT INTO metric_samples "
                  "(epoch_id, metric_type, device, value, timestep, timestamp) "
                  "VALUES (?, 'queue_depth', 'tor0', 1, 0, 0)")
        with self.assertRaises(sqlite3.IntegrityError):
            with self.repo._transaction():
                # Foreign keys are now checked by COMMIT, so that is what fails.
                self.repo._conn.execute("PRAGMA defer_foreign_keys = ON")
                self.repo._conn.execute(insert, (epoch.id,))
                self.repo._conn.execute(insert, (12345,))
        self.assertEqual(self.repo.query_samples(epoch.id), [])
        self.assertEqual(self.repo.create_unique_epoch("ep").display_name, "ep (1)")

    def test_an_error_sqlite_already_rolled_back_is_still_reported(self):
        with self.assertRaisesRegex(sqlite3.OperationalError, "disk is full"):
            with self.repo._transaction():
                self.repo._conn.execute("ROLLBACK")   # as SQLite does itself
                raise sqlite3.OperationalError("database or disk is full")
        self.repo.create_unique_epoch("next")

    def test_two_processes_starting_together_get_different_names(self):
        """Two connections to one file, as two simulations would have."""
        path = Path(self._tmpdir.name) / "shared.sqlite3"
        repos = [Repository(path) for _ in range(4)]
        self.addCleanup(lambda: [r.close() for r in repos])
        barrier, names, errors = threading.Barrier(4), [], []

        def create(repo):
            try:
                for _ in range(10):
                    barrier.wait(timeout=10)
                    names.append(repo.create_unique_epoch("same").display_name)
            except Exception as e:
                errors.append(e)
                barrier.abort()

        threads = [threading.Thread(target=create, args=(r,)) for r in repos]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(names)), 40)

    def _zero_run_series(self, values, **labels):
        epoch = self.repo.create_epoch(f"zeros-{len(self.repo.list_epochs())}")
        for t, v in enumerate(values):
            self.repo.insert_samples(
                [MetricSample("queue_depth", "tor0", v, t, 0.0, epoch.id, labels)],
                skip_zero_runs=True)
        return epoch

    def _series(self, epoch):
        return [(s.timestep, s.value) for s in self.repo.query_samples(epoch.id)]

    def test_zero_runs_are_stored_as_their_first_and_last_sample(self):
        epoch = self._zero_run_series([0, 0, 0, 0, 5, 6, 0, 0, 0, 2, 0])
        # Enough to draw the same line: flat at zero until just before each rise.
        self.assertEqual(self._series(epoch), [
            (0, 0), (3, 0), (4, 5), (5, 6), (6, 0), (8, 0), (9, 2), (10, 0)])

    def test_zero_run_of_two_and_non_zero_repeats_are_kept(self):
        epoch = self._zero_run_series([3, 3, 0, 0, 3])
        self.assertEqual(
            self._series(epoch), [(0, 3), (1, 3), (2, 0), (3, 0), (4, 3)])

    def test_zero_run_still_open_is_completed_by_flush_and_by_close(self):
        epoch = self._zero_run_series([0, 0, 0])
        self.assertEqual(self._series(epoch), [(0, 0)])
        self.repo.flush_zero_runs()
        self.assertEqual(self._series(epoch), [(0, 0), (2, 0)])
        self.repo.flush_zero_runs()                      # nothing new held
        self.assertEqual(self._series(epoch), [(0, 0), (2, 0)])
        self.repo.insert_samples(
            [MetricSample("queue_depth", "tor0", 0, 3, 0.0, epoch.id, {})],
            skip_zero_runs=True)
        self.repo.close()
        rows = sqlite3.connect(Path(self._tmpdir.name) / "test.sqlite3").execute(
            "SELECT timestep, value FROM metric_samples ORDER BY id").fetchall()
        self.assertEqual(rows, [(0, 0), (2, 0), (3, 0)])

    def test_zero_runs_are_tracked_per_series(self):
        epoch = self.repo.create_epoch("per-series")
        for t in range(3):
            self.repo.insert_samples([
                MetricSample("queue_depth", "tor0", 0, t, 0.0, epoch.id, {"queue": 0}),
                MetricSample("queue_depth", "tor0", 1, t, 0.0, epoch.id, {"queue": 1}),
                MetricSample("drop_count", "tor0", 0, t, 0.0, epoch.id, {"queue": 0}),
            ], skip_zero_runs=True)
        stored = [(s.metric_type, s.labels["queue"], s.timestep)
                  for s in self.repo.query_samples(epoch.id)]
        self.assertEqual(sorted(stored), [
            ("drop_count", 0, 0),
            ("queue_depth", 0, 0),
            ("queue_depth", 1, 0), ("queue_depth", 1, 1), ("queue_depth", 1, 2)])

    def test_zeros_are_all_stored_by_default(self):
        epoch = self.repo.create_epoch("events")
        for t in range(3):
            self.repo.insert_samples(
                [MetricSample("ta_reconfig", "tor0", 0, t, 0.0, epoch.id, {})])
        self.assertEqual(self._series(epoch), [(0, 0), (1, 0), (2, 0)])

    def test_query_limit_returns_the_most_recent_samples_in_time_order(self):
        epoch = self.repo.create_epoch("limit")
        self.repo.insert_samples([
            MetricSample("queue_depth", f"tor{t % 2}", t, t, 0.0, epoch.id, {})
            for t in range(10)])
        self.assertEqual(
            [s.timestep for s in self.repo.query_samples(epoch.id, limit=4)],
            [6, 7, 8, 9])
        self.assertEqual(
            [s.timestep for s in self.repo.query_samples(
                epoch.id, device="tor1", limit=2)], [7, 9])
        self.assertEqual(
            [s.timestep for s in self.repo.query_samples(epoch.id, since=7)],
            [7, 8, 9])
        self.assertEqual(
            [s.timestep for s in self.repo.query_samples(epoch.id, since=3, limit=100)],
            list(range(3, 10)))

    def test_history_can_be_read_while_a_write_is_in_progress(self):
        epoch = self.repo.create_epoch("concurrent")
        self.repo.insert_samples(
            [MetricSample("queue_depth", "tor0", 1, 0, 0.0, epoch.id, {})])
        result = []
        with self.repo._transaction():       # a collector in the middle of a write
            reader = threading.Thread(
                target=lambda: result.extend(self.repo.query_samples(epoch.id)))
            reader.start()
            reader.join(5)
            self.assertFalse(reader.is_alive(), "the read waited for the writer")
        self.assertEqual(len(result), 1)

    def test_writes_and_reads_after_close_do_nothing(self):
        epoch = self.repo.create_epoch("closed")
        self.repo.close()
        sample = MetricSample("queue_depth", "tor0", 1, 0, 0.0, epoch.id, {})
        self.repo.insert_samples([sample])                       # must not raise
        self.repo.insert_samples([sample], skip_zero_runs=True)
        self.repo.flush_zero_runs()
        self.assertEqual(self.repo.query_samples(epoch.id), [])
        self.repo.close()                                        # idempotent

    def test_distinct_devices(self):
        epoch = self.repo.create_epoch("ep3")
        now = time.time()
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", 1, 0, now, epoch.id, {}),
            MetricSample("queue_depth", "tor1", 1, 0, now, epoch.id, {}),
            MetricSample("queue_depth", "tor0", 1, 1, now, epoch.id, {}),
        ])
        self.assertEqual(self.repo.distinct_devices(epoch.id), ["tor0", "tor1"])

    def test_topo_url_update(self):
        epoch = self.repo.create_epoch("ep4")
        self.assertIsNone(epoch.topo_image_url)
        self.repo.set_epoch_topo_url(epoch.id, "/media/topos/a.png")
        fetched = self.repo.get_epoch(epoch.id)
        self.assertEqual(fetched.topo_image_url, "/media/topos/a.png")

    def test_list_epochs_older_than(self):
        import time as _t
        e1 = self.repo.create_epoch("old")
        _t.sleep(0.01)
        cutoff = _t.time()
        _t.sleep(0.01)
        e2 = self.repo.create_epoch("new")

        old = self.repo.list_epochs_older_than(cutoff)
        self.assertEqual([e.id for e in old], [e1.id])

    def test_delete_epochs_cascades_samples(self):
        e1 = self.repo.create_epoch("ep1")
        e2 = self.repo.create_epoch("ep2")
        now = time.time()
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", 1, 0, now, e1.id, {}),
            MetricSample("queue_depth", "tor0", 2, 1, now, e1.id, {}),
            MetricSample("queue_depth", "tor0", 3, 0, now, e2.id, {}),
        ])
        n = self.repo.delete_epochs([e1.id])
        self.assertEqual(n, 1)
        self.assertIsNone(self.repo.get_epoch(e1.id))
        self.assertEqual(len(self.repo.query_samples(e1.id)), 0)
        # e2 untouched
        self.assertEqual(len(self.repo.query_samples(e2.id)), 1)

    def test_delete_epochs_empty_list_is_noop(self):
        e = self.repo.create_epoch("ep")
        self.assertEqual(self.repo.delete_epochs([]), 0)
        self.assertIsNotNone(self.repo.get_epoch(e.id))

    def test_upsert_metric_type(self):
        self.repo.upsert_metric_type(
            "latency_ns", display_name="Latency", unit="ns", chart_kind="line"
        )
        types = {m.metric_type: m for m in self.repo.list_metric_types()}
        self.assertIn("latency_ns", types)
        self.assertEqual(types["latency_ns"].unit, "ns")

        # Upsert overwrites.
        self.repo.upsert_metric_type(
            "latency_ns", display_name="Hop Latency", unit="us", chart_kind="bar"
        )
        types = {m.metric_type: m for m in self.repo.list_metric_types()}
        self.assertEqual(types["latency_ns"].display_name, "Hop Latency")
        self.assertEqual(types["latency_ns"].chart_kind, "bar")


if __name__ == "__main__":
    unittest.main()
