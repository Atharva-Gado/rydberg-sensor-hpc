#!/bin/sh
# Create .venv and install the project plus Ruff and Pyright.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
python3 -m venv "$root/.venv"
"$root/.venv/bin/pip" install --upgrade pip
"$root/.venv/bin/pip" install -r "$root/requirements-dev.txt"
