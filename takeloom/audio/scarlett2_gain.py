"""The Scarlett 4i4 4th Gen's input gain and its own Auto Gain, for the
sound check (audio/sound_check.py, backend.py's start_auto_gain).

Inputs 1 and 2 (the mic/instrument inputs) have digitally controlled
preamps: their gain (0-69 dB) can be read and set over USB, and the
device can set it itself. With Auto Gain switched on for an input, it
listens to what's played for about ten seconds, sets the gain, switches
Auto Gain back off, and reports how that went. Inputs 3-4 are line inputs
with no gain control.

Same reverse-engineered protocol as scarlett2_direct_monitor.py (which
this reuses: the device connection, its handshake and its lock), from the
Linux kernel driver (sound/usb/mixer_scarlett2.c's
scarlett2_config_set_gen4_4i4, identical in firmware 2089 and 2417 for
everything used here). Every setting used is a "parameter buffer" item:
it takes effect at once and needs no saving to NVRAM.

Fails soft like that module: no pyusb/libusb, no 4i4, Focusrite Control 2
holding the device, firmware older than the driver knows, any protocol
error: None or an unsuccessful AutoGainResult, never raised.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .scarlett2_direct_monitor import DEVICE_LOCK, FOCUSRITE_DEVICE_NAME, _ProtocolError, _Scarlett2Device

MIN_FIRMWARE = 2089             # the oldest the kernel driver has a configuration for
GAIN_CHANNELS = (1, 2)          # the inputs with a preamp the device controls
MAX_GAIN_VALUE = 70             # the raw gain's range, 0..70 ...
MAX_GAIN_DB = 69.0              # ... over 0..69 dB (the driver's db_scale_gen4_gain)

_PARAM_BUF = 0x130
_AUTOGAIN_SWITCH = 0x13E        # one byte per input: 1 while Auto Gain runs
_AUTOGAIN_SWITCH_ACTIVATE = 10
_AUTOGAIN_STATUS = 0x140        # one byte per input: how the last run went
_INPUT_GAIN = 0x5E              # one byte per input

AUTO_GAIN_TIMEOUT_S = 30.0      # the device takes about ten seconds
_POLL_S = 0.25

# The device's raw Auto Gain status (scarlett2_autogain_status_gen4,
# without its "Running", which is the switch still being on): what it
# means, whether the gain it left is one to keep, and what to say (in
# full, and short enough for the Stream Deck's touchscreen).
_STATUS = {
    0: ("success", True, "Auto Gain set the gain", "Gain set"),
    1: ("success_wide_range", True,
        "Auto Gain set the gain; the playing varied a lot in level, so check the loudest parts don't clip",
        "Gain set (wide dynamics)"),
    2: ("min_gain", True,
        "Auto Gain turned the gain all the way down and it's still hot: turn the instrument's own volume down",
        "Still hot at 0 dB: instrument vol down"),
    3: ("too_little_playing", False,
        "Auto Gain didn't hear enough playing: try again, playing your loudest part the whole time",
        "Not enough playing: try again"),
    4: ("max_gain", False,
        "Too quiet even at full gain: check the cable, the instrument's own volume and the INST switch",
        "Too quiet at full gain: check cable"),
    5: ("clipped", False,
        "Auto Gain couldn't stop it clipping: turn the instrument's own volume down",
        "Clipping: instrument volume down"),
    6: ("cancelled", False, "Auto Gain was cancelled", "Auto Gain cancelled"),
}


@dataclass
class AutoGainResult:
    ok: bool
    status: str           # a _STATUS name, or "unavailable"/"busy"/"timed_out"
    message: str
    gain_db: float | None = None
    gain_before_db: float | None = None
    short: str = ""       # `message`, short enough for the Stream Deck; `message` itself if it is

    def __post_init__(self) -> None:
        self.short = self.short or self.message


def gain_db(raw: int) -> float:
    return round(min(MAX_GAIN_VALUE, max(0, raw)) * MAX_GAIN_DB / MAX_GAIN_VALUE, 1)


def has_gain_control(device_name: str, channel: int) -> bool:
    """Whether input `channel` of the audio device called `device_name`
    (as an InputLabel names it) is one whose gain this module can read and
    set: a 4i4 4th Gen's input 1 or 2."""
    return FOCUSRITE_DEVICE_NAME.lower() in (device_name or "").lower() and channel in GAIN_CHANNELS


