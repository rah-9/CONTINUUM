# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""One shape for a chat from any AI app."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

# app id -> what a person calls it
APPS = {
    "claude": "Claude", "chatgpt": "ChatGPT", "gemini": "Gemini",
    "claude-code": "Claude Code", "cowork": "Claude Cowork",
    "codex": "ChatGPT desktop / Codex", "gemini-cli": "Gemini CLI", "opencode": "OpenCode",
    "cursor": "Cursor", "copilot": "GitHub Copilot", "antigravity": "Antigravity",
    "windsurf": "Windsurf", "kilo": "Kilo Code", "grok": "Grok Build", "kimi": "Kimi Code",
    "qwen": "Qwen Code", "droid": "Factory Droid", "crush": "Crush", "cline": "Cline",
}

Kind = Literal["user", "assistant", "tool", "agent"]


@dataclass
class Item:
    """One step of a chat: words, a tool call with its result, or a sub-agent's own chat."""

    kind: Kind
    text: str = ""                       # words; for an agent, its name
    name: str = ""                       # the tool
    input: Any = None
    output: str = ""
    at: str | None = None
    files: list[str] = field(default_factory=list)      # names of attached files, images
    items: list[Item] = field(default_factory=list)     # what a sub-agent did
    seen: bool = False                   # read from the visible page, not from the data


@dataclass
class Head:
    """What a list of chats shows."""

    app: str
    id: str
    title: str
    updated: float                       # seconds since 1970
    place: str = ""                      # the project folder, when there is one

    @property
    def key(self) -> str:
        return f"{self.app}:{self.id}"

    def view(self) -> dict[str, str]:
        return {"chat": self.key, "app": APPS.get(self.app, self.app), "title": self.title,
                "updated": datetime.fromtimestamp(self.updated, UTC).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"), "project": self.place}


@dataclass
class Chat:
    head: Head
    items: list[Item]


def short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


# A chat that itself continues another one is called like that one.
_CONTINUED = re.compile(r'(?:This is my complete chat with [^"\n]{1,60} called "|The attached '
                        r'file is my complete chat “|Continue my chat “)(.{1,100}?)["”](?:\.| )')


def title_of(text: str) -> str:
    match = _CONTINUED.match(text)
    return short(match.group(1) if match else text)


def seconds(value: Any) -> float:
    """An ISO date, or seconds or milliseconds since 1970; 0 when unknown."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str):
        try:
            when = datetime.fromisoformat(value)
        except ValueError:
            return 0.0
        return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()
    return 0.0
