"""A song's finished video, made from its completed takes: the steps after
the Completed Takes mixer.

1. **Audio** (the mixer's "Video mix →"): the takes as mixed — each from its
   lossless original, through its instrument's compressor, trimmed — with
   the backing track left out for good (completed.py's takes_mix). Saved as
   songs/<song>/audio.flac (for export) and audio.m4a (the video's sound,
   and the video mixer's clock), with state.json: which takes, at what
   gain and offset, and who played them (each take's session's musician).
2. **Video mix** (/song/video; web.py's song_video_page, its workings
   song_video_page.js), in steps: the footage (each camera watched, where
   it can't be used marked, the sources framed and split), the pacing, the
   parts that feature one instrument or source, and the timeline made from
   them (auto_timeline), previewed and rendered. The plan is edit.json (as
   edit.py's, with sources and those settings), with every camera of every
   take's session as a source, each lined up with the song: song time T is
   the take's own time T + trim start + its offset, which is a time on its
   session's timeline, which is a time in each camera's file
   (cameras.Camera.file_time). Rendered to video.mp4, the same way edit.py
   renders a session (frame-exact stretches, joined, the sound added).
3. **Export** (/song/export): the song under its working title
   (completed.py's working_titles) and by the artists who played it. An MP3
   (final_mixes/<song>.mp3) and the video, each tagged with them, and
   sending to YouTube: the title is the working title, the description
   takeloom's template (as a session's upload, youtube.py) with the artists
   credited; the logo and a footer naming the song, the artists and each
   stretch's camera are drawn in for YouTube only.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import edit, footer, youtube
from .cameras import Camera, session_cameras
from .completed import EditError, SAMPLE_RATE, _encode, sanitize_filename, working_titles
from .store import Vault
from .takes import camera_refs, find_take_entry

SONGS_DIR = "songs"
STATE_FILE = "state.json"
AUDIO_FLAC = "audio.flac"
AUDIO_M4A = "audio.m4a"
PLAN_FILE = edit.PLAN_FILE
VIDEO_FILE = "video.mp4"
YOUTUBE_VIDEO = "video_youtube.mp4"
YOUTUBE_RESULT = "youtube.json"
DOWNLOAD_VIDEO = "download.mp4"
# The song's audio is brought to a normal released-track loudness (what
# streaming services and ReplayGain/Sound Check treat as ordinary), its
# peaks held under the ceiling by a limiter: a mix of quiet takes would
# otherwise come out far softer than anything else in a library.
TARGET_LUFS = -14.0
PEAK_CEILING_DB = -3.0  # sample peak; leaves true peak about -1 dBTP
MAX_GAIN_DB = 30.0
PREVIEW_DIR = "preview"
# The video mixer's preview (see build_preview): small copies of each camera
# on the song's clock, joined into one video. Renders use the originals.
PREVIEW_VERSION = 3
PREVIEW_SIZE = (640, 360)
PREVIEW_GRID = 0.5   # s: a keyframe every this often; preview cuts land on it
PREVIEW_WORKERS = 3
PREVIEW_KEEP = 4     # stitched previews kept per song
PREVIEW_DAYS = 14    # a source's copy is dropped this long after a preview last used it


def song_key(song: str) -> str:
    return sanitize_filename(song) or "untitled"


def loudness(path: Path) -> float | None:
    """Integrated loudness (LUFS, EBU R128) of an audio file; None if silent."""
    result = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=framelog=quiet",
                             "-f", "null", "-"], capture_output=True, text=True)
    found = re.findall(r"I:\s+(-?[\d.]+|-inf) LUFS", result.stderr or "")
    if not found or found[-1] == "-inf" or float(found[-1]) < -70:
        return None
    return float(found[-1])


def normalize(src: Path, out: Path) -> dict:
    """`src` at TARGET_LUFS into `out` (FLAC): a gain, then a lookahead
    limiter at PEAK_CEILING_DB (its auto-level off) so the gain never
    clips. Limiting takes a little loudness back, so one correction pass
    follows if it fell short. Returns {"before", "after", "gain_db"}."""
    before = loudness(src)
    if before is None:
        shutil.copyfile(src, out)
        return {"before": None, "after": None, "gain_db": 0.0}
    ceiling = 10 ** (PEAK_CEILING_DB / 20)
    gain = min(MAX_GAIN_DB, TARGET_LUFS - before)
    after = before
    for _ in range(2):
        tmp = out.with_name(f".partial-{out.name}")
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af",
             f"volume={gain:.2f}dB,alimiter=limit={ceiling:.4f}:attack=5:release=60:level=disabled",
             "-ar", str(SAMPLE_RATE), "-c:a", "flac", str(tmp)], capture_output=True, text=True)
        if result.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise EditError(f"Couldn't set the song's volume: {(result.stderr or '').strip()[-200:]}")
        tmp.replace(out)
        after = loudness(out) or after
        if after >= TARGET_LUFS - 0.5 or gain >= MAX_GAIN_DB:
            break
        gain = min(MAX_GAIN_DB, gain + (TARGET_LUFS - after))
    return {"before": round(before, 1), "after": round(after, 1), "gain_db": round(gain, 1)}


def artists_text(names: list[str]) -> str:
    names = [n for n in names if n]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " & " + names[-1] if names else ""


# --- sources: what the timeline cuts between ---
#
# The song's plan (edit.json) names sources, not cameras: {"sources": [...],
# "shares": [per source], "cuts": [[t, source], ...]}. The first sources are
# the cameras themselves, one each, in cameras()'s order; any after them are
# split screens. A source is {"layout", "cells": [{"camera", "zoom", "x",
# "y"}], "on"}: each cell a camera cropped to the cell's shape, `zoom` times
# closer in than the largest such crop that fits, panned by x, y (0..1: where
# the crop sits in the spare room, 0.5 centred). A camera's own source at
# zoom 1 is the whole picture, letterboxed if it's another shape, as ever.
# A source that's off is never cut to (nor filled in for one with no picture).

LAYOUTS = {  # cells as (x, y, width, height), fractions of the frame
    "single": [(0.0, 0.0, 1.0, 1.0)],
    "side": [(0.0, 0.0, 0.5, 1.0), (0.5, 0.0, 0.5, 1.0)],
    "stack": [(0.0, 0.0, 1.0, 0.5), (0.0, 0.5, 1.0, 0.5)],
    "three": [(0.0, 0.0, 1 / 3, 1.0), (1 / 3, 0.0, 1 / 3, 1.0), (2 / 3, 0.0, 1 / 3, 1.0)],
    "grid": [(0.0, 0.0, 0.5, 0.5), (0.5, 0.0, 0.5, 0.5), (0.0, 0.5, 0.5, 0.5), (0.5, 0.5, 0.5, 0.5)],
}
LAYOUT_NAMES = {"side": "Side by side", "stack": "One above the other", "three": "Three across",
                "grid": "Four in a grid"}
MAX_ZOOM = 4.0
MAX_SOURCES = 64


def default_sources(cameras: int) -> list[dict]:
    return [{"layout": "single", "cells": [{"camera": c, "zoom": 1.0, "x": 0.5, "y": 0.5}], "on": True}
            for c in range(cameras)]


def _number(value, low: float, high: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"bad {what}")
    return round(min(high, max(low, float(value))), 3)


def checked_sources(raw, cameras: int) -> list[dict]:
    """The sources, validated (see above): one per camera first, in order,
    then split screens. None: the cameras' own. Raises ValueError."""
    if raw is None:
        return default_sources(cameras)
    if not isinstance(raw, list) or len(raw) < cameras or len(raw) > MAX_SOURCES:
        raise ValueError("bad video sources")
    out = []
    for i, src in enumerate(raw):
        if not isinstance(src, dict):
            raise ValueError("bad video source")
        layout = src.get("layout")
        cells = src.get("cells")
        if layout not in LAYOUTS or (layout == "single") != (i < cameras):
            raise ValueError("bad video source layout")
        if not isinstance(cells, list) or len(cells) != len(LAYOUTS[layout]):
            raise ValueError("a split screen needs a camera for each part")
        checked = []
        for cell in cells:
            if not isinstance(cell, dict):
                raise ValueError("bad split screen part")
            cam = cell.get("camera")
            if isinstance(cam, bool) or not isinstance(cam, int) or not 0 <= cam < cameras or (i < cameras and cam != i):
                raise ValueError("bad source camera")
            checked.append({"camera": cam, "zoom": _number(cell.get("zoom", 1.0), 1.0, MAX_ZOOM, "zoom"),
                            "x": _number(cell.get("x", 0.5), 0.0, 1.0, "pan"),
                            "y": _number(cell.get("y", 0.5), 0.0, 1.0, "pan")})
        out.append({"layout": layout, "cells": checked, "on": src.get("on") is not False})
    return out


