#!/usr/bin/env bash
# Run the paired GameCraft experiments from any working directory.
set -euo pipefail
cd "$(dirname "$0")/.."
exec "${PYTHON:-python3}" -B -u scripts/auto_research/abc_runner.py "$@"
