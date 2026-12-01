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


# ---- review fixes (Codex): never adopt, never delete under a server, restart, versions --

def _fake_bindir(tmp_path, name):
    d = tmp_path / "pgbin" / name
    d.mkdir(parents=True)
    for prog in ("initdb", "pg_ctl"):
        (d / prog).write_text("")
    return d


def test_init_never_adopts_a_nonempty_directory(tmp_path):
    lay = localdb.layout(tmp_path)
    lay.root.mkdir(parents=True)
    (lay.root / "notes.txt").write_text("unrelated")
    mode = lay.root.stat().st_mode
    with pytest.raises(localdb.LocalDbError, match="not empty"):
        localdb._init(lay, tmp_path)
    assert (lay.root / "notes.txt").read_text() == "unrelated"
    assert not (lay.root / localdb.MARKER).exists()   # not marked: remove won't touch it
    assert lay.root.stat().st_mode == mode             # nothing changed before validating
    assert localdb.remove(tmp_path) is None and (lay.root / "notes.txt").exists()


def test_init_refuses_a_symlinked_root(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    lay = localdb.layout(tmp_path / "home")
    lay.root.parent.mkdir(parents=True)
    lay.root.symlink_to(elsewhere)
    with pytest.raises(localdb.LocalDbError, match="symbolic link"):
        localdb._init(lay, tmp_path)
    assert list(elsewhere.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_init_refuses_a_root_owned_by_someone_else(tmp_path, monkeypatch):
    lay = localdb.layout(tmp_path)
    lay.root.mkdir(parents=True)
    other = os.getuid() + 1
    monkeypatch.setattr(localdb.os, "getuid", lambda: other)
    with pytest.raises(localdb.LocalDbError, match="owned by you"):
        localdb._init(lay, tmp_path)


def test_remove_deletes_nothing_when_the_server_cannot_stop(tmp_path, monkeypatch):
    lay = _fake_cluster(tmp_path)

    def cannot_stop(_home=None):
        raise localdb.LocalDbError("could not stop")

    monkeypatch.setattr(localdb, "down", cannot_stop)
    with pytest.raises(localdb.LocalDbError):
        localdb.remove(tmp_path)
    assert (lay.data / "PG_VERSION").exists()


def test_remove_deletes_nothing_while_a_postmaster_is_alive(tmp_path, monkeypatch):
    lay = _fake_cluster(tmp_path)
    monkeypatch.setattr(localdb, "down", lambda _home=None: False)
    (lay.data / "postmaster.pid").write_text(f"{os.getpid()}\n")   # a live process
    with pytest.raises(localdb.LocalDbError, match="still runs"):
        localdb.remove(tmp_path)
    assert lay.root.exists()


def test_a_stale_socket_after_a_crash_does_not_block_restart(tmp_path, monkeypatch):
    lay = _fake_cluster(tmp_path)
    lay.socket_dir.mkdir()
    (lay.socket_dir / ".s.PGSQL.5432").write_text("")            # left by the crash
    (lay.data / "postmaster.pid").write_text("999999999\n")        # no such process
    assert not localdb.server_alive(lay)
    started = []
    monkeypatch.setattr(localdb, "start", lambda lay_, bindir=None: started.append(lay_))
    localdb.ensure_running(lay.dsn, tmp_path)
    assert started == [lay]


def test_a_live_server_is_not_restarted(tmp_path, monkeypatch):
    lay = _fake_cluster(tmp_path)
    (lay.data / "postmaster.pid").write_text(f"{os.getpid()}\n")
    monkeypatch.setattr(localdb, "start", lambda *_a, **_k: pytest.fail("restarted"))
    localdb.ensure_running(lay.dsn, tmp_path)


def test_existing_data_needs_its_own_major_version(tmp_path, monkeypatch):
    v15, v16 = _fake_bindir(tmp_path, "15"), _fake_bindir(tmp_path, "16")
    monkeypatch.delenv("CONTINUUM_PG_BIN", raising=False)
    monkeypatch.setattr(localdb.shutil, "which", lambda _n: None)
    monkeypatch.setattr(localdb, "_SEARCH", (str(tmp_path / "pgbin" / "*"),))
    monkeypatch.setattr(localdb, "_major", lambda d: int(d.name))
    assert localdb.find_bindir() == v16                 # a new cluster: the newest
    assert localdb.find_bindir(want_major=15) == v15    # old data: its own version
    with pytest.raises(localdb.LocalDbError, match="created with PostgreSQL 14"):
        localdb.find_bindir(want_major=14)
    lay = _fake_cluster(tmp_path / "h")
    (lay.data / "PG_VERSION").write_text("15\n")
    assert localdb._bindir_for(lay) == v15


def test_pg_bin_override_is_exclusive(tmp_path, monkeypatch):
    v15, _v16 = _fake_bindir(tmp_path, "15"), _fake_bindir(tmp_path, "16")
    monkeypatch.setattr(localdb, "_SEARCH", (str(tmp_path / "pgbin" / "*"),))
    monkeypatch.setattr(localdb, "_major", lambda d: int(d.name))
    monkeypatch.setenv("CONTINUUM_PG_BIN", str(v15))
    assert localdb.find_bindir() == v15                  # not the newer 16
    monkeypatch.setenv("CONTINUUM_PG_BIN", str(tmp_path / "missing"))
    with pytest.raises(localdb.LocalDbError, match="CONTINUUM_PG_BIN"):
        localdb.find_bindir()


def test_up_refuses_a_half_created_cluster(tmp_path, monkeypatch):
    lay = localdb.layout(tmp_path)
    lay.root.mkdir(parents=True)
    (lay.root / localdb.MARKER).write_text("x")          # initdb never finished
    monkeypatch.setattr(localdb, "_refuse_root", lambda: None)
    with pytest.raises(localdb.LocalDbError, match="db remove --yes"):
        localdb.up(tmp_path)