def take_key(cam: Camera) -> str:
    """The take a camera of the song belongs to (its filename): an instrument."""
    return cam.label.split("|", 1)[0]


def source_take(src: dict, cams: list[Camera]) -> str | None:
    """The take a source shows, or None for a split screen across takes."""
    keys = {take_key(cams[cell["camera"]]) for cell in src["cells"]}
    return keys.pop() if len(keys) == 1 else None


# --- the settings the timeline is made from ---
#
# Besides its sources, shares and cuts, the plan keeps what the cuts were
# made from (auto_timeline), each a list of [start, end, ...] in song time:
#   "every": the pace, s between cuts, unless a section says otherwise;
#   "paces": [start, end, every]: a section with its own pace;
#   "unusable": [start, end, camera]: a camera's footage not to cut to there
#       (out of focus, blocked, someone in the way);
#   "features": [start, end, {"take": filename} | {"source": index}]: a part
#       that goes to one instrument (cutting between its sources) or to one
#       source, whatever else is going on.

DEFAULT_EVERY = 2.0
MIN_EVERY, MAX_EVERY = 1.0, 600.0
MAX_RANGES = 500
MIN_GAP = 0.5  # s: section edges closer than this are taken as one


def _span(item, what: str) -> tuple[float, float]:
    a, b = _number(item[0], 0.0, 1e6, what), _number(item[1], 0.0, 1e6, what)
    if b - a < 0.1:
        raise ValueError(f"a {what} needs an end after its start")
    return a, b


def checked_settings(plan: dict, cams: list[Camera], sources: list[dict]) -> dict:
    """The plan's pace, paces, unusable stretches and features (see above),
    validated, missing ones empty. Raises ValueError."""
    takes = {take_key(c) for c in cams}

    def items(key: str) -> list:
        raw = plan.get(key) or []
        if not isinstance(raw, list) or len(raw) > MAX_RANGES or not all(
                isinstance(item, list) and len(item) == 3 for item in raw):
            raise ValueError(f"bad {key}")
        return raw

    unusable = []
    for item in items("unusable"):
        cam = item[2]
        if isinstance(cam, bool) or not isinstance(cam, int) or not 0 <= cam < len(cams):
            raise ValueError("bad unusable camera")
        unusable.append([*_span(item, "unusable stretch"), cam])
    paces = [[*_span(item, "pace section"), _number(item[2], MIN_EVERY, MAX_EVERY, "pace")] for item in items("paces")]
    features = []
    for item in items("features"):
        target = item[2]
        if isinstance(target, dict) and set(target) == {"source"}:
            s = target["source"]
            if isinstance(s, bool) or not isinstance(s, int) or not 0 <= s < len(sources):
                raise ValueError("a featured part's source isn't there any more")
            target = {"source": s}
        elif isinstance(target, dict) and set(target) == {"take"} and target["take"] in takes:
            target = {"take": target["take"]}
        else:
            raise ValueError("a featured part needs an instrument or a source")
        features.append([*_span(item, "featured part"), target])
    return {"every": _number(plan.get("every", DEFAULT_EVERY), MIN_EVERY, MAX_EVERY, "pace"),
            "paces": sorted(paces), "unusable": sorted(unusable, key=lambda r: (r[2], r[0])),
            "features": sorted(features, key=lambda r: r[0])}


def checked_song_plan(plan: dict, cams: list[Camera]) -> dict:
    """edit.checked_plan over the plan's sources, with them and the settings
    above in it. Raises ValueError."""
    sources = checked_sources(plan.get("sources"), len(cams))
    out = edit.checked_plan(plan, len(sources))
    if not any(src["on"] for src in sources):
        raise ValueError("use at least one video source")
    out["sources"] = sources
    out.update(checked_settings(plan, cams, sources))
    return out


