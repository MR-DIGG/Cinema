"""The built app (``Cinema.exe``) versus a run from source.

From source, a background worker is ``python -u -m app.<x>.worker``.  The
built app has no ``python`` to hand those flags to, so it starts *itself*
with ``--worker app.<x>.worker`` and ``main.py`` hands that straight to the
worker module before any Qt is loaded (``run_worker_if_asked``).

Imports no Qt: the worker side of this runs in a process that must not load it.
"""

from __future__ import annotations

import os
import sys

#: True inside the built ``Cinema.exe`` (PyInstaller).
FROZEN = bool(getattr(sys, "frozen", False))

#: The flag the built app passes itself to run a worker.
WORKER_ARG = "--worker"

#: The only modules ``--worker`` will run.
WORKER_MODULES = ("app.local_data.worker", "app.online_data.worker")


def worker_argv(module: str) -> list[str]:
    """The arguments to give ``sys.executable`` to run ``module`` as a worker."""
    if FROZEN:
        return [WORKER_ARG, module]
    # -u: unbuffered stdio, so progress arrives line by line.
    return ["-u", "-m", module]


def _open_std(fd: int, mode: str):
    """A text stream on standard handle ``fd``, or None if there is none.

    A windowed exe may start with ``sys.stdout`` etc. set to None even when
    its parent handed it pipes; the pipes are still there, so open them."""
    kwargs = dict(encoding="utf-8", errors="replace", closefd=False)
    if mode == "w":
        kwargs.update(buffering=1, newline="\n")
    try:
        return open(fd, mode, **kwargs)
    except (OSError, ValueError):
        pass
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        import msvcrt
        get = ctypes.windll.kernel32.GetStdHandle
        get.restype = ctypes.c_void_p
        handle = get((-10, -11, -12)[fd])
        if not handle or handle == ctypes.c_void_p(-1).value:
            return None
        flags = os.O_RDONLY if mode == "r" else os.O_WRONLY
        new_fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
        return open(new_fd, mode, **kwargs)
    except Exception:
        return None


def run_worker_if_asked(argv: list[str]) -> None:
    """If ``argv`` is ``<exe> --worker <module> ...``, run that worker and
    exit the process with its exit code.  Otherwise return and do nothing."""
    if len(argv) < 3 or argv[1] != WORKER_ARG:
        return
    module = argv[2]
    if module not in WORKER_MODULES:
        print("cinema: unknown worker %r" % module, file=sys.stderr)
        sys.exit(2)
    for fd, name, mode in ((0, "stdin", "r"), (1, "stdout", "w"),
                           (2, "stderr", "w")):
        if getattr(sys, name) is None:
            stream = _open_std(fd, mode)
            if stream is not None:
                setattr(sys, name, stream)
    os.environ.setdefault("PYTHONUTF8", "1")
    import importlib
    sys.argv = [module] + list(argv[3:])
    code = 0
    try:
        code = importlib.import_module(module).main(list(argv[3:])) or 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except BaseException:
        # Never let a worker fall through to a crash dialog: nobody would see
        # it, and the app would wait on it forever.
        import tempfile
        import traceback
        text = traceback.format_exc()
        try:
            if sys.stderr is not None:
                sys.stderr.write(text)
        except Exception:
            pass
        try:
            log = os.path.join(tempfile.gettempdir(), "cinema-worker-error.log")
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except Exception:
            pass
        code = 1
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except Exception:
            pass
    # ``os._exit``: a reader thread still blocked on stdin must not hold the
    # process open at shutdown.
    os._exit(code)
