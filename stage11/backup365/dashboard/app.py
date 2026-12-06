"""Run with: python -m streamlit run dashboard/app.py"""

from functools import wraps
from html import escape
import json
import sqlite3

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from dashboard import data as store

st.set_page_config(page_title="ActiveMQ Digital Twin", page_icon="🧭", layout="wide")
st.markdown("""
<style>
.stApp {background:radial-gradient(ellipse at 82% 0%,#152a3c 0%,#0b1120 54%);}
.block-container {max-width:1450px;padding-top:2.25rem;padding-bottom:3rem;}
[data-testid="stSidebar"] {background:#101929;border-right:1px solid #243248;}
.eyebrow {font-size:.73rem;font-weight:700;letter-spacing:.15em;color:#71e3cb;text-transform:uppercase;}
.hero {padding:1.6rem 1.8rem;border:1px solid #2d485b;border-radius:20px;
background:linear-gradient(110deg,#192b40 0%,#112034 72%,#15363c 100%);margin-bottom:1.25rem;}
.hero h1 {font-size:clamp(1.85rem,4vw,3.05rem);letter-spacing:-.055em;line-height:1.1;margin:.25rem 0 .45rem;padding:0;}
.hero p,.subtle {color:#a7b8d0;margin:0;}
.kpi {border:1px solid #29394e;border-radius:14px;background:#121e30;padding:.9rem 1rem;margin:.2rem 0 .45rem;}
.kpi-label {font-size:.76rem;color:#a7b8d0;font-weight:600;}
.kpi-value {font-size:1.7rem;line-height:1.35;font-weight:770;letter-spacing:-.05em;color:#eff5ff;}
.kpi-detail {font-size:.72rem;color:#a7b8d0;min-height:1.1rem;}
.status {color:#74e6cc;border:1px solid #3d746f;background:#132c36;border-radius:9px;padding:.25rem .6rem;font-size:.8rem;font-weight:700;}
.prediction {border:1px solid #335267;border-left:5px solid var(--class-color);
background:#121e30;border-radius:13px;padding:1rem 1.15rem;margin:.55rem 0 1rem;}
.prediction h3 {color:var(--class-color);font-size:1.25rem;margin:0 0 .35rem;padding:0;}
.prediction p {margin:.2rem 0;color:#d8e6fa;overflow-wrap:anywhere;}
.prediction .subtle {color:#a7b8d0;font-size:.85rem;}
</style>
""", unsafe_allow_html=True)


def hero(title, context, eyebrow="ACTIVEMQ CLASSIC  /  SOFTWARE DIGITAL TWIN"):
    st.markdown(f'<div class="hero"><div class="eyebrow">{escape(eyebrow)}</div>'
                f'<h1>{escape(title)}</h1><p>{escape(context)}</p></div>', unsafe_allow_html=True)


def cards(items):
    for cell, (label, value, detail) in zip(st.columns(len(items)), items, strict=True):
        cell.markdown(f'<div class="kpi"><div class="kpi-label">{escape(label)}</div>'
                      f'<div class="kpi-value">{escape(str(value))}</div>'
                      f'<div class="kpi-detail">{escape(detail)}</div></div>', unsafe_allow_html=True)


def table(rows, columns, empty="No records for this view."):
    if not rows:
        st.caption(empty)
        return
    frames = []
    for row in rows:
        frames.append({label: transform(row.get(key)) if transform else row.get(key)
                       for key, label, transform in columns})
    st.dataframe(pd.DataFrame(frames), hide_index=True, width="stretch")


def short(value):
    return value[:12] if value else "—"


def score(value):
    return f"{value:.6f}" if value is not None else "—"


CLASS_LABELS = {1: "Predicted Defective (Class 1)", 0: "Predicted Non-defective (Class 0)"}


