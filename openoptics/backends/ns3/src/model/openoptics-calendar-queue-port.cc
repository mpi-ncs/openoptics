// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#include "openoptics-calendar-queue-port.h"

#include "ns3/abort.h"
#include "ns3/assert.h"
#include "ns3/simulator.h"

#include <algorithm>

namespace ns3
{
namespace openoptics
{

namespace
{
constexpr uint32_t kPppHeaderBytes = 2;
}

Time
WireTime(const DataRate& rate, uint32_t bytes)
{
    return rate.CalculateBytesTxTime(bytes + kPppHeaderBytes);
}

DataRate
GetDeviceRate(Ptr<NetDevice> device)
{
    DataRateValue v;
    device->GetAttribute("DataRate", v);
    return v.Get();
}

CalendarQueuePort::CalendarQueuePort(Ptr<NetDevice> device,
                                     const SliceClock* clock,
                                     SharedBuffer* buffer,
                                     DropFn on_drop)
    : m_device(DynamicCast<PointToPointNetDevice>(device)),
      m_clock(clock),
      m_buffer(buffer),
      m_bufferPort(buffer->AddPort()),
      m_onDrop(std::move(on_drop)),
      m_queues(1)
{
    NS_ABORT_MSG_IF(!m_device, "CalendarQueuePort needs a PointToPointNetDevice");
    m_rate = GetDeviceRate(m_device);
    m_device->TraceConnectWithoutContext("PhyTxEnd",
                                         MakeCallback(&CalendarQueuePort::OnPhyTxEnd, this));
}

CalendarQueuePort::~CalendarQueuePort()
{
    m_finishEvent.Cancel();
    m_device->TraceDisconnectWithoutContext("PhyTxEnd",
                                            MakeCallback(&CalendarQueuePort::OnPhyTxEnd, this));
}

void
CalendarQueuePort::SetNumQueues(uint32_t n)
{
    NS_ABORT_MSG_IF(TotalDepth() > 0, "CalendarQueuePort queues cannot be resized while in use");
    m_queues.assign(std::max(1u, n), Queue{});
}

void
CalendarQueuePort::Enqueue(Ptr<Packet> packet, uint32_t queue)
{
    if (queue >= m_queues.size())
    {
        m_onDrop(DropReason::BAD_ROUTE, packet);
        return;
    }
    const uint32_t bytes = packet->GetSize();
    const Time wire = WireTime(m_rate, bytes);
    if (m_clock && !m_clock->CanEverFit(wire, m_prop))
    {
        // Would sit at the head forever and block everything behind it.
        m_onDrop(DropReason::TOO_BIG_FOR_SLICE, packet);
        return;
    }
    if (!m_buffer->Reserve(m_bufferPort, bytes))
    {
        m_onDrop(DropReason::BUFFER_FULL, packet);
        return;
    }
    m_queues[queue].packets.push_back(packet);
    m_queues[queue].wireTime += wire;
    TrySend();
}

void
CalendarQueuePort::TrySend()
{
    while (!m_busy)
    {
        const Time now = Simulator::Now();
        const int64_t k = IsGated() ? m_clock->IndexAt(now) : 0;
        Queue& q = m_queues[IsGated() ? m_clock->Slot(k) : 0];
        if (q.packets.empty())
        {
            return;
        }
        Ptr<Packet> packet = q.packets.front();
        const uint32_t bytes = packet->GetSize();
        const Time wire = WireTime(m_rate, bytes);
        if (IsGated() && !m_clock->Fits(k, now + m_prop, now + wire + m_prop))
        {
            return; // strict FIFO: keep the head for the next cycle
        }
        q.packets.pop_front();
        q.wireTime -= wire;

        m_busy = true;
        m_sending = packet;
        m_sendingBytes = bytes;
        m_busyUntil = now + wire;
        if (m_device->Send(packet, m_device->GetBroadcast(), /*protocol=*/0x0800))
        {
            ++m_sent;
            return;
        }
        // The device refused it. Undo the send and carry on with the next one.
        m_busy = false;
        m_sending = nullptr;
        packet->RemoveAtStart(packet->GetSize() - bytes); // PPP header, if added
        m_buffer->Release(m_bufferPort, bytes);
        m_onDrop(DropReason::SEND_FAILED, packet);
    }
}

void
CalendarQueuePort::OnPhyTxEnd(Ptr<const Packet> packet)
{
    NS_ASSERT_MSG(m_busy && packet == m_sending,
                  "CalendarQueuePort: something else is sending on this device");
    NS_ASSERT_MSG(Simulator::Now() >= m_busyUntil,
                  "CalendarQueuePort: the device finished earlier than WireTime() says");
    // The last bit is out, so the space is free for a packet arriving now.
    m_buffer->Release(m_bufferPort, m_sendingBytes);
    // The device is still inside TransmitComplete() here and would lose a
    // packet sent from this call, so finish in a fresh event.
    m_finishEvent = Simulator::ScheduleNow(&CalendarQueuePort::FinishSend, this);
}

void
CalendarQueuePort::FinishSend()
{
    m_busy = false;
    m_sending = nullptr;
    TrySend();
}

void
CalendarQueuePort::OnSliceStart(int64_t k)
{
    if (k > 0)
    {
        m_held += m_queues[m_clock->Slot(k - 1)].packets.size();
    }
    TrySend();
}

bool
CalendarQueuePort::CanDrainInOneOpening(uint32_t queue, uint32_t bytes) const
{
    if (queue >= m_queues.size())
    {
        return false;
    }
    if (!IsGated())
    {
        return true;
    }
    const Time now = Simulator::Now();
    const int64_t k = m_clock->IndexAt(now);
    Time budget = m_clock->LaunchBudget(m_prop);
    if (queue == m_clock->Slot(k))
    {
        const Time free = m_busy ? std::max(now, m_busyUntil) : now;
        budget = m_clock->LightEnd(k) - m_prop - free;
    }
    return m_queues[queue].wireTime + WireTime(m_rate, bytes) <= budget;
}

std::size_t
CalendarQueuePort::Depth(uint32_t queue) const
{
    return queue < m_queues.size() ? m_queues[queue].packets.size() : 0;
}

std::size_t
CalendarQueuePort::TotalDepth() const
{
    std::size_t n = 0;
    for (const auto& q : m_queues)
    {
        n += q.packets.size();
    }
    return n;
}

} // namespace openoptics
} // namespace ns3
