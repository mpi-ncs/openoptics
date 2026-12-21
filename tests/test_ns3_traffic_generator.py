import os
import unittest
import warnings
from unittest.mock import patch

from openoptics.backends.ns3.traffic import (
    TcpTrafficGenerator,
    UdpTrafficGenerator,
    parse_bitrate,
)
from tests.ns3_helpers import ns3_available, skip_if_no_ns3


class RecordingBackend:
    def __init__(self, nb_node=4, simulation_stop_s=1.0):
        self._nb_node = nb_node
        self._simulation_stop_s = simulation_stop_s
        self._next_traffic_port = 9000
        self.calls = []

    def _allocate_traffic_port(self, avoid=()):
        while self._next_traffic_port in avoid:
            self._next_traffic_port += 1
        port = self._next_traffic_port
        self._next_traffic_port += 1
        return port

    def install_udp_flow(self, **kwargs):
        self.calls.append(("udp", kwargs))
        return ("udp-server", "udp-client")

    def install_tcp_bulk_flow(self, **kwargs):
        self.calls.append(("tcp-bulk", kwargs))
        return ("tcp-sink", "tcp-source")

    def install_onoff_flow(self, **kwargs):
        self.calls.append(("onoff", kwargs))
        return ("sink", "source")

    def install_udp_echo_flow(self, **kwargs):
        self.calls.append(("echo", kwargs))
        return ("echo-server", "echo-client")