def latest_prediction(rows):
    st.subheader("Latest committed prediction")
    if not rows:
        st.caption("No committed predictions in this data source.")
        return
    row = rows[0]
    color = "#ff888e" if row["classification"] == 1 else "#69e4ab"
    st.markdown(
        f'<section class="prediction" style="--class-color:{color}">'
        f'<h3>{CLASS_LABELS[row["classification"]]}</h3>'
        f'<p>{escape(row["path"])}</p>'
        f'<p class="subtle">Raw model score {score(row["raw_score"])} · '
        f'Frozen threshold {row["threshold"]:.17g} · {escape(row["mode"].capitalize())}</p>'
        f'<p class="subtle">Commit {escape(row["commit_oid"])} · '
        f'Synchronized {store.utc(row["synced_ns"])}</p></section>',
        unsafe_allow_html=True,
    )
    st.caption("Predicted class for a recorded linked fix within 365 days. "
               "The score is uncalibrated and the outcome is unverified.")


def caption_state(row):
    if not row["active"]:
        return "Deleted"
    if row["pending"]:
        return "Pending"
    if row["classification"] is not None:
        return "Scored · review" if row["classification"] else "Scored · below threshold"
    return "Unscored" if row["scoring_status"] == "unscored_baseline" else "Unsupported"


PENDING_COLS = [("path", "Path", None), ("old_path", "Previous path", None),
                ("git_status", "Git status", None), ("updated_ns", "Last seen", store.utc)]
SCORE_NOTE = "Uncalibrated model risk scores for a recorded linked fix within 365 days."

with st.sidebar:
    st.markdown('<div class="eyebrow">Software quality</div>', unsafe_allow_html=True)
    st.header("ActiveMQ Twin")
    selected = st.selectbox("Data source", list(store.SOURCES), key="data_source")
    source = store.SOURCES[selected]
    st.caption(f"{source.mode} · SQLite read-only")
    page = st.radio("Workspace", ["Repository overview", "Live monitoring", "Defect Prediction", "File risk explorer",
                                  "Review alerts", "ML evaluation", "System performance"], key="workspace")
    refresh = st.toggle("Auto-refresh feeds", value=True, disabled=source.mode != "Live")
    st.caption("Live feeds refresh every 2.5 seconds. File inspection and evaluation retain their state.")
    st.divider()
    st.caption("Frozen Random Forest · 24 features · 365-day horizon")
    st.caption(f"Decision threshold {store.THRESHOLD:.17g}")

hero(page, f"{source.name}  ·  {source.mode}" if page != "ML evaluation"
     else "Frozen Random Forest  ·  Validation and held-out evidence")
interval = "2.5s" if source.mode == "Live" and refresh else None


def readable(view):
    @wraps(view)
    def render():
        try:
            view()
        except (sqlite3.Error, IndexError) as exc:
            st.error(f"Selected database could not be read: {exc}")
    return render


@st.fragment(run_every=interval)
@readable
def overview():
    with store.reader(source.path) as db:
        repo = store.repository(db)
        recent = store.predictions(db, 1)
    name, detail = store.watcher(source, repo["last_pending_scan_ns"])
    st.markdown(f'<span class="status">{escape(name)}</span> &nbsp; '
                f'<span class="subtle">{escape(detail)}</span>', unsafe_allow_html=True)
    st.caption(f"Branch {repo['branch']} · Cursor {short(repo['last_commit'])} · "
               f"Last synchronization {store.utc(repo['synced_ns'])} · "
               f"Last worktree scan {store.utc(repo['last_pending_scan_ns'])}")
    cards([("Monitored Java", f"{repo['monitored']:,}", "Active committed paths"),
           ("Scored files", f"{repo['scored']:,}", "Current committed snapshot"),
           ("Unscored files", f"{repo['monitored']-repo['scored']:,}", "Includes unsupported snapshots"),
           ("Pending edits", f"{repo['pending']:,}", "Saved worktree changes")])
    cards([("Processed commits", f"{repo['commits']:,}", "Excludes baseline"),
           ("Predictions", f"{repo['predictions']:,}", "All scored snapshots"),
           ("Review alerts", f"{repo['alerts']:,}", "Historical recommendations")])
    latest_prediction(recent)


