"""Opening, stamping and closing the two databases this package owns.

Kept apart from the stages so that "how a connection is configured" is written
once.  Every stage opens through here; none of them calls ``sqlite3.connect``
directly.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from pathlib import Path

from . import schema


def utc_now() -> str:
    """One timestamp format, everywhere, so rows sort as text."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ------------------------------------------------------------------ local_data

def open_local(path: Path, create: bool = True) -> sqlite3.Connection:
    """Open ``local_data.db``, creating the schema if it is not there.

    ``isolation_level=None`` because every stage manages its own transactions
    explicitly -- the walk commits in batches, and Python's implicit
    transaction handling would fight that.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    for pragma in schema.LOCAL_PRAGMAS:
        conn.execute(pragma)
    if create:
        conn.executescript(schema.LOCAL_SQL)
        conn.executescript(schema.LOCAL_INDEX_SQL)
        _ensure_instance_id(conn)
    return conn


def _ensure_instance_id(conn: sqlite3.Connection) -> str:
    """Mint an id for this local index the first time it is created.

    ``matched_data.db`` records which instance it was built against.  Delete
    ``local_data.db``, rescan, and the ids in the library point at nothing --
    without this stamp that failure is silent, and ``file_id`` 4812 resolves to
    somebody else's film.
    """
    row = conn.execute(
        "SELECT meta_value FROM local_meta WHERE meta_key = 'instance_id'"
    ).fetchone()
    if row and row["meta_value"]:
        return str(row["meta_value"])
    new_id = uuid.uuid4().hex
    set_local_meta(conn, instance_id=new_id,
                   schema_version=str(schema.SCHEMA_VERSION),
                   created_at=utc_now())
    return new_id


def set_local_meta(conn: sqlite3.Connection, **values: object) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO local_meta (meta_key, meta_value) VALUES (?, ?)",
        [(k, "" if v is None else str(v)) for k, v in values.items()],
    )


def get_local_meta(conn: sqlite3.Connection, key: str, default: str | None = None):
    row = conn.execute(
        "SELECT meta_value FROM local_meta WHERE meta_key = ?", (key,)
    ).fetchone()
    return row["meta_value"] if row else default


def next_epoch(conn: sqlite3.Connection) -> int:
    """The scan epoch for this run.  Monotonic, never reused."""
    current = get_local_meta(conn, "scan_epoch", "0")
    try:
        n = int(current or 0)
    except ValueError:
        n = 0
    return n + 1


# ---------------------------------------------------------------- matched_data

def open_matched_build(path: Path) -> sqlite3.Connection:
    """Open the library **under construction**, from empty.

    Match rebuilds the whole file every run, so an existing build file from an
    interrupted run is deleted rather than reused -- resuming a half-built
    library would mean reasoning about which titles were already derived.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    for pragma in schema.BUILD_PRAGMAS:
        conn.execute(pragma)
    conn.executescript(schema.MATCHED_SQL)
    return conn


def open_matched_read(path: Path) -> sqlite3.Connection | None:
    """Open the live library for reading, or ``None`` if there isn't one yet.

    Used only to carry user data forward into a rebuild.  Never written.
    """
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return None
    conn.row_factory = sqlite3.Row
    return conn


def set_matched_meta(conn: sqlite3.Connection, **values: object) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO matched_meta (meta_key, meta_value) VALUES (?, ?)",
        [(k, "" if v is None else str(v)) for k, v in values.items()],
    )


def publish(build: Path, live: Path) -> int:
    """Finalise the build database and move it into place atomically.

    ``os.replace`` is atomic on both POSIX and Windows, which is the point: a
    reader sees either the old library or the new one, never half of each.
    The **previous** file's WAL sidecars are removed first -- leaving a stale
    ``-wal`` beside a replaced database is a real corruption risk, and it is
    the one failure mode of this approach.
    """
    import os

    conn = sqlite3.connect(str(build), isolation_level=None)
    try:
        for pragma in schema.PUBLISH_PRAGMAS:
            conn.execute(pragma)
        conn.executescript(schema.MATCHED_INDEX_SQL)
    finally:
        conn.close()

    for suffix in ("-wal", "-shm"):
        Path(str(live) + suffix).unlink(missing_ok=True)
        Path(str(build) + suffix).unlink(missing_ok=True)

    os.replace(str(build), str(live))
    return live.stat().st_size
