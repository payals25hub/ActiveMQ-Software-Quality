"""Read-only extraction and inference timings using actual ActiveMQ Git changes."""

import json
import math
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd


def benchmark(project, out, predictor, models, groups, ranking, validation_meta, git_columns):
    from extract_git_features import GitFeatureExtractor

    class GitOnlyExtractor(GitFeatureExtractor):
        """Avoid Java blob work for Git-only vectors, with rename-source parity."""

        def row(self, commit, change, path, histories, developer_events, context, reader,
                rename_source=False):
            self.needs_rename_loc = rename_source
            values, status, kind = super().row(
                commit, change, path, histories, developer_events, context, reader, rename_source)
            return ({key: values[key] for key in git_columns} if values is not None else None, status, kind)

        def snapshot(self, reader, oid, path, mode):
            if self.needs_rename_loc:
                return super().snapshot(reader, oid, path, mode)
            return (0, 0, 0, 0), None

    recent = json.loads((project / "results/stage10/live_schema_check.json").read_text())
    historical = validation_meta.loc[validation_meta["change_type"].isin(["ModificationType.MODIFY", "M"])]
    if historical.empty:
        historical = validation_meta
    sample = [(recent["commit"], recent["file"])]
    sample += list(historical.iloc[np.linspace(0, len(historical)-1, 4, dtype=int)][
        ["commit", "file"]].itertuples(index=False, name=None))
    repo = project / "repositories/activemq"
    timings, pairs = [], []
    for commit, path in sample:
        variants = (("full", GitFeatureExtractor), ("git_only", GitOnlyExtractor))
        full = git_only = None
        for repeat in range(3):
            for name, extractor_class in variants[::(-1 if repeat % 2 else 1)]:
                start = perf_counter()
                extractor = extractor_class(repo)
                values, status, change_type = extractor.extract(commit, path)
                elapsed = (perf_counter()-start)*1000
                assert values is not None, (commit, path, status)
                timings.append(dict(commit=commit, file=path, mode=name, repeat=repeat,
                                    change_type=change_type, extraction_ms=elapsed,
                                    java_blobs=extractor.metrics["parsed_or_counted_unique_java_blobs"],
                                    commits_replayed=extractor.metrics["git_commits_replayed"], status=status))
                if name == "full":
                    full = values
                else:
                    git_only = values
            assert git_only == {name: full[name] for name in git_columns}
        pairs.append((full, git_only))
    timing_table = pd.DataFrame(timings)
    timing_table.to_csv(out / "extraction_timings.csv", index=False)
    summary = timing_table.groupby("mode").agg(
        calls=("extraction_ms", "size"), median_ms=("extraction_ms", "median"),
        p95_ms=("extraction_ms", lambda values: np.quantile(values, .95)),
        java_blobs=("java_blobs", "sum"))
    summary.to_csv(out / "extraction_summary.csv")
    rows = []
    full_frame = pd.DataFrame([full for full, _ in pairs], columns=predictor.features)
    for key in ranking.candidate:
        if key == "frozen_rf":
            score_frame = predictor.score_frame
            artifact = project / "models/stage6/pipeline.joblib"
            columns = list(predictor.features)
        else:
            estimator = models[key]
            score_frame = lambda frame: estimator.predict_proba(frame)[:, 1]
            artifact = out / "models" / f"{key}.joblib"
            columns = groups[key.rsplit("_", 1)[1]]
        git_supported = set(columns).issubset(git_columns)
        full_scores = score_frame(full_frame)
        assert np.isfinite(full_scores).all()
        partial_supported = False
        if key != "frozen_rf":
            # ColumnTransformer addresses required columns by name and therefore
            # accepts both the live 24-column frame and the exact reduced frame.
            partial_scores = score_frame(full_frame.loc[:, columns])
            partial_supported = np.array_equal(partial_scores, full_scores)
            assert partial_supported
        if git_supported:
            reduced = pd.DataFrame([git for _, git in pairs], columns=git_columns)
            assert np.array_equal(full_scores, score_frame(reduced))
        frame = full_frame.iloc[[0]]
        score_frame(frame)
        durations = []
        for _ in range(50):
            start = perf_counter()
            score_frame(frame)
            durations.append((perf_counter()-start)*1000)
        rows.append(dict(candidate=key, feature_count=len(columns), java_dependent_features=[
            c for c in columns if c not in git_columns], live_full_vectors=len(pairs),
            reduced_frame_score_parity=partial_supported, git_only_score_parity=git_supported,
            recent_live_score=float(full_scores[0]), inference_median_ms=float(np.median(durations)),
            inference_p95_ms=float(np.quantile(durations, .95)), artifact_bytes=artifact.stat().st_size,
            measured_extraction_mode="git_only" if git_supported else "full",
            extraction_median_ms=float(summary.loc["git_only" if git_supported else "full", "median_ms"])))
    pd.DataFrame(rows).to_csv(out / "efficiency.csv", index=False)
