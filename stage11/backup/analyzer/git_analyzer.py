"""Read-only Git extraction for the frozen ActiveMQ feature schema."""
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath

from git import NULL_TREE, Repo
from git.exc import BadName, BadObject


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = ROOT / "repositories" / "activemq"
FEATURE_ORDER = ("la", "ld", "kamei_nf", "kamei_nd", "kamei_ns")


class ExtractionError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Modification:
    path: str
    added: int | None
    removed: int | None
    kind: str
    unsupported: str | None = None


@dataclass(frozen=True)
class CommitFeatures:
    revision: str
    modifications: tuple[Modification, ...]
    root_commit: bool

    def for_file(self, path):
        matches = [entry for entry in self.modifications if entry.path == path]
        if not matches:
            raise ExtractionError("file_not_found", f"{path!r} is absent from the commit patch.")
        if len(matches) != 1:
            raise ExtractionError("ambiguous_file", f"Multiple patch entries for {path!r}.")
        entry = matches[0]
        if entry.unsupported:
            raise ExtractionError(entry.unsupported, f"No supported line counts for {path!r}: {entry.unsupported}.")
        folders = [PurePosixPath(change.path).parent for change in self.modifications]
        return {
            "la": entry.added, "ld": entry.removed,
            "kamei_nf": len(self.modifications),
            "kamei_nd": len({folder.name or "/" for folder in folders}),
            "kamei_ns": len(set(folders)),
        }


def patch_counts(patch):
    """Match PyDriller 1.15.4's prefix-counting convention."""
    lines = patch.decode("utf-8", errors="ignore").replace("\r", "").split("\n")
    return (sum(line.startswith("+") and not line.startswith("+++") for line in lines),
            sum(line.startswith("-") and not line.startswith("---") for line in lines))


def parse_modification(diff):
    # Gierlappen uses the old path for deletions and the new path otherwise.
    path = diff.a_path if diff.deleted_file else diff.b_path
    if path is None:
        raise ExtractionError("missing_patch_path", "Git produced a patch entry without its scoring path.")
    if diff.deleted_file:
        kind = "DELETE"
    elif diff.new_file:
        kind = "ADD"
    elif diff.renamed_file:
        kind = "RENAME"
    elif diff.a_blob and diff.b_blob and diff.a_blob != diff.b_blob:
        kind = "MODIFY"
    else:
        kind = "UNKNOWN"
    if diff.a_mode == 0o160000 or diff.b_mode == 0o160000:
        return Modification(path, None, None, kind, "gitlink")
    if not isinstance(diff.diff, bytes):
        return Modification(path, None, None, kind, "patch_unavailable")
    if any(line.startswith((b"Binary files ", b"GIT binary patch")) for line in diff.diff.splitlines()):
        return Modification(path, None, None, kind, "binary_patch")
    added, removed = patch_counts(diff.diff)
    return Modification(path, added, removed, kind)


class GitAnalyzer:
    def __init__(self, repository=DEFAULT_REPO):
        schema = json.loads((ROOT / "models" / "feature_schema.json").read_text(encoding="utf-8"))
        signature = tuple((item["name"], item["data_type"]) for item in schema["features"])
        if signature != tuple((name, "int64") for name in FEATURE_ORDER):
            raise ValueError("The feature schema does not match the Git extractor.")
        self.repository = Repo(Path(repository).resolve())
        if self.repository.git.rev_parse("--is-shallow-repository") != "false":
            raise ValueError("Historical extraction requires a non-shallow clone.")

    def resolve(self, revision):
        try:
            return self.repository.commit(revision)
        except (BadName, BadObject) as error:
            raise ExtractionError("commit_not_found", f"Cannot resolve commit {revision!r}.") from error

    def from_commit(self, commit):
        parents = commit.parents
        if len(parents) > 1:
            raise ExtractionError("merge_unsupported", "PyDriller 1.15.4 supplies no merge modification list. "
                                  "A first-parent diff would change feature semantics.")
        # Same GitPython patch calls used by PyDriller 1.15.4, with rename detection
        # enabled by GitPython. Commit scope includes paths outside Java sources.
        if parents:
            diff = parents[0].diff(commit, create_patch=True)
        else:
            diff = commit.diff(NULL_TREE, create_patch=True)
        return CommitFeatures(commit.hexsha, tuple(parse_modification(item) for item in diff), not parents)

    def extract(self, revision, path):
        return self.from_commit(self.resolve(revision)).for_file(path)

