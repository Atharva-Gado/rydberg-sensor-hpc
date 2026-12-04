# Adaptive search

This controller chooses the next finite-pool candidate from completed results and from candidates that are still running. It does not solve the electromagnetic model, and it does not submit a Slurm or HTCondor job.

The first command is a short synthetic demonstration. It is not the five-seed suite and it does not run openEMS.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e . -r requirements.txt -r requirements-search.txt
.venv/bin/python scripts/adaptive_search.py demo
```

Use one interpreter for the whole campaign. Python 3.11 or newer is required. A GPU is not required. The synthetic suite in this repository was run with the pins in `requirements-search.txt`. On Python 3.14, PyTorch may print a `torch.jit.script` future warning; that warning is from PyTorch and the run continues.

`demo` writes a new directory under `analysis/adaptive/` unless you pass `--out`. The five-seed comparison is a different command:

```bash
.venv/bin/python scripts/adaptive_search.py benchmark \
  --config configs/adaptive/synthetic_demo.json \
  --out analysis/adaptive/synthetic_full_v1
```

Regenerate tables and plots from a copied study directory, without rerunning the search:

```bash
.venv/bin/python scripts/adaptive_search.py report \
  analysis/adaptive/synthetic_full_v1
```

## Score and runtime

Synthetic campaigns maximize a negated analytic benchmark. Higher is better. Branin is negated on its published bounds `x1` in `[-5, 10]` and `x2` in `[0, 15]`. Hartmann-3 is negated on `[0, 1]^3`. These are not field-enhancement values.

The provisional physical objective, once a campaign is approved, is to maximize `mean_field_enhancement`. `field_cv` is stored with the result and is not a threshold. Runtime is not part of the score. It is used only to compare search efficiency.

A failed evaluation has a null objective. It still consumes one issued attempt and one slot, and it is not inserted into the Gaussian process as zero.

## What a campaign stores

`init` writes a directory containing:

| File | Role |
| --- | --- |
| `config.json` | Frozen campaign configuration |
| `pool.json` | Finite candidate table and its digest |
| `events.jsonl` | Journal. This is the source of truth |
| `snapshot.json` | Cache rebuilt from the journal |
| `provenance.json` | Config, pool, source, and package versions |
| `campaign.lock` | Exclusive lock for ask and tell |

A study directory also contains `manifest.json`, one `campaigns/<id>/` tree per run, `durations.json`, and `report/`.

`ask` prints JSON requests. Each request includes `parameter_values` in domain order. Do not reorder those coordinates. `tell` reads one result JSON file. `status` prints counts. `reconcile` marks one pending request failed or cancelled and does not submit a replacement by itself; the next `ask` may fill the free slot if budget remains.

## How a decision is made

The same warmup prefix is the first part of every policy: those candidates are issued in scrambled-Sobol order before any policy-specific choice. There is no barrier that waits for every warmup job to finish before a free slot can be filled, except where the policy itself is a synchronous batch.

After warmup:

| Policy | Next candidate |
| --- | --- |
| `sobol_fixed` | Next unused Sobol candidate |
| `random_fixed` | Next unused candidate in a frozen permutation |
| `bo_async` | qLogNoisyExpectedImprovement on a Gaussian process, including pending candidates |
| `bo_sync` | Same acquisition, but `ask` returns nothing while any request in the current batch is pending |

The Gaussian process starts only after `max(4, dimension + 1)` accepted observations. Before that, the Bayesian policies take the next unused Sobol candidate and record the reason `insufficient_observations`. Pending coordinates are passed to the acquisition as `X_pending`. They are not training labels.

The acquisition value is a utility used to rank candidates. It is not a physical score. Exact ties keep the smaller candidate index. Negative infinity is a valid log-utility meaning zero improvement and loses to any finite score. NaN or positive infinity pauses the campaign, or uses the labeled Sobol fallback when that option is set. If the model fit fails, the default is to pause the campaign and keep the error. `on_model_error: sobol` is an explicit fallback and is labeled `model_error_sobol_fallback`. The controller does not silently switch to random search.

Each qLogNEI decision uses one recorded seed, `campaign_seed + 10000 + issued_count`. That seed is applied inside a scoped PyTorch random-number context before the fit, the fit retries, baseline pruning, and the Sobol Monte Carlo sampler. Pruning draws its own sampler when none is passed in, so seeding only the main sampler does not cover the decision. The caller's random state and default dtype are restored on success and on error. A new process can reconstruct the next decision from the saved config and the completion history. The seed is not set once at study startup.

Analytic Branin and Hartmann scores are computed in float64 and the caller's default dtype is restored afterward. A Bayesian selection does the same. Campaign order does not change a later analytic score. The v2 suite was run without this per-decision seed. It is a numerical record of that uncontrolled run, not a selection history that a later process is expected to repeat.

The budget counts issued attempts, including failures. When the unused pool is empty, the state is `search_space_exhausted` and no duplicate candidate is issued.

## Scheduling comparison

`dynamic` asks again as soon as a slot is free. `static_batch` waits until the current batch finishes, then asks for the next batch. `bo_sync` adds its own batch barrier even when the driver is dynamic.

The logical clock for the synthetic suite starts at zero. There is no modeled queue wait, so first-start-to-last-end and submission-to-end share that origin. Host time spent fitting the Gaussian process is stored separately and is not added to the logical clock. The local thread demo under `local_executor/` uses short sleeps to show out-of-order completion. Those sleeps are not an openEMS or cluster measurement.

The predeclared targets are Branin `-1.0` and Hartmann-3 `2.5`. They are fixed offsets from the published continuous optima and were not tuned on the observed curves. A run that never reaches the target stays `not_reached`.

`actual_first_hit_time` is the earliest known completion time of an accepted result that meets the target. `dispatched_prefix_ready_time` uses the same contiguous issued prefix as the prefix curve, starting at index 0. If only a later index has finished, the prefix is unknown even when that later result already meets the target. An initial null best stays in the series until the first accepted observation. Completion order and elapsed time are separate series, and each series keeps its own x and y the same length. The elapsed-time pair comes from observations with a known clock. An unknown-time result is left out of that pair instead of being drawn at time zero, and a later score is not placed at an earlier time. Host time and the logical makespan are not added together. Fit and acquisition time, busy and idle slot-seconds, and terminal throughput are exported only when every terminal result has a known clock. A missing clock leaves the makespan blank. It does not become zero, and it does not erase a completed objective.

## Failure, rejection, and resume

| Situation | What happens |
| --- | --- |
| Well-formed failure or cancellation | The attempt ends, the objective stays null, and the slot is free |
| Identical tell repeated | No new journal event |
| Same request, different objective | Rejected. The slot stays pending |
| Wrong request id, changed digest, non-finite JSON, or an unrelated data class | Rejected. The slot stays pending |
| Matched `OPENEMS_PRELIMINARY` result on a physical campaign | The attempt ends, the accepted objective stays null, and the slot is free. It does not train the model |
| Model fit error with `on_model_error: pause` | State becomes `paused`. Later `ask` calls return nothing until you start a new campaign |
| Interrupted journal tail without a final newline | That partial line is dropped on the next open |
| Snapshot ahead of the journal, or a digest mismatch | Open fails. The directory is not rewritten into a new campaign |

Resume by pointing `ask`, `tell`, or `status` at the same directory. The lock prevents two writers from reserving the same slot. Resume also checks the config digest, the pool file, the selection-code digest, and the Python, PyTorch, BoTorch, GPyTorch, and NumPy versions. A Matplotlib-only change does not block resume.

`ask` and `tell` still refuse a campaign whose selection-code digest or dependency versions no longer match. Reporting does not. Copy a study and run `report` on the copy. The report replays `events.jsonl` and checks the config and pool hashes. It does not take the campaign lock, does not repair `snapshot.json`, and does not require the current selection-code digest. Historical campaigns stay reportable under the digest stored in their provenance.

The report keeps issued, terminal, accepted, failed or ineligible, and pending counts separate. It counts distinct terminal request ids. A duplicate or unknown terminal event, a result that does not follow a pending reservation, or a non-finite accepted objective marks the journal invalid. A campaign with a pending reservation, a journal that fails those checks, or a study missing a campaign declared in `study_config.json` is listed in `excluded.csv` and is not folded into the ordinary median tables.

`write_report` also compares the manifest, the expected factor table, the frozen campaign config, the loaded pool, and the recorded threads and duration limits. Matching campaign id strings is not enough. A manifest that relabels the concurrency cap is excluded, and the row reports the cap stored in the campaign config. Primary policies at the same problem, seed, schedule, and cap must match threads, pool, budget, and the other comparison fields. If they do not, the whole group is excluded. Ordinary plots use that same eligible set. Campaigns left out are written to `censored_prefix.json` with the reason. A result with no timestamps does not crash the report and does not make an unknown elapsed time look computable. Quality completeness and timing computability stay separate. Synthetic and physical campaigns still cannot share one chart.

## openEMS wrapper

`evaluate_request` reads the campaign snapshot, checks its digest, and derives the geometry from the frozen request. The supplied baseline must have the same SHA-256 as the snapshot. A copy at another path is accepted. Changed material, frequency, mesh, or any other baseline byte is refused before a stage directory is created. Profile threads and `timeout_seconds` must equal the frozen `resources` block. There is no thread or timeout override. A mismatch does not run stages and does not release the reservation. `tell_envelope` still accepts a stage only when its binding matches the request. A stage from another campaign or another gap is rejected, and that other reservation stays pending. This identity check does not approve the physical model or a solver convergence decision.

The stages stay in order: `prepare_slot.py`, `build_slot.m`, `run_slot.py` for the reference case, `run_slot.py` for the silicon case, then `compare_slot.m` only when both process exit codes are 0, both execution records are `completed_unchecked`, and both `E_slot.h5` files exist. An ordinary nonzero solver exit still runs the silicon stage and skips extraction. A runner timeout recorded in `execution.json`, an outer `TimeoutExpired`, a launch `OSError`, a contradictory nonzero exit, and a compare timeout stop the later stages. The returned stage keeps the failing stage, argv, exit code, execution status, stdout, stderr, and timeout source. The objective stays null.

The solver deadline is the `--timeout-seconds` value. The outer wait is that deadline plus 5 seconds so the runner can write `execution.json` first. A timed-out command is started in its own session, and that session id is recorded at launch. Cleanup follows the remaining members of that session, including a child that ignores `SIGTERM` and a leader that has already exited. It sends `SIGTERM`, waits a bounded grace, then `SIGKILL` if any member remains. It does not signal the caller's process group. The collected result is returned only after that reap. Host baseline and work paths are resolved once before they are placed in argv or used as the working directory. This wrapper does not retry a partial directory and does not invent a missing execution record. It does not call `simulations/slot_case.m`.

A container profile must name `container_python` and `container_octave`. Those are not the host virtualenv or the host Octave binary. Every in-container script and case path is mapped through the longest matching bind. `/lab/work-other` is not treated as inside `/lab/work`. A missing, ambiguous, or malformed bind is rejected. Real execution stays disabled until that profile is confirmed.

`tell_envelope` can turn a bound injected stage into a request-matched `OPENEMS_PRELIMINARY` envelope. Tests cover that handoff with a stub executor. It is not a physical run, and it never labels the result validated.

Inspect the commands without creating a directory:

```bash
.venv/bin/python scripts/adaptive_search.py openems-plan \
  --baseline configs/slot_baseline.json \
  --geometry slot_gap_mm=0.5 \
  --work-dir /tmp/adaptive-search-plan \
  --timeout-seconds 30
