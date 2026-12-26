# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``continuum coding setup``: wire one *repository* for everyone who works in it.

A person's own apps are connected once, for every repository, by ``continuum connect``
(``connect.py``). This command is for teams and cloud containers, where the wiring has to
travel with the repository. Both may be present: a call reported by both is kept once.

Writes only project files, idempotently (re-running changes nothing):

* ``AGENTS.md``: the agent rules between markers (Codex, Cursor, Gemini CLI, most agents
  read it). An existing marked block is replaced; the rest of the file is kept.
* ``CLAUDE.md``: a marked line importing ``@AGENTS.md`` (Claude Code reads CLAUDE.md),
  unless it already imports it.
* ``.claude/settings.json``: Claude Code hooks (capture the conversation; show the brief
  at session start), merged with existing hooks.
* ``.mcp.json``: the ``continuum`` MCP server for Claude Code, if absent.
* ``.codex/hooks.json``, ``.gemini/settings.json``, ``.cursor/hooks.json``: the same
  capture hooks for Codex, Gemini CLI and Cursor, merged with existing hooks (each app's
  own events, timeout units and matcher syntax).

``teardown`` removes the managed blocks and exact generated hook/server definitions.
Both operations validate every affected file before changing any. User-level files
(``~/.codex/config.toml``) are never edited. No database access is needed.
"""

from __future__ import annotations

import copy
import json
from importlib import resources
from pathlib import Path
from typing import Any

BEGIN = "<!-- continuum:begin (managed by `continuum coding setup`) -->"
END = "<!-- continuum:end -->"
HOOK_COMMAND = "continuum hook claude-code"
CLAUDE_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                      "PostToolUseFailure", "SubagentStop", "PreCompact", "PostCompact",
                      "Stop", "SessionEnd")
TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure"})
HOOK_TIMEOUT = 15

CODEX_SNIPPET = """\
# ~/.codex/config.toml  (Windows: %USERPROFILE%\\.codex\\config.toml)
[mcp_servers.continuum]
command = "continuum"
args = ["mcp"]

# Capture hooks are in the repository's .codex/hooks.json (trust them once with /hooks).
# Only for a Codex without hooks: a top-level `notify` captures the chat (no tool calls).
# notify = ["continuum", "hook", "codex"]
"""

# Each app's events (its own names), which of them take a tool matcher, the matcher that
# means "every tool", and the timeout in the app's unit.
APP_HOOKS: dict[str, dict[str, Any]] = {
    "claude": {
        "file": ".claude/settings.json", "command": HOOK_COMMAND,
        "events": CLAUDE_HOOK_EVENTS, "tool_events": TOOL_EVENTS, "matcher": "*",
        "timeout": HOOK_TIMEOUT, "extra": {},
    },
    "codex": {
        "file": ".codex/hooks.json", "command": "continuum hook codex",
        "events": ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                   "SubagentStop", "PreCompact", "PostCompact", "Stop", "SessionEnd"),
        "tool_events": {"PreToolUse", "PostToolUse"}, "matcher": "*", "timeout": 15,
        # the brief is a few thousand tokens: above Codex's default context limit
        "extra": {"SessionStart": {"additionalContextLimit": 6000}},
    },
    "gemini": {
        "file": ".gemini/settings.json", "command": "continuum hook gemini-cli",
        "events": ("SessionStart", "BeforeAgent", "BeforeTool", "AfterTool", "AfterAgent",
                   "PreCompress", "SessionEnd"),
        "tool_events": {"BeforeTool", "AfterTool"}, "matcher": ".*",
        "timeout": 15_000,                      # Gemini CLI: milliseconds
        "extra": {},
    },
}
# Grok Build, Kimi Code, Qwen Code and Factory Droid took over Claude Code's hooks
COMPATIBLE_HOOKS = {**APP_HOOKS["claude"], "events": tuple(
    e for e in CLAUDE_HOOK_EVENTS if e != "PostCompact")}
CURSOR_EVENTS = ("sessionStart", "beforeSubmitPrompt", "preToolUse", "postToolUse",
                 "postToolUseFailure", "subagentStop", "preCompact", "afterAgentResponse",
                 "stop", "sessionEnd")
CURSOR_COMMAND = "continuum hook cursor"


def agent_rules() -> str:
    return resources.files("continuum.coding").joinpath("agent_rules.md").read_text(
        encoding="utf-8")


def managed(existing: str, block: str) -> str:
    """Replace the managed block, or append it; the rest of the file is untouched."""
    _validate_markers(existing)
    body = f"{BEGIN}\n{block.strip()}\n{END}"
    if BEGIN in existing:
        head, rest = existing.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        return head + body + tail
    sep = "" if not existing or existing.endswith("\n") else "\n"
    return existing + sep + body + "\n"


def _validate_markers(text: str) -> None:
    begin, end = text.count(BEGIN), text.count(END)
    if begin == end == 0 and "<!-- continuum:begin" not in text \
            and "<!-- continuum:end" not in text:
        return
    if begin != 1 or end != 1 or text.index(BEGIN) > text.index(END) \
            or text.count("<!-- continuum:begin") != 1 \
            or text.count("<!-- continuum:end") != 1:
        raise ValueError("malformed Continuum managed markers; fix them before setup/teardown")


def unmanaged(text: str) -> str:
    _validate_markers(text)
    if BEGIN not in text:
        return text
    head, rest = text.split(BEGIN, 1)
    tail = rest.split(END, 1)[1]
    return head + (tail[1:] if tail.startswith("\n") else tail)


def add_hooks(existing: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Claude Code's hook groups (Codex and Gemini CLI share the shape), merged."""
    hooks = existing.setdefault("hooks", {})
    for event in spec["events"]:
        groups = hooks.setdefault(event, [])
        if any(spec["command"] == h.get("command") and h.get("type") == "command"
               for g in groups if isinstance(g, dict)
               for h in g.get("hooks", []) if isinstance(h, dict)):
            continue
        handler = {"type": "command", "command": spec["command"],
                   "timeout": spec["timeout"], **spec["extra"].get(event, {})}
        group: dict[str, Any] = {"hooks": [handler]}
        if event in spec["tool_events"]:
            group = {"matcher": spec["matcher"], **group}
        groups.append(group)
    return existing


