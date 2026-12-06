"""Initialize, run and inspect the persistent ActiveMQ Digital Twin backend."""

import argparse
import json
import logging
from pathlib import Path
import signal
from threading import Event

from predict_stage6 import PROJECT
from twin_state import Synchronizer, database, initialize, refresh_pending, repo_state, settings_from
from twin_watch import monitor, request_stop, writer_lock


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=PROJECT / "config/stage7.json")
    parser.add_argument("--repository")
    parser.add_argument("--database")
    parser.add_argument("--branch")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Record an unscored baseline inventory")
    init.add_argument("--at", help="Baseline commit or ref on the configured first-parent chain")
    sync = commands.add_parser("sync", help="Replay reachable commits after the last successful commit")
    sync.add_argument("--until", help="Stop historical replay at this reachable commit")
    commands.add_parser("watch", help="Start continuous Watchdog and Git reconciliation")
    commands.add_parser("stop", help="Ask the active watcher to finish and exit")
    commands.add_parser("status", help="Show repository cursor, inventory counts and pending paths")
    files = commands.add_parser("files", help="Show current and deleted file identities")
    files.add_argument("--path")
    history = commands.add_parser("history", help="Show file snapshots and prediction history")
    history.add_argument("--path")
    commands.add_parser("alerts", help="Show review alerts")
    commands.add_parser("errors", help="Show synchronization errors and warnings")
    commands.add_parser("logs", help="Show synchronization logs and timings")
    for name in ("files", "history", "alerts", "errors", "logs"):
        commands.choices[name].add_argument("--limit", type=int, default=50)
    return parser.parse_args(argv)


def inspect(db, settings, args):
    state = dict(repo_state(db, settings))
    if args.command == "status":
        state["counts"] = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                           for table in ("commits", "files", "snapshots", "predictions", "risk_alerts", "pending")}
        state["counts"]["active_files"] = db.execute("SELECT count(*) FROM files WHERE active=1").fetchone()[0]
        state["pending"] = [dict(row) for row in db.execute("SELECT * FROM pending ORDER BY path")]
        return state
    limit = max(1, min(args.limit, 1000))
    if args.command == "files":
        query = "SELECT * FROM files"
        params = (limit,)
        if args.path:
            query += " WHERE path=?"
            params = (args.path, limit)
        rows = db.execute(query + " ORDER BY active DESC,path LIMIT ?", params)
    elif args.command in {"history", "alerts"}:
        query = """SELECT s.*,c.mode,c.committer_epoch,p.raw_score,p.classification,p.threshold,p.model_version,
                   a.created_ns AS alerted_ns FROM snapshots s JOIN commits c ON c.oid=s.commit_oid
                   LEFT JOIN predictions p ON p.snapshot_id=s.id LEFT JOIN risk_alerts a ON a.snapshot_id=s.id"""
        filters, values = [], []
        if args.command == "alerts":
            filters.append("a.snapshot_id IS NOT NULL")
        elif args.path:
            filters.append("s.file_id IN (SELECT file_id FROM snapshots WHERE path=? OR old_path=?)")
            values.extend([args.path, args.path])
        if filters:
            query += " WHERE " + " AND ".join(filters)
        rows = db.execute(query + " ORDER BY s.id DESC LIMIT ?", [*values, limit])
    else:
        query = "SELECT * FROM sync_log" + (" WHERE level IN ('error','warning')" if args.command == "errors" else "")
        rows = db.execute(query + " ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(row) | {"detail": json.loads(row["detail"])} for row in rows]
    return [dict(row) for row in rows]


def main(argv=None):
    args = arguments(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = settings_from(args.config, PROJECT, repository=args.repository,
                                 database=args.database, branch=args.branch)
        command = args.command
        if command == "stop":
            active = request_stop(settings.database)
            result = {"stop_requested": active}
        elif command in {"init", "sync", "watch"}:
            with writer_lock(settings.database, command) as marker:
                if command == "watch":
                    with database(settings.database, readonly=True) as db:
                        repo_state(db, settings)
                    stop = Event()
                    for signum in (signal.SIGINT, signal.SIGTERM):
                        signal.signal(signum, lambda *_: stop.set())
                    print(f"Monitoring {settings.repository} [{settings.branch}]; SQLite {settings.database}", flush=True)
                    monitor(settings, stop, stop_marker=marker)
                    result = {"stopped": True}
                else:
                    with database(settings.database, initialize=command == "init") as db:
                        if command == "init":
                            result = {"initial_commit": initialize(db, settings, args.at)}
                        else:
                            result = {"processed": Synchronizer(db, settings).sync(until=args.until)}
                        refresh_pending(db, settings)
        else:
            with database(settings.database, readonly=True) as db:
                result = inspect(db, settings, args)
    except Exception as exc:
        logging.error("%s", exc)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
