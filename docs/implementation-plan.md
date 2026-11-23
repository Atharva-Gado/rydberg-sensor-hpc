# openEMS Simulation and Optimization Plan

Repository note, 2026-11-22: the search controller lives in `optimization/adaptive/`. Synthetic search and the injected openEMS interface have been checked. Physical approval and cluster execution have not. Euler fake Slurm tools are a separate development path in `scripts/sweep.py` and `slurm/`. They are not the openEMS scheduler. The design steps below are unchanged.

## Aim

Automate electromagnetic simulations of glass vapor-cell geometries for
Rydberg quantum sensors using openEMS and CHTC. Compare predefined
parameter sweeps with adaptive design search, including the effects of
dynamic scheduling on computational performance.

Research background:
https://github.com/JMillin/Biehler-Research

## Required Inputs

- Baseline geometry, materials, excitation, and boundary conditions.
- Geometry parameter names, units, ranges, and constraints.
- Frequency range, mesh settings, and convergence criteria.
- Sensing-region definition and optimization objective.
- Available reference results for model validation.
- CHTC execution environment and resource limits.

## Implementation Workflow

1. Build and validate a baseline openEMS model.
2. Automate one case: set parameters, solve, and export metrics.
3. Generate isolated case directories from a parameter table.
4. Verify a small sequential sweep.
5. Execute independent cases concurrently on CHTC.
6. Implement a dynamic work queue that replenishes available capacity.
7. Connect adaptive search to select candidates using completed results.
8. Collect metrics, resource usage, failures, and timings.

Each simulation will use its own working directory.
The baseline model will remain unchanged.

## Software Components

- **Case generator:** validate parameters and prepare case directories.
- **Case runner:** generate the model, execute openEMS, and export results.
- **Scheduler:** manage submissions, concurrency limits, and job states.
- **Adaptive search:** propose new designs from completed evaluations.
- **Result collector:** consolidate objectives, convergence, and timing data.

The runner will accept a parameter set and return a case identifier,
performance metric, convergence status, runtime, and any error details.

## Verification

- Check mesh convergence for the baseline model.
- Compare with available reference results under equivalent physical settings.
- Confirm parameter changes produce valid, intended geometries.
- Verify sensing-region and objective calculations.
- Compare sequential and concurrent outputs within agreed tolerances.
- Record failed or unconverged cases explicitly; never treat them as valid results.

## Performance Study

Compare three configurations:

1. Predefined designs executed in fixed batches.
2. The same predefined designs executed with dynamic scheduling.
3. Adaptive design selection combined with dynamic scheduling.

Keep parameter bounds, solver accuracy, evaluation budgets, and total
resource limits consistent. Count initial exploratory evaluations within
the adaptive-search budget and record failed attempts separately.

Measure:

- Best objective value versus completed evaluations and elapsed time.
- Total campaign completion time.
- Completed simulations per unit time.
- Allocated-resource utilization.
- Per-case runtime and peak memory usage, where available.
- Queue wait time separately from execution time.
- Failure count and retry cost.

For a fixed set of designs, also test the trade-off between CPUs per
simulation and the number of concurrent simulations.

Campaign speedup is the sequential execution time divided by concurrent
execution time for the same cases. Adaptive-search benefits will be
reported separately as design quality achieved within a fixed budget.