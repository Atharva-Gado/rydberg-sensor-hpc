# Scheduling experiment results summary

On the selected coarse openEMS workload, dynamic FIFO reduced mean completion
time by 13.3–19.4% relative to fixed batches across the three specific input
orders tested. Static block had the lowest mean for the one fixed shuffled
permutation. Each configuration has two repetitions of the same task order;
these repetitions do not sample different random permutations.

## Implementation and scope

Chenchen's scheduling contribution includes a persistent simulation task queue,
bounded concurrent execution, task states and failure handling, restart support,
CPU affinity, four comparison policies, and reproducible benchmark reporting.
Every task calls the existing paired openEMS evaluator and runs fresh reference
and silicon simulations. No simulation results are reused from a cache.

The experiments run on a Linux server using 48 physical CPU cores across two
sockets. They measure application-level scheduling of CPU simulations. They do
not measure Slurm or CHTC queue behavior, GPU acceleration, or adaptive search.
Lee's search algorithm did not select this benchmark's candidate geometries.

## Workload and experimental controls

Six geometries were handpicked and screened with real simulations for successful
completion, manageable duration, and runtime diversity. This is a small workload
for scheduling comparisons, not an exhaustive sample of the design space or a
set of approved physical optimization bounds.

| Label | Length (mm) | Rail width (mm) | Eight-thread pilot time (s) |
|---|---:|---:|---:|
| A | 4 | 1.5 | 28.6 |
| B | 6 | 1.5 | 40.6 |
| C | 8 | 1.5 | 68.7 |
| D | 8 | 2.0 | 76.7 |
| E | 10 | 2.0 | 129.2 |
| F | 10 | 2.5 | 118.0 |

All use a 2 mm gap, 1.5 mm height, 1.5 mm global mesh, 0.25 mm slot mesh,
37.4 GHz center frequency, a 60000-step ceiling, and the same `1e-5` energy
stopping criterion. Pilot measurements select the workload and are excluded
from the formal performance results. No fine-model or fine-mesh experiments
are included; those require explicit approval.

Each campaign contains two fresh evaluations of each geometry, giving 12 tasks.
The complete campaign is then repeated twice for each configuration.

| Input order | Sequence | Purpose |
|---|---|---|
| Grouped | E E F F D D C C B B A A | Concentrate long tasks at the front |
| Interleaved | A B C D F E A B C D F E | Repeat a short-to-long pattern |
| Shuffled | F B D A C A C F D E B E | Test a fixed random permutation |

The workload shuffle uses seed 759. Configuration execution order is shuffled
with seed 760 and reversed for the second repetition. All matched policy
comparisons use identical ordered inputs, the same CPU pool, and the same
simulation software. Campaigns run sequentially without overlapping each other.
CPU affinity fixes the pool but does not reserve it against other users.

The reported study comprises 4 policies × 3 orders × 2 repetitions:
**24 campaigns and 288 evaluations**. Two additional allocation
campaigns are shown separately as a supplementary test, outside the main
scheduling conclusions.
The full archive contains 26 campaigns and 312 evaluations.

## Scheduling policies

A slot runs one evaluation at a time. The main comparison uses six slots, with
eight solver threads per evaluation. The examples below number tasks by their
position in the input queue, from 1 to 12.

| Policy | Assignment and next-task rule |
|---|---|
| Batch | Launch tasks 1–6; wait for all six before launching tasks 7–12 |
| Static block | Preassign consecutive pairs: slot 1 gets 1 then 2, slot 2 gets 3 then 4, and so on |
| Static cyclic | Preassign tasks round-robin: slot 1 gets 1 then 7, slot 2 gets 2 then 8, and so on |
| Dynamic FIFO | Whenever a slot becomes free, give it the next task from the shared queue |

Static policies advance independently within each slot, without a wave barrier
or work stealing. The dynamic scheduler receives no pilot runtime estimates.

## Main scheduling results

The metric is makespan: wall-clock time to complete all 12 evaluations. Values
are **mean ± sample standard deviation in seconds**, with two repetitions per
cell. Lower is better. All cells use **6 slots × 8 threads = 48 physical cores**.

| Input order | Batch | Static block | Static cyclic | Dynamic FIFO |
|---|---:|---:|---:|---:|
| Grouped | 199.06 ± 0.74 | 250.77 ± 0.06 | 201.14 ± 9.07 | 160.49 ± 2.79 |
| Interleaved | 262.31 ± 15.64 | 247.19 ± 0.73 | 255.36 ± 11.35 | 227.38 ± 27.31 |
| Shuffled | 250.99 ± 8.59 | 207.41 ± 11.01 | 229.19 ± 54.54 | 215.27 ± 0.14 |

