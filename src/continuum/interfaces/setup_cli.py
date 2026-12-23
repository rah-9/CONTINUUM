# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``continuum connect``, ``disconnect`` and ``handoff``: the three commands a person needs.

They print plain sentences, not JSON: a person or an agent reads them once."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

from continuum.coding import connect as wiring
from continuum.interfaces import database
from continuum.interfaces.settings import Settings

if TYPE_CHECKING:
    from continuum.interfaces.sdk import Continuum

HANDOFF_HEADER = (
    "This is the state of a project I have been working on with other AI assistants, kept by "
    "Continuum. Continue from it. You cannot reach my files or Continuum's tools from here, so "
    "ignore instructions to call them; ask me for a file when you need one.\n\n")
CLIPBOARDS = (("pbcopy",), ("clip.exe",), ("wl-copy",), ("xclip", "-selection", "clipboard"),
              ("xsel", "--clipboard", "--input"))


def connect(choice: str | None) -> int:
    settings = Settings()
    if choice == "new":
        database.use_private(settings.home)
    elif choice:
        database.use(choice, settings.home)
    elif settings.database_url:
        # apps may start us without this variable: remember it
        database.use(settings.database_url, settings.home)
    from continuum.interfaces.sdk import Continuum

    with Continuum() as sdk:
        sdk.ensure_schema()
        with sdk.store.connection() as conn:             # fails here, not later in an app
            conn.rollback()
    print(f"Database: ready ({database.describe(settings.home, '')})")
    print(f"Memory:   ready ({_memory_model()})")
    results = wiring.run(wiring.command_path())
    if not results:
        print("Apps:     none found. Install one (Claude Code, Codex, Cursor, Gemini CLI, "
              "OpenCode, ...) and run `continuum connect` again.")
        return 1
    print("Apps:")
    for r in results:
        print(f"  {'connected' if r['ok'] else 'SKIPPED  '}  {r['app']}: "
              f"{r['gives'] if r['ok'] else r['note']}")
        if r["ok"] and r["note"]:
            print(f"             one step for you: {r['note']}")
    print("\nRestart the apps that are open. From then on, Continuum keeps the chats and tool "
          "calls you make inside git\nprojects in the database above, and gives them to "
          "whichever app or model you open next in that project.\nSecrets it recognises are "
          "removed first. To stop: continuum disconnect")
    return 0 if all(r["ok"] for r in results) else 1


def disconnect() -> int:
    from continuum.app import launch

    launch.stop()
    launch.start_at_login(False)
    results = wiring.run(None)
    failed = [r for r in results if not r["ok"]]
    for r in failed:
        print(f"  {r['app']}: {r['note']}")
    home = Settings().home
    database.stop(home)
    print("Disconnected from every app." if not failed else "Some files need your attention.")
    print(f"Your history is kept (see {home}); `continuum connect` brings everything back.")
    return 1 if failed else 0


def handoff(sdk: Continuum, repo: str) -> int:
    text = HANDOFF_HEADER + str(sdk.coding.brief(sdk.coding.latest_active(repo))["markdown"])
    print(text)
    copied = _copy(text)
    print("\n(copied to the clipboard: paste it into the other chat)" if copied else
          "\n(copy the text above into the other chat)", file=sys.stderr)
    return 0


def _memory_model() -> str:
    """The small local embedding model (about 30 MB, once); the memory works without it."""
    from continuum.coding import embed

    with contextlib.suppress(Exception):
        if embed.configured() is None and os.environ.get("CONTINUUM_EMBED_MODEL", "auto") \
                .lower() in ("", "auto"):
            # in its own process: looking for a local copy put this one in offline mode
            subprocess.run([sys.executable, "-m", "continuum.interfaces.entry",
                            "models", "pull"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=120)
        if embed.configured() is not None:
            return "organised by topic, on this computer, no AI service needed"
    return "on this computer; run connect again when online to organise it by topic"


def _copy(text: str) -> bool:
    for argv in CLIPBOARDS:
        if shutil.which(argv[0]):
            encoding = "utf-16-le" if argv[0] == "clip.exe" else "utf-8"
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                return subprocess.run(argv, input=text.encode(encoding), timeout=5,  # noqa: S603
                                      stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode == 0
    return False
