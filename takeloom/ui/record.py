"""Record page: pick an instrument + project, choose a track from the
project's setlist, preview the camera, and record a take.

Everything here goes through `app_state.backend`, a `LocalBackend` talking
directly to this machine's hardware.
This frame itself never touches `sounddevice`/`cv2`/`ffmpeg` directly: all
device/take/camera-preview work happens inside the backend, and this frame
just reflects whatever state it reports back (via `recording_status`/
`preview_paused`/`preview_resumed` events, and streamed preview frames).
"""

from __future__ import annotations

import io
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from ..audio.pitch import TunerSmoother
from ..audio.synth import DEFAULT_SYNTH_VOICE, SYNTH_VOICES
from ..backend import SESSION_OPEN_CANCELLED, BackendError, StartRecordingRequest
from ..streamdeck_controller import STOP_SESSION_KEY
from ..config import StudioConfig
from ..inspiration import average_duration
from ..project import SESSION_SETLIST, Setlist, TrackEntry
from ..recording_driver import RecordingDeckDriver
from ..utils import format_duration
from .add_to_setlist_chooser import AddToSetlistChooser
from .app_state import AppState
from .instrument_colors import color_for_label
from .level_meter import LevelMeter
from .tuner_meter import TunerMeter
from .new_project_dialog import NewProjectDialog
from .setlist_row import SetlistRow
from .song_set_dialog import SongSetDialog
from .streamdeck_emulator import StreamDeckEmulator
from .video_check_dialog import VideoCheckDialog

# Ring thickness (px) a connected-instrument box gets once auto-detect
# picks it out, and the two sizes its own instrument-name text switches
# between — see RecordFrame._mark_device_identified/_make_device_box.
_BOX_HIGHLIGHT_THICKNESS = 3
_BOX_NAME_FONT_NORMAL = ("TkDefaultFont", 10, "bold")
_BOX_NAME_FONT_IDENTIFIED = ("TkDefaultFont", 18, "bold")


