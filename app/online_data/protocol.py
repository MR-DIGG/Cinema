"""The contract between the two processes.  Both sides import this file.

**stdout carries the protocol; stderr carries human text.**  That split is
the whole design.  One newline-terminated JSON object per line on stdout,
nothing else ever written there -- so a stray ``print`` in the pipeline
cannot corrupt the stream, because there are no stray prints: everything
human goes to stderr and lands in ``logs/online_data.log``.

Why newline-JSON over ``multiprocessing``:

* ``QProcess`` already emits ``readyReadStandardOutput`` on the GUI thread.
  A pipe read costs the parent no thread at all.  ``multiprocessing.Queue``
  would need a poller thread on the GUI side to feed Qt signals -- a whole
  extra thread boundary to get back to where we started.
* The child stays runnable by hand.  ``python -m app.online_data.worker``
  in a terminal prints the same stream a human can read.

**Cancellation travels the other way, over the child's stdin.**  Not
``QProcess.terminate()``: on Windows that posts ``WM_CLOSE`` to top-level
windows, and a console child has none, so it is a no-op exactly where it
matters.  The child polls stdin between chunks, sees ``{"t":"cancel"}``, and
unwinds cleanly.  ``kill()`` remains the backstop if it does not.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any, TextIO

PROTOCOL_VERSION = 1

# ------------------------------------------------------------- message kinds
# child -> parent
STATE = "state"        # the job moved to a new state
STEP = "step"          # a named unit of work started or ended
PROGRESS = "progress"  # movement inside the current step; throttled
LOG = "log"            # a line for the readout that is not progress
DONE = "done"          # terminal, success
ERROR = "error"        # terminal, failure (or a non-fatal warning)

# parent -> child
CANCEL = "cancel"


class JobState:
    """The parent's state machine.  Strings, because they cross a pipe.

    ``RUNNING`` is the only state in which the app is gated, and the only
    state from which ``CANCELLING`` is reachable.  Everything except
    ``IDLE`` refuses a second start.
    """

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


# --------------------------------------------------------------- step labels
# Declared here rather than invented at the call site so the parent can show
# a step list before the child has reported anything, and so a typo in a key
# is a NameError instead of a step that silently never completes.

STEP_PREFLIGHT = "preflight"
STEP_IMDB_FETCH = "imdb.fetch"
STEP_IMDB_LOAD = "imdb.load"
STEP_WIKIDATA_FETCH = "wikidata.fetch"
STEP_WIKIDATA_LOAD = "wikidata.load"
STEP_ASSEMBLE = "assemble"
STEP_PUBLISH = "publish"

STEP_ORDER = (
    STEP_PREFLIGHT,
    STEP_IMDB_FETCH,
    STEP_IMDB_LOAD,
    STEP_WIKIDATA_FETCH,
    STEP_WIKIDATA_LOAD,
    STEP_ASSEMBLE,
    STEP_PUBLISH,
)

STEP_LABELS = {
    STEP_PREFLIGHT: "Checking disk and reachability",
    STEP_IMDB_FETCH: "Downloading IMDb datasets",
    STEP_IMDB_LOAD: "Reading IMDb datasets",
    STEP_WIKIDATA_FETCH: "Querying Wikidata",
    STEP_WIKIDATA_LOAD: "Reading Wikidata results",
    # Not "Indexing and building views": indexing is the *last* thing this
    # step does, and the readout wore that label for the forty seconds
    # `title_genre` takes and the minutes `media` takes. Naming a step after
    # its tail makes the readout look stuck on work it has not begun.
    STEP_ASSEMBLE: "Assembling the catalogue",
    STEP_PUBLISH: "Publishing online_data.db",
}

START = "start"
END = "end"


# ------------------------------------------------------------------ encoding

def encode(kind: str, **fields: Any) -> str:
    """One message, as the single line that goes on the wire."""
    payload = {"t": kind, **fields}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def decode(line: str) -> dict | None:
    """Parse one line.  Returns ``None`` for anything that is not a message.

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

    Throttling is not cosmetic.  ``title.principals`` is roughly 90 million
    rows; a message per row would spend more time in ``json.dumps`` than in
    the parser, and would drown the parent's event loop.  ``PROGRESS`` is
    rate-limited to ``interval`` seconds per step, and every other kind
    always goes out immediately -- so a step boundary or an error is never
    the message that got dropped.
    """

    def __init__(self, stream: TextIO | None = None, interval: float = 0.25):
        self._out = stream if stream is not None else sys.stdout
        self._interval = interval
        self._last: dict[str, float] = {}
        self._t0 = time.monotonic()

    # -- plumbing ---------------------------------------------------------
    def _write(self, kind: str, **fields: Any) -> None:
        self._out.write(encode(kind, **fields) + "\n")
        self._out.flush()

    def elapsed(self) -> float:
        return time.monotonic() - self._t0

    # -- the message kinds -------------------------------------------------
    def state(self, state: str, **extra: Any) -> None:
        self._write(STATE, state=state, **extra)

    def step(self, key: str, phase: str, label: str | None = None, **extra: Any) -> None:
        self._write(
            STEP,
            key=key,
            phase=phase,
            label=label if label is not None else STEP_LABELS.get(key, key),
            **extra,
        )
        # A step boundary resets the throttle so the first progress line of a
        # new step appears at once rather than up to `interval` late.
        self._last.pop(key, None)

    def progress(
        self,
        key: str,
        done: int,
        total: int | None = None,
        unit: str = "",
        note: str = "",
        force: bool = False,
    ) -> None:
        now = time.monotonic()
        if not force and now - self._last.get(key, 0.0) < self._interval:
            return
        self._last[key] = now
        self._write(
            PROGRESS, key=key, done=done, total=total, unit=unit, note=note
        )

    def log(self, msg: str, level: str = "info") -> None:
        self._write(LOG, msg=msg, level=level)

    def error(self, msg: str, key: str = "", fatal: bool = True) -> None:
        self._write(ERROR, msg=msg, key=key, fatal=fatal)

    def done(self, ok: bool, **extra: Any) -> None:
        self._write(DONE, ok=ok, elapsed=round(self.elapsed(), 1), **extra)


def configure_stdio() -> None:
    """Force UTF-8, line-buffered, ``\\n`` line endings on the child's stdio.

    Three separate Windows defaults would otherwise break the stream: the
    console codepage would mangle film titles and the word *Cinéma*; text
    mode would translate ``\\n`` into ``\\r\\n`` and put a stray ``\\r`` on the
    end of every JSON line the parent splits out; and a pipe (as opposed to a
    console) is block-buffered, so progress would arrive in 8 KB bursts
    instead of as it happens.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace", newline="\n")
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
