"""Every path this package touches, resolved in exactly one place.

Nothing here imports Qt, and nothing here imports ``app.online_data``.  That
second rule is deliberate: this package is a self-contained system whose job
is to produce ``local_data.db`` and ``matched_data.db``, and it must stay
runnable, movable and deletable without the catalogue feature.

**The accented-vs-plain folder dance is duplicated on purpose, and that is a
real cost.**  Three places now ship the same rule -- prefer an existing
``Cinéma``, fall back to an existing ``Cinema``, create ``Cinéma`` if neither
is there:

    Open Data Folder.cmd        (project root)
    app/online_data/paths.py
    app/local_data/paths.py     (this file)

Change one, change all three, or the launcher opens an empty folder next to
the real one and the two pipelines write to different places.  The
alternative -- importing the catalogue's copy -- would couple the packages,
which is the thing the split exists to prevent.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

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
    """``%LOCALAPPDATA%\\Cinéma`` and its equivalents.  See the module docstring."""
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
#       online_data.db          <- the catalogue.  READ ONLY from here.
#       local_data.db           <- Scan + Probe write this, in place
#       matched_data.db         <- Match republishes this whole
#       config.json             <- the root list.  The one unrecoverable file.
#       build\
#           matched_data.build  <- Match assembles here, renames over the live file
#           match_index.db      <- normalised catalogue titles; disposable
#       logs\
#           local_data.log      <- the child's stderr, verbatim


def local_data_db(create_parent: bool = True) -> Path:
    """Dataset B.  Written in place by Scan and Probe, never republished."""
    return data_dir(create=create_parent) / "local_data.db"


def matched_data_db(create_parent: bool = True) -> Path:
    """The library.  Match builds a new one and renames it over this."""
    return data_dir(create=create_parent) / "matched_data.db"


def online_data_db(create_parent: bool = False) -> Path:
    """The catalogue.  Match reads it; nothing in this package ever writes it."""
    return data_dir(create=create_parent) / "online_data.db"


def config_json(create_parent: bool = True) -> Path:
    """The root directory list.  Small, hand-editable, irreplaceable."""
    return data_dir(create=create_parent) / "config.json"


def build_dir(create: bool = True) -> Path:
    p = data_dir(create=create) / "build"
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def matched_build_db(create_parent: bool = True) -> Path:
    """The library under construction, before it becomes ``matched_data.db``.

    A distinct name so a crash can never leave a half-built file where the app
    expects a finished one.
    """
    return build_dir(create=create_parent) / "matched_data.build"


def match_index_db(create_parent: bool = True) -> Path:
    """Normalised catalogue titles, keyed to one catalogue build.

    Lives in ``build\\`` because it is disposable derived data that the app
    never reads -- roughly a gigabyte that has no business inside the library.
    """
    return build_dir(create=create_parent) / "match_index.db"


def log_file(create_parent: bool = True) -> Path:
    """The child's stderr.  Tracebacks land here, not in the readout."""
    p = data_dir(create=create_parent) / "logs"
    if create_parent:
        p.mkdir(parents=True, exist_ok=True)
    return p / "local_data.log"


def project_root() -> Path:
    """The folder holding ``main.py``.

    ``paths.py`` is ``<root>/app/local_data/paths.py``, so the root is three
    levels up.  The parent process needs this to set the child's working
    directory; without it, ``-m app.local_data.worker`` cannot find the ``app``
    package when the app was launched from somewhere else.
    """
    return Path(__file__).resolve().parents[2]


def free_bytes(path: Path) -> int:
    """Free space on the volume holding ``path``, for the pre-flight check."""
    import shutil

    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


class Layout:
    """Every path for one run, so ``--data-dir`` overrides in exactly one place.

    The worker takes a ``--data-dir`` for testing.  Without this class each
    stage would have to remember to honour it, and one that forgot would write
    into the real data folder during a test -- which is the kind of bug you
    only find after it has eaten something.
    """

    def __init__(self, root: str | os.PathLike | None = None) -> None:
        if root is None:
            self.root = data_dir()
        else:
            self.root = Path(root).expanduser().resolve()
            self.root.mkdir(parents=True, exist_ok=True)

        self.local_db = self.root / "local_data.db"
        self.matched_db = self.root / "matched_data.db"
        self.online_db = self.root / "online_data.db"
        self.config = self.root / "config.json"
        self.build = self.root / "build"
        self.matched_build = self.build / "matched_data.build"
        self.match_index = self.build / "match_index.db"
        self.logs = self.root / "logs"

    def ensure(self) -> None:
        self.build.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(parents=True, exist_ok=True)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Layout {self.root}>"
