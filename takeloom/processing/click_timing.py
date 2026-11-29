"""Measurement only: does a session's input stay in time with its output?

The sync clicks (audio/sync_click.py) play through the speakers whenever
they've been quiet a while, each logged at the session frame its output
block began — the same reference a take is cut from and the round trip is
measured against (audio/latency_measure.py). Wherever the mic can hear the
speakers, each click lands in session.flac after the round trip plus the
speaker-to-mic air path. Both are fixed for a session, so every click
should come back at the same delay; a jump between two clicks means the
input shifted against the output in between — what an audio dropout can do
(AudioEngine's session_glitches), which would leave every take after it out
of time.

This only measures and reports (session_log.json's "click_timing", and the
processing summary): whether such shifts happen at all on this hardware
decides whether repairing them automatically is worth building. Nothing
recorded is changed.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..audio.latency_measure import find_delays
from ..audio.sync_click import F0, F1, render

MAX_DELAY_SECONDS = 0.5   # round trip + air; far beyond either
MIN_CORRELATION = 0.3     # heard clearly enough to time
JUMP_MS = 0.5             # a change between consecutive clicks bigger than this is a shift


def _band(x: np.ndarray, sample_rate: int) -> np.ndarray:
    """`x` with everything outside the click's band removed: a kick, a bass,
    room rumble add energy that only dilutes how clearly it matches."""
    spectrum = np.fft.rfft(x.astype(np.float64))
    freqs = np.fft.rfftfreq(len(x), 1.0 / sample_rate)
    spectrum[(freqs < F0 * 0.8) | (freqs > F1 * 1.1)] = 0
    return np.fft.irfft(spectrum, len(x)).astype(np.float32)


def measure_click_timing(session_flac: Path, click_frames: list[int], sample_rate: int,
                         glitch_frames: list[int], latency_frames: int | None) -> dict | None:
    """The session's click timing (see the module docstring), or None if
    it played no clicks or session.flac can't be read."""
    import soundfile as sf

    if not click_frames:
        return None
    click = render(sample_rate)
    window = int(MAX_DELAY_SECONDS * sample_rate) + len(click)
    heard: list[tuple[int, float, float]] = []  # (click frame, delay frames, correlation)
    try:
        with sf.SoundFile(str(session_flac)) as f:
            for frame in sorted(click_frames):
                if frame < 0 or frame >= len(f):
                    continue
                f.seek(frame)
                seg = _band(f.read(window, dtype="float32", always_2d=True)[:, 0], sample_rate)
                [(delay, corr)] = find_delays(seg, 0, click, [0], sample_rate)
                if corr >= MIN_CORRELATION and delay == delay:
                    heard.append((frame, delay, corr))
    except (OSError, RuntimeError, ValueError):
        return None

    ms = lambda frames: round(frames / sample_rate * 1000.0, 3)  # noqa: E731
    result: dict = {"clicks": len(click_frames), "heard": len(heard)}
    if not heard:
        return result
    delays = np.array([d for _, d, _ in heard])
    median = float(np.median(delays))
    result.update({
        "median_ms": ms(median),
        "range_ms": ms(float(delays.max() - delays.min())),
        # What the median is made of beyond the measured round trip: the
        # speaker-to-mic air path (about 2.9 ms a metre) — a sanity check
        # on the measurement itself.
        **({"beyond_round_trip_ms": ms(median - latency_frames)} if latency_frames is not None else {}),
        "per_click": [{"frame": fr, "delay_ms": ms(d), "correlation": round(c, 2)} for fr, d, c in heard],
    })
    jumps = []
    for (f1, d1, _), (f2, d2, _) in zip(heard, heard[1:]):
        if abs(ms(d2 - d1)) > JUMP_MS:
            jumps.append({
                "after_frame": f1, "before_frame": f2, "from_ms": ms(d1), "to_ms": ms(d2),
                "shift_ms": ms(d2 - d1),
                "dropouts_between": sum(1 for g in glitch_frames if f1 <= g < f2),
            })
    result["jumps"] = jumps
    return result


BRACKET_SECONDS = 60.0    # how far from a take its clicks may be


def take_bracket(timing: dict | None, start_frame: int, end_frame: int, sample_rate: int) -> dict | None:
    """The heard clicks either side of a take [start_frame, end_frame) —
    one plays as each song is cued and one as it ends (backend.py) — and
    how far apart their delays are: {"before_ms", "after_ms", "shift_ms"},
    or None if either wasn't heard. A shift over JUMP_MS means the input
    moved against the output during the take."""
    if not timing or not timing.get("per_click"):
        return None
    reach = int(BRACKET_SECONDS * sample_rate)
    clicks = timing["per_click"]
    before = [c for c in clicks if start_frame - reach <= c["frame"] <= start_frame]
    after = [c for c in clicks if end_frame - sample_rate <= c["frame"] <= end_frame + reach]
    if not before or not after:
        return None
    b, a = before[-1], after[0]
    return {"before_ms": b["delay_ms"], "after_ms": a["delay_ms"], "shift_ms": round(a["delay_ms"] - b["delay_ms"], 3)}


def summarize(timing: dict | None) -> str:
    """A clause for the processing summary, or "" when there's nothing to say."""
    if not timing or not timing.get("heard"):
        return ""
    jumps = timing.get("jumps") or []
    if not jumps:
        if timing["heard"] < 2:
            return ""
        return f"sync clicks: {timing['heard']} heard, timing steady within {timing['range_ms']:.2f} ms"
    largest = max(jumps, key=lambda j: abs(j["shift_ms"]))
    with_dropouts = sum(1 for j in jumps if j["dropouts_between"])
    return (f"sync clicks: timing shifted {len(jumps)} time(s), largest {largest['shift_ms']:+.2f} ms "
            f"({with_dropouts} with a dropout between) — see click_timing in session_log.json")
