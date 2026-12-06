"""Project, Setlist, and TrackEntry management.

A project is just a setlist file (<projects_dir>/<name>.json): a list of
songs to record, nothing else. Not even their takes: those are the vault's
(song_takes.py), the same whichever setlist a song is in or was recorded
from. Backing tracks, completed
takes, and recorded sessions all live in the Studio Session Vault instead
(see takeloom/vault.py), shared across every project rather than each
project owning its own copies. That's what lets two different projects
reference the same inspiration-server song without downloading or
recording it twice — see vault.py's inspiration take index.
"""

from __future__ import annotations

import json
import secrets
import shutil
from dataclasses import dataclass, field, fields, asdict
from pathlib import Path

from .utils import atomic_write_text, ensure_dir, sanitize_filename

# The setlist every session plays: made by the vault as the session opens,
# for the session's instrument — the takes requested of it first, then its
# "overflow" setlist (both set on the vault's Setlists page). See backend.py's
# _fill_session_setlist and the vault's completed.py session_entries. Each
# entry's origin_setlist is the setlist it came from: its takes are filed
# there (processing/splicer.py), never in this one, which is remade every
# session.
SESSION_SETLIST = "Up next"
# Where a requested song that's in no setlist (one picked from the
# inspiration server) has its takes filed.
REQUESTED_SONGS_SETLIST = "Requested songs"


@dataclass
class TakeInfo:
    """Reference to a completed take file."""
    instrument: str  # instrument *label* (e.g. "electric-guitar"), not full_name — see TrackEntry.preferred_takes
    take_number: int
    filename: str
    volume: float = 1.0
    # Derived fresh from disk by Project.open() (see _sync_derived_take_flags)
    # rather than trusted as persisted truth: true if the take has a legacy
    # .mp4 of its own or a ref to cut one from its session video on demand
    # (see take_video.py).
    has_video: bool = False
    # Same self-healing treatment as has_video, for the take's sliced-out
    # raw MIDI performance (see audio/midi_log.py/processing/splicer.py) —
    # only ever true for a MIDI take, and only once revoicing (re-
    # rendering through a different synth voice) is built to use it.
    has_midi: bool = False
    # Which physical input (an InputLabel.label — e.g. "guitar-cable", not
    # an instrument identity) actually recorded this take, captured at
    # record time from the session (see backend.py's _SessionEvent/
    # _save_session_log and processing/splicer.py's CompletedTake) rather
    # than derived after the fact from `instrument`/config. An immutable
    # fact about the take itself, so backend.py's analyze_take can use it
    # to precisely scope its comparison even after the take's label has
    # been renamed or removed from config entirely — see that method's
    # docstring.
    input_label: str = ""
    # Where this take's lossless original is: the take's own file is lossy
    # (LAME V2 .mp3, audio/formats.py), and only its session's raw
    # recording is kept lossless. {"session": <session dir name>,
    # "start_frame", "end_frame", "sample_rate"} — its span of that
    # session's session.flac — plus "retuned": true for a MIDI take that
    # was re-rendered at concert pitch (its original is its MIDI, not the
    # session audio). None for a take from before this existed; see
    # take_original.py for how an exported mix finds its original anyway.
    source: dict | None = None
    # When it became the song's take for its instrument (recorded, or
    # picked in a take chooser), as a Unix time; 0 from before this was
    # kept. Where two copies of a song's takes disagree (two nodes'), the
    # latest choice is the song's take — see song_takes.py's merge.
    chosen_at: float = 0.0

    def rank(self) -> tuple[float, int]:
        """Which of two takes of an instrument wins: the later chosen, then
        (both from before chosen_at) the higher take number."""
        return (self.chosen_at, self.take_number)


