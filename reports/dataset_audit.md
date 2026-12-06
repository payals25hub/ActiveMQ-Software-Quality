# ActiveMQ dataset audit

The export has **29,844 rows and 5,933 columns**, spanning 2005-12-12 17:53:59+00:00 to 2017-12-22 23:16:14+00:00. It contains 5,650 commits, 6,650 distinct current paths and 3,469 distinct oldest paths.

Rows represent file changes at a commit. The primary audit key is `(commit, file)`. `committer_date` gives commit time, `oldest_name` represents rename lineage, and `change_type` gives the recorded modification type.

Observed change types are {'ModificationType.ADD': 3486, 'ModificationType.MODIFY': 21466, 'ModificationType.DELETE': 1237, 'ModificationType.RENAME': 3186, 'ModificationType.UNKNOWN': 469}.

The published release lists the same filename and documents the observed schema and fix fields. Local archive identity was not compared byte-for-byte with the upstream file. [Dataset documentation](https://github.com/smartshark/promise-challenge/blob/main/dataset.md) · [Release files](https://github.com/smartshark/promise-challenge/tree/main/data)

## Column categories

| Category | Columns |
|---|---:|
| Static source code metrics | 3,509 |
| Process and historical change metrics | 37 |
| Commit metadata | 5 |
| Bug-inducing labels | 2,380 |
| Potential data leakage features | 2 |
| Other or unknown features | 0 |

See [column_inventory.csv](column_inventory.csv) for column-level counts and extraction flags.

## Data quality

- Duplicate header names **0**.
- Duplicate commit file keys **0**.
- Excess commit file rows **0**.
- Rows in duplicate keys **0**.
- Commits with conflicting dates **0**.
- Missing cells **0**.
- Columns with missing **0**.
- All missing columns **0**.
- Infinite cells **0**.
- Columns with infinite **0**.
- Constant raw columns **363**.
- Constant nonmissing columns **363**.

Invalid metadata checks recorded {}.
Missing and infinite counts use explicit CSV tokens. Constant counts use exact raw values.

## Bug-inducing labels

The 2,380 label columns refer to 1,448 Jira issues and 2,266 distinct fixing revisions. The documented bug matrix ties SZZ-attributed file changes to issue, fixing revision and fix date. Example header: `induces__AMQ-6606__d53b8f8d424e3cf51646b215007fc017717edf44__2017-02-21 17:04:00`. [SmartSHARK data description](https://github.com/smartshark/promise-challenge/blob/main/dataset.md)

Positive means at least one documented SZZ link from this file change to a later-observed bug fix. Negative means no observed link in this export. Real defect status remains imperfect because of labeling errors and censoring.

Observed label cell counts are {'positive': 8468, 'negative': 71020252}. The other bug-related fields have value counts {'fix_bug': Counter({'False': 15870, 'True': 13974}), 'kamei_fix': Counter({'False': 15870, 'True': 13974})} and are outside the target.

Fix timestamps range from 2005-12-30 18:09:24+00:00 to 2020-03-04 20:46:00+00:00 under the UTC assumption. 1,846 of 1,846 label headers whose fix hash occurs in the dataset match the recorded committer date. Ordering checks found {'fix_before_change_links': 0, 'fix_equal_change_links': 0, 'rows_with_fix_before_change': 0}.

**Observed target** — 3,934 positive (13.1819%) and 25,910 negative (86.8181%). The negative-to-positive ratio is 6.5862:1.

## Preliminary temporal splits

Sort commits by UTC committer date then SHA. Floor cumulative cutoffs at 70% and 85%. For a conflicting commit date, use the earliest date.

| Split | Commits | Rows | First commit (UTC) | Last commit (UTC) | Observed positives | Positive % |
|---|---:|---:|---|---|---:|---:|
| train | 3,955 | 24,981 | 2005-12-12 17:53:59+00:00 | 2013-01-09 13:53:12+00:00 | 3,180 | 12.7297 |
| validation | 847 | 2,308 | 2013-01-09 15:48:15+00:00 | 2015-02-12 18:00:58+00:00 | 458 | 19.844 |
| test | 848 | 2,555 | 2015-02-13 12:01:50+00:00 | 2017-12-22 23:16:14+00:00 | 296 | 11.5851 |

Availability counts use fixes dated at or after the first commit of a later subset. First-fix counts identify rows with no earlier observed fix. Any-fix counts also include rows with an earlier fix. Link counts count positive matrix cells.

- train first fix at or after validation — 632.
- train any fix at or after validation — 1,023.
- train links at or after validation — 2,146.
- train first fix at or after test — 219.
- train any fix at or after test — 516.
- train links at or after test — 1,003.
- validation first fix at or after test — 181.
- validation any fix at or after test — 242.
- validation links at or after test — 478.

## Live feature candidates

- `la, ld, kamei_la, kamei_ld`. Use git diff --numstat against an explicit parent and handle root commits, renames, deletions, binary files and merge parent policy. Verify whether each field uses file or commit scope and raw or transformed churn.
- `kamei_nf, kamei_nd, kamei_ns, kamei_entropy`. Use changed paths and patch line counts from the same parent diff. Verify file filters, directory and subsystem definitions and entropy normalization.
- `age, nuc, adev, kamei_age, kamei_nuc, kamei_ndev`. Traverse history reachable from the chosen parent with rename and author identity rules. Verify time units, history windows, branch scope and whether the current change contributes.
- `current_LOC_file, parent_LOC_file, delta_LOC_file and Java complexity metrics`. Check out both trees and match the OpenStaticAnalyzer version, Java parsing, file filters, LOC conventions and aggregation. Deleted and added files need the original sentinel rules.
- `sm_current_WD, sm_parent_WD and current_PMD_*`. Run matching PMD rules and OpenStaticAnalyzer integration on both snapshots. Verify warning density denominator and scope. System warnings and clone metrics require project-wide context.

## Leakage and verification limits

- All induces__ columns are retrospective outcomes. Their names encode issue IDs, fix hashes and fix dates.
- fix_bug can depend on issue linking or classification after the commit. kamei_fix may be a commit-message heuristic available immediately, but its implementation and timing were not verified. Both are flagged pending provenance.
- oldest_name is usable only if rename history stops at prediction time. File paths and commit timestamps can encode project era or component identity. Commit SHA is an identifier.
- History metrics need ancestor-only extraction. Export-wide contributor denominators, identity resolution, branch selection and rename canonicalization can use future data.
- Current static and churn metrics assume prediction after the proposed diff is available. Parent selection and analyzer parity were not verified against a live ActiveMQ checkout.
- A fix timestamp is a proxy for earliest possible label availability. Jira classification and SZZ processing may occur later. A row with no observed link may be censored, especially near the export end. The last row or fix date does not establish complete observation coverage.
- The split is descriptive. A point-in-time evaluation needs an observation horizon and as-of label construction at each boundary. Late positives must not be recoded as known negatives.

## Reproduction

Run `.\.venv\Scripts\python.exe -B analyzer/audit_dataset.py` from the workspace root. The script reads the gzip header first, profiles all fields in chunks of 128 records, then retains only key counts and sparse positive label indexes for temporal analysis.
