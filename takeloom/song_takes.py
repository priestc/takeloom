"""Every song's takes, kept in the vault on their own: SONG_TAKES_FILE at the
vault's root, not in any setlist.

A setlist is only a list of songs to record. Which take of each instrument a
song has doesn't depend on which setlist it was recorded from, or how many
setlists it's in: one song, one take per instrument (parallel takes, several
of one instrument at once, aren't a feature yet), the same everywhere.

    {"version": 1, "songs": {<key>: {
        "name", "backing_track", "source", "inspiration_track_id",
        "duration_seconds",
        "takes": {<instrument label>: <TakeInfo dict>},
        "removed": {<instrument label>: <when, Unix time>}}}}

A song's key is its name and backing track (song_key): the same song in two
setlists, or drawn from a song set (the old inspiration index), is one entry.

The code goes on using TrackEntry.preferred_takes: Project.open fills it from
here (attach), and save_setlist writes what changed back here (save_entries),
never into the setlist file. Each node keeps its own copy in its local vault
and merges it with the vault's at every sync (merge): for each instrument the
latest choice wins (a take's chosen_at, a removal's time), so neither node's
copy replaces the other's. The vault server only reads it (completed.py).

Before this, takes were kept on each setlist's entries and in
inspiration_takes.json; those are read in (import_legacy) as they're met,
the older choice losing to anything chosen since, and the setlists' copies
dropped as they're saved.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from .utils import atomic_write_text

if TYPE_CHECKING:
    from .project import TakeInfo, TrackEntry

SONG_TAKES_FILE = "song_takes.json"
LEGACY_INDEX_FILE = "inspiration_takes.json"

_lock = threading.Lock()
_cache: dict[str, tuple[tuple, dict]] = {}


def song_key(name: str, backing_track: str) -> str:
    return f"{name}\n{backing_track}"


def entry_key(entry: "TrackEntry") -> str:
    return song_key(entry.name, entry.backing_track)


# --- the file ---

def _path(root: Path) -> Path:
    return Path(root) / SONG_TAKES_FILE


def _stamp(path: Path) -> tuple:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def load(root: Path) -> dict:
    """{key: song} (a copy: change it and pass it to _write)."""
    path = _path(root)
    stamp = _stamp(path)
    hit = _cache.get(str(path))
    if hit is None or hit[0] != stamp:
        try:
            data = json.loads(path.read_text())
            songs = data.get("songs") if isinstance(data, dict) else None
            songs = songs if isinstance(songs, dict) else {}
        except (OSError, ValueError):
            songs = {}
        if not path.exists():
            songs = _import_legacy_index(Path(root), songs)
        hit = (stamp, songs)
        _cache[str(path)] = hit
    return json.loads(json.dumps(hit[1]))


def _write(root: Path, songs: dict) -> None:
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"version": 1, "songs": songs}, indent=1, sort_keys=True))
    _cache.pop(str(path), None)


def _import_legacy_index(root: Path, songs: dict) -> dict:
    """The old inspiration_takes.json, read in the first time (no
    SONG_TAKES_FILE yet)."""
    try:
        index = json.loads((root / LEGACY_INDEX_FILE).read_text())
    except (OSError, ValueError):
        return songs
    for entry in (index.values() if isinstance(index, dict) else []):
        if isinstance(entry, dict) and entry.get("name"):
            _offer(songs, entry, entry.get("preferred_takes") or {})
    return songs


# --- merging: the latest choice wins ---

def _take_rank(take: dict) -> tuple[float, int]:
    return (float(take.get("chosen_at") or 0.0), int(take.get("take_number") or 0))


def _offer_take(song: dict, label: str, take: dict) -> bool:
    """Take `take` for `label` if it was chosen after what `song` has.
    Returns whether it did."""
    if not isinstance(take, dict) or not take.get("filename"):
        return False
    have = song["takes"].get(label)
    if have is not None and (have.get("filename") == take.get("filename") or _take_rank(have) >= _take_rank(take)):
        return False
    removed = float(song["removed"].get(label) or 0.0)
    if removed and float(take.get("chosen_at") or 0.0) <= removed:
        return False
    song["takes"][label] = dict(take)
    song["removed"].pop(label, None)
    return True


def _offer_removal(song: dict, label: str, at: float) -> bool:
    have = song["takes"].get(label)
    if have is not None and float(have.get("chosen_at") or 0.0) >= at:
        return False
    if float(song["removed"].get(label) or 0.0) >= at and have is None:
        return False
    song["takes"].pop(label, None)
    song["removed"][label] = at
    return True


def _song(songs: dict, meta: dict) -> dict:
    key = song_key(meta["name"], meta.get("backing_track") or "")
    song = songs.get(key)
    if song is None:
        song = songs[key] = {"name": meta["name"], "backing_track": meta.get("backing_track") or "",
                             "takes": {}, "removed": {}}
    song.setdefault("takes", {})
    song.setdefault("removed", {})
    for field in ("source", "inspiration_track_id", "duration_seconds"):
        if meta.get(field) and not song.get(field):
            song[field] = meta[field]
    return song


def _offer(songs: dict, meta: dict, takes: dict) -> bool:
    song = _song(songs, meta)
    changed = False
    for label, take in takes.items():
        changed |= _offer_take(song, str(label), take)
    return changed


def merge(songs: dict, other: dict) -> bool:
    """Bring `other` (another copy's songs) into `songs`. Returns whether
    anything changed."""
    changed = False
    for key, theirs in other.items():
        if not isinstance(theirs, dict) or not theirs.get("name"):
            continue
        if key not in songs:
            changed = True
        song = _song(songs, theirs)
        for label, at in (theirs.get("removed") or {}).items():
            changed |= _offer_removal(song, label, float(at or 0.0))
        for label, take in (theirs.get("takes") or {}).items():
            changed |= _offer_take(song, label, take)
    return changed


# --- TrackEntry.preferred_takes ---

def _take_info(d: dict) -> "TakeInfo":
    from dataclasses import fields
    from .project import TakeInfo
    known = {f.name for f in fields(TakeInfo)}
    return TakeInfo(**{k: v for k, v in d.items() if k in known})


def _take_dict(take: "TakeInfo") -> dict:
    from dataclasses import asdict
    return asdict(take)


def attach(root: Path, entries: Iterable["TrackEntry"]) -> bool:
    """Give each entry (not a song set slot) its song's takes from here, as
    its preferred_takes. Any takes an entry came with (a setlist file from
    before this, a copy) are offered first: kept only where they were
    chosen after what's here. Returns whether the entry list carried any
    takes of its own (its file should be saved without them)."""
    entries = [e for e in entries if not e.is_inspiration_filter]
    carried = [e for e in entries if e.preferred_takes]
    if carried:
        with _lock:
            songs = load(root)
            changed = False
            for e in carried:
                changed |= _offer(songs, _meta(e), {l: _take_dict(t) for l, t in e.preferred_takes.items()})
            if changed:
                _write(root, songs)
    songs = load(root)
    for e in entries:
        song = songs.get(entry_key(e)) or {}
        e.preferred_takes = {label: _take_info(t) for label, t in (song.get("takes") or {}).items()}
        e.loaded_takes = {label: t.filename for label, t in e.preferred_takes.items()}
    return bool(carried)


def _meta(e: "TrackEntry") -> dict:
    return {"name": e.name, "backing_track": e.backing_track, "source": e.source,
            "inspiration_track_id": e.inspiration_track_id, "duration_seconds": e.duration_seconds}


def save_entries(root: Path, entries: Iterable["TrackEntry"]) -> None:
    """Write here whatever's changed in each entry's preferred_takes since it
    was attached: a take set is chosen now, a take gone is removed now. An
    entry never attached only adds takes chosen after what's here (by
    their chosen_at), then gets the song's takes as they stand."""
    entries = [e for e in entries if not e.is_inspiration_filter]
    if not entries:
        return
    now = time.time()
    with _lock:
        songs = load(root)
        changed = False
        for e in entries:
            if e.loaded_takes is None:
                # Never attached (a copy from elsewhere, a new entry): its
                # takes only where chosen after what's here.
                changed |= _offer(songs, _meta(e), {l: _take_dict(t) for l, t in e.preferred_takes.items()})
                song = songs.get(entry_key(e)) or {}
                e.preferred_takes = {label: _take_info(t) for label, t in (song.get("takes") or {}).items()}
                e.loaded_takes = {label: t.filename for label, t in e.preferred_takes.items()}
                continue
            before = e.loaded_takes
            after = {label: t.filename for label, t in e.preferred_takes.items()}
            if before == after:
                continue
            song = _song(songs, _meta(e))
            for label, take in e.preferred_takes.items():
                if before.get(label) != take.filename:
                    take.chosen_at = max(take.chosen_at, now)
                    song["takes"][label] = _take_dict(take)
                    song["removed"].pop(label, None)
                    changed = True
            for label in before:
                if label not in after:
                    song["takes"].pop(label, None)
                    song["removed"][label] = now
                    changed = True
            e.loaded_takes = after
        if changed:
            _write(root, songs)


