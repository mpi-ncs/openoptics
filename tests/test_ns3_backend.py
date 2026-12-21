# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# License: Creative Commons NC BY SA 4.0
#
# Ns3Backend integration tests. Validates the BackendBase surface and the
# end-to-end h0→h1 UDP traffic path using the real contrib module.

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import unittest
from unittest.mock import patch

from tests.ns3_helpers import skip_if_no_ns3, ns3_available
from tests.helpers import FakeBackend


class BackendErrorTests(unittest.TestCase):
    """Regression guards that don't need ns-3 installed."""

    def test_cq_buffer_bytes_is_the_only_public_cq_limit_kwarg(self):
        from openoptics.backends.ns3.backend import Ns3Backend

        accepted = Ns3Backend.accepted_kwargs()
        self.assertIn("cq_buffer_bytes", accepted)
        old_name = "cq_capacity" + "_per_slice"
        self.assertNotIn(old_name, accepted)

    def test_create_backend_without_ns3_dir_raises(self):
        from openoptics.backends import create_backend

        # Isolate from both env and the recorded `ns3_env.json` fallback —
        # `Ns3Backend.__init__` reads `$OPENOPTICS_STATE_DIR/ns3_env.json`
        # (default `~/.openoptics/...`) when `NS3_DIR` is unset, so a
        # developer who has run `openoptics-install-ns3` would otherwise
        # see this test pass through the fallback instead of raising.
        saved_ns3_dir = os.environ.pop("NS3_DIR", None)
        saved_state_dir = os.environ.get("OPENOPTICS_STATE_DIR")
        try:
            with tempfile.TemporaryDirectory() as empty_state_dir:
                os.environ["OPENOPTICS_STATE_DIR"] = empty_state_dir
                with self.assertRaises(Exception) as ctx:
                    create_backend("ns3")
            # Error message must surface the helper name so users know what to do.
            self.assertIn("openoptics-install-ns3", str(ctx.exception))
        finally:
            if saved_ns3_dir is not None:
                os.environ["NS3_DIR"] = saved_ns3_dir
            if saved_state_dir is None:
                os.environ.pop("OPENOPTICS_STATE_DIR", None)
            else:
                os.environ["OPENOPTICS_STATE_DIR"] = saved_state_dir


    def test_failed_import_still_shows_what_ns3_printed(self):
        """cling prints the reason on fd 2; it used to be thrown away."""
        import subprocess

        code = (
            "import os, sys, types\n"
            "class Loud(types.ModuleType):\n"
            "    def __getattr__(self, name):\n"
            "        os.write(2, b'runStaticInitializersOnce noise\\n')\n"
            "        os.write(2, b'the real reason\\n')\n"
            "        raise ImportError('broken bindings')\n"
            "sys.modules['ns'] = Loud('ns')\n"
            "from openoptics.backends.ns3.backend import _import_ns_quietly\n"
            "try:\n"
            "    _import_ns_quietly()\n"
            "except ImportError:\n"
            "    pass\n"
        )
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        done = subprocess.run([sys.executable, "-c", code], cwd=root,
                              capture_output=True, text=True, check=True)
        self.assertIn("the real reason", done.stderr)
        self.assertNotIn("runStaticInitializersOnce", done.stderr)

    @skip_if_no_ns3
    def test_test_helper_finds_ns3_like_the_backend_does(self):
        """Without NS3_DIR the whole ns-3 suite used to be skipped silently."""
        from openoptics.backends.ns3.backend import _resolve_ns3_dir
        from openoptics.backends.ns3.install import ENV_CONFIG_BASENAME

        ns3_dir = _resolve_ns3_dir()
        with tempfile.TemporaryDirectory() as state_dir:
            with open(os.path.join(state_dir, ENV_CONFIG_BASENAME), "w") as f:
                json.dump({"ns3_dir": ns3_dir}, f)
            with patch.dict(os.environ, {"OPENOPTICS_STATE_DIR": state_dir}):
                os.environ.pop("NS3_DIR", None)
                self.assertTrue(ns3_available())
        with tempfile.TemporaryDirectory() as empty_state_dir:
            with patch.dict(os.environ, {"OPENOPTICS_STATE_DIR": empty_state_dir}):
                os.environ.pop("NS3_DIR", None)
                self.assertFalse(ns3_available())


