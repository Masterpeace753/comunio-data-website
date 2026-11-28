CREATE TABLE IF NOT EXISTS transfermarket_captures (
    snapshot_date DATE PRIMARY KEY,
    captured_at TIMESTAMPTZ NOT NULL,
    ingest_run_id BIGINT REFERENCES ingest_runs(id)
);

INSERT INTO transfermarket_captures (snapshot_date, captured_at)
SELECT snapshot_date, MAX(captured_at)
FROM transfermarket_snapshots
GROUP BY snapshot_date
ON CONFLICT (snapshot_date) DO NOTHING;
