# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Complete chats of Grok Build, Kimi Code, Qwen Code, GitHub Copilot, Factory Droid, Crush
and Cline (D-061), read from the files each of them keeps, as ``local`` does for the others.
Every format was taken from files the real program wrote.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from continuum.chats.files import (
    NEWEST,
    Json,
    app_data,
    home,
    iso,
    newest,
    peek,
    records_of,
    words,
)
from continuum.chats.model import Head, Item, seconds, title_of
from continuum.coding.activity import text_of_output
from continuum.coding.transcript import clean_user_text

Heads = Iterator[Head]
_CLINE_WORDS = re.compile(r"<(task|feedback|user_message|user_input)(?: [^>]*)?>(.*?)</\1>", re.S)


def _json(path: Path) -> Json:
    with contextlib.suppress(OSError, ValueError):
        found = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(found, dict):
            return found
    return {}


def _loads(value: Any) -> Any:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return json.loads(value)
    return value


def _first(items: list[Item]) -> str:
    return next((i.text for i in items if i.kind == "user" and i.text), "")


# ---- Grok Build ---------------------------------------------------------------------------

def _grok() -> Iterator[Path]:
    return (home("GROK_HOME", ".grok") / "sessions").glob("*/*/summary.json")


def _grok_heads() -> Heads:
    for when, path in newest(_grok()):
        info = _json(path)
        where: Json = info["info"] if isinstance(info.get("info"), dict) else {}
        title = info.get("generated_title") or info.get("session_summary")
        if title and info.get("session_kind") != "subagent":
            yield Head("grok", path.parent.name, title_of(str(title)),
                       seconds(info.get("updated_at")) or when,
                       Path(str(where.get("cwd") or "")).name)


def _grok_items(folder: Path, depth: int = 0) -> list[Item]:
    """``updates.jsonl`` holds what the person saw; messages arrive in pieces."""
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for r in records_of((folder / "updates.jsonl").read_bytes()):
        params = r.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            continue
        kind, at = update.get("sessionUpdate"), iso(int(seconds(r.get("timestamp")) * 1000))
        ident = str(update.get("toolCallId"))
        if kind in ("user_message_chunk", "agent_message_chunk"):
            text, files = words(update.get("content"))
            role = "user" if kind == "user_message_chunk" else "assistant"
            if out and out[-1].kind == role:
                out[-1].text += text
                out[-1].files += files
            else:
                out.append(Item("user" if role == "user" else "assistant", text, at=at,
                                files=files))
        elif kind == "tool_call":
            more: Json = update.get("_meta") or {}
            meta: Json = more.get("x.ai/tool") or {}
            calls[ident] = Item("tool", name=str(meta.get("name") or update.get("title")),
                                input=update.get("rawInput"), at=at)
            out.append(calls[ident])
        elif kind == "tool_call_update" and ident in calls:
            raw = update.get("rawOutput")
            if isinstance(raw, dict) and isinstance(raw.get("output_for_prompt"), str):
                calls[ident].output = raw["output_for_prompt"]
            elif raw or update.get("status") in ("completed", "failed"):
                shown = [p.get("content") for p in update.get("content") or []
                         if isinstance(p, dict)]
                calls[ident].output = text_of_output(raw) if raw else words(shown)[0]
    for item in out:
        if item.kind == "user":
            item.text = clean_user_text(item.text)
    if depth < 3:
        for child in sorted((folder / "subagents").glob("*/updates.jsonl")):
            nested = _grok_items(child.parent, depth + 1)
            if nested:
                out.append(Item("agent", child.parent.name, items=nested))
    return [i for i in out if i.kind in ("tool", "agent") or i.text.strip() or i.files]


def _grok_chat(ident: str) -> list[Item]:
    path = next((p for p in _grok() if p.parent.name == ident), None)
    return _grok_items(path.parent) if path else []


# ---- Kimi Code ----------------------------------------------------------------------------

def _kimi() -> Iterator[Path]:
    return (home("KIMI_CODE_HOME", ".kimi-code") / "sessions").glob("*/*/state.json")


