# User guide

The path is an Euler `fake` test, then real HFSS on CHTC, then the report back on Euler.

Euler is where the group develops, runs `FAKE` tests, and analyzes returned runs. CHTC is where the teammate with HFSS runs the real smoke test and the official benchmark. `--cluster` records that site in the run directory. It does not send an Euler job to CHTC. The scheduler on the machine you are logged in to still submits the job.

HFSS computes the electric field. Python passes each slot width, collects the result, and draws the comparison. The scheduler controls how many designs run at the same time.

Speedup and throughput use the time from the first job start to the last job end. That interval can still include waiting between jobs. The time from submission to the last job end is reported separately and is not used for speedup or throughput. A run that is missing, failed, or short of timestamps stays `not_computable`.

`python3 scripts/sweep.py --help` lists `demo`, `smoke`, `benchmark`, and `report`. The commands below use those same flags.

## Euler fake test

**Where.** The Euler login node, from the repository root. SSH there from your own computer first. The job then runs on an Euler compute node. This works from macOS, Linux, or Windows. On Windows, use `ssh` in PowerShell or the SSH client from the course instructions.

**Before you start.**

1. SSH to `euler.engr.wisc.edu`. Use the course alias if your account already has one.
2. Use the same revision the rest of the group is using.
3. See which partitions your account can use. `instruction` is an example for a course account. Run `sinfo` and use the partition it shows for you.

   ```bash
   sinfo
   python3 --version
   ```

4. The login node and the compute node both need Python 3.11 or newer. If `python3` is older, the command stops and names the interpreter. Load the Python module the account actually provides, or use a virtualenv built on Euler, and pass that same choice as `--python-module` or `--venv`. Leave `--hfss-module` off this test.

**Dry run.** This prints the plan. It does not submit a job and does not create a run directory. Replace `instruction`, `00:30:00`, or `2G` when `sinfo` or the account asks for something else.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G --dry-run
```

Success here is a plan: `mode=fake`, `designs=1`, `caps=1`, `cluster=euler`, `scheduler=slurm`, the partition, time, and memory you typed, and `submitted=no`.

**Smoke test.** Same command, without `--dry-run`.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

Omitting `--cluster` on a `fake` command still records `euler`.

**Success.** The command waits until the job leaves the queue, then prints `complete=yes`, `data_label=FAKE`, and `RUN_DIR=` with the new directory. `sweep.csv` in that directory has one row for 0.5 mm with status `FAKE`. `collection.json` says the run is complete.

**Failure.** The command prints `STOPPED=1` and `complete=no`, and it names the log to open.

| What failed | Where to look |
| --- | --- |
| `sbatch` is missing | You are not on a Slurm login node. SSH to Euler and run the command there. |
| Python is older than 3.11 | The message names the interpreter. Fix the login node, then pass `--python-module` or `--venv` for the compute node. |
| The job wrote no result | `jobs/0001/log.txt` and `collection.json` inside the run directory |
| Slurm rejected the job, or the compute node failed | `slurm/logs/sweep_JOBID_1.out` |

A failed fake smoke test stops there. It does not start an HFSS run.

After this one-width test passes, the same flags can run the eight-width placeholder campaign. The next cap starts only after the previous one is complete.

```bash
python3 scripts/sweep.py benchmark --mode fake --caps 1 2 4 --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

**Success.** Each cap prints `complete=yes` and `data_label=FAKE`. The last lines say `campaign_complete=yes`.

## CHTC real HFSS

Run this after the Euler fake smoke test has succeeded. A missing config, a crashed adapter, or a bad field value stays `ERROR`. The workflow keeps that error and does not substitute placeholder fields.

The CHTC scheduler is still unconfirmed. Ask the lab, and send back one successful submit example: the scheduler name, the command or submit file, and the run directory it produced. These settings are also still open: the partition or queue, the time limit, the memory, the compute-node Python, and the HFSS software name. This repository does not assume any of those names.

