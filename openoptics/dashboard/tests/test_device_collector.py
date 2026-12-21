# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from openoptics.dashboard.broker import EventBroker
from openoptics.dashboard.collectors.device_metrics import DeviceMetricCollector
from openoptics.dashboard.events import MetricBatch, MetricSample
from openoptics.dashboard.storage.repository import Repository


class FakeDeviceManager:
    def __init__(self, switch_names=("tor0", "tor1"), ocs_payload=None):
        self.switches = [SimpleNamespace(name=n) for n in switch_names]
        self.metric_payload = {
            n: {"pq_depth": {(0, 0): 3, (0, 1): 1}, "drop_ctr": 0} for n in switch_names
        }
        self.ocs_payload = ocs_payload  # None = no OCS attribute

    def get_device_metric(self):
        return self.metric_payload

    def get_ocs_metric(self):
        return self.ocs_payload or {}


class TestDeviceMetricCollector(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Repository(Path(self._tmp.name) / "db.sqlite3")
        self.broker = EventBroker()
        self.epoch = self.repo.create_epoch("test")
        self.dm = FakeDeviceManager()

    def tearDown(self):
        self.repo.close()
        self._tmp.cleanup()

    def test_sample_emits_per_queue_and_aggregate(self):
        c = DeviceMetricCollector(self.dm, nb_port=1, nb_queue=2, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))

        per_queue = [e for e in events if e.device != "network"]
        aggregates = [e for e in events if e.device == "network"]
        self.assertEqual(
            sorted((e.device, e.labels["port"], e.labels["queue"], e.value)
                   for e in per_queue),
            [("tor0", 0, 0, 3), ("tor0", 0, 1, 1),
             ("tor1", 0, 0, 3), ("tor1", 0, 1, 1)])
        self.assertEqual(len(aggregates), 4)  # 2 switches * (queue_depth+drop_count)

        aggregate_by_type = {}
        for e in aggregates:
            aggregate_by_type.setdefault(e.metric_type, []).append(e)
        self.assertIn("queue_depth", aggregate_by_type)
        self.assertIn("drop_count", aggregate_by_type)

        tor0_total = next(
            e for e in aggregate_by_type["queue_depth"]
            if e.labels["switch"] == "tor0"
        )
        self.assertEqual(tor0_total.value, 4)  # 3 + 1

    def test_sample_emits_zeros_when_no_data(self):
        dm = FakeDeviceManager(switch_names=("tor0",))
        dm.metric_payload = {"tor0": {"pq_depth": {}, "drop_ctr": 0}}
        c = DeviceMetricCollector(dm, nb_port=1, nb_queue=2, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))
        per_queue = [e for e in events if e.device != "network"]
        self.assertEqual(len(per_queue), 2)
        self.assertTrue(all(e.value == 0 for e in per_queue))

    def test_sample_emits_queue_latency_when_pq_latency_present(self):
        # DeviceManager stores µs (the native BMv2 unit); the collector
        # converts to ms so the dashboard y-axis is ms.
        dm = FakeDeviceManager(switch_names=("tor0",))
        dm.metric_payload = {
            "tor0": {
                "pq_depth": {(0, 0): 5, (0, 1): 2},
                "pq_latency": {(0, 0): (120_000, 480_000), (0, 1): (30_000, 60_000)},
                "drop_ctr": 0,
            },
        }
        c = DeviceMetricCollector(dm, nb_port=1, nb_queue=2, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))

        lat_mean = [e for e in events if e.metric_type == "queue_latency_mean"]
        lat_max  = [e for e in events if e.metric_type == "queue_latency_max"]
        self.assertEqual(len(lat_mean), 2)
        self.assertEqual(len(lat_max), 2)
        by_queue_mean = {e.labels["queue"]: e.value for e in lat_mean}
        by_queue_max  = {e.labels["queue"]: e.value for e in lat_max}
        self.assertEqual(by_queue_mean[0], 120.0)
        self.assertEqual(by_queue_max[0],  480.0)
        self.assertEqual(by_queue_mean[1],  30.0)
        self.assertEqual(by_queue_max[1],   60.0)
        self.assertTrue(all(e.device == "tor0" for e in lat_mean + lat_max))

    def test_sample_skips_latency_when_pq_latency_missing(self):
        # pq_latency absent: no queue_latency_* events should be emitted.
        c = DeviceMetricCollector(self.dm, nb_port=1, nb_queue=2, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))
        lat = [e for e in events if e.metric_type.startswith("queue_latency")]
        self.assertEqual(lat, [])

    def test_sample_emits_ocs_hit_miss_when_ocs_metric_available(self):
        dm = FakeDeviceManager(
            switch_names=("tor0",),
            ocs_payload={"ocs": {0: (5, 0), 1: (3, 2)}},
        )
        c = DeviceMetricCollector(dm, nb_port=1, nb_queue=1, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))

        ocs_hits = [e for e in events if e.metric_type == "ocs_schedule_hit"]
        ocs_misses = [e for e in events if e.metric_type == "ocs_schedule_miss"]
        self.assertEqual(len(ocs_hits), 2)
        self.assertEqual(len(ocs_misses), 2)
        by_port = {e.labels["port"]: e for e in ocs_hits}
        self.assertEqual(by_port[0].value, 5)
        self.assertEqual(by_port[1].value, 3)
        self.assertTrue(all(e.device == "ocs" for e in ocs_hits))

        miss_by_port = {e.labels["port"]: e for e in ocs_misses}
        self.assertEqual(miss_by_port[0].value, 0)
        self.assertEqual(miss_by_port[1].value, 2)

    def test_ocs_zero_baseline_emitted_for_idle_ports(self):
        """Idle ports must still produce (0, 0) samples so the chart renders
        from epoch start — otherwise an idle network shows no OCS chart."""
        dm = FakeDeviceManager(
            switch_names=("tor0",),
            ocs_payload={"ocs": {0: (0, 0), 1: (0, 0)}},
        )
        c = DeviceMetricCollector(dm, nb_port=1, nb_queue=1, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))
        hits = [e for e in events if e.metric_type == "ocs_schedule_hit"]
        misses = [e for e in events if e.metric_type == "ocs_schedule_miss"]
        self.assertEqual(len(hits), 2)
        self.assertEqual(len(misses), 2)
        self.assertTrue(all(e.value == 0 for e in hits + misses))

    def test_sample_skips_ocs_emit_when_manager_lacks_method(self):
        # DeviceManager without get_ocs_metric must not crash the collector.
        class NoOcsDM:
            def __init__(self):
                self.switches = [SimpleNamespace(name="tor0")]
            def get_device_metric(self):
                return {"tor0": {"pq_depth": {(0, 0): 1}, "drop_ctr": 0}}
        c = DeviceMetricCollector(NoOcsDM(), nb_port=1, nb_queue=1, interval_s=0.05)
        c.bind(self.repo, self.broker, self.epoch.id)
        events = list(c._sample(timestep=0))
        ocs_events = [e for e in events if e.metric_type.startswith("ocs_schedule_")]
        self.assertEqual(ocs_events, [])

    def _run_collector(self, until, **kw):
        """Run the real polling thread until ``until()`` is true."""
        c = DeviceMetricCollector(self.dm, nb_port=1, nb_queue=2, interval_s=0.01)
        c.bind(self.repo, self.broker, self.epoch.id)
        c.settle_s = 0
        c.start()
        thread = c._thread
        try:
            deadline = time.monotonic() + 5
            while not until() and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(until(), "collector did not get there within 5 s")
        finally:
            c.stop()
        self.assertFalse(thread.is_alive())
        return c

    def test_polling_thread_saves_every_tick(self):
        self.dm.metric_payload["tor1"]["drop_ctr"] = 7
        stored = lambda: self.repo.query_samples(self.epoch.id)
        ticks = lambda: sorted({s.timestep for s in stored()})
        self._run_collector(lambda: len(ticks()) >= 3)
        changing = [
            ("drop_count", "network", "tor1", -1, 7),
            ("queue_depth", "network", "tor0", -1, 4),
            ("queue_depth", "network", "tor1", -1, 4),
            ("queue_depth", "tor0", "", 0, 3),
            ("queue_depth", "tor0", "", 1, 1),
            ("queue_depth", "tor1", "", 0, 3),
            ("queue_depth", "tor1", "", 1, 1),
        ]
        idle = ("drop_count", "network", "tor0", -1, 0)
        for nth, tick in enumerate(ticks()[:3]):
            rows = sorted(
                (s.metric_type, s.device, s.labels.get("switch", ""),
                 s.labels.get("queue", -1), s.value)
                for s in stored() if s.timestep == tick)
            # The idle counter is stored once, not on every tick.
            self.assertEqual(rows, sorted(changing + [idle] * (nth == 0)))

    def test_timestep_is_microseconds_since_the_epoch_began(self):
        before = (time.time() - self.epoch.created_at) * 1e6
        self._run_collector(lambda: self.repo.query_samples(self.epoch.id))
        after = (time.time() - self.epoch.created_at) * 1e6
        for s in self.repo.query_samples(self.epoch.id):
            self.assertGreaterEqual(s.timestep, int(before))
            self.assertLessEqual(s.timestep, after)

    def test_polling_thread_survives_a_failed_poll_and_a_failed_save(self):
        calls = {"poll": 0, "save": 0}
        real_poll, real_save = self.dm.get_device_metric, self.repo.insert_samples

        def poll():
            calls["poll"] += 1
            if calls["poll"] == 1:
                raise OSError("switch went away")
            return real_poll()

        def save(samples, **kw):
            calls["save"] += 1
            if calls["save"] == 1:
                raise sqlite3.OperationalError("disk full")
            real_save(samples, **kw)

        self.dm.get_device_metric, self.repo.insert_samples = poll, save
        stored = lambda: self.repo.query_samples(self.epoch.id)
        with self.assertLogs("openoptics.dashboard.collectors.base", "ERROR") as logs:
            self._run_collector(lambda: len(stored()) > 0)
        self.assertGreaterEqual(calls["poll"], 3)   # failed, save failed, saved
        self.assertGreaterEqual(calls["save"], 2)
        self.assertEqual(len(logs.records), 2)

    def test_a_tick_reaches_live_subscribers_as_one_message(self):
        """A tick of a large network is more samples than a subscriber queue
        holds; as one message none of them is dropped."""
        names = [f"tor{i}" for i in range(16)]
        self.dm = FakeDeviceManager(switch_names=names)
        for n in names:
            self.dm.metric_payload[n]["pq_depth"] = {
                (0, q): q for q in range(48)}
        published = []
        self.broker = SimpleNamespace(publish_threadsafe=published.append)
        self._run_collector(lambda: len(published) >= 2)
        for batch in published:
            self.assertIsInstance(batch, MetricBatch)
            self.assertEqual(batch.epoch_id, self.epoch.id)
            self.assertEqual(len(batch.samples), 16 * (48 + 2))
        self.assertLess(len(published), EventBroker()._queue_size)

    def test_a_poll_that_outlives_stop_is_dropped(self):
        """A collector stuck in a poll when the dashboard stops must not write
        to the repository afterwards."""
        entered, release = threading.Event(), threading.Event()
        real_poll = self.dm.get_device_metric

        def poll():
            entered.set()
            release.wait(5)
            return real_poll()

        self.dm.get_device_metric = poll
        published = []
        self.broker = SimpleNamespace(publish_threadsafe=published.append)
        c = DeviceMetricCollector(self.dm, nb_port=1, nb_queue=2, interval_s=0.01)
        c.bind(self.repo, self.broker, self.epoch.id)
        c.settle_s = 0
        c.start()
        thread = c._thread
        self.assertTrue(entered.wait(5))
        self.assertFalse(c.stop(timeout=0.05))      # still inside the poll
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.repo.query_samples(self.epoch.id), [])
        self.assertEqual(published, [])


if __name__ == "__main__":
    unittest.main()
