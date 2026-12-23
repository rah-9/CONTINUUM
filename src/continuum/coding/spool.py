# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""A local, append-only spool between app hooks and the database (D-042).

A hook runs before and after *every* tool call, so it must cost milliseconds, never wait
for the database, and never lose an event when the database is down. It redacts the
payload, writes it to its own file (atomic rename), starts a background drainer if none
is running, and exits. The drainer applies spooled payloads to the journal in order,
deleting each file only after its transaction committed; a payload that cannot be
applied is moved to ``failed/`` and logged, never retried forever.

Standard library only (plus the redactor). The spool lives in ``$CONTINUUM_HOME/spool``
with owner-only permissions.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

TMP_STALE_SECONDS = 3600
DATABASE_FILE = "database.json"     # which PostgreSQL to use (interfaces/database.py)


def home() -> Path:
    return Path(os.environ.get("CONTINUUM_HOME") or Path.home() / ".continuum").expanduser()


def ensure_home(path: Path | None = None) -> Path:
    """Create the home directory. A *new* one is marked, so that the first use may choose a
    database; an unmarked one belongs to an earlier installation (D-056)."""
    path = path or home()
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)
        with contextlib.suppress(FileExistsError), \
                open(path / DATABASE_FILE, "x", encoding="utf-8") as fh:
            fh.write('{"mode": "auto"}')
    return path


def spool_dir() -> Path:
    path = ensure_home() / "spool"
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    return path


def _redact(value: Any, redactor: Any, depth: int = 0) -> Any:
    if depth > 40:
        return None
    if isinstance(value, str):
        return redactor.text(value)
    if isinstance(value, list):
        return [_redact(v, redactor, depth + 1) for v in value]
    if isinstance(value, dict):
        return {k: _redact(v, redactor, depth + 1) for k, v in value.items()}
    return value


def write(entry: dict[str, Any]) -> Path:
    """Spool one entry (redacted first: secrets never reach the disk through us)."""
    from continuum.core.redaction import Redactor

    entry = _redact(entry, Redactor.from_environment())
    folder = spool_dir()
    name = f"{time.time_ns():020d}-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    tmp = folder / (name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(entry, fh, ensure_ascii=False)
    os.replace(tmp, folder / name)
    return folder / name


REPEAT_SECONDS = 10.0     # hooks of one event run together; a real repeat comes later


def already_reported(payload: dict[str, Any], source: str) -> bool:
    """Whether another installation of our hooks (the person's own and a repository's can
    both be active) has just reported this very payload. The same installation reporting it
    again is a real repetition and is kept."""
    folder = spool_dir() / "seen"
    folder.mkdir(exist_ok=True)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    mark = folder / digest[:32]
    try:
        with open(mark, "x", encoding="utf-8") as fh:
            fh.write(source)
        return False
    except FileExistsError:
        pass
    try:
        fresh = time.time() - mark.stat().st_mtime < REPEAT_SECONDS
        # empty: the other hook is between creating and writing it, so it is not ours
        if fresh and mark.read_text(encoding="utf-8") != source:
            return True
        mark.write_text(source, encoding="utf-8")
    except OSError:                                  # swept meanwhile: keep the report
        pass
    return False


def sweep_marks() -> None:
    folder = spool_dir() / "seen"
    for mark in folder.glob("*") if folder.is_dir() else ():
        with contextlib.suppress(OSError):
            if time.time() - mark.stat().st_mtime > 6 * REPEAT_SECONDS:
                mark.unlink()
    folder = spool_dir() / "told"
    for file in folder.glob("*") if folder.is_dir() else ():
        with contextlib.suppress(OSError):
            if time.time() - file.stat().st_mtime > TOLD_SECONDS:
                file.unlink()


TOLD_SECONDS = 14 * 86400.0


def _told_file(chat: str | None) -> Path:
    return spool_dir() / "told" / hashlib.sha256((chat or "").encode()).hexdigest()[:32]