@st.fragment(run_every=interval)
@readable
def monitoring():
    with store.reader(source.path) as db:
        pending = store.pending(db)
        events, commits, changes = store.activity(db)
        recent = store.predictions(db, 1)
    latest_prediction(recent)
    st.subheader("Pending edits")
    table(pending, PENDING_COLS, "No saved, uncommitted Java edits in this source.")
    st.caption("Pending entries come from Git status. Official scoring uses committed snapshots.")
    left, right = st.columns(2)
    with left:
        st.subheader("Watchdog events")
        table(events, [("kind", "Event", None), ("path", "Path", None), ("destination", "Destination", None),
                       ("received_ns", "Detected", store.utc), ("occurrences", "Occurrences", None)],
              "No filesystem events recorded in this source.")
    with right:
        st.subheader("Processed commits")
        table(commits, [("oid", "Commit", short), ("mode", "Mode", None), ("status", "Status", None),
                        ("java_changes", "Java changes", None), ("scored", "Scored", None),
                        ("synced_ns", "Synchronized", store.utc)])
    st.subheader("Committed file changes")
    table(changes, [("change_type", "Change", None), ("path", "Path", None), ("old_path", "Previous path", None),
                    ("scoring_status", "Scoring status", None), ("commit_oid", "Commit", short),
                    ("synced_ns", "Synchronized", store.utc)])


@st.cache_data
def feature_dictionary():
    return json.loads((store.ROOT / "results/stage4/feature_schema.json").read_text())["features"]


@st.fragment(run_every=interval)
@readable
def defect_predictions():
    with store.reader(source.path) as db:
        recent = store.predictions(db)
    latest_prediction(recent)
    if not recent:
        return
    row = recent[0]
    st.caption(f"Committed {store.utc(row['committer_epoch'], seconds=True)} · "
               f"{row['change_type'].capitalize()} · {row['scoring_status']} · {row['model_version']}")
    with st.expander("Extracted features for the latest prediction", expanded=True):
        if row["ordered_values"] is None:
            st.caption("No feature vector is stored for this prediction.")
        else:
            features = feature_dictionary()
            values = json.loads(row["ordered_values"])
            if len(values) != len(features):
                st.warning("Stored feature count differs from the model schema.")
            else:
                table([item | {"feature": item["name"].replace("_", " ").capitalize(), "value": value}
                       for item, value in zip(features, values, strict=True)],
                      [("feature", "Feature", None), ("value", "Value", None),
                       ("unit", "Unit", None), ("definition", "Definition", None)])
    st.subheader("Recent predictions")
    st.caption("Latest 30 committed predictions, newest first.")
    table(recent, [("synced_ns", "Synchronized", store.utc), ("path", "Java file", None),
                   ("classification", "Predicted class", CLASS_LABELS.__getitem__),
                   ("raw_score", "Raw model score", score), ("threshold", "Frozen threshold", lambda x: f"{x:.17g}"),
                   ("commit_oid", "Commit hash", None), ("mode", "Source mode", None)])


def plot(fig, key, height=305):
    fig.update_layout(template="plotly_dark", paper_bgcolor="#121e30", plot_bgcolor="#121e30",
                      height=height, margin=dict(l=38, r=20, t=29, b=35),
                      font=dict(color="#d9e6fb"), uirevision=key, legend=dict(orientation="h"))
    fig.update_xaxes(gridcolor="#27374f")
    fig.update_yaxes(gridcolor="#27374f")
    st.plotly_chart(fig, width="stretch", key=key, config={"displaylogo": False})


