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
from tkinter import messagebox, ttk

from ..audio.synth import DEFAULT_SYNTH_VOICE, SYNTH_VOICES
from ..backend import SESSION_OPEN_CANCELLED, BackendError, StartRecordingRequest
from ..audio.pitch import TunerSmoother
from ..streamdeck_controller import INSTRUMENT_KEY_PREFIX, STOP_SESSION_KEY
from ..config import StudioConfig
from ..project import SESSION_SETLIST, Setlist, TrackEntry
from ..recording_driver import RecordingDeckDriver
from ..utils import format_duration
from .app_state import AppState
from .instrument_colors import color_for_label
from .level_meter import LevelMeter
from .setlist_row import SetlistRow
from .tuner_meter import TunerMeter
from .streamdeck_emulator import StreamDeckEmulator
from .video_check_dialog import VideoCheckDialog

# Ring thickness (px) a connected-instrument box gets once it's the
# instrument chosen, and the two sizes its own instrument-name text switches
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
        # (it's only shown here: Up next is the vault's).
        self._setlist_rows: list[SetlistRow] = []
        # Per-track-index preview of what each song set slot
        # would draw right now for each installed instrument label (None
        # for an ordinary, non-filter track) — see backend.py's
        # get_filter_slot_previews. Fetched once when a project is opened
        # (_on_setlist_loaded) and deliberately left stale afterward so
        # the "next up" picks shown stay put for the rest of that visit
        # rather than re-randomizing every setlist redisplay; only
        # refetched when the track count changes (_apply_refreshed_setlist).
        self._filter_previews: list[dict | None] = []

        self._selected_track: TrackEntry | None = None
        self._selected_track_index: int | None = None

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
        # The instrument chosen with an instrument key (backend.py's
        # select_instrument) — "" until one is. This is what a session
        # starts with.
        self._detected_instrument = ""
        # Whether that instrument is MIDI-driven (config.Instrument.
        # is_midi): whether the "Sound" picker (self.synth_voice_row) shows.
        self._detected_is_midi = False
        # Sub-state of an "idle" _phase: "idle" (Start Local/Start Streaming
        # shown) or "choosing" (one key per instrument in self._choices).
        self._identify_state = "idle"
        self._choices: list[dict] = []
        # The sound check's last "sound_check_status" while one is active
        # (between choosing an instrument and its session opening), else None.
        self._sound_check: dict | None = None
        # Which idle button ("Start Local"=False, "Start Streaming"=True)
        # was pressed — read back once an instrument key is.
        self._pending_streaming = False
        # Tk equivalent of RecordingDeckDriver.tuner_note/tuner_cents: the
        # tuner meter built in _build_left, fed by _handle_tuner_status
        # while a session is "waiting" (between songs).
        self._tuner_note: str | None = None
        self._tuner_cents = 0.0
        self._tuner_smoother = TunerSmoother()
        self._monitoring_mode = "production"  # "production" | "recording" — refreshed in _on_loaded
        self._preview_sub = None
        # camera_device -> {"frame", "image", "imgtk", "width", "height"}: one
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
        # loads, independent of choosing an instrument — see that method's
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
        self._stop_preview()
        self._detected_instrument = ""
        self._detected_is_midi = False
        self._identify_state = "idle"
        self._choices = []
        self._pending_streaming = False
        if hasattr(self, "detected_instrument_var"):
            self.detected_instrument_var.set("")
            self.instrument_status_var.set("")
        self._current_backend = self.app_state.backend
        self._current_backend.on_event(self._on_backend_event)
        self._sound_check = None
        # One may already be going (the physical deck chose an instrument).
        status = getattr(self._current_backend, "get_sound_check_status", None)
        if status is not None:
            self._run_backend(status, lambda result, _error: self._handle_sound_check_status(result)
                              if result and hasattr(self, "sound_check_panel") else None)
        self._streamdeck_driver.rebind_backend(self._current_backend)
        if hasattr(self, "streamdeck_emulator"):
            self._refresh_volumes()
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
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right = ttk.Frame(self)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0))
        self.columnconfigure(0, weight=1, uniform="record_halves")
        self.columnconfigure(1, weight=1, uniform="record_halves")
        self.rowconfigure(0, weight=1)

        self._build_left(left)
        self._build_right(right)
        self._build_now_playing_bar()
        self._build_loading_overlay()

        self._start_preview()
        self._on_project_change()

    # --- the now-playing status bar (only while a session's open) ---

    _BAR_BG = "#1f232b"
    _BAR_TRACK = "#3a404c"
    _BAR_FILL = {True: "#e5484d", False: "#8b93a3"}  # recording / cued

    def _build_now_playing_bar(self) -> None:
        """Along the bottom of the tab, across both columns: the song
        playing (or cued), a progress bar, and how far into it the session
        is — elapsed / length and what's left. Shown only while a session's
        open (_set_now_playing_visible); polled from the backend's
        get_now_playing() meanwhile (_poll_now_playing)."""
        bg = self._BAR_BG
        bar = tk.Frame(self, background=bg, padx=14, pady=10)
        top = tk.Frame(bar, background=bg)
        top.pack(fill="x")
        self._np_state = tk.Label(top, text="", font=("TkDefaultFont", 11, "bold"), background=bg, foreground="#ffffff")
        self._np_state.pack(side="left")
        self._np_name = tk.Label(top, text="", font=("TkDefaultFont", 15, "bold"), background=bg, foreground="#ffffff",
                                 anchor="w")
        self._np_name.pack(side="left", padx=(10, 0), fill="x", expand=True)
        self._np_left = tk.Label(top, text="", font=("TkFixedFont", 13), background=bg, foreground="#aab1bf")
        self._np_left.pack(side="right")
        self._np_time = tk.Label(top, text="", font=("TkFixedFont", 15, "bold"), background=bg, foreground="#ffffff")
        self._np_time.pack(side="right", padx=(0, 14))
        self._np_canvas = tk.Canvas(bar, height=8, background=self._BAR_TRACK, highlightthickness=0, borderwidth=0)
        self._np_canvas.pack(fill="x", pady=(8, 0))
        self._np_fill = self._np_canvas.create_rectangle(0, 0, 0, 8, width=0, fill=self._BAR_FILL[False])
        self._np_bar = bar
        self._np_polling = False

    def _set_now_playing_visible(self, visible: bool) -> None:
        if not hasattr(self, "_np_bar"):
            return
        if visible:
            self._np_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
            if not self._np_polling:
                self._np_polling = True
                self._poll_now_playing()
        else:
            self._np_bar.grid_remove()

    @staticmethod
    def _clock(seconds: float) -> str:
        s = max(0, int(seconds))
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"

    def _poll_now_playing(self) -> None:
        if not self.winfo_exists():
            return
        if self._phase == "idle":
            self._np_polling = False
            return
        try:
            now = self.app_state.backend.get_now_playing()
        except Exception:  # noqa: BLE001 — a status bar never breaks the tab
            now = None
        self._show_now_playing(now)
        self.after(250, self._poll_now_playing)

    def _show_now_playing(self, now: dict | None) -> None:
        if now is None:
            self._np_state.configure(text="● SESSION")
            self._np_name.configure(text="Getting the next song ready…")
            self._np_time.configure(text="")
            self._np_left.configure(text="")
            self._np_canvas.coords(self._np_fill, 0, 0, 0, 8)
            return
        playing = bool(now.get("playing"))
        position, duration = float(now.get("position") or 0), float(now.get("duration") or 0)
        position = min(position, duration) if duration else position
        self._np_state.configure(text="● REC" if playing else "❚❚ CUED",
                                 foreground=self._BAR_FILL[True] if playing else "#aab1bf")
        self._np_name.configure(text=now.get("track_name") or "")
        self._np_time.configure(text=f"{self._clock(position)} / {self._clock(duration)}" if duration
                                else self._clock(position))
        self._np_left.configure(text=f"−{self._clock(duration - position)}" if duration else "")
        width = self._np_canvas.winfo_width()
        self._np_canvas.coords(self._np_fill, 0, 0, width * (position / duration) if duration else 0, 8)
        self._np_canvas.itemconfigure(self._np_fill, fill=self._BAR_FILL[playing])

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
        # Everything here has to fit the window without scrolling, Stream
        # Deck emulator included: the camera preview is the one stretchy
        # row (it fits itself to whatever height is left — see
        # _render_preview_frame), and every other row is kept to one line.
        row = 0
        row = self._build_connected_devices_panel(left, row)

        # Start Local/Start Streaming (on the on-screen Stream Deck emulator
        # below) shows one key per instrument that can be recorded right
        # now; pressing one opens the session with it (_begin_choosing/
        # _choose_instrument). One row: the two buttons, then what's
        # happening with the instrument choice.
        detect_row = ttk.Frame(left)
        detect_row.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.detected_instrument_var = tk.StringVar(value="")
        self.refresh_devices_button = ttk.Button(
            detect_row, text="↻ Refresh Devices", command=self._on_refresh_devices,
        )
        self.refresh_devices_button.pack(side="left")
        self.video_check_button = ttk.Button(
            detect_row, text="Video Check", command=self._on_toggle_video_check,
        )
        self.video_check_button.pack(side="left", padx=(6, 0))
        if not self.config_obj.instruments or not self._project_names:
            self.video_check_button.state(["disabled"])
        self.instrument_status_var = tk.StringVar(value="")
        ttk.Label(detect_row, textvariable=self.instrument_status_var, foreground="#666666").pack(
            side="left", padx=(10, 0))
        row += 1

        # Only shown once a MIDI-driven instrument is chosen
        # (self._detected_is_midi — see _handle_instrument_selected, which
        # grid()/grid_remove()s this and sets synth_voice_var to whatever's
        # currently playing) and stays up right through an active session —
        # a MIDI instrument's sound is meant to be changeable live while
        # playing, not just chosen once before Record. Selecting a new
        # value calls backend.set_synth_voice immediately (see _on_synth_
        # voice_changed); there's no separate "apply" step.
        self.synth_voice_row = ttk.Frame(left)
        self.synth_voice_row.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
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

        # The tuner (backend.py's "tuner_status"): shown while a session is
        # "waiting", between songs — the time to tune up. See _show_tuning.
        self.tuner_meter = TunerMeter(left)
        self.tuner_meter.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        self.tuner_meter.grid_remove()
        row += 1
        # The sound check (backend.py's "sound_check_status", audio/
        # sound_check.py): between choosing an instrument (anything but a
        # MIDI keyboard) and its session opening, which it has to pass
        # first. The same picture as the Stream Deck's touchscreen, each
        # check's verdict and what to do about it, and its buttons. See
        # _render_sound_check.
        self._build_sound_check_panel(left, row)
        row += 1

        # Never picked here: every session plays Up next, which the vault
        # makes for the identified instrument (its requested takes, then
        # its overflow setlist — set on the vault's Setlists page).
        self.project_var = tk.StringVar(value=SESSION_SETLIST)
        self.up_next_var = tk.StringVar(value="Up next: from the vault, once the instrument's chosen.")
        ttk.Label(left, textvariable=self.up_next_var, wraplength=480, foreground="#444444").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        row += 1

        if not self.config_obj.instruments:
            ttk.Label(
                left, text="No instruments configured. Set them up on the Studio Setup tab first.",
                foreground="#b00020",
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
            row += 1

        left.columnconfigure(1, weight=1)

        # The one row that stretches: it gets whatever height the rest
        # leaves, and never asks for more (grid_propagate(False)). Being
        # the only weighted row, it's also the only one grid shrinks when
        # the window's short, so the meters and the emulator below stay
        # on screen.
        self.preview_area = ttk.Frame(left, height=0)
        self.preview_area.grid(row=row, column=0, columnspan=2, sticky="nsew", pady=(0, 6))
        self.preview_area.grid_propagate(False)
        left.rowconfigure(row, weight=1)
        self.preview_area.columnconfigure(0, weight=1, uniform="preview_tiles")
        self.preview_area.columnconfigure(1, weight=1, uniform="preview_tiles")
        self._preview_tiles = {}
        self._preview_cameras = []
        self._preview_placeholder = tk.Label(
            self.preview_area, background="#1a1a1a", foreground="white", text="No camera preview",
        )
        self._preview_placeholder.grid(row=0, column=0, columnspan=2, sticky="nsew")
        self.preview_area.rowconfigure(0, weight=1)
        row += 1

        ttk.Label(left, text="Instrument", foreground="#666666").grid(row=row, column=0, sticky="w", padx=(0, 8))
        self.instrument_meter = LevelMeter(left)
        self.instrument_meter.grid(row=row, column=1, sticky="ew", pady=(0, 3))
        row += 1
        ttk.Label(left, text="Backing", foreground="#666666").grid(row=row, column=0, sticky="w", padx=(0, 8))
        self.backing_meter = LevelMeter(left)
        self.backing_meter.grid(row=row, column=1, sticky="ew")
        row += 1

        self.status_var = tk.StringVar(value="")
        self.status_var.trace_add("write", lambda *_: self._sound_check_status.configure(text=self.status_var.get())
                                  if hasattr(self, "_sound_check_status") else None)
        ttk.Label(left, textvariable=self.status_var, foreground="#2a7d2a", wraplength=480).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(2, 0)
        )
        row += 1

        self.streamdeck_emulator = StreamDeckEmulator(left, on_key=self._on_emulator_key)
        self.streamdeck_emulator.grid(row=row, column=0, columnspan=2, pady=(4, 0))
        self._update_emulator()
        self.streamdeck_emulator.update_monitoring_mode(self._monitoring_mode)

    # --- connected instruments panel (top of left column) ---
    #
    # Deliberately independent of choosing an instrument below: a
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
    # played until its key is pressed. Once one is
    # (_handle_instrument_selected), the one matching box is highlighted (a colored ring — see
    # _mark_device_identified/_reset_device_identifications), not
    # relabeled, since every box already shows its own instrument's name
    # from the moment it appeared.

    def _build_sound_check_panel(self, left: ttk.Frame, row: int) -> None:
        """The sound check covers the whole window, as the audio interface
        gate does (audio_gate.py): nothing else is to be touched until it's
        passed, or backed out of. Shown and hidden by _render_sound_check."""
        overlay = self.sound_check_overlay = tk.Frame(self.winfo_toplevel(), bg="#8a8a8a")
        card = ttk.Frame(overlay, padding=(28, 20), relief="solid", borderwidth=1)
        card.place(relx=0.5, rely=0.45, anchor="center")
        card.columnconfigure(0, weight=1)
        self.sound_check_title_var = tk.StringVar(value="Sound check")
        ttk.Label(card, textvariable=self.sound_check_title_var, font=("TkDefaultFont", 20, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(card, text="Play through it before the session opens: it checks the gain, the background noise "
                             "and the mics, so nothing's recorded wrong.", foreground="#666666", wraplength=640,
                  justify="left").grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))
        panel = self.sound_check_panel = ttk.Frame(card)
        panel.grid(row=2, column=0, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        self.sound_check_image = tk.Label(panel, bg="black", borderwidth=0)
        self.sound_check_image.grid(row=0, column=0, sticky="w")
        self._sound_check_photo = None
        self.sound_check_list = ttk.Frame(panel)
        self.sound_check_list.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        # Hearing yourself: the deck emulator's knob is under the overlay.
        from .streamdeck_emulator import _VolumeKnob
        from ..config import MAX_INSTRUMENT_VOLUME_PERCENT
        self.sound_check_knob = _VolumeKnob(card, "Instrument volume", "#00a05a", MAX_INSTRUMENT_VOLUME_PERCENT,
                                            lambda step: self._on_emulator_key("." if step > 0 else ","))
        self.sound_check_knob.grid(row=2, column=1, sticky="n", padx=(16, 0))
        buttons = ttk.Frame(card)
        buttons.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.sound_check_record_button = ttk.Button(buttons, text="Record", command=self._record_after_sound_check)
        self.sound_check_record_button.pack(side="left")
        ttk.Button(buttons, text="Run again", command=self._restart_sound_check).pack(side="left", padx=(6, 0))
        self.auto_gain_button = ttk.Button(buttons, text="Auto Gain", command=self._auto_gain)
        self._sound_check_cancel = ttk.Button(buttons, text="Cancel", command=self._cancel_sound_check)
        self._sound_check_cancel.pack(side="right")
        self.sound_check_message_var = tk.StringVar(value="")
        self._sound_check_message = ttk.Label(card, textvariable=self.sound_check_message_var, foreground="#c62828",
                                              wraplength=640, justify="left")
        self._sound_check_message.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        # The session's downloads, going on meanwhile (backend._SessionPrep).
        self._sound_check_status = ttk.Label(card, foreground="#2a7d2a", wraplength=640, justify="left")
        self._sound_check_status.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._sound_check_list_key: tuple | None = None
        # The window's, not this tab's: goes with the tab.
        self.bind("<Destroy>", lambda e: overlay.destroy() if e.widget is self and overlay.winfo_exists() else None,
                  add="+")

    def _cancel_sound_check(self) -> None:
        """Back out: no session, the instrument unchosen (Stop Session)."""
        self._streamdeck_driver.stop_session(on_done=lambda: self.after(0, self._after_stop_session))

    def _build_connected_devices_panel(self, left: ttk.Frame, row: int) -> int:
        self.connected_devices_frame = ttk.Frame(left)
        self.connected_devices_frame.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        row += 1
        self.no_devices_label = ttk.Label(
            self.connected_devices_frame, text="No instrument connected.",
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
            self._device_boxes[key]["frame"].pack(side="top", fill="x", pady=(0, 2))

    def _make_device_box(self, full_name: str) -> dict:
        inst = self.config_obj.get_instrument(full_name) if self.config_obj else None
        label = inst.label if inst is not None else ""
        frame = tk.Frame(
            self.connected_devices_frame, relief="solid", borderwidth=1,
            highlightthickness=0, highlightbackground=color_for_label(label), padx=8, pady=2,
        )
        if label:
            ttk.Label(frame, text=label, font=("TkDefaultFont", 8), foreground=color_for_label(label)).pack(
                side="left", padx=(0, 8)
            )
        name_label = tk.Label(frame, text=full_name, font=_BOX_NAME_FONT_NORMAL)
        name_label.pack(side="left")
        return {"frame": frame, "label": label, "name_label": name_label}

    def _mark_device_identified(self, full_name: str) -> None:
        """`full_name` was just chosen — ring its box and
        enlarge its instrument-name text (it already shows that
        instrument's own name; see the panel's own docstring for why
        nothing here needs relabeling), and hide every other box
        entirely, so the one thing left on screen is unambiguous. A
        no-op for `full_name` if it somehow has no box right now
        (harmless)."""
        self._identified_full_name = full_name
        for key, box in self._device_boxes.items():
            if key == full_name:
                box["frame"].configure(highlightthickness=_BOX_HIGHLIGHT_THICKNESS)
                box["name_label"].configure(font=_BOX_NAME_FONT_IDENTIFIED)
                box["frame"].pack(side="top", fill="x", pady=(0, 2))
            else:
                box["frame"].pack_forget()

    def _reset_device_identifications(self) -> None:
        """Undo _mark_device_identified — turn every box's ring off,
        its instrument-name text back to normal size, and bring back
        whichever boxes it hid. Called wherever the rest of the
        choice resets (_reset_identify: Stop, session end), so a box
        never keeps showing a *previous* session's highlight (or stays
        hidden). No box's instrument name itself is ever touched here
        — unlike the old device-keyed design, there's nothing that ever
        needs to go back to a "not yet identified" placeholder."""
        self._identified_full_name = None
        for box in self._device_boxes.values():
            box["frame"].configure(highlightthickness=0)
            box["name_label"].configure(font=_BOX_NAME_FONT_NORMAL)
            box["frame"].pack(side="top", fill="x", pady=(0, 2))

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
            row = SetlistRow(self.setlist_rows_frame, i)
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

    def _on_setlist_loaded(self, data: dict | None, error: str | None) -> None:
        if error or data is None:
            self.status_var.set(f"Could not load setlist: {error}")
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
        """Get Up next from the vault for the instrument just chosen, and
        show it; then `then()` (opening the session) once it's loaded. The session remakes it as it opens anyway: this is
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
        launch. last_selected_instrument isn't touched here: backend.py's
        select_instrument saves it as an instrument key is pressed."""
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

    # --- choosing the instrument ---
    #
    # Mirrors RecordingDeckDriver's own identify_state machine (see
    # recording_driver.py's _begin_choosing/_choose) so the on-screen Stream
    # Deck emulator behaves like the physical one, with this frame's own
    # Tk-side status text, key disabling and error dialogs on top.
    # `self._identify_state` is "idle" (Start Local/Start Streaming shown) |
    # "choosing" (one key per instrument in self._choices).

    def _update_emulator(self) -> None:
        self.streamdeck_emulator.update_recording_page(
            self._phase, self._video_check_phase, self._identify_state,
            instruments=self._choices if self._identify_state == "choosing" else None,
            sound_check=self._sound_check if self._phase == "idle" else None,
        )

    def _reset_identify(self) -> None:
        """Back to before Start Local/Start Streaming: no instrument chosen."""
        self._detected_instrument = ""
        self._detected_is_midi = False
        self.detected_instrument_var.set("")
        self._reset_device_identifications()
        self.synth_voice_row.grid_remove()
        self.instrument_status_var.set("")
        self._identify_state = "idle"
        self._choices = []

    def _begin_choosing(self, streaming: bool) -> None:
        """Start Local/Start Streaming was just pressed — remember which and
        show a key per instrument that can be recorded right now
        (backend.selectable_instruments). `self._phase` stays "idle"; only
        an instrument key opens a session."""
        backend = self.app_state.backend

        def done(choices: list[dict] | None, error: str | None) -> None:
            if not self.winfo_exists() or self._phase != "idle" or self._identify_state != "idle":
                return
            if error:
                self.instrument_status_var.set(error)
                return
            if not choices:
                self.instrument_status_var.set(
                    "No instrument can be recorded right now: is the audio interface on? (Instruments are "
                    "set up on the Studio Setup tab.)")
                return
            self._pending_streaming = streaming
            self._choices = choices
            self._identify_state = "choosing"
            self.instrument_status_var.set("Choose the instrument to record.")
            self._update_emulator()

        self._run_backend(backend.selectable_instruments, done)

    def _choose_instrument(self, name: str) -> None:
        """An instrument key: select it (backend.select_instrument) and make
        its Up next; a MIDI keyboard's session then opens at once, anything
        else's sound check starts (the backend's doing: its panel shows,
        and Record opens the session once it's passed). If opening fails,
        the keys stay up for another try (_on_start_result)."""
        for idx in range(len(self._choices)):
            self.streamdeck_emulator.set_key_enabled(idx, False)
        self.instrument_status_var.set(f"Starting with {name}…")
        backend = self.app_state.backend

        def done(_result, error: str | None) -> None:
            if not self.winfo_exists():
                return
            if error:
                self._enable_choice_keys()
                self.instrument_status_var.set(error)
                return
            choice = next((c for c in self._choices if c.get("full_name") == name), {})
            if choice.get("is_midi"):
                self._prepare_up_next(name, lambda: self._start_recording(streaming=self._pending_streaming))
            else:
                self._prepare_up_next(name)
                self.instrument_status_var.set(f"{name}: sound check before recording.")

        self._run_backend(lambda: backend.select_instrument(name), done)

    def _enable_choice_keys(self) -> None:
        for idx in range(len(self._choices)):
            self.streamdeck_emulator.set_key_enabled(idx, True)

    def _handle_instrument_selected(self, data: dict) -> None:
        name = data.get("instrument", "")
        self._detected_instrument = name
        self.detected_instrument_var.set(name.upper())
        self._mark_device_identified(name)
        label = data.get("label", "")
        self.instrument_status_var.set(" — ".join(part for part in (label, data.get("full_name", "")) if part))
        self._detected_is_midi = bool(data.get("is_midi"))
        if self._detected_is_midi:
            self.synth_voice_var.set(data.get("synth_voice") or DEFAULT_SYNTH_VOICE)
            self.synth_voice_row.grid()
        else:
            self.synth_voice_row.grid_remove()
        self._refresh_setlist()
        self._update_start_button_state()

    def _on_synth_voice_changed(self, _event: object = None) -> None:
        """The "Sound" picker was changed — applies immediately (no
        separate confirm step), whether or not a session is currently
        recording (see Backend.set_synth_voice: it reaches whichever
        engine — the ambient monitor's before a session, the session's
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
        elif self._phase == "idle" and self._detected_instrument:
            # Up next is the voice's (its requested takes, its overflow
            # setlist), not the keyboard's: show the new voice's.
            self._prepare_up_next(self._detected_instrument)

    _SOUND_CHECK_COLORS = {"ok": "#1e9e5a", "check": "#c98a00", "bad": "#c62828", "": "#666666"}
    _CHECK_MARKS = {"pass": ("✓", "#1e9e5a"), "fail": ("✗", "#c62828"), "info": ("•", "#2a7ab8"),
                    "skipped": ("–", "#888888"), "pending": ("…", "#888888")}

    def _show_tuning(self) -> None:
        """Show the tuner while the session waits between songs; hide it
        otherwise (idle, or a song playing)."""
        if self._phase == "waiting":
            self.tuner_meter.grid()
            if self._tuner_note is None:
                self.tuner_meter.clear()
        else:
            self._tuner_note = None
            self._tuner_smoother.reset()
            self.tuner_meter.grid_remove()
        self._render_sound_check()

    def _refresh_volumes(self) -> None:
        """The emulator's knobs to what the backend has now (off the Tk
        thread: it waits on the session lock)."""
        backend = self.app_state.backend
        self._run_backend(backend.get_volume_levels,
                          lambda levels, _error: self._show_volumes(levels)
                          if levels is not None and self.winfo_exists() else None)

    def _show_volumes(self, levels: dict) -> None:
        self.streamdeck_emulator.update_volumes(levels)
        if hasattr(self, "sound_check_knob"):
            self.sound_check_knob.set_value(levels.get("instrument"))

    def _handle_sound_check_status(self, data: dict) -> None:
        was_active = self._sound_check is not None
        self._sound_check = dict(data) if data.get("active") else None
        if was_active != (self._sound_check is not None):
            self._refresh_volumes()  # a monitor opened or closed: an instrument to set, or not
        self._render_sound_check()
        self._update_emulator()

    def _render_sound_check(self) -> None:
        data = self._sound_check
        if data is None or self._phase != "idle":
            self.sound_check_overlay.place_forget()
            self._sound_check_list_key = None
            return
        self.sound_check_title_var.set(f"Sound check — {data.get('instrument') or ''} "
                                       f"({data.get('input_label') or ''})")
        # The deck's touchscreen page, as is (streamdeck_controller.py).
        from PIL import Image, ImageDraw, ImageTk
        from ..streamdeck_controller import _draw_sound_check_page
        img = Image.new("RGB", (800, 100), "black")
        _draw_sound_check_page(ImageDraw.Draw(img), 800, 100, data)
        # As wide as the window allows, 400-800 px.
        width = max(400, min(800, self.winfo_toplevel().winfo_width() - 160))
        if width != 800:
            img = img.resize((width, int(100 * width / 800)), Image.LANCZOS)
        self._sound_check_photo = ImageTk.PhotoImage(img)
        self.sound_check_image.configure(image=self._sound_check_photo)

        checks = data.get("checks") or []
        key = tuple((c.get("id"), c.get("state"), c.get("detail"), c.get("advice")) for c in checks)
        if key != self._sound_check_list_key:
            self._sound_check_list_key = key
            for child in self.sound_check_list.winfo_children():
                child.destroy()
            for i, c in enumerate(checks):
                if c.get("state") == "pending":
                    continue
                mark, color = self._CHECK_MARKS.get(c.get("state"), ("", "#666666"))
                ttk.Label(self.sound_check_list, text=mark, foreground=color, width=2).grid(row=i, column=0, sticky="nw")
                text = f"{c.get('title')}: {c.get('detail') or ''}"
                if c.get("state") == "fail" and c.get("advice"):
                    text += f"\n{c['advice']}"
                ttk.Label(self.sound_check_list, text=text, foreground=color if c.get("state") == "fail" else "",
                          wraplength=560, justify="left").grid(row=i, column=1, sticky="w")
        passed = data.get("passed") is True
        self.sound_check_record_button.state(["!disabled"] if passed else ["disabled"])
        if passed:
            self.sound_check_message_var.set("")
        auto = data.get("auto_gain") or {}
        if data.get("auto_gain_available"):
            self.auto_gain_button.configure(text="Cancel Auto Gain" if auto.get("phase") == "running" else "Auto Gain")
            self.auto_gain_button.pack(side="left", padx=(6, 0))
        else:
            self.auto_gain_button.pack_forget()
        if not self.sound_check_overlay.winfo_ismapped():
            self.sound_check_overlay.place(x=0, y=0, relwidth=1, relheight=1)
            self.sound_check_overlay.lift()
            self._refresh_volumes()

    def _sound_check_streaming(self) -> bool:
        """Local or streaming, as chosen before the instrument: this tab's
        own choice if it chose it, else the physical deck's."""
        if self._identify_state == "choosing":
            return self._pending_streaming
        return self._streamdeck_driver._pending_streaming

    def _record_after_sound_check(self) -> None:
        data = self._sound_check or {}
        if data.get("passed") is True:
            self._start_recording(streaming=self._sound_check_streaming())
            return
        failing = [c for c in data.get("checks") or [] if c.get("state") == "fail"]
        self.sound_check_message_var.set(
            f"Not yet: {failing[0].get('advice') or failing[0].get('detail')}" if failing
            else "Not yet: the sound check is still going.")

    def _restart_sound_check(self) -> None:
        backend = self.app_state.backend
        self.sound_check_message_var.set("")

        def done(_result, error: str | None) -> None:
            if error and self.winfo_exists():
                self.sound_check_message_var.set(error)
        self._run_backend(lambda: backend.restart_sound_check(), done)

    def _auto_gain(self) -> None:
        backend = self.app_state.backend

        def done(_result, error: str | None) -> None:
            if error and self.winfo_exists():
                self.sound_check_message_var.set(error)
        self._run_backend(lambda: backend.start_auto_gain(), done)

    def _handle_tuner_status(self, data: dict) -> None:
        # The backend only sends readings while no song is playing.
        note = data.get("note")
        if note is None or self._phase != "waiting":
            return
        self._tuner_note = note
        self._tuner_cents = self._tuner_smoother.update(note, float(data.get("cents", 0.0)))
        self.tuner_meter.set_reading(self._tuner_note, self._tuner_cents)

    def _select_row(self, index: int) -> None:
        if not self._setlist or index >= len(self._setlist.tracks):
            return
        self._selected_track = self._setlist.tracks[index]
        self._selected_track_index = index
        for row in self._setlist_rows:
            row.set_selected(row.index == index)
        self._update_start_button_state()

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
        self.refresh_devices_button.state(["!disabled"] if enabled else ["disabled"])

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
        rows = (len(self._preview_cameras) + 1) // 2 if many else 1
        for r in range(max(rows, 8)):
            # Equal rows sharing the area's height (and any left over from
            # a bigger set of cameras collapse to nothing).
            self.preview_area.rowconfigure(r, weight=1 if r < rows else 0,
                                           uniform="preview_rows" if r < rows else "")
        for i, (device, label) in enumerate(self._preview_cameras):
            frame = ttk.Frame(self.preview_area)
            if not many:
                frame.grid(row=0, column=0, columnspan=2, sticky="nsew")
            else:
                # An equal grid, two across: no camera bigger than another.
                frame.grid(row=i // 2, column=i % 2, sticky="nsew",
                           padx=(0, 2) if i % 2 == 0 else (2, 0), pady=(0, 2))
            frame.pack_propagate(False)  # the cell sizes the tile, never the picture
            image = tk.Label(frame, background="#1a1a1a", foreground="white",
                             text="Waiting for camera preview...", wraplength=280)
            tile = {"frame": frame, "image": image, "imgtk": None, "width": 0, "height": 0}
            caption = label
            version = self._camera_versions.get(device)
            outdated = bool(version and version.get("outdated"))
            if version and version.get("version"):
                caption += f" · app {version['version']}"
            if outdated:
                caption += f" — update to {version['latest']}"
            if many or version:
                # One line, so it takes as little as possible from the picture.
                ttk.Label(frame, text=caption, foreground="#b00020" if outdated else "#666666").pack(
                    side="bottom", anchor="w")
            # Packed last so the captions keep their line and the picture
            # gets the rest of the cell.
            image.pack(side="top", fill="both", expand=True)
            image.bind("<Configure>", lambda e, t=tile: t.update(width=e.width, height=e.height))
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
        # backend.py) to keep local/remote streaming cheap. Scale to fit the
        # cell Tk has actually given the tile — width and height both, so
        # the preview never pushes the rest of the column off screen —
        # preserving aspect ratio.
        box_w, box_h = tile["width"], tile["height"]
        if box_w > 1 and box_h > 1:
            scale = min(box_w / image.width, box_h / image.height)
            size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
            if size != image.size:
                image = image.resize(size, Image.LANCZOS)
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
        self.app_state.remove_listener(self._on_app_state_changed)
        self._streamdeck_driver.disconnect()

    # --- recording ---

    def _on_emulator_key(self, key: str) -> None:
        """Dispatch a click on the on-screen Stream Deck emulator. "r"
        (Start Local/Unpause/Stop), "s" (Start Streaming) and the instrument
        keys go through this frame's own flow (its status text, key
        disabling, error dialogs); every other key (Next/Restart/Monitor/
        volume) goes straight through the shared driver, exactly like a
        physical Stream Deck press does (see _on_streamdeck_key)."""
        if key == STOP_SESSION_KEY:
            # Always there, and never waits on anything: ends the session,
            # calls off one still opening, or backs out of choosing.
            self._streamdeck_driver.stop_session(on_done=lambda: self.after(0, self._after_stop_session))
        elif key in ("r", "s"):
            self._on_toggle_recording(streaming=(key == "s"))
        elif key.startswith(INSTRUMENT_KEY_PREFIX):
            if self._phase == "idle" and self._identify_state == "choosing":
                self._choose_instrument(key[len(INSTRUMENT_KEY_PREFIX):])
        else:
            self._streamdeck_driver.handle_key(key)

    def _on_toggle_recording(self, streaming: bool = False) -> None:
        if self._phase == "idle":
            if self._sound_check is not None:
                self._record_after_sound_check()
            elif self._identify_state == "idle":
                self._begin_choosing(streaming=streaming)
        elif self._phase == "waiting":
            self._unpause_recording()
        elif self._phase == "recording":
            self._stop_recording()

    def _build_selected_request(self) -> StartRecordingRequest | None:
        """Build a StartRecordingRequest from the chosen instrument
        and current project/track selection — shared by _start_recording
        and _start_video_check. Shows an error dialog and returns None if
        incomplete."""
        # The physical deck's instrument key (the shared driver) chooses
        # without going through this frame's own flow.
        instrument_name = self._detected_instrument or self._streamdeck_driver.selected_instrument
        if not instrument_name:
            messagebox.showerror("Cannot start", "Choose an instrument first.")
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
        Start Streaming (from choosing, or a session called off as it
        opened — neither gets a phase change of its own)."""
        if not self.winfo_exists() or self._phase != "idle":
            return
        self._reset_identify()
        self._update_emulator()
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
            self._enable_choice_keys()
            self.instrument_status_var.set("Choose the instrument to record.")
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
                self._set_now_playing_visible(self._phase != "idle")
                self._refresh_volumes()
                self._show_tuning()
                if self._phase == "idle":
                    self._refresh_setlist_from_server()
                    # Reset for the *next* recording — a session just
                    # ended, and the performer may well pick up something
                    # else for the next one: chosen again once Start Local/
                    # Start Streaming is pressed — see _begin_choosing.
                    self._reset_identify()
                else:
                    # A session just actually opened.
                    self._identify_state = "idle"
                    self._choices = []
                self._update_emulator()
                # Both keys Start disabled against a double click: key 1 is
                # Restart once a session's open, so it must come back too
                # (it used to stay disabled the whole session).
                self.streamdeck_emulator.set_key_enabled(0, True)
                self.streamdeck_emulator.set_key_enabled(1, True)
                self._set_controls_enabled(self._phase == "idle")
                self._update_start_button_state()
        elif event == "instrument_selected":
            self._handle_instrument_selected(data)
        elif event == "tuner_status":
            self._handle_tuner_status(data)
        elif event == "sound_check_status":
            self._handle_sound_check_status(data)
        elif event == "volume_levels":
            self._show_volumes(data)
        elif event == "video_check_status":
            if "status" in data:
                self.status_var.set(data["status"])
            if "phase" in data:
                self._video_check_phase = data["phase"]
                self._update_recording_active()
                self._update_emulator()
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
