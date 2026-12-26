# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``continuum connect``: every app is wired at user level, reversibly, and one app's broken
file never stops or damages anything (D-056)."""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from continuum.coding import activity, connect, hooks, spool

CMD = "/opt/bin/continuum"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A person's home directory with every supported app in it."""
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME", "COPILOT_HOME", "GROK_HOME",
                "KIMI_CODE_HOME", "CLINE_DIR", "VIBE_HOME", "GROK_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path / "chome"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(connect, "_has", lambda *programs: False)
    for folder in (".claude", ".codex", ".cursor", ".gemini/antigravity",
                   ".config/opencode", ".codeium/windsurf", ".grok", ".kimi-code", ".qwen",
                   ".config/kilo", ".copilot", ".factory", ".config/crush", ".cline", ".vibe",
                   ".config/amp", ".kiro"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / ".gemini/settings.json").write_text("{}")
    connect.app_data("Code").mkdir(parents=True)
    connect.app_data("Claude").mkdir(parents=True)
    return tmp_path


def _files(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


def test_every_app_gets_the_server_and_running_it_again_changes_nothing(home):
    results = connect.run(CMD)
    assert {r["app"] for r in results} == {a.name for a in connect.apps()}
    assert all(r["ok"] for r in results), results
    for path in (".claude.json", ".cursor/mcp.json", ".gemini/settings.json",
                 ".gemini/config/mcp_config.json", ".codeium/windsurf/mcp_config.json",
                 ".kimi-code/mcp.json", ".qwen/settings.json", ".factory/mcp.json",
                 ".copilot/mcp-config.json", ".cline/data/settings/cline_mcp_settings.json",
                 ".kiro/settings/mcp.json", (".config/crush/crush.json", "mcp"),
                 (".config/amp/settings.json", "amp.mcpServers")):
        path, key = path if isinstance(path, tuple) else (path, "mcpServers")
        server = json.loads((home / path).read_text())[key]["continuum"]
        assert (server["command"], server["args"]) == (CMD, ["mcp"]), path
    codex = tomllib.loads((home / ".codex/config.toml").read_text())
    assert codex["mcp_servers"]["continuum"] == {"command": CMD, "args": ["mcp"]}
    assert f'COMMAND = "{CMD}"' in (home / ".config/opencode/plugins/continuum.js").read_text()
    assert tomllib.loads((home / ".grok/config.toml").read_text()) == codex
    vibe = tomllib.loads((home / ".vibe/config.toml").read_text())["mcp_servers"]
    assert [(v["name"], v["command"], v["args"]) for v in vibe] == [("continuum", [CMD], ["mcp"])]
    for app, events in (("grok", json.loads((home / ".grok/hooks/continuum.json").read_text())),
                        ("qwen", json.loads((home / ".qwen/settings.json").read_text())),
                        ("droid", json.loads((home / ".factory/settings.json").read_text()))):
        handler = events["hooks"]["PreToolUse"][0]["hooks"][0]
        assert handler["command"] == f"{CMD} hook {app} --user"
    kimi = tomllib.loads((home / ".kimi-code/config.toml").read_text())["hooks"]
    assert {"event": "Stop", "command": f"{CMD} hook kimi --user", "timeout": 15} in kimi
    crush = json.loads((home / ".config/crush/crush.json").read_text())["hooks"]
    assert crush["TurnEnd"][0]["command"] == f"{CMD} hook crush --user"
    kilo = (home / ".config/kilo/plugin/continuum.js").read_text()
    assert 'APP = "kilo"' in kilo and "__CONTINUUM" not in kilo
    plugin = home / ".claude/skills/continuum-model-change"
    assert json.loads((plugin / "hooks/hooks.json").read_text())["modules"] == ["./register.js"]
    assert f'COMMAND = "{CMD}"' in (plugin / "hooks/register.js").read_text()
    before = _files(home)
    connect.run(CMD)
    assert _files(home) == before


def test_disconnect_leaves_exactly_what_the_person_had(home):
    mine = {"model": "x", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "say continuum hook done"}]}]}}
    (home / ".claude/settings.json").write_text(json.dumps(mine))
    (home / ".codex/config.toml").write_text('model = "m"\n')
    (home / ".gemini/GEMINI.md").write_text("Be brief.\n")
    (home / ".cursor/mcp.json").write_text('{"mcpServers": {"other": {"command": "o"}}}')
    connect.run(CMD)
    assert len(json.loads((home / ".claude/settings.json").read_text())["hooks"]["Stop"]) == 2
    connect.run(None)
    assert json.loads((home / ".claude/settings.json").read_text()) == mine
    assert (home / ".codex/config.toml").read_text() == 'model = "m"\n'
    assert (home / ".gemini/GEMINI.md").read_text() == "Be brief.\n"
    assert json.loads((home / ".cursor/mcp.json").read_text()) == {
        "mcpServers": {"other": {"command": "o"}}}
    left = "".join(_files(home).values())
    assert CMD not in left and "coding_resume" not in left
    assert not (home / ".claude/skills").exists()


