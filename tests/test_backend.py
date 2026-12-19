# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# This software is licensed for non-commercial scientific research purposes only.
# License text: Creative Commons NC BY SA 4.0
#
# Tests for openoptics/backends/base.py and openoptics/backends/__init__.py

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import networkx as nx

from openoptics.TimeFlowTable import ANY
from openoptics.backends.base import BackendBase, SwitchHandle

try:
    import mininet  # noqa: F401
    HAS_MININET = True
except ImportError:
    HAS_MININET = False


# ---------------------------------------------------------------------------
# Minimal concrete backend used across tests
# ---------------------------------------------------------------------------

class _ConcreteBackend(BackendBase):
    """Minimal implementation to verify the interface."""

    def setup(self, *, nb_node, nb_host_per_tor, nb_link, nb_time_slices,
              time_slice_duration_us, guardband_us,
              calendar_queue_mode, **backend_kwargs):
        pass

    def get_switch(self, name):
        return SwitchHandle(name, 9090)

    def switch_exists(self, name):
        return True

    def get_tor_switches(self):
        return []

    def get_ip_to_tor(self):
        return {}

    def load_table(self, switch_name, table_commands, **kwargs):
        return True

    def clear_table(self, switch_name, table_name, **kwargs):
        pass

    def stop(self):
        pass

    def cleanup(self):
        pass


# ---------------------------------------------------------------------------
# SwitchHandle
# ---------------------------------------------------------------------------

class TestSwitchHandle(unittest.TestCase):

    def test_attributes_stored(self):
        sw = SwitchHandle("tor0", 9091)
        self.assertEqual(sw.name, "tor0")
        self.assertEqual(sw.thrift_port, 9091)

    def test_multiple_instances_independent(self):
        a = SwitchHandle("ocs", 9090)
        b = SwitchHandle("tor0", 9091)
        self.assertNotEqual(a.name, b.name)
        self.assertNotEqual(a.thrift_port, b.thrift_port)


# ---------------------------------------------------------------------------
# BackendBase — abstract contract
# ---------------------------------------------------------------------------

class TestBackendBaseAbstract(unittest.TestCase):

    def test_cannot_instantiate_directly(self):
        with self.assertRaises(TypeError):
            BackendBase()

    def test_concrete_subclass_can_be_instantiated(self):
        backend = _ConcreteBackend()
        self.assertIsInstance(backend, BackendBase)

    def test_default_get_cli_commands_returns_empty_dict(self):
        backend = _ConcreteBackend()
        self.assertEqual(backend.get_cli_commands(), {})

    def test_default_handler_returns_false(self):
        backend = _ConcreteBackend()
        self.assertFalse(backend.default_handler("h0 ping h1"))

    def test_partial_subclass_cannot_be_instantiated(self):
        """A subclass that skips an abstract method must not instantiate."""
        class IncompleteBackend(BackendBase):
            def setup(self, *, nb_node, nb_host_per_tor, nb_link, nb_time_slices,
                      time_slice_duration_us, guardband_us,
                      calendar_queue_mode, **backend_kwargs): pass
            def get_switch(self, name): pass
            def switch_exists(self, name): pass
            def get_tor_switches(self): pass
            def get_ip_to_tor(self): pass
            def load_table(self, *a, **kw): pass
            def clear_table(self, *a, **kw): pass
            # Missing stop() and cleanup()

        with self.assertRaises(TypeError):
            IncompleteBackend()


# ---------------------------------------------------------------------------
# create_backend factory
# ---------------------------------------------------------------------------

class TestCreateBackend(unittest.TestCase):

    def test_unknown_backend_raises_value_error(self):
        from openoptics.backends import create_backend
        with self.assertRaises(ValueError, msg="Should raise for unknown backend name"):
            create_backend("NonExistentBackend")

    def test_empty_string_raises_value_error(self):
        from openoptics.backends import create_backend
        with self.assertRaises(ValueError):
            create_backend("")


# ---------------------------------------------------------------------------
# accepted_kwargs — BackendBase interface only (no networkx dependency)
# ---------------------------------------------------------------------------

class TestAcceptedKwargs(unittest.TestCase):

    def test_default_accepted_kwargs_is_empty(self):
        backend = _ConcreteBackend()
        self.assertEqual(type(backend).accepted_kwargs(), set())

    def test_subclass_can_declare_kwargs(self):
        class BackendWithDelay(_ConcreteBackend):
            @classmethod
            def accepted_kwargs(cls):
                return {"link_delay_ms"}

        self.assertIn("link_delay_ms", BackendWithDelay.accepted_kwargs())


# ---------------------------------------------------------------------------
# MininetBackend — link bandwidth forwarded to addLink()
# ---------------------------------------------------------------------------