@dataclass
class TrackEntry:
    """A single song/track in the setlist.

    A track with is_inspiration_filter=True is a "song set" slot rather
    than a fixed song: backing_track stays "" (there's no file — this
    entry is never itself loaded for playback), and song_set holds the
    inspiration-server songs a session draws one from at random each time
    this slot comes up — see backend.py's _resolve_filter_slot. (The flag
    keeps its old name from when a slot could also be a live inspiration
    filter; those were all converted to song sets of their matches and
    are no longer supported.) The setlist itself never grows a new entry for a drawn song; which song
    got drawn, and its take, are tracked in the Studio Session Vault's
    shared inspiration-take index (vault.py) instead — keyed by
    inspiration_track_id, not by which project or slot happened to draw
    it, so any project referencing the same song sees the same takes.
    preferred_takes on the song set slot's own entry is therefore always
    empty, which is also what makes it come up as "still needs a take"
    again on every future session.
    """
    name: str
    backing_track: str  # relative path to backing track file
    duration_seconds: float = 0.0
    volume: int = 100  # playback volume percentage
    takes_volume: int = 100  # playback volume for other instruments' takes
    inspiration_track_id: int = 0  # radioserver track ID (0 = local file)
    is_inspiration_filter: bool = False
    # A "song set" slot's candidates (is_inspiration_filter=True): a fixed
    # list of inspiration-server track dicts (id/artist/title/year/format/
    # duration), one drawn uniformly at random each session — see
    # backend.py's _pick_filter_match. Empty for everything else.
    song_set: list[dict] = field(default_factory=list)
    # How many different songs a song set slot serves back to back each
    # time it comes up in a session — Next (or a song ending naturally)
    # moves to another song from the same set until this many have been
    # played or the set runs out, and only then on to the next setlist
    # entry. See backend.py's _next_filter_draw_locked. Ignored for
    # everything but a song set slot.
    depth: int = 1
    # The song's takes: not the setlist's, but the vault's (song_takes.py),
    # filled in as a setlist is opened and written back there as it's
    # saved — never into the setlist file.
    preferred_takes: dict[str, TakeInfo] = field(default_factory=dict)
    # key = instrument label (not full_name — a Stratocaster and a
    # Telecaster take of the same song share one "electric-guitar" key
    # and one take-number sequence, see processing/splicer.py), value =
    # the preferred take for that label
    source: str = "upload"  # "upload" or "youtube" — only meaningful when
    # inspiration_track_id is 0; see source_label(). Existing entries
    # from before this field existed default to "upload".
    # Non-destructive "edit backing track" trim (backend.py's
    # edit_backing_track): seconds to skip at the very start, and to stop
    # before the very end, of backing_track *and* every take in
    # preferred_takes, every time any of those files is loaded for
    # playback or recording — never applied to the files themselves.
    # duration_seconds above is already net of these (the *effective*
    # length), while the files on disk keep their full original length
    # forever; re-deriving the original from duration_seconds + these two
    # fields is never needed since nothing ever reads it back out that
    # way — only backend.py's edit_backing_track, which always measures
    # the untouched file directly instead.
    trim_start_seconds: float = 0.0
    trim_end_seconds: float = 0.0
    # Only in the SESSION_SETLIST: the setlist this entry is a copy of,
    # where its takes are filed.
    origin_setlist: str = ""

    @property
    def is_song_set(self) -> bool:
        return self.is_inspiration_filter and bool(self.song_set)

    def set_preferred_take(self, instrument: str, take: TakeInfo) -> None:
        self.preferred_takes[instrument] = take

    def get_take_for_instrument(self, instrument: str) -> TakeInfo | None:
        return self.preferred_takes.get(instrument)

    def source_label(self) -> str:
        """Human-readable source: "inspiration" (radioserver-sourced,
        including a song set slot's drawn song), "youtube" (a downloaded
        video), or "upload" (a manually added local file) — used to make
        completed-take filenames explicit about what they were recorded
        against (see utils.take_filename)."""
        if self.inspiration_track_id:
            return "inspiration"
        return self.source

    # Each label's take filename as song_takes.attach gave them (None:
    # never attached): what save_entries compares with to find what changed.
    loaded_takes: dict | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("loaded_takes", None)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> TrackEntry:
        takes = {}
        known = {f.name for f in fields(TakeInfo)}
        for inst, take_data in data.get("preferred_takes", {}).items():
            # Unknown keys dropped, not passed through: a client running an
            # older takeloom than the server it's connected to (e.g. the
            # laptop when its auto-update has failed) gets setlists with
            # fields it's never heard of — crashing on them (TypeError:
            # unexpected keyword 'has_midi') took the whole Record tab down.
            takes[inst] = TakeInfo(**{k: v for k, v in take_data.items() if k in known})
        return cls(
            name=data["name"],
            backing_track=data["backing_track"],
            duration_seconds=data.get("duration_seconds", 0.0),
            volume=data.get("volume", 100),
            takes_volume=data.get("takes_volume", 100),
            inspiration_track_id=data.get("inspiration_track_id", 0),
            is_inspiration_filter=data.get("is_inspiration_filter", False),
            song_set=data.get("song_set", []),
            depth=max(1, int(data.get("depth", 1) or 1)),
            preferred_takes=takes,
            source=data.get("source", "upload"),
            trim_start_seconds=data.get("trim_start_seconds", 0.0),
            trim_end_seconds=data.get("trim_end_seconds", 0.0),
            origin_setlist=str(data.get("origin_setlist") or ""),
        )