def evolution(history, features):
    scored = [row for row in reversed(history) if row["raw_score"] is not None]
    if not scored:
        st.caption("Evolution is available after a committed snapshot is scored.")
        return
    x = [store.utc(row["committer_epoch"], seconds=True)[:19] for row in scored]
    commits = [row["commit_oid"] for row in scored]
    # Snapshot order follows the first-parent chain; offsets distinguish equal timestamps.
    points = list(range(1, len(scored) + 1))
    fig = go.Figure(go.Scatter(x=points, y=[row["raw_score"] for row in scored], text=commits,
                              customdata=x, hovertemplate="%{text}<br>%{customdata} UTC<br>Score %{y:.6f}<extra></extra>",
                              mode="lines+markers", line={"color": "#53dec0", "width": 3}))
    fig.add_hline(y=store.THRESHOLD, line_color="#f8a76b", line_dash="dash",
                  annotation_text="Frozen threshold")
    fig.update_xaxes(title="Scored snapshot · first-parent order", dtick=1)
    fig.update_yaxes(title="Raw model risk score", rangemode="tozero")
    plot(fig, "risk")
    index = {item["name"]: position for position, item in enumerate(features)}
    options = ["current_loc", "previous_loc", "file_churn", "current_cyclomatic_complexity",
               "prior_file_changes_30d", "prior_file_changes_90d", "current_method_count"]
    label = lambda field: field.replace("_", " ").capitalize()
    metric = st.selectbox("Historical feature", options, format_func=label)
    values = [json.loads(row["ordered_values"])[index[metric]] for row in scored]
    fig_metric = go.Figure(go.Scatter(x=points, y=values, text=commits, customdata=x,
                                      hovertemplate="%{text}<br>%{customdata} UTC<br>%{y}<extra></extra>",
                                      mode="lines+markers", line={"color": "#85aef6"}))
    fig_metric.update_xaxes(title="Scored snapshot · first-parent order", dtick=1)
    fig_metric.update_yaxes(title=label(metric), rangemode="tozero")
    plot(fig_metric, "history_metric")


def explorer():
    a, b, c = st.columns([2, 1, 1])
    default = "TransportConnection.java" if source == store.SOURCES["Stage 8 · Transport history"] else ""
    key = selected
    term = a.text_input("Search file name or path", value=default, key=f"term:{key}")
    state = b.selectbox("File status", ["All", "Scored", "Review recommended", "Below threshold",
                                        "Pending", "Unscored", "Unsupported", "Deleted"], key=f"status:{key}")
    sort = c.selectbox("Sort", ["Highest score", "Lowest score", "Path"], key=f"sort:{key}")
    page_number = st.number_input("File results page", min_value=1, step=1, key=f"files_page:{key}")
    with store.reader(source.path) as db:
        files = store.search_files(db, term, state, sort, offset=(page_number-1)*100)
        pending_matches = [item for item in store.pending(db) if term.lower() in item["path"].lower()]
    if state in {"All", "Pending"} and pending_matches:
        with st.expander("Matching pending paths"):
            table(pending_matches, PENDING_COLS)
    if not files:
        st.info("No files on this page match the filters.")
        return
    ids = {row["file_id"]: row for row in files}
    table([row | {"state": caption_state(row)} for row in files],
          [("path", "Path", None), ("state", "Current state", None), ("raw_score", "Raw score", score),
           ("last_commit", "Latest snapshot", short)])
    chosen = st.selectbox("Inspect file identity", list(ids), format_func=lambda i: f"{ids[i]['path']} · #{i}")
    current = ids[chosen]
    with store.reader(source.path) as db:
        history = store.file_history(db, chosen)
    if not history:
        return
    st.subheader(current["path"].rsplit("/", 1)[-1])
    st.caption(f"File #{chosen} · {caption_state(current)} · current blob {short(current['blob_oid'])}")
    history_by_id = {row["id"]: row for row in history}
    snapshot = st.selectbox("Feature snapshot", list(history_by_id),
                            format_func=lambda i: f"{short(history_by_id[i]['commit_oid'])} · "
                            f"{history_by_id[i]['change_type']} · "
                            f"{store.utc(history_by_id[i]['committer_epoch'], seconds=True)}")
    row = history_by_id[snapshot]
    st.caption(f"Commit `{row['commit_oid']}` · parent `{row['first_parent'] or '—'}` · "
               f"{row['mode']} · {row['scoring_status']} · synchronized {store.utc(row['synced_ns'])}")
    cards([("Snapshot score", score(row["raw_score"]), "Uncalibrated raw model score"),
           ("Review recommendation", {None: "—", 1: "Review", 0: "Below" }[row["classification"]],
            f"Threshold {store.THRESHOLD:.17g}")])
    features = feature_dictionary()
    columns = [("feature", "Feature", None), ("value", "Value", None), ("unit", "Unit", None),
               ("definition", "Definition", None)]
    with st.expander("All 24 model features", expanded=row["ordered_values"] is not None):
        values = json.loads(row["ordered_values"]) if row["ordered_values"] is not None else [None]*len(features)
        table([item | {"feature": item["name"].replace("_", " ").capitalize(), "value": value}
               for item, value in zip(features, values, strict=True)], columns)
    st.subheader("File history")
    table(history, [("committer_epoch", "Commit timestamp", lambda n: store.utc(n, seconds=True)),
                    ("commit_oid", "Commit", short), ("path", "Path", None), ("old_path", "Previous path", None),
                    ("change_type", "Change", None), ("scoring_status", "Scoring status", None),
                    ("raw_score", "Raw score", score)])
    st.subheader("Historical evolution")
    evolution(history, features)