def _open():
    import usb.core
    import usb.util
    return _Scarlett2Device(usb.core, usb.util)


def _check_firmware(version: int) -> None:
    if version < MIN_FIRMWARE:
        raise _ProtocolError(f"firmware {version} is older than {MIN_FIRMWARE}: update it in Focusrite Control 2")


def read_gain(channel: int) -> float | None:
    """Input `channel`'s gain now, in dB, or None if it can't be read."""
    if channel not in GAIN_CHANNELS or not DEVICE_LOCK.acquire(timeout=2.0):
        return None
    try:
        with _open() as dev:
            _check_firmware(dev.init())
            return gain_db(dev.get_data(_INPUT_GAIN, len(GAIN_CHANNELS))[channel - 1])
    except Exception:  # noqa: BLE001 — fails soft, see module docstring
        return None
    finally:
        DEVICE_LOCK.release()


def run_auto_gain(channel: int, cancel: threading.Event,
                  progress: Callable[[float], None] | None = None) -> AutoGainResult:
    """Run the device's Auto Gain on input `channel` and wait for it to
    finish (about ten seconds, while the performer plays). `progress(s)`
    is called every poll with the seconds so far; setting `cancel` stops
    the run (the device keeps the gain it had). Holds the device the whole
    time, so a direct-monitor change meanwhile fails soft instead."""
    if channel not in GAIN_CHANNELS:
        return AutoGainResult(False, "unavailable", f"Input {channel} has no gain control: only inputs 1 and 2 do",
                              short="No gain control on this input")
    try:
        import usb.core  # noqa: F401
    except Exception:  # noqa: BLE001
        return AutoGainResult(False, "unavailable", "Can't reach the 4i4: pyusb isn't installed",
                              short="Can't reach the 4i4")
    if not DEVICE_LOCK.acquire(timeout=5.0):
        return AutoGainResult(False, "busy", "The 4i4 is busy: try again in a moment")
    index = channel - 1
    try:
        with _open() as dev:
            _check_firmware(dev.init())
            before = gain_db(dev.get_data(_INPUT_GAIN, len(GAIN_CHANNELS))[index])
            dev.set_param(_PARAM_BUF, _AUTOGAIN_SWITCH_ACTIVATE, index, 1)
            started = time.monotonic()
            while True:
                time.sleep(_POLL_S)
                elapsed = time.monotonic() - started
                if cancel.is_set() or elapsed > AUTO_GAIN_TIMEOUT_S:
                    dev.set_param(_PARAM_BUF, _AUTOGAIN_SWITCH_ACTIVATE, index, 0)
                    now = gain_db(dev.get_data(_INPUT_GAIN, len(GAIN_CHANNELS))[index])
                    if cancel.is_set():
                        return AutoGainResult(False, "cancelled", _STATUS[6][2], now, before, _STATUS[6][3])
                    return AutoGainResult(False, "timed_out", "Auto Gain didn't finish: try again", now, before)
                if progress is not None:
                    progress(elapsed)
                if not dev.get_data(_AUTOGAIN_SWITCH, len(GAIN_CHANNELS))[index]:
                    break  # finished: the device switches it back off itself
            raw_status = dev.get_data(_AUTOGAIN_STATUS, len(GAIN_CHANNELS))[index]
            after = gain_db(dev.get_data(_INPUT_GAIN, len(GAIN_CHANNELS))[index])
        name, ok, message, short = _STATUS.get(
            raw_status, ("unknown", False, f"Auto Gain ended with status {raw_status}", ""))
        if name.startswith("success"):
            message += f": {before:.0f} → {after:.0f} dB" if after != before else f" (stayed at {after:.0f} dB)"
            # The Stream Deck's font has no arrow.
            short += f": {before:.0f} to {after:.0f} dB" if after != before else f" (stayed at {after:.0f} dB)"
        return AutoGainResult(ok, name, message, after, before, short)
    except Exception as e:  # noqa: BLE001 — fails soft, see module docstring
        busy = "access" in str(e).lower() or "busy" in str(e).lower()
        return AutoGainResult(False, "unavailable",
                              "Can't reach the 4i4" + (": is Focusrite Control 2 open? Quit it" if busy else f" ({e})"),
                              short="Can't reach the 4i4" + (": quit Focusrite Control" if busy else ""))
    finally:
        DEVICE_LOCK.release()
