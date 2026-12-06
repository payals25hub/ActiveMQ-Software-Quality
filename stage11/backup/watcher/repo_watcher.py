"""Poll a fixed local or remote-tracking Git ref without changing the worktree."""
import argparse
from pathlib import Path
import signal
from threading import Event

from analyzer.git_analyzer import DEFAULT_REPO
from digital_twin.state_manager import DEFAULT_DB, StateManager, SyncError
from digital_twin.twin_engine import TwinEngine


class RepoWatcher:
    def __init__(self, engine, start=None):
        self.engine = engine
        self.start = start

    def poll_once(self, stop=None):
        tip = self.engine.branch_tip()
        if self.engine.state.identity() is None:
            start = self.engine.analyzer.resolve(self.start or tip).hexsha
            if start not in self.engine.git.rev_list("--first-parent", tip).splitlines():
                message = "Initial revision is not on the selected first-parent chain."
                self.engine.state.failure(None, start, "invalid_initial_revision", message)
                raise SyncError(message)
            self.engine.initialize(start)
        return self.engine.synchronize(tip, stop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--start", help="First revision to process on an empty database (default: current tip).")
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be positive")
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    watcher = RepoWatcher(TwinEngine(args.repo, args.branch, StateManager(args.db), "live"), args.start)
    while not stop.is_set():
        try:
            processed = watcher.poll_once(stop)
            if processed or args.once:
                print(f"Live ref {watcher.engine.ref}: synchronized {processed} commit(s).", flush=True)
        except Exception as exc:
            print(f"Synchronization blocked: {type(exc).__name__}: {exc}", flush=True)
            if args.once:
                raise SystemExit(1) from exc
        if args.once or stop.wait(args.interval):
            break


if __name__ == "__main__":
    main()

