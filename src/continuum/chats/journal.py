# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Chats of apps that keep no readable file of their own (Cursor, VS Code, Antigravity,
Windsurf): what Continuum's hooks recorded of them. Read-only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from continuum.chats.local import OWN
from continuum.chats.model import APPS, Chat, Head, Item, title_of
from continuum.core.store import Store

HEADS = """
SELECT payload_json->>'source' AS app, payload_json->>'chat_id' AS chat,
       extract(epoch FROM max(occurred_at)) AS updated, min(s.repo_root) AS place,
       (array_agg(payload_json->>'text' ORDER BY seq)
          FILTER (WHERE payload_json->>'role' = 'user'))[1] AS first
FROM coding_events e JOIN coding_sessions s USING (session_id)
WHERE type = 'ChatCaptured' AND payload_json->>'chat_id' IS NOT NULL
  AND payload_json->>'source' = ANY(%s)
GROUP BY 1, 2 ORDER BY updated DESC LIMIT 60"""
# long texts and outputs are stored whole as blobs, beside a short excerpt in the event
STEPS = """
SELECT e.type, e.payload_json AS p, e.occurred_at, b.content AS whole
FROM coding_events e LEFT JOIN coding_blobs b ON b.session_id = e.session_id
  AND b.digest = coalesce(e.payload_json->>'text_blob', e.payload_json->>'output_blob')
WHERE e.payload_json->>'chat_id' = %s AND e.payload_json->>'source' = %s
  AND e.type IN ('ChatCaptured', 'ToolCallStarted', 'ToolCallFinished')
ORDER BY e.session_id, e.seq"""
# Copilot is both: its command line keeps files, VS Code does not
APPS_HERE = [a for a in APPS if a not in (*OWN, "claude", "chatgpt", "gemini") or a == "copilot"]


def heads(store: Store) -> list[Head]:
    with store.connection() as conn:
        rows: list[Any] = conn.execute(HEADS, (APPS_HERE,)).fetchall()
        conn.rollback()
    return [Head(r["app"], r["chat"], title_of(r["first"]), float(r["updated"]),
                 Path(r["place"]).name) for r in rows if r["first"]]


def load(store: Store, head: Head) -> Chat | None:
    with store.connection() as conn:
        rows: list[Any] = conn.execute(STEPS, (head.id, head.app)).fetchall()
        conn.rollback()
    items: list[Item] = []
    calls: dict[str, Item] = {}
    for r in rows:
        p, at = r["p"], r["occurred_at"].isoformat()
        if r["type"] == "ChatCaptured":
            if p["role"] != "action" and not p.get("alias") and not p.get("withdrawn"):
                items.append(Item("user" if p["role"] == "user" else "assistant",
                                  r["whole"] or p["text"], at=p.get("sent_at") or at,
                                  files=[str(a.get("media_type") or "file")
                                         for a in p.get("attachments") or []]))
        elif r["type"] == "ToolCallStarted":
            calls[p["call_key"]] = Item("tool", name=p["tool"], input=p.get("input"), at=at)
            items.append(calls[p["call_key"]])
        elif p["call_key"] in calls:
            calls[p["call_key"]].output = r["whole"] or p.get("output_excerpt") or ""
    return Chat(head, items) if items else None
