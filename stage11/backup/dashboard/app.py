"""Read-only research dashboard for the commit-synchronized ActiveMQ twin."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st


ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
DBS = {
    "Historical replay": ROOT / "data" / "digital_twin.db",
    "Live monitoring": ROOT / "data" / "digital_twin_live.db",
}
PAGES = ("Overview", "File risk explorer", "Alerts", "Model performance")
UPSTREAM = "https://github.com/apache/activemq"
TEAL = "#087e78"
NAVY = "#183a56"
RED = "#b9473d"
QUEUE = "activemq-broker/src/main/java/org/apache/activemq/broker/region/Queue.java"
FEATURES = ("la", "ld", "kamei_nf", "kamei_nd", "kamei_ns")
COUNTS = {
    "Processed commits": "SELECT count(*) FROM commits",
    "Active tracked files": "SELECT count(*) FROM files WHERE status = 'active'",
    "Scored latest changes": "SELECT count(*) FROM files WHERE status = 'active' AND raw_score IS NOT NULL",
    "Total predictions": "SELECT count(*) FROM risk_history",
    "Risk alerts": "SELECT count(*) FROM alerts",
    "Unsupported file changes": "SELECT count(*) FROM unsupported WHERE path <> ''",
    "Unsupported commits": "SELECT count(*) FROM unsupported WHERE path = ''",
    "Synchronization failures": "SELECT count(*) FROM sync_events WHERE resolved_at IS NULL",
}
FILE_SQL = """
SELECT f.path, f.status, f.raw_score, f.risk_flag, f.changed_at_commit, f.renamed_to,
       u.code AS unsupported_reason, u.detail,
       (SELECT h.raw_score FROM risk_history h JOIN commits c USING (revision)
        WHERE h.path = f.path ORDER BY c.rowid DESC LIMIT 1) AS last_observed_score,
       CASE WHEN f.status = 'deleted' THEN 'Deleted'
            WHEN f.status = 'renamed' THEN 'Renamed'
            WHEN f.raw_score IS NOT NULL THEN 'Scored'
            WHEN u.code IS NOT NULL THEN 'Unsupported'
            ELSE 'Unscored' END AS score_state
FROM files f
LEFT JOIN unsupported u ON u.path = f.path AND u.revision = f.changed_at_commit
ORDER BY f.raw_score DESC NULLS LAST, f.path
"""
HISTORY_SQL = """
SELECT ch.revision, ch.kind, ch.old_path, ch.features_json, ch.raw_score, ch.risk_flag,
       c.committed_at, a.created_at AS alerted_at, u.code AS unsupported_reason
