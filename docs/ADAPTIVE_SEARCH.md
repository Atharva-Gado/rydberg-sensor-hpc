# Adaptive search

The adaptive package chooses candidates from completed observations and pending
coordinates. The high-level local Docker path connects it to the existing
campaign executor and real preliminary openEMS evaluations. Real two-worker BO/Sobol campaigns and the historical fifteen-point comparison are complete. Formal
physical parameters/objectives remain subject to team research approval.

## Final case-study handoff

Start with the [final report](../report/adaptive-comparison/20261126T010519Z-2w-seed0/report.md). The frozen export contains
48 attempted evaluations: BO 22 accepted / 2 failed and Sobol 21 / 3.
Their best accepted scores are 7.209920 and 6.607536. Both use two workers,
two threads / 4 GiB per worker, 64 identical candidates, seed 0, six identical
warmup **designs**, and 24 attempts. Sobol's first warmup failed, so the initial
accepted observations are not identical.

To regenerate summary.json, summary.csv and the prefix curve data:

```bash
python3 scripts/summarize_adaptive_case.py --out /tmp/rydberg-case-NEW
```

This standard-library command verifies export digests and recomputes statistics;
it needs no venv, Docker, raw runs, GP or solver. Existing outputs are refused.
It is separate from `reproduce`, which reruns the historical fifteen-point offline
policy comparison. The committed comparison figure is a reviewed static artifact;
the command exports `best-vs-attempt.csv` for independent replotting.

Raw runs stay under ignored `runs/` on the operator machine. To regenerate one
raw-run report, use `integration-report --run RUN_ROOT --out NEW_REPORT`.
To run a **new** experiment, follow doctor/dry-run/run below, choose new run paths,
and explicitly configure the installed image and resources. Do not edit or resume
a historical campaign under changed code, image, package versions or resources.
Historical six-/eight-/24-attempt configs are experimental presets, not instructions
to run every experiment again. No additional run is needed for this closeout.

The published evidence is an exploratory case study, not a claim that every teammate
can already run on any cluster. Docker is the verified multi-worker runtime.
Euler has a working single-run path but a failed multi-worker pilot; CHTC remains
an unverified site-specific integration. Separate reporting scope from these
optional future deployments.

