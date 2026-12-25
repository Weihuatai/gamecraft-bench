#!/usr/bin/env bash
# Group D specialist editing, structured synthesis and blind knockout.
set -euo pipefail

usage() {
    cat <<'HELP'
Usage:
  ./scripts/auto_research/run_idea8_pareto_pdr.sh -p tasks/<task> --source-job <name> [options]

  -p, --path <dir>             Task directory containing instruction.md
  --source-job <name>          Frozen baseline under jobs/manual/
  --model <model>              Codex generation model (default: gpt-6.1-terra)
  --ak reasoning_effort=<v>    Codex reasoning effort (default: high)
  --job-name <name>            Destination (default: ar_idea8_<source_job>_<model_short>)
  --skip-synthesis             Compare the baseline and valid axis branches directly
  --flash-model <model>        Distillation and blind judge model (default: qwen3.8-flash)
  --skip-eval                  Build, select and capture the final preview without scoring
  --resume-flash               Reuse validated branches after a Flash 403 before selection
  --eval-only                  Score an existing destination and its final preview
  --stub-judge [score]         Use the offline official verifier with StubJudge (default: 0.75)
  --codex-use-api              Use OPENAI_API_KEY from the environment or .env for Codex
  --sandbox <mode>             Codex sandbox (default: danger-full-access for Docker)
  --docker-context <ctx>       Docker context (default: colima-gamecraft-bench)
  --docker-image <img:tag>     Verifier image (default: gamecraft-verifier-smoke:d64cc5d-judge-usage)
  -h, --help                   Show this help message
HELP
}

fail() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd -P)"
cd "$REPO_ROOT"

TASK_PATH=""
SOURCE_JOB=""
JOB_NAME=""
MODEL="gpt-6.1-terra"
REASONING_EFFORT="high"
SKIP_SYNTHESIS=0
FLASH_MODEL="qwen3.8-flash"
SKIP_EVAL=0
EVAL_ONLY=0
RESUME_FLASH=0
USE_STUB=0
STUB_SCORE=0.75
CODEX_USE_API=0
SANDBOX_MODE="danger-full-access"
DOCKER_CONTEXT="${GAMECRAFT_BENCH_DOCKER_CONTEXT:-colima-gamecraft-bench}"
DOCKER_IMAGE="${GAMECRAFT_BENCH_DOCKER_IMAGE:-gamecraft-verifier-smoke:d64cc5d-judge-usage}"

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --skip-synthesis) SKIP_SYNTHESIS=1 ;;
        --skip-eval) SKIP_EVAL=1 ;;
        --eval-only) EVAL_ONLY=1 ;;
        --resume-flash) RESUME_FLASH=1 ;;
        --codex-use-api) CODEX_USE_API=1 ;;
        --stub-judge)
            USE_STUB=1
            if [[ "${2:-}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
                STUB_SCORE="$2"
                shift
            fi
            ;;
        -p|--path|--source-job|--model|--ak|--job-name|--sandbox|--docker-context|--docker-image|--flash-model|\
        --path=*|--source-job=*|--model=*|--ak=*|--job-name=*|--sandbox=*|--docker-context=*|--docker-image=*|--flash-model=*)
            option="${1%%=*}"
            if [[ "$1" == *=* ]]; then
                value="${1#*=}"
            else
                [ "$#" -ge 2 ] && [[ "$2" != -* ]] || fail "$option requires a value"
                value="$2"
                shift
            fi
            [ -n "$value" ] || fail "$option requires a value"
            case "$option" in
                -p|--path) TASK_PATH="$value" ;;
                --source-job) SOURCE_JOB="$value" ;;
                --model) MODEL="$value" ;;
                --ak)
                    [[ "$value" =~ ^reasoning_effort=([A-Za-z0-9_-]+)$ ]] ||
                        fail "--ak expects reasoning_effort=<value>"
                    REASONING_EFFORT="${BASH_REMATCH[1]}"
                    ;;
                --flash-model) FLASH_MODEL="$value" ;;
                --job-name) JOB_NAME="$value" ;;
                --sandbox) SANDBOX_MODE="$value" ;;
                --docker-context) DOCKER_CONTEXT="$value" ;;
                --docker-image) DOCKER_IMAGE="$value" ;;
            esac
            ;;
        *) fail "unknown argument '$1' (see --help)" ;;
    esac
    shift
