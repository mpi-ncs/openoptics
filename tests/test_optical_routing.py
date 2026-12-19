# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# This software is licensed for non-commercial scientific research purposes only.
# License text: Creative Commons NC BY SA 4.0
#
# Tests for openoptics/OpticalRouting.py

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import networkx as nx
from openoptics import OpticalTopo, OpticalRouting
from openoptics.TimeFlowTable import ANY, Path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_slice_to_topo(nb_node, circuits):
    """Build a slice_to_topo dict from a list of circuits without BaseNetwork."""
    slice_to_topo = {}
    for ts, n1, n2, p1, p2 in circuits:
        if ts not in slice_to_topo:
            g = nx.DiGraph()
            g.add_nodes_from(range(nb_node))
            slice_to_topo[ts] = g
        if n1 == -1:  # guardband slice: no circuits
            continue
        slice_to_topo[ts].add_edge(n1, n2, port1=p1, port2=p2)
        slice_to_topo[ts].add_edge(n2, n1, port1=p2, port2=p1)
    return slice_to_topo


def _rr_topo(nb_node=4, guardband=False):
    circuits = OpticalTopo.round_robin(nb_node=nb_node, guardband=guardband)
    return _build_slice_to_topo(nb_node, circuits)


# ---------------------------------------------------------------------------
# find_send_port
# ---------------------------------------------------------------------------

class TestFindSendPort(unittest.TestCase):

    def setUp(self):
        g = nx.DiGraph()
        g.add_edge(0, 1, port1=2)
        g.add_edge(1, 0, port1=3)
        self.topo = g

    def test_existing_edge_returns_port(self):
        self.assertEqual(OpticalRouting.find_send_port(self.topo, 0, 1), 2)

    def test_reverse_edge_returns_correct_port(self):
        self.assertEqual(OpticalRouting.find_send_port(self.topo, 1, 0), 3)

    def test_missing_edge_returns_none(self):
        self.assertIsNone(OpticalRouting.find_send_port(self.topo, 0, 5))


# ---------------------------------------------------------------------------
# find_direct_path
# ---------------------------------------------------------------------------

class TestFindDirectPath(unittest.TestCase):

    def setUp(self):
        self.slice_to_topo = _rr_topo(nb_node=4)

    def test_same_src_dst_returns_empty(self):
        paths = OpticalRouting.find_direct_path(self.slice_to_topo, 0, 0)
        self.assertEqual(paths, [])

    def test_returns_path_objects(self):
        paths = OpticalRouting.find_direct_path(self.slice_to_topo, 0, 1)
        self.assertGreater(len(paths), 0)
        for p in paths:
            self.assertIsInstance(p, Path)

    def test_all_paths_have_correct_src_dst(self):
        paths = OpticalRouting.find_direct_path(self.slice_to_topo, 0, 3)
        for p in paths:
            self.assertEqual(p.src, 0)
            self.assertEqual(p.dst, 3)

    def test_no_direct_link_returns_empty(self):
        g = nx.DiGraph()
        g.add_nodes_from([0, 1, 2])
        g.add_edge(0, 2, port1=0)  # only 0→2, no 0→1
        paths = OpticalRouting.find_direct_path({0: g}, 0, 1)
        self.assertEqual(paths, [])

    def test_paths_cover_all_arrival_time_slices(self):
        """For a fully-connected round-robin, direct paths should cover every ts."""
        paths = OpticalRouting.find_direct_path(self.slice_to_topo, 0, 1)
        arrival_ts_set = {p.arrival_ts for p in paths}
        all_ts = set(self.slice_to_topo.keys())
        self.assertEqual(arrival_ts_set, all_ts)

    def test_each_path_has_exactly_one_step(self):
        paths = OpticalRouting.find_direct_path(self.slice_to_topo, 0, 1)
        for p in paths:
            self.assertEqual(len(p.steps), 1)


# ---------------------------------------------------------------------------
# routing_direct
# ---------------------------------------------------------------------------