def test_a_moved_installation_replaces_its_old_path(home):
    connect.run("/old/continuum")
    connect.run(CMD)
    assert "/old/continuum" not in "".join(_files(home).values())


def test_a_server_the_person_customised_is_kept(home):
    own = {"mcpServers": {"continuum": {"command": "wrapper", "args": ["mcp"]}}}
    (home / ".cursor/mcp.json").write_text(json.dumps(own))
    connect.run(CMD)
    connect.run(None)
    assert json.loads((home / ".cursor/mcp.json").read_text()) == own


@pytest.mark.parametrize("text", ['{"a": 1, // comment\n}', "[]", '{"mcpServers": []}'])
def test_an_unreadable_file_is_reported_untouched_and_the_others_continue(home, text):
    (home / ".cursor/mcp.json").write_text(text)
    results = {r["app"]: r for r in connect.run(CMD)}
    assert not results["Cursor"]["ok"] and "not touched" in results["Cursor"]["note"]
    assert (home / ".cursor/mcp.json").read_text() == text
    assert all(r["ok"] for name, r in results.items() if name != "Cursor")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_settings_file_stays_a_symlink(home):
    real = home / "dotfiles.json"
    real.write_text("{}")
    (home / ".claude/settings.json").symlink_to(real)
    connect.run(CMD)
    assert (home / ".claude/settings.json").is_symlink() and "SessionStart" in real.read_text()


def test_only_installed_apps_are_touched(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(connect, "_has", lambda *programs: "codex" in programs)
    for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME", "COPILOT_HOME", "APPDATA",
                "GROK_HOME", "KIMI_CODE_HOME", "CLINE_DIR", "VIBE_HOME"):
        monkeypatch.delenv(var, raising=False)
    assert [r["app"] for r in connect.run(CMD)] == ["ChatGPT desktop app and Codex"]
    assert {p.name for p in tmp_path.iterdir()} == {".codex"}


def test_paths_with_spaces_are_quoted_and_still_recognised_as_ours():
    command = connect.hook_command("/Users/A B/continuum", "antigravity", "Stop")
    assert command == '"/Users/A B/continuum" hook antigravity --event Stop --user'
    assert connect._OURS.match(command)
    assert not connect._OURS.match("continuum hook claude-code")          # a repository's own


# ---- hooks installed twice --------------------------------------------------------------

def test_a_payload_reported_by_two_installations_is_kept_once(home):
    payload = {"hook_event_name": "UserPromptSubmit", "prompt": "yes"}
    assert not spool.already_reported(payload, "user")
    assert spool.already_reported(payload, "project")
    # the person says the same thing again: both hooks fire again, one is kept
    assert not spool.already_reported(payload, "user")
    assert spool.already_reported(payload, "project")


def test_one_installation_never_loses_a_real_repetition(home):
    payload = {"hook_event_name": "UserPromptSubmit", "prompt": "continue"}
    assert [spool.already_reported(payload, "user") for _ in range(3)] == [False] * 3


def test_cursor_running_claude_code_hooks_does_not_record_twice(home):
    payload = {"cursor_version": "3", "hook_event_name": "PreToolUse"}
    assert not hooks._imported_by_cursor("claude-code", payload)     # nobody else reports it
    connect.run(CMD)
    assert hooks._imported_by_cursor("claude-code", payload)
    assert not hooks._imported_by_cursor("claude-code", {"hook_event_name": "PreToolUse"})


def test_grok_running_the_hooks_of_other_apps_records_once_and_as_grok(home, monkeypatch):
    assert hooks._running_in_grok("claude-code") == "claude-code"
    monkeypatch.setenv("GROK_SESSION_ID", "s")
    assert hooks._running_in_grok("claude-code") == "grok"             # nobody else reports it
    connect.run(CMD)
    assert hooks._running_in_grok("cursor") is None
    assert hooks._running_in_grok("grok") == "grok"


@pytest.mark.parametrize(("app", "payload", "late"), [
    ("grok", {}, True), ("crush", {}, True), ("copilot", {}, True), ("kimi", {}, False),
    ("copilot", {"transcript_path": "/x.json"}, False), ("claude-code", {}, False)])
def test_the_brief_comes_with_the_first_tool_call_where_the_start_is_ignored(
        home, monkeypatch, app, payload, late):
    assert hooks._late(app, payload) is late
    monkeypatch.setattr(hooks, "_with_sdk", lambda work: "THE BRIEF")
    first = hooks._late_brief(app, {"session_id": "c"})
    assert json.loads(first)["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse", "additionalContext": "THE BRIEF"}
    assert hooks._late_brief(app, {"session_id": "c"}) == ""           # once in a chat
    assert hooks._late_brief(app, {"session_id": "d", "agent_id": "helper"}) == ""


