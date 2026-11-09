# Parallel Simulation and Optimization of Rydberg Sensor Cells

EMA 759 course project investigating glass vapor-cell geometries for Rydberg quantum sensors using **openEMS** and **CHTC**.

## Objective

Develop an automated simulation workflow to evaluate geometry variations and identify designs that improve sensor performance.

## Approach

- Parameterize cell geometries and run electromagnetic simulations in openEMS.
- Execute independent simulations concurrently on CHTC.
- Use dynamic scheduling to launch new simulations as resources become available.
- Apply adaptive search to select new designs using completed simulation results.
- Compare predefined and adaptive searches under matched simulation and resource budgets.

Performance will be evaluated through design quality, simulation throughput, and total execution time.

The plan is in [docs/implementation-plan.md](docs/implementation-plan.md). Research background: the existing [Biehler Research project](https://github.com/JMillin/Biehler-Research).

## What this branch runs today

This branch is the earlier HFSS sweep, not the openEMS workflow above. HFSS computes the electric field for one geometry. Python passes each slot width into that solve, stores the returned field, and draws the comparison. Bash is the Slurm script that starts those jobs. Slurm is what lets different designs run at the same time, up to a concurrency cap.

The performance we report is batch duration, speedup against concurrency 1, and throughput. Speedup and throughput use the time from the first job start to the last job end. That interval can still include waiting between jobs. The time from submission to the last job end is reported separately and is not used for speedup or throughput.

Full instructions: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Quick start

The group develops and analyzes on Euler. Real HFSS runs on CHTC. `--cluster` records that site. It does not send a job from the machine you are logged in to onto the other cluster.

Local placeholder campaign, on your own macOS or Linux computer. Re-running keeps the previous results:

```bash
python3 scripts/sweep.py demo
```

Shared fake test. SSH to Euler, confirm the partition with `sinfo`, then run it there. `instruction` is only an example for a course account:

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

Real HFSS, from the CHTC login environment, after the Euler fake test passes. Replace `LAB_PARTITION`, the time, and the memory with the values the lab confirms. One 0.5 mm design:

```bash
python3 scripts/sweep.py smoke --mode hfss --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G --config simulations/hfss_config.json
```

Report, on Euler, after the complete CHTC run directories have been copied back:

```bash
python3 scripts/sweep.py report runs/<chtc-run-a> runs/<chtc-run-b>
```

`python3 scripts/sweep.py --help` lists every command, the arguments it requires, and a copy-paste example.

## Handoff TODO

- [ ] **Share the branch** — Owner: everyone. Done when this branch is on the shared remote and each person can use that same copy on Euler.
- [ ] **Connect the lab adapter** — Owner: HFSS license holder. Done when `simulations/lab_hfss.py` implements `run_slot` and the `TODO(lab)` markers for the runner, model, design, setup, and output fields are filled in. Each parallel job uses its own `jobs/NNNN/work` directory and does not write a shared `.aedt`.
- [ ] **Fill the model and license environment** — Owner: HFSS license holder. Done when `simulations/hfss_config.json` names that adapter and the real model, design, and setup, and the CHTC compute-node Python and HFSS software names have been confirmed with the lab.
- [ ] **Confirm the CHTC scheduler** — Owner: HFSS license holder. Done when they provide one successful submit example: the scheduler name, the command or submit file, and the run directory it produced. Slurm and HTCondor are both described in the user guide until that example exists.
- [ ] **Euler fake smoke** — Owner: everyone. Done when each person has logged in to Euler and `python3 scripts/sweep.py smoke --mode fake --cluster euler` finishes with `complete=yes` and `data_label=FAKE`. Confirm the partition with `sinfo` first.
- [ ] **CHTC HFSS smoke** — Owner: HFSS license holder. Done when one 0.5 mm design finishes on CHTC with status `OK` and real field values, recorded as `--cluster chtc`.
- [ ] **CHTC benchmark** — Owner: HFSS license holder. Done when that same design list, model, and per-job resources have been run on CHTC at caps 1, 2, and 4, in that order. Compare 1 and 2 when the license only covers two. Each cap is collected as complete before the next cap is submitted.
- [ ] **Return the run directories** — Owner: HFSS license holder. Done when the whole `runs/<run_id>/` tree for the smoke test and every cap is on Euler, including `manifest.json`, `collection.json`, and every `jobs/NNNN/`.
- [ ] **Produce the report** — Owner: analysis lead. Done when, on Euler, `python3 scripts/sweep.py report` prints the comparison table, the chart, and any excluded run.

## Verification status

| Check | Where | Status |
| --- | --- | --- |
| Local `demo` and `report` | this Mac | Verified on 2026-11-09. Eight widths match `results/fake_sweep.csv`. Charts are labeled `FAKE`. A second demo keeps the first run directories. |
| `verify_workflow.py` | this Mac | Verified on 2026-11-09, including the previous compatibility checks. |
| Simulated Slurm | this Mac | Verified on 2026-11-09 with a stand-in `sbatch`. Smoke submits one job. Benchmark waits for each cap. A failed cap stops the campaign. An Euler `fake` dry run does not submit. `hfss` aimed at Euler, or with no cluster, stops before a run directory and before submit. A CHTC-labeled run and an Euler `fake` run produce separate charts. |
| Python older than 3.11 | login and compute node | The message is in `scripts/sweep.py` and `slurm/sweep_array.sh`. This Mac is Python 3.14, so that branch was not executed here. |
| Real Euler `fake` smoke | Euler login `euler-login-1` and compute node `euler04` | Verified on 2026-11-09 as `ylee965`, Slurm job 114294, partition `instruction`, one `FAKE` row at 0.5 mm. Each other person still runs the same command on the shared copy. |
| Real CHTC HFSS smoke and benchmark | CHTC | Not run. The HFSS license holder still has to provide the scheduler, the HFSS settings, and the completed run directories. |

## Team

- Atharva Gado
- Nick Nachtmann
- Chenchen Wang
- Don Lee

## Batch workflow

One slot width is one job. Each job writes its own result, log, and start/end times. A run directory is one concurrency setting. Concurrency 1 is the baseline. The HFSS license holder sets the real caps from the number of licenses that can run at once. Comparing 1 and 2 is enough when 4 is not available.

`fake` mode runs the existing placeholder fields and marks every output `FAKE`. `hfss` mode calls the lab adapter. If the config is missing, the adapter fails, or the fields are invalid, the job is `ERROR` and is recorded. It does not switch back to placeholder fields.

A run joins a speedup comparison only when its mode, design list, simulation settings, timing source, cluster, and per-job resources match the baseline, every design succeeded once, and every job has a start and an end. Otherwise the metric is `not_computable`. A shorter incomplete run is not counted as a speedup. Local placeholder runs, Euler `fake` runs, and CHTC runs stay in separate groups, so their times are not mixed. `job_elapsed_s` is how long one job ran; it is not the batch comparison time.

Checked-in examples from the single-process commands stay in `results/fake_sweep.csv` and `results/sweep.csv`. Batch output goes in `runs/<run_id>/` and is what gets handed back:

```text
runs/<run_id>/
  manifest.json          mode, concurrency, submit time, design-list hash, settings, execution
  design_list.csv        the exact list this run used
  config.json            hfss only; the config that was submitted
  jobs/0001/meta.json    job id, width, start, end, status, Slurm id
  jobs/0001/result.csv   one physics row
  jobs/0001/log.txt      includes this job's private work_dir
  jobs/0001/work/        private writable directory; do not share one .aedt across jobs
  sweep.csv              merged rows, including failures
  collection.json        missing, duplicate, and failed jobs
```

`results/parts/` and `python3 scripts/collect.py` still merge a folder of one-row files into `results/sweep.csv`. New campaigns use `--run`.

Placeholder charts are titled and badged `FAKE`.

## Low-level commands

These stay available for debugging. `python3 scripts/sweep.py` is the command to use.

### Mac test

From the repository root, after `sh scripts/bootstrap_venv.sh` (or `python3 -m pip install -r requirements-analysis.txt` if you only need the plots):

```bash
python3 scripts/run_one.py 0.5
python3 scripts/run_one.py --list simulations/slot_widths.csv

python3 scripts/run_sweep.py --mode fake --concurrency 1 --run-id mac-fake-c1 --list simulations/slot_widths.csv
python3 scripts/run_sweep.py --mode fake --concurrency 2 --run-id mac-fake-c2 --list simulations/slot_widths.csv
python3 scripts/run_sweep.py --mode fake --concurrency 4 --run-id mac-fake-c4 --list simulations/slot_widths.csv
python3 scripts/analyze_runs.py --runs runs/mac-fake-c1 runs/mac-fake-c2 runs/mac-fake-c4 --output analysis/mac-fake
```

Open `analysis/mac-fake/comparison.png` and `analysis/mac-fake/comparison.csv`. These rows are placeholder fields, not HFSS. The wall-clock speedup will be noisy because each placeholder job is tiny; `python3 scripts/verify_workflow.py` checks the speedup math on a known 10-second schedule and writes `analysis/synthetic-speedup/`.

`python3 scripts/run_one.py --list` rewrites `results/fake_sweep.csv` with the same placeholder table. `python3 scripts/collect.py` still reads `results/parts/` when you have that older layout.

### One cluster cap

`bash slurm/submit_sweep.sh` submits a single cap and returns immediately. It does not wait for that cap before you submit another, and it does not pick a partition, time limit, or memory for you. It also does not apply the high-level HFSS guard: `--cluster` still only records the site, and the job is submitted by the scheduler where you run the script. For a real HFSS cap, run it from CHTC and pass `--cluster chtc`. Confirm that cluster's partition with its own `sinfo` or lab instructions. `instruction` is an Euler course-account example, not a CHTC setting.

```bash
bash slurm/submit_sweep.sh --run-id chtc-c1 --mode hfss --config simulations/hfss_config.json --concurrency 1 --list simulations/slot_widths.csv --cluster chtc --partition LAB_PARTITION --time 01:00:00 --mem 8G
```

The official comparison path is `python3 scripts/sweep.py benchmark` on CHTC, which uses the same resources for every cap and submits the next cap only after the previous one is complete.

## Background

This project builds upon the existing HFSS/PyAEDT research workflow available in the [Biehler Research repository](https://github.com/JMillin/Biehler-Research).
