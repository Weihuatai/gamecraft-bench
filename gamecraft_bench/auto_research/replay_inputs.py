"""Frame sampling and payload validation for the replay selector."""

import base64
import json
import re

from .project_audit import files_under

RATES = {"input": 0.8, "cached_input": 0.1, "output": 2.7}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require_object(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys.split()):
        raise ValueError(f"Invalid fields in {label}")


def require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty text in {label}")


def uniform_sample(items, cap):
    count = min(cap, len(items))
    return [items[i * (len(items) - 1) // max(count - 1, 1)] for i in range(count)]


def frame_key(path):
    # Keep unpadded frame numbers in chronological order as well.
    number = re.search(r"\d+$", path.stem)
    return (path.parent.as_posix(), path.stem[:number.start()] if number else path.stem,
            int(number.group()) if number else -1, path.name)


def png_paths(directory):
    return sorted(
        (p.relative_to(directory) for p in files_under(directory) if p.suffix.lower() == ".png"),
        key=frame_key,
    )


def add_text(content, text):
    content.append({"type": "text", "text": text})


def add_png(content, data):
    encoded = base64.b64encode(data).decode("ascii")
    content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
