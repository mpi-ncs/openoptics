CREATE TABLE IF NOT EXISTS epochs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name    TEXT    UNIQUE NOT NULL,
    created_at      REAL    NOT NULL,
    topo_image_url  TEXT
);

-- metric_samples.timestep is the chart x-axis: microseconds since the start
-- of the epoch. Polling collectors and reconfig events use wall-clock time,
-- the ns-3 sink uses simulated time. (Epochs recorded by older versions hold
-- a poll counter for BMv2 and simulated milliseconds for ns-3.)
CREATE TABLE IF NOT EXISTS metric_samples (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    epoch_id     INTEGER NOT NULL REFERENCES epochs(id) ON DELETE CASCADE,
    metric_type  TEXT    NOT NULL,
    device       TEXT    NOT NULL,
    labels_json  TEXT    NOT NULL DEFAULT '{}',
    value        REAL    NOT NULL,
    timestep     INTEGER NOT NULL,
    timestamp    REAL    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_samples_epoch_type_device
    ON metric_samples(epoch_id, metric_type, device, timestep);

-- For "the most recent N samples of an epoch" (the history endpoint), which
-- must not sort the whole epoch.
CREATE INDEX IF NOT EXISTS idx_samples_epoch_recent
    ON metric_samples(epoch_id, id);

CREATE TABLE IF NOT EXISTS metric_type_meta (
    metric_type   TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    unit          TEXT,
    chart_kind    TEXT NOT NULL DEFAULT 'line',
    sort_order    INTEGER NOT NULL DEFAULT 100
);