class InstallCliTests(unittest.TestCase):
    """Regression guards on the `openoptics-install-ns3` CLI output.

    Runs without ns-3 installed (the installer's --print-env-only path
    never imports `ns`).
    """

    def test_print_env_only_is_shell_evaluable(self):
        """`eval $(... --print-env-only /tmp/fake)` must set NS3_DIR."""
        import shutil
        import subprocess

        sh = shutil.which("sh")
        if not sh:
            self.skipTest("/bin/sh not available")

        fake_dir = "/tmp/openoptics-install-ns3-test-dir"
        cmd = (
            f'eval "$({sys.executable} -m openoptics.backends.ns3.install '
            f'--print-env-only {fake_dir})" && '
            f'printf "NS3_DIR=%s\\nPYTHONPATH=%s\\n" "$NS3_DIR" "$PYTHONPATH"'
        )
        env = dict(os.environ)
        env.pop("NS3_DIR", None)
        env["PYTHONPATH"] = env.get(
            "PYTHONPATH",
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
        )
        result = subprocess.run(
            [sh, "-c", cmd], capture_output=True, text=True, env=env,
        )
        self.assertEqual(
            result.returncode, 0,
            f"shell eval failed: stdout={result.stdout!r} "
            f"stderr={result.stderr!r}",
        )
        self.assertIn(f"NS3_DIR={fake_dir}", result.stdout)
        self.assertIn(f"{fake_dir}/build/bindings/python", result.stdout)

    def test_print_env_only_emits_no_prose(self):
        """Every line from --print-env-only must start with 'export '."""
        import subprocess

        result = subprocess.run(
            [
                sys.executable, "-m", "openoptics.backends.ns3.install",
                "--print-env-only", "/tmp/fake",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            self.assertTrue(
                stripped.startswith("export "),
                f"non-export line leaked: {line!r}",
            )


@skip_if_no_ns3
class BackendSetupTests(unittest.TestCase):
    """Surface-level properties of a freshly set-up ns-3 backend."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    def test_setup_populates_caches(self):
        from openoptics import OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        nb_node = 4
        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="setup_test", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000, guardband_ms=0,
                use_webserver=False,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))

        self.assertEqual(
            backend.get_ip_to_tor(),
            {f"10.0.{i}.1": i for i in range(nb_node)},
        )
        self.assertEqual(len(backend.get_tor_switches()), nb_node)
        for i in range(nb_node):
            self.assertTrue(backend.switch_exists(f"tor{i}"))
        self.assertTrue(backend.switch_exists("ocs"))
        self.assertEqual(
            [h.name for h in backend.get_tor_switches()],
            [f"tor{i}" for i in range(nb_node)],
        )
        backend.stop()
        backend.cleanup()

    def test_cq_buffer_bytes_must_be_positive(self):
        from openoptics import OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="bad_cq_buffer", backend="ns3", nb_node=4,
                time_slice_duration_us=10_000, guardband_ms=0,
                use_webserver=False, cq_buffer_bytes=0,
            )
            with self.assertRaisesRegex(ValueError, "cq_buffer_bytes"):
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
        backend.cleanup()


@skip_if_no_ns3
class BackendParityTests(unittest.TestCase):
    """Verify the TableEntry stream reaching Ns3Backend matches FakeBackend."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    @staticmethod
    def _run_pipeline(backend, nb_node=4):
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="parity_test", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000, guardband_ms=0,
                use_webserver=False,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))
            paths = OpticalRouting.routing_direct(net.get_topo())
            net.deploy_routing(paths, routing_mode="Per-hop")
        return net

    def test_tableentry_format_parity_with_fake(self):
        """Ns3Backend should receive the same (table, action, keys, params)
        stream as FakeBackend for an identical Toolbox pipeline."""
        from openoptics.backends.ns3.backend import Ns3Backend

        # Wrap Ns3Backend.load_table to capture what it receives, without
        # disturbing the real dispatch.
        recorded_ns3: list = []

        ns3_backend = Ns3Backend()
        real_load = ns3_backend.load_table

        def capture_load(switch_name, entries, **kwargs):
            # Record a (switch, [(table, action, match_keys, action_params)])
            # tuple per call, matching FakeBackend.loaded's structure but in
            # a canonical comparable form.
            recorded_ns3.append(
                (switch_name, [
                    (e.table, e.action, dict(e.match_keys),
                     dict(e.action_params), e.is_default_action)
                    for e in entries
                ])
            )
            return real_load(switch_name, entries, **kwargs)

        ns3_backend.load_table = capture_load

        fake = FakeBackend(nb_node=4)
        fake_recorded = []
        real_fake_load = fake.load_table

        def fake_capture(switch_name, entries, **kwargs):
            fake_recorded.append(
                (switch_name, [
                    (e.table, e.action, dict(e.match_keys),
                     dict(e.action_params), e.is_default_action)
                    for e in entries
                ])
            )
            return real_fake_load(switch_name, entries, **kwargs)

        fake.load_table = fake_capture

        # Run both pipelines with identical settings.
        self._run_pipeline(ns3_backend)
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        with patch("openoptics.Toolbox.create_backend", return_value=fake):
            net = Toolbox.BaseNetwork(
                name="fake_pipe", backend="Mininet", nb_node=4,
                time_slice_duration_us=10_000, use_webserver=False,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
            paths = OpticalRouting.routing_direct(net.get_topo())
            net.deploy_routing(paths, routing_mode="Per-hop")

        self.assertEqual(recorded_ns3, fake_recorded)
        ns3_backend.stop()
        ns3_backend.cleanup()


@skip_if_no_ns3
class BackendEndToEndTests(unittest.TestCase):
    """Full-pipeline tests — host -> tor -> ocs -> tor -> host UDP echo."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    def test_end_to_end_udp_with_example_settings(self):
        """Drive the full pipeline with settings from examples/ and assert
        UDP echo replies arrive back at the source host, no drops."""
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        nb_node = 4
        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="e2e_test", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000,  # 10ms / slice
                guardband_ms=0,
                use_webserver=False,
                simulation_stop_s=1.0,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))
            paths = OpticalRouting.routing_direct(net.get_topo())
            net.deploy_routing(paths, routing_mode="Per-hop")

            net.udp_traffic().echo(
                0, 1,
                start_s=0.05, stop_s=0.8,
                num_packets=20, interval_s=0.03,
            ).install()
            net.start()

        self.assertGreater(backend._tor_switches[0].GetIngressFromHostCount(), 0)
        self.assertGreater(backend._tor_switches[0].GetForwardedCount(), 0)
        self.assertGreater(backend._optical_switch.GetForwardCount(), 0)
        self.assertGreater(backend._tor_switches[1].GetDeliveredToHostCount(), 0)
        # Echo replies must make it home.
        self.assertGreater(backend._tor_switches[0].GetDeliveredToHostCount(), 0)

        self.assertEqual(backend._optical_switch.GetDropCount(), 0)
        self.assertEqual(backend._tor_switches[0].GetDropCount(), 0)
        self.assertEqual(backend._tor_switches[1].GetDropCount(), 0)

        backend.cleanup()

    def test_end_to_end_udp_with_nonmatching_slice(self):
        """Burst starts mid-slice; calendar queue should hold packets until
        the matching slice fires. No packets should be dropped and all
        should be delivered eventually."""
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        nb_node = 4
        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="e2e_deferred", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000,
                guardband_ms=0,
                use_webserver=False,
                simulation_stop_s=2.0,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))
            paths = OpticalRouting.routing_direct(net.get_topo())
            net.deploy_routing(paths, routing_mode="Per-hop")
            # Pick an (src, dst) whose circuit is active in a later slice, so
            # the first packets have to wait. round_robin(4): (1->3) in slice 1.
            net.udp_traffic().echo(
                1, 3, start_s=0.001,
                stop_s=0.5, num_packets=10, interval_s=0.02,
            ).install()
            net.start()

        self.assertEqual(
            backend._tor_switches[1].GetDropCount() + backend._optical_switch.GetDropCount(),
            0,
            "no drops expected on a non-saturated workload",
        )
        self.assertGreater(backend._tor_switches[3].GetDeliveredToHostCount(), 0)
        self.assertGreater(backend._tor_switches[1].GetDeliveredToHostCount(), 0)

        backend.cleanup()


@skip_if_no_ns3
class BackendReportTests(unittest.TestCase):
    """Post-run CLI report: FlowMonitor + per-switch counters."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    def _run_basic_scenario(self, use_webserver=False):
        from openoptics import OpticalTopo, OpticalRouting, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        nb_node = 4
        backend = Ns3Backend()
        with patch("openoptics.Toolbox.create_backend", return_value=backend):
            net = Toolbox.BaseNetwork(
                name="report_test", backend="ns3", nb_node=nb_node,
                time_slice_duration_us=10_000,
                guardband_ms=0,
                use_webserver=use_webserver,
                simulation_stop_s=0.3,
            )
            net.deploy_topo(OpticalTopo.round_robin(nb_node=nb_node))
            net.deploy_routing(
                OpticalRouting.routing_direct(net.get_topo()),
                routing_mode="Per-hop",
            )
            net.udp_traffic().echo(
                0, 1, start_s=0.01, stop_s=0.25,
                num_packets=5, interval_s=0.02,
            ).install()
            net.start()
        return backend, net

    def test_report_covers_expected_sections(self):
        """Basic structural check: report includes both sections + totals."""
        import io
        import contextlib

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            backend, _ = self._run_basic_scenario()
        out = buf.getvalue()

        self.assertIn("OpenOptics ns-3 Simulation Report", out)
        self.assertIn("Per-switch counters", out)
        self.assertIn("Per-flow end-to-end (FlowMonitor)", out)
        self.assertIn("Totals:", out)
        # Flow 5-tuple string appears for the 10.0.0.1 -> 10.0.1.1 direction.
        self.assertIn("10.0.0.1", out)
        self.assertIn("10.0.1.1", out)
        backend.cleanup()

    def test_report_suppressed_by_env(self):
        """OPENOPTICS_NS3_NO_REPORT=1 silences the report entirely."""
        import io
        import contextlib

        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                backend, _ = self._run_basic_scenario()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)

        out = buf.getvalue()
        self.assertNotIn("OpenOptics ns-3 Simulation Report", out)
        backend.cleanup()

    def test_print_report_reentrant(self):
        """Calling print_report() manually after run() should be safe."""
        import io
        import contextlib

        backend, _ = self._run_basic_scenario()
        # Suppress the report emitted during run() by redirecting once.
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            backend.print_report()
        out = buf2.getvalue()
        self.assertIn("OpenOptics ns-3 Simulation Report", out)
        backend.cleanup()


