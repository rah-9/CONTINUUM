# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""A new model inside a chat gets the chat's state, not its whole history (D-060)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from continuum.chats import carry
from continuum.chats.condense import condense, tasks, used
from continuum.chats.model import Item
from continuum.chats.render import _steps
from continuum.coding import connect, transcript

NODE = pytest.mark.skipif(shutil.which("node") is None or os.name == "nt",
                          reason="needs Node.js and a shell")


def _tool(name, output="ok", **args):
    return Item("tool", name=name, input=args, output=output)


def _short(items, room):
    return condense(items, "Assistant", room, lambda i, keep: list(_steps(i, "Assistant", keep)))


def _work(turns):
    items = [Item("user", "GOAL: build the shop. Never use tabs.")]
    for n in range(turns):
        items += [Item("user", f"wish {n}: " + "detail " * 60),
                  Item("assistant", f"I will look at part {n}"),
                  _tool("Read", "line\n" * 2000, file_path=f"src/{n}.py"),
                  _tool("Edit", file_path=f"src/{n}.py", old_string="a", new_string="b"),
                  _tool("Bash", "Exit code 1\nfailed" if n % 7 == 0 else "passed",
                        command=f"cd /w && pytest part{n}"),
                  Item("assistant", f"Part {n} is done. " + "Because. " * 80)]
    return items


def test_every_word_of_the_person_is_kept_before_anything_else():
    items = _work(60)
    text, note = _short(items, 60_000)
    assert len(text) <= 60_000 and "condensed" in note
    assert all(i.text in text for i in items if i.kind == "user")
    assert text.startswith("## Earlier") and "Never use tabs." in text[:200]
    assert "Changed: src/3.py" in text
    more, _ = _short(items, 100_000)
    assert "`pytest part3`" in more and "`pytest part7` (failed)" in more
    # the newest step is there completely
    assert items[-1].text in text and "**Tool Bash** command: cd /w && pytest part59" in text
    assert _short(items, 60_000)[0] == text                   # the same chat, the same text


@pytest.mark.parametrize("room", [2_000, 9_000, 40_000, 150_000])
def test_the_limit_holds_for_every_kind_of_chat(room):
    for items in (_work(80), [Item("user", "x " * 90_000)], [Item("assistant", "y " * 90_000)],
                  [Item("user", "go"), *[_tool("Bash", "z" * 9_000, command="c " * 3_000)
                                         for _ in range(50)]],
                  [Item("user", f"{n} " * 400) for n in range(900)]):
        assert len(_short(items, room)[0]) <= room


def test_a_long_piece_of_work_on_one_message_is_condensed_too():
    items = [Item("user", "Do it all"), *_work(50)[1:]]
    items = [i for i in items if i.kind != "user" or i.text == "Do it all"]
    text, _ = _short(items, 20_000)
    assert "Do it all" in text and "- I will look at part" in text and "## Files changed" in text


def test_the_task_list_as_it_stands():
    todo = [{"content": "one", "status": "completed"}, {"content": "two", "status": "pending"}]
    assert tasks([_tool("TodoWrite", todos=todo)]) == "- [completed] one\n- [pending] two"
    made = [_tool("TaskCreate", f"Task #{n} created successfully: t{n}", subject=f"t{n}")
            for n in (1, 2, 3)]
    changed = [_tool("TaskUpdate", taskId="1", status="completed"),
               _tool("TaskUpdate", taskId="3", status="deleted")]
    assert tasks(made + changed) == "- [completed] t1\n- [pending] t2"
    assert tasks([*made[:1], changed[0]]) == ""                # nothing left to do


def test_skills_connectors_and_sub_agents_are_named():
    text = used([_tool("Skill", skill="pdf"), _tool("shell", command="cat ~/.codex/x/SKILL.md"),
                 _tool("mcp__github__get_issue"), _tool("mcp__continuum__coding_note"),
                 Item("tool", name="Task", items=[_tool("mcp__linear__list")])])
    assert "pdf, x" in text and "github, linear" in text and "Sub-agents used: 1" in text
    assert "continuum," not in text
    assert used([_tool("Read", file_path="a")]) == ""


