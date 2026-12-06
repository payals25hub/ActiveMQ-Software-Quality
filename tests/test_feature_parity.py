"""Run a seeded parity audit using only the processed training split."""
import argparse
import csv
from collections import Counter
import json
from pathlib import Path
import sys
from time import perf_counter
import unittest

import pandas as pd

# Allow the documented direct script invocation from the workspace root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analyzer.git_analyzer import (
    DEFAULT_REPO, FEATURE_ORDER, ROOT, CommitFeatures, ExtractionError, GitAnalyzer,
    Modification, patch_counts,
)
from ml.predict import Predictor


UPSTREAM = "https://github.com/apache/activemq.git"
GIERLAPPEN = "https://github.com/atrautsch/Gierlappen/blob/e3fb6e0f6daa51c7f8899962409d19d5d3561887/util/tracking.py"
PYDRILLER = "https://github.com/ishepard/pydriller/blob/1.15.4/pydriller/domain/commit.py"
SEED = 42


class FeatureRulesTest(unittest.TestCase):
    def test_legacy_patch_prefixes(self):
        self.assertEqual(patch_counts(b"--- a\n+++ b\n+line\n-removed\n+++content\n---content\n"), (1, 1))

    def test_file_and_commit_scope(self):
        patch = CommitFeatures("example", (
            Modification("A/src/A.java", 4, 2, "MODIFY"),
            Modification("B/src/B.java", 8, 0, "ADD"),
            Modification("README.md", 0, 5, "DELETE"),
        ), False)
        self.assertEqual(list(patch.for_file("A/src/A.java").values()), [4, 2, 3, 2, 3])

    def test_unavailable_counts_raise(self):
        patch = CommitFeatures("example", (Modification("A.java", None, None, "MODIFY", "binary_patch"),), False)
        for file, code in (("A.java", "binary_patch"), ("B.java", "file_not_found")):
            with self.assertRaises(ExtractionError) as context:
                patch.for_file(file)
            self.assertEqual(context.exception.code, code)


def sample_training(train):
    train = train.assign(year=pd.to_datetime(train["committer_date"], utc=True).dt.year)
    groups = train.groupby(["year", "change_type"], sort=True)
    # Include rare types and every represented year. Add seeded breadth if needed.
    strata = [group.sample(n=min(8, len(group)), random_state=SEED) for _, group in groups]
    sample = pd.concat(strata)
    if len(sample) < 100:
        remaining = train.drop(index=sample.index)
        sample = pd.concat([sample, remaining.sample(n=100 - len(sample), random_state=SEED)])
    return sample.sort_index()


def inspect_record(analyzer, record, cache):
    expected = {name: int(getattr(record, name)) for name in FEATURE_ORDER}
    row = {"commit": record.commit, "file": record.file, "committer_date": record.committer_date,
           "dataset_change_type": record.change_type, "commit_found": False, "file_found": False,
           "git_change_type": "", "root_commit": False, "status": "", "detail": "",
           "exact_vector": False}
    row.update({f"expected_{key}": value for key, value in expected.items()})
    row.update({f"actual_{key}": "" for key in FEATURE_ORDER})
    row.update({f"match_{key}": "" for key in FEATURE_ORDER})
    try:
        commit = analyzer.resolve(record.commit)
        row["commit_found"] = True
        if record.commit not in cache:
            cache[record.commit] = analyzer.from_commit(commit)
        commit_features = cache[record.commit]
        row["root_commit"] = commit_features.root_commit
        entries = [item for item in commit_features.modifications if item.path == record.file]
        row["file_found"] = bool(entries)
        if len(entries) == 1:
            row["git_change_type"] = entries[0].kind
        features = commit_features.for_file(record.file)
    except ExtractionError as error:
        row.update(status=error.code, detail=str(error))
        return row
    row.update({f"actual_{key}": value for key, value in features.items()})
    row.update({f"match_{key}": features[key] == expected[key] for key in FEATURE_ORDER})
    row["exact_vector"] = features == expected
    row["status"] = "match" if row["exact_vector"] else "mismatch"
    if not row["exact_vector"]:
        differences = [key for key in FEATURE_ORDER if not row[f"match_{key}"]]
        families = []
        if set(differences) & {"la", "ld"}:
            families.append("file patch churn differs")
        if any(key.startswith("kamei_") for key in differences):
            families.append("commit modification/path scope differs")
        if row["git_change_type"] != record.change_type.rsplit(".", 1)[-1]:
            families.append("Git and dataset change classifications differ")
        row["detail"] = "; ".join(families)
    return row


