"""The inspiration server's address and API key, kept on the vault for
every recording node.

A song requested on the vault's Setlists page can be any inspiration-
server song, and whichever node records next has to download its backing
from there. A node that has them set (Studio Setup) sends them here as
each session opens (PUT /api/inspiration); one that hasn't (the laptop)
gets them from here (GET /api/inspiration). Kept in SETTINGS_FILE,
readable only by this user, like the YouTube account (youtube.py).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SETTINGS_FILE = Path.home() / ".config" / "takeloom-vault" / "inspiration.json"


def load() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        return {"server": "", "api_key": ""}
    return {"server": str(data.get("server") or ""), "api_key": str(data.get("api_key") or "")}


def save(server: str, api_key: str) -> dict:
    server = server.strip().rstrip("/")
    if server and not server.startswith(("http://", "https://")):
        raise ValueError("The inspiration server must be an http:// or https:// URL")
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"server": server, "api_key": api_key}, f)
    os.replace(tmp, SETTINGS_FILE)
    return load()
