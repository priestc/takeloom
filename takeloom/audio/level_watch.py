"""Watching the instrument's input level while a session records, for a
gain set too high or too low: what the vault's levels.py finds afterwards
(a clipped take, a session recorded very quietly), said while it can
still be fixed by turning the audio interface's gain knob.

- Clipping: any input sample at full scale (AudioEngine.CLIP_LEVEL), at
  any time in the session, between songs too (that's when the gain gets
  set).
- Too low: a song has been playing for WINDOW_S, the instrument has been
  playing through it (its level above PRESENT_DB for at least
  PRESENT_FRACTION of the time), and in all that time its peaks never
  reached LOW_PEAK_DB. A properly set gain has the loudest notes well above
  it; the acoustic guitar sessions recorded with the gain left down
  peaked at -18 to -23 dBFS over whole songs.

Each is said in the headphones ("Clipping detected", "Volume too low":
data/cue_*.wav, mixed into the headphones only, never the recordings or
the stream) and shown on the Stream Deck (the "level_alert" event), no
more often than every CLIP_REPEAT_S / LOW_REPEAT_S. A synth (a MIDI
keyboard) isn't watched: its level isn't a gain knob's.
"""

from __future__ import annotations

import threading
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

POLL_S = 0.5
WINDOW_S = 30.0
LOW_PEAK_DB = -20.0
PRESENT_DB = -62.0
PRESENT_FRACTION = 0.3
CLIP_REPEAT_S = 20.0
LOW_REPEAT_S = 90.0

_DATA = Path(__file__).resolve().parent.parent / "data"
CUES = {"clipping": _DATA / "cue_clipping_detected.wav", "too_low": _DATA / "cue_volume_too_low.wav"}
MESSAGES = {
    "clipping": "Clipping detected: turn the gain down",
    "too_low": "Volume too low: turn the gain up",
}


def load_cue(path: Path, sample_rate: int) -> np.ndarray | None:
    """A 16-bit WAV as mono float32 at `sample_rate`."""
    try:
        with wave.open(str(path), "rb") as w:
            rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
    except (OSError, wave.Error, EOFError):
        return None
    if width != 2:
        return None
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    data = data.reshape(-1, channels).mean(axis=1)
    if rate != sample_rate and len(data):
        n = int(round(len(data) * sample_rate / rate))
        data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
    return data


def too_low(peaks: np.ndarray, mean_squares: np.ndarray) -> bool:
    """Whether a window of blocks (level_history's) was played, all of it
    with the peaks under LOW_PEAK_DB."""
    if not len(peaks):
        return False
    present = mean_squares > 10 ** (PRESENT_DB / 10)
    if present.mean() < PRESENT_FRACTION:
        return False  # not playing (much): nothing to judge
    return float(peaks.max()) < 10 ** (LOW_PEAK_DB / 20)


class LevelWatch:
    """Watches `engine` (an AudioEngine) on its own thread until stop().
    `playing()`: whether a song's playing now. `alert(kind, text)`: tell
    the performer (the Stream Deck, the UI); the cue's played here."""

    def __init__(self, engine, playing: Callable[[], bool], alert: Callable[[str, str], None]) -> None:
        self.engine = engine
        self.playing = playing
        self.alert = alert
        self._stop = threading.Event()
        self._cues = {kind: load_cue(path, engine.sample_rate) for kind, path in CUES.items()}
        self._said: dict[str, float] = {}
        self._clipped = engine.clipped_samples
        self._playing_since: float | None = None

    def start(self) -> None:
        if getattr(self.engine, "synth", None) is not None:
            return
        threading.Thread(target=self._run, name="level-watch", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.check(time.monotonic())
            except Exception:  # noqa: BLE001 — never in the way of recording
                pass

    def check(self, now: float) -> None:
        clipped = self.engine.clipped_samples
        if clipped > self._clipped:
            self._clipped = clipped
            self._say("clipping", now, CLIP_REPEAT_S)
        if self.playing():
            if self._playing_since is None:
                self._playing_since = now
            elif now - self._playing_since >= WINDOW_S:
                peaks, ms = self.engine.level_history(WINDOW_S)
                if too_low(peaks, ms):
                    self._say("too_low", now, LOW_REPEAT_S)
        else:
            self._playing_since = None

    def _say(self, kind: str, now: float, repeat_s: float) -> None:
        if now - self._said.get(kind, -1e9) < repeat_s:
            return
        self._said[kind] = now
        cue = self._cues.get(kind)
        if cue is not None:
            self.engine.play_cue(cue)
        self.alert(kind, MESSAGES[kind])
