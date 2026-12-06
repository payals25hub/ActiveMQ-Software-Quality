"""Exercise persistent synchronization against temporary real Git repositories."""
from pathlib import Path
import sqlite3
import tempfile
from time import sleep
import unittest

from git import Repo

from digital_twin.state_manager import FileChange, StateManager, SyncError
from digital_twin.twin_engine import TwinEngine
from watcher.repo_watcher import RepoWatcher


class ControlledPredictor:
    metadata = {"model_sha256": "fixture-only"}
    threshold = 0.75

    def __init__(self):
        self.fail = False

    def predict(self, features):
        if self.fail:
            raise RuntimeError("injected prediction failure")
        score = min(0.95, 0.3 + 0.2 * features["la"])
        return {"raw_uncalibrated_score": score, "risk_flag": score >= self.threshold}


class DigitalTwinTest(unittest.TestCase):
    def setUp(self):
        parent = Path(".venv/tmp")
        temporary = tempfile.TemporaryDirectory(dir=parent if parent.is_dir() else None)
        self.addCleanup(self.clean_fixture, temporary)
        self.root = Path(temporary.name).resolve()
        self.repo = Repo.init(self.root, initial_branch="main")
        self.addCleanup(self.repo.close)
        with self.repo.config_writer() as config:
            config.set_value("user", "name", "Twin test")
            config.set_value("user", "email", "twin-test@example.invalid")
            config.set_value("commit", "gpgsign", "false")
        self.predictor = ControlledPredictor()
        self.state = StateManager(self.root / "state.db")
        self.first = self.commit("initial", {"A.java": "first\n"})
        self.watcher = self.open_watcher()

    @staticmethod
    def clean_fixture(temporary):
        for attempt in range(8):
            try:
                temporary.cleanup()
                return
            except PermissionError:
                if attempt == 7:
                    raise
                sleep(0.25)

    def open_watcher(self, branch="main"):
        engine = TwinEngine(self.root, branch, StateManager(self.root / "state.db"),
                            "live", self.predictor)
        self.addCleanup(engine.analyzer.repository.close)
        return RepoWatcher(engine)

    def commit(self, message, changes):
        for name, content in changes.items():
            path = self.root / name
            if content is None:
                path.unlink()
            elif isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
            self.repo.git.add("-A", "--", name)
        return self.repo.index.commit(message).hexsha

    def rows(self, sql):
        with self.state.connection() as db:
            return [dict(row) for row in db.execute(sql)]

    def test_persistence_and_duplicate_prevention(self):
        self.assertEqual(self.watcher.poll_once(), 1)
        self.assertEqual(self.open_watcher().poll_once(), 0)
        self.assertEqual(self.state.identity()["checkpoint"], self.first)
        self.assertEqual(self.state.counts()["predictions"], 1)

    def test_history_and_alerts_for_multiple_incoming_commits(self):
        self.watcher.poll_once()
        second = self.commit("more lines", {"A.java": "first\na\nb\nc\n"})
        third = self.commit("another file", {"B.java": "one\n"})
        self.assertEqual(self.watcher.poll_once(), 2)
        self.assertEqual(self.state.identity()["checkpoint"], third)
        history = self.rows("SELECT revision, raw_score FROM risk_history WHERE path='A.java' ORDER BY committed_at, raw_score")
        self.assertEqual({row["revision"] for row in history}, {self.first, second})
        self.assertGreater(history[1]["raw_score"], history[0]["raw_score"])
        self.assertEqual(self.rows("SELECT revision,path FROM alerts"), [{"revision": second, "path": "A.java"}])

    def test_failed_commit_preserves_checkpoint_and_retries(self):
        self.watcher.poll_once()
        second = self.commit("break predictor", {"A.java": "second\n"})
        third = self.commit("pending", {"B.java": "third\n"})
        self.predictor.fail = True
        with self.assertRaisesRegex(RuntimeError, "injected"):
            self.watcher.poll_once()
        self.assertEqual(self.state.identity()["checkpoint"], self.first)
        self.assertEqual(self.state.counts()["processed_commits"], 1)
        event = self.rows("SELECT target,resolved_at FROM sync_events")[0]
        self.assertEqual(event, {"target": second, "resolved_at": None})
        self.predictor.fail = False
        self.assertEqual(self.open_watcher().poll_once(), 2)
        self.assertEqual(self.state.identity()["checkpoint"], third)
        self.assertEqual(self.state.counts()["unresolved_sync_events"], 0)

    def test_sqlite_write_failure_rolls_back_the_whole_commit(self):
        self.watcher.poll_once()
        change = FileChange("A.java", "MODIFY")
        with self.assertRaises(sqlite3.IntegrityError):
            self.state.apply("bad", self.first, "test fixture", [change, change])
        self.assertEqual(self.state.identity()["checkpoint"], self.first)
        self.assertEqual(self.state.counts()["processed_commits"], 1)
        self.assertEqual(self.state.counts()["file_changes"], 1)

    def test_rename_and_delete_preserve_history(self):
        self.watcher.poll_once()
        self.repo.git.mv("A.java", "Renamed.java")
        self.repo.index.commit("rename")
        self.assertEqual(self.watcher.poll_once(), 1)
        self.commit("delete", {"Renamed.java": None})
        self.assertEqual(self.watcher.poll_once(), 1)
        states = self.rows("SELECT path,status,raw_score,renamed_to FROM files ORDER BY path")
        self.assertEqual(states, [
            {"path": "A.java", "status": "renamed", "raw_score": None, "renamed_to": "Renamed.java"},
            {"path": "Renamed.java", "status": "deleted", "raw_score": None, "renamed_to": None}])
        self.assertEqual(self.state.counts()["predictions"], 3)

    def test_unsupported_files_have_no_invented_score(self):
        self.watcher.poll_once()
        self.commit("binary and README", {"A.java": b"\x00binary", "README.md": "notes\n"})
        self.watcher.poll_once()
        self.assertEqual({row["code"] for row in self.rows("SELECT code FROM unsupported")},
                         {"binary_patch", "outside_java_scope"})
        file = self.rows("SELECT raw_score FROM files WHERE path='A.java'")[0]
        self.assertIsNone(file["raw_score"])
        self.assertEqual(self.state.counts()["predictions"], 1)

    def test_merge_reconciles_files_and_records_unsupported_commit(self):
        self.watcher.poll_once()
        self.repo.git.checkout("-b", "side")
        self.commit("side work", {"Side.java": "side\n"})
        self.assertEqual(self.watcher.poll_once(), 0)
        self.repo.git.checkout("main")
        self.commit("main work", {"Main.java": "main\n"})
        self.repo.git.merge("--no-ff", "side", "-m", "merge")
        self.assertEqual(self.watcher.poll_once(), 2)
        states = self.rows("SELECT status,raw_score FROM files WHERE path='Side.java'")
        self.assertEqual(states, [{"status": "active", "raw_score": None}])
        self.assertEqual(self.state.counts()["unsupported_commits"], 1)

    def test_branch_identity_and_non_fast_forward(self):
        self.watcher.poll_once()
        second = self.commit("second", {"A.java": "second\n"})
        self.watcher.poll_once()
        with self.assertRaisesRegex(SyncError, "identity mismatch"):
            self.open_watcher("different")
        self.repo.git.update_ref("refs/heads/main", self.first, second)
        with self.assertRaisesRegex(SyncError, "does not extend"):
            self.watcher.poll_once()
        self.assertEqual(self.state.identity()["checkpoint"], second)
        self.assertEqual({row["code"] for row in self.rows("SELECT code FROM sync_events")},
                         {"identity_mismatch", "non_fast_forward"})

    def test_baseline_files_begin_unscored(self):
        self.commit("second", {"B.java": "second\n"})
        self.watcher.poll_once()
        self.assertEqual(self.state.identity()["baseline_commit"], self.first)
        self.assertEqual(self.rows("SELECT raw_score FROM files WHERE path='A.java'"), [{"raw_score": None}])


if __name__ == "__main__":
    unittest.main()

