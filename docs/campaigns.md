# Batch simulation and scheduling experiments

The project now has a local campaign layer around `evaluate_slot.py`. It manages
independent parameter inputs, concurrent execution, durable status, failures,
restart recovery, measured resource usage, and matched scheduling comparisons.

## Run a workload

On the configured server, start from `~/Project/EMA759`:

```bash
bash scripts/local_env.sh python3 run_campaign.py benchmarks/coarse/cases.json \
    --output runs/my-dynamic-campaign --strategy dynamic \
    --workers 2 --threads 4 --cpu-budget 8
```

The output directory must be new. `--threads` sets the solver thread count in
each immutable input snapshot; source configuration files remain unchanged.
`--cpu-budget` must be at least `workers * threads`. Linux CPU affinity selects
nonoverlapping per-worker CPU subsets within the selected pool. Physical cores
are selected before SMT siblings where sysfs topology is available. This is
process affinity, not an exclusive reservation against other server users.

| Strategy | Behavior |
|---|---|
| `serial` | One active evaluation, within the same available resource budget |
| `batch` | Fixed consecutive waves; the next wave waits for every task in the current wave |
| `dynamic` | Refill each free slot as soon as its previous evaluation completes |

Every evaluation independently runs a reference and silicon simulation. There is
no cross-task result or reference-field cache. A result is counted as completed
only if the evaluator exits successfully, provides a finite positive objective,
matches its input snapshot, and reports both solver stopping checks passing.
`completed_preliminary` remains distinguishable from physical validation through
the retained `optimization_ready` flag.

## Task input and Lee's interface

A manifest can reference configuration files relative to its own directory:

```json
{
  "schema_version": 1,
  "label": "Example workload",
  "cases": [
    {"id": "design_001", "config": "rail_2p0.json"},
    {"id": "design_002", "config": "rail_2p5.json"}
  ]
}
```

Alternatively each case can contain a full input dictionary under `parameters`.
Case IDs must be unique, use letters/digits/underscores/hyphens, and start with a
letter or digit. A manifest has fixed order and finite size.

`feedback.json` is atomically updated when tasks finish. It contains candidate
parameters, status, objective (null for failures), runtime, error details, and
`optimization_ready`, plus IDs that are still pending. Lee can use the small
file adapter in `optimization/campaign_io.py`:

```python
from optimization.campaign_io import read_feedback, write_candidates

history = read_feedback("runs/my-dynamic-campaign/feedback.json")
# next_candidates = Lee's search algorithm(history)
# Each item is {"id": "...", "parameters": complete_input_json}.
write_candidates(next_candidates, "benchmarks/next_round.json")
```

This supports exchanging candidate batches and feedback between search rounds.
The current measured study uses fixed workloads. A continuously adaptive
candidate generator and its design-quality experiment remain Lee's integration
work; the scheduler does not implement an optimization algorithm.

## Restart and failure handling

Repeat the original command with `--resume` and the same manifest and settings:

```bash
bash scripts/local_env.sh python3 run_campaign.py benchmarks/coarse/cases.json \
    --output runs/my-dynamic-campaign --strategy dynamic \
    --workers 2 --threads 4 --cpu-budget 8 --resume
```

- Successful evaluations are retained and never repeated on resume.
- A live detached worker is adopted after a controller crash, rather than
  submitted again. PID start tokens and the machine boot ID prevent PID reuse
  from being mistaken for a worker.
- An interrupted attempt is retained, and resume creates a fresh attempt
  directory. Failed attempts are retried only with `--resume --retry-failed`.
- SIGINT/SIGTERM gracefully stop the controller and its current task groups.
  A whole-case timeout terminates the evaluator and its descendant solvers.
- An exclusive controller lock prevents two controllers from driving the same
  campaign. Changed workload/settings/evaluator or modified input snapshots are
  rejected on resume. Resume is supported on the same Linux host.

Run logs are written continuously. To keep a campaign running across an SSH
disconnect, launch it with `nohup` or your existing terminal-session manager.

## Output files

| File | Contents |
|---|---|
| `state.json` | Durable queue and complete attempt history |
| `events.jsonl` | Timestamped starts, completions, interruptions |
| `inputs/` | Immutable parameter snapshots |
| `cases/<id>/attempt-NNN/` | Worker record, evaluator log, raw solver output |
| `results.csv` | One row per task, status, wait time, runtime, CPU time, RSS, objective |
| `feedback.json` | Candidate/result exchange for the search component |
| `summary.json` | Campaign-level performance and failures |
| `timeline.json` | Per-attempt slot occupancy for plotting |

Queue wait is time inside this application, not cluster queue time. Makespan
includes dispatch/postprocessing overhead and, after interruption, elapsed
downtime. Resumed campaigns are flagged and excluded from the standard comparison.

