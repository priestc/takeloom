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
from ..audio.sync_click import render

MAX_DELAY_SECONDS = 0.5   # round trip + air; far beyond either
MIN_CORRELATION = 0.3     # heard clearly enough to time
JUMP_MS = 0.5             # a change between consecutive clicks bigger than this is a shift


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
                seg = f.read(window, dtype="float32", always_2d=True)[:, 0]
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
