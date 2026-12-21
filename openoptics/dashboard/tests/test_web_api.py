# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# License: Creative Commons NC BY SA 4.0
import logging
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from fastapi.testclient import TestClient  # noqa: F401
    HAVE_FASTAPI = True
except Exception:
    HAVE_FASTAPI = False

from openoptics.dashboard.broker import EventBroker
from openoptics.dashboard.config import DashboardConfig
from openoptics.dashboard.events import MetricBatch, MetricSample, TopologyUpdate
from openoptics.dashboard.storage.repository import Repository


@unittest.skipUnless(HAVE_FASTAPI, "fastapi not installed")
class TestWebAPI(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from openoptics.dashboard.web.app import create_app

        self._tmp = tempfile.TemporaryDirectory()
        state_dir = Path(self._tmp.name)
        self.config = DashboardConfig(state_dir=state_dir)
        self.config.ensure_dirs()

        self.repo = Repository(self.config.db_path)
        self.broker = EventBroker()

        # Seed one epoch with a few samples.
        self.epoch = self.repo.create_epoch("test-epoch")
        now = time.time()
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", 1, 0, now, self.epoch.id, {"port": 0, "queue": 0}),
            MetricSample("queue_depth", "tor0", 2, 1, now, self.epoch.id, {"port": 0, "queue": 0}),
            MetricSample("drop_count", "network", 5, 0, now, self.epoch.id, {"switch": "tor0"}),
        ])

        self.app = create_app(self.config, self.repo, self.broker)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.repo.close()
        self._tmp.cleanup()

    def test_index_renders(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("OpenOptics Dashboard", r.text)

    def test_metric_types_lists_builtins(self):
        r = self.client.get("/api/metric_types")
        self.assertEqual(r.status_code, 200)
        types = {m["metric_type"] for m in r.json()}
        self.assertIn("queue_depth", types)
        self.assertIn("drop_count", types)

    def test_list_epochs(self):
        r = self.client.get("/api/epochs")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["display_name"], "test-epoch")

    def test_get_epoch_404(self):
        r = self.client.get("/api/epochs/99999")
        self.assertEqual(r.status_code, 404)

    def test_epoch_metrics_groups_by_type(self):
        r = self.client.get(f"/api/epochs/{self.epoch.id}/metrics")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn("queue_depth", data)
        self.assertIn("drop_count", data)
        depth_series = data["queue_depth"]
        self.assertEqual(len(depth_series), 1)  # one (device, labels) group
        self.assertEqual(depth_series[0]["device"], "tor0")
        self.assertEqual(depth_series[0]["labels"], {"port": 0, "queue": 0})
        self.assertEqual(depth_series[0]["series"], [[0, 1.0], [1, 2.0]])

    def test_epoch_metrics_keeps_devices_and_labels_apart(self):
        now = time.time()
        epoch = self.repo.create_epoch("mixed")
        for device, queue, value in (("tor0", 0, 1), ("tor0", 1, 2), ("tor1", 0, 3)):
            self.repo.insert_samples([
                MetricSample("queue_depth", device, value, t, now, epoch.id,
                             {"queue": queue}) for t in (0, 1)])
        data = self.client.get(f"/api/epochs/{epoch.id}/metrics").json()
        self.assertEqual(
            sorted((g["device"], g["labels"]["queue"], g["series"])
                   for g in data["queue_depth"]),
            [("tor0", 0, [[0, 1], [1, 1]]), ("tor0", 1, [[0, 2], [1, 2]]),
             ("tor1", 0, [[0, 3], [1, 3]])])

    def test_epoch_metrics_filters_by_type(self):
        r = self.client.get(
            f"/api/epochs/{self.epoch.id}/metrics",
            params={"metric_type": "drop_count"},
        )
        data = r.json()
        self.assertEqual(list(data.keys()), ["drop_count"])

    def test_websocket_receives_published_metric(self):
        with self.client.websocket_connect(
            f"/ws/live?epoch_id={self.epoch.id}"
        ) as ws:
            # Register the loop so publish_threadsafe has somewhere to go.
            loop = self.app.state.broker._loop
            self.assertIsNotNone(loop, "broker must bind a loop in the app")

            sample = MetricSample(
                metric_type="queue_depth",
                device="tor0",
                value=42,
                timestep=99,
                timestamp=time.time(),
                epoch_id=self.epoch.id,
                labels={"port": 0, "queue": 0},
            )
            # The TestClient runs the app on the event loop thread-locally;
            # we can call publish() on it synchronously via the broker.
            asyncio.run_coroutine_threadsafe(self.broker.publish(sample), loop).result(timeout=1.0)
            msg = ws.receive_json()
            self.assertEqual(msg["kind"], "metric")
            self.assertEqual(msg["value"], 42)
            self.assertEqual(msg["timestep"], 99)

    def test_epoch_metrics_returns_the_most_recent_samples_up_to_limit(self):
        epoch = self.repo.create_epoch("long")
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", t, t, 0.0, epoch.id, {})
            for t in range(10)])
        url = f"/api/epochs/{epoch.id}/metrics"

        r = self.client.get(url)
        self.assertEqual(len(r.json()["queue_depth"][0]["series"]), 10)
        self.assertEqual(r.headers["X-Samples-Truncated"], "false")

        r = self.client.get(url, params={"limit": 3})
        self.assertEqual(
            r.json()["queue_depth"][0]["series"], [[7, 7.0], [8, 8.0], [9, 9.0]])
        self.assertEqual(r.headers["X-Samples-Truncated"], "true")

        r = self.client.get(url, params={"limit": 10})
        self.assertEqual(r.headers["X-Samples-Truncated"], "false")

        r = self.client.get(url, params={"since": 8})
        self.assertEqual(r.json()["queue_depth"][0]["series"], [[8, 8.0], [9, 9.0]])

        self.assertEqual(self.client.get(url, params={"limit": 0}).status_code, 422)

    def test_epoch_metrics_never_returns_more_than_the_configured_cap(self):
        epoch = self.repo.create_epoch("capped")
        self.repo.insert_samples([
            MetricSample("queue_depth", "tor0", t, t, 0.0, epoch.id, {})
            for t in range(10)])
        self.config.history_max_samples = 4
        for params in ({}, {"limit": 1000}):
            r = self.client.get(f"/api/epochs/{epoch.id}/metrics", params=params)
            self.assertEqual(
                [t for t, _ in r.json()["queue_depth"][0]["series"]], [6, 7, 8, 9])
            self.assertEqual(r.headers["X-Samples-Truncated"], "true")

    def test_page_loads_chart_js_from_the_package_not_a_cdn(self):
        page = self.client.get("/").text
        self.assertNotIn("cdn.", page)
        self.assertNotIn("https://", page)
        (src,) = [part.split('"')[0] for part in page.split('<script src="')[1:]
                  if "chart" in part.split('"')[0]]
        script = self.client.get(src)
        self.assertEqual(script.status_code, 200)
        self.assertIn("Chart.js v4.4.0", script.text[:200])
        self.assertIn("MIT License", script.text[:200])

    def test_websocket_sends_a_tick_as_one_message(self):
        mine = self.epoch.id
        samples = tuple(
            MetricSample("queue_depth", "tor0", q, 123456, 0.0, mine, {"queue": q})
            for q in range(1000))
        with self.client.websocket_connect(f"/ws/live?epoch_id={mine}") as ws:
            self._publish(
                MetricBatch(mine + 1, samples[:1]),      # another epoch's tick
                MetricBatch(mine, samples))
            msg = ws.receive_json()
        self.assertEqual(msg["kind"], "metrics")
        self.assertEqual(msg["epoch_id"], mine)
        self.assertEqual(len(msg["samples"]), 1000)
        self.assertEqual(msg["samples"][7], {
            "metric_type": "queue_depth", "device": "tor0",
            "labels": {"queue": 7}, "value": 7, "timestep": 123456})

    def test_an_epoch_id_beyond_sqlite_integers_is_refused(self):
        for suffix in ("", "/metrics", "/devices"):
            r = self.client.get(f"/api/epochs/{2**63}{suffix}")
            self.assertEqual(r.status_code, 422, suffix)

    def test_history_refuses_a_since_beyond_sqlite_integers(self):
        r = self.client.get(f"/api/epochs/{self.epoch.id}/metrics", params={"since": 10**30})
        self.assertEqual(r.status_code, 422)

    def test_websocket_refuses_a_non_integer_epoch_id(self):
        from starlette.websockets import WebSocketDisconnect
        # assertNoLogs needs Python 3.10: log one marker and expect nothing else.
        ws_logger = "openoptics.dashboard.web.websocket"
        with self.assertLogs(ws_logger, "ERROR") as errors:
            logging.getLogger(ws_logger).error("marker")
            with self.assertRaises(WebSocketDisconnect) as refused:
                with self.client.websocket_connect("/ws/live?epoch_id=abc"):
                    pass
        self.assertEqual(len(errors.output), 1)
        self.assertEqual(refused.exception.code, 1008)
        self.assertEqual(len(self.broker._subscribers), 0)

    def _publish(self, *events):
        loop = self.broker._loop
        for event in events:
            asyncio.run_coroutine_threadsafe(
                self.broker.publish(event), loop).result(timeout=5)

    def test_websocket_only_gets_events_of_its_epoch(self):
        def metric(epoch_id, value):
            return MetricSample("queue_depth", "tor0", value, 0, 0.0, epoch_id, {})
        mine, other = self.epoch.id, self.epoch.id + 1
        with self.client.websocket_connect(f"/ws/live?epoch_id={mine}") as ws:
            self._publish(
                metric(other, 1), TopologyUpdate(epoch_id=other, image_url="x"),
                metric(mine, 2), metric(other, 3),
                TopologyUpdate(epoch_id=mine, image_url="y"))
            first, second = ws.receive_json(), ws.receive_json()
        self.assertEqual((first["kind"], first["value"]), ("metric", 2))
        self.assertEqual((second["kind"], second["image_url"]), ("topology", "y"))