def add_flat_hooks(existing: dict[str, Any], events: tuple[str, ...], command: str
                   ) -> dict[str, Any]:
    """A plain list of handlers per event (Cursor, VS Code / Copilot), merged."""
    existing.setdefault("version", 1)
    hooks = existing.setdefault("hooks", {})
    for event in events:
        entries = hooks.setdefault(event, [])
        if not any(h.get("command") == command for h in entries if isinstance(h, dict)):
            entries.append({"command": command, "timeout": HOOK_TIMEOUT})
    return existing


JSON_FILES = (*(s["file"] for s in APP_HOOKS.values()),
              ".cursor/hooks.json", ".mcp.json")
MANAGED_FILES = ("AGENTS.md", "CLAUDE.md", *JSON_FILES)


def _validate_config(name: str, data: dict[str, Any]) -> None:
    if name == ".mcp.json":
        servers = data.get("mcpServers", {})
        if not isinstance(servers, dict) or any(not isinstance(s, dict)
                                                for s in servers.values()):
            raise ValueError(f"{name}: mcpServers must be an object of server objects")
        return
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{name}: hooks must be an object")
    for event, entries in hooks.items():
        if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
            raise ValueError(f"{name}: hooks.{event} must be a list of objects")
        handlers = entries
        if name != ".cursor/hooks.json":
            handlers = []
            for group in entries:
                nested = group.get("hooks", [])
                if not isinstance(nested, list) or any(not isinstance(h, dict) for h in nested):
                    raise ValueError(f"{name}: hooks.{event} handlers must be a list of objects")
                handlers.extend(nested)
        if any("command" in h and not isinstance(h["command"], str) for h in handlers):
            raise ValueError(f"{name}: hook commands must be strings")


def _preflight(repo: str) -> tuple[Path, dict[str, str | None], dict[str, dict[str, Any]]]:
    root = Path(repo).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"{repo} is not a directory")
    originals: dict[str, str | None] = {}
    configs: dict[str, dict[str, Any]] = {}
    for name in MANAGED_FILES:
        path = root / name
        if not path.resolve().is_relative_to(root):
            raise ValueError(f"{name}: resolves outside the repository")
        if path.is_symlink():
            raise ValueError(f"{name}: managed files must not be symlinks")
        if any(parent.exists() and not parent.is_dir()
               for parent in path.parents if parent != root and parent.is_relative_to(root)):
            raise ValueError(f"{name}: parent is not a directory")
        text = path.read_text(encoding="utf-8") if path.exists() else None
        originals[name] = text
        if name in JSON_FILES:
            data = json.loads(text) if text is not None else {}
            if not isinstance(data, dict):
                raise ValueError(f"{name} is not a JSON object; fix it first")
            _validate_config(name, data)
            configs[name] = data
        elif text is not None:
            _validate_markers(text)
    return root, originals, configs


def _apply(root: Path, originals: dict[str, str | None], plan: dict[str, str | None], *,
           dry_run: bool) -> dict[str, str]:
    files: dict[str, str] = {}
    for name, text in plan.items():
        old = originals[name]
        if old == text:
            files[name] = "unchanged"
            continue
        files[name] = "removed" if text is None else "created" if old is None else "updated"
        if not dry_run:
            path = root / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
    return files


