"""HTTP server: a JSON API for takeloom (token-authenticated) and a
browser UI for people (local-network only, no login).

API — every route except /api/pair* needs `Authorization: Bearer <token>`:

    POST   /api/pair                    {"client_name"} -> {"request_id", "code"}
    GET    /api/pair/<id>               -> {"status": "pending"|"approved"|"denied"|"expired", "token"?}
    GET    /api/ping                    -> {"ok", "hostname", "client", "encode", "version",
                                            "camera_uploads"}
                                           ("encode": this server makes session videos
                                           from render_jobs.json — render.py;
                                           "camera_uploads": phones can upload here directly)
    GET    /api/sessions                -> {"sessions": {name: session_log, ...}}
    GET    /api/setlist-edits           -> {"edits": [...]}: changes queued from the Completed Takes
                                           page for takeloom to make to its setlists (completed.py)
    POST   /api/setlist-edits/ack       {"ids": [...]} -> {"removed"}: made, and uploaded
    GET    /api/session-setlist?instrument=<label> -> {"setlist", "tracks", "requested", "overflow", "shuffle_minutes"}: what
                                         a session on that instrument plays (a node's "Up next"): its
                                         requested takes, then its overflow setlist, shuffled for
                                         shuffle_minutes if that's set on it (completed.py)
    GET    /api/requested-takes?instrument=<label> -> {"setlist", "tracks"}: the setlist entries of
                                         the songs a new take's been asked for on that instrument (the
                                         Completed Takes mixer's "Request new take"), for a node's
                                         "Requested takes" setlist
    GET    /api/instruments             -> {"instruments": [...], "configured"}: the studio's instruments,
                                           set up on the Instruments page (instruments.py), for every node
    PUT    /api/instruments             {"instruments"} -> the same: a node's own, kept only if none set yet
    GET    /api/compressor-settings     -> {"settings": {label: {...}}, "configured"}: each instrument
                                           label's compressor, set on the Completed Takes page (compressor.py)
    PUT    /api/compressor-settings     {"settings"} -> the same: a node's own, kept only if none set yet
    GET    /api/streaming               -> {"settings": {config field: value}, "configured"}: what a node
                                           streams with, set on the Streaming page (streaming.py)
    PUT    /api/streaming               {"settings"} -> the same: a node's own, kept only if none set yet
    GET    /api/inspiration             -> {"server", "api_key"}: the inspiration server, for a node
                                           with none of its own (inspiration.py)
    PUT    /api/inspiration             {"server", "api_key"} -> the same: a node's own, kept for the others
    GET    /api/deleted-sessions        -> {"deleted": [{"session", "takes", "deleted_at"}]}: sessions
                                           deleted from the web UI, for takeloom to drop too
    GET    /api/sessions/<name>/log     -> session_log.json
    GET    /api/instruments/<label>/usual-levels -> {"usual_peak_db", "usual_lufs", "sessions"}: how that
                                       instrument is usually recorded (levels.py), for a node's sound check
    GET    /api/sessions/<name>/levels  -> {"levels": how loud it was recorded, its normalization and any
                                       problems with it (levels.py), measured first if it hasn't been}
    PUT    /api/sessions/<name>/log     <- session_log.json (existing session only)
    GET    /api/list/<dir>              -> {"files": [{"name", "size"}]}
    GET    /api/files/<vault path>      -> raw bytes
    GET    /api/takes/<filename>/video  -> a completed take's video, cut from its session video
                                           on first request and cached (see takes.py);
                                           ?camera=<label>: from that camera (none: the
                                           camera on the program feed when it started)
    GET    /api/takes/<filename>/original -> a completed take's lossless FLAC, cut from its
                                           session (takes.py's original_for), for an exported mix;
                                           ?legacy=0: never a legacy .flac take file itself
    PUT    /api/files/<vault path>      <- raw bytes, X-Content-SHA256 header required
    POST   /api/delete                  {"paths": [...]} -> {}
    POST   /api/clients                 {"label", "key"} -> {"id", "token"}: a token for a device
                                           the caller vouches for (auth.py's delegate) — takeloom's
                                           studio server, for its phones and remote laptops
    GET    /api/clients                 -> {"clients": [{"id", "label", "key", "last_seen_at"}]}:
                                           the caller's delegated tokens
    POST   /api/clients/<id>/revoke     -> {}: drop one of the caller's own delegated tokens
    GET    /api/camera-uploads/<session>/<file>
                                        -> {"received", "size", "done"}: a phone's recording,
                                           uploaded here directly (camera_uploads.py)
    PUT    /api/camera-uploads/<session>/<file>?offset=<n>&size=<total>
                                        <- one chunk of it, at `offset` -> the same status;
                                           409 {"error", "received"} if that's not where it's up to
    GET    /api/camera-uploads/<session>/<file>/probe -> {"first_video_pts"}
    GET    /api/camera-uploads/<session>/<file>/audio -> its sound, mono 8 kHz float32 (for
                                           lining it up with the session: takeloom's sync.py)
    PUT    /api/youtube                 {"client_id", "client_secret", "refresh_token",
                                           "title_template", "description_template", "visibility"}
                                           -> {}: takeloom's YouTube account, for publishing
                                           edits from here (youtube.py); "" refresh_token forgets it

Browser UI:

    GET  /                       stats: hours recorded, in all and per instrument, and each
                                 instrument's last session (+ pending pairing requests)
    GET  /sessions               session list
    GET  /sessions/<name>        one session: video, songs, files
    GET  /completed              every completed take, by song, with a mixer (completed.py; its
                                 data from GET /completed/data)
    GET  /completed/titled       songs with takes and a working title (for "add by working title")
    GET  /completed/requests     {"requests": {label: [song]}, "songs", "instruments"}: the takes asked
                                 for, by instrument (the Setlists page's Requested takes section)
    GET  /completed/overflow-setlists  {"overflow": {label: setlist}, "setlists", "instruments"}: what each
                                 instrument plays once its requested takes are done (POST
                                 /completed/overflow-setlist); "instruments" every label configured
                                 on a node (camera_hub.py's configured_instruments)
    GET  /completed/working-titles  {"titles": {song: working title}}, to mark those songs wherever songs are picked
    POST /completed/mix|preferred-take|trim|working-title|request-take|overflow-setlist|compressor,  GET /completed/backing/<file>
    GET  /song/video|export?song=   a song's video mixer and export page (song_video.py), with
                                 GET /song/prepare-status|edit-status|publish-status|preview-status|frame?song=,
                                 POST /song/prepare|download|publish, /song/edit|preview|fill|plan|camera-copies?song=
    GET  /clients                paired devices
    GET  /instruments            the studio's instruments (instruments.py; web.py's instruments_page), with
                                 GET /instruments/data, POST /instruments/save|delete|merge
    POST /nodes/<id>/rpc         {"op", "args"}: run an operation on a recording node (BROWSER_NODE_OPS;
                                 camera_hub.py's node_rpc)
    GET  /setlists               the setlists, edited here and only here (setlists.py; web.py's projects_page;
                                 /projects redirects), with GET /setlists/data|setlist?name=|youtube-status?job=|
                                 artists?q=|titles?q=&artist=, POST /setlists/save|create|rename|delete|
                                 add-inspiration|add-song-set|add-youtube|search-filter, and POST
                                 /setlists/upload?setlist=&name=&track_name= (the body the file)
    GET  /streaming              the live stream's settings and its insets' layout over each phone's picture
                                 (streaming.py; web.py's streaming_page, data GET /streaming/data,
                                 saved POST /streaming/settings; GET /streaming/preview.jpg a small
                                 copy of what's going out, about once a second; GET
                                 /streaming/keep-awake.mp4 the tiny looping video that keeps the
                                 screen awake where the Wake Lock API isn't allowed)
    GET  /cameras                connected Takeloom Camera phones and recording nodes (camera_hub.py;
                                 its data from GET /cameras/data, previews /cameras/<id>/preview.jpg)
    GET  /media/<vault path>     file download/stream, with Range support (for <video> seeking)
    GET  /takes/<filename>/video  a take's video (as the API route above)
    POST /pairing/<id>/approve|deny,  POST /clients/<id>/revoke
    POST /sessions/<name>/delete  delete a session and the takes it filed (store.py's delete_session)
    POST /sessions/<name>/framing  {"file", "framing": {"crop": {x, y, w, h} or null, "center": {x, y}
                                 or null} or null}: how a camera is framed as a stream inset (framing.py)
    POST /cameras/<id>/framing   {"framing"}: a phone's framing for this setup (framing.py)
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import math
import mimetypes
import os
import re
import socket
import sys
from http import HTTPStatus
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import web
from .align import Aligner, merge_sources
from .auth import Auth, PairedClient
from .camera_uploads import CameraUploads, UploadConflict
from .edit import EditRenderer
from .render import Renderer
from .youtube import Publisher
from . import compressor
from .completed import REQUESTED_SETLIST, SESSION_SETLIST, EditError, Library
from .compressor import CompressorError
from .store import Vault, VaultPathError
from .takes import TakeVideoCache, TakeVideoError

# Tailscale hands out addresses from the CGNAT block, which Python doesn't
# count as "private" — but it's every bit as much "our own network".
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")

mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/ogg", ".opus")
mimetypes.add_type("audio/midi", ".mid")

_MAX_JSON_BODY = 32 * 1024 * 1024
# A request refused before its body was read gets that body read and
# discarded first, up to this size — otherwise closing the socket with
# unread data in it resets the connection, and the client sees "connection
# reset" instead of the actual error message. Bigger bodies (a whole
# session upload) aren't worth reading just to refuse; vault_client.py
# pings before uploading so auth problems surface before that point.
_MAX_DRAIN = 64 * 1024 * 1024


def is_local_network(ip: str) -> bool:
    """Loopback/private/link-local/Tailscale only — the same "never from
    the public internet, even if a port gets forwarded by mistake" rule
    takeloom's own remote server enforces (remote/server.py)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    if addr.is_private or addr.is_loopback or addr in _TAILSCALE:
        return True
    # A LAN machine's global IPv6 address: on one of this machine's own
    # IPv6 subnets.
    return addr.version == 6 and any(addr in net for net in _own_ipv6_networks())


