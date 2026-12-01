# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""A private, zero-configuration PostgreSQL for one person (``continuum db up``).

PostgreSQL stays the only backend (D-001); this only removes the setup work. When the
PostgreSQL server programs are installed (``initdb``/``pg_ctl``, from any package
manager or Postgres.app), ``continuum db up`` creates a cluster owned by the user under
``<CONTINUUM_HOME>/pg``:

* no Docker, no sudo, no password, no TCP port: the server listens only on a Unix
  socket inside a ``0700`` directory, so only this user can reach it and no port can
  clash with another PostgreSQL;
* when ``CONTINUUM_DATABASE_URL`` is unset and this cluster exists, every Continuum
  command (CLI, MCP server, hooks) uses it, and starts it if it is stopped;
* ``continuum db remove --yes`` deletes this directory and nothing else (plug out).

Not for a database shared by several people (R15): use a regular server for that.
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

MARKER = ".continuum-managed"
SOCKET_FILE = "socket_dir"
SOCKET_NAME_MAX = 100   # bytes for "<dir>/.s.PGSQL.5432"; the OS limit is 103-107
DB_NAME = "continuum"
DB_USER = "continuum"
MIN_MAJOR = 14
START_TIMEOUT = 60

# Where package managers put the server programs when they are not on PATH.
_SEARCH = (
    "/usr/lib/postgresql/*/bin",                         # Debian, Ubuntu
    "/usr/pgsql-*/bin",                                  # RHEL, Fedora (PGDG)
    "/opt/homebrew/opt/postgresql@*/bin", "/opt/homebrew/opt/postgresql/bin",
    "/usr/local/opt/postgresql@*/bin", "/usr/local/opt/postgresql/bin",
    "/Applications/Postgres.app/Contents/Versions/*/bin",
    "C:/Program Files/PostgreSQL/*/bin",
)


class LocalDbError(RuntimeError):
    """A clear, actionable reason the local database cannot be set up or used."""


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def socket_dir(self) -> Path:
        """Recorded at creation: ``<root>/run``, or a short private directory when that
        path would exceed the Unix socket length limit (107 bytes Linux, 103 macOS)."""
        try:
            return Path((self.root / SOCKET_FILE).read_text(encoding="utf-8").strip())
        except OSError:
            return self.root / "run"

    @property
    def log(self) -> Path:
        return self.root / "server.log"

    @property
    def exists(self) -> bool:
        """Never raises: Settings consults it for every command, hooks included."""
        try:
            return (self.root / MARKER).is_file() and (self.data / "PG_VERSION").is_file()
        except OSError:
            return False

    @property
    def dsn(self) -> str:
        return f"postgresql://{DB_USER}@/{DB_NAME}?host={quote(str(self.socket_dir))}"

    @property
    def socket_present(self) -> bool:
        try:
            return any(self.socket_dir.glob(".s.PGSQL.*"))
        except OSError:
            return False


def layout(home: Path | None = None) -> Layout:
    if home is None:
        home = Path(os.environ.get("CONTINUUM_HOME") or Path.home() / ".continuum")
    return Layout(home.expanduser() / "pg")


def managed_dsn(home: Path | None = None) -> str | None:
    """The managed cluster's DSN if one was created, else ``None``."""
    lay = layout(home)
    return lay.dsn if lay.exists else None


# ---- finding the server programs ---------------------------------------------------------

def _major(bindir: Path) -> int:
    try:
        out = subprocess.run(  # noqa: S603  (argv, no shell; a PostgreSQL program)
            [str(bindir / _exe("pg_ctl")), "--version"], capture_output=True, text=True,
            timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r"(\d+)(?:\.\d+)?", out)
    return int(m.group(1)) if m else 0