done

if [[ "$(printf '%s' "$FLASH_MODEL" | tr '[:upper:]' '[:lower:]')" == *qwen4-max* ]]; then
    fail "qwen4-max is reserved for the final benchmark Verifier"
fi
[ -n "$TASK_PATH" ] || fail "-p/--path is required"
[[ "$SOURCE_JOB" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || fail "--source-job requires a valid job name"
if [[ "$(printf '%s' "$MODEL" | tr '[:upper:]' '[:lower:]')" == *qwen4-max* ]]; then
    fail "qwen4-max is reserved for the final benchmark Verifier"
fi
if [ "$RESUME_FLASH" -eq 1 ] && [ "$EVAL_ONLY" -eq 1 ]; then
    fail "--resume-flash and --eval-only are mutually exclusive"
fi
if [ "$EVAL_ONLY" -eq 1 ] && [ "$SKIP_EVAL" -eq 1 ]; then
    fail "--eval-only and --skip-eval are mutually exclusive"
fi
if [ ! -d "$TASK_PATH" ] && [ -d "$REPO_ROOT/tasks/$TASK_PATH" ]; then
    TASK_PATH="tasks/$TASK_PATH"
fi
[ -f "$TASK_PATH/instruction.md" ] || fail "missing $TASK_PATH/instruction.md"
TASK_DIR="$(cd "$TASK_PATH" && pwd -P)"
TASK_NAME="$(basename "$TASK_DIR")"
MANUAL_ROOT="$REPO_ROOT/jobs/manual"
SOURCE_DIR="$MANUAL_ROOT/$SOURCE_JOB"
[ ! -L "$SOURCE_DIR" ] && [ ! -L "$SOURCE_DIR/game" ] || fail "source job and game must be local directories"
[ -f "$SOURCE_DIR/game/project.godot" ] || [ "$EVAL_ONLY" -eq 1 ] || fail "missing frozen project: $SOURCE_DIR/game/project.godot"

if [ -z "$JOB_NAME" ]; then
    case "$MODEL" in
        gpt-6.1-terra) MODEL_SHORT="terra" ;;
        gpt-6.2-sol) MODEL_SHORT="sol" ;;
        *) MODEL_SHORT="$(printf '%s' "$MODEL" | tr -c 'A-Za-z0-9_-' '_')" ;;
    esac
    JOB_NAME="ar_idea8_${SOURCE_JOB}_${MODEL_SHORT}"
fi
[[ "$JOB_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || fail "invalid --job-name '$JOB_NAME'"
[ "$JOB_NAME" != "$SOURCE_JOB" ] || fail "the destination must differ from the frozen source job"

SERVICE_TIER="${GAMECRAFT_CODEX_TIER:-default}"
case "$SERVICE_TIER" in default|fast) ;; *) fail "Invalid GAMECRAFT_CODEX_TIER" ;; esac
PROJECT_DIR="$MANUAL_ROOT/$JOB_NAME"
GAME_DIR="$PROJECT_DIR/game"
WORK_DIR="$PROJECT_DIR/work"
AGENT_DIR="$PROJECT_DIR/agent"
BASE="$WORK_DIR/p0"
PREVIEW="$PROJECT_DIR/verify/replay-preview"
REPLAY_PREVIEW_MANIFEST="$PREVIEW/replay_manifest.json"
BASE_MANIFEST="$BASE/verify/replay-preview/replay_manifest.json"
DISTILL="$WORK_DIR/pdr"
TOURNAMENT="$WORK_DIR/rtv"
VERIFIER_DIR="$PROJECT_DIR/verifier"

