"""Run Stage 11 using an existing 365-day project as read-only input."""

import argparse
import itertools
import json
import math
from pathlib import Path
import shutil
import sqlite3
import sys
from time import perf_counter

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.inspection import permutation_importance
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score, roc_curve
from sklearn.model_selection import ParameterSampler
from sklearn.pipeline import Pipeline
from threadpoolctl import threadpool_limits

OUT = Path(__file__).resolve().parent
SEED = 42
FLOORS = (.4, .5, .6)
FPR_CAPS = (.10, .12, .15)
BUDGETS = (.125, .15, .20)
YEARS = (2007, 2008, 2009)


def save_json(name, value):
    (OUT / name).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def backup(project, checksum, predictor_class):
    files = [*sorted((project / "models/stage6").glob("*")),
             *sorted((project / "dashboard").glob("*.py")),
             *sorted((project / "config").glob("*.json"))]
    files += [project / "src" / name for name in (
        "predict_stage6.py", "extract_git_features.py", "stage7_schema.sql",
        "twin_cli.py", "twin_state.py", "twin_watch.py")]
    files += [project / "models/stage5/frozen_selection.json",
              project / "models/stage5" / Path(json.loads(
                  (project / "models/stage5/frozen_selection.json").read_text())["artifact"]).relative_to("models/stage5")]
    files += sorted((project / "state").glob("stage*/*.sqlite3"))
    files += sorted((project / "state").glob("stage*/manual-demo/*.sqlite3"))
    files += [wal for p in files if p.suffix == ".sqlite3"
              if (wal := p.with_name(p.name + "-wal")).is_file()]
    dest = OUT / "backup365"
    original = {str(p.relative_to(project)): checksum(p) for p in files}
    for relative, digest in original.items():
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(project / relative, target)
        assert checksum(target) == digest == checksum(project / relative), relative
    for relative in original:
        if relative.endswith(".sqlite3"):
            # SQLite applies the copied WAL to the copied database only.
            with sqlite3.connect(dest / relative) as db:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], relative
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            db.close()
    predictor_class(dest / "models/stage6")
    save_json("deployment_backup.json", {
        "source_sha256": original,
        "backup_sha256": {str(p.relative_to(dest)): checksum(p)
                          for p in sorted(dest.rglob("*")) if p.is_file()},
        "sqlite_integrity": [p for p in original if p.endswith(".sqlite3")],
    })
    return original


def temporal_folds(metadata, y, horizon):
    dates = pd.to_datetime(metadata.utc, utc=True)
    earliest = dates.groupby(metadata.commit).transform("min")
    latest = dates.groupby(metadata.commit).transform("max")
    gap = pd.Timedelta(days=horizon)
    folds, ledger = [], []
    for year in YEARS:
        start = pd.Timestamp(f"{year}-01-01", tz="UTC")
        stop = pd.Timestamp(f"{year+1}-01-01", tz="UTC")
        fit = np.flatnonzero((latest < start) & (latest + gap <= start))
        held = np.flatnonzero((earliest >= start) & (latest < stop))
        assert len(np.unique(y[fit])) == len(np.unique(y[held])) == 2
        assert set(metadata.iloc[fit].commit).isdisjoint(metadata.iloc[held].commit)
        assert (dates.iloc[held] + gap).max() <= stop + gap
        folds.append((fit, held))
        ledger.append(dict(year=year, fit_cutoff=start, outcomes_as_of=stop+gap,
                           train_rows=len(fit), held_rows=len(held),
                           train_positives=int(y[fit].sum()), held_positives=int(y[held].sum()),
                           latest_fit=dates.iloc[fit].max(), latest_held=dates.iloc[held].max()))
    pd.DataFrame(ledger).to_csv(OUT / "chronological_folds.csv", index=False)
    return folds


def select_groups(columns, ranking, corr, git_columns):
    groups = {"all24": list(columns), "git17": git_columns}
    for k in (5, 8, 12):
        groups[f"top{k}"] = [c for c in columns if c in ranking[:k]]
    for cap in (.85, .95):
        keep = []
        for c in ranking:
            if not any(abs(corr.loc[c, prior]) >= cap for prior in keep):
                keep.append(c)
        groups[f"corr{int(cap*100)}"] = [c for c in columns if c in keep]
    return groups


