# Complete scheduling results

The project reproduced the existing single-task openEMS baseline, implemented a
persistent simulation queue, and completed three scheduling studies covering
**42 campaigns, 480 successful evaluations and 960 reference/silicon solves**.
These archival totals exclude baseline validation, smoke tests, and exploratory
pilots. The reported scheduling results include 39 campaigns and 444 evaluations;
three additional campaigns are reported separately as a supplementary allocation
test, outside the main scheduling comparisons and conclusions.

Dynamic FIFO reduced observed completion time relative to fixed batches in the
matched comparisons tested, but it was not the fastest policy for every tested
order. For the one fixed shuffled permutation, static block had the lowest
coarse two-run mean and static cyclic had the lowest baseline-mesh observation.
Only one shuffled permutation was tested and reused on both meshes; no inference
about typical performance over random task orders is supported.

## Contribution and execution environment

The scheduling component provides persistent task states, bounded concurrency,
CPU affinity, failure records, explicit retry/restart handling, and measurements
of makespan, throughput, CPU utilization, slot occupancy and queue waiting time.
The study driver freezes inputs and settings, prevents overlapping campaigns,
and stops on a failed measurement. Reporting validates workload identity,
resources, execution software and raw results before presenting comparisons.

Experiments used the existing paired openEMS evaluator on an x86 Linux server
with two Intel Xeon Platinum 8260 CPUs. The native runtime uses openEMS 0.0.35,
CSXCAD 0.6.2 and Octave 6.4.0. The expanded studies pinned 48 distinct physical
cores across two sockets. Affinity did not reserve those cores against other
users. No GPU, Slurm or CHTC scheduling performance was measured.

## Baseline reproduction

The original geometry and mesh were preserved for single-task validation.
All five stored field metrics matched Gado's committed baseline exactly at JSON
precision. Mean field enhancement was **3.8667627115443817**. The local run used
eight solver threads; the reference result used two.

The original postprocessing attempt failed because of an Octave extension path.
After correcting that path, saved fields were reprocessed and both solver
stopping conditions were rechecked. The approximately **32.54-minute active
evaluation time** includes recovered postprocessing but excludes diagnosis and
repair downtime. It is not uninterrupted turnaround time or a cross-host speedup.

See [baseline validation and recovery](../../docs/local-validation.md) and
[the exact metric comparison](../../results/local-validation-20261122/validation.recovered.json).

## Study design

| Study | Workload per campaign | Global / slot mesh (mm) | Resource allocation | Runs per configuration | Campaigns | Evaluations |
|---|---|---|---|---:|---:|---:|
| v1 initial demonstration | Two geometries, two occurrences each | 0.5 / 0.0625 | 8-core pool; parallel policies use 2 slots × 4 threads | 1 | 3 | 12 |
| v2 coarse study | Six geometries, two occurrences each | 1.5 / 0.25 | 6 × 8 | 2 | 24 | 288 |
| v3 baseline mesh study | Same twelve-task workload and orders as v2 | 0.125 / 0.0625 | Same as v2 | 1 | 12 | 144 |

Each occurrence performs fresh reference and silicon solves, without cached
results. Two occurrences of a geometry within one campaign are not two campaign
repetitions. v1 uses different geometry and resources, so its speedups must not
be combined with v2/v3 as one scaling curve.

The v2/v3 candidates were handpicked and screened for manageable runtime and
task heterogeneity. They were not selected by adaptive search and are not
approved physical optimization bounds.

| Label | Length (mm) | Rail width (mm) | Eight-thread coarse pilot time (s) |
|---|---:|---:|---:|
| A | 4 | 1.5 | 28.6 |
| B | 6 | 1.5 | 40.6 |
| C | 8 | 1.5 | 68.7 |
| D | 8 | 2.0 | 76.7 |
| E | 10 | 2.0 | 129.2 |
| F | 10 | 2.5 | 118.0 |

Shared v2/v3 settings include a 2 mm gap, 1.5 mm height, 37.4 GHz excitation
center, a 60000-step ceiling and a `1e-5` energy stopping criterion. Only the
two mesh-spacing fields change in v3; geometry, sampling, boundaries and
excitation remain unchanged. Baseline mesh spacing does not restore the original
baseline geometry or establish physical convergence.

| Order | Task sequence |
|---|---|
| Grouped | E E F F D D C C B B A A |
| Interleaved | A B C D F E A B C D F E |
| Shuffled | F B D A C A C F D E B E |

Only one shuffled permutation was generated, using seed 759. Both coarse
repetitions reuse it, and the baseline-mesh study uses the identical permutation.
The two other orders are constructed examples, not additional random samples.
v2 configuration order uses seed 760 and
is reversed for the second repetition. v3 retains the first repetition's order.
The orders were constructed from coarse pilot durations and were not reranked
after observing finer-grid results. The scheduler receives no runtime estimates.

## Scheduling policies

