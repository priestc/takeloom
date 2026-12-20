"""The studio's instruments (instruments.json), set up here on the vault's
Instruments page and nowhere else: every recording node pulls the list
(GET /api/instruments) as it starts, before it offers its instrument
buttons, and as a session opens, so an instrument added here is one every
node can record. A node keeps only its own settings for each (its monitor
volume, a keyboard's current voice): takeloom's backend.py
_pull_vault_instruments.

Each instrument is {"full_name", "label", "musician", "tuning",
"midi_device", "synth_voice"}: full_name (the make and model) is what it's
known by everywhere, in a session's log included; label is its type, what
its takes are filed under (two instruments sharing one share takes).

Until the vault has a list, the first node to ask gives it its own (seed).

Sessions recorded under a name that isn't on the list (one a node made up
before the list was the vault's, or an instrument renamed or removed since)
can be merged into one that is (merge): their logs say that one's name from
then on, which is what the credits and the session pages show.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from .compressor import LABELS
from .completed import MIDI_LABEL, MIDI_VOICES
from .store import _atomic_write

INSTRUMENTS_FILE = "instruments.json"

_NOTE = re.compile(r"[A-G](#|b)?-?\d")


class InstrumentError(ValueError):
    pass


def clean(entry: dict) -> dict:
    """`entry` as stored: every field, checked. Raises InstrumentError."""
    if not isinstance(entry, dict):
        raise InstrumentError("An instrument must be an object.")
    full_name = " ".join(str(entry.get("full_name") or "").split())
    if not full_name:
        raise InstrumentError("Every instrument needs a name (its make and model).")
    label = str(entry.get("label") or "").strip()
    if label not in LABELS:
        raise InstrumentError(f"{full_name}: its type must be one of {', '.join(LABELS)}.")
    tuning = entry.get("tuning") or []
    if isinstance(tuning, str):
        tuning = tuning.replace(",", " ").split()
    tuning = [str(n).strip() for n in tuning if str(n).strip()]
    bad = [n for n in tuning if not _NOTE.fullmatch(n)]
    if bad:
        raise InstrumentError(f"{full_name}: {', '.join(bad)} isn't a note (like E2, F#3 or Bb1).")
    midi_device = str(entry.get("midi_device") or "").strip()
    synth_voice = str(entry.get("synth_voice") or "").strip()
    if label == MIDI_LABEL:
        if not midi_device:
            raise InstrumentError(f"{full_name}: a MIDI keyboard needs its MIDI device's name "
                                  "(what the computer calls it, e.g. \"QX25\").")
        if synth_voice and synth_voice not in MIDI_VOICES:
            raise InstrumentError(f"{full_name}: its sound must be one of {', '.join(MIDI_VOICES)}.")
        tuning = []
    else:
        midi_device = synth_voice = ""
    out = {"full_name": full_name, "label": label, "musician": " ".join(str(entry.get("musician") or "").split()),
           "tuning": tuning, "midi_device": midi_device, "synth_voice": synth_voice}
    for key in ("freq_min_hz", "freq_max_hz"):  # the classifier's, hand-set on a node once: kept
        try:
            value = float(entry.get(key) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            out[key] = value
    return out


class InstrumentStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / INSTRUMENTS_FILE
        self._lock = threading.Lock()

    def _read(self) -> list[dict] | None:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        items = data.get("instruments") if isinstance(data, dict) else None
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else None

    def _write(self, items: list[dict]) -> None:
        items = sorted(items, key=lambda i: (LABELS.index(i["label"]) if i["label"] in LABELS else 99,
                                             i["full_name"].lower()))
        _atomic_write(self.path, json.dumps({"instruments": items}, indent=2).encode())

    def configured(self) -> bool:
        return self._read() is not None

    def all(self) -> list[dict]:
        return self._read() or []

    def labels(self) -> list[str]:
        """Every label takes can be filed under: a keyboard's are its voices."""
        labels: set[str] = set()
        for i in self.all():
            labels |= set(MIDI_VOICES) if i["label"] == MIDI_LABEL else {i["label"]}
        return sorted(labels)

    def seed(self, items: list) -> bool:
        """A node's own list, kept only if the vault has none yet."""
        cleaned = _dedupe([clean(i) for i in items or []])
        with self._lock:
            if self.configured():
                return False
            self._write(cleaned)
            return True

    def save(self, entry: dict, original: str = "") -> dict:
        """Add `entry`, or replace the one named `original` with it (a
        rename too: the sessions recorded under the old name are merged
        into the new one, see merge). Returns it as stored."""
        item = clean(entry)
        with self._lock:
            items = self.all()
            key = original.lower()
            clash = [i for i in items if i["full_name"].lower() == item["full_name"].lower()
                     and i["full_name"].lower() != key]
            if clash:
                raise InstrumentError(f"There's already an instrument called {clash[0]['full_name']}.")
            replaced = [i for i in items if i["full_name"].lower() == key] if original else []
            if original and not replaced:
                raise InstrumentError(f"No instrument called {original}.")
            items = [i for i in items if i["full_name"].lower() != key] if original else items
            self._write(items + [item])
        if original and replaced and replaced[0]["full_name"] != item["full_name"]:
            merge(self.root, replaced[0]["full_name"], item["full_name"])
        return item

    def delete(self, full_name: str) -> bool:
        with self._lock:
            items = self.all()
            kept = [i for i in items if i["full_name"].lower() != full_name.lower()]
            if len(kept) == len(items):
                return False
            self._write(kept)
            return True


def _dedupe(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for i in items:
        seen.setdefault(i["full_name"].lower(), i)
    return list(seen.values())


def _session_logs(root: Path):
    for path in sorted((root / "sessions").glob("*/session_log.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            yield path, data


def unlisted(root: Path, items: list[dict]) -> list[dict]:
    """The names sessions were recorded under that aren't instruments on
    the list: [{"full_name", "label", "sessions"}], most sessions first."""
    known = {i["full_name"].lower() for i in items}
    found: dict[str, dict] = {}
    for _path, data in _session_logs(root):
        name = str(data.get("instrument") or "").strip()
        if not name or name.lower() in known:
            continue
        entry = found.setdefault(name, {"full_name": name, "label": str(data.get("instrument_label") or ""),
                                        "sessions": 0})
        entry["sessions"] += 1
    return sorted(found.values(), key=lambda e: (-e["sessions"], e["full_name"].lower()))


def merge(root: Path, old: str, new: str) -> list[str]:
    """Every session recorded as instrument `old` says `new` from now on (its
    log's instrument, and its session_start note). Returns their names."""
    changed = []
    for path, data in _session_logs(root):
        if str(data.get("instrument") or "") != old:
            continue
        data["instrument"] = new
        for e in data.get("events") or []:
            if isinstance(e, dict) and e.get("event_type") == "session_start" and \
                    str(e.get("details") or "") == f"instrument={old}":
                e["details"] = f"instrument={new}"
        _atomic_write(path, json.dumps(data, indent=2).encode())
        changed.append(path.parent.name)
    return changed
