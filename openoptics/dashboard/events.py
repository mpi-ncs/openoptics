# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# Author: Yiming Lei (ylei@mpi-inf.mpg.de)
#
# License: Creative Commons NC BY SA 4.0
# https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en
"""Event types published by collectors and consumed by storage + WebSocket fan-out.

The schema is intentionally generic: a :class:`MetricSample` carries a
``metric_type`` string plus a free-form ``labels`` dict, so new telemetry
kinds (throughput, latency, link utilisation, …) can be added by producers
without any schema change.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple, Union


@dataclass(frozen=True)
class MetricSample:
    metric_type: str
    device: str
    value: float
    # Chart x-axis: microseconds since the start of the epoch. Wall-clock time
    # for polling collectors and reconfig events, simulated time for ns-3.
    timestep: int
    timestamp: float
    epoch_id: int
    labels: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TopologyUpdate:
    epoch_id: int
    image_url: str
    timestep: int = 0


@dataclass(frozen=True)
class MetricBatch:
    """The samples of one collector tick, sent to live subscribers as one
    message: a tick of a 16-node network is several hundred samples, more
    than a subscriber queue holds."""
    epoch_id: int
    samples: Tuple[MetricSample, ...]


Event = Union[MetricSample, MetricBatch, TopologyUpdate]


def elapsed_us(since: float) -> int:
    """Wall-clock ``timestep``: microseconds since ``since`` (``time.time()``)."""
    return max(0, int((time.time() - since) * 1_000_000))
