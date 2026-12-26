# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The browser extension's way to Continuum on this computer (Chrome native messaging).

The browser starts ``continuum`` itself, with the extension's address as the argument, and
only for the extension named in the file ``register`` writes. Messages are JSON with a
four-byte length, over stdin and stdout: no port is opened, and no website can reach it.

Requests: ``save`` (the chat that is open), ``list`` (chats from other apps), ``load`` (one
chat as text, in pieces below the browser's 1 MB limit for one message).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import struct
import sys
import threading
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import IO, Any

from continuum.chats.library import Library
from continuum.core.errors import ContinuumError
from continuum.interfaces.settings import Settings

NAME = "com.continuum.chats"
# Follows from the public ``key`` in extension/manifest.json, so it is the same everywhere.
EXTENSION_ID = "mbmjamaokicpkhpbmmedbigbjmhfjmgc"
ORIGIN = f"chrome-extension://{EXTENSION_ID}/"
PIECE = 150_000                  # characters; at most 4 bytes each, and JSON's escapes
MAX_MESSAGE = 64 << 20
CHAT_CHARS = 1_500_000           # a file the web apps still take

Json = dict[str, Any]


def _receive(stream: IO[bytes]) -> Json | None:
    size = stream.read(4)
    if len(size) < 4:
        return None                                  # the browser closed the connection
    length = struct.unpack("=I", size)[0]
    if length > MAX_MESSAGE:
        raise ValueError("message too large")
    message = json.loads(stream.read(length))
    return message if isinstance(message, dict) else {}


def _send(stream: IO[bytes], message: Json) -> None:
    data = json.dumps(message, ensure_ascii=False).encode()
    stream.write(struct.pack("=I", len(data)) + data)
    stream.flush()


def answer(library: Library, message: Json) -> Iterator[Json]:
    what = message.get("do")
    if what == "save":
        head = library.shelf.capture(message)
        yield {"saved": head is not None}
    elif what == "list":
        yield {"chats": library.view(here=str(message.get("here") or "") or None,
                                     search=str(message.get("search") or ""))}
    elif what == "load":
        key = str(message.get("chat"))
        found = library.text(key, CHAT_CHARS)
        for start in range(0, len(found.text), PIECE):
            yield {"piece": found.text[start:start + PIECE], "more": True}
        yield {"piece": "", "more": False, "note": found.note}
    else:
        yield {"error": "unknown request"}


def serve(library: Library, source: IO[bytes], out: IO[bytes]) -> None:
    while (message := _receive(source)) is not None:
        ident = message.get("id_")
        try:
            for reply in answer(library, message):
                _send(out, {"id_": ident, **reply})
        except Exception as exc:                     # one bad request never ends the link
            print(f"continuum: {type(exc).__name__}: {exc}", file=sys.stderr)
            _send(out, {"id_": ident, "error": str(exc) if isinstance(exc, ContinuumError)
                        else "Continuum could not do that"})


def main() -> int:
    if os.name == "nt":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)       # type: ignore[attr-defined]
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)      # type: ignore[attr-defined]
    settings = Settings()
    opened: list[Any] = []

    def open_database() -> None:
        from continuum.interfaces.sdk import Continuum

        with contextlib.suppress(Exception):
            sdk = Continuum(settings)
            with sdk.store.connection() as conn:
                conn.rollback()
            opened.append(sdk)

    def store() -> Any:
        if not opened:
            raise RuntimeError("the database is not open (yet)")
        return opened[0].store

    out = sys.stdout.buffer
    sys.stdout = sys.stderr                          # nothing else may write to the browser
    # most chats are in files: the list never waits for the database
    threading.Thread(target=open_database, daemon=True).start()
    try:
        serve(Library(settings.home, store), sys.stdin.buffer, out)
    finally:
        for sdk in opened:
            sdk.close()
    return 0


# ---- setting it up (continuum connect / disconnect) ---------------------------------------

def _browsers() -> list[tuple[str, Path, str]]:
    """(browser, its settings folder, its Windows registry path)"""
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        folders = {"Chrome": "Google/Chrome", "Edge": "Microsoft Edge",
                   "Brave": "BraveSoftware/Brave-Browser", "Chromium": "Chromium",
                   "Vivaldi": "Vivaldi"}
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        folders = {"Chrome": "Google/Chrome", "Edge": "Microsoft/Edge",
                   "Brave": "BraveSoftware/Brave-Browser", "Chromium": "Chromium"}
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        folders = {"Chrome": "google-chrome", "Edge": "microsoft-edge",
                   "Brave": "BraveSoftware/Brave-Browser", "Chromium": "chromium",
                   "Vivaldi": "vivaldi"}
    # Brave and Vivaldi read Chrome's registry entry
    registry = {"Edge": r"Software\Microsoft\Edge", "Chromium": r"Software\Chromium"}
    return [(name, base / folder, registry.get(name, r"Software\Google\Chrome"))
            for name, folder in folders.items()]


def _registry(path: str, manifest: Path | None) -> None:
    import winreg

    key = rf"{path}\NativeMessagingHosts\{NAME}"
    if manifest is None:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)   # type: ignore[attr-defined]
        except FileNotFoundError:
            return
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as opened:  # type: ignore[attr-defined]
        winreg.SetValueEx(opened, "", 0, winreg.REG_SZ, str(manifest))  # type: ignore[attr-defined]


def register(command: str, home: Path) -> tuple[list[str], Path]:
    """Copy the extension to a folder that stays, and let each browser start Continuum.
    Returns the browsers found and that folder."""
    folder = home / "browser-extension"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for file in resources.files("continuum.chats").joinpath("extension").iterdir():
        (folder / file.name).write_bytes(file.read_bytes())
    manifest = json.dumps({"name": NAME, "description": "Continuum: continue a chat anywhere",
                           "path": command, "type": "stdio", "allowed_origins": [ORIGIN]},
                          indent=2) + "\n"
    found = []
    for name, settings, registry in _browsers():
        if not settings.is_dir():
            continue
        if os.name == "nt":
            file = home / f"{NAME}.json"
            file.write_text(manifest, encoding="utf-8")
            _registry(registry, file)
        else:
            file = settings / "NativeMessagingHosts" / f"{NAME}.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(manifest, encoding="utf-8")
        found.append(name)
    return found, folder


def unregister(home: Path) -> None:
    for _, settings, registry in _browsers():
        if os.name == "nt":
            _registry(registry, None)
        (settings / "NativeMessagingHosts" / f"{NAME}.json").unlink(missing_ok=True)
    (home / f"{NAME}.json").unlink(missing_ok=True)
    shutil.rmtree(home / "browser-extension", ignore_errors=True)
