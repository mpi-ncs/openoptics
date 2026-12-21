## Run examples

Each file is a standalone script; the prefix names the backend it needs.

```bash
python3 mininet_topo_opera.py              # Mininet + BMv2: run inside the ymlei/openoptics image
python3 ns3_routing_direct_perhop.py       # ns-3: needs NS3_DIR (see openoptics-install-ns3)
python3 tofino_4node_1link_direct.py       # Tofino testbed: needs ./openoptics-tofino.toml (openoptics-gen-config)
```

`plot_ns3_rtt_cdf.py` plots the output of `ns3_rtt_comparison.py`.
