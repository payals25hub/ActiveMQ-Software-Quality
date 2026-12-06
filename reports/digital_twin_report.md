# Stage 6 digital twin report

## ActiveMQ historical replay

This run was a historical replay of the Apache ActiveMQ `main` first-parent chain. Live polling was exercised against isolated Git fixtures.

Replayed **40 commits** from `489cdc624cb537092779f4167fadfd66242dc78f` (2017-10-18T18:54:26+00:00) through `39caca7cf6593c167f00e89842b16812edbc578f` (2017-12-22T23:16:14+00:00). Parent-tree baseline `b3f41cb44bdc5fe11b20f5f1a9fb07fb03b63239`. Initial replay completed in 8.58 seconds. Re-running the same window synchronized zero new commits.

| Outcome | Count |
|---|---:|
| Processed commits | 40 |
| Tracked paths | 5,428 |
| Active files | 5,425 |
| Active scored files | 42 |
| File changes | 85 |
| Predictions | 68 |
| Alerts | 17 |
| Unsupported commits | 1 |
| Unsupported files | 17 |
| Unresolved sync events | 0 |

Tracked paths include retired rename sources and deleted paths. The parent-tree snapshot seeded files without inferred risk. Latest unsupported changes clear the active score while retaining earlier observations in history.

| Unsupported reason | Commit records | File records |
|---|---:|---:|
| merge_unsupported | 1 | 8 |
| outside_java_scope | 0 | 9 |

## Example last-change risk history

`activemq-broker/src/main/java/org/apache/activemq/broker/region/Queue.java`

| Revision | Git committer time (UTC) | Raw score | Alert |
|---|---|---:|---|
| 6da08b245e8b | 2017-10-25T13:53:20+00:00 | 0.692555 | No |
| 8e576be1d971 | 2017-10-26T10:36:03+00:00 | 0.638579 | No |
| 2ea5d1420bbb | 2017-10-27T10:40:06+00:00 | 0.848263 | Yes |
| 03b19b9da4d5 | 2017-11-01T11:26:36+00:00 | 0.704926 | No |
| b29ccf348803 | 2017-11-02T16:04:30+00:00 | 0.857467 | Yes |

The frozen threshold was **0.76780345**. Each score is the raw, uncalibrated model output for the corresponding change. A score stays associated with its recorded change until a new change is processed. It is not a continuously measured probability of a current defect. An unseen or unsupported score is SQL NULL. Alerts are stored per flagged change, including historical replay changes, and are not sent externally.

## SQLite schema

| Table or view | Purpose |
|---|---|
| `twin` | One repository identity, origin, selected ref, mode, model hash, threshold, baseline and checkpoint with synchronization time. |
| `commits` | Unique revision, first parent, Git time and synchronization time. |
| `changes` | Unique revision and path, change type, rename source, feature JSON, raw score and threshold flag. |
| `files` | Current structural status, latest change and score references, and rename destination when retired. |
| `risk_history` | Scored change records with Git and synchronization times. |
| `alerts` | Unique flagged revision and path with alert creation time. |
| `unsupported` | Commit-level or file-level reason and detail. Empty path denotes a commit-level record. |
| `sync_events` | Persistent failures, observed checkpoint, requested target, attempts and resolution time. |

A commit and its file updates, history, alerts and checkpoint are written in one SQLite transaction. An unexpected extraction, scoring or write failure holds the checkpoint for retry. Renames retire the old path while preserving its history. Deleted paths are retired and no longer carry an active score.

## Tests and integrity

**12 automated tests passed in 18.21 seconds**. Nine Digital Twin tests covered persistence, duplicate prevention, risk history, alerts, restart recovery, database rollback, renames, deletion, unsupported cases, multiple incoming commits, merges and branch identity. Three existing extractor rule tests also passed.

An initial test run hit a transient Windows fixture-directory handle during cleanup. The test cleanup now retries transient permission errors, and the final suite passed. SQLite integrity, foreign keys, first-parent checkpoint continuity and alert thresholds were verified. Frozen model, raw archive and processed split hashes matched their recorded values. The Apache clone's HEAD was verified against the Stage 5 commit.

## Commands

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B -m digital_twin.replay --branch main --end 39caca7cf6593c167f00e89842b16812edbc578f --count 40
.\.venv\Scripts\python.exe -B -m watcher.repo_watcher --branch main --interval 5 --db data/digital_twin_live.db
```

Live polling reads a pinned local branch or an explicit `refs/remotes/...` ref. The local Git ref must be updated by the normal Git workflow. The watcher performs no fetch. An empty live database seeds the prior tree and processes the tip by default. Use `--start` to include older commits and `--once` to poll a single time. Ctrl+C stops between commits. Use a different database for another branch or operating mode. Branch checkout changes do not redirect the watcher. Ref rewrites or rewinds that stop extending the checkpoint are logged and block advancement.

## Remaining limitations

- The twin tracks branch snapshots on the first-parent chain. Side commits enter the snapshot through the merge tree delta. Merge file changes are recorded as unsupported, with no merge feature vectors or scores.
- Scoring is restricted to Java changes in the training domain. Non-Java changes, binary Java patches and gitlinks are tracked structurally when available. A structural-versus-feature diff disagreement blocks synchronization.
- The Stage 5 historical rename discrepancy remains unresolved. December 22, 2017 is still a provisional label observation bound. SZZ label completeness and general live feature parity remain unverified.
