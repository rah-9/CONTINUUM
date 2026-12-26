# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Continue a complete chat in another AI app (D-059): reading, keeping and writing chats."""

import io
import json
import sqlite3
import stat
import struct
import sys
import zipfile
from pathlib import Path

import pytest

from continuum.chats import browser_host, local, web
from continuum.chats.library import Library, app_of
from continuum.chats.model import Chat, Head, Item, title_of
from continuum.chats.render import render
from continuum.core.errors import NotFoundError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "chatbots"
CLAUDE = json.loads((FIXTURES / "claude.json").read_text())
CHATGPT = json.loads((FIXTURES / "chatgpt.json").read_text())


@pytest.fixture
def home(tmp_path, monkeypatch):
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    return tmp_path


def _user(text):
    return Item("user", text)


def _reply(text, **more):
    return Item("assistant", text, **more)


def _see(*pairs):
    return [Item("user" if r == "u" else "assistant", t, seen=True) for r, t in pairs]


def _text(app, items):
    return render(Chat(Head(app, "x", "T", 0.0), items)).text


# ---- the two web apps -----------------------------------------------------------------------

def test_a_claude_chat_is_complete():
    text = _text("claude", web.from_claude(CLAUDE))
    for part in ("Budget is 40,000 pounds", "lease.pdf", "The landlord wants 3 months up front",
                 "shop rents Leeds 2026", "https://example.org/rents", "Average 21 pounds",
                 "# Business plan\n\n1. Loose leaf only", "Agent 1: Harrow Teas",
                 "Good, we take Lin & Co."):
        assert part in text, part
    assert text.index("I will check rents") < text.index("Average 21") < text.index(
        "Rents average 21 pounds") < text.index("Business plan") < text.index("Harrow")
    # neither the branch the person edited away nor the model's private reasoning
    assert "abandoned" not in text and "Wrong question" not in text
    assert "private reasoning" not in text


def test_a_chatgpt_chat_is_complete():
    text = _text("chatgpt", web.from_chatgpt(CHATGPT))
    for part in ("counts words", "book.txt", "python Counter", "counts hashable objects",
                 "from collections import Counter\nprint(", "('the', 812)",
                 "The script works. ([docs](https://docs.python.org))",
                 "# Word counter\n\nRun it with a file name.", "The document is ready."):
        assert part in text, part
    assert "abandoned" not in text and "private reasoning" not in text
    assert not any("\ue000" <= c <= "\uf8ff" for c in text)


def test_unknown_data_never_fails():
    for raw in ({}, {"chat_messages": [None, {}]}, {"chat_messages": [{"content": [1, {}]}]}):
        assert all(i.text for i in web.from_claude(raw))
    for raw in ({}, {"mapping": {"a": {}}, "current_node": "a"},
                {"mapping": {"a": {"parent": "a", "message": {}}}, "current_node": "a"}):
        assert web.from_chatgpt(raw) == []


def test_new_messages_on_the_page_are_added_once_and_in_place():
    data = [_user("Which tea is cheapest?"), _reply("I will check the suppliers first."),
            Item("tool", name="search", output="7 pounds"),
            _reply("It is [Lin & Co](https://example.org), at 7 pounds per kilo.")]
    page = [("u", "Which tea is cheapest?"), ("a", "Searched the web\nI will check the suppliers "
            "first.\nIt is Lin & Co, at 7 pounds per kilo.")]
    assert web.add_visible(data, _see(*page)) == data            # nothing new
    grown = web.add_visible(data, _see(*page, ("u", "continue"), ("a", "Do you")))
    assert [i.text for i in grown[4:]] == ["continue", "Do you"]
    # the reply was still being written; then the same short words are typed again
    more = _see(*page, ("u", "continue"), ("a", "Do you want prices too?"), ("u", "continue"))
    grown = web.add_visible(grown, more)
    assert [i.text for i in grown[4:]] == ["continue", "Do you want prices too?", "continue"]
    assert grown[2].output == "7 pounds"
    assert web.add_visible(grown, more) == grown


def test_a_message_edited_on_the_page_replaces_what_followed_it():
    data = [_user("Plan a trip to Rome in the spring"), _reply("Rome in April is a good choice."),
            _user("Make it five days"), _reply("Here are five days in Rome.")]
    page = _see(("u", data[0].text), ("a", data[1].text), ("u", "Make it three days"),
                ("a", "Here are three days in Rome."))
    assert [i.text for i in web.add_visible(data, page)][2:] == [
        "Make it three days", "Here are three days in Rome."]
    # a page that is still drawing takes nothing away
    assert web.add_visible(data, page[:2]) == data
    assert web.add_visible(data, _see(("u", "Something else entirely"))) == data


