// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_CALENDAR_QUEUE_PORT_H
#define OPENOPTICS_CALENDAR_QUEUE_PORT_H

#include "openoptics-drop-counter.h"
#include "openoptics-shared-buffer.h"
#include "openoptics-slice-clock.h"

#include "ns3/data-rate.h"
#include "ns3/event-id.h"
#include "ns3/net-device.h"
#include "ns3/nstime.h"
#include "ns3/packet.h"
#include "ns3/point-to-point-net-device.h"
#include "ns3/ptr.h"

#include <cstdint>
#include <deque>
#include <functional>
#include <vector>

namespace ns3
{
namespace openoptics
{

// Transmission time, including the PPP header PointToPointNetDevice adds.
Time WireTime(const DataRate& rate, uint32_t bytes);
DataRate GetDeviceRate(Ptr<NetDevice> device);

// One output port of a ToR: its calendar queue and the loop that empties it.
//
//   * Uplinks have one FIFO per schedule slot and a clock. Only the current
//     slot's queue is served, and only while a packet can cross the optical
//     switch before the slice goes dark.
//   * The host port has one FIFO and no clock: it is always open.
//
// Packets are handed to the device one at a time, so none wait in the device's
// own queue. The port must be the only sender on its device.
class CalendarQueuePort
{
  public:
    using DropFn = std::function<void(DropReason, Ptr<const Packet>)>;

    // ``clock`` may be null for an always-open port. ``clock`` and ``buffer``
    // must outlive the port.
    CalendarQueuePort(Ptr<NetDevice> device,
                      const SliceClock* clock,
                      SharedBuffer* buffer,
                      DropFn on_drop);
    ~CalendarQueuePort();
    CalendarQueuePort(const CalendarQueuePort&) = delete;
    CalendarQueuePort& operator=(const CalendarQueuePort&) = delete;

    void SetNumQueues(uint32_t n);
    // Delay from this port to the optical switch.
    void SetPropagationDelay(Time prop) { m_prop = prop; }

    void Enqueue(Ptr<Packet> packet, uint32_t queue);

    // Start sending if the link is idle and the open queue's head fits now.
    // Safe to call at any time.
    void TrySend();

    void OnSliceStart(int64_t k);

    // Admission control: could ``queue`` send everything it holds plus this
    // packet in a single opening?
    bool CanDrainInOneOpening(uint32_t queue, uint32_t bytes) const;

    std::size_t Depth(uint32_t queue) const;
    std::size_t TotalDepth() const;
    std::size_t NumQueues() const { return m_queues.size(); }
    uint64_t SentCount() const { return m_sent; }
    // Times a packet was still queued when its slice ended. A packet that waits
    // three cycles counts three times.
    uint64_t HeldCount() const { return m_held; }

  private:
    struct Queue
    {
        std::deque<Ptr<Packet>> packets;
        Time wireTime; // sum over ``packets``
    };

    void OnPhyTxEnd(Ptr<const Packet> packet);
    void FinishSend();
    bool IsGated() const { return m_clock && m_clock->IsGated(); }

    Ptr<PointToPointNetDevice> m_device;
    DataRate m_rate;
    const SliceClock* m_clock;
    SharedBuffer* m_buffer;
    uint32_t m_bufferPort;
    DropFn m_onDrop;
    Time m_prop;

    std::vector<Queue> m_queues;

    bool m_busy = false;
    Ptr<const Packet> m_sending;
    uint32_t m_sendingBytes = 0;
    Time m_busyUntil;
    EventId m_finishEvent;

    uint64_t m_sent = 0;
    uint64_t m_held = 0;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_CALENDAR_QUEUE_PORT_H
