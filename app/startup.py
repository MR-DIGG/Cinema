"""Cinéma as a background app — §11.11.  Four things, all about the process
rather than a window: the sign-in registration, the taskbar identity, the
channel a second launch uses to raise the first, and the ``--hidden`` flag
that ties them together.

**A registry Run entry, not a Startup-folder shortcut.**  Both start a
program at sign-in; three things settle it.  A ``.lnk`` cannot be written
without COM (``IShellLink`` through ``pywin32`` or a ``ctypes`` COM dance),
and this project's runtime is PySide6 and python-vlc and stays that way.  A
Run value is one ``winreg.SetValueEx`` and is idempotent — writing the same
string twice is the same entry, where a shortcut is a file that can be
duplicated, renamed or half-written.  And a Run entry appears in Task Manager
→ Startup apps and in Settings → Apps → Startup, where the user can switch it
off without ever opening Cinéma — a second way off that the app does not
have to build, and the one place a Windows user already looks.

**Everything here returns a report rather than raising** — ``StartupReport``
and ``AppIdentityReport`` — on ``window_decoration``'s terms and for its
reason: a best-effort call that cannot say whether it took effect is not
best-effort, it is unfalsifiable.  ``apply`` in particular writes and then
*reads the registry again*, so the report says what the entry actually holds
and never what the code meant to put there.  Off Windows every registry and
shell call is a no-op that says so in the report.  Nothing here may raise
into the UI.

**Two launches, one window.**  The second copy of the app used to sit on a
four-second "already running" splash and exit.  Now it asks the first copy to
show itself over a ``QLocalServer`` channel (a named pipe on Windows, a socket
file elsewhere) and exits at once — ``ask_running_copy_to_show`` is the
second copy's half and ``ShowRequestServer`` the first copy's.  Both halves
live in this module, beside the channel name they share, because the protocol
is one line (``show\\n``) and a protocol split across two files is one that
drifts.  The splash stays only as the fallback for a first copy that does not
answer — one that predates this patch, or one that is wedged.
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

#: The argument a sign-in start passes: no splash, no window, just the tray.
HIDDEN_ARG = "--hidden"

#: The current user's Run key.  ``HKEY_CURRENT_USER`` and not the machine's:
#: the entry is the signed-in user's choice, and writing the machine's key
#: needs elevation the app does not have and should not ask for.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: The value name under it — what Task Manager's Startup apps page prints.
RUN_VALUE = "Cinéma"

#: The AppUserModelID.  Without one, Windows groups every ``python.exe``
#: window under one taskbar button wearing Python's icon; with it, Cinéma's
#: windows group under Cinéma's own button and icon.
APP_USER_MODEL_ID = "Cinema.Cinema"

#: The one line of the show-me protocol.
SHOW_REQUEST = b"show"

#: Whether this platform has a registry to write and a shell to name.
SUPPORTED = sys.platform.startswith("win")

#: True inside the built ``Cinema.exe``.  The built app is its own launcher:
#: the Run entry and the shortcuts name the exe itself, with no interpreter
#: and no ``main.py``.
from .frozen import FROZEN  # noqa: E402


# ------------------------------------------------------------- the command

def startup_command(executable: Optional[str] = None) -> str:
    """What the Run entry holds: ``"<python>" "<main.py>" --hidden``.

    ``pythonw.exe`` when it exists beside the interpreter, because
    ``python.exe`` opens a console window at sign-in and a console that
    appears on every login for an app that starts hidden is the first thing
    the user would switch off.  ``sys.executable`` otherwise — a venv or an
    embedded Python that ships no ``pythonw``.

    ``main.py`` is located from THIS module's own path (``app/startup.py`` is
    ``<root>/app/startup.py``), never from the working directory: a Run entry
    sets no cwd, so a relative path there would resolve against
    ``%SystemRoot%\\System32`` and the entry would silently do nothing.
    Both paths are quoted because ``Program Files`` and the user's name can
    hold spaces.

    ``executable`` is the test's seam — the ``pythonw`` preference can only be
    exercised against a folder the test lays out itself.
    """
    if FROZEN and executable is None:
        return '"%s" %s' % (Path(sys.executable), HIDDEN_ARG)
    return '"%s" "%s" %s' % (windowed_python(executable), main_script(),
                             HIDDEN_ARG)


def windowed_python(executable: Optional[str] = None) -> Path:
    """The interpreter a start with no console uses: ``pythonw.exe`` beside
    ``sys.executable`` (or ``executable``, the test's seam) when it exists,
    else the interpreter itself.  Shared by the Run entry and the shortcuts
    (``app/shortcut.py``), so the two ways in cannot name two Pythons."""
    if FROZEN and not executable:
        return Path(sys.executable)
    python = Path(executable) if executable else Path(sys.executable)
    windowed = python.with_name("pythonw.exe")
    return windowed if windowed.is_file() else python


def main_script() -> Path:
    """``<root>/main.py``, from this module's own path — never the working
    directory, which neither a Run entry nor a shortcut is obliged to set."""
    return Path(__file__).resolve().parents[1] / "main.py"


# ------------------------------------------------------------ the registry

class WinRegistry:
    """The real thing: ``HKCU\\...\\Run`` through ``winreg``.  Three methods
    and nothing else, so ``DictRegistry`` can stand in for it exactly."""

    def read(self) -> Optional[str]:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, RUN_VALUE)
        except FileNotFoundError:
            return None
        return str(value)

    def write(self, command: str) -> None:
        import winreg
        # ``CreateKeyEx`` and not ``OpenKey``: the Run key exists on every
        # user hive Windows makes, but a write that creates it if not is the
        # idempotent one.
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, str(command))

    def delete(self) -> None:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_VALUE)
        except FileNotFoundError:
            pass                    # not registered is what delete wants


class DictRegistry:
    """The same three methods over a dict — the seam the smoke test drives
    the registration through, and the only way the logic runs off Windows."""

    def __init__(self, entries=None):
        self.entries: dict = dict(entries or {})

    def read(self) -> Optional[str]:
        return self.entries.get(RUN_VALUE)

    def write(self, command: str) -> None:
        self.entries[RUN_VALUE] = str(command)

    def delete(self) -> None:
        self.entries.pop(RUN_VALUE, None)


def platform_registry():
    """``WinRegistry()`` where there is a registry, ``None`` where there is
    not — and ``None`` is a state the reports know how to describe."""
    return WinRegistry() if SUPPORTED else None


# -------------------------------------------------------------- the report

#: The five sentences the Startup screen prints, in one place so the screen
#: and the smoke test cannot each have their own wording.
NOT_SUPPORTED_TEXT = "Windows only — nothing to register on this system."
NOT_REGISTERED_TEXT = "Not registered."
REGISTERED_TEXT = "Registered — Windows will run: %s"
STALE_TEXT = "Registered, but pointing at %s"
FAILED_TEXT = "Could not write the startup entry: %s"


@dataclass
class StartupReport:
    """What the Run entry holds NOW, beside what it should hold.

    ``command`` is read back from the registry after every write, which is
    what lets ``stale`` exist: an entry whose command is not ``wanted`` is one
    written by an older folder or an older Python — the app moved, or Python
    was reinstalled — and it will run nothing at the next sign-in while the
    switch still says On.  That is the lie the Startup screen's status line
    exists to catch, and it can only catch it by reading, not by remembering.
    """

    supported: bool
    registered: bool = False
    command: str = ""
    wanted: str = ""
    error: str = ""

    @property
    def failed(self) -> bool:
        """A raise on the way — the one thing the caller should say out loud
        (``window_decoration.warn_once`` reads exactly this)."""
        return bool(self.error)

    @property
    def stale(self) -> bool:
        return self.registered and self.command != self.wanted

    def describe(self) -> str:
        """The sentence for the screen.  A failure first — it is the one
        state the user can do something about — then the platform, then what
        the entry holds."""
        if self.failed:
            return FAILED_TEXT % self.error
        if not self.supported:
            return NOT_SUPPORTED_TEXT
        if not self.registered:
            return NOT_REGISTERED_TEXT
        if self.stale:
            return STALE_TEXT % self.command
        return REGISTERED_TEXT % self.command


class StartupRegistration:
    """The Run entry, read and written through one registry object.

    ``apply`` writes or deletes and then **reads again**, returning the second
    read: a report built from what the code intended would pass a test in
    which the write silently did nothing.  ``reconcile`` runs at every boot
    and is the reason a moved folder does not silently break sign-in: the
    entry is a string in the registry that nothing updates when the project
    folder moves or Python is reinstalled, and the next boot is the first
    moment anything can notice — so it re-writes a missing or stale entry
    when the preference is On, and touches nothing when it is Off (an entry
    the user removed in Task Manager is not put back behind their back; only
    the switch does that).
    """

    def __init__(self, registry=None):
        self.registry = registry if registry is not None else platform_registry()

    def read(self) -> StartupReport:
        wanted = startup_command()
        if self.registry is None:
            return StartupReport(supported=False, wanted=wanted)
        try:
            command = self.registry.read()
        except Exception as exc:
            return StartupReport(supported=True, wanted=wanted, error=repr(exc))
        return StartupReport(supported=True, registered=command is not None,
                             command=command or "", wanted=wanted)

    def apply(self, enabled: bool) -> StartupReport:
        if self.registry is None:
            return self.read()
        error = ""
        try:
            if enabled:
                self.registry.write(startup_command())
            else:
                self.registry.delete()
        except Exception as exc:
            error = repr(exc)
        report = self.read()
        if error and not report.error:
            report.error = error
        return report

    def reconcile(self, enabled: bool) -> StartupReport:
        report = self.read()
        if not enabled or self.registry is None:
            return report
        if not report.registered or report.stale:
            return self.apply(True)
        return report


# ----------------------------------------------------- the taskbar identity

@dataclass
class AppIdentityReport:
    """What ``set_app_user_model_id`` did — ``DecorationReport``'s shape.
    ``hresult`` is the shell's answer (``0`` is ``S_OK``); ``skipped`` names
    the platform when there was nothing to ask."""

    app_id: str
    skipped: str = ""
    hresult: Optional[int] = None
    error: str = ""

    @property
    def failed(self) -> bool:
        return bool(self.error or self.hresult)


def set_app_user_model_id() -> AppIdentityReport:
    """Name the process to the shell — **before any window is created**.

    The AppUserModelID is read by the taskbar when a window is first shown;
    set after that, the windows already up stay grouped under ``python.exe``
    with Python's icon on the button, and only later ones move.  ``main()``
    therefore calls this before ``QApplication`` exists, which is also before
    the splash.  Off Windows there is no shell to tell, and the report says so.
    """
    report = AppIdentityReport(app_id=APP_USER_MODEL_ID)
    if not SUPPORTED:
        report.skipped = sys.platform
        return report
    try:
        import ctypes
        report.hresult = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APP_USER_MODEL_ID)
    except Exception as exc:                    # pragma: no cover
        report.error = repr(exc)
    return report


# ---------------------------------------------------- the show-me handshake

def instance_channel(root) -> str:
    """The channel name for one data folder: ``cinema-`` and sixteen hex
    characters of the folder's SHA-1.

    Per data folder, like the run lock, so a test copy on a sandbox and the
    real app on ``%LOCALAPPDATA%`` never answer each other.  Hashed rather
    than spelled, and ASCII by construction, because the name becomes a
    Windows pipe name (``\\\\.\\pipe\\<name>``) and a socket filename
    elsewhere, and ``Cinéma`` with an accent and a drive letter is neither.
    """
    digest = hashlib.sha1(str(root).encode("utf-8")).hexdigest()
    return "cinema-" + digest[:16]


def ask_running_copy_to_show(name: str, timeout_ms: int = 500) -> bool:
    """The second copy's half: connect, say ``show``, leave.

    ``True`` means the line reached the running copy and ``main()`` may exit
    with nothing on screen.  Every wait is bounded by ``timeout_ms`` because
    the copy that holds the lock may be one that predates this channel, or one
    that is wedged — and a second launch that hangs on the first is worse than
    the splash it replaces.
    """
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(SHOW_REQUEST + b"\n")
    sock.waitForBytesWritten(timeout_ms)
    # What was asked for is that nothing is left unsent, and ``bytesToWrite``
    # is the question; ``waitForBytesWritten`` answers False on a buffer
    # that was already flushed, which is not a failure.
    delivered = sock.bytesToWrite() == 0
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.UnconnectedState:
        sock.waitForDisconnected(timeout_ms)
    return delivered


class ShowRequestServer(QLocalServer):
    """The first copy's half: listen on the channel and emit
    ``show_requested`` for every ``show`` line that arrives.

    ``start`` removes a stale server of the same name before listening: on
    Unix the channel is a socket file that a crashed copy leaves behind, and
    ``listen`` refuses the name while it is there.  On Windows the call is a
    no-op — a pipe dies with its process.  The lock is what stops two live
    copies listening at once, so removing the name is never taking it from
    someone.

    The line is read when it is there, not when the connection is: the
    client writes after connecting, and ``newConnection`` can fire before the
    bytes have landed.  Anything that is not ``show`` is ignored rather than
    answered — there is one request in this protocol, and an unknown one is
    most likely a future copy talking to an older one.
    """

    show_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.newConnection.connect(self._on_new_connection)

    def start(self, name: str) -> bool:
        QLocalServer.removeServer(name)
        return self.listen(name)

    def _on_new_connection(self):
        while self.hasPendingConnections():
            sock = self.nextPendingConnection()
            if sock is None:                    # pragma: no cover
                break
            sock.readyRead.connect(lambda s=sock: self._read_lines(s))
            sock.disconnected.connect(sock.deleteLater)
            self._read_lines(sock)

    def _read_lines(self, sock):
        while sock.canReadLine():
            line = bytes(sock.readLine()).strip()
            if line == SHOW_REQUEST:
                self.show_requested.emit()
