# Euler Singularity adaptive search — review before execution

This backend reuses AdaptiveSession, Controller, ask/tell, BO, result parser and
preliminary opt-in. The optimizer runs in the host Python venv; only the frozen
evaluator pipeline runs in the SIF using Python 3.10. Docker remains supported.
This change has local injected tests only. No Euler login, submission, SIF launch
or physical measurement was performed during implementation.

## Files and boundary

- Host profile: `configs/profiles/euler_singularity.example.json`. The supplied
  account-specific SIF path is an example profile, never a default in code.
- Formal configs: `configs/adaptive/euler_2d_seed0_{bo,sobol,random}.json`.
- Smaller checks: `configs/adaptive/euler_smoke.json` (one Sobol attempt),
  `configs/adaptive/euler_pilot.json` (eight BO attempts, two workers).
- Batch entry: `scripts/euler_adaptive.sbatch`, invokes the public CLI.

Formal configs retain seed 0, 64 candidates, budget 24, six warmup points,
width 2.0–2.4 mm/gap 0.5–0.75 mm with 0.025 mm steps. The same domain, seed,
pool generation and first six Sobol candidates give all policies the same pool
and warmup. Pilot baseline, mesh, materials, 60000 timesteps, objective and
1800/5400/7200 second reference/silicon/case timeouts are unchanged.
All results remain OPENEMS_PRELIMINARY, physically_validated=false.

Each worker requests 2 CPU threads and 4 GiB; worker totals are 4 CPUs/8 GiB.
The allocation is **5 CPUs/10 GiB**, including 1 CPU/2 GiB reserved for the host
controller. Resource checks require Linux, SLURM_JOB_ID, one node, sufficient
SLURM_CPUS_PER_TASK, process affinity and known Slurm memory. Login-node run and
resume are refused. CPU affinity slices are disjoint between workers; the
reserved CPU is excluded. Active process adoption also requires the same Slurm job
and compatible affinity; completed terminal records can be read in a new allocation. Per-process virtual address space is limited to 4 GiB;
this is not a per-worker aggregate RSS cgroup. Slurm must enforce the allocation
memory limit. Verify actual Singularity memory behavior in the pilot.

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
config, baseline, supervisor digest and resource/time limits. Resume uses these
stored values, never a new profile. Modified SIF/source/supervisor is refused.
Report/status are read-only and work without a local SIF or runtime.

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
change versions. This CPU-only install has not been executed on Euler.

Copy the example profile to a new local profile if paths/reserves differ. Change
SIF path and its actual digest together for a new execution; do not alter an old
execution. `executable` can be an absolute Singularity binary path. Supplied SIF
SHA-256 is ca13e11ca38d9f51242899f50afdafd52217b66c23d75d7e701d4b09a0626149.

## Ordered Euler acceptance stages

First obtain a **single-node compute allocation** with the site's supported
interactive command (partition access is not presumed). Then:

```bash
cd "$REPO"
export PROFILE=configs/profiles/euler_singularity.example.json
export CONFIG=configs/adaptive/euler_2d_seed0_bo.json
export RUN_ROOT=/path/to/compute-visible/scratch/rydberg-adaptive
"$VENV/bin/python" scripts/adaptive_search.py integration-doctor --backend singularity --config "$CONFIG" --profile "$PROFILE"
"$VENV/bin/python" scripts/adaptive_search.py integration-run --backend singularity --config "$CONFIG" --profile "$PROFILE" --out "$RUN_ROOT/NEW_CHECK" --dry-run
"$VENV/bin/python" -m unittest tests.test_singularity_backend
```

Doctor success requires execution_ready=true, SIF digest locally verified, no
limitations, sufficient allocation/affinity, and Singularity executable present.
It only runs `singularity --version`, never a container. Away from Euler dry-run
can print the expected SIF and valid pool but explicitly reports not ready; it
creates no run or child process. Unit tests are injected and create no containers.

A short runtime check inside the allocation (seconds, no openEMS):

```bash
singularity exec --cleanenv --contain --no-home --no-mount cwd,hostfs,bind-paths \
  /srv/home/ylee965/containers/rydberg-openems-amd64.sif \
  python3 -c 'import sys; print(sys.version); assert sys.version_info[:2] == (3, 10)'
```

