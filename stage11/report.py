"""Summarize completed Stage 11 outputs without reading the source dataset."""

import json
from pathlib import Path

import pandas as pd

OUT = Path(__file__).resolve().parent


def read(name):
    return pd.read_csv(OUT / f"{name}.csv")


def table(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |",
                      "| " + " | ".join("---" for _ in headers) + " |",
                      *("| " + " | ".join(map(str, row)) + " |" for row in rows)])


def pct(value):
    return f"{value:.2%}"


def metrics(row):
    return [row.candidate, *[pct(row[k]) for k in
                            ("accuracy", "precision", "recall", "specificity", "fpr", "workload")],
            f"{row.f1:.4f}", int(row.tp), int(row.alerts)]


def main():
    manifest = json.loads((OUT / "run_manifest.json").read_text())
    baseline = pd.Series(json.loads((OUT / "frozen_baseline.json").read_text()))
    ranking = read("model_comparison")
    features = json.loads((OUT / "features.json").read_text())["final"]
    prevalence = manifest["validation_positives"] / manifest["validation_rows"]
    candidates = ranking.loc[ranking.candidate.ne("frozen_rf")]
    best = candidates.iloc[0]
    best_parameters = json.loads((OUT / "training_arms.json").read_text())
    best_parameters = next(record["params"] for record in best_parameters
                           if record["candidate"] == best.candidate)
    auc = candidates.sort_values("roc_auc", ascending=False).iloc[0]
    cv = candidates.loc[candidates.candidate.eq(manifest["training_cv_leader"])].iloc[0]
    metrics_headers = ["Candidate", "Accuracy", "Precision", "Recall", "Specificity", "FPR",
                       "Workload", "F1", "True positives", "Reviews"]
    matched = read("matched_recall")
    budgets = read("matched_review_budget")
    cons = read("threshold_constraints")
    constrained = cons.loc[cons.feasible & cons.min_recall.notna()]
    all_points = read("threshold_sweeps")
    efficiency = read("efficiency")
    extraction = read("extraction_summary")
    importance = read("importance_stability")
    paired = candidates.pivot(index=["family", "group"], columns="weighted", values="average_precision")
    weights_helped = int(paired[True].gt(paired[False]).sum())
    lower_than_frozen = int(candidates.average_precision.lt(baseline.average_precision).sum())
    reduced_above_frozen = candidates.loc[(candidates.feature_count < 24) &
                                         candidates.average_precision.gt(baseline.average_precision)]
    correlation = read("redundant_pairs")
    agreement = pd.read_csv(OUT / "fold_rank_agreement.csv", index_col=0)
    rank_pairs = [agreement.iloc[i, j] for i in range(len(agreement)) for j in range(i)]

    text = [
        "# Stage 11 · Focused ActiveMQ model improvement",
        "",
        f"The strongest new ranker by exploratory validation average precision was **{best.candidate}** "
        f"with AP **{best.average_precision:.4f}** ({best.ap_lift:.2f}× prevalence) and ROC-AUC "
        f"**{best.roc_auc:.4f}**. Its AP was {best.average_precision-baseline.average_precision:+.4f} "
        f"relative to the frozen Random Forest. The highest challenger ROC-AUC was **{auc.roc_auc:.4f}** "
        f"from **{auc.candidate}**. The training-fold AP leader was **{cv.candidate}** "
        f"(mean fold AP {cv.cv_ap:.4f}, exploratory validation AP {cv.average_precision:.4f}).",
        "",
        f"The original validation split contains {manifest['validation_rows']:,} file changes and "
        f"{manifest['validation_positives']} observed positives. Prevalence is "        f"{pct(prevalence)}. "
        "All Stage 11 validation results are exploratory because prior stages used these same rows. "
        "The 365-day test partition was not opened. A fresh mature holdout is needed to estimate independent improvement.",
        "",
        "## Frozen baseline",
        "",
        f"The original Stage 6 pipeline reproduces Stage 5 and Stage 10 validation AP "
        f"**{baseline.average_precision:.4f}**, AP lift **{baseline.ap_lift:.2f}×**, "
        f"and ROC-AUC **{baseline.roc_auc:.4f}** at score threshold "
        f"`{baseline.threshold:.17f}`. The request's held-out figures describe a separate population.",
        "",
        table(metrics_headers, [metrics(baseline)]),
        "",
        "## Prior work and experimental design",
        "",
        "Stage 5 compared 75 fits across the Git-only and full Stage 4 feature groups, tree families, "
        "logistic regression and imbalance treatments. Stage 10 compared 32 candidates including "
        "resampling, weighting, univariate 12-feature subsets, voting and calibration. "
        "The frozen RF had the highest validation AP in both stages. "
        "The best Stage 10 challenger had AP 0.3710 and its best 12-feature candidate had AP 0.3076.",
        "",
        "Stage 11 compared eight seeded HistGradientBoosting settings and eight Extra Trees settings "
        "per weighting regime. HistGradientBoosting varied learning rate, iterations, leaf count, "
        "depth, minimum leaf size and L2 penalty. Early stopping was disabled. Extra Trees varied "
        "tree count, depth, minimum leaf size and feature sampling. Reduced RF used two settings near "
        "the original. Mean fold AP, then mean fold ROC-AUC, selected each family and weighting regime's "
        "settings on its anchor configuration (24 inputs for HistGradientBoosting and Extra Trees, "
        "12 for RF). The other feature configurations reused those settings.",
        "",
        "Expanding fit windows for 2007, 2008 and 2009 include only complete commits with 365 days of "
        "elapsed follow-up by the fold start. Held-fold outcomes mature by their recorded audit dates. "
        "Fold models fit median imputation, Spearman pruning and supervised impurity rankings on "
        "their own fit rows. The final ranking averages the three training-fit impurity ranks, with "
        "chronological held-fold permutation AP decrease as a tie-breaker. Final correlations use the "
        "complete original training data. Each candidate refits on the unchanged original training "
        "partition. Calendar maturity and recorded SZZ outcomes do not establish completeness or the "
        "historical availability of retrospective links.",
        "",
        "[Chronological folds](chronological_folds.csv) · [Hyperparameter trials](hyperparameter_search.csv) · "
        "[Training configurations](training_arms.json)",
        "",
        "## Ranking and feature reduction",
        "",
        table(["Candidate", "Features", "AP", "AP lift", "ROC-AUC", "Mean fold AP"],
              [[r.candidate, int(r.feature_count), f"{r.average_precision:.4f}", f"{r.ap_lift:.2f}×",
                f"{r.roc_auc:.4f}", f"{r.cv_ap:.4f}" if pd.notna(r.cv_ap) else "—"]
               for r in pd.concat([ranking.head(8), ranking.loc[ranking.candidate.isin(
                   ["frozen_rf", cv.candidate, auc.candidate])]]).drop_duplicates("candidate").itertuples()]),
        "",
        table(["Feature group", "Best challenger", "Features", "AP", "ROC-AUC"],
              [[group, r.candidate, int(r.feature_count), f"{r.average_precision:.4f}", f"{r.roc_auc:.4f}"]
               for group, r in ((g, candidates.loc[candidates.group.eq(g)].iloc[0]) for g in features)]),
        "",
        table(["Family", "Best unweighted AP", "Best balanced AP"],
              [[family, *[f"{candidates.loc[candidates.family.eq(family) & candidates.weighted.eq(w), 'average_precision'].max():.4f}"
                          for w in (False, True)]] for family in ("hist", "extra", "rf")]),
        "",
        f"Balanced weighting improved AP in {weights_helped} of {len(paired)} paired "
        "family/feature comparisons, with hyperparameters selected separately for the two weight settings. "
        f"{lower_than_frozen} of {len(candidates)} challengers were below the frozen RF in AP. "
        f"{len(reduced_above_frozen)} reduced-feature candidates exceeded the frozen RF in AP.",
        "",
        f"The training Spearman screen found {len(correlation)} pairs with |ρ| ≥ 0.85. "
        "Greedy pruning prefers the higher-ranked feature at |ρ| ≥ 0.85 or ≥ 0.95. "
        "Permutation importance measures the AP change after shuffling one feature at a time on "
        "chronological training-fold evaluation rows. Correlated predictors can share signal, and "
        "negative values indicate that shuffling improved AP in that fold. "
        f"Between-fold rank correlations range from {min(rank_pairs):.2f} to {max(rank_pairs):.2f}. "
        "File additions and churn showed positive permutation importance in every fold. "
        "Churn relative to previous LOC ranked high by impurity but had a negative mean permutation effect.",
        "",
        table(["Feature A", "Feature B", "Spearman ρ"],
              [[r.feature_a, r.feature_b, f"{r.spearman:.3f}"] for r in correlation.head(10).itertuples()]),
        "",
        table(["Feature", "Mean permutation AP loss", "Between-fold SD", "Positive folds"],
              [[r.feature, f"{r.mean_permutation_ap:.4f}", f"{r.fold_sd:.4f}", r.positive_folds]
               for r in importance.sort_values("mean_permutation_ap", ascending=False).head(6).itertuples()]),
        "",
        "[Full model comparison](model_comparison.csv) · [Exact feature lists and fold lists](features.json) · "
        "[Correlation matrix](spearman.csv) · [Redundant pairs](redundant_pairs.csv) · "
        "[Fold rank agreement](fold_rank_agreement.csv) · [Permutation plot](feature_importance.png) · "
        "[Rank stability plot](feature_rank_stability.png) · [ROC](roc.png) · [Precision–recall](precision_recall.png)",
        "",
        f"The AP-leading challenger uses {', '.join(features[best.group])}. "
        f"Its fitted configuration uses {', '.join(f'{key}={value}' for key, value in best_parameters.items())} "
        f"and {'balanced' if best.weighted else 'unweighted'} classes.",
        "",
        "## Thresholds and review cost",
        "",
        "Threshold sweeps include entire score ties. The matched recall table reports exact recall "
        "when possible and the least false positives at each recall floor. The matched-budget table "
        "uses exactly the floor of the budget times validation size, with cutoff ties resolved by "
        "the existing validation row order. Counts show what each rule found in this population.",
        "",
    ]
    for floor in (.4, .5, .6):
        available = matched.loc[matched.recall_target.eq(floor) & matched.rule.eq("exact") & matched.feasible]
        frozen = available.loc[available.candidate.eq("frozen_rf")]
        lead = available.loc[available.candidate.ne("frozen_rf")].sort_values(["fp", "threshold"],
                                                                            ascending=[True, False]).head(1)
        text += [f"**Matched recall {floor:.0%}**", "",
                 table(metrics_headers, [metrics(row) for _, row in pd.concat([frozen, lead]).iterrows()]), ""]
    for budget in (.125, .15, .2):
        available = budgets.loc[budgets.max_workload.eq(budget)]
        frozen = available.loc[available.candidate.eq("frozen_rf")]
        lead = available.loc[available.candidate.ne("frozen_rf")].sort_values(
            "tp", ascending=False, kind="stable").head(1)
        text += [f"**Matched review budget {budget:.1%}**", "",
                 table(metrics_headers, [metrics(row) for _, row in pd.concat([frozen, lead]).iterrows()]), ""]
    triple = cons.loc[cons[["min_recall", "max_fpr", "max_workload"]].notna().all(axis=1)]
    feasibility = triple.groupby(["min_recall", "max_fpr", "max_workload"]).feasible.sum()
    text += [
        f"{int((feasibility == 0).sum())} of {len(feasibility)} three-way constraint combinations "
        "were infeasible for every evaluated model, including the frozen RF.",
        "",
        table(["Recall floor", "FPR cap", "Workload cap", "Feasible models"],
              [[pct(r), pct(f), pct(w), count] for (r, f, w), count in feasibility.items()]),
        "",
        "[All constraint results](threshold_constraints.csv) · [Full score sweeps](threshold_sweeps.csv) · "
        "[Exact recall and recall floors](matched_recall.csv) · [Matched review budgets](matched_review_budget.csv)",
        "",
        "## Aspirational targets",
        "",
    ]
    joined = all_points.merge(ranking[["candidate", "roc_auc", "ap_lift"]], on="candidate")
    desired_ranking = ranking.loc[ranking.roc_auc.ge(.8) & ranking.ap_lift.ge(3.7)]
    criteria = dict(accuracy=.85, precision=.30, recall=.50)
    joint = joined.loc[(joined[list(criteria)] >= pd.Series(criteria)).all(axis=1) & joined.fpr.le(.12)]
    text += [
        f"{int(ranking.roc_auc.ge(.8).sum())} models reached ROC-AUC ≥ 0.80. "
        f"{int(ranking.ap_lift.ge(3.7).sum())} reached AP lift ≥ 3.7×.",
        "",
        f"{len(desired_ranking)} models meet both ROC-AUC ≥ 0.80 and AP lift ≥ 3.7×. "
        f"{joint.candidate.nunique()} models have a threshold jointly reaching accuracy ≥ 85%, precision ≥ 30%, "
        "recall ≥ 50% and FPR ≤ 12% (specificity ≥ 88%).",
        "",
        table(["Recall floor", "Candidate with highest accuracy", "Accuracy", "Precision", "Recall", "FPR", "Workload"],
              [[pct(floor), row.candidate, *[pct(row[label]) for label in
                                           ("accuracy", "precision", "recall", "fpr", "workload")]]
               for floor, row in ((f, constrained.loc[constrained.min_recall.eq(f)
                   & constrained.max_fpr.isna() & constrained.max_workload.isna()].sort_values(
                       ["accuracy", "precision"], ascending=False).iloc[0]) for f in (.4, .5, .6))]),
        "",
        "## Computational efficiency and compatibility",
        "",
        "Each extraction measurement includes fresh extractor initialization and first-parent Git replay "
        "for one file change. The paired sample contains four original validation changes and one "
        "recent live-path change. Run order alternates across three repeats per change. "
        "The separate Git-only prototype skips Java blob reads and parsing for ordinary changes. "
        "It still uses the project's parser-capable extractor and replays Git history. "
        "Rename-source projections retain the original Java line-count path. "
        "There was no rename-source projection in the timing sample.",
        "",
        table(["Extraction mode", "Calls", "Median ms", "p95 ms", "Java blobs processed"],
              [[r.mode, r.calls, f"{r.median_ms:.2f}", f"{r.p95_ms:.2f}", r.java_blobs]
               for r in extraction.itertuples()]),
        "",
        table(["Candidate", "Features", "Java-derived features", "Median inference ms",
               "p95 inference ms", "Artifact KiB", "Extraction mode"],
              [[r.candidate, r.feature_count, r.java_dependent_features, f"{r.inference_median_ms:.3f}",
                f"{r.inference_p95_ms:.3f}", f"{r.artifact_bytes/1024:.1f}", r.measured_extraction_mode]
               for r in efficiency.loc[efficiency.candidate.isin(["frozen_rf", best.candidate,
                      cv.candidate, *manifest["validation_family_leaders"]])].itertuples()]),
        "",
        "Every saved candidate was reloaded and reproduced validation scores exactly. All accepted "
        "the original ordered 24-feature live vectors. Candidate scores also matched when given "
        "only the required columns. Git-only candidates reproduced scores using the actual reduced "
        "extractor. Inference timings include one-row pipeline preprocessing and prediction over "
        "50 warm calls. The frozen model runs through the deployed batch wrapper, including its "
        "input checks. Candidates run through their saved scikit-learn pipeline. "
        "The prototype timings apply to the benchmark and do not imply savings in "
        "the deployed full extractor.",
        "",
        "[Efficiency by candidate](efficiency.csv) · [Raw extraction timings](extraction_timings.csv)",
        "",
        "## Recommendation and reproduction",
        "",
        f"Keep the deployed Random Forest. Carry **{best.candidate}** forward as the Stage 11 "
        "validation-AP challenger and compare against the frozen RF using a fresh, mature time "
        "window. Fix ranking and operating-point criteria before evaluating that window. "
        "Use workload and recall together to judge whether a threshold is worth changing.",
        "",
        "The matching project was found in the sibling `promise-challenge-main/activemq-digital-twin` "
        "tree and used as read-only input. The supplied workspace separately contained a five-feature "
        "180-day HistGradientBoosting deployment. Both sets of deployment files were backed up. "
        "The 365-day bundle passed its existing runtime, feature-order, threshold and SHA-256 checks. "
        "The SQLite copies passed integrity checks, including the copied live WAL contents. "
        "Protected 365-day source files matched their pre-run SHA-256 digests.",
        "",
        "```sh",
        'project="$HOME/Desktop/promise-challenge-main/activemq-digital-twin"',
        'PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/activemq-stage11-mpl "$project/.venv/bin/python" -B stage11/run.py "$project"',
        '"$project/.venv/bin/python" -B stage11/report.py',
        "```",
        "",
        "[365-day backup manifest](deployment_backup.json) · [180-day backup manifest](backup_manifest.json) · "
        "[Run and model digest manifest](run_manifest.json) · [Candidate model directory](models/)",
    ]
    (OUT / "REPORT.md").write_text("\n".join(text)+"\n")
    (OUT / "EFFICIENCY.md").write_text("# Stage 11 computational efficiency\n\n" + "\n".join(
        text[text.index("## Computational efficiency and compatibility")+2:
             text.index("## Recommendation and reproduction")]) + "\n")


if __name__ == "__main__":
    main()
