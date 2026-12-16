// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_OPTICAL_SWITCH_H
#define OPENOPTICS_OPTICAL_SWITCH_H

#include "openoptics-drop-counter.h"
#include "openoptics-slice-clock.h"

#include "ns3/address.h"
#include "ns3/data-rate.h"
#include "ns3/event-id.h"
#include "ns3/net-device.h"
#include "ns3/nstime.h"
#include "ns3/object.h"
#include "ns3/packet.h"
#include "ns3/ptr.h"

#include <cstdint>
#include <functional>
#include <string>
#include <unordered_map>
#include <vector>

namespace ns3
{
namespace openoptics
{

// An optical circuit switch. Light passes through it: there is no buffer and
// the packet is not transmitted a second time. ns-3 delivers a packet at its
// last bit, so the switch works out when the first bit arrived, uses the
// circuit of that slice, and requires the whole packet to pass while the slice
// is lit.
//
// Output devices are set to 1 Pbps, which makes their transmission time 0 ns
// for any real packet size.
class OpticalSwitch : public Object
{
  public:
    static TypeId GetTypeId();
    OpticalSwitch() = default;
    ~OpticalSwitch() override = default;

    // --- Configuration, before the simulation starts ---
    uint32_t AddPort(Ptr<NetDevice> device);
    void SetSliceDurationUs(uint64_t us);
    void SetNumSlices(uint32_t n);
    void SetGuardbandUs(uint64_t us);

    // --- Schedule ---
    // False, and no change, if another input already uses ``egress_port`` in
    // this slice: one output cannot carry two circuits.
    bool AddScheduleEntry(uint32_t ingress_port, uint32_t slice, uint32_t egress_port);
    void ClearSchedule();
    std::size_t GetScheduleEntryCount() const { return m_circuit.size(); }
    uint32_t LookupSchedule(uint32_t ingress_port, uint32_t slice) const; // UINT32_MAX if none

    // --- Counters ---
    uint64_t GetForwardCount() const { return m_forwarded; }
    uint64_t GetDropCount() const { return m_drops.Total(); }
    uint64_t GetDrops(const std::string& reason) const { return m_drops.Get(reason); }
    std::vector<FlowDrop> GetFlowDrops() const { return m_drops.Flows(); }

    // --- Telemetry --- (see TorSwitch)
    void ScheduleSnapshots(Time interval);
    using SnapshotListener = std::function<
        void(uint64_t /*sim_time_us*/, uint64_t /*forwarded*/, uint64_t /*drops*/)>;
    void SetSnapshotListener(SnapshotListener fn) { m_snapshotListener = std::move(fn); }

  protected:
    void DoDispose() override;

  private:
    void Receive(Ptr<NetDevice> device, Ptr<const Packet> packet, uint16_t protocol,
                 const Address&, const Address& dst, NetDevice::PacketType);
    void EmitSnapshot();
    static uint64_t Key(uint32_t port, uint32_t slice)
    {
        return (static_cast<uint64_t>(port) << 32) | slice;
    }

    struct Port
    {
        Ptr<NetDevice> device;
        DataRate inputRate; // of the sender at the far end of the fibre
    };

    std::vector<Port> m_ports;
    std::unordered_map<Ptr<NetDevice>, uint32_t> m_portIndex;
    std::unordered_map<uint64_t, uint32_t> m_circuit; // (input, slice) -> output
    std::unordered_map<uint64_t, uint32_t> m_input;   // (output, slice) -> input
    SliceClock m_clock;

    uint64_t m_forwarded = 0;
    DropCounter m_drops;

    EventId m_snapshotEvent;
    Time m_snapshotInterval;
    SnapshotListener m_snapshotListener;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_OPTICAL_SWITCH_H