def _claude_chat(path, models):
    rows = []
    for n, model in enumerate(models):
        rows += [{"type": "user", "uuid": f"u{n}", "message": {"role": "user",
                  "content": f"wish {n} sk-ant-api03-{'a' * 40}"}},
                 {"type": "assistant", "uuid": f"a{n}", "message": {
                     "role": "assistant", "model": model,
                     "content": [{"type": "text", "text": f"answer {n} " + "word " * 9_000}]}}]
    path.write_text("\n".join(json.dumps(r) for r in rows))
    return path


def test_the_command_gives_the_state_only_when_another_model_answers(tmp_path, capsys):
    def run(*args):
        assert carry.main(list(args)) == 0
        return capsys.readouterr().out

    file = _claude_chat(tmp_path / "c1.jsonl", ["claude-opus-5-5"] * 6)
    text = run("claude-code", "c1", str(file))
    assert text.startswith("[Continuum: the model of this chat was changed]")
    assert len(text) <= carry.LIMIT and all(f"wish {n}" in text for n in range(6))
    assert 'chat="claude-code:c1"' in text and "sk-ant-api03-aaaa" not in text
    # opened again with the same model, whatever its name looks like: nothing to do
    assert run("claude-code", "c1", str(file), "claude-opus-5-5[1m]") == ""
    assert run("claude-code", "c1", str(file), "claude-opus-5-6") == text
    # the newest answers count, also when one alone is longer than what is read first
    mixed = _claude_chat(tmp_path / "c4.jsonl", ["old", "old", "new", "new"])
    mixed.write_text(mixed.read_text().replace("answer 3 ", "answer 3 " + "long " * 80_000))
    assert run("claude-code", "c4", str(mixed), "new") == ""
    assert run("claude-code", "c4", str(mixed), "old") != ""
    short = _claude_chat(tmp_path / "c2.jsonl", ["m"])
    assert run("claude-code", "c2", str(short)) == ""
    assert carry.main(["claude-code", "c3", str(tmp_path / "gone.jsonl")]) == 0
    assert carry.main(["claude-code"]) == 2


def test_the_state_is_never_taken_for_the_persons_words():
    assert transcript.clean_user_text(carry.INTRO + "\n\nmore") == ""


