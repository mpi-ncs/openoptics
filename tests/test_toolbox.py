# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# This software is licensed for non-commercial scientific research purposes only.
# License text: Creative Commons NC BY SA 4.0
#
# Tests for openoptics/Toolbox.py (BaseNetwork).
# Backend is replaced with FakeBackend so no Mininet/Docker is required.

import contextlib
import io
import os
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import networkx as nx

from helpers import FakeBackend
from openoptics.Toolbox import BaseNetwork
from openoptics.dashboard import NullDashboard
from openoptics import OpticalRouting, OpticalTopo


class DashboardlessBackend(FakeBackend):
    supports_device_manager = False

    def __init__(self, nb_node=4):
        super().__init__(nb_node=nb_node)
        self.setup_dashboard_called = False

    def setup_dashboard(self, service):
        self.setup_dashboard_called = True


def _make_net(nb_node=4, nb_link=1, arch_mode="TO"):
    """Return a BaseNetwork backed by FakeBackend — no Mininet required."""
    backend = FakeBackend(nb_node=nb_node)
    with patch("openoptics.Toolbox.create_backend", return_value=backend):
        net = BaseNetwork(
            name="test_net",
            nb_node=nb_node,
            nb_link=nb_link,
            arch_mode=arch_mode,
            use_webserver=False,
        )
    return net, backend


# ---------------------------------------------------------------------------
# ns-3 traffic builder facade
# ---------------------------------------------------------------------------

class TestTrafficBuilderFacade(unittest.TestCase):

    def test_udp_traffic_delegates_to_backend(self):
        net, backend = _make_net()
        backend.udp_traffic = lambda **defaults: ("udp", defaults)

        self.assertEqual(
            net.udp_traffic(rate="10Mbps"),
            ("udp", {"rate": "10Mbps"}),
        )

    def test_tcp_traffic_delegates_to_backend(self):
        net, backend = _make_net()
        backend.tcp_traffic = lambda **defaults: ("tcp", defaults)

        self.assertEqual(
            net.tcp_traffic(duration_s=0.5),
            ("tcp", {"duration_s": 0.5}),
        )

    def test_traffic_builders_raise_for_unsupported_backend(self):
        net, _ = _make_net()

        with self.assertRaises(NotImplementedError):
            net.udp_traffic()
        with self.assertRaises(NotImplementedError):
            net.tcp_traffic()


class TestStartMonitorDashboardSelection(unittest.TestCase):

    def test_webserver_default_skips_dashboard_without_metric_source(self):
        backend = DashboardlessBackend(nb_node=2)
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = BaseNetwork(name="tofino_like", nb_node=2, use_webserver=True)

        net.start_monitor()

        self.assertIsNone(net.device_manager)
        self.assertIsInstance(net.dashboard, NullDashboard)
        self.assertFalse(backend.setup_dashboard_called)


# ---------------------------------------------------------------------------
# cal_node_port_to_ocs_port
# ---------------------------------------------------------------------------

class TestCalNodePortToOcsPort(unittest.TestCase):

    def setUp(self):
        self.net, _ = _make_net(nb_node=4)

    def test_first_node_first_port(self):
        self.assertEqual(self.net.cal_node_port_to_ocs_port(0, 0), 0)

    def test_formula_port_id_times_nb_node_plus_node_id(self):
        # ocs_port = port_id * nb_node + node_id
        nb_node = 4
        for node_id in range(nb_node):
            for port_id in range(2):
                expected = port_id * nb_node + node_id
                self.assertEqual(
                    self.net.cal_node_port_to_ocs_port(node_id, port_id), expected,
                    msg=f"node_id={node_id}, port_id={port_id}"
                )


# ---------------------------------------------------------------------------
# BaseNetwork.connect()
# ---------------------------------------------------------------------------

