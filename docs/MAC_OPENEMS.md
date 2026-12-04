# Mac Docker sensor smoke

This entry runs one existing sensor baseline inside the Linux ARM64 openEMS image. It is the local solver path. It is not a Slurm allocation, not an adaptive search, and not an x86_64 image for Euler.

The Mac starts Docker and records the run. The container's Python, Octave, and openEMS perform the evaluation. The Mac virtualenv can run the launcher and, separately, the search controller. Do not point the container at the Mac `.venv`.

## Image

The checked-in recipe is `containers/Dockerfile.openems`. It installs `openems`, `octave`, `octave-openems`, `gnuplot-nox`, `fonts-dejavu-core`, and `python3`, and writes `/opt/openems-info/packages.txt`. `OMP_NUM_THREADS=2` and `OPENBLAS_NUM_THREADS=1` are image defaults. The evaluator still reads `numerics.threads` from the frozen input.

The image already built on this Mac is `rydberg-openems:arm64`. Doctor resolves that tag to an image ID before a smoke and then uses the ID. Do not rebuild the image for a smoke unless the recipe itself changed. Building the image does not run a physical solve.

An ARM64 image cannot be used as the Euler x86_64 executable image. This document does not build a Singularity SIF.

## Commands

From the integration checkout:

```bash
python3 scripts/openems_local.py doctor --image rydberg-openems:arm64
python3 scripts/openems_local.py smoke --image rydberg-openems:arm64 --dry-run
python3 scripts/openems_local.py smoke --image rydberg-openems:arm64
```

Doctor checks the engine, that the image is `linux/arm64`, host and Docker free space, and the local CPU guard. It starts one short diagnostic container, labeled `rydberg.role=diagnostic`, to load the Octave packages and to read the cgroup quota. That container does not run openEMS.

`--dry-run` prints the baseline path, rail width, slot gap, threads, pinned image ID, CPU and memory limits, and the 1800 / 7200 / 9600 second timeouts. It does not create `runs/`, start a container, or pull an image.

The real smoke reads `configs/slot_baseline.json`, copies it to a new `runs/mac-openems/<run-id>/input.json`, and evaluates that file once. The current baseline is the known 2.0 mm rail width, 0.5 mm slot gap, and 2 solver threads. If that file changes, the command prints the difference and still uses the file that is in the tree. It does not invent a search range.

Docker is limited to 2 CPUs and 4 GiB for this one evaluation. Reference and silicon run one after the other. A failure does not continue into a stage the evaluator already refused, and there is no automatic retry.

## Output and stopping

A new run looks like:

```text
runs/mac-openems/<run-id>/
  launch.json
  input.json
  bridge.json
  stdout.log
  stderr.log
  evaluation/
    result.json
    metrics.json
    reference/
    silicon/
```

`launch.json` has the pinned image ID, source HEAD, merge HEAD when a merge is in progress, file fingerprints, and the container ID. `evaluation/result.json` is written only by the evaluator. `bridge.json` says whether that file was parsed and whether it is eligible for an explicitly opted-in preliminary campaign. `accepted` and `trained` stay false: this command does not call `tell`.

Read `result.json` for `status`, `objective`, and the reference and silicon stopping records. Read `metrics.json` for `mean_field_enhancement` and the other metrics the evaluator actually produced. Solver text is in `evaluation/reference/solver.log` and `evaluation/silicon/solver.log`.

The model log's `224 × 104 × 76 = 1,770,496` counts cells between grid lines. The solver log's `1,819,125` is `225 × 105 × 77` grid points. They describe the same mesh. A `bridge.json` preview can say `eligible` while `accepted` and `trained` stay false. That reason means the result may be told later to an explicitly opted-in exploratory campaign. It has not been ingested.

The host Mac does not need a native openEMS binary for this path. Docker supplies the Linux solver. Those are different layers. A successful single smoke does not make the Linux affinity scheduler runnable on macOS, and it does not approve a search domain.

The adaptive controller on the Mac can also start one container per candidate. Each new execution stores one `identity.json` with a source manifest, a canonical baseline digest, and the resource and timeout contract. Container names and labels bind that execution id plus the image, source, config, and frozen-input digests. A later execution with the same campaign name does not adopt or cancel the first container. Fixture scores are labeled `INJECTED` and do not run openEMS. Per-job CPU, memory, and `OMP_NUM_THREADS` come from the campaign resources and stay in the frozen identity. A failed log collection does not remove the container or accept the score. `solver_ran` is read from the recorded execution: fixture and injected software runs stay false, and `physically_validated` stays false. An approved preliminary config can dry-run or, with an injected runtime, drive `evaluate_slot.py` through `Controller.run`; this checkout's tests do not start that solver. Cancel is confirmed only after the daemon reports the container is not running. Cleanup is reported separately and is not implied by that confirmation. `quota-N` is a logical slot name, not a pinned host CPU. Unknown engine time stays null. An execution without `identity.json`, or without the frozen baseline and source manifest, is left unchanged and cannot be resumed. The unapproved draft still cannot start a search:

```bash
.venv/bin/python scripts/adaptive_search.py integration-doctor --backend docker
.venv/bin/python scripts/adaptive_search.py integration-demo --backend docker --out runs/adaptive-docker/fixture-demo
.venv/bin/python scripts/adaptive_search.py integration-run --backend docker --config configs/adaptive/mac_preliminary_draft.json --out runs/adaptive-docker/DRAFT --dry-run
.venv/bin/python scripts/adaptive_search.py integration-status --campaign runs/adaptive-docker/fixture-demo/campaign --execution runs/adaptive-docker/fixture-demo/execution
```

While the run is active, the launcher prints a stage line about once a minute. Ctrl-C or the case timeout stops only the container ID recorded in that run's `launch.json`, then removes it after the stop is confirmed. If Docker cannot be reached, or an inspect times out, `launch.json` says `cleanup_unconfirmed` and the container is left in place. A timeout is not an exit. Do not stop every container with `docker ps -q`.

The earlier patch-antenna run showed that this image can execute openEMS. It is not a sensor result. The sensor smoke is the directory created by the command above. A preliminary result keeps `optimization_ready: false`. Mesh, boundary, and time-window sensitivity are still open, as are Nick's domain, Atharva's remaining solver checks, and a real Slurm allocation.