class TestRoutingDirect(unittest.TestCase):

    def setUp(self):
        self.nb_node = 4
        self.slice_to_topo = _rr_topo(self.nb_node)

    def test_returns_list_of_paths(self):
        paths = OpticalRouting.routing_direct(self.slice_to_topo)
        self.assertIsInstance(paths, list)
        self.assertGreater(len(paths), 0)

    def test_all_node_pairs_covered(self):
        paths = OpticalRouting.routing_direct(self.slice_to_topo)
        pairs_covered = {(p.src, p.dst) for p in paths}
        for src in range(self.nb_node):
            for dst in range(self.nb_node):
                if src != dst:
                    self.assertIn((src, dst), pairs_covered,
                                  msg=f"Missing path for {src} → {dst}")

    def test_no_self_loops(self):
        paths = OpticalRouting.routing_direct(self.slice_to_topo)
        for p in paths:
            self.assertNotEqual(p.src, p.dst)

    def test_each_path_single_step(self):
        paths = OpticalRouting.routing_direct(self.slice_to_topo)
        for p in paths:
            self.assertEqual(len(p.steps), 1)


# ---------------------------------------------------------------------------
# routing_direct_ta
# ---------------------------------------------------------------------------

class TestRoutingDirectTa(unittest.TestCase):

    def test_raises_for_multiple_time_slices(self):
        slice_to_topo = _rr_topo(nb_node=4)  # has 3 slices
        with self.assertRaises(AssertionError):
            OpticalRouting.routing_direct_ta(slice_to_topo)

    def test_single_slice_returns_n_squared_minus_n_paths(self):
        nb_node = 4
        g = nx.DiGraph()
        g.add_nodes_from(range(nb_node))
        for i in range(nb_node):
            for j in range(nb_node):
                if i != j:
                    g.add_edge(i, j, port1=0)
        paths = OpticalRouting.routing_direct_ta({0: g})
        self.assertEqual(len(paths), nb_node * (nb_node - 1))

    def test_all_paths_use_arrival_ts_0(self):
        nb_node = 3
        g = nx.DiGraph()
        g.add_nodes_from(range(nb_node))
        for i in range(nb_node):
            for j in range(nb_node):
                if i != j:
                    g.add_edge(i, j, port1=0)
        paths = OpticalRouting.routing_direct_ta({0: g})
        for p in paths:
            self.assertEqual(p.arrival_ts, 0)


# ---------------------------------------------------------------------------
# routing_vlb
# ---------------------------------------------------------------------------

