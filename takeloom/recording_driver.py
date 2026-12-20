"""Shared physical Stream Deck driver for every recording context (Tk UI,
headless `takeloom server`, and the CLI) — one place for button layout,
key dispatch, and state, so the deck behaves identically no matter which
one is driving it.

This module touches only `Backend` and `StreamDeckController` — nothing
Tk-specific, nothing terminal-specific. A context supplies two hooks:

- `resolve_start_request()`: how to pick a project/instrument/track once
  an instrument key is pressed to open a session (see identify_state
  below); the instrument chosen is `selected_instrument`.
  The Tk UI answers from whatever's selected in its Setlist/Inspiration
  picker; the headless server and CLI answer from the last-used project/
  instrument, starting at the top of the setlist.
- `on_video_check_result(path, has_video)`: how to hand off a finished
  video check — there's no Stream Deck button for starting one anymore
  (key index 3 is now the Live/Production monitor toggle, "m"), but a
  check started from the Tk UI or a Remote client still finishes here.
  The Tk UI opens a review dialog; headless/CLI open the OS default
  player directly (no GUI to pop a window in).

The backend owns everything session-shaped: a song reaching its natural end
auto-advances to the next one, and stop ends the session (see the recording
section of backend.py). Opening a session: Start Local/Start Streaming
shows one key per instrument that can be recorded right now
(identify_state "choosing", Backend.selectable_instruments), and pressing
one selects it (Backend.select_instrument) and opens the session — see
_begin_choosing/_choose below. Every other key here just forwards straight to the backend.

Both hooks — and `log()` — may be called from a background thread (the
Stream Deck's own key-event thread, or a backend event callback); a
context whose hooks touch UI-toolkit state is responsible for marshalling
onto its own main thread itself, the same way it already does for any
other cross-thread backend call.
"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Callable

from .audio.pitch import TunerSmoother
from .backend import Backend, BackendError, SessionOpenCancelled, StartRecordingRequest
from .streamdeck_controller import INSTRUMENT_KEY_PREFIX, STOP_SESSION_KEY, StreamDeckController

_TICKER_INTERVAL_SECONDS = 1.0


class RecordingDeckDriver:
    def __init__(
        self,
        backend: Backend,
        resolve_start_request: Callable[[], StartRecordingRequest | None],
        on_video_check_result: Callable[[Path, bool], None] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self._backend = backend
        self._resolve_start_request = resolve_start_request
        self._on_video_check_result = on_video_check_result
        self._log = log or (lambda msg: None)
        self.streamdeck = StreamDeckController()
        self.phase = "idle"  # "idle" | "waiting" | "recording"
        self.video_check_phase = "idle"  # "idle" | "recording"
        # Sub-state of an "idle" phase — see streamdeck_controller.py's
        # RECORDING_IDLE_BUTTONS table comment. "idle": Start Local/Start
        # Streaming shown, nothing pressed yet. "choosing": one of those was
        # pressed — a key per instrument in `choices` shows; pressing one
        # is what calls Backend.start_recording(), which is also the only
        # thing that ever moves `phase` itself off "idle".
        self.identify_state = "idle"
        # Backend.selectable_instruments() as Start was pressed: the keys
        # of the "choosing" layout.
        self.choices: list[dict] = []
        # The instrument key pressed (a full_name): what the session opens with.
        self.selected_instrument: str | None = None
        # Which idle button ("Start Local"=False, "Start Streaming"=True)
        # was pressed — read back by _choose() once an instrument is.
        self._pending_streaming = False
        self.track_name: str | None = None  # currently loaded/playing backing track — see _on_backend_event
        # The chosen instrument's label (Backend.select_instrument's
        # "instrument_selected") — shown on the Stream Deck's touchscreen
        # through the whole session, so a glance confirms what the take is
        # being filed under. Reset when a session ends.
        self.detected_instrument: str | None = None
        # The live tuner needle (StreamDeckController._draw_tuner_needle):
        # Backend's "tuner_status" readings, smoothed. The backend only
        # sends them while a session is "waiting" (between songs), the time
        # to tune; cleared as a song starts.
        self.tuner_note: str | None = None
        self.tuner_cents: float = 0.0
        self._tuner_smoother = TunerSmoother()
        # The sound check (backend.py's "sound_check_status"), run between
        # choosing an instrument and opening its session: while one is
        # active (and no session open) the deck shows its page — its
        # progress and verdict on the touchscreen, Record (only once it's
        # passed), Again, Auto Gain where the interface has it.
        self.sound_check: dict | None = None
        self._logged_verdict: tuple | None = None
        # The synth voice the pre-session Voice key shows (see
        # streamdeck_controller.py's _RECORDING_VOICE) — Backend.get_voice_
        # switch()'s answer, or None to hide the key. Re-asked whenever
        # something that could change it happens, plus once a tick while
        # idle (see _run_ticker) so plugging a keyboard in shows the key.
        self.voice: str | None = None
        self._last_pitch_notify = 0.0
        self._events_subscribed = False

        # Physical Stream Deck key presses are handled off the deck's own
        # HID event thread, on this single worker: handle_key() makes
        # backend calls that can block for real (an inspiration-server
        # query, a backing-track download, hardware spin-up), and if that
        # ran on the HID thread the whole deck would freeze mid-press —
        # no further keys, no redraws — with nothing on it to say why.
        # One worker (not a thread per press) keeps presses ordered and
        # naturally serialized against the backend's own mutual exclusion.
        # See _dispatch_key / connect(). The CLI's own terminal-key loop
        # still calls handle_key directly — a blocking terminal is fine.
        self._key_queue: "queue.Queue[str | None]" = queue.Queue()
        threading.Thread(target=self._run_key_worker, daemon=True, name="deck-key-worker").start()

        # Polls Backend.get_playback_position() roughly once a second
        # while a session is actually open, feeding the touchscreen's
        # progress bar (see StreamDeckController.update_playback_position)
        # — the only piece of the touchscreen that changes continuously
        # rather than at discrete event points, so it can't be driven by
        # _on_backend_event the way everything else here is. Runs for the
        # driver's whole lifetime (not just between connect()/disconnect())
        # since it's a daemon thread and update_playback_position already
        # no-ops instantly whenever there's no dial deck actually
        # connected — simpler than coordinating start/stop against every
        # place connect()/disconnect()/rebind_backend() get called.
        threading.Thread(target=self._run_ticker, daemon=True).start()

    def _run_ticker(self) -> None:
        while True:
            time.sleep(_TICKER_INTERVAL_SECONDS)
            if not self.streamdeck.connected:
                continue
            if self.phase == "idle":
                self._refresh_voice()
                continue
            if self.phase not in ("waiting", "recording"):
                continue
            try:
                position, duration = self._backend.get_playback_position()
            except BackendError:
                continue
            self.streamdeck.update_playback_position(position, duration)

    # --- connect / disconnect ---

    def _subscribe_backend_events(self) -> None:
        if not self._events_subscribed:
            self._backend.on_event(self._on_backend_event)
            self._events_subscribed = True

    def _unsubscribe_backend_events(self) -> None:
        if self._events_subscribed:
            self._backend.off_event(self._on_backend_event)
            self._events_subscribed = False

    def listen(self) -> None:
        """Start tracking backend events (phase etc.) without opening any
        Stream Deck — for the always-running server, where the deck is
        connected later, whenever it's powered on (see rig_watcher.py), and
        the driver needs to already know the session phase by then.
        connect() does this too; calling both is harmless."""
        self._subscribe_backend_events()

    def connect(self, key_callback: Callable[[str], None] | None = None) -> bool:
        """Start listening for backend events — this drives phase tracking
        and hooks like on_video_check_result() regardless of whether a
        physical Stream Deck is present, since e.g. a mouse-triggered video
        check still needs its result handed off. Then, separately, open the
        Stream Deck selected in settings (StudioConfig.streamdeck_id): does
        no hardware probing at all if none is configured. `key_callback`, if
        given, wraps handle_key (e.g. to marshal onto a UI's main thread) —
        otherwise presses go through _dispatch_key, which runs handle_key on
        this driver's worker thread so a slow backend call can't freeze the
        deck's HID event thread. Returns whether an actual Stream Deck
        connected."""
        self._subscribe_backend_events()
        try:
            device_id = self._backend.get_config().streamdeck_id
        except BackendError:
            device_id = ""
        if not device_id:
            self._log("Skipping StreamDeck initialization, as none are configured.")
            return False
        if not self.streamdeck.connect(key_callback or self._dispatch_key, device_id=device_id):
            return False
        self.streamdeck.use_recording_layout()
        self._update_page()
        self._refresh_monitoring_mode()
        return True

    def disconnect(self) -> None:
        self._unsubscribe_backend_events()
        self.streamdeck.disconnect()

    def release_deck(self) -> None:
        """The Stream Deck went away (powered off with the rest of the rig —
        see rig_watcher.py): drop its handle, but unlike disconnect() keep
        listening to backend events so phase stays accurate for whenever it
        comes back. Also abandon any half-made choice, so the deck comes
        back up on Start Local/Start Streaming."""
        self.streamdeck.disconnect()
        self.identify_state = "idle"
        self.choices = []
        self._pending_streaming = False
        self.detected_instrument = None

    def rebind_backend(self, backend: Backend) -> None:
        """Point this driver at a different backend (e.g. the Tk UI
        connecting to/disconnecting from a Remote) without touching the
        physical Stream Deck connection itself. Resets phase state to idle
        since the new backend's actual state is unknown until its first
        event arrives. Always re-subscribes to the new backend's events,
        independent of whether a physical Stream Deck is connected — see
        connect()."""
        self._unsubscribe_backend_events()
        self._backend = backend
        self.phase = "idle"
        self.video_check_phase = "idle"
        self.track_name = None
        self.detected_instrument = None
        self.identify_state = "idle"
        self.choices = []
        self._pending_streaming = False
        self.voice = None
        self.tuner_note = None
        self.sound_check = None
        self._subscribe_backend_events()
        self._update_page()
        self._refresh_monitoring_mode()

    def _update_page(self) -> None:
        self.streamdeck.update_recording_page(
            self.phase, self.video_check_phase, self.track_name, self.detected_instrument,
            self.identify_state, self.tuner_note if self.phase == "waiting" else None, self.tuner_cents,
            voice=self.voice if self.phase == "idle" else None,
            sound_check=self.sound_check if self.phase == "idle" else None,
            instruments=self.choices,
        )

    def _refresh_voice(self) -> None:
        """Re-ask the backend what the Voice key should show, repainting
        only if that actually changed."""
        try:
            target = self._backend.get_voice_switch() if self.phase == "idle" else None
        except BackendError:
            target = None
        voice = target["voice"] if target else None
        if voice != self.voice:
            self.voice = voice
            self._update_page()

    def _refresh_monitoring_mode(self) -> None:
        try:
            self.streamdeck.update_monitoring_mode(self._backend.get_monitoring_mode())
        except BackendError:
            pass

    # --- key dispatch (the single canonical behavior for every context) ---

    def _dispatch_key(self, key: str) -> None:
        """The physical Stream Deck's key callback (see connect()). Runs on
        the deck's HID event thread and must return at once, so the actual
        work is handed to _run_key_worker instead of blocking here."""
        if key == STOP_SESSION_KEY:
            self.handle_key(key)  # its own thread: never behind a press still working
            return
        self._key_queue.put(key)

    def _run_key_worker(self) -> None:
        while True:
            key = self._key_queue.get()
            if key is None:
                return
            try:
                self.handle_key(key)
            except Exception as e:  # never let the worker thread die on a press
                self._log(f"StreamDeck: key '{key}' failed: {e}")

    def _reset_after_session(self) -> None:
        """A session just ended (Stop, or its last song finishing): put the
        deck back exactly where a fresh connection starts — Start Local/
        Start Streaming, no instrument shown — so the next
        session begins from scratch rather than from leftovers of this
        one."""
        self.identify_state = "idle"
        self.choices = []
        self.selected_instrument = None
        self._pending_streaming = False
        self.track_name = None
        self.detected_instrument = None
        self.tuner_note = None
        self._tuner_smoother.reset()
        self.sound_check = None

    def stop_session(self, on_done: Callable[[], None] | None = None) -> None:
        """Stop Session (STOP_SESSION_KEY), on a thread of its own: ends the
        session, or calls off one still opening (Backend.stop_recording),
        or, before any, backs out of choosing an instrument — then the deck starts over
        from Start Local/Start Streaming. `on_done` runs after (on that thread)."""
        def run() -> None:
            try:
                self.streamdeck.notify("Stopping session…")
                self._backend.stop_recording()
                if self.phase == "idle":
                    self._reset_after_session()
                    self._update_page()
            except Exception as e:  # noqa: BLE001 — say so on the deck, as handle_key does
                self._log(f"StreamDeck: couldn't stop the session: {e}")
                self.streamdeck.notify(f"Couldn't stop: {e}", revert_after=5.0)
            if on_done is not None:
                on_done()
        threading.Thread(target=run, daemon=True, name="stop-session").start()

    def handle_key(self, key: str) -> None:
        if key == STOP_SESSION_KEY:
            self.stop_session()
            return
        try:
            if key == "r":
                if self.phase == "idle":
                    if self._in_sound_check():
                        self._record_after_sound_check()
                    elif self.identify_state == "idle":
                        self._begin_choosing(streaming=False)
                elif self.phase == "waiting":
                    self._backend.unpause_recording()
                elif self.phase == "recording":
                    self.streamdeck.notify("Stopping session…")
                    self._backend.stop_recording()
            elif key == "s":
                if self.phase == "idle" and self.identify_state == "idle":
                    self._begin_choosing(streaming=True)
            elif key == "g":
                # The audio interface's own Auto Gain (backend.py's
                # start_auto_gain), in the sound check: runs in the
                # background, its progress arriving as sound_check_status,
                # and starts the check over when it's done; pressed again,
                # cancels.
                if self._in_sound_check() and (self.sound_check or {}).get("auto_gain_available"):
                    self._backend.start_auto_gain()
            elif key == "a":
                # Again: the sound check from the start, once what it
                # found is fixed.
                if self._in_sound_check():
                    self._backend.restart_sound_check()
            elif key.startswith(INSTRUMENT_KEY_PREFIX):
                if self.phase == "idle" and self.identify_state == "choosing":
                    self._choose(key[len(INSTRUMENT_KEY_PREFIX):])
            elif key == "v":
                if self.phase == "idle":
                    target = self._backend.cycle_synth_voice()
                    if target is not None:
                        self._log(f"StreamDeck: {target['instrument']} voice set to {target['voice']}.")
                    self._refresh_voice()
            elif key == "n":
                # No local phase pre-check — see "b"/"d" below for why:
                # Backend.next_track() already raises its own clear
                # BackendError ("No session in progress.") when there's
                # nothing to advance, caught below same as any other
                # failure, so gating on this driver's own (possibly
                # stale — see the "b" comment) cached self.phase would
                # only risk silently swallowing a press that the backend
                # itself would have handled correctly.
                self.streamdeck.notify("Loading next track…")
                self._backend.next_track()
            elif key == "d":
                # Same reasoning as "n" — Backend.redraw_current_track()
                # already raises its own clear BackendError ("Nothing is
                # currently loaded." / "...isn't a random draw...").
                self.streamdeck.notify("Finding another track…")
                self._backend.redraw_current_track()
            elif key == "b":
                # Deliberately no local `if self.phase == "recording":`
                # guard (there used to be one) — this driver's own
                # cached self.phase is only ever updated by whichever
                # backend events have actually arrived, and can end up
                # stale relative to the real session state (e.g. a
                # Remote connection that dropped and reconnected — see
                # CLAUDE.md's testing notes on the laptop sleeping/
                # dropping off the network mid-session — resets phase to
                # "idle" locally and only corrects itself once a *new*
                # event happens to arrive). A stale-but-wrong local guard
                # here meant a real, actively-playing take could make
                # Restart silently do nothing at all, no error, nothing
                # logged — exactly the "pressed it and nothing happened"
                # failure this driver's whole design otherwise goes out
                # of its way to avoid (see the module docstring's own
                # "ack presses instantly" principle). Backend.
                # restart_take() already raises its own clear
                # BackendError ("Not currently recording.") when there's
                # genuinely nothing to restart, which the except clause
                # below surfaces exactly like any other failure — so the
                # backend's own live, authoritative state is what
                # actually decides this now, not a local cache of it.
                self._backend.restart_take()
            elif key == "m":
                # Monitor toggle (idx 3) is likewise only part of the active
                # layout — nothing to toggle while idle.
                if self.phase != "idle":
                    self._toggle_monitoring_mode()
            elif key in ("l", "u", "[", "]", ",", "."):
                delta = 5 if key in ("u", "]", ".") else -5
                if key in ("[", "]"):
                    self._backend.adjust_takes_volume(delta)
                elif key in (",", "."):
                    self._backend.adjust_instrument_volume(delta)
                else:
                    self._backend.adjust_backing_volume(delta)
        except SessionOpenCancelled as e:
            self._log(f"StreamDeck: {e}")  # Stop Session's doing: it says so itself
        except BackendError as e:
            # Surface it on the deck too, not just this log line — a press
            # that silently does nothing (the backend refused it, a server
            # was unreachable) otherwise just looks like a frozen deck.
            self._log(f"StreamDeck: {e}")
            self.streamdeck.notify(f"Couldn't: {e}", revert_after=5.0)

    def _begin_choosing(self, streaming: bool) -> None:
        """Start Local/Start Streaming was just pressed: remember which (read
        back by _choose) and show a key per instrument that can be recorded
        right now. `phase` stays "idle"; only an instrument key opens a
        session."""
        choices = self._backend.selectable_instruments()
        if not choices:
            self.streamdeck.notify("No instrument to record: is the audio interface on?", revert_after=5.0)
            self._log("StreamDeck: no instrument can be recorded right now.")
            return
        self._pending_streaming = streaming
        self.choices = choices
        self.identify_state = "choosing"
        self.selected_instrument = None
        self.detected_instrument = None
        self._update_page()

    def _choose(self, name: str) -> None:
        """An instrument key: select it (Backend.select_instrument). A MIDI
        keyboard's session opens at once; anything else's sound check
        starts (the backend's doing), and its page takes over the deck
        until Record, once it's passed. Deliberately leaves identify_state
        alone: _on_backend_event's "recording_status" handling resets it
        once phase actually leaves "idle", so if opening fails the keys
        stay up for another try."""
        self._backend.select_instrument(name)
        self.selected_instrument = name
        choice = next((c for c in self.choices if c.get("full_name") == name), {})
        if choice.get("is_midi"):
            self._start_recording(self._pending_streaming)

    def _in_sound_check(self) -> bool:
        return self.phase == "idle" and bool(self.sound_check and self.sound_check.get("active"))

    def _record_after_sound_check(self) -> None:
        """Record on the sound check's page: opens the session once it's
        passed; before that, says what's still wrong."""
        sc = self.sound_check or {}
        if sc.get("passed") is True:
            self._start_recording(self._pending_streaming)
            return
        failing = [c for c in sc.get("checks") or [] if c.get("state") == "fail"]
        if failing:
            self.streamdeck.notify(f"Not yet: {failing[0].get('advice') or failing[0].get('detail')}", revert_after=6.0)
        else:
            self.streamdeck.notify(f"Not yet: {sc.get('text') or 'the sound check is still going'}", revert_after=4.0)

    def _start_recording(self, streaming: bool) -> None:
        """Start a session, forcing config.streaming_enabled to match which
        idle-layout button ("Start Local"/"Start Streaming") was pressed —
        see RECORDING_IDLE_BUTTONS — rather than starting whatever the
        Streaming settings tab last happened to be left at. Everything else
        about the session is identical either way; start_recording() itself
        decides whether streaming actually happens (e.g. it still needs a
        camera and a YouTube stream key configured)."""
        req = self._resolve_start_request()
        if req is None:
            return
        config = self._backend.get_config()
        if config.streaming_enabled != streaming:
            config.streaming_enabled = streaming
            self._backend.save_config(config)
        # start_recording can take a beat — a song set slot has to query the
        # inspiration server for a match and may then download the backing
        # track — so say so, or the key just looks dead until "Loaded …".
        self.streamdeck.notify("Opening session…", revert_after=4.0)
        self._backend.start_recording(req)

    def _toggle_monitoring_mode(self) -> None:
        current = self._backend.get_monitoring_mode()
        self._backend.set_monitoring_mode("production" if current == "recording" else "recording")
        # _on_backend_event below also redraws the key once the backend's
        # monitoring_mode_changed event arrives — for a RemoteBackend that's
        # a second network round trip away, so update it right away here
        # too rather than leaving the key stale until the event catches up.
        self._refresh_monitoring_mode()

    # --- backend events ---

    def _on_backend_event(self, event: str, data: dict) -> None:
        if event == "recording_status":
            if "status" in data:
                # Includes post-processing progress — backend.py's
                # _process_session's own completion summary and vault.
                # sync_and_maybe_prune's sync messages are routed through
                # "recording_status" same as everything else here, tagged
                # `processing` and no phase (see below). Without surfacing the text itself
                # too, headless `takeloom server` had no indication
                # whatsoever that splicing/syncing was still working in
                # the background after a session ended — same reasoning
                # video_check_status's handling below already applies to
                # its own status text.
                self._log(data["status"])
            if "processing" in data:
                # The previous session's post-processing (Backend._process_
                # session): its progress on the touchscreen between
                # sessions, cleared once it's done. Never carries a
                # `phase` — it can overlap the next session entirely.
                self.streamdeck.set_status_line(data.get("status") if data["processing"] else None)
            if "track_name" in data:
                self.track_name = data["track_name"]
            if "phase" in data:
                session_ended = data["phase"] == "idle" and self.phase != "idle"
                self.phase = data["phase"]
                if session_ended:
                    self._reset_after_session()
                if self.phase == "idle":
                    self.track_name = None
                else:
                    # A session just actually opened — from an instrument
                    # key (_choose leaves this alone so a start failure
                    # keeps the keys up) or some other way entirely.
                    self.identify_state = "idle"
                    self.choices = []
                    if self.phase == "recording":
                        # A song started: no tuning over a take.
                        self.tuner_note = None
                        self._tuner_smoother.reset()
                self._update_page()
                # update_recording_page blanks every key the idle layout
                # doesn't use whenever phase crosses the idle boundary —
                # including the monitor toggle (idx 3), which only exists
                # in the active layout — so re-paint it every time a phase
                # change might have just swapped layouts; connect()'s
                # initial _refresh_monitoring_mode() alone isn't enough
                # once a session has opened and closed at least once.
                self._refresh_monitoring_mode()
        elif event == "video_check_status":
            # RemoteServer never broadcasts the raw video_check_status a
            # server-side check emits (its result_path only means anything
            # on that machine). Over a Remote connection this event only
            # ever reaches us re-dispatched by RemoteBackend after it's
            # transferred the finished file and rewritten result_path to a
            # local copy (see RemoteBackend._on_raw_event's "video_check_
            # result" handling) — so by the time it's here, result_path is
            # always valid for this machine, local or remote alike.
            if "status" in data:
                self._log(data["status"])
            if "phase" in data:
                self.video_check_phase = data["phase"]
                self._update_page()
            if self.video_check_phase == "idle" and "result_path" in data and self._on_video_check_result:
                self._on_video_check_result(Path(data["result_path"]), bool(data.get("has_video")))
        elif event == "backing_pitch_changed":
            # The QX25's K2 knob tuning the keyboard to the backing track
            # (backend.py's set_backing_pitch) — show where it is, since
            # turning a knob blind is no way to tune. Throttled:
            # a knob streams far more messages than the touchscreen needs
            # repainting for, and the last value always lands since the
            # message stays up for a moment after the knob stops.
            now = time.monotonic()
            if now - self._last_pitch_notify >= 0.1:
                self._last_pitch_notify = now
                cents = int(data.get("cents", 0))
                text = "Keyboard tuning: concert" if cents == 0 else f"Keyboard tuning: {cents:+d}¢"
                self.streamdeck.notify(text, revert_after=1.5)
        elif event == "synth_voice_changed":
            # From this deck's own Voice key, the Record page's "Sound"
            # picker, or a keyboard's own voice button.
            self._refresh_voice()
        elif event == "level_alert":
            # The input clipping, or played far too quietly (audio/level_watch.py):
            # also said in the headphones.
            self._log(data.get("status") or "")
            self.streamdeck.show_level_alert(data.get("status") or "")
        elif event == "monitoring_mode_changed":
            # Fired by set_monitoring_mode() from any client (this deck's
            # own "m" key, the Tk UI's radio toggle, or a Remote client) —
            # keeps the physical key in sync regardless of who changed it.
            if "mode" in data:
                self.streamdeck.update_monitoring_mode(data["mode"])
        elif event == "instrument_selected":
            label = data.get("label") or ""
            full_name = data.get("full_name") or ""
            self.detected_instrument = label.upper() if label else full_name
            self._log(f"StreamDeck: recording with '{full_name}' ({label or 'no label'}).")
            self._update_page()
            # A selected guitar hides the Voice key, a keyboard keeps it.
            self._refresh_voice()
        elif event == "sound_check_status":
            # From choosing an instrument until its session opens (or Stop).
            if not data.get("active"):
                if self.sound_check is not None:
                    self.sound_check = None
                    self._update_page()
                return
            before = (self.sound_check or {}).get("auto_gain")
            self.sound_check = dict(data)
            done = data.get("auto_gain") or {}
            if done.get("phase") == "done" and (before or {}).get("phase") == "running":
                self._log(f"StreamDeck: {done.get('message')}")
            if data.get("stage") == "done":
                verdict = (data.get("passed"), tuple((c.get("id"), c.get("state")) for c in data.get("checks") or []))
                if verdict != self._logged_verdict:
                    self._logged_verdict = verdict
                    self._log(f"Sound check: {data.get('text')}")
                    for c in data.get("checks") or []:
                        if c.get("state") in ("fail", "info", "pass"):
                            self._log(f"  {c.get('title')}: {c.get('state')}: {c.get('detail')} {c.get('advice') or ''}".rstrip())
            else:
                self._logged_verdict = None
            if self.phase == "idle":
                self._update_page()
        elif event == "tuner_status":
            note = data.get("note")
            self.tuner_note = note
            self.tuner_cents = self._tuner_smoother.update(note, float(data.get("cents", 0.0)))
            if self.phase == "waiting":
                self._update_page()
