"""Insets on the live stream: while a song plays, the other instruments'
takes of it (what the node is playing along with) are each shown in a
box of their own over the camera's picture, in time with the music.

The boxes are the Streaming page's (streaming.py's "insets": fractions
of the picture), reread when they're saved, so they can be moved while
streaming. A box with an instrument shows only that label's take; the
others take whichever takes are left, in the order the node lists them.

The node says what it's playing (live_stream.py's "playback" message):
the song, each other take with where it sits against the song (its
"offset_s": the take's own time at song time 0), and where in the song
it is at a moment on the vault's clock. Each take's video is that of the
camera it was recorded on (the program camera when it started, as the
take's video page shows), found by song_video.take_cameras: song time
to a time in the camera's file.

What the stream shows of the program camera was captured
`video_latency` ago (and the node's sound is held back to match), so a
frame put on the stream now gets each take as it was at the song time
of that moment. Each take's camera file is decoded from there by an
ffmpeg of its own (rawvideo at the box's size, 30 fps), read only as
fast as the stream needs it; a jump in the song (back to the start,
another song) starts it again from the new place.

Each camera can be zoomed into: a rectangle drawn over it on its
Each camera is framed per session (framing.py): a box shows as much of
the camera's rectangle as fits its shape, around its center point.

The composite is drawn on the program camera's JPEG (Pillow) just
before it's written to the stream's ffmpeg: a frame with no insets to
show goes through untouched.
"""

from __future__ import annotations

import io
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from . import framing, streaming

FPS = 30
_BEHIND_S = 0.4      # a decoder this far behind where it should be starts again there
_AHEAD_S = 0.5       # ... or this far ahead
_STARTING_S = 3.0    # ... or, before its first frame, this far behind
_LEAD_S = 0.3        # a decoder starts this far ahead of where it's wanted
_BORDER = 2          # px, white, round each box
_RELOAD_S = 1.0


def available() -> bool:
    try:
        import PIL.Image  # noqa: F401
    except ImportError:
        return False
    return True


class _Decoder:
    """One camera file from `start_s` (file time) on, as rawvideo RGB
    frames of w×h at FPS: frame k is file time start_s + k / FPS."""

    def __init__(self, path: Path, start_s: float, w: int, h: int, zoom: str = "") -> None:
        self.start_s, self.w, self.h = start_s, w, h
        self._size = w * h * 3
        self._frames: queue.Queue = queue.Queue(maxsize=8)
        self._ended = threading.Event()
        crop = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
        self._proc = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, start_s):.3f}",
             "-i", str(path), "-an", "-vf", f"fps={FPS},{zoom}{crop},format=rgb24", "-f", "rawvideo", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.index = -1   # the frame in `current`
        self.current: bytes | None = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        out = self._proc.stdout
        try:
            while True:
                buf = bytearray()
                while len(buf) < self._size:
                    chunk = out.read(self._size - len(buf))
                    if not chunk:
                        return
                    buf += chunk
                self._frames.put(bytes(buf))  # blocks while the stream doesn't need more
        except (OSError, ValueError):
            pass
        finally:
            self._ended.set()

    def frame_at(self, file_t: float) -> bytes | None:
        """The frame for file time `file_t`, taking from the decoder
        without ever waiting long for it."""
        wanted = int((file_t - self.start_s) * FPS)
        while self.index < wanted:
            try:
                frame = self._frames.get(timeout=0.02 if self.current is None else 0.0)
            except queue.Empty:
                break
            self.current, self.index = frame, self.index + 1
        return self.current

    def behind_by(self, file_t: float) -> float:
        return file_t - (self.start_s + max(self.index, 0) / FPS)

    @property
    def ended(self) -> bool:
        return self._ended.is_set() and self._frames.empty()

    def stop(self) -> None:
        try:
            self._proc.kill()
        except OSError:
            pass
        try:  # unblock the reader
            while True:
                self._frames.get_nowait()
        except queue.Empty:
            pass
        try:
            self._proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