Mean makespan reduction is calculated as
`100 × (baseline mean − dynamic mean) / baseline mean`.

| Input order | Dynamic vs batch | Dynamic vs static block | Dynamic vs static cyclic |
|---|---:|---:|---:|
| Grouped | +19.4% | +36.0% | +20.2% |
| Interleaved | +13.3% | +8.0% | +11.0% |
| Shuffled | +14.2% | -3.8% | +6.1% |

Dynamic had the lowest observed mean for grouped and interleaved inputs. Static
block had the lowest mean for the single fixed shuffled permutation tested; dynamic was 3.8% slower there.
These observations support testing multiple input orders rather than claiming
a universally best scheduler. They describe end-to-end execution, including
solver variability and resource contention, rather than isolating dispatch cost.

For grouped inputs, slot occupancy increased from 74.7% with batch execution to
93.8% with dynamic FIFO, while measured CPU utilization increased from 42.6% to
53.6%. Occupied slots and busy CPU cores are distinct metrics: a running task
does not necessarily keep every allocated core busy throughout its execution.

![Policy comparison with observed minimum and maximum](policies.png)

## Supplementary allocation test

As a side experiment, dynamic FIFO also ran with 12 slots and four threads per
task. Both configurations use the same 12 tasks, one fixed shuffled permutation,
and a 48-core budget. With 12 slots, all 12 tasks can start without waiting for
a slot. These measurements are recorded separately and are not used in the main
scheduling conclusions or to recommend an allocation.

| Slots × threads | Runs | Mean makespan (min) |
|---|---:|---:|
| 6 × 8 | 2 | 3.59 |
| 12 × 4 | 2 | 2.72 |

![Supplementary allocation test](resources.png)

## Validation and interpretation

All 312 formal evaluations completed successfully, and all 624 solves passed
their configured stopping checks. The final software test suite passed all
26 tests. Input snapshots and raw objective records were audited against the
recorded campaign results.

The strict objective-consistency check nevertheless **failed**: the maximum
relative difference was **0.1214%**, above the predeclared **0.01%** threshold.
The reference is the first observed objective for the same case ID. The report
retains this failure and uses an explicit override only to report timing results.
No numerical equivalence or mesh-converged physical accuracy is established.

Timing variation is material. For example, static cyclic on shuffled inputs took
190.62 and 267.75 seconds in its two repetitions. A matched task took 121.07 and
193.88 seconds, with fewer solver steps in the slower run. Stopping-step changes
alone therefore do not explain all variation. CPU frequency and background
contention were not independently controlled or profiled. Two repetitions support
descriptive comparisons, not tight confidence intervals or statistical superiority.

The earlier v1 serial benchmark uses a different workload and resource budget.
Its serial speedup numbers must remain separate from this v2 comparison.

## Presentation wording

We implemented and benchmarked an application-level scheduler for independent
openEMS simulations. On six selected coarse geometries, dynamic FIFO reduced
mean makespan by 13–19% relative to fixed batches across three task orders.
Static block had the lowest mean for the single fixed shuffled permutation
tested. Both repetitions reused that permutation, so this is not evidence of a
general advantage on random inputs. These are descriptive scheduling results from
two repetitions per configuration; objective consistency exceeded the preset
tolerance, so they do not establish physical or numerical equivalence.

## Report files and figures

| File | Contents |
|---|---|
| [Full report](report.md) | All means, variability, utilization, and matched-task examples |
| [Parameter protocol](../../docs/scheduling-study-v2.md) | Settings, screening, seeds, controls, and commands |
| [Machine-readable comparison](comparison.json) | Aggregates, paired comparisons, consistency checks, and source hashes |
| [Campaign measurements](trials.csv) | One row per formal campaign |
| [Task measurements](evaluations.csv) | One row per evaluation, including CPU time and stopping steps |
| [Retained evidence](../../results/scheduling-benchmark-v2/README.md) | Raw records, solver logs, verification, and pilot outcomes |
| [Policy figure](policies.png) | Makespan comparison across policies and orders |
| [Supplementary allocation figure](resources.png) | Recorded side experiment with two slot/thread configurations |
| [Task runtime figure](task-runtimes.png) | Observed runtime variation across geometries |
| [Time-slot figure](timeline.png) | Grouped workload, first repetition, all four policies |
