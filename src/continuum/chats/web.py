# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Chats of claude.ai, chatgpt.com and gemini.google.com.

The browser extension hands over the data the page itself loaded for an open chat (or, for
messages newer than that and for Gemini, the text on the page); the services' own data
exports have the same shape. Both are turned into one chat and kept as private files on
this computer, with recognised secrets removed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from continuum.chats.model import Chat, Head, Item, seconds, title_of
from continuum.coding.activity import text_of_output
from continuum.core.redaction import Redactor

APPS = ("claude", "chatgpt", "gemini")
LINKS = {"claude": "https://claude.ai/chat/", "chatgpt": "https://chatgpt.com/c/",
         "gemini": "https://gemini.google.com/app/"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,120}")
MAX_EXPORT_BYTES = 2 << 30

Json = dict[str, Any]


# ---- claude.ai ----------------------------------------------------------------------------

def _claude_path(raw: Json) -> list[Json]:
    """The messages of the branch on screen (an edited message starts another branch)."""
    messages = [m for m in raw.get("chat_messages") or [] if isinstance(m, dict)]
    by_id = {m.get("uuid"): m for m in messages}
    leaf = raw.get("current_leaf_message_uuid")
    if leaf not in by_id:                             # a data export: the newest branch
        leaf = messages[-1].get("uuid") if messages else None
    path: list[Json] = []
    while leaf in by_id and len(path) <= len(messages):
        path.append(by_id[leaf])
        leaf = by_id[leaf].get("parent_message_uuid")
    linked = any(m.get("parent_message_uuid") in by_id for m in messages)
    return path[::-1] if linked else messages


def from_claude(raw: Json) -> list[Item]:
    out: list[Item] = []
    calls: dict[str, Item] = {}
    for m in _claude_path(raw):
        kind: Any = "user" if m.get("sender") == "human" else "assistant"
        at = m.get("created_at")
        parts = m.get("content")
        if not isinstance(parts, list) or not parts:
            parts = [{"type": "text", "text": m.get("text", "")}]
        files, texts = [], []
        for f in [*(m.get("files") or []), *(m.get("files_v2") or [])]:
            name = str((f or {}).get("file_name") or "file")
            if name not in files:
                files.append(name)
        for a in m.get("attachments") or []:
            files.append(str(a.get("file_name") or "pasted text"))
            if a.get("extracted_content"):
                texts.append(f"[content of {files[-1]}]\n{a['extracted_content']}")
        first = True
        for p in parts:
            if not isinstance(p, dict):
                continue
            if p.get("type") == "text" and str(p.get("text", "")).strip():
                texts.append(p["text"].strip())
            elif p.get("type") == "tool_use":
                if texts:
                    out.append(Item(kind, "\n\n".join(texts), at=at))
                    texts = []
                call = Item("tool", name=str(p.get("name")), input=p.get("input"), at=at)
                if p.get("id"):
                    calls[str(p["id"])] = call
                out.append(call)
            elif p.get("type") == "tool_result":
                call = calls.get(str(p.get("tool_use_id"))) or next(
                    (i for i in reversed(out) if i.kind == "tool" and not i.output), Item("tool"))
                call.output = _claude_result(p.get("content"))
        if texts or (files and first):
            out.append(Item(kind, "\n\n".join(texts), at=at, files=files))
    return out


def _claude_result(content: Any) -> str:
    """Search results carry a title and address beside their text."""
    if not isinstance(content, list):
        return text_of_output(content)
    lines = []
    for p in content:
        if isinstance(p, dict) and p.get("url"):
            lines.append(f"{p.get('title') or ''} {p['url']}\n{p.get('text') or ''}".strip())
        else:
            lines.append(text_of_output([p]))
    return "\n\n".join(lines)


# ---- chatgpt.com --------------------------------------------------------------------------

_MARKS = re.compile("\ue200.*?\ue201|[\ue000-\uf8ff]", re.S)     # citation marks of the page


def _chatgpt_text(message: Json) -> tuple[str, list[str]]:
    content = message.get("content") or {}
    meta = message.get("metadata") or {}
    texts, files = [], [str(a.get("name") or "file") for a in meta.get("attachments") or []
                        if isinstance(a, dict)]
    for part in content.get("parts") or []:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            if isinstance(part.get("text"), str):              # voice, transcribed
                texts.append(part["text"])
            elif "image" in str(part.get("content_type")) and not files:
                files.append("image")
    for key in ("text", "result"):                             # code, tool output, pages
        if isinstance(content.get(key), str):
            texts.append(content[key])
    text = "\n".join(texts)
    for ref in meta.get("content_references") or []:           # sources, as links
        if isinstance(ref, dict) and ref.get("matched_text") and str(
                ref["matched_text"]).strip():
            text = text.replace(ref["matched_text"], str(ref.get("alt") or ""))
    return _MARKS.sub("", text).strip(), files