@st.fragment(run_every=interval)
@readable
def alert_page():
    st.caption(f"{SCORE_NOTE} Review threshold {store.THRESHOLD:.17g}.")
    with store.reader(source.path) as db:
        count = store.query(db, "SELECT count(*) AS n FROM risk_alerts")[0]["n"]
    page_count = max(1, (count+49)//50)
    page_number = st.number_input("Alert page", min_value=1, max_value=page_count, step=1)
    with store.reader(source.path) as db:
        results = store.alerts(db, 50, (page_number-1)*50)
    st.caption(f"{count:,} recommendations · page {page_number} of {page_count}")
    table(results, [("path", "Path", None), ("commit_oid", "Commit hash", None),
                    ("raw_score", "Raw score", score), ("threshold", "Threshold", lambda x: f"{x:.17g}"),
                    ("created_ns", "Alert time", store.utc), ("model_version", "Model", None)],
          "No alerts recorded for the selected database.")


@st.cache_data
def evaluation_data():
    base = store.ROOT / "results"
    test = json.loads((base / "stage6/test_metrics.json").read_text())
    frozen = json.loads((store.ROOT / "models/stage5/frozen_selection.json").read_text())
    compare = pd.read_csv(base / "stage6/validation_vs_test.csv")
    families = pd.read_csv(base / "stage5/validation_best_by_family.csv")
    ablation = pd.read_csv(base / "stage5/validation_candidates.csv")
    return test, frozen, compare, families, ablation


def evaluation():
    test, frozen, compare, families, ablation = evaluation_data()
    cards([("Validation average precision", f"{frozen['validation_average_precision']:.4f}",
            f"Prevalence {frozen['validation_prevalence']:.2%}"),
           ("Held-out average precision", f"{test['metrics']['average_precision']:.4f}",
            f"Prevalence {test['prevalence']:.2%}"),
           ("Held-out observed positives", f"{test['observed_positives']:,}", f"{test['rows']:,} test changes")])
    st.caption("These are frozen Stage 5 and Stage 6 results. The 365-day target is an observed SZZ-linked fix. "
               "A negative label means no recorded in-window fix; observation coverage remains unverified.")
    titles = {"accuracy": "Accuracy", "balanced_accuracy": "Balanced accuracy", "precision": "Precision",
              "recall": "Recall", "f1": "F1", "roc_auc": "ROC-AUC", "average_precision": "Average precision",
              "mcc": "MCC"}
    view = compare[compare.metric.isin(titles)].assign(metric=lambda d:d.metric.map(titles))
    chart = go.Figure()
    for name, color in (("validation", "#85aef6"), ("test", "#53dec0")):
        chart.add_bar(name=name.capitalize(), x=view.metric, y=view[name], marker_color=color)
    chart.update_layout(barmode="group")
    plot(chart, "evaluation_compare", 340)
    st.dataframe(view.rename(columns={"metric": "Metric", "validation": "Validation", "test": "Held-out test",
                                      "test_baseline": "Test baseline", "test_minus_validation": "Change"}),
                 width="stretch", hide_index=True)
    st.subheader("Validation model comparison")
    st.dataframe(families[["family", "group", "regime", "average_precision", "roc_auc"]],
                 width="stretch", hide_index=True)
    st.subheader("Feature ablation")
    pivot = ablation.pivot_table(index="family", columns="group", values="average_precision", aggfunc="max")
    st.dataframe(pivot, width="stretch")
    st.caption("Best validation average precision per family and feature group across the candidate grid.")
    base = store.ROOT / "results"
    chart_choice = st.selectbox("Saved evaluation plots", ["Confusion matrices", "ROC curves", "Precision–recall curves"])
    if chart_choice == "Confusion matrices":
        panels = st.columns(2)
        panels[0].image(str(base / "stage5/validation_confusion_matrices.png"), caption="Stage 5 validation")
        panels[1].image(str(base / "stage6/test_confusion_matrix.png"), caption="Stage 6 held-out test")
    else:
        name = "test_roc.png" if chart_choice == "ROC curves" else "test_precision_recall.png"
        st.image(str(base / "stage6" / name), caption="Frozen model · validation and held-out curves")
        with st.expander("Stage 5 model-family curves"):
            st.image(str(base / "stage5/validation_roc_pr.png"))


@st.fragment(run_every=interval)
@readable
def system():
    with store.reader(source.path) as db:
        repo = store.repository(db)
        batches, problems, unsupported = store.performance(db)
    status, detail = store.watcher(source, repo["last_pending_scan_ns"])
    st.caption(f"SQLite readable · read-only connection · Watcher {status.lower()}. {detail}")
    st.subheader("Synchronization latency")
    if batches:
        data = [json.loads(row["detail"]) | {"time": store.utc(row["created_ns"]),
                                             "commit": short(row["commit_oid"])} for row in reversed(batches)]
        plot_data = go.Figure()
        for cold, color in ((True, "#f8a76b"), (False, "#53dec0")):
            subset = [row for row in data if row.get("cold_history_cache") is cold and row.get("scored", 0) > 0]
            if subset:
                plot_data.add_scatter(x=[row["commit"] for row in subset],
                                      y=[1000*row["feature_extraction_seconds"] for row in subset],
                                      name="Cold extraction" if cold else "Warm extraction",
                                      mode="markers", marker=dict(size=10,color=color))
        if plot_data.data:
            plot_data.update_yaxes(title="Feature extraction (ms)")
            plot(plot_data, "batch_latencies")
        def ms(value):
            return f"{value*1000:,.2f}" if value is not None else "—"
        table(list(reversed(data)), [("time", "Synchronized", None), ("commit", "Cursor", None),
                                    ("cold_history_cache", "History cache", lambda x: "Cold" if x else "Warm"),
                                    ("scored", "Scored", None), ("feature_extraction_seconds", "Extraction ms", ms),
                                    ("inference_seconds", "Inference ms", ms), ("database_seconds", "Database ms", ms),
                                    ("end_to_end_sync_seconds", "End-to-end ms", ms)])
    else:
        st.caption("No measured commit batches in this database.")
    st.subheader("Synchronization issues")
    table([row | {"message": json.loads(row["detail"]).get("message", row["detail"])} for row in problems],
          [("level", "Severity", None), ("code", "Code", None), ("commit_oid", "Commit", short),
           ("created_ns", "Time", store.utc), ("message", "Detail", None)], "No errors or warnings recorded.")
    st.subheader("Unsupported or unscored changes")
    table(unsupported, [("status", "Status", None), ("changes", "Changes", None)],
          "No unsupported changes recorded. Unscored baseline snapshots are counted separately.")


if page == "ML evaluation":
    evaluation()
elif not source.path.is_file():
    st.warning("This database is unavailable. Initialize Stage 7 or reproduce the Stage 8 evidence.")
else:
    view = {"Repository overview": overview, "Live monitoring": monitoring,
            "Defect Prediction": defect_predictions, "File risk explorer": explorer,
            "Review alerts": alert_page, "System performance": system}[page]
    try:
        view()
    except (sqlite3.Error, IndexError) as exc:
        st.error(f"Selected database could not be read: {exc}")