@unittest.skipUnless(HAS_MININET, "mininet not installed")
class TestMininetBackendLinkBandwidth(unittest.TestCase):
    """Verify ocs_tor_link_bw_gbps and tor_host_link_bw_gbps reach Mininet addLink()
    (which takes bw in Mbps)."""

    def _run_setup(self, ocs_tor_link_bw_gbps=1.0, tor_host_link_bw_gbps=1.0):
        from unittest.mock import MagicMock, patch, call
        from openoptics.backends.mininet.backend import MininetBackend

        mock_topo = MagicMock()
        mock_topo.addSwitch.return_value = "switch"
        mock_topo.addHost.return_value = "host"

        mock_net = MagicMock()
        mock_net.__iter__ = MagicMock(return_value=iter([]))

        with patch("openoptics.backends.mininet.backend.Topo", return_value=mock_topo), \
             patch("openoptics.backends.mininet.backend.Mininet", return_value=mock_net), \
             patch("os.system"):
            backend = MininetBackend()
            backend.setup(
                nb_node=2,
                nb_host_per_tor=1,
                nb_link=1,
                nb_time_slices=1,
                time_slice_duration_us=128_000,
                guardband_us=25_000,
                calendar_queue_mode=0,
                ocs_tor_link_bw_gbps=ocs_tor_link_bw_gbps,
                tor_host_link_bw_gbps=tor_host_link_bw_gbps,
            )

        return mock_topo.addLink.call_args_list

    def test_ocs_tor_link_bw_passed_to_addlink(self):
        # 5 Gbps → Mininet addLink(bw=5000) Mbps
        calls = self._run_setup(ocs_tor_link_bw_gbps=5.0)
        ocs_tor_calls = [c for c in calls if c.kwargs.get("bw") == 5000]
        self.assertTrue(len(ocs_tor_calls) > 0, "Expected addLink call with bw=5000 for OCS-ToR link")

    def test_tor_host_link_bw_passed_to_addlink(self):
        # 2 Gbps → Mininet addLink(bw=2000) Mbps
        calls = self._run_setup(tor_host_link_bw_gbps=2.0)
        host_tor_calls = [c for c in calls if c.kwargs.get("bw") == 2000]
        self.assertTrue(len(host_tor_calls) > 0, "Expected addLink call with bw=2000 for host-ToR link")

    def test_default_bw_is_1000_for_both(self):
        # default 1 Gbps → 1000 Mbps at addLink
        calls = self._run_setup()
        bw_values = [c.kwargs.get("bw") for c in calls if "bw" in c.kwargs]
        self.assertTrue(all(v == 1000 for v in bw_values), f"Expected all bw=1000, got {bw_values}")


# ---------------------------------------------------------------------------
# warn_if_overhead_exhausts_slice
# ---------------------------------------------------------------------------

class TestWarnIfOverheadExhaustsSlice(unittest.TestCase):

    def test_warns_when_guardband_alone_exceeds_slice(self):
        import warnings
        from openoptics.backends.base import warn_if_overhead_exhausts_slice

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            warn_if_overhead_exhausts_slice(
                guardband_us=1000,
                slice_duration_us=500,
                backend_name="tofino",
            )
        self.assertEqual(len(caught), 1)
        self.assertTrue(issubclass(caught[0].category, RuntimeWarning))
        self.assertIn("[tofino]", str(caught[0].message))
        self.assertNotIn("link_delay_us", str(caught[0].message))

    def test_warns_when_guardband_plus_link_delay_exceeds_slice(self):
        import warnings
        from openoptics.backends.base import warn_if_overhead_exhausts_slice

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            warn_if_overhead_exhausts_slice(
                guardband_us=400,
                slice_duration_us=500,
                link_delay_us=200,
                backend_name="ns3",
            )
        self.assertEqual(len(caught), 1)
        self.assertIn("[ns3]", str(caught[0].message))
        self.assertIn("link_delay_us (200)", str(caught[0].message))

    def test_silent_when_overhead_fits(self):
        import warnings
        from openoptics.backends.base import warn_if_overhead_exhausts_slice

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            warn_if_overhead_exhausts_slice(
                guardband_us=100,
                slice_duration_us=1000,
                link_delay_us=50,
                backend_name="mininet",
            )
        self.assertEqual(caught, [])

    def test_warns_at_exact_equality(self):
        import warnings
        from openoptics.backends.base import warn_if_overhead_exhausts_slice

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            warn_if_overhead_exhausts_slice(
                guardband_us=500,
                slice_duration_us=500,
                backend_name="tofino",
            )
        self.assertEqual(len(caught), 1)



