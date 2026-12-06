"""Evaluate the frozen training artifact and class-prior baseline."""
import hashlib

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.inspection import permutation_importance
from sklearn.metrics import (
    ConfusionMatrixDisplay, accuracy_score, average_precision_score,
    balanced_accuracy_score, confusion_matrix, f1_score, fbeta_score,
    matthews_corrcoef, precision_recall_curve, precision_score, recall_score,
    roc_auc_score, roc_curve,
)
from threadpoolctl import threadpool_limits

from train_models import (
    COMPARISON_PATH, DATA, FEATURES, METADATA_PATH, MODEL_PATH, REPORTS, SEED,
    check_boundary, load_config, load_split, read_json, require, scores_for, sha256, write_json,
)


def metrics(y, scores, threshold):
    predicted = scores >= threshold
    return {
        "threshold": threshold,
        "accuracy": accuracy_score(y, predicted),
        "precision": precision_score(y, predicted, zero_division=0),
        "recall": recall_score(y, predicted, zero_division=0),
        "f1": f1_score(y, predicted, zero_division=0),
        "f2": fbeta_score(y, predicted, beta=2, zero_division=0),
        "roc_auc": roc_auc_score(y, scores),
        "average_precision": average_precision_score(y, scores),
        "balanced_accuracy": balanced_accuracy_score(y, predicted),
        "mcc": matthews_corrcoef(y, predicted),
        "confusion_matrix": confusion_matrix(y, predicted, labels=[0, 1]).tolist(),
    }


def save_plot(fig, path):
    fig.savefig(path, dpi=160, bbox_inches="tight")
    plt.close(fig)


def make_plots(comparison, result, y, scores, baseline, path):
    path.mkdir(exist_ok=True)
    ordered = comparison.sort_values("validation_average_precision")
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.barh(ordered["candidate"], ordered["validation_average_precision"],
            color=np.where(ordered["selected"], "#00756a", "#91a6b6"))
    ax.set(xlabel="Average precision", title="Validation model comparison")
    save_plot(fig, path / "validation_model_comparison.png")

    fig, ax = plt.subplots(figsize=(5, 4.5))
    matrix = np.array(result["test"]["selected_tuned"]["confusion_matrix"])
    ConfusionMatrixDisplay(matrix, display_labels=[0, 1]).plot(ax=ax, colorbar=False, cmap="Blues")
    ax.set_title("Test confusion matrix at frozen threshold")
    save_plot(fig, path / "test_confusion_matrix.png")

    fig, ax = plt.subplots(figsize=(6, 4.5))
    for label, values in (("Selected", scores), ("Dummy prior", baseline)):
        fpr, tpr, _ = roc_curve(y, values)
        ax.plot(fpr, tpr, label=f"{label} (AUC {roc_auc_score(y, values):.3f})")
    ax.set(xlabel="False positive rate", ylabel="True positive rate", title="Test ROC curve")
    ax.legend()
    save_plot(fig, path / "test_roc_curve.png")

    fig, ax = plt.subplots(figsize=(6, 4.5))
    for label, values in (("Selected", scores), ("Dummy prior", baseline)):
        precision, recall, _ = precision_recall_curve(y, values)
        ax.step(recall, precision, where="post",
                label=f"{label} (AP {average_precision_score(y, values):.3f})")
    for key, marker, label in (("selected_tuned", "o", "Frozen threshold"),
                               ("selected_default", "s", "Threshold 0.5")):
        row = result["test"][key]
        ax.scatter(row["recall"], row["precision"], marker=marker, label=label, zorder=3)
    ax.set(xlabel="Recall", ylabel="Precision", title="Test precision–recall curve")
    ax.legend()
    save_plot(fig, path / "test_precision_recall_curve.png")

    ranks = sorted(result["test_permutation_importance"], key=lambda row: row["mean_ap_drop"])
    fig, ax = plt.subplots(figsize=(6.5, 4))
    ax.barh([row["feature"] for row in ranks], [row["mean_ap_drop"] for row in ranks],
            xerr=[row["std_ap_drop"] for row in ranks], color="#00756a")
    ax.axvline(0, color="#344454", linewidth=0.8)
    ax.set(xlabel="Mean decrease in average precision", title="Test permutation importance")
    save_plot(fig, path / "test_permutation_importance.png")


