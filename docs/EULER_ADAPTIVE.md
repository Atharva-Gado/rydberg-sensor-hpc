# Euler Singularity adaptive search — review before execution

This backend reuses AdaptiveSession, Controller, ask/tell, BO, result parser and
preliminary opt-in. The optimizer runs in the host Python venv; only the frozen
evaluator pipeline runs in the SIF using Python 3.10. Docker remains supported.
The implementation was first checked using local injected tests. Subsequent
operator records cover a successful single-case smoke, a failed two-worker pilot
and a successful two-case check after changing CPU placement. The corresponding
raw Euler run directories remain on Euler.

## Observed Euler execution status (2026-11-27)

| Job | Test | Operator-supplied outcome |
| --- | --- | --- |
| 131125 | Batch single-case smoke | COMPLETED, 1 accepted / 0 failed / 0 pending; 5410.72 s; 3.666372× at 2.2 × 0.65 mm |
| 131257 | Two-worker, eight-attempt pilot | FAILED, 0 accepted / 8 failed / 0 pending; 25430.21 s; no objective |
| 131640 | euler146 topology inspection | CPUs 162 and 330 share socket 1/core 73. CPUs 161 and 329 share socket 1/core 72. |
| 131645 | Bound step on euler01 | Five distinct physical cores. Doctor ready with no limitations. Exit 0. |
| 131664 | Two cases on euler146 | COMPLETED, exit 0. CPU IDs 162–166 map to five distinct cores 73–77 on socket 1. 2 attempts / 2 accepted / 0 failed / 0 pending. |
| 131056 | Earlier interactive smoke | Allocation failed with signal 9 after 17m47s; no confirmed root cause |

First/last pilot solver logs advance to 21185 / 22401 timesteps but have not
reached the -50 dB stopping criterion before the silicon timeout of 5400 s.
They did not hit the 60000-timestep cap. The operator reports all eight silicon
timeouts. In the old allocation, worker CPU lists [162,166] and [329,330]
overlapped on physical core 73 despite distinct logical CPU IDs.

The operator's 131664 run is
`/srv/home/ylee965/rydberg-runs/euler-corefix-20261127T200737Z`. It evaluated
(2.2, 0.65) and (2.225, 0.5) mm in 5382.320109128952 s, with best objective
5.753168746080406. Its budget and warmup were both two, so it did not exercise
qLogNEI. Physics, mesh, the 60000-timestep cap and timeouts stayed the same.
The records support CPU placement as a factor. A unique cause and an exact
speedup remain unestablished. Formal submission below is a separate operator
action.

## Files and boundary

- Host profile: `configs/profiles/euler_singularity.example.json`. The supplied
  account-specific SIF path is an example profile, never a default in code.
- Formal configs: `configs/adaptive/euler_2d_seed{0,1,2}_{bo,sobol}.json`.
- Smaller checks: `configs/adaptive/euler_smoke.json` (one Sobol attempt),
  `configs/adaptive/euler_pilot.json` (eight BO attempts, two workers).
- Batch entry: `scripts/euler_adaptive.sbatch`, invokes the public CLI.

Formal configs use seeds 0, 1 and 2 with 64 candidates, 24 attempts and six warmup points,
width 2.0–2.4 mm/gap 0.5–0.75 mm with 0.025 mm steps. The same domain, seed,
pool generation and six ordered warmup points match exactly for BO and Fixed Sobol
within each seed. The three seeds generate distinct pools. They are search
repeats over different pools. Each measurement is made in its own campaign,
and Mac data is not loaded as GP observations. Pilot baseline, mesh, materials, 60000 timesteps, objective and
1800/5400/7200 second reference/silicon/case timeouts are unchanged.
All results remain OPENEMS_PRELIMINARY, physically_validated=false.