if [ "$EVAL_ONLY" -eq 1 ]; then
    [ ! -L "$PROJECT_DIR" ] && [ ! -L "$GAME_DIR" ] || fail "destination game must be a local directory"
    [ -f "$GAME_DIR/project.godot" ] || fail "missing destination game for --eval-only"
    [ -f "$REPLAY_PREVIEW_MANIFEST" ] || fail "missing final replay preview"
    [ -f "$PROJECT_DIR/run_summary.json" ] || fail "missing Idea 8 run summary"
    python3 -B - "$PROJECT_DIR/run_summary.json" "$SOURCE_JOB" "$TASK_NAME" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    summary = json.load(stream)
if (summary["experiment"], summary["source_job"], summary["task"]) != (
    "ar_idea8_pareto_pdr", *sys.argv[2:],
):
    sys.exit("--eval-only requires the original Idea 8 source job and task")
PY
else
    if [ "$RESUME_FLASH" -eq 1 ]; then
        [ "$JOB_NAME" = "ar_idea8_${SOURCE_JOB}_terra" ] && [ "$SOURCE_JOB" = "${TASK_NAME}_terra_s2" ] &&
            [ "$MODEL" = gpt-6.1-terra ] && [ "$REASONING_EFFORT" = high ] &&
            [ ! -L "$PROJECT_DIR" ] && [ ! -L "$WORK_DIR" ] && [ ! -L "$AGENT_DIR" ] &&
            [ ! -e "$PROJECT_DIR/run_summary.json" ] && [ ! -e "$VERIFIER_DIR" ] &&
            [ ! -e "$WORK_DIR/branch_fused" ] && [ ! -e "$TOURNAMENT/tournament_bracket.json" ] &&
            grep -q 'PermissionDeniedError: Error code: 403' "$TOURNAMENT/flash.log" ||
            fail "not an interrupted second-repeat Flash run"
    else
        [ ! -e "$PROJECT_DIR" ] && [ ! -L "$PROJECT_DIR" ] ||
            fail "destination already exists, choose a fresh --job-name or use --eval-only"
    fi
    command -v codex >/dev/null || fail "codex CLI is required for generation"
    python3 -c 'import openai' || fail "Install the openai package in the active Python environment"
fi
command -v rsync >/dev/null || fail "rsync is required to copy the game"
REPLAY_IMAGE_ID="$(docker --context "$DOCKER_CONTEXT" image inspect --format '{{.Id}}' "$DOCKER_IMAGE")"
export GAMECRAFT_BENCH_DOCKER_CONTEXT="$DOCKER_CONTEXT"
export GAMECRAFT_BENCH_DOCKER_IMAGE="$REPLAY_IMAGE_ID"

run_codex() (
    local branch_dir="$1" PROMPT_FILE="$1/prompt.md"
    local codex_env=(env -u GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY -u GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL
        -u GAMECRAFT_BENCH_JUDGE_MODEL -u GAMECRAFT_BENCH_JUDGE -u DASHSCOPE_API_KEY -u DASHSCOPE_BASE_URL)
    if [ "$CODEX_USE_API" -eq 1 ]; then
        if [ -f .env ]; then
            set -a
            source .env
            set +a
        fi
        [ -n "${OPENAI_API_KEY:-}" ] || fail "--codex-use-api requires OPENAI_API_KEY"
    else
        codex_env+=(-u OPENAI_API_KEY -u CODEX_API_KEY -u OPENAI_BASE_URL)
    fi
    export GAMECRAFT_BENCH_DOCKER_CONTEXT="$DOCKER_CONTEXT"
    export GAMECRAFT_BENCH_DOCKER_IMAGE="$REPLAY_IMAGE_ID"
    "${codex_env[@]}" codex exec -C "$MANUAL_ROOT" -m "$MODEL" \
        -c "model_reasoning_effort=\"$REASONING_EFFORT\"" -c "service_tier=\"$SERVICE_TIER\"" -s "$SANDBOX_MODE" \
        --ephemeral --json -o "$branch_dir/final_message.md" - < "$PROMPT_FILE"
)

