# HFSS Parameter-Sweep Implementation Plan

## Aim

Automate geometry variations of the lab's HFSS model, run independent
simulation cases concurrently, and compare their sensor-performance
metrics and total computational time.

We will build on the existing research workflow:
https://github.com/JMillin/Biehler-Research

## Current status

- Team repository created.
- Awaiting the baseline HFSS/Workbench project and its dependencies.
- Simulation automation and cluster execution are not yet validated.

## Inputs needed from the lab

- Working project, associated files, and Ansys version.
- Existing automation and cluster submission scripts.
- Geometry parameter names, units, ranges, and constraints.
- Solver setup, mesh/convergence settings, and frequency range.
- Definition of the sensing region and performance metrics.
- Reference results for a baseline case.
- Confirmation of permitted compute locations and license concurrency.

## Planned workflow

1. Reproduce the baseline simulation without changing its settings.
2. Automate one case: set parameters, solve, and export metrics.
3. Generate independent case folders from a parameter table.
4. Run a small sequential sweep and verify its results.
5. Run the same cases concurrently within resource and license limits.
6. Collect results, failures, and timings into a summary table.

Each case will have its own project copy and output directory.
The original lab project will remain unchanged.

## Proposed automation components

- Case generator: read parameters and prepare isolated case folders.
- Case runner: apply parameters, launch the solve, and export results.
- Submission wrapper: request resources and launch cases on the
  confirmed computing platform.
- Result collector: combine metrics, runtime, and completion status.

The scripting interface will be selected after inspecting the
existing project and installed Ansys environment.

## Verification

- Compare the automated baseline with the lab's reference result.
- Confirm that parameter changes produce the intended geometry.
- Check solver convergence and exported metric definitions.
- Compare sequential and concurrent results using agreed tolerances.
- Flag failed cases rather than treating missing results as valid data.

## Performance study

Use the same fixed set of cases for sequential and concurrent runs.

Record:
- Number of simultaneous simulations.
- CPUs and memory allocated per simulation.
- Software version and solver settings.
- Per-case runtime and total campaign completion time.
- Queue wait time separately from execution time.
- Completed cases per unit time and failed-case count.

Campaign speedup = sequential campaign time / concurrent campaign time.
