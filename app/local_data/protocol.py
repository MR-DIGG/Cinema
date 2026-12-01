"""The contract between the two processes.  Both sides import this file.

**This is deliberately a near-copy of ``app/online_data/protocol.py`` and must
not be merged with it.**  The two packages are separate systems: the catalogue
feature's only job is to produce ``online_data.db``, this one's is to produce
``local_data.db`` and ``matched_data.db``, and either must remain movable,
changeable and deletable without disturbing the other.  A shared ``app/jobs/``
package would couple them permanently to save one file.  Two similar files is
the intended cost.

**stdout carries the protocol; stderr carries human text.**  One
newline-terminated JSON object per line on stdout, nothing else ever written
there -- so a stray ``print`` cannot corrupt the stream, because there are no
stray prints: everything human goes to stderr and lands in
``logs/local_data.log``.

**Cancellation travels the other way, over the child's stdin.**  Not
``QProcess.terminate()``: on Windows that posts ``WM_CLOSE`` to top-level
windows, and a console child has none, so it is a no-op exactly where it
matters.  The child polls stdin between chunks, sees ``{"t":"cancel"}``, and
unwinds cleanly.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any, TextIO

PROTOCOL_VERSION = 1

# ------------------------------------------------------------- message kinds
# child -> parent
STATE = "state"
STEP = "step"
PROGRESS = "progress"
LOG = "log"
DONE = "done"
ERROR = "error"

# parent -> child
CANCEL = "cancel"


class JobState:
    """The parent's state machine.  Strings, because they cross a pipe."""

    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    CANCELLING = "cancelling"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"

    #: States in which the rest of the app must be disabled.
    BUSY = frozenset({STARTING, RUNNING, CANCELLING})

    #: States a run can end in.
    TERMINAL = frozenset({FINISHED, FAILED, CANCELLED})


# ------------------------------------------------------------------- stages
# Unlike the catalogue build, which is one long pipeline, this worker runs
# exactly one stage per invocation -- three buttons, three runs.

STAGE_SCAN = "scan"
STAGE_PROBE = "probe"
STAGE_MATCH = "match"
STAGES = (STAGE_SCAN, STAGE_PROBE, STAGE_MATCH)

STAGE_LABELS = {
    STAGE_SCAN: "Scanning folders",
    STAGE_PROBE: "Reading media files",
    STAGE_MATCH: "Matching to the catalogue",
}

# --------------------------------------------------------------- step labels
# Declared here rather than invented at the call site so the parent can show a
# step list before the child has reported anything, and so a typo in a key is
# an AttributeError instead of a step that silently never completes.

STEP_PREFLIGHT = "preflight"

STEP_SCAN_WALK = "scan.walk"
STEP_SCAN_MOVES = "scan.moves"
STEP_SCAN_SWEEP = "scan.sweep"

STEP_PROBE_PLAN = "probe.plan"
STEP_PROBE_RUN = "probe.run"

STEP_MATCH_INDEX = "match.index"
STEP_MATCH_PARSE = "match.parse"
STEP_MATCH_RESOLVE = "match.resolve"
STEP_MATCH_WRITE = "match.write"
STEP_MATCH_PUBLISH = "match.publish"

STEP_ORDER = {
    STAGE_SCAN: (STEP_PREFLIGHT, STEP_SCAN_WALK, STEP_SCAN_MOVES, STEP_SCAN_SWEEP),
    STAGE_PROBE: (STEP_PREFLIGHT, STEP_PROBE_PLAN, STEP_PROBE_RUN),
    STAGE_MATCH: (STEP_PREFLIGHT, STEP_MATCH_INDEX, STEP_MATCH_PARSE,
                  STEP_MATCH_RESOLVE, STEP_MATCH_WRITE, STEP_MATCH_PUBLISH),
}

