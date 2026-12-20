"""On-screen Stream Deck emulator for the Record tab.

Draws the same buttons — icons, labels, colors — the physical Stream Deck
shows for the recording page (see streamdeck_controller.py: RECORDING_
BUTTONS/RECORDING_VOLUME_BUTTONS/RECORDING_IDLE_BUTTONS/instrument_buttons
and the *_visual() helpers), and drives clicks through the same key characters RecordingDeck
Driver.handle_key() expects, so an on-screen tile behaves exactly like
pressing the corresponding physical key — one set of layout/behavior
tables, two input devices.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from PIL import ImageTk

from ..streamdeck_controller import (
    RECORDING_BUTTONS,
    RECORDING_IDLE_BUTTONS,
    RECORDING_MONITOR_TOGGLE_KEY_INDEX,
    RECORDING_VOLUME_BUTTONS,
    button_visual,
    instrument_buttons,
    monitor_toggle_visual,
    recording_toggle_visual,
    render_button_image,
    sound_check_buttons,
    sound_check_key_faces,
    stop_session_button,
)
from ..config import MAX_INSTRUMENT_VOLUME_PERCENT
from .platform_style import scaled_px

# Rendered pixel size of each key image — outside ttk's styling system, so
# it needs its own Linux scaling (see platform_style.py) rather than
# picking up the ttk font/padding normalization automatically.
_KEY_SIZE = scaled_px(80)
# The physical deck's 11 px labels are tiny on screen: these are scaled
# with the key (shrunk to fit only if a label's too long for it).
_LABEL_PX = round(_KEY_SIZE * 0.2)
_COLS = 5
# Stop Session on the last key of a 15-key deck, as the real one has it on
# its own last key (stop_session_button), in every layout.
_STOP_BUTTON = stop_session_button(15)
_ALL_BUTTONS: list[tuple] = list(RECORDING_BUTTONS) + list(RECORDING_VOLUME_BUTTONS)
# Every key of a 15-key deck gets a widget: the instrument keys of the
# "choosing" layout can take any of them. _redraw() shows/hides them per
# key according to whichever layout is current.
_ALL_KEY_INDICES: set[int] = set(range(15))


_KNOB_SIZE = scaled_px(76)
# One knob step: a key press, a dial detent, one wheel notch, or this many
# pixels of dragging.
_DRAG_PX_PER_STEP = scaled_px(8)


class _VolumeKnob(tk.Frame):
    """A Stream Deck + dial on screen: turned with the mouse wheel, by
    dragging up/down, or by clicking its - / + halves; each step is the
    same key press a dial detent sends (`down_key`/`up_key`, through the
    emulator's on_key). Shows the level it's at (set_value), or "—" when
    there's nothing for it to turn (no session open, for the backing)."""

    def __init__(self, master: tk.Misc, title: str, color: str, full_scale: int,
                 on_step: Callable[[int], None]) -> None:
        super().__init__(master, bg="black")
        self._title = title
        self._color = color
        self._full_scale = full_scale
        self._on_step = on_step
        self._value: int | None = None
        self._drag_y: int | None = None
        self._canvas = tk.Canvas(self, width=round(_KNOB_SIZE * 2.4), height=_KNOB_SIZE + _LABEL_PX * 2 + scaled_px(8),
                                 bg="black", highlightthickness=0, cursor="sb_v_double_arrow")
        self._canvas.pack()
        c = self._canvas
        c.bind("<MouseWheel>", lambda e: self._on_step(1 if e.delta > 0 else -1))
        c.bind("<Button-4>", lambda e: self._on_step(1))
        c.bind("<Button-5>", lambda e: self._on_step(-1))
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def set_value(self, value: int | None) -> None:
        if value != self._value:
            self._value = value
            self._draw()

    def _press(self, event) -> None:
        self._drag_y = event.y
        self._dragged = False

    def _drag(self, event) -> None:
        if self._drag_y is None:
            return
        steps = int((self._drag_y - event.y) / _DRAG_PX_PER_STEP)
        if steps:
            self._dragged = True
            self._drag_y -= steps * _DRAG_PX_PER_STEP
            for _ in range(abs(steps)):
                self._on_step(1 if steps > 0 else -1)

    def _release(self, event) -> None:
        if self._drag_y is not None and not self._dragged:
            # A plain click: the left half turns it down, the right up.
            self._on_step(1 if event.x > float(self._canvas["width"]) / 2 else -1)
        self._drag_y = None

    def _draw(self) -> None:
        c = self._canvas
        c.delete("all")
        w = int(float(c["width"]))
        cx, top, r = w / 2, scaled_px(4), _KNOB_SIZE / 2
        box = (cx - r, top, cx + r, top + 2 * r)
        width = max(3, scaled_px(6))
        live = self._value is not None
        # A 270° track from 7:30 round to 4:30, filled to the level.
        c.create_arc(*box, start=225, extent=-270, style="arc", outline="#333", width=width)
        if live:
            frac = max(0.0, min(1.0, self._value / self._full_scale))
            if frac > 0:
                c.create_arc(*box, start=225, extent=-270 * frac, style="arc", outline=self._color, width=width)
        c.create_text(cx - r - scaled_px(10), top + r, text="−", fill="#888", font=("TkDefaultFont", _LABEL_PX, "bold"))
        c.create_text(cx + r + scaled_px(10), top + r, text="+", fill="#888", font=("TkDefaultFont", _LABEL_PX, "bold"))
        c.create_text(cx, top + r, text=f"{self._value}%" if live else "—", fill="white" if live else "#666",
                      font=("TkDefaultFont", round(_LABEL_PX * 0.85), "bold"))
        c.create_text(cx, top + 2 * r + scaled_px(4), text=self._title, anchor="n", fill="white" if live else "#666",
                      font=("TkDefaultFont", round(_LABEL_PX * 0.8)))


class StreamDeckEmulator(ttk.Frame):
    """Grid of on-screen keys mirroring the physical Stream Deck's
    recording-page layout. `on_key` is called with the same key characters
    RecordingDeckDriver.handle_key() expects — the Record tab wires it
    straight to that method (with "r"/"s" and the instrument keys special-
    cased to its own Start/choose/Unpause/Stop flow) so clicking a
    tile does exactly what pressing the real one would."""

    def __init__(self, master: tk.Misc, on_key: Callable[[str], None]) -> None:
        super().__init__(master)
        self._on_key = on_key
        self._phase = "idle"
        self._video_check_phase = "idle"
        self._identify_state = "idle"
        self._instruments: list[dict] = []
        # The sound check's last "sound_check_status" while one's active
        # before a session: its page (sound_check_buttons) replaces the idle
        # layouts, as on the real deck.
        self._sound_check: dict | None = None
        self._drawn: tuple | None = None
        self._monitoring_mode = "production"
        self._images: dict[int, ImageTk.PhotoImage] = {}
        self._buttons: dict[int, tk.Button] = {}

        for idx in sorted(_ALL_KEY_INDICES):
            row, col = divmod(idx, _COLS)
            # A given key index maps to a different key_char depending on
            # which layout it's currently drawn from — look it up fresh at
            # click time rather than baking one in, so one widget can serve
            # e.g. both "Re-identify" (idle-family) and "Next" (active).
            button = tk.Button(
                self, borderwidth=0, highlightthickness=0, relief="flat", cursor="hand2",
                command=lambda i=idx: self._on_key(self._key_char_for(i)),
            )
            button.grid(row=row, column=col, padx=scaled_px(3), pady=scaled_px(3))
            self._buttons[idx] = button

        # The Stream Deck +'s dials, the two that matter while playing: the
        # instrument's own level in the headphones, and the backing track's.
        knob_row = max(_ALL_KEY_INDICES) // _COLS + 1
        knobs = tk.Frame(self, bg="black")
        knobs.grid(row=knob_row, column=0, columnspan=_COLS, sticky="ew", pady=(scaled_px(4), 0))
        knobs.columnconfigure((0, 1), weight=1)
        self._instrument_knob = _VolumeKnob(knobs, "Instrument volume", "#00a05a", MAX_INSTRUMENT_VOLUME_PERCENT,
                                            lambda step: self._on_key("." if step > 0 else ","))
        self._backing_knob = _VolumeKnob(knobs, "Backing volume", "#0078c8", 150,
                                         lambda step: self._on_key("u" if step > 0 else "l"))
        self._instrument_knob.grid(row=0, column=0)
        self._backing_knob.grid(row=0, column=1)

        # A level alert (audio/level_watch.py), as the real deck's
        # touchscreen shows it: under the keys, for a few seconds.
        self._alert = tk.Label(self, text="", bg="#b00020", fg="white", font=("TkDefaultFont", _LABEL_PX, "bold"),
                               padx=scaled_px(8), pady=scaled_px(4))
        self._alert.grid(row=knob_row + 1, column=0, columnspan=_COLS, sticky="ew",
                         pady=(scaled_px(4), 0))
        self._alert.grid_remove()
        self._alert_job: str | None = None

        self._redraw()

    def show_alert(self, text: str, seconds: float = 8.0) -> None:
        self._alert.configure(text="⚠ " + text)
        self._alert.grid()
        if self._alert_job is not None:
            self.after_cancel(self._alert_job)
        self._alert_job = self.after(int(seconds * 1000), self._hide_alert)

    def _hide_alert(self) -> None:
        self._alert_job = None
        self._alert.grid_remove()

    def _key_char_for(self, idx: int) -> str:
        buttons = self._current_buttons()
        for btn in buttons:
            if btn[0] == idx:
                return btn[3]
        return ""

    def _current_buttons(self) -> list[tuple]:
        if self._phase != "idle":
            return [*_ALL_BUTTONS, _STOP_BUTTON]
        if self._sound_check is not None:
            return [*sound_check_buttons(self._sound_check), _STOP_BUTTON]
        if self._identify_state == "choosing":
            return [*instrument_buttons(self._instruments, 15), _STOP_BUTTON]
        return [*RECORDING_IDLE_BUTTONS, _STOP_BUTTON]

    def _set_face(self, idx: int, icon: str | None, label: str | None, color: tuple) -> None:
        photo = ImageTk.PhotoImage(render_button_image(icon, label, color, size=_KEY_SIZE, label_px=_LABEL_PX))
        self._images[idx] = photo  # keep a reference — Tk drops images with no live Python reference
        self._buttons[idx].configure(image=photo)

    def _redraw(self) -> None:
        buttons = self._current_buttons()
        used = {btn[0] for btn in buttons}
        for idx, button in self._buttons.items():
            if idx in used:
                button.grid()
            else:
                button.grid_remove()

        if self._phase == "idle":
            faces = sound_check_key_faces(self._sound_check) if self._sound_check is not None else {}
            for btn in buttons:
                idx, icon, label, _key, _active_state, color, _dim_color = btn
                if idx in faces:
                    icon, label, color = faces[idx]
                self._set_face(idx, icon, label, color)
            return

        icon, label, color = recording_toggle_visual(self._phase, self._video_check_phase)
        self._set_face(0, icon, label, color)
        for btn in buttons:
            idx = btn[0]
            if idx in (0, RECORDING_MONITOR_TOGGLE_KEY_INDEX):
                continue
            icon, label, color = button_visual(btn, self._phase)
            self._set_face(idx, icon, label, color)
        icon, label, color = monitor_toggle_visual(self._monitoring_mode)
        self._set_face(RECORDING_MONITOR_TOGGLE_KEY_INDEX, icon, label, color)

    def update_recording_page(
        self, phase: str, video_check_phase: str = "idle", identify_state: str = "idle",
        instruments: list[dict] | None = None, sound_check: dict | None = None,
    ) -> None:
        self._phase = phase
        self._video_check_phase = video_check_phase
        self._identify_state = identify_state
        self._instruments = list(instruments or [])
        self._sound_check = sound_check if (sound_check or {}).get("active") else None
        # Level reports come several times a second: redraw only when what
        # the keys show changes.
        drawn = (phase, video_check_phase, identify_state,
                 tuple((i.get("full_name"), i.get("label"), bool(i.get("is_midi"))) for i in self._instruments),
                 tuple(sorted(sound_check_key_faces(self._sound_check).items())) if self._sound_check else None,
                 self._monitoring_mode)
        if drawn == self._drawn:
            return
        self._drawn = drawn
        self._redraw()

    def update_volumes(self, levels: dict) -> None:
        """backend.get_volume_levels / a "volume_levels" event: what the
        knobs show (None: nothing for that knob to turn right now)."""
        self._instrument_knob.set_value(levels.get("instrument"))
        self._backing_knob.set_value(levels.get("backing"))

    def update_monitoring_mode(self, mode: str) -> None:
        self._monitoring_mode = mode
        self._drawn = None
        self._redraw()

    def set_key_enabled(self, idx: int, enabled: bool) -> None:
        """Guard the Record key (idx 0) against double-clicks while a start/
        unpause/stop request is in flight — mirrors the old ttk button's
        .state(["disabled"]) during that same window."""
        self._buttons[idx].configure(state=tk.NORMAL if enabled else tk.DISABLED)