def from_chatgpt(raw: Json) -> list[Item]:
    mapping = raw.get("mapping") or {}
    node = raw.get("current_node")
    if node not in mapping:
        node = next((k for k in reversed(list(mapping)) if not mapping[k].get("children")), None)
    path: list[Json] = []
    seen: set[str] = set()
    while isinstance(node, str) and node in mapping and node not in seen:
        seen.add(node)
        if isinstance(mapping[node].get("message"), dict):
            path.append(mapping[node]["message"])
        node = mapping[node].get("parent")
    out: list[Item] = []
    for m in reversed(path):
        author, content = m.get("author") or {}, m.get("content") or {}
        role, kind = author.get("role"), content.get("content_type")
        meta = m.get("metadata") or {}
        if role == "system" or meta.get("is_visually_hidden_from_conversation") or kind in (
                "thoughts", "reasoning_recap", "user_editable_context", "model_editable_context"):
            continue
        text, files = _chatgpt_text(m)
        at = _iso(m.get("create_time"))
        target = m.get("recipient") or "all"
        if role == "tool":
            last = out[-1] if out else None
            if last is not None and last.kind == "tool" and not last.output:
                last.output = text
            elif text or files:
                out.append(Item("tool", name=str(author.get("name") or "tool"), output=text,
                                at=at, files=files))
        elif role == "assistant" and target != "all":          # a tool call, a document
            call: Any = text
            with contextlib.suppress(ValueError):
                call = json.loads(text)
            out.append(Item("tool", name=str(target), input=call, at=at))
        elif role in ("user", "assistant") and (text or files):
            out.append(Item("user" if role == "user" else "assistant", text, at=at,
                            files=files))
    return out


def _iso(when: Any) -> str | None:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(when, UTC).isoformat() if isinstance(when, int | float) \
        else when if isinstance(when, str) else None


# ---- what is visible on the page ----------------------------------------------------------

_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _turns(items: list[Item]) -> list[list[Item]]:
    """What the person wrote, and everything the assistant did until they wrote again: a
    page shows such a turn in one or several pieces."""
    out: list[list[Item]] = []
    for item in items:
        if out and item.kind != "user" and out[-1][-1].kind != "user":
            out[-1].append(item)
        else:
            out.append([item])
    return out


def _letters(turn: list[Item]) -> str:
    """Compares a turn in Markdown with the same turn as shown on the page."""
    text = " ".join(i.text for i in turn if i.kind != "tool")
    return "".join(c for c in _LINK.sub(r"\1", text) if c.isalnum())


def _same(kept: list[Item], shown: list[Item]) -> bool:
    if (kept[0].kind == "user") != (shown[0].kind == "user"):
        return False
    a, b = _letters(kept), _letters(shown)
    length = min(len(a), len(b), 120)
    if a == b or (length >= 20 and a[:length] == b[:length]):
        return bool(a)
    if kept[-1].seen and a and b.startswith(a):       # it was still being written
        return True
    # the page puts labels such as "Searched the web" before the words
    return kept[0].kind != "user" and len(a) >= 20 and a[-60:] in b


def add_visible(items: list[Item], visible: list[Item]) -> list[Item]:
    """Add the messages on the page that the page's data does not hold yet: after its first
    load a page shows new messages without loading the chat again. The two are aligned
    where most turns in a row agree; what the page shows after that place is newer."""
    if not items or not visible:
        return items or visible
    kept, shown = _turns(items), _turns(visible)
    best, before = (0, -1, -1), [0] * len(kept)
    for v, turn in enumerate(shown):
        row = [((before[k - 1] if k else 0) + 1) if _same(kept[k], turn) else 0
               for k in range(len(kept))]
        best = max(best, *((run, v, k) for k, run in enumerate(row)))
        before = row
    run, v, k = best
    if not run:
        return items
    if kept[k][-1].seen and len(_letters(shown[v])) > len(_letters(kept[k])):
        kept[k] = shown[v]
    # turns the page no longer shows after that place were edited away
    after = shown[v + 1:] or kept[k + 1:]
    return [item for turn in [*kept[:k + 1], *after] for item in turn]


# ---- kept on this computer ----------------------------------------------------------------