@dataclass
class Setlist:
    """Ordered list of tracks for a project."""
    tracks: list[TrackEntry] = field(default_factory=list)
    backup_server: str = ""
    # How a session plays it: 0, straight through in order; otherwise in a
    # random order for this many minutes — each song at most once, and
    # each song set as many times as it has songs left (a different one
    # each time), until the time's up (backend.py's _shuffle_plan).
    shuffle_minutes: int = 0
    # Only in Up next (SESSION_SETLIST): where its shuffled part starts —
    # its requested takes, before it, play in order first.
    shuffle_from: int = 0

    def add_track(self, track: TrackEntry) -> None:
        self.tracks.append(track)

    def remove_track(self, index: int) -> None:
        if 0 <= index < len(self.tracks):
            self.tracks.pop(index)

    def move_track(self, from_idx: int, to_idx: int) -> None:
        if 0 <= from_idx < len(self.tracks) and 0 <= to_idx < len(self.tracks):
            track = self.tracks.pop(from_idx)
            self.tracks.insert(to_idx, track)

    def to_dict(self) -> dict:
        d: dict = {"tracks": [t.to_dict() for t in self.tracks]}
        if self.backup_server:
            d["backup_server"] = self.backup_server
        if self.shuffle_minutes:
            d["shuffle_minutes"] = self.shuffle_minutes
            if self.shuffle_from:
                d["shuffle_from"] = self.shuffle_from
        return d

    @classmethod
    def from_dict(cls, data: dict) -> Setlist:
        tracks = [TrackEntry.from_dict(t) for t in data.get("tracks", [])]
        return cls(
            tracks=tracks,
            backup_server=data.get("backup_server", ""),
            shuffle_minutes=max(0, int(data.get("shuffle_minutes") or 0)),
            shuffle_from=max(0, int(data.get("shuffle_from") or 0)),
        )


