"""Two mics on one acoustic instrument, kept as stereo.

A session records its instrument's own input (session.flac) and, for an
instrument heard through microphones (STEREO_MIC_LABELS: drums, acoustic
guitar), every other labeled input on the same interface beside it, each to
its own file (session_input<channel>.flac, AudioEngine's side recorders,
listed in session_log.json's "side_inputs"). Nothing has to be set up: after
the session (processing/splicer.py, before any take is cut) the side input
that heard the same performance — loud when the instrument is loud, quiet in
its gaps — becomes session.flac's right channel, the instrument's own input
its left, so every take of the session is stereo. Side inputs that heard
something else (or nothing) are dropped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np

# Instruments recorded through a microphone, where a second mic on the same
# source is a stereo pair. Not a DI'd instrument: a room mic that hears its
# amp would pair with it, and that isn't what a DI take is.
STEREO_MIC_LABELS = ("drums", "acoustic-guitar")

FRAME_S = 0.02          # envelope resolution
MIN_ACTIVE_S = 10.0     # playing needed before deciding
MIN_CORRELATION = 0.6   # side's level envelope vs the instrument's
MIN_LIFT_DB = 10.0      # the side must be this far over its own floor while the instrument plays


def side_inputs(config, inst, max_in: int) -> list:
    """The labeled inputs recorded beside `inst`'s own (InputLabels): the
    others on its interface, if it's a mic'd instrument."""
    if inst.is_midi or inst.label not in STEREO_MIC_LABELS:
        return []
    own = config.resolve_input(inst.input_label)
    if own is None:
        return []
    found, channels = [], {own.channel}
    for il in config.input_labels:
        if (il.device.lower() == own.device.lower() and il.channel not in channels
                and 1 <= il.channel <= max_in):
            channels.add(il.channel)
            found.append(il)
    return found


def side_file_name(channel: int) -> str:
    return f"session_input{channel}.flac"


def _envelope_db(path: Path) -> tuple[np.ndarray, int]:
    """Per-FRAME_S RMS level of `path`'s first channel in dBFS, and its
    sample rate. Read in blocks: a session can be an hour long."""
    import soundfile as sf
    with sf.SoundFile(str(path)) as f:
        frame = max(1, int(f.samplerate * FRAME_S))
        levels = []
        while True:
            block = f.read(frame * 2000, dtype="float32", always_2d=True)
            if not len(block):
                break
            usable = len(block) // frame * frame
            if usable:
                x = block[:usable, 0].reshape(-1, frame)
                levels.append(np.sqrt((x.astype(np.float64) ** 2).mean(axis=1)))
        rate = f.samplerate
    rms = np.concatenate(levels) if levels else np.zeros(0)
    return 20 * np.log10(np.maximum(rms, 1e-6)), rate


def pairing(main_db: np.ndarray, side_db: np.ndarray) -> dict:
    """Whether the side input heard the instrument: {"paired", "correlation",
    "why"}. Both are level envelopes (dBFS per frame) on the same timeline."""
    n = min(len(main_db), len(side_db))
    main_db, side_db = main_db[:n], side_db[:n]
    if n == 0:
        return {"paired": False, "correlation": 0.0, "why": "nothing recorded"}
    main_floor = float(np.percentile(main_db, 10))
    active = main_db > max(main_floor + 15.0, -60.0)
    if active.sum() * FRAME_S < MIN_ACTIVE_S:
        return {"paired": False, "correlation": 0.0, "why": "too little playing to tell"}
    side_floor = float(np.percentile(side_db, 10))
    lift = float(np.median(side_db[active])) - side_floor
    if lift < MIN_LIFT_DB or float(np.median(side_db[active])) < -60.0:
        return {"paired": False, "correlation": 0.0, "why": f"quiet while the instrument played ({lift:.0f} dB over its floor)"}
    # Co-movement of the two level envelopes, gaps included: each clipped at
    # its own floor, so noise below it doesn't count either way.
    a = np.maximum(main_db, main_floor)
    b = np.maximum(side_db, side_floor)
    if a.std() == 0 or b.std() == 0:
        return {"paired": False, "correlation": 0.0, "why": "flat"}
    corr = float(np.corrcoef(a, b)[0, 1])
    if corr < MIN_CORRELATION:
        return {"paired": False, "correlation": corr, "why": f"heard something else (correlation {corr:.2f})"}
    return {"paired": True, "correlation": corr, "why": f"heard the same performance (correlation {corr:.2f})"}


def _write_stereo(left: Path, right: Path, out: Path) -> None:
    import soundfile as sf
    with sf.SoundFile(str(left)) as a, sf.SoundFile(str(right)) as b, \
            sf.SoundFile(str(out), mode="w", samplerate=a.samplerate, channels=2,
                         format="FLAC", subtype="PCM_16") as dst:
        while True:
            x = a.read(1 << 20, dtype="float32", always_2d=True)
            if not len(x):
                break
            y = b.read(len(x), dtype="float32", always_2d=True)
            if len(y) < len(x):
                y = np.vstack([y, np.zeros((len(x) - len(y), y.shape[1]), dtype=np.float32)])
            dst.write(np.column_stack([x[:, 0], y[:, 0]]))


def merge_side_inputs(session_dir: Path, data: dict, log: Callable[[str], None] = print) -> bool:
    """Make session.flac stereo from the side input that paired with it, if
    one did (see the module docstring), recording the outcome in `data`
    (session_log.json's contents: "stereo", and "side_inputs" emptied); the
    side files are then removed. Returns whether `data` changed. Never
    raises: a failure leaves session.flac and the side files as recorded."""
    sides = [s for s in data.get("side_inputs") or [] if isinstance(s, dict)]
    if not sides:
        return False
    session_flac = session_dir / "session.flac"
    present = [(s, session_dir / s.get("file", "")) for s in sides]
    present = [(s, p) for s, p in present if s.get("file") and p.is_file()]
    best = None
    try:
        import soundfile as sf
        if present and session_flac.is_file() and sf.info(str(session_flac)).channels == 1:
            main_db, _rate = _envelope_db(session_flac)
            for s, p in present:
                result = pairing(main_db, _envelope_db(p)[0])
                name = s.get("input_label") or f"input {s.get('channel')}"
                log(f"Second mic check, {name}: {result['why']}.")
                if result["paired"] and (best is None or result["correlation"] > best[2]["correlation"]):
                    best = (s, p, result)
        if best is not None:
            s, p, result = best
            tmp = session_dir / "session.stereo.tmp.flac"
            _write_stereo(session_flac, p, tmp)
            tmp.replace(session_flac)
            data["stereo"] = {"left": data.get("input_label", ""), "right": s.get("input_label", ""),
                              "right_channel": s.get("channel"), "correlation": round(result["correlation"], 3)}
            log(f"Two mics on one instrument: kept {s.get('input_label') or 'the second input'} "
                "as the right channel. This session's takes are stereo.")
    except Exception as e:  # noqa: BLE001 — the mono recording is still whole
        # The side files stay, for a reprocess.
        log(f"Couldn't check the second mic ({type(e).__name__}: {e}); takes stay mono.")
        (session_dir / "session.stereo.tmp.flac").unlink(missing_ok=True)
        return False
    for _s, p in present:
        p.unlink(missing_ok=True)
    data["side_inputs"] = []
    return True
