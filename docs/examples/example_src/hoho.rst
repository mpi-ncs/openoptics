Fastest Path Routing
=========================================

This example demonstrates how to use OpenOptics library functions to implement URO [1]_/HOHO [2]_.
URO routes packets through the fastest path on arbitrary topologies.
You can configure HOHO routing with :py:func:`openoptics.OpticalRouting.routing_hoho`.

HOHO counts waiting slices and treats hops inside a slice as free.
:py:func:`openoptics.OpticalRouting.routing_earliest` also counts the latency of each hop
and picks the earliest arrival. It needs the timing of your network:

.. code-block:: python

   paths = OpticalRouting.routing_earliest(
       net.get_topo(), slice_duration_us=100, guardband_us=10, hop_latency_us=3.2)

With either routing in Per-hop mode, a packet can miss its slice and wait a full cycle.
On ns-3, set ``admission_control=True`` to send it on a later route instead.

.. literalinclude:: ../../../examples/mininet_routing_hoho_per_hop.py
   :language: python
   :linenos:
   :caption: examples/mininet_routing_hoho_per_hop.py

.. [1] `Unlocking Diversity of Fast-Switched Optical Data Center Networks With Unified Routing <https://ieeexplore.ieee.org/abstract/document/11119637>`_, IEEE Transactions on Networking, 2025
.. [2] `Hop-On Hop-Off Routing: A Fast Tour across the Optical Data Center Network for Latency-Sensitive Flows <https://dl.acm.org/doi/abs/10.1145/3542637.3542647>`_, APNet'22