#!/usr/bin/env bash
# Use the project-owned native openEMS/Octave binaries and their matching libraries.
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
environment_dir="$project_dir/environment"
if [[ ! -x "$environment_dir/bin/openEMS" || ! -f "$environment_dir/ready" ]]; then
    echo "Native environment is not ready: $environment_dir" >&2
    exit 1
fi
export PATH="$environment_dir/bin:$PATH"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-2}"
export OPENBLAS_NUM_THREADS=1
cd "$project_dir"
exec "$@"