```

`openems-execute` always exits 2. This release does not run openEMS, SSH, or submit a CHTC job. `completed_unchecked` is not convergence. A nonempty `convergence_evidence` string and `optimization_ready: true` are not validation. Validated physical acceptance stays disabled unless a test installs a visibly synthetic evidence checker. Production defaults do not install one. The manual evaluator cannot bypass approval: a physical campaign needs `approved: true`, an approved domain, and the objective name `mean_field_enhancement` before any directory is created.

`configs/adaptive/openems_contract.example.json` is intentionally unapproved. `init` rejects it before creating a directory. The checked-in sample `examples/baseline_metrics_v1.json` remains preliminary.

## What teammates still need to provide

| Owner | Needed before a physical campaign can be initialized |
| --- | --- |
| Nick | Approved variable names, units, bounds, and any step or allowed values. Confirmation that maximizing `mean_field_enhancement`, while retaining `field_cv`, is the objective. |
| Atharva | The container image and bind mounts, and whether that image contains Python as well as Octave. Convergence and reference/silicon checks beyond the current subset in `compare_slot.m`. |
| Chenchen | The real allocation and queue launch. `SLURM_CPUS_PER_TASK` has to come from that allocation. |
| Instructor / team | Whether the course still requires a separate C++/OpenMP/CUDA timing study. This Python controller does not claim to be that study. Synthetic concurrency is not an openEMS or CUDA speedup. |

Do not invent those bounds or a uniformity cutoff in the config. The 0.75 mm gap used in the wrapper test is only a software fixture for propagating one number into `params.m`.

The campaign-controller join, preliminary opt-in, and injected refill demo are described in `docs/INTEGRATION.md`. That path is separate from the synthetic studies recorded here.
