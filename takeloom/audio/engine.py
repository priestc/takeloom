"""AudioEngine: sd.Stream callback orchestration for simultaneous record + playback."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

from .recorder import Recorder
from .mixer import Mixer
from .filters import Compressor, CompressorSettings
from .synth import Synth
from .devices import match_device_rate_settings

_DROPOUT_REPORT_SECONDS = 5.0
# A sample this near full scale has clipped (the vault's levels.py: 32760/32768).
CLIP_LEVEL = 0.9995
# Blocks of input level kept for level_watch.py: over a minute at 512-frame blocks.
_LEVEL_RING = 8192


class AudioEngine:
    """Manages the sounddevice Stream for simultaneous recording and playback.

    The audio callback captures mono input to the Recorder and reads
    mixed stereo output from the Mixer.
    """

    def __init__(
        self,
        sample_rate: int = 48000,
        buffer_size: int = 512,
        input_device: int | None = None,
        output_device: int | None = None,
        input_channels: int = 1,
        output_channels: int = 2,
        monitor_channel: int = 0,
        compressor_settings: CompressorSettings | None = None,
        monitor_instrument: bool = True,
        instrument_volume: float = 1.0,
        synth: Synth | None = None,
        monitor_channels: list[int] | None = None,
        extra_synths: list[Synth] | None = None,
        speaker_channels: tuple[int, ...] | None = None,
        headphone_channels: tuple[int, ...] | None = None,
        sync_clicks: bool = False,
        side_channels: list[int] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.buffer_size = buffer_size
        self.input_device = input_device
        self.output_device = output_device
        self.input_channels = input_channels
        self.output_channels = output_channels
        # The speaker/headphone split (config.speaker_split): 0-based
        # output channels (stereo pairs) for the speakers, which get only
        # the instrument (and sync clicks), and for the headphones, which
        # get the full mix with the backing track. None: every output gets
        # the full mix, as before. The audio interface's own routing sends
        # each pair to its physical output (see config.speaker_split).
        self.speaker_channels = list(speaker_channels) if speaker_channels else None
        self.headphone_channels = list(headphone_channels) if headphone_channels else None
        # The shape of every mix this builds (and records/streams): stereo,
        # unless the device has a single output.
        self.mix_channels = 2 if (self.speaker_channels or output_channels == 2) else 1
        self.monitor_channel = monitor_channel
        # Whether the processed instrument input is added into the live
        # headphone mix ("production" monitoring mode) or left out of it
        # entirely ("recording" mode, relying on the audio interface's own
        # zero-latency hardware direct monitor for the instrument instead).
        # Either way, the *recorded* mix (mix_recorder, below) always gets
        # the full instrument+backing blend — this only affects what's sent
        # to the output device live. See set_monitor_instrument().
        self.monitor_instrument = monitor_instrument
        # Gain applied to the instrument's live monitor feed only — never to
        # what's written to disk (recorder/session_recorder, below, capture
        # `mono` before this is applied), so cranking this to compensate for
        # a quiet pickup/DI doesn't also inflate the recorded take.
        self.instrument_volume = instrument_volume

        # When set, this engine is for a MIDI-driven instrument (see
        # config.Instrument.is_midi / backend.py's engine-construction
        # helper): the callback below renders this synth instead of
        # reading `indata` at all, so a physical mic/DI input never
        # needs to exist for input_device to be meaningful — its audio,
        # if any, is simply never looked at. Everything downstream
        # (recording, compressor, mixer, live monitoring, streaming)
        # treats the synth's output exactly like any other instrument's
        # captured signal, which is what makes a MIDI take end up on
        # disk/in the session the same way an analog one would.
        self.synth = synth
        # The all-inputs ambient monitor (see backend.py's
        # _build_all_inputs_engine), used before auto-detect has settled
        # on one instrument: every channel listed here is summed into
        # `mono` instead of just monitor_channel, and every extra synth
        # (one per connected MIDI keyboard) is mixed in on top. Never set
        # on an engine that records anything — a sum of every input isn't
        # a take.
        self.monitor_channels = monitor_channels
        self.extra_synths = extra_synths or []
        # 0-based input channels recorded raw beside the session recording,
        # each to its own file on the same timeline: the other mics on a
        # mic'd instrument's interface (audio/stereo_pair.py), one of which
        # may be a second mic on it. Never monitored.
        self.side_channels = list(side_channels or [])
        self.side_recorders: dict[int, Recorder] = {}

        self.recorder: Recorder | None = None
        self.session_recorder: Recorder | None = None
        self.mix_recorder: Recorder | None = None
        # The same mix without the backing track (copyrighted): what's ever
        # published from the session (the vault's edit.py), as the live
        # stream gets it (_stream_sink).
        self.clean_mix_recorder: Recorder | None = None
        # Frames captured into the session recording so far — the timeline
        # every session-log event position refers to. Counted here in the
        # callback (single writer) rather than read from the Recorder, whose
        # frames_written lags behind by whatever its writer thread hasn't
        # drained yet.
        self._session_frames: int = 0
        self.mixer = Mixer(sample_rate)
        # Sync clicks through the speakers when they're quiet (audio/
        # sync_click.py) — only with the split, and only while a session
        # records (its timeline is what they're logged on).
        self.clicks = None
        if sync_clicks and self.speaker_channels:
            from .sync_click import ClickScheduler
            self.clicks = ClickScheduler(sample_rate)
        self.compressor = Compressor(sample_rate, compressor_settings)
        self._stream: sd.Stream | None = None
        self._running = False
        self._dropouts = 0  # see _report_dropouts
        # Callback timing, measured here because PortAudio's CoreAudio
        # backend often doesn't raise output_underflow when the callback
        # misses its deadline — an audible click with nothing counted in
        # _dropouts. Per report window (see _report_dropouts): blocks that
        # arrived late (gap since the previous callback well over one
        # block period — the thread was starved, e.g. waiting on the GIL)
        # or ran slow (the callback's own work ate most of the budget),
        # plus the worst of each. Single writer (the callback); the
        # reporter just reads and resets, a lost update is harmless.
        self._last_cb_start = 0.0
        self._late_blocks = 0
        self._slow_blocks = 0
        self._worst_gap = 0.0
        self._worst_dur = 0.0
        self._peak_level: float = 0.0
        self._backing_peak_level: float = 0.0
        # The input's level, block by block, for level_watch.py (watching
        # for a gain set too high or low while a session records): each
        # block's peak and mean square in a ring, and every sample that's
        # hit full scale counted. Single writer (the callback).
        self._levels_peak = np.zeros(_LEVEL_RING, dtype=np.float32)
        self._levels_ms = np.zeros(_LEVEL_RING, dtype=np.float32)
        self._levels_count = 0
        self._clipped_samples = 0
        # A spoken cue (level_watch.py's "Clipping detected") playing into
        # the headphones only: [samples, position], or None.
        self._cue: list | None = None
        self._on_song_end: Callable[[], None] | None = None
        self._stream_sink: Callable[[np.ndarray], None] | None = None
        self._instrument_sink: Callable[[np.ndarray], None] | None = None
        # Extra consumers of the raw, full multi-channel `indata` block —
        # see add_input_sink. A tuple, replaced wholesale (never mutated in
        # place), so the callback can iterate it without a lock.
        self._input_sinks: tuple = ()
        # mark_playback_start's pending marker: an object whose `frame` the
        # callback sets once the mixer really plays from 0.
        self._pending_start: object | None = None
        # Glitches while a session records, on its timeline: (frame, what).
        # A dropout can shift the input against the output for the rest of
        # the session, so the takes they land in are flagged (splicer.py).
        self._glitches: list[tuple[int, str]] = []

    @property
    def peak_level(self) -> float:
        return self._peak_level

    @property
    def clipped_samples(self) -> int:
        """Input samples at full scale (CLIP_LEVEL) since the engine started."""
        return self._clipped_samples

    def level_history(self, seconds: float) -> tuple[np.ndarray, np.ndarray]:
        """The input's last `seconds` (at most the ring's), block by block:
        (peaks, mean squares), oldest first."""
        blocks = max(1, int(seconds * self.sample_rate / max(1, self.buffer_size)))
        count = self._levels_count
        n = min(blocks, count, _LEVEL_RING)
        idx = (np.arange(count - n, count) % _LEVEL_RING) if n else np.zeros(0, dtype=int)
        return self._levels_peak[idx].copy(), self._levels_ms[idx].copy()

    @property
    def level_blocks(self) -> int:
        """Blocks measured so far (level_history's), to tell new ones from old."""
        return self._levels_count

    def play_cue(self, samples: np.ndarray) -> None:
        """Play mono float32 `samples` (at this engine's rate) into the
        headphones, once, over whatever else is playing there."""
        self._cue = [np.asarray(samples, dtype=np.float32).reshape(-1), 0]

    @property
    def backing_peak_level(self) -> float:
        return self._backing_peak_level

    def set_on_song_end(self, callback: Callable[[], None] | None) -> None:
        """Set callback invoked when mixer reaches end of backing track."""
        self._on_song_end = callback

    def set_stream_sink(self, sink: Callable[[np.ndarray], None] | None) -> None:
        """Live-safe set/clear of an extra consumer of the full production
        mix (see _callback's full_mix) — used by live streaming
        (phone_camera/vault_stream.py's VaultStream) to get the same audio
        mix_recorder writes to disk, sent live too. sink is called
        from this callback's own realtime thread, so it must not block."""
        self._stream_sink = sink

    def set_instrument_sink(self, sink: Callable[[np.ndarray], None] | None) -> None:
        """Live-safe set/clear of an extra consumer of the raw captured
        instrument input (see _callback's mono — the same signal
        session_recorder/recorder write to disk and _peak_level is
        computed from) — used by the realtime instrument classifier
        (audio/instrument_classifier.py) to see exactly what's being
        recorded. Called from this callback's own realtime thread, so —
        same requirement as set_stream_sink — it must not block; the
        classifier itself only does cheap work here and defers the actual
        analysis to a background thread."""
        self._instrument_sink = sink

    def add_input_sink(self, sink: Callable[[np.ndarray, int, object, object], None]) -> None:
        """Live-safe: also hand every raw input block (all channels, before
        anything else touches it) to `sink`, with the same (indata, frames,
        time_info, status) signature an sd.InputStream callback gets. Lets
        auto-detect's classifiers listen through this engine's stream
        instead of opening a second stream on the same device — which
        PortAudio's macOS backend can't do: both streams die with
        "PaMacCore (AUHAL) err=-50" (confirmed on the Scarlett 4i4). Called
        from the realtime thread, so `sink` must not block."""
        self._input_sinks = self._input_sinks + (sink,)

    def remove_input_sink(self, sink: Callable[[np.ndarray, int, object, object], None]) -> None:
        self._input_sinks = tuple(s for s in self._input_sinks if s is not sink)

    def set_compressor_settings(self, settings: CompressorSettings) -> None:
        """Swap in new compressor settings, live — safe to call from any
        thread; the audio callback reads self.compressor.settings once per
        block, so this takes effect on the very next block."""
        self.compressor.settings = settings

    def set_monitor_instrument(self, enabled: bool) -> None:
        """Toggle whether the instrument is included in the live headphone
        mix — live-safe the same way set_compressor_settings() is (the
        callback reads self.monitor_instrument once per block)."""
        self.monitor_instrument = enabled

    def set_instrument_volume(self, volume: float) -> None:
        """Adjust the instrument's live monitor gain — live-safe the same
        way set_compressor_settings() is (the callback reads
        self.instrument_volume once per block). Unlike the hardware direct
        monitor fader (scarlett2_direct_monitor.py), this is plain software
        gain applied before the final clip, so it's free to go above unity."""
        self.instrument_volume = volume

    def mark_playback_start(self, marker: object) -> None:
        """Set `marker.frame` to the session-timeline frame (session.flac)
        whose input block was captured in the same callback that played
        the mixer's position 0 — call just before mixer.reset()/
        set_playing(True). Exact, unlike reading session_frames from this
        (non-audio) thread, which is off by up to a block depending on
        where the callback happens to be. Measured round-trip latency
        (audio/latency_measure.py) is relative to this same point, so a
        take cut from here plus that latency lines up with the backing."""
        self._pending_start = marker

    def request_sync_click(self) -> None:
        """A sync click through the speakers at the next block, if this
        engine plays them (the speaker split, with sync clicks on): see
        ClickScheduler.request."""
        if self.clicks is not None:
            self.clicks.request()

    def _note_glitch(self, what: str) -> None:
        if self.session_recorder is not None and len(self._glitches) < 1000:
            self._glitches.append((self._session_frames, what))

    @property
    def session_glitches(self) -> list[tuple[int, str]]:
        """Dropouts and badly late callbacks since the session recording
        started: (frame on its timeline, what)."""
        return list(self._glitches)

    @property
    def reported_latency_frames(self) -> tuple[int, int]:
        """(input, output) latency of the running stream as PortAudio
        reports it, in frames — an estimate (it misses some converter and
        driver delays); audio/latency_measure.py measures the real round
        trip. (0, 0) when not running."""
        stream = self._stream
        if stream is None:
            return (0, 0)
        try:
            lat_in, lat_out = stream.latency
        except (TypeError, ValueError, AttributeError):
            return (0, 0)
        return (round(lat_in * self.sample_rate), round(lat_out * self.sample_rate))

    def start_session_recording(self, output_path: Path, side_paths: dict[int, Path] | None = None) -> None:
        """Start the continuous session-level recorder, and with
        `side_paths` (0-based channel -> file, from self.side_channels) one
        beside it for each of those inputs."""
        self._session_frames = 0
        self._glitches = []
        if self.clicks is not None:
            self.clicks.reset()
        sides = {}
        for ch, path in (side_paths or {}).items():
            rec = Recorder(path, self.sample_rate, 1)
            rec.start()
            sides[ch] = rec
        self.side_recorders = sides
        self.session_recorder = Recorder(output_path, self.sample_rate, 1)
        self.session_recorder.start()

    def stop_session_recording(self) -> None:
        """Stop the continuous session-level recorder."""
        if self.session_recorder:
            self.session_recorder.stop()
            self.session_recorder = None
        sides, self.side_recorders = self.side_recorders, {}
        for rec in sides.values():
            rec.stop()

    def start_mix_recording(self, output_path: Path, clean_path: Path | None = None) -> None:
        """Start recording the full monitor mix (backing track + input), for
        muxing with a session video recording, and with `clean_path` the
        same without the backing track, on the same timeline."""
        if clean_path is not None:
            clean = Recorder(clean_path, self.sample_rate, self.mix_channels)
            clean.start()
            self.clean_mix_recorder = clean
        self.mix_recorder = Recorder(output_path, self.sample_rate, self.mix_channels)
        self.mix_recorder.start()

    def stop_mix_recording(self) -> None:
        """Stop the monitor-mix recorders."""
        if self.mix_recorder:
            self.mix_recorder.stop()
            self.mix_recorder = None
        if self.clean_mix_recorder:
            self.clean_mix_recorder.stop()
            self.clean_mix_recorder = None

    def start_recording(self, output_path: Path) -> None:
        """Create and start the per-take recorder."""
        self.recorder = Recorder(output_path, self.sample_rate, 1)
        self.recorder.start()

    def stop_recording(self) -> None:
        """Stop the per-take recorder."""
        if self.recorder:
            rec = self.recorder
            self.recorder = None  # cut off callback writes before flushing
            rec.stop()

    def _callback(
        self,
        indata: np.ndarray,
        outdata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        """Audio stream callback — runs in real-time audio thread."""
        cb_start = time.perf_counter()
        try:
            self._process_block(indata, outdata, frames, time_info, status)
        finally:
            budget = frames / self.sample_rate
            cb_end = time.perf_counter()
            dur = cb_end - cb_start
            if self._last_cb_start:
                gap = cb_start - self._last_cb_start
                if gap > self._worst_gap:
                    self._worst_gap = gap
                if gap > 1.6 * budget:
                    self._late_blocks += 1
                if gap > 3 * budget:
                    # More than any device buffer absorbs (merely late
                    # blocks, up to ~1.6x, are routine and harmless).
                    self._note_glitch(f"callback {gap * 1000:.0f} ms late")
            self._last_cb_start = cb_start
            if dur > self._worst_dur:
                self._worst_dur = dur
            if dur > 0.7 * budget:
                self._slow_blocks += 1

    def _process_block(
        self,
        indata: np.ndarray,
        outdata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        if status.output_underflow or status.input_overflow:
            self._dropouts += 1
            self._note_glitch("output underflow" if status.output_underflow else "input overflow")
        for sink in self._input_sinks:
            sink(indata, frames, time_info, status)
        # Capture mono input from the instrument's channel — or, for a
        # MIDI-driven instrument, synthesize it fresh for this block
        # instead (indata's actual contents are never touched in that
        # case; see self.synth's docstring above).
        synth_mono = None
        if self.synth is not None:
            mono = self.synth.render(frames)
        elif self.monitor_channels is not None:
            mono = np.zeros((frames, 1), dtype=np.float32)
            for ch in self.monitor_channels:
                if ch < indata.shape[1]:
                    mono += indata[:, ch:ch+1]
        else:
            ch = self.monitor_channel
            mono = indata[:, ch:ch+1].copy()
        if self.extra_synths:
            synth_mono = np.zeros((frames, 1), dtype=np.float32)
            for extra in self.extra_synths:
                synth_mono += extra.render(frames)
            mono = mono + synth_mono

        # Record RAW input to disk — never through the compressor. Only
        # what's actually monitored/played back (below) reflects it; a
        # take file on disk always stays exactly what came off the input,
        # so backend.py's get_take_playback_path/Mixer.add_source can apply whatever
        # that take's own instrument-label compressor settings currently
        # are at listen time, rather than whatever was baked in the day it
        # was recorded.
        if self.session_recorder:
            self.session_recorder.write(mono)
            self._session_frames += len(mono)
            for ch, rec in self.side_recorders.items():
                rec.write(indata[:, ch:ch+1] if ch < indata.shape[1] else np.zeros_like(mono))
        if self.recorder:
            self.recorder.write(mono)

        # Update peak level for VU meter — reflects the raw input actually
        # being captured, same reasoning as recording it raw above.
        level = np.abs(mono)
        self._peak_level = float(np.max(level))
        if self.synth is None:  # a synth's level is its own, not a gain knob's
            i = self._levels_count % _LEVEL_RING
            self._levels_peak[i] = self._peak_level
            self._levels_ms[i] = float(np.dot(mono[:, 0], mono[:, 0])) / max(1, frames)
            self._levels_count += 1
            if self._peak_level >= CLIP_LEVEL:
                self._clipped_samples += int(np.count_nonzero(level >= CLIP_LEVEL))
        if self._instrument_sink:
            self._instrument_sink(mono)

        # Everything from here on is what gets *heard* (headphones, the
        # produced video's mix, the live stream) — this is where the
        # compressor (this instrument's own label — see backend.py's
        # AudioEngine construction sites) actually applies.
        compressed_mono = self.compressor.process(mono)

        # Playback output: mix backing track + input monitoring
        mix_position = self.mixer.position  # captured before read() advances it — see stream_mix below
        mix = self.mixer.read(frames)  # always stereo, shape (frames, 2)
        pending = self._pending_start
        if pending is not None and self.session_recorder is not None and self.mixer.position == frames:
            # This read began at position 0 and played (see mark_playback_start).
            self._pending_start = None
            pending.frame = self._session_frames - frames
        self._backing_peak_level = float(np.max(np.abs(mix)))

        # The full production mix (backing/takes + instrument), shaped to
        # match this stream's actual output_channels — what mix_recorder
        # captures regardless of monitor_instrument, since it becomes the
        # produced video's "Mix" audio track and always needs the
        # instrument in it, even when Recording Monitoring keeps it out of
        # the live headphone feed sent to outdata below.
        monitor_mono = compressed_mono * self.instrument_volume
        if self.mix_channels == 2:
            full_mix = mix.copy()
            full_mix[:, 0] += monitor_mono[:, 0]
            full_mix[:, 1] += monitor_mono[:, 0]
        else:
            full_mix = mix[:, :1] + monitor_mono
        np.clip(full_mix, -1.0, 1.0, out=full_mix)

        # A synth has no hardware direct-monitor path, so "recording"
        # monitoring mode (monitor_instrument False) would leave a MIDI
        # keyboard silent — it's always kept in the live feed instead.
        # `instrument_out`: the part of `heard` that's the instrument (what
        # the speakers play, with the split); None: none of it is (the
        # audio interface's direct monitor plays it instead).
        if self.monitor_instrument or self.synth is not None:
            heard, instrument_out = full_mix, monitor_mono
        elif synth_mono is not None:
            instrument_out = synth_mono * self.instrument_volume
            heard = mix[:, :self.mix_channels].copy()
            heard += instrument_out
            np.clip(heard, -1.0, 1.0, out=heard)
        else:
            heard, instrument_out = mix[:, :self.mix_channels], None

        cue = self._cue
        if cue is not None:
            # Headphones only: never the recordings, the stream or the speakers.
            part = cue[0][cue[1]:cue[1] + frames]
            cue[1] += len(part)
            if len(part):
                heard = heard.copy()
                heard[:len(part)] += part[:, None]
                np.clip(heard, -1.0, 1.0, out=heard)
            if cue[1] >= len(cue[0]) and self._cue is cue:
                self._cue = None

        if self.speaker_channels is None:
            outdata[:] = heard
        else:
            outdata.fill(0.0)
            outdata[:, self.headphone_channels] = heard
            speaker = instrument_out if instrument_out is not None else np.zeros((frames, 1), dtype=np.float32)
            if self.clicks is not None and self.session_recorder is not None:
                click = self.clicks.process(speaker, self._session_frames - frames)
                if click is not None:
                    speaker = speaker + click
            outdata[:, self.speaker_channels] = np.clip(speaker, -1.0, 1.0)

        if self.mix_recorder:
            self.mix_recorder.write(full_mix)
        if self._stream_sink or self.clean_mix_recorder:
            # The live stream never gets the backing track — only the
            # instrument being recorded now, mixed with previously
            # recorded takes of other instruments — even though it's still
            # in the musician's headphones (outdata, above) and in the
            # produced video (mix_recorder, above). Built from the same
            # [mix_position, mix_position+frames) window mixer.read()
            # above just advanced past, via read_excluding() rather than a
            # second read() call, which would double-advance playback
            # position.
            stream_mix = self.mixer.read_excluding(mix_position, frames, exclude={"backing"})
            if self.mix_channels == 2:
                stream_mix[:, 0] += monitor_mono[:, 0]
                stream_mix[:, 1] += monitor_mono[:, 0]
            else:
                stream_mix = stream_mix[:, :1] + monitor_mono
            np.clip(stream_mix, -1.0, 1.0, out=stream_mix)
            if self.clean_mix_recorder:
                self.clean_mix_recorder.write(stream_mix)
            if self._stream_sink:
                self._stream_sink(stream_mix)

        # Check if song ended
        if self.mixer.is_playing and self.mixer.is_finished:
            self.mixer.set_playing(False)
            if self._on_song_end:
                # Fire callback from a separate thread to avoid blocking audio
                threading.Thread(target=self._on_song_end, daemon=True).start()

    def start(self) -> None:
        """Start the audio stream."""
        if self._running:
            return
        # Compute latency from buffer size for minimal delay
        latency = self.buffer_size / self.sample_rate
        from .stream_guard import close_stream, keep_alive
        self._stream = keep_alive(sd.Stream(
            samplerate=self.sample_rate,
            blocksize=self.buffer_size,
            device=(self.input_device, self.output_device),
            channels=(self.input_channels, self.output_channels),
            dtype="float32",
            latency=latency,
            callback=self._callback,
            extra_settings=match_device_rate_settings(sd),
        ))
        try:
            self._stream.start()
        except BaseException:
            stream, self._stream = self._stream, None
            close_stream(stream)
            raise
        self._running = True
        threading.Thread(target=self._report_dropouts, name="audio-dropouts", daemon=True).start()

    def _report_dropouts(self) -> None:
        """Log audio dropouts (buffer under/overflows — the callback missing
        its deadline) to stdout, the server log, at most every few
        seconds — so "it sounded glitchy" can be told apart from a
        dropout vs. something in the audio itself."""
        reported = self._dropouts
        budget_ms = self.buffer_size / self.sample_rate * 1000
        while self._running:
            time.sleep(_DROPOUT_REPORT_SECONDS)
            late, slow = self._late_blocks, self._slow_blocks
            if late or slow:
                print(
                    f"[{time.strftime('%H:%M:%S')}] Audio callback timing over the last "
                    f"{_DROPOUT_REPORT_SECONDS:.0f}s: {late} late block(s) (worst gap "
                    f"{self._worst_gap * 1000:.1f} ms), {slow} slow block(s) (worst "
                    f"{self._worst_dur * 1000:.1f} ms), budget {budget_ms:.1f} ms per block.",
                    flush=True,
                )
            self._late_blocks = self._slow_blocks = 0
            self._worst_gap = self._worst_dur = 0.0
            count = self._dropouts
            if count != reported:
                print(
                    f"[{time.strftime('%H:%M:%S')}] Audio dropouts: {count - reported} in the last "
                    f"{_DROPOUT_REPORT_SECONDS:.0f}s ({count} since the stream started).",
                    flush=True,
                )
                reported = count

    def stop(self) -> None:
        """Stop the audio stream and all recorders."""
        from .stream_guard import close_stream
        self._running = False
        # Taken off self first, so a second stop() (another thread) finds
        # nothing to do; close_stream keeps its callback alive until
        # PortAudio has really let go of it (see stream_guard.py).
        stream, self._stream = self._stream, None
        try:
            if stream is not None:
                close_stream(stream)
        finally:
            self.stop_recording()
            self.stop_session_recording()
            self.stop_mix_recording()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def recording_elapsed(self) -> float:
        if self.recorder:
            return self.recorder.elapsed_seconds
        return 0.0

    @property
    def sync_click_frames(self) -> list[int]:
        """Where each sync click started, on the session's timeline."""
        return list(self.clicks.frames) if self.clicks is not None else []

    @property
    def session_frames(self) -> int:
        """Current position (in captured frames) on the session recording's
        timeline — what session-log events are stamped with."""
        return self._session_frames
