# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Complete chats of the coding agents, read from the files each app keeps itself.

Read-only, no database, and nothing had to be recorded beforehand: chats from before
Continuum was installed, and outside any git project, are there too. The files are
internal to each app, so an unknown record is skipped, never fatal.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from continuum.chats.model import Chat, Head, Item, seconds, title_of
from continuum.coding.activity import text_of_output
from continuum.coding.transcript import _abandoned, clean_user_text

NEWEST = 60                      # chats listed per app
HEAD_BYTES, TAIL_BYTES = 256 << 10, 64 << 10
_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_AGENT_ID = re.compile(r"\bagentId: ([A-Za-z0-9_-]+)")

Json = dict[str, Any]


def _home(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default).expanduser()


def _records(data: bytes) -> list[Json]:
    out = []
    for line in data.splitlines():
        if line.strip():
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if isinstance(record, dict):
                    out.append(record)
    return out


def _peek(path: Path) -> list[Json]:
    """The first and the last records: enough for a title."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        data = fh.read(HEAD_BYTES)
        if size > HEAD_BYTES + TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            data += b"\n" + fh.read()
        else:
            data += fh.read()
    return _records(data)


def _newest(paths: Iterator[Path]) -> list[tuple[float, Path]]:
    found = []
    for path in paths:
        with contextlib.suppress(OSError):
            found.append((path.stat().st_mtime, path))
    return sorted(found, reverse=True)[:NEWEST]


def _words(content: Any) -> tuple[str, list[str]]:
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


# ---- Claude Code and Claude Cowork --------------------------------------------------------

def _claude_folders() -> list[tuple[str, Path]]:
    folders = [("claude-code", _home("CLAUDE_CONFIG_DIR", ".claude") / "projects")]
    desktop = (Path.home() / "Library" / "Application Support" / "Claude"
               if sys.platform == "darwin" else
               Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Claude"
               if os.name == "nt" else _home("XDG_CONFIG_HOME", ".config") / "Claude")
    sessions = desktop / "local-agent-mode-sessions"
    for depth in range(1, 5):
        folders += [("cowork", p) for p in sessions.glob("*/" * depth + ".claude/projects")]
    return folders


def _claude_title(records: list[Json]) -> tuple[str, str]:
    title, first, cwd = "", "", ""
    for r in records:
        if r.get("type") in ("ai-title", "custom-title"):
            title = str(r.get("customTitle") or r.get("aiTitle") or title)
        cwd = cwd or str(r.get("cwd") or "")
        if (not first or first.startswith("/")) and r.get("type") == "user" \
                and not r.get("isMeta") and not r.get("isCompactSummary"):
            # a command such as "/continue_chat" is only a name if nothing follows
            first = clean_user_text(_words((r.get("message") or {}).get("content"))[0]) or first
    return title or first, cwd


def _claude_heads() -> Iterator[Head]:
    for app, folder in _claude_folders():
        for when, path in _newest(folder.glob("*/*.jsonl")):
            title, cwd = _claude_title(_peek(path))
            if title:
                yield Head(app, path.stem, title_of(title), when, Path(cwd).name)


def _claude_items(path: Path, *, sidechain: bool = False) -> list[Item]:
    records = _records(path.read_bytes())
    gone = _abandoned(records)
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for index, r in enumerate(records):
        message = r.get("message")
        if not isinstance(message, dict) or not r.get("uuid") or index in gone \
                or r.get("isMeta") or r.get("isCompactSummary") \
                or bool(r.get("isSidechain")) is not sidechain:
            continue
        content, at = message.get("content"), r.get("timestamp")
        text, files = _words(content)
        user = message.get("role") == "user"
        parts = [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []
        results = [p for p in parts if p.get("type") == "tool_result"]
        if user and not results:
            text = clean_user_text(text)
        if (text.strip() or files) and not results:
            out.append(Item("user" if user else "assistant", text.strip(), at=at, files=files))
        for p in parts:
            if p.get("type") == "tool_use":
                item = Item("tool", name=str(p.get("name")), input=p.get("input"), at=at)
                calls[str(p.get("id"))] = item
                out.append(item)
        for p in results:
            call = calls.get(str(p.get("tool_use_id")))
            if call is not None:
                call.output = text_of_output(p.get("content"))
                extra = r.get("toolUseResult")
                agent = extra.get("agentId") if isinstance(extra, dict) else None
                match = _AGENT_ID.search(call.output)
                agent = agent or (match.group(1) if match else None)
                nested = path.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
                if agent and _ID.fullmatch(str(agent)) and not sidechain and nested.is_file():
                    call.items = _claude_items(nested, sidechain=True)
    return out


# ---- Codex, which is also where ChatGPT's desktop app keeps its local chats ---------------

def _codex_files() -> Iterator[Path]:
    folder = _home("CODEX_HOME", ".codex")
    yield from (folder / "sessions").glob("*/*/*/rollout-*.jsonl")
    yield from (folder / "archived_sessions").glob("rollout-*.jsonl")


def _codex_meta(records: list[Json]) -> Json:
    return next((r["payload"] for r in records if r.get("type") == "session_meta"
                 and isinstance(r.get("payload"), dict)), {})


def _codex_parent(meta: Json) -> str | None:
    source = meta.get("source")
    spawn = source.get("subagent") if isinstance(source, dict) else None
    if isinstance(spawn, dict) and isinstance(spawn.get("thread_spawn"), dict):
        return str(spawn["thread_spawn"].get("parent_thread_id"))
    return "?" if spawn else None


def _codex_heads() -> Iterator[Head]:
    names: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for r in _records((_home("CODEX_HOME", ".codex") / "session_index.jsonl").read_bytes()):
            names[str(r.get("id"))] = str(r.get("thread_name") or "")
    for when, path in _newest(_codex_files()):
        records = _peek(path)
        meta = _codex_meta(records)
        if not meta or _codex_parent(meta):
            continue
        first = next((i.text for i in _codex_steps(records) if i.kind == "user"), "")
        if first:
            ident = str(meta.get("id"))
            yield Head("codex", ident, title_of(names.get(ident) or first), when,
                       Path(str(meta.get("cwd") or "")).name)


def _codex_steps(records: list[Json]) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for r in records:
        p, at = r.get("payload"), r.get("timestamp")
        if not isinstance(p, dict):
            continue
        kind = p.get("type")
        if kind == "thread_rolled_back" and isinstance(p.get("num_turns"), int):
            users = [i for i, item in enumerate(out) if item.kind == "user"]
            if users and p["num_turns"] > 0:
                del out[users[-min(p["num_turns"], len(users))]:]
        if r.get("type") != "response_item":
            continue
        if kind == "message" and p.get("role") in ("user", "assistant"):
            text, files = _words(p.get("content"))
            if p["role"] == "user":
                text = clean_user_text(text)
            if text.strip() or files:
                out.append(Item("user" if p["role"] == "user" else "assistant", text.strip(),
                                at=at, files=files))
        elif kind in ("function_call", "custom_tool_call", "local_shell_call",
                      "web_search_call"):
            args = p.get("arguments", p.get("input", p.get("action")))
            if isinstance(args, str):
                with contextlib.suppress(ValueError):
                    args = json.loads(args)
            item = Item("tool", name=str(p.get("name") or kind.removesuffix("_call")),
                        input=args, at=at)
            calls[str(p.get("call_id"))] = item
            out.append(item)
        elif kind in ("function_call_output", "custom_tool_call_output"):
            call = calls.get(str(p.get("call_id")))
            if call is not None:
                call.output = text_of_output(p.get("output"))
    return out


def _codex_items(path: Path) -> list[Item]:
    records = _records(path.read_bytes())
    items = _codex_steps(records)
    ident = str(_codex_meta(records).get("id"))
    # sub-agents write their own file, which names its parent
    for _, other in _newest(p for p in _codex_files() if p != path):
        with other.open("rb") as fh:
            first = _records(fh.readline())
        meta = _codex_meta(first)
        if _codex_parent(meta) == ident:
            steps = _codex_steps(_records(other.read_bytes()))
            at = steps[0].at if steps else None
            nested = Item("agent", str(meta.get("agent_nickname") or "sub-agent"), at=at,
                          items=steps)
            place = next((i for i, item in enumerate(items)
                          if seconds(item.at) > seconds(at)), len(items))
            items.insert(place, nested)
    return items


# ---- Gemini CLI ---------------------------------------------------------------------------

def _gemini_files() -> Iterator[Path]:
    folder = Path.home() / ".gemini" / "tmp"
    yield from folder.glob("*/chats/session-*.jsonl")
    yield from folder.glob("*/chats/session-*.json")


def _gemini_messages(path: Path) -> tuple[Json, list[Json]]:
    data = path.read_bytes()
    if path.suffix == ".json":
        with contextlib.suppress(ValueError):
            doc = json.loads(data)
            return doc, [m for m in doc.get("messages", []) if isinstance(m, dict)]
        return {}, []
    meta: Json = {}
    messages: dict[str, Json] = {}
    for r in _records(data):
        if isinstance(r.get("$set"), dict):
            meta |= r["$set"]
        elif isinstance(r.get("$rewindTo"), str):
            keys = list(messages)
            if r["$rewindTo"] in messages:
                for key in keys[keys.index(r["$rewindTo"]):]:
                    del messages[key]
        elif "sessionId" in r:
            meta |= r
        elif isinstance(r.get("id"), str):
            messages[r["id"]] = r                 # a later record completes an earlier one
    return meta, list(messages.values())


def _gemini_steps(messages: list[Json]) -> list[Item]:
    out = []
    for m in messages:
        role = m.get("type")
        if role not in ("user", "gemini"):
            continue
        text, files = _words(m.get("content"))
        text = clean_user_text(text) if role == "user" else text
        for call in m.get("toolCalls") or []:
            if isinstance(call, dict):
                out.append(Item("tool", name=str(call.get("name")), input=call.get("args"),
                                output=_gemini_output(call), at=m.get("timestamp")))
        if text.strip() or files:
            out.append(Item("user" if role == "user" else "assistant", text.strip(),
                            at=m.get("timestamp"), files=files))
    return out


def _gemini_output(call: Json) -> str:
    texts = []
    result = call.get("result")
    for part in result if isinstance(result, list) else [result]:
        answer = part.get("functionResponse") if isinstance(part, dict) else None
        texts.append(text_of_output(answer.get("response") if isinstance(answer, dict) else part))
    return "\n".join(t for t in texts if t)


def _gemini_heads() -> Iterator[Head]:
    for when, path in _newest(_gemini_files()):
        meta, messages = _gemini_messages(path)
        if meta.get("kind", "main") != "main":
            continue
        first = next((i.text for i in _gemini_steps(messages) if i.kind == "user"), "")
        if first:
            yield Head("gemini-cli", str(meta.get("sessionId") or path.stem),
                       title_of(str(meta.get("summary") or first)), when, path.parent.parent.name)


# ---- OpenCode -----------------------------------------------------------------------------

@contextlib.contextmanager
def _opencode() -> Iterator[sqlite3.Connection | None]:
    path = _home("XDG_DATA_HOME", ".local/share") / "opencode" / "opencode.db"
    if not path.is_file():
        yield None
        return
    with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True,
                                            timeout=2)) as conn:
        yield conn


def _opencode_heads() -> Iterator[Head]:
    with _opencode() as conn:
        rows = [] if conn is None else conn.execute(
            "SELECT id, title, directory, time_updated FROM session WHERE parent_id IS NULL "
            "ORDER BY time_updated DESC LIMIT ?", (NEWEST,)).fetchall()
    for ident, title, folder, when in rows:
        yield Head("opencode", ident, title_of(title), seconds(when), Path(folder).name)


def _opencode_steps(conn: sqlite3.Connection, ident: str, depth: int = 0) -> list[Item]:
    out: list[Item] = []
    rows = conn.execute(
        "SELECT m.data, p.data, p.time_created FROM message m JOIN part p ON p.message_id=m.id "
        "WHERE m.session_id=? ORDER BY m.time_created, m.id, p.id", (ident,)).fetchall()
    for message, data, when in rows:
        role, part = json.loads(message).get("role"), json.loads(data)
        at = _iso(when)
        if part.get("type") == "text" and not part.get("synthetic"):
            text = str(part.get("text", ""))
            text = clean_user_text(text) if role == "user" else text.strip()
            if text:
                out.append(Item("user" if role == "user" else "assistant", text, at=at))
        elif part.get("type") == "file":
            out.append(Item("user", files=[str(part.get("filename") or "file")], at=at))
        elif part.get("type") == "tool":
            state = part.get("state") or {}
            item = Item("tool", name=str(part.get("tool")), input=state.get("input"), at=at,
                        output=str(state.get("output") or state.get("error") or ""))
            child = (state.get("metadata") or {}).get("sessionId")
            if child and depth < 3:
                item.items = _opencode_steps(conn, str(child), depth + 1)
            out.append(item)
    return out


def _iso(milliseconds: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(milliseconds / 1000, UTC).isoformat()


# ---- all of them --------------------------------------------------------------------------

READERS = (_claude_heads, _codex_heads, _gemini_heads, _opencode_heads)
OWN = ("claude-code", "cowork", "codex", "gemini-cli", "opencode")


def heads() -> list[Head]:
    out: list[Head] = []
    for reader in READERS:                       # one app's trouble never hides the others
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError,
                                 sqlite3.Error):
            for head in reader():
                out.append(head)
    return out


def load(head: Head) -> Chat | None:
    """The complete chat, or None when its file is gone."""
    if not _ID.fullmatch(head.id):
        return None
    if head.app in ("claude-code", "cowork"):
        for app, folder in _claude_folders():
            for path in folder.glob(f"*/{head.id}.jsonl") if app == head.app else ():
                return Chat(head, _claude_items(path))
    elif head.app == "codex":
        for path in _codex_files():
            if path.stem.endswith(head.id):
                return Chat(head, _codex_items(path))
    elif head.app == "gemini-cli":
        for path in _gemini_files():
            meta, messages = _gemini_messages(path)
            if head.id in (meta.get("sessionId"), path.stem):
                return Chat(head, _gemini_steps(messages))
    elif head.app == "opencode":
        with _opencode() as conn:
            items = [] if conn is None else _opencode_steps(conn, head.id)
            return Chat(head, items) if items else None
    return None