def feature_analysis(x, y, folds, git_columns, preprocess):
    # The selector fitted within each outer fold uses only that fold's fit rows.
    # The final selector pools independently fitted chronological rankings.
    rows, groups, fit_ranks = [], [], []
    for year, (fit, held) in zip(YEARS, folds):
        model = Pipeline([("preprocess", preprocess(list(x.columns), False)),
                          ("classifier", ExtraTreesClassifier(
                              n_estimators=100, max_depth=8, min_samples_leaf=8,
                              random_state=SEED, n_jobs=1))]).fit(x.iloc[fit], y[fit])
        importance = model.named_steps["classifier"].feature_importances_
        ranking = pd.Series(importance, index=x.columns).sort_values(ascending=False, kind="stable")
        fit_ranks.append(ranking.rank(ascending=False))
        groups.append(select_groups(x.columns, list(ranking.index),
                                   x.iloc[fit].corr(method="spearman"), git_columns))
        result = permutation_importance(model, x.iloc[held], y[held],
                                        scoring="average_precision", n_repeats=5, random_state=SEED)
        for feature, impurity, mean, std in zip(x.columns, importance,
                                                result.importances_mean, result.importances_std):
            rows.append(dict(fold=year, feature=feature, impurity=impurity,
                             impurity_rank=fit_ranks[-1][feature], permutation_ap=mean, shuffle_sd=std))
    details = pd.DataFrame(rows)
    details.to_csv(OUT / "importance_by_fold.csv", index=False)
    summary = details.groupby("feature").agg(
        mean_impurity_rank=("impurity_rank", "mean"), rank_sd=("impurity_rank", "std"),
        mean_permutation_ap=("permutation_ap", "mean"), fold_sd=("permutation_ap", "std"),
        positive_folds=("permutation_ap", lambda values: int((values > 0).sum())))
    summary.sort_values("mean_impurity_rank").to_csv(OUT / "importance_stability.csv")
    details.pivot(index="feature", columns="fold", values="impurity_rank").corr(
        method="spearman").to_csv(OUT / "fold_rank_agreement.csv")
    corr = x.corr(method="spearman")
    corr.to_csv(OUT / "spearman.csv")
    pairs = [(a, b, corr.loc[a, b]) for a, b in itertools.combinations(x.columns, 2)
             if abs(corr.loc[a, b]) >= .85]
    pd.DataFrame(sorted(pairs, key=lambda row: -abs(row[2])),
                 columns=["feature_a", "feature_b", "spearman"]).to_csv(
                     OUT / "redundant_pairs.csv", index=False)
    final = select_groups(x.columns, list(summary.sort_values(
        ["mean_impurity_rank", "mean_permutation_ap"], ascending=[True, False]).index),
        corr, git_columns)
    save_json("features.json", {"final": final, "by_fold": dict(zip(YEARS, groups))})
    return groups, final, summary


def estimator(family, params, weighted, columns, preprocess):
    common = dict(random_state=SEED, class_weight="balanced" if weighted else None)
    if family == "hist":
        classifier = HistGradientBoostingClassifier(**common, **params, early_stopping=False)
    elif family == "extra":
        classifier = ExtraTreesClassifier(**common, **params, n_jobs=1)
    else:
        classifier = RandomForestClassifier(**common, **params, n_jobs=1)
    return Pipeline([("preprocess", preprocess(columns, False)), ("classifier", classifier)])