class RecordFrame(ttk.Frame):
    """Instrument/project/track picker, camera preview, and recording."""

    def __init__(self, master: tk.Misc, app_state: AppState) -> None:
        super().__init__(master)
        self.app_state = app_state
        self.config_obj: StudioConfig | None = None
        self._project_names: list[str] = []
        # Run once the setlist being loaded is (_switch_to_instrument_setlist).
        self._after_setlist_loaded = None
        self._pulled_setlists = False
        self._project_name: str | None = None
        self._setlist: Setlist | None = None
        # One SetlistRow widget per current track, rebuilt from scratch by
        # _refresh_setlist on every change — see that method's docstring
        # comment. Parallel array, same order as self._setlist.tracks
        # (kept in sync by every mutator: _on_row_motion/_on_delete_track).
        self._setlist_rows: list[SetlistRow] = []
        # Per-track-index preview of what each song set slot
        # would draw right now for each installed instrument label (None
        # for an ordinary, non-filter track) — see backend.py's
        # get_filter_slot_previews. Fetched once when a project is opened
        # (_on_setlist_loaded) and deliberately left stale afterward so
        # the "next up" picks shown stay put for the rest of that visit
        # rather than re-randomizing every setlist redisplay; only
        # refetched when the track count changes (_apply_refreshed_setlist)
        # or a song set's songs are edited (_on_edit_song_set).
        self._filter_previews: list[dict | None] = []
        # Whether the setlist can currently be clicked/reordered/right-
        # clicked at all — mirrors the old tk.Listbox's own "disabled"
        # state (see _set_controls_enabled), which used to block native
        # selection changes for free; SetlistRow has no such built-in
        # concept, so this is checked by hand in _on_row_press.
        self._setlist_interactive = True

        self._selected_track: TrackEntry | None = None
        self._selected_track_index: int | None = None
        # Index the current click-and-drag started at, and whether it's
        # actually moved a track (vs. just being a plain click) — see
        # _on_row_press/_on_row_motion/_on_row_release.
        self._drag_index: int | None = None
        self._drag_moved = False

        # "idle" (no session) | "waiting" (session open, track cued or
        # between songs) | "recording" (backing playing). Non-idle means a
        # session — the one continuous recording — is running, which locks
        # the project/track controls for its whole duration.
        self._phase = "idle"
        self._video_check_phase = "idle"  # "idle" | "recording"
        # A session already open when this tab attached to its backend
        # (is_recording, asked in _attach_backend): keeps the screen on
        # (sleep_guard) until the session's own next event says where it's at.
        self._session_open_at_attach = False
        # Name of whichever instrument backend.py's start_auto_detect_
        # instrument locked onto — "" until it has (see _begin_identify/
        # _handle_auto_detect_status). This is what a session actually
        # starts with; there's no manual instrument picker anymore.
        self._detected_instrument = ""
        # Whether that instrument is MIDI-driven (config.Instrument.
        # is_midi) — set alongside _detected_instrument by _handle_auto_
        # detect_status's "detected" branch, and what controls whether
        # the "Sound" picker (self.synth_voice_row, built in _build_left)
        # is shown at all; meaningless while this is "" or False.
        self._detected_is_midi = False
        # Sub-state of an "idle" _phase — see the "instrument identify
        # cycle" section below for the full "idle" -> "identifying" ->
        # "ready" -> (Play opens a session) flow.
        self._identify_state = "idle"
        # Which idle button ("Start Local"=False, "Start Streaming"=True)
        # kicked off the current _identify_state != "idle" cycle — read
        # back by _confirm_start() once Play is pressed.
        self._pending_streaming = False
        # Tk equivalent of RecordingDeckDriver.tuner_note/tuner_cents/
        # _tuner_smoother — see the tuner_meter widget built in
        # _build_left and _handle_tuner_status below. Only meaningful
        # (and only ever set) while self._identify_state != "idle".
        self._tuner_note: str | None = None
        self._tuner_cents = 0.0
        self._tuner_smoother = TunerSmoother()
        self._monitoring_mode = "production"  # "production" | "recording" — refreshed in _on_loaded
        self._preview_sub = None
        # camera_device -> {"frame", "image", "caption", "imgtk", "width"}: one
        # tile per backend.session_cameras() entry, all the same size (the
        # cameras are a set; none is the main one) — see _rebuild_preview_tiles.
        self._preview_tiles: dict[str, dict] = {}
        self._preview_cameras: list[tuple[str, str]] = []
        # camera_device -> backend.camera_versions() entry, for the
        # Takeloom Camera phones: shown in their tile's caption.
        self._camera_versions: dict[str, dict] = {}
        # camera_device -> its latest preview_error, kept so a tile built
        # after the error arrived still shows it.
        self._preview_errors: dict[str, str] = {}
        # (kind, device_name) -> {"frame", "instrument_var", "instrument_label"}
        # for the "Connected Instruments" panel at the top of the left
        # column — see _build_connected_devices_panel/_refresh_connected_
        # devices. kind is "midi" or "audio"; device_name is the raw MIDI
        # port name for a MIDI box, or the configured InputLabel's own
        # label for an audio one. Populated the moment the Record page
        # loads, independent of Start/auto-detect — see that method's
        # own docstring for why.
        self._device_boxes: dict[tuple[str, str], dict] = {}

        self._current_backend = None
        self._streamdeck_driver = RecordingDeckDriver(
            self.app_state.backend,
            resolve_start_request=self._build_selected_request,
            on_video_check_result=self._on_streamdeck_video_check_result,
            log=self._log_streamdeck,
        )
        self.app_state.add_listener(self._on_app_state_changed)
        self.bind("<Destroy>", self._on_destroy)

        ttk.Label(self, text="Loading...").pack(anchor="w")
        self._attach_backend()

        threading.Thread(target=self._connect_streamdeck, daemon=True).start()

        self.after(50, self._poll_levels)
        self.after(3000, self._poll_connected_devices)

    # --- StreamDeck (shared RecordingDeckDriver — see recording_driver.py) ---

    def _connect_streamdeck(self) -> None:
        if not self._streamdeck_driver.connect(key_callback=self._on_streamdeck_key):
            if self._streamdeck_driver.streamdeck.last_error:
                print(
                    f"StreamDeck: found a device but could not connect — "
                    f"{self._streamdeck_driver.streamdeck.last_error}"
                )

    def _on_streamdeck_key(self, key: str) -> None:
        # Marshal onto the Tk thread before the driver runs — resolve_start_
        # request() reads Tk StringVars and on_video_check_result() may open
        # a Toplevel, neither of which is safe off the Tk thread.
        if key == STOP_SESSION_KEY:
            # Not through the Tk thread: a press still working there (Play,
            # opening a session) mustn't hold Stop up.
            self._streamdeck_driver.stop_session(on_done=lambda: self.after(0, self._after_stop_session))
            return
        self.after(0, lambda: self._streamdeck_driver.handle_key(key))

    def _on_streamdeck_video_check_result(self, path: Path, has_video: bool) -> None:
        self.after(0, lambda: VideoCheckDialog(self, path, has_video) if self.winfo_exists() else None)

    def _log_streamdeck(self, message: str) -> None:
        def apply() -> None:
            if self.winfo_exists() and hasattr(self, "status_var"):
                self.status_var.set(message)
        self.after(0, apply)

    # --- async backend calls (thread hop + marshal back onto the Tk thread) ---

    def _run_backend(self, fn, on_done=None) -> None:
        """Run `fn()` on a worker thread and, once it finishes, call
        `on_done(result, error)` back on the Tk thread (`error` is a message
        string if `fn` raised BackendError, else None and `result` holds
        whatever `fn` returned). Pass no `on_done` for fire-and-forget calls."""
        def worker() -> None:
            try:
                result, error = fn(), None
            except BackendError as e:
                result, error = None, str(e)
            if on_done is not None:
                self.after(0, lambda: on_done(result, error))

        threading.Thread(target=worker, daemon=True).start()

    # --- backend attach / (re)load ---

    def _attach_backend(self) -> None:
        if self._current_backend is not None:
            self._current_backend.off_event(self._on_backend_event)
            if not self._detected_instrument:
                try:
                    self._current_backend.stop_auto_detect_instrument()
                except BackendError:
                    pass
        self._stop_preview()
        self._detected_instrument = ""
        self._detected_is_midi = False
        self._identify_state = "idle"
        self._pending_streaming = False
        self._tuner_note = None
        if hasattr(self, "detected_instrument_var"):
            self.detected_instrument_var.set("")
            self.auto_detect_status_var.set("")
        self._current_backend = self.app_state.backend
        self._current_backend.on_event(self._on_backend_event)
        self._streamdeck_driver.rebind_backend(self._current_backend)
        self._clear_selection()
        self._load()
        self._check_session_open()

    def _check_session_open(self) -> None:
        """Opened (or reconnected) partway through a session: keep the screen
        on from now, not just from its next phase change."""
        backend = self._current_backend

        def on_done(result, error) -> None:
            if error is None and backend is self._current_backend:
                self._session_open_at_attach = bool(result)
                self._update_recording_active()

        self._run_backend(backend.is_recording, on_done)

    def _on_app_state_changed(self) -> None:
        if self.app_state.backend is not self._current_backend:
            self._attach_backend()

    def _load(self) -> None:
        backend = self.app_state.backend

        def on_done(result: tuple | None, error: str | None) -> None:
            config, projects, monitoring_mode = result if result is not None else (None, [], "production")
            self._on_loaded(config, projects, monitoring_mode, error)

        def load() -> tuple:
            if not self._pulled_setlists:
                # Setlists made or changed on another node come down from
                # the vault once, on launch.
                self._pulled_setlists = True
                backend.pull_setlists()
            return backend.get_config(), backend.list_projects(), backend.get_monitoring_mode()

        self._run_backend(load, on_done)

    def _on_loaded(
        self, config: StudioConfig | None, projects: list[str], monitoring_mode: str, error: str | None,
    ) -> None:
        if not self.winfo_exists():
            return  # app closed (or frame torn down) before this load finished
        for child in self.winfo_children():
            child.destroy()
        # The setlist rows just went with their parent frame — drop the
        # stale references, or _on_project_change's _clear_selection below
        # (and any later reattach) would configure destroyed widgets.
        self._setlist_rows = []
        if error or config is None:
            ttk.Label(self, text=error or "Could not load configuration.", foreground="#b00020").pack(anchor="w")
            return
        self.config_obj = config
        self._project_names = projects
        self._monitoring_mode = monitoring_mode

        left = ttk.Frame(self)
        left.grid(row=0, column=0, sticky="new", padx=(0, 10))
        right = ttk.Frame(self)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self.columnconfigure(0, weight=1, uniform="record_halves")
        self.columnconfigure(1, weight=1, uniform="record_halves")
        self.rowconfigure(0, weight=1)

        self._build_left(left)
        self._build_right(right)
        self._build_loading_overlay()

        self._start_preview()
        self._on_project_change()

    # --- loading overlay (shown while a project's setlist + inspiration-
    # filter previews are being fetched — see _on_project_change/_on_setlist_
    # loaded/_apply_filter_previews) ---

    def _build_loading_overlay(self) -> None:
        """Built once, on top of both columns via place() (independent of
        their own grid layout) — shown/hidden by (re)calling place()/
        place_forget() rather than being torn down and rebuilt, since it
        needs to appear the instant a project switch starts, before
        there's anything new to show yet."""
        overlay = tk.Frame(self, background="#f5f5f5")
        center = tk.Frame(overlay, background="#f5f5f5")
        center.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(
            center, text="Loading project...", font=("TkDefaultFont", 16, "bold"), background="#f5f5f5",
        ).pack()
        self.loading_status_var = tk.StringVar(value="")
        tk.Label(
            center, textvariable=self.loading_status_var, foreground="#666666", background="#f5f5f5",
        ).pack(pady=(6, 0))
        self._loading_overlay = overlay

    def _show_loading_overlay(self, status: str = "") -> None:
        if not hasattr(self, "_loading_overlay"):
            return  # frame hasn't finished its own initial build yet
        self.loading_status_var.set(status)
        self._loading_overlay.place(x=0, y=0, relwidth=1, relheight=1)
        self._loading_overlay.lift()

    def _hide_loading_overlay(self) -> None:
        if hasattr(self, "_loading_overlay"):
            self._loading_overlay.place_forget()

    # --- left column: instrument/project/preview/controls ---

    def _build_left(self, left: ttk.Frame) -> None:
        row = 0
        ttk.Label(left, text="Record", font=("TkDefaultFont", 14, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 12)
        )
        row += 1

        row = self._build_connected_devices_panel(left, row)

        # No more manual Instrument dropdown — pressing Start Local/Start
        # Streaming (on the on-screen Stream Deck emulator below) kicks off
        # backend.py's start_auto_detect_instrument(), which listens across
        # every configured instrument's own channel at once and locks onto
        # whichever one the classifier commits to; that becomes "the
        # instrument" the session Play then opens uses, same role the
        # dropdown used to play. Redetect here is a convenience duplicate
        # of the deck's own Re-identify tile (_redo_identify) — same
        # action, two entry points. See _handle_auto_detect_status/
        # _begin_identify.
        #
        # detected_instrument_var itself is kept (still updated
        # throughout the identify cycle) but no longer rendered here —
        # the connected-instruments panel above is what shows which
        # instrument was found now (see _mark_device_identified: the
        # matching box is what's left on screen, enlarged, once
        # detection commits), so a second, separate "here's what we
        # found" label directly under it was just the same answer twice.
        detect_row = ttk.Frame(left)
        detect_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 2))
        self.detected_instrument_var = tk.StringVar(value="")
        self.redetect_button = ttk.Button(detect_row, text="Redetect", command=self._redo_identify)
        self.redetect_button.pack(side="left")
        self.redetect_button.state(["disabled"])  # enabled once identifying/ready — see _set_controls_enabled
        row += 1

        self.auto_detect_status_var = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.auto_detect_status_var, foreground="#666666", wraplength=360).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 12)
        )
        row += 1

        # Only shown once auto-detect commits to a MIDI-driven instrument
        # (self._detected_is_midi — see _handle_auto_detect_status's
        # "detected" branch, which grid()/grid_remove()s this and sets
        # synth_voice_var to whatever's currently playing) and stays up
        # right through an active session, not just the "ready" phase —
        # a MIDI instrument's sound is meant to be changeable live while
        # playing, not just chosen once before Record. Selecting a new
        # value calls backend.set_synth_voice immediately (see _on_synth_
        # voice_changed); there's no separate "apply" step.
        self.synth_voice_row = ttk.Frame(left)
        self.synth_voice_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(self.synth_voice_row, text="Sound").pack(side="left", padx=(0, 8))
        self.synth_voice_var = tk.StringVar(value=DEFAULT_SYNTH_VOICE)
        self.synth_voice_combo = ttk.Combobox(
            self.synth_voice_row, textvariable=self.synth_voice_var, values=SYNTH_VOICES,
            state="readonly", width=12,
        )
        self.synth_voice_combo.pack(side="left")
        self.synth_voice_combo.bind("<<ComboboxSelected>>", self._on_synth_voice_changed)
        self.synth_voice_row.grid_remove()
        row += 1

        # Tk equivalent of streamdeck_controller.py's touchscreen tuner
        # needle — only shown while self._identify_state == "identifying"
        # (see _begin_identify/_redo_identify, which grid() it, and
        # _handle_auto_detect_status's "detected" branch, which grid_
        # remove()s it again once a scan locks onto an instrument).
        self.tuner_meter = TunerMeter(left)
        self.tuner_meter.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.tuner_meter.grid_remove()
        row += 1

        # The sound check (backend.py's "sound_check_status"): the
        # identified instrument's input level and which way to turn the
        # gain, alongside the tuner until Play — and the audio interface's
        # own Auto Gain where it has one (a Scarlett 4i4's inputs 1 and 2).
        # See _handle_sound_check_status.
        self.sound_check_row = ttk.Frame(left)
        self.sound_check_row.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.sound_check_var = tk.StringVar(value="")
        self.sound_check_label = ttk.Label(self.sound_check_row, textvariable=self.sound_check_var, wraplength=300)
        self.sound_check_label.pack(side="left", fill="x", expand=True)
        self.auto_gain_button = ttk.Button(self.sound_check_row, text="Auto Gain", command=self._auto_gain)
        self.sound_check_row.grid_remove()
        row += 1

        # Never picked here: every session plays Up next, which the vault
        # makes for the identified instrument (its requested takes, then
        # its overflow setlist — set on the vault's Setlists page).
        ttk.Label(left, text="Setlist").grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=4)
        self.project_var = tk.StringVar(value=SESSION_SETLIST)
        self.up_next_var = tk.StringVar(
            value="Up next: from the vault once the instrument's identified — its requested takes, then its "
                  "overflow setlist (the vault's Setlists page).")
        ttk.Label(left, textvariable=self.up_next_var, wraplength=320, foreground="#444444").grid(
            row=row, column=1, sticky="w", pady=4)
        row += 1

        if not self.config_obj.instruments:
            ttk.Label(
                left, text="No instruments configured. Set them up on the Studio Setup tab first.",
                foreground="#b00020",
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
            row += 1

        left.columnconfigure(1, weight=1)
        self.refresh_devices_button = ttk.Button(
            left, text="↻ Refresh Devices", command=self._on_refresh_devices,
        )
        self.refresh_devices_button.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        row += 1

        self.preview_area = ttk.Frame(left)
        self.preview_area.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.preview_area.columnconfigure(0, weight=1, uniform="preview_tiles")
        self.preview_area.columnconfigure(1, weight=1, uniform="preview_tiles")
        self._preview_tiles = {}
        self._preview_cameras = []
        self._preview_placeholder = tk.Label(
            self.preview_area, background="#1a1a1a", foreground="white", text="No camera preview",
        )
        self._preview_placeholder.grid(row=0, column=0, columnspan=2, sticky="ew")
        row += 1

        ttk.Label(left, text="Instrument", foreground="#666666").grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1
        self.instrument_meter = LevelMeter(left)
        self.instrument_meter.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        row += 1

        ttk.Label(left, text="Backing Track", foreground="#666666").grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1
        self.backing_meter = LevelMeter(left)
        self.backing_meter.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        row += 1

        self.selection_var = tk.StringVar(value="No track selected")
        ttk.Label(left, textvariable=self.selection_var).grid(row=row, column=0, columnspan=2, sticky="w")
        row += 1

        self.status_var = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.status_var, foreground="#2a7d2a", wraplength=360).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        row += 1

        self.streamdeck_emulator = StreamDeckEmulator(left, on_key=self._on_emulator_key)
        self.streamdeck_emulator.grid(row=row, column=0, columnspan=2, pady=(8, 0))
        self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
        self.streamdeck_emulator.update_monitoring_mode(self._monitoring_mode)
        row += 1

        self.video_check_button = ttk.Button(
            left, text="Video Check", command=self._on_toggle_video_check,
        )
        self.video_check_button.grid(row=row, column=0, columnspan=2, pady=(4, 0))
        if not self.config_obj.instruments or not self._project_names:
            self.video_check_button.state(["disabled"])

    # --- connected instruments panel (top of left column) ---
    #
    # Deliberately independent of the Start/auto-detect cycle below: a
    # box for every *configured Instrument* whose own device is
    # currently connected appears the moment the Record page loads,
    # already labeled with that instrument's name — not one box per raw
    # device. That distinction matters in practice: a device with no
    # instrument configured on it at all (e.g. an audio interface's own
    # unused MIDI DIN port) never gets a box, since there's nothing to
    # call it; and two different instruments sharing one physical device
    # (a bass and a guitar both wired through the same audio interface,
    # a home rig's two MIDI keyboards that both happen to still say the
    # same generic port name) each still get their own box, since each
    # is independently "ready to record" the moment that shared device
    # is connected — you just don't know which one is actually being
    # played until you press Start. That's what auto-detect answers:
    # once it commits (_handle_auto_detect_status's "detected" branch),
    # the one matching box is highlighted (a colored ring — see
    # _mark_device_identified/_reset_device_identifications), not
    # relabeled, since every box already shows its own instrument's name
    # from the moment it appeared.

    def _build_connected_devices_panel(self, left: ttk.Frame, row: int) -> int:
        ttk.Label(left, text="Connected Instruments", foreground="#666666").grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1
        self.connected_devices_frame = ttk.Frame(left)
        self.connected_devices_frame.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(2, 12))
        row += 1
        self.no_devices_label = ttk.Label(
            self.connected_devices_frame, text="No configured instrument is currently connected.",
            foreground="#999999",
        )
        # Instrument full_name -> {"frame", "label", "name_label"}
        # (label is its own config.Instrument.label, cached here so
        # _mark_device_identified doesn't need a config_obj lookup just
        # to know which color ring to draw; name_label is the Tk Label
        # widget showing the instrument's name, whose font size toggles
        # between _BOX_NAME_FONT_NORMAL/_IDENTIFIED).
        self._device_boxes: dict[str, dict] = {}
        # Which box (an Instrument full_name), if any, is currently the
        # identified/highlighted one — see _mark_device_identified/
        # _reset_device_identifications. While set, _on_connected_
        # devices_loaded's periodic refresh leaves every other box
        # hidden instead of showing them all again.
        self._identified_full_name: str | None = None
        self._refresh_connected_devices()
        return row

    def _refresh_connected_devices(self) -> None:
        if not hasattr(self, "connected_devices_frame") or not self.connected_devices_frame.winfo_exists():
            return
        backend = self.app_state.backend
        self._run_backend(
            lambda: (backend.list_audio_devices(), backend.list_midi_devices()),
            lambda result, error: self._on_connected_devices_loaded(result, error),
        )

    def _poll_connected_devices(self) -> None:
        """A slower, independent timer from _poll_levels' 50ms VU-meter
        poll — enumerating MIDI ports isn't free the way reading an
        already-open stream's last level is, and doesn't need to be
        anywhere near that responsive; this just needs to notice a
        keyboard being plugged in without the operator having to press
        Refresh Devices. Audio devices are deliberately not re-polled
        here — unlike MIDI, PortAudio snapshots its device list once and
        needs refresh_devices()'s heavier reinit to see a new one (see
        that method's own docstring), which isn't something to do
        silently on a timer."""
        if not self.winfo_exists():
            return
        self._refresh_connected_devices()
        self.after(3000, self._poll_connected_devices)

    def _instrument_is_connected(self, inst, audio_names: set, midi_names: list[str]) -> bool:
        """Whether `inst`'s own device currently shows up in a fresh
        list_audio_devices()/list_midi_devices() call — same fuzzy,
        one-direction substring tolerance MidiInput/resolve_device
        themselves already extend a configured name (a live device name
        sometimes carries a changing numeric suffix a stored name
        wouldn't), not the other way around."""
        if inst.is_midi:
            configured = inst.midi_device.strip().lower()
            return any(configured in name.lower() or name.lower() in configured for name in midi_names)
        input_info = self.config_obj.resolve_input(inst.input_label) if self.config_obj else None
        if input_info is None:
            return False
        return any(input_info.device == name or input_info.device.lower() in name.lower() for name in audio_names)

    def _on_connected_devices_loaded(self, result: tuple | None, error: str | None) -> None:
        if not self.winfo_exists() or not hasattr(self, "connected_devices_frame"):
            return
        if not self.connected_devices_frame.winfo_exists():
            return
        if error or result is None:
            return  # best-effort — leave whatever's already shown rather than clearing it on a hiccup
        audio_devices, midi_devices = result
        audio_names = {d["name"] for d in audio_devices if d.get("max_input_channels", 0) > 0}

        wanted: list[str] = []
        if self.config_obj is not None:
            for inst in self.config_obj.instruments:
                if self._instrument_is_connected(inst, audio_names, midi_devices):
                    wanted.append(inst.full_name)

        for key in list(self._device_boxes):
            if key not in wanted:
                self._device_boxes.pop(key)["frame"].destroy()
        for key in wanted:
            if key not in self._device_boxes:
                self._device_boxes[key] = self._make_device_box(key)

        if wanted:
            self.no_devices_label.pack_forget()
        else:
            self.no_devices_label.pack(side="top", anchor="w")
        # Re-pack every surviving/new box in `wanted` order each time —
        # cheap, and the simplest way to both position newcomers
        # correctly and reflect a device that's since disappeared.
        # side="top" + fill="x" stacks them one per row, each stretched
        # to the column's full width, rather than side by side splitting
        # that width between them. While one instrument is the currently
        # identified one (self._identified_full_name), every other box
        # stays hidden (_mark_device_identified already pack_forget()
        # them) rather than being shown again by the next periodic
        # refresh — only _reset_device_identifications brings them back.
        for key in wanted:
            if self._identified_full_name and key != self._identified_full_name:
                continue
            self._device_boxes[key]["frame"].pack(side="top", fill="x", pady=(0, 4))

    def _make_device_box(self, full_name: str) -> dict:
        inst = self.config_obj.get_instrument(full_name) if self.config_obj else None
        label = inst.label if inst is not None else ""
        frame = tk.Frame(
            self.connected_devices_frame, relief="solid", borderwidth=1,
            highlightthickness=0, highlightbackground=color_for_label(label), padx=8, pady=4,
        )
        if label:
            ttk.Label(frame, text=label, font=("TkDefaultFont", 8), foreground=color_for_label(label)).pack(
                anchor="w"
            )
        name_label = tk.Label(frame, text=full_name, font=_BOX_NAME_FONT_NORMAL)
        name_label.pack(anchor="w")
        return {"frame": frame, "label": label, "name_label": name_label}

    def _mark_device_identified(self, full_name: str) -> None:
        """Auto-detect just committed to `full_name` — ring its box and
        enlarge its instrument-name text (it already shows that
        instrument's own name; see the panel's own docstring for why
        nothing here needs relabeling), and hide every other box
        entirely, so the one thing left on screen is unambiguous. A
        no-op for `full_name` if it somehow has no box right now
        (shouldn't happen — auto-detect only ever finds an instrument
        whose device is connected, the same condition a box requires —
        but harmless either way)."""
        self._identified_full_name = full_name
        for key, box in self._device_boxes.items():
            if key == full_name:
                box["frame"].configure(highlightthickness=_BOX_HIGHLIGHT_THICKNESS)
                box["name_label"].configure(font=_BOX_NAME_FONT_IDENTIFIED)
                box["frame"].pack(side="top", fill="x", pady=(0, 4))
            else:
                box["frame"].pack_forget()

    def _reset_device_identifications(self) -> None:
        """Undo _mark_device_identified — turn every box's ring off,
        its instrument-name text back to normal size, and bring back
        whichever boxes it hid. Called wherever the rest of the
        identify cycle resets (_begin_identify/_redo_identify/session
        end), so a box never keeps showing a *previous* session's
        highlight (or stays hidden) once a new identify cycle is
        underway. No box's instrument name itself is ever touched here
        — unlike the old device-keyed design, there's nothing that ever
        needs to go back to a "not yet identified" placeholder."""
        self._identified_full_name = None
        for box in self._device_boxes.values():
            box["frame"].configure(highlightthickness=0)
            box["name_label"].configure(font=_BOX_NAME_FONT_NORMAL)
            box["frame"].pack(side="top", fill="x", pady=(0, 4))

    # --- right column: Setlist ---

    def _build_right(self, right: ttk.Frame) -> None:
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        setlist_tab = ttk.Frame(right)
        setlist_tab.grid(row=0, column=0, sticky="nsew")

        setlist_tab.columnconfigure(0, weight=1)
        setlist_tab.rowconfigure(2, weight=1)
        setlist_header = ttk.Frame(setlist_tab)
        setlist_header.grid(row=0, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(setlist_header, text="Setlist", font=("TkDefaultFont", 11, "bold")).pack(side="left")

        self.setlist_total_var = tk.StringVar(value="")
        ttk.Label(setlist_tab, textvariable=self.setlist_total_var, foreground="#666666").grid(
            row=1, column=0, sticky="w", pady=(2, 4)
        )

        setlist_wrap = ttk.Frame(setlist_tab)
        setlist_wrap.grid(row=2, column=0, sticky="nsew", pady=(4, 0))
        setlist_wrap.columnconfigure(0, weight=1)
        setlist_wrap.rowconfigure(0, weight=1)

        canvas = tk.Canvas(setlist_wrap, highlightthickness=0, background="white")
        scrollbar = ttk.Scrollbar(setlist_wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.setlist_rows_frame = tk.Frame(canvas, background="white")
        content_window = canvas.create_window((0, 0), window=self.setlist_rows_frame, anchor="nw")

        def _on_content_configure(_event: object) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event: object) -> None:
            # Stretches setlist_rows_frame to the canvas's own width so
            # each row's labels fill it (and wrap at that width — see
            # SetlistRow._on_resize) — only the vertical extent scrolls.
            canvas.itemconfigure(content_window, width=event.width)

        self.setlist_rows_frame.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        self._setlist_canvas = canvas
        self._bind_setlist_mousewheel(canvas)

    def _on_setlist_mousewheel(self, event: object) -> None:
        # See studio_setup.StudioSetupFrame._on_mousewheel — same
        # macOS-vs-Windows delta-scaling story applies here.
        self._setlist_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")  # type: ignore[attr-defined]

    def _bind_setlist_mousewheel(self, widget: tk.Misc) -> None:
        """See studio_setup.StudioSetupFrame._bind_mousewheel's docstring
        for why this binds directly and recursively rather than once via
        bind_all. Re-run over self.setlist_rows_frame at the end of every
        _refresh_setlist, since that tears down and rebuilds every row."""
        widget.bind("<MouseWheel>", self._on_setlist_mousewheel)
        for child in widget.winfo_children():
            self._bind_setlist_mousewheel(child)

    def _installed_labels(self) -> list[str]:
        """Every distinct instrument label configured on the Studio Setup
        tab, in the order instruments were added — the set of labels a
        song can have a take "installed" for, and what a song set slot's
        next-up preview is computed per (see get_filter_slot_previews)."""
        if not self.config_obj:
            return []
        labels: list[str] = []
        for inst in self.config_obj.instruments:
            if inst.label and inst.label not in labels:
                labels.append(inst.label)
        return labels

    @staticmethod
    def _label_display_name(label: str) -> str:
        return label.replace("-", " ").title()

    def _track_title(self, track: TrackEntry, inst_name: str) -> str:
        dur = format_duration(track.duration_seconds)
        if track.is_inspiration_filter:
            # A song set never has a take of its own (see TrackEntry's
            # docstring), and which songs it's drawn — and their takes —
            # live in the vault-wide shared index (vault.py), not on this
            # slot. duration_seconds is the average across the set (see
            # inspiration.average_duration) rather than one fixed song's.
            return f"🎵 {track.name}  (~{dur})"
        # Takes are filed by label, not by which specific instrument
        # played them — a Telecaster take should still check off a song
        # for the Stratocaster too, since both are "electric-guitar"
        # (see StudioConfig.label_for_instrument).
        label = self.config_obj.label_for_instrument(inst_name) if self.config_obj else inst_name
        take = track.get_take_for_instrument(label)
        if take is None:
            mark = ""
        elif take.has_video:
            mark = " ✓"
        else:
            mark = " ✓ (audio only)"
        return f"{track.name}  ({dur}){mark}"

    def _track_stats(self, track: TrackEntry, preview: dict | None, inst_name: str) -> tuple[str, str]:
        """(stats, highlight) — the smaller-text line(s) shown below a
        setlist row's title, and an optional "next up" line called out in
        bigger text (see SetlistRow) — see _refresh_setlist. For an
        ordinary track: (which installed instrument labels already have a
        completed take, ""). For a song set slot: how many
        inspiration-server tracks currently match its criteria, plus —
        once autodetect knows what's being recorded (`inst_name`) — its
        "next up" pick specifically for that instrument's label, broken
        out as `highlight` instead of just another line among every
        installed label's; before that's known, every installed label's
        "next up" pick is listed in `stats` instead, same as before
        autodetect existed. (`preview` is from self._filter_previews —
        see that field's docstring for why it's not recomputed on every
        call.)"""
        labels = self._installed_labels()
        if not labels:
            return "", ""
        if track.is_inspiration_filter:
            if preview is None:
                return "Checking matches...", ""
            count = preview.get("match_count", 0)
            stats = f"{count} song{'s' if count != 1 else ''} in set"
            if track.depth > 1:
                stats += f" · plays {track.depth} in a row"
            next_up = preview.get("next_up") or {}
            detected_label = self.config_obj.label_for_instrument(inst_name) if inst_name and self.config_obj else ""
            if detected_label and detected_label in labels:
                song = next_up.get(detected_label)
                name = self._label_display_name(detected_label)
                highlight = f"{name} next up: {song}" if song else f"{name}: no match"
                return stats, highlight
            lines = [stats]
            for label in labels:
                song = next_up.get(label)
                name = self._label_display_name(label)
                lines.append(f"{name} next up: {song}" if song else f"{name}: no match")
            return "\n".join(lines), ""
        parts = []
        for label in labels:
            take = track.get_take_for_instrument(label)
            name = self._label_display_name(label)
            if take is None:
                parts.append(f"{name} —")
            elif take.has_video:
                parts.append(f"{name} ✓")
            else:
                parts.append(f"{name} ✓ (audio)")
        return "    ".join(parts), ""

    def _refresh_setlist(self) -> None:
        for row in self._setlist_rows:
            row.destroy()
        self._setlist_rows = []
        if not self._setlist:
            self.setlist_total_var.set("")
            return
        inst_name = self._detected_instrument
        for i, track in enumerate(self._setlist.tracks):
            preview = self._filter_previews[i] if i < len(self._filter_previews) else None
            row = SetlistRow(
                self.setlist_rows_frame, i,
                on_press=self._on_row_press, on_motion=self._on_row_motion,
                on_release=self._on_row_release, on_right_click=self._on_row_right_click,
            )
            stats, highlight = self._track_stats(track, preview, inst_name)
            row.set_content(self._track_title(track, inst_name), stats, highlight)
            row.set_selected(i == self._selected_track_index)
            row.pack(fill="x")
            self._setlist_rows.append(row)
        self._bind_setlist_mousewheel(self.setlist_rows_frame)
        self._update_setlist_total()

    def _update_setlist_total(self) -> None:
        tracks = self._setlist.tracks if self._setlist else []
        if not tracks:
            self.setlist_total_var.set("")
            return
        total = sum(t.duration_seconds for t in tracks)
        track_word = "track" if len(tracks) == 1 else "tracks"
        self.setlist_total_var.set(f"{len(tracks)} {track_word} — {format_duration(total)} total")

    def _clear_selection(self) -> None:
        self._selected_track = None
        self._selected_track_index = None
        if hasattr(self, "selection_var"):
            self.selection_var.set("No track selected")
        for row in self._setlist_rows:
            row.set_selected(False)
        self._update_start_button_state()

    def _on_project_change(self, _event: object = None) -> None:
        self._clear_selection()
        if hasattr(self, "setlist_rows_frame"):
            for row in self._setlist_rows:
                row.destroy()
            self._setlist_rows = []
        self._filter_previews = []
        self._setlist = None
        project_name = self.project_var.get() if hasattr(self, "project_var") else ""
        self._project_name = project_name or None
        if _event is not None:
            self._persist_last_selection()
        if not self._project_name:
            self._hide_loading_overlay()
            return

        self._show_loading_overlay("Loading setlist...")
        backend = self.app_state.backend
        project_name = self._project_name
        self._run_backend(lambda: backend.get_setlist(project_name), self._on_setlist_loaded)

    def _on_new_project(self) -> None:
        NewProjectDialog(self, self.app_state.backend, self._on_project_created)

    def _on_add_to_setlist(self) -> None:
        if not self._project_name:
            messagebox.showerror("Cannot add", "Select a setlist first.")
            return
        AddToSetlistChooser(self, self.app_state.backend, self._project_name, self._refresh_setlist_from_server)

    def _on_project_created(self, project_name: str) -> None:
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.list_projects(),
            lambda projects, error: self._apply_new_project_list(
                projects if error is None else self._project_names, project_name
            ),
        )

    def _apply_new_project_list(self, projects: list[str], project_name: str) -> None:
        if not self.winfo_exists():
            return
        self._project_names = projects
        self.project_combo.configure(values=projects)
        self.project_var.set(project_name)
        self._on_project_change()
        self._persist_last_selection()

    def _on_setlist_loaded(self, data: dict | None, error: str | None) -> None:
        if error or data is None:
            self.selection_var.set(f"Could not load setlist: {error}")
            self._hide_loading_overlay()
            self._after_setlist_loaded = None
            return
        self._setlist = Setlist.from_dict(data)
        self._filter_previews = []
        self._refresh_setlist()
        self._auto_select_default_track()
        then, self._after_setlist_loaded = self._after_setlist_loaded, None
        if then is not None:
            self.after(0, then)
        if any(t.is_inspiration_filter for t in self._setlist.tracks):
            # Keep the overlay up through the "next up" preview fetch —
            # _apply_filter_previews takes it down once this resolves
            # either way.
            self._show_loading_overlay("Picking song set songs...")
            self._fetch_filter_previews(loading=True)
        else:
            # No song sets — nothing worth blocking on.
            self._filter_previews = [None] * len(self._setlist.tracks)
            self._hide_loading_overlay()

    def _auto_select_default_track(self) -> None:
        """Pick a sensible starting track so Record is one click away right
        after opening: the setlist's first track."""
        if self._selected_track_index is not None:
            return  # already selected (e.g. this ran once for this project already)
        if self._setlist and self._setlist.tracks:
            self._select_row(0)

    def _fetch_filter_previews(self, loading: bool = False) -> None:
        """Kick off get_filter_slot_previews for the current project — see
        self._filter_previews's docstring for when this is (and isn't)
        called. `loading` means this is the project-open fetch driving the
        loading overlay (see _on_setlist_loaded) rather than a quiet
        background refresh (post-take, or after editing a filter's
        criteria) that shouldn't block the whole tab."""
        if not self._project_name:
            return
        backend = self.app_state.backend
        project_name = self._project_name
        self._run_backend(
            lambda: backend.get_filter_slot_previews(project_name),
            lambda previews, error: self._apply_filter_previews(project_name, previews, error, loading),
        )

    def _apply_filter_previews(
        self, project_name: str, previews: list | None, error: str | None, loading: bool = False,
    ) -> None:
        if loading and project_name == self._project_name:
            self._hide_loading_overlay()
        if error or previews is None or project_name != self._project_name:
            # A transient inspiration-server hiccup, or the project changed
            # again before this fetch returned — either way, leave whatever
            # self._filter_previews already had rather than blank it out.
            return
        self._filter_previews = previews
        self._refresh_setlist()

    def _refresh_setlist_from_server(self) -> None:
        """Re-fetch just the current project's setlist (e.g. after a take
        finishes) without disturbing the current project/instrument selection."""
        if not self._project_name:
            return
        backend = self.app_state.backend
        project_name = self._project_name
        self._run_backend(
            lambda: backend.get_setlist(project_name),
            lambda data, error: None if error else self._apply_refreshed_setlist(data),
        )

    def _apply_refreshed_setlist(self, data: dict) -> None:
        self._setlist = Setlist.from_dict(data)
        if len(self._setlist.tracks) != len(self._filter_previews):
            # The track count changed underneath us (a track was added or
            # removed elsewhere) — self._filter_previews is a parallel
            # array to self._setlist.tracks, so it's now misaligned and
            # needs a fresh fetch rather than being reused as-is. A take
            # simply completing doesn't change the count, so the normal
            # case (this firing after every take) skips the round trip.
            self._filter_previews = []
            self._fetch_filter_previews()
        self._refresh_setlist()

    def _prepare_up_next(self, instrument_name: str, then=None) -> None:
        """Get Up next from the vault for the instrument just identified,
        and show it; then `then()` (a MIDI keyboard's automatic start) once
        it's loaded. The session remakes it as it opens anyway: this is
        so what's coming can be seen first."""
        backend = self.app_state.backend
        self.up_next_var.set("Up next: getting it from the vault…")

        def done(summary, error) -> None:
            if not self.winfo_exists():
                return
            if error:
                self.up_next_var.set(f"Up next: {error}")
            elif summary.get("offline"):
                self.up_next_var.set("Up next: couldn't reach the vault — as it was last time.")
            else:
                requested, overflow = summary.get("requested") or 0, summary.get("overflow") or ""
                self.up_next_var.set(
                    f"Up next: {requested} requested take{'' if requested == 1 else 's'}"
                    + (f", then the overflow setlist '{overflow}'" if overflow else ", no overflow setlist")
                    + (f", shuffled for {summary['shuffle_minutes']} minutes" if summary.get("shuffle_minutes") else "")
                    + ".")
            self._after_setlist_loaded = then
            self.project_var.set(SESSION_SETLIST)
            self._on_project_change()

        if self._phase != "idle":
            return
        self._run_backend(lambda: backend.prepare_session_setlist(instrument_name), done)

    def _persist_last_selection(self) -> None:
        """Remembered so the Record tab reopens on the same project next
        launch. last_selected_instrument isn't touched here — there's no
        manual instrument picker anymore, start_auto_detect_instrument
        persists it itself the moment it locks onto one (see backend.py)."""
        if self.config_obj is None:
            return
        name = self.config_obj.last_selected_project = self.project_var.get()
        backend = self.app_state.backend

        def persist() -> None:
            # The backend's own copy: the vault's Setlists page may have
            # changed it (an instrument's setlist) since this tab loaded.
            config = backend.get_config()
            config.last_selected_project = name
            backend.save_config(config)
        self._run_backend(persist)

    # --- instrument identify cycle (replaces the old manual dropdown) ---
    #
    # Mirrors RecordingDeckDriver's own identify_state machine (see
    # recording_driver.py's _begin_identify/_redo_identify/_confirm_start)
    # so the on-screen Stream Deck emulator behaves identically to the
    # physical one, just with this frame's own Tk-specific UI (spinner,
    # button disabling, error dialogs) layered on top instead of going
    # through the shared driver — same reason _on_emulator_key already
    # special-cased "r"/"s" before this feature existed. `self._identify_
    # state` is "idle" (Start Local/Start Streaming shown) | "identifying"
    # (a scan is listening; only Re-identify shown) | "ready" (auto-detect
    # committed to an instrument; Play + Re-identify shown).

    def _reset_identify(self) -> None:
        """Back to before Start Local/Start Streaming: no instrument, no tuner."""
        self._detected_instrument = ""
        self._detected_is_midi = False
        self.detected_instrument_var.set("")
        self._reset_device_identifications()
        self.synth_voice_row.grid_remove()
        self.auto_detect_status_var.set("")
        self._identify_state = "idle"
        self.redetect_button.state(["disabled"])
        self._tuner_note = None
        self.tuner_meter.grid_remove()
        self.sound_check_row.grid_remove()

    def _begin_identify(self, streaming: bool) -> None:
        """Start Local/Start Streaming was just pressed — remember which
        (read back by _confirm_start once Play is pressed) and kick off a
        fresh auto-detect scan. `self._phase` stays "idle" throughout;
        only Play actually opens a session."""
        self._pending_streaming = streaming
        self._identify_state = "identifying"
        self._detected_instrument = ""
        self._detected_is_midi = False
        self.detected_instrument_var.set("")
        self._reset_device_identifications()
        self.synth_voice_row.grid_remove()
        self.auto_detect_status_var.set("Listening...")
        self.redetect_button.state(["disabled"])
        self._tuner_note = None
        self._tuner_smoother.reset()
        self.tuner_meter.clear()
        self.tuner_meter.grid()
        self.sound_check_row.grid_remove()
        self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
        self._update_start_button_state()
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.start_auto_detect_instrument(),
            lambda _result, error: self._on_auto_detect_start_result(error),
        )

    def _on_auto_detect_start_result(self, error: str | None) -> None:
        if not self.winfo_exists():
            return
        if error:
            self.auto_detect_status_var.set(error)

    def _redo_identify(self) -> None:
        """Re-identify — available throughout "identifying"/"ready" so a
        stalled or wrong detection can be restarted without backing all
        the way out to Start Local/Start Streaming (which would also lose
        the streaming/local choice already made)."""
        self._identify_state = "identifying"
        self._detected_instrument = ""
        self._detected_is_midi = False
        self.detected_instrument_var.set("")
        self._reset_device_identifications()
        self.synth_voice_row.grid_remove()
        self.auto_detect_status_var.set("Listening...")
        self.redetect_button.state(["disabled"])
        self._tuner_note = None
        self._tuner_smoother.reset()
        self.tuner_meter.clear()
        self.sound_check_row.grid_remove()
        self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
        self._update_start_button_state()
        backend = self.app_state.backend
        # Fire-and-forget the stop (a no-op if nothing's actually still
        # running, e.g. detection already committed) then start a fresh
        # scan — chained so the second call doesn't race the first's
        # mutual-exclusion teardown.
        self._run_backend(
            lambda: (backend.stop_auto_detect_instrument(), backend.start_auto_detect_instrument()),
            lambda _result, error: self._on_auto_detect_start_result(error),
        )

    def _confirm_start(self) -> None:
        """Play, pressed once auto-detect has committed to an instrument —
        the moment the identify cycle actually ends and a session opens.
        Deliberately doesn't reset self._identify_state itself:
        _handle_backend_event's "recording_status" handling does that once
        _phase actually leaves "idle", so a start failure (see
        _on_start_result) leaves identify_state — and the emulator's
        still-displayed "ready" layout — untouched, ready for the user to
        just press Play again rather than losing the detected instrument
        and having to redo the whole identify cycle."""
        self._start_recording(streaming=self._pending_streaming)

    def _handle_auto_detect_status(self, data: dict) -> None:
        phase = data.get("phase")
        then = None
        if phase == "listening":
            self.auto_detect_status_var.set(data.get("status", "Listening..."))
        elif phase == "detected":
            name = data.get("instrument", "")
            self._detected_instrument = name
            self.detected_instrument_var.set(name.upper())
            self._mark_device_identified(name)
            label = data.get("label", "")
            full_name = data.get("full_name", "")
            detail = " — ".join(part for part in (label, full_name) if part)
            self.auto_detect_status_var.set(f"Detected ({detail})" if detail else "Detected.")
            self._detected_is_midi = bool(data.get("is_midi"))
            if self._detected_is_midi:
                self.synth_voice_var.set(data.get("synth_voice") or DEFAULT_SYNTH_VOICE)
                self.synth_voice_row.grid()
            else:
                self.synth_voice_row.grid_remove()
            if self._identify_state == "identifying":
                self._identify_state = "ready"
                if self._detected_is_midi:
                    # "ready" is for tuning, and a keyboard is always in
                    # tune: straight into the session, as if Play had been
                    # pressed — once its own setlist (if any) is picked.
                    then = self._confirm_start
                # Every channel's stream just got torn down (see Backend.
                # start_auto_detect_instrument), so no more tuner_status
                # events are coming until the next scan — but deliberately
                # leave the meter showing its last reading rather than
                # hiding it: it should stay up right through "ready" until
                # Play actually opens a session (_confirm_start) or Re-
                # identify starts over (_redo_identify), not disappear the
                # instant detection locks in before there's been a chance
                # to actually look at it and finish tuning.
            self.redetect_button.state(["!disabled" if self._phase == "idle" else "disabled"])
            self._refresh_setlist()
            self._update_start_button_state()
            self._prepare_up_next(full_name or name, then)
        elif phase == "stopped":
            self.auto_detect_status_var.set("")
        self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)

    def _on_synth_voice_changed(self, _event: object = None) -> None:
        """The "Sound" picker was changed — applies immediately (no
        separate confirm step), whether or not a session is currently
        recording (see Backend.set_synth_voice: it reaches whichever
        engine — the ambient monitor's during "ready", the session's
        during "recording" — currently has this exact instrument open)."""
        if not self._detected_instrument:
            return
        instrument_name = self._detected_instrument
        voice = self.synth_voice_var.get()
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.set_synth_voice(instrument_name, voice),
            lambda _result, error: self._on_synth_voice_set_result(error),
        )

    def _on_synth_voice_set_result(self, error: str | None) -> None:
        if not self.winfo_exists():
            return
        if error:
            messagebox.showerror("Couldn't change sound", error)

    _SOUND_CHECK_COLORS = {"ok": "#1e9e5a", "check": "#c98a00", "bad": "#c62828", "": "#666666"}

    def _handle_sound_check_status(self, data: dict) -> None:
        if not data.get("active") or self._identify_state == "idle":
            self.sound_check_row.grid_remove()
            return
        auto = data.get("auto_gain") or {}
        running = auto.get("phase") == "running"
        peak = data.get("peak_db")
        parts = []
        if peak is not None and not running:
            parts.append(f"Level {peak:.0f} dBFS")
        if data.get("gain_db") is not None:
            parts.append(f"gain {data['gain_db']:.0f} dB")
        head = (", ".join(parts) + ": ") if parts else ""
        if running:
            text, color = f"{auto.get('message')}… {int(auto.get('elapsed_s') or 0)}s", "#c98a00"
        elif auto.get("phase") == "done" and data.get("state") == "listening":
            text, color = auto.get("message") or "", "#1e9e5a" if auto.get("ok") else "#c62828"
        else:
            text = data.get("text") or ""
            color = self._SOUND_CHECK_COLORS.get(data.get("severity") or "", "#666666")
        self.sound_check_var.set(f"Sound check: {head}{text}")
        self.sound_check_label.configure(foreground=color)
        if data.get("auto_gain_available"):
            self.auto_gain_button.configure(text="Cancel Auto Gain" if running else "Auto Gain")
            self.auto_gain_button.pack(side="right")
        else:
            self.auto_gain_button.pack_forget()
        self.sound_check_row.grid()

    def _auto_gain(self) -> None:
        backend = self.app_state.backend

        def done(_result, error: str | None) -> None:
            if error and self.winfo_exists():
                self.sound_check_var.set(f"Sound check: {error}")
        self._run_backend(lambda: backend.start_auto_gain(), done)

    def _handle_tuner_status(self, data: dict) -> None:
        # Meaningful throughout the whole identify cycle, not just
        # "identifying" — once auto-detect commits, Backend keeps the
        # needle live via _attach_tuner_sink (tapping the ambient monitor
        # it opens on the just-detected channel), so readings keep
        # arriving all through "ready" too, right up until Play actually
        # opens a session (see backend.py's on_channel_detected/
        # _attach_tuner_sink). Only "idle" — no identify cycle in
        # progress at all — means a reading has nothing left to show it
        # on (e.g. one straggling in from a scan already superseded by a
        # session opening some other way).
        if self._identify_state == "idle":
            return
        note = data.get("note")
        if note is None:
            return
        self._tuner_note = note
        self._tuner_cents = self._tuner_smoother.update(note, float(data.get("cents", 0.0)))
        self.tuner_meter.set_reading(self._tuner_note, self._tuner_cents)

    def _select_row(self, index: int) -> None:
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        self._selected_track = self._setlist.tracks[index]
        self._selected_track_index = index
        self.selection_var.set(f"Selected: {self._selected_track.name}")
        for row in self._setlist_rows:
            row.set_selected(row.index == index)
        self._update_start_button_state()

    def _row_index_at_y(self, y_root: int) -> int | None:
        """Which setlist row (by index) currently covers root-window y
        coordinate y_root, clamped to the first/last row — the SetlistRow
        equivalent of tk.Listbox.nearest(), needed since a drag started on
        one row keeps receiving <B1-Motion> events (with coordinates
        relative to that original row) even once the pointer has moved
        over another; x_root/y_root stay accurate regardless."""
        if not self._setlist_rows:
            return None
        y_local = y_root - self.setlist_rows_frame.winfo_rooty()
        if y_local <= 0:
            return self._setlist_rows[0].index
        for row in self._setlist_rows:
            top = row.winfo_y()
            if top <= y_local < top + row.winfo_height():
                return row.index
        return self._setlist_rows[-1].index

    def _on_row_press(self, index: int) -> None:
        # Up next is the vault's: not picked from, reordered or edited here.
        self._drag_index = None

    def _on_row_motion(self, event: object) -> None:
        if self._drag_index is None or not self._setlist or not self._setlist.tracks:
            return
        target = self._row_index_at_y(event.y_root)  # type: ignore[attr-defined]
        if target is None or target == self._drag_index:
            return
        self._setlist.move_track(self._drag_index, target)
        if len(self._filter_previews) == len(self._setlist.tracks):
            preview = self._filter_previews.pop(self._drag_index)
            self._filter_previews.insert(target, preview)
        self._drag_index = target
        self._drag_moved = True
        if self._selected_track_index is not None:
            self._selected_track_index = target
        self._refresh_setlist()

    def _on_row_release(self) -> None:
        if self._drag_moved:
            self._save_setlist_and_refresh()
        self._drag_index = None
        self._drag_moved = False

    def _on_row_right_click(self, index: int, event: object) -> None:
        pass  # Up next is the vault's: not edited here

    def _on_edit_song_set(self, index: int) -> None:
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        track = self._setlist.tracks[index]

        def on_saved(name: str, songs: list[dict]) -> None:
            if not self._setlist or index >= len(self._setlist.tracks) or self._setlist.tracks[index] is not track:
                return  # setlist reloaded/reordered while the dialog was open
            track.song_set = songs
            track.name = name or track.name
            track.duration_seconds = average_duration(songs)
            if self._selected_track_index == index:
                self.selection_var.set(f"Selected: {track.name}")
            # The slot's "next up" previews were picked from the old list.
            self._save_setlist_and_refresh(refresh_filter_previews=True)

        SongSetDialog(
            self, self.app_state.backend, title="Edit Song Set", on_saved=on_saved,
            initial_name=track.name, initial_songs=track.song_set,
        )

    def _on_set_song_set_depth(self, index: int) -> None:
        """How many songs from this set play back to back each time it
        comes up in a session — see TrackEntry.depth."""
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        track = self._setlist.tracks[index]
        depth = simpledialog.askinteger(
            "Song Set Depth",
            f"How many songs from '{track.name}' should play in a row\n"
            "each time it comes up in a session?",
            initialvalue=track.depth, minvalue=1, maxvalue=max(1, len(track.song_set)), parent=self,
        )
        if depth is None or depth == track.depth:
            return
        if not self._setlist or index >= len(self._setlist.tracks) or self._setlist.tracks[index] is not track:
            return  # setlist reloaded/reordered while the dialog was open
        track.depth = depth
        self._save_setlist_and_refresh()

    def _on_rename_track(self, index: int) -> None:
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        track = self._setlist.tracks[index]
        new_name = simpledialog.askstring(
            "Rename Track", "Track name:", initialvalue=track.name, parent=self,
        )
        new_name = (new_name or "").strip()
        if not new_name or new_name == track.name:
            return
        track.name = new_name
        if self._selected_track_index == index:
            self.selection_var.set(f"Selected: {track.name}")
        self._save_setlist_and_refresh()

    def _on_delete_track(self, index: int) -> None:
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        track = self._setlist.tracks[index]
        if not messagebox.askyesno("Delete Track", f'Remove "{track.name}" from the setlist?', parent=self):
            return
        self._setlist.remove_track(index)
        if len(self._filter_previews) > index:
            self._filter_previews.pop(index)
        if self._selected_track_index == index:
            self._clear_selection()
        self._save_setlist_and_refresh()

    def _save_setlist_and_refresh(self, refresh_filter_previews: bool = False) -> None:
        if not self._project_name or not self._setlist:
            return
        backend = self.app_state.backend
        project_name = self._project_name
        setlist_data = self._setlist.to_dict()
        self._run_backend(
            lambda: backend.save_setlist(project_name, setlist_data),
            lambda _result, error: self._on_setlist_saved(error, refresh_filter_previews),
        )

    def _on_setlist_saved(self, error: str | None, refresh_filter_previews: bool = False) -> None:
        if error:
            messagebox.showerror("Save failed", error)
            return
        if refresh_filter_previews:
            self._fetch_filter_previews()
        self._refresh_setlist()

    def _update_start_button_state(self) -> None:
        if not hasattr(self, "video_check_button"):
            return
        ready = (
            bool(self._detected_instrument)
            and self._project_name is not None
            and self._selected_track_index is not None
        )
        if self._video_check_phase != "idle":
            self.video_check_button.state(["!disabled"])
        else:
            can_check = ready and self._phase == "idle"
            self.video_check_button.state(["!disabled"] if can_check else ["disabled"])

    def _set_controls_enabled(self, enabled: bool) -> None:
        self._setlist_interactive = enabled
        self.refresh_devices_button.state(["!disabled"] if enabled else ["disabled"])
        self.redetect_button.state(
            ["!disabled" if (enabled and self._identify_state in ("identifying", "ready")) else "disabled"]
        )

    # --- refresh devices (camera/audio plugged in after the UI was launched) ---

    def _on_refresh_devices(self) -> None:
        if self._phase != "idle":
            return  # camera's held exclusively by the active recording; nothing to refresh into
        self.refresh_devices_button.state(["disabled"])
        self.status_var.set("Refreshing devices...")
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.refresh_devices(), lambda _result, error: self._on_refresh_devices_result(error)
        )

    def _on_refresh_devices_result(self, error: str | None) -> None:
        if not self.winfo_exists():
            return
        self.refresh_devices_button.state(["!disabled"])
        if error:
            self.status_var.set(f"Refresh failed: {error}")
            return
        self.status_var.set("Devices refreshed.")
        # The backend's camera capture thread has been restarted by
        # refresh_devices(); tear down and reopen this frame's own
        # subscription so a preview that never came up (no camera at launch)
        # gets a fresh "Waiting for camera preview..." rather than staying on
        # "No camera preview" from before the config even had one attached.
        self._stop_preview()
        self._start_preview()

    # --- camera preview (frames streamed from the backend, local or remote) ---

    def _start_preview(self) -> None:
        if self._preview_sub is not None:
            return
        self._preview_errors = {}
        self._set_preview_text("Waiting for camera preview...")
        self._preview_sub = self.app_state.backend.open_camera_preview(self._on_preview_frame)
        self._refresh_preview_cameras()

    def _refresh_preview_cameras(self) -> None:
        """Fetch session_cameras() and rebuild the tiles if the set changed —
        on open, and whenever a phone connects/disconnects or the camera
        config changes (session_cameras_changed)."""
        backend = self.app_state.backend
        self._run_backend(
            lambda: (backend.session_cameras(), backend.camera_versions()), self._on_preview_cameras,
        )

    def _on_preview_cameras(self, result: tuple | None, error: str | None) -> None:
        if not self.winfo_exists() or error or result is None or not hasattr(self, "preview_area"):
            return
        cameras, versions = [tuple(c) for c in result[0]], result[1]
        if cameras != self._preview_cameras or versions != self._camera_versions:
            self._preview_cameras = cameras
            self._camera_versions = versions
            self._rebuild_preview_tiles()

    def _rebuild_preview_tiles(self) -> None:
        for tile in self._preview_tiles.values():
            tile["frame"].destroy()
        self._preview_tiles = {}
        if not self._preview_cameras:
            self._preview_placeholder.configure(text="No camera configured")
            self._preview_placeholder.grid()
            return
        self._preview_placeholder.grid_remove()
        many = len(self._preview_cameras) > 1
        for i, (device, label) in enumerate(self._preview_cameras):
            frame = ttk.Frame(self.preview_area)
            if not many:
                frame.grid(row=0, column=0, columnspan=2, sticky="ew")
            else:
                # An equal grid, two across: no camera bigger than another.
                frame.grid(row=i // 2, column=i % 2, sticky="ew",
                           padx=(0, 2) if i % 2 == 0 else (2, 0), pady=(0, 4))
            image = tk.Label(frame, background="#1a1a1a", foreground="white",
                             text="Waiting for camera preview...", wraplength=280)
            image.pack(fill="x")
            tile = {"frame": frame, "image": image, "imgtk": None, "width": 0}
            caption = label
            version = self._camera_versions.get(device)
            if version and version.get("version"):
                caption += f" · app {version['version']}"
            if many or version:
                ttk.Label(frame, text=caption, foreground="#666666").pack(anchor="w")
            if version and version.get("outdated"):
                ttk.Label(
                    frame, foreground="#b00020", wraplength=280 if many else 520, justify="left",
                    text=f"This phone's Takeloom Camera is out of date: {version['latest']} is available. "
                         "Update the app on the phone.",
                ).pack(anchor="w")
            image.bind("<Configure>", lambda e, t=tile: t.__setitem__("width", e.width))
            self._preview_tiles[device] = tile
            if device in self._preview_errors:
                image.configure(text=self._preview_errors[device])

    def _set_preview_text(self, text: str, camera: str | None = None) -> None:
        """Show `text` in place of the picture on one camera's tile, or on
        every tile if `camera` is None."""
        for device, tile in self._preview_tiles.items():
            if camera is None or device == camera:
                tile["imgtk"] = None
                tile["image"].configure(text=text, image="")

    def _on_preview_frame(self, camera: str, jpeg: bytes) -> None:
        self.after(0, lambda: self._render_preview_frame(camera, jpeg))

    def _render_preview_frame(self, camera: str, jpeg: bytes) -> None:
        if self._preview_sub is None:
            return  # unsubscribed since this frame was queued onto the Tk thread
        tile = self._preview_tiles.get(camera)
        if tile is None or not tile["image"].winfo_exists():
            return  # a camera the tiles don't know about (yet) — see _refresh_preview_cameras
        from PIL import Image, ImageTk
        try:
            image = Image.open(io.BytesIO(jpeg))
        except Exception:
            return
        # Camera frames come in at a fixed, deliberately small capture size (see
        # backend.py) to keep local/remote streaming cheap. Scale to fill the
        # width Tk has actually given the tile, preserving aspect ratio.
        target_width = tile["width"]
        if target_width and target_width != image.width:
            new_height = max(1, round(image.height * target_width / image.width))
            image = image.resize((target_width, new_height), Image.LANCZOS)
        tile["imgtk"] = ImageTk.PhotoImage(image)
        tile["image"].configure(image=tile["imgtk"], text="")

    def _stop_preview(self) -> None:
        if self._preview_sub is not None:
            self._preview_sub.close()
            self._preview_sub = None

    # --- VU meters (polled directly — get_levels() is cheap: a local attribute
    # read for LocalBackend, and a no-op returning silence for RemoteBackend,
    # so there's no need to hop to a worker thread like the other backend calls) ---

    def _poll_levels(self) -> None:
        if not self.winfo_exists():
            return
        if hasattr(self, "instrument_meter"):
            try:
                instrument_level, backing_level = self.app_state.backend.get_levels()
            except BackendError:
                instrument_level, backing_level = 0.0, 0.0
            self.instrument_meter.set_level(instrument_level)
            self.backing_meter.set_level(backing_level)
        self.after(50, self._poll_levels)

    def _on_destroy(self, _event: object) -> None:
        self._stop_preview()
        if self._current_backend is not None:
            self._current_backend.off_event(self._on_backend_event)
            if not self._detected_instrument:
                # Fire-and-forget: this frame is persistent (see app.py's
                # TABS), so _on_destroy only actually runs at app
                # shutdown — best-effort cleanup, not something anything
                # else waits on.
                try:
                    self._current_backend.stop_auto_detect_instrument()
                except BackendError:
                    pass
        self.app_state.remove_listener(self._on_app_state_changed)
        self._streamdeck_driver.disconnect()

    # --- recording ---

    def _on_emulator_key(self, key: str) -> None:
        """Dispatch a click on the on-screen Stream Deck emulator. "r"
        (Start Local/Unpause/Stop), "s" (Start Streaming), "i" (Re-
        identify), and "p" (Play) reuse this frame's own request-building
        and loading-state handling verbatim — same as a mouse click on the
        old ttk button did — since they're the keys with real Tk-side UI
        state to manage (see the "instrument identify cycle" section
        above). Every other key (Next/Restart/Monitor/volume) has no Tk
        equivalent of its own and goes straight through the shared driver,
        exactly like a physical Stream Deck press does (see
        _on_streamdeck_key)."""
        if key == STOP_SESSION_KEY:
            # Always there, and never waits on anything: ends the session,
            # calls off one still opening, or backs out of identifying.
            self._streamdeck_driver.stop_session(on_done=lambda: self.after(0, self._after_stop_session))
        elif key in ("r", "s"):
            self._on_toggle_recording(streaming=(key == "s"))
        elif key == "i":
            if self._phase == "idle" and self._identify_state in ("identifying", "ready"):
                self._redo_identify()
        elif key == "p":
            if self._phase == "idle" and self._identify_state == "ready":
                self._confirm_start()
        else:
            self._streamdeck_driver.handle_key(key)

    def _on_toggle_recording(self, streaming: bool = False) -> None:
        if self._phase == "idle":
            if self._identify_state == "idle":
                self._begin_identify(streaming=streaming)
        elif self._phase == "waiting":
            self._unpause_recording()
        elif self._phase == "recording":
            self._stop_recording()

    def _build_selected_request(self) -> StartRecordingRequest | None:
        """Build a StartRecordingRequest from the auto-detected instrument
        and current project/track selection — shared by _start_recording
        and _start_video_check. Shows an error dialog and returns None if
        incomplete."""
        instrument_name = self._detected_instrument
        if not instrument_name:
            messagebox.showerror("Cannot start", "Still listening for an instrument — play something first.")
            return None
        if not self._project_name:
            messagebox.showerror("Cannot start", "Select a setlist first.")
            return None

        # Always Up next from the top: the vault remakes it as the session opens.
        return StartRecordingRequest(project_name=SESSION_SETLIST, instrument_name=instrument_name, track_index=0)

    def _start_recording(self, streaming: bool = False) -> None:
        req = self._build_selected_request()
        if req is None:
            return

        self.streamdeck_emulator.set_key_enabled(0, False)
        self.streamdeck_emulator.set_key_enabled(1, False)
        self._set_controls_enabled(False)
        self.status_var.set("Loading...")
        backend = self.app_state.backend

        def do_start():
            # Force config.streaming_enabled to match which idle-layout
            # button ("Start Local"/"Start Streaming") was pressed, rather
            # than starting whatever the Streaming settings tab last
            # happened to be left at — everything else about the session is
            # identical either way; start_recording() itself opens the
            # session, same as a physical Stream Deck press does (see the
            # recording section of backend.py).
            config = backend.get_config()
            if config.streaming_enabled != streaming:
                config.streaming_enabled = streaming
                backend.save_config(config)
            backend.start_recording(req)

        self._run_backend(do_start, lambda _result, error: self._on_start_result(error))

    def _after_stop_session(self) -> None:
        """Stop Session done: with nothing open now, back to Start Local/
        Start Streaming (from identifying, or a session called off as it
        opened — neither gets a phase change of its own)."""
        if not self.winfo_exists() or self._phase != "idle":
            return
        if self._identify_state != "idle":
            self._run_backend(lambda: self.app_state.backend.stop_auto_detect_instrument())
        self._reset_identify()
        self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
        self.streamdeck_emulator.set_key_enabled(0, True)
        self.streamdeck_emulator.set_key_enabled(1, True)
        self._set_controls_enabled(True)
        self._update_start_button_state()

    def _on_start_result(self, error: str | None) -> None:
        # On success, the "recording_status" event the backend emits before
        # start_recording() returns already updated button/state via
        # _handle_backend_event — nothing left to do here.
        if error == SESSION_OPEN_CANCELLED:
            self.status_var.set(error)  # Stop Session's doing: no error box
            return
        if error:
            messagebox.showerror("Cannot start", error)
            self._set_controls_enabled(True)
            self.status_var.set("")
            self.streamdeck_emulator.set_key_enabled(0, True)
            self.streamdeck_emulator.set_key_enabled(1, True)
            self._update_start_button_state()

    def _unpause_recording(self) -> None:
        self.streamdeck_emulator.set_key_enabled(0, False)
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.unpause_recording(), lambda _result, error: self._on_unpause_result(error)
        )

    def _on_unpause_result(self, error: str | None) -> None:
        # On success, the "recording_status" event already updated the button
        # via _handle_backend_event — nothing left to do here.
        if error:
            messagebox.showerror("Cannot unpause", error)
            self.streamdeck_emulator.set_key_enabled(0, True)

    def _stop_recording(self) -> None:
        self.streamdeck_emulator.set_key_enabled(0, False)
        backend = self.app_state.backend
        self._run_backend(lambda: backend.stop_recording(), lambda _result, error: self._on_stop_result(error))

    def _on_stop_result(self, error: str | None) -> None:
        self.streamdeck_emulator.set_key_enabled(0, True)
        if error:
            messagebox.showerror("Stop failed", error)

    # --- video check ---

    def _on_toggle_video_check(self) -> None:
        if self._video_check_phase == "idle":
            self._start_video_check()
        else:
            self._stop_video_check()

    def _start_video_check(self) -> None:
        req = self._build_selected_request()
        if req is None:
            return

        self.video_check_button.state(["disabled"])
        self._set_controls_enabled(False)
        self.status_var.set("Loading...")
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.start_video_check(req), lambda _result, error: self._on_video_check_start_result(error)
        )

    def _on_video_check_start_result(self, error: str | None) -> None:
        # On success, the "video_check_status" event the backend emits before
        # start_video_check() returns already updated button/state via
        # _handle_backend_event — nothing left to do here.
        if error:
            messagebox.showerror("Cannot start video check", error)
            self._set_controls_enabled(True)
            self.status_var.set("")
            self._update_start_button_state()

    def _stop_video_check(self) -> None:
        self.video_check_button.state(["disabled"])
        backend = self.app_state.backend
        self._run_backend(
            lambda: backend.stop_video_check(), lambda _result, error: self._on_video_check_stop_result(error)
        )

    def _on_video_check_stop_result(self, error: str | None) -> None:
        self.video_check_button.state(["!disabled"])
        if error:
            messagebox.showerror("Stop failed", error)

    # --- backend events (recording_status / preview_paused / preview_resumed) ---

    def _on_backend_event(self, event: str, data: dict) -> None:
        self.after(0, lambda: self._handle_backend_event(event, data))

    _VIDEO_CHECK_BUTTON_TEXT = {"idle": "Video Check", "recording": "Stop Video Check"}

    def _update_recording_active(self) -> None:
        self.app_state.recording_active = (
            self._phase in ("waiting", "recording") or self._video_check_phase == "recording"
            or self._session_open_at_attach
        )

    def _handle_backend_event(self, event: str, data: dict) -> None:
        if event == "level_alert":
            # The input clipping, or played far too quietly (audio/level_watch.py).
            self.streamdeck_emulator.show_alert(data.get("status") or "")
            return
        if event == "recording_status":
            if "status" in data:
                self.status_var.set(data["status"])
            if data.get("processing") is False:
                # The last session's post-processing just finished (see
                # Backend._process_session) — its takes are filed now.
                self._refresh_setlist_from_server()
            if "phase" in data:
                self._phase = data["phase"]
                self._session_open_at_attach = False  # the session's own phase from here on
                self._update_recording_active()
                if self._phase == "idle":
                    self._refresh_setlist_from_server()
                    # Reset for the *next* recording — a session just
                    # ended, and the performer may well pick up something
                    # else for the next one. Detection itself only
                    # (re)starts once Start Local/Start Streaming is
                    # pressed again — see _begin_identify.
                    self._reset_identify()
                else:
                    # A session just actually opened — whether via Play
                    # finishing the identify cycle (the normal path;
                    # _confirm_start deliberately leaves this alone so a
                    # start failure doesn't lose "ready") or some other way
                    # entirely (e.g. a different Remote client called
                    # start_recording directly while this frame's own
                    # identify cycle was still in flight).
                    self._identify_state = "idle"
                    self._tuner_note = None
                    self.tuner_meter.grid_remove()
                    self.sound_check_row.grid_remove()
                self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
                # Both keys Start disabled against a double click: key 1 is
                # Restart once a session's open, so it must come back too
                # (it used to stay disabled the whole session).
                self.streamdeck_emulator.set_key_enabled(0, True)
                self.streamdeck_emulator.set_key_enabled(1, True)
                self._set_controls_enabled(self._phase == "idle")
                self._update_start_button_state()
        elif event == "instrument_detected":
            # Fired continuously during an active session by a separate,
            # best-effort live classifier (see backend.py's start_recording)
            # that keeps re-guessing which *configured* instrument the input
            # sounds most like from its frequency content alone — a "does
            # this still sound right" sanity check, not authoritative: it
            # never touches the take's actual instrument/label assignment
            # (that was already locked in by auto-detect before the session
            # began). It used to overwrite the big "what we're recording as"
            # header with its latest guess — which, being untrained/best-
            # effort, could misfire (e.g. call a bass "Keystation" mid-take)
            # and make it look like the session's instrument had silently
            # changed, when nothing about the take actually had. Surface it
            # on the smaller status line instead, and never touch
            # detected_instrument_var once a session has locked one in.
            if "instrument" in data:
                confidence = data.get("confidence")
                detail = f" ({confidence:.0%} confidence)" if isinstance(confidence, (int, float)) else ""
                self.auto_detect_status_var.set(f"Live check: sounds like {data['instrument']}{detail}")
        elif event == "auto_detect_status":
            self._handle_auto_detect_status(data)
        elif event == "tuner_status":
            self._handle_tuner_status(data)
        elif event == "sound_check_status":
            self._handle_sound_check_status(data)
        elif event == "video_check_status":
            if "status" in data:
                self.status_var.set(data["status"])
            if "phase" in data:
                self._video_check_phase = data["phase"]
                self._update_recording_active()
                self.streamdeck_emulator.update_recording_page(self._phase, self._video_check_phase, self._identify_state)
                self.video_check_button.configure(text=self._VIDEO_CHECK_BUTTON_TEXT[self._video_check_phase])
                self.video_check_button.state(["!disabled"])
                self._set_controls_enabled(self._video_check_phase == "idle")
                self._update_start_button_state()
                # Dialog opening is handled by _streamdeck_driver's own
                # on_video_check_result hook (see _on_streamdeck_video_check_
                # result) — it's subscribed to this same event independently,
                # regardless of whether Video Check was triggered by mouse or
                # by the physical Stream Deck.
        elif event == "synth_voice_changed":
            # The Stream Deck's Voice key or a keyboard's own voice button
            # changed it — keep the "Sound" picker showing the truth.
            if (data.get("instrument") or "").lower() == (self._detected_instrument or "").lower():
                self.synth_voice_var.set(data.get("voice") or DEFAULT_SYNTH_VOICE)
        elif event == "monitoring_mode_changed":
            # Fired by Backend.set_monitoring_mode() from any client — this
            # frame's own emulator "m" key, a physical Stream Deck, or a
            # Remote client — so the emulator's monitor-toggle tile stays in
            # sync no matter which one changed it.
            if "mode" in data:
                self._monitoring_mode = data["mode"]
                self.streamdeck_emulator.update_monitoring_mode(self._monitoring_mode)
        elif event == "preview_paused":
            self._set_preview_text("Recording — preview paused")
        elif event == "preview_resumed":
            self._set_preview_text("Waiting for camera preview...")
        elif event == "preview_error":
            message = data.get("message", "Camera preview error.")
            if data.get("camera"):
                self._preview_errors[data["camera"]] = message
            self._set_preview_text(message, data.get("camera"))
        elif event == "session_cameras_changed":
            self._refresh_preview_cameras()
        elif event == "streaming_status":
            if "status" in data:
                self.status_var.set(data["status"])