def told(chat: str | None) -> set[str]:
    """What a chat was already reminded of: nothing is said twice in one chat."""
    try:
        return set(_told_file(chat).read_text(encoding="utf-8").split()) if chat else set()
    except OSError:
        return set()


def tell(chat: str | None, items: set[str]) -> None:
    if not chat:
        return
    file = _told_file(chat)
    file.parent.mkdir(exist_ok=True)
    file.write_text("\n".join(sorted(items)), encoding="utf-8")


def pending() -> list[Path]:
    folder = spool_dir()
    # a writer killed between write and rename leaves a .tmp; nobody will finish it
    for tmp in folder.glob("*.json.tmp"):
        with contextlib.suppress(OSError):
            if time.time() - tmp.stat().st_mtime > TMP_STALE_SECONDS:
                tmp.unlink()
    return sorted(p for p in folder.glob("*.json"))


def entries() -> Iterator[tuple[Path, dict[str, Any] | None]]:
    for path in pending():
        try:
            yield path, json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            yield path, None


def quarantine(path: Path) -> None:
    failed = spool_dir() / "failed"
    failed.mkdir(exist_ok=True)
    with contextlib.suppress(OSError):
        os.replace(path, failed / path.name)


class Lock:
    """One drainer at a time: an OS file lock (``flock`` / ``msvcrt.locking``), released by
    the kernel when its process exits, so it never goes stale and is never taken over
    while its holder is still working."""

    def __init__(self, name: str = "drain", folder: Path | None = None) -> None:
        self.path = (folder or spool_dir()) / f"{name}.lock"
        self.fd: int | None = None

    def acquire(self) -> bool:
        if self.fd is not None:
            return True
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            return False
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def touch(self) -> None:
        """Kept for callers; an OS lock needs no heartbeat."""

    def release(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        with contextlib.suppress(OSError):
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


def start_drainer() -> None:
    """Start a background drainer that outlives the hook (never waits for it)."""
    if os.environ.get("CONTINUUM_HOOKS_SYNC"):
        return
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                              "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    with contextlib.suppress(OSError):
        subprocess.Popen([sys.executable, "-m", "continuum.coding.hooks", "--drain"],
                         **kwargs)


# ---- external-effect blocks (AGENTS.md inv. 8) ---------------------------------------

# Namespace of deny-list file names (see ``snapshot._STORE_NAMESPACE``).
_BLOCK_NAMESPACE = bytes.fromhex("636f6e74696e75756d2d626c6f636b73")


def _block_file(root: str) -> Path:
    digest = hashlib.sha256(_BLOCK_NAMESPACE + os.path.normcase(
        str(Path(root).resolve())).encode()).hexdigest()
    folder = home() / "blocks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{digest[:32]}.json"


def set_blocks(root: str, unresolved: list[dict[str, Any]],
               session_id: str | None = None) -> None:
    """Record the external calls of this repository whose outcome is unknown; the
    ``PreToolUse`` hook reads it (no database on the hot path)."""
    path = _block_file(root)
    external = [{"call_key": u["call_key"], "tool": u["tool"], "session_id": session_id}
                for u in unresolved if u.get("effect") == "external"]
    if external:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"root": root, "session_id": session_id,
                                   "unresolved": external}), encoding="utf-8")
        os.replace(tmp, path)
    elif path.exists():
        with contextlib.suppress(OSError):
            path.unlink()


def blocks_for(path: str) -> list[dict[str, Any]]:
    """Blocks of the project containing ``path``: its own, or a parent directory's (an
    app started in ``repo/src`` is still in ``repo``)."""
    try:
        here = Path(path).resolve()
    except OSError:
        return []
    for folder in [here, *here.parents][:32]:
        found = blocks(str(folder))
        if found:
            return found
    return []


def blocks(root: str) -> list[dict[str, Any]]:
    path = _block_file(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = data.get("unresolved") if isinstance(data, dict) else None
    return found if isinstance(found, list) else []
