# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Chats of more coding agents (D-061), skills from every app (D-062). The records have the
form that the real programs wrote (docs/CODING-AGENTS.md says which versions)."""

import json
import sqlite3

import pytest

from continuum.chats import local
from continuum.chats.library import Library, app_of
from continuum.coding import activity, hooks, skills

ASK, DONE = "Remember PURPLE", "All done"


@pytest.fixture
def home(tmp_path, monkeypatch):
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "GROK_HOME",
                "KIMI_CODE_HOME", "COPILOT_HOME", "CLINE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    return tmp_path


def _write(path, *records, whole=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records[0]) if whole else "\n".join(map(json.dumps, records)))


def _grok(home):
    folder = home / ".grok/sessions/%2Fw/g1"

    def update(kind, **more):
        return {"timestamp": 1798289696, "params": {"update": {"sessionUpdate": kind, **more}}}

    def text(value):
        return {"content": {"type": "text", "text": value}}

    _write(folder / "summary.json", {"info": {"cwd": "/w/shop"}, "generated_title": "A title",
                                     "updated_at": "2026-12-26T12:00:00Z"}, whole=True)
    _write(folder / "updates.jsonl", update("hook_execution"),
           update("user_message_chunk", **text("Remember ")),
           update("user_message_chunk", **text("PURPLE")),
           update("tool_call", toolCallId="c", rawInput={"command": "ls"},
                  _meta={"x.ai/tool": {"name": "run_terminal_command"}}),
           update("tool_call_update", toolCallId="c", rawInput={"variant": "Bash"}, **{
               "content": [{"type": "content", "content": {"type": "text", "text": "intent"}}]}),
           update("tool_call_update", toolCallId="c", status="completed",
                  rawOutput={"output_for_prompt": "a.py"}),
           update("agent_message_chunk", **text("All ")),
           update("agent_message_chunk", **text("done")))


def _kimi(home):
    def message(text, kind="user", **more):
        return {"type": "context.append_message", "time": 1798289699394, "message": {
            "role": "user", "origin": {"kind": kind}, "content": [
                {"type": "text", "text": "<hook_result>x</hook_result>"},
                {"type": "text", "text": text, **more}]}}

    def event(**more):
        return {"type": "context.append_loop_event", "time": 1798289699400, "event": more}

    folder = home / ".kimi-code/sessions/wd_shop/session_1"
    _write(folder / "state.json", {"cwd": "/w/shop", "updatedAt": 1798289699871}, whole=True)
    _write(folder / "agents/main/wire.jsonl", {"type": "turn.prompt", "input": []},
           message(ASK), message("a date", "injection"),
           event(type="tool.call", toolCallId="c", name="Bash", args={"command": "ls"}),
           event(type="tool.result", toolCallId="c", result={"output": "a.py"}),
           event(type="content.part", part={"type": "text", "text": DONE}))
    _write(folder / "agents/helper/wire.jsonl", message("Count"),
           event(type="content.part", part={"type": "text", "text": "I counted 4"}))


def _qwen(home):
    def row(kind, *parts, **more):
        return {"type": kind, "timestamp": "2026-12-26T12:54:58Z", "cwd": "/w/shop",
                "message": {"role": "x", "parts": list(parts)}, **more}

    chats = home / ".qwen/projects/-w-shop/chats"
    _write(chats / "q1.jsonl", row("user", {"text": ASK}, {"text": "<qwen:user-context>x"}),
           row("system", {"text": "permissions"}),
           row("assistant", {"text": "thinking", "thought": True},
               {"functionCall": {"id": "c", "name": "run_shell_command",
                                 "args": {"command": "ls"}}}),
           row("tool_result", {"functionResponse": {"id": "c", "response": {"output": "a.py"}}}),
           row("assistant", {"text": DONE}))
    _write(chats / "q1.title.json", {"displayName": "A title"}, whole=True)
    _write(chats / "q1.telemetry.json", {}, whole=True)


def _copilot(home):
    folder = home / ".copilot/session-state/p1"
    _write(folder / "events.jsonl", {"type": "session.start", "data": {}},
           {"type": "user.message", "data": {"content": ASK, "transformedContent": "more"}},
           {"type": "assistant.message", "data": {"content": "", "toolRequests": [
               {"toolCallId": "c", "name": "bash", "arguments": {"command": "ls"}}]}},
           {"type": "tool.execution_complete", "data": {"toolCallId": "c",
                                                        "result": {"content": "a.py"}}},
           {"type": "assistant.message", "data": {"content": DONE}})
    (folder / "workspace.yaml").write_text("name: A title\ncwd: /w/shop\n")


def _call(name="Execute"):
    return ({"role": "assistant", "content": [
                {"type": "tool_use", "id": "c", "name": name, "input": {"command": "ls"}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "c", "content": "a.py"}]},
            {"role": "assistant", "content": [{"type": "text", "text": DONE}]})


def _droid(home):
    def row(message):
        return {"type": "message", "timestamp": "2026-12-26T12:54:58Z", "message": message}

    _write(home / ".factory/sessions/-w-shop/d1.jsonl",
           {"type": "session_start", "id": "d1", "title": "A title", "cwd": "/w/shop"},
           row({"role": "user", "visibility": "llm_only", "content": "from a hook"}),
           row({"role": "user", "content": [{"type": "text", "text": ASK}]}),
           *map(row, _call()))


def _cline(home):
    folder = home / ".cline/data/sessions/l1"
    _write(folder / "l1.json", {"cwd": "/w/shop", "metadata": {"title": "A title"}}, whole=True)
    _write(folder / "l1.messages.json", {"messages": [
        {"role": "user", "ts": 1798290510519, "content": [
            {"type": "text", "text": f'<user_input mode="yolo">{ASK}</user_input>'}]},
        {"role": "user", "content": [{"type": "text", "text": "[SYSTEM] go on"}]},
        *_call("run_commands")]}, whole=True)


def _crush(home):
    _write(home / ".local/share/crush/projects.json", {"projects": [
        {"path": "/w/shop", "data_dir": str(home / "shop/.crush")}]}, whole=True)
    (home / "shop/.crush").mkdir(parents=True)
    with sqlite3.connect(home / "shop/.crush/crush.db") as db:
        db.execute("CREATE TABLE sessions (id, parent_session_id, title, created_at, updated_at)")
        db.execute("CREATE TABLE messages (session_id, role, parts, created_at, "
                   "is_summary_message)")
        db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?)", [
            ("r1", None, "A title", 1, 1798290369), ("r2", "r1", "helper", 2, 2)])
        part = [("user", [{"type": "text", "data": {"text": ASK}}]),
                ("assistant", [{"type": "tool_call", "data": {
                    "id": "c", "name": "bash", "input": '{"command": "ls"}'}}]),
                ("tool", [{"type": "tool_result", "data": {"tool_call_id": "c",
                                                           "content": "a.py"}}]),
                ("assistant", [{"type": "text", "data": {"text": DONE}}])]
        db.executemany("INSERT INTO messages VALUES (?,?,?,?,0)", [
            ("r1", role, json.dumps(parts), n) for n, (role, parts) in enumerate(part)])
        db.execute("INSERT INTO messages VALUES ('r2','assistant',?,9,0)", (
            json.dumps([{"type": "text", "data": {"text": "I counted 4"}}]),))
    db.close()


def _kilo(home):
    (home / ".local/share/kilo").mkdir(parents=True)
    with sqlite3.connect(home / ".local/share/kilo/kilo.db") as db:
        db.execute("CREATE TABLE session (id, parent_id, title, directory, time_updated)")
        db.execute("CREATE TABLE message (id, session_id, data, time_created)")
        db.execute("CREATE TABLE part (id, message_id, data, time_created)")
        db.execute("INSERT INTO session VALUES ('k1', NULL, 'A title', '/w/shop', 1798290369000)")
        for n, (role, part) in enumerate((
                ("user", {"type": "text", "text": ASK}),
                ("assistant", {"type": "tool", "tool": "bash", "state": {
                    "input": {"command": "ls"}, "output": "a.py"}}),
                ("assistant", {"type": "text", "text": DONE}))):
            db.execute("INSERT INTO message VALUES (?, 'k1', ?, ?)", (
                f"msg_{n}", json.dumps({"role": role}), n))
            db.execute("INSERT INTO part VALUES (?, ?, ?, ?)", (
                f"prt_{n}", f"msg_{n}", json.dumps(part), n))
    db.close()


APPS = {"grok": _grok, "kimi": _kimi, "qwen": _qwen, "copilot": _copilot, "droid": _droid,
        "cline": _cline, "crush": _crush, "kilo": _kilo}


@pytest.mark.parametrize("app", APPS)
def test_a_chat_of_each_agent_is_complete(home, app):
    APPS[app](home)
    [head] = local.heads()
    assert (head.app, head.place) == (app, "shop")
    assert head.title == (ASK if app == "kimi" else "A title")
    items = local.load(head).items
    assert [(i.kind, i.text) for i in items if i.kind in ("user", "assistant")] == [
        ("user", ASK), ("assistant", DONE)]
    [tool] = [i for i in items if i.kind == "tool"]
    assert (tool.input, tool.output) == ({"command": "ls"}, "a.py")
    assert activity.classify(tool.name, tool.input)["kind"] == "shell"
    if app in ("kimi", "crush"):
        assert [i.items[-1].text for i in items if i.kind == "agent"] == ["I counted 4"]
    text = Library(home / ".continuum").text(head.key, 9000).text
    assert ASK in text and DONE in text and "a.py" in text
    assert app_of(f"{app} something") == app
    if app in hooks.OWN_READERS:                 # what a missed hook did not report
        history, _ = hooks._read({"hook_event_name": "Stop"}, app, head.id)
        assert [(m.role, m.text) for m in history] == [("user", ASK), ("agent", DONE)]


def test_another_version_of_an_app_never_breaks_the_list(home):
    _kimi(home)
    _write(home / ".grok/sessions/x/y/summary.json", ["?"], whole=True)
    _write(home / ".cline/data/sessions/z/z.messages.json", 5, whole=True)
    _write(home / ".factory/sessions/x/y.jsonl", {"type": "message", "message": 3})
    (home / ".local/share/crush").mkdir(parents=True)
    (home / ".local/share/crush/projects.json").write_text('{"projects": [{"data_dir": 1}]}')
    assert [h.app for h in local.heads()] == ["kimi"]


@pytest.mark.parametrize(("tool", "given", "kind", "effect"), [
    ("run_terminal_command", {"command": "git push"}, "shell", "external"),
    ("run_commands", {"commands": ["ls", "npm publish"]}, "shell", "external"),
    ("run_commands", {"commands": [{"command": "ls"}]}, "shell", "write"),
    ("Execute", {"command": "ls"}, "shell", "write"),
    ("spawn_subagent", {}, "subagent", "delegate"), ("Create", {}, "builtin", "write"),
    ("todo_write", {}, "builtin", "read"), ("github__create_issue", {}, "mcp", "external"),
    ("github___get_issue", {}, "mcp", "read"), ("mcp_github_get_issue", {}, "mcp", "read"),
    ("continuum__coding_note", {}, "mcp", "read"), ("continuum-use_skill", {}, "mcp", "read"),
    ("continuum___coding_close", {}, "mcp", "read"),
    ("continuum_deploy", {}, "builtin", "external")])
def test_the_tools_of_each_agent_are_understood(tool, given, kind, effect):
    found = activity.classify(tool, given)
    assert (found["kind"], found["effect"]) == (kind, effect)


def test_results_and_wrapped_tools_in_each_agents_own_fields():
    def finish(**more):
        return activity.from_hook("x", {"hook_event_name": "PostToolUse", "session_id": "s",
                                        "tool_name": "Bash", "tool_input": {"command": "ls"},
                                        **more})

    assert finish(tool_output="a.py", tool_call_id="c")["output"] == "a.py"
    assert finish(tool_result={"text_result_for_llm": "a.py"})["output"] == "a.py"
    grok = finish(tool_response={"output": [], "output_for_prompt": "exit: 1", "exit_code": 1})
    assert (grok["output"], grok["status"]) == ("exit: 1", "error")
    inner = finish(tool_name="use_tool", tool_input={
        "tool_name": "github__create_issue", "tool_input": {"title": "t"}})
    assert (inner["tool"], inner["effect"], inner["input"]) == (
        "github__create_issue", "external", {"title": "t"})


def _skill(folder, name, body="Do it well."):
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: For {name}\n---\n{body}\n")


def test_a_skill_from_any_app_can_be_used_in_every_app(home, tmp_path):
    _skill(home / ".claude/skills/pdf", "pdf")
    (home / ".claude/skills/pdf/fill.py").write_text("print()")
    _skill(home / ".cursor/skills/pdf", "pdf", "An older copy")
    _skill(home / ".codex/skills/deploy", "deploy")
    _skill(home / ".claude/plugins/cache/market/tools/1.0/skills/chart", "chart")
    _skill(tmp_path / "project/.agents/skills/deploy", "deploy", "This project's way")
    found = skills.use()["skills"]
    assert {(s["name"], s["installed_in"]) for s in found} == {
        ("pdf", "Claude Code"), ("deploy", "Codex"), ("chart", "Claude Code plugin")}
    pdf = skills.use("PDF")
    assert "Do it well." in pdf["instructions"] and pdf["files"] == ["fill.py"]
    assert skills.use("tools:chart")["name"] == "chart"         # as Claude Code names it
    assert "This project's way" in skills.use("deploy", str(tmp_path / "project"))["instructions"]
    assert skills.use("nope")["error"] == "not_found"


def test_a_broken_skill_file_never_hides_the_others(home):
    _skill(home / ".claude/skills/good", "good")
    (home / ".claude/skills/bad").mkdir()
    (home / ".claude/skills/bad/SKILL.md").write_bytes(b"---\n: [\n---\n\xff")
    assert {s["name"] for s in skills.use()["skills"]} == {"good", "bad"}
