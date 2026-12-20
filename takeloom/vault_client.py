"""Client for the remote Studio Vault server (the separate `takeloom-vault`
package in this repo's vault_server/ folder, running on the storage box).

This is the only way takeloom talks to the remote vault — it replaced the
old rsync-over-SSH sync.py. Every call is authenticated with the token
this machine got by pairing (see begin_pairing/poll_pairing, driven from
the Studio Setup tab's "Pair" button via Backend.begin_vault_pairing).

Methods that the old rsync functions mirrored keep their "best-effort,
return a bool/None, never raise" contract, since their callers (session
processing on a background thread, Sessions-tab fallbacks) depend on it;
VaultError is only raised by the pairing calls, whose callers show it.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import socket
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

from .net import terse_source_note

# Same number as vault_server/takeloom_vault/__init__.py's DEFAULT_PORT —
# lets a vault address be entered as just "tank2.lan" or "http://tank2.lan".
DEFAULT_VAULT_PORT = 51824

_TIMEOUT = 20
# Per-socket-operation timeout during a transfer, not for the whole file:
# a multi-GB session upload is fine as long as bytes keep moving.
_TRANSFER_TIMEOUT = 120
# Cutting a long take out of its session video (a re-encode) on the vault
# server, before the first byte comes back.
_CLIP_TIMEOUT = 1800
_CHUNK = 1024 * 1024
# How long each of the vault's addresses gets to accept a connection — apart
# from the timeouts above, which are for waiting on its answer. A name like
# tank2.lan also resolves to IPv6 addresses the vault doesn't listen on;
# just after the laptop's Wi-Fi comes up, one of those can swallow the
# connection silently, and with one timeout for both, each download sat
# out _TRANSFER_TIMEOUT on it before trying IPv4 (a session open stuck
# two minutes on one take).
_CONNECT_TIMEOUT = 5

LogFn = Callable[[str], None]


class VaultError(Exception):
    pass


def _quick_connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *args, **kwargs):
    """socket.create_connection for the vault: its IPv4 addresses first,
    each given _CONNECT_TIMEOUT to connect; then the socket keeps the
    request's own (longer) timeout for everything after."""
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda info: info[0] != socket.AF_INET)
    wait = timeout if isinstance(timeout, (int, float)) else None
    last: OSError | None = None
    for family, kind, proto, _, sockaddr in infos:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(wait, _CONNECT_TIMEOUT) if wait is not None else _CONNECT_TIMEOUT)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(wait)
            return sock
        except OSError as e:
            last = e
            sock.close()
    raise last or OSError(f"{host} has no address")


class _QuickHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _quick_connect


class _QuickHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _quick_connect


class _QuickHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_QuickHTTPConnection, req)


class _QuickHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_QuickHTTPSConnection, req, context=self._context)


_opener = urllib.request.build_opener(_QuickHTTPHandler, _QuickHTTPSHandler)


def normalize_vault_url(address: str) -> str:
    """"tank2.lan", "tank2.lan:51824", "http://tank2.lan" -> "http://tank2.lan:51824"
    style base URL with no trailing slash; "" stays ""."""
    address = address.strip().rstrip("/")
    if not address:
        return ""
    if "://" not in address:
        address = f"http://{address}"
    parts = urlsplit(address)
    if parts.port is None:
        address = f"{parts.scheme}://{parts.hostname}:{DEFAULT_VAULT_PORT}{parts.path}"
    return address


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _describe(exc: Exception, url: str) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            detail = json.loads(exc.read() or b"{}").get("error") or exc.reason
        except (ValueError, OSError):
            detail = exc.reason
        return f"{url} answered HTTP {exc.code}: {detail}"
    if isinstance(exc, urllib.error.URLError):
        return f"Could not reach {url}: {exc.reason}{terse_source_note(exc)}"
    return f"{url}: {type(exc).__name__}: {exc}"


class _Stopped(OSError):
    pass


_PROGRESS_MIN_BYTES = 50_000_000


class _StoppableReader:
    """A file body for urllib that raises once `should_stop()` turns true."""

    def __init__(self, f, should_stop: Callable[[], bool]) -> None:
        self._f, self._should_stop = f, should_stop

    def read(self, n: int = -1) -> bytes:
        if self._should_stop():
            raise _Stopped("stopped: a session opened")
        return self._f.read(n)


