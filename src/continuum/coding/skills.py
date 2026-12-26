# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The person's skills, whichever app they were installed in (D-062). Read-only.

All coding agents share one form: a folder with a ``SKILL.md`` that starts with a name and a
description. Each looks only in its own places, so a chat that moves to another app would lose
the skills it worked with. This finds them all, for the MCP tool ``use_skill``. Nothing is
copied into another app, and only folders where an app itself looks for skills are read.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from continuum.chats.files import home

MAX_CHARS = 100_000
_HEADER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
# (app, folder under the person's home or the project)
FOLDERS = (("Claude Code", ".claude/skills"), ("shared", ".agents/skills"),
           ("Codex", ".codex/skills"), ("Cursor", ".cursor/skills"),
           ("Gemini CLI", ".gemini/skills"), ("Antigravity", ".gemini/antigravity/skills"),
           ("Antigravity", ".agent/skills"), ("OpenCode", ".opencode/skills"),
           ("Kilo Code", ".kilo/skills"), ("Grok Build", ".grok/skills"),
           ("Kimi Code", ".kimi-code/skills"), ("Qwen Code", ".qwen/skills"),
           ("Copilot", ".copilot/skills"), ("Copilot", ".github/skills"),
           ("Factory Droid", ".factory/skills"), ("Crush", ".crush/skills"),
           ("Cline", ".cline/skills"), ("Windsurf", ".windsurf/skills"),
           ("Kiro", ".kiro/skills"), ("Mistral Vibe", ".vibe/skills"))


def _files(project: Path | None) -> Iterator[tuple[str, Path]]:
    person = Path.home()
    for base in (project, person):
        if base is not None:
            for app, folder in FOLDERS:
                for path in sorted((base / folder).glob("*/SKILL.md")):
                    yield app, path
    config = home("XDG_CONFIG_HOME", ".config")
    for app, name in (("OpenCode", "opencode"), ("Kilo Code", "kilo"), ("Crush", "crush"),
                      ("Amp", "amp"), ("shared", "agents")):
        for path in sorted((config / name / "skills").glob("*/SKILL.md")):
            yield app, path
    for app, pattern in (("Claude Code plugin", ".claude/plugins/*/*/*/skills/*/SKILL.md"),
                         ("Claude Code plugin", ".claude/plugins/*/*/*/*/skills/*/SKILL.md"),
                         ("Codex plugin", ".codex/plugins/cache/*/*/*/skills/*/SKILL.md"),
                         ("Gemini CLI extension", ".gemini/extensions/*/skills/*/SKILL.md"),
                         ("Copilot plugin", ".copilot/installed-plugins/*/*/skills/*/SKILL.md")):
        # the newest version of a plugin first
        for path in sorted(person.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True):
            yield app, path


def _header(text: str) -> dict[str, Any]:
    match = _HEADER.match(text)
    try:
        found = yaml.safe_load(match.group(1)) if match else None
    except yaml.YAMLError:
        return {}
    return found if isinstance(found, dict) else {}


def find(project: str | None = None) -> dict[str, dict[str, Any]]:
    """name -> where it is and what it is for. The project's own come first."""
    out: dict[str, dict[str, Any]] = {}
    root = Path(project).expanduser() if project else None
    for app, path in _files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:MAX_CHARS]
        except OSError:
            continue
        header = _header(text)
        name = str(header.get("name") or path.parent.name)
        out.setdefault(name, {"name": name, "installed_in": app, "text": text, "path": path,
                              "description": " ".join(str(
                                  header.get("description") or "").split())[:300]})
    return out


def use(name: str = "", project: str | None = None) -> dict[str, Any]:
    """Without a name: every skill. With one: its instructions, and the files beside it."""
    found = find(project)
    if not name:
        return {"skills": [{k: s[k] for k in ("name", "description", "installed_in")}
                           for s in found.values()]}
    wanted = name.strip().lower()
    skill = next((s for n, s in found.items() if n.lower() == wanted), None) or next(
        (s for n, s in found.items() if n.lower().split(":")[-1] == wanted.split(":")[-1]), None)
    if skill is None:
        return {"error": "not_found", "message": f"no skill {name!r} on this computer",
                "skills": sorted(found)}
    folder = skill["path"].parent
    files = sorted(str(p.relative_to(folder)) for p in folder.rglob("*")
                   if p.is_file() and p.name != "SKILL.md" and ".git" not in p.parts)[:60]
    return {"name": skill["name"], "installed_in": skill["installed_in"],
            "folder": os.fspath(folder), "files": files, "instructions": skill["text"]}
