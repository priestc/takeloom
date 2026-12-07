"""Studio configuration: audio device, sample rate, buffer, channel settings."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .audio.filters import CompressorSettings
from .audio.synth import DEFAULT_SYNTH_VOICE, SYNTH_VOICES as MIDI_SYNTH_VOICES
from .utils import atomic_write_text

DEFAULT_CONFIG_PATH = Path.home() / "studio_config.json"

VALID_SAMPLE_RATES = [44100, 48000, 96000]
VALID_BUFFER_SIZES = [128, 256, 512, 1024, 2048]

# Ceiling for Instrument.instrument_volume, enforced by backend.py's
# adjust_instrument_volume (each "+" nudge clamps to this) and checked
# again here in validate() for a hand-edited config. The dial is
# deliberately allowed above 100% — real headroom for a genuinely weak
# input (a quiet passive pickup/DI) — but uncapped was a real bug: nudge
# it the same direction enough times (each press has no readout showing
# it's climbed past 100%) and it silently reaches an absurd multiple,
# clipping the signal outright with no obvious cause. 200% (+6dB) is
# generous boost headroom without inviting that.
MAX_INSTRUMENT_VOLUME_PERCENT = 200

# The fixed, closed vocabulary for Instrument.label — a controlled
# instrument-type category, distinct from Instrument.full_name (this
# specific piece of gear's manufacturer/model, e.g. "Fender American
# Stratocaster" — used for display and session_log.json's record of
# which physical instrument actually played a session, but not for take
# filing). Not user-editable/renamable — picked from a Studio Setup
# dropdown built from this exact list (see ui/studio_setup.py's
# _InstrumentRow). What it's for: more than one Instrument can share a
# label (e.g. a Stratocaster and a Telecaster both "electric-guitar"),
# and take filing/tracking (see TrackEntry.preferred_takes, keyed by
# label, not by which specific instrument played it) treats a song as
# satisfied for a label the moment *any* instrument sharing it has a
# completed take, and numbers takes ("take1"/"take2"/...) per label —
# so a song already covered by the Stratocaster continues the same
# take-number sequence, and won't be redrawn/offered again, if the
# Telecaster records it too.
INSTRUMENT_LABELS = [
    "acoustic-guitar",
    "electric-guitar",
    "electric-bass",
    "electric-bass-fretless",
    "drums",
    "midi-keyboard",
]


@dataclass
class InputLabel:
    """One physical input of the recording interface. Inputs aren't named
    or set up any more: every input of the interface is listened to, and
    auto-detect works out what's played from the sound alone, wherever it
    comes in. `label` is "Input <channel>" (input_name), made up as needed
    (StudioConfig.resolve_input)."""
    label: str        # "Input 2"
    device: str       # device name
    channel: int      # 1-based channel number on that device


def input_name(channel: int) -> str:
    return f"Input {channel}"


def input_channel(name: str) -> int | None:
    """input_name's channel back, or None for anything else."""
    m = re.fullmatch(r"\s*input\s+(\d+)\s*", name or "", re.IGNORECASE)
    return int(m.group(1)) if m and int(m.group(1)) >= 1 else None


