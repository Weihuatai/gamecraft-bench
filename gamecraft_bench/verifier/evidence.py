"""Capture and compare gameplay evidence from engine-driven replay."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import config as cfg
from .replay import ReplayError, _KEYCODES, _start_xvfb, _stop

_RUNNER = Path(__file__).with_name("engine_replay.gd")
_MANIFEST = "replay_manifest.json"
_PROTOCOL = "godot-process-frame-v2"


@dataclasses.dataclass(frozen=True)
class DemoArtifacts:
    demo_id: str
    trace_path: Path
    mp4_path: Path
    frame_paths: list[Path]
    duration_seconds: float


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _project_hash(project: Path) -> str:
    entries = {}
    for path in sorted(project.rglob("*")):
        relative = path.relative_to(project)
        if relative.parts[0] == ".godot":
            continue
        if path.is_symlink():
            raise ReplayError(f"consistent replay requires a self-contained project: {relative}")
        if path.is_file():
            entries[relative.as_posix()] = _sha256(path)
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def _read_trace(path: Path, fps: int, viewport: tuple[int, int]) -> dict:
    try:
        trace = json.loads(path.read_text())
        duration = trace["duration_frames"]
        if type(duration) is not int or not 0 < duration <= 90 * fps:
            raise ValueError("invalid duration_frames")
        if not isinstance(trace.get("scenario", ""), str):
            raise ValueError("scenario must be a string")
        previous = 0
        if not isinstance(trace["events"], list):
            raise ValueError("events must be a list")
        for event in trace["events"]:
            frame, kind = event["frame"], event["type"]
            if type(frame) is not int or not previous <= frame < duration:
                raise ValueError(f"invalid or out-of-order event frame {frame!r}")
            previous = frame
            if kind in ("key_press", "key_down", "key_up"):
                if event["keycode"] not in _KEYCODES:
                    raise ValueError(f"unsupported keycode {event['keycode']!r}")
            elif kind in ("mouse_move", "mouse_click", "mouse_down", "mouse_up"):
                x, y = event["x"], event["y"]
                if type(x) is not int or type(y) is not int or not (0 <= x < viewport[0] and 0 <= y < viewport[1]):
                    raise ValueError(f"mouse coordinates outside the viewport: {x!r}, {y!r}")
                if kind != "mouse_move" and event["button"] not in ("left", "right"):
                    raise ValueError(f"unsupported mouse button {event['button']!r}")
            elif kind != "wait":
                raise ValueError(f"unsupported event type {kind!r}")
        return trace
    except (KeyError, TypeError, ValueError) as exc:
        raise ReplayError(f"{path.name}: {exc}") from exc


def _run(command: list[str], log: Path, env: dict[str, str], timeout: float) -> None:
    try:
        with log.open("wb") as stream:
            result = subprocess.run(command, env=env, stdout=stream, stderr=stream, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ReplayError(f"{command[0]} timed out; see {log}") from exc
    errors = log.read_text(errors="replace")
    if result.returncode or "SCRIPT ERROR:" in errors or "ERROR:" in errors:
        raise ReplayError(f"{command[0]} failed; see {log}: {errors[-1000:].strip()}")


def _record_demo(
    *, project: Path, trace: dict, work: Path, demo_dir: Path,
    godot: str, ffmpeg: str, fps: int, viewport: tuple[int, int],
    record_size: tuple[int, int], interval: float, max_window: float,
    base_env: dict[str, str],
) -> tuple[list[Path], Path, dict]:
    demo_id = demo_dir.name
    log_dir = demo_dir / "logs"
    log_dir.mkdir(parents=True)
    raw_dir = work / "frames"
    raw_dir.mkdir()
    state = work / "state.json"
    config = work / "replay.json"
    env = {**base_env, "XDG_DATA_HOME": str(work / "data"),
           "XDG_CONFIG_HOME": str(work / "config"), "XDG_CACHE_HOME": str(work / "cache"),
           "GAMECRAFT_ENGINE_REPLAY_CONFIG": str(config)}
    config.write_text(json.dumps({"trace": trace, "viewport": viewport,
                                 "record_size": record_size, "frames": str(raw_dir), "result": str(state)}))
    frame_count = trace["duration_frames"]
    with (log_dir / "xvfb.log").open("wb") as stream:
        display, display_number = _start_xvfb(stream, viewport=viewport)
        try:
            command = [godot, "--path", str(project), "--display-driver", "x11",
                       "--rendering-driver", "opengl3", "--audio-driver", "Dummy",
                       "--resolution", f"{viewport[0]}x{viewport[1]}", "--single-window",
                       "--fixed-fps", str(fps), "--script", str(_RUNNER)]
            if trace.get("scenario"):
                command += ["--", "--scenario", trace["scenario"]]
            _run(command,
                 log_dir / "godot.log", {**env, "DISPLAY": f":{display_number}"},
                 max(120, frame_count / fps * 16))
        finally:
            _stop(display)

    frames = sorted(raw_dir.glob("frame_*.png"))
    if not state.is_file() or [p.name for p in frames] != [f"frame_{i:05d}.png" for i in range(frame_count)]:
        raise ReplayError(f"{demo_id}: engine did not emit all {frame_count} logical frames")
    start = 0.0
    window = frame_count / fps
    if max_window > 0 and window > max_window:
        start = random.Random(demo_id).uniform(0, window - max_window)
        window = max_window
    sample_numbers = sorted({min(frame_count - 1, int((start + i * interval) * fps))
                             for i in range(math.ceil(window / interval))})
    digest = hashlib.sha256()
    frame_hashes = []
    sample_dir = demo_dir / "frames"
    sample_dir.mkdir()
    samples = []
    for index, file in enumerate(frames):
        checksum = _sha256(file)
        digest.update(bytes.fromhex(checksum))
        frame_hashes.append(checksum)
        if index in sample_numbers:
            sample = sample_dir / file.name
            shutil.copyfile(file, sample)
            samples.append(sample)
    mp4 = demo_dir / f"{demo_id}.mp4"
    _run([ffmpeg, "-y", "-loglevel", "error", "-framerate", str(fps), "-start_number", "0",
          "-i", str(raw_dir / "frame_%05d.png"), "-c:v", "libx264", "-threads", "1",
          "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(mp4)], log_dir / "ffmpeg.log", env, 120)
    return samples, mp4, {"frames_sha256": frame_hashes, "frames_digest": digest.hexdigest(),
                          "sample_frames": sample_numbers, "video_sha256": _sha256(mp4),
                          "final_state": json.loads(state.read_text())}


def capture_evidence(
    *, project_dir: Path, output_dir: Path, fps: int, viewport: tuple[int, int],
    record_size: tuple[int, int] | None, frame_interval_seconds: float,
    max_demo_seconds: float, max_demos: int, reference: Path | None = None,
) -> list[DemoArtifacts]:
    """Recreate the reference or fail before the caller can submit a score request."""
    project_dir, output_dir = project_dir.resolve(), output_dir.resolve()
    record_size = record_size or viewport
    if fps <= 0 or min(*viewport, *record_size) <= 0 or min(record_size) < 2 or any(v % 2 for v in record_size):
        raise ReplayError("invalid replay resolution or frame rate")
    if not math.isfinite(frame_interval_seconds) or frame_interval_seconds <= 0 or not math.isfinite(max_demo_seconds):
        raise ReplayError("invalid replay sample interval or window")
    trace_paths = sorted((project_dir / "demo_outputs").glob("*.json"))
    if not trace_paths or (max_demos > 0 and len(trace_paths) > max_demos):
        raise ReplayError(f"replay evidence requires a nonempty trace set within the cap ({max_demos})")
    if any(path.is_symlink() or not path.is_file() for path in trace_paths):
        raise ReplayError("replay evidence requires regular trace files")
    traces = {path.stem: _read_trace(path, fps, viewport) for path in trace_paths}
    godot = shutil.which(cfg.GODOT_BIN or "godot")
    ffmpeg = shutil.which("ffmpeg")
    if not godot or not ffmpeg or not shutil.which("Xvfb"):
        raise ReplayError("consistent replay needs Godot, ffmpeg and Xvfb")
    source_hash = _project_hash(project_dir)
    metadata = {
        "protocol": _PROTOCOL, "project_sha256": source_hash,
        "traces": {path.stem: _sha256(path) for path in trace_paths},
        "runtime": {"image": os.getenv("GAMECRAFT_BENCH_REPLAY_IMAGE_ID"),
                    "godot": _sha256(Path(godot)), "ffmpeg": _sha256(Path(ffmpeg)),
                    "runner": _sha256(_RUNNER), "capture": _sha256(Path(__file__))},
        "settings": {"fps": fps, "viewport": list(viewport), "record_size": list(record_size),
                     "frame_interval_seconds": frame_interval_seconds, "max_demo_seconds": max_demo_seconds,
                     "max_demos": max_demos},
    }
    expected = None
    if reference is not None:
        try:
            expected = json.loads(reference.read_text())
            for key in ("protocol", "runtime", "settings", "traces", "project_sha256"):
                if expected[key] != metadata[key]:
                    raise ReplayError(f"replay evidence mismatch: {key}")
            if set(expected["demos"]) != set(traces):
                raise ReplayError("replay evidence mismatch: demo set")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ReplayError(f"invalid replay reference {reference}: {exc}") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    if (output_dir / "demos").exists() or (output_dir / _MANIFEST).exists() or (output_dir / "breakdown.json").exists():
        raise ReplayError("use a fresh replay output directory")
    evidence = {}
    demos = []
    with TemporaryDirectory(prefix="gamecraft-engine-replay-") as tmp:
        work = Path(tmp)
        project = work / "game"
        shutil.copytree(project_dir, project, ignore=lambda path, names: [".godot"] if Path(path) == project_dir else [])
        if _project_hash(project) != source_hash:
            raise ReplayError("project changed while creating the replay snapshot")
        for path in trace_paths:
            snapshot = project / "demo_outputs" / path.name
            if _sha256(snapshot) != metadata["traces"][path.stem]:
                raise ReplayError(f"trace changed while creating the replay snapshot: {path.name}")
            traces[path.stem] = _read_trace(snapshot, fps, viewport)
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(work), "LANG": "C.UTF-8",
               "GODOT_SILENCE_ROOT_WARNING": "1", "LP_NUM_THREADS": "1"}
        _run([godot, "--headless", "--path", str(project), "--import"], output_dir / "import.log", env, 120)
        for path in trace_paths:
            demo_id = path.stem
            trace = traces[demo_id]
            print(f"[replay] {demo_id}", flush=True)
            with TemporaryDirectory(dir=work) as scratch:
                samples, video, record = _record_demo(
                    project=project, trace=trace, work=Path(scratch), demo_dir=output_dir / "demos" / demo_id,
                    godot=godot, ffmpeg=ffmpeg, fps=fps, viewport=viewport, record_size=record_size,
                    interval=frame_interval_seconds, max_window=max_demo_seconds, base_env=env,
                )
            if expected is not None:
                baseline = expected["demos"].get(demo_id)
                if not isinstance(baseline, dict):
                    raise ReplayError(f"invalid replay reference for {demo_id}")
                if baseline.get("frames_sha256") != record["frames_sha256"]:
                    old = baseline.get("frames_sha256")
                    if not isinstance(old, list) or len(old) != len(record["frames_sha256"]):
                        raise ReplayError(f"{demo_id}: replay frame count differs from the reference")
                    first = next(i for i, (a, b) in enumerate(zip(old, record["frames_sha256"])) if a != b)
                    raise ReplayError(f"{demo_id}: replay differs at logical frame {first}")
                if baseline != record:
                    raise ReplayError(f"{demo_id}: replay sample, video, or final state differs from the reference")
            evidence[demo_id] = record
            demos.append(DemoArtifacts(demo_id, path, video, samples, trace["duration_frames"] / fps))
    (output_dir / _MANIFEST).write_text(json.dumps({**metadata, "demos": evidence}, indent=2) + "\n")
    return demos
