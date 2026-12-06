"""Transactional SQLite storage for a single repository/ref and operating mode."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


DEFAULT_DB = Path("data/digital_twin.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS twin (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    repository TEXT NOT NULL, origin TEXT, ref TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('replay', 'live')),
    model_sha256 TEXT NOT NULL, threshold REAL NOT NULL,
    baseline_commit TEXT, checkpoint TEXT, synchronized_at TEXT
);
CREATE TABLE IF NOT EXISTS commits (
    revision TEXT PRIMARY KEY, parent TEXT, committed_at TEXT NOT NULL,
    synchronized_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (
    revision TEXT NOT NULL REFERENCES commits(revision), path TEXT NOT NULL,
    kind TEXT NOT NULL, old_path TEXT, features_json TEXT,
    raw_score REAL CHECK (raw_score BETWEEN 0 AND 1),
    risk_flag INTEGER CHECK (risk_flag IN (0, 1)),
    CHECK ((features_json IS NULL AND raw_score IS NULL AND risk_flag IS NULL)
        OR (features_json IS NOT NULL AND raw_score IS NOT NULL AND risk_flag IS NOT NULL)),
    PRIMARY KEY (revision, path)
);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY, status TEXT NOT NULL CHECK (status IN ('active', 'deleted', 'renamed')),
    changed_at_commit TEXT NOT NULL, scored_at_commit TEXT, raw_score REAL,
    risk_flag INTEGER, renamed_to TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    revision TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (revision, path),
    FOREIGN KEY (revision, path) REFERENCES changes(revision, path)
);
CREATE TABLE IF NOT EXISTS unsupported (
    revision TEXT NOT NULL REFERENCES commits(revision), path TEXT NOT NULL,
    code TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY (revision, path)
);
CREATE TABLE IF NOT EXISTS sync_events (
    id INTEGER PRIMARY KEY, checkpoint TEXT NOT NULL, target TEXT NOT NULL,
    code TEXT NOT NULL, detail TEXT NOT NULL, first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1, resolved_at TEXT,
    UNIQUE (checkpoint, target, code, detail)
);
CREATE INDEX IF NOT EXISTS changes_by_path ON changes(path, revision);
CREATE VIEW IF NOT EXISTS risk_history AS
    SELECT changes.*, commits.committed_at, commits.synchronized_at
    FROM changes JOIN commits USING (revision) WHERE raw_score IS NOT NULL;
"""


class SyncError(RuntimeError):
    pass


@dataclass(frozen=True)
class FileChange:
    path: str
    kind: str
    old_path: str | None = None
    features: dict | None = None
    score: float | None = None
    flag: bool | None = None
    unsupported: tuple[str, str] | None = None


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StateManager:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def identity(self):
        with self.connection() as db:
            row = db.execute("SELECT * FROM twin WHERE id = 1").fetchone()
            return dict(row) if row else None

    def initialize(self, identity, baseline, paths):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM twin WHERE id = 1").fetchone()
            if row:
                if any(row[name] != value for name, value in identity.items()):
                    raise SyncError("Database already belongs to another repository, ref, mode or frozen model.")
                return
            db.execute("""INSERT INTO twin(id, repository, origin, ref, mode, model_sha256, threshold,
                           baseline_commit, checkpoint) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (*identity.values(), baseline, baseline))
            db.executemany("INSERT INTO files(path, status, changed_at_commit) VALUES (?, 'active', ?)",
                           ((path, baseline) for path in paths))

    def failure(self, checkpoint, target, code, detail):
        now = utc_now()
        with self.connection() as db:
            db.execute("""INSERT INTO sync_events(checkpoint, target, code, detail, first_seen, last_seen)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(checkpoint, target, code, detail) DO UPDATE
                        SET last_seen = excluded.last_seen, attempts = attempts + 1, resolved_at = NULL""",
                       (checkpoint or "", target or "", code, str(detail), now, now))

    def resolve_ref_events(self):
        with self.connection() as db:
            db.execute("""UPDATE sync_events SET resolved_at = ?
                        WHERE resolved_at IS NULL AND code IN ('missing_ref', 'non_fast_forward')""",
                       (utc_now(),))

    def apply(self, revision, parent, committed_at, changes, unsupported_commit=None):
        now = utc_now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM commits WHERE revision = ?", (revision,)).fetchone():
                return False
            row = db.execute("SELECT checkpoint FROM twin WHERE id = 1").fetchone()
            if row is None or row["checkpoint"] != parent:
                raise SyncError(f"Checkpoint does not match first parent for {revision}.")
            db.execute("INSERT INTO commits VALUES (?, ?, ?, ?)", (revision, parent, committed_at, now))
            if unsupported_commit:
                db.execute("INSERT INTO unsupported VALUES (?, '', ?, ?)", (revision, *unsupported_commit))
            # Retire all rename sources before writing destinations, including paths reused in this commit.
            for change in changes:
                if change.old_path and change.kind == "RENAME":
                    self._file(db, change.old_path, "renamed", revision, None, None, change.path)
            for change in changes:
                db.execute("INSERT INTO changes VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (revision, change.path, change.kind, change.old_path,
                            json.dumps(change.features) if change.features is not None else None,
                            change.score, change.flag))
                if change.unsupported:
                    db.execute("INSERT INTO unsupported VALUES (?, ?, ?, ?)",
                               (revision, change.path, *change.unsupported))
                status = "deleted" if change.kind == "DELETE" else "active"
                score, flag = (change.score, change.flag) if status == "active" else (None, None)
                self._file(db, change.path, status, revision, score, flag, None)
                if change.flag:
                    db.execute("INSERT INTO alerts VALUES (?, ?, ?)", (revision, change.path, now))
            db.execute("UPDATE twin SET checkpoint = ?, synchronized_at = ? WHERE id = 1", (revision, now))
            db.execute("""UPDATE sync_events SET resolved_at = ?
                          WHERE target = ? AND code = 'commit_failure' AND resolved_at IS NULL""",
                       (now, revision))
            return True

    @staticmethod
    def _file(db, path, status, revision, score, flag, renamed_to):
        db.execute("""INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?)
                      ON CONFLICT(path) DO UPDATE SET status=excluded.status,
                      changed_at_commit=excluded.changed_at_commit, scored_at_commit=excluded.scored_at_commit,
                      raw_score=excluded.raw_score, risk_flag=excluded.risk_flag, renamed_to=excluded.renamed_to""",
                   (path, status, revision, revision if score is not None else None, score, flag, renamed_to))

    def counts(self):
        queries = {
            "processed_commits": "SELECT count(*) FROM commits",
            "tracked_paths": "SELECT count(*) FROM files",
            "active_files": "SELECT count(*) FROM files WHERE status='active'",
            "active_scored_files": "SELECT count(*) FROM files WHERE status='active' AND raw_score IS NOT NULL",
            "file_changes": "SELECT count(*) FROM changes",
            "predictions": "SELECT count(*) FROM risk_history",
            "alerts": "SELECT count(*) FROM alerts",
            "unsupported_commits": "SELECT count(*) FROM unsupported WHERE path=''",
            "unsupported_files": "SELECT count(*) FROM unsupported WHERE path<>''",
            "unresolved_sync_events": "SELECT count(*) FROM sync_events WHERE resolved_at IS NULL",
        }
        with self.connection() as db:
            return {name: db.execute(sql).fetchone()[0] for name, sql in queries.items()}

