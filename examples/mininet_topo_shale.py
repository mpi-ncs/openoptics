from openoptics import OpticalTopo, Toolbox

if __name__ == "__main__":
    net = Toolbox.BaseNetwork(
        name="mininet_topo_shale",
        backend="Mininet",
        nb_node=27,
        nb_link=3,  # shale(27, 3) uses three uplinks per node
        time_slice_duration_ms=256,  # in ms
        use_webserver=True,
    )
    circuits = OpticalTopo.shale(27, 3)
    print(circuits)
    assert net.deploy_topo(circuits)
    net.start()
