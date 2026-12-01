"""Local Data — the Scan / Probe / Match pipeline, in one package.

The feature is split across two *processes*, and that split is the reason this
is a package rather than a module:

    parent (the Cinéma GUI)          child (``python -m app.local_data.worker``)
    ──────────────────────           ──────────────────────────────────────────
    job.py      owns a QProcess      worker.py    the entry point, one stage
                                                  per invocation
                                     scan.py      walk, reconcile, sweep
                                     probe.py     ffprobe, in a bounded pool
                                     match/       parse, index, resolve, write
    ── shared, imported by both ──
    paths.py     where every file lives
    config.py    the root list and the knobs
    protocol.py  the newline-JSON message contract
    schema.py    the SQL
    store.py     how the databases are opened

**Nothing under this package imports PySide6 except ``job.py``.**  That is
load-bearing, not tidiness: the child is launched as
``-m app.local_data.worker`` and must not drag Qt into a process that has no
event loop and no display.  It also means the entire pipeline runs from a
terminal, without the app, which is how a bad run gets debugged.

**This package does not import ``app.online_data``, and must not start.**  The
two are separate systems -- one produces the catalogue, the other produces the
local index and the library -- and each has to stay movable, changeable and
deletable without the other.  ``protocol.py`` here is a near-copy of the
catalogue's on purpose; two similar files is the intended cost of that
independence.  It reads ``online_data.db`` as a *file*, never through the other
package's code.

``LocalDataJob`` is deliberately not re-exported here, for the same reason
``OnlineDataJob`` is not: importing this package must stay free of Qt.

    from app.local_data.job import LocalDataJob
"""

from .paths import (
    Layout,
    data_dir,
    local_data_db,
    matched_data_db,
    config_json,
    build_dir,
    log_file,
)
from .protocol import JobState, STAGES, STAGE_LABELS

__all__ = [
    "Layout",
    "data_dir",
    "local_data_db",
    "matched_data_db",
    "config_json",
    "build_dir",
    "log_file",
    "JobState",
    "STAGES",
    "STAGE_LABELS",
]
