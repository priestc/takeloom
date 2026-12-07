"""Post-session processing: replay a session's event log to find completed
takes, clip their audio out of the continuous session recording, and update
the setlist. A take's file is lossy (LAME V2 .mp3: audio/formats.py); its
lossless original stays in the session's raw recording, which its
TakeInfo.source points at (see take_original.py). A take's video isn't clipped here — only where it sits in the
session video is recorded; see take_video.py.

This is the deferred half of the session-centric recording model (see the
recording section of backend.py): while a session is live, nothing is
finalized — the backend just captures one continuous audio stream (and,
with a camera, one continuous video) and appends events to the log. Once
the session ends, process_session() does all the heavy lifting here, off
the hot path.

Event vocabulary (each event carries `frame`, a position on the session
audio's timeline, plus `track_index`/`track_name`):

- record_start   — a track's backing started playing from 0:00
- back_to_start  — playing backing sent back to 0:00; the play-through in
                   progress is abandoned, a new one begins at this frame
- song_end       — backing reached its natural end: the play-through in
                   progress IS a completed take
- track_skipped  — playing backing abandoned (Next, or loading another
                   track over it): not a take, unless already long enough
- song_stopped   — playing backing cut off by the session ending: same
                   keep rule as track_skipped
- track_loaded / session_start / session_end / volume events — bookkeeping

Any play-through that reaches song_end is a completed take, no matter how
many back_to_starts came before it. An abandoned play-through is normally
discarded, except when it already ran past MIN_KEPT_TAKE_SECONDS — losing
that much performance to a slip of the finger is worse than an extra
unwanted take in the list.

A clean shutdown always logs at least song_stopped/session_end, so a
record_start/back_to_start with no closing event at all anywhere after
it in the log means the process died mid-session instead (a crash, or
power loss) — parse_session_log's total_frames closes that one out too,
at whatever session.flac actually captured before it happened, under a
much lower bar (MIN_RECOVERED_TAKE_SECONDS) than an ordinary abandoned
segment: there was no decision to abandon it, so "recover as much as
possible" wins over the same 10-minute rule.

A setlist "song set slot" (TrackEntry.is_inspiration_filter) complicates
`track_index` slightly: it still points at the slot's own (permanent)
position in the setlist, but the take actually belongs to whichever song
backend.py's _resolve_filter_slot happened to draw for it that session —
never a top-level entry of its own. That's why every take here is named
from the logged `track_name` (the drawn song's name, for a song set slot)
rather than looked up from the setlist entry at track_index (the slot's
own name) — and why a song set slot's take is recorded into the shared
vault-wide inspiration-take index (vault.py, keyed by the drawn song's
inspiration_track_id, from the session log's filter_slot_draws) instead
of the slot's own preferred_takes: the slot itself must stay "always
needs a take" so it keeps getting redrawn, while the shared index is
what lets a later session — in this project or any other — recognize
and prefer a song other instruments have already recorded on. A regular
(non-filter) inspiration-sourced track's take is recorded into both: its
own preferred_takes (as always) and the shared index, so other projects
referencing the same song can find it too.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import soundfile as sf

from ..audio.formats import LOSSY_EXT, encode_mp3
from ..config import StudioConfig
from ..project import REQUESTED_SONGS_SETLIST, SESSION_SETLIST, Project, TakeInfo, TrackEntry
from ..take_video import take_video_ref, write_take_video_ref
from ..utils import atomic_write_text, take_filename, next_take_number, ensure_dir
from ..vault import record_inspiration_take, remote_vault, vault_root

# An abandoned (skipped/stopped) play-through this long is kept as a take
# anyway — see module docstring.
MIN_KEPT_TAKE_SECONDS = 10 * 60
# A segment recovered from a log that never closed it at all (see
# parse_session_log's total_frames) is kept at a much lower bar than an
# ordinary abandoned one — there was no decision to abandon it, just a
# crash/power loss, so "recover as much as possible" means keeping
# whatever got captured rather than applying the same 10-minute rule
# meant for a genuinely walked-away-from take. Still not zero: a
# fraction-of-a-second segment (the crash landing right at record_start)
# isn't a take worth surfacing.
MIN_RECOVERED_TAKE_SECONDS = 1.0



class SessionTakeHomes:
    """Where a session's takes are filed. An ordinary setlist's session:
    its own entries. An Up next session (SESSION_SETLIST, remade by the
    vault every session): the entry the log's setlist_snapshot had at
    that index, found by name in its origin_setlist (added there if it
    isn't yet; REQUESTED_SONGS_SETLIST if it came from nowhere) — so the
    take lands in a setlist that lasts, whatever Up next holds by now."""

    def __init__(self, data: dict, projects_dir: Path, root: Path) -> None:
        snapshot = data.get("setlist_snapshot")
        self.snapshot = snapshot if data.get("project") == SESSION_SETLIST and isinstance(snapshot, list) else None
        self.projects_dir = projects_dir
        self.root = root
        self.opened: dict[str, Project] = {}

    def origin(self, name: str) -> Project:
        if name not in self.opened:
            path = self.projects_dir / f"{name}.json"
            self.opened[name] = Project.open(path, self.root) if path.exists() \
                else Project.create_new(self.projects_dir, name, self.root)
        return self.opened[name]

    def slot(self, project: Project, index: int) -> TrackEntry | None:
        if self.snapshot is None:
            return project.setlist.tracks[index] if 0 <= index < len(project.setlist.tracks) else None
        if not (0 <= index < len(self.snapshot)) or not isinstance(self.snapshot[index], dict):
            return None
        entry = TrackEntry.from_dict(self.snapshot[index])
        if entry.is_inspiration_filter:
            return entry  # a song set's takes go in the shared index, never on the slot
        home = self.origin(entry.origin_setlist or REQUESTED_SONGS_SETLIST)
        found = next((t for t in home.setlist.tracks if t.name == entry.name and not t.is_inspiration_filter), None)
        if found is None:
            entry.origin_setlist = ""
            home.setlist.add_track(entry)
            found = entry
        return found

    def save(self) -> None:
        for home in self.opened.values():
            home.save_setlist()

@dataclass
class CompletedTake:
    """A take segment identified from the session log, in session-audio frames."""
    track_index: int
    track_name: str
    start_frame: int
    end_frame: int
    start_wall_time: str  # wall_time of the segment's record_start/back_to_start
    # Whichever instrument was active when the segment started (its
    # record_start/back_to_start event's own instrument fields — see
    # backend.py's _SessionEvent) — per-take rather than read once from
    # the session log's top-level instrument/instrument_label fields, so
    # a future session spanning more than one instrument (mid-session
    # auto-detect switching) files each take under the instrument
    # actually active when it was recorded. `instrument` is the
    # Instrument's full_name (its only identifying field — see
    # config.py's Instrument).
    instrument: str = ""
    instrument_label: str = ""
    # Which physical input (an InputLabel.label) actually recorded this
    # take — same per-take reasoning as instrument/instrument_label above.
    # Carried onto the resulting TakeInfo (see process_session) so
    # backend.py's analyze_take can precisely scope its comparison even
    # after the take's label has since been renamed or removed from
    # config — see that method's docstring.
    input_label: str = ""
    # The MIDI sound ("piano"/"organ" — audio/synth.py's SYNTH_VOICES)
    # active when this take was recorded, empty for a non-MIDI instrument.
    # When set, process_session below files the take under this instead
    # of instrument_label ("midi-keyboard") — see that assignment for why.
    synth_voice: str = ""
    # Played with the keyboard's tuning knob turned (backend.py's
    # set_backing_pitch), which the session then moved onto the backing
    # track at the song's end ("instrument_pitch" event) — so the recorded
    # audio is off from the retuned backing by that much, and process_
    # session re-renders it from the take's MIDI at concert pitch.
    retuned: bool = False


def parse_session_log(data: dict, total_frames: int | None = None) -> list[CompletedTake]:
    """Identify completed takes from a session log's events — see the
    module docstring for the rules.

    `total_frames` (the actual number of frames captured in session.flac,
    from a plain sf.info() query — process_session's own job, this
    function never touches the filesystem) closes out whatever was still
    open when the event log itself just stops, with no closing event at
    all — track_skipped/song_stopped/session_end are always logged by a
    clean shutdown (see backend.py's _end_session), so their total
    absence after an open record_start/back_to_start means the app was
    killed or lost power mid-session instead. Closed under the exact
    same "kept only if it ran long enough" rule as any other abandoned
    segment (never a guaranteed keep just because it's the crash-
    recovery case) — and using the audio file's own real length, not
    any frame number out of the log itself, which necessarily stops
    before whatever was captured in the moments right before the crash.
    None (the default) skips this entirely, e.g. for a log that's
    already known to end cleanly."""
    sample_rate = data.get("sample_rate") or 48000
    completed: list[CompletedTake] = []

    start_frame: int | None = None
    track_index = 0
    track_name = ""
    start_wall = ""
    instrument = ""
    instrument_label = ""
    input_label = ""
    synth_voice = ""
    # Takes before this index were already covered by an earlier
    # instrument_pitch event.
    retune_from = 0

    def close_segment(end_frame: int | None, natural_end: bool, min_seconds: float = MIN_KEPT_TAKE_SECONDS) -> None:
        nonlocal start_frame
        if start_frame is None or end_frame is None:
            start_frame = None
            return
        long_enough = (end_frame - start_frame) / sample_rate >= min_seconds
        if natural_end or long_enough:
            completed.append(CompletedTake(
                track_index=track_index, track_name=track_name,
                start_frame=start_frame, end_frame=end_frame,
                start_wall_time=start_wall,
                instrument=instrument, instrument_label=instrument_label, input_label=input_label,
                synth_voice=synth_voice,
            ))
        start_frame = None

    for event in data.get("events", []):
        etype = event.get("event_type")
        frame = event.get("frame")

        if etype in ("record_start", "back_to_start"):
            # back_to_start both abandons the play-through in progress
            # (kept only if it ran long enough) and starts a new one.
            close_segment(frame, natural_end=False)
            start_frame = frame
            track_index = event.get("track_index", 0)
            track_name = event.get("track_name", "")
            start_wall = event.get("wall_time", "")
            instrument = event.get("instrument", "")
            instrument_label = event.get("instrument_label", "")
            input_label = event.get("input_label", "")
            synth_voice = event.get("synth_voice", "")
        elif etype == "song_end":
            close_segment(frame, natural_end=True)
        elif etype in ("track_skipped", "song_stopped", "track_loaded", "session_end"):
            close_segment(frame, natural_end=False)
        elif etype == "instrument_pitch":
            for take in completed[retune_from:]:
                if take.track_name == event.get("track_name", "") and take.synth_voice:
                    take.retuned = True
            retune_from = len(completed)

    # See total_frames' own docstring above — nothing but an abrupt
    # process death leaves a segment open with no closing event at all.
    # MIN_RECOVERED_TAKE_SECONDS, not MIN_KEPT_TAKE_SECONDS — see that
    # constant's own comment for why a crash gets a much lower bar than
    # an ordinary abandoned segment.
    if total_frames is not None:
        close_segment(total_frames, natural_end=False, min_seconds=MIN_RECOVERED_TAKE_SECONDS)

    return completed


def filter_draw_for_track(data: dict, track_index: int, track_name: str) -> dict | None:
    """The song-set draw (session_log.json's filter_slot_draws shape) that
    `track_name` was at `track_index` — a slot redrawn mid-session logs
    every draw under the same track_index, so the slot's final draw
    (filter_slot_draws) isn't necessarily the song a given take was
    played over. Falls back to that final draw for a log predating
    filter_slot_draw_history, or a name not found in it."""
    for draw in (data.get("filter_slot_draw_history") or {}).get(str(track_index), []):
        if draw.get("name") == track_name:
            return draw
    return (data.get("filter_slot_draws") or {}).get(str(track_index))


def program_camera_at(data: dict, frame: int, camera_videos: list[dict]) -> str:
    """The label of the camera on the program feed at `frame` (the session
    log's "program_camera" events), among the cameras that have a video;
    else the first of them."""
    labels = {cam["device"]: cam["camera"] for cam in camera_videos if cam.get("device")}
    current = ""
    for e in data.get("events", []):
        if e.get("event_type") != "program_camera" or e.get("frame") is None:
            continue
        if e["frame"] > frame:
            break
        if e.get("camera") in labels:
            current = labels[e["camera"]]
    return current or camera_videos[0]["camera"]


MIX_REFERENCE = "session_mix.m4a"
# The same mix without the backing track (audio/engine.py's
# clean_mix_recorder): the only mix anything published is made from (the
# vault's edit.py). Kept as AAC beside the reference.
CLEAN_MIX_FLAC = "session_mix_no_backing.flac"
CLEAN_MIX_REFERENCE = "session_mix_no_backing.m4a"


def _encode_mix_reference(mix_flac: Path, out: Path) -> bool:
    """The monitor mix as a 192 kbps AAC reference (session_mix.m4a), on
    the same timeline (its sample 0 is the mix's)."""
    import subprocess
    from ..ffmpeg_bin import FFMPEG
    tmp = out.with_name(out.stem + ".partial.m4a")
    result = subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(mix_flac), "-c:a", "aac", "-b:a", "192k",
                             "-movflags", "+faststart", str(tmp)], capture_output=True)
    if result.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(out)
    return True


def _copy_flac_segment(src: sf.SoundFile, start: int, end: int, out_path: Path) -> None:
    """Write src's [start, end) frame range to out_path, block-wise — a
    session recording can be hours long, so it's never loaded whole."""
    with sf.SoundFile(
        str(out_path), mode="w", samplerate=src.samplerate,
        channels=src.channels, format="FLAC", subtype="PCM_16",
    ) as out:
        src.seek(start)
        remaining = end - start
        while remaining > 0:
            block = src.read(min(remaining, 1 << 20), dtype="float32", always_2d=True)
            if len(block) == 0:
                break
            out.write(block)
            remaining -= len(block)


def process_session(session_dir: Path, config: StudioConfig, defer_video: bool = False) -> str:
    """Turn a finished session directory (session.flac + session_log.json,
    plus the raw video/mix pair when a camera ran) into completed take files
    and setlist updates. Returns a one-line human-readable summary.

    Also finalizes the whole-session video (session_video.mp4) and removes
    any inspiration tracks this session added to the setlist that ended up
    with no take at all.

    With defer_video, the session videos aren't encoded here: their ffmpeg
    commands go into render_jobs.json for the vault server to run
    (video/render_jobs.py), and their inputs stay in place for it. Takes
    are filed exactly as if the videos had been made.

    A session's cameras are sources (phone_camera/sources.py): each lined
    up on its own, whenever it's here; no camera video is made. The
    session_video_raw.mp4 path below is only for a session from before
    cameras were a set (its one camera), processed late."""
    from ..video.render_jobs import encoding_name, write_jobs
    render_jobs: list[dict] = []
    render_cleanup: list[str] = []
    log_path = session_dir / "session_log.json"
    data = json.loads(log_path.read_text())

    projects_dir = Path(config.projects_dir)
    root = vault_root(config)
    video_offset_ms = config.video_latency_compensation_ms

    project = Project.open(projects_dir / f"{data['project']}.json", root)
    # A session on the Up next setlist (SESSION_SETLIST, remade every
    # session): its entries as they were (the log's snapshot), each take
    # filed in the setlist the entry came from (origin_setlist).
    homes = SessionTakeHomes(data, projects_dir, root)
    instrument = data["instrument"]
    instrument_label = data.get("instrument_label", "")
    input_label = data.get("input_label", "")
    musician = data.get("musician", "")
    sample_rate = data.get("sample_rate") or 48000
    mix_start_frame = data.get("mix_start_frame", 0)
    # The round trip this node measured for the session's setup (see
    # take_alignment.py): each take is cut that much later, so it starts in
    # line with the backing. A log from before that has none: cut as
    # recorded, and lined up at playback instead (take_lead_frames).
    latency_frames = data.get("latency_frames")
    latency_frames = int(latency_frames) if isinstance(latency_frames, (int, float)) else None
    # Where in its backing each song's takes begin (its start trim then),
    # and the session's dropouts — see take_alignment.py / AudioEngine.
    backing_trims = data.get("backing_trims") if isinstance(data.get("backing_trims"), dict) else None
    glitch_frames = sorted(int(g["frame"]) for g in data.get("glitches") or []
                           if isinstance(g, dict) and isinstance(g.get("frame"), (int, float)))
    glitched_takes: list[str] = []

    session_flac = session_dir / "session.flac"
    session_video_raw = session_dir / "session_video_raw.mp4"
    session_mix_flac = session_dir / "session_mix.flac"
    # A second mic on the instrument: session.flac goes stereo first, so
    # every take cut from it is (audio/stereo_pair.py).
    from ..audio.stereo_pair import merge_side_inputs
    if merge_side_inputs(session_dir, data, log=print):
        atomic_write_text(log_path, json.dumps(data, indent=2))
    if data.get("phone_camera"):
        # A Takeloom Camera session: swap in the phone's own uploaded
        # recording if it arrived, and measure this session's actual video
        # offset rather than trusting the local camera's hand-tuned one.
        from ..phone_camera.sync import align_phone_video
        measured_offset_ms = align_phone_video(session_dir, data, log_path)
        if measured_offset_ms is not None:
            video_offset_ms = measured_offset_ms
    # The cameras as sources (phone_camera/sources.py): each lined up on
    # its own, whenever it's here; no camera video is made.
    source_cameras: list[dict] = []
    if data.get("extra_cameras"):
        from ..phone_camera.sources import best_source, build_sources
        build_sources(data, session_dir, session_mix_flac, config.video_latency_compensation_ms)
        atomic_write_text(log_path, json.dumps(data, indent=2))
        source_cameras = [
            {"camera": entry.get("label") or entry.get("file") or "", "device": entry.get("device", "")}
            for entry in data["extra_cameras"]
            if entry.get("sources") and (best_source(entry) or entry["sources"][0]["kind"] == "phone")
        ]

    have_video = session_video_raw.exists() and session_mix_flac.exists()
    # The footer (musician, instrument, song, date, and now the camera) is no
    # longer burned into the camera videos here: the vault's web video mixer
    # shows it over the player and draws it into the final edit
    # (vault_server/takeloom_vault/footer.py). Marked so it knows these
    # videos are clean; older sessions' videos already carry theirs.
    data["video_footer"] = "none"
    atomic_write_text(log_path, json.dumps(data, indent=2))
    # Only present for a MIDI-recorded session (backend.py's _end_session
    # writes it, from audio/midi_log.py's MidiEventLog) — absent for an
    # analog one, and for a MIDI session recorded before this existed.
    session_midi = session_dir / "session_midi.mid"
    have_midi = session_midi.exists()

    # A plain metadata query, not a full open — safe to attempt even on
    # a file an abrupt process death may have left without a proper
    # STREAMINFO finalization; None (rather than raising) if session.
    # flac doesn't exist at all, or is corrupt enough that even this
    # fails, either way just skipping the crash-recovery close below.
    total_frames = None
    if session_flac.exists():
        try:
            total_frames = sf.info(str(session_flac)).frames
        except Exception:
            total_frames = None

    completed = parse_session_log(data, total_frames=total_frames)

    # The whole-session archive video —
    # built *before* the takes, since a take's video is no longer a file of
    # its own: it's a pointer into this one (see take_video_ref), cut out
    # on demand only when someone actually wants to watch it (the vault
    # server's take-video endpoint / Backend.get_take_video_path).
    session_video_ok = False
    if have_video and defer_video:
        from ..video.capture import mux_spec
        spec, pngs = mux_spec(
            session_video_raw, session_mix_flac, session_flac,
            session_dir / encoding_name("session_video.mp4"),
            video_offset_ms=video_offset_ms,
            relative_to=session_dir,
        )
        render_jobs.append({"output": "session_video.mp4", "spec": spec})
        render_cleanup += [png.name for png in pngs]
        session_video_ok = True  # once the vault has run it
    elif have_video:
        from ..video.capture import mux_video_audio
        session_video_ok = mux_video_audio(
            session_video_raw, session_mix_flac, session_flac,
            session_dir / "session_video.mp4",
            video_offset_ms=video_offset_ms,
        )

    # Every camera's finished whole-session video (made here, or by the
    # vault): what each take's video refs point into, one per camera.
    camera_videos: list[dict] = []
    if session_video_ok:
        # A session from before cameras were a set: its one special camera.
        phone = data.get("phone_camera") or {}
        camera_videos.append({
            "camera": phone.get("label") or data.get("camera_label") or "Camera", "file": "session_video.mp4",
            "offset_ms": video_offset_ms,
            "device": f"takeloom-camera:{phone['device_id']}" if phone.get("device_id") else "",
        })

    saved = 0
    videos = 0
    # Exactly which take(s) *this* session produced, per track_index — a
    # durable snapshot written back into session_log.json below, so the
    # Sessions tab (backend.py's get_session_detail) can show only takes
    # this session actually made instead of whatever's currently on file
    # for that track (which may include takes from other sessions
    # entirely, or a since-superseded one of this session's own — see
    # get_session_detail's docstring). A list per track_index rather than
    # one entry, since a track revisited more than once in the same
    # session (e.g. redrawn/re-recorded) can produce more than one take.
    session_takes: dict[int, list[dict]] = {}
    completed_dir = ensure_dir(project.completed_takes_dir)
    # Under "Remote only" storage a take's audio doesn't stay here, so the
    # vault's own listing is what keeps a take number from being reused.
    remote_names: list[str] = []
    client = remote_vault(config) if completed else None
    if client is not None:
        remote_names = [f["name"] for f in client.list_files("completed_takes") or []]
    # Measurement only: did the input stay in time with the output all
    # session, and across each take? (click_timing.py)
    from .click_timing import JUMP_MS, measure_click_timing, take_bracket
    click_timing = None
    clicks = (data.get("sync_clicks") or {}).get("frames") if isinstance(data.get("sync_clicks"), dict) else None
    if clicks and session_flac.exists():
        click_timing = measure_click_timing(session_flac, [int(f) for f in clicks], sample_rate,
                                            glitch_frames, latency_frames)
    shifted_takes: list[str] = []
    if completed:
        with sf.SoundFile(str(session_flac)) as src:
            total = len(src)
            for take in completed:
                shift = latency_frames or 0
                start = max(0, take.start_frame + shift)
                end = min(take.end_frame + shift, total)
                if end <= start:
                    continue
                slot = homes.slot(project, take.track_index)
                if slot is None:
                    continue
                # take.track_name (logged on this take's record_start/
                # back_to_start events) is the slot's own name for an
                # ordinary track — but for a song set slot, it's whatever
                # song actually got drawn for it this session, not the
                # slot's own label ("Random ..."). Always used for the
                # archived take's filename/watermark.
                track_name = take.track_name or slot.name
                # Take filing/numbering/filenames use the instrument's
                # LABEL, not which specific piece of gear played it — so
                # a Stratocaster take and a later Telecaster take of the
                # same song continue one "electric-guitar" take-number
                # sequence instead of splitting into separate per-gear
                # counters (they're both still "electric-guitar - take2",
                # not a fresh "Telecaster - take1"). take.instrument (the
                # full_name) stays around only for the human-readable
                # video watermark below — that's the "record which piece
                # of gear actually played this" info, and it already
                # lives in session_log.json for that purpose. Falls back
                # to the session-wide fields only for a log recorded
                # before events/labels carried their own.
                #
                # A MIDI take files under its synth_voice ("piano"/
                # "organ") instead of the generic "midi-keyboard" —
                # every MIDI instrument shares that one instrument_label
                # regardless of which sound was actually playing, so
                # filing by instrument_label the same way as any other
                # instrument would silently merge a piano take-number
                # sequence with an organ one, and Completed Takes/
                # Sessions would show every MIDI take under the same
                # uninformative "midi-keyboard" badge — exactly the
                # complaint that prompted this. Never set for a
                # non-MIDI take (see _SessionEvent/CompletedTake), so
                # this only changes behavior for MIDI ones.
                take_label = (
                    take.synth_voice or take.instrument_label or instrument_label
                    or take.instrument or instrument
                )
                take_full_name = take.instrument or instrument

                # For a song set slot, the take belongs to whatever song got
                # drawn this session (draw_info), not the slot's own
                # (never-populated) backing_track — needed up front so the
                # filename itself (take_filename) can name the actual
                # backing track/source, not the slot's.
                draw_info = (
                    filter_draw_for_track(data, take.track_index, take.track_name)
                    if slot.is_inspiration_filter else None
                )
                if slot.is_inspiration_filter:
                    take_backing_track = draw_info["backing_track"] if draw_info else ""
                    take_source = "inspiration"
                else:
                    take_backing_track = slot.backing_track
                    take_source = slot.source_label()

                take_num = next_take_number(completed_dir, track_name, take_label, remote_names)
                audio_name = take_filename(
                    track_name, take_label, take_num, take_source, take_backing_track, LOSSY_EXT.lstrip("."),
                )
                mid_path = completed_dir / take_filename(
                    track_name, take_label, take_num, take_source, take_backing_track, "mid",
                )

                video_ref = None
                if source_cameras:
                    # Which session, and which camera was on the program
                    # feed as it started; where each camera's view of it is
                    # comes from that camera's alignment when it's wanted.
                    video_ref = {
                        "session": session_dir.name,
                        "default": program_camera_at(data, start, source_cameras),
                    }
                    write_take_video_ref(completed_dir / audio_name, video_ref)
                    videos += 1
                elif camera_videos:
                    # Every camera's view of this take, opening on whichever
                    # was on the program feed when it started.
                    video_ref = {
                        "session": session_dir.name,
                        "default": program_camera_at(data, start, camera_videos),
                        "cameras": [{
                            "camera": cam["camera"], "file": cam["file"],
                            **{k: v for k, v in take_video_ref(
                                session_dir.name, start, end, mix_start_frame, sample_rate, cam["offset_ms"],
                            ).items() if k != "session"},
                        } for cam in camera_videos],
                    }
                    write_take_video_ref(completed_dir / audio_name, video_ref)
                    videos += 1
                has_video = video_ref is not None

                # Only for a MIDI take (synth_voice set — see take_label
                # above): the same [start, end) range, cut from the raw
                # MIDI performance instead of the rendered audio, so the
                # take can later be revoiced (re-rendered through a
                # different synth voice) without re-recording. See
                # audio/midi_log.py's slice_midi_file for how the cut
                # itself stays musically correct at the boundaries (notes/
                # sustain/volume/expression already active going in,
                # notes still held closed off going out).
                has_midi = False
                if take.synth_voice and have_midi:
                    from ..audio.midi_log import slice_midi_file
                    slice_midi_file(session_midi, start, end, sample_rate, mid_path)
                    has_midi = True
                # Cut (or rendered) losslessly first, then encoded once.
                lossless = completed_dir / f".{Path(audio_name).stem}.partial.flac"
                retuned = take.retuned and has_midi
                try:
                    if retuned:
                        # See CompletedTake.retuned: the audio, played again
                        # from the notes at concert pitch, same voice.
                        from ..audio.midi_log import render_midi_file
                        render_midi_file(mid_path, take.synth_voice, sample_rate, end - start, lossless)
                    else:
                        _copy_flac_segment(src, start, end, lossless)
                    encode_mp3(lossless, completed_dir / audio_name)
                finally:
                    lossless.unlink(missing_ok=True)
                glitches = sum(1 for f in glitch_frames if take.start_frame <= f < take.end_frame)
                if glitches:
                    glitched_takes.append(f"'{track_name}' ({glitches})")
                trim_then = backing_trims.get(track_name) if backing_trims is not None else None
                bracket = take_bracket(click_timing, take.start_frame, take.end_frame, sample_rate)
                if bracket is not None and abs(bracket["shift_ms"]) > JUMP_MS:
                    shifted_takes.append(f"'{track_name}' ({bracket['shift_ms']:+.2f} ms)")
                source = {
                    "session": session_dir.name, "start_frame": start, "end_frame": end,
                    "sample_rate": sample_rate, **({"retuned": True} if retuned else {}),
                    **({"latency_frames": latency_frames} if latency_frames is not None else {}),
                    **({"backing_trim_start_seconds": float(trim_then)}
                       if isinstance(trim_then, (int, float)) else {}),
                    # Audio dropouts while it was recorded: it may be out of
                    # time from the first one on.
                    **({"glitches": glitches} if glitches else {}),
                    # The clicks either side of it: their delays agreeing means
                    # it stayed in time (click_timing.py; measurement only).
                    **({"click_check": bracket} if bracket is not None else {}),
                }

                take_info = TakeInfo(
                    instrument=take_label, take_number=take_num, filename=audio_name, has_video=has_video,
                    has_midi=has_midi, input_label=take.input_label or input_label, source=source,
                    chosen_at=time.time(),
                )
                if slot.is_inspiration_filter:
                    # Recorded into the shared vault-wide index (vault.py),
                    # not the slot's own top-level preferred_takes — the
                    # slot itself must stay "always needs a take" so it
                    # keeps getting redrawn. draw_info (this session's
                    # actual draw, from backend.py's _save_session_log) is
                    # what lets a later session — this project or any
                    # other — recognize and prefer the same song (see
                    # backend.py's _resolve_filter_slot).
                    if draw_info:
                        record_inspiration_take(
                            root, draw_info["inspiration_track_id"], draw_info["name"],
                            draw_info["backing_track"], draw_info.get("duration_seconds", 0.0),
                            take_label, take_info,
                        )
                else:
                    slot.set_preferred_take(take_label, take_info)
                    if slot.inspiration_track_id:
                        # A regular (non-filter) inspiration-sourced track:
                        # mirror the take into the shared index too, so any
                        # *other* project referencing this same song can
                        # find it — same reuse mechanism a song set slot's
                        # draw gets, just recorded alongside the ordinary
                        # setlist entry rather than instead of it.
                        record_inspiration_take(
                            root, slot.inspiration_track_id, slot.name, slot.backing_track,
                            slot.duration_seconds, take_label, take_info,
                        )
                # track_name too: a redrawn song-set slot can produce
                # takes of different songs under one track_index, and
                # get_session_detail needs to show each under its own song.
                session_takes.setdefault(take.track_index, []).append(
                    {"instrument": take_label, "track_name": track_name, **asdict(take_info),
                     **({"video": video_ref} if video_ref else {})}
                )
                saved += 1

    project.save_setlist()
    homes.save()

    # Snapshot written back into session_log.json itself — see
    # session_takes' own docstring above for why get_session_detail needs
    # this rather than reading current preferred_takes state. Written even
    # when empty: its presence is what marks a session as processed, and a
    # session that produced no takes used to stay "Pending processing"
    # forever (and get retried at every startup).
    data["takes"] = {str(k): v for k, v in session_takes.items()}
    if click_timing is not None:
        data["click_timing"] = click_timing
    atomic_write_text(log_path, json.dumps(data, indent=2))

    # Only now that every take has been spliced out of session.flac above —
    # and every camera has its own copy of the audio muxed in.
    if data.get("extra_cameras"):
        # The mix is only ever a reference (it carries the backing track):
        # kept as AAC, never lossless.
        if session_mix_flac.exists() and _encode_mix_reference(session_mix_flac, session_dir / MIX_REFERENCE):
            session_mix_flac.unlink(missing_ok=True)
        clean_flac = session_dir / CLEAN_MIX_FLAC
        if clean_flac.exists() and _encode_mix_reference(clean_flac, session_dir / CLEAN_MIX_REFERENCE):
            clean_flac.unlink(missing_ok=True)
    if render_jobs:
        # The vault deletes these once its encodes succeed (render_jobs.py).
        if have_video:
            render_cleanup.append(session_video_raw.name)
        render_cleanup += [session_mix_flac.name]  # never session.flac: the archive master
        write_jobs(session_dir, render_jobs, render_cleanup)
    elif camera_videos and (session_video_ok or not have_video):
        session_video_raw.unlink(missing_ok=True)
        # The monitor mix is only ever a reference (it carries the backing
        # track: copyrighted, never part of anything made from the
        # session), kept as each camera video's AAC "Mix" track.
        session_mix_flac.unlink(missing_ok=True)
        # session.flac is never deleted: it's the instrument's archive
        # master, untouched, as the audio interface recorded it. The camera
        # videos' Instrument Only tracks are working copies of it.

    take_word = "take" if saved == 1 else "takes"
    summary = f"Session processed: {saved} completed {take_word} saved"
    if videos:
        summary += f" ({videos} with video)"
    if isinstance(data.get("stereo"), dict):
        summary += f"; stereo, with {data['stereo'].get('right') or 'a second mic'} as the right channel"
    if data.get("extra_cameras"):
        from ..phone_camera.sources import camera_state
        words = {"phone": "lined up", "live": "live feed until the phone's recording arrives",
                 "local": "lined up", "lining up": "lining up", "none": "no video"}
        summary += "; cameras: " + ", ".join(
            f"{entry.get('label') or entry.get('file')} {words.get(camera_state(entry), camera_state(entry))}"
            for entry in data["extra_cameras"])
    if render_jobs:
        encodes = sum(1 for job in render_jobs if job.get("kind", "mux") == "mux")
        summary += f"; {encodes} session video{'s' if encodes != 1 else ''} left for the vault to encode"
    if have_video and not session_video_ok:
        summary += "; session video mux failed, raw files kept"
    from .click_timing import summarize as summarize_clicks
    if summarize_clicks(click_timing):
        summary += "; " + summarize_clicks(click_timing)
    if shifted_takes:
        summary += (f". The input shifted during {', '.join(shifted_takes)} (its clicks before and after "
                    "disagree) — the take is out of time from some point on; listen before keeping it")
    if glitched_takes:
        summary += (f". Audio dropped out during {', '.join(glitched_takes)} — "
                    "the take may be out of time after that point; listen before keeping it")
    return summary + "."
