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

## Reference Design

The target device is a silicon photonic crystal receiver for Rydberg-atom RF sensing at 37.4 GHz, which concentrates the microwave field in a slot waveguide to strengthen coupling to the atoms ([Nature Communications Engineering, 2025](https://www.nature.com/articles/s44172-025-00408-3)).

- Baseline geometry: triangular hole lattice (a = 2 mm, d = 1 mm) in 1.5 mm silicon (ε_r ≈ 11.7, assumed) with a 0.5 mm central slot, an 18 mm input taper, a 10-cell slow-wave transition, and 0.5 mm borosilicate windows on both faces.
- Design variables: diameters and in-plane positions of holes near the slot, placement of the rows bordering the channel, and the coupler / slow-wave transition profile. 
- Objective: maximize the Gaussian-weighted, volume-averaged |E_y|² over a fixed sensing region, normalized to a reference field and reported in dB.
- Uniformity: tracked as a second objective to map the gain–uniformity tradeoff before setting a uniformity constraint.

## Research Background

Based on the existing [Biehler Research project](https://github.com/JMillin/Biehler-Research).

## Team

- Atharva Gado
- Nick Nachtmann
- Chenchen Wang
- Don Lee

## Local single-task validation

The paired evaluator also supports direct execution on an x86_64 Linux host
without Slurm. See [local setup and validation](docs/local-validation.md) for the
user-level runtime installer, baseline verification command, and validation scope.

## Campaign scheduling and benchmarking

`run_campaign.py` supports serial execution, fixed batches, and dynamic refill,
with persistent task state, explicit failure handling, and restart recovery.
See [campaign usage and experiment design](docs/campaigns.md) for commands,
the candidate/result interface, and metric definitions.

The completed course-scale experiment ran four real evaluations per strategy
with two slots, four solver threads per evaluation, and an eight-CPU budget:

| Strategy | Makespan | Speedup vs serial |
|---|---:|---:|
| Serial | 40.30 min | 1.00× |
| Fixed batches | 23.51 min | 1.71× |
| Dynamic refill | 20.15 min | 2.00× |

Dynamic refill reduced makespan by 14.3% relative to fixed batches in this trial.
All 12 evaluations completed successfully and all 16 software tests passed.
See the [report and figures](report/scheduling-benchmark-v1/report.md) and
[raw evidence](results/scheduling-benchmark-v1/README.md).
These are coarse-grid scheduling results. One fixed-batch objective differed
from serial by 0.0169%, exceeding the strict 0.01% consistency threshold; the
report retains that failed check and the differing solver stopping steps.