@NODE
def test_the_claude_code_plugin(tmp_path):
    """The real plugin code against a stand-in for Claude Code's interface."""
    connect._claude_plugin(tmp_path, "/bin/continuum")
    code = tmp_path / "skills/continuum-model-change/hooks/register.js"
    shutil.copy(code, tmp_path / "register.mjs")
    (tmp_path / "drive.mjs").write_text("""
import { register } from "./register.mjs"
const hooks = {}, log = []
let stdout = "STATE", busy = 0, last = "same"
const $ = {
  session: { info: async () => ({ transcriptPath: "/p/chat1.jsonl",
               state: { status: busy-- > 0 ? "busy" : "idle" } }), model: async () => last },
  process: { run: async (argv) => { log.push(argv)
               return { exitCode: 0, stdout: argv[5] === "same" ? "" : stdout } } },
  command: { run: async (c) => { log.push(c)
               log.push(await hooks["session.compact"]($, { instructions: c.args },
                                                       async () => "theirs")) } },
  clock: { after: (ms, f) => { log.push(ms); pending.push(f()) } } }
const pending = []
register((name, hook) => { hooks[name] = hook; return { catch() {} } })
const settle = async () => { while (pending.length) await pending.shift() }
const change = async (more) => { await hooks["classic.PostModelSwitch"]($, { from_model: "a",
  to_model: "b", source: "picker", context_tokens: 90000, ...more }, async () => "n")
  await settle()
  return log.splice(0) }
const next = async () => ({})
console.log(JSON.stringify({
  allowed: await hooks["classic.PreModelSwitch"]($, { context_tokens: 90000 }, next),
  short: await hooks["classic.PreModelSwitch"]($, { context_tokens: 900 }, next),
  denied: await hooks["classic.PreModelSwitch"]($, { context_tokens: 90000 },
                                                async () => ({ permissionDecision: "deny" })),
  changed: await change({}), same: await change({ to_model: "a" }),
  little: await change({ context_tokens: 900 }), automatic: await change({ source: "auto" }),
  during: (busy = 1, await change({})), none: (stdout = "", await change({})),
  theirs: await hooks["session.compact"]($, { instructions: "keep x" }, async () => "theirs"),
  reopened: (stdout = "STATE", last = "new", await hooks["session.start"]($, {}, next),
             await settle(), log.splice(0)),
  reopenedSame: (last = "same", await hooks["session.start"]($, {}, next), await settle(),
                 log.splice(0)) }))
""")
    out = subprocess.run(["node", str(tmp_path / "drive.mjs")], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    call = ["/bin/continuum", "carry", "claude-code", "chat1", "/p/chat1.jsonl"]
    compact = {"command": "compact", "args": "Continuum: model changed"}
    state = {"messages": [{"role": "user", "text": "STATE", "toolUses": []}]}
    assert seen["allowed"] == {"permissionDecision": "allow"} and seen["short"] == {}
    assert seen["denied"] == {"permissionDecision": "deny"}
    assert seen["changed"] == [1, call, compact, state]
    assert seen["same"] == seen["little"] == seen["automatic"] == []
    assert seen["during"] == [1, 500, call, compact, state]         # waits for the answer to end
    assert seen["none"] == [1, call]                                # Claude Code goes on as usual
    assert seen["theirs"] == "theirs"                               # a person's own /compact
    assert seen["reopened"] == [[*call, "new"], 1, compact, state]
    assert seen["reopenedSame"] == [[*call, "same"]]


@NODE
def test_opencode_and_kilo_replace_the_history_before_the_change(tmp_path):
    log = tmp_path / "log"
    fake = tmp_path / "continuum"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nprintf STATE\n')
    fake.chmod(0o755)
    (tmp_path / "plugin.mjs").write_text(
        connect._program("opencode_plugin.js", str(fake), "kilo"))
    (tmp_path / "drive.mjs").write_text("""
import { Continuum } from "./plugin.mjs"
const h = await Continuum({ client: {}, directory: "/w" })
const user = (id, modelID) => ({ info: { id, role: "user", sessionID: "s",
  model: { providerID: "p", modelID } }, parts: [{ type: "text", text: "ask " + id }] })
const reply = (modelID, size = 90000, more = {}) => ({ info: { role: "assistant", modelID,
  providerID: "p", ...more }, parts: [{ type: "text", text: "x".repeat(size) }] })
const send = async (...messages) => { const o = { messages }
  await h["experimental.chat.messages.transform"]({}, o)
  return o.messages.map((m) => m.parts.map((p) => p.text.slice(0, 9)).join("|")) }
const old = [user("1", "a"), reply("a"), user("2", "a"), reply("a")]
console.log(JSON.stringify({
  same: (await send(...old, user("3", "a"))).length,
  first: await send(...old, user("3", "b")),
  later: await send(...old, user("3", "b"), reply("b", 9), user("4", "b")),
  short: (await send(user("1", "a"), reply("a", 50), user("2", "b"))).length,
  summary: (await send(user("1", "b"), reply("a", 200000, { summary: true }),
                       user("2", "b"))).length,
  fresh: (await send(user("1", "b"))).length }))
""")
    out = subprocess.run(["node", str(tmp_path / "drive.mjs")], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    seen = json.loads(out.stdout)
    assert seen == {"same": 5, "first": ["STATE|ask 3"], "later": ["STATE|ask 3", "x" * 9, "ask 4"],
                    "short": 3, "summary": 3, "fresh": 1}
    # asked once: the text stays the same, so the new model can cache it
    assert log.read_text() == "carry kilo s --before 3\n"


def test_the_command_starts_without_the_database(tmp_path):
    code = ("import sys; from continuum.interfaces.entry import main; "
            "main(['carry', 'claude-code', 'none']); "
            "print([m for m in ('psycopg', 'numpy') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)})
    assert out.stdout.strip() == "[]", out.stderr
    assert Path(carry.__file__).exists()
