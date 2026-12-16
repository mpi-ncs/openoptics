"""Larger optical DCNs in ns-3, about 100 ToRs each.

    python3 examples/ns3_large_rdcn.py opera-earliest
    python3 examples/ns3_large_rdcn.py opera-hoho --load 0.1
    python3 examples/ns3_large_rdcn.py opera-direct --nodes 64 --links 4

Sends single small packets between random ToRs and reports their one-way
delay, optionally while every host also sends background traffic.

Networks (``--nodes`` x ``--links``, default size in brackets):
    static         random regular graph, no reconfiguration (108 x 6)
    opera-direct   Opera schedule, wait for the direct circuit (108 x 6)
    opera-hoho     Opera schedule, fewest waiting slices (108 x 6)
    opera-earliest Opera schedule, earliest arrival, counting hops too (108 x 6)
    shale-hoho     Shale grid, fewest waiting slices (100 x 2)

Multi-hop routing on Opera at 108 ToRs needs about 3 GB of memory and a minute
of setup.
"""

import argparse
import math
import random

from openoptics import OpticalRouting, OpticalTopo, Toolbox

SLICE_US = 100
GUARDBAND_US = 10
LINK_GBPS = 10
LINK_DELAY_US = 1
START_S = 0.001
PROBE_GAP_US = 20
BACKGROUND_PEERS = 10           # destinations per host
BACKGROUND_PAYLOAD = 1472       # fills a 1500-byte IP packet
WIRE_OVERHEAD = 30              # UDP + IP + PPP headers

# One ToR to the next: sending a full packet, then two links.
HOP_LATENCY_US = 1514 * 8 / (LINK_GBPS * 1e3) + 2 * LINK_DELAY_US


def routing_earliest(topo):
    return OpticalRouting.routing_earliest(
        topo, slice_duration_us=SLICE_US, guardband_us=GUARDBAND_US,
        hop_latency_us=HOP_LATENCY_US)


NETWORKS = {
    # name: (nodes, links, topology, routing)
    "static": (108, 6, OpticalTopo.static_topo, OpticalRouting.routing_ksp),
    "opera-direct": (108, 6, OpticalTopo.opera, OpticalRouting.routing_direct),
    "opera-hoho": (108, 6, OpticalTopo.opera, OpticalRouting.routing_hoho),
    "opera-earliest": (108, 6, OpticalTopo.opera, routing_earliest),
    "shale-hoho": (100, 2, OpticalTopo.shale, OpticalRouting.routing_hoho),
}


def percentile(values, q):
    """Nearest-rank percentile."""
    return sorted(values)[max(0, math.ceil(q * len(values)) - 1)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network", choices=NETWORKS)
    parser.add_argument("--nodes", type=int)
    parser.add_argument("--links", type=int)
    parser.add_argument("--probes", type=int, default=2000)
    parser.add_argument("--load", type=float, default=0.0,
                        help="background traffic per host, as a share of its link")
    args = parser.parse_args()

    nodes, links, topology, routing = NETWORKS[args.network]
    nodes, links = args.nodes or nodes, args.links or links
    circuits = topology(nodes, links)
    nb_slices = OpticalTopo.get_nb_time_slice_from_circuits(circuits)
    cycle_s = nb_slices * SLICE_US / 1e6
    probe_end_s = START_S + args.probes * PROBE_GAP_US / 1e6

    net = Toolbox.BaseNetwork(
        name=f"ns3_large_{args.network}",
        backend="ns3",
        nb_node=nodes,
        nb_link=links,
        time_slice_duration_us=SLICE_US,
        guardband_us=GUARDBAND_US if nb_slices > 1 else 0,
        ocs_tor_link_bw_gbps=LINK_GBPS,
        tor_host_link_bw_gbps=LINK_GBPS,
        link_delay_us=LINK_DELAY_US,
        # With several hops per slice, some packets arrive too late for their
        # slice. Without this they wait a whole cycle.
        admission_control=args.network.endswith(("hoho", "earliest")),
        use_webserver=False,
        simulation_stop_s=probe_end_s + 2 * cycle_s + 0.001,
    )
    assert net.deploy_topo(circuits)
    assert net.deploy_routing(routing(net.get_topo()), routing_mode="Per-hop")

    rng = random.Random(1)
    traffic = net.udp_traffic()
    for i in range(args.probes):
        src, dst = rng.sample(range(nodes), 2)
        traffic.flow(src, dst, num_packets=1, interval_s=1e-3, packet_size_bytes=64,
                     start_s=START_S + (i + rng.random()) * PROBE_GAP_US / 1e6)
    if args.load > 0:
        wire_bits = (BACKGROUND_PAYLOAD + WIRE_OVERHEAD) * 8
        peers = min(BACKGROUND_PEERS, nodes - 1)
        interval_s = wire_bits * peers / (LINK_GBPS * 1e9 * args.load)
        for src in range(nodes):
            others = [n for n in range(nodes) if n != src]
            for dst in rng.sample(others, peers):
                start_s = rng.random() * interval_s
                traffic.flow(src, dst, interval_s=interval_s,
                             num_packets=max(1, int((probe_end_s - start_s) / interval_s)),
                             packet_size_bytes=BACKGROUND_PAYLOAD, start_s=start_s)
    installed = traffic.install()
    net.start()

    stats = [flow.stats() for flow in installed[:args.probes]]
    delays = [s.delay_avg_s * 1e6 for s in stats if s and s.rx_packets]
    print(f"\n{args.network}: {nodes} ToRs x {links} uplinks, {nb_slices} slices, "
          f"cycle {cycle_s * 1e3:.1f} ms, background load {args.load:.0%}")
    print(f"probes delivered: {len(delays)}/{args.probes}")
    if delays:
        print(f"one-way delay (us): mean {sum(delays) / len(delays):.1f}  "
              f"p50 {percentile(delays, 0.5):.1f}  p99 {percentile(delays, 0.99):.1f}  "
              f"max {max(delays):.1f}")
