---
orphan: true
---

# ns-3 switch architecture

Status: implemented. Sections 1 and 6 describe the code it replaced.

## 1. Why change it

The current ToR and OCS models produce wrong results under load. All of these
were measured on the current code unless marked otherwise.

| # | Problem | Evidence | Root cause |
|---|---|---|---|
| 1 | Uplink drops packets the ToR has room for | 100 Mbps UDP, default settings: 3,660 sent, 2,228 received | `DrainSlice()` hands a whole slice to the device at one instant; the device queue holds 100 packets |
| 2 | Host port drops packets and counts them as delivered | 22,488 "delivered", 20,133 received, 0 drops reported | Same hidden queue; the result of `Send()` is ignored |
| 3 | Packets leave too late in the slice | 2,040 of 108,748 hit the guardband; with no guardband, 2,270 took the wrong circuit | The ToR keeps its own link clock, which misses 2 bytes per packet |
| 4 | Leftover packets are dropped, not held | By design of `DrainSlice()` | The fate of the whole queue is decided when the slice opens |
| 5 | One oversized packet blocks its queue forever | 100 cycles, 0 forwarded, 0 drops | Nothing rejects a packet that can never fit |
| 6 | The OCS serializes each packet a second time | 824.7 us one-way instead of 422.3 us at 20 Mbps | The OCS is modelled as a store-and-forward switch |
| 7 | The OCS counts failed sends as forwarded | From the code | The result of `Send()` is ignored |
| 8 | Loss is reported as 0 | 10 sent, 10 dropped, `lost=0` | FlowMonitor only counts loss after 10 s |
| 9 | Packets arriving in the guardband are looked up under the closing slice | From the code; Mininet uses the next slice | ns-3 and Mininet define the arrival slice differently |

They share three causes: **two components each think they own the queue, two
components each keep their own clock, and drops are not all counted.**

## 2. Goals

- A packet waits in exactly one place, which the ToR controls and counts.
- A backlog may span many slices and cycles. A packet is dropped only for a
  named reason.
- The ToR and OCS use the same definition of slice, guardband and "fits".
- Every packet can be found: delivered, dropped for a named reason, or in a queue.
- Each part can be tested without building a whole network.

Not goals: traffic-aware mode, several hosts per ToR, per-queue buffer
thresholds, clock skew between ToRs. Section 7 says where they would go.
The public Python API does not change.

## 3. Structure

```
 host ──P2P──▶ TorSwitch                                        OpticalSwitch
              ├─ Forwarder      tables; packet → (port, slice) or drop reason
              ├─ SharedBuffer   bytes held by this ToR, one limit
              ├─ EgressPort[host]     1 queue, always open ──P2P──▶ host
              └─ EgressPort[uplink i] 1 queue per slice ───P2P──▶ port → circuit → port ──▶ ToR
                      │                                              │
                      └────────────── SliceClock ────────────────────┘
```

| Part | Kind | Owns | Does not know about |
|---|---|---|---|
| `SliceClock` | plain class | slice length, count, guardband | packets, ports |
| `SharedBuffer` | plain class | bytes used, limit, peak | slices, ports |
| `EgressPort` | plain class | its queues, the sending loop, one device | routing, headers |
| `Forwarder` | plain class | tables, header parsing and rewriting | queues, time (the slice is passed in) |
| `TorSwitch` | `ns3::Object` on the node | the parts above, counters | how any of them work inside |
| `OpticalSwitch` | `ns3::Object` on the node | circuit schedule, counters | queues: it has none |

`TorSwitch` and `OpticalSwitch` replace `TorApp` and `OcsApp`. An ns-3
`Application` models a program on a host; a switch is part of the node, so it
is aggregated to the node and starts in `DoInitialize()`.

Links stay stock `PointToPointNetDevice`s. A custom device would add about 20
methods of boilerplate and gain nothing while the device never holds more than
the packet being sent.

## 4. Behaviour

### 4.1 SliceClock

All times are `ns3::Time` (ns). Truncation to microseconds goes away.

