# Scheduling benchmark results

Real coarse-grid openEMS scheduling experiment, not a physical optimization result.

| Strategy | Makespan (min) | Completed/hour | Speedup vs serial | Slot utilization | CPU utilization | Mean queue wait (min) | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| serial | 40.303 | 5.95 | 1.000 | 50.0% | 41.5% | 15.881 | 0 |
| batch | 23.512 | 10.21 | 1.714 | 86.1% | 71.5% | 5.956 | 0 |
| dynamic | 20.155 | 11.91 | 2.000 | 99.9% | 83.2% | 5.045 | 0 |

Dynamic refill reduced makespan by 14.3% relative to fixed batches in this workload.
The longest observed gap between a task ending and the next task being dispatched on the same slot was 201.142 seconds for fixed batches and 0.254 seconds for dynamic refill. These gaps exclude the unused tail after a slot's last task.
**The strict 0.01% objective-consistency check did not pass:** maximum relative difference 0.0169%. This report uses the explicit `--allow-objective-drift` override; it does not establish numerical equivalence.

## Individual evaluation times

Each row identifies the same input in all three campaigns. Times include both solves and postprocessing.

| Case | Rail width (mm) | Serial (min) | Fixed batches (min) | Dynamic (min) | Coarse-grid objective (serial) |
|---|---:|---:|---:|---:|---:|
| rail_2p5_r1 | 2.5 | 11.608 | 11.903 | 11.613 | 2.204539 |
| rail_2p0_r1 | 2.0 | 8.538 | 8.552 | 8.543 | 5.357053 |
| rail_2p5_r2 | 2.5 | 11.589 | 11.601 | 11.597 | 2.204539 |
| rail_2p0_r2 | 2.0 | 8.550 | 8.419 | 8.532 | 5.357053 |

## Objective and stopping records

The original tolerance remains 0.01%; it was not relaxed to fit the observations. Every evaluation passed its requested solver stopping checks.
Differences in final timestep counts also contribute to runtime variation, so the entire makespan difference cannot be attributed solely to dispatch overhead or waiting.

| Strategy | Case | Objective | Difference vs serial | Reference steps | Silicon steps | Final silicon energy (dB) |
|---|---|---:|---:|---:|---:|---:|
| serial | rail_2p5_r1 | 2.204539249 | 0.0000% | 4761 | 45448 | -50.68 |
| serial | rail_2p0_r1 | 5.357053127 | 0.0000% | 4761 | 33741 | -50.01 |
| serial | rail_2p5_r2 | 2.204539249 | 0.0000% | 4761 | 45448 | -50.68 |
| serial | rail_2p0_r2 | 5.357053127 | 0.0000% | 4761 | 33741 | -50.01 |
| batch | rail_2p5_r1 | 2.204166382 | 0.0169% | 4761 | 46621 | -50.54 |
| batch | rail_2p0_r1 | 5.357053127 | 0.0000% | 4761 | 33741 | -50.01 |
| batch | rail_2p5_r2 | 2.204539249 | 0.0000% | 4784 | 45448 | -50.68 |
| batch | rail_2p0_r2 | 5.356752986 | 0.0056% | 4761 | 33235 | -50.1 |
| dynamic | rail_2p5_r1 | 2.204539249 | 0.0000% | 4761 | 45448 | -50.68 |
| dynamic | rail_2p0_r1 | 5.357053127 | 0.0000% | 4761 | 33741 | -50.01 |
| dynamic | rail_2p5_r2 | 2.204539249 | 0.0000% | 4761 | 45448 | -50.68 |
| dynamic | rail_2p0_r2 | 5.357053127 | 0.0000% | 4761 | 33741 | -50.01 |

## Workload and controls

Execution host: `yu-lab-gpu1`; native CPU solver, with no GPU acceleration.
CPU budget: 8; per-evaluation solver threads: 4; maximum slots: 2.
The course workload uses a 0.5 mm global mesh step and a 0.0625 mm slot mesh step, with a 60000-step ceiling and a 1e-5 energy-decay threshold. Coarse-grid objectives are not physical-accuracy results.
Each geometry is evaluated twice. Every evaluation independently runs its reference and silicon solves; no reference or objective cache is reused.
Inputs, evaluator hash, CPU affinity pool, resource limits, and host identity were checked before comparison.
The serial strategy uses one slot within the same available CPU budget. All campaigns were uninterrupted and completed without failed attempts.

## Reproduce

From the configured server project directory:

```bash
bash scripts/local_env.sh python3 scripts/run_benchmarks.py \
    benchmarks/coarse/cases.json --output runs/scheduling-benchmark-repeat \
    --workers 2 --threads 4 --cpu-budget 8
```

Use a new output directory for each trial. Raw records are retained under each strategy's campaign directory.

## Metric definitions

Makespan is elapsed campaign wall time, including launches and postprocessing. Throughput counts successful evaluations.
Slot utilization divides occupied slot-seconds by configured slots × makespan. CPU utilization divides measured worker/evaluator/solver CPU seconds by CPU budget × makespan.
Queue waiting is time in this application's queue; the experiment does not measure Slurm or CHTC waiting.

## Limits

- One campaign per strategy; no confidence interval or general scheduling-optimality claim.
- Two distinct geometries repeated twice, not four independent designs.
- Coarse mesh has not been physically validated.
- Local executor queue time is not cluster queue time.
- Shared-host background load and strategy order can affect timings.
- Energy-based termination can yield different final timestep counts; task runtimes include this variation.
- The strict 0.01% objective-consistency check failed. The explicit drift override exports scheduling measurements without asserting numerical equivalence.

## Figures

![Task timeline](timeline.png)

![Performance comparison](performance.png)
