"""End-to-end Tofino testbed test: 4 logical ToRs, 2 uplinks each, HoHo routing.

Same as tofino_4node_2link_direct_test.py except for the routing algorithm:
uses OpticalRouting.routing_hoho(max_hop=2) instead of routing_direct.

  * backend     : Tofino
  * topology    : opera(nb_node=4, nb_link=2, guardband=True)
  * routing     : routing_hoho(max_hop=2) (Per-hop mode)
  * slice       : 50 us per time slice
  * arch        : direct
  * config      : openoptics/backends/tofino/config_4tor_2link.local.toml
                  Each logical ToR has 2 OCS uplinks on the SAME pipe:
                    tor 0 (pipe 1): cages 7/0 + 8/0
                    tor 1 (pipe 2): cages 15/0 + 16/0
                    tor 2 (pipe 3): cages 23/0 + 24/0
                    tor 3 (pipe 0): cages 31/0 + 32/0
                  (Only ToRs 0 and 1 have server NICs wired up.)

Verifies the deployment by:
  1. bringing up the server NICs and assigning their data-plane IPs
  2. installing dummy ARP entries (the source ToR P4 rewrites the dst MAC,
     so servers don't need to know any tor-id-encoded MACs)
  3. waiting for the server NIC link state to come up
  4. pinging in both directions between the two servers
     (s13 <-> s12, expected sub-ms RTT, 0% loss)

Run from inside the Docker container:
    sudo docker exec -w /openoptics openoptics bash -c \\
        "echo '<jump_host_password>' | python3 tests/tofino_4node_2link_hoho_test.py"
"""
import logging
import os
import sys
import time
from openoptics import Toolbox, OpticalTopo, OpticalRouting

logging.basicConfig(level=logging.INFO, stream=sys.stdout)
logging.getLogger("paramiko").setLevel(logging.WARNING)

# Your filled-in copy of the config template of the same name; it is not
# tracked. Another file: OPENOPTICS_CONFIG=/path/to/config.toml
CONFIG_FILE = os.environ.get("OPENOPTICS_CONFIG") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir,
    "openoptics", "backends", "tofino", "config_4tor_2link.local.toml",
)


def main():
    net = Toolbox.BaseNetwork(
        name="tofino_4node_2link_hoho",
        backend="Tofino",
        nb_node=4, nb_link=2,
        time_slice_duration_us=50,
        config_file=CONFIG_FILE,
    )
    # Stop the switches also when a step below fails.
    try:
        circuits = OpticalTopo.opera(nb_node=4, nb_link=2, guardband=True)
        assert net.deploy_topo(circuits)
        paths = OpticalRouting.routing_hoho(net.get_topo(), max_hop=2)
        assert net.deploy_routing(paths, routing_mode="Per-hop")

        print()
        print("=== Server check (bring up NICs, ensure IPs, install dummy ARP) ===")
        results = net._backend.check_servers()
        for tor_id, r in results.items():
            status = "OK" if r["reachable"] else "UNREACHABLE"
            if r["error"]:
                print("  ToR %d (%s): %s -- %s" % (tor_id, r.get("mgmt_ip", "?"), status, r["error"]))
            else:
                nic_info = " on %s" % r["nic"] if r.get("nic") else ""
                ip_status = "configured" if r["ip_configured"] else "MISSING"
                if r.get("ip_added"):
                    ip_status = "ADDED"
                print("  ToR %d (%s): %s, %s%s %s" % (tor_id, r.get("mgmt_ip"), status, r["host_ip"], nic_info, ip_status))

        print()
        print("=== Waiting for server NIC links to come up (max 60s) ===")
        nic0 = results[0]["nic"]
        nic1 = results[1]["nic"]
        for attempt in range(30):
            time.sleep(2)
            state0 = net._backend.server_exec(0, f"cat /sys/class/net/{nic0}/operstate 2>&1").strip()
            state1 = net._backend.server_exec(1, f"cat /sys/class/net/{nic1}/operstate 2>&1").strip()
            print(f"  t={2*(attempt+1):2d}s  tor0:{nic0}={state0}  tor1:{nic1}={state1}")
            if state0 == "up" and state1 == "up":
                break

        print()
        print("=== Ping: ToR 0 -> ToR 1 (50 pings, 0.2s interval) ===")
        dst_ip = net._backend._tor_to_ip[1]  # host_ip of ToR 1 in the config file
        try:
            out = net._backend.server_exec(0, "ping -c 50 -i 0.2 -W 2 %s 2>&1" % dst_ip)
            print(out)
        except Exception as e:
            print("Error: %s" % e)

        print("=== Ping: ToR 1 -> ToR 0 (50 pings, 0.2s interval) ===")
        src_ip = net._backend._tor_to_ip[0]  # host_ip of ToR 0 in the config file
        try:
            out = net._backend.server_exec(1, "ping -c 50 -i 0.2 -W 2 %s 2>&1" % src_ip)
            print(out)
        except Exception as e:
            print("Error: %s" % e)

        # Dump per-port TX/RX via ucli pm show so we can correlate what actually
        # traversed the fabric with the generated routing JSON.
        print()
        print("=== ucli pm show on tor switch (verify which cages carried traffic) ===")
        deployer = net._backend._deployer
        tor_ssh = deployer._ssh_clients.get("tor0")
        if tor_ssh:
            chan = tor_ssh.invoke_shell()
            chan.settimeout(2.0)
            time.sleep(0.5)
            try:
                while True:
                    chan.recv(8192)
            except Exception:
                pass
            chan.send("source /home/p4/bf-sde-9.12.0/set_sde.bash\n")
            time.sleep(0.5)
            chan.send("/home/p4/bf-sde-9.12.0/install/bin/bfshell\n")
            time.sleep(2.0)
            chan.send("ucli\n")
            time.sleep(1.0)
            chan.send("pm show\n")
            time.sleep(3.0)
            chan.send("exit\n")
            time.sleep(0.5)
            chan.send("exit\n")
            time.sleep(0.5)
            chan.send("exit\n")
            out_buf = b""
            end = time.time() + 5
            while time.time() < end:
                try:
                    data = chan.recv(8192)
                    if not data:
                        break
                    out_buf += data
                except Exception:
                    break
            print(out_buf.decode(errors="replace"))
            chan.close()

        print()
        print("=== Stopping ===")
    finally:
        net.stop_network()


if __name__ == "__main__":
    main()
