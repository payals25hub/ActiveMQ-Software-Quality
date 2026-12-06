# ActiveMQ preprocessing

**Provisional.** The label-completeness cutoff and historical label availability remain unverified.

The project audit, JSON summary and column inventory informed the pipeline. The raw archive's Git blob matched the official PROMISE release. The publisher documents the SZZ matrix and the upstream connector supplies fixing-commit timestamps. [Dataset](https://github.com/smartshark/promise-challenge/blob/main/dataset.md) · [Archive](https://api.github.com/repos/smartshark/promise-challenge/contents/data/activemq.csv.gz) · [Label code](https://github.com/atrautsch/Gierlappen/blob/e3fb6e0f6daa51c7f8899962409d19d5d3561887/connectors/smartshark.py)

The provisional follow-up bound is 2017-12-22T23:16:14+00:00, the last exported change time. The 180-day window uses fixing-commit dates interpreted as UTC, supported by the audit's 1,846 matching hashes and dates. The 180-day horizon is an analysis choice.

The target is 1 when the commit-file record receives an observed SZZ bug-fix link with a fix timestamp after the change and within 180 days. It is 0 when there is no observed qualifying link. Records with later fixes remain eligible and receive 0 if they have no in-window link. Target 0 does not mean permanently defect-free.

Start from cumulative 70% and 85% commit cuts in UTC order, moving timestamp ties into the later subset. Require train and validation horizon ends strictly before the next preliminary subset begins. The follow-up bound is inclusive.

Retained **26,363** rows and excluded **3,481**.

| Split | Shape | Commits | Positive | Negative | Positive % | Start UTC | End UTC | Last horizon end UTC |
|---|---|---:|---:|---:|---:|---|---|---|
| train | 21,918 × 11 | 3,630 | 996 | 20,922 | 4.5442 | 2005-12-12T17:53:59+00:00 | 2012-07-13T14:10:31+00:00 | 2013-01-09T14:10:31+00:00 |
| validation | 1,986 × 11 | 704 | 173 | 1,813 | 8.711 | 2013-01-09T15:48:15+00:00 | 2014-08-15T18:23:14+00:00 | 2015-02-11T18:23:14+00:00 |
| test | 2,459 × 11 | 795 | 139 | 2,320 | 5.6527 | 2015-02-13T12:01:50+00:00 | 2017-06-24T12:59:45+00:00 | 2017-12-21T12:59:45+00:00 |

## Exclusions

| Split | Boundary gap | Insufficient assumed follow-up | Fully excluded commits |
|---|---:|---:|---:|
| train | 3,063 | 0 | 325 |
| validation | 322 | 0 | 143 |
| test | 0 | 96 | 53 |

Retained 2,327 records whose first observed fix was after day 180. The JSON includes these counts by split, exclusion dates, and preliminary cutoffs.

## Model inputs

Selected la, ld, kamei_nf, kamei_nd, kamei_ns. Training-only checks determine feature usability. All selected values are finite nonnegative integer counts. The CSVs preserve five metadata fields and the target outside the model feature schema. No imputation, scaling or resampling was applied.

See [feature schema](../models/feature_schema.json) and [upstream implementation](https://github.com/atrautsch/Gierlappen/blob/e3fb6e0f6daa51c7f8899962409d19d5d3561887/util/tracking.py).

- induces__*. Retrospective issue/fix outcome matrix. Used only to construct the target.
- fix_bug, kamei_fix. Excluded as requested. Public Gierlappen source assigns both from the commit-message keyword heuristic.
- age, nuc, comm, adev, ddev. Source defines age from the previous tracked date (whole days, zero if none), nuc as tracked changes with exactly one modification, comm as tracked commit count, and adev/ddev as tracked author counts. Export parity depends on traversal, rename lineage, state updates and identity, so these are withheld.
- other history and process features. Exact as-of/source parity was not established.
- static code, PMD and warning metrics. Matching live analyzer extraction was not established.

## Validation and unresolved risks

Validation passed for disjoint commit sets, chronology, the fix-time horizon gaps, allowlisted model inputs, identical schemas and both target classes in every subset.

- The export and upstream sources do not establish an ActiveMQ label-completeness cutoff. The maximum exported change time is an assumed follow-up bound. The maximum observed fixing timestamp and the 2017 feature-row limit do not establish label coverage.
- Fix committer time measures the event time. Issue linkage, classification and SZZ attribution may have been recorded later, and historical label ingestion times are unavailable.
- Target zero describes an absence of observed qualifying links within 180 days. A record can still have a later observed fix or an undetected defect. SZZ can miss or misattribute defects.
- Feature formulas are supported by upstream source. Row-wise parity with a live ActiveMQ checkout and the exact historical tool configuration remain unverified.

Reproduce with `.\.venv\Scripts\python.exe -B ml/preprocess.py --provisional`.
