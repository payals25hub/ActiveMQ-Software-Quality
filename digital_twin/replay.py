"""Historically replay a bounded, contiguous first-parent ActiveMQ window."""
import argparse
import json
from pathlib import Path
from time import perf_counter

from analyzer.git_analyzer import DEFAULT_REPO
from digital_twin.state_manager import DEFAULT_DB, StateManager, SyncError
from digital_twin.twin_engine import TwinEngine


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--end", help="Inclusive revision on the selected first-parent branch.")
    parser.add_argument("--count", type=int, default=40)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    started = perf_counter()
    state = StateManager(args.db)
    engine = TwinEngine(args.repo, args.branch, state, "replay")
    tip = engine.branch_tip()
    end = engine.analyzer.resolve(args.end or tip).hexsha
    if end not in engine.git.rev_list("--first-parent", tip).splitlines():
        raise SyncError("Replay end is not on the selected branch's first-parent chain.")
    window = engine.git.rev_list("--first-parent", f"--max-count={args.count}", end).splitlines()
    start = engine.analyzer.resolve(window[-1])
    baseline = start.parents[0].hexsha if start.parents else None
    identity = state.identity()
    if identity and identity["baseline_commit"] != baseline:
        raise SyncError("Replay window has a different baseline. Use the original window or a separate database.")
    engine.initialize(start.hexsha)
    processed = engine.synchronize(end)
    print(json.dumps({"mode": "historical replay", "start": start.hexsha, "end": end,
                      "new_commits": processed, "seconds": perf_counter() - started, **state.counts()}, indent=2))


if __name__ == "__main__":
    main()