flash() (
    if [ -f .env ]; then
        set -a
        source .env
        set +a
    fi
    python3 -B -m gamecraft_bench.auto_research.idea8_pareto_pdr "$@" --flash-model "$FLASH_MODEL"
)

clone_game() {
    [ -z "$(find "$1" -path "$1/.godot" -prune -o -type l -print -quit)" ] ||
        fail "game must be self-contained: $1"
    mkdir -p "$2" || return 1
    rsync -a --exclude='/.godot/' "$1/" "$2/"
}

validate_preview() {
    python3 -B - "$1" "$2" "$REPLAY_IMAGE_ID" "${3:-}" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

game, preview = map(Path, sys.argv[1:3])
image, reference = sys.argv[3:5]

def require(test, message):
    if not test:
        raise ValueError(message)

def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()

try:
    require(game.is_dir() and not game.is_symlink() and (game / "project.godot").is_file(),
            "missing local project.godot")
    require(not preview.parent.is_symlink() and preview.is_dir() and not preview.is_symlink(),
            "missing local replay preview")
    require(not any(path.is_symlink() for path in preview.rglob("*")), "symlink in preview")
    manifest = json.loads((preview / "replay_manifest.json").read_text())
    require(manifest["protocol"] == "godot-process-frame-v2", "invalid protocol")
    runtime = manifest["runtime"]
    require(runtime["image"] == image and all(runtime[key] for key in ("godot", "ffmpeg", "runner", "capture")),
            "invalid replay runtime")
    settings = manifest["settings"]
    require(all(key in settings for key in ("fps", "viewport", "record_size", "frame_interval_seconds",
                                            "max_demo_seconds", "max_demos")), "missing replay settings")
    entries = {}
    for path in sorted(game.rglob("*")):
        rel = path.relative_to(game)
        if rel.parts[0] == ".godot":
            continue
        require(not path.is_symlink(), "symlink in game")
        if path.is_file():
            entries[rel.as_posix()] = digest(path)
    project_hash = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
    require(manifest["project_sha256"] == project_hash, "preview does not match the current game")
    traces = {path.stem: entries[path.relative_to(game).as_posix()]
              for path in (game / "demo_outputs").glob("*.json")}
    require(traces and manifest["traces"] == traces, "trace set does not match the preview")
    if reference:
        baseline = json.loads(Path(reference).read_text())
        for key in ("protocol", "runtime", "settings", "traces"):
            require(baseline[key] == manifest[key], f"preview differs from p0 in {key}")
    require(set(traces) == set(manifest["demos"]), "preview is missing demos")
    for name, demo in manifest["demos"].items():
        folder = preview / "demos" / name
        hashes = demo["frames_sha256"]
        samples = demo["sample_frames"]
        require(isinstance(hashes, list) and isinstance(samples, list) and samples, "missing frame records")
        for frame in samples:
            require(type(frame) is int and 0 <= frame < len(hashes), "invalid sample index")
            sample = folder / "frames" / f"frame_{frame:05d}.png"
            with sample.open("rb") as stream:
                require(stream.read(8) == b"\x89PNG\r\n\x1a\n", f"invalid PNG in {name}")
            require(digest(sample) == hashes[frame],
                    f"invalid sampled frame in {name}")
        require(digest(folder / f"{name}.mp4") == demo["video_sha256"], f"invalid video in {name}")
except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
    sys.exit(f"Invalid replay preview: {exc}")
PY
}