class TestRoutingVlb(unittest.TestCase):

    def setUp(self):
        self.nb_node = 4
        self.slice_to_topo = _rr_topo(self.nb_node)

    def test_returns_paths_for_all_pairs_and_slices(self):
        paths = OpticalRouting.routing_vlb(self.slice_to_topo)
        nb_ts = len(self.slice_to_topo)
        nb_pairs = self.nb_node * (self.nb_node - 1)
        self.assertEqual(len(paths), nb_pairs * nb_ts)

    def _check_paths(self, slice_to_topo, paths):
        """Direct paths use a circuit of their slice; all others start with
        the random-uplink sentinel and end with a node step to dst."""
        indirect = 0
        for p in paths:
            for step in p.steps:
                if step.step_type == "port" and step.send_port != ANY:
                    # A concrete port must have a circuit in its slice.
                    self.assertEqual(
                        OpticalRouting.find_send_port(
                            slice_to_topo[step.send_ts], step.cur_node, p.dst),
                        step.send_port, f"dark port in {p}")
            if slice_to_topo[p.arrival_ts].has_edge(p.src, p.dst):
                self.assertEqual(len(p.steps), 1)
                self.assertEqual(p.steps[0].send_ts, p.arrival_ts)
                continue
            indirect += 1
            self.assertEqual(len(p.steps), 2)
            hop0, hop1 = p.steps
            self.assertEqual(
                (hop0.step_type, hop0.cur_node, hop0.send_port, hop0.send_ts),
                ("port", ANY, ANY, ANY))
            self.assertEqual(
                (hop1.step_type, hop1.cur_node, hop1.send_node), ("node", ANY, p.dst))
        self.assertGreater(indirect, 0)

    def test_even_round_robin(self):
        self._check_paths(self.slice_to_topo, OpticalRouting.routing_vlb(self.slice_to_topo))

    def test_guardband_slices_use_the_sentinel(self):
        topo = _rr_topo(4, guardband=True)
        self._check_paths(topo, OpticalRouting.routing_vlb(topo))

    def test_odd_round_robin_uses_the_sentinel(self):
        # With an odd node count one ToR has no circuit in each slice.
        topo = _rr_topo(5)
        self._check_paths(topo, OpticalRouting.routing_vlb(topo))

    def test_all_random_always_takes_two_hops(self):
        paths = OpticalRouting.routing_vlb_all_random(self.slice_to_topo)
        self.assertEqual(len(paths), 4 * 3 * len(self.slice_to_topo))
        for p in paths:
            hop0, hop1 = p.steps
            self.assertEqual((hop0.cur_node, hop0.send_port, hop0.send_ts), (ANY, ANY, ANY))
            self.assertEqual((hop1.step_type, hop1.send_node), ("node", p.dst))

    def test_deprecated_arguments_warn_and_are_ignored(self):
        expected = OpticalRouting.routing_vlb(self.slice_to_topo)
        with self.assertWarnsRegex(DeprecationWarning, "tor_to_ocs_port"):
            positional = OpticalRouting.routing_vlb(self.slice_to_topo, [0])
        with self.assertWarnsRegex(DeprecationWarning, "random"):
            keyword = OpticalRouting.routing_vlb(self.slice_to_topo, random=True)
        with self.assertWarnsRegex(DeprecationWarning, "random"):
            not_random = OpticalRouting.routing_vlb(self.slice_to_topo, random=False)
        self.assertEqual(positional, expected)
        self.assertEqual(keyword, expected)
        self.assertEqual(not_random, expected)
        with self.assertWarnsRegex(DeprecationWarning, "tor_to_ocs_port"):
            OpticalRouting.routing_vlb_all_random(self.slice_to_topo, [0])

    def test_no_warning_without_deprecated_arguments(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            OpticalRouting.routing_vlb(self.slice_to_topo)
            OpticalRouting.routing_vlb_all_random(self.slice_to_topo)

    def _indirect_entry(self, routing_mode):
        from openoptics import utils
        topo = _rr_topo(4, guardband=True)
        entries = utils.path2entries(OpticalRouting.routing_vlb(topo), routing_mode)
        # tor0 has no circuit in guardband slice 1.
        return next(e for e in entries[0] if e.dst == 2 and e.arrival_ts == 1)

    def test_source_table_entry_carries_any(self):
        from openoptics import utils
        (entry,) = utils.tor_table_routing_source(self._indirect_entry("Source"))
        self.assertEqual(entry.action, "write_ssrr_header_1")
        self.assertEqual(entry.match_keys, {"dst": 2, "arrival_ts": 1})
        # (cur_node, send_ts, send_port_or_node) per hop
        self.assertEqual(entry.action_params["hops"], [(ANY, ANY, ANY), (ANY, ANY, 2)])

    def test_per_hop_table_entry_carries_any(self):
        from openoptics import utils
        (entry,) = utils.tor_table_routing_per_hop(self._indirect_entry("Per-hop"))
        self.assertEqual(entry.match_keys, {"dst": 2, "arrival_ts": 1})
        self.assertEqual(
            entry.action_params, {"cur_node": ANY, "send_ts": ANY, "send_port": ANY})


# ---------------------------------------------------------------------------
# remove_suboptimal_paths
# ---------------------------------------------------------------------------

class TestRemoveSuboptimalPaths(unittest.TestCase):

    def _path(self, src, dst, arrival_ts, send_ts):
        from openoptics.TimeFlowTable import Step
        step = Step(cur_node=src, step_type="port", send_port=0, send_ts=send_ts)
        return Path(src=src, arrival_ts=arrival_ts, dst=dst, steps=[step])

    def test_keeps_earliest_send_ts_per_arrival_ts(self):
        p1 = self._path(0, 1, arrival_ts=0, send_ts=2)
        p2 = self._path(0, 1, arrival_ts=0, send_ts=1)  # shorter duration from ts 0
        result = OpticalRouting.remove_suboptimal_paths([p1, p2], nb_ts=4)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].steps[-1].send_ts, 1)

    def test_different_arrival_ts_kept_separately(self):
        p1 = self._path(0, 1, arrival_ts=0, send_ts=0)
        p2 = self._path(0, 1, arrival_ts=1, send_ts=1)
        result = OpticalRouting.remove_suboptimal_paths([p1, p2], nb_ts=4)
        self.assertEqual(len(result), 2)


