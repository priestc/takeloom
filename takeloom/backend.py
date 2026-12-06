"""Backend abstraction: everything a UI tab needs.

`LocalBackend` talks directly to local config, disk, and audio/video
hardware — the UI tabs' behavior, extracted behind an interface. (It once
had a remote twin for remote mode; that's gone. The vault's web UI reaches
a recording node's LocalBackend through node_rpc.py instead.)

Nothing in this module touches tkinter. Callers on the UI side are
responsible for running blocking calls on a background thread and
marshalling results back to the Tk thread (e.g. via `widget.after(0, ...)`).
Event callbacks registered via `on_event`/camera-preview frame callbacks may
be invoked from a non-UI thread for the same reason.
"""

from __future__ import annotations

import datetime
import json
import random
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .audio.filters import CompressorSettings
from .audio.pitch import effective_tuning, nearest_target
from .audio.scarlett2_direct_monitor import FOCUSRITE_DEVICE_NAME, monitor_mix_buses, set_channel_gains
from .audio.stream_guard import close_stream, keep_alive
from .config import DEFAULT_CONFIG_PATH, INSTRUMENT_LABELS, MAX_INSTRUMENT_VOLUME_PERCENT, Instrument, StudioConfig
from .phone_camera.protocol import DEVICE_PREFIX, is_phone_device, phone_device_id
from .project import REQUESTED_SONGS_SETLIST, SESSION_SETLIST, Project, Setlist, TakeInfo, TrackEntry
from .processing.splicer import CLEAN_MIX_FLAC
from .utils import atomic_write_text, ensure_dir, timestamp_now, wall_timestamp
from .audio.sync_click import VERSION as SYNC_CLICK_VERSION


def _sounddevice_unavailable_message(e: Exception) -> str:
    """BackendError text for a failed `import sounddevice` — with the
    install command when it's PortAudio that's missing (see
    portaudio_support.py)."""
    message = f"sounddevice unavailable: {e}"
    if "portaudio" in str(e).lower():
        from .portaudio_support import install_command
        command = install_command()
        if command:
            message += f"\nInstall PortAudio with:  {command}"
    return message


class BackendError(Exception):
    """Raised by any Backend method on failure. Message is safe to show to the user."""


class SessionOpenCancelled(BackendError):
    """start_recording gave up opening a session: Stop was pressed meanwhile."""


SESSION_OPEN_CANCELLED = "Session stopped before it started."


# The breather between a song ending naturally and the auto-advanced next
# one starting to play — long enough to reset hands, short enough that the
# session keeps its momentum. The session capture rolls straight through it.
AUTO_ADVANCE_GAP_SECONDS = 2.0
# A shuffled setlist (Setlist.shuffle_minutes) has its songs drawn and
# downloaded at session open for this many times its minutes — headroom
# for songs skipped with Next (nothing's downloaded mid-session; past that,
# only songs already on disk are drawn).
SHUFFLE_PREFETCH_MARGIN = 2.0
# What a song of unknown length counts as, filling a shuffle's minutes.
SHUFFLE_UNKNOWN_SONG_SECONDS = 240.0
# Every session plays SESSION_SETLIST ("Up next", project.py): made by
# the vault, for the session's instrument, as the session opens — the
# takes requested of it, then its overflow setlist
# (LocalBackend._fill_session_setlist). Nothing on a node picks or edits
# the setlist a session plays; Next skips a song.

# "Train"'s two capture windows ("play your highest/lowest note") — long
# enough to average out a shaky start and settle on a steady pitch.
_INSTRUMENT_TRAIN_CAPTURE_SECONDS = 3.0


@dataclass
class StartRecordingRequest:
    project_name: str
    instrument_name: str
    track_index: int


EventCallback = Callable[[str, dict], None]
# (camera_device, jpeg): one callback receives every camera's frames,
# tagged with which camera (one of session_cameras()'s devices) each is from.
FrameCallback = Callable[[str, bytes], None]


class PreviewSubscription:
    """Returned by open_camera_preview(); call close() to stop receiving frames.

    Frames come in two kinds. Every camera's small ones (preview width, ~10
    fps; a phone's ~320px, ~5 fps) go to on_frame, always: thumbnails. Full-
    resolution ones (FULL_PREVIEW_FPS, choppy but sharp) go to on_full_frame,
    only for the cameras set_full_resolution() names: video-ui's program view
    asks for its one camera, so nobody pays for full frames nobody shows."""

    def close(self) -> None:  # pragma: no cover - overridden by subclasses
        raise NotImplementedError

    def set_full_resolution(self, cameras: list[str]) -> None:  # pragma: no cover - overridden by subclasses
        raise NotImplementedError


# A completed take's audio: LAME V2 .mp3 now (audio/formats.py), lossless
# .flac for a take from before that.
TAKE_AUDIO_EXTS = (".mp3", ".flac")


def _scan_song_take_files(names: list[str], entry: TrackEntry, completed_dir: Path) -> dict[str, list[dict]]:
    """Every take file of `entry`'s song among `names` (completed_takes/
    filenames: any that aren't take audio are ignored), by label: {label: [{"take_number", "filename",
    "has_video", "has_midi"}, ...]} sorted by take_number — matched by
    utils.take_filename's 'track - label - takeN [source:id]' pattern.
    A file tagged as recorded against a *different* backing track (same
    song name, other audio) is left out, since it wouldn't line up; an
    untagged one (from before tags existed) is kept."""
    import re
    from .take_video import take_has_video
    from .utils import _backing_track_id, sanitize_filename

    prefix = f"{sanitize_filename(entry.name)} - "
    source = entry.source_label()
    expected_tag = f"{source}:{sanitize_filename(_backing_track_id(source, entry.backing_track))}"
    pattern = re.compile(r"^(?P<label>(?:(?! - ).)+) - take(?P<n>\d+)(?: \[(?P<tag>.*)\])?$")
    found: dict[str, list[dict]] = {}
    for name in names:
        stem, ext = Path(name).stem, Path(name).suffix.lower()
        if ext not in TAKE_AUDIO_EXTS or not stem.startswith(prefix):
            continue
        m = pattern.match(stem[len(prefix):])
        if m is None or (m.group("tag") is not None and m.group("tag") != expected_tag):
            continue
        found.setdefault(m.group("label"), []).append({
            "take_number": int(m.group("n")), "filename": name,
            "has_video": take_has_video(completed_dir / name),
            "has_midi": (completed_dir / f"{stem}.mid").exists(),
        })
    for takes in found.values():
        takes.sort(key=lambda t: t["take_number"])
    return found


class Backend(ABC):
    """Interface every UI tab depends on (constructor-injected via AppState)."""

    @abstractmethod
    def hostname(self) -> str: ...

    def close(self) -> None:
        pass

    def clear_playback_cache(self) -> None:
        """Forget every cached playback file (see _playback_cache) and
        delete the scratch copies — the Completed Takes tab's Reload
        button. Purely client-side: these files live on whichever machine
        the UI runs on, so RemoteBackend extends rather than forwards it."""
        import shutil
        _playback_cache.clear()
        shutil.rmtree(Path(tempfile.gettempdir()) / "takeloom_playback", ignore_errors=True)

    # --- config ---

    @abstractmethod
    def get_config(self) -> StudioConfig: ...

    @abstractmethod
    def save_config(self, config: StudioConfig) -> None: ...

    # --- remote vault pairing (see vault_client.py) ---
    #
    # Backend methods rather than something the UI does itself, so pairing
    # runs on — and stores its token in the config of — the machine that
    # actually records and uploads sessions, even when the Studio Setup tab
    # is being driven from a Remote connection.

    @abstractmethod
    def begin_vault_pairing(self, address: str) -> dict:
        """Ask the vault server at `address` to pair with this machine.
        Returns {"url", "request_id", "code"}: show `code` to the user to
        approve on the vault's web page, then poll_vault_pairing()."""
        ...

    @abstractmethod
    def poll_vault_pairing(self, url: str, request_id: str) -> dict:
        """{"status": "pending"|"approved"|"denied"|"expired"}. On
        "approved", the vault URL and its new token have already been saved
        to this backend's config, and are also returned as "url"/"token" so
        an open Studio Setup tab can update its own copy of the config
        (rather than its next Save overwriting them with stale values)."""
        ...

    @abstractmethod
    def check_vault_server(self) -> dict:
        """{"ok": bool, "message": str} — whether the configured vault
        server is reachable and accepts this machine's token."""
        ...

    # --- devices ---

    @abstractmethod
    def list_audio_devices(self) -> list[dict]: ...

    @abstractmethod
    def list_cameras(self) -> list[tuple[str, str]]: ...

    @abstractmethod
    def list_midi_devices(self) -> list[str]:
        """Every currently visible USB MIDI input port name — backs
        Studio Setup's Input dropdown for a "midi-keyboard" Instrument
        (see config.Instrument.midi_device/audio/midi_input.py). Unlike
        list_streamdecks, this *is* forwarded over a Remote connection
        (same as list_audio_devices/list_cameras) since the MIDI keyboard
        is real hardware attached to whichever machine actually runs the
        session (see CLAUDE.md's studio hardware notes), which can be
        configured from a Remote-connected client the same as any other
        device. Returns [] on any failure — never raises."""
        ...

    def list_streamdecks(self) -> list[tuple[str, str]]:
        """(serial_number, label) pairs for every physically attached Stream
        Deck. Concrete default (not abstract) since a Stream Deck is
        inherently local hardware — RemoteBackend has nothing meaningful to
        return and just inherits this empty-list default rather than
        proxying it over the wire, the same reasoning as get_levels()."""
        return []

    @abstractmethod
    def refresh_devices(self) -> None: ...

    # --- projects / setlists ---

    @abstractmethod
    def list_projects(self) -> list[str]: ...

    def pull_setlists(self) -> int:
        """Bring down setlists made or changed on other nodes (via the
        vault). Returns how many changed here."""
        return 0

    @abstractmethod
    def get_setlist(self, project_name: str) -> dict: ...

    @abstractmethod
    def save_setlist(self, project_name: str, setlist_data: dict) -> None: ...

    def next_session_track_index(
        self, project_name: str, instrument_name: str, start_index: int = 0,
    ) -> int | None:
        """Index of the setlist track a session starting at start_index
        plays first, or None if the setlist has no tracks from there on.
        Songs that already have a take for instrument_name are NOT
        skipped: a session plays the setlist in order, and a song that
        comes up again just gets another take (the next take number,
        which becomes the preferred one — see processing/splicer.py).
        instrument_name is unused, kept so callers don't change if a
        per-instrument rule comes back. Up next (SESSION_SETLIST) always
        starts at the top: it's only filled as its session opens.

        The single shared "what's next" primitive every recording-driving
        context (headless takeloom server, the CLI) uses instead of each
        reimplementing this search."""
        if project_name == SESSION_SETLIST:
            return 0
        setlist = Setlist.from_dict(self.get_setlist(project_name))
        return start_index if 0 <= start_index < len(setlist.tracks) else None

    @abstractmethod
    def create_project(self, name: str) -> str:
        """Create a new, empty project. Returns its final (sanitized) name."""
        ...

    @abstractmethod
    def add_local_backing_track(
        self, project_name: str, source_path: str, track_name: str | None = None,
    ) -> dict:
        """Add a local audio or video file as a backing track (a video's
        audio stream is extracted for playback/mixing). `source_path` must
        be reachable on the machine the backend actually runs on —
        RemoteBackend refuses, since a path on the controlling client isn't
        reachable from the remote studio's disk."""
        ...

    @abstractmethod
    def add_youtube_backing_track(
        self, project_name: str, url: str, on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        """Download a full YouTube video (via yt-dlp) and add it as a backing
        track; its audio stream is extracted for playback/mixing as needed.

        If given, on_progress(percent, message) reports live download
        progress — percent is 0-100 when known, else None with just a
        status message. RemoteBackend can't stream this live over its
        simple request/response RPC, so it calls on_progress once with a
        placeholder message instead."""
        ...

    @abstractmethod
    def add_inspiration_backing_track(
        self, project_name: str, artist: str, title: str,
        on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        """Search the inspiration server by artist and/or title and add the
        exact match as a backing track — the Add to Setlist dialog's
        "Inspiration" tab, as opposed to a song set slot
        (add_song_set_slot) which draws a random song from its list
        fresh each session instead of one fixed song. Downloads the audio
        immediately, so this leaves the track fully ready to record.
        Raises BackendError if no exact artist/title match is found (see
        inspiration.select_best_match).

        If given, on_progress(percent, message) reports live download
        progress — inspiration files are full-quality and can take a
        while. RemoteBackend can't stream this live over its simple
        request/response RPC, so it calls on_progress once with a
        placeholder message instead, same as add_youtube_backing_track."""
        ...

    @abstractmethod
    def add_song_set_slot(self, project_name: str, label: str, songs: list[dict]) -> dict:
        """Add a standing setlist "song set" slot: each session draws one
        song at random from `songs` — a fixed list of inspiration-server
        track dicts (as from search_inspiration_titles/
        find_inspiration_track/search_inspiration_by_filter) — instead of
        one fixed song. See TrackEntry's docstring and _resolve_filter_
        slot_for_session. `label` is the slot's display name in the
        Setlist list."""
        ...

    @abstractmethod
    def find_inspiration_track(self, artist: str, title: str) -> dict:
        """The one inspiration-server track exactly matching artist/
        title (see inspiration.select_best_match), without downloading or
        adding anything — for typing a song into a song set by hand when
        it wasn't picked off the Title autocomplete. Raises BackendError
        if there's no exact match."""
        ...

    @abstractmethod
    def get_filter_slot_previews(self, project_name: str) -> list[dict | None]:
        """Read-only preview of what each song set slot in project_name's
        setlist would currently draw, one entry per setlist track in order
        (None for an ordinary track). Each slot's entry is {"match_count":
        N, "next_up": {label: name_or_None}} — match_count is how many
        songs are in the set, and next_up is, for every configured
        instrument label, a random pick from it (see _pick_filter_match),
        without committing to anything. Meant to be called once when a
        project is opened in the UI (see record.py's Setlist panel) so the
        picks shown stay stable for the rest of that visit rather than
        re-randomizing on every setlist redisplay."""
        ...

    # --- sessions (browse/correct past recordings) ---

    @abstractmethod
    def list_sessions(self) -> list[dict]:
        """Every past session found under the vault's sessions/ directory
        (see vault.vault_session_dir), newest first: each dict has
        `session_dir` (opaque id — pass back to the other session methods),
        `date` (session_log.json's own wall_time, not derived from the
        directory name, which is filename-sanitized and thus lossy),
        `project`, `instrument`, `track_names` (deduplicated, from the
        session's logged events), `status_summary` ("N completed takes",
        or "Pending processing" before process_session has run — see
        _session_summary), `duration` (m:ss, or h:mm:ss past an hour —
        the last logged event's timestamp, i.e. time elapsed since the
        session started), and `processed` (the same thing status_summary
        being "Pending processing" already tells you, as a plain bool —
        see ui/app.py's startup check, which processes the vault's own
        latest session automatically if this is ever False for it).
        Only sessions still present on local disk — one already pruned
        to a remote-only vault (session_vault_mode "remote", see vault.
        sync_and_maybe_prune) won't show up here."""
        ...

    @abstractmethod
    def get_session_detail(self, session_dir: str) -> dict:
        """Full session_log.json contents for `session_dir` (a `session_dir`
        value from list_sessions()), plus, for each track name it touched,
        exactly which take(s) *this session* produced for it — never a
        take some other session made for the same track/song, and never
        one of this session's own that's since been superseded by a later
        session's re-record. Sourced from session_log.json's own "takes"
        snapshot (written by processing/splicer.py's process_session once
        it finishes splicing this session — one entry per take, in the
        same shape reassign_take/analyze_take's `instrument_name` param
        expects; kept in sync by reassign_take if a take it names is later
        renamed — see that method's docstring). Each track's entry also
        reports whether it was a song set draw
        (session_log.json's filter_slot_draws) — reassign_take/
        analyze_take both work on those the same as any other take (see
        reassign_take's docstring) — and a `status`: "completed" (a take
        is on file), "skipped"/"stopped early" (the play-through was
        abandoned — see processing/splicer.py's module docstring),
        "recorded, not filed" (reached the end of the song but still has
        no take on file — abnormal once processing has run; usually
        means process_session raised partway through), or "pending"
        (this session hasn't been through process_session at all yet, so
        nothing about its outcome is known — see _track_take_status).

        Also adds `date_display` (the session's start time, spelled out —
        see _format_session_datetime), `duration` (m:ss/h:mm:ss, time
        elapsed since it started), `vault_tags` (which of this session's
        own raw files — "flac"/"midi"/"video" — are still present in the
        local vault right now; not the same question as a take's own
        has_video/has_midi, which is about a file already filed into a
        project), and `processed` (whether process_session has been run
        on this session at all yet — the same thing every per-track
        `status` above being "pending" would already tell you, just
        answered once for the whole session rather than per track, for
        deciding whether to show process_pending_session's button)."""
        ...

    @abstractmethod
    def process_pending_session(self, session_dir: str) -> str:
        """Run processing/splicer.py's process_session on `session_dir`
        right now, synchronously, rather than waiting for whatever would
        normally trigger it — the session having just ended live in this
        same process (see backend.py's _end_session/_process_session).
        Covers two cases: a session process_session simply hasn't reached
        yet for any reason, and recovering one whose owning process died
        mid-recording (a crash, power loss) before it ever got the
        chance — parse_session_log tolerates a log that just stops with
        no closing event at all for exactly this reason (see its
        docstring), closing out whatever was still open using session.
        flac's own actual length rather than losing it outright. Also
        runs vault.sync_and_maybe_prune afterward, same as the live path,
        so a "remote" vault session gets pushed off local disk the same
        way it normally would once its takes are safely spliced out.
        Raises BackendError if `session_dir` isn't available locally
        (nothing to process from), or is the session currently actively
        recording (wait for it to end first)."""
        ...

    @abstractmethod
    def delete_session(self, session_dir: str) -> dict:
        """Permanently delete `session_dir` and everything it produced:
        its directory (raw flac/video/MIDI and session_log.json) locally
        and on the remote vault, plus every take its "takes" snapshot
        lists (see get_session_detail) — the take files themselves
        (.flac/.mp4/.mid, local and remote vault) and their entries in
        every project setlist and the shared inspiration-take index, so
        each such track is left with no take for that label (an older
        take file of the same song isn't promoted in its place). The
        remote vault is cleaned first; if that fails nothing local is
        touched. Returns {"takes_deleted": N}. Raises BackendError while
        any session is recording or still processing (its in-memory
        setlist could write deleted takes back), or if `session_dir`
        isn't found."""
        ...

    @abstractmethod
    def correct_session_instrument(self, session_dir: str, new_instrument: str) -> None:
        """Fix the historical record alone: rewrite session_log.json's
        instrument/instrument_label fields (pulled from `new_instrument`
        in the current StudioConfig). Does not touch any take file,
        setlist.json, the shared inspiration-take index, or the session
        directory's own name (its instrument suffix is cosmetic — nothing
        reads it back out) — see reassign_take for the take-file side, a
        separate and more consequential action. Independent of
        reassign_take: calling this first does not change what
        reassign_take treats as the take's old instrument, since that's
        passed in explicitly rather than re-read from this same field."""
        ...

    @abstractmethod
    def reassign_take(self, session_dir: str, track_name: str, old_instrument: str, new_instrument: str) -> None:
        """Re-file one specific take — the one currently sitting under
        `old_instrument` for `track_name` — under `new_instrument`
        instead: renames the take file(s) on disk, and re-keys it either
        in the project's setlist.json (an ordinary track), or in the
        shared vault-wide inspiration_takes.json index (a track drawn
        from a song set slot — see TrackEntry's docstring for
        why its take never lives on the setlist entry itself; session_
        dir's own session_log.json records exactly which shared-index
        entry a song set slot drew via filter_slot_draws, so this is just
        as reliable either way — same lookup get_session_detail/
        analyze_take already use). For an ordinary, non-filter track
        that's also inspiration-sourced, both the setlist entry and the
        shared index get updated, same as ever. Both `old_instrument` and
        `new_instrument` are instrument *labels* (one of config.
        INSTRUMENT_LABELS) — takes are filed by label, not by which
        specific piece of gear played them (see TrackEntry.
        preferred_takes) — not a particular Instrument's full_name.
        `old_instrument` is passed explicitly (typically whatever
        get_session_detail's `current_take` reported) rather than re-read
        from session_dir's session_log.json, so this gives the right
        answer regardless of whether correct_session_instrument has
        already been called on the same session.

        Also best-effort updates session_dir's own "takes" snapshot (see
        get_session_detail's docstring) to the new filename, so this
        session keeps showing (and, via get_take_playback_path, keeps able to
        actually fetch) the take it produced instead of a now-stale
        reference to the pre-rename filename — silently, since this is
        secondary to the reassignment itself actually succeeding; a log
        read/write failure just leaves it as-is rather than failing the
        whole call.

        Raises BackendError if `new_instrument` isn't a recognized
        label, `track_name` isn't one of session_dir's tracks, or if
        there's no take currently filed under `old_instrument` to
        reassign."""
        ...

    @abstractmethod
    def analyze_take(self, session_dir: str, track_name: str, instrument_name: str) -> dict:
        """Run the take currently filed under `instrument_name` (a
        label — takes are filed by label, see TrackEntry.preferred_takes)
        for `track_name` through the frequency-based instrument
        classifier (audio/instrument_classifier.py's classify_audio_file)
        and report which configured instrument *label* its actual
        recorded audio most resembles — a read-only diagnostic behind the
        Sessions tab's "Analyze" button, to flag a take that may have
        been filed under the wrong label in the first place (the reason
        to reach for reassign_take). Works for a song set
        draw too, same as reassign_take (looked up from the shared
        vault-wide inspiration-take index, same as get_session_detail).
        Narrows the comparison to instruments on the take's own
        TakeInfo.input_label (the physical input it was actually recorded
        from, captured at record time — see _SessionEvent/CompletedTake)
        — the most precise possible scope, since it's an immutable fact
        about the take rather than derived from today's config, and
        survives the take's label being renamed or removed entirely.
        Narrowing to unrelated hardware inputs is avoided because it
        would reintroduce the classifier's bias toward whichever
        candidate has the widest default frequency range. If nothing
        currently configured shares that input (e.g. the instrument's
        since been removed from config) — precisely the take most worth
        analyzing, since there's no other way left to tell where it
        belongs — falls back to comparing against every currently
        configured instrument instead of refusing; the same bias caveat
        applies there with less precision, but a possibly-imprecise guess
        beats none. Returns {"guess": str | None, "confidence": float} —
        guess (a label) is None if the take's audio had no non-silent
        windows to analyze (e.g. it's silence). Never modifies anything.
        Raises BackendError if `track_name` isn't one of session_dir's
        tracks, there's no take currently filed under `instrument_name`
        (same as reassign_take), the take's file isn't available locally
        right now (e.g. pruned under "remote" vault mode), or no
        instruments are configured at
        all to compare against."""
        ...

    @abstractmethod
    def ensure_take_local(self, project_name: str, filename: str) -> str:
        """Make sure a specific take file (`filename`, relative to
        project_name's completed_takes_dir — as named in a get_session_
        detail/reassign_take/analyze_take take dict) actually exists on
        *this machine's* local disk, downloading it from the configured
        remote vault if it doesn't (same reasoning as vault.
        ensure_setlist_files_local, just for one arbitrary already-named
        file rather than everything a setlist currently needs — a
        Sessions tab take can be one no project currently has as its
        *preferred* take at all, e.g. superseded by a later reassign_
        take). Returns the local absolute path as a string. Raises
        BackendError if it's not local and either no remote vault is
        configured or the download fails.

        Local-only: on a Remote connection this would download to the
        *server's* disk, useless to a client that wants to actually play
        the file — RemoteBackend refuses outright; see get_take_playback_path for the
        Remote-capable equivalent, which uses this method server-side as
        a step of its own, not by calling this one directly over the
        wire."""
        ...

    @abstractmethod
    def ensure_backing_track_local(self, take_filename: str) -> str:
        """Make sure the backing track of the song `take_filename` (any one
        of its current takes — resolved the same way edit_backing_track
        does) exists on *this machine's* vault disk — downloading it from
        the inspiration server or the remote vault if not — and return
        its path. Local-only, like ensure_take_local: RemoteBackend
        refuses; see get_backing_playback_path for the Remote-capable
        equivalent."""
        ...

    @abstractmethod
    def get_backing_playback_path(self, take_filename: str) -> str:
        """Like get_take_playback_path, for the backing track of the song
        `take_filename` belongs to — a path on the caller's own machine
        (fetched from the studio over Remote) for the Completed Takes
        mixer's "Backing track" strip. Raises BackendError if it can't be
        made available."""
        ...

    @abstractmethod
    def get_take_video_path(self, filename: str, camera: str = "") -> str:
        """A local, playable video of completed take `filename` (as named in
        a take dict) from `camera` (a camera's label; "": the take's
        default, the camera on the program feed when it started), cut from
        that camera's session video on demand — see
        take_video.py. Uses a legacy per-take .mp4 if one exists; else cuts
        the clip here if the session is on local disk; else has the remote
        vault server cut it (it caches the result) and downloads that. The
        returned file lives in a temp cache, not the vault. Raises
        BackendError if the take has no video or it can't be produced.
        Can take a while (a re-encode) the first time for a given take."""
        ...

    @abstractmethod
    def get_take_playback_path(self, project_name: str, filename: str, label: str) -> str:
        """Return a path, on whichever machine the caller is actually
        running on, to a playable copy of a specific take file (see
        ensure_take_local for what `filename` means and the local-
        availability guarantee this gives first) — for the UI's built-in
        player (ui/audio_player.py) to play. The point being that a UI
        tab can call this identically whether app_state.backend is local
        or a Remote connection, and gets a file on its own disk either
        way, unlike ensure_take_local. Raises BackendError under
        the same conditions ensure_take_local does.

        `label` is the take's own instrument label (e.g. a Sessions-tab
        take row's `take["instrument"]`, or a Completed Takes row's
        `take["instrument"]`) — the take file itself is always raw on
        disk (see AudioEngine._callback), so if that label's compressor
        (StudioConfig.compressor_for_label) is enabled, this processes a
        scratch temp copy through it (see audio.filters.apply_compressor)
        and returns *that*, leaving the original file untouched. Returns
        the original's path, no temp copy, if that label's compressor
        is disabled."""
        ...

    @abstractmethod
    def list_completed_takes(self) -> list[dict]:
        """Every completed take currently on file, vault-wide — behind
        the Completed Takes tab, which (unlike Sessions) isn't scoped to
        one session or project. Gathered from every project's own
        setlist.json (an ordinary track's preferred_takes) plus the
        shared vault-wide inspiration-take index (vault.py's
        load_inspiration_index) — the only place a take drawn from an
        song set slot is ever recorded, since a song set slot's
        own TrackEntry.preferred_takes stays empty forever (see
        TrackEntry's docstring) — deduplicated by filename, since a
        non-filter inspiration-sourced track's take is written to both.
        Each dict: {"track_name": str, "instrument": str (a label),
        "filename": str, "take_number": int, "has_video": bool,
        "has_midi": bool, "volume": float, "recorded_at": float | None,
        "trim_start_seconds": float, "trim_end_seconds": float,
        "backing_source": str, "backing_duration_seconds": float | None},
        sorted by
        track_name. The last two are the song's current non-destructive
        "edit backing track" trim (see edit_backing_track) — 0.0/0.0 if
        it's never been trimmed — carried here so a caller (play_song_
        takes, or the edit dialog reopening on an already-trimmed song)
        doesn't need a second lookup just to read them back.
        backing_source is TrackEntry.source_label() — "inspiration",
        "youtube", or "upload" — where the song's backing track came from.
        backing_duration_seconds is the backing track's full, untrimmed
        length (None if never measured) — the range the Completed Takes
        tab's trim editor (ui/backing_trim_editor.py) lets you crop within.
        A take
        superseded by a later reassign_take/re-record
        no longer appears here, same as it wouldn't in any project's
        setlist — this reflects each track+label's *current* take, not
        every file ever written to completed_takes/. Those older files
        are still offered, though: "alternate_takes" lists every take of
        this row's song+label found in completed_takes/ (this one
        included), and "unpreferred_takes" maps each *other* label that
        has take files for this song but no current take ("no preferred
        take") to its own such list — the Completed Takes mixer's take
        dropdowns, which switch between them via set_preferred_take.
        Each listed take: {"take_number", "filename", "has_video",
        "has_midi"}, sorted by take_number. Only files recorded against
        this song's own backing track count (see _scan_song_take_files).

        recorded_at is the take file's own filesystem mtime (a Unix
        timestamp), or None if it isn't on local disk right now (e.g.
        pruned under "remote" vault mode) — there's no dedicated "when
        was this actually recorded" field tracked anywhere else, and
        deriving it would mean either a network round trip per take just
        to list them (unacceptable for what's otherwise a fast, local-
        only read) or reconstructing it from session history, which
        predates plenty of existing takes anyway. mtime survives a
        reassign_take rename (same-filesystem renames don't touch it),
        so this stays meaningful even for a take that's been re-filed
        under a different label since it was recorded."""
        ...

    @abstractmethod
    def set_preferred_take(self, take_filename: str, instrument: str, new_filename: str | None) -> None:
        """Make `new_filename` — one of list_completed_takes' alternate_
        takes/unpreferred_takes for this song and `instrument` (a label)
        — the song's current take for that label, or with None, clear it
        ("no preferred take") so the label has no take at all. The take
        files themselves are never touched. `take_filename` is any one
        current take of the song, resolving *which* song exactly as
        edit_backing_track does — every matching record (a project's own
        TrackEntry and/or the shared inspiration-take index) is updated.
        Raises BackendError if no record references `take_filename` or
        `new_filename` isn't a take of this song for `instrument`."""
        ...

    @abstractmethod
    def get_song_mix(self, track_name: str) -> dict | None:
        """The Completed Takes mixer's saved settings for `track_name` —
        {"track_name", "volumes": {label: gain}, "muted": [label, ...],
        "saved_at"} — or None if none has been saved. See vault.py's
        load_song_mix."""
        ...

    @abstractmethod
    def export_song_mix(
        self, track_name: str, tracks: list[dict], trim_start_seconds: float, trim_end_seconds: float,
        dest_path: str,
    ) -> dict:
        """Render the Completed Takes mixer's current mix of `track_name`
        to an MP3 (LAME V2) at `dest_path` on this machine, and keep a copy
        in the vault (final_mixes/<song>.mp3). `tracks` is the mixer's
        strips in its player's order: {"filename": a take's file, "label":
        its instrument label, "gain"} for each take, and {"backing": true,
        "take_filename": any take of the song, "gain"} for the backing
        track. Mixed exactly as the mixer plays it (the take's compressor,
        the backing's pitch correction, the trim), except that each take
        comes from its lossless original (take_original.py), never its
        .mp3. Returns {"path", "notes": [...]}: a note per take that had
        no lossless original left and was mixed from its .mp3 instead."""
        ...

    @abstractmethod
    def save_song_mix(self, track_name: str, volumes: dict[str, float], muted: list[str]) -> dict:
        """Save the Completed Takes mixer's settings for `track_name` into
        the vault (mixes/<song>.json — see vault.py's save_song_mix),
        returning the saved mix in get_song_mix's shape."""
        ...

    @abstractmethod
    def edit_backing_track(
        self, take_filename: str, trim_start_seconds: float, trim_end_seconds: float,
    ) -> dict:
        """Non-destructively crop a song's backing track — for a long
        unwanted intro/outro — by `trim_start_seconds` off the start
        and/or `trim_end_seconds` off the end. No audio file is ever
        touched: this only sets TrackEntry.trim_start_seconds/
        trim_end_seconds (replacing, not adding to, whatever was set
        before), which every current and future consumer of this song's
        backing_track/preferred_takes applies as a virtual playback
        window instead — see _load_track_locked (a session recording a
        new take, or layering an existing one in), the Video Check path,
        _resolve_filter_slot (a song set slot redrawing this
        same song later inherits the trim from the shared index), and
        the Completed Takes mixer (ui/song_mixer.py). A newly recorded take is therefore already
        exactly the trimmed length with nothing further to do; an
        existing take recorded before the trim was set gets the identical
        window applied at playback/mix time instead, so it stays in sync
        with the now-"shorter" backing track without its file ever being
        rewritten. (A take's video/MIDI sidecar isn't windowed this way
        yet — only its audio is — so review playback of either still
        includes the untrimmed footage/performance for now.)

        `take_filename` is any one current take's filename (a Completed
        Takes row's `take["filename"]`) — used only to resolve *which*
        song this is: every project's setlist is scanned for the
        TrackEntry whose preferred_takes contains it, and the shared
        vault-wide inspiration-take index (vault.py) is checked the same
        way, so this also works for a song a song set slot
        drew (which has no TrackEntry of its own — see TrackEntry's
        docstring) as long as it has at least one take recorded. Every
        record found that way is updated (an ordinary, inspiration-
        sourced track has both its own setlist entry and a mirrored
        shared-index entry — see reassign_take's docstring for that same
        split) — trim_start_seconds/trim_end_seconds and duration_seconds
        (the *effective*, trimmed length — always re-measured from the
        untouched backing track file, not derived from whatever was
        previously stored) are kept identical across every one of them.

        Returns {"track_name": str, "new_duration_seconds": float,
        "affected_takes": [{"instrument": str, "filename": str}, ...]}
        (every instrument currently on file for this song, across every
        matched record, deduplicated by filename — these are what will
        now play back cropped, not files that were just changed). Raises
        BackendError if no record references `take_filename`, the trim
        amounts are negative, or they'd leave the backing track at ≤0
        seconds (measured against its real, untouched duration)."""
        ...

    # --- inspiration ---

    @abstractmethod
    def search_inspiration_artists(self, partial: str) -> list[str]:
        """Autocomplete suggestions for an inspiration Artist field (the
        song set builder's filter, the Add to Setlist dialog), from the inspiration server's autocomplete endpoint (see
        docs/inspiration-server-autocomplete-api.md). Returns [] rather
        than raising on any failure — this fires on every keystroke, so a
        slow/unreachable server should just mean no suggestions, not an
        error dialog interrupting typing."""
        ...

    @abstractmethod
    def search_inspiration_titles(self, partial: str, artist: str = "") -> list[dict]:
        """Same as search_inspiration_artists, for the Add to Setlist
        dialog's Inspiration tab Title field — narrowed to `artist`'s
        tracks if given. Each result is a full track dict (id/artist/
        title/year/format/duration), not just a title string, so picking
        one off the dropdown can add that exact track directly (see
        add_inspiration_track_by_id) instead of falling back to
        add_inspiration_backing_track's fuzzier by-name search."""
        ...

    @abstractmethod
    def add_inspiration_track_by_id(
        self, project_name: str, track_info: dict,
        on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        """Add a specific, already-known inspiration track directly, with
        no by-name search step — used when `track_info` came straight off
        the Add to Setlist dialog's Title autocomplete (which returns full
        track records — see search_inspiration_titles), so the exact
        track the user picked in the dropdown is the exact track that
        gets added, instead of add_inspiration_backing_track's fuzzier
        search-then-guess. `track_info` is one of those track dicts
        (id/artist/title/year/format/duration)."""
        ...

    @abstractmethod
    def search_inspiration_by_filter(self, filter_criteria: dict, all_matches: bool = False) -> list[dict]:
        """Inspiration-server tracks matching `filter_criteria` (artist/
        genre/year_min/year_max/duration_min/duration_max) — backs the
        song set builder's "Add from filter" tab. A random sample of at
        most 100 unless `all_matches`, which asks for every match — see
        inspiration._post_track_query."""
        ...

    # --- recording ---
    #
    # All recording happens inside a session: one continuous audio stream
    # (and, with a camera, one continuous video) runs from the moment
    # recording starts until it's explicitly stopped. The controls below
    # only steer backing-track playback and append events to the session
    # log while that stream runs; actual takes are clipped out of the
    # continuous recording afterward by replaying the log — see
    # processing/splicer.py. Nothing heavy (file finalizing, muxing,
    # setlist writes) happens while the session is live.

    @abstractmethod
    def start_recording(self, req: StartRecordingRequest) -> None:
        """Load req's track, cued at 0:00 ("waiting" phase) — beginning a
        session for req's project/instrument first if none is active yet.
        Playback (and thus the take segment) starts on unpause_recording()."""
        ...

    @abstractmethod
    def unpause_recording(self) -> None:
        """Start the cued track's backing playback — logs record_start and
        enters the "recording" phase."""
        ...

    @abstractmethod
    def stop_recording(self) -> None:
        """Stop recording = end the session (see end_session()). A song cut
        off mid-play never becomes a take unless it already ran long enough
        to keep (see processing/splicer.py). No-op when no session is
        active."""
        ...

    @abstractmethod
    def restart_take(self) -> None:
        """Send the playing backing track back to 0:00 — logs back_to_start.
        The take still completes if this play-through reaches the natural
        end."""
        ...

    @abstractmethod
    def next_track(self) -> None:
        """Skip to the next setlist track (whether or not it already has a
        take), and start playing it immediately. The
        in-progress song, if any, is logged as skipped (no take). Also what
        the backend itself does automatically when a song plays to its
        natural end."""
        ...

    @abstractmethod
    def redraw_current_track(self) -> None:
        """Replace the currently loaded track with a different random draw
        from the same setlist "inspiration filter" slot (see TrackEntry's
        docstring in project.py) — unlike next_track(), this stays at the
        same setlist position rather than advancing to the next one. The
        in-progress song, if any, is logged as skipped (no take), same as
        next_track(). Raises BackendError if nothing's loaded or the
        current track isn't a song set slot's draw — callers driving this
        from a Stream Deck key just log that rather than treating it as
        fatal (see recording_driver.py)."""
        ...

    @abstractmethod
    def is_recording(self) -> bool: ...

    def get_levels(self) -> tuple[float, float]:
        """Returns (instrument_peak, backing_peak), each 0.0-1.0, for the
        Record tab's VU meters. Not every backend can report this cheaply
        (e.g. RemoteBackend, absent a dedicated streaming RPC); the default
        is silence rather than an error."""
        return (0.0, 0.0)

    def get_playback_position(self) -> tuple[float, float]:
        """(position_seconds, duration_seconds) of whatever backing track
        is currently loaded in the active engine's mixer — for the Stream
        Deck touchscreen's playback progress bar (see recording_driver.py's
        polling ticker). Same "not every backend can report this cheaply"
        reasoning as get_levels() — RemoteBackend doesn't override this,
        so a Stream Deck driven by a Remote-connected Tk UI just shows no
        progress bar rather than polling it over the network every
        second; (0.0, 0.0) either way means "nothing to show"."""
        return (0.0, 0.0)

    @abstractmethod
    def adjust_backing_volume(self, delta: int) -> None: ...

    @abstractmethod
    def adjust_takes_volume(self, delta: int) -> None: ...

    @abstractmethod
    def adjust_instrument_volume(self, delta: int) -> None: ...

    # --- audio filters (compressor now, more later) ---

    @abstractmethod
    def set_compressor_settings(self, label: str, settings: dict) -> None:
        """Update `label`'s compressor settings (one of INSTRUMENT_LABELS,
        not a particular Instrument's full_name — see StudioConfig.
        compressor_for_label, which is how everything else reads them
        back, including get_config() itself; there's no dedicated getter)
        — persisted for next time, and applied immediately to a
        currently-running recording/video-check/session engine *if* it's
        currently open for an instrument sharing this exact label (mirrors
        adjust_backing_volume/adjust_takes_volume for how "immediately"
        works here). Has no live effect on an "other instrument's take"
        already layered into a running session's monitor mix — those were
        compressed once, offline, at load time (see Mixer.add_source) —
        only takes effect the next time that track is loaded."""
        ...

    @abstractmethod
    def set_synth_voice(self, instrument_name: str, voice: str) -> None:
        """Change instrument_name's (a MIDI-driven Instrument's
        full_name — see config.Instrument.is_midi/midi_device) synth
        voice to `voice` (one of audio.synth.SYNTH_VOICES) — the Record
        page's "Sound" picker, not Studio Setup, is what calls this; a
        MIDI instrument's voice is meant to be changed live while
        playing, not fixed at setup time the way its label/input are.

        Persisted onto that Instrument in config for next time (per
        specific instrument, not per label, since two different MIDI
        instruments could each want a different default voice — unlike
        set_compressor_settings, which is keyed by label) and, if a
        currently-running engine (an active session's, or the ambient
        monitor's) is open for this exact instrument, applied to its
        live Synth immediately (see audio/synth.py's Synth.set_voice) —
        no restart needed, same "immediately" as adjust_instrument_
        volume/set_compressor_settings.

        Raises BackendError if instrument_name isn't a configured
        instrument, isn't MIDI-driven, or voice isn't a recognized
        SYNTH_VOICES value."""
        ...

    @abstractmethod
    def get_voice_switch(self) -> dict | None:
        """The MIDI keyboard the Stream Deck's pre-session "Voice" key
        would act on right now — {"instrument": full_name, "voice":
        current synth voice} — or None if the key shouldn't be shown: no
        session open, the keyboard is connected, and it has no "switch
        voice" control of its own (its keyboard_drivers driver has no
        voice knob). Once
        auto-detect has identified an instrument, only that one counts —
        an identified guitar hides the key even with a keyboard plugged
        in."""
        ...

    @abstractmethod
    def cycle_synth_voice(self) -> dict | None:
        """Advance get_voice_switch()'s keyboard to the next of audio.
        synth.SYNTH_VOICES (wrapping around), exactly as set_synth_voice
        would. Returns the updated get_voice_switch() dict, or None if
        there's nothing to cycle. Raises BackendError mid-session — the
        Stream Deck key is only for picking a voice before starting."""
        ...

    @abstractmethod
    def benchmark_audio_modifiers(self) -> dict:
        """Run audio.benchmark.run_audio_modifier_benchmark() against
        this machine's own current config (sample_rate/buffer_size, and
        every instrument label's compressor_settings) and return its
        result as a plain dict (dataclasses.asdict(ModifierBenchmarkResult)
        plus a "within_budget" bool, since that property doesn't survive
        asdict on its own). Always runs on whichever machine would
        actually run AudioEngine for real — i.e. this method, not the
        rig itself, is what a Remote connection forwards to the studio
        machine, the same way every other real-time-audio-relevant call
        does."""
        ...

    # --- live monitoring mode (Record page headphone mix) ---

    @abstractmethod
    def get_monitoring_mode(self) -> str:
        """Current live monitoring mode for the Record page's headphone
        mix during start_recording()/begin_session() — one of:

        - "production": the headphones hear exactly what's about to be
          written to the take's produced video (backing + other takes +
          the processed instrument, all mixed together) — a direct preview
          of the final result, at the cost of the software mix's small
          round-trip latency.
        - "recording": the instrument is left out of the software mix
          entirely (only backing/other takes play through headphones),
          relying on the audio interface's own zero-latency hardware
          direct monitor for the instrument itself — used while actually
          laying down a take, where latency matters more than hearing the
          finished blend.

        Purely a live toggle — not persisted, and never applied to Video
        Check (always forced to "recording") or the Latency tab's test
        (always monitors the instrument)."""
        ...

    @abstractmethod
    def set_monitoring_mode(self, mode: str) -> None: ...

    @abstractmethod
    def restart_monitoring(self) -> bool:
        """Point the ambient monitor-only stream (see start_monitoring()) at
        whatever config.last_selected_instrument is now — call after
        changing that (e.g. the Record page's instrument dropdown) so live
        listening follows the switch immediately rather than only at next
        startup/resume. A no-op, not an error, if a real take/session/
        video-check/latency test currently holds the hardware, or nothing
        actually changed. Returns whether a monitor stream is open
        afterward."""
        ...

    @abstractmethod
    def on_event(self, callback: EventCallback) -> None: ...

    @abstractmethod
    def off_event(self, callback: EventCallback) -> None: ...

    # --- camera preview ---

    @abstractmethod
    def open_camera_preview(
        self, on_frame: FrameCallback, on_full_frame: FrameCallback | None = None,
    ) -> PreviewSubscription: ...

    @abstractmethod
    def session_cameras(self) -> list[tuple[str, str]]:
        """(camera_device, label) of every camera the Record tab previews and
        a session records: every connected camera that isn't hidden (local
        cameras and Takeloom Camera phones alike — nothing needs adding by
        hand), labeled with the name given in video-ui's Settings ›
        Cameras. A set: none is special, and each records its own
        whole-session video. Changes are announced with a
        "session_cameras_changed" event."""
        ...

    @abstractmethod
    def camera_inventory(self) -> list[dict]:
        """Every camera ever seen (config.known_cameras), for video-ui's
        Settings › Cameras: {"key", "detected_name", "name", "label",
        "hidden", "connected", "device", "first_seen", "last_seen"}. Scans
        for cameras first, so a newly plugged-in one is listed (and
        remembered) straight away."""
        ...

    @abstractmethod
    def get_program_camera(self) -> str:
        """The program ("out") camera: the one the live stream shows, picked
        in the video-ui. One of session_cameras()' devices — the first
        until another is picked, or if the picked one is gone. "" if there
        are no cameras."""
        ...

    @abstractmethod
    def set_program_camera(self, camera_device: str) -> None:
        """Make camera_device the program camera: the live stream switches
        to it, and during a session the switch is logged (session_log.json's
        "program_camera" events) so the streamed video can be rebuilt from
        the cameras' recordings. Announced with "program_camera_changed"."""
        ...

    @abstractmethod
    def get_camera_framing(self, camera_device: str) -> dict:
        """A camera's zoom and pan (phone_camera/framing.py): {"supported",
        "zoom", "x", "y", "min", "max", "lenses", "pan"}. Only Takeloom
        Camera phones can be framed ("supported" False otherwise); "min"/
        "max"/"lenses"/"pan" are what the phone reported it can do."""
        ...

    @abstractmethod
    def set_camera_framing(self, camera_device: str, zoom: float, x: float, y: float) -> dict:
        """Zoom and pan a phone (see get_camera_framing, whose shape this
        returns, clamped to what the phone can do). Remembered per camera
        and sent again whenever the phone connects. Announced with
        "camera_framing_changed"."""
        ...

    @abstractmethod
    def camera_batteries(self) -> dict[str, dict]:
        """Every connected Takeloom Camera phone's battery, by camera device:
        phone_camera/battery.py's summary() — {"level", "charging",
        "minutes_left", "full_hours"}. Changes are announced with
        "camera_battery_changed" ({"camera", ...the same})."""
        ...

    @abstractmethod
    def camera_versions(self) -> dict[str, dict]:
        """camera_device -> {"version", "latest", "outdated"} for each
        connected Takeloom Camera phone: the app version it's running, the
        newest camera release this takeloom knows of, and whether it's
        behind (see phone_camera/app_version.py)."""
        ...

    # --- camera latency test (this machine's hardware) ---

    @abstractmethod
    def start_latency_test(self, instrument_name: str, camera_device: str, play_metronome: bool = True) -> None: ...

    @abstractmethod
    def stop_latency_test(self) -> None: ...

    # --- instrument train (this machine's hardware) ---
    #
    # Studio Setup's per-instrument "Train" button — see
    # audio/instrument_classifier.py for the underlying analysis. Opens
    # instrument_name's own configured input channel (not whatever's
    # "currently selected" elsewhere) and reports progress via
    # "instrument_test_status" events rather than a return value, since
    # it runs for a while and can finish several different ways
    # (trained / stopped).

    @abstractmethod
    def start_instrument_train(self, instrument_name: str) -> None:
        """Guided calibration: opens instrument_name's own input channel
        and walks through two timed capture windows — phase "train_high"
        ("play your highest note"), then "train_low" ("play your lowest
        note") — estimating each note's fundamental frequency (see
        audio/instrument_classifier.py's estimate_pitch) via
        "instrument_test_status" events at each phase change. Finishes by
        emitting phase "trained" carrying freq_min_hz/freq_max_hz in the
        event data — this never writes them to config itself, the caller
        (Studio Setup) fills the instrument row's fields in from the
        event and Save persists it like any other edit, same as every
        other field on that tab. Raises BackendError immediately if a
        session, video check, latency test, another instrument train, or
        a detect-all run is already active — same mutual exclusion as
        those."""
        ...

    @abstractmethod
    def stop_instrument_test(self) -> None:
        """Cancel a running start_instrument_train, if one is — a no-op,
        not an error, if none is. Emits "instrument_test_status" with
        phase "idle" only when it actually stopped something."""
        ...

    # --- detect-all (this machine's hardware) ---
    #
    # Studio Setup's single "Detect" button, above the instrument table
    # rather than next to any one row — opens every configured
    # instrument's own channel at once (grouped by physical device) and
    # listens on each. A channel with only one instrument assigned to it
    # is unambiguous — any signal on it is that instrument, no frequency
    # guessing needed. A channel shared by more than one instrument (e.g.
    # bass and electric guitar wired through the same DI, swapped between
    # takes) is told apart by an InstrumentClassifier (audio/instrument_
    # classifier.py) scoped to just the instruments actually on that
    # channel — unlike the old per-instrument Detect, which compared
    # every configured instrument's frequency band against whatever
    # channel was under test and so was biased toward whichever unrelated
    # instrument elsewhere had the widest default range. Meant to be left
    # running while the performer walks around playing each instrument in
    # turn, so — unlike start_instrument_train — it does not stop itself
    # once something is detected.

    @abstractmethod
    def start_detect_all(self) -> None:
        """Opens every configured instrument's own input channel at once
        and starts listening. Emits "detect_all_status" events:

        - phase "started" right away (its `status` notes any instrument
          skipped because its input isn't available right now, e.g. the
          interface is powered off)
        - phase "detected", with `instrument` set, whenever an
          instrument's channel (or, for a channel shared by several
          instruments, the frequency classifier's current best guess
          among just those) reports a match — order and timing depend
          entirely on what the performer plays. Won't re-fire for the
          same instrument back-to-back (see InstrumentClassifier's own
          docstring), but a channel going quiet (see "channel" below)
          resets that, so the same instrument confirmed again after a
          real gap does re-fire — there's no separate "un-detected"
          signal for a specific instrument, only the channel-level one
          below.
        - phase "channel", with `input_label` and `active` (bool), every
          time a channel's live signal crosses the (silence-gated, ~0.5s-
          held) threshold from quiet to playing or back — independent of
          whether anything's been identified on it yet. This is what
          lets a caller (see ui/detect_test.py's `takeloom detect-test`
          window, the only current caller) turn an indicator back off
          once the performer stops playing, which "detected" alone can't
          do.
        - phase "stats", with `input_label`, `min_hz`, `max_hz`,
          `polyphony`, and `peak_hz` (every individual fundamental found,
          ascending — `polyphony` is just its length), roughly every
          SpectralStatsTracker window (audio/instrument_classifier.py) of
          non-silent audio on a channel — raw frequency content,
          unrelated to whether an instrument's been identified. Behind
          detect-test's "Currently Detected" stats panel and its spectrum
          indicator.

        Runs until stop_detect_all() or the caller's own window closing.
        Raises BackendError immediately if a session, video check,
        latency test, or an instrument train is already active — same
        mutual exclusion as those — or if no instrument's input can
        currently be opened at all."""
        ...

    @abstractmethod
    def stop_detect_all(self) -> None:
        """Stop a running start_detect_all, if one is — a no-op, not an
        error, if none is. Emits "detect_all_status" with phase "stopped"
        only when it actually stopped something."""
        ...

    # --- auto-detect instrument (remote-capable, unlike everything else
    # in this section) ---
    #
    # The Record tab no longer has a manual Instrument dropdown — this is
    # what replaces it. Structurally the same scan as start_detect_all
    # (every configured instrument's own channel, listened to at once,
    # shared channels told apart by a scoped InstrumentClassifier) but
    # with different intent: rather than running indefinitely for a
    # human to walk around and confirm each instrument in turn, this
    # locks onto and reports exactly the first instrument any channel's
    # classifier commits to, tears every stream down, and finishes — a
    # one-shot "which instrument is this session going to be" resolution
    # that then feeds start_recording/begin_session's existing
    # instrument_name parameter unchanged. For now a session still has
    # exactly one instrument, decided once before Record is pressed —
    # there's no mid-session re-detection yet.
    #
    # Unlike start_detect_all/start_instrument_train (Studio Setup tools
    # for someone standing at the machine with the hardware), this has to
    # work from a laptop in Remote mode too, since that's the normal way
    # a session actually gets recorded (see CLAUDE.md) — so both methods
    # are real RPC-backed Backend operations, not "RemoteBackend refuses"
    # stubs. Progress reaches a remote caller the same way start_
    # recording's already does: the call itself only kicks the scan
    # off/stops it, everything else (including the final "detected")
    # arrives via "auto_detect_status" events broadcast to every
    # connected client, local or remote, same as any other backend event.

    @abstractmethod
    def start_auto_detect_instrument(self) -> None:
        """Opens every configured instrument's own input channel at once
        (same scan as start_detect_all) and starts listening. Emits
        "auto_detect_status" events: phase "listening" right away (its
        `status` notes any instrument skipped because its input isn't
        available right now), then phase "detected" — with `instrument`,
        `full_name`, and `label` set — the moment any channel's
        classifier commits to a match, at which point every stream is
        torn down, config.last_selected_instrument is updated to match
        (same as manually picking it used to do), and ambient monitoring
        resumes on that instrument's channel. Unlike start_detect_all,
        this stops itself after the first detection rather than running
        indefinitely. Raises BackendError immediately if a session, video
        check, latency test, instrument train, or a detect-all run is
        already active — same mutual exclusion as those — or if no
        instrument's input can currently be opened at all.

        Also emits "tuner_status" events ({input_label, note, cents,
        frequency_hz}) roughly every quarter-second of non-silent audio
        on any channel, for the Record tab's live tuner needle — see
        audio/instrument_classifier.py's TunerTracker and audio/pitch.py's
        nearest_target. `note`/`cents` are already resolved against
        whichever instrument(s) share that channel's own tuning (or their
        label's default), so a client just displays them; no separate
        lookup needed."""
        ...

    @abstractmethod
    def stop_auto_detect_instrument(self) -> None:
        """Cancel a running start_auto_detect_instrument before it's
        found anything — a no-op, not an error, if none is running (in
        particular, calling this after a "detected" event has already
        fired is always a no-op, since the run already finished and tore
        itself down at that point). Emits "auto_detect_status" with phase
        "stopped" only when it actually stopped something."""
        ...

    # --- sound check (alongside the tuner, once an instrument's identified) ---
    #
    # From the moment auto-detect commits to an (analog) instrument until
    # Play opens its session (or Re-identify starts over), its input level
    # is watched (audio/sound_check.py) and reported in "sound_check_status"
    # events: {"active", "input_label", "state" ("listening"/"ok"/"low"/
    # "very_low"/"hot"/"clipping"), "severity" ("", "ok", "check", "bad"),
    # "peak_db", "change_db" (how far to turn the gain: + up, - down),
    # "text" (what to do, short), "gain_db" (the interface's gain now, where
    # it can be read: a 4i4's input 1 or 2), "auto_gain_available", and
    # "auto_gain": None or {"phase": "running"|"done", "elapsed_s", "ok",
    # "message"}}. {"active": False} once it's over.

    @abstractmethod
    def start_auto_gain(self) -> None:
        """Run the audio interface's own Auto Gain on the identified
        instrument's input (audio/scarlett2_gain.py: a Scarlett 4i4's
        input 1 or 2), in the background: it listens for about ten seconds
        while the performer plays, then sets the gain. Progress and the
        result arrive as "sound_check_status" events. Called again while
        one runs, cancels it. Raises BackendError if there's no sound check
        going, or its input has no gain the interface can set."""
        ...

    # --- video check (this machine's hardware) ---

    @abstractmethod
    def start_video_check(self, req: StartRecordingRequest) -> None:
        """Impromptu, throwaway recording against the currently selected
        backing track (same track/instrument selection as start_recording),
        for the performer to verify mic/camera/levels are set up correctly.
        Never touches the project's completed_takes_dir or setlist. Always
        runs in Recording Monitoring (zero-latency instrument passthrough
        via the audio interface's own hardware direct monitor), regardless
        of the current monitoring_mode setting — it's meant to be played
        the same way a real take would be."""
        ...

    @abstractmethod
    def stop_video_check(self) -> None: ...

    # --- session lifecycle ---

    @abstractmethod
    def begin_session(self, project_name: str, instrument_name: str) -> None:
        """Open the session explicitly, with no track loaded yet — the
        continuous audio (and video) capture plus the event log start here.
        start_recording() calls this itself when no session is active, so
        most contexts never need it directly; the CLI's `start-session`
        command still uses it."""
        ...

    @abstractmethod
    def end_session(self) -> None:
        """Close the session: finalize the continuous recording, save the
        session log, then (in the background) replay the log to clip
        completed takes — and their videos — out of it. stop_recording()
        is the usual way here."""
        ...

    def is_session_active(self) -> bool:
        """Whether a session is currently open. Concrete default (not
        abstract) — always False for a backend that can't know (RemoteBackend
        inherits this unchanged), same reasoning as list_streamdecks()."""
        return False


class _CameraPreviewManager:
    """Owns the capture loops of every local camera being previewed (see
    LocalBackend.session_cameras) and fans
    their JPEG frames out, tagged by device, to any number of subscribers.
    Paused/resumed around exclusive ffmpeg access during recording (mirrors
    RecordFrame's old _stop_preview/_start_preview dance, just headless).
    Takeloom Camera phones never have a loop here: they send their own
    preview frames, pushed in through push_external_frame.

    Full-resolution frames (see PreviewSubscription) go out through
    push_full_frame, only to the subscribers that asked for that camera. A
    capture loop makes them itself; a phone's come from decoding its live
    feed, started and stopped by on_full_wanted with the set of cameras
    anyone wants at full resolution."""

    def __init__(
        self,
        get_camera_devices: Callable[[], list[str]],
        fps: float = 10.0,
        on_error: Callable[[str, str], None] | None = None,
        on_full_wanted: Callable[[set[str]], None] | None = None,
    ) -> None:
        self._get_camera_devices = get_camera_devices
        self._fps = fps
        self._on_error = on_error
        self._on_full_wanted = on_full_wanted
        self._lock = threading.Lock()
        self._subscribers: list[_ManagerSubscription] = []
        self._full_wanted: set[str] = set()
        self._full_lock = threading.Lock()
        # device -> its capture loop's stop event (each loop has its own,
        # so a restart can never revive a loop that hasn't exited yet).
        self._loops: dict[str, threading.Event] = {}
        self._paused = False

    def subscribe(self, on_frame: FrameCallback, on_full_frame: FrameCallback | None = None) -> PreviewSubscription:
        subscription = _ManagerSubscription(self, on_frame, on_full_frame)
        with self._lock:
            self._subscribers.append(subscription)
            if not self._loops and not self._paused:
                self._start_threads_locked()
        return subscription

    def _unsubscribe(self, subscription: "_ManagerSubscription") -> None:
        with self._lock:
            if subscription in self._subscribers:
                self._subscribers.remove(subscription)
            if not self._subscribers:
                self._stop_threads_locked()
        self._full_wanted_changed()

    def _set_full_resolution(self, subscription: "_ManagerSubscription", cameras: list[str]) -> None:
        subscription.full_cameras = set(cameras)
        self._full_wanted_changed()

    def _full_wanted_changed(self) -> None:
        # Its own lock, so two changes can't reach on_full_wanted out of
        # order (and leave a stale set in force).
        with self._full_lock:
            with self._lock:
                wanted = set().union(*(s.full_cameras for s in self._subscribers if s.on_full_frame))
                changed = wanted != self._full_wanted
                self._full_wanted = wanted
            if changed and self._on_full_wanted is not None:
                try:
                    self._on_full_wanted(wanted)
                except Exception:
                    pass

    def full_wanted(self, device: str) -> bool:
        return device in self._full_wanted

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self._stop_threads_locked()

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            if self._subscribers and not self._loops:
                self._start_threads_locked()

    def restart(self) -> None:
        """Force every capture loop to close and reopen its camera device —
        used by refresh_devices() for a camera that wasn't plugged in yet
        when a subscriber first opened the preview (in which case its
        capture thread would have opened, immediately failed, and exited,
        leaving nothing to retry the open on its own), and when the set of
        cameras changes."""
        with self._lock:
            self._stop_threads_locked()
            if self._subscribers and not self._paused:
                self._start_threads_locked()

    def push_external_frame(self, device: str, jpeg: bytes) -> None:
        """Fan a frame from some other source out to the same subscribers as
        the capture loops — VideoRecorder's tee'd preview stream while it
        holds a camera exclusively for a real take/video check (so the
        Record tab's live feed keeps running throughout a recording instead
        of freezing while the loops are paused for ffmpeg's exclusive
        access), or a Takeloom Camera phone's own preview frames."""
        with self._lock:
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            try:
                subscription.on_frame(device, jpeg)
            except Exception:
                pass

    def push_full_frame(self, device: str, jpeg: bytes) -> None:
        """A full-resolution frame, to whoever asked for `device` at full
        resolution."""
        with self._lock:
            subscribers = [s for s in self._subscribers if s.on_full_frame and device in s.full_cameras]
        for subscription in subscribers:
            try:
                subscription.on_full_frame(device, jpeg)
            except Exception:
                pass

    def _start_threads_locked(self) -> None:
        for device in self._get_camera_devices():
            if not device or is_phone_device(device) or device in self._loops:
                continue
            stop_event = threading.Event()
            self._loops[device] = stop_event
            threading.Thread(target=self._run, args=(device, stop_event), daemon=True).start()

    def _stop_threads_locked(self) -> None:
        for stop_event in self._loops.values():
            stop_event.set()  # each running thread notices and exits/releases its camera itself
        self._loops.clear()

    def _report_error(self, device: str, message: str) -> None:
        if self._on_error is not None:
            try:
                self._on_error(device, message)
            except Exception:
                pass

    def _run(self, device: str, stop_event: threading.Event) -> None:
        try:
            import cv2
        except ImportError:
            self._report_error(device, "Camera preview requires opencv-python (cv2), which is not installed.")
            return
        index = int(device) if device.isdigit() else device
        cap = cv2.VideoCapture(index)
        if not cap.isOpened():
            cap.release()
            self._report_error(
                device,
                f"Could not open camera device '{device}'. It may be disconnected, in use by "
                "another app, or lacking camera permission. Reconnect/grant access, then use "
                "↻ Refresh Devices."
            )
            return
        interval = 1.0 / self._fps
        from .video.capture import FULL_PREVIEW_FPS, FULL_PREVIEW_MAX_WIDTH, PREVIEW_WIDTH
        target_width = PREVIEW_WIDTH
        last_full = 0.0
        # Some failure modes (e.g. macOS denying camera permission to this
        # process) leave isOpened() True but every read() failing forever —
        # treat a long unbroken run of failed reads the same as a failed open.
        consecutive_failures = 0
        max_consecutive_failures = round(self._fps * 3)  # ~3 seconds of nothing but failures
        ever_succeeded = False
        try:
            while not stop_event.is_set():
                ok, frame = cap.read()
                if ok:
                    ever_succeeded = True
                    consecutive_failures = 0
                    h, w = frame.shape[:2]
                    now = time.monotonic()
                    if self.full_wanted(device) and now - last_full >= 1.0 / FULL_PREVIEW_FPS:
                        last_full = now
                        full = frame
                        if w > FULL_PREVIEW_MAX_WIDTH:
                            full = cv2.resize(frame, (FULL_PREVIEW_MAX_WIDTH, max(1, int(FULL_PREVIEW_MAX_WIDTH * h / w))))
                        ok3, full_buf = cv2.imencode(".jpg", full, [cv2.IMWRITE_JPEG_QUALITY, 85])
                        if ok3:
                            self.push_full_frame(device, full_buf.tobytes())
                    new_h = max(1, int(target_width * h / w))
                    frame = cv2.resize(frame, (target_width, new_h))
                    # cv2.imencode expects BGR (what cap.read() already returns) — no color
                    # conversion here, or the encoded JPEG's colors come out swapped.
                    ok2, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                    if ok2:
                        self.push_external_frame(device, buf.tobytes())
                else:
                    consecutive_failures += 1
                    if not ever_succeeded and consecutive_failures >= max_consecutive_failures:
                        self._report_error(
                            device,
                            f"Camera device '{device}' opened but never produced a frame — "
                            "check camera permissions for this app, then use ↻ Refresh Devices."
                        )
                        return
                stop_event.wait(interval)
        finally:
            cap.release()


class _ManagerSubscription(PreviewSubscription):
    def __init__(
        self, manager: _CameraPreviewManager, on_frame: FrameCallback, on_full_frame: FrameCallback | None,
    ) -> None:
        self._manager = manager
        self.on_frame = on_frame
        self.on_full_frame = on_full_frame
        self.full_cameras: set[str] = set()
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._manager._unsubscribe(self)

    def set_full_resolution(self, cameras: list[str]) -> None:
        if not self._closed:
            self._manager._set_full_resolution(self, cameras)


@dataclass
class _SessionEvent:
    """One entry in a session's session_log.json — see _ActiveSession.
    `frame` (a position on the session recording's timeline, in samples) and
    the track fields are what post-session take splicing runs on — see
    processing/splicer.py for the event vocabulary and completion rules."""
    timestamp: float  # seconds since session start
    wall_time: str
    event_type: str  # session_start | track_loaded | record_start | back_to_start | song_end | track_skipped | song_stopped | session_end
    details: str = ""
    frame: int | None = None
    track_index: int | None = None
    track_name: str = ""
    # Whichever instrument was active when this event was logged — every
    # event carries its own copy rather than relying on session_log.json's
    # single top-level instrument/instrument_label fields, so that
    # processing/splicer.py's parse_session_log can tell which instrument
    # recorded which take without assuming one instrument for the whole
    # session. Constant across a session's events for now (no mid-session
    # instrument switching yet — see backend.py's Record-tab auto-detect),
    # but logged per-event so that when switching does land, no further
    # session-log schema change is needed. `instrument` is the Instrument's
    # full_name (manufacturer/model) — its only identifying field, see
    # config.py's Instrument.
    instrument: str = ""
    instrument_label: str = ""
    # Which physical input (an InputLabel.label) actually recorded this —
    # same per-event-carries-its-own-copy reasoning as instrument/
    # instrument_label above. This is what ends up on each completed
    # take's own TakeInfo.input_label (see processing/splicer.py's
    # CompletedTake/process_session), letting analyze_take precisely
    # scope its comparison even once a take's label has since been
    # renamed or removed from config — see that method's docstring.
    input_label: str = ""
    # Which sound (audio/synth.py's SYNTH_VOICES — "piano"/"organ") was
    # selected on this instrument when the event was logged — empty for a
    # non-MIDI instrument, where the concept doesn't apply. Same per-event-
    # carries-its-own-copy reasoning as instrument/instrument_label above:
    # processing/splicer.py's take-filing uses this (not "midi-keyboard")
    # as a MIDI take's actual label, so it survives the instrument's voice
    # being changed later, and two voices recorded in the same session
    # file as distinctly as if they were different instruments.
    synth_voice: str = ""
    # The camera a "program_camera" event switched the program feed to
    # (a session_cameras() device). Empty for every other event.
    camera: str = ""

    def to_dict(self) -> dict:
        d = {
            "timestamp": self.timestamp, "wall_time": self.wall_time,
            "event_type": self.event_type, "details": self.details,
            "instrument": self.instrument, "instrument_label": self.instrument_label,
            "input_label": self.input_label, "synth_voice": self.synth_voice,
        }
        if self.frame is not None:
            d["frame"] = self.frame
        if self.track_index is not None:
            d["track_index"] = self.track_index
        if self.track_name:
            d["track_name"] = self.track_name
        if self.camera:
            d["camera"] = self.camera
        return d


def _filter_draw_dict(entry: TrackEntry) -> dict:
    """One song-set draw as session_log.json records it (see
    _save_session_log)."""
    return {
        "name": entry.name, "backing_track": entry.backing_track,
        "duration_seconds": entry.duration_seconds,
        "inspiration_track_id": entry.inspiration_track_id,
    }


# How much of the machine's RAM a session may hold its songs' prepared
# audio in (_prepare_session_audio_locked): a 3-minute song's backing or
# take is about 70 MB.
PREPARED_AUDIO_RAM_FRACTION = 0.3


@dataclass
class _MixSpec:
    """One source a song plays in a session (backend.py's _track_mix_specs),
    not yet loaded — what Mixer.add_source would be called with."""
    name: str
    path: Path
    volume: float = 1.0
    trim_frames: int = 0
    trim_end_frames: int = 0
    compressor_settings: CompressorSettings | None = None
    pitch_cents: float = 0.0

    def key(self) -> tuple:
        """Everything that changes the prepared audio (not the volume,
        applied live): two songs' specs with the same key share one
        prepared array."""
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        comp = self.compressor_settings
        return (self.name, str(self.path), stamp, self.trim_frames, self.trim_end_frames,
                tuple(asdict(comp).values()) if comp is not None and comp.enabled else None,
                round(self.pitch_cents, 3))

    def prepare(self, sample_rate: int):
        from .audio.mixer import prepare_source
        return prepare_source(
            self.name, self.path, sample_rate, volume=self.volume, trim_frames=self.trim_frames,
            trim_end_frames=self.trim_end_frames, compressor_settings=self.compressor_settings,
            pitch_cents=self.pitch_cents,
        )


@dataclass
class _ActiveSession:
    """The recording: one continuous audio stream (session.flac) and, with a
    camera, one continuous video, running from begin_session() until
    end_session(), plus the JSON event log that post-session take splicing
    replays. Tracks are loaded into / played through this one engine; nothing
    is finalized until the session ends. See the Backend recording-section
    comment."""
    engine: object
    project: Project
    inst: object
    midi_input: object | None
    session_dir: Path
    session_start: float  # timestamp_now() at begin_session()
    musician: str
    studio_name: str
    studio_location: str
    session_flac: Path
    session_video: Path
    events: list = field(default_factory=list)
    video_recorder: object | None = None
    session_video_raw: Path | None = None
    session_mix_flac: Path | None = None
    stream_switcher: object | None = None  # phone_camera/vault_stream.py's VaultStream, when streaming
    level_watch: object | None = None  # audio/level_watch.py's: the gain set too high or low
    # Each song's other takes as the stream's insets name them (_stream_playback_state), by song.
    stream_takes: dict = field(default_factory=dict)
    youtube_broadcast_id: str | None = None  # set when a titled broadcast was created/bound for this session
    video_start_wall_time: str | None = None
    video_start_track_name: str = ""
    # Position on the session-audio timeline when the mix/video recording
    # started — the offset splicing needs to map take frames onto the
    # session video's timeline.
    mix_start_frame: int = 0
    # This node's round-trip latency for the session's audio setup, which
    # processing/splicer.py cuts every take that much later by (see
    # take_alignment.py), and where it came from ("measured", or PortAudio's
    # estimate when this setup was never measured). None: not known.
    latency_frames: int | None = None
    latency_source: str = ""
    # Song name -> the backing's start trim (seconds) it was loaded with
    # this session: where in the backing its takes begin (a take recorded
    # against a trimmed backing starts at the trim, not at 0:00 — see
    # take_alignment.take_offset_frames).
    backing_trims: dict = field(default_factory=dict)
    # The track currently loaded in the mixer (None between "no more
    # tracks" and session end) and whether its backing is playing — the
    # session's phase is "recording" while playing, else "waiting".
    current_track: TrackEntry | None = None
    current_track_index: int | None = None
    playing: bool = False
    # Setlist indices that completed a take *during this session* — the
    # setlist itself isn't updated until post-processing, so auto-advance
    # has to remember these itself to not offer the same song twice. A
    # song set slot's own index is added here the moment it's resolved
    # (see _resolve_filter_slot_for_session), not when a take completes —
    # otherwise it would keep getting redrawn every auto-advance cycle
    # within this same session, since its own preferred_takes never gets
    # a take (the take belongs to whatever song got drawn, which is never
    # itself added to the setlist — see _resolve_filter_slot).
    completed_track_indices: set = field(default_factory=set)
    # song-set index -> the TrackEntry drawn for it this session (never
    # added to project.setlist.tracks — see _resolve_filter_slot). Session-
    # only cache: a song set slot revisited later in the same session (e.g. a
    # manual reselect) gets the same resolved track back rather than a
    # fresh random draw each time.
    resolved_filter_picks: dict = field(default_factory=dict)
    # song-set index -> every earlier draw a redraw replaced in
    # resolved_filter_picks, oldest first. A take recorded on one of
    # those (kept if it ran long enough, see processing/splicer.py) must
    # still be filed under its own song, not whichever draw the slot
    # ended up on — see _save_session_log's filter_slot_draw_history.
    replaced_filter_picks: dict = field(default_factory=dict)
    # song-set index -> further draws still waiting their turn for a slot
    # with depth > 1 (TrackEntry.depth), in play order — pre-drawn (and
    # pre-downloaded) at session open by _prefetch_setlist_locked, then
    # popped one at a time by _next_filter_draw_locked.
    queued_filter_picks: dict = field(default_factory=dict)
    # _MixSpec.key() -> MixSource: every song's audio, decoded and
    # processed at session open (_prepare_session_audio_locked), so a song
    # change only swaps arrays in (_prepared_source).
    prepared_audio: dict = field(default_factory=dict)
    # song-set index -> how many of its songs this session has served so
    # far (a redraw replaces one rather than counting as another) —
    # compared against TrackEntry.depth by _next_filter_draw_locked.
    filter_slot_served: dict = field(default_factory=dict)
    # Raw MIDI performance captured alongside the audio (see audio/
    # midi_log.py) when `inst.is_midi` — None for an analog instrument,
    # where the concept doesn't apply. Written out to session_midi.mid
    # at session end (_end_session) and later sliced per-take by
    # processing/splicer.py, so a completed take can be revoiced later.
    midi_log: object | None = None
    # Set when the session camera is a Takeloom Camera phone (see
    # phone_camera/): time.monotonic_ns() when mix recording started — what
    # the phone's clock-synced frame timestamps are measured against — and
    # the recorder, so _save_session_log can record what phone_camera/
    # sync.py needs to line its video up afterwards.
    phone_mix_start_ns: int | None = None
    # Every camera (see LocalBackend.session_cameras), each recording its
    # own whole-session file — _ExtraCameraRecording (named from when one
    # camera was special; video_recorder above is now only ever None).
    extra_cameras: list = field(default_factory=list)
    # time.monotonic_ns() when mix recording started, for the extra
    # cameras' phone sync (same role as phone_mix_start_ns).
    mix_start_ns: int | None = None
    # Whether the local preview loops were paused for ffmpeg to hold the
    # local camera(s) — resumed at session end only if so.
    preview_paused: bool = False
    # A shuffled setlist (Setlist.shuffle_minutes; 0: in order): the
    # setlist from shuffle_from on plays in shuffle_plan's order — (setlist
    # index, the song it plays: the entry itself, or a song set's draw),
    # drawn and downloaded at session open (_shuffle_plan) and popped as
    # songs are reached (_next_shuffled_locked) — until shuffle_deadline
    # (time.monotonic(); set as the first shuffled song loads).
    shuffle_minutes: int = 0
    shuffle_from: int = 0
    shuffle_plan: list = field(default_factory=list)
    shuffle_deadline: float | None = None


@dataclass
class _ExtraCameraRecording:
    """One extra camera's recording within a session (_ActiveSession.
    extra_cameras). Its file names are flat in the session dir — the
    vault only uploads a session's top-level files (vault_client.py)."""
    device: str
    label: str
    recorder: object
    raw_file: str    # what the recorder writes (a phone: its live feed)
    final_file: str  # the finished video, muxed with the session's audio by processing/splicer.py
    upload_file: str = ""  # a phone's own full-quality recording lands here (phone_camera/hub.py)

    def log_entry(self, mix_start_ns: int | None) -> dict:
        entry = {"device": self.device, "label": self.label, "file": self.raw_file, "final_file": self.final_file}
        if self.upload_file:
            entry["upload_file"] = self.upload_file
            entry["phone_camera"] = self.recorder.session_log_info(mix_start_ns)
        return entry


def _camera_file_stem(index: int, label: str) -> str:
    """camera1_samsung, camera2_iphone-16, ... — one per camera recorded,
    in session_cameras() order. (Before cameras were a set, the first
    camera was session_video.mp4 and these started at 2.)"""
    slug = "".join(ch if ch.isalnum() else "-" for ch in label.lower()).strip("-")
    slug = "-".join(part for part in slug.split("-") if part)[:40]
    return f"camera{index}_{slug or 'camera'}"


@dataclass
class _ActiveLatencyTest:
    engine: object
    video_recorder: object
    metronome_wav: Path
    take_path: Path
    video_raw: Path
    mix_flac: Path
    final_video: Path
    camera_paired_with_preview: bool  # True if this test's camera is the one open_camera_preview streams


class _ActiveLatencyMeasure:
    """Holds the _active_latency_test slot while measure_latency runs, so
    nothing else opens the interface meanwhile. Its engine is
    latency_measure.py's own."""
    engine = None


@dataclass
class _ActiveVideoCheck:
    engine: object
    video_recorder: object | None
    take_path: Path
    video_raw: Path | None
    mix_flac: Path | None
    final_video: Path | None
    midi_input: object | None = None


class _EngineInputTap:
    """One of auto-detect's classifier callbacks, fed from an already-
    running AudioEngine's input (AudioEngine.add_input_sink) rather than
    its own sd.InputStream — same stop()/close() shape, so it sits in the
    same `streams` list and gets torn down the same way."""

    def __init__(self, engine, callback) -> None:
        self._engine = engine
        self._callback = callback
        engine.add_input_sink(callback)

    def stop(self) -> None:
        self._engine.remove_input_sink(self._callback)

    def close(self) -> None:
        self.stop()


@dataclass
class _ActiveMonitor:
    """A live-listening-only audio stream — no recorder/session attached,
    just the instrument audible in the headphones. Opened by
    start_monitoring() for config.last_selected_instrument as soon as the
    backend starts, so Production/Recording monitoring mode (and the
    Instrument Volume dial) has something to act on before Record is ever
    pressed. Superseded (see _close_active_monitor()/start_recording()) the
    moment anything else needs the audio hardware.

    `all_inputs`: this is the all-inputs monitor instead (see Backend.
    _build_all_inputs_engine) — every input channel plus every connected
    MIDI keyboard at once, `inst` None, and `midi_inputs` holding one open
    MidiInput per keyboard."""
    engine: object
    inst: object | None
    midi_input: object | None = None
    all_inputs: bool = False
    midi_inputs: list = field(default_factory=list)
    # The all-inputs monitor's Synth per keyboard, keyed by lowercased
    # midi_device — so set_synth_voice can reach the right one live.
    synths_by_device: dict = field(default_factory=dict)


@dataclass
class _ActiveInstrumentTest:
    """A Studio Setup "Detect"/"Train" run — see Backend.start_instrument_
    detect/start_instrument_train. stop_event is set the moment the test
    ends for any reason (detected/trained/timed out/explicitly stopped),
    so a background phase's late-arriving result (e.g. a capture window
    that was already mid-flight when Stop was clicked) knows to discard
    itself instead of emitting a stale status or advancing to a phase
    that no longer has an engine to listen on."""
    engine: object
    instrument_name: str
    stop_event: threading.Event


@dataclass
class _ActiveDetectAll:
    """A Studio Setup "Detect" run across every configured instrument at
    once — see Backend.start_detect_all. One raw sd.InputStream per
    distinct resolved input device (instruments sharing a device share
    its stream, each read from its own channel within it) rather than an
    AudioEngine per instrument, since this needs no playback/mixing, just
    listening. stop_event is set the moment the run ends, so a channel's
    late-arriving detection (already mid-flight when Stop was clicked)
    knows to discard itself instead of emitting a stale event."""
    streams: list
    stop_event: threading.Event


@dataclass
class _ActiveAutoDetect:
    """The Record tab's "no instrument dropdown anymore" auto-detect run
    — see Backend.start_auto_detect_instrument. Structurally the same as
    _ActiveDetectAll (raw per-device sd.InputStreams, no engine) but with
    different intent: this one locks onto and reports exactly one
    instrument the moment any channel's classifier commits to a match,
    then tears itself down — it's a one-shot "which instrument is this
    session going to be" resolution, not Studio Setup's leave-it-running
    walk-around-and-confirm-everything tool. Kept as a separate dataclass
    (and separate mutual-exclusion slot) rather than reusing
    _ActiveDetectAll so the two features can't be confused for each other
    or accidentally torn down by the wrong stop_*/guard path."""
    streams: list
    stop_event: threading.Event


# Scratch playback file -> the inputs it was last rendered from. Lets
# _compressed_playback_path hand back the same file on a repeat Play
# instead of re-decoding/compressing every time — keyed on the source's
# size+mtime and the compressor settings, so changing either re-renders on
# its own. Backend.clear_playback_cache empties it.
_playback_cache: dict[Path, tuple] = {}
# One vault sync (vault.sync_vault_files) at a time: a post-session one and
# a Completed Takes tab one must never prune/upload the same files at once.
_vault_sync_lock = threading.Lock()
# One session upload at a time: the background retry (retry_session_uploads)
# and a just-processed session's own upload never send the same files at once.
_session_upload_lock = threading.Lock()
def _output_layout(config: "StudioConfig", out_info) -> dict:
    """AudioEngine's output arguments: the speaker/headphone split
    (config.speaker_split) on a device with 4 outputs or more, else the
    configured number of outputs, every one the full mix."""
    available = int(out_info["max_output_channels"])
    if config.speaker_split and available >= 4:
        return {"output_channels": 4, "speaker_channels": (0, 1), "headphone_channels": (2, 3),
                "sync_clicks": config.sync_clicks}
    return {"output_channels": max(1, min(config.output_channels, available))}




def _file_signature(path: Path) -> tuple:
    st = path.stat()
    return (str(path), st.st_size, st.st_mtime_ns)


def _playback_cache_hit(out_path: Path, key: tuple) -> bool:
    return _playback_cache.get(out_path) == key and out_path.exists()


def _compressed_playback_path(path: Path, settings: CompressorSettings) -> Path:
    """If `settings` is enabled, run `path`'s audio through the compressor
    and write the result to a scratch temp copy, returning that instead of
    `path` — shared by LocalBackend.get_take_playback_path and RemoteBackend.get_take_playback_path
    so a completed take's own file on disk always stays exactly what
    AudioEngine captured (raw), while anything actually listened to
    through a takeloom player reflects that take's current instrument-
    label compressor settings, looked up fresh each time rather than
    whatever was true the day it was recorded. Returns `path` unchanged
    when disabled — no reason to make a redundant copy nobody asked for."""
    if not settings.enabled:
        return path
    work_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_playback")
    out_path = work_dir / path.name
    key = (_file_signature(path), repr(settings))
    if _playback_cache_hit(out_path, key):
        return out_path
    from .audio.filters import apply_compressor
    from .audio.formats import read_audio, write_flac
    data, sr = read_audio(path)
    processed = apply_compressor(data, sr, settings)
    write_flac(out_path, processed, sr)
    _playback_cache[out_path] = key
    return out_path


def _pitched_playback_path(path: Path, cents: float) -> Path:
    """_compressed_playback_path's counterpart for a backing track's saved
    pitch correction (vault.py's load_backing_tuning): a scratch copy
    shifted by `cents` the same way a session plays it live (audio/
    pitch_shift.py's render), or `path` itself when there's none."""
    if not cents:
        return path
    work_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_playback")
    out_path = work_dir / f"{path.stem}.pitch{cents:+.2f}.flac"
    key = (_file_signature(path), round(cents, 2))
    if _playback_cache_hit(out_path, key):
        return out_path
    from .audio.formats import read_audio, write_flac
    from .audio.pitch_shift import render
    data, sr = read_audio(path)
    if data.ndim == 1:
        data = data[:, None]
    write_flac(out_path, render(data, sr, cents), sr)
    _playback_cache[out_path] = key
    return out_path


def knob_to_cents(value: int) -> float:
    """A 0-127 knob position to a backing-track pitch correction: the full
    travel spans -MAX_PITCH_CENTS..+MAX_PITCH_CENTS (one semitone end to
    end), centre (64) exactly 0, with a ±1-cent dead zone so a knob left
    "at the middle" really is untouched."""
    from .audio.pitch_shift import MAX_PITCH_CENTS
    cents = max(-MAX_PITCH_CENTS, min(MAX_PITCH_CENTS, (value - 64) / 63.0 * MAX_PITCH_CENTS))
    return 0.0 if abs(cents) < 1.0 else cents


class LocalBackend(Backend):
    """Direct local implementation — talks to this machine's config, disk,
    and audio/video hardware. Historical RecordFrame behavior, unchanged."""

    def __init__(self, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
        self._config_path = config_path
        self._event_callbacks: list[EventCallback] = []
        self._record_lock = threading.Lock()
        # A session being opened (start_recording's _begin_session_locked:
        # minutes, with downloads), and Stop pressed meanwhile: it gives up
        # at its next step (_check_open_cancelled) instead of opening.
        self._session_opening = False
        self._cancel_session_open = threading.Event()
        self._active_latency_test: _ActiveLatencyTest | None = None
        self._active_video_check: _ActiveVideoCheck | None = None
        self._active_instrument_test: _ActiveInstrumentTest | None = None
        self._active_detect_all: _ActiveDetectAll | None = None
        self._active_auto_detect: _ActiveAutoDetect | None = None
        self._active_session: _ActiveSession | None = None
        self._active_monitor: _ActiveMonitor | None = None
        # The sound check (audio/sound_check.py) on the identified
        # instrument's ambient monitor, what it last reported (the
        # "sound_check_status" payload), and a running Auto Gain's cancel.
        self._sound_check = None
        self._sound_check_status: dict = {"active": False}
        self._auto_gain_cancel: threading.Event | None = None
        self._processing_thread: threading.Thread | None = None
        # Manual live-monitoring toggle for the Record page (see
        # get_monitoring_mode/set_monitoring_mode) — not persisted, always
        # starts each launch in "production" (hear the full produced mix).
        # Video Check ignores this entirely and always runs "recording".
        self._monitoring_mode: str = "production"
        # Whether ambient monitoring (_start_monitoring_locked) opens every
        # input at once — each analog channel plus each connected MIDI
        # keyboard — rather than just config.last_selected_instrument. True
        # from launch / the audio interface being powered on until auto-
        # detect commits to an instrument (or a session is opened for one
        # directly), and again whenever a new auto-detect scan starts: until
        # something's been identified, whatever's about to be played should
        # be heard, not whatever happened to be used last time.
        self._monitor_all_inputs = True
        # The keyboard-knob listener (_ensure_control_listener): one
        # knob-only MidiInput per plugged-in keyboard whose driver has a
        # voice or backing-pitch knob, keyed by lowercased midi_device, plus the config
        # snapshot its rtmidi-thread handler reads (refreshed every poll).
        self._control_thread: threading.Thread | None = None
        self._control_inputs: dict = {}
        self._control_config: StudioConfig | None = None
        self._voice_knob_zone: dict[str, int] = {}
        self._last_emitted_pitch: int | None = None
        # The tuning knob's position (in cents, knob_to_cents) that means
        # "instrument untransposed": moved to wherever the knob is each
        # time an adjustment is committed to the backing track, since the
        # knob itself stays put — see set_backing_pitch.
        self._pitch_knob_origin = 0.0
        self._pitch_knob_last = 0.0
        # Set by set_audio_hardware_present(False) — the always-running
        # server's hardware watcher (rig_watcher.py) saw the audio interface
        # get powered off. Keeps _start_monitoring_locked() — which every
        # session/scan/test teardown calls to resume ambient monitoring —
        # from trying to reopen a device that isn't there any more (PortAudio
        # still lists it until it's re-initialized).
        self._audio_hardware_absent = False
        self._preview = _CameraPreviewManager(
            lambda: [device for device, _label in self.session_cameras()], on_error=self._on_preview_error,
            on_full_wanted=self._on_full_preview_wanted,
        )
        # phone_camera/vault_hub.py's VaultCameraHub: the vault's phones
        # (connect_vault_cameras), None without a remote vault.
        self._phone_hub = None
        self._framing_lock = threading.Lock()
        # Per phone (device_id): its BatteryTracker, learned drain rate, and
        # the summary last announced (phone_camera/battery.py).
        self._battery_lock = threading.Lock()
        self._battery_trackers: dict = {}
        self._battery_rates: dict[str, float] = {}
        self._battery_shown: dict[str, dict] = {}
        # The last plan bandwidth.describe() logged; serializes re-planning.
        self._bandwidth_plan: str | None = None
        self._bandwidth_lock = threading.Lock()
        # (monotonic time, scan) — see _scan_cameras.
        self._camera_scan: tuple[float, list | None] = (0.0, None)
        self._camera_scan_lock = threading.Lock()
        # The program camera picked in the video-ui (see get_program_camera);
        # None until one is picked: the first camera.
        self._program_camera: str | None = None
        # "Sticky" mixer levels: once the operator nudges backing/takes volume,
        # that level carries forward to every track loaded afterward (like a
        # mixing-console fader), instead of each track reverting to its own
        # saved default. Seeded from — and persisted back to — StudioConfig, so
        # a fresh app launch starts from last session's level rather than
        # jumping to whatever full volume an untouched track happened to save.
        config = self.get_config()
        self._backing_volume: int = config.last_backing_volume
        self._takes_volume: int = config.last_takes_volume
        # No self._instrument_volume — unlike backing/takes, instrument
        # volume is per-Instrument (config.Instrument.instrument_volume),
        # not one sticky value this backend carries in memory; see
        # adjust_instrument_volume, which reads/writes it straight on
        # whichever Instrument is currently active.

    def _save_last_volumes(self) -> None:
        config = self.get_config()
        config.last_backing_volume = self._backing_volume
        config.last_takes_volume = self._takes_volume
        config.save(self._config_path)

    def _get_active_engine(self):
        """Whichever AudioEngine is currently live, if any — used to apply a
        settings change (e.g. the compressor) immediately rather than only on
        the next recording/video-check/session start."""
        if self._active_session is not None:
            return self._active_session.engine
        if self._active_video_check is not None:
            return self._active_video_check.engine
        if self._active_latency_test is not None:
            return self._active_latency_test.engine
        if self._active_instrument_test is not None:
            return self._active_instrument_test.engine
        if self._active_monitor is not None:
            return self._active_monitor.engine
        return None

    def _get_active_engine_and_inst(self):
        """Like _get_active_engine(), but also returns the Instrument it's
        currently open for (None if there isn't one, e.g. mid Video Check)
        — needed by anything that must resolve the instrument's InputLabel
        (hardware direct monitor, live monitoring mode). Checked in the same
        priority order: an actual take always wins over the ambient
        monitor-only stream."""
        if self._active_session is not None:
            return self._active_session.engine, self._active_session.inst
        if self._active_monitor is not None:
            return self._active_monitor.engine, self._active_monitor.inst
        return None, None

    def hostname(self) -> str:
        return socket.gethostname()

    def ip_address(self) -> str:
        """Best-effort numeric LAN IP, useful alongside hostname() since
        mDNS names like 'Mac.local' don't always resolve for every client."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                # UDP "connect" sends nothing on the wire; it just asks the
                # OS which local interface/address would be used to reach
                # this destination, which is the LAN IP we want.
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
            except OSError:
                return "unknown"

    def camera_versions(self) -> dict[str, dict]:
        return self._phone_hub.camera_versions() if self._phone_hub is not None else {}

    def _phone_zoom_caps(self, camera_device: str) -> dict | None:
        if self._phone_hub is None or not is_phone_device(camera_device):
            return None
        info = self._phone_hub.camera(phone_device_id(camera_device))
        caps = info.status.get("zoom_caps") if info is not None else None
        return caps if isinstance(caps, dict) else None

    def _framing_result(self, camera_device: str, framing, caps: dict | None) -> dict:
        return {
            "camera": camera_device, "supported": caps is not None, **framing.to_dict(),
            "min": (caps or {}).get("min", 1.0), "max": (caps or {}).get("max", 1.0),
            # Optical only (phone_camera/framing.py): no panning, whatever the phone can do.
            "lenses": (caps or {}).get("lenses", [1.0]), "pan": False,
        }

    def get_camera_framing(self, camera_device: str) -> dict:
        from .phone_camera.framing import Framing
        known = next((c for c in self.get_config().known_cameras if c.key == camera_device), None)
        caps = self._phone_zoom_caps(camera_device)
        return self._framing_result(camera_device, Framing.from_dict(known.framing if known else None).clamped(caps),
                                    caps)

    def set_camera_framing(self, camera_device: str, zoom: float, x: float, y: float) -> dict:
        from .phone_camera.framing import Framing
        caps = self._phone_zoom_caps(camera_device)
        if caps is None:
            raise BackendError("Only a connected Takeloom Camera phone (app 1.2 or later) can be zoomed.")
        framing = Framing(zoom, x, y).clamped(caps)
        self._claim_phones()  # framing them from here: this node's in charge of them now
        self._phone_hub.send(phone_device_id(camera_device), framing.message())
        with self._framing_lock:
            config = self.get_config()
            known = next((c for c in config.known_cameras if c.key == camera_device), None)
            if known is not None and known.framing != framing.to_dict():
                known.framing = framing.to_dict()
                config.save(self._config_path)
        result = self._framing_result(camera_device, framing, caps)
        self._emit("camera_framing_changed", result)
        return result

    def _on_phone_status(self, device_id: str, status: dict) -> None:
        """Every status a phone sends: learn its battery drain, and when what
        it shows changes, tell video-ui and the phone itself."""
        from .phone_camera import battery
        raw = status.get("battery")
        level = float(raw) if isinstance(raw, (int, float)) and 0 <= raw <= 1 else None
        charging = bool(status.get("charging"))
        key = DEVICE_PREFIX + device_id
        with self._battery_lock:
            tracker = self._battery_trackers.setdefault(device_id, battery.BatteryTracker())
            if device_id not in self._battery_rates:
                known = next((c for c in self.get_config().known_cameras if c.key == key), None)
                self._battery_rates[device_id] = known.battery_drain_per_hour if known else 0.0
            measured = tracker.update(level, charging)
            if measured is not None:
                rate = battery.learned(self._battery_rates[device_id], measured)
                self._battery_rates[device_id] = rate
                with self._framing_lock:  # the same config file
                    config = self.get_config()
                    known = next((c for c in config.known_cameras if c.key == key), None)
                    if known is not None:
                        known.battery_drain_per_hour = round(rate, 4)
                        config.save(self._config_path)
            info = battery.summary(level, charging, self._battery_rates[device_id])
            if info == self._battery_shown.get(device_id):
                return
            self._battery_shown[device_id] = info
        self._emit("camera_battery_changed", {"camera": key, **info})
        if self._phone_hub is not None:
            self._phone_hub.send(device_id, {"kind": "battery_estimate", **info})

    def camera_batteries(self) -> dict[str, dict]:
        if self._phone_hub is None:
            return {}
        connected = {info.device_id for info in self._phone_hub.cameras()}
        with self._battery_lock:
            return {DEVICE_PREFIX + d: dict(info) for d, info in self._battery_shown.items() if d in connected}

    def _on_phone_framing(self, device_id: str, msg: dict) -> None:
        """A lens picked on the phone's own screen: remembered and shown in
        video-ui exactly like a change made there."""
        try:
            self.set_camera_framing(DEVICE_PREFIX + device_id, float(msg.get("zoom") or 1.0),
                                    float(msg.get("x", 0.5)), float(msg.get("y", 0.5)))
        except (BackendError, TypeError, ValueError):
            pass

    def _send_phone_framings(self) -> None:
        """Every connected phone its remembered framing (they start at 1x,
        centered)."""
        from .phone_camera.framing import Framing
        if self._phone_hub is None:
            return
        known = {c.key: c for c in self.get_config().known_cameras}
        for info in self._phone_hub.cameras():
            camera = known.get(DEVICE_PREFIX + info.device_id)
            if camera is not None and camera.framing:
                framing = Framing.from_dict(camera.framing).clamped(info.status.get("zoom_caps") or None)
                self._phone_hub.send(info.device_id, framing.message())

    def _resolve_program_camera(self, cameras: list[tuple[str, str]] | None = None) -> str:
        cameras = self.session_cameras() if cameras is None else cameras
        devices = [device for device, _label in cameras]
        if self._program_camera in devices:
            return self._program_camera
        return devices[0] if devices else ""

    def get_program_camera(self) -> str:
        return self._resolve_program_camera()

    def set_program_camera(self, camera_device: str) -> None:
        cameras = self.session_cameras()
        if camera_device not in [device for device, _label in cameras]:
            raise BackendError(f"No such camera: {camera_device}")
        with self._record_lock:
            changed = camera_device != self._resolve_program_camera(cameras)
            self._program_camera = camera_device
            session = self._active_session
            if session is not None and changed:
                if session.stream_switcher is not None:
                    session.stream_switcher.set_program(camera_device)
                self._log_program_camera(session, camera_device, cameras)
        if changed:
            self._emit("program_camera_changed", {"camera": camera_device})
            self._plan_phone_bandwidth()  # the program phone gets the biggest share

    def _log_program_camera(self, session: "_ActiveSession", camera_device: str,
                            cameras: list[tuple[str, str]]) -> None:
        """A "program_camera" event: from this point on the session's
        timeline (frame, like every event), the program feed — and the live
        stream, if one's running — shows camera_device."""
        label = next((lbl for device, lbl in cameras if device == camera_device), camera_device)
        self._log_session_event(
            "program_camera", f"label={label}; streaming={session.stream_switcher is not None}",
            frame=session.engine.session_frames, camera=camera_device,
        )

    # How long a camera scan is reused: scanning local cameras runs ffmpeg,
    # and session_cameras() is asked often (previews, UIs, config saves).
    # Device changes (refresh_devices, the rig watcher, a phone connecting)
    # rescan straight away.
    _CAMERA_SCAN_TTL_S = 5.0

    def _scan_cameras(self, force: bool = False) -> list[tuple[str, str, str]]:
        """(key, device, detected_name) of every camera connected right now,
        remembering any not seen before in config.known_cameras."""
        with self._camera_scan_lock:
            cached_at, cached = self._camera_scan
            if not force and cached is not None and time.monotonic() - cached_at < self._CAMERA_SCAN_TTL_S:
                return cached
            from .config import camera_key
            from .video.devices import list_cameras
            try:
                local = list_cameras()
            except Exception:
                local = []
            phones = self._phone_hub.list_camera_devices() if self._phone_hub is not None else []
            scan = [(camera_key(device, name), device, name) for device, name in local + phones]
            self._camera_scan = (time.monotonic(), scan)
        self._remember_cameras(scan)
        return scan

    def _remember_cameras(self, scan: list[tuple[str, str, str]]) -> None:
        """Add newly seen cameras to config.known_cameras and keep their
        reported names and last-seen dates current. Saves only when
        something changed (dates are days, so at most daily per camera)."""
        from .config import KnownCamera
        today = datetime.date.today().isoformat()
        config = self.get_config()
        known = {c.key: c for c in config.known_cameras}
        changed = False
        for key, _device, name in scan:
            camera = known.get(key)
            if camera is None:
                # A screen capture shows up as an avfoundation "camera", but
                # recording the screen every session isn't wanted by default.
                config.known_cameras.append(KnownCamera(
                    key=key, detected_name=name, hidden=name.startswith("Capture screen"),
                    first_seen=today, last_seen=today,
                ))
                changed = True
            elif camera.detected_name != name or camera.last_seen != today:
                camera.detected_name, camera.last_seen = name, today
                changed = True
        if changed:
            config.save(self._config_path)

    def session_cameras(self) -> list[tuple[str, str]]:
        scan = self._scan_cameras()
        config = self.get_config()
        known = {c.key: c for c in config.known_cameras}
        cameras = [(key, device, known[key].label if key in known else name)
                   for key, device, name in scan if not (key in known and known[key].hidden)]
        return [(device, label) for _key, device, label in cameras]

    def camera_inventory(self) -> list[dict]:
        scan = self._scan_cameras(force=True)
        config = self.get_config()
        connected = {key: device for key, device, _name in scan}
        return [{
            "key": c.key, "detected_name": c.detected_name, "name": c.name, "label": c.label,
            "hidden": c.hidden, "connected": c.key in connected, "device": connected.get(c.key, ""),
            "first_seen": c.first_seen, "last_seen": c.last_seen,
        } for c in config.known_cameras]

    def rescan_cameras(self) -> list[tuple[str, str]]:
        """session_cameras() from a fresh scan (the rig watcher's camera
        poll, when the rig powers on)."""
        self._scan_cameras(force=True)
        return self.session_cameras()

    def connect_vault_cameras(self, log: Callable[[str], None] | None = None) -> bool:
        """Use the Takeloom Camera phones connected to the remote vault
        (phone_camera/vault_hub.py), if there's a remote vault and it isn't
        too old to have a camera hub — for any recording node: `takeloom
        server` on the Mac Mini, or the laptop's own UI when it records.
        True if they're attached (or already were)."""
        if self._phone_hub is not None:
            return hasattr(self._phone_hub, "recorder")
        from .vault import remote_vault
        log = log or (lambda msg: self._emit("vault_status", {"status": msg}))
        config = self.get_config()
        client = remote_vault(config)
        if client is None:
            return False
        try:
            if not client.ping().get("camera_hub", False):
                log(f"The vault at {client.url} is too old to have the Takeloom Camera phones "
                    "(it needs takeloom-vault 0.18+); upgrade it.")
                return False
        except Exception as e:  # noqa: BLE001 — unreachable for now: the hub keeps trying
            log(f"Couldn't reach the vault at {client.url} to check for its camera hub ({e}); "
                "using it anyway — the phones connect there")
        from .phone_camera.vault_hub import VaultCameraHub
        hub = VaultCameraHub(config.vault_server, config.vault_server_token, self.hostname(), log=log)
        hub.start()
        self.attach_phone_camera_hub(hub)
        log(f"Takeloom Camera phones connect to the vault ({config.vault_server}); this machine controls them through it")
        return True

    def _claim_phones(self) -> None:
        """Take over the vault's phones from any other recording node (the
        Mac Mini idle while the laptop records drums, say): from now on the
        vault passes on only this node's settings, so first give the phones
        this node's own — its framing (each node keeps its own, e.g. drums
        framed differently from piano) and live-quality plan."""
        claim = getattr(self._phone_hub, "claim", None)
        if claim is None or not claim():
            return
        self._plan_phone_bandwidth()
        self._send_phone_framings()

    def attach_phone_camera_hub(self, hub) -> None:
        """Use the Takeloom Camera phones `hub` (phone_camera/vault_hub.py's
        VaultCameraHub) sees on the vault as cameras."""
        self._phone_hub = hub
        hub.backend = self  # the vault's web UI runs operations here through it (node_rpc.py)
        hub.set_callbacks(
            on_preview=self._on_phone_preview,
            on_change=self._on_phone_cameras_changed,
            on_live_change=self._on_phone_status_changed,
            on_framing=self._on_phone_framing,
            on_status=self._on_phone_status,
        )

    def _on_phone_cameras_changed(self) -> None:
        self._scan_cameras(force=True)  # also remembers a phone seen for the first time
        self._emit("session_cameras_changed", {})
        self._plan_phone_bandwidth()
        self._send_phone_framings()

    def _on_phone_status_changed(self) -> None:
        self._plan_phone_bandwidth()
        # A phone reported what it can zoom (or that changed: a camera
        # switch): framing controls and limits may differ now.
        self._send_phone_framings()
        self._emit("camera_framing_changed", {})

    def _plan_phone_bandwidth(self) -> None:
        """Share the Wi-Fi budget between the connected phones' live feeds
        (phone_camera/bandwidth.py) and tell each one its part."""
        hub = self._phone_hub
        if hub is None:
            return
        from .phone_camera import bandwidth
        with self._bandwidth_lock:
            # A phone that hasn't sent its first status yet counts as
            # adaptive: an app that isn't gets re-planned when it does.
            phones = [
                bandwidth.Phone(DEVICE_PREFIX + c.device_id,
                                adaptive=not c.status or c.status.get("live_adaptive") is True, status=c.status)
                for c in hub.cameras()
            ]
            if not phones:
                self._bandwidth_plan = None
                return
            cameras = self.session_cameras()
            budget = self.get_config().camera_wifi_budget_mbps or bandwidth.DEFAULT_BUDGET_MBPS
            qualities = bandwidth.plan(phones, budget)
            for device, quality in qualities.items():
                hub.send(phone_device_id(device), quality.message())
            summary = bandwidth.describe(phones, qualities, dict(cameras), budget)
            if summary != self._bandwidth_plan:
                self._bandwidth_plan = summary
                hub.log(summary)

    def _on_phone_preview(self, device_id: str, jpeg: bytes) -> None:
        # Every connected phone is one of session_cameras().
        self._preview.push_external_frame(DEVICE_PREFIX + device_id, jpeg)

    def _on_full_preview_wanted(self, cameras: set[str]) -> None:
        """A local camera's capture loop makes its own full frames (see
        _CameraPreviewManager._run); no phone's live video comes to this
        machine (it goes to the vault), so there's none to decode here."""

    def _on_preview_error(self, device: str, message: str) -> None:
        self._emit("preview_error", {"camera": device, "message": message})

    # --- config ---

    def get_config(self) -> StudioConfig:
        return StudioConfig.load(self._config_path)

    def save_config(self, config: StudioConfig) -> None:
        errors = config.validate()
        if errors:
            raise BackendError("\n".join(errors))
        before = self.session_cameras()
        previous = StudioConfig.load(self._config_path) if self._config_path.exists() else None
        config.save(self._config_path)
        if self.session_cameras() != before:
            self._preview.restart()
            self._emit("session_cameras_changed", {})
        youtube_fields = ("youtube_oauth_client_id", "youtube_oauth_client_secret", "youtube_oauth_refresh_token",
                          "youtube_title_template", "youtube_description_template", "youtube_broadcast_visibility",
                          "vault_server", "vault_server_token", "session_vault_mode")
        if previous is None or any(getattr(previous, f) != getattr(config, f) for f in youtube_fields):
            # The vault publishes edited videos with this account (vault.py).
            from .vault import push_youtube_to_vault
            threading.Thread(target=push_youtube_to_vault, args=(config,), daemon=True).start()

    def begin_vault_pairing(self, address: str) -> dict:
        from .vault_client import VaultClient, VaultError, normalize_vault_url
        url = normalize_vault_url(address)
        if not url:
            raise BackendError("Enter the remote vault server's address first (e.g. tank2.lan).")
        try:
            req = VaultClient(url).begin_pairing()
        except VaultError as e:
            raise BackendError(str(e)) from e
        return {"url": url, "request_id": req["request_id"], "code": req["code"]}

    def poll_vault_pairing(self, url: str, request_id: str) -> dict:
        from .vault_client import VaultClient, VaultError
        try:
            result = VaultClient(url).poll_pairing(request_id)
        except VaultError as e:
            raise BackendError(str(e)) from e
        if result.get("status") != "approved":
            return {"status": result.get("status", "expired")}
        config = self.get_config()
        config.vault_server, config.vault_server_token = url, result["token"]
        config.save(self._config_path)  # not save_config: pairing shouldn't hinge on unrelated validation
        return {"status": "approved", "url": url, "token": result["token"]}

    def check_vault_server(self) -> dict:
        from .vault_client import VaultClient, VaultError
        config = self.get_config()
        if not config.vault_server:
            return {"ok": False, "message": "No remote vault server set."}
        if not config.vault_server_token:
            return {"ok": False, "message": f"Not paired with {config.vault_server} yet."}
        client = VaultClient(config.vault_server, config.vault_server_token)
        try:
            info = client.ping()
        except VaultError as e:
            return {"ok": False, "message": str(e)}
        return {"ok": True, "message": f"Paired with {client.url} ({info.get('hostname', '?')})."}

    # --- devices ---

    def list_audio_devices(self) -> list[dict]:
        try:
            import sounddevice as sd
            return list(sd.query_devices())
        except Exception:
            return []

    def list_cameras(self) -> list[tuple[str, str]]:
        from .video.devices import list_cameras
        try:
            cameras = list_cameras()
        except Exception:
            cameras = []
        if self._phone_hub is not None:
            cameras += self._phone_hub.list_camera_devices()
        return cameras

    def list_midi_devices(self) -> list[str]:
        from .audio.midi_input import list_midi_devices
        return list_midi_devices()

    def list_streamdecks(self) -> list[tuple[str, str]]:
        from .streamdeck_controller import list_streamdecks
        try:
            return list_streamdecks()
        except Exception:
            return []

    def refresh_devices(self) -> None:
        """Re-scan hardware for the case the UI was launched (or a remote
        connection made) before the camera/audio interface was plugged in.

        list_cameras() already shells out to ffmpeg fresh each call, so it
        always sees current hardware. Audio is different: PortAudio snapshots
        its device list once, at first use, so a plugged-in-later interface
        stays invisible to sd.query_devices() until PortAudio is
        re-initialized. The camera preview also needs a nudge of its own —
        if the camera wasn't present when the preview was first opened, its
        capture thread will have opened, failed, and exited for good.
        """
        try:
            import sounddevice as sd
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        self.refresh_camera_preview()

    def refresh_camera_preview(self) -> None:
        """Just the camera half of refresh_devices() — for the server's
        hardware watcher (rig_watcher.py) when the webcam powers on. Leaves
        PortAudio alone, which is never safe to re-initialize under an open
        stream."""
        before = self.session_cameras()
        self._scan_cameras(force=True)
        self._preview.restart()
        if self.session_cameras() != before:
            self._emit("session_cameras_changed", {})

    # --- projects / setlists ---

    def list_projects(self) -> list[str]:
        """Every setlist, Up next first (made if it isn't there yet)."""
        config = self.get_config()
        projects_dir = Path(config.projects_dir)
        if not (projects_dir / f"{SESSION_SETLIST}.json").exists():
            try:
                Project.create_new(projects_dir, SESSION_SETLIST, Path(config.session_vault_path))
            except OSError as e:
                print(f"takeloom: couldn't make the {SESSION_SETLIST} setlist: {e}")
        names = [p.stem for p in Project.list_projects(projects_dir)]
        return sorted(names, key=lambda n: n != SESSION_SETLIST)

    def prepare_session_setlist(self, instrument_name: str) -> dict:
        """Fill Up next for a session on `instrument_name` now (as a session
        opening does), so it can be shown before one starts. Not while a
        session is open. Returns _fill_session_setlist's summary."""
        if self._busy_with_a_session():
            raise BackendError("A session is open.")
        return self._fill_session_setlist(self.get_config(), instrument_name,
                                          lambda msg: self._emit("recording_status", {"status": msg}))

    def _fill_session_setlist(self, config: StudioConfig, instrument_name: str, log=None) -> dict:
        """Make Up next (SESSION_SETLIST) what the vault says a session on
        this instrument plays: its requested takes, then its overflow
        setlist. Setlists are synced both ways first, so an edit made
        here (the vault's Setlists page edits a node's copy) is what the
        vault reads. With the vault out of reach, the last Up next is
        played as it is, if it has any songs. Returns {"requested",
        "overflow", "tracks", "shuffle_minutes"}; raises BackendError if there's nothing to play."""
        log = log or (lambda msg: None)
        inst = config.get_instrument(instrument_name)
        if inst is None:
            raise BackendError(f"Instrument '{instrument_name}' not found.")
        label = inst.label or inst.full_name
        from .vault import remote_vault, sync_setlists
        client = remote_vault(config)
        self.list_projects()  # makes Up next, the first time
        result = None
        if client is not None:
            with _vault_sync_lock:
                sync_setlists(config, log=log)
            result = client.session_setlist(label)
        if result is None:
            current = self.get_setlist(SESSION_SETLIST)
            if not current.get("tracks"):
                raise BackendError("Couldn't get this session's setlist from the vault"
                                   + ("" if client is not None else ": no vault is set up") + ".")
            log(f"Couldn't reach the vault: playing Up next as it was last time ({len(current['tracks'])} songs).")
            return {"requested": None, "overflow": None, "tracks": len(current["tracks"]), "offline": True}
        tracks, overflow = result["tracks"], result.get("overflow") or ""
        if not tracks:
            raise BackendError(f"Nothing to play on {label}: no takes are requested of it"
                               + (f", and its overflow setlist '{overflow}' is empty" if overflow
                                  else ", and it has no overflow setlist")
                               + ". Set them on the vault's Setlists page.")
        setlist = self.get_setlist(SESSION_SETLIST)
        requested = int(result.get("requested") or 0)
        shuffle_minutes = int(result.get("shuffle_minutes") or 0) if len(tracks) > requested else 0
        self.save_setlist(SESSION_SETLIST, {**setlist, "tracks": tracks, "shuffle_minutes": shuffle_minutes,
                                            "shuffle_from": requested if shuffle_minutes else 0})
        log(f"Up next on {label}: {requested} requested take{'' if requested == 1 else 's'}"
            + (f", then '{overflow}'" if overflow else "")
            + (f", shuffled for {shuffle_minutes} minutes" if shuffle_minutes else "") + ".")
        return {"requested": requested, "overflow": overflow, "tracks": len(tracks), "shuffle_minutes": shuffle_minutes}

    def pull_setlists(self) -> int:
        """vault.pull_setlists — never while a session is open (its
        setlist mustn't change under it, and no network work mid-session)."""
        if self._busy_with_a_session():
            return 0
        from .vault import pull_setlists
        with _vault_sync_lock:
            return pull_setlists(self.get_config(), log=lambda msg: self._emit("vault_status", {"status": msg}))

    def _open_project(self, project_name: str) -> Project:
        config = self.get_config()
        projects = Project.list_projects(Path(config.projects_dir))
        path = next((p for p in projects if p.stem == project_name), None)
        if path is None:
            raise BackendError(f"Project '{project_name}' not found.")
        return Project.open(path, Path(config.session_vault_path))

    def get_setlist(self, project_name: str) -> dict:
        return self._open_project(project_name).setlist.to_dict()

    def save_setlist(self, project_name: str, setlist_data: dict) -> None:
        project = self._open_project(project_name)
        project.setlist = Setlist.from_dict(setlist_data)
        project.save_setlist()

    def create_project(self, name: str) -> str:
        config = self.get_config()
        projects_dir = Path(config.projects_dir)
        from .utils import sanitize_filename
        safe_name = sanitize_filename(name)
        if not safe_name:
            raise BackendError("Enter a project name.")
        if (projects_dir / f"{safe_name}.json").exists():
            raise BackendError(f"A project named '{safe_name}' already exists.")
        project = Project.create_new(projects_dir, name, Path(config.session_vault_path))
        return project.name

    def add_local_backing_track(
        self, project_name: str, source_path: str, track_name: str | None = None,
    ) -> dict:
        project = self._open_project(project_name)
        src = Path(source_path)
        if not src.exists():
            raise BackendError(f"File not found: {source_path}")
        from .audio.formats import get_duration
        try:
            duration = get_duration(src)
        except Exception:
            duration = 0.0
        entry = project.add_backing_track(src, track_name=track_name, duration_seconds=duration)
        return entry.to_dict()

    def add_youtube_backing_track(
        self, project_name: str, url: str, on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        project = self._open_project(project_name)
        from .youtube import YouTubeDownloadError, download_youtube_video
        try:
            dest_path, title, duration = download_youtube_video(
                url, project.backing_tracks_dir, on_progress=on_progress,
            )
        except YouTubeDownloadError as e:
            raise BackendError(str(e)) from e
        entry = project.add_backing_track(dest_path, track_name=title, duration_seconds=duration, source="youtube")
        return entry.to_dict()

    def add_inspiration_backing_track(
        self, project_name: str, artist: str, title: str,
        on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        from .inspiration import InspirationError, search_inspiration_tracks, select_best_match
        project = self._open_project(project_name)
        config = self.get_config()
        if on_progress:
            on_progress(None, f"Searching for {artist or title}...")
        try:
            matches = search_inspiration_tracks(config, artist=artist, title=title)
            track_info = select_best_match(matches, artist, title)
        except InspirationError as e:
            raise BackendError(str(e)) from e
        return self._add_inspiration_entry(project, config, track_info, on_progress)

    def add_inspiration_track_by_id(
        self, project_name: str, track_info: dict,
        on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        project = self._open_project(project_name)
        config = self.get_config()
        return self._add_inspiration_entry(project, config, track_info, on_progress)

    @staticmethod
    def _add_inspiration_entry(
        project: Project, config: StudioConfig, track_info: dict,
        on_progress: Callable[[float | None, str], None] | None = None,
    ) -> dict:
        from .inspiration import InspirationError, download_inspiration_track, find_or_add_inspiration_track
        entry = find_or_add_inspiration_track(project, track_info)
        project.save_setlist()
        backing_path = project.backing_tracks_dir / entry.backing_track
        if not backing_path.exists():
            try:
                download_inspiration_track(entry, backing_path, config, on_progress=on_progress)
            except InspirationError as e:
                raise BackendError(str(e)) from e
        return entry.to_dict()

    def add_song_set_slot(self, project_name: str, label: str, songs: list[dict]) -> dict:
        songs = [s for s in songs if s.get("id")]
        if not songs:
            raise BackendError("Add at least one song to the set.")
        label = label.strip() or f"Song set ({len(songs)} songs)"
        from .inspiration import average_duration
        project = self._open_project(project_name)
        entry = project.add_song_set_slot(label, songs, duration_seconds=average_duration(songs))
        return entry.to_dict()

    def find_inspiration_track(self, artist: str, title: str) -> dict:
        from .inspiration import (
            InspirationError, search_inspiration_tracks, search_title_suggestions, select_best_match,
        )
        config = self.get_config()
        # Title autocomplete first: a cheap, precise title lookup returning
        # full track dicts. The filter search below is the fallback — only
        # exact on radioserver 41eda00+ (title filter + all matches); an
        # older server ignores the title and returns a random 100 of the
        # artist's tracks, which once buried "Miles Davis - So What"
        # entirely.
        suggestions = [t for t in search_title_suggestions(config, title, artist=artist, limit=50) if t.get("id")]
        try:
            return select_best_match(suggestions, artist, title)
        except InspirationError:
            pass
        try:
            tracks = search_inspiration_tracks(config, artist, title)
            return select_best_match(tracks, artist, title)
        except InspirationError as e:
            raise BackendError(str(e)) from e

    def get_filter_slot_previews(self, project_name: str) -> list[dict | None]:
        config = self.get_config()
        project = self._open_project(project_name)
        labels: list[str] = []
        for inst in config.instruments:
            if inst.label and inst.label not in labels:
                labels.append(inst.label)

        from .inspiration import build_inspiration_track_entry

        previews: list[dict | None] = []
        for track in project.setlist.tracks:
            if not track.is_inspiration_filter:
                previews.append(None)
                continue
            matches = track.song_set
            if not matches:
                previews.append({"match_count": 0, "next_up": {label: None for label in labels}})
                continue
            next_up = {label: build_inspiration_track_entry(self._pick_filter_match(matches)).name for label in labels}
            previews.append({"match_count": len(matches), "next_up": next_up})
        return previews

    # --- sessions (browse/correct past recordings) ---

    def _local_session_dir_path(self, session_dir: str) -> Path | None:
        """session_dir's local directory, or None if it isn't (or isn't
        currently) present on local disk — which is normal and expected,
        not an error, once session_vault_mode "remote" has pushed and
        pruned it (see vault.sync_and_maybe_prune). Callers needing its
        session_log.json either way should go through _read_session_log,
        which falls back to the remote vault transparently."""
        from .vault import vault_root
        path = vault_root(self.get_config()) / "sessions" / session_dir
        return path if path.is_dir() else None

    def _read_session_log(self, session_dir: str) -> tuple[Path | None, dict]:
        """session_dir's session_log.json, from local disk if it's there,
        else fetched fresh from the remote vault (see vault_client.
        VaultClient.fetch_session_log) if session_vault_mode allows it —
        never written to local disk in that case, so there's nothing
        left behind to double as a second, possibly-stale copy; the
        vault (wherever it currently lives) stays the only copy. Returns
        (log_path, data) — log_path is None for a remote-only session,
        which correct_session_instrument checks to decide whether to
        write the correction back to disk or to the vault server instead."""
        local_dir = self._local_session_dir_path(session_dir)
        if local_dir is not None:
            log_path = local_dir / "session_log.json"
            if not log_path.exists():
                raise BackendError(f"Session '{session_dir}' has no session_log.json.")
            try:
                data = json.loads(log_path.read_text())
            except json.JSONDecodeError as e:
                raise BackendError(f"Session '{session_dir}' has a corrupt session_log.json: {e}") from e
            return log_path, data

        from .vault import remote_vault
        client = remote_vault(self.get_config())
        if client is not None:
            data = client.fetch_session_log(session_dir)
            if data is not None:
                return None, data
        raise BackendError(f"Session '{session_dir}' not found.")

    def list_sessions(self) -> list[dict]:
        """Every past session this machine can currently see: whatever's
        on local disk, plus — if session_vault_mode allows a backup
        server — whatever's on the remote vault that isn't already
        accounted for locally (the common case in "remote" mode: vault.
        sync_and_maybe_prune deletes each session's local directory
        right after syncing it, so almost everything normally lives only
        there). Local always wins on a name collision — vault.py's own
        migration/collision-avoidance already guarantees names don't
        collide in practice, but preferring local (the copy this machine
        can actually still write to) is the safer tiebreak regardless."""
        config = self.get_config()
        from .vault import vault_root
        sessions_dir = vault_root(config) / "sessions"
        results = []
        seen = set()
        if sessions_dir.exists():
            for session_dir in sessions_dir.iterdir():
                if not session_dir.is_dir():
                    continue
                log_path = session_dir / "session_log.json"
                if not log_path.exists():
                    continue
                try:
                    data = json.loads(log_path.read_text())
                except (json.JSONDecodeError, OSError):
                    continue
                results.append({**self._session_summary(session_dir.name, data), "local": True})
                seen.add(session_dir.name)

        from .vault import remote_vault
        client = remote_vault(config)
        if client is not None:
            for name, data in client.list_session_logs().items():
                if name in seen:
                    continue
                results.append({**self._session_summary(name, data), "local": False})

        results.sort(key=lambda s: s["date"], reverse=True)
        return results

    # A track's outcome, in the vocabulary shown in the Sessions tab —
    # see _track_take_status's docstring for what each one means.
    _TERMINAL_EVENT_TYPES = ("song_end", "track_skipped", "song_stopped")

    @staticmethod
    def _track_take_status(data: dict, track_index: int) -> str:
        """What actually became of one track_index in this session:
        "completed" (a take is on file for it — see process_session's
        session_takes snapshot), "skipped"/"stopped early" (the
        play-through was abandoned, per the raw event log — see
        processing/splicer.py's module docstring for the exact rules,
        including when an abandoned one is long enough to be kept
        anyway, which already shows up as "completed" above), "recorded,
        not filed" (reached song_end but no take is on file for it —
        not a normal outcome once processing has run; usually means
        process_session raised partway through, e.g. on a later track in
        the same session, before it could write this track's take back —
        see backend.py's _process_session), or "pending" (this session's
        "takes" key is entirely absent — process_session hasn't run on
        it yet at all, so nothing above can be answered from event-log
        guessing alone)."""
        if "takes" not in data:
            return "pending"
        if data.get("takes", {}).get(str(track_index)):
            return "completed"
        last_terminal: str | None = None
        for e in data.get("events", []):
            if e.get("track_index") == track_index and e.get("event_type") in LocalBackend._TERMINAL_EVENT_TYPES:
                last_terminal = e["event_type"]
        if last_terminal == "song_end":
            return "recorded, not filed"
        if last_terminal == "track_skipped":
            return "skipped"
        if last_terminal == "song_stopped":
            return "stopped early"
        return "not recorded"

    @staticmethod
    def _format_session_duration(seconds: float) -> str:
        """MM:SS, or utils.format_duration_hms's HH:MM:SS past an hour —
        a session (unlike a single song, everything else in this app
        uses utils.format_duration for) can run long enough to need it."""
        from .utils import format_duration, format_duration_hms
        seconds = max(0.0, seconds)
        return format_duration_hms(seconds) if seconds >= 3600 else format_duration(seconds)

    @staticmethod
    def _session_summary(session_dir_name: str, data: dict) -> dict:
        events = data.get("events", [])
        track_names: list[str] = []
        for e in events:
            name = e.get("track_name")
            if name and name not in track_names:
                track_names.append(name)

        # "takes" (process_session's snapshot — see get_session_detail's
        # docstring) absent entirely means this session hasn't been
        # through processing yet, same "pending" case _track_take_status
        # reports per-track; present (even if every value is empty)
        # means it has, so a plain count of every take actually filed —
        # a track revisited more than once in the same session can have
        # more than one — is the real answer.
        if "takes" in data:
            take_count = sum(len(v) for v in data.get("takes", {}).values())
            status_summary = f"{take_count} completed take" + ("" if take_count == 1 else "s")
        else:
            status_summary = "Pending processing"

        # events[-1]'s timestamp (seconds since session start — see
        # _SessionEvent) rather than a wall-clock difference, so it's
        # unaffected by the session spanning a DST change or similar.
        duration = LocalBackend._format_session_duration(events[-1]["timestamp"]) if events else ""

        return {
            "session_dir": session_dir_name,
            # events[0]'s wall_time (real, human-typed timestamp) rather
            # than parsed back out of the directory name, which is
            # filename-sanitized and thus lossy/ambiguous.
            "date": events[0]["wall_time"] if events else "",
            "project": data.get("project", ""),
            "instrument": data.get("instrument", ""),
            "track_names": track_names,
            "status_summary": status_summary,
            "duration": duration,
            "processed": "takes" in data,
        }

    def get_session_detail(self, session_dir: str) -> dict:
        _, data = self._read_session_log(session_dir)
        filter_slot_draws = data.get("filter_slot_draws", {})
        filter_slot_indices = {int(k) for k in filter_slot_draws}

        track_names: list[str] = []
        track_index_by_name: dict[str, int] = {}
        for e in data.get("events", []):
            name = e.get("track_name")
            if name and name not in track_names:
                track_names.append(name)
                track_index_by_name[name] = e.get("track_index")

        # This session's own snapshot of exactly which take(s) it produced,
        # per track_index — written by processing/splicer.py's
        # process_session once it finishes splicing.
        session_takes = data.get("takes", {})

        tracks = []
        for name in track_names:
            track_index = track_index_by_name.get(name)
            is_filter_draw = track_index in filter_slot_indices
            takes = session_takes.get(str(track_index), [])
            status = self._track_take_status(data, track_index) if track_index is not None else "not recorded"
            # A song set slot redrawn mid-session logs every draw under
            # the same track_index, so its takes (and status) have to be
            # split back out per song — otherwise every draw's row shows
            # every take, and reassigning one from the wrong row renamed
            # its file after the wrong song (see reassign_take). A take
            # snapshot carries its own track_name since splicer.py began
            # recording it; an older one is assumed to belong to the
            # slot's final draw (filter_slot_draws' "name"), the only
            # draw such a session could have filed a take under.
            if is_filter_draw:
                final_draw_name = (filter_slot_draws.get(str(track_index)) or {}).get("name")
                takes = [
                    t for t in takes
                    if t.get("track_name", final_draw_name) in (name, None)
                ]
                if status == "completed" and not takes:
                    status = "skipped"
            tracks.append({
                "track_name": name, "is_filter_draw": is_filter_draw, "takes": takes, "status": status,
            })

        events = data.get("events", [])
        date_display = self._format_session_datetime(events[0]["wall_time"]) if events else ""
        duration = self._format_session_duration(events[-1]["timestamp"]) if events else ""

        # Which of this session's own raw vault files are still present
        # on local disk right now — not the same question as a *take's*
        # has_video/has_midi (project.py), which is about a take already
        # filed into a project; this is about the session's own capture,
        # before/regardless of whether it's ever been spliced into any.
        # None of local/local-only if session_vault_mode "remote" already
        # pruned it away after syncing (see vault.sync_and_maybe_prune) —
        # not checked against the remote itself, so this only ever
        # answers "is it here right now", same as has_video/has_midi.
        vault_tags: list[str] = []
        session_dir_path = self._local_session_dir_path(session_dir)
        if session_dir_path is not None:
            if (session_dir_path / "session.flac").exists():
                vault_tags.append("flac")
            if (session_dir_path / "session_midi.mid").exists():
                vault_tags.append("midi")
            # session_video*.mp4: a session from before cameras were a set;
            # camera<N>_*.mp4: each camera's own video (raw or finished).
            if any(session_dir_path.glob("session_video*.mp4")) or any(session_dir_path.glob("camera*_*.mp4")):
                vault_tags.append("video")

        return {
            **data, "session_dir": session_dir, "tracks": tracks,
            "date_display": date_display, "duration": duration, "vault_tags": vault_tags,
            "processed": "takes" in data,
        }

    @staticmethod
    def _format_session_datetime(wall_time: str) -> str:
        """wall_time (utils.wall_timestamp's "%Y-%m-%d %H:%M:%S") as
        "Tuesday, September 23, 2026 at 5:14 PM" — falls back to
        `wall_time` itself unparsed rather than raising, for a log
        recorded before this format was in use."""
        from datetime import datetime
        try:
            dt = datetime.strptime(wall_time, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return wall_time
        return dt.strftime("%A, %B %-d, %Y at %-I:%M %p")

    def process_pending_session(self, session_dir: str) -> str:
        config = self.get_config()
        session_dir_path = self._local_session_dir_path(session_dir)
        if session_dir_path is None:
            raise BackendError(f"Session '{session_dir}' isn't available locally to process.")
        with self._record_lock:
            active = self._active_session
            if active is not None and active.session_dir == session_dir_path:
                raise BackendError("This session is still recording — wait for it to end first.")
        from .processing.splicer import process_session
        summary = process_session(session_dir=session_dir_path, config=config)
        from .vault import sync_and_maybe_prune
        with _session_upload_lock:
            sync_and_maybe_prune(config, session_dir_path,
                                 log=lambda msg: self._emit("vault_status", {"status": msg}))
        with _vault_sync_lock:
            self._sync_vault(config, prune=not self.is_session_active())
        return summary

    def delete_session(self, session_dir: str) -> dict:
        if not session_dir or "/" in session_dir or "\\" in session_dir or session_dir in (".", ".."):
            raise BackendError(f"Invalid session name '{session_dir}'.")
        with self._record_lock:
            if self._active_session is not None:
                raise BackendError("A session is recording — end it before deleting a session.")
        thread = self._processing_thread
        if thread is not None and thread.is_alive():
            raise BackendError("A session is still being processed — try again once it's done.")

        config = self.get_config()
        local_dir = self._local_session_dir_path(session_dir)
        try:
            _, data = self._read_session_log(session_dir)
        except BackendError:
            if local_dir is None:
                raise
            data = {}  # a local session with a missing/corrupt log: still deletable

        # label -> filename for every take this session filed.
        takes = [
            (t.get("instrument", ""), t["filename"])
            for entries in (data.get("takes") or {}).values() for t in entries if t.get("filename")
        ]
        from .vault import TAKE_FILE_EXTENSIONS
        take_files = [f"{Path(filename).stem}{ext}" for _, filename in takes for ext in TAKE_FILE_EXTENSIONS]

        from .vault import remote_vault
        client = remote_vault(config)
        if client is not None:
            relatives = [f"sessions/{session_dir}"] + [f"completed_takes/{name}" for name in take_files]
            if not client.delete_paths(relatives):
                raise BackendError(f"Could not delete '{session_dir}' from the vault at {client.url} — nothing was deleted.")

        filenames = {filename for _, filename in takes}
        from .vault import forget_takes
        forget_takes(config, filenames)

        if local_dir is not None:
            shutil.rmtree(local_dir)
        return {"takes_deleted": len(filenames)}

    def correct_session_instrument(self, session_dir: str, new_instrument: str) -> None:
        config = self.get_config()
        inst = config.get_instrument(new_instrument)
        if inst is None:
            raise BackendError(f"Instrument '{new_instrument}' not found.")
        log_path, data = self._read_session_log(session_dir)
        # Deliberately doesn't also rename the session directory: its
        # instrument suffix is cosmetic only (nothing reads it back out —
        # every actual lookup goes through session_log.json's own
        # "instrument" field, corrected below), and string-surgery on a
        # real directory path for a cosmetic fix isn't worth the risk of
        # getting it wrong.
        data["instrument"] = inst.full_name
        data["instrument_label"] = inst.label
        if log_path is not None:
            log_path.write_text(json.dumps(data, indent=2))
            return
        # Remote-only session (see _read_session_log) — write the
        # correction back to the vault server instead of to a local file,
        # so the remote vault stays the one true copy rather than this
        # machine quietly growing a local fork of it.
        from .vault import remote_vault
        client = remote_vault(config)
        if client is None or not client.write_session_log(session_dir, data):
            raise BackendError(f"Could not write the correction back to the vault at {config.vault_server}.")

    def _move_take_file(
        self, project: Project, track_name: str, new_instrument: str, take: TakeInfo, source: str,
        backing_track: str,
    ) -> TakeInfo:
        """Rename a completed take's audio (and video/MIDI, if present)
        file(s) on disk to new_instrument's naming convention, returning
        the new TakeInfo — reassign_take's two cases (an ordinary setlist
        track, and a track drawn from a song set slot) do this
        identical file move; only where the resulting TakeInfo then gets
        stored differs."""
        from .utils import next_take_number, take_filename
        old_stem = Path(take.filename).stem
        old_audio_path = project.completed_takes_dir / take.filename
        old_video_path = project.completed_takes_dir / f"{old_stem}.mp4"
        old_midi_path = project.completed_takes_dir / f"{old_stem}.mid"
        old_ref_path = project.completed_takes_dir / f"{old_stem}.video.json"
        ext = Path(take.filename).suffix.lstrip(".") or "flac"

        # Under "Remote only" storage the take's audio may only be on the
        # vault: fetched back first, so it's renamed here and the next vault
        # sync uploads it under its new name (the old names are deleted there).
        from .vault import remote_vault
        client = remote_vault(self.get_config())
        remote_names: list[str] = []
        if client is not None:
            remote_names = [f["name"] for f in client.list_files("completed_takes") or []]
            if not old_audio_path.exists() and take.filename in remote_names:
                if not client.download_file(f"completed_takes/{take.filename}", old_audio_path):
                    raise BackendError(f"Could not download '{take.filename}' from the vault at {client.url} to rename it.")

        new_take_number = next_take_number(project.completed_takes_dir, track_name, new_instrument, remote_names)
        new_filename = take_filename(track_name, new_instrument, new_take_number, source, backing_track, ext)
        new_stem = Path(new_filename).stem
        new_audio_path = project.completed_takes_dir / new_filename
        new_video_path = project.completed_takes_dir / f"{new_stem}.mp4"
        new_midi_path = project.completed_takes_dir / f"{new_stem}.mid"

        if old_audio_path.exists():
            shutil.move(str(old_audio_path), str(new_audio_path))
        if old_video_path.exists():
            shutil.move(str(old_video_path), str(new_video_path))
        if old_ref_path.exists():  # see take_video.py
            shutil.move(str(old_ref_path), str(project.completed_takes_dir / f"{new_stem}.video.json"))
        from .take_video import take_has_video
        has_video = take_has_video(new_audio_path)
        has_midi = take.has_midi and old_midi_path.exists()
        if has_midi:
            shutil.move(str(old_midi_path), str(new_midi_path))
        if client is not None:
            old_names = {take.filename, f"{old_stem}.mp4", f"{old_stem}.mid", f"{old_stem}.video.json"}
            stale = [f"completed_takes/{n}" for n in old_names if n in remote_names]
            if stale and not client.delete_paths(stale):
                print(f"takeloom: couldn't remove the old names of '{take.filename}' from the vault at {client.url}")

        return TakeInfo(
            instrument=new_instrument, take_number=new_take_number, filename=new_filename,
            volume=take.volume, has_video=has_video, has_midi=has_midi, input_label=take.input_label,
            source=take.source,
        )

    def _update_session_take_snapshot(
        self, session_dir: str, track_index: int, old_filename: str, new_take: TakeInfo,
    ) -> None:
        """Keep session_dir's own "takes" snapshot (see get_session_
        detail's docstring) in sync with a take reassign_take just
        renamed — without this, the session that originally produced a
        take keeps pointing at a filename that no longer exists the
        moment it's ever reassigned, which later surfaces as a "could
        not download" error for a take that isn't actually gone, just
        renamed.

        Best-effort and silent on any failure (log read/write, or this
        take not actually appearing under old_filename) — reassign_take's
        own, more important work (the actual file move) has already
        succeeded by the time this runs; a session history staying one
        step stale isn't worth failing the whole reassignment over."""
        try:
            log_path, data = self._read_session_log(session_dir)
        except BackendError:
            return
        entries = (data.get("takes") or {}).get(str(track_index))
        if not entries:
            return
        changed = False
        for i, entry in enumerate(entries):
            if entry.get("filename") == old_filename:
                entries[i] = {**entry, "instrument": new_take.instrument, **asdict(new_take)}
                changed = True
        if not changed:
            return
        if log_path is not None:
            log_path.write_text(json.dumps(data, indent=2))
        else:
            from .vault import remote_vault
            client = remote_vault(self.get_config())
            if client is not None:
                client.write_session_log(session_dir, data)

    def _take_home(self, data: dict, project: Project, track_index) -> Project:
        """The setlist a session's take at `track_index` is filed in: its
        own, or for an Up next session, the one the song came from (see
        splicer.py's SessionTakeHomes)."""
        snapshot = data.get("setlist_snapshot")
        if data.get("project") != SESSION_SETLIST or not isinstance(snapshot, list) \
                or not isinstance(track_index, int) or not 0 <= track_index < len(snapshot):
            return project
        origin = (snapshot[track_index] or {}).get("origin_setlist") or REQUESTED_SONGS_SETLIST
        try:
            return self._open_project(origin)
        except BackendError:
            return project

    def reassign_take(self, session_dir: str, track_name: str, old_instrument: str, new_instrument: str) -> None:
        config = self.get_config()
        if new_instrument not in INSTRUMENT_LABELS:
            raise BackendError(f"'{new_instrument}' isn't a recognized instrument label.")
        _, data = self._read_session_log(session_dir)
        filter_slot_draws = data.get("filter_slot_draws", {})

        track_index = None
        for e in data.get("events", []):
            if e.get("track_name") == track_name:
                track_index = e.get("track_index")
                break
        if track_index is None:
            raise BackendError(f"Track '{track_name}' wasn't touched by session '{session_dir}'.")

        project = self._open_project(data.get("project", ""))
        from .processing.splicer import filter_draw_for_track
        from .vault import load_inspiration_index, save_inspiration_index, vault_root
        root = vault_root(config)

        if str(track_index) in filter_slot_draws:
            # Drawn from a song set slot — its take isn't filed
            # on any TrackEntry in the setlist (a song set slot's own entry
            # never holds one, see TrackEntry's docstring); it lives in the
            # shared vault-wide inspiration-take index instead, keyed by
            # exactly which song this session drew — filter_slot_draws
            # records that, same lookup get_session_detail/analyze_take
            # already use to find it reliably.
            track_id = (filter_draw_for_track(data, track_index, track_name) or {}).get("inspiration_track_id")
            index = load_inspiration_index(root)
            shared = index.get(str(track_id)) if track_id else None
            if shared is None:
                raise BackendError(f"No shared inspiration record found for '{track_name}'.")
            take = shared.get_take_for_instrument(old_instrument)
            if take is None:
                raise BackendError(f"No take is currently filed under '{old_instrument}' for '{track_name}'.")

            # shared.name, not the caller's track_name: a slot that skipped
            # past earlier draws logs all of them under this same
            # track_index, so track_name may be a skipped draw's name —
            # which once renamed a take's file after the wrong song.
            new_take = self._move_take_file(
                project, shared.name or track_name, new_instrument, take,
                source="inspiration", backing_track=f"inspiration_{track_id}",
            )
            del shared.preferred_takes[old_instrument]
            shared.set_preferred_take(new_instrument, new_take)
            save_inspiration_index(root, index)
            self._update_session_take_snapshot(session_dir, track_index, take.filename, new_take)
            self._sync_vault_soon()
            return

        project = self._take_home(data, project, track_index)
        entry = next((t for t in project.setlist.tracks if t.name == track_name), None)
        if entry is None:
            raise BackendError(f"Track '{track_name}' no longer exists in project '{project.name}'.")
        take = entry.get_take_for_instrument(old_instrument)
        if take is None:
            raise BackendError(f"No take is currently filed under '{old_instrument}' for '{track_name}'.")

        new_take = self._move_take_file(
            project, track_name, new_instrument, take,
            source=entry.source_label(), backing_track=entry.backing_track,
        )
        del entry.preferred_takes[old_instrument]
        entry.set_preferred_take(new_instrument, new_take)
        project.save_setlist()

        if entry.inspiration_track_id:
            # Non-filter inspiration-sourced track: splicer.py mirrors its
            # take into the shared vault-wide index alongside the setlist's
            # own preferred_takes (see process_session) — keep both in
            # sync here too, so another project referencing the same song
            # doesn't keep offering the take under the old instrument.
            index = load_inspiration_index(root)
            shared_entry = index.get(str(entry.inspiration_track_id))
            if shared_entry is not None and old_instrument in shared_entry.preferred_takes:
                del shared_entry.preferred_takes[old_instrument]
                shared_entry.set_preferred_take(new_instrument, new_take)
                save_inspiration_index(root, index)

        self._update_session_take_snapshot(session_dir, track_index, take.filename, new_take)
        self._sync_vault_soon()

    def analyze_take(self, session_dir: str, track_name: str, instrument_name: str) -> dict:
        config = self.get_config()
        _, data = self._read_session_log(session_dir)
        project = self._open_project(data.get("project", ""))

        track_index = None
        for e in data.get("events", []):
            if e.get("track_name") == track_name:
                track_index = e.get("track_index")
                break
        filter_slot_draws = data.get("filter_slot_draws", {})

        take = None
        if track_index is not None and str(track_index) in filter_slot_draws:
            # Same reasoning as get_session_detail: a song set slot's own
            # TrackEntry never holds a take — look the drawn song up in
            # the shared vault-wide inspiration-take index instead.
            from .processing.splicer import filter_draw_for_track
            from .vault import get_inspiration_entry, vault_root
            track_id = (filter_draw_for_track(data, track_index, track_name) or {}).get("inspiration_track_id")
            shared = get_inspiration_entry(vault_root(config), track_id) if track_id else None
            take = shared.get_take_for_instrument(instrument_name) if shared is not None else None
        else:
            project = self._take_home(data, project, track_index)
            entry = next((t for t in project.setlist.tracks if t.name == track_name), None)
            if entry is None:
                raise BackendError(f"Track '{track_name}' no longer exists in project '{project.name}'.")
            take = entry.get_take_for_instrument(instrument_name)
        if take is None:
            raise BackendError(f"No take is currently filed under '{instrument_name}' for '{track_name}'.")

        take_path = project.completed_takes_dir / take.filename
        if not take_path.exists():
            # Distinct from the audio-analyzed-but-inconclusive case
            # below (also {"guess": None}) — this one's a file that
            # simply isn't here right now (e.g. pruned locally under
            # "remote" vault mode), not something classify_audio_file
            # ever got to look at.
            raise BackendError(f"'{take.filename}' isn't available locally right now.")

        # Narrow the comparison to instruments on the take's own actual
        # input — take.input_label is the physical input this take was
        # *actually* recorded from, captured at record time (see backend.
        # py's _SessionEvent/_save_session_log and processing/splicer.py's
        # CompletedTake) — an immutable fact about the take itself, so
        # this is the most precise possible scope and survives instrument_
        # name's label being renamed or removed from config entirely
        # since the take was recorded. Comparing against unrelated
        # hardware inputs (e.g. a guitar's DI against a piano on a
        # different device entirely) can't be what actually got recorded
        # here regardless of what the audio sounds like, and would
        # reintroduce the classifier's bias toward whichever candidate has
        # the widest default frequency range (see audio/instrument_
        # classifier.py's module docstring and _DEFAULT_RANGES_BY_LABEL).
        candidates = [i for i in config.instruments if i.input_label == take.input_label]
        if not candidates:
            # Nothing currently configured shares the take's actual input
            # — exactly the take that most needs analysis, not less:
            # refusing outright leaves no way to find out where it
            # actually belongs. Fall back to comparing against every
            # currently configured instrument instead — the bias caveat
            # above still applies with less precision, but a possibly-
            # imprecise guess beats no guess at all here.
            candidates = list(config.instruments)
        if not candidates:
            raise BackendError("No instruments are currently configured to compare this take's audio against.")

        from .audio.instrument_classifier import classify_audio_file
        guess, confidence = classify_audio_file(take_path, candidates)
        return {"guess": guess, "confidence": confidence}

    def ensure_take_local(self, project_name: str, filename: str) -> str:
        config = self.get_config()
        project = self._open_project(project_name)
        local_path = project.completed_takes_dir / filename
        if local_path.exists():
            return str(local_path)
        from .vault import remote_vault
        client = remote_vault(config)
        if client is None:
            raise BackendError(f"'{filename}' isn't available locally, and no paired remote vault is configured.")
        if not client.download_file(f"completed_takes/{filename}", local_path):
            raise BackendError(f"Could not download '{filename}' from the vault at {client.url}.")
        return str(local_path)

    def ensure_backing_track_local(self, take_filename: str) -> str:
        config = self.get_config()
        records, _index = self._find_track_records(config, take_filename)
        if not records:
            raise BackendError(f"Could not find any project or record referencing take '{take_filename}'.")
        entry = records[0][1]
        if not entry.backing_track:
            raise BackendError(f"'{entry.name}' has no backing track.")
        local_path = Path(config.session_vault_path) / "backing_tracks" / entry.backing_track
        if local_path.exists():
            return str(local_path)
        if entry.inspiration_track_id:
            from .inspiration import InspirationError, download_inspiration_track
            try:
                download_inspiration_track(entry, local_path, config)
            except InspirationError as e:
                raise BackendError(f"Could not download the backing track for '{entry.name}': {e}") from e
            return str(local_path)
        from .vault import remote_vault
        client = remote_vault(config)
        if client is None:
            raise BackendError(
                f"Backing track '{entry.backing_track}' isn't available locally, and no paired remote vault is configured."
            )
        if not client.download_file(f"backing_tracks/{entry.backing_track}", local_path):
            raise BackendError(f"Could not download '{entry.backing_track}' from the vault at {client.url}.")
        return str(local_path)

    def get_backing_playback_path(self, take_filename: str) -> str:
        path = Path(self.ensure_backing_track_local(take_filename))
        from .vault import load_backing_tuning
        cents = load_backing_tuning(Path(self.get_config().session_vault_path), path.name)
        return str(_pitched_playback_path(path, cents))

    def get_take_video_path(self, filename: str, camera: str = "") -> str:
        import hashlib

        from .take_video import choose_camera, clip_take_video, read_take_video_ref
        from .vault import remote_vault, vault_root
        if not filename or "/" in filename or "\\" in filename:
            raise BackendError(f"Invalid take name '{filename}'.")
        config = self.get_config()
        root = vault_root(config)
        audio = root / "completed_takes" / filename
        legacy = audio.with_suffix(".mp4")
        if legacy.exists():
            return str(legacy)
        info = read_take_video_ref(audio)
        if info is not None and "cameras" not in info and "start_s" not in info:
            return self._sources_take_video(filename, info, camera, root)
        ref = choose_camera(info, camera) if info is not None else None
        if ref is None:
            raise BackendError(f"'{filename}' has no video.")
        video_file = str(ref["file"])
        if "/" in video_file or "\\" in video_file or video_file.startswith("."):
            raise BackendError(f"'{filename}' names a bad video file ({video_file!r}).")
        cache_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_take_videos")
        tag = hashlib.sha1(str(ref.get("camera", "")).encode()).hexdigest()[:8]
        out = cache_dir / f"{audio.stem}.{tag}.mp4"
        if out.exists():
            return str(out)
        session_video = root / "sessions" / info["session"] / video_file
        if session_video.exists():
            if not clip_take_video(session_video, ref, out):
                raise BackendError(f"Could not cut '{filename}' out of {session_video}.")
            return str(out)
        client = remote_vault(config)
        if client is None:
            raise BackendError(
                f"The session video for '{filename}' ({ref['session']}) isn't on this machine, "
                "and no paired remote vault is configured."
            )
        if not client.download_take_video(filename, out, camera=ref.get("camera", "")):
            raise BackendError(f"Could not get the video for '{filename}' from the vault at {client.url}.")
        return str(out)

    def _sources_take_video(self, filename: str, info: dict, camera: str, root: Path) -> str:
        """get_take_video_path for a take of a session whose cameras are
        sources: cut here if the session's still here, else by the vault."""
        import hashlib
        from .ffmpeg_bin import FFMPEG
        from .take_video import sources_clip_cmd
        from .vault import remote_vault
        session = str(info.get("session") or "")
        cache_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_take_videos")
        out = cache_dir / f"{Path(filename).stem}.{hashlib.sha1(camera.encode()).hexdigest()[:8]}.mp4"
        local = self._local_session_dir_path(session) if session else None
        if local is not None:
            try:
                data = json.loads((local / "session_log.json").read_text())
            except (OSError, ValueError) as e:
                raise BackendError(f"Can't read {session}'s session log: {e}") from e
            source = next((e.get("source") for entries in (data.get("takes") or {}).values() for e in entries
                           if e.get("filename") == filename and e.get("source")), None)
            cmd = sources_clip_cmd(FFMPEG, local, data, info, source, camera, out) if source else None
            if cmd is None:
                raise BackendError(f"No camera of {session} has video for '{filename}' yet.")
            if subprocess.run(cmd, capture_output=True).returncode != 0 or not out.exists():
                raise BackendError(f"Could not cut '{filename}' from {session}'s cameras.")
            return str(out)
        client = remote_vault(self.get_config())
        if client is None:
            raise BackendError(f"{session} isn't on this machine, and no paired remote vault is configured.")
        if not client.download_take_video(filename, out, camera=camera):
            raise BackendError(f"Could not get the video for '{filename}' from the vault at {client.url}.")
        return str(out)

    def get_take_playback_path(self, project_name: str, filename: str, label: str) -> str:
        path = Path(self.ensure_take_local(project_name, filename))
        settings = self.get_config().compressor_for_label(label)
        play_path = _compressed_playback_path(path, settings)
        return str(play_path)

    def list_completed_takes(self) -> list[dict]:
        config = self.get_config()
        vault_root = Path(config.session_vault_path)
        completed_dir = vault_root / "completed_takes"
        by_filename: dict[str, dict] = {}

        take_files = self._completed_take_files(config)

        def add(entry: TrackEntry, label: str, take: TakeInfo) -> None:
            recorded_at = take_files.get(take.filename)
            by_filename[take.filename] = {
                "track_name": entry.name, "instrument": label, "filename": take.filename,
                "backing_source": entry.source_label(),
                # Full, untrimmed backing-track length — duration_seconds is
                # already net of the trim (see TrackEntry). None if unknown.
                "backing_duration_seconds": (
                    entry.duration_seconds + entry.trim_start_seconds + entry.trim_end_seconds
                    if entry.duration_seconds > 0 else None
                ),
                "take_number": take.take_number, "has_video": take.has_video, "has_midi": take.has_midi,
                "volume": take.volume,
                "recorded_at": recorded_at,
                # Non-destructive "edit backing track" trim (see
                # edit_backing_track) — already-affected takes carry this
                # along to wherever a take dict ends up used for playback
                # (the Completed Takes mixer) or re-edit (its trim editor,
                # ui/backing_trim_editor.py, showing the current values)
                # without a second lookup.
                "trim_start_seconds": entry.trim_start_seconds,
                "trim_end_seconds": entry.trim_end_seconds,
            }

        entry_of: dict[str, TrackEntry] = {}  # row filename -> the record it came from
        for path in Project.list_projects(Path(config.projects_dir)):
            try:
                project = Project.open(path, vault_root)
            except Exception:
                continue
            for track in project.setlist.tracks:
                for label, take in track.preferred_takes.items():
                    add(track, label, take)
                    entry_of[take.filename] = track

        from .vault import load_inspiration_index
        for entry in load_inspiration_index(vault_root).values():
            for label, take in entry.preferred_takes.items():
                add(entry, label, take)
                entry_of[take.filename] = entry

        # Every take file on disk per song+label — one directory listing
        # for the whole vault, then scanned once per distinct backing
        # track (two records can share a song name but not its audio).
        names = list(take_files)
        scans: dict[tuple, dict[str, list[dict]]] = {}
        preferred_labels: dict[str, set[str]] = {}
        for row in by_filename.values():
            preferred_labels.setdefault(row["track_name"], set()).add(row["instrument"])
        for row in by_filename.values():
            entry = entry_of[row["filename"]]
            key = (entry.name, entry.source_label(), entry.backing_track)
            if key not in scans:
                scans[key] = _scan_song_take_files(names, entry, completed_dir)
            song_files = scans[key]
            alternates = {t["filename"]: t for t in song_files.get(row["instrument"], [])}
            # The current take is always offered, even if its file isn't on
            # local disk right now (pruned under "remote" vault mode).
            alternates.setdefault(row["filename"], {
                "take_number": row["take_number"], "filename": row["filename"],
                "has_video": row["has_video"], "has_midi": row["has_midi"],
            })
            row["alternate_takes"] = sorted(alternates.values(), key=lambda t: t["take_number"])
            row["unpreferred_takes"] = {
                label: takes for label, takes in song_files.items()
                if label not in preferred_labels[row["track_name"]]
            }

        return sorted(by_filename.values(), key=lambda d: d["track_name"].lower())

    def set_preferred_take(self, take_filename: str, instrument: str, new_filename: str | None) -> None:
        config = self.get_config()
        root = Path(config.session_vault_path)
        completed_dir = root / "completed_takes"
        records, inspiration_index = self._find_track_records(config, take_filename)
        if not records:
            raise BackendError(f"Could not find any project or record referencing take '{take_filename}'.")

        new_take: TakeInfo | None = None
        if new_filename is not None:
            names = [new_filename] if new_filename in self._completed_take_files(config) else []
            match = next(
                (t for t in _scan_song_take_files(names, records[0][1], completed_dir).get(instrument, [])
                 if t["filename"] == new_filename),
                None,
            )
            if match is None:
                raise BackendError(
                    f"'{new_filename}' isn't a {instrument} take of '{records[0][1].name}' in {completed_dir}."
                )
            new_take = TakeInfo(
                instrument=instrument, take_number=match["take_number"], filename=new_filename,
                has_video=match["has_video"], has_midi=match["has_midi"], chosen_at=time.time(),
            )

        shared_touched = False
        for project, entry in records:
            if new_take is None:
                entry.preferred_takes.pop(instrument, None)
            else:
                entry.set_preferred_take(instrument, new_take)
            if project is not None:
                project.save_setlist()
            else:
                shared_touched = True
        if shared_touched:
            from .vault import save_inspiration_index
            save_inspiration_index(root, inspiration_index)
        self._sync_vault_soon()

    def _completed_take_files(self, config: StudioConfig) -> dict[str, float | None]:
        """Every completed take's audio file — here, and (with a remote
        vault) on the vault, where under "Remote only" storage a take's
        audio is the only copy — mapped to when it was recorded (its
        file's mtime; None if unknown)."""
        files: dict[str, float | None] = {}
        from .vault import remote_vault
        client = remote_vault(config)
        if client is not None:
            for f in client.list_files("completed_takes") or []:
                if Path(f["name"]).suffix.lower() in TAKE_AUDIO_EXTS:
                    files[f["name"]] = f.get("mtime")
        completed_dir = Path(config.session_vault_path) / "completed_takes"
        try:
            for p in completed_dir.iterdir():
                if p.suffix.lower() in TAKE_AUDIO_EXTS and not p.name.startswith("."):
                    files[p.name] = p.stat().st_mtime
        except OSError:
            pass
        return files

    # --- changes made on the vault's web UI ---

    _APPLIED_EDITS = ".setlist_edits_applied.json"

    def _apply_vault_setlist_edits(self, config: StudioConfig, client, log) -> list[str]:
        """Make the setlist changes queued from the vault's Completed Takes
        page (vault_server/takeloom_vault/completed.py) here, in order, each
        once: a song's preferred take for an instrument (set_preferred_take)
        or its backing-track trim (edit_backing_track). One that no longer
        applies (its take was replaced meanwhile...) is logged and dropped.
        Returns the ids of every queued edit now made here — to acknowledge
        once the setlists have gone up (_sync_vault). Only while no session
        is open: an open session's setlist could write them back."""
        from .utils import atomic_write_text
        from .vault import vault_root
        edits = client.setlist_edits()
        if not edits:
            return []
        path = vault_root(config) / self._APPLIED_EDITS
        try:
            applied = set(json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            applied = set()
        queued = {e["id"] for e in edits}
        fresh = [e for e in edits if e["id"] not in applied]
        self._applying_vault_edits = True
        try:
            for e in fresh:
                song = e.get("song") or e.get("take_filename")
                try:
                    if e.get("type") == "preferred_take":
                        self.set_preferred_take(str(e.get("take_filename") or ""), str(e.get("instrument") or ""),
                                                e.get("new_filename") or None)
                        log(f"From the vault's web UI: '{song}' {e.get('instrument')} take is now "
                            f"{e.get('new_filename') or 'none'}.")
                    elif e.get("type") == "trim":
                        self.edit_backing_track(str(e.get("take_filename") or ""),
                                                float(e.get("trim_start_seconds") or 0.0),
                                                float(e.get("trim_end_seconds") or 0.0))
                        log(f"From the vault's web UI: '{song}' trimmed to "
                            f"{e.get('trim_start_seconds')}s / {e.get('trim_end_seconds')}s.")
                    else:
                        log(f"Skipped an unknown change from the vault's web UI ({e.get('type')!r}).")
                except (BackendError, OSError, ValueError) as err:
                    log(f"Couldn't make a change from the vault's web UI to '{song}': {err} — dropped it.")
                applied.add(e["id"])
        finally:
            self._applying_vault_edits = False
        atomic_write_text(path, json.dumps(sorted(applied & queued), indent=2))
        return sorted(applied & queued)

    def _pull_vault_compressor_settings(self, config: StudioConfig, client, log) -> None:
        """Each instrument label's compressor settings from the vault (set on
        its Completed Takes page — takeloom has no controls for them any
        more) into this machine's config, and `config`, for what's played
        live and back here. The first time, when the vault has none yet,
        this machine's own go up to it instead. Applied at once to the
        ambient monitor's engine; a session's engine reads them as it opens.
        Best-effort: unchanged if the vault can't be reached."""
        from dataclasses import asdict
        result = client.compressor_settings()
        if result is None:
            return
        if not result.get("configured") and config.compressor_settings:
            result = client.compressor_settings(
                seed={label: asdict(cs) for label, cs in config.compressor_settings.items()}) or result
        fields = CompressorSettings.__dataclass_fields__
        pulled = {str(label): CompressorSettings(**{k: v for k, v in cs.items() if k in fields})
                  for label, cs in result["settings"].items() if isinstance(cs, dict)}
        current = self.get_config()
        if pulled == current.compressor_settings:
            config.compressor_settings = pulled
            return
        current.compressor_settings = pulled
        current.save(self._config_path)
        config.compressor_settings = pulled
        log("Compressor settings updated from the vault's web UI.")
        engine, inst = self._get_active_engine_and_inst()
        if engine is not None and inst is not None:
            engine.set_compressor_settings(current.compressor_for_label(inst.label))

    def _share_inspiration_settings(self, config: StudioConfig, client, log) -> None:
        """The inspiration server's address and key, shared through the
        vault as a session opens (before its songs are downloaded): this
        machine's own go up, or, with none of its own (the laptop), the
        vault's come down into its config. Best-effort."""
        if config.inspiration_server.strip():
            vault = client.inspiration_settings()
            mine = (config.inspiration_server.strip().rstrip("/"), config.inspiration_api_key)
            if vault is not None and (vault["server"], vault["api_key"]) != mine:
                client.inspiration_settings(mine)
            return
        vault = client.inspiration_settings()
        if not vault or not vault.get("server"):
            return
        current = self.get_config()
        current.inspiration_server, current.inspiration_api_key = vault["server"], vault["api_key"]
        current.save(self._config_path)
        config.inspiration_server, config.inspiration_api_key = vault["server"], vault["api_key"]
        log(f"Using the inspiration server the vault has: {vault['server']}")

    # What _pull_vault_streaming_settings takes from the vault: the stream's
    # settings bar whether this session streams (the Start Streaming/Start
    # Local choice) and the YouTube account's own OAuth fields.
    VAULT_STREAMING_FIELDS = (
        "youtube_stream_key", "streaming_extra_targets", "streaming_video_width", "streaming_bitrate_kbps",
        "youtube_title_template", "youtube_description_template", "youtube_broadcast_visibility",
        "streaming_dry_run", "youtube_broadcast_license",
    )

    def _pull_vault_streaming_settings(self, config: StudioConfig, client, log) -> None:
        """The live stream's settings from the vault (its Streaming page —
        the vault makes the stream) into this machine's config, and
        `config`, as a session opens. The first time, when the vault has
        none yet, this machine's own go up to it instead. Best-effort:
        unchanged if the vault can't be reached."""
        fields = self.VAULT_STREAMING_FIELDS
        result = client.streaming_settings()
        if result is None:
            return
        if not result.get("configured") and config.youtube_stream_key:
            result = client.streaming_settings(
                seed={f: getattr(config, f) for f in fields
                      if f not in ("streaming_dry_run", "youtube_broadcast_license")}) or result
            if not result.get("configured"):
                return
        pulled = {f: result["settings"][f] for f in fields if f in result["settings"]}
        if "streaming_extra_targets" in pulled:
            pulled["streaming_extra_targets"] = [str(t) for t in pulled["streaming_extra_targets"] or []]
        for f in ("streaming_video_width", "streaming_bitrate_kbps"):
            if f in pulled:
                pulled[f] = int(pulled[f])
        current = self.get_config()
        if all(getattr(current, f) == v for f, v in pulled.items()):
            for f, v in pulled.items():
                setattr(config, f, v)
            return
        for f, v in pulled.items():
            setattr(current, f, v)
            setattr(config, f, v)
        current.save(self._config_path)
        log("Streaming settings updated from the vault's Streaming page.")

    def _sync_vault(self, config: StudioConfig, log=None, prune: bool = True) -> dict | None:
        """vault.sync_vault_files, catching up first (when no session is
        open — `prune`) on what was changed on the vault's web UI, and then
        taking those changes off its queue once the setlists are up."""
        from .vault import remote_vault, sync_vault_files
        log = log or (lambda msg: print(f"takeloom: {msg}"))
        client = remote_vault(config) if prune else None
        done: list[str] = []
        if client is not None:
            try:
                done = self._apply_vault_setlist_edits(config, client, log)
            except Exception as e:  # noqa: BLE001 — best-effort, like the sync itself
                log(f"Couldn't catch up on changes made on the vault's web UI: {type(e).__name__}: {e}")
            try:
                self._pull_vault_compressor_settings(config, client, log)
            except Exception as e:  # noqa: BLE001
                log(f"Couldn't get the compressor settings from the vault: {type(e).__name__}: {e}")
        counts = sync_vault_files(config, log=log, prune=prune)
        if client is not None and done and counts is not None and not counts["failed"]:
            client.ack_setlist_edits(done)
        return counts

    def _vault_changed_on_web(self, config: StudioConfig) -> bool:
        """Whether the vault's web UI has changed something since: a queued
        setlist edit (made here or not, until it's acknowledged) or a
        deleted session not caught up on yet."""
        from .vault import _APPLIED_DELETIONS, _vault_deletions, remote_vault, vault_root
        client = remote_vault(config)
        if client is None:
            return False
        if client.setlist_edits():
            return True
        try:
            caught_up = set(json.loads((vault_root(config) / _APPLIED_DELETIONS).read_text()))
        except (OSError, ValueError, TypeError):
            caught_up = set()
        return any(d["session"] not in caught_up for d in _vault_deletions(client))

    def sync_setlists_soon(self) -> None:
        """Send this node's setlists up to the vault (and bring down newer
        ones) on a background thread: after the vault's Setlists page
        changed one here, so the vault (its overflow setlists, Up next)
        sees it now. Never while a session is open."""
        if self.is_session_active():
            return
        config = self.get_config()
        from .vault import remote_vault, sync_setlists
        if remote_vault(config) is None:
            return

        def run() -> None:
            with _vault_sync_lock:
                if not self.is_session_active():
                    sync_setlists(config, log=lambda msg: self._emit("vault_status", {"status": msg}))

        threading.Thread(target=run, daemon=True, name="setlist-sync").start()

    def _sync_vault_soon(self) -> None:
        """Mirror the vault to the remote one (vault.sync_vault_files) on a
        background thread, after a change made outside a session (a saved
        mix, a preferred take...). Never while a session is open: that
        waits for the sync at its end (no network work mid-session)."""
        if getattr(self, "_applying_vault_edits", False):
            return  # _sync_vault syncs once they're all made
        if self.is_session_active():
            return
        config = self.get_config()
        from .vault import remote_vault
        if remote_vault(config) is None:
            return

        def run() -> None:
            with _vault_sync_lock:
                self._sync_vault(config, prune=not self.is_session_active())

        threading.Thread(target=run, daemon=True, name="vault-sync").start()

    def _find_track_records(
        self, config: StudioConfig, take_filename: str,
    ) -> tuple[list[tuple[Project | None, TrackEntry]], dict[str, TrackEntry]]:
        """Every record (a project's own TrackEntry, and/or the shared
        vault-wide inspiration-take index's entry — vault.py) referencing
        `take_filename` in its preferred_takes — the same vault-wide scan
        list_completed_takes does, just stopping at "which record(s)" and
        returned with each project object alongside its entry, rather
        than flattening into plain dicts, so a caller can both read and
        write them back (project.save_setlist() / save_inspiration_index
        with the second return value). A project entry pairs with that
        Project; the shared index's own entry (if any — the only place a
        take drawn from a song set slot ever lives, see TrackEntry's
        docstring) pairs with None instead, since there's no Project to
        save it through. Used by edit_backing_track (resolve what to
        update) and list_completed_takes (read trim_start_seconds/
        trim_end_seconds onto each take row)."""
        root = Path(config.session_vault_path)
        records: list[tuple[Project | None, TrackEntry]] = []
        for path in Project.list_projects(Path(config.projects_dir)):
            try:
                project = Project.open(path, root)
            except Exception:
                continue
            for track in project.setlist.tracks:
                if any(t.filename == take_filename for t in track.preferred_takes.values()):
                    records.append((project, track))

        from .vault import load_inspiration_index
        inspiration_index = load_inspiration_index(root)
        for entry in inspiration_index.values():
            if any(t.filename == take_filename for t in entry.preferred_takes.values()):
                records.append((None, entry))
                break
        return records, inspiration_index

    def get_song_mix(self, track_name: str) -> dict | None:
        from .vault import load_song_mix
        return load_song_mix(Path(self.get_config().session_vault_path), track_name)

    def save_song_mix(self, track_name: str, volumes: dict[str, float], muted: list[str]) -> dict:
        if not track_name:
            raise BackendError("Can't save a mix without a song name.")
        from .vault import save_song_mix
        try:
            mix = save_song_mix(Path(self.get_config().session_vault_path), track_name, volumes, muted)
        except OSError as e:
            raise BackendError(f"Could not save mix for '{track_name}': {e}") from e
        self._sync_vault_soon()
        return mix

    def export_song_mix(
        self, track_name: str, tracks: list[dict], trim_start_seconds: float, trim_end_seconds: float,
        dest_path: str,
    ) -> dict:
        import numpy as np

        from .audio.filters import apply_compressor
        from .audio.formats import LOSSY_EXT, read_audio, write_mp3
        from .take_original import NoOriginalError, lossless_take_path
        from .utils import sanitize_filename
        from .vault import load_backing_tuning
        if not track_name:
            raise BackendError("Can't export a mix without a song name.")
        config = self.get_config()
        root = Path(config.session_vault_path)
        work_dir = Path(tempfile.mkdtemp(prefix="takeloom_export_"))
        notes: list[str] = []
        try:
            mixed: list[tuple[np.ndarray, float]] = []
            sr = 0
            for track in tracks:
                gain = float(track.get("gain", 1.0))
                if track.get("backing"):
                    path = Path(self.ensure_backing_track_local(str(track["take_filename"])))
                    path = _pitched_playback_path(path, load_backing_tuning(root, path.name))
                    data, sr_read = read_audio(path, sr or None)
                else:
                    filename, label = str(track["filename"]), str(track.get("label") or "")
                    source = None
                    records, _index = self._find_track_records(config, filename)
                    for _project, entry in records:
                        for take in entry.preferred_takes.values():
                            if take.filename == filename and take.source:
                                source = take.source
                    try:
                        path = lossless_take_path(config, filename, label, source, work_dir)
                    except NoOriginalError as e:
                        notes.append(f"{label}: mixed from its MP3 ({e})")
                        path = Path(self.ensure_take_local(self._project_for_take(config, filename), filename))
                    data, sr_read = read_audio(path, sr or None)
                    settings = config.compressor_for_label(label)
                    if settings.enabled:
                        data = apply_compressor(data, sr_read, settings)
                sr = sr or sr_read
                if gain > 0:
                    mixed.append((data if data.ndim == 2 else data[:, None], gain))
            if not mixed or not sr:
                raise BackendError(f"Nothing to export for '{track_name}': every track is muted.")
            length = max(len(d) for d, _ in mixed)
            out = np.zeros((length, 2), dtype=np.float32)
            for data, gain in mixed:
                out[:len(data)] += data[:, :2] * gain  # a mono (N,1) track goes to both channels
            start = min(length, int(round(trim_start_seconds * sr)))
            end = max(start, length - int(round(trim_end_seconds * sr)))
            out = np.clip(out[start:end], -1.0, 1.0)
            final_dir = ensure_dir(root / "final_mixes")
            final = final_dir / f"{sanitize_filename(track_name) or 'untitled'}{LOSSY_EXT}"
            try:
                write_mp3(final, out, sr)
            except RuntimeError as e:
                raise BackendError(str(e)) from e
            if dest_path and Path(dest_path).resolve() != final.resolve():
                shutil.copyfile(final, dest_path)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
        self._sync_vault_soon()
        return {"path": dest_path or str(final), "notes": notes}

    def _project_for_take(self, config: StudioConfig, filename: str) -> str:
        """Any project referencing take `filename` (for ensure_take_local),
        else the first project there is."""
        records, _index = self._find_track_records(config, filename)
        for project, _entry in records:
            if project is not None:
                return project.name
        projects = Project.list_projects(Path(config.projects_dir))
        if not projects:
            raise BackendError(f"No project to fetch '{filename}' through.")
        return projects[0].stem

    def edit_backing_track(
        self, take_filename: str, trim_start_seconds: float, trim_end_seconds: float,
    ) -> dict:
        if trim_start_seconds < 0 or trim_end_seconds < 0:
            raise BackendError("Trim amounts can't be negative.")

        config = self.get_config()
        root = Path(config.session_vault_path)
        backing_dir = root / "backing_tracks"

        records, inspiration_index = self._find_track_records(config, take_filename)
        if not records:
            raise BackendError(f"Could not find any project or record referencing take '{take_filename}'.")

        track_name = records[0][1].name
        backing_track = records[0][1].backing_track
        if not backing_track:
            raise BackendError(f"'{track_name}' has no backing track file to trim.")
        backing_path = backing_dir / backing_track
        if not backing_path.exists():
            backing_path = Path(self.ensure_backing_track_local(take_filename))

        # Always measured fresh from the untouched file — never derived
        # from a previously-stored duration_seconds, which may already
        # reflect an earlier trim (this call replaces, not adds to, the
        # trim amounts, so re-trimming from scratch needs the real,
        # original length every time).
        from .audio.formats import get_duration
        full_duration = get_duration(backing_path)
        if trim_start_seconds + trim_end_seconds >= full_duration:
            raise BackendError(
                f"Trim amount ({trim_start_seconds + trim_end_seconds:.1f}s) leaves nothing of "
                f"'{track_name}' ({full_duration:.1f}s long)."
            )
        new_duration = full_duration - trim_start_seconds - trim_end_seconds

        # Union of every instrument's current take across every matched
        # record, deduplicated by filename — an inspiration-sourced
        # track's project entry and its shared-index mirror reference the
        # exact same files, so this just reports each one once.
        affected_takes: dict[str, str] = {}  # filename -> instrument label
        shared_touched = False
        for project, entry in records:
            entry.trim_start_seconds = trim_start_seconds
            entry.trim_end_seconds = trim_end_seconds
            entry.duration_seconds = new_duration
            for label, take in entry.preferred_takes.items():
                affected_takes[take.filename] = label
            if project is not None:
                project.save_setlist()
            else:
                shared_touched = True

        if shared_touched:
            from .vault import save_inspiration_index
            save_inspiration_index(root, inspiration_index)

        return {
            "track_name": track_name,
            "new_duration_seconds": new_duration,
            "affected_takes": [{"instrument": label, "filename": f} for f, label in affected_takes.items()],
        }

    # --- inspiration ---

    def search_inspiration_artists(self, partial: str) -> list[str]:
        from .inspiration import search_artist_suggestions
        return search_artist_suggestions(self.get_config(), partial)

    def search_inspiration_titles(self, partial: str, artist: str = "") -> list[dict]:
        from .inspiration import search_title_suggestions
        return search_title_suggestions(self.get_config(), partial, artist=artist)

    def search_inspiration_by_filter(self, filter_criteria: dict, all_matches: bool = False) -> list[dict]:
        from .inspiration import InspirationError, search_tracks_by_filter
        try:
            return search_tracks_by_filter(self.get_config(), filter_criteria, all_matches=all_matches)
        except InspirationError as e:
            raise BackendError(str(e)) from e

    # --- events ---

    def on_event(self, callback: EventCallback) -> None:
        self._event_callbacks.append(callback)

    def off_event(self, callback: EventCallback) -> None:
        if callback in self._event_callbacks:
            self._event_callbacks.remove(callback)

    def _emit(self, event: str, data: dict) -> None:
        for cb in list(self._event_callbacks):
            try:
                cb(event, data)
            except Exception:
                pass

    # --- recording ---

    def is_recording(self) -> bool:
        # A session *is* the recording — the continuous stream is being
        # captured for its whole duration, playing or not.
        return self._active_session is not None

    def get_levels(self) -> tuple[float, float]:
        # _get_active_engine() rather than session-only, so the VU meters
        # also work during a plain monitoring stream (before Record is
        # pressed) — same as set_compressor_settings already relies on.
        engine = self._get_active_engine()
        if engine is None:
            return (0.0, 0.0)
        return (engine.peak_level, engine.backing_peak_level)

    def get_playback_position(self) -> tuple[float, float]:
        engine = self._get_active_engine()
        if engine is None:
            return (0.0, 0.0)
        return (engine.mixer.position_seconds, engine.mixer.duration_seconds)

    def adjust_backing_volume(self, delta: int) -> None:
        with self._record_lock:
            session = self._active_session
            if session is None or session.current_track is None:
                return
            track = session.current_track
            self._backing_volume = max(0, self._backing_volume + delta)
            track.volume = self._backing_volume
            session.engine.mixer.set_volume("backing", track.volume / 100.0)
            self._log_session_event("backing_volume", f"volume={track.volume}")
            self._save_last_volumes()
            self._emit("recording_status", {"status": f"Backing volume: {track.volume}%"})

    def adjust_takes_volume(self, delta: int) -> None:
        with self._record_lock:
            session = self._active_session
            if session is None or session.current_track is None:
                return
            track = session.current_track
            self._takes_volume = max(0, self._takes_volume + delta)
            track.takes_volume = self._takes_volume
            for src in session.engine.mixer.sources:
                if src.name.startswith("take:"):
                    inst_name = src.name[5:]
                    take_info = track.preferred_takes.get(inst_name)
                    base_vol = take_info.volume if take_info else 1.0
                    session.engine.mixer.set_volume(src.name, base_vol * (track.takes_volume / 100.0))
            self._log_session_event("takes_volume", f"volume={track.takes_volume}")
            self._save_last_volumes()
            self._emit("recording_status", {"status": f"Takes volume: {track.takes_volume}%"})

    def adjust_instrument_volume(self, delta: int) -> None:
        """Nudge *this instrument's own* live-monitor gain — see
        AudioEngine.set_instrument_volume and config.Instrument.
        instrument_volume's own comment for why this is per-instrument
        rather than one shared "sticky" fader the way adjust_backing_
        volume/adjust_takes_volume are. Persisted straight onto whichever
        Instrument is currently active (config.get_instrument, matched
        by full_name — get_config() always hands back a fresh object
        graph, so this never assumes the cached _active_session/_active_
        monitor Instrument reference is the same object) and, when the
        "recording" monitoring mode has the instrument routed through
        the interface's own hardware direct monitor instead, mirrored
        onto that fader too — see _apply_hardware_direct_monitor.

        Clamped to [0, MAX_INSTRUMENT_VOLUME_PERCENT] — see that
        constant's own comment for why a ceiling exists at all.

        Meaningful any time an engine is open at all — including the
        ambient monitor-only stream opened by start_monitoring() before
        Record is ever pressed — unlike adjust_backing_volume/adjust_
        takes_volume, which only make sense mid-take."""
        with self._record_lock:
            engine, active_inst = self._get_active_engine_and_inst()
            if engine is None or active_inst is None:
                return
            config = self.get_config()
            inst = config.get_instrument(active_inst.full_name)
            if inst is None:
                return
            inst.instrument_volume = max(0, min(MAX_INSTRUMENT_VOLUME_PERCENT, inst.instrument_volume + delta))
            config.save(self._config_path)
            engine.set_instrument_volume(inst.instrument_volume / 100.0)
            if self._monitoring_mode == "recording":
                input_info = config.resolve_input(inst.input_label)
                self._apply_hardware_direct_monitor(input_info, True, inst.instrument_volume)
            self._emit("recording_status", {"status": f"Instrument volume: {inst.instrument_volume}%"})

    # --- audio filters (compressor now, more later) ---

    def set_compressor_settings(self, label: str, settings: dict) -> None:
        with self._record_lock:
            config = self.get_config()
            new_settings = CompressorSettings(**settings)
            config.compressor_settings[label] = new_settings
            config.save(self._config_path)
            engine, inst = self._get_active_engine_and_inst()
            if engine is not None and inst is not None and inst.label == label:
                engine.set_compressor_settings(new_settings)

    def set_synth_voice(self, instrument_name: str, voice: str) -> None:
        from .audio.synth import SYNTH_VOICES
        if voice not in SYNTH_VOICES:
            raise BackendError(f"Unknown synth voice '{voice}' (must be one of {', '.join(SYNTH_VOICES)}).")
        with self._record_lock:
            config = self.get_config()
            inst = config.get_instrument(instrument_name)
            if inst is None:
                raise BackendError(f"Instrument '{instrument_name}' not found.")
            if not inst.is_midi:
                raise BackendError(f"'{inst.full_name}' isn't a MIDI-driven instrument.")
            inst.synth_voice = voice
            config.save(self._config_path)
            engine, active_inst = self._get_active_engine_and_inst()
            if (
                engine is not None and active_inst is not None
                and active_inst.full_name.lower() == inst.full_name.lower()
                and engine.synth is not None
            ):
                engine.synth.set_voice(voice)
            monitor = self._active_monitor
            if monitor is not None and monitor.all_inputs:
                synth = monitor.synths_by_device.get(inst.midi_device.lower())
                if synth is not None:
                    synth.set_voice(voice)
        self._emit("synth_voice_changed", {"instrument": inst.full_name, "voice": voice})

    def get_voice_switch(self) -> dict | None:
        from .audio.midi_input import list_midi_devices, match_port
        from .audio.synth import DEFAULT_SYNTH_VOICE
        with self._record_lock:
            if self._active_session is not None:
                return None
            config = self.get_config()
            if self._monitor_all_inputs:
                candidates = [inst for inst in config.instruments if inst.is_midi]
            else:
                inst = config.get_instrument(config.last_selected_instrument)
                candidates = [inst] if inst is not None and inst.is_midi else []
        candidates = [inst for inst in candidates if not inst.keyboard_driver.voice_cc]
        if not candidates:
            return None
        ports = list_midi_devices()
        for inst in candidates:
            if match_port(inst.midi_device, ports) is not None:
                return {"instrument": inst.full_name, "voice": inst.synth_voice or DEFAULT_SYNTH_VOICE}
        return None

    def cycle_synth_voice(self) -> dict | None:
        if self.is_session_active():
            raise BackendError("The voice can only be changed from the Stream Deck before a session starts.")
        target = self.get_voice_switch()
        if target is None:
            return None
        voice = self._next_synth_voice(target["voice"])
        self.set_synth_voice(target["instrument"], voice)
        return {"instrument": target["instrument"], "voice": voice}

    @staticmethod
    def _next_synth_voice(voice: str) -> str:
        from .audio.synth import SYNTH_VOICES
        index = SYNTH_VOICES.index(voice) if voice in SYNTH_VOICES else -1
        return SYNTH_VOICES[(index + 1) % len(SYNTH_VOICES)]

    # --- keyboard control knobs (voice / backing pitch) ---

    def _ensure_control_listener(self) -> None:
        """Start (once) the background thread that keeps a knob-only
        MidiInput open on every plugged-in keyboard whose driver (see
        keyboard_drivers/) has a voice or backing-pitch knob — independent
        of whatever engine is open, so
        e.g. the QX25's K2 can tune the backing track during a guitar
        session, not only while the QX25 itself is being played. Only
        started by things that mean this backend really is driving the
        studio's hardware (start_monitoring/set_audio_hardware_present),
        so a Tk UI that's only a Remote client never listens."""
        if self._control_thread is not None:
            return
        self._control_thread = threading.Thread(target=self._run_control_listener, daemon=True, name="midi-knobs")
        self._control_thread.start()

    def _run_control_listener(self) -> None:
        """Every 2s: (re)subscribe to each wanted keyboard that's plugged in
        and drop any that went away or no longer have a knob configured —
        so a keyboard plugged in mid-session, or a Studio Setup change,
        is picked up without a restart."""
        from .audio.midi_input import MidiInput, MidiUnavailableError, list_midi_devices, match_port
        while True:
            try:
                config = self.get_config()
                self._control_config = config
                wanted = {
                    inst.midi_device.lower(): inst for inst in config.instruments
                    if inst.is_midi and inst.keyboard_driver.handled_ccs
                }
                ports = list_midi_devices()
                for device, midi_in in list(self._control_inputs.items()):
                    inst = wanted.get(device)
                    if inst is None or match_port(inst.midi_device, ports) is None:
                        midi_in.close()
                        del self._control_inputs[device]
                        self._voice_knob_zone.pop(device, None)
                for device, inst in wanted.items():
                    if device in self._control_inputs or match_port(inst.midi_device, ports) is None:
                        continue
                    try:
                        self._control_inputs[device] = MidiInput(
                            inst.midi_device,
                            on_control_change=lambda cc, value, device=device: self._on_control_change(
                                device, cc, value,
                            ),
                        )
                    except MidiUnavailableError:
                        pass
            except Exception as e:  # never let the listener die
                print(f"takeloom: MIDI knob listener error: {e}")
            time.sleep(2.0)

    def _on_control_change(self, device: str, cc: int, value: int) -> None:
        """A knob-listener CC (see _run_control_listener). Runs on rtmidi's
        callback thread, so only cheap, non-blocking work happens here;
        anything that takes self._record_lock or writes config goes to a
        thread of its own."""
        config = self._control_config
        if config is None:
            return
        inst = next((i for i in config.instruments if i.is_midi and i.midi_device.lower() == device), None)
        if inst is None:
            return
        driver = inst.keyboard_driver
        if driver.backing_pitch_cc and cc == driver.backing_pitch_cc:
            self.set_backing_pitch(knob_to_cents(value))
        elif driver.voice_cc and cc == driver.voice_cc:
            from .audio.synth import SYNTH_VOICES
            # The knob's travel split evenly across the voices (left half
            # piano, right half organ) — a position, not a press, so it
            # only acts when the knob actually crosses into another zone.
            zone = min(len(SYNTH_VOICES) - 1, value * len(SYNTH_VOICES) // 128)
            if self._voice_knob_zone.get(device) == zone:
                return
            self._voice_knob_zone[device] = zone
            voice = SYNTH_VOICES[zone]
            name = inst.full_name

            def apply() -> None:
                fresh = self.get_config().get_instrument(name)
                if fresh is not None and fresh.synth_voice != voice:
                    try:
                        self.set_synth_voice(name, voice)
                    except BackendError:
                        pass
            threading.Thread(target=apply, daemon=True).start()

    def set_backing_pitch(self, knob_cents: float) -> bool:
        """The keyboard's tuning knob (the QX25's K2), for a backing track
        that's a little sharp or flat. Turning it fine-tunes the session's
        MIDI instrument (audio/synth.py's set_pitch) to match the backing,
        live; the backing itself plays untouched. When the song ends —
        played out, skipped, or the session stopped — the adjustment moves
        onto the backing track instead, reversed (_commit_instrument_pitch_
        locked): from then on that backing plays retuned and the
        instrument is back at concert pitch. The MIDI log never sees any
        of this, so a take's .mid is the notes as played.

        `knob_cents` is where the knob is (knob_to_cents); the shift is
        relative to where it was at the last commit, since the knob stays
        put. Returns False, doing nothing, unless a session with a MIDI
        instrument has a song loaded. Safe on rtmidi's callback thread:
        attribute reads and the synth's own lock only."""
        from .audio.pitch_shift import MAX_PITCH_CENTS
        self._pitch_knob_last = float(knob_cents)
        session = self._active_session
        track = session.current_track if session is not None else None
        synth = getattr(session.engine, "synth", None) if session is not None else None
        if track is None or not track.backing_track or synth is None:
            return False
        cents = max(-MAX_PITCH_CENTS, min(MAX_PITCH_CENTS, knob_cents - self._pitch_knob_origin))
        synth.set_pitch(0.0 if abs(cents) < 1.0 else cents)
        shown = round(synth.pitch_cents)
        if shown != self._last_emitted_pitch:
            self._last_emitted_pitch = shown
            self._emit("backing_pitch_changed", {"cents": shown, "track_name": track.name})
        return True

    def _commit_instrument_pitch_locked(self, session: "_ActiveSession", config: StudioConfig) -> None:
        """The song is over (or being swapped out): move the instrument's
        tuning-knob adjustment (set_backing_pitch) onto the backing track,
        reversed — an instrument tuned up 20 cents to match means the
        backing is 20 cents sharp, so it's saved 20 cents lower (vault.py's
        save_backing_tuning, on top of whatever it had) and the instrument
        goes back to concert pitch. The next time this backing loads it's
        rendered retuned (Mixer.add_source's pitch_cents). Logged as
        "instrument_pitch" so processing re-renders this song's takes from
        their MIDI at concert pitch (processing/splicer.py), in tune with
        the retuned backing. Called with self._record_lock held."""
        synth = getattr(session.engine, "synth", None)
        track = session.current_track
        if synth is None or track is None or not synth.pitch_cents:
            return
        cents = synth.pitch_cents
        synth.set_pitch(0.0)
        self._pitch_knob_origin = self._pitch_knob_last
        self._last_emitted_pitch = 0
        self._log_session_event(
            "instrument_pitch", f"cents={cents:.2f}", frame=session.engine.session_frames,
            track_index=session.current_track_index, track_name=track.name,
        )
        if not track.backing_track:
            return
        from .audio.pitch_shift import MAX_PITCH_CENTS
        from .vault import load_backing_tuning, save_backing_tuning
        root = Path(config.session_vault_path)
        tuning = load_backing_tuning(root, track.backing_track) - cents
        tuning = max(-MAX_PITCH_CENTS, min(MAX_PITCH_CENTS, tuning))
        try:
            save_backing_tuning(root, track.backing_track, tuning)
        except OSError as e:
            print(f"takeloom: couldn't save backing tuning for '{track.backing_track}': {e}")
            return
        self._emit("backing_pitch_changed", {"cents": 0, "track_name": track.name})
        self._emit("recording_status", {
            "status": f"Retuned the backing track of '{track.name}' by {-cents:+.0f}¢ "
                      f"(now {tuning:+.0f}¢ overall); the keyboard is back at concert pitch.",
        })

    def benchmark_audio_modifiers(self) -> dict:
        from .audio.benchmark import run_audio_modifier_benchmark
        result = run_audio_modifier_benchmark(self.get_config())
        return {**asdict(result), "within_budget": result.within_budget}

    # --- live monitoring mode (Record page headphone mix) ---

    def get_monitoring_mode(self) -> str:
        return self._monitoring_mode

    def set_monitoring_mode(self, mode: str) -> None:
        if mode not in ("production", "recording"):
            raise BackendError(f"Unknown monitoring mode '{mode}'.")
        with self._record_lock:
            self._monitoring_mode = mode
            # The normal Record-page engine (a real take, the session engine
            # a take reuses, or the ambient monitor-only stream opened by
            # start_monitoring()) respects this live toggle — Video Check
            # and the Latency test each have their own fixed monitoring
            # behavior regardless of this setting (see
            # start_video_check/start_latency_test).
            engine, inst = self._get_active_engine_and_inst()
            if engine is not None:
                engine.set_monitor_instrument(mode == "production")
            if inst is not None:
                config = self.get_config()
                # Re-fetched by full_name rather than trusting the cached
                # inst's own instrument_volume — get_config() always hands
                # back a fresh object graph, and another client could have
                # just nudged this instrument's volume (adjust_instrument_
                # volume) since inst was captured.
                fresh_inst = config.get_instrument(inst.full_name) or inst
                input_info = config.resolve_input(fresh_inst.input_label)
                self._apply_hardware_direct_monitor(input_info, mode == "recording", fresh_inst.instrument_volume)
            elif engine is not None and self._active_monitor is not None and self._active_monitor.all_inputs:
                self._apply_hardware_direct_monitor_all(self.get_config(), mode == "recording")
            self._emit("monitoring_mode_changed", {"mode": mode})

    def _apply_hardware_direct_monitor(self, input_info, enabled: bool, instrument_volume_percent: int) -> None:
        """Best-effort: also flip the audio interface's own zero-latency
        hardware direct monitor, for interfaces this is known to work on
        (currently just the studio's Scarlett 4i4 4th Gen — see
        scarlett2_direct_monitor.py). Silently does nothing for any other
        input device; failures here (device unplugged, Focusrite Control 2
        has it open, etc.) are never surfaced — the Record page's on-screen
        reminder is the fallback either way.

        When enabling, uses `instrument_volume_percent` — the specific
        instrument's own Instrument Volume dial level (config.Instrument.
        instrument_volume; every caller already has this in scope for
        whichever instrument it's actually acting on) rather than a fixed
        unity gain, so the dial reaches "recording" monitoring mode too,
        where the instrument is heard purely through this hardware path
        — see adjust_instrument_volume.

        Every *other* configured input channel on the interface is muted
        at the same time, so once one instrument is selected nothing left
        over from the all-inputs monitor (see _apply_hardware_direct_
        monitor_all) keeps passing through. `input_info` None (a MIDI
        instrument, which has no channel of its own) mutes them all."""
        config = self.get_config()
        volumes = {
            il.channel: 0.0 for il in config.input_labels if il.device == FOCUSRITE_DEVICE_NAME
        }
        if input_info is not None and input_info.device == FOCUSRITE_DEVICE_NAME:
            volumes[input_info.channel] = (instrument_volume_percent / 100.0) if enabled else 0.0
        if not volumes:
            return
        try:
            set_channel_gains(volumes, monitor_mix_buses(config.speaker_split))
        except Exception:
            pass

    def _apply_hardware_direct_monitor_all(self, config: StudioConfig, enabled: bool) -> None:
        """_apply_hardware_direct_monitor for the all-inputs monitor: every
        configured channel on the interface open at once (each at the
        loudest Instrument Volume of any instrument assigned to it), or all
        of them muted. Same best-effort, never-surfaced failure handling."""
        volumes: dict[int, float] = {}
        for il in config.input_labels:
            if il.device != FOCUSRITE_DEVICE_NAME:
                continue
            levels = [
                inst.instrument_volume for inst in config.instruments
                if not inst.is_midi and inst.input_label == il.label
            ]
            volumes[il.channel] = (max(levels, default=100) / 100.0) if enabled else 0.0
        if not volumes:
            return
        try:
            set_channel_gains(volumes, monitor_mix_buses(config.speaker_split))
        except Exception:
            pass


    def _resolve_midi_route(self, config: StudioConfig, sd, resolve_device) -> tuple[int | None, int]:
        """Best-effort analog (input_device, input_channels) to pair with
        a MIDI-driven instrument's duplex audio stream: its captured
        audio is discarded entirely (AudioEngine ignores `indata`
        whenever its synth is set — see audio/engine.py's _callback), but
        PortAudio's combined record+playback Stream still needs *some*
        valid input device/channel count. Reuses whichever InputLabel is
        configured first — the studio's real interface, already proven
        to open elsewhere in this exact config — falling back to the
        system's own default input device if none is configured at all."""
        if config.input_labels:
            in_dev = resolve_device(sd, config.input_labels[0].device, "input")
            if in_dev is not None:
                return in_dev, 1
        return None, 1

    def _build_engine_for_instrument(
        self, config: StudioConfig, inst: Instrument, *,
        monitor_instrument: bool, instrument_volume: float | None = None,
        midi_log: "MidiEventLog | None" = None,
    ) -> tuple[object, object | None, object | None]:
        """Build (but don't start) an AudioEngine for `inst`, branching on
        whether it's MIDI-driven (see config.Instrument.is_midi) or an
        ordinary analog input — the device-resolution/validation logic
        every recording/monitoring/video-check call site used to
        duplicate inline. Returns (engine, midi_input, input_info):

        - midi_input is an already-started MidiInput feeding the engine's
          own Synth (see audio/synth.py) for a MIDI instrument, else
          None. Callers must hold onto it and .close() it whenever they
          tear the engine down — its USB MIDI port stays open,
          independent of the engine's own sd.Stream lifecycle, until
          then (mirrors how a caller already has to hold onto/close a
          VideoRecorder alongside its engine).
        - input_info is the resolved InputLabel for an analog instrument,
          or None for a MIDI one — same as config.resolve_input's own
          "not applicable" return, so a caller that only cares about the
          analog case (e.g. _apply_hardware_direct_monitor, which
          already no-ops on None) can keep branching on it exactly as
          before.

        `instrument_volume`, left at its default (None), resolves to
        `inst.instrument_volume / 100.0` — this instrument's own saved
        dial level (see that field's own comment for why it's per-
        instrument). Pass an explicit value only to override that, which
        only start_video_check does (a fixed 1.0 — Video Check has no
        Instrument Volume dial of its own to reflect).

        `midi_log`, only meaningful when `inst.is_midi`: every note/
        sustain/volume/expression event MidiInput delivers also gets
        appended there, frame-stamped against `engine.session_frames` —
        see audio/midi_log.py. Only _begin_session_locked passes one (a
        real recording is the only case that ever produces a completed
        take worth revoicing later); monitoring/video-check/latency-test
        leave it None and nothing is captured.

        Raises BackendError on any device-resolution failure (bad output
        device, bad/unavailable MIDI device, bad input channel/device for
        an analog instrument) — every existing call site already either
        wraps this kind of setup in a try/except or lets BackendError
        propagate, so this doesn't change any caller's error-handling
        shape, just where the logic that can raise it lives."""
        if instrument_volume is None:
            instrument_volume = inst.instrument_volume / 100.0
        import sounddevice as sd
        from .audio.devices import resolve_device

        out_dev = resolve_device(sd, config.output_device, "output")
        if config.output_device and out_dev is None:
            raise BackendError(f"Output device '{config.output_device}' not found.")
        out_info = sd.query_devices(out_dev, "output")

        input_info = None
        synth = None
        if inst.is_midi:
            from .audio.synth import Synth
            synth = Synth(config.sample_rate, voice=inst.synth_voice)
            in_dev, input_channels = self._resolve_midi_route(config, sd, resolve_device)
            monitor_channel = 0
        else:
            input_info = config.resolve_input(inst.input_label)
            if input_info is None:
                raise BackendError(f"Input label '{inst.input_label}' not found in config.")
            in_dev = resolve_device(sd, input_info.device, "input")
            if in_dev is None:
                raise BackendError(f"Input device '{input_info.device}' not found.")
            in_info = sd.query_devices(in_dev, "input")
            max_in = in_info["max_input_channels"]
            if input_info.channel > max_in:
                raise BackendError(
                    f"Instrument '{inst.full_name}' needs input channel {input_info.channel} "
                    f"but device only has {max_in} channels."
                )
            input_channels = max(input_info.channel, 1)
            monitor_channel = input_info.channel - 1

        from .audio.engine import AudioEngine
        engine = AudioEngine(
            sample_rate=config.sample_rate, buffer_size=config.buffer_size,
            input_device=in_dev, output_device=out_dev,
            input_channels=input_channels, **_output_layout(config, out_info),
            monitor_channel=monitor_channel,
            compressor_settings=config.compressor_for_label(inst.label),
            monitor_instrument=monitor_instrument, instrument_volume=instrument_volume,
            synth=synth,
        )

        midi_input = None
        if inst.is_midi:
            from .audio.midi_input import MidiInput, MidiUnavailableError

            # Built after `engine` exists (unlike everything else above,
            # which only has to precede it) specifically so these closures
            # can read engine.session_frames — the same frame counter
            # process_session's audio splicing keys off of, so a take's
            # sliced-out .mid (see audio/midi_log.py) lines up with its
            # .flac exactly. Each still forwards to the Synth exactly as
            # before; midi_log is only ever an additional tap, never a
            # substitute.
            def on_note_on(note: int, velocity: int) -> None:
                if midi_log is not None:
                    midi_log.append(engine.session_frames, "note_on", note=note, velocity=velocity)
                synth.note_on(note, velocity)

            def on_note_off(note: int) -> None:
                if midi_log is not None:
                    midi_log.append(engine.session_frames, "note_off", note=note)
                synth.note_off(note)

            def on_sustain(down: bool) -> None:
                if midi_log is not None:
                    midi_log.append(engine.session_frames, "sustain", down=down)
                synth.set_sustain(down)

            def on_volume(value: int) -> None:
                if midi_log is not None:
                    midi_log.append(engine.session_frames, "volume", value=value)
                synth.set_channel_volume(value)

            def on_expression(value: int) -> None:
                if midi_log is not None:
                    midi_log.append(engine.session_frames, "expression", value=value)
                synth.set_expression(value)

            try:
                midi_input = MidiInput(
                    inst.midi_device, on_note_on=on_note_on, on_note_off=on_note_off,
                    on_sustain=on_sustain, on_volume=on_volume,
                    on_expression=on_expression, volume_cc=inst.keyboard_driver.volume_cc,
                    ignore_ccs=inst.keyboard_driver.handled_ccs,
                )
            except MidiUnavailableError as e:
                raise BackendError(str(e)) from e
            midi_input.start()

        return engine, midi_input, input_info

    def _build_all_inputs_engine(self, config: StudioConfig) -> tuple[object, list, dict]:
        """Build (but don't start) the all-inputs monitor engine: every
        configured input channel on one device (the first input label's
        that resolves — channels on any other device are left out, since
        one duplex stream can only read one input device) summed together,
        plus a Synth for every MIDI keyboard that's connected right now,
        each fed by its own already-open MidiInput. Returns (engine,
        midi_inputs, synths_by_device); the caller owns closing
        midi_inputs.

        Nothing here is recorded or classified — it only exists so every
        input is audible until auto-detect picks one (see
        _monitor_all_inputs). Raises BackendError if the output device
        can't be resolved or there's nothing at all to monitor."""
        import sounddevice as sd
        from .audio.devices import resolve_device
        from .audio.midi_input import MidiInput
        from .audio.synth import Synth

        out_dev = resolve_device(sd, config.output_device, "output")
        if config.output_device and out_dev is None:
            raise BackendError(f"Output device '{config.output_device}' not found.")
        out_info = sd.query_devices(out_dev, "output")

        in_dev = None
        max_in = 0
        channels: list[int] = []
        for il in config.input_labels:
            dev = resolve_device(sd, il.device, "input")
            if dev is None:
                continue
            if in_dev is None:
                in_dev = dev
                max_in = sd.query_devices(dev, "input")["max_input_channels"]
            if dev != in_dev or not 1 <= il.channel <= max_in:
                continue
            if il.channel - 1 not in channels:
                channels.append(il.channel - 1)

        synths = []
        synths_by_device: dict = {}
        midi_inputs = []
        seen_devices: set[str] = set()
        for inst in config.instruments:
            if not inst.is_midi or inst.midi_device.lower() in seen_devices:
                continue
            seen_devices.add(inst.midi_device.lower())
            synth = Synth(config.sample_rate, voice=inst.synth_voice)
            try:
                midi_in = MidiInput(
                    inst.midi_device, on_note_on=synth.note_on, on_note_off=synth.note_off,
                    on_sustain=synth.set_sustain, on_volume=synth.set_channel_volume,
                    on_expression=synth.set_expression, volume_cc=inst.keyboard_driver.volume_cc,
                    ignore_ccs=inst.keyboard_driver.handled_ccs,
                )
            except Exception:
                continue  # not plugged in right now — monitor everything else
            synths.append(synth)
            synths_by_device[inst.midi_device.lower()] = synth
            midi_inputs.append(midi_in)

        if not channels and not synths:
            raise BackendError("No inputs available to monitor right now.")
        if in_dev is None:
            in_dev, _ = self._resolve_midi_route(config, sd, resolve_device)

        from .audio.engine import AudioEngine
        try:
            engine = AudioEngine(
                sample_rate=config.sample_rate, buffer_size=config.buffer_size,
                input_device=in_dev, output_device=out_dev,
                input_channels=(max(channels) + 1) if channels else 1,
                **_output_layout(config, out_info),
                monitor_instrument=self._monitoring_mode == "production",
                monitor_channels=channels, extra_synths=synths,
            )
        except Exception:
            for m in midi_inputs:
                m.close()
            raise
        return engine, midi_inputs, synths_by_device

    def monitoring_description(self) -> str:
        """What ambient monitoring is listening to right now, for the
        server's console log (see rig_watcher.py) — "" if nothing's open."""
        with self._record_lock:
            monitor = self._active_monitor
            if monitor is None:
                return ""
            if monitor.all_inputs:
                names = [il.label for il in self.get_config().input_labels]
                names += [m.device_name for m in monitor.midi_inputs]
                return f"all inputs ({', '.join(names)})" if names else "all inputs"
            return f"'{monitor.inst.full_name}'"

    def start_monitoring(self) -> bool:
        """Best-effort: open a live, listen-only audio stream for
        config.last_selected_instrument, with nothing recorded to disk —
        so the operator can hear themselves in whatever monitoring mode is
        selected the moment the app/server starts, rather than only once a
        take begins (see set_monitoring_mode/adjust_instrument_volume,
        which both now reach this stream too via
        _get_active_engine_and_inst()).

        A no-op, not an error, if there's no instrument selected yet,
        another engine already holds the hardware, or the device can't be
        opened for any reason — this is a nice-to-have layered on top of
        start_recording()/begin_session()/start_video_check()/
        start_latency_test(), which each call _close_active_monitor() first
        to take the hardware for themselves. Returns whether a monitor
        stream actually opened."""
        self._ensure_control_listener()
        with self._record_lock:
            return self._start_monitoring_locked()

    def _start_monitoring_locked(self) -> bool:
        """start_monitoring()'s body, for callers that already hold
        self._record_lock (the teardown of any other engine, so ambient
        monitoring resumes right after)."""
        if (
            self._audio_hardware_absent
            or self._active_latency_test is not None
            or self._active_video_check is not None
            or self._active_session is not None
            or self._active_instrument_test is not None
            or self._active_detect_all is not None
            or self._active_auto_detect is not None
            or self._active_monitor is not None
        ):
            return False
        config = self.get_config()
        if self._monitor_all_inputs:
            midi_inputs: list = []
            try:
                engine, midi_inputs, synths_by_device = self._build_all_inputs_engine(config)
                engine.start()
            except Exception:
                for m in midi_inputs:
                    m.close()
                return False
            self._apply_hardware_direct_monitor_all(config, self._monitoring_mode == "recording")
            self._active_monitor = _ActiveMonitor(
                engine=engine, inst=None, all_inputs=True, midi_inputs=midi_inputs,
                synths_by_device=synths_by_device,
            )
            return True
        inst = config.get_instrument(config.last_selected_instrument)
        if inst is None:
            return False
        midi_input = None
        try:
            engine, midi_input, input_info = self._build_engine_for_instrument(
                config, inst, monitor_instrument=self._monitoring_mode == "production",
            )
            engine.start()
        except Exception:
            if midi_input is not None:
                midi_input.close()
            return False
        self._apply_hardware_direct_monitor(input_info, self._monitoring_mode == "recording", inst.instrument_volume)
        self._active_monitor = _ActiveMonitor(engine=engine, inst=inst, midi_input=midi_input)
        return True

    def _close_active_monitor(self) -> None:
        """Release start_monitoring()'s ambient stream so something else can
        open the hardware exclusively. Called with self._record_lock already
        held, same as _apply_hardware_direct_monitor."""
        self._stop_sound_check()
        if self._active_monitor is not None:
            self._active_monitor.engine.stop()
            if self._active_monitor.midi_input is not None:
                self._active_monitor.midi_input.close()
            for midi_in in self._active_monitor.midi_inputs:
                midi_in.close()
            self._active_monitor = None

    def set_audio_hardware_present(self, present: bool) -> bool:
        """The always-running `takeloom server`'s hardware watcher (see
        rig_watcher.py) saw the configured audio interface get powered on
        (`present`) or off. Returns whether ambient monitoring is open
        afterwards.

        Off: end whatever's using the hardware — a still-open session is
        ended normally (stop_recording(), so everything captured up to that
        point is kept and post-processed), an in-progress auto-detect scan
        is cancelled, and the ambient monitor stream is closed — and stop
        any of their teardowns from reopening monitoring on the vanished
        device.

        On: re-initialize PortAudio so it can see the device at all (it
        snapshots its device list at initialization — see refresh_devices),
        then open ambient monitoring, which also sets the Scarlett's
        hardware direct monitor (see _apply_hardware_direct_monitor). The
        re-init is skipped if any stream is somehow still open, since
        terminating PortAudio under an open stream isn't safe."""
        self._ensure_control_listener()
        if not present:
            self._audio_hardware_absent = True
            self.stop_auto_detect_instrument()
            self.stop_recording()
            with self._record_lock:
                self._close_active_monitor()
            return False
        with self._record_lock:
            self._audio_hardware_absent = False
            # Freshly powered on: nothing's been identified for this sitting
            # yet, so start out hearing every input — see _monitor_all_inputs.
            self._monitor_all_inputs = True
            busy = any(a is not None for a in (
                self._active_latency_test, self._active_video_check, self._active_session,
                self._active_instrument_test, self._active_detect_all, self._active_auto_detect,
                self._active_monitor,
            ))
            if not busy:
                try:
                    import sounddevice as sd
                    sd._terminate()
                    sd._initialize()
                except Exception:
                    pass
            self._start_monitoring_locked()
            monitoring = self._active_monitor is not None
        self._preview.restart()
        return monitoring

    def stop_monitoring(self) -> None:
        """Close start_monitoring()'s ambient stream, if open — e.g. when
        the UI switches to a remote backend, so this machine stops holding
        its own audio/MIDI hardware for no reason."""
        with self._record_lock:
            self._close_active_monitor()

    def restart_monitoring(self) -> bool:
        with self._record_lock:
            config = self.get_config()
            monitor = self._active_monitor
            if monitor is not None:
                if monitor.all_inputs and self._monitor_all_inputs:
                    return True  # already monitoring the right thing
                if (
                    not monitor.all_inputs and not self._monitor_all_inputs
                    and monitor.inst.full_name.lower() == (config.last_selected_instrument or "").lower()
                ):
                    return True  # already monitoring the right thing
                self._close_active_monitor()
            return self._start_monitoring_locked()

    def start_recording(self, req: StartRecordingRequest) -> None:
        with self._record_lock:
            if (
                self._active_latency_test is not None or self._active_video_check is not None
                or self._active_instrument_test is not None or self._active_detect_all is not None
                or self._active_auto_detect is not None
            ):
                raise BackendError("Another recording is already in progress.")

            config = self.get_config()
            inst = config.get_instrument(req.instrument_name)
            if inst is None:
                raise BackendError(f"Instrument '{req.instrument_name}' not found.")

            session = self._active_session
            if session is not None and (
                session.project.name != req.project_name or session.inst.full_name.lower() != inst.full_name.lower()
            ):
                raise BackendError(
                    f"A session is active for '{session.inst.full_name}' in '{session.project.name}' — "
                    "end it before recording a different project/instrument."
                )

            opened_here = False
            if session is None:
                self._cancel_session_open.clear()
                self._session_opening = True
                try:
                    self._begin_session_locked(req.project_name, req.instrument_name)
                except BackendError as e:
                    self._session_opening = False
                    self._start_monitoring_locked()  # torn down for the session that didn't open
                    if isinstance(e, SessionOpenCancelled):
                        self._emit("recording_status", {"phase": "idle", "status": str(e), "track_name": None})
                    raise
                session = self._active_session
                opened_here = True

            try:
                if opened_here:
                    self._session_opening = False
                    # Stop pressed in the moment the session finished opening.
                    self._check_open_cancelled()
                project = session.project
                if opened_here and req.project_name == SESSION_SETLIST:
                    # Up next was only filled just now: from the top, past
                    # any song whose backing can't be had (_advance_locked).
                    session.current_track_index = None
                    track = self._advance_locked(session, announce_done=False)
                    if track is None:
                        raise BackendError("None of the songs in Up next could be loaded (see the messages above).")
                else:
                    index = req.track_index
                    if not (0 <= index < len(project.setlist.tracks)):
                        raise BackendError("Invalid track selection.")
                    track = self._resolve_filter_slot_for_session(
                        session, config, project.setlist.tracks[index], index)
                    if session.playing and session.current_track is not None:
                        # Loading a different track over a playing one abandons
                        # that play-through — same as Next, minus the auto-pick.
                        self._log_session_event(
                            "track_skipped", frame=session.engine.session_frames,
                            track_index=session.current_track_index, track_name=session.current_track.name,
                        )
                    self._load_track_locked(session, track, index, config)
            except BackendError:
                if opened_here:
                    self._abort_empty_session_locked(session)
                raise

            self._emit("recording_status", {
                "phase": "waiting",
                "status": f"Loaded '{track.name}' — press Record to start",
                "track_name": track.name,
            })

    def _load_track_locked(
        self, session: "_ActiveSession", track: TrackEntry, index: int, config: StudioConfig,
    ) -> None:
        """Swap `track` into the session engine's mixer, cued at 0:00 and
        not playing — downloading its backing first if needed. Called with
        self._record_lock held; emits no phase event (callers word their
        own)."""
        project = session.project
        backing_path = project.backing_tracks_dir / track.backing_track
        if not track.backing_track or not backing_path.exists():
            # Never downloaded mid-session: the session is recording, and
            # nobody wants footage of a download. Everything a session
            # plays is fetched as it opens (_prefetch_setlist_locked);
            # what that couldn't get is skipped.
            raise BackendError("its backing track wasn't downloaded as the session opened")

        engine = session.engine
        engine.mixer.set_playing(False)
        session.playing = False
        self._commit_instrument_pitch_locked(session, config)
        engine.mixer.clear()

        # The remembered mixer level (this run's, or carried over from the
        # last time anything was recorded) always wins over the track's own
        # saved default — otherwise an untouched track loads at whatever
        # volume it last happened to be saved at, which can be jarringly loud.
        track.volume = self._backing_volume
        track.takes_volume = self._takes_volume

        # Non-destructive "edit backing track" trim (edit_backing_track) —
        # a virtual playback window applied here (never to the files
        # themselves) to both the backing track and every already-
        # recorded take layered in below, so a new take recorded this
        # session is already exactly this length with nothing further to
        # do, while an existing take recorded before the trim was set
        # stays in sync with the now-"shorter" backing track instead of
        # replaying its own copy of the trimmed-off intro/outro.
        session.backing_trims[track.name] = track.trim_start_seconds

        for spec in self._track_mix_specs(project, session.inst, track, config):
            engine.mixer.add_prepared(self._prepared_source(session, spec, config))
            if spec.name == "backing":
                self._last_emitted_pitch = None
        engine.mixer.reset()
        session.current_track = track
        session.current_track_index = index
        self._log_session_event(
            "track_loaded", frame=engine.session_frames, track_index=index, track_name=track.name,
        )
        # One click as each song is cued and one as it ends (song_end),
        # through the speakers only: every take is bracketed by two, which
        # processing/click_timing.py compares to tell whether its input
        # stayed in time.
        engine.request_sync_click()

    @staticmethod
    def _prepared_source(session: "_ActiveSession", spec: "_MixSpec", config: StudioConfig):
        """`spec`'s audio for the mixer: the copy prepared at session open
        if there is one (instant: the arrays are shared, only the volume is
        this load's), otherwise loaded and processed now — only for what
        session open couldn't know about (a redraw, a backing retuned
        during this session), and logged as such."""
        from .audio.mixer import MixSource
        ready = session.prepared_audio.get(spec.key())
        if ready is not None:
            return MixSource(name=spec.name, data=ready.data, volume=spec.volume,
                             original_data=ready.original_data)
        print(f"takeloom: {spec.name} ({spec.path.name}) wasn't prepared at session open — "
              f"processing it now, mid-session.")
        return spec.prepare(config.sample_rate)

    def _prepare_session_audio_locked(
        self, project: Project, inst: Instrument, config: StudioConfig, tracks: list[TrackEntry],
    ) -> dict:
        """Decode and process every source of every song in `tracks` (the
        backing with its tuning, each other instrument's take with its
        compressor, the trims), before the session's audio starts — so a
        song change mid-session does no audio work at all (_prepared_
        source). Several at once: ffmpeg decodes and the compressor's
        worker processes run in parallel. Kept in memory, in setlist
        order, up to PREPARED_AUDIO_RAM_FRACTION of the machine's RAM;
        past that, the rest are loaded when reached (and said so here).
        Returns {_MixSpec.key(): MixSource}. Called with self._record_lock
        held."""
        import os
        from concurrent.futures import ThreadPoolExecutor
        specs: dict[tuple, _MixSpec] = {}
        for track in tracks:
            try:
                for spec in self._track_mix_specs(project, inst, track, config):
                    specs.setdefault(spec.key(), spec)
            except Exception as e:  # noqa: BLE001 — that song just loads when reached
                print(f"takeloom: couldn't list the audio for '{track.name}': {type(e).__name__}: {e}")
        if not specs:
            return {}
        try:
            budget = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") * PREPARED_AUDIO_RAM_FRACTION
        except (ValueError, OSError, AttributeError):
            budget = 4 * 1024 ** 3
        self._emit("recording_status", {
            "status": f"Preparing session — processing the audio of {len(tracks)} song(s) up front…",
        })
        started = time.monotonic()
        prepared: dict = {}
        used = 0
        skipped = 0
        from .audio.filters import release_offline_workers
        total = len(specs)
        with ThreadPoolExecutor(max_workers=max(2, os.cpu_count() or 2)) as pool:
            futures = [(key, pool.submit(spec.prepare, config.sample_rate)) for key, spec in specs.items()]
            n = 0
            while futures:
                if self._cancel_session_open.is_set():
                    for _, rest in futures:
                        rest.cancel()
                    break  # _begin_session_locked's next check gives up
                key, future = futures.pop(0)  # popped, so a result is only held while it's kept
                n += 1
                try:
                    source = future.result()
                except Exception as e:  # noqa: BLE001 — it fails again, loudly, when reached
                    print(f"takeloom: couldn't prepare {specs[key].path.name}: {type(e).__name__}: {e}")
                    continue
                data, original = source.data, source.original_data
                size = original.nbytes + (0 if data is original or data.base is original else data.nbytes)
                if used + size > budget:
                    # Setlist order: the rest are later songs, loaded when reached.
                    skipped += 1 + len(futures)
                    for _, rest in futures:
                        rest.cancel()
                    futures = []
                    break
                used += size
                prepared[key] = source
                self._emit("recording_status", {
                    "status": f"Preparing session — processed {n}/{total}: {specs[key].path.name}",
                })
        release_offline_workers()
        took = time.monotonic() - started
        if skipped:
            self._emit("recording_status", {
                "status": f"Session audio prepared ({used / 1024 ** 3:.1f} GB, {took:.0f}s) — {skipped} "
                          f"source(s) didn't fit in memory and will load when their song comes up.",
            })
        else:
            self._emit("recording_status", {
                "status": f"Session ready — every song's audio is prepared ({used / 1024 ** 3:.1f} GB, {took:.0f}s).",
            })
        return prepared

    @staticmethod
    def _track_mix_specs(project: Project, inst: Instrument, track: TrackEntry,
                         config: StudioConfig) -> list["_MixSpec"]:
        """What `track` plays in a session of `inst`: its backing and every
        other instrument's take, each with its trims and processing — not
        loaded. _load_track_locked loads them; _prepare_session_audio_locked
        prepares them all at session open."""
        backing_path = project.backing_tracks_dir / track.backing_track
        song_trim_start = round(track.trim_start_seconds * config.sample_rate)
        song_trim_end = round(track.trim_end_seconds * config.sample_rate)
        specs: list[_MixSpec] = []
        if backing_path.exists():
            # This recording's own pitch correction, if it's ever been
            # tuned (set_backing_pitch) — so it loads already in tune.
            from .vault import load_backing_tuning
            specs.append(_MixSpec(
                "backing", backing_path, volume=track.volume / 100.0,
                trim_frames=song_trim_start, trim_end_frames=song_trim_end,
                pitch_cents=load_backing_tuning(Path(config.session_vault_path), track.backing_track),
            ))

        # For an inspiration-sourced track, an *other* project could have
        # recorded a take on this exact song too — merged in from the
        # shared vault-wide index (vault.py), not just this project's own
        # preferred_takes, so layering finds it regardless of which
        # project originally recorded it. This project's own record wins
        # on conflict (same instrument in both) since it's the more
        # specific/authoritative one for what's actually loaded here.
        other_takes = dict(track.preferred_takes)
        if track.inspiration_track_id:
            from .vault import get_inspiration_entry, vault_root
            shared = get_inspiration_entry(vault_root(config), track.inspiration_track_id)
            if shared is not None:
                for inst_name, take_info in shared.preferred_takes.items():
                    other_takes.setdefault(inst_name, take_info)

        from .take_alignment import take_offset_frames
        from .audio.synth import DEFAULT_SYNTH_VOICE, SYNTH_VOICES
        # A MIDI take is filed under its synth voice ("piano"/"organ"),
        # not the instrument's "midi-keyboard" label — see
        # _log_session_event's synth_voice and splicer.py — so a MIDI
        # session's *own* key here is the voice it's about to record with.
        own_key = (
            (inst.synth_voice or DEFAULT_SYNTH_VOICE) if inst.is_midi
            else inst.label
        )
        for other_inst, take_info in other_takes.items():
            if other_inst.lower() in (inst.label.lower(), own_key.lower()):
                continue
            if other_inst not in INSTRUMENT_LABELS and other_inst not in SYNTH_VOICES:
                # A stale/orphaned key — e.g. a bare "bass"/"acoustic"/
                # "electric" from before instrument labels were
                # standardized to the current vocabulary (see
                # config.INSTRUMENT_LABELS), rather than "electric-bass"/
                # "acoustic-guitar"/"electric-guitar" etc. Not a real
                # label any instrument could ever actually be assigned,
                # so it can't legitimately be "some other instrument's
                # take" layering in here — skip it rather than silently
                # mixing in audio filed under a name that was never a
                # real instrument in the first place.
                continue
            take_path = project.completed_takes_dir / take_info.filename
            if take_path.exists():
                effective_vol = take_info.volume * (track.takes_volume / 100.0)
                specs.append(_MixSpec(
                    f"take:{other_inst}", take_path, volume=effective_vol,
                    trim_frames=take_offset_frames(take_info, song_trim_start, config.sample_rate),
                    trim_end_frames=song_trim_end,
                    compressor_settings=config.compressor_for_label(other_inst),
                ))

        return specs

    def _resolve_filter_slot(
        self, config: StudioConfig, track: TrackEntry, instrument_name: str,
        exclude_ids: set | None = None,
    ) -> TrackEntry:
        """Resolve `track` for `instrument_name` to record. An ordinary
        track passes through unchanged; a song set slot draws one song from
        its list uniformly at random (see _pick_filter_match). Either way,
        the setlist itself never gains a new entry here — see TrackEntry's
        docstring and _resolve_filter_slot_for_session's caching wrapper,
        which is what actually gets called during a session; this is the
        pure "pick one" step, split out for testability.

        `exclude_ids` (redraw_current_track's and a depth > 1 slot's use)
        leaves specific inspiration_track_ids out of consideration — so
        "give me a different one" doesn't just hand back what's already
        loaded or already played — falling back to allowing them anyway if
        excluding them would leave no candidates at all (a set of only one
        song shouldn't error out just because that one song is the one
        being redrawn away from)."""
        if not track.is_inspiration_filter:
            return track
        from .inspiration import build_inspiration_track_entry
        matches = list(track.song_set)
        if not matches:
            raise BackendError(f"The song set '{track.name}' has no songs in it.")

        from .vault import load_inspiration_index, vault_root
        index = load_inspiration_index(vault_root(config))
        chosen = self._pick_filter_match(matches, exclude_ids=exclude_ids)
        entry = build_inspiration_track_entry(chosen)

        # build_inspiration_track_entry only knows the raw inspiration-
        # server record — if this same song already has a shared-index
        # entry (e.g. some other instrument/project already recorded it,
        # or it's been through edit_backing_track), carry its trim over
        # too, so a song set slot redrawing a previously-trimmed song keeps
        # getting the trimmed version rather than silently reverting to
        # the untrimmed original the moment it's drawn fresh.
        shared = index.get(str(chosen.get("id")))
        if shared is not None and (shared.trim_start_seconds or shared.trim_end_seconds):
            entry.trim_start_seconds = shared.trim_start_seconds
            entry.trim_end_seconds = shared.trim_end_seconds
            entry.duration_seconds = max(
                0.0, entry.duration_seconds - shared.trim_start_seconds - shared.trim_end_seconds,
            )
        return entry

    @staticmethod
    def _pick_filter_match(matches: list[dict], exclude_ids: set | None = None) -> dict:
        """The actual "which song" choice within a song set's `matches` —
        uniformly random, regardless of which songs other instruments
        already have takes on. Shared by _resolve_filter_slot and
        get_filter_slot_previews."""
        exclude_ids = exclude_ids or set()
        candidates = [m for m in matches if m.get("id") not in exclude_ids] or matches
        return random.choice(candidates)

    def _resolve_filter_slot_for_session(
        self, session: "_ActiveSession", config: StudioConfig, track: TrackEntry, index: int,
    ) -> TrackEntry:
        """_resolve_filter_slot(), cached for the rest of `session` — a
        song set slot revisited later in the same session (e.g. a manual
        reselect) gets the same resolved track back rather than a fresh
        random draw each time. Also marks the song set slot's own `index` as
        completed for this session (session.completed_track_indices) the
        moment it's drawn, regardless of whether the resulting take itself
        later succeeds — otherwise _advance_locked would keep re-offering
        the same song set slot indefinitely within one session, since the
        slot's own preferred_takes never actually gets a take (the take
        belongs to whatever song got drawn — recorded into the shared
        vault-wide index instead, see vault.record_inspiration_take).
        A non-filter track passes through unchanged (and isn't cached —
        nothing to cache).

        The draw itself may already be cached — either from an earlier
        visit to this slot this session, or pre-warmed at session open by
        _prefetch_setlist_locked (which resolves every slot up front so no
        draw ever has to hit the inspiration server mid-take).
        Either way, `index` is marked completed here, on the cache-hit
        path too: prefetch deliberately doesn't touch completed_track_
        indices (that would make _advance_locked skip every slot before
        the session even starts), so this is the one place a slot counts
        as drawn-for-real."""
        if not track.is_inspiration_filter:
            return track
        resolved = session.resolved_filter_picks.get(index)
        if resolved is None:
            # This queries the inspiration server (up to a 15s timeout) —
            # say so, so a Stream Deck / headless operator isn't left
            # watching an unchanged screen wondering whether the press
            # registered. (With prefetch working, only reached if the
            # up-front resolve for this slot had failed.)
            self._emit("recording_status", {"status": f"Finding a track for the '{track.name}' filter…"})
            resolved = self._resolve_filter_slot(config, track, session.inst.full_name)
            session.resolved_filter_picks[index] = resolved
        session.completed_track_indices.add(index)
        session.filter_slot_served.setdefault(index, 1)
        return resolved

    def _draw_downloaded(
        self, session: "_ActiveSession", config: StudioConfig, slot: TrackEntry, exclude_ids: set,
    ) -> TrackEntry | None:
        """A draw from song set `slot` mid-session: only a song whose backing
        is already on disk (nothing's downloaded mid-session — see
        _load_track_locked), none of `exclude_ids`; None if there's none."""
        exclude = set(exclude_ids)
        while True:
            try:
                entry = self._resolve_filter_slot(config, slot, session.inst.full_name, exclude_ids=exclude)
            except BackendError:
                return None
            if entry.inspiration_track_id in exclude:
                return None  # (only when there was nothing else left)
            if entry.backing_track and (session.project.backing_tracks_dir / entry.backing_track).exists():
                return entry
            exclude.add(entry.inspiration_track_id)

    @staticmethod
    def _drawn_filter_ids(session: "_ActiveSession", index: int) -> set:
        """Every inspiration_track_id song set slot `index` has drawn this
        session — played, redrawn away from, currently loaded, or still
        queued — so a further draw from it picks a song not yet heard."""
        entries = [
            *session.replaced_filter_picks.get(index, []),
            *([session.resolved_filter_picks[index]] if index in session.resolved_filter_picks else []),
            *session.queued_filter_picks.get(index, []),
        ]
        ids = {e.inspiration_track_id for e in entries}
        if session.shuffle_minutes:
            # Shuffled, no song comes up twice, whichever slot drew it.
            ids |= LocalBackend._shuffle_taken(session)[0]
        return ids

    def _next_filter_draw_locked(self, session: "_ActiveSession", config: StudioConfig) -> TrackEntry | None:
        """For a song set slot with depth > 1 (TrackEntry.depth) that's
        currently loaded: the next song from the same set to play instead
        of moving on down the setlist, or None once the slot is exhausted
        (depth songs served, or every song in the set already drawn this
        session) or the current track isn't a song set slot. Takes the
        next pre-drawn pick from _prefetch_setlist_locked's queue,
        falling back to a fresh draw only if prefetch couldn't supply one.
        The previous draw moves to replaced_filter_picks, so a take on it
        still files under its own song — the same bookkeeping a redraw
        uses (see _save_session_log's filter_slot_draw_history). Called
        with self._record_lock held."""
        index = session.current_track_index
        if index is None or not (0 <= index < len(session.project.setlist.tracks)):
            return None
        slot = session.project.setlist.tracks[index]
        if not slot.is_inspiration_filter or index not in session.resolved_filter_picks:
            return None
        if session.shuffle_minutes and index >= session.shuffle_from:
            return None  # its depth is already in the shuffle's plan (_shuffle_plan)
        served = session.filter_slot_served.get(index, 1)
        if served >= slot.depth:
            return None
        queue = session.queued_filter_picks.get(index) or []
        if queue:
            nxt = queue.pop(0)
        else:
            drawn = self._drawn_filter_ids(session, index)
            if all(m.get("id") in drawn for m in slot.song_set):
                return None  # every song in the set has had its turn
            nxt = self._draw_downloaded(session, config, slot, drawn)
            if nxt is None:
                return None
        session.replaced_filter_picks.setdefault(index, []).append(session.resolved_filter_picks[index])
        session.resolved_filter_picks[index] = nxt
        session.filter_slot_served[index] = served + 1
        return nxt

    @staticmethod
    def _shuffle_taken(session: "_ActiveSession") -> tuple[set, set]:
        """What a shuffled `session` has already played, has loaded or has
        still to play: (every inspiration_track_id, every setlist index of a
        song — not a song set — in the shuffled part), so nothing is drawn
        for it twice."""
        tracks = session.project.setlist.tracks
        picks = [*session.resolved_filter_picks.values(),
                 *(e for drawn in session.replaced_filter_picks.values() for e in drawn),
                 *(e for queued in session.queued_filter_picks.values() for e in queued),
                 *(e for _, e in session.shuffle_plan)]
        ids = {e.inspiration_track_id for e in picks}
        indices = {i for i, _ in session.shuffle_plan}
        for i in session.completed_track_indices:
            if 0 <= i < len(tracks):
                ids.add(tracks[i].inspiration_track_id)
                indices.add(i)
        if session.current_track is not None:
            ids.add(session.current_track.inspiration_track_id)
        if session.current_track_index is not None:
            indices.add(session.current_track_index)
        ids |= {t.inspiration_track_id for t in tracks[:session.shuffle_from]}
        ids.discard(0)
        return ids, {i for i in indices if i >= session.shuffle_from and not tracks[i].is_inspiration_filter}

    def _shuffle_plan(
        self, config: StudioConfig, tracks: list[TrackEntry], shuffle_from: int, instrument_name: str,
        seconds: float, taken_ids: set, taken_indices: set,
    ) -> list[tuple[int, TrackEntry]]:
        """A random order for tracks[shuffle_from:] lasting `seconds`, or
        until there's nothing left: [(setlist index, the song it plays)].
        Each turn picks, at random, one of the songs not played yet or one
        of the song sets with songs not drawn yet — a set comes up again
        and again, a different song each time (TrackEntry.depth of them in
        a row), and no song is played twice, a set's draw or not (by
        inspiration_track_id). `taken_ids`/`taken_indices` (_shuffle_taken)
        are what's played already; both are added to."""
        plan: list[tuple[int, TrackEntry]] = []
        total = 0.0
        while total < seconds:
            candidates = []
            for i in range(shuffle_from, len(tracks)):
                slot = tracks[i]
                if slot.is_inspiration_filter:
                    if any(m.get("id") not in taken_ids for m in slot.song_set):
                        candidates.append(i)
                elif i not in taken_indices and not (
                        slot.inspiration_track_id and slot.inspiration_track_id in taken_ids):
                    candidates.append(i)
            if not candidates:
                break
            i = random.choice(candidates)
            slot = tracks[i]
            if not slot.is_inspiration_filter:
                taken_indices.add(i)
                if slot.inspiration_track_id:
                    taken_ids.add(slot.inspiration_track_id)
                plan.append((i, slot))
                total += slot.duration_seconds or SHUFFLE_UNKNOWN_SONG_SECONDS
                continue
            left = {m.get("id") for m in slot.song_set} - taken_ids
            for _ in range(min(max(1, slot.depth), len(left))):
                try:
                    entry = self._resolve_filter_slot(config, slot, instrument_name, exclude_ids=taken_ids)
                except BackendError:
                    break
                if entry.inspiration_track_id in taken_ids:
                    break  # (only when there was nothing else left)
                taken_ids.add(entry.inspiration_track_id)
                plan.append((i, entry))
                total += entry.duration_seconds or SHUFFLE_UNKNOWN_SONG_SECONDS
        return plan

    def _prefetch_setlist_locked(
        self, project: Project, inst: Instrument, config: StudioConfig,
    ) -> tuple[dict[int, TrackEntry], dict[int, list[TrackEntry]], list[tuple[int, TrackEntry]]]:
        """Do all the network/heavy-disk work for a session's whole setlist
        up front, at session open — *before* the audio/camera capture is
        even started — so advancing between takes never has to do any of it
        while capture is live (that was audible as choppy monitoring, and
        also front-loaded dead air into a streamed/recorded session):

        - resolve every song set slot now (one draw each — or, for a slot
          with depth > 1, up to `depth` different songs, the rest queued
          for _next_filter_draw_locked), and
        - download every not-yet-local backing track now, so no mid-session
          multi-MB download + FLAC/opus write.

        Every slot/track is touched — a song that already has a take
        still comes up in the session for another one. Best-effort per track: a slot that can't be resolved, or a
        download that fails, is reported and skipped — it just isn't in the
        returned dict / stays absent on disk, and surfaces its error again
        (loudly, via _resolve_filter_slot_for_session / _load_track_locked)
        if and when that track is actually reached, exactly as before, just
        not mid-take.

        A shuffled setlist (Setlist.shuffle_minutes) has its shuffled part
        drawn here instead, as the order it plays in (_shuffle_plan), for
        SHUFFLE_PREFETCH_MARGIN times its minutes, and all of that fetched.

        Returns ({setlist index -> resolved TrackEntry} for the song set
        slots it managed to resolve, to seed _ActiveSession.resolved_filter_
        picks so _resolve_filter_slot_for_session finds them already drawn;
        {setlist index -> further queued draws} to seed queued_filter_picks;
        the shuffle's plan, [] when the setlist plays in order).
        Called with self._record_lock held."""
        from .inspiration import InspirationError, download_inspiration_track
        setlist = project.setlist
        shuffle_from = min(setlist.shuffle_from, len(setlist.tracks)) if setlist.shuffle_minutes else len(setlist.tracks)
        pending = list(enumerate(setlist.tracks[:shuffle_from]))
        resolved_picks: dict[int, TrackEntry] = {}
        queued_picks: dict[int, list[TrackEntry]] = {}
        plan: list[tuple[int, TrackEntry]] = []
        if setlist.shuffle_minutes:
            self._emit("recording_status", {
                "status": f"Preparing session — shuffling the setlist for {setlist.shuffle_minutes} minutes…",
            })
            plan = self._shuffle_plan(
                config, setlist.tracks, shuffle_from, inst.full_name,
                setlist.shuffle_minutes * 60 * SHUFFLE_PREFETCH_MARGIN,
                {t.inspiration_track_id for t in setlist.tracks[:shuffle_from] if t.inspiration_track_id}, set(),
            )
            if not plan and setlist.tracks[shuffle_from:]:
                self._emit("recording_status", {"status": "Couldn't draw any song for the shuffle."})
        fetches = [*pending, *plan]
        if not fetches:
            return resolved_picks, queued_picks, plan
        self._emit("recording_status", {
            "status": f"Preparing session — resolving and downloading {len(fetches)} track(s) up front…",
        })
        for n, (index, slot) in enumerate(fetches, start=1):
            self._check_open_cancelled()
            to_fetch = [slot]
            if slot.is_inspiration_filter and index < shuffle_from:
                draws: list[TrackEntry] = []
                want = min(max(1, slot.depth), len({m.get("id") for m in slot.song_set}) or 1)
                try:
                    while len(draws) < want:
                        draws.append(self._resolve_filter_slot(
                            config, slot, inst.full_name,
                            exclude_ids={d.inspiration_track_id for d in draws},
                        ))
                except BackendError as e:
                    self._emit("recording_status", {
                        "status": f"Prep {n}/{len(fetches)}: couldn't draw from song set '{slot.name}' — {e}",
                    })
                    if not draws:
                        continue
                resolved_picks[index] = draws[0]
                if len(draws) > 1:
                    queued_picks[index] = draws[1:]
                to_fetch = draws
            for track in to_fetch:
                backing_path = project.backing_tracks_dir / track.backing_track
                if track.inspiration_track_id and not backing_path.exists():
                    self._emit("recording_status", {
                        "status": f"Preparing session — downloading {n}/{len(fetches)}: '{track.name}'…",
                    })
                    try:
                        download_inspiration_track(track, backing_path, config)
                    except InspirationError as e:
                        self._emit("recording_status", {
                            "status": f"Prep {n}/{len(fetches)}: download failed for '{track.name}' — {e}",
                        })
        self._emit("recording_status", {"status": "Everything's downloaded."})
        return resolved_picks, queued_picks, plan

    def _start_playback_locked(self, session: "_ActiveSession") -> None:
        """Start the loaded track's backing from 0:00 — the moment a take
        segment begins on the session timeline. Called with
        self._record_lock held."""
        track = session.current_track
        engine = session.engine
        if not session.video_start_track_name:
            session.video_start_track_name = track.name
        event = self._log_session_event(
            "record_start", frame=engine.session_frames,
            track_index=session.current_track_index, track_name=track.name,
        )
        # The frame above is only approximate (read off the audio thread);
        # the engine corrects it to the block the backing really starts in.
        engine.mark_playback_start(event)
        engine.mixer.reset()
        engine.mixer.set_playing(True)
        session.playing = True
        if session.stream_switcher is not None:
            session.stream_switcher.playback_changed()
        self._emit("recording_status", {
            "phase": "recording",
            "status": f"Recording '{track.name}'",
            "track_name": track.name,
        })

    def _advance_locked(
        self, session: "_ActiveSession", status_prefix: str = "", announce_done: bool = True,
    ) -> TrackEntry | None:
        """Find and load the next setlist track after the current one,
        skipping only ones completed earlier in this same session. A song
        that already has a take on disk is NOT skipped — it comes up
        again for another take.
        A song set slot that's currently loaded and has depth left (see
        _next_filter_draw_locked) serves its next song first instead.
        Returns the loaded track (resolved, if the setlist position found
        is a song set slot — see _resolve_filter_slot_for_session), or None
        (emitting a "waiting" status, unless announce_done is False — the
        caller is about to end the session instead) when nothing's left.
        Called with self._record_lock held; playback must already be
        stopped."""
        tracks = session.project.setlist.tracks
        config = self.get_config()
        # A song set slot with depth > 1 keeps serving songs from its own
        # set before the setlist moves on — see _next_filter_draw_locked.
        next_draw = self._next_filter_draw_locked(session, config)
        if next_draw is not None:
            self._load_track_locked(session, next_draw, session.current_track_index, config)
            return next_draw
        start = (session.current_track_index + 1) if session.current_track_index is not None else 0
        end = min(session.shuffle_from, len(tracks)) if session.shuffle_minutes else len(tracks)
        index = track = None
        for i in range(start, end):
            if i in session.completed_track_indices:
                continue
            track = self._resolve_filter_slot_for_session(session, config, tracks[i], i)
            try:
                self._load_track_locked(session, track, i, config)
            except BackendError as e:
                # Its backing can't be had (an inspiration song this machine
                # can't download, say): on to the next, rather than stopping.
                session.completed_track_indices.add(i)
                self._emit("recording_status", {"status": f"Skipped '{track.name}': {e}"})
                print(f"takeloom: skipped {track.name!r}: {e}")
                continue
            index = i
            break
        if index is None and session.shuffle_minutes:
            track, index = self._next_shuffled_locked(session, config)
        if index is None:
            self._commit_instrument_pitch_locked(session, config)
            session.current_track = None
            session.current_track_index = None
            session.engine.mixer.clear()
            if announce_done:
                self._emit("recording_status", {
                    "phase": "waiting",
                    "status": status_prefix + "End of the setlist — press Stop to end the session.",
                    "track_name": None,
                })
            return None
        return track

    def _next_shuffled_locked(
        self, session: "_ActiveSession", config: StudioConfig,
    ) -> tuple[TrackEntry | None, int | None]:
        """Load the shuffle's next song (_ActiveSession.shuffle_plan), unless
        its time is up: (the song, its setlist index), or (None, None). The
        first one starts the clock. A plan run out with time left (songs
        skipped with Next) is drawn further here, from the songs already
        downloaded only. Called with self._record_lock held."""
        tracks = session.project.setlist.tracks
        if session.shuffle_deadline is not None and time.monotonic() >= session.shuffle_deadline:
            self._emit("recording_status", {"status": f"The shuffle's {session.shuffle_minutes} minutes are up."})
            return None, None
        while True:
            if not session.shuffle_plan:
                left = (session.shuffle_deadline - time.monotonic()) if session.shuffle_deadline is not None \
                    else session.shuffle_minutes * 60
                ids, indices = self._shuffle_taken(session)
                # Only songs already downloaded: nothing is, mid-session.
                backings = session.project.backing_tracks_dir
                session.shuffle_plan = [
                    (i, e) for i, e in self._shuffle_plan(
                        config, tracks, session.shuffle_from, session.inst.full_name, left, ids, indices)
                    if e.backing_track and (backings / e.backing_track).exists()
                ]
                if not session.shuffle_plan:
                    return None, None  # every downloaded song's had its turn
                print(f"takeloom: drew {len(session.shuffle_plan)} more song(s) for the shuffle mid-session.")
            index, entry = session.shuffle_plan.pop(0)
            if not (0 <= index < len(tracks)):
                continue
            if tracks[index].is_inspiration_filter:
                previous = session.resolved_filter_picks.get(index)
                if previous is not None:
                    session.replaced_filter_picks.setdefault(index, []).append(previous)
                session.resolved_filter_picks[index] = entry
                session.filter_slot_served[index] = 1
            session.completed_track_indices.add(index)
            try:
                self._load_track_locked(session, entry, index, config)
            except BackendError as e:
                self._emit("recording_status", {"status": f"Skipped '{entry.name}': {e}"})
                print(f"takeloom: skipped {entry.name!r}: {e}")
                continue
            if session.shuffle_deadline is None:
                session.shuffle_deadline = time.monotonic() + session.shuffle_minutes * 60
            return entry, index

    def _abort_empty_session_locked(self, session: "_ActiveSession") -> None:
        """Roll back a session start_recording() itself just opened when its
        track load then failed — tear the capture down and delete the
        milliseconds-old session dir, so a failed start never leaves an
        orphaned, take-less session behind. Called with self._record_lock
        held."""
        self._active_session = None
        if session.level_watch is not None:
            session.level_watch.stop()
        session.engine.set_on_song_end(None)
        session.engine.set_stream_sink(None)
        session.engine.stop()
        if session.midi_input is not None:
            session.midi_input.close()
        if session.stream_switcher:
            session.stream_switcher.stop()
        if session.video_recorder:
            session.video_recorder.stop()
        self._stop_extra_cameras(session)
        if session.preview_paused:
            self._preview.resume()
            self._emit("preview_resumed", {})
        if session.youtube_broadcast_id is not None:
            self._complete_youtube_broadcast(self.get_config(), session.youtube_broadcast_id)
        shutil.rmtree(session.session_dir, ignore_errors=True)
        self._start_monitoring_locked()

    def _open_video_recorder(self, device: str, output_path: Path) -> "VideoRecorder | None":
        """Pause the live-preview capture loop (ffmpeg needs exclusive access
        to the camera device) and start recording `device` to `output_path` —
        used by a video check (start_video_check()) and the latency test. The VideoRecorder it returns tees a low-res copy of
        every frame back through _CameraPreviewManager.push_external_frame()
        while it runs, so the Record tab's live feed keeps showing real
        camera frames for the duration instead of freezing.

        Returns None (leaving the preview running untouched) if there's no
        camera configured, ffmpeg isn't available, or the recorder failed
        to start."""
        if not device or is_phone_device(device):
            return None
        from .video.capture import VideoRecorder, ffmpeg_available
        if not ffmpeg_available():
            return None
        self._preview.pause()
        recorder = VideoRecorder(
            device, output_path, on_preview_frame=lambda jpeg: self._preview.push_external_frame(device, jpeg),
            on_full_frame=lambda jpeg: self._preview.push_full_frame(device, jpeg),
        )
        if recorder.start():
            return recorder
        self._preview.resume()
        return None


    def unpause_recording(self) -> None:
        with self._record_lock:
            session = self._active_session
            if session is None or session.current_track is None or session.playing:
                raise BackendError("Not ready to unpause.")
            self._start_playback_locked(session)

    def restart_take(self) -> None:
        """Send the playing backing back to 0:00 — logged as back_to_start,
        so the abandoned play-through never becomes a take (unless it was
        already long enough to keep — see processing/splicer.py) and the
        one now starting still can. Nothing is discarded or re-created:
        the continuous session capture just keeps rolling."""
        with self._record_lock:
            session = self._active_session
            if session is None or not session.playing or session.current_track is None:
                raise BackendError("Not currently recording.")
            track = session.current_track
            event = self._log_session_event(
                "back_to_start", frame=session.engine.session_frames,
                track_index=session.current_track_index, track_name=track.name,
            )
            session.engine.mark_playback_start(event)  # see _start_playback_locked
            session.engine.mixer.reset()
            if session.stream_switcher is not None:
                session.stream_switcher.playback_changed()
            self._emit("recording_status", {
                "phase": "recording",
                "status": f"Back to the beginning of '{track.name}'",
                "track_name": track.name,
            })

    def next_track(self) -> None:
        with self._record_lock:
            session = self._active_session
            if session is None:
                raise BackendError("No session in progress.")
            prefix = ""
            if session.playing and session.current_track is not None:
                self._log_session_event(
                    "track_skipped", frame=session.engine.session_frames,
                    track_index=session.current_track_index, track_name=session.current_track.name,
                )
                session.engine.mixer.set_playing(False)
                session.playing = False
                prefix = f"Skipped '{session.current_track.name}'. "
            loaded = self._advance_locked(session, announce_done=False)
            if loaded is not None:
                self._start_playback_locked(session)
                return
            # Nothing left: end the session, same as a song playing to its
            # end does (_on_song_naturally_ended). Left open, it would sit in
            # "waiting" with no track, where the session key reads "Start
            # Recording" and nothing in the UI can stop it.
            self._emit("recording_status", {
                "phase": "waiting",
                "status": prefix + "That was the last song; ending the session.",
                "track_name": None,
            })
        self._end_session(missing_ok=True)

    def redraw_current_track(self) -> None:
        with self._record_lock:
            session = self._active_session
            if session is None or session.current_track is None or session.current_track_index is None:
                raise BackendError("Nothing is currently loaded.")
            index = session.current_track_index
            slot = session.project.setlist.tracks[index]
            if not slot.is_inspiration_filter:
                raise BackendError("The current track isn't a random draw — nothing to redraw.")

            if session.playing:
                self._log_session_event(
                    "track_skipped", frame=session.engine.session_frames,
                    track_index=index, track_name=session.current_track.name,
                )
                session.engine.mixer.set_playing(False)
                session.playing = False

            config = self.get_config()
            # Excludes whatever's currently loaded, already played, or still
            # queued for a depth > 1 slot, so "redraw" doesn't just hand
            # back a song this session already has (see _resolve_filter_slot).
            exclude_ids = self._drawn_filter_ids(session, index) | {session.current_track.inspiration_track_id}
            resolved = self._draw_downloaded(session, config, slot, exclude_ids)
            if resolved is None:
                raise BackendError(f"No other song from '{slot.name}' was downloaded as the session opened.")
            previous = session.resolved_filter_picks.get(index)
            if previous is not None:
                session.replaced_filter_picks.setdefault(index, []).append(previous)
            session.resolved_filter_picks[index] = resolved
            self._load_track_locked(session, resolved, index, config)
            self._start_playback_locked(session)

    def get_active_recording_target(self) -> tuple[str, str, int] | None:
        """Returns (project_name, instrument_name, track_index) for the
        track currently loaded in the session, or None. Lets a driver with
        no track-selection UI of its own figure out where the session is,
        regardless of which client loaded the track."""
        with self._record_lock:
            session = self._active_session
            if session is None or session.current_track_index is None:
                return None
            return session.project.name, session.inst.full_name, session.current_track_index

    def _on_song_naturally_ended(self) -> None:
        """Called (off the audio thread) when the backing track plays to its
        end — the moment a take completes. Logs song_end (post-processing
        turns that into the actual take file later; nothing is finalized
        here) and auto-advances: the next setlist track starts
        playing by itself after a short breather, no key press needed. If
        that was the last one, the session ends right here — same as
        pressing Stop — rather than sitting open waiting for it."""
        with self._record_lock:
            session = self._active_session
            if session is None or not session.playing or session.current_track is None:
                return
            finished = session.current_track
            self._log_session_event(
                "song_end", frame=session.engine.session_frames,
                track_index=session.current_track_index, track_name=finished.name,
            )
            session.engine.request_sync_click()  # the take's closing click (see _load_track_locked)
            session.completed_track_indices.add(session.current_track_index)
            session.engine.mixer.set_playing(False)
            session.playing = False
            loaded = self._advance_locked(session, announce_done=False)
            if loaded is None:
                self._emit("recording_status", {
                    "phase": "waiting",
                    "status": f"Completed take for '{finished.name}' — that was the last song; ending the session.",
                    "track_name": None,
                })
            else:
                self._emit("recording_status", {
                    "phase": "waiting",
                    "status": f"Completed take for '{finished.name}' — '{loaded.name}' starts "
                              f"in {AUTO_ADVANCE_GAP_SECONDS:g}s",
                    "track_name": loaded.name,
                })

        if loaded is None:
            self._end_session(missing_ok=True)
            return
        # The breather happens outside the lock so keys stay live; whoever
        # pressed one meanwhile (Next, Stop, a manual track load) wins —
        # the re-check below just stands down if the world changed.
        time.sleep(AUTO_ADVANCE_GAP_SECONDS)
        with self._record_lock:
            current = self._active_session
            if current is session and not session.playing and session.current_track is loaded:
                self._start_playback_locked(session)

    def stop_recording(self) -> None:
        """Stop recording = end the session. No-op when nothing is active,
        so a stray stop press never errors. While one is still opening
        (downloads, preparing its audio), it's called off: start_recording
        gives up at its next step, with nothing recorded — this waits for
        that, then has nothing to end."""
        if self._session_opening:
            self._cancel_session_open.set()
            self._emit("recording_status", {"status": "Stopping: calling off the session that's opening…"})
        self._end_session(missing_ok=True)

    def _check_open_cancelled(self) -> None:
        """Raise SessionOpenCancelled if Stop was pressed while the session
        was opening (stop_recording)."""
        if self._cancel_session_open.is_set():
            self._cancel_session_open.clear()
            raise SessionOpenCancelled(SESSION_OPEN_CANCELLED)


    # --- camera preview ---

    def open_camera_preview(
        self, on_frame: FrameCallback, on_full_frame: FrameCallback | None = None,
    ) -> PreviewSubscription:
        return self._preview.subscribe(on_frame, on_full_frame)

    # --- camera latency test ---

    def start_latency_test(self, instrument_name: str, camera_device: str, play_metronome: bool = True) -> None:
        with self._record_lock:
            if (
                self._active_latency_test is not None
                or self._active_video_check is not None
                or self._active_session is not None
                or self._active_instrument_test is not None
                or self._active_detect_all is not None
                or self._active_auto_detect is not None
            ):
                raise BackendError("Another recording is already in progress.")
            if not camera_device:
                raise BackendError("Select a camera first.")
            if is_phone_device(camera_device):
                raise BackendError(
                    "Takeloom Camera measures its own sync offset automatically every session — "
                    "no latency test needed."
                )
            self._close_active_monitor()  # always opens its own engine, never reuses the ambient one

            config = self.get_config()
            inst = config.get_instrument(instrument_name)
            if inst is None:
                raise BackendError(f"Instrument '{instrument_name}' not found.")
            if inst.is_midi:
                raise BackendError(
                    f"'{inst.full_name}' is a MIDI instrument — its audio is generated inside the "
                    "engine, with no acoustic path from camera to microphone to measure, so the "
                    "camera latency test doesn't apply to it."
                )
            input_info = config.resolve_input(inst.input_label)
            if input_info is None:
                raise BackendError(f"Input label '{inst.input_label}' not found in config.")

            from .video.capture import ffmpeg_available
            if not ffmpeg_available():
                raise BackendError("ffmpeg is required for the camera latency test.")

            try:
                import sounddevice as sd
            except Exception as e:
                raise BackendError(_sounddevice_unavailable_message(e)) from e

            from .audio.devices import resolve_device
            out_dev = resolve_device(sd, config.output_device, "output")
            in_dev = resolve_device(sd, input_info.device, "input")
            if in_dev is None:
                raise BackendError(f"Input device '{input_info.device}' not found.")
            # config.output_device is optional (empty means "just use the
            # system default"), so only treat a miss as an error when a
            # specific device *was* configured — otherwise a device that was
            # explicitly chosen but has since disconnected (e.g. a USB audio
            # interface dropping out) would silently fall back to whatever
            # the system default output happens to be instead of raising,
            # playing audio to the wrong place with no indication why.
            if config.output_device and out_dev is None:
                raise BackendError(f"Output device '{config.output_device}' not found.")

            in_info = sd.query_devices(in_dev, "input")
            out_info = sd.query_devices(out_dev, "output")
            if input_info.channel > in_info["max_input_channels"]:
                raise BackendError(
                    f"Instrument '{inst.full_name}' needs input channel {input_info.channel} "
                    f"but device only has {in_info['max_input_channels']} channels."
                )
            output_channels = min(config.output_channels, out_info["max_output_channels"])

            from .audio.engine import AudioEngine
            from .audio.metronome import generate_metronome_wav
            from .video.capture import VideoRecorder

            work_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_latency_test")
            metronome_wav = work_dir / "metronome.wav"
            take_path = work_dir / "instrument.flac"
            video_raw = work_dir / "video_raw.mp4"
            mix_flac = work_dir / "mix.flac"
            final_video = work_dir / "result.mp4"

            if play_metronome:
                generate_metronome_wav(metronome_wav, config.sample_rate)

            engine = AudioEngine(
                sample_rate=config.sample_rate,
                buffer_size=config.buffer_size,
                input_device=in_dev,
                output_device=out_dev,
                input_channels=max(input_info.channel, 1),
                output_channels=max(1, output_channels),
                monitor_channel=input_info.channel - 1,
                compressor_settings=config.compressor_for_label(inst.label),
            )
            if play_metronome:
                engine.mixer.add_source("metronome", metronome_wav)
            engine.start()
            engine.mixer.reset()
            engine.mixer.set_playing(True)
            engine.start_recording(take_path)
            engine.start_mix_recording(mix_flac)

            # Same pause/resume dance as a real take (unpause_recording): if
            # the chosen test camera is the one open_camera_preview streams,
            # its cv2 capture has to let go before ffmpeg can open it exclusively.
            camera_paired_with_preview = any(camera_device == d for d, _label in self.session_cameras())
            if camera_paired_with_preview:
                self._preview.pause()
                self._emit("preview_paused", {})

            video_recorder = VideoRecorder(camera_device, video_raw)
            if not video_recorder.start():
                engine.stop()
                if camera_paired_with_preview:
                    self._preview.resume()
                    self._emit("preview_resumed", {})
                raise BackendError("Could not start camera capture.")

            self._active_latency_test = _ActiveLatencyTest(
                engine=engine, video_recorder=video_recorder, metronome_wav=metronome_wav,
                take_path=take_path, video_raw=video_raw, mix_flac=mix_flac, final_video=final_video,
                camera_paired_with_preview=camera_paired_with_preview,
            )
            self._emit("latency_test_status", {
                "phase": "recording",
                "status": "Recording — clap or hit your instrument along with the click, then Stop.",
            })

    def stop_latency_test(self) -> None:
        with self._record_lock:
            active = self._active_latency_test
            if active is None or isinstance(active, _ActiveLatencyMeasure):
                raise BackendError("No latency test in progress.")
            self._active_latency_test = None

            active.engine.stop_recording()
            active.engine.mixer.set_playing(False)
            active.engine.stop()
            active.video_recorder.stop()
            self._start_monitoring_locked()

            if active.camera_paired_with_preview:
                self._preview.resume()
                self._emit("preview_resumed", {})

            from .video.capture import mux_video_audio, open_in_default_player

            # Muxed with the currently saved video offset applied, so this
            # clip previews exactly what a real take would look like — the
            # operator dials the offset in by re-running the test after each
            # Save, not by eyeballing a fixed raw gap and doing the ms math
            # themselves.
            video_offset_ms = self.get_config().video_latency_compensation_ms
            ok = mux_video_audio(
                active.video_raw, active.mix_flac, active.take_path, active.final_video,
                video_offset_ms=video_offset_ms,
            )

            active.video_raw.unlink(missing_ok=True)
            active.mix_flac.unlink(missing_ok=True)
            active.take_path.unlink(missing_ok=True)
            active.metronome_wav.unlink(missing_ok=True)

            if not ok:
                self._emit("latency_test_status", {"phase": "idle", "status": "Video mux failed."})
                raise BackendError("Could not combine video and audio.")

            open_in_default_player(active.final_video)
            self._emit("latency_test_status", {
                "phase": "idle",
                "status": "Test recording opened for review — adjust the offsets below and Save.",
                "video_path": str(active.final_video),
            })

    # --- instrument train (this machine's hardware) ---

    def _open_instrument_test_engine(self, instrument_name: str):
        """Shared setup for start_instrument_train: resolves instrument_
        name's own configured input channel (same resolution/validation
        as _begin_session_locked) and opens a bare AudioEngine on it —
        no recorder, no session, just enough of a live stream for
        instrument_classifier analysis and for the performer to hear
        themselves through the normal output device. Returns (inst,
        engine); raises BackendError on the usual missing-instrument/
        device/channel problems."""
        config = self.get_config()
        inst = config.get_instrument(instrument_name)
        if inst is None:
            raise BackendError(f"Instrument '{instrument_name}' not found.")
        if inst.is_midi:
            raise BackendError(
                f"'{inst.full_name}' is a MIDI instrument — its notes already carry an exact pitch, "
                "so there's no frequency range to train the way an analog instrument's is."
            )
        input_info = config.resolve_input(inst.input_label)
        if input_info is None:
            raise BackendError(f"Input label '{inst.input_label}' not found in config.")

        try:
            import sounddevice as sd
        except Exception as e:
            raise BackendError(_sounddevice_unavailable_message(e)) from e

        from .audio.devices import resolve_device
        in_dev = resolve_device(sd, input_info.device, "input")
        if in_dev is None:
            raise BackendError(f"Input device '{input_info.device}' not found.")
        out_dev = resolve_device(sd, config.output_device, "output")
        if config.output_device and out_dev is None:
            raise BackendError(f"Output device '{config.output_device}' not found.")

        in_info = sd.query_devices(in_dev, "input")
        if input_info.channel > in_info["max_input_channels"]:
            raise BackendError(
                f"Instrument '{inst.full_name}' needs input channel {input_info.channel} "
                f"but device only has {in_info['max_input_channels']} channels."
            )
        out_info = sd.query_devices(out_dev, "output")

        from .audio.engine import AudioEngine
        engine = AudioEngine(
            sample_rate=config.sample_rate, buffer_size=config.buffer_size,
            input_device=in_dev, output_device=out_dev,
            input_channels=max(input_info.channel, 1), **_output_layout(config, out_info),
            monitor_channel=input_info.channel - 1, compressor_settings=config.compressor_for_label(inst.label),
        )
        engine.start()
        return inst, engine

    def _begin_instrument_test_locked(self, instrument_name: str):
        """Caller must hold self._record_lock. Guards against every other
        recording-shaped activity, opens the engine, and registers
        self._active_instrument_test. Returns (inst, engine, stop_event)."""
        if (
            self._active_session is not None or self._active_video_check is not None
            or self._active_latency_test is not None or self._active_instrument_test is not None
            or self._active_detect_all is not None
            or self._active_auto_detect is not None
        ):
            raise BackendError("Another recording is already in progress.")
        self._close_active_monitor()  # always opens its own engine, never reuses the ambient one
        inst, engine = self._open_instrument_test_engine(instrument_name)
        stop_event = threading.Event()
        self._active_instrument_test = _ActiveInstrumentTest(
            engine=engine, instrument_name=inst.full_name, stop_event=stop_event,
        )
        return inst, engine, stop_event

    def _end_instrument_test_locked(self) -> _ActiveInstrumentTest | None:
        """Caller must hold self._record_lock. Tears the engine down and
        clears self._active_instrument_test — every termination path
        (detected/trained/timed out/explicitly stopped) goes through this
        exactly once. Returns what was active, or None if nothing was
        (the no-op case for stop_instrument_test)."""
        active = self._active_instrument_test
        if active is None:
            return None
        self._active_instrument_test = None
        active.stop_event.set()
        active.engine.set_instrument_sink(None)
        active.engine.stop()
        self._start_monitoring_locked()
        return active

    def stop_instrument_test(self) -> None:
        with self._record_lock:
            active = self._end_instrument_test_locked()
        if active is not None:
            self._emit("instrument_test_status", {"phase": "idle", "status": "Stopped."})

    def start_instrument_train(self, instrument_name: str) -> None:
        from .audio.instrument_classifier import NoteCapture
        with self._record_lock:
            inst, engine, stop_event = self._begin_instrument_test_locked(instrument_name)
            self._emit("instrument_test_status", {
                "phase": "train_high", "instrument": inst.full_name,
                "status": f"Play the HIGHEST note '{inst.full_name}' can play, and hold it...",
            })

            def on_low_captured(high_hz: float | None, low_hz: float | None) -> None:
                with self._record_lock:
                    active = self._end_instrument_test_locked()
                if active is None:
                    return  # stopped in the meantime
                if high_hz is None or low_hz is None:
                    self._emit("instrument_test_status", {
                        "phase": "idle", "instrument": inst.full_name,
                        "status": "Couldn't hear a clear note — try again, closer to the mic/pickup.",
                    })
                    return
                freq_min, freq_max = min(high_hz, low_hz), max(high_hz, low_hz)
                self._emit("instrument_test_status", {
                    "phase": "trained", "instrument": inst.full_name,
                    "status": f"Trained: {freq_min:.0f}\N{EN DASH}{freq_max:.0f} Hz.",
                    "freq_min_hz": freq_min, "freq_max_hz": freq_max,
                })

            def on_high_captured(high_hz: float | None) -> None:
                with self._record_lock:
                    still_active = self._active_instrument_test is not None and not stop_event.is_set()
                if not still_active:
                    return  # stopped in the meantime
                self._emit("instrument_test_status", {
                    "phase": "train_low", "instrument": inst.full_name,
                    "status": f"Got it. Now play the LOWEST note '{inst.full_name}' can play, and hold it...",
                })
                low_capture = NoteCapture(
                    engine.sample_rate, _INSTRUMENT_TRAIN_CAPTURE_SECONDS,
                    lambda low_hz: on_low_captured(high_hz, low_hz),
                )
                engine.set_instrument_sink(low_capture.process_block)

            high_capture = NoteCapture(engine.sample_rate, _INSTRUMENT_TRAIN_CAPTURE_SECONDS, on_high_captured)
            engine.set_instrument_sink(high_capture.process_block)

    def _emit_tuner_reading(self, input_label: str, freq_hz: float, tuning: list[str]) -> None:
        """Resolve freq_hz against `tuning` (see audio/pitch.py's
        nearest_target) and emit it as a "tuner_status" event — shared by
        start_auto_detect_instrument's on_channel_tuner (the pre-
        detection scan) and _attach_tuner_sink below (the post-detection
        ambient-monitor tap), so the Record tab's tuner needle reads the
        same regardless of which one is currently supplying the audio."""
        note, _target_hz, cents = nearest_target(freq_hz, tuning)
        self._emit("tuner_status", {
            "input_label": input_label, "note": note, "cents": cents, "frequency_hz": freq_hz,
        })

    def _attach_tuner_sink(self, engine, input_label: str, tuning: list[str]) -> None:
        """Feed the tuner from `engine`'s realtime instrument-channel
        audio (see audio/engine.py's AudioEngine.set_instrument_sink)
        rather than a dedicated scanning stream — used once start_auto_
        detect_instrument's own TunerTracker-instrumented scan streams
        have already torn down (see on_channel_detected there) but the
        deck's identify_state is still "ready", not yet "idle": ambient
        monitoring just reopened this exact channel anyway so the
        performer can hear themselves, so tapping a TunerTracker onto
        that same already-flowing audio keeps tuning live right up until
        Play actually opens a session (which tears this engine down via
        _close_active_monitor(), same as any other ambient-monitor
        teardown) or Re-identify starts a fresh scan (start_auto_detect_
        instrument's own _close_active_monitor() call does the same —
        see that method). Caller must hold self._record_lock."""
        from .audio.instrument_classifier import TunerTracker
        tuner = TunerTracker(
            engine.sample_rate,
            lambda freq_hz: self._emit_tuner_reading(input_label, freq_hz, tuning),
        )
        engine.set_instrument_sink(tuner.process_block)

    # --- Detect-all (this machine's hardware) ---

    def _open_channel_classifier_streams(
        self, config: StudioConfig, on_channel_detected, on_channel_active=None, on_channel_stats=None,
        on_channel_tuner=None, shared_engine=None,
    ) -> tuple[list, list[str], list[str]]:
        """Shared scanning core behind start_detect_all and start_auto_
        detect_instrument: opens one raw sd.InputStream per distinct
        resolved input device — no AudioEngine/recorder/mixer, just
        listening — grouped by physical channel within each device, so
        instruments sharing a channel (e.g. bass and electric guitar off
        the same DI, swapped between takes) are told apart by an
        InstrumentClassifier scoped to just those instruments, narrower
        and much less bias-prone than comparing against every configured
        instrument regardless of which channel is actually shared (see
        instrument_classifier.py's module docstring). A channel with only
        one instrument on it still gets a classifier, but with one
        candidate it trivially always picks that instrument.

        A MIDI-driven instrument (config.Instrument.is_midi) is scanned
        separately from the analog sd.InputStream logic above — its own
        MidiInput port (see audio/midi_input.py) treats any incoming note
        as an immediate, unambiguous detection, no classifier needed —
        but is returned in the same `streams` list (MidiInput exposes the
        same .stop()/.close() shape sd.InputStream does) so callers tear
        everything down uniformly.

        `on_channel_detected(name, confidence)` fires from a background
        thread whenever any channel's classifier picks a match; the two
        callers differ only in what that means (start_detect_all reports
        it and keeps every stream running; start_auto_detect_instrument
        locks onto the first one and tears every stream down).

        `on_channel_active(input_label, active)`, if given, fires
        synchronously from the realtime callback itself (not a background
        thread, unlike on_channel_detected — keep it cheap) on every
        silent<->non-silent transition of a channel, using the same
        SILENCE_THRESHOLD the classifier itself gates on, with a short
        release hold (see `release_blocks` below) so an ordinary gap
        between notes doesn't flicker it — this is what drives detect-
        test's per-input "is anything coming through this channel right
        now" light (see ui/detect_test.py), independent of and unrelated
        to whether any instrument has actually been identified on it yet.
        start_auto_detect_instrument has no use for this and leaves it
        None, at zero extra cost (the level check is skipped entirely
        when there's no callback to report it to).

        `on_channel_stats(input_label, min_hz, max_hz, polyphony, peak_hz)`,
        if given, fires from its own background thread (same pattern as
        on_channel_detected) roughly every SpectralStatsTracker window of
        non-silent audio on a channel — see that class and analyze_
        spectrum in audio/instrument_classifier.py for what the values
        mean (`peak_hz` is every individual fundamental found, ascending;
        `polyphony` is just its length). Independent of on_channel_
        detected/InstrumentClassifier entirely: describes raw frequency
        content, not an identified instrument. None (skipped, zero cost)
        for start_auto_detect_instrument — start_detect_all's own caller
        is the only one with a UI to show it to (detect-test's stats
        panel).

        `on_channel_tuner(input_label, frequency_hz)`, if given, fires
        from its own background thread (same pattern, via TunerTracker
        rather than SpectralStatsTracker — see that class in audio/
        instrument_classifier.py) roughly every TunerTracker window of
        non-silent audio, assuming a single monophonic note (one plucked/
        bowed string) rather than describing the whole spectrum. Unlike
        on_channel_stats, start_auto_detect_instrument *does* pass this —
        it's the only thing driving the Record tab's tuner needle while
        the deck's "identifying" phase is listening (see recording_
        driver.py); start_detect_all leaves it None.

        `shared_engine`, if given, is an already-running AudioEngine (the
        all-inputs monitor — see start_auto_detect_instrument) whose input
        device is tapped via AudioEngine.add_input_sink instead of opening
        a second sd.InputStream on it, which PortAudio's macOS backend
        can't do (both streams die — see add_input_sink). The tap goes in
        `streams` as a _EngineInputTap, whose stop()/close() remove it.

        Caller must hold self._record_lock and have already called
        self._close_active_monitor() (unless passing shared_engine). Returns (streams, skipped_
        instrument_names, immediately_detected_names) — skipped is every
        instrument whose input couldn't be resolved right now (e.g. its
        interface is powered off), left out rather than failing the
        whole scan; immediately_detected_names is every MIDI-driven
        instrument whose device *could* be resolved, i.e. is connected.
        start_detect_all reports these as detected (calling on_channel_
        detected(name, 1.0) itself, only after this call returns and its
        own record_lock section is done — never from in here, since this
        runs *inside* the caller's held lock); start_auto_detect_instrument
        ignores them and waits for an actual note, so a keyboard that's
        merely plugged in never gets picked. Raises BackendError if config has no
        instruments, or none of their inputs can currently be
        resolved."""
        from .audio.instrument_classifier import (
            InstrumentClassifier, SILENCE_THRESHOLD, SpectralStatsTracker, TunerTracker,
        )
        if not config.instruments:
            raise BackendError("No instruments configured.")

        try:
            import numpy as np
            import sounddevice as sd
        except Exception as e:
            raise BackendError(_sounddevice_unavailable_message(e)) from e
        from .audio.devices import match_device_rate_settings, resolve_device

        midi_instruments = [inst for inst in config.instruments if inst.is_midi]

        by_device: dict[int, list[tuple[Instrument, int, str]]] = {}
        skipped: list[str] = []
        for inst in config.instruments:
            if inst.is_midi:
                continue  # scanned separately below — see midi_instruments
            input_info = config.resolve_input(inst.input_label)
            in_dev = resolve_device(sd, input_info.device, "input") if input_info else None
            if input_info is None or in_dev is None:
                skipped.append(inst.full_name)
                continue
            in_info = sd.query_devices(in_dev, "input")
            if input_info.channel > in_info["max_input_channels"]:
                skipped.append(inst.full_name)
                continue
            by_device.setdefault(in_dev, []).append((inst, input_info.channel - 1, inst.input_label))

        if not by_device and not midi_instruments:
            raise BackendError("None of the configured instruments' inputs are available right now.")

        # Consecutive silent blocks to ride through before reporting a
        # channel inactive (~0.5s) — block-count rather than a wall-clock
        # timer since this is evaluated inline in the realtime callback.
        release_blocks = max(1, round(0.5 * config.sample_rate / config.buffer_size))

        def make_callback(entries: list[tuple[Instrument, int, str]]):
            by_channel: dict[int, list] = {}
            channel_input_label: dict[int, str] = {}
            for inst, ch, input_label in entries:
                by_channel.setdefault(ch, []).append(inst)
                channel_input_label[ch] = input_label
            classifiers = {
                ch: InstrumentClassifier(config.sample_rate, insts, on_channel_detected)
                for ch, insts in by_channel.items()
            }
            stats_trackers = {}
            if on_channel_stats is not None:
                stats_trackers = {
                    ch: SpectralStatsTracker(
                        config.sample_rate,
                        lambda min_hz, max_hz, poly, peaks, il=channel_input_label[ch]: on_channel_stats(
                            il, min_hz, max_hz, poly, peaks,
                        ),
                    )
                    for ch in by_channel
                }
            tuner_trackers = {}
            if on_channel_tuner is not None:
                tuner_trackers = {
                    ch: TunerTracker(
                        config.sample_rate,
                        lambda freq_hz, il=channel_input_label[ch]: on_channel_tuner(il, freq_hz),
                    )
                    for ch in by_channel
                }
            active = {ch: False for ch in by_channel}
            silent_run = {ch: 0 for ch in by_channel}

            def _callback(indata, frames, time_info, status) -> None:
                for ch, classifier in classifiers.items():
                    if ch >= indata.shape[1]:
                        continue
                    block = indata[:, ch]
                    classifier.process_block(block)
                    tracker = stats_trackers.get(ch)
                    if tracker is not None:
                        tracker.process_block(block)
                    tuner = tuner_trackers.get(ch)
                    if tuner is not None:
                        tuner.process_block(block)
                    if on_channel_active is None:
                        continue
                    if float(np.max(np.abs(block))) >= SILENCE_THRESHOLD:
                        silent_run[ch] = 0
                        if not active[ch]:
                            active[ch] = True
                            on_channel_active(channel_input_label[ch], True)
                    elif active[ch]:
                        silent_run[ch] += 1
                        if silent_run[ch] >= release_blocks:
                            active[ch] = False
                            # Reset before notifying: on_channel_active's
                            # caller (detect-test) turns the channel's
                            # instrument light off on this same event, and
                            # the classifier needs to forget its last
                            # answer now too — otherwise the *same*
                            # instrument being confirmed again after this
                            # gap would be silently suppressed as "no
                            # change" (see InstrumentClassifier.reset's
                            # docstring) and the light would never come
                            # back on for it.
                            classifier.reset()
                            on_channel_active(channel_input_label[ch], False)
            return _callback

        streams = []
        try:
            for in_dev, entries in by_device.items():
                channel_count = max(ch for _, ch, _ in entries) + 1
                if (
                    shared_engine is not None and shared_engine.input_device == in_dev
                    and channel_count <= shared_engine.input_channels
                ):
                    tap = _EngineInputTap(shared_engine, make_callback(entries))
                    streams.append(tap)
                    continue
                stream = keep_alive(sd.InputStream(
                    device=in_dev, channels=channel_count,
                    samplerate=config.sample_rate, blocksize=config.buffer_size,
                    dtype="float32", callback=make_callback(entries),
                    extra_settings=match_device_rate_settings(sd),
                ))
                streams.append(stream)  # before start(): closed below if that fails
                stream.start()
        except Exception as e:
            for s in streams:
                close_stream(s)
            raise BackendError(f"Could not open an input device: {e}") from e

        # MIDI-driven instruments: a played note (_on_note_on) is the
        # detection — what auto-detect acts on. A keyboard merely being
        # connected (its named device opening) is also reported back via
        # immediately_detected, but only detect-all uses that, to show
        # which keyboards are connected; auto-detect ignores it, since
        # a plugged-in keyboard isn't necessarily what's about to be
        # played. MidiInput
        # exposes the same .stop()/.close() shape as the sd.InputStream
        # objects above (see its own docstring) so it slots into this
        # same `streams` list, and start_detect_all/start_auto_detect_
        # instrument tear everything down uniformly without needing to
        # know which is which.
        from .audio.midi_input import MidiInput, MidiUnavailableError
        release_seconds = release_blocks * config.buffer_size / config.sample_rate  # same ~0.5s hold as analog
        immediately_detected: list[str] = []
        for inst in midi_instruments:
            label = inst.input_label or f"midi:{inst.midi_device}"
            release_timer: list = [None]

            def _on_note_on(_note: int, _velocity: int, inst=inst, label=label) -> None:
                if on_channel_detected is not None:
                    # Off rtmidi's callback thread: auto-detect's handler
                    # tears every scan stream down (this MidiInput too) and
                    # opens a new engine — slow, and closing a MIDI port
                    # from that thread deadlocks (see MidiInput.close).
                    # Same "fires from a background thread" contract the
                    # analog classifiers' detections already have.
                    threading.Thread(
                        target=on_channel_detected, args=(inst.full_name, 1.0), daemon=True,
                    ).start()
                if on_channel_active is not None:
                    on_channel_active(label, True)
                    old = release_timer[0]
                    if old is not None:
                        old.cancel()
                    timer = threading.Timer(release_seconds, lambda: on_channel_active(label, False))
                    timer.daemon = True
                    timer.start()
                    release_timer[0] = timer

            try:
                midi_in = MidiInput(inst.midi_device, on_note_on=_on_note_on)
                midi_in.start()
            except MidiUnavailableError:
                skipped.append(inst.full_name)
                continue
            streams.append(midi_in)
            immediately_detected.append(inst.full_name)

        if not streams:
            raise BackendError("None of the configured instruments' inputs are available right now.")

        return streams, skipped, immediately_detected

    def start_detect_all(self) -> None:
        with self._record_lock:
            if (
                self._active_session is not None or self._active_video_check is not None
                or self._active_latency_test is not None or self._active_instrument_test is not None
                or self._active_detect_all is not None
                or self._active_auto_detect is not None
            ):
                raise BackendError("Another recording is already in progress.")

            config = self.get_config()
            self._close_active_monitor()  # always opens its own streams, never reuses the ambient one
            stop_event = threading.Event()

            def on_channel_detected(name: str, _confidence: float) -> None:
                if not stop_event.is_set():
                    self._emit("detect_all_status", {"phase": "detected", "instrument": name})

            def on_channel_active(input_label: str, active: bool) -> None:
                if not stop_event.is_set():
                    self._emit("detect_all_status", {"phase": "channel", "input_label": input_label, "active": active})

            def on_channel_stats(
                input_label: str, min_hz: float, max_hz: float, polyphony: int, peak_hz: list[float],
            ) -> None:
                if not stop_event.is_set():
                    self._emit("detect_all_status", {
                        "phase": "stats", "input_label": input_label,
                        "min_hz": min_hz, "max_hz": max_hz, "polyphony": polyphony, "peak_hz": peak_hz,
                    })

            streams, skipped, immediate = self._open_channel_classifier_streams(
                config, on_channel_detected, on_channel_active, on_channel_stats,
            )
            self._active_detect_all = _ActiveDetectAll(streams=streams, stop_event=stop_event)

        status = "Listening on every instrument's own input — play each one to confirm it."
        if skipped:
            status += f" Not available right now: {', '.join(skipped)}."
        self._emit("detect_all_status", {"phase": "started", "status": status})
        # Outside the lock above — see _open_channel_classifier_streams'
        # own docstring for why calling this from inside it would risk
        # deadlock. Every connected MIDI instrument reports itself right
        # away here rather than waiting for a note (see that method's
        # MIDI section) — this on_channel_detected doesn't touch record_
        # lock at all, so the ordering matters less than it does for
        # auto-detect below, but keeping both callers' "call it once
        # streams/status are settled" shape identical is simpler than
        # explaining why one of them could safely skip it.
        for name in immediate:
            on_channel_detected(name, 1.0)

    def stop_detect_all(self) -> None:
        with self._record_lock:
            active = self._active_detect_all
            if active is None:
                return
            self._active_detect_all = None
            active.stop_event.set()
            for stream in active.streams:
                close_stream(stream)
            self._start_monitoring_locked()
        self._emit("detect_all_status", {"phase": "stopped"})

    # --- Auto-detect instrument (remote-capable — see Backend's docstring) ---

    def start_auto_detect_instrument(self) -> None:
        with self._record_lock:
            if (
                self._active_session is not None or self._active_video_check is not None
                or self._active_latency_test is not None or self._active_instrument_test is not None
                or self._active_detect_all is not None
                or self._active_auto_detect is not None
            ):
                raise BackendError("Another recording is already in progress.")

            config = self.get_config()
            # Every input stays audible while listening (alongside the
            # scan's own input-only streams — CoreAudio/CoreMIDI both allow
            # more than one client per device), until a detection narrows
            # it to just that instrument (on_channel_detected, below).
            self._monitor_all_inputs = True
            if self._active_monitor is not None and not self._active_monitor.all_inputs:
                self._close_active_monitor()
            self._start_monitoring_locked()
            stop_event = threading.Event()

            def on_channel_detected(name: str, _confidence: float) -> None:
                with self._record_lock:
                    active = self._active_auto_detect
                    # The self._active_auto_detect is not None check is the
                    # actual "first one wins" guard: whichever channel's
                    # background classification thread gets here first
                    # clears it immediately, so any other channel that was
                    # also mid-classification at the same moment sees None
                    # and backs off instead of double-locking or stomping
                    # on a session that may already be starting.
                    if active is None or stop_event.is_set():
                        return
                    self._active_auto_detect = None
                    active.stop_event.set()
                    for s in active.streams:
                        close_stream(s)
                    inst = config.get_instrument(name)
                    if inst is not None:
                        config.last_selected_instrument = inst.full_name
                        config.save(self._config_path)
                        # Identified — mute every other input from here on.
                        self._monitor_all_inputs = False
                        self._close_active_monitor()
                    self._start_monitoring_locked()
                    # _open_channel_classifier_streams' own TunerTracker
                    # instances just got torn down along with every other
                    # scanning stream above — but identify_state stays
                    # "ready" (not "idle") for a while yet on every client
                    # (see recording_driver.py/ui/record.py), during which
                    # a performer is very much still expected to be
                    # tuning, not just glancing at a frozen last reading.
                    # _start_monitoring_locked() just reopened this exact
                    # instrument's own channel anyway (so it can be heard
                    # in headphones) — tap a fresh TunerTracker onto that
                    # same already-flowing audio rather than trying to
                    # keep the (now-closed) scan streams alive artificially.
                    monitor = self._active_monitor
                    # No tuner for a MIDI instrument: always in tune (and
                    # its session starts at once — recording_driver.py).
                    if monitor is not None and inst is not None and not inst.is_midi:
                        self._attach_tuner_sink(monitor.engine, inst.input_label, effective_tuning(inst))
                        self._start_sound_check(monitor.engine, config, inst)
                from .audio.synth import DEFAULT_SYNTH_VOICE
                self._emit("auto_detect_status", {
                    "phase": "detected", "instrument": name,
                    "full_name": inst.full_name if inst is not None else "",
                    "label": inst.label if inst is not None else "",
                    "is_midi": bool(inst is not None and inst.is_midi),
                    # The Record page's "Sound" picker (ui/record.py) seeds
                    # its dropdown from this — empty/unset always resolves
                    # to DEFAULT_SYNTH_VOICE the same way Synth's own
                    # constructor does (see audio/synth.py), so the picker
                    # never shows a blank selection for a MIDI instrument.
                    "synth_voice": (
                        (inst.synth_voice or DEFAULT_SYNTH_VOICE) if inst is not None and inst.is_midi else ""
                    ),
                })

            def on_channel_tuner(input_label: str, freq_hz: float) -> None:
                # Union of every instrument sharing this channel's own
                # tuning (falling back to its label's default — see
                # audio/pitch.py's effective_tuning) — same "a channel can
                # be shared by more than one instrument" reality on_
                # channel_detected's InstrumentClassifier already accounts
                # for, just without needing to know *which* of them is
                # actually playing (nothing's been identified yet).
                tuning: list[str] = []
                for inst in config.instruments:
                    if inst.input_label != input_label:
                        continue
                    for note in effective_tuning(inst):
                        if note not in tuning:
                            tuning.append(note)
                self._emit_tuner_reading(input_label, freq_hz, tuning)

            # `immediate` (every MIDI instrument whose device merely opened)
            # is deliberately ignored here, unlike detect-all: a keyboard
            # that's just plugged in isn't what's about to be played, and
            # reporting it as detected would beat any real instrument to
            # "first one wins". A MIDI instrument is only picked once a
            # note is actually played on it (_on_note_on still calls
            # on_channel_detected).
            monitor = self._active_monitor
            streams, skipped, _immediate = self._open_channel_classifier_streams(
                config, on_channel_detected, on_channel_tuner=on_channel_tuner,
                shared_engine=monitor.engine if monitor is not None and monitor.all_inputs else None,
            )
            self._active_auto_detect = _ActiveAutoDetect(streams=streams, stop_event=stop_event)

        status = "Listening — play your instrument to begin."
        if skipped:
            status += f" Not available right now: {', '.join(skipped)}."
        self._emit("auto_detect_status", {"phase": "listening", "status": status})

    def stop_auto_detect_instrument(self) -> None:
        with self._record_lock:
            active = self._active_auto_detect
            if active is None:
                return
            self._active_auto_detect = None
            active.stop_event.set()
            for stream in active.streams:
                close_stream(stream)
            self._start_monitoring_locked()
        self._emit("auto_detect_status", {"phase": "stopped"})

    # --- Sound check (this machine's hardware) ---

    def _emit_sound_check(self, **changes) -> None:
        self._sound_check_status = {**self._sound_check_status, **changes}
        self._emit("sound_check_status", dict(self._sound_check_status))

    def _start_sound_check(self, engine, config: StudioConfig, inst) -> None:
        """Watch `inst`'s input level on `engine` (its ambient monitor,
        just opened) until that monitor closes. Caller holds
        self._record_lock. The interface's gain is read off the record
        lock (USB can take a moment)."""
        from .audio.scarlett2_gain import has_gain_control
        from .audio.sound_check import SEVERITY, SoundCheck
        self._stop_sound_check()
        input_info = config.resolve_input(inst.input_label)
        controllable = input_info is not None and has_gain_control(input_info.device, input_info.channel)
        channel = input_info.channel if input_info is not None else 0
        self._sound_check_status = {
            "active": True, "input_label": inst.input_label, "state": "listening", "severity": "",
            "peak_db": None, "change_db": 0.0, "text": "Play your loudest part", "gain_db": None,
            "auto_gain_available": False, "auto_gain": None,
        }

        def report(result: dict) -> None:
            if check is self._sound_check:
                self._emit_sound_check(**result, severity=SEVERITY[result["state"]])

        check = SoundCheck(engine, report)
        check.channel = channel
        self._sound_check = check
        check.start()  # its first report (in a quarter-second) is the first event: none sent under the lock
        if controllable:
            def read_gain() -> None:
                from .audio.scarlett2_gain import read_gain as _read
                gain = _read(channel)
                if check is self._sound_check and gain is not None:
                    # Read: the device answers, so its Auto Gain can run too.
                    self._emit_sound_check(gain_db=gain, auto_gain_available=True)
            threading.Thread(target=read_gain, name="sound-check-gain", daemon=True).start()

    def _stop_sound_check(self) -> None:
        check, self._sound_check = self._sound_check, None
        if self._auto_gain_cancel is not None:
            self._auto_gain_cancel.set()
            self._auto_gain_cancel = None
        if check is not None:
            check.stop()
            self._sound_check_status = {"active": False}
            # Off the record lock, which the caller holds.
            threading.Thread(target=self._emit, args=("sound_check_status", {"active": False}),
                             name="sound-check-end", daemon=True).start()

    def get_sound_check_status(self) -> dict:
        return dict(self._sound_check_status)

    def start_auto_gain(self) -> None:
        from .audio.scarlett2_gain import run_auto_gain
        with self._record_lock:
            check = self._sound_check
            if check is None:
                raise BackendError("No sound check is running: identify an instrument first.")
            if self._auto_gain_cancel is not None:
                self._auto_gain_cancel.set()  # pressed again: cancel it
                return
            if not self._sound_check_status.get("auto_gain_available"):
                raise BackendError("This input's gain can't be set from here: only a Scarlett 4i4's inputs 1 and 2.")
            cancel = threading.Event()
            self._auto_gain_cancel = cancel
            check.paused = True
        self._emit_sound_check(auto_gain={"phase": "running", "elapsed_s": 0.0, "ok": None,
                                          "message": "Auto Gain: play your loudest part"})

        def progress(elapsed: float) -> None:
            if check is self._sound_check:
                self._emit_sound_check(auto_gain={"phase": "running", "elapsed_s": round(elapsed, 1), "ok": None,
                                                  "message": "Auto Gain: play your loudest part"})

        def run() -> None:
            result = run_auto_gain(check.channel, cancel, progress)
            print(f"takeloom: Auto Gain on input {check.channel}: {result.status}: {result.message}")
            with self._record_lock:
                if self._auto_gain_cancel is cancel:
                    self._auto_gain_cancel = None
                current = check is self._sound_check
                if current:
                    check.restart()  # what was heard before was at the old gain
                    check.paused = False
            if current:
                changes = {"auto_gain": {"phase": "done", "elapsed_s": None, "ok": result.ok,
                                         "message": result.message, "short": result.short}}
                if result.gain_db is not None:
                    changes["gain_db"] = result.gain_db
                self._emit_sound_check(**changes)

        threading.Thread(target=run, name="auto-gain", daemon=True).start()

    # --- Video check (this machine's hardware) ---

    def start_video_check(self, req: StartRecordingRequest) -> None:
        with self._record_lock:
            if (
                self._active_latency_test is not None
                or self._active_video_check is not None
                or self._active_session is not None
                or self._active_instrument_test is not None
                or self._active_detect_all is not None
                or self._active_auto_detect is not None
            ):
                raise BackendError("Another recording is already in progress.")
            self._close_active_monitor()  # always opens its own engine, never reuses the ambient one

            config = self.get_config()
            project = self._open_project(req.project_name)

            inst = config.get_instrument(req.instrument_name)
            if inst is None:
                raise BackendError(f"Instrument '{req.instrument_name}' not found.")

            if not (0 <= req.track_index < len(project.setlist.tracks)):
                raise BackendError("Invalid track selection.")
            track = project.setlist.tracks[req.track_index]
            track = self._resolve_filter_slot(config, track, inst.full_name)

            backing_path = project.backing_tracks_dir / track.backing_track
            if track.inspiration_track_id and not backing_path.exists():
                from .inspiration import InspirationError, download_inspiration_track
                self._emit("video_check_status", {"status": f"Downloading '{track.name}'..."})
                try:
                    download_inspiration_track(track, backing_path, config)
                except InspirationError as e:
                    raise BackendError(str(e)) from e

            try:
                import sounddevice as sd  # noqa: F401 — just confirms it's importable before real work starts
            except Exception as e:
                raise BackendError(_sounddevice_unavailable_message(e)) from e

            # Video Check is played the same way a real take is, so it
            # always runs Recording Monitoring (zero-latency hardware
            # direct monitor for the instrument) regardless of whatever
            # the Record page's monitoring_mode toggle is currently set
            # to — see get_monitoring_mode()/set_monitoring_mode() —
            # hence monitor_instrument=False unconditionally here.
            # instrument_volume=1.0 (not the instrument's own saved dial
            # level) — same unity-gain default the original inline
            # AudioEngine(...) construction here left implicit, since
            # Video Check has no Instrument Volume dial of its own to
            # reflect; the hardware-monitor mirror below matches with a
            # flat 100% for the same reason.
            engine, midi_input, input_info = self._build_engine_for_instrument(
                config, inst, monitor_instrument=False, instrument_volume=1.0,
            )
            self._apply_hardware_direct_monitor(input_info, True, 100)

            # Same non-destructive trim treatment as _load_track_locked —
            # see that method's comment for why.
            song_trim_start = round(track.trim_start_seconds * config.sample_rate)
            song_trim_end = round(track.trim_end_seconds * config.sample_rate)

            if backing_path.exists():
                from .vault import load_backing_tuning
                engine.mixer.add_source(
                    "backing", backing_path, volume=self._backing_volume / 100.0,
                    trim_frames=song_trim_start, trim_end_frames=song_trim_end,
                    pitch_cents=load_backing_tuning(Path(config.session_vault_path), track.backing_track),
                )

            from .take_alignment import take_offset_frames
            for other_inst, take_info in track.preferred_takes.items():
                if other_inst.lower() == inst.label.lower():
                    continue
                take_path = project.completed_takes_dir / take_info.filename
                if take_path.exists():
                    effective_vol = take_info.volume * (self._takes_volume / 100.0)
                    engine.mixer.add_source(
                        f"take:{other_inst}", take_path, volume=effective_vol,
                        trim_frames=take_offset_frames(take_info, song_trim_start, config.sample_rate),
                        trim_end_frames=song_trim_end,
                        compressor_settings=config.compressor_for_label(other_inst),
                    )

            work_dir = ensure_dir(Path(tempfile.gettempdir()) / "takeloom_video_check")
            take_path = work_dir / "instrument.flac"
            video_raw = work_dir / "video_raw.mp4"
            mix_flac = work_dir / "mix.flac"
            final_video = work_dir / "result.mp4"

            engine.start()
            engine.mixer.reset()
            engine.mixer.set_playing(True)
            engine.start_recording(take_path)
            engine.set_on_song_end(self._on_video_check_naturally_ended)

            # Video check uses the program camera, the one the video-ui is
            # showing (unlike the latency test, which lets the operator pick
            # one to test), and captures it through the exact same
            # _open_video_recorder() path a real take does — so what you see
            # played back afterward is a true preview of production
            # quality/behavior, not a separate approximation.
            video_recorder = self._open_video_recorder(self._resolve_program_camera(), video_raw)
            if video_recorder is not None:
                engine.start_mix_recording(mix_flac)

            self._active_video_check = _ActiveVideoCheck(
                engine=engine, video_recorder=video_recorder, take_path=take_path,
                video_raw=video_raw if video_recorder else None,
                mix_flac=mix_flac if video_recorder else None,
                final_video=final_video if video_recorder else None,
                midi_input=midi_input,
            )
            self._emit("video_check_status", {
                "phase": "recording",
                "status": f"Video check — playing '{track.name}'...",
                "track_name": track.name,
            })

    def stop_video_check(self) -> None:
        with self._record_lock:
            active = self._active_video_check
            if active is None:
                raise BackendError("No video check in progress.")
            self._active_video_check = None
            self._finish_video_check(active)

    def _on_video_check_naturally_ended(self) -> None:
        with self._record_lock:
            active = self._active_video_check
            if active is None:
                return
            self._active_video_check = None
            self._finish_video_check(active)

    def _finish_video_check(self, active: "_ActiveVideoCheck") -> None:
        """Tear down an in-progress video check. Called with self._record_lock
        held and self._active_video_check already cleared."""
        active.engine.set_on_song_end(None)
        active.engine.stop_recording()
        active.engine.mixer.set_playing(False)
        active.engine.stop()
        if active.midi_input is not None:
            active.midi_input.close()
        self._start_monitoring_locked()
        if active.video_recorder:
            active.video_recorder.stop()
            self._preview.resume()

        if active.video_recorder and active.video_raw and active.mix_flac and active.final_video:
            from .video.capture import mux_video_audio
            video_offset_ms = self.get_config().video_latency_compensation_ms
            ok = mux_video_audio(
                active.video_raw, active.mix_flac, active.take_path, active.final_video,
                video_offset_ms=video_offset_ms,
            )
            active.video_raw.unlink(missing_ok=True)
            active.mix_flac.unlink(missing_ok=True)
            active.take_path.unlink(missing_ok=True)
            if not ok:
                self._emit("video_check_status", {"phase": "idle", "status": "Video mux failed."})
                raise BackendError("Could not combine video and audio.")
            self._emit("video_check_status", {
                "phase": "idle",
                "status": "Video check recorded — review it, then close the window to discard it.",
                "result_path": str(active.final_video),
                "has_video": True,
            })
        else:
            self._emit("video_check_status", {
                "phase": "idle",
                "status": "Video check recorded — review it, then close the window to discard it.",
                "result_path": str(active.take_path),
                "has_video": False,
            })

    # --- round-trip latency (take_alignment.py, audio/latency_measure.py) ---

    def _session_latency(self, config: StudioConfig, inst, input_info, engine) -> tuple[int, str]:
        """(frames, source) every take of a session on `engine` is cut later
        by. An analog input: this setup's measurement, else PortAudio's
        estimate of the round trip (said so on screen: measure it). A MIDI
        instrument: the output latency alone — its audio is made inside the
        engine the moment a note arrives, so only the way out is late."""
        reported_in, reported_out = engine.reported_latency_frames
        if inst.is_midi:
            return reported_out, "reported output (MIDI)"
        from .take_alignment import measurement_for
        m = measurement_for(self._config_path, input_info.device, config.output_device,
                            config.sample_rate, config.buffer_size)
        if m is not None:
            return int(m["round_trip_frames"]), "measured"
        # Not measured: this machine's old hand-tuned value if it has one
        # (what its takes were lined up by before), else the driver's
        # estimate, which usually leaves some of the delay out.
        if config.latency_compensation_ms > 0:
            frames = int(round(config.latency_compensation_ms / 1000.0 * config.sample_rate))
            source, what = "hand-set (not measured)", "this machine's hand-set latency"
        else:
            frames = reported_in + reported_out
            source, what = "reported (not measured)", "the driver's estimate"
        self._emit("recording_status", {
            "status": f"Latency isn't measured for {input_info.device} at {config.sample_rate} Hz / "
                      f"{config.buffer_size} buffer — lining takes up with {what} "
                      f"({frames / config.sample_rate * 1000:.1f} ms). "
                      "Measure it: Recording Devices → Latency, or 'takeloom measure-latency'.",
        })
        return frames, source

    def latency_status(self) -> list[dict]:
        """For each input label (analog), its device's latency for the
        current sample rate/buffer: {"label", "device", "measured": entry or
        None}. What the Recording Devices page shows."""
        from .take_alignment import measurement_for
        config = self.get_config()
        out = []
        for il in config.input_labels:
            out.append({
                "label": il.label, "device": il.device, "channel": il.channel,
                "measured": measurement_for(self._config_path, il.device, config.output_device,
                                            config.sample_rate, config.buffer_size),
            })
        return out

    def measure_latency(self, input_label: str) -> dict:
        """Measure this node's round-trip latency through `input_label`'s
        input (best with a cable from an output into it) and save it for
        the current audio setup. Blocks for about five seconds — call it
        off the UI thread. Raises BackendError saying what went wrong."""
        import sounddevice as sd

        from .audio.devices import resolve_device
        from .audio.latency_measure import LatencyMeasureError, measure_round_trip
        from .take_alignment import save_measurement
        config = self.get_config()
        il = config.resolve_input(input_label)
        if il is None:
            raise BackendError(f"Input label '{input_label}' not found.")
        with self._record_lock:
            if any(a is not None for a in (
                self._active_session, self._active_video_check, self._active_latency_test,
                self._active_instrument_test, self._active_detect_all, self._active_auto_detect,
            )):
                raise BackendError("Something else is using the audio interface — finish it first.")
            out_dev = resolve_device(sd, config.output_device, "output")
            if config.output_device and out_dev is None:
                raise BackendError(f"Output device '{config.output_device}' not found.")
            in_dev = resolve_device(sd, il.device, "input")
            if in_dev is None:
                raise BackendError(f"Input device '{il.device}' not found — is it plugged in and on?")
            in_info = sd.query_devices(in_dev, "input")
            if il.channel > in_info["max_input_channels"]:
                raise BackendError(f"{il.device} has no input channel {il.channel}.")
            out_info = sd.query_devices(out_dev, "output")
            self._close_active_monitor()
            self._active_latency_test = _ActiveLatencyMeasure()
        kwargs = {
            "sample_rate": config.sample_rate, "buffer_size": config.buffer_size,
            "input_device": in_dev, "output_device": out_dev,
            "input_channels": max(il.channel, 1), "monitor_channel": il.channel - 1,
            # Every output plays the test signal (no speaker/headphone
            # split): whichever the cable or mic is on hears it.
            "output_channels": _output_layout(config, out_info)["output_channels"],
        }
        try:
            # The 4i4's direct monitor off, so a cable loop can't feed back.
            self._apply_hardware_direct_monitor(None, False, 0)
            result = measure_round_trip(kwargs, f"{il.label} ({il.device} input {il.channel})")
        except LatencyMeasureError as e:
            raise BackendError(str(e)) from e
        except Exception as e:  # noqa: BLE001 — the device refusing to open, mostly
            raise BackendError(f"Couldn't measure latency on {il.device}: {type(e).__name__}: {e}") from e
        finally:
            with self._record_lock:
                self._active_latency_test = None
                self._start_monitoring_locked()
        entry = save_measurement(self._config_path, il.device, config.output_device, config.sample_rate,
                                 config.buffer_size, {
                                     "round_trip_frames": result.round_trip_frames,
                                     "round_trip_ms": result.round_trip_ms,
                                     "spread_ms": result.spread_ms, "heard": result.heard,
                                     "correlation": result.correlation,
                                     "reported_ms": round(sum(result.reported_frames) / config.sample_rate * 1000, 2),
                                     "input_label": il.label,
                                 })
        self._emit("vault_status", {"status": f"Measured round-trip latency on {il.device}: "
                                              f"{result.round_trip_ms:.2f} ms (spread {result.spread_ms:.2f} ms)."})
        return entry

    # --- continuous multi-track session recording (this machine's hardware) ---

    def _log_session_event(
        self, event_type: str, details: str = "",
        frame: int | None = None, track_index: int | None = None, track_name: str = "",
        camera: str = "",
    ) -> "_SessionEvent | None":
        session = self._active_session
        if session is None:
            return None
        synth_voice = ""
        if session.inst.is_midi:
            from .audio.synth import DEFAULT_SYNTH_VOICE
            synth_voice = session.inst.synth_voice or DEFAULT_SYNTH_VOICE
        event = _SessionEvent(
            timestamp=timestamp_now() - session.session_start,
            wall_time=wall_timestamp(),
            event_type=event_type,
            details=details,
            frame=frame,
            track_index=track_index,
            track_name=track_name,
            instrument=session.inst.full_name,
            instrument_label=session.inst.label,
            input_label=session.inst.input_label,
            synth_voice=synth_voice,
            camera=camera,
        )
        session.events.append(event)
        if session.stream_switcher is not None:
            # The live stream's footer follows the song (live_footer.py).
            from .video.live_footer import footer_parts
            session.stream_switcher.set_footer_parts(*footer_parts(
                session.musician, session.inst.full_name, session.events))
            session.stream_switcher.playback_changed()  # a song loaded, ended or skipped: the insets follow
        # Written to disk on every event, not just once at clean session
        # end — session_log.json used to only exist at all once
        # _end_session ran, so a crash (power loss, the process being
        # killed) mid-session lost the *entire* event log, even though
        # the audio itself was very likely still fine on disk: with
        # nothing to replay, process_session had nothing to work from.
        # Infrequent enough (song-transition-level events, never the
        # audio callback) that writing here costs nothing that matters,
        # and _save_session_log already builds its dict fresh from
        # `session` every time, so it's already safe to call mid-session.
        self._save_session_log(session)
        return event

    def begin_session(self, project_name: str, instrument_name: str) -> None:
        with self._record_lock:
            self._begin_session_locked(project_name, instrument_name)
            session = self._active_session
            self._emit("recording_status", {
                "phase": "waiting",
                "status": f"Session started for '{session.inst.full_name}' in '{session.project.name}'.",
            })

    def _create_youtube_broadcast(self, config: StudioConfig, project: Project, inst) -> str | None:
        """Best-effort: title/describe and bind a fresh YouTube broadcast
        to the configured stream key via the Data API (see youtube_api.py),
        rendering the user's own title/description templates (Streaming
        tab) instead of whatever title (or none) was left on that stream
        key from last time. Returns the new broadcast's id (for
        _complete_youtube_broadcast at session end), or None on any
        failure — which never blocks the RTMP stream itself, just leaves
        its title/description alone."""
        from .youtube_api import (
            YouTubeAPIError, create_and_bind_broadcast, find_stream_id, refresh_access_token, render_stream_template,
        )
        try:
            access_token = refresh_access_token(
                config.youtube_oauth_client_id, config.youtube_oauth_client_secret, config.youtube_oauth_refresh_token,
            )
            stream_id = find_stream_id(access_token, config.youtube_stream_key)
            template_values = dict(
                studio=config.studio_name, studio_location=config.studio_location,
                musician=inst.musician or config.studio_musician, project=project.name, instrument=inst.full_name,
            )
            title = render_stream_template(config.youtube_title_template, **template_values)
            description = render_stream_template(config.youtube_description_template, **template_values)
            broadcast_id = create_and_bind_broadcast(
                access_token, stream_id, title, description, config.youtube_broadcast_visibility,
                license=config.youtube_broadcast_license,
            )
            # The broadcast id is proof YouTube actually accepted the create
            # + bind calls (an HTTPError anywhere in that chain would have
            # been caught below instead), not just that we made the request.
            self._emit("streaming_status", {
                "status": f'YouTube accepted the broadcast request — titled "{title}" (id {broadcast_id}).',
            })
            return broadcast_id
        except YouTubeAPIError as e:
            self._emit("streaming_status", {"status": f"Streaming live, but the YouTube API rejected the title request: {e}"})
            return None

    def _stream_playback_state(self, session: "_ActiveSession") -> dict:
        """What the session's playing, for the vault's stream insets
        (phone_camera/vault_stream.py's set_playback_source): the song,
        whether it's playing and where, and every other instrument's take
        playing with it, each with its own time at the song's 0:00. Read
        off the stream's own thread."""
        track, engine = session.current_track, session.engine
        if track is None:
            return {"song": None, "playing": False, "position_s": 0.0, "takes": []}
        takes = session.stream_takes.get(track.name)
        if takes is None:
            config = self.get_config()
            takes = [
                {"label": spec.name[len("take:"):], "filename": spec.path.name,
                 "offset_s": spec.trim_frames / config.sample_rate}
                for spec in self._track_mix_specs(session.project, session.inst, track, config)
                if spec.name.startswith("take:")
            ]
            session.stream_takes[track.name] = takes
        rate = engine.mixer.sample_rate or 48000
        # For the on-screen credits (the vault's credits.py): the album is
        # the setlist the song is filed in.
        album = track.origin_setlist or (session.project.name if session.project.name != SESSION_SETLIST else "")
        return {"song": track.name, "playing": bool(session.playing and engine.mixer.is_playing),
                "position_s": engine.mixer.position / rate, "takes": takes,
                "musician": session.musician, "instrument": session.inst.full_name, "album": album,
                "duration_s": track.duration_seconds or None}

    def _complete_youtube_broadcast(self, config: StudioConfig, broadcast_id: str) -> None:
        """Best-effort: end a session's bound broadcast right away instead
        of leaving it for YouTube's own stream-health timeout to notice the
        RTMP connection dropped. Never raises — even on failure, YouTube's
        own timeout still ends it a little later regardless."""
        from .youtube_api import YouTubeAPIError, refresh_access_token, transition_broadcast
        try:
            access_token = refresh_access_token(
                config.youtube_oauth_client_id, config.youtube_oauth_client_secret, config.youtube_oauth_refresh_token,
            )
            transition_broadcast(access_token, broadcast_id, "complete")
            self._emit("streaming_status", {"status": f"YouTube accepted the request to end broadcast {broadcast_id}."})
        except YouTubeAPIError as e:
            self._emit("streaming_status", {"status": f"Couldn't tell YouTube to end broadcast {broadcast_id}: {e}"})

    def _begin_session_locked(self, project_name: str, instrument_name: str) -> None:
        """begin_session()'s body, for start_recording()'s auto-open (which
        already holds self._record_lock and words its own status). Opens the
        continuous session capture: audio stream + session recorder, the
        session video if a camera's configured, and the event log."""
        if (
            self._active_latency_test is not None
            or self._active_video_check is not None
            or self._active_session is not None
            or self._active_instrument_test is not None
            or self._active_detect_all is not None
            or self._active_auto_detect is not None
        ):
            raise BackendError("Another recording is already in progress.")
        if project_name != SESSION_SETLIST:
            raise BackendError(f"Sessions play {SESSION_SETLIST!r}, made by the vault as they open.")
        # Filled before anything's torn down, so "nothing to play" leaves
        # monitoring as it was.
        self._fill_session_setlist(self.get_config(), instrument_name,
                                   lambda msg: self._emit("recording_status", {"status": msg}))
        self._check_open_cancelled()
        self._close_active_monitor()  # always opens its own engine, never reuses the ambient one

        config = self.get_config()
        # Changes made on the vault's web UI (a song's preferred take, its
        # trim; the compressor settings) into the setlists/config before this session reads them — part of
        # the session-open prefetch, never mid-session. Best-effort.
        from .vault import remote_vault
        client = remote_vault(config)
        if client is not None:
            try:
                self._apply_vault_setlist_edits(
                    config, client, lambda msg: self._emit("recording_status", {"status": msg}))
            except Exception as e:  # noqa: BLE001
                print(f"takeloom: couldn't catch up on the vault's web UI changes: {type(e).__name__}: {e}")
            try:
                self._pull_vault_compressor_settings(
                    config, client, lambda msg: self._emit("recording_status", {"status": msg}))
            except Exception as e:  # noqa: BLE001
                print(f"takeloom: couldn't get the compressor settings from the vault: {type(e).__name__}: {e}")
            try:
                self._share_inspiration_settings(
                    config, client, lambda msg: self._emit("recording_status", {"status": msg}))
            except Exception as e:  # noqa: BLE001
                print(f"takeloom: couldn't share the inspiration server with the vault: {type(e).__name__}: {e}")
            try:
                self._pull_vault_streaming_settings(
                    config, client, lambda msg: self._emit("recording_status", {"status": msg}))
            except Exception as e:  # noqa: BLE001
                print(f"takeloom: couldn't get the streaming settings from the vault: {type(e).__name__}: {e}")
        project = self._open_project(project_name)
        # Best-effort: pulls back anything "remote" vault mode pruned
        # locally after an earlier session — see vault.py. A no-op in
        # "local"/"both" modes, where nothing's ever missing, and never
        # blocks the session from starting if a download fails.
        self._check_open_cancelled()
        from .vault import ensure_setlist_files_local
        ensure_setlist_files_local(
            config, project, log=lambda msg: self._emit("recording_status", {"status": msg}),
            should_stop=self._cancel_session_open.is_set,
        )
        self._check_open_cancelled()
        inst = config.get_instrument(instrument_name)
        if inst is None:
            raise BackendError(f"Instrument '{instrument_name}' not found.")
        # A session is for one known instrument — once it ends, ambient
        # monitoring resumes on just that one, not every input.
        self._monitor_all_inputs = False

        # All the setlist's network/heavy-disk work (song-set draws +
        # backing-track downloads) up front, before any capture hardware is
        # touched — so nothing mid-session hits the inspiration server or
        # writes a big file while audio/video is live. See _prefetch_
        # setlist_locked; best-effort, never blocks the session start.
        prefetched_picks, queued_picks, shuffle_plan = self._prefetch_setlist_locked(project, inst, config)
        self._check_open_cancelled()
        shuffle_from = min(project.setlist.shuffle_from, len(project.setlist.tracks)) \
            if project.setlist.shuffle_minutes else len(project.setlist.tracks)
        # Then every song's audio, decoded and processed now, before the
        # audio engine starts — no song change mid-session processes any.
        # In the order they'll play (what doesn't fit in memory is last).
        prepared_audio = self._prepare_session_audio_locked(project, inst, config, [
            *(entry
              for index, slot in enumerate(project.setlist.tracks[:shuffle_from])
              for entry in (
                  ([prefetched_picks[index], *queued_picks.get(index, [])] if index in prefetched_picks else [])
                  if slot.is_inspiration_filter else [slot]
              )),
            *(entry for _, entry in shuffle_plan),
        ])
        # The last chance to call it off before anything's recorded.
        self._check_open_cancelled()

        try:
            import sounddevice as sd  # noqa: F401 — just confirms it's importable before real work starts
        except Exception as e:
            raise BackendError(_sounddevice_unavailable_message(e)) from e

        # Only a real recording session captures raw MIDI alongside the
        # audio — see audio/midi_log.py and _end_session below. None for
        # an analog instrument; _build_engine_for_instrument ignores it
        # entirely in that case.
        midi_log = None
        if inst.is_midi:
            from .audio.midi_log import MidiEventLog
            midi_log = MidiEventLog()

        engine, midi_input, input_info = self._build_engine_for_instrument(
            config, inst, monitor_instrument=self._monitoring_mode == "production", midi_log=midi_log,
        )
        try:
            self._apply_hardware_direct_monitor(
                input_info, self._monitoring_mode == "recording", inst.instrument_volume,
            )
            engine.start()
        except Exception:
            if midi_input is not None:
                midi_input.close()
            raise
        latency_frames, latency_source = self._session_latency(config, inst, input_info, engine)

        # Best-effort, testing-stage feature: continuously guesses which
        # configured instrument is actually playing from the live input's
        # frequency content, and surfaces it via "instrument_detected" so
        # the Record tab can show it — purely informational for now, does
        # not touch `inst`/session metadata. See audio/instrument_classifier.py.
        if config.instruments:
            from .audio.instrument_classifier import InstrumentClassifier

            def _on_instrument_detected(name: str, confidence: float) -> None:
                self._emit("instrument_detected", {"instrument": name, "confidence": confidence})

            classifier = InstrumentClassifier(config.sample_rate, config.instruments, _on_instrument_detected)
            engine.set_instrument_sink(classifier.process_block)

        session_name = wall_timestamp().replace(":", "-").replace(" ", "_")
        from .vault import vault_session_dir
        # inst.label (e.g. "electric-bass-fretless"), not inst.full_name
        # (e.g. "Ibanez SDGR fretless") — the directory name is cosmetic
        # only (see correct_session_instrument's docstring: nothing reads
        # it back out, every real lookup goes through session_log.json's
        # own instrument/instrument_label fields), but the label is the
        # shorter, filesystem-friendlier, and more useful-at-a-glance of
        # the two for browsing the vault directly.
        session_dir = ensure_dir(vault_session_dir(config, project.name, f"{session_name}_{inst.label}"))
        session_flac = session_dir / "session.flac"
        engine.start_session_recording(session_flac)

        video_recorder = None
        session_video_raw = session_mix_flac = None
        video_start_wall_time = None
        mix_start_frame = 0
        mix_start_ns = None
        stream_switcher = None
        youtube_broadcast_id = None
        phone_mix_start_ns = None
        preview_paused = False
        from .video.capture import VideoRecorder, ffmpeg_available
        # Cameras are a set: every connected, visible camera records its own
        # whole-session video the same way (below), and none is special.
        self._claim_phones()
        cameras = self.session_cameras()

        def pause_preview() -> None:
            # Local cameras go to ffmpeg exclusively; the preview keeps
            # going through each recorder's tee'd frames instead. A phone's
            # preview frames keep coming from the phone itself.
            nonlocal preview_paused
            if not preview_paused:
                preview_paused = True
                self._preview.pause()
                self._emit("preview_paused", {})

        # The live stream is made on the vault (its live_stream.py), from the
        # phones' live feeds that already go there: this machine sends its
        # mix and what to show (phone_camera/vault_stream.py).
        # A dry run (the vault's Streaming page) needs no stream key: nothing's sent anywhere.
        stream_somewhere = bool(config.youtube_stream_key or config.streaming_dry_run)
        if config.streaming_enabled and stream_somewhere and cameras and self._phone_hub is not None:
            from .phone_camera.vault_stream import VaultStream
            from .streaming import youtube_rtmp_url
            from .video.live_footer import footer_parts
            stream_switcher = VaultStream(
                self._phone_hub, config.vault_server, config.vault_server_token, self.hostname(), session_dir.name,
                [*([youtube_rtmp_url(config.youtube_stream_key)] if config.youtube_stream_key else []),
                 *(t.strip() for t in config.streaming_extra_targets if t.strip())],
                sample_rate=config.sample_rate, channels=engine.mix_channels,
                width=config.streaming_video_width, bitrate_kbps=config.streaming_bitrate_kbps,
                program=self._resolve_program_camera(cameras), labels=dict(cameras),
                footer=footer_parts(inst.musician or config.studio_musician, inst.full_name, [], wall_timestamp()),
                on_status=lambda status, active: self._emit("streaming_status", {"status": status, "active": active}),
            )
            # Bind a freshly titled broadcast before the stream starts, so
            # it's in place once data flows (see _create_youtube_broadcast).
            # Best-effort: titling failing never blocks the stream itself.
            if (
                not config.streaming_dry_run
                and config.youtube_oauth_client_id
                and config.youtube_oauth_client_secret
                and config.youtube_oauth_refresh_token
            ):
                youtube_broadcast_id = self._create_youtube_broadcast(config, project, inst)
            if not stream_switcher.start():
                stream_switcher = None
        elif config.streaming_enabled and stream_somewhere:
            self._emit("streaming_status", {
                "status": "Streaming needs the vault's Takeloom Camera phones: pair this machine with the vault "
                          "(Studio Setup) and connect a phone." if self._phone_hub is None else
                          "Streaming needs a camera: connect a Takeloom Camera phone to the vault.",
                "active": False,
            })
        elif config.streaming_enabled:
            # Asked to stream, but nowhere to send it: say so, and record anyway.
            self._emit("streaming_status", {
                "status": "Not streaming: the vault's Streaming page has no YouTube stream key (and Dry run is "
                          "off). Recording without streaming.",
                "active": False,
            })

        # Every camera, each into its own raw file (a phone's own
        # full-quality recording is uploaded afterwards), then the mix: the
        # timeline processing lines each camera's video up against
        # (phone_camera/sync.py). The session log's "extra_cameras" lists
        # them all (the name is from when one camera was special).
        extra_cameras: list[_ExtraCameraRecording] = []
        for index, (device, label) in enumerate(cameras, start=1):
            stem = _camera_file_stem(index, label)
            raw_file, final_file = f"{stem}_raw.mp4", f"{stem}.mp4"
            if is_phone_device(device):
                device_id = phone_device_id(device)
                if self._phone_hub is None or self._phone_hub.camera(device_id) is None:
                    self._emit("recording_status", {
                        "status": f"{label or 'Takeloom Camera'} isn't connected — recording this session without it.",
                    })
                    continue
                # The vault records its live feed and takes its upload
                # (phone_camera/vault_hub.py's VaultPhoneRecorder).
                upload_file = f"{stem}_phone.mp4"
                recorder = self._phone_hub.recorder(device_id, session_dir.name, raw_file, upload_file)
                if recorder.start():
                    extra_cameras.append(_ExtraCameraRecording(
                        device, label, recorder, raw_file, final_file, upload_file,
                    ))
            elif ffmpeg_available():
                pause_preview()
                recorder = VideoRecorder(
                    device, session_dir / raw_file,
                    on_preview_frame=lambda jpeg, d=device: self._preview.push_external_frame(d, jpeg),
                    on_full_frame=lambda jpeg, d=device: self._preview.push_full_frame(d, jpeg),
                )
                if recorder.start():
                    extra_cameras.append(_ExtraCameraRecording(device, label, recorder, raw_file, final_file))
        if extra_cameras:
            # Where the mix/video timeline begins on the session-audio
            # timeline: splicing maps take frames onto each video with this
            # (see _save_session_log / processing/splicer.py).
            session_mix_flac = session_dir / "session_mix.flac"
            mix_start_frame = engine.session_frames
            # And the same without the backing track: what's published (the
            # vault's edit.py), as the live stream never has it either.
            engine.start_mix_recording(session_mix_flac, session_dir / CLEAN_MIX_FLAC)
            mix_start_ns = time.monotonic_ns()
            video_start_wall_time = wall_timestamp()
        if preview_paused and video_recorder is None and not any(
            not is_phone_device(c.device) for c in extra_cameras
        ):
            # Paused for a local camera that then didn't start.
            preview_paused = False
            self._preview.resume()
            self._emit("preview_resumed", {})

        if stream_switcher is not None and any(is_phone_device(c.device) for c in extra_cameras):
            engine.set_stream_sink(stream_switcher.push_audio)
            self._emit("streaming_status", {"status": "Streaming live to YouTube from the vault.", "active": True})
        elif stream_switcher is not None:
            # No phone actually started: nothing the vault can stream.
            stream_switcher.stop()
            stream_switcher = None
            if youtube_broadcast_id is not None:
                # RTMP data never flows, so enableAutoStart never fires —
                # without this the broadcast would sit orphaned in YouTube
                # Studio forever instead of ending itself.
                self._complete_youtube_broadcast(config, youtube_broadcast_id)
                youtube_broadcast_id = None
            self._emit("streaming_status", {"status": "No phone started recording, so nothing is streaming.",
                                            "active": False})

        engine.set_on_song_end(self._on_song_naturally_ended)
        self._active_session = _ActiveSession(
            engine=engine, project=project, inst=inst, midi_input=midi_input, session_dir=session_dir,
            session_start=timestamp_now(),
            musician=inst.musician or config.studio_musician,
            studio_name=config.studio_name, studio_location=config.studio_location,
            session_flac=session_flac, session_video=session_dir / "session_video.mp4",
            video_recorder=video_recorder, session_video_raw=session_video_raw,
            session_mix_flac=session_mix_flac, video_start_wall_time=video_start_wall_time,
            mix_start_frame=mix_start_frame, stream_switcher=stream_switcher,
            youtube_broadcast_id=youtube_broadcast_id,
            phone_mix_start_ns=phone_mix_start_ns,
            extra_cameras=extra_cameras, mix_start_ns=mix_start_ns, preview_paused=preview_paused,
            resolved_filter_picks=prefetched_picks,
            queued_filter_picks=queued_picks,
            shuffle_minutes=project.setlist.shuffle_minutes,
            shuffle_from=shuffle_from,
            shuffle_plan=shuffle_plan,
            prepared_audio=prepared_audio,
            midi_log=midi_log,
            latency_frames=latency_frames, latency_source=latency_source,
        )
        if stream_switcher is not None:
            session = self._active_session
            stream_switcher.set_playback_source(lambda: self._stream_playback_state(session))
        self._start_level_watch(self._active_session)
        self._log_session_event("session_start", f"instrument={inst.full_name}")
        if cameras:
            self._log_program_camera(self._active_session, self._resolve_program_camera(cameras), cameras)

    def _start_level_watch(self, session: "_ActiveSession") -> None:
        """Say so, in the headphones and on the Stream Deck, if the input
        clips or a song's being played with the gain far too low
        (audio/level_watch.py)."""
        from .audio.level_watch import LevelWatch

        def alert(kind: str, text: str) -> None:
            self._emit("level_alert", {"kind": kind, "status": text})
            self._emit("recording_status", {"status": "⚠ " + text})

        watch = LevelWatch(session.engine, lambda: session.playing and session.engine.mixer.is_playing, alert)
        session.level_watch = watch
        watch.start()

    def end_session(self) -> None:
        self._end_session(missing_ok=False)

    def end_session_for_exit(self) -> None:
        """The app is closing with a session open (or opening): end it as
        Stop does — the phones above all — but leave its processing to the
        next launch (which does a session left behind), rather than to a
        process lingering on with no window that a relaunch would race."""
        if self._session_opening:
            self._cancel_session_open.set()
        self._end_session(missing_ok=True, process=False)

    def _end_session(self, missing_ok: bool, process: bool = True) -> None:
        """Close the session: log the final events, finalize the continuous
        audio/video capture, save the log — all quick — then hand the heavy
        lifting (finding completed takes in the log and clipping them + their
        videos out of the recording) to a background thread, so the app is
        back to idle the moment recording stops. See _process_session()."""
        with self._record_lock:
            session = self._active_session
            if session is None:
                if missing_ok:
                    return
                raise BackendError("No session in progress.")

            if session.playing and session.current_track is not None:
                # Cut off mid-song: logged so post-processing can still keep
                # it if it ran long enough (see processing/splicer.py) —
                # otherwise it just never becomes a take.
                self._log_session_event(
                    "song_stopped", frame=session.engine.session_frames,
                    track_index=session.current_track_index, track_name=session.current_track.name,
                )
                session.engine.mixer.set_playing(False)
                session.playing = False
            self._commit_instrument_pitch_locked(session, self.get_config())
            self._log_session_event("session_end", frame=session.engine.session_frames)
            self._active_session = None
            if session.level_watch is not None:
                session.level_watch.stop()

            session.engine.set_on_song_end(None)
            session.engine.set_stream_sink(None)
            session.engine.set_instrument_sink(None)
            session.engine.stop()  # closes the stream and every recorder on it (session/mix)
            if session.midi_input is not None:
                session.midi_input.close()
            self._start_monitoring_locked()

            if session.stream_switcher:
                # The vault ends the stream.
                session.stream_switcher.stop()
                self._emit("streaming_status", {"status": "Stream ended.", "active": False})
            if session.video_recorder:
                if not session.video_recorder.stop():
                    self._emit("recording_status", {
                        "status": "Camera recording didn't stop cleanly (camera powered off?) — "
                                  "its video is kept up to the last couple of seconds.",
                    })
            for label in self._stop_extra_cameras(session):
                self._emit("recording_status", {
                    "status": f"{label} didn't stop cleanly (powered off?) — "
                              "its video is kept up to the last couple of seconds.",
                })
            if session.preview_paused:
                self._preview.resume()
                self._emit("preview_resumed", {})
            if session.youtube_broadcast_id is not None:
                self._complete_youtube_broadcast(self.get_config(), session.youtube_broadcast_id)

            if session.midi_log:
                # The whole session's raw MIDI performance, same spirit
                # (and same session-frame timeline) as session.flac —
                # processing/splicer.py slices a take's own range out of
                # this alongside its audio, so it can be revoiced later
                # (re-rendered through a different synth voice) without
                # re-recording. Quick (in-memory to file), so it belongs
                # here with the rest of the fast finalization, not the
                # background processing thread.
                from .audio.midi_log import write_midi_file
                write_midi_file(
                    session.midi_log.events(), session.engine.sample_rate, session.session_dir / "session_midi.mid",
                )

            self._save_session_log(session)
            if not process:
                return
            self._emit("recording_status", {
                "phase": "idle",
                "status": "Session ended — processing takes...",
                "processing": True,
            })

        # Non-daemon deliberately: if the app quits right after stopping, the
        # process lingers (headless) until the takes are safely spliced
        # rather than losing them. CLI/server exits join it explicitly — see
        # join_session_processing().
        self._processing_thread = threading.Thread(target=self._process_session, args=(session,))
        self._processing_thread.start()

    def join_session_processing(self, timeout: float | None = None) -> None:
        """Block until the most recent session's post-processing (take
        splicing/video clipping) finishes — for exits that want to report
        completion rather than silently linger (CLI `start-session`,
        `takeloom server` shutdown). No-op if nothing is processing."""
        thread = self._processing_thread
        if thread is not None:
            thread.join(timeout)

    @staticmethod
    def _stop_extra_cameras(session: "_ActiveSession") -> list[str]:
        """Stop every extra camera's recorder at once — each stop can take
        seconds (ffmpeg finalizing, a phone acknowledging), and they're
        independent. Returns the labels of any that didn't stop cleanly."""
        unclean: list[str] = []

        def stop(cam: "_ExtraCameraRecording") -> None:
            if not cam.recorder.stop():
                unclean.append(cam.label)

        threads = [threading.Thread(target=stop, args=(cam,), daemon=True) for cam in session.extra_cameras]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return unclean

    def _process_session(self, session: "_ActiveSession") -> None:
        """Replay the just-ended session's log and clip every completed take
        (and, with a camera, its video) out of the continuous recording,
        updating the setlist — the deferred work the live session never did.
        Runs on a background thread; a fresh session can already be recording
        while this grinds along on the old one's files.

        Its progress goes out as "recording_status" with `processing: True`
        and deliberately *no* `phase`: by the time most of it arrives a new
        session may well be open, and a stale "idle" here used to snap every
        client (and the Stream Deck) back to the idle layout mid-session.
        One last `processing: False` marks it finished."""
        try:
            self._process_session_steps(session.session_dir)
        finally:
            self._emit("recording_status", {"processing": False})

    def start_leftover_session_processing(self, session_dir: str) -> None:
        """Process a session a previous run left unprocessed (it crashed, or
        lost power) exactly as if it had just ended here, on the background
        processing thread. Its phones' recordings go to the vault whenever
        they upload, which lines them up there."""
        path = self._local_session_dir_path(session_dir)
        if path is None:
            raise BackendError(f"Session '{session_dir}' isn't available locally to process.")

        def run() -> None:
            self._processing_status(f"Processing the last session, which didn't get to finish ({path.name})...")
            try:
                self._process_session_steps(path)
            finally:
                self._emit("recording_status", {"processing": False})

        self._processing_thread = threading.Thread(target=run, name="leftover-session")
        self._processing_thread.start()

    def _processing_status(self, msg: str) -> None:
        self._emit("recording_status", {"status": msg, "processing": True})

    def _process_session_steps(self, session_dir: Path) -> None:
        """Process the session (processing/splicer.py), then send it and the
        takes it filed to the vault. Nothing waits for the phones'
        recordings: they upload to the vault, which lines each one up
        whenever it's there (cameras as sources: phone_camera/sources.py)."""
        from .processing.splicer import process_session
        from .vault import vault_encodes_videos
        config = self.get_config()
        status = self._processing_status
        defer_video = vault_encodes_videos(config, log=status)
        try:
            summary = process_session(session_dir=session_dir, config=config, defer_video=defer_video)
        except Exception as e:
            status(f"Session take processing failed: {e} — raw files kept in {session_dir}")
            return
        status(summary)

        # Only after splicing has safely pulled every completed take out
        # into its project — sync_and_maybe_prune can delete session_dir
        # entirely in "remote" vault mode, which splicing still needs to
        # read from above.
        from .vault import sync_and_maybe_prune
        with _session_upload_lock:
            uploaded = sync_and_maybe_prune(config, session_dir, log=status)
        # Then the takes it filed, its backing tracks, the metadata and the
        # setlists — and, under "Remote only", their local media removed,
        # unless a new session has opened meanwhile (it may need them).
        with _vault_sync_lock:
            self._sync_vault(config, log=status, prune=not self.is_session_active())
        if uploaded:
            self._report_levels(config, session_dir.name, status)
        from .video import render_jobs
        if not uploaded and render_jobs.pending(session_dir):
            # Left for the vault, but it never got the session: this
            # machine has the only copy, so its videos get made here after all.
            status("The vault didn't get this session, so its videos are being encoded here instead...")
            if render_jobs.run_locally(session_dir):
                status("Session videos encoded.")
            else:
                status(f"Session video encoding failed — raw files kept in {session_dir}")

    def _report_levels(self, config, session_name: str, status) -> None:
        """Once the vault has the session: how loud it was recorded (the
        vault measures it: its levels.py), and a warning if it was
        clipped, very quiet, noisy or far off the instrument's usual."""
        from .vault import remote_vault
        client = remote_vault(config)
        if client is None or self.is_session_active():
            return  # a new session's open: no network work now (its page on the vault says it all)
        status("Measuring the session's recording level on the vault...")
        levels = client.session_levels(session_name)
        if not levels or levels.get("lufs") is None:
            return
        problems = levels.get("problems") or []
        if problems:
            status("⚠ Levels: " + "; ".join(str(p.get("title") or "") for p in problems)
                   + ". What you can do about it is on this session's page on the vault (Levels).")
        else:
            status(f"Levels fine: recorded at {levels['lufs']:.1f} LUFS, played {levels.get('gain_db') or 0:+.1f} dB "
                   "in the vault's mixer to match the other instruments.")

    def is_session_active(self) -> bool:
        return self._active_session is not None

    # --- retrying failed session uploads ---

    def _busy_with_a_session(self) -> bool:
        thread = self._processing_thread
        return self._active_session is not None or (thread is not None and thread.is_alive())

    def retry_session_uploads(self) -> int:
        """Upload every processed session still waiting here for the remote
        vault (vault.sessions_awaiting_upload) — one whose upload failed
        (the vault was down, the network dropped...). Only while no session
        is open or being processed, and giving way (mid-file, if need be)
        the moment one opens: no network work mid-session. Reported through
        the "vault_status" event (the server log), never "recording_status",
        whose phase changes mean something to the recording UI. Returns how
        many uploads succeeded."""
        if self._busy_with_a_session():
            return 0
        config = self.get_config()
        from .vault import sessions_awaiting_upload, sync_and_maybe_prune
        log = lambda msg: self._emit("vault_status", {"status": msg})  # noqa: E731
        done = 0
        with _session_upload_lock:
            waiting = sessions_awaiting_upload(config)
            if waiting:
                log(f"Retrying the vault upload of {len(waiting)} session(s) left on this machine...")
            for session_dir in waiting:
                if self._busy_with_a_session():
                    log("Upload retry paused: a session opened. It'll carry on once it's over.")
                    break
                if sync_and_maybe_prune(config, session_dir, log=log, should_stop=self._busy_with_a_session):
                    done += 1
            if done:
                with _vault_sync_lock:
                    self._sync_vault(config, log=log, prune=not self._busy_with_a_session())
        if not done and not self._busy_with_a_session() and self._vault_changed_on_web(config):
            # Something changed on the vault's web UI (a take picked, a
            # trim, a session deleted): catch up now rather than at the
            # next session.
            with _vault_sync_lock:
                self._sync_vault(config, log=log, prune=not self._busy_with_a_session())
        return done

    def start_session_upload_retries(self, interval_seconds: float = 600.0) -> None:
        """Run retry_session_uploads now and then every `interval_seconds`
        on a background thread, for as long as this process runs (takeloom
        server)."""
        def loop() -> None:
            while True:
                try:
                    self.retry_session_uploads()
                except Exception as e:  # noqa: BLE001 — the loop must never die
                    self._emit("vault_status", {"status": f"Session upload retry failed: {type(e).__name__}: {e}"})
                time.sleep(interval_seconds)

        threading.Thread(target=loop, daemon=True, name="session-upload-retry").start()

    def _save_session_log(self, session: "_ActiveSession") -> Path | None:
        """Write session_log.json fresh from `session`'s current state —
        called after every event (see _log_session_event), not just once
        at clean session end, so a crash mid-session leaves behind
        whatever was true as of the last event rather than nothing at
        all. atomic_write_text so a crash *during* this specific write
        can't leave a truncated/corrupt JSON file behind either — the
        previous, still-valid version stays in place until the new one
        is fully written."""
        log_path = session.session_dir / "session_log.json"
        data = {
            "instrument": session.inst.full_name,
            "instrument_label": session.inst.label,
            "input_label": session.inst.input_label,
            "musician": session.musician,
            "project": session.project.name,
            "studio_name": session.studio_name,
            "studio_location": session.studio_location,
            "sample_rate": session.engine.sample_rate,
            "mix_start_frame": session.mix_start_frame,
            # How much later than its start/end events each take is cut
            # (take_alignment.py, processing/splicer.py).
            **({"latency_frames": session.latency_frames, "latency_source": session.latency_source}
               if session.latency_frames is not None else {}),
            "backing_trims": dict(session.backing_trims),
            # Dropouts / badly late callbacks, on session.flac's timeline:
            # a take with one in it is flagged (processing/splicer.py).
            "glitches": [{"frame": f, "kind": k} for f, k in session.engine.session_glitches],
            # Where each sync click started, on session.flac's timeline
            # (audio/sync_click.py; phone_camera/sync.py matches them).
            "sync_clicks": {"version": SYNC_CLICK_VERSION, "frames": session.engine.sync_click_frames},
            "has_video": session.session_video_raw is not None or bool(session.extra_cameras),
            **({"phone_camera": session.video_recorder.session_log_info(session.phone_mix_start_ns)}
               if session.phone_mix_start_ns is not None else {}),
            **({"extra_cameras": [c.log_entry(session.mix_start_ns) for c in session.extra_cameras]}
               if session.extra_cameras else {}),
            # song-set index -> the song actually drawn for it this
            # session (see _resolve_filter_slot) — the setlist itself
            # never records this, so post-processing needs it from here
            # to record a completed take into the shared vault-wide
            # inspiration-take index (vault.py) rather than the setlist.
            # Up next is remade every session: what it was for this one,
            # so its takes are filed where its songs came from (splicer.py).
            **({"setlist_snapshot": [t.to_dict() for t in session.project.setlist.tracks]}
               if session.project.name == SESSION_SETLIST else {}),
            "filter_slot_draws": {
                str(index): _filter_draw_dict(entry)
                for index, entry in session.resolved_filter_picks.items()
            },
            # Every song drawn for each song-set index, in order — the
            # final one (same as filter_slot_draws) plus any it was
            # redrawn away from. Looked up by name (see
            # filter_draw_for_track) so a take recorded on a skipped draw
            # still files under its own song.
            "filter_slot_draw_history": {
                str(index): [
                    _filter_draw_dict(e)
                    for e in [*session.replaced_filter_picks.get(index, []), entry]
                ]
                for index, entry in session.resolved_filter_picks.items()
            },
            "events": [e.to_dict() for e in session.events],
        }
        atomic_write_text(log_path, json.dumps(data, indent=2))
        return log_path
