# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""``python -m continuum.app.child SECONDS -- PROGRAM ...``: a program that never outlives
the app. The app holds this process's standard input; when the app ends, for whatever
reason, the pipe closes and the whole process tree is stopped. The program's own input is
the file named by CONTINUUM_CHILD_INPUT. Exits with the program's code, or 124 after
SECONDS. Standard library only."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading

TIMED_OUT = 124
STOPPED = 125
_WINDOWS = sys.platform == "win32"


def _stop(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(OSError):
        if _WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S603,S607
                           capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def main() -> int:
    seconds, argv = float(sys.argv[1]), sys.argv[3:]
    env = dict(os.environ)
    given = env.pop("CONTINUUM_CHILD_INPUT", None) or os.devnull
    with open(given, "rb") as source:
        try:
            proc = subprocess.Popen(argv, stdin=source, env=env,  # noqa: S603
                                    start_new_session=not _WINDOWS)
        except OSError as exc:
            print(f"{type(exc).__name__}: {exc}", flush=True)
            return 127
    stopped = threading.Event()

    def watch() -> None:
        with contextlib.suppress(OSError, ValueError):
            while os.read(0, 1):
                pass
        stopped.set()
        _stop(proc)

    threading.Thread(target=watch, daemon=True).start()
    try:
        code = proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        _stop(proc)
        proc.wait()
        return TIMED_OUT
    return STOPPED if stopped.is_set() else code if code >= 0 else 128 - code


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)              # the watching thread may still wait for input
