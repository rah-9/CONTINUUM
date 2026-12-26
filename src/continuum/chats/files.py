# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""What every reader of an app's own chat files needs. Read-only."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NEWEST = 60                      # chats listed per app
HEAD_BYTES, TAIL_BYTES = 256 << 10, 64 << 10
SAFE_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}")

Json = dict[str, Any]


def home(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default).expanduser()


def app_data(name: str) -> Path:
    """Where desktop apps keep their settings on this operating system."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / name
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / name
    return home("XDG_CONFIG_HOME", ".config") / name


def records_of(data: bytes) -> list[Json]:
    out = []
    for line in data.splitlines():
        if line.strip():
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if isinstance(record, dict):
                    out.append(record)
    return out


def peek(path: Path) -> list[Json]:
    """The first and the last records: enough for a title."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        data = fh.read(HEAD_BYTES)
        if size > HEAD_BYTES + TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            data += b"\n" + fh.read()
        else:
            data += fh.read()
    return records_of(data)


def newest(paths: Iterable[Path]) -> list[tuple[float, Path]]:
    found = []
    for path in paths:
        with contextlib.suppress(OSError):
            found.append((path.stat().st_mtime, path))
    return sorted(found, reverse=True)[:NEWEST]


def words(content: Any) -> tuple[str, list[str]]:
    """The text of a message, and the names of files and images in it."""
    if isinstance(content, str):
        return content, []
    texts, files = [], []
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            kind = part.get("type")
            if isinstance(part.get("text"), str) and kind in (
                    None, "text", "input_text", "output_text", "Text"):
                texts.append(part["text"])
            elif kind in ("image", "input_image", "document", "file") or "inlineData" in part:
                name = part.get("title") or part.get("filename") or kind or "image"
                files.append(str(name))
    return "\n".join(texts), files


def iso(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, UTC).isoformat()
