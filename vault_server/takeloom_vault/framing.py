"""How each camera is framed when its takes are shown as insets on the live
stream (insets.py): a center point, the spot an inset zooms in on (however
far in it goes, that spot stays in the middle as far as the picture
allows), and optionally a rectangle, the most of the camera an inset ever
shows. Both are fractions (0..1) of the camera's picture.

The tripods stand somewhere new every time the cameras are set up, and the
phones are used interchangeably, so a framing belongs to a session:
SESSION_FILE in the session's folder, one per camera (keyed by the phone's
device id, or for a camera that isn't a phone, its file name). The node
never writes it, so its syncs leave it be. It's set three ways:

- on the session's own page, over each camera's recording (web.py's
  _inset_framing), at any time afterwards;
- on the Cameras or Streaming page, over a phone's live picture, as the
  cameras are set up (PHONES_FILE at the vault's root: that phone's
  framing for this setup). It goes into the session that phone is
  recording, if any, and into each session it starts recording within
  SETUP_S of being set (camera_hub.py's start_recording) — after that it's
  taken to be an old setup's, and a session gets none.

A session with a camera that has no center point is marked on the session
list (web.py's sessions_page), to be framed on its page.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

SESSION_FILE = "inset_framing.json"
# The first version's: rectangles only, by camera file name. Read as
# framings with no center point, and replaced by SESSION_FILE on the
# session's next save.
LEGACY_FILE = "inset_crops.json"
PHONES_FILE = "camera_framing.json"
SETUP_S = 12 * 3600
MIN_SIZE = 0.05  # a rectangle's least width/height, of the picture's
PHONE_PREFIX = "takeloom-camera:"

_lock = threading.Lock()


class FramingError(ValueError):
    pass


# --- checking ---

def _num(v) -> float:
    n = float(v)
    if n != n:
        raise ValueError
    return n


def _checked_crop(crop) -> dict | None:
    if crop is None:
        return None
    if not isinstance(crop, dict):
        raise FramingError("The rectangle must be an object with x, y, w and h")
    try:
        x, y, w, h = (_num(crop[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        raise FramingError("The rectangle needs x, y, w and h, as numbers") from None
    if w < MIN_SIZE or h < MIN_SIZE:
        raise FramingError("The rectangle is too small")
    if x < -1e-6 or y < -1e-6 or x + w > 1 + 1e-6 or y + h > 1 + 1e-6:
        raise FramingError("The rectangle must be inside the picture")
    x, y = max(0.0, x), max(0.0, y)
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    return {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}


def _checked_center(center) -> dict | None:
    if center is None:
        return None
    if not isinstance(center, dict):
        raise FramingError("The center point must be an object with x and y")
    try:
        x, y = _num(center["x"]), _num(center["y"])
    except (KeyError, TypeError, ValueError):
        raise FramingError("The center point needs x and y, as numbers") from None
    if not (-1e-6 <= x <= 1 + 1e-6 and -1e-6 <= y <= 1 + 1e-6):
        raise FramingError("The center point must be inside the picture")
    return {"x": round(min(1.0, max(0.0, x)), 4), "y": round(min(1.0, max(0.0, y)), 4)}


def checked(framing) -> dict | None:
    """{"crop", "center"} (either None), or None for no framing at all."""
    if framing is None:
        return None
    if not isinstance(framing, dict):
        raise FramingError("The framing must be an object with crop and center")
    crop, center = _checked_crop(framing.get("crop")), _checked_center(framing.get("center"))
    if crop is None and center is None:
        return None
    return {"crop": crop, "center": center}


# --- files ---

def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> None:
    if not data:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def mtime(directory: Path) -> float:
    m = 0.0
    for name in (SESSION_FILE, LEGACY_FILE):
        try:
            m = max(m, (Path(directory) / name).stat().st_mtime)
        except OSError:
            pass
    return m


def load_session(directory: Path) -> dict[str, dict]:
    """{camera key: framing}."""
    directory = Path(directory)
    out = {}
    legacy = _read(directory / LEGACY_FILE)
    if legacy:
        log = _read(directory / "session_log.json")
        for file, crop in legacy.items():
            try:
                f = checked({"crop": crop})
            except FramingError:
                continue
            if f:
                out[camera_key(log, str(file))] = f
    for key, f in _read(directory / SESSION_FILE).items():
        try:
            f = checked(f)
        except FramingError:
            continue
        if f:
            out[str(key)] = f
    return out


def save_session(directory: Path, key: str, framing) -> dict | None:
    """Set (None: clear) one camera's framing in a session. Returns it."""
    framing = checked(framing)
    with _lock:
        data = load_session(directory)
        if framing is None:
            data.pop(key, None)
        else:
            data[key] = framing
        _write(Path(directory) / SESSION_FILE, data)
        (Path(directory) / LEGACY_FILE).unlink(missing_ok=True)  # now in SESSION_FILE
    return framing


