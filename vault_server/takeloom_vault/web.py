"""Server-rendered HTML for the vault's browser UI: the session list (with
any pending pairing requests on top), one session's page (video player
with per-song jump links, its takes, its raw audio), and the paired-
clients page. Plain HTML + a few lines of inline JS — no build step, no
dependencies, same as the rest of this package."""

from __future__ import annotations

import datetime
import json
import re
import time
from html import escape
from pathlib import Path
from urllib.parse import quote

from .auth import PAIRING_TTL_SECONDS, PairedClient, PairingRequest
from .store import Vault
from .takes import camera_refs
from .completed import working_titles

_CSS = """
:root { color-scheme: light dark; --muted: #888; --line: #8884; --accent: #4a7dff; }
body { font: 15px/1.45 -apple-system, system-ui, sans-serif; margin: 0 auto; max-width: 1100px; padding: 1.2em; }
a { color: var(--accent); text-decoration: none; } a:hover { text-decoration: underline; }
h1 { font-size: 1.4em; margin: .2em 0 .8em; } h2 { font-size: 1.1em; margin: 1.6em 0 .5em; }
header { display: flex; gap: 1.2em; align-items: baseline; border-bottom: 1px solid var(--line); margin-bottom: 1em; }
header .brand { font-weight: 600; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: .45em .6em; border-bottom: 1px solid var(--line); vertical-align: top; }
th { font-weight: 600; font-size: .85em; color: var(--muted); }
.muted { color: var(--muted); } .small { font-size: .85em; }
.pill { display: inline-block; font-size: .75em; padding: .05em .55em; border-radius: 1em; border: 1px solid var(--line); margin-right: .25em; }
.banner { border: 2px solid #e0a800; border-radius: 8px; padding: .6em 1em; margin-bottom: 1.2em; }
.code { font: 600 1.3em ui-monospace, monospace; letter-spacing: .12em; }
button { font: inherit; padding: .25em .9em; border-radius: 6px; border: 1px solid var(--line); cursor: pointer; }
button.ok { background: #2e9d4f; color: #fff; border-color: #2e9d4f; }
a.button { display: inline-block; padding: .3em .9em; border: 1px solid var(--line); border-radius: 6px; text-decoration: none; }
a.button.ok { background: #2e9d4f; color: #fff; border-color: #2e9d4f; }
.steps { font-size: .95em; }
button.danger { color: #c44f6d; border-color: #c44f6d; background: none; }
button.danger:hover { background: #c44f6d; color: #fff; }
button.cam.on { background: #2a6db0; color: #fff; border-color: #2a6db0; }
video { width: 100%; max-height: 70vh; background: #000; border-radius: 6px; }
audio { width: 100%; max-width: 520px; }
.songs button { font-size: .85em; padding: .1em .6em; }
form { display: inline; }
.badge { display: inline-block; color: #fff; font-size: .75em; font-weight: 600; padding: .05em .45em; border-radius: 4px; margin-right: .25em; }
.wt { width: 100%; min-width: 10em; box-sizing: border-box; }
.wt.wt-saved { border-color: #2e9d57; }
.wt.wt-failed { border-color: #d33; }
.ct { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 1.6em; align-items: start; }
@media (max-width: 800px) { .ct { grid-template-columns: 1fr; } }
#mixer { position: sticky; top: .5em; border: 1px solid var(--line); border-radius: 8px; padding: .8em 1em; }
#mixer h2 { margin-top: 0; }
h1 button { font-size: .55em; vertical-align: middle; }
.transport { display: flex; gap: .6em; align-items: center; margin-bottom: .8em; }
.transport input[type=range] { flex: 1; }
.strips { display: flex; gap: 1em; overflow-x: auto; padding-bottom: .4em; }
.strip { display: flex; flex-direction: column; align-items: center; gap: .3em; min-width: 5.5em; font-size: .85em; }
.strip.empty { justify-content: flex-end; }
.strip label { align-self: flex-start; }
.fader { writing-mode: vertical-lr; direction: rtl; height: 170px; width: 1.6em; }
.pct { font-variant-numeric: tabular-nums; }
.buttons { display: flex; gap: .5em; align-items: center; flex-wrap: wrap; margin-top: .8em; }
.trim { margin-top: 1em; border-top: 1px solid var(--line); padding-top: .6em; }
.trim summary { cursor: pointer; font-weight: 600; }
.trimrow { display: flex; gap: .6em; align-items: center; flex-wrap: wrap; }
.trimrow input { width: 5.5em; }
.comp { margin: 0 0 1em; border: 1px solid var(--line); border-radius: 8px; padding: .5em 1em; }
.comp summary { cursor: pointer; font-weight: 600; }
.comp table input[type=number] { width: 5em; }
.comp tr.off input[type=number], .comp tr.off select { opacity: .45; }
.comp .saved { color: #2e9d57; } .comp .failed { color: #d33; }
.filters { display: flex; gap: 1em; align-items: center; flex-wrap: wrap; margin-bottom: .6em; }
tr.song { cursor: pointer; } tr.song:hover { background: #8881; } tr.song.on b { color: var(--accent); }
tr.take td { border-bottom: none; padding: .15em .6em .15em 2.2em; font-size: .85em; }
.tri { display: inline-block; width: 1.3em; color: var(--muted); }
.tabs { display: flex; gap: .3em; margin: .6em 0; flex-wrap: wrap; } .tabs button.on { border-color: var(--accent); color: var(--accent); }
.tab { border: 1px solid var(--line); border-radius: 6px; padding: .6em .8em; }
.ac { position: relative; display: inline-block; }
.ac .list { position: absolute; left: 0; right: 0; top: 100%; z-index: 5; background: var(--bg, #fff); border: 1px solid var(--line); border-top: none; max-height: 18em; overflow: auto; }
.sugg { padding: .25em .5em; cursor: pointer; font-size: .9em; } .sugg:hover { background: #8882; }
.rq-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(24em, 1fr)); gap: .8em; margin: .6em 0 1.4em; }
.rq-card { --inst: #616161; border: 1px solid var(--line); border-top: 5px solid var(--inst); border-radius: 8px;
           padding: .7em .9em; display: flex; flex-direction: column; gap: .55em;
           background: linear-gradient(color-mix(in srgb, var(--inst) 9%, transparent), transparent 3.2em); }
.rq-card.off { border-style: dashed; border-top-style: solid; opacity: .85; }
.rq-head { display: flex; align-items: center; gap: .6em; }
.rq-inst { background: var(--inst); color: #fff; font-weight: 700; padding: .12em .65em; border-radius: 1em; letter-spacing: .01em; }
.rq-count { font-size: .8em; font-weight: 600; color: var(--inst); }
.rq-list { list-style: none; margin: 0; padding: 0; }
.rq-list li { display: flex; align-items: center; gap: .5em; padding: .3em 0; border-bottom: 1px solid var(--line); }
.rq-list li:last-child { border-bottom: none; }
.rq-n { color: var(--muted); font-size: .8em; min-width: 1.2em; text-align: right; font-variant-numeric: tabular-nums; }
.rq-song { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: .92em; }
.rq-x { padding: 0 .45em; line-height: 1.4; color: var(--muted); background: none; border-color: transparent; }
.rq-x:hover { color: #d33; border-color: var(--line); }
.rq-empty { margin: 0; }
.ac.rq-add { display: block; } .rq-add input { width: 100%; box-sizing: border-box; padding: .3em .5em; }
.rq-then { display: flex; align-items: center; gap: .5em; font-size: .88em; border-top: 1px dashed var(--line); padding-top: .55em; margin-top: auto; }
.rq-then select { flex: 1; min-width: 0; }
.sec-head { display: flex; align-items: baseline; gap: .7em; flex-wrap: wrap; font-size: 1.3em; font-weight: 700;
            margin: 2.2em 0 .8em; padding: .5em .8em; border-left: 6px solid var(--accent); border-radius: 0 8px 8px 0;
            background: color-mix(in srgb, var(--accent) 10%, transparent); }
.sec-head:first-of-type { margin-top: .6em; }
.sec-head .sec-sub { font-size: .62em; font-weight: 400; color: var(--muted); }
.sec-head .sec-n { display: inline-flex; align-items: center; justify-content: center; width: 1.6em; height: 1.6em;
                   border-radius: 50%; background: var(--accent); color: #fff; font-size: .7em; align-self: center; }
.sl-bar { display: flex; align-items: center; gap: .5em; flex-wrap: wrap; margin: .4em 0 .8em; }
.sl-bar select#pj-project { font-size: 1.05em; font-weight: 600; min-width: 14em; }
.stats { display: flex; gap: 1em; flex-wrap: wrap; margin-bottom: 1.4em; }
.stat { border: 1px solid var(--line); border-radius: 8px; padding: .7em 1.1em; min-width: 9em; }
.stat .n { font-size: 1.8em; font-weight: 600; font-variant-numeric: tabular-nums; }
td.num { font-variant-numeric: tabular-nums; }
.lens.on, .air.on { border-color: var(--accent); color: var(--accent); font-weight: 600; }
/* A song with a working title: one being worked towards publishing, not a
   practice run. Marked the same wherever songs are listed or picked. */
.wt-name { color: #c98a00; font-weight: 600; }
.wt-name::before { content: "★ "; }
.wt-row, .wt-row:hover { background: #e0a80017; }
.wt-row:hover { background: #e0a80026; }
.wt-was { color: var(--muted); font-size: .85em; font-weight: normal; }
/* A session's Sound quality: each measurement beside its scale. */
.sq-row { display: grid; grid-template-columns: 15em minmax(0, 1fr); gap: 1em; align-items: center; padding: .6em 0; border-bottom: 1px solid var(--line); }
.sq-row .small { margin-top: .2em; }
.sq-val { font-size: 1.25em; font-weight: 600; font-variant-numeric: tabular-nums; margin: .1em 0 .2em; }
@media (max-width: 700px) { .sq-row { grid-template-columns: 1fr; } }
"""


def page(title: str, body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)} · Takeloom Vault</title><style>{_CSS}</style></head><body>"
        "<header><a class='brand' href='/'>Takeloom Vault</a><a href='/'>Stats</a><a href='/sessions'>Sessions</a>"
        "<a href='/completed'>Completed takes</a><a href='/setlists'>Setlists</a><a href='/cameras'>Cameras</a><a href='/streaming'>Streaming</a><a href='/instruments'>Instruments</a><a href='/clients'>Paired devices</a></header>"
        f"{body}</body></html>"
    )