| Policy | Behavior |
|---|---|
| Serial | Run one complete evaluation at a time |
| Batch | Launch a wave and wait for every task before starting the next wave |
| Static block | Preassign consecutive portions of the input queue to slots |
| Static cyclic | Preassign tasks round-robin across slots |
| Dynamic FIFO | Give the next queued task to whichever slot becomes free |

Static policies have private queues, no wave barrier, and no work stealing.
They correspond to the partitioning ideas of static loop scheduling, while
dynamic FIFO corresponds to dynamic self-scheduling with one task per dispatch.
The implementation operates on complete simulation processes rather than
OpenMP loop iterations. Batch is a separate barrier-based baseline.

## v1 serial and parallel demonstration

Times below are individual campaign observations for four tasks.

| Policy | Makespan (min) | Speedup vs serial |
|---|---:|---:|
| Serial | 40.30 | 1.00× |
| Batch | 23.51 | 1.71× |
| Dynamic | 20.15 | 2.00× |

Dynamic reduced makespan by **14.3%** relative to batch in this demonstration.
The serial campaign uses one four-thread task at a time within the available
eight-core pool. Its approximately 2× parallel speedup applies only to v1.
See [v1 report](../scheduling-benchmark-v1/report.md) and the
[English task-slot diagram](../scheduling-benchmark-v1/task-slot-timeline-en.png).

## v2 coarse scheduling results

Each cell is the **mean ± sample standard deviation in minutes from two campaign
runs**, using six slots and eight threads per task. Lower makespan is better.

| Input order | Batch | Static block | Static cyclic | Dynamic FIFO |
|---|---:|---:|---:|---:|
| Grouped | 3.32 ± 0.012 | 4.18 ± 0.001 | 3.35 ± 0.151 | 2.67 ± 0.047 |
| Interleaved | 4.37 ± 0.261 | 4.12 ± 0.012 | 4.26 ± 0.189 | 3.79 ± 0.455 |
| Shuffled | 4.18 ± 0.143 | 3.46 ± 0.183 | 3.82 ± 0.909 | 3.59 ± 0.002 |

Dynamic reduced mean makespan versus batch by 19.4%, 13.3% and 14.2% for grouped,
interleaved and shuffled inputs. It reduced grouped makespan by 36.0% relative
to static block. Static block had the lowest mean for the one fixed shuffled permutation; dynamic
was 3.8% slower. Two runs and substantial timing variability do not establish
statistical superiority, especially for small differences.

## v3 baseline mesh scheduling results

Each cell is **one observed campaign time in minutes**, using six slots and
eight threads per task. There are no repeated-run averages or error bars.
The complete v3 study took approximately 20 hours 3 minutes.

| Input order | Batch | Static block | Static cyclic | Dynamic FIFO |
|---|---:|---:|---:|---:|
| Grouped | 78.22 | 101.99 | 79.28 | 77.32 |
| Interleaved | 107.44 | 98.83 | 108.86 | 95.15 |
| Shuffled | 100.65 | 91.45 | 79.63 | 99.57 |

Dynamic reduced makespan versus batch by 1.1%, 11.4% and 1.1%, respectively.
It reduced grouped makespan by 24.2% relative to static block. Static cyclic
had the lowest observed time for the one fixed shuffled permutation; dynamic took 25.0% longer than static cyclic
in that single comparison. A single run cannot establish repeatability.

![Relative policy performance on the two meshes](policy-comparison.png)

The figure normalizes each policy to batch within the same mesh and input order.
The coarse panel uses two-run means; the baseline-mesh panel uses individual
observations. A ratio below one indicates shorter completion time than batch.
This is not a cross-mesh speedup plot. Individual matched v2 repetition-1 and v3
times are retained in the [v3 report](../scheduling-benchmark-v3/report.md).

## Supplementary allocation test

As a side experiment, dynamic FIFO also ran with 12 slots and four threads per
task, using the same 12 tasks, the same fixed shuffled permutation, and the same
48-core budget. With 12 slots, all 12 tasks can start without waiting for a slot.
These measurements are recorded separately and are not used in the main
scheduling conclusions or to recommend an allocation.

| Mesh | 6 slots × 8 threads | 12 slots × 4 threads | Measurement |
|---|---:|---:|---|
| Coarse | 3.59 min | 2.72 min | Mean of two runs per configuration |
| Baseline spacing | 99.57 min | 84.32 min | One run per configuration |

![Supplementary allocation test: coarse mesh](../scheduling-benchmark-v2/resources.png)

![Supplementary allocation test: baseline mesh spacing](../scheduling-benchmark-v3/resources.png)

## Supporting metrics and interpretation

Makespan is wall-clock time to complete a campaign. Throughput counts successful
evaluations per hour. CPU utilization divides measured CPU seconds by the
configured CPU budget times makespan. Slot occupancy measures occupied slot-time
and is not equivalent to CPU utilization. Queue waiting time is measured inside
the application, not in a cluster queue.