def train(x, y, folds, per_fold, final, preprocess):
    hist = dict(learning_rate=[.035, .07, .12], max_iter=[80, 140, 220], max_leaf_nodes=[7, 15, 25],
                max_depth=[3, 5, None], min_samples_leaf=[15, 35, 70], l2_regularization=[0., 1., 5.])
    extra = dict(n_estimators=[100, 180], max_depth=[6, 9, 14], min_samples_leaf=[4, 8, 16],
                 max_features=[.5, .8, 1.])
    # Limit RF to two settings near the deployed control. Stage 10 already tuned full-feature forests.
    rf = [dict(n_estimators=100, max_depth=8, min_samples_leaf=5, max_features="sqrt"),
          dict(n_estimators=100, max_depth=6, min_samples_leaf=10, max_features=.8)]
    grids = {"hist": list(ParameterSampler(hist, n_iter=8, random_state=SEED)),
             "extra": list(ParameterSampler(extra, n_iter=8, random_state=SEED)), "rf": rf}

    def cross_validate(family, params, weighted, group):
        metrics = []
        for (fit, held), sets in zip(folds, per_fold):
            model = estimator(family, params, weighted, sets[group], preprocess).fit(x.iloc[fit], y[fit])
            scores = model.predict_proba(x.iloc[held])[:, 1]
            metrics.append((average_precision_score(y[held], scores), roc_auc_score(y[held], scores)))
        return dict(cv_ap=float(np.mean(metrics, axis=0)[0]), cv_auc=float(np.mean(metrics, axis=0)[1]),
                    fold_ap=[a for a, _ in metrics], fold_auc=[a for _, a in metrics])

    models, records, search = {}, [], []
    for family, grid in grids.items():
        for weighted in (False, True):
            anchor = "top12" if family == "rf" else "all24"
            trial = [dict(family=family, weighted=weighted, group=anchor, params=params,
                          **cross_validate(family, params, weighted, anchor)) for params in grid]
            search.extend(trial)
            best = max(trial, key=lambda t: (t["cv_ap"], t["cv_auc"]))
            for group, columns in final.items():
                if family == "rf" and group == "all24":
                    continue
                key = f"{family}_{'balanced' if weighted else 'unweighted'}_{group}"
                params = best["params"]
                cv = {k: best[k] for k in ("cv_ap", "cv_auc", "fold_ap", "fold_auc")} if group == anchor else (
                    cross_validate(family, params, weighted, group))
                start = perf_counter()
                models[key] = estimator(family, params, weighted, columns, preprocess).fit(x, y)
                records.append(dict(candidate=key, family=family, weighted=weighted, group=group,
                                    feature_count=len(columns), fit_seconds=perf_counter()-start,
                                    params=params, **cv))
            print(f"Finished {family}, balanced={weighted}", flush=True)
    pd.DataFrame(search).to_csv(OUT / "hyperparameter_search.csv", index=False)
    save_json("training_arms.json", records)
    return models, pd.DataFrame(records)


def threshold_points(y, scores):
    order = np.argsort(-scores, kind="stable")
    sorted_scores = scores[order]
    boundaries = np.r_[np.flatnonzero(np.diff(sorted_scores)), len(y)-1]
    alerts = np.r_[0, boundaries+1]
    tp = np.r_[0, np.cumsum(y[order])[boundaries]]
    fp = alerts-tp
    positives = y.sum()
    negatives = len(y)-positives
    return pd.DataFrame(dict(threshold=np.r_[np.nextafter(sorted_scores[0], np.inf), sorted_scores[boundaries]],
                             tp=tp, fp=fp, fn=positives-tp, tn=negatives-fp, alerts=alerts,
                             recall=tp/positives, fpr=fp/negatives, specificity=1-fp/negatives,
                             workload=alerts/len(y), accuracy=(negatives-fp+tp)/len(y),
                             precision=tp/np.maximum(alerts, 1), f1=2*tp/(positives+alerts)))