@dataclass
class Instrument:
    """An instrument input configuration."""
    # Not set up, and not saved: the input this instrument was last heard
    # on ("Input 2", input_name), filled in from StudioConfig.heard_inputs
    # on load; "Input 1" before it's ever been heard. "" for a MIDI one.
    input_label: str = ""
    # Manufacturer and model, e.g. "Fender American Stratocaster" — this
    # is also what identifies the instrument everywhere (lookups, take
    # filing, session logs, the Record tab's auto-detect display, etc.).
    # There's no separate free-text "name" field — full_name plus label
    # (below) is the whole identity: full_name says which specific piece
    # of gear, label says what type it is. Required in practice (see
    # StudioConfig.validate()) even though the dataclass default is ""
    # for a config saved before this field existed.
    full_name: str = ""
    # Instrument-type category, one of INSTRUMENT_LABELS — see that
    # constant's comment for what it's used for. "" only for a config
    # saved before this field existed; Studio Setup requires a real
    # value going forward (see StudioConfig.validate()).
    label: str = ""
    musician: str = ""
    # Expected fundamental-frequency range for the realtime instrument
    # classifier (see audio/instrument_classifier.py) — both 0.0 (the
    # default) means "not set", which falls back to label's default
    # range instead. Hand-edit these in studio_config.json to tune the
    # classifier; no Studio Setup UI for them yet.
    freq_min_hz: float = 0.0
    freq_max_hz: float = 0.0
    # String/target notes for the Record tab's tuner (see audio/pitch.py,
    # audio/instrument_classifier.py's TunerTracker), low to high, e.g.
    # ["E2","A2","D3","G3","B3","E4"] for standard-tuned guitar. Empty
    # (the default) falls back to pitch.py's DEFAULT_TUNING_BY_LABEL for
    # this instrument's label, same "unset -> label default" convention
    # freq_min_hz/freq_max_hz already use — set via Studio Setup's
    # Instruments table.
    tuning: list[str] = field(default_factory=list)
    # USB MIDI input device name (matched against audio.midi_input.
    # list_midi_devices() the same fuzzy way InputLabel.device is
    # matched against list_audio_devices(), see audio.midi_input.
    # MidiInput) — non-empty makes this a MIDI-driven instrument:
    # instead of listening on an analog input_label channel, the audio
    # engine synthesizes sound from incoming Note On/Off events (see
    # audio/synth.py) and records/monitors that exactly like any other
    # instrument's captured signal. input_label is left blank ("") for
    # a MIDI-driven instrument — see is_midi, which is what every
    # recording/monitoring/auto-detect code path in backend.py actually
    # branches on rather than re-checking midi_device directly.
    midi_device: str = ""
    # Which built-in synth voice renders midi_device's notes — one of
    # MIDI_SYNTH_VOICES ("piano"/"organ" for now, see audio/synth.py).
    # Ignored (and meaningless) unless midi_device is set. "" falls back
    # to audio.synth.DEFAULT_SYNTH_VOICE, the same "unset -> sensible
    # default" convention tuning/freq_min_hz/freq_max_hz above use.
    synth_voice: str = ""
    # This instrument's own live-monitor gain, in percent (100 = unity,
    # matching the dial's own units — see backend.py's adjust_
    # instrument_volume) — deliberately per-instrument rather than one
    # shared "sticky" fader the way backing/takes volume are (see
    # StudioConfig.last_backing_volume/last_takes_volume): a MIDI
    # instrument that's already calibrated sensibly and a quiet passive
    # pickup that genuinely needs boosting have nothing in common, so
    # one dial shared between every instrument means switching
    # instruments is wrong for one of them every time. Clamped to
    # [0, MAX_INSTRUMENT_VOLUME_PERCENT] by adjust_instrument_volume —
    # see that constant's own comment for why a ceiling exists at all.
    # Not editable in Studio Setup (no UI here for it) — set live from
    # the Record page's dial while listening, same "round-trips through
    # this row unedited" reasoning as synth_voice above.
    instrument_volume: int = 100

    @property
    def keyboard_driver(self):
        """The keyboard_drivers.KeyboardDriver describing this MIDI
        instrument's physical controls — which CC is its volume, its voice
        knob, its backing-pitch knob — matched by midi_device. GENERIC_DRIVER
        for an analog instrument or an unrecognized keyboard. These are
        hardware facts defined in code, not settings: see that package."""
        from .keyboard_drivers import driver_for
        return driver_for(self.midi_device)

    @property
    def is_midi(self) -> bool:
        """True if this instrument's signal is synthesized from a USB
        MIDI device (see midi_device's own docstring) rather than
        captured from an analog input_label channel."""
        return bool(self.midi_device.strip())

    @property
    def take_labels(self) -> list[str]:
        """Every label its takes can be filed under: a MIDI instrument's
        are filed under the synth voice they were played on, never its own
        label (processing/splicer.py), so it's each voice; anything else,
        just its label. What the vault gets takes requested of."""
        return list(MIDI_SYNTH_VOICES) if self.is_midi else [self.label or self.full_name]

    @property
    def take_label(self) -> str:
        """The label a take played now is filed under: a MIDI instrument's
        current synth voice, else its label (see take_labels)."""
        if self.is_midi:
            return self.synth_voice if self.synth_voice in MIDI_SYNTH_VOICES else DEFAULT_SYNTH_VOICE
        return self.label or self.full_name


