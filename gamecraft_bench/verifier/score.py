"""Score a Godot project against a rubric.

End-to-end pipeline for one task:

1. Read ``rubric.json``: ``score_formula``, ``build_check``,
   ``categories``, ``requirements``.
2. Run ``build_check.cmd``. ``BUILD = 1`` if it exits 0, else 0.
   When ``BUILD`` is 0 we skip steps 3-5 — the formula multiplies by
   it anyway, the final reward is 0, and we save the work.
3. Replay every demo and verify that all rendered evidence matches the
   generator's preview before sending the video and still frames to the judge.
4. For each demo, call ``judge.score(...)`` once with the full set
   of requirements. Failures are recorded and treated as score 0 for
   every requirement on that demo.
5. Aggregate per-requirement = ``max`` over demos (best evidence wins).
6. Evaluate ``score_formula`` safely against the resulting variable
   dict and clamp to [0, 1].

Returns a structured ``ScoreResult`` plus writes per-demo artifacts
under ``output_dir`` (``replays/`` mp4s, ``frames/`` png samples,
``judge_log.json`` audit trail, ``judge_usage.json`` usage and ``breakdown.json`` summary).

This module owns the orchestration; subprocess plumbing lives in
``evidence.py``, judge plumbing lives in ``judges/``. CLI / Harbor wiring
lives in ``cli.py``.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
import operator
import subprocess
import time
from pathlib import Path

from .evidence import DemoArtifacts, capture_evidence
from .judges import JudgeError, MultimodalJudge, get_judge
from .judges.base import JudgeRequest, RequirementSpec
from .replay import ReplayError

_JUDGE_MAX_ATTEMPTS = 5


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class RequirementScore:
    requirement_id: str
    description: str
    per_demo: dict[str, float]    # demo_id -> 0..1
    aggregated: float             # agg over demos (or 0 if no demos)
    agg: str                      # "max" or "mean"


@dataclasses.dataclass(frozen=True)
class ScoreResult:
    reward: float                                # final score in [0, 1]
    build_ok: bool
    build_log: str
    formula: str
    requirements: list[RequirementScore]
    demos: list[DemoArtifacts]
    judge_name: str
    judge_model: str
    errors: list[str]                            # non-fatal (one per failed pair)


def score_project(
    *,
    project_dir: Path,
    rubric_path: Path,
    output_dir: Path,
    judge: MultimodalJudge | None = None,
    fps: int = 30,
    viewport: tuple[int, int] = (1280, 720),
    record_size: tuple[int, int] | None = (854, 480),
    frame_interval_seconds: float = 0.5,
    max_demo_seconds: float | None = None,
    max_demos: int | None = None,
    replay_reference: Path | None = None,
) -> ScoreResult:
    """Score one Godot project. See module docstring for the pipeline."""
    project_dir = Path(project_dir).resolve()
    rubric_path = Path(rubric_path).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if replay_reference is None:
        replay_reference = project_dir.parent / "verify" / "replay-preview" / "replay_manifest.json"
    if not replay_reference.is_file():
        raise ReplayError(f"missing generator replay preview: {replay_reference}; capture it before scoring")

    rubric = json.loads(rubric_path.read_text())
    formula: str = rubric["score_formula"]
    build_spec: dict = rubric["build_check"]
    requirements: list[dict] = rubric["requirements"]
    build_id: str = build_spec.get("id", "BUILD")

    # Resolve sampling caps: explicit kwarg > rubric value > built-in default.
    if max_demo_seconds is None:
        max_demo_seconds = float(rubric.get("max_demo_seconds", 20.0))
    if max_demos is None:
        max_demos = int(rubric.get("max_demos", 10))

    judge = judge or get_judge()
    errors: list[str] = []

    # 1. Build check.
    build_ok, build_log = _run_build_check(build_spec, output_dir)

    # Default per-requirement = 0; populated by judge if BUILD passes.
    # Per-requirement `agg` controls how the demo scores are folded into a
    # single aggregated value: "max" (default) for mechanic items where one
    # good demo proves the feature works, "mean" for visual/style items
    # where every demo is shared evidence and one slick demo shouldn't
    # cover for ten ugly ones.
    req_scores: dict[str, RequirementScore] = {
        r["id"]: RequirementScore(
            requirement_id=r["id"],
            description=r["description"],
            per_demo={},
            aggregated=0.0,
            agg=_validate_agg(r),
        )
        for r in requirements
    }

    demo_artifacts: list[DemoArtifacts] = []
    judge_log: list[dict] = []
    judge_attempts: list[dict] = []

    if build_ok:
        demo_artifacts = capture_evidence(
            project_dir=project_dir, output_dir=output_dir, fps=fps, viewport=viewport,
            record_size=record_size, frame_interval_seconds=frame_interval_seconds,
            max_demo_seconds=max_demo_seconds, max_demos=max_demos, reference=replay_reference,
        )

        # 3. Score each demo: one batched judge call returns scores for
        #    every requirement at once.
        req_specs = [RequirementSpec(id=r["id"], description=r["description"])
                     for r in requirements]
        for art in demo_artifacts:
            req = JudgeRequest(
                demo_id=art.demo_id,
                video_path=art.mp4_path,
                frame_paths=list(art.frame_paths),
                requirements=req_specs,
            )
            t0 = time.time()
            last_exc: JudgeError | None = None
            for attempt in range(_JUDGE_MAX_ATTEMPTS):
                if attempt:
                    time.sleep(5 * attempt)
                try:
                    resp = judge.score(req)
                except JudgeError as e:
                    last_exc = e
                    usage = e.usage
                else:
                    resp_scores = resp.scores
                    resp_rationales = resp.rationales
                    resp_raw = resp.raw
                    hard_failure = False
                    last_exc = None
                    usage = resp.usage
                judge_attempts.append({
                    "demo_id": art.demo_id,
                    "attempt": attempt + 1,
                    "status": "scored" if last_exc is None else "error",
                    "usage": dataclasses.asdict(usage) if usage is not None else None,
                })
                if last_exc is None:
                    break
            if last_exc is not None:
                resp_scores = {}
                resp_rationales = {}
                resp_raw = ""
                hard_failure = True
                errors.append(f"judge failed on {art.demo_id}: {last_exc}")
            latency_s = time.time() - t0

            for r in requirements:
                rid = r["id"]
                raw_score = resp_scores.get(rid, 0.0)
                try:
                    score = float(raw_score)
                except (TypeError, ValueError):
                    score = 0.0
                    if not hard_failure:
                        errors.append(
                            f"judge returned non-numeric score for "
                            f"{art.demo_id}/{rid}: {raw_score!r}"
                        )
                score = max(0.0, min(1.0, score))

                judge_log.append({
                    "demo_id": art.demo_id,
                    "requirement_id": rid,
                    "score": score,
                    "rationale": resp_rationales.get(rid, ""),
                    "raw": resp_raw if rid == requirements[0]["id"] else "",
                    "latency_seconds": round(latency_s, 3),
                })

                cur = req_scores[rid]
                new_per_demo = {**cur.per_demo, art.demo_id: score}
                req_scores[rid] = dataclasses.replace(
                    cur,
                    per_demo=new_per_demo,
                    aggregated=_aggregate(cur.agg, new_per_demo),
                )

    # 4. Evaluate the score formula.
    variables: dict[str, float] = {build_id: 1.0 if build_ok else 0.0}
    for rid, rs in req_scores.items():
        variables[rid] = rs.aggregated
    try:
        reward = _safe_eval_formula(formula, variables)
    except FormulaError as e:
        errors.append(f"score_formula evaluation failed: {e}")
        reward = 0.0
    reward = max(0.0, min(1.0, reward))

    result = ScoreResult(
        reward=reward,
        build_ok=build_ok,
        build_log=build_log,
        formula=formula,
        requirements=list(req_scores.values()),
        demos=demo_artifacts,
        judge_name=type(judge).__name__,
        judge_model=judge.model,
        errors=errors,
    )

    _write_judge_usage(output_dir, result, judge_attempts)
    _write_artifacts(output_dir, result, judge_log, variables)
    return result


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


_VALID_AGG = ("max", "mean")


def _validate_agg(req: dict) -> str:
    agg = str(req.get("agg", "max")).lower()
    if agg not in _VALID_AGG:
        raise ValueError(
            f"requirement {req.get('id')!r}: agg must be one of {_VALID_AGG}, "
            f"got {req.get('agg')!r}"
        )
    return agg


def _aggregate(agg: str, per_demo: dict[str, float]) -> float:
    if not per_demo:
        return 0.0
    vals = list(per_demo.values())
    if agg == "mean":
        return sum(vals) / len(vals)
    return max(vals)


def _run_build_check(spec: dict, output_dir: Path) -> tuple[bool, str]:
    """Run the build smoke command in a shell. Captures combined output."""
    cmd = spec["cmd"]
    timeout = float(spec.get("timeout_seconds", 60))
    log_path = output_dir / "build.log"
    try:
        proc = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=timeout,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        log_path.write_text(out)
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired as e:
        msg = f"build_check timed out after {timeout}s\n{e.stdout or ''}{e.stderr or ''}"
        log_path.write_text(msg)
        return False, msg
    except OSError as e:
        msg = f"build_check could not run: {e}"
        log_path.write_text(msg)
        return False, msg


def _write_judge_usage(output_dir: Path, result: ScoreResult, attempts: list[dict]) -> None:
    measured = [item["usage"] for item in attempts if item["usage"] is not None]
    if result.judge_model == "qwen4-max":
        cost_field = "estimated_cost_cny"
        unused_cost_field = "estimated_cost_usd"
        cost_basis = None
    else:
        cost_field = "estimated_cost_usd"
        unused_cost_field = "estimated_cost_cny"
        cost_basis = {
            "currency": "USD",
            "pricing": "OpenAI GPT-5.5 standard list price",
            "source": "https://developers.openai.com/api/docs/models/gpt-5.5",
        }
    for usage in measured:
        usage.pop(unused_cost_field, None)
    totals: dict[str, int | float | None] = {}
    coverage: dict[str, int] = {}
    for field in (
        "input_tokens",
        "cached_input_tokens",
        "uncached_input_tokens",
        "output_tokens",
        "reasoning_tokens",
        cost_field,
    ):
        values = [usage[field] for usage in measured if usage.get(field) is not None]
        coverage[field] = len(values)
        if not values:
            totals[field] = None
        elif field == cost_field:
            totals[field] = round(math.fsum(values), 9)
        else:
            totals[field] = sum(values)

    report = {
        "judge": {"name": result.judge_name, "requested_model": result.judge_model},
        "attempt_count": len(attempts),
        "attempts_with_usage": len(measured),
        "attempts_without_usage": len(attempts) - len(measured),
        "attempts_with_value": coverage,
        "recorded_totals": totals,
        "cost_basis": cost_basis,
        "attempts": attempts,
    }
    (output_dir / "judge_usage.json").write_text(json.dumps(report, indent=2) + "\n")


def _write_artifacts(
    output_dir: Path,
    result: ScoreResult,
    judge_log: list[dict],
    variables: dict[str, float],
) -> None:
    breakdown = {
        "reward": result.reward,
        "formula": result.formula,
        "build_ok": result.build_ok,
        "judge": {"name": result.judge_name, "model": result.judge_model},
        "variables": variables,
        "requirements": [
            {
                "id": r.requirement_id,
                "description": r.description,
                "agg": r.agg,
                "aggregated": r.aggregated,
                "per_demo": r.per_demo,
            }
            for r in result.requirements
        ],
        "demos": [
            {
                "demo_id": d.demo_id,
                "trace": str(d.trace_path),
                "mp4": str(d.mp4_path),
                "duration_seconds": d.duration_seconds,
                "frames": [str(p) for p in d.frame_paths],
            }
            for d in result.demos
        ],
        "errors": result.errors,
    }
    (output_dir / "breakdown.json").write_text(
        json.dumps(breakdown, indent=2, sort_keys=False)
    )
    (output_dir / "judge_log.json").write_text(
        json.dumps(judge_log, indent=2, sort_keys=False)
    )


# ---------------------------------------------------------------------------
# Safe arithmetic-only formula evaluator
# ---------------------------------------------------------------------------


class FormulaError(RuntimeError):
    """Raised when ``score_formula`` is malformed or references an unknown id."""


_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_eval_formula(formula: str, variables: dict[str, float]) -> float:
    """Evaluate ``formula`` with variables. Allows numbers, names, +-*/%**,
    parentheses; rejects everything else (no calls, no attributes, no
    subscripts, no comparisons, no comprehensions)."""
    try:
        tree = ast.parse(formula, mode="eval")
    except SyntaxError as e:
        raise FormulaError(f"could not parse formula: {e}") from e
    return float(_eval_node(tree.body, variables))


def _eval_node(node: ast.AST, variables: dict[str, float]) -> float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return float(node.value)
        raise FormulaError(f"unsupported constant: {node.value!r}")
    if isinstance(node, ast.Name):
        if node.id not in variables:
            raise FormulaError(f"unknown variable in formula: {node.id!r}")
        return float(variables[node.id])
    if isinstance(node, ast.BinOp):
        op = _BINOPS.get(type(node.op))
        if op is None:
            raise FormulaError(f"unsupported binary operator: {type(node.op).__name__}")
        return float(op(_eval_node(node.left, variables),
                        _eval_node(node.right, variables)))
    if isinstance(node, ast.UnaryOp):
        op = _UNARYOPS.get(type(node.op))
        if op is None:
            raise FormulaError(f"unsupported unary operator: {type(node.op).__name__}")
        return float(op(_eval_node(node.operand, variables)))
    raise FormulaError(f"disallowed expression: {type(node).__name__}")


__all__ = [
    "DemoArtifacts",
    "FormulaError",
    "RequirementScore",
    "ScoreResult",
    "score_project",
]
