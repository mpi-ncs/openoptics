# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
#
# Whole-network ns-3 tests through the public API: what the user is told must
# match what happened to their packets.

import contextlib
import io
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import unittest
import warnings
from unittest.mock import patch

from tests.ns3_helpers import skip_if_no_ns3


def make_net(circuits, *, nb_node, nb_link=1, routing_mode="Per-hop", deploy=True, **kw):
    from openoptics import OpticalRouting, Toolbox
    kw.setdefault("time_slice_duration_us", 1_000)
    kw.setdefault("guardband_us", 0)
    kw.setdefault("simulation_stop_s", 0.1)
    net = Toolbox.BaseNetwork(name="t", backend="ns3", nb_node=nb_node,
                              nb_link=nb_link, use_webserver=False, **kw)
    net.deploy_topo(circuits)
    if deploy:
        net.deploy_routing(OpticalRouting.routing_direct(net.get_topo()),
                           routing_mode=routing_mode)
    return net


def round_robin(nb_node):
    from openoptics import OpticalTopo
    return OpticalTopo.round_robin(nb_node=nb_node)


def run(net):
    """Run and return the printed report."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        net.start()
    return buf.getvalue()


def messages(caught, text):
    return [str(w.message) for w in caught
            if issubclass(w.category, RuntimeWarning) and text in str(w.message)]


class NetTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"OPENOPTICS_NS3_NO_PAUSE": "1"})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        from ns import ns
        ns.Simulator.Destroy()
        ns.Ipv4AddressGenerator.Reset()


@skip_if_no_ns3
class DeliveryTests(NetTest):

    def test_overload_is_held_not_lost(self):
        """Default slices (128 ms) and guardband, 100 Mbps. A slice's worth of
        packets is far more than the device's own queue of 100; the old sender
        overflowed it and delivered 637 of these 3,660 packets."""
        net = make_net(round_robin(4), nb_node=4, time_slice_duration_us=None,
                       guardband_us=None, simulation_stop_s=0.5)
        self.assertEqual((net.time_slice_duration_us, net.guardband_us),
                         (128_000, 25_000))
        flow = net.udp_traffic().flow(0, 1, rate="100Mbps", start_s=0.0001,
                                      stop_s=0.3).install()[0]
        run(net)
        stats = flow.stats()
        self.assertEqual((stats.tx_packets, stats.rx_packets), (3_660, 3_660))

    def test_tcp_delivers_every_byte_exactly_once(self):
        size = 300_001
        for kw in ({}, {"cq_buffer_bytes": 12_000}):   # the second one drops
            with self.subTest(**kw):
                net = make_net(round_robin(4), nb_node=4, simulation_stop_s=8,
                               ocs_tor_link_bw_gbps=0.1, tor_host_link_bw_gbps=1,
                               **kw)
                flow = net.tcp_traffic().bulk(0, 1, size_bytes=size,
                                              start_s=0.001, stop_s=8).install()[0]
                run(net)
                sink = flow.apps[0].Get(0)
                from ns import ns
                got = int(sink.GetObject[ns.PacketSink]().GetTotalRx())
                self.assertEqual(got, size)
                dropped = net._backend.get_drop_reasons()
                self.assertEqual(set(dropped), {"BUFFER_FULL"} if kw else set())

    def test_both_uplinks_reach_the_right_host_in_one_hop(self):
        """Wrongly wired switch ports still deliver, through an extra ToR."""
        from openoptics import OpticalTopo
        for mode in ("Per-hop", "Source"):
            with self.subTest(mode=mode):
                circuits = OpticalTopo.opera(nb_node=4, nb_link=2)
                net = make_net(circuits, nb_node=4, nb_link=2, routing_mode=mode,
                               simulation_stop_s=0.2)
                used = {a["port1"] for g in net.slice_to_topo.values()
                        for _, _, a in g.edges(data=True)}
                self.assertEqual(used, {0, 1})
                flows, builder = {}, net.udp_traffic()
                for src in range(4):
                    for dst in range(4):
                        if src != dst:
                            n = 10 + 4 * src + dst
                            builder.flow(src, dst, num_packets=n, interval_s=0.0013,
                                         start_s=0.001)
                            flows[src, dst] = n
                installed = builder.install()
                run(net)
                for (pair, n), flow in zip(flows.items(), installed):
                    self.assertEqual(flow.stats().rx_packets, n, pair)
                tors = net._backend._tor_switches
                for t, tor in tors.items():
                    expected = sum(n for (_, dst), n in flows.items() if dst == t)
                    self.assertEqual(int(tor.GetIngressFromUplinkCount()), expected)
                self.assertEqual(net._backend.get_drop_reasons(), {})

    def test_one_way_delay_is_exact(self):
        """Two hosts, always connected: delay is pure arithmetic."""
        net = make_net(round_robin(2), nb_node=2,
                       host_link_delay_us=5, ocs_link_delay_us=25)
        flow = net.udp_traffic().flow(0, 1, num_packets=3, interval_s=0.01,
                                      packet_size_bytes=100).install()[0]
        run(net)
        host_link = (100 + 28 + 2) * 8          # ns at 1 Gbps
        uplink = (100 + 28 + 12 + 2) * 8
        expected = 2 * (host_link + 5_000) + uplink + 2 * 25_000
        stats = flow.stats()
        self.assertEqual(round(stats.delay_min_s * 1e9), expected)
        self.assertEqual(round(stats.delay_max_s * 1e9), expected)


@skip_if_no_ns3
class LossAccountingTests(NetTest):

    def test_dropped_packets_are_reported_as_undelivered(self):
        """No routes at all. FlowMonitor alone reports 0 lost here."""
        net = make_net(round_robin(4), nb_node=4, deploy=False)
        flow = net.udp_traffic().flow(0, 1, num_packets=10,
                                      interval_s=0.001).install()[0]
        report = run(net)
        stats = flow.stats()
        self.assertEqual((stats.tx_packets, stats.rx_packets), (10, 0))
        self.assertEqual(stats.undelivered_packets, 10)
        self.assertEqual(dict(stats.switch_drops), {"UNKNOWN_DESTINATION": 10})
        self.assertEqual(net._backend.get_drop_reasons(), {"UNKNOWN_DESTINATION": 10})
        self.assertIn("undelivered=10 (100.0%)", report)
        self.assertRegex(report, r"UNKNOWN_DESTINATION\s+10\b")

    def test_packets_still_queued_are_undelivered_but_not_dropped(self):
        # 0 -> 1 is connected in one slice only; stop before it comes.
        net = make_net(round_robin(4), nb_node=4, time_slice_duration_us=100_000,
                       simulation_stop_s=0.05)
        entries = {d: None for d in (1, 2, 3)}
        now = {v for u, v in net.slice_to_topo[0].edges(0)}
        later = min(set(entries) - now)
        flow = net.udp_traffic().flow(0, later, num_packets=4, interval_s=0.001,
                                      start_s=0.001).install()[0]
        report = run(net)
        stats = flow.stats()
        self.assertEqual(stats.undelivered_packets, 4)
        self.assertEqual(dict(stats.switch_drops), {})
        self.assertEqual(int(net._backend._tor_switches[0].GetTotalQueueDepth()), 4)
        self.assertIn("undelivered=4", report)

    def test_drops_are_matched_to_the_flow_they_belong_to(self):
        net = make_net(round_robin(4), nb_node=4, deploy=False)
        net.deploy_routing(
            [p for p in self._direct(net) if p.dst != 2], routing_mode="Per-hop")
        good, bad = (net.udp_traffic()
                     .flow(0, 1, num_packets=7, interval_s=0.001)
                     .flow(0, 2, num_packets=5, interval_s=0.001).install())
        run(net)
        self.assertEqual(good.stats().undelivered_packets, 0)
        self.assertEqual(dict(good.stats().switch_drops), {})
        self.assertEqual(bad.stats().undelivered_packets, 5)
        self.assertEqual(dict(bad.stats().switch_drops), {"NO_ROUTE": 5})

    @staticmethod
    def _direct(net):
        from openoptics import OpticalRouting
        return OpticalRouting.routing_direct(net.get_topo())

    def test_packet_held_longer_than_ten_seconds_is_not_called_lost(self):
        net = make_net(round_robin(4), nb_node=4, time_slice_duration_us=6_000_000,
                       simulation_stop_s=20)
        in_slice = {v: s for s, g in net.slice_to_topo.items() for _, v in g.edges(0)}
        dst = next(d for d, s in in_slice.items() if s == 2)
        flow = net.udp_traffic().flow(0, dst, num_packets=1, interval_s=1,
                                      start_s=0.001).install()[0]
        run(net)
        stats = flow.stats()
        self.assertGreater(stats.delay_avg_s, 10)
        self.assertEqual((stats.rx_packets, stats.lost_packets), (1, 0))

    def test_report_columns_match_the_counters(self):
        net = make_net(round_robin(4), nb_node=4, simulation_stop_s=0.05)
        net.udp_traffic().flow(0, 1, num_packets=13, interval_s=0.001,
                               start_s=0.001).install()
        report = run(net)
        lines = [l.split() for l in report.splitlines()]
        header = next(l for l in lines if l[:1] == ["switch"])
        row = lambda name: dict(zip(header, next(l for l in lines if l[:1] == [name])))
        self.assertEqual(
            {k: row("tor0")[k] for k in ("from_host", "from_uplink", "forwarded",
                                         "delivered", "drops", "queued")},
            {"from_host": "13", "from_uplink": "0", "forwarded": "13",
             "delivered": "0", "drops": "0", "queued": "0"})
        self.assertEqual(row("tor1")["from_uplink"], "13")
        self.assertEqual(row("tor1")["delivered"], "13")
        self.assertEqual(row("ocs")["forwarded"], "13")


@skip_if_no_ns3
class WarningTests(NetTest):
    """20 us slice, 5 us guardband, 1 us delay, 1 Gbps: 14 us = 1750 bytes."""

    def build(self, **kw):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            net = make_net(round_robin(4), nb_node=4, **kw)
        return net, caught

    @staticmethod
    def budget_us(ip_bytes):
        """Slice that leaves exactly enough time for this packet."""
        wire_ns = (ip_bytes + 14) * 8
        assert wire_ns % 1_000 == 0
        return wire_ns // 1_000

    def test_setup_warns_exactly_when_a_full_size_packet_cannot_fit(self):
        # 1486 + 14 bytes take 12 us; a 1500-byte packet needs 12.112 us.
        for extra, expect in ((1, 0), (0, 1)):
            net, caught = self.build(
                time_slice_duration_us=self.budget_us(1486) + 5 + 1 + extra,
                guardband_us=5)
            got = messages(caught, "full-size")
            self.assertEqual(len(got), expect, got)
            if expect:
                self.assertIn("largest that can is 1486 bytes", got[0])
            net.stop_network()

    def test_udp_flow_warns_one_byte_over_the_limit_and_matches_the_run(self):
        limit = 1486 - 28
        for size, fits in ((limit, True), (limit + 1, False)):
            with self.subTest(size=size):
                net, _ = self.build(time_slice_duration_us=18, guardband_us=5,
                                    simulation_stop_s=0.02)
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    flow = net.udp_traffic().flow(
                        0, 1, num_packets=5, interval_s=0.001, start_s=0.001,
                        packet_size_bytes=size).install()[0]
                got = messages(caught, "h0 -> h1")
                self.assertEqual(len(got), 0 if fits else 1)
                report = run(net)
                self.assertEqual(flow.stats().rx_packets, 5 if fits else 0)
                self.assertEqual(net._backend.get_drop_reasons(),
                                 {} if fits else {"TOO_BIG_FOR_SLICE": 5})
                self.assertEqual("WARNING: 5 packets were too big" in report, not fits)

    def test_source_route_headers_count_towards_the_limit(self):
        """One hop adds 14 bytes, so the limit is 14 lower than per-hop."""
        limit = 1486 - 14 - 28
        for size, fits in ((limit, True), (limit + 1, False)):
            with self.subTest(size=size):
                net, _ = self.build(time_slice_duration_us=18, guardband_us=5,
                                    simulation_stop_s=0.02, routing_mode="Source")
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    flow = net.udp_traffic().flow(
                        0, 1, num_packets=5, interval_s=0.001, start_s=0.001,
                        packet_size_bytes=size).install()[0]
                self.assertEqual(len(messages(caught, "h0 -> h1")), 0 if fits else 1)
                report = run(net)
                self.assertEqual("largest IP packet that fits is 1472 bytes" in report,
                                 not fits)
                self.assertEqual(flow.stats().rx_packets, 5 if fits else 0)
                # Found behind the source-route header, so matched to the flow.
                self.assertEqual(dict(flow.stats().switch_drops),
                                 {} if fits else {"TOO_BIG_FOR_SLICE": 5})

    def test_limit_follows_the_routes_that_are_loaded(self):
        """A longer source route that was replaced no longer counts."""
        from openoptics import OpticalRouting
        net, _ = self.build(time_slice_duration_us=18, guardband_us=5,
                            simulation_stop_s=0.02, deploy=False)
        topo = net.get_topo()
        hoho = OpticalRouting.routing_hoho(topo, max_hop=2)
        self.assertEqual(max(len(p.steps) for p in hoho), 2)
        direct = OpticalRouting.routing_direct(topo)
        # The last one overwrites every entry without clearing the table.
        for paths, fresh, limit in ((hoho, True, 1460), (direct, True, 1472),
                                    (hoho, True, 1460), (direct, False, 1472)):
            net.deploy_routing(paths, routing_mode="Source", start_fresh=fresh)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                net.udp_traffic().flow(0, 1, num_packets=1, start_s=0.001,
                                       packet_size_bytes=1472).install()
            self.assertIn(f"largest that fits is {limit - 28}.",
                          messages(caught, "h0 -> h1")[0])
        self.assertIn("largest IP packet that fits is 1472 bytes", run(net))

    def test_slow_link_that_fits_no_packet_warns(self):
        _, caught = self.build(time_slice_duration_us=100, ocs_tor_link_bw_gbps=0.001)
        self.assertEqual(len(messages(caught, "largest that can is 0 bytes")), 1)

    def test_static_topology_warns_about_any_guardband(self):
        for guardband_us, expect in ((0, 0), (1, 1)):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                net = make_net(round_robin(2), nb_node=2, guardband_us=guardband_us)
            self.assertEqual(len(messages(caught, "one time slice")), expect)
            net.stop_network()

    def test_static_topology_is_not_limited_by_the_link_delay(self):
        """Its circuits never change, so a 10 us link is fine with 10 us slices."""
        for circuits, nb_node, expect in ((round_robin(2), 2, 0), (round_robin(4), 4, 1)):
            with self.subTest(nb_node=nb_node):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    net = make_net(circuits, nb_node=nb_node, simulation_stop_s=0.02,
                                   time_slice_duration_us=10, ocs_link_delay_us=10)
                    flow = net.udp_traffic().flow(0, 1, num_packets=5, start_s=0.001,
                                                  interval_s=0.001).install()[0]
                run(net)
                self.assertEqual(len(messages(caught, "no packets will cross")), expect)
                self.assertEqual(flow.stats().rx_packets, 0 if expect else 5)


@skip_if_no_ns3
class ConfigAndCleanupTests(NetTest):

    def test_bad_intervals_and_sizes_are_rejected(self):
        """A zero interval used to hang the run at time 0."""
        for name in ("snapshot_interval_us", "cq_buffer_bytes"):
            for bad in (0, -1, 1.5, True, "8"):
                with self.subTest(name=name, bad=bad):
                    with self.assertRaisesRegex(ValueError, name):
                        make_net(round_robin(4), nb_node=4, **{name: bad})

    def test_bad_durations_are_rejected_before_ns3_aborts(self):
        for name, bad in (("simulation_stop_s", 0), ("simulation_stop_s", -1.0),
                          ("time_slice_duration_us", 0),
                          ("time_slice_duration_us", -5)):
            with self.subTest(name=name, bad=bad):
                with self.assertRaisesRegex(ValueError, name):
                    make_net(round_robin(4), nb_node=4, **{name: bad})

    def test_default_snapshot_interval_is_at_least_a_millisecond(self):
        """One snapshot per 100 us slice made a 0.5 s run take minutes."""
        for slice_us, given, expect in ((100, None, 1_000), (5_000, None, 5_000),
                                        (100, 100, 100)):
            with self.subTest(slice_us=slice_us, given=given):
                kw = {} if given is None else {"snapshot_interval_us": given}
                net = make_net(round_robin(4), nb_node=4,
                               time_slice_duration_us=slice_us, **kw)
                try:
                    self.assertEqual(net._backend._snapshot_interval_us, expect)
                finally:
                    net.stop_network()

    def test_default_buffer_is_64_mb_and_can_be_changed(self):
        net = make_net(round_robin(4), nb_node=4)
        self.assertEqual(net._backend._cq_buffer_bytes, 64_000_000)
        net.stop_network()

    def test_conflicting_circuits_are_an_error(self):
        from openoptics.backends.base import TableEntry
        net = make_net(round_robin(4), nb_node=4)
        peer = int(net._backend._optical_switch.LookupSchedule(0, 0))
        other = next(p for p in range(1, 4) if p != peer)
        entry = TableEntry(table="ocs_schedule", action="ocs_forward",
                           match_keys={"ingress_port": other, "slice_id": 0},
                           action_params={"egress_port": peer})
        with self.assertRaisesRegex(ValueError, "two inputs"):
            net._backend.load_table("ocs", [entry])
        net.stop_network()

    def test_redeploying_with_another_number_of_slices(self):
        from openoptics import OpticalRouting
        static = [(0, 0, 1, 0, 0)]
        two_slices = [(0, -1, -1, 0, 0), (1, 0, 1, 0, 0)]
        for first, second in ((static, two_slices), (two_slices, static)):
            for mode in ("Per-hop", "Source"):
                with self.subTest(first=first, mode=mode):
                    net = make_net(first, nb_node=2, routing_mode=mode)
                    net.deploy_topo(second, start_fresh=True)
                    net.deploy_routing(OpticalRouting.routing_direct(net.get_topo()),
                                       routing_mode=mode)
                    flow = net.udp_traffic().flow(0, 1, num_packets=20, start_s=0.001,
                                                  interval_s=0.0007).install()[0]
                    run(net)
                    self.assertEqual(net._backend.get_drop_reasons(), {})
                    self.assertEqual(flow.stats().rx_packets, 20)

    def test_redeploying_repeats_the_slice_warnings(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            net = make_net([(0, 0, 1, 0, 0)], nb_node=2, time_slice_duration_us=10)
            self.assertEqual(messages(caught, "full-size"), [])
            net.deploy_topo([(1, 0, 1, 0, 0)])
        self.assertEqual(len(messages(caught, "full-size")), 1)
        net.stop_network()

        net = make_net([(1, 0, 1, 0, 0)], nb_node=2, guardband_us=1)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            net.deploy_topo([(0, 0, 1, 0, 0)], start_fresh=True)
        self.assertEqual(len(messages(caught, "one time slice")), 1)
        net.stop_network()

    def test_redeploying_with_another_number_of_slices_removes_old_routes(self):
        for mode in ("Per-hop", "Source"):
            with self.subTest(mode=mode):
                net = make_net([(0, 0, 1, 0, 0)], nb_node=2, routing_mode=mode)
                net.deploy_topo([(1, 0, 1, 0, 0)])
                flow = net.udp_traffic().flow(0, 1, num_packets=5, start_s=0.001,
                                              interval_s=0.001).install()[0]
                run(net)
                self.assertEqual(dict(flow.stats().switch_drops), {"NO_ROUTE": 5})

    def assertRedeployRefused(self, net, error, pattern):
        """Every attempt fails, and the old network carries on as it was."""
        for _ in range(2):
            with self.assertRaisesRegex(error, pattern):
                net.deploy_topo([(0, -1, -1, 0, 0), (1, 0, 1, 0, 0)],
                                start_fresh=True)
            self.assertEqual(net.nb_time_slices, 1)
            self.assertEqual(list(net.get_topo()), [0])
            self.assertTrue(net.get_topo(0).has_edge(0, 1))

    def test_number_of_slices_cannot_change_during_a_run(self):
        for pause_ns in (0, 5_000):     # 0: started, but no time has passed
            with self.subTest(pause_ns=pause_ns):
                net = make_net([(0, 0, 1, 0, 0)], nb_node=2)
                flow = net.udp_traffic().flow(0, 1, num_packets=5, start_s=0.001,
                                              interval_s=0.001).install()[0]
                ns = net._backend._ns
                ns.Simulator.Stop(ns.NanoSeconds(pause_ns))
                ns.Simulator.Run()
                try:
                    self.assertRedeployRefused(net, RuntimeError, r"\(1 -> 2\)")
                finally:
                    run(net)
                self.assertEqual(flow.stats().rx_packets, 5)

    def test_redeploy_refused_by_a_warning_changes_nothing(self):
        net = make_net([(0, 0, 1, 0, 0)], nb_node=2, time_slice_duration_us=10)
        flow = net.udp_traffic().flow(0, 1, num_packets=5, start_s=0.001,
                                      interval_s=0.001, packet_size_bytes=1400).install()[0]
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            self.assertRedeployRefused(net, RuntimeWarning, "full-size")
        self.assertIn("(1 slices)", run(net))
        self.assertEqual(flow.stats().rx_packets, 5)

    def test_an_empty_topology_is_refused_and_changes_nothing(self):
        net = make_net([(0, 0, 1, 0, 0)], nb_node=2)
        with self.assertRaisesRegex(Exception, "No time slices"):
            net.deploy_topo([], start_fresh=True)
        self.assertEqual(net.nb_time_slices, 1)
        self.assertTrue(net.get_topo(0).has_edge(0, 1))
        net.stop_network()

    def test_first_deployment_can_be_retried_after_a_warning(self):
        """ns-3 used to abort the process here: the addresses were taken."""
        from openoptics import Toolbox
        net = Toolbox.BaseNetwork(
            name="t", backend="ns3", nb_node=2, use_webserver=False,
            time_slice_duration_us=10, guardband_us=0, simulation_stop_s=0.02)
        circuits = [(1, 0, 1, 0, 0)]
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            with self.assertRaisesRegex(RuntimeWarning, "full-size"):
                net.deploy_topo(circuits)
        self.assertTrue(net.deploy_topo(circuits, start_fresh=True))
        net.stop_network()

    def test_redeploying_a_stopped_network_is_a_clear_error(self):
        net = make_net([(0, 0, 1, 0, 0)], nb_node=2)
        net.stop_network()
        self.assertRedeployRefused(net, RuntimeError, "not running")

    def test_a_failed_run_does_not_break_the_next_one(self):
        from openoptics.backends.ns3.backend import Ns3Backend
        net = make_net(round_robin(4), nb_node=4)
        net.udp_traffic().flow(0, 1, num_packets=5, interval_s=0.001).install()
        with patch.object(Ns3Backend, "print_report", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                run(net)

        net = make_net(round_robin(4), nb_node=4)
        flow = net.udp_traffic().flow(0, 1, num_packets=5,
                                      interval_s=0.001).install()[0]
        run(net)
        self.assertEqual(flow.stats().rx_packets, 5)
        self.assertEqual(int(net._backend._tor_switches[0].GetIngressFromHostCount()), 5)



@skip_if_no_ns3
class LargeNetworkTests(NetTest):

    def test_slice_255_and_later_are_ordinary_slices(self):
        # 0 and 1 are only connected in slice 255, 2 and 3 only in slice 290.
        circuits = [[ts, 4, 5, 0, 0] for ts in range(300)]
        circuits += [[255, 0, 1, 0, 0], [290, 2, 3, 0, 0]]
        for mode in ("Per-hop", "Source"):
            with self.subTest(mode=mode):
                net = make_net(circuits, nb_node=6, routing_mode=mode,
                               time_slice_duration_us=100, simulation_stop_s=0.07)
                traffic = net.udp_traffic()
                for src, dst in ((0, 1), (2, 3)):
                    traffic.flow(src, dst, num_packets=60, interval_s=0.0005,
                                 packet_size_bytes=64, start_s=0.001)
                flows = traffic.install()
                run(net)
                self.assertEqual([f.stats().rx_packets for f in flows], [60, 60])
                self.assertEqual(net._backend.get_drop_reasons(), {})

    def test_source_routes_over_the_header_limit_are_refused(self):
        from openoptics import OpticalRouting
        chain = [[0, i, i + 1, 1, 0] for i in range(17)]
        net = make_net(chain, nb_node=18, nb_link=2, deploy=False)
        paths = OpticalRouting.routing_earliest(net.get_topo(), 1_000, 0, 3)
        with self.assertRaisesRegex(ValueError, "limit of 16 hops"):
            net.deploy_routing(paths, routing_mode="Source")
        net.deploy_routing(paths, routing_mode="Per-hop")
        flow = net.udp_traffic().flow(0, 17, num_packets=3, interval_s=0.001).install()[0]
        run(net)
        self.assertEqual(flow.stats().rx_packets, 3)

    def test_more_than_256_tors(self):
        # Two hops through ToR 255, then one hop between ToRs above 255.
        from openoptics.TimeFlowTable import Path, Step
        nodes = 260
        circuits = [[0, 0, 255, 0, 0], [0, 255, 259, 1, 0], [0, 256, 257, 0, 0]]
        net = make_net(circuits, nb_node=nodes, nb_link=2, deploy=False)

        def step(node, port, peer):
            return Step(cur_node=node, send_port=port, send_ts=0, send_node=peer)
        net.deploy_routing([
            Path(0, 0, 259, [step(0, 0, 255), step(255, 1, 259)]),
            Path(0, 0, 255, [step(0, 0, 255)]),
            Path(256, 0, 257, [step(256, 0, 257)]),
        ], routing_mode="Source")
        traffic = net.udp_traffic()
        for src, dst in ((0, 259), (0, 255), (256, 257)):
            traffic.flow(src, dst, num_packets=5, interval_s=0.001)
        flows = traffic.install()
        run(net)
        self.assertEqual([f.stats().rx_packets for f in flows], [5, 5, 5])
        addresses = net._backend.get_ip_to_tor()
        self.assertEqual(len(addresses), nodes)
        self.assertEqual((addresses["10.0.255.1"], addresses["10.1.3.1"]), (255, 259))


if __name__ == "__main__":
    unittest.main()
