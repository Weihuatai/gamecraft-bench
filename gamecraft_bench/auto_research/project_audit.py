"""Audit a Godot project and its replay traces without executing the game."""

from collections import Counter
import json
import os
from pathlib import Path
import re


FLASH_MODEL = "qwen3.8-flash"
SHAPES = ("ColorRect", "Polygon2D", "Line2D")
DRAW_CALLS = ("draw_rect", "draw_circle", "draw_polygon", "draw_colored_polygon")
TEXTURED = ("Sprite2D", "AnimatedSprite2D", "TextureRect", "TileMap", "TileMapLayer", "NinePatchRect")
CONTROLS = ("Button", "Panel", "Label")
STYLES = ("StyleBoxFlat", "StyleBoxTexture", "Theme")
ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".svg", ".ttf", ".otf", ".wav", ".ogg"}
TOKEN = re.compile(
    r'"""(?:\\.|(?!""").)*"""'
    r"|'{3}(?:\\.|(?!'{3}).)*'{3}"
    r"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|#[^\n]*""",
    re.S,
)
RESOURCE = re.compile(r"""res://[^"'\r\n]+""")
NODE = re.compile(r'^\s*\[node\b.*?\btype="([^"]+)"')
UI_BINDING = re.compile(r"^\s*(?:theme\s*=|default_font\s*=|theme_override_(?:styles|fonts)/[^=]+\s*=)")
RUNTIME_BINDING = re.compile(
    r"\b(?:add_theme_(?:font|stylebox)_override\s*\(|(?:set_font|set_stylebox)\s*\("
    r"|(?:theme|default_font)\s*=\s*[^=\s])"
)
ARC = {
    "title_start": r"title|start|menu",
    "progression": r"waves?|levels?|stages?|upgrades?|enemy_types?|unit_types?|maps?|turns?",
    "result": r"victory|defeat|game_over|results?",
    "retry_restart": r"retry|restart|reload_current_scene|reset",
}
ARC = {
    stage: re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9])", re.I)
    for stage, words in ARC.items()
}
MAX_EXAMPLES = 8


def files_under(root):
    """Yield regular project files in stable order, skipping imports and symlinks."""
    for directory, subdirs, filenames in os.walk(root):
        subdirs[:] = sorted(name for name in subdirs if name != ".godot")
        for name in sorted(filenames):
            path = Path(directory) / name
            if not path.is_symlink() and path.is_file():
                yield path


def mask_tokens(source, *, strings):
    def mask(match):
        token = match.group()
        if token.startswith("#") or strings:
            return re.sub(r"[^\n]", " ", token)
        return token

    return TOKEN.sub(mask, source)


