// Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
// Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
//
// Author: Yiming Lei (ylei@mpi-inf.mpg.de)
//
// License: Creative Commons NC BY SA 4.0
// https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en

#ifndef OPENOPTICS_SHARED_BUFFER_H
#define OPENOPTICS_SHARED_BUFFER_H

#include "ns3/assert.h"

#include <algorithm>
#include <cstdint>
#include <vector>

namespace ns3
{
namespace openoptics
{

// Byte accounting for the packet memory one ToR shares between its ports.
//
// Each output port is guaranteed ``kGuaranteedBytes`` taken from the total, so
// a port whose queue has filled the memory cannot stop an idle one. Everything
// else is first come, first served. Buffers too small for that split give half
// their space to the guarantees.
class SharedBuffer
{
  public:
    static constexpr uint64_t kGuaranteedBytes = 4096;

    void SetCapacity(uint64_t bytes) { m_capacity = bytes; }

    uint32_t AddPort()
    {
        m_used.push_back(0);
        return static_cast<uint32_t>(m_used.size() - 1);
    }

    // Take ``bytes`` for ``port``; false if they do not fit.
    bool Reserve(uint32_t port, uint64_t bytes)
    {
        const uint64_t guaranteed = Guaranteed();
        const uint64_t pool = m_capacity - guaranteed * m_used.size();
        uint64_t pool_used = 0;
        for (std::size_t i = 0; i < m_used.size(); ++i)
        {
            const uint64_t used = m_used[i] + (i == port ? bytes : 0);
            pool_used += used > guaranteed ? used - guaranteed : 0;
        }
        // A port staying within its guarantee never competes for the pool.
        if (m_used[port] + bytes > guaranteed && pool_used > pool)
        {
            return false;
        }
        m_used[port] += bytes;
        m_total += bytes;
        m_peak = std::max(m_peak, m_total);
        return true;
    }

    void Release(uint32_t port, uint64_t bytes)
    {
        NS_ASSERT_MSG(m_used[port] >= bytes, "SharedBuffer released more than it holds");
        m_used[port] -= bytes;
        m_total -= bytes;
    }

    uint64_t Capacity() const { return m_capacity; }
    uint64_t Used() const { return m_total; }
    uint64_t Peak() const { return m_peak; }

    uint64_t Guaranteed() const
    {
        const uint64_t ports = std::max<uint64_t>(1, m_used.size());
        return std::min<uint64_t>(kGuaranteedBytes, m_capacity / (2 * ports));
    }

  private:
    uint64_t m_capacity = 64000000; // Tofino 2 shared packet memory
    uint64_t m_total = 0;
    uint64_t m_peak = 0;
    std::vector<uint64_t> m_used;
};

} // namespace openoptics
} // namespace ns3

#endif // OPENOPTICS_SHARED_BUFFER_H
