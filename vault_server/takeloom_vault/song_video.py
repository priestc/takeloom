"""A song's finished video, made from its completed takes: the steps after
the Completed Takes mixer.

1. **Audio** (the mixer's "Video mix →"): the takes as mixed — each from its
   lossless original, through its instrument's compressor, trimmed — with
   the backing track left out for good (completed.py's takes_mix). Saved as
   songs/<song>/audio.flac (for export) and audio.m4a (the video's sound,
   and the video mixer's clock), with state.json: which takes, at what
   gain and offset, and who played them (each take's session's musician).
2. **Video mix** (/song/video): the session video mixer (web.py's
   _edit_editor; edit.py's plan, edit.json), with every camera of every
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
PREVIEW_VERSION = 2
PREVIEW_SIZE = (640, 360)
PREVIEW_GRID = 0.5   # s: a keyframe every this often; preview cuts land on it
PREVIEW_WORKERS = 3
PREVIEW_KEEP = 4     # stitched previews kept per song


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
            self.ensure_previews(song)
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
        filename, label = track["filename"], track.get("label") or ""
        at = trim_start + float(track.get("offset_seconds") or 0.0)  # take time at song time 0

        def placed(title: str, key: str, path: Path, zero: float, drift: float = 0.0) -> Camera:
            return Camera(f"{label} · {title}" if title else label, f"{filename}|{key}", path, "take",
                          file_zero_s=zero, drift=drift)

        legacy = self.vault.root / "completed_takes" / (Path(filename).stem + ".mp4")
        if legacy.is_file():
            return [placed("", "take", legacy, -at)]
        entry = find_take_entry(self.vault, filename) or {}
        info = entry.get("video") if isinstance(entry.get("video"), dict) else {}
        session = str(info.get("session") or "")
        data = self.vault.read_session_log(session) if session else None
        if not info or not data:
            return []
        directory = self.vault.session_dir(session)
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
            # The take's sound is the file's instrument track from
            # instrument_start_s (start_s is the mix track's, which sits a
            # little earlier): the picture follows the instrument.
            begins = ref.get("instrument_start_s", ref.get("start_s"))
            cams.append(placed(str(ref.get("camera") or "camera"), name, directory / name,
                               -(float(begins or 0.0) + at)))
        return cams

    # --- the video mixer's preview: one video, stitched from small copies ---
    #
    # Each camera gets a small copy on the song's own clock (copy time =
    # song time: black where the camera has no picture, its drift taken
    # out), every one encoded alike with a keyframe every PREVIEW_GRID s and
    # no B-frames. A timeline whose cuts fall on that grid is then just
    # those copies' pieces joined without re-encoding (the concat demuxer's
    # inpoint/outpoint), plus the song's audio: a couple of seconds for a
    # whole song, so the preview is rebuilt whenever the timeline changes
    # and the browser only ever plays one ordinary video.

    def _camera_span(self, cam: Camera) -> tuple[float, float]:
        """(first, last) song time with picture from `cam`."""
        st = cam.path.stat()
        key = (str(cam.path), st.st_size, st.st_mtime_ns)
        if key not in self._durations:
            from .cameras import duration
            self._durations[key] = duration(cam.path)
        first = cam.file_zero_s  # where its file's time 0 falls in the song
        return first, first + self._durations[key] * (1.0 + cam.drift)

    def _copies(self, song: str) -> list[tuple[Camera, Path, tuple[float, float]]]:
        total = float((self.state(song) or {}).get("duration") or 0.0)
        out = []
        for cam in self.cameras(song):
            st = cam.path.stat()
            key = hashlib.sha256(json.dumps([PREVIEW_VERSION, str(cam.path), st.st_size, st.st_mtime_ns,
                                             round(cam.file_zero_s, 4), cam.drift, round(total, 3)]).encode()).hexdigest()[:20]
            out.append((cam, self.dir(song) / PREVIEW_DIR / f"{key}.mp4", self._camera_span(cam)))
        return out

    def preview_status(self, song: str) -> dict:
        with self._lock:
            status = dict(self._previewing.get(song) or {})
        if status:
            return {"state": "making", **status}
        missing = sum(1 for _c, copy, _s in self._copies(song) if not copy.is_file())
        return {"state": "done" if not missing else "missing", "missing": missing}

    def ensure_previews(self, song: str) -> None:
        """Make any of the song's camera copies that are missing, in the background."""
        plan = [item for item in self._copies(song) if not item[1].is_file()]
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
        wanted = {copy.name for _c, copy, _s in self._copies(song)}
        for old in directory.glob("*.mp4"):
            if old.name not in wanted and not old.name.startswith("cut-"):
                old.unlink(missing_ok=True)  # cameras or placements the song no longer has
        total = float((self.state(song) or {}).get("duration") or 0.0)
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        started = time.monotonic()
        w, h = PREVIEW_SIZE

        def make(item) -> None:
            cam, copy, _span = item
            start = max(0.0, cam.file_time(0.0))  # in its file, where the song starts (or its own start)
            lead = max(0.0, cam.file_zero_s)       # song time before it has picture
            vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                  f"setpts=(PTS-STARTPTS)*{1.0 + cam.drift:.9f},fps={edit.FPS},"
                  f"tpad=start_duration={lead:.6f}:start_mode=add:stop_duration={total + 5:.3f}:stop_mode=add:color=black")
            tmp = copy.with_name(f".partial-{copy.name}")
            result = subprocess.run(
                [*nice, "ffmpeg", "-v", "error", "-y", "-ss", f"{start:.6f}", "-i", str(cam.path), "-an", "-vf", vf,
                 "-t", f"{total:.6f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
                 "-profile:v", "main", "-bf", "0", "-g", str(round(edit.FPS * PREVIEW_GRID)),
                 "-keyint_min", str(round(edit.FPS * PREVIEW_GRID)), "-sc_threshold", "0",
                 "-force_key_frames", f"expr:gte(t,n_forced*{PREVIEW_GRID})", "-video_track_timescale", "90000",
                 "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
            if result.returncode == 0 and tmp.exists():
                tmp.replace(copy)
            else:
                tmp.unlink(missing_ok=True)
                self.log(f"Couldn't make {song!r}'s preview copy of {cam.title}: {(result.stderr or '').strip()[-200:]}")
            with self._lock:
                self._previewing[song]["done"] += 1

        try:
            with ThreadPoolExecutor(PREVIEW_WORKERS) as pool:
                list(pool.map(make, plan))
            self.log(f"Made {song!r}'s {len(plan)} preview copies in {time.monotonic() - started:.0f}s")
        finally:
            with self._lock:
                self._previewing.pop(song, None)

    def build_preview(self, song: str, cuts: list, shares: list) -> dict:
        """The timeline as one preview video: {"url"} (made in a couple of
        seconds, or reused if it's been made already), or {"state":
        "making", ...} while the camera copies are still being made. Cut
        times are taken to the nearest PREVIEW_GRID s; a stretch whose
        camera has no picture shows another (most screen time first), as
        the render does."""
        state = self.state(song)
        if state is None:
            raise ValueError("mix the song's audio first")
        copies = self._copies(song)
        if any(not copy.is_file() for _c, copy, _s in copies):
            self.ensure_previews(song)
            return self.preview_status(song)
        plan = edit.checked_plan({"shares": shares, "cuts": cuts, "audio": "processed"}, len(copies))
        grid = PREVIEW_GRID
        total = math.floor(float(state["duration"]) / grid) * grid
        bounds = [min(total, round(t / grid) * grid) for t, _cam in plan["cuts"]] + [total]
        fallback = sorted(range(len(copies)), key=lambda c: -plan["shares"][c])
        pieces: list[list] = []
        for (start, end), (_t, cam) in zip(zip(bounds, bounds[1:]), plan["cuts"]):
            if end <= start:
                continue
            for candidate in [cam] + [c for c in fallback if c != cam]:
                first, last = copies[candidate][2]
                if first <= start < last:
                    cam = candidate
                    break
            if pieces and pieces[-1][2] == cam and abs(pieces[-1][1] - start) < 1e-9:
                pieces[-1][1] = end
            else:
                pieces.append([start, end, cam])
        key = hashlib.sha256(json.dumps([[a, b, copies[c][1].name] for a, b, c in pieces]).encode()).hexdigest()[:16]
        directory = self.dir(song) / PREVIEW_DIR
        out = directory / f"cut-{key}.mp4"
        if not out.is_file():
            listing = directory / f".cut-{key}.txt"
            listing.write_text("".join(f"file '{copies[c][1].name}'\ninpoint {a:.3f}\noutpoint {b:.3f}\n"
                                       for a, b, c in pieces))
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

    def fill(self, song: str, shares: list[float], every: float) -> dict:
        cams = self.cameras(song)
        shares = edit.checked_shares(shares, len(cams))
        total = float((self.state(song) or {}).get("duration") or 0.0)
        # Takes are the groups: cut between instruments, then between each one's angles.
        groups = [c.label.split("|", 1)[0] for c in cams]
        return {"duration": total, "cuts": edit.auto_cuts(total, shares, every, groups=groups)}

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
        plan = edit.checked_plan(plan, len(self.cameras(song)))
        path = self.dir(song) / PLAN_FILE
        tmp = path.with_name(PLAN_FILE + ".tmp")
        tmp.write_text(json.dumps(plan, indent=2))
        os.replace(tmp, path)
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
        from its camera (or, where it has no picture, the camera with the
        most screen time that does; black if none), frame-exact, joined,
        with the song's audio. For YouTube, the logo and footer drawn in."""
        directory = self.dir(song)
        state = self.state(song)
        if state is None:
            raise RuntimeError("the song's audio isn't mixed")
        cams = self.cameras(song)
        if not cams:
            raise RuntimeError("none of this song's takes has video")
        plan = edit.checked_plan(json.loads((directory / PLAN_FILE).read_text()), len(cams))
        info = [edit.probe(c.path) for c in cams]
        width, height = max(((w, h) for _d, w, h in info), key=lambda wh: wh[0] * wh[1])
        total = math.floor(float(state["duration"]) * edit.FPS) / edit.FPS
        fallback = sorted(range(len(cams)), key=lambda c: -plan["shares"][c])
        bounds = [min(total, round(t * edit.FPS) / edit.FPS) for t, _cam in plan["cuts"]] + [total]
        stretches: list[list] = []
        for (start, end), (_t, cam) in zip(zip(bounds, bounds[1:]), plan["cuts"]):
            if end <= start:
                continue
            if stretches and stretches[-1][2] == cam and abs(stretches[-1][1] - start) < 1e-9:
                stretches[-1][1] = end
            else:
                stretches.append([start, end, cam])

        work = directory / (".work-youtube" if for_youtube else ".work")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        entries = None
        if for_youtube and self.draws_text:
            title = self.working_title(song) or song
            entries = [[0.0, footer._text(title, self.credits(song)["text"])]]
        logo = edit.LOGO if for_youtube and edit.LOGO.is_file() else None
        nice = ["nice", "-n", "10"] if shutil.which("nice") else []
        output = YOUTUBE_VIDEO if for_youtube else VIDEO_FILE
        started = time.monotonic()
        self.log(f"Rendering {song!r}'s {'YouTube ' if for_youtube else ''}video: {len(stretches)} stretches, "
                 f"{len(cams)} cameras, {total:.0f}s")
        try:
            black = work / "black.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"color=black:s={width}x{height}:r={edit.FPS}", "-t", "1", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", str(black)], check=True, capture_output=True)
            names = []
            for i, (start, end, cam) in enumerate(stretches):
                on_progress(round(start / total, 3) if total else 0)
                frames = round((end - start) * edit.FPS)
                part = work / f"part{i:05d}.mp4"

                def overlay(title: str) -> str:
                    if entries is None:
                        return ""
                    return edit.footer_filters(entries, start, end, title, height, work, f"t{i:05d}")

                for candidate in [cam] + [c for c in fallback if c != cam]:
                    seek = cams[candidate].file_time(start)
                    if 0 <= seek < info[candidate][0] and edit.EditRenderer._encode_stretch(
                            nice, cams[candidate].path, seek, frames, width, height, part,
                            overlay(cams[candidate].title), work, logo):
                        break
                else:
                    seek = cams[cam].file_time(start)
                    if not (seek < 0 and seek + (end - start) > 0 and edit.EditRenderer._encode_stretch(
                            nice, cams[cam].path, seek, frames, width, height, part, overlay(cams[cam].title), work, logo)):
                        if not edit.EditRenderer._encode_stretch(nice, black, 0.0, frames, width, height, part,
                                                                 overlay(""), work, logo):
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
