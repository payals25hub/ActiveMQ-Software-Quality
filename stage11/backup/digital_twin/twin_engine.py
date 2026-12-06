"""Synchronize first-parent Git snapshots using the frozen feature/model contract."""
from datetime import timezone

from git.exc import GitCommandError

from analyzer.git_analyzer import ExtractionError, GitAnalyzer
from digital_twin.state_manager import FileChange, SyncError
from ml.predict import Predictor


class TwinEngine:
    def __init__(self, repository, ref, state, mode, predictor=None):
        self.analyzer = GitAnalyzer(repository)
        self.git = self.analyzer.repository.git
        self.state = state
        self.predictor = predictor if predictor is not None else Predictor()
        self.ref = ref if ref.startswith("refs/") else f"refs/heads/{ref}"
        if not self.ref.startswith(("refs/heads/", "refs/remotes/")):
            raise ValueError("Choose a local branch or a remote-tracking branch ref.")
        self.git.check_ref_format(self.ref)
        remotes = self.analyzer.repository.remotes
        self.identity = {
            "repository": self.analyzer.repository.git_dir,
            "origin": next((remote.url for remote in remotes if remote.name == "origin"), None),
            "ref": self.ref, "mode": mode,
            "model_sha256": self.predictor.metadata["model_sha256"],
            "threshold": self.predictor.threshold,
        }
        existing = state.identity()
        if existing and any(existing[key] != value for key, value in self.identity.items()):
            state.failure(existing["checkpoint"], self.ref, "identity_mismatch",
                          "Requested repository, branch, operating mode or frozen model differs from database.")
            raise SyncError("Database identity mismatch. Select the original branch and mode or a separate database.")

    def branch_tip(self):
        try:
            return self.git.show_ref("--verify", "--hash", self.ref)
        except GitCommandError as exc:
            identity = self.state.identity()
            self.state.failure(identity["checkpoint"] if identity else None, self.ref,
                               "missing_ref", f"Cannot resolve {self.ref}.")
            raise SyncError(f"Cannot resolve {self.ref}.") from exc

    def initialize(self, start):
        commit = self.analyzer.resolve(start)
        baseline = commit.parents[0].hexsha if commit.parents else None
        paths = self.git.ls_tree("-r", "-z", "--name-only", baseline).split("\0")[:-1] if baseline else []
        self.state.initialize(self.identity, baseline, paths)

    def synchronize(self, target, stop=None):
        target = self.analyzer.resolve(target).hexsha
        row = self.state.identity()
        if row is None:
            raise SyncError("Initialize the twin at the first commit to process.")
        checkpoint = row["checkpoint"]
        if checkpoint == target:
            self.state.resolve_ref_events()
            return 0
        chain = self.git.rev_list("--first-parent", target).splitlines()
        if checkpoint and checkpoint not in chain:
            message = f"{target} does not extend checkpoint {checkpoint} on the selected first-parent chain."
            self.state.failure(checkpoint, target, "non_fast_forward", message)
            raise SyncError(message)
        self.state.resolve_ref_events()
        pending = chain[:chain.index(checkpoint)] if checkpoint else chain
        processed = 0
        for revision in reversed(pending):
            if stop is not None and stop.is_set():
                break
            try:
                commit = self.analyzer.resolve(revision)
                changes, unsupported = self._prepare(commit)
                parent = commit.parents[0].hexsha if commit.parents else None
                date = commit.committed_datetime.astimezone(timezone.utc).isoformat()
                processed += self.state.apply(revision, parent, date, changes, unsupported)
            except Exception as exc:
                self.state.failure(self.state.identity()["checkpoint"], revision, "commit_failure",
                                   f"{type(exc).__name__}: {exc}")
                raise
        return processed

    def _path_changes(self, commit):
        # Use NUL framing so tabs, spaces and non-ASCII characters in paths survive.
        args = ("--root", "--no-commit-id", "-r", "-M", "--name-status", "-z")
        revisions = (commit.parents[0].hexsha, commit.hexsha) if commit.parents else (commit.hexsha,)
        tokens = iter(self.git.diff_tree(*args, *revisions).split("\0")[:-1])
        result = {}
        for status in tokens:
            first = next(tokens)
            if status.startswith("R"):
                path, old_path, kind = next(tokens), first, "RENAME"
            else:
                path, old_path = first, None
                kind = {"A": "ADD", "D": "DELETE", "M": "MODIFY"}.get(status, "CHANGE")
            if path in result:
                raise SyncError(f"Ambiguous tree diff path: {path!r}.")
            result[path] = (kind, old_path)
        return result

    def _prepare(self, commit):
        paths = self._path_changes(commit)
        if len(commit.parents) > 1:
            # The tree delta is reliable for structural synchronization. A merge cannot be scored.
            reason = ("merge_unsupported", "Merge reconciled against its first parent. Feature scores unavailable.")
            return [FileChange(path, kind, old, unsupported=reason)
                    for path, (kind, old) in paths.items()], reason

        extracted = self.analyzer.from_commit(commit)
        patch_paths = {item.path for item in extracted.modifications}
        if patch_paths != set(paths) or len(patch_paths) != len(extracted.modifications):
            raise SyncError("Structural diff and feature patch disagree on changed paths.")
        changes = []
        for path, (kind, old_path) in paths.items():
            if not path.endswith(".java"):
                changes.append(FileChange(path, kind, old_path, unsupported=(
                    "outside_java_scope", "Frozen model was trained on Java commit-file records.")))
                continue
            try:
                features = extracted.for_file(path)
            except ExtractionError as exc:
                if exc.code not in {"binary_patch", "gitlink"}:
                    raise
                changes.append(FileChange(path, kind, old_path, unsupported=(exc.code, str(exc))))
                continue
            result = self.predictor.predict(features)
            changes.append(FileChange(path, kind, old_path, features,
                                      result["raw_uncalibrated_score"], result["risk_flag"]))
        return changes, None

