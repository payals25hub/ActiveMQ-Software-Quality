"""Watchdog delivery, debounce, periodic reconciliation and cooperative shutdown."""

from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, time_ns
from uuid import uuid4

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver

from extract_git_features import git
from twin_state import SyncError, Synchronizer, database, log, refresh_pending, repo_state

LOGGER = logging.getLogger("activemq-twin")


def lock_path(database_path):
    return database_path.with_suffix(database_path.suffix + ".lock")


def stop_path(database_path, token):
    return database_path.with_suffix(database_path.suffix + f".stop-{token}")


@contextmanager
def writer_lock(database_path, mode):
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path(database_path).open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Twin writer is already active for this database") from exc
        token = uuid4().hex
        marker = stop_path(database_path, token)
        try:
            lock.seek(0)
            lock.truncate()
            json.dump({"pid": os.getpid(), "mode": mode, "token": token}, lock)
            lock.flush()
            yield marker
        finally:
            marker.unlink(missing_ok=True)
            lock.seek(0)
            lock.truncate()
            lock.flush()


def request_stop(database_path):
    path = lock_path(database_path)
    if not path.exists():
        return False
    with path.open("r") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            owner = json.loads(lock.read() or "{}")
            token = owner.get("token", "")
            if owner.get("mode") != "watch" or len(token) != 32 or not all(c in "0123456789abcdef" for c in token):
                return False
            stop_path(database_path, token).touch()
            return True
    return False


class DebouncedEvents(FileSystemEventHandler):
    def __init__(self, settings, git_paths, work_signal, commit_signal):
        self.settings = settings
        self.git_paths = git_paths
        self.work_signal = work_signal
        self.commit_signal = commit_signal
        self.lock = Lock()
        self.events = {}
        self.dropped = 0
        self.last_event = 0.0

    def on_any_event(self, event):
        if event.event_type not in {"created", "modified", "deleted", "moved"}:
            return
        source = Path(os.fsdecode(event.src_path))
        destination = Path(os.fsdecode(event.dest_path)) if event.dest_path else None
        paths = [source] + ([destination] if destination is not None else [])
        if any(path in self.git_paths for path in paths):
            self.work_signal.set()
            self.commit_signal.set()
        relative = []
        for path in paths:
            relative.append(path.relative_to(self.settings.repository).as_posix()
                            if path.is_relative_to(self.settings.repository) else None)
        if event.is_directory:
            if event.event_type != "modified" and any(path and path != "." and not self.settings.ignored(path)
                                                       for path in relative):
                self.work_signal.set()
            return
        accepted = [path if path and self.settings.java(path) else None for path in relative]
        if not any(accepted):
            return
        first, second = accepted[0], accepted[1] if len(accepted) > 1 else None
        kind = event.event_type
        if kind == "moved" and not (first and second):
            kind = "deleted" if first else "created"
        key = (kind, first or second, second if first and second else None)
        with self.lock:
            if key in self.events or len(self.events) < 2048:
                timestamp, count = self.events.get(key, (time_ns(), 0))
                self.events[key] = timestamp, count + 1
            else:
                self.dropped += 1
            self.last_event = monotonic()
        self.work_signal.set()

    def drain(self, deadline_reached=False):
        with self.lock:
            if not deadline_reached and monotonic() - self.last_event < self.settings.debounce_seconds:
                return None
            events = list(self.events.items())
            dropped = self.dropped
            self.events.clear()
            self.dropped = 0
            return events, dropped


def git_paths(settings):
    watched = {}
    for spec in ("HEAD", "index", "packed-refs", settings.ref):
        raw = git(settings.repository, "rev-parse", "--git-path", spec).decode().rstrip("\n")
        path = (settings.repository / raw).resolve()
        watched[path] = spec
        watched[path.with_name(path.name + ".lock")] = spec
    # A new loose ref may arrive via a directory FSEvent; polling independently covers that case.
    return watched