```
slice k:   |<-------- light -------->|<- guardband ->|
         Start(k)                LightEnd(k)      Start(k+1)

SliceAt(t)                   absolute slice number at time t
Fits(k, first, last)         Start(k) <= first and last <= LightEnd(k)
LaunchBudget()               slice - guardband - prop: the longest a packet can take
```

The check always names the slice it is for. "Both ends lie in some slice" is not
enough: near a boundary a packet can fit the *next* slice perfectly and still be
on the wrong circuit.

- **ToR, before sending from the queue of slice k:**
  `Fits(k, now + prop, now + tx + prop)`. A ToR never sends before its slice
  starts.
- **OCS, on arrival:** the slice comes from the **first** bit,
  `k = SliceAt(now - tx)`, then `Fits(k, now - tx, now)`. A packet that ends
  exactly at the slice edge therefore still uses the circuit it started on.

**Arrival slice.** The current slice while a packet can still be sent in it
(`t + prop < LightEnd`), otherwise the next one. This is Mininet's rule, which
advances the ingress slice by its guardband and link delay.

**One slice (static topology).** Circuits never change, so with a guardband of 0
slices do not limit sending. A non-zero guardband is applied as configured, but
`BaseNetwork` warns, because it blocks traffic for no reason and the default is
25 ms. The warning says to set `guardband_us=0`. Traffic-aware networks also have
one slice but do change circuits, so they are exempt.

### 4.2 EgressPort

One class, two configurations: uplinks have one FIFO per slice and a clock; the
host port has one FIFO and is always open.

```
Enqueue(pkt, q):
    if tx(pkt) > LaunchBudget():             drop TOO_BIG_FOR_SLICE, warn (4.7)
    if not buffer.Reserve(port, size):       drop BUFFER_FULL
    queue[q].push(pkt); TrySend()

TrySend():
    if busy: return
    q = open queue (clock slice, or 0 for the host port)
    if queue[q] is empty or its head does not fit now: return
    pkt = pop(queue[q]); busy = true
    if not device.Send(pkt):                 # should never happen
        busy = false; buffer.Release(size); count one SEND_FAILED

OnTxEnd():                      # the device's own PhyTxEnd trace
    buffer.Release(size)
    in a new event at the same time:  busy = false; TrySend()
```

- **Triggers:** slice start, enqueue, transmission end. All call `TrySend()`,
  which is safe to call at any time.
- **The device says when it is free.** There is no second link clock to drift.
  `PhyTxEnd` fires before the device clears its current packet, so the handler
  uses `ScheduleNow` instead of sending from inside the callback.
- **The port is the only writer to its device.** Anything else sending on it
  would bring the hidden queue back. ToRs therefore no longer get an IP stack;
  hosts keep theirs, including its traffic control. The port asserts that the
  completed packet is the one it sent.
- **tx(pkt)** uses the device's `DataRate` and includes the 2-byte PPP header. A
  debug assertion compares it with the real `PhyTxEnd` time.
- **Strict FIFO per uplink and slice.** If the head does not fit in what is left
  of the slice, the queue waits, even if a smaller packet behind it would fit.
  Packets of one flow can still overtake each other when routing puts them in
  different slices or uplinks.
- **Leftovers** stay at the head for the same slice in the next cycle. Remaining
  source-route hops stay valid because the schedule repeats every cycle.
- **A packet occupies the buffer until its last bit is sent.**

### 4.3 SharedBuffer

One byte limit per ToR across all uplinks, slices and the host port. The option
stays `cq_buffer_bytes`; the default goes from 1 MB to 64 MB, the size of the
Tofino 2 shared packet buffer. At 1 Gbps this is about 0.5 s of traffic, so the
docs must tell TCP users to consider a smaller value.

Each output port has a guaranteed 4 KB, taken from the total. Without it, one blocked uplink could fill
the buffer and stop packets for the ToR's own host, including TCP ACKs, while the
host port sits idle. If the buffer is smaller than 8 KB per port, half of it is
split evenly between the ports as their guarantee.

### 4.4 Forwarder