## Install, see results and reproduce

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install -e . -r requirements-search.txt
.venv/bin/python scripts/adaptive_search.py --help
.venv/bin/python scripts/adaptive_search.py reproduce --out report/adaptive-reproduced/NEW_ID
```

No PYTHONPATH is needed after editable installation. Choose a new output path.
The default dataset is the bundled fifteen-point table; its path is resolved
relative to the CLI source, not a developer's account or current working directory.
`--dataset PATH` overrides it. `--dry-run` validates digest/metadata, creates no
output and fits no GP. Reproduce uses only dataset/metadata, never original
runs, old analysis, Docker, Octave or openEMS. It creates `study/` and `report/`
with complete comparison/warmup/ROI/cost sections, CSVs and figures. A failed
seed 0 gate stops later comparisons. An incomplete reproduce is nonzero and
keeps diagnostics without publishing the primary report.

The Python package core declares >=3.11. Installed pinned distributions report:
Torch/BoTorch >=3.11, GPyTorch/linear_operator >=3.10, NumPy 2.5.4 and SciPy
1.18.1 >=3.12. Therefore the full pinned search stack requires >=3.12.
Python 3.14.8 on macOS ARM64 was tested; this does not establish every supported
version or platform. On 3.14, Torch 2.15.0 emits a `torch.jit.script` future
warning. It is not suppressed. A CPU suffices; no GPU is required.

The historical result on this table has BO median Best@6 6.438339873375376,
Sobol 6.623231113934006 and random 6.438339873375376. BO did not win.
All 60 campaigns completed (360 logical evaluations, zero replay solver calls).
There are 15 distinct warmup sets; 15/20 seeds reach 95% during warmup and
9/20 already contain the maximum. The maximum was measured by fixed collection.
These seeds share one preliminary numerical table, not independent physical
replicates. See [the result files](../results/README.md).

`collection_metadata.json` beside the dataset is schema version 1 and bound to
`dataset_digest`. It supplies recorded collection windows, attempt counts and
cancelled-attempt cost without needing raw files. Replays carry it into study/;
`replay-report --collection-metadata PATH` can supply it explicitly. Missing
metadata/facts are `unknown/not_available`, not 0. A wrong digest is rejected
before report publication. The current replay's host/CPU times come from its
new manifest, never a historical replay CPU figure.

## Command map

| Task | Command | Starts solver? |
| --- | --- | --- |
| Short synthetic example | `demo --out NEW_DIR` | No |
| Declared synthetic study | `benchmark --config CONFIG --out NEW_DIR` | No |
| Synthetic report only | `report STUDY --out NEW_DIR` | No |
| Full measured comparison | `reproduce --out NEW_DIR` | No |
| Measured replay only | `replay-benchmark --dataset DATASET --out NEW_DIR` | No |
| Measured report only | `replay-report STUDY --out NEW_DIR` | No |
| Strict import of accepted real runs | `measured-dataset --schema width_gap_2d --runs RUNS --out NEW_DIR` | No |
| Inspect Docker/config | `integration-doctor --backend docker --config CONFIG` | No |
| Real Docker search | `integration-run --backend docker --config CONFIG --out NEW_RUN` | Yes, after guards |
| Search/execution status | `integration-status --run RUN_ROOT` | No; file reads only |
| Continue original execution | `integration-resume --backend docker --run RUN_ROOT` | May start authorized work |
| Cancel owned containers | `integration-cancel --backend docker --run RUN_ROOT` | No new solver |
| One run's report | `integration-report --run RUN_ROOT --out NEW_REPORT` | No |
| Advanced journal API | `init`, `ask`, `tell`, `status`, `reconcile` | No solver by themselves |

`--run` means `RUN_ROOT/campaign` and `RUN_ROOT/execution`. The original pair
`--campaign DIR --execution DIR` remains valid. Mixed or incomplete forms are
rejected before mutation. Status and best score come from accepted journal
events, not a completed attempt or a stale result file.

## Docker quick start and configuration

```bash
.venv/bin/python scripts/adaptive_search.py integration-doctor --backend docker --config configs/adaptive/docker_handoff.example.json
.venv/bin/python scripts/adaptive_search.py integration-run --backend docker --config configs/adaptive/docker_handoff.example.json --out runs/adaptive-docker/NEW_ID --dry-run
.venv/bin/python scripts/adaptive_search.py integration-status --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-resume --backend docker --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-cancel --backend docker --run runs/adaptive-docker/NEW_ID
.venv/bin/python scripts/adaptive_search.py integration-report --run runs/adaptive-docker/NEW_ID --out report/adaptive-trial/NEW_ID
```

Run status/resume/cancel/report after creating the authorized run. The example
starts with `environment_profile.real_execution_enabled=false`. Confirm the
exploratory domain, objective, resources and permission before enabling real
execution and removing `--dry-run`. Threads, workers, CPU and memory budgets
live in `resources`; stage/case/wall timeouts are seconds. `--max-wall-seconds`
and `--max-failed-evaluations` bound a new campaign; resume cannot change stored
limits. Read the terminal/log/cleanup status before considering a run settled.
Unknown daemon state retains ownership and prevents duplicate dispatch.

`environment_profile.docker_image` must be `sha256:` plus 64 lowercase hex
digits. The example explicitly uses the reviewed ARM64 image. Set another
immutable ID for another installed image; doctor and plan must resolve the same
ID. `integration-doctor --backend docker --image sha256:...` inspects an image
without a config. Supplying both config and image requires a match. No pull,
build or diagnostic container is performed. OS/architecture and resource totals
are inspection results, not execution verification. New identity freezes the
resolved image; resume uses its stored identity, never a replacement default.

## Synthetic examples

```bash
.venv/bin/python scripts/adaptive_search.py demo --out analysis/adaptive/demo-NEW_ID
.venv/bin/python scripts/adaptive_search.py report analysis/adaptive/demo-NEW_ID --out report/synthetic-NEW_ID
```

The optional `benchmark` command executes every seed declared in its config;
it is separate from the short demo and is not required for handoff verification.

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
| Matched `OPENEMS_PRELIMINARY` result | Trains only an explicitly opted-in preliminary campaign; an `OPENEMS_VALIDATED` campaign still refuses it |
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

The separate low-level/native adapter container profile must name `container_python` and `container_octave`. Those are not the host virtualenv or the host Octave binary. Every in-container script and case path is mapped through the longest matching bind. `/lab/work-other` is not treated as inside `/lab/work`. A missing, ambiguous, or malformed bind is rejected. That low-level adapter needs its own confirmed profile; the high-level Docker campaign instead uses its frozen Docker image and mounts.

`tell_envelope` can turn a bound injected stage into a request-matched `OPENEMS_PRELIMINARY` envelope. Tests cover that handoff with a stub executor. It is not a physical run, and it never labels the result validated.

Inspect the commands without creating a directory:

```bash
.venv/bin/python scripts/adaptive_search.py openems-plan \
  --baseline configs/slot_baseline.json \
  --geometry slot_gap_mm=0.5 \
  --work-dir /tmp/adaptive-search-plan \
  --timeout-seconds 30
```

`openems-execute` always exits 2: it is the disabled legacy entry, not the
implemented high-level Docker path. Use `integration-run` for that path.
`completed_unchecked` and an arbitrary evidence string do not prove physical
validation. `OPENEMS_VALIDATED` remains guarded, while explicit preliminary
opt-in allows exploratory training with `physically_validated=false`.

`configs/adaptive/openems_contract.example.json` is intentionally unapproved. `init` rejects it before creating a directory. The checked-in sample `examples/baseline_metrics_v1.json` remains preliminary.

## Research approval and untested platform boundary

| Owner | Remaining formal research / remote integration information |
| --- | --- |
| Nick | Approved variable names, units, bounds, and any step or allowed values. Confirmation that maximizing `mean_field_enhancement`, while retaining `field_cv`, is the objective. |
| Atharva | The container image and bind mounts, and whether that image contains Python as well as Octave. Convergence and reference/silicon checks beyond the current subset in `compare_slot.m`. |
| Chenchen | The real allocation and queue launch. `SLURM_CPUS_PER_TASK` has to come from that allocation. |
| Instructor / team | Whether the course still requires a separate C++/OpenMP/CUDA timing study. This Python controller does not claim to be that study. Synthetic concurrency is not an openEMS or CUDA speedup. |

Do not invent those bounds or a uniformity cutoff in the config. The historical trial document separates software fixtures from actual preliminary measurements. Local two-worker Docker operation and a one-seed score comparison are verified. Clean parallel speedup and CHTC/Apptainer integration are not verified. Euler FAKE and slurm/ are optional development tools, not prerequisites for this workflow.

The campaign-controller join, preliminary opt-in, and injected refill demo are described in `docs/INTEGRATION.md`. That path is separate from the synthetic studies recorded here.
