"""The start-up gate: while the configured audio device isn't connected
(turned off, or not plugged in, when takeloom was opened), the window is
nothing but a grey screen saying so, with a Retry button. Once Retry sees
it, the gate goes and the normal UI is built from scratch, with the device
there from the start: what closing and reopening the app used to be for
(a UI built without the device never fully recovered when it appeared).

Retry re-initializes PortAudio (LocalBackend.missing_audio_devices), the
only way a device that appeared after launch is seen. That's safe here:
nothing has an audio stream open until the UI is built.
"""

from __future__ import annotations

import threading
import tkinter as tk
from typing import Callable

from .. import portaudio_support
from ..backend import LocalBackend

_GREY = "#8a8a8a"
_CARD = "#ffffff"
_ERROR = "#b00020"
_MUTED = "#666666"


class AudioGate(tk.Frame):
    """Covers the whole window. `on_ready()` once the devices are seen;
    `on_skip()` for "Continue without it" (to change the device itself,
    in Recording Devices)."""

    def __init__(self, master: tk.Misc, backend: LocalBackend, missing: list[str],
                 on_ready: Callable[[], None], on_skip: Callable[[], None]) -> None:
        super().__init__(master, bg=_GREY)
        self._backend = backend
        self._on_ready = on_ready
        self._on_skip = on_skip
        self._checking = False

        card = tk.Frame(self, bg=_CARD, padx=36, pady=28, highlightthickness=1, highlightbackground="#6f6f6f")
        card.place(relx=0.5, rely=0.42, anchor="center")
        tk.Label(card, text="🎚", font=("TkDefaultFont", 40), bg=_CARD).pack()
        tk.Label(card, text="Audio device not connected", font=("TkDefaultFont", 20, "bold"),
                 bg=_CARD, fg=_ERROR).pack(pady=(4, 10))
        self._devices_var = tk.StringVar()
        tk.Label(card, textvariable=self._devices_var, font=("TkDefaultFont", 14, "bold"), bg=_CARD,
                 justify="center", wraplength=520).pack()
        self._hint_var = tk.StringVar()
        tk.Label(card, textvariable=self._hint_var, font=("TkDefaultFont", 12), bg=_CARD, fg=_MUTED,
                 justify="center", wraplength=520).pack(pady=(8, 18))
        # A plain tk.Button: ttk's Aqua buttons ignore size and colour.
        self._retry = tk.Button(card, text="Retry", font=("TkDefaultFont", 16, "bold"), width=12,
                                command=self._retry_clicked, cursor="hand2")
        self._retry.pack()
        self._status_var = tk.StringVar()
        tk.Label(card, textvariable=self._status_var, font=("TkDefaultFont", 11), bg=_CARD, fg=_MUTED,
                 wraplength=520).pack(pady=(10, 0))
        skip = tk.Label(card, text="Continue without it (to choose a different device in Recording Devices)",
                        font=("TkDefaultFont", 10, "underline"), bg=_CARD, fg=_MUTED, cursor="hand2")
        skip.pack(pady=(16, 0))
        skip.bind("<Button-1>", lambda _e: self._skip())
        self._show(missing)

        self.bind_all("<Return>", self._retry_key)

    def _show(self, missing: list[str]) -> None:
        self._devices_var.set("\n".join(missing))
        if portaudio_support.portaudio_missing():
            self._hint_var.set(portaudio_support.describe_problem())
        else:
            one = len(missing) == 1
            self._hint_var.set(f"Turn {'it' if one else 'them'} on, or plug {'it' if one else 'them'} in, "
                               "then press Retry.")

    def _retry_key(self, _event: object) -> None:
        if self.winfo_exists():
            self._retry_clicked()

    def _retry_clicked(self) -> None:
        if self._checking:
            return
        self._checking = True
        self._retry.configure(state="disabled", text="Looking…")
        self._status_var.set("")

        def worker() -> None:
            try:
                missing = self._backend.missing_audio_devices(rescan=True)
                error = None
            except Exception as e:  # noqa: BLE001 — shown, and Retry stays usable
                missing, error = None, f"{type(e).__name__}: {e}"
            try:
                self.after(0, lambda: self._checked(missing, error))
            except (tk.TclError, RuntimeError):
                pass  # window closed meanwhile

        threading.Thread(target=worker, daemon=True, name="audio-gate-retry").start()

    def _checked(self, missing: list[str] | None, error: str | None) -> None:
        if not self.winfo_exists():
            return
        self._checking = False
        self._retry.configure(state="normal", text="Retry")
        if error is not None:
            self._status_var.set(f"Couldn't check the audio devices: {error}")
            return
        if not missing:
            self._leave(self._on_ready)
            return
        self._show(missing)
        self._status_var.set("Still not seen. Check it's switched on and its USB cable is plugged in.")

    def _skip(self) -> None:
        if not self._checking:
            self._leave(self._on_skip)

    def _leave(self, then: Callable[[], None]) -> None:
        self.unbind_all("<Return>")
        self.destroy()
        then()


def gate_until_audio(root: tk.Misc, backend: LocalBackend, on_ready: Callable[[], None],
                     on_skip: Callable[[], None]) -> None:
    """Call `on_ready()` now if every configured audio device is connected
    (or none is configured yet); otherwise put up the gate until it is."""
    missing = backend.missing_audio_devices()
    if not missing:
        on_ready()
        return
    print(f"takeloom: audio device not connected: {', '.join(missing)}; waiting for Retry")
    AudioGate(root, backend, missing, on_ready, on_skip).pack(fill="both", expand=True)
