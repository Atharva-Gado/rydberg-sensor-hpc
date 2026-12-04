# Adaptive search and the campaign scheduler

This branch joins the synthetic adaptive controller with the existing fixed-workload campaign executor. The join is a real merge. The adaptive package still owns proposals. The campaign controller still owns workers. `evaluate_slot.py` still owns the solver.

## Who owns what

| Piece | Owner | Does not do |
| --- | --- | --- |
| `ask`, `tell`, pending reservations, the GP, and the evaluation budget | `optimization/adaptive/` | Launch processes or assign CPUs |
| Worker slots, launch, poll, durable task state, and result export | `scripts/campaign.py` | Choose the next geometry or score a result |
| The Octave/openEMS invocation | `scripts/evaluate_slot.py` | Decide whether a score may train the model |
| Request identity, frozen input, one-time tell, refill, and restart | `optimization/adaptive/scheduler_loop.py` and `evaluator_bridge.py` | Start a second process pool |

There is one executor loop. Adaptive mode passes a starter into `Controller.launch`. A fixed serial, batch, or dynamic campaign leaves that starter empty and keeps the original worker command. Docker mode uses that same starter. A fixture container runs `docker_fixture_eval.py`. An evaluator campaign runs `evaluate_slot.py` from a frozen source manifest through that same controller. The command is available when the campaign passes the existing preflight. `integration-run` and `integration-resume` then call `Controller.run` until the budget is complete, the campaign pauses, or the process is cancelled. Dry-run and a failed preflight do not call the Docker runtime. A failed log collection keeps that container and does not accept the score; resume retries the same container. The unapproved draft still fails preflight. An injected runtime does not start openEMS. A runtime that declares `executes_solver` starts an evaluator only when `environment_profile.real_execution_enabled` is true. A software runtime may still exercise that controller while the flag is false. Resume refuses a new evaluator dispatch when the persisted origin does not match that runtime. Fixture transport, status, and cancel of an owned container stay available.

## Preliminary search versus a validated campaign

`OPENEMS_VALIDATED` still refuses a preliminary result. Nothing in this branch marks a result `optimization_ready` or `physically_validated`.

`OPENEMS_PRELIMINARY` is a separate campaign class. It requires `allow_preliminary_optimization: true`. A positive finite preliminary score can enter the GP while `optimization_ready` stays false and `physically_validated` stays false. The recorded reason is `accepted for exploratory search; not physically validated`. That permission does not approve a physical domain. The label remains `OPENEMS_PRELIMINARY`.

A missing result, solver failure, timestep limit, bad JSON, or a non-numeric objective is a failure with a null objective. It is not scored as zero. The default `max_solver_attempts` is 1, so a failure is told once and is not retried. An identity or fidelity mismatch is isolated, refill pauses, and unrelated reservations stay pending.

## Commands

Doctor prints the local environment and creates nothing:

```bash
python3 scripts/adaptive_search.py integration-doctor
```

The injected demo writes a campaign and an execution directory. It does not start Octave or openEMS:

```bash
python3 scripts/adaptive_search.py integration-demo --out /tmp/adaptive-demo
```

The report label is `INJECTED` and `solver_ran` is `no`. On this Mac the real smoke command must stop before creating its output directory:

```bash
python3 scripts/adaptive_search.py integration-smoke \
    --baseline configs/slot_baseline.json \
    --output /tmp/adaptive-smoke \
    --execution-mode slurm
```

It exits 2, says the solver was not started, and does not fall back to the injected evaluator. Where Octave, openEMS, and a Slurm allocation exist, the same command calls `evaluate_slot.py` once with a reference timeout of 1800 seconds and a silicon timeout of 7200 seconds. Those three stage limits, including the 9600 second case timeout stored on a preliminary campaign, are a starting example. They are not a claim that a physical run finishes inside them.

## Two different comparisons

The coarse-grid scheduling report is a fixed four-evaluation workload: serial 40.30 min and 1.00×, fixed batches 23.51 min and 1.71×, dynamic refill 20.15 min and 2.00×, 14.3% faster than batches, and one objective that differed by 0.0169% and missed the 0.01% threshold. That evidence belongs to the scheduler. It is not an adaptive-search result.

The adaptive loop compares accepted search observations. `workload_mode` is `adaptive`. Its identity is the campaign id, config digest, fidelity token, and settings except the CPU list. It does not hash the growing task list, so a later proposal does not invalidate the fixed-workload comparison key. `campaign_elapsed_seconds` stays null unless the controller records both a start and a finish. `evaluation_wall_seconds` stays the solver interval. An unknown clock is recorded as unknown, not as zero.

qLogNEI is used only after the warmup count and at least `max(4, dimension + 1)` accepted observations. For one variable that means four accepted observations. Warmup is at least the concurrency. The injected demo keeps one slow task running, completes a faster one, and records a new candidate whose journal reason is `qlognei` and whose pending ids include the slow candidate. Equal-duration replay is not that proof. The demo domain is a test fixture, not an approved physical range.

## What is still open

Nick still has to approve variable names, units, and bounds. Atharva still owns the container image and the solver checks beyond the current subset. Chenchen still owns a real allocation and queue launch. `SLURM_JOB_ID` and `SLURM_CPUS_PER_TASK` have to come from that allocation. The Mac host still has no native Octave, openEMS, Apptainer, Singularity, or `sbatch`. Docker can run the Linux solver separately from that host PATH. One preliminary baseline was recorded at `runs/mac-openems/20261123T161542-646301`. It is not a pending search request. The physically validated count is 0.

`contract.py` and `state.py` changed, so `algorithm_source_digest()` is no longer the cleanup value recorded in `results/README.md`. `bo.py` was not redesigned. An old campaign resumed with this source raises an error that starts with `source-version mismatch`. Historical campaign journals, sample metrics, and the scheduler evidence trees were not rewritten.

A single known baseline can also be executed on this Mac through Docker. That entry is `scripts/openems_local.py`, described in `docs/MAC_OPENEMS.md`. It does not start a search.

The same campaign controller can dispatch Docker containers. The Mac process owns ask, tell, and the GP. Each container runs one candidate and does not install Torch. `integration-demo --backend injected` stays in process. `integration-demo --backend docker` starts short fixture containers in the existing image; those scores are injected and `solver_ran` stays false. A real openEMS campaign is still refused while `configs/adaptive/mac_preliminary_draft.json` is unapproved. Resume and cancel use the container id and labels stored for that execution, not a Linux pid. An unknown Docker inspect keeps the slot and does not start a replacement.
