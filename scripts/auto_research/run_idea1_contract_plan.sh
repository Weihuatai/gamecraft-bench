#!/usr/bin/env bash
# AR-Exp1 runner using the local macOS + Colima baseline staging.

set -euo pipefail

usage() {
    cat <<'EOF'
Usage:
  ./scripts/auto_research/run_idea1_contract_plan.sh -p tasks/<task> [options]

Core options:
  -p, --path <dir>            Task directory (e.g. tasks/strategy-skirmish)
  --ak reasoning_effort=<v>   Codex reasoning effort (default: high)
  --plan-v2                   Group B short task-specific planning protocol
  --job-name <name>           Project name under jobs/manual/ (default: ar_idea1_<task>_<model_short>)
  --no-delete                 Keep generated game directory (default)
  --delete                    Remove generated game directory after evaluation

Local environment / experiment options:
  --model <model>             Codex model override (default: gpt-6.1-terra)
  --codex-use-api             Use OPENAI_API_KEY from .env for Codex generation instead of
                              your logged-in local Codex account (default: local account)
  --sandbox <mode>            Codex sandbox mode: danger-full-access | workspace-write | read-only
                              (default: danger-full-access so ./game-dev can reach Colima Docker socket)
  --skip-eval                 Run Codex generation only; skip verifier container
  --eval-only                 Skip Codex generation; run verifier on the existing project
  --replay-reference <file>   Use the original generator preview manifest for this --eval-only job
  --capture-replay-reference  Record reference evidence offline and exit (for an existing job, use --eval-only)
  --stub-judge [score]        Use offline StubJudge instead of live API judge (default score: 0.75)
  --docker-context <ctx>      Docker context (default: colima-gamecraft-bench)
  --docker-image <img:tag>    Verifier image (default: gamecraft-verifier-smoke:d64cc5d-judge-usage)
  -h, --help                  Show this help message
EOF
}

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

MODEL="gpt-6.1-terra"
TASK_PATH=""
REASONING_EFFORT="high"
JOB_NAME=""
PLAN_V2=1
DELETE_GAME=0
SKIP_EVAL=0
EVAL_ONLY=0
REPLAY_REFERENCE_OVERRIDE=""
CAPTURE_REPLAY_REFERENCE=0
USE_STUB_JUDGE=0
STUB_SCORE="0.75"
CODEX_USE_API=0
SANDBOX_MODE="danger-full-access"
DOCKER_CONTEXT="${GAMECRAFT_BENCH_DOCKER_CONTEXT:-colima-gamecraft-bench}"
DOCKER_IMAGE="${GAMECRAFT_BENCH_DOCKER_IMAGE:-gamecraft-verifier-smoke:d64cc5d-judge-usage}"
MAX_RETRIES=3
RETRY_BACKOFF_SEC=60

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        -p|--path)
            shift
            [ "$#" -gt 0 ] || { echo "error: -p/--path requires an argument" >&2; exit 2; }
            TASK_PATH="$1"
            ;;
        --path=*)
            TASK_PATH="${1#*=}"
            ;;
        --ak)
            shift
            [ "$#" -gt 0 ] || { echo "error: --ak requires key=value" >&2; exit 2; }
            case "$1" in
                reasoning_effort=*) REASONING_EFFORT="${1#*=}" ;;
                *) echo "warning: ignoring unsupported --ak '$1'" >&2 ;;
            esac
            ;;
        --ak=reasoning_effort=*)
            REASONING_EFFORT="${1#--ak=reasoning_effort=}"
            ;;
        --job-name)
            shift
            [ "$#" -gt 0 ] || { echo "error: --job-name requires an argument" >&2; exit 2; }
            JOB_NAME="$1"
            ;;
        --job-name=*)
            JOB_NAME="${1#*=}"
            ;;
        --model)
            shift
            [ "$#" -gt 0 ] || { echo "error: --model requires an argument" >&2; exit 2; }
            MODEL="$1"
            ;;
        --model=*)
            MODEL="${1#*=}"
            ;;
        --codex-use-api)
            CODEX_USE_API=1
            ;;
        --sandbox)
            shift
            [ "$#" -gt 0 ] || { echo "error: --sandbox requires an argument" >&2; exit 2; }
            SANDBOX_MODE="$1"
            ;;
        --sandbox=*)
            SANDBOX_MODE="${1#*=}"
            ;;
        --delete)
            DELETE_GAME=1
            ;;
        --no-delete)
            DELETE_GAME=0
            ;;
        --plan-v2) PLAN_V2=1 ;;
        --skip-eval)
            SKIP_EVAL=1
            ;;
        --eval-only)
            EVAL_ONLY=1
            ;;
        --replay-reference)
            shift
            [ "$#" -gt 0 ] || { echo "error: --replay-reference requires a manifest path" >&2; exit 2; }
            REPLAY_REFERENCE_OVERRIDE="$1"
            ;;
        --replay-reference=*)
            REPLAY_REFERENCE_OVERRIDE="${1#*=}"
            ;;
        --capture-replay-reference)
            CAPTURE_REPLAY_REFERENCE=1
            ;;
        --stub-judge)
            USE_STUB_JUDGE=1
            if [ "${2:-}" != "" ] && [[ "${2:-}" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
                shift
                STUB_SCORE="$1"
            fi
            ;;
        --docker-context)
            shift
            [ "$#" -gt 0 ] || { echo "error: --docker-context requires an argument" >&2; exit 2; }
            DOCKER_CONTEXT="$1"
            ;;
        --docker-image)
            shift
            [ "$#" -gt 0 ] || { echo "error: --docker-image requires an argument" >&2; exit 2; }
            DOCKER_IMAGE="$1"
            ;;
        *)
            echo "error: unknown argument '$1' (run with --help)" >&2
            exit 2
            ;;
    esac
    shift
