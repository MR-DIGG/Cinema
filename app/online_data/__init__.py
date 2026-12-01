"""Online Data — the whole download-and-build feature, in one package.

The feature is split across two *processes*, and that split is the reason
this is a package rather than a module:

    parent (the Cinéma GUI)          child (``python -m app.online_data.worker``)
    ──────────────────────           ──────────────────────────────────────────
    job.py      owns a QProcess      worker.py    the entry point
                                     imdb.py      fetch + parse IMDb TSVs
                                     wikidata.py  stream SPARQL from QLever
                                     assemble.py  indices, views, atomic swap
    ── shared, imported by both ──
    paths.py     where every file lives
    protocol.py  the newline-JSON message contract
    schema.py    the SQL

**Nothing under this package imports PySide6 except ``job.py``.**  That is
load-bearing, not tidiness: the child is launched as ``-m
app.online_data.worker`` and must not drag Qt into a process that has no
event loop and no display.  It also means the entire pipeline can be run
from a terminal, without the app, which is how you debug a failed build.

That is also why ``OnlineDataJob`` is *not* re-exported here.  Importing
this package must stay free of Qt, so the GUI reaches for it explicitly:

    from app.online_data.job import OnlineDataJob
"""

from .paths import (
    data_dir,
    online_data_db,
    cache_dir,
    build_dir,
    log_file,
)
from .protocol import JobState

__all__ = [
    "data_dir",
    "online_data_db",
    "cache_dir",
    "build_dir",
    "log_file",
    "JobState",
]