class _Take:
    """One take's video for a box: its Camera (song time -> file time)."""

    def __init__(self, label: str, camera) -> None:
        self.label = label
        self.camera = camera
        self.decoder: _Decoder | None = None
        self.end_s: float | None = None
        # The camera's framing in its session (framing.py): reread when it
        # changes, even mid-song.
        self._dir = camera.path.parent
        self._mtime = -1.0
        self._checked_at = 0.0
        self._framing: dict | None = None

    def _check_framing(self) -> None:
        now = time.monotonic()
        if now - self._checked_at < _RELOAD_S:
            return
        self._checked_at = now
        m = framing.mtime(self._dir)
        if m == self._mtime:
            return
        self._mtime = m
        f = framing.for_file(self._dir, self.camera.path.name)
        if f != self._framing:
            self._framing = f
            if self.decoder is not None:
                self.decoder.stop()
                self.decoder = None

    def frame(self, song_t: float, w: int, h: int) -> bytes | None:
        file_t = self.camera.file_time(song_t)
        if file_t < 0 or (self.end_s is not None and file_t > self.end_s):
            return None
        self._check_framing()
        d = self.decoder
        if d is not None and (d.w, d.h) != (w, h):
            d.stop()
            d = self.decoder = None
        if d is not None:
            lag = d.behind_by(file_t)
            starting = d.index < 0 and not d.ended  # ffmpeg still seeking: give it time
            if (lag > (_STARTING_S if starting else _BEHIND_S) or lag < -_AHEAD_S
                    or (d.ended and lag > 2.0 / FPS)):
                if d.ended and d.index >= 0:
                    self.end_s = d.start_s + d.index / FPS  # the end of the file: nothing more to show
                d.stop()
                d = self.decoder = None
                if self.end_s is not None and file_t > self.end_s:
                    return None
        if d is None:
            # From a little ahead: by then it's seeked and decoding.
            d = self.decoder = _Decoder(self.camera.path, file_t + _LEAD_S, w, h,
                                             framing.ffmpeg_filter(self._framing, w, h))
        return d.frame_at(file_t)

    def stop(self) -> None:
        if self.decoder is not None:
            self.decoder.stop()
            self.decoder = None


