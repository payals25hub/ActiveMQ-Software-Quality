"""Stream the SmartSHARK ActiveMQ CSV and write audit reports."""
import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

import numpy as np


DATASET = Path("data/raw/activemq.csv.gz")
REPORTS = Path("reports")
CHUNK_ROWS = 128
SOURCE = "https://github.com/smartshark/promise-challenge/blob/main/dataset.md"
RELEASE = "https://github.com/smartshark/promise-challenge/tree/main/data"
META = ("commit", "committer_date", "file", "oldest_name", "change_type")
SHA = re.compile(r"[0-9a-f]{40}")
MISSING = ("", "NA", "N/A", "NULL", "null", "None", "NaN", "nan", "NaT", "<NA>", "NAN", "Null", "n/a", "#N/A", "-NaN", "-nan")
INFINITE = tuple(sign + token for sign in ("", "+", "-")
                 for token in ("inf", "Inf", "INF", "infinity", "Infinity", "INFINITY"))
PROCESS = set("comm adev ddev add del own minor sctr nd entropy la ld cexp rexp sexp nuc age oexp exp nsctr ncomm nadev nddev lt".split())
CATEGORIES = (
    "Static source code metrics", "Process and historical change metrics",
    "Commit metadata", "Bug-inducing labels", "Potential data leakage features",
    "Other or unknown features",
)
CANDIDATES = {
    "la, ld, kamei_la, kamei_ld": "Use git diff --numstat against an explicit parent and handle root commits, renames, deletions, binary files and merge parent policy. Verify whether each field uses file or commit scope and raw or transformed churn.",
    "kamei_nf, kamei_nd, kamei_ns, kamei_entropy": "Use changed paths and patch line counts from the same parent diff. Verify file filters, directory and subsystem definitions and entropy normalization.",
    "age, nuc, adev, kamei_age, kamei_nuc, kamei_ndev": "Traverse history reachable from the chosen parent with rename and author identity rules. Verify time units, history windows, branch scope and whether the current change contributes.",
    "current_LOC_file, parent_LOC_file, delta_LOC_file and Java complexity metrics": "Check out both trees and match the OpenStaticAnalyzer version, Java parsing, file filters, LOC conventions and aggregation. Deleted and added files need the original sentinel rules.",
    "sm_current_WD, sm_parent_WD and current_PMD_*": "Run matching PMD rules and OpenStaticAnalyzer integration on both snapshots. Verify warning density denominator and scope. System warnings and clone metrics require project-wide context.",
}
RISKS = [
    "All induces__ columns are retrospective outcomes. Their names encode issue IDs, fix hashes and fix dates.",
    "fix_bug can depend on issue linking or classification after the commit. kamei_fix may be a commit-message heuristic available immediately, but its implementation and timing were not verified. Both are flagged pending provenance.",
    "oldest_name is usable only if rename history stops at prediction time. File paths and commit timestamps can encode project era or component identity. Commit SHA is an identifier.",
    "History metrics need ancestor-only extraction. Export-wide contributor denominators, identity resolution, branch selection and rename canonicalization can use future data.",
    "Current static and churn metrics assume prediction after the proposed diff is available. Parent selection and analyzer parity were not verified against a live ActiveMQ checkout.",
    "A fix timestamp is a proxy for earliest possible label availability. Jira classification and SZZ processing may occur later. A row with no observed link may be censored, especially near the export end. The last row or fix date does not establish complete observation coverage.",
    "The split is descriptive. A point-in-time evaluation needs an observation horizon and as-of label construction at each boundary. Late positives must not be recoded as known negatives.",
]


def classify(name):
    if name in META:
        return CATEGORIES[2], "Git metadata. Oldest-name lineage requires historical parity.", name == "oldest_name"
    if name.startswith("induces__"):
        return CATEGORIES[3], "Retrospective SZZ outcome. Unavailable as a predictor.", True
    if name in {"fix_bug", "kamei_fix"}:
        return CATEGORIES[4], "Exact derivation and point-in-time availability unverified.", True
    if name.startswith(("parent_", "current_", "delta_", "sm_")):
        return CATEGORIES[0], "Analyzer family identifiable. Exact configuration and live parity unverified.", False
    if name in PROCESS or name.startswith("kamei_"):
        return CATEGORIES[1], "Git-derived candidate family. Exact formula and as-of extraction unverified.", True
    return CATEGORIES[5], "Definition and live extraction unverified.", True