class VaultClient:
    def __init__(self, url: str, token: str = "") -> None:
        self.url = normalize_vault_url(url)
        self.token = token

    def __repr__(self) -> str:
        return f"VaultClient({self.url!r})"

    # --- plumbing ---

    def _request(
        self, method: str, path: str, body: bytes | None = None, timeout: float = _TIMEOUT,
        headers: dict | None = None,
    ):
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers or {})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        return _opener.open(req, timeout=timeout)

    def _json(self, method: str, path: str, payload: dict | None = None, timeout: float = _TIMEOUT) -> dict:
        """Raises VaultError (with the URL in it) on any failure."""
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            with self._request(method, path, body, timeout=timeout, headers=headers) as resp:
                return json.loads(resp.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise VaultError(_describe(e, self.url + path)) from e

    @staticmethod
    def _q(relative: str) -> str:
        return quote(relative, safe="/")

    # --- pairing ---

    def begin_pairing(self, client_name: str | None = None) -> dict:
        """{"request_id", "code"} — show `code` to the user, who approves
        it on the vault's web page; then poll_pairing() until it settles."""
        return self._json("POST", "/api/pair", {"client_name": client_name or socket.gethostname()})

    def poll_pairing(self, request_id: str) -> dict:
        """{"status": "pending"|"approved"|"denied"|"expired", "token"?}"""
        return self._json("GET", f"/api/pair/{quote(request_id)}")

    def ping(self) -> dict:
        """{"ok", "hostname", "client"} — raises VaultError if unreachable
        or this machine's token isn't (or is no longer) accepted."""
        return self._json("GET", "/api/ping")

    # --- sessions ---

    def list_session_logs(self) -> dict[str, dict]:
        """Every session's session_log.json, keyed by session directory
        name — {} on any failure (a convenience listing; see backend.py's
        list_sessions)."""
        try:
            return self._json("GET", "/api/sessions").get("sessions", {})
        except VaultError:
            return {}

    def fetch_session_log(self, session_dir_name: str) -> dict | None:
        try:
            return self._json("GET", f"/api/sessions/{quote(session_dir_name, safe='')}/log")
        except VaultError:
            return None

    def deleted_sessions(self) -> list[dict] | None:
        """[{"session", "takes", "deleted_at"}]: sessions deleted from the
        vault's web UI, for this machine to drop too (vault.py's
        apply_vault_deletions). None if the vault couldn't be reached, or
        predates that (takeloom-vault < 0.15)."""
        try:
            deleted = self._json("GET", "/api/deleted-sessions").get("deleted")
        except VaultError:
            return None
        return [d for d in deleted if isinstance(d, dict)] if isinstance(deleted, list) else None

    def setlist_edits(self) -> list[dict] | None:
        """Setlist changes queued from the vault's Completed Takes page
        ({"id", "type": "preferred_take"|"trim", "take_filename", ...}), in
        the order made — for Backend._apply_vault_setlist_edits. None if
        the vault couldn't be reached, or predates them (takeloom-vault < 0.16)."""
        try:
            edits = self._json("GET", "/api/setlist-edits").get("edits")
        except VaultError:
            return None
        return [e for e in edits if isinstance(e, dict) and e.get("id")] if isinstance(edits, list) else None

    def session_setlist(self, instrument_label: str) -> dict | None:
        """What a session on this instrument label plays (Up next): {"tracks":
        the requested takes' entries then the overflow setlist's,
        "requested": how many are requested, "overflow": its overflow
        setlist's name, "shuffle_minutes": 0 to play it in order, otherwise
        how long to shuffle the overflow part for}. None if the vault couldn't be reached, or predates
        it (takeloom-vault < 0.36)."""
        from urllib.parse import quote
        try:
            j = self._json("GET", f"/api/session-setlist?instrument={quote(instrument_label, safe='')}")
        except VaultError:
            return None
        tracks = j.get("tracks")
        if not isinstance(tracks, list):
            return None
        return {"tracks": [t for t in tracks if isinstance(t, dict) and t.get("name")],
                "requested": j.get("requested") or 0, "overflow": j.get("overflow") or "",
                "shuffle_minutes": int(j.get("shuffle_minutes") or 0)}

    def requested_takes(self, instrument_label: str) -> list[dict] | None:
        """The setlist entries of the songs a new take's been asked for on
        this instrument label (the vault's Completed Takes mixer, "Request
        new take"), in the order asked — for the "Requested takes" setlist.
        None if the vault couldn't be reached, or predates them
        (takeloom-vault < 0.33)."""
        from urllib.parse import quote
        try:
            tracks = self._json("GET", f"/api/requested-takes?instrument={quote(instrument_label, safe='')}").get("tracks")
        except VaultError:
            return None
        return [t for t in tracks if isinstance(t, dict) and t.get("name")] if isinstance(tracks, list) else None

    def ack_setlist_edits(self, ids: list[str]) -> bool:
        """Take edits this machine has made and uploaded off the vault's queue."""
        if not ids:
            return True
        try:
            self._json("POST", "/api/setlist-edits/ack", {"ids": ids})
            return True
        except VaultError:
            return False

    def instruments(self, seed: list | None = None, timeout: float = _TIMEOUT) -> dict | None:
        """{"instruments": [{"full_name", "label", "musician", "tuning",
        "midi_device", "synth_voice"}], "configured": bool}: the studio's
        instruments, set up on the vault's Instruments page (its
        instruments.py). With `seed`, this machine's own go up first, kept
        there only if the vault has none yet. None if the vault couldn't be
        reached, or predates them (takeloom-vault < 0.54)."""
        try:
            if seed is not None:
                data = self._json("PUT", "/api/instruments", {"instruments": seed}, timeout=timeout)
            else:
                data = self._json("GET", "/api/instruments", timeout=timeout)
        except VaultError:
            return None
        return data if isinstance(data, dict) and isinstance(data.get("instruments"), list) else None

    def compressor_settings(self, seed: dict | None = None) -> dict | None:
        """{"settings": {label: {...}}, "configured": bool}: each instrument
        label's compressor, set on the vault's Completed Takes page (its
        compressor.py). With `seed`, this machine's own settings from
        before the vault owned them go up first, kept there only if none
        are set yet. None if the vault couldn't be reached, or predates
        them (takeloom-vault < 0.25)."""
        try:
            if seed is not None:
                data = self._json("PUT", "/api/compressor-settings", {"settings": seed})
            else:
                data = self._json("GET", "/api/compressor-settings")
        except VaultError:
            return None
        return data if isinstance(data, dict) and isinstance(data.get("settings"), dict) else None

    def streaming_settings(self, seed: dict | None = None) -> dict | None:
        """{"settings": {config field: value}, "configured": bool}: what
        to stream with, set on the vault's Streaming page (its
        streaming.py). With `seed`, this machine's own (the same fields)
        go up first, kept there only if none are set yet. None if the vault
        couldn't be reached, or predates them (takeloom-vault < 0.37)."""
        try:
            if seed is not None:
                data = self._json("PUT", "/api/streaming", {"settings": seed})
            else:
                data = self._json("GET", "/api/streaming")
        except VaultError:
            return None
        return data if isinstance(data, dict) and isinstance(data.get("settings"), dict) else None

    def inspiration_settings(self, mine: tuple[str, str] | None = None) -> dict | None:
        """{"server", "api_key"}: the inspiration server, kept on the vault
        for every node (its inspiration.py). With `mine` (server, key),
        this machine's own go up first. None if the vault couldn't be
        reached, or predates it (takeloom-vault < 0.43)."""
        try:
            if mine is not None:
                data = self._json("PUT", "/api/inspiration", {"server": mine[0], "api_key": mine[1]})
            else:
                data = self._json("GET", "/api/inspiration")
        except VaultError:
            return None
        return data if isinstance(data, dict) and "server" in data else None

    def usual_levels(self, instrument_label: str, timeout: float = 5.0) -> dict | None:
        """How `instrument_label` (e.g. "drums") is usually recorded, from
        the vault's measurements of its past sessions (its levels.py):
        {"usual_peak_db", "usual_lufs", "sessions"}, the medians None when
        it has too few sessions. None if it couldn't say (an older vault,
        unreachable)."""
        path = f"/api/instruments/{quote(instrument_label, safe='')}/usual-levels"
        try:
            with self._request("GET", path, timeout=timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def session_levels(self, session_dir_name: str, timeout: float = 300.0) -> dict | None:
        """How loud a session was recorded, its normalization in the vault's
        mixer and any problems with it, with advice (the vault's levels.py:
        {"lufs", "gain_db", "problems": [{"kind", "title", "detail",
        "advice"}], ...}). The vault measures it first if it hasn't, which
        can take a minute on a long session. None if it couldn't (no takes,
        an older vault, unreachable)."""
        path = f"/api/sessions/{quote(session_dir_name, safe='')}/levels"
        try:
            with self._request("GET", path, timeout=timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError):
            return None
        levels = data.get("levels") if isinstance(data, dict) else None
        return levels if isinstance(levels, dict) else None

    def set_youtube(self, data: dict) -> None:
        """Give the vault this machine's YouTube account (or "" refresh_token
        to forget it), for publishing edits from there (the vault's
        youtube.py). Raises VaultError."""
        self._json("PUT", "/api/youtube", data)

    def write_session_log(self, session_dir_name: str, data: dict) -> bool:
        try:
            self._json("PUT", f"/api/sessions/{quote(session_dir_name, safe='')}/log", data)
            return True
        except VaultError:
            return False

    def upload_session(
        self, local_dir: Path, session_dir_name: str, log: LogFn | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict | None:
        """Upload every file in `local_dir` to sessions/<session_dir_name>/
        — each one checksum-verified by the server before it's renamed
        into place — with session_log.json deliberately last: the server
        only lists a session once that file exists, so a session cut off
        partway through never shows up as if it were complete. A file the
        vault already has at the same size (from an earlier, interrupted
        attempt) isn't sent again, so a retry picks up where that one
        stopped. `should_stop`, checked as it goes (even mid-file), aborts
        it — a retry in the background gives way to a session opening.

        Returns {"files", "skipped", "bytes", "seconds"} (what was actually
        sent, and how long it took) once every file is there, else None."""
        log = log or (lambda msg: None)
        # A cheap auth/reachability check first: the server can't report
        # e.g. a revoked token cleanly once a multi-GB body is in flight.
        try:
            self.ping()
        except VaultError as e:
            log(f"Vault upload not started: {e}")
            return None
        files = sorted(
            (f for f in local_dir.iterdir() if f.is_file() and not f.name.startswith(".")),
            key=lambda f: (f.name == "session_log.json", f.name),
        )
        there = {f["name"]: f["size"] for f in self.list_files(f"sessions/{session_dir_name}") or []}
        if "render_jobs.json" in there and not (local_dir / "render_jobs.json").exists():
            # An earlier attempt got the videos' jobs and inputs there, then
            # failed, and this machine made the videos itself (render_jobs.py's
            # run_locally). Left there, the vault would run those jobs again
            # once session_log.json arrives, from inputs since deleted here.
            self._drop_stale_render_jobs(session_dir_name, there, log)
        stats = {"files": 0, "skipped": 0, "bytes": 0, "seconds": 0.0}
        total = sum(
            f.stat().st_size for f in files
            if f.name == "session_log.json" or there.get(f.name) != f.stat().st_size
        )
        started = time.monotonic()
        for f in files:
            if should_stop is not None and should_stop():
                log(f"Vault upload of '{session_dir_name}' paused: a session opened.")
                return None
            size = f.stat().st_size
            if f.name != "session_log.json" and there.get(f.name) == size:
                stats["skipped"] += 1
                continue
            if size >= _PROGRESS_MIN_BYTES:
                # One line per big file (the videos), so there's visible
                # progress through a multi-GB upload — the Stream Deck
                # shows it between sessions.
                log(f"Uploading to the vault: {stats['bytes'] / 1e9:.1f} of {total / 1e9:.1f} GB sent ({f.name})")
            try:
                self.upload_file(f, f"sessions/{session_dir_name}/{f.name}", should_stop=should_stop)
            except VaultError as e:
                if should_stop is not None and should_stop():
                    log(f"Vault upload of '{session_dir_name}' paused partway through {f.name}: a session opened.")
                else:
                    log(f"Vault upload of {f.name} failed: {e}")
                return None
            stats["files"] += 1
            stats["bytes"] += size
        stats["seconds"] = time.monotonic() - started
        return stats

    def _drop_stale_render_jobs(self, session_dir_name: str, there: dict, log: LogFn) -> None:
        base = f"sessions/{session_dir_name}"
        stale = ["render_jobs.json"]
        fd, tmp = tempfile.mkstemp(prefix=".render-jobs-", suffix=".json")
        os.close(fd)
        try:
            if self.download_file(f"{base}/render_jobs.json", Path(tmp)):
                jobs = json.loads(Path(tmp).read_text())
                stale += [name for name in jobs.get("cleanup") or [] if name in there]
        except (OSError, ValueError):
            pass
        finally:
            Path(tmp).unlink(missing_ok=True)
        if self.delete_paths([f"{base}/{name}" for name in stale]):
            log(f"Removed {session_dir_name}'s stale video jobs from the vault (its videos were made here): "
                f"{', '.join(stale)}")
            for name in stale:
                there.pop(name, None)

    # --- arbitrary vault files ---

    def upload_file(
        self, local_path: Path, vault_relative: str, should_stop: Callable[[], bool] | None = None,
    ) -> None:
        """Raises VaultError on failure — including `should_stop` turning
        true mid-upload, which cuts the body off (the server then discards
        the partial file: see its receive_file)."""
        size = local_path.stat().st_size
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(size),
            "X-Content-SHA256": _sha256_file(local_path),
        }
        path = f"/api/files/{self._q(vault_relative)}"
        try:
            with open(local_path, "rb") as f:
                body = _StoppableReader(f, should_stop) if should_stop is not None else f
                req = urllib.request.Request(self.url + path, data=body, method="PUT", headers=headers)
                if self.token:
                    req.add_header("Authorization", f"Bearer {self.token}")
                with _opener.open(req, timeout=_TRANSFER_TIMEOUT) as resp:
                    resp.read()
        except (urllib.error.URLError, OSError) as e:
            raise VaultError(_describe(e, self.url + path)) from e

    def download_file(self, vault_relative: str, local_path: Path) -> bool:
        """Download into `local_path` via a temp file beside it, renamed
        into place only once the whole body arrived — a dropped transfer
        never leaves a truncated file under the real name. Returns whether
        it succeeded (and the file now exists)."""
        return self._download(f"/api/files/{self._q(vault_relative)}", local_path, _TRANSFER_TIMEOUT)

    def download_take_video(self, take_filename: str, local_path: Path, camera: str = "") -> bool:
        """The video of completed take `take_filename` from `camera` (a
        label; "": the take's default), which the server cuts from that
        camera's session video on first request (and caches) — see
        take_video.py. The first request for a take can sit silent for
        minutes while that encode runs, hence the long timeout."""
        query = f"?camera={quote(camera, safe='')}" if camera else ""
        return self._download(
            f"/api/takes/{quote(take_filename, safe='')}/video{query}", local_path, _CLIP_TIMEOUT,
        )

    def download_take_original(self, take_filename: str, local_path: Path, legacy: bool = True) -> bool:
        """A lossless FLAC of completed take `take_filename`, which the
        server cuts back out of its session (see take_original.py). With
        legacy=False, never a legacy .flac take file itself, only a cut from
        the session (migrate_takes.py checks one against the other)."""
        return self._download(
            f"/api/takes/{quote(take_filename, safe='')}/original" + ("" if legacy else "?legacy=0"),
            local_path, _CLIP_TIMEOUT,
        )

    def _download(self, path: str, local_path: Path, timeout: float) -> bool:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".download-", dir=local_path.parent)
        try:
            with os.fdopen(fd, "wb") as out, self._request("GET", path, timeout=timeout) as resp:
                expected = int(resp.headers.get("Content-Length") or -1)
                written = 0
                while chunk := resp.read(_CHUNK):
                    out.write(chunk)
                    written += len(chunk)
            if expected >= 0 and written != expected:
                raise OSError(f"got {written} of {expected} bytes")
            os.replace(tmp_name, local_path)
            return True
        except (urllib.error.URLError, OSError, ValueError):
            Path(tmp_name).unlink(missing_ok=True)
            return False

    def list_files(self, vault_relative_dir: str) -> list[dict] | None:
        """[{"name", "size", "mtime"?}] of the files directly in a vault
        folder ("mtime" only from takeloom-vault 0.10+), or None if the
        vault couldn't be reached."""
        try:
            return self._json("GET", f"/api/list/{self._q(vault_relative_dir)}").get("files", [])
        except VaultError:
            return None

    def delete_paths(self, vault_relatives: list[str]) -> bool:
        """Permanently delete each path (a session directory, take files);
        one that's already gone is fine. Returns whether it succeeded."""
        if not vault_relatives:
            return True
        try:
            self._json("POST", "/api/delete", {"paths": vault_relatives})
            return True
        except VaultError:
            return False