STEP_LABELS = {
    STEP_PREFLIGHT: "Checking prerequisites",
    STEP_SCAN_WALK: "Walking the root folders",
    STEP_SCAN_MOVES: "Reconciling moved files",
    STEP_SCAN_SWEEP: "Marking files that are gone",
    STEP_PROBE_PLAN: "Working out what needs probing",
    STEP_PROBE_RUN: "Running ffprobe",
    STEP_MATCH_INDEX: "Indexing catalogue titles",
    STEP_MATCH_PARSE: "Reading filenames",
    STEP_MATCH_RESOLVE: "Scoring candidates",
    STEP_MATCH_WRITE: "Building the library",
    STEP_MATCH_PUBLISH: "Publishing matched_data.db",
}

START = "start"
END = "end"


# ------------------------------------------------------------------ encoding

def encode(kind: str, **fields: Any) -> str:
    """One message, as the single line that goes on the wire."""
    return json.dumps({"t": kind, **fields}, ensure_ascii=False,
                      separators=(",", ":"))


def decode(line: str) -> dict | None:
    """Parse one line.  ``None`` for anything that is not a message.

    The parent must tolerate junk on stdout: a C-level library, a Windows
    console warning or an unflushed buffer can all inject a line we did not
    write.  Dropping it is correct; crashing the readout is not.
    """
    line = line.strip()
    if not line or line[0] != "{":
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and "t" in obj else None


class Emitter:
    """The child's writing end.  Flushes every line; throttles progress.

    Throttling is not cosmetic.  A large library is tens of thousands of files
    and Probe finishes several a second; a message per file would spend more
    time in ``json.dumps`` than in the work and would drown the parent's event
    loop.  ``PROGRESS`` is rate-limited per step, and every other kind always
    goes out immediately -- so a step boundary or an error is never the message
    that got dropped.
    """

    def __init__(self, stream: TextIO | None = None, interval: float = 0.25):
        self._out = stream if stream is not None else sys.stdout
        self._interval = interval
        self._last: dict[str, float] = {}
        self._t0 = time.monotonic()

    def _write(self, kind: str, **fields: Any) -> None:
        self._out.write(encode(kind, **fields) + "\n")
        self._out.flush()

    def elapsed(self) -> float:
        return time.monotonic() - self._t0

    def state(self, state: str, **extra: Any) -> None:
        self._write(STATE, state=state, **extra)

    def step(self, key: str, phase: str, label: str | None = None, **extra: Any) -> None:
        self._write(STEP, key=key, phase=phase,
                    label=label if label is not None else STEP_LABELS.get(key, key),
                    **extra)
        # A step boundary resets the throttle so the first progress line of a
        # new step appears at once rather than up to `interval` late.
        self._last.pop(key, None)

    def progress(self, key: str, done: int, total: int | None = None,
                 unit: str = "", note: str = "", force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last.get(key, 0.0) < self._interval:
            return
        self._last[key] = now
        self._write(PROGRESS, key=key, done=done, total=total, unit=unit, note=note)

    def log(self, msg: str, level: str = "info") -> None:
        self._write(LOG, msg=msg, level=level)

    def error(self, msg: str, key: str = "", fatal: bool = True) -> None:
        self._write(ERROR, msg=msg, key=key, fatal=fatal)

    def done(self, ok: bool, **extra: Any) -> None:
        self._write(DONE, ok=ok, elapsed=round(self.elapsed(), 1), **extra)


def configure_stdio() -> None:
    """Force UTF-8, line-buffered, ``\\n`` line endings on the child's stdio.

    Three separate Windows defaults would otherwise break the stream: the
    console codepage would mangle film titles and the word *Cinéma*; text mode
    would translate ``\\n`` into ``\\r\\n`` and put a stray ``\\r`` on the end
    of every JSON line the parent splits out; and a pipe (as opposed to a
    console) is block-buffered, so progress would arrive in 8 KB bursts instead
    of as it happens.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace", newline="\n")
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass


class Cancelled(Exception):
    """Raised inside the child when a cancel message has been seen."""