# ---------------------------------------------------------------------------
# extend_paths_to_all_time_slice
# ---------------------------------------------------------------------------

class TestExtendPathsToAllTimeSlice(unittest.TestCase):

    def _path(self, src, dst, arrival_ts):
        from openoptics.TimeFlowTable import Step
        step = Step(cur_node=src, step_type="port", send_port=0, send_ts=arrival_ts)
        return Path(src=src, arrival_ts=arrival_ts, dst=dst, steps=[step])

    def test_fills_missing_arrival_ts(self):
        # Only paths at ts 0 and 2; ts 1 and 3 must be filled
        paths = [self._path(0, 1, 0), self._path(0, 1, 2)]
        result = OpticalRouting.extend_paths_to_all_time_slice(paths, nb_ts=4)
        arrival_ts_set = {p.arrival_ts for p in result}
        self.assertEqual(arrival_ts_set, {0, 1, 2, 3})

    def test_result_length_equals_nb_ts(self):
        paths = [self._path(0, 1, 1)]
        result = OpticalRouting.extend_paths_to_all_time_slice(paths, nb_ts=4)
        self.assertEqual(len(result), 4)

    def test_empty_paths_raises(self):
        with self.assertRaises(AssertionError):
            OpticalRouting.extend_paths_to_all_time_slice([], nb_ts=4)


# ---------------------------------------------------------------------------
# routing_hoho — optimal substructure & no forwarding loops
# ---------------------------------------------------------------------------

def _opera_4node_1link_topo():
    """4-node, 1-link opera schedule with guardband slots."""
    circuits = OpticalTopo.opera(nb_node=4, nb_link=1, guardband=True, shuffle=False)
    return _build_slice_to_topo(4, circuits)


def _opera_4node_2link_topo():
    """4-node, 2-link opera schedule with guardband slots."""
    circuits = OpticalTopo.opera(nb_node=4, nb_link=2, guardband=True)
    return _build_slice_to_topo(4, circuits)


def _hoho_per_hop_table(slice_to_topo, max_hop=2):
    """Return (tor, cs, dst) -> (send_ts, send_port, next_tor)."""
    import warnings
    from openoptics import utils
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        paths = OpticalRouting.routing_hoho(slice_to_topo, max_hop=max_hop)
    per_src = utils.path2entries(paths, routing_mode="Per-hop")
    table = {}
    for src, entries in per_src.items():
        for e in entries:
            hop = e.hops[0]
            # In DiGraph, find the next_tor such that (src, next_tor) edge at
            # slot=hop.send_ts has port1 == hop.send_port_or_node.
            slot_topo = slice_to_topo[hop.send_ts]
            next_tor = None
            for cand in slot_topo.neighbors(src):
                if slot_topo[src][cand].get("port1") == hop.send_port_or_node:
                    next_tor = cand
                    break
            table[(src, e.arrival_ts, e.dst)] = (
                hop.send_ts,
                hop.send_port_or_node,
                next_tor,
            )
    return table