def evaluate(y, predictions, frozen_threshold):
    ranking, all_points, constraints, matched_recalls, matched_budgets = [], [], [], [], []
    for candidate, scores in predictions.items():
        ap = average_precision_score(y, scores)
        ranking.append(dict(candidate=candidate, average_precision=ap, ap_lift=ap/y.mean(),
                            roc_auc=roc_auc_score(y, scores)))
        points = threshold_points(y, scores)
        points["candidate"] = candidate
        all_points.append(points)
        for recall, fpr, budget in itertools.product((None, *FLOORS), (None, *FPR_CAPS), (None, *BUDGETS)):
            if recall is fpr is budget is None:
                continue
            eligible = points.loc[(points.recall >= (recall or 0)) &
                                  (points.fpr <= (1 if fpr is None else fpr)) &
                                  (points.workload <= (1 if budget is None else budget))]
            objective = ["recall", "precision"] if recall is None else ["accuracy", "precision", "recall"]
            best = eligible.sort_values([*objective, "threshold"], ascending=False).head(1)
            constraints.append(dict(candidate=candidate, min_recall=recall, max_fpr=fpr,
                                    max_workload=budget, feasible=not best.empty,
                                    **({k: v for k, v in best.iloc[0].items() if k != "candidate"}
                                       if not best.empty else {})))
        for recall in FLOORS:
            support = math.ceil(recall*y.sum())
            for rule, eligible in (("exact", points.loc[points.tp == support]),
                                   ("floor", points.loc[points.tp >= support])):
                best = eligible.sort_values(["fp", "recall", "threshold"],
                                            ascending=[True, False, False]).head(1)
                matched_recalls.append(dict(candidate=candidate, recall_target=recall, rule=rule,
                                            feasible=not best.empty,
                                            **({k: v for k, v in best.iloc[0].items() if k != "candidate"}
                                               if not best.empty else {})))
        order = np.argsort(-scores, kind="stable")
        for budget in BUDGETS:
            count = math.floor(budget*len(y))
            cut = scores[order[count-1]]
            reviewed = np.zeros(len(y), dtype=bool)
            reviewed[order[:count]] = True
            matched_budgets.append(dict(candidate=candidate, max_workload=budget,
                                        threshold=cut, boundary_ties=int((scores == cut).sum()),
                                        ties_reviewed=int((reviewed & (scores == cut)).sum()),
                                        **decision_metrics(y, reviewed)))
    frozen = decision_metrics(y, predictions["frozen_rf"] >= frozen_threshold)
    save_json("frozen_baseline.json", {"threshold": frozen_threshold, **ranking[0], **frozen})
    for name, rows in (("threshold_constraints", constraints), ("matched_recall", matched_recalls),
                       ("matched_review_budget", matched_budgets)):
        pd.DataFrame(rows).to_csv(OUT / f"{name}.csv", index=False)
    pd.concat(all_points).to_csv(OUT / "threshold_sweeps.csv", index=False)
    return pd.DataFrame(ranking)


def decision_metrics(y, reviewed):
    from train_stage5 import row_metrics
    row = row_metrics(y, reviewed)
    row.update(specificity=row["tn"]/(row["tn"]+row["fp"]),
               fpr=row["fp"]/(row["tn"]+row["fp"]), workload=row["review_fraction"])
    return row


