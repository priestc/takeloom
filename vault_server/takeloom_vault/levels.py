"""How loud each session's instrument was recorded, and the normalization
that evens every instrument out in the Completed takes mixer.

After a session reaches the vault (its log is the last file of its upload:
server.py), its takes are measured in session.flac, the instrument's own
lossless recording, where its log says each was cut (a take's "source"
start/end frames). A session from before those were logged is measured
from its take files instead. Measured:

- its loudness, ReplayGain 2.0 style: EBU R128 / ITU-R BS.1770 integrated
  loudness (K-weighted, gated) over all its takes together, so the songs
  keep their loudness against each other, and the session as a whole is
  brought to TARGET_LUFS: its "gain_db". Every take of the session is
  played at that gain in the mixer (completed_page.js) and mixed at it in
  an export (completed.py's takes_mix), before its instrument's compressor,
  so 100% on every fader is the same loudness, whatever the input gain
  knob was at;
- the takes' sample peak and any clipping: runs of _CLIP_RUN samples or
  more at full scale, counted as places _CLIP_GAP_S apart;
- the background noise: the quiet end (10th percentile) of the 400 ms
  levels in the recording's gaps between takes, when there's enough of
  them (NOISE_MIN_S).

Kept in LEVELS_FILE in the session's folder (the node never writes it):
the measurements only. What they mean (assess) is worked out as they're
read, against this instrument's other sessions, so a session is
"unusually quiet" against all of them, not just those measured before it.

A take no session on the vault lists is measured on its own instead
(LONE_TAKES_FILE), and normalized by itself.

A session whose recording is clipped, very quiet, noisy, or far from this
instrument's usual level gets a warning with what to do about it: on its
page, the session list, and the mixer; the node shows it as its
post-processing ends (takeloom's backend.py, GET /api/sessions/<name>/levels).

The measuring runs in a subprocess at low priority (python -m
takeloom_vault.levels), never in the server's own process: the live
stream (live_stream.py) shares that process's GIL.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

LEVELS_FILE = "levels.json"
# Takes no session on the vault lists (its session deleted, or the take
# brought in some other way): each measured on its own, from its file, at
# the vault's root. {filename: {"size", "mtime", **its measurements}}.
LONE_TAKES_FILE = "take_levels.json"
_ORPHANS = "\0lone takes"   # the queue's name for measuring them
VERSION = 3
TARGET_LUFS = -18.0          # ReplayGain 2.0's reference level
MIN_GAIN_DB, MAX_GAIN_DB = -20.0, 30.0
SR = 48000
_BLOCK = int(0.4 * SR)       # BS.1770's gating blocks: 400 ms, 75% overlap
_HOP = _BLOCK // 4
_CLIP = 32760 / 32768        # a sample this near full scale has clipped
_CLIP_GAP_S = 0.05           # clipped samples this far apart are separate places
_CLIP_RUN = 3                # samples in a row at full scale: clipping (one alone can be a peak, or an MP3's ripple)
NOISE_MIN_S = 5.0            # of gaps between takes, to say what the background noise is

# What counts as a problem.
QUIET_LUFS = -40.0           # brought up by over 22 dB
LOUD_LUFS = -9.0
MIN_SNR_DB = 25.0            # background noise less than this far under the playing
UNUSUAL_DB = 10.0            # this far from the instrument's usual (median) loudness
MIN_OTHERS = 2               # other sessions needed to have a "usual"


# --- measuring (in the subprocess) ---

def _k_weighting(n: int, fs: int):
    """|H|² of BS.1770's K-weighting (its high shelf, then its high-pass:
    libebur128's coefficients) at the rfft bins of an n-sample block,
    doubled where rfft folds two bins into one."""
    import numpy as np
    from math import pi, tan

    def response(b, a, w):
        z = np.exp(-1j * w)
        return np.abs((b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)) ** 2

    w = 2 * np.pi * np.fft.rfftfreq(n, 1 / fs) / fs
    f0, gain, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = tan(pi * f0 / fs)
    vh, vb = 10 ** (gain / 20), (10 ** (gain / 20)) ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = response([(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0],
                     [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0], w)
    f0, q = 38.13547087602444, 0.5003270373238773
    k = tan(pi * f0 / fs)
    d = 1 + k / q + k * k
    highpass = response([1.0, -2.0, 1.0], [1.0, 2 * (k * k - 1) / d, (1 - k / q + k * k) / d], w)
    weights = shelf * highpass
    weights[1:-1 if n % 2 == 0 else None] *= 2
    return weights


def _loudness(z: float) -> float:
    from math import log10
    return -0.691 + 10 * log10(z) if z > 0 else float("-inf")


def _gated(zs) -> float | None:
    """BS.1770's integrated loudness of blocks' mean squares `zs`."""
    import numpy as np
    zs = np.asarray(zs, dtype=np.float64)
    if not len(zs):
        return None
    zs = zs[zs > 10 ** ((-70 + 0.691) / 10)]  # absolute gate, -70 LUFS
    if not len(zs):
        return None
    relative = _loudness(float(zs.mean())) - 10
    zs = zs[zs > 10 ** ((relative + 0.691) / 10)]
    return round(_loudness(float(zs.mean())), 2) if len(zs) else None


class _Meter:
    """One decoded stream, fed in chunks: its K-weighted 400 ms blocks inside
    each segment (`ranges`: (start, end, name), sample positions), the
    plain level of every block wholly outside them (into `noise`, if
    given: for the noise floor), and each segment's peak and clipping,
    into `segments`."""

    def __init__(self, ranges: list[tuple[int, int, str]], segments: dict, noise: list | None) -> None:
        import numpy as np
        self.np = np
        self.ranges = sorted(ranges)
        self.starts = np.array([r[0] for r in self.ranges], dtype=np.int64)
        self.ends = np.array([r[1] for r in self.ranges], dtype=np.int64)
        self.weights = _k_weighting(_BLOCK, SR)
        self.segments, self.noise = segments, noise
        self.buf = None
        self.buf_at = 0       # the sample position of buf[0]
        self.next_block = 0   # the sample position the next block starts at
        self.total = 0

    def _segment(self, pos):
        """The index into ranges of the segment each of `pos` (sample
        positions) is in, or -1."""
        np = self.np
        i = np.searchsorted(self.starts, pos, side="right") - 1
        ok = i >= 0
        ok[ok] = pos[ok] < self.ends[i[ok]]
        return np.where(ok, i, -1)

    @staticmethod
    def _clips(info: dict, full, first: int) -> None:
        """Count the runs of _CLIP_RUN or more samples at full scale in
        `full` (a segment's samples from position `first`), carrying a run
        over from the last chunk ("_run": its length so far)."""
        import numpy as np
        if not full.any():
            info["_run"] = 0
            return
        edges = np.diff(np.concatenate([[0], full.astype(np.int8), [0]]))
        starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
        for start, end in zip(starts.tolist(), ends.tolist()):
            carried = info["_run"] if start == 0 else 0
            length = carried + end - start
            if length >= _CLIP_RUN:
                counted = carried >= _CLIP_RUN  # its start's already been counted
                info["clipped"] += (end - start) if counted else length
                at = first + start - carried
                if not counted:
                    if at - info["_last"] > _CLIP_GAP_S * SR:
                        info["places"] += 1
                info["_last"] = first + end - 1
            info["_run"] = length if end == len(full) else 0
        if ends[-1] != len(full):
            info["_run"] = 0

    def feed(self, chunk) -> None:
        np = self.np
        if self.ranges:
            pos = np.arange(self.total, self.total + len(chunk), dtype=np.int64)
            seg = self._segment(pos)
            level = np.abs(chunk).max(axis=1)
            for s in np.unique(seg[seg >= 0]):
                where = np.flatnonzero(seg == s)  # one range: a contiguous stretch of the chunk
                a, b = int(where[0]), int(where[-1]) + 1
                info = self.segments[self.ranges[s][2]]
                info["peak"] = max(info["peak"], float(level[a:b].max()))
                self._clips(info, level[a:b] >= _CLIP, self.total + a)
        self.total += len(chunk)

        self.buf = chunk if self.buf is None else np.concatenate([self.buf, chunk])
        first = self.next_block - self.buf_at
        count = (len(self.buf) - first - _BLOCK) // _HOP + 1
        if count > 0:
            starts = self.next_block + _HOP * np.arange(count, dtype=np.int64)
            keep = np.zeros(count, dtype=bool)
            gap = np.ones(count, dtype=bool)
            if self.ranges:
                s0, s1 = self._segment(starts), self._segment(starts + _BLOCK - 1)
                keep = (s0 >= 0) & (s0 == s1)
                # Wholly between takes: no segment starts inside it either.
                nxt = np.searchsorted(self.starts, starts, side="left")
                after = np.where(nxt < len(self.starts), self.starts[np.minimum(nxt, len(self.starts) - 1)], 1 << 62)
                gap = (s0 < 0) & (s1 < 0) & (after >= starts + _BLOCK)
            plain, weighted = np.zeros(count), np.zeros(int(keep.sum()))
            channels = self.buf.shape[1]
            for c in range(channels):
                view = np.lib.stride_tricks.sliding_window_view(self.buf[first:, c], _BLOCK)[::_HOP][:count]
                if self.noise is not None:
                    plain += (view.astype(np.float64) ** 2).mean(axis=1)
                if keep.any():
                    spec = np.abs(np.fft.rfft(view[keep], axis=1)) ** 2
                    weighted += (spec * self.weights).sum(axis=1) / _BLOCK / _BLOCK
            # Channels averaged: a dual-mono take reads the same as its mono.
            if self.noise is not None:
                self.noise.extend((plain[gap] / channels).tolist())
            if keep.any():
                for z, s in zip((weighted / channels).tolist(), s0[keep].tolist()):
                    self.segments[self.ranges[s][2]]["_z"].append(z)
            self.next_block += _HOP * count
        drop = self.next_block - self.buf_at
        if drop > 0:
            self.buf = self.buf[drop:]
            self.buf_at += drop


def _decode(path: Path, meter: _Meter) -> None:
    import numpy as np
    channels = _channels(path)
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path), "-vn",
         "-f", "f32le", "-ar", str(SR), "-ac", str(channels), "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frame = 4 * channels
    step = SR * 10 * frame
    pending = b""
    try:
        while True:
            data = proc.stdout.read(step)
            if not data:
                break
            data = pending + data
            usable = len(data) - len(data) % frame
            pending = data[usable:]
            if usable:
                meter.feed(np.frombuffer(data[:usable], dtype=np.float32).reshape(-1, channels))
    finally:
        proc.stdout.close()
        proc.wait()


def _channels(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()
    try:
        return max(1, min(8, int(out.splitlines()[0])))
    except (ValueError, IndexError):
        return 1


def measure(spec: dict) -> dict:
    """spec: {"recording": session.flac or None, "segments": [{"name",
    "start_s", "end_s"} in it], "files": [{"name", "path"}]: take files to
    measure whole (when there's no recording to cut them from)}."""
    from math import log10
    import numpy as np
    raw: dict = {}
    names = [s["name"] for s in spec.get("segments") or []] + [f["name"] for f in spec.get("files") or []]
    for name in names:
        raw[name] = {"peak": 0.0, "clipped": 0, "places": 0, "_last": -10 ** 9, "_run": 0, "_z": []}
    noise = None
    if spec.get("recording"):
        noise = []
        ranges = [(int(s["start_s"] * SR), int(s["end_s"] * SR), s["name"]) for s in spec.get("segments") or []
                  if s["end_s"] > s["start_s"]]
        _decode(Path(spec["recording"]), _Meter(ranges, raw, noise))
    for f in spec.get("files") or []:
        _decode(Path(f["path"]), _Meter([(0, 10 ** 15, f["name"])], raw, None))
    segments, all_z = {}, []
    for name, info in raw.items():
        all_z.extend(info["_z"])
        segments[name] = {
            "lufs": _gated(info["_z"]), "seconds": round(len(info["_z"]) * _HOP / SR, 1),
            "peak_db": round(20 * log10(info["peak"]), 2) if info["peak"] > 0 else None,
            "clipped_samples": info["clipped"], "clip_places": info["places"],
        }
    noise_db = None
    if noise:
        levels = np.asarray(noise)
        levels = levels[levels > 1e-12]  # not digital silence (a synth between songs)
        if len(levels) >= NOISE_MIN_S * SR / _HOP:
            noise_db = round(10 * log10(float(np.percentile(levels, 10))), 1)
    return {"lufs": _gated(all_z), "segments": segments, "noise_db": noise_db}


def main() -> None:
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    spec = json.loads(sys.stdin.read())
    print(json.dumps(measure(spec)))


# --- what a session's takes are, and its measurements (in the server) ---

def _spec(vault, name: str, data: dict) -> tuple[dict, list[str]]:
    directory = vault.session_dir(name)
    recording = directory / "session.flac"
    segments, files, takes = [], [], []
    for entries in (data.get("takes") or {}).values():
        for t in entries if isinstance(entries, list) else []:
            if not isinstance(t, dict) or not t.get("filename"):
                continue
            filename = str(t["filename"])
            takes.append(filename)
            src = t.get("source") if isinstance(t.get("source"), dict) else {}
            rate = float(src.get("sample_rate") or data.get("sample_rate") or SR)
            if recording.is_file() and "start_frame" in src and "end_frame" in src:
                segments.append({"name": filename, "start_s": int(src["start_frame"]) / rate,
                                 "end_s": int(src["end_frame"]) / rate})
            elif (vault.root / "completed_takes" / filename).is_file():
                files.append({"name": filename, "path": str(vault.root / "completed_takes" / filename)})
    return ({"recording": str(recording) if recording.is_file() else None, "segments": segments, "files": files},
            sorted(takes))


def read(vault, name: str) -> dict | None:
    try:
        data = json.loads((vault.session_dir(name) / LEVELS_FILE).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None


def _stale(vault, name: str, data: dict | None) -> bool:
    if not data or not data.get("takes"):
        return False
    have = read(vault, name)
    if have is None:
        return True
    _spec_, takes = _spec(vault, name, data)
    return have.get("takes_measured") != takes


def gain_db(lufs: float | None) -> float | None:
    if lufs is None:
        return None
    return round(min(MAX_GAIN_DB, max(MIN_GAIN_DB, TARGET_LUFS - lufs)), 2)


# --- what they mean ---

def _db(x: float) -> str:
    return f"{x:+.1f} dB"


def assess(levels: dict, usual: float | None, others: int, instrument: str) -> list[dict]:
    """Problems with a session's levels: [{"kind", "title", "detail",
    "advice": [...]}], worst first."""
    lufs, noise = levels.get("lufs"), levels.get("noise_db")
    segments = levels.get("segments") or {}
    gain = gain_db(lufs)
    problems = []
    clipped = {name: s for name, s in segments.items() if s.get("clip_places")}
    if clipped:
        places = sum(s["clip_places"] for s in clipped.values())
        worst = sorted(clipped.items(), key=lambda kv: -kv[1]["clip_places"])
        names = ", ".join(f"{_take_title(n)} ({s['clip_places']})" for n, s in worst[:4]) + \
            (f" and {len(worst) - 4} more" if len(worst) > 4 else "")
        problems.append({
            "kind": "clipped",
            "title": f"Clipped: the recording hit full scale in {places} place{'s' if places != 1 else ''}",
            "detail": f"In {len(clipped)} of {len(segments)} take{'s' if len(segments) != 1 else ''}: {names}. "
                      "The tops of those notes were cut off as they were recorded; turning the take down afterwards "
                      "doesn't bring them back, so they can sound harsh or crackly.",
            "advice": [
                "Listen to those takes on their own (Solo in the mixer) at the loudest notes: a few short clips "
                "often can't be heard, especially on a distorted guitar or a synth.",
                "Where it can be heard, record the song again: Request new take in the mixer puts it first in "
                f"the next {instrument} session.",
                "Or repair the take: a declipper rebuilds the cut-off peaks (Audacity's Clip Fix, iZotope RX's "
                "De-clip) on the take's file.",
                "Or keep it a little lower in the mix, behind the other instruments, where the distortion's masked.",
                "Next time, turn the audio interface's gain down until its level ring stays green (never red) on "
                "the hardest notes, or turn the instrument's own volume down a little.",
            ],
        })
    if lufs is not None and lufs < QUIET_LUFS:
        problems.append({
            "kind": "quiet",
            "title": f"Recorded very quietly ({lufs:.1f} LUFS)",
            "detail": f"It's brought up {gain:.1f} dB to match the others, and anything recorded along with it (hiss, "
                      "hum, the room) comes up by as much.",
            "advice": [
                "Listen to a take on its own at a gap or a quiet passage: if the background is clean, nothing more "
                "needs doing.",
                "If hiss or hum comes through, run noise reduction on the takes (Audacity's Noise Reduction, iZotope "
                "RX's Spectral De-noise), using a stretch of silence between songs as the noise to learn from.",
                "Next time, turn the interface's gain up so the loudest notes reach about halfway up its meter "
                "(around -12 dBFS), and check the instrument's own volume knob, its cable, and any pad or "
                "line/instrument switch on that input.",
            ],
        })
    if lufs is not None and lufs > LOUD_LUFS and not clipped:
        problems.append({
            "kind": "loud",
            "title": f"Recorded very hot ({lufs:.1f} LUFS)",
            "detail": f"It's brought down {-gain:.1f} dB. Nothing clipped, but there was very little headroom left.",
            "advice": ["Next time, turn the interface's gain down a little: peaks around -12 to -6 dBFS leave room "
                       "for the loudest notes."],
        })
    if noise is not None and lufs is not None and lufs - noise < MIN_SNR_DB:
        problems.append({
            "kind": "noisy",
            "title": f"Noisy: the background is only {lufs - noise:.0f} dB under the playing",
            "detail": f"Between songs the recording sits at {noise:.0f} dBFS; at this session's "
                      f"normalization ({_db(gain)}) that plays at {noise + gain:.0f} dBFS, loud enough to hear "
                      "in quiet passages and gaps. (If you were playing between songs, that counts too: then "
                      "this may be nothing.)",
            "advice": [
                "Noise reduction on the takes (Audacity's Noise Reduction, iZotope RX's Spectral De-noise or "
                "De-hum for a steady hum), learning the noise from a gap between songs.",
                "A noise gate, or muting the take where it isn't playing, hides it in the gaps.",
                "Next time: a steady hum is usually a ground loop or a single-coil pickup near a screen or power "
                "supply; hiss usually means the gain was low and the volume brought up later. Raise the "
                "interface's gain instead, and keep the instrument away from power bricks.",
            ],
        })
    if usual is not None and lufs is not None and abs(lufs - usual) >= UNUSUAL_DB:
        quieter = lufs < usual
        problems.append({
            "kind": "unusual",
            "title": f"{abs(lufs - usual):.0f} dB {'quieter' if quieter else 'louder'} than {instrument} usually is",
            "detail": f"{instrument}'s other {others} sessions were recorded around {usual:.1f} LUFS; this one at "
                      f"{lufs:.1f}. The mixer evens it out ({_db(gain)}), so its takes still match the others.",
            "advice": [
                "Check whether the interface's gain knob was knocked, or the instrument's own volume was "
                + ("down" if quieter else "up") + ", for next time.",
                "A different mic, DI or input (a pad or line/instrument switch) also does this, and is fine if "
                "it was meant.",
            ],
        })
    return problems


# --- sound quality: each measurement rated on one scale ---
#
# The session page's Sound quality section (web.py) shows each of the
# volume, the noise floor and the peaks on a scale from "needs to be
# re-recorded" to "within range". In between, "check it": a problem the
# advice above can usually fix, or one worth listening for first.

OK, CHECK, RERECORD = "ok", "check", "rerecord"
_ORDER = {OK: 0, CHECK: 1, RERECORD: 2}
RERECORD_LUFS = TARGET_LUFS - MAX_GAIN_DB   # -48: so quiet the mixer can't bring it all the way up
RERECORD_SNR_DB = 15.0       # background noise this close under the playing: it's in the music
HOT_PEAK_DB = -1.0           # peaks above this: no headroom left, though nothing clipped
RERECORD_CLIPS = 4           # clipped places in one take: hard to miss, more than a declipper fixes well


def _worst(*ratings: str | None) -> str:
    return max((r for r in ratings if r), key=_ORDER.__getitem__, default=OK)


def rate_volume(lufs: float | None, usual: float | None = None) -> dict | None:
    if lufs is None:
        return None
    if lufs < RERECORD_LUFS:
        return {"rating": RERECORD, "why": f"So quiet the mixer can bring it up only {MAX_GAIN_DB:.0f} dB, not all the "
                                            "way, and any hiss comes up with it."}
    if lufs < QUIET_LUFS:
        return {"rating": CHECK, "why": "Very quiet: fine if the background is clean when it's brought up."}
    if lufs > LOUD_LUFS:
        return {"rating": CHECK, "why": "Very hot: little headroom was left."}
    if usual is not None and abs(lufs - usual) >= UNUSUAL_DB:
        return {"rating": CHECK, "why": f"{abs(lufs - usual):.0f} dB {'quieter' if lufs < usual else 'louder'} than "
                                         "usual for this instrument: was the gain knob moved?"}
    return {"rating": OK, "why": ""}


def rate_noise(lufs: float | None, noise_db: float | None) -> dict | None:
    if lufs is None or noise_db is None:
        return None
    snr = lufs - noise_db
    if snr < RERECORD_SNR_DB:
        return {"rating": RERECORD, "snr_db": round(snr, 1),
                "why": f"Only {snr:.0f} dB under the playing: the noise is part of the music, more than noise "
                       "reduction can take out cleanly."}
    if snr < MIN_SNR_DB:
        return {"rating": CHECK, "snr_db": round(snr, 1),
                "why": f"{snr:.0f} dB under the playing: audible in quiet passages; noise reduction usually fixes it."}
    return {"rating": OK, "snr_db": round(snr, 1), "why": f"{snr:.0f} dB under the playing: within range."}


def rate_peaks(peak_db: float | None, clip_places: int, worst_take_clips: int | None = None) -> dict | None:
    """`clip_places`: in all; `worst_take_clips`: in the take with the
    most (a session's rating goes by its worst take)."""
    if peak_db is None:
        return None
    worst = clip_places if worst_take_clips is None else worst_take_clips
    if worst >= RERECORD_CLIPS:
        return {"rating": RERECORD, "why": f"Clipped in {clip_places} place{'s' if clip_places != 1 else ''}"
                + ("" if worst_take_clips is None else f" ({worst} in one take)")
                + ": the cut-off peaks can usually be heard."}
    if clip_places:
        return {"rating": CHECK, "why": f"Clipped in {clip_places} place{'s' if clip_places != 1 else ''}: listen "
                                         "for it; a few short clips often can't be heard."}
    if peak_db > HOT_PEAK_DB:
        return {"rating": CHECK, "why": "Peaks within 1 dB of full scale: it nearly clipped."}
    return {"rating": OK, "why": "Within range: no clipping, with headroom to spare."}


def quality(levels: dict, usual: float | None) -> dict:
    """A session's (or one take's, given its measurements as `levels` with
    no "segments") sound quality: {"rating", "volume", "noise", "peaks"},
    each part {"rating", "why"} or None where it wasn't measured. Its
    rating is its worst part's."""
    segments = levels.get("segments")
    if segments is None:  # one take
        peak, places, worst = levels.get("peak_db"), int(levels.get("clip_places") or 0), None
    else:
        peaks = [s["peak_db"] for s in segments.values() if s.get("peak_db") is not None]
        clips = [int(s.get("clip_places") or 0) for s in segments.values()]
        peak, places, worst = (max(peaks) if peaks else None), sum(clips), max(clips, default=0)
    parts = {"volume": rate_volume(levels.get("lufs"), usual),
             "noise": rate_noise(levels.get("lufs"), levels.get("noise_db")),
             "peaks": rate_peaks(peak, places, worst)}
    return {"rating": _worst(*(p["rating"] for p in parts.values() if p)), "peak_db": peak, "clip_places": places,
            **parts}


def _median(values: list[float]) -> float | None:
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return round(values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2, 2)


def _take_title(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0]
    return stem.split(" [", 1)[0]


# --- the worker (in the server) ---

class Levels:
    """Measures each session once its upload is done (enqueue), one at a
    time, and anything not measured yet (or whose takes have changed)
    when the server starts."""

    def __init__(self, vault, log: Callable[[str], None]) -> None:
        self.vault = vault
        self.log = log
        self._queue: queue.Queue[str] = queue.Queue()
        self._queued: set[str] = set()
        self._qlock = threading.Lock()
        self._run_lock = threading.Lock()
        self._cache: dict[str, tuple[float, dict | None]] = {}
        self._cache_lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._run, name="levels", daemon=True).start()

        def scan() -> None:
            for name in self.vault.session_names():
                if _stale(self.vault, name, self.vault.read_session_log(name)):
                    self.enqueue(name)
            self.enqueue(_ORPHANS)
        threading.Thread(target=scan, name="levels-scan", daemon=True).start()

    def enqueue(self, name: str) -> None:
        with self._qlock:
            if name in self._queued:
                return
            self._queued.add(name)
        self._queue.put(name)

    def _run(self) -> None:
        while True:
            name = self._queue.get()
            with self._qlock:
                self._queued.discard(name)
            try:
                if name == _ORPHANS:
                    self.analyze_lone_takes()
                else:
                    self.analyze(name, only_if_stale=True)
                    self.enqueue(_ORPHANS)  # a take it filed may have been measured on its own: no longer
            except Exception as e:  # noqa: BLE001 — the worker must never die
                self.log(f"Levels of {name}: couldn't measure: {type(e).__name__}: {e}")

    def analyze(self, name: str, only_if_stale: bool = False) -> dict | None:
        """Measure session `name` now (in a subprocess); returns what's kept."""
        with self._run_lock:
            data = self.vault.read_session_log(name)
            if data is None:
                return None
            if only_if_stale and not _stale(self.vault, name, data):
                return read(self.vault, name)
            spec, takes = _spec(self.vault, name, data)
            if not spec["segments"] and not spec["files"]:
                return None
            started = time.monotonic()
            proc = subprocess.run([sys.executable, "-m", "takeloom_vault.levels"], input=json.dumps(spec),
                                  capture_output=True, text=True, timeout=1800)
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or "").strip().splitlines()[-1:] or f"exit {proc.returncode}")
            measured = json.loads(proc.stdout)
            kept = {"version": VERSION, "analyzed_at": time.time(), "takes_measured": takes,
                    "from": "recording" if spec["segments"] else "take files",
                    "instrument": data.get("instrument_label") or data.get("instrument") or "",
                    "target_lufs": TARGET_LUFS, **measured, "gain_db": gain_db(measured.get("lufs"))}
            path = self.vault.session_dir(name) / LEVELS_FILE
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_text(json.dumps(kept, indent=1))
            os.replace(tmp, path)
            lufs = measured.get("lufs")
            self.log(f"Levels of {name}: {lufs if lufs is not None else '(silent)'} LUFS over {len(takes)} take(s), "
                     f"normalized {_db(kept['gain_db']) if kept['gain_db'] is not None else 'not at all'} "
                     f"({time.monotonic() - started:.0f} s)")
            return kept

    def _session_takes(self) -> set[str]:
        out = set()
        for name in self.vault.session_names():
            data = self.vault.read_session_log(name) or {}
            for entries in (data.get("takes") or {}).values():
                for t in entries if isinstance(entries, list) else []:
                    if isinstance(t, dict) and t.get("filename"):
                        out.add(str(t["filename"]))
        return out

    def _read_lone(self) -> dict:
        try:
            data = json.loads((self.vault.root / LONE_TAKES_FILE).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) and data.get("version") == VERSION else {}

    def analyze_lone_takes(self) -> None:
        """Measure every take file no session lists that isn't measured yet
        (or has changed since), each on its own."""
        with self._run_lock:
            listed = self._session_takes()
            have = self._read_lone().get("takes") or {}
            takes, todo = {}, []
            for f in sorted((self.vault.root / "completed_takes").glob("*")):
                if f.suffix.lower() not in (".mp3", ".flac") or f.name.startswith(".") or f.name in listed:
                    continue
                st = f.stat()
                old = have.get(f.name)
                if old and old.get("size") == st.st_size and old.get("mtime") == st.st_mtime:
                    takes[f.name] = old
                else:
                    todo.append((f, st))
            if not todo and set(takes) == set(have):
                return
            started = time.monotonic()
            for i in range(0, len(todo), 20):  # in batches: a long first pass still gets saved as it goes
                batch = todo[i:i + 20]
                spec = {"recording": None, "segments": [],
                        "files": [{"name": f.name, "path": str(f)} for f, _st in batch]}
                proc = subprocess.run([sys.executable, "-m", "takeloom_vault.levels"], input=json.dumps(spec),
                                      capture_output=True, text=True, timeout=1800)
                if proc.returncode != 0:
                    raise RuntimeError((proc.stderr or "").strip().splitlines()[-1:] or f"exit {proc.returncode}")
                segments = json.loads(proc.stdout).get("segments") or {}
                for f, st in batch:
                    m = segments.get(f.name) or {}
                    takes[f.name] = {**m, "size": st.st_size, "mtime": st.st_mtime, "gain_db": gain_db(m.get("lufs"))}
                path = self.vault.root / LONE_TAKES_FILE
                tmp = path.with_name(f".{path.name}.tmp")
                tmp.write_text(json.dumps({"version": VERSION, "target_lufs": TARGET_LUFS, "takes": takes}, indent=1))
                os.replace(tmp, path)
            self.log(f"Levels of {len(todo)} take(s) no session lists, each measured on its own "
                     f"({time.monotonic() - started:.0f} s)")

    # --- reading them ---

    def _all(self) -> dict[str, dict]:
        """{session name: its kept levels}, every session measured."""
        out = {}
        with self._cache_lock:
            for name in self.vault.session_names():
                path = self.vault.session_dir(name) / LEVELS_FILE
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                cached = self._cache.get(name)
                if cached is None or cached[0] != mtime:
                    cached = (mtime, read(self.vault, name))
                    self._cache[name] = cached
                if cached[1] is not None:
                    out[name] = cached[1]
        return out

    def report(self, name: str, everything: dict[str, dict] | None = None) -> dict | None:
        """A session's levels and what they mean: its kept measurements,
        plus "usual_lufs" (its instrument's other sessions' median) and
        "problems" (assess)."""
        everything = self._all() if everything is None else everything
        levels = everything.get(name)
        if levels is None:
            return None
        instrument = levels.get("instrument") or ""
        # Its usual level: its other sessions' that were recorded right
        # (not too quiet, hot or clipped), so a run of sessions with the
        # gain left down doesn't make a properly set one look "unusual".
        others = sorted(v["lufs"] for n, v in everything.items()
                        if n != name and v.get("instrument") == instrument and v.get("lufs") is not None
                        and QUIET_LUFS <= v["lufs"] <= LOUD_LUFS
                        and not any(seg.get("clip_places") for seg in (v.get("segments") or {}).values()))
        usual = _median(others) if len(others) >= MIN_OTHERS else None
        # Its instrument's other sessions, to compare it with (the session
        # page's Sound quality section): each one's measurements and rating.
        peers = []
        for n, v in sorted(everything.items()):
            if n == name or v.get("instrument") != instrument:
                continue
            q = quality(v, usual)
            peers.append({"name": n, "lufs": v.get("lufs"), "noise_db": v.get("noise_db"), "peak_db": q["peak_db"],
                          "clip_places": q["clip_places"], "rating": q["rating"]})
        return {**levels, "usual_lufs": usual,
                "usual_noise_db": _median([p["noise_db"] for p in peers if p["noise_db"] is not None]),
                "usual_peak_db": _median([p["peak_db"] for p in peers if p["peak_db"] is not None]),
                "quality": quality(levels, usual), "peers": peers,
                "problems": assess(levels, usual, len(others), instrument or "this instrument")}

    def usual_levels(self, instrument: str) -> dict:
        """How `instrument` (a label, e.g. "drums") is usually recorded, for
        a node's sound check before a session (takeloom's audio/
        sound_check.py): {"usual_peak_db", "usual_lufs", "sessions"} over
        its sessions recorded right (not too quiet, hot or clipped, as
        report's "usual"), the medians None with fewer than MIN_OTHERS."""
        right = [v for v in self._all().values()
                 if v.get("instrument") == instrument and v.get("lufs") is not None
                 and QUIET_LUFS <= v["lufs"] <= LOUD_LUFS
                 and not any(seg.get("clip_places") for seg in (v.get("segments") or {}).values())]
        enough = len(right) >= MIN_OTHERS
        peaks = [q["peak_db"] for q in (quality(v, None) for v in right) if q["peak_db"] is not None]
        return {"usual_peak_db": _median(peaks) if enough else None,
                "usual_lufs": _median([v["lufs"] for v in right]) if enough else None,
                "sessions": len(right)}

    def reports(self) -> dict[str, dict]:
        everything = self._all()
        return {name: self.report(name, everything) for name in everything}

    def take_gains(self) -> dict[str, dict]:
        """{take filename: {"gain_db", "session", "problems": [kinds],
        "clip_places"}} for every take of a measured session, and every
        take measured on its own (its "session" ""). "clip_places": where
        the take itself hit full scale, 0 if nowhere."""
        out = {}
        for filename, m in (self._read_lone().get("takes") or {}).items():
            if m.get("gain_db") is None:
                continue
            kinds = [p["kind"] for p in assess({"lufs": m.get("lufs"), "noise_db": None, "segments": {filename: m}},
                                                None, 0, "") if p["kind"] in ("clipped", "quiet", "loud")]
            out[filename] = {"gain_db": m["gain_db"], "session": "", "problems": kinds,
                             "clip_places": int(m.get("clip_places") or 0)}
        for name, rep in self.reports().items():
            if rep is None or rep.get("gain_db") is None:
                continue
            kinds = [p["kind"] for p in rep["problems"]]
            segments = rep.get("segments") or {}
            for filename in rep.get("takes_measured") or []:
                places = int((segments.get(filename) or {}).get("clip_places") or 0)
                out[filename] = {"gain_db": rep["gain_db"], "session": name, "clip_places": places,
                                 "problems": [k for k in kinds if k != "clipped" or places]}
        return out


if __name__ == "__main__":
    main()