@unittest.skipUnless(HAVE_FASTAPI, "fastapi not installed")
class TestLiveEndpoint(unittest.IsolatedAsyncioTestCase):
    """Drives the endpoint as a web server does. ``TestClient`` cannot: when
    its client leaves it cancels the handler, which hides a handler that never
    notices."""

    async def asyncSetUp(self):
        from openoptics.dashboard.web.websocket import live_endpoint

        self.broker = EventBroker()
        self.incoming, self.sent = asyncio.Queue(), []
        self.subscribed_at_accept = None

        async def send(message):
            if message["type"] == "websocket.accept":
                self.subscribed_at_accept = len(self.broker._subscribers)
            self.sent.append(message)

        self.send = send
        self.incoming.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.ensure_future(
            live_endpoint(self.make_websocket(self.incoming.get)))
        while not self.sent:
            await asyncio.sleep(0)

    def make_websocket(self, receive):
        from starlette.websockets import WebSocket
        scope = {"type": "websocket", "path": "/ws/live", "headers": [],
                 "query_string": b"",
                 "app": SimpleNamespace(state=SimpleNamespace(broker=self.broker))}
        return WebSocket(scope, receive, self.send)

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def test_idle_client_that_leaves_is_unsubscribed(self):
        self.incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(asyncio.shield(self.task), timeout=2)
        self.assertEqual(len(self.broker._subscribers), 0)

    async def test_cancelled_while_idle(self):
        await asyncio.sleep(0.01)
        self.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.task
        self.assertEqual(len(self.broker._subscribers), 0)

    async def test_cancelled_while_the_client_leaves(self):
        """The cancellation must end at the scope it came from, however far the
        handler has got with cleaning up."""
        import anyio
        from openoptics.dashboard.web.websocket import live_endpoint
        for ticks in range(12):
            with self.subTest(ticks=ticks):
                incoming = asyncio.Queue()
                incoming.put_nowait({"type": "websocket.connect"})
                websocket = self.make_websocket(incoming.get)
                with anyio.CancelScope() as scope:
                    async def leave():
                        for _ in range(5):
                            await asyncio.sleep(0)
                        incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
                        for _ in range(ticks):
                            await asyncio.sleep(0)
                        scope.cancel()
                    leaving = asyncio.ensure_future(leave())
                    await live_endpoint(websocket)
                    await anyio.sleep_forever()
                await leaving
                self.assertEqual(len(self.broker._subscribers), 1)   # setUp's own

    async def test_client_is_subscribed_before_it_is_accepted(self):
        self.assertEqual(self.subscribed_at_accept, 1)


if __name__ == "__main__":
    unittest.main()