Slot utilization = occupied slot-seconds / (configured slots × makespan).
CPU utilization = measured worker/evaluator/solver CPU seconds /
(CPU budget × makespan). These measure different things: a sleeping task can
occupy a slot while consuming little CPU. Controller overhead is excluded from
CPU accounting. Linux `ru_maxrss` reports a maximum child-process RSS for each
attempt, not the sum of all concurrently resident processes. If a worker vanishes
without reporting CPU time, the measurement is marked incomplete.

## Course-scale experiment

`benchmarks/coarse` derives two geometries already present in the repository:
rail widths 2.0 and 2.5 mm. Each occurs twice, giving four evaluations, not four
distinct designs. The global mesh step is 0.5 mm instead of 0.125 mm; the slot
mesh step remains 0.0625 mm. Both use a 60000-step ceiling and the original
`1e-5` energy-decay criterion. Material, excitation, sampling, clearances, and
geometry remain the same. This coarse grid is for scheduling measurements only.

```bash
bash scripts/local_env.sh python3 scripts/run_benchmarks.py \
    benchmarks/coarse/cases.json --output runs/scheduling-benchmark-v1 \
    --workers 2 --threads 4 --cpu-budget 8
```

This executes serial, fixed-batch, and dynamic campaigns sequentially, using the
same ordered workload, per-task threads, CPU budget, affinity pool, and evaluator.
The initial order alternates 2.5 mm and 2.0 mm designs; the pilot establishes
their runtime differences. Each design's two occurrences are independent solves.
Pilot evaluations are outside the measured four-task campaigns and are retained
separately. Host load is logged before and after each strategy.

The `--after-campaign runs/coarse-pilot-v2` option can delay the benchmark until
a separate pilot campaign completes successfully. A failed or interrupted pilot
prevents the benchmark from starting.

After copying the three campaign directories to a machine with Matplotlib:

```bash
python3 scripts/compare_campaigns.py \
    runs/scheduling-benchmark-v1/serial \
    runs/scheduling-benchmark-v1/batch \
    runs/scheduling-benchmark-v1/dynamic \
    --output report/scheduling-benchmark-v1 --plots
```

The report generator rejects different workloads/resources/hosts, failed or
interrupted campaigns, missing CPU measurements, and objectives differing by
more than 0.01% by default. For a scheduling-only analysis, the explicit
`--allow-objective-drift` flag can export measurements despite objective drift.
It preserves the original threshold, marks the consistency check as failed,
reports the measured differences and solver stopping steps, and does not assert
numerical equivalence. This override cannot bypass workload/resource mismatches,
failed campaigns, missing CPU measurements, or invalid objectives.

The report exports Markdown, JSON metrics, and PNG/SVG timeline
and performance figures. One trial per strategy is a course-scale demonstration;
it does not provide confidence intervals or prove general scheduling optimality.

## Verification

```bash
python3 -B -m unittest discover -s tests -v
```

Linux integration tests use an explicitly synthetic evaluator to test ordering,
concurrency, missing/invalid results, retries, graceful interruption, crash
adoption, controller locking, input immutability, and timeout cleanup. Synthetic
test timings are never included in the real openEMS performance report.

The local campaign can also execute within an existing Slurm allocation using
`--execution-mode slurm` and an adequate `SLURM_CPUS_PER_TASK` value. It does not
submit Slurm jobs or measure cluster scheduling delays; those are separate from
this single-host experiment.

## Completed experiment

The [measured report](../report/scheduling-benchmark-v1/report.md) and
[retained evidence](../results/scheduling-benchmark-v1/README.md) contain the
completed three-strategy experiment: 12 successful evaluations, with no retries
or resumed campaigns. Makespans were 40.303 minutes (serial), 23.512 minutes
(fixed batches), and 20.155 minutes (dynamic refill). Dynamic refill reduced
makespan by 14.3% relative to fixed batches in this trial.

The dynamic results match their serial counterparts at the stored precision.
One fixed-batch result differed by 0.0169%, above the strict 0.01% objective
threshold, with silicon termination at 46621 rather than 45448 timesteps.
Both passed the requested energy check. The report explicitly records the
failed consistency check and uses the scheduling-only override. It does not
claim numerical equivalence or physical accuracy, and timing differences
include the observed variation in solver termination steps.

Regenerate the report from the retained local evidence into a new directory:

```bash
python3 scripts/compare_campaigns.py \
    results/scheduling-benchmark-v1/serial \
    results/scheduling-benchmark-v1/batch \
    results/scheduling-benchmark-v1/dynamic \
    --output report/scheduling-benchmark-regenerated \
    --plots --allow-objective-drift
```

The final Linux test run passed all 16 tests; its
[log](../results/scheduling-benchmark-v1/verification/unittest.log) is included.
