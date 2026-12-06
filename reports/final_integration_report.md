# Final integration report

## Dashboard corrections

The File Risk Explorer shows an information box only for a nonempty textual unsupported reason. Missing score values stay unavailable. The confusion matrix uses categorical axis labels ?No observed link? and ?Observed link.?

## Isolated live demonstration

The local clone at `repositories/activemq_demo` was created from the verified Apache ActiveMQ clone with independent Git objects. The demonstration branch is `live-demo` and has no remotes. The original Apache checkout was used as a read-only source. The watcher used `data/digital_twin_live.db`.

Before checkpoint: `39caca7cf6593c167f00e89842b16812edbc578f`, synchronized at 2026-12-06T12:37:23.486+00:00 UTC.

After checkpoint: `f2d8a3614d448f12e53718bc3d9f7e0bcc028901`, synchronized at 2026-12-06T12:39:43.357+00:00 UTC.

| Dashboard metric | Before | After |
|---|---:|---:|
| Processed commits | 1 | 2 |
| Active tracked files | 5,425 | 5,425 |
| Scored latest changes | 1 | 2 |
| Total predictions | 1 | 2 |
| Risk alerts | 0 | 0 |
| Unsupported file changes | 0 | 0 |
| Unsupported commits | 0 | 0 |
| Synchronization failures | 0 | 0 |

The new commit appended one source comment to `activemq-broker/src/main/java/org/apache/activemq/broker/region/Queue.java`. Its extracted features were `{"la": 2, "ld": 0, "kamei_nf": 1, "kamei_nd": 1, "kamei_ns": 1}`.

The raw, uncalibrated model score was **0.53948564**. The saved threshold was **0.76780345**, so the risk flag was false and the commit generated **0 alerts**.

The watcher was already running when Git created the commit. From the start of the edit, the watcher advanced the SQLite checkpoint in **1.25 s** and Chrome displayed the new checkpoint and counters after **5.08 s**, using the dashboard's five-second automatic refresh without reloading the browser. The same commit and its single file change appeared once. Counts stayed unchanged through another 4.5 s of watcher polling.

## Verification and limitations

- **21 automated tests passed in 26.64 seconds**, including the live SQLite checkpoint and Queue.java score checks, the missing-information-box regression, the categorical confusion matrix and the existing Twin suite.
- Both SQLite integrity checks and threshold-to-alert consistency passed. The historical replay SQLite file, raw dataset, frozen model and processed dataset checksums matched their reference values. The model metadata checksum matched across the demo. The original Apache clone HEAD was unchanged.
- Initial browser automation retries corrected page-load and collapsed-sidebar handling before making the commit. The complete live chain then passed. Git reported its normal Windows line-ending notice; the extracted patch contained two added lines and zero deletions.
- This was a local branch demonstration. The watcher and browser were stopped after verification. Historical rename parity, unsupported merge scoring and provisional SZZ coverage remain project limitations.

## PowerShell demonstration commands

Run from the project root. Start the watcher and dashboard in separate terminals. In the sidebar, select **Live monitoring** and enable **Automatic refresh**.

### Start the watcher

```powershell
$demoRepo = 'repositories/activemq_demo'
$demoBranch = git -C $demoRepo branch --show-current
.\.venv\Scripts\python.exe -B -m watcher.repo_watcher --repo $demoRepo --branch $demoBranch --db data/digital_twin_live.db --interval 2
```

### Start the dashboard

```powershell
.\.venv\Scripts\python.exe -B -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

### Make another local demonstration commit

```powershell
$demoRepo = 'repositories/activemq_demo'
$demoFile = 'activemq-broker/src/main/java/org/apache/activemq/broker/region/Queue.java'
$demoPath = (Resolve-Path -LiteralPath (Join-Path $demoRepo $demoFile)).Path
[System.IO.File]::AppendAllText($demoPath, "`n// Local Digital Twin demonstration: track this source comment.`n")
git -C $demoRepo add -- $demoFile
git -C $demoRepo commit -m "demo: document local Digital Twin synchronization"
```

### Safely reset the demonstration

Stop the watcher and dashboard first. This keeps the existing branch and archives the live database. The next watcher run initializes the fresh branch at the same historical checkpoint.

```powershell
$demoRepo = 'repositories/activemq_demo'
$demoStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
if (git -C $demoRepo status --porcelain) { throw 'Commit or save demo edits before resetting.' }
git -C $demoRepo switch -c "live-demo-$demoStamp" 39caca7cf6593c167f00e89842b16812edbc578f
if ($LASTEXITCODE -ne 0) { throw 'Could not create the fresh demonstration branch.' }
if (Test-Path -LiteralPath 'data/digital_twin_live.db') {
    Rename-Item -LiteralPath "data/digital_twin_live.db" -NewName "digital_twin_live-$demoStamp.db"
}
```