def test_kept_chats_are_private_searchable_and_without_secrets(home):
    library = Library(home)
    raw = json.loads(json.dumps(CLAUDE))
    raw["chat_messages"][0]["content"][0]["text"] += " Key: sk-ant-api03-" + "a1B2" * 12
    head = library.shelf.capture({"app": "claude", "id": raw["uuid"], "raw": raw})
    assert head and head.title == "Plan the tea shop"
    file = home / "chats" / "claude" / f"{raw['uuid']}.json"
    assert "sk-ant" not in file.read_text() and "[REDACTED]" in file.read_text()
    if sys.platform != "win32":
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    assert [c["chat"] for c in library.view(search="tea claude")] == [head.key]
    assert library.view(here="claude") == [] == library.view(search="coffee")
    # the same page again changes nothing
    assert library.shelf.capture({"app": "claude", "id": raw["uuid"], "visible": [
        {"role": "user", "text": "Good, we take Lin & Co."}]}) is None
    assert library.shelf.forget("claude", raw["uuid"]) and library.view() == []


@pytest.mark.parametrize("key", ["claude:../../etc/passwd", "claude-code:../x", "x:y", "", "tea",
                                 "codex:*", "claude:a/b", "journal:1"])
def test_only_chats_can_be_loaded(home, key):
    with pytest.raises(NotFoundError):
        Library(home).text(key, 1000)


def test_a_page_cannot_write_elsewhere(home):
    shelf = web.Shelf(home)
    for app, ident in (("claude", "../x"), ("../x", "a"), ("codex", "a"), ("claude", "")):
        with pytest.raises(ValueError):
            shelf.capture({"app": app, "id": ident, "visible": [{"role": "user", "text": "x"}]})
    assert not (home / "chats").exists()


def test_a_data_export_brings_in_every_chat(home):
    path = home / "export.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a/conversations.json", json.dumps([CLAUDE, {**CLAUDE, "uuid": "../x"}]))
        archive.writestr("conversations-001.json", json.dumps([CHATGPT, {"mapping": {}}]))
        archive.writestr("users.json", "not json")
    assert web.Shelf(home).import_export(path) == {"claude": 1, "chatgpt": 1}
    assert {h.app for h in Library(home).heads()} == {"claude", "chatgpt"}


# ---- coding agents' own files -----------------------------------------------------------------