@skip_if_no_ns3
class BackendLinkDelayTests(unittest.TestCase):
    """Guardband + split propagation delay kwargs."""

    def tearDown(self):
        if ns3_available():
            from ns import ns
            ns.Simulator.Destroy()

    def test_link_delay_us_shorthand_sets_both(self):
        """`link_delay_us` alone should populate both host and ocs delays."""
        from openoptics import OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            backend = Ns3Backend()
            with patch("openoptics.Toolbox.create_backend", return_value=backend):
                net = Toolbox.BaseNetwork(
                    name="shorthand", backend="ns3", nb_node=4,
                    time_slice_duration_us=10_000, guardband_ms=0,
                    use_webserver=False, simulation_stop_s=0.05,
                    link_delay_us=15,   # shorthand only
                )
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
            self.assertEqual(backend._host_link_delay_us, 15)
            self.assertEqual(backend._ocs_link_delay_us, 15)
            backend.cleanup()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)

    def test_per_link_overrides_win_over_shorthand(self):
        """Explicit host/ocs kwargs override the shorthand."""
        from openoptics import OpticalTopo, Toolbox
        from openoptics.backends.ns3.backend import Ns3Backend

        os.environ["OPENOPTICS_NS3_NO_PAUSE"] = "1"
        os.environ["OPENOPTICS_NS3_NO_REPORT"] = "1"
        try:
            backend = Ns3Backend()
            with patch("openoptics.Toolbox.create_backend", return_value=backend):
                net = Toolbox.BaseNetwork(
                    name="override", backend="ns3", nb_node=4,
                    time_slice_duration_us=10_000, guardband_ms=0,
                    use_webserver=False, simulation_stop_s=0.05,
                    link_delay_us=15,       # shorthand
                    host_link_delay_us=3,   # explicit wins
                    ocs_link_delay_us=25,   # explicit wins
                )
                net.deploy_topo(OpticalTopo.round_robin(nb_node=4))
            self.assertEqual(backend._host_link_delay_us, 3)
            self.assertEqual(backend._ocs_link_delay_us, 25)
            backend.cleanup()
        finally:
            os.environ.pop("OPENOPTICS_NS3_NO_REPORT", None)


if __name__ == "__main__":
    unittest.main()
