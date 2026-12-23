# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Which PostgreSQL to use, decided once and without asking (D-056).

1. ``CONTINUUM_DATABASE_URL``, when set: a server you run or host.
2. The choice recorded in ``$CONTINUUM_HOME/database.json``. Apps start hooks and MCP
   servers with a cleaned environment, so the variable alone does not always arrive.
3. First use: the documented local server (``DEFAULT_DSN``) if it answers, otherwise a
   **private PostgreSQL** from the bundled binaries, reachable only from this computer and
   only with a random password.

The choice is recorded because it must not flip: if an existing server is merely stopped,
an empty private one would look like lost memory. A home directory from before this file
existed is therefore treated as an existing installation, never as a first use.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from importlib import metadata, util
from pathlib import Path
from typing import Any

from continuum.coding.spool import DATABASE_FILE, Lock, ensure_home
from continuum.core.errors import ContinuumError

DEFAULT_DSN = "postgresql://continuum:continuum@localhost:5432/continuum"
START_TIMEOUT = 60.0
ROOT_STATE = Path("/var/lib/continuum")     # only when running as root (see _run_as)
SERVER_CONF = """
# written by Continuum: this server is private to this computer and this user
listen_addresses = '127.0.0.1'
unix_socket_directories = ''
shared_buffers = 32MB
max_connections = 100
"""


def _fail(message: str) -> ContinuumError:
    return ContinuumError(message, code="database_unavailable")