def setup(repo: str, *, dry_run: bool = False) -> dict[str, Any]:
    root, originals, configs = _preflight(repo)
    plan: dict[str, str | None] = {}
    plan["AGENTS.md"] = managed(originals["AGENTS.md"] or "", agent_rules())
    old = originals["CLAUDE.md"] or ""
    if "@AGENTS.md" in old and BEGIN not in old:
        plan["CLAUDE.md"] = old
    else:
        plan["CLAUDE.md"] = managed(old, "Continuum rules for every model and chat: @AGENTS.md")
    for spec in APP_HOOKS.values():
        configs[spec["file"]] = add_hooks(configs[spec["file"]], spec)
    configs[".cursor/hooks.json"] = add_flat_hooks(
        configs[".cursor/hooks.json"], CURSOR_EVENTS, CURSOR_COMMAND)
    configs[".mcp.json"].setdefault("mcpServers", {}).setdefault(
        "continuum", {"command": "continuum", "args": ["mcp"]})
    for name, data in configs.items():
        plan[name] = json.dumps(data, indent=2) + "\n"
    files = _apply(root, originals, plan, dry_run=dry_run)
    if "@AGENTS.md" in old and BEGIN not in old:
        files["CLAUDE.md"] = "unchanged (already imports AGENTS.md)"
    return {
        "repo": str(root), "dry_run": dry_run, "files": files,
        "codex": {"add_to_user_config": CODEX_SNIPPET,
                  "why": "Codex reads AGENTS.md and .codex/hooks.json (written above; "
                         "trust the hooks once with /hooks); the MCP server lives in the "
                         "user's own config, which setup never edits"},
        "next": ["a human registers checks: continuum coding checks add . tests --actor "
                 "<you> -- <test command>",
                 "commit AGENTS.md, CLAUDE.md, .claude/settings.json, .codex/hooks.json, "
                 ".gemini/settings.json, .cursor/hooks.json and .mcp.json so every checkout "
                 "(and cloud container) gets the same behaviour"],
    }


def _remove_hooks(data: dict[str, Any], events: tuple[str, ...], command: str,
                  timeout: int, *, tool_events: set[str] | frozenset[str],
                  matcher: str, extra: dict[str, Any]) -> None:
    hooks = data.get("hooks", {})
    changed = False
    for event in events:
        groups = hooks.get(event, [])
        handler = {"type": "command", "command": command, "timeout": timeout,
                   **extra.get(event, {})}
        owned: dict[str, Any] = {"hooks": [handler]}
        if event in tool_events:
            owned["matcher"] = matcher
        remaining = []
        for group in groups:
            if group == owned:
                changed = True
                continue
            kept = [h for h in group.get("hooks", []) if h != handler]
            if kept != group.get("hooks", []):
                changed = True
                group = {**group, "hooks": kept}
            remaining.append(group)
        if remaining != groups:
            if remaining:
                hooks[event] = remaining
            else:
                hooks.pop(event, None)
    if changed and not hooks:
        data.pop("hooks", None)


def _remove_cursor(data: dict[str, Any]) -> None:
    hooks = data.get("hooks", {})
    changed = False
    handler = {"command": CURSOR_COMMAND, "timeout": HOOK_TIMEOUT}
    for event in CURSOR_EVENTS:
        entries = hooks.get(event, [])
        kept = [h for h in entries if h != handler]
        if entries != kept:
            changed = True
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event, None)
    if changed and not hooks:
        data.pop("hooks", None)
        if data == {"version": 1}:
            data.clear()


def teardown(repo: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Remove only the project's managed rules and exact generated hook/server entries.

    Custom commands, server definitions, user configuration and durable history stay.
    No user-level files, database or model services are accessed.
    """
    root, originals, configs = _preflight(repo)
    before = copy.deepcopy(configs)
    plan: dict[str, str | None] = {}
    for name in ("AGENTS.md", "CLAUDE.md"):
        old = originals[name]
        if old is not None and BEGIN in old:
            text = unmanaged(old)
            plan[name] = text if text else None
        else:
            plan[name] = old
    for spec in APP_HOOKS.values():
        _remove_hooks(configs[spec["file"]], spec["events"], spec["command"], spec["timeout"],
                      tool_events=spec["tool_events"], matcher=spec["matcher"], extra=spec["extra"])
    _remove_cursor(configs[".cursor/hooks.json"])
    mcp = configs[".mcp.json"]
    servers = mcp.get("mcpServers", {})
    if servers.get("continuum") == {"command": "continuum", "args": ["mcp"]}:
        del servers["continuum"]
        if not servers:
            mcp.pop("mcpServers")
    for name, data in configs.items():
        plan[name] = originals[name] if data == before[name] else (
            json.dumps(data, indent=2) + "\n" if data else None)
    return {"repo": str(root), "dry_run": dry_run,
            "files": _apply(root, originals, plan, dry_run=dry_run),
            "next": ["customized project entries stay; review them before removing the binary",
                     "remove any manually configured user-level MCP server or plugin separately",
                     "history and PostgreSQL data are unchanged; run coding setup to reconnect"]}
