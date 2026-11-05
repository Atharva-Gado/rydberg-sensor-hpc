#!/bin/bash
# One slot width per Slurm array task. Task N runs row N of the design list.
# Submit from the repository root, with one task per slot width:
#   sbatch --array=1-8 slurm/sweep_array.sh

#SBATCH --time=00:10:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --mem=1G
#SBATCH --partition=shared
#SBATCH -J rydberg_sweep
# Slurm opens these before the script runs, so slurm/logs/ must already exist.
#SBATCH -o slurm/logs/sweep_%A_%a.out
#SBATCH -e slurm/logs/sweep_%A_%a.out

set -euo pipefail

cd "${SLURM_SUBMIT_DIR:-$(pwd)}"

list=simulations/slot_widths.csv
task=${SLURM_ARRAY_TASK_ID:?submit with sbatch --array=1-N}

# Row 1 of the list is the header, so task N is line N + 1.
width=$(sed -n "$((task + 1))p" "$list" | tr -d '[:space:]')
if [ -z "$width" ]; then
    echo "task $task: no slot width on row $task of $list" >&2
    exit 1
fi

mkdir -p results/parts
start=$(date +%s)
python3 scripts/run_one.py "$width" --output "results/parts/slot_${task}.csv"
end=$(date +%s)
echo "task $task: slot $width mm took $((end - start)) s"
