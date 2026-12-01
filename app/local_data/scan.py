"""Scan -- walk the roots, reconcile, never destroy.

**Contract: fast, and it never opens a file.**  ``os.scandir`` recursion using
the ``DirEntry`` stat that the directory read already produced, so one syscall
per entry and no second ``stat``.  No hashing, no header reads; that is Probe's
job.  A hundred thousand files should take seconds.

The whole design is about being safe to run at any moment, including the wrong
one:

* **The sweep is scoped per root and runs only after that root was walked to
  completion.**  An unplugged drive is marked ``unreachable`` and skipped, so
  its files are left alone -- they are not missing, they were not looked for.
  An interrupted or cancelled run never reaches the sweep at all.
* **Nothing is ever deleted.**  A vanished file becomes ``presence='missing'``
  and keeps its probe row and its match, so plugging the drive back in costs
  one cheap scan.
* **A moved file is not a new file.**  See ``_reconcile_moves``.
* **A root the user removed from ``config.json`` is retired, not forgotten**
  (2026-09-25).  Scan only walks configured roots, so until now a removed
  root's rows stayed ``present`` forever: nothing walked them, nothing swept
  them, and every reader that trusts ``presence`` -- the library, Match,
  the tidy windows -- went on seeing files the user had taken out of the
  library.  Removing a root and adding the same folder back therefore
  produced a second copy of every file under a new ``root_id``, and a root
  replaced by two of its own subfolders left the old rows claiming those
  subfolders as *folders*.  ``_retire_removed_roots`` marks the root
  ``removed`` and its rows ``missing``: the same treatment as an unplugged
  drive, and as reversible, because ``retired_root_id`` lets Add give the
  folder its old id back and the next scan finds the same rows.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterator

from . import schema, store
from .config import Config
from .protocol import Cancelled

#: How many rows go in before a commit.  Big enough that the walk is not
#: transaction-bound, small enough that a kill loses a second of work.
BATCH = 2000


class ScanCounts:
    __slots__ = ("found", "added", "changed", "moved", "missing", "skipped",
                 "roots_walked", "roots_unreachable")

    def __init__(self) -> None:
        self.found = 0
        self.added = 0
        self.changed = 0
        self.moved = 0
        self.missing = 0
        self.skipped = 0
        self.roots_walked = 0
        self.roots_unreachable = 0

    def as_dict(self) -> dict[str, int]:
        return {k: getattr(self, k) for k in self.__slots__}


def is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in schema.VIDEO_EXTENSIONS


def _skip_reason(entry: os.DirEntry, now: float) -> str | None:
    """Why this file is not indexed, or ``None`` if it is.

    Every reason is counted rather than silently dropped -- a scan that finds
    nothing should be able to say whether the folder was empty or whether
    everything in it looked like a partial download.
    """
    name = entry.name
    lower = name.lower()

    if lower.endswith(schema.PARTIAL_SUFFIXES):
        return "partial"
    if name.startswith("~") or name.startswith("."):
        return "hidden"
    if not is_video(name):
        return "not-video"

    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return "unreadable"

    # Still being written.  Probing a file mid-copy reports the duration of
    # however much of it has landed, which then looks like a real answer.
    if now - (st.st_mtime_ns / 1e9) < schema.FRESH_SECONDS:
        return "too-fresh"
    return None


def _walk(root: Path, on_dir: Callable[[str], None] | None = None,
          skip_dir: Callable[[str], bool] | None = None,
          ) -> Iterator[tuple[os.DirEntry, str]]:
    """Depth-first walk yielding ``(entry, rel_path)`` for every regular file.

    Loop protection is by resolved real path.  Junctions and symlinked trees on
    Windows are otherwise perfectly capable of walking forever, and the failure
    looks like a hang rather than an error.

    ``skip_dir`` is asked about every folder's path **relative to the root**
    (forward slashes) before it is descended into; a True answer prunes the
    whole subtree.  This is how ``Root.excluded_subfolders`` reaches the walk,
    and it is pruning rather than filtering the yielded files on purpose: a
    folder the user shut out is not read at all, which is what makes
    excluding a slow network share or a folder of ten thousand extras
    *cheaper* than walking it and throwing the files away.  The files under
    it that an earlier scan indexed are simply not seen this epoch, so the
    sweep marks them missing -- the same treatment as an unplugged drive,
    and as reversible: include the folder again and the next scan finds the
    same rows with their probe data and their match intact.
    """
    seen_dirs: set[str] = set()
    stack = [root]

    while stack:
        current = stack.pop()
        try:
            real = os.path.realpath(current)
        except OSError:
            continue
        if real in seen_dirs:
            continue
        seen_dirs.add(real)

        if on_dir is not None:
            on_dir(str(current))

        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if skip_dir is not None:
                                try:
                                    rel_dir = os.path.relpath(entry.path, root)
                                except ValueError:
                                    continue
                                if skip_dir(rel_dir.replace("\\", "/")):
                                    continue
                            stack.append(Path(entry.path))
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    try:
                        rel = os.path.relpath(entry.path, root)
                    except ValueError:
                        continue
                    yield entry, rel.replace("\\", "/")
        except (PermissionError, OSError):
            continue


def run(conn: sqlite3.Connection, cfg: Config, epoch: int,
        report_progress: Callable[[int, str], None] | None = None,
        report_log: Callable[[str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None) -> ScanCounts:
    """One scan pass.  Raises ``Cancelled`` if asked to stop."""
    counts = ScanCounts()
    say = report_log or (lambda _m: None)
    started = store.utc_now()
    now = time.time()

    conn.execute(
        "INSERT OR REPLACE INTO local_scan_run "
        "(epoch, started_at, run_status) VALUES (?,?,?)",
        (epoch, started, "running"),
    )

    walked_roots: list[str] = []

    for root in cfg.roots:
        if should_cancel and should_cancel():
            raise Cancelled()

        path = root.resolved()
        conn.execute(
            "INSERT OR REPLACE INTO local_root "
            "(root_id, root_path, root_label, reachability, last_walked_at, last_epoch) "
            "VALUES (?,?,?,?,?,?)",
            (root.root_id, str(path), root.root_label,
             "ok" if path.is_dir() else "unreachable", store.utc_now(), epoch),
        )

        if not path.is_dir():
            counts.roots_unreachable += 1
            say(f"{root.root_label}: unreachable, skipped — its files are left alone")
            continue

        say(f"{root.root_label}: walking {path}")
        if root.excluded_subfolders:
            say(f"{root.root_label}: {len(root.excluded_subfolders)} "
                f"excluded folder(s) left unwalked")
        found_here = _walk_one_root(
            conn, root.root_id, path, epoch, now, counts,
            report_progress, should_cancel,
            skip_dir=root.is_excluded if root.excluded_subfolders else None,
        )
        counts.roots_walked += 1
        walked_roots.append(root.root_id)
        say(f"{root.root_label}: {found_here:,} video files")

    conn.execute("COMMIT") if conn.in_transaction else None

    return _finish(conn, epoch, started, walked_roots, counts, say, should_cancel,
                   {r.root_id for r in cfg.roots})


def _walk_one_root(conn, root_id: str, path: Path, epoch: int, now: float,
                   counts: ScanCounts,
                   report_progress, should_cancel,
                   skip_dir: Callable[[str], bool] | None = None) -> int:
    found_here = 0
    pending = 0
    conn.execute("BEGIN")

    for entry, rel in _walk(path, skip_dir=skip_dir):
        if should_cancel and should_cancel():
            conn.execute("COMMIT")
            raise Cancelled()

        reason = _skip_reason(entry, now)
        if reason is not None:
            counts.skipped += 1
            continue

        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            counts.skipped += 1
            continue

        size = st.st_size
        mtime_ns = st.st_mtime_ns
        found_here += 1
        counts.found += 1

        row = conn.execute(
            "SELECT file_id, size_bytes, mtime_ns FROM local_file "
            "WHERE root_id = ? AND rel_path = ?",
            (root_id, rel),
        ).fetchone()

        if row is None:
            conn.execute(
                "INSERT INTO local_file "
                "(root_id, rel_path, file_name, file_ext, size_bytes, mtime_ns, "
                " presence, first_seen_epoch, seen_epoch) "
                "VALUES (?,?,?,?,?,?,'present',?,?)",
                (root_id, rel, entry.name,
                 os.path.splitext(entry.name)[1].lower(),
                 size, mtime_ns, epoch, epoch),
            )
            counts.added += 1
        elif row["size_bytes"] != size or row["mtime_ns"] != mtime_ns:
            # Content changed.  probe_signature is deliberately left alone --
            # it no longer matches, which is exactly how Probe knows to redo
            # this file without Scan needing to know anything about probing.
            conn.execute(
                "UPDATE local_file SET size_bytes = ?, mtime_ns = ?, "
                "presence = 'present', seen_epoch = ?, missing_since = NULL "
                "WHERE file_id = ?",
                (size, mtime_ns, epoch, row["file_id"]),
            )
            counts.changed += 1
        else:
            conn.execute(
                "UPDATE local_file SET seen_epoch = ?, presence = 'present', "
                "missing_since = NULL WHERE file_id = ?",
                (epoch, row["file_id"]),
            )

        pending += 1
        if pending >= BATCH:
            conn.execute("COMMIT")
            conn.execute("BEGIN")
            pending = 0
            if report_progress:
                report_progress(counts.found, f"{path.name}")

    conn.execute("COMMIT")
    if report_progress:
        report_progress(counts.found, f"{path.name}")
    return found_here


def _finish(conn, epoch: int, started: str, walked_roots: list[str],
            counts: ScanCounts, say, should_cancel,
            cfg_root_ids: set[str] | frozenset[str] = frozenset()) -> ScanCounts:
    if should_cancel and should_cancel():
        raise Cancelled()

    if walked_roots:
        counts.moved = _reconcile_moves(conn, epoch, walked_roots, say)
        counts.missing = _sweep(conn, epoch, walked_roots)
    else:
        say("no root was walked, so nothing is marked missing")
    # Outside the ``walked_roots`` gate on purpose: a retired root needs no
    # walk, and the rows it leaves behind are wrong however the run went.
    counts.missing += _retire_removed_roots(conn, cfg_root_ids, say)

    store.set_local_meta(conn, scan_epoch=str(epoch), last_scan_at=store.utc_now())
    conn.execute(
        "UPDATE local_scan_run SET finished_at = ?, roots_walked = ?, "
        "files_found = ?, files_added = ?, files_changed = ?, files_moved = ?, "
        "files_missing = ?, files_skipped = ?, run_status = 'ok' WHERE epoch = ?",
        (store.utc_now(), counts.roots_walked, counts.found, counts.added,
         counts.changed, counts.moved, counts.missing, counts.skipped, epoch),
    )
    return counts


def _reconcile_moves(conn, epoch: int, walked_roots: list[str], say) -> int:
    """Carry a file's identity across a rename or a folder reorganisation.

    Run after the walk and before the sweep.  Two sets exist at this moment:

        disappeared   rows under a walked root that this epoch did not see
        appeared      rows this epoch created

    A pair with the same ``(size_bytes, mtime_ns)`` is the same file in a new
    place.  The **old** row is updated to the new location and the new row is
    deleted, so ``file_id`` survives -- which is what keeps the probe row and
    the match attached.  Copying the other way would preserve the data and
    break every reference in ``matched_data.db``.

    A signature is only used when it identifies exactly one row on each side.
    Two files of identical size and timestamp are usually genuine duplicates,
    and guessing which moved where would swap two films' probe rows -- a
    silent, plausible-looking corruption.  Ambiguous pairs are left alone: the
    old row goes missing, the new row gets probed, and nothing is wrong beyond
    a little wasted work.
    """
    placeholders = ",".join("?" for _ in walked_roots)

    pairs = conn.execute(
        f"""
        WITH disappeared AS (
            SELECT file_id, size_bytes, mtime_ns FROM local_file
             WHERE root_id IN ({placeholders})
               AND presence = 'present'
               AND (seen_epoch IS NULL OR seen_epoch < ?)
        ),
        appeared AS (
            SELECT file_id, root_id, rel_path, file_name, file_ext,
                   size_bytes, mtime_ns
              FROM local_file
             WHERE first_seen_epoch = ?
        ),
        d1 AS (SELECT size_bytes, mtime_ns FROM disappeared
                GROUP BY size_bytes, mtime_ns HAVING count(*) = 1),
        a1 AS (SELECT size_bytes, mtime_ns FROM appeared
                GROUP BY size_bytes, mtime_ns HAVING count(*) = 1)
        SELECT d.file_id AS old_id, a.file_id AS new_id, a.root_id, a.rel_path,
               a.file_name, a.file_ext
          FROM disappeared d
          JOIN appeared a  ON a.size_bytes = d.size_bytes AND a.mtime_ns = d.mtime_ns
          JOIN d1          ON d1.size_bytes = d.size_bytes AND d1.mtime_ns = d.mtime_ns
          JOIN a1          ON a1.size_bytes = a.size_bytes AND a1.mtime_ns = a.mtime_ns
        """,
        (*walked_roots, epoch, epoch),
    ).fetchall()

    if not pairs:
        return 0

    conn.execute("BEGIN")
    for p in pairs:
        # Free the unique (root_id, rel_path) slot before the old row takes it.
        conn.execute("DELETE FROM local_file WHERE file_id = ?", (p["new_id"],))
        conn.execute(
            "UPDATE local_file SET root_id = ?, rel_path = ?, file_name = ?, "
            "file_ext = ?, seen_epoch = ?, presence = 'present', "
            "missing_since = NULL WHERE file_id = ?",
            (p["root_id"], p["rel_path"], p["file_name"], p["file_ext"],
             epoch, p["old_id"]),
        )
    conn.execute("COMMIT")
    say(f"{len(pairs):,} moved file(s) kept their probe data and their match")
    return len(pairs)


def _sweep(conn, epoch: int, walked_roots: list[str]) -> int:
    """Mark what is gone -- only under roots that were walked to completion."""
    placeholders = ",".join("?" for _ in walked_roots)
    cur = conn.execute(
        f"UPDATE local_file SET presence = 'missing', missing_since = ? "
        f" WHERE root_id IN ({placeholders}) "
        f"   AND presence = 'present' "
        f"   AND (seen_epoch IS NULL OR seen_epoch < ?)",
        (store.utc_now(), *walked_roots, epoch),
    )
    return cur.rowcount or 0


def _retire_removed_roots(conn, cfg_root_ids, say) -> int:
    """Mark the rows of every root that is no longer configured ``missing``.

    Reads ``local_root`` rather than ``local_file`` for the set of ids Scan
    has ever seen, so a database that has never met a root cannot invent one.
    Only roots still ``ok``/``unreachable`` are touched, and only their
    ``present`` rows -- a root retired last run costs nothing this run.
    Nothing is deleted: the probe rows, the matches and the pins keyed by
    these ``file_id``s all survive, which is what makes reviving the id
    (``retired_root_id``) a free operation instead of a re-probe.
    """
    gone = [str(r[0]) for r in conn.execute(
        "SELECT root_id FROM local_root WHERE reachability IS NOT 'removed'")
        if str(r[0]) not in cfg_root_ids]
    if not gone:
        return 0
    stamp = store.utc_now()
    total = 0
    for root_id in gone:
        cur = conn.execute(
            "UPDATE local_file SET presence = 'missing', missing_since = ? "
            " WHERE root_id = ? AND presence = 'present'", (stamp, root_id))
        n = cur.rowcount or 0
        total += n
        conn.execute(
            "UPDATE local_root SET reachability = 'removed' WHERE root_id = ?",
            (root_id,))
        say(f"{root_id}: removed from the root folders — {n:,} file(s) marked "
            f"missing, nothing deleted")
    return total


def retired_root_id(db_path, path) -> str | None:
    """The id a folder had when it was last a root, or ``None``.

    Add's half of the retire rule (2026-09-25).  Remove-then-Add of the same
    folder used to mint a fresh ``root_id``, so every file underneath looked
    new: 7,451 anime files were probed and matched a second time, and the 43
    folder pins and 10 file pins keyed by the old id and its ``file_id``s
    were stranded.  With the old id back, the next scan sees the same rows.

    Path equality is ``os.path.normcase`` on the resolved path, the same
    comparison ``config.add_root`` makes.  Read-only, and every failure --
    no database yet, a locked file, a schema from before ``local_root`` --
    answers ``None``, because a fresh id is the correct fallback and Add must
    never be refused by a lookup that exists only to be kind.
    """
    try:
        want = os.path.normcase(str(Path(path).resolve()))
    except (OSError, RuntimeError):
        return None
    try:
        conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro",
                               uri=True, timeout=1.0)
    except sqlite3.Error:
        return None
    try:
        rows = conn.execute("SELECT root_id, root_path FROM local_root").fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    for root_id, root_path in rows:
        try:
            have = os.path.normcase(str(Path(str(root_path or "")).resolve()))
        except (OSError, RuntimeError):
            have = os.path.normcase(str(root_path or ""))
        if have == want:
            return str(root_id)
    return None