Each worker requests 2 CPU threads and 4 GiB; worker totals are 4 CPUs/8 GiB.
The allocation is **5 CPUs/10 GiB**, including 1 CPU/2 GiB reserved for the host
controller. Resource checks require Linux, SLURM_JOB_ID, one node, sufficient
SLURM_CPUS_PER_TASK, process affinity and known Slurm memory. Login-node run and
resume are refused. The backend requires a bound task step and limits selection
to its allowed affinity. It verifies each selected CPU's Linux sysfs
`(physical_package_id, core_id)` before launch. The worker groups and the
controller reserve use distinct physical cores both within and across groups.
Doctor shows the CPU IDs, socket/core pairs and worker groups. The controller
reserve is logical. The controller process retains the full step mask, while
worker processes are pinned to their assigned groups. This does not isolate
controller execution to the reserved CPU. Per-process virtual address space is
limited to 4 GiB. Slurm enforces the job-level memory limit where configured.


Singularity exec uses cleanenv, a contained filesystem, disabled host home/CWD
and administrator bind paths, explicit source/input read-only binds and one
attempt work bind. OMP/BLAS thread counts are explicit. Host Singularity/Apptainer
environment overrides are stripped. New run roots must be outside the source checkout (set RUN_ROOT to actual compute-visible
scratch/work storage); an in-checkout output is rejected before run creation.
No simulation writes are directed into the original repo.
Site mount/namespace policies and actual image compatibility still require Euler
validation; unavailable containment features must cause a stop, not weaker binds.

The common external-attempt transport retains legacy `container_id` and
`docker_quota` field names for compatibility, but new identity/attempt backend
is singularity. Those fields identify persisted owned process records, not a
Docker daemon. Identity also freezes SIF path/digest, profile, source manifest,
config, baseline, supervisor digest, resource/time limits and the verified CPU
placement. The job and step allocation appear in the log and frozen identity.
Each process record stores its assigned CPU group, topology and allocation.
Resume requires the frozen placement. Older runs without frozen topology are
available for status, report and safe cancellation, with further launches
refused. Modified SIF/source/supervisor is refused for execution. Status and
report can be read without a local SIF or runtime.

Measured-dataset import currently **rejects Singularity identities explicitly**.
It has not received equivalent SIF/process-record evidence validation; do not
rename the backend or combine these runs into a Docker measured dataset. Individual
integration-report remains available with the existing parser and journal checks.

## Synchronize all current source, including uncommitted files

On the development Mac, review the rsync preview first. Replace the destination;
these are commands for the operator, not commands run during this implementation.
No Git commit or remote Git state is assumed. No --delete is used.

```bash
git ls-files --cached --others --exclude-standard -z > /tmp/rydberg-source-files
rsync -avn --from0 --files-from=/tmp/rydberg-source-files \
  --exclude='.venv/' --exclude='.git/' --exclude='runs/' \
  --exclude='analysis/' --exclude='audit/' --exclude='report/' --exclude='results/' \
  --exclude='.aws/' --exclude='.codex/' --exclude='.agents/' \
  --exclude='.cursor/' --exclude='.vscode/' --exclude='myserver/' \
  ./ YOUR_EULER_HOST:YOUR_REPO_PATH/
```

After reviewing, repeat with `-av` instead of `-avn`. The evaluator's runtime
source snapshot is created from this synchronized tree for each new run.

## Host Python 3.12 CPU-only installation

On Euler (not in container Python 3.10), set your paths explicitly:

```bash
export REPO=/path/to/synchronized/rydberg-sensor-hpc
export VENV=/srv/home/ylee965/.venvs/rydberg-search
cd "$REPO"
python3.12 -m venv "$VENV"
"$VENV/bin/python" -m pip install 'torch==2.15.0' --index-url https://download.pytorch.org/whl/cpu
"$VENV/bin/python" -m pip install -e . -r requirements-search.txt
"$VENV/bin/python" -m pip check
"$VENV/bin/python" -c 'import torch; print(torch.__version__, torch.version.cuda); assert torch.version.cuda is None'
```

Pins are unchanged. If the exact CPU wheel is unavailable for Python 3.12 on
Euler, stop and report the install failure; do not silently install CUDA or
change versions. The operator subsequently reported torch 2.15.0+cpu, CUDA=None and SEARCH_ENV_OK
on Euler Python 3.12.15. This does not establish installation on every host.