`Decide(packet, ingress, arrivalSlice)` returns either `(port, slice, packet)` or
a drop reason. It has no side effects beyond the random choice for VLB, so every
routing case can be tested as input and output. It checks the hop count against
the packet size before reading the source-route header.

**Late packets.** HoHo and k-shortest-path may plan two hops in one slice, and the
second can be missed. A packet that arrives when nothing can be sent in the slice
any more is routed by the next slice's entry (4.1). One that arrives a little
earlier, but too late for its own last bit, keeps the current slice's entry. By
default it then waits a full cycle for that slice; with admission control on, it
takes the entry of the next slice with room. Source-routed packets always wait for
their planned slice.

With per-hop routing, some schedules can send a late packet back and forth. That
is a property of the routing, so the switch follows the tables and sets no hop
limit. The docs mention it and point to source routing.

**Missing entries.** Some algorithms leave out slices. If there is no entry for
the arrival slice, the forwarder tries the following slices in order, meaning
"wait, then route". `NO_ROUTE` means no slice has an entry.

**Random VLB** picks only among uplinks that have a circuit in the chosen slice.

**Admission control** (`admission_control=True`) stays optional. It applies to a
packet that cannot leave in its slice, whether the slice is full or it came too
late: walk the later arrival slices and take the first whose queue can drain in
one opening. If none can, use the original entry and hold the packet, so a full
buffer is the only capacity drop.

### 4.5 OpticalSwitch

An optical switch has no buffer and does not re-send packets.

- Its output devices run at 1 Pbps, so the packet is serialized once, by the ToR.
  Measured: the one-way delay falls by exactly one transmission time. Frames up to
  9,000 bytes take 0 ns at this rate. A custom channel would be purer, but needs a custom device.
- On arrival: no circuit → drop `NO_CIRCUIT`; `Fits` is false → drop `DARK`;
  otherwise send. A failed send is counted as a drop.
- Two inputs mapped to one output in the same slice is a schedule error and is
  rejected when the entry is added.

### 4.6 Counters and loss

- One `DropReason` enum and one array of counters replace the 17 separate
  counters. The total is the sum of the array, so it cannot disagree.
- Each switch can check its own books at any time:
  `received = sent out + dropped + queued + being sent`, where the last two are
  read from the queues, not calculated from the others.
- `ovfl_drops` goes away. `held_packets` (packets still queued when their slice
  closes) replaces it in the report and dashboard.
- FlowMonitor and the switches count different things: FlowMonitor counts IP
  packets, a switch counts frames, and one fragmented packet can be six frames.
  They are reported side by side and never subtracted from each other.
  - `lost_packets` keeps its FlowMonitor meaning. Its 10 s timeout is raised past
    the end of the run, so a packet held for many cycles is not called lost.
  - New `undelivered_packets = tx - rx`. The report's loss percentage uses this.
  - New switch drops per flow, by reason, in frames. Later fragments carry no
    port numbers, so only the first fragment is matched to its flow.
- Snapshots keep their current fields and cadence. The interval must be at least
  1 us.
- `DoDispose()` cancels events and disconnects callbacks. `BaseNetwork.start()`
  cleans up even if the run raises.

### 4.7 Warning about packets that are too big

A packet that needs longer than one light window can never be sent, so the user
should hear about it as early as possible:

1. **At setup:** if a full-size packet (1,500-byte MTU plus headers) does not
   fit, warn with the largest size that does, and name the options that change
   it: slice duration, guardband, link delay and link bandwidth.
2. **When traffic is installed:** if a UDP flow's packet size is too big, warn
   and name the flow.
3. **During the run:** the first such drop on each ToR is logged, every one is
   counted as `TOO_BIG_FOR_SLICE`, and the final report repeats the warning with
   the total.

These are warnings, not errors: a run with smaller packets is still valid.

## 5. Tests

Each test targets a way the design can fail. "Break it" is the deliberate fault
that must turn the test red.

