# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
#
# ToR and optical switch together: do they agree, to the nanosecond, on what
# fits in a slice? If not, packets are lost or leave through the wrong circuit.

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import unittest

from tests.ns3_helpers import skip_if_no_ns3
from tests.ns3_rig import Rig, destroy, probe, wire_ns


@skip_if_no_ns3
class TorToOpticalSwitchTests(unittest.TestCase):

    def tearDown(self):
        destroy()

    def test_packets_around_every_slice_edge_take_the_right_circuit(self):
        """Destination 10 + s is queued for slice s. Whatever its arrival time
        and the order of simultaneous events, it must leave on circuit s, at the
        first opening it fits in."""
        wire, prop, slice_ns = wire_ns(111), 1_000, 100_000

        def expected_ns(arrivals, s, guard_ns):
            times, free = [], 0
            for arrival in arrivals:
                ready = max(arrival, free)
                k = ready // slice_ns
                while (k % 3 != s or max(ready, k * slice_ns) + wire + prop
                       > (k + 1) * slice_ns - guard_ns):
                    k += 1
                free = max(ready, k * slice_ns) + wire
                times.append(free + prop)
            return times

        for guardband_us in (0, 10):
            # Around the end of the light window, and the start of the next slice.
            guard_ns = guardband_us * 1_000
            for offset in sorted({-2_001, -2_000, -1_999, -1, 0, 1,
                                  guard_ns - 1, guard_ns, guard_ns + 1}):
                for order in ({"first": True}, {}, {"last": True}):
                    with self.subTest(guardband_us=guardband_us, offset=offset,
                                      order=order):
                        rig = Rig(optical=True, guardband_us=guardband_us)
                        for s in range(3):
                            rig.route(dst=10 + s, send_slot=s)
                        edges = [k * 100_000 - guardband_us * 1_000
                                 for k in range(1, 7)]
                        for i, edge in enumerate(edges):
                            for s in range(3):
                                rig.feed(edge + offset, dst=10 + s, **order)
                        rig.run_until(1_200_000)
                        drops, circuit = int(rig.ocs.GetDropCount()), rig.circuit
                        destroy()
                        self.assertEqual(drops, 0)
                        arrivals = [edge + offset for edge in edges]
                        for s in range(3):
                            self.assertEqual([p.dst for p in circuit[s]],
                                             [10 + s] * len(edges))
                            self.assertEqual(
                                [p.ns for p in circuit[s]],
                                expected_ns(arrivals, s, guardband_us * 1_000))

    def test_sweep_across_the_edge_in_1_ns_steps(self):
        """Slice 0 closes at 100 us. A packet needs wire time + 1 us."""
        wire = wire_ns(111)
        latest = 100_000 - 1_000 - wire
        for t in range(latest - 20, latest + 21):
            rig = Rig(optical=True)
            rig.route(dst=1, send_slot=0)
            rig.feed(t, dst=1)
            rig.run_until(250_000)
            on_time = t <= latest
            self.assertEqual(len(rig.circuit[0]), int(on_time), f"t={t}")
            self.assertEqual(int(rig.tor.GetQueueDepth(0)), int(not on_time), f"t={t}")
            self.assertEqual(int(rig.ocs.GetDropCount()), 0, f"t={t}")
            destroy()

    def test_saturated_slices_lose_nothing_and_waste_less_than_one_packet(self):
        wire = wire_ns(64)
        for guardband_us in (0, 10):
            with self.subTest(guardband_us=guardband_us):
                rig = Rig(optical=True, guardband_us=guardband_us)
                rig.route(dst=1, send_slot=1)
                n = 3_000
                for i in range(n):
                    rig.feed(i + 1, dst=1, payload=64)
                rig.run_until(700_000)       # two openings of slice 1
                per_slice = (100_000 - guardband_us * 1_000 - 1_000) // wire
                self.assertEqual(len(rig.circuit[1]), 2 * per_slice)
                self.assertEqual(len(rig.circuit[0]) + len(rig.circuit[2]), 0)
                self.assertEqual(int(rig.ocs.GetDropCount()), 0)
                destroy()

    def test_delay_is_one_transmission_plus_propagation(self):
        rig = Rig(optical=True, prop_us=3)
        rig.route(dst=1, send_slot=0)
        for at, payload in ((1_000, 64), (20_000, 1486)):
            rig.feed(at, dst=1, payload=payload)
        rig.run_until(100_000 - 1)
        # The far fibre has no delay here: transmitted once, passed through.
        self.assertEqual(
            [s.ns for s in rig.circuit[0]],
            [1_000 + wire_ns(64) + 3_000, 20_000 + wire_ns(1486) + 3_000]
        )