class UdpTrafficGeneratorTests(unittest.TestCase):
    def test_parse_bitrate_units(self):
        self.assertEqual(parse_bitrate("10Mbps"), 10_000_000)
        self.assertEqual(parse_bitrate("1G"), 1_000_000_000)
        self.assertEqual(parse_bitrate(500, default_unit="Kbps"), 500_000)

    def test_rate_and_duration_compile_to_packet_schedule(self):
        backend = RecordingBackend()

        installed = (
            UdpTrafficGenerator(backend)
            .flow(
                0,
                1,
                rate="8Mbps",
                start_s=0,
                duration_s=0.01,
                packet_size_bytes=1000,
            )
            .install()
        )

        self.assertEqual(len(installed), 1)
        self.assertEqual(installed[0].spec.port, 9000)
        mode, kwargs = backend.calls[0]
        self.assertEqual(mode, "udp")
        self.assertEqual(kwargs["src"], 0)
        self.assertEqual(kwargs["dst"], 1)
        self.assertEqual(kwargs["num_packets"], 10)
        self.assertAlmostEqual(kwargs["interval_s"], 0.001)
        self.assertEqual(kwargs["port"], 9000)

    def test_common_patterns_assign_unique_ports(self):
        backend = RecordingBackend()

        (
            UdpTrafficGenerator(backend)
            .bidirectional(0, 1, num_packets=2, interval_s=0.1)
            .many_to_one([0, 1, 2, 3], 3, num_packets=1, interval_s=0.1)
            .install()
        )

        self.assertEqual(
            [(mode, call["src"], call["dst"]) for mode, call in backend.calls],
            [
                ("udp", 0, 1),
                ("udp", 1, 0),
                ("udp", 0, 3),
                ("udp", 1, 3),
                ("udp", 2, 3),
            ],
        )
        self.assertEqual(
            [call["port"] for _mode, call in backend.calls],
            [9000, 9001, 9002, 9003, 9004],
        )

    def test_from_matrix_uses_rate_values(self):
        backend = RecordingBackend()
        matrix = {
            (0, 1): "10Mbps",
            (1, 1): 99,          # skipped self-flow
            (2, 3): "500Kbps",
            (3, 0): 0,           # skipped zero
        }

        (
            UdpTrafficGenerator(backend)
            .from_matrix(
                matrix,
                start_s=0,
                duration_s=0.01,
                packet_size_bytes=1000,
            )
            .install()
        )

        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(
            (backend.calls[0][1]["src"], backend.calls[0][1]["dst"]),
            (0, 1),
        )
        self.assertAlmostEqual(backend.calls[0][1]["interval_s"], 0.0008)
        self.assertEqual(
            (backend.calls[1][1]["src"], backend.calls[1][1]["dst"]),
            (2, 3),
        )
        self.assertAlmostEqual(backend.calls[1][1]["interval_s"], 0.016)

    def test_echo_uses_echo_installer(self):
        backend = RecordingBackend()

        (
            UdpTrafficGenerator(backend)
            .echo(0, 1, num_packets=1, interval_s=0.1)
            .install()
        )

        self.assertEqual(backend.calls[0][0], "echo")

    def test_validation_errors_are_early(self):
        backend = RecordingBackend()
        gen = UdpTrafficGenerator(backend)

        with self.assertRaises(ValueError):
            gen.flow(0, 0)
        with self.assertRaises(IndexError):
            gen.flow(0, 10)
        with self.assertRaises(ValueError):
            gen.flow(0, 1, rate="1Mbps", packets_per_second=100)
        with self.assertRaises(ValueError):
            gen.flow(0, 1, rate="1Mbps", interval_s=0.01)
        with self.assertRaises(ValueError):
            gen.flow(0, 1, packets_per_second=100, interval_s=0.01)
        with self.assertRaises(ValueError):
            gen.flow(0, 1, stop_s=0.2, duration_s=0.15)
        with self.assertRaises(ValueError):
            gen.from_matrix({(0, 1): "1Mbps"}, interval_s=0.01)
        with self.assertRaises(ValueError):
            gen.flow(0, 1, rate="1bananas")

    def test_udp_client_packet_size_limits(self):
        """ns-3's UdpClient aborts the process outside 12..65507 bytes."""
        gen = UdpTrafficGenerator(RecordingBackend())
        for bad in (1, 11, 65508):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "packet_size_bytes"):
                    gen.flow(0, 1, packet_size_bytes=bad)
        gen.flow(0, 1, packet_size_bytes=12)
        gen.echo(0, 1, packet_size_bytes=1)

    def _stop_warnings(self, add_flow, simulation_stop_s=1.0):
        gen = UdpTrafficGenerator(RecordingBackend(simulation_stop_s=simulation_stop_s))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            add_flow(gen)
        return [str(w.message) for w in caught
                if issubclass(w.category, RuntimeWarning)]

    def test_flow_that_cannot_finish_before_the_stop_warns(self):
        # 977 packets every 0.8192 ms need 0.8 s.
        got = self._stop_warnings(lambda g: g.flow(
            0, 1, rate="10Mbps", size_bytes=1_000_000, start_s=0.05,
            duration_s=0.75, name="big"))
        self.assertEqual(len(got), 1, got)
        self.assertIn("'big'", got[0])
        self.assertIn("h0 -> h1", got[0])
        self.assertIn("916 of 977", got[0])
        self.assertIn("stop_s", got[0])

        # The flow's own window is long enough, but the run is not.
        got = self._stop_warnings(lambda g: g.flow(
            0, 1, num_packets=122, interval_s=0.01), simulation_stop_s=0.3)
        self.assertEqual(len(got), 1, got)
        self.assertIn("25 of 122", got[0])
        self.assertIn("simulation_stop_s", got[0])

        got = self._stop_warnings(lambda g: g.onoff(
            0, 1, rate="1Mbps", size_bytes=1_000_000, duration_s=0.5))
        self.assertEqual(len(got), 1, got)
        self.assertIn("cannot send", got[0])

    def test_flow_that_starts_after_the_stop_warns(self):
        for add_flow in (
                lambda g: g.flow(0, 1, start_s=2.0, num_packets=3),
                lambda g: g.echo(0, 1, start_s=1.0, num_packets=3),
                lambda g: g.onoff(0, 1, start_s=2.0, duration_s=1.0)):
            got = self._stop_warnings(add_flow)
            self.assertEqual(len(got), 1, got)
            self.assertIn("never start", got[0])
        tcp = TcpTrafficGenerator(RecordingBackend(simulation_stop_s=1.0))
        with self.assertWarnsRegex(RuntimeWarning, "never start"):
            tcp.bulk(0, 1, start_s=1.5, duration_s=1.0)

    def test_flow_that_fits_does_not_warn(self):
        for add_flow in (
                lambda g: g.flow(0, 1, rate="10Mbps", size_bytes=1_000_000),
                lambda g: g.flow(0, 1, rate="8Mbps", duration_s=0.5),
                lambda g: g.flow(0, 1, num_packets=5, interval_s=0.1),
                lambda g: g.flow(0, 1),
                lambda g: g.echo(0, 1, num_packets=20, interval_s=0.03),
                lambda g: g.onoff(0, 1, size_bytes=100_000, duration_s=0.5),
                lambda g: g.onoff(0, 1, rate="1Mbps")):
            self.assertEqual(self._stop_warnings(add_flow), [])

    def test_udp_size_bytes_derives_packet_count(self):
        backend = RecordingBackend()

        installed = (
            UdpTrafficGenerator(backend)
            .flow(
                0,
                1,
                size_bytes=2501,
                packet_size_bytes=1000,
                interval_s=0.1,
            )
            .install()
        )

        self.assertEqual(installed[0].spec.protocol, "udp")
        self.assertEqual(installed[0].spec.mode, "client-server")
        mode, kwargs = backend.calls[0]
        self.assertEqual(mode, "udp")
        self.assertEqual(kwargs["num_packets"], 3)
        self.assertEqual(kwargs["packet_size_bytes"], 1000)
        self.assertAlmostEqual(kwargs["stop_s"], 0.35)

    def test_udp_onoff_is_supported(self):
        backend = RecordingBackend()
        gen = UdpTrafficGenerator(backend).onoff(
            0,
            1,
            rate="5Mbps",
            size_bytes=1_000,
            duration_s=0.5,
        )

        desc = gen.describe()[0]
        self.assertEqual(desc["size_bytes"], 1_000)
        self.assertNotIn("max_bytes", desc)
        gen.install()

        mode, kwargs = backend.calls[0]
        self.assertEqual(mode, "onoff")
        self.assertEqual(kwargs["protocol"], "udp")
        self.assertEqual(kwargs["rate_bps"], 5_000_000)
        self.assertEqual(kwargs["max_bytes"], 1_000)

    def test_size_bytes_and_num_packets_conflict(self):
        backend = RecordingBackend()

        with self.assertRaises(ValueError):
            UdpTrafficGenerator(backend).flow(
                0,
                1,
                size_bytes=1000,
                num_packets=10,
            )

    def test_describe_reflects_allocated_port_after_install(self):
        backend = RecordingBackend()
        gen = UdpTrafficGenerator(backend).flow(
            0, 1, num_packets=1, interval_s=0.1,
        )

        self.assertIsNone(gen.describe()[0]["port"])
        gen.install()
        self.assertEqual(gen.describe()[0]["port"], 9000)

        with self.assertRaises(RuntimeError):
            gen.install()
        with self.assertRaises(RuntimeError):
            gen.flow(1, 2)


