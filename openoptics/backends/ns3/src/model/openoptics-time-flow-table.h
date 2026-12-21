// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_TIME_FLOW_TABLE_H
#define OPENOPTICS_TIME_FLOW_TABLE_H

#include "openoptics-drop-counter.h"
#include "openoptics-header.h"
#include "openoptics-source-route-header.h"

#include "ns3/packet.h"
#include "ns3/ptr.h"
#include "ns3/random-variable-stream.h"

#include <cstdint>
#include <functional>
#include <unordered_map>
#include <vector>

namespace ns3
{
namespace openoptics
{

// The ToR's tables, header parsing and header rewriting. It knows nothing of
// queues or time: the caller passes the arrival slot in and acts on the
// Decision. Tables mirror openoptics/utils.py and the Mininet P4 program.
//
// When the arrival slot has no entry, the following slots are tried in order:
// "wait that long, then route".
class TimeFlowTable
{
  public:
    // What to do with one packet.
    struct Decision
    {
        enum Action
        {
            DROP,
            TO_HOST, // ``packet`` is the plain IP packet
            TO_UPLINK
        };

        Action action = DROP;
        DropReason reason = DropReason::NO_ROUTE;
        uint32_t port = 0; // TO_UPLINK only
        uint32_t slot = 0; // TO_UPLINK only
        Ptr<Packet> packet;
    };

    using Hop = OpenOpticsSourceRouteHeader::Hop;
    // Could this (port, slot) send a packet of this size in one opening?
    using RoomFn = std::function<bool(uint32_t port, uint32_t slot, uint32_t bytes)>;

    void SetTorId(uint32_t id)
    {
        m_torId = id;
        m_rng = nullptr; // its stream follows the id
    }
    void SetNumSlots(uint32_t n) { m_numSlots = n > 0 ? n : 1; }
    void SetNumUplinks(uint32_t n) { m_numUplinks = n; }
    void SetVerifyCurNode(bool on) { m_verifyCurNode = on; }
    // Per-hop admission control: prefer the first entry with room, or the
    // normal entry when none has. Null turns it off.
    void SetAdmission(RoomFn has_room) { m_hasRoom = std::move(has_room); }

    Decision FromHost(Ptr<const Packet> ip_packet, uint32_t slot);
    Decision FromUplink(Ptr<const Packet> tunnelled, uint32_t slot);

    // Tables.
    std::unordered_map<uint32_t, uint32_t> ipToDst;     // IPv4 address -> dst node
    std::unordered_map<uint32_t, uint32_t> arriveAtDst; // dst node -> host port
    struct Route
    {
        uint32_t port;
        uint32_t slot;
    };
    std::unordered_map<uint64_t, Route> perHop; // (dst, arrival slot)
    std::unordered_map<uint64_t, std::vector<Hop>> sourceRoutes;
    uint32_t LongestSourceRoute() const; // hops; 0 if there are none

    // cal_port_slice_to_node: the next direct circuit to a node.
    void AddDirectToNode(uint32_t dst, uint32_t arrival_slot, Route route);
    void ClearDirectToNode();
    std::size_t DirectToNodeCount() const { return m_directToNode.size(); }

    static uint64_t Key(uint32_t dst, uint32_t slot)
    {
        return (static_cast<uint64_t>(dst) << 32) | slot;
    }

  private:
    Decision PerHop(Ptr<Packet> ip_packet, uint32_t dst, uint32_t slot);
    Decision ResolveHop(const Hop& hop, uint32_t slot);
    // Uplinks with a circuit in ``slot``, in ascending order.
    const std::vector<uint32_t>& LitUplinks(uint32_t slot);

    std::unordered_map<uint64_t, Route> m_directToNode;
    std::vector<std::vector<uint32_t>> m_lit; // by slot; built on first use
    uint32_t m_torId = 0;
    uint32_t m_numSlots = 1;
    uint32_t m_numUplinks = 0;
    bool m_verifyCurNode = false;
    RoomFn m_hasRoom;
    Ptr<UniformRandomVariable> m_rng; // created on first use, stream = ToR id
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_TIME_FLOW_TABLE_H
