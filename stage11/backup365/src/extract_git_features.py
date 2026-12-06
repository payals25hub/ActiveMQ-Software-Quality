"""First-parent Git and Java features used by both batch and live extraction."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess

from tree_sitter import Language, Parser
import tree_sitter_java

DAY = 86_400
FEATURES = (
    "file_additions", "file_deletions", "file_churn", "current_loc", "previous_loc",
    "current_method_count", "current_class_count", "current_cyclomatic_complexity",
    "prior_file_changes", "file_age_days", "days_since_previous_change",
    "prior_file_developers", "developer_prior_commits",
    "prior_file_changes_30d", "prior_file_changes_90d", "prior_average_file_churn",
    "commit_additions", "commit_deletions", "commit_changed_files",
    "commit_changed_directories", "commit_changed_subsystems", "commit_churn_entropy",
    "churn_to_previous_loc", "complexity_per_method",
)
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DECISIONS = {"if_statement", "for_statement", "enhanced_for_statement", "while_statement",
             "do_statement", "catch_clause", "ternary_expression"}
CALLABLES = {"method_declaration", "constructor_declaration", "compact_constructor_declaration"}
TYPES = {"class_declaration", "interface_declaration", "enum_declaration",
         "record_declaration", "annotation_type_declaration"}


def git_args(repo, *args):
    return ["git", "--no-replace-objects", "-C", str(repo), "-c", "core.attributesFile=/dev/null", *args]


def git_env():
    return {**os.environ, "GIT_ATTR_SOURCE": EMPTY_TREE, "GIT_ATTR_NOSYSTEM": "1"}


def git(repo, *args, data=None):
    return subprocess.run(git_args(repo, *args), input=data, stdout=subprocess.PIPE,
                          check=True, env=git_env()).stdout


@dataclass
class Change:
    old: str
    new: str
    before: str
    after: str
    status: str
    old_mode: str
    new_mode: str
    additions: int | None = None
    deletions: int | None = None

    @property
    def path(self):
        return self.old if self.status == "D" else self.new

    @property
    def content_changed(self):
        return self.before != self.after

    @property
    def churn(self):
        return None if self.additions is None else self.additions + self.deletions


@dataclass
class Commit:
    parents: list
    stamp: int
    developer: str
    changes: dict


def parse_log(data):
    """Parse Git's NUL-separated raw paths and separate numstat records."""
    fields = iter(data.split(b"\0"))
    commits = {}
    commit = None
    for field in fields:
        if not field:
            continue
        if field == b"STAGE4":
            oid, parents, stamp, author = (next(fields).decode("utf-8", "surrogateescape") for _ in range(4))
            commit = Commit(parents.split(), int(stamp), author.strip().lower(), {})
            commits[oid] = commit
        elif field.lstrip(b"\n").startswith(b":"):
            old_mode, new_mode, before, after, status = field.lstrip(b"\n:").decode().split()
            old = next(fields).decode("utf-8", "surrogateescape")
            new = next(fields).decode("utf-8", "surrogateescape") if status[0] in "RC" else old
            change = Change(old, new, before, after, status[0], old_mode, new_mode)
            commit.changes[change.path] = change
        else:
            added, deleted, path = field.split(b"\t", 2)
            if not path:
                next(fields)
                path = next(fields)
            change = commit.changes[path.decode("utf-8", "surrogateescape")]
            if added != b"-" and deleted != b"-":
                change.additions, change.deletions = int(added), int(deleted)
    return commits


def java_metrics(source, parser):
    if b"\0" in source:
        return (None, None, None, None), "binary_java_blob"
    try:
        source.decode("utf-8")
    except UnicodeDecodeError:
        try:
            source = source.decode("cp1252").encode("utf-8")
        except UnicodeDecodeError:
            return (None, None, None, None), "unsupported_java_encoding"
    source = source.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    loc = source.count(b"\n") + int(bool(source) and not source.endswith(b"\n"))
    root = parser.parse(source).root_node
    if root.has_error:
        return (loc, None, None, None), "java_parse_error"
    methods = classes = complexity = 0
    stack = [(root, False)]
    while stack:
        node, inside_callable = stack.pop()
        kind = node.type
        if kind in TYPES:
            classes += 1
            inside_callable = False
        if kind in CALLABLES:
            methods += 1
            inside_callable = node.child_by_field_name("body") is not None
            complexity += inside_callable
        if inside_callable:
            if kind in DECISIONS or (kind == "switch_label" and not node.text.lstrip().startswith(b"default")):
                complexity += 1
            elif kind == "binary_expression":
                operator = node.child_by_field_name("operator")
                complexity += bool(operator and operator.type in {"&&", "||"})
        stack.extend((child, inside_callable) for child in node.named_children)
    return (loc, methods, classes, complexity), None