def read_chunks(reader, width):
    while rows := list(islice(reader, CHUNK_ROWS)):
        if any(len(row) != width for row in rows):
            raise ValueError(f"Unexpected record width near CSV line {reader.line_num}")
        yield np.array(rows, dtype=object)


def parse_label(name):
    prefix, issue, revision, timestamp = name.split("__")
    if prefix != "induces" or not issue or not SHA.fullmatch(revision):
        raise ValueError(f"Unrecognized label header: {name}")
    # The export's fix timestamps have no offset. Treat UTC as a working assumption.
    date = datetime.fromisoformat(timestamp).replace(tzinfo=timezone.utc)
    return issue, revision, date


def profile(reader, header, label_indexes):
    width = len(header)
    metadata_indexes = [header.index(name) for name in META]
    missing = np.zeros(width, dtype=np.int64)
    infinite = np.zeros(width, dtype=np.int64)
    differs = np.zeros(width, dtype=bool)
    differs_observed = np.zeros(width, dtype=bool)
    first_observed = np.full(width, None, dtype=object)
    unseen = np.ones(width, dtype=bool)
    first = None
    labels = Counter()
    true_counts = np.zeros(len(label_indexes), dtype=np.int64)
    commits, records, oldest_names = {}, Counter(), set()
    changes = Counter()
    outcomes = defaultdict(Counter)
    fix_values = {name: Counter() for name in ("fix_bug", "kamei_fix") if name in header}
    fix_indexes = {name: header.index(name) for name in fix_values}
    commit_date_conflicts = set()
    invalid_metadata = Counter()
    total = 0

    for chunk in read_chunks(reader, width):
        total += len(chunk)
        if first is None:
            first = chunk[0].copy()
        absent = np.isin(chunk, MISSING)
        missing += absent.sum(axis=0)
        infinite += np.isin(chunk, INFINITE).sum(axis=0)
        differs |= (chunk != first).any(axis=0)
        observed = ~absent
        columns = np.flatnonzero((unseen) & observed.any(axis=0))
        first_observed[columns] = chunk[observed[:, columns].argmax(axis=0), columns]
        unseen[columns] = False
        differs_observed |= ((chunk != first_observed) & observed).any(axis=0)

        for name, index in fix_indexes.items():
            fix_values[name].update(chunk[:, index])
        matrix = chunk[:, label_indexes]
        positive = np.isin(matrix, ("True", "true", "1", "1.0"))
        negative = np.isin(matrix, ("False", "false", "0", "0.0"))
        labels.update(matrix[~(positive | negative)].tolist())
        labels["positive"] += int(positive.sum())
        labels["negative"] += int(negative.sum())
        true_counts += positive.sum(axis=0)
        row_indexes, column_indexes = positive.nonzero()
        dates_by_row = defaultdict(list)
        for row, col in zip(row_indexes, column_indexes):
            dates_by_row[int(row)].append(int(col))

        for row, (commit, timestamp, file, oldest, change) in enumerate(chunk[:, metadata_indexes]):
            if not SHA.fullmatch(commit):
                invalid_metadata["invalid_commit_hash_rows"] += 1
            if file in MISSING:
                invalid_metadata["missing_file_rows"] += 1
            date = datetime.fromisoformat(timestamp)
            if date.utcoffset() is None:
                raise ValueError(f"Commit timestamp lacks an offset: {timestamp}")
            date = date.astimezone(timezone.utc)
            first_date = commits.setdefault(commit, date)
            if date != first_date:
                commit_date_conflicts.add(commit)
                commits[commit] = min(date, first_date)
            records[(commit, file)] += 1
            oldest_names.add(oldest)
            changes[change] += 1
            link_dates = dates_by_row.get(row, ())
            outcomes[commit][(date, tuple(link_dates))] += 1

    if not total:
        raise ValueError("Dataset has no records")
    return {
        "total": total, "missing": missing, "infinite": infinite,
        "constant": ~differs, "constant_nonmissing": ~differs_observed & (missing < total),
        "labels": labels, "commits": commits, "records": records, "oldest_names": oldest_names,
        "changes": changes, "fix_values": fix_values, "outcomes": outcomes,
        "commit_date_conflicts": commit_date_conflicts, "invalid_metadata": invalid_metadata,
        "true_counts": true_counts,
    }


