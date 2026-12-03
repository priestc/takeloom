"""The live stream's settings, kept on the vault (the Streaming page,
web.py's streaming_page; its workings streaming_page.js).

The vault makes the stream (live_stream.py), so its settings live here
too, in SETTINGS_FILE at the vault's root: where it goes (the YouTube
stream key and any more RTMP targets), its quality, the YouTube
broadcast's title, description and visibility, the footer, and the
insets: the other instruments' takes of the song being played, each in
a box of its own over the camera's picture (insets.py).

A node reads them as each session opens (GET /api/streaming; takeloom's
backend.py _pull_vault_streaming_settings) and streams with them, in
place of what its own Streaming settings said. Until they're first saved
here, the node's own go up instead (PUT /api/streaming: kept only if none
are set yet), so nothing changes until they're edited here.

Whether a session streams at all is still the node's choice, as it
starts (the Stream Deck's Start Streaming / Start Local).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

SETTINGS_FILE = "streaming.json"

# (name, width, kbps): takeloom/streaming.py's STREAM_QUALITY_PRESETS.
PRESETS = [
    ("720p (3000 kbps)", 1280, 3000),
    ("1080p (4500 kbps)", 1920, 4500),
    ("1080p, high bitrate (6000 kbps)", 1920, 6000),
    ("Source resolution (8000 kbps)", 0, 8000),
]
VISIBILITY = ("public", "unlisted", "private")
MAX_INSETS = 8
MIN_INSET = 0.04  # of the picture's width/height

DEFAULTS = {
    "youtube_stream_key": "",
    "extra_targets": [],
    "video_width": 1280,
    "bitrate_kbps": 3000,
    "title_template": "{date} * {musician} * {setlist}",
    "description_template": "{studio}, {studio-location}, {instrument name}",
    "visibility": "unlisted",
    # The license streams and published videos go out under (youtube.py's
    # LICENSES): YouTube's own, or Creative Commons Attribution.
    "license": "youtube",
    "footer": True,
    # Make the stream but send it nowhere: it's recorded into the session's
    # folder instead (live_stream.py's DRY_RUN_FILE), and the node makes no
    # YouTube broadcast.
    "dry_run": False,
    # The on-screen credits (credits.py): up for this many seconds at the
    # start and end of each song; 0, the whole song. On published videos too.
    "credits_seconds": 10.0,
    # Insets: boxes over the picture, each a fraction of it (0..1), each
    # showing one other instrument's take of the song as it plays; a box
    # with an "instrument" shows only that label's take, the rest are
    # filled in order with whichever takes are left.
    # Switching between the phones while streaming (live_stream.py): every
    # switch_min_s..switch_max_s (at random) to the camera shown longest
    # ago, crossfading over transition_s (0: a cut). A camera picked by
    # hand is held as long before it's switched away from.
    "auto_switch": True,
    "switch_min_s": 8.0,
    "switch_max_s": 20.0,
    "transition_s": 0.8,
    "insets_enabled": True,
    "inset_border": True,
    "insets": [],
}

_lock = threading.Lock()


class StreamingError(ValueError):
    pass


def _path(root: Path) -> Path:
    return Path(root) / SETTINGS_FILE


def load(root: Path) -> tuple[dict, bool]:
    """(settings, configured): DEFAULTS until they're first saved."""
    try:
        data = json.loads(_path(root).read_text())
    except (OSError, ValueError):
        return dict(DEFAULTS), False
    if not isinstance(data, dict):
        return dict(DEFAULTS), False
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}, True


def mtime(root: Path) -> float:
    try:
        return _path(root).stat().st_mtime
    except OSError:
        return 0.0


def _number(value, low: float, high: float, what: str) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise StreamingError(f"{what} must be a number") from None
    if n != n or not low <= n <= high:
        raise StreamingError(f"{what} must be between {low:g} and {high:g}")
    return n