class TestConnect(unittest.TestCase):

    def setUp(self):
        self.net, _ = _make_net(nb_node=4, nb_link=2)

    def test_connect_two_nodes_succeeds(self):
        self.assertTrue(self.net.connect(0, 0, 1))

    def test_connected_edge_exists_in_slice_to_topo(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 1))

    def test_bidirectional_by_default(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 1))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(1, 0))

    def test_unidirectional_connect(self):
        self.net.connect(0, 0, 1, port1=0, port2=0, unidirectional=True)
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 1))
        self.assertFalse(self.net.slice_to_topo[0].has_edge(1, 0))

    def test_port_occupancy_blocks_reuse(self):
        # port 0 of node 0 is used → cannot connect again on same port
        self.net.connect(0, 0, 1, port1=0, port2=0)
        result = self.net.connect(0, 0, 2, port1=0, port2=0)
        self.assertFalse(result)

    def test_different_port_connects_again(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        result = self.net.connect(0, 0, 2, port1=1, port2=1)
        self.assertTrue(result)

    def test_fills_missing_time_slices(self):
        self.net.connect(2, 0, 1)  # skip ts 0 and 1
        self.assertIn(0, self.net.slice_to_topo)
        self.assertIn(1, self.net.slice_to_topo)
        self.assertIn(2, self.net.slice_to_topo)

    def test_invalid_time_slice_raises(self):
        with self.assertRaises(ValueError):
            self.net.connect(-1, 0, 1)

    def test_invalid_node_raises(self):
        with self.assertRaises(ValueError):
            self.net.connect(0, 0, 99)  # node 99 doesn't exist

    def test_edge_stores_port_attributes(self):
        self.net.connect(0, 0, 1, port1=1, port2=0)
        edge_data = self.net.slice_to_topo[0][0][1]
        self.assertEqual(edge_data["port1"], 1)
        self.assertEqual(edge_data["port2"], 0)

    def test_multiple_time_slices_independent(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        self.net.connect(1, 0, 2, port1=0, port2=0)
        self.assertFalse(self.net.slice_to_topo[0].has_edge(0, 2))
        self.assertFalse(self.net.slice_to_topo[1].has_edge(0, 1))


# ---------------------------------------------------------------------------
# BaseNetwork.disconnect()
# ---------------------------------------------------------------------------

class TestDisconnect(unittest.TestCase):

    def setUp(self):
        self.net, _ = _make_net(nb_node=4)
        self.net.connect(0, 0, 1, port1=0, port2=0)

    def test_disconnect_removes_edge(self):
        self.net.disconnect(0, 0, 1, port1=0, port2=0)
        self.assertFalse(self.net.slice_to_topo[0].has_edge(0, 1))

    def test_disconnect_bidirectional_removes_both_edges(self):
        self.net.disconnect(0, 0, 1, port1=0, port2=0)
        self.assertFalse(self.net.slice_to_topo[0].has_edge(0, 1))
        self.assertFalse(self.net.slice_to_topo[0].has_edge(1, 0))

    def test_disconnect_frees_port(self):
        self.net.disconnect(0, 0, 1, port1=0, port2=0)
        # Port 0 of node 0 is now free — can reconnect
        self.assertTrue(self.net.connect(0, 0, 2, port1=0, port2=0))

    def test_disconnect_nonexistent_edge_returns_false(self):
        result = self.net.disconnect(0, 0, 3, port1=0, port2=0)
        self.assertFalse(result)

    def test_disconnect_nonexistent_time_slice_returns_false(self):
        result = self.net.disconnect(99, 0, 1, port1=0, port2=0)
        self.assertFalse(result)


# ---------------------------------------------------------------------------
# BaseNetwork.deploy_topo()
# ---------------------------------------------------------------------------

class TestDeployTopo(unittest.TestCase):

    def setUp(self):
        self.net, self.backend = _make_net(nb_node=4)

    def test_deploy_single_circuit(self):
        circuits = [(0, 0, 1, 0, 0)]
        result = self.net.deploy_topo(circuits)
        self.assertTrue(result)

    def test_deploy_creates_backend_nodes_on_first_call(self):
        circuits = [(0, 0, 1, 0, 0)]
        self.net.deploy_topo(circuits)
        self.assertTrue(self.backend.setup_called)

    def test_deploy_calls_clear_ocs_table(self):
        self.net.deploy_topo([(0, 0, 1, 0, 0)])
        ocs_clears = [name for sw, name in self.backend.cleared if sw == "ocs"]
        self.assertIn("ocs_schedule", ocs_clears)

    def test_deploy_loads_ocs_table(self):
        self.net.deploy_topo([(0, 0, 1, 0, 0)])
        ocs_loads = [sw for sw, _ in self.backend.loaded if sw == "ocs"]
        self.assertTrue(len(ocs_loads) > 0, "Expected at least one load_table call for ocs")

    def test_deploy_loads_tor_tables(self):
        """ToR utility tables are loaded during deploy_routing(), not deploy_topo()."""
        self.net.deploy_topo([(0, 0, 1, 0, 0)])
        paths = OpticalRouting.routing_direct(self.net.get_topo())
        self.net.deploy_routing(paths, routing_mode="Per-hop")
        tor_loads = [sw for sw, _ in self.backend.loaded if sw.startswith("tor")]
        self.assertGreaterEqual(len(tor_loads), 2, "Expected load_table for each ToR")

    def test_deploy_second_call_does_not_re_setup_backend(self):
        self.net.deploy_topo([(0, 0, 1, 0, 0)])
        self.backend.setup_called = False  # Reset flag
        self.net.deploy_topo([], start_fresh=False)
        self.assertFalse(self.backend.setup_called)

    def test_deploy_start_fresh_clears_topology(self):
        self.net.deploy_topo([(0, 0, 1, 0, 0)])
        self.net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        # After fresh deploy we should still have the topology
        self.assertIn(0, self.net.slice_to_topo)

    def test_deploy_conflicting_circuit_returns_false(self):
        # Both circuits try to use port 0 of node 0
        circuits = [(0, 0, 1, 0, 0), (0, 0, 2, 0, 0)]
        result = self.net.deploy_topo(circuits)
        self.assertFalse(result)

    def test_empty_topology_raises(self):
        with self.assertRaises(Exception):
            self.net.deploy_topo([])  # No time slices → exception

    def test_nb_time_slices_updated(self):
        self.net.deploy_topo([(0, 0, 1, 0, 0), (1, 0, 1, 0, 0)])
        self.assertEqual(self.net.nb_time_slices, 2)


# ---------------------------------------------------------------------------
# BaseNetwork.deploy_routing() — command dispatch
# ---------------------------------------------------------------------------

class TestDeployRouting(unittest.TestCase):

    def setUp(self):
        from openoptics import OpticalTopo, OpticalRouting
        self.net, self.backend = _make_net(nb_node=4)
        circuits = OpticalTopo.round_robin(nb_node=4)
        self.net.deploy_topo(circuits)
        self.backend.loaded.clear()  # Reset after deploy_topo

        topo = self.net.get_topo()
        self.paths = OpticalRouting.routing_direct(topo)

    def test_deploy_routing_returns_true(self):
        result = self.net.deploy_routing(self.paths, routing_mode="Per-hop")
        self.assertTrue(result)

    def test_deploy_routing_loads_entries_for_all_nodes(self):
        self.net.deploy_routing(self.paths, routing_mode="Per-hop")
        loaded_nodes = {sw for sw, _ in self.backend.loaded}
        for i in range(4):
            self.assertIn(f"tor{i}", loaded_nodes)

    def test_deploy_routing_start_fresh_clears_tables(self):
        self.net.deploy_routing(self.paths, routing_mode="Per-hop", start_fresh=True)
        cleared_nodes = {sw for sw, _ in self.backend.cleared}
        for i in range(4):
            self.assertIn(f"tor{i}", cleared_nodes)


# ---------------------------------------------------------------------------
# BaseNetwork backend kwargs validation
# ---------------------------------------------------------------------------

class TestBackendKwargsValidation(unittest.TestCase):

    def _make_with_kwargs(self, backend, **kwargs):
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            return BaseNetwork(name="t", nb_node=2, use_webserver=False, **kwargs)

    def test_unknown_kwarg_raises_at_init(self):
        backend = FakeBackend(nb_node=2)  # accepted_kwargs() returns set()
        with self.assertRaises(ValueError):
            self._make_with_kwargs(backend, totally_unknown=99)

    def test_valid_kwarg_stored_in_backend_kwargs(self):
        class DelayBackend(FakeBackend):
            @classmethod
            def accepted_kwargs(cls):
                return {"link_delay_ms"}

        backend = DelayBackend(nb_node=2)
        net = self._make_with_kwargs(backend, link_delay_ms=10)
        self.assertEqual(net._backend_kwargs, {"link_delay_ms": 10})

    def test_no_kwargs_stores_empty_dict(self):
        backend = FakeBackend(nb_node=2)
        net = self._make_with_kwargs(backend)
        self.assertEqual(net._backend_kwargs, {})

    def test_error_message_names_the_unknown_kwarg(self):
        backend = FakeBackend(nb_node=2)
        with self.assertRaises(ValueError) as ctx:
            self._make_with_kwargs(backend, bad_param=1)
        self.assertIn("bad_param", str(ctx.exception))

    def test_backend_kwargs_forwarded_to_setup(self):
        """Kwargs stored in _backend_kwargs must be passed to backend.setup()."""
        class DelayBackend(FakeBackend):
            def __init__(self, nb_node):
                super().__init__(nb_node)
                self.setup_kwargs_received = {}

            @classmethod
            def accepted_kwargs(cls):
                return {"link_delay_ms"}

            def setup(self, *, link_delay_ms=0, **kw):
                super().setup(link_delay_ms=link_delay_ms, **kw)
                self.setup_kwargs_received["link_delay_ms"] = link_delay_ms

        backend = DelayBackend(nb_node=2)
        net = self._make_with_kwargs(backend, link_delay_ms=7)
        from openoptics import OpticalTopo
        net.deploy_topo(OpticalTopo.round_robin(nb_node=2))
        self.assertEqual(backend.setup_kwargs_received.get("link_delay_ms"), 7)


class TestUnitParameterResolution(unittest.TestCase):
    """guardband_* and time_slice_duration_* are µs/ms-paired Toolbox kwargs.

    Same shape: at most one of each pair may be passed; canonical state
    is stored in microseconds; the millisecond aliases are not kept on
    the instance.
    """

    def _make_with(self, **kwargs):
        backend = FakeBackend(nb_node=2)
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            return BaseNetwork(name="t", nb_node=2, use_webserver=False, **kwargs)

    def test_guardband_us_and_ms_mutually_exclusive(self):
        with self.assertRaises(ValueError) as ctx:
            self._make_with(guardband_ms=0, guardband_us=2)
        self.assertIn("guardband", str(ctx.exception))

    def test_time_slice_duration_us_and_ms_mutually_exclusive(self):
        with self.assertRaises(ValueError) as ctx:
            self._make_with(time_slice_duration_us=50, time_slice_duration_ms=1)
        self.assertIn("time_slice_duration", str(ctx.exception))

    def test_guardband_canonical_only(self):
        net = self._make_with(time_slice_duration_us=50, guardband_ms=3)
        self.assertEqual(net.guardband_us, 3000)
        self.assertEqual(net.time_slice_duration_us, 50)
        self.assertFalse(hasattr(net, "guardband_ms"))
        self.assertFalse(hasattr(net, "time_slice_duration_ms"))

    def test_guardband_us_input_stored_as_us(self):
        net = self._make_with(time_slice_duration_us=50, guardband_us=2)
        self.assertEqual(net.guardband_us, 2)

    def test_guardband_default_is_25ms(self):
        net = self._make_with(time_slice_duration_us=50)
        self.assertEqual(net.guardband_us, 25_000)


# ---------------------------------------------------------------------------
# BaseNetwork.deploy_routing() — VLB needs Source routing
# ---------------------------------------------------------------------------

class TestVlbNeedsSourceRouting(unittest.TestCase):

    def setUp(self):
        self.backend = FakeBackend(nb_node=4)
        with patch("openoptics.Toolbox.create_backend", return_value=self.backend):
            self.net = BaseNetwork(name="t", backend="Mininet", nb_node=4,
                                   time_slice_duration_ms=128, use_webserver=False)
        self.net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
        self.paths = OpticalRouting.routing_vlb(self.net.get_topo())

    def test_per_hop_is_refused_before_anything_is_loaded(self):
        loaded = len(self.backend.loaded)
        with self.assertRaisesRegex(ValueError, 'routing_mode="Source"'):
            self.net.deploy_routing(self.paths, routing_mode="Per-hop")
        self.assertEqual(len(self.backend.loaded), loaded)

    def test_source_is_accepted(self):
        self.assertTrue(self.net.deploy_routing(self.paths, routing_mode="Source"))

    def test_an_iterator_of_paths_deploys_like_a_list(self):
        # The real backends cap source routes, and that check reads the paths too.
        self.backend.max_source_route_hops = 3
        for mode, paths in (("Source", self.paths),
                            ("Per-hop", OpticalRouting.routing_direct(self.net.get_topo()))):
            self.backend.loaded.clear()
            self.assertTrue(self.net.deploy_routing(paths, routing_mode=mode))
            from_list = list(self.backend.loaded)
            self.assertTrue(from_list)
            self.backend.loaded.clear()
            self.assertTrue(self.net.deploy_routing(iter(paths), routing_mode=mode))
            self.assertEqual(self.backend.loaded, from_list)

    def test_per_hop_without_a_random_hop_is_accepted(self):
        paths = OpticalRouting.routing_direct(self.net.get_topo())
        self.assertTrue(self.net.deploy_routing(paths, routing_mode="Per-hop"))



# ---------------------------------------------------------------------------
# BaseNetwork input validation
# ---------------------------------------------------------------------------

class TestArchModeValidation(unittest.TestCase):

    def test_unknown_arch_mode_raises(self):
        for arch_mode in ("ta", "to", "XX", None):
            with self.subTest(arch_mode=arch_mode):
                with self.assertRaisesRegex(ValueError, "arch_mode"):
                    _make_net(arch_mode=arch_mode)

    def test_ta_is_accepted(self):
        net, _ = _make_net(arch_mode="TA")
        self.assertEqual(net.calendar_queue_mode, 1)


class TestConnectValidation(unittest.TestCase):

    def setUp(self):
        self.net, _ = _make_net(nb_node=4, nb_link=2)

    def test_port_out_of_range_raises(self):
        for ports in ({"port1": 2}, {"port2": 2}, {"port1": -1}, {"port1": 0.5}):
            with self.subTest(ports=ports):
                with self.assertRaisesRegex(ValueError, "port"):
                    self.net.connect(0, 0, 1, **ports)
        self.assertEqual(self.net.slice_to_topo.get(0, nx.DiGraph()).number_of_edges(), 0)

    def test_numpy_integer_ports_are_accepted(self):
        import numpy as np
        self.assertTrue(self.net.connect(0, 0, 1, port1=np.int64(1), port2=np.int64(1)))

    def test_parallel_link_is_refused(self):
        self.assertTrue(self.net.connect(0, 0, 1, port1=0, port2=0))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertFalse(self.net.connect(0, 0, 1, port1=1, port2=1))
        self.assertIn("arallel links", buf.getvalue())
        # The first circuit is untouched and the refused ports stay free.
        self.assertEqual(self.net.slice_to_topo[0][0][1]["port1"], 0)
        self.assertTrue(self.net.connect(0, 0, 2, port1=1, port2=1))

    def test_parallel_link_in_reverse_direction_is_refused(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        self.assertFalse(self.net.connect(0, 1, 0, port1=1, port2=1))

    def test_same_pair_in_another_slice_is_allowed(self):
        self.net.connect(0, 0, 1, port1=0, port2=0)
        self.assertTrue(self.net.connect(1, 0, 1, port1=1, port2=1))

    def test_deploy_topo_fails_on_parallel_links(self):
        self.assertFalse(self.net.deploy_topo([(0, 0, 1, 0, 0), (0, 0, 1, 1, 1)]))

    def test_self_loop_still_connects(self):
        self.assertTrue(self.net.connect(0, 0, 0, port1=1, port2=1))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 0))

    def test_opera_with_self_loops_deploys(self):
        from openoptics import OpticalTopo
        self.assertTrue(self.net.deploy_topo(OpticalTopo.opera(nb_node=4, nb_link=2)))


class TestDisconnectValidation(unittest.TestCase):

    def setUp(self):
        self.net, _ = _make_net(nb_node=4, nb_link=2)
        self.net.connect(0, 0, 1, port1=0, port2=0)

    def test_never_used_port_returns_false(self):
        self.assertFalse(self.net.disconnect(0, 0, 1, port1=1, port2=1))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 1))

    def test_ports_of_other_circuits_return_false(self):
        # Port 1 of nodes 0 and 1 is busy, but with other neighbours.
        self.net.connect(0, 0, 2, port1=1, port2=1)
        self.net.connect(0, 1, 3, port1=1, port2=1)
        self.assertFalse(self.net.disconnect(0, 0, 1, port1=1, port2=1))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 1))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 2))
        # Port 1 of node 0 is still taken.
        self.assertFalse(self.net.connect(0, 0, 3, port1=1, port2=0))

    def test_self_loop_can_be_disconnected(self):
        # opera() parks unused ports on self-loops, which have no reverse edge.
        self.net.connect(0, 2, 2, port1=1, port2=1)
        self.assertTrue(self.net.disconnect(0, 2, 2, port1=1, port2=1))
        self.assertFalse(self.net.slice_to_topo[0].has_edge(2, 2))


