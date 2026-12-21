# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
#
# ToR switch tests. Each one targets a way the switch can go wrong; see
# docs/design/ns3-switch-architecture.md.
#
# The default rig has 3 slices of 100 us, a 1 Gbps uplink and 1 us of
# propagation. The default packet takes exactly 1000 ns to send, so one slice
# carries 99 of them (100 us - 1 us).

import os
import random
import struct
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import unittest

from tests.ns3_helpers import ns3_available, skip_if_no_ns3
from openoptics.TimeFlowTable import ANY
from tests.ns3_rig import Rig, destroy, probe, wire_ns

PACKET_NS = 1000          # wire_ns(111)
PACKET_BYTES = 111 + 12   # as held in the buffer
PER_SLICE = 99


@skip_if_no_ns3
class SliceClockTests(unittest.TestCase):
    """3 slices of 100 us with 10 us of guardband."""

    def setUp(self):
        self.ns, _ = probe()
        self.clock = self.ns.openoptics.SliceClock()
        self.clock.SetSliceDuration(self.ns.MicroSeconds(100))
        self.clock.SetNumSlices(3)
        self.clock.SetGuardband(self.ns.MicroSeconds(10))

    def t(self, ns):
        return self.ns.NanoSeconds(ns)

    def test_fits_edges_to_the_nanosecond(self):
        fits = lambda k, a, b: bool(self.clock.Fits(k, self.t(a), self.t(b)))
        self.assertTrue(fits(1, 100_000, 190_000))
        self.assertFalse(fits(1, 99_999, 190_000))
        self.assertFalse(fits(1, 100_000, 190_001))

    def test_fitting_another_slice_is_not_enough(self):
        self.assertFalse(bool(self.clock.Fits(1, self.t(200_000), self.t(201_000))))

    def test_slots_wrap_but_slice_numbers_do_not(self):
        k = int(self.clock.IndexAt(self.t(700_000)))
        self.assertEqual(k, 7)
        self.assertEqual(int(self.clock.Slot(k)), 1)
        # Slot 1 of the first cycle is not slot 1 of the third.
        self.assertFalse(bool(self.clock.Fits(1, self.t(700_000), self.t(701_000))))

    def test_arrival_slot_moves_on_when_nothing_can_be_launched(self):
        slot = lambda ns: int(self.clock.ArrivalSlot(self.t(ns), self.t(1_000)))
        self.assertEqual(slot(0), 0)
        self.assertEqual(slot(88_999), 0)
        self.assertEqual(slot(89_000), 1)   # + 1 us propagation = dark
        self.assertEqual(slot(289_000), 0)  # wraps

    def test_static_topology_without_guardband_never_closes(self):
        self.clock.SetNumSlices(1)
        self.assertTrue(bool(self.clock.IsGated()))
        self.clock.SetGuardband(self.t(0))
        self.assertFalse(bool(self.clock.IsGated()))
        self.assertTrue(bool(self.clock.Fits(0, self.t(99_000), self.t(500_000))))


@skip_if_no_ns3
class SharedBufferTests(unittest.TestCase):

    def make(self, capacity, ports):
        ns, _ = probe()
        buf = ns.openoptics.SharedBuffer()
        buf.SetCapacity(capacity)
        for _ in range(ports):
            buf.AddPort()
        return buf

    def test_one_port_may_use_everything_but_the_other_guarantees(self):
        buf = self.make(100_000, 3)
        self.assertTrue(buf.Reserve(0, 100_000 - 2 * 4096))
        self.assertFalse(buf.Reserve(0, 1))
        for port in (1, 2):
            self.assertTrue(buf.Reserve(port, 4096))
            self.assertFalse(buf.Reserve(port, 1))
        self.assertEqual(int(buf.Used()), 100_000)

    def test_released_bytes_can_be_used_again(self):
        buf = self.make(100_000, 1)
        self.assertTrue(buf.Reserve(0, 100_000))
        self.assertFalse(buf.Reserve(0, 500))
        buf.Release(0, 500)
        self.assertTrue(buf.Reserve(0, 500))
        self.assertEqual(int(buf.Peak()), 100_000)

    def test_never_exceeds_its_capacity(self):
        for capacity in (10, 5_000, 20_000, 100_000):
            buf, held, rng = self.make(capacity, 4), [], random.Random(capacity)
            for _ in range(3_000):
                if held and rng.random() < 0.4:
                    buf.Release(*held.pop(rng.randrange(len(held))))
                else:
                    item = (rng.randrange(4), rng.randint(1, 3_000))
                    if buf.Reserve(*item):
                        held.append(item)
                self.assertEqual(int(buf.Used()), sum(b for _, b in held))
                self.assertLessEqual(int(buf.Used()), capacity)


