"""Lining takes up with their backing track.

A take is late against the backing by the recording node's round-trip
latency (out through the interface to the musician's ears, back in through
the interface). Each node measures its own (audio/latency_measure.py), per
audio setup, and the session log records which applied
(session_log.json's "latency_frames"); processing/splicer.py then cuts the
take that much later out of the session, so the take's file itself starts
in line with the backing — on every node, in the vault's mixer and export,
wherever it's played. Such a take's TakeInfo.source has "latency_frames".

A take from before that (no "latency_frames") was cut unshifted and is
lined up at playback by skipping LEGACY_TAKE_LATENCY_MS off its start.
Every one of those was recorded on the Mac Mini, whose hand-tuned
latency_compensation_ms that is — a fixed value now rather than each
playing machine's own setting, so they line up the same everywhere.
Mirrored in vault_server/takeloom_vault/completed.py (keep in step).

Measurements live in their own file beside the config (not in
studio_config.json): several screens save the whole config from a copy
loaded earlier, which would quietly drop a measurement made meanwhile.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .utils import atomic_write_text

LEGACY_TAKE_LATENCY_MS = 60.7


def take_lead_frames(take: object, sample_rate: int) -> int:
    """Frames to skip at the start of `take` (a TakeInfo) when playing it
    against its backing: 0 for a take cut already in line."""
    source = getattr(take, "source", None)
    if isinstance(source, dict) and "latency_frames" in source:
        return 0
    return int(round(LEGACY_TAKE_LATENCY_MS / 1000.0 * sample_rate))


def take_backing_trim_frames(take: object, sample_rate: int) -> int:
    """Where in its backing `take` begins: the backing's start trim when it
    was recorded (a take recorded against a trimmed backing starts at the
    trim, not at 0:00). 0 for a take from before this was recorded —
    those were all recorded against untrimmed backings."""
    source = getattr(take, "source", None)
    seconds = source.get("backing_trim_start_seconds") if isinstance(source, dict) else None
    return int(round(float(seconds) * sample_rate)) if isinstance(seconds, (int, float)) else 0


def take_offset_frames(take: object, song_trim_start_frames: int, sample_rate: int) -> int:
    """Mixer.add_source's trim_frames for `take` played against its backing
    trimmed by `song_trim_start_frames` now: its latency lead, plus however
    much more of the backing is trimmed now than when it was recorded.
    Negative: the take starts that much after the (now less trimmed)
    backing does."""
    return (take_lead_frames(take, sample_rate) + song_trim_start_frames
            - take_backing_trim_frames(take, sample_rate))


def setup_key(input_device: str, output_device: str, sample_rate: int, buffer_size: int) -> str:
    """Latency depends on exactly these; a measurement is for one of each."""
    return f"{input_device}|{output_device or '(default)'}|{int(sample_rate)}|{int(buffer_size)}"


def store_path(config_path: Path) -> Path:
    return config_path.with_name("studio_latency.json")


def load_measurements(config_path: Path) -> dict:
    try:
        data = json.loads(store_path(config_path).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def measurement_for(config_path: Path, input_device: str, output_device: str,
                    sample_rate: int, buffer_size: int) -> dict | None:
    entry = load_measurements(config_path).get(setup_key(input_device, output_device, sample_rate, buffer_size))
    return entry if isinstance(entry, dict) and isinstance(entry.get("round_trip_frames"), int) else None


def save_measurement(config_path: Path, input_device: str, output_device: str, sample_rate: int,
                     buffer_size: int, entry: dict) -> dict:
    data = load_measurements(config_path)
    entry = {**entry, "input_device": input_device, "output_device": output_device or "",
             "sample_rate": int(sample_rate), "buffer_size": int(buffer_size),
             "measured_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    data[setup_key(input_device, output_device, sample_rate, buffer_size)] = entry
    atomic_write_text(store_path(config_path), json.dumps(data, indent=2))
    return entry
