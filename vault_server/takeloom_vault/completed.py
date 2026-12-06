"""The Completed Takes page's data: every completed take across the vault,
grouped by song — what takeloom's old Completed Takes tab showed (its
Backend.list_completed_takes), worked out here from the vault's own copies
of every setlist (projects/*.json: the songs) and every song's takes
(song_takes.json, apart from any setlist), which takeloom keeps synced.

Setlists are still takeloom's to write: the studio machine owns them and
uploads them on every sync. So a change made here — a song's preferred
take for an instrument, or its backing-track trim — is queued in
setlist_edits.json instead, and shown at once by applying the queue over
the vault's copies whenever the page is built (overlay). takeloom applies
each edit to its own setlists on its next sync (and before a session
opens), uploads them, then acknowledges the edit (POST /api/setlist-
edits/ack), which takes it off the queue: from then on the uploaded
setlists already say the same thing.

Song mixes (mixes/<song>.json) and exported mixes (final_mixes/<song>.mp3,
made on the export page: song_video.py) are this server's own now; takeloom
no longer writes either. So are songs'
working titles (working_titles.json, {song name: working title}): what a
song's called on YouTube — the title a session's upload is given, and the
name in the footer drawn over its video (footer.py, youtube.py) — while
the setlists keep the name it was recorded under.
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from . import compressor
from .store import SESSION_LOG, Vault, _atomic_write

EDITS_FILE = "setlist_edits.json"
WORKING_TITLES_FILE = "working_titles.json"
# Takes asked for from the mixer ("Request new take"): [{"song", "instrument",
# "requested_at"}]. One is open until a take of that song on that instrument
# reaches the vault after it was asked for; then it's dropped. A node starts
# a session on them with its "Requested takes" setlist, which it fills from
# requested_entries as the session opens (takeloom's backend.py).
REQUESTS_FILE = "requested_takes.json"
REQUESTED_SETLIST = "Requested takes"  # what a session on them used to play: a copy, like Up next
# Every session plays "Up next" (takeloom's project.py SESSION_SETLIST),
# made here as it opens (session_entries): the takes requested of the
# session's instrument, then its overflow setlist ({label: setlist} in
# OVERFLOW_FILE, set on the Setlists page). Each entry's origin_setlist is
# the setlist its takes are filed in; REQUESTED_SONGS for a song in none.
SESSION_SETLIST = "Up next"
REQUESTED_SONGS = "Requested songs"
OVERFLOW_FILE = "overflow_setlists.json"
# A MIDI keyboard's label. Its takes are filed under the synth voice they
# were played on (takeloom's processing/splicer.py), so it's never asked for
# a take or given an overflow setlist: its voices are (MIDI_VOICES, takeloom's
# audio/synth.py SYNTH_VOICES).
MIDI_LABEL = "midi-keyboard"
MIDI_VOICES = ("piano", "organ")
# Copies, remade every session: never where a song's takes are looked up.
COPY_SETLISTS = (SESSION_SETLIST, REQUESTED_SETLIST)
TAKE_AUDIO_EXTS = (".mp3", ".flac")
# Backing-track formats sent to the browser as they are; anything else (an
# .opus, say) is decoded to FLAC first.
_BROWSER_AUDIO = (".mp3", ".flac", ".wav", ".m4a")
_TAKE_RE = re.compile(r"^(?P<label>(?:(?! - ).)+) - take(?P<n>\d+)(?: \[(?P<tag>.*)\])?$")
_YOUTUBE_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{6,15})\]|_([A-Za-z0-9_-]{6,15})$")
_INSPIRATION_STEM_RE = re.compile(r"^inspiration_(\d+)$")
_UPLOAD_PREFIX_RE = re.compile(r"^([0-9a-f]{8})_")
SAMPLE_RATE = 48000
MAX_GAIN = 2.0
# takeloom/take_alignment.py (keep in step): a take cut already in line with
# its backing (its session log has "latency_frames") plays from its start;
# one from before that is lined up by skipping this much — every one was
# recorded on the Mac Mini, whose hand-tuned latency this was.
LEGACY_TAKE_LATENCY_MS = 60.7



# --- every song's takes (takeloom's song_takes.py: keep in step) ---
#
# A song's takes aren't its setlists': SONG_TAKES_FILE at the vault's root,
# kept by the nodes (merged at each sync), one take per instrument per song
# whatever setlist it was recorded from. Setlist files (and the old
# inspiration_takes.json) from before that still carry takes of their own:
# read in where nothing's been chosen since, as takeloom does.

SONG_TAKES_FILE = "song_takes.json"


def _song_key(name: str, backing_track: str) -> str:
    return f"{name}\n{backing_track}"


def _take_rank(take: dict) -> tuple:
    return (float(take.get("chosen_at") or 0.0), int(take.get("take_number") or 0))


def _offer_take(song: dict, label: str, take) -> None:
    if not isinstance(take, dict) or not take.get("filename"):
        return
    have = song["takes"].get(label)
    if have is not None and (have.get("filename") == take.get("filename") or _take_rank(have) >= _take_rank(take)):
        return
    removed = float(song["removed"].get(label) or 0.0)
    if removed and float(take.get("chosen_at") or 0.0) <= removed:
        return
    song["takes"][label] = dict(take)
    song["removed"].pop(label, None)


def _with_song_takes(root: Path, records: list[dict]) -> list[dict]:
    """`records` with each song's takes (SONG_TAKES_FILE's) as every
    record's preferred_takes, plus a record (project None) for each song
    with takes in no setlist."""
    try:
        data = json.loads((root / SONG_TAKES_FILE).read_text())
        songs = data.get("songs") if isinstance(data, dict) else None
        songs = json.loads(json.dumps(songs)) if isinstance(songs, dict) else {}
    except (OSError, ValueError):
        songs = {}
    for song in songs.values():
        song.setdefault("takes", {})
        song.setdefault("removed", {})
    keyed = []
    for r in records:
        entry = r["entry"]
        if entry.get("is_inspiration_filter"):
            keyed.append((r, None))
            continue
        key = _song_key(entry["name"], entry.get("backing_track") or "")
        song = songs.setdefault(key, {"name": entry["name"], "backing_track": entry.get("backing_track") or "",
                                      "takes": {}, "removed": {}})
        for field in ("source", "inspiration_track_id", "duration_seconds"):
            if entry.get(field) and not song.get(field):
                song[field] = entry[field]
        for label, take in (entry.get("preferred_takes") or {}).items():
            _offer_take(song, str(label), take)
        keyed.append((r, key))
    out, seen = [], set()
    for r, key in keyed:
        if key is not None:
            seen.add(key)
            r = {**r, "entry": {**r["entry"], "preferred_takes": dict(songs[key]["takes"])}}
        out.append(r)
    for key, song in songs.items():
        if key in seen or not song.get("takes") or not song.get("name"):
            continue
        out.append({"entry": {"name": song["name"], "backing_track": song.get("backing_track") or "",
                              "source": song.get("source") or "upload",
                              "inspiration_track_id": int(song.get("inspiration_track_id") or 0),
                              "duration_seconds": float(song.get("duration_seconds") or 0.0),
                              "preferred_takes": dict(song["takes"])}, "project": None})
    return out

class EditError(ValueError):
    pass


# --- takeloom's naming, copied (keep in step with takeloom/utils.py) ---

def sanitize_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', '', name).strip()


def _backing_track_id(source: str, backing_track: str) -> str:
    stem = Path(backing_track).stem if backing_track else "unknown"
    if source == "inspiration":
        m = _INSPIRATION_STEM_RE.match(stem)
        if m:
            return m.group(1)
    elif source == "youtube":
        m = _YOUTUBE_ID_RE.search(stem)
        if m:
            return m.group(1) or m.group(2)
    elif source == "upload":
        m = _UPLOAD_PREFIX_RE.match(stem)
        if m:
            return m.group(1)
    return stem


def source_label(entry: dict) -> str:
    return "inspiration" if entry.get("inspiration_track_id") else (entry.get("source") or "upload")


def inspiration_song_name(match: dict) -> str:
    """takeloom/inspiration.py's build_inspiration_track_entry's name."""
    year = match.get("year", "")
    return f"{match.get('artist', 'Unknown')} - {match.get('title', 'Unknown')}{f' ({year})' if year else ''}"


def inspiration_entry(track: dict, name: str = "") -> dict:
    """A setlist entry for an inspiration track: takeloom's
    inspiration.build_inspiration_track_entry (a lossless original is kept
    as an .mp3: audio/formats.py)."""
    fmt = str(track.get("format") or "flac").lower()
    if fmt in ("wav", "flac", "aif", "aiff"):
        fmt = "mp3"
    return {"name": name or inspiration_song_name(track), "backing_track": f"inspiration_{track['id']}.{fmt}",
            "duration_seconds": float(track.get("duration") or 0), "inspiration_track_id": track["id"]}


def _mix_path(root: Path, track_name: str) -> Path:
    return root / "mixes" / f"{sanitize_filename(track_name) or 'untitled'}.json"


def _ffprobe_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(result.stdout.strip())
    except ValueError:
        raise EditError(f"Couldn't read the length of {path.name}: {result.stderr.strip()[-200:]}") from None


def _decode(path: Path) -> np.ndarray:
    """`path` as float32 (frames, 2) at SAMPLE_RATE; mono goes to both channels."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
         "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True,
    )
    channels = 1 if probe.stdout.strip() == "1" else 2
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", str(channels), "-ar", str(SAMPLE_RATE),
         "-f", "f32le", "-"], capture_output=True,
    )
    if result.returncode != 0:
        raise EditError(f"Couldn't decode {path.name}: {result.stderr.decode(errors='replace').strip()[-200:]}")
    data = np.frombuffer(result.stdout, dtype=np.float32).reshape(-1, channels)
    return np.repeat(data, 2, axis=1) if channels == 1 else data


