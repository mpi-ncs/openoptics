Opera
==================

This example demonstrates how to use OpenOptics library functions to implement Opera [1]_.
You can specify the number of nodes and links per node using the topology function
:py:func:`openoptics.OpticalTopo.opera`, and configure routing
with :py:func:`openoptics.OpticalRouting.routing_ksp`.

The order of the connections is shuffled, which shortens the paths within a time slice. The same
``seed`` always gives the same schedule, and ``shuffle=False`` keeps the plain round-robin order.
If the number of nodes minus one is not prime, some slices may split into groups that cannot reach
each other until a later slice; another seed may avoid it.

.. literalinclude:: ../../../examples/mininet_routing_opera.py
   :language: python
   :linenos:
   :caption: examples/mininet_routing_opera.py

.. [1] `Expanding across time to deliver bandwidth efficiency and low latency <https://www.usenix.org/conference/nsdi20/presentation/mellette>`_, NSDI'20