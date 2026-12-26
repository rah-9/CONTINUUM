# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``continuum connect``: wire every AI app on this computer, once, for all projects (D-056).

It finds the installed apps and writes, in each app's *user-level* configuration, the MCP
server and (where the app has hooks) the capture hooks. There is nothing to choose and
nothing to add per repository. ``disconnect`` removes exactly what this wrote.

Rules every step follows:

* your other settings stay; a ``continuum`` server you customised yourself stays;
* a file that cannot be parsed (for example JSON with comments) is reported, never touched;
* one app's problem never stops the others; files are replaced atomically;
* commands use the absolute path, because apps opened from a dock have no shell ``PATH``;
* hook commands end in ``--user``: that marks them as ours, and lets a call that a
  repository's own hooks also report be recorded once (``hooks.main``).
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from continuum.coding.install import (
    APP_HOOKS,
    CURSOR_EVENTS,
    HOOK_TIMEOUT,
    add_flat_hooks,
    add_hooks,
    managed,
    unmanaged,
)

COPILOT_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                  "SubagentStop", "PreCompact", "Stop")
ANTIGRAVITY_RULES = """\
At the start of every chat about a repository, call the `continuum` MCP tool
`coding_resume(repo_path, agent=<your model id>)` and continue from the brief it returns;
if it reports no session, call `coding_start` with the goal."""
_OURS = re.compile(r'^"?(?:[^"]*[/\\])?continuum(?:\.exe)?"? hook [a-z-]+ '
                   r'(?:--event \w+ )?--user$')
CODEX_TABLE = re.compile(r"\n?# continuum:begin\n.*?# continuum:end\n", re.S)

Json = dict[str, Any]


class Skip(Exception):
    """This app was left as it is; the message says why and what to do."""


@dataclass(frozen=True)
class App:
    name: str
    found: Callable[[], bool]
    wire: Callable[[str | None], str | None]    # command, or None to remove; returns a note
    memory: str                                 # what the person gets in this app


FULL = "memory in every new chat, work recorded automatically"
TOOLS = "memory through its tools (this app has no recording hooks we support)"
CONTINUE = '; "Continue a chat" '           # chats from other AI apps (D-059)


def _home(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default).expanduser()


