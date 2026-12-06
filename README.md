# Digital Twin for Software Defect Prediction

This B.Tech project tracks file changes on an Apache ActiveMQ branch, scores supported Java changes with a frozen model, and displays the resulting state and alerts in Streamlit. The prediction target is an **observed SZZ bug-fix link within 180 days** of a commit-file change. The model emits a raw, uncalibrated score. An unscored file has no available score, and a negative target can include later fixes or undetected defects.

## Architecture

1. **Audit and preprocessing.** The audit profiles the compressed SmartSHARK export in chunks. Preprocessing uses chronological commit-level splits, 180-day maturity gaps, and five Git-derived predictors: `la`, `ld`, `kamei_nf`, `kamei_nd`, and `kamei_ns`.
2. **Model selection and evaluation.** Training compares a class-prior dummy, balanced logistic regression, balanced random forest, and balanced histogram gradient boosting. Validation Average Precision determines model selection. Validation F1 determines the threshold before held-out testing.
3. **Git and Twin.** The Git analyzer extracts file-level churn and commit-level change scope. The watcher follows a selected ref's first-parent chain. SQLite transactions record each commit, its file changes, predictions, alerts, and the synchronization checkpoint.
4. **Dashboard.** Streamlit opens the replay and live databases read-only. It shows synchronization state, searchable file risk and history, stored alerts, and held-out model performance.

## Recorded results

| Measure | Result |
|---|---:|
| Audited dataset | 29,844 commit-file rows, 5,933 columns |
| Train / validation / test rows | 21,918 / 1,986 / 2,459 |
| Selected model | HistGradientBoosting, 7 leaves |
| Validation Average Precision | 0.260502 |
| Frozen threshold | 0.76780345 |
| Test accuracy / precision / recall / F1 | 0.867426 / 0.191419 / 0.417266 / 0.262443 |
| Test ROC-AUC / Average Precision | 0.795201 / 0.209758 |
| Dummy test Average Precision | 0.056527 |
| Exact Git feature vectors | 208 of 219 sampled records, including 208 of 212 extractable records |
| Historical replay | 40 commits, 68 predictions, 17 alerts |
| Isolated live demonstration | 1 new Java commit and 1 new prediction, with no duplicate and no alert |
| Final automated suite | 21 tests passed |

The selected model detected 58 of 139 observed test positives at the frozen threshold. The live Queue.java change scored 0.53948564, and the browser displayed the new commit after an automatic refresh. See the [training report](reports/training_report.md), [Git parity report](reports/repository_integration.md), and [final integration report](reports/final_integration_report.md) for details.

## Folder structure

| Path | Contents |
|---|---|
| `analyzer/` | Dataset audit and Git feature extraction |
| `ml/` | Preprocessing, training, evaluation, and frozen-model prediction |
| `digital_twin/`, `watcher/` | SQLite state, synchronization engine, replay, and ref polling |
| `dashboard/`, `tests/` | Read-only Streamlit dashboard and automated tests |
| `models/` | Frozen estimator, feature schema, and model metadata |
| `data/processed/` | Chronological train, validation, and test CSVs |
| `data/digital_twin.db`, `data/digital_twin_live.db` | Historical and live demonstration snapshots |
| `reports/` | Audit, preprocessing, parity, evaluation, plots, and integration records |
| `data/raw/`, `repositories/` | Locations for the separately supplied raw dataset and Git clones |

## Windows installation and dashboard

Use 64-bit Python 3.12.7 and Git for Windows. Run these commands from the extracted project root in PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -B -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

Open http://127.0.0.1:8501. The supplied databases, processed files, and frozen model are ready to inspect. The dashboard can open both snapshots without cloning ActiveMQ or downloading the raw dataset.

## Historical replay and live demonstration

Clone the complete Apache ActiveMQ history as described in [SUBMISSION.md](SUBMISSION.md). This command replays the recorded 40-commit window into a separate database. The dashboard's Historical replay view continues to display the supplied snapshot.

```powershell
.\.venv\Scripts\python.exe -B -m digital_twin.replay --repo repositories/activemq --branch main --end 39caca7cf6593c167f00e89842b16812edbc578f --count 40 --db data/digital_twin_reproduced.db
```

For a fresh live demo, follow the isolated-clone and snapshot-preservation steps in [SUBMISSION.md](SUBMISSION.md). Start the watcher first, then make a local Java commit. Select **Live monitoring** and enable **Automatic refresh** in the dashboard.

## Limitations

- December 22, 2017 is a provisional observation bound. Complete SZZ label coverage and historical label availability remain unverified.
- Historical rename behavior can differ from the original miner. Merge changes can update the tracked file structure while remaining unscored. Other unsupported changes are recorded explicitly.
- The watcher polls a local or remote-tracking ref and relies on an external Git workflow to update it. A saved database reflects persisted state and cannot establish watcher liveness.
- Scores attach to changes. The dashboard distinguishes unscored files, past scores, and scores for the latest supported change.