Only after those checks pass, use the batch entry for smoke, pilot, then formal
policies. These commands start solver work when submitted; do not run during code
review. The examples stay within instruction's 45-minute ceiling:

```bash
export CONFIG=configs/adaptive/euler_smoke.json
export RUN="$RUN_ROOT/NEW_SMOKE"
sbatch --partition=instruction --time=00:45:00 --cpus-per-task=5 --mem=10G \
  --export=ALL scripts/euler_adaptive.sbatch
# After successful smoke, separately:
export CONFIG=configs/adaptive/euler_pilot.json
export RUN="$RUN_ROOT/NEW_PILOT"
sbatch --partition=instruction --time=00:45:00 --cpus-per-task=5 --mem=10G \
  --export=ALL scripts/euler_adaptive.sbatch
```

Smoke success: accepted=1, failed=0, pending=0, owned process group reaped,
logs collected and solver result eligible through the existing parser. Pilot
success: accepted=8 with the same conditions, at most two simultaneous workers,
and BO selections with pending points. No performance claims from these checks.

**Time feasibility is a real blocker:** one unchanged case may take up to 7200 s,
which exceeds instruction's 2700 s allocation limit. Smoke/pilot/formal completion
cannot be guaranteed there. Do not increase instruction time or assume research
access. Before formal work, obtain a verified partition/allocation with an approved
sufficient time limit, or report partial results. With no failures a conservative
case-time upper bound is 24×7200/2 = 86400 s per policy, plus overhead; this is an
upper bound, not a runtime prediction. Three policies must be sequential.

For each formal stage, set CONFIG to `euler_2d_seed0_bo.json`, then `...sobol.json`,
then `...random.json` with distinct new RUN paths. Submit the same batch script
using only verified partition/time/CPU/memory options. Check accepted=24,
failed=0, pending=0 and confirmed cleanup before submitting the next policy.
Do not paste three sbatch submissions together; that would run them concurrently.

Read-only status/report (host venv, no solver launch):

```bash
"$VENV/bin/python" scripts/adaptive_search.py integration-status --run "$RUN"
"$VENV/bin/python" scripts/adaptive_search.py integration-report --run "$RUN" --out report/euler/NEW_REPORT
```

Cancel while the owning allocation and node are still available:

```bash
"$VENV/bin/python" scripts/adaptive_search.py integration-cancel --backend singularity --run "$RUN"
```

It verifies host, boot identity and process start token before signaling only its
own group. Confirmed timeout/cancel/failure never trains from stale result JSON.
Uncertain launch, lost node, missing terminal record, or unconfirmed cleanup keeps
the slot occupied and prevents a duplicate launch. No killall or global cleanup.

The batch script refuses SLURM_RESTART_COUNT>0 and uses --no-requeue. It refuses
an existing RUN for ACTION=run. For explicit resume, keep RUN and set ACTION=resume,
then submit into an eligible allocation on the owning node while processes remain
observable. A completed terminal result is delivered only once. An interrupted
allocation without supervisor terminal evidence is deliberately blocked; automatic
cross-node recovery/adoption and preemption recovery are **not verified**. Do not
remove identity/process records or create another run to bypass pending work.

## Local evidence and remaining verification

Mac tests cover argument/bind/env construction, digest rejection, allocation and
login rejection, no-write dry-run, controller terminal semantics and resume, plus
existing Docker regressions. They do not demonstrate a Linux process launch,
Singularity filesystem isolation, Slurm cgroup enforcement, Euler CPU wheels,
actual evaluator success or preemption recovery. Run the stages above and return
the raw identity, process records, journal and report for independent verification.

Flag reference: [SingularityCE 4.5 exec](https://docs.sylabs.io/guides/latest/user-guide/cli/singularity_exec.html).

Doctor/dry-run stop by returning; the short software/container fixture can be
interrupted with Ctrl-C and has no solver. For smoke/pilot/formal work, cancel
through the owning allocation CLI above, confirm cleanup, then use scancel on
that specific Slurm job if needed. Do not use broad process-name termination.