def _encode(data: np.ndarray, out: Path, codec: list[str]) -> None:
    tmp = out.with_name(f".partial-{out.name}")
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", str(data.shape[1]),
         "-i", "-", *codec, str(tmp)], input=np.ascontiguousarray(data, dtype=np.float32).tobytes(),
        capture_output=True,
    )
    if result.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise EditError(f"Couldn't encode {out.name}: {result.stderr.decode(errors='replace').strip()[-200:]}")
    tmp.replace(out)


def working_titles(root: Path) -> dict[str, str]:
    """{song name: working title} — only songs that have one."""
    try:
        data = json.loads((root / WORKING_TITLES_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v).strip() for k, v in data.items() if isinstance(v, str) and v.strip()}


class Library:
    def __init__(self, vault: Vault, cache_dir: Path, take_videos, log) -> None:
        self.vault = vault
        self.cache_dir = cache_dir
        self.take_videos = take_videos  # for each take's lossless original (takes.py's original_for)
        self._log = log
        self._lock = threading.Lock()  # setlist_edits.json, mixes, the backing cache
        self.compressors = compressor.CompressorStore(vault.root)  # each label's (compressor.py)
        # Each session's normalization (levels.py's Levels), set by the server.
        self.levels = None
        # session name -> (session_log.json mtime, {take filename: its source}
        # for the takes it cut in line)
        self._aligned_cache: dict[str, tuple[float, dict]] = {}
        self._aligned_lock = threading.Lock()

    # --- lining takes up with the backing (takeloom/take_alignment.py) ---

    def _aligned_takes(self) -> dict[str, dict]:
        """{filename: its source} for every take cut already in line with
        its backing: those of a session whose log has "latency_frames".
        Each log is read again only once it changes."""
        with self._aligned_lock:
            fresh: dict[str, tuple[float, dict]] = {}
            for name in self.vault.session_names():
                path = self.vault.session_dir(name) / SESSION_LOG
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                cached = self._aligned_cache.get(name)
                if cached is None or cached[0] != mtime:
                    files: dict[str, dict] = {}
                    try:
                        data = json.loads(path.read_text())
                    except (OSError, ValueError):
                        data = None
                    if isinstance(data, dict) and data.get("latency_frames") is not None:
                        for takes in (data.get("takes") or {}).values():
                            for t in takes if isinstance(takes, list) else []:
                                if isinstance(t, dict) and t.get("filename"):
                                    files[t["filename"]] = t.get("source") if isinstance(t.get("source"), dict) else {}
                    cached = (mtime, files)
                fresh[name] = cached
            self._aligned_cache = fresh
            out: dict[str, dict] = {}
            for _, files in fresh.values():
                out.update(files)
            return out

    @staticmethod
    def _take_source(filename: str, aligned: dict[str, dict], take: dict | None = None) -> dict:
        source = (take or {}).get("source")
        return source if isinstance(source, dict) else aligned.get(filename) or {}

    @classmethod
    def _offset_seconds(cls, filename: str, aligned: dict[str, dict], take: dict | None = None) -> float:
        """takeloom/take_alignment.py's take_offset_frames, before the song's
        current trim (which the page and export apply to every track): the
        take's latency lead, less where in the backing it begins (the start
        trim it was recorded against). Positive: skip that much of the take;
        negative: start it that much late."""
        source = cls._take_source(filename, aligned, take)
        lead = 0.0 if (filename in aligned or "latency_frames" in source) else LEGACY_TAKE_LATENCY_MS / 1000.0
        trim = source.get("backing_trim_start_seconds")
        return lead - (float(trim) if isinstance(trim, (int, float)) else 0.0)

    # --- records: every setlist entry and inspiration-index entry ---

    def _records(self) -> list[dict]:
        """Each record a take can be filed on, with the queued edits applied:
        {"entry": <TrackEntry dict>, "project": <name>|None}."""
        root = self.vault.root
        records = []
        projects = root / "projects"
        if projects.is_dir():
            for path in sorted(projects.glob("*.json")):
                if path.name.startswith("."):
                    continue
                try:
                    data = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                for track in data.get("tracks") or []:
                    if isinstance(track, dict) and track.get("name"):
                        records.append({"entry": track, "project": path.stem})
        try:
            index = json.loads((root / "inspiration_takes.json").read_text())
        except (OSError, ValueError):
            index = {}
        for entry in (index.values() if isinstance(index, dict) else []):
            if isinstance(entry, dict) and entry.get("name"):
                records.append({"entry": entry, "project": None})
        records = _with_song_takes(root, records)
        files = self._take_files()
        for edit in self.edits():
            try:
                self._apply(records, edit, files)
            except EditError:
                pass  # takeloom will report it too, and drop it
        return records

    def _take_files(self) -> dict[str, float]:
        completed = self.vault.root / "completed_takes"
        files = {}
        if completed.is_dir():
            for f in completed.iterdir():
                if f.suffix.lower() in TAKE_AUDIO_EXTS and not f.name.startswith("."):
                    files[f.name] = f.stat().st_mtime
        return files

    def _scan(self, names, entry: dict) -> dict[str, list[dict]]:
        """takeloom/backend.py's _scan_song_take_files (keep in step)."""
        completed = self.vault.root / "completed_takes"
        prefix = f"{sanitize_filename(entry['name'])} - "
        source = source_label(entry)
        expected_tag = f"{source}:{sanitize_filename(_backing_track_id(source, entry.get('backing_track') or ''))}"
        found: dict[str, list[dict]] = {}
        for name in names:
            stem, ext = Path(name).stem, Path(name).suffix.lower()
            if ext not in TAKE_AUDIO_EXTS or not stem.startswith(prefix):
                continue
            m = _TAKE_RE.match(stem[len(prefix):])
            if m is None or (m.group("tag") is not None and m.group("tag") != expected_tag):
                continue
            found.setdefault(m.group("label"), []).append({
                "take_number": int(m.group("n")), "filename": name,
                "has_video": (completed / f"{stem}.mp4").exists() or (completed / f"{stem}.video.json").exists(),
                "has_midi": (completed / f"{stem}.mid").exists(),
            })
        for takes in found.values():
            takes.sort(key=lambda t: t["take_number"])
        return found

    @staticmethod
    def _matching(records: list[dict], take_filename: str) -> list[dict]:
        return [r for r in records if any(
            isinstance(t, dict) and t.get("filename") == take_filename
            for t in (r["entry"].get("preferred_takes") or {}).values()
        )]

    def _apply(self, records: list[dict], edit: dict, files: dict) -> None:
        """One queued edit over `records`, as takeloom's set_preferred_take /
        edit_backing_track would make it."""
        matched = self._matching(records, str(edit.get("take_filename") or ""))
        if not matched:
            raise EditError(f"No song has take {edit.get('take_filename')!r} any more.")
        if edit.get("type") == "preferred_take":
            label, new = str(edit.get("instrument") or ""), edit.get("new_filename")
            take = None
            if new:
                match = next((t for t in self._scan([new] if new in files else [], matched[0]["entry"]).get(label, [])
                              if t["filename"] == new), None)
                if match is None:
                    raise EditError(f"{new!r} isn't a {label} take of {matched[0]['entry']['name']!r}.")
                take = {"instrument": label, "take_number": match["take_number"], "filename": new, "volume": 1.0,
                        "has_video": match["has_video"], "has_midi": match["has_midi"], "input_label": "",
                        "source": None, "chosen_at": time.time()}
            for r in matched:
                takes = r["entry"].setdefault("preferred_takes", {})
                if take is None:
                    takes.pop(label, None)
                else:
                    takes[label] = dict(take)
        elif edit.get("type") == "trim":
            for r in matched:
                r["entry"]["trim_start_seconds"] = float(edit.get("trim_start_seconds") or 0.0)
                r["entry"]["trim_end_seconds"] = float(edit.get("trim_end_seconds") or 0.0)
        else:
            raise EditError(f"Unknown edit {edit.get('type')!r}")

    # --- the page's data ---

    def songs(self) -> tuple[list[dict], dict[str, list[str]]]:
        """(songs, projects): every song with a take, sorted by name —
        {"name", "backing_source", "backing_track", "trim_start_seconds",
        "trim_end_seconds", "takes": [{"instrument", "filename",
        "take_number", "has_video", "recorded_at", "alternates": [...]}],
        "unpreferred": {label: [take, ...]}, "mix": saved mix or None,
        "working_title": "" if none} —
        and each project's song names (for filtering by project)."""
        records = self._records()
        files = self._take_files()
        aligned = self._aligned_takes()
        names = list(files)
        songs: dict[str, dict] = {}
        scans: dict[tuple, dict] = {}
        for r in records:
            entry = r["entry"]
            preferred = {label: t for label, t in (entry.get("preferred_takes") or {}).items()
                         if isinstance(t, dict) and t.get("filename")}
            if not preferred:
                continue
            song = songs.setdefault(entry["name"], {
                "name": entry["name"], "backing_source": source_label(entry),
                "backing_track": entry.get("backing_track") or "",
                "trim_start_seconds": float(entry.get("trim_start_seconds") or 0.0),
                "trim_end_seconds": float(entry.get("trim_end_seconds") or 0.0),
                "takes": {}, "scan": {}, "ranks": {},
            })
            key = (entry["name"], source_label(entry), entry.get("backing_track") or "")
            if key not in scans:
                scans[key] = self._scan(names, entry)
            for label, take in preferred.items():
                # One take per instrument (parallel takes aren't a feature):
                # where records disagree, the one chosen last (takeloom's
                # TakeInfo.rank), as every node's setlists will once synced.
                rank = (float(take.get("chosen_at") or 0.0), int(take.get("take_number") or 0))
                had = song["ranks"].get(label)
                if had is not None and had[0] >= rank:
                    continue
                if had is not None:
                    song["takes"].pop(had[1], None)
                song["ranks"][label] = (rank, take["filename"])
                alternates = {t["filename"]: t for t in scans[key].get(label, [])}
                alternates.setdefault(take["filename"], {
                    "take_number": take.get("take_number", 0), "filename": take["filename"],
                    "has_video": bool(take.get("has_video")), "has_midi": bool(take.get("has_midi")),
                })
                song["takes"][take["filename"]] = {
                    "instrument": label, "filename": take["filename"], "take_number": take.get("take_number", 0),
                    "has_video": bool(take.get("has_video")), "recorded_at": files.get(take["filename"]),
                    "available": take["filename"] in files,
                    "offset_seconds": self._offset_seconds(take["filename"], aligned, take),
                    # Audio dropouts while it was recorded (splicer.py): may be out of time.
                    "glitches": int(self._take_source(take["filename"], aligned, take).get("glitches") or 0),
                    "alternates": sorted(alternates.values(), key=lambda t: t["take_number"]),
                }
            for label, takes in scans[key].items():
                song["scan"].setdefault(label, takes)
        titles = working_titles(self.vault.root)
        gains = self._take_gains()
        out = []
        for song in sorted(songs.values(), key=lambda s: s["name"].lower()):
            song.pop("ranks")
            takes = sorted(song.pop("takes").values(), key=lambda t: t["instrument"])
            for t in takes:
                # Its session's normalization (levels.py): played at it, so
                # 100% on every fader is the same loudness.
                g = gains.get(t["filename"]) or {}
                t["norm_db"] = g.get("gain_db")
                t["level_problems"] = g.get("problems") or []
                t["session"] = g.get("session") or ""
                # Where it hit full scale as it was recorded (levels.py): marked wherever it's picked.
                t["clip_places"] = g.get("clip_places") or 0
                t["alternates"] = [{**a, "clip_places": (gains.get(a.get("filename")) or {}).get("clip_places") or 0}
                                   for a in t["alternates"]]
            labels = {t["instrument"] for t in takes}
            song["takes"] = takes
            song["unpreferred"] = {label: t for label, t in sorted(song.pop("scan").items()) if label not in labels}
            song["mix"] = self.mix(song["name"])
            song["working_title"] = titles.get(song["name"], "")
            out.append(song)
        open_ = self._open_requests(out, files)
        for song in out:
            song["requested"] = sorted({r["instrument"] for r in open_ if r["song"] == song["name"]})
        projects: dict[str, list[str]] = {}
        for r in records:
            if r["project"] is None:
                continue
            entry = r["entry"]
            names_ = projects.setdefault(r["project"], [])
            if entry.get("is_inspiration_filter"):
                names_.extend(inspiration_song_name(m) for m in entry.get("song_set") or [] if isinstance(m, dict))
            else:
                names_.append(entry["name"])
        return out, projects

    def titled_songs(self) -> list[dict]:
        """Every song with a completed take and a working title, for adding
        to another setlist ("add by working title" on the Setlists page):
        {"name", "working_title", "instruments", "entry"} — `entry` its
        setlist entry (backing track, preferred takes, trim; queued edits
        applied), copied as is: takes are filed by the song's name, so the
        copy keeps them, and stays the same song everywhere."""
        titles = working_titles(self.vault.root)
        if not titles:
            return []
        found: dict[str, dict] = {}
        for r in self._records():
            entry = r["entry"]
            name = entry["name"]
            takes = {label: t for label, t in (entry.get("preferred_takes") or {}).items()
                     if isinstance(t, dict) and t.get("filename")}
            if name not in titles or not takes or entry.get("is_inspiration_filter"):
                continue
            # The record with the most instruments, if it's in several.
            if name not in found or len(takes) > len(found[name]["instruments"]):
                found[name] = {"name": name, "working_title": titles[name], "instruments": sorted(takes),
                               "entry": entry}
        return sorted(found.values(), key=lambda s: s["working_title"].lower())

    # --- requested takes ---

    def _requests(self) -> list[dict]:
        try:
            data = json.loads((self.vault.root / REQUESTS_FILE).read_text())
        except (OSError, ValueError):
            return []
        return [r for r in data if isinstance(r, dict) and r.get("song") and r.get("instrument")] \
            if isinstance(data, list) else []

    def _open_requests(self, songs: list[dict], files: dict[str, float]) -> list[dict]:
        """The requests not yet answered by a take (see REQUESTS_FILE), in
        the order asked for; answered ones are dropped from the file."""
        by_name = {s["name"]: s for s in songs}
        with self._lock:
            requests = self._requests()
            still = []
            for r in requests:
                song = by_name.get(r["song"])
                takes = []
                if song:
                    for t in song["takes"]:
                        if t["instrument"] == r["instrument"]:
                            takes += [t["filename"]] + [a["filename"] for a in t.get("alternates") or []]
                    takes += [t["filename"] for t in song["unpreferred"].get(r["instrument"]) or []]
                if not any(files.get(f, 0) > float(r.get("requested_at") or 0) for f in takes):
                    still.append(r)
            if len(still) != len(requests):
                _atomic_write(self.vault.root / REQUESTS_FILE, json.dumps(still, indent=2).encode())
        return still

    def request_take(self, song: str, instrument: str, requested: bool, track: dict | None = None) -> list[str]:
        """Ask for (or stop asking for) a new take of `song` on `instrument`
        (an instrument label). `track`, an inspiration server track (as its
        title search gives them: id/artist/title/year/format/duration), asks
        for a song that may be in no setlist yet: `song` is then its name,
        and its entry is made from it (requested_entries). Returns the
        song's open requests' instruments."""
        if track:
            if not track.get("id"):
                raise EditError("That inspiration track has no id.")
            track = {k: track.get(k) for k in ("id", "artist", "title", "year", "format", "duration")}
            song = song or inspiration_song_name(track)
        if not song or not instrument:
            raise EditError("Which song, and which instrument?")
        if requested and instrument == MIDI_LABEL:
            raise EditError(f"A MIDI keyboard's takes are its voice's: ask for one on {' or '.join(MIDI_VOICES)}.")
        with self._lock:
            requests = [r for r in self._requests() if not (r["song"] == song and r["instrument"] == instrument)]
            if requested:
                r = {"song": song, "instrument": instrument, "requested_at": time.time()}
                if track:
                    r["track"] = track
                requests.append(r)
            _atomic_write(self.vault.root / REQUESTS_FILE, json.dumps(requests, indent=2).encode())
        return sorted(r["instrument"] for r in requests if r["song"] == song)

    def requests_overview(self) -> dict:
        """For the Setlists page's Requested takes section: {"requests":
        {label: [song, ...]} (open ones, in the order asked), "songs":
        [{"name", "working_title"}] (every song with a take, to ask for
        more of), "instruments": [label, ...] (every one that's played
        any)}."""
        songs, _projects = self.songs()  # drops answered requests
        by_label: dict[str, list[str]] = {}
        for r in self._requests():
            by_label.setdefault(r["instrument"], []).append(r["song"])
        labels = {t["instrument"] for s in songs for t in s["takes"]}
        labels.update(label for s in songs for label in s["unpreferred"])
        return {"requests": by_label,
                "songs": [{"name": s["name"], "working_title": s["working_title"]} for s in songs],
                "instruments": sorted(labels | set(by_label))}

    def requested_entries(self, instrument: str) -> list[dict]:
        """The setlist entries of the songs a take's been asked for on
        `instrument`, in the order asked: each the song's record with the
        most instruments (as titled_songs; never one of the COPY_SETLISTS),
        copied as is, so takes go where they always do; origin_setlist
        says where that is."""
        self.songs()  # drops answered requests
        wanted = [r["song"] for r in self._requests() if r["instrument"] == instrument]
        best: dict[str, dict] = {}
        for r in self._records():
            entry = r["entry"]
            if entry["name"] not in wanted or entry.get("is_inspiration_filter") or r["project"] in COPY_SETLISTS:
                continue
            count = len(entry.get("preferred_takes") or {})
            if entry["name"] not in best or count > len(best[entry["name"]].get("preferred_takes") or {}):
                best[entry["name"]] = {**entry, "origin_setlist": r["project"] or REQUESTED_SONGS}
        # One from the inspiration server that's in no setlist yet: a new
        # entry, as takeloom's inspiration.build_inspiration_track_entry
        # makes them (the node downloads its backing track as the session opens).
        for r in self._requests():
            if r["instrument"] == instrument and r["song"] not in best and isinstance(r.get("track"), dict):
                best[r["song"]] = {**inspiration_entry(r["track"], r["song"]), "origin_setlist": REQUESTED_SONGS}
        return [best[name] for name in dict.fromkeys(wanted) if name in best]

    # --- overflow setlists, and Up next ---

    def setlist_names(self) -> list[str]:
        """The setlists on the vault (as the nodes last sent them), but the copies."""
        projects = self.vault.root / "projects"
        names = sorted(p.stem for p in projects.glob("*.json") if not p.name.startswith(".")) \
            if projects.is_dir() else []
        return [n for n in names if n not in COPY_SETLISTS]

    def overflow_setlists(self) -> dict[str, str]:
        try:
            data = json.loads((self.vault.root / OVERFLOW_FILE).read_text())
        except (OSError, ValueError):
            return {}
        return {str(k): str(v) for k, v in data.items() if v} if isinstance(data, dict) else {}

    def set_overflow_setlist(self, instrument: str, setlist: str) -> dict[str, str]:
        """`instrument` (a label) plays `setlist` once its requested takes
        are done; "" for none. Returns them all."""
        if not instrument:
            raise EditError("Which instrument?")
        if setlist and instrument == MIDI_LABEL:
            raise EditError(f"A MIDI keyboard plays its voice's overflow setlist: set it on {' or '.join(MIDI_VOICES)}.")
        if setlist and setlist not in self.setlist_names():
            raise EditError(f"There's no setlist named {setlist!r} on the vault.")
        with self._lock:
            data = self.overflow_setlists()
            data.pop(instrument, None)
            if setlist:
                data[instrument] = setlist
            _atomic_write(self.vault.root / OVERFLOW_FILE, json.dumps(data, indent=2, sort_keys=True).encode())
        return data

    def session_entries(self, instrument: str) -> dict:
        """What a session on `instrument` (a label) plays, Up next:
        {"tracks": its requested takes' entries, then its overflow
        setlist's (but any already requested), "requested": how many are
        requested, "overflow": the overflow setlist's name, or "",
        "shuffle_minutes": the overflow setlist's (0: it plays in order;
        otherwise the node shuffles it, after the requested takes, for that
        many minutes)}."""
        requested = self.requested_entries(instrument)
        overflow = self.overflow_setlists().get(instrument, "")
        tracks = list(requested)
        shuffle_minutes = 0
        if overflow:
            try:
                data = json.loads((self.vault.root / "projects" / f"{overflow}.json").read_text())
                shuffle_minutes = max(0, int(data.get("shuffle_minutes") or 0)) if isinstance(data, dict) else 0
            except (OSError, ValueError, TypeError):
                pass
            have = {t["name"] for t in requested}
            for r in self._records():
                entry = r["entry"]
                if r["project"] == overflow and (entry.get("is_inspiration_filter") or entry["name"] not in have):
                    tracks.append({**entry, "origin_setlist": overflow})
                    have.add(entry["name"])
        return {"tracks": tracks, "requested": len(requested), "overflow": overflow,
                "shuffle_minutes": shuffle_minutes if len(tracks) > len(requested) else 0}

    # --- queued setlist edits ---

    def edits(self) -> list[dict]:
        try:
            data = json.loads((self.vault.root / EDITS_FILE).read_text())
        except (OSError, ValueError):
            return []
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []

    def _write_edits(self, edits: list[dict]) -> None:
        _atomic_write(self.vault.root / EDITS_FILE, json.dumps(edits, indent=2).encode())

    def queue(self, edit: dict) -> dict:
        """Check `edit` against the setlists as they'd stand with the queue
        applied, then queue it — after every edit already waiting, which
        takeloom applies in the same order."""
        with self._lock:
            records = self._records()
            self._apply(records, edit, self._take_files())  # raises EditError if it can't apply
            song = self._matching(records, str(edit.get("take_filename") or ""))
            edit = {**edit, "id": uuid.uuid4().hex, "song": song[0]["entry"]["name"] if song else "",
                    "queued_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
            self._write_edits(self.edits() + [edit])
            return edit

    def ack(self, ids: list[str]) -> int:
        with self._lock:
            edits = self.edits()
            kept = [e for e in edits if e.get("id") not in set(ids)]
            if len(kept) != len(edits):
                self._write_edits(kept)
            return len(edits) - len(kept)

    def set_preferred_take(self, take_filename: str, instrument: str, new_filename: str | None) -> dict:
        if not take_filename or not instrument:
            raise EditError("Missing take or instrument.")
        return self.queue({"type": "preferred_take", "take_filename": take_filename, "instrument": instrument,
                           "new_filename": new_filename or None})

    def set_trim(self, take_filename: str, start: float, end: float) -> dict:
        if start < 0 or end < 0:
            raise EditError("Trim amounts can't be negative.")
        records = self._matching(self._records(), take_filename)
        if not records:
            raise EditError(f"No song has take {take_filename!r}.")
        backing = self._backing_source(records[0]["entry"].get("backing_track") or "")
        full = _ffprobe_duration(backing)
        if start + end >= full:
            raise EditError(f"Trimming {start + end:.1f}s leaves nothing of a {full:.1f}s backing track.")
        return self.queue({"type": "trim", "take_filename": take_filename,
                           "trim_start_seconds": round(start, 3), "trim_end_seconds": round(end, 3)})

    # --- mixes ---

    def mix(self, track_name: str) -> dict | None:
        try:
            data = json.loads(_mix_path(self.vault.root, track_name).read_text())
        except (OSError, ValueError):
            return None
        return {
            "volumes": {str(k): float(v) for k, v in (data.get("volumes") or {}).items()},
            "muted": [str(m) for m in data.get("muted") or []],
            "saved_at": data.get("saved_at"),
        }

    def save_mix(self, track_name: str, volumes: dict, muted: list) -> dict:
        """vault.py's save_song_mix's file (keep in step)."""
        if not track_name:
            raise EditError("Can't save a mix without a song name.")
        mix = {
            "track_name": track_name,
            "volumes": {str(k): min(MAX_GAIN, max(0.0, float(v))) for k, v in volumes.items()},
            "muted": sorted(str(m) for m in muted),
            "saved_at": time.time(),
        }
        path = _mix_path(self.vault.root, track_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            _atomic_write(path, json.dumps(mix, indent=2).encode())
        return mix

    # --- working titles ---

    def set_working_title(self, track_name: str, title: str) -> str:
        """Set (or, with "", clear) a song's working title."""
        if not track_name:
            raise EditError("Can't give a working title without a song name.")
        title = " ".join(title.split())[:100]  # YouTube's title limit
        with self._lock:
            titles = working_titles(self.vault.root)
            if title:
                titles[track_name] = title
            else:
                titles.pop(track_name, None)
            _atomic_write(self.vault.root / WORKING_TITLES_FILE,
                          json.dumps(dict(sorted(titles.items())), indent=2).encode())
        return title

    # --- backing tracks, as heard ---

    def _backing_source(self, backing_track: str) -> Path:
        if not backing_track or "/" in backing_track or "\\" in backing_track or backing_track.startswith("."):
            raise EditError("This song has no backing track.")
        path = self.vault.root / "backing_tracks" / backing_track
        if not path.is_file():
            raise EditError(f"backing_tracks/{backing_track} isn't in the vault.")
        return path

    def tuning(self, backing_track: str) -> float:
        try:
            return float(json.loads((self.vault.root / "backing_tuning.json").read_text()).get(backing_track, 0.0))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0.0

    def backing_playback(self, backing_track: str) -> Path:
        """The backing track as a session plays it: with its saved pitch
        correction (pitch_shift.py), in a format browsers decode. Cached."""
        path = self._backing_source(backing_track)
        cents = self.tuning(backing_track)
        if not cents and path.suffix.lower() in _BROWSER_AUDIO:
            return path
        st = path.stat()
        out = self.cache_dir / f"{path.stem}.{st.st_size}.{st.st_mtime_ns}.{cents:+.2f}.flac"
        with self._lock:
            if out.exists():
                return out
            out.parent.mkdir(parents=True, exist_ok=True)
            data = _decode(path)
            if cents:
                from .pitch_shift import render
                data = render(data, SAMPLE_RATE, cents).astype(np.float32)
            _encode(data, out, ["-c:a", "flac"])
        return out

    def _take_gains(self) -> dict[str, dict]:
        if self.levels is None:
            return {}
        try:
            return self.levels.take_gains()
        except Exception as e:  # noqa: BLE001 — the mixer still works, unnormalized
            self._log(f"Take normalization unavailable: {type(e).__name__}: {e}")
            return {}

    # --- the song's own audio, for its video and export (song_video.py) ---

    def takes_mix(self, tracks: list[dict], trim_start: float, trim_end: float) -> tuple[np.ndarray, list[dict], list[str]]:
        """The mixer's takes — `tracks` [{"filename", "label", "gain"}] — mixed
        from each take's lossless original, lined up with the backing and
        each through its label's compressor (compressor.py) as the mixer
        plays them, then trimmed: float32 (frames, 2) at SAMPLE_RATE. The
        backing track is never in it (a "backing" track is skipped), nor a
        take at gain 0. Returns (audio, [{"filename", "label", "gain",
        "offset_seconds"}] for the takes in it, notes)."""
        notes, mixed, used = [], [], []
        aligned = self._aligned_takes()
        gains = self._take_gains()
        for track in tracks:
            if track.get("backing"):
                continue
            gain = min(MAX_GAIN, max(0.0, float(track.get("gain", 1.0))))
            if gain <= 0:
                continue
            filename, label = str(track.get("filename") or ""), str(track.get("label") or "")
            if not filename or "/" in filename or filename.startswith("."):
                raise EditError(f"Bad take name {filename!r}")
            try:
                path = self.take_videos.original_for(filename)
            except Exception as e:  # noqa: BLE001 — TakeVideoError: fall back to the .mp3
                notes.append(f"{label}: mixed from its MP3 ({e})")
                path = self.vault.root / "completed_takes" / filename
                if not path.is_file():
                    raise EditError(f"completed_takes/{filename} isn't in the vault.") from None
            offset_s = self._offset_seconds(filename, aligned)
            offset = int(round(offset_s * SAMPLE_RATE))
            data = _decode(path)
            if offset >= 0:
                data = data[offset:]
            else:
                data = np.concatenate([np.zeros((-offset, data.shape[1]), dtype=data.dtype), data])
            norm_db = (gains.get(filename) or {}).get("gain_db")
            if norm_db:
                # Its session's normalization (levels.py), before its compressor, as the mixer plays it.
                data = data * np.float32(10 ** (norm_db / 20))
            data = compressor.apply(data, SAMPLE_RATE, self.compressors.for_label(label))
            mixed.append((data, gain))
            used.append({"filename": filename, "label": label, "gain": gain, "offset_seconds": offset_s,
                         "norm_db": norm_db})
        if not mixed:
            raise EditError("Nothing to mix: every take is muted.")
        length = max(len(d) for d, _ in mixed)
        out = np.zeros((length, 2), dtype=np.float32)
        for data, gain in mixed:
            out[:len(data)] += data[:, :2] * gain
        start = min(length, int(round(trim_start * SAMPLE_RATE)))
        end = max(start, length - int(round(trim_end * SAMPLE_RATE)))
        return np.clip(out[start:end], -1.0, 1.0), used, notes
