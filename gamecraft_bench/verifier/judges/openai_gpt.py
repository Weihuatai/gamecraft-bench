"""OpenAI / GPT judge backend (frame-sampling chat completions).

Sends the demo's pre-sampled PNG frames (one image per
``--frame-interval-seconds`` of replay) to a GPT model via the
chat-completions API, and parses a strict-JSON reply containing one
score per requirement.

Why frames and not video: the hosted endpoints we currently use
(third-party proxies + the public OpenAI API on chat-completions)
either reject ``input_video`` outright or silently decode only the
first frame of an animated container. Sending discrete frames is the
shape every vendor accepts today.

Honours ``OPENAI_API_KEY`` and the optional ``OPENAI_BASE_URL`` for
proxy routing. The backend also forwards any extra HTTP headers found
in ``OPENAI_EXTRA_HEADERS_JSON`` (a JSON object), which is how proxies
that gate on user-agent (e.g. tokenrun) get unblocked.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from . import _common
from .base import JudgeError, JudgeRequest, JudgeResponse, JudgeUsage, MultimodalJudge

_MAX_FRAMES = 40
_MAX_COMPLETION_TOKENS = 4096
_MODEL_COMPLETION_TOKEN_LIMITS = {"qwen4-max": 6144}


def _parse_sse(raw: str) -> tuple[str, dict[str, object]]:
    """Collect content and any final usage from a force-streamed response."""
    parts: list[str] = []
    metadata: dict[str, object] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        for key in ("model", "service_tier", "usage"):
            if chunk.get(key) is not None:
                metadata[key] = chunk[key]
        choices = chunk.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta")
            content = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(content, str):
                parts.append(content)
    return "".join(parts), metadata


def _response_field(value: object, name: str) -> object:
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _token_count(value: object, name: str) -> int | None:
    count = _response_field(value, name)
    return count if type(count) is int and count >= 0 else None


def _read_usage(
    response: object, requested_model: str, *, base_url: str | None = None
) -> JudgeUsage | None:
    usage = _response_field(response, "usage")
    input_tokens = _token_count(usage, "prompt_tokens")
    output_tokens = _token_count(usage, "completion_tokens")
    input_details = _response_field(usage, "prompt_tokens_details")
    cached_tokens = _token_count(input_details, "cached_tokens")
    invalid_cache_count = (
        input_tokens is not None and cached_tokens is not None and cached_tokens > input_tokens
    )
    if invalid_cache_count:
        cached_tokens = None
    uncached_tokens = (
        input_tokens - cached_tokens
        if input_tokens is not None and cached_tokens is not None else None
    )
    output_details = _response_field(usage, "completion_tokens_details")
    reasoning_tokens = _token_count(output_details, "reasoning_tokens")
    if all(count is None for count in (input_tokens, cached_tokens, output_tokens, reasoning_tokens)):
        return None
    returned_model = _response_field(response, "model")
    model = returned_model if isinstance(returned_model, str) and returned_model else requested_model
    tier = _response_field(response, "service_tier")
    service_tier = tier if isinstance(tier, str) else None

    estimated_cost = None
    if (
        model in {"gpt-5.5", "gpt-5.5-2026-04-23"}
        and service_tier in {None, "default", "standard"}
        and input_tokens is not None
        and uncached_tokens is not None
        and cached_tokens is not None
        and output_tokens is not None
    ):
        # OpenAI public standard prices per million tokens for GPT-5.5.
        # Above 272K input tokens, the long-context prices apply to the whole request.
        if input_tokens > 272_000:
            input_rate, cached_rate, output_rate = 10.0, 1.0, 45.0
        else:
            input_rate, cached_rate, output_rate = 5.0, 0.5, 30.0
        estimated_cost = round(
            (uncached_tokens * input_rate + cached_tokens * cached_rate + output_tokens * output_rate)
            / 1_000_000,
            9,
        )

    estimated_cost_cny = None
    if (
        model == "qwen4-max"
        and service_tier is None
        and input_tokens is not None
        and 0 < input_tokens <= 1_000_000
        and output_tokens is not None
        and not invalid_cache_count
    ):
        host = urlsplit(base_url or "").hostname or ""
        if host == "dashscope.aliyuncs.com" or host.endswith(".cn-beijing.maas.aliyuncs.com"):
            # Model Studio Beijing real-time prices per million tokens. The
            # verifier uses implicit caching. Missing hits are priced as input.
            # https://help.aliyun.com/zh/model-studio/model-pricing
            cache_hits = cached_tokens or 0
            estimated_cost_cny = round(
                ((input_tokens - cache_hits) * 10 + cache_hits * 0.5 + output_tokens * 30)
                / 1_000_000,
                9,
            )

    return JudgeUsage(
        model=model,
        service_tier=service_tier,
        input_tokens=input_tokens,
        cached_input_tokens=cached_tokens,
        uncached_input_tokens=uncached_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        estimated_cost_usd=estimated_cost,
        estimated_cost_cny=estimated_cost_cny,
    )


def _data_uri(path: Path) -> str:
    b64 = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _select_frames(frames: list[Path]) -> list[Path]:
    if len(frames) <= _MAX_FRAMES:
        return list(frames)
    step = len(frames) / float(_MAX_FRAMES)
    return [frames[min(int(i * step), len(frames) - 1)] for i in range(_MAX_FRAMES)]


def _extra_headers() -> dict[str, str]:
    raw = os.environ.get("OPENAI_EXTRA_HEADERS_JSON", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items()}


class OpenAIJudge(MultimodalJudge):
    name = "openai"
    default_model = "gpt-5.5"

    def score(self, request: JudgeRequest) -> JudgeResponse:
        try:
            from openai import OpenAI
        except ImportError as e:
            raise JudgeError(f"openai SDK not installed: {e}") from e
        try:
            api_key = _common.require_env(
                "GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY", "OPENAI_API_KEY"
            )
        except KeyError as e:
            raise JudgeError(str(e)) from e

        if not request.frame_paths:
            raise JudgeError(
                f"no sampled frames available for demo {request.demo_id!r}"
            )

        client_kwargs: dict[str, object] = {"api_key": api_key}
        base_url = (
            _common.get_env("GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL")
            or os.environ.get("OPENAI_BASE_URL")
        )
        if base_url:
            client_kwargs["base_url"] = base_url
        extra = _extra_headers()
        if extra:
            client_kwargs["default_headers"] = extra
        client = OpenAI(**client_kwargs)

        frames = _select_frames(request.frame_paths)
        content: list[dict] = [
            {"type": "text",
             "text": (
                 f"The next {len(frames)} images are PNG frames sampled in "
                 "temporal order from one playthrough of a Godot 2D game."
             )},
        ]
        for idx, fp in enumerate(frames, start=1):
            content.append({
                "type": "image_url",
                "image_url": {"url": _data_uri(fp)},
            })
            content.append({"type": "text", "text": f"(frame {idx}/{len(frames)})"})
        content.append({
            "type": "text",
            "text": _common.build_user_prompt(request.requirements),
        })

        try:
            resp = client.chat.completions.create(
                model=self.model,
                max_completion_tokens=_MODEL_COMPLETION_TOKEN_LIMITS.get(
                    self.model, _MAX_COMPLETION_TOKENS
                ),
                messages=[
                    {"role": "system", "content": _common.SYSTEM_INSTRUCTION},
                    {"role": "user", "content": content},
                ],
            )
        except Exception as e:
            raise JudgeError(f"OpenAI API call failed: {e}") from e

        # Some proxies (e.g. tokenrun.org) force-stream even when stream=False,
        # returning a raw SSE string or a non-SDK object instead of ChatCompletion.
        usage_source = resp
        try:
            text = (resp.choices[0].message.content or "") if resp.choices else ""
        except AttributeError:
            raw_str = resp if isinstance(resp, str) else getattr(resp, "text", None) or str(resp)
            text, usage_source = _parse_sse(raw_str)
        usage = _read_usage(usage_source, self.model, base_url=base_url)
        try:
            scores, rationales = _common.parse_judge_json(text, request.requirements)
        except ValueError as e:
            raise JudgeError(f"{e}; raw response: {text[:500]!r}", usage=usage) from e
        return JudgeResponse(scores=scores, rationales=rationales, raw=text, usage=usage)