def _exe(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


def data_major(lay: Layout) -> int | None:
    """The PostgreSQL major version the cluster's data was created with."""
    try:
        return int((lay.data / "PG_VERSION").read_text(encoding="utf-8").split(".")[0])
    except (OSError, ValueError):
        return None


def find_bindir(want_major: int | None = None) -> Path:
    """A PostgreSQL ``bin`` directory with ``initdb`` and ``pg_ctl``.

    ``CONTINUUM_PG_BIN``, when set, is the only candidate. An existing cluster needs the
    programs of the major version that created it (``want_major``): a package upgrade
    must not try to start old data with a newer server. A new cluster takes the newest.
    """
    override = os.environ.get("CONTINUUM_PG_BIN")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    else:
        on_path = shutil.which("pg_ctl")
        if on_path:
            candidates.append(Path(on_path).resolve().parent)
        for pattern in _SEARCH:
            candidates.extend(Path(p) for p in glob.glob(pattern))
    usable = [(d, _major(d)) for d in dict.fromkeys(candidates)
              if (d / _exe("initdb")).is_file() and (d / _exe("pg_ctl")).is_file()]
    usable = [(d, v) for d, v in usable if v >= MIN_MAJOR]
    if want_major is not None:
        matching = [(d, v) for d, v in usable if v == want_major]
        if not matching:
            found = sorted({v for _, v in usable})
            raise LocalDbError(
                f"the local database was created with PostgreSQL {want_major}, but its "
                f"programs are not installed (found: {found or 'none'}). Install PostgreSQL "
                f"{want_major} (or set CONTINUUM_PG_BIN to its bin directory), or upgrade the "
                "data with pg_upgrade.")
        return matching[0][0]
    if not usable:
        where = f"in CONTINUUM_PG_BIN={override}" if override else "on this machine"
        raise LocalDbError(
            f"PostgreSQL {MIN_MAJOR}+ server programs (initdb, pg_ctl) not found {where}. "
            "Install them (macOS: `brew install postgresql@16`; Debian/Ubuntu: `sudo apt "
            "install postgresql`; Fedora: `sudo dnf install postgresql-server`), or set "
            "CONTINUUM_PG_BIN to their directory. Or use an existing server via "
            "CONTINUUM_DATABASE_URL.")
    return max(usable, key=lambda dv: dv[1])[0]


def _bindir_for(lay: Layout) -> Path:
    return find_bindir(data_major(lay) if lay.exists else None)


# ---- lifecycle ---------------------------------------------------------------------------

def _run(cmd: list[str], *, timeout: float = START_TIMEOUT) -> subprocess.CompletedProcess[str]:
    # argv only, never a shell; the programs are PostgreSQL's own initdb/pg_ctl
    return subprocess.run(cmd, capture_output=True, text=True,  # noqa: S603
                          timeout=timeout, check=False)


def _refuse_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise LocalDbError("PostgreSQL refuses to run as root; run `continuum db up` as "
                           "your normal user (or use CONTINUUM_DATABASE_URL).")


def running(lay: Layout, bindir: Path | None = None) -> bool:
    if not lay.exists:
        return False
    bindir = bindir or _bindir_for(lay)
    return _run([str(bindir / _exe("pg_ctl")), "status", "-D", str(lay.data)],
                timeout=15).returncode == 0


def server_alive(lay: Layout) -> bool:
    """Is the cluster's postmaster process alive? Cheap: reads ``postmaster.pid``.

    A socket file alone proves nothing: it survives a crash. Never raises.
    """
    try:
        pid = int((lay.data / "postmaster.pid").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True   # a live process, owned by someone else (pid reuse): not ours to start
    except OSError:
        return False
    return True


def _init(lay: Layout, bindir: Path) -> None:
    # Never adopt an existing directory: `remove` deletes this root recursively, so it
    # must contain nothing but what we create. New or empty, ours, not a symlink.
    if lay.root.is_symlink():
        raise LocalDbError(f"{lay.root} is a symbolic link; refusing to use it")
    if lay.root.exists():
        _check_owned_dir(lay.root)          # validate first; change nothing yet
        if any(lay.root.iterdir()):
            raise LocalDbError(f"{lay.root} exists and is not empty, and is not a Continuum-"
                               "managed database; move it away or set CONTINUUM_HOME")
    else:
        lay.root.parent.mkdir(parents=True, exist_ok=True)
    _private_dir(lay.root)
    # The marker comes first, so a failed initdb can be cleaned with `db remove --yes`.
    (lay.root / MARKER).write_text("created by `continuum db up`; `continuum db remove "
                                   "--yes` deletes this directory\n", encoding="utf-8")
    sock = _choose_socket_dir(lay.root)
    (lay.root / SOCKET_FILE).write_text(str(sock), encoding="utf-8")
    out = _run([str(bindir / _exe("initdb")), "-D", str(lay.data), "-U", DB_USER,
                "--auth=trust", "-E", "UTF8", "--locale=C"], timeout=120)
    if out.returncode != 0:
        raise LocalDbError("initdb failed: " + (out.stderr or out.stdout).strip()[-800:]
                           + "\n(`continuum db remove --yes` cleans up the attempt)")
    _private_dir(sock)
    # Only the private socket: no TCP listener at all, and only local socket logins.
    with (lay.data / "postgresql.conf").open("a", encoding="utf-8") as conf:
        conf.write("\n# Continuum-managed (continuum db up): private Unix socket only\n"
                   "listen_addresses = ''\n"
                   f"unix_socket_directories = '{_conf_str(sock)}'\n"
                   "unix_socket_permissions = 0700\n"
                   "max_connections = 40\n"
                   "shared_buffers = 32MB\n")
    (lay.data / "pg_hba.conf").write_text(
        "# Continuum-managed: only this user's private socket\n"
        "local all all trust\n", encoding="utf-8")


def _choose_socket_dir(root: Path) -> Path:
    preferred = root / "run"
    if len(str(preferred / ".s.PGSQL.5432").encode()) <= SOCKET_NAME_MAX:
        return preferred
    uid = os.getuid() if hasattr(os, "getuid") else 0
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) if runtime and Path(runtime).is_dir() else Path("/tmp")  # noqa: S108
    tag = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    short = base / f"continuum-pg-{uid}-{tag}"
    if len(str(short / ".s.PGSQL.5432").encode()) > SOCKET_NAME_MAX:
        raise LocalDbError(f"socket path {short} is too long; set CONTINUUM_HOME to a "
                           "shorter directory")
    return short


def _check_owned_dir(path: Path) -> None:
    """Raise unless ``path`` is a real directory (not a link) owned by this user."""
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise LocalDbError(f"{path} exists and is not a directory owned by you")


def _private_dir(path: Path) -> None:
    """Create ``path`` 0700, or accept it only if it is ours and not a link (a shared /tmp
    must not let another user pre-create or redirect it), then make it private."""
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    _check_owned_dir(path)
    os.chmod(path, 0o700)


def _conf_str(path: Path) -> str:
    return str(path).replace("\\", "/").replace("'", "''")


def start(lay: Layout, bindir: Path | None = None) -> None:
    _refuse_root()
    bindir = bindir or _bindir_for(lay)
    if running(lay, bindir):
        return
    _private_dir(lay.socket_dir)  # a /tmp or runtime directory may be gone after reboot
    # pg_ctl and the server themselves clear a stale postmaster.pid / socket lock left by
    # a crash; a stale socket file is never taken as a running server (server_alive).
    out = _run([str(bindir / _exe("pg_ctl")), "start", "-w", "-t", str(START_TIMEOUT),
                "-D", str(lay.data), "-l", str(lay.log)])
    if out.returncode != 0:
        tail = lay.log.read_text(encoding="utf-8", errors="replace")[-800:] \
            if lay.log.is_file() else ""
        raise LocalDbError("could not start the local PostgreSQL: "
                           + (out.stderr or out.stdout).strip()[-400:] + "\n" + tail)


def up(home: Path | None = None) -> Layout:
    """Create (first time) and start the private cluster, with the database and schema."""
    _refuse_root()
    lay = layout(home)
    if (lay.root / MARKER).is_file() and not lay.exists:
        raise LocalDbError(f"an earlier `continuum db up` in {lay.root} did not finish; run "
                           "`continuum db remove --yes`, then `continuum db up` again")
    bindir = _bindir_for(lay)
    if not lay.exists:
        _init(lay, bindir)
    start(lay, bindir)
    _ensure_database(lay)
    return lay


def _ensure_database(lay: Layout) -> None:
    import psycopg

    admin = f"postgresql://{DB_USER}@/postgres?host={quote(str(lay.socket_dir))}"
    with psycopg.connect(admin, autocommit=True, connect_timeout=10) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s",
                        (DB_NAME,)).fetchone() is None:
            conn.execute(f'CREATE DATABASE "{DB_NAME}"'.encode())


