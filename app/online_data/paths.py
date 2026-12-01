"""Every path the feature touches, resolved in exactly one place.

Nothing here imports Qt.  ``QStandardPaths`` would give the same answer on
Windows, but the child process has no ``QApplication`` and constructing one
just to ask a question about the filesystem is absurd -- so this is plain
``os``/``pathlib``, and both processes get the same answer because they both
call these functions rather than building paths of their own.

**The accented-vs-plain folder dance is deliberate.**  ``Open Data Folder.cmd``
in the project root already ships this rule: prefer an existing ``Cinéma``,
fall back to an existing ``Cinema``, and create ``Cinéma`` if neither is
there.  If this module picked differently, the launcher would open an empty
folder next to the real one.  Change one, change the other.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# The two spellings, in preference order.  ASCII exists as a fallback because
# a machine on a legacy codepage can end up with the unaccented folder.
_APP_DIR_ACCENTED = "Cinéma"
_APP_DIR_PLAIN = "Cinema"


def _platform_root() -> Path:
    """The per-user application-data root, before the app folder is added."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base)
        return Path.home() / "AppData" / "Local"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base)
    return Path.home() / ".local" / "share"


def data_dir(create: bool = True) -> Path:
    """``%LOCALAPPDATA%\\Cinéma`` and its equivalents.

    Mirrors ``Open Data Folder.cmd`` exactly -- see the module docstring.
    """
    root = _platform_root()
    accented = root / _APP_DIR_ACCENTED
    plain = root / _APP_DIR_PLAIN

    if accented.is_dir():
        chosen = accented
    elif plain.is_dir():
        chosen = plain
    else:
        chosen = accented

    if create:
        chosen.mkdir(parents=True, exist_ok=True)
    return chosen


# --------------------------------------------------------------- the layout
#
#   %LOCALAPPDATA%\Cinéma\
#       online_data.db          <- THE file.  The only one the app reads.
#       cache\
#           imdb\*.tsv.gz       <- kept between runs; conditional GET revalidates
#           imdb\*.tsv.gz.meta  <- ETag / Last-Modified / byte count
#           wikidata\*.tsv      <- one file per SPARQL group, kept the same way
#       build\
#           online_data.build   <- assembled here, renamed over the live file
#           state.json          <- which steps finished, so a re-run resumes
#       logs\
#           online_data.log     <- the child's stderr, verbatim
#
# The cache is what makes "resume" cheap and "refuse a second press" safe: an
# interrupted run leaves finished downloads on disk and a half-built database
# in build\, and neither can be mistaken for the live file.


def online_data_db(create_parent: bool = True) -> Path:
    """The single output file the rest of the app reads."""
    return data_dir(create=create_parent) / "online_data.db"


def cache_dir(source: str | None = None, create: bool = True) -> Path:
    """Raw downloads, kept between runs.  ``source`` is ``imdb`` or ``wikidata``."""
    p = data_dir(create=create) / "cache"
    if source:
        p = p / source
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def build_dir(create: bool = True) -> Path:
    """Scratch space for the database under construction."""
    p = data_dir(create=create) / "build"
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def build_db(create_parent: bool = True) -> Path:
    """The database being assembled, before it becomes ``online_data.db``.

    A distinct name and a distinct folder so a crash can never leave a
    partially-built file sitting where the app expects a finished one.
    """
    return build_dir(create=create_parent) / "online_data.build"


def state_file(create_parent: bool = True) -> Path:
    """Which steps have completed, so an interrupted run can pick up."""
    return build_dir(create=create_parent) / "state.json"


def log_file(create_parent: bool = True) -> Path:
    """The child's stderr.  Tracebacks land here, not in the readout."""
    p = data_dir(create=create_parent) / "logs"
    if create_parent:
        p.mkdir(parents=True, exist_ok=True)
    return p / "online_data.log"


def project_root() -> Path:
    """The folder holding ``main.py``.

    ``paths.py`` is ``<root>/app/online_data/paths.py``, so the root is three
    levels up.  The parent needs this to set the child's working directory;
    without it, ``-m app.online_data.worker`` cannot find the ``app`` package
    when the app was launched from somewhere else (which Explorer does).
    """
    return Path(__file__).resolve().parents[2]


def free_bytes(path: Path) -> int:
    """Free space on the volume holding ``path``, for the pre-flight check."""
    import shutil

    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free
