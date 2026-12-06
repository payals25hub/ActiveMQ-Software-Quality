"""Transactional Git reconciliation and persistent state for the ActiveMQ twin."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
from time import perf_counter, time_ns

import pandas as pd

from extract_git_features import FEATURES, GitFeatureExtractor, git, git_args, git_env, load_graph
from predict_stage6 import ARTIFACT_SHA256, DefectPredictor, MODEL_VERSION, THRESHOLD


class SyncError(RuntimeError):
    def __init__(self, code, message, oid=None):
        super().__init__(message)
        self.code = code
        self.oid = oid


@dataclass(frozen=True)
class Settings:
    repository: Path
    database: Path
    branch: str
    initial_commit: str
    debounce_seconds: float
    poll_seconds: float
    batch_size: int
    ignored_directories: tuple
    watchdog_backend: str = "auto"
    watchdog_poll_seconds: float = .5

    @property
    def ref(self):
        return f"refs/heads/{self.branch}"

    def ignored(self, path):
        parts = PurePosixPath(path).parts
        return any(part in self.ignored_directories or part == ".git" for part in parts)

    def java(self, path):
        name = PurePosixPath(path).name
        return path.endswith(".java") and not name.startswith((".", "#", "~")) and not self.ignored(path)


def settings_from(path, project, **overrides):
    values = json.loads(Path(path).read_text())
    values.update({key: value for key, value in overrides.items() if value is not None})
    for key in ("repository", "database"):
        values[key] = (project / values[key]).resolve()
    values["ignored_directories"] = tuple(values["ignored_directories"])
    settings = Settings(**values)
    if not 0 < settings.debounce_seconds <= settings.poll_seconds or not 1 <= settings.batch_size <= 100:
        raise ValueError("Use a positive debounce, poll >= debounce, and batch size from 1 to 100")
    if settings.watchdog_backend not in {"auto", "polling"} or settings.watchdog_poll_seconds <= 0:
        raise ValueError("Watchdog backend must be auto or polling, with a positive polling interval")
    git(settings.repository, "check-ref-format", settings.ref)
    if Path(git(settings.repository, "rev-parse", "--show-toplevel").decode().strip()).resolve() != settings.repository:
        raise ValueError("Configured repository must be the Git worktree root")
    if git(settings.repository, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Twin scoring requires a full, non-shallow Git history")
    if settings.database.is_relative_to(settings.repository):
        raise ValueError("Keep the SQLite database outside the monitored worktree")
    return settings


@contextmanager
def database(path, initialize=False, readonly=False):
    if initialize:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise ValueError(f"Twin is not initialized: {path}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro" if readonly else path,
                                 uri=readonly, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        if initialize:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(Path(__file__).with_name("stage7_schema.sql").read_text())
        if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("Unsupported twin database schema version")
        yield connection
    finally:
        connection.close()


def log(connection, level, code, oid=None, **detail):
    connection.execute("INSERT INTO sync_log(created_ns,level,code,commit_oid,detail) VALUES(?,?,?,?,?)",
                       (time_ns(), level, code, oid, json.dumps(detail, allow_nan=False)))


def repo_state(connection, settings):
    state = connection.execute("SELECT * FROM repository WHERE singleton=1").fetchone()
    if state is None:
        raise ValueError("Run init before synchronizing")
    if (state["root"], state["branch"], state["model_version"], state["feature_order"],
        state["ignore_policy"]) != (str(settings.repository), settings.branch, MODEL_VERSION,
                                   json.dumps(FEATURES), json.dumps(settings.ignored_directories)):
        raise ValueError("Database belongs to a different worktree, branch, model or path policy")
    return state


def branch_head(settings):
    result = subprocess.run(git_args(settings.repository, "symbolic-ref", "-q", "HEAD"),
                            capture_output=True, env=git_env())
    actual = result.stdout.decode().strip()
    if actual != settings.ref:
        raise SyncError("branch_changed", f"Expected {settings.ref}; checkout is {actual or 'detached HEAD'}")
    try:
        return resolve(settings, settings.ref)
    except subprocess.CalledProcessError as exc:
        raise SyncError("branch_ref_missing", f"Cannot resolve {settings.ref}") from exc


def resolve(settings, revision):
    return git(settings.repository, "rev-parse", "--verify", "--end-of-options",
               f"{revision}^{{commit}}").decode().strip()


def first_parent_range(settings, cursor, tip):
    if cursor == tip:
        return []
    rows = git(settings.repository, "rev-list", "--first-parent", "--reverse", "--parents",
               tip, f"^{cursor}").decode().splitlines()
    previous = cursor
    commits = []
    for line in rows:
        fields = line.split()
        if fields[1:2] != [previous]:
            break
        previous = fields[0]
        commits.append(previous)
    if previous != tip:
        raise SyncError("history_rewrite", f"{cursor} is outside the first-parent chain ending at {tip}", tip)
    return commits


def tree_inventory(settings, oid):
    records = git(settings.repository, "ls-tree", "-r", "-z", oid).split(b"\0")
    for record in records:
        if record:
            header, path = record.split(b"\t", 1)
            mode, _, blob = header.decode().split()
            name = path.decode("utf-8", "surrogateescape")
            if settings.java(name):
                yield name, blob, mode


def initialize(connection, settings, revision=None):
    branch_tip = branch_head(settings)
    oid = resolve(settings, revision or settings.initial_commit)
    first_parent_range(settings, oid, branch_tip)
    with connection:
        existing = connection.execute("SELECT * FROM repository").fetchone()
        if existing:
            repo_state(connection, settings)
            if revision is not None and existing["initial_commit"] != oid:
                raise ValueError("Database already initialized from another commit; use a separate database")
            return existing["initial_commit"]
        header = git(settings.repository, "show", "-s", "--format=%ct %P", oid).decode().split()
        connection.execute("INSERT INTO commits VALUES(?,?,?,?,?,?)",
                           (oid, header[1] if len(header) > 1 else None, int(header[0]),
                            "baseline", "baseline", time_ns()))
        for path, blob, mode in tree_inventory(settings, oid):
            row = connection.execute("INSERT INTO files(path,blob_oid,git_mode,active,last_commit) VALUES(?,?,?,1,?)",
                                     (path, blob, mode, oid))
            connection.execute(
                """INSERT INTO snapshots(commit_oid,file_id,path,change_type,blob_oid,git_mode,scoring_status)
                   VALUES(?,?,?,'baseline',?,?,'unscored_baseline')""", (oid, row.lastrowid, path, blob, mode))
        connection.execute(
            """INSERT INTO repository(singleton,root,branch,initial_commit,last_commit,model_version,
                feature_order,ignore_policy) VALUES(1,?,?,?,?,?,?,?)""",
            (str(settings.repository), settings.branch, oid, oid, MODEL_VERSION, json.dumps(FEATURES),
             json.dumps(settings.ignored_directories)))
        log(connection, "info", "initialized", oid)
    return oid


def pending_entries(settings):
    head = branch_head(settings)
    result = subprocess.run(git_args(settings.repository, "--no-optional-locks", "status", "--porcelain=v1",
                                     "-z", "--untracked-files=all", "--renames"),
                            stdout=subprocess.PIPE, check=True, env=git_env()).stdout
    fields = iter(result.split(b"\0"))
    pending = {}
    for entry in fields:
        if not entry:
            continue
        status, path = entry[:2].decode(), entry[3:].decode("utf-8", "surrogateescape")
        source = next(fields).decode("utf-8", "surrogateescape") if set(status) & {"R", "C"} else None
        if settings.java(path) or (source and settings.java(source)):
            pending[path] = (source, status)
    if branch_head(settings) != head:
        raise SyncError("pending_head_moved", "HEAD changed during the pending scan; will retry")
    return pending


def refresh_pending(connection, settings, events=()):
    now = time_ns()
    with connection:
        connection.executemany(
            "INSERT INTO file_events(kind,path,destination,received_ns,persisted_ns,occurrences) VALUES(?,?,?,?,?,?)",
            [(kind, path, destination, received, now, count)
             for (kind, path, destination), (received, count) in events])
    observed = pending_entries(settings)
    touched = {path for (_, source, destination), _ in events
               for path in (source, destination) if path is not None}
    existing = {row["path"]: (row["old_path"], row["git_status"])
                for row in connection.execute("SELECT path,old_path,git_status FROM pending")}
    with connection:
        connection.executemany("DELETE FROM pending WHERE path=?",
                               [(path,) for path in existing.keys() - observed.keys()])
        connection.executemany(
            """INSERT INTO pending(path,old_path,git_status,first_seen_ns,updated_ns) VALUES(?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET old_path=excluded.old_path,git_status=excluded.git_status,
                   updated_ns=excluded.updated_ns""",
            [(path, source, status, now, now) for path, (source, status) in observed.items()
             if existing.get(path) != (source, status) or path in touched or source in touched])
        connection.execute("UPDATE repository SET last_pending_scan_ns=? WHERE singleton=1", (time_ns(),))
    return observed


def file_plans(settings, info):
    for change in info.changes.values():
        old = settings.java(change.old) and change.old_mode != "000000"
        new = settings.java(change.new) and change.new_mode != "000000"
        if not old and not new:
            continue
        source = change.old if old and change.status != "C" else None
        destination = change.new if new else None
        match change.status:
            case "R":
                kind = "renamed" if source and destination else ("added" if destination else "deleted")
            case "C":
                kind = "added"
            case _:
                kind = "modified" if source and destination else ("added" if destination else "deleted")
        if len(info.parents) > 1:
            status = "unsupported_merge"
        elif change.status == "R" and not (old and new):
            status = "unsupported_cross_scope_rename"
        elif any(mode not in {"000000", "100644", "100755"} for mode in (change.old_mode, change.new_mode)):
            status = "unsupported_git_mode"
        elif change.status not in "AMDR" or (not change.content_changed and change.status != "R"):
            status = "unsupported_mode_or_type_change"
        else:
            status = None
        yield source, destination, kind, change, status


class Synchronizer:
    """One writer replays the configured branch in bounded first-parent batches."""

    def __init__(self, connection, settings, *, extractor=None, predictor=None):
        self.db = connection
        self.settings = settings
        self.extractor = extractor
        self.predictor = predictor
        self.graph = {}
        self.last_pause = None

    def scoring(self, cursor, delta, plans):
        requests = defaultdict(set)
        for oid, changes in plans.items():
            for old, new, _, _, skip in changes:
                if skip is None:
                    requests[oid].add(new or old)
        if not requests:
            if cursor in self.graph:
                self.graph.update(delta)
            return {}, 0.0, 0.0, False
        started = perf_counter()
        cold = cursor not in self.graph
        if cold:
            self.graph.update(load_graph(self.settings.repository, {cursor}))
        self.graph.update(delta)
        ancestry = {}
        for oid in requests:
            current = oid
            while current is not None and current not in ancestry:
                item = self.graph[current]
                ancestry[current] = item
                current = item.parents[0] if item.parents else None
        if self.extractor is None:
            self.extractor = GitFeatureExtractor(self.settings.repository)
        extracted = self.extractor.extract_many(requests, graph=ancestry)
        extraction = perf_counter() - started
        started = perf_counter()
        scorable = {}
        result = {}
        for key in [(oid, path) for oid, paths in requests.items() for path in sorted(paths)]:
            values, status, _ = extracted[key]
            if values is None:
                if status in {"missing_commit", "path_not_in_first_parent_diff"}:
                    raise SyncError("extraction_failed", f"{key[1]}: {status}", key[0])
                result[key] = (status, None, None)
            elif tuple(values) != FEATURES:
                raise SyncError("schema_mismatch", f"Stage 4 feature order differs for {key[1]}", key[0])
            elif status not in {"ok", "current_java_parse_error"}:
                result[key] = (status, None, None)
            else:
                scorable[key] = values
        if scorable:
            if self.predictor is None:
                self.predictor = DefectPredictor()
            require_schema = tuple(self.predictor.features) == FEATURES
            if not require_schema:
                raise SyncError("schema_mismatch", "Stage 6 feature order differs")
            scores = self.predictor.score_frame(pd.DataFrame(list(scorable.values()), columns=FEATURES))
            for key, value, score in zip(scorable, scorable.values(), scores, strict=True):
                status = "scored" if extracted[key][1] == "ok" else "scored_with_frozen_imputation"
                result[key] = (status, list(value.values()), float(score))
        return result, extraction, perf_counter() - started, cold

    def apply_commit(self, oid, info, plans, scoring, mode):
        db = self.db
        status = "unsupported_merge" if len(info.parents) > 1 else "processed"
        db.execute("INSERT INTO commits VALUES(?,?,?,?,?,?)",
                   (oid, info.parents[0] if info.parents else None, info.stamp, mode, status, time_ns()))
        if status == "unsupported_merge":
            log(db, "warning", status, oid, parents=info.parents, policy="apply first-parent inventory; no scoring")
        sources = {}
        for old, _, _, change, _ in plans:
            if old is not None:
                row = db.execute("SELECT id,blob_oid,git_mode FROM files WHERE path=? AND active=1",
                                 (old,)).fetchone()
                if row is None or (row["blob_oid"], row["git_mode"]) != (change.before, change.old_mode):
                    raise SyncError("inventory_mismatch", f"Missing or divergent parent file {old}", oid)
                sources[old] = row["id"]
                db.execute("UPDATE files SET active=0 WHERE id=?", (row["id"],))
        for old, new, kind, change, skip in plans:
            path = new or old
            blob = change.after if new else None
            git_mode = change.new_mode if new else None
            if old is not None:
                file_id = sources[old]
                db.execute("UPDATE files SET path=?,blob_oid=?,git_mode=?,active=?,last_commit=? WHERE id=?",
                           (path, blob, git_mode, int(new is not None), oid, file_id))
            else:
                file_id = db.execute(
                    "INSERT INTO files(path,blob_oid,git_mode,active,last_commit) VALUES(?,?,?,1,?)",
                    (path, blob, git_mode, oid)).lastrowid
            score_status, vector, score = (skip, None, None) if skip else scoring[oid, path]
            snapshot = db.execute(
                """INSERT INTO snapshots(commit_oid,file_id,path,old_path,change_type,blob_oid,prior_blob_oid,
                   git_mode,scoring_status) VALUES(?,?,?,?,?,?,?,?,?)""",
                (oid, file_id, path, old, kind, blob, change.before if old else None, git_mode, score_status)).lastrowid
            if vector is not None:
                db.execute("INSERT INTO feature_vectors VALUES(?,?)",
                           (snapshot, json.dumps(vector, allow_nan=False)))
                flag = int(score >= THRESHOLD)
                db.execute("INSERT INTO predictions VALUES(?,?,?,?,?)", (snapshot, score, flag, THRESHOLD, MODEL_VERSION))
                if flag:
                    db.execute("INSERT INTO risk_alerts VALUES(?,?)", (snapshot, time_ns()))
            elif score_status != "unsupported_merge":
                log(db, "warning", score_status, oid, path=path)

    def sync(self, mode="replay", until=None, stop=None, trigger="manual"):
        db = self.db
        settings = self.settings
        active = None
        total = 0
        try:
            cursor = repo_state(db, settings)["last_commit"]
            head = branch_head(settings)
            tip = resolve(settings, until) if until else head
            if until:
                first_parent_range(settings, tip, head)
            pending = first_parent_range(settings, cursor, tip)
            for offset in range(0, len(pending), settings.batch_size):
                if stop and stop.is_set():
                    break
                batch = pending[offset:offset + settings.batch_size]
                active = batch[0]
                batch_started = perf_counter()
                git_started = perf_counter()
                delta = load_graph(settings.repository, batch, no_walk=True)
                plans = {oid: list(file_plans(settings, delta[oid])) for oid in batch}
                git_seconds = perf_counter() - git_started
                scores, extraction, inference, cold = self.scoring(cursor, delta, plans)
                first_parent_range(settings, batch[-1], branch_head(settings))
                db_start = perf_counter()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if repo_state(db, settings)["last_commit"] != cursor:
                        raise SyncError("cursor_changed", "Another synchronizer advanced the cursor", cursor)
                    for oid in batch:
                        active = oid
                        self.apply_commit(oid, delta[oid], plans[oid], scores, mode)
                    cursor = batch[-1]
                    db.execute("UPDATE repository SET last_commit=? WHERE singleton=1", (cursor,))
                db_seconds = perf_counter() - db_start
                with db:
                    log(db, "info", "batch_committed", cursor, mode=mode, trigger=trigger,
                        first_commit=batch[0], commits=len(batch),
                        files=sum(len(plan) for plan in plans.values()),
                        scored=sum(score is not None for _, _, score in scores.values()),
                        git_plan_seconds=git_seconds, feature_extraction_seconds=extraction,
                        inference_seconds=inference, database_seconds=db_seconds,
                        end_to_end_sync_seconds=perf_counter() - batch_started, cold_history_cache=cold,
                        model_sha256=ARTIFACT_SHA256)
                total += len(batch)
            self.last_pause = None
            return total
        except Exception as exc:
            code = exc.code if isinstance(exc, SyncError) else "sync_failed"
            oid = exc.oid if isinstance(exc, SyncError) and exc.oid else active
            signature = (code, str(exc), oid)
            if code not in {"branch_changed", "history_rewrite", "branch_ref_missing"} or self.last_pause != signature:
                with db:
                    log(db, "error", code, oid, message=str(exc), mode=mode, exception=type(exc).__name__)
            self.last_pause = signature
            raise