def _app_data(name: str) -> Path:
    """Where desktop apps keep their settings on this operating system."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / name
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / name
    return _home("XDG_CONFIG_HOME", ".config") / name


def _has(*programs: str) -> bool:
    return any(shutil.which(p) for p in programs)


# ---- files ------------------------------------------------------------------------------

def _write(path: Path, text: str) -> None:
    """Replace a file atomically, keeping its permissions; a symlink stays a symlink."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _edit_json(path: Path, change: Callable[[Json], None]) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise Skip(f"{path} has comments or is not valid JSON; not touched") from exc
    if not isinstance(data, dict):
        raise Skip(f"{path} is not a JSON object; not touched")
    before = copy.deepcopy(data)
    try:
        change(data)
    except (AttributeError, TypeError) as exc:
        raise Skip(f"{path} has an unexpected structure; not touched") from exc
    if data != before:                          # the order of keys is not a change
        _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _is_our_server(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("args") == ["mcp"] and Path(
        str(entry.get("command", "")).replace("\\", "/")).name in ("continuum", "continuum.exe")


def _server(path: Path, command: str | None, *, key: str = "mcpServers",
            extra: Json | None = None) -> None:
    """Add, refresh or remove the MCP server in an app's JSON configuration."""
    if command is None and not path.exists():
        return

    def change(data: Json) -> None:
        servers = data.setdefault(key, {})
        current = servers.get("continuum")
        if current is not None and not _is_our_server(current):
            return                                       # the person's own definition
        if command is None:
            servers.pop("continuum", None)
            if not servers:
                del data[key]
        else:
            servers["continuum"] = {**(extra or {}), **(current or {}),
                                    "command": command, "args": ["mcp"]}

    _edit_json(path, change)


def _drop_our_hooks(data: Json) -> None:
    hooks = data.get("hooks", {})
    for event in list(hooks):
        kept = []
        for entry in hooks[event]:
            if "hooks" in entry:                         # a group of handlers
                inner = [h for h in entry["hooks"] if not _OURS.match(str(h.get("command")))]
                if not inner:
                    continue
                entry = {**entry, "hooks": inner}
            elif _OURS.match(str(entry.get("command"))):
                continue
            kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if "hooks" in data and not hooks:
        del data["hooks"]


def _hooks(path: Path, add: Callable[[Json], Any] | None) -> None:
    """Replace our hooks (an older path may be recorded), or only remove them."""
    if add is None and not path.exists():
        return

    def change(data: Json) -> None:
        _drop_our_hooks(data)
        if add is not None:
            add(data)

    _edit_json(path, change)


def hook_command(command: str, app: str, event: str = "") -> str:
    # forward slashes and no needless quotes: valid in sh, cmd and PowerShell alike
    path = command.replace("\\", "/") if os.name == "nt" else command
    return (f'"{path}"' if re.search(r"[^\w@%+=:,./-]", path) else path) + f" hook {app} " + (
        f"--event {event} " if event else "") + "--user"


def _grouped(app: str, name: str, command: str | None) -> Callable[[Json], Any] | None:
    if command is None:
        return None
    spec = {**APP_HOOKS[app], "command": hook_command(command, name)}
    return lambda data: add_hooks(data, spec)


# ---- the apps ---------------------------------------------------------------------------

def _claude_code(command: str | None) -> None:
    folder = _home("CLAUDE_CONFIG_DIR", ".claude")
    _hooks(folder / "settings.json", _grouped("claude", "claude-code", command))
    state = folder / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR") \
        else Path.home() / ".claude.json"
    _server(state, command, extra={"type": "stdio"})


def _codex(command: str | None) -> str | None:
    folder = _home("CODEX_HOME", ".codex")
    path = folder / "config.toml"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    text = CODEX_TABLE.sub("", old)
    try:
        servers = tomllib.loads(text).get("mcp_servers", {})
        if command is not None and "continuum" not in servers:
            text += ("" if not text or text.endswith("\n") else "\n") + (
                "\n# continuum:begin\n[mcp_servers.continuum]\n"
                f"command = {json.dumps(command)}\nargs = [\"mcp\"]\n# continuum:end\n")
            tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise Skip(f"{path} cannot be extended safely; not touched") from exc
    if text != old:
        _write(path, text)
    _hooks(folder / "hooks.json", _grouped("codex", "codex", command))
    return None if command is None else ("Codex asks you once to trust new hooks: open it, "
                                         "type /hooks and approve Continuum's")


def _gemini(command: str | None) -> None:
    path = Path.home() / ".gemini" / "settings.json"
    _hooks(path, _grouped("gemini", "gemini-cli", command))
    _server(path, command)


def _cursor(command: str | None) -> None:
    folder = Path.home() / ".cursor"
    _server(folder / "mcp.json", command)
    _hooks(folder / "hooks.json", None if command is None else lambda data: add_flat_hooks(
        data, CURSOR_EVENTS, hook_command(command, "cursor")))


def _opencode(command: str | None) -> None:
    path = _home("XDG_CONFIG_HOME", ".config") / "opencode" / "plugins" / "continuum.js"
    if command is None:
        path.unlink(missing_ok=True)
        return
    source = resources.files("continuum.coding").joinpath("opencode_plugin.js").read_text(
        encoding="utf-8")
    _write(path, source.replace('"__CONTINUUM_COMMAND__"', json.dumps(command)))


def _antigravity(command: str | None) -> None:
    folder = Path.home() / ".gemini" / "config"
    _server(folder / "mcp_config.json", command)
    rules = Path.home() / ".gemini" / "GEMINI.md"
    old = rules.read_text(encoding="utf-8") if rules.exists() else ""
    new = unmanaged(old) if command is None else managed(old, ANTIGRAVITY_RULES)
    if new != old and new:
        _write(rules, new)
    elif new != old:                                    # it held nothing but our block
        rules.unlink()

    def change(data: Json) -> None:
        data.pop("continuum", None)                      # our own named group of hooks
        if command is None:
            return

        def handler(event: str) -> Json:
            return {"type": "command", "timeout": HOOK_TIMEOUT,
                    "command": hook_command(command, "antigravity", event)}

        data["continuum"] = {
            "enabled": True,
            **{e: [{"matcher": "*", "hooks": [handler(e)]}]
               for e in ("PreToolUse", "PostToolUse")},
            "Stop": [handler("Stop")]}

    if command is not None or (folder / "hooks.json").exists():
        _edit_json(folder / "hooks.json", change)


def _vscode(command: str | None) -> None:
    _server(_app_data("Code") / "User" / "mcp.json", command, key="servers",
            extra={"type": "stdio"})
    path = _home("COPILOT_HOME", ".copilot") / "hooks" / "continuum.json"
    if command is None:
        path.unlink(missing_ok=True)
        return
    handler = {"type": "command", "command": hook_command(command, "copilot"),
               "timeout": HOOK_TIMEOUT}
    _write(path, json.dumps({"version": 1, "hooks": {e: [handler] for e in COPILOT_EVENTS}},
                            indent=2) + "\n")


def _windsurf(command: str | None) -> None:
    _server(Path.home() / ".codeium" / "windsurf" / "mcp_config.json", command)


def _claude_desktop(command: str | None) -> None:
    _server(_app_data("Claude") / "claude_desktop_config.json", command)


def apps() -> list[App]:
    home = Path.home()
    return [
        App("Claude Code", lambda: _has("claude") or _home("CLAUDE_CONFIG_DIR",
                                                           ".claude").is_dir(),
            _claude_code, FULL),
        # ChatGPT's desktop app reads Codex's settings
        App("ChatGPT desktop app and Codex", lambda: _has("codex") or _home(
            "CODEX_HOME", ".codex").is_dir() or Path("/Applications/ChatGPT.app").exists(),
            _codex, FULL + CONTINUE + "in the ChatGPT app's sidebar"),
        App("Cursor", lambda: _has("cursor", "cursor-agent") or (home / ".cursor").is_dir(),
            _cursor, FULL),
        App("Gemini CLI", lambda: _has("gemini") or (home / ".gemini/settings.json").exists(),
            _gemini, FULL),
        App("OpenCode", lambda: _has("opencode") or (
            _home("XDG_CONFIG_HOME", ".config") / "opencode").is_dir(), _opencode, FULL),
        App("Antigravity", lambda: _has("agy", "antigravity") or any(
            (home / ".gemini" / d).is_dir() for d in ("antigravity", "antigravity-cli")),
            _antigravity, "memory through its tools, tool calls recorded"),
        App("VS Code", lambda: _has("code") or _app_data("Code").is_dir(), _vscode, FULL),
        App("Windsurf", lambda: (home / ".codeium/windsurf").is_dir(), _windsurf, TOOLS),
        App("Claude Desktop", lambda: _app_data("Claude").is_dir(), _claude_desktop,
            TOOLS + CONTINUE + "in the + menu"),
    ]


def command_path() -> str:
    """The installed ``continuum`` program, as an absolute path that will still exist."""
    beside = Path(sys.executable).with_name("continuum" + (".exe" if os.name == "nt" else ""))
    found = shutil.which("continuum") or (str(beside) if beside.exists() else None)
    if found is None:
        raise ValueError("the continuum program is not installed; see INSTALL.md")
    real = Path(found).resolve().as_posix()
    if "/uv/archive-v" in real or "/uv/environments-v" in real:
        raise ValueError("this is a temporary copy (uvx); install it first: "
                         "uv tool install \"git+https://github.com/rah-9/CONTINUUM\"")
    return os.path.abspath(found)


def run(command: str | None) -> list[dict[str, Any]]:
    """Connect (or, with ``None``, disconnect) every app; one result per app."""
    results = []
    for app in apps():
        # disconnecting visits every app: one may have been uninstalled since
        if command is not None and not app.found():
            continue
        result: dict[str, Any] = {"app": app.name, "ok": True, "gives": app.memory}
        try:
            result["note"] = app.wire(command)
        except (Skip, OSError, ValueError) as exc:
            result |= {"ok": False, "note": str(exc)}
        results.append(result)
    return results
