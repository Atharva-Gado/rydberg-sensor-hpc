# Parallel Simulation and Optimization of Rydberg Sensor Cells

This repository explores glass vapor-cell geometries for Rydberg quantum sensors. openEMS is the intended electromagnetic solver. Independent designs are evaluated in parallel, and adaptive search chooses later candidates from completed results.

## What runs today

Synthetic adaptive search and the injected openEMS interface have been checked. Physical model approval, solver convergence, and cluster execution have not. A score from the synthetic suite is not a field-enhancement result, and a simulator-logical second is not cluster time.

| Path | Status |
| --- | --- |
| Synthetic adaptive search | Gaussian-process search, Sobol, random, and synchronous batches on analytic benchmarks. Reports are `SYNTHETIC`. | 
| Injected openEMS wrapper | Stage order, frozen baseline and resource checks, timeout cleanup, and path mapping are covered with injected commands. `openems-execute` is disabled. |
| Physical campaign | Not approved. The checked-in sample is preliminary and `optimization_ready` is false. |
| Euler fake sweep | A local and Slurm placeholder workflow for development. It is not the geometry search. |
| openEMS on a cluster | Not connected. |

## Install and run the synthetic demo

From a checkout of this repository, with Python 3.11 or newer:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . -r requirements.txt -r requirements-search.txt
.venv/bin/python scripts/adaptive_search.py demo
```

`demo` is a short Branin preset. It is not the five-seed suite and it does not run openEMS. The full comparison and the meaning of its times are in [docs/ADAPTIVE_SEARCH.md](docs/ADAPTIVE_SEARCH.md). A compact table of the already verified five-seed run is in [results/README.md](results/README.md).

## Layout

| Path | Role |
| --- | --- |
| `optimization/adaptive/` | Search controller, synthetic benchmarks, reports, and the openEMS injection wrapper |
| `scripts/adaptive_search.py` | Command-line entry for that controller |
| `scripts/prepare_slot.py`, `build_slot.m`, `run_slot.py`, `compare_slot.m` | Teammate openEMS stages |
| `configs/slot_baseline.json` | Frozen baseline input. Its bytes are checked by the wrapper |
| `simulations/patch_smoke.m`, `simulations/slot_case.m` | Teammate openEMS and reference models |
| `scripts/sweep.py`, `slurm/` | Euler fake smoke and fixed-width concurrency checks |
| `docs/ADAPTIVE_SEARCH.md` | Main search guide |
| `docs/USER_GUIDE.md` | Euler fake-tool guide. It is not a required step for adaptive search |
| `results/` | Small checked-in fixtures and the synthetic summary |
| `docs/implementation-plan.md` | Teammate study plan |

## Euler fake smoke

The shared development check is a fake Slurm smoke test, not a physical run. SSH to Euler, run `sinfo`, and submit from the repository root. `instruction` is an example of a course partition. Use the partition `sinfo` shows for the account.

```bash
python3 scripts/sweep.py smoke --mode fake --cluster euler --partition instruction --time 00:30:00 --mem 2G
```

An earlier revision completed one Euler fake smoke test. The commands and the difference between a local demo and a cluster label are in the [user guide](docs/USER_GUIDE.md).

## Still needed

| Owner | Input |
| --- | --- |
| Nick | Approved parameter names, units, ranges, and confirmation that the objective is maximize `mean_field_enhancement` |
| Atharva | Container image, bind mounts, convergence, and the reference/silicon pair criterion |
| Chenchen | A real allocation and the scheduler integration |
| Team and instructor | Whether a separate C++ / OpenMP / CUDA study is still required |

The group is Atharva Gado, Nick Nachtmann, Chenchen Wang, and Don Lee. The electromagnetic background is the [Biehler Research repository](https://github.com/JMillin/Biehler-Research).
