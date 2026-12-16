// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#include "openoptics-drop-counter.h"

#include "openoptics-header.h"
#include "openoptics-source-route-header.h"

#include "ns3/ipv4-address.h"

#include <numeric>
#include <sstream>
#include <stdexcept>

namespace ns3
{
namespace openoptics
{

const std::vector<std::string>&
DropCounter::Names()
{
    static const std::vector<std::string> names = {
        "NOT_IPV4",
        "UNKNOWN_DESTINATION",
        "BAD_HEADER",
        "NO_ROUTE",
        "BAD_ROUTE",
        "WRONG_NODE",
        "NOT_LOCAL",
        "TOO_BIG_FOR_SLICE",
        "BUFFER_FULL",
        "SEND_FAILED",
        "NO_CIRCUIT",
        "DARK",
    };
    return names;
}

void
DropCounter::Record(DropReason reason, Ptr<const Packet> packet, bool tunnelled)
{
    ++m_counts[static_cast<std::size_t>(reason)];

    using SourceRoute = OpenOpticsSourceRouteHeader;
    constexpr uint32_t kIpv4AndPorts = 60 + 4; // longest IPv4 header + ports
    uint8_t buf[OpenOpticsHeader::kBytes + SourceRoute::BytesFor(SourceRoute::kMaxHops) +
                kIpv4AndPorts];
    const uint32_t n = packet->CopyData(buf, sizeof(buf));
    uint32_t ip = 0;
    if (tunnelled)
    {
        ip = OpenOpticsHeader::kBytes;
        if (n > ip && buf[0] == OpenOpticsHeader::kSourceRouted)
        {
            ip += SourceRoute::BytesFor(buf[ip]);
        }
    }
    if (n < ip + 20 || (buf[ip] >> 4) != 4)
    {
        return; // not attributable to an IPv4 flow; still in the totals
    }
    auto u32 = [&](uint32_t at) {
        return (static_cast<uint32_t>(buf[at]) << 24) | (static_cast<uint32_t>(buf[at + 1]) << 16) |
               (static_cast<uint32_t>(buf[at + 2]) << 8) | buf[at + 3];
    };
    auto u16 = [&](uint32_t at) { return static_cast<uint16_t>((buf[at] << 8) | buf[at + 1]); };
    const uint8_t protocol = buf[ip + 9];
    const uint32_t l4 = ip + (buf[ip] & 0x0f) * 4u;
    const bool first_fragment = (u16(ip + 6) & 0x1fff) == 0;
    uint16_t sport = 0;
    uint16_t dport = 0;
    if (first_fragment && (protocol == 6 || protocol == 17) && n >= l4 + 4)
    {
        sport = u16(l4);
        dport = u16(l4 + 2);
    }
    ++m_flows[Key(u32(ip + 12), u32(ip + 16), sport, dport, protocol,
                  static_cast<uint32_t>(reason))];
}

uint64_t
DropCounter::Total() const
{
    return std::accumulate(m_counts.begin(), m_counts.end(), uint64_t{0});
}

uint64_t
DropCounter::Get(DropReason reason) const
{
    return m_counts[static_cast<std::size_t>(reason)];
}

uint64_t
DropCounter::Get(const std::string& reason) const
{
    const auto& names = Names();
    for (std::size_t i = 0; i < names.size(); ++i)
    {
        if (names[i] == reason)
        {
            return m_counts[i];
        }
    }
    throw std::invalid_argument("unknown drop reason: " + reason);
}

std::vector<FlowDrop>
DropCounter::Flows() const
{
    auto str = [](uint32_t ip) {
        std::ostringstream os;
        os << Ipv4Address(ip);
        return os.str();
    };
    std::vector<FlowDrop> out;
    out.reserve(m_flows.size());
    for (const auto& [k, count] : m_flows)
    {
        out.push_back({str(std::get<0>(k)), str(std::get<1>(k)), std::get<2>(k), std::get<3>(k),
                       std::get<4>(k), Names()[std::get<5>(k)], count});
    }
    return out;
}

} // namespace openoptics
} // namespace ns3
