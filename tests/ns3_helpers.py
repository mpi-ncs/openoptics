# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
#
# Conditional-skip helper for ns-3-backed tests. Not a test file.

import unittest


def ns3_available() -> bool:
    """Return True iff the backend finds ns-3 and the `ns` module imports.

    Creating the backend applies its own discovery: ``$NS3_DIR``, else the
    path recorded by ``openoptics-install-ns3``. It also puts the bindings
    on ``sys.path``.
    """
    try:
        from openoptics.backends.ns3.backend import Ns3Backend, _import_ns_quietly
        Ns3Backend()
        _import_ns_quietly()
    except Exception:
        return False
    return True


skip_if_no_ns3 = unittest.skipUnless(
    ns3_available(),
    "ns-3 not found; run openoptics-install-ns3 or set NS3_DIR + PYTHONPATH",
)
