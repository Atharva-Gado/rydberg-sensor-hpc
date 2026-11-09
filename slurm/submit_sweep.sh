#!/bin/bash
# Submit one concurrency cap as a Slurm job array.
#
# Prefer python3 scripts/sweep.py benchmark, which waits until one cap is
# complete before it submits the next. This script submits a single cap
# and returns. It does not choose an Euler partition, time limit, memory,
# Python module, or HFSS module.

set -euo pipefail

root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$root"

run_id=""
mode=""
config=""
concurrency=""
list="simulations/slot_widths.csv"
time_limit=""
memory=""
partition=""
cluster="unspecified"
python_module=""
venv=""
hfss_module=""

usage() {
  echo "usage: bash slurm/submit_sweep.sh --run-id ID --mode fake|hfss --concurrency N --partition NAME --time HH:MM:SS --mem SIZE [--cluster NAME] [--config FILE] [--list FILE] [--python-module NAME] [--venv DIR] [--hfss-module NAME]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --run-id)
      run_id=${2:?missing value after --run-id}
      shift 2
      ;;
    --mode)
      mode=${2:?missing value after --mode}
      shift 2
      ;;
    --config)
      config=${2:?missing value after --config}
      shift 2
      ;;
    --concurrency)
      concurrency=${2:?missing value after --concurrency}
      shift 2
      ;;
    --list)
      list=${2:?missing value after --list}
      shift 2
      ;;
    --time)
      time_limit=${2:?missing value after --time}
      shift 2
      ;;
    --mem)
      memory=${2:?missing value after --mem}
      shift 2
      ;;
    --partition)
      partition=${2:?missing value after --partition}
      shift 2
      ;;
    --cluster)
      cluster=${2:?missing value after --cluster}
      shift 2
      ;;
    --python-module)
      python_module=${2:?missing value after --python-module}
      shift 2
      ;;
    --venv)
      venv=${2:?missing value after --venv}
      shift 2
      ;;
    --hfss-module)
      hfss_module=${2:?missing value after --hfss-module}
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ -z "$run_id" || -z "$mode" || -z "$concurrency" ]]; then
  usage
  exit 1
fi

if [[ "$mode" == "hfss" && -z "$config" ]]; then
  echo "error: hfss mode requires --config; refusing to fall back to fake results" >&2
  exit 1
fi

if [[ "$mode" != "hfss" && -n "$config" ]]; then
  echo "error: config is only used with --mode hfss" >&2
  exit 1
fi

if [[ "$mode" != "hfss" && -n "$hfss_module" ]]; then
  echo "error: --hfss-module is only used with --mode hfss. The fake smoke test must not load HFSS." >&2
  exit 1
fi

if ! [[ "$concurrency" =~ ^[1-9][0-9]*$ ]]; then
  echo "error: concurrency must be a positive integer" >&2
  exit 1
fi

mkdir -p slurm/logs

if ! command -v sbatch >/dev/null 2>&1; then
  echo "error: sbatch was not found, so nothing was submitted and no run directory was created. SSH to the Euler login host from the course instructions and use python3 scripts/sweep.py. On this computer, python3 scripts/sweep.py demo runs the local placeholder campaign." >&2
  exit 1
fi

if [[ -z "$partition" || -z "$time_limit" || -z "$memory" ]]; then
  echo "error: --partition, --time, and --mem are required. Confirm the partition with sinfo. instruction is only an example for a course account, not a default, and this script has no default time or memory." >&2
  exit 1
fi

args=(
  python3 scripts/prepare_run.py
  --run-id "$run_id"
  --mode "$mode"
  --concurrency "$concurrency"
  --list "$list"
  --cluster "$cluster"
  --scheduler slurm
  --partition "$partition"
  --time "$time_limit"
  --mem "$memory"
)
if [[ -n "$config" ]]; then
  args+=(--config "$config")
fi
if [[ -n "$python_module" ]]; then
  args+=(--python-module "$python_module")
fi
if [[ -n "$venv" ]]; then
  args+=(--venv "$venv")
fi
if [[ -n "$hfss_module" ]]; then
  args+=(--hfss-module "$hfss_module")
fi

prep=$("${args[@]}")
tasks=""
run_dir=""
while IFS= read -r line; do
  case "$line" in
    TASKS=*)
      tasks=${line#TASKS=}
      ;;
    RUN_DIR=*)
      run_dir=${line#RUN_DIR=}
      ;;
  esac
done <<< "$prep"

if ! [[ "$tasks" =~ ^[1-9][0-9]*$ ]]; then
  echo "error: prepare did not report a task count" >&2
  exit 1
fi
if [[ -z "$run_dir" || ! -d "$run_dir" ]]; then
  echo "error: prepare did not report a run directory" >&2
  exit 1
fi

export_vars="ALL,RUN_DIR=${run_dir},RYDBERG_MODE=${mode}"
if [[ -n "$python_module" ]]; then
  export_vars="${export_vars},RYDBERG_PYTHON_MODULE=${python_module}"
fi
if [[ -n "$venv" ]]; then
  export_vars="${export_vars},RYDBERG_VENV=${venv}"
fi
if [[ -n "$hfss_module" ]]; then
  export_vars="${export_vars},RYDBERG_HFSS_MODULE=${hfss_module}"
fi

echo "submitting ${run_dir} as array 1-${tasks}%${concurrency}" >&2
sbatch \
  --chdir="$root" \
  --job-name=rydberg_sweep \
  --array="1-${tasks}%${concurrency}" \
  --time="$time_limit" \
  --mem="$memory" \
  --partition="$partition" \
  --output="slurm/logs/sweep_%A_%a.out" \
  --error="slurm/logs/sweep_%A_%a.out" \
  --export="$export_vars" \
  slurm/sweep_array.sh
