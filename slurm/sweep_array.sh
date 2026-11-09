#!/bin/bash
# One design per Slurm array task.
#
# Resources are not set here. python3 scripts/sweep.py, or
# slurm/submit_sweep.sh, passes the partition, time limit, and memory on
# the sbatch command line after you confirm them on the cluster. This
# script does not name an Euler partition, a Python module, or an HFSS
# module.

#SBATCH --job-name=rydberg_sweep
#SBATCH --nodes=1
#SBATCH --ntasks=1
# Slurm opens these before the script runs, so slurm/logs/ must already exist.
#SBATCH --output=slurm/logs/sweep_%A_%a.out
#SBATCH --error=slurm/logs/sweep_%A_%a.out

set -euo pipefail

cd "${SLURM_SUBMIT_DIR:-$(pwd)}"

load_module() {
  local name=$1
  if ! type module >/dev/null 2>&1; then
    if [[ -f /etc/profile.d/modules.sh ]]; then
      # shellcheck disable=SC1091
      source /etc/profile.d/modules.sh
    elif [[ -f /usr/share/Modules/init/bash ]]; then
      # shellcheck disable=SC1091
      source /usr/share/Modules/init/bash
    elif [[ -f /usr/share/lmod/lmod/init/bash ]]; then
      # shellcheck disable=SC1091
      source /usr/share/lmod/lmod/init/bash
    fi
  fi
  if ! type module >/dev/null 2>&1; then
    echo "error: module '$name' was requested, but this batch shell has no module command. Use the cluster's own batch instructions to load modules. This script does not assume a module name." >&2
    exit 1
  fi
  module load "$name"
}

if [[ -n "${RYDBERG_PYTHON_MODULE:-}" ]]; then
  load_module "$RYDBERG_PYTHON_MODULE"
fi

if [[ -n "${RYDBERG_VENV:-}" ]]; then
  if [[ ! -f "${RYDBERG_VENV}/bin/activate" ]]; then
    echo "error: --venv ${RYDBERG_VENV} has no bin/activate. Pass the virtualenv directory built on this cluster, or omit --venv and pass --python-module after you confirm the module name." >&2
    exit 1
  fi
  # shellcheck disable=SC1091
  source "${RYDBERG_VENV}/bin/activate"
fi

if [[ -n "${RYDBERG_HFSS_MODULE:-}" && "${RYDBERG_MODE:-}" != "hfss" ]]; then
  echo "error: an HFSS module was set for a ${RYDBERG_MODE:-unset} job. The fake smoke test must not load HFSS." >&2
  exit 1
fi

if [[ "${RYDBERG_MODE:-}" == "hfss" && -n "${RYDBERG_HFSS_MODULE:-}" ]]; then
  load_module "$RYDBERG_HFSS_MODULE"
fi

python3 - <<'PY'
import sys

if sys.version_info < (3, 11):
    sys.stderr.write(
        "error: Python 3.11 or newer is required on the compute node. "
        f"This interpreter is {sys.version.split()[0]} ({sys.executable}). "
        "Pass --python-module with the module your account provides, "
        "or --venv with a virtualenv built on the cluster. "
        "Do not assume a module name.\n"
    )
    raise SystemExit(1)
PY

run_dir=${RUN_DIR:?RUN_DIR is not set. Submit with python3 scripts/sweep.py or slurm/submit_sweep.sh}
task=${SLURM_ARRAY_TASK_ID:?submit with sbatch --array=1-N%C}

python3 scripts/run_job.py --run "$run_dir" --task "$task"
