// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#include "openoptics-time-flow-table.h"

#include "ns3/ipv4-address.h"

#include <algorithm>
#include <set>

namespace ns3
{
namespace openoptics
{

namespace
{
constexpr uint32_t kWildcard = 0xFFFFFFFF;   // TimeFlowTable.ANY in Python

TimeFlowTable::Decision
Drop(DropReason reason)
{
    TimeFlowTable::Decision d;
    d.reason = reason;
    return d;
}

TimeFlowTable::Decision
ToHost(Ptr<Packet> packet)
{
    TimeFlowTable::Decision d;
    d.action = TimeFlowTable::Decision::TO_HOST;
    d.packet = packet;
    return d;
}

TimeFlowTable::Decision
ToUplink(uint32_t port, uint32_t slot)
{
    TimeFlowTable::Decision d;
    d.action = TimeFlowTable::Decision::TO_UPLINK;
    d.port = port;
    d.slot = slot;
    return d;
}
} // namespace

TimeFlowTable::Decision
TimeFlowTable::FromHost(Ptr<const Packet> ip_packet, uint32_t slot)
{
    uint8_t ip[20];
    if (ip_packet->CopyData(ip, sizeof(ip)) < sizeof(ip))
    {
        return Drop(DropReason::BAD_HEADER);
    }
    auto dstIt = ipToDst.find(Ipv4Address::Deserialize(&ip[16]).Get());
    if (dstIt == ipToDst.end())
    {
        return Drop(DropReason::UNKNOWN_DESTINATION);
    }
    const uint32_t dst = dstIt->second;
    Ptr<Packet> packet = ip_packet->Copy();
    if (dst == m_torId && arriveAtDst.count(dst))
    {
        return ToHost(packet);
    }

    // Source routes take priority over per-hop entries for the same slot.
    for (uint32_t wait = 0; wait < m_numSlots; ++wait)
    {
        const uint32_t s = (slot + wait) % m_numSlots;
        auto srIt = sourceRoutes.find(Key(dst, s));
        if (srIt == sourceRoutes.end())
        {
            if (perHop.count(Key(dst, s)))
            {
                break;
            }
            continue;
        }
        const std::vector<Hop>& hops = srIt->second;
        if (hops.empty())
        {
            return Drop(DropReason::BAD_ROUTE);
        }
        Decision d = ResolveHop(hops[0], s);
        if (d.action != Decision::TO_UPLINK)
        {
            return d;
        }
        OpenOpticsSourceRouteHeader sr(hops);
        sr.SetCurrentIdx(1); // the next ToR starts at hops[1]
        packet->AddHeader(sr);
        OpenOpticsHeader oo(dst, s);
        oo.SetForwardType(OpenOpticsHeader::kSourceRouted);
        packet->AddHeader(oo);
        d.packet = packet;
        return d;
    }
    return PerHop(packet, dst, slot);
}

TimeFlowTable::Decision
TimeFlowTable::FromUplink(Ptr<const Packet> tunnelled, uint32_t slot)
{
    // Check sizes against the bytes present before removing any header.
    constexpr uint32_t oo_size = OpenOpticsHeader::kBytes;
    uint8_t head[oo_size + 1] = {0};
    const uint32_t n = tunnelled->CopyData(head, sizeof(head));
    if (n < oo_size)
    {
        return Drop(DropReason::BAD_HEADER);
    }
    if (head[0] == OpenOpticsHeader::kSourceRouted)
    {
        const uint32_t hops = head[oo_size];
        if (n < sizeof(head) || hops > OpenOpticsSourceRouteHeader::kMaxHops ||
            tunnelled->GetSize() < oo_size + OpenOpticsSourceRouteHeader::BytesFor(hops))
        {
            return Drop(DropReason::BAD_HEADER);
        }
    }

    Ptr<Packet> packet = tunnelled->Copy();
    OpenOpticsHeader oo;
    packet->RemoveHeader(oo);
    const uint32_t dst = oo.GetDstNode();

    if (oo.GetForwardType() != OpenOpticsHeader::kSourceRouted)
    {
        return arriveAtDst.count(dst) ? ToHost(packet) : PerHop(packet, dst, slot);
    }

    OpenOpticsSourceRouteHeader sr;
    packet->RemoveHeader(sr);
    // A random hop can land on the destination with hops left over.
    if (arriveAtDst.count(dst))
    {
        return ToHost(packet);
    }
    if (sr.GetCurrentIdx() >= sr.GetHopCount())
    {
        return Drop(DropReason::NOT_LOCAL);
    }
    Decision d = ResolveHop(sr.GetHopAt(sr.GetCurrentIdx()), slot);
    if (d.action != Decision::TO_UPLINK)
    {
        return d;
    }
    sr.IncrementCurrentIdx();
    packet->AddHeader(sr);
    OpenOpticsHeader fresh(dst, slot);
    fresh.SetForwardType(OpenOpticsHeader::kSourceRouted);
    packet->AddHeader(fresh);
    d.packet = packet;
    return d;
}

TimeFlowTable::Decision
TimeFlowTable::PerHop(Ptr<Packet> ip_packet, uint32_t dst, uint32_t slot)
{
    const Route* chosen = nullptr;
    uint32_t chosen_slot = slot;
    const uint32_t bytes = ip_packet->GetSize() + OpenOpticsHeader::kBytes;
    for (uint32_t wait = 0; wait < m_numSlots; ++wait)
    {
        const uint32_t s = (slot + wait) % m_numSlots;
        auto it = perHop.find(Key(dst, s));
        if (it == perHop.end())
        {
            continue;
        }
        const Route& r = it->second;
        if (r.port == kWildcard || r.slot == kWildcard)
        {
            // Wildcards only mean something in source routes.
            return Drop(DropReason::BAD_ROUTE);
        }
        const bool has_room = !m_hasRoom || m_hasRoom(r.port, r.slot, bytes);
        if (!chosen || has_room)
        {
            chosen = &r;
            chosen_slot = s;
        }
        if (has_room)
        {
            break;
        }
    }
    if (!chosen)
    {
        return Drop(DropReason::NO_ROUTE);
    }
    Decision d = ToUplink(chosen->port, chosen->slot);
    ip_packet->AddHeader(OpenOpticsHeader(dst, chosen_slot));
    d.packet = ip_packet;
    return d;
}

// Three kinds of hop:
//   (slot, port)         send there
//   (wildcard, node)     next direct circuit to that node
//   (wildcard, wildcard) an uplink drawn uniformly from all of them, with or
//                        without a circuit now (VLB, as on Tofino); the packet
//                        waits for that uplink's next circuit
TimeFlowTable::Decision
TimeFlowTable::ResolveHop(const Hop& hop, uint32_t slot)
{
    if (m_verifyCurNode && hop.cur_node != kWildcard && hop.cur_node != m_torId)
    {
        return Drop(DropReason::WRONG_NODE);
    }
    if (hop.send_ts != kWildcard)
    {
        return hop.send_port_or_node == kWildcard ? Drop(DropReason::BAD_ROUTE)
                                                  : ToUplink(hop.send_port_or_node, hop.send_ts);
    }
    if (hop.send_port_or_node != kWildcard)
    {
        for (uint32_t wait = 0; wait < m_numSlots; ++wait)
        {
            auto it = m_directToNode.find(Key(hop.send_port_or_node, (slot + wait) % m_numSlots));
            if (it != m_directToNode.end())
            {
                return ToUplink(it->second.port, it->second.slot);
            }
        }
        return Drop(DropReason::NO_ROUTE);
    }
    if (m_numUplinks == 0)
    {
        return Drop(DropReason::NO_ROUTE);
    }
    if (!m_rng)
    {
        // A fixed stream per ToR: a seed gives the same run however many
        // networks the process built before.
        m_rng = CreateObject<UniformRandomVariable>();
        m_rng->SetStream(m_torId);
    }
    const uint32_t port = m_rng->GetInteger(0, m_numUplinks - 1);
    for (uint32_t wait = 0; wait < m_numSlots; ++wait)
    {
        const uint32_t s = (slot + wait) % m_numSlots;
        const std::vector<uint32_t>& lit = LitUplinks(s);
        if (std::binary_search(lit.begin(), lit.end(), port))
        {
            return ToUplink(port, s);
        }
    }
    return Drop(DropReason::NO_ROUTE); // this uplink never has a circuit
}

const std::vector<uint32_t>&
TimeFlowTable::LitUplinks(uint32_t slot)
{
    if (m_lit.size() != m_numSlots)
    {
        m_lit.clear();
        std::vector<std::set<uint32_t>> lit(m_numSlots);
        for (const auto& [key, r] : m_directToNode)
        {
            const uint32_t s = static_cast<uint32_t>(key);
            if (s < m_numSlots && r.slot == s && r.port < m_numUplinks)
            {
                lit[s].insert(r.port);
            }
        }
        for (const auto& ports : lit)
        {
            m_lit.emplace_back(ports.begin(), ports.end());
        }
    }
    return m_lit[slot];
}

void
TimeFlowTable::AddDirectToNode(uint32_t dst, uint32_t arrival_slot, Route route)
{
    m_directToNode[Key(dst, arrival_slot)] = route;
    m_lit.clear();
}

void
TimeFlowTable::ClearDirectToNode()
{
    m_directToNode.clear();
    m_lit.clear();
}

uint32_t
TimeFlowTable::LongestSourceRoute() const
{
    std::size_t longest = 0;
    for (const auto& [key, hops] : sourceRoutes)
    {
        longest = std::max(longest, hops.size());
    }
    return longest;
}

} // namespace openoptics
} // namespace ns3
