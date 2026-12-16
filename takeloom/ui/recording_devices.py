"""Recording Devices screen: sample rate, buffer, audio interface, Stream
Deck. (Cameras are in video-ui's Settings tab: ui/camera_settings.py.)

Mirrors the fields configured by the `takeloom setup-recording-devices` CLI
command (input labels excepted — see studio_setup.py, grouped there with
instruments instead). Reads/writes whichever machine's config
`app_state.backend` currently points at, and queries that same machine's
audio devices.
"""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from ..backend import BackendError
from ..config import StudioConfig, VALID_BUFFER_SIZES, VALID_SAMPLE_RATES
from .app_state import AppState
from .audio_unavailable import build_audio_unavailable_notice


class RecordingDevicesFrame(ttk.Frame):
    """Form for sample rate, buffer, output device, and Stream Deck."""

    def __init__(self, master: tk.Misc, app_state: AppState) -> None:
        super().__init__(master)
        self.app_state = app_state
        self.config_obj: StudioConfig | None = None
        self.devices: list[dict] = []
        self.interface_names: list[str] = []
        self._streamdeck_choices: list[tuple[str, str]] = []

        ttk.Label(self, text="Loading...").pack(anchor="w")
        self._initial_load()

    # --- loading ---

    def _initial_load(self) -> None:
        backend = self.app_state.backend

        def worker() -> None:
            try:
                config = backend.get_config()
                devices = backend.list_audio_devices()
                streamdecks = backend.list_streamdecks()
                error = None
            except BackendError as e:
                config, devices, streamdecks, error = None, [], [], str(e)
            self.after(0, lambda: self._on_initial_loaded(config, devices, streamdecks, error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_initial_loaded(
        self, config: StudioConfig | None, devices: list[dict],
        streamdecks: list[tuple[str, str]], error: str | None,
    ) -> None:
        if not self.winfo_exists():
            return
        for child in self.winfo_children():
            child.destroy()
        if error or config is None:
            ttk.Label(self, text=error or "Could not load configuration.", foreground="#b00020").pack(anchor="w")
            return
        self.config_obj = config
        self._set_devices(devices, streamdecks)
        self._build()

    def _set_devices(self, devices: list[dict], streamdecks: list[tuple[str, str]]) -> None:
        self.devices = devices
        # The interfaces one could record with (audio/devices.py), plus the
        # configured one even if it's not connected right now, so it stays
        # selected instead of Save clearing it.
        from ..audio.devices import audio_interfaces, device_connected
        self.interface_names = [i["name"] for i in audio_interfaces(devices)]
        current = self.config_obj.recording_device if self.config_obj else ""
        if current and not any(device_connected([{"name": n}], current) for n in self.interface_names):
            self.interface_names.append(current)
        # A device that's configured but momentarily not detected (unplugged,
        # or racing another process for it — see streamdeck_controller.py's
        # _open_by_id) must still appear as a choice here, selected, using
        # its last-saved label. Otherwise the dropdown falls back to "None"
        # (recording_devices.py's "current display" lookups below) and
        # Save would then read that "None" back and permanently clear the
        # saved device_id/label, even though the user touched nothing.
        self._streamdeck_choices = [("", "None")] + self._with_configured_device(
            streamdecks, self.config_obj.streamdeck_id if self.config_obj else "",
            self.config_obj.streamdeck_label if self.config_obj else "",
        )

    @staticmethod
    def _with_configured_device(
        detected: list[tuple[str, str]], configured_id: str, configured_label: str,
    ) -> list[tuple[str, str]]:
        if not configured_id or any(dev_id == configured_id for dev_id, _ in detected):
            return list(detected)
        return list(detected) + [(configured_id, configured_label or configured_id)]

    def _build(self) -> None:
        row = 0
        self.reload_button = ttk.Button(self, text="Reload Devices", command=self._on_reload_devices)
        self.reload_button.grid(row=row, column=0, sticky="w", pady=(0, 10))
        row += 1

        if not self.devices:
            build_audio_unavailable_notice(
                self, self._on_reload_devices,
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 8))
            row += 1

        ttk.Label(self, text="Sample rate").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        self.sample_rate_var = tk.StringVar(value=str(self.config_obj.sample_rate))
        ttk.Combobox(
            self, textvariable=self.sample_rate_var,
            values=[str(r) for r in VALID_SAMPLE_RATES], state="readonly", width=10,
        ).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(self, text="Buffer size").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        self.buffer_size_var = tk.StringVar(value=str(self.config_obj.buffer_size))
        ttk.Combobox(
            self, textvariable=self.buffer_size_var,
            values=[str(b) for b in VALID_BUFFER_SIZES], state="readonly", width=10,
        ).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(self, text="Audio interface").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        current = self.config_obj.recording_device
        from ..audio.devices import device_connected
        shown = next((n for n in self.interface_names if current and device_connected([{"name": n}], current)),
                     current)
        self.output_device_var = tk.StringVar(value=shown)
        self.output_device_box = ttk.Combobox(self, textvariable=self.output_device_var, width=34)
        self.output_device_box.grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(self, text="Output channels").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        self.output_channels_var = tk.IntVar(value=self.config_obj.output_channels)
        ttk.Spinbox(self, from_=1, to=32, textvariable=self.output_channels_var, width=6).grid(
            row=row, column=1, sticky="w"
        )
        row += 1

        # The speaker/headphone split (config.speaker_split; audio/engine.py).
        self.speaker_split_var = tk.BooleanVar(value=self.config_obj.speaker_split)
        ttk.Checkbutton(
            self, text="Speakers play only the instrument (backing tracks only in headphones)",
            variable=self.speaker_split_var,
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(4, 0))
        row += 1
        ttk.Label(
            self, foreground="gray", wraplength=520, justify="left",
            text="Uses 4 outputs: Playback 1-2 to the speakers, Playback 3-4 to the headphones. On the "
                 "Scarlett 4i4, set Focusrite Control 2's Routing to Output 1-2 = Mix A and Headphones = "
                 "Mix B, with Playback 1-2 only in Mix A and Playback 3-4 only in Mix B.",
        ).grid(row=row, column=0, columnspan=2, sticky="w", padx=(22, 0))
        row += 1
        self.sync_clicks_var = tk.BooleanVar(value=self.config_obj.sync_clicks)
        ttk.Checkbutton(
            self, text="Sync clicks through the speakers when they're quiet (lines up phone video)",
            variable=self.sync_clicks_var,
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        row += 1

        ttk.Separator(self, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1
        row = self._build_latency_section(row)

        ttk.Separator(self, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1

        ttk.Label(self, text="Stream Deck", font=("TkDefaultFont", 11, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1

        ttk.Label(self, text="Stream Deck device").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        current_streamdeck_display = next(
            (display for dev_id, display in self._streamdeck_choices if dev_id == self.config_obj.streamdeck_id),
            "None",
        )
        self.streamdeck_var = tk.StringVar(value=current_streamdeck_display)
        self.streamdeck_box = ttk.Combobox(self, textvariable=self.streamdeck_var, state="readonly", width=34)
        self.streamdeck_box.grid(row=row, column=1, sticky="w")
        row += 1
        ttk.Label(
            self, text="Only connects to a Stream Deck if one is selected here.",
            foreground="#666666",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 4))
        row += 1

        self.columnconfigure(1, weight=1)

        self.status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status_var, foreground="#2a7d2a").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(12, 0)
        )
        row += 1

        button_row = ttk.Frame(self)
        button_row.grid(row=row, column=0, columnspan=2, sticky="e", pady=(12, 0))
        self.save_button = ttk.Button(button_row, text="Save", command=self._on_save)
        self.save_button.pack(side="right")

        self._refresh_device_choices()

    def _refresh_device_choices(self) -> None:
        """Push the current device lists into all dropdowns' choices."""
        self.output_device_box.configure(values=self.interface_names,
                                         state="readonly" if self.interface_names else "normal")

        streamdeck_display = [display for _dev_id, display in self._streamdeck_choices]
        self.streamdeck_box.configure(values=streamdeck_display)

    # --- reload devices ---

    def _on_reload_devices(self) -> None:
        """Re-query audio devices without discarding unsaved edits.

        Rebuilds the form from scratch on fresh widgets rather than
        reconfiguring the existing comboboxes' values in place — ttk's
        combobox can leave its dropdown listbox stale/blank when `values`
        is changed on a widget that's already been rendered or clicked.
        """
        self._apply_form_to_config()
        self.reload_button.state(["disabled"])
        backend = self.app_state.backend

        def worker() -> None:
            try:
                devices = backend.list_audio_devices()
                streamdecks = backend.list_streamdecks()
                error = None
            except BackendError as e:
                devices, streamdecks, error = [], [], str(e)
            self.after(0, lambda: self._on_reloaded(devices, streamdecks, error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_reloaded(
        self, devices: list[dict], streamdecks: list[tuple[str, str]], error: str | None,
    ) -> None:
        if not self.winfo_exists():
            return
        if error:
            messagebox.showerror("Reload failed", error)
            self.reload_button.state(["!disabled"])
            return
        self._set_devices(devices, streamdecks)
        for child in self.winfo_children():
            child.destroy()
        self._build()
        self.status_var.set(f"Devices reloaded ({len(self.devices)} found).")

    # --- latency (take_alignment.py, audio/latency_measure.py) ---

    def _build_latency_section(self, row: int) -> int:
        ttk.Label(self, text="Latency", font=("TkDefaultFont", 11, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w"
        )
        row += 1
        ttk.Label(
            self,
            text=("Every take is lined up with the backing by this machine's measured round trip, so "
                  "measure each input once per audio setup (it's kept per device, sample rate and "
                  "buffer — Save first if you changed those). Best: a cable from an output of the "
                  "interface into the input, with Direct Monitor off. Or the input's mic right by "
                  "the speakers, turned up. About 5 seconds of chirps."),
            wraplength=520, foreground="#666666", font=("TkDefaultFont", 9),
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))
        row += 1
        self._latency_box = ttk.Frame(self)
        self._latency_box.grid(row=row, column=0, columnspan=2, sticky="ew")
        row += 1
        self.latency_status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.latency_status_var, wraplength=520).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        row += 1
        self._latency_buttons: list[ttk.Button] = []
        self._refresh_latency()
        return row

    def _refresh_latency(self) -> None:
        backend = self.app_state.backend

        def worker() -> None:
            try:
                rows, error = backend.latency_status(), None
            except (BackendError, OSError) as e:
                rows, error = [], str(e)
            self.after(0, lambda: self._show_latency(rows, error))

        threading.Thread(target=worker, daemon=True).start()

    def _show_latency(self, rows: list[dict], error: str | None) -> None:
        if not self.winfo_exists() or not self._latency_box.winfo_exists():
            return
        for child in self._latency_box.winfo_children():
            child.destroy()
        self._latency_buttons = []
        if error:
            ttk.Label(self._latency_box, text=error, foreground="#b00020").grid(row=0, column=0, sticky="w")
            return
        if not rows:
            ttk.Label(self._latency_box, text="No inputs yet — add them in Studio Setup.").grid(
                row=0, column=0, sticky="w")
            return
        for i, r in enumerate(rows):
            m = r["measured"]
            if m:
                text = (f"{m['round_trip_ms']:.2f} ms  (measured {m.get('measured_at', '')}; "
                        f"the driver reports {m.get('reported_ms', 0):.1f} ms)")
                color = "#2a7d2a"
            else:
                text = "Not measured for this setup — takes use a fallback guess."
                color = "#b00020"
            ttk.Label(self._latency_box, text=f"{r['label']}  ({r['device']} input {r['channel']})").grid(
                row=i, column=0, sticky="w", padx=(0, 8), pady=2)
            ttk.Label(self._latency_box, text=text, foreground=color).grid(row=i, column=1, sticky="w", padx=(0, 8))
            button = ttk.Button(self._latency_box, text="Measure",
                                command=lambda label=r["label"]: self._on_measure_latency(label))
            button.grid(row=i, column=2, sticky="e")
            self._latency_buttons.append(button)

    def _on_measure_latency(self, label: str) -> None:
        backend = self.app_state.backend
        for b in self._latency_buttons:
            b.state(["disabled"])
        self.latency_status_var.set(f"Measuring through {label}… (chirps playing)")

        def worker() -> None:
            try:
                entry, error = backend.measure_latency(label), None
            except BackendError as e:
                entry, error = None, str(e)
            self.after(0, lambda: self._on_latency_measured(label, entry, error))

        threading.Thread(target=worker, daemon=True).start()

    def _on_latency_measured(self, label: str, entry: dict | None, error: str | None) -> None:
        if not self.winfo_exists():
            return
        if error:
            self.latency_status_var.set(f"{label}: {error}")
        else:
            self.latency_status_var.set(
                f"{label}: {entry['round_trip_ms']:.2f} ms round trip (consistent to {entry['spread_ms']:.2f} ms "
                f"across {entry['heard']} chirps). Takes recorded through it are lined up by this from now on.")
        self._refresh_latency()

    def _apply_form_to_config(self) -> None:
        """Copy current (possibly unsaved) form values back into config_obj,
        so a device reload or tab switch doesn't discard in-progress edits."""
        try:
            self.config_obj.sample_rate = int(self.sample_rate_var.get())
        except ValueError:
            pass
        try:
            self.config_obj.buffer_size = int(self.buffer_size_var.get())
        except ValueError:
            pass
        from ..audio.devices import device_connected, stable_device_name
        chosen = self.output_device_var.get().strip()
        if not device_connected([{"name": chosen}], self.config_obj.recording_device or "\0"):
            # A different interface: it's both recorded from and played through.
            self.config_obj.output_device = stable_device_name(chosen)
            self.config_obj.input_device = ""
        try:
            self.config_obj.output_channels = int(self.output_channels_var.get())
        except (ValueError, tk.TclError):
            pass
        self.config_obj.speaker_split = bool(self.speaker_split_var.get())
        self.config_obj.sync_clicks = bool(self.sync_clicks_var.get())

        streamdeck_display = self.streamdeck_var.get()
        streamdeck_id, streamdeck_label = next(
            ((dev_id, display) for dev_id, display in self._streamdeck_choices if display == streamdeck_display),
            (self.config_obj.streamdeck_id, self.config_obj.streamdeck_label),
        )
        self.config_obj.streamdeck_id = streamdeck_id
        self.config_obj.streamdeck_label = streamdeck_label

    def _on_save(self) -> None:
        try:
            int(self.sample_rate_var.get())
            int(self.buffer_size_var.get())
            int(self.output_channels_var.get())
        except (ValueError, tk.TclError):
            messagebox.showerror(
                "Invalid configuration",
                "Sample rate, buffer size, and output channels must be numbers.",
            )
            return

        self._apply_form_to_config()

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
                copy_fields(config, backend.get_config(), VIDEO_SETTINGS_FIELDS)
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
