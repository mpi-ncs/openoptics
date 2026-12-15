# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
"""A hand-wired ToR (and optional optical switch) for nanosecond-exact tests.

cppyy cannot pass Python callables to ``Simulator::Schedule`` or
``MakeCallback``, so a small C++ probe sends packets at exact times and records
which packet arrived where, and when.
"""
from collections import namedtuple

_PROBE = r"""
#include "ns3/core-module.h"
#include "ns3/network-module.h"
#include "ns3/openoptics-module.h"
#include "ns3/point-to-point-module.h"
#include "ns3/ppp-header.h"
namespace oo_test {
using namespace ns3;

struct Seen { int64_t ns; uint64_t uid; uint32_t size; int dst; };

// Records every packet that reaches a device.
struct Recorder {
  std::vector<Seen> seen;
  bool tunnelled;
  Recorder(Ptr<NetDevice> dev, bool tunnelled_) : tunnelled(tunnelled_) {
    dev->GetNode()->RegisterProtocolHandler(
        MakeCallback(&Recorder::Receive, this), 0, dev, true);
  }
  void Receive(Ptr<NetDevice>, Ptr<const Packet> p, uint16_t, const Address&,
               const Address&, NetDevice::PacketType) {
    int dst = -1;
    if (tunnelled && p->GetSize() >= 12) {
      openoptics::OpenOpticsHeader h;
      p->PeekHeader(h);
      dst = h.GetDstNode();
    }
    seen.push_back({Simulator::Now().GetNanoSeconds(), p->GetUid(), p->GetSize(), dst});
  }
};

inline void DoSend(Ptr<NetDevice> d, Ptr<Packet> p) {
  d->Send(p, d->GetBroadcast(), 0x0800);
}
inline void Relay(Ptr<NetDevice> d, Ptr<Packet> p) {
  Simulator::Schedule(NanoSeconds(1), &DoSend, d, p);
}
// Events at the same time run in the order they were scheduled. ``last`` puts
// this one after everything scheduled more than 1 ns ahead.
inline void SendAt(Ptr<NetDevice> d, Ptr<Packet> p, int64_t ns, bool last) {
  if (last) Simulator::Schedule(NanoSeconds(ns - 1), &Relay, d, p);
  else Simulator::Schedule(NanoSeconds(ns), &DoSend, d, p);
}
// Receives the packet in this very event. The channel would schedule another
// one, which always runs after an already scheduled slice start.
inline void ReceiveAt(Ptr<NetDevice> d, Ptr<Packet> p, int64_t ns) {
  PppHeader ppp;
  ppp.SetProtocol(0x0021);  // IPv4
  p->AddHeader(ppp);
  Simulator::ScheduleWithContext(d->GetNode()->GetId(), NanoSeconds(ns),
                                 &PointToPointNetDevice::Receive,
                                 DynamicCast<PointToPointNetDevice>(d), p);
}
inline Ptr<Packet> FromBytes(const std::vector<uint8_t>& b) {
  return Create<Packet>(b.data(), b.size());
}
inline void SetQueueLimitAt(Ptr<NetDevice> d, std::string size, int64_t ns) {
  PointerValue q;
  d->GetAttribute("TxQueue", q);
  Simulator::Schedule(NanoSeconds(ns), &ObjectBase::SetAttribute,
                      q.Get<QueueBase>(), "MaxSize", StringValue(size));
}
}  // namespace oo_test
"""

_loaded = False


def probe():
    """(ns, oo_test) with the C++ probe compiled."""
    global _loaded
    from ns import ns
    import cppyy
    if not _loaded:
        if not cppyy.cppdef(_PROBE):
            raise RuntimeError("the test probe did not compile")
        _loaded = True
    return ns, cppyy.gbl.oo_test


Seen = namedtuple("Seen", "ns uid size dst")

WIRE_HEADER = 12 + 2  # OpenOptics header + PPP


def wire_ns(payload_bytes, bps=1_000_000_000):
    """Transmission time of a tunnelled per-hop packet, from first principles."""
    bits = (payload_bytes + WIRE_HEADER) * 8
    assert bits * 10**9 % bps == 0, "pick a size with a whole number of ns"
    return bits * 10**9 // bps