def auto_timeline(plan: dict, cams: list[Camera], spans: list[tuple[float, float]], total: float) -> list[list]:
    """The cuts made from a checked plan's settings: the song split at every
    section's and featured part's edges, each piece into stretches of about
    its pace, each stretch to a source in use by its share of the time
    (smooth weighted round-robin: between the instruments first, never the
    same one twice running while another can be had, then between that
    one's sources). A stretch skips sources that are unusable in it or have
    no picture for it, unless none is left. In a featured part only its
    instrument's sources take turns; a featured source has it all."""
    sources, shares = plan["sources"], plan["shares"]
    on = [s for s, src in enumerate(sources) if src["on"]]
    rotation = [s for s in on if shares[s] > 0] or on
    takes = [source_take(src, cams) for src in sources]
    group = [takes[s] if src["layout"] == "single" else f"split {s}" for s, src in enumerate(sources)]
    weight = [shares[s] if shares[s] > 0 else 1.0 for s in range(len(sources))]
    bad: dict[int, list[tuple[float, float]]] = {}
    for a, b, cam in plan["unusable"]:
        bad.setdefault(cam, []).append((a, b))

    def usable(s: int, a: float, b: float) -> bool:
        for cell in sources[s]["cells"]:
            first, last = spans[cell["camera"]]
            if a < first - 0.25 or b > last + 0.25:
                return False
            if any(x < b and a < y for x, y in bad.get(cell["camera"], ())):
                return False
        return True

    credit: dict[str, float] = {}
    inner: dict[int, float] = {}
    last_group = None

    def pick(cands: list[int]) -> int:
        nonlocal last_group
        members: dict[str, list[int]] = {}
        for s in cands:
            members.setdefault(group[s], []).append(s)
        group_weight = {g: sum(weight[s] for s in ms) for g, ms in members.items()}
        for g, w in group_weight.items():
            credit[g] = credit.get(g, 0.0) + w
        choices = list(members)
        if len(choices) > 1 and last_group in choices:
            choices.remove(last_group)
        g = max(choices, key=lambda k: credit[k])
        credit[g] -= sum(group_weight.values())
        for s in members[g]:
            inner[s] = inner.get(s, 0.0) + weight[s]
        s = max(members[g], key=lambda k: inner[k])
        inner[s] -= group_weight[g]
        last_group = g
        return s

    edges = {p for a, b, *_ in plan["paces"] + plan["features"] for p in (a, b) if 0 < p < total}
    points = [0.0]
    for p in sorted(edges):
        if p - points[-1] >= MIN_GAP and total - p >= MIN_GAP:
            points.append(p)
    points.append(total)
    cuts: list[list] = []
    for a, b in zip(points, points[1:]):
        mid = (a + b) / 2
        feature = next((f[2] for f in reversed(plan["features"]) if f[0] <= mid < f[1]), None)
        pace = next((p[2] for p in reversed(plan["paces"]) if p[0] <= mid < p[1]), plan["every"])
        only = None
        cands = rotation
        if feature and "source" in feature and sources[feature["source"]]["on"]:
            only = feature["source"]
        elif feature and "take" in feature:
            cands = [s for s in on if takes[s] == feature["take"]] or rotation
        n = 1 if only is not None else max(1, round((b - a) / pace))
        for k in range(n):
            x, y = a + (b - a) * k / n, a + (b - a) * (k + 1) / n
            if only is not None:
                s = only
                last_group = group[s]
            else:
                s = pick([c for c in cands if usable(c, x, y)] or cands)
            if not cuts or cuts[-1][1] != s:
                cuts.append([round(x, 3), s])
    return cuts or [[0.0, rotation[0]]]


def source_title(src: dict, cams: list[Camera]) -> str:
    return " + ".join(cams[cell["camera"]].title for cell in src["cells"])


def cell_rects(layout: str, width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Each cell of a layout in pixels (x, y, w, h), on even numbers."""
    def even(v: float) -> int:
        return int(round(v / 2)) * 2
    return [(even(fx * width), even(fy * height), even((fx + fw) * width) - even(fx * width),
             even((fy + fh) * height) - even(fy * height)) for fx, fy, fw, fh in LAYOUTS[layout]]


def cell_filter(cell: dict, single: bool, w: int, h: int) -> str:
    """One camera's picture into a w x h cell: the crop its zoom and pan say,
    scaled to fill the cell (the whole picture, letterboxed, for a camera's
    own source at zoom 1)."""
    if single and cell["zoom"] <= 1.0:
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    aspect, zoom = w / h, cell["zoom"]
    return (f"crop=w='min(iw,ih*{aspect:.6f})/{zoom:.4f}':h='min(iw,ih*{aspect:.6f})/{aspect:.6f}/{zoom:.4f}':"
            f"x='(iw-ow)*{cell['x']:.4f}':y='(ih-oh)*{cell['y']:.4f}',scale={w}:{h},setsar=1")


def compose(chains: list[tuple[str, tuple[int, int, int, int]]], width: int, height: int, out: str) -> str:
    """A filter graph laying each (filter chain, cell rect) over black, as
    [out]: just the one chain when it fills the frame."""
    if len(chains) == 1 and chains[0][1] == (0, 0, width, height):
        return f"{chains[0][0]},format=yuv420p[{out}]"
    parts = [f"color=c=black:s={width}x{height}:r={edit.FPS}[b0]"]
    for i, (chain, (x, y, _w, _h)) in enumerate(chains):
        parts.append(f"{chain}[c{i}]")
        parts.append(f"[b{i}][c{i}]overlay={x}:{y}:eof_action=pass[b{i + 1}]")
    parts.append(f"[b{len(chains)}]format=yuv420p[{out}]")
    return ";".join(parts)


def take_cameras(vault: Vault, track: dict, trim_start: float) -> list[Camera]:
    """Every camera of `track`'s take (its "filename", "label" and
    "offset_seconds"), as Cameras whose file_time takes song time: song
    time T is the take's own time T + trim_start + offset_seconds."""
    filename, label = track["filename"], track.get("label") or ""
    at = trim_start + float(track.get("offset_seconds") or 0.0)  # take time at song time 0

    def placed(title: str, key: str, path: Path, zero: float, drift: float = 0.0) -> Camera:
        return Camera(f"{label} · {title}" if title else label, f"{filename}|{key}", path, "take",
                      file_zero_s=zero, drift=drift)

    legacy = vault.root / "completed_takes" / (Path(filename).stem + ".mp4")
    if legacy.is_file():
        return [placed("", "take", legacy, -at)]
    entry = find_take_entry(vault, filename) or {}
    info = entry.get("video") if isinstance(entry.get("video"), dict) else {}
    session = str(info.get("session") or "")
    data = vault.read_session_log(session) if session else None
    if not info or not data:
        return []
    directory = vault.session_dir(session)
    if "cameras" not in info and "start_s" not in info:
        src = entry.get("source") or {}
        if "start_frame" not in src:
            return []
        rate = int(src.get("sample_rate") or data.get("sample_rate") or 48000)
        base = (int(src["start_frame"]) - int(data.get("mix_start_frame") or 0)) / rate + at
        cams = []
        for cam in session_cameras(directory, data):
            if cam.kind == "muxed":
                cams.append(placed(cam.title, cam.label, cam.path, -(base + cam.shift_s)))
            else:
                cams.append(placed(cam.title, cam.label, cam.path, cam.file_zero_s - base, cam.drift))
        return cams
    cams = []
    for ref in camera_refs(info):
        name = str(ref.get("file") or "")
        if "/" in name or "\\" in name or name.startswith(".") or not (directory / name).is_file():
            continue
        cams.append(placed(str(ref.get("camera") or "camera"), name, directory / name,
                           -(float(ref.get("start_s") or 0.0) + at)))
    return cams


