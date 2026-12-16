---
orphan: true
---

# ns-3 switch architecture

How the ToR and the optical switch work in the ns-3 backend, and why. For usage,
see [the backend guide](../ns3-backend.md).

## Principles

- A packet waits in exactly one place: a queue in the ToR.
- The ToR and the optical switch use the same definition of a slice, the
  guardband, and what fits.
- Every packet is delivered, dropped for a named reason, or still in a queue.

## Structure

```
 host ──P2P──▶ TorSwitch                                        OpticalSwitch
              ├─ TimeFlowTable  tables; packet → (port, slice) or drop reason
              ├─ SharedBuffer   bytes held by this ToR, one limit
              ├─ CalendarQueuePort[host]     1 queue, always open ──P2P──▶ host
              └─ CalendarQueuePort[uplink i] 1 queue per slice ───P2P──▶ port → circuit → port ──▶ ToR
                      │                                                     │
                      └───────────────── SliceClock ────────────────────────┘
```

| Part | Owns | Does not know about |
|---|---|---|
| `SliceClock` | slice length, count, guardband | packets, ports |
| `SharedBuffer` | bytes used, limit, peak | slices, queues |
| `CalendarQueuePort` | its queues, the sending loop, one device | routing, headers |
| `TimeFlowTable` | tables, header parsing and rewriting | queues, time (the slice is passed in) |
| `DropCounter` | drops by reason and by flow | why a packet was dropped |
| `TorSwitch` | the parts above, counters | how they work inside |
| `OpticalSwitch` | circuit schedule, counters | queues: it has none |

`TorSwitch` and `OpticalSwitch` are `ns3::Object`s aggregated to a node. An ns-3
`Application` would model a program on a host. Links are stock
`PointToPointNetDevice`s.

## SliceClock

```
slice k:   |<-------- light -------->|<- guardband ->|
         Start(k)                LightEnd(k)      Start(k+1)
```

A check always names the slice it is for. Near a boundary a packet can fit the
next slice and still be on the wrong circuit.

- **ToR, before sending from slice k's queue:** the first and last bit must reach
  the optical switch within slice k's light window. A ToR never sends before its
  slice starts.
- **Optical switch:** the slice is the one in which the first bit arrives. The
  last bit must arrive within the same light window.
- **Arrival slice, used for routing:** the current slice while
  `now + propagation < LightEnd`, otherwise the next. Mininet has the same rule.
- **One slice and no guardband:** the circuits never change, so slices do not
  limit sending. With a guardband they do, and the user is warned.

## CalendarQueuePort

Uplinks have one FIFO per slice and a clock. The host port has one FIFO and is
always open. `TrySend()` runs at slice start, on enqueue, and when a transmission
ends. It sends the head of the open queue if the link is idle and the packet
still fits.

- **One packet at a time.** The device's own queue stays empty, so no packet is
  lost or delayed where the ToR cannot see it. This is why ToRs have no IP stack.
- **The device says when it is free,** through its `PhyTxEnd` trace. The trace
  fires before the device accepts another packet, so the next send happens in a
  new event at the same time.
- **Strict FIFO.** If the head does not fit in what is left of the slice, the
  queue waits for the next cycle, even if a smaller packet behind it would fit.
- **A packet that can never fit in a slice** is dropped on enqueue. It would
  block its queue forever.

## SharedBuffer

One byte limit per ToR across all slices, uplinks and the host port, 64 MB by
default as on a Tofino 2. Each output port is guaranteed 4 KB of it, so a blocked
uplink cannot stop packets to the ToR's own host. If the buffer is smaller than
8 KB per port, half of it is split evenly as the guarantee.

## TimeFlowTable

- **No entry for the arrival slice:** try the following slices in order.
- **Late packets.** A packet can arrive while its slice is open but too late for
  its last bit. By default it waits a full cycle. With `admission_control=True`,
  per-hop routing takes the entry of the next slice with room, and the original
  one if there is none. A full slice is handled the same way. Source-routed
  packets always wait for their planned slice.
- **Random VLB** picks among the uplinks that have a circuit in the slice.
- **No hop limit.** Loops are a property of the routing. The ToR follows the
  tables.

## OpticalSwitch

It has no buffer and does not transmit a packet a second time: its output devices
run at 1 Pbps, which makes their transmission time 0 ns. Connecting two inputs to
one output in the same slice is an error.

## Counting

- For each ToR: `received = sent + dropped + queued`. A packet being transmitted
  counts as sent.
- FlowMonitor counts IP packets; switches count frames. One IP packet can be
  several fragments, so the two are reported separately and never subtracted.
- FlowMonitor calls a packet lost after 10 s. A ToR may hold one for longer, so
  the backend raises that limit past the end of the run.

## Comparing with older results

Before this design, ToRs dropped packets they had room for, and the optical
switch transmitted each packet a second time. Compared with those results,
overload shows up as delay instead of loss, and each optical hop is one
transmission time shorter.

## Where later features go

- **Traffic-aware mode:** a controller-driven gate in place of `SliceClock` in
  `CalendarQueuePort`.
- **Clock skew:** an offset in each ToR's `SliceClock`.
- **Several hosts per ToR:** more host `CalendarQueuePort`s.
- **Per-queue thresholds:** inside `SharedBuffer::Reserve`.
