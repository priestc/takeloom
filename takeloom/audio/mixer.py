"""Mix backing track + preferred takes for playback output."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .filters import CompressorSettings, apply_compressor
from .formats import read_audio


@dataclass
class MixSource:
    """A single audio source in the mix."""
    name: str
    data: np.ndarray  # float32, shape (N, 2) stereo
    volume: float = 1.0
    active: bool = True
    original_data: np.ndarray | None = None  # full array before trim


def prepare_source(
    name: str, path: Path, sample_rate: int, volume: float = 1.0, trim_frames: int = 0,
    trim_end_frames: int = 0, compressor_settings: CompressorSettings | None = None,
    pitch_cents: float = 0.0,
) -> MixSource:
    """Everything Mixer.add_source does except adding: decode `path`, run
    its processing (compressor, pitch), apply the trims. The slow part,
    split out so it can all happen before a session starts. See
    Mixer.add_source for the arguments."""
    data, sr = read_audio(path, sample_rate)
    # Ensure stereo
    if data.ndim == 1:
        data = np.column_stack([data, data])
    elif data.shape[1] == 1:
        data = np.column_stack([data[:, 0], data[:, 0]])
    if compressor_settings is not None:
        data = apply_compressor(data, sr, compressor_settings)
    if pitch_cents:
        from .pitch_shift import render
        data = render(data, sr, pitch_cents)
    original = data
    if trim_frames > 0 and trim_frames < len(data):
        data = data[trim_frames:]
    elif trim_frames < 0:
        # Starts that much late (a take recorded against a more
        # trimmed backing than it's played with now).
        data = np.concatenate([np.zeros((-trim_frames, data.shape[1]), dtype=data.dtype), data])
    if trim_end_frames > 0 and trim_end_frames < len(data):
        data = data[:len(data) - trim_end_frames]
    return MixSource(name=name, data=data, volume=volume, original_data=original)


class Mixer:
    """Pre-loads and mixes backing track + completed takes.

    All sources are pre-loaded as float32 numpy arrays.
    read() returns summed audio at the current playback position.
    """

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        self.sources: list[MixSource] = []
        self._position: int = 0  # current frame position
        self._playing: bool = False

    def add_source(
        self, name: str, path: Path, volume: float = 1.0, trim_frames: int = 0, trim_end_frames: int = 0,
        compressor_settings: CompressorSettings | None = None, pitch_cents: float = 0.0,
    ) -> None:
        """Load an audio file and add it as a mix source.

        trim_frames: number of frames to skip from the start (for latency
        compensation, and/or a song's non-destructive "edit backing
        track" start trim — backend.py's edit_backing_track — added
        together when both apply).

        trim_end_frames: number of frames to drop off the end the same
        way (only ever a song's own trim — there's no "end latency" to
        compensate for). Since duration_frames/is_finished are derived
        from the trimmed data actually loaded here, shortening a
        "backing" source's tail this way is also what makes a session's
        natural song-end fire earlier, without needing any other code to
        know trimming happened at all.

        compressor_settings, if given, is applied once here (offline,
        whole-file — see filters.apply_compressor) rather than live per
        block — the source file on disk (e.g. a completed take) always
        stays raw; this is what makes an "other instrument's take" heard
        with that take's own instrument-label compressor settings, same
        as backend.py's get_take_playback_path, without touching the file itself.
        Never used for "backing"/"metronome" sources (see backend.py's
        callers) — only an actual take has an instrument label to look
        settings up by.

        pitch_cents (only for "backing"): the backing track's saved tuning
        (vault.py's load_backing_tuning), rendered here once, offline,
        over the whole file (audio/pitch_shift.py's render) — about half
        a second for a song, and nothing extra in the audio callback."""
        self.add_prepared(prepare_source(
            name, path, self.sample_rate, volume=volume, trim_frames=trim_frames,
            trim_end_frames=trim_end_frames, compressor_settings=compressor_settings,
            pitch_cents=pitch_cents,
        ))

    def add_prepared(self, source: MixSource) -> None:
        """Add a source prepare_source() already loaded and processed: no
        decoding or processing here, so it's instant — what a session's
        song changes use (backend.py's _prepare_session_audio_locked makes
        them all at session open)."""
        self.sources.append(source)

    def clear(self) -> None:
        """Remove all sources."""
        self.sources.clear()
        self._position = 0

    @property
    def duration_frames(self) -> int:
        """Duration of the longest source in frames."""
        if not self.sources:
            return 0
        return max(len(s.data) for s in self.sources if s.active)

    @property
    def duration_seconds(self) -> float:
        return self.duration_frames / self.sample_rate if self.sample_rate else 0.0

    @property
    def position(self) -> int:
        return self._position

    @property
    def position_seconds(self) -> float:
        return self._position / self.sample_rate if self.sample_rate else 0.0

    def seek(self, frame: int) -> None:
        self._position = max(0, frame)

    def reset(self) -> None:
        """Reset playback to beginning."""
        self._position = 0

    def set_playing(self, playing: bool) -> None:
        self._playing = playing

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def is_finished(self) -> bool:
        """True if playback position is past all sources."""
        return self._position >= self.duration_frames and self.duration_frames > 0

    def read(self, frames: int) -> np.ndarray:
        """Read mixed audio for the next `frames` frames, advancing
        playback position by `frames`.

        Returns stereo float32 array of shape (frames, 2).
        If not playing, returns silence (and does not advance).
        """
        if not self._playing:
            return np.zeros((frames, 2), dtype=np.float32)
        output = self._sum_sources(self._position, frames, exclude=None)
        self._position += frames
        return output

    def read_excluding(self, position: int, frames: int, exclude: set[str]) -> np.ndarray:
        """Same summing logic as read(), for the exact [position,
        position+frames) window a same-sized read() call elsewhere just
        advanced past (or is about to) — but skipping any source named in
        `exclude`, and without touching playback position/state itself.
        Callers are responsible for passing a position that actually lines
        up with their own read() call; this never advances anything on its
        own, so calling both isn't a double-advance the way calling read()
        twice per block would be.

        Used to build a second, parallel mix — e.g. AudioEngine's live
        stream feed, which needs everything read() does except the backing
        track — alongside (not instead of) the normal read() call that
        monitoring/recording still uses unchanged."""
        if not self._playing:
            return np.zeros((frames, 2), dtype=np.float32)
        return self._sum_sources(position, frames, exclude)

    def _sum_sources(self, position: int, frames: int, exclude: set[str] | None) -> np.ndarray:
        output = np.zeros((frames, 2), dtype=np.float32)
        for source in self.sources:
            if not source.active or (exclude and source.name in exclude):
                continue
            src_len = len(source.data)
            start = position
            end = start + frames
            if start >= src_len:
                continue
            actual_end = min(end, src_len)
            n = actual_end - start
            output[:n] += source.data[start:actual_end] * source.volume
        # Clip to prevent clipping distortion
        np.clip(output, -1.0, 1.0, out=output)
        return output

    def set_volume(self, name: str, volume: float) -> None:
        for source in self.sources:
            if source.name == name:
                source.volume = volume
                break

    def set_trim(self, name: str, trim_frames: int) -> None:
        """Re-slice a source from its original_data with a new trim offset."""
        for source in self.sources:
            if source.name == name and source.original_data is not None:
                if trim_frames > 0 and trim_frames < len(source.original_data):
                    source.data = source.original_data[trim_frames:]
                else:
                    source.data = source.original_data
                break
