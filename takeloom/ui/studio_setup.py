"""Studio Setup screen: studio identity, the inputs note, and instrument
assignment.

Mirrors the fields configured by the `takeloom setup-studio` CLI command,
plus the input-label and instrument sections of `setup-recording-devices`
and `setup-instruments` — grouped here because instruments are just names
attached to input labels, so editing both together avoids bouncing between
tabs. Sample rate/buffer/output device/camera/Stream Deck selection stays
on the Recording Devices tab (see recording_devices.py). Reads/writes this
machine's own config.

The Instruments table's Detect-all and per-row Train buttons, and the
Min/Max Hz fields they drove (Backend.start_detect_all/start_instrument_
train/stop_instrument_test), are deliberately pulled out of this tab for
now — not removed from the backend, just not wired up here. Train is
coming back later; until then Min/Max Hz just round-trip whatever's
already in config unchanged (see _InstrumentRow), with no UI to view or
edit them. Tuning (the Record tab's tuner needle target notes — see
audio/pitch.py) *is* editable here, as a free-text "E2 A2 D3 G3 B3 E4"-
style field, unlike Min/Max Hz.
"""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..audio.pitch import TUNING_PRESETS_BY_LABEL, format_tuning, parse_tuning
from ..backend import BackendError
from ..config import INSTRUMENT_LABELS, Instrument, StudioConfig
from .app_state import AppState
from .audio_unavailable import build_audio_unavailable_notice
from .instrument_colors import make_label_badge

FIELDS = [
    ("studio_name", "Studio name"),
    ("studio_location", "Studio location"),
    ("studio_musician", "Studio musician (default performer)"),
    ("inspiration_server", "Inspiration server URL"),
    ("inspiration_api_key", "Inspiration API key"),
]

# Rendered in their own "Vault" section (see _build_vault_section) rather
# than the plain FIELDS loop above, since local_vault gets a folder-picker
# button alongside its Entry and the whole group needs its own heading —
# _on_save still writes both back from self._vars, same as any FIELDS entry.
VAULT_FIELDS = [
    ("session_vault_path", "Local vault"),
    ("vault_server", "Remote vault server"),
]

_VAULT_MODE_LABELS = [("local", "Local only"), ("remote", "Remote only"), ("both", "Both")]

# What the old Input column's analog entry stood for: the interface. Kept
# only as the (one) "input label" name rows are built with.
_AUDIO_INPUT_CHOICE = "Audio interface"