def down(home: Path | None = None) -> bool:
    """Stop the cluster if it runs. True if it was running. Raises if it cannot stop."""
    lay = layout(home)
    if not lay.exists:
        return False
    bindir = _bindir_for(lay)
    if not running(lay, bindir):
        return False
    out = _run([str(bindir / _exe("pg_ctl")), "stop", "-w", "-m", "fast", "-D", str(lay.data)])
    if out.returncode != 0 or running(lay, bindir):
        raise LocalDbError("could not stop the local PostgreSQL: "
                           + (out.stderr or out.stdout).strip()[-400:])
    return True


def remove(home: Path | None = None) -> Path | None:
    """Stop and delete the managed directory (only if it carries the marker), and its
    socket directory if that lives outside it.

    Nothing is deleted unless the server is verifiably stopped: a failed shutdown
    raises :class:`LocalDbError` and leaves every file in place.
    """
    lay = layout(home)
    if lay.root.is_symlink() or not (lay.root / MARKER).is_file():
        return None
    sock = lay.socket_dir
    if lay.exists:
        down(home)  # raises if it cannot stop: never delete under a running server
    if server_alive(lay):
        raise LocalDbError("the local PostgreSQL still runs (postmaster.pid is live); "
                           "nothing was deleted")
    shutil.rmtree(lay.root)
    if not sock.is_relative_to(lay.root) and sock.is_dir() and not sock.is_symlink():
        with contextlib.suppress(OSError):
            sock.rmdir()  # empty once the server stopped; never removes anything else
    return lay.root


def ensure_running(dsn: str, home: Path | None = None) -> None:
    """Start the managed cluster on demand when ``dsn`` is its DSN and it is stopped.

    Cheap when it runs (reads ``postmaster.pid``). Never touches any other database.
    """
    lay = layout(home)
    if dsn != lay.dsn or not lay.exists or server_alive(lay):
        return
    # Silent on failure: app hooks must never print into the chat; `continuum doctor`
    # reports why (local_db) and the connection error says the database is unreachable.
    with contextlib.suppress(LocalDbError, OSError, subprocess.SubprocessError):
        start(lay)


def status(home: Path | None = None) -> dict[str, object]:
    lay = layout(home)
    info: dict[str, object] = {"managed": lay.exists, "path": str(lay.root)}
    if lay.exists:
        info["data_version"] = data_major(lay)
    try:
        bindir = _bindir_for(lay)
        info["postgres_bin"] = str(bindir)
        info["running"] = running(lay, bindir) if lay.exists else False
    except LocalDbError as exc:
        info["postgres_bin"] = None
        info["running"] = False
        info["hint"] = str(exc)
    if lay.exists:
        info["database_url"] = lay.dsn
        info["used_by_default"] = not os.environ.get("CONTINUUM_DATABASE_URL")
    return info
