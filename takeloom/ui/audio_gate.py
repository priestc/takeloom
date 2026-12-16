"""The start-up gate: the audio interface is chosen before the UI is built.

At launch, if the configured interface is connected, nothing shows: the UI
is built straight away. Otherwise the window is nothing but a grey screen
listing the audio interfaces that are connected, one click each to record
with it (backend.use_audio_interface: output and input, in one choice).
When no interface is configured yet and exactly one plugged-in interface is
connected, it's chosen without asking.

The list rescans by itself every few seconds, so an interface switched on
or plugged in while it's up appears (and the configured one, appearing,
lets the UI be built). Rescanning re-initializes PortAudio
(LocalBackend._rescan_audio_if_idle), the only way a device that appeared
after launch is seen: safe here, since nothing has an audio stream open
until the UI is built. The UI is built only once the device is there: one
built without it never fully recovered when it appeared.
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
_RESCAN_MS = 3000


class AudioGate(tk.Frame):
    """Covers the whole window. `on_ready()` once an interface is chosen
    (or the configured one is seen); `on_skip()` for "Continue without
    audio"."""

    def __init__(self, master: tk.Misc, backend: LocalBackend, configured: str, interfaces: list[dict],
                 on_ready: Callable[[], None], on_skip: Callable[[], None]) -> None:
        super().__init__(master, bg=_GREY)
        self._backend = backend
        self._configured = configured
        self._on_ready = on_ready
        self._on_skip = on_skip
        self._busy = False
        self._left = False
        self._shown: list[tuple[str, int, int]] | None = None

        card = tk.Frame(self, bg=_CARD, padx=36, pady=28, highlightthickness=1, highlightbackground="#6f6f6f")
        card.place(relx=0.5, rely=0.42, anchor="center")
        tk.Label(card, text="🎚", font=("TkDefaultFont", 40), bg=_CARD).pack()
        tk.Label(card, text="Choose the audio interface to record with", font=("TkDefaultFont", 20, "bold"),
                 bg=_CARD).pack(pady=(4, 6))
        if configured:
            tk.Label(card, text=f"{configured} isn't connected. Turn it on, or choose one that is:",
                     font=("TkDefaultFont", 12), bg=_CARD, fg=_ERROR, justify="center",
                     wraplength=560).pack(pady=(0, 10))
        self._list = tk.Frame(card, bg=_CARD)
        self._list.pack(fill="x", pady=(4, 8))
        self._status_var = tk.StringVar()
        tk.Label(card, textvariable=self._status_var, font=("TkDefaultFont", 11), bg=_CARD, fg=_MUTED,
                 justify="center", wraplength=560).pack(pady=(6, 0))
        skip = tk.Label(card, text="Continue without audio (choose later in Recording Devices)",
                        font=("TkDefaultFont", 10, "underline"), bg=_CARD, fg=_MUTED, cursor="hand2")
        skip.pack(pady=(16, 0))
        skip.bind("<Button-1>", lambda _e: self._skip())
        self._show(interfaces)
        self._timer = self.after(_RESCAN_MS, self._rescan)

    def _show(self, interfaces: list[dict]) -> None:
        key = [(i["name"], i["inputs"], i["outputs"]) for i in interfaces]
        if key == self._shown:
            return
        self._shown = key
        for child in self._list.winfo_children():
            child.destroy()
        if not interfaces:
            text = (portaudio_support.describe_problem() if portaudio_support.portaudio_missing()
                    else "No audio interface found. Plug one in or switch it on: it appears here by itself.")
            tk.Label(self._list, text=text, font=("TkDefaultFont", 13), bg=_CARD, fg=_ERROR,
                     justify="center", wraplength=560).pack(pady=6)
            return
        for i in interfaces:
            detail = f"{i['inputs']} in · {i['outputs']} out"
            if i["builtin"]:
                detail += " · built into this computer"
            # A plain tk.Button: ttk's Aqua buttons ignore size and colour.
            tk.Button(self._list, text=f"{i['label']}\n{detail}", font=("TkDefaultFont", 14),
                      justify="center", width=40, cursor="hand2", pady=6,
                      command=lambda name=i["name"]: self._choose(name)).pack(fill="x", pady=4)
        self._status_var.set("")

    def _rescan(self) -> None:
        if self._left or not self.winfo_exists():
            return
        if self._busy:
            self._timer = self.after(_RESCAN_MS, self._rescan)
            return
        self._busy = True

        def worker() -> None:
            try:
                missing = self._backend.missing_audio_devices(rescan=True) if self._configured else None
                interfaces, error = self._backend.list_audio_interfaces(), None
            except Exception as e:  # noqa: BLE001 — shown, and rescanning goes on
                missing, interfaces, error = None, [], f"{type(e).__name__}: {e}"
            self._post(lambda: self._rescanned(missing, interfaces, error))

        threading.Thread(target=worker, daemon=True, name="audio-gate-rescan").start()

    def _rescanned(self, missing: list[str] | None, interfaces: list[dict], error: str | None) -> None:
        if self._left or not self.winfo_exists():
            return
        self._busy = False
        if error is not None:
            self._status_var.set(f"Couldn't list the audio devices: {error}")
        elif missing == []:  # the configured interface came on
            self._leave(self._on_ready)
            return
        else:
            self._show(interfaces)
        self._timer = self.after(_RESCAN_MS, self._rescan)

    def _choose(self, name: str) -> None:
        if self._busy:
            self.after(100, lambda: self._choose(name))
            return
        self._busy = True
        self._status_var.set(f"Setting up {name}…")

        def worker() -> None:
            try:
                self._backend.use_audio_interface(name)
                error = None
            except Exception as e:  # noqa: BLE001 — shown; another can be chosen
                error = f"{type(e).__name__}: {e}"
            self._post(lambda: self._chosen(name, error))

        threading.Thread(target=worker, daemon=True, name="audio-gate-choose").start()

    def _chosen(self, name: str, error: str | None) -> None:
        if self._left or not self.winfo_exists():
            return
        self._busy = False
        if error is not None:
            self._status_var.set(f"Couldn't use {name}: {error}")
            return
        print(f"takeloom: recording with {name}")
        self._leave(self._on_ready)

    def _post(self, fn: Callable[[], None]) -> None:
        try:
            self.after(0, fn)
        except (tk.TclError, RuntimeError):
            pass  # window closed meanwhile

    def _skip(self) -> None:
        if not self._busy:
            self._leave(self._on_skip)

    def _leave(self, then: Callable[[], None]) -> None:
        self._left = True
        try:
            self.after_cancel(self._timer)
        except (tk.TclError, ValueError):
            pass
        self.destroy()
        then()


def gate_until_audio(root: tk.Misc, backend: LocalBackend, on_ready: Callable[[], None],
                     on_skip: Callable[[], None]) -> None:
    """Call `on_ready()` now if the configured audio interface is connected,
    or none is configured and exactly one plugged-in one is (then chosen);
    otherwise put up the list of connected interfaces to choose from."""
    configured = backend.get_config().recording_device
    if configured and not backend.missing_audio_devices():
        on_ready()
        return
    interfaces = backend.list_audio_interfaces()
    plugged_in = [i for i in interfaces if not i["builtin"]]
    if not configured and len(plugged_in) == 1:
        try:
            backend.use_audio_interface(plugged_in[0]["name"])
            print(f"takeloom: recording with {plugged_in[0]['name']} (the only audio interface connected)")
            on_ready()
            return
        except Exception as e:  # noqa: BLE001 — falls back to the list
            print(f"takeloom: couldn't set up {plugged_in[0]['name']}: {type(e).__name__}: {e}")
    if configured:
        print(f"takeloom: audio interface not connected: {configured}; asking which to use")
    AudioGate(root, backend, configured, interfaces, on_ready, on_skip).pack(fill="both", expand=True)
