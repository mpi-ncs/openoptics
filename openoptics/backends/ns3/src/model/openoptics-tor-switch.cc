// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#include "openoptics-tor-switch.h"

#include "ns3/abort.h"
#include "ns3/log.h"
#include "ns3/node.h"
#include "ns3/simulator.h"

#include <algorithm>

namespace ns3
{
namespace openoptics
{

NS_OBJECT_ENSURE_REGISTERED(TorSwitch);

namespace
{
constexpr uint16_t kIpv4 = 0x0800;
}

TypeId
TorSwitch::GetTypeId()
{
    static TypeId tid = TypeId("ns3::openoptics::TorSwitch")
                            .SetParent<Object>()
                            .SetGroupName("OpenOptics")
                            .AddConstructor<TorSwitch>();
    return tid;
}

// --- Configuration ----------------------------------------------------------

void
TorSwitch::SetTorId(uint32_t tor_id)
{
    m_torId = tor_id;
    m_forwarder.SetTorId(tor_id);
}

void
TorSwitch::SetSliceDurationUs(uint64_t us)
{
    m_clock.SetSliceDuration(MicroSeconds(us));
}

void
TorSwitch::SetNumSlices(uint32_t n)
{
    m_clock.SetNumSlices(n);
    m_forwarder.SetNumSlots(n);
    for (auto& port : m_uplinks)
    {
        port->SetNumQueues(n);
    }
}

void
TorSwitch::SetGuardbandUs(uint64_t us)
{
    m_clock.SetGuardband(MicroSeconds(us));
}

void
TorSwitch::SetUplinkPropagationDelayUs(uint64_t us)
{
    m_prop = MicroSeconds(us);
    for (auto& port : m_uplinks)
    {
        port->SetPropagationDelay(m_prop);
    }
}

void
TorSwitch::SetBufferBytes(uint64_t bytes)
{
    NS_ABORT_MSG_IF(bytes == 0, "TorSwitch: the buffer must be larger than 0 bytes");
    m_buffer.SetCapacity(bytes);
}

void
TorSwitch::SetVerifySrCurNode(bool on)
{
    m_forwarder.SetVerifyCurNode(on);
}

void
TorSwitch::SetAdmissionControl(bool on)
{
    if (!on)
    {
        m_forwarder.SetAdmission(nullptr);
        return;
    }
    m_forwarder.SetAdmission([this](uint32_t port, uint32_t slot, uint32_t bytes) {
        return port < m_uplinks.size() && m_uplinks[port]->CanDrainInOneOpening(slot, bytes);
    });
}

EgressPort::DropFn
TorSwitch::DropHandler(bool tunnelled)
{
    return [this, tunnelled](DropReason reason, Ptr<const Packet> packet) {
        m_drops.Record(reason, packet, tunnelled);
        if (reason == DropReason::TOO_BIG_FOR_SLICE && !m_warnedTooBig)
        {
            m_warnedTooBig = true;
            NS_LOG_UNCOND("[ns3] tor" << m_torId << ": dropped a " << packet->GetSize()
                                      << "-byte packet that can never be sent within one time "
                                         "slice. Further drops are only counted.");
        }
    };
}

void
TorSwitch::SetHostDevice(Ptr<NetDevice> device)
{
    m_host = std::make_unique<EgressPort>(device, nullptr, &m_buffer, DropHandler(false));
    device->GetNode()->RegisterProtocolHandler(MakeCallback(&TorSwitch::ReceiveFromHost, this),
                                               /*protocol=*/0,
                                               device,
                                               /*promiscuous=*/true);
}

uint32_t
TorSwitch::AddUplinkDevice(Ptr<NetDevice> device)
{
    auto port = std::make_unique<EgressPort>(device, &m_clock, &m_buffer, DropHandler(true));
    port->SetNumQueues(m_clock.NumSlices());
    port->SetPropagationDelay(m_prop);
    m_uplinks.push_back(std::move(port));
    m_forwarder.SetNumUplinks(m_uplinks.size());
    device->GetNode()->RegisterProtocolHandler(MakeCallback(&TorSwitch::ReceiveFromUplink, this),
                                               /*protocol=*/0,
                                               device,
                                               /*promiscuous=*/true);
    return m_uplinks.size() - 1;
}

void
TorSwitch::AddIpToDst(const std::string& ip, uint32_t dst_node)
{
    m_forwarder.ipToDst[ip] = dst_node;
}

void
TorSwitch::AddArriveAtDst(uint32_t dst_node, uint32_t host_port)
{
    m_forwarder.arriveAtDst[dst_node] = host_port;
}

void
TorSwitch::AddPerHopEntry(uint32_t dst_node,
                          uint32_t arrival_ts,
                          uint32_t /*cur_node: always this ToR*/,
                          uint32_t send_ts,
                          uint32_t send_port)
{
    m_forwarder.perHop[Forwarder::Key(dst_node, arrival_ts)] = {send_port, send_ts};
}

void
TorSwitch::AddCalPortSliceToNode(uint32_t dst_node,
                                 uint32_t arrival_ts,
                                 uint32_t send_port,
                                 uint32_t send_ts)
{
    m_forwarder.directToNode[Forwarder::Key(dst_node, arrival_ts)] = {send_port, send_ts};
}

void
TorSwitch::AddSourceRoutingEntry(uint32_t dst_node,
                                 uint32_t arrival_ts,
                                 const std::vector<OpenOpticsSourceRouteHeader::Hop>& hops)
{
    m_forwarder.sourceRoutes[Forwarder::Key(dst_node, arrival_ts)] = hops;
}

// --- Packets ----------------------------------------------------------------

uint32_t
TorSwitch::ArrivalSlot() const
{
    return m_clock.ArrivalSlot(Simulator::Now(), m_prop);
}

void
TorSwitch::ReceiveFromHost(Ptr<NetDevice>,
                           Ptr<const Packet> packet,
                           uint16_t protocol,
                           const Address&,
                           const Address&,
                           NetDevice::PacketType)
{
    ++m_fromHost;
    if (protocol != kIpv4)
    {
        m_drops.Record(DropReason::NOT_IPV4, packet, false);
        return;
    }
    Apply(m_forwarder.FromHost(packet, ArrivalSlot()), packet, false);
}

void
TorSwitch::ReceiveFromUplink(Ptr<NetDevice>,
                             Ptr<const Packet> packet,
                             uint16_t protocol,
                             const Address&,
                             const Address&,
                             NetDevice::PacketType)
{
    ++m_fromUplink;
    // Tunnelled packets also use 0x0800: PPP framing allows nothing else.
    if (protocol != kIpv4)
    {
        m_drops.Record(DropReason::NOT_IPV4, packet, false);
        return;
    }
    Apply(m_forwarder.FromUplink(packet, ArrivalSlot()), packet, true);
}

void
TorSwitch::Apply(const Decision& d, Ptr<const Packet> original, bool tunnelled)
{
    switch (d.action)
    {
    case Decision::DROP:
        m_drops.Record(d.reason, original, tunnelled);
        break;
    case Decision::TO_HOST:
        if (m_host)
        {
            m_host->Enqueue(d.packet, 0);
        }
        else
        {
            m_drops.Record(DropReason::BAD_ROUTE, original, tunnelled);
        }
        break;
    case Decision::TO_UPLINK:
        if (d.port < m_uplinks.size())
        {
            m_uplinks[d.port]->Enqueue(d.packet, d.slot);
        }
        else
        {
            m_drops.Record(DropReason::BAD_ROUTE, original, tunnelled);
        }
        break;
    }
}

// --- Slices -----------------------------------------------------------------

void
TorSwitch::DoInitialize()
{
    NS_ABORT_MSG_IF(!m_clock.IsConfigured(), "TorSwitch: SetSliceDurationUs was never called");
    NS_ABORT_MSG_IF(m_uplinks.empty(), "TorSwitch: AddUplinkDevice was never called");
    if (m_clock.IsGated())
    {
        ScheduleNextSlice();
    }
    Object::DoInitialize();
}

void
TorSwitch::ScheduleNextSlice()
{
    const Time now = Simulator::Now();
    m_sliceEvent = Simulator::Schedule(m_clock.Start(m_clock.IndexAt(now) + 1) - now,
                                       &TorSwitch::OnSliceStart,
                                       this);
}

void
TorSwitch::OnSliceStart()
{
    const int64_t k = m_clock.IndexAt(Simulator::Now());
    for (auto& port : m_uplinks)
    {
        port->OnSliceStart(k);
    }
    ScheduleNextSlice();
}

// --- Counters and telemetry -------------------------------------------------

uint64_t
TorSwitch::GetForwardedCount() const
{
    uint64_t n = 0;
    for (const auto& port : m_uplinks)
    {
        n += port->SentCount();
    }
    return n;
}

uint64_t
TorSwitch::GetDeliveredToHostCount() const
{
    return m_host ? m_host->SentCount() : 0;
}

uint64_t
TorSwitch::GetHeldCount() const
{
    uint64_t n = 0;
    for (const auto& port : m_uplinks)
    {
        n += port->HeldCount();
    }
    return n;
}

std::size_t
TorSwitch::GetQueueDepth(uint32_t slot) const
{
    std::size_t n = 0;
    for (const auto& port : m_uplinks)
    {
        n += port->Depth(slot);
    }
    return n;
}

uint64_t
TorSwitch::GetTotalQueueDepth() const
{
    uint64_t n = m_host ? m_host->TotalDepth() : 0;
    for (const auto& port : m_uplinks)
    {
        n += port->TotalDepth();
    }
    return n;
}

uint64_t
TorSwitch::GetPeakQueueDepth() const
{
    std::size_t peak = m_host ? m_host->TotalDepth() : 0;
    for (const auto& port : m_uplinks)
    {
        for (uint32_t q = 0; q < port->NumQueues(); ++q)
        {
            peak = std::max(peak, port->Depth(q));
        }
    }
    return peak;
}

void
TorSwitch::ScheduleSnapshots(Time interval)
{
    NS_ABORT_MSG_IF(interval < MicroSeconds(1),
                    "TorSwitch: the snapshot interval must be at least 1 us");
    m_snapshotInterval = interval;
    m_snapshotEvent.Cancel();
    EmitSnapshot();
}

void
TorSwitch::EmitSnapshot()
{
    if (m_snapshotListener)
    {
        m_snapshotListener(Simulator::Now().GetMicroSeconds(),
                           m_torId,
                           GetForwardedCount(),
                           GetDeliveredToHostCount(),
                           GetDropCount(),
                           GetTotalQueueDepth(),
                           GetPeakQueueDepth(),
                           GetTotalQueueBytes(),
                           GetPeakQueueBytes(),
                           m_drops.Get(DropReason::BUFFER_FULL),
                           m_fromHost,
                           m_fromUplink,
                           GetHeldCount());
    }
    m_snapshotEvent = Simulator::Schedule(m_snapshotInterval, &TorSwitch::EmitSnapshot, this);
}

void
TorSwitch::DoDispose()
{
    // Counters stay readable: callers look at them after the run. Only events
    // and the reference to the Python listener must go.
    m_sliceEvent.Cancel();
    m_snapshotEvent.Cancel();
    m_snapshotListener = nullptr;
    Object::DoDispose();
}

} // namespace openoptics
} // namespace ns3
