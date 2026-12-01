# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""`continuum db up`: a private PostgreSQL for one person, found and used without setup."""

import os
import shutil

import pytest

from continuum.interfaces import localdb
from continuum.interfaces.settings import DEFAULT_DSN, Settings


def _fake_cluster(home):
    lay = localdb.layout(home)
    (lay.data).mkdir(parents=True)
    (lay.data / "PG_VERSION").write_text("16\n")
    (lay.root / localdb.MARKER).write_text("x")
    return lay


def test_no_cluster_means_the_conventional_default(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTINUUM_DATABASE_URL", raising=False)
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path))
    assert localdb.managed_dsn(tmp_path) is None
    assert Settings().database_url == DEFAULT_DSN


def test_created_cluster_is_used_when_no_url_is_set(tmp_path, monkeypatch):
    monkeypatch.delenv("CONTINUUM_DATABASE_URL", raising=False)
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path))
    lay = _fake_cluster(tmp_path)
    assert Settings().database_url == lay.dsn
    assert lay.dsn.startswith("postgresql://continuum@/continuum?host=")


def test_an_explicit_url_always_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path))
    _fake_cluster(tmp_path)
    monkeypatch.setenv("CONTINUUM_DATABASE_URL", "postgresql://u:p@db.example/x")
    assert Settings().database_url == "postgresql://u:p@db.example/x"


def test_an_unreadable_home_never_breaks_settings(tmp_path, monkeypatch):
    lay = localdb.layout(tmp_path)

    def denied(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(type(lay.root), "is_file", denied)
    assert lay.exists is False and lay.socket_present is False


def test_long_home_gets_a_short_private_socket_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    root = tmp_path / ("x" * 120) / "pg"
    sock = localdb._choose_socket_dir(root)
    assert len(str(sock / ".s.PGSQL.5432").encode()) <= localdb.SOCKET_NAME_MAX
    assert sock.parent == localdb.Path("/tmp")
    short = localdb._choose_socket_dir(tmp_path / "pg")
    if len(str(tmp_path / "pg" / "run" / ".s.PGSQL.5432")) <= localdb.SOCKET_NAME_MAX:
        assert short == tmp_path / "pg" / "run"


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership check")
def test_private_dir_refuses_a_symlink_planted_in_its_place(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "continuum-pg-x"
    link.symlink_to(target)
    with pytest.raises(localdb.LocalDbError):
        localdb._private_dir(link)


def test_remove_touches_only_a_marked_directory(tmp_path):
    lay = localdb.layout(tmp_path)
    lay.root.mkdir(parents=True)
    (lay.root / "precious").write_text("not ours")
    assert localdb.remove(tmp_path) is None
    assert (lay.root / "precious").exists()


def test_missing_server_programs_give_an_actionable_message(monkeypatch):
    monkeypatch.setattr(localdb, "_SEARCH", ())
    monkeypatch.setattr(localdb.shutil, "which", lambda _name: None)
    monkeypatch.delenv("CONTINUUM_PG_BIN", raising=False)
    with pytest.raises(localdb.LocalDbError, match="initdb, pg_ctl"):
        localdb.find_bindir()


def test_cli_remove_requires_confirmation(tmp_path, monkeypatch, capsys):
    from continuum.interfaces.cli import main

    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path))
    _fake_cluster(tmp_path)
    assert main(["db", "remove"]) == 2
    assert "--yes" in capsys.readouterr().out
    assert localdb.layout(tmp_path).exists


def _can_run_postgres() -> bool:
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        return False
    try:
        localdb.find_bindir()
    except localdb.LocalDbError:
        return False
    return True


@pytest.mark.skipif(not _can_run_postgres(),
                    reason="needs initdb/pg_ctl and a non-root user")
def test_up_status_autostart_down_remove_end_to_end(tmp_path, monkeypatch):
    import psycopg

    home = tmp_path / "h"
    monkeypatch.setenv("CONTINUUM_HOME", str(home))
    monkeypatch.delenv("CONTINUUM_DATABASE_URL", raising=False)
    try:
        lay = localdb.up(home)
        assert localdb.status(home)["running"] is True
        with psycopg.connect(lay.dsn) as conn:
            assert conn.execute("SHOW listen_addresses").fetchone()[0] == ""  # no TCP
        assert localdb.down(home) is True and not lay.socket_present
        localdb.ensure_running(lay.dsn, home)  # what every command does on first use
        assert lay.socket_present
        with psycopg.connect(lay.dsn) as conn:
            assert conn.execute("SELECT 1").fetchone()[0] == 1
    finally:
        localdb.remove(home)
    assert not lay.root.exists()
    shutil.rmtree(tmp_path, ignore_errors=True)