done

if [ -n "$REPLAY_REFERENCE_OVERRIDE" ] && [ "$EVAL_ONLY" -eq 0 ]; then
    echo "error: --replay-reference requires --eval-only" >&2
    exit 2
fi

# Validate task path
if [ -z "$TASK_PATH" ]; then
    echo "error: task path is required, e.g. -p tasks/strategy-skirmish" >&2
    exit 2
fi
if [ ! -d "$TASK_PATH" ] && [ -d "$REPO_ROOT/tasks/$TASK_PATH" ]; then
    TASK_PATH="tasks/$TASK_PATH"
fi
if [ ! -f "$TASK_PATH/instruction.md" ]; then
    echo "error: missing $TASK_PATH/instruction.md" >&2
    exit 1
fi
TASK_DIR="$(cd "$TASK_PATH" && pwd)"
TASK_NAME="$(basename "$TASK_DIR")"

if [ "$EVAL_ONLY" -eq 0 ]; then
    if [ -z "$REASONING_EFFORT" ]; then
        echo "error: reasoning_effort must be set via --ak reasoning_effort=high" >&2
        exit 1
    fi
    if ! command -v codex >/dev/null 2>&1; then
        echo "error: codex CLI not found on PATH" >&2
        exit 1
    fi
    if [ "$CODEX_USE_API" -eq 1 ]; then
        if [ -f ".env" ]; then
            set -a
            # shellcheck disable=SC1091
            source ".env"
            set +a
        fi
        if [ -z "${OPENAI_API_KEY:-}" ]; then
            echo "error: --codex-use-api requires OPENAI_API_KEY in environment or .env" >&2
            exit 1
        fi
    fi
fi

# Project name must match jobs/manual/game-dev regex: ^[A-Za-z0-9][A-Za-z0-9_-]*$
MANUAL_ROOT="$REPO_ROOT/jobs/manual"
if [ ! -x "$MANUAL_ROOT/game-dev" ]; then
    echo "error: missing executable $MANUAL_ROOT/game-dev" >&2
    exit 1
fi

if [ -z "$JOB_NAME" ]; then
    SAFE_TASK="$(printf '%s' "$TASK_NAME" | tr -c 'A-Za-z0-9_-' '_')"
    case "$MODEL" in
        gpt-6.1-terra) MODEL_SHORT="terra" ;;
        gpt-6.2-sol) MODEL_SHORT="sol" ;;
        *) MODEL_SHORT="$(printf '%s' "$MODEL" | tr -c 'A-Za-z0-9_-' '_')" ;;
    esac
    if [ "$PLAN_V2" -eq 1 ]; then
        JOB_NAME="plan_v2_${SAFE_TASK}_${MODEL_SHORT}"
    else
        JOB_NAME="ar_idea1_${SAFE_TASK}_${MODEL_SHORT}"
    fi
