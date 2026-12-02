#!/usr/bin/env bash
# Local macOS + Colima runner for Codex gpt-6.1-terra (default: reasoning_effort=high).
#
# Thin wrapper around scripts/run_codex_gpt_6_2.sh so both runners share identical
# auth isolation, Docker verifier staging, retry handling, and run_summary logging.
# If --job-name is omitted, defaults to <task>_terra_s1 so outputs never collide with
# gpt-6.2-sol runs (<task>_s1).
#
# Usage:
#   ./scripts/run_codex_gpt_6_1_terra.sh -p tasks/strategy-skirmish
#   ./scripts/run_codex_gpt_6_1_terra.sh -p tasks/strategy-skirmish --job-name strategy-skirmish_terra_s1
#   ./scripts/run_codex_gpt_6_1_terra.sh -p tasks/strategy-skirmish --job-name strategy-skirmish_terra_s1 --skip-eval
#   ./scripts/run_codex_gpt_6_1_terra.sh -p tasks/strategy-skirmish --job-name strategy-skirmish_terra_s1 --eval-only
#   ./scripts/run_codex_gpt_6_1_terra.sh --ak reasoning_effort=medium -p tasks/strategy-skirmish --job-name strategy-skirmish_terra_med_s1

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

HAS_JOB_NAME=0
TASK_PATH=""
PREV_FLAG=""

for arg in "$@"; do
    case "$PREV_FLAG" in
        -p|--path)
            TASK_PATH="$arg"
            PREV_FLAG=""
            continue
            ;;
        --job-name)
            HAS_JOB_NAME=1
            PREV_FLAG=""
            continue
            ;;
    esac

    case "$arg" in
        -h|--help)
            cat <<'EOF'
Usage:
  ./scripts/run_codex_gpt_6_1_terra.sh -p tasks/<task> [--job-name <name>] [options]

Defaults:
  --model gpt-6.1-terra
  --ak reasoning_effort=high
  --job-name <task>_terra_s1   (when --job-name is omitted)

All options from scripts/run_codex_gpt_6_2.sh are supported (e.g. --skip-eval,
--eval-only, --stub-judge, --codex-use-api, --docker-image, --ak reasoning_effort=<v>).
Passing --ak reasoning_effort=<v>, --model <m>, or --job-name <name> overrides defaults.
EOF
            exit 0
            ;;
        -p|--path)
            PREV_FLAG="$arg"
            ;;
        --path=*)
            TASK_PATH="${arg#*=}"
            ;;
        --job-name)
            PREV_FLAG="$arg"
            ;;
        --job-name=*)
            HAS_JOB_NAME=1
            ;;
    esac
done

if [ "$HAS_JOB_NAME" -eq 0 ] && [ -n "$TASK_PATH" ]; then
    CLEAN_PATH="${TASK_PATH%/}"
    TASK_NAME="$(basename "$CLEAN_PATH")"
    SAFE_TASK="$(printf '%s' "$TASK_NAME" | tr -c 'A-Za-z0-9_-' '_')"
    exec "$SCRIPT_DIR/run_codex_gpt_6_2.sh" \
        --model gpt-6.1-terra \
        --ak reasoning_effort=high \
        --job-name "${SAFE_TASK}_terra_s1" \
        "$@"
fi

exec "$SCRIPT_DIR/run_codex_gpt_6_2.sh" \
    --model gpt-6.1-terra \
    --ak reasoning_effort=high \
    "$@"
