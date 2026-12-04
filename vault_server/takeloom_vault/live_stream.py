"""The live stream, from the vault.

It used to come from the recording node (takeloom/video/stream_switcher.py
on the Mac Mini), over the node's Wi-Fi: every phone's live feed in, the
stream out. Now the phones' live feeds already come here (camera_hub.py),
and the vault is wired to the router, so the stream goes out from here and
the node only sends its live mix up: one small audio stream.

A node streaming a session opens a connection of its own to the camera
hub (role "stream", takeloom/phone_camera/vault_stream.py its other end):

    node -> vault  {"kind": "hello", "role": "stream", "token", "client_name",
                    "session_id", "targets": [rtmp url, ...], "sample_rate",
                    "channels", "width", "bitrate_kbps", "program": camera_device,
                    "labels": {camera_device: name}, "footer": [part, ...], "song"}
    vault -> node  {"kind": "stream_ack", "ok", "error"?}
                   {"kind": "stream_status", "status", "active"}
    node -> vault  FRAME_AUDIO: 8-byte BE capture time (ns, on the vault's
                   clock) + interleaved little-endian int16 PCM
                   {"kind": "program", "camera": camera_device}
                   {"kind": "footer", "parts": [...], "song": name|null}
                   {"kind": "playback", "song", "playing", "position_s", "at_ns" (the
                    vault's clock), "takes": [{"label", "filename", "offset_s"}]}:
                    what the node's playing, for the insets (insets.py)
                   {"kind": "stop"}

One ffmpeg makes the stream, as the node's switcher did: its video input
is MJPEG frames on stdin, its audio the node's mix through a FIFO. Every
phone's live H.264 is decoded here to stream-size MJPEG (one ffmpeg each);
only the program camera's frames are written through, so switching is
instant. A camera that isn't a phone here (a webcam on the node) can't be
shown: the picture holds on the last phone.

The vault's own clock paces the stream (_pace): every 1/30 s, one frame
(the program camera's latest, composed) and exactly 1/30 s of sound go
to ffmpeg, so what comes out is always as long as the session and in
sync, whatever the network does. The node's sound waits in a buffer
(_AudioBuffer) as long as the program camera's frames arrive later than
it (measured when the stream starts), so they line up; a gap in it (the
node's link stalled) is silence, not a stall: once ffmpeg's pace was
the node's audio's, and a laptop on Wi-Fi sending a quarter of it made a
dry run of an 8 1/2 minute session 99 s long. How much arrived, was
filled in and was dropped is logged (_health), with what the node says
it dropped before sending (its playback messages' "audio_dropped_s").

While a song plays, the other instruments' takes of it are drawn over the
picture, each in its own box (insets.py; the boxes are the Streaming
page's, streaming.py).

With more than one phone, the stream switches between them by itself
(the Streaming page's "auto_switch", streaming.py): it stays on a camera
for a random while between switch_min_s and switch_max_s, then goes to
the one shown longest ago, crossfading over transition_s (every switch
does, the node's own picks too). A camera that's stopped sending is left
at once. A pick from the node (the Cameras or Streaming page, the
recording node itself) is held for a while like any other before it's
switched away from. The node isn't told: what's on the stream is this
vault's to say (camera_hub.py's streams()).

A small, slow copy of what goes out (PREVIEW_WIDTH, every PREVIEW_EVERY_S)
is kept for the Streaming page (GET /streaming/preview.jpg), so it can be
watched from a browser without taking the stream's bandwidth.

A dry run (the Streaming page's, streaming.py's "dry_run") makes the whole
stream but sends it nowhere: it's recorded into the session's folder as
DRY_RUN_FILE instead.

The on-screen credits (credits.py: musician, "title", album, instrument, in
the lower left, as on MTV) are drawn the same way, from the "playback"
message, for the first and last seconds of each song (the Streaming page
says how many, and can turn them off). The node's "footer" messages are
still taken, but only its first part (the musician) is used, for a node
too old to say it in "playback".
"""