For grouped v3 inputs, dynamic achieved 92.6% slot occupancy and 68.1% CPU
utilization, versus 67.2% and 50.0% for static block. These measurements support
the load-balance interpretation. However, solver runtime and stopping steps also
vary, so observed makespan differences cannot be assigned entirely to dispatch.
The per-campaign and per-task records linked below retain all supporting metrics.

Across the three specific orders tested, the measured policy rankings changed. Exact policy rankings and effect sizes do not transfer unchanged from
coarse to finer meshes. In the tested fixed shuffled permutation, a static partition outperformed FIFO;
this observation does not establish typical performance on randomly ordered
workloads. A dynamic queue can reduce waiting without guaranteeing the shortest
makespan for a particular task assignment.

## Numerical checks and scope of conclusions

All 480 formal evaluations completed successfully. Every formal reference and
silicon solve passed its configured stopping check. That does not imply exact
objective agreement across executions.

| Check | Maximum relative difference | Threshold | Outcome |
|---|---:|---:|---|
| Original baseline reproduction | 0% | 0.01% | PASS |
| v1 within-study consistency | 0.01691% | 0.01% | FAIL |
| v2 within-study consistency | 0.12138% | 0.01% | FAIL |
| v3 within-study consistency | 0.01735% | 0.01% | FAIL |

The consistency checks use the first observed value for each case ID, with the
serial campaign as the v1 reference. Thresholds were not relaxed to fit results.
Reports explicitly retain failed checks and permit timing-only interpretation.
The smaller v3 difference does not establish mesh convergence. Fine and coarse
objectives are not required to be equal.

The selected workload is small, CPU affinity is not an exclusive reservation,
and host contention, CPU frequency and stopping-step differences can affect
timing. Two coarse runs and one finer run per configuration support descriptive
comparisons, not general optimality or confidence intervals. No physical design
optimum, adaptive-search benefit, GPU acceleration or CHTC/Slurm queue speedup
is established by these experiments.

## Exploratory pilots

Pilots were used to select a tractable workload and are excluded from all formal
performance tables and the 480-evaluation count. Failed and interrupted records
are preserved alongside successful pilots.

| Pilot | Outcome |
|---|---|
| Initial geometries, four threads | 6 completed; approximately 62–411 seconds each |
| Initial geometries, one thread | 6 intentionally interrupted after approximately 99 seconds |
| Selected smaller geometries, four threads | 6 completed; approximately 22–147 seconds each |
| Selected smaller geometries, two threads | 4 completed; 2 hit the 180-second silicon cap |
| Selected smaller geometries, eight threads | 6 completed; approximately 29–129 seconds each |

## Local evidence and reproducibility

All reports, English figures, frozen plans, campaign states, small raw evaluator
records, solver logs and source/runtime verification records needed for this
scheduling analysis are retained locally. Large field arrays, model XML/MAT files
and installed runtime binaries remain on the server; they are not needed to
recompute the reported scheduling metrics.

The final integrated Linux test suite passed **32 tests with no skips**. Test
fixture timings are excluded from every simulation benchmark reported here.

| Material | Local entry point |
|---|---|
| Original model reproduction | [Validation records](../../results/local-validation-20261122/validation.recovered.json) |
| Initial serial/parallel comparison | [v1 report](../scheduling-benchmark-v1/report.md) |
| Coarse experiment | [v2 report](../scheduling-benchmark-v2/report.md), [protocol](../../docs/scheduling-study-v2.md), [raw evidence](../../results/scheduling-benchmark-v2/README.md) |
| Baseline-mesh experiment | [v3 report](../scheduling-benchmark-v3/report.md), [protocol](../../docs/scheduling-study-v3.md), [raw evidence](../../results/scheduling-benchmark-v3/README.md) |
| All campaign observations | [Combined JSON](all-campaigns.json) |
| Coarse timing records | [Campaigns](../scheduling-benchmark-v2/trials.csv), [evaluations](../scheduling-benchmark-v2/evaluations.csv) |
| Baseline-mesh timing records | [Campaigns](../scheduling-benchmark-v3/trials.csv), [evaluations](../scheduling-benchmark-v3/evaluations.csv) |
| Final integrated Linux tests | [Test log](../../results/scheduling-verification/final-tests.log) |

The retained archives can regenerate both expanded-study reports without running
new simulations. Checksums protect evidence files. Reporting records the strict
consistency failure when `--allow-objective-drift` is explicitly used.

## Presentation conclusion

We implemented a persistent scheduler for independent openEMS simulations and
compared fixed batches, static block/cyclic assignment and dynamic FIFO using
six slots with eight threads each. The tests cover two constructed orders and
one fixed shuffled permutation, reused across meshes. Dynamic FIFO reduced some
batch waiting and static load imbalance in these measured cases, but did not
always produce the lowest completion time. On the one shuffled permutation,
static block had the lowest coarse two-run mean and static cyclic had the lowest
baseline-mesh observation. These findings describe the tested orders; they do
not establish which strategy is usually best over random permutations. Numerical
consistency exceeded the preset tolerance, and physical convergence remains
unverified.