# ---------------------------------------------------------------------------
# BaseNetwork.deploy_routing() — arch mode and return value
# ---------------------------------------------------------------------------

class RefusingBackend(FakeBackend):
    """Refuses routing entries for one ToR."""

    refused = "tor1"

    def load_table(self, switch_name, entries, **kwargs):
        super().load_table(switch_name, entries, **kwargs)
        is_routing = any(e.table == "per_hop_routing" for e in entries)
        return not (is_routing and switch_name == self.refused)


class TestDeployRoutingArchMode(unittest.TestCase):

    def _routing_send_ts(self, backend):
        return {
            (e.match_keys["dst"], e.action_params["send_ts"])
            for _, entries in backend.loaded
            for e in entries
            if e.table == "per_hop_routing"
        }

    def _ta_net(self):
        from openoptics import OpticalTopo
        net, backend = _make_net(nb_node=4, arch_mode="TA")
        net.deploy_topo(OpticalTopo.static_topo(nb_node=4, nb_link=1))
        backend.loaded.clear()
        return net, backend, OpticalRouting.routing_direct_ta(net.get_topo())

    def test_defaults_to_the_network_arch_mode(self):
        net, backend, paths = self._ta_net()
        self.assertTrue(net.deploy_routing(paths))
        # In TA the queue (send_ts) is the destination node.
        pairs = self._routing_send_ts(backend)
        self.assertTrue(pairs)
        self.assertTrue(all(dst == send_ts for dst, send_ts in pairs), pairs)

    def test_explicit_arch_mode_is_honoured(self):
        net, backend, paths = self._ta_net()
        net.deploy_routing(paths, arch_mode="TO")
        # routing_direct_ta leaves send_ts unset; only TA fills in the queue.
        pairs = self._routing_send_ts(backend)
        self.assertTrue(pairs)
        self.assertTrue(all(send_ts is None for _, send_ts in pairs), pairs)

    def test_returns_false_when_a_node_refuses_entries(self):
        from openoptics import OpticalTopo
        backend = RefusingBackend(nb_node=4)
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = BaseNetwork(name="test_net", nb_node=4, use_webserver=False)
        net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
        backend.loaded.clear()
        paths = OpticalRouting.routing_direct(net.get_topo())
        self.assertFalse(net.deploy_routing(paths))
        # The other nodes still get their entries.
        loaded = {sw for sw, entries in backend.loaded
                  if any(e.table == "per_hop_routing" for e in entries)}
        self.assertEqual(loaded, {"tor0", "tor1", "tor2", "tor3"})


