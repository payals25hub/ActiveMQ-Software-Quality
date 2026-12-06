# ActiveMQ model training and evaluation

**Selected model:** HistGradientBoosting (leaves=7). The frozen threshold is 0.76780345. Training took 3.31 seconds.

Whether the commit-file record receives an observed SZZ bug-fix link within 180 days. No observed qualifying link within 180 days. Later fixes and undetected defects are possible.

Predictors are la, ld, kamei_nf, kamei_nd, kamei_ns. All fits used the original training rows. StandardScaler was fitted only for logistic regression. The bounded search used two settings per non-dummy model family and selected by validation average precision. No resampling was applied. The test set was read after model and threshold freeze.

## Validation model comparison

| Model | Average precision | ROC-AUC | Fit seconds |
|---|---:|---:|---:|
| HistGradientBoosting (leaves=7) | 0.260502 | 0.755537 | 0.433 |
| Random Forest (depth=6) | 0.257610 | 0.751812 | 0.856 |
| HistGradientBoosting (leaves=15) | 0.254689 | 0.757618 | 0.469 |
| Random Forest (depth=12) | 0.238811 | 0.741880 | 0.954 |
| Logistic (C=0.1) | 0.148532 | 0.685955 | 0.030 |
| Logistic (C=1) | 0.148083 | 0.686006 | 0.024 |
| Dummy (prior) | 0.087110 | 0.500000 | 0.041 |

## Validation threshold tradeoff

Validation F1 was maximized over all distinct scores. An exact tie takes the highest threshold.

| Threshold | Precision | Recall | F1 | Predicted positives |
|---:|---:|---:|---:|---:|
| 0.76780345 | 0.267797 | 0.456647 | 0.337607 | 295 |
| 0.50000000 | 0.121795 | 0.878613 | 0.213934 | 1,248 |

## Held-out test results

| Metric | Selected, frozen threshold | Selected, 0.5 | Dummy prior, 0.5 |
|---|---:|---:|---:|
| accuracy | 0.867426 | 0.479463 | 0.943473 |
| precision | 0.191419 | 0.092209 | 0.000000 |
| recall | 0.417266 | 0.928058 | 0.000000 |
| f1 | 0.262443 | 0.167750 | 0.000000 |
| f2 | 0.337602 | 0.329923 | 0.000000 |
| roc_auc | 0.795201 | 0.795201 | 0.500000 |
| average_precision | 0.209758 | 0.209758 | 0.056527 |
| balanced_accuracy | 0.655831 | 0.690322 | 0.500000 |
| mcc | 0.218973 | 0.177504 | 0.000000 |
| confusion_matrix | [[2075, 245], [81, 58]] | [[1050, 1270], [10, 129]] | [[2320, 0], [139, 0]] |

Confusion matrix rows represent actual classes and columns represent predicted classes, both ordered 0, 1.
Average precision summarizes the precision–recall curve using recall-weighted precision.

Raw predict_proba scores from class-weighted candidates are uncalibrated. The dummy score is the empirical training class prior.

Permutation importance measures the change in test average precision after ten seeded shuffles per feature. Correlated features can share signal. The results describe the frozen model.

## Verification and limitations

- **Provisional observation bound:** 2017-12-22T23:16:14+00:00.
- The saved model reproduced the validation scores exactly. Split maturity, chronological ordering and commit separation were checked. The model received only the five allowlisted predictors.
- The export and upstream sources do not establish an ActiveMQ label-completeness cutoff. The maximum exported change time is an assumed follow-up bound. The maximum observed fixing timestamp and the 2017 feature-row limit do not establish label coverage.
- Fix committer time measures the event time. Issue linkage, classification and SZZ attribution may have been recorded later, and historical label ingestion times are unavailable.
- Target zero describes an absence of observed qualifying links within 180 days. A record can still have a later observed fix or an undetected defect. SZZ can miss or misattribute defects.
- Feature formulas are supported by upstream source. Row-wise parity with a live ActiveMQ checkout and the exact historical tool configuration remain unverified.