def class_balance(rows, positives):
    negatives = rows - positives
    return {
        "positive_rows": positives, "negative_rows": negatives,
        "positive_pct": round(100 * positives / rows, 4) if rows else None,
        "negative_pct": round(100 * negatives / rows, 4) if rows else None,
        "negative_to_positive_ratio": round(negatives / positives, 4) if positives else None,
    }


def temporal_audit(profile_data, labels, target_valid):
    commits = profile_data["commits"]
    ordered = sorted(commits, key=lambda commit: (commits[commit], commit))
    first = len(ordered) * 70 // 100
    second = len(ordered) * 85 // 100
    groups = (ordered[:first], ordered[first:second], ordered[second:])
    starts = [commits[group[0]] if group else None for group in groups]
    splits = []
    anomalies = Counter()
    for index, (name, group) in enumerate(zip(("train", "validation", "test"), groups)):
        totals = Counter()
        for commit in group:
            for (commit_date, columns), count in profile_data["outcomes"][commit].items():
                totals["rows"] += count
                if not columns:
                    continue
                totals["observed_positive_rows"] += count
                fix_dates = [labels[col][2] for col in columns]
                anomalies["fix_before_change_links"] += count * sum(fix < commit_date for fix in fix_dates)
                anomalies["fix_equal_change_links"] += count * sum(fix == commit_date for fix in fix_dates)
                anomalies["rows_with_fix_before_change"] += count * any(fix < commit_date for fix in fix_dates)
                for later in range(index + 1, len(groups)):
                    boundary = starts[later]
                    if boundary is None:
                        continue
                    suffix = ("train", "validation", "test")[later]
                    totals[f"first_fix_at_or_after_{suffix}"] += count * (min(fix_dates) >= boundary)
                    totals[f"any_fix_at_or_after_{suffix}"] += count * (max(fix_dates) >= boundary)
                    totals[f"links_at_or_after_{suffix}"] += count * sum(fix >= boundary for fix in fix_dates)
        splits.append({
            "split": name, "commits": len(group), "start_utc": starts[index],
            "end_utc": commits[group[-1]] if group else None,
            "ties_previous_split": bool(index and group and groups[index - 1]
                                        and starts[index] == commits[groups[index - 1][-1]]),
            "rows": totals["rows"], "observed_positive_rows": totals["observed_positive_rows"],
            "class_balance": class_balance(totals["rows"], totals["observed_positive_rows"])
            if target_valid else None,
            "boundary_availability": {key: value for key, value in totals.items()
                                      if "_at_or_after_" in key},
        })
    return splits, anomalies


def make_inventory(header, data, label_info):
    for index, name in enumerate(header):
        category, status, risk = classify(name)
        issue, fix_hash, fix_date, positive = label_info.get(name, ("", "", "", ""))
        yield {
            "index": index, "column": name, "category": category,
            "definition_or_live_status": status, "potential_leakage": risk,
            "missing_count": int(data["missing"][index]), "infinite_count": int(data["infinite"][index]),
            "constant_raw": bool(data["constant"][index]),
            "constant_among_nonmissing": bool(data["constant_nonmissing"][index]),
            "issue_key": issue, "fix_commit": fix_hash, "fix_timestamp_assumed_utc": fix_date,
            "positive_count": positive,
        }