from __future__ import annotations

import os
import queue
import random
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

FRAME_AUDIO = 5
_FOOTER_FILE = "footer.txt"
SEPARATOR = "   •   "  # footer.py's
PREVIEW_WIDTH = 480
PREVIEW_EVERY_S = 1.0
DRY_RUN_FILE = "stream_dry_run.mp4"
_SOURCE_RESOLUTION_WIDTH = 1920
DEVICE_PREFIX = "takeloom-camera:"


def read_jpeg_frames(stream, on_frame: Callable[[bytes], None]) -> None:
    """takeloom/video/mjpeg.py's: split ffmpeg's MJPEG output into JPEGs."""
    buf = b""
    try:
        while True:
            chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
            if not chunk:
                return
            buf += chunk
            while True:
                start = buf.find(b"\xff\xd8")
                if start == -1:
                    buf = b""
                    break
                end = buf.find(b"\xff\xd9", start + 2)
                if end == -1:
                    if start > 0:
                        buf = buf[start:]
                    break
                frame, buf = buf[start:end + 2], buf[end + 2:]
                try:
                    on_frame(frame)
                except Exception:  # noqa: BLE001
                    pass
    except (OSError, ValueError):
        pass


def _black_jpeg(width: int, height: int) -> bytes:
    result = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={width}x{height}",
                             "-frames:v", "1", "-f", "mjpeg", "-"], capture_output=True)
    return result.stdout


