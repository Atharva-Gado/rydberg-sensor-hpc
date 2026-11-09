# User guide

The path is: Euler `fake` test, then a real HFSS smoke test on CHTC, then the official benchmark on CHTC, then bring the complete run directories back to Euler and run `report`.

Euler is the shared development and analysis environment. Everyone uses the same copy of this repository there, runs the `fake` Slurm test, and can read the directories CHTC returns. CHTC is the official HFSS execution environment. The teammate who has the HFSS license runs the real smoke test and the parallel benchmark there.

`--cluster` records the execution site in the run directory. The job is still submitted by the scheduler of the machine you are logged in to. Labeling a run `chtc` does not send an Euler job to CHTC. Run the CHTC commands from a CHTC login environment.

HFSS computes the electric field. Python passes the slot width, collects the result, and draws the comparison. When the lab scheduler is Slurm, Slurm runs different designs at the same time. Bash is only the script that scheduler starts on the compute node.

Speedup and throughput use the time from the first job start to the last job end. That interval can still include waiting between jobs. The time from submission to the last job end is reported separately and is not used for speedup or throughput. A run that is missing, failed, or short of timestamps stays `not_computable`.

`python3 scripts/sweep.py --help` shows each command, its required arguments, and a copy-paste example. The scripts in `scripts/run_one.py`, `scripts/run_sweep.py`, `scripts/prepare_run.py`, `scripts/run_job.py`, `scripts/collect.py`, and `slurm/submit_sweep.sh` stay available for debugging and for a lab that does not use Slurm. The high-level `smoke` and `benchmark` commands are the ones that refuse an HFSS run aimed at Euler.

## 1. Everyone: Euler fake smoke test

**Machine.** Your own computer only for the SSH login. The commands run on the Euler login node. The job itself runs on an Euler compute node. This works from macOS, Linux, or Windows.

**Before you start.**

1. SSH to Euler. The verified smoke test used `euler.engr.wisc.edu` (the login host was `euler-login-1`). Use the course alias if your account already has one.

   ```bash
   ssh <NetID>@euler.engr.wisc.edu
   ```

   On Windows, use `ssh` in PowerShell or the SSH client the course already told you to use. After you are logged in, the commands are the same.

2. Put this repository on Euler with `git clone` of the shared branch, or copy it into your Euler home. Use the same revision the rest of the group is using.

3. Confirm which partitions your account can use. `instruction` is only an example for a course account. It is not a default, and this repository does not assume any other partition name. On the account that already passed, `sinfo` showed `instruction` with a 45-minute limit. Run `sinfo` yourself before you submit.

   ```bash
   sinfo
   ```

4. `python3 scripts/sweep.py` needs Python 3.11 or newer on the login node. The compute node needs Python 3.11 or newer as well. If the login-node `python3` is older, the command stops and tells you how to fix it. Load the Python module your account actually provides, or use a virtualenv built on Euler. Do not assume a module name. Pass that same module with `--python-module`, or the virtualenv with `--venv`, so the compute node uses it too.

   ```bash
   python3 --version
   ```

**Look at the plan first.** This does not submit a job and does not create a run directory. Replace `instruction` if `sinfo` showed a different partition.

```bash
cd rydberg-sensor-hpc
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G --dry-run
```

You should see `mode=fake`, `designs=1`, `caps=1`, `cluster=euler`, `scheduler=slurm`, the partition, time, and memory you typed, a planned run directory, and `submitted=no`.

**Run the smoke test.**

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

Change `--time` and `--mem` if the account needs different values. Add `--python-module <name-you-confirmed>` or `--venv <path-on-euler>` when `python3` on the compute node would otherwise be too old. Do not pass `--hfss-module` here. This test must not load HFSS. Omitting `--cluster` on a `fake` command still records `euler`.

**Success.** The command waits until the one job leaves the queue, then prints:

```text
complete=yes
data_label=FAKE
RUN_DIR=runs/smoke-<stamp>-fake
```

`runs/smoke-<stamp>-fake/sweep.csv` has one row for 0.5 mm, status `FAKE`. `collection.json` says `"complete": true`. One account already finished this on 2026-11-09: Slurm job 114294, partition `instruction`, compute node `euler04`. Each other person still runs it on the shared copy.

**Failure.** The command prints `STOPPED=1` and `complete=no`, and it names the log to open.

| What failed | Where to look |
| --- | --- |
| `sbatch` is missing | You are not on a Slurm login node. SSH to Euler and run the command there. |
| Python is older than 3.11 | The message names the interpreter. Fix the login node before submit, and pass `--python-module` or `--venv` for the compute node. |
| The job did not write a result | `runs/<run-id>/jobs/0001/log.txt` and `runs/<run-id>/collection.json` |
| Slurm rejected the job, or the compute node failed | `slurm/logs/sweep_<jobid>_1.out` |

A failed fake smoke test does not start an HFSS run.

The same flags run the full placeholder campaign after the one-width smoke test passes:

