# Adaptive search and the campaign executor

The local high-level Docker closed loop is implemented: accepted openEMS
reference/silicon results feed ask/tell, GP/qLogNEI and the next candidate.
Real Docker verification now includes two-worker BO and fixed-Sobol campaigns,
each with 24 attempts. BO's best accepted score is 7.209920 vs 6.607536 for Sobol
in one paired seed. This is a score comparison, not a clean scaling benchmark.
The historical fifteen-point measured comparison remains separate; BO did not
win on that table. See ADAPTIVE_SEARCH.md for the final case-study handoff.

## Ownership and persistence

| Component | Responsibility |
| --- | --- |
| `optimization/adaptive/` ask/tell | Candidate choice, journal, GP, pending points and issued-attempt budget |
| `scripts/campaign.py` | Existing worker slots, launch/poll, durable attempt state and exports |
| `scheduler_loop.py` / `evaluator_bridge.py` | Freeze inputs, join request to attempt, parse result, one-time tell and restart |
| `docker_gateway.py` | Container identity, observation, logs and ownership-scoped cleanup |
| `evaluate_slot.py` | Sequential matched reference/silicon solver and field extraction |

There is one executor loop, not another dispatcher or process pool. Adaptive
Docker mode supplies a starter to `Controller.launch`. Native fixed-workload
serial/batch/dynamic mode keeps its existing worker command; its scheduling
speedups are not evidence of adaptive search quality. Euler FAKE and `slurm/`
remain optional development tools, not prerequisites for Docker search.

Run roots contain `campaign/` (config, pool, events, provenance) and `execution/`
(identity, frozen baseline/inputs, bridge, source snapshot, cases and logs).
The GP runs on the host; each container runs one evaluator from the frozen
pipeline. Raw `runs/` are not needed to replay the small measured table.

## Preliminary acceptance and failure

`OPENEMS_PRELIMINARY` requires explicit `allow_preliminary_optimization=true`
and permission for the exploratory campaign. Positive finite, identity-matched
preliminary results can train while `optimization_ready=false` and
`physically_validated=false`. `OPENEMS_VALIDATED` still refuses preliminary
results. Approval flags do not establish Nick/Jackson's formal research approval
or physical sensitivity validation.

Failed, invalid, unconverged and cancelled attempts keep null objectives and
never train as zero. Default `max_solver_attempts=1` prevents automatic retry.
Identity/fidelity mismatch isolates work and pauses refill. An unknown Docker
state retains its slot; incomplete log collection keeps the same container for
recovery. Confirmed cancellation uses the existing terminal tell/bridge path;
repeated settlement is a no-op. The old partial completion's pending journal
was intentionally not rewritten by later collection or by this handoff.

## Current public operation

See [the usage guide](ADAPTIVE_SEARCH.md) for copyable install, dry-run, run,
status, resume, cancel and report commands. `--run RUN_ROOT` is a convenience
for the original `--campaign RUN_ROOT/campaign --execution RUN_ROOT/execution`
form. Mixing forms is rejected before mutation. Status/best score use accepted
journal entries, not residual evaluator files or `completed` attempt status.

New configs can specify `environment_profile.docker_image` as a complete
immutable sha256 image ID. Doctor and integration-run share its resolver;
configs without that field retain the reviewed historical default. Doctor
only inspects image OS/architecture and engine capacity against workers,
threads and memory requirements. It does not pull, build or run a diagnostic
container. Dry-run does not contact the runtime or create a run.

New execution identity freezes image, source manifest, baseline, config,
resources and limits. Resume builds its gateway from the **stored** identity,
including original image and data origin. A new default cannot replace that
image or reclassify an injected execution as a real solver execution.
`real_execution_enabled=true` is required before a solver-capable evaluator
may start; software transports remain visibly injected fixtures.

`integration-demo --backend injected` is software only. The optional
`integration-demo --backend docker` uses short fixture containers, not openEMS;
its original ARM64 reviewed pin remains unchanged. Arbitrary Docker image/host
combinations are not execution-validated. Euler's AMD64 Singularity single-case
success is separate evidence, followed by an unsuccessful two-worker pilot.

`openems-execute` is disabled legacy functionality. It does not describe the
availability of `integration-run`. The separate native low-level adapter and
fixed-workload scheduler do not constitute a CHTC adaptive backend.

## Offline measured comparison

`reproduce` calls the existing measured replay and shared report generator.
Only an asked candidate's measured score is revealed to tell. Candidate
selection/GP sees accepted observations and pending coordinates, never the
full answer table or scoring maximum. Same-seed policies share pool and four
warmup points; seed 0 order/utility mismatch stops the primary comparison.

The common report contains unchanged numerical CSVs, median/IQR plots,
warmup/first-hit analysis, gap-dependent ROI and costs. Collection facts are
schema-versioned and bound to `dataset_digest`; missing facts are unknown.
Replay CPU/host timing is measured for the current replay and is separate from
historical physical collection time. No replay timing is a solver speedup.

## Remaining platform boundary

No CHTC/Apptainer/HTCondor/SSH adaptive backend is implemented or verified.
Docker CLI operations and descriptive cluster labels are not remote submission.
A separate integration would minimally need the team's actual Apptainer image
URI/digest and architecture, Python/Octave/openEMS paths in that image,
site-supported invocation and bind mounts, shared/scratch/result paths and
permissions, and approved CPU/memory/walltime/allocation/queue constraints.
These are requested deployment facts, not a proposal to begin that work now.

Formal parameter bounds, objective and sensitivity approval remain research
work for Nick/Jackson. A real multi-worker adaptive benchmark also remains
untested. Neither limitation means the completed local software is missing its
ask/tell-to-solver connection. Historical execution details remain in
[REAL_ADAPTIVE_TRIAL.md](REAL_ADAPTIVE_TRIAL.md).

## Euler Singularity preparation

A Singularity transport now reuses the same Controller and adaptive core. It has
local injected coverage, not Euler execution validation. See [Euler setup and
staged acceptance](EULER_ADAPTIVE.md) for profiles, CPU-only installation,
allocation limits, no-requeue behavior and explicit import limitations.
