Source Routing
=========================================

Source routing allows a sender of a data packet to completely specify the route the packet takes through the network.
OpenOptics' :py:class:`openoptics.TimeFlowTable.TimeFlowEntry` supports source routing as well as per-hop routing.
Users can specify source routing by setting ``routing_mode="Source"`` in :py:meth:`openoptics.Toolbox.BaseNetwork.deploy_routing`.

A packet carries its route in its header, so each backend limits the number of hops: 3 on Mininet,
2 on Tofino and 16 on ns-3. ``deploy_routing`` raises an error if a path is longer. Use Per-hop
routing for longer paths.

.. literalinclude:: ../../../examples/mininet_routing_hoho_source.py
   :language: python
   :linenos:
   :caption: examples/mininet_routing_hoho_source.py