_own_networks_cache: tuple[float, list] = (0.0, [])


def _own_ipv6_networks() -> list:
    """This machine's IPv6 subnets (global ones are what matter), from
    /proc/net/if_inet6 (Linux), re-read at most once a minute."""
    import time
    global _own_networks_cache
    read_at, nets = _own_networks_cache
    if time.monotonic() - read_at < 60:
        return nets
    nets = []
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            fields = line.split()
            if len(fields) < 3:
                continue
            hexaddr, prefix = fields[0], int(fields[2], 16)
            if not 0 < prefix <= 128:
                continue
            text = ":".join(hexaddr[i:i + 4] for i in range(0, 32, 4))
            net = ipaddress.ip_network(f"{text}/{prefix}", strict=False)
            if net.prefixlen < 128 and net.is_global:
                nets.append(net)
    except (OSError, ValueError):
        pass
    _own_networks_cache = (time.monotonic(), nets)
    return nets


def plain_ip(ip: str) -> str:
    """`ip` as the client knows itself: an IPv4 client of the dual-stack
    socket arrives as ::ffff:a.b.c.d."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    mapped = getattr(addr, "ipv4_mapped", None)
    return str(mapped) if mapped else ip


def log(msg: str) -> None:
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


class _HTTPError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


# What the web UI may run on a recording node (takeloom's node_rpc.py),
# with how long each may take: its cameras. (Not its setlists: they're the
# vault's, edited on the Setlists page — setlists.py.)
BROWSER_NODE_OPS: dict[str, float] = {
    "hostname": 10, "is_recording": 10, "session_cameras": 15, "camera_batteries": 15, "camera_versions": 15,
    "get_program_camera": 10, "set_program_camera": 15, "get_camera_framing": 10, "set_camera_framing": 15,
}
# Asked for constantly (polling, typing): not logged.
_QUIET_NODE_OPS = {"hostname", "is_recording", "session_cameras", "camera_batteries", "camera_versions", "get_program_camera",
                   "get_camera_framing"}


class VaultHTTPServer(ThreadingHTTPServer):
    """On "::" (the default) it listens on IPv6 and IPv4 both."""
    daemon_threads = True

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6:
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except (OSError, AttributeError):
                pass
        super().server_bind()

    def __init__(self, address, vault: Vault, auth: Auth, take_videos: TakeVideoCache, renderer: Renderer,
                 editor: EditRenderer, publisher: Publisher | None = None) -> None:
        self.vault = vault
        self.auth = auth
        self.take_videos = take_videos
        self.renderer = renderer
        self.editor = editor
        self.publisher = publisher
        self.camera_uploads = CameraUploads(vault)
        self.session_cameras = CameraUploads(vault, in_session=True)
        self.aligner = Aligner(vault, log)
        from .levels import Levels
        self.levels = Levels(vault, log)  # each session's loudness and normalization (levels.py)
        self.library = Library(vault, take_videos.dir.parent / "backing-playback", take_videos, log)
        self.library.levels = self.levels
        from .instruments import InstrumentStore
        self.instruments = InstrumentStore(vault.root)  # the studio's instruments (instruments.py)
        from .setlists import Setlists
        self.setlists = Setlists(vault, log)  # the setlists: edited here only (setlists.py)
        from .song_video import Songs
        self.songs = Songs(vault, self.library, log, editor)
        from .camera_hub import CameraHub
        self.camera_hub = CameraHub(vault, auth, self.session_cameras, self.aligner, socket.gethostname, log)
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, _Handler)

    def finish_request(self, request, client_address) -> None:
        """Takeloom Camera phones and recording nodes (camera_hub.py) share
        this port with the web pages and the API: their first byte starts a
        binary frame, where HTTP's is a letter."""
        from .camera_hub import frame_first_byte
        try:
            request.settimeout(_Handler.timeout)
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            return
        if first and frame_first_byte(first[0]):
            if is_local_network(client_address[0]):
                self.camera_hub.handle(request, plain_ip(client_address[0]))
            return
        super().finish_request(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server: VaultHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "takeloom-vault"
    # Seconds any one read or write on a connection may wait. Without it a
    # client that vanished mid-request (a phone off the Wi-Fi in the middle
    # of a chunk) held its thread forever — and, for a camera upload, the
    # file's "busy" flag (camera_uploads.py), so every later chunk of it
    # was refused. An idle keep-alive connection is closed after this too.
    timeout = 120

    # --- plumbing ---

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
        pass  # requests worth noting are logged explicitly below

    @property
    def ip(self) -> str:
        return plain_ip(self.client_address[0])

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _html(self, html: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(status, html.encode(), "text/html; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": location})

    def _drain_unread_body(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if self._body_read or not 0 < length <= _MAX_DRAIN:
            return
        self._body_read = True
        while length > 0:
            chunk = self.rfile.read(min(1024 * 1024, length))
            if not chunk:
                break
            length -= len(chunk)

    def _read_json(self) -> dict:
        self._body_read = True
        length = int(self.headers.get("Content-Length") or 0)
        if length > _MAX_JSON_BODY:
            raise _HTTPError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body too large")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError as e:
            raise _HTTPError(HTTPStatus.BAD_REQUEST, f"Invalid JSON body: {e}") from e
        if not isinstance(data, dict):
            raise _HTTPError(HTTPStatus.BAD_REQUEST, "JSON body must be an object")
        return data

    def _require_token(self) -> PairedClient:
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        client = self.server.auth.authenticate(token, self.ip)
        if client is None:
            raise _HTTPError(HTTPStatus.UNAUTHORIZED, "Missing or unrecognized vault token — pair this device first.")
        return client

    def _require_same_origin(self) -> None:
        """Browser form POSTs (approve/deny/revoke) have no token — the web
        UI is open to the LAN — so at least refuse ones submitted from some
        *other* site's page, which a browser always labels via Origin."""
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            raise _HTTPError(HTTPStatus.FORBIDDEN, "Cross-origin request refused")

    def _dispatch(self) -> None:
        if not is_local_network(self.ip):
            self._send(HTTPStatus.FORBIDDEN, b"Local network only\n", "text/plain")
            self.close_connection = True
            return
        path = unquote(urlsplit(self.path).path)
        api = path.startswith("/api/")
        self._body_read = False
        try:
            self._route(self.command, path)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            # An error can leave a request body (possibly a whole upload)
            # unread, so this connection can't be reused for another request.
            self.close_connection = True
            self._drain_unread_body()
            if isinstance(e, _HTTPError):
                status, title, message = e.status, e.status.phrase, str(e)
            elif isinstance(e, VaultPathError):
                status, title, message = HTTPStatus.BAD_REQUEST, "Bad path", str(e)
            else:  # keep serving; report what went wrong
                log(f"ERROR {self.command} {path} from {self.ip}: {type(e).__name__}: {e}")
                status, title, message = HTTPStatus.INTERNAL_SERVER_ERROR, "Error", f"{type(e).__name__}: {e}"
            if api:
                self._json({"error": message}, status)
            else:
                self._html(web.message_page(title, message), status)

    do_GET = do_HEAD = do_POST = do_PUT = _dispatch

    # --- routing ---

    def _route(self, method: str, path: str) -> None:
        vault, auth = self.server.vault, self.server.auth

        # Pairing — the only API calls allowed without a token.
        if path == "/api/pair" and method == "POST":
            name = str(self._read_json().get("client_name", ""))
            req = auth.request_pairing(name, self.ip)
            log(f"Pairing requested by {req.client_name} ({self.ip}), code {req.code} — approve it in the web UI")
            return self._json({"request_id": req.id, "code": req.code})
        if (m := re.fullmatch(r"/api/pair/([\w-]+)", path)) and method == "GET":
            return self._json(auth.poll(m.group(1), self.ip))

        if path.startswith("/api/"):
            client = self._require_token()
            return self._route_api(method, path[len("/api"):], client)

        # Browser UI.
        if method == "POST":
            self._require_same_origin()
            if m := re.fullmatch(r"/pairing/([\w-]+)/(approve|deny)", path):
                req = auth.decide(m.group(1), approve=m.group(2) == "approve")
                if req is not None:
                    log(f"Pairing for {req.client_name} ({req.ip}) {req.status} via web UI from {self.ip}")
                return self._redirect("/")
            if m := re.fullmatch(r"/sessions/([^/]+)/edit", path):
                # The timeline editor's plan: saved, and rendered to edit.mp4
                # in the background (edit.py).
                if vault.read_session_log(m.group(1)) is None:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {m.group(1)!r}")
                try:
                    status = self.server.editor.save_and_render(m.group(1), self._read_json())
                except ValueError as e:
                    return self._json({"state": "failed", "error": str(e)}, HTTPStatus.BAD_REQUEST)
                log(f"Edit of {m.group(1)} saved from {self.ip}; rendering")
                return self._json(status)
            if m := re.fullmatch(r"/sessions/([^/]+)/publish", path):
                # Publish the rendered edit to YouTube (youtube.py).
                if vault.read_session_log(m.group(1)) is None:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {m.group(1)!r}")
                body = self._read_json()
                try:
                    status = self.server.publisher.publish(
                        m.group(1), str(body.get("title") or ""), str(body.get("description") or ""),
                        str(body.get("privacy") or ""), str(body.get("license") or ""))
                except ValueError as e:
                    return self._json({"state": "failed", "error": str(e)}, HTTPStatus.BAD_REQUEST)
                return self._json(status)
            if m := re.fullmatch(r"/sessions/([^/]+)/framing", path):
                # A camera's framing for the stream's insets (framing.py).
                from . import framing
                from .cameras import session_cameras
                name = m.group(1)
                data = vault.read_session_log(name)
                if data is None:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}")
                body = self._read_json()
                file = str(body.get("file") or "")
                directory = vault.session_dir(name)
                if file not in {c.path.name for c in session_cameras(directory, data)}:
                    return self._json({"error": f"{file!r} isn't one of this session's cameras"}, HTTPStatus.BAD_REQUEST)
                try:
                    saved = framing.save_session(directory, framing.camera_key(data, file), body.get("framing"))
                except framing.FramingError as e:
                    return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
                log(f"Inset framing of {file} in {name} {'set' if saved else 'cleared'} via web UI from {self.ip}")
                return self._json({"framing": saved})
            if m := re.fullmatch(r"/cameras/([^/]+)/framing", path):
                # A phone's framing for this setup (framing.py): kept for
                # the session it's recording now, if any, and those it
                # starts next.
                from . import framing
                device = m.group(1)
                try:
                    saved = framing.set_phone(vault.root, device, self._read_json().get("framing"))
                except framing.FramingError as e:
                    return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
                sessions = [sid for sid, d in self.server.camera_hub.recording() if d == device]
                for sid in sessions:
                    framing.save_session(vault.session_dir(sid), device,
                                         {"crop": saved["crop"], "center": saved["center"]} if saved else None)
                log(f"Inset framing of phone {device} {'set' if saved else 'cleared'} via web UI from {self.ip}"
                    + (f"; and for session {', '.join(sessions)}" if sessions else ""))
                return self._json({"framing": saved, "sessions": sessions})
            if m := re.fullmatch(r"/sessions/([^/]+)/delete", path):
                name = m.group(1)
                if vault.read_session_log(name) is None and not vault.session_dir(name).is_dir():
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}")
                busy = (
                    "its videos are encoding" if self.server.renderer.status(name) in ("encoding", "queued") else
                    "its edit is rendering" if self.server.editor.status(name).get("state") in ("queued", "rendering") else
                    "it's uploading to YouTube" if self.server.publisher is not None
                    and self.server.publisher.status(name).get("state") in ("preparing", "uploading") else ""
                )
                if busy:
                    raise _HTTPError(HTTPStatus.CONFLICT, f"Can't delete this session while {busy} — try again once that's done.")
                try:
                    with self.server.aligner.lock:
                        takes = vault.delete_session(name)
                except FileNotFoundError:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}") from None
                log(f"Session {name} deleted via web UI from {self.ip}, with its {len(takes)} take(s)")
                return self._redirect("/sessions")
            if path == "/streaming/settings":
                from . import streaming
                try:
                    streaming.save(vault.root, self._read_json())
                except streaming.StreamingError as e:
                    raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
                log(f"Streaming settings saved via web UI from {self.ip}")
                return self._json(self._streaming_data())
            if path.startswith("/instruments/"):
                return self._instruments_post(path[len("/instruments/"):])
            if path.startswith("/completed/"):
                return self._completed_post(path[len("/completed/"):])
            if path.startswith("/setlists/"):
                return self._setlists_post(path[len("/setlists/"):])
            if path.startswith("/song/"):
                return self._song_post(path[len("/song/"):])
            if m := re.fullmatch(r"/nodes/(\w+)/rpc", path):
                return self._node_rpc(m.group(1))
            if m := re.fullmatch(r"/clients/(\w+)/revoke", path):
                if auth.revoke(m.group(1)):
                    log(f"Paired client {m.group(1)} revoked via web UI from {self.ip}")
                return self._redirect("/clients")
            raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")
        if method not in ("GET", "HEAD"):
            raise _HTTPError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed")
        if path == "/":
            return self._html(web.stats_page(vault.all_session_logs(), auth.pending_requests()))
        if path == "/sessions":
            return self._html(web.sessions_page(vault, vault.all_session_logs(), auth.pending_requests(), self.server.levels))
        if path == "/clients":
            return self._html(web.clients_page(list(auth.clients), auth.pending_requests()))
        if path == "/instruments":
            return self._html(web.instruments_page(auth.pending_requests()))
        if path == "/instruments/data":
            return self._json(self._instruments_data())
        if path == "/cameras":
            return self._html(web.cameras_page(auth.pending_requests()))
        if path == "/setlists":
            return self._html(web.projects_page(auth.pending_requests()))
        if path == "/projects":
            return self._redirect("/setlists")  # its old name
        if path.startswith("/setlists/"):
            return self._setlists_get(path[len("/setlists/"):])
        if path == "/streaming":
            return self._html(web.streaming_page(auth.pending_requests()))
        if path == "/streaming/data":
            return self._json(self._streaming_data())
        if path == "/streaming/preview.jpg":
            jpeg = self.server.camera_hub.stream_preview()
            if not jpeg:
                raise _HTTPError(HTTPStatus.NOT_FOUND, "Not streaming")
            return self._send(HTTPStatus.OK, jpeg, "image/jpeg", {"Cache-Control": "no-store"})
        if path == "/streaming/keep-awake.mp4":
            return self._send(HTTPStatus.OK, (Path(__file__).with_name("keep_awake.mp4")).read_bytes(), "video/mp4",
                              {"Cache-Control": "max-age=86400"})
        if path == "/cameras/data":
            hub = self.server.camera_hub
            from . import framing
            return self._json({"cameras": hub.cameras(), "nodes": hub.nodes(), "streams": hub.streams(),
                               "recording": [{"session": s, "device_id": d} for s, d in hub.recording()],
                               "framing": framing.phones(vault.root), "setup_hours": framing.SETUP_S / 3600})
        if m := re.fullmatch(r"/cameras/([^/]+)/preview\.jpg", path):
            jpeg = self.server.camera_hub.preview(m.group(1))
            if not jpeg:
                raise _HTTPError(HTTPStatus.NOT_FOUND, "No preview from that camera")
            return self._send(HTTPStatus.OK, jpeg, "image/jpeg", {"Cache-Control": "no-store"})
        if path == "/completed":
            return self._html(web.completed_page(auth.pending_requests()))
        if path == "/completed/titled":
            return self._json({"songs": self.server.library.titled_songs()})
        if path == "/completed/requests":
            return self._json(self.server.library.requests_overview())
        if path == "/completed/overflow-setlists":
            library = self.server.library
            return self._json({"overflow": library.overflow_setlists(), "setlists": library.setlist_names(),
                               "instruments": self.server.camera_hub.configured_instruments()})
        if path == "/completed/working-titles":
            from .completed import working_titles
            return self._json({"titles": working_titles(self.server.vault.root)})
        if path == "/completed/data":
            songs, projects = self.server.library.songs()
            return self._json({"songs": songs, "projects": projects, "pending": len(self.server.library.edits()),
                               "compressor": {"settings": self.server.library.compressors.all(),
                                              "presets": compressor.PRESETS, "limits": compressor.LIMITS}})
        if m := re.fullmatch(r"/completed/backing/([^/]+)", path):
            try:
                return self._send_file(self.server.library.backing_playback(m.group(1)))
            except EditError as e:
                raise _HTTPError(HTTPStatus.NOT_FOUND, str(e)) from e
        if path.startswith("/song/"):
            return self._song_get(path[len("/song/"):])
        if m := re.fullmatch(r"/sessions/([^/]+)/edit-status", path):
            return self._json(self.server.editor.status(m.group(1)))
        if m := re.fullmatch(r"/sessions/([^/]+)/publish-status", path):
            return self._json(self.server.publisher.status(m.group(1)))
        if m := re.fullmatch(r"/sessions/([^/]+)/edit-fill", path):
            # The timeline editor's automatic cuts (edit.auto_cuts), from each
            # camera's share of the time: decided here, where a check that
            # the performer's in shot can run (edit.usable).
            return self._json(self._edit_fill(m.group(1)))
        if m := re.fullmatch(r"/sessions/([^/]+)", path):
            data = vault.read_session_log(m.group(1))
            if data is None:
                raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {m.group(1)!r}")
            return self._html(web.session_page(vault, m.group(1), data, self.server.editor, self.server.publisher,
                                                self.server.levels))
        if path.startswith("/media/"):
            return self._send_file(vault.resolve(path[len("/media/"):]))
        if m := re.fullmatch(r"/takes/([^/]+)/video", path):
            return self._send_take_video(m.group(1))
        if path == "/favicon.ico":
            return self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    def _route_api(self, method: str, path: str, client: PairedClient) -> None:
        vault = self.server.vault
        label = client.label
        if path == "/ping" and method == "GET":
            return self._json({"ok": True, "hostname": socket.gethostname(), "client": label,
                               "encode": self.server.renderer.available, "version": _version(),
                               "camera_uploads": True, "camera_sources": True, "camera_hub": True})
        if path == "/clients" and method == "GET":
            return self._json({"clients": [
                {"id": c.id, "label": c.label, "key": c.key, "last_seen_at": c.last_seen_at}
                for c in list(self.server.auth.clients) if c.parent == client.id
            ]})
        if path == "/clients" and method == "POST":
            body = self._read_json()
            try:
                child, token = self.server.auth.delegate(
                    client, str(body.get("label") or ""), str(body.get("key") or ""), self.ip)
            except ValueError as e:
                raise _HTTPError(HTTPStatus.FORBIDDEN, str(e)) from e
            log(f"{label} ({self.ip}) vouched for {child.label}")
            return self._json({"id": child.id, "token": token})
        if (m := re.fullmatch(r"/clients/(\w+)/revoke", path)) and method == "POST":
            if self.server.auth.revoke(m.group(1), parent=client.id):
                log(f"{label} ({self.ip}) revoked its delegated client {m.group(1)}")
            return self._json({})
        if m := re.fullmatch(r"/camera-uploads/([^/]+)/([^/]+?)(/probe|/audio)?", path):
            return self._camera_upload(method, m.group(1), m.group(2), m.group(3) or "", label)
        if m := re.fullmatch(r"/sessions/([^/]+)/camera/([^/]+)", path):
            # A phone's recording, straight into its session's folder
            # (cameras as sources: align.py lines it up once it's in).
            return self._camera_upload(method, m.group(1), m.group(2), "", label, in_session=True)
        if path == "/sessions" and method == "GET":
            return self._json({"sessions": vault.all_session_logs()})
        if path == "/session-setlist" and method == "GET":
            instrument = (parse_qs(urlsplit(self.path).query).get("instrument") or [""])[0]
            if not instrument:
                raise _HTTPError(HTTPStatus.BAD_REQUEST, "?instrument=<label> required")
            entries = self.server.library.session_entries(instrument)
            log(f"{label}: Up next on {instrument}: "
                f"{entries['requested']} requested, then {entries['overflow'] or 'no overflow setlist'}"
                + (f" shuffled for {entries['shuffle_minutes']} min" if entries.get("shuffle_minutes") else ""))
            return self._json({"setlist": SESSION_SETLIST, **entries})
        if path == "/requested-takes" and method == "GET":
            instrument = (parse_qs(urlsplit(self.path).query).get("instrument") or [""])[0]
            if not instrument:
                raise _HTTPError(HTTPStatus.BAD_REQUEST, "?instrument=<label> required")
            return self._json({"setlist": REQUESTED_SETLIST, "tracks": self.server.library.requested_entries(instrument)})
        if path == "/setlist-edits" and method == "GET":
            return self._json({"edits": self.server.library.edits()})
        if path == "/setlist-edits/ack" and method == "POST":
            ids = self._read_json().get("ids") or []
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise _HTTPError(HTTPStatus.BAD_REQUEST, "'ids' must be a list of strings")
            removed = self.server.library.ack(ids)
            if removed:
                log(f"{label} ({self.ip}) applied {removed} queued setlist edit(s)")
            return self._json({"removed": removed})
        if path == "/instruments" and method in ("GET", "PUT"):
            from .instruments import InstrumentError
            store = self.server.instruments
            if method == "PUT":
                # A node's own list from before the vault had one: kept only
                # if there's none here yet. Returns what's in force.
                try:
                    if store.seed(self._read_json().get("instruments") or []):
                        log(f"{label} ({self.ip}) seeded the instruments with its own")
                except InstrumentError as e:
                    raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
            return self._json({"instruments": store.all(), "configured": store.configured()})
        if path == "/compressor-settings" and method == "GET":
            store = self.server.library.compressors
            return self._json({"settings": store.all(), "configured": store.configured()})
        if path == "/compressor-settings" and method == "PUT":
            # A node's own settings from before the vault had them: kept only
            # if nothing's been set here yet. Returns what's in force.
            store = self.server.library.compressors
            try:
                if store.seed(self._read_json().get("settings") or {}):
                    log(f"{label} ({self.ip}) seeded the compressor settings with its own")
            except CompressorError as e:
                raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
            return self._json({"settings": store.all(), "configured": store.configured()})
        if path == "/streaming" and method in ("GET", "PUT"):
            from . import streaming
            if method == "PUT":
                fields = self._read_json().get("settings")
                try:
                    if isinstance(fields, dict) and streaming.seed(vault.root, streaming.from_node(fields)):
                        log(f"{label} ({self.ip}) seeded the streaming settings with its own")
                except streaming.StreamingError as e:
                    raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
            settings, configured = streaming.load(vault.root)
            return self._json({"settings": streaming.for_node(settings), "configured": configured})
        if path == "/inspiration" and method in ("GET", "PUT"):
            from . import inspiration
            if method == "PUT":
                body = self._read_json()
                try:
                    before = inspiration.load()
                    after = inspiration.save(str(body.get("server") or ""), str(body.get("api_key") or ""))
                except ValueError as e:
                    raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
                if after != before:
                    log(f"{label} ({self.ip}) set the inspiration server to {after['server'] or '(none)'}")
            return self._json(inspiration.load())
        if path == "/deleted-sessions" and method == "GET":
            return self._json({"deleted": vault.deleted_sessions()})
        if (m := re.fullmatch(r"/sessions/([^/]+)/levels", path)) and method == "GET":
            # How loud the session was recorded, measured now if it hasn't
            # been (levels.py): a node asks as its post-processing ends.
            name = m.group(1)
            if vault.read_session_log(name) is None:
                raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}")
            self.server.levels.analyze(name, only_if_stale=True)
            return self._json({"levels": self.server.levels.report(name)})
        if (m := re.fullmatch(r"/instruments/([^/]+)/usual-levels", path)) and method == "GET":
            # How this instrument (a label) is usually recorded: a node's
            # sound check compares against it before a session (levels.py).
            from urllib.parse import unquote
            return self._json(self.server.levels.usual_levels(unquote(m.group(1))))
        if m := re.fullmatch(r"/sessions/([^/]+)/log", path):
            name = m.group(1)
            if method == "GET":
                data = vault.read_session_log(name)
                if data is None:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}")
                return self._json(data)
            if method == "PUT":
                try:
                    with self.server.aligner.lock:
                        vault.write_session_log(name, merge_sources(self._read_json(), vault.read_session_log(name)))
                    self.server.aligner.enqueue(name)
                    self.server.levels.enqueue(name)
                except FileNotFoundError:
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}") from None
                log(f"{label} ({self.ip}) updated sessions/{name}/session_log.json")
                return self._json({})
        if (m := re.fullmatch(r"/list/(.+)", path)) and method == "GET":
            return self._json({"files": vault.list_dir(m.group(1))})
        if (m := re.fullmatch(r"/takes/([^/]+)/video", path)) and method in ("GET", "HEAD"):
            return self._send_take_video(m.group(1))
        if (m := re.fullmatch(r"/takes/([^/]+)/original", path)) and method in ("GET", "HEAD"):
            try:
                # ?legacy=0: never a legacy .flac take file itself — takeloom's
                # migration (vault compress-takes) checks a cut against it.
                legacy = (parse_qs(urlsplit(self.path).query).get("legacy") or ["1"])[0] != "0"
                original = self.server.take_videos.original_for(m.group(1), use_legacy=legacy)
            except TakeVideoError as e:
                raise _HTTPError(HTTPStatus.NOT_FOUND, str(e)) from e
            return self._send_file(original)
        if path.startswith("/files/"):
            relative = path[len("/files/"):]
            if method in ("GET", "HEAD"):
                return self._send_file(vault.resolve(relative))
            if method == "PUT":
                if relative.startswith("projects/"):
                    raise _HTTPError(HTTPStatus.FORBIDDEN, "Setlists are the vault's, edited on its Setlists page: "
                                                           "a node doesn't send them.")
                return self._receive_file(relative, label)
        if path == "/youtube" and method == "PUT":
            from . import youtube
            youtube.save_credentials(self._read_json())
            log(f"{label} ({self.ip}) {'set' if youtube.credentials() else 'cleared'} the YouTube account")
            return self._json({})
        if path == "/delete" and method == "POST":
            paths = self._read_json().get("paths") or []
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise _HTTPError(HTTPStatus.BAD_REQUEST, "'paths' must be a list of strings")
            vault.delete(paths)
            log(f"{label} ({self.ip}) deleted: {', '.join(paths)}")
            return self._json({})
        raise _HTTPError(HTTPStatus.NOT_FOUND, f"No API route {method} /api{path}")

    # --- the web UI's operations on a recording node (camera_hub.py's node_rpc) ---

    def _node_rpc(self, node_id: str) -> None:
        from .camera_hub import RpcError
        body = self._read_json()
        op, args = str(body.get("op") or ""), body.get("args") or {}
        if op not in BROWSER_NODE_OPS or not isinstance(args, dict):
            return self._json({"error": f"{op!r} can't be run from the web UI"}, HTTPStatus.BAD_REQUEST)
        try:
            result = self.server.camera_hub.node_rpc(node_id, op, args, timeout=BROWSER_NODE_OPS[op])
        except RpcError as e:
            return self._json({"error": str(e)}, HTTPStatus.BAD_GATEWAY)
        if op not in _QUIET_NODE_OPS:
            node = self.server.camera_hub.node(node_id)
            log(f"Web UI ({self.ip}) ran {op} on {node.label if node else node_id}")
        return self._json(result)

    def _streaming_data(self) -> dict:
        from . import streaming, youtube
        from .insets import available
        settings, configured = streaming.load(self.server.vault.root)
        return {"settings": settings, "configured": configured, "presets": streaming.PRESETS,
                "visibility": list(streaming.VISIBILITY), "max_insets": streaming.MAX_INSETS,
                "youtube_connected": youtube.credentials() is not None, "insets_available": available(),
                "instruments": self.server.camera_hub.configured_instruments(refresh=False)}

    # --- the Instruments page (instruments.py) ---

    def _instruments_data(self) -> dict:
        from . import instruments
        from .compressor import LABELS
        from .completed import MIDI_LABEL, MIDI_VOICES
        store = self.server.instruments
        items = store.all()
        return {"instruments": items, "unlisted": instruments.unlisted(self.server.vault.root, items),
                "labels": LABELS, "midi_label": MIDI_LABEL, "voices": list(MIDI_VOICES)}

    def _instruments_post(self, what: str) -> None:
        from . import instruments
        store = self.server.instruments
        body = self._read_json()
        try:
            if what == "save":
                original = str(body.get("original") or "")
                item = store.save(body.get("instrument") or {}, original)
                log(f"Instrument {item['full_name']} {'saved' if original else 'added'} via web UI from {self.ip}"
                    + (f" (was {original})" if original and original != item["full_name"] else ""))
            elif what == "delete":
                name = str(body.get("full_name") or "")
                if not store.delete(name):
                    raise _HTTPError(HTTPStatus.NOT_FOUND, f"No instrument called {name!r}")
                log(f"Instrument {name} removed via web UI from {self.ip}")
            elif what == "merge":
                old, new = str(body.get("from") or ""), str(body.get("into") or "")
                if not any(i["full_name"] == new for i in store.all()):
                    raise _HTTPError(HTTPStatus.BAD_REQUEST, f"No instrument called {new!r} to merge into")
                changed = instruments.merge(self.server.vault.root, old, new)
                log(f"Sessions recorded as {old} merged into {new} via web UI from {self.ip}: {', '.join(changed)}")
            else:
                raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")
        except instruments.InstrumentError as e:
            raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
        return self._json(self._instruments_data())

    # --- the Setlists page (setlists.py) ---

    def _query(self, key: str) -> str:
        return (parse_qs(urlsplit(self.path).query).get(key) or [""])[0]

    def _setlists_data(self) -> dict:
        library = self.server.library
        return {"setlists": self.server.setlists.names(), "overflow": library.overflow_setlists(),
                "instruments": self.server.camera_hub.configured_instruments(refresh=False)}

    def _setlists_get(self, what: str) -> None:
        setlists = self.server.setlists
        try:
            if what == "data":
                return self._json(self._setlists_data())
            if what == "setlist":
                return self._json({"setlist": setlists.get(self._query("name"))})
            if what == "youtube-status":
                return self._json(setlists.youtube_status(self._query("job")))
            if what == "artists":
                return self._json({"suggestions": setlists.search_artists(self._query("q"))})
            if what == "titles":
                return self._json({"suggestions": setlists.search_titles(self._query("q"), self._query("artist"))})
        except EditError as e:
            return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    def _setlists_post(self, what: str) -> None:
        setlists = self.server.setlists
        try:
            if what == "upload":  # the body is the file itself
                self._body_read = True
                name = self._query("setlist")
                entry = setlists.add_upload(name, self._query("name"), self.rfile,
                                            int(self.headers.get("Content-Length") or 0), self._query("track_name"))
                log(f"From {self.ip}: setlist {name!r} + uploaded {entry['backing_track']}")
                return self._json({"entry": entry})
            body = self._read_json()
            name = str(body.get("setlist") or "")
            if what == "save":
                saved = setlists.save(name, body.get("data"))
                log(f"From {self.ip}: setlist {name!r} saved ({len(saved['tracks'])} songs)")
                return self._json({"setlist": saved})
            if what == "create":
                made = setlists.create(name)
                log(f"From {self.ip}: setlist {made!r} made")
                return self._json({"name": made, **self._setlists_data()})
            if what == "rename":
                new = setlists.rename(name, str(body.get("new_name") or ""))
                log(f"From {self.ip}: setlist {name!r} renamed {new!r}")
                return self._json({"name": new, **self._setlists_data()})
            if what == "delete":
                setlists.delete(name)
                log(f"From {self.ip}: setlist {name!r} deleted")
                return self._json(self._setlists_data())
            if what == "add-inspiration":
                entry = setlists.add_inspiration(name, body.get("track"))
                log(f"From {self.ip}: setlist {name!r} + {entry['name']!r}")
                return self._json({"entry": entry})
            if what == "add-song-set":
                into = body.get("into")
                slot = setlists.add_song_set(name, str(body.get("label") or ""), body.get("songs") or [],
                                             int(into) if into not in (None, "") else None)
                log(f"From {self.ip}: setlist {name!r} song set {slot['name']!r} ({len(slot['song_set'])} songs)")
                return self._json({"entry": slot})
            if what == "add-youtube":
                job = setlists.add_youtube(name, str(body.get("url") or ""))
                log(f"From {self.ip}: setlist {name!r} downloading {body.get('url')}")
                return self._json({"job": job})
            if what == "search-filter":
                return self._json({"tracks": setlists.search_filter(body.get("criteria") or {}, bool(body.get("all")))})
        except (EditError, TypeError, ValueError) as e:
            return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    # --- the Completed Takes page's changes (completed.py) ---

    def _completed_post(self, what: str) -> None:
        library, body = self.server.library, self._read_json()
        try:
            if what == "mix":
                volumes, muted = body.get("volumes") or {}, body.get("muted") or []
                if not isinstance(volumes, dict) or not isinstance(muted, list):
                    raise EditError("'volumes' must be an object and 'muted' a list")
                return self._json(library.save_mix(str(body.get("track_name") or ""), volumes, muted))
            if what == "working-title":
                song = str(body.get("track_name") or "")
                title = library.set_working_title(song, str(body.get("working_title") or ""))
                log(f"From {self.ip}: {song!r}'s working title -> {title!r}")
                return self._json({"working_title": title})
            if what == "overflow-setlist":
                instrument, name = str(body.get("instrument") or ""), str(body.get("setlist") or "")
                overflow = library.set_overflow_setlist(instrument, name)
                log(f"From {self.ip}: {instrument}'s overflow setlist -> {name or 'none'}")
                return self._json({"overflow": overflow})
            if what == "request-take":
                song, instrument = str(body.get("track_name") or ""), str(body.get("instrument") or "")
                wanted = body.get("requested") is not False
                track = body.get("track") if isinstance(body.get("track"), dict) else None
                if track and not song:
                    from .completed import inspiration_song_name
                    song = inspiration_song_name(track)
                requested = library.request_take(song, instrument, wanted, track)
                if wanted and track:
                    self.server.setlists.file_requested_song(track, song)
                log(f"From {self.ip}: {'asked for' if wanted else 'no longer asking for'} a new {instrument} take of {song!r}")
                return self._json({"requested": requested})
            if what == "preferred-take":
                edit = library.set_preferred_take(
                    str(body.get("take_filename") or ""), str(body.get("instrument") or ""),
                    str(body.get("new_filename") or "") or None)
                log(f"Queued from {self.ip}: {edit['song']!r} {edit['instrument']} take -> {edit['new_filename']}")
                return self._json(edit)
            if what == "trim":
                edit = library.set_trim(str(body.get("take_filename") or ""),
                                        float(body.get("trim_start_seconds") or 0), float(body.get("trim_end_seconds") or 0))
                log(f"Queued from {self.ip}: {edit['song']!r} trim {edit['trim_start_seconds']}s/{edit['trim_end_seconds']}s")
                return self._json(edit)
            if what == "compressor":
                label = str(body.get("label") or "")
                settings = self.server.library.compressors.set(label, body.get("settings"))
                log(f"From {self.ip}: {label} compressor -> " + (
                    "on, {threshold_db:g} dB, {ratio:g}:1, {attack_ms:g}/{release_ms:g} ms, +{makeup_gain_db:g} dB"
                    .format(**settings) if settings["enabled"] else "off"))
                return self._json({"label": label, "settings": settings})
        except (EditError, CompressorError, TypeError, ValueError) as e:
            return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    # --- a song's video and export (song_video.py) ---

    def _song_query(self) -> str:
        song = (parse_qs(urlsplit(self.path).query).get("song") or [""])[0]
        if not song:
            raise _HTTPError(HTTPStatus.BAD_REQUEST, "?song=<name> required")
        return song

    def _song_get(self, what: str) -> None:
        songs, song = self.server.songs, self._song_query()
        if what == "video":
            return self._html(web.song_video_page(songs, song))
        if what == "export":
            return self._html(web.song_export_page(songs, song))
        if what == "prepare-status":
            return self._json(songs.prepare_status(song))
        if what == "edit-status":
            return self._json(songs.render_status(song))
        if what == "publish-status":
            return self._json(songs.publish_status(song))
        if what == "preview-status":
            return self._json(songs.preview_status(song))
        if what == "frame":
            query = parse_qs(urlsplit(self.path).query)
            try:
                camera = int((query.get("camera") or [""])[0])
                t = float(query["t"][0]) if query.get("t") else None
                jpeg = songs.frame(song, camera, t if t is not None and math.isfinite(t) else None)
            except (ValueError, OSError) as e:
                raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
            return self._send(HTTPStatus.OK, jpeg, "image/jpeg", {"Cache-Control": "max-age=300"})
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    def _song_post(self, what: str) -> None:
        songs, body = self.server.songs, self._read_json()
        try:
            if what == "prepare":
                tracks = body.get("tracks") or []
                if not isinstance(tracks, list) or not all(isinstance(t, dict) for t in tracks):
                    raise EditError("'tracks' must be a list of objects")
                song = str(body.get("song") or "")
                log(f"From {self.ip}: mixing {song!r}'s audio for its video")
                return self._json(songs.prepare(song, tracks, float(body.get("trim_start_seconds") or 0),
                                                float(body.get("trim_end_seconds") or 0)))
            if what == "edit":
                song = self._song_query()
                status = songs.save_and_render(song, body)
                log(f"Video of {song!r} saved from {self.ip}; rendering")
                return self._json(status)
            if what == "preview":
                return self._json(songs.build_preview(self._song_query(), body))
            if what == "fill":
                return self._json(songs.fill(self._song_query(), body))
            if what == "plan":
                return self._json(songs.save(self._song_query(), body))
            if what == "camera-copies":
                return self._json(songs.camera_copies(self._song_query()))
            if what == "download":
                return self._json(songs.download(str(body.get("song") or ""), str(body.get("kind") or "")))
            if what == "publish":
                return self._json(songs.publish(str(body.get("song") or ""), str(body.get("description") or ""),
                                                str(body.get("privacy") or ""), str(body.get("license") or "")))
        except (EditError, TypeError, ValueError) as e:
            return self._json({"state": "failed", "error": str(e)}, HTTPStatus.BAD_REQUEST)
        raise _HTTPError(HTTPStatus.NOT_FOUND, "Not found")

    # --- a phone's recording, uploaded here directly ---

    def _camera_upload(self, method: str, session: str, file: str, what: str, label: str,
                       in_session: bool = False) -> None:
        uploads = self.server.session_cameras if in_session else self.server.camera_uploads
        if method in ("GET", "HEAD") and not what:
            return self._json(uploads.status(session, file))
        if method == "GET" and what == "/probe":
            try:
                return self._json({"first_video_pts": uploads.first_video_pts(session, file)})
            except FileNotFoundError as e:
                raise _HTTPError(HTTPStatus.NOT_FOUND, str(e)) from e
            except ValueError as e:
                raise _HTTPError(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
        if method == "GET" and what == "/audio":
            try:
                audio = uploads.audio_for(session, file)
            except FileNotFoundError as e:
                raise _HTTPError(HTTPStatus.NOT_FOUND, str(e)) from e
            except ValueError as e:
                raise _HTTPError(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
            try:
                return self._send_file(audio)
            finally:
                audio.unlink(missing_ok=True)
        if method == "PUT" and not what:
            query = parse_qs(urlsplit(self.path).query)
            length_header = self.headers.get("Content-Length")
            if length_header is None:
                raise _HTTPError(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
            try:
                offset = int((query.get("offset") or [""])[0])
                size = int((query.get("size") or [""])[0])
            except ValueError:
                raise _HTTPError(HTTPStatus.BAD_REQUEST, "?offset=<bytes>&size=<bytes> required") from None
            uploads.path(session, file)  # refuse a bad name before reading anything
            self._body_read = True
            try:
                status = uploads.append(session, file, offset, size, self.rfile, int(length_header))
            except UploadConflict as e:
                self._body_read = False  # not read: drained before answering
                self._drain_unread_body()
                return self._json({"error": str(e), "received": e.received}, HTTPStatus.CONFLICT)
            except ValueError as e:
                self.close_connection = True
                raise _HTTPError(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
            if status["done"]:
                where = f"sessions/{session}" if in_session else f"camera_uploads/{session}"
                log(f"{label} ({self.ip}) uploaded its recording {where}/{file} ({status['size']:,} bytes)")
                if in_session:
                    self.server.aligner.arrived(session, file)
            return self._json(status)
        raise _HTTPError(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed")

    # --- file transfer ---

    def _receive_file(self, relative: str, label: str) -> None:
        length_header = self.headers.get("Content-Length")
        expected = (self.headers.get("X-Content-SHA256") or "").strip()
        if length_header is None:
            raise _HTTPError(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
            raise _HTTPError(HTTPStatus.BAD_REQUEST, "X-Content-SHA256 header (hex SHA-256 of the body) required")
        self.server.vault.resolve(relative)  # refuse a bad path before reading anything
        session_log = re.fullmatch(r"sessions/([^/]+)/session_log\.json", relative)
        previous = self.server.vault.read_session_log(session_log.group(1)) if session_log else None
        self._body_read = True
        try:
            result = self.server.vault.receive_file(relative, self.rfile, int(length_header), expected)
        except ValueError as e:
            # The body may be only partly read — this connection's framing
            # is unrecoverable, so don't try to reuse it.
            self.close_connection = True
            raise _HTTPError(HTTPStatus.UNPROCESSABLE_ENTITY, str(e)) from e
        log(f"{label} ({self.ip}) uploaded {relative} ({result['size']:,} bytes)")
        # session_log.json is the last file of a session's upload: if it
        # left its videos to be encoded here, start on them; and line up
        # any camera recordings already here, keeping what this vault has
        # done with them since the studio machine's copy was written.
        if session_log:
            name = session_log.group(1)
            if previous is not None:
                with self.server.aligner.lock:
                    merged = merge_sources(self.server.vault.read_session_log(name) or {}, previous)
                    self.server.vault.write_session_log(name, merged)
            self.server.renderer.enqueue(name)
            self.server.aligner.enqueue(name)
            self.server.levels.enqueue(name)
        elif m := re.fullmatch(r"sessions/([^/]+)/([^/]+\.mp4)", relative):
            # Maybe a phone's recording, sent on by the studio machine (an
            # app that uploaded there): the same as one arriving directly.
            self.server.aligner.arrived(m.group(1), m.group(2))
        self._json(result)

    def _edit_fill(self, name: str) -> dict:
        """?shares=1,1,2&every=30: the editor's automatic cuts (edit.auto_cuts)."""
        from . import edit
        from .cameras import session_cameras, session_length
        data = self.server.vault.read_session_log(name)
        if data is None:
            raise _HTTPError(HTTPStatus.NOT_FOUND, f"No session named {name!r}")
        directory = self.server.vault.session_dir(name)
        query = parse_qs(urlsplit(self.path).query)
        cameras = session_cameras(directory, data)
        try:
            shares = edit.checked_shares([float(x) for x in (query.get("shares") or [""])[0].split(",") if x],
                                         len(cameras))
            every = min(max(float((query.get("every") or ["30"])[0]), 2.0), 3600.0)
        except ValueError as e:
            raise _HTTPError(HTTPStatus.BAD_REQUEST, str(e)) from e
        total = session_length(directory, data, cameras)
        return {"duration": total, "cuts": edit.auto_cuts(total, shares, every)}

    def _send_take_video(self, take_filename: str) -> None:
        # ?camera=<label>: that camera's view of the take; none: its default.
        camera = (parse_qs(urlsplit(self.path).query).get("camera") or [""])[0]
        try:
            path = self.server.take_videos.path_for(take_filename, camera)
        except TakeVideoError as e:
            raise _HTTPError(HTTPStatus.NOT_FOUND, str(e)) from e
        self._send_file(path)

    def _send_file(self, path) -> None:
        if not path.is_file():
            raise _HTTPError(HTTPStatus.NOT_FOUND, "File not found")
        size = path.stat().st_size
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        start, end, status = 0, size - 1, HTTPStatus.OK
        range_header = self.headers.get("Range", "")
        if m := re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip()):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            elif m.group(2):  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "text/plain",
                           {"Content-Range": f"bytes */{size}"})
                return
            status = HTTPStatus.PARTIAL_CONTENT
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("takeloom-vault")
    except Exception:
        return ""


def serve(vault: Vault, auth: Auth, take_videos: TakeVideoCache, host: str, port: int) -> None:
    take_videos.start_sweeper()
    renderer = Renderer(vault, log)
    renderer.start()
    editor = EditRenderer(vault, log, renderer.available)
    if host == "::":
        try:
            socket.socket(socket.AF_INET6, socket.SOCK_STREAM).close()
        except OSError as e:
            log(f"No IPv6 here ({e}): listening on IPv4 only.")
            host = "0.0.0.0"
    httpd = VaultHTTPServer((host, port), vault, auth, take_videos, renderer, editor, Publisher(vault, log, editor))
    httpd.aligner.start()
    httpd.levels.start()
    log(f"takeloom-vault serving {vault.root} on http://{socket.gethostname()}:{port} (pid {os.getpid()})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        sys.stdout.flush()
