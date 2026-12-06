"""Score Git-derived feature vectors with the frozen ActiveMQ classifier."""
import argparse
from collections.abc import Mapping
import hashlib
import json
from numbers import Integral

import joblib
import pandas as pd
from threadpoolctl import threadpool_limits

from analyzer.git_analyzer import DEFAULT_REPO, FEATURE_ORDER, ROOT, ExtractionError, GitAnalyzer


class Predictor:
    def __init__(self, model_dir=ROOT / "models"):
        self.metadata = json.loads((model_dir / "model_metadata.json").read_text(encoding="utf-8"))
        if tuple(self.metadata["feature_order"]) != FEATURE_ORDER:
            raise ValueError("Model metadata has an unexpected feature order.")
        self.threshold = float(self.metadata["threshold"])
        if not 0 <= self.threshold <= 1:
            raise ValueError("Invalid saved threshold.")
        path = model_dir / "best_model.joblib"
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != self.metadata["model_sha256"]:
                raise ValueError("Model checksum differs from the frozen metadata.")
            stream.seek(0)
            self.model = joblib.load(stream)
        if (tuple(self.model.classes_) != (0, 1)
                or tuple(self.model.feature_names_in_) != FEATURE_ORDER):
            raise ValueError("Saved estimator classes or feature names differ from the schema.")

    def predict(self, features):
        if not isinstance(features, Mapping) or tuple(features) != FEATURE_ORDER:
            raise ValueError(f"Expected exactly these ordered feature names: {FEATURE_ORDER}.")
        if any(isinstance(value, bool) or not isinstance(value, Integral) or not 0 <= value < 2**63
               for value in features.values()):
            raise ValueError("All feature values must be nonnegative int64 integers.")
        frame = pd.DataFrame([features], columns=FEATURE_ORDER, dtype="int64")
        with threadpool_limits(limits=2):
            score = float(self.model.predict_proba(frame)[0, 1])
        return {"raw_uncalibrated_score": score, "threshold": self.threshold,
                "risk_flag": score >= self.threshold}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("file", help="Exact repository-relative Git path")
    parser.add_argument("--repo", type=type(DEFAULT_REPO), default=DEFAULT_REPO)
    args = parser.parse_args()
    try:
        analyzer = GitAnalyzer(args.repo)
        commit = analyzer.resolve(args.revision)
        features = analyzer.from_commit(commit).for_file(args.file)
        result = Predictor().predict(features)
    except ExtractionError as error:
        parser.exit(2, f"{error.code}: {error}\n")
    print(json.dumps({"commit": commit.hexsha, "file": args.file, "features": features, **result}, indent=2))


if __name__ == "__main__":
    main()