Until that example exists, use [If the lab uses Slurm](#if-the-lab-uses-slurm) when the lab uses Slurm. Use [If the lab uses HTCondor or another scheduler](#if-the-lab-uses-htcondor-or-another-scheduler) when it does not.

`smoke` and `benchmark` reject `--mode hfss` when `--cluster` is omitted or names Euler. They stop before creating a run directory and before submitting. `prepare_run.py` and `submit_sweep.sh` still accept the cluster you pass. They still submit only on the machine where you run them.

### Connect the adapter

**Where.** The machine that has the model and the license, from the repository root.

```bash
cp simulations/hfss_adapter_template.py simulations/lab_hfss.py
cp simulations/hfss_config.example.json simulations/hfss_config.json
```

Edit `simulations/lab_hfss.py` and fill every `TODO(lab)` marker:

- runner: the HFSS or PyAEDT call
- model: open `settings["model"]` as the read-only source project
- design: activate `settings["design"]`
- setup: solve `settings["setup"]`
- output fields: return `mean_E_V_per_m` and `max_E_V_per_m`

Each parallel job gets its own directory in `settings["work_dir"]`, which is `jobs/NNNN/work` inside that run. Copy the project into that directory and solve the copy. Leave the shared `.aedt` untouched. `work_dir` is not a key in the JSON config. The batch runner adds it for that job only.

Point `simulations/hfss_config.json` at `simulations/lab_hfss.py:run_slot` and replace the model, design, and setup values. Leave `simulations/lab_hfss.py` and `simulations/hfss_config.json` uncommitted.

### If the lab uses Slurm

**Where.** A CHTC login node, from the repository root. Run these commands there.

**Values to replace.** `LAB_PARTITION`, the time, and the memory below are stand-ins. Put in the partition, time limit, and memory the lab confirms, and keep that same trio for every later cap. `instruction` belongs to the Euler `fake` example. Add `--python-module` or `--hfss-module` only after the lab names them. The smoke test uses the default slot, 0.5 mm.

**Smoke test.** Look at the plan first. `--dry-run` does not submit and does not create a run directory.

```bash
python3 scripts/sweep.py smoke --mode hfss --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G --config simulations/hfss_config.json --dry-run
```

When the plan shows `cluster=chtc`, `submitted=no`, and `slot_width_mm=0.5`, run it:

```bash
python3 scripts/sweep.py smoke --mode hfss --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G --config simulations/hfss_config.json
```

**Success.** The command prints `complete=yes`, `data_label=HFSS`, and `RUN_DIR=`. The one result row has status `OK`, a positive mean field, and a max field. The manifest records `cluster` as `chtc`.

**Benchmark.** Use the same partition, time, memory, list, and config. Run caps 1, then 2, then 4. The command submits the next cap only after the previous run is complete. Compare 1 and 2 when the license covers two solves: change `--caps 1 2 4` to `--caps 1 2`.

```bash
python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 --cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G --config simulations/hfss_config.json --dry-run
python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 --cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G --config simulations/hfss_config.json
```

**Success.** Each cap prints `complete=yes`. The last lines say `campaign_complete=yes` and give a `report` command. Keep every printed `RUN_DIR`. The handoff is the whole directory, including `manifest.json`, `collection.json`, and every `jobs/NNNN/` directory.

**Failure.** The row stays `ERROR`. The command prints `STOPPED=1` and does not start a `fake` run. Open the `reason:` lines, `jobs/0001/log.txt`, `collection.json`, and `slurm/logs/sweep_JOBID_1.out`. A missing config prints `refusing to fall back to fake results`. Keep the finished caps. Leave the failed run directory as it is.

### If the lab uses HTCondor or another scheduler

**Where.** The CHTC login environment the lab already uses. Do this when that environment is HTCondor or another scheduler. Prepare the run directory here, submit with the lab's own command, then collect.

**Values to replace.** In the block below, replace `htcondor` if the lab uses another scheduler name. Replace `LAB_QUEUE`, `01:00:00`, and `8G` with the queue, time, and memory the lab confirms. Keep those values for every cap.

**Smoke test.** One task, one 0.5 mm width:

```bash
SMOKE_LIST="$HOME/chtc-smoke-widths.csv"
printf '%s\n' slot_width_mm 0.5 > "$SMOKE_LIST"
python3 scripts/prepare_run.py \
  --run-id chtc-smoke \
  --mode hfss \
  --config simulations/hfss_config.json \
  --concurrency 1 \
  --list "$SMOKE_LIST" \
  --cluster chtc \
  --scheduler htcondor \
  --partition LAB_QUEUE \
  --time 01:00:00 \
  --mem 8G
```

`prepare_run.py` prints `RUN_DIR=` and `TASKS=`. For this smoke test, `TASKS=1`. Copy the printed directory into `RUN_DIR`, then submit that one task with the lab's scheduler and collect it. The task command is:

```bash
RUN_DIR=runs/chtc-smoke
python3 scripts/run_job.py --run "$RUN_DIR" --task 1
python3 scripts/collect.py --run "$RUN_DIR"
```

Task N runs design N. Each task already has its own `jobs/NNNN/work` directory. You keep the concurrency cap, because this path does not ask Slurm to do it.

**Success.** `collect.py` exits 0 and `collection.json` says the run is complete. The result row has status `OK`. The manifest records `cluster` as `chtc`.

**Benchmark.** Repeat the prepare, lab submit, and collect steps once per cap. Use the same cluster, scheduler, queue, time, memory, eight-width list, and config. Change only `--concurrency` and `--run-id`. The order is concurrency 1, then 2, then 4. Stop after 2 when the license covers only two. Start the next cap only after `collect.py` exits 0 for the current one.

```bash
python3 scripts/prepare_run.py \
  --run-id chtc-c1 \
  --mode hfss \
  --config simulations/hfss_config.json \
  --concurrency 1 \
  --list simulations/slot_widths.csv \
  --cluster chtc \
  --scheduler htcondor \
  --partition LAB_QUEUE \
  --time 04:00:00 \
  --mem 8G
```

Use `--run-id chtc-c2` with `--concurrency 2`, then `--run-id chtc-c4` with `--concurrency 4`. For each run, submit only as many tasks as `TASKS=` printed, with at most that concurrency running at once:

```bash
RUN_DIR=runs/chtc-c1
python3 scripts/run_job.py --run "$RUN_DIR" --task 1
python3 scripts/collect.py --run "$RUN_DIR"
```

**Success.** Every cap's `collection.json` says complete. Hand back each whole `runs/chtc-c1`, `runs/chtc-c2`, and `runs/chtc-c4` directory. Include `runs/chtc-c4` only when that cap ran.

**Failure.** `collect.py` exits 2 and still writes `sweep.csv`. Read `collection.json` and `jobs/NNNN/log.txt`. Leave the directory as it is.

## Report on Euler

**Where.** Euler, from the repository root, after each complete CHTC `runs/RUN_ID/` tree is there. Matplotlib is required. HFSS is not.

**Install.** Python 3.11 or newer, plus matplotlib from `requirements-analysis.txt`.

When `python3` is already new enough:

```bash
python3 -m pip install -r requirements-analysis.txt
```

When you created `.venv` with `sh scripts/bootstrap_venv.sh`, keep using that interpreter. The bootstrap installs the analysis requirements. Install them again with the same interpreter if this environment does not have matplotlib yet:

```bash
.venv/bin/python -m pip install -r requirements-analysis.txt
```

**Values to replace.** Set `RUN_C1`, `RUN_C2`, and `RUN_C4` to the run directories you copied back. Drop `RUN_C4` when the license covered two solves.

With system `python3`:

```bash
RUN_C1=runs/chtc-c1
RUN_C2=runs/chtc-c2
RUN_C4=runs/chtc-c4
python3 scripts/sweep.py report --output analysis/chtc "$RUN_C1" "$RUN_C2" "$RUN_C4"
```

With the virtualenv from the bootstrap script, change only the interpreter:

```bash
RUN_C1=runs/chtc-c1
RUN_C2=runs/chtc-c2
RUN_C4=runs/chtc-c4
.venv/bin/python scripts/sweep.py report --output analysis/chtc "$RUN_C1" "$RUN_C2" "$RUN_C4"
```

**Success.** The command prints `TABLE=`, `CHART=`, and `EXCLUDED=none` when every run belongs in the comparison. It prints one `ENVIRONMENT` line per run with the recorded cluster, scheduler, partition, time limit, and memory. `comparison.csv` has batch duration, both clocks, speedup, and throughput. The chart uses the first-start-to-last-end clock for speedup and throughput, and it shows the submit-to-last-end duration separately.

**Runs left out.** An excluded run is printed as `EXCLUDED=` and written to `excluded.csv`. A local demo, an Euler `fake` run, and a CHTC run stay in separate groups. More than one group prints `GROUPS=` greater than 1. A missing job, a failed job, or a missing timestamp stays `not_computable`.

One official comparison uses one cluster, one design list, one simulation config, one timing source, and the same per-job resources. The login-node hostname is stored for the audit and is not part of that comparison.

**Failure.** A missing directory or a broken `manifest.json` is named in the error. A missing matplotlib install tells you to install `requirements-analysis.txt`.

## Local demo

**Where.** Your own macOS or Linux computer, from the repository root. These times stay on this computer. On Windows, use WSL for this demo, or skip it and use the Euler smoke test.

**Install.** Python 3.11 or newer, plus matplotlib.

Create `.venv` when you want the project toolchain as well. Later commands in this section use `.venv/bin/python`:

```bash
sh scripts/bootstrap_venv.sh
.venv/bin/python scripts/sweep.py demo
```

When `python3` is already 3.11 or newer and you are not using `.venv`, install matplotlib for that interpreter and keep using it:

```bash
python3 -m pip install -r requirements-analysis.txt
python3 scripts/sweep.py demo
```

**Success.** The command prints three `RUN_DIR=` lines, `data_label=FAKE`, then `TABLE=` and `CHART=`. The chart title and badge say `FAKE`. The eight widths match `results/fake_sweep.csv`. Running it again creates new directories and leaves the old ones in place.

**Report.** Use the same interpreter. Set the three variables to the `RUN_DIR=` lines the demo just printed.

```bash
RUN_C1=runs/demo-c1
RUN_C2=runs/demo-c2
RUN_C4=runs/demo-c4
.venv/bin/python scripts/sweep.py report --output analysis/demo "$RUN_C1" "$RUN_C2" "$RUN_C4"
```

If you installed with `python3 -m pip` instead of the bootstrap script, run the report with `python3`:

```bash
RUN_C1=runs/demo-c1
RUN_C2=runs/demo-c2
RUN_C4=runs/demo-c4
python3 scripts/sweep.py report --output analysis/demo "$RUN_C1" "$RUN_C2" "$RUN_C4"
```

**Success.** `TABLE=` and `CHART=` are printed, and the chart is labeled `FAKE`.

**Failure.** A missing matplotlib install names `requirements-analysis.txt` and creates no run directory. An incomplete cap prints `STOPPED=1` and points at `collection.json` and the job log.

## Low-level commands

`python3 scripts/sweep.py` is the command to use. These scripts remain for debugging and for a lab submit file. If the local demo created `.venv`, run the Python commands in this section with `.venv/bin/python` instead of `python3`.

### Local batch

**Where.** Your own computer, from the repository root, with the same Python you used for the local demo.

```bash
python3 scripts/run_one.py 0.5
python3 scripts/run_one.py --list simulations/slot_widths.csv
python3 scripts/run_sweep.py --mode fake --concurrency 1 --run-id mac-fake-c1 --list simulations/slot_widths.csv
python3 scripts/run_sweep.py --mode fake --concurrency 2 --run-id mac-fake-c2 --list simulations/slot_widths.csv
python3 scripts/run_sweep.py --mode fake --concurrency 4 --run-id mac-fake-c4 --list simulations/slot_widths.csv
python3 scripts/analyze_runs.py --runs runs/mac-fake-c1 runs/mac-fake-c2 runs/mac-fake-c4 --output analysis/mac-fake
```

Open `analysis/mac-fake/comparison.png` and `analysis/mac-fake/comparison.csv`. The rows are placeholder fields. `python3 scripts/run_one.py --list` rewrites `results/fake_sweep.csv`. `python3 scripts/collect.py` still reads `results/parts/` for that older layout.

### One cluster cap

**Where.** The login node of the cluster that should run the cap. `bash slurm/submit_sweep.sh` submits one cap and returns. It does not wait for that cap, and it does not choose a partition, time, or memory.

**Values to replace.** For a real HFSS cap, run it from CHTC and pass `--cluster chtc`. Replace `LAB_PARTITION`, the time, and the memory with the lab values. On Euler, a `fake` cap uses `--cluster euler` and the partition you confirmed with `sinfo`.

```bash
bash slurm/submit_sweep.sh --run-id chtc-c1 --mode hfss --config simulations/hfss_config.json --concurrency 1 --list simulations/slot_widths.csv --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G
```

The official comparison path is `python3 scripts/sweep.py benchmark`, which uses the same resources for every cap and submits the next cap only after the previous one is complete.

## Run directory

One slot width is one job. A run directory is one concurrency setting. Concurrency 1 is the baseline. Batch output lives in `runs/RUN_ID/` and is what gets handed back:

```text
runs/RUN_ID/
  manifest.json
  design_list.csv
  config.json            hfss only
  jobs/0001/meta.json
  jobs/0001/result.csv
  jobs/0001/log.txt
  jobs/0001/work/
  sweep.csv
  collection.json
```

`fake` mode writes placeholder fields and marks every output `FAKE`. `hfss` mode calls the lab adapter. Placeholder charts are titled and badged `FAKE`.