class TestRoutingHohoOptimalSubstructure(unittest.TestCase):

    def test_hoho_no_forwarding_loops_1link(self):
        """Simulate forwarding from every (tor, cs, dst) entry; assert the
        chain terminates at dst within nb_ts*3 steps without revisits."""
        slice_to_topo = _opera_4node_1link_topo()
        nb_ts = len(slice_to_topo)
        table = _hoho_per_hop_table(slice_to_topo, max_hop=2)

        for (tor, cs, dst), (send_ts, _port, next_tor) in list(table.items()):
            self.assertIsNotNone(next_tor,
                f"entry ({tor}, cs={cs}, dst={dst}) has no resolvable next_tor")
            visited = set()
            cur, ccs = tor, cs
            for _step in range(nb_ts * 3):
                if cur == dst:
                    break
                self.assertNotIn((cur, ccs), visited,
                    f"loop detected while forwarding packet from ({tor}, cs={cs}) "
                    f"to dst={dst}: revisit ({cur}, ccs={ccs})")
                visited.add((cur, ccs))
                entry = table.get((cur, ccs, dst))
                self.assertIsNotNone(entry,
                    f"no entry for ({cur}, cs={ccs}, dst={dst}) "
                    f"while forwarding from ({tor}, cs={cs})")
                e_send_ts, _e_port, e_next = entry
                self.assertIsNotNone(e_next,
                    f"entry ({cur}, cs={ccs}, dst={dst}) has no next_tor")
                # Packet lands at e_next with cur_slice = e_send_ts
                # (same-slot transmit assumption, matches the runtime).
                cur, ccs = e_next, e_send_ts
            else:
                self.fail(
                    f"forwarding chain from ({tor}, cs={cs}) to dst={dst} did "
                    f"not terminate within {nb_ts*3} steps")

    def test_hoho_no_forwarding_loops_2link(self):
        """Same invariant on the 4-node 2-link schedule."""
        slice_to_topo = _opera_4node_2link_topo()
        nb_ts = len(slice_to_topo)
        table = _hoho_per_hop_table(slice_to_topo, max_hop=2)

        for (tor, cs, dst), (send_ts, _port, next_tor) in list(table.items()):
            self.assertIsNotNone(next_tor)
            visited = set()
            cur, ccs = tor, cs
            for _ in range(nb_ts * 3):
                if cur == dst:
                    break
                self.assertNotIn((cur, ccs), visited,
                    f"loop from ({tor}, cs={cs}) to dst={dst}")
                visited.add((cur, ccs))
                entry = table.get((cur, ccs, dst))
                self.assertIsNotNone(entry)
                cur, ccs = entry[2], entry[0]
            else:
                self.fail(f"chain from ({tor}, cs={cs}) to dst={dst} did not terminate")

    def test_hoho_known_loop_repaired(self):
        """On the 4-node 1-link schedule (the historical bug fixture):

        - (tor0, cs=0, dst=tor1) stays as the 2-slot multi-hop plan
          (first step: slot 0 via tor3, since that's the true shortest).
        - (tor3, cs=0, dst=tor1) must NOT be "slot 0 via tor0" (the old
          loop-generating entry); it should be "slot 2 direct → tor1"
          which is the substructure of tor0's 2-hop plan and also the
          optimal wait-then-direct at tor3.
        """
        slice_to_topo = _opera_4node_1link_topo()
        table = _hoho_per_hop_table(slice_to_topo, max_hop=2)

        # tor0 at cs=0 for dst=tor1: 2-hop via tor3 at slot 0
        self.assertIn((0, 0, 1), table)
        send_ts_0, _, next_0 = table[(0, 0, 1)]
        self.assertEqual(send_ts_0, 0,
            "tor0 cs=0 dst=tor1 should transmit at slot 0 (via tor3)")
        self.assertEqual(next_0, 3,
            "tor0 cs=0 dst=tor1 first hop should be to tor3")

        # tor3 at cs=0 for dst=tor1: must be direct slot 2 (the subpath)
        self.assertIn((3, 0, 1), table)
        send_ts_3, _, next_3 = table[(3, 0, 1)]
        self.assertEqual(send_ts_3, 2,
            "tor3 cs=0 dst=tor1 should transmit at slot 2 (direct), not slot 0")
        self.assertEqual(next_3, 1,
            "tor3 cs=0 dst=tor1 should go direct to tor1, not back to tor0")

    def test_hoho_optimal_substructure_for_multi_hop_paths(self):
        """For every multi-hop HoHo path (src, cs, dst) with steps
        [step0, step1, ...], the first-step landing state (step0.send_node,
        cs'=step0.send_ts) must have a Per-hop entry whose first transmit
        matches step1 exactly.  I.e., the intermediate's entry is the
        subpath of the source's plan.
        """
        slice_to_topo = _opera_4node_1link_topo()
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            paths = OpticalRouting.routing_hoho(slice_to_topo, max_hop=2)
        # Per-hop entries from path2entries (keys on path.src, arrival_ts, dst)
        per_hop_first = {}
        for p in paths:
            s0 = p.steps[0]
            per_hop_first[(p.src, p.arrival_ts, p.dst)] = (
                s0.send_ts, s0.send_port, s0.send_node)

        for p in paths:
            if len(p.steps) < 2:
                continue
            # Subpath invariant: the intermediate's entry for (cs=s0.send_ts,
            # dst=p.dst) must start with exactly s1.
            s0, s1 = p.steps[0], p.steps[1]
            inter = s0.send_node
            sub_key = (inter, s0.send_ts, p.dst)
            self.assertIn(sub_key, per_hop_first,
                f"intermediate {inter} has no entry at cs={s0.send_ts} for "
                f"dst={p.dst} — path {p.src}->{inter}->{s1.send_node}... is broken")
            sub_send_ts, sub_port, sub_next = per_hop_first[sub_key]
            self.assertEqual(sub_send_ts, s1.send_ts,
                f"substructure mismatch: {p.src} path says {inter} should "
                f"send at slot {s1.send_ts}, but {inter}'s own entry says "
                f"slot {sub_send_ts}")
            self.assertEqual(sub_next, s1.send_node,
                f"substructure mismatch: {p.src} path says {inter} should "
                f"forward to {s1.send_node}, but {inter}'s own entry says "
                f"{sub_next}")

    def test_hoho_default_unbounded_has_substructure_on_dense_schedule(self):
        """The default ``max_hop=None`` uses 2D Dijkstra → optimal
        substructure holds even on dense schedules where the 3D
        ``max_hop=int`` variant breaks it (see ns3_rtt_comparison).
        """
        circuits = OpticalTopo.opera(nb_node=8, nb_link=4)
        slice_to_topo = _build_slice_to_topo(8, circuits)
        paths = OpticalRouting.routing_hoho(slice_to_topo)  # default max_hop=None
        by_key = {(p.src, p.dst, p.arrival_ts): p for p in paths}

        multi_hop = 0
        mismatches = 0
        for P in paths:
            if len(P.steps) < 2:
                continue
            multi_hop += 1
            for i in range(1, len(P.steps)):
                inter = P.steps[i].cur_node
                inter_arrival = P.steps[i - 1].send_ts
                Q = by_key.get((inter, P.dst, inter_arrival))
                self.assertIsNotNone(Q,
                    f"missing intermediate path at ({inter}, {inter_arrival}, "
                    f"{P.dst})")
                if (Q.steps[0].send_ts != P.steps[i].send_ts
                        or Q.steps[0].send_port != P.steps[i].send_port):
                    mismatches += 1

        self.assertGreater(multi_hop, 0)
        self.assertEqual(mismatches, 0,
            "default routing_hoho should have full optimal substructure")

    def test_hoho_max_hop_int_emits_warning(self):
        """Passing an explicit ``max_hop`` int must warn — the bounded
        variant breaks substructure, callers should use Source mode."""
        import warnings
        slice_to_topo = _opera_4node_1link_topo()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            OpticalRouting.routing_hoho(slice_to_topo, max_hop=2)
        msgs = [str(w.message) for w in caught
                if issubclass(w.category, UserWarning)]
        self.assertTrue(any("optimal substructure" in m for m in msgs),
                        f"expected substructure warning, got: {msgs}")

    def test_hoho_never_worse_than_direct(self):
        """For every (src, cs, dst) entry, the HoHo plan's total duration
        (from cs until the packet arrives at dst) must be ≤ the direct
        plan's duration.  Since the Dijkstra minimises duration and direct
        routing is a feasible (0 or 1 transmit) option in the same graph,
        this should always hold."""
        slice_to_topo = _opera_4node_1link_topo()
        nb_ts = len(slice_to_topo)
        table = _hoho_per_hop_table(slice_to_topo, max_hop=2)

        # Build a direct-routing reference: (src, dst, cs) -> (send_ts_absolute, duration)
        direct_ref = {}
        for s in range(4):
            for d in range(4):
                if s == d:
                    continue
                for dp in OpticalRouting.find_direct_path(slice_to_topo, s, d):
                    direct_ref[(s, dp.arrival_ts, d)] = dp.steps[0].send_ts

        def _dur_from(entry_table, tor, cs, dst, max_steps=None):
            if max_steps is None:
                max_steps = nb_ts * 3
            total = 0
            cur, ccs = tor, cs
            for _ in range(max_steps):
                if cur == dst:
                    return total
                entry = entry_table.get((cur, ccs, dst))
                if entry is None:
                    return None
                e_send_ts, _p, e_next = entry
                wait = (e_send_ts - ccs + nb_ts) % nb_ts
                total += wait
                cur, ccs = e_next, e_send_ts
            return None

        for (tor, cs, dst) in list(table.keys()):
            hoho_dur = _dur_from(table, tor, cs, dst)
            self.assertIsNotNone(hoho_dur,
                f"hoho chain from ({tor}, {cs}) to {dst} did not terminate")
            direct_send = direct_ref.get((tor, cs, dst))
            if direct_send is None:
                continue
            direct_dur = (direct_send - cs + nb_ts) % nb_ts
            self.assertLessEqual(hoho_dur, direct_dur,
                f"hoho worse than direct at ({tor}, cs={cs}, dst={dst}): "
                f"hoho dur={hoho_dur}, direct dur={direct_dur}")



