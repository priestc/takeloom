"""Each instrument label's compressor settings (compressor_settings.json,
{label: {"enabled", "threshold_db", "ratio", "attack_ms", "release_ms",
"makeup_gain_db"}}), set on the Completed Takes page and the vault's to
own: takeloom no longer has its own controls for them. A recording node
pulls them (GET /api/compressor-settings) when a session opens and on a
sync, for what it plays live and back (its StudioConfig.compressor_settings);
a recorded take stays raw on disk either way. The Completed Takes mixer
plays them in the browser (a Web Audio compressor, close to this one), and
an exported mix is put through apply() here.

Keyed by label, not by a particular instrument, as takes are filed: two
instruments sharing a label share one set. A label never set is off.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path

import numpy as np

from .store import _atomic_write

COMPRESSOR_FILE = "compressor_settings.json"

# takeloom/config.py's INSTRUMENT_LABELS (keep in step).
LABELS = ["acoustic-guitar", "electric-guitar", "electric-bass", "electric-bass-fretless", "drums", "midi-keyboard"]

# takeloom/audio/filters.py's CompressorSettings defaults (keep in step).
DEFAULTS = {"enabled": False, "threshold_db": -24.0, "ratio": 4.0, "attack_ms": 10.0,
            "release_ms": 150.0, "makeup_gain_db": 0.0}
# Each value's allowed range, as the page's controls offer it.
LIMITS = {"threshold_db": (-60.0, 0.0), "ratio": (1.0, 20.0), "attack_ms": (0.0, 1000.0),
          "release_ms": (0.0, 1000.0), "makeup_gain_db": (0.0, 24.0)}

# takeloom/audio/filters.py's COMPRESSOR_PRESETS (keep in step).
PRESETS = {
    "Acoustic Guitar": {"threshold_db": -20.0, "ratio": 3.0, "attack_ms": 15.0, "release_ms": 150.0, "makeup_gain_db": 3.0},
    "Electric Guitar": {"threshold_db": -18.0, "ratio": 3.0, "attack_ms": 5.0, "release_ms": 100.0, "makeup_gain_db": 2.0},
    "Bass Guitar": {"threshold_db": -22.0, "ratio": 5.0, "attack_ms": 20.0, "release_ms": 200.0, "makeup_gain_db": 4.0},
    "Drums": {"threshold_db": -16.0, "ratio": 4.0, "attack_ms": 8.0, "release_ms": 120.0, "makeup_gain_db": 3.0},
    "Piano": {"threshold_db": -20.0, "ratio": 2.5, "attack_ms": 20.0, "release_ms": 250.0, "makeup_gain_db": 2.0},
}


class CompressorError(ValueError):
    pass


def clean(settings: dict) -> dict:
    """`settings` as stored: every field, each a number in range (or the
    enabled bool). Raises CompressorError on a value that isn't one."""
    if not isinstance(settings, dict):
        raise CompressorError("Compressor settings must be an object.")
    out = dict(DEFAULTS)
    out["enabled"] = bool(settings.get("enabled", out["enabled"]))
    for key, (lo, hi) in LIMITS.items():
        value = settings.get(key, out[key])
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise CompressorError(f"{key} must be a number, not {value!r}.") from None
        if not math.isfinite(value) or not lo <= value <= hi:
            raise CompressorError(f"{key} must be between {lo:g} and {hi:g} (got {value:g}).")
        out[key] = value
    return out


class CompressorStore:
    def __init__(self, root: Path) -> None:
        self.path = root / COMPRESSOR_FILE
        self._lock = threading.Lock()

    def _read(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def configured(self) -> bool:
        """Whether anything's been set here yet (by the page, or seeded by a node)."""
        return self._read() is not None

    def all(self) -> dict[str, dict]:
        """Every label's settings — LABELS, then any other label set here."""
        stored = self._read() or {}
        out = {}
        for label in LABELS + sorted(set(stored) - set(LABELS)):
            try:
                out[label] = clean(stored.get(label) or {})
            except CompressorError:
                out[label] = dict(DEFAULTS)
        return out

    def for_label(self, label: str) -> dict:
        return self.all().get(label, dict(DEFAULTS))

    def set(self, label: str, settings: dict) -> dict:
        if not label or not isinstance(label, str):
            raise CompressorError("Missing the instrument label.")
        settings = clean(settings)
        with self._lock:
            stored = self._read() or {}
            stored[label] = settings
            _atomic_write(self.path, json.dumps(dict(sorted(stored.items())), indent=2).encode())
        return settings

    def seed(self, settings: dict) -> bool:
        """A node's own settings from before the vault owned them, taken
        only if nothing's been set here yet. Whether they were."""
        if not isinstance(settings, dict):
            raise CompressorError("'settings' must be an object.")
        cleaned = {}
        for label, s in settings.items():
            try:
                cleaned[str(label)] = clean(s)
            except CompressorError:
                continue
        with self._lock:
            if self._read() is not None:
                return False
            _atomic_write(self.path, json.dumps(dict(sorted(cleaned.items())), indent=2).encode())
        return True


def _coeff(time_ms: float, sample_rate: int) -> float:
    return 0.0 if time_ms <= 0 else math.exp(-1.0 / (sample_rate * (time_ms / 1000.0)))


def _process(mono: np.ndarray, sample_rate: int, s: dict) -> np.ndarray:
    """takeloom/audio/filters.py's Compressor.process (keep in step): a
    feed-forward compressor with a one-pole attack/release envelope."""
    attack, release = _coeff(s["attack_ms"], sample_rate), _coeff(s["release_ms"], sample_rate)
    threshold, slope = s["threshold_db"], 1.0 - 1.0 / max(s["ratio"], 1.0)
    levels = (20.0 * np.log10(np.maximum(np.abs(mono.astype(np.float64)), 1e-9))).tolist()
    gains = [0.0] * len(levels)
    env = -120.0
    for i, level in enumerate(levels):
        c = attack if level > env else release
        env = c * env + (1.0 - c) * level
        if env > threshold:
            gains[i] = (threshold - env) * slope
    makeup = 10.0 ** (s["makeup_gain_db"] / 20.0)
    out = mono * (np.power(10.0, np.asarray(gains) / 20.0) * makeup).astype(mono.dtype)
    return np.clip(out, -1.0, 1.0)


def apply(data: np.ndarray, sample_rate: int, settings: dict) -> np.ndarray:
    """`data` (frames, channels) through the compressor, each channel on
    its own (as takeloom's apply_compressor) — a mono take decoded to two
    identical channels is worked out once. Unchanged if it's off."""
    if not settings.get("enabled"):
        return data
    out = np.empty_like(data)
    first = _process(data[:, 0], sample_rate, settings)
    out[:, 0] = first
    for ch in range(1, data.shape[1]):
        out[:, ch] = first if np.array_equal(data[:, ch], data[:, 0]) else _process(data[:, ch], sample_rate, settings)
    return out
