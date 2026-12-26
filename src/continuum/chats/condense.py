# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The state of a long chat in a small space, made without a model (D-060).

Used when a chat does not fit the next app, and when the model is changed inside a chat, so
the new model need not read the whole history. What is kept, in this order:

1. the person's own words, from the first message on (requirements are given over many turns);
2. the newest steps completely, up to half of the space;
3. for everything older: what was done (files changed, commands with their outcome, searches,
   sub-agents), what the assistant concluded, and the task list as it stands.

It is always made from the complete chat, never from an earlier summary, so changing the model
ten times loses no more than changing it once. The same chat always gives the same text.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

from continuum.chats.model import Item
from continuum.coding import activity

NEWEST_SHARES = (0.5, 0.25, 0.12)        # the smaller ones before the person's words are cut
# how many characters of (the person's message, the final answer, each remark in between) and
# how many commands per turn. The first level that fits is used, then the newest turns get
# more; the person's own words are the last thing to be shortened.
Steps = Callable[[list[Item], int], list[str]]
LEVELS = ((8000, 3000, 400, 15), (8000, 1500, 240, 8), (8000, 800, 120, 5), (8000, 400, 0, 3),
          (6000, 200, 0, 0), (3000, 200, 0, 0), (1200, 120, 0, 0), (400, 80, 0, 0))
WORDS_KEPT = 6                           # up to this level, ordinary messages are whole
_CD = re.compile(r"^\s*cd\s+\S+\s*(?:&&|;|\n)\s*")
_PATCH = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)
_FAILED = re.compile(r"\s*(?:<tool_use_error>|Error\b|error:|Traceback|fatal:)")
_SKILL_FILE = re.compile(r"([\w.-]+)[/\\]SKILL\.md\b")
_CREATED = re.compile(r"[Tt]ask #(\S+) created")
_PATH_KEYS = ("file_path", "filePath", "path", "TargetFile", "notebook_path", "filename")
_ASK_KEYS = ("query", "pattern", "url", "description", "prompt", "skill")
_LISTS = ("todos", "plan", "items", "tasks", "todoList")


def shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = max(limit * 2 // 3, 1)
    return f"{text[:head].rstrip()} […] {text[len(text) - (limit - head):].lstrip()}"


def _line(text: str) -> str:
    return " ".join(text.split())


def _args(item: Item) -> dict[str, Any]:
    return item.input if isinstance(item.input, dict) else {}


def _command(item: Item) -> str | None:
    if item.kind != "tool" or item.name.strip().lower() not in activity.SHELL_TOOLS:
        return None
    return activity.command_of(item.input)


def files_of(item: Item) -> list[str]:
    """The files a call that edits works on."""
    if item.kind != "tool" or item.name.strip().lower() not in activity.WRITE_TOOLS:
        return []
    args = _args(item)
    named = next((args[k] for k in _PATH_KEYS if isinstance(args.get(k), str)), None)
    if named:
        return [named]
    body = item.input if isinstance(item.input, str) else "\n".join(
        v for v in args.values() if isinstance(v, str))
    return _PATCH.findall(body)


def failed(item: Item) -> bool:
    return bool(activity.exit_code_of(item.output)) or bool(_FAILED.match(item.output[:200]))


def did(items: list[Item], commands: int) -> str:
    """What a stretch of work consisted of, in a few lines."""
    edited: Counter[str] = Counter()
    others: Counter[str] = Counter()
    ran, asked, agents = [], [], []
    for item in items:
        name = item.name.strip().lower()
        args = _args(item)
        command, paths = _command(item), files_of(item)
        if item.kind == "agent" or item.items or name in activity.DELEGATE_TOOLS:
            what = item.text or next((str(args[k]) for k in ("description", "prompt", "task")
                                      if args.get(k)), item.name)
            answer = item.output or next((i.text for i in reversed(item.items)
                                          if i.kind == "assistant"), "")
            agents.append(shorten(_line(what), 100)
                          + (f" → {shorten(_line(answer), 300)}" if answer else ""))
        elif command:
            line = _line(_CD.sub("", command))
            ran.append(f"`{line[:100]}{'…' if len(line) > 100 else ''}`"
                       f"{' (failed)' if failed(item) else ''}")
        elif paths:
            edited.update(paths)
        else:
            ask = next((str(args[k]) for k in _ASK_KEYS if args.get(k)), "")
            if ask and ("search" in name or "fetch" in name or name == "skill"):
                asked.append(f"{item.name}: {shorten(_line(ask), 80)}")
            else:
                others[item.name or "tool"] += 1
    lines = []
    if edited:
        lines.append("Changed: " + ", ".join(
            f + (f" x{n}" if n > 1 else "") for f, n in edited.most_common(4 + 2 * commands))
            + (f" and {len(edited) - 4 - 2 * commands} more"
               if len(edited) > 4 + 2 * commands else ""))
    if ran and commands:
        more = len(ran) - commands
        lines.append(f"Ran{f' (the last {commands} of {len(ran)})' if more > 0 else ''}: "
                     + "; ".join(ran[-commands:]))
    elif ran:
        lines.append(f"Ran {len(ran)} command{'s' if len(ran) > 1 else ''}")
    if asked and commands:
        lines.append("Used: " + "; ".join(asked[-commands:]))
    if agents:
        lines.append("Sub-agents: " + "; ".join(agents[-max(commands, 2):]))
    if others and commands > 3:
        lines.append("Also: " + ", ".join(f"{k} x{n}" for k, n in others.most_common(8)))
    return "\n".join(lines)


def used(items: list[Item]) -> str:
    """The skills, connectors and sub-agents of a chat: the next model needs to know that they
    were part of the work (their results are in the steps)."""
    skills: dict[str, None] = {}
    servers: dict[str, None] = {}
    agents = 0
    for item in _all(items):
        agents += item.kind == "agent" or item.name.strip().lower() in activity.DELEGATE_TOOLS
        if item.kind != "tool":
            continue
        name = activity.skill_of(item.name, item.input)
        written = item.input if isinstance(item.input, str) else " ".join(
            str(v)[:4000] for v in _args(item).values())
        for found in [name] if name else _SKILL_FILE.findall(written):
            skills[found] = None
        server = activity.classify(item.name).get("server") if item.name[:4].lower() in (
            "mcp_", "mcp:") else None
        if server and server != "continuum":
            servers[server] = None
    lines = []
    if skills:
        lines.append(f"Skills used in this chat: {', '.join(skills)}. Load one again before "
                     "work that needs it; if this app does not have it, `use_skill` of "
                     "Continuum gives it.")
    if servers:
        lines.append(f"Connectors (MCP servers) used: {', '.join(servers)}. If one is needed "
                     "and this app does not have it, tell me.")
    if agents:
        lines.append(f"Sub-agents used: {agents}.")
    return "\n".join(lines)


def _all(items: list[Item]) -> Iterator[Item]:
    for item in items:
        yield item
        yield from _all(item.items)


def _turns(items: list[Item]) -> Iterator[list[Item]]:
    turn: list[Item] = []
    for item in items:
        if item.kind == "user" and turn:
            yield turn
            turn = []
        turn.append(item)
    if turn:
        yield turn


def _older(items: list[Item], app: str, level: tuple[int, int, int, int]) -> list[str]:
    person, answer, remark, commands = level
    out = []
    for turn in _turns(items):
        lines = []
        if turn[0].kind == "user":
            files = f" [attached: {', '.join(turn[0].files)}]" if turn[0].files else ""
            when = f" ({turn[0].at[:16].replace('T', ' ')})" if turn[0].at else ""
            lines.append(f"### Me{when}\n{shorten(turn[0].text, person)}{files}")
        said = [i.text for i in turn if i.kind == "assistant" and i.text]
        work = did([i for i in turn if i.kind in ("tool", "agent")], commands)
        if remark and len(said) > 1:
            lines.append("\n".join("- " + shorten(_line(s), remark)
                                   for s in said[:-1]))
        if work:
            lines.append(work)
        if said:
            lines.append(f"{app}: {shorten(said[-1], answer)}")
        out.append("\n".join(lines))
    return out


def tasks(items: list[Item]) -> str:
    """The app's own task list, as it stood last."""
    listed: list[tuple[str, str]] = []
    single: dict[str, list[str]] = {}
    for item in items:
        if item.kind != "tool":
            continue
        args, name = _args(item), item.name.lower()
        rows = next((args[k] for k in _LISTS if isinstance(args.get(k), list)), None)
        if rows and any(w in name for w in ("todo", "plan", "task")):
            listed = [(str(r.get("status", "")), str(r.get("content") or r.get("step")
                       or r.get("title") or r.get("text") or ""))
                      for r in rows if isinstance(r, dict)]
        elif name == "taskcreate" and (made := _CREATED.search(item.output)):
            single[made.group(1)] = ["pending", str(args.get("subject", ""))]
        elif name == "taskupdate" and str(args.get("taskId")) in single:
            if args.get("status") == "deleted":
                del single[str(args["taskId"])]
            else:
                task = single[str(args["taskId"])]
                task[0] = str(args.get("status") or task[0])
                task[1] = str(args.get("subject") or task[1])
    listed += [(s, t) for s, t in single.values()]
    if not listed or all(s in ("completed", "done") for s, _ in listed):
        return ""
    return "\n".join(f"- [{s or 'open'}] {t}" for s, t in listed if t)


def _newest(items: list[Item], budget: int, steps: Steps) -> tuple[str, int]:
    """(the newest steps, how many items are older); a step that is big on its own is
    shortened."""
    cut, size, written = len(items), 0, list[str]()
    while cut:
        for keep in (1 << 40, 4000, 1000, 300):
            step = "\n\n".join(steps([items[cut - 1]], keep))
            if len(step) <= budget // 3:
                break
        if size + len(step) + 2 > budget:
            if written:
                break
            step = shorten(step, max(budget - 8, 1))      # one answer longer than all the room
        written.append(step)
        size, cut = size + len(step) + 2, cut - 1
    return "\n\n".join(reversed(written)), cut


def _size(texts: list[str]) -> int:
    return sum(len(t) + 2 for t in texts)


def _fit(items: list[Item], app: str, left: int) -> tuple[list[str], int]:
    """The older turns in ``left`` characters, and the level that was needed."""
    if not items:
        return [], 0
    for at, level in enumerate(LEVELS):
        older = _older(items, app, level)
        if _size(older) <= left:
            for better in range(at):                    # what is left goes to the newest turns
                spare = left - _size(older)
                richer = _older(items, app, LEVELS[better])
                for i in range(len(older) - 1, -1, -1):
                    spare -= len(richer[i]) - len(older[i])
                    if spare < 0:
                        break
                    older[i] = richer[i]
            return older, at
    kept, used_up = [], len(older[0]) + 2    # the first message, and the newest of the rest
    for turn in reversed(older[1:]):
        if used_up + len(turn) + 2 > left:
            break
        kept.append(turn)
        used_up += len(turn) + 2
    return [older[0], *kept[::-1]], len(LEVELS)


def condense(items: list[Item], app: str, room: int, steps: Steps) -> tuple[str, str]:
    """(text of at most ``room`` characters, what was done to make it fit). ``steps`` writes
    items completely, with tool results cut to a given length."""
    facts = []
    names = list(dict.fromkeys(f for i in reversed(items) for f in files_of(i)))
    if names:
        facts.append(f"## Files changed in this chat ({len(names)}, newest first)\n"
                     + shorten(", ".join(names), room // 25))
    if listed := tasks(items):
        facts.append(f"## The task list\n{shorten(listed, room // 12)}")
    for share in NEWEST_SHARES:
        newest, cut = _newest(items, int(room * share), steps)
        older, level = _fit(items[:cut], app, room - len(newest) - _size(facts) - 160)
        if level <= WORDS_KEPT:
            break
    parts = []
    if older:
        parts += ["## Earlier: what I asked, what was done", *older]
    parts += [*facts, "## The newest steps", newest]
    note = ("The chat is very long, so its older part is condensed: my messages, what was done "
            "and what came out of it. The newest steps are written out.")
    if level == len(LEVELS):
        dropped = sum(1 for _ in _turns(items[:cut])) - len(older)
        note += f" {dropped} turns between the first and the newer ones were left out."
    text = "\n\n".join(parts)
    return (text if len(text) <= room else shorten(text, room - 8)), note
