#!/bin/bash
#SBATCH --job-name=rydberg-adaptive
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=5
#SBATCH --mem=10G
#SBATCH --partition=instruction
#SBATCH --time=00:45:00
#SBATCH --no-requeue
set -euo pipefail
: "${REPO:?Set REPO to the synchronized repository}"
: "${VENV:?Set VENV to the host Python 3.12 virtualenv}"
: "${CONFIG:?Set CONFIG to one campaign config}"
: "${PROFILE:?Set PROFILE to the host Singularity profile}"
: "${RUN:?Set RUN to a new run directory, or the existing run for ACTION=resume}"
cd "$REPO"
if [[ -z ${SLURM_JOB_ID:-} ]]; then echo 'Requires Slurm allocation' >&2; exit 2; fi
if [[ ${SLURM_RESTART_COUNT:-0} != 0 ]]; then echo 'Requeue refused; resume explicitly' >&2; exit 2; fi
case ${ACTION:-run} in
  run)
    "$VENV/bin/python" scripts/adaptive_search.py integration-doctor --backend singularity --config "$CONFIG" --profile "$PROFILE"
    exec "$VENV/bin/python" scripts/adaptive_search.py integration-run --backend singularity --config "$CONFIG" --profile "$PROFILE" --out "$RUN" ;;
  resume)
    exec "$VENV/bin/python" scripts/adaptive_search.py integration-resume --backend singularity --run "$RUN" ;;
  *) echo 'ACTION must be run or resume' >&2; exit 2 ;;
esac