def _media_url(relative: str) -> str:
    return "/media/" + quote(relative)


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _format_date(wall_time: str) -> str:
    try:
        dt = datetime.datetime.strptime(wall_time, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return wall_time
    return dt.strftime("%a %b %-d, %Y · %-I:%M %p")


def _format_size(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def _track_names(data: dict) -> list[str]:
    names: list[str] = []
    for e in data.get("events", []):
        name = e.get("track_name")
        if name and name not in names:
            names.append(name)
    return names


def _take_count(data: dict) -> int | None:
    if "takes" not in data:
        return None
    return sum(len(v) for v in (data.get("takes") or {}).values())


def _pairing_banner(pending: list[PairingRequest]) -> str:
    if not pending:
        return ""
    rows = []
    for req in pending:
        remaining = max(0, int(PAIRING_TTL_SECONDS - (time.time() - req.created)))
        rows.append(
            "<p><b>{name}</b> <span class='muted'>({ip})</span> wants to pair with this vault. "
            "Check that it shows code <span class='code'>{code}</span>, then "
            "<form method='post' action='/pairing/{id}/approve'><button class='ok'>Approve</button></form> "
            "<form method='post' action='/pairing/{id}/deny'><button>Deny</button></form> "
            "<span class='muted small'>expires in {mins}:{secs:02d}</span></p>".format(
                name=escape(req.client_name), ip=escape(req.ip), code=escape(req.code), id=quote(req.id),
                mins=remaining // 60, secs=remaining % 60,
            )
        )
    # Pending requests appear without the page being reloaded by hand.
    return "<div class='banner'>" + "".join(rows) + "</div>"


_GENERIC_PHONE_NAMES = {"", "iphone", "ipad", "ipod touch"}


def camera_model(phone: dict, data: dict) -> str:
    """The phone's model ("iPhone 16 Pro Max"): logged since takeloom
    started recording it; for an older session, from a program-camera
    event naming it ("Takeloom Camera: iPhone 13 mini"), else its own name
    if that says more than "iPhone". "" for a local camera / unknown."""
    if phone.get("model"):
        return phone["model"]
    device = f"takeloom-camera:{phone['device_id']}" if phone.get("device_id") else ""
    for e in data.get("events") or []:
        if device and e.get("event_type") == "program_camera" and e.get("camera") == device:
            label = (e.get("details") or "").split(";")[0].removeprefix("label=").strip()
            if label.startswith("Takeloom Camera: "):
                return label[len("Takeloom Camera: "):]
    name = (phone.get("client_name") or "").strip()
    if name.lower() in _GENERIC_PHONE_NAMES:
        return ""
    # "Chris's Galaxy S20 FE 5G" -> "Galaxy S20 FE 5G" (as takeloom's
    # phone_camera/models.py strip_owner).
    m = re.fullmatch(r"\S.*?['’]s (.+)", name)
    return m.group(1) if m else name


def camera_title(label: str, phone: dict, data: dict) -> str:
    """How a camera is named on these pages: always with the phone's model
    ("Iphone 16 · iPhone 16 Pro Max"; just the model when there's no name
    or the name already says it)."""
    model = camera_model(phone, data)
    label = (label or "").strip() or model or "Camera"
    if model and model.lower() not in label.lower():
        return f"{label} · {model}"
    return label


def session_videos(directory: Path, data: dict) -> list[tuple[str, str, str]]:
    """(title, file, camera label) of each finished camera video in a
    session: one per camera ("extra_cameras" lists every camera since
    cameras became a set), or session_video.mp4 for a session from before
    that. The label is what take refs name the camera by."""
    videos = []
    if (directory / "session_video.mp4").exists():
        phone = data.get("phone_camera") or {}
        label = phone.get("label") or data.get("camera_label") or ""
        videos.append((camera_title(label, phone, data), "session_video.mp4", label))
    for cam in data.get("extra_cameras") or []:
        file = cam.get("final_file") or ""
        if file and "/" not in file and (directory / file).exists():
            label = cam.get("label") or ""
            videos.append((camera_title(label, cam.get("phone_camera") or {}, data), file, label or file))
    return videos


_CAMERA_STATE_STYLE = {
    "full": ("#2e9d4f", "Full quality"),
    "lining": ("#2a6db0", "Lining up"),
    "stream": ("#e0a800", "Stream quality only"),
    "encoding": ("#2a6db0", "Encoding"),
    "missing": ("#c44f6d", "No video"),
}

_probe_cache: dict[tuple[str, int], str] = {}


def _video_resolution(path: Path) -> str:
    """"1920×1080" (cached per file version), or "" if it can't be read."""
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return ""
    if key not in _probe_cache:
        import subprocess
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                 "-of", "csv=p=0:s=x", str(path)], capture_output=True, text=True, timeout=10,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        _probe_cache[key] = out.replace("x", "×") if out else ""
    return _probe_cache[key]


def camera_statuses(directory: Path, data: dict) -> list[dict]:
    """Where each camera's video for this session stands, for showing on
    the session pages: {"title", "state", "detail", "resolution"}, state
    one of "full" (a phone's own recording, or a local camera's capture),
    "stream" (a phone's video made from its live preview feed, because its
    full-quality recording never reached takeloom — see takeloom's
    phone_camera/sync.py), "encoding" (left for this vault to encode and
    not done yet) or "missing"."""
    jobs_pending = set()
    if (directory / "render_jobs.json").is_file():
        try:
            jobs = json.loads((directory / "render_jobs.json").read_text()).get("jobs") or []
            jobs_pending = {j.get("output") for j in jobs if not j.get("done")}
        except (OSError, ValueError):
            pass

    def status(title: str, file: str, sync: dict, is_phone: bool, upload_file: str = "") -> dict:
        exists = bool(file) and "/" not in file and (directory / file).is_file()
        source = (sync or {}).get("source")
        if not exists:
            if file in jobs_pending:
                state, detail = "encoding", "Left for this vault to encode; not done yet."
            else:
                state, detail = "missing", "There's no video file for this camera."
        elif is_phone and source == "live feed":
            state = "stream"
            detail = ("Made from the phone's live preview stream: its full-quality recording never reached "
                      "takeloom. If it's still on the phone, open Takeloom Camera there and it'll upload, "
                      "then replace this.")
            part = directory / (upload_file + ".part") if upload_file else None
            if part is not None and part.is_file():
                detail += f" (A cut-off upload of {_format_size(part.stat().st_size)} is also here.)"
        else:
            state = "full"
            if not is_phone:
                detail = "Recorded by takeloom from a camera attached to the studio machine."
            elif (sync or {}).get("late"):
                detail = "The phone's own recording (it arrived after the session was processed)."
            else:
                detail = "The phone's own recording."
            if is_phone and sync.get("method") == "clock":
                detail += " Lined up by clock sync only (no audio match), so sync may be off by a frame or two."
        return {"title": title, "state": state, "detail": detail,
                "resolution": _video_resolution(directory / file) if exists else ""}

    found = []
    phone = data.get("phone_camera") or {}
    if phone or (directory / "session_video.mp4").exists():
        label = phone.get("label") or data.get("camera_label") or ""
        found.append(status(camera_title(label, phone, data), "session_video.mp4", data.get("video_sync") or {},
                            bool(phone)))
    for cam in data.get("extra_cameras") or []:
        cam_phone = cam.get("phone_camera") or {}
        found.append(status(camera_title(cam.get("label") or "", cam_phone, data), cam.get("final_file") or "",
                            cam.get("video_sync") or {}, bool(cam_phone), cam.get("upload_file") or ""))
    return found


def _camera_status_table(statuses: list[dict]) -> str:
    rows = []
    for st in statuses:
        color, word = _CAMERA_STATE_STYLE[st["state"]]
        rows.append(
            f"<tr><td>{escape(st['title'])}</td>"
            f"<td><span class='pill' style='border-color:{color};color:{color}'>{word}</span></td>"
            f"<td class='muted small'>{escape(st['resolution'])}</td>"
            f"<td class='small'>{escape(st['detail'])}</td></tr>"
        )
    return "<h2>Cameras</h2><table>" + "".join(rows) + "</table>"


def _video_column(statuses: list[dict], has_video: bool) -> str:
    """The sessions list's Video cell: ▶, plus what's not right yet."""
    states = [st["state"] for st in statuses]
    marks = []
    if "stream" in states:
        n = states.count("stream")
        marks.append(f"<span class='pill' style='border-color:#e0a800;color:#e0a800' "
                     f"title='{n} camera(s) only have the live preview stream'>stream quality</span>")
    if "encoding" in states:
        marks.append("<span class='pill' style='border-color:#2a6db0;color:#2a6db0'>encoding</span>")
    if "missing" in states and has_video:
        marks.append("<span class='pill' style='border-color:#c44f6d;color:#c44f6d'>camera missing</span>")
    return ("▶ " if has_video else "") + "".join(marks)


def _framing_warning(vault: Vault, name: str, directory: Path, data: dict) -> str:
    """A ⚠ after a session on the list if a camera of it has no center
    point for the stream's insets (framing.py)."""
    from .cameras import session_cameras
    from .framing import missing_centers
    try:
        missing = missing_centers(directory, data, session_cameras(directory, data))
    except Exception:  # noqa: BLE001 — the list still shows
        return ""
    if not missing:
        return ""
    tip = "No inset center point for " + ", ".join(missing) + ": set it on the session's page"
    return (f" <a href='/sessions/{quote(name)}#framing' title='{escape(tip)}' "
            "style='color:#d97a00;text-decoration:none;font-weight:600'>⚠</a>")


def _levels_mark(name: str, report: dict | None) -> str:
    """The session list's mark for a session whose recording level has a
    problem (levels.py)."""
    problems = (report or {}).get("problems") or []
    if not problems:
        return ""
    tip = "; ".join(p["title"] for p in problems)
    return (f" <a class='pill' href='/sessions/{quote(name)}#levels' title='{escape(tip)}' "
            "style='color:#d97a00;border-color:#d97a00;text-decoration:none'>sound quality</a>")


def sessions_page(vault: Vault, logs: dict[str, dict], pending: list[PairingRequest], levels=None) -> str:
    rows = []
    unframed = 0
    reports = levels.reports() if levels is not None else {}
    for name, data in sorted(
        logs.items(), key=lambda kv: (kv[1].get("events") or [{}])[0].get("wall_time", ""), reverse=True,
    ):
        events = data.get("events") or []
        directory = vault.session_dir(name)
        has_video = bool(session_videos(directory, data))
        statuses = camera_statuses(directory, data)
        takes = _take_count(data)
        tracks = _track_names(data)
        warning = _framing_warning(vault, name, directory, data)
        unframed += bool(warning)
        warning += _levels_mark(name, reports.get(name))
        rows.append(
            "<tr><td><a href='/sessions/{q}'>{date}</a>{framing}</td><td>{project}</td><td>{instrument}</td>"
            "<td>{duration}</td><td>{songs}</td><td>{takes}</td><td>{video}</td><td class='muted small'>{size}</td></tr>".format(
                q=quote(name),
                framing=warning,
                date=escape(_format_date(events[0]["wall_time"]) if events else name),
                project=escape(data.get("project", "")),
                instrument=escape(data.get("instrument", "")),
                duration=_format_duration(events[-1]["timestamp"]) if events else "",
                songs=len(tracks),
                takes="<span class='muted'>pending</span>" if takes is None else takes,
                video=_video_column(statuses, has_video),
                size=_format_size(vault.session_size(name)),
            )
        )
    table = (
        "<table><tr><th>Date</th><th>Setlist</th><th>Instrument</th><th>Length</th><th>Songs</th>"
        "<th>Takes</th><th>Video</th><th>Size</th></tr>" + "".join(rows) + "</table>"
        if rows else "<p class='muted'>No sessions in the vault yet.</p>"
    )
    if unframed:
        table = ("<p class='muted small'><span style='color:#d97a00;font-weight:600'>⚠</span> A camera of that "
                 "session has no center point for the live stream's insets: set it on the session's page, in "
                 f"Inset framing ({unframed} session{'s' if unframed != 1 else ''}).</p>" + table)
    refresh = "<meta http-equiv='refresh' content='5'>" if pending else ""
    return page("Sessions", refresh + _pairing_banner(pending) + f"<h1>Sessions <span class='muted small'>{len(rows)}</span></h1>" + table)


def _session_start(data: dict) -> datetime.datetime | None:
    events = data.get("events") or []
    try:
        return datetime.datetime.strptime(events[0]["wall_time"], "%Y-%m-%d %H:%M:%S") if events else None
    except (KeyError, ValueError):
        return None


def _session_length(data: dict) -> float:
    events = data.get("events") or []
    try:
        return max(0.0, float(events[-1].get("timestamp") or 0)) if events else 0.0
    except (TypeError, ValueError):
        return 0.0


def _format_hours(seconds: float) -> str:
    h, m = divmod(int(round(seconds / 60)), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _format_ago(when: datetime.datetime, now: datetime.datetime) -> str:
    days = (now.date() - when.date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


def stats_page(logs: dict[str, dict], pending: list[PairingRequest], now: datetime.datetime | None = None) -> str:
    """The home page: how much has been recorded, in all and per
    instrument, and how long since each instrument last had a session."""
    now = now or datetime.datetime.now()
    total = 0.0
    per: dict[str, dict] = {}
    for data in logs.values():
        length = _session_length(data)
        total += length
        name = data.get("instrument") or "Unknown instrument"
        row = per.setdefault(name, {"seconds": 0.0, "sessions": 0, "takes": 0, "last": None, "last_name": ""})
        row["seconds"] += length
        row["sessions"] += 1
        row["takes"] += _take_count(data) or 0
        start = _session_start(data)
        if start and (row["last"] is None or start > row["last"]):
            row["last"] = start
    total_takes = sum(r["takes"] for r in per.values())
    tiles = "".join(
        f"<div class='stat'><div class='n'>{escape(n)}</div><div class='muted small'>{escape(label)}</div></div>"
        for n, label in (
            (_format_hours(total), "recorded in all"),
            (str(len(logs)), "sessions"),
            (str(total_takes), "takes"),
            (str(len(per)), "instruments"),
        )
    )
    rows = "".join(
        "<tr><td>{name}</td><td class='num'>{hours}</td><td class='num'>{sessions}</td><td class='num'>{takes}</td>"
        "<td>{ago}</td></tr>".format(
            name=escape(name),
            hours=_format_hours(r["seconds"]),
            sessions=r["sessions"],
            takes=r["takes"],
            ago=(f"{_format_ago(r['last'], now)} <span class='muted small'>· {escape(r['last'].strftime('%a %b %-d, %Y'))}</span>"
                 if r["last"] else "<span class='muted'>unknown</span>"),
        )
        for name, r in sorted(per.items(), key=lambda kv: kv[1]["seconds"], reverse=True)
    )
    table = (
        "<h2>By instrument</h2><table><tr><th>Instrument</th><th>Recorded</th><th>Sessions</th><th>Takes</th>"
        "<th>Last session</th></tr>" + rows + "</table>"
        if per else "<p class='muted'>No sessions in the vault yet.</p>"
    )
    refresh = "<meta http-equiv='refresh' content='5'>" if pending else ""
    return page("Stats", refresh + _pairing_banner(pending) + "<h1>Stats</h1>"
                f"<div class='stats'>{tiles}</div>" + table + "<p class='small'><a href='/sessions'>All sessions →</a></p>")


_EDIT_COLORS = ["#2a6db0", "#d0702a", "#2e9d4f", "#9b4fc4", "#c4a72a", "#c44f6d"]


def _stage_player(rel: str, videos: list[tuple[str, str, str]], shifts: list[float],
                  footer_entries: list[list] | None = None, mics: list[str] | None = None) -> str:
    """For an older session (muxed camera videos; a sources session has
    _sources_player): every camera's video stacked and played together, in
    step, showing one at a time: the one the editor's timeline says
    (Preview edit: the final video as it'll render, cutting as it plays), or
    the one picked with its button. The sound plays from the first camera's
    video (they all carry the session's same two tracks), which the others
    follow, as the render does. Its own controls, since a video's built-in
    ones can't sit over the others. Others drifting more than 0.2 s are
    pulled back into step.
    `shifts`: each video's sync shift (edit.time_shift), so session time T
    is T + shift in that file. `footer_entries` (footer.schedule; None:
    the videos carry their own): the footer, drawn over the picture with
    the camera showing, as the render will draw it. `mics` (URLs of the
    phones' mic tracks, on the session timeline): an Audio switch between
    Processed (the session's, from the audio interface) and Atmospheric
    (those played together, the videos muted). Exposes STAGE for the
    editor."""
    import json as _json
    buttons = "".join(
        f"<button class='cam{' on' if i == 0 else ''}' onclick='STAGE.manual({i})'>{escape(title)}</button>"
        for i, (title, _file, _label) in enumerate(videos)
    )
    angles = "".join(
        f"<video src='{_media_url(rel + '/' + file)}' preload='auto' playsinline muted "
        f"style='position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:{1 if i == 0 else 0}'></video>"
        for i, (_title, file, _label) in enumerate(videos)
    )
    titles = [title for title, _file, _label in videos]
    # The footer: a translucent strip 1/24 of the picture's height, like
    # the one edit.py draws (footer.py), sized from the stage as it resizes.
    footer_div = ("<div id='st-footer' style='position:absolute;left:0;right:0;bottom:0;background:rgba(0,0,0,.43);"
                  "color:rgba(255,255,255,.92);white-space:nowrap;overflow:hidden;display:flex;align-items:center;"
                  "pointer-events:none;font-family:\"DejaVu Sans\",Helvetica,Arial,sans-serif'></div>"
                  if footer_entries is not None else "")
    return (
        f"<p>{buttons if len(videos) > 1 else ''}</p>"
        f"<div id='stage' style='position:relative;width:100%;aspect-ratio:16/9;background:#000;border-radius:6px;overflow:hidden'>{angles}{footer_div}</div>"
        "<div style='display:flex;gap:.6em;align-items:center;margin:.4em 0'>"
        "<button id='st-play' onclick='STAGE.toggle()' style='min-width:3em'>▶</button>"
        "<input id='st-seek' type='range' min='0' max='1000' value='0' style='flex:1'>"
        "<span id='st-time' class='small muted'>0:00</span>"
        + ("<label class='small'><input id='st-follow' type='checkbox' checked> Preview edit</label>" if len(videos) > 1 else
           "<input id='st-follow' type='checkbox' checked hidden>")
        + "</div>"
        + (("<p class='small'>Audio: <label><input type='radio' name='st-audio' value='processed' checked "
            "onchange='STAGE.setAudio(this.value)'> Processed (audio interface)</label> "
            "<label><input type='radio' name='st-audio' value='atmospheric' onchange='STAGE.setAudio(this.value)'> "
            f"Atmospheric ({len(mics)} phone mic{'s' if len(mics) != 1 else ''})</label></p>"
            "<div id='stage-mics' hidden>"
            + "".join(f"<audio src='{url}' preload='auto'></audio>" for url in mics) + "</div>")
           if mics else "")
        + f"<script>var STAGE=(function(SH,FOOT,TITLES){{"
        "var V=[].slice.call(document.querySelectorAll('#stage video')),master=0,shown=0,manual=0,camAt=null,playing=false,drag=false;"
        "var A=[].slice.call(document.querySelectorAll('#stage-mics audio')),mode='processed';"
        "var seekEl=document.getElementById('st-seek'),follow=document.getElementById('st-follow');"
        "function fmt(t){t=Math.max(0,Math.round(t));return Math.floor(t/60)+':'+String(t%60).padStart(2,'0');}"
        "function now(){return V[master].currentTime-SH[master];}"
        "function dur(){return Math.max(0,(V[master].duration||0)-SH[master]);}"
        "function show(i){if(i===shown)return;V[shown].style.opacity=0;V[i].style.opacity=1;shown=i;"
        "document.querySelectorAll('button.cam').forEach(function(b,j){b.classList.toggle('on',j===i);});}"
        "function setMaster(i){master=i;V.forEach(function(v,j){v.muted=mode==='atmospheric'||j!==i;});}"
        "function setAudio(m){mode=m;setMaster(master);if(m!=='atmospheric')A.forEach(function(a){a.pause();});else if(playing)align();"
        "document.querySelectorAll('input[name=st-audio]').forEach(function(r){r.checked=r.value===m;});}"
        "function align(){var T=now();V.forEach(function(v,j){if(j===master)return;var w=T+SH[j];"
        "if(Math.abs(v.currentTime-w)>0.2)v.currentTime=Math.max(0,w);if(playing&&v.paused)v.play().catch(function(){});});"
        "if(mode==='atmospheric')A.forEach(function(a){if(Math.abs(a.currentTime-T)>0.25)a.currentTime=Math.max(0,T);"
        "if(playing&&a.paused)a.play().catch(function(){});});}"
        "function seek(T){V.forEach(function(v,j){v.currentTime=Math.max(0,T+SH[j]);});A.forEach(function(a){a.currentTime=Math.max(0,T);});}"
        "function play(){playing=true;document.getElementById('st-play').textContent='❚❚';"
        "V[master].play().catch(function(){});align();}"
        "function pause(){playing=false;document.getElementById('st-play').textContent='▶';V.forEach(function(v){v.pause();});A.forEach(function(a){a.pause();});}"
        "var footEl=document.getElementById('st-footer'),footText='';"
        "function fit(){if(!footEl)return;var h=document.getElementById('stage').clientHeight,b=Math.max(14,h/24);"
        "footEl.style.height=b+'px';footEl.style.fontSize=Math.max(9,b*0.6)+'px';footEl.style.paddingLeft=(14*h/1080)+'px';}"
        "window.addEventListener('resize',fit);fit();"
        "function footer(T){if(!footEl||!FOOT)return;var t=FOOT[0][1];for(var i=0;i<FOOT.length&&FOOT[i][0]<=T;i++)t=FOOT[i][1];"
        "t=t+'   \u2022   '+TITLES[shown];if(t!==footText){footText=t;footEl.textContent=t;}}"
        "function frame(){var T=now();show(follow.checked&&camAt?camAt(T):manual);footer(T);"
        "if(!drag&&dur())seekEl.value=Math.round(1000*T/dur());"
        "document.getElementById('st-time').textContent=fmt(T)+' / '+fmt(dur());if(playing)align();requestAnimationFrame(frame);}"
        "seekEl.addEventListener('input',function(){drag=true;seek(seekEl.value/1000*dur());});"
        "seekEl.addEventListener('change',function(){drag=false;});"
        "V.forEach(function(v){v.addEventListener('ended',function(){if(v===V[master])pause();});});"
        "setMaster(0);requestAnimationFrame(frame);"
        "return{duration:dur,seek:seek,play:play,pause:pause,toggle:function(){playing?pause():play();},"
        "setMaster:setMaster,setCamAt:function(f){camAt=f;},setAudio:setAudio,audio:function(){return mode;},"
        "manual:function(i){follow.checked=false;manual=i;show(i);},"
        "following:function(){return follow.checked;},"
        "ready:function(cb){var m=V[0];if(m.readyState>=1)cb();else m.addEventListener('loadedmetadata',function f(){m.removeEventListener('loadedmetadata',f);cb();});},"
        "element:function(){return document.getElementById('stage');}};"
        f"}})({_json.dumps(shifts)},{_json.dumps(footer_entries)},{_json.dumps(titles)});</script>"
    )


def _sources_player(rel: str, cameras, mix_url: str, urls: list[str] | None = None,
                    clean_url: str | None = None) -> str:
    """The player for a session whose cameras are sources (cameras.py): the
    session's own sound (its mix reference) is the clock, and every
    camera's own file follows it, placed by its alignment — file time
    (T - zero) / (1 + drift) for session time T — played at 1 / (1 + drift),
    nudged up to 2% faster or slower toward where it should be (a muted
    video: no one hears it), and re-seeked if it's ever 0.15 s off (a stall) —
    not while a seek's still going, nor again within 1.5 s: re-seeking a
    video still buffering from the last one restarts it, and it never plays.
    Checked in headless Chrome with a camera at 40 times real drift: held
    within about a frame. Only the camera on screen and those the
    timeline cuts to in the next LEAD s (so they're already running when
    their cut comes) play; the rest stay paused — decoding every camera at once
    (a song's can be ten phones' full-size videos) stalls them all. And
    only those buffer (preload='auto' once they're wanted, 'metadata' till
    then): a browser opens six connections to a server, and ten videos
    buffering at once leave the ones cut to later none. Shows one camera at a time: the one the
    editor's timeline says (Preview edit), or the one picked with its
    button. Atmospheric plays the phones' own recordings (their own mics)
    instead of the mix. Same STAGE interface as _stage_player, for the editor.
    `urls`: each camera's video, if they're not all in `rel` (a song's
    cameras come from several sessions: song_video.py). `clean_url`: the
    session's mix without the backing track (same timeline), played by
    default when there is one; the Backing track box switches the clock to
    the full mix (`mix_url`) and back, at the same moment."""
    import json as _json
    buttons = "".join(
        f"<button class='cam{' on' if i == 0 else ''}' onclick='STAGE.manual({i})'>{escape(cam.title)}</button>"
        for i, cam in enumerate(cameras)
    )
    angles = "".join(
        f"<video src='{urls[i] if urls else _media_url(rel + '/' + cam.path.name)}' "
        f"preload='{'auto' if i == 0 else 'metadata'}' playsinline muted "
        f"style='position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:{1 if i == 0 else 0}'></video>"
        for i, cam in enumerate(cameras)
    )
    place = [[cam.file_zero_s, cam.drift, cam.has_mic] for cam in cameras]
    mics = sum(1 for cam in cameras if cam.has_mic)
    return (
        f"<p>{buttons if len(cameras) > 1 else ''}</p>"
        f"<div id='stage' style='position:relative;width:100%;aspect-ratio:16/9;background:#000;border-radius:6px;overflow:hidden'>{angles}</div>"
        f"<audio id='st-clock' src='{mix_url}' preload='{'metadata' if clean_url else 'auto'}'></audio>"
        + (f"<audio id='st-clean' src='{clean_url}' preload='auto'></audio>" if clean_url else "")
        + "<div style='display:flex;gap:.6em;align-items:center;margin:.4em 0'>"
        "<button id='st-play' onclick='STAGE.toggle()' style='min-width:3em'>▶</button>"
        "<input id='st-seek' type='range' min='0' max='1000' value='0' style='flex:1'>"
        "<span id='st-time' class='small muted'>0:00</span>"
        + ("<label class='small' title='Play the backing track along with the session'>"
           "<input id='st-backing' type='checkbox' onchange='STAGE.setBacking(this.checked)'> Backing track</label>"
           if clean_url else "")
        + ("<label class='small'><input id='st-follow' type='checkbox' checked> Preview edit</label>" if len(cameras) > 1 else
           "<input id='st-follow' type='checkbox' checked hidden>")
        + "</div>"
        + (("<p class='small'>Audio: <label><input type='radio' name='st-audio' value='processed' checked "
            "onchange='STAGE.setAudio(this.value)'> Processed (audio interface)</label> "
            "<label><input type='radio' name='st-audio' value='atmospheric' onchange='STAGE.setAudio(this.value)'> "
            f"Atmospheric ({mics} phone mic{'s' if mics != 1 else ''})</label></p>") if mics else "")
        + f"<script>var STAGE=(function(P){{"
        "var V=[].slice.call(document.querySelectorAll('#stage video')),M=document.getElementById('st-clock'),K=document.getElementById('st-clean'),C=K||M;"
        "var shown=0,manual=0,camAt=null,playing=false,drag=false,mode='processed',LEAD=3;"
        "var seekEl=document.getElementById('st-seek'),follow=document.getElementById('st-follow');"
        "function fmt(t){t=Math.max(0,Math.round(t));return Math.floor(t/60)+':'+String(t%60).padStart(2,'0');}"
        "function want(i,T){return (T-P[i][0])/(1+P[i][1]);}"
        "function now(){return C.currentTime;}function dur(){return C.duration||0;}"
        "function show(i){if(i===shown)return;V[shown].style.opacity=0;V[i].style.opacity=1;shown=i;"
        "document.querySelectorAll('button.cam').forEach(function(b,j){b.classList.toggle('on',j===i);});}"
        "function setAudio(m){mode=m;C.muted=m==='atmospheric';V.forEach(function(v,i){v.muted=!(m==='atmospheric'&&P[i][2]);});"
        "document.querySelectorAll('input[name=st-audio]').forEach(function(r){r.checked=r.value===m;});}"
        "function live(T){var on={};on[shown]=1;if(follow.checked&&camAt){for(var d=0;d<=LEAD;d+=0.5)on[camAt(T+d)]=1;}else on[manual]=1;"
        "if(mode==='atmospheric')P.forEach(function(p,i){if(p[2])on[i]=1;});return on;}"
        "function align(){var T=now(),on=live(T);V.forEach(function(v,i){var w=want(i,T);"
        "if(!on[i]||w<0||(v.duration&&w>v.duration)){if(!v.paused)v.pause();return;}if(v.preload!=='auto')v.preload='auto';"
        "if(v.seeking)return;"
        "var err=w-v.currentTime,ms=performance.now();"
        "if(Math.abs(err)>0.15&&ms-(v._seekAt||0)>1500){v.currentTime=w+(v.readyState<3?0.5:0);v._seekAt=ms;err=0;}"
        "v.playbackRate=(1/(1+P[i][1]))*(1+Math.max(-0.02,Math.min(0.02,err*0.5)));"
        "if(playing&&v.paused)v.play().catch(function(){});});}"
        "function seek(T){C.currentTime=Math.max(0,T);var on=live(T);V.forEach(function(v,i){if(on[i]){v.currentTime=Math.max(0,want(i,T));v._seekAt=performance.now();}});}"
        "function play(){playing=true;document.getElementById('st-play').textContent='❚❚';C.play().catch(function(){});align();}"
        "function pause(){playing=false;document.getElementById('st-play').textContent='▶';C.pause();V.forEach(function(v){v.pause();});}"
        "function frame(){var T=now();show(follow.checked&&camAt?camAt(T):manual);"
        "if(!drag&&dur())seekEl.value=Math.round(1000*T/dur());"
        "document.getElementById('st-time').textContent=fmt(T)+' / '+fmt(dur());if(playing)align();requestAnimationFrame(frame);}"
        "seekEl.addEventListener('input',function(){drag=true;seek(seekEl.value/1000*dur());});"
        "seekEl.addEventListener('change',function(){drag=false;});"
        "function setBacking(on){var n=on||!K?M:K;if(n===C)return;var T=C.currentTime;C.pause();n.muted=C.muted;C=n;"
        "C.currentTime=T;if(playing)C.play().catch(function(){});}"
        "[M,K].forEach(function(a){if(a)a.addEventListener('ended',function(){if(a===C)pause();});});"
        "setAudio('processed');requestAnimationFrame(frame);"
        "return{duration:dur,seek:seek,play:play,pause:pause,toggle:function(){playing?pause():play();},"
        "setCamAt:function(f){camAt=f;},setAudio:setAudio,setBacking:setBacking,audio:function(){return mode;},"
        "manual:function(i){follow.checked=false;manual=i;show(i);},following:function(){return follow.checked;},"
        "ready:function(cb){if(C.readyState>=1)cb();else C.addEventListener('loadedmetadata',function f(){C.removeEventListener('loadedmetadata',f);cb();});},"
        "element:function(){return document.getElementById('stage');}};"
        f"}})({_json.dumps(place)});</script>"
    )


def _sources_statuses(directory: Path, data: dict) -> list[dict]:
    """Each camera's current state, for a sources session: straight from its
    sources and the files here, nothing to act on."""
    out = []
    for entry in data.get("extra_cameras") or []:
        title = camera_title(entry.get("label") or "", entry.get("phone_camera") or {}, data)
        sources = entry.get("sources") or []
        phone = next((s for s in sources if s.get("kind") == "phone"), None)
        best = next((s for s in sources if s.get("state") == "aligned" and (directory / str(s.get("file"))).is_file()),
                    None)
        resolution = _video_resolution(directory / best["file"]) if best else ""
        if best is not None and best.get("kind") == "phone":
            a = best.get("align") or {}
            if a.get("method") == "audio":
                detail = (f"The phone's own recording, lined up by its sound ({a.get('windows_matched')} matches, "
                          f"{a.get('residual_ms')} ms apart; clock drift {a.get('drift_ppm')} ppm).")
            else:
                detail = "The phone's own recording, lined up by clock sync only (no audio match): may be a frame or two off."
            state = "full"
        elif phone is not None and phone.get("state") == "arrived":
            state, detail = "lining", "The phone's recording is here; lining it up."
        elif best is not None and best.get("kind") == "local":
            state, detail = "full", "Recorded by a camera attached to the studio machine."
        else:
            part = directory / (str((phone or {}).get("file") or "") + ".part")
            uploading = ""
            if phone is not None and part.is_file():
                try:
                    size = int((directory / (phone["file"] + ".size")).read_text())
                    uploading = f" Its recording is uploading: {100 * part.stat().st_size / size:.0f}% here."
                except (OSError, ValueError, ZeroDivisionError):
                    uploading = " Its recording is uploading."
            failed = f" Lining its recording up failed: {phone.get('error')}." if phone and phone.get("state") == "failed" else ""
            if best is not None:
                state, detail = "stream", "The live feed (stream quality): the phone's own recording isn't here." + uploading + failed
            else:
                state, detail = "missing", "No video." + uploading + failed
        out.append({"title": title, "state": state, "detail": detail, "resolution": resolution})
    return out


def _edit_editor(name: str, rel: str, videos: list[tuple[str, str, str]], editor, publisher=None,
                 data: dict | None = None) -> str:
    """The session's timeline editor (edit.py renders its plan), with
    publishing to YouTube (youtube.py)."""
    import json as _json
    plan = None
    try:
        plan = _json.loads((Path(editor.vault.session_dir(name)) / "edit.json").read_text())
    except (OSError, ValueError):
        pass
    # Publishing the edit to YouTube (youtube.py): its title what it was
    # last published as, or its songs' working titles, or from takeloom's
    # title template.
    from . import youtube
    from .completed import working_titles
    creds = youtube.credentials()
    published = publisher.status(name) if publisher is not None else {"state": "none"}
    pub = {
        "connected": creds is not None,
        "title": published.get("title") or youtube.default_title(
            data or {}, (creds or {}).get("title_template") or "{date} * {musician} * {setlist}",
            working_titles(editor.vault.root)),
        "description": youtube.render_template((creds or {}).get("description_template") or "", data or {}),
        "privacy": published.get("asked_privacy") or (creds or {}).get("visibility") or "unlisted",
        "license": published.get("license") or youtube.default_license(editor.vault.root),
        "status": published,
    }
    base = "/sessions/" + quote(name, safe="")
    return timeline_editor(
        [title for title, _file, _label in videos], plan, editor.status(name), editor.available,
        _media_url(rel + "/edit.mp4"),
        {"fill": base + "/edit-fill?", "status": base + "/edit-status", "render": base + "/edit",
         "publish": base + "/publish", "publish_status": base + "/publish-status"},
        pub,
        intro="One final video from all the cameras, cut automatically, with the session's own sound unbroken "
              "underneath.")


def timeline_editor(titles: list[str], plan: dict | None, status: dict, available: bool, final_url: str,
                    api: dict, pub: dict | None = None, intro: str = "", next_html: str = "",
                    every: int = 20) -> str:
    """The timeline editor (edit.py's plan): each camera's share of the time
    on screen (none is special), automatic cuts from those (edit.auto_cuts,
    on the server), a clickable strip to change any stretch, and Render;
    with publishing to YouTube if `pub`. Drives the STAGE player on the
    page. `api`: where it fetches ("fill" ends in ? or &, for its query).
    `next_html` is shown once there's a rendered video. `every`: the cut
    length Fill timeline starts with, in seconds. (A song's video has its
    own mixer: song_video_page.)"""
    import json as _json
    done = status.get("state") == "done"
    final = (f"<p id='ed-final'>Final video: <a href='{final_url}'>{escape(final_url.rsplit('/', 1)[-1])}</a></p>"
             if done else "<p id='ed-final'></p>")
    config = _json.dumps({
        "titles": titles, "colors": _EDIT_COLORS, "plan": plan, "api": api, "next": next_html,
        "status": status, "available": available, "final": final_url, "pub": pub,
    }).replace("</", "<\\/")
    what = "camera"
    return (
        "<h2>Edit</h2>"
        f"<p class='muted small'>{escape(intro)} Give each {what} a share of the time on screen (equal to start with; "
        f"0 leaves it out). Click a stretch of the timeline to switch it to the next {what} (the player shows "
        "it), then Render.</p>"
        "<table id='ed-shares' class='songs'></table>"
        f"<p>Change camera every <input id='ed-every' type='number' min='2' value='{every}' style='width:4em'> s "
        "<button onclick='edFill()'>Fill timeline</button> <span id='ed-fill' class='muted small'></span></p>"
        "<div id='ed-bar' style='display:flex;height:34px;border-radius:6px;overflow:hidden;"
        "border:1px solid var(--line);cursor:pointer'></div>"
        "<p><button class='ok' id='ed-render' onclick='edRender()'>Render final video</button> "
        "<span id='ed-status' class='muted'></span></p>"
        + final + "<p id='ed-next'></p>" +
        ("<p>YouTube title <input id='yt-title' style='width:28em' maxlength='100'> "
        "<select id='yt-privacy'><option value='public'>Public</option><option value='unlisted'>Unlisted</option>"
        "<option value='private'>Private</option></select> "
        "<select id='yt-license' title='The license it goes out under'>"
        "<option value='youtube'>Standard YouTube License</option>"
        "<option value='creativeCommon'>Creative Commons – Attribution (CC BY)</option>"
        "</select> "
        "<button id='yt-publish' onclick='ytPublish()'>Publish to YouTube</button> "
        "<span id='yt-status' class='muted'></span></p>" if pub else "")
        + f"<script>var ED={config};</script>"
        "<script>"
        "var edCuts=[],edShares=[];"
        "function edDur(){return STAGE.duration();}"
        "function edCamAt(T){var c=edCuts,lo=0,hi=c.length-1;if(!c.length)return 0;"
        "while(lo<hi){var m=(lo+hi+1)>>1;if(c[m][0]<=T)lo=m;else hi=m-1;}return c[lo][1];}"
        "function edFmt(t){t=Math.round(t);return Math.floor(t/60)+':'+String(t%60).padStart(2,'0');}"
        "function edSwatch(c){return \"<span class='pill' style='background:\"+ED.colors[c%ED.colors.length]+\";color:#fff'>\"+"
        "ED.titles[c].replace(/&/g,'&amp;').replace(/</g,'&lt;')+'</span>';}"
        "function edList(){var t=document.getElementById('ed-shares');t.innerHTML='<tr><th>Camera</th><th>Share of the time</th></tr>';"
        "edShares.forEach(function(w,c){var r=t.insertRow();r.insertCell().innerHTML=edSwatch(c);"
        "var x=document.createElement('input');x.type='number';x.min='0';x.max='10';x.step='1';x.value=w;x.style.width='4em';"
        "x.onchange=function(){edShares[c]=Math.max(0,+x.value||0);edFill();};r.insertCell().appendChild(x);});}"
        "function edFill(){var q='shares='+edShares.join(',')+'&every='+document.getElementById('ed-every').value;"
        "document.getElementById('ed-fill').textContent='…';"
        "fetch(ED.api.fill+q).then(function(r){return r.json();})"
        ".then(function(j){document.getElementById('ed-fill').textContent=j.error||'';if(j.cuts){edCuts=j.cuts;edDraw();}});}"
        "function edDraw(){var b=document.getElementById('ed-bar'),d=edDur();b.innerHTML='';if(!d)return;if(STAGE.changed)STAGE.changed(edCuts);"
        "edCuts.forEach(function(c,i){var e=i+1<edCuts.length?edCuts[i+1][0]:d,s=document.createElement('div');"
        "s.style.flex=Math.max(e-c[0],0)+' 0 0';s.style.background=ED.colors[c[1]%ED.colors.length];"
        "s.style.borderRight='1px solid rgba(255,255,255,.6)';"
        "s.title=ED.titles[c[1]]+'  '+edFmt(c[0])+'–'+edFmt(e);"
        "s.onclick=function(){c[1]=(c[1]+1)%ED.titles.length;edDraw();edShow(c[0],c[1]);};b.appendChild(s);});}"
        "function edShow(t,cam){STAGE.seek(t);if(!STAGE.following())STAGE.manual(cam);}"
        "function edState(s){var el=document.getElementById('ed-status'),btn=document.getElementById('ed-render');"
        "btn.disabled=!ED.available||s.state=='queued'||s.state=='rendering';"
        "el.textContent=!ED.available?'This vault can\\'t render (it needs ffmpeg with libx264).':"
        "s.state=='queued'?'Waiting to render…':s.state=='rendering'?'Rendering… '+Math.round(100*(s.progress||0))+'%':"
        "s.state=='failed'?'Render failed: '+(s.error||''):s.state=='done'?'Rendered.':'';"
        "if(s.state=='done'){document.getElementById('ed-final').innerHTML='Final video: <a href=\"'+ED.final+'?'+Date.now()+'\">'+ED.final.split('/').pop()+'</a>';"
        "document.getElementById('ed-next').innerHTML=ED.next;if(ED.pub)ytState({state:'none'});}"
        "if(s.state=='queued'||s.state=='rendering')setTimeout(edPoll,2000);}"
        "function edPoll(){fetch(ED.api.status).then(function(r){return r.json();}).then(edState);}"
        "function edRender(){fetch(ED.api.render,{method:'POST',"
        "headers:{'Content-Type':'application/json'},body:JSON.stringify({shares:edShares,cuts:edCuts,audio:STAGE.audio()})})"
        ".then(function(r){return r.json();}).then(edState);}"
        "function ytState(s){var el=document.getElementById('yt-status'),b=document.getElementById('yt-publish'),P=ED.pub;"
        "var rendered=document.getElementById('ed-final').textContent.length>0;"
        "b.disabled=!P.connected||!rendered||s.state=='uploading'||s.state=='preparing';"
        "if(!P.connected)el.textContent='Connect YouTube in takeloom first (video-ui › Settings › Streaming).';"
        "else if(!rendered)el.textContent='Render the final video first.';"
        "else if(s.state=='preparing'){el.textContent='Adding the footer… '+Math.round(100*(s.progress||0))+'%';setTimeout(ytPoll,3000);}"
        "else if(s.state=='uploading'){el.textContent='Uploading… '+Math.round(100*(s.progress||0))+'%';setTimeout(ytPoll,3000);}"
        "else if(s.state=='failed')el.textContent='Publishing failed: '+(s.error||'');"
        "else if(s.state=='done'){el.innerHTML='Published: <a target=_blank href=\"'+s.url+'\">'+s.url+'</a> ('+s.privacy+"
        "(s.asked_privacy&&s.asked_privacy!=s.privacy?'; YouTube made it '+s.privacy+', not '+s.asked_privacy+"
        "': unverified API projects can only upload private videos':'')+')';b.textContent='Publish again';}"
        "else el.textContent='';}"
        "function ytPoll(){fetch(ED.api.publish_status).then(function(r){return r.json();}).then(ytState);}"
        "function ytPublish(){var t=document.getElementById('yt-title').value;"
        "fetch(ED.api.publish,{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:t,description:ED.pub.description,privacy:document.getElementById('yt-privacy').value,"
        "license:document.getElementById('yt-license').value})})"
        ".then(function(r){return r.json();}).then(ytState);}"
        "(function(){STAGE.setCamAt(edCamAt);if(ED.plan&&ED.plan.audio)STAGE.setAudio(ED.plan.audio);"
        "if(ED.pub){document.getElementById('yt-title').value=ED.pub.title;document.getElementById('yt-privacy').value=ED.pub.privacy;"
        "document.getElementById('yt-license').value=ED.pub.license||'youtube';"
        "ytState(ED.pub.status);}"
        "edShares=(ED.plan&&ED.plan.shares&&ED.plan.shares.length==ED.titles.length)?ED.plan.shares.slice():"
        "ED.titles.map(function(){return 1;});"
        "edList();function init(){if(ED.plan&&ED.plan.cuts){edCuts=ED.plan.cuts;edDraw();}else edFill();}"
        "STAGE.ready(init);"
        "edState(ED.status);})();"
        "</script>"
    )


_FRAMING_JS = Path(__file__).with_name("framing.js")


def _script_json(value) -> str:
    """`value` as JSON that's safe inside a <script>."""
    return json.dumps(value).replace("</", "<\\/")


def _inset_framing(name: str, rel: str, data: dict, cameras) -> str:
    """Each camera's framing for the stream's insets (framing.py), over
    its recording: a center point and a rectangle."""
    from .framing import camera_key, load_session
    framings = load_session(cameras[0].path.parent)
    cams = [{"title": cam.title, "file": cam.path.name, "src": _media_url(rel + "/" + cam.path.name),
             "framing": framings.get(camera_key(data, cam.path.name))} for cam in cameras]
    url = f"/sessions/{quote(name, safe='')}/framing"
    return (
        "<h2 id='framing'>Inset framing</h2>"
        "<p class='muted small'>How each camera's takes from this session look as insets on the live stream. "
        "<span id='fr-help'></span> A stream that's on picks it up within a second. The Cameras and Streaming "
        "pages frame the phones the same way as they're set up, for the sessions recorded next.</p>"
        "<div id='fr-cards' style='display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:1em'></div>"
        f"<script>{_FRAMING_JS.read_text()}</script>"
        "<script>(function(){"
        f"var CAMS={_script_json(cams)},URL={_script_json(url)};"
        "document.getElementById('fr-help').textContent=Framing.HELP;"
        "var box=document.getElementById('fr-cards');"
        "CAMS.forEach(function(c){"
        "var v=document.createElement('video');v.src=c.src;v.preload='metadata';v.muted=true;v.playsInline=true;"
        "var seek=document.createElement('input');seek.type='range';seek.min=0;seek.max=1000;seek.value=100;"
        "seek.style.width='100%';seek.title='Find a frame to frame it by';"
        "seek.oninput=function(){if(v.duration)v.currentTime=v.duration*seek.value/1000;};"
        "v.addEventListener('loadedmetadata',function(){if(v.duration)v.currentTime=v.duration*0.1;});"
        "box.appendChild(Framing.card({title:c.title,media:v,value:c.framing,extra:seek,save:function(f){"
        "return Framing.post(URL,{file:c.file,framing:f}).then(function(j){return j.framing;});}}).el);"
        "});})();</script>"
    )


_RATING_COLOR = {"ok": "#2e9d4f", "check": "#e0a800", "rerecord": "#c62828"}
_RATING_LABEL = {"ok": "Within range", "check": "Check it", "rerecord": "Needs re-recording"}
_ZONE_LABEL = {"ok": "within range", "check": "check", "rerecord": "re-record"}


def _rating_pill(rating: str | None, title: str = "") -> str:
    if not rating:
        return ""
    return (f"<span class='badge' style='background:{_RATING_COLOR[rating]}'"
            + (f" title='{escape(title)}'" if title else "") + f">{_RATING_LABEL[rating]}</span>")


def _session_day(name: str) -> str:
    """A session's date, from its name (they start with its start time)."""
    try:
        return datetime.datetime.strptime(name[:19], "%Y-%m-%d_%H-%M-%S").strftime("%b %-d, %Y · %-I:%M %p")
    except ValueError:
        return name


def _gauge(lo: float, hi: float, zones: list[tuple[float, float, str]], value: float | None, rating: str | None,
           peers: list[tuple[str, float]], usual: float | None, unit: str, value_label: str = "",
           ticks: tuple[float, ...] = ()) -> str:
    """One measurement on its scale, as an SVG: coloured zones (re-record,
    check, within range) from `lo` at the left to `hi` at the right (either
    way round), this session's value as a marker, a dot for each other
    session of the instrument ((name, value): click one to open it) and a
    dashed line where they usually are."""
    w, left, right, top, bar = 640, 14, 18, 22, 16
    span = w - left - right

    def x(v: float) -> float:
        return left + span * min(1.0, max(0.0, (v - lo) / (hi - lo)))

    out = [f"<svg viewBox='0 0 {w} 74' width='100%' style='max-width:{w}px;display:block' role='img' "
           f"font-size='11' fill='currentColor'>"]
    for a, b, r in zones:
        xa, xb = sorted((x(a), x(b)))
        out.append(f"<rect x='{xa:.1f}' y='{top}' width='{xb - xa:.1f}' height='{bar}' fill='{_RATING_COLOR[r]}' "
                   "fill-opacity='.28'/>")
        if xb - xa > 46:
            out.append(f"<text x='{(xa + xb) / 2:.1f}' y='{top + 12}' text-anchor='middle' fill-opacity='.75'>"
                       f"{_ZONE_LABEL[r]}</text>")
    for t in ticks:
        out.append(f"<line x1='{x(t):.1f}' x2='{x(t):.1f}' y1='{top + bar}' y2='{top + bar + 3}' stroke='currentColor' "
                   f"stroke-opacity='.4'/><text x='{x(t):.1f}' y='{top + bar + 26}' text-anchor='middle' "
                   f"fill-opacity='.55' font-size='10'>{t:g}</text>")
    if usual is not None:
        out.append(f"<line x1='{x(usual):.1f}' x2='{x(usual):.1f}' y1='{top - 3}' y2='{top + bar + 3}' "
                   "stroke='currentColor' stroke-dasharray='3 2' stroke-opacity='.7'>"
                   f"<title>Usual for this instrument: {usual:.1f} {unit}</title></line>")
    for name, v in peers:
        out.append(f"<a href='/sessions/{quote(name)}#levels'><circle cx='{x(v):.1f}' cy='{top + bar + 9}' r='3.2' "
                   f"fill='currentColor' fill-opacity='.45'><title>{escape(_session_day(name))}: {v:.1f} {unit}"
                   "</title></circle></a>")
    if value is not None:
        vx, color = x(value), _RATING_COLOR.get(rating or "", "currentColor")
        anchor = "start" if vx < 60 else "end" if vx > w - 60 else "middle"
        out.append(f"<line x1='{vx:.1f}' x2='{vx:.1f}' y1='{top - 2}' y2='{top + bar + 2}' stroke='{color}' "
                   f"stroke-width='3'/><path d='M{vx - 6:.1f},{top - 10} L{vx + 6:.1f},{top - 10} L{vx:.1f},{top - 2} Z' "
                   f"fill='{color}'/><text x='{vx:.1f}' y='{top - 13}' text-anchor='{anchor}' font-weight='600'>"
                   f"{escape(value_label or f'{value:.1f} {unit}')}</text>")
    out.append("</svg>")
    return "".join(out)


def _verdict_scale(rating: str) -> str:
    """The session's overall rating, on the scale from needs re-recording
    to within range."""
    steps = []
    for r in ("rerecord", "check", "ok"):
        on = r == rating
        steps.append(f"<div style='flex:1;text-align:center;padding:.45em .3em;border-radius:6px;font-weight:"
                     f"{600 if on else 400};" + (f"background:{_RATING_COLOR[r]};color:#fff;"
                                                 if on else f"border:1px dashed {_RATING_COLOR[r]};opacity:.55;")
                     + f"'>{'● ' if on else ''}{_RATING_LABEL[r]}</div>")
    return ("<div style='display:flex;gap:.4em;max-width:640px;margin:.4em 0 1em' role='img' "
            f"aria-label='Sound quality: {_RATING_LABEL[rating]}'>" + "".join(steps) + "</div>")


def _compare(value: float | None, usual: float | None, unit: str, lower: str, higher: str) -> str:
    if value is None or usual is None:
        return ""
    d = value - usual
    if abs(d) < 1:
        return f"about usual ({usual:.1f} {unit})"
    return f"{abs(d):.0f} dB {lower if d < 0 else higher} than usual ({usual:.1f} {unit})"


def _levels_section(report: dict | None, data: dict, name: str = "") -> str:
    """Sound quality: how loud the session was recorded, its noise floor and
    its peaks, each on a scale from needs re-recording to within range and
    against its instrument's other sessions; its normalization in the
    mixer; and what to do about any problem with it (levels.py)."""
    from .levels import (HOT_PEAK_DB, LOUD_LUFS, MIN_SNR_DB, QUIET_LUFS, RERECORD_LUFS, RERECORD_SNR_DB,
                         TARGET_LUFS, quality)
    parts = ["<h2 id='levels'>Sound quality</h2>"]
    if report is None:
        has_takes = any(isinstance(v, list) and v for v in (data.get("takes") or {}).values())
        parts.append("<p class='muted small'>" + (
            "Not measured yet: the vault measures a session once its upload is done, in a minute or two."
            if has_takes else "No takes to measure.") + "</p>")
        return "".join(parts)
    lufs, gain, noise, usual = report.get("lufs"), report.get("gain_db"), report.get("noise_db"), report.get("usual_lufs")
    segments = report.get("segments") or {}
    q = report.get("quality") or quality(report, usual)
    peers = report.get("peers") or []
    instrument = report.get("instrument") or "this instrument"
    if lufs is None:
        parts.append("<p class='small'>Its takes are silent (or nearly): nothing to rate or normalize.</p>")
    else:
        parts.append(_verdict_scale(q["rating"]))
        rows = []

        def row(title: str, value_html: str, part: dict | None, gauge: str, compare: str) -> None:
            rows.append(
                "<div class='sq-row'><div><b>" + title + "</b><div class='sq-val'>" + value_html + "</div>"
                + (_rating_pill(part["rating"]) + (f"<div class='small'>{escape(part['why'])}</div>" if part["why"] else "")
                   if part else "")
                + (f"<div class='small muted'>{escape(compare)}</div>" if compare else "")
                + "</div><div>" + gauge + "</div></div>")

        # Volume: within range in the middle, too quiet left, too hot right.
        row("Volume", f"{lufs:.1f} LUFS", q["volume"],
            _gauge(-60, 0, [(-60, RERECORD_LUFS, "rerecord"), (RERECORD_LUFS, QUIET_LUFS, "check"),
                            (QUIET_LUFS, LOUD_LUFS, "ok"), (LOUD_LUFS, 0, "check")],
                   lufs, q["volume"]["rating"], [(p["name"], p["lufs"]) for p in peers if p["lufs"] is not None],
                   usual, "LUFS", ticks=(-60, -50, -40, -30, -20, -10, 0)),
            _compare(lufs, usual, "LUFS", "quieter", "louder"))
        # Noise floor: noisier (re-record) left, quieter (within range)
        # right; where the zones fall depends on how loud the playing was.
        if noise is not None:
            row("Noise floor", f"{noise:.0f} dBFS", q["noise"],
                _gauge(-20, -100, [(-20, lufs - RERECORD_SNR_DB, "rerecord"),
                                   (lufs - RERECORD_SNR_DB, lufs - MIN_SNR_DB, "check"),
                                   (lufs - MIN_SNR_DB, -100, "ok")],
                       noise, q["noise"]["rating"],
                       [(p["name"], p["noise_db"]) for p in peers if p["noise_db"] is not None],
                       report.get("usual_noise_db"), "dBFS", ticks=(-20, -40, -60, -80, -100)),
                _compare(noise, report.get("usual_noise_db"), "dBFS", "quieter", "noisier"))
        else:
            row("Noise floor", "<span class='muted'>not measured</span>", None, "",
                "There weren't enough gaps between takes (5 s or more in all) to hear the background on its own.")
        # Peaks: clipped (re-record) left, plenty of headroom right.
        peak = q["peak_db"]
        if peak is not None:
            places = q["clip_places"]
            row("Peaks", f"{peak:.1f} dBFS" + (f" · clipped {places}×" if places else ""), q["peaks"],
                _gauge(3, -30, [(3, 0, "rerecord"), (0, HOT_PEAK_DB, "check"), (HOT_PEAK_DB, -30, "ok")],
                       1.5 if places else peak, q["peaks"]["rating"],
                       [(p["name"], 1.5 if p["clip_places"] else p["peak_db"]) for p in peers
                        if p["peak_db"] is not None],
                       report.get("usual_peak_db"), "dBFS",
                       value_label=f"clipped {places}×" if places else "", ticks=(0, -6, -12, -18, -24, -30)),
                _compare(peak, report.get("usual_peak_db"), "dBFS", "lower", "higher"))
        parts.append("<div class='sq'>" + "".join(rows) + "</div>")
        parts.append(
            "<p class='small muted'>Dots: " + (f"{escape(instrument)}'s other {len(peers)} session"
                                              f"{'s' if len(peers) != 1 else ''} (click one to open it)"
                                              if peers else f"none yet, no other {escape(instrument)} session")
            + "; dashed line: where they usually are. "
            f"In the Completed takes mixer (and its exports) its takes play <b>{gain:+.1f} dB</b>, to "
            f"{TARGET_LUFS:.0f} LUFS like every other session's, so at 100% each instrument is about as loud as the rest."
            + (" Measured from its take files (this session's log doesn't say where each was cut from its "
               "recording)." if report.get("from") == "take files" else "") + "</p>")
    for p in report.get("problems") or []:
        parts.append(
            "<div class='banner'><b>⚠ " + escape(p["title"]) + "</b><br>" + escape(p["detail"])
            + "<br><span class='small'>What you can do:</span><ul class='small' style='margin:.3em 0'>"
            + "".join(f"<li>{escape(a)}</li>" for a in p["advice"]) + "</ul></div>")
    if segments:
        rows = []
        for fn, s in sorted(segments.items()):
            tq = quality(s, None)
            why = "; ".join(p["why"] for p in (tq["volume"], tq["peaks"]) if p and p["rating"] != "ok")
            rows.append(
                f"<tr><td>{escape(fn.rsplit('.', 1)[0])}</td>"
                f"<td>{'' if s.get('lufs') is None else format(s['lufs'], '.1f')}</td>"
                f"<td>{'' if s.get('peak_db') is None else format(s['peak_db'], '.1f')}</td>"
                f"<td>{s.get('clip_places') or ''}</td><td>{_rating_pill(tq['rating'], why)}</td></tr>")
        parts.append("<details class='small'><summary>Each take</summary><table class='small'><tr><th>Take</th>"
                     "<th>Loudness (LUFS)</th><th>Peak (dBFS)</th><th>Clipped places</th><th>Rating</th></tr>"
                     + "".join(rows)
                     + "</table><p class='muted'>The session is normalized as a whole, so its songs stay as loud as "
                     "each other as they were played. A take's rating goes by its own volume and clipping (the "
                     "noise floor is the session's).</p></details>")
    if peers and lufs is not None:
        me = {"name": "", "lufs": lufs, "noise_db": noise, "peak_db": q["peak_db"], "clip_places": q["clip_places"],
              "rating": q["rating"]}
        everyone = sorted(peers + [me], key=lambda p: p["name"] or name, reverse=True)
        rows = []
        for p in everyone:
            this = not p["name"]
            when = "This session" if this else f"<a href='/sessions/{quote(p['name'])}#levels'>{escape(_session_day(p['name']))}</a>"
            rows.append(
                ("<tr style='font-weight:600;background:#4a7dff14'>" if this else "<tr>") + f"<td>{when}</td>"
                f"<td class='num'>{'' if p['lufs'] is None else format(p['lufs'], '.1f')}</td>"
                f"<td class='num'>{'' if p['noise_db'] is None else format(p['noise_db'], '.0f')}</td>"
                f"<td class='num'>{'' if p['peak_db'] is None else format(p['peak_db'], '.1f')}</td>"
                f"<td class='num'>{p['clip_places'] or ''}</td><td>{_rating_pill(p['rating'])}</td></tr>")
        parts.append(f"<details class='small'><summary>Compared with {escape(instrument)}'s other sessions "
                     f"({len(peers)})</summary><table class='small'><tr><th>Session</th><th>Volume (LUFS)</th>"
                     "<th>Noise floor (dBFS)</th><th>Peak (dBFS)</th><th>Clipped places</th><th>Rating</th></tr>"
                     + "".join(rows) + "</table></details>")
    return "".join(parts)


def session_page(vault: Vault, name: str, data: dict, editor=None, publisher=None, levels=None) -> str:
    directory = vault.session_dir(name)
    rel = f"sessions/{name}"
    events = data.get("events") or []
    sample_rate = data.get("sample_rate") or 48000
    mix_start = data.get("mix_start_frame") or 0

    meta = " · ".join(escape(x) for x in (
        data.get("project", ""), data.get("instrument", ""), data.get("musician", ""),
        ", ".join(filter(None, (data.get("studio_name", ""), data.get("studio_location", "")))),
    ) if x)
    parts = [
        f"<h1>{escape(_format_date(events[0]['wall_time']) if events else name)}</h1>",
        f"<p class='muted'>{meta}<br><span class='small'>{escape(name)}</span></p>",
    ]
    # Two mics on the instrument, merged into stereo after the session
    # (takeloom's audio/stereo_pair.py): every take of it is stereo.
    stereo = data.get("stereo")
    if isinstance(stereo, dict) and stereo.get("left") and stereo.get("right"):
        corr = stereo.get("correlation")
        tip = (f"The second mic heard the same performance (correlation {corr:.2f})"
               if isinstance(corr, (int, float)) else "")
        parts.append(
            f"<p title='{escape(tip)}'><span class='pill'>Stereo</span> Two mics: "
            f"{escape(str(stereo['left']))} left, {escape(str(stereo['right']))} right. "
            "Every take of this session is stereo.</p>"
        )

    from .cameras import is_sources, session_audio, session_cameras
    sources = is_sources(data)
    cameras = session_cameras(directory, data) if sources else []
    videos = ([(c.title, c.path.name, c.label) for c in cameras] if sources else session_videos(directory, data))
    has_video = bool(videos)
    statuses = _sources_statuses(directory, data) if sources else camera_statuses(directory, data)
    # An older session's advice; a sources session's table just says how
    # each camera stands.
    stream_only = [] if sources else [st["title"] for st in statuses if st["state"] == "stream"]
    if stream_only:
        parts.append(
            "<p class='banner'><b>Not full quality yet:</b> " + escape(", ".join(stream_only)) +
            (" only has" if len(stream_only) == 1 else " only have") +
            " the phone's live preview stream — its full-quality recording never reached takeloom. "
            "Open Takeloom Camera on that phone; if the recording's still there it'll upload and replace this.</p>"
        )
    if has_video and sources:
        audio = session_audio(directory, data)
        if audio["mix"] is not None:
            clean = audio["clean"]
            parts.append(_sources_player(rel, cameras, _media_url(f"{rel}/{audio['mix'].name}"),
                                         clean_url=_media_url(f"{rel}/{clean.name}") if clean is not None else None))
            if editor is not None and len(cameras) > 1:
                parts.append(_edit_editor(name, rel, videos, editor, publisher, data))
        else:
            parts.append(f"<video id='v' controls preload='metadata' src='{_media_url(rel + '/' + videos[0][1])}'></video>")
    elif has_video:
        if editor is not None and len(videos) > 1:
            # Every camera playing together, cutting between them as the
            # editor's timeline says: a preview of the final video. No
            # footer over it: that's only on YouTube (footer.py).
            from .edit import camera_files
            shifts = [shift for _title, _path, shift in camera_files(directory, data)]
            from .edit import mic_files
            mics = [_media_url(f"{rel}/{path.name}") for _title, path in mic_files(directory, data)]
            parts.append(_stage_player(rel, videos, shifts, None, mics))
            parts.append(_edit_editor(name, rel, videos, editor, publisher, data))
        else:
            parts.append(f"<video id='v' controls preload='metadata' src='{_media_url(rel + '/' + videos[0][1])}'></video>")
    elif (directory / "render_jobs.json").exists():
        parts.append(
            "<p class='banner'>This session's videos are being encoded on this machine "
            "(takeloom left them for the vault). Refresh in a few minutes.</p>"
        )
    elif (directory / "session_video_raw.mp4").exists():
        parts.append(
            "<p class='banner'>This session's video was never processed into a playable file "
            "(only <code>session_video_raw.mp4</code> exists — the capture likely wasn't finalized).</p>"
        )

    if statuses:
        parts.append(_camera_status_table(statuses))
    framed = session_cameras(directory, data) if has_video else []
    if framed:
        parts.append(_inset_framing(name, rel, data, framed))

    # One row per play-through of a song: where its recording started, in
    # the session video's own timeline. session_video.mp4 is muxed against
    # session_mix.flac, which begins at mix_start_frame of session.flac —
    # so an event's frame minus that is its offset into the video.
    takes_by_index = data.get("takes") or {}
    titles_by_song = working_titles(vault.root)
    report = levels.report(name) if levels is not None else None
    clip_places = {fn: int(s.get("clip_places") or 0) for fn, s in ((report or {}).get("segments") or {}).items()}
    song_rows = []
    for e in events:
        if e.get("event_type") != "record_start":
            continue
        frame = e.get("frame")
        offset = max(0.0, (frame - mix_start) / sample_rate) if frame is not None else e.get("timestamp", 0.0)
        jump = f"<button onclick='seek({offset:.2f})'>▶ {_format_duration(offset)}</button>" if has_video else _format_duration(offset)
        take_links = []
        for take in takes_by_index.get(str(e.get("track_index")), []):
            filename = take.get("filename", "")
            stem = Path(filename).stem
            links = []
            if (vault.root / "completed_takes" / filename).exists():
                links.append(f"<a href='{_media_url('completed_takes/' + filename)}'>audio</a>")
            # Cut from a camera's session video on first click (see
            # takes.py), so the first open of a long take takes a little
            # while. A link per camera; the default one (the camera on the
            # program feed when the take started) first.
            video_url = f"/takes/{quote(filename, safe='')}/video"
            refs = camera_refs(take.get("video") or {})
            titles = {label: title for title, _file, label in videos}
            if len(refs) > 1:
                default = (take.get("video") or {}).get("default")
                refs.sort(key=lambda r: r.get("camera") != default)
                links.append("video: " + " ".join(
                    f"<a href='{video_url}?camera={quote(r.get('camera', ''), safe='')}'>"
                    f"{escape(titles.get(r.get('camera', ''), r.get('camera', '')))}</a>"
                    for r in refs
                ))
            elif refs or (vault.root / "completed_takes" / f"{stem}.mp4").exists():
                links.append(f"<a href='{video_url}'>video</a>")
            clipped = clip_places.get(filename, 0)
            take_links.append(
                f"<span class='pill'>{escape(take.get('instrument', ''))} take {take.get('take_number', '')}</span>"
                + (f"<a class='pill' href='#levels' style='color:#fff;background:#b00020;border-color:#b00020;"
                   f"text-decoration:none' title='It hit full scale as it was recorded: what you can do is under "
                   f"Sound quality'>⚠ clipped ({clipped})</a>" if clipped else "")
                + " ".join(links)
            )
        song = e.get("track_name", "")
        song_rows.append(
            f"<tr{' class=wt-row' if song in titles_by_song else ''}><td>{jump}</td><td>{_song_label(song, titles_by_song)}"
            f"</td><td>{'<br>'.join(take_links)}</td></tr>"
        )
    if report and report.get("problems"):
        parts.insert(2, "<p class='banner'><b>⚠ Sound quality:</b> " + escape("; ".join(p["title"] for p in report["problems"]))
                     + ". <a href='#levels'>What you can do</a></p>")
    parts.append(_levels_section(report, data, name))
    if song_rows:
        parts.append(
            "<h2>Songs</h2><table class='songs'><tr><th>Starts</th><th>Song</th><th>Takes filed</th></tr>"
            + "".join(song_rows) + "</table>"
        )

    files = []
    for f in sorted(directory.iterdir()):
        if not f.is_file() or f.name.startswith("."):
            continue
        url = _media_url(f"{rel}/{f.name}")
        player = f"<br><audio controls preload='none' src='{url}'></audio>" if f.suffix == ".flac" else ""
        files.append(
            f"<tr><td><a href='{url}' download>{escape(f.name)}</a>{player}</td>"
            f"<td class='muted small'>{_format_size(f.stat().st_size)}</td></tr>"
        )
    parts.append("<h2>Files</h2><table>" + "".join(files) + "</table>")
    take_count = len({t.get("filename") for entries in takes_by_index.values() for t in entries if t.get("filename")})
    warning = f"Permanently delete this session ({_format_size(vault.session_size(name))})"
    if take_count:
        warning += (f" and the {take_count} take{'s' if take_count != 1 else ''} it recorded? "
                    "Those songs will be left with no take from it.")
    else:
        warning += "?"
    warning += " This can't be undone."
    parts.append(
        "<h2>Delete</h2>"
        f"<form method='post' action='/sessions/{quote(name, safe='')}/delete' "
        f"onsubmit='return confirm({escape(json.dumps(warning))})'>"
        "<button class='danger'>Delete session…</button></form>"
        f" <span class='muted small'>Removes it from the vault"
        + (f", with its {take_count} take{'s' if take_count != 1 else ''}" if take_count else "")
        + "; takeloom drops it from its setlists on its next sync.</span>"
    )
    parts.append(
        "<script>function seek(t){if(window.STAGE){STAGE.seek(t);STAGE.play();"
        "STAGE.element().scrollIntoView({behavior:'smooth'});return;}"
        "var v=document.getElementById('v');v.currentTime=t;v.play();"
        "v.scrollIntoView({behavior:'smooth'});}"
        "function cam(b,u){var v=document.getElementById('v'),t=v.currentTime,p=!v.paused;"
        "document.querySelectorAll('button.cam').forEach(function(x){x.classList.remove('on')});"
        "b.classList.add('on');v.src=u;v.addEventListener('loadedmetadata',function f(){"
        "v.removeEventListener('loadedmetadata',f);v.currentTime=t;if(p)v.play();});}</script>"
    )
    return page(name, "".join(parts))


_COMPLETED_JS = Path(__file__).with_name("completed_page.js")


def completed_page(pending: list[PairingRequest]) -> str:
    """Every completed take across the vault, by song, with a mixer — the
    page's data comes from GET /completed/data (completed.py), its
    workings are completed_page.js."""
    body = (
        _pairing_banner(pending)
        + "<h1>Completed takes <span id='ct-count' class='muted small'></span> "
          "<button id='ct-reload'>⟳ Reload</button> <span id='ct-loaded' class='muted small'></span></h1>"
        "<p class='muted small'>Every completed take across the whole vault, grouped by song. "
        "Click a song to load its takes into the mixer. Each take plays at its session's normalization (the "
        "\"norm\" under its fader: how loud that session was recorded, measured once it reached the vault), so at 100% "
        "every instrument is about as loud as the rest. <span id='ct-pending'></span></p>"
        "<details class='comp' id='ct-comp'><summary>Compressor, per instrument</summary>"
        "<p class='muted small'>What a take sounds like through each instrument's compressor: in this mixer, "
        "an exported mix, and takeloom's own monitoring and playback (it picks a change up when a session opens, "
        "or on its next sync). Takes are always kept raw; this only shapes what's heard. Saved as it's changed.</p>"
        "<div id='ct-comp-table'></div></details>"
        "<div class='ct'><div id='mixer'></div><div>"
        "<div class='filters'><label>Filter by title <input id='ct-title' type='search'></label>"
        "<label>Setlist <select id='ct-project'><option value=''>All setlists</option></select></label></div>"
        "<table><thead><tr><th>Song</th><th>Instruments</th></tr></thead>"
        "<tbody id='ct-songs'></tbody></table></div></div>"
        f"<script>{_COMPLETED_JS.read_text()}</script>"
    )
    return page("Completed takes", body)


_PROJECTS_JS = Path(__file__).with_name("projects_page.js")
_CAMERAS_JS = Path(__file__).with_name("cameras_page.js")


def _node_picker(prefix: str) -> str:
    return (f"<p>Recording node <select id='{prefix}-node'></select> "
            f"<span id='{prefix}-none' class='muted' style='display:none'>No recording node is connected to the vault "
            "(takeloom running on the Mac Mini or the laptop connects by itself).</span></p>")


# takeloom's instrument_colors.py LABEL_COLORS (and completed_page.js's copy).
LABEL_COLORS = {
    "acoustic-guitar": "#2E7D32", "electric-guitar": "#43A047", "electric-bass": "#1565C0",
    "electric-bass-fretless": "#0D47A1", "drums": "#E65100", "midi-keyboard": "#C62828",
    "piano": "#C62828", "organ": "#AD1457",
}


def projects_page(pending: list[PairingRequest]) -> str:
    """The setlists (a "project" in the code is a setlist file), made and
    edited here and only here (setlists.py; its workings are
    projects_page.js). No recording node is involved."""
    body = (
        _pairing_banner(pending)
        + "<h1>Setlists <button id='pj-reload'>⟳ Reload</button></h1>"
        "<h2 class='sec-head'><span class='sec-n'>1</span>What each instrument plays"
        "<span id='rq-status' class='sec-sub'></span></h2>"
        "<p class='muted small'>A session on any node plays, from the top of its instrument's card: the takes "
        "requested of it, in order (each dropped once a new take of it reaches the vault), then its overflow "
        "setlist. The node gets this from the vault as the session opens (its Up next) and only shows it: "
        "Next skips a song, back to start replays it. An overflow setlist set to shuffle plays in a random "
        "order for its minutes.</p>"
        "<div id='rq-cards' class='rq-cards'><p class='muted small'>Loading…</p></div>"
        "<h2 class='sec-head'><span class='sec-n'>2</span>Setlists"
        "<span class='sec-sub'>kept on the vault; nodes only read them</span></h2>"
        "<p id='pj-none' class='muted' style='display:none'>No setlists yet. <button class='ok' id='pj-new2'>+ New setlist</button></p>"
        "<div id='pj-main'>"
        "<div class='sl-bar'><select id='pj-project'></select> <button id='pj-new'>+ New</button> "
        "<button id='pj-rename'>Rename</button> <button id='pj-delete'>Delete</button> "
        "<span id='pj-count' class='muted small'></span> <span id='pj-status' class='small'></span></div>"
        "<p id='pj-play'>Plays <select id='pj-mode'><option value='order'>straight through, in order</option>"
        "<option value='shuffle'>shuffled, for</option></select> "
        "<span id='pj-minutes-box'><input id='pj-minutes' type='number' min='1' step='1' style='width:4.5em'> minutes "
        "<span class='muted small'>(no song twice; a song set comes up again with a different song)</span></span></p>"
        "<table><thead><tr><th>#</th><th>Song</th><th>Source</th><th>Length</th><th></th></tr></thead>"
        "<tbody id='pj-tracks'></tbody></table>"
        "<h2 class='sec-head'><span class='sec-n'>3</span>Add to <span id='add-target'></span></h2>"
        "<div class='tabs'><button class='on' data-tab='t-file'>File</button><button data-tab='t-yt'>YouTube</button>"
        "<button data-tab='t-insp'>Inspiration</button><button data-tab='t-set'>Song set</button>"
        "<button data-tab='t-wt'>By working title</button></div>"
        "<div class='tab' id='t-file'><p>An audio or video file (a video's sound is used). "
        "<input type='file' id='add-file' accept='audio/*,video/*'> "
        "Name <input id='add-file-name' placeholder='(the file name)'> <button class='ok' id='add-file-go'>Add</button></p></div>"
        "<div class='tab' id='t-yt' style='display:none'><p>YouTube URL <input id='add-yt' style='width:28em'> "
        "<button class='ok' id='add-yt-go'>Add</button></p><p class='muted small'>The vault downloads the whole video.</p></div>"
        "<div class='tab' id='t-insp' style='display:none'><p>"
        "Artist <span class='ac'><input id='insp-artist' autocomplete='off'><div class='list' id='insp-artist-list'></div></span> "
        "Title <span class='ac'><input id='insp-title' autocomplete='off' style='width:18em'><div class='list' id='insp-title-list'></div></span> "
        "<button class='ok' id='insp-go'>Add</button></p><p class='muted small'>A node downloads the song as a session "
        "that plays it opens.</p></div>"
        "<div class='tab' id='t-set' style='display:none'><p class='muted small'>A song set is a slot that draws a "
        "different song from its list each session.</p><p>"
        "Artist <input id='ss-artist' style='width:10em'> Genre <input id='ss-genre' style='width:8em'> "
        "Years <input id='ss-year_min' type='number' style='width:5em'>–<input id='ss-year_max' type='number' style='width:5em'> "
        "Length (s) <input id='ss-duration_min' type='number' style='width:5em'>–<input id='ss-duration_max' type='number' style='width:5em'> "
        "<label class='small'><input type='checkbox' id='ss-all'> every match (not a sample of 100)</label> "
        "<button id='ss-search'>Search</button></p>"
        "<div id='ss-results' style='max-height:20em;overflow:auto'></div>"
        "<p>Add the ticked songs to <select id='ss-target'></select> named <input id='ss-label'> "
        "<button class='ok' id='ss-go'>Add</button></p></div>"
        "<div class='tab' id='t-wt' style='display:none'><p class='muted small'>Songs that already have completed "
        "takes and a working title (Completed takes page). Each is added as the same song, with its backing track "
        "and takes. <input id='wt-filter' type='search' placeholder='Filter'></p>"
        "<div id='wt-list' style='max-height:24em;overflow:auto'></div>"
        "<p><button class='ok' id='wt-go'>Add the ticked songs</button></p></div>"
        "</div>"
        f"<script>window.LABEL_COLORS = {json.dumps(LABEL_COLORS)};</script>"
        f"<script>{_PROJECTS_JS.read_text()}</script>"
    )
    return page("Setlists", body)


def cameras_page(pending: list[PairingRequest]) -> str:
    """The Takeloom Camera phones connected here (camera_hub.py), with
    their previews, and the controls the recording node keeps for them —
    the program camera (what the stream shows), each phone's lens, its
    battery estimate — run on it through the vault (node_rpc). Its
    workings are cameras_page.js."""
    body = (
        _pairing_banner(pending)
        + "<h1>Cameras</h1>"
        "<p class='muted small'>Takeloom Camera phones connect to this vault. A phone that hasn't paired with it "
        "yet asks to above; in the app, ⚙ › Scan for server finds it. Recording nodes (takeloom on the studio "
        "machines) start and stop the phones' recordings through here, and keep each camera's name, lens and "
        "which one the live stream shows. <span id='cm-status'></span></p>"
        + _node_picker("cm") +
        "<p id='cm-program'></p>"
        "<p class='muted small'><b>Inset framing:</b> how a phone's takes look as insets on the live stream, set "
        "for each setup of the tripods, over its picture below. <span id='fr-help'></span> It's kept for the "
        "session the phone is recording and those it starts in the next 12 hours; a session's own page can "
        "change it afterwards.</p>"
        "<div id='cams' style='display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:1em'></div>"
        "<h2>Recording nodes</h2><p id='nodes' class='muted'></p>"
        f"<script>{_FRAMING_JS.read_text()}</script>"
        "<script>document.getElementById('fr-help').textContent=Framing.HELP;</script>"
        f"<script>{_CAMERAS_JS.read_text()}</script>"
    )
    return page("Cameras", body)


_INSTRUMENTS_JS = Path(__file__).with_name("instruments_page.js")


def instruments_page(pending: list[PairingRequest]) -> str:
    """The studio's instruments (instruments.py), set up here for every
    recording node, and the names sessions were recorded under that aren't
    on the list, to merge into one that is. Its workings are
    instruments_page.js."""
    body = (
        _pairing_banner(pending)
        + "<h1>Instruments</h1>"
        "<p class='muted small'>Every recording node records these: each gets this list as it starts, before it "
        "shows its instrument buttons, and as a session opens. Which input an instrument is on follows from its "
        "type; a node keeps only its own monitor volume for each. <span id='in-status'></span></p>"
        "<div id='in-table'></div><p id='in-form'></p><div id='in-unlisted'></div>"
        f"<script>{_INSTRUMENTS_JS.read_text()}</script>"
    )
    return page("Instruments", body)


_STREAMING_JS = Path(__file__).with_name("streaming_page.js")


def streaming_page(pending: list[PairingRequest]) -> str:
    """The live stream's settings (streaming.py), every phone's picture
    (what the stream shows, picked through the recording node as on the
    Cameras page), and where on the picture the other takes' insets go
    (insets.py). Its workings are streaming_page.js."""
    body = (
        _pairing_banner(pending)
        + "<style>"
        "#st-canvas { position: relative; width: 100%; max-width: 960px; aspect-ratio: 16/9; background: #000 center/cover; "
        "border-radius: 6px; overflow: hidden; user-select: none; touch-action: none; }"
        "#st-canvas .box { position: absolute; border: 2px solid #fff; background: #4a7bd855; box-sizing: border-box; cursor: move; "
        "color: #fff; font-size: .8em; padding: .2em .35em; text-shadow: 0 0 3px #000; }"
        "#st-canvas .box.sel { border-color: var(--accent); background: #4a7bd888; }"
        "#st-canvas .box .grip { position: absolute; right: -2px; bottom: -2px; width: 14px; height: 14px; background: #fff; cursor: nwse-resize; }"
        "#st-cams { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: .8em; }"
        "#st-cams .cam { border: 2px solid transparent; border-radius: 8px; padding: .3em; cursor: pointer; }"
        "#st-cams .cam.bg { border-color: var(--accent); }"
        "#st-cams img { width: 100%; aspect-ratio: 16/9; object-fit: cover; background: #000; border-radius: 6px; display: block; }"
        ".st-form td { padding: .3em .6em .3em 0; vertical-align: top; } .st-form input[type=text], .st-form input[type=password], "
        ".st-form textarea { width: 32em; max-width: 100%; }"
        "#st-save-bar { position: sticky; bottom: 0; background: Canvas; padding: .6em 0; border-top: 1px solid var(--line); }"
        "</style>"
        "<h1>Streaming</h1>"
        "<p class='muted small'>A session started with Start Streaming (on the Stream Deck or in takeloom) goes out live "
        "from this vault. The recording node reads these settings as each session opens, in place of its own; it "
        "sends the vault only its live mix and which camera to show.</p>"
        "<p id='st-unsaved' class='small' style='display:none'></p>"
        "<p class='small'><label><input type='checkbox' id='st-awake'> Keep this screen awake while this page is open</label> "
        "<span id='st-awake-status' class='muted'></span></p>"
        "<h2>What's going out</h2>"
        "<p class='muted small'>A small copy of the stream as it's sent, about once a second: rough on purpose, so "
        "watching it here takes nothing from the stream. <span id='st-live-status'></span></p>"
        "<img id='st-preview' alt='' style='display:none;width:480px;max-width:100%;aspect-ratio:16/9;background:#000;border-radius:6px'>"
        "<h2>Cameras</h2>"
        + _node_picker("st") +
        "<p class='muted small'>Click a camera to lay the insets out over its picture. "
        "<span id='st-live'></span></p>"
        "<div id='st-cams'><p class='muted'>Loading…</p></div>"
        "<h3>Switching between them</h3>"
        "<p><label><input type='checkbox' id='st-auto'> Switch cameras by itself while streaming</label>: "
        "stay on one for <input type='number' id='st-sw-min' min='2' max='600' step='1' style='width:4.5em'> to "
        "<input type='number' id='st-sw-max' min='2' max='600' step='1' style='width:4.5em'> seconds (a different "
        "time each go), then go to the camera shown longest ago.</p>"
        "<p>Crossfade between cameras over <input type='number' id='st-fade' min='0' max='5' step='0.1' "
        "style='width:4.5em'> seconds <span class='muted small'>(0: a straight cut)</span></p>"
        "<p class='muted small'>Picking a camera here (Show on the stream) still works: it crossfades to it, "
        "stays on it a while, and then carries on switching. A camera that stops sending is left straight away. "
        "Changes reach a stream that's running within a couple of seconds of saving.</p>"
        "<h2>Insets</h2>"
        "<p class='muted small'>While a song plays, the other instruments' takes of it are each shown in a box over "
        "the picture, playing in time with the music: the video of the camera each take was recorded on. A box set "
        "to an instrument shows only that instrument's take; the rest are filled in order with whichever takes are "
        "left. Boxes with nothing to show stay empty. Changes reach a stream that's already running as soon as "
        "they're saved.</p>"
        "<p id='st-noinsets' class='small' style='display:none;color:#d33'></p>"
        "<p><label><input type='checkbox' id='st-insets-on'> Show insets</label> "
        "<label><input type='checkbox' id='st-border'> White border round each</label></p>"
        "<div id='st-canvas'></div>"
        "<p><button id='st-add'>+ Add inset</button> Layouts: <button data-layout='corners'>Four corners</button> "
        "<button data-layout='right'>Column on the right</button> <button data-layout='bottom'>Row along the bottom</button> "
        "<button data-layout='clear'>None</button></p>"
        "<table class='small' style='width:auto'><thead><tr><th>#</th><th>Shows</th><th>Left</th><th>Top</th>"
        "<th>Width</th><th>Height</th><th></th></tr></thead><tbody id='st-boxes'></tbody></table>"
        "<h3 id='framing'>Framing each camera</h3>"
        "<p class='muted small'>How each phone's takes look in an inset, set for each setup of the tripods. "
        "<span id='fr-help'></span> It's kept for the session the phone is recording and those it starts in the "
        "next 12 hours; a session's own page can change it afterwards.</p>"
        "<div id='st-framing' style='display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:1em'></div>"
        f"<script>{_FRAMING_JS.read_text()}</script>"
        "<script>document.getElementById('fr-help').textContent=Framing.HELP;</script>"
        "<h2>Where it goes</h2>"
        "<table class='st-form'>"
        "<tr><td>YouTube stream key</td><td><input type='password' id='st-key' autocomplete='off'> "
        "<label class='small'><input type='checkbox' id='st-key-show'> show</label>"
        "<br><span class='muted small'>YouTube Studio › Go live › Stream settings.</span></td></tr>"
        "<tr><td>Dry run</td><td><label><input type='checkbox' id='st-dry'> Make the stream but don't send it "
        "anywhere</label><br><span class='muted small'>Everything runs as it would (the cameras, insets, credits, "
        "encoding) and is recorded into the session's folder as stream_dry_run.mp4, but nothing goes to YouTube or "
        "the places below, and no YouTube broadcast is made.</span></td></tr>"
        "<tr><td>Also stream to</td><td><textarea id='st-targets' rows='3' placeholder='rtmp://live.twitch.tv/app/your-key'></textarea>"
        "<br><span class='muted small'>Full RTMP(S) URLs with their stream key, one per line.</span></td></tr>"
        "</table>"
        "<h2>Quality</h2>"
        "<p><select id='st-quality'></select></p>"
        "<h2>YouTube broadcast</h2>"
        "<p class='small' id='st-account'></p>"
        "<table class='st-form'>"
        "<tr><td>Title</td><td><input type='text' id='st-title'></td></tr>"
        "<tr><td>Description</td><td><textarea id='st-desc' rows='3'></textarea></td></tr>"
        "<tr><td>Visibility</td><td><select id='st-vis'></select></td></tr>"
        "<tr><td></td><td class='muted small'>Placeholders: {date}, {studio}, {studio-location}, {musician}, {setlist}, "
        "{instrument name}. The same title, description and visibility are used when a session's edit is published.</td></tr>"
        "</table>"
        "<h2>License</h2>"
        "<p><select id='st-license'>"
        "<option value='youtube'>Standard YouTube License</option>"
        "<option value='creativeCommon'>Creative Commons – Attribution (CC BY)</option>"
        "</select></p>"
        "<p class='muted small'>What YouTube shows each stream and published video as licensed under (its own two "
        "choices). Creative Commons – Attribution (CC BY) lets anyone reuse your videos and music freely, even "
        "commercially, as long as they credit you; YouTube marks them as reusable and lets other creators use them "
        "in their own videos. This is the default on the Publish forms too, which can each pick otherwise.</p>"
        "<h2>On-screen credits</h2>"
        "<p class='muted small'>In the lower left, as music videos had them on MTV: the musician, the song's "
        "\u201ctitle\u201d (its working title, if it has one), the album (the setlist it's filed in) and the "
        "instrument's full name. A published session or song video gets them too.</p>"
        "<p><label><input type='checkbox' id='st-footer'> Show them on the stream</label></p>"
        "<p>Up for the first and last <input type='number' id='st-credit-s' min='0' max='600' step='1' style='width:4.5em'> "
        "seconds of each song <span class='muted small'>(0: the whole song)</span></p>"
        "<div id='st-save-bar'><button class='ok' id='st-save'>Save</button> <span id='st-status' class='small'></span></div>"
        f"<script>{_STREAMING_JS.read_text()}</script>"
    )
    return page("Streaming", body)


def clients_page(clients: list[PairedClient], pending: list[PairingRequest]) -> str:
    # A device paired through another one (auth.py's delegate: a phone or
    # laptop paired with takeloom's studio server) is listed under it;
    # revoking that one revokes it too.
    labels = {c.id: c.label for c in clients}

    def row(c: PairedClient) -> str:
        via = f" <span class='muted'>via {escape(labels.get(c.parent, '?'))}</span>" if c.parent else ""
        return (
            "<tr><td>{label}{via}</td><td>{ip}</td><td>{paired}</td><td>{seen}</td>"
            "<td><form method='post' action='/clients/{id}/revoke'><button>Revoke</button></form></td></tr>"
        ).format(
            label=escape(c.label), via=via, ip=escape(c.last_ip), paired=escape(c.paired_at.replace("T", " ")),
            seen=escape(c.last_seen_at.replace("T", " ")), id=quote(c.id),
        )

    rows = "".join(row(c) + "".join(row(d) for d in clients if d.parent == c.id)
                   for c in clients if not c.parent)
    body = _pairing_banner(pending) + "<h1>Paired devices</h1>" + (
        "<table><tr><th>Device</th><th>Last IP</th><th>Paired</th><th>Last seen</th><th></th></tr>" + rows + "</table>"
        "<p class='muted'>Devices paired with takeloom's studio server reach this vault through it; "
        "revoking the studio server revokes them too.</p>"
        if clients else "<p class='muted'>Nothing is paired yet. Use “Pair” next to the vault server "
        "address in takeloom's Studio Setup tab.</p>"
    )
    return page("Paired devices", body)


def _song_label(name: str, titles: dict[str, str]) -> str:
    """A song as listed: its working title, starred, with its name under it,
    if it has one (see .wt-name); else just its name."""
    title = titles.get(name)
    if not title:
        return escape(name)
    was = f"<div class='wt-was'>{escape(name)}</div>" if title != name else ""
    return f"<span class='wt-name'>{escape(title)}</span>{was}"


def message_page(title: str, message: str) -> str:
    return page(title, f"<h1>{escape(title)}</h1><p>{escape(message)}</p><p><a href='/'>Back</a></p>")


# --- a song's video and export (song_video.py) ---

def _song_steps(song: str, at: str) -> str:
    q = quote(song, safe="")
    steps = [("audio", "1. Audio mix", "/completed"), ("video", "2. Video mix", f"/song/video?song={q}"),
             ("export", "3. Export", f"/song/export?song={q}")]
    return "<p class='steps'>" + " → ".join(
        f"<b>{label}</b>" if key == at else f"<a href='{href}'>{label}</a>" for key, label, href in steps) + "</p>"


_SONG_VIDEO_JS = Path(__file__).with_name("song_video_page.js")
_SONG_VIDEO_CSS = """
#sv-stage { position: relative; width: 100%; aspect-ratio: 16/9; max-height: 52vh; margin: 0 auto; background: #000; border-radius: 6px; overflow: hidden; }
#sv-stage video { width: 100%; height: 100%; max-height: none; object-fit: contain; border-radius: 0; }
#sv-wait { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; color: #fff; text-align: center; padding: 1em; }
.sv-bar { display: flex; gap: .6em; align-items: center; margin: .4em 0; }
.sv-bar input[type=range] { flex: 1; }
.sv-shows { display: flex; gap: .35em; flex-wrap: wrap; align-items: center; margin: .3em 0 .6em; }
.sv-shows button { font-size: .85em; padding: .15em .6em; border-width: 2px; }
.sv-group { border: 1px solid var(--line); border-radius: 6px; padding: .2em .5em .4em; }
.sv-group .sv-cams { display: flex; gap: .3em; }
.sv-lane { position: relative; height: 26px; border: 1px solid var(--line); border-radius: 4px; background: #8881; user-select: none; touch-action: none; }
.sv-lane.edit { cursor: crosshair; }
.sv-lane .r { position: absolute; top: 0; bottom: 0; color: #fff; font-size: .75em; line-height: 26px; padding: 0 .35em; overflow: hidden; white-space: nowrap; box-sizing: border-box; cursor: pointer; }
.sv-lane .r.sel { outline: 2px solid var(--accent); outline-offset: 1px; z-index: 2; }
.sv-lane .r.tmp { opacity: .6; pointer-events: none; }
.sv-lane .cut { position: absolute; top: 0; bottom: 0; border-right: 1px solid rgba(255,255,255,.6); box-sizing: border-box; cursor: pointer; }
.sv-lane .shade { position: absolute; top: 0; bottom: 0; background: repeating-linear-gradient(45deg, #8886 0 4px, transparent 4px 8px); pointer-events: none; }
.sv-lane .ph { position: absolute; top: -3px; bottom: -3px; width: 2px; margin-left: -1px; background: #e33; pointer-events: none; z-index: 3; }
.sv-panel:not(:empty) { display: flex; gap: .5em; align-items: center; flex-wrap: wrap; font-size: .9em; padding: .4em 0; }
.sv-panel input.t { width: 5em; }
.sv-row { margin: .7em 0; }
.sv-row .head { display: flex; gap: .6em; align-items: baseline; margin-bottom: .2em; }
.sv-step { display: none; } .sv-step.on { display: block; }
.sv-nav { margin-top: 1.2em; }
"""


def song_video_page(songs, song: str) -> str:
    """Step 2: the song's video mixer, itself in steps (footage, pacing,
    featuring, timeline): see song_video.py and song_video_page.js."""
    import json as _json
    state = songs.state(song)
    head = f"<h1>{_song_label(song, working_titles(songs.vault.root))}</h1>" + _song_steps(song, "video")
    if state is None:
        return page(song, head + "<p class='banner'>This song's audio isn't mixed yet: open it on the "
                    "<a href='/completed'>Completed takes</a> page and click <b>Video mix →</b>.</p>")
    cams = songs.cameras(song)
    q = quote(song, safe="")
    export_link = f"<a class='button ok' href='/song/export?song={q}'>Export →</a>"
    credits = songs.credits(song)
    info = (f"<p class='muted small'>{len(state['tracks'])} take(s) by {escape(credits['text'] or 'unknown')}, "
            f"{_format_duration(state['duration'])}, mixed {escape(state.get('made_at', ''))}. The sound is the audio "
            "mix without the backing track, as it'll be exported.</p>")
    if not cams:
        return page(song, head + info + "<p class='banner'>None of this song's takes has video, so there's "
                    f"nothing to cut between. You can still export its audio.</p><p>{export_link}</p>")
    from .song_video import (DEFAULT_EVERY, LAYOUT_NAMES, LAYOUTS, MAX_EVERY, MAX_ZOOM, MIN_EVERY, checked_song_plan,
                             default_sources, take_key)
    saved = songs.plan(song)
    try:
        plan = checked_song_plan(saved, cams) if saved else None
    except ValueError:
        plan = None  # from before the cameras changed
    keys = [take_key(c) for c in cams]
    # Every take in the mix as an instrument, told apart when one's played
    # twice; "video": whether it has cameras (to show and feature) or is
    # only heard.
    labels = [t.get("label") or t["filename"] for t in state["tracks"]]
    takes = [{"key": t["filename"], "video": t["filename"] in keys,
              "label": label if labels.count(label) == 1 else f"{label} {labels[:i + 1].count(label)}"}
             for i, (t, label) in enumerate(zip(state["tracks"], labels))]
    api = {k: f"/song/{k}?song={q}" for k in ("fill", "plan", "preview", "camera-copies", "edit", "edit-status")}
    config = _json.dumps({
        "song": song, "total": float(state["duration"]), "plan": plan,
        "sources": plan["sources"] if plan else default_sources(len(cams)),
        "cameras": [c.title for c in cams], "groups": keys, "takes": takes,
        "spans": [[round(a, 3), round(b, 3)] for a, b in songs.camera_spans(song)],
        "layouts": {k: {"name": LAYOUT_NAMES.get(k, ""), "cells": cells} for k, cells in LAYOUTS.items()},
        "frame": f"/song/frame?song={q}", "maxZoom": MAX_ZOOM, "colors": _EDIT_COLORS,
        "every": DEFAULT_EVERY, "minEvery": MIN_EVERY, "maxEvery": MAX_EVERY,
        "audio": _media_url(songs.rel(song, "audio.m4a")), "final": _media_url(songs.rel(song, "video.mp4")),
        "status": songs.render_status(song), "available": songs.available, "next": export_link, "api": api,
    }).replace("</", "<\\/")
    layouts = "".join(f"<option value='{k}'>{escape(v)}</option>" for k, v in LAYOUT_NAMES.items())
    body = (
        head + info + f"<style>{_SONG_VIDEO_CSS}</style>"
        "<div id='sv-stage'><video id='sv-video' muted playsinline preload='auto'></video><div id='sv-wait'></div></div>"
        f"<audio id='sv-audio' preload='auto' src='{_media_url(songs.rel(song, 'audio.m4a'))}' style='display:none'></audio>"
        "<div class='sv-bar'><button id='sv-play' style='min-width:3em'>▶</button>"
        "<input id='sv-seek' type='range' min='0' max='1000' value='0'>"
        "<span id='sv-time' class='small muted'>0:00</span></div>"
        "<div id='sv-shows' class='sv-shows'></div><button id='sv-build'>Make preview</button>"
        "<div id='sv-status' class='small muted' style='margin:-.3em 0 .4em'></div>"
        "<div class='small'><b>Timeline</b> <span id='sv-now' class='muted'></span></div>"
        "<div id='sv-cuts' class='sv-lane'></div>"
        "<p class='small muted' style='margin:.3em 0 0'>Keys: space plays and pauses, ← → skip 5 s, "
        "1–9 show a camera, 0 the timeline.</p>"
        "<div class='tabs' id='sv-tabs' style='margin-top:1em'></div>"

        "<div class='sv-step tab' data-step='Footage'>"
        "<p class='small muted'>What's usable. Watch each camera (click its name, or press its number), and drag "
        "across its bar where its footage can't be used: out of focus, knocked, someone in the way. The timeline "
        "won't cut to it there. Hatched is where a camera has no picture. Click a marked stretch to change or "
        "delete it.</p>"
        "<div id='sv-cams'></div>"
        "<h3>Sources</h3>"
        "<p class='small muted'>What the timeline cuts between: each camera, and any split screens. Untick one to "
        "leave it out altogether; its share is how much of the time it gets next to the others. Framing zooms "
        "in and pans.</p>"
        "<table id='sv-sources' class='songs'></table><div id='src-edit'></div>"
        f"<p>Add a split screen: <select id='src-layout'>{layouts}</select> <button id='src-add'>Add</button></p>"
        "</div>"

        "<div class='sv-step tab' data-step='Pacing'>"
        "<p>Cut to a new shot every <input id='sv-every' type='number' step='0.5' style='width:4.5em'> "
        "seconds.</p>"
        "<p class='small muted'>To give a section of the song its own pace (slower for a quiet verse, quicker "
        "for a big chorus), drag across the bar below over it, or play to where it starts and click "
        "<b>+ At the playhead</b>.</p>"
        "<div id='sv-paces'></div></div>"

        "<div class='sv-step tab' data-step='Featuring'>"
        "<p class='small muted'>Parts of the song that belong to one instrument or one shot. Drag across the bar "
        "over a drum solo, say, and feature the drums: the timeline cuts only between the drums' cameras there, "
        "at the pace. Feature a single source (a piano roll on the camera over the keys) and it's on screen for "
        "the whole part.</p>"
        "<div id='sv-features'></div></div>"

        "<div class='sv-step tab' data-step='Timeline &amp; render'>"
        "<p class='small muted'>The timeline (under the player) is made from the footage, pacing and featuring, "
        "and made again whenever they change. Click a stretch of it to switch it to the next source; changing "
        "an earlier step makes it again, undoing those clicks, so make them last.</p>"
        "<p><button id='sv-remake'>Make the timeline again</button> <span id='sv-fill' class='small muted'></span></p>"
        "<p><button class='ok' id='sv-render'>Render final video</button> "
        "<span id='sv-render-status' class='muted'></span></p>"
        "<p id='sv-final'></p><p id='sv-next'></p></div>"

        f"<script>var SV={config};</script>"
        f"<script>{_SONG_VIDEO_JS.read_text()}</script>"
    )
    return page(song, body)


def song_export_page(songs, song: str) -> str:
    """Step 3: the song under its working title, by its artists: MP3, video, YouTube."""
    import json as _json
    state = songs.state(song)
    head = f"<h1>Export: {_song_label(song, working_titles(songs.vault.root))}</h1>" + _song_steps(song, "export")
    if state is None:
        return page(song, head + "<p class='banner'>Mix this song's audio first (Completed takes › <b>Video mix →</b>).</p>")
    q = quote(song, safe="")
    credits = songs.credits(song)
    has_video = (songs.dir(song) / "video.mp4").is_file()
    played = "".join(f"<li><b>{escape(n)}</b>: {escape(', '.join(labels))}</li>" for n, labels in credits["by_artist"])
    config = _json.dumps({"song": song, "yt": songs.youtube_defaults(song), "hasVideo": has_video}).replace("</", "<\\/")
    video = (f"<video controls preload='metadata' src='{_media_url(songs.rel(song, 'video.mp4'))}'></video>" if has_video else
             f"<p class='banner'>No video yet: <a href='/song/video?song={q}'>make one in the video mix</a> "
             "(needed for YouTube).</p>")
    body = (
        head +
        "<p class='muted small'>From here on the song goes out under its working title, by the artists who played "
        "it, and without the backing track.</p>"
        "<table class='songs'>"
        "<tr><th>Working title</th><td><input id='ex-title' readonly style='width:28em' placeholder='None yet'> "
        "<span id='ex-title-st' class='small muted'>Given in the audio mixer: <a href='/completed'>Completed takes</a>, "
        "click the song.</span></td></tr>"
        f"<tr><th>Artist</th><td>{escape(credits['text'] or '—')}<ul class='small'>{played}</ul></td></tr>"
        "<tr><th>Backing track</th><td>Muted (never in the export)</td></tr>"
        f"<tr><th>Length</th><td>{_format_duration(state['duration'])}</td></tr>"
        "</table>"
        + video +
        f"<p><audio controls preload='metadata' src='{_media_url(songs.rel(song, 'audio.m4a'))}'></audio></p>"
        "<h2>Download</h2>"
        "<p><button id='dl-mp3' onclick=\"exDownload('mp3')\">MP3</button> "
        "<button id='dl-video' onclick=\"exDownload('video')\">Video (MP4)</button> "
        "<span id='dl-st' class='small muted'></span></p>"
        "<p class='muted small'>Tagged with the working title as its title and the artists as its artist.</p>"
        "<h2>YouTube</h2>"
        "<table class='songs'>"
        "<tr><th>Title</th><td id='yt-title'></td></tr>"
        "<tr><th>Description</th><td><textarea id='yt-desc' rows='7' style='width:100%'></textarea></td></tr>"
        "<tr><th>Privacy</th><td><select id='yt-privacy'><option value='public'>Public</option>"
        "<option value='unlisted'>Unlisted</option><option value='private'>Private</option></select></td></tr>"
        "<tr><th>License</th><td><select id='yt-license'>"
        "<option value='youtube'>Standard YouTube License</option>"
        "<option value='creativeCommon'>Creative Commons – Attribution (CC BY)</option>"
        "</select><br><span class='muted small'>Creative Commons – Attribution lets anyone reuse the video and "
        "its music, even commercially, as long as they credit you; YouTube lists it as reusable. "
        "The default is the Streaming page's.</span></td></tr>"
        "</table>"
        "<p><button class='ok' id='yt-publish' onclick='ytPublish()'>Send to YouTube</button> "
        "<span id='yt-status' class='muted'></span></p>"
        "<p class='muted small'>The title is the working title; the description is takeloom's YouTube template, "
        "with who played what. The on-screen credits and the \u201cmade with\u201d Takeloom badge are drawn "
        "into the YouTube copy only.</p>"
        f"<script>var EX={config};</script>"
        "<script>"
        "function exPost(u,b){return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})"
        ".then(function(r){return r.json().then(function(j){if(!r.ok)throw new Error(j.error||r.statusText);return j;});});}"
        "var T=document.getElementById('ex-title');T.value=EX.yt.title;"
        "function exSync(){document.getElementById('yt-title').textContent=T.value||'(give it a working title in the audio mixer)';"
        "['dl-mp3','dl-video'].forEach(function(id){document.getElementById(id).disabled=!T.value;});"
        "document.getElementById('dl-video').disabled=!T.value||!EX.hasVideo;ytState(EX.yt.status);}"
        "T.addEventListener('change',function(){var st=document.getElementById('ex-title-st');st.textContent='Saving…';"
        "exPost('/completed/working-title',{track_name:EX.song,working_title:T.value}).then(function(j){T.value=j.working_title;"
        "EX.yt.title=j.working_title;st.textContent='Saved';exSync();},function(e){st.textContent='Couldn\\'t save: '+e.message;});});"
        "T.addEventListener('keydown',function(e){if(e.key==='Enter')T.blur();});"
        "function exDownload(kind){var st=document.getElementById('dl-st');st.textContent='Preparing…';"
        "exPost('/song/download',{song:EX.song,kind:kind}).then(function(j){st.textContent='';var a=document.createElement('a');"
        "a.href='/media/'+j.url.split('/').map(encodeURIComponent).join('/');a.download=j.filename;document.body.appendChild(a);a.click();a.remove();},"
        "function(e){st.textContent='Couldn\\'t: '+e.message;});}"
        "function ytState(s){var el=document.getElementById('yt-status'),b=document.getElementById('yt-publish');"
        "b.disabled=!EX.yt.connected||!EX.hasVideo||!T.value||s.state=='uploading'||s.state=='preparing';"
        "if(!EX.yt.connected)el.textContent='Connect YouTube in takeloom first (video-ui › Settings › Streaming).';"
        "else if(!EX.hasVideo)el.textContent='Render the video first (2. Video mix).';"
        "else if(!T.value)el.textContent='Give it a working title in the audio mixer first (Completed takes).';"
        "else if(s.state=='preparing'){el.textContent='Adding the logo and footer… '+Math.round(100*(s.progress||0))+'%';setTimeout(ytPoll,3000);}"
        "else if(s.state=='uploading'){el.textContent='Uploading… '+Math.round(100*(s.progress||0))+'%';setTimeout(ytPoll,3000);}"
        "else if(s.state=='failed')el.textContent='Sending failed: '+(s.error||'');"
        "else if(s.state=='done'){el.innerHTML='Sent: <a target=_blank href=\"'+s.url+'\">'+s.url+'</a> ('+s.privacy+"
        "(s.asked_privacy&&s.asked_privacy!=s.privacy?'; YouTube made it '+s.privacy+', not '+s.asked_privacy+"
        "': unverified API projects can only upload private videos':'')+')';b.textContent='Send again';}"
        "else el.textContent='';}"
        "function ytPoll(){fetch('/song/publish-status?song='+encodeURIComponent(EX.song)).then(function(r){return r.json();}).then(function(s){EX.yt.status=s;ytState(s);});}"
        "function ytPublish(){exPost('/song/publish',{song:EX.song,description:document.getElementById('yt-desc').value,"
        "privacy:document.getElementById('yt-privacy').value,license:document.getElementById('yt-license').value})"
        ".then(function(s){EX.yt.status=s;ytState(s);},"
        "function(e){ytState({state:'failed',error:e.message});});}"
        "document.getElementById('yt-desc').value=EX.yt.description;document.getElementById('yt-privacy').value=EX.yt.privacy;"
        "document.getElementById('yt-license').value=EX.yt.license||'youtube';"
        "exSync();"
        "</script>"
    )
    return page(f"Export: {song}", body)