class _InstrumentRow:
    """One editable instrument row, gridded directly into the shared table
    so its columns line up exactly with the header above.

    Min/Max Hz aren't rendered here — there's no UI to set them right now
    (see the module docstring's note on Detect/Train being pulled out),
    but freq_min_var/freq_max_var still round-trip whatever's already in
    config unchanged (set from the loaded Instrument, read back by
    to_instrument()) rather than silently dropping it on save. Tuning
    *is* rendered, as an editable combobox (tuning_var) — typing a custom
    tuning still works (parse_tuning tolerates a typo by just dropping
    that one token, same tolerance _parse_hz already extends to a
    garbled Min/Max Hz entry), but its dropdown also offers common named
    presets for whichever instrument label is currently selected (see
    audio/pitch.py's TUNING_PRESETS_BY_LABEL and _refresh_tuning_presets/
    _on_tuning_preset_picked below) — empty (no presets, e.g. drums/
    midi-keyboard) just leaves it a plain text field.

    The "Recorded with" column isn't set up: it follows from the label
    (_refresh_recorded_via). A "midi-keyboard" row is MIDI-driven
    (config.Instrument.midi_device — see audio/synth.py, audio/
    midi_input.py): its sound is synthesized from whichever keyboard is
    plugged in. Every other row is recorded from the audio interface,
    through the microphone input or plugged straight in (audio/devices.py's
    instrument_input).

    Which synth sound (piano/organ — audio/synth.py's SYNTH_VOICES) a
    MIDI row actually plays isn't set here at all — that's the Record
    page's "Sound" picker (ui/record.py), changeable live while playing.
    synth_voice still round-trips through this row unedited (self.
    _synth_voice, set once at construction from the loaded Instrument),
    same reasoning as freq_min_var/freq_max_var above: Save must not
    silently blank out a value some other part of the app is
    responsible for. instrument_volume (self._instrument_volume) is
    carried through the exact same way, for the exact same reason — it's
    the Record page's live-monitor dial (backend.py's adjust_
    instrument_volume), deliberately per-instrument rather than fixed
    here, not something this row has any control for.

    Which control on a keyboard does what (its volume knob, voice knob,
    etc.) isn't set here either — that's a fact about the keyboard model,
    defined in code by its driver (keyboard_drivers/)."""

    def __init__(
        self,
        table: ttk.Frame,
        row: int,
        input_label_names: list[str],
        midi_device_names: list[str],
        on_remove,
        input_label: str = "",
        full_name: str = "",
        label: str = "",
        musician: str = "",
        freq_min_hz: float = 0.0,
        freq_max_hz: float = 0.0,
        tuning: list[str] | None = None,
        midi_device: str = "",
        synth_voice: str = "",
        instrument_volume: int = 100,
    ) -> None:
        self._on_remove = on_remove
        self._input_label_names = list(input_label_names)
        # How it's recorded isn't set up: it follows from its label (a
        # "midi-keyboard" is played on whichever MIDI keyboard is plugged
        # in; a mic'd one through the microphone input; the rest DI'd —
        # audio/devices.py's instrument_input). Its keyboard is kept.
        self._midi_device = midi_device
        self._midi_device_names = list(midi_device_names)
        self.input_label_var = tk.StringVar(value="")
        self.full_name_var = tk.StringVar(value=full_name)
        self.label_var = tk.StringVar(value=label or INSTRUMENT_LABELS[0])
        self.musician_var = tk.StringVar(value=musician)
        self.freq_min_var = tk.StringVar(value=(f"{freq_min_hz:g}" if freq_min_hz else ""))
        self.freq_max_var = tk.StringVar(value=(f"{freq_max_hz:g}" if freq_max_hz else ""))
        self.tuning_var = tk.StringVar(value=format_tuning(tuning or []))
        # Neither is a tk.StringVar/widget — nothing here edits either
        # (see the Record page's "Sound" picker and Instrument Volume
        # dial instead), just carries them through to_instrument()
        # unchanged so Save doesn't wipe them out.
        self._synth_voice = synth_voice
        self._instrument_volume = instrument_volume
        # display name -> notes for whichever label is currently selected
        # — refreshed by _refresh_tuning_presets, read by _on_tuning_
        # preset_picked once the user actually picks one from the
        # dropdown popup (typing a custom value never touches this).
        self._tuning_presets: dict[str, list[str]] = {}

        tuning_combo = ttk.Combobox(table, textvariable=self.tuning_var, width=18)
        tuning_combo.bind("<<ComboboxSelected>>", self._on_tuning_preset_picked)

        # Column widths are chosen so the whole row (through the Remove
        # button) still fits the default 1100px window — Input has to
        # hold a "MIDI: <device>" entry now, so Tuning gives back some
        # of what it takes. Anything longer is clipped in the closed
        # combobox but shown in full in its dropdown popup.
        self.widgets = [
            ttk.Entry(table, textvariable=self.full_name_var, width=20),
            ttk.Combobox(table, textvariable=self.label_var, values=INSTRUMENT_LABELS, state="readonly", width=16),
            ttk.Label(table, textvariable=self.input_label_var, width=19, foreground="#444444"),
            ttk.Entry(table, textvariable=self.musician_var, width=10),
            tuning_combo,
            ttk.Button(table, text="Remove", command=lambda: self._on_remove(self)),
        ]
        for col, widget in enumerate(self.widgets):
            widget.grid(row=row, column=col, sticky="w", padx=(0, 4), pady=2)

        self._refresh_tuning_presets()
        # Not the label combobox's own <<ComboboxSelected>> — a trace
        # catches every way label_var can change (picking a different
        # label being the only one right now, but this way nothing new
        # that sets it programmatically later would silently stop
        # refreshing the tuning dropdown too).
        self.label_var.trace_add("write", self._refresh_tuning_presets)
        self.label_var.trace_add("write", self._refresh_recorded_via)
        self._refresh_recorded_via()

    def _refresh_recorded_via(self, *_args) -> None:
        from ..audio.devices import instrument_input_kind
        label = self.label_var.get().strip()
        if label == "midi-keyboard":
            text = "MIDI keyboard"
        else:
            text = "Microphones" if instrument_input_kind(label) == "mic" else "Plugged in (DI)"
        self.input_label_var.set(text)

    def set_input_choices(self, input_label_names: list[str], midi_device_names: list[str]) -> None:
        """Refresh the Input dropdown's choices, e.g. after "Reload
        Devices" — mirrors _InputRow.set_input_devices. Never touches
        the current selection."""
        self._input_label_names = list(input_label_names)
        self._midi_device_names = list(midi_device_names)

    def _refresh_tuning_presets(self, *_args) -> None:
        presets = TUNING_PRESETS_BY_LABEL.get(self.label_var.get().strip(), [])
        self._tuning_presets = dict(presets)
        self.widgets[4]["values"] = list(self._tuning_presets.keys())

    def _on_tuning_preset_picked(self, _event: object = None) -> None:
        notes = self._tuning_presets.get(self.tuning_var.get())
        if notes is not None:
            self.tuning_var.set(format_tuning(notes))

    def set_row(self, row: int) -> None:
        for widget in self.widgets:
            widget.grid(row=row)

    def destroy(self) -> None:
        for widget in self.widgets:
            widget.destroy()

    def to_instrument(self) -> Instrument | None:
        full_name = self.full_name_var.get().strip()
        # config.Instrument.is_midi (what every backend.py code path
        # branches on) is just "midi_device is non-empty".
        midi_device = ""
        if self.label_var.get().strip() == "midi-keyboard":
            # Whichever keyboard is plugged in when it's chosen on the Record
            # tab (backend.py's select_instrument); its last one until then.
            midi_device = self._midi_device or (self._midi_device_names[0] if self._midi_device_names
                                                else "MIDI keyboard")
        if not full_name:
            return None
        return Instrument(
            full_name=full_name,
            label=self.label_var.get().strip(),
            musician=self.musician_var.get().strip(),
            freq_min_hz=self._parse_hz(self.freq_min_var),
            freq_max_hz=self._parse_hz(self.freq_max_var),
            tuning=parse_tuning(self.tuning_var.get()),
            midi_device=midi_device,
            synth_voice=self._synth_voice,
            instrument_volume=self._instrument_volume,
        )

    @staticmethod
    def _parse_hz(var: tk.StringVar) -> float:
        text = var.get().strip()
        try:
            return float(text) if text else 0.0
        except ValueError:
            return 0.0


