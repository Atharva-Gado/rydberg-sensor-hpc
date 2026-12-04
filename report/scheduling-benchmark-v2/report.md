# Extended scheduling benchmark

Scheduling measurements on coarse, unvalidated rail geometries; no physical design conclusions.

26 sequential campaigns, 312 successful independent evaluations. CPU budget: 48. Each evaluation runs reference and silicon solves without a result cache.

The scheduling comparison includes 24 campaigns at the primary allocation. Alternative-allocation runs are shown separately as a supplementary test, outside the main scheduling conclusions. The numerical audit covers the full retained archive. Only one fixed shuffled permutation was tested and reused across meshes; repeated coarse runs do not sample additional random orders. Shuffled-case rankings apply only to this permutation.

| Order | Slots × threads | Policy | Repeats | Mean ± SD (s) | Min–max (s) | CPU utilization | Slot utilization |
|---|---:|---|---:|---:|---:|---:|---:|
| grouped | 6 × 8 | batch | 2 | 199.06 ± 0.74 | 198.54–199.58 | 42.6% | 74.7% |
| grouped | 6 × 8 | dynamic | 2 | 160.49 ± 2.79 | 158.52–162.47 | 53.6% | 93.8% |
| grouped | 6 × 8 | static-block | 2 | 250.77 ± 0.06 | 250.73–250.81 | 34.3% | 60.1% |
| grouped | 6 × 8 | static-cyclic | 2 | 201.14 ± 9.07 | 194.72–207.55 | 43.2% | 76.3% |
| interleaved | 6 × 8 | batch | 2 | 262.31 ± 15.64 | 251.25–273.37 | 34.0% | 59.8% |
| interleaved | 6 × 8 | dynamic | 2 | 227.38 ± 27.31 | 208.07–246.70 | 40.5% | 71.6% |
| interleaved | 6 × 8 | static-block | 2 | 247.19 ± 0.73 | 246.68–247.71 | 34.2% | 59.9% |
| interleaved | 6 × 8 | static-cyclic | 2 | 255.36 ± 11.35 | 247.33–263.38 | 35.5% | 62.8% |
| shuffled | 6 × 8 | batch | 2 | 250.99 ± 8.59 | 244.91–257.06 | 34.4% | 60.5% |
| shuffled | 6 × 8 | dynamic | 2 | 215.27 ± 0.14 | 215.16–215.37 | 39.9% | 69.9% |
| shuffled | 6 × 8 | static-block | 2 | 207.41 ± 11.01 | 199.63–215.19 | 43.1% | 76.3% |
| shuffled | 6 × 8 | static-cyclic | 2 | 229.19 ± 54.54 | 190.62–267.75 | 43.2% | 76.8% |

## Observed comparisons

Positive percentages below mean dynamic had a shorter mean makespan; negative values mean it was slower. These are ratios of two-trial means, not confidence intervals. Per-repeat paired comparisons are retained in `comparison.json`.

| Order | Dynamic vs batch | Dynamic vs static block | Dynamic vs static cyclic | Lowest observed mean |
|---|---:|---:|---:|---|
| grouped | +19.4% | +36.0% | +20.2% | dynamic |
| interleaved | +13.3% | +8.0% | +11.0% | dynamic |
| shuffled | +14.2% | -3.8% | +6.1% | static-block |

Measured task CPU time and stopping-step counts can change between runs despite identical inputs and stopping criteria. The measured makespan differences include those effects and contention; they do not isolate dispatch overhead alone. See `trials.csv` for CPU seconds and `evaluations.csv` for per-evaluation runtimes and stopping steps.

## Largest matched-task timing differences

These compare identical inputs under the same policy, order and CPU allocation in the two repetitions. CPU seconds measure processor time, not an instruction count. A slower run can have fewer solver steps; stop-step variation alone therefore need not explain the timing difference. CPU frequency and background contention were not independently controlled or profiled, so their separate contributions cannot be established.

| Order / policy / slots × threads | Case | Wall time r1 / r2 (s) | CPU time r1 / r2 (s) | Silicon steps r1 / r2 |
|---|---|---:|---:|---:|
| shuffled / static-cyclic / 6 × 8 | L10_W2p5_r01 | 193.88 / 121.07 | 854.55 / 566.69 | 22515 / 24485 |
| shuffled / static-cyclic / 6 × 8 | L10_W2p5_r02 | 170.00 / 120.96 | 764.28 / 566.94 | 22682 / 24370 |
| shuffled / static-cyclic / 6 × 8 | L8_W2_r02 | 110.63 / 72.81 | 483.73 / 333.32 | 13190 / 13635 |
| shuffled / static-cyclic / 6 × 8 | L8_W2_r01 | 117.58 / 80.82 | 515.50 / 371.56 | 12325 / 15475 |
| shuffled / static-cyclic / 6 × 8 | L6_W1p5_r02 | 70.12 / 40.58 | 290.42 / 176.33 | 6415 / 6565 |

## Supplementary allocation test

As a side experiment, dynamic FIFO also ran with 12 slots and four threads per task. Both allocations use the same 12 tasks, one fixed shuffled permutation and a 48-core budget. With 12 slots, all 12 tasks can start without waiting for a slot. These measurements are recorded separately and are not used in the main scheduling conclusions or to recommend an allocation.

| Slots × threads | Runs | Makespan (min; mean if repeated) |
|---|---:|---:|
| 6 × 8 | 2 | 3.59 |
| 12 × 4 | 2 | 2.72 |

![Supplementary allocation test](resources.png)

## Numerical checks

Strict 0.01% objective consistency: **FAIL**; maximum difference 0.12138%. Reference is the first observed value for the same case ID. Solver stop checks and finite positive objectives are required for every evaluation.
No tolerance was changed to fit observations. A failed objective consistency check permits timing-only reporting with an explicit override, not numerical-equivalence claims.

## Interpretation and limits

Static-block assigns contiguous private queues; static-cyclic assigns round-robin private queues. Neither has a wave barrier or work stealing. Batch waits for every task in each wave. Dynamic refills any free slot from the shared FIFO.
Orders contain identical cases; each geometry is independently re-evaluated. Pilot durations only construct stress-test orders and do not guide the dynamic scheduler. Policy order is randomized with a recorded seed, then reversed for the second repetition.
Reported scheduling comparisons hold CPU affinity, host, runtime, solver, controller, workload, threads and simultaneous slots fixed.
The CPU pool is pinned but not reserved against other users. Load averages are recorded before/after each trial. Threading, memory contention, thermal state and stopping-timestep variation affect runtimes as well as scheduling.
Two repetitions show observed variation, not a reliable confidence interval. These selected coarse workloads do not establish performance for all geometries or fine meshes.
Queue waits are application queue waits, not cluster queue delays. No Slurm, CHTC or GPU speedup is measured. Slot occupancy and measured CPU utilization are different metrics.
The existing v1 serial baseline remains a separate experiment; its speedups must not be combined numerically with this study.

![Policy comparison](policies.png)

![Task runtime variation](task-runtimes.png)

![Task timeline](timeline.png)
