# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# Author: Yiming Lei (ylei@mpi-inf.mpg.de)
#
# License: Creative Commons NC BY SA 4.0
# https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en
"""HTTP routes: page shell + JSON API."""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ..storage.repository import Repository

router = APIRouter()


def _repo(request: Request) -> Repository:
    return request.app.state.repo


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    templates = request.app.state.templates
    return templates.TemplateResponse(request, "dashboard.html")


@router.get("/api/metric_types")
def api_metric_types(request: Request):
    return [
        {
            "metric_type": m.metric_type,
            "display_name": m.display_name,
            "unit": m.unit,
            "chart_kind": m.chart_kind,
            "sort_order": m.sort_order,
        }
        for m in _repo(request).list_metric_types()
    ]


@router.get("/api/epochs")
def api_epochs(request: Request):
    return [
        {
            "id": e.id,
            "display_name": e.display_name,
            "created_at": e.created_at,
            "topo_image_url": e.topo_image_url,
        }
        for e in _repo(request).list_epochs()
    ]


# SQLite integers are 64-bit: a larger id is a bad request, not a server error.
_EPOCH_ID = Path(..., ge=0, le=2**63 - 1)

@router.get("/api/epochs/{epoch_id}")
def api_epoch(request: Request, epoch_id: int = _EPOCH_ID):
    e = _repo(request).get_epoch(epoch_id)
    if e is None:
        raise HTTPException(status_code=404, detail="epoch not found")
    return {
        "id": e.id,
        "display_name": e.display_name,
        "created_at": e.created_at,
        "topo_image_url": e.topo_image_url,
    }


@router.get("/api/epochs/{epoch_id}/metrics")
def api_epoch_metrics(
    request: Request,
    epoch_id: int = _EPOCH_ID,
    metric_type: Optional[str] = None,
    device: Optional[str] = None,
    since: Optional[int] = Query(None, ge=0, le=2**63 - 1),  # SQLite integer
    limit: Optional[int] = Query(None, ge=1),
):
    """Return samples for an epoch, grouped by ``(metric_type, device, labels)``.

    At most ``limit`` samples are returned, the most recent ones; ``limit`` is
    capped at (and defaults to) ``DashboardConfig.history_max_samples``. When
    older samples were left out, the ``X-Samples-Truncated`` response header
    is ``true``. ``since`` keeps samples with ``timestep >= since``
    (microseconds since the epoch began).

    Response shape::

        {
          "queue_depth": [
            {"device": "tor0", "labels": {"port": 0, "queue": 0},
             "series": [[timestep, value], ...]},
            ...
          ],
          ...
        }
    """
    repo = _repo(request)
    if repo.get_epoch(epoch_id) is None:
        raise HTTPException(status_code=404, detail="epoch not found")

    cap = request.app.state.config.history_max_samples
    limit = min(limit or cap, cap)
    # One more than asked for, to learn whether anything was left out.
    samples = repo.query_samples(
        epoch_id, metric_type=metric_type, device=device,
        since=since, limit=limit + 1,
    )
    truncated = len(samples) > limit
    if truncated:
        samples = samples[-limit:]
    grouped: Dict[str, Dict[tuple, dict]] = defaultdict(dict)

    for s in samples:
        labels_key = tuple(sorted(s.labels.items()))
        key = (s.device, labels_key)
        group = grouped[s.metric_type]
        if key not in group:
            group[key] = {
                "device": s.device,
                "labels": dict(s.labels),
                "series": [],
            }
        group[key]["series"].append([s.timestep, s.value])

    # A JSONResponse as is: FastAPI's own encoding of a returned dict walks
    # every point and takes longer than the query.
    return JSONResponse(
        {mt: list(series.values()) for mt, series in grouped.items()},
        headers={"X-Samples-Truncated": "true" if truncated else "false"},
    )


@router.get("/api/epochs/{epoch_id}/devices")
def api_epoch_devices(request: Request, epoch_id: int = _EPOCH_ID):
    return _repo(request).distinct_devices(epoch_id)