class Project:
    """A recording project: just a setlist file, plus the (shared, vault-
    wide) backing_tracks/completed_takes directories every project reads
    and writes into."""

    def __init__(self, setlist_path: Path, vault_root: Path) -> None:
        self.setlist_path = setlist_path
        self.name = setlist_path.stem
        self.vault_root = vault_root
        self.backing_tracks_dir = vault_root / "backing_tracks"
        self.completed_takes_dir = vault_root / "completed_takes"
        self.setlist = Setlist()

    def create(self) -> None:
        """Create a new, empty project: just the setlist file — the
        shared vault directories are ensured on demand by whatever
        actually writes into them first, same as any other project using
        them."""
        ensure_dir(self.setlist_path.parent)
        self.save_setlist()

    @classmethod
    def open(cls, setlist_path: Path, vault_root: Path) -> Project:
        """Open an existing project from its setlist file."""
        proj = cls(setlist_path, vault_root)
        if proj.setlist_path.exists():
            proj.load_setlist()
        return proj

    def _sync_derived_take_flags(self) -> None:
        """Set each take's has_video/has_midi flags from what's actually in
        completed_takes_dir (a .mp4 or take_video.py's .video.json ref; a
        .mid), rather than from whatever was last persisted — so a take is
        correctly flagged "audio only" whether video/MIDI was never
        recorded (or, for video, muxing failed), or the file was since
        deleted."""
        from .take_video import take_has_video
        for track in self.setlist.tracks:
            for take in track.preferred_takes.values():
                audio = self.completed_takes_dir / take.filename
                take.has_video = take_has_video(audio)
                take.has_midi = audio.with_suffix(".mid").exists()

    @classmethod
    def create_new(cls, parent_dir: Path, name: str, vault_root: Path) -> Project:
        """Create a new project (a single <name>.json setlist file) in the
        given directory."""
        safe_name = sanitize_filename(name)
        proj = cls(parent_dir / f"{safe_name}.json", vault_root)
        proj.create()
        return proj

    def save_setlist(self) -> None:
        """The setlist file (only its songs: their takes go to the vault's
        song_takes.py, whatever setlist they were recorded from)."""
        from .song_takes import save_entries
        save_entries(self.vault_root, self.setlist.tracks)
        data = self.setlist.to_dict()
        for track in data["tracks"]:
            track.pop("preferred_takes", None)
        atomic_write_text(self.setlist_path, json.dumps(data, indent=2))

    def load_setlist(self) -> None:
        """Its songs from the file, their takes from song_takes.py. A file
        from before that, with takes in it: they're read in there (where
        nothing's been chosen since), and the file saved without them."""
        if self.setlist_path.exists():
            from .song_takes import attach
            data = json.loads(self.setlist_path.read_text())
            self.setlist = Setlist.from_dict(data)
            if attach(self.vault_root, self.setlist.tracks):
                try:
                    self.save_setlist()
                except OSError:
                    pass
            self._sync_derived_take_flags()

    def add_song_set_slot(self, label: str, songs: list[dict], duration_seconds: float = 0.0) -> TrackEntry:
        """Add a standing "draw a random song from this set each session"
        slot to the setlist — see TrackEntry's docstring. Unlike
        add_backing_track, there's no file to copy; the slot itself is
        never played directly. `duration_seconds` is the average across
        the set (see inspiration.average_duration)."""
        entry = TrackEntry(
            name=label, backing_track="", is_inspiration_filter=True,
            song_set=[dict(s) for s in songs], duration_seconds=duration_seconds,
        )
        self.setlist.add_track(entry)
        self.save_setlist()
        return entry

    def add_backing_track(
        self, source_path: Path, track_name: str | None = None, duration_seconds: float = 0.0,
        source: str = "upload",
    ) -> TrackEntry:
        """Add a backing track file to the project. Copies the file into
        the vault's shared backing_tracks/ (see takeloom/vault.py), unless
        it's already sitting there (a YouTube download's filename already
        embeds the video's globally unique ID — see youtube.py — so it's
        collision-safe as-is). Anything else gets a short random prefix
        added before copying: backing_tracks/ is shared across every
        project now, so two unrelated projects' local uploads could
        otherwise collide on an ordinary filename like "song1.mp3" and
        silently alias each other.

        `source` ("upload" or "youtube") is recorded on the entry — see
        TrackEntry.source_label() — so completed takes recorded against
        it can name explicitly what backing track they came from."""
        ensure_dir(self.backing_tracks_dir)
        from .audio.formats import LOSSLESS_EXTS, LOSSY_EXT, encode_mp3
        in_vault = source_path.parent.resolve() == self.backing_tracks_dir.resolve()
        lossless = source_path.suffix.lower() in LOSSLESS_EXTS
        if in_vault and not lossless:
            dest = source_path
        else:
            # Only a session's raw recording is kept lossless; a lossless
            # backing track is stored as LAME V2 (audio/formats.py).
            safe_stem = sanitize_filename(source_path.stem) or "track"
            stem = source_path.stem if in_vault else f"{secrets.token_hex(4)}_{safe_stem}"
            dest = self.backing_tracks_dir / f"{stem}{LOSSY_EXT if lossless else source_path.suffix}"
            if lossless:
                encode_mp3(source_path, dest)
                if in_vault:
                    source_path.unlink(missing_ok=True)
            else:
                shutil.copy2(source_path, dest)
        name = track_name or source_path.stem
        entry = TrackEntry(name=name, backing_track=dest.name, duration_seconds=duration_seconds, source=source)
        self.setlist.add_track(entry)
        self.save_setlist()
        return entry

    @staticmethod
    def list_projects(parent_dir: Path) -> list[Path]:
        """List existing projects (setlist files) in a directory."""
        if not parent_dir.exists():
            return []
        return sorted(p for p in parent_dir.iterdir() if p.is_file() and p.suffix == ".json")