class StudioSetupFrame(ttk.Frame):
    """Form for studio identity and instruments."""

    def __init__(self, master: tk.Misc, app_state: AppState) -> None:
        super().__init__(master)
        self.app_state = app_state
        self.config_obj: StudioConfig | None = None
        self.input_devices: list[dict] = []
        self.midi_devices: list[str] = []
        self.table: ttk.Frame | None = None
        self._vars: dict[str, tk.StringVar] = {}
        self._instrument_rows: list[_InstrumentRow] = []

        self.bind("<Destroy>", self._on_destroy)

        self._build_scroll_container()
        ttk.Label(self.content, text="Loading...").pack(anchor="w")
        self._load()

    def _build_scroll_container(self) -> None:
        """Studio Setup's content (studio identity fields, vault section,
        input labels, and the instrument table) easily runs taller than
        the window now — wraps it all in a scrollable canvas rather than
        letting it clip. self.content (a plain ttk.Frame) is what every
        _build_*/_on_loaded method below actually grids/packs onto, not
        self directly; self itself just holds the footer (built first, so
        it claims its space at the bottom before the canvas expands into
        whatever's left) and the canvas + scrollbar."""
        self._build_footer()

        canvas = tk.Canvas(self, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.content = ttk.Frame(canvas)
        content_window = canvas.create_window((0, 0), window=self.content, anchor="nw")

        def _on_content_configure(_event: object) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event: object) -> None:
            # Stretches self.content to the canvas's own width so widgets
            # using sticky="ew"/columnconfigure(weight=1) still fill the
            # window horizontally — only the vertical extent scrolls.
            canvas.itemconfigure(content_window, width=event.width)

        self.content.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        self._canvas = canvas
        self._bind_mousewheel(canvas)

    def _on_mousewheel(self, event: object) -> None:
        # event.delta isn't pre-scaled to multiples of 120 on macOS the
        # way it is on Windows — it's a small raw value (often -1..-3/
        # 1..3 per notch, sometimes a couple dozen for a fast trackpad
        # swipe), so the once-conventional "divide by 120" rounds every
        # ordinary scroll down to 0 units, i.e. no visible movement at
        # all. Just move a fixed one unit per event instead, signed by
        # delta's direction.
        self._canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _bind_mousewheel(self, widget: tk.Misc) -> None:
        """Bind the scroll handler directly on `widget` and, recursively,
        every one of its descendants, rather than a single bind_all
        ("<MouseWheel>", ...) on the Tk-global "all" bindtag — belt and
        suspenders against however a given machine's Tk build happens to
        route wheel events, confirmed (on at least one real machine,
        Tcl/Tk 9.0.4 on Aqua via Homebrew) to sometimes not deliver
        <MouseWheel> to *any* Tk widget at all, bind_all included — down
        to a completely bare `tk.Tk()` with nothing else running, and
        even to Tcl/Tk's own `wish` shell with zero Python involved. That
        turned out to be an environment-level gap (this exact Tcl/Tk
        build not receiving the OS scroll-wheel event at all, on that
        machine, for any Tk app), not a binding-strategy bug — no
        widget-level fix here can compensate for the OS never delivering
        the event in the first place. The scrollbar itself still works
        by dragging regardless, since that's ordinary mouse-button
        press/drag, not a wheel event.

        Plain widget.bind() (no add="+") deliberately overwrites rather
        than stacks, so re-running this over an already-bound subtree
        (see the call at the end of _on_loaded, after _build() has
        populated self.content, and again from _add_input_row/_add_
        instrument_row whenever a row's added later) is safe/idempotent
        instead of accumulating duplicate handlers that would fire
        multiple times per actual scroll."""
        widget.bind("<MouseWheel>", self._on_mousewheel)
        for child in widget.winfo_children():
            self._bind_mousewheel(child)

    def _build_footer(self) -> None:
        """Save (and its status message) live outside the scrollable
        canvas, in their own frame pinned to the bottom of the tab —
        always visible regardless of where the content above is
        scrolled to. save_button starts disabled since there's nothing
        to save until _on_loaded actually finishes (see its own
        enabling at the end of _build())."""
        footer = ttk.Frame(self)
        footer.pack(side="bottom", fill="x")
        ttk.Separator(footer, orient="horizontal").pack(fill="x", pady=(0, 8))
        bottom_row = ttk.Frame(footer)
        bottom_row.pack(fill="x", pady=(0, 8))
        self.status_var = tk.StringVar(value="")
        ttk.Label(bottom_row, textvariable=self.status_var, foreground="#2a7d2a").pack(side="left")
        self.save_button = ttk.Button(bottom_row, text="Save", command=self._on_save)
        self.save_button.pack(side="right")
        self.save_button.state(["disabled"])

    def _on_destroy(self, _event: object) -> None:
        self.unbind_all("<MouseWheel>")

    # --- loading ---

    def _load(self) -> None:
        backend = self.app_state.backend

        def worker() -> None:
            try:
                config = backend.get_config()
                devices = backend.list_audio_devices()
                midi_devices = backend.list_midi_devices()
                error = None
            except BackendError as e:
                config, devices, midi_devices, error = None, [], [], str(e)
            self.after(0, lambda: self._on_loaded(config, devices, midi_devices, error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_loaded(
        self, config: StudioConfig | None, devices: list[dict], midi_devices: list[str], error: str | None,
    ) -> None:
        if not self.winfo_exists():
            return  # tab was switched away (and rebuilt/destroyed) before this load finished
        for child in self.content.winfo_children():
            child.destroy()
        self._instrument_rows = []
        if error or config is None:
            ttk.Label(
                self.content, text=error or "Could not load configuration.", foreground="#b00020",
            ).pack(anchor="w")
            return
        self.config_obj = config
        self.input_devices = [d for d in devices if d["max_input_channels"] > 0]
        self.midi_devices = midi_devices
        self._build()
        self._bind_mousewheel(self._canvas)

    # --- build ---

    def _build(self) -> None:
        ttk.Label(self.content, text="Studio Setup", font=("TkDefaultFont", 14, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12)
        )

        row = 1
        for attr, label in FIELDS:
            ttk.Label(self.content, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            var = tk.StringVar(value=getattr(self.config_obj, attr))
            show = "*" if attr == "inspiration_api_key" else ""
            entry = ttk.Entry(self.content, textvariable=var, width=42, show=show)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            self._vars[attr] = var
            row += 1

        self.content.columnconfigure(1, weight=1)

        row = self._build_vault_section(row)
        row = self._build_audio_inputs(row)
        row = self._build_instruments(row)

        # status_var/save_button themselves live in the fixed footer (see
        # _build_footer) — just enabling it here, now that there's an
        # actually-loaded config to save.
        self.save_button.state(["!disabled"])

    def _build_vault_section(self, row: int) -> int:
        ttk.Separator(self.content, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1

        ttk.Label(self.content, text="Vault", font=("TkDefaultFont", 11, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1

        for attr, label in VAULT_FIELDS:
            ttk.Label(self.content, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            var = tk.StringVar(value=getattr(self.config_obj, attr))
            self._vars[attr] = var
            if attr == "session_vault_path":
                path_row = ttk.Frame(self.content)
                path_row.grid(row=row, column=1, sticky="ew")
                path_row.columnconfigure(0, weight=1)
                ttk.Entry(path_row, textvariable=var).grid(row=0, column=0, sticky="ew")
                ttk.Button(path_row, text="Browse...", command=self._on_browse_local_vault).grid(
                    row=0, column=1, padx=(6, 0)
                )
            elif attr == "vault_server":
                server_row = ttk.Frame(self.content)
                server_row.grid(row=row, column=1, sticky="ew")
                server_row.columnconfigure(0, weight=1)
                ttk.Entry(server_row, textvariable=var).grid(row=0, column=0, sticky="ew")
                self.pair_button = ttk.Button(server_row, text="Pair...", command=self._on_pair_vault)
                self.pair_button.grid(row=0, column=1, padx=(6, 0))
                ttk.Button(server_row, text="Check", command=self._on_check_vault).grid(row=0, column=2, padx=(6, 0))
                row += 1
                self.vault_pair_var = tk.StringVar(
                    value="Paired." if self.config_obj.vault_server_token else
                    "Not paired — enter the vault server's address (e.g. tank2.lan) and click Pair."
                )
                ttk.Label(
                    self.content, textvariable=self.vault_pair_var, foreground="#666666", wraplength=440,
                    justify="left",
                ).grid(row=row, column=1, sticky="w")
            else:
                ttk.Entry(self.content, textvariable=var, width=42).grid(row=row, column=1, sticky="ew")
            row += 1

        ttk.Label(self.content, text="Vault storage").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        self.vault_mode_var = tk.StringVar(value=self._current_vault_mode_label())
        ttk.Combobox(
            self.content, textvariable=self.vault_mode_var, values=[label for _v, label in _VAULT_MODE_LABELS],
            state="readonly", width=16,
        ).grid(row=row, column=1, sticky="w", pady=4)
        row += 1
        ttk.Label(
            self.content,
            text="Where recorded sessions (the continuous audio/video, not the setlist itself) are stored. "
                 "\"Remote only\" pushes each session to the remote vault above and removes the local copy "
                 "once that's verified; \"Both\" pushes but keeps the local copy too.",
            foreground="#666666", wraplength=440, justify="left",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 10))
        row += 1

        return row

    # --- remote vault pairing ---
    #
    # Runs through the backend (see Backend.begin_vault_pairing), so on a
    # Remote connection it's the studio machine that pairs and keeps the
    # token — the one that actually uploads sessions.

    def _run_in_background(self, work, on_done) -> None:
        """work() on a worker thread; on_done(result, error) back on Tk."""
        def worker() -> None:
            try:
                result, error = work(), None
            except BackendError as e:
                result, error = None, str(e)
            self.after(0, lambda: self.winfo_exists() and on_done(result, error))
        threading.Thread(target=worker, daemon=True).start()

    def _on_pair_vault(self) -> None:
        backend = self.app_state.backend
        address = self._vars["vault_server"].get().strip()
        self.pair_button.state(["disabled"])
        self.vault_pair_var.set(f"Contacting {address or 'vault'}...")

        def started(req, error) -> None:
            if error:
                self.pair_button.state(["!disabled"])
                self.vault_pair_var.set(f"Pairing failed: {error}")
                return
            self._vars["vault_server"].set(req["url"])
            self.vault_pair_var.set(
                f"Open {req['url']} in a browser and approve pairing code {req['code']}. Waiting..."
            )
            self._poll_vault_pairing(req["url"], req["request_id"])

        self._run_in_background(lambda: backend.begin_vault_pairing(address), started)

    def _poll_vault_pairing(self, url: str, request_id: str) -> None:
        backend = self.app_state.backend

        def polled(result, error) -> None:
            if error:
                self.pair_button.state(["!disabled"])
                self.vault_pair_var.set(f"Pairing failed: {error}")
                return
            status = result["status"]
            if status == "pending":
                self.after(2000, lambda: self._poll_vault_pairing(url, request_id))
                return
            self.pair_button.state(["!disabled"])
            if status == "approved":
                # Already saved by the backend; mirror it here so this tab's
                # next Save doesn't write the old values back over it.
                self.config_obj.vault_server = result["url"]
                self.config_obj.vault_server_token = result["token"]
                self.vault_pair_var.set(f"Paired with {result['url']}.")
            else:
                self.vault_pair_var.set(f"Pairing {status}. Click Pair to try again.")

        self._run_in_background(lambda: backend.poll_vault_pairing(url, request_id), polled)

    def _on_check_vault(self) -> None:
        backend = self.app_state.backend
        self.vault_pair_var.set("Checking...")
        self._run_in_background(
            backend.check_vault_server,
            lambda result, error: self.vault_pair_var.set(error or result["message"]),
        )

    def _on_browse_local_vault(self) -> None:
        initial = self._vars["session_vault_path"].get().strip()
        chosen = filedialog.askdirectory(
            title="Choose Local Vault Folder", initialdir=initial or str(Path.home()), parent=self,
        )
        if chosen:
            self._vars["session_vault_path"].set(chosen)

    def _build_audio_inputs(self, row: int) -> int:
        """No inputs to name or assign any more: every input of the
        interface is listened to, and auto-detect recognizes each
        instrument by its sound, whichever input it's plugged into."""
        ttk.Separator(self.content, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1
        header = ttk.Frame(self.content)
        header.grid(row=row, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="Inputs", font=("TkDefaultFont", 11, "bold")).pack(side="left")
        ttk.Button(header, text="Reload Devices", command=self._on_reload_devices).pack(side="right")
        row += 1
        if not self.input_devices:
            build_audio_unavailable_notice(
                self.content, self._on_reload_devices,
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
            row += 1
        device = self.config_obj.recording_device
        text = (f"Recording from every input of {device} (the output device, chosen in Recording Devices). "
                if device else "No audio interface chosen yet: pick the output device in Recording Devices. ")
        text += ("Nothing to name or assign: plug an instrument or mic into any input, and takeloom "
                 "recognizes what's played from its sound. Two mics on drums or an acoustic guitar are "
                 "recorded in stereo; one mic, in mono.")
        ttk.Label(self.content, text=text, foreground="#666666", wraplength=760, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(4, 10))
        row += 1
        return row

    def _on_reload_devices(self) -> None:
        backend = self.app_state.backend

        def worker() -> None:
            try:
                devices = backend.list_audio_devices()
                midi_devices = backend.list_midi_devices()
                error = None
            except BackendError as e:
                devices, midi_devices, error = [], [], str(e)
            self.after(0, lambda: self._on_devices_reloaded(devices, midi_devices, error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_devices_reloaded(self, devices: list[dict], midi_devices: list[str], error: str | None) -> None:
        if not self.winfo_exists():
            return
        if error:
            messagebox.showerror("Reload failed", error)
            return
        self.input_devices = [d for d in devices if d["max_input_channels"] > 0]
        self.midi_devices = midi_devices
        for inst_row in self._instrument_rows:
            inst_row.set_input_choices(self._current_input_label_names(), self.midi_devices)
        self.status_var.set(
            f"Devices reloaded ({len(self.input_devices)} inputs, {len(self.midi_devices)} MIDI found)."
        )

    def _build_instruments(self, row: int) -> int:
        ttk.Separator(self.content, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1

        header = ttk.Frame(self.content)
        header.grid(row=row, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="Instruments", font=("TkDefaultFont", 11, "bold")).pack(side="left")
        row += 1

        if self._instruments_from_vault():
            return self._build_vault_instruments(row)

        input_label_names = self._current_input_label_names()
        # A MIDI-only rig is a perfectly good setup — a MIDI keyboard is
        # its own source and needs no InputLabel (see _InstrumentRow) —
        # so only block on having neither kind of input available.
        if not input_label_names and not self.midi_devices:
            ttk.Label(
                self.content,
                text="Add an input label above (or plug in a USB MIDI device and press Reload "
                     "Devices) before assigning instruments.",
                foreground="#666666",
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
            row += 1
            return row

        ttk.Label(
            self.content,
            text="Label is the instrument's type (e.g. \"electric-guitar\") — different instruments "
                 "sharing a label (a Stratocaster and a Telecaster, say) count as satisfying the same "
                 "song's need for a take, so recording one with either won't have the setlist offer "
                 "it again for the other. Tuning is the Record tab's tuner target notes, low to high "
                 "(e.g. \"E2 A2 D3 G3 B3 E4\" for standard guitar) — leave blank to use a sensible "
                 "default for the instrument's label. How it's recorded follows from its label: drums "
                 "and acoustic guitar through microphones (a second mic makes it stereo), guitars and "
                 "basses plugged straight in (DI), and a \"midi-keyboard\" from whichever USB MIDI "
                 "keyboard is plugged in — its sound synthesized from the keyboard's notes right inside "
                 "the recording engine. Which synth sound it plays (piano/organ) is picked live on the "
                 "Record page, not here — it's a change you'd make while playing, not while setting up. "
                 "What each of a keyboard's own knobs and faders does is built into takeloom for the "
                 "keyboards it supports.",
            foreground="#666666", wraplength=760, justify="left",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 6))
        row += 1

        self.table = ttk.Frame(self.content)
        self.table.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        row += 1

        headers = ["Full name", "Label", "Recorded with", "Musician", "Tuning", ""]
        for col, text in enumerate(headers):
            ttk.Label(self.table, text=text).grid(row=0, column=col, sticky="w", padx=(0, 6))

        for inst in self.config_obj.instruments:
            self._add_instrument_row(
                input_label_names, input_label=inst.input_label,
                full_name=inst.full_name, label=inst.label, musician=inst.musician,
                freq_min_hz=inst.freq_min_hz, freq_max_hz=inst.freq_max_hz, tuning=inst.tuning,
                midi_device=inst.midi_device, synth_voice=inst.synth_voice,
                instrument_volume=inst.instrument_volume,
            )
        if not self.config_obj.instruments:
            self._add_instrument_row(input_label_names)

        ttk.Button(
            self.content, text="+ Add Instrument",
            command=lambda: self._add_instrument_row(self._current_input_label_names()),
        ).grid(row=row, column=0, sticky="w", pady=(8, 10))
        row += 1
        return row

    def _instruments_from_vault(self) -> bool:
        """With a vault, the studio's instruments are set up on its
        Instruments page, for every node (backend._pull_vault_instruments):
        only listed here."""
        return bool(self.config_obj.vault_server.strip())

    def _build_vault_instruments(self, row: int) -> int:
        url = self.config_obj.vault_server.strip().rstrip("/") + "/instruments"
        ttk.Label(
            self.content,
            text="The studio's instruments are set up on the vault, for every recording node: add or change "
                 "them on its Instruments page. This machine gets the list as it starts and before it shows "
                 "its instrument buttons. Which input each is on follows from its type.",
            foreground="#666666", wraplength=760, justify="left",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 6))
        row += 1
        table = ttk.Frame(self.content)
        table.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        row += 1
        for col, text in enumerate(["Name", "Type", "Recorded with", "Musician", "Tuning"]):
            ttk.Label(table, text=text, foreground="#666666").grid(row=0, column=col, sticky="w", padx=(0, 14))
        for r, inst in enumerate(self.config_obj.instruments, start=1):
            how = f"MIDI: {inst.midi_device}" if inst.is_midi else (inst.input_label or "")
            cells = [inst.full_name, inst.label, how, inst.musician, format_tuning(inst.tuning) if inst.tuning else ""]
            for col, text in enumerate(cells):
                ttk.Label(table, text=text).grid(row=r, column=col, sticky="w", padx=(0, 14))
        if not self.config_obj.instruments:
            ttk.Label(table, text="None yet.", foreground="#666666").grid(row=1, column=0, sticky="w")
        buttons = ttk.Frame(self.content)
        buttons.grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 10))
        row += 1
        import webbrowser
        ttk.Button(buttons, text="Open the vault's Instruments page",
                   command=lambda: webbrowser.open(url)).pack(side="left")
        ttk.Button(buttons, text="Get them from the vault now", command=self._on_refresh_instruments).pack(
            side="left", padx=(6, 0))
        return row

    def _on_refresh_instruments(self) -> None:
        backend = self.app_state.backend

        def done(changed, error) -> None:
            if not self.winfo_exists():
                return
            if error:
                messagebox.showerror("Couldn't get the instruments", error)
            elif changed:
                self._load()
            else:
                self.status_var.set("The instruments are as the vault has them.")

        self._run_in_background(lambda: backend.refresh_instruments_from_vault(timeout=10.0), done)

    def _current_input_label_names(self) -> list[str]:
        return [_AUDIO_INPUT_CHOICE]

    def _add_instrument_row(
        self, input_label_names: list[str], input_label: str = "",
        full_name: str = "", label: str = "", musician: str = "",
        freq_min_hz: float = 0.0, freq_max_hz: float = 0.0, tuning: list[str] | None = None,
        midi_device: str = "", synth_voice: str = "", instrument_volume: int = 100,
    ) -> None:
        if self.table is None:
            return
        row_index = len(self._instrument_rows) + 1  # row 0 is the header
        row = _InstrumentRow(
            self.table, row_index, input_label_names, self.midi_devices, self._remove_instrument_row,
            input_label=input_label, full_name=full_name, label=label, musician=musician,
            freq_min_hz=freq_min_hz, freq_max_hz=freq_max_hz, tuning=tuning,
            midi_device=midi_device, synth_voice=synth_voice, instrument_volume=instrument_volume,
        )
        self._instrument_rows.append(row)
        self._bind_mousewheel(self._canvas)

    def _remove_instrument_row(self, row: _InstrumentRow) -> None:
        row.destroy()
        self._instrument_rows.remove(row)
        for idx, remaining in enumerate(self._instrument_rows, start=1):
            remaining.set_row(idx)

    # --- save ---

    def _current_vault_mode_label(self) -> str:
        for value, label in _VAULT_MODE_LABELS:
            if value == self.config_obj.session_vault_mode:
                return label
        return _VAULT_MODE_LABELS[0][1]  # "Local only" — the safe default for an unrecognized config value

    def _on_save(self) -> None:
        for attr, _label in FIELDS:
            setattr(self.config_obj, attr, self._vars[attr].get())
        from ..vault_client import normalize_vault_url
        new_vault_server = normalize_vault_url(self._vars["vault_server"].get())
        if new_vault_server != normalize_vault_url(self.config_obj.vault_server):
            # A token is only good for the server that issued it.
            self.config_obj.vault_server_token = ""
            self.vault_pair_var.set("Not paired with this address yet — click Pair.")
        self._vars["vault_server"].set(new_vault_server)
        for attr, _label in VAULT_FIELDS:
            setattr(self.config_obj, attr, self._vars[attr].get())
        for value, label in _VAULT_MODE_LABELS:
            if label == self.vault_mode_var.get():
                self.config_obj.session_vault_mode = value
                break
        from_vault = self._instruments_from_vault()
        if not from_vault:
            self.config_obj.instruments = [inst for row in self._instrument_rows if (inst := row.to_instrument())]

        errors = self.config_obj.validate()
        if errors:
            messagebox.showerror("Invalid configuration", "\n".join(errors))
            return

        backend = self.app_state.backend
        config = self.config_obj
        self.save_button.state(["disabled"])

        def worker() -> None:
            try:
                # video-ui's settings as they are now, not as this tab loaded them.
                from ..config import VIDEO_SETTINGS_FIELDS, copy_fields
                current = backend.get_config()
                copy_fields(config, current, VIDEO_SETTINGS_FIELDS)
                # The vault's web UI owns these now (pulled in by the backend's
                # _pull_vault_compressor_settings): as they are, not as loaded.
                config.compressor_settings = current.compressor_settings
                if from_vault:
                    config.instruments = current.instruments  # the vault's: as they are
                backend.save_config(config)
                error = None
            except BackendError as e:
                error = str(e)
            self.after(0, lambda: self._on_saved(error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_saved(self, error: str | None) -> None:
        if not self.winfo_exists():
            return
        self.save_button.state(["!disabled"])
        if error:
            messagebox.showerror("Save failed", error)
            return
        target = "local config"
        self.status_var.set(f"Saved to {target}")