Copy the example profile to a new local profile if paths/reserves differ. Change
SIF path and its actual digest together for a new execution; do not alter an old
execution. `executable` can be an absolute Singularity binary path. Supplied SIF
SHA-256 is ca13e11ca38d9f51242899f50afdafd52217b66c23d75d7e701d4b09a0626149.

## Submit seed 0 BO on Euler

Run the following from the Euler login shell after synchronizing the checkout
and setting up its host venv. Set `REPO` and `RUN_ROOT` to the paths you use on
Euler. `RUN_ROOT` must be compute-visible and outside the checkout.

```bash
export REPO=/srv/home/ylee965/rydberg-sensor-hpc
export VENV=/srv/home/ylee965/.venvs/rydberg-search
export RUN_ROOT=/srv/home/ylee965/rydberg-runs
export PROFILE="$REPO/configs/profiles/euler_singularity.example.json"
export ROUND_ID="euler-formal-$(date -u +%Y%m%dT%H%M%SZ)"
export SEED=0 POLICY=bo ACTION=run
export MAX_WALL_SECONDS=90000 MAX_FAILED_EVALUATIONS=2
export CONFIG="$REPO/configs/adaptive/euler_2d_seed${SEED}_${POLICY}.json"
export RUN="$RUN_ROOT/$ROUND_ID/seed${SEED}-${POLICY}"
LOG_DIR="$RUN_ROOT/$ROUND_ID/logs"
mkdir -p "$LOG_DIR"
cd "$REPO"
"$VENV/bin/python" scripts/adaptive_search.py integration-run \
  --backend singularity --config "$CONFIG" --profile "$PROFILE" --out "$RUN" \
  --max-wall-seconds "$MAX_WALL_SECONDS" --max-failed-evaluations "$MAX_FAILED_EVALUATIONS" \
  --dry-run
```

The login-shell preview checks the config and pool and should report that the
Slurm execution is unavailable there. On the compute node, doctor must report
`execution_ready=true` and `limitations=[]`. The batch entry runs doctor then
`exec`s the controller inside one `srun` step using the step's CPU binding. It
refuses an existing run directory and Slurm requeue. The 26-hour interactive
example is based on the operator's observed MaxTime. Use it when your allocation
and account permit it. No node constraint or research account is assumed.

```bash
JOB=$(sbatch --parsable --partition=interactive --time=1-02:00:00 \
  --cpus-per-task=5 --mem=10G --hint=nomultithread --no-requeue \
  --export=ALL --output="$LOG_DIR/%j.log" "$REPO/scripts/euler_adaptive.sbatch") &&
JOB_ID=${JOB%%;*} &&
printf 'job_id=%s\nrun=%s\nconfig=%s\nprofile=%s\n' "$JOB_ID" "$RUN" "$CONFIG" "$PROFILE" \
  | tee "$LOG_DIR/$JOB_ID.submit"
```

24 attempts with two workers and a 7200 s case limit can take about 24 hours
of solver slots plus controller and cleanup overhead. The two-case 90-minute
check cannot predict that 24 cases will finish within 12 hours. The 90000 s
campaign wall guard and two-failure guard apply independently of Slurm time
and the original reference/silicon/case timeouts. Failed attempts consume the
24-attempt budget. The report marks a guard stop or a run short of 24 terminal
attempts as `incomplete`, including cases where Slurm terminated the step.
Keep partial results and report them as partial. Resume retains budgets and
guards. Neither guard is reset to obtain extra attempts.

Inspect seed 0 BO before submitting seed 0 Fixed Sobol. To submit the second
job, keep the round/profile, set `SEED=0 POLICY=sobol`, recompute `CONFIG` and
`RUN`, and repeat the preview and single submission above. Review the seed 0
pair before continuing with seed 1 BO and Sobol, then seed 2 BO and Sobol.
Each submission uses a fresh run path. The existing Random and smaller smoke
and pilot configs are outside the formal comparison.

## Find, stop, resume and report a run

After reconnecting, fill in the recorded round and job ID. The job log prints
the absolute run path, actual node, job/step and allocation. Doctor prints
the verified topology. Slurm may create the log only once the job starts.