def _kimi_items(folder: Path) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for r in records_of((folder / "wire.jsonl").read_bytes()):
        at = iso(int(r.get("time") or 0))
        message = r.get("message")
        event = r.get("event")
        if isinstance(message, dict) and message.get("role") == "user" and (
                message.get("origin") or {}).get("kind", "user") == "user":
            own = [p for p in message.get("content") or [] if not (
                isinstance(p, dict) and ((p.get("meta") or {}).get("source")
                                         or str(p.get("text")).startswith("<hook_result")))]
            text, files = words(own)
            text = clean_user_text(text)
            if text.strip() or files:
                out.append(Item("user", text.strip(), at=at, files=files))
        elif isinstance(event, dict) and event.get("type") == "content.part":
            part = event.get("part") or {}
            if part.get("type") == "text" and str(part.get("text", "")).strip():
                out.append(Item("assistant", part["text"].strip(), at=at))
        elif isinstance(event, dict) and event.get("type") == "tool.call":
            item = Item("tool", name=str(event.get("name")), input=event.get("args"), at=at)
            calls[str(event.get("toolCallId"))] = item
            out.append(item)
        elif isinstance(event, dict) and event.get("type") == "tool.result":
            call = calls.get(str(event.get("toolCallId")))
            if call is not None:
                call.output = text_of_output((event.get("result") or {}).get("output"))
    return out


def _kimi_heads() -> Heads:
    for when, path in newest(_kimi()):
        info = _json(path)
        title = info.get("title") or ""
        if not title:
            with contextlib.suppress(OSError):
                title = _first(_kimi_items(path.parent / "agents" / "main"))
        if title:
            yield Head("kimi", path.parent.name, title_of(str(title)),
                       seconds(info.get("updatedAt")) or when,
                       Path(str(info.get("cwd") or "")).name)


def _kimi_chat(ident: str) -> list[Item]:
    path = next((p for p in _kimi() if p.parent.name == ident), None)
    if path is None:
        return []
    items = _kimi_items(path.parent / "agents" / "main")
    for wire in sorted((path.parent / "agents").glob("*/wire.jsonl")):
        if wire.parent.name != "main" and (nested := _kimi_items(wire.parent)):
            items.append(Item("agent", wire.parent.name, at=nested[0].at, items=nested))
    return items


# ---- Qwen Code (its messages have Gemini's form) ------------------------------------------

def _qwen() -> Iterator[Path]:
    folder = Path.home() / ".qwen" / "projects"
    return (p for p in folder.glob("*/chats/*.jsonl") if "." not in p.stem)


def _qwen_items(records: list[Json]) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for r in records:
        message, at = r.get("message"), r.get("timestamp")
        if not isinstance(message, dict) or r.get("type") not in ("user", "assistant",
                                                                   "tool_result"):
            continue
        parts = [p for p in message.get("parts") or [] if isinstance(p, dict)]
        text, files = words([p for p in parts if ("text" in p and not p.get("thought")
                             and not str(p["text"]).startswith("<qwen:"))
                             or "inlineData" in p])
        user = r["type"] == "user"
        text = clean_user_text(text) if user else text
        if r["type"] != "tool_result" and (text.strip() or files):
            out.append(Item("user" if user else "assistant", text.strip(), at=at, files=files))
        for p in parts:
            call, answer = p.get("functionCall"), p.get("functionResponse")
            if isinstance(call, dict):
                item = Item("tool", name=str(call.get("name")), input=call.get("args"), at=at)
                calls[str(call.get("id"))] = item
                out.append(item)
            elif isinstance(answer, dict) and str(answer.get("id")) in calls:
                calls[str(answer["id"])].output = text_of_output(answer.get("response"))
    return out


def _qwen_heads() -> Heads:
    for when, path in newest(_qwen()):
        records = peek(path)
        title = _json(path.with_suffix(".title.json")).get("displayName") \
            or _first(_qwen_items(records))
        cwd = next((str(r["cwd"]) for r in records if r.get("cwd")), "")
        if title:
            yield Head("qwen", path.stem, title_of(str(title)), when, Path(cwd).name)


def _qwen_chat(ident: str) -> list[Item]:
    path = next((p for p in _qwen() if p.stem == ident), None)
    return _qwen_items(records_of(path.read_bytes())) if path else []


# ---- GitHub Copilot CLI -------------------------------------------------------------------

def _copilot() -> Iterator[Path]:
    return (home("COPILOT_HOME", ".copilot") / "session-state").glob("*/events.jsonl")