fi

if [[ ! "$JOB_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]]; then
    echo "error: --job-name '$JOB_NAME' must match ^[A-Za-z0-9][A-Za-z0-9_-]*$" >&2
    exit 2
fi

PROJECT_DIR="$MANUAL_ROOT/$JOB_NAME"
GAME_DIR="$PROJECT_DIR/game"
AGENT_DIR="$PROJECT_DIR/agent"
VERIFIER_DIR="$PROJECT_DIR/verifier"
REPLAY_REFERENCE_DIR="$PROJECT_DIR/replay_reference"
REPLAY_PREVIEW_MANIFEST="${REPLAY_REFERENCE_OVERRIDE:-$PROJECT_DIR/verify/replay-preview/replay_manifest.json}"
REPLAY_IMAGE_ID="$(docker --context "$DOCKER_CONTEXT" image inspect --format '{{.Id}}' "$DOCKER_IMAGE")"

# Use the same context and image for the preflight and commands inside Codex.
export GAMECRAFT_BENCH_DOCKER_CONTEXT="$DOCKER_CONTEXT"
export GAMECRAFT_BENCH_DOCKER_IMAGE="$REPLAY_IMAGE_ID"
if [ "$EVAL_ONLY" -eq 0 ]; then
    "$MANUAL_ROOT/game-dev" doctor
else
    docker --context "$DOCKER_CONTEXT" info >/dev/null
fi

EVAL_MODE_DESC="skip"
if [ "$CAPTURE_REPLAY_REFERENCE" -eq 1 ]; then
    EVAL_MODE_DESC="reference capture (offline)"
elif [ "$SKIP_EVAL" -eq 0 ]; then
    if [ "$USE_STUB_JUDGE" -eq 1 ]; then
        EVAL_MODE_DESC="stub ($STUB_SCORE, offline)"
    else
        EVAL_MODE_DESC="live API (openai/qwen4-max)"
    fi
fi

echo "================================================================"
echo "GameCraft-Bench AR-Exp1 Contract Planning"
echo "  task            : $TASK_NAME ($TASK_PATH)"
echo "  project         : jobs/manual/$JOB_NAME"
echo "  model           : $MODEL (reasoning_effort=${REASONING_EFFORT:-n/a})"
echo "  codex auth      : $([ "$EVAL_ONLY" -eq 1 ] && echo "skipped (--eval-only)" || ([ "$CODEX_USE_API" -eq 1 ] && echo "API key (.env)" || echo "local Codex account (API keys unset)"))"
echo "  docker context  : $DOCKER_CONTEXT ($DOCKER_IMAGE)"
echo "  eval mode       : $EVAL_MODE_DESC"
echo "================================================================"

GEN_WALL_SEC=0

# ----------------------------------------------------------------------------
# Stage 1: Codex generation (local mapping, planning protocol, and verbatim task)
# ----------------------------------------------------------------------------
if [ "$EVAL_ONLY" -eq 0 ]; then
    if [ -e "$GAME_DIR/project.godot" ]; then
        echo "error: $GAME_DIR/project.godot already exists; pick a fresh --job-name or pass --eval-only" >&2
        exit 1
    fi
    mkdir -p "$GAME_DIR" "$AGENT_DIR"

    PROMPT_FILE="$AGENT_DIR/prompt.md"
    EVENTS_FILE="$AGENT_DIR/codex_events.jsonl"
    STDERR_FILE="$AGENT_DIR/codex_stderr.log"
    LAST_MSG_FILE="$AGENT_DIR/final_message.md"

    {
        cat <<EOF
[Local Environment Mapping]
Use the following local paths and commands in place of the container paths in the task specification below:
- \`/workspace/game/\` -> \`./$JOB_NAME/game/\`
- \`/workspace/assets/library/\` -> \`../../assets/library/\` (read-only; copy needed files and licenses into \`./$JOB_NAME/game/assets/\`)
- \`/workspace/assets/library-oga/\` -> \`../../assets/library-oga/\` (read-only; copy needed files and licenses into \`./$JOB_NAME/game/assets/\`)
- \`/workspace/tools/godot_command_line.md\` -> \`../../tools/godot_command_line.md\`
- \`godot --headless --path /workspace/game --quit-after 5\` -> \`./game-dev check $JOB_NAME\` (append \`--scenario <id>\` if needed)
- \`/workspace/tools/screenshot.sh --path /workspace/game -- --out ... --frames N [--scenario <id>]\` -> \`./game-dev shot $JOB_NAME [--frames N] [--scenario <id>]\`
- For Pillow scripts, use \`./game-dev python -\` to read Python code from stdin or \`./game-dev python path/to/script.py\` to run a file. This uses Python 3.12 and a matching Pillow build.
- For custom Godot replay scripts, use \`./game-dev run $JOB_NAME godot --headless --path /work/project/game --script /work/project/verify/replay.gd -- <args>\` with the actual script path and arguments. This uses the prepared offline Colima container and project mount. Use \`grep\` for assertions in that container.
- The screenshot helper uses Xvfb and the Dummy audio driver. In games that create audio players, skip audio initialization when the display is headless or \`AudioServer.get_driver_name() == "Dummy"\`. This avoids teardown errors during automated checks.
- Scope restriction: only read/write inside \`./$JOB_NAME/\` and read shared assets/docs under \`../../assets/\` and \`../../tools/\`. Do not access \`../../tasks/\`.
- Before finishing, rerun the final game and all demo traces with the benchmark's engine replay. Run \`./game-dev run $JOB_NAME env GAMECRAFT_BENCH_REPLAY_IMAGE_ID=$REPLAY_IMAGE_ID python -m gamecraft_bench.verifier --project /work/project/game --output /work/project/verify/replay-preview --capture-reference\` and inspect the captured frames. If you edit the game or traces afterward, replace this preview with a fresh capture before finishing. The verifier scores only after reproducing the final preview. Keep replayed gameplay independent of wall-clock time and seed project-specific random generators deterministically.
EOF
        printf '\n---\n\n'
        sed "s/<JOB_NAME>/$JOB_NAME/g" <<'PLAN'
## Plan before building

Read the complete game brief below. Before creating or editing any game files,
save a short implementation plan in `./<JOB_NAME>/CONTRACT_PLAN.md`, outside
the game directory. Use concise bullets specific to this game.

- Describe the central player decision. Walk through one playable sequence:
  what the player sees, which input they use, how the game state changes,
  and what feedback tells them the action worked.
- Map the required mechanics to the scenes, scripts and state they share.
  Identify one interaction most likely to break and how to check it.
- Order the work. Start with the smallest playable loop, then list what
  remains to meet the brief. Include a concrete way to verify the requested
  progression or outcome using the game's actual controls.

Use the brief as the source of requirements. Keep the plan practical and
omit features the task does not call for. Once the plan is saved, immediately
build and validate the complete game in this same session.
PLAN
        printf '\n---\n\n'
        cat "$TASK_DIR/instruction.md"
    } > "$PROMPT_FILE"

    MODEL_ARGS=(-m "$MODEL" -c "model_reasoning_effort=\"$REASONING_EFFORT\"")
    # Explicit experiment settings take precedence over the local resume list.
    tier="${GAMECRAFT_CODEX_TIER:-}"
    if [[ -z "$tier" && "$MODEL" == gpt-6.1-terra && "$REASONING_EFFORT" == high ]] &&
        [[ -f "$REPO_ROOT/jobs/compare24/default-jobs.txt" ]] &&
        grep -Fxq -- "$JOB_NAME" "$REPO_ROOT/jobs/compare24/default-jobs.txt"; then
        tier=default
    fi
    if [[ -n "$tier" ]]; then
        case "$tier" in
            fast|default) ;;
            *) echo "Invalid GAMECRAFT_CODEX_TIER" >&2; exit 2 ;;
        esac
        MODEL_ARGS+=(-c "service_tier=\"$tier\"")
        echo "$tier" > "$AGENT_DIR/requested_service_tier"
        echo "[codex] requested service tier: $tier"
    fi

    GEN_START="$(date +%s)"
    ATTEMPT=1
    CODEX_OK=0
    while [ "$ATTEMPT" -le "$MAX_RETRIES" ]; do
        if [ "$ATTEMPT" -gt 1 ]; then
            echo "[codex] retrying attempt $ATTEMPT/$MAX_RETRIES after ${RETRY_BACKOFF_SEC}s backoff..." >&2
            sleep "$RETRY_BACKOFF_SEC"
        fi
        echo "[codex] running attempt $ATTEMPT/$MAX_RETRIES (cwd=jobs/manual, sandbox=$SANDBOX_MODE)..."

        CODEX_RC=0
        if [ "$CODEX_USE_API" -eq 1 ]; then
            codex exec \
                -C "$MANUAL_ROOT" \
                "${MODEL_ARGS[@]}" \
                -s "$SANDBOX_MODE" \
                --ephemeral \
                --json \
                -o "$LAST_MSG_FILE" \
                - < "$PROMPT_FILE" \
                > "$EVENTS_FILE" 2> "$STDERR_FILE" || CODEX_RC=$?
        else
            # Explicitly unset API-key env vars so Codex uses the logged-in local account.
            env -u OPENAI_API_KEY -u CODEX_API_KEY -u OPENAI_BASE_URL \
                codex exec \
                -C "$MANUAL_ROOT" \
                "${MODEL_ARGS[@]}" \
                -s "$SANDBOX_MODE" \
                --ephemeral \
                --json \
                -o "$LAST_MSG_FILE" \
                - < "$PROMPT_FILE" \
                > "$EVENTS_FILE" 2> "$STDERR_FILE" || CODEX_RC=$?
        fi

        if [ "$CODEX_RC" -eq 0 ]; then
            CODEX_OK=1
            break
        fi

        RETRY_MATCH=0
        if grep -qiE 'HTTP[[:space:]]+5[0-9]{2}|status[^0-9]*5[0-9]{2}|server[_ .]error|internal[_ .]error|rate[_ ]limit|too many requests|429|overloaded' "$STDERR_FILE" 2>/dev/null; then
            RETRY_MATCH=1
        elif grep -iE '"type"[[:space:]]*:[[:space:]]*"(error|turn\.failed)"' "$EVENTS_FILE" 2>/dev/null \
            | grep -qiE '5[0-9]{2}|server[_ .]error|internal[_ .]error|rate[_ ]limit|too many requests|429|overloaded'; then
            RETRY_MATCH=1
        fi
        if [ "$RETRY_MATCH" -eq 1 ]; then
            echo "[codex] attempt $ATTEMPT failed (rc=$CODEX_RC) with retryable upstream error." >&2
            ATTEMPT=$((ATTEMPT + 1))
            continue
        fi

        echo "error: codex exec failed with rc=$CODEX_RC (see $STDERR_FILE and $EVENTS_FILE)" >&2
        tail -n 20 "$STDERR_FILE" >&2 || true
        exit "$CODEX_RC"
    done

    if [ "$CODEX_OK" -ne 1 ]; then
        echo "error: codex exec failed after $MAX_RETRIES attempts" >&2
        exit 1
    fi
    GEN_END="$(date +%s)"
    GEN_WALL_SEC=$((GEN_END - GEN_START))
    echo "[codex] finished in ${GEN_WALL_SEC}s."
else
    if [ ! -d "$GAME_DIR" ]; then
        echo "error: --eval-only target missing: $GAME_DIR" >&2
        exit 1
    fi
    mkdir -p "$AGENT_DIR"
fi

capture_replay_reference() (
    if [ -e "$REPLAY_REFERENCE_DIR" ] || [ -L "$REPLAY_REFERENCE_DIR" ]; then
        echo "error: reference already exists at $REPLAY_REFERENCE_DIR" >&2
        exit 1
    fi
    local stage container_id=""
    stage="$(mktemp -d /tmp/gamecraft-replay-reference.XXXXXX)"
    cleanup_reference() {
        if [ -n "$container_id" ]; then
            docker --context "$DOCKER_CONTEXT" rm -f "$container_id" >/dev/null 2>&1 || true
        fi
        rm -rf "$stage"
    }
    trap cleanup_reference EXIT
    mkdir -p "$stage/input/workspace/game" "$stage/input/tests" "$stage/reference"
    cp -R "$GAME_DIR/." "$stage/input/workspace/game/"
    cp "$TASK_DIR/tests/rubric.json" "$stage/input/tests/rubric.json"
    cp "$REPLAY_PREVIEW_MANIFEST" "$stage/input/tests/preview.json"
    container_id="$(docker --context "$DOCKER_CONTEXT" create --pull never --init --network none \
        --env "GAMECRAFT_BENCH_REPLAY_IMAGE_ID=$REPLAY_IMAGE_ID" "$REPLAY_IMAGE_ID" \
        python -m gamecraft_bench.verifier --project /workspace/game --rubric /tests/rubric.json \
        --output /logs/replay_reference --capture-reference --replay-reference /tests/preview.json)"
    docker --context "$DOCKER_CONTEXT" cp "$stage/input/." "$container_id:/"
    docker --context "$DOCKER_CONTEXT" start -a "$container_id"
    docker --context "$DOCKER_CONTEXT" cp "$container_id:/logs/replay_reference/." "$stage/reference/"
    test -f "$stage/reference/replay_manifest.json"
    mv "$stage/reference" "$REPLAY_REFERENCE_DIR"
    echo "[replay] Saved reference at $REPLAY_REFERENCE_DIR"
)

# The final generator preview is mandatory, including when revalidating an old job.
if [ ! -f "$REPLAY_PREVIEW_MANIFEST" ]; then
    echo "error: missing generation preview manifest: $REPLAY_PREVIEW_MANIFEST" >&2
    echo "[replay] Capture the final game from the generator's environment with image $REPLAY_IMAGE_ID." >&2
    exit 1
fi
if [ "$CAPTURE_REPLAY_REFERENCE" -eq 1 ]; then
    capture_replay_reference
    exit 0
fi

# ----------------------------------------------------------------------------
# Stage 2: Official Verifier inside Linux container (/workspace/game contract)
# ----------------------------------------------------------------------------
EVAL_WALL_SEC=0
VERIFIER_EXIT=0

if [ "$SKIP_EVAL" -eq 0 ]; then
    RUBRIC_FILE="$TASK_DIR/tests/rubric.json"
    if [ ! -f "$RUBRIC_FILE" ]; then
        echo "error: missing rubric file $RUBRIC_FILE" >&2
        exit 1
    fi

    rm -rf "$VERIFIER_DIR"
    mkdir -p "$VERIFIER_DIR"

    STAGE_DIR="$(mktemp -d /tmp/gamecraft-eval-stage.XXXXXX)"
    CONTAINER_ID=""
    cleanup() {
        if [ -n "${CONTAINER_ID:-}" ]; then
            docker --context "$DOCKER_CONTEXT" rm -f "$CONTAINER_ID" >/dev/null 2>&1 || true
        fi
        rm -rf "$STAGE_DIR"
    }
    trap cleanup EXIT

    mkdir -p "$STAGE_DIR/workspace/game" "$STAGE_DIR/tests" "$STAGE_DIR/logs/verifier"
    cp -R "$GAME_DIR/." "$STAGE_DIR/workspace/game/"
    cp "$RUBRIC_FILE" "$STAGE_DIR/tests/rubric.json"
    cp "$REPLAY_PREVIEW_MANIFEST" "$STAGE_DIR/tests/replay_reference.json"

    DOCKER_CREATE_ARGS=(
        --context "$DOCKER_CONTEXT"
        create
        --pull never
        --init
        --env "GAMECRAFT_BENCH_REPLAY_IMAGE_ID=$REPLAY_IMAGE_ID"
    )
    VERIFIER_CMD=(
        python -m gamecraft_bench.verifier
        --project /workspace/game
        --rubric /tests/rubric.json
        --output /logs/verifier
        --replay-reference /tests/replay_reference.json
    )

    if [ "$USE_STUB_JUDGE" -eq 1 ]; then
        DOCKER_CREATE_ARGS+=(--network none)
        VERIFIER_CMD+=(--judge stub --judge-model "$STUB_SCORE")
    else
        # Source .env ONLY here for the Verifier API judge
        if [ -f ".env" ]; then
            set -a
            # shellcheck disable=SC1091
            source ".env"
            set +a
        fi

        # Resolve judge API key safely without exposing secrets in CLI argv
        JUDGE_BACKEND="openai"
        JUDGE_MODEL="qwen4-max"
        JUDGE_BASE_URL="${GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL:-${OPENAI_BASE_URL:-https://api.openai.com/v1}}"
        JUDGE_API_KEY="${GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY:-}"
        if [ -z "$JUDGE_API_KEY" ]; then
            if [ "$JUDGE_BASE_URL" = "https://api.openai.com/v1" ] || [ "$JUDGE_BASE_URL" = "${OPENAI_BASE_URL:-}" ]; then
                JUDGE_API_KEY="${OPENAI_API_KEY:-}"
            fi
        fi
        if [ -z "$JUDGE_API_KEY" ]; then
            echo "error: no judge API key found (set GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY or OPENAI_API_KEY in .env)" >&2
            exit 1
        fi

        export GAMECRAFT_BENCH_JUDGE="$JUDGE_BACKEND"
        export GAMECRAFT_BENCH_JUDGE_MODEL="$JUDGE_MODEL"
        export GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL="$JUDGE_BASE_URL"
        export GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY="$JUDGE_API_KEY"

        DOCKER_CREATE_ARGS+=(
            --env GAMECRAFT_BENCH_JUDGE
            --env GAMECRAFT_BENCH_JUDGE_MODEL
            --env GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL
            --env GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY
        )
        if [ -n "${OPENAI_EXTRA_HEADERS_JSON:-}" ]; then
            export OPENAI_EXTRA_HEADERS_JSON
            DOCKER_CREATE_ARGS+=(--env OPENAI_EXTRA_HEADERS_JSON)
        fi
    fi

    echo "[verifier] staging project at /workspace/game and launching container..."
    EVAL_START="$(date +%s)"
    CONTAINER_ID="$(docker "${DOCKER_CREATE_ARGS[@]}" "$REPLAY_IMAGE_ID" "${VERIFIER_CMD[@]}")"
    docker --context "$DOCKER_CONTEXT" cp "$STAGE_DIR/." "$CONTAINER_ID:/"

    docker --context "$DOCKER_CONTEXT" start -a "$CONTAINER_ID" 2>&1 | tee "$VERIFIER_DIR/verifier_stdout.log" || VERIFIER_EXIT=${PIPESTATUS[0]}
    docker --context "$DOCKER_CONTEXT" cp "$CONTAINER_ID:/logs/verifier/." "$VERIFIER_DIR/" || true
    EVAL_END="$(date +%s)"
    EVAL_WALL_SEC=$((EVAL_END - EVAL_START))

    if [ ! -f "$VERIFIER_DIR/breakdown.json" ]; then
        echo "error: verifier exited ($VERIFIER_EXIT) without producing breakdown.json" >&2
        exit 1
    fi
    echo "[verifier] completed in ${EVAL_WALL_SEC}s (exit=$VERIFIER_EXIT; note verifier exits 1 when reward < 0.5)."
fi

# ----------------------------------------------------------------------------
# Stage 3: Summary & metrics logging (Python 3.9 compatible)
# ----------------------------------------------------------------------------
python3 - "$PROJECT_DIR" "$TASK_NAME" "$MODEL" "$REASONING_EFFORT" "$GEN_WALL_SEC" "$EVAL_WALL_SEC" "$EVAL_ONLY" "$SKIP_EVAL" <<'PY'
import json
import sys
from pathlib import Path

project_dir = Path(sys.argv[1])
task_name = sys.argv[2]
model = sys.argv[3]
effort = sys.argv[4]
gen_sec = int(sys.argv[5])
eval_sec = int(sys.argv[6])
eval_only = sys.argv[7] == "1"
skip_eval = sys.argv[8] == "1"

events_path = project_dir / "agent" / "codex_events.jsonl"
breakdown_path = project_dir / "verifier" / "breakdown.json"
summary_path = project_dir / "run_summary.json"
judge_usage_path = project_dir / "verifier" / "judge_usage.json"

if eval_only and summary_path.is_file():
    try:
        previous_gen_sec = json.loads(summary_path.read_text()).get("gen_wall_sec")
    except (json.JSONDecodeError, AttributeError):
        previous_gen_sec = None
    if previous_gen_sec:
        gen_sec = previous_gen_sec

usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "turns": 0, "tool_calls": 0}
if events_path.is_file():
    for line in events_path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        ev_type = ev.get("type", "")
        if ev_type == "turn.completed":
            usage["turns"] += 1
            u = ev.get("usage") or {}
            usage["input_tokens"] += int(u.get("input_tokens") or 0)
            usage["cached_input_tokens"] += int(u.get("cached_input_tokens") or 0)
            usage["output_tokens"] += int(u.get("output_tokens") or 0)
        elif ev_type == "item.completed":
            item = ev.get("item") or {}
            if item.get("type") in ("command_execution", "mcp_tool_call", "file_change"):
                usage["tool_calls"] += 1

eval_summary = None
if not skip_eval and breakdown_path.is_file():
    bd = json.loads(breakdown_path.read_text())
    cats = {"M": [], "D": [], "V": [], "A": []}
    for r in bd.get("requirements", []):
        rid = str(r.get("id", ""))
        if rid and rid[0] in cats:
            cats[rid[0]].append(float(r.get("aggregated", 0.0)))
    cat_means = {
        k: (round(sum(v) / len(v), 4) if v else None)
        for k, v in cats.items()
    }
    eval_summary = {
        "reward": bd.get("reward"),
        "build_ok": bd.get("build_ok"),
        "num_demos": len(bd.get("demos", [])),
        "judge": bd.get("judge"),
        "categories": cat_means,
        "num_errors": len(bd.get("errors", [])),
    }

prompt = project_dir / "agent" / "prompt.md"
plan_v2 = prompt.exists() and "\n## Plan before building\n" in prompt.read_text()
record = {
    "experiment": "plan_then_build_v2" if plan_v2 else "ar_idea1_contract_plan",
    "contract_plan_exists": (project_dir / "CONTRACT_PLAN.md").is_file(),
    "task": task_name,
    "project": project_dir.name,
    "model": model,
    "reasoning_effort": effort,
    "gen_wall_sec": gen_sec,
    "eval_wall_sec": eval_sec,
    "codex_usage": usage,
    "eval": eval_summary,
}
if not skip_eval and judge_usage_path.is_file():
    judge_usage = json.loads(judge_usage_path.read_text())
    cost = judge_usage.get("recorded_totals", {}).get("estimated_cost_cny")
    if cost is not None:
        record["estimated_cost_cny"] = cost

tier_file = project_dir / "agent" / "requested_service_tier"
if tier_file.is_file():
    record["requested_service_tier"] = tier_file.read_text().strip()

summary_path.write_text(json.dumps(record, indent=2) + "\n")

print("")
print("==================== RUN SUMMARY ====================")
print("Project       :", project_dir)
print("Task / Model  :", task_name, "/", model, f"(effort={effort or 'n/a'})")
print("Wall-clock    :", f"gen={gen_sec}s, eval={eval_sec}s")
print(
    "Codex tokens  :",
    f"in={usage['input_tokens']:,}, cached={usage['cached_input_tokens']:,}, "
    f"out={usage['output_tokens']:,}, turns={usage['turns']}, tools={usage['tool_calls']}",
)
if eval_summary:
    c = eval_summary["categories"]
    print(
        "Verifier      :",
        f"BUILD={eval_summary['build_ok']}, demos={eval_summary['num_demos']}, "
        f"Overall={eval_summary['reward']:.4f} "
        f"(M={c['M']}, D={c['D']}, V={c['V']}, A={c['A']})",
    )
print("Summary JSON  :", summary_path)
print("=====================================================")
PY

if [ "$DELETE_GAME" -eq 1 ] && [ -d "$GAME_DIR" ]; then
    rm -rf "$GAME_DIR"
    echo "[cleanup] removed $GAME_DIR (--delete)"
fi