class TcpTrafficGeneratorTests(unittest.TestCase):
    def test_tcp_bulk_dispatches_total_size(self):
        backend = RecordingBackend()
        gen = TcpTrafficGenerator(backend).bulk(
            0,
            1,
            size_bytes=10_000,
            chunk_size_bytes=1448,
        )

        self.assertNotIn("max_bytes", gen.describe()[0])
        self.assertEqual(gen.describe()[0]["chunk_size_bytes"], 1448)
        installed = gen.install()

        self.assertEqual(installed[0].spec.protocol, "tcp")
        self.assertEqual(installed[0].spec.mode, "bulk")
        mode, kwargs = backend.calls[0]
        self.assertEqual(mode, "tcp-bulk")
        self.assertEqual(kwargs["max_bytes"], 10_000)
        self.assertEqual(kwargs["send_size_bytes"], 1448)

    def test_tcp_onoff_dispatches_rate_and_size(self):
        backend = RecordingBackend()

        (
            TcpTrafficGenerator(backend)
            .onoff(
                0,
                1,
                rate="100Mbps",
                size_bytes=10_000,
                packet_size_bytes=1448,
                duration_s=1.0,
            )
            .install()
        )

        mode, kwargs = backend.calls[0]
        self.assertEqual(mode, "onoff")
        self.assertEqual(kwargs["protocol"], "tcp")
        self.assertEqual(kwargs["max_bytes"], 10_000)
        self.assertEqual(kwargs["packet_size_bytes"], 1448)
        self.assertEqual(kwargs["rate_bps"], 100_000_000)

    def test_tcp_bulk_validation_errors_are_early(self):
        backend = RecordingBackend()

        with self.assertRaises(ValueError):
            TcpTrafficGenerator(backend).bulk(0, 0)
        with self.assertRaises(IndexError):
            TcpTrafficGenerator(backend).bulk(0, 10)
        with self.assertRaises(ValueError):
            TcpTrafficGenerator(backend).bulk(0, 1, size_bytes=0)
        with self.assertRaises(ValueError):
            TcpTrafficGenerator(backend).bulk(0, 1, chunk_size_bytes=0)