# ---------------------------------------------------------------------------
# BaseNetwork.start_traffic_aware()
# ---------------------------------------------------------------------------

class TestStartTrafficAware(unittest.TestCase):

    def setUp(self):
        from openoptics import OpticalTopo
        self.net, self.backend = _make_net(nb_node=4, arch_mode="TA")
        self.net.deploy_topo(OpticalTopo.static_topo(nb_node=4, nb_link=1))
        self.net.device_manager = MagicMock()
        self.net.device_manager.get_device_metric.return_value = {}
        self.net.start_monitor = MagicMock()
        self.threads_before = threading.active_count()

    def test_takes_no_routing_arguments(self):
        import inspect
        params = inspect.signature(BaseNetwork.start_traffic_aware).parameters
        self.assertEqual(list(params), ["self", "topo_func", "update_interval"])

    def test_cli_error_still_stops_thread_and_network(self):
        self.net.start_cli = MagicMock(side_effect=KeyError("cli"))
        with self.assertRaises(KeyError):
            self.net.start_traffic_aware(update_interval=60)
        self.assertTrue(self.backend.stop_called)
        self.assertEqual(threading.active_count(), self.threads_before)

    def test_topology_is_redeployed(self):
        called = threading.Event()

        def topo_func(nb_node, nb_link, traffic_matrix, prev_circuits):
            called.set()
            return [(0, 0, 2, 0, 0), (0, 1, 3, 0, 0)]

        deployed = threading.Event()
        activate = self.net.activate_calendar_queue

        def activate_and_flag():
            activate()
            if called.is_set():
                deployed.set()

        self.net.activate_calendar_queue = activate_and_flag
        self.net.start_cli = lambda: deployed.wait(timeout=5)
        self.assertIsNone(self.net.start_traffic_aware(topo_func, update_interval=60))
        self.assertTrue(self.net.slice_to_topo[0].has_edge(0, 2))
        self.assertTrue(self.backend.stop_called)

    def test_failed_redeploy_is_reported(self):
        called = threading.Event()

        def topo_func(nb_node, nb_link, traffic_matrix, prev_circuits):
            called.set()
            # Port 0 of node 0 is used twice: deploy_topo() returns False.
            return [(0, 0, 1, 0, 0), (0, 0, 2, 0, 0)]

        self.net.start_cli = lambda: called.wait(timeout=5)
        with self.assertRaisesRegex(RuntimeError, "[Tt]raffic-aware"):
            self.net.start_traffic_aware(topo_func, update_interval=60)
        self.assertTrue(self.backend.stop_called)
        self.assertEqual(threading.active_count(), self.threads_before)


