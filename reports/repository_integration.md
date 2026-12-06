# ActiveMQ Git integration and feature parity

Origin is `https://github.com/apache/activemq.git`. HEAD is `bb147a7a22cdb53d5cb3446adc60161d47120a01`. Shallow clone status is `false`. Reachable commit count across all refs is 16593. Training commit hashes reachable from cloned refs: 3630/3630 (100.00%). [Apache ActiveMQ](https://github.com/apache/activemq)

The clone uses no working-tree checkout. Git feature extraction reads commit objects and patches.

## Extraction contract

The five model inputs are checked against the frozen feature schema. File-level la and ld count patch lines with the original PyDriller prefix rules. Commit-level nf counts all modification entries; nd counts distinct immediate directory names; ns counts distinct full parent paths. Commit scope includes non-Java paths. Additions and renames use the new path, deletions use the old path, and root commits use the empty-tree patch. A rename selected through the old path is not treated as an addition or an alias. [Gierlappen](https://github.com/atrautsch/Gierlappen/blob/e3fb6e0f6daa51c7f8899962409d19d5d3561887/util/tracking.py) · [PyDriller 1.15.4](https://github.com/ishepard/pydriller/blob/1.15.4/pydriller/domain/commit.py)

A requested binary patch or gitlink has no supported file churn. Those entries still count toward commit scope for other files. Merges are rejected because the upstream PyDriller version returns an empty modification list for merges. Invalid or missing paths are explicit failures.

## Training-only parity

Seed 42, up to eight records per UTC year and dataset change type, with a seeded fill if needed. Sample covers 134 commits and change types {'ADD': 64, 'DELETE': 49, 'MODIFY': 64, 'RENAME': 42}. Root records in sample: 4.

- Commit lookup: 219/219 (100.00%).
- File lookup: 212/219 (96.80%) of all sampled records; 212/219 (96.80%) among resolved commits.
- Extractable vectors: 212/219 (96.80%).
- Exact vectors: 208/219 (94.98%) of all records; 208/212 (98.11%) among extractable records.
- Outcome counts: {'match': 208, 'file_not_found': 7, 'mismatch': 4}.

| Feature | Exact matches / sample | Exact matches / extractable |
|---|---:|---:|
| la | 208/219 (94.98%) | 208/212 (98.11%) |
| ld | 208/219 (94.98%) | 208/212 (98.11%) |
| kamei_nf | 208/219 (94.98%) | 208/212 (98.11%) |
| kamei_nd | 212/219 (96.80%) | 212/212 (100.00%) |
| kamei_ns | 208/219 (94.98%) | 208/212 (98.11%) |

## Representative discrepancies

- `d29ca2a71b7f` `activemq-core/src/main/java/org/activemq/broker/CompositeDestinationBroker.java`. 'activemq-core/src/main/java/org/activemq/broker/CompositeDestinationBroker.java' is absent from the commit patch.
- `d29ca2a71b7f` `activemq-core/src/main/java/org/activemq/command/MessageAck.java`. 'activemq-core/src/main/java/org/activemq/command/MessageAck.java' is absent from the commit patch.
- `d29ca2a71b7f` `activemq-core/src/main/java/org/activemq/openwire/v1/DataResponseMarshaller.java`. 'activemq-core/src/main/java/org/activemq/openwire/v1/DataResponseMarshaller.java' is absent from the commit patch.
- `d29ca2a71b7f` `activemq-core/src/main/java/org/apache/activemq/broker/BrokerService.java`. file patch churn differs; commit modification/path scope differs; Git and dataset change classifications differ la 912 vs 34, ld 0 vs 34, kamei_nf 1458 vs 771, kamei_ns 182 vs 97
- `d29ca2a71b7f` `activemq-core/src/main/java/org/apache/activemq/broker/jmx/NetworkConnectorViewMBean.java`. file patch churn differs; commit modification/path scope differs; Git and dataset change classifications differ la 23 vs 2, ld 0 vs 2, kamei_nf 1458 vs 771, kamei_ns 182 vs 97
- `d29ca2a71b7f` `activemq-core/src/main/java/org/apache/activemq/openwire/v1/ConsumerInfoMarshaller.java`. file patch churn differs; commit modification/path scope differs; Git and dataset change classifications differ la 145 vs 7, ld 0 vs 7, kamei_nf 1458 vs 771, kamei_ns 182 vs 97
- `d29ca2a71b7f` `activemq-core/src/main/java/org/apache/activemq/openwire/v1/MessageDispatchMarshaller.java`. file patch churn differs; commit modification/path scope differs; Git and dataset change classifications differ la 107 vs 6, ld 0 vs 6, kamei_nf 1458 vs 771, kamei_ns 182 vs 97
The detail identifies the observed discrepancy. Exact historical Git settings and miner revisions remain unverified.
- `d29ca2a71b7f` has 771 patch entries with normal rename detection and 1494 with detection disabled. The sampled export expects 1458. 7 missing paths are old sides of Git-detected renames. This supports rename handling as a cause without establishing the original miner settings.

## Frozen-model smoke test

An exact-match training record was scored with the saved threshold.

```json
{
  "commit": "40a7d3b6ac35d2ecb34e85fc3403d2e48e33874e",
  "file": "activemq-core/src/main/java/org/activemq/broker/region/Subscription.java",
  "features": {
    "la": 92,
    "ld": 0,
    "kamei_nf": 1565,
    "kamei_nd": 146,
    "kamei_ns": 262
  },
  "raw_uncalibrated_score": 0.08469978505731712,
  "threshold": 0.7678034540918308,
  "risk_flag": false
}
```

The score is raw and uncalibrated. Feature parity evidence does not establish complete defect-label coverage. The observation bound remains provisional.

Audit and smoke-test runtime: 63.97 seconds.

Run `.\.venv\Scripts\python.exe -B tests/test_feature_parity.py`.
