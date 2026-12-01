"""The parent's half: owns the child process, turns its stdout into signals.

**This is the only module in the package that imports Qt**, which is the whole
reason the package is shaped the way it is — see ``__init__``.  The child is
launched as ``-m app.local_data.worker`` and must not drag Qt into a process
with no event loop and no display.

It is deliberately a near-copy of ``app.online_data.job``, and does not import
it.  ``LAYOUT.md`` §11.4.3 records why: the two systems have to stay movable,
changeable and deletable without each other, and a shared ``app/jobs/`` package
would couple them permanently.  Two similar files is the intended cost.

**One stage per invocation.**  Scan, Probe and Match are separate runs of the
same child; the window gates them in order (§11.4.1) and this class refuses a
second start while one is in flight.  ``LAYOUT.md`` §11.4.3 widens that to one
data job at a time *app-wide*, catalogue fetch included, because Match holds
``online_data.db`` open and ``os.replace`` over an open file fails on Windows.
That wider gate lives in the window, which owns both jobs.

**Exit 3 is not a failure.**  The child uses it for a missing precondition —
no roots, nothing scanned, no catalogue, no ffprobe — and pairs it with a
sentence written for a person to read.  The window shows that sentence rather
than inventing one, so this class keeps it separate from the failure path.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import paths, protocol
from .protocol import JobState
from ..frozen import worker_argv

#: How long a cancelled child is given to unwind before it is killed.  It has
#: to close a SQLite connection and flush; a couple of seconds is plenty, and
#: the ceiling exists so a wedged child cannot hold the gate shut for ever.
CANCEL_GRACE_MS = 8000

#: The child's exit code for a missing precondition, distinct from a failure.
EXIT_UNAVAILABLE = 3


class LocalDataJob(QObject):
    """Start, watch and cancel one Scan, Probe or Match run."""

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
    #: A precondition is missing, and this is the sentence to show.  Separate
    #: from ``finished`` because it is not a failure and must not read as one.
    unavailable = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._buf = b""
        self._state = JobState.IDLE
        self._stage = ""
        self._log = None
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.setInterval(CANCEL_GRACE_MS)
        self._kill_timer.timeout.connect(self._force_kill)
        self._result: tuple[bool, str] | None = None
        self._unavailable: str | None = None

    # -------------------------------------------------------------- state
    @property
    def state(self) -> str:
        return self._state

    @property
    def busy(self) -> bool:
        return self._state in JobState.BUSY

    @property
    def stage(self) -> str:
        """Which stage is running, or the last one that ran."""
        return self._stage

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        was_busy = self.busy
        self._state = state
        self.state_changed.emit(state)
        if self.busy != was_busy:
            self.busy_changed.emit(self.busy)

    # ------------------------------------------------------------ control
    def start(self, stage: str, data_dir: str | None = None,
              force: bool = False) -> bool:
        """Launch one stage.  ``False`` if a run is already in flight."""
        if stage not in protocol.STAGES:
            raise ValueError(f"unknown stage: {stage!r}")
        if self._state in JobState.BUSY:
            self.message.emit("A data job is already running.")
            return False

        self._buf = b""
        self._result = None
        self._unavailable = None
        self._stage = stage
        self._set_state(JobState.STARTING)

        env = QProcessEnvironment.systemEnvironment()
        # Belt and braces with protocol.configure_stdio(): these two make the
        # child UTF-8 before its first line of Python runs, which covers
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
        argv = worker_argv("app.local_data.worker") + ["--stage", stage]
        if data_dir:
            argv += ["--data-dir", data_dir]
        if force:
            argv.append("--force")
        proc.start(sys.executable, argv)
        self.message.emit(protocol.STAGE_LABELS.get(stage, stage) + "…")
        return True

    def cancel(self) -> None:
        """Ask the child to stop, and kill it if it will not.

        The request goes down the child's stdin rather than through
        ``QProcess.terminate()``, which on Windows posts ``WM_CLOSE`` to
        top-level windows -- and a console child has none, so it does nothing.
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

    # ---------------------------------------------------------------- input
    def _read_stdout(self) -> None:
        """Split the pipe into lines.

        A pipe read is not a line read: a message can arrive in two chunks and
        two messages can arrive in one.  The tail stays in ``_buf`` until its
        newline turns up.
        """
        if self._proc is None:
            return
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
        if self._proc is None:
            return
        text = bytes(self._proc.readAllStandardError()).decode("utf-8", "replace")
        if self._log is not None:
            self._log.write(text)
            self._log.flush()

    def _dispatch(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == protocol.STATE:
            # Only STARTING may become RUNNING.  The child announces itself a
            # moment after launch, and a Cancel pressed inside that window has
            # already moved us to CANCELLING -- adopting RUNNING here would
            # silently undo it and leave the UI claiming the stage is still
            # going after the user stopped it.
            if (msg.get("state") == JobState.RUNNING
                    and self._state == JobState.STARTING):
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
            # An unavailable run reports its reason through DONE as well, and
            # showing the same sentence twice reads as two problems.
            if not msg.get("fatal") or self._unavailable is None:
                self.message.emit(str(msg.get("msg", "")))
        elif kind == protocol.DONE:
            self._absorb_done(msg)

    def _absorb_done(self, msg: dict) -> None:
        stage = self._stage.capitalize()
        if msg.get("unavailable"):
            self._unavailable = str(msg.get("reason", "")) or "Not available yet."
            self._result = (False, self._unavailable)
            return
        if msg.get("ok"):
            counts = " · ".join(
                f"{v:,} {k[2:].replace('_', ' ')}"
                for k, v in sorted(msg.items())
                if k.startswith("n_") and isinstance(v, int)
            )
            summary = f"{stage} finished"
            if counts:
                summary += f" — {counts}"
            elapsed = msg.get("elapsed")
            if elapsed:
                summary += f" in {float(elapsed):.0f}s"
            self._result = (True, summary)
        elif msg.get("cancelled"):
            self._result = (False, "Cancelled.")
        else:
            self._result = (False, f"{stage} failed — see logs/local_data.log")

    # ----------------------------------------------------------------- exit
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
        elif code == EXIT_UNAVAILABLE:
            # Not a failure.  The stage could not run because something before
            # it has not happened, and the child said which in a sentence.
            final = JobState.FAILED
        else:
            final = JobState.FAILED
        self._settle(final)

    def _settle(self, final: str) -> None:
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None
        stage = self._stage.capitalize()
        if self._result is None:
            self._result = (
                final == JobState.FINISHED,
                {JobState.FINISHED: f"{stage} finished.",
                 JobState.CANCELLED: "Cancelled.",
                 JobState.FAILED: f"{stage} failed — see logs/local_data.log",
                 }[final],
            )
        self._set_state(final)
        ok, summary = self._result
        if self._unavailable is not None:
            self.unavailable.emit(self._unavailable)
        self.message.emit(summary)
        self.finished.emit(ok, summary)

    # ---------------------------------------------------------------- paths
    @property
    def local_db(self) -> Path:
        return paths.local_data_db(create_parent=False)

    @property
    def matched_db(self) -> Path:
        return paths.matched_data_db(create_parent=False)