@contextmanager
def blob_reader(repo):
    with subprocess.Popen(git_args(repo, "cat-file", "--batch"), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env=git_env()) as process:
        def read(oid):
            process.stdin.write(oid.encode() + b"\n")
            process.stdin.flush()
            header = process.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise ValueError(f"Invalid Git blob response for {oid}: {header}")
            data = process.stdout.read(int(header[2]))
            if process.stdout.read(1) != b"\n":
                raise ValueError(f"Incomplete Git blob response for {oid}")
            return data
        yield read
        process.stdin.close()


def available_commits(repo, hashes):
    query = "".join(f"{oid}\n" for oid in sorted(hashes)).encode()
    response = git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)", data=query)
    return {line.split()[0].decode() for line in response.splitlines() if line.endswith(b" commit")}


def load_graph(repo, hashes, *, no_walk=False):
    if not hashes:
        return {}
    query = "".join(f"{oid}\n" for oid in sorted(hashes)).encode()
    return parse_log(git(
        repo, "log", "--stdin", *(("--no-walk=unsorted",) if no_walk else ()),
        "--first-parent", "--diff-merges=first-parent", "--root",
        "--raw", "--numstat", "-z", "--abbrev=40", "--diff-algorithm=myers",
        "--no-ext-diff", "--no-textconv", "--no-color", "--indent-heuristic", "-M50%", "-l1000",
        "--format=%x00STAGE4%x00%H%x00%P%x00%ct%x00%ae", data=query))


def commit_metrics(commit):
    changes = list(commit.changes.values())
    known = [change for change in changes if change.churn is not None]
    churn = sum(change.churn for change in known)
    return {
        "commit_additions": sum(change.additions for change in known),
        "commit_deletions": sum(change.deletions for change in known),
        "commit_changed_files": len(changes),
        "commit_changed_directories": len({change.path.rpartition("/")[0] for change in changes}),
        "commit_changed_subsystems": len({change.path.partition("/")[0] if "/" in change.path else ""
                                          for change in changes}),
        "commit_churn_entropy": -sum((change.churn / churn) * math.log2(change.churn / churn)
                                     for change in known if change.churn) if churn else 0.0,
    }


def history_metrics(events, developer_events, stamp):
    prior = [event for event in events if event[0] <= stamp]
    ages = [(stamp - event[0]) / DAY for event in prior]
    churn = [event[2] for event in prior if event[2] is not None]
    return {
        "prior_file_changes": len(prior),
        "file_age_days": max(ages, default=0),
        "days_since_previous_change": min(ages, default=0),
        "prior_file_developers": len({event[1] for event in prior if event[1]}),
        "developer_prior_commits": sum(date <= stamp for date in developer_events),
        "prior_file_changes_30d": sum(age <= 30 for age in ages),
        "prior_file_changes_90d": sum(age <= 90 for age in ages),
        "prior_average_file_churn": sum(churn) / len(churn) if churn else 0,
    }


