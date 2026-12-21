"""DeviceManager without BMv2: the Thrift clients are replaced by fakes."""

import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from openoptics.DeviceManager import DeviceManager


class _Client:
    """Fails the test if two threads are inside an RPC at the same time."""

    def __init__(self):
        self.busy = threading.Lock()
        self.overlaps = 0
        self.calls = 0
        self.fail = False

    def _rpc(self):
        if self.fail:
            raise ConnectionError("switch is gone")
        if not self.busy.acquire(blocking=False):
            self.overlaps += 1
            return
        time.sleep(0.001)
        self.calls += 1
        self.busy.release()

    def get_device_metric(self):
        self._rpc()
        return SimpleNamespace(drop_ctr=3, port_queue_metrics=[])

    def set_active_queue(self, qid):
        self._rpc()
        return self.status

    status = 0


def _manager(client):
    manager = DeviceManager.__new__(DeviceManager)   # __init__ needs BMv2
    manager._rpc_locks = {}
    manager._unreachable = set()
    manager.switch_clients = {"tor0": client}
    manager.ocs_standard_clients = {}
    manager._event_publisher = None
    return manager


class TestDeviceManager(unittest.TestCase):

    def setUp(self):
        self.client = _Client()
        self.manager = _manager(self.client)

    def test_one_thread_at_a_time_uses_a_client(self):
        def poll():
            for _ in range(30):
                self.manager.get_device_metric()

        def reconfigure():
            for qid in range(30):
                self.manager.set_active_queue("tor0", qid)

        threads = [threading.Thread(target=f) for f in (poll, reconfigure, poll)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.client.overlaps, 0)
        self.assertEqual(self.client.calls, 90)

    def test_a_busy_switch_does_not_hold_up_another(self):
        other = _Client()
        self.manager.switch_clients["tor1"] = other
        with self.manager._rpc_lock("tor0"):
            self.assertTrue(self.manager.set_active_queue("tor1", 2))

    def test_queue_change_the_switch_refuses_is_reported(self):
        self.client.status = 1      # a switch with time-based queues
        with self.assertLogs("openoptics.DeviceManager", "WARNING"):
            self.assertFalse(self.manager.set_active_queue("tor0", 2))

    def test_init_creates_the_lock(self):
        from unittest.mock import MagicMock, patch
        backend = MagicMock()
        backend.get_tor_switches.return_value = []
        backend.get_optical_switches.return_value = []
        with patch.dict(sys.modules, {"tswitch_CLI": MagicMock(), "runtime_CLI": MagicMock()}), \
                patch.object(sys, "path", list(sys.path)):
            manager = DeviceManager(backend, tor_ocs_ports=[0], nb_queue=4)
        self.assertTrue(manager._rpc_lock("tor0").acquire(blocking=False))
        self.assertEqual(manager._unreachable, set())

    def test_failed_queue_change_is_reported(self):
        self.assertTrue(self.manager.set_active_queue("tor0", 1))
        self.client.fail = True
        with self.assertLogs("openoptics.DeviceManager", "WARNING") as logs:
            self.assertFalse(self.manager.set_active_queue("tor0", 2))
        self.assertIn("tor0", logs.output[0])

    def test_unreachable_switch_is_reported_once_per_outage(self):
        self.client.fail = True
        with self.assertLogs("openoptics.DeviceManager", "WARNING") as logs:
            for _ in range(3):
                self.assertEqual(self.manager.get_device_metric()["tor0"]["drop_ctr"], 0)
        self.assertEqual(len(logs.output), 1)
        self.client.fail = False
        self.assertEqual(self.manager.get_device_metric()["tor0"]["drop_ctr"], 3)
        self.client.fail = True
        with self.assertLogs("openoptics.DeviceManager", "WARNING"):
            self.manager.get_device_metric()


if __name__ == "__main__":
    unittest.main()