| Test | Break it by |
|---|---|
| Backlog of 3 slices: all arrive, in order, over 3+ cycles | Dropping leftovers |
| Random traffic over many seeds, each packet with its own ID: every ID is found exactly once, at its receiver, in a drop record or in a queue | Ignoring one `Send()` result |
| Packet 1 ns either side of each slice edge, both event orders: it takes the circuit of the slice it was queued for | Checking "fits some slice" |
| Packet 1 ns too late for its slice: waits a cycle by default, takes the next slice's route with admission control, waits if there is no other route | Ignoring the packet's own transmission time |
| Source-routed packet late for its second hop: waits for the planned slice | Routing it again |
| Topology redeployed with another number of slices before the run: everything arrives; during the run: an error | Not telling the switches |
| One uplink blocked and the buffer full: the host still receives its packets | Removing the guaranteed share |
| A failed send followed by a good one: one drop, then delivered | Leaving `busy` set |
| TCP transfer through a congested uplink: the exact number of bytes reaches the application | Dropping one direction |
| Source-route header cut short: dropped and counted, no crash | Removing the size check |
| Packets swept across the slice edge in 1 ns steps, physical and modelled rates equal: every packet sent is accepted by the OCS | Removing 2 bytes from `tx()` |
| Saturated slice of 64-byte packets: 0 OCS drops and the link is busy for the whole window minus one packet | Closing the window early or late |
| Small buffer: exactly the packets that do not fit are dropped, as `BUFFER_FULL` | Releasing bytes at the start of sending |
| Oversized packet, then a small one: the first is dropped, the second delivered | Removing the size check |
| Packet size one byte under and one byte over the limit: no warning, then a warning at setup or install, and in the report | Leaving the headers out of the size |
| Two uplinks into one host: no silent loss | Sending to the host device directly |
| Distinct packets over each uplink, both directions: the right host gets each | Wiring OCS ports in the wrong order |
| One-way delay equals the calculated value exactly | Re-serializing at the OCS |
| One slice with a non-zero guardband warns; with 0 there is no warning and the link can be kept fully busy | Gating a static topology |
| Packet arriving in the guardband uses the next slice's route | Using the current slice |
| Two runs in one process, the first one failing midway | Skipping cleanup on error |

## 6. Migration

The plan below was carried out as one change, because the new switches replace
the old ones completely and the steps in between would have needed throwaway
code.

1. Add `SliceClock`, `SharedBuffer` and `EgressPort` with their own tests.
2. Switch the ToR and the OCS to `SliceClock` and the 1 Pbps output together, so
   both sides always agree on timing.
3. Move the uplinks and host port to `EgressPort`; delete `DrainSlice()`,
   `m_linkFreeAt` and the per-slot byte counters; remove the ToR IP stack.
4. Split out `Forwarder`; add the arrival-slice rule and fallbacks.
5. Replace the counters, flow stats, report and dashboard fields.
6. Rename to `TorSwitch`/`OpticalSwitch`, change the buffer default, update docs.

Results will change: overload shows up as delay instead of loss, and every OCS
hop gets one transmission time shorter. The release notes must say so.

## 7. Where later features go

- **Traffic-aware mode:** `EgressPort` asks the clock which queue is open and
  when it closes. A controller-driven gate can answer the same two questions.
- **Clock skew:** a per-ToR offset in that ToR's `SliceClock`. The OCS check is
  independent, so skew would show up as `DARK` drops.
- **Several hosts per ToR:** more host `EgressPort`s.
- **Per-queue thresholds beyond the guaranteed share:** inside `SharedBuffer::Reserve`.

## 8. Decisions made

1. **Admission control with every slice full:** hold the packet.
2. **Queue order:** strict FIFO. Smaller packets do not pass a head that does not
   fit. Warn when a packet is too big for any slice (4.7).
3. **Default buffer:** fixed at 64 MB per ToR, configurable with
   `cq_buffer_bytes`.
4. **Name:** `OpticalSwitch`, not `OcsSwitch`, since OCS already means optical
   circuit switch.
5. **Static topologies:** the guardband still applies, with a warning if it is
   not 0.
6. **Routing loops:** no hop limit. Loops are the routing algorithm's concern.
7. **Guaranteed buffer share:** 4 KB per output port, as in HPCC's `SwitchMmu`;
   the rest is fully shared.
