# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The AI apps that do the work: started without a window, with the person's own sign-in.

Each engine says how to start it, and how to read what it prints. All of them get the same
limits, in their own words: edit files inside the project, run local commands only where
the app can confine them, and nothing outside the project. An outside action is asked for
in the answer (a ``continuum-run`` block) or caught by Continuum's hook, and is run by
Continuum after a person agreed (worker.py)."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# What an agent may run where its app cannot confine commands: looking and testing.
LOCAL_COMMANDS = ("git status", "git diff", "git log", "git show", "git add", "git commit", "ls",
                  "pytest", "python -m pytest", "npm test", "npm run test", "npm run build",
                  "npm run lint", "pnpm test", "yarn test", "cargo test", "cargo build",
                  "cargo check", "go test", "go build", "go vet", "make test", "make check",
                  "ruff", "mypy", "tsc", "npx tsc", "npx vitest", "npx jest", "mvn test",
                  "gradle test", "./gradlew test", "dotnet test", "dotnet build")
REGISTRIES = ("registry.npmjs.org", "registry.yarnpkg.com", "pypi.org", "files.pythonhosted.org",
              "crates.io", "static.crates.io", "index.crates.io", "proxy.golang.org")

_LIMIT = re.compile(
    r"(?:usage|rate|session|weekly|daily|5.hour|spend\w*)[ -]limit|limit (?:reached|exceeded|will "
    r"reset)|hit your (?:\w+ )?limit|quota|too many requests|\b429\b|resource.exhausted|"
    r"insufficient (?:credits?|balance|funds)|overloaded|\b529\b|credit balance", re.I)
_SIGN_IN = re.compile(
    r"not (?:logged|signed) in|please (?:log|sign) in|run /login|/login\b|log ?in required|"
    r"authenticat\w+ (?:failed|required|error)|invalid api key|unauthorized|\b401\b|"
    r"(?:set an|invalid) auth method|no (?:providers?|credentials) (?:configured|found)|"
    r"api key (?:not|missing)|"
    r"must (?:specify|set)[^\n]{0,60}(?:api.?key|auth)|(?:token|session) (?:has )?expired", re.I)


@dataclass(frozen=True)
class Access:
    folder: str
    write: bool             # a project it may edit; False: a chat about no project
    scratch: str            # the chat's own empty folder


@dataclass(frozen=True)
class Engine:
    id: str
    name: str
    program: str
    sign_in: str
    argv: Callable[[Access], list[str]]
    environment: Callable[[Access], dict[str, str]]
    read: Callable[[Any, Reading], None]