FROM changes ch JOIN commits c USING (revision)
LEFT JOIN alerts a USING (revision, path)
LEFT JOIN unsupported u USING (revision, path)
WHERE ch.path = ? ORDER BY c.rowid
"""
ALERT_SQL = """
SELECT a.path, a.revision, c.committed_at, a.created_at, ch.raw_score
FROM alerts a JOIN changes ch USING (revision, path) JOIN commits c USING (revision)
ORDER BY c.rowid DESC, a.path
"""


@contextmanager
def read_database(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        yield db


def table(db, sql, params=()):
    cursor = db.execute(sql, params)
    return pd.DataFrame.from_records(cursor.fetchall(), columns=[col[0] for col in cursor.description])


def commit_url(origin, revision):
    known = {UPSTREAM, UPSTREAM + ".git", "git@github.com:apache/activemq.git",
             "ssh://git@github.com/apache/activemq.git"}
    if isinstance(origin, str) and origin.rstrip("/").lower() in known and isinstance(revision, str):
        if re.fullmatch(r"[0-9a-f]{40}", revision):
            return f"{UPSTREAM}/commit/{revision}"
    return None


def includes(values, query):
    return values.fillna("").str.contains(query.strip(), case=False, regex=False)


def artifact_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def chart(fig, key, height=360):
    fig.update_layout(height=height, margin=dict(l=30, r=20, t=24, b=25),
                      legend=dict(orientation="h"), font=dict(size=13))
    st.plotly_chart(fig, width="stretch", key=key)


def metrics(items, columns=4):
    for offset in range(0, len(items), columns):
        subset = items[offset:offset + columns]
        for column, (label, value) in zip(st.columns(columns), subset):
            column.metric(label, value, border=True)


def overview(db, identity):
    counts = [(label, f"{db.execute(sql).fetchone()[0]:,}") for label, sql in COUNTS.items()]
    mode = {"replay": "Historical replay", "live": "Live monitoring database"}[identity["mode"]]
    st.subheader("Synchronization overview")
    st.caption(f"{mode} · {identity['origin'] or identity['repository']} · {identity['ref']}")
    if identity["synchronized_at"]:
        st.write(f"Last synchronized at **{identity['synchronized_at']}** (UTC)")
        st.code(identity["checkpoint"], language=None)
        url = commit_url(identity["origin"], identity["checkpoint"])
        if url:
            st.link_button("Open synchronized commit on GitHub", url)
    else:
        st.info("The repository is initialized. No commit has synchronized yet.")
    metrics(counts)
    active = db.execute(COUNTS["Active tracked files"]).fetchone()[0]
    scored = db.execute(COUNTS["Scored latest changes"]).fetchone()[0]
    st.caption(f"{active - scored:,} active files lack a score for their latest change. "
               "Synchronization failures counts unresolved records.")
    unsupported = table(db, """SELECT code AS Reason, sum(path <> '') AS Files,
                               sum(path = '') AS Commits FROM unsupported GROUP BY code ORDER BY code""")
    events = table(db, """SELECT code, target, detail, attempts, first_seen, last_seen, resolved_at
                          FROM sync_events ORDER BY last_seen DESC""")
    left, right = st.columns(2)
    with left:
        st.subheader("Unsupported records")
        if unsupported.empty:
            st.info("No unsupported records.")
        else:
            st.dataframe(unsupported, hide_index=True)
    with right:
        st.subheader("Synchronization events")
        if events.empty:
            st.info("No synchronization failures recorded.")
        else:
            st.dataframe(events, hide_index=True)


def history(db, path, threshold):
    records = table(db, HISTORY_SQL, (path,))
    st.subheader("Risk history")
    st.caption("History follows the selected repository path. Rename sources retain their own history.")
    if records.empty:
        st.info("No recorded changes for this path.")
        return
    features = pd.DataFrame([json.loads(value) if value else {} for value in records["features_json"]])
    features = features.reindex(columns=FEATURES)
    dates = pd.to_datetime(records["committed_at"], utc=True)
    scores = pd.to_numeric(records["raw_score"], errors="coerce")
    if scores.notna().any():
        hover = pd.concat([records[["revision", "kind"]], features], axis=1).to_numpy()
        template = "%{x|%Y-%m-%d %H:%M UTC}<br>Score %{y:.6f}<br>%{customdata[0]} · %{customdata[1]}"
        template += "".join(f"<br>{name} %{{customdata[{i}]}}" for i, name in enumerate(FEATURES, 2))
        fig = go.Figure(go.Scatter(x=dates, y=scores, customdata=hover,
                                   hovertemplate=template + "<extra></extra>", name="Scored change",
                                   mode="lines+markers", connectgaps=False, line=dict(color=TEAL)))
        alert = records["alerted_at"].notna()
        fig.add_scatter(x=dates[alert], y=scores[alert], customdata=hover[alert],
                        hovertemplate=template + "<extra></extra>", name="Stored alert", mode="markers",
                        marker=dict(color=RED, size=11, symbol="diamond"))
        fig.add_hline(y=threshold, line_dash="dash", line_color=NAVY,
                      annotation_text=f"Frozen threshold {threshold:.4f}", annotation_position="bottom right")
        fig.update_layout(xaxis_title="Git committer date (UTC)", yaxis_title="Raw, uncalibrated risk score",
                          yaxis_range=[0, 1])
        chart(fig, "file_history", 390)
    else:
        st.info("Recorded changes have no supported scores.")
    details = records.drop(columns="features_json").join(features)
    st.dataframe(details, hide_index=True)


def explorer(db, identity):
    st.subheader("File risk explorer")
    files = table(db, FILE_SQL)
    if files.empty:
        st.info("No file states have been recorded.")
        return
    search, filter_col = st.columns([2, 1])
    query = search.text_input("Search file paths")
    states = filter_col.multiselect("File state", ["Scored", "Unscored", "Unsupported", "Deleted", "Renamed"])
    selected = files[includes(files["path"], query)]
    if states:
        selected = selected[selected["score_state"].isin(states)]
    if selected.empty:
        st.info("No files match these filters.")
        return
    selected = selected.copy()
    selected["threshold_flag"] = selected["risk_flag"].map({1: "Flagged", 0: "Below threshold"}).fillna("Unavailable")
    st.caption(f"{len(selected):,} matching paths. Click a column header to sort. "
               "The last observed score can come from an older change.")
    columns = {"path": "File", "score_state": "Score state", "status": "File status",
               "raw_score": "Latest change score", "last_observed_score": "Last observed score",
               "threshold_flag": "Risk flag", "changed_at_commit": "Last changed commit",
               "renamed_to": "Renamed to", "unsupported_reason": "Unsupported reason"}
    st.dataframe(selected[list(columns)].rename(columns=columns), hide_index=True, height=320,
                 column_config={label: st.column_config.NumberColumn(format="%.6f")
                                for label in ("Latest change score", "Last observed score")})
    paths = sorted(selected["path"])
    default = paths.index(QUEUE) if QUEUE in paths else 0
    path = st.selectbox("File to inspect", paths, index=default)
    if path == QUEUE:
        st.caption("Queue.java demonstration")
    row = selected.loc[selected["path"] == path].iloc[0]
    detail = row["detail"]
    if isinstance(detail, str) and detail.strip():
        st.info(detail)
    history(db, path, identity["threshold"])


def alerts(db, identity):
    st.subheader("Stored risk alerts")
    records = table(db, ALERT_SQL)
    if records.empty:
        st.info("No alerts have been recorded.")
        return
    left, right = st.columns([2, 1])
    query = left.text_input("Search alerts by file or commit")
    minimum = right.slider("Minimum raw score", 0.0, 1.0, 0.0, 0.01)
    selected = records[(includes(records["path"], query) | includes(records["revision"], query))
                       & records["raw_score"].ge(minimum)].copy()
    if selected.empty:
        st.info("No alerts match these filters.")
        return
    selected["GitHub"] = selected["revision"].map(lambda revision: commit_url(identity["origin"], revision))
    st.caption(f"{len(selected):,} stored alerts match. Git dates describe the changes. "
               "Alert timestamps describe when the Twin recorded them.")
    st.dataframe(selected.rename(columns={"path": "File", "revision": "Commit",
                 "committed_at": "Git commit time (UTC)", "created_at": "Alert recorded (UTC)",
                 "raw_score": "Raw risk score"}), hide_index=True,
                 column_config={"GitHub": st.column_config.LinkColumn(display_text="Open commit")})


def performance():
    st.subheader("Held-out model performance")
    try:
        metadata = artifact_json(ROOT / "models" / "model_metadata.json")
        results = artifact_json(REPORTS / "test_metrics.json")
        prep = artifact_json(REPORTS / "preprocessing_summary.json")
        comparison = pd.read_csv(REPORTS / "model_comparison.csv")
    except (OSError, ValueError) as error:
        st.error(f"Evaluation artifacts are unavailable. {error}")
        return
    st.markdown(f"**{metadata['candidate']}** · frozen threshold **{metadata['threshold']:.8f}**")
    st.caption(metadata["target"]["definition"])
    names = {"accuracy": "Accuracy", "precision": "Precision", "recall": "Recall", "f1": "F1",
             "roc_auc": "ROC-AUC", "average_precision": "Average Precision",
             "balanced_accuracy": "Balanced accuracy", "mcc": "Matthews correlation", "f2": "F2"}
    tuned = results["test"]["selected_tuned"]
    metrics([(label, f"{tuned[key]:.4f}") for key, label in list(names.items())[:6]], columns=3)
    st.caption("Average Precision summarizes precision over recall. Test metrics use the validation-selected threshold.")
    left, right = st.columns([1, 2])
    with left:
        st.subheader("Test confusion matrix")
        classes = ["No observed link", "Observed link"]
        fig = px.imshow(tuned["confusion_matrix"], x=classes, y=classes,
                        text_auto=True, color_continuous_scale=["#e7f4f3", TEAL], aspect="auto")
        fig.update_layout(xaxis=dict(title="Predicted class", type="category", tickmode="array", tickvals=classes),
                          yaxis=dict(title="Actual class", type="category", tickmode="array", tickvals=classes),
                          coloraxis_showscale=False)
        chart(fig, "matrix", 290)
    with right:
        st.subheader("Threshold and baseline comparison")
        labels = {"selected_tuned": "Selected · frozen", "selected_default": "Selected · 0.5",
                  "dummy_prior": "Dummy prior · 0.5"}
        baseline = pd.DataFrame({labels[key]: {label: values[metric] for metric, label in names.items()}
                                 for key, values in results["test"].items()})
        st.dataframe(baseline, column_config={col: st.column_config.NumberColumn(format="%.4f")
                                              for col in baseline.columns})
    st.subheader("Validation comparison")
    fig = px.bar(comparison.sort_values("validation_average_precision"), x="validation_average_precision",
                 y="candidate", color="selected", orientation="h",
                 color_discrete_map={True: TEAL, False: "#849bae"},
                 labels={"validation_average_precision": "Validation Average Precision", "candidate": "Model"},
                 hover_data=["validation_roc_auc", "fit_seconds"])
    fig.update_layout(showlegend=False)
    chart(fig, "validation")
    st.dataframe(comparison, hide_index=True)
    left, right = st.columns(2)
    for column, file, title in ((left, "test_roc_curve.png", "Test ROC curve"),
                                (right, "test_precision_recall_curve.png", "Test precision–recall curve")):
        with column:
            st.subheader(title)
            plot = REPORTS / "plots" / file
            if plot.is_file():
                st.image(str(plot), width="stretch")
            else:
                st.info("Saved plot is unavailable.")
    left, right = st.columns(2)
    with left:
        st.subheader("Model features")
        st.write(", ".join(metadata["feature_order"]))
        st.caption(metadata["probability_note"])
    with right:
        st.subheader("Class imbalance")
        classes = pd.DataFrame([{ "Split": split.title(), "Positive": data["positive"],
                                  "Negative": data["negative"], "Positive share": data["positive_pct"] / 100}
                                for split, data in prep["splits"].items()])
        st.dataframe(classes, hide_index=True, column_config={
            "Positive share": st.column_config.NumberColumn(format="percent")})
    report = REPORTS / "training_report.md"
    if report.is_file():
        with st.expander("Training and evaluation report"):
            st.markdown(report.read_text(encoding="utf-8"))


def page_content(page, source):
    if page == "Model performance":
        performance()
        return
    path = DBS[source]
    if not path.is_file():
        st.info(f"Database missing: {path.relative_to(ROOT).as_posix()}.")
        return
    try:
        with read_database(path) as db:
            identity = db.execute("SELECT * FROM twin WHERE id = 1").fetchone()
            if identity is None:
                st.info("Database is readable and has no initialized repository.")
                return
            st.caption(f"SQLite snapshot · read-only · recorded mode: {identity['mode']}")
            {"Overview": overview, "File risk explorer": explorer, "Alerts": alerts}[page](db, identity)
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            st.warning("SQLite is busy with another transaction. Refresh to retry.")
        else:
            st.error(f"Unable to read the Twin database. {error}")
    except sqlite3.DatabaseError as error:
        st.error(f"Unable to read the Twin database. {error}")


def main():
    st.set_page_config(page_title="ActiveMQ · Digital Twin", layout="wide")
    with st.sidebar:
        st.header("ActiveMQ Digital Twin")
        page = st.radio("Navigate", PAGES)
        source = st.selectbox("Database", list(DBS))
        live_refresh = st.toggle("Automatic refresh", value=False)
        interval = st.number_input("Refresh interval (seconds)", min_value=2, max_value=300, value=5)
        st.button("Refresh now")
        st.caption("Refresh reads SQLite. Watcher process status is unknown to the dashboard.")
    st.title("Digital Twin for Software Defect Prediction")
    st.caption("ActiveMQ · file-level observed SZZ bug-fix links within 180 days")
    with st.expander("Interpretation and limitations"):
        st.markdown(
            "- Scores are raw, uncalibrated model outputs tied to recorded changes. A file can have no score.\n"
            "- December 22, 2017 is a provisional label observation bound. SZZ label coverage and "
            "historical label availability remain unverified.\n"
            "- Historical rename parity remains unresolved. Merge file scoring and changes outside "
            "the supported Java domain are unavailable where recorded.\n"
            "- Historical replay and live monitoring use separate databases. A readable database "
            "only confirms persisted state."
        )

    @st.fragment(run_every=float(interval) if live_refresh else None)
    def dashboard_snapshot():
        page_content(page, source)

    dashboard_snapshot()


if __name__ == "__main__":
    main()