def make_summary(header, data, label_names, labels, inventory):
    values = data["labels"]
    unexpected = {k: v for k, v in values.items() if k not in {"positive", "negative"}}
    valid = bool(labels and values["positive"] and values["negative"] and not unexpected)
    splits, anomalies = temporal_audit(data, labels, valid)
    dates = data["commits"].values()
    pairs = data["records"]
    commit_date_matches = [data["commits"][revision] == date
                           for _, revision, date in labels if revision in data["commits"]]
    return {
        "dataset": DATASET.as_posix(),
        "sha256": file_hash(),
        "sources": {"schema_and_labels": SOURCE, "published_file_listing": RELEASE},
        "provenance": "The published release lists the same filename and documents the observed schema and fix fields. Local archive identity was not compared byte-for-byte with the upstream file.",
        "method": {
            "chunk_rows": CHUNK_ROWS, "metadata_columns": list(META),
            "missing_tokens": list(MISSING), "infinite_tokens": list(INFINITE),
            "constant_definition": "Exact raw CSV token equality. Also evaluated after ignoring missing tokens. All-missing columns are excluded from the observed-only count.",
            "split": "Sort commits by UTC committer date then SHA. Floor cumulative cutoffs at 70% and 85%. For a conflicting commit date, use the earliest date.",
            "fix_time": "Assume the offset-free label timestamp is UTC. Compare against recorded UTC committer dates for fix hashes present in this CSV.",
        },
        "rows": data["total"], "columns": len(header),
        "unique_commits": len(data["commits"]), "unique_files": len({file for _, file in pairs}),
        "unique_oldest_names": len(data["oldest_names"]),
        "start_utc": min(dates), "end_utc": max(dates),
        "change_types": data["changes"], "fix_feature_values": data["fix_values"],
        "columns_by_category": dict.fromkeys(CATEGORIES, 0) | dict(Counter(row["category"] for row in inventory)),
        "quality": {
            "duplicate_header_names": len(header) - len(set(header)),
            "duplicate_commit_file_keys": sum(count > 1 for count in pairs.values()),
            "excess_commit_file_rows": sum(count - 1 for count in pairs.values()),
            "rows_in_duplicate_keys": sum(count for count in pairs.values() if count > 1),
            "commits_with_conflicting_dates": len(data["commit_date_conflicts"]),
            "invalid_metadata": data["invalid_metadata"],
            "missing_cells": int(data["missing"].sum()),
            "columns_with_missing": int((data["missing"] > 0).sum()),
            "all_missing_columns": int((data["missing"] == data["total"]).sum()),
            "infinite_cells": int(data["infinite"].sum()),
            "columns_with_infinite": int((data["infinite"] > 0).sum()),
            "constant_raw_columns": int(data["constant"].sum()),
            "constant_nonmissing_columns": int(data["constant_nonmissing"].sum()),
        },
        "labels": {
            "columns": len(labels), "distinct_issues": len({issue for issue, _, _ in labels}),
            "distinct_fix_commits": len({revision for _, revision, _ in labels}),
            "example_header": label_names[0] if label_names else None,
            "fix_date_start_utc_assumed": min((date for _, _, date in labels), default=None),
            "fix_date_end_utc_assumed": max((date for _, _, date in labels), default=None),
            "label_headers_with_fix_hash_in_dataset": len(commit_date_matches),
            "matching_fix_dates_for_those_headers": sum(commit_date_matches),
            "cell_counts": values,
            "unexpected_values": unexpected,
            "target_valid_for_observed_labels": valid,
            "semantics": "Positive means at least one documented SZZ link from this file change to a later-observed bug fix. Negative means no observed link in this export. Real defect status remains imperfect because of labeling errors and censoring.",
            "overall_balance": class_balance(data["total"], sum(s["observed_positive_rows"] for s in splits))
            if valid else None,
            "chronology_anomalies": anomalies,
        },
        "temporal_splits": splits, "live_candidates": CANDIDATES, "risks": RISKS,
    }


