"""Fit candidates on train and freeze selection using validation only."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits


DATA = Path("data/processed")
MODELS = Path("models")
REPORTS = Path("reports")
FEATURES = ["la", "ld", "kamei_nf", "kamei_nd", "kamei_ns"]
SEED = 42
MODEL_PATH = MODELS / "best_model.joblib"
METADATA_PATH = MODELS / "model_metadata.json"
COMPARISON_PATH = REPORTS / "model_comparison.csv"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load_config():
    schema = read_json(MODELS / "feature_schema.json")
    summary = read_json(REPORTS / "preprocessing_summary.json")
    require([entry["name"] for entry in schema["features"]] == FEATURES, "Unexpected feature order.")
    require(schema["target"] == summary["target"], "Target definition differs between preprocessing artifacts.")
    return schema, summary


def load_split(name, schema, summary):
    frame = pd.read_csv(DATA / f"{name}.csv", keep_default_na=False)
    stats = summary["splits"][name]
    require(list(frame.columns) == schema["column_order"], f"Unexpected {name} column order.")
    require(list(frame.shape) == stats["shape"], f"Unexpected {name} shape.")
    x = frame.loc[:, FEATURES]
    y = frame.loc[:, schema["target"]["name"]]
    dates = pd.to_datetime(frame["committer_date"], utc=True)
    values = x.to_numpy(dtype=float)
    require(np.isfinite(values).all() and (values >= 0).all()
            and (values == np.floor(values)).all(), f"Invalid {name} feature values.")
    require(set(y) == {0, 1} and int(y.sum()) == stats["positive"], f"Invalid {name} target.")
    require(dates.is_monotonic_increasing and not frame.duplicated(["commit", "file"]).any(),
            f"Invalid chronology or commit-file keys in {name}.")
    require(frame["commit"].nunique() == stats["commits"] and
            dates.min().isoformat() == stats["start_utc"] and dates.max().isoformat() == stats["end_utc"],
            f"Split metadata differs for {name}.")
    return frame, x, y


def check_boundary(earlier, later, horizon):
    require(set(earlier["commit"]).isdisjoint(later["commit"]), "Commits overlap between splits.")
    last = pd.to_datetime(earlier["committer_date"], utc=True).max()
    first = pd.to_datetime(later["committer_date"], utc=True).min()
    require(last + pd.Timedelta(days=horizon) < first, "Temporal maturity gap is missing.")


def scores_for(model, x):
    require(list(x.columns) == FEATURES, "Model inputs must match the five-predictor allowlist.")
    require(list(model.classes_) == [0, 1], "Unexpected fitted class order.")
    return model.predict_proba(x)[:, 1]


def candidates():
    yield "Dummy (prior)", DummyClassifier(strategy="prior", random_state=SEED)
    for c in (0.1, 1.0):
        yield f"Logistic (C={c:g})", make_pipeline(
            StandardScaler(), LogisticRegression(C=c, class_weight="balanced", random_state=SEED, max_iter=1000))
    for depth in (6, 12):
        yield f"Random Forest (depth={depth})", RandomForestClassifier(
            n_estimators=150, max_depth=depth, min_samples_leaf=10, class_weight="balanced",
            n_jobs=2, random_state=SEED)
    for leaves in (7, 15):
        yield f"HistGradientBoosting (leaves={leaves})", HistGradientBoostingClassifier(
            max_iter=100, max_leaf_nodes=leaves, min_samples_leaf=30, learning_rate=0.08,
            class_weight="balanced", early_stopping=False, random_state=SEED)


def best_f1_threshold(y, scores):
    precision, recall, thresholds = precision_recall_curve(y, scores)
    precision, recall = precision[:-1], recall[:-1]
    denominator = precision + recall
    f1 = np.divide(2 * precision * recall, denominator, out=np.zeros_like(denominator), where=denominator > 0)
    # In an exact tie, prefer the more conservative threshold.
    best = np.flatnonzero(f1 == f1.max())[-1]
    return float(thresholds[best])


def main():
    start = perf_counter()
    schema, summary = load_config()
    train, x_train, y_train = load_split("train", schema, summary)
    validation, x_val, y_val = load_split("validation", schema, summary)
    check_boundary(train, validation, schema["target"]["horizon_days"])

    rows = []
    best = None
    with threadpool_limits(limits=2):
        for name, model in candidates():
            fit_start = perf_counter()
            model.fit(x_train, y_train)
            fit_seconds = perf_counter() - fit_start
            scores = scores_for(model, x_val)
            ap = float(average_precision_score(y_val, scores))
            rows.append({"candidate": name, "validation_average_precision": ap,
                         "validation_roc_auc": roc_auc_score(y_val, scores), "fit_seconds": fit_seconds})
            if best is None or ap > best[0]:
                best = ap, name, model, scores

    ap, name, model, scores = best
    threshold = best_f1_threshold(y_val, scores)
    for row in rows:
        row["selected"] = row["candidate"] == name
    pd.DataFrame(rows).sort_values("validation_average_precision", ascending=False, kind="stable").to_csv(
        COMPARISON_PATH, index=False)
    joblib.dump(model, MODEL_PATH)
    with threadpool_limits(limits=2):
        reloaded = scores_for(joblib.load(MODEL_PATH), x_val)
    require(np.array_equal(scores, reloaded) and
            np.array_equal(scores >= threshold, reloaded >= threshold), "Model reload changed predictions.")
    fitted = model.steps[-1][1] if hasattr(model, "steps") else model
    date = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    metadata = {
        "training_date": date.date().isoformat(), "trained_at": date.isoformat(),
        "training_duration_seconds": perf_counter() - start,
        "candidate_fit_seconds": sum(row["fit_seconds"] for row in rows),
        "scikit_learn_version": sklearn.__version__, "random_state": SEED,
        "feature_order": FEATURES, "model_type": type(fitted).__name__, "candidate": name,
        "model_params": fitted.get_params(), "target": schema["target"], "threshold": threshold,
        "default_threshold": 0.5, "threshold_rule": "Positive when score >= threshold.",
        "selection": {"split": "validation", "metric": "average_precision", "score": ap,
                      "ties": "First candidate in declared order."},
        "threshold_selection": {"split": "validation", "metric": "F1", "ties": "Highest threshold."},
        "input_sha256": {name: sha256(DATA / f"{name}.csv") for name in ("train", "validation")},
        "model_sha256": sha256(MODEL_PATH),
        "validation_scores_sha256": hashlib.sha256(reloaded.tobytes()).hexdigest(),
        "dummy_training_prior": float(y_train.mean()),
        "reload_predictions_identical": True, "test_read_during_training": False,
        "scores_calibrated": False,
        "probability_note": "Raw predict_proba scores from class-weighted candidates are uncalibrated. "
                            "The dummy score is the empirical training class prior.",
        "dataset_limitations": summary["limitations"],
        "provisional_observation_bound_utc": summary["assumed_followup_bound_utc"],
        "observation_cutoff_verified": summary["observation_cutoff_verified"],
    }
    write_json(METADATA_PATH, metadata)
    print(f"Frozen {name} at threshold {threshold:.8f}. Validation AP {ap:.6f}. "
          f"Training duration {metadata['training_duration_seconds']:.2f} s.")


if __name__ == "__main__":
    main()