def _checked_insets(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise StreamingError("'insets' must be a list")
    if len(raw) > MAX_INSETS:
        raise StreamingError(f"At most {MAX_INSETS} insets")
    out = []
    for i, box in enumerate(raw, start=1):
        if not isinstance(box, dict):
            raise StreamingError(f"Inset {i} must be an object")
        w = _number(box.get("w"), MIN_INSET, 1.0, f"Inset {i}'s width")
        h = _number(box.get("h"), MIN_INSET, 1.0, f"Inset {i}'s height")
        x = _number(box.get("x"), 0.0, 1.0 - w + 1e-9, f"Inset {i}'s left edge")
        y = _number(box.get("y"), 0.0, 1.0 - h + 1e-9, f"Inset {i}'s top edge")
        out.append({"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4),
                    "instrument": str(box.get("instrument") or "").strip()})
    return out


def checked(body: dict) -> dict:
    """`body` as settings, every field checked (StreamingError if not)."""
    if not isinstance(body, dict):
        raise StreamingError("Settings must be an object")
    s = dict(DEFAULTS)
    s["youtube_stream_key"] = str(body.get("youtube_stream_key") or "").strip()
    targets = body.get("extra_targets") or []
    if isinstance(targets, str):
        targets = targets.splitlines()
    if not isinstance(targets, list):
        raise StreamingError("'extra_targets' must be a list of RTMP URLs")
    targets = [str(t).strip() for t in targets if str(t).strip()]
    bad = [t for t in targets if not t.startswith(("rtmp://", "rtmps://"))]
    if bad:
        raise StreamingError(f"Not an RTMP URL (rtmp:// or rtmps://): {bad[0]}")
    s["extra_targets"] = targets
    width, kbps = int(_number(body.get("video_width", 1280), 0, 3840, "The width")), \
        int(_number(body.get("bitrate_kbps", 3000), 300, 20000, "The bitrate"))
    s["video_width"], s["bitrate_kbps"] = width, kbps
    for key in ("title_template", "description_template"):
        s[key] = str(body.get(key) if body.get(key) is not None else DEFAULTS[key])
    visibility = str(body.get("visibility") or "unlisted")
    if visibility not in VISIBILITY:
        raise StreamingError(f"Visibility must be one of {', '.join(VISIBILITY)}")
    s["visibility"] = visibility
    from .youtube import LICENSES
    license = str(body.get("license") or "youtube")
    if license not in LICENSES:
        raise StreamingError("The license must be the Standard YouTube License or Creative Commons – Attribution")
    s["license"] = license
    s["footer"] = body.get("footer") is not False
    s["dry_run"] = body.get("dry_run") is True
    s["credits_seconds"] = round(_number(body.get("credits_seconds", 10), 0, 600, "The credits' time"), 1)
    s["auto_switch"] = body.get("auto_switch") is not False
    lo = _number(body.get("switch_min_s", 8), 2, 600, "The shortest time on one camera")
    hi = _number(body.get("switch_max_s", 20), 2, 600, "The longest time on one camera")
    if hi < lo:
        raise StreamingError("The longest time on one camera can't be shorter than the shortest")
    s["switch_min_s"], s["switch_max_s"] = round(lo, 1), round(hi, 1)
    s["transition_s"] = round(_number(body.get("transition_s", 0.8), 0, 5, "The crossfade"), 2)
    s["insets_enabled"] = body.get("insets_enabled") is not False
    s["inset_border"] = body.get("inset_border") is not False
    s["insets"] = _checked_insets(body.get("insets") or [])
    return s


def _write(root: Path, settings: dict) -> None:
    path = _path(root)
    tmp = path.with_name(f".{path.name}.tmp")
    # The stream key is a secret: readable by this user only.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, path)


def save(root: Path, body: dict) -> dict:
    settings = checked(body)
    with _lock:
        _write(root, settings)
    _share_templates(settings)
    return settings


def seed(root: Path, body: dict) -> bool:
    """A node's own settings, from before the vault had any: kept only if
    none are saved here yet. Returns whether they were."""
    settings = checked(body)
    with _lock:
        if _path(root).exists():
            return False
        _write(root, settings)
    return True


def _share_templates(settings: dict) -> None:
    """The same title/description templates and visibility for a
    session's upload (youtube.py), which keeps its own copy."""
    from . import youtube
    creds = youtube.credentials()
    if creds is None:
        return
    youtube.save_credentials({**creds, "title_template": settings["title_template"],
                              "description_template": settings["description_template"],
                              "visibility": settings["visibility"]})


def for_node(settings: dict) -> dict:
    """What a node streams with (takeloom's config field names)."""
    return {
        "youtube_stream_key": settings["youtube_stream_key"],
        "streaming_extra_targets": list(settings["extra_targets"]),
        "streaming_video_width": settings["video_width"],
        "streaming_bitrate_kbps": settings["bitrate_kbps"],
        "youtube_title_template": settings["title_template"],
        "youtube_description_template": settings["description_template"],
        "youtube_broadcast_visibility": settings["visibility"],
        "streaming_dry_run": bool(settings.get("dry_run")),
        "youtube_broadcast_license": settings.get("license") or "youtube",
    }


def from_node(fields: dict) -> dict:
    """for_node's inverse: a node's own config fields, as settings."""
    return {
        **DEFAULTS,
        "youtube_stream_key": fields.get("youtube_stream_key") or "",
        "extra_targets": fields.get("streaming_extra_targets") or [],
        "video_width": fields.get("streaming_video_width", 1280),
        "bitrate_kbps": fields.get("streaming_bitrate_kbps", 3000),
        "title_template": fields.get("youtube_title_template") or DEFAULTS["title_template"],
        "description_template": fields.get("youtube_description_template") or DEFAULTS["description_template"],
        "visibility": fields.get("youtube_broadcast_visibility") or "unlisted",
    }
