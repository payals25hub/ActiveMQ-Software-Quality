"""Bounded, read-only data access for the Streamlit dashboard."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from time import time_ns

try:
    import fcntl
except ImportError:
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
FROZEN = json.loads((ROOT / "models/stage6/manifest.json").read_text())
THRESHOLD = FROZEN["threshold"]


@dataclass(frozen=True)
class Source:
    name: str
    path: Path
    mode: str


SOURCES = {
    "ActiveMQ · Live": Source("ActiveMQ", ROOT / "state/stage7/activemq.sqlite3", "Live"),
    "ActiveMQ · Manual demo (live)": Source(
        "ActiveMQ manual demo", ROOT / "state/stage8/manual-demo/twin.sqlite3", "Live"
    ),
    "Stage 8 · Recorded demo": Source("ActiveMQ demo clone", ROOT / "state/stage8/live.sqlite3", "Recorded demo"),
    "Stage 8 · Recent replay": Source("ActiveMQ", ROOT / "state/stage8/replay.sqlite3", "Read-only replay"),
    "Stage 8 · Transport history": Source("ActiveMQ", ROOT / "state/stage8/risk-history.sqlite3", "Read-only replay"),
}


@contextmanager
def reader(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.4)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db
    finally:
        db.close()


def query(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def utc(value, *, seconds=False):
    if value is None:
        return "—"
    return datetime.fromtimestamp(value if seconds else value / 1e9, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def watcher(source, heartbeat, now=None, max_age_seconds=12):
    if source.mode != "Live":
        return "Evidence only", "This source is a recorded database."
    if fcntl is None:
        return "Unknown", "The local POSIX writer lock cannot be checked on this host."
    lock = source.path.with_suffix(source.path.suffix + ".lock")
    try:
        with lock.open() as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                owner = json.load(handle)
                if owner.get("mode") != "watch":
                    return "Unknown", "A non-watcher writer currently holds the lock."
                age = ((time_ns() if now is None else now) - heartbeat) / 1e9 if heartbeat else None
                if age is not None and 0 <= age <= max_age_seconds:
                    return "Watching", f"Writer lock held · last worktree scan {age:.1f}s ago."
                return "Stale", "Watcher lock held but the worktree heartbeat is missing or old."
            else:
                return "Stopped", "No process holds the local writer lock."
    except (OSError, ValueError, AttributeError):
        return "Unknown", "The local watcher lock could not be verified."


FIELDS = """
f.id AS file_id, f.path, f.active, f.last_commit, f.blob_oid, f.git_mode,
s.scoring_status, p.raw_score, p.classification,
EXISTS (SELECT 1 FROM pending x WHERE x.path=f.path OR x.old_path=f.path) AS pending
"""
LATEST = """
FROM files f JOIN snapshots s ON s.commit_oid=f.last_commit AND s.file_id=f.id
LEFT JOIN predictions p ON p.snapshot_id=s.id
"""


def repository(db):
    return query(db, """
        SELECT r.*, c.synced_ns,
          (SELECT count(*) FROM files WHERE active=1) AS monitored,
          (SELECT count(*) """ + LATEST + """ WHERE f.active=1 AND p.snapshot_id IS NOT NULL) AS scored,
          (SELECT count(*) FROM pending) AS pending,
          (SELECT count(*) FROM commits WHERE mode!='baseline') AS commits,
          (SELECT count(*) FROM predictions) AS predictions,
          (SELECT count(*) FROM risk_alerts) AS alerts
        FROM repository r JOIN commits c ON c.oid=r.last_commit
        WHERE r.singleton=1
    """)[0]


def pending(db, limit=100):
    return query(db, "SELECT * FROM pending ORDER BY updated_ns DESC LIMIT ?", (limit,))


def activity(db):
    return (
        query(db, "SELECT * FROM file_events ORDER BY id DESC LIMIT 40"),
        query(db, """
            SELECT c.oid,c.mode,c.status,c.committer_epoch,c.synced_ns,
                   count(s.id) AS java_changes,count(p.snapshot_id) AS scored
            FROM (SELECT * FROM commits WHERE mode!='baseline' ORDER BY rowid DESC LIMIT 40) c
            LEFT JOIN snapshots s ON s.commit_oid=c.oid LEFT JOIN predictions p ON p.snapshot_id=s.id
            GROUP BY c.oid ORDER BY c.synced_ns DESC
        """),
        query(db, """SELECT s.path,s.old_path,s.change_type,s.scoring_status,s.commit_oid,c.synced_ns
                     FROM snapshots s JOIN commits c ON c.oid=s.commit_oid
                     WHERE s.change_type!='baseline' ORDER BY s.id DESC LIMIT 40"""),
    )


def search_files(db, term, state, sort, limit=100, offset=0):
    predicate = {
        "All": "1", "Scored": "f.active=1 AND p.snapshot_id IS NOT NULL",
        "Review recommended": "f.active=1 AND p.classification=1",
        "Below threshold": "f.active=1 AND p.classification=0",
        "Pending": "f.active=1 AND EXISTS (SELECT 1 FROM pending WHERE path=f.path OR old_path=f.path)",
        "Unscored": "f.active=1 AND s.scoring_status='unscored_baseline'",
        "Unsupported": "f.active=1 AND p.snapshot_id IS NULL AND s.scoring_status!='unscored_baseline'",
        "Deleted": "f.active=0",
    }[state]
    order = {"Highest score": "p.raw_score DESC NULLS LAST, f.path",
             "Lowest score": "p.raw_score ASC NULLS LAST, f.path", "Path": "f.path"}[sort]
    return query(db, f"SELECT {FIELDS} {LATEST} WHERE instr(lower(f.path),lower(?))>0 AND ({predicate}) "
                     f"ORDER BY {order}, f.id LIMIT ? OFFSET ?", (term, limit, offset))


def file_history(db, file_id):
    return query(db, """
        SELECT s.*, c.committer_epoch,c.synced_ns,c.mode,c.first_parent,
               p.raw_score,p.classification,p.threshold,p.model_version,v.ordered_values
        FROM snapshots s JOIN commits c ON c.oid=s.commit_oid
        LEFT JOIN predictions p ON p.snapshot_id=s.id
        LEFT JOIN feature_vectors v ON v.snapshot_id=s.id
        WHERE s.file_id=? ORDER BY s.id DESC
    """, (file_id,))


def alerts(db, limit, offset):
    return query(db, """
        SELECT s.path,s.commit_oid,p.raw_score,p.threshold,a.created_ns,p.model_version
        FROM risk_alerts a JOIN predictions p ON p.snapshot_id=a.snapshot_id
        JOIN snapshots s ON s.id=a.snapshot_id
        ORDER BY a.snapshot_id DESC LIMIT ? OFFSET ?
    """, (limit, offset))


def predictions(db, limit=30):
    """Return official committed predictions in newest publication order."""
    return query(db, """
        SELECT s.path,s.commit_oid,s.change_type,s.scoring_status,c.committer_epoch,
               c.synced_ns,c.mode,p.raw_score,p.classification,p.threshold,p.model_version,
               v.ordered_values
        FROM predictions p JOIN snapshots s ON s.id=p.snapshot_id
        JOIN commits c ON c.oid=s.commit_oid
        LEFT JOIN feature_vectors v ON v.snapshot_id=s.id
        ORDER BY p.snapshot_id DESC LIMIT ?
    """, (limit,))


def performance(db):
    batches = query(db, "SELECT * FROM sync_log WHERE code='batch_committed' ORDER BY id DESC LIMIT 60")
    problems = query(db, "SELECT * FROM sync_log WHERE level IN ('error','warning') ORDER BY id DESC LIMIT 50")
    unsupported = query(db, """
        SELECT scoring_status AS status, count(*) AS changes FROM snapshots
        WHERE scoring_status NOT IN ('scored','scored_with_frozen_imputation','unscored_baseline')
        GROUP BY scoring_status ORDER BY changes DESC
    """)
    return batches, problems, unsupported