class GitFeatureExtractor:
    """Use the same batch engine for individual commit/file and historical runs."""

    def __init__(self, repo):
        self.repo = Path(repo)
        if git(self.repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError("Feature extraction requires full Git history")
        self.parser = Parser(Language(tree_sitter_java.language()))
        self.blob_cache = {}
        self.metrics = {}
        self.commit_metadata = {}
        self.requested_changes = {}

    def extract(self, commit, path):
        oid = git(self.repo, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}").decode().strip()
        return self.extract_many({oid: {path}})[oid, path]

    def snapshot(self, reader, oid, path, mode):
        if mode == "000000" or not path.endswith(".java"):
            return (0, 0, 0, 0), None
        if mode not in {"100644", "100755"}:
            return (None, None, None, None), "unsupported_blob_mode"
        if oid not in self.blob_cache:
            self.blob_cache[oid] = java_metrics(reader(oid), self.parser)
        return self.blob_cache[oid]

    def row(self, commit, change, path, histories, developer_events, context, reader, rename_source=False):
        if not path.endswith(".java"):
            return None, "unsupported_non_java", ""
        if change is None:
            return None, "path_not_in_first_parent_diff", ""
        if change.status not in "AMDR" or not change.content_changed and change.status != "R":
            return None, "unsupported_or_mode_only_change", change.status
        parent, parent_issue = self.snapshot(reader, change.before, change.old, change.old_mode)
        current, current_issue = ((0, 0, 0, 0), None) if rename_source else self.snapshot(
            reader, change.after, change.new, change.new_mode)
        if rename_source:
            # Expose the old-path removal; the canonical Git rename remains one
            # commit change and only its destination advances file state.
            delete_lines = parent[0]
            change = Change(change.old, change.old, change.before, "0" * 40, "D",
                            change.old_mode, "000000", 0 if delete_lines is not None else None,
                            delete_lines)
        loc, methods, classes, complexity = current
        prior = [] if change.status == "A" else histories.get(change.old, [])
        history = history_metrics(prior, developer_events, commit.stamp)
        previous_loc = parent[0]
        values = {
            "file_additions": change.additions, "file_deletions": change.deletions, "file_churn": change.churn,
            "current_loc": loc, "previous_loc": previous_loc, "current_method_count": methods,
            "current_class_count": classes, "current_cyclomatic_complexity": complexity,
            **history, **context,
            "churn_to_previous_loc": None if change.churn is None or previous_loc is None
                                     else change.churn / max(previous_loc, 1),
            "complexity_per_method": None if methods is None else complexity / max(methods, 1),
        }
        issues = []
        if current_issue:
            issues.append(f"current_{current_issue}")
        if parent_issue and previous_loc is None:
            issues.append(f"previous_{parent_issue}")
        if change.churn is None:
            issues.append("binary_numstat")
        if rename_source:
            issues.insert(0, "rename_source_projection")
        return {feature: values[feature] for feature in FEATURES}, "|".join(issues) or "ok", change.status

    def extract_many(self, requests, *, graph=None):
        present = available_commits(self.repo, requests)
        if not present:
            return {(oid, path): (None, "missing_commit", "") for oid in requests for path in requests[oid]}
        if graph is None:
            graph = load_graph(self.repo, present)
        self.commit_metadata = {oid: (graph[oid].stamp, tuple(graph[oid].parents)) for oid in present}
        self.requested_changes = {(oid, path): graph[oid].changes.get(path)
                                  for oid in present for path in requests[oid]}
        children = defaultdict(list)
        for oid, commit in graph.items():
            parent = commit.parents[0] if commit.parents else None
            if parent is not None and parent not in graph:
                raise ValueError(f"Incomplete first-parent history at {oid}")
            children[parent].append(oid)
        self.metrics = {"git_commits_replayed": len(graph), "requested_merge_commits": sum(
            len(graph[oid].parents) > 1 for oid in present)}
        results = {(oid, path): (None, "missing_commit", "") for oid in requests.keys() - present
                   for path in requests[oid]}
        histories = {}
        authors = defaultdict(list)
        stack = [(oid, None) for oid in children[None]]
        skew_edges = 0
        with blob_reader(self.repo) as reader:
            while stack:
                oid, undo = stack.pop()
                commit = graph[oid]
                author_log = authors[commit.developer]
                if undo is not None:
                    author_log.pop()
                    for path, previous in reversed(undo):
                        if previous is None:
                            histories.pop(path, None)
                        else:
                            histories[path] = previous
                    continue
                if commit.parents and graph[commit.parents[0]].stamp > commit.stamp:
                    skew_edges += 1
                if oid in requests:
                    context = commit_metrics(commit)
                    rename_sources = {change.old: change for change in commit.changes.values()
                                      if change.status == "R"}
                    for path in requests[oid]:
                        change = commit.changes.get(path)
                        rename_source = change is None and path in rename_sources
                        results[oid, path] = self.row(
                            commit, rename_sources[path] if rename_source else change,
                            path, histories, author_log, context, reader, rename_source)
                undo = []
                for change in commit.changes.values():
                    if not (change.old.endswith(".java") or change.new.endswith(".java")):
                        continue
                    if not change.content_changed and change.status != "R":
                        continue
                    path = change.path
                    previous = histories.get(path)
                    undo.append((path, previous))
                    if change.status in "DR":
                        if change.old != path:
                            undo.append((change.old, histories.pop(change.old, None)))
                        elif change.status == "D":
                            histories.pop(path, None)
                            continue
                    baseline = previous if change.status == "M" and previous else []
                    histories[path] = [*baseline, (commit.stamp, commit.developer, change.churn)]
                author_log.append(commit.stamp)
                stack.append((oid, undo))
                stack.extend((child, None) for child in children[oid])
        self.metrics.update({"parsed_or_counted_unique_java_blobs": len(self.blob_cache),
                             "first_parent_clock_skew_edges": skew_edges})
        return results


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo")
    cli.add_argument("commit")
    cli.add_argument("path")
    args = cli.parse_args()
    extractor = GitFeatureExtractor(args.repo)
    values, status, change_type = extractor.extract(args.commit, args.path)
    print(json.dumps({"features": values, "status": status, "git_change_type": change_type}, indent=2))
