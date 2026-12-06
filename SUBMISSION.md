# Fresh-install submission guide

The ZIP includes the frozen model, processed CSVs, both SQLite snapshots, evaluation plots, and reports. Run commands from the extracted project root in Windows PowerShell. Use 64-bit Python 3.12.7, Git for Windows, and network access for the initial package installation and optional downloads.

## 1. Install the pinned environment

```powershell
python --version
git --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip check
```

`requirements-lock.txt` records the exact packages installed in the working environment, including transitive dependencies and pip. `requirements.txt` lists the top-level project dependencies.

## 2. Inspect the shipped snapshots

```powershell
.\.venv\Scripts\python.exe -B -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

Open http://127.0.0.1:8501 and use **Historical replay** or **Live monitoring** in the sidebar. The dashboard opens `data/digital_twin.db` and `data/digital_twin_live.db` respectively in read-only mode. The recorded live snapshot comes from the submitted demonstration and retains the identity of that machine's demo checkout. Keep the ZIP as the immutable submission copy.

## 3. Clone ActiveMQ and optionally reproduce the historical replay

Skip the clone command if that path already contains the full official clone. The repository should report `false` for shallow status and resolve the pinned commit as a `commit`.

```powershell
git clone --no-checkout https://github.com/apache/activemq.git repositories/activemq
git -C repositories/activemq rev-parse --is-shallow-repository
git -C repositories/activemq cat-file -t 39caca7cf6593c167f00e89842b16812edbc578f
.\.venv\Scripts\python.exe -B -m digital_twin.replay --repo repositories/activemq --branch main --end 39caca7cf6593c167f00e89842b16812edbc578f --count 40 --db data/digital_twin_reproduced.db
```

Replay writes only to `data/digital_twin_reproduced.db` in this command. The dashboard's Historical replay option stays bound to the shipped snapshot.

## 4. Create an isolated local demo

Create an independent clone and remove its only remote. Start with an unused `repositories/activemq_demo` path.

```powershell
git clone --no-local --no-checkout --origin source repositories/activemq repositories/activemq_demo
$demoRepo = 'repositories/activemq_demo'
git -C $demoRepo -c core.longpaths=true switch -c live-demo 39caca7cf6593c167f00e89842b16812edbc578f
git -C $demoRepo remote remove source
git -C $demoRepo config user.name 'ActiveMQ Local Demo'
git -C $demoRepo config user.email 'activemq-demo@example.invalid'
git -C $demoRepo config commit.gpgsign false
git -C $demoRepo remote -v
```

The remote list should be empty. All commit commands below target the isolated clone.

## 5. Preserve the shipped live snapshot and initialize new state

Use a fresh extraction or working copy of the submission, and stop the dashboard and any watcher in that copy before moving the snapshot. This step preserves the shipped live snapshot in an archive folder and frees the fixed dashboard path for a new database. Leave `data/digital_twin.db` in place.

```powershell
$liveDb = 'data/digital_twin_live.db'
$archivedLiveDb = 'data/archived/digital_twin_live.db'
if (Test-Path -LiteralPath $archivedLiveDb) { throw 'An archived live snapshot already exists. Use a fresh extraction.' }
if (!(Test-Path -LiteralPath $liveDb)) { throw 'The shipped live snapshot is missing.' }
New-Item -ItemType Directory -Path 'data/archived' -Force | Out-Null
Move-Item -LiteralPath $liveDb -Destination $archivedLiveDb -ErrorAction Stop
.\.venv\Scripts\python.exe -B -m watcher.repo_watcher --repo repositories/activemq_demo --branch live-demo --db data/digital_twin_live.db --interval 2
```

The watcher creates the new database, seeds the parent tree, and processes the pinned tip. Wait for the initial synchronization message. Keep the watcher running while using a second terminal to launch the dashboard as in step 2. Select **Live monitoring**, then enable **Automatic refresh**. Before the next commit, the live Overview should display the pinned checkpoint.

## 6. Make and observe the demonstration commit

In a third PowerShell terminal at the extracted project root:

```powershell
$demoRepo = 'repositories/activemq_demo'
$demoFile = 'activemq-broker/src/main/java/org/apache/activemq/broker/region/Queue.java'
$demoPath = (Resolve-Path -LiteralPath (Join-Path $demoRepo $demoFile)).Path
[System.IO.File]::AppendAllText($demoPath, "`n// Local Digital Twin demonstration: track this source comment.`n")
git -C $demoRepo add -- $demoFile
git -C $demoRepo commit -m 'demo: document local Digital Twin synchronization'
git -C $demoRepo rev-parse HEAD
```

The new hash should appear as the live checkpoint after polling and refresh. Search for Queue.java in File Risk Explorer to see the stored feature vector and raw score. Alerts depend on the frozen threshold. The submitted run recorded a score of 0.53948564 and no alert. Stop both services with Ctrl+C when finished. To begin again while retaining the completed run, use a fresh extraction.

## 7. Run checks and optionally restore the raw dataset

The automated suite uses isolated temporary Git fixtures. The live snapshot test uses the supplied or recreated demo database when Queue.java history is available.

```powershell
New-Item -ItemType Directory -Path '.venv/tmp' -Force | Out-Null
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

The original compressed dataset belongs at `data/raw/activemq.csv.gz`. It is optional for running the supplied model, dashboard, replay, and live demo. Download it from the [official SmartSHARK PROMISE Challenge data release](https://github.com/smartshark/promise-challenge/tree/main/data) for raw-data work.

```powershell
New-Item -ItemType Directory -Path data/raw -Force | Out-Null
Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/smartshark/promise-challenge/main/data/activemq.csv.gz' -OutFile data/raw/activemq.csv.gz
Get-FileHash -Algorithm SHA256 data/raw/activemq.csv.gz
```

Expected SHA-256: `37d2635b7f6e9ccec8ffe80e2b3d8755ab3c7be148a732c260e343b4969e3fce`. Keep the dataset compressed.
