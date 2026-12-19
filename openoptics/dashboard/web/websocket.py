# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# Author: Yiming Lei (ylei@mpi-inf.mpg.de)
#
# License: Creative Commons NC BY SA 4.0
# https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en
"""Live WebSocket endpoint: subscribes to the broker, forwards events as JSON.

Optional ``?epoch_id=N`` query filters to events from one epoch so old
browser tabs looking at a historical epoch don't get spammed with metrics
from the current run.
"""
from __future__ import annotations

import logging
from dataclasses import asdict

import anyio
from fastapi import WebSocket, WebSocketDisconnect

from ..broker import EventBroker
from ..events import MetricBatch, MetricSample, TopologyUpdate

log = logging.getLogger(__name__)


def _serialise(event) -> dict:
    if isinstance(event, MetricSample):
        return {"kind": "metric", **asdict(event)}
    if isinstance(event, MetricBatch):
        return {
            "kind": "metrics",
            "epoch_id": event.epoch_id,
            "samples": [
                {"metric_type": s.metric_type, "device": s.device,
                 "labels": s.labels, "value": s.value, "timestep": s.timestep}
                for s in event.samples
            ],
        }
    if isinstance(event, TopologyUpdate):
        return {"kind": "topology", **asdict(event)}
    return {"kind": "unknown"}


async def live_endpoint(websocket: WebSocket) -> None:
    broker: EventBroker = websocket.app.state.broker

    epoch_filter = websocket.query_params.get("epoch_id")
    try:
        epoch_id = int(epoch_filter) if epoch_filter is not None else None
    except ValueError:
        # Refused before accept: the client sees a failed handshake.
        await websocket.close(code=1008, reason="epoch_id must be an integer")
        return

    async def send_events(queue) -> None:
        while True:
            event = await queue.get()
            if epoch_id is not None and getattr(event, "epoch_id", None) != epoch_id:
                continue
            try:
                await websocket.send_json(_serialise(event))
            except WebSocketDisconnect:
                return

    async def wait_for_disconnect() -> None:
        # Clients send nothing, but a closed connection is only reported to a
        # reader. Without this, a client that leaves while no events flow
        # would stay subscribed until the next one.
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass

    with broker.subscribe() as queue:
        # Subscribed first, so a connected client misses nothing.
        await websocket.accept()
        try:
            # Whichever ends first stops the other.
            async with anyio.create_task_group() as tasks:
                async def watch() -> None:
                    await wait_for_disconnect()
                    tasks.cancel_scope.cancel()

                tasks.start_soon(watch)
                await send_events(queue)
                tasks.cancel_scope.cancel()
        except Exception:
            log.exception("ws live endpoint error")
            try:
                await websocket.close()
            except Exception:
                pass
