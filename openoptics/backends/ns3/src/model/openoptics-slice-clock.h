// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_SLICE_CLOCK_H
#define OPENOPTICS_SLICE_CLOCK_H

#include "ns3/assert.h"
#include "ns3/nstime.h"

#include <cstdint>

namespace ns3
{
namespace openoptics
{

// Slices, guardband and what fits in them. Used by the ToR, the optical switch
// and the Python backend.
//
//   slice k:   |<-------- light -------->|<- guardband ->|
//           Start(k)                 LightEnd(k)     Start(k+1)
//
// ``k`` is an absolute slice number that never wraps; ``Slot(k)`` is its
// position in the repeating schedule. All arithmetic is in nanoseconds.
class SliceClock
{
  public:
    void SetSliceDuration(Time d) { m_slice = d.GetNanoSeconds(); }
    void SetNumSlices(uint32_t n) { m_numSlices = n > 0 ? n : 1; }
    void SetGuardband(Time g) { m_guardband = g.GetNanoSeconds(); }

    uint32_t NumSlices() const { return m_numSlices; }
    bool IsConfigured() const { return m_slice > 0; }

    // False for a static topology with no guardband: the circuits never
    // change, so slice boundaries mean nothing.
    bool IsGated() const { return m_numSlices > 1 || m_guardband > 0; }

    int64_t IndexAt(Time t) const
    {
        NS_ASSERT_MSG(m_slice > 0, "SliceClock used before SetSliceDuration");
        return t.GetNanoSeconds() / m_slice;
    }

    uint32_t Slot(int64_t k) const { return static_cast<uint32_t>(k % m_numSlices); }
    Time Start(int64_t k) const { return NanoSeconds(k * m_slice); }
    Time LightEnd(int64_t k) const { return NanoSeconds((k + 1) * m_slice - m_guardband); }

    // Is a packet whose first and last bits cross the switch at these times
    // inside slice k's light window? The caller names the slice: fitting some
    // slice is not enough, it must be the one the circuit was chosen for.
    bool Fits(int64_t k, Time first, Time last) const
    {
        return !IsGated() || (first >= Start(k) && last <= LightEnd(k));
    }

    // Longest transmission a ToR can ever start and finish in one slice, given
    // that it never launches before the slice starts. May be negative.
    Time LaunchBudget(Time prop) const
    {
        return NanoSeconds(m_slice - m_guardband) - prop;
    }

    // Could a packet with this transmission time ever be sent?
    bool CanEverFit(Time wire, Time prop) const
    {
        return !IsGated() || wire <= LaunchBudget(prop);
    }

    // Schedule slot used to route a packet arriving at a ToR at ``t``: the
    // current one while packets can still be launched in it, else the next.
    uint32_t ArrivalSlot(Time t, Time prop) const
    {
        int64_t k = IndexAt(t);
        if (IsGated() && t + prop >= LightEnd(k))
        {
            ++k;
        }
        return Slot(k);
    }

  private:
    int64_t m_slice = 0;
    int64_t m_guardband = 0;
    uint32_t m_numSlices = 1;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_SLICE_CLOCK_H
