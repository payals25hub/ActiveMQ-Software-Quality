PRAGMA user_version = 1;
CREATE TABLE IF NOT EXISTS repository (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    root TEXT NOT NULL, branch TEXT NOT NULL, initial_commit TEXT NOT NULL,
    last_commit TEXT NOT NULL, model_version TEXT NOT NULL, feature_order TEXT NOT NULL,
    ignore_policy TEXT NOT NULL, last_pending_scan_ns INTEGER
);
CREATE TABLE IF NOT EXISTS commits (
    oid TEXT PRIMARY KEY, first_parent TEXT, committer_epoch INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('baseline','replay','recovery','live')),
    status TEXT NOT NULL CHECK(status IN ('baseline','processed','unsupported_merge')),
    synced_ns INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, blob_oid TEXT, git_mode TEXT,
    active INTEGER NOT NULL CHECK(active IN (0,1)),
    last_commit TEXT NOT NULL REFERENCES commits(oid)
);
CREATE UNIQUE INDEX IF NOT EXISTS active_file_path ON files(path) WHERE active=1;
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY, commit_oid TEXT NOT NULL REFERENCES commits(oid),
    file_id INTEGER NOT NULL REFERENCES files(id), path TEXT NOT NULL, old_path TEXT,
    change_type TEXT NOT NULL, blob_oid TEXT, prior_blob_oid TEXT, git_mode TEXT,
    scoring_status TEXT NOT NULL, UNIQUE(commit_oid,file_id)
);
CREATE TABLE IF NOT EXISTS feature_vectors (
    snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id), ordered_values TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS predictions (
    snapshot_id INTEGER PRIMARY KEY REFERENCES snapshots(id), raw_score REAL NOT NULL
        CHECK(raw_score BETWEEN 0 AND 1),
    classification INTEGER NOT NULL CHECK(classification IN (0,1)),
    threshold REAL NOT NULL CHECK(threshold BETWEEN 0 AND 1), model_version TEXT NOT NULL,
    CHECK(classification = (raw_score >= threshold))
);
CREATE TABLE IF NOT EXISTS risk_alerts (
    snapshot_id INTEGER PRIMARY KEY REFERENCES predictions(snapshot_id), created_ns INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (
    path TEXT PRIMARY KEY, old_path TEXT, git_status TEXT NOT NULL,
    first_seen_ns INTEGER NOT NULL, updated_ns INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS file_events (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL, destination TEXT,
    received_ns INTEGER NOT NULL, persisted_ns INTEGER NOT NULL,
    occurrences INTEGER NOT NULL CHECK(occurrences > 0)
);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY, created_ns INTEGER NOT NULL, level TEXT NOT NULL,
    code TEXT NOT NULL, commit_oid TEXT, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshot_file_history ON snapshots(file_id, id);
CREATE INDEX IF NOT EXISTS snapshot_path_history ON snapshots(path, id);
