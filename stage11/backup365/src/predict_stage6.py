"""Run the frozen ActiveMQ model on a named or ordered Stage 4 feature vector."""

import argparse
from collections.abc import Mapping, Sequence
import hashlib
from importlib.metadata import version
import json
import math
from numbers import Real
from pathlib import Path
import sys

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.pipeline import Pipeline

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_BUNDLE = PROJECT / "models/stage6"
MODEL_VERSION = "activemq-observed-fix-365d-rf-v1"
THRESHOLD = 0.13685609667641685
ARTIFACT_SHA256 = "d4859951adf842d7b81c007c80406bade91d810b91ab18fcb75c874eb15b34ce"
SELECTION_SHA256 = "f9e61572dea7787f6ed7a410f70d12074963f4ce59b6558c27ad638ca2e9850d"
SCHEMA_SHA256 = "667c12d9701c1ddac17e3d2712c677528722edab88d00012429cb19e45e5b269"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


class DefectPredictor:
    """Load once, then score without fitting, calibration or network access."""

    def __init__(self, bundle=DEFAULT_BUNDLE):
        folder = Path(bundle)
        manifest = json.loads((folder / "manifest.json").read_text())
        require(manifest["model_version"] == MODEL_VERSION and manifest["threshold"] == THRESHOLD
                and manifest["target"] == "observed_fix_365d" and manifest["horizon_days"] == 365,
                "Unexpected deployment model, target or threshold")
        selection = folder / "frozen_selection.json"
        schema_path = folder / "feature_schema.json"
        require(digest(selection) == SELECTION_SHA256, "Frozen selection digest mismatch")
        require(digest(schema_path) == SCHEMA_SHA256, "Feature schema digest mismatch")
        frozen = json.loads(selection.read_text())
        for name, expected in manifest["runtime_versions"].items():
            require(version(name) == expected, f"{name} differs from the pinned runtime version {expected}")
        schema = json.loads(schema_path.read_text())
        self.features = tuple(entry["name"] for entry in schema["features"])
        require(len(self.features) == 24 and list(self.features) == frozen["input_order"]
                == manifest["feature_order"], "Feature order differs from Stage 5")
        artifact = folder / "pipeline.joblib"
        require(digest(artifact) == ARTIFACT_SHA256 == manifest["pipeline_sha256"]
                == frozen["artifact_sha256"], "Pipeline digest mismatch")
        self._pipeline = joblib.load(artifact)
        require(isinstance(self._pipeline, Pipeline) and tuple(self._pipeline.named_steps)
                == ("preprocess", "classifier"), "Expected the fitted preprocessing/classifier pipeline")
        model = self._pipeline.named_steps["classifier"]
        require(isinstance(model, RandomForestClassifier) and model.n_estimators == 100
                and len(model.estimators_) == 100 and model.max_depth == 8 and model.min_samples_leaf == 5
                and model.class_weight is None and model.n_jobs == 1, "Frozen Random Forest settings differ")
        require(tuple(self._pipeline.feature_names_in_) == self.features
                and np.array_equal(self._pipeline.classes_, [0, 1]), "Pipeline feature or label schema differs")

    def _frame(self, vector):
        if isinstance(vector, Mapping):
            require(set(vector) == set(self.features), "Expected exactly the 24 named Stage 4 features")
            values = [vector[name] for name in self.features]
        else:
            require(isinstance(vector, (Sequence, np.ndarray)) and not isinstance(vector, (str, bytes)),
                    "Expected a feature mapping or ordered numeric sequence")
            require(len(vector) == len(self.features), "Expected 24 ordered feature values")
            values = vector
        parsed = []
        for value in values:
            if value is None:
                parsed.append(np.nan)
            else:
                require(isinstance(value, Real) and not isinstance(value, (bool, np.bool_)),
                        "Feature values must be numbers or null")
                number = float(value)
                require(not math.isinf(number) and not number < 0, "Features must be nonnegative and finite or missing")
                parsed.append(number)
        require(not np.isnan(parsed).all(), "Feature vector is entirely missing")
        return pd.DataFrame([parsed], columns=self.features)

    def score_frame(self, frame):
        """Score an ordered feature-only batch, including Stage 4 nullable inputs."""
        require(tuple(frame.columns) == self.features and len(frame) > 0, "Batch schema or order mismatch")
        values = frame.to_numpy(dtype=float)
        require(not np.isinf(values).any() and not (values < 0).any()
                and not np.isnan(values).all(axis=1).any(), "Invalid feature values in batch")
        scores = self._pipeline.predict_proba(frame)[:, 1]
        require(np.isfinite(scores).all(), "Pipeline returned a nonfinite score")
        return scores

    def predict(self, vector):
        score = float(self.score_frame(self._frame(vector))[0])
        return {
            "model_version": MODEL_VERSION, "target": "observed_fix_365d",
            "raw_model_score": score, "threshold": THRESHOLD,
            "predicted_observed_fix": int(score >= THRESHOLD),
            "score_is_calibrated_probability": False,
        }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", help="JSON file or - for stdin")
    cli.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    args = cli.parse_args()
    vector = json.load(sys.stdin) if args.input == "-" else json.loads(Path(args.input).read_text())
    print(json.dumps(DefectPredictor(args.bundle).predict(vector), indent=2))


if __name__ == "__main__":
    main()