```bash
export REPO=/srv/home/ylee965/rydberg-sensor-hpc
export VENV=/srv/home/ylee965/.venvs/rydberg-search
export RUN_ROOT=/srv/home/ylee965/rydberg-runs
ROUND_ID=YOUR_ROUND_ID
JOB_ID=YOUR_JOB_ID
LOG_DIR="$RUN_ROOT/$ROUND_ID/logs"
cat "$LOG_DIR/$JOB_ID.submit"
squeue -j "$JOB_ID"
sacct -j "$JOB_ID" --format=JobID,State,ExitCode,Elapsed,Timelimit,NodeList,AllocCPUS,ReqMem
tail -n 60 "$LOG_DIR/$JOB_ID.log"
export RUN="$(sed -n 's/^run=//p' "$LOG_DIR/$JOB_ID.submit")"
cd "$REPO"
"$VENV/bin/python" scripts/adaptive_search.py integration-status --run "$RUN"
"$VENV/bin/python" scripts/adaptive_search.py integration-report --run "$RUN" \
  --out "$RUN_ROOT/$ROUND_ID/reports/$JOB_ID"
```

Status is available after the run is initialized. Generate the final report
after the controller exits. The report directory must be new.

For a running Controller that holds the execution lock, request termination
of its specific step using the `step=` value in the log. For a queued job use
`scancel "$JOB_ID"` instead. Check run status and cleanup after stopping.

```bash
STEP_ID=YOUR_STEP_ID
scancel --signal=TERM "$JOB_ID.$STEP_ID"
```

If the controller is gone but the owned worker remains on the original compute
host, run this on that host with the execution lock available. On the login
host, use Slurm job/step controls. An unconfirmed cancellation retains the
slot and requires ownership evidence.

```bash
"$VENV/bin/python" scripts/adaptive_search.py integration-cancel --backend singularity --run "$RUN"
```

For intentional recovery, run the resume action from the **same live allocation
and host** with matching physical groups. The existing step/controller must no
longer hold the execution lock. Resume reads the stored settings. It checks
the current bound placement and requires original job/host ownership for
active work. It does not automatically recover an active worker across
allocations or retry work with uncertain terminal state.

```bash
export ACTION=resume
unset MAX_WALL_SECONDS MAX_FAILED_EVALUATIONS
bash "$REPO/scripts/euler_adaptive.sbatch"
```

This invokes the script inside an existing allocation. A fresh `sbatch`
would be a different allocation and is not an active-worker recovery method.
Keep the original run and its evidence if the prior allocation ended with
unknown work.

## Comparison evidence to retain

For each of the six runs retain job/step, allocation, actual node, CPU groups
and topology, SIF digest, source/config identity, issued/accepted/failed/pending
counts, best objective and geometry, and warmup versus post-warmup improvement.
Archive the report and attempted-evaluation records with failure and cancellation
costs. Use request/attempt order for best score versus attempted evaluations,
including failures in the denominator. The existing progress plot's count
axis uses accepted observations. Use valid completion time evidence for best
score versus elapsed time. Leave unknown durations or costs unknown.

BO and Fixed Sobol compare selection policies using the same dynamic refill
schedule. This compares neither refill with fixed batches nor independent
physical replications. The outcomes determine the ranking. No post hoc target
is used to claim a speedup.

Mac tests use injected affinity/sysfs, a mock step and local software runtimes.
The supplied Euler job records cover real execution with the operator's
placement. The amended batch script and topology guard have yet to run on Euler.