def camera_key(data: dict | None, file: str) -> str:
    """What a session's framing calls the camera whose file is `file`:
    its phone's device id, or for a camera that isn't a phone, the file."""
    for entry in (data or {}).get("extra_cameras") or []:
        if not isinstance(entry, dict):
            continue
        names = {entry.get("file"), entry.get("final_file"), entry.get("upload_file")}
        names.update(s.get("file") for s in entry.get("sources") or [] if isinstance(s, dict))
        device = str(entry.get("device") or "")
        if file in names and device.startswith(PHONE_PREFIX):
            return device[len(PHONE_PREFIX):]
    return file


def for_file(directory: Path, file: str) -> dict | None:
    """The framing of the camera whose recording is `file` in a session's
    folder `directory` (None: none)."""
    directory = Path(directory)
    framings = load_session(directory)
    if not framings:
        return None
    if file in framings:
        return framings[file]
    return framings.get(camera_key(_read(directory / "session_log.json"), file))


def missing_centers(directory: Path, data: dict, cameras) -> list[str]:
    """The titles of `cameras` (cameras.py's, of this session) with no
    center point."""
    framings = load_session(directory)
    return [cam.title for cam in cameras
            if not (framings.get(camera_key(data, cam.path.name)) or {}).get("center")]


# --- the phones, as they're set up now ---

def phones(root: Path, now: float | None = None) -> dict[str, dict]:
    """{device id: {"crop", "center", "at", "current"}}: "current", it's
    still taken to be this setup's (set within SETUP_S)."""
    now = time.time() if now is None else now
    out = {}
    for device, entry in _read(Path(root) / PHONES_FILE).items():
        try:
            f = checked(entry)
        except FramingError:
            continue
        if not f or not isinstance(entry, dict):
            continue
        at = float(entry.get("at") or 0.0)
        out[str(device)] = {**f, "at": at, "current": now - at < SETUP_S}
    return out


def set_phone(root: Path, device_id: str, framing) -> dict | None:
    framing = checked(framing)
    with _lock:
        path = Path(root) / PHONES_FILE
        data = _read(path)
        if framing is None:
            data.pop(device_id, None)
        else:
            data[device_id] = {**framing, "at": time.time()}
        _write(path, data)
    return phones(root).get(device_id)


def phone_now(root: Path, device_id: str) -> dict | None:
    """The phone's framing for this setup, if it has one."""
    entry = phones(root).get(device_id)
    if not entry or not entry["current"]:
        return None
    return {"crop": entry["crop"], "center": entry["center"]}


def session_started(root: Path, directory: Path, device_id: str) -> bool:
    """A phone started recording a session: it gets the phone's framing
    for this setup, unless it has one already. Returns whether it did."""
    framing = phone_now(root, device_id)
    if framing is None or device_id in load_session(directory):
        return False
    save_session(directory, device_id, framing)
    return True


# --- ffmpeg ---

def ffmpeg_filter(framing: dict | None, w: int, h: int) -> str:
    """The ffmpeg filter (with a trailing comma) that cuts a camera's
    picture to the w×h box's shape: as much as fits inside the rectangle
    (the whole picture if there's none), around the center point (the
    rectangle's middle if there's none), kept inside the rectangle. ""
    for no framing (ffmpeg's own centred fill)."""
    if not framing:
        return ""
    crop = framing.get("crop") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
    center = framing.get("center") or {"x": crop["x"] + crop["w"] / 2, "y": crop["y"] + crop["h"] / 2}
    a = max(w, 1) / max(h, 1)
    rx, ry, rw, rh, cx, cy = crop["x"], crop["y"], crop["w"], crop["h"], center["x"], center["y"]
    c = "\\,"  # a comma inside an expression, not between filters
    return (f"crop=w=trunc(min(iw*{rw}{c}ih*{rh}*{a:.6f})/2)*2"
            f":h=trunc(min(ih*{rh}{c}iw*{rw}/{a:.6f})/2)*2"
            f":x=trunc(max(iw*{rx}{c}min(iw*{cx}-ow/2{c}iw*{rx + rw:.4f}-ow)))"
            f":y=trunc(max(ih*{ry}{c}min(ih*{cy}-oh/2{c}ih*{ry + rh:.4f}-oh))),")
