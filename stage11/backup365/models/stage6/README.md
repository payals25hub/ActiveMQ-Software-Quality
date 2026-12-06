# ActiveMQ observed-fix prediction bundle

This bundle contains the frozen Stage 5 Random Forest and its fitted median
imputer. `pipeline.joblib` is a byte-for-byte copy of the original artifact.
The manifest pins the target, model version, raw-score threshold, feature order
and dependency versions. Load the bundled files from a trusted project checkout.

Use the existing project environment or install the pinned inference dependencies
from this directory's `requirements.txt`. Run from the project root.

```sh
.venv/bin/python src/predict_stage6.py results/stage6/live_example_features.json
```

The reusable Python interface is `predict_stage6.DefectPredictor` with `src` on
the Python module path. Instantiate it once. Call `predict(vector)` with the
mapping returned by the Stage 4 extractor, or with a sequence in the manifest's
exact order. It accepts individual nulls for the fitted imputer. Callers must
route unsupported changes and wholly unavailable feature vectors outside scoring.
The predictor returns a raw score and classification at the frozen threshold.
The score is **uncalibrated**. A prediction concerns a recorded linked fix within
365 days. See the Stage 6 report for held-out performance and evidence limitations.