```bash
python3 scripts/sweep.py benchmark --mode fake --caps 1 2 4 --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

## 2. Local demo, if you want a quick look

**Machine.** Your own macOS or Linux computer, from the repository root. This is not the shared test. Its times are not Euler times and are not CHTC times.

**Before you start.** Python 3.11 or newer, plus matplotlib:

```bash
sh scripts/bootstrap_venv.sh
.venv/bin/python scripts/sweep.py demo
```

If `python3` is already new enough:

```bash
python3 -m pip install -r requirements-analysis.txt
python3 scripts/sweep.py demo
```

On Windows, use WSL for this demo, or skip it and use the Euler smoke test above.

**Success.** The command prints three `RUN_DIR=` lines, `data_label=FAKE`, then `TABLE=` and `CHART=`. The chart title and badge say `FAKE`. The eight widths match `results/fake_sweep.csv`. Running it again creates new directories and leaves the old ones in place.

**Failure.** If matplotlib is missing, the message tells you to install `requirements-analysis.txt` and no run directory is created. If a cap is incomplete, the command stops, prints `STOPPED=1`, and points at `collection.json` and `jobs/<id>/log.txt`.

## 3. HFSS license holder: one real 0.5 mm design on CHTC

Do this only after the fake smoke test in section 1 has succeeded. A missing config, a crashed adapter, or a bad field value stays `ERROR`. The workflow will not substitute placeholder fields.

The CHTC scheduler is not confirmed yet. This is a handoff TODO: send one successful submit example, including the scheduler name, the command or submit file, and the run directory it produced. Until that example exists, use the Slurm path when the lab uses Slurm, and the HTCondor or other-scheduler path when it does not.

### Connect the adapter

On the machine that has the model and the license, from the repository root:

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

Each parallel job gets its own directory in `settings["work_dir"]`, which is `jobs/NNNN/work` inside that run. Copy the project into that directory and solve the copy. Do not open one shared `.aedt` for writing. `work_dir` is not a key in the JSON config; the batch runner adds it for that job only.

Point `simulations/hfss_config.json` at `simulations/lab_hfss.py:run_slot` and replace the model, design, and setup placeholders. Do not commit `simulations/lab_hfss.py` or `simulations/hfss_config.json`.

Confirm the CHTC compute-node Python and the HFSS software with the lab. Write down the names that environment actually uses. This repository does not assume a module name, a license-server name, or a CHTC partition.

### If CHTC uses Slurm

**Machine.** A CHTC login node. Do not run this from Euler. `--cluster chtc` records the site; it does not forward the job.

**Before you start.** Section 1 succeeded. The config file exists. Ask the lab which partition, time limit, memory, Python, and HFSS software this job should use. `instruction`, `00:30:00`, and `2G` are Euler `fake` examples. They are not CHTC settings. Replace `LAB_PARTITION`, the time, and the memory below.

Look at the plan, then run one 0.5 mm design:

```bash
python3 scripts/sweep.py smoke --mode hfss --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G --config simulations/hfss_config.json --dry-run
python3 scripts/sweep.py smoke --mode hfss --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G --config simulations/hfss_config.json
```

Add `--hfss-module <name-the-lab-confirmed>` or `--python-module <name-the-lab-confirmed>` only after the lab names them. Omit `--hfss-module` when the compute node can already import and license HFSS without one. The default slot is 0.5 mm. Change it with `--slot` only for a later debug run; the handoff smoke test is 0.5 mm.

`smoke` and `benchmark` reject `--mode hfss` when `--cluster` is omitted or is Euler. They do this before creating a run directory and before submitting. `prepare_run.py` and `submit_sweep.sh` still accept the cluster you pass, so a lab submit file can record its own site. They still submit only on the machine where you run them.

### If CHTC uses HTCondor or another scheduler

Do not force this repository's `sbatch` command. Prepare the same run directory, submit with the lab's existing command, then collect. One task is still one slot width. The scheduler name in the example is `htcondor` until the lab example says otherwise. Use the lab's real queue, time, and memory in place of the placeholders:

```bash
python3 scripts/prepare_run.py \
  --run-id chtc-smoke \
  --mode hfss \
  --config simulations/hfss_config.json \
  --concurrency 1 \
  --list simulations/slot_widths.csv \
  --cluster chtc \
  --scheduler htcondor \
  --partition LAB_QUEUE \
  --time 01:00:00 \
  --mem 8G
