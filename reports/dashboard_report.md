# Stage 7 dashboard

## Implemented pages

- **Overview** shows repository, ref, recorded operating mode, checkpoint, synchronization time, file and score counts, unsupported records, and persisted synchronization events.
- **File risk explorer** offers literal path search, state filters and sortable columns. It distinguishes active scored, active unscored, unsupported, deleted and renamed paths. An older observed score is shown separately from the latest change score. The path-level Plotly history shows the frozen threshold, alerts, commit hashes, Git dates and the five feature values.
- **Alerts** reads stored alerts, filters by path, hash and minimum score, and links official ActiveMQ commits to GitHub. Historical Git time and alert recording time are separate columns.
- **Model performance** uses the saved model metadata, evaluation metrics, comparison CSV, preprocessing class counts and saved ROC and precision?recall plots. It displays the confusion matrix, feature order, threshold and class-prior baseline.

The sidebar switches between the replay and live SQLite databases, and controls an optional refresh interval of 2?300 seconds. SQLite opens read-only with a consistent snapshot per rerender and a short busy timeout. Database availability reflects persisted data. The dashboard cannot observe watcher liveness.

## Verified displayed values

Repository `https://github.com/apache/activemq.git`; ref `refs/heads/main`; recorded mode `replay`.
Checkpoint `39caca7cf6593c167f00e89842b16812edbc578f` synchronized at `2026-12-06T12:05:13.497+00:00` (UTC).

| Overview metric | Value |
|---|---:|
| Processed commits | 40 |
| Active tracked files | 5,425 |
| Scored latest changes | 42 |
| Total predictions | 68 |
| Risk alerts | 17 |
| Unsupported file changes | 17 |
| Unsupported commits | 1 |
| Synchronization failures | 0 |

Queue.java displays **5** scored changes and **2** stored alerts. The test report displays **HistGradientBoosting (leaves=7)**, threshold **0.76780345**, accuracy **0.8674**, precision **0.1914**, recall **0.4173**, F1 **0.2624**, ROC-AUC **0.7952** and Average Precision **0.2098**.

## Verification

- **21 automated tests passed in 24.90 seconds**. Nine dashboard tests covered all four pages, source switching, filters, refresh configuration, read-only access and a concurrent write. All 12 existing Digital Twin and feature-extractor rule tests passed.
- The overview counters, Queue.java scores, alert values and model metrics were checked against the SQLite and evaluation sources.
- A temporary local Streamlit server returned HTTP 200 from the health endpoint and app shell. The server was stopped after the check. Page rendering was exercised through Streamlit AppTest.
- Two initial smoke-test selectors were corrected for Streamlit widget ordering and the image element type. The final suite passed. Streamlit emitted its expected bare-mode AppTest warning.
- Frozen model, processed splits and raw archive checksums matched their recorded hashes.

## Launch

```powershell
.\.venv\Scripts\python.exe -B -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

## Limits

Scores are raw model outputs for recorded changes. The target is an observed SZZ bug-fix link within 180 days. Unscored files have no latest-change risk flag. December 22, 2017 remains a provisional observation bound, and the historical rename discrepancy and incomplete label coverage remain open.

Live database present during verification: **no**. The replay database supplied the demonstrated data. The live view displays a missing-database message until a live SQLite database is available.
