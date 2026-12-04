"""How each camera of a session is zoomed when its take is shown as an
inset on the live stream (insets.py): a rectangle drawn over the camera
on the session page (web.py's _inset_framing), as fractions (0..1) of
its picture. Only that part of the camera is shown, scaled to fill the
inset's box (centred, cut to the box's shape if the two differ).

Kept per session in CROPS_FILE in the session's folder, keyed by the
camera's file name there, beside the editor's edit.json: the node never
writes it, so its syncs leave it be.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

CROPS_FILE = "inset_crops.json"
MIN_SIZE = 0.05  # of the picture's width/height

_lock = threading.Lock()


class CropError(ValueError):
    pass


def load(directory: Path) -> dict[str, dict]:
    """{camera file name: {"x", "y", "w", "h"}}: every camera zoomed."""
    try:
        data = json.loads((Path(directory) / CROPS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for name, crop in data.items():
        try:
            out[str(name)] = checked(crop)
        except CropError:
            continue
    return out


def mtime(directory: Path) -> float:
    try:
        return (Path(directory) / CROPS_FILE).stat().st_mtime
    except OSError:
        return 0.0


def checked(crop) -> dict:
    if not isinstance(crop, dict):
        raise CropError("The rectangle must be an object with x, y, w and h")
    try:
        x, y, w, h = (float(crop[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        raise CropError("The rectangle needs x, y, w and h, as numbers") from None
    if any(v != v for v in (x, y, w, h)):
        raise CropError("The rectangle needs x, y, w and h, as numbers")
    if w < MIN_SIZE or h < MIN_SIZE:
        raise CropError("The rectangle is too small")
    if x < -1e-6 or y < -1e-6 or x + w > 1 + 1e-6 or y + h > 1 + 1e-6:
        raise CropError("The rectangle must be inside the picture")
    x, y = max(0.0, x), max(0.0, y)
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def save(directory: Path, file: str, crop) -> dict[str, dict]:
    """Set (or, crop None: clear) `file`'s rectangle. Returns them all."""
    directory = Path(directory)
    with _lock:
        crops = load(directory)
        if crop is None:
            crops.pop(file, None)
        else:
            crops[file] = checked(crop)
        path = directory / CROPS_FILE
        if not crops:
            path.unlink(missing_ok=True)
            return crops
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(crops, indent=2))
        os.replace(tmp, path)
    return crops


def ffmpeg_filter(crop: dict | None) -> str:
    """The ffmpeg filter that cuts a picture to `crop` (with a trailing
    comma), or "" for the whole picture."""
    if not crop:
        return ""
    # Even sizes: some pixel formats need them.
    return (f"crop=trunc(iw*{crop['w']}/2)*2:trunc(ih*{crop['h']}/2)*2:"
            f"trunc(iw*{crop['x']}):trunc(ih*{crop['y']}),")
