#!/bin/bash
#SBATCH --job-name=rydberg-adaptive
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=5
#SBATCH --mem=10G
#SBATCH --partition=interactive
#SBATCH --time=1-02:00:00
#SBATCH --hint=nomultithread
#SBATCH --no-requeue
set -euo pipefail
: "${REPO:?Set REPO to the synchronized repository}"
: "${VENV:?Set VENV to the host Python virtualenv}"
: "${RUN:?Set RUN to the absolute path of the run}"
: "${SLURM_JOB_ID:?Requires a Slurm allocation}"
: "${SLURM_CPUS_PER_TASK:?Requires --cpus-per-task}"
if [[ ${SLURM_RESTART_COUNT:-0} != 0 ]]; then echo 'Requeue refused' >&2; exit 2; fi
if [[ $REPO != /* || $VENV != /* || $RUN != /* ]]; then
  echo 'REPO, VENV and RUN must be absolute paths' >&2
  exit 2
fi
cd "$REPO"
action=${ACTION:-run}
case "$action" in
  run)
    : "${CONFIG:?Set CONFIG to one campaign config}"
    : "${PROFILE:?Set PROFILE to the host Singularity profile}"
    if [[ -e $RUN || -L $RUN ]]; then echo "Run already exists: $RUN" >&2; exit 2; fi ;;
  resume) ;;
  continue|continue-preview)
    if [[ -n ${GUARD_STOPPED_JOB:-} ]]; then
      : "${NEW_FAILURE_LIMIT:?Set NEW_FAILURE_LIMIT for failure guard continuation}"
      if [[ -n ${PREEMPTED_JOB:-} || -n ${PREEMPTED_REQUESTS:-} ]]; then
        echo 'Unset preemption variables for failure guard continuation' >&2
        exit 2
      fi
    else
      : "${PREEMPTED_JOB:?Set PREEMPTED_JOB to the original Slurm job ID}"
    fi
    if [[ -n ${MAX_WALL_SECONDS:-} || -n ${MAX_FAILED_EVALUATIONS:-} ]]; then
      echo 'Continuation inherits the original guards; unset MAX_WALL_SECONDS and MAX_FAILED_EVALUATIONS' >&2
      exit 2
    fi ;;

  *) echo 'ACTION must be run, resume, continue or continue-preview' >&2; exit 2 ;;
esac
set --
if [[ -n ${MAX_WALL_SECONDS:-} ]]; then set -- "$@" --max-wall-seconds "$MAX_WALL_SECONDS"; fi
if [[ -n ${MAX_FAILED_EVALUATIONS:-} ]]; then
  set -- "$@" --max-failed-evaluations "$MAX_FAILED_EVALUATIONS"
fi

printf 'job_id=%s node=%s partition=%s run=%s action=%s\n' \
  "$SLURM_JOB_ID" "${SLURMD_NODENAME:-unknown}" "${SLURM_JOB_PARTITION:-unknown}" "$RUN" "$action"
exec srun --ntasks=1 --cpus-per-task="$SLURM_CPUS_PER_TASK" --hint=nomultithread \
  --cpu-bind=threads /bin/bash -c '
    set -euo pipefail
    action=$1
    shift
    printf "step=%s node=%s cpus_per_task=%s mem_per_node_mib=%s mem_per_cpu_mib=%s\n" \
      "${SLURM_STEP_ID:-unknown}" "${SLURMD_NODENAME:-unknown}" "$SLURM_CPUS_PER_TASK" \
      "${SLURM_MEM_PER_NODE:-unknown}" "${SLURM_MEM_PER_CPU:-unknown}"
    cli=("$VENV/bin/python" -u scripts/adaptive_search.py)
    if [[ $action == continue || $action == continue-preview ]]; then
      flags=(--run "$RUN")
      if [[ -n ${GUARD_STOPPED_JOB:-} ]]; then
        flags+=(--guard-stopped-job "$GUARD_STOPPED_JOB" --new-failure-limit "$NEW_FAILURE_LIMIT")
      else
        flags+=(--preempted-job "$PREEMPTED_JOB")
      fi
      if [[ $action == continue-preview ]]; then flags+=(--dry-run); fi
      if [[ -n ${PREEMPTED_REQUESTS:-} ]]; then
        read -r -a request_ids <<< "$PREEMPTED_REQUESTS"
        for request in "${request_ids[@]}"; do flags+=(--preempted-request "$request"); done
      fi
      exec "${cli[@]}" integration-continue "${flags[@]}"
    fi
    if [[ $action == resume ]]; then
      exec "${cli[@]}" integration-resume --backend singularity --run "$RUN" "$@"
    fi
    "${cli[@]}" integration-doctor --backend singularity --config "$CONFIG" --profile "$PROFILE"
    exec "${cli[@]}" integration-run --backend singularity --config "$CONFIG" \
      --profile "$PROFILE" --out "$RUN" "$@"
  ' euler-adaptive-step "$action" "$@"
