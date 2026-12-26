# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The option inside the other app (D-059): the real extension and the real link to Continuum in
Chromium, on stand-ins for claude.ai and chatgpt.com; and the chats only the hooks saw."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from continuum.chats import browser_host
from continuum.chats.library import Library
from continuum.coding.service import CodingContinuity
from continuum.coding.transcript import Message
from continuum.core.ids import RandomIds
from tests.integration.test_coding import repo  # noqa: F401  (a fixture)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "chatbots"


def _playwright() -> bool:
    node = shutil.which("node")
    return bool(node) and sys.platform == "linux" and subprocess.run(
        [node, "-e", "require('fs').accessSync(require('playwright').chromium.executablePath())"],
        cwd=FIXTURES, capture_output=True).returncode == 0


@pytest.mark.skipif(not _playwright(), reason="needs node, playwright and its chromium")
def test_a_chat_moves_both_ways_between_the_web_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    profile = tmp_path / "config" / "chromium"
    profile.mkdir(parents=True)
    command = shutil.which("continuum", path=str(Path(sys.executable).parent))
    found, extension = browser_host.register(command, tmp_path / "home")
    assert found == ["Chromium"]
    env = {**os.environ, "HOME": str(tmp_path), "CONTINUUM_HOME": str(tmp_path / "home"),
           "CONTINUUM_DATABASE_URL": "postgresql://none@127.0.0.1:1/none"}
    done = subprocess.run(["node", str(FIXTURES / "check.cjs"), str(profile), str(extension),
                           str(FIXTURES)], capture_output=True, text=True, env=env, timeout=90)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    # Claude -> ChatGPT: offered in a new chat only, complete, with the reply written after the
    # page was loaded; and nothing is sent for the person
    assert out["offered"] and not out["offeredInsideAChat"] and out["arrived"]
    for part in ("40,000 pounds", "Loose leaf only", "Agent 2: Lin & Co",
                 "Noted: Lin & Co supplies the shop."):
        assert part in out["inChatgpt"], part
    assert "abandoned" not in out["inChatgpt"] and out["sent"] == 0
    # ChatGPT -> Claude: long, so a file; through the page's file field, or pasted without one
    for way in ("file", "noInput"):
        assert "Chat from ChatGPT - Word counter script.md" in out[way]["names"]
        assert out[way]["names"].count(".md") == 1
        assert "('the', 812)" in out[way]["attached"]
        assert "One more thing. Long text." in out[way]["attached"]
        assert "continue from where it stopped" in out[way]["typed"]
    assert out["requests"] == 2                      # the pages' own; the extension sends none


def test_a_chat_only_the_hooks_saw(store, clock, tmp_path, repo):  # noqa: F811
    coding = CodingContinuity(store, clock=clock, ids=RandomIds())
    coding.capture(str(repo), [Message("user", "Rename the export"), Message(
        "agent", "Renamed " + "x" * 30_000 + " END")], source="cursor", chat_id="c-1")
    coding.record_activity(str(repo), [
        {"v": 1, "app": "cursor", "chat": "c-1", "phase": "start", "call_key": "k", "tool": "grep",
         "call_id": "k", "kind": "builtin", "server": None, "effect": "read", "skill": None,
         "agent_id": None, "input": {"pattern": "export"}, "at": None},
        {"v": 1, "app": "cursor", "chat": "c-1", "phase": "finish", "call_key": "k",
         "tool": "grep", "call_id": "k", "kind": "builtin", "server": None, "effect": "read",
         "skill": None, "agent_id": None, "input": {"pattern": "export"}, "status": "ok",
         "exit_code": 0, "duration_ms": 1, "output": "hit " * 6000 + "LAST", "error": None,
         "at": None, "media": []}], source="cursor", chat_id="c-1")
    library = Library(tmp_path / "home", lambda: store)
    head = next(h for h in library.heads() if h.app == "cursor")
    assert (head.key, head.title) == ("cursor:c-1", "Rename the export")
    text = library.text(head.key, 200_000)
    assert text.complete and "x" * 30_000 + " END" in text.text      # whole, not the excerpt
    assert "hit LAST" in text.text and "pattern: export" in text.text


def test_without_a_database_the_other_chats_are_still_there(tmp_path):
    def broken():
        raise OSError("no database")

    library = Library(tmp_path, broken)
    library.shelf.capture({"app": "gemini", "id": "g", "title": "Tea", "visible": [
        {"role": "user", "text": "Hello"}, {"role": "assistant", "text": "Hi"}]})
    assert "gemini:g" in [h.key for h in library.heads()]