class RigTest(unittest.TestCase):
    def tearDown(self):
        destroy()

    def assertBooksBalance(self, rig):
        """Everything that came in is accounted for, once."""
        tor = rig.tor
        self.assertEqual(
            int(tor.GetIngressFromHostCount()) + int(tor.GetIngressFromUplinkCount()),
            int(tor.GetForwardedCount()) + int(tor.GetDeliveredToHostCount())
            + int(tor.GetDropCount()) + int(tor.GetTotalQueueDepth()),
        )


@skip_if_no_ns3
class SendingTests(RigTest):

    def test_backlog_of_three_slices_is_sent_in_order_over_three_cycles(self):
        rig = Rig()
        rig.route(dst=1, send_slot=1)
        sent = [rig.feed(i + 1, dst=1) for i in range(2 * PER_SLICE + 50)]
        rig.run_until(1_000_000)

        got = rig.out[0]
        self.assertEqual([s.uid for s in got], sent)
        # Cycles start at 100, 400 and 700 us. The last bit arrives 1 us of
        # propagation after it was sent.
        expected = [start + 1_000 + (i + 1) * PACKET_NS
                    for start, n in ((100_000, PER_SLICE), (400_000, PER_SLICE),
                                     (700_000, 50))
                    for i in range(n)]
        self.assertEqual([s.ns for s in got], expected)
        self.assertEqual(int(rig.tor.GetDropCount()), 0)
        self.assertEqual(int(rig.tor.GetTotalQueueBytes()), 0)
        self.assertEqual(int(rig.tor.GetHeldCount()), (PER_SLICE + 50) + 50)

    def test_packet_for_the_current_slice_is_sent_at_once(self):
        rig = Rig()
        rig.route(dst=1, send_slot=0)
        rig.feed(50_000, dst=1)
        rig.run_until(99_000)
        self.assertEqual([s.ns for s in rig.out[0]], [50_000 + PACKET_NS + 1_000])

    def test_packet_never_leaves_before_its_slice(self):
        rig = Rig()
        rig.route(dst=1, send_slot=2)
        rig.feed(10, dst=1)
        rig.run_until(200_000 + PACKET_NS + 999)
        self.assertEqual(rig.out[0], [])
        self.assertEqual(int(rig.tor.GetQueueDepth(2)), 0)  # on the wire
        rig.run_until(200_000 + PACKET_NS + 1_000)
        self.assertEqual(len(rig.out[0]), 1)

    def test_small_packet_does_not_pass_a_head_that_does_not_fit(self):
        rig = Rig()
        rig.route(dst=1, send_slot=0)
        # 5 us are left at the switch: enough for the small one only.
        big = rig.feed(94_000, dst=1, payload=1236)
        small = rig.feed(94_001, dst=1, payload=111)
        rig.run_until(400_000)
        got = rig.out[0]
        self.assertEqual([s.uid for s in got], [big, small])
        self.assertEqual(got[0].ns, 300_000 + wire_ns(1236) + 1_000)

    def test_packet_that_can_never_fit_does_not_block_the_queue(self):
        rig = Rig(slice_us=10)     # budget 9 us = 1125 bytes on the wire
        rig.route(dst=1, send_slot=1)
        biggest = rig.feed(1, dst=1, payload=1125 - 14)
        rig.feed(2, dst=1, payload=1125 - 13)
        small = rig.feed(3, dst=1)
        rig.run_until(100_000)
        self.assertEqual([s.uid for s in rig.out[0]], [biggest, small])
        self.assertEqual(rig.drops(), {"TOO_BIG_FOR_SLICE": 1})

    def test_refused_send_is_counted_once_and_the_next_packet_goes_out(self):
        rig = Rig()
        rig.route(dst=1, send_slot=0)
        device = rig.uplink_devs[0]
        rig.t.SetQueueLimitAt(device, "1B", 10_000)  # ns-3 ignores "0p"
        rig.feed(20_000, dst=1)
        rig.t.SetQueueLimitAt(device, "100p", 30_000)
        good = rig.feed(40_000, dst=1)
        rig.run_until(90_000)
        self.assertEqual(rig.drops(), {"SEND_FAILED": 1})
        self.assertEqual([s.uid for s in rig.out[0]], [good])
        self.assertEqual(int(rig.tor.GetForwardedCount()), 1)
        self.assertEqual(int(rig.tor.GetTotalQueueBytes()), 0)

    def test_uplinks_send_in_parallel(self):
        rig = Rig(uplinks=2)
        rig.route(dst=1, send_slot=1, port=0)
        rig.route(dst=2, send_slot=1, port=1)
        sent = {1: [], 2: []}
        for i in range(PER_SLICE):
            for dst in (1, 2):
                sent[dst].append(rig.feed(2 * i + dst, dst=dst))
        rig.run_until(200_001)
        for port, dst in ((0, 1), (1, 2)):
            self.assertEqual([s.uid for s in rig.out[port]], sent[dst])

    def test_static_topology_keeps_the_link_fully_busy(self):
        rig = Rig(slices=1)
        rig.route(dst=1, send_slot=0)
        for i in range(500):
            rig.feed(i + 1, dst=1)
        rig.run_until(1_000_000)
        times = [s.ns for s in rig.out[0]]
        self.assertEqual(times, [1 + 1_000 + (i + 1) * PACKET_NS for i in range(500)])
        self.assertEqual(int(rig.tor.GetHeldCount()), 0)

    def test_random_traffic_is_never_lost_duplicated_or_misdelivered(self):
        for seed in range(8):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                rig = Rig(uplinks=2, guardband_us=10, host_bps=200_000_000,
                          buffer_bytes=rng.choice([30_000, 200_000]))
                rig.tor.AddArriveAtDst(0, 0)
                port = {}
                for dst in range(1, 7):
                    port[dst] = rng.randrange(2)
                    for a in range(3):
                        rig.route(dst, rng.randrange(3), port[dst], arrival=a)
                fed = {}
                for _ in range(1_500):
                    dst = rng.randrange(8)      # 7 has no route
                    uid = rig.feed(rng.randrange(1, 600_000), dst,
                                   payload=rng.randint(40, 1_400),
                                   last=rng.random() < 0.5)
                    fed[uid] = dst
                for stop in (150_000, 333_333, 600_000, 900_000):
                    rig.run_until(stop)
                    self.assertBooksBalance(rig)

                # Let every queue empty, so each packet has arrived or is in a
                # drop count.
                rig.run_until(40_000_000)
                self.assertEqual(int(rig.tor.GetTotalQueueDepth()), 0)
                self.assertEqual(int(rig.tor.GetTotalQueueBytes()), 0)
                seen = [(s.uid, 0) for s in rig.host]
                seen += [(s.uid, s.dst) for p in (0, 1) for s in rig.out[p]]
                self.assertEqual(len(seen), len({u for u, _ in seen}), "duplicates")
                for uid, dst in seen:
                    self.assertEqual(fed[uid], dst)
                for p in (0, 1):
                    self.assertTrue(all(port[s.dst] == p for s in rig.out[p]))
                self.assertEqual(len(seen) + int(rig.tor.GetDropCount()), len(fed))
                self.assertEqual(rig.drops()["NO_ROUTE"],
                                 sum(1 for d in fed.values() if d == 7))
                destroy()