write_prompt() {
    local scope="$1" branch_dir="$2" sibling="${3:-}"
    {
        cat <<MAPPING
Implement one scoped pass on ./$JOB_NAME/game/ from the working copy already provided.
Map /workspace/game/ to ./$JOB_NAME/game/ and /workspace/assets/library/ and
/workspace/assets/library-oga/ to ../../assets/library/ and ../../assets/library-oga/.
Read asset files and licenses there, then copy used files and licenses into the game.
Use ./game-dev check $JOB_NAME for headless launch and ./game-dev shot $JOB_NAME for
visual checks. See ../../tools/godot_command_line.md for Godot CLI guidance.
Edit only ./$JOB_NAME/game/. Keep demo_outputs/*.json byte-for-byte unchanged and
keep replayed gameplay deterministic. Keep the existing control bindings and scenario IDs.
Do not access ../../tasks/, other jobs, hidden tests, or external judges.
The runner will capture a fresh engine replay after this pass.
MAPPING
        case "$scope" in
            branch_da)
                cat <<'DA'
Focus this pass strictly on Content Depth and Art (D+A carry 70% weight).
Replace geometric placeholders with appropriate CC0 sprites from the local libraries
and wire suitable unused assets. Style the UI consistently. Enrich the existing four-stage
arc with meaningful progression, enemy variety and upgrades as appropriate to the task.
Keep working controls, input handling and core mechanics intact.
DA
                ;;
            branch_mv)
                cat <<'MV'
Focus this pass strictly on Mechanics and Functional Visuals. Improve input
responsiveness, collision and combat clarity, HUD legibility, hit and state feedback,
and complete state reset on retry. Preserve the existing art and content progression.
MV
                ;;
            branch_fused)
                cat <<'FUSED'
Make a compact synthesis pass from the preferred base already copied into the game.
Use the brief and sibling patch below to port only compatible wins. Preserve the working
strengths of both axes and leave unrelated code alone. Treat the patch as reference
evidence and adapt only the necessary hunks to this base.
FUSED
                cat "$DISTILL/synthesis_brief.md"
                printf '\n## Sibling patch from p0\n\n'
                cat "$DISTILL/$sibling.patch"
                ;;
        esac
        printf '\n## Task instruction\n\n'
        cat "$TASK_DIR/instruction.md"
    } > "$branch_dir/prompt.md"
}

capture() {
    "$MANUAL_ROOT/game-dev" run "$JOB_NAME" env "GAMECRAFT_BENCH_REPLAY_IMAGE_ID=$REPLAY_IMAGE_ID" \
        python -m gamecraft_bench.verifier --project "/work/project/$1" \
        --output "/work/project/$2" --capture-reference
}

reset_game() {
    rm -rf -- "$GAME_DIR" "$PROJECT_DIR/verify" || return 1
    clone_game "$1/game" "$GAME_DIR"
}

build_branch() {
    local name="$1" base="$2" sibling="${3:-}" branch_dir="$WORK_DIR/$1"
    mkdir -p "$branch_dir" || fail "could not create $branch_dir"
    reset_game "$base" || fail "could not stage $name from $base"
    write_prompt "$name" "$branch_dir" "$sibling" || fail "could not write the $name prompt"
    printf '[%s] Running Codex and capturing replay.\n' "$name"
    if ! run_codex "$branch_dir" > "$branch_dir/codex_events.jsonl" 2> "$branch_dir/codex_stderr.log" ||
        [ ! -f "$GAME_DIR/project.godot" ] || [ -L "$GAME_DIR" ] ||
        [ -e "$PROJECT_DIR/verify" ] || [ -L "$PROJECT_DIR/verify" ] ||
        ! capture game verify/replay-preview > "$branch_dir/capture.log" 2>&1 ||
        ! validate_preview "$GAME_DIR" "$PREVIEW" "$BASE_MANIFEST" > "$branch_dir/preview_validation.log" 2>&1; then
        printf '[%s] Excluded after generation or replay validation failed. See %s\n' "$name" "$branch_dir" >&2
        return 1
    fi
    clone_game "$GAME_DIR" "$branch_dir/game" || fail "could not save the $name game"
    mv "$PROJECT_DIR/verify" "$branch_dir/verify" || fail "could not save the $name preview"
    valid+=("$name")
}

write_generation_summary() {
    python3 -B - "$PROJECT_DIR" "$TASK_NAME" "$SOURCE_JOB" "$MODEL" "$REASONING_EFFORT" <<'PY'
from decimal import Decimal
import json
from pathlib import Path
import sys

project = Path(sys.argv[1])
task, source, model, effort = sys.argv[2:]
work = project / "work"
bracket = json.loads((work / "rtv" / "tournament_bracket.json").read_text())
paths = [work / "pdr" / "flash_distill_usage.json", work / "rtv" / "flash_tournament_usage.json"]
ledgers = [json.loads(path.read_text(), parse_float=Decimal) for path in paths if path.is_file()]
costs = [ledger["estimated_cost_cny"] for ledger in ledgers if ledger["estimated_cost_cny"] is not None]
record = {
    "experiment": "ar_idea8_pareto_pdr",
    "source_job": source,
    "task": task,
    "project": project.name,
    "model": model,
    "reasoning_effort": effort,
    "valid_candidates": bracket["candidates"],
    "tournament_winner": bracket["winner_name"],
    "tournament_bracket": bracket,
    "flash_total_cost_cny": float(sum(costs)) if costs else None,
    "flash_calls_without_cost": sum(ledger["calls_without_cost"] for ledger in ledgers),
    "estimated_cost_cny": None,
    "gen_wall_sec": int((project / "agent" / "gen_wall_sec").read_text()),
    "eval_wall_sec": 0,
    "eval": None,
}
staged = project / "run_summary.tmp"
staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
staged.replace(project / "run_summary.json")
PY
}

if [ "$EVAL_ONLY" -eq 0 ]; then
    "$MANUAL_ROOT/game-dev" doctor
    if [ "$RESUME_FLASH" -eq 1 ]; then
        # Restore exactly the original candidate set, including any replay exclusions.
        validate_preview "$SOURCE_DIR/game" "$BASE/verify/replay-preview"
        validate_preview "$BASE/game" "$BASE/verify/replay-preview"
        valid=(p0)
        for branch in branch_da branch_mv; do
            if [ -d "$WORK_DIR/$branch/game" ]; then
                validate_preview "$WORK_DIR/$branch/game" "$WORK_DIR/$branch/verify/replay-preview" "$BASE_MANIFEST"
                valid+=("$branch")
            fi
        done
        elapsed="$(python3 -B - "$PROJECT_DIR" "${valid[@]}" <<'PYTIME'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
rtv = root / "work/rtv"
if [e["name"] for e in json.loads((rtv/"candidates.json").read_text())] != sys.argv[2:]:
    sys.exit("Original candidate list differs")
start = getattr(root.stat(), "st_birthtime", (root/"work/p0/capture.log").stat().st_mtime)
print(max(0, round((rtv/"flash.log").stat().st_mtime - start)))
PYTIME
)"
        prior="$(mktemp -d "$AGENT_DIR/interrupted-flash.XXXXXX")"
        for path in "$DISTILL" "$TOURNAMENT" "$GAME_DIR" "$PROJECT_DIR/verify"; do
            if [ -e "$path" ]; then mv "$path" "$prior/"; fi
        done
        printf '%s\n' "$elapsed" > "$prior/elapsed_sec"
        GEN_START="$(( $(date +%s) - elapsed ))"
        printf '[resume] Reusing %s, previous active seconds %s.\n' "${valid[*]}" "$elapsed"
    else
        mkdir "$PROJECT_DIR"
        mkdir -p "$AGENT_DIR" "$BASE"
        printf '%s\n' "$SERVICE_TIER" > "$AGENT_DIR/requested_service_tier"
        printf '[codex] requested service tier = %s\n' "$SERVICE_TIER"
        GEN_START="$(date +%s)"

        clone_game "$SOURCE_DIR/game" "$BASE/game"
        # game-dev requires a root game in order to mount the whole job.
        clone_game "$BASE/game" "$GAME_DIR"
        capture work/p0/game work/p0/verify/replay-preview > "$BASE/capture.log" 2>&1 ||
            fail "baseline replay capture failed, see $BASE/capture.log"
        validate_preview "$BASE/game" "$BASE/verify/replay-preview" || fail "baseline replay preview is invalid"
        valid=(p0)
        build_branch branch_da "$BASE" || true
        build_branch branch_mv "$BASE" || true
    fi

    if [ "$SKIP_SYNTHESIS" -eq 0 ] && [ "${#valid[@]}" -eq 3 ]; then
        mkdir "$DISTILL"
        if flash distill-branches --base-dir "$BASE/game" --da-dir "$WORK_DIR/branch_da/game" \
            --mv-dir "$WORK_DIR/branch_mv/game" --da-frames-dir "$WORK_DIR/branch_da/verify/replay-preview" \
            --mv-frames-dir "$WORK_DIR/branch_mv/verify/replay-preview" --instruction "$TASK_DIR/instruction.md" \
            --output-dir "$DISTILL" > "$DISTILL/flash.log" 2>&1; then
            preferred="$(python3 -B -c 'import json, sys; print(json.load(open(sys.argv[1]))["preferred_base"])' \
                "$DISTILL/pdr_distillation.json")"
            case "$preferred" in
                branch_da) sibling=branch_mv ;;
                branch_mv) sibling=branch_da ;;
                *) fail "invalid preferred base: $preferred" ;;
            esac
            build_branch branch_fused "$WORK_DIR/$preferred" "$sibling" || true
        else
            printf '[PDR] Distillation failed. Continuing with the captured candidates. See %s\n' "$DISTILL/flash.log" >&2
        fi
    fi

    mkdir "$TOURNAMENT"
    python3 -B - "$WORK_DIR" "$TOURNAMENT/candidates.json" "${valid[@]}" <<'PY'
import json
from pathlib import Path
import sys

work, output = map(Path, sys.argv[1:3])
entries = [{"name": name, "frames_dir": str(work / name / "verify" / "replay-preview")}
           for name in sys.argv[3:]]
output.write_text(json.dumps(entries, indent=2) + "\n")
PY
    flash tournament-select --candidates-json "$TOURNAMENT/candidates.json" \
        --instruction "$TASK_DIR/instruction.md" --output-dir "$TOURNAMENT" --seed 8 \
        > "$TOURNAMENT/flash.log" 2>&1 || fail "tournament failed, see $TOURNAMENT/flash.log"
    winner="$(python3 -B -c 'import json, sys; print(json.load(open(sys.argv[1]))["winner_name"])' \
        "$TOURNAMENT/tournament_bracket.json")"
    [[ " ${valid[*]} " == *" $winner "* ]] || fail "tournament selected an invalid candidate"
    reset_game "$WORK_DIR/$winner"
    mkdir -p "$PREVIEW"
    rsync -a "$WORK_DIR/$winner/verify/replay-preview/" "$PREVIEW/"
    validate_preview "$GAME_DIR" "$PREVIEW" "$BASE_MANIFEST" || fail "promoted replay preview is invalid"
    printf '%s\n' "$(( $(date +%s) - GEN_START ))" > "$AGENT_DIR/gen_wall_sec"
    write_generation_summary
    printf '[RTV] Promoted %s.\n' "$winner"
else
    validate_preview "$GAME_DIR" "$PREVIEW" || fail "final replay preview is invalid"
fi

run_verifier() (
    local stage container_id=""
    stage="$(mktemp -d /tmp/gamecraft-idea8-eval.XXXXXX)"
    cleanup() {
        if [ -n "$container_id" ]; then
            docker --context "$DOCKER_CONTEXT" rm -f "$container_id" >/dev/null 2>&1 || true
        fi
        rm -rf "$stage"
    }
    trap cleanup EXIT

    local docker_args=(--context "$DOCKER_CONTEXT" create --pull never --init
        --env "GAMECRAFT_BENCH_REPLAY_IMAGE_ID=$REPLAY_IMAGE_ID")
    local verifier_cmd=(python -m gamecraft_bench.verifier --project /workspace/game
        --rubric /tests/rubric.json --output /logs/verifier --replay-reference /tests/replay_reference.json)
    if [ "$USE_STUB" -eq 1 ]; then
        docker_args+=(--network none)
        verifier_cmd+=(--judge stub --judge-model "$STUB_SCORE")
    else
        if [ -f .env ]; then
            set -a
            source .env
            set +a
        fi
        export GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL="${GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL:-${DASHSCOPE_BASE_URL:-}}"
        export GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY="${GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY:-${DASHSCOPE_API_KEY:-}}"
        [ -n "$GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL" ] && [ -n "$GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY" ] ||
            fail "set the Verifier or DashScope base URL and API key"
        docker_args+=(--env GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL --env GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY)
        if [ -n "${OPENAI_EXTRA_HEADERS_JSON:-}" ]; then
            export OPENAI_EXTRA_HEADERS_JSON
            docker_args+=(--env OPENAI_EXTRA_HEADERS_JSON)
        fi
        verifier_cmd+=(--judge openai --judge-model qwen4-max)
    fi

    mkdir -p "$stage/workspace/game" "$stage/tests" "$stage/logs/verifier"
    rsync -a --exclude='.godot/' "$GAME_DIR/" "$stage/workspace/game/"
    cp "$REPLAY_PREVIEW_MANIFEST" "$stage/tests/replay_reference.json"
    container_id="$(docker "${docker_args[@]}" "$REPLAY_IMAGE_ID" "${verifier_cmd[@]}")"
    docker --context "$DOCKER_CONTEXT" cp "$stage/." "$container_id:/"
    # Transfer the opaque scoring input only to the final verifier container.
    docker --context "$DOCKER_CONTEXT" cp "$TASK_DIR/tests/rubric.json" "$container_id:/tests/rubric.json"

    if [ -e "$VERIFIER_DIR" ] || [ -L "$VERIFIER_DIR" ]; then
        mv "$VERIFIER_DIR" "$(mktemp -d "$PROJECT_DIR/verifier-previous.XXXXXX")/verifier"
    fi
    mkdir "$VERIFIER_DIR"
    local verifier_exit=0
    docker --context "$DOCKER_CONTEXT" start -a "$container_id" 2>&1 |
        tee "$VERIFIER_DIR/verifier_stdout.log" || verifier_exit=${PIPESTATUS[0]}
    docker --context "$DOCKER_CONTEXT" cp "$container_id:/logs/verifier/." "$VERIFIER_DIR/"
    [ -f "$VERIFIER_DIR/breakdown.json" ] ||
        fail "verifier exited ($verifier_exit) without breakdown.json, see $VERIFIER_DIR/verifier_stdout.log"
    printf '[verifier] Scored final replay (exit=%s).\n' "$verifier_exit"
)

if [ "$SKIP_EVAL" -eq 0 ]; then
    EVAL_START="$(date +%s)"
    run_verifier
    python3 -B - "$PROJECT_DIR" "$(( $(date +%s) - EVAL_START ))" <<'PY'
import json
from pathlib import Path
import sys

project = Path(sys.argv[1])
summary = project / "run_summary.json"
record = json.loads(summary.read_text())
verifier = project / "verifier"
breakdown = json.loads((verifier / "breakdown.json").read_text())
usage = verifier / "judge_usage.json"
judge_usage = json.loads(usage.read_text()) if usage.is_file() else {}
record.update(
    eval_wall_sec=int(sys.argv[2]),
    estimated_cost_cny=judge_usage.get("recorded_totals", {}).get("estimated_cost_cny"),
    eval={
        "reward": breakdown.get("reward"),
        "build_ok": breakdown.get("build_ok"),
        "num_demos": len(breakdown.get("demos", [])),
        "judge": breakdown.get("judge"),
    },
)
staged = summary.with_suffix(".tmp")
staged.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
staged.replace(summary)
PY
fi
printf '[summary] %s\n' "$PROJECT_DIR/run_summary.json"
