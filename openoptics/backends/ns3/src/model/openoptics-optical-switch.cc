// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#include "openoptics-optical-switch.h"

#include "openoptics-calendar-queue-port.h"

#include "ns3/abort.h"
#include "ns3/channel.h"
#include "ns3/node.h"
#include "ns3/simulator.h"

namespace ns3
{
namespace openoptics
{

NS_OBJECT_ENSURE_REGISTERED(OpticalSwitch);

TypeId
OpticalSwitch::GetTypeId()
{
    static TypeId tid = TypeId("ns3::openoptics::OpticalSwitch")
                            .SetParent<Object>()
                            .SetGroupName("OpenOptics")
                            .AddConstructor<OpticalSwitch>();
    return tid;
}

uint32_t
OpticalSwitch::AddPort(Ptr<NetDevice> device)
{
    Ptr<Channel> link = device->GetChannel();
    NS_ABORT_MSG_IF(!link || link->GetNDevices() != 2,
                    "OpticalSwitch: connect both ends of the link before AddPort");
    Port port;
    port.device = device;
    port.inputRate =
        GetDeviceRate(link->GetDevice(0) == device ? link->GetDevice(1) : link->GetDevice(0));
    device->SetAttribute("DataRate", DataRateValue(DataRate(1000000000000000ULL)));

    const uint32_t index = m_ports.size();
    m_ports.push_back(port);
    m_portIndex[device] = index;
    device->GetNode()->RegisterProtocolHandler(MakeCallback(&OpticalSwitch::Receive, this),
                                               /*protocol=*/0,
                                               device,
                                               /*promiscuous=*/true);
    return index;
}

void
OpticalSwitch::SetSliceDurationUs(uint64_t us)
{
    m_clock.SetSliceDuration(MicroSeconds(us));
}

void
OpticalSwitch::SetNumSlices(uint32_t n)
{
    m_clock.SetNumSlices(n);
}

void
OpticalSwitch::SetGuardbandUs(uint64_t us)
{
    m_clock.SetGuardband(MicroSeconds(us));
}

bool
OpticalSwitch::AddScheduleEntry(uint32_t ingress_port, uint32_t slice, uint32_t egress_port)
{
    auto owner = m_input.find(Key(egress_port, slice));
    if (owner != m_input.end() && owner->second != ingress_port)
    {
        return false;
    }
    auto old = m_circuit.find(Key(ingress_port, slice));
    if (old != m_circuit.end())
    {
        m_input.erase(Key(old->second, slice));
    }
    m_circuit[Key(ingress_port, slice)] = egress_port;
    m_input[Key(egress_port, slice)] = ingress_port;
    return true;
}

void
OpticalSwitch::ClearSchedule()
{
    m_circuit.clear();
    m_input.clear();
}

uint32_t
OpticalSwitch::LookupSchedule(uint32_t ingress_port, uint32_t slice) const
{
    auto it = m_circuit.find(Key(ingress_port, slice));
    return it == m_circuit.end() ? UINT32_MAX : it->second;
}

void
OpticalSwitch::Receive(Ptr<NetDevice> device,
                       Ptr<const Packet> packet,
                       uint16_t protocol,
                       const Address&,
                       const Address& dst,
                       NetDevice::PacketType)
{
    const uint32_t in = m_portIndex.at(device);
    const Time last = Simulator::Now();
    const Time first = last - WireTime(m_ports[in].inputRate, packet->GetSize());
    const int64_t k = m_clock.IndexAt(first);

    if (!m_clock.Fits(k, first, last))
    {
        m_drops.Record(DropReason::DARK, packet, true);
        return;
    }
    const uint32_t out = LookupSchedule(in, m_clock.Slot(k));
    if (out >= m_ports.size())
    {
        m_drops.Record(DropReason::NO_CIRCUIT, packet, true);
        return;
    }
    if (!m_ports[out].device->Send(packet->Copy(), dst, protocol))
    {
        m_drops.Record(DropReason::SEND_FAILED, packet, true);
        return;
    }
    ++m_forwarded;
}

void
OpticalSwitch::ScheduleSnapshots(Time interval)
{
    NS_ABORT_MSG_IF(interval < MicroSeconds(1),
                    "OpticalSwitch: the snapshot interval must be at least 1 us");
    m_snapshotInterval = interval;
    m_snapshotEvent.Cancel();
    EmitSnapshot();
}

void
OpticalSwitch::EmitSnapshot()
{
    if (m_snapshotListener)
    {
        m_snapshotListener(Simulator::Now().GetMicroSeconds(), m_forwarded, m_drops.Total());
    }
    m_snapshotEvent = Simulator::Schedule(m_snapshotInterval, &OpticalSwitch::EmitSnapshot, this);
}

void
OpticalSwitch::DoDispose()
{
    m_snapshotEvent.Cancel();
    m_snapshotListener = nullptr;
    Object::DoDispose();
}

} // namespace openoptics
} // namespace ns3