@skip_if_no_ns3
class BufferingTests(RigTest):

    # The rig has 3 output ports (host, uplink, feeder), so a queue on the
    # uplink can use everything except 2 * 4096 bytes.
    SPARE = 2 * 4096

    def test_exactly_the_packets_that_do_not_fit_are_dropped(self):
        room = 200
        rig = Rig(buffer_bytes=self.SPARE + room * PACKET_BYTES)
        rig.route(dst=1, send_slot=2)
        sent = [rig.feed(i + 1, dst=1) for i in range(room + 3)]
        rig.run_until(1_000)
        self.assertEqual(rig.drops(), {"BUFFER_FULL": 3})
        self.assertEqual(int(rig.tor.GetTotalQueueBytes()), room * PACKET_BYTES)
        rig.run_until(1_000_000)
        self.assertEqual([s.uid for s in rig.out[0]], sent[:room])
        self.assertEqual(int(rig.tor.GetPeakQueueBytes()), room * PACKET_BYTES)

    def test_slices_and_uplinks_share_one_limit(self):
        rig = Rig(uplinks=2, buffer_bytes=100_000)   # 4 ports
        rig.route(dst=1, send_slot=1, port=0)
        rig.route(dst=2, send_slot=2, port=0)
        rig.route(dst=3, send_slot=2, port=1)
        n = 3 * 400
        for i in range(n):
            rig.feed(i + 1, dst=1 + i % 3)
        rig.run_until(50_000)
        used = int(rig.tor.GetTotalQueueBytes())
        # Ports host and feeder keep their 4096; the uplinks fill the rest.
        self.assertGreater(used, 100_000 - self.SPARE - PACKET_BYTES)
        self.assertLessEqual(used, 100_000 - self.SPARE)
        self.assertEqual(rig.drops(), {"BUFFER_FULL": n - used // PACKET_BYTES})

    def test_a_packet_keeps_its_space_until_its_last_bit_is_sent(self):
        rig = Rig()
        rig.route(dst=1, send_slot=0)
        rig.feed(5_000, dst=1)
        rig.run_until(5_000 + PACKET_NS - 1)
        self.assertEqual(int(rig.tor.GetTotalQueueBytes()), PACKET_BYTES)
        rig.run_until(5_000 + PACKET_NS + 1)
        self.assertEqual(int(rig.tor.GetTotalQueueBytes()), 0)

    def test_space_is_free_the_moment_the_last_bit_is_sent(self):
        """Room for one packet; the second arrives as the first finishes."""
        for last in (False, True):
            with self.subTest(last=last):
                rig = Rig(slices=1, buffer_bytes=200)
                rig.route(dst=1, send_slot=0)
                sent = [rig.feed(5_000, dst=1),
                        rig.feed(5_000 + PACKET_NS, dst=1, last=last)]
                rig.run_until(50_000)
                self.assertEqual(rig.drops(), {})
                self.assertEqual([s.uid for s in rig.out[0]], sent)
                destroy()

    def test_full_uplink_queue_does_not_stop_the_host_port(self):
        rig = Rig(buffer_bytes=50_000)
        rig.tor.AddArriveAtDst(0, 0)
        rig.route(dst=1, send_slot=2)
        for i in range(600):
            rig.feed(i + 1, dst=1)
        local = [rig.feed(10_000 + 1_000 * i, dst=0) for i in range(20)]
        rig.run_until(60_000)
        self.assertGreater(rig.drops()["BUFFER_FULL"], 0)
        self.assertEqual([s.uid for s in rig.host], local)

    def test_slow_host_link_queues_and_counts_every_packet(self):
        """Two uplinks' worth of traffic into one slower host."""
        rig = Rig(host_bps=100_000_000)
        rig.tor.AddArriveAtDst(0, 0)
        sent = [rig.feed(1 + 500 * i, dst=0) for i in range(1_000)]
        rig.run_until(600_000)
        self.assertGreater(int(rig.tor.GetTotalQueueDepth()), 900)
        rig.run_until(20_000_000)
        self.assertEqual([s.uid for s in rig.host], sent)
        self.assertEqual(int(rig.tor.GetDeliveredToHostCount()), 1_000)
        self.assertEqual(int(rig.tor.GetDropCount()), 0)

        destroy()
        rig = Rig(host_bps=100_000_000, buffer_bytes=30_000)
        rig.tor.AddArriveAtDst(0, 0)
        for i in range(1_000):
            rig.feed(1 + 500 * i, dst=0)
        rig.run_until(20_000_000)
        self.assertGreater(len(rig.host), 0)
        self.assertEqual(rig.drops(), {"BUFFER_FULL": 1_000 - len(rig.host)})


@skip_if_no_ns3
class RoutingTests(RigTest):

    def test_unknown_destination_is_dropped_with_its_reason(self):
        rig = Rig()
        rig.feed(1, dst=9)
        rig.run_until(1_000)
        self.assertEqual(rig.drops(), {"NO_ROUTE": 1})

    def test_arrival_in_the_guardband_uses_the_next_slices_entry(self):
        rig = Rig(guardband_us=10, uplinks=2)
        rig.route(dst=1, send_slot=2, port=0, arrival=0)
        rig.route(dst=1, send_slot=2, port=1, arrival=1)
        early = rig.feed(88_999, dst=1)
        late = rig.feed(89_000, dst=1)     # + 1 us propagation is dark
        rig.run_until(300_000)
        self.assertEqual([s.uid for s in rig.out[0]], [early])
        self.assertEqual([s.uid for s in rig.out[1]], [late])

    def test_missing_entry_falls_through_to_the_next_slice_that_has_one(self):
        rig = Rig(uplinks=2)
        rig.route(dst=1, send_slot=2, port=0, arrival=1)
        rig.route(dst=1, send_slot=2, port=1, arrival=2)
        rig.feed(1, dst=1)
        rig.run_until(300_000)
        self.assertEqual([len(p) for p in rig.out], [1, 0])
        self.assertEqual(rig.out[0][0].ns, 200_000 + PACKET_NS + 1_000)

    def test_port_that_does_not_exist_is_a_bad_route(self):
        rig = Rig()
        rig.route(dst=1, send_slot=0, port=7)
        rig.route(dst=2, send_slot=7, port=0)
        rig.feed(1, dst=1)
        rig.feed(2, dst=2)
        rig.run_until(1_000)
        self.assertEqual(rig.drops(), {"BAD_ROUTE": 2})

    # -- source routing --

    def sr_packet(self, dst, hops, idx=0, payload=b"x" * 100, claim=None):
        """An on-wire source-routed packet, built by hand."""
        head = struct.pack(">B3xII", 1, dst, 0)
        n = len(hops) if claim is None else claim
        return (head + bytes([n, idx])
                + b"".join(struct.pack(">III", *h) for h in hops) + payload)

    def test_late_second_hop_waits_for_its_planned_slice(self):
        """Per-hop routing would use the arrival slice's entry instead."""
        rig = Rig(uplinks=2)
        rig.route(dst=1, send_slot=1, port=1)
        # Planned for slice 0, but it arrives in slice 1.
        rig.feed_raw(100_500, self.sr_packet(1, [(0, 0, 0)]))
        per_hop = rig.feed(100_600, dst=1)
        rig.run_until(310_000)
        self.assertEqual([s.uid for s in rig.out[1]], [per_hop])
        self.assertEqual(rig.out[1][0].ns, 100_600 + PACKET_NS + 1_000)
        self.assertEqual(len(rig.out[0]), 1)
        self.assertGreater(rig.out[0][0].ns, 300_000)

    def test_truncated_source_route_is_dropped(self):
        rig = Rig()
        full = self.sr_packet(1, [(0, 0, 0)] * 3, payload=b"")
        for i, cut in enumerate((1, 11, 12, 13, 14, len(full) - 1)):
            rig.feed_raw(1 + i, full[:cut])
        rig.feed_raw(50, self.sr_packet(1, [], claim=255))   # over the cap
        rig.run_until(50_000)
        self.assertEqual(rig.drops(), {"BAD_HEADER": 7})
        rig.feed_raw(1_000, full)
        rig.run_until(90_000)
        self.assertEqual(len(rig.out[0]), 1)

    def test_source_route_that_ends_elsewhere_is_dropped(self):
        rig = Rig(tor_id=0)
        rig.tor.AddArriveAtDst(0, 0)
        rig.feed_raw(1, self.sr_packet(5, [(0, 0, 0)], idx=1))
        rig.feed_raw(2, self.sr_packet(0, [(0, 0, 0)], idx=1))
        rig.run_until(50_000)
        self.assertEqual(rig.drops(), {"NOT_LOCAL": 1})
        self.assertEqual(len(rig.host), 1)

    def test_node_check_is_skipped_for_any_but_not_for_tor_255(self):
        rig = Rig(tor_id=0)
        rig.tor.SetVerifySrCurNode(True)
        for i, cur_node in enumerate((ANY, ANY, 255)):
            rig.feed_raw(1 + i, self.sr_packet(1, [(cur_node, 0, 0)]))
        rig.run_until(50_000)
        self.assertEqual(len(rig.out[0]), 2)
        self.assertEqual(rig.drops(), {"WRONG_NODE": 1})

    def test_source_routed_packet_stops_at_its_destination(self):
        """A random first hop can land on the destination with hops left."""
        rig = Rig(tor_id=0)
        rig.tor.AddArriveAtDst(0, 0)
        rig.feed_raw(1, self.sr_packet(0, [(ANY, ANY, ANY), (ANY, ANY, 0)], idx=1))
        rig.run_until(50_000)
        self.assertEqual(rig.drops(), {})
        self.assertEqual(len(rig.host), 1)

    def test_random_hop_picks_among_all_uplinks_lit_or_not(self):
        """Uplink 1 is dark in slice 0, yet gets its share; those packets wait
        for its circuit. The rig's feeder uplink never has one."""
        rig = Rig(uplinks=3, slice_us=1_000, slices=2)
        rig.tor.AddCalPortSliceToNode(4, 0, 0, 0)
        rig.tor.AddCalPortSliceToNode(5, 0, 2, 0)
        rig.tor.AddCalPortSliceToNode(6, 0, 1, 1)
        rig.tor.AddCalPortSliceToNode(6, 1, 1, 1)
        for i in range(400):
            rig.feed_raw(1 + i, self.sr_packet(1, [(ANY, ANY, ANY)]))
        rig.run_until(999_000)
        self.assertEqual(len(rig.out[1]), 0)
        rig.run_until(1_999_000)
        counts = [len(p) for p in rig.out]
        no_route = rig.drops().get("NO_ROUTE", 0)
        self.assertEqual(rig.drops(), {"NO_ROUTE": no_route})
        self.assertEqual(sum(counts) + no_route, 400)
        self.assertGreater(min(*counts, no_route), 60)
        self.assertLess(max(s.ns for s in rig.out[0] + rig.out[2]), 1_000_000)
        self.assertGreater(min(s.ns for s in rig.out[1]), 1_000_000)

    def test_random_hop_follows_changes_to_the_circuits(self):
        rig = Rig(uplinks=3, slice_us=1_000)

        def uplinks_used(at_ns):
            before = [len(p) for p in rig.out]
            for i in range(50):
                rig.feed_raw(at_ns - int(rig.ns.Simulator.Now().GetNanoSeconds()) + i,
                             self.sr_packet(1, [(ANY, ANY, ANY)]))
            rig.run_until(at_ns + 200_000)
            return [i for i, p in enumerate(rig.out) if len(p) > before[i]]

        rig.tor.AddCalPortSliceToNode(4, 0, 0, 0)
        self.assertEqual(uplinks_used(1_000), [0])
        rig.tor.AddCalPortSliceToNode(5, 0, 2, 0)
        self.assertEqual(uplinks_used(300_000), [0, 2])
        rig.tor.ClearCalPortSliceToNode()
        self.assertEqual(uplinks_used(600_000), [])
        sent = sum(len(p) for p in rig.out)
        self.assertEqual(rig.drops(), {"NO_ROUTE": 150 - sent})

    def test_random_hop_draws_the_same_uplinks_in_every_run(self):
        def run(tor_id):
            rig = Rig(uplinks=3, slice_us=1_000, slices=1, tor_id=tor_id)
            for port in range(3):
                rig.tor.AddCalPortSliceToNode(4 + port, 0, port, 0)
            for i in range(60):
                rig.feed_raw(1 + i, self.sr_packet(1, [(ANY, ANY, ANY)]))
            rig.run_until(900_000)
            order = sorted((s.ns, port) for port, seen in enumerate(rig.out) for s in seen)
            destroy()
            return [port for _, port in order]

        self.assertEqual(run(0), run(0))
        self.assertNotEqual(run(0), run(1))

    # -- admission control --

    def test_late_packet_waits_or_is_rerouted(self):
        """Slice 0 is dark from 90 us. A packet needs its wire time + 1 us, so
        one arriving 1 ns after ``latest`` cannot finish in slice 0."""
        latest = 90_000 - 1_000 - PACKET_NS
        next_slice, next_cycle = 100_000, 300_000
        own_route = [0, 1, 2]      # arrival slot -> send slot
        for admission, routes, at, sent_at in (
                (False, own_route, latest, latest),
                (True, own_route, latest, latest),
                (False, own_route, latest + 1, next_cycle),
                (True, own_route, latest + 1, next_slice),
                (True, [0], latest + 1, next_cycle),          # no other route
                (True, [0, 0, 0], latest + 1, next_cycle)):   # same slot only
            with self.subTest(admission=admission, routes=routes, at=at):
                rig = Rig(guardband_us=10, admission=admission)
                for arrival, slot in enumerate(routes):
                    rig.route(dst=1, send_slot=slot, arrival=arrival)
                rig.feed(at, dst=1)
                rig.run_until(600_000)
                self.assertEqual([s.ns for s in rig.out[0]],
                                 [sent_at + PACKET_NS + 1_000])
                destroy()

    def test_admission_moves_overflow_to_a_later_slice(self):
        rig = Rig(admission=True, uplinks=2)
        rig.route(dst=1, send_slot=1, port=0, arrival=0)
        rig.route(dst=1, send_slot=2, port=1, arrival=1)
        for i in range(PER_SLICE + 5):
            rig.feed(i + 1, dst=1)
        rig.run_until(50_000)
        self.assertEqual(int(rig.tor.GetQueueDepth(1)), PER_SLICE)
        self.assertEqual(int(rig.tor.GetQueueDepth(2)), 5)

    def test_admission_holds_packets_when_every_slice_is_full(self):
        rig = Rig(admission=True, uplinks=2)
        rig.route(dst=1, send_slot=1, port=0, arrival=0)
        rig.route(dst=1, send_slot=2, port=1, arrival=1)
        sent = [rig.feed(i + 1, dst=1) for i in range(2 * PER_SLICE + 7)]
        rig.run_until(50_000)
        self.assertEqual(int(rig.tor.GetQueueDepth(1)), PER_SLICE + 7)
        self.assertEqual(int(rig.tor.GetQueueDepth(2)), PER_SLICE)
        rig.run_until(600_000)
        self.assertEqual(sorted(s.uid for p in rig.out for s in p), sorted(sent))

    def test_admission_looks_at_each_uplink_separately(self):
        rig = Rig(admission=True, uplinks=2)
        rig.route(dst=1, send_slot=1, port=0, arrival=0)
        rig.route(dst=2, send_slot=1, port=1, arrival=0)
        rig.route(dst=2, send_slot=2, port=1, arrival=1)
        for i in range(PER_SLICE):
            rig.feed(i + 1, dst=1)
        rig.feed(500, dst=2)
        rig.run_until(50_000)
        self.assertEqual(int(rig.tor.GetQueueDepth(2)), 0)

    def test_admission_counts_what_is_left_of_the_current_slice(self):
        rig = Rig(admission=True, uplinks=2)
        rig.route(dst=1, send_slot=0, port=0, arrival=0)
        rig.route(dst=1, send_slot=2, port=1, arrival=1)
        for i in range(10):
            rig.feed(90_000 + i, dst=1)      # 9 us left: room for 9
        rig.run_until(99_999)
        self.assertEqual(int(rig.tor.GetQueueDepth(2)), 1)
        self.assertEqual(int(rig.tor.GetQueueDepth(0)), 0)


@skip_if_no_ns3
class TorGeneratedTableTests(unittest.TestCase):
    """ToR tests that drive the real utils.py per-hop table output."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    def test_load_generated_per_hop_routing(self):
        """tor0's per_hop table after deploy_routing should have one entry per
        (dst, arrival_ts) reachable in a round-robin/direct setup."""
        from unittest.mock import patch
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        nb_node = 4
        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="tor_gen_test", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000, guardband_ms=0,
                use_webserver=False,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))
            paths = OpticalRouting.routing_direct(net.get_topo())
            net.deploy_routing(paths, routing_mode="Per-hop")

        # round_robin(4) has 3 time slices; tor0 has 3 destinations
        # (1, 2, 3) × 3 arrival slices = 9 per-hop entries.
        self.assertEqual(backend._tor_switches[0].GetPerHopEntryCount(), 9)
        # ip_to_dst has one entry per host (nb_node).
        self.assertEqual(
            backend._tor_switches[0].GetIpToDstEntryCount(), nb_node
        )
        # arrive_at_dst: one entry per ToR (its own tor_id).
        self.assertEqual(
            backend._tor_switches[0].GetArriveAtDstEntryCount(), 1
        )

        backend.stop()
        backend.cleanup()


if __name__ == "__main__":
    unittest.main()
