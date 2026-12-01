"""The parent's half: owns the child process, turns its stdout into signals.

This is the only module in the package that imports Qt.

**Why a process and not a ``QThread``.**  ``BootWorker`` (``app/loader.py``)
is a thread because it waits on libVLC and does nothing else.  This job is
different in three ways that each rule a thread out:

* It is CPU-bound in Python for most of its life.  Parsing gigabytes of TSV
  holds the GIL, and a thread that holds the GIL does not merely slow the GUI
  down -- it stops it.  A separate interpreter has its own.
* It must be cancellable.  A Python thread cannot be killed; a process can.
* It must not be able to take the app down.  A ``MemoryError`` or a segfault
  inside a C extension halfway through a five-gigabyte build kills the child
  and leaves the app standing.

**The app-wide gate is a signal, not a call to ``setEnabled``.**  There is a
trap: ``SettingsWindow`` and the future Manage Data window are parented to
``MainWindow`` and Qt propagates disabled state to children *regardless of
the Qt.Window flag*, so ``main_window.setEnabled(False)`` would grey out the
very window showing the readout, including its own Cancel button.  The gate
therefore names what to disable rather than disabling a subtree:

    job.busy_changed.connect(lambda busy: page.setEnabled(not busy))

``LAYOUT.md`` §11.4 records this; do not replace it with a whole-window
disable without re-reading that note.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import paths, protocol
from .protocol import JobState
from ..frozen import worker_argv

#: How long a cancelled child is given to unwind before it is killed.
#: It has to close a SQLite connection and flush; a couple of seconds is
#: plenty, and the ceiling exists so a wedged child cannot hold the gate shut.
CANCEL_GRACE_MS = 8000


class OnlineDataJob(QObject):
    """Start, watch and cancel one online-data build.

    Single-flight by construction: ``start()`` returns ``False`` unless the
    job is idle or has finished: pressing whatever control ends up starting a
    build, while a build is already running, does nothing.  No queue, no
    restart, no second process.  ``LAYOUT.md`` §11.4.3 widens this to one data
    job at a time app-wide, because Match holds this database open and
    ``os.replace`` over an open file fails on Windows.
    """

    #: The job moved between the states in ``JobState``.
    state_changed = Signal(str)
    #: True while the rest of the app must be disabled.
    busy_changed = Signal(bool)
    #: One line for the readout, already human-readable.
    message = Signal(str)
    #: key, done, total (-1 when the total is not known)
    progress = Signal(str, int, int)
    #: key, "start" | "end", label
    step_changed = Signal(str, str, str)
    #: ok, a one-line summary
    finished = Signal(bool, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._buf = b""
        self._state = JobState.IDLE
        self._log = None
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.setInterval(CANCEL_GRACE_MS)
        self._kill_timer.timeout.connect(self._force_kill)
        self._result: tuple[bool, str] | None = None

    # ------------------------------------------------------------- state
    @property
    def state(self) -> str:
        return self._state

    @property
    def busy(self) -> bool:
        return self._state in JobState.BUSY

    @property
    def db_path(self) -> Path:
        return paths.online_data_db(create_parent=False)

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        was_busy = self.busy
        self._state = state
        self.state_changed.emit(state)
        if self.busy != was_busy:
            self.busy_changed.emit(self.busy)

    # ------------------------------------------------------------- control
    def start(self, offline: bool = False, data_dir: str | None = None) -> bool:
        """Launch the child.  ``False`` if a run is already in flight.

        ``offline`` rebuilds from whatever is already in the cache without
        touching the network -- useful after a schema change, and the mode the
        headless test drives so the test never depends on IMDb being up.
        ``data_dir`` moves the whole data folder, for the same reason.
        """
        if self._state in JobState.BUSY:
            self.message.emit("A build is already running.")
            return False

        self._buf = b""
        self._result = None
        self._set_state(JobState.STARTING)

        env = QProcessEnvironment.systemEnvironment()
        # Belt and braces with protocol.configure_stdio(): these two make the
        # child UTF-8 even before its first line of Python runs, which covers
        # anything the interpreter itself prints on the way up.
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONIOENCODING", "utf-8")

        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.SeparateChannels)
        proc.setProcessEnvironment(env)
        proc.setWorkingDirectory(str(paths.project_root()))
        proc.readyReadStandardOutput.connect(self._read_stdout)
        proc.readyReadStandardError.connect(self._read_stderr)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)
        self._proc = proc

        try:
            self._log = open(paths.log_file(), "a", encoding="utf-8")
        except OSError:
            self._log = None

        # -u as well as the env vars: unbuffered stdio is what makes the
        # readout live rather than arriving in 8 KB bursts.
        argv = worker_argv("app.online_data.worker")
        if offline:
            argv.append("--offline")
        if data_dir:
            argv += ["--data-dir", data_dir]
        proc.start(sys.executable, argv)
        self.message.emit("Starting…")
        return True

    def cancel(self) -> None:
        """Ask the child to stop, and kill it if it will not.

        The request goes down the child's stdin rather than through
        ``QProcess.terminate()``, which on Windows posts ``WM_CLOSE`` to
        top-level windows -- and a console child has none, so it does
        nothing.  See ``protocol``.
        """
        if self._proc is None or self._state not in JobState.BUSY:
            return
        self._set_state(JobState.CANCELLING)
        self.message.emit("Cancelling…")
        try:
            self._proc.write((protocol.encode(protocol.CANCEL) + "\n").encode())
            self._proc.closeWriteChannel()
        except Exception:                       # noqa: BLE001
            pass
        self._kill_timer.start()

    def _force_kill(self) -> None:
        if self._proc is not None and self._proc.state() != QProcess.NotRunning:
            self.message.emit("Child did not stop; killing it.")
            self._proc.kill()

    # --------------------------------------------------------------- input
    def _read_stdout(self) -> None:
        """Split the pipe into lines.

        A pipe read is not a line read: a message can arrive in two chunks
        and two messages can arrive in one.  The tail stays in ``_buf`` until
        its newline turns up.
        """
        assert self._proc is not None
        self._buf += bytes(self._proc.readAllStandardOutput())
        while b"\n" in self._buf:
            raw, self._buf = self._buf.split(b"\n", 1)
            line = raw.decode("utf-8", "replace")
            msg = protocol.decode(line)
            if msg is None:
                if line.strip():
                    self.message.emit(line.strip())
                continue
            self._dispatch(msg)

    def _read_stderr(self) -> None:
        assert self._proc is not None
        text = bytes(self._proc.readAllStandardError()).decode("utf-8", "replace")
        if self._log is not None:
            self._log.write(text)
            self._log.flush()

    def _dispatch(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == protocol.STATE:
            # Only STARTING is allowed to become RUNNING.  The child announces
            # itself a moment after launch, and a Cancel pressed inside that
            # window has already moved us to CANCELLING -- adopting RUNNING
            # here would silently undo it and leave the UI claiming the build
            # is proceeding after the user stopped it.
            #
            # The child's terminal states are ignored entirely: the job settles
            # on process exit (`_on_finished`), so `busy` can never clear while
            # a child is still alive and holding the build database open.
            if msg.get("state") == JobState.RUNNING and self._state == JobState.STARTING:
                self._set_state(JobState.RUNNING)
        elif kind == protocol.STEP:
            key = msg.get("key", "")
            phase = msg.get("phase", "")
            label = msg.get("label", key)
            self.step_changed.emit(key, phase, label)
            if phase == protocol.START:
                self.message.emit(label)
        elif kind == protocol.PROGRESS:
            total = msg.get("total")
            self.progress.emit(
                msg.get("key", ""), int(msg.get("done") or 0),
                int(total) if total else -1,
            )
        elif kind == protocol.LOG:
            self.message.emit(str(msg.get("msg", "")))
        elif kind == protocol.ERROR:
            self.message.emit("Error: " + str(msg.get("msg", "")))
        elif kind == protocol.DONE:
            ok = bool(msg.get("ok"))
            if ok:
                mb = int(msg.get("bytes") or 0) / 2**20
                self._result = (
                    True,
                    f"online_data.db built — {mb:,.0f} MB in "
                    f"{msg.get('elapsed', 0):.0f}s",
                )
            elif msg.get("cancelled"):
                self._result = (False, "Cancelled.")
            else:
                self._result = (False, "Build failed — see logs/online_data.log")

    # ---------------------------------------------------------------- exit
    def _on_error(self, err: QProcess.ProcessError) -> None:
        if err == QProcess.FailedToStart:
            self._result = (False, f"Could not start {sys.executable}")
            self._settle(JobState.FAILED)

    def _on_finished(self, code: int, status: QProcess.ExitStatus) -> None:
        self._kill_timer.stop()
        self._read_stdout()          # drain whatever arrived with the exit
        if self._log is not None:
            self._log.close()
            self._log = None

        if status == QProcess.CrashExit and self._state == JobState.CANCELLING:
            final = JobState.CANCELLED
        elif code == 0:
            final = JobState.FINISHED
        elif code == 2:
            final = JobState.CANCELLED
        else:
            final = JobState.FAILED
        self._settle(final)

    def _settle(self, final: str) -> None:
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None
        if self._result is None:
            self._result = (
                final == JobState.FINISHED,
                {JobState.FINISHED: "Done.",
                 JobState.CANCELLED: "Cancelled.",
                 JobState.FAILED: "Build failed — see logs/online_data.log"}[final],
            )
        self._set_state(final)
        ok, summary = self._result
        self.message.emit(summary)
        self.finished.emit(ok, summary)
