# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Turning an unknown outcome into a known one with a read-only probe (D-047).

A call that could act outside the repository and lost its result blocks new external
calls until its outcome is known (D-042, AGENTS.md invariants 5 and 8). For some calls
the outside world can be *asked*, without repeating anything:

* ``git push``: ``git ls-remote`` reads the remote's branch. If it points at exactly the
  commit the push sent, the push took effect: **applied**, with the remote's answer as
  evidence, and the block lifts by itself.

A probe only ever proves presence. A remote that does not (yet) show the commit is not
proof that the push failed (a lagging mirror, a different commit pushed since, a
rejected-then-retried push), so the outcome stays unknown and a person decides, as
before (AGENTS.md invariant 5: "not found" from a lagging query is not absence proof).

Probes run in the background drainer, never on a hook's hot path, with a timeout and
without prompting for credentials. Their arguments come from the recorded command, so
each one is validated (no option injection) and git runs without a shell.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

PROBE_TIMEOUT = 15.0
_SAFE = re.compile(r"^[\w./:@+~-]+$")
_PUSH_FLAGS = frozenset({"-u", "--set-upstream", "-f", "--force", "--force-with-lease",
                         "--force-if-includes", "--atomic", "--no-atomic", "-q", "--quiet",
                         "-v", "--verbose", "--porcelain", "--progress", "--no-progress",
                         "--thin", "--no-thin", "--verify", "--no-verify"})


def push_targets(command: str) -> tuple[str | None, list[tuple[str, str]]] | None:
    """``(remote, [(local ref, remote branch)])`` of a plain ``git push``; None when the
    command is not a single plain invocation with allowlisted target-preserving flags.
    Repository/config overrides, wrappers, compound commands and unmodeled flags fail
    closed. Missing remote/refspecs are returned for later configuration resolution."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return None
    # A shell wrapper, environment prefix or compound command can change the target
    # or contain additional effects. Proving one push cannot resolve the whole call.
    if "\n" in command or len(words) < 2 or words[0].rsplit("/", 1)[-1] != "git" \
            or words[1] != "push" or any(
                word and all(c in "();<>|&" for c in word) for word in words):
        return None
    positional: list[str] = []
    for arg in words[2:]:
        if arg in _PUSH_FLAGS or arg.startswith("--force-with-lease="):
            continue
        if arg.startswith("-"):
            return None
        positional.append(arg)
    remote = positional[0] if positional else None
    refs: list[tuple[str, str]] = []
    for spec in positional[1:]:
        spec = spec.lstrip("+")
        src, _, dst = spec.partition(":")
        if not src:
            return None                                      # ":branch" deletes
        refs.append((src, (dst or src).removeprefix("refs/heads/")))
    return remote, refs


def _git(root: Path, *args: str, timeout: float = PROBE_TIMEOUT) -> str | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "",
           "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never"}
    try:
        out = subprocess.run(["git", "-C", str(root), *args],  # noqa: S603, S607
                             capture_output=True, timeout=timeout, check=False, env=env,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else None


class _AmbiguousTarget(Exception):
    """Configuration is unavailable, multivalued or not supported for push proof."""


def _config_key(key: str) -> str:
    # Section and variable names ignore case; subsection/remote/branch names do not.
    parts = key.split(".")
    return ".".join([parts[0].lower(), *parts[1:-1], parts[-1].lower()])


def _config_value(root: Path, keys: list[str], key: str) -> str | None:
    count = keys.count(_config_key(key))
    if not count:
        return None
    if count != 1:
        raise _AmbiguousTarget
    value = _git(root, "config", "--get", key)
    if value is None:
        raise _AmbiguousTarget
    value = value.removesuffix("\n")
    if not value or "\n" in value:
        raise _AmbiguousTarget
    return value


def _default_target(root: Path, keys: list[str], remote: str | None
                    ) -> tuple[str, list[tuple[str, str]]]:
    """Resolve a single current/simple/upstream branch, never a matching push or map."""
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if branch is None or not (branch := branch.strip()):
        raise _AmbiguousTarget
    prefix = f"branch.{branch}"
    upstream_remote = _config_value(root, keys, f"{prefix}.remote")
    if remote is None:
        remote = (_config_value(root, keys, f"{prefix}.pushRemote")
                  or _config_value(root, keys, "remote.pushDefault") or upstream_remote)
    if remote is None or _config_key(f"remote.{remote}.push") in keys:
        raise _AmbiguousTarget
    mode = _config_value(root, keys, "push.default") or "simple"
    destination = branch
    if mode in ("simple", "upstream"):
        tracking = _config_value(root, keys, f"{prefix}.merge")
        if upstream_remote is None or tracking is None or not tracking.startswith("refs/heads/"):
            raise _AmbiguousTarget
        upstream_branch = tracking.removeprefix("refs/heads/")
        if mode == "upstream":
            if remote != upstream_remote:
                raise _AmbiguousTarget
            destination = upstream_branch
        elif remote == upstream_remote and upstream_branch != branch:
            raise _AmbiguousTarget
        # simple pushes to the current branch on a different (triangular) remote.
    elif mode != "current":
        raise _AmbiguousTarget
    return remote, [(branch, destination)]


def probe_push(root: str | Path, command: str,
               pushed: dict[str, str] | None = None) -> dict[str, Any] | None:
    """Evidence that a ``git push`` took effect, or None (still unknown).

    ``pushed``: the commit each local ref pointed at when the push ran, if recorded;
    otherwise the ref's current commit (a later commit makes the comparison fail, which
    keeps the outcome unknown: never a false "applied")."""
    root = Path(root)
    found = push_targets(command)
    if found is None:
        return None
    remote, refs = found
    config = _git(root, "config", "--name-only", "--list")
    if config is None:
        return None
    keys = [_config_key(key) for key in config.splitlines()]
    if not refs:
        try:
            remote, refs = _default_target(root, keys, remote)
        except _AmbiguousTarget:
            return None
    if remote is None or not _SAFE.match(remote) or remote.startswith("-") or any(
            not _SAFE.match(r) or r.startswith("-") for pair in refs for r in pair):
        return None
    # A remote with several URLs pushes to all of them, while ls-remote reads one.
    if keys.count(_config_key(f"remote.{remote}.url")) > 1 or any(re.fullmatch(
            r"url\..*\.pushinsteadof|remote\..*\.(?:pushurl|mirror|receivepack)|"
            r"push\.(?:followtags|pushoption)", key, re.I) for key in keys):
        return None                                       # fetch URL is not push proof
    evidence = []
    for src, dst in refs:
        local = (pushed or {}).get(src) or (_git(root, "rev-parse", "--verify", "--quiet",
                                                 f"{src}^{{commit}}") or "").strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", local):
            return None
        answer = _git(root, "ls-remote", "--heads", remote, f"refs/heads/{dst}")
        if answer is None:
            return None                                    # offline, no access: unknown
        remote_sha = answer.split()[0] if answer.strip() else ""
        if remote_sha != local:
            return None                                    # not shown: still unknown
        evidence.append(f"{remote} refs/heads/{dst} = {local[:12]}")
    return {"outcome": "applied", "probe": "git ls-remote",
            "evidence": "; ".join(evidence)}
