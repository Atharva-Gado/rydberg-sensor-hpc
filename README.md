# Parallel Simulation and Optimization of Rydberg Sensor Cells

This repository explores glass vapor-cell geometries for Rydberg quantum sensors. openEMS is the intended electromagnetic solver. Independent designs can run in parallel. Adaptive search chooses later candidates from completed results.

## What runs today

| Path | Status |
| --- | --- |
| Synthetic adaptive search | Gaussian-process search, Sobol, random, and synchronous batches on analytic benchmarks. Reports are `SYNTHETIC`. |
| Preliminary evaluator | `scripts/evaluate_slot.py` writes a preliminary `result.json`. Checked-in examples stay `optimization_ready: false`. |
| Fixed-workload scheduler | Linux serial, fixed-batch, and dynamic refill for a list that is fixed before the run. The coarse-grid timing study is preserved below. It is not an adaptive-search result. |
| Adaptive closed loop | The integration branch connects ask/tell to that executor. A fixture demo can exercise the loop without a solver. A real geometry search still needs an approved domain and a configured Linux host. |
| Euler fake sweep | A local and Slurm placeholder workflow for development. It is not the geometry search. |

A score from the synthetic suite is not a field-enhancement result. A simulator-logical second is not cluster time. Coarse-grid scheduling speedups are not evidence that a geometry search has found a better cell.

## Install and run the synthetic demo

From a checkout of this repository, with Python 3.11 or newer:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . -r requirements.txt -r requirements-search.txt
.venv/bin/python scripts/adaptive_search.py demo
```

`demo` is a short Branin preset. It is not the five-seed suite and it does not run openEMS. The full comparison and the meaning of its times are in [docs/ADAPTIVE_SEARCH.md](docs/ADAPTIVE_SEARCH.md). A compact table of the already verified five-seed run is in [results/README.md](results/README.md). The scheduler and the adaptive closed loop are in [docs/INTEGRATION.md](docs/INTEGRATION.md). The bounded Mac openEMS trial, including the two-parameter pilot, is in [docs/REAL_ADAPTIVE_TRIAL.md](docs/REAL_ADAPTIVE_TRIAL.md). That trial is a provisional local exploration, not a team-validated design.

## Layout

| Path | Role |
| --- | --- |
| `optimization/adaptive/` | Search controller, synthetic benchmarks, reports, and the evaluator bridge |
| `scripts/adaptive_search.py` | Command-line entry for that controller, including the Docker fixture demo |
| `scripts/complete_remaining7.py` | Bounded fixed seven-point collection using the existing CLI; dry-run, stop-on-failure and gated offline comparison. See [the trial guide](docs/REAL_ADAPTIVE_TRIAL.md#remaining-seven-points-after-the-partial-completion). |
| `scripts/evaluate_slot.py` | Preliminary reference/silicon evaluator |
| `scripts/openems_local.py` | Mac Docker doctor and one-baseline sensor smoke. See [docs/MAC_OPENEMS.md](docs/MAC_OPENEMS.md) |
| `run_campaign.py`, `scripts/campaign.py` | Fixed-workload Linux scheduler |
| `scripts/prepare_slot.py`, `build_slot.m`, `run_slot.py`, `compare_slot.m` | openEMS stages used by the evaluator |
| `configs/slot_baseline.json` | Frozen baseline input. Its bytes are checked by the wrapper |
| `simulations/patch_smoke.m`, `simulations/slot_case.m` | openEMS and reference models |
| `scripts/sweep.py`, `slurm/` | Euler fake smoke and fixed-width concurrency checks |
| `docs/ADAPTIVE_SEARCH.md` | Main search guide |
| `docs/USER_GUIDE.md` | Euler fake-tool guide. It is not a required step for adaptive search |
| `docs/campaigns.md` | Fixed-workload scheduler guide |
| `results/` | Small checked-in fixtures, the synthetic summary, and preserved scheduler evidence |

## Euler fake smoke

The shared development check is a fake Slurm smoke test, not a physical run. SSH to Euler, run `sinfo`, and submit from the repository root. `instruction` is an example of a course partition. Use the partition `sinfo` shows for the account.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

An earlier revision completed one Euler fake smoke test. The commands and the difference between a local demo and a cluster label are in the [user guide](docs/USER_GUIDE.md).

## Fixed-workload scheduling evidence

`run_campaign.py` runs a list that is fixed before launch: serial execution, fixed batches, or dynamic refill. See [campaign usage](docs/campaigns.md) and [local validation](docs/local-validation.md).

The completed course-scale experiment ran four real evaluations per strategy with two slots, four solver threads per evaluation, and an eight-CPU budget:

| Strategy | Makespan | Speedup vs serial |
| --- | ---: | ---: |
| Serial | 40.30 min | 1.00× |
| Fixed batches | 23.51 min | 1.71× |
| Dynamic refill | 20.15 min | 2.00× |

Dynamic refill reduced makespan by 14.3% relative to fixed batches in that trial. These are coarse-grid scheduling results. One fixed-batch objective differed from serial by 0.0169%, exceeding the strict 0.01% consistency threshold; the report retains that failed check. See the [report and figures](report/scheduling-benchmark-v1/report.md) and [raw evidence](results/scheduling-benchmark-v1/README.md).

## Still needed

| Owner | Input |
| --- | --- |
| Nick | Approved parameter names, units, ranges, and confirmation that the objective is maximize `mean_field_enhancement` |
| Atharva | Container image, bind mounts, convergence, and the reference/silicon pair criterion |
| Chenchen | A configured Linux or Slurm allocation for a real evaluator smoke |
| Team and instructor | Whether a separate C++ / OpenMP / CUDA study is still required |

The group is Atharva Gado, Nick Nachtmann, Chenchen Wang, and Don Lee. The electromagnetic background is the [Biehler Research repository](https://github.com/JMillin/Biehler-Research).
