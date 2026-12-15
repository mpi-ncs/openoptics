// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_DROP_COUNTER_H
#define OPENOPTICS_DROP_COUNTER_H

#include "ns3/packet.h"
#include "ns3/ptr.h"

#include <array>
#include <cstdint>
#include <map>
#include <string>
#include <tuple>
#include <vector>

namespace ns3
{
namespace openoptics
{

// Every reason a switch can drop a packet. Keep in step with
// DropCounter::Names().
enum class DropReason : uint32_t
{
    // ToR ingress
    NOT_IPV4 = 0,        // only IPv4 is carried
    UNKNOWN_DESTINATION, // destination IP is not in ip_to_dst
    BAD_HEADER,          // OpenOptics or source-route header cut short
    // ToR routing
    NO_ROUTE,       // no slice has an entry for this destination
    BAD_ROUTE,      // entry names a port or slice that does not exist
    WRONG_NODE,     // verify_sr_cur_node: the hop is meant for another ToR
    NOT_LOCAL,      // source route ended at a ToR that is not the destination
    // ToR output port
    TOO_BIG_FOR_SLICE, // could never be sent within one slice
    BUFFER_FULL,
    SEND_FAILED, // the device refused the packet
    // Optical switch
    NO_CIRCUIT,
    DARK, // crossed the switch outside the light window
    COUNT
};

// One dropped-packet count for a flow and reason. Counts wire packets: an IP
// packet split into fragments may count several times, and only its first
// fragment carries ports (the others report port 0).
struct FlowDrop
{
    std::string src_ip;
    std::string dst_ip;
    uint32_t src_port;
    uint32_t dst_port;
    uint32_t protocol;
    std::string reason;
    uint64_t count;
};

// Drop totals by reason and by flow. The total is always the sum of the
// reasons, so the two cannot disagree.
class DropCounter
{
  public:
    static const std::vector<std::string>& Names();

    // ``tunnelled``: the packet starts with an OpenOpticsHeader rather than IP.
    void Record(DropReason reason, Ptr<const Packet> packet, bool tunnelled);

    uint64_t Total() const;
    uint64_t Get(DropReason reason) const;
    // By name, for Python. Throws std::invalid_argument on an unknown name.
    uint64_t Get(const std::string& reason) const;
    std::vector<FlowDrop> Flows() const;

  private:
    // src, dst, sport, dport, protocol, reason
    using Key = std::tuple<uint32_t, uint32_t, uint16_t, uint16_t, uint8_t, uint32_t>;

    std::array<uint64_t, static_cast<std::size_t>(DropReason::COUNT)> m_counts{};
    std::map<Key, uint64_t> m_flows;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_DROP_COUNTER_H
