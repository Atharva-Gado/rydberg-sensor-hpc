# Original mesh spacing scheduling experiment

Current reporting scope: the main scheduling comparison and conclusions use
six slots with eight threads per task. Alternative-allocation measurements and
figures are shown separately as a supplementary test, outside the main
conclusions. The frozen execution plan and raw archive remain unchanged.

Only one shuffled permutation was tested, with seed 759, and it was reused on
both meshes. Coarse repetitions repeat the same permutation; they do not sample
additional random task orders. Conclusions about the shuffled case apply only
to that specific permutation.

The user authorized this finer-grid experiment on November 27 2026: keep the
six geometries, 12-task workload, three task orders, four scheduling policies,
and 48-core budget from v2, but run each configuration only once. The plan has
13 campaigns and 156 evaluations, including one alternative allocation of
12 slots × 4 threads. Each evaluation includes reference and silicon solves.

## Controlled changes

| Setting | Coarse v2 | This experiment |
|---|---:|---:|
| Global mesh step | 1.5 mm | 0.125 mm |
| Slot mesh step | 0.25 mm | 0.0625 mm |
| Main allocation | 6 slots × 8 threads | 6 slots × 8 threads |
| Physical CPU pool | CPU IDs 0–47 | CPU IDs 0–47 |
| Campaign repetitions | 2 | 1 |

The two mesh spacings match `configs/slot_baseline.json`. This does not restore
the original 20 mm length or 0.5 mm gap: the six selected v2 geometries, 2 mm
gap, sampling regions, air/source clearances, material and excitation remain
unchanged. The 60000-step ceiling and `1e-5` energy stopping criterion also
remain unchanged. The only input-field differences from v2 are
`numerics.mesh_step_mm` and `numerics.slot_mesh_step_mm`.

The twelve tasks still contain two occurrences of each geometry to preserve
workload size; each occurrence is freshly solved. There are no repeated
campaigns, averaged campaign times, error bars, or confidence intervals.

Exact task orders and the first v2 repetition's shuffled configuration order
are retained. Orders are based on the coarse pilot; a grouped order is not
assumed to rank true fine-grid runtimes correctly. The scheduler receives no
runtime estimates. Fine and coarse configurations use the same task IDs.

## Execution and validation

The frozen plan is [benchmarks/scheduling-v3/plan.json](../benchmarks/scheduling-v3/plan.json).
Each evaluation has a two-hour wall-clock cap, and each campaign has a five-hour
cap. These caps do not relax the energy or timestep stopping checks. A failed
or interrupted campaign stops the study and remains in the evidence; it is not
silently rerun or removed from the results.

```bash
bash scripts/local_env.sh python3 scripts/run_scheduling_study.py \
    benchmarks/scheduling-v3/plan.json --output runs/scheduling-v3-study
```

The analysis compares observed makespan, throughput, CPU utilization, slot
occupancy and queue waiting time under equal resources. A direct comparison
with v2 repetition 1 uses one observed run on each mesh; v2's two-run summary
remains separate. Comparisons must use the measured outcomes even if the
ordering of policies changes relative to the coarse experiment.

The objective consistency check retains its 0.01% threshold. Reporting an
exceedance requires an explicit timing-only override and retains the failed
check. No equality of fine and coarse objectives is required or claimed.
Restoring baseline mesh spacing does not establish mesh convergence or physical
model validity. CPU affinity is not an exclusive reservation, and a single
campaign per configuration cannot quantify repeat-to-repeat variation.

The earlier coarse-only constraint remains applicable to other experiments;
this authorization covers the specified v3 study.

## Automatic reporting

`scripts/finish_single_run_study.py` watches the study without launching any
additional simulations. On normal completion it audits every raw input, objective
and stopping-check record, compares with v2 repetition 1, writes the single-run
report, and exports compact evidence with SHA-256 checksums. On a failed or
interrupted study it retains terminal evidence without creating a successful
performance report. It never retries a failed campaign.

The server's delivery status is `logs/scheduling-v3/finalization.json`.
Both study and finalization completed successfully. The outputs are
[the report and figures](../report/scheduling-benchmark-v3/report.md) and
[retained evidence](../results/scheduling-benchmark-v3/README.md). All 156
evaluations passed the raw-input/objective-record and solver-stopping audits.
The strict objective-consistency check remains **FAIL** at a maximum relative
difference of 0.01735%, against the unchanged 0.01% threshold.

For a fresh local report with optional English plots after downloading the
evidence:

```bash
python3 scripts/report_single_run_study.py results/scheduling-benchmark-v3/study \
    --coarse-study results/scheduling-benchmark-v2/study \
    --output report/scheduling-benchmark-v3-with-plots --plots
```

If the strict objective check fails, `--allow-objective-drift` permits a flagged
timing-only report. The automated finalizer uses that override only after the
strict check reports an objective-consistency failure; other validation failures
remain fatal.