class Insets:
    def __init__(self, vault, log: Callable[[str], None]) -> None:
        self.vault = vault
        self._log = log
        self._lock = threading.Lock()
        self._settings, _ = streaming.load(vault.root)
        self._settings_mtime = streaming.mtime(vault.root)
        self._checked_at = 0.0
        self._playing = False
        self._position_s = 0.0
        self._at_ns = 0
        self._song: str | None = None
        self._takes_key: tuple = ()
        self._takes: list[_Take] = []
        self._loading = 0
        self._warned_pil = False
        available()  # Pillow's first import is slow: now, as the stream starts, not on its first frame

    # --- what the node plays ---

    def set_playback(self, msg: dict) -> None:
        takes = [t for t in msg.get("takes") or [] if isinstance(t, dict) and t.get("filename")]
        key = (msg.get("song"), tuple((str(t.get("label") or ""), str(t["filename"]),
                                       round(float(t.get("offset_s") or 0.0), 4)) for t in takes))
        with self._lock:
            self._playing = bool(msg.get("playing"))
            self._position_s = float(msg.get("position_s") or 0.0)
            self._at_ns = int(msg.get("at_ns") or time.monotonic_ns())
            changed = key != self._takes_key
            if changed:
                self._takes_key, self._song = key, msg.get("song")
                old, self._takes = self._takes, []
                self._loading += 1
                generation = self._loading
        if changed:
            for t in old:
                t.stop()
            if key[1]:
                # Finding each take's camera reads the session logs: not here.
                threading.Thread(target=self._find, args=(key, generation), daemon=True).start()

    def _find(self, key: tuple, generation: int) -> None:
        from .song_video import take_cameras
        from .takes import choose_camera, find_take_entry
        found = []
        for label, filename, offset in key[1]:
            try:
                cams = take_cameras(self.vault, {"filename": filename, "label": label, "offset_seconds": offset}, 0.0)
                if not cams:
                    continue
                entry = find_take_entry(self.vault, filename) or {}
                ref = choose_camera(entry["video"]) if isinstance(entry.get("video"), dict) else None
                cam = next((c for c in cams if ref and c.label.endswith("|" + str(ref.get("file")))), cams[0])
                found.append(_Take(label, cam))
            except Exception as e:  # noqa: BLE001 — that take just isn't shown
                self._log(f"Stream insets: no video for {filename}: {type(e).__name__}: {e}")
        with self._lock:
            if generation != self._loading:
                for t in found:
                    t.stop()
                return
            self._takes = found
        if key[1]:
            self._log(f"Stream insets for {key[0]!r}: {len(found)} of {len(key[1])} take(s) have video"
                      + (f" ({', '.join(t.label for t in found)})" if found else ""))

    def _song_time(self, at_ns: int) -> float | None:
        with self._lock:
            if not self._playing:
                return None
            return self._position_s + (at_ns - self._at_ns) / 1e9

    # --- the boxes ---

    def _boxes(self) -> list[dict]:
        now = time.monotonic()
        if now - self._checked_at > _RELOAD_S:
            self._checked_at = now
            m = streaming.mtime(self.vault.root)
            if m != self._settings_mtime:
                self._settings_mtime = m
                self._settings, _ = streaming.load(self.vault.root)
        s = self._settings
        return s.get("insets") or [] if s.get("insets_enabled", True) else []

    def _assign(self, boxes: list[dict], takes: list[_Take]) -> list[tuple[dict, _Take]]:
        left = list(takes)
        chosen: list[_Take | None] = []
        for box in boxes:
            want = box.get("instrument") or ""
            match = next((t for t in left if want and t.label == want), None)
            if match is not None:
                left.remove(match)
            chosen.append(match)
        out = []
        for box, take in zip(boxes, chosen):
            if take is None and not box.get("instrument") and left:
                take = left.pop(0)
            if take is not None:
                out.append((box, take))
        return out

    # --- drawing ---

    def song_time(self, latency_ns: int) -> float | None:
        """Where the song is in what's going on the stream now (captured
        `latency_ns` ago), or None if nothing's playing."""
        return self._song_time(time.monotonic_ns() - max(0, latency_ns))

    def wanted(self, song_t: float) -> list[tuple[dict, _Take]]:
        """The boxes with a take to show, if any."""
        boxes = self._boxes()
        if not boxes:
            return []
        with self._lock:
            takes = list(self._takes)
        return self._assign(boxes, takes)

    def paint(self, base, pairs: list[tuple[dict, _Take]], song_t: float) -> bool:
        """Draw `pairs` (wanted's) onto `base`, a PIL RGB image. Returns
        whether anything was drawn."""
        from PIL import Image, ImageDraw
        W, H = base.size
        border = _BORDER if self._settings.get("inset_border", True) else 0
        draw = ImageDraw.Draw(base)
        drawn = False
        for box, take in pairs:
            x, y = round(box["x"] * W), round(box["y"] * H)
            w, h = max(2, round(box["w"] * W) // 2 * 2), max(2, round(box["h"] * H) // 2 * 2)
            inner_w, inner_h = max(2, w - 2 * border), max(2, h - 2 * border)
            try:
                frame = take.frame(song_t, inner_w, inner_h)
            except Exception:  # noqa: BLE001
                frame = None
            if frame is None:
                continue
            if border:
                draw.rectangle([x, y, x + w - 1, y + h - 1], fill=(255, 255, 255))
            base.paste(Image.frombytes("RGB", (inner_w, inner_h), frame), (x + border, y + border))
            drawn = True
        return drawn

    def stop(self) -> None:
        with self._lock:
            takes, self._takes = self._takes, []
            self._loading += 1
        for t in takes:
            t.stop()
