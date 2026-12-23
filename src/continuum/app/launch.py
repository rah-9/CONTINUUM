# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``continuum app``: starts the app in the background and opens it in the browser."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from continuum import __version__
from continuum.coding.spool import Lock, ensure_home

PORT = 47620                      # any free port when this one is taken
START_SECONDS = 60


def folder() -> Path:
    path = ensure_home() / "app"
    path.mkdir(exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    return path


def _private(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
              encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def machine() -> str:
    """This computer's name for its own jobs: random, so two never share one."""
    path = folder() / "machine"
    if not path.exists():
        _private(path, uuid.uuid4().hex)
    return path.read_text(encoding="utf-8").strip()


def remember_path() -> None:
    """The person's PATH, for starts without a shell (at login): AI apps are found with it."""
    with contextlib.suppress(OSError):
        _private(folder() / "path", os.environ.get("PATH", ""))


def _use_remembered_path() -> None:
    with contextlib.suppress(OSError):
        saved = (folder() / "path").read_text(encoding="utf-8").split(os.pathsep)
        now = os.environ.get("PATH", "").split(os.pathsep)
        os.environ["PATH"] = os.pathsep.join(dict.fromkeys([*now, *saved]))


def _running() -> dict[str, Any] | None:
    try:
        found = json.loads((folder() / "server.json").read_text(encoding="utf-8"))
        answer = _call(found, "/api/ping")
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {**found, **answer} if answer else None


def _call(server: dict[str, Any], path: str, *, post: bool = False) -> dict[str, Any] | None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{int(server['port'])}{path}", method="POST" if post else "GET",
        headers={"x-continuum-key": server["key"]})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as r:
            data = json.loads(r.read())
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def stop() -> bool:
    server = _running()
    if server is None:
        return False
    _call(server, "/api/stop", post=True)
    for _ in range(150):
        lock = Lock("app", folder())
        if lock.acquire():
            lock.release()
            return True
        time.sleep(0.1)
    return False


def start() -> dict[str, Any]:
    """The running app, started when needed; an older version is replaced."""
    remember_path()
    server = _running()
    if server and server["version"] == __version__ and server["working"]:
        return server
    if server:
        stop()
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "close_fds": True,
                              "cwd": str(folder())}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(folder() / "app.log", "ab") as log:
        subprocess.Popen([sys.executable, "-m", "continuum.app.launch"],
                         stdout=log, stderr=log, **kwargs)
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        server = _running()
        if server:
            return server
        time.sleep(0.15)
    raise OSError(f"the app did not start; see {folder() / 'app.log'}")


def open_app(*, browser: bool = True) -> int:
    if os.environ.get("CONTINUUM_JOB_REPORT"):
        print("The app is for people; an agent cannot open it.", file=sys.stderr)
        return 2
    server = start()
    print("Continuum is running. It keeps working when you close the browser; to stop it: "
          "continuum app stop")
    link = f"http://127.0.0.1:{server['port']}/?key={server['key']}"
    if browser and webbrowser.open(link):
        return 0
    print(f"Open this link (it is only for you): {link}")
    return 0


def serve() -> int:
    import uvicorn

    from continuum.app.jobs import Jobs
    from continuum.app.server import create_app
    from continuum.app.worker import Worker
    from continuum.interfaces.sdk import Continuum

    lock = Lock("app", folder())
    if not lock.acquire():
        return 0                                     # another start was faster
    _use_remembered_path()
    # the app may have been started from inside an agent's terminal
    os.environ.pop("CONTINUUM_JOB_REPORT", None)
    key_file = folder() / "key"
    if not key_file.exists():
        _private(key_file, secrets.token_urlsafe(32))
    key = key_file.read_text(encoding="utf-8").strip()
    with Continuum() as sdk:
        sdk.ensure_schema()
        jobs = Jobs(sdk.store, clock=sdk.clock, ids=sdk.ids, machine=machine())
        worker = Worker(jobs, sdk.coding, folder())
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", PORT))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        sock.listen(64)

        def end() -> None:
            server.should_exit = True

        server = uvicorn.Server(uvicorn.Config(
            create_app(worker, key, stop=end, on_schedules=start_at_login),
            log_level="warning", access_log=False, timeout_graceful_shutdown=2))
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        _private(folder() / "server.json",
                 json.dumps({"port": sock.getsockname()[1], "key": key, "pid": os.getpid()}))
        try:
            server.run(sockets=[sock])
        finally:
            worker.close()
            thread.join(timeout=10)
            (folder() / "server.json").unlink(missing_ok=True)
    lock.release()
    return 0


# ---- schedules need the app after a restart of the computer ------------------------------------


def _login_file() -> tuple[Path, str]:
    from continuum.coding.connect import command_path

    command = command_path()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return (base / "Microsoft/Windows/Start Menu/Programs/Startup/continuum.cmd",
                f'@start "" /min "{command}" app background\r\n')
    if sys.platform == "darwin":
        return (Path.home() / "Library/LaunchAgents/app.continuum.plist",
                '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>\n'
                "<key>Label</key><string>app.continuum</string>\n<key>ProgramArguments</key>"
                f"<array><string>{escape(command)}</string><string>app</string>"
                "<string>background</string></array>\n<key>RunAtLoad</key><true/>\n"
                "<key>AbandonProcessGroup</key><true/>\n</dict></plist>\n")
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (base / "autostart/continuum.desktop",
            "[Desktop Entry]\nType=Application\nName=Continuum\n"
            f'Exec="{command}" app background\nX-GNOME-Autostart-enabled=true\n')


def start_at_login(wanted: bool) -> None:
    """Start with the computer exactly while something is scheduled."""
    with contextlib.suppress(OSError):
        path, text = _login_file()
        if wanted:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        else:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(serve())