class Songs:
    def __init__(self, vault: Vault, library, log: Callable[[str], None], editor) -> None:
        self.vault = vault
        self.library = library
        self.log = log
        self.available = editor.available
        self.draws_text = editor.draws_text
        self._lock = threading.Lock()
        self._mixing: dict[str, dict] = {}     # song -> {"state", "error"?}
        self._rendering: dict[str, dict] = {}  # song -> {"state", "progress", "error"?}
        self._publishing: dict[str, dict] = {}
        self._previewing: dict[str, dict] = {}  # song -> {"done", "total"} while making them
        self._failed: set[Path] = set()  # preview copies ffmpeg couldn't make (not tried again till a restart)
        self._durations: dict[tuple, float] = {}  # (path, size, mtime) -> video length
        self._queue: list[str] = []
        self._wake = threading.Event()
        if self.available:
            threading.Thread(target=self._run, name="song-video", daemon=True).start()

    # --- where things are ---

    def dir(self, song: str) -> Path:
        return self.vault.root / SONGS_DIR / song_key(song)

    def rel(self, song: str, name: str) -> str:
        return f"{SONGS_DIR}/{song_key(song)}/{name}"

    def state(self, song: str) -> dict | None:
        try:
            data = json.loads((self.dir(song) / STATE_FILE).read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("song") == song else None

    def working_title(self, song: str) -> str:
        return working_titles(self.vault.root).get(song, "")

    # --- 1. the audio ---

    def prepare(self, song: str, tracks: list[dict], trim_start: float, trim_end: float) -> dict:
        """Mix the song's audio (no backing) in the background; status() says when it's ready."""
        if not song:
            raise EditError("Which song?")
        if trim_start < 0 or trim_end < 0:
            raise EditError("Trim amounts can't be negative.")
        with self._lock:
            if self._mixing.get(song, {}).get("state") == "mixing":
                return dict(self._mixing[song])
            self._mixing[song] = {"state": "mixing"}
        threading.Thread(target=self._prepare, args=(song, tracks, trim_start, trim_end),
                         name="song-audio", daemon=True).start()
        return {"state": "mixing"}

    def _prepare(self, song: str, tracks: list[dict], trim_start: float, trim_end: float) -> None:
        try:
            audio, used, notes = self.library.takes_mix(tracks, trim_start, trim_end)
            directory = self.dir(song)
            directory.mkdir(parents=True, exist_ok=True)
            raw = directory / ".raw.flac"
            _encode(audio, raw, ["-c:a", "flac"])
            try:
                level = normalize(raw, directory / AUDIO_FLAC)
            finally:
                raw.unlink(missing_ok=True)
            result = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(directory / AUDIO_FLAC), "-c:a", "aac",
                                     "-b:a", "256k", str(directory / AUDIO_M4A)], capture_output=True, text=True)
            if result.returncode != 0:
                raise EditError(f"Couldn't encode the song's audio: {(result.stderr or '').strip()[-200:]}")
            for track in used:
                entry = find_take_entry(self.vault, track["filename"]) or {}
                session = str(entry.get("session_dir") or "")
                data = (self.vault.read_session_log(session) or {}) if session else {}
                track["session"] = session
                track["musician"] = str(data.get("musician") or "")
            previous = self.state(song) or {}
            state = {
                "song": song, "tracks": used, "trim_start_seconds": trim_start, "trim_end_seconds": trim_end,
                "duration": len(audio) / SAMPLE_RATE, "notes": notes, "loudness": level,
                "made_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            (directory / STATE_FILE).write_text(json.dumps(state, indent=2))
            # A video plan for other cameras (the takes changed) no longer fits.
            if [t["filename"] for t in previous.get("tracks") or []] != [t["filename"] for t in used]:
                (directory / PLAN_FILE).unlink(missing_ok=True)
            self.log(f"Mixed {song!r}'s audio for its video: {len(used)} take(s), {state['duration']:.0f}s, "
                     f"{level['before']} -> {level['after']} LUFS ({level['gain_db']:+} dB)"
                     + (f" ({'; '.join(notes)})" if notes else ""))
            status = {"state": "done"}
        except Exception as e:  # noqa: BLE001 — shown on the page
            self.log(f"Mixing {song!r}'s audio failed: {e}")
            status = {"state": "failed", "error": str(e) if isinstance(e, EditError) else f"{type(e).__name__}: {e}"}
        with self._lock:
            self._mixing[song] = status

    def prepare_status(self, song: str) -> dict:
        with self._lock:
            status = dict(self._mixing.get(song) or {})
        return status or {"state": "done" if self.state(song) else "none"}

    def credits(self, song: str) -> dict:
        """{"artists": [name, ...], "by_artist": [[name, [instrument, ...]], ...], "text"}."""
        by: dict[str, list[str]] = {}
        for t in (self.state(song) or {}).get("tracks") or []:
            name = t.get("musician") or "Unknown"
            if t.get("label") and t["label"] not in by.setdefault(name, []):
                by[name].append(t["label"])
        names = [n for n in by if n != "Unknown"] or list(by)
        return {"artists": names, "by_artist": [[n, by[n]] for n in by], "text": artists_text(names)}

    def instruments_text(self, song: str) -> str:
        """The instruments the song's takes were played on, by their full
        names (each take's session's), for the credits."""
        names: list[str] = []
        for t in (self.state(song) or {}).get("tracks") or []:
            name = t.get("instrument") or t.get("label") or ""
            if not t.get("instrument") and t.get("filename"):
                entry = find_take_entry(self.vault, t["filename"]) or {}
                data = self.vault.read_session_log(entry.get("session_dir") or "") or {} if entry else {}
                name = data.get("instrument") or name
            if name and name not in names:
                names.append(name)
        return artists_text(names)

    # --- 2. the video mix ---

    def cameras(self, song: str) -> list[Camera]:
        """Every camera of every take in the song's audio, placed on the
        song's timeline (see the module docstring), as Cameras whose
        file_time takes song time."""
        state = self.state(song)
        if state is None:
            return []
        out: list[Camera] = []
        for track in state["tracks"]:
            out += self._take_cameras(track, float(state.get("trim_start_seconds") or 0.0))
        return out

    def _take_cameras(self, track: dict, trim_start: float) -> list[Camera]:
        return take_cameras(self.vault, track, trim_start)

    # --- the video mixer's preview: one video, stitched from small copies ---
    #
    # Each source the timeline uses gets a small copy on the song's own
    # clock (copy time = song time: black where it has no picture, drift
    # taken out, zoomed and split as the source says), every one encoded
    # alike with a keyframe every PREVIEW_GRID s and no B-frames. A timeline
    # whose cuts fall on that grid is then just those copies' pieces joined
    # without re-encoding (the concat demuxer's inpoint/outpoint), plus the
    # song's audio: a couple of seconds for a whole song. Nothing is made
    # until the page asks for a preview (Make preview), so turning sources
    # off and framing them first costs nothing; copies are kept (by what
    # they show) for PREVIEW_DAYS after they were last used.

    def _camera_span(self, cam: Camera) -> tuple[float, float]:
        """(first, last) song time with picture from `cam`."""
        return cam.file_zero_s, cam.file_zero_s + self._duration(cam.path) * (1.0 + cam.drift)

    def _duration(self, path: Path) -> float:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in self._durations:
            from .cameras import duration
            self._durations[key] = duration(path)
        return self._durations[key]

    def _source_span(self, src: dict, cams: list[Camera]) -> tuple[float, float]:
        spans = [self._camera_span(cams[cell["camera"]]) for cell in src["cells"]]
        return min(a for a, _b in spans), max(b for _a, b in spans)

    def _copy_path(self, song: str, src: dict, cams: list[Camera], total: float) -> Path:
        parts = []
        for cell in src["cells"]:
            cam = cams[cell["camera"]]
            st = cam.path.stat()
            parts.append([str(cam.path), st.st_size, st.st_mtime_ns, round(cam.file_zero_s, 4), cam.drift, cell])
        key = hashlib.sha256(json.dumps([PREVIEW_VERSION, src["layout"], parts, round(total, 3)],
                                        sort_keys=True).encode()).hexdigest()[:20]
        return self.dir(song) / PREVIEW_DIR / f"{key}.mp4"

    def preview_status(self, song: str) -> dict:
        with self._lock:
            status = dict(self._previewing.get(song) or {})
        return {"state": "making", **status} if status else {"state": "idle"}

    def ensure_previews(self, song: str, plan: list[tuple[dict, Path]]) -> None:
        """Make the copies of these (source, copy) that are missing, in the background."""
        plan = [item for item in plan if not item[1].is_file() and item[1] not in self._failed]
        if not plan:
            return
        with self._lock:
            if song in self._previewing:
                return
            self._previewing[song] = {"done": 0, "total": len(plan)}
        threading.Thread(target=self._make_previews, args=(song, plan), name="song-previews", daemon=True).start()

    def _make_previews(self, song: str, plan: list) -> None:
        directory = self.dir(song) / PREVIEW_DIR
        directory.mkdir(parents=True, exist_ok=True)
        stale = time.time() - PREVIEW_DAYS * 86400
        for old in directory.glob("*.mp4"):
            if not old.name.startswith("cut-") and old.stat().st_mtime < stale:
                old.unlink(missing_ok=True)  # not used in a preview for a while
        cams = self.cameras(song)
        total = float((self.state(song) or {}).get("duration") or 0.0)
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        started = time.monotonic()
        width, height = PREVIEW_SIZE

        def make(item) -> None:
            src, copy = item
            cmd = [*nice, "ffmpeg", "-v", "error", "-y"]
            chains = []
            for k, (cell, rect) in enumerate(zip(src["cells"], cell_rects(src["layout"], width, height))):
                cam = cams[cell["camera"]]
                start = max(0.0, cam.file_time(0.0))  # in its file, where the song starts (or its own start)
                lead = max(0.0, cam.file_zero_s)       # song time before it has picture
                cmd += ["-ss", f"{start:.6f}", "-i", str(cam.path)]
                chains.append((f"[{k}:v:0]{cell_filter(cell, src['layout'] == 'single', rect[2], rect[3])},"
                               f"setpts=(PTS-STARTPTS)*{1.0 + cam.drift:.9f},fps={edit.FPS},"
                               f"tpad=start_duration={lead:.6f}:start_mode=add:stop_duration={total + 5:.3f}:"
                               "stop_mode=add:color=black", rect))
            tmp = copy.with_name(f".partial-{copy.name}")
            result = subprocess.run(
                [*cmd, "-filter_complex", compose(chains, width, height, "v"), "-map", "[v]", "-an",
                 "-t", f"{total:.6f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
                 "-profile:v", "main", "-bf", "0", "-g", str(round(edit.FPS * PREVIEW_GRID)),
                 "-keyint_min", str(round(edit.FPS * PREVIEW_GRID)), "-sc_threshold", "0",
                 "-force_key_frames", f"expr:gte(t,n_forced*{PREVIEW_GRID})", "-video_track_timescale", "90000",
                 "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
            if result.returncode == 0 and tmp.exists():
                tmp.replace(copy)
            else:
                tmp.unlink(missing_ok=True)
                with self._lock:
                    self._failed.add(copy)
                self.log(f"Couldn't make {song!r}'s preview copy of {source_title(src, cams)}: "
                         f"{(result.stderr or '').strip()[-200:]}")
            with self._lock:
                self._previewing[song]["done"] += 1

        try:
            with ThreadPoolExecutor(PREVIEW_WORKERS) as pool:
                list(pool.map(make, plan))
            self.log(f"Made {song!r}'s {len(plan)} preview copies in {time.monotonic() - started:.0f}s")
        finally:
            with self._lock:
                self._previewing.pop(song, None)

    def _stretches(self, plan: dict, cams: list[Camera], total: float, snap: float) -> list[list]:
        """[start, end, source] of the plan's timeline, cut times snapped to
        `snap` s: a stretch whose source has no picture shows another that
        does (the sources in use, most screen time first), as the render does."""
        sources = plan["sources"]
        spans = [self._source_span(src, cams) for src in sources]
        fallback = sorted((s for s, src in enumerate(sources) if src["on"]), key=lambda s: -plan["shares"][s])
        bounds = [min(total, round(t / snap) * snap) for t, _s in plan["cuts"]] + [total]
        out: list[list] = []
        for (start, end), (_t, chosen) in zip(zip(bounds, bounds[1:]), plan["cuts"]):
            if end <= start:
                continue
            candidates = ([chosen] if sources[chosen]["on"] else []) + [s for s in fallback if s != chosen]
            source = next((s for s in candidates if spans[s][0] <= start < spans[s][1]),
                          candidates[0] if candidates else chosen)
            if out and out[-1][2] == source and abs(out[-1][1] - start) < 1e-9:
                out[-1][1] = end
            else:
                out.append([start, end, source])
        return out

    def _missing(self, song: str, plan: list[tuple[dict, Path]], cams: list[Camera]) -> dict | None:
        """None if every (source, copy) is made, else {"state": "making",
        "done", "total"} having started on them. Raises ValueError if one
        couldn't be made."""
        missing = [(src, copy) for src, copy in plan if not copy.is_file()]
        if not missing:
            return None
        failed = [src for src, copy in missing if copy in self._failed]
        if len(failed) == len(missing):
            raise ValueError(f"couldn't make a preview copy of {source_title(failed[0], cams)} (see the vault's log)")
        self.ensure_previews(song, missing)
        status = self.preview_status(song)
        return status if status["state"] == "making" else {"state": "making", "done": 0, "total": len(missing)}

    def camera_spans(self, song: str) -> list[tuple[float, float]]:
        """(first, last) song time with picture, for each camera."""
        return [self._camera_span(cam) for cam in self.cameras(song)]

    def camera_copies(self, song: str) -> dict:
        """Each camera's whole picture as a small copy on the song's clock,
        to watch while choosing footage: {"state": "done", "urls": [vault
        path or None, ...]} (None: ffmpeg couldn't make it), or {"state":
        "making", ...} while they're being made."""
        state = self.state(song)
        if state is None:
            raise ValueError("mix the song's audio first")
        cams = self.cameras(song)
        plan = [(src, self._copy_path(song, src, cams, float(state["duration"]))) for src in default_sources(len(cams))]
        if any(copy not in self._failed for _src, copy in plan):
            making = self._missing(song, [item for item in plan if item[1] not in self._failed], cams)
            if making:
                return making
        urls = []
        for _src, copy in plan:
            if copy.is_file():
                copy.touch()
                urls.append(self.rel(song, f"{PREVIEW_DIR}/{copy.name}"))
            else:
                urls.append(None)
        return {"state": "done", "urls": urls}

    def build_preview(self, song: str, body: dict) -> dict:
        """The timeline as one preview video: {"url"} (made in a couple of
        seconds, or reused if it's been made already), or {"state":
        "making", ...} while the copies of its sources are being made. Cut
        times are taken to the nearest PREVIEW_GRID s. Saves the plan for
        next time, without rendering it."""
        state = self.state(song)
        if state is None:
            raise ValueError("mix the song's audio first")
        cams = self.cameras(song)
        plan = checked_song_plan({**body, "audio": "processed"}, cams)
        self._save_plan(song, plan)
        grid = PREVIEW_GRID
        total = math.floor(float(state["duration"]) / grid) * grid
        pieces = self._stretches(plan, cams, total, grid)
        copies = {s: self._copy_path(song, plan["sources"][s], cams, float(state["duration"])) for _a, _b, s in pieces}
        making = self._missing(song, [(plan["sources"][s], copy) for s, copy in copies.items()], cams)
        if making:
            return making
        for copy in copies.values():
            copy.touch()
        key = hashlib.sha256(json.dumps([[a, b, copies[s].name] for a, b, s in pieces]).encode()).hexdigest()[:16]
        directory = self.dir(song) / PREVIEW_DIR
        out = directory / f"cut-{key}.mp4"
        if not out.is_file():
            listing = directory / f".cut-{key}.txt"
            listing.write_text("".join(f"file '{copies[s].name}'\ninpoint {a:.3f}\noutpoint {b:.3f}\n"
                                       for a, b, s in pieces))
            tmp = directory / f".partial-cut-{key}.mp4"
            try:
                result = subprocess.run(
                    ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listing.name,
                     "-i", str(self.dir(song) / AUDIO_M4A), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                     "-t", f"{total:.3f}", "-movflags", "+faststart", tmp.name],
                    cwd=directory, capture_output=True, text=True)
            finally:
                listing.unlink(missing_ok=True)
            if result.returncode != 0 or not tmp.exists():
                tmp.unlink(missing_ok=True)
                raise ValueError(f"couldn't make the preview: {(result.stderr or '').strip()[-300:]}")
            tmp.replace(out)
            # Keep only the latest few.
            for old in sorted(directory.glob("cut-*.mp4"), key=lambda p: p.stat().st_mtime)[:-PREVIEW_KEEP]:
                old.unlink(missing_ok=True)
        else:
            out.touch()
        return {"state": "done", "url": self.rel(song, f"{PREVIEW_DIR}/{out.name}")}

    def frame(self, song: str, camera: int, t: float | None) -> bytes:
        """A JPEG of one camera at song time `t` (or the middle of its
        picture, if it has none then), for framing a source."""
        cams = self.cameras(song)
        if not 0 <= camera < len(cams):
            raise ValueError("no such camera")
        cam = cams[camera]
        first, last = self._camera_span(cam)
        total = float((self.state(song) or {}).get("duration") or 0.0)
        if t is None or not first <= t < last - 0.5:
            t = (max(first, 0.0) + min(last, total or last)) / 2
        seek = min(max(0.0, cam.file_time(t)), max(0.0, self._duration(cam.path) - 0.5))
        result = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{seek:.3f}", "-i", str(cam.path), "-frames:v", "1",
                                 "-vf", "scale=640:-2", "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                                capture_output=True)
        if result.returncode != 0 or not result.stdout:
            raise ValueError(f"couldn't get a picture from {cam.title}: "
                             f"{(result.stderr or b'').decode(errors='replace').strip()[-200:]}")
        return result.stdout

    def fill(self, song: str, body: dict) -> dict:
        """Make the timeline from the plan's settings (auto_timeline) and
        save it all: {"duration", "cuts"}."""
        state = self.state(song)
        if state is None:
            raise ValueError("mix the song's audio first")
        cams = self.cameras(song)
        plan = checked_song_plan({**body, "cuts": [[0.0, 0]], "audio": "processed"}, cams)
        total = float(state["duration"])
        plan["cuts"] = auto_timeline(plan, cams, self.camera_spans(song), total)
        self._save_plan(song, plan)
        return {"duration": total, "cuts": plan["cuts"]}

    def save(self, song: str, body: dict) -> dict:
        """Save the plan as it stands (a stretch switched by hand, a source
        framed), without rendering it."""
        if self.state(song) is None:
            raise ValueError("mix the song's audio first")
        self._save_plan(song, checked_song_plan({**body, "audio": "processed"}, self.cameras(song)))
        return {"state": "saved"}

    def _save_plan(self, song: str, plan: dict) -> None:
        path = self.dir(song) / PLAN_FILE
        tmp = path.with_name(PLAN_FILE + ".tmp")
        tmp.write_text(json.dumps(plan, indent=2))
        os.replace(tmp, path)

    def plan(self, song: str) -> dict | None:
        try:
            return json.loads((self.dir(song) / PLAN_FILE).read_text())
        except (OSError, ValueError):
            return None

    def render_status(self, song: str) -> dict:
        with self._lock:
            status = dict(self._rendering.get(song) or {})
        return status or {"state": "done" if (self.dir(song) / VIDEO_FILE).is_file() else "none"}

    def save_and_render(self, song: str, plan: dict) -> dict:
        if self.state(song) is None:
            raise ValueError("mix the song's audio first")
        self._save_plan(song, checked_song_plan(plan, self.cameras(song)))
        if not self.available:
            raise ValueError("this vault can't render (it needs ffmpeg with libx264)")
        with self._lock:
            if self._rendering.get(song, {}).get("state") not in ("queued", "rendering"):
                self._rendering[song] = {"state": "queued"}
                self._queue.append(song)
        self._wake.set()
        return self.render_status(song)

    def _run(self) -> None:
        while True:
            self._wake.wait()
            with self._lock:
                song = self._queue.pop(0) if self._queue else None
                if not self._queue:
                    self._wake.clear()
            if song is None:
                continue
            try:
                self._render(song, on_progress=lambda f, s=song: self._set_rendering(s, state="rendering", progress=f))
                with self._lock:
                    self._rendering.pop(song, None)
            except Exception as e:  # noqa: BLE001
                self.log(f"Rendering {song!r}'s video failed: {e}")
                with self._lock:
                    self._rendering[song] = {"state": "failed", "error": str(e)}

    def _set_rendering(self, song: str, **status) -> None:
        with self._lock:
            self._rendering[song] = status

    def _render(self, song: str, on_progress: Callable[[float], None], for_youtube: bool = False) -> Path:
        """The plan rendered as edit.py renders a session's: each stretch
        from its source (or, where it has no picture, the source in use
        with the most screen time that does; black if none), frame-exact,
        joined, with the song's audio. For YouTube, the logo and footer
        drawn in."""
        directory = self.dir(song)
        state = self.state(song)
        if state is None:
            raise RuntimeError("the song's audio isn't mixed")
        cams = self.cameras(song)
        if not cams:
            raise RuntimeError("none of this song's takes has video")
        plan = checked_song_plan(json.loads((directory / PLAN_FILE).read_text()), cams)
        sources = plan["sources"]
        info = [edit.probe(c.path) for c in cams]
        width, height = max(((w, h) for _d, w, h in info), key=lambda wh: wh[0] * wh[1])
        total = math.floor(float(state["duration"]) * edit.FPS) / edit.FPS
        fallback = sorted((s for s, src in enumerate(sources) if src["on"]), key=lambda s: -plan["shares"][s])
        bounds = [min(total, round(t * edit.FPS) / edit.FPS) for t, _s in plan["cuts"]] + [total]
        stretches: list[list] = []
        for (start, end), (_t, source) in zip(zip(bounds, bounds[1:]), plan["cuts"]):
            if end <= start:
                continue
            if stretches and stretches[-1][2] == source and abs(stretches[-1][1] - start) < 1e-9:
                stretches[-1][1] = end
            else:
                stretches.append([start, end, source])

        def seeks(source: int, start: float) -> list[float]:
            return [cams[cell["camera"]].file_time(start) for cell in sources[source]["cells"]]

        def starts_with_picture(source: int, start: float) -> bool:
            return any(0 <= seek < info[cell["camera"]][0]
                       for seek, cell in zip(seeks(source, start), sources[source]["cells"]))

        work = directory / (".work-youtube" if for_youtube else ".work")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        entries = None
        if for_youtube and self.draws_text:
            from . import credits, streaming
            title = self.working_title(song) or song
            block = credits.lines(self.credits(song)["text"], title, credits.album_in_vault(self.vault.root, song),
                                  self.instruments_text(song))
            entries = [(a, b, block) for a, b in credits.windows(
                0.0, total, streaming.load(self.vault.root)[0]["credits_seconds"])]
        logo = edit.LOGO if for_youtube and edit.LOGO.is_file() else None
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        output = YOUTUBE_VIDEO if for_youtube else VIDEO_FILE
        started = time.monotonic()
        self.log(f"Rendering {song!r}'s {'YouTube ' if for_youtube else ''}video: {len(stretches)} stretches, "
                 f"{sum(1 for s in sources if s['on'])} sources, {total:.0f}s")
        try:
            names = []
            for i, (start, end, chosen) in enumerate(stretches):
                on_progress(round(start / total, 3) if total else 0)
                frames = round((end - start) * edit.FPS)
                part = work / f"part{i:05d}.mp4"

                def encode(source: int | None) -> bool:
                    title = source_title(sources[source], cams) if source is not None else ""
                    overlay = (credits.filters(entries, start, end, width, height, work, f"t{i:05d}")
                               if entries is not None else "")
                    return self._encode_source(nice, sources[source] if source is not None else None, cams, info,
                                               start, frames, width, height, part, overlay, work, logo)

                candidates = ([chosen] if sources[chosen]["on"] else []) + [s for s in fallback if s != chosen]
                if not any(starts_with_picture(s, start) and encode(s) for s in candidates):
                    # Nothing has picture as it starts: the chosen source,
                    # black until it does (or all black).
                    if not (sources[chosen]["on"] and encode(chosen)) and not encode(None):
                        raise RuntimeError(f"couldn't make {start:.1f}-{end:.1f}s")
                names.append(part.name)
            (work / "parts.txt").write_text("".join(f"file '{n}'\n" for n in names))
            on_progress(1.0)
            out = directory / (output + ".partial.mp4")
            result = subprocess.run(
                [*nice, "ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "parts.txt",
                 "-i", str(directory / AUDIO_M4A), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "copy",
                 "-t", f"{total:.6f}", "-movflags", "+faststart", str(out)],
                cwd=work, capture_output=True, text=True)
            if result.returncode != 0 or not out.exists():
                out.unlink(missing_ok=True)
                raise RuntimeError(f"joining failed: {(result.stderr or '').strip()[-300:]}")
            os.replace(out, directory / output)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self.log(f"Rendered {song!r}'s {'YouTube ' if for_youtube else ''}video "
                 f"({total:.0f}s in {time.monotonic() - started:.0f}s)")
        return directory / output

    @staticmethod
    def _encode_source(nice: list[str], src: dict | None, cams: list[Camera], info: list, start: float, frames: int,
                       width: int, height: int, out: Path, overlay: str, work: Path, logo: Path | None) -> bool:
        """Exactly `frames` frames of a source from song time `start` (each
        cell from its camera, frame-accurate, black before the camera starts
        and its last frame held once it stops; a cell whose camera has no
        picture in the stretch stays black), with `overlay` (the footer) and
        `logo` on top. `src` None: black. False if none of its cameras has
        picture in the stretch, or ffmpeg failed."""
        length = frames / edit.FPS
        cmd = [*nice, "ffmpeg", "-v", "error", "-y"]
        chains = []
        if src is not None:
            for cell, rect in zip(src["cells"], cell_rects(src["layout"], width, height)):
                cam = cams[cell["camera"]]
                seek = cam.file_time(start)
                if not (seek < info[cell["camera"]][0] and seek + length > 0):
                    continue
                lead = max(0.0, -seek)
                cmd += ["-ss", f"{max(0.0, seek):.6f}", "-i", str(cam.path)]
                chains.append((f"[{len(chains)}:v:0]fps={edit.FPS},"
                               f"{cell_filter(cell, src['layout'] == 'single', rect[2], rect[3])},"
                               + (f"tpad=start_duration={lead:.6f}:start_mode=add:color=black," if lead else "")
                               + "tpad=stop_mode=clone:stop_duration=3600", rect))
            if not chains:
                return False
        graph = compose(chains, width, height, "base") + f";[base]{overlay or 'null'}[v]"
        if logo is not None:
            cmd += ["-i", str(logo)]
            graph += ";" + edit.watermark_filter(width, height, logo_input=len(chains))
            label = "[out]"
        else:
            label = "[v]"
        cmd += ["-filter_complex", graph, "-map", label, "-frames:v", str(frames),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-video_track_timescale", "90000", "-an", str(out)]
        result = subprocess.run(cmd, capture_output=True, cwd=work)
        return result.returncode == 0 and out.exists() and out.stat().st_size > 0

    # --- 3. export ---

    def _require_title(self, song: str) -> str:
        title = self.working_title(song)
        if not title:
            raise ValueError("give the song a working title first")
        return title

    def download(self, song: str, kind: str) -> dict:
        """The MP3 or the video, tagged with the working title and the
        artists, ready to download: {"url", "filename"}."""
        title = self._require_title(song)
        artists = self.credits(song)["text"]
        directory = self.dir(song)
        tags = ["-metadata", f"title={title}", "-metadata", f"artist={artists}"]
        if kind == "mp3":
            src = directory / AUDIO_FLAC
            if not src.is_file():
                raise ValueError("mix the song's audio first")
            final_dir = self.vault.root / "final_mixes"
            final_dir.mkdir(parents=True, exist_ok=True)
            out = final_dir / f"{song_key(song)}.mp3"
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-c:a", "libmp3lame", "-q:a", "2",
                   "-id3v2_version", "3", *tags]
            rel = f"final_mixes/{out.name}"
        elif kind == "video":
            src = directory / VIDEO_FILE
            if not src.is_file():
                raise ValueError("render the video first")
            out = directory / DOWNLOAD_VIDEO
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0", "-c", "copy", *tags,
                   "-movflags", "+faststart"]
            rel = self.rel(song, DOWNLOAD_VIDEO)
        else:
            raise ValueError("mp3 or video")
        tmp = out.with_name(f".partial-{out.name}")
        result = subprocess.run([*cmd, "-f", "mp3" if kind == "mp3" else "mp4", str(tmp)], capture_output=True, text=True)
        if result.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise ValueError(f"couldn't make it: {(result.stderr or '').strip()[-300:]}")
        tmp.replace(out)
        name = sanitize_filename(f"{title} - {artists}" if artists else title) or "song"
        return {"url": rel, "filename": f"{name}.{'mp3' if kind == 'mp3' else 'mp4'}"}

    def youtube_defaults(self, song: str) -> dict:
        """What the upload's called and says, filled in: the working title,
        and takeloom's description template (as a session's) for the
        song's latest take's session, the artists as its {musician}, with
        a credits line for who played what."""
        creds = youtube.credentials() or {}
        credits = self.credits(song)
        tracks = (self.state(song) or {}).get("tracks") or []
        sessions = sorted({t.get("session") for t in tracks if t.get("session")})
        data = dict(self.vault.read_session_log(sessions[-1]) or {}) if sessions else {}
        data.update(musician=credits["text"], instrument=", ".join(dict.fromkeys(t.get("label") or "" for t in tracks)),
                    project=data.get("project", ""))
        template = creds.get("description_template") or ""
        description = youtube.render_template(template, data) if template else ""
        played = "\n".join(f"{name}: {', '.join(labels)}" for name, labels in credits["by_artist"])
        if played:
            description = (description + "\n\n" if description else "") + "Played by\n" + played
        published = self.publish_status(song)
        return {
            "connected": bool(creds), "title": self.working_title(song), "description": description.strip(),
            "privacy": published.get("asked_privacy") or creds.get("visibility") or "unlisted", "status": published,
        }

    def publish_status(self, song: str) -> dict:
        with self._lock:
            status = dict(self._publishing.get(song) or {})
        if status:
            return status
        try:
            return {"state": "done", **json.loads((self.dir(song) / YOUTUBE_RESULT).read_text())}
        except (OSError, ValueError):
            return {"state": "none"}

    def publish(self, song: str, description: str, privacy: str) -> dict:
        creds = youtube.credentials()
        if creds is None:
            raise ValueError("no YouTube account: connect one in takeloom (video-ui › Settings › Streaming)")
        title = self._require_title(song)
        if not (self.dir(song) / VIDEO_FILE).is_file():
            raise ValueError("render the video first")
        if privacy not in youtube.PRIVACY:
            raise ValueError("pick public, unlisted or private")
        with self._lock:
            if self._publishing.get(song, {}).get("state") in ("preparing", "uploading"):
                return dict(self._publishing[song])
            self._publishing[song] = {"state": "preparing", "progress": 0.0}
        threading.Thread(target=self._publish, args=(song, title, description, privacy, creds),
                         name="song-youtube", daemon=True).start()
        return self.publish_status(song)

    def _publish(self, song: str, title: str, description: str, privacy: str, creds: dict) -> None:
        def progress(fraction: float, state: str = "uploading") -> None:
            with self._lock:
                self._publishing[song] = {"state": state, "progress": round(fraction, 3)}
        self.log(f"Publishing {song!r} to YouTube ({privacy}): {title!r}")
        directory = self.dir(song)
        try:
            video = directory / VIDEO_FILE
            if self.available and (edit.LOGO.is_file() or self.draws_text):
                video = self._render(song, lambda f: progress(f, "preparing"), for_youtube=True)
            progress(0.0)
            result = youtube.upload(video, title, description, privacy, creds, progress)
        except Exception as e:  # noqa: BLE001
            self.log(f"Publishing {song!r} to YouTube failed: {e}")
            with self._lock:
                self._publishing[song] = {"state": "failed", "error": str(e)}
            return
        finally:
            (directory / YOUTUBE_VIDEO).unlink(missing_ok=True)
        record = {
            "video_id": result.get("id", ""), "url": f"https://youtu.be/{result.get('id', '')}", "title": title,
            "privacy": (result.get("status") or {}).get("privacyStatus", privacy), "asked_privacy": privacy,
            "published_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        (directory / YOUTUBE_RESULT).write_text(json.dumps(record, indent=2))
        self.log(f"Published {song!r} to YouTube: {record['url']} ({record['privacy']})")
        with self._lock:
            self._publishing.pop(song, None)