@skip_if_no_ns3
class OpticalSwitchTimingTests(unittest.TestCase):
    """A sender wired straight to the switch, so it can send at bad times."""

    WIRE = 1_000  # 123 bytes + PPP at 1 Gbps

    def setUp(self):
        self.ns, self.t = ns, t = probe()
        self.ocs = ns.CreateObject["ns3::openoptics::OpticalSwitch"]()
        node = ns.CreateObject["ns3::Node"]()
        node.AggregateObject(self.ocs)
        self.ocs.SetSliceDurationUs(100)
        self.ocs.SetNumSlices(3)
        self.ocs.SetGuardbandUs(10)
        self.nodes, self.peers, self.recorders = [node], [], []
        p2p = ns.PointToPointHelper()
        p2p.SetDeviceAttribute("DataRate", ns.StringValue("1Gbps"))
        p2p.SetChannelAttribute("Delay", ns.TimeValue(ns.MicroSeconds(1)))
        for _ in range(3):
            peer = ns.CreateObject["ns3::Node"]()
            devs = p2p.Install(node, peer)
            self.ocs.AddPort(devs.Get(0))
            self.nodes.append(peer)
            self.peers.append(devs.Get(1))
            self.recorders.append(t.Recorder(devs.Get(1), False))
        self.assertTrue(self.ocs.AddScheduleEntry(0, 0, 1))
        self.assertTrue(self.ocs.AddScheduleEntry(0, 1, 2))

    def tearDown(self):
        destroy()

    def send_first_bit_at(self, ns_at_switch):
        pkt = self.ns.Create["ns3::Packet"](123)
        self.t.SendAt(self.peers[0], pkt, ns_at_switch - 1_000, False)

    def result(self):
        ns = self.ns
        ns.Simulator.Stop(ns.MilliSeconds(1))
        ns.Simulator.Run()
        return ([len(r.seen) for r in self.recorders],
                int(self.ocs.GetDrops("DARK")), int(self.ocs.GetDrops("NO_CIRCUIT")))

    def test_last_packet_that_fits(self):
        self.send_first_bit_at(90_000 - self.WIRE)
        self.assertEqual(self.result(), ([0, 1, 0], 0, 0))

    def test_last_bit_one_nanosecond_into_the_guardband(self):
        self.send_first_bit_at(90_001 - self.WIRE)
        self.assertEqual(self.result(), ([0, 0, 0], 1, 0))

    def test_first_bit_in_the_guardband_last_bit_in_the_next_slice(self):
        """Judging by the last bit alone would pass it on slice 1's circuit."""
        self.send_first_bit_at(99_999)
        self.assertEqual(self.result(), ([0, 0, 0], 1, 0))

    def test_first_bit_at_the_start_of_a_slice(self):
        self.send_first_bit_at(100_000)
        self.assertEqual(self.result(), ([0, 0, 1], 0, 0))

    def test_no_circuit(self):
        self.send_first_bit_at(200_000)
        self.assertEqual(self.result(), ([0, 0, 0], 0, 1))

    def test_one_output_cannot_serve_two_inputs_in_a_slice(self):
        self.assertFalse(self.ocs.AddScheduleEntry(2, 0, 1))
        self.assertEqual(int(self.ocs.LookupSchedule(0, 0)), 1)
        self.assertTrue(self.ocs.AddScheduleEntry(2, 2, 1))   # another slice
        self.assertTrue(self.ocs.AddScheduleEntry(0, 0, 2))   # input 0 moves
        self.assertTrue(self.ocs.AddScheduleEntry(2, 0, 1))   # output 1 is free


if __name__ == "__main__":
    unittest.main()
