"""One zip of everything in the data folder that nothing can rebuild — §11.8.

``matched_data.db``, ``local_data.db``, ``online_data.db``, ``match_index.db``
and the stills are all derived: a Fetch, a Scan, a Probe, a Match or a band
opening brings each of them back.  The five files below are not.  Three of
them are called "user data" outright by the modules that own them, and
``LAYOUT.md`` says in three places that ``profiles.json`` is the one file in
the program nothing can rebuild — and until 2026-09-05 nothing copied any of
them anywhere.

**A SQLite file is copied through the backup API, never with ``shutil``.**
Every one of the three databases runs in WAL mode, so the ``.db`` on disk is
not the database — the last minutes of writes are in the ``-wal`` beside it
until a checkpoint.  Copying the ``.db`` alone would back up a log that is
missing whatever was written since the app started.  ``Connection.backup``
reads through the same engine the app writes through, so the copy is what a
reader would have seen at that instant, WAL included.

**Boot makes one every launch when a folder is chosen** (``loader``), and
keeps ``Preferences.backup_keep`` of them: a backup nobody has to remember to
make is the only kind that exists when the disk dies.  Manage Data's row makes
one on demand and is where the folder is chosen (§11.8).

Restore is deliberately not a button.  The zip holds the files under their own
names; putting one back is copying it into the data folder with the app
closed, and a *Restore* that overwrote the live profile on a mis-click would
be the program's second destructive action against the one file it exists to
protect.
"""

from __future__ import annotations

import datetime
import os
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from .local_data import paths as local_paths

#: What goes in, by name.  ``config.json`` and ``preferences.json`` are
#: rebuildable by hand but not by the app — the root folder list is the whole
#: of Scan's input — so they ride along; they are small.
USER_FILES = ("profiles.json", "user_log.db", "tv_log.db", "user_tag.db",
              "title_still.db", "config.json", "preferences.json")
SQLITE_FILES = {name for name in USER_FILES if name.endswith(".db")}

#: ``Cinéma backup 2026-09-05 1830.zip`` — sorts by time as text, and says
#: what it is to somebody finding it in a folder a year later.
BACKUP_PREFIX = "Cinéma backup "
BACKUP_SUFFIX = ".zip"


class BackupError(RuntimeError):
    """A sentence for the row: what could not be done and why."""


def backup_name(moment: datetime.datetime | None = None) -> str:
    moment = moment or datetime.datetime.now()
    return "%s%s%s" % (BACKUP_PREFIX, moment.strftime("%Y-%m-%d %H%M"),
                       BACKUP_SUFFIX)


def _copy_sqlite(source: Path, target: Path) -> None:
    """A consistent copy through the engine — see the module docstring."""
    # The same spelling ``store.open_matched_read`` uses on the live
    # library, accent in the folder name and all.
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=10)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def make_backup(data_dir: Path | None, folder: Path | str, keep: int = 0):
    """Write one zip into ``folder``; prune to ``keep`` when ``keep`` > 0.

    Returns ``(zip_path, names_included)``.  Raises ``BackupError`` with a
    sentence when the folder is unusable or nothing at all could be read —
    a zip with nothing in it is not a backup, and saying so beats writing one.
    """
    data_dir = Path(data_dir) if data_dir is not None else local_paths.data_dir(create=False)
    if not str(folder or "").strip():
        raise BackupError("No backup folder is chosen.")
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError("The backup folder cannot be used: %s" % exc) from exc
    if not os.access(folder, os.W_OK):
        raise BackupError("The backup folder is not writable.")

    included = []
    target = folder / backup_name()
    staging = Path(tempfile.mkdtemp(prefix="cinema-backup-"))
    try:
        for name in USER_FILES:
            source = data_dir / name
            if not source.is_file():
                continue
            copy = staging / name
            try:
                if name in SQLITE_FILES:
                    _copy_sqlite(source, copy)
                else:
                    shutil.copy2(source, copy)
            except Exception:
                # One file that will not read is reported by its absence from
                # the list, not by refusing the other four.
                continue
            included.append(name)
        if not included:
            raise BackupError("Nothing to back up — no user files were found "
                              "in %s." % data_dir)
        partial = target.with_suffix(".zip.part")
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in included:
                zf.write(staging / name, name)
        # Written whole, then named: a zip that exists is a zip that is
        # complete, so a crash mid-write cannot leave a truncated backup that
        # looks like the newest one.
        partial.replace(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if keep and keep > 0:
        prune(folder, keep)
    return target, included


def existing_backups(folder: Path | str) -> list[Path]:
    """This app's zips in ``folder``, oldest first.  Only files with this
    module's name shape: the folder may be somebody's, not the app's."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    found = [p for p in folder.iterdir()
             if p.is_file() and p.name.startswith(BACKUP_PREFIX)
             and p.name.endswith(BACKUP_SUFFIX)]
    return sorted(found, key=lambda p: p.name)


def prune(folder: Path | str, keep: int) -> int:
    """Remove the oldest beyond ``keep``.  Returns how many went."""
    gone = 0
    zips = existing_backups(folder)
    for old in zips[:max(0, len(zips) - keep)]:
        try:
            old.unlink()
            gone += 1
        except OSError:
            continue
    return gone