def _migrate_backup_server(data: dict) -> None:
    """The remote vault used to be an rsync destination ("backup_server":
    "host:/path"); it's a takeloom-vault server on that same host now.
    Carry the host over so only pairing is left to do."""
    old = (data.pop("backup_server", "") or "").strip()
    if old and not data.get("vault_server") and ":" in old:
        host = old.split(":", 1)[0].rsplit("@", 1)[-1]
        if host:
            from .vault_client import normalize_vault_url
            data["vault_server"] = normalize_vault_url(host)


def _migrate_cameras(data: dict, known_cameras: list[KnownCamera]) -> None:
    """Configs from before known_cameras: camera_device/camera_label (the
    one configured camera) and extra_cameras become known cameras."""
    old = []
    if data.get("camera_device"):
        old.append((data["camera_device"], data.get("camera_label") or ""))
    old += [(c.get("device", ""), c.get("label", "")) for c in data.get("extra_cameras", []) if c.get("device")]
    for device, label in old:
        if not label and not device.startswith("takeloom-camera:"):
            continue  # a bare avfoundation index: nothing stable to know it by
        key = camera_key(device, label)
        if not any(c.key == key for c in known_cameras):
            known_cameras.append(KnownCamera(key=key, detected_name=label))
    # main_camera: from when one camera was special. Ignored now.
    for legacy in ("camera_device", "camera_label", "extra_cameras", "main_camera"):
        data.pop(legacy, None)


LOCAL_CAMERA_PREFIX = "local:"


def camera_key(device_id: str, detected_name: str) -> str:
    """A camera's stable identity (KnownCamera.key). A local camera's device
    id is an index that can change when cameras come and go (avfoundation),
    so it's known by the name the system reports instead; a Takeloom Camera
    phone's device id ("takeloom-camera:<id>") is already stable."""
    if device_id.startswith("takeloom-camera:"):
        return device_id
    return LOCAL_CAMERA_PREFIX + detected_name


# The settings video-ui's Settings tab owns (camera_settings.py, streaming.py,
# latency.py); the main window owns everything else. Each window's Save
# starts from the config as it is now and changes only its own fields
# (copy_fields), so the two windows, open side by side, never undo each
# other's changes.
STREAMING_FIELDS = (
    "streaming_enabled", "youtube_stream_key", "streaming_extra_targets", "streaming_video_width",
    "streaming_bitrate_kbps", "youtube_oauth_client_id", "youtube_oauth_client_secret", "youtube_oauth_refresh_token",
    "youtube_title_template", "youtube_description_template", "youtube_broadcast_visibility",
)
LATENCY_FIELDS = ("video_latency_compensation_ms",)
VIDEO_SETTINGS_FIELDS = (
    "known_cameras", "video_encoding", "camera_wifi_budget_mbps",
    "video_latency_compensation_ms", *STREAMING_FIELDS,
)


def copy_fields(dest: "StudioConfig", src: "StudioConfig", fields: tuple[str, ...]) -> "StudioConfig":
    """dest, with `fields` taken from src. Returns dest."""
    for name in fields:
        setattr(dest, name, getattr(src, name))
    return dest