def inspiration_entries(root: Path) -> dict[str, "TrackEntry"]:
    """The songs drawn from the inspiration server, by track id, as
    TrackEntries carrying their takes — what vault.py's
    load_inspiration_index was."""
    from .project import TrackEntry
    out: dict[str, TrackEntry] = {}
    for song in load(root).values():
        track_id = int(song.get("inspiration_track_id") or 0)
        if not track_id or not song.get("takes"):
            continue
        entry = TrackEntry(name=song["name"], backing_track=song.get("backing_track") or "",
                           duration_seconds=float(song.get("duration_seconds") or 0.0),
                           inspiration_track_id=track_id, source="inspiration")
        entry.preferred_takes = {label: _take_info(t) for label, t in song["takes"].items()}
        entry.loaded_takes = {label: t.filename for label, t in entry.preferred_takes.items()}
        out[str(track_id)] = entry
    return out


# --- sync ---

def merge_from(root: Path, other_bytes: bytes) -> bool:
    """Merge another copy (the vault's file, as bytes) into ours. Returns
    whether ours changed. Raises ValueError if it can't be read."""
    data = json.loads(other_bytes)
    other = data.get("songs") if isinstance(data, dict) else None
    if not isinstance(other, dict):
        raise ValueError("no songs in it")
    with _lock:
        songs = load(root)
        changed = merge(songs, other)
        if changed or not _path(root).exists():
            _write(root, songs)
    return changed


def file_bytes(root: Path) -> bytes | None:
    try:
        return _path(root).read_bytes()
    except OSError:
        return None


__all__ = ["SONG_TAKES_FILE", "song_key", "attach", "save_entries", "inspiration_entries", "merge_from",
           "file_bytes", "load", "merge"]