def file_hash():
    with DATASET.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def markdown(summary):
    quality = summary["quality"]
    labels = summary["labels"]
    lines = [
        "# ActiveMQ dataset audit", "",
        f"The export has **{summary['rows']:,} rows and {summary['columns']:,} columns**, spanning "
        f"{summary['start_utc']} to {summary['end_utc']}. It contains {summary['unique_commits']:,} "
        f"commits, {summary['unique_files']:,} distinct current paths and "
        f"{summary['unique_oldest_names']:,} distinct oldest paths.", "",
        "Rows represent file changes at a commit. The primary audit key is `(commit, file)`. "
        "`committer_date` gives commit time, `oldest_name` represents rename lineage, and "
        "`change_type` gives the recorded modification type.", "",
        f"Observed change types are {dict(summary['change_types'])}.", "",
        summary["provenance"] + f" [Dataset documentation]({SOURCE}) · [Release files]({RELEASE})", "",
        "## Column categories", "", "| Category | Columns |", "|---|---:|",
    ]
    lines.extend(f"| {key} | {value:,} |" for key, value in summary["columns_by_category"].items())
    lines += ["", "See [column_inventory.csv](column_inventory.csv) for column-level counts and extraction flags.",
              "", "## Data quality", ""]
    lines.extend(f"- {key.replace('_', ' ').capitalize()} **{value:,}**."
                 for key, value in quality.items() if isinstance(value, int))
    lines += ["", f"Invalid metadata checks recorded {dict(quality['invalid_metadata'])}.",
              "Missing and infinite counts use explicit CSV tokens. Constant counts use exact raw values.",
              "", "## Bug-inducing labels", "",
              f"The {labels['columns']:,} label columns refer to {labels['distinct_issues']:,} Jira issues "
              f"and {labels['distinct_fix_commits']:,} distinct fixing revisions. "
              "The documented bug matrix ties SZZ-attributed file changes to issue, fixing revision and "
              f"fix date. Example header: `{labels['example_header']}`. [SmartSHARK data description]({SOURCE})",
              "", labels["semantics"], "",
              f"Observed label cell counts are {dict(labels['cell_counts'])}. The other bug-related "
              f"fields have value counts {dict(summary['fix_feature_values'])} and are outside the target.",
              "", f"Fix timestamps range from {labels['fix_date_start_utc_assumed']} to "
              f"{labels['fix_date_end_utc_assumed']} under the UTC assumption. "
              f"{labels['matching_fix_dates_for_those_headers']:,} of "
              f"{labels['label_headers_with_fix_hash_in_dataset']:,} label headers whose fix hash occurs "
              f"in the dataset match the recorded committer date. Ordering checks found "
              f"{dict(labels['chronology_anomalies'])}.", ""]
    balance = labels["overall_balance"]
    if balance:
        lines += [f"**Observed target** — {balance['positive_rows']:,} positive "
                  f"({balance['positive_pct']}%) and {balance['negative_rows']:,} negative "
                  f"({balance['negative_pct']}%). The negative-to-positive ratio is "
                  f"{balance['negative_to_positive_ratio']}:1.", ""]
    else:
        lines += ["Binary target withheld because label coverage or encoding is unresolved.", ""]
    lines += ["## Preliminary temporal splits", "", summary["method"]["split"], "",
              "| Split | Commits | Rows | First commit (UTC) | Last commit (UTC) | Observed positives | Positive % |",
              "|---|---:|---:|---|---|---:|---:|"]
    for split in summary["temporal_splits"]:
        balance = split["class_balance"] or {}
        lines.append(f"| {split['split']} | {split['commits']:,} | {split['rows']:,} | "
                     f"{split['start_utc']} | {split['end_utc']} | "
                     f"{split['observed_positive_rows']:,} | {balance.get('positive_pct', '')} |")
    lines += ["", "Availability counts use fixes dated at or after the first commit of a later subset. "
              "First-fix counts identify rows with no earlier observed fix. Any-fix counts also include "
              "rows with an earlier fix. Link counts count positive matrix cells.", ""]
    for split in summary["temporal_splits"]:
        for key, value in split["boundary_availability"].items():
            lines.append(f"- {split['split']} {key.replace('_', ' ')} — {value:,}.")
        if split["ties_previous_split"]:
            lines.append(f"- {split['split']} shares a timestamp with the preceding subset.")
    lines += ["", "## Live feature candidates", ""]
    lines.extend(f"- `{names}`. {description}" for names, description in CANDIDATES.items())
    lines += ["", "## Leakage and verification limits", ""]
    lines.extend(f"- {risk}" for risk in RISKS)
    lines += ["", "## Reproduction", "",
              'Run `.\\.venv\\Scripts\\python.exe -B analyzer/audit_dataset.py` from the workspace root. '
              "The script reads the gzip header first, profiles all fields in chunks of 128 records, "
              "then retains only key counts and sparse positive label indexes for temporal analysis.", ""]
    return "\n".join(lines)


def main():
    with gzip.open(DATASET, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader)
        label_names = [name for name in header if name.startswith("induces__")]
        labels = [parse_label(name) for name in label_names]
        label_indexes = [i for i, name in enumerate(header) if name.startswith("induces__")]
        data = profile(reader, header, label_indexes)

    label_info = {name: (*label, int(count)) for name, label, count
                  in zip(label_names, labels, data["true_counts"], strict=True)}
    inventory = list(make_inventory(header, data, label_info))
    summary = make_summary(header, data, label_names, labels, inventory)
    assert sum(split["rows"] for split in summary["temporal_splits"]) == summary["rows"]
    assert sum(split["commits"] for split in summary["temporal_splits"]) == summary["unique_commits"]
    assert int(data["true_counts"].sum()) == data["labels"]["positive"]
    REPORTS.mkdir(exist_ok=True)
    with (REPORTS / "column_inventory.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(inventory[0]))
        writer.writeheader()
        writer.writerows(inventory)
    (REPORTS / "dataset_audit.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    (REPORTS / "dataset_audit.md").write_text(markdown(summary), encoding="utf-8")
    print(f"Audited {len(header):,} columns and {data['total']:,} rows. Reports written to {REPORTS}.")


if __name__ == "__main__":
    main()