class TestEncodeAny(unittest.TestCase):

    def encode(self, max_slice=254, max_node=254, **kw):
        from openoptics.backends.base import TableEntry, encode_any
        entry = TableEntry(table="t", action="a", **kw)
        before = repr(entry)
        result = encode_any([entry], max_slice=max_slice, max_node=max_node)[0]
        self.assertEqual(repr(entry), before)       # the input is left alone
        return result

    def test_any_becomes_255(self):
        entry = self.encode(match_keys={"tor_id": ANY, "dst": 254},
                            action_params={"hops": [(ANY, ANY, ANY), (3, 4, 1)]})
        self.assertEqual(entry.match_keys, {"tor_id": 255, "dst": 254})
        self.assertEqual(entry.action_params["hops"], [(255, 255, 255), (3, 4, 1)])

    def test_numbers_over_the_limit_are_refused(self):
        for kw in ({"match_keys": {"arrival_ts": 255}},
                   {"action_params": {"send_ts": 256}},
                   {"action_params": {"hops": [(1, 300, 0)]}},
                   {"match_keys": {"dst": 239}, "max_slice": 65535, "max_node": 238},
                   # Fits in 16 bits, but would be read as "any".
                   {"action_params": {"send_ts": 255}, "max_slice": 65535}):
            with self.subTest(**kw), self.assertRaisesRegex(ValueError, "not supported"):
                self.encode(**kw)

    def test_other_fields_are_left_alone(self):
        entry = self.encode(match_keys={"ip": "10.0.0.1"}, action_params={"host_port": 511})
        self.assertEqual(entry.match_keys, {"ip": "10.0.0.1"})
        self.assertEqual(entry.action_params, {"host_port": 511})


def _vlb_entry(slice_id=0):
    from openoptics.backends.base import TableEntry
    return TableEntry(table="add_source_routing_entries", action="write_ssrr_header_1",
                      match_keys={"dst": 2, "arrival_ts": slice_id},
                      action_params={"hops": [(ANY, ANY, ANY), (ANY, ANY, 2)]})


@unittest.skipUnless(HAS_MININET, "Mininet not installed")
class TestMininetLoadTable(unittest.TestCase):

    def setUp(self):
        from unittest.mock import MagicMock
        from openoptics.backends.mininet.backend import MininetBackend
        self.switch = MagicMock(thrift_port=9091)
        self.switch.cmd.return_value = ""
        self.backend = MininetBackend()
        self.backend._net = MagicMock(nameToNode={"tor0": self.switch})

    def test_any_is_written_as_255(self):
        self.backend.load_table("tor0", [_vlb_entry()])
        self.assertIn("2 0 => 255 255 255 255 255 2\"", self.switch.cmd.call_args[0][0])

    def test_slice_255_is_refused(self):
        with self.assertRaisesRegex(ValueError, "arrival_ts=255"):
            self.backend.load_table("tor0", [_vlb_entry(255)])
        self.switch.cmd.assert_not_called()


@unittest.skipUnless(HAS_MININET, "Mininet not installed")
class TestMininetRandomUplinkTables(unittest.TestCase):
    """The tables behind a hop with ANY as port and slice (random uplink)."""

    def setUp(self):
        from unittest.mock import MagicMock
        from openoptics.backends.mininet.backend import MininetBackend
        self.backend = MininetBackend()
        self.backend._tor_switches = [SwitchHandle(f"tor{i}", 9091 + i) for i in range(4)]
        self.backend._nb_link = 3
        self.backend.load_table = MagicMock()
        self.backend.clear_table = MagicMock()

    def test_random_value_maps_to_every_uplink(self):
        self.backend._load_random_to_uplink()
        self.assertEqual(self.backend.load_table.call_count, 4)
        entries = self.backend.load_table.call_args[0][1]
        self.assertEqual([e.match_keys["random_value"] for e in entries], list(range(256)))
        self.assertEqual([e.action_params["uplink"] for e in entries],
                         [value % 3 for value in range(256)])

    def test_uplink_waits_for_its_next_circuit(self):
        # tor0 uplink 0 has a circuit in slices 0 and 2; uplink 1 in slice 3 only.
        slice_to_topo = {ts: nx.DiGraph() for ts in range(4)}
        slice_to_topo[0].add_edge(0, 1, port1=0, port2=0)
        slice_to_topo[2].add_edge(0, 2, port1=0, port2=0)
        slice_to_topo[3].add_edge(0, 3, port1=1, port2=0)
        self.backend.gen_schedule(slice_to_topo)

        self.backend.clear_table.assert_any_call("tor0", "cal_port_slice_to_port")
        loaded = dict(call[0] for call in self.backend.load_table.call_args_list)
        send_ts = {
            (e.match_keys["uplink"], e.match_keys["arrival_ts"]):
                (e.action_params["egress_port"], e.action_params["send_ts"])
            for e in loaded["tor0"]
        }
        self.assertEqual(send_ts, {
            (0, 0): (0, 0), (0, 1): (0, 2), (0, 2): (0, 2), (0, 3): (0, 0),
            (1, 0): (1, 3), (1, 1): (1, 3), (1, 2): (1, 3), (1, 3): (1, 3),
        })
        self.assertEqual(loaded["tor1"], [])    # no uplink of tor1 sends in any slice