@skip_if_no_ns3
class TrafficGeneratorNs3EndToEndTests(unittest.TestCase):
    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()
            ns.Ipv4AddressGenerator.Reset()

    def test_one_way_udp_builder_delivers_without_echo_reply(self):
        from openoptics import OpticalRouting, OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            backend = Ns3Backend()
            with patch("openoptics.Toolbox.create_backend", return_value=backend):
                net = Toolbox.BaseNetwork(
                    name="traffic_builder_one_way",
                    backend="ns3",
                    nb_node=4,
                    time_slice_duration_us=10_000,
                    guardband_ms=0,
                    use_webserver=False,
                    simulation_stop_s=0.3,
                )
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
                net.deploy_routing(
                    OpticalRouting.routing_direct(net.get_topo()),
                    routing_mode="Per-hop",
                )
                backend.udp_traffic() \
                    .flow(0, 1, start_s=0.01, stop_s=0.25,
                          num_packets=5, interval_s=0.02) \
                    .install()
                net.start()

            self.assertEqual(backend._tor_switches[0].GetIngressFromHostCount(), 5)
            self.assertEqual(backend._tor_switches[1].GetDeliveredToHostCount(), 5)
            self.assertEqual(backend._tor_switches[0].GetDeliveredToHostCount(), 0)
            backend.cleanup()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)
            os.environ.pop("OPENOPTICS_NS3_NO_PAUSE", None)

    def test_installed_traffic_stats_returns_flow_stats(self):
        """``InstalledTraffic.stats()`` exposes FlowMonitor's per-flow data
        for a one-way UDP flow, with the 5-tuple matching the spec.
        """
        from openoptics import OpticalRouting, OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend
        from openoptics.backends.ns3.traffic import FlowStats

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            backend = Ns3Backend()
            with patch("openoptics.Toolbox.create_backend", return_value=backend):
                net = Toolbox.BaseNetwork(
                    name="flow_stats_one_way",
                    backend="ns3",
                    nb_node=4,
                    time_slice_duration_us=10_000,
                    guardband_ms=0,
                    use_webserver=False,
                    simulation_stop_s=0.3,
                )
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
                net.deploy_routing(
                    OpticalRouting.routing_direct(net.get_topo()),
                    routing_mode="Per-hop",
                )
                installed = (
                    backend.udp_traffic()
                    .flow(0, 1, start_s=0.01, stop_s=0.25,
                          num_packets=5, interval_s=0.02)
                    .install()
                )
                net.start()

            self.assertEqual(len(installed), 1)
            stats = installed[0].stats()
            self.assertIsNotNone(stats, "expected FlowStats after run")
            self.assertIsInstance(stats, FlowStats)
            self.assertEqual(stats.protocol, "udp")
            self.assertEqual(stats.dst_port, installed[0].spec.port)
            self.assertEqual(stats.tx_packets, 5)
            self.assertEqual(stats.rx_packets, 5)
            self.assertEqual(stats.lost_packets, 0)
            self.assertGreater(stats.delay_avg_s, 0.0)
            self.assertGreater(stats.fct_s, 0.0)
            backend.cleanup()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)
            os.environ.pop("OPENOPTICS_NS3_NO_PAUSE", None)

    def _net(self, **kw):
        from openoptics import OpticalRouting, OpticalTopo, Toolbox

        env = patch.dict(os.environ, {"OPENOPTICS_NS3_NO_PAUSE": "1",
                                      "OPENOPTICS_NS3_NO_REPORT": "1"})
        env.start()
        self.addCleanup(env.stop)
        kw.setdefault("simulation_stop_s", 0.3)
        net = Toolbox.BaseNetwork(
            name="traffic", backend="ns3", nb_node=4,
            time_slice_duration_us=1_000, guardband_ms=0,
            use_webserver=False, **kw)
        net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
        net.deploy_routing(OpticalRouting.routing_direct(net.get_topo()),
                           routing_mode="Per-hop")
        return net

    def test_fct_is_only_reported_for_flows_that_completed(self):
        net = self._net()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            cut_tcp, done_tcp = (
                net.tcp_traffic()
                .bulk(0, 1, size_bytes=50_000_000)
                .bulk(2, 3, size_bytes=20_000)
                .install())
            done_udp, cut_udp, open_udp, done_onoff = (
                net.udp_traffic()
                .flow(1, 2, num_packets=5, interval_s=0.01)
                .flow(1, 3, num_packets=100, interval_s=0.01)
                .onoff(3, 0, rate="1Mbps")
                .onoff(3, 1, rate="1Mbps", size_bytes=4_096)
                .install())
        net.start()

        for flow, size in ((done_tcp, 20_000), (done_udp, 5 * 1024),
                           (done_onoff, 4_096)):
            stats = flow.stats()
            self.assertEqual(stats.size_bytes, size)
            self.assertIs(stats.completed, True)
            self.assertGreater(stats.fct_s, 0.0)
            self.assertEqual(stats.fct_s, stats.elapsed_s)
        for flow, size in ((cut_tcp, 50_000_000), (cut_udp, 100 * 1024)):
            stats = flow.stats()
            self.assertGreater(stats.rx_packets, 0)
            self.assertEqual(stats.size_bytes, size)
            self.assertIs(stats.completed, False)
            self.assertIsNone(stats.fct_s)
            self.assertGreater(stats.elapsed_s, 0.0)
        # No size was asked for, so there is nothing to complete.
        stats = open_udp.stats()
        self.assertIsNone(stats.size_bytes)
        self.assertIsNone(stats.completed)
        self.assertIsNone(stats.fct_s)

    def test_two_flows_cannot_listen_on_the_same_port(self):
        """The second bind used to abort the process inside ns-3."""
        net = self._net()
        net.udp_traffic().flow(0, 1, port=5000).install()
        net.udp_traffic().flow(0, 2, port=5000).install()    # another host
        net.tcp_traffic().bulk(0, 1, port=5000).install()    # another protocol
        for builder in (net.udp_traffic().flow(2, 1, port=5000),
                        net.udp_traffic().echo(2, 1, port=5000),
                        net.udp_traffic().onoff(2, 1, port=5000),
                        net.tcp_traffic().onoff(2, 1, port=5000)):
            with self.assertRaisesRegex(ValueError, "port 5000"):
                builder.install()
        with self.assertRaisesRegex(ValueError, "port"):
            net.udp_traffic().flow(0, 1, port=70_000).install()
        net.stop_network()

    def test_automatic_ports_skip_the_ones_asked_for(self):
        net = self._net()
        first = net._backend._next_traffic_port
        net.udp_traffic().flow(0, 1, port=first).install()
        net.udp_traffic().flow(2, 1).install()    # used to be handed `first` too
        self.assertEqual(net._backend._next_traffic_port, first + 2)
        # Also when the numbered flow comes later in the same builder.
        net.udp_traffic().flow(0, 2).flow(3, 2, port=first + 2).install()
        self.assertEqual(net._backend._next_traffic_port, first + 4)
        net.stop_network()

    def test_running_out_of_ports_is_an_error(self):
        net = self._net()
        net._backend._next_traffic_port = 65_535
        net.udp_traffic().flow(0, 1).install()
        with self.assertRaisesRegex(RuntimeError, "port"):
            net.udp_traffic().flow(0, 2).install()
        net.stop_network()

    def test_get_flow_stats_disambiguates_concurrent_flows(self):
        """With multiple flows sharing a destination, each
        ``InstalledTraffic.stats()`` resolves to the right flow via the
        per-flow port allocation.
        """
        from openoptics import OpticalRouting, OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            backend = Ns3Backend()
            with patch("openoptics.Toolbox.create_backend", return_value=backend):
                net = Toolbox.BaseNetwork(
                    name="flow_stats_many_to_one",
                    backend="ns3",
                    nb_node=4,
                    time_slice_duration_us=10_000,
                    guardband_ms=0,
                    use_webserver=False,
                    simulation_stop_s=0.3,
                )
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
                net.deploy_routing(
                    OpticalRouting.routing_direct(net.get_topo()),
                    routing_mode="Per-hop",
                )
                installed = (
                    backend.udp_traffic()
                    .many_to_one([0, 2, 3], dst=1, start_s=0.01,
                                 stop_s=0.25, num_packets=3, interval_s=0.02)
                    .install()
                )
                net.start()

            self.assertEqual(len(installed), 3)
            ports = {inst.spec.port for inst in installed}
            self.assertEqual(len(ports), 3, "ports must be unique")
            for inst in installed:
                stats = inst.stats()
                self.assertIsNotNone(stats)
                self.assertEqual(stats.dst_port, inst.spec.port)
                self.assertEqual(stats.tx_packets, 3)
                self.assertEqual(stats.rx_packets, 3)
            self.assertEqual(len(backend.get_flow_stats()), 3)
            backend.cleanup()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)
            os.environ.pop("OPENOPTICS_NS3_NO_PAUSE", None)


if __name__ == "__main__":
    unittest.main()
