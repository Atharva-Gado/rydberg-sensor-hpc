# Euler fake tools

This page is a development path for placeholder slot-width batches. It is not required for adaptive search, and it does not run openEMS. The search controller is documented in [ADAPTIVE_SEARCH.md](ADAPTIVE_SEARCH.md).

Every row produced here is `FAKE`. A `FAKE` field is not a physical measurement. A synthetic clock used by the comparison check is not host time, and neither one is time spent in a cluster queue. openEMS scheduling is not connected.

An earlier revision of this repository submitted real HFSS jobs. That mode, its config flag, and its module flag have been removed. Passing them stops the command. They do not create a run directory, do not call the scheduler, and do not fall back to fake results.

## Local demo

From the repository root:

```bash
python3 scripts/sweep.py demo
```

This runs `simulations/slot_widths.csv` on this computer at concurrency 1, 2, and 4. The chart is labeled `FAKE`. A second demo keeps the first run directories.

The same widths can be run without the demo wrapper:

```bash
python3 scripts/run_sweep.py --mode fake --concurrency 1 --run-id mac-fake-c1
```

## Euler fake smoke

SSH to the Euler login host, confirm the partition with `sinfo`, and submit from the repository root. `instruction` is an example for a course account, not a default. Change the time or memory if the account requires it.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

`--cluster` records the site in the run directory. It does not move the job to another machine. The scheduler on the machine where you are logged in still submits the job. `--dry-run` prints the plan and does not submit.

Python 3.11 or newer is required on the login node and the compute node. If `python3` is older, the command stops and names the interpreter. Load the Python module the account actually provides, or use a virtualenv built on Euler, and pass that same choice as `--python-module` or `--venv`. Do not assume a module name.

A failed fake smoke test stops there.

## If the lab uses Slurm

One cap, after you have confirmed the partition, time, and memory:

```bash
bash slurm/submit_sweep.sh --run-id euler-c1 --mode fake --concurrency 1 --list simulations/slot_widths.csv --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

`python3 scripts/sweep.py benchmark` submits the next cap only after the previous one is complete. Use the same partition, time, and memory for every cap. Include cap 1 when you want a speedup. Without a matching concurrency-1 run, speedup stays `not_computable`.

## If the lab uses HTCondor or another scheduler

This repository's submit script is Slurm. It does not emit a HTCondor submit file, and it does not call another scheduler. openEMS scheduling is not connected, so there is no cluster command here for a physical campaign. A run label such as `--cluster` only records where a fake batch was submitted.

## Read a returned run

On Euler, after the run directories are in the checkout:

```bash
python3 scripts/analyze_runs.py --runs runs/<run-a> runs/<run-b> --output analysis/fake-report
```

`python3 scripts/sweep.py report` is the same comparison from the user entry. Matplotlib comes from `requirements-analysis.txt`.

Speedup and throughput use the time from the first job start to the last job end. That interval can still include waiting between jobs. The time from submission to the last job end is reported separately and is not used for speedup or throughput.

A missing job, a duplicate row, or a failed width stays out of the speedup table. The printed reason uses `not_computable` rather than a shorter elapsed time.
