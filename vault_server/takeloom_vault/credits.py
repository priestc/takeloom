"""The on-screen credits: the block of text in the lower left, the way a
music video's were on MTV.

    Chris Priest                     the musician (the song's artists, on
    "Kisses Don't Lie"               a song's video), the song's title (its
    Album2                           working title, if it has one), the
    Ibanez SDGR fretless             album, and the instrument's full name

The album is the setlist the song is filed in (Album1, Album2, …); the
setlists a node makes for itself (Up next, Requested takes, Requested
songs) are never named. Lines with nothing to say are left out.

It's up for the first `seconds` of each song, and again for its last
`seconds` (when it's known where it ends), fading in and out; 0 keeps it
up for as long as a song plays. Nothing's shown between songs.

Drawn in three places, all looking the same:
  * the live stream (live_stream.py): with Pillow onto each frame
    (Overlay), as the node says a song has started (its "playback");
  * a session's edit as it's published to YouTube (edit.py), and
  * a song's video, exported for YouTube (song_video.py): ffmpeg's
    drawtext (filters), at times worked out from the session log or the
    song's length.
Only ever on YouTube: the videos kept in the vault are clean.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

GENERATED_SETLISTS = {"Up next", "Requested takes", "Requested songs"}
DEFAULT_SECONDS = 10.0
FADE_S = 0.6
# Sizes as fractions of the picture's height.
BIG = 0.044      # musician, title
SMALL = 0.034    # album, instrument
LEADING = 1.28
LEFT = 0.045     # of the width
BOTTOM = 0.075
SHADOW = 0.0025

_BOLD = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
         "/Library/Fonts/Arial Bold.ttf")
_REGULAR = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf")


def _font(paths) -> str | None:
    return next((p for p in paths if Path(p).exists()), None)


def lines(musician: str, title: str, album: str, instrument: str) -> list[tuple[str, bool]]:
    """[(text, bold)], top to bottom, the empty ones left out."""
    out = [(musician, True), (f"“{title}”" if title else "", True),
           (album if album not in GENERATED_SETLISTS else "", False), (instrument, False)]
    return [(t.strip(), b) for t, b in out if t and t.strip()]


def album_in_log(song: str, data: dict) -> str:
    """The setlist `song` is filed in, from a session log: its entry's
    origin in an Up next session's snapshot, else the session's setlist."""
    for entry in data.get("setlist_snapshot") or []:
        if isinstance(entry, dict) and entry.get("name") == song and entry.get("origin_setlist"):
            return str(entry["origin_setlist"])
    project = str(data.get("project") or "")
    return "" if project in GENERATED_SETLISTS else project


def album_in_vault(root: Path, song: str) -> str:
    """The first setlist in the vault with `song` in it (not a generated one)."""
    for path in sorted((Path(root) / "projects").glob("*.json")):
        if path.stem in GENERATED_SETLISTS:
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        tracks = data.get("tracks") if isinstance(data, dict) else None
        if isinstance(tracks, list) and any(isinstance(t, dict) and t.get("name") == song for t in tracks):
            return path.stem
    return ""


def windows(start: float, end: float | None, seconds: float) -> list[tuple[float, float]]:
    """When the credits are up for a song playing from `start` to `end`
    (None: not known)."""
    if seconds <= 0:
        return [(start, end if end is not None else math.inf)]
    if end is None:
        return [(start, start + seconds)]
    if end - start <= 2 * seconds + 2 * FADE_S:
        return [(start, end)]
    return [(start, start + seconds), (end - seconds, end)]


def alpha(t: float, a: float, b: float) -> float:
    if not a <= t <= b:
        return 0.0
    return max(0.0, min(1.0, (t - a) / FADE_S, (b - t) / FADE_S if b != math.inf else 1.0))


def session_blocks(data: dict, titles: dict[str, str], seconds: float) -> list[tuple[float, float, list]]:
    """(from, until, lines) on the session's timeline (the mix's, as
    footer.py's): each play of each song, from its start (record_start or
    back_to_start) to where it ended (song_end: then it's up at the end
    too; skipped or interrupted: only at the start)."""
    rate = data.get("sample_rate") or 48000
    mix_start = data.get("mix_start_frame") or 0
    musician = str(data.get("musician") or "")
    out: list[tuple[float, float, list]] = []
    current: tuple[str, float, str] | None = None  # song, start, instrument

    def close(stopped: float | None, finished: bool) -> None:
        """The current play ends at `stopped` (None: the session's end);
        `finished`: it played to the song's end, so it's up then too."""
        nonlocal current
        if current is None:
            return
        song, start, instrument = current
        block = lines(musician, titles.get(song) or song, album_in_log(song, data), instrument)
        for a, b in windows(start, stopped if finished else None, seconds):
            b = min(b, stopped) if stopped is not None else b
            if b > a:
                out.append((a, b, block))
        current = None

    for e in data.get("events") or []:
        kind, song, frame = e.get("event_type"), e.get("track_name"), e.get("frame")
        if frame is None:
            continue
        t = max(0.0, (frame - mix_start) / rate)
        if kind in ("record_start", "back_to_start") and song:
            close(t, False)
            current = (song, t, str(e.get("instrument") or data.get("instrument") or ""))
        elif kind == "song_end":
            close(t, True)
        elif kind in ("track_skipped", "track_loaded", "session_end"):
            close(t, False)
    close(None, False)
    return out


def _escape(path: str) -> str:
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def filters(blocks: list[tuple[float, float, list]], start: float, end: float, height: int,
            work: Path, tag: str) -> str:
    """drawtext filters for the stretch [start, end) of a video `height`
    px high: each block that's up in it, timed from the stretch's own
    start. Texts go through files (textfile, no expansion), so nothing in a
    title can upset the filter; paths are relative to `work`, ffmpeg's
    working dir. "" if none is up."""
    bold, regular = _font(_BOLD), _font(_REGULAR)
    parts = []
    for j, (a, b, block) in enumerate(blocks):
        lo, hi = max(a, start), min(b, end)
        if hi <= lo or not block:
            continue
        sizes = [round(height * (BIG if is_bold else SMALL)) for _t, is_bold in block]
        y = height * (1 - BOTTOM)
        tops = []
        for size in reversed(sizes):
            y -= size * LEADING
            tops.append(y)
        tops.reverse()
        a_rel, b_rel = a - start, (b - start) if b != math.inf else 1e9
        fade = (f"alpha='max(0,min(1,min((t-({a_rel:.3f}))/{FADE_S},(({b_rel:.3f})-t)/{FADE_S})))'")
        shadow = max(1, round(height * SHADOW))
        for k, ((text, is_bold), size, top) in enumerate(zip(block, sizes, tops)):
            name = f"{tag}_c{j}_{k}.txt"
            (work / name).write_text(text)
            font = bold if is_bold else regular
            font_opt = f"fontfile='{_escape(font)}'" if font else "font=Sans"
            parts.append(
                f"drawtext={font_opt}:textfile={name}:expansion=none:fontsize={size}:fontcolor=white:"
                f"shadowcolor=black@0.75:shadowx={shadow}:shadowy={shadow}:x=w*{LEFT}:y={top:.1f}:{fade}:"
                f"enable='between(t,{lo - start:.3f},{hi - start:.3f})'"
            )
    return ",".join(parts)


class Overlay:
    """The credits on the live stream: drawn with Pillow onto frames as
    they go out (live_stream.py), the block rendered once per song and
    size."""

    def __init__(self) -> None:
        self._block: list | None = None
        self._windows: list[tuple[float, float]] = []
        self._cache: tuple | None = None  # (block, size) -> RGBA image

    def set(self, block: list | None, windows_: list[tuple[float, float]]) -> None:
        self._block, self._windows = block, windows_

    def alpha_at(self, t: float) -> float:
        return max((alpha(t, a, b) for a, b in self._windows), default=0.0) if self._block else 0.0

    def _image(self, width: int, height: int):
        key = (tuple(self._block or ()), width, height)
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw, sdraw = ImageDraw.Draw(img), ImageDraw.Draw(shadow)
        sizes = [round(height * (BIG if b else SMALL)) for _t, b in self._block]
        y = height * (1 - BOTTOM)
        tops = []
        for size in reversed(sizes):
            y -= size * LEADING
            tops.append(y)
        tops.reverse()
        off = max(1, round(height * SHADOW))
        for (text, is_bold), size, top in zip(self._block, sizes, tops):
            path = _font(_BOLD if is_bold else _REGULAR)
            try:
                font = ImageFont.truetype(path, size) if path else ImageFont.load_default()
            except OSError:
                font = ImageFont.load_default()
            x = width * LEFT
            sdraw.text((x + off, top + off), text, font=font, fill=(0, 0, 0, 190))
            draw.text((x, top), text, font=font, fill=(255, 255, 255, 255))
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(1, off)))
        shadow.alpha_composite(img)
        self._cache = (key, shadow)
        return shadow

    def draw(self, base, t: float):
        """`base` (a PIL RGB image) with the credits on it at song time `t`,
        or None if they aren't up."""
        a = self.alpha_at(t)
        if a <= 0.0:
            return None
        layer = self._image(*base.size)
        if a < 1.0:
            layer = layer.copy()
            layer.putalpha(layer.getchannel("A").point(lambda v: round(v * a)))
        out = base.convert("RGBA")
        out.alpha_composite(layer)
        return out.convert("RGB")