def _copilot_items(records: list[Json]) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for r in records:
        data, kind, at = r.get("data"), r.get("type"), r.get("timestamp")
        if not isinstance(data, dict):
            continue
        if kind in ("user.message", "assistant.message"):
            text = str(data.get("content") or "")
            text = clean_user_text(text) if kind == "user.message" else text
            files = [str(a.get("displayName") or a.get("path") or "file")
                     for a in data.get("attachments") or [] if isinstance(a, dict)]
            if text.strip() or files:
                out.append(Item("user" if kind == "user.message" else "assistant",
                                text.strip(), at=at, files=files))
            for call in data.get("toolRequests") or []:
                item = Item("tool", name=str(call.get("name")), at=at,
                            input=_loads(call.get("arguments")))
                calls[str(call.get("toolCallId"))] = item
                out.append(item)
        elif kind == "tool.execution_complete" and str(data.get("toolCallId")) in calls:
            calls[str(data["toolCallId"])].output = text_of_output(
                data.get("result") or data.get("error"))
    return out


def _copilot_heads() -> Heads:
    import yaml

    for when, path in newest(_copilot()):
        info: Any = {}
        with contextlib.suppress(OSError, yaml.YAMLError):
            info = yaml.safe_load((path.parent / "workspace.yaml").read_text(encoding="utf-8"))
        info = info if isinstance(info, dict) else {}
        title = info.get("name") or _first(_copilot_items(peek(path)))
        if title:
            yield Head("copilot", path.parent.name, title_of(str(title)), when,
                       Path(str(info.get("cwd") or "")).name)


def _copilot_chat(ident: str) -> list[Item]:
    path = next((p for p in _copilot() if p.parent.name == ident), None)
    return _copilot_items(records_of(path.read_bytes())) if path else []


# ---- Factory Droid and Cline: messages in Anthropic's form --------------------------------

