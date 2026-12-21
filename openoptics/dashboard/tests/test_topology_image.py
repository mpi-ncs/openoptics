# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

try:
    import matplotlib  # noqa: F401
    import networkx as nx
    from openoptics.OpticalTopo import draw_topo
    HAVE_MATPLOTLIB = True
except Exception:
    HAVE_MATPLOTLIB = False


@unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib/networkx not installed")
class TestDrawTopo(unittest.TestCase):
    def topo(self, nb_slices, nb_node=4):
        graph = nx.cycle_graph(nb_node, create_using=nx.DiGraph)
        return {ts: graph for ts in range(nb_slices)}

    def drawn(self, fig):
        return [ax.get_title() for ax in fig.axes if ax.get_title()]

    def test_slices_wrap_onto_rows(self):
        fig = draw_topo(self.topo(10), max_cols=4, use_pyplot=False)
        self.assertEqual(self.drawn(fig), [f"time slice {i}" for i in range(10)])
        self.assertEqual(len(fig.axes), 12)                  # 3 rows of 4
        width, height = fig.get_size_inches()
        self.assertAlmostEqual(width, 4 * 3.4)
        self.assertAlmostEqual(height, 3 * 3.4)
        self.assertIsNone(fig._suptitle)

    def test_few_slices_stay_on_one_row(self):
        fig = draw_topo(self.topo(3), use_pyplot=False)
        self.assertEqual(len(fig.axes), 3)
        self.assertAlmostEqual(fig.get_size_inches()[1], 3.4)
        fig = draw_topo(self.topo(1), use_pyplot=False)
        self.assertEqual(self.drawn(fig), ["time slice 0"])

    def test_max_slices_draws_the_first_ones_and_says_so(self):
        fig = draw_topo(self.topo(63), max_slices=16, max_cols=4, use_pyplot=False)
        self.assertEqual(self.drawn(fig), [f"time slice {i}" for i in range(16)])
        self.assertEqual(
            fig._suptitle.get_text(), "showing 16 of 63 time slices")
        fig = draw_topo(self.topo(5), max_slices=16, use_pyplot=False)
        self.assertEqual(len(self.drawn(fig)), 5)
        self.assertIsNone(fig._suptitle)

    def test_only_one_way_circuits_are_drawn_as_arrows(self):
        from matplotlib.collections import LineCollection
        from matplotlib.patches import FancyArrowPatch
        g = nx.DiGraph()
        g.add_nodes_from(range(4))
        g.add_edges_from([(0, 1), (1, 0), (2, 3), (3, 2), (0, 2), (1, 1)])
        fig = draw_topo({0: g}, use_pyplot=False)
        (ax,) = fig.axes
        arrows = [p for p in ax.patches if isinstance(p, FancyArrowPatch)]
        self.assertEqual(len(arrows), 1)                     # 0 -> 2
        (lines,) = [c for c in ax.collections if isinstance(c, LineCollection)]
        self.assertEqual(len(lines.get_segments()), 2)       # 0 - 1 and 2 - 3

    def test_figure_can_be_saved(self):
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        fig = draw_topo(self.topo(3), use_pyplot=False)
        self.assertIsInstance(fig, Figure)
        self.assertIsInstance(fig.canvas, FigureCanvasAgg)
        out = io.BytesIO()
        fig.savefig(out, format="png", dpi=40)
        self.assertEqual(out.getvalue()[:4], b"\x89PNG")

    def test_default_is_a_pyplot_figure_with_all_slices(self):
        import matplotlib.pyplot as plt
        fig = draw_topo(self.topo(9))
        self.addCleanup(plt.close, fig)
        self.assertIn(fig.number, plt.get_fignums())
        self.assertEqual(len(self.drawn(fig)), 9)

    def test_standalone_figure_never_loads_a_pyplot_backend(self):
        """The dashboard draws from background threads, where pyplot could
        pick a GUI backend when DISPLAY is set. With a backend that cannot be
        loaded, anything that asks pyplot for one fails."""
        import openoptics
        code = (
            "import io, networkx as nx\n"
            "from openoptics.OpticalTopo import draw_topo\n"
            "g = nx.cycle_graph(4, create_using=nx.DiGraph)\n"
            "fig = draw_topo({0: g, 1: g}, use_pyplot=False)\n"
            "fig.savefig(io.BytesIO(), format='png', dpi=40)\n"
        )
        env = dict(
            os.environ, MPLBACKEND="module://no_such_backend",
            PYTHONPATH=str(Path(openoptics.__file__).parent.parent))
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr.decode())


if __name__ == "__main__":
    unittest.main()