# ---------------------------------------------------------------------------
# BaseNetwork.deploy_topo() — a refused topology changes nothing
# ---------------------------------------------------------------------------

class TestRefusedTopologyChangesNothing(unittest.TestCase):

    def setUp(self):
        from openoptics import OpticalTopo
        self.net, self.backend = _make_net(nb_node=4, nb_link=2)
        self.assertTrue(self.net.deploy_topo(OpticalTopo.round_robin(nb_node=4)))
        self.edges = {ts: sorted(g.edges) for ts, g in self.net.slice_to_topo.items()}
        self.backend.loaded.clear()

    def assert_unchanged(self):
        self.assertEqual(self.net.nb_time_slices, 3)
        self.assertEqual(
            {ts: sorted(g.edges) for ts, g in self.net.slice_to_topo.items()}, self.edges)
        self.assertEqual(self.backend.loaded, [])

    def test_refused_circuit(self):
        # The second circuit is a parallel link.
        circuits = [(0, 0, 1, 0, 0), (0, 0, 1, 1, 1)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(self.net.deploy_topo(circuits, start_fresh=True))
        self.assert_unchanged()

    def test_invalid_circuit(self):
        with self.assertRaises(ValueError):
            self.net.deploy_topo([(0, 0, 1, 0, 0), (0, 2, 9, 0, 0)], start_fresh=True)
        self.assert_unchanged()

    def test_ocs_load_fails(self):
        self.net.setup_ocs = MagicMock(side_effect=RuntimeError("ocs"))
        with self.assertRaises(RuntimeError):
            self.net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        self.assertEqual(self.net.nb_time_slices, 3)
        self.assertEqual(
            {ts: sorted(g.edges) for ts, g in self.net.slice_to_topo.items()}, self.edges)

    def test_ocs_refuses_the_schedule(self):
        self.backend.load_table = MagicMock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, "OCS refused"):
            self.net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        self.assertEqual(self.net.nb_time_slices, 3)

    def test_backend_gets_the_old_slice_count_back(self):
        self.backend.set_nb_time_slices = MagicMock()
        self.backend.gen_schedule = MagicMock(side_effect=ValueError("no guardband"))
        with self.assertRaises(ValueError):
            self.net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        self.assertEqual([c.args[0] for c in self.backend.set_nb_time_slices.call_args_list],
                         [1, 3])

    def test_numpy_ports_are_stored_as_plain_ints(self):
        import json
        import numpy as np
        self.assertTrue(self.net.deploy_topo(
            [(0, 0, 1, np.int64(1), np.int64(1))], start_fresh=True))
        json.dumps([attr for _, _, attr in self.net.slice_to_topo[0].edges(data=True)])

    def test_cli_change_the_backend_refuses_is_undone(self):
        from openoptics.OpticalCLI import OpticalCLI
        cli = OpticalCLI.__new__(OpticalCLI)
        cli.base_network = self.net
        self.net.dashboard = MagicMock()
        self.backend.gen_schedule = MagicMock(side_effect=ValueError("no circuit left"))
        node, peer = self.edges[0][0]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.do_disconnect(f"0 {node} {peer}")     # does not raise out of the CLI
        self.assertIn("no circuit left", out.getvalue())
        self.assert_unchanged()
        self.net.dashboard.update_topology.assert_not_called()

    def test_backend_refuses_the_schedule(self):
        self.backend.gen_schedule = MagicMock(side_effect=ValueError("no guardband"))
        with self.assertRaises(ValueError):
            self.net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        self.assert_unchanged()