# ---------------------------------------------------------------------------
# routing_earliest
# ---------------------------------------------------------------------------

def _earliest_arrival(slice_to_topo, dst, max_hops):
    """Brute force: (slices waited, hops in the last slice, all hops) from the
    start of every (node, slice), by following every possible move forwards."""
    nb_ts = len(slice_to_topo)
    topo0 = slice_to_topo[0]
    result = {}
    for src in topo0.nodes():
        for start in range(nb_ts):
            states, best = {(src, 0): 0}, None      # (node, hops this slice) -> all hops
            for wait in range(nb_ts * len(topo0)):
                topo = slice_to_topo[(start + wait) % nb_ts]
                for used in range(max_hops):
                    for (node, hops), total in list(states.items()):
                        if hops == used and node != dst:
                            for peer in topo.neighbors(node):
                                key = (peer, hops + 1)
                                states[key] = min(total + 1, states.get(key, 10**9))
                arrived = [(wait, h, total) for (n, h), total in states.items() if n == dst]
                if arrived:
                    best = min(arrived)
                    break
                after = {}
                for (node, _), total in states.items():
                    after[(node, 0)] = min(total, after.get((node, 0), 10**9))
                states = after
            result[(src, start)] = best
    return result


class TestRoutingEarliest(unittest.TestCase):
    SLICE, GUARD = 100, 10

    def topologies(self):
        for nodes, links, seed in ((8, 1, 1), (8, 2, 1), (12, 2, 5), (16, 4, 2)):
            circuits = OpticalTopo.opera(nodes, links, seed=seed)
            yield f"opera {nodes}x{links}", _build_slice_to_topo(nodes, circuits)
        yield "opera with guardband slices", _opera_4node_2link_topo()
        yield "shale 9x2", _build_slice_to_topo(9, OpticalTopo.shale(9, 2))
        yield "static 12x3", _build_slice_to_topo(12, OpticalTopo.static_topo(12, 3))

    def route(self, topo, max_hops):
        return OpticalRouting.routing_earliest(
            topo, self.SLICE, self.GUARD, (self.SLICE - self.GUARD) / max_hops)

    def cost(self, path, topo, max_hops):
        """Replay a path over the circuits; returns its (wait, last, total)."""
        nb_ts = len(topo)
        node, ts, wait, last = path.src, path.arrival_ts, 0, 0
        for step in path.steps:
            self.assertEqual(step.cur_node, node)
            delta = (step.send_ts - ts) % nb_ts
            if not delta and last == max_hops:      # the slice is used up
                delta = nb_ts
            if delta:
                wait, ts, last = wait + delta, step.send_ts, 0
            self.assertEqual(topo[ts][node][step.send_node]["port1"], step.send_port)
            node, last = step.send_node, last + 1
        self.assertEqual(node, path.dst)
        return wait, last, len(path.steps)

    def test_matches_brute_force(self):
        for name, topo in self.topologies():
            for max_hops in (1, 2, 3, 20):
                with self.subTest(name, max_hops=max_hops):
                    paths = self.route(topo, max_hops)
                    got = {(p.dst, p.src, p.arrival_ts): self.cost(p, topo, max_hops)
                           for p in paths}
                    want = {(dst, *key): best for dst in topo[0].nodes()
                            for key, best in _earliest_arrival(topo, dst, max_hops).items()
                            if best is not None and key[0] != dst}
                    self.assertEqual(got, want)

    def test_per_hop_tables_reach_the_destination(self):
        # A ToR looks up its own route, not the rest of the sender's, so the
        # hops of a slice can run out on the way. Continue as admission control
        # does: with the route of the next slice.
        for name, topo in self.topologies():
            nb_ts = len(topo)
            for max_hops in (1, 2, 3, 20):
                with self.subTest(name, max_hops=max_hops):
                    paths = self.route(topo, max_hops)
                    first = {(p.src, p.arrival_ts, p.dst): p.steps[0] for p in paths}
                    for path in paths:
                        planned = self.cost(path, topo, max_hops)
                        node, ts, wait, last = path.src, path.arrival_ts, 0, 0
                        while node != path.dst:
                            step = first[node, ts, path.dst]
                            delta = (step.send_ts - ts) % nb_ts
                            if not delta and last == max_hops:
                                ts, wait, last = (ts + 1) % nb_ts, wait + 1, 0
                                continue
                            if delta:
                                wait, last = wait + delta, 0
                            node, ts, last = step.send_node, step.send_ts, last + 1
                            self.assertLess(wait, 3 * nb_ts + len(topo[0]), "loop")
                        self.assertGreaterEqual((wait, last), planned[:2])

    def test_prefers_fewer_hops_in_the_last_slice(self):
        # 0 -> 5 either takes 1 hop, waits, then 2 hops, or 2 hops, waits, 1 hop.
        circuits = [[0, 0, 1, 0, 0], [0, 0, 2, 1, 0], [0, 2, 3, 1, 0],
                    [1, 1, 4, 0, 0], [1, 4, 5, 1, 0], [1, 3, 5, 0, 1]]
        topo = _build_slice_to_topo(6, circuits)
        path = next(p for p in self.route(topo, 20)
                    if (p.src, p.arrival_ts, p.dst) == (0, 0, 5))
        self.assertEqual([s.send_node for s in path.steps], [2, 3, 5])

    def test_a_hop_that_fits_exactly_counts(self):
        # 0.3 / 0.1 is 2.9999999999999996 in floating point.
        circuits = [[0, 0, 1, 0, 0], [0, 1, 2, 1, 0], [0, 2, 3, 1, 0], [1, 0, 3, 0, 1]]
        paths = OpticalRouting.routing_earliest(
            _build_slice_to_topo(4, circuits), 0.3, 0, 0.1)
        path = next(p for p in paths if (p.src, p.arrival_ts, p.dst) == (0, 0, 3))
        self.assertEqual([s.send_ts for s in path.steps], [0, 0, 0])

    def test_nodes_missing_from_the_first_slice(self):
        topo = {0: nx.DiGraph(), 1: nx.DiGraph()}
        topo[0].add_edge(0, 1, port1=0)
        topo[1].add_edge(1, 2, port1=3)
        path = next(p for p in self.route(topo, 2)
                    if (p.src, p.arrival_ts, p.dst) == (0, 0, 2))
        self.assertEqual([(s.send_ts, s.send_port) for s in path.steps], [(0, 0), (1, 3)])

    def test_rejects_impossible_timing(self):
        topo = _rr_topo()
        with self.assertRaisesRegex(ValueError, "No hop fits"):
            OpticalRouting.routing_earliest(topo, 100, 10, 91)
        with self.assertRaisesRegex(ValueError, "positive"):
            OpticalRouting.routing_earliest(topo, 100, 10, 0)


if __name__ == "__main__":
    unittest.main()