def commit_worker(settings, wake, stop):
    with database(settings.database) as db:
        engine = Synchronizer(db, settings)
        recovery = True
        while not stop.is_set():
            signaled = wake.wait(settings.poll_seconds)
            wake.clear()
            if stop.is_set():
                break
            # Keep the reconciliation interval independent of Watchdog delivery.
            try:
                engine.sync(mode="recovery" if recovery else "live", stop=stop,
                            trigger="startup" if recovery else ("watchdog" if signaled else "periodic"))
                recovery = False
            except Exception as exc:
                LOGGER.warning("Commit synchronization paused or failed: %s", exc)


def monitor(settings, stop, *, stop_marker=None, observer_factory=None, ready=None):
    work_signal, commit_signal = Event(), Event()
    paths = git_paths(settings)
    handler = DebouncedEvents(settings, paths, work_signal, commit_signal)
    def start_observer(factory):
        instance = factory()
        instance.schedule(handler, str(settings.repository), recursive=True)
        for path in {
            path.parent for path in paths
            if not path.is_relative_to(settings.repository) and path.parent.is_dir()
        }:
            instance.schedule(handler, str(path), recursive=False)
        try:
            instance.start()
        except Exception:
            instance.stop()
            if instance.ident is not None:
                instance.join()
            raise
        return instance

    def polling():
        return PollingObserver(timeout=settings.watchdog_poll_seconds)

    observer = None
    worker = Thread(target=commit_worker, args=(settings, commit_signal, stop), name="twin-git-sync")
    fallback = observer_factory is None and settings.watchdog_backend == "auto"
    try:
        try:
            observer = start_observer(observer_factory or (Observer if fallback else polling))
        except Exception as exc:
            if not fallback:
                raise
            with database(settings.database) as db, db:
                log(db, "warning", "watchdog_polling_fallback", reason=str(exc))
            observer = start_observer(polling)
            fallback = False
        with database(settings.database) as db, db:
            log(db, "info", "watchdog_started", backend=type(observer).__name__)
        worker.start()
        work_signal.set()
        commit_signal.set()
        if ready is not None:
            ready.set()
        with database(settings.database) as db:
            repo_state(db, settings)
            next_poll = monotonic()
            last_error = None
            while not stop.is_set():
                if fallback and any(not emitter.is_alive() for emitter in observer.emitters):
                    observer.stop()
                    observer.join()
                    observer = start_observer(polling)
                    fallback = False
                    with db:
                        log(db, "warning", "watchdog_polling_fallback",
                            reason="Native Watchdog emitter stopped", backend=type(observer).__name__)
                    LOGGER.warning("Native Watchdog unavailable; using Watchdog polling")
                if stop_marker is not None and stop_marker.exists():
                    break
                now = monotonic()
                poll = now >= next_poll
                if poll or work_signal.is_set():
                    work_signal.clear()
                    batch = handler.drain(deadline_reached=poll)
                    if batch is None:
                        work_signal.set()
                        stop.wait(min(settings.debounce_seconds, .1))
                        continue
                    events, dropped = batch
                    if poll:
                        next_poll = now + settings.poll_seconds
                    if dropped:
                        with db:
                            log(db, "warning", "watchdog_queue_overflow", dropped=dropped)
                    try:
                        refresh_pending(db, settings, events)
                        last_error = None
                    except Exception as exc:
                        if isinstance(exc, SyncError) and exc.code == "pending_head_moved":
                            with db:
                                log(db, "info", "pending_scan_retry", message=str(exc))
                            work_signal.set()
                            continue
                        signature = (type(exc).__name__, str(exc))
                        if signature != last_error:
                            with db:
                                log(db, "error", "pending_scan_failed", message=str(exc),
                                    reason=exc.code if isinstance(exc, SyncError) else signature[0])
                        last_error = signature
                # A cooperative CLI stop request is noticed even without filesystem traffic.
                work_signal.wait(min(.1, max(0, next_poll - monotonic())))
    finally:
        stop.set()
        commit_signal.set()
        if observer is not None:
            observer.stop()
        if worker.ident is not None:
            worker.join()
        if observer is not None:
            observer.join()