def read_choice(home: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((home / DATABASE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _fail(f"{home / DATABASE_FILE} cannot be read ({type(exc).__name__}); "
                    "restore it, it says where your memory is stored") from exc
    if not isinstance(data, dict):
        raise _fail(f"{home / DATABASE_FILE} is not valid; restore it")
    return data


def save_choice(home: Path, choice: dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=home, prefix=DATABASE_FILE)     # created 0600
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(choice, fh, indent=2)
    os.replace(tmp, home / DATABASE_FILE)


def reachable(url: str, timeout: int = 3) -> bool:
    import psycopg

    try:
        psycopg.connect(url, connect_timeout=timeout).close()
    except (psycopg.Error, OSError):
        return False
    return True


def resolve(url: str, home: Path) -> str:
    """The connection URL to use; starts the private server when it is the choice."""
    if url:
        return url
    ensure_home(home)
    choice = read_choice(home)
    if choice is None:                      # an installation from before database.json
        if reachable(DEFAULT_DSN):
            save_choice(home, {"mode": "external", "url": DEFAULT_DSN})
        return DEFAULT_DSN
    if choice.get("mode") == "external":
        return str(choice["url"])
    if choice.get("mode") == "private" and _answers(choice):
        return _dsn(choice)                 # the usual case: no lock, no subprocess
    with _locked(home):
        choice = read_choice(home) or {}
        if choice.get("mode") == "external":
            return str(choice["url"])
        if choice.get("mode") != "private":
            if reachable(DEFAULT_DSN):
                save_choice(home, {"mode": "external", "url": DEFAULT_DSN})
                return DEFAULT_DSN
            choice = _create(home)
        return _dsn(_ensure_running(home, choice))


def use(url: str, home: Path) -> str:
    """``continuum connect URL``: record a server you host, once it answers."""
    if not reachable(url, timeout=10):
        raise _fail("that PostgreSQL does not answer; nothing was changed")
    save_choice(home, {"mode": "external", "url": url})
    return url


def use_private(home: Path) -> str:
    """``continuum connect new``: a private server although an earlier one is recorded."""
    ensure_home(home)
    if (read_choice(home) or {}).get("mode") != "private":
        with _locked(home):
            save_choice(home, _create(home))
    return resolve("", home)


def describe(home: Path, url: str) -> str:
    """For people, without the password."""
    if url:
        return "PostgreSQL from CONTINUUM_DATABASE_URL"
    choice = read_choice(home) or {}
    return ("private to this computer, managed by Continuum" if choice.get("mode") == "private"
            else "your PostgreSQL server")


def stop(home: Path) -> bool:
    """Stop the private server (the data stays). False when there is none running."""
    choice = read_choice(home)
    if choice is None or choice.get("mode") != "private" or not _answers(choice):
        return False
    with _locked(home):
        _pg("pg_ctl", "stop", "-w", "-m", "fast", "-D", choice["data"])
    return True


# ---- the private server ---------------------------------------------------------------

class _locked:
    """One process creates or starts the server; the others wait for it."""

    def __init__(self, home: Path) -> None:
        self.lock = Lock("database", folder=home)

    def __enter__(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while not self.lock.acquire():
            if time.monotonic() > deadline:
                raise _fail("another Continuum process is still starting the database")
            time.sleep(0.1)

    def __exit__(self, *exc: object) -> None:
        self.lock.release()


def _dsn(choice: dict[str, Any]) -> str:
    return (f"postgresql://continuum:{choice['password']}@127.0.0.1:{choice['port']}"
            "/continuum")


def _answers(choice: dict[str, Any]) -> bool:
    """Our own server is up: its pid file names our port, and that port accepts. (After a
    crash the port may belong to another program, whose pid file this is not.)"""
    try:
        lines = (Path(choice["data"]) / "postmaster.pid").read_text().splitlines()
        if len(lines) < 8 or int(lines[3]) != choice["port"] or lines[7].strip() != "ready":
            return False
        with socket.create_connection(("127.0.0.1", choice["port"]), timeout=1):
            return True
    except (OSError, ValueError):
        return False


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _is_root() -> bool:
    return os.name == "posix" and os.geteuid() == 0


def _run_as() -> dict[str, Any]:
    """PostgreSQL refuses to run as root (common in containers): use an unprivileged
    account that already exists there. Everyone else runs it as themselves."""
    if not _is_root():
        return {}
    import pwd

    for name in ("postgres", "nobody"):
        with contextlib.suppress(KeyError):
            entry = pwd.getpwnam(name)
            return {"user": entry.pw_uid, "group": entry.pw_gid, "extra_groups": []}
    raise _fail("running as root without a 'postgres' or 'nobody' account; "
                "set CONTINUUM_DATABASE_URL")


def _binaries() -> Path:
    spec = util.find_spec("pixeltable_pgserver")
    if spec is None or spec.origin is None:
        raise _fail("no PostgreSQL answers and the bundled one is not installed; reinstall "
                    "Continuum, or set CONTINUUM_DATABASE_URL to a PostgreSQL 14+ server")
    package = Path(spec.origin).parent
    binaries = Path(package.name) / "pginstall" / "bin"
    if not _is_root():
        return package.parent / binaries
    # root's own files are unreadable to the unprivileged account: give it a copy (with
    # the wheel's sibling folder of shared libraries, which the binaries look for)
    target = ROOT_STATE / f"pgsql-{metadata.version('pixeltable-pgserver')}"
    if not target.is_dir():
        ROOT_STATE.mkdir(parents=True, exist_ok=True)
        ROOT_STATE.chmod(0o755)
        tmp = Path(tempfile.mkdtemp(dir=ROOT_STATE))
        shutil.copytree(package / "pginstall", tmp / package.name / "pginstall", symlinks=True)
        libs = package.with_name(package.name + ".libs")
        if libs.is_dir():
            shutil.copytree(libs, tmp / libs.name, symlinks=True)
        tmp.chmod(0o755)
        with contextlib.suppress(OSError):          # another process was first
            os.rename(tmp, target)
        shutil.rmtree(tmp, ignore_errors=True)
    return target / binaries


def _pg(tool: str, *args: str) -> None:
    exe = _binaries() / (tool + (".exe" if os.name == "nt" else ""))
    # output goes to a file: the server inherits the handles and would hold a pipe open
    with tempfile.TemporaryFile() as out:
        flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            code = subprocess.run([str(exe), *args], stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                                  stderr=out, cwd=tempfile.gettempdir(), creationflags=flags,
                                  timeout=START_TIMEOUT, **_run_as()).returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _fail(f"the bundled PostgreSQL could not run ({tool}: "
                        f"{type(exc).__name__}); set CONTINUUM_DATABASE_URL to a "
                        "PostgreSQL 14+ server") from exc
        if code != 0:
            out.seek(0)
            detail = out.read()[-400:].decode("utf-8", "replace").strip()
            raise _fail(f"the bundled PostgreSQL failed ({tool}): {detail}")


def _create(home: Path) -> dict[str, Any]:
    """A new, empty database directory (called under the lock)."""
    run_as = _run_as()
    parent = home if not run_as else ROOT_STATE / f"db-{secrets.token_hex(4)}"
    parent.mkdir(parents=True, exist_ok=True)
    data = parent / "postgres"
    if data.exists():     # an interrupted creation, or data whose database.json was lost
        raise _fail(f"{data} exists but {home / DATABASE_FILE} does not describe it; "
                    "move it away to start empty")
    password = secrets.token_urlsafe(24)
    building = parent / f"postgres.{secrets.token_hex(4)}.new"
    fd, pwfile = tempfile.mkstemp(dir=parent)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(password + "\n")
        if run_as:
            for path in (parent, Path(pwfile)):
                os.chown(path, run_as["user"], run_as["group"])
        _pg("initdb", "-D", str(building), "-U", "continuum", "--encoding=UTF8",
            "--auth=scram-sha-256", f"--pwfile={pwfile}")
        with (building / "postgresql.conf").open("a", encoding="utf-8") as conf:
            conf.write(SERVER_CONF)
        os.rename(building, data)
    finally:
        os.unlink(pwfile)
        shutil.rmtree(building, ignore_errors=True)
    return {"mode": "private", "data": str(data), "password": password, "port": 0}


def _ensure_running(home: Path, choice: dict[str, Any]) -> dict[str, Any]:
    """Start the server if needed (called under the lock); returns the current choice."""
    import psycopg
    from psycopg import sql

    if not _answers(choice):
        data = Path(choice["data"])
        if not (data / "PG_VERSION").exists():
            raise _fail(f"the database directory {data} is missing")
        for attempt in range(3):
            port = choice["port"] if attempt == 0 and choice["port"] else _free_port()
            choice = {**choice, "port": port}
            try:
                _pg("pg_ctl", "start", "-w", "-t", str(int(START_TIMEOUT) - 5), "-D", str(data),
                    "-l", str(data / "server.log"), "-o", f"-p {port}")
                break
            except ContinuumError:           # most likely the port was taken meanwhile
                if attempt == 2:
                    raise
        save_choice(home, choice)
    admin = _dsn(choice).rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin, autocommit=True, connect_timeout=10) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = 'continuum'"
                        ).fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier("continuum")))
    return choice