def audit_sources(game_dir):
    placeholders = Counter()
    textured = Counter()
    styles = Counter()
    controls = Counter()
    bare_controls = Counter()
    binding_count = 0
    custom_font_loads = []
    shape_examples = []
    arc = {stage: {"count": 0, "examples": []} for stage in ARC}
    references = {}
    source_count = 0
    for path in files_under(game_dir):
        if path.suffix not in {".tscn", ".gd"}:
            continue
        source_count += 1
        relative = path.relative_to(game_dir).as_posix()
        source = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".gd":
            visible = mask_tokens(source, strings=False)
            code = mask_tokens(source, strings=True)
        else:
            visible = "\n".join("" if line.lstrip().startswith(";") else line for line in source.split("\n"))
            code = visible

        current_control = None
        for number, (line, clean) in enumerate(zip(visible.split("\n"), code.split("\n")), 1):
            if not line.strip():
                continue
            location = {"file": relative, "line": number, "snippet": line.strip()[:160]}
            for resource in RESOURCE.findall(line):
                references.setdefault(resource, []).append(location)
                if Path(resource).suffix.lower() in {".ttf", ".otf"}:
                    custom_font_loads.append(location)
            # Split camelCase as well as snake_case identifiers.
            signals = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", line)
            for stage, pattern in ARC.items():
                if pattern.search(signals):
                    arc[stage]["count"] += 1
                    if len(arc[stage]["examples"]) < MAX_EXAMPLES:
                        arc[stage]["examples"].append(location)

            if path.suffix == ".tscn":
                node = NODE.match(line)
                node_type = node[1] if node else None
                if line.lstrip().startswith("["):
                    if current_control:
                        bare_controls[current_control] += 1
                    current_control = None
                if node_type in CONTROLS:
                    controls[node_type] += 1
                    current_control = node_type
                if UI_BINDING.match(line):
                    binding_count += 1
                    current_control = None
                shapes = [node_type] if node_type in SHAPES else []
                if node_type in TEXTURED:
                    textured[node_type] += 1
                style = re.match(r'^\s*\[(?:sub_resource|ext_resource)\b.*?\btype="([^"]+)"', line)
                if style and style[1] in STYLES:
                    styles[style[1]] += 1
            else:
                constructors = re.findall(r"\b(\w+)\s*\.\s*new\s*\(", clean)
                shapes = [kind for kind in constructors if kind in SHAPES]
                shapes.extend(re.findall(rf"\b({'|'.join(DRAW_CALLS)})\s*\(", clean))
                for kind in constructors:
                    if kind in TEXTURED:
                        textured[kind] += 1
                    if kind in STYLES:
                        styles[kind] += 1
                    if kind in CONTROLS:
                        controls[kind] += 1
                binding_count += len(RUNTIME_BINDING.findall(clean))
            if shapes:
                placeholders.update(shapes)
                shape_examples.append({**location, "kinds": shapes})
        if current_control:
            bare_controls[current_control] += 1

    assets = {
        path.relative_to(game_dir).as_posix()
        for path in files_under(game_dir / "assets") if path.suffix.lower() in ASSET_EXTENSIONS
    }
    referenced_paths = {resource[6:] for resource in references}
    broken = {
        resource: locations for resource, locations in sorted(references.items())
        if not (game_dir / resource[6:]).exists()
    }
    shape_examples.sort(key=lambda item: (-len(item["kinds"]), item["file"], item["line"]))
    return {
        "source_file_count": source_count,
        "placeholder_count": sum(placeholders.values()),
        "placeholder_counts_by_type": dict(placeholders),
        "placeholder_examples": shape_examples[:MAX_EXAMPLES],
        "sprite_count": sum(textured.values()),
        "textured_node_counts_by_type": dict(textured),
        "referenced_assets": sorted(assets & referenced_paths),
        "unused_assets": sorted(assets - referenced_paths),
        "unused_asset_count": len(assets - referenced_paths),
        "broken_paths": broken,
        "broken_path_count": len(broken),
        "ui": {
            "custom_style_resources": dict(styles),
            "explicit_style_or_font_bindings": binding_count,
            "custom_font_reference_examples": custom_font_loads[:MAX_EXAMPLES],
            "controls_by_type": dict(controls),
            "scene_controls_without_direct_style_or_font_bindings": dict(bare_controls),
        },
    }, arc


def audit_demos(game_dir):
    demos = []
    for path in sorted((game_dir / "demo_outputs").glob("*.json")):
        if path.is_symlink():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            duration = data.get("duration_frames")
            scenario = data.get("scenario", "")
            events = data.get("events")
            if type(duration) is not int or duration <= 0:
                raise ValueError("duration_frames must be a positive integer")
            if not isinstance(scenario, str):
                raise ValueError("scenario must be a string")
            if not isinstance(events, list) or any(
                not isinstance(event, dict) or not isinstance(event.get("type"), str)
                for event in events
            ):
                raise ValueError("events must be a list of objects with string types")
            active = sum(event["type"] != "wait" for event in events)
            demos.append({
                "filename": path.name, "scenario": scenario, "duration_frames": duration,
                "event_count": len(events), "active_input_count": active,
                "very_short": duration < 300, "near_idle": active < 5,
            })
        except (OSError, ValueError) as exc:
            demos.append({"filename": path.name, "error": str(exc)})
    valid = [demo for demo in demos if "error" not in demo]
    return {
        "demos": demos, "valid_demo_count": len(valid), "missing_variety": len(valid) <= 2,
        "distinct_scenarios": sorted({demo["scenario"] or "(default)" for demo in valid}),
    }


def validate_flash_model(model):
    if re.search(r"qwen4-max", model, re.I):
        raise ValueError("qwen4-max is reserved for the final benchmark Verifier")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
