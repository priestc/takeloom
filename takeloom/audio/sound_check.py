"""The sound check: run before every session on an instrument the audio
interface's gain matters for (everything but a MIDI keyboard, whose level
is a synth's), on its monitoring stream, to catch what would otherwise
spoil the recording — and only found out afterwards, by the vault's
levels.py. A session doesn't open until it passes (backend.py's
start_recording).

A run has two stages:

1. Quiet (QUIET_S): nothing played, to hear the background: hum, hiss,
   the room — its level the quiet end (NOISE_PERCENTILE) of what's heard,
   as the vault measures it. Anything played (a block over QUIET_LOUD_DB,
   or QUIET_JUMP_DB over the background so far) starts it over, for up to
   QUIET_GIVE_UP_S: a constant noise that loud is the noise.
2. Play (PLAY_S from the first note, at most PLAY_TIMEOUT_S with none):
   the loudest part of what's about to be recorded, which is what a gain
   is set for. Said live: the level, and which way to turn the gain and
   by how much. Clipping ends it at once; so does its time running out,
   whatever was heard by then.

Then each check gets its verdict:

- gain: the play stage's peak between MIN_PEAK_DB and HOT_PEAK_DB, and
  nothing at full scale; with how far to turn the gain (to TARGET_PEAK_DB)
  when it isn't. MIN_PEAK_DB is well over level_watch's LOW_PEAK_DB (a
  session's "Volume too low" cue: 30 s of playing never reaching it): the
  loudest part played here is louder than most of a song, and a sound
  check passed right at that line had the cue going off all through the
  session (and the guitar too quiet to hear in the headphones). Hearing too little playing at all fails it too: the
  wrong input, an unplugged cable, the gain all the way down.
- noise: the playing's level at least MIN_SNR_DB over the quiet stage's
  (the vault's bar for a noisy session).
- usual: the peak within UNUSUAL_DB of how this instrument usually peaks
  (the vault's measurements of its past sessions, VaultClient.
  usual_levels): a knob or mic moved since. Skipped, not failed, when
  there's nothing to compare with.
- second mic, for an instrument heard through mics with other inputs
  recorded beside it (audio/stereo_pair.py): whether one of them hears
  the same performance (stereo_pair.pairing, the test the session's
  stereo merge uses), so it's known beforehand whether the takes will be
  stereo; and if one does, its own gain checked like the main one's. No
  second mic isn't a failure: the takes are mono.

It passes when no check failed. Whatever failed says what to do about it,
and the run is done again (restart) once it's fixed.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable

import numpy as np

from .engine import CLIP_LEVEL
from .level_watch import LOW_PEAK_DB, PRESENT_DB

QUIET_S = 3.0
QUIET_LOUD_DB = -40.0        # a block this loud (RMS) while quiet: someone played
QUIET_JUMP_DB = 20.0         # or this far over the background so far
NOISE_PERCENTILE = 10
QUIET_GIVE_UP_S = 10.0
PLAY_S = 12.0                # from the first note
MIN_PLAYED_S = 2.0           # of it actually sounding, or nothing was heard
PAIR_MIN_ACTIVE_S = 4.0      # of playing, to tell a second mic (stereo_pair.pairing)
PLAY_TIMEOUT_S = 60.0
PLAYING_OVER_NOISE_DB = 10.0
DROWNING_NOISE_DB = -45.0     # a background this loud can hide the playing itself
WINDOW_S = 8.0               # the live advice goes by the last this-many seconds
HOT_PEAK_DB = -3.0
MIN_PEAK_DB = LOW_PEAK_DB + 6.0      # -14 dBFS
VERY_LOW_PEAK_DB = -30.0
TARGET_PEAK_DB = -10.0
MIN_SNR_DB = 25.0
UNUSUAL_DB = 10.0
POLL_S = 0.25

# A check's state -> how bad: what the front ends colour it by.
SEVERITY = {"pending": "", "pass": "ok", "info": "ok", "skipped": "", "fail": "bad"}

NOISE_ADVICE = ("A steady hum is usually a ground loop (everything on one power strip, a DI's ground lift) "
                "or a single-coil pickup near a screen or power supply; hiss usually means the gain is low "
                "and something after it turned up. Then run the sound check again.")


def _db(power: float) -> float:
    return 10 * math.log10(max(power, 1e-12))


def _peak_db(peak: float) -> float | None:
    return round(20 * math.log10(peak), 1) if peak > 0 else None


def gain_advice(peak_db: float | None, clipped: bool) -> tuple[str, float, str]:
    """(state "ok"/"clipping"/"hot"/"low"/"very_low"/"silent", how far to
    turn the gain (+ up, - down), what to do) for a peak."""
    if clipped:
        return "clipping", -6.0, "Clipping: turn the gain down"
    if peak_db is None:
        return "silent", 0.0, "Nothing heard: is it plugged in, and the gain up?"
    change = float(round(TARGET_PEAK_DB - peak_db))
    if peak_db > HOT_PEAK_DB:
        return "hot", change, f"Too hot: turn the gain down ~{-change:.0f} dB"
    if peak_db < VERY_LOW_PEAK_DB:
        return "very_low", change, f"Far too low: turn the gain up ~{change:.0f} dB"
    if peak_db < MIN_PEAK_DB:
        return "low", change, f"Too low: turn the gain up ~{change:.0f} dB"
    return "ok", 0.0, "Gain is good"


def check(id_: str, title: str, state: str, detail: str = "", advice: str = "") -> dict:
    return {"id": id_, "title": title, "state": state, "severity": SEVERITY[state], "detail": detail, "advice": advice}


class SoundCheck:
    """Runs on `engine` (the instrument's monitoring stream) on its own
    thread until stop(), calling `report(status)` as it goes: {"stage":
    "quiet"|"play"|"done", "passed": None until done, "text" (what to do
    now), "severity", "peak_db", "change_db", "progress" (0..1 through the
    stage), "checks": [check()...]}. `own`: the instrument's 0-based input
    channel; `sides`: [(0-based channel, its input label)] recorded beside
    it; `usual`: asked once, on this thread, for VaultClient.usual_levels'
    answer (or None)."""

    def __init__(self, engine, own: int, input_label: str, sides: list[tuple[int, str]],
                 instrument: str, usual: Callable[[], dict | None], report: Callable[[dict], None]) -> None:
        self.engine = engine
        self.own = own
        self.input_label = input_label
        self.sides = list(sides)
        self.instrument = instrument
        self._usual_fn = usual
        self._usual: dict | None = None
        self._usual_asked = False
        self.report = report
        self.paused = False
        self.channel = own + 1  # 1-based, for the 4i4's Auto Gain
        self._chans = [own] + [ch for ch, _label in self.sides]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._started = False
        self.status: dict = {}
        self._reset()

    # --- capture (the audio callback's thread: cheap, never blocks) ---

    def _sink(self, indata, frames, _time_info, _status) -> None:
        if self.paused:
            return
        n = indata.shape[1]
        cols = [ch if ch < n else None for ch in self._chans]
        peaks, powers, clips = [], [], []
        for ch in cols:
            if ch is None:
                peaks.append(0.0)
                powers.append(0.0)
                clips.append(0)
                continue
            x = indata[:, ch]
            a = np.abs(x)
            peaks.append(float(a.max()) if frames else 0.0)
            powers.append(float(np.dot(x, x)) / max(1, frames))
            clips.append(int(np.count_nonzero(a >= CLIP_LEVEL)))
        self._blocks.append((frames, peaks, powers, clips))

    # --- control ---

    def restart(self) -> None:
        """A fresh run, from the quiet stage (after a gain change, say)."""
        self._reset()
        if self._started and not self._stop.is_set():
            # Its last run's end took the tap off.
            self.engine.remove_input_sink(self._sink)
            self.engine.add_input_sink(self._sink)
        self._emit(self._initial_status())

    def _initial_status(self) -> dict:
        return {"stage": "quiet", "passed": None, "text": "Stay quiet: listening to the background",
                "severity": "", "peak_db": None, "change_db": 0.0, "progress": 0.0,
                "checks": self._pending_checks()}

    def _reset(self) -> None:
        with self._lock:
            self._blocks: list = []
            self._stage = "quiet"
            self._noise_db: float | None = None
            self._quiet_started = time.monotonic()
            self._play_started = time.monotonic()
            self._last_key = None
            self._last_at = 0.0
            self.status = self._initial_status()

    def start(self) -> None:
        """Start listening; its first report comes from its own thread."""
        self._started = True
        self.engine.add_input_sink(self._sink)
        threading.Thread(target=self._run, name="sound-check", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.engine.remove_input_sink(self._sink)

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def passed(self) -> bool:
        return self.status.get("passed") is True

    def _emit(self, status: dict) -> None:
        self.status = status
        if not self._stop.is_set():
            self.report(status)

    def _pending_checks(self) -> list[dict]:
        checks = [check("gain", "Gain", "pending"), check("noise", "Background noise", "pending"),
                  check("usual", f"Usual {self.instrument} level", "pending")]
        if self.sides:
            checks.append(check("second_mic", "Second mic", "pending"))
        return checks

    # --- analysis (its own thread) ---

    def _run(self) -> None:
        self._emit(self.status)
        if not self._usual_asked:
            self._usual_asked = True
            try:
                self._usual = self._usual_fn()
            except Exception:  # noqa: BLE001 — only a comparison; skipped without it
                self._usual = None
        while not self._stop.wait(POLL_S):
            if self.paused:
                continue
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — never in the way of monitoring
                print(f"takeloom: sound check: {type(e).__name__}: {e}")

    def _arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        blocks = list(self._blocks)
        if not blocks:
            empty = np.zeros((0, len(self._chans)))
            return np.zeros(0), empty, empty, empty
        frames = np.array([b[0] for b in blocks], dtype=np.float64)
        return (frames, np.array([b[1] for b in blocks]), np.array([b[2] for b in blocks]),
                np.array([b[3] for b in blocks]))

    def tick(self) -> None:
        with self._lock:
            if self._stage == "quiet":
                self._tick_quiet()
            elif self._stage == "play":
                self._tick_play()

    def _tick_quiet(self) -> None:
        sr = self.engine.sample_rate
        frames, peaks, powers, _clips = self._arrays()
        heard = frames.sum() / sr
        given_up = time.monotonic() - self._quiet_started >= QUIET_GIVE_UP_S
        own = powers[:, 0] if len(powers) else np.zeros(0)
        background = float(np.percentile(own, NOISE_PERCENTILE)) if len(own) else 0.0
        loudest = float(own.max()) if len(own) else 0.0
        played = (loudest > 10 ** (QUIET_LOUD_DB / 10)
                  or (loudest > 10 ** (PRESENT_DB / 10) and loudest > background * 10 ** (QUIET_JUMP_DB / 10)))
        if played and not given_up:
            self._blocks = []
            self._emit({**self.status, "text": "Too loud: stay quiet for a few seconds", "severity": "check",
                        "progress": 0.0})
            return
        if heard < QUIET_S:
            self._emit_throttled({**self.status, "progress": round(heard / QUIET_S, 2)})
            return
        self._noise_db = round(_db(background), 1)
        self._stage = "play"
        self._blocks = []
        self._play_started = time.monotonic()
        self._emit({**self.status, "stage": "play", "text": "Play your loudest part", "severity": "",
                    "progress": 0.0, "noise_db": self._noise_db})

    def _playing(self, powers: np.ndarray) -> np.ndarray:
        floor = max(PRESENT_DB, (self._noise_db if self._noise_db is not None else -120.0) + PLAYING_OVER_NOISE_DB)
        return powers[:, 0] > 10 ** (floor / 10)

    def _tick_play(self) -> None:
        sr = self.engine.sample_rate
        frames, peaks, powers, clips = self._arrays()
        present = self._playing(powers) if len(frames) else np.zeros(0, dtype=bool)
        played = float(frames[present].sum()) / sr if len(frames) else 0.0
        # Audio since the first note: drums' (anything's) gaps count too.
        span = float(frames[int(np.argmax(present)):].sum()) / sr if present.any() else 0.0
        clipped = bool(len(clips) and clips[:, 0].sum() > 0)
        timed_out = time.monotonic() - self._play_started >= PLAY_TIMEOUT_S
        if clipped or span >= PLAY_S or timed_out:
            self._finish(frames, peaks, powers, clips, present, played)
            return
        # Live: the last WINDOW_S of it.
        recent = np.cumsum(frames[::-1])[::-1] <= WINDOW_S * sr if len(frames) else np.zeros(0, dtype=bool)
        window = present & recent
        peak_db = _peak_db(float(peaks[window, 0].max())) if window.any() else None
        if peak_db is None:
            state, change, text = "listening", 0.0, "Play your loudest part"
        else:
            state, change, text = gain_advice(peak_db, False)
            if state == "ok":
                text = "Good: keep playing"
        severity = "" if state == "listening" else ("ok" if state == "ok" else
                                                    "bad" if state in ("very_low", "clipping") else "check")
        self._emit_throttled({**self.status, "stage": "play", "text": text, "severity": severity,
                              "peak_db": peak_db, "change_db": change, "progress": round(min(1.0, span / PLAY_S), 2)})

    def _emit_throttled(self, status: dict) -> None:
        key = (status.get("stage"), status.get("text"), status.get("progress"), status.get("peak_db"))
        now = time.monotonic()
        if key != self._last_key and (now - self._last_at >= 0.2 or status.get("text") != self.status.get("text")):
            self._last_key, self._last_at = key, now
            self._emit(status)

    def _finish(self, frames, peaks, powers, clips, present, played) -> None:
        self._stage = "done"
        self.engine.remove_input_sink(self._sink)
        own_clipped = bool(clips[:, 0].sum() > 0)
        peak_db = _peak_db(float(peaks[present, 0].max())) if present.any() else None
        if own_clipped:
            peak_db = 0.0
        checks = []

        # Gain.
        drowned = (played < MIN_PLAYED_S and not own_clipped and self._noise_db is not None
                   and self._noise_db > DROWNING_NOISE_DB)
        if drowned:
            gain = check("gain", "Gain", "skipped", "The background is too loud to hear the playing over.")
            state, change = "silent", 0.0
        elif played < MIN_PLAYED_S and not own_clipped:
            heard = f"only {played:.0f} s of playing" if played >= 1 else "almost no playing"
            gain = check("gain", "Gain", "fail", f"Heard {heard} on {self.input_label}.",
                         f"Is the instrument plugged into {self.input_label}, and its gain up? Then run it again, "
                         "playing all the way through.")
            state, change = "silent", 0.0
        else:
            state, change, text = gain_advice(peak_db, own_clipped)
            if state == "ok":
                gain = check("gain", "Gain", "pass", f"Peaks at {peak_db:.0f} dBFS.")
            else:
                gain = check("gain", "Gain", "fail",
                             "It hit full scale." if own_clipped else f"Peaks at {peak_db:.0f} dBFS.",
                             f"{text}, then run it again.")
        checks.append(gain)
        heard_enough = played >= MIN_PLAYED_S

        # Noise.
        if drowned:
            checks.append(check("noise", "Background noise", "fail",
                                f"The background alone is at {self._noise_db:.0f} dBFS.", NOISE_ADVICE))
        elif self._noise_db is None or not heard_enough:
            checks.append(check("noise", "Background noise", "skipped", "Not enough playing heard to compare."))
        else:
            level = _db(float(powers[present, 0].mean()))
            snr = level - self._noise_db
            if snr >= MIN_SNR_DB:
                checks.append(check("noise", "Background noise", "pass", f"{snr:.0f} dB under the playing."))
            else:
                checks.append(check("noise", "Background noise", "fail",
                                    f"Only {snr:.0f} dB under the playing (at least {MIN_SNR_DB:.0f} wanted).",
                                    NOISE_ADVICE))

        # Usual level.
        usual = (self._usual or {}).get("usual_peak_db")
        title = f"Usual {self.instrument} level"
        if self._usual is None:
            checks.append(check("usual", title, "skipped", "The vault couldn't be asked."))
        elif usual is None:
            checks.append(check("usual", title, "skipped",
                                f"Not enough {self.instrument} sessions on the vault yet to know its usual."))
        elif gain["state"] != "pass":
            checks.append(check("usual", title, "skipped", "Fix the gain first."))
        elif abs(peak_db - usual) >= UNUSUAL_DB:
            quieter = peak_db < usual
            checks.append(check("usual", title, "fail",
                                f"{abs(peak_db - usual):.0f} dB {'quieter' if quieter else 'louder'} than it usually "
                                f"peaks ({usual:.0f} dBFS).",
                                f"Was the gain knob or the mic moved? Turn the gain {'up' if quieter else 'down'} "
                                f"~{abs(peak_db - usual):.0f} dB to match, then run it again."))
        else:
            checks.append(check("usual", title, "pass", f"Within {abs(peak_db - usual):.0f} dB of its usual "
                                                        f"({usual:.0f} dBFS)."))

        # Second mic.
        if self.sides:
            if own_clipped or not heard_enough:
                checks.append(check("second_mic", "Second mic", "skipped", "Not enough playing heard to tell."))
            else:
                checks.append(self._second_mic(frames, peaks, powers, clips, present))

        passed = not any(c["state"] == "fail" for c in checks)
        failing = [c for c in checks if c["state"] == "fail"]
        text = ("Sound check passed: ready to record" if passed
                else f"Sound check failed: {', '.join(c['title'].lower() for c in failing)}")
        self._emit({**self.status, "stage": "done", "passed": passed, "text": text,
                    "severity": "ok" if passed else "bad", "peak_db": peak_db, "change_db": change,
                    "progress": 1.0, "checks": checks, "noise_db": self._noise_db})

    def _second_mic(self, frames, peaks, powers, clips, present) -> dict:
        from .stereo_pair import FRAME_S, pairing
        sr = self.engine.sample_rate
        block_s = float(frames.mean()) / sr if len(frames) else FRAME_S
        group = max(1, int(round(FRAME_S / block_s)))
        usable = len(frames) // group * group

        def envelope(col: int) -> np.ndarray:
            p = powers[:usable, col].reshape(-1, group).mean(axis=1)
            return 10 * np.log10(np.maximum(p, 1e-12))

        main = envelope(0)
        best = None
        for i, (_ch, label) in enumerate(self.sides, start=1):
            result = pairing(main, envelope(i), PAIR_MIN_ACTIVE_S)
            if result["paired"] and (best is None or result["correlation"] > best[2]["correlation"]):
                best = (i, label, result)
        if best is None:
            return check("second_mic", "Second mic", "info", "No other input hears it: the takes will be mono.")
        i, label, result = best
        side_clipped = bool(clips[:, i].sum() > 0)
        side_peak = _peak_db(float(peaks[present, i].max())) if present.any() else None
        state, _change, text = gain_advice(0.0 if side_clipped else side_peak, side_clipped)
        heard = f"{label} hears it too (correlation {result['correlation']:.2f}): the takes will be stereo."
        if state != "ok":
            return check("second_mic", "Second mic", "fail",
                         heard + (" It hit full scale." if side_clipped else f" It peaks at {side_peak:.0f} dBFS."),
                         f"{label}: {text[0].lower() + text[1:]}, then run it again.")
        return check("second_mic", "Second mic", "pass", heard + f" Peaks at {side_peak:.0f} dBFS.")