def write_report(metadata, comparison, result):
    lines = [
        "# ActiveMQ model training and evaluation", "",
        f"**Selected model:** {metadata['candidate']}. The frozen threshold is "
        f"{metadata['threshold']:.8f}. Training took {metadata['training_duration_seconds']:.2f} seconds.",
        "", metadata["target"]["definition"] + " " + metadata["target"]["zero"],
        "", "Predictors are " + ", ".join(FEATURES) + ". "
        "All fits used the original training rows. StandardScaler was fitted only for logistic regression. "
        "The bounded search used two settings per non-dummy model family and selected by validation average "
        "precision. No resampling was applied. The test set was read after model and threshold freeze.",
        "", "## Validation model comparison", "",
        "| Model | Average precision | ROC-AUC | Fit seconds |",
        "|---|---:|---:|---:|",
    ]
    for row in comparison.itertuples(index=False):
        lines.append(f"| {row.candidate} | {row.validation_average_precision:.6f} | "
                     f"{row.validation_roc_auc:.6f} | {row.fit_seconds:.3f} |")
    lines += ["", "## Validation threshold tradeoff", "",
              "Validation F1 was maximized over all distinct scores. An exact tie takes the highest threshold.",
              "", "| Threshold | Precision | Recall | F1 | Predicted positives |", "|---:|---:|---:|---:|---:|"]
    for row in result["validation_threshold_comparison"].values():
        lines.append(f"| {row['threshold']:.8f} | {row['precision']:.6f} | {row['recall']:.6f} | "
                     f"{row['f1']:.6f} | {row['predicted_positives']:,} |")
    lines += ["", "## Held-out test results", "",
              "| Metric | Selected, frozen threshold | Selected, 0.5 | Dummy prior, 0.5 |",
              "|---|---:|---:|---:|"]
    test = result["test"]
    keys = ("selected_tuned", "selected_default", "dummy_prior")
    for metric in ("accuracy", "precision", "recall", "f1", "f2", "roc_auc",
                   "average_precision", "balanced_accuracy", "mcc", "confusion_matrix"):
        values = [test[key][metric] for key in keys]
        formatted = [str(value) if isinstance(value, list) else f"{value:.6f}" for value in values]
        lines.append(f"| {metric} | " + " | ".join(formatted) + " |")
    lines += ["", "Confusion matrix rows represent actual classes and columns represent predicted classes, both ordered 0, 1.",
              "Average precision summarizes the precision–recall curve using recall-weighted precision.",
              "", metadata["probability_note"], "",
              "Permutation importance measures the change in test average precision after ten seeded shuffles per feature. "
              "Correlated features can share signal. The results describe the frozen model.",
              "", "## Verification and limitations", "",
              f"- **Provisional observation bound:** {metadata['provisional_observation_bound_utc']}.",
              "- The saved model reproduced the validation scores exactly. Split maturity, chronological ordering and "
              "commit separation were checked. The model received only the five allowlisted predictors."]
    lines.extend(f"- {item}" for item in metadata["dataset_limitations"])
    (REPORTS / "training_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    schema, summary = load_config()
    metadata = read_json(METADATA_PATH)
    require(metadata["feature_order"] == FEATURES and metadata["target"] == schema["target"],
            "Frozen metadata differs from the feature schema.")
    require(sha256(MODEL_PATH) == metadata["model_sha256"], "Saved estimator checksum differs.")
    for name, digest in metadata["input_sha256"].items():
        require(sha256(DATA / f"{name}.csv") == digest, f"{name} has changed since training.")
    train, _, y_train = load_split("train", schema, summary)
    validation, x_val, y_val = load_split("validation", schema, summary)
    model = joblib.load(MODEL_PATH)
    with threadpool_limits(limits=2):
        val_scores = scores_for(model, x_val)
    require(hashlib.sha256(val_scores.tobytes()).hexdigest() == metadata["validation_scores_sha256"],
            "Reloaded model failed validation-score verification.")
    threshold = metadata["threshold"]
    default = metadata["default_threshold"]
    require(0 <= threshold <= 1 and default == 0.5, "Invalid frozen thresholds.")

    test, x_test, y_test = load_split("test", schema, summary)
    horizon = schema["target"]["horizon_days"]
    check_boundary(train, validation, horizon)
    check_boundary(validation, test, horizon)
    check_boundary(train, test, horizon)
    require(pd.to_datetime(test["committer_date"], utc=True).max() + pd.Timedelta(days=horizon)
            <= pd.Timestamp(metadata["provisional_observation_bound_utc"]), "Test horizon exceeds provisional bound.")
    prior = metadata["dummy_training_prior"]
    require(prior == float(y_train.mean()), "Frozen dummy prior differs from training prevalence.")
    baseline = np.full(len(test), prior)
    with threadpool_limits(limits=2):
        test_scores = scores_for(model, x_test)
        importance = permutation_importance(model, x_test, y_test, scoring="average_precision",
                                            n_repeats=10, random_state=SEED, n_jobs=1)
    validation_tradeoff = {}
    for label, value in (("tuned", threshold), ("default", default)):
        row = metrics(y_val, val_scores, value)
        validation_tradeoff[label] = row | {"predicted_positives": int((val_scores >= value).sum())}
    result = {
        "selected_model": metadata["candidate"],
        "score_note": metadata["probability_note"],
        "validation_threshold_comparison": validation_tradeoff,
        "test": {"selected_tuned": metrics(y_test, test_scores, threshold),
                 "selected_default": metrics(y_test, test_scores, default),
                 "dummy_prior": metrics(y_test, baseline, default)},
        "test_rows": len(test), "test_positive_rows": int(y_test.sum()),
        "confusion_matrix_order": {"rows": "actual 0, 1", "columns": "predicted 0, 1"},
        "test_sha256": sha256(DATA / "test.csv"),
        "test_permutation_importance": [
            {"feature": name, "mean_ap_drop": float(mean), "std_ap_drop": float(std)}
            for name, mean, std in zip(FEATURES, importance.importances_mean, importance.importances_std, strict=True)
        ],
        "verification": {"reload_matches_validation": True, "overlapping_commits": 0,
                         "temporal_maturity_under_provisional_bound": True,
                         "model_and_threshold_frozen_before_test": True,
                         "predictor_allowlist": FEATURES},
    }
    predictions = test.loc[:, list(schema["metadata_columns"]) + [schema["target"]["name"]]].copy()
    predictions["selected_raw_p1_uncalibrated"] = test_scores
    predictions["selected_prediction_tuned"] = (test_scores >= threshold).astype(int)
    predictions["selected_prediction_default"] = (test_scores >= default).astype(int)
    predictions["dummy_prior_p1"] = baseline
    predictions["dummy_prediction_default"] = (baseline >= default).astype(int)
    predictions.to_csv(REPORTS / "test_predictions.csv", index=False)
    comparison = pd.read_csv(COMPARISON_PATH)
    make_plots(comparison, result, y_test, test_scores, baseline, REPORTS / "plots")
    write_json(REPORTS / "test_metrics.json", result)
    write_report(metadata, comparison, result)
    print("Held-out test evaluation complete. Artifacts written to reports.")


if __name__ == "__main__":
    main()