class _PhoneDecoder:
    """One phone's live H.264, decoded to stream-size MJPEG frames."""

    def __init__(self, width: int, on_frame: Callable[[bytes], None]) -> None:
        self._proc = subprocess.Popen(
            # Decoding starts on the first frames, not after a probe's worth.
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay",
             "-probesize", "32768", "-analyzeduration", "0", "-thread_type", "slice",
             "-f", "h264", "-i", "pipe:0", "-vf", f"scale={width}:-2", "-f", "mjpeg", "-q:v", "3", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        self._queue: queue.Queue = queue.Queue(maxsize=120)
        self._started = False
        threading.Thread(target=read_jpeg_frames, args=(self._proc.stdout, on_frame), daemon=True).start()
        threading.Thread(target=self._write, daemon=True).start()

    def push(self, pts_ns: int, keyframe: bool, data: bytes) -> None:
        if not self._started:
            if not keyframe:
                return
            self._started = True
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            self._started = False  # behind: start again at the next keyframe

    def _write(self) -> None:
        try:
            while True:
                data = self._queue.get()
                if data is None:
                    return
                self._proc.stdin.write(data)
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                self._proc.stdin.close()
            except OSError:
                pass

    def stop(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        try:
            self._proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._proc.kill()


class _AudioBuffer:
    """The node's sound, waiting to be paced out (LiveStream._pace): `take`
    always returns exactly what it's asked for, silence where nothing's
    come. It's kept about `target_s` deep (the audio's delay, see the
    module docstring): a backlog well past that (the node caught up after
    a stall) is dropped back to it, so the delay never grows."""

    def __init__(self, sample_rate: int, channels: int, target_s: float) -> None:
        self.bytes_per_s = sample_rate * channels * 2
        self.frame_bytes = channels * 2
        self.target = int(target_s * sample_rate) * self.frame_bytes
        self._buf = bytearray(self.target)  # the delay, as silence
        self._lock = threading.Lock()
        self._started = False
        self.received = self.filled = self.dropped = 0  # bytes

    def push(self, pcm: bytes) -> None:
        pcm = pcm[:len(pcm) - len(pcm) % self.frame_bytes]
        with self._lock:
            self._buf += pcm
            self.received += len(pcm)
            self._started = True
            excess = len(self._buf) - self.target - self.bytes_per_s // 2
            if excess > 0:
                cut = len(self._buf) - self.target
                cut -= cut % self.frame_bytes
                del self._buf[:cut]
                self.dropped += cut

    def take(self, n: int) -> bytes:
        with self._lock:
            out = bytes(self._buf[:n])
            del self._buf[:n]
            if len(out) < n and self._started:
                self.filled += n - len(out)
        return out + bytes(n - len(out))


class _Writer:
    """Bytes into one of ffmpeg's inputs from a thread of its own, so the
    pacer never blocks on it: `put` returns False if ffmpeg's that far
    behind (the queue's full)."""

    def __init__(self, open_fn: Callable[[], object | None], depth: int) -> None:
        self._open = open_fn
        self._queue: queue.Queue = queue.Queue(maxsize=depth)
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def full(self) -> bool:
        return self._queue.full()

    def put(self, data: bytes) -> None:
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            pass

    def _run(self) -> None:
        out = self._open()
        if out is None:
            return
        try:
            while not self._stop.is_set():
                try:
                    data = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                if data is None:
                    break
                out.write(data)
                out.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                out.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass


def _open_fifo(path: Path, stop: threading.Event, timeout_s: float = 15.0):
    """`path` for writing once ffmpeg has it open for reading (it opens
    its inputs one by one), or None."""
    deadline = time.monotonic() + timeout_s
    while not stop.is_set() and time.monotonic() < deadline:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            stop.wait(0.05)
            continue
        os.set_blocking(fd, True)
        return os.fdopen(fd, "wb", buffering=0)
    return None


class LiveStream:
    def __init__(self, hub, vault, hello: dict, log: Callable[[str], None],
                 status: Callable[[str, bool], None]) -> None:
        self.hub = hub
        self.vault = vault
        self.session_id = str(hello.get("session_id") or "")
        self.targets = [str(t) for t in hello.get("targets") or [] if str(t).startswith(("rtmp://", "rtmps://"))]
        self.sample_rate = int(hello.get("sample_rate") or 48000)
        self.channels = int(hello.get("channels") or 2)
        width = int(hello.get("width") or 0)
        self.width = width if width > 0 else _SOURCE_RESOLUTION_WIDTH
        self.height = round(self.width * 9 / 16 / 2) * 2
        self.bitrate = int(hello.get("bitrate_kbps") or 3000)
        self.framerate = 30
        self.labels = {str(k): str(v) for k, v in (hello.get("labels") or {}).items()}
        self._program = str(hello.get("program") or "")
        self._footer_parts = [str(p) for p in hello.get("footer") or []]
        self._song = hello.get("song")
        self._log = log
        self._status = status
        self._lock = threading.Lock()
        self._latest: dict[str, bytes] = {}
        self._decoders: dict[str, _PhoneDecoder] = {}
        self._stopping = threading.Event()
        self._dir = Path(tempfile.mkdtemp(prefix="takeloom-vault-stream-"))
        self._audio: _AudioBuffer | None = None
        self._video_out: _Writer | None = None
        self._audio_out: _Writer | None = None
        self._ticks = self._behind = self._skipped = 0
        self._node_dropped_s = 0.0
        self._proc: subprocess.Popen | None = None
        self.audio_latency_ns: int | None = None
        self.preview = b""
        self._latest_at: dict[str, float] = {}   # phone -> when its last frame came
        self._shown_at: dict[str, float] = {}    # phone -> when it was last put on
        self._transition: tuple[str, float, float] | None = None  # (from phone, start, length)
        self._switch_at = time.monotonic() + 10.0
        self._switching = {"auto_switch": True, "switch_min_s": 8.0, "switch_max_s": 20.0, "transition_s": 0.8}
        if self._phone(self._program):
            self._shown_at[self._phone(self._program)] = time.monotonic()
        self._preview_at = 0.0
        self.dry_run = False
        from .insets import Insets
        self.insets = Insets(vault, log)
        from .credits import Overlay
        self.credits = Overlay()
        self._credits_key: tuple | None = None
        self._warned_pil = False
        self._video_latency_ns = 0
        self._latency_checked = 0.0

    # --- the program camera and the footer ---

    def _phone(self, device: str) -> str:
        return device[len(DEVICE_PREFIX):] if device.startswith(DEVICE_PREFIX) else ""

    def set_program(self, device: str) -> None:
        """Put `device` on the stream, crossfading from what's on now."""
        now = time.monotonic()
        with self._lock:
            old = self._phone(self._program)
            if device == self._program:
                return
            self._program = device
            new = self._phone(device)
            fade = float(self._switching.get("transition_s") or 0.0)
            if old and new and old in self._latest and fade > 0:
                self._transition = (old, now, fade)
            if new:
                self._shown_at[new] = now
            self._switch_at = now + self._dwell()
        self._write_footer()

    @property
    def program_device(self) -> str:
        with self._lock:
            return self._program

    # --- switching by itself ---

    def _dwell(self) -> float:
        lo = float(self._switching.get("switch_min_s") or 8.0)
        hi = max(lo, float(self._switching.get("switch_max_s") or lo))
        return random.uniform(lo, hi)

    def _direct(self) -> None:
        """Every so often, another camera: see the module docstring."""
        from .streaming import load
        checked = 0.0
        while not self._stopping.wait(0.25):
            now = time.monotonic()
            if now - checked > 2.0:
                checked = now
                settings = load(self.vault.root)[0]
                with self._lock:
                    self._switching = {k: settings[k] for k in self._switching}
            with self._lock:
                live = [d for d, at in self._latest_at.items() if now - at < 1.5]
                current = self._phone(self._program)
                auto = self._switching["auto_switch"]
                due = now >= self._switch_at
            gone = current not in live
            if not live or (not gone and not (auto and due)):
                continue
            others = [d for d in live if d != current]
            if not others:
                with self._lock:
                    self._switch_at = now + self._dwell()
                continue
            oldest = min(self._shown_at.get(d, 0.0) for d in others)
            pick = random.choice([d for d in others if self._shown_at.get(d, 0.0) == oldest])
            self.set_program(DEVICE_PREFIX + pick)

    def set_footer(self, parts: list[str], song: str | None) -> None:
        with self._lock:
            self._footer_parts, self._song = [str(p) for p in parts], song
        self._write_footer()

    def _footer_text(self) -> str:
        from .completed import working_titles
        with self._lock:
            parts, song, program = list(self._footer_parts), self._song, self._program
        title = working_titles(self.vault.root).get(song) if song else None
        if title:
            parts = [title if p == song else p for p in parts]
        return SEPARATOR.join(p for p in [*parts, self.labels.get(program, "")] if p)

    def _write_footer(self) -> None:
        tmp = self._dir / (_FOOTER_FILE + ".tmp")
        try:
            tmp.write_text(self._footer_text() or " ")
            os.replace(tmp, self._dir / _FOOTER_FILE)  # whole, never in place: ffmpeg rereads it every frame
        except OSError:
            pass

    def set_playback(self, msg: dict) -> None:
        if msg.get("audio_dropped_s") is not None:
            try:
                self._node_dropped_s = float(msg["audio_dropped_s"])
            except (TypeError, ValueError):
                pass
        self.insets.set_playback(msg)
        self._set_credits(msg)

    def _set_credits(self, msg: dict) -> None:
        from . import credits, streaming
        from .completed import working_titles
        settings, _ = streaming.load(self.vault.root)
        song = msg.get("song")
        with self._lock:
            musician = str(msg.get("musician") or (self._footer_parts[0] if self._footer_parts else ""))
        duration = msg.get("duration_s")
        key = (song, musician, msg.get("album"), msg.get("instrument"), duration,
               settings.get("footer", True), settings["credits_seconds"])
        if key == self._credits_key:
            return
        self._credits_key = key
        if not song or not settings.get("footer", True):
            self.credits.set(None, [])
            return
        title = working_titles(self.vault.root).get(song) or song
        block = credits.lines(musician, title, str(msg.get("album") or ""), str(msg.get("instrument") or ""))
        # In song time: going back to the start brings them up again.
        self.credits.set(block, credits.windows(0.0, float(duration) if duration else None,
                                                settings["credits_seconds"]))

    def _fading(self) -> tuple[bytes, float] | None:
        """(the camera being faded from's latest frame, how far in: 0..1,
        eased) while a crossfade's under way, else None."""
        with self._lock:
            t = self._transition
            if t is None:
                return None
            old, start, length = t
            done = (time.monotonic() - start) / length
            frame = self._latest.get(old)
            if done >= 1.0 or frame is None:
                self._transition = None
                return None
        return frame, done * done * (3 - 2 * done)  # smoothstep

    def _compose(self, jpeg: bytes) -> bytes:
        """The program camera's frame with the insets and the credits drawn
        on it, or untouched when neither is up."""
        song_t = self.insets.song_time(self._program_latency_ns())
        pairs = self.insets.wanted(song_t) if song_t is not None else []
        credits_up = song_t is not None and self.credits.alpha_at(song_t) > 0
        fading = self._fading()
        if not pairs and not credits_up and fading is None:
            return jpeg
        from .insets import available
        if not available():
            if not self._warned_pil:
                self._warned_pil = True
                self._log("Stream insets, credits and crossfades need Pillow (pip install pillow in the vault's environment)")
            return jpeg
        import io
        from PIL import Image
        try:
            base = Image.open(io.BytesIO(jpeg)).convert("RGB")
        except Exception:  # noqa: BLE001
            return jpeg
        drawn = False
        if fading is not None:
            old_jpeg, mix = fading
            try:
                old = Image.open(io.BytesIO(old_jpeg)).convert("RGB")
                if old.size != base.size:
                    old = old.resize(base.size)
                base = Image.blend(old, base, mix)
                drawn = True
            except Exception:  # noqa: BLE001 — a cut, then
                pass
        if pairs:
            drawn = self.insets.paint(base, pairs, song_t) or drawn
        if credits_up:
            out = self.credits.draw(base, song_t)
            if out is not None:
                base, drawn = out, True
        if not drawn:
            return jpeg
        buf = io.BytesIO()
        base.save(buf, "JPEG", quality=88)
        return buf.getvalue()

    # --- video ---

    def _program_latency_ns(self) -> int:
        """How late the program camera's frames get here (see start)."""
        now = time.monotonic()
        if now - self._latency_checked > 1.0:
            self._latency_checked = now
            phone = self._phone(self._program)
            cam = next((c for c in self.hub.cameras() if c["device_id"] == phone), None)
            self._video_latency_ns = int((cam or {}).get("live_latency_ns") or 0)
        return self._video_latency_ns

    def _on_phone_video(self, device_id: str, pts_ns: int, keyframe: bool, data: bytes) -> None:
        with self._lock:
            decoder = self._decoders.get(device_id)
            if decoder is None and not self._stopping.is_set():
                decoder = self._decoders[device_id] = _PhoneDecoder(
                    self.width, lambda jpeg, d=device_id: self._on_jpeg(d, jpeg))
        decoder.push(pts_ns, keyframe, data)

    def _on_jpeg(self, device_id: str, jpeg: bytes) -> None:
        with self._lock:
            self._latest[device_id] = jpeg
            self._latest_at[device_id] = time.monotonic()

    def _pace(self) -> None:
        """Every 1/30 s by this vault's clock: a frame and 1/30 s of sound
        to ffmpeg (see the module docstring)."""
        black = _black_jpeg(self.width, self.height)
        tick = 1.0 / self.framerate
        per_s = self._audio.bytes_per_s
        owed = 0.0  # sound bytes, fractional, carried between ticks
        started = last_health = next_t = time.monotonic()
        while not self._stopping.is_set():
            now = time.monotonic()
            if now < next_t:
                self._stopping.wait(next_t - now)
                continue
            if now - next_t > 1.0:
                # This thread was held up (it never should be): carry on from now.
                self._skipped += int((now - next_t) / tick)
                next_t = now
            next_t += tick
            with self._lock:
                frame = self._latest.get(self._phone(self._program)) or black
            try:
                frame = self._compose(frame)
            except Exception as e:  # noqa: BLE001 — never the stream for an inset
                self._log(f"Stream insets/credits: {type(e).__name__}: {e}")
            owed += per_s * tick
            n = int(owed) - int(owed) % self._audio.frame_bytes
            owed -= n
            pcm = self._audio.take(n)
            # Both or neither, so the sound never slips against the picture.
            if self._video_out.full() or self._audio_out.full():
                if now - started > 5.0:  # not while ffmpeg's still opening its inputs
                    self._behind += 1
            else:
                self._video_out.put(frame)
                self._audio_out.put(pcm)
            self._ticks += 1
            if now - self._preview_at >= PREVIEW_EVERY_S:
                self._preview_at = now
                self._make_preview(frame)
            if now - last_health >= 60.0:
                last_health = now
                self._health(final=False)

    def _health(self, final: bool) -> None:
        """A line in the log when something's amiss (every minute), and at
        the end always: how much of the node's sound arrived, was filled
        with silence or dropped, and whether ffmpeg kept up."""
        a = self._audio
        if a is None or not self._ticks:
            return
        secs = self._ticks / self.framerate
        got, filled, dropped = (x / a.bytes_per_s for x in (a.received, a.filled, a.dropped))
        bad = filled > 1.0 or dropped > 1.0 or self._behind or self._skipped or self._node_dropped_s > 1.0
        if not (final or bad):
            return
        self._log(f"Stream of {self.session_id} {'ended' if final else 'so far'}: {secs:.0f} s made; "
                  f"{got:.0f} s of the node's sound arrived ({got / secs * 100:.0f}%), "
                  f"{filled:.1f} s filled with silence, {dropped:.1f} s dropped (arrived late); "
                  f"the node dropped {self._node_dropped_s:.1f} s before sending"
                  + (f"; ffmpeg fell behind {self._behind} times" if self._behind else "")
                  + (f"; the pacer was held up {self._skipped} frames" if self._skipped else ""))

    def _make_preview(self, jpeg: bytes) -> None:
        """The Streaming page's copy of what's going out: small and rough."""
        from .insets import available
        if not available():
            self.preview = jpeg
            return
        import io
        from PIL import Image
        try:
            im = Image.open(io.BytesIO(jpeg))
            im.draft("RGB", (PREVIEW_WIDTH, PREVIEW_WIDTH))  # decoded at a fraction of its size: cheap
            im = im.convert("RGB")
            im.thumbnail((PREVIEW_WIDTH, PREVIEW_WIDTH))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=55)
            self.preview = buf.getvalue()
        except Exception:  # noqa: BLE001
            pass

    # --- audio ---

    def push_audio(self, payload: bytes) -> None:
        if len(payload) < 8 or self._audio is None:
            return
        (captured,) = struct.unpack_from(">q", payload)
        if captured:
            latency = time.monotonic_ns() - captured
            prev = self.audio_latency_ns
            self.audio_latency_ns = latency if prev is None else (prev * 15 + latency) // 16
        self._audio.push(payload[8:])

    # --- the stream ---

    def start(self) -> bool:
        from .streaming import load
        self.dry_run = bool(load(self.vault.root)[0].get("dry_run"))
        if not self.targets and not self.dry_run:
            self._status("No stream target (RTMP URL) was given.", False)
            return False
        self._write_footer()
        # How much later the program camera's frames get here than the
        # node's sound: the audio waits that long (see the docstring).
        cam = next((c for c in self.hub.cameras() if c["device_id"] == self._phone(self._program)), None)
        video_latency = (cam or {}).get("live_latency_ns") or 0
        delay_s = max(0.0, min(2.0, (video_latency - (self.audio_latency_ns or 0)) / 1e9))
        self._audio = _AudioBuffer(self.sample_rate, self.channels, max(delay_s, 0.08))
        fifo = self._dir / "audio.fifo"
        os.mkfifo(fifo)
        w, h, b = self.width, self.height, self.bitrate
        directory = self.vault.session_dir(self.session_id)
        if self.dry_run:
            directory.mkdir(parents=True, exist_ok=True)
            # Fragmented: whole up to wherever it stops.
            out = ["-f", "mp4", "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                   str(directory / DRY_RUN_FILE)]
        else:
            out = (["-f", "flv", self.targets[0]] if len(self.targets) == 1 else
                   ["-flags", "+global_header", "-f", "tee",
                    "|".join(f"[f=flv:onfail=ignore]{t}" for t in self.targets)])
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            # Paced here (_pace): a frame and its sound every 1/30 s, so plain
            # counts are their times.
            "-thread_queue_size", "512", "-f", "mjpeg", "-framerate", str(self.framerate), "-i", "pipe:0",
            "-thread_queue_size", "512",
            "-f", "s16le", "-ar", str(self.sample_rate), "-ac", str(self.channels), "-i", str(fifo),
            "-filter_complex",
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
            f"format=yuv420p[v]",
            "-map", "[v]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{b}k", "-maxrate", f"{b}k", "-bufsize", f"{b * 2}k",
            "-g", str(self.framerate * 2), "-c:a", "aac", "-b:a", "160k", "-ar", "44100", *out,
        ]
        log_path = None
        try:
            directory = self.vault.session_dir(self.session_id)
            directory.mkdir(parents=True, exist_ok=True)
            log_path = directory / "stream.log"
        except Exception:  # noqa: BLE001 — no session folder: no log file
            pass
        err = open(log_path, "ab") if log_path else subprocess.DEVNULL
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
                                          cwd=self._dir)
        except OSError as e:
            self._status(f"The vault couldn't start ffmpeg for the stream: {e}", False)
            return False
        finally:
            if log_path:
                err.close()
        self.hub.add_video_tap(self._on_phone_video)
        for c in self.hub.cameras():
            self.hub.send(c["device_id"], {"kind": "request_keyframe"})
        proc = self._proc
        self._video_out = _Writer(lambda: proc.stdin, self.framerate * 2)
        self._audio_out = _Writer(lambda: _open_fifo(fifo, self._stopping), self.framerate * 2)
        threading.Thread(target=self._pace, name="stream-pacer", daemon=True).start()
        threading.Thread(target=self._direct, name="stream-director", daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        if self.dry_run:
            self._log(f"Dry run of {self.session_id}'s stream, into its {DRY_RUN_FILE} "
                      f"({w}x{h}, {b} kbps, audio delayed {delay_s * 1000:.0f} ms)")
            self._status(f"Dry run: the vault is making the stream ({w}x{h}) but sending it nowhere; "
                         f"it's recorded to the session's {DRY_RUN_FILE}.", True)
            return True
        where = ", ".join(t.split("/")[2] if t.count("/") >= 2 else t for t in self.targets)
        self._log(f"Streaming {self.session_id} live to {where} ({w}x{h}, {b} kbps, audio delayed {delay_s * 1000:.0f} ms)")
        self._status(f"The vault is streaming live ({w}x{h}).", True)
        return True

    def _watch(self) -> None:
        proc = self._proc
        if proc is None:
            return
        proc.wait()
        if not self._stopping.is_set():
            self._log(f"The stream of {self.session_id} ended by itself (ffmpeg {proc.returncode}; see its stream.log)")
            self._status(f"The vault's stream stopped (ffmpeg exited {proc.returncode}; see the session's stream.log).",
                         False)

    def stop(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        self.hub.remove_video_tap(self._on_phone_video)
        for w in (self._audio_out, self._video_out):  # EOF on both: ffmpeg finishes
            if w is not None:
                w.stop()
        self._health(final=True)
        proc = self._proc
        if proc is not None:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        with self._lock:
            decoders = list(self._decoders.values())
            self._decoders.clear()
        for d in decoders:
            d.stop()
        self.insets.stop()
        shutil.rmtree(self._dir, ignore_errors=True)
        self._log(f"Stream of {self.session_id} ended")