@dataclass
class KnownCamera:
    """A camera this machine has seen at least once (StudioConfig.
    known_cameras). Every visible one that's connected is shown and
    recorded — see backend.py's session_cameras."""
    key: str                 # camera_key()
    detected_name: str = ""  # as the system / phone last reported it
    name: str = ""           # the name given on Recording Devices; "" = detected_name
    hidden: bool = False     # never shown or recorded (e.g. a screen capture "camera")
    first_seen: str = ""     # ISO dates
    last_seen: str = ""
    # A Takeloom Camera phone's zoom and pan (phone_camera/framing.py's
    # Framing.to_dict()), sent to it whenever it connects. {} = never set.
    framing: dict = field(default_factory=dict)
    # A Takeloom Camera phone's learned battery drain while running the app,
    # as a fraction of a full charge per hour (phone_camera/battery.py).
    # 0 = not learned yet.
    battery_drain_per_hour: float = 0.0

    @property
    def label(self) -> str:
        return self.name or self.detected_name or self.key


@dataclass
class StudioConfig:
    sample_rate: int = 48000
    buffer_size: int = 512
    output_device: str = ""
    output_channels: int = 2
    projects_dir: str = str(Path.home() / "Takeloom Projects")
    # Studio Session Vault: where continuous session recordings (session.
    # flac, session_video.mp4, session_log.json, ...) are stored, separate
    # from a project (setlist.json, backing_tracks/, completed_takes/ —
    # the actual song-level outputs) — see takeloom/vault.py.
    # "local" | "remote" | "both". "remote" uploads to vault_server (below)
    # and then deletes the local copy once that's verified; "both" uploads
    # but keeps the local copy too; "local" never syncs.
    session_vault_mode: str = "local"
    # Where a session's videos get encoded after it ends (the heavy part of
    # processing: every camera's whole-session video, re-encoded with its
    # watermark). "local" | "vault": "vault" leaves them to the vault
    # server's CPU (video/render_jobs.py), for a vault that's a capable
    # computer rather than a low-powered NAS. Only used with "remote"
    # vault storage, and only when the vault says it can (ffmpeg with
    # libx264); otherwise this machine encodes as usual.
    video_encoding: str = "local"
    # Speakers play only the instrument; the headphones get the full mix
    # with the backing track (audio/engine.py's speaker_channels). The
    # audio stream then has 4 outputs: playback 1-2 is the speakers', 3-4
    # the headphones'. It needs the audio interface routed to match — on
    # the studio's Scarlett 4i4, in Focusrite Control 2: Output 1-2 from
    # Mix A (inputs + Playback 1-2), Headphones from Mix B (inputs +
    # Playback 3-4); see audio/scarlett2_direct_monitor.py. Keeps the
    # backing track (copyrighted) out of the room, so the phones' mics
    # (the "atmospheric" sound) only ever hear the instrument, which is
    # also what lines their video up (phone_camera/sync.py).
    speaker_split: bool = False
    # With speaker_split: a short chirp through the speakers whenever
    # they've been quiet for a while (audio/sync_click.py), so the phones
    # always hear something to line their video up with.
    sync_clicks: bool = True
    session_vault_path: str = str(Path.home() / "Documents" / "Takeloom Studio Vault")
    # The remote vault: a `takeloom-vault` server (this repo's vault_server/
    # folder), e.g. "http://tank2.lan:51824" — see takeloom/vault_client.py.
    # vault_server_token is what pairing with it issued ("" = not paired).
    vault_server: str = ""
    vault_server_token: str = ""
    inspiration_server: str = ""  # e.g. "http://myserver:8000"
    inspiration_api_key: str = ""
    inspiration_volume: float = 1.0
    last_backing_volume: int = 70  # remembered mixer level, seeded onto every newly loaded track
    last_takes_volume: int = 100
    # No last_instrument_volume here — unlike backing/takes (one shared
    # "sticky" fader), instrument volume is per-Instrument (see
    # Instrument.instrument_volume's own comment for why) and lives on
    # each Instrument entry below instead.
    last_selected_project: str = ""  # prefilled on the Record tab at startup
    last_selected_instrument: str = ""
    # The old hand-tuned round trip, no longer set anywhere: takes are lined
    # up by each node's measured latency (take_alignment.py). Only a
    # fallback for a setup that hasn't been measured yet (backend.py's
    # _session_latency).
    latency_compensation_ms: float = 0.0
    video_latency_compensation_ms: float = 0.0  # ms to shift video relative to audio when muxing recordings
    # Total Wi-Fi bandwidth the Takeloom Camera phones' live feeds share
    # (phone_camera/bandwidth.py). Their recordings don't count: they're
    # uploaded after the session.
    camera_wifi_budget_mbps: float = 20.0
    studio_musician: str = ""
    studio_name: str = ""
    studio_location: str = ""
    # Every camera ever seen, named in video-ui's Settings › Cameras. All the
    # visible, connected ones are shown and recorded each session, as a set:
    # each makes its own whole-session video, and every take can be watched
    # from any of them (backend.py's session_cameras, take_video.py).
    known_cameras: list[KnownCamera] = field(default_factory=list)
    streamdeck_id: str = ""     # serial number of the selected physical Stream Deck; empty = don't connect to one
    streamdeck_label: str = ""  # human-friendly Stream Deck name, for display only
    # Keyed by instrument *label* (one of INSTRUMENT_LABELS), not by which
    # specific Instrument/full_name — takes are filed by label (see
    # project.py's TrackEntry.preferred_takes), and two instruments can
    # share one label, so there's no other coherent way to know which
    # settings apply once you're just looking at a stored take. See
    # compressor_for_label(). Missing a key means "never configured" —
    # compressor_for_label() falls back to CompressorSettings()'s default
    # (disabled), not to some other label's settings.
    compressor_settings: dict[str, CompressorSettings] = field(default_factory=dict)
    streaming_enabled: bool = False  # stream every session live while it records; see takeloom/streaming.py
    youtube_stream_key: str = ""  # from YouTube Studio's "Go Live" stream settings
    # More places to stream to at the same time as YouTube: full RTMP(S)
    # URLs, stream key included (rtmp://live.twitch.tv/app/<key>, ...).
    # Only when the vault makes the stream (phone_camera/vault_stream.py).
    streaming_extra_targets: list[str] = field(default_factory=list)
    # Matches STREAM_QUALITY_PRESETS[0] in takeloom/streaming.py — the
    # Streaming tab's quality dropdown writes both together as one unit.
    streaming_video_width: int = 1280  # 0 means "stream at the source resolution, unscaled"
    streaming_bitrate_kbps: int = 3000
    # The vault's Streaming page's "Dry run" (read as each session opens):
    # the vault makes the stream but sends it nowhere, recording it into
    # the session instead, and no YouTube broadcast is made here.
    streaming_dry_run: bool = False
    # YouTube Data API OAuth ("Connect YouTube Account" on the Streaming
    # tab) — lets each session's stream get a real title, since RTMP itself
    # carries no metadata channel. See takeloom/youtube_api.py.
    youtube_oauth_client_id: str = ""
    youtube_oauth_client_secret: str = ""
    youtube_oauth_refresh_token: str = ""  # "" means not connected
    # Filled in per session by render_stream_template() — see its docstring
    # for the available {placeholder} names.
    youtube_title_template: str = "{date} * {musician} * {setlist}"
    youtube_description_template: str = "{studio}, {studio-location}, {instrument name}"
    youtube_broadcast_visibility: str = "unlisted"  # "public" | "unlisted" | "private"
    # YouTube's license for each stream (the vault's Streaming page):
    # "youtube" (Standard YouTube License) or "creativeCommon" (CC BY).
    youtube_broadcast_license: str = "youtube"
    # This computer's install follows GitHub's main, updating on each
    # launch (see update_check.py). None = never set: on for an install
    # that's already following main, off otherwise.
    development_mode: bool | None = None
    window_width: int = 1100  # remembered main window size, so it reopens as it was left
    window_height: int = 650
    # The audio interface recorded from; "" means output_device's (the
    # same interface, which it always is in practice).
    input_device: str = ""
    # Instrument full_name -> the input channel auto-detect last heard it
    # on (backend.py's start_auto_detect_instrument): where it's recorded
    # from. Never set up by hand.
    heard_inputs: dict[str, int] = field(default_factory=dict)
    instruments: list[Instrument] = field(default_factory=list)

    @property
    def recording_device(self) -> str:
        return self.input_device or self.output_device

    def set_heard_input(self, instrument_name: str, channel: int) -> None:
        inst = self.get_instrument(instrument_name)
        if inst is None or inst.is_midi:
            return
        self.heard_inputs[inst.full_name] = channel
        inst.input_label = input_name(channel)

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.sample_rate not in VALID_SAMPLE_RATES:
            errors.append(f"Invalid sample rate: {self.sample_rate}. Must be one of {VALID_SAMPLE_RATES}")
        if self.buffer_size not in VALID_BUFFER_SIZES:
            errors.append(f"Invalid buffer size: {self.buffer_size}. Must be one of {VALID_BUFFER_SIZES}")
        if self.output_channels < 1:
            errors.append("Output channels must be >= 1")
        # With a vault, the stream key is the vault's (its Streaming page),
        # read as each session opens: nothing to check here beforehand.
        if (self.streaming_enabled and not self.youtube_stream_key.strip() and not self.streaming_dry_run
                and not self.vault_server.strip()):
            errors.append("Streaming is enabled but no YouTube stream key is set.")
        if self.session_vault_mode not in ("local", "remote", "both"):
            errors.append(f"Invalid vault mode: {self.session_vault_mode}. Must be 'local', 'remote', or 'both'.")
        if self.video_encoding not in ("local", "vault"):
            errors.append(f"Invalid video encoding place: {self.video_encoding}. Must be 'local' or 'vault'.")
        if self.session_vault_mode in ("remote", "both") and not self.vault_server.strip():
            errors.append(f"Vault mode is '{self.session_vault_mode}' but no remote vault server is set.")
        for inst in self.instruments:
            if not inst.full_name.strip():
                errors.append("Every instrument needs a full name (manufacturer/model).")
            if inst.label not in INSTRUMENT_LABELS:
                errors.append(
                    f"Instrument '{inst.full_name or '(unnamed)'}' needs a label "
                    f"(one of {', '.join(INSTRUMENT_LABELS)})."
                )
            if inst.is_midi and inst.synth_voice and inst.synth_voice not in MIDI_SYNTH_VOICES:
                errors.append(
                    f"Instrument '{inst.full_name or '(unnamed)'}' has an unrecognized MIDI voice "
                    f"'{inst.synth_voice}' (must be one of {', '.join(MIDI_SYNTH_VOICES)})."
                )
            if not (0 <= inst.instrument_volume <= MAX_INSTRUMENT_VOLUME_PERCENT):
                errors.append(
                    f"Instrument '{inst.full_name or '(unnamed)'}' has an out-of-range volume "
                    f"({inst.instrument_volume}% — must be 0-{MAX_INSTRUMENT_VOLUME_PERCENT}%)."
                )
        return errors

    def label_for_instrument(self, instrument_name: str) -> str:
        """instrument_name's (a full_name) own label — what actually
        keys TrackEntry.preferred_takes/take filenames (see
        processing/splicer.py), used wherever "does this song still need
        a take" is decided (ui/record.py's setlist
        checkmark) so that, say, a Telecaster take counts as satisfying a
        slot for a Stratocaster too, since both are "electric-guitar".
        Falls back to instrument_name itself if it doesn't resolve to a
        configured instrument, or that instrument has no label set —
        not a broader match, but still enough to look up its own exact
        take under whatever string it was actually filed under."""
        inst = self.get_instrument(instrument_name)
        return inst.label if inst is not None and inst.label else instrument_name

    def compressor_for_label(self, label: str) -> CompressorSettings:
        """This label's compressor settings — see AudioEngine._callback
        (live monitoring) and backend.py's get_take_playback_path/Mixer.add_source
        (playback of a previously-recorded take) for where this actually
        gets applied. A recorded take file itself is always raw/
        uncompressed on disk regardless of this; the compressor only ever
        shapes what gets *heard*, live or on playback, never what gets
        written. Disabled CompressorSettings() default if `label` has
        never been configured."""
        return self.compressor_settings.get(label, CompressorSettings())

    def get_instrument(self, name: str) -> Instrument | None:
        for inst in self.instruments:
            if inst.full_name.lower() == name.lower():
                return inst
        return None

    def resolve_input(self, label: str) -> InputLabel | None:
        """The recording interface's input `label` ("Input 2") names, or
        None if it names none (or there's no interface set)."""
        channel = input_channel(label)
        if channel is None or not self.recording_device:
            return None
        return InputLabel(input_name(channel), self.recording_device, channel)

    def to_dict(self) -> dict:
        data = asdict(self)
        for inst in data["instruments"]:
            inst.pop("input_label", None)  # runtime only: heard_inputs is what's kept
        return data

    @classmethod
    def from_dict(cls, data: dict) -> StudioConfig:
        def _filtered(d: dict, dc: type) -> dict:
            # Drops now-removed keys from configs saved by an older version
            # (e.g. a known_remote's once-editable "port") instead of the
            # dataclass constructor rejecting them outright.
            return {k: v for k, v in d.items() if k in dc.__dataclass_fields__}

        data = dict(data)
        _migrate_backup_server(data)
        # Named inputs (input_labels, each instrument's input_label) are
        # gone: their interface becomes input_device (unless it's the output
        # one), and each instrument's channel where it was last heard.
        old_labels = {(il.get("label") or "").lower(): il for il in data.pop("input_labels", []) or []
                      if isinstance(il, dict)}
        heard = {k: int(v) for k, v in (data.pop("heard_inputs", None) or {}).items() if isinstance(v, int)}
        if old_labels and not data.get("input_device"):
            device = next(iter(old_labels.values())).get("device") or ""
            if device and device != data.get("output_device"):
                data["input_device"] = device
        instruments = []
        for i in data.pop("instruments", []):
            inst = Instrument(**_filtered(i, Instrument))
            old = old_labels.get((i.get("input_label") or "").lower())
            if old and inst.full_name not in heard and isinstance(old.get("channel"), int):
                heard[inst.full_name] = old["channel"]
            inst.input_label = "" if inst.is_midi else input_name(heard.get(inst.full_name, 1))
            instruments.append(inst)
        data.pop("known_remotes", None)  # remote mode's, gone
        data.pop("camera_sources", None)  # always on now: a session's cameras are sources (phone_camera/sources.py)
        data.pop("remote_authorized_clients", None)  # paired with this machine's own phone server, gone
        known_cameras = [KnownCamera(**_filtered(c, KnownCamera)) for c in data.pop("known_cameras", [])]
        _migrate_cameras(data, known_cameras)
        compressor_settings = {
            label: CompressorSettings(**_filtered(cs, CompressorSettings))
            for label, cs in data.pop("compressor_settings", {}).items()
        }
        filtered = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(
            **filtered,
            heard_inputs=heard,
            instruments=instruments,
            known_cameras=known_cameras,
            compressor_settings=compressor_settings,
        )

    def save(self, path: Path = DEFAULT_CONFIG_PATH) -> None:
        atomic_write_text(path, json.dumps(self.to_dict(), indent=2))

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> StudioConfig:
        if not path.exists():
            return cls()
        return cls.from_dict(json.loads(path.read_text()))

    @classmethod
    def exists(cls, path: Path = DEFAULT_CONFIG_PATH) -> bool:
        return path.exists()
