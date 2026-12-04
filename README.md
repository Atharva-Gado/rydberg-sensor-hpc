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

The [complete scheduling results](report/scheduling-results/summary.md) bring
together baseline reproduction and all three benchmark studies, including
English figures, interpretation, limitations, and links to local evidence.

`run_campaign.py` supports serial execution, fixed batches, static block/cyclic
queues, and dynamic refill,
with persistent task state, explicit failure handling, and restart recovery.
See [campaign usage and experiment design](docs/campaigns.md) for commands,
the candidate/result interface, and metric definitions.

The executor already calls the paired openEMS pipeline used in the real
benchmarks. A [candidate/feedback file interface](docs/campaigns.md#task-input-and-lees-interface)
is available for Lee's search code, with a documented round-based handoff.
This branch's measured studies do not exercise Lee's algorithm. Separate
[adaptive integration work](https://github.com/Atharva-Gado/rydberg-sensor-hpc/blob/feature/adaptive-scheduler-integration/docs/INTEGRATION.md)
exists on another branch and has not been merged or validated here. This branch's
dynamic FIFO dispatches a fixed candidate list; it does not generate new designs or
accept candidates added during a campaign. The benchmark runs use a local Linux
CPU server and do not measure CHTC, Slurm queue behavior, or GPU acceleration.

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

## Extended coarse-grid scheduling study

The v2 study completed **26 campaigns and 312 real evaluations** using six
geometries, three input orders and two campaign repetitions per configuration.
The reported scheduling comparison includes 24 campaigns using six slots ×
eight solver threads on 48 physical CPU cores. Two alternative-allocation
campaigns are shown separately as a [supplementary test](report/scheduling-benchmark-v2/summary.md#supplementary-allocation-test), outside the main conclusions. The table shows mean campaign time in minutes:

| Input order | Batch | Static block | Static cyclic | Dynamic FIFO |
|---|---:|---:|---:|---:|
| grouped | 3.32 | 4.18 | 3.35 | 2.67 |
| interleaved | 4.37 | 4.12 | 4.26 | 3.79 |
| shuffled | 4.18 | 3.46 | 3.82 | 3.59 |

Dynamic reduced mean makespan by 36.0% versus static block for grouped inputs.
For the single fixed shuffled permutation tested, static block had a slightly
lower observed mean than dynamic. The two coarse
repetitions reuse that same permutation; they are not independent random orders.

All 312 evaluations passed their solver stopping checks, and all 26 software
tests passed. Two repetitions reveal substantial timing variation in some
configurations and do not establish a general scheduling winner. The strict
0.01% objective-consistency check failed (maximum difference 0.1214%); the report
preserves that failure. These coarse geometries and meshes are for scheduling
measurements only; fine-model experiments require explicit user approval.

See the [results summary and presentation wording](report/scheduling-benchmark-v2/summary.md),
[report and figures](report/scheduling-benchmark-v2/report.md),
[parameter choices and protocol](docs/scheduling-study-v2.md), and
[retained evidence](results/scheduling-benchmark-v2/README.md).

## Single-run comparison at baseline mesh spacing

The v3 experiment completed **13 campaigns and 156 evaluations** in approximately
20 hours 3 minutes. It retains the v2 geometries, twelve-task workloads, three
input orders and 48-core pool, changing only the global and slot mesh spacings
to 0.125 mm and 0.0625 mm. Each configuration ran once; the following times are
individual observations in minutes, without campaign averages or error bars.
The reported scheduling comparison includes 12 campaigns using six slots and
eight threads per task. The extra alternative-allocation campaign remains
in the [supplementary test](report/scheduling-benchmark-v3/report.md#supplementary-allocation-test), outside the main conclusions.

| Input order | Batch | Static block | Static cyclic | Dynamic FIFO |
|---|---:|---:|---:|---:|
| grouped | 78.22 | 101.99 | 79.28 | 77.32 |
| interleaved | 107.44 | 98.83 | 108.86 | 95.15 |
| shuffled | 100.65 | 91.45 | 79.63 | 99.57 |

Dynamic reduced makespan relative to batch by 1.1%, 11.4% and 1.1%, respectively.
It reduced grouped makespan by 24.2% relative to static block, while static
cyclic had the lowest observed time for the single fixed shuffled permutation
tested. No additional shuffled permutations were sampled on either mesh, so this
ranking does not establish which policy is usually best for random input orders.
The finer mesh does not reproduce every coarse-grid policy ranking or benefit.

All 312 reference/silicon solves passed their stopping checks; raw inputs and
objective records were audited. The strict 0.01% objective-consistency check
failed with a maximum relative difference of 0.01735%, retained in the report.
One run per configuration cannot establish statistical superiority. The baseline
mesh spacing does not establish mesh convergence or restore the original
baseline geometry.

See the [completed report and English figures](report/scheduling-benchmark-v3/report.md),
[v3 protocol](docs/scheduling-study-v3.md), and
[retained evidence](results/scheduling-benchmark-v3/README.md).