def ratio(number, total):
    return f"{number}/{total} ({100 * number / total:.2f}%)" if total else "0/0 (unavailable)"


def make_report(analyzer, analyzer_cache, training_coverage, rows, prediction, started):
    git = analyzer.repository.git
    comparable = [row for row in rows if row["status"] in {"match", "mismatch"}]
    status = Counter(row["status"] for row in rows)
    types = Counter(row["dataset_change_type"].rsplit(".", 1)[-1] for row in rows)
    files = sum(row["file_found"] for row in rows)
    commits = sum(row["commit_found"] for row in rows)
    lines = [
        "# ActiveMQ Git integration and feature parity", "",
        f"Origin is `{git.remote('get-url', 'origin')}`. HEAD is `{git.rev_parse('HEAD')}`. "
        f"Shallow clone status is `{git.rev_parse('--is-shallow-repository')}`. "
        f"Reachable commit count across all refs is {git.rev_list('--all', '--count')}. "
        f"Training commit hashes reachable from cloned refs: {training_coverage}. [Apache ActiveMQ]({UPSTREAM[:-4]})",
        "", "The clone uses no working-tree checkout. Git feature extraction reads commit objects and patches.",
        "", "## Extraction contract", "",
        "The five model inputs are checked against the frozen feature schema. File-level la and ld count "
        "patch lines with the original PyDriller prefix rules. Commit-level nf counts all modification "
        "entries; nd counts distinct immediate directory names; ns counts distinct full parent paths. "
        "Commit scope includes non-Java paths. Additions and renames use the new path, deletions use the "
        "old path, and root commits use the empty-tree patch. A rename selected through the old path "
        "is not treated as an addition or an alias. [Gierlappen](" + GIERLAPPEN + ") · [PyDriller 1.15.4](" + PYDRILLER + ")",
        "",
        "A requested binary patch or gitlink has no supported file churn. Those entries still count "
        "toward commit scope for other files. Merges are rejected because the upstream PyDriller version "
        "returns an empty modification list for merges. Invalid or missing paths are explicit failures.",
        "",
        "## Training-only parity", "",
        f"Seed {SEED}, up to eight records per UTC year and dataset change type, with a seeded fill if needed. "
        f"Sample covers {len({row['commit'] for row in rows})} commits and change types {dict(types)}. "
        f"Root records in sample: {sum(row['root_commit'] for row in rows)}.",
        "",
        f"- Commit lookup: {ratio(commits, len(rows))}.",
        f"- File lookup: {ratio(files, len(rows))} of all sampled records; {ratio(files, commits)} among resolved commits.",
        f"- Extractable vectors: {ratio(len(comparable), len(rows))}.",
        f"- Exact vectors: {ratio(status['match'], len(rows))} of all records; {ratio(status['match'], len(comparable))} among extractable records.",
        f"- Outcome counts: {dict(status)}.", "",
        "| Feature | Exact matches / sample | Exact matches / extractable |", "|---|---:|---:|",
    ]
    for name in FEATURE_ORDER:
        hits = sum(bool(row[f"match_{name}"]) for row in comparable)
        lines.append(f"| {name} | {ratio(hits, len(rows))} | {ratio(hits, len(comparable))} |")
    lines += ["", "## Representative discrepancies", ""]
    discrepancies = [row for row in rows if row["status"] != "match"]
    examples = ([row for row in discrepancies if row['status'] == 'file_not_found'][:3]
                + [row for row in discrepancies if row['status'] != 'file_not_found'][:7])
    for row in examples:
        delta = ", ".join(f"{name} {row[f'expected_{name}']} vs {row[f'actual_{name}']}"
                          for name in FEATURE_ORDER if row[f"match_{name}"] is False)
        lines.append(f"- `{row['commit'][:12]}` `{row['file']}`. {row['detail']} {delta}".rstrip())
    if not discrepancies:
        lines.append("Every sampled vector matched. This provides sample evidence and leaves unsampled commits and unsupported cases unverified.")
    else:
        lines.append("The detail identifies the observed discrepancy. Exact historical Git settings "
                     "and miner revisions remain unverified.")
        for revision in dict.fromkeys(row['commit'] for row in discrepancies):
            if revision not in analyzer_cache:
                continue
            observed = analyzer_cache[revision]
            split_entries = git.diff_tree('--no-commit-id', '-r', '--no-renames', '--name-status', revision).splitlines()
            renames = git.diff_tree('--no-commit-id', '-r', '-M', '--diff-filter=R', '--name-status', revision).splitlines()
            old_paths = {line.split('\t')[1] for line in renames if len(line.split('\t')) == 3}
            affected = [row for row in discrepancies if row['commit'] == revision]
            old_paths_found = sum(row['file'] in old_paths for row in affected if not row['file_found'])
            lines.append(f"- `{revision[:12]}` has {len(observed.modifications)} patch entries with normal rename "
                         f"detection and {len(split_entries)} with detection disabled. The sampled export expects "
                         f"{affected[0]['expected_kamei_nf']}. {old_paths_found} missing paths are old sides "
                         "of Git-detected renames. This supports rename handling as a cause without establishing "
                         "the original miner settings.")
    lines += ["", "## Frozen-model smoke test", ""]
    if prediction:
        lines += ["An exact-match training record was scored with the saved threshold.", "", "```json",
                  json.dumps(prediction, indent=2), "```", ""]
    else:
        lines += ["Blocked because the sample contained no exact matched vector.", ""]
    lines += ["The score is raw and uncalibrated. Feature parity evidence does not establish complete "
              "defect-label coverage. The observation bound remains provisional.",
              "", f"Audit and smoke-test runtime: {perf_counter() - started:.2f} seconds.", "",
              "Run `.\\.venv\\Scripts\\python.exe -B tests/test_feature_parity.py`.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO)
    args = parser.parse_args()
    started = perf_counter()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(FeatureRulesTest))
    if not result.wasSuccessful():
        raise SystemExit(1)
    source = ROOT / "data" / "processed" / "train.csv"
    train = pd.read_csv(source, usecols=["commit", "file", "committer_date", "change_type", *FEATURE_ORDER])
    selected = sample_training(train)
    analyzer = GitAnalyzer(args.repo)
    git = analyzer.repository.git
    if git.remote("get-url", "origin") != UPSTREAM:
        raise ValueError("Parity audit expects the official Apache ActiveMQ clone.")
    reachable = set(git.rev_list("--all").splitlines())
    coverage = ratio(len(reachable.intersection(train["commit"])), train["commit"].nunique())
    cache = {}
    rows = [inspect_record(analyzer, row, cache) for row in selected.itertuples(index=False)]
    matched = next((row for row in rows if row["exact_vector"]), None)
    prediction = None
    if matched:
        features = {key: matched[f"actual_{key}"] for key in FEATURE_ORDER}
        prediction = {"commit": matched["commit"], "file": matched["file"],
                      "features": features, **Predictor().predict(features)}
    reports = ROOT / "reports"
    with (reports / "feature_parity.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report = make_report(analyzer, cache, coverage, rows, prediction, started)
    (reports / "repository_integration.md").write_text(report, encoding="utf-8")
    print(f"Audited {len(rows)} records. Wrote feature_parity.csv and repository_integration.md.")
    if prediction:
        print(json.dumps(prediction, ensure_ascii=True))
    if not prediction:
        raise SystemExit("No exact match available for the prediction smoke test.")


if __name__ == "__main__":
    main()