_TOR_SWITCH = "/behavioral-model/targets/tor_switch/tor_switch"


@unittest.skipUnless(
    HAS_MININET and os.path.exists(_TOR_SWITCH) and os.geteuid() == 0,
    "needs Mininet, the BMv2 tor_switch and root",
)
class TestMininetVlb(unittest.TestCase):
    """VLB on a running Mininet network: no packet is sent into a dark port."""

    def test_no_loss_across_guardband_slices(self):
        import re
        from openoptics import OpticalRouting, OpticalTopo, Toolbox

        nb_node, nb_ping = 4, 12
        net = Toolbox.BaseNetwork(
            name="test_vlb", backend="Mininet", nb_node=nb_node,
            time_slice_duration_ms=64, use_webserver=False,
        )
        try:
            # Half of the slices have no circuit at all.
            self.assertTrue(net.deploy_topo(
                OpticalTopo.round_robin(nb_node=nb_node, guardband=True)))
            paths = OpticalRouting.routing_vlb(net.get_topo())
            self.assertTrue(net.deploy_routing(paths, routing_mode="Source"))

            hosts = [net._backend._net.get(f"h{i}") for i in range(nb_node)]
            # The interval is not a multiple of the slice, so packets arrive in
            # every slice.
            pings = [
                src.popen(f"ping -i 0.21 -c {nb_ping} -W 4 {hosts[(i + 1) % nb_node].IP()}")
                for i, src in enumerate(hosts)
            ]
            received = sum(
                int(re.search(r"(\d+) received", ping.communicate()[0].decode()).group(1))
                for ping in pings
            )
        finally:
            net.stop_network()
        # A first hop into a dark port, as before, loses about half of the packets.
        self.assertGreaterEqual(received / (nb_ping * len(pings)), 0.9)


class TestTofinoLoadTable(unittest.TestCase):

    def load(self, entry):
        from openoptics.backends.tofino.backend import TofinoBackend
        backend = TofinoBackend()
        backend._nb_node = 4        # waits for the other ToRs, so nothing is deployed
        backend.load_table("tor0", [entry])
        return backend._pending_tor_entries[0]

    def test_any_is_written_as_255(self):
        hops = self.load(_vlb_entry())[0].action_params["hops"]
        self.assertEqual(hops, [(255, 255, 255), (255, 255, 2)])

    def test_slices_above_255_are_accepted(self):
        self.assertEqual(self.load(_vlb_entry(256))[0].match_keys["arrival_ts"], 256)


class TestTofinoRunDir(unittest.TestCase):
    """Files generated for a deployment go to the run directory, not the sources."""

    def setup_backend(self, tmp, **kwargs):
        from openoptics.backends.tofino.backend import TofinoBackend
        repo = os.path.join(tmp, "repo")
        os.makedirs(repo)
        backend = TofinoBackend()
        # No switches involved: an empty config means nothing is deployed.
        backend._load_config = lambda config_file: {}
        backend.setup(
            nb_node=2, nb_host_per_tor=1, nb_link=1, nb_time_slices=2,
            time_slice_duration_us=500, guardband_us=0, calendar_queue_mode=0,
            tofino_repo=repo, **kwargs,
        )
        graph = nx.DiGraph()
        graph.add_edge(0, 1, port1=0, port2=0)
        empty = nx.DiGraph()
        empty.add_nodes_from([0, 1])
        backend.gen_schedule({0: graph, 1: empty})
        return backend, repo

    def test_schedule_is_written_to_run_dir_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = os.path.join(tmp, "run")
            _, repo = self.setup_backend(tmp, run_dir=run_dir)
            for subdir in ("emulated-ocs", "openoptics-tor"):
                with open(os.path.join(run_dir, subdir, "schedule.txt")) as f:
                    self.assertEqual(f.read(), "1\t0\n-1\t-1\n")
            self.assertEqual(os.listdir(repo), [])

    def test_default_run_dir_is_under_the_state_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"OPENOPTICS_STATE_DIR": os.path.join(tmp, "state")}):
                backend, repo = self.setup_backend(tmp)
            self.assertEqual(str(backend._run_dir), os.path.join(tmp, "state", "tofino"))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "state", "tofino", "openoptics-tor", "schedule.txt")))
            self.assertEqual(os.listdir(repo), [])


if __name__ == "__main__":
    unittest.main()
