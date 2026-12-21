# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# Author: Yiming Lei (ylei@mpi-inf.mpg.de)
#
# License: Creative Commons NC BY SA 4.0
# https://creativecommons.org/licenses/by-nc-sa/4.0/deed.en
"""SQLite-backed repository for epochs, metric samples, and metric metadata.

Uses stdlib ``sqlite3`` directly — the schema is small enough that an ORM would
be pure overhead. The only ceremony is turning a cross-thread connection on
(``check_same_thread=False``) and serialising writes through an internal lock,
so the collector thread and the web handlers can share one instance safely.
Sample history is read over a second connection with its own lock: in WAL mode
readers do not block the writer, so a large history query does not stall the
collectors.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from ..events import MetricSample

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Built-in metric types seeded on first startup. Tuple order:
#   (metric_type, display_name, unit, chart_kind, sort_order)
# sort_order drives UI display order (ascending). Extensions can call
# ``Repository.upsert_metric_type(...)`` to register more at runtime.
BUILTIN_METRIC_TYPES: Sequence[tuple] = (
    ("queue_depth", "Queue Depth", "packets", "line", 10),
    ("drop_count",  "Drop Count",  "packets", "line", 20),
    ("ocs_schedule_hit", "OCS Schedule Hits", "packets", "line", 30),
    ("ocs_schedule_miss", "OCS Schedule Misses", "packets", "line", 40),
    ("queue_latency_mean", "Queue Latency (mean)", "ms", "line", 50),
    ("queue_latency_max",  "Queue Latency (max)",  "ms", "line", 51),
    ("ta_reconfig", "TA Queue Activation", "qid", "line", 60),
)


@dataclass
class Epoch:
    id: int
    display_name: str
    created_at: float
    topo_image_url: Optional[str]


@dataclass
class MetricTypeMeta:
    metric_type: str
    display_name: str
    unit: Optional[str]
    chart_kind: str
    sort_order: int = 100


class Repository:
    def __init__(self, db_path: Path):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self._db_path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._lock = threading.Lock()
        self._closed = False
        # Zero-run state per series, see insert_samples(skip_zero_runs=True):
        # key -> the newest zero that was skipped (None if none was).
        self._zero_runs: Dict[tuple, Optional[tuple]] = {}
        self._zero_lock = threading.Lock()
        self._init_schema()
        self._read_conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._read_conn.row_factory = sqlite3.Row
        self._read_lock = threading.Lock()

    def _init_schema(self) -> None:
        sql = SCHEMA_PATH.read_text()
        with self._lock:
            self._conn.executescript(sql)
            # Forward-compat for DBs created by an older build that predated
            # the sort_order column. SQLite has no ALTER ADD COLUMN IF NOT
            # EXISTS, so check PRAGMA first.
            existing_cols = {
                row["name"] for row in
                self._conn.execute("PRAGMA table_info(metric_type_meta)")
            }
            if "sort_order" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE metric_type_meta "
                    "ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 100"
                )
            # Seed built-in types. BUILTIN_METRIC_TYPES is the source of truth,
            # so on conflict we refresh all columns — otherwise unit/name
            # changes in code never reach existing DBs.
            for mt in BUILTIN_METRIC_TYPES:
                self._conn.execute(
                    "INSERT INTO metric_type_meta "
                    "(metric_type, display_name, unit, chart_kind, sort_order) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(metric_type) DO UPDATE SET "
                    "display_name = excluded.display_name, "
                    "unit = excluded.unit, "
                    "chart_kind = excluded.chart_kind, "
                    "sort_order = excluded.sort_order",
                    mt,
                )

    @contextmanager
    def _transaction(self):
        """All of the block's writes are saved, or none of them."""
        with self._lock:
            with self._transaction_locked():
                yield

    @contextmanager
    def _transaction_locked(self):
        # IMMEDIATE takes the write lock up front, so other processes
        # cannot write between this block's reads and its writes.
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._conn.execute("COMMIT")
        except BaseException:
            # A failed COMMIT can leave the transaction open, or SQLite may
            # already have rolled it back (e.g. disk full).
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

    # -- epochs ----------------------------------------------------------

    def create_epoch(self, display_name: str) -> Epoch:
        with self._lock:
            return self._insert_epoch(display_name)

    def create_unique_epoch(self, seed: str) -> Epoch:
        """Create an epoch named ``seed``, or ``seed (N)`` if that is taken."""
        with self._transaction():
            return self._insert_epoch(self._unique_name(seed))

    def _insert_epoch(self, display_name: str) -> Epoch:
        now = time.time()
        cur = self._conn.execute(
            "INSERT INTO epochs (display_name, created_at) VALUES (?, ?)",
            (display_name, now),
        )
        return Epoch(
            id=cur.lastrowid,
            display_name=display_name,
            created_at=now,
            topo_image_url=None,
        )

    def set_epoch_topo_url(self, epoch_id: int, url: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE epochs SET topo_image_url = ? WHERE id = ?", (url, epoch_id)
            )

    def list_epochs(self) -> List[Epoch]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, display_name, created_at, topo_image_url FROM epochs "
                "ORDER BY id ASC"
            ).fetchall()
        return [Epoch(**dict(r)) for r in rows]

    def get_epoch(self, epoch_id: int) -> Optional[Epoch]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, display_name, created_at, topo_image_url FROM epochs "
                "WHERE id = ?",
                (epoch_id,),
            ).fetchone()
        return Epoch(**dict(row)) if row else None

    def latest_epoch(self) -> Optional[Epoch]:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, display_name, created_at, topo_image_url FROM epochs "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return Epoch(**dict(row)) if row else None

    def _unique_name(self, seed: str) -> str:
        rows = self._conn.execute(
            "SELECT display_name FROM epochs WHERE display_name LIKE ?",
            (f"{seed}%",),
        ).fetchall()
        taken = {r["display_name"] for r in rows}
        if seed not in taken:
            return seed
        n = 1
        while f"{seed} ({n})" in taken:
            n += 1
        return f"{seed} ({n})"

    def list_epochs_older_than(self, cutoff_ts: float) -> List[Epoch]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, display_name, created_at, topo_image_url FROM epochs "
                "WHERE created_at < ? ORDER BY id ASC",
                (cutoff_ts,),
            ).fetchall()
        return [Epoch(**dict(r)) for r in rows]

    def delete_epochs(self, epoch_ids: Iterable[int]) -> int:
        """Delete the given epochs. Samples cascade via FK. Returns count."""
        ids = list(epoch_ids)
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM epochs WHERE id IN ({placeholders})", ids
            )
            return cur.rowcount

    # -- metric samples --------------------------------------------------

    def insert_samples(
        self, samples: Iterable[MetricSample], skip_zero_runs: bool = False
    ) -> None:
        """Store ``samples`` in one transaction.

        With ``skip_zero_runs`` a series that stays at zero is stored as the
        first and the last zero of the run only: idle queues and counters
        would otherwise fill the database with zeros. The last zero is written
        when the series next changes (or by :meth:`flush_zero_runs`), so a
        line chart still stays flat until the change. Only for regularly
        polled series: every sample of an event series is meaningful.

        Does nothing after :meth:`close`.
        """
        batch = []
        with self._zero_lock:
            for s in samples:
                row = (
                    s.epoch_id,
                    s.metric_type,
                    s.device,
                    json.dumps(s.labels, sort_keys=True) if s.labels else "{}",
                    s.value,
                    s.timestep,
                    s.timestamp,
                )
                if skip_zero_runs:
                    key = row[:4]
                    if s.value == 0:
                        if key in self._zero_runs:
                            self._zero_runs[key] = row   # inside a run: hold back
                            continue
                        self._zero_runs[key] = None      # a run starts: store
                    else:
                        held = self._zero_runs.pop(key, None)
                        if held is not None:
                            batch.append(held)
                batch.append(row)
        self._insert_rows(batch)

    def flush_zero_runs(self) -> None:
        """Store the held-back last zero of every series that is still at zero."""
        with self._zero_lock:
            held = [row for row in self._zero_runs.values() if row is not None]
            for key in list(self._zero_runs):
                self._zero_runs[key] = None
        self._insert_rows(held)

    def _insert_rows(self, batch: list) -> None:
        if not batch:
            return
        with self._lock:
            if self._closed:
                return
            with self._transaction_locked():
                self._conn.executemany(
                    "INSERT INTO metric_samples "
                    "(epoch_id, metric_type, device, labels_json, value, timestep, timestamp) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )

    def query_samples(
        self,
        epoch_id: int,
        metric_type: Optional[str] = None,
        device: Optional[str] = None,
        since: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> List[MetricSample]:
        """Samples of an epoch, ordered by timestep.

        ``since`` keeps samples with ``timestep >= since``. ``limit`` keeps
        the most recently stored ``limit`` samples.
        """
        sql = (
            "SELECT epoch_id, metric_type, device, labels_json, value, timestep, timestamp "
            "FROM metric_samples WHERE epoch_id = ?"
        )
        args: list = [epoch_id]
        if metric_type is not None:
            sql += " AND metric_type = ?"
            args.append(metric_type)
        if device is not None:
            sql += " AND device = ?"
            args.append(device)
        if since is not None:
            sql += " AND timestep >= ?"
            args.append(since)
        if limit is not None:
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(limit)
        else:
            sql += " ORDER BY id ASC"
        with self._read_lock:
            if self._closed:
                return []
            rows = self._read_conn.execute(sql, args).fetchall()
        if limit is not None:
            rows.reverse()
        # Stored order is time order within a series; the sort only matters
        # across series, and it is stable.
        rows.sort(key=lambda r: r["timestep"])
        labels_cache: Dict[str, dict] = {}
        out = []
        for r in rows:
            labels_json = r["labels_json"]
            labels = labels_cache.get(labels_json)
            if labels is None:
                labels = labels_cache[labels_json] = json.loads(labels_json)
            out.append(MetricSample(
                metric_type=r["metric_type"],
                device=r["device"],
                value=r["value"],
                timestep=r["timestep"],
                timestamp=r["timestamp"],
                epoch_id=r["epoch_id"],
                labels=dict(labels),
            ))
        return out

    def distinct_devices(self, epoch_id: int) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT device FROM metric_samples WHERE epoch_id = ? ORDER BY device",
                (epoch_id,),
            ).fetchall()
        return [r["device"] for r in rows]

    # -- metric type metadata -------------------------------------------

    def list_metric_types(self) -> List[MetricTypeMeta]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT metric_type, display_name, unit, chart_kind, sort_order "
                "FROM metric_type_meta "
                "ORDER BY sort_order ASC, metric_type ASC"
            ).fetchall()
        return [MetricTypeMeta(**dict(r)) for r in rows]

    def upsert_metric_type(
        self,
        metric_type: str,
        display_name: str,
        unit: Optional[str] = None,
        chart_kind: str = "line",
        sort_order: int = 100,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO metric_type_meta "
                "(metric_type, display_name, unit, chart_kind, sort_order) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(metric_type) DO UPDATE SET "
                "  display_name = excluded.display_name, "
                "  unit = excluded.unit, "
                "  chart_kind = excluded.chart_kind, "
                "  sort_order = excluded.sort_order",
                (metric_type, display_name, unit, chart_kind, sort_order),
            )

    def close(self) -> None:
        """Close the database. Later inserts and sample queries do nothing, so
        a collector thread that outlives the dashboard cannot crash on it."""
        if self._closed:
            return
        try:
            self.flush_zero_runs()
        finally:
            with self._lock, self._read_lock:
                self._closed = True
                self._read_conn.close()
                self._conn.close()
