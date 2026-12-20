# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
"""DashboardService lifecycle, without starting the web server."""
import logging
import sqlite3
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from openoptics.dashboard.collectors.base import Collector
from openoptics.dashboard.collectors.ns3_metrics import Ns3MetricSink
from openoptics.dashboard.config import DashboardConfig
from openoptics.dashboard.events import MetricSample
from openoptics.dashboard.service import DashboardService

try:
    import matplotlib  # noqa: F401
    import networkx as nx
    HAVE_MATPLOTLIB = True
except Exception:
    HAVE_MATPLOTLIB = False


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


class TestDashboardService(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = DashboardConfig(state_dir=Path(self._tmp.name))
        self.service = DashboardService(self.config)
        self.addCleanup(self.service.repo.close)
        self.epoch = self.service.begin_epoch("test")

    def rows(self):
        conn = sqlite3.connect(self.config.db_path)
        self.addCleanup(conn.close)
        return conn.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0]

    def test_stop_stores_what_a_buffering_source_still_holds(self):
        sink = Ns3MetricSink(flush_rows=10_000, flush_interval_s=60)
        self.service.register_event_source(sink)
        sink.on_ocs_snapshot(100, 1, 0)
        self.assertEqual(self.rows(), 0)
        self.service.stop()
        self.assertEqual(self.rows(), 2)

    def test_stop_returns_when_the_database_cannot_be_closed(self):
        # BaseNetwork stops the backend after the dashboard: stop() must return.
        def broken_close():
            raise sqlite3.OperationalError("disk I/O error")
        real_close, self.service.repo.close = self.service.repo.close, broken_close
        self.addCleanup(real_close)
        with self.assertLogs("openoptics.dashboard.service", "ERROR") as logs:
            self.service.stop()
        self.assertIn("closing the dashboard database", logs.output[0])

    def test_stop_with_a_collector_stuck_in_a_poll(self):
        """The repository is closed while the collector thread still runs;
        when its poll returns nothing is written and nothing raises."""
        entered, release = threading.Event(), threading.Event()
        epoch_id = self.epoch.id

        class Stuck(Collector):
            settle_s = 0

            def stop(self, timeout=0.05):
                return super().stop(timeout=timeout)

            def _sample(self, timestep):
                entered.set()
                release.wait(5)
                return [MetricSample("queue_depth", "tor0", 1, timestep, 0.0, epoch_id)]

        collector = Stuck(interval_s=0.01)
        self.service.register_collector(collector)
        collector.start()
        thread = collector._thread
        self.assertTrue(entered.wait(5))
        with self.assertLogs("openoptics.dashboard.service", "WARNING") as logs:
            self.service.stop()
        self.assertIn("still busy", logs.output[0])
        # assertNoLogs needs Python 3.10: log one marker and expect nothing else.
        base_logger = "openoptics.dashboard.collectors.base"
        with self.assertLogs(base_logger, "ERROR") as errors:
            logging.getLogger(base_logger).error("marker")
            release.set()
            thread.join(5)
        self.assertEqual(len(errors.output), 1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.rows(), 0)

    @unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib/networkx not installed")
    def test_topology_image_is_capped_and_wrapped(self):
        nb_node, nb_slices = 8, 40
        graph = nx.cycle_graph(nb_node, create_using=nx.DiGraph)
        self.config.topo_max_slices = 6
        self.config.topo_max_cols = 3
        self.config.topo_dpi = 50
        self.service.update_topology({ts: graph for ts in range(nb_slices)})
        width, height = png_size(
            self.config.topos_dir / f"epoch_{self.epoch.id}.png")
        # 3 columns x 2 rows of 3.4 inch cells, plus the title line.
        self.assertLess(width, 3 * 3.4 * 50 * 1.2)
        self.assertGreater(height, 2 * 3.4 * 50 * 0.8)
        self.assertLess(height, 2 * 3.4 * 50 * 1.3)
        self.assertIn("/media/topos/", self.service.epoch.topo_image_url)


if __name__ == "__main__":
    unittest.main()
