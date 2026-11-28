"""Measure a recording node's real round-trip audio latency: the delay
between the backing track leaving the output and a sound made in time with
it arriving on the session recording.

It's measured through AudioEngine itself, exactly the way a take is
recorded: the test signal plays from the mixer, the input is captured by
the session recorder, and the start is stamped with mark_playback_start —
the same point a take is cut from (processing/splicer.py). So the number
it gives is precisely what has to be added to a take's start to line it up
with the backing, including every driver/converter/USB delay PortAudio's
own reported latency leaves out.

The signal is a train of short chirps (each correlates to a single sharp
peak); each is found in the recording by cross-correlation, to a fraction
of a sample. They have to agree with each other, so a bad measurement
(nothing heard, a noisy room) is reported as one instead of being saved.
Best through a cable from an output into the input; through the air (the
input's mic near the speakers) it works too, adding about 1 ms per 34 cm.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np

CHIRPS = 6
CHIRP_SECONDS = 0.06
SPACING_SECONDS = 0.6          # > the largest latency searched for
LEAD_SECONDS = 0.3
MAX_LATENCY_SECONDS = 0.45
MIN_CORRELATION = 0.25         # normalized; a cable gives ~0.9+
MAX_SPREAD_MS = 1.0
MIN_GOOD = 4


class LatencyMeasureError(Exception):
    pass


@dataclass
class LatencyResult:
    round_trip_frames: int
    round_trip_ms: float
    spread_ms: float               # max - min across the chirps that were heard
    heard: int                     # how many of the CHIRPS were found
    correlation: float             # median normalized correlation (how clearly)
    reported_frames: tuple[int, int]  # PortAudio's (input, output) estimate, for comparison


def _chirp(sample_rate: int) -> np.ndarray:
    n = int(CHIRP_SECONDS * sample_rate)
    t = np.arange(n) / sample_rate
    f0, f1 = 300.0, 6000.0
    k = np.log(f1 / f0)
    phase = 2 * np.pi * f0 * CHIRP_SECONDS / k * (np.exp(t / CHIRP_SECONDS * k) - 1)
    window = np.hanning(n)
    return (np.sin(phase) * window).astype(np.float32)


def test_signal(sample_rate: int) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(signal, chirp, where each chirp starts in signal)."""
    chirp = _chirp(sample_rate)
    lead = int(LEAD_SECONDS * sample_rate)
    spacing = int(SPACING_SECONDS * sample_rate)
    starts = [lead + i * spacing for i in range(CHIRPS)]
    signal = np.zeros(starts[-1] + spacing, dtype=np.float32)
    for s in starts:
        signal[s:s + len(chirp)] += 0.5 * chirp
    return signal, chirp, starts


def find_delays(recording: np.ndarray, start_frame: int, chirp: np.ndarray, starts: list[int],
                sample_rate: int) -> list[tuple[float, float]]:
    """For each chirp: (delay in frames, fractional; normalized correlation)
    of its best match in `recording` after `start_frame + its start`."""
    max_delay = int(MAX_LATENCY_SECONDS * sample_rate)
    n = len(chirp)
    energy = float(np.sqrt(np.sum(chirp.astype(np.float64) ** 2)))
    out = []
    for s in starts:
        a = start_frame + s
        seg = recording[a:a + max_delay + n].astype(np.float64)
        if len(seg) < n + 1:
            out.append((float("nan"), 0.0))
            continue
        size = 1 << int(np.ceil(np.log2(len(seg) + n)))
        corr = np.fft.irfft(np.fft.rfft(seg, size) * np.conj(np.fft.rfft(chirp.astype(np.float64), size)), size)
        corr = corr[:len(seg) - n + 1]
        mag = np.abs(corr)
        i = int(np.argmax(mag))
        # Normalize by the energy of the matched window: 1.0 = a perfect copy.
        window_energy = float(np.sqrt(np.sum(seg[i:i + n] ** 2)))
        coef = float(mag[i] / (energy * window_energy)) if window_energy > 0 else 0.0
        frac = 0.0
        if 0 < i < len(mag) - 1:
            y0, y1, y2 = mag[i - 1], mag[i], mag[i + 1]
            denom = y0 - 2 * y1 + y2
            if denom != 0:
                frac = float(0.5 * (y0 - y2) / denom)
        out.append((i + frac, coef))
    return out