def plots(y, scores, keys, importance):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    for name, xlabel, ylabel, curve in (
        ("roc", "False-positive rate", "Recall", lambda s: roc_curve(y, s)[:2]),
        ("precision_recall", "Recall", "Precision",
         lambda s: precision_recall_curve(y, s)[:2][::-1]),
    ):
        fig, ax = plt.subplots(figsize=(8, 5))
        ax.set(xlabel=xlabel, ylabel=ylabel, title="Stage 11 exploratory validation")
        if name == "roc":
            ax.plot([0, 1], [0, 1], "--", color=".65", linewidth=1)
        else:
            ax.axhline(y.mean(), linestyle="--", color=".65", label="Validation prevalence")
        for key in keys:
            ax.plot(*curve(scores[key]), label=key, linewidth=1.6)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(OUT / f"{name}.png", dpi=160)
        plt.close(fig)
    items = importance.sort_values("mean_permutation_ap")
    fig, ax = plt.subplots(figsize=(9, 8))
    ax.barh(items.index, items.mean_permutation_ap, xerr=items.fold_sd, color="#287e88")
    ax.axvline(0, color=".4", linewidth=1)
    ax.set(title="Training folds · permutation importance", xlabel="Mean AP decrease ± between-fold SD")
    fig.tight_layout()
    fig.savefig(OUT / "feature_importance.png", dpi=160)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(9, 8))
    items = importance.sort_values("mean_impurity_rank", ascending=False)
    ax.errorbar(items.mean_impurity_rank, items.index, xerr=items.rank_sd, fmt="o", color="#287e88")
    ax.set(title="Training folds · feature rank stability", xlabel="Mean impurity rank ± between-fold SD")
    fig.tight_layout()
    fig.savefig(OUT / "feature_rank_stability.png", dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Original matching 365-day project root")
    project = parser.parse_args().project.resolve()
    sys.path.insert(0, str(project / "src"))
    from analyze_stage2 import RAW, EXPECTED_SHA256, checksum
    from predict_stage6 import DefectPredictor, THRESHOLD
    from train_stage5 import CONFIG, build_preprocessing, feature_groups, verified_inputs
    from benchmark import benchmark
    assert RAW.resolve() == project / "data/raw/activemq.csv.gz"
    assert checksum(RAW) == EXPECTED_SHA256
    hashes = backup(project, checksum, DefectPredictor)
    predictor = DefectPredictor(project / "models/stage6")
    config = json.loads(CONFIG.read_text())
    frozen = json.loads((project / "models/stage6/frozen_selection.json").read_text())
    assert THRESHOLD == frozen["threshold"] == .13685609667641685
    for partition, files in frozen["input_sha256"].items():
        assert partition in {"train", "validation"}
        for name, digest in files.items():
            assert checksum(project / "data/processed/stage4" / partition / name) == digest
    x, meta, y, val, val_meta, y_val = verified_inputs(config)
    folds = temporal_folds(meta, y, config["horizon_days"])
    git_columns = feature_groups(config)["B"]
    with threadpool_limits(limits=2):
        original = predictor.score_frame(val)
        assert int((original >= THRESHOLD).sum()) == 256
        assert math.isclose(average_precision_score(y_val, original), frozen["validation_average_precision"])
        groups, final, importance = feature_analysis(x, y, folds, git_columns, build_preprocessing)
        models, arms = train(x, y, folds, groups, final, build_preprocessing)
        predictions = {"frozen_rf": original}
        (OUT / "models").mkdir(exist_ok=True)
        for key, model in models.items():
            artifact = OUT / "models" / f"{key}.joblib"
            predictions[key] = model.predict_proba(val)[:, 1]
            joblib.dump(model, artifact, compress=3)
            models[key] = joblib.load(artifact)
            assert np.array_equal(models[key].predict_proba(val)[:, 1], predictions[key])
        pd.DataFrame({"raw_record_number": val_meta.raw_record_number, "observed_fix_365d": y_val,
                      **predictions}).to_csv(OUT / "validation_scores.csv", index=False)
        ranking = evaluate(y_val, predictions, THRESHOLD).merge(arms, how="left", on="candidate")
        ranking.loc[ranking.candidate.eq("frozen_rf"), "feature_count"] = 24
        ranking = ranking.sort_values(["average_precision", "roc_auc"], ascending=False)
        ranking.to_csv(OUT / "model_comparison.csv", index=False)
        family_leaders = ranking.dropna(subset=["family"]).drop_duplicates("family").candidate.tolist()
        cv_candidate = arms.sort_values(["cv_ap", "cv_auc"], ascending=False).candidate.iloc[0]
        plots(y_val, predictions, list(dict.fromkeys(["frozen_rf", *family_leaders, cv_candidate])), importance)
        benchmark(project, OUT, predictor, models, final, ranking, val_meta, git_columns)
    assert checksum(RAW) == EXPECTED_SHA256
    assert all(checksum(project / path) == digest for path, digest in hashes.items())
    save_json("run_manifest.json", {
        "source_project": str(project), "horizon_days": 365, "seed": SEED,
        "validation_rows": len(y_val), "validation_positives": int(y_val.sum()),
        "training_rows": len(y), "training_positives": int(y.sum()), "pinned_runtime": {
            pkg: __import__("importlib.metadata", fromlist=["version"]).version(pkg)
            for pkg in ("scikit-learn", "numpy", "pandas", "scipy", "joblib", "matplotlib")},
        "training_cv_leader": cv_candidate, "validation_family_leaders": family_leaders,
        "validation_only_exploratory": True, "test_files_opened": 0,
        "protected_source_sha256_unchanged": True,
        "models_sha256": {p.name: checksum(p) for p in sorted((OUT / "models").glob("*.joblib"))},
    })


if __name__ == "__main__":
    main()