class Shelf:
    """Private files under Continuum's home folder: one per chat."""

    def __init__(self, home: Path) -> None:
        self.folder = home / "chats"
        self.redact = Redactor.from_environment()

    def _file(self, app: str, ident: str) -> Path:
        if app not in APPS or not _ID.fullmatch(ident):
            raise ValueError("unknown chat")
        return self.folder / app / f"{ident}.json"

    def save(self, app: str, ident: str, items: list[Item], *, title: str = "",
             updated: float = 0.0) -> Head:
        path = self._file(app, ident)
        for folder in (self.folder, path.parent):
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(0o700)
        first = next((i.text for i in items if i.kind == "user" and i.text), "")
        head = Head(app, ident, self.redact.text(title_of(title or first or "Untitled chat")),
                    updated or max((seconds(i.at) for i in items), default=0.0))
        body = {"v": 1, "title": head.title, "updated": head.updated,
                "items": self.redact([_plain(i) for i in items])}
        fd, tmp = tempfile.mkstemp(dir=path.parent)            # mkstemp files are private
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(body, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return head

    def heads(self) -> Iterator[Head]:
        for app in APPS:
            for path in (self.folder / app).glob("*.json"):
                with contextlib.suppress(OSError, ValueError, KeyError):
                    with path.open(encoding="utf-8") as fh:
                        start = fh.read(4096)              # title and date come first
                    title, end = json.JSONDecoder().raw_decode(start, start.index('"title"') + 9)
                    when, _ = json.JSONDecoder().raw_decode(start, start.index(
                        '"updated"', end) + 11)
                    yield Head(app, path.stem, str(title), float(when))

    def load(self, app: str, ident: str) -> list[Item]:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            body = json.loads(self._file(app, ident).read_text(encoding="utf-8"))
            return [_item(i) for i in body["items"]]
        return []

    def forget(self, app: str, ident: str) -> bool:
        path = self._file(app, ident)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed

    # ---- in ---------------------------------------------------------------------------

    def capture(self, message: Json) -> Head | None:
        """One open chat, as the extension saw it: ``raw`` data and/or ``visible`` text."""
        app, ident = str(message.get("app")), str(message.get("id"))
        self._file(app, ident)                             # refuse a bad name first
        raw = message.get("raw")
        items: list[Item] = []
        title, updated = str(message.get("title") or ""), 0.0
        if isinstance(raw, dict) and app in ("claude", "chatgpt"):
            items = from_claude(raw) if app == "claude" else from_chatgpt(raw)
            title = str(raw.get("name") or raw.get("title") or title)
            updated = seconds(raw.get("updated_at") or raw.get("update_time"))
        old = self.load(app, ident)
        base = items or old
        visible = [Item("user" if v.get("role") == "user" else "assistant",
                        str(v.get("text") or "").strip(), seen=True)
                   for v in message.get("visible") or [] if isinstance(v, dict)]
        merged = add_visible(base, [v for v in visible if v.text])
        if not merged or (not items and merged == old):
            return None
        if len(merged) > len(items) or not updated:
            updated = seconds(message.get("now")) or updated
        return self.save(app, ident, merged, title=title, updated=updated)

    def import_export(self, path: Path) -> dict[str, int]:
        """Every chat of a data export (the .zip, or its ``conversations*.json``)."""
        count = {"claude": 0, "chatgpt": 0}
        for doc in _export_documents(path):
            for raw in doc if isinstance(doc, list) else [doc]:
                if not isinstance(raw, dict):
                    continue
                if isinstance(raw.get("chat_messages"), list):
                    app, ident, items = "claude", raw.get("uuid"), from_claude(raw)
                elif isinstance(raw.get("mapping"), dict):
                    app, items = "chatgpt", from_chatgpt(raw)
                    ident = raw.get("conversation_id") or raw.get("id")
                else:
                    continue
                if items and _ID.fullmatch(str(ident)):
                    self.save(app, str(ident), items,
                              title=str(raw.get("name") or raw.get("title") or ""),
                              updated=seconds(raw.get("updated_at") or raw.get("update_time")))
                    count[app] += 1
        return count


def _export_documents(path: Path) -> Iterable[Any]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                name = info.filename.rsplit("/", 1)[-1]
                if name.startswith("conversations") and name.endswith(".json") \
                        and info.file_size <= MAX_EXPORT_BYTES:
                    yield json.loads(archive.read(info))
    else:
        yield json.loads(path.read_text(encoding="utf-8"))


def _plain(item: Item) -> Json:
    return {k: v for k, v in asdict(item).items() if v not in (None, "", [], False)}


def _item(data: Json) -> Item:
    return Item(**{**data, "items": [_item(i) for i in data.get("items", [])]})


def chat(shelf: Shelf, head: Head) -> Chat | None:
    items = shelf.load(head.app, head.id)
    return Chat(head, items) if items else None
