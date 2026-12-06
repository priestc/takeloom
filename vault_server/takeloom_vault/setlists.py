"""The setlists: made and edited here, on the vault's Setlists page, and
nowhere else.

A setlist is projects/<name>.json in the vault (takeloom's project.py
Setlist: {"tracks": [TrackEntry dicts], "shuffle_minutes"}), its backing
tracks in backing_tracks/. A recording node never changes one: it pulls
them (takeloom's vault.py pull_setlists, the vault's copy always winning),
and a session on it plays Up next, made here from the instrument's
requested takes and overflow setlist (completed.py's session_entries). So
nothing on this page depends on which nodes are connected.

What's added to one:
- a file uploaded from the browser, into backing_tracks/ (a lossless one
  as an .mp3, like takeloom's project.py add_backing_track);
- a YouTube video, downloaded here with yt-dlp in the background (a job,
  polled: takeloom's youtube.py makes the same file);
- an inspiration-server song: just its entry (completed.py's
  inspiration_entry). The node downloads its audio as a session opens.
- a song set: inspiration-server songs, one drawn each time it comes up.

The inspiration server is searched from here, with the address and key a
node left (inspiration.py).
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import BinaryIO, Callable

from . import inspiration
from .completed import (COPY_SETLISTS, OVERFLOW_FILE, REQUESTED_SONGS, EditError, inspiration_entry,
                        sanitize_filename)
from .store import Vault, _atomic_write

_LOSSLESS = (".wav", ".flac", ".aif", ".aiff")
_LAME_ARGS = ["-c:a", "libmp3lame", "-q:a", "2"]  # takeloom's audio/formats.py LAME_ARGS
_YT_PROGRESS_RE = re.compile(r"\[download\]\s+(\d{1,3}(?:\.\d+)?)%")
MAX_UPLOAD = 2 * 1024 ** 3


class Setlists:
    def __init__(self, vault: Vault, log: Callable[[str], None]) -> None:
        self.vault = vault
        self.log = log
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}  # YouTube downloads: id -> {"state", "percent", "message", "setlist"}

    # --- the files ---

    @property
    def _dir(self) -> Path:
        return self.vault.root / "projects"

    def _path(self, name: str) -> Path:
        if not name or name != Path(name).name or name.startswith("."):
            raise EditError(f"There's no setlist named {name!r}.")
        return self._dir / f"{name}.json"

    def names(self) -> list[str]:
        names = sorted((p.stem for p in self._dir.glob("*.json") if not p.name.startswith(".")),
                       key=str.lower) if self._dir.is_dir() else []
        return [n for n in names if n not in COPY_SETLISTS]

    def get(self, name: str) -> dict:
        if name in COPY_SETLISTS:
            raise EditError(f"{name!r} is made for each session; it isn't edited here.")
        try:
            data = json.loads(self._path(name).read_text())
        except FileNotFoundError:
            raise EditError(f"There's no setlist named {name!r}.") from None
        except (OSError, ValueError) as e:
            raise EditError(f"Couldn't read the setlist {name!r}: {e}") from e
        if not isinstance(data, dict):
            data = {}
        data["tracks"] = [t for t in data.get("tracks") or [] if isinstance(t, dict) and t.get("name")]
        return data

    def save(self, name: str, data: dict) -> dict:
        """The whole setlist, as the page edited it."""
        if not isinstance(data, dict) or not isinstance(data.get("tracks"), list):
            raise EditError("A setlist is {\"tracks\": [...]}.")
        tracks = []
        for t in data["tracks"]:
            if not isinstance(t, dict) or not str(t.get("name") or "").strip():
                raise EditError("Every song in a setlist needs a name.")
            t = dict(t)
            t.pop("preferred_takes", None)  # a song's takes are the vault's song_takes.json's
            t.pop("origin_setlist", None)
            tracks.append(t)
        out: dict = {"tracks": tracks}
        for key in ("backup_server",):
            if data.get(key):
                out[key] = data[key]
        minutes = int(data.get("shuffle_minutes") or 0)
        if minutes > 0:
            out["shuffle_minutes"] = minutes
        with self._lock:
            path = self._path(name)
            if name in COPY_SETLISTS or not path.exists():
                raise EditError(f"There's no setlist named {name!r}.")
            _atomic_write(path, json.dumps(out, indent=2).encode())
        return out

    def create(self, name: str) -> str:
        safe = sanitize_filename(name.strip())
        if not safe:
            raise EditError("Give the setlist a name.")
        if safe in COPY_SETLISTS:
            raise EditError(f"{safe!r} is the name of the setlist made for each session.")
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            path = self._path(safe)
            if path.exists():
                raise EditError(f"There's already a setlist named {safe!r}.")
            _atomic_write(path, json.dumps({"tracks": []}, indent=2).encode())
        return safe

    def rename(self, name: str, new_name: str) -> str:
        safe = sanitize_filename(new_name.strip())
        if not safe:
            raise EditError("Give the setlist a name.")
        if safe in COPY_SETLISTS:
            raise EditError(f"{safe!r} is the name of the setlist made for each session.")
        with self._lock:
            old, new = self._path(name), self._path(safe)
            if not old.exists():
                raise EditError(f"There's no setlist named {name!r}.")
            if new.exists() and safe != name:
                raise EditError(f"There's already a setlist named {safe!r}.")
            old.replace(new)
            self._repoint_overflow(name, safe)
        return safe

    def delete(self, name: str) -> None:
        with self._lock:
            path = self._path(name)
            if name in COPY_SETLISTS or not path.exists():
                raise EditError(f"There's no setlist named {name!r}.")
            path.unlink()
            self._repoint_overflow(name, "")

    def _repoint_overflow(self, old: str, new: str) -> None:
        """Instruments whose overflow setlist was `old` now play `new`
        ("": none)."""
        path = self.vault.root / OVERFLOW_FILE
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or old not in data.values():
            return
        data = {k: (new if v == old else v) for k, v in data.items()}
        _atomic_write(path, json.dumps({k: v for k, v in data.items() if v}, indent=2, sort_keys=True).encode())

    def file_requested_song(self, track: dict, song: str) -> None:
        """A take requested of an inspiration-server song that's in no
        setlist: it goes in REQUESTED_SONGS, where its takes are filed
        (takeloom's processing/splicer.py looks for it there)."""
        with self._lock:
            for n in self.names():
                if any(t.get("name") == song for t in self.get(n)["tracks"]):
                    return
            if not self._path(REQUESTED_SONGS).exists():
                self.create(REQUESTED_SONGS)
            self._append(REQUESTED_SONGS, inspiration_entry(track, song))

    def _append(self, name: str, entry: dict) -> dict:
        with self._lock:
            data = self.get(name)
            data["tracks"].append(entry)
            self.save(name, data)
        return entry

    # --- adding ---

    def add_upload(self, name: str, filename: str, body: BinaryIO, length: int, track_name: str = "") -> dict:
        """A file from the browser, into backing_tracks/ (its name made
        unique: they're shared by every setlist)."""
        self.get(name)  # it's there, before reading a big body
        if not 0 < length <= MAX_UPLOAD:
            raise EditError("A file of up to 2 GB is required.")
        source = Path(Path(filename).name or "upload")
        stem = f"{secrets.token_hex(4)}_{sanitize_filename(source.stem) or 'track'}"
        backing = self.vault.root / "backing_tracks"
        backing.mkdir(parents=True, exist_ok=True)
        tmp = backing / f".upload-{stem}{source.suffix.lower()}"
        try:
            with open(tmp, "wb") as out:
                left = length
                while left > 0:
                    chunk = body.read(min(1024 * 1024, left))
                    if not chunk:
                        raise EditError("The upload stopped before the whole file arrived.")
                    out.write(chunk)
                    left -= len(chunk)
            if source.suffix.lower() in _LOSSLESS:
                dest = backing / f"{stem}.mp3"
                _ffmpeg(["-i", str(tmp), "-map", "0:a:0", "-vn", *_LAME_ARGS], dest)
            else:
                dest = backing / f"{stem}{source.suffix.lower()}"
                tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        entry = {"name": track_name.strip() or source.stem, "backing_track": dest.name,
                 "duration_seconds": _duration(dest), "source": "upload"}
        return self._append(name, entry)

    def add_inspiration(self, name: str, track: dict) -> dict:
        """An inspiration-server song (a track dict, as the title search
        gives them). One already in the setlist isn't added again."""
        if not isinstance(track, dict) or not track.get("id"):
            raise EditError("Pick a song from the inspiration server's list.")
        with self._lock:
            data = self.get(name)
            for t in data["tracks"]:
                if t.get("inspiration_track_id") == track["id"]:
                    raise EditError(f"{t['name']!r} is already in {name!r}.")
            return self._append(name, inspiration_entry(track))

    def add_song_set(self, name: str, label: str, songs: list[dict], into: int | None = None) -> dict:
        """Inspiration-server songs as a song set: a new one called
        `label`, or added to the one at index `into`."""
        songs = [_song(s) for s in songs if isinstance(s, dict) and s.get("id")]
        if not songs:
            raise EditError("Tick at least one song.")
        with self._lock:
            data = self.get(name)
            if into is not None:
                if not 0 <= into < len(data["tracks"]) or not data["tracks"][into].get("is_inspiration_filter"):
                    raise EditError("That song set isn't in the setlist any more.")
                slot = data["tracks"][into]
                have = {s.get("id") for s in slot.get("song_set") or []}
                slot["song_set"] = list(slot.get("song_set") or []) + [s for s in songs if s["id"] not in have]
                slot["duration_seconds"] = _average(slot["song_set"])
                self.save(name, data)
                return slot
            label = label.strip()
            if not label:
                raise EditError("Give the new song set a name.")
            slot = {"name": label, "backing_track": "", "is_inspiration_filter": True,
                    "song_set": songs, "duration_seconds": _average(songs), "depth": 1}
            return self._append(name, slot)

    def add_youtube(self, name: str, url: str) -> str:
        """Start downloading a YouTube video here; returns a job id
        (youtube_status)."""
        self.get(name)
        url = url.strip()
        if not re.search(r"(youtube\.com/|youtu\.be/)", url, re.I):
            raise EditError("That isn't a YouTube URL.")
        if shutil.which("yt-dlp") is None:
            raise EditError("yt-dlp isn't installed on the vault.")
        job = secrets.token_hex(6)
        with self._lock:
            self._jobs[job] = {"state": "downloading", "percent": None, "message": "Starting…",
                               "setlist": name, "started": time.time()}
        threading.Thread(target=self._youtube, args=(job, name, url), daemon=True, name=f"yt-{job}").start()
        return job

    def youtube_status(self, job: str) -> dict:
        with self._lock:
            status = self._jobs.get(job)
            if status is None:
                raise EditError("No such download.")
            return dict(status)

    def _youtube(self, job: str, name: str, url: str) -> None:
        def update(**kw) -> None:
            with self._lock:
                self._jobs[job].update(kw)
        try:
            info = subprocess.run(["yt-dlp", "-j", "--no-playlist", url], capture_output=True, text=True, timeout=120)
            if info.returncode != 0:
                raise EditError(f"Couldn't read the video's details: {info.stderr.strip()[-300:] or 'yt-dlp failed'}")
            meta = json.loads(info.stdout)
            title = meta.get("title") or meta.get("id") or "Untitled"
            stem = f"{sanitize_filename(title) or 'track'}_{meta.get('id') or 'unknown'}"
            backing = self.vault.root / "backing_tracks"
            backing.mkdir(parents=True, exist_ok=True)
            dest = backing / f"{stem}.mp4"
            if not dest.exists():
                update(message=f"Downloading “{title}”…")
                proc = subprocess.Popen(
                    ["yt-dlp", "--no-playlist", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "--newline",
                     "--progress", "-o", str(backing / f".yt-{stem}.%(ext)s"), url],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
                last = ""
                assert proc.stdout is not None
                for line in proc.stdout:
                    last = line.strip() or last
                    if m := _YT_PROGRESS_RE.search(line):
                        update(percent=float(m.group(1)))
                proc.wait()
                part = backing / f".yt-{stem}.mp4"
                if proc.returncode != 0 or not part.exists():
                    for leftover in backing.glob(f".yt-{stem}.*"):
                        leftover.unlink(missing_ok=True)
                    raise EditError(f"The download failed: {last or 'yt-dlp failed'}")
                part.replace(dest)
            entry = {"name": title, "backing_track": dest.name,
                     "duration_seconds": float(meta.get("duration") or 0) or _duration(dest), "source": "youtube"}
            self._append(name, entry)
            self.log(f"Setlist {name!r}: added YouTube video {title!r}")
            update(state="done", percent=100.0, message=f"Added “{title}”.")
        except Exception as e:  # noqa: BLE001 — reported to the page
            update(state="failed", message=str(e))
            self.log(f"Setlist {name!r}: YouTube download of {url} failed: {e}")

    # --- the inspiration server ---

    def search_artists(self, q: str) -> list[str]:
        return _suggest("artists", {"q": q.strip(), "limit": 12}) if q.strip() else []

    def search_titles(self, q: str, artist: str = "") -> list[dict]:
        if not q.strip():
            return []
        params = {"q": q.strip(), "limit": 15}
        if artist.strip():
            params["artist"] = artist.strip()
        return [t for t in _suggest("titles", params) if isinstance(t, dict) and t.get("id")]

    def search_filter(self, criteria: dict, all_matches: bool) -> list[dict]:
        criteria = {k: v for k, v in (criteria or {}).items()
                    if k in ("artist", "genre", "year_min", "year_max", "duration_min", "duration_max") and v not in ("", None)}
        if not criteria:
            raise EditError("Fill in at least one field.")
        server, key = _server()
        body: dict = {"filters": [criteria]}
        if all_matches:
            body["all"] = True
        req = urllib.request.Request(f"{server}/library/api/tracks/", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return [t for t in json.loads(resp.read()).get("tracks") or [] if isinstance(t, dict) and t.get("id")]
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise EditError(f"Couldn't search the inspiration server at {server}/library/api/tracks/: {e}") from e


def _server() -> tuple[str, str]:
    settings = inspiration.load()
    if not settings["server"] or not settings["api_key"]:
        raise EditError("The vault doesn't know the inspiration server yet: a node that has it set "
                        "(Studio Setup) sends it as a session opens.")
    return settings["server"].rstrip("/"), settings["api_key"]


def _suggest(kind: str, params: dict) -> list:
    """An autocomplete list; [] on any failure (it runs as someone types)."""
    try:
        server, key = _server()
    except EditError:
        return []
    req = urllib.request.Request(f"{server}/library/api/autocomplete/{kind}/?{urllib.parse.urlencode(params)}",
                                 headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read()).get("suggestions") or []
    except (urllib.error.URLError, OSError, ValueError):
        return []


def _song(s: dict) -> dict:
    return {k: s.get(k) for k in ("id", "artist", "title", "year", "format", "duration") if s.get(k) is not None}


def _average(songs: list[dict]) -> float:
    d = [float(s["duration"]) for s in songs if s.get("duration")]
    return sum(d) / len(d) if d else 0.0


def _ffmpeg(args: list[str], dest: Path) -> None:
    tmp = dest.with_name(f".partial-{dest.name}")
    result = subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(tmp)], capture_output=True)
    if result.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise EditError(f"Couldn't encode {dest.name}: {result.stderr.decode(errors='replace').strip()[-200:]}")
    tmp.replace(dest)


def _duration(path: Path) -> float:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                             "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0