def _anthropic_items(messages: Iterator[tuple[Json, Any]]) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for message, at in messages:
        content, user = message.get("content"), message.get("role") == "user"
        parts = [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []
        text, files = words(content)
        text = clean_user_text(text) if user else text
        if text.strip() or files:
            out.append(Item("user" if user else "assistant", text.strip(), at=at, files=files))
        for p in parts:
            if p.get("type") == "tool_use":
                calls[str(p.get("id"))] = Item("tool", name=str(p.get("name")),
                                               input=p.get("input"), at=at)
                out.append(calls[str(p.get("id"))])
            elif p.get("type") == "tool_result" and str(p.get("tool_use_id")) in calls:
                calls[str(p["tool_use_id"])].output = text_of_output(p.get("content"))
    return out


def _droid() -> Iterator[Path]:
    return (Path.home() / ".factory" / "sessions").glob("**/*.jsonl")


def _droid_items(records: list[Json]) -> list[Item]:
    return _anthropic_items((r["message"], r.get("timestamp")) for r in records
                            if r.get("type") == "message" and isinstance(r.get("message"), dict)
                            and not r["message"].get("visibility"))


def _droid_heads() -> Heads:
    for when, path in newest(_droid()):
        records = peek(path)
        info = records[0] if records and records[0].get("type") == "session_start" else {}
        title = info.get("title") or _first(_droid_items(records))
        if title and not info.get("parentSessionId"):
            yield Head("droid", path.stem, title_of(str(title)), when,
                       Path(str(info.get("cwd") or "")).name)


def _droid_chat(ident: str) -> list[Item]:
    path = next((p for p in _droid() if p.stem == ident), None)
    return _droid_items(records_of(path.read_bytes())) if path else []


def _cline() -> Iterator[Path]:
    data = home("CLINE_DATA_DIR", ".cline/data")
    yield from data.glob("sessions/*/*.messages.json")
    yield from data.glob("tasks/*/api_conversation_history.json")         # before version 4
    yield from (app_data("Code") / "User/globalStorage/saoudrizwan.claude-dev/tasks").glob(
        "*/api_conversation_history.json")


def _cline_items(path: Path) -> list[Item]:
    found = json.loads(path.read_text(encoding="utf-8"))
    messages = found.get("messages") if isinstance(found, dict) else found
    items = _anthropic_items((m, iso(int(m["ts"])) if m.get("ts") else None)
                             for m in messages or [] if isinstance(m, dict))
    out = []
    for item in items:                       # what the person wrote stands in a tag
        if item.kind == "user":
            match = _CLINE_WORDS.search(item.text)
            item.text = (match.group(2) if match else
                         item.text.split("<environment_details>", 1)[0]).strip()
            if item.text.startswith("[SYSTEM]") or not (item.text or item.files):
                continue
        out.append(item)
    return out


def _cline_heads() -> Heads:
    for when, path in newest(_cline()):
        info = _json(path.with_name(f"{path.parent.name}.json"))
        meta: Json = info["metadata"] if isinstance(info.get("metadata"), dict) else {}
        title = meta.get("title") or info.get("prompt") or _first(_cline_items(path))
        if title:
            yield Head("cline", path.parent.name, title_of(str(title)), when,
                       Path(str(info.get("cwd") or "")).name)


def _cline_chat(ident: str) -> list[Item]:
    path = next((p for p in _cline() if p.parent.name == ident), None)
    return _cline_items(path) if path else []


# ---- Crush: one database per project ------------------------------------------------------

@contextlib.contextmanager
def _crush() -> Iterator[list[tuple[str, sqlite3.Connection]]]:
    known = _json(home("XDG_DATA_HOME", ".local/share") / "crush" / "projects.json")
    projects = [p for p in known.get("projects") or [] if isinstance(p, dict)]
    projects.sort(key=lambda p: str(p.get("last_accessed")), reverse=True)
    opened = []
    try:
        for p in projects[:NEWEST]:
            path = Path(str(p.get("data_dir"))) / "crush.db"
            if path.is_file():
                opened.append((str(p.get("path")), sqlite3.connect(
                    f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)))
        yield opened
    finally:
        for _, conn in opened:
            conn.close()


def _crush_heads() -> Heads:
    with _crush() as opened:
        for folder, conn in opened:
            for ident, title, when in conn.execute(
                    "SELECT id, title, updated_at FROM sessions WHERE parent_session_id IS NULL "
                    "ORDER BY updated_at DESC LIMIT ?", (NEWEST,)).fetchall():
                yield Head("crush", ident, title_of(title or "Crush chat"), seconds(when),
                           Path(folder).name)


def _crush_items(conn: sqlite3.Connection, ident: str, depth: int = 0) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for role, body, when in conn.execute(
            "SELECT role, parts, created_at FROM messages WHERE session_id=? AND "
            "is_summary_message=0 ORDER BY created_at, rowid", (ident,)).fetchall():
        at = iso(int(seconds(when) * 1000))
        for part in json.loads(body):
            kind, data = part.get("type"), part.get("data") or {}
            if kind == "text" and str(data.get("text", "")).strip():
                user = role == "user"
                text = clean_user_text(data["text"]) if user else data["text"].strip()
                if text:
                    out.append(Item("user" if user else "assistant", text, at=at))
            elif kind == "binary":
                out.append(Item("user", files=[Path(str(data.get("path") or "file")).name],
                                at=at))
            elif kind == "tool_call":
                calls[str(data.get("id"))] = Item("tool", name=str(data.get("name")), at=at,
                                                  input=_loads(data.get("input")))
                out.append(calls[str(data.get("id"))])
            elif kind == "tool_result" and str(data.get("tool_call_id")) in calls:
                calls[str(data["tool_call_id"])].output = text_of_output(data.get("content"))
    if depth < 3:
        for (child, title) in conn.execute("SELECT id, title FROM sessions WHERE "
                                           "parent_session_id=? ORDER BY created_at", (ident,)):
            if nested := _crush_items(conn, child, depth + 1):
                out.append(Item("agent", title or "", items=nested))
    return out


def _crush_chat(ident: str) -> list[Item]:
    with _crush() as opened:
        for _, conn in opened:
            if conn.execute("SELECT 1 FROM sessions WHERE id=?", (ident,)).fetchone():
                return _crush_items(conn, ident)
    return []


READERS: dict[str, tuple[Callable[[], Heads], Callable[[str], list[Item]]]] = {
    "grok": (_grok_heads, _grok_chat), "kimi": (_kimi_heads, _kimi_chat),
    "qwen": (_qwen_heads, _qwen_chat), "copilot": (_copilot_heads, _copilot_chat),
    "droid": (_droid_heads, _droid_chat), "crush": (_crush_heads, _crush_chat),
    "cline": (_cline_heads, _cline_chat),
}