def summarize(delays: list[tuple[float, float]], sample_rate: int, input_name: str) -> tuple[float, float, int, float]:
    """(median delay frames, spread ms, heard, median correlation), or
    raises LatencyMeasureError saying what was wrong."""
    good = [(d, c) for d, c in delays if c >= MIN_CORRELATION and d == d]
    if len(good) < MIN_GOOD:
        best = max((c for _, c in delays), default=0.0)
        raise LatencyMeasureError(
            f"Couldn't clearly hear the test signal on {input_name} ({len(good)} of {len(delays)} chirps found, "
            f"best match {best:.2f}). Connect a cable from an output of the interface into this input "
            "(best), or put this input's mic right by the speakers and turn them up, then try again."
        )
    values = sorted(d for d, _ in good)
    # Drop at most one outlier on each end before judging the spread.
    core = values[1:-1] if len(values) >= 5 else values
    spread_ms = (core[-1] - core[0]) / sample_rate * 1000.0
    if spread_ms > MAX_SPREAD_MS:
        raise LatencyMeasureError(
            f"The test chirps came back at inconsistent delays (spread {spread_ms:.1f} ms) on {input_name} — "
            "probably echoes or noise. Use a cable from an output into this input, or move the mic closer to "
            "the speakers, and try again."
        )
    median = float(np.median(core))
    corr = float(np.median([c for _, c in good]))
    return median, spread_ms, len(good), corr


def measure_round_trip(engine_kwargs: dict, input_name: str, should_stop=None) -> LatencyResult:
    """Open an AudioEngine with `engine_kwargs` (the same device/stream
    settings a session would use; monitoring is forced off so a cable
    loop can't feed back), play the test signal, and measure. Raises
    LatencyMeasureError (or the engine's own errors opening the device)."""
    import soundfile as sf

    from .engine import AudioEngine

    sample_rate = int(engine_kwargs.get("sample_rate", 48000))
    signal, chirp, starts = test_signal(sample_rate)
    work = Path(tempfile.mkdtemp(prefix="takeloom_latency_measure_"))
    signal_wav = work / "signal.wav"
    capture = work / "capture.flac"
    sf.write(str(signal_wav), signal, sample_rate)
    engine = AudioEngine(**{**engine_kwargs, "monitor_instrument": False})
    try:
        engine.mixer.add_source("latency-test", signal_wav)
        engine.start()
        engine.start_session_recording(capture)
        time.sleep(0.4)  # let the stream settle before timing anything
        marker = SimpleNamespace(frame=None)
        engine.mark_playback_start(marker)
        engine.mixer.reset()
        engine.mixer.set_playing(True)
        deadline = time.monotonic() + len(signal) / sample_rate + 3.0
        while not engine.mixer.is_finished and time.monotonic() < deadline:
            if should_stop is not None and should_stop():
                raise LatencyMeasureError("Stopped.")
            time.sleep(0.05)
        time.sleep(MAX_LATENCY_SECONDS + 0.1)  # the last chirp's way back
        reported = engine.reported_latency_frames
        engine.stop()
        if marker.frame is None:
            raise LatencyMeasureError("The test signal never started playing (the audio stream didn't run).")
        recording, _sr = sf.read(str(capture), dtype="float32", always_2d=True)
        delays = find_delays(recording[:, 0], marker.frame, chirp, starts, sample_rate)
        median, spread, heard, corr = summarize(delays, sample_rate, input_name)
    finally:
        engine.stop()
        for f in (signal_wav, capture):
            f.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass
    frames = int(round(median))
    return LatencyResult(
        round_trip_frames=frames, round_trip_ms=round(median / sample_rate * 1000.0, 2),
        spread_ms=round(spread, 2), heard=heard, correlation=round(corr, 2), reported_frames=reported,
    )