# ---------------------------------------------------------------------------
# Traffic-aware calendar queues
# ---------------------------------------------------------------------------

class TestActivateCalendarQueue(unittest.TestCase):

    def setUp(self):
        from openoptics import OpticalTopo
        self.net, _ = _make_net(nb_node=4, arch_mode="TA")
        self.net.deploy_topo(OpticalTopo.static_topo(nb_node=4, nb_link=1))
        self.net.device_manager = MagicMock()

    def active(self):
        return {c.args[0]: c.args[1]
                for c in self.net.device_manager.set_active_queue.call_args_list}

    def test_disconnected_nodes_are_paused(self):
        node, peer = next(iter(self.net.slice_to_topo[0].edges))
        self.net.activate_calendar_queue()
        self.assertEqual(self.active()[f"tor{node}"], peer)
        self.assertTrue(self.net.disconnect(0, node, peer))
        self.net.activate_calendar_queue()
        # Their queue to the old peer must not stay active.
        self.assertEqual(self.active()[f"tor{node}"], node)
        self.assertEqual(self.active()[f"tor{peer}"], peer)

    def test_refused_update_does_not_leave_the_queues_paused(self):
        self.net.device_manager.get_device_metric.return_value = {}
        self.net.start_monitor = MagicMock()
        before = sorted(self.net.slice_to_topo[0].edges)
        refused = threading.Event()

        def topo_func(nb_node, nb_link, traffic_matrix, prev_circuits):
            refused.set()
            return [(0, 0, 1, 0, 0), (0, 0, 2, 0, 0)]    # port 0 of node 0 twice

        self.net.start_cli = lambda: refused.wait(5) and time.sleep(0.2)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "topology update failed"):
                self.net.start_traffic_aware(topo_func=topo_func, update_interval=60)
        self.assertEqual(sorted(self.net.slice_to_topo[0].edges), before)
        node, peer = before[0]
        self.assertEqual(self.active()[f"tor{node}"], peer)

    def test_circuits_do_not_move_if_the_queues_cannot_be_paused(self):
        self.net.device_manager.get_device_metric.return_value = {}
        self.net.device_manager.set_active_queue.return_value = False
        self.net.start_monitor = MagicMock()
        self.net.deploy_topo = MagicMock()
        called = threading.Event()

        def topo_func(nb_node, nb_link, traffic_matrix, prev_circuits):
            called.set()
            return [(0, 0, 2, 0, 0), (0, 1, 3, 0, 0)]

        self.net.start_cli = lambda: called.wait(5) and time.sleep(0.2)
        with self.assertRaisesRegex(RuntimeError, "topology update failed"):
            self.net.start_traffic_aware(topo_func=topo_func, update_interval=60)
        self.net.deploy_topo.assert_not_called()

    def test_topology_update_waits_for_a_running_cli_change(self):
        """The update thread holds off while the CLI is in the middle of a change."""
        updated = threading.Event()

        def topo_func(nb_node, nb_link, traffic_matrix, prev_circuits):
            return [(0, 0, 2, 0, 0), (0, 1, 3, 0, 0)]

        self.net.device_manager.get_device_metric.return_value = {}
        self.net.start_monitor = MagicMock()
        deploy = self.net.deploy_topo
        self.net.deploy_topo = lambda *a, **k: (updated.set(), deploy(*a, **k))[1]

        def cli():
            self.assertFalse(updated.wait(0.3))   # held off by the lock
            self.net.reconfig_lock.release()
            self.assertTrue(updated.wait(5))

        self.net.start_cli = cli
        self.net.reconfig_lock.acquire()          # a CLI change is under way
        self.net.start_traffic_aware(topo_func=topo_func, update_interval=60)


if __name__ == "__main__":
    unittest.main()
