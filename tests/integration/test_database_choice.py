# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The database is chosen automatically, once, and never silently swapped (D-056)."""

import contextlib
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from continuum.coding import spool
from continuum.core.errors import ContinuumError
from continuum.interfaces import database
from continuum.interfaces.sdk import Continuum
from continuum.interfaces.settings import Settings
from tests.conftest import DSN

NOBODY_THERE = "postgresql://continuum:continuum@127.0.0.1:1/continuum"


@pytest.fixture
def home(tmp_path, monkeypatch):
    # as root the server runs as another account, which cannot enter pytest's folders
    state = Path(tempfile.mkdtemp(dir="/var/tmp" if os.name == "posix" else None))
    state.chmod(0o755)
    monkeypatch.setattr(database, "ROOT_STATE", state)
    monkeypatch.setattr(database, "DEFAULT_DSN", NOBODY_THERE)
    folder = tmp_path / "home"
    yield folder
    with contextlib.suppress(ContinuumError):
        database.stop(folder)
    shutil.rmtree(state, ignore_errors=True)


def test_first_use_creates_a_private_server_that_survives_a_restart(home):
    url = database.resolve("", home)
    with Continuum(Settings(database_url="", home=home)) as sdk:
        assert sdk.ensure_schema()
        assert sdk.coding.sessions() == []
    choice = database.read_choice(home)
    assert choice["mode"] == "private" and choice["password"] in url
    if os.name == "posix":
        assert (home / spool.DATABASE_FILE).stat().st_mode & 0o077 == 0
    with pytest.raises(psycopg.OperationalError):            # the password is required
        psycopg.connect(url.replace(choice["password"], "guess"), connect_timeout=5)
    assert database.stop(home) and not database.stop(home)
    with ThreadPoolExecutor(6) as pool:                      # many apps start at once
        urls = set(pool.map(lambda _: database.resolve("", home), range(6)))
    assert len(urls) == 1
    with psycopg.connect(urls.pop()) as conn:                # the same data as before
        assert conn.execute("SELECT count(*) FROM coding_sessions").fetchone() == (0,)


def test_an_earlier_installation_whose_server_is_stopped_is_never_replaced(home):
    home.mkdir()                                             # made before database.json existed
    assert database.resolve("", home) == NOBODY_THERE
    assert database.read_choice(home) is None                # undecided: asked again next time


def test_an_existing_server_is_adopted_and_remembered(home, monkeypatch):
    monkeypatch.setattr(database, "DEFAULT_DSN", DSN)
    home.mkdir()
    assert database.resolve("", home) == DSN
    monkeypatch.setattr(database, "DEFAULT_DSN", NOBODY_THERE)
    assert database.resolve("", home) == DSN


def test_a_hook_creating_the_home_first_still_counts_as_a_first_use(home):
    spool.ensure_home(home)
    assert database.read_choice(home) == {"mode": "auto"}


def test_the_environment_wins_and_a_wrong_url_changes_nothing(home):
    assert database.resolve("postgresql://x/y", home) == "postgresql://x/y"
    with pytest.raises(ContinuumError, match="nothing was changed"):
        database.use(NOBODY_THERE, home)
    assert not home.exists()


def test_a_damaged_choice_is_an_error_not_an_empty_memory(home):
    home.mkdir()
    (home / spool.DATABASE_FILE).write_text("{half")
    with pytest.raises(ContinuumError, match="restore it"):
        database.resolve("", home)