@pytest.mark.parametrize("app", ["grok", "kimi", "qwen", "droid", "crush"])
def test_the_compatible_apps_get_json(app):
    assert hooks.family(app) == "compatible"
    out = json.loads(hooks.context_output(app, "B"))["hookSpecificOutput"]
    assert out == {"hookEventName": "SessionStart", "additionalContext": "B"}
    denied = json.loads(hooks.deny_output(app, "no"))["hookSpecificOutput"]
    assert denied["permissionDecision"] == "deny"


# ---- the newly supported apps -----------------------------------------------------------

def test_antigravity_calls_are_understood_and_matched_to_their_results():
    raw = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git push origin main"}},
           "stepIdx": 19, "conversationId": "c", "workspacePaths": ["/w"]}
    start = activity.from_hook("antigravity", activity.from_antigravity(raw, "PreToolUse"))
    end = activity.from_hook("antigravity", activity.from_antigravity(
        {k: v for k, v in raw.items() if k != "toolCall"}, "PostToolUse"))
    assert (start["phase"], start["kind"], start["effect"]) == ("start", "shell", "external")
    assert end["phase"] == "finish" and end["call_key"] == start["call_key"]
    assert json.loads(hooks.deny_output("antigravity", "why")) == {
        "decision": "deny", "reason": "why"}


@pytest.mark.parametrize("tool", ["mcp_continuum_coding_note", "MCP:coding_checkpoint",
                                  "mcp__continuum__coding_complete_task"])
def test_continuums_own_journal_tools_are_never_blocked_as_external(tool):
    assert activity.classify(tool)["effect"] == "read"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_opencode_plugin_reports_the_chat_injects_the_brief_and_refuses(tmp_path):
    """The real plugin against a stand-in for the ``continuum`` program."""
    log = tmp_path / "log.jsonl"
    fake = tmp_path / ("continuum.cmd" if os.name == "nt" else "continuum")
    body = tmp_path / "fake.py"
    body.write_text(f"""import json, sys
p = json.load(sys.stdin)
open({str(log)!r}, "a").write(json.dumps(p) + "\\n")
if p["hook_event_name"] == "SessionStart": print("THE BRIEF")
if p["hook_event_name"] == "UserPromptSubmit": print("THE REMINDER")
if p.get("tool_input", {{}}).get("command") == "npm publish":
    sys.stderr.write("refused"); sys.exit(2)
""")
    if os.name == "nt":
        pytest.skip("Node cannot spawn a .cmd stand-in; the real program is an .exe")
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}"\n')
    fake.chmod(0o755)
    source = (Path(connect.__file__).with_name("opencode_plugin.js")).read_text()
    (tmp_path / "plugin.mjs").write_text(
        source.replace('"__CONTINUUM_COMMAND__"', json.dumps(str(fake)))
        .replace("__CONTINUUM_APP__", "opencode"))
    (tmp_path / "drive.mjs").write_text("""
import { Continuum } from "./plugin.mjs"
const client = { session: { get: async ({ path }) =>
  ({ data: { parentID: path.id === "child" ? "main" : undefined } }) } }
const h = await Continuum({ client, directory: "/w" })
const config = { mcp: { git_hub: {} } }
await h.config(config)
const text = (t) => ({ parts: [{ type: "text", text: t }] })
await h["chat.message"]({ sessionID: "main" }, text("do it"))
await h["chat.message"]({ sessionID: "child" }, text("written by an agent"))
const sys = { system: [] }
await h["experimental.chat.system.transform"]({ sessionID: "main" }, sys)
await h["tool.execute.before"]({ tool: "git_hub_create_issue", sessionID: "child", callID: "1" },
  { args: {} })
let refused = ""
try { await h["tool.execute.before"]({ tool: "bash", sessionID: "main", callID: "2" },
  { args: { command: "npm publish" } }) } catch (e) { refused = e.message }
await h.event({ event: { type: "message.updated",
  properties: { info: { id: "m", role: "assistant" } } } })
await h.event({ event: { type: "message.part.updated", properties: { part: {
  id: "p", type: "text", text: "done", messageID: "m", sessionID: "main" } } } })
await h.event({ event: { type: "session.idle", properties: { sessionID: "main" } } })
console.log(JSON.stringify({ system: sys.system, refused, server: config.mcp.continuum }))
""")
    out = subprocess.run(["node", str(tmp_path / "drive.mjs")], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    assert "THE REMINDER" in seen["system"][1]
    assert "THE BRIEF" in seen["system"][0] and seen["refused"] == "refused"
    assert seen["server"]["command"] == [str(fake), "mcp"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [c["hook_event_name"] for c in calls] == [
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PreToolUse", "Stop"]
    assert calls[1]["prompt"] == "do it"
    # a subagent's call belongs to the parent chat, under its own id
    assert (calls[2]["tool_name"], calls[2]["session_id"], calls[2]["agent_id"]) == (
        "mcp__git_hub__create_issue", "main", "child")
    assert calls[4]["last_assistant_message"] == "done"
