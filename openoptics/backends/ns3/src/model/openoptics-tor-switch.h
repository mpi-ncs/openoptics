// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_TOR_SWITCH_H
#define OPENOPTICS_TOR_SWITCH_H

#include "openoptics-drop-counter.h"
#include "openoptics-calendar-queue-port.h"
#include "openoptics-time-flow-table.h"
#include "openoptics-shared-buffer.h"
#include "openoptics-slice-clock.h"

#include "ns3/address.h"
#include "ns3/event-id.h"
#include "ns3/net-device.h"
#include "ns3/nstime.h"
#include "ns3/object.h"
#include "ns3/packet.h"
#include "ns3/ptr.h"

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

namespace ns3
{
namespace openoptics
{

// A top-of-rack switch. Aggregate it to a node, configure it, then run.
//
//   device -> TimeFlowTable -> CalendarQueuePort -> device
//                                      |
//                       SharedBuffer --+-- SliceClock
//
// The node must not have an IP stack: it would also send on these devices.
// See docs/design/ns3-switch-architecture.md.
class TorSwitch : public Object
{
  public:
    static TypeId GetTypeId();
    TorSwitch() = default;
    ~TorSwitch() override = default;

    // --- Configuration, before the simulation starts ---
    void SetTorId(uint32_t tor_id);
    void SetSliceDurationUs(uint64_t us);
    void SetNumSlices(uint32_t n);
    void SetGuardbandUs(uint64_t us);
    // ToR to optical switch. Link rates are read from the devices.
    void SetUplinkPropagationDelayUs(uint64_t us);
    void SetBufferBytes(uint64_t bytes);
    void SetVerifySrCurNode(bool on);
    void SetAdmissionControl(bool on);
    void SetHostDevice(Ptr<NetDevice> device);
    uint32_t AddUplinkDevice(Ptr<NetDevice> device);

    // --- Tables, programmed by the Python backend ---
    void AddIpToDst(const std::string& ip, uint32_t dst_node);
    void AddArriveAtDst(uint32_t dst_node, uint32_t host_port);
    void AddPerHopEntry(uint32_t dst_node, uint32_t arrival_ts, uint32_t cur_node,
                        uint32_t send_ts, uint32_t send_port);
    void AddCalPortSliceToNode(uint32_t dst_node, uint32_t arrival_ts, uint32_t send_port,
                               uint32_t send_ts);
    void AddSourceRoutingEntry(uint32_t dst_node, uint32_t arrival_ts,
                               const std::vector<OpenOpticsSourceRouteHeader::Hop>& hops);
    void ClearIpToDst() { m_table.ipToDst.clear(); }
    void ClearArriveAtDst() { m_table.arriveAtDst.clear(); }
    void ClearPerHop() { m_table.perHop.clear(); }
    void ClearCalPortSliceToNode() { m_table.ClearDirectToNode(); }
    void ClearSourceRouting() { m_table.sourceRoutes.clear(); }
    std::size_t GetIpToDstEntryCount() const { return m_table.ipToDst.size(); }
    std::size_t GetArriveAtDstEntryCount() const { return m_table.arriveAtDst.size(); }
    std::size_t GetPerHopEntryCount() const { return m_table.perHop.size(); }
    std::size_t GetCalPortSliceToNodeEntryCount() const { return m_table.DirectToNodeCount(); }
    std::size_t GetSourceRoutingEntryCount() const { return m_table.sourceRoutes.size(); }
    uint32_t GetLongestSourceRoute() const { return m_table.LongestSourceRoute(); }

    // --- Counters ---
    // At any time:
    //   from host + from uplink = forwarded + delivered + drops + queued
    uint64_t GetIngressFromHostCount() const { return m_fromHost; }
    uint64_t GetIngressFromUplinkCount() const { return m_fromUplink; }
    uint64_t GetForwardedCount() const;       // sent on an uplink
    uint64_t GetDeliveredToHostCount() const; // sent to the host
    uint64_t GetDropCount() const { return m_drops.Total(); }
    uint64_t GetDrops(const std::string& reason) const { return m_drops.Get(reason); }
    std::vector<FlowDrop> GetFlowDrops() const { return m_drops.Flows(); }
    static std::vector<std::string> GetDropReasons() { return DropCounter::Names(); }
    uint64_t GetHeldCount() const; // see CalendarQueuePort::HeldCount

    std::size_t GetQueueDepth(uint32_t slot) const; // waiting for one slot, all uplinks
    uint64_t GetTotalQueueDepth() const;            // waiting on any port
    uint64_t GetPeakQueueDepth() const;             // longest single slot queue now
    uint64_t GetTotalQueueBytes() const { return m_buffer.Used(); } // includes packets being sent
    uint64_t GetPeakQueueBytes() const { return m_buffer.Peak(); }

    // --- Telemetry ---
    // Report now and then every ``interval`` (at least 1 us).
    void ScheduleSnapshots(Time interval);
    // std::function because cppyy cannot pass Python callables to MakeCallback.
    using SnapshotListener = std::function<void(uint64_t /*sim_time_us*/,
                                                uint32_t /*tor_id*/,
                                                uint64_t /*forwarded*/,
                                                uint64_t /*delivered*/,
                                                uint64_t /*drops*/,
                                                uint64_t /*total_queue_depth*/,
                                                uint64_t /*peak_queue_depth*/,
                                                uint64_t /*total_queue_bytes*/,
                                                uint64_t /*peak_queue_bytes*/,
                                                uint64_t /*held*/)>;
    void SetSnapshotListener(SnapshotListener fn) { m_snapshotListener = std::move(fn); }

  protected:
    void DoInitialize() override;
    void DoDispose() override;

  private:
    void ReceiveFromHost(Ptr<NetDevice>, Ptr<const Packet>, uint16_t protocol, const Address&,
                         const Address&, NetDevice::PacketType);
    void ReceiveFromUplink(Ptr<NetDevice>, Ptr<const Packet>, uint16_t protocol, const Address&,
                           const Address&, NetDevice::PacketType);
    void Apply(const TimeFlowTable::Decision& decision, Ptr<const Packet> original, bool tunnelled);
    uint32_t ArrivalSlot() const;
    void OnSliceStart();
    void ScheduleNextSlice();
    void EmitSnapshot();
    CalendarQueuePort::DropFn DropHandler(bool tunnelled);

    uint32_t m_torId = 0;
    Time m_prop;
    SliceClock m_clock;
    SharedBuffer m_buffer;
    TimeFlowTable m_table;
    DropCounter m_drops;
    std::unique_ptr<CalendarQueuePort> m_host;
    std::vector<std::unique_ptr<CalendarQueuePort>> m_uplinks;

    uint64_t m_fromHost = 0;
    uint64_t m_fromUplink = 0;
    bool m_warnedTooBig = false;

    EventId m_sliceEvent;
    EventId m_snapshotEvent;
    Time m_snapshotInterval;
    SnapshotListener m_snapshotListener;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_TOR_SWITCH_H
