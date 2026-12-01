# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Project wiring is reversible; validation failures never leave a partial install."""

import json
from pathlib import Path

import pytest

from continuum.coding import install


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("operation", ["setup", "teardown"])
@pytest.mark.parametrize("invalid", ["{broken", '{"mcpServers": []}'])
def test_invalid_last_config_leaves_every_file_untouched(tmp_path, operation, invalid):
    (tmp_path / "AGENTS.md").write_text("User instructions.\n")
    install.setup(str(tmp_path))
    (tmp_path / ".mcp.json").write_text(invalid)
    before = _files(tmp_path)
    with pytest.raises(ValueError):
        getattr(install, operation)(str(tmp_path))
    assert _files(tmp_path) == before


def test_setup_validates_before_creating_any_files(tmp_path):
    (tmp_path / ".mcp.json").write_text("{broken")
    before = _files(tmp_path)
    with pytest.raises(ValueError):
        install.setup(str(tmp_path))
    assert _files(tmp_path) == before


@pytest.mark.parametrize("operation", ["setup", "teardown"])
@pytest.mark.parametrize("text", [install.BEGIN, install.END,
                                  install.END + "\n" + install.BEGIN,
                                  install.BEGIN + install.BEGIN + install.END,
                                  "<!-- continuum:begin malformed -->"])
def test_malformed_managed_blocks_are_refused_without_writes(tmp_path, operation, text):
    (tmp_path / "CLAUDE.md").write_text(text)
    before = _files(tmp_path)
    with pytest.raises(ValueError, match="marker"):
        getattr(install, operation)(str(tmp_path))
    assert _files(tmp_path) == before


@pytest.mark.parametrize("operation", ["setup", "teardown"])
@pytest.mark.parametrize("data", [
    {"hooks": []}, {"hooks": {"Stop": {}}},
    {"hooks": {"Stop": [{"hooks": "bad"}]}},
    {"hooks": {"Stop": [{"hooks": [{"command": []}]}]}},
])
def test_invalid_hook_shapes_are_refused_without_writes(tmp_path, operation, data):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text(json.dumps(data))
    before = _files(tmp_path)
    with pytest.raises(ValueError):
        getattr(install, operation)(str(tmp_path))
    assert _files(tmp_path) == before


def test_setup_and_teardown_preserve_customizations_and_manual_imports(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Team instructions.\n")
    (tmp_path / "CLAUDE.md").write_text("User import: @AGENTS.md\n")
    (tmp_path / ".claude").mkdir()
    original = {"permissions": {"allow": ["Read"]}, "hooks": {"Stop": [
        {"hooks": [{"type": "command", "command": "notify-send done"}]}]}}
    (tmp_path / ".claude/settings.json").write_text(json.dumps(original))
    custom_server = {"command": "custom-continuum", "args": ["mcp"], "env": {"X": "1"}}
    (tmp_path / ".mcp.json").write_text(json.dumps(
        {"mcpServers": {"continuum": custom_server, "other": {"command": "other"}}}))
    install.setup(str(tmp_path))
    # Both an unrelated handler sharing a managed group and a custom wrapper survive.
    path = tmp_path / ".claude/settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["Stop"][-1]["hooks"].append(
        {"type": "command", "command": "echo continuum hook claude-code"})
    path.write_text(json.dumps(data))
    result = install.teardown(str(tmp_path))
    assert result["files"]["AGENTS.md"] == "updated"
    assert (tmp_path / "AGENTS.md").read_text() == "Team instructions.\n"
    assert (tmp_path / "CLAUDE.md").read_text() == "User import: @AGENTS.md\n"
    data = json.loads(path.read_text())
    assert data["permissions"] == original["permissions"]
    assert data["hooks"] == {"Stop": [original["hooks"]["Stop"][0], {
        "hooks": [{"type": "command", "command": "echo continuum hook claude-code"}]}]}
    assert json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"] == {
        "continuum": custom_server, "other": {"command": "other"}}
    before = _files(tmp_path)
    assert set(install.teardown(str(tmp_path))["files"].values()) == {"unchanged"}
    assert _files(tmp_path) == before


