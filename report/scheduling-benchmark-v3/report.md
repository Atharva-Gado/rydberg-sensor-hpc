# Original mesh spacing scheduling results

Single-run CPU scheduling comparison at the original baseline mesh spacing; six selected geometries retained from the coarse study, without physical convergence validation.

13 campaigns; 156 successful evaluations; 48 physical CPU cores. Each configuration was executed once. All reported campaign times are individual observations, without repeated-run averages or error bars.

Global and slot mesh spacings are 0.125 mm and 0.0625 mm. Only these two input fields differ from the coarse study. The six handpicked geometries and exact input orders are unchanged; coarse pilot rankings may not rank fine-grid runtimes correctly.

The scheduling comparison includes 12 campaigns at six slots and eight threads per task. Alternative-allocation runs are shown separately as a supplementary test, outside the main scheduling conclusions. The numerical audit covers the full retained archive. Only one fixed shuffled permutation was tested and reused across meshes; repeated coarse runs do not sample additional random orders. Shuffled-case rankings apply only to this permutation.

## Observed performance

| Order | Slots × threads | Policy | Makespan (min) | CPU utilization | Slot occupancy | Throughput (tasks/h) | Queue wait (s/task) |
|---|---:|---|---:|---:|---:|---:|---:|
| grouped | 6 × 8 | batch | 78.22 | 66.4% | 88.8% | 9.21 | 1556.21 |
| grouped | 6 × 8 | dynamic | 77.32 | 68.1% | 92.6% | 9.31 | 1467.23 |
| grouped | 6 × 8 | static-block | 101.99 | 50.0% | 67.2% | 7.06 | 1037.05 |
| grouped | 6 × 8 | static-cyclic | 79.28 | 66.3% | 90.4% | 9.08 | 1475.56 |
| interleaved | 6 × 8 | batch | 107.44 | 49.0% | 68.3% | 6.70 | 1590.86 |
| interleaved | 6 × 8 | dynamic | 95.15 | 53.4% | 71.7% | 7.57 | 938.61 |
| interleaved | 6 × 8 | static-block | 98.83 | 51.0% | 68.4% | 7.29 | 953.90 |
| interleaved | 6 × 8 | static-cyclic | 108.86 | 49.6% | 69.8% | 6.61 | 1177.31 |
| shuffled | 6 × 8 | batch | 100.65 | 50.6% | 67.9% | 7.15 | 1511.12 |
| shuffled | 6 × 8 | dynamic | 99.57 | 53.8% | 74.2% | 7.23 | 921.20 |
| shuffled | 6 × 8 | static-block | 91.45 | 58.4% | 80.5% | 7.87 | 1149.06 |
| shuffled | 6 × 8 | static-cyclic | 79.63 | 64.7% | 89.3% | 9.04 | 884.35 |

## Dynamic versus fixed assignment

Positive reductions indicate shorter dynamic makespan. Negative reductions indicate longer dynamic makespan. All comparisons below use six slots and eight threads per task.

| Order | Dynamic vs batch | Dynamic vs static block | Dynamic vs static cyclic | Lowest observed time |
|---|---:|---:|---:|---|
| grouped | +1.1% | +24.2% | +2.5% | dynamic |
| interleaved | +11.4% | +3.7% | +12.6% | dynamic |
| shuffled | +1.1% | -8.9% | -25.0% | static-cyclic |

## Comparison with coarse repetition 1

Both columns contain individual runs, with no averaging across coarse repetitions. The mesh change affects solver workload and numerical results; ratios are not scheduling speedups.

| Configuration | Coarse r1 (min) | Original mesh (min) | Fine / coarse time |
|---|---:|---:|---:|
| r1-interleaved-batch-w6-t8 | 4.19 | 107.44 | 25.66× |
| r1-interleaved-dynamic-w6-t8 | 4.11 | 95.15 | 23.14× |
| r1-shuffled-static-block-w6-t8 | 3.59 | 91.45 | 25.50× |
| r1-interleaved-static-cyclic-w6-t8 | 4.39 | 108.86 | 24.80× |
| r1-shuffled-static-cyclic-w6-t8 | 4.46 | 79.63 | 17.84× |
| r1-shuffled-batch-w6-t8 | 4.28 | 100.65 | 23.49× |
| r1-grouped-batch-w6-t8 | 3.33 | 78.22 | 23.52× |
| r1-grouped-dynamic-w6-t8 | 2.71 | 77.32 | 28.56× |
| r1-shuffled-dynamic-w6-t8 | 3.59 | 99.57 | 27.74× |
| r1-interleaved-static-block-w6-t8 | 4.13 | 98.83 | 23.94× |
| r1-grouped-static-block-w6-t8 | 4.18 | 101.99 | 24.40× |
| r1-grouped-static-cyclic-w6-t8 | 3.25 | 79.28 | 24.43× |

## Supplementary allocation test

As a side experiment, dynamic FIFO also ran with 12 slots and four threads per task. Both allocations use the same 12 tasks, one fixed shuffled permutation and a 48-core budget. With 12 slots, all 12 tasks can start without waiting for a slot. These measurements are recorded separately and are not used in the main scheduling conclusions or to recommend an allocation.

| Slots × threads | Runs | Makespan (min; mean if repeated) |
|---|---:|---:|
| 6 × 8 | 1 | 99.57 |
| 12 × 4 | 1 | 84.32 |

![Supplementary allocation test](resources.png)

## Validation and limitations

Raw inputs, objectives and both solver stopping checks passed for every evaluation. Strict within-study objective consistency: **FAIL**; maximum relative difference 0.01735%, threshold 0.01%. Reference values are the first observed objective for each case ID. An override preserves any failed check and only permits timing analysis.

A single run per configuration cannot establish statistical superiority or repeatability. The CPU pool is pinned but not exclusively reserved; background load, CPU frequency, contention and stopping-step changes can affect timing. The baseline mesh spacings are restored without claiming physical convergence, numerical equivalence, or original baseline geometry. No equality between fine and coarse objectives is assumed. Slot occupancy differs from CPU utilization. This is application-level CPU scheduling, not Slurm/CHTC queue timing or GPU acceleration.

![Policy comparison](policies.png)

![Time-slot diagram](timeline.png)
