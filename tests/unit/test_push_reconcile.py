# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Resolve only the same destination Git actually pushes to (local bare remotes)."""

import subprocess

import pytest

from continuum.coding import reconcile


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def push_repo(tmp_path):
    repo = tmp_path / "work"
    for name in ("origin", "publish", "override"):
        _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(tmp_path / f"{name}.git"))
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.test")
    (repo / "a.txt").write_text("one\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    for name in ("origin", "publish", "override"):
        _git(repo, "remote", "add", name, str(tmp_path / f"{name}.git"))
    _git(repo, "config", "branch.main.remote", "origin")
    _git(repo, "config", "branch.main.merge", "refs/heads/main")
    return repo


def test_instead_of_rewrites_fetch_and_push_identically(push_repo, tmp_path):
    _git(push_repo, "config", "remote.origin.url", "fixture:repository")
    _git(push_repo, "config", f"url.{tmp_path / 'origin.git'}.insteadOf", "fixture:repository")
    _git(push_repo, "push", "-q", "origin", "main")
    proof = reconcile.probe_push(push_repo, "git push origin main")
    assert proof is not None and "origin refs/heads/main" in proof["evidence"]


def test_push_instead_of_does_not_prove_a_different_fetch_destination(push_repo, tmp_path):
    _git(push_repo, "push", "-q", "origin", "main")
    _git(push_repo, "config", f"url.{tmp_path / 'publish.git'}.pushInsteadOf",
         str(tmp_path / "origin.git"))
    assert _git(push_repo, "ls-remote", "--heads", "publish") == ""
    assert reconcile.probe_push(push_repo, "git push origin main") is None


@pytest.mark.parametrize(("command", "mode", "tracking"), [
    ("git push", None, "main"),
    ("git push origin", "simple", "main"),
    ("git push", "current", "review"),
    ("git push origin", "upstream", "review"),
])
def test_implicit_refspec_matches_the_actual_pushed_branch(push_repo, command, mode, tracking):
    _git(push_repo, "config", "branch.main.merge", f"refs/heads/{tracking}")
    if mode:
        _git(push_repo, "config", "push.default", mode)
    assert reconcile.probe_push(push_repo, command) is None
    _git(push_repo, *command.split()[1:])
    proof = reconcile.probe_push(push_repo, command)
    destination = tracking if mode == "upstream" else "main"
    assert proof is not None and f"origin refs/heads/{destination}" in proof["evidence"]


@pytest.mark.parametrize("branch_override", [False, True])
def test_simple_triangular_push_uses_current_branch_and_remote_precedence(push_repo,
                                                                       branch_override):
    _git(push_repo, "config", "branch.main.merge", "refs/heads/review")
    _git(push_repo, "config", "remote.pushDefault", "publish")
    selected = "publish"
    if branch_override:
        _git(push_repo, "config", "branch.main.pushRemote", "override")
        selected = "override"
    _git(push_repo, "push")
    proof = reconcile.probe_push(push_repo, "git push")
    assert proof is not None and f"{selected} refs/heads/main" in proof["evidence"]
    assert _git(push_repo, "ls-remote", "--heads", selected, "refs/heads/review") == ""


def test_triangular_simple_never_uses_a_matching_upstream_branch_name(push_repo):
    _git(push_repo, "config", "branch.main.merge", "refs/heads/review")
    _git(push_repo, "config", "branch.main.pushRemote", "publish")
    _git(push_repo, "push", "-q", "publish", "main:review")
    assert reconcile.probe_push(push_repo, "git push") is None


def test_explicit_remote_wins_over_configured_push_remotes(push_repo):
    _git(push_repo, "config", "remote.pushDefault", "publish")
    _git(push_repo, "config", "branch.main.pushRemote", "override")
    _git(push_repo, "push", "origin")
    proof = reconcile.probe_push(push_repo, "git push origin")
    assert proof is not None and "origin refs/heads/main" in proof["evidence"]


def test_upstream_mode_rejects_a_different_push_remote(push_repo):
    _git(push_repo, "push", "-q", "publish", "main")
    _git(push_repo, "config", "branch.main.pushRemote", "publish")
    _git(push_repo, "config", "push.default", "upstream")
    assert reconcile.probe_push(push_repo, "git push") is None


@pytest.mark.parametrize(("setting", "value"), [
    ("push.default", "matching"), ("push.default", "nothing"),
    ("remote.origin.push", "main:review"),
    ("branch.main.merge", "refs/heads/review"),
])
def test_ambiguous_or_unsupported_default_rules_remain_unknown(push_repo, setting, value):
    _git(push_repo, "push", "-q", "origin", "main", "main:review")
    _git(push_repo, "config", setting, value)
    assert reconcile.probe_push(push_repo, "git push") is None
    assert reconcile.probe_push(push_repo, "git push origin") is None


def test_missing_tracking_and_multiple_tracking_refs_remain_unknown(push_repo):
    _git(push_repo, "push", "-q", "origin", "main")
    _git(push_repo, "config", "--unset", "branch.main.merge")
    assert reconcile.probe_push(push_repo, "git push") is None
    _git(push_repo, "config", "--add", "branch.main.merge", "refs/heads/main")
    _git(push_repo, "config", "--add", "branch.main.merge", "refs/heads/review")
    assert reconcile.probe_push(push_repo, "git push") is None


def test_default_target_config_read_failure_never_probes_a_remote(push_repo, monkeypatch):
    original = reconcile._git
    calls = []

    def fail_config_value(root, *args):
        calls.append(args)
        if args[:2] == ("config", "--get"):
            return None
        return original(root, *args)

    monkeypatch.setattr(reconcile, "_git", fail_config_value)
    assert reconcile.probe_push(push_repo, "git push") is None
    assert not any(args[0] == "ls-remote" for args in calls)


def test_config_inspection_failure_never_probes_a_remote(push_repo, monkeypatch):
    calls = []

    def unavailable(root, *args):
        calls.append(args)
        return None

    monkeypatch.setattr(reconcile, "_git", unavailable)
    assert reconcile.probe_push(push_repo, "git push origin main") is None
    assert calls == [("config", "--name-only", "--list")]