def test_default_install_roundtrip_keeps_history_and_can_be_reinstalled(tmp_path):
    (tmp_path / "history.txt").write_text("Keep my history.")
    install.setup(str(tmp_path))
    result = install.teardown(str(tmp_path))
    assert set(result["files"].values()) == {"removed"}
    assert _files(tmp_path) == {"history.txt": b"Keep my history."}
    assert set(install.setup(str(tmp_path))["files"].values()) == {"created"}


def test_dry_run_setup_and_teardown_change_nothing(tmp_path):
    assert set(install.setup(str(tmp_path), dry_run=True)["files"].values()) == {"created"}
    assert list(tmp_path.iterdir()) == []
    install.setup(str(tmp_path))
    before = _files(tmp_path)
    result = install.teardown(str(tmp_path), dry_run=True)
    assert result["dry_run"] and set(result["files"].values()) == {"removed"}
    assert _files(tmp_path) == before


def test_teardown_without_installation_preserves_empty_files(tmp_path):
    (tmp_path / "AGENTS.md").write_text("")
    (tmp_path / "CLAUDE.md").write_text("")
    (tmp_path / ".mcp.json").write_text("{}")
    before = _files(tmp_path)
    assert set(install.teardown(str(tmp_path))["files"].values()) == {"unchanged"}
    assert _files(tmp_path) == before


@pytest.mark.parametrize("operation", ["setup", "teardown"])
def test_symlink_to_outside_project_is_refused_before_writes(tmp_path, operation):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / ".claude").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError, match="outside"):
        getattr(install, operation)(str(root))
    assert list(outside.iterdir()) == []
    assert list(root.iterdir()) == [root / ".claude"]


def test_cli_setup_and_teardown_need_no_database(tmp_path, monkeypatch, capsys):
    from continuum.interfaces import cli

    def forbidden(*args, **kwargs):
        pytest.fail("file wiring must not construct the database SDK")

    monkeypatch.setattr(cli, "Continuum", forbidden)
    assert cli.main(["coding", "setup", str(tmp_path)]) == 0
    capsys.readouterr()
    assert cli.main(["coding", "teardown", str(tmp_path), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert cli.main(["coding", "teardown", str(tmp_path)]) == 0
    assert set(json.loads(capsys.readouterr().out)["files"].values()) == {"removed"}


def test_custom_hook_command_does_not_suppress_setup(tmp_path):
    (tmp_path / ".cursor").mkdir()
    path = tmp_path / ".cursor/hooks.json"
    path.write_text(json.dumps({"version": 1, "hooks": {"stop": [
        {"command": "echo continuum hook cursor"}]}}))
    install.setup(str(tmp_path))
    assert [h["command"] for h in json.loads(path.read_text())["hooks"]["stop"]] == [
        "echo continuum hook cursor", install.CURSOR_COMMAND]


@pytest.mark.parametrize(("name", "event", "grouped"), [
    (".claude/settings.json", "Stop", True),
    (".codex/hooks.json", "Stop", True),
    (".gemini/settings.json", "AfterAgent", True),
    (".cursor/hooks.json", "stop", False),
])
def test_customized_generated_handlers_are_preserved(tmp_path, name, event, grouped):
    install.setup(str(tmp_path))
    path = tmp_path / name
    data = json.loads(path.read_text())
    handler = data["hooks"][event][0]
    if grouped:
        handler = handler["hooks"][0]
    handler["timeout"] += 1
    path.write_text(json.dumps(data))
    install.teardown(str(tmp_path))
    remaining = json.loads(path.read_text())["hooks"][event][0]
    assert (remaining["hooks"][0] if grouped else remaining) == handler


def test_teardown_keeps_other_mcp_servers_and_local_journal(tmp_path):
    (tmp_path / ".continuity").mkdir()
    (tmp_path / ".continuity/journal.jsonl").write_text('{"id": 1}\n')
    path = tmp_path / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "other"}}, "setting": 1}))
    install.setup(str(tmp_path))
    install.teardown(str(tmp_path))
    assert json.loads(path.read_text()) == {
        "mcpServers": {"other": {"command": "other"}}, "setting": 1}
    assert (tmp_path / ".continuity/journal.jsonl").read_text() == '{"id": 1}\n'