```

`prepare_run.py` prints `RUN_DIR=` and `TASKS=`. For the 0.5 mm smoke test, prepare a one-row list containing `0.5` and submit that one task. Task N runs design N. Keep the concurrency cap yourself, because this path does not ask Slurm to do it:

```bash
python3 scripts/run_job.py --run "$RUN_DIR" --task 1
```

Use the lab scheduler to start task 2, task 3, and the rest when the list has more than one width, with at most `--concurrency` tasks running at once. Each task already has its own `jobs/NNNN/work` directory. Then collect:

```bash
python3 scripts/collect.py --run "$RUN_DIR"
```

**Success.** `complete=yes` and `data_label=HFSS` on the Slurm path, or `collect.py` exits 0 and `collection.json` says complete on the other path. The result row has status `OK`, a positive mean field, and a max field. It does not say `FAKE`. The manifest records `cluster` as `chtc`.

**Failure.** The row stays `ERROR` and the campaign does not start a fake run. Open, in this order:

- the command's `reason:` lines
- `runs/<run-id>/jobs/0001/log.txt`
- `runs/<run-id>/collection.json`
- the scheduler log (`slurm/logs/sweep_<jobid>_1.out` when the lab uses Slurm)

A missing config prints `refusing to fall back to fake results` and tells you to copy the example files. Leave the run directory as it is. Do not rerun it as `fake`.

## 4. Official benchmark on CHTC

**Machine.** CHTC only, the same login environment that passed section 3. Do not run the official HFSS benchmark on Euler.

**What has to be the same for every cap.**

- cluster name (`chtc`)
- design list (the same widths, default `simulations/slot_widths.csv`)
- simulation config and model (`--config`)
- timing source (the jobs' own wall clock, not the synthetic check in `verify_workflow.py`)
- per-job partition, time limit, memory, Python module, virtualenv, and HFSS module

`benchmark` applies those flags to every cap. It submits the next cap only after the previous run has finished and collection says it is complete. A failed or incomplete cap stops the campaign, leaves the run directories already written, and prints the log path.

Run caps 1, then 2, then 4, in that order. Compare 1 and 2 when the license only covers two solves at once. Drop `4` from `--caps` in that case.

**CHTC Slurm.** Replace the partition, time, and memory with the values confirmed for section 3. Keep them identical across caps:

```bash
python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 --cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G --config simulations/hfss_config.json --dry-run
python3 scripts/sweep.py benchmark --mode hfss --caps 1 2 4 --cluster chtc --partition LAB_PARTITION --time 04:00:00 --mem 8G --config simulations/hfss_config.json
```

**HTCondor or another scheduler.** Repeat the `prepare_run.py` / `run_job.py` / `collect.py` steps from section 3 once per cap. Use the same `--cluster chtc`, `--scheduler`, queue, time, memory, list, and config every time. Change only `--concurrency` and `--run-id`. Do not start the next cap until `collect.py` exits 0.

**Success.** Each cap prints `complete=yes`. The last lines say `campaign_complete=yes` and give the `report` command. For the non-Slurm path, every cap's `collection.json` says complete.

**Failure.** `STOPPED=1`. Open the `reason:` lines, `runs/<run-id>/collection.json`, `runs/<run-id>/jobs/NNNN/log.txt`, and the scheduler log when there is one. Keep the finished caps. Do not submit the remaining caps until the failed one is understood, and do not switch that run to `fake`.

## 5. Analysis lead: report on Euler

**Machine.** Euler, after the complete CHTC directories are there. Copy each whole `runs/<run_id>/` tree, including `manifest.json`, `collection.json`, and every `jobs/NNNN/`. Matplotlib is required. HFSS is not.

```bash
python3 -m pip install -r requirements-analysis.txt
python3 scripts/sweep.py report runs/<chtc-c1> runs/<chtc-c2> runs/<chtc-c4>
```

Use the real directory names. Include `runs/<chtc-c2>` only, and omit `runs/<chtc-c4>`, when the license covered two solves. Add `--output analysis/chtc` if you want a chosen folder. The default is a new `analysis/report-<stamp>/` directory.

**Success.** The command prints `TABLE=`, `CHART=`, and `EXCLUDED=none` when every run belongs in the comparison. It also prints one `ENVIRONMENT` line per run with the cluster, scheduler, partition, time limit, and memory that were recorded. `comparison.csv` has batch duration, both clocks, speedup, and throughput. The chart uses the first-start-to-last-end clock for speedup and throughput, and it shows the submit-to-last-end duration separately.

**Runs that were left out.** Every excluded run is printed as `EXCLUDED=<run-id>: <reason>` and written to `excluded.csv`. Euler `fake` runs and CHTC runs are different comparison groups. If the directories come from more than one cluster, resource setting, design list, or timing source, the command prints `GROUPS=` greater than 1 and tells you not to mix them. A missing job, a failed job, or a missing timestamp stays `not_computable` even when the other runs finished.

**Failure.** A missing directory or a broken `manifest.json` is named in the error. Matplotlib missing tells you to install `requirements-analysis.txt`. No HFSS license is required to draw the chart.

## What one official comparison is

Use one cluster (CHTC), one design list, one simulation config, one timing source, and the same per-job resources. The manifest records that identity. The report keeps a local demo, an Euler `fake` run, and a CHTC run in separate groups. The hostname of the login node is stored for the audit and is not part of the comparison, so two login nodes on the same cluster can still be compared when the resources match.

Do not compare the local demo's wall clock, or the Euler `fake` wall clock, with the CHTC campaign. The demo and the Euler `fake` test are placeholder checks. The number we report comes from the CHTC campaign.