class Reading:
    """What an engine printed, understood line by line while it runs."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.texts: list[str] = []
        self.final: str | None = None
        self.doing = ""
        self.errors: list[str] = []
        self.failed = False
        self.other: list[str] = []

    def line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            data = json.loads(line)
        except ValueError:
            data = None
        if isinstance(data, dict):
            self.engine.read(data, self)
        elif len(self.other) < 400:
            self.other.append(line[:2000])

    def said(self, text: Any, *, delta: bool = False) -> None:
        if isinstance(text, str) and text:
            if delta and self.texts:
                self.texts[-1] += text
            else:
                self.texts.append(text)

    @property
    def answer(self) -> str:
        return (self.final if self.final is not None else "\n\n".join(self.texts)).strip()

    def outcome(self, exit_code: int | None) -> tuple[str, str]:
        """(ok | limit | sign_in | error, why). Only a failed run is searched for the words
        of a limit: an answer may well be about rate limits."""
        if exit_code == 0 and not self.failed and self.answer:
            return "ok", ""
        why = "\n".join([*self.errors, *self.other[-40:],
                         *([self.answer] if self.failed or exit_code else [])]).strip()
        if _LIMIT.search(why):
            return "limit", why[-1500:]
        if _SIGN_IN.search(why):
            return "sign_in", why[-1500:]
        return "error", why[-1500:] or (f"it stopped with code {exit_code}" if exit_code
                                        else "it ended without an answer")


def _short(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("command", "file_path", "filePath", "path", "pattern", "query", "url"):
            if isinstance(value.get(key), str):
                return " ".join(value[key].split())[:160]
    return ""


def _read_claude(e: dict[str, Any], r: Reading) -> None:
    if e.get("type") == "assistant":
        message = e.get("message") if isinstance(e.get("message"), dict) else {}
        for part in (message or {}).get("content") or []:
            if part.get("type") == "text":
                r.said(part.get("text"))
            elif part.get("type") == "tool_use":
                r.doing = f"{part.get('name')} {_short(part.get('input'))}".strip()
    elif e.get("type") == "result":
        r.failed = bool(e.get("is_error"))
        if isinstance(e.get("result"), str):
            r.final = e["result"]
        r.errors += [str(x) for x in e.get("errors") or []]


def _read_codex(e: dict[str, Any], r: Reading) -> None:
    item = e.get("item") if isinstance(e.get("item"), dict) else {}
    kind = (item or {}).get("type")
    if e.get("type") == "item.completed" and kind == "agent_message":
        r.said(item.get("text"))                                       # type: ignore[union-attr]
        r.final = r.texts[-1] if r.texts else None
    elif e.get("type") in ("item.started", "item.completed") and kind:
        r.doing = f"{str(kind).replace('_', ' ')} {_short(item)}".strip()
    elif e.get("type") == "turn.failed":
        r.failed = True
        r.errors.append(json.dumps(e.get("error")))
    elif e.get("type") == "error":              # also printed for retries that then succeed
        r.errors.append(str(e.get("message") or e))


def _read_gemini(e: dict[str, Any], r: Reading) -> None:
    if e.get("type") == "message" and e.get("role") == "assistant":
        r.said(e.get("content"), delta=bool(e.get("delta")))
    elif e.get("type") == "tool_use":
        r.doing = f"{e.get('tool_name')} {_short(e.get('parameters'))}".strip()
    elif e.get("type") == "error":
        r.errors.append(str(e.get("message") or e))
    elif e.get("type") == "result" and e.get("status") not in (None, "success"):
        r.failed = True
        r.errors.append(json.dumps(e.get("error") or e))
    elif isinstance(e.get("error"), dict):
        r.failed = True
        r.errors.append(json.dumps(e["error"]))


def _read_opencode(e: dict[str, Any], r: Reading) -> None:
    part = e.get("part") if isinstance(e.get("part"), dict) else {}
    if e.get("type") == "text":
        r.said((part or {}).get("text"))
    elif e.get("type") == "tool_use":
        state = (part or {}).get("state")
        given = state.get("input") if isinstance(state, dict) else None
        r.doing = f"{(part or {}).get('tool')} {_short(given)}".strip()
    elif e.get("type") == "error":
        r.failed = True
        r.errors.append(json.dumps(e.get("error")))


def _claude_argv(a: Access) -> list[str]:
    argv = ["-p", "--output-format", "stream-json", "--verbose"]
    if not a.write:
        return [*argv, "--tools", "Read,Write,Edit,WebSearch,WebFetch", "--permission-mode",
                "acceptEdits", "--allowedTools", "WebSearch,WebFetch"]
    # where the sandbox is missing, only the commands listed here run
    settings = {"sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True,
                            "allowUnsandboxedCommands": False,
                            "network": {"allowedDomains": list(REGISTRIES)}}}
    allowed = [*(f"Bash({c}:*)" for c in LOCAL_COMMANDS), "WebSearch", "WebFetch"]
    return [*argv, "--permission-mode", "acceptEdits", "--settings", json.dumps(settings),
            "--allowedTools", ",".join(allowed)]


def _codex_argv(a: Access) -> list[str]:
    return ["exec", "--json", "--skip-git-repo-check", "--color", "never", "--sandbox",
            "workspace-write", "--web-search", "live", "-C", a.folder, "-"]


def _gemini_argv(a: Access) -> list[str]:
    return ["--output-format", "stream-json", "--approval-mode", "auto_edit", "--skip-trust",
            "--prompt", ""]


def _opencode_env(a: Access) -> dict[str, str]:
    shell: dict[str, str] = {"*": "deny"}
    if a.write:
        shell |= {f"{c}*": "allow" for c in LOCAL_COMMANDS}
        # a rule matches the whole line: nothing may be chained behind an allowed start
        shell |= {f"*{sign}*": "deny" for sign in (";", "&", "|", "`", "$(", ">", "\n")}
    return {"OPENCODE_PERMISSION": json.dumps({"bash": shell, "external_directory": "deny",
                                               "question": "deny"})}


def _none(a: Access) -> dict[str, str]:
    return {}


ENGINES: tuple[Engine, ...] = (
    Engine("claude", "Claude Code", "claude", "open a terminal, run: claude, then /login",
           _claude_argv, _none, _read_claude),
    Engine("codex", "Codex", "codex", "open a terminal and run: codex login",
           _codex_argv, _none, _read_codex),
    Engine("opencode", "OpenCode", "opencode", "open a terminal and run: opencode auth login",
           lambda a: ["run", "--format", "json"], _opencode_env, _read_opencode),
    Engine("gemini", "Gemini CLI", "gemini", "open a terminal, run: gemini, and sign in",
           _gemini_argv, _none, _read_gemini),
)
BY_ID = {e.id: e for e in ENGINES}


def program(engine: Engine, path: str | None = None) -> str | None:
    return shutil.which(engine.program, path=path)


def environment(engine: Engine, access: Access, report: Path) -> dict[str, str]:
    """The person's environment, without what belongs to an agent that may have started us."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION",
                                "CONTINUUM_DATABASE_URL"))}
    # the hook refuses outside actions of this run and writes them here
    # PWD: OpenCode believes it more than the folder it is really started in
    return {**env, "PWD": access.folder, **engine.environment(access),
            "CONTINUUM_JOB_REPORT": str(report)}