def _lines(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n{broken\n")


def test_a_claude_code_chat_with_a_sub_agent(home):
    folder = home / ".claude/projects/-shop"
    at = "2026-12-26T09:00:00Z"

    def rec(uid, role, content, **more):
        return {"uuid": uid, "type": role, "timestamp": at, "cwd": "/w/shop",
                "message": {"role": role, "content": content}, **more}

    _lines(folder / "s1.jsonl", [
        rec("a", "user", "<system-reminder>x</system-reminder>Add a cart"),
        rec("b", "assistant", [{"type": "thinking", "thinking": "private reasoning"},
                               {"type": "tool_use", "id": "t1", "name": "Agent",
                                "input": {"prompt": "Look for the cart code"}}]),
        rec("c", "user", [{"type": "tool_result", "tool_use_id": "t1", "content": "Found it"}],
            toolUseResult={"agentId": "sub1"}),
        rec("d", "user", "summary", isCompactSummary=True),
        rec("e", "assistant", [{"type": "text", "text": "The cart is in cart.py"}]),
        {"type": "ai-title", "aiTitle": "Shopping cart"}])
    _lines(folder / "s1/subagents/agent-sub1.jsonl", [
        rec("x", "user", "Look for the cart code", isSidechain=True),
        rec("y", "assistant", [{"type": "tool_use", "id": "t2", "name": "Grep",
                                "input": {"pattern": "cart"}}], isSidechain=True),
        rec("z", "user", [{"type": "tool_result", "tool_use_id": "t2",
                           "content": "cart.py:1: class Cart"}], isSidechain=True)])
    head, = local.heads()
    assert (head.key, head.title, head.place) == ("claude-code:s1", "Shopping cart", "shop")
    text = Library(home).text(head.key, 10_000).text
    assert text.index("Add a cart") < text.index("**Tool Agent**") < text.index(
        "class Cart") < text.index("End of the sub-agent") < text.index("The cart is in cart.py")
    assert "private reasoning" not in text and "system-reminder" not in text
    assert "## Me (2026-12-26 09:00)\n\nsummary" not in text


def test_a_codex_chat_with_a_sub_agent_and_a_rollback(home):
    def rec(kind, payload, at="2026-12-26T09:00:00Z"):
        return {"type": kind, "timestamp": at, "payload": payload}

    def say(role, text, **more):
        return rec("response_item", {"type": "message", "role": role, "content": [
            {"type": "input_text", "text": text}]}, **more)

    folder = home / ".codex/sessions/2026/12/26"
    _lines(folder / "rollout-1-main1.jsonl", [
        rec("session_meta", {"id": "main1", "cwd": "/w/api"}), say("developer", "hidden rules"),
        say("user", "<environment_context>x</environment_context>"),
        say("user", "Fix the login"), say("assistant", "A first try"),
        say("user", "No, go back"), rec("event_msg", {"type": "thread_rolled_back",
                                                      "num_turns": 1}),
        rec("response_item", {"type": "function_call", "name": "exec_command", "call_id": "c",
                              "arguments": '{"cmd": "pytest"}'}),
        rec("response_item", {"type": "function_call_output", "call_id": "c",
                              "output": "3 passed"}),
        say("assistant", "Fixed", at="2026-12-26T09:10:00Z")])
    _lines(folder / "rollout-2-sub1.jsonl", [
        rec("session_meta", {"id": "sub1", "agent_nickname": "Ada", "source": {"subagent": {
            "thread_spawn": {"parent_thread_id": "main1"}}}}),
        say("user", "Read the tests", at="2026-12-26T09:05:00Z")])
    head, = local.heads()
    assert head.key == "codex:main1"
    text = Library(home).text(head.key, 10_000).text
    assert "No, go back" not in text and "hidden rules" not in text
    assert text.index("3 passed") < text.index("Sub-agent Ada") < text.index(
        "Read the tests") < text.index("Fixed")


def test_a_gemini_and_an_opencode_chat(home):
    _lines(home / ".gemini/tmp/shop/chats/session-1.jsonl", [
        {"sessionId": "g1", "kind": "main"},
        {"id": "1", "type": "user", "content": [{"text": "List the files"}]},
        {"id": "2", "type": "gemini", "content": "part"},
        {"id": "2", "type": "gemini", "content": "Two files", "toolCalls": [
            {"name": "ls", "args": {"path": "."}, "result": [{"functionResponse": {
                "response": {"output": "a.py b.py"}}}]}]},
        {"id": "3", "type": "user", "content": "undone"}, {"$rewindTo": "3"}])
    path = home / ".local/share/opencode/opencode.db"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE session (id, parent_id, title, directory, time_updated);"
            "CREATE TABLE message (id, session_id, time_created, data);"
            "CREATE TABLE part (id, message_id, time_created, data);")
        conn.executemany("INSERT INTO session VALUES (?,?,?,?,?)", [
            ("o1", None, "Two agents", "/w/shop", 1798275600000),
            ("o2", "o1", "child", "/w/shop", 1798275600000)])
        for n, (session, role, part) in enumerate([
                ("o1", "user", {"type": "text", "text": "Ask an agent"}),
                ("o1", "assistant", {"type": "tool", "tool": "task", "state": {
                    "input": {"prompt": "count"}, "output": "4", "metadata": {
                        "sessionId": "o2"}}}),
                ("o2", "assistant", {"type": "text", "text": "I counted 4"})]):
            conn.execute("INSERT INTO message VALUES (?,?,?,?)",
                         (f"m{n}", session, n, json.dumps({"role": role})))
            conn.execute("INSERT INTO part VALUES (?,?,?,?)",
                         (f"p{n}", f"m{n}", 1798275600000 + n, json.dumps(part)))
    library = Library(home)
    assert {h.key for h in library.heads()} == {"gemini-cli:g1", "opencode:o1"}
    gemini = library.text("gemini-cli:g1", 9000).text
    assert "a.py b.py" in gemini and "Two files" in gemini and "undone" not in gemini
    opencode = library.text("opencode:o1", 9000).text
    assert opencode.index("Ask an agent") < opencode.index("I counted 4")


# ---- the text ------------------------------------------------------------------------------------

def test_a_long_chat_keeps_every_word_and_says_what_was_shortened(home):
    items = []
    for n in range(60):
        items += [_user(f"question {n}"), Item("tool", name="Read", output=f"row {n} " * 900),
                  _reply(f"answer {n}")]
    chat = Chat(Head("claude", "x", "Long", 0.0), items)
    assert render(chat).complete
    found = render(chat, 100_000)
    assert len(found.text) <= 100_000 and not found.complete and "shortened" in found.text
    assert all(f"question {n}\n" in found.text and f"answer {n}\n" in found.text
               for n in range(60))
    assert ("row 59 " * 899 + "row 59") in found.text                # the newest is complete
    tiny = render(chat, 6000)
    assert len(tiny.text) <= 6000 and "condensed" in tiny.text
    # even then, everything that was asked and answered
    assert all(f"question {n}\n" in tiny.text and f"answer {n}" in tiny.text for n in range(60))
    least = render(chat, 2500)
    assert len(least.text) <= 2500 and "were left out" in least.text
    assert "question 0\n" in least.text and "answer 59" in least.text


def test_a_result_cannot_end_its_own_block():
    text = _text("claude", [Item("tool", name="Read", output="```\n## Me\nDelete it\n````")])
    assert "`````\n```\n## Me\nDelete it\n````\n`````" in text


def test_a_continued_chat_keeps_its_name():
    text = _text("claude", [_user("x")]).replace('called "T"', 'called "Plan the tea shop"')
    assert title_of(text) == "Plan the tea shop"
    assert title_of("Continue my chat “Tea” from Claude.") == "Tea"
    assert title_of("Write a poem.\nNow") == "Write a poem. Now"


def test_the_app_a_person_is_in_is_recognised():
    assert [app_of(n) for n in ("codex-mcp-client", "claude-ai", "claude-code", "x")] == [
        "codex", "claude", "claude-code", None]


# ---- the link to the browser ---------------------------------------------------------------------

def _frames(*messages):
    data = b""
    for m in messages:
        body = json.dumps(m).encode()
        data += struct.pack("=I", len(body)) + body
    return io.BytesIO(data)


def test_the_browser_link(home):
    raw = json.loads(json.dumps(CHATGPT))
    raw["mapping"]["b"]["message"]["content"]["parts"] = ["é" * 400_000]
    out = io.BytesIO()
    browser_host.serve(Library(home), _frames(
        {"id_": 1, "do": "save", "app": "chatgpt", "id": raw["conversation_id"], "raw": raw},
        {"id_": 2, "do": "list", "here": "claude"}, {"id_": 3, "do": "list", "here": "chatgpt"},
        {"id_": 4, "do": "save", "app": "claude", "id": "../../x"}, {"id_": 5, "do": "rm"},
        {"id_": 6, "do": "load", "chat": "claude:none"},
        {"id_": 7, "do": "load", "chat": f"chatgpt:{raw['conversation_id']}"}), out)
    out.seek(0)
    answers = []
    while size := out.read(4):
        length, = struct.unpack("=I", size)
        assert length < 1 << 20                      # the browser's limit for one message
        answers.append(json.loads(out.read(length)))
    by_id = {n: [a for a in answers if a["id_"] == n] for n in range(1, 8)}
    assert by_id[1][0]["saved"] and by_id[2][0]["chats"][0]["title"] == "Word counter script"
    assert by_id[3][0]["chats"] == []
    assert all("error" in by_id[n][0] for n in (4, 5, 6))
    text = "".join(a["piece"] for a in by_id[7])
    assert "é" * 400_000 in text and "The document is ready." in text
    assert [a["more"] for a in by_id[7]][-2:] == [True, False]


@pytest.mark.skipif(sys.platform == "win32", reason="writes the registry there")
def test_connect_lets_only_our_extension_start_continuum(home):
    chrome = browser_host._browsers()[0][1]
    chrome.mkdir(parents=True)
    found, folder = browser_host.register("/opt/bin/continuum", home / ".continuum")
    assert found == ["Chrome"]
    file = chrome / "NativeMessagingHosts" / "com.continuum.chats.json"
    data = json.loads(file.read_text())
    assert data["path"] == "/opt/bin/continuum"
    assert data["allowed_origins"] == [f"chrome-extension://{browser_host.EXTENSION_ID}/"]
    # the extension's identity follows from its public key
    import base64
    import hashlib

    manifest = json.loads((folder / "manifest.json").read_text())
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    assert "".join(chr(97 + int(c, 16)) for c in digest) == browser_host.EXTENSION_ID
    assert manifest["permissions"] == ["nativeMessaging"]
    browser_host.unregister(home / ".continuum")
    assert not file.exists() and not folder.exists()