Command references: [Slurm srun binding and step status](https://slurm.schedmd.com/srun.html),
[Slurm scancel step signals](https://slurm.schedmd.com/scancel.html) and
[SingularityCE 4.5 exec](https://docs.sylabs.io/guides/latest/user-guide/cli/singularity_exec.html).

## Continue a settled preempted allocation

Use `integration-continue` on the original run inside a new CPU-bound Slurm
step. The existing batch entry accepts `ACTION=continue-preview` and
`ACTION=continue`. Ordinary resume remains restricted to the execution's
original job and physical placement. If you need to reopen a continuation
within its own live allocation, use `integration-resume --backend singularity
--run "$RUN"` with the matching placement and the old controller lock released.
The run alias selects the latest execution. An incomplete continuation directory
blocks resume.

The continuation matches the frozen Slurm job ID, caller account, execution node
and controller interval in UTC against [sacct](https://slurm.schedmd.com/sacct.html).
Reused job IDs are allowed when exactly one record matches and it is PREEMPTED.
It verifies controller and attempt terminal evidence, and matches the original journal, inputs, accepted results,
frozen baseline, SIF and source. Missing ownership or cleanup evidence blocks
continuation without signalling an old process. The operator can name the
trailing preemption cancellations explicitly. Each named request must have
a matching terminal exit 143 with no accepted score, confirmed group cleanup,
and a terminal observation within 120 seconds of the accounting end time.
That window allows for accounting resolution and controller cleanup. The
command records this attribution and supporting evidence in the new identity.

For the operator-supplied job 131901, the expected journal is 10 issued,
8 accepted, 2 unqualified results and 0 pending. The preview should show 14
attempts remaining and a failure-guard count of 0 if both named cancellations
are corroborated and there were no other failures. The journal retains both
original failures. The original failure threshold still counts every
non-exempt solver failure. The remaining wall guard subtracts prior controller
active intervals from the original limit. Time between allocations is excluded.
The original run directory and files remain where they are, and the new
execution is under `epochs/epoch-0001/`. Request IDs continue from
`req-0010` with the existing BO observations and seed.

After syncing the current source from the Mac using the instructions above,
submit only the preview first. Adjust `REPO` and `VENV` if needed.

```bash
export REPO=/srv/home/ylee965/rydberg-sensor-hpc
export VENV=/srv/home/ylee965/.venvs/rydberg-search
export RUN=/srv/home/ylee965/rydberg-runs/euler-formal-20261127T230802Z/seed0-bo
export PREEMPTED_JOB=131901
export PREEMPTED_REQUESTS='req-0008 req-0009'
unset MAX_WALL_SECONDS MAX_FAILED_EVALUATIONS
export LOG_DIR="$(dirname "$RUN")/logs"
mkdir -p "$LOG_DIR"
cd "$REPO"

ACTION=continue-preview sbatch --parsable --partition=interactive --time=00:15:00 \
  --cpus-per-task=5 --mem=10G --hint=nomultithread --no-requeue --export=ALL \
  --output="$LOG_DIR/continue-preview-%j.log" scripts/euler_adaptive.sbatch
```

Read the preview log for the submitted job ID. Confirm the 14-attempt balance,
prior failure counts, explicit exceptions and valid new topology. If it rejects
the evidence, investigate the original files and accounting rather than
changing the run or its budget. When the preview passes, submit one continuation
using a site-approved limit. The example uses the previously documented
26-hour allocation. The frozen wall guard still caps controller activity.

```bash
ACTION=continue sbatch --parsable --partition=interactive --time=1-02:00:00 \
  --cpus-per-task=5 --mem=10G --hint=nomultithread --no-requeue --export=ALL \
  --output="$LOG_DIR/continue-%j.log" scripts/euler_adaptive.sbatch
```

Repeating continuation for job 131901 is rejected once its successor exists.
Use Slurm job/step controls while the new controller holds the run lock.
`integration-status --run "$RUN"` and `integration-cancel --backend singularity
--run "$RUN"` target the latest execution. The latter still requires
process ownership and the controller lock to be available. Report from the
original run path to combine all epochs.

```bash
"$VENV/bin/python" scripts/adaptive_search.py integration-status --run "$RUN"
"$VENV/bin/python" scripts/adaptive_search.py integration-report --run "$RUN" \
  --out "$(dirname "$RUN")/reports/seed0-bo-with-continuation"
```

The report keeps journal counts, adds preemption and other cancellation
classifications, and includes controller-observed attempt costs per epoch.
Those costs can include collection and cleanup and can overlap between workers.
It reports the sum of controller active intervals separately from calendar
elapsed time, which covers the gaps between allocations. Missing time evidence
remains unknown. A run with fewer than 24 terminal attempts remains incomplete.
The current continuation was tested with local fixtures. The real 131901
evidence is operator-supplied and the first Euler preview must verify it.
