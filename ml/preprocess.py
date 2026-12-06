"""Build provisional fixed-horizon ActiveMQ splits from the audited export."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


RAW = Path("data/raw/activemq.csv.gz")
REPORTS = Path("reports")
AUDIT = REPORTS / "dataset_audit.json"
META = ["commit", "committer_date", "file", "oldest_name", "change_type"]
TARGET = "observed_szz_fix_within_180d"
HORIZON = pd.Timedelta(days=180)
CHUNK_ROWS = 256
EXCLUSION_REASONS = ("boundary_gap", "insufficient_assumed_followup")
BLOB = "e830522e859f0210cf86af8878b0720bbd94970a"
EXPORT_SHA256 = "37d2635b7f6e9ccec8ffe80e2b3d8755ab3c7be148a732c260e343b4969e3fce"
GIERLAPPEN = "https://github.com/atrautsch/Gierlappen/blob/e3fb6e0f6daa51c7f8899962409d19d5d3561887"
SOURCES = {
    "dataset": "https://github.com/smartshark/promise-challenge/blob/main/dataset.md",
    "archive": "https://api.github.com/repos/smartshark/promise-challenge/contents/data/activemq.csv.gz",
    "challenge_protocol": "https://github.com/smartshark/promise-challenge/blob/main/CfP.md",
    "feature_implementation": GIERLAPPEN + "/util/tracking.py",
    "traversal": GIERLAPPEN + "/util/traversal.py",
    "label_implementation": GIERLAPPEN + "/connectors/smartshark.py",
    "feature_date_limit": GIERLAPPEN + "/smartshark_mining.py",
    "dependency_versions": GIERLAPPEN + "/requirements.txt",
}
FEATURES = {
    "la": ("File modification added lines from PyDriller mod.added.",
           "Replay the parent patch with matching rename and language-filter handling. Read added lines for the tracked file."),
    "ld": ("File modification removed lines from PyDriller mod.removed.",
           "Replay the parent patch with matching rename and language-filter handling. Read removed lines for the tracked file."),
    "kamei_nf": ("Number of entries in commit.modifications before filtering down to emitted file rows.",
                 "Count the original PyDriller modification list, including non-emitted files."),
    "kamei_nd": ("Number of distinct immediate directory basenames in commit.modifications. Root files use '/'.",
                 "Use the old path for deletions and the new path otherwise. Deduplicate immediate directory basenames across the modification list."),
    "kamei_ns": ("Number of distinct full directory paths in commit.modifications. Root files use the empty string.",
                 "Use the old path for deletions and the new path otherwise. Deduplicate full paths excluding each filename."),
}
EXCLUDED_FEATURES = {
    "induces__*": "Retrospective issue/fix outcome matrix. Used only to construct the target.",
    "fix_bug, kamei_fix": "Excluded as requested. Public Gierlappen source assigns both from the commit-message keyword heuristic.",
    "age, nuc, comm, adev, ddev": "Source defines age from the previous tracked date (whole days, zero if none), nuc as tracked changes with exactly one modification, comm as tracked commit count, and adev/ddev as tracked author counts. Export parity depends on traversal, rename lineage, state updates and identity, so these are withheld.",
    "other history and process features": "Exact as-of/source parity was not established.",
    "static code, PMD and warning metrics": "Matching live analyzer extraction was not established.",
}
LIMITATIONS = [
    "The export and upstream sources do not establish an ActiveMQ label-completeness cutoff. The maximum exported change time is an assumed follow-up bound. The maximum observed fixing timestamp and the 2017 feature-row limit do not establish label coverage.",
    "Fix committer time measures the event time. Issue linkage, classification and SZZ attribution may have been recorded later, and historical label ingestion times are unavailable.",
    "Target zero describes an absence of observed qualifying links within 180 days. A record can still have a later observed fix or an undetected defect. SZZ can miss or misattribute defects.",
    "Feature formulas are supported by upstream source. Row-wise parity with a live ActiveMQ checkout and the exact historical tool configuration remain unverified.",
]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def load_audit():
    with RAW.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    check(digest == audit["sha256"] == EXPORT_SHA256, "Raw archive differs from the audited PROMISE release.")
    check(audit["labels"]["target_valid_for_observed_labels"], "Audit did not establish a valid observed target.")
    inventory = pd.read_csv(REPORTS / "column_inventory.csv", usecols=["column", "category"])
    check(len(inventory) == audit["columns"], "Inventory width differs from the audit.")
    check(set(FEATURES) <= set(inventory.loc[
        inventory["category"] == "Process and historical change metrics", "column"]),
        "A feature is absent from the audited process category.")
    return audit


def load_projection(audit):
    """Keep a narrow projection and one earliest observed fixing time per row."""
    header = pd.read_csv(RAW, nrows=0).columns
    label_order = []
    for name in header:
        if name.startswith("induces__"):
            _, issue, revision, timestamp = name.split("__")
            check(bool(issue) and len(revision) == 40, f"Malformed label header: {name}")
            label_order.append((pd.to_datetime(timestamp, utc=True), name))
    label_order.sort()
    check(len(label_order) == audit["labels"]["columns"], "Label matrix width differs from audit.")
    labels = [name for _, name in label_order]
    fix_times = pd.DatetimeIndex([date for date, _ in label_order])
    projected = []
    columns = [*META, *FEATURES, *labels]
    types = dict.fromkeys(labels, bool) | dict.fromkeys([*META, *FEATURES], str)
    linked_cells = 0
    for chunk in pd.read_csv(RAW, usecols=columns, dtype=types, chunksize=CHUNK_ROWS, keep_default_na=False):
        observed = chunk.loc[:, labels].to_numpy(dtype=bool)
        linked_cells += int(observed.sum())
        first_fix = fix_times.take(observed.argmax(axis=1))
        rows = chunk.loc[:, [*META, *FEATURES]].copy()
        rows["first_fix"] = first_fix.where(observed.any(axis=1))
        rows["committer_date"] = pd.to_datetime(rows["committer_date"], utc=True)
        projected.append(rows)
    data = pd.concat(projected, ignore_index=True)
    check(len(data) == audit["rows"], "Row count differs from audit.")
    check(linked_cells == audit["labels"]["cell_counts"]["positive"], "Positive cell count differs from audit.")
    check(not data[META].eq("").any().any(), "Missing commit-file metadata.")
    check(not data.duplicated(["commit", "file"]).any(), "Duplicate commit-file key.")
    check(not (data["first_fix"] <= data["committer_date"]).any(), "Fix precedes or equals its inducing change.")
    return data.sort_values(["committer_date", "commit", "file"], ignore_index=True)


def split_rows(data, cutoff):
    commits = data[["commit", "committer_date"]].drop_duplicates()
    check(not commits["commit"].duplicated().any(), "A commit has conflicting timestamps.")
    n = len(commits)
    validation = commits.iloc[n * 70 // 100]["committer_date"]
    test = commits.iloc[n * 85 // 100]["committer_date"]
    check(validation < test, "Preliminary split boundaries are not distinct.")
    date = data["committer_date"]
    maturity = date + HORIZON
    first_fix = data["first_fix"]
    split = pd.Series(np.select([date < validation, date < test], ["train", "validation"], default="test"),
                      index=data.index)
    reasons = pd.Series(np.select(
        [((split == "train") & (maturity >= validation)) |
         ((split == "validation") & (maturity >= test)),
         maturity > cutoff],
        EXCLUSION_REASONS, default="retained"),
        index=data.index)
    data[TARGET] = (first_fix.notna() & (first_fix <= maturity)).astype("int8")
    groups, counts = {}, {}
    for name in ("train", "validation", "test"):
        membership = split == name
        groups[name] = data.loc[membership & (reasons == "retained")].copy()
        counts[name] = {key: int((reasons[membership] == key).sum()) for key in
                        (*EXCLUSION_REASONS, "retained")}
        counts[name]["preliminary_rows"] = int(membership.sum())
        counts[name]["preliminary_commits"] = int(data.loc[membership, "commit"].nunique())
        counts[name]["fully_excluded_commits"] = counts[name]["preliminary_commits"] - int(groups[name]["commit"].nunique())
        counts[name]["excluded_date_ranges"] = {}
        for reason in EXCLUSION_REASONS:
            dates = date[membership & (reasons == reason)]
            if len(dates):
                counts[name]["excluded_date_ranges"][reason] = {
                    "start_utc": dates.min().isoformat(), "end_utc": dates.max().isoformat()}
    return groups, counts, {"validation_start_utc": validation.isoformat(), "test_start_utc": test.isoformat()}


def numeric_values(series):
    values = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64")
    valid = np.isfinite(values) & (values >= 0) & (values < 2**63) & (values == np.floor(values))
    return values, valid


def select_features(groups):
    """Determine usability on training rows, then enforce the resulting schema."""
    selected, dropped = [], {}
    for name in FEATURES:
        values, valid = numeric_values(groups["train"][name])
        if not valid.all():
            dropped[name] = "Training contains missing, nonfinite, noninteger or negative values."
        elif np.unique(values).size < 2:
            dropped[name] = "Constant on training rows."
        else:
            selected.append(name)
    check(bool(selected), "No usable features remain on training rows.")
    for split, rows in groups.items():
        for name in selected:
            values, valid = numeric_values(rows[name])
            check(valid.all(), f"{split} contains invalid values in training-selected feature {name}.")
            rows[name] = values.astype("int64")
    return selected, dropped


def validate(groups, selected, cutoff):
    check(set(selected) <= set(FEATURES) and not set(selected) & {*META, TARGET},
          "Unexpected predictor outside the verified allowlist.")
    output = {}
    seen = set()
    previous_end = None
    for name, chunk in groups.items():
        commits = set(chunk["commit"])
        check(not commits & seen, f"Commit leakage in {name}.")
        seen.update(commits)
        check(set(chunk[TARGET]) == {0, 1}, f"Both classes are required in {name}.")
        dates = chunk["committer_date"]
        check(dates.is_monotonic_increasing, f"{name} is not chronological.")
        check((dates + HORIZON <= cutoff).all(), f"{name} exceeds the assumed coverage bound.")
        if previous_end is not None:
            check(previous_end + HORIZON < dates.min(), f"Previous split has unmatured windows at {name}.")
        previous_end = dates.max()
        qualifying = chunk["first_fix"].gt(dates) & chunk["first_fix"].le(dates + HORIZON)
        check(chunk[TARGET].eq(qualifying).all(), f"Incorrect 180-day target in {name}.")
        output[name] = chunk[[*META, *selected, TARGET]].copy()
    reference = output["train"].dtypes
    check(all(frame.dtypes.equals(reference) for frame in output.values()), "Output schemas differ.")
    return output


def write_results(groups, output, selected, dropped, counts, boundaries, cutoff, audit):
    schema = {
        "status": "provisional", "features": [
            {"name": name, "definition": FEATURES[name][0], "data_type": "int64",
             "live_extraction": FEATURES[name][1], "source": SOURCES["feature_implementation"]}
            for name in selected],
        "metadata_columns": dict.fromkeys(META, "string") | {"committer_date": "UTC ISO-8601"},
        "target": {"name": TARGET, "data_type": "int8", "horizon_days": HORIZON.days,
                   "window": "(committer_date, committer_date + 180 days]",
                   "definition": "Whether the commit-file record receives an observed SZZ bug-fix link within 180 days.",
                   "zero": "No observed qualifying link within 180 days. Later fixes and undetected defects are possible.",
                   "one": "At least one observed SZZ bug-fix link has a fixing-commit timestamp within 180 days."},
        "dropped_during_training_feature_screen": dropped,
        "column_order": [*META, *selected, TARGET],
        "live_extraction_common": "Use Git patches via the upstream PyDriller 1.15.4 behavior. Reconcile root/merge behavior, rename detection, non-emitted changes, Java extraction filters and patch settings before deployment.",
        "scaling": None, "imputation": None, "resampling": None,
    }
    results = {}
    for name, frame in output.items():
        dates = groups[name]["committer_date"]
        positive = int(frame[TARGET].sum())
        results[name] = counts[name] | {
            "shape": list(frame.shape), "commits": int(frame["commit"].nunique()),
            "positive": positive, "negative": len(frame) - positive,
            "retained_with_first_fix_after_horizon": int((groups[name]["first_fix"] > dates + HORIZON).sum()),
            "positive_pct": round(100 * positive / len(frame), 4),
            "start_utc": dates.min().isoformat(), "end_utc": dates.max().isoformat(),
            "last_horizon_end_utc": (dates.max() + HORIZON).isoformat(),
        }
    retained = sum(len(frame) for frame in output.values())
    check(sum(sum(values[key] for key in EXCLUSION_REASONS)
              for values in counts.values()) + retained == audit["rows"], "Rows do not reconcile.")
    summary = {
        "status": "provisional", "horizon_days": HORIZON.days,
        "observation_cutoff_verified": False, "assumed_followup_bound_utc": cutoff.isoformat(),
        "source_archive_sha256": audit["sha256"], "published_git_blob": BLOB,
        "input_rows": audit["rows"], "retained_rows": retained, "excluded_rows": audit["rows"] - retained,
        "split_rule": "Start from cumulative 70% and 85% commit cuts in UTC order, moving timestamp ties into the later subset. Require train and validation horizon ends strictly before the next preliminary subset begins. The follow-up bound is inclusive.",
        "exclusion_order": list(EXCLUSION_REASONS),
        "target": schema["target"],
        "preliminary_boundaries": boundaries, "splits": results,
        "selected_features": selected, "excluded_features": EXCLUDED_FEATURES,
        "limitations": LIMITATIONS, "sources": SOURCES,
        "validation": {"overlapping_commits": 0, "chronological_and_timestamp_windows": True,
                       "identical_schemas": True, "both_classes": True,
                       "model_inputs_allowlisted": True, "actual_label_availability_verified": False},
    }
    processed = Path("data/processed")
    for name, frame in output.items():
        frame.to_csv(processed / f"{name}.csv", index=False, date_format="%Y-%m-%dT%H:%M:%S%z")
    files = [(Path("models/feature_schema.json"), schema), (REPORTS / "preprocessing_summary.json", summary)]
    for path, payload in files:
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    write_report(summary)
    print(json.dumps(results, indent=2))


def write_report(summary):
    lines = [
        "# ActiveMQ preprocessing", "",
        "**Provisional.** The label-completeness cutoff and historical label availability remain unverified.",
        "",
        "The project audit, JSON summary and column inventory informed the pipeline. The raw archive's "
        "Git blob matched the official PROMISE release. The publisher documents the SZZ matrix and "
        f"the upstream connector supplies fixing-commit timestamps. [Dataset]({SOURCES['dataset']}) · "
        f"[Archive]({SOURCES['archive']}) · [Label code]({SOURCES['label_implementation']})",
        "",
        f"The provisional follow-up bound is {summary['assumed_followup_bound_utc']}, the last "
        "exported change time. The 180-day window uses fixing-commit dates interpreted as UTC, "
        "supported by the audit's 1,846 matching hashes and dates. The 180-day horizon is an analysis choice.",
        "", "The target is 1 when the commit-file record receives an observed SZZ bug-fix link with a "
        "fix timestamp after the change and within 180 days. It is 0 when there is no observed qualifying "
        "link. Records with later fixes remain eligible and receive 0 if they have no in-window link. "
        "Target 0 does not mean permanently defect-free.",
        "", summary["split_rule"], "",
        f"Retained **{summary['retained_rows']:,}** rows and excluded **{summary['excluded_rows']:,}**.",
        "",
        "| Split | Shape | Commits | Positive | Negative | Positive % | Start UTC | End UTC | Last horizon end UTC |",
        "|---|---|---:|---:|---:|---:|---|---|---|",
    ]
    for name, s in summary["splits"].items():
        lines.append(f"| {name} | {s['shape'][0]:,} × {s['shape'][1]} | {s['commits']:,} | "
                     f"{s['positive']:,} | {s['negative']:,} | {s['positive_pct']} | {s['start_utc']} | "
                     f"{s['end_utc']} | {s['last_horizon_end_utc']} |")
    lines += ["", "## Exclusions", "",
              "| Split | Boundary gap | Insufficient assumed follow-up | Fully excluded commits |",
              "|---|---:|---:|---:|"]
    for name, s in summary["splits"].items():
        lines.append(f"| {name} | {s['boundary_gap']:,} | {s['insufficient_assumed_followup']:,} | "
                     f"{s['fully_excluded_commits']:,} |")
    later = sum(s["retained_with_first_fix_after_horizon"] for s in summary["splits"].values())
    lines += ["", f"Retained {later:,} records whose first observed fix was after day 180. "
              "The JSON includes these counts by split, exclusion dates, and preliminary cutoffs.",
              "", "## Model inputs", "",
              f"Selected {', '.join(summary['selected_features'])}. Training-only checks determine feature usability. "
              "All selected values are finite nonnegative integer counts. The CSVs preserve five metadata fields "
              "and the target outside the model feature schema. No imputation, scaling or resampling was applied.",
              "", f"See [feature schema](../models/feature_schema.json) and [upstream implementation]({SOURCES['feature_implementation']}).", ""]
    lines.extend(f"- {name}. {reason}" for name, reason in EXCLUDED_FEATURES.items())
    lines += ["", "## Validation and unresolved risks", "",
              "Validation passed for disjoint commit sets, chronology, the fix-time horizon gaps, "
              "allowlisted model inputs, identical schemas and both target classes in every subset.", ""]
    lines.extend(f"- {risk}" for risk in LIMITATIONS)
    lines += ["", "Reproduce with `.\\.venv\\Scripts\\python.exe -B ml/preprocess.py --provisional`.", ""]
    (REPORTS / "preprocessing_report.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provisional", action="store_true", help="Use the last exported change as an assumed follow-up bound.")
    args = parser.parse_args()
    if not args.provisional:
        parser.error("The ActiveMQ label observation cutoff is unverified. Pass --provisional for an exploratory export.")
    audit = load_audit()
    data = load_projection(audit)
    cutoff = data["committer_date"].max()
    groups, counts, boundaries = split_rows(data, cutoff)
    selected, dropped = select_features(groups)
    output = validate(groups, selected, cutoff)
    write_results(groups, output, selected, dropped, counts, boundaries, cutoff, audit)


if __name__ == "__main__":
    main()

