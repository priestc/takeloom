"""One `takeloom ui` per machine.

Two at once both open the audio interface and both take charge of the
vault's phones, and the one left in the background can sit spinning a CPU
core on an audio stream it isn't using (it happened: the app restarting
itself after an update, and opened again meanwhile). So a launch takes a
lock first (`acquire`); a second launch finds it held and asks whether to
quit the one already running (which may be stuck, or have no window to
find) and open fresh, or leave it be.

The lock is an flock on a file in the home folder, freed by the kernel
whenever its process ends however it ends, so a crash never leaves it
stuck. It's held through update_check's restart (os.execv) by passing the
open file down (TAKELOOM_LOCK_FD_<NAME>): the restarted process picks it
up rather than finding its own lock taken.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no guard
    fcntl = None  # type: ignore[assignment]


def _lock_path(name: str) -> Path:
    return Path.home() / f".takeloom-{name}.lock"


def _env_key(name: str) -> str:
    return "TAKELOOM_LOCK_FD_" + name.upper().replace("-", "_")


def _try_lock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _holder(path: Path) -> tuple[int | None, str]:
    """The pid written in the lock file and when it started, if readable."""
    try:
        pid_text, _, started = path.read_text().partition("\n")
        return int(pid_text), started.strip()
    except (OSError, ValueError):
        return None, ""


def _take(fd: int, name: str) -> None:
    os.ftruncate(fd, 0)
    os.pwrite(fd, f"{os.getpid()}\n{time.strftime('%H:%M')}\n".encode(), 0)
    # Kept open, and through an os.execv restart.
    os.set_inheritable(fd, True)
    os.environ[_env_key(name)] = str(fd)


def _ask_to_replace(name: str, pid: int | None, started: str) -> bool:
    """Ask, in a small window, whether to quit the running one."""
    since = f" (since {started})" if started else ""
    message = (f"Takeloom is already open{since}.\n\n"
               "Use that window. If you can't find it, or it's stuck, Takeloom can quit it and open a new "
               "one: anything it's recording stops.\n\nQuit it and open a new one?")
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        try:
            return bool(messagebox.askyesno("Takeloom is already open", message, icon="warning", parent=root))
        finally:
            root.destroy()
    except Exception:
        print(f"takeloom: {name} is already running" + (f" (process {pid})" if pid else "") + "; not starting another.",
              file=sys.stderr)
        return False


def _quit(pid: int, fd: int, timeout: float = 8.0) -> bool:
    """Ask `pid` to quit, then make it; True once its lock is free."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _try_lock(fd):
                return True
            time.sleep(0.2)
    return _try_lock(fd)


def acquire(name: str = "ui") -> None:
    """Take this machine's `name` lock, or exit: when another holds it and
    the person would rather keep it (or it can't be quit)."""
    if fcntl is None:
        return
    inherited = os.environ.get(_env_key(name))
    if inherited:
        # Restarted in place after an update: the lock came with us.
        try:
            fd = int(inherited)
            os.fstat(fd)
            _take(fd, name)
            return
        except (ValueError, OSError):
            pass
    path = _lock_path(name)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return  # can't guard: run anyway
    if _try_lock(fd):
        _take(fd, name)
        return
    pid, started = _holder(path)
    if pid is None or pid == os.getpid() or not _ask_to_replace(name, pid, started):
        sys.exit(0)
    if not _quit(pid, fd):
        print(f"takeloom: couldn't quit the running {name} (process {pid}); not starting another.", file=sys.stderr)
        sys.exit(1)
    print(f"takeloom: quit the {name} that was already running (process {pid}).", flush=True)
    _take(fd, name)
