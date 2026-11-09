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

The plan is in [docs/implementation-plan.md](docs/implementation-plan.md).

## What this branch runs today

The code on this branch is the earlier HFSS sweep, not the openEMS workflow above. HFSS computes the electric field for each slot width. Python prepares the inputs and collects the results. The scheduler controls how many of those simulations run at the same time.

The group is Atharva Gado, Nick Nachtmann, Chenchen Wang, and Don Lee. The HFSS workflow builds on the [Biehler Research repository](https://github.com/JMillin/Biehler-Research).

## Workflow

| Step | Where | What happens |
| --- | --- | --- |
| 1 | Euler | The whole group develops here and runs the shared `FAKE` tests. |
| 2 | CHTC | The teammate with the HFSS environment runs the real smoke test and the official benchmark. |
| 3 | Euler | That teammate brings the complete run directories back, and the analysis is done here. |

`--cluster` records where a run executed. The scheduler on the machine you are logged in to still submits the job. Full instructions are in the [user guide](docs/USER_GUIDE.md).

## Quick Start

Start with the shared Euler `fake` smoke test. SSH to Euler, run `sinfo`, and submit from the repository root. `instruction` is an example of a course partition. Use the partition `sinfo` shows for your account, and change the time or memory if the account requires it.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

A local demo is optional. It runs on your own computer and is separate from the Euler test: [Local demo](docs/USER_GUIDE.md#local-demo).

CHTC comes after the Euler smoke test. Follow the path that matches the scheduler the lab confirms: [If the lab uses Slurm](docs/USER_GUIDE.md#if-the-lab-uses-slurm) or [If the lab uses HTCondor or another scheduler](docs/USER_GUIDE.md#if-the-lab-uses-htcondor-or-another-scheduler).

## Current status

Local checks and the simulated scheduler checks have passed. An earlier revision already completed one `FAKE` smoke test on Euler. The CHTC scheduler, the real HFSS smoke test, and the official benchmark still need confirmation.

- [ ] **Share the branch** — Owner: everyone. The shared revision is what the group uses on Euler.
- [ ] **Connect the lab adapter** — Owner: HFSS license holder. `simulations/lab_hfss.py` fills in the runner, model, design, setup, and output fields. Each job writes in its own `jobs/NNNN/work` directory.
- [ ] **Fill the model and license environment** — Owner: HFSS license holder. `simulations/hfss_config.json` names that adapter and the real model, and the CHTC Python and HFSS software names are confirmed.
- [ ] **Confirm the CHTC scheduler** — Owner: HFSS license holder. Provide one successful submit example: the scheduler name, the command or submit file, and the run directory it produced.
- [ ] **Euler fake smoke** — Owner: everyone. On Euler, the Quick Start command finishes with `complete=yes` and `data_label=FAKE`.
- [ ] **CHTC HFSS smoke** — Owner: HFSS license holder. One 0.5 mm design finishes on CHTC with status `OK`.
- [ ] **CHTC benchmark** — Owner: HFSS license holder. The same list, model, and per-job resources run at caps 1, 2, and 4, in that order. Compare 1 and 2 when the license covers only two. Each cap is complete before the next one is submitted.
- [ ] **Return the run directories** — Owner: HFSS license holder. Every complete `runs/RUN_ID/` tree is back on Euler.
- [ ] **Produce the report** — Owner: analysis lead. On Euler, `python3 scripts/sweep.py report` prints the comparison table and chart.