class Rig:
    """One ToR. Packets enter through ``feed`` at exactly the time given.

    Without ``optical``, each uplink ends at a recorder: ``out[i]``.
    With it, uplink 0 goes to an optical switch that connects it to a different
    recorder in each slice: ``circuit[slice]``.
    """

    def __init__(self, *, slices=3, slice_us=100, guardband_us=0, prop_us=1,
                 bps=1_000_000_000, uplinks=1, buffer_bytes=None,
                 host_bps=100_000_000_000, optical=False, tor_id=0,
                 admission=False):
        self.ns, self.t = probe()
        ns = self.ns
        self.slices, self.slice_ns = slices, slice_us * 1000
        self.guard_ns, self.prop_ns, self.bps = guardband_us * 1000, prop_us * 1000, bps
        self._keep = []
        node = self._node()
        self.tor = tor = ns.CreateObject["ns3::openoptics::TorSwitch"]()
        node.AggregateObject(tor)
        tor.SetTorId(tor_id)
        tor.SetSliceDurationUs(slice_us)
        tor.SetNumSlices(slices)
        tor.SetGuardbandUs(guardband_us)
        tor.SetUplinkPropagationDelayUs(prop_us)
        tor.SetAdmissionControl(admission)
        if buffer_bytes is not None:
            tor.SetBufferBytes(buffer_bytes)

        host_dev, host_peer = self._link(node, self._node(), host_bps, 0)
        tor.SetHostDevice(host_dev)
        self.host_peer = host_peer
        self._host = self._recorder(host_peer, False)

        self.ocs = None
        self._out, self.uplink_devs = [], []
        for i in range(uplinks):
            far = self._node()
            dev, peer = self._link(node, far, bps, prop_us)
            tor.AddUplinkDevice(dev)
            self.uplink_devs.append(dev)
            if optical and i == 0:
                self._build_optical(far, peer, slices, slice_us, guardband_us)
            else:
                self._out.append(self._recorder(peer, True))
        # An extra uplink nothing is routed to: packets injected here reach the
        # ToR after 0 ns.
        self._feeder_in, self.feeder = self._link(node, self._node(), 10**15, 0)
        tor.AddUplinkDevice(self._feeder_in)

    def _build_optical(self, node, in_dev, slices, slice_us, guardband_us):
        ns = self.ns
        self.ocs = ocs = ns.CreateObject["ns3::openoptics::OpticalSwitch"]()
        node.AggregateObject(ocs)
        ocs.SetSliceDurationUs(slice_us)
        ocs.SetNumSlices(slices)
        ocs.SetGuardbandUs(guardband_us)
        ocs.AddPort(in_dev)
        self._circuit = []
        for s in range(slices):
            dev, peer = self._link(node, self._node(), 10**9, 0)
            port = ocs.AddPort(dev)
            assert ocs.AddScheduleEntry(0, s, port)
            self._circuit.append(self._recorder(peer, True))

    def _node(self):
        node = self.ns.CreateObject["ns3::Node"]()
        self._keep.append(node)
        return node

    def _link(self, a, b, bps, prop_us):
        ns = self.ns
        p2p = ns.PointToPointHelper()
        p2p.SetDeviceAttribute("DataRate", ns.DataRateValue(ns.DataRate(bps)))
        p2p.SetChannelAttribute("Delay", ns.TimeValue(ns.MicroSeconds(prop_us)))
        devs = p2p.Install(a, b)
        return devs.Get(0), devs.Get(1)

    def _recorder(self, dev, tunnelled):
        r = self.t.Recorder(dev, tunnelled)
        self._keep.append(r)
        return r

    # -- driving --

    def route(self, dst, send_slot, port=0, arrival=None):
        """Per-hop entry; for every arrival slot unless one is given."""
        for a in range(self.slices) if arrival is None else [arrival]:
            self.tor.AddPerHopEntry(dst, a, 0, send_slot, port)

    def feed(self, at_ns, dst, payload=111, first=False, last=False):
        """Deliver a packet to the ToR at ``at_ns``; returns its unique id.

        ``first`` puts it ahead of everything else the ToR does at that time,
        if called before the run; ``last`` puts it behind.
        """
        pkt = self.ns.Create["ns3::Packet"](payload)
        pkt.AddHeader(self.ns.openoptics.OpenOpticsHeader(dst, 0))
        if first:
            self.t.ReceiveAt(self._feeder_in, pkt, at_ns)
        else:
            self.t.SendAt(self.feeder, pkt, at_ns, last)
        return int(pkt.GetUid())

    def feed_raw(self, at_ns, data):
        self.t.SendAt(self.feeder, self.t.FromBytes(list(data)), at_ns, False)

    def run_until(self, at_ns):
        ns = self.ns
        ns.Simulator.Stop(ns.NanoSeconds(at_ns) - ns.Simulator.Now())
        ns.Simulator.Run()

    # -- reading --

    @staticmethod
    def _read(rec):
        return [Seen(int(s.ns), int(s.uid), int(s.size), int(s.dst)) for s in rec.seen]

    @property
    def out(self):
        return [self._read(r) for r in self._out]

    @property
    def circuit(self):
        return [self._read(r) for r in self._circuit]

    @property
    def host(self):
        return self._read(self._host)

    def drops(self):
        return {str(n): int(self.tor.GetDrops(n)) for n in self.tor.GetDropReasons()
                if self.tor.GetDrops(n)}


def destroy():
    from ns import ns
    ns.Simulator.Destroy()
