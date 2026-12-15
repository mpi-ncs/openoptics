# OpenOptics ns-3 contrib module.
#
# This file is symlinked into <NS3_DIR>/contrib/openoptics/CMakeLists.txt by
# `openoptics-install-ns3`; ns-3's top-level CMake discovers contrib modules
# automatically via `./ns3 configure`.

build_lib(
    LIBNAME openoptics
    SOURCE_FILES
        model/openoptics-header.cc
        model/openoptics-source-route-header.cc
        model/openoptics-drop-counter.cc
        model/openoptics-egress-port.cc
        model/openoptics-forwarder.cc
        model/openoptics-optical-switch.cc
        model/openoptics-tor-switch.cc
    HEADER_FILES
        model/openoptics-header.h
        model/openoptics-source-route-header.h
        model/openoptics-slice-clock.h
        model/openoptics-shared-buffer.h
        model/openoptics-drop-counter.h
        model/openoptics-egress-port.h
        model/openoptics-forwarder.h
        model/openoptics-optical-switch.h
        model/openoptics-tor-switch.h
    LIBRARIES_TO_LINK
        ${libcore}
        ${libnetwork}
        ${libinternet}
        ${libapplications}
        ${libpoint-to-point}
)
