"""The sound check: while a session's instrument has been identified and
the performer's tuning up (the identify cycle's "ready" stage, alongside
the tuner), how its input level sits, and whether the audio interface's
gain should go up or down before Play is pressed.

What it goes by is the input's peaks over the last WINDOW_S of playing
(AudioEngine.level_history, the same block levels level_watch.py watches
during a session): the loudest notes are what a gain is set for. A long
window, so a few soft notes while tuning don't undo a loud strum just
before; the advice is to play your loudest part.

- clipping: anything at full scale in the last CLIP_HOLD_S;
- hot: peaks above HOT_PEAK_DB, little headroom left;
- ok: peaks between level_watch's LOW_PEAK_DB (below which a session's
  "Volume too low" cue would go off) and HOT_PEAK_DB;
- low, very low: under LOW_PEAK_DB, or under VERY_LOW_PEAK_DB.

Each comes with how much to turn the gain by: what brings the peaks to
TARGET_PEAK_DB. Where the gain is one the 4i4 controls (scarlett2_gain.py)
the device's own Auto Gain can set it instead (backend.py's start_auto_gain).
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable

import numpy as np

from .level_watch import LOW_PEAK_DB, PRESENT_DB

WINDOW_S = 15.0
MIN_PLAYED_S = 1.0          # of playing in the window before judging it
CLIP_HOLD_S = 4.0
HOT_PEAK_DB = -3.0
VERY_LOW_PEAK_DB = -30.0
TARGET_PEAK_DB = -10.0
POLL_S = 0.25

# state -> how bad: "ok" (green), "check" (amber), "bad" (red), "" (nothing to judge yet)
SEVERITY = {"listening": "", "ok": "ok", "low": "check", "hot": "check", "very_low": "bad", "clipping": "bad"}


def assess(peaks: np.ndarray, mean_squares: np.ndarray, block_s: float, clipping: bool) -> dict:
    """{"state", "peak_db", "change_db", "text"} for a window of blocks
    (level_history's). `change_db`: how far to turn the gain (+ up, - down),
    0 when it's fine; `text`: what to do, short enough for the Stream Deck."""
    present = mean_squares > 10 ** (PRESENT_DB / 10) if len(mean_squares) else np.zeros(0, dtype=bool)
    played = float(present.sum()) * block_s
    peak = float(peaks[present].max()) if played else 0.0
    peak_db = round(20 * math.log10(peak), 1) if peak > 0 else None
    if clipping:
        return {"state": "clipping", "peak_db": 0.0, "change_db": -6.0,
                "text": "Clipping: turn the gain down"}
    if played < MIN_PLAYED_S or peak_db is None:
        return {"state": "listening", "peak_db": peak_db, "change_db": 0.0,
                "text": "Play your loudest part"}
    change = round(TARGET_PEAK_DB - peak_db)
    if peak_db > HOT_PEAK_DB:
        return {"state": "hot", "peak_db": peak_db, "change_db": float(change),
                "text": f"Hot: turn the gain down ~{-change} dB"}
    if peak_db < VERY_LOW_PEAK_DB:
        return {"state": "very_low", "peak_db": peak_db, "change_db": float(change),
                "text": f"Too low: turn the gain up ~{change} dB"}
    if peak_db < LOW_PEAK_DB:
        return {"state": "low", "peak_db": peak_db, "change_db": float(change),
                "text": f"Low: turn the gain up ~{change} dB"}
    return {"state": "ok", "peak_db": peak_db, "change_db": 0.0, "text": "Gain is good"}


class SoundCheck:
    """Watches `engine` (an AudioEngine, the ambient monitor on the
    identified instrument's input) on its own thread until stop(), calling
    `report(assessment)` whenever what it would say changes (and at least
    once a second while there's something to show, so a meter moves).
    `restart()` forgets everything heard so far: after the gain changed."""

    def __init__(self, engine, report: Callable[[dict], None]) -> None:
        self.engine = engine
        self.report = report
        self.paused = False
        self._stop = threading.Event()
        self._block_s = max(1, engine.buffer_size) / engine.sample_rate
        self.restart()

    def restart(self) -> None:
        self._since = self.engine.level_blocks
        self._clipped = self.engine.clipped_samples
        self._clipped_at = -1e9
        self._last: tuple | None = None
        self._last_at = 0.0

    def start(self) -> None:
        threading.Thread(target=self._run, name="sound-check", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            if self.paused:
                continue
            try:
                self.check(time.monotonic())
            except Exception:  # noqa: BLE001 — never in the way of monitoring
                pass

    def check(self, now: float) -> dict:
        clipped = self.engine.clipped_samples
        if clipped > self._clipped:
            self._clipped = clipped
            self._clipped_at = now
        heard = self.engine.level_blocks - self._since
        seconds = min(WINDOW_S, heard * self._block_s)
        if seconds > 0:
            peaks, ms = self.engine.level_history(seconds)
        else:
            peaks, ms = np.zeros(0, dtype=np.float32), np.zeros(0, dtype=np.float32)
        result = assess(peaks, ms, self._block_s, now - self._clipped_at < CLIP_HOLD_S)
        key = (result["state"], result["change_db"], round(result["peak_db"] or -120.0))
        if key != self._last or (result["peak_db"] is not None and now - self._last_at >= 1.0):
            self._last, self._last_at = key, now
            if not self._stop.is_set():
                self.report(result)
        return result
