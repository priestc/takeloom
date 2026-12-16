"""Audio device name resolution."""

from __future__ import annotations

import re


def resolve_device(sd: object, device_name: str, kind: str) -> int | None:
    """Resolve a device name to its index. Returns None if not found."""
    if not device_name:
        return None
    devices = sd.query_devices()  # type: ignore[union-attr]
    for i, d in enumerate(devices):
        if d["name"] == device_name:
            return i
    # Partial match fallback
    for i, d in enumerate(devices):
        if device_name.lower() in d["name"].lower():
            return i
    # Saved with a Linux card number (" (hw:1,0)") that's since changed.
    stable = stable_device_name(device_name).lower()
    if stable != device_name.lower():
        for i, d in enumerate(devices):
            if stable in d["name"].lower():
                return i
    return None


# Interfaces whose last inputs are a loopback (the computer's own playback,
# the headphone mix, fed back in), not something plugged in: only the first
# so many are real. Substring of the device name, lowercase -> real inputs.
_REAL_INPUTS = (("scarlett 4i4", 4), ("scarlett 2i2", 2), ("scarlett solo", 2))


def physical_input_count(device_name: str, max_in: int) -> int:
    """How many of an interface's `max_in` inputs are real ones."""
    name = (device_name or "").lower()
    for key, count in _REAL_INPUTS:
        if key in name:
            return min(count, max_in)
    return max_in


def recording_inputs(sd: object, config) -> list:
    """Every real input of config's recording interface (config.InputLabel,
    "Input 1".."Input N"), or [] if it's not connected: what's listened to,
    since nothing says which input anything is plugged into."""
    from ..config import InputLabel, input_name
    device = config.recording_device
    index = resolve_device(sd, device, "input")
    if index is None:
        return []
    info = sd.query_devices(index, "input")  # type: ignore[union-attr]
    count = physical_input_count(info["name"], int(info["max_input_channels"]))
    return [InputLabel(input_name(ch), device, ch) for ch in range(1, count + 1)]


def match_device_rate_settings(sd: object) -> object | None:
    """extra_settings for any realtime stream on the studio's audio
    interface: on macOS, tell PortAudio to switch the device's own nominal
    sample rate to the stream's (config.sample_rate) instead of leaving
    the device wherever it happens to be and resampling.

    Without this, opening a 48 kHz stream on an interface that's sitting
    at 44.1 kHz (whatever the last app to touch it — a browser, Focusrite
    Control, an inspiration playback — left it at) puts a CoreAudio
    sample-rate converter on both the input and output side of the
    realtime callback. On a duplex stream that showed up as a periodic
    crackle every few seconds in a MIDI piano's live monitor, with no
    dropout ever reported. Returns None off macOS (no equivalent needed)."""
    import sys
    if sys.platform != "darwin":
        return None
    return sd.CoreAudioSettings(change_device_parameters=True)  # type: ignore[union-attr]


# PortAudio's virtual/routing devices (ALSA plugins, PipeWire/PulseAudio
# sinks and sources): never the interface recorded with. Lowercase; whole
# name, or (the second tuple) a prefix.
_VIRTUAL_NAMES = {"default", "sysdefault", "pipewire", "pulse", "dmix", "dsnoop", "front", "rear",
                  "center_lfe", "side", "hdmi", "spdif", "iec958", "jack", "default sink", "default source"}
_VIRTUAL_PREFIXES = ("surround", "alsa_output.", "alsa_input.", "upmix", "vdownmix", "speex", "lavrate",
                     "samplerate", "a52", "usbstream")
# Built into the computer, not plugged in: listed last, never picked by itself.
_BUILTIN_HINTS = ("hda intel", "built-in", "macbook", "mac mini", "imac", "realtek", "sof-", "hdmi",
                  "displayport", "airpods", "bluetooth", "teams", "zoom", "blackhole", "soundflower")

_ALSA_SUFFIX = re.compile(r"\s*\(hw:\d+,\d+\)$")


def stable_device_name(name: str) -> str:
    """`name` without Linux's " (hw:1,0)" card number, which changes with
    plug-in order: what's saved, so the same interface is still found
    (resolve_device's partial match) after a reboot or a replug."""
    return _ALSA_SUFFIX.sub("", name or "").strip()


def _is_virtual(name: str) -> bool:
    n = name.strip().lower()
    return n in _VIRTUAL_NAMES or n.startswith(_VIRTUAL_PREFIXES) or n.endswith(".monitor")


def is_builtin(name: str) -> bool:
    n = name.lower()
    return any(h in n for h in _BUILTIN_HINTS)


def audio_interfaces(devices: list[dict]) -> list[dict]:
    """The connected audio interfaces one could record with, from
    sd.query_devices(): real hardware with both inputs and outputs (the
    interface is recorded from and played back through), plugged-in ones
    first. Each {"name": stable name to save, "label": shown name,
    "inputs", "outputs", "builtin"}; each interface once."""
    found: dict[str, dict] = {}
    for d in devices:
        raw = d.get("name") or ""
        ins, outs = int(d.get("max_input_channels") or 0), int(d.get("max_output_channels") or 0)
        if not raw or ins < 1 or outs < 1 or _is_virtual(raw):
            continue
        name = stable_device_name(raw)
        if name in found:
            continue
        found[name] = {"name": name, "label": name, "inputs": physical_input_count(name, ins),
                       "outputs": outs, "builtin": is_builtin(name)}
    return sorted(found.values(), key=lambda i: i["builtin"])


def device_connected(devices: list[dict], name: str) -> bool:
    """Whether `name` (a saved device name) is among sd.query_devices():
    resolve_device's matching, plus the saved name having its own
    " (hw:N,M)" from before stable_device_name existed."""
    if not name:
        return False
    wanted = {name.lower(), stable_device_name(name).lower()}
    for d in devices:
        have = (d.get("name") or "").lower()
        if any(w == have or w in have for w in wanted):
            return True
    return False


# How each kind of instrument reaches the interface: plugged straight in
# (DI, an instrument input) or heard through microphones. Mic'd ones also
# record every other input beside it (audio/stereo_pair.py): a second mic
# makes the take stereo.
MIC_LABELS = ("drums", "acoustic-guitar")

# Which input a DI'd or a mic'd instrument is plugged into, by interface
# (substring of the name, lowercase -> (di input, mic input)). The Solo's
# mic (XLR) is input 1 and its instrument jack input 2; on the others both
# front inputs take either, and input 1 is where it goes.
_INPUT_FOR = (("scarlett solo", (2, 1)),)


def instrument_input(device_name: str, label: str) -> int:
    """The input (1-based) an instrument of `label` is recorded from on
    interface `device_name`: no setup, it's known from what it is."""
    mic = label in MIC_LABELS
    name = (device_name or "").lower()
    for key, (di, mic_input) in _INPUT_FOR:
        if key in name:
            return mic_input if mic else di
    return 1


def instrument_input_kind(label: str) -> str:
    return "mic" if label in MIC_LABELS else "di"